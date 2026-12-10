# Copyright (C) 2026 Maxime P. DEMENTYEV
# SPDX-License-Identifier: GPL-3.0-only
"""Command-line implementation for check_rst."""

from __future__ import annotations

import argparse
import collections
import contextlib
import io
import json
import os
import pathlib
import shlex
import shutil
import sys
import tempfile
from typing import TYPE_CHECKING, Any, NoReturn

from check_rst import DOCUMENTATION_URL, __copyright__, __license__, __version__

from . import _comparison, _contexts, _formatting, _helpers, _includes, _output, _sphinx, _timing
from ._config import LoadedConfig, _load_config
from ._formatting import _plan_fix, diff_entitle, fix_entitle, render_plan_diff
from ._helpers import (
    _CLI_CONTRACT_VERSION,
    HIERARCHY,
    PREFERRED_HIERARCHY,
    _atomic_write_bytes,
    _git_worktree_root,
    _unmerged_files,
)
from ._labels import project_targets, target_location
from ._list_table import _plan_list_table_file
from ._output import (
    DEFAULT_REPORT_PATHS,
    OutputBudgetSink,
    ReportPaths,
    _emit_final_status,
    _emit_report_line,
    _hints_shown,
    _print_fix_only_status,
    _print_structural_refusal_status,
    _print_unjudged_includer_status,
)
from ._pipeline import IncludePlanning, _run_check_pipeline
from ._reports import (
    _diff_json_dumps,
    _format_json_diff,
    _format_references,
    _format_runtime,
    _format_section_comparison,
    _format_sphinx_settings,
    _load_json_dump,
    _run_context_query,
    _runtime_metadata,
)
from ._retained import load_retained
from ._sphinx import (
    _build_sphinx_env_checked,
    _docname_for,
    _sphinx_build_lock,
    find_incoming_references,
    find_references,
    find_target_references,
)

if TYPE_CHECKING:
    from ._reports import _SphinxSettings
    from ._types import FixPlan, FixResult, ListTableIssue


_TOP_LEVEL_HELP = """\
Check .rst files against reStructuredText and Sphinx project rules.

A required command selects one action: check and diff serve the
reviewer/auditor role; fix, list-table, and entitle serve the modifier role;
outline, context, refs, targets, and hierarchy serve the reader role; compare
serves the reader/reviewer role. Phase 0 checks byte hygiene, Phase 1 checks
RST formatting and directives, Phase 2 resolves Sphinx-aware structure, and
Phase 3 runs a real Sphinx build.

Global options must precede the command. The working directory is the
project root unless --config selects another project; --no-config skips
configuration discovery; --sphinx-src enables verified Phase 2 and 3.

check, fix, and outline also accept --max-output-lines to cap report length
without affecting exit status; diff rejects it because a truncated patch
could look complete or applicable. See each command's own --help.

Exit status: 0 success; 1 ERROR/refused/failed query. Preview commands diff and
list-table also return 1 when files would change. 2 command-line usage error.

Examples:
    check_rst check
    check_rst --sphinx-src . check
    check_rst check --skip-fixable
    check_rst fix --fast
    check_rst diff doc.rst
    check_rst check --recursive docs/
    check_rst outline doc.rst
    check_rst context 'doc:Section' doc.rst
    check_rst refs doc.rst
    check_rst refs --target section-label
    check_rst targets --exact section-label
    check_rst list-table doc.rst
    check_rst entitle "Reference Guide" document.rst
    check_rst compare --from main --to HEAD
    check_rst compare --snapshots before.json after.json
"""


_DOCUMENTATION_EPILOG = f"Documentation: {DOCUMENTATION_URL}"
_TOP_LEVEL_EPILOG = f"""\
{__copyright__}
License: {__license__}
Documentation: {DOCUMENTATION_URL}
Run check_rst COMMAND --help for command options.
"""
_VERSION_BANNER = f"%(prog)s {__version__}\n{__copyright__}\nLicense: {__license__}"


def _run_fix_only(
    files: list[pathlib.Path],
    whole_file: bool,
    *,
    include_structure: bool,
    project_root: pathlib.Path | None,
    scope: str,
    quiet: bool,
    verbose: bool,
    report_paths: ReportPaths,
    include_guards: dict[pathlib.Path, tuple[str, str]] | None = None,
    unjudged_includers: int = 0,
) -> NoReturn:
    """Plan every selected mutation, then write and report structured results."""
    if not quiet:
        print(f"check_rst: fast scope — {scope}")

    plans: list[FixPlan] = []
    errors = 0
    for path in files:
        filename = report_paths.file(path)
        guard = (include_guards or {}).get(path.resolve())
        try:
            plans.append(
                _plan_fix(
                    path,
                    whole_file,
                    include_structure=include_structure,
                    project_root=project_root,
                    include_guard=guard[1] if guard is not None else None,
                    include_guard_kind=guard[0] if guard is not None else None,
                )
            )
        except UnicodeDecodeError as exc:
            err_line = exc.object.count(b"\n", 0, exc.start) + 1
            _emit_report_line(
                f"{filename}:{err_line}: ERROR: not valid UTF-8 ({exc.reason} at byte offset {exc.start})",
                "ERROR",
            )
            errors += 1
        except OSError as exc:
            _emit_report_line(f"check_rst: {filename}: ERROR: cannot read input: {report_paths.error(exc)}", "ERROR")
            errors += 1
        except RuntimeError as exc:
            _emit_report_line(f"check_rst: {filename}: ERROR: {exc}", "ERROR")
            errors += 1

    if errors:
        _print_unjudged_includer_status(unjudged_includers, verb="fix", possible=True)
        _print_fix_only_status(len(files), errors, 0)
        raise SystemExit(1)

    # A refused title model leaves that file's titles untouched; the plan
    # still applies its byte hygiene, and the refusal fails the run.
    errors += _report_refusals(plans, report_paths)

    results: list[FixResult] = []
    for plan in plans:
        try:
            result = _formatting._apply_fix_plan(plan)
        except (OSError, RuntimeError) as exc:
            _emit_report_line(
                f"check_rst: {report_paths.file(plan.path)}: ERROR: cannot write fix: {report_paths.error(exc)}",
                "ERROR",
            )
            errors += 1
            break
        results.append(result)
        if not quiet and result.changed:
            print(f"{report_paths.file(result.path)}: fixed — {result.counts.describe()}")
        elif not quiet and verbose:
            print(f"{report_paths.file(result.path)}: no fixable changes")

    fixed = sum(result.changed for result in results)
    _print_unjudged_includer_status(unjudged_includers, verb="fix", possible=True)
    _print_structural_refusal_status(
        collections.Counter(plan.include_refusal_kind for plan in plans if plan.include_refusal_kind is not None)
    )
    _print_fix_only_status(len(files), errors, fixed)
    raise SystemExit(1 if errors else 0)


def _report_refusals(plans: list[FixPlan], report_paths: ReportPaths) -> int:
    """Print every title-model refusal in *plans* and return how many there were."""
    count = 0
    for plan in plans:
        for refusal in plan.refusals:
            _emit_report_line(
                f"{report_paths.file(plan.path)}:{refusal.lineno}: ERROR: fix refused — {refusal.text}", "ERROR"
            )
            count += 1
    return count


def _run_list_table(
    files: list[pathlib.Path],
    *,
    only: list[int],
    skip: list[int],
    apply: bool,
    quiet: bool,
) -> NoReturn:
    """Plan every selected file's table conversions, print each file's
    refusals (never silent) and diff or write outcome, then exit —
    dry-run by default (1 when anything would change, matching diff's
    own convention), 0 on a successful --apply or a clean run either
    way. A file whose selection is unresolvable (unknown ordinal) or
    whose converted result fails whole-file semantic validation is
    reported and left untouched; it does not stop the other files."""
    would_change = 0
    fatal_files = 0
    converted_files = 0
    converted_tables = 0
    refused_tables = 0
    error_tables = 0
    refusal_categories: collections.Counter[str] = collections.Counter()

    def print_issue(path: pathlib.Path, issue: ListTableIssue, *, fatal: bool) -> None:
        is_error = fatal or issue.category in {"source-model", "semantic-proof"}
        label = "ERROR" if is_error else "UNCHANGED" if issue.category == "unchanged" else "REFUSED"
        line = issue.entry.lineno if issue.entry is not None else 1
        print(f"check_rst: {path}:{line}: {label} [{issue.code}]")
        if issue.entry is not None and issue.ordinal is not None:
            rows, cols = issue.entry.dims
            caption = f', "{issue.entry.caption}"' if issue.entry.caption else ""
            print(f"  table {issue.ordinal} ({issue.entry.kind}, {rows}x{cols}{caption}): {issue.reason}")
        else:
            print(f"  {issue.reason}")
        print(f"  Impact: {issue.impact}")
        print(f"  Action: {issue.action}")

    for path in files:
        try:
            result = _plan_list_table_file(path, only, skip)
        except UnicodeDecodeError as exc:
            err_line = exc.object.count(b"\n", 0, exc.start) + 1
            _emit_report_line(
                f"check_rst: {path}:{err_line}: ERROR: not valid UTF-8 ({exc.reason} at byte offset {exc.start})",
                "ERROR",
            )
            fatal_files += 1
            continue
        except OSError as exc:
            _emit_report_line(f"check_rst: {path}:1: ERROR: cannot read input: {exc}", "ERROR")
            fatal_files += 1
            continue
        if result.fatal is not None:
            print_issue(path, result.fatal, fatal=True)
            fatal_files += 1
            continue
        file_has_error = False
        for issue in result.refusals:
            print_issue(path, issue, fatal=False)
            if issue.category in {"source-model", "semantic-proof"}:
                error_tables += 1
                file_has_error = True
            elif issue.category != "unchanged":
                refused_tables += 1
                refusal_categories[issue.category] += 1
        if file_has_error:
            fatal_files += 1
        if not result.changed:
            if not quiet and not result.refusals:
                print(f"check_rst: {path}: no eligible tables to convert")
            continue
        would_change += 1
        if apply:
            try:
                _atomic_write_bytes(path, result.candidate.encode("utf-8"))
            except OSError as exc:
                _emit_report_line(
                    f"check_rst: {path}:1: ERROR: cannot write converted source: {exc}",
                    "ERROR",
                )
                fatal_files += 1
                continue
            converted_tables += len(result.converted)
            converted_files += 1
            if not quiet:
                converted = ", ".join(str(ordinal) for ordinal in result.converted)
                print(f"check_rst: {path}: converted table(s) {converted}")
        else:
            converted_tables += len(result.converted)
            print(_formatting.render_unified_diff(path, result.original, result.candidate), end="")
    refusal_detail = ""
    if refusal_categories:
        categories = ", ".join(f"{name}: {count}" for name, count in sorted(refusal_categories.items()))
        refusal_detail = f" ({categories})"
    table_status = (
        f", {converted_tables} table(s) converted, {refused_tables} table(s) refused{refusal_detail}, "
        f"{error_tables} table error(s)"
    )
    if apply:
        _emit_final_status(
            f"check_rst: {len(files)} file(s) checked, {fatal_files} error(s), "
            f"{converted_files} file(s) converted{table_status}"
        )
    else:
        _emit_final_status(
            f"check_rst: {len(files)} file(s) checked, {fatal_files} error(s), "
            f"{would_change} file(s) would change{table_status}"
        )
    raise SystemExit(1 if fatal_files or (not apply and would_change) else 0)


def _run_hierarchy() -> NoReturn:
    """Print the complete live adornment order for this Docutils runtime."""
    print("Adornment hierarchy for this Docutils runtime:")
    for index, character in enumerate(HIERARCHY, 1):
        preferred = " (preferred)" if character in PREFERRED_HIERARCHY else ""
        print(f"{index:2d}. {character!r}{preferred}")
    raise SystemExit(0)


def _run_entitle(args: argparse.Namespace, loaded_config: LoadedConfig) -> NoReturn:
    """entitle's own verb body — one explicit file and no Sphinx state,
    but fast mode's include discovery (CR-43, D9c): entitle always changes
    the title model, so a file that may be included, a declared fragment,
    an uncovered file, an incomplete include graph, or a possible structural
    include of its own is refused before preview or write. Preview by default,
    matching list-table's own precedent for a new structural-mutation
    verb; --apply writes. Exit status answers whether the transformation
    was computed/written, not whether a diff happened to be non-empty —
    unlike list-table/diff, entitle always changes something, so that
    signal carries no information here (same reasoning context's own
    exit-status contract already states: it answers whether the query
    resolved, not whether the document validates)."""
    path: pathlib.Path = args.file
    if path.suffix != ".rst":
        print(f"check_rst: {path}: expected an .rst file")
        raise SystemExit(1)
    if not path.is_file():
        problem = "file not found" if not path.exists() else "not a regular file"
        print(f"check_rst: {path}: {problem}")
        raise SystemExit(1)
    if _unmerged_files([path]):
        print(f"check_rst: {path}: unresolved Git merge conflict — resolve before entitling")
        raise SystemExit(1)
    args.declared_roles, args.role_record = _resolve_declared_roles(args, loaded_config, [path])
    refusal = _fast_include_refusals(args, loaded_config, [path], verb="entitle").get(path.resolve())
    if refusal is not None:
        print(f"check_rst: {path}: ERROR: entitle refused — {refusal[1]}")
        raise SystemExit(1)
    try:
        if args.apply:
            fix_entitle(path, args.name)
            if not args.quiet:
                print(f"check_rst: {path}: entitled {args.name!r}")
        else:
            print(diff_entitle(path, args.name), end="")
    except UnicodeDecodeError as exc:
        err_line = exc.object.count(b"\n", 0, exc.start) + 1
        print(f"check_rst: {path}:{err_line}: ERROR: not valid UTF-8 ({exc.reason} at byte offset {exc.start})")
        raise SystemExit(1) from None
    except (OSError, ValueError) as exc:
        print(f"check_rst: {path}: ERROR: {exc}")
        raise SystemExit(1) from None
    raise SystemExit(0)


_CLI_ATTR_DEFAULTS: dict[str, object] = {
    "collapse_title_spaces": False,
    "compare": False,
    "context": None,
    "diff": False,
    "diff_only": False,
    "exclude": [],
    "files": [],
    "fix": False,
    "fix_only": False,
    "git_scope": False,
    "json": False,
    "max_output_lines": None,
    "no_adornments": False,
    "no_directives": False,
    "no_toctree": False,
    "no_warnings": False,
    "normalize_blank_lines": False,
    "outline": False,
    "outline_depth": None,
    "outline_only": False,
    "quiet": False,
    "recursive": False,
    "refs": None,
    "target": None,
    "sections_only": False,
    "single_space_prose": False,
    "skip_fixable": False,
    "verbose": False,
    "word_samples": None,
}


def _add_project_flags(parser: argparse.ArgumentParser) -> None:
    """--config/--no-config/--sphinx-src/--build-dir — global options
    identifying which project/repo to operate on, added once to the main
    parser (before the verb, git-style: ``check_rst --sphinx-src DIR check
    file.rst``, not ``check_rst check --sphinx-src DIR file.rst``). Every
    verb can read them; compare --snapshots is fully self-contained and
    rejects them explicitly (see _validate_compare_args)."""
    parser.add_argument(
        "--config",
        type=pathlib.Path,
        default=None,
        metavar="FILE",
        help="load settings from FILE instead of discovering .check_rst.toml/pyproject.toml in the working directory",
    )
    parser.add_argument(
        "--no-config",
        action="store_true",
        help="skip config discovery; incompatible with --config",
    )
    parser.add_argument(
        "--sphinx-src",
        type=pathlib.Path,
        default=None,
        metavar="DIR",
        help=(
            "Sphinx source tree; enables verified Phase 2/3 against it, never auto-detected. "
            "omit for heuristic Phase 2 and no Phase 3"
        ),
    )
    parser.add_argument(
        "--build-dir",
        type=pathlib.Path,
        default=None,
        metavar="DIR",
        help="Sphinx output directory; a temp dir is used and removed if omitted. Requires --sphinx-src",
    )
    # CR-43 (D9a): include roles, repeatable, added to the configured ones.
    # check_rst expands each pattern itself, so a command-line glob is quoted.
    parser.add_argument(
        "--standalone",
        action="append",
        default=[],
        metavar="PATTERN",
        help="matching files are also standalone (repeatable)",
    )
    parser.add_argument(
        "--fragment",
        action="append",
        default=[],
        metavar="PATTERN",
        help="matching files have an unseen includer (repeatable)",
    )


def _add_no_toctree_flag(parser: argparse.ArgumentParser, *, check: bool = False) -> None:
    """--no-toctree — shared by every verb whose structure/model can recurse toctrees."""
    parser.add_argument(
        "--no-toctree",
        action="store_true",
        help=(
            "omit toctree expansion from reported structure only in verified mode; "
            "verified setup, include contexts, and incoming references remain complete; "
            "not a performance option; requires --format=json because text reports "
            "cannot mark the omission"
            if check
            else "default recurses fully; omit toctree expansion from reported structure only in verified mode; "
            "verified setup, include contexts, and incoming references remain complete; "
            "not a performance option"
        ),
    )


def _add_scope_flags(parser: argparse.ArgumentParser, *, outline: bool = False) -> None:
    """--recursive/--git-scope/--exclude — shared by check/fix/diff/outline."""
    parser.add_argument(
        "--recursive",
        action="store_true",
        help="treat each positional argument as a directory, discover *.rst under it; whole-file, like explicit files",
    )
    parser.add_argument(
        "--git-scope",
        action="store_true",
        help=(
            "select files through Git; show whole-document structure; findings use changed-line scope"
            "; requires at least one file"
            if outline
            else "treat positional files as a Git allowlist; findings use changed-line scope"
        ),
    )
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="PATTERN",
        help="with --recursive, skip discovered files matching PATTERN (pathlib.PurePath.match); repeatable",
    )


_QUIET_HELP = "suppress progress output; findings and the final summary line still print"


def _add_quiet_flag(parser: argparse.ArgumentParser) -> None:
    """--quiet, on its own — shared by every verb that has it (check/fix/
    diff/outline via _add_quiet_verbose_words below, and list-table, which
    needs --quiet without --verbose/--word-samples since it runs no Phase 1
    lint pass of its own). One wording, sourced from _QUIET_HELP, so the
    two call sites can't drift the way they once did (found by code
    review: list-table's own copy had silently lost "findings and")."""
    parser.add_argument("--quiet", action="store_true", help=_QUIET_HELP)


def _add_quiet_verbose_words(parser: argparse.ArgumentParser) -> None:
    """--quiet/--verbose/--word-samples — shared by check/fix/diff/outline."""
    verbosity = parser.add_mutually_exclusive_group()
    verbosity.add_argument(
        "--verbose",
        action="store_true",
        help="extra detail on bold/rubric WARNINGs, plus footer and outline statistics",
    )
    verbosity.add_argument("--quiet", action="store_true", help=_QUIET_HELP)
    parser.add_argument(
        "--word-samples",
        type=int,
        default=None,
        metavar="N",
        help="entries in the top/rare prose words lines; default 10 under --verbose, else omitted. 0 disables",
    )


def _add_max_output_lines(parser: argparse.ArgumentParser) -> None:
    """--max-output-lines — kept as its own helper (not folded into the
    quiet/verbose/words group) because diff's parser deliberately never
    defines it: a truncated patch could look complete or applicable."""
    parser.add_argument(
        "--max-output-lines",
        type=int,
        default=None,
        metavar="N",
        help="cap the report at N lines (>= 2); exit status is unaffected and final status is always shown",
    )


def _add_report_filters(parser: argparse.ArgumentParser) -> None:
    """--no-warnings/--skip-fixable/--no-adornments/--no-directives — shared
    by check/fix/diff/outline."""
    parser.add_argument(
        "--no-warnings",
        action="store_true",
        help="hide WARNING-level findings; the summary reports how many were suppressed",
    )
    parser.add_argument(
        "--skip-fixable",
        action="store_true",
        help="suppress findings fix would resolve automatically; non-fixable ERRORs and WARNINGs stay visible",
    )
    parser.add_argument(
        "--no-adornments",
        action="store_true",
        help="skip title geometry, hierarchy, and single-title checks and fixes; Phase 0 byte hygiene remains enabled",
    )
    parser.add_argument(
        "--no-directives",
        action="store_true",
        help=(
            "skip pseudo-heading warnings (standalone bold, bold paragraph openers, rubric) and the "
            "mistyped-directive warning, from display and counts; nested-markup and homoglyph warnings stay"
        ),
    )


def _build_full_parent(*, outline: bool = False) -> argparse.ArgumentParser:
    """Shared parent for the four verbs built on the roadmap's 'full' shape:
    check, fix, diff, outline."""
    parent = argparse.ArgumentParser(add_help=False)
    parent.add_argument(
        "files",
        nargs="*",
        type=pathlib.Path,
        help="RST files to process in full; omit to auto-detect changed/untracked *.rst files",
    )
    _add_scope_flags(parent, outline=outline)
    _add_quiet_verbose_words(parent)
    _add_report_filters(parent)
    return parent


def _build_list_table_parent() -> argparse.ArgumentParser:
    """Parent for list-table: files + scope flags (--recursive/--git-
    scope/--exclude) + --quiet, but none of check/fix/diff/outline's
    report-filter or --word-samples flags — this verb runs no Phase 1
    lint pass of its own, only the table conversion itself."""
    parent = argparse.ArgumentParser(add_help=False)
    parent.add_argument(
        "files",
        nargs="*",
        type=pathlib.Path,
        help="files to convert tables in, checked in full; omit to auto-detect changed/untracked *.rst",
    )
    _add_scope_flags(parent)
    _add_quiet_flag(parent)
    parent.add_argument(
        "--apply",
        action="store_true",
        help="write converted files; default previews a diff",
    )
    parent.add_argument(
        "--only",
        type=int,
        action="append",
        default=[],
        metavar="N",
        help="convert only the Nth table shown by outline (1-based); repeatable, default considers every table",
    )
    parent.add_argument(
        "--skip",
        type=int,
        action="append",
        default=[],
        metavar="N",
        help="exclude the Nth table shown by outline (1-based) from conversion; repeatable",
    )
    return parent


def _build_mutating_parent() -> argparse.ArgumentParser:
    """Shared parent for fix/diff only: --fast plus the three editorial
    fixers that require full parsing (and are therefore rejected by --fast,
    same as they're absent from check/outline entirely)."""
    parent = argparse.ArgumentParser(add_help=False)
    parent.add_argument(
        "--fast",
        action="store_true",
        help="parser-free Phase 0 hygiene and Phase 1 adornment/hierarchy only; no lint, statistics, or Sphinx",
    )
    parent.add_argument(
        "--normalize-blank-lines",
        action="store_true",
        help="collapse leading/repeated separator blank lines, tree-verified; opt-in, rejected under --fast",
    )
    parent.add_argument(
        "--collapse-title-spaces",
        action="store_true",
        help="collapse internal space runs in section-title text, tree-verified; opt-in, rejected under --fast",
    )
    parent.add_argument(
        "--single-space-prose",
        action="store_true",
        help="single-ASCII-space policy for eligible prose, tree-verified; opt-in, rejected under --fast",
    )
    return parent


# Attribute names a --fast allowlist scan must never flag regardless of
# `allowed`: mode identity is structural (implied by which verb/flag was
# used), not a value the allowlist check is meant to police.
_MODE_IDENTITY_ATTRS = frozenset({"command", "fix", "diff", "fix_only", "diff_only", "fast"})


# Preserves the pre-redesign asymmetry between the former --fix-only and --diff-only
# allowlists in the now-deleted _validate_cli_args (cli.py, pre-redesign):
# fix's allows verbose/max_output_lines, diff's does not.
_FAST_ALLOWLIST: dict[str, frozenset[str]] = {
    "fix": frozenset(
        {
            "files",
            "config",
            "no_config",
            "git_scope",
            "no_adornments",
            "recursive",
            "exclude",
            "standalone",
            "fragment",
            "quiet",
            "verbose",
            "max_output_lines",
        }
    ),
    "diff": frozenset(
        {
            "files",
            "config",
            "no_config",
            "git_scope",
            "no_adornments",
            "recursive",
            "exclude",
            "standalone",
            "fragment",
            "quiet",
        }
    ),
}


def _cli_fail(message: str) -> NoReturn:
    """Report one CLI validation failure and exit 1 — the shared shape
    every per-verb validator below used to hand-roll inline (found by
    code review: ~12 duplicated print(f\"check_rst: ...\"); raise
    SystemExit(1) pairs). Distinct from _config_error: that one labels
    failures by config source (--config path or discovered file); this
    one is for argparse-level argument validation, with no such label."""
    print(f"check_rst: {message}")
    raise SystemExit(1)


def _validate_fast_allowlist(args: argparse.Namespace, verb: str) -> None:
    """--fast is self-contained, as the former --fix-only/--diff-only flags were:
    reject anything not on that verb's own allowlist (_FAST_ALLOWLIST)."""
    allowed = _FAST_ALLOWLIST[verb]
    values = vars(args)
    incompatible = [
        name
        for name, value in values.items()
        if name not in allowed and name not in _MODE_IDENTITY_ATTRS and _argument_is_set(value)
    ]
    if incompatible:
        _cli_fail(
            f"{verb} --fast is self-contained — incompatible "
            f"argument(s): {', '.join('--' + name.replace('_', '-') for name in incompatible)}"
        )


def _validate_config_flags(args: argparse.Namespace) -> None:
    """--no-config and --config are mutually exclusive — asking to both
    explicitly load a config file and skip config loading is a
    contradiction, not a request either flag alone could satisfy."""
    if args.no_config and args.config is not None:
        _cli_fail("--no-config is incompatible with --config")


def _validate_full_scope_args(args: argparse.Namespace) -> None:
    """--exclude/--git-scope/--recursive peer-flag rules shared by every verb
    built on _build_full_parent (check/fix/diff/outline) — legitimate peers
    on one parser, not expressible in argparse itself. Preserves the exact
    checks and messages from the now-deleted _validate_cli_args."""
    if args.exclude and not args.recursive:
        _cli_fail("--exclude requires --recursive")
    if args.git_scope:
        if args.recursive:
            _cli_fail("--git-scope is incompatible with --recursive")
        if not args.files:
            _cli_fail("--git-scope requires at least one file")


class _TopLevelParser(argparse.ArgumentParser):
    """The top-level parser, which names a global option written after COMMAND.

    Global options are defined only before COMMAND.  Written after it,
    argparse reports them as unrecognized arguments and may have consumed
    their value as a FILE, so its own message points at valid arguments
    (CR-35).  The hint is appended to argparse's message; the exit status
    stays 2.
    """

    def error(self, message: str) -> NoReturn:
        prefix = "unrecognized arguments: "
        if message.startswith(prefix):
            global_options = {
                option
                for action in self._actions
                if not isinstance(action, argparse._HelpAction | argparse._SubParsersAction)
                for option in action.option_strings
            }
            misplaced = list(
                dict.fromkeys(
                    token.partition("=")[0]
                    for token in message[len(prefix) :].split()
                    if token.partition("=")[0] in global_options
                )
            )
            if misplaced:
                names = " and ".join(misplaced) if len(misplaced) <= 2 else ", ".join(misplaced)
                verb, noun, pronoun = (
                    ("is", "a global option", "it") if len(misplaced) == 1 else ("are", "global options", "them")
                )
                message = f"{message} — {names} {verb} {noun}: write {pronoun} before COMMAND"
        super().error(message)


def _build_cli_parser() -> argparse.ArgumentParser:
    """Build the subcommand argparse parser.

    Every subparser is backfilled with _CLI_ATTR_DEFAULTS so the untouched
    _main() pipeline body can read any args.<name> regardless of verb.
    """
    parser = _TopLevelParser(
        prog="check_rst",
        description=_TOP_LEVEL_HELP,
        epilog=_TOP_LEVEL_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--version",
        action="version",
        version=_VERSION_BANNER,
        help="show version, copyright, and license, then exit",
    )
    parser.add_argument(
        "--contract-version",
        action="version",
        version=str(_CLI_CONTRACT_VERSION),
        help="show the integer CLI contract version, then exit",
    )
    _add_project_flags(parser)
    # Subcommands keep the plain parser: unrecognized arguments are reported
    # by the top-level parser, whose error names misplaced global options.
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND", parser_class=argparse.ArgumentParser)

    full = _build_full_parent()
    outline_full = _build_full_parent(outline=True)
    mutating = _build_mutating_parent()

    check_p = sub.add_parser(
        "check",
        parents=[full],
        help="check .rst files against project formatting rules",
        description="Reviewer/auditor role: Phase 0 hygiene, Phase 1 lint, Phase 2 Sphinx structure, Phase 3 build.",
        epilog=_DOCUMENTATION_EPILOG,
    )
    check_p.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        help="text (default) or json: complete document model as one object, nothing else on stdout",
    )
    _add_no_toctree_flag(check_p, check=True)
    _add_max_output_lines(check_p)
    check_p.set_defaults(**_CLI_ATTR_DEFAULTS)

    fix_p = sub.add_parser(
        "fix",
        parents=[full, mutating],
        help="apply auto-fixable corrections in-place",
        description=(
            "Modifier role: byte hygiene and adornment/hierarchy geometry, in-place. "
            "Rejects the whole selection before writing on any unresolved Git merge entry. "
            "--fast skips lint, statistics, and Sphinx."
        ),
        epilog=_DOCUMENTATION_EPILOG,
    )
    _add_max_output_lines(fix_p)
    fix_p.set_defaults(**_CLI_ATTR_DEFAULTS)
    fix_p.set_defaults(fix=True)

    diff_p = sub.add_parser(
        "diff",
        parents=[full, mutating],
        help="print unified diff of what fix would change",
        description=(
            "Reviewer/auditor role, read-only: preview what fix would change. "
            "--fast previews only byte hygiene and title structure.\n"
            "--max-output-lines is intentionally unavailable:\n"
            "a truncated patch could look complete or applicable; narrow the file scope instead."
        ),
        epilog=_DOCUMENTATION_EPILOG,
    )
    diff_p.set_defaults(**_CLI_ATTR_DEFAULTS)
    diff_p.set_defaults(diff=True)

    outline_p = sub.add_parser(
        "outline",
        parents=[outline_full],
        help="print each file's section structure (structure-only by default)",
        description=(
            "Reader role: this file's section tree and complete physical ranges, navigable without a linear read. "
            "Structure-only by default; --with-findings restores the complete validation report. "
            "Structure is always whole-document; validation ERRORs still make outline exit 1. "
            "It refuses if include contexts disagree or cannot be judged (exit 1). "
            "Verified Sphinx mode writes to the build directory."
        ),
        epilog=_DOCUMENTATION_EPILOG,
    )
    outline_p.add_argument(
        "--with-findings",
        action="store_true",
        help=(
            "show the complete validation report — every finding, the phase banners, and runtime "
            "provenance — with the structure; findings are counted either way"
        ),
    )
    outline_p.add_argument(
        "--outline-depth",
        type=int,
        default=None,
        metavar="N",
        help="show only entries at nesting depth <= N; hidden entries are counted, never silently dropped",
    )
    outline_p.add_argument(
        "--sections-only",
        action="store_true",
        help="show only headings, every leaf kind hidden regardless of depth; composes with --outline-depth",
    )
    _add_no_toctree_flag(outline_p)
    _add_max_output_lines(outline_p)
    outline_p.set_defaults(**_CLI_ATTR_DEFAULTS)
    outline_p.set_defaults(outline=True)

    compare_p = sub.add_parser(
        "compare",
        help="compare semantic changes between Git states or saved snapshots",
        description=(
            "Reader/reviewer role: report Git facts and semantic ownership for changes that already exist. "
            "Defaults to HEAD -> worktree; differences are observational and exit zero."
        ),
        epilog=_DOCUMENTATION_EPILOG,
    )
    states = compare_p.add_mutually_exclusive_group()
    states.add_argument("--staged", action="store_true", help="compare HEAD to the index")
    states.add_argument("--unstaged", action="store_true", help="compare the index to the worktree")
    states.add_argument("--from", dest="from_revision", metavar="REV", help="old Git revision")
    states.add_argument(
        "--snapshots",
        nargs=2,
        type=pathlib.Path,
        metavar=("OLD.json", "NEW.json"),
        help="compare two self-contained check --format=json artifacts",
    )
    compare_p.add_argument("--to", dest="to_revision", metavar="REV", help="new Git revision; requires --from")
    compare_p.add_argument("--patch", action="store_true", help="append the full Git patch")
    compare_p.add_argument(
        "-U",
        "--unified",
        type=int,
        default=None,
        metavar="N",
        help="show a patch with N context lines; implies --patch (default: 3)",
    )
    compare_p.add_argument("files", nargs="*", type=pathlib.Path, metavar="FILE")
    compare_p.set_defaults(**_CLI_ATTR_DEFAULTS)
    compare_p.set_defaults(compare=True)

    refs_p = sub.add_parser(
        "refs",
        help="per-file references or exact uses of a label",
        description=(
            "Reader role: with FILE, report its outgoing targets and incoming document-level references; "
            "with --target LABEL, report exact uses of that resolved Sphinx label across the project. "
            "Uses the live Sphinx environment, never objects.inv. Requires --sphinx-src. "
            "Verified Sphinx mode writes to the build directory."
        ),
        epilog=_DOCUMENTATION_EPILOG,
    )
    refs_p.add_argument("file", nargs="?", type=pathlib.Path, metavar="FILE")
    refs_p.add_argument("--target", metavar="LABEL", help="show exact uses of one Sphinx label across the project")
    refs_p.set_defaults(**_CLI_ATTR_DEFAULTS)

    targets_p = sub.add_parser(
        "targets",
        help="list or locate valid Sphinx cross-reference targets",
        description=(
            "Reader role: bounded project-wide :ref: labels and :doc: names from the live Sphinx registry. "
            "Verified Sphinx mode writes to the build directory."
        ),
        epilog=_DOCUMENTATION_EPILOG,
    )
    targets_p.add_argument("pattern", nargs="?", metavar="PATTERN", help="case-insensitive substring of name or title")
    targets_p.add_argument("--exact", metavar="NAME", help="show the definition and destination of one exact target")
    targets_p.add_argument(
        "--limit", type=int, default=30, metavar="N", help="maximum inventory rows; report omissions"
    )
    targets_p.set_defaults(**_CLI_ATTR_DEFAULTS)

    context_p = sub.add_parser(
        "context",
        help="targeted pre-edit briefing for one entry",
        description=(
            "Reader role: a pre-edit briefing for one exact entry — an explicit label, a stable id, "
            "a generated selector, or an exact title/term/caption/preview. Use this when the entry is known "
            "instead of searching raw markup. Never guesses among multiple exact matches, and refuses when "
            "include contexts disagree or cannot be judged. Verified Sphinx mode writes to the build directory."
        ),
        epilog=_DOCUMENTATION_EPILOG,
    )
    context_p.add_argument("entry", metavar="ENTRY")
    context_p.add_argument("file", type=pathlib.Path, metavar="FILE")
    _add_no_toctree_flag(context_p)
    context_p.set_defaults(**_CLI_ATTR_DEFAULTS)

    list_table_p = sub.add_parser(
        "list-table",
        parents=[_build_list_table_parent()],
        help="convert eligible grid/simple tables to list-table syntax",
        description=(
            "Modifier role: convert eligible grid/simple tables to .. list-table:: syntax. "
            "Default bulk conversion resolves nested tables ancestor-first; merged cells remain "
            "unchanged. Every candidate and combined write is gated by whole-file tree equality. "
            "Runs in bare Docutils mode; Sphinx mode is not used. N counts every table shown by "
            "outline. Dry-run returns 1 when files would change; --apply returns 1 only on errors."
        ),
        epilog=_DOCUMENTATION_EPILOG,
    )
    list_table_p.set_defaults(**_CLI_ATTR_DEFAULTS)

    entitle_p = sub.add_parser(
        "entitle",
        help="wrap a document under a new top-level title",
        description=(
            "Modifier role: insert NAME as this document's new depth-1 title, demoting its "
            "existing top-level content into NAME's own children, then renormalize the whole "
            "document with the same hierarchy/adornment fixer that fix already uses. One "
            "explicit file, judged alone without Sphinx: a file that may be included, or that "
            "includes a file other than as literal text, is refused."
        ),
        epilog=_DOCUMENTATION_EPILOG,
    )
    entitle_p.add_argument("name", metavar="NAME")
    entitle_p.add_argument("file", type=pathlib.Path, metavar="FILE")
    entitle_p.add_argument(
        "--apply",
        action="store_true",
        help="write the entitled file; default previews a diff",
    )
    _add_quiet_flag(entitle_p)
    entitle_p.set_defaults(**_CLI_ATTR_DEFAULTS)

    hierarchy_p = sub.add_parser(
        "hierarchy",
        help="print the live adornment-character hierarchy",
        description="Print the complete adornment ranking used by checks and fixes for this Docutils runtime.",
        epilog=_DOCUMENTATION_EPILOG,
    )
    hierarchy_p.set_defaults(**_CLI_ATTR_DEFAULTS)

    return parser


def _backfill_post_parse(args: argparse.Namespace) -> None:
    """Fill in the handful of attributes that depend on another just-parsed
    value and so can't be a static set_defaults() — see _build_cli_parser().
    """
    if args.command == "check":
        args.json = args.format == "json"
    elif args.command == "fix":
        args.fix_only = args.fast
    elif args.command == "diff":
        args.diff_only = args.fast
    elif args.command == "outline":
        args.outline_only = not args.with_findings
    elif args.command == "refs":
        args.refs = args.file
    elif args.command == "context":
        args.context, args.files = args.entry, [args.file]
        args.quiet = True  # forced, as the former --context flag did


def _validate_context_args(args: argparse.Namespace) -> None:
    """The two value-level checks that survive from the former --context flag's
    self-contained allowlist (cli.py's now-deleted _validate_cli_args):
    everything else in that allowlist is structural once `context` only
    accepts ENTRY and FILE on its own parser.
    """
    if not args.context.strip():
        _cli_fail("context ENTRY must not be empty")
    if args.files[0].suffix != ".rst":
        _cli_fail("context requires exactly one positional .rst file")


def _validate_outline_args(args: argparse.Namespace) -> None:
    """The one value-level check that survives from the pre-redesign
    --outline-depth rule (cli.py's now-deleted _validate_cli_args): the ">= 1"
    range. The former "requires --outline/--outline-only" half is now
    structural — the flag
    only exists on outline's own parser."""
    if args.outline_depth is not None and args.outline_depth < 1:
        _cli_fail("--outline-depth must be >= 1")


def _validate_check_args(args: argparse.Namespace) -> None:
    """The two value-level checks that survive on check's own parser from
    the pre-redesign _validate_cli_args: --no-toctree's former "requires one
    of --outline/--outline-only/--json/--context" half narrows to "requires
    --format=json" now that check has neither an outline nor a context mode;
    and --max-output-lines' incompatibility with --format=json is the only surviving
    case of that rule now that diff/diff-only/compare/refs/context never
    carry --max-output-lines at all."""
    if args.no_toctree and not args.json:
        _cli_fail("--no-toctree requires --format=json")
    if args.max_output_lines is not None and args.json:
        _cli_fail(
            "--max-output-lines is incompatible with --format=json — structured or copyable output must remain complete"
        )


def _validate_compare_args(args: argparse.Namespace) -> None:
    if args.to_revision is not None and args.from_revision is None:
        _cli_fail("compare --to requires --from")
    if args.unified is not None and args.unified < 0:
        _cli_fail("compare --unified must be >= 0")
    if args.snapshots is not None:
        active = [
            flag
            for flag, value in (
                ("--config", args.config),
                ("--sphinx-src", args.sphinx_src),
                ("--build-dir", args.build_dir),
                ("--patch", args.patch),
                ("--unified", args.unified),
                ("FILE", args.files),
            )
            if _argument_is_set(value)
        ]
        if active:
            _cli_fail(f"compare --snapshots is self-contained — incompatible argument(s): {', '.join(active)}")
    elif args.sphinx_src is not None or args.build_dir is not None:
        _cli_fail("compare Git states does not yet use Sphinx — incompatible argument(s): --sphinx-src/--build-dir")


def _validate_hierarchy_args(args: argparse.Namespace) -> None:
    """hierarchy reports runtime constants and never selects a project.
    --no-config is deliberately not in this rejection list, same reasoning
    as compare --snapshots: it asks the tool NOT to do something
    hierarchy was never going to do anyway (read a project config) — a
    harmless no-op, not an incompatible combination worth rejecting."""
    active = [
        flag
        for flag, value in (
            ("--config", args.config),
            ("--sphinx-src", args.sphinx_src),
            ("--build-dir", args.build_dir),
        )
        if value is not None
    ]
    if active:
        _cli_fail(f"hierarchy is self-contained — incompatible argument(s): {', '.join(active)}")


def _validate_entitle_args(args: argparse.Namespace) -> None:
    """entitle names one explicit file directly and never selects one —
    no Git-scope/recursive selection, no Sphinx environment. It still
    reads the configuration and the include roles, with fast mode's
    semantics, to search for the file's includers (CR-43, D9c), so only
    the Sphinx options are rejected. NAME's own well-formedness
    (empty, multi-line, or indistinguishable from an adornment line) is
    validated once, inside _compute_entitle_lines itself, not duplicated
    here — that keeps the one definition of "a valid title text" in the
    one place that both the CLI and any direct caller go through."""
    active = [
        flag
        for flag, value in (
            ("--sphinx-src", args.sphinx_src),
            ("--build-dir", args.build_dir),
        )
        if value is not None
    ]
    if active:
        _cli_fail(f"entitle does not run Sphinx — incompatible argument(s): {', '.join(active)}")


def _validate_list_table_args(args: argparse.Namespace) -> None:
    """list-table never consults Sphinx — its own conversion and
    validation are bare-docutils only (same as find_tables itself, "no
    verified/heuristic split") — so --sphinx-src/--build-dir are
    incompatible, the same fail-loudly precedent as compare --snapshots rejecting
    the whole project-flag family. --config stays valid: it still roots
    project/Git-scope discovery for this verb's own --recursive/
    --git-scope, unrelated to Sphinx verification."""
    active = [
        flag
        for flag, value in (
            ("--sphinx-src", args.sphinx_src),
            ("--build-dir", args.build_dir),
        )
        if value is not None
    ]
    if active:
        _cli_fail(f"list-table does not use Sphinx — incompatible argument(s): {', '.join(active)}")


def _argument_is_set(value: object) -> bool:
    """Return whether an argparse value represents an explicitly active option."""
    if value is None or value is False:
        return False
    if isinstance(value, list):
        return bool(value)
    return True


def _run_diff_only(
    files: list[pathlib.Path],
    whole_file: bool,
    project_root: pathlib.Path,
    *,
    no_adornments: bool,
    report_paths: ReportPaths,
    include_guards: dict[pathlib.Path, tuple[str, str]] | None = None,
    unjudged_includers: int = 0,
) -> NoReturn:
    """Preview byte hygiene and title structure for ``diff --fast``."""
    # Emit before any patch, which can end with an unterminated hunk line.
    _print_unjudged_includer_status(unjudged_includers, verb="diff", possible=True)
    preview_changes = 0
    errors = 0
    for path in files:
        filename = report_paths.file(path)
        guard = (include_guards or {}).get(path.resolve())
        try:
            plan = _plan_fix(
                path,
                whole_file,
                include_structure=not no_adornments,
                project_root=project_root,
                include_guard=guard[1] if guard is not None else None,
                include_guard_kind=guard[0] if guard is not None else None,
            )
        except UnicodeDecodeError as exc:
            err_line = exc.object.count(b"\n", 0, exc.start) + 1
            _emit_report_line(
                f"{filename}:{err_line}: ERROR: not valid UTF-8 ({exc.reason} at byte offset {exc.start})",
                "ERROR",
            )
            errors += 1
            continue
        except OSError as exc:
            _emit_report_line(f"check_rst: {filename}: ERROR: cannot read input: {report_paths.error(exc)}", "ERROR")
            errors += 1
            continue
        except RuntimeError as exc:
            # The same report fix --fast gives for a plan that fails its
            # convergence check: an ERROR line, never a traceback.
            _emit_report_line(f"check_rst: {filename}: ERROR: {exc}", "ERROR")
            errors += 1
            continue
        errors += _report_refusals([plan], report_paths)
        preview = render_plan_diff(plan)
        if preview:
            print(preview, end="")
            preview_changes += 1
    _emit_final_status(
        f"check_rst: {len(files)} file(s) checked, {errors} error(s), {preview_changes} file(s) would change"
    )
    sys.exit(1 if errors or preview_changes else 0)


def _run_snapshot_comparison(args: argparse.Namespace) -> NoReturn:
    old_path, new_path = args.snapshots
    old_data = _load_json_dump(old_path)
    new_data = _load_json_dump(new_path)
    print(_format_json_diff(_diff_json_dumps(old_data, new_data)))
    raise SystemExit(0)


def _selected_git_states(args: argparse.Namespace) -> tuple[_comparison.GitState, _comparison.GitState]:
    if args.staged:
        return _comparison.GitState.revision_state("HEAD"), _comparison.GitState.index()
    if args.unstaged:
        return _comparison.GitState.index(), _comparison.GitState.worktree()
    if args.from_revision is not None:
        old = _comparison.GitState.revision_state(args.from_revision)
        new = (
            _comparison.GitState.revision_state(args.to_revision)
            if args.to_revision is not None
            else _comparison.GitState.worktree()
        )
        return old, new
    return _comparison.GitState.revision_state("HEAD"), _comparison.GitState.worktree()


def _hunk_count(comparison: _comparison.GitComparison) -> int:
    return sum(len(change.hunks) for change in comparison.files)


def _git_section_dump(
    comparison: _comparison.GitComparison,
    project_root: pathlib.Path,
    *,
    old_side: bool,
) -> dict[str, Any]:
    files: list[dict[str, Any]] = []
    for change in comparison.files:
        path = change.old_path if old_side else change.new_path
        text = change.old_text if old_side else change.new_text
        if path is None or text is None:
            continue
        owners = _comparison._section_owners(project_root, path, text)
        files.append(
            {
                "path": path,
                "outline": [
                    {"id": owner.id, "depth": owner.depth, "char": owner.char, "form": owner.form} for owner in owners
                ],
                "findings": [],
            }
        )
    return {
        "schema_version": 1,
        "mode": "parser-effective",
        "runtime": {"check_rst": {"version": __version__, "contract_version": _CLI_CONTRACT_VERSION}},
        "files": files,
        "summary": {"files_checked": len(files), "errors": 0, "warnings": 0},
    }


def _run_git_comparison(args: argparse.Namespace, project_root: pathlib.Path) -> NoReturn:
    old, new = _selected_git_states(args)
    paths = tuple(args.files)
    try:
        comparison = _comparison.assign_hunk_owners(
            _comparison.compare_git_states(project_root, old, new, paths=paths),
            project_root,
        )
        staged_hunks: int | None = None
        unstaged_hunks: int | None = None
        staged_comparison: _comparison.GitComparison | None = None
        unstaged_comparison: _comparison.GitComparison | None = None
        if not args.staged and not args.unstaged and args.from_revision is None:
            staged_comparison = _comparison.compare_git_states(
                project_root,
                _comparison.GitState.revision_state("HEAD"),
                _comparison.GitState.index(),
                paths=paths,
            )
            unstaged_comparison = _comparison.compare_git_states(
                project_root,
                _comparison.GitState.index(),
                _comparison.GitState.worktree(),
                paths=paths,
            )
            staged_hunks = _hunk_count(staged_comparison)
            unstaged_hunks = _hunk_count(unstaged_comparison)
        print(
            _comparison.format_git_comparison(
                comparison,
                staged_hunks=staged_hunks,
                unstaged_hunks=unstaged_hunks,
            )
        )
        section_report = _format_section_comparison(
            _diff_json_dumps(
                _git_section_dump(comparison, project_root, old_side=True),
                _git_section_dump(comparison, project_root, old_side=False),
            )
        )
        if section_report:
            print(section_report)
        if staged_comparison is not None and unstaged_comparison is not None:
            source_report = _comparison.format_git_change_sources(
                staged_comparison,
                unstaged_comparison,
            )
            if source_report:
                print(source_report)
        if args.patch or args.unified is not None:
            print()
            print(
                _comparison.git_patch_text(
                    project_root,
                    old,
                    new,
                    paths=paths,
                    context_lines=args.unified if args.unified is not None else 3,
                ),
                end="",
            )
    except (KeyError, OSError, RuntimeError, UnicodeError, ValueError) as exc:
        print(f"check_rst: compare: {exc}")
        raise SystemExit(1) from None
    raise SystemExit(0)


def _run_refs(
    args: argparse.Namespace, runtime_metadata: dict[str, Any], sphinx_settings: _SphinxSettings | None
) -> NoReturn:
    """The refs command's self-contained body: one file's outgoing/incoming
    cross-references, always exactly one document, always its own
    throwaway Sphinx build unless --build-dir asks to keep it. Split out
    of _main() alongside the snapshot comparison — same rationale, a clean,
    already fully self-contained branch."""
    if args.sphinx_src is None:
        _require_verified_sphinx("refs")
    assert sphinx_settings is not None
    if (args.refs is None) == (args.target is None):
        _cli_fail("refs requires exactly one of FILE or --target LABEL")
    if args.target is not None and not args.target.strip():
        _cli_fail("refs --target LABEL must not be empty")
    if args.target is not None:
        print(_format_sphinx_settings(sphinx_settings))
        print(_format_runtime(runtime_metadata))
        keep_build = args.build_dir is not None
        build_dir = args.build_dir if keep_build else pathlib.Path(tempfile.mkdtemp(prefix="check_rst_"))
        try:
            with _sphinx_build_lock(build_dir if keep_build else None):
                env, _warning_text = _build_sphinx_env_checked(args.sphinx_src, build_dir, files=[])
                labels = {item.name.casefold(): item for item in project_targets(env) if item.kind == "ref"}
                target = labels.get(args.target.casefold())
                if target is None:
                    print(f"check_rst: no Sphinx label {args.target!r}")
                    if args.target in env.found_docs:
                        path = pathlib.Path(os.path.abspath(env.doc2path(args.target)))
                        cwd = pathlib.Path.cwd()
                        operand = str(path.relative_to(cwd) if path.is_relative_to(cwd) else path)
                        if operand.startswith("-"):
                            operand = f"./{operand}"
                        print(
                            f"hint: list incoming references to the Sphinx document {args.target!r} "
                            f"with check_rst refs {shlex.quote(operand)}"
                        )
                    sys.exit(1)
                print(f"References to {target.name} ({target.docname}#{target.anchor}):")
                uses = find_target_references(env, target.name)
                print("\n".join(f"  {entry}" for entry in uses) if uses else "  (none)")
        finally:
            if not keep_build:
                shutil.rmtree(build_dir, ignore_errors=True)
        sys.exit(0)
    if not args.refs.is_file():
        problem = "No such file or directory" if not args.refs.exists() else "not a regular file"
        print(f"check_rst: {args.refs}: {problem}")
        sys.exit(1)
    if not args.refs.resolve().is_relative_to(args.sphinx_src.resolve()):
        print(f"check_rst: {args.refs}: not part of --sphinx-src {args.sphinx_src}")
        sys.exit(1)
    print(_format_sphinx_settings(sphinx_settings))
    print(_format_runtime(runtime_metadata))
    keep_build = args.build_dir is not None
    build_dir = args.build_dir if keep_build else pathlib.Path(tempfile.mkdtemp(prefix="check_rst_"))
    try:
        with _sphinx_build_lock(build_dir if keep_build else None):
            env, _warning_text = _build_sphinx_env_checked(args.sphinx_src, build_dir, files=[args.refs])
            docname = _docname_for(env, args.refs)
            if docname is None:
                print(f"check_rst: {args.refs}: not part of the --sphinx-src project")
                sys.exit(1)
            outgoing = find_references(env, docname)
            incoming = find_incoming_references(env, docname)
            print(_format_references(args.refs, outgoing, incoming))
    finally:
        if not keep_build:
            shutil.rmtree(build_dir, ignore_errors=True)
    sys.exit(0)


def _run_targets(
    args: argparse.Namespace, runtime_metadata: dict[str, Any], sphinx_settings: _SphinxSettings | None
) -> NoReturn:
    if args.sphinx_src is None:
        _require_verified_sphinx("targets")
    assert sphinx_settings is not None
    if args.limit < 1:
        _cli_fail("targets --limit must be >= 1")
    if args.exact is not None and args.pattern is not None:
        _cli_fail("targets PATTERN and --exact NAME are incompatible")
    print(_format_sphinx_settings(sphinx_settings))
    print(_format_runtime(runtime_metadata))
    keep_build = args.build_dir is not None
    build_dir = args.build_dir if keep_build else pathlib.Path(tempfile.mkdtemp(prefix="check_rst_targets_"))
    try:
        with _sphinx_build_lock(build_dir if keep_build else None):
            env, _warning_text = _build_sphinx_env_checked(args.sphinx_src, build_dir, files=[])
            records = project_targets(env)
            if args.exact is not None:
                matches = [record for record in records if record.name.casefold() == args.exact.casefold()]
                if not matches:
                    print(f"check_rst: no Sphinx target {args.exact!r}")
                    sys.exit(1)
                for record in matches:
                    path, line = target_location(env, record)
                    location = path.relative_to(args.sphinx_src) if path.is_relative_to(args.sphinx_src) else path
                    if record.kind == "doc":
                        print(f"doc {record.name}: {location} -> {record.docname}")
                    else:
                        line_text = str(line) if line else "unknown line"
                        print(f"ref {record.name}: {location}:{line_text} -> {record.docname}#{record.anchor}")
                    if record.title:
                        print(f"  title: {record.title}")
            else:
                pattern = (args.pattern or "").casefold()
                matches = [
                    record
                    for record in records
                    if pattern in record.name.casefold() or pattern in record.title.casefold()
                ]
                print(f"Targets: {len(matches)} match(es)")
                for record in matches[: args.limit]:
                    title = f" — {record.title}" if record.title else ""
                    destination = f"{record.docname}#{record.anchor}" if record.anchor else record.docname
                    print(f"  {record.kind} {record.name} -> {destination}{title}")
                omitted = len(matches) - args.limit
                if omitted > 0:
                    print(f"  ({omitted} suppressed; narrow PATTERN or raise --limit)")
    finally:
        if not keep_build:
            shutil.rmtree(build_dir, ignore_errors=True)
    sys.exit(0)


def _discover_and_validate_files(
    args: argparse.Namespace, project_root: pathlib.Path
) -> tuple[list[pathlib.Path], bool, ReportPaths]:
    """Resolve which files this run operates on, then validate the complete
    selection before any check or fixer touches disk. Split out of _main()
    (found by code review: _main was a single ~1000-line function with no
    seams) — recursive/git-scope/explicit-file selection, then de-dup by
    resolved path, then the invalid-file/foreign-file(--sphinx-src)/
    unresolved-merge checks every verb past this point depends on having
    already passed. Returns the files, scope flag and report labels.
    Every early-exit path calls sys.exit itself — a typo or unresolved conflict must abort
    atomically, never report partial progress (the precedent of the former
    --fix-only flag, now fix --fast, preserved via the _print_fix_only_status
    calls below). Report paths are kept separately from selected inputs."""
    display_root = None
    if args.recursive:
        # A directory scope is just as deliberate as naming files — always
        # checked in full. Validate every directory up front (fail loudly on
        # a typo, same precedent as --sphinx-src) before discovering anything.
        if not args.files:
            print("check_rst: --recursive requires at least one directory")
            if args.fix_only:
                _print_fix_only_status(0, 1, 0)
            sys.exit(1)
        for d in args.files:
            if not d.is_dir():
                print(f"check_rst: --recursive argument is not a directory: {d}")
                if args.fix_only:
                    _print_fix_only_status(0, 1, 0)
                sys.exit(1)

        discovered: set[pathlib.Path] = set()
        for d in args.files:
            discovered.update(d.rglob("*.rst"))
        for pattern in args.exclude:
            discovered = {f for f in discovered if not f.match(pattern)}
        files = sorted(discovered)
        whole_file = True

        if not files:
            print("check_rst: no .rst files found under the given directories — nothing to do")
            if args.fix_only:
                _print_fix_only_status(0, 0, 0)
            sys.exit(0)
    else:
        # An existing directory is a scope request, not an ignorable non-RST
        # file: fail before filtering so a mixed list cannot pass partially.
        # Other non-.rst entries remain silent drops, which keeps the raw
        # output of "git diff --name-only HEAD" safe.
        if args.files:
            raw_files: list[pathlib.Path] = args.files
        elif args.command in {"check", "fix", "diff"} and not args.json:
            display_root, raw_files = _helpers._changed_rst_selection(project_root)
        else:
            raw_files = _helpers._changed_rst_files(project_root)
        for path in args.files:
            if path.is_dir():
                _cli_fail(f"{path} is a directory: use --recursive to check the .rst files under it")
        files = [f for f in raw_files if f.suffix == ".rst"]
        if not files:
            msg = "no .rst files in the list" if args.files else "no changed .rst files"
            print(f"check_rst: {msg} — nothing to do")
            if args.fix_only:
                _print_fix_only_status(0, 0, 0)
            sys.exit(0)

        if args.git_scope:
            # Validate the allowlist before intersecting it with status: an
            # outside/missing sibling must abort atomically, never disappear
            # merely because Git could not have reported it as changed.
            invalid_files = [path for path in files if not path.is_file()]
            if invalid_files:
                for path in invalid_files:
                    problem = "file not found" if not path.exists() else "not a regular file"
                    print(f"check_rst: {path}: {problem}")
                if args.fix_only:
                    _print_fix_only_status(len(files), len(invalid_files), 0)
                sys.exit(1)
            worktree_root = _git_worktree_root(project_root).resolve()
            outside = [path for path in files if not path.resolve().is_relative_to(worktree_root)]
            if outside:
                for path in outside:
                    print(f"check_rst: {path}: outside the selected Git worktree {worktree_root}")
                if args.fix_only:
                    _print_fix_only_status(len(files), len(outside), 0)
                sys.exit(1)
            changed = {path.resolve() for path in _helpers._changed_rst_files(project_root)}
            files = [path for path in files if path.resolve() in changed]
            if not files:
                print("check_rst: no selected changed .rst files — nothing to do")
                if args.fix_only:
                    _print_fix_only_status(0, 0, 0)
                sys.exit(0)
            whole_file = False
        else:
            # Naming files explicitly is a deliberate "check this"
            # instruction, so they're checked in full. Auto-detected files
            # stay scoped to lines changed since HEAD.
            whole_file = bool(args.files)

    # The same file may be named through relative/absolute aliases or through
    # overlapping selection inputs.  One invocation checks each physical path
    # once, preserving the first spelling for user-facing output.
    unique_files: dict[pathlib.Path, pathlib.Path] = {}
    for path in files:
        unique_files.setdefault(path.resolve(), path)
    files = list(unique_files.values())
    report_paths = DEFAULT_REPORT_PATHS
    if display_root is not None:
        labels = {path: path.relative_to(display_root).as_posix() for path in files}
        report_paths = ReportPaths(
            project_root.resolve(), labels, {physical: labels[path] for physical, path in unique_files.items()}
        )

    # Validate the complete input set before starting any check or fixer.
    # Positional files are one requested operation: a typo must not allow
    # partial lint/build output, or (under --fix) mutate the valid siblings
    # before eventually reporting that another input never existed.
    invalid_files = [path for path in files if not path.is_file()]
    if invalid_files:
        for path in invalid_files:
            problem = "file not found" if not path.exists() else "not a regular file"
            print(f"check_rst: {report_paths.file(path)}: {problem}")
        if args.fix_only:
            _print_fix_only_status(len(files), len(invalid_files), 0)
        sys.exit(1)

    unmerged_files = _unmerged_files(files)
    if unmerged_files:
        for path in unmerged_files:
            print(
                f"check_rst: {report_paths.file(path)}: unresolved Git merge conflict — resolve before checking or fixing"
            )
        if args.fix_only:
            _print_fix_only_status(len(files), len(unmerged_files), 0)
        sys.exit(1)

    return files, whole_file, report_paths


def _require_verified_sphinx(option: str) -> NoReturn:
    """Shared failure for any option that needs verified Sphinx mode but
    --sphinx-src (directly or via --config) was never supplied."""
    print(
        f"check_rst: {option} requires verified Sphinx mode — "
        "pass --sphinx-src DIR or --config FILE whose check_rst "
        "settings declare sphinx-src"
    )
    raise SystemExit(1)


def _main() -> None:
    parser = _build_cli_parser()
    args = parser.parse_args()
    explicit_quiet = args.quiet
    _backfill_post_parse(args)
    explicit_sphinx_src = args.sphinx_src is not None
    explicit_build_dir = args.build_dir is not None
    _hints_shown.clear()  # once per RUN, not carried over between main() calls
    _validate_config_flags(args)
    if args.max_output_lines is not None and args.max_output_lines < 2:
        print("check_rst: --max-output-lines must be >= 2")
        raise SystemExit(1)
    # Per-verb validation replacing the old flat-CLI's hand-written
    # incompatibility matrix (docs/roadmap.rst, "Subcommands: flag-soup
    # incompatibilities become verbs") — _validate_full_scope_args is safe
    # unconditionally: --recursive/--git-scope/--exclude default to
    # False/False/[] on every verb that doesn't define them, so it no-ops
    # there. The rest are scoped to the one verb whose parser can actually
    # make them non-default.
    _validate_full_scope_args(args)
    if args.command == "check":
        _validate_check_args(args)
    elif args.command in ("fix", "diff") and args.fast:
        _validate_fast_allowlist(args, args.command)
    elif args.command == "outline":
        _validate_outline_args(args)
    elif args.command == "context":
        _validate_context_args(args)
    elif args.command == "compare":
        _validate_compare_args(args)
    elif args.command == "hierarchy":
        _validate_hierarchy_args(args)
    elif args.command == "entitle":
        _validate_entitle_args(args)
    elif args.command == "list-table":
        _validate_list_table_args(args)

    if args.command == "compare" and args.snapshots is not None:
        _run_snapshot_comparison(args)
    if args.command == "hierarchy":
        _run_hierarchy()

    if args.word_samples is not None and args.word_samples < 0:
        print("check_rst: --word-samples must be >= 0")
        sys.exit(1)
    # Resolved sample count for top/rare prose words, footer and JSON alike
    # (Max, 2026-07-20): explicit --word-samples always wins and promotes
    # the lines at any verbosity level; otherwise --verbose defaults to 10;
    # otherwise 0 — meaning the stopword/stemmer computation is skipped
    # entirely, not merely hidden.
    word_samples = args.word_samples if args.word_samples is not None else (10 if args.verbose else 0)

    if args.outline_only:
        args.outline = True
        args.quiet = True

    if args.json:
        args.quiet = True

    if args.context is not None:
        args.quiet = True

    suppress_findings = args.outline_only or args.json

    # Per-repo config fills only what the CLI left unset — CLI always wins.
    # The TOML and schema are always validated; an overridden path value is
    # never applied or checked for conf.py/directory existence. --no-config
    # skips discovery entirely — even a malformed committed file never gets
    # read, let alone validated, when the run explicitly opts out.
    with _timing.PHASE_TIMINGS.phase(_timing.CONFIGURATION_DISCOVERY):
        loaded_config = (
            LoadedConfig("", _helpers.PROJECT_ROOT.resolve(), {}) if args.no_config else _load_config(args.config)
        )
    config_source = loaded_config.source
    config = loaded_config.values
    project_root = loaded_config.root if args.config is not None else _helpers.PROJECT_ROOT
    config_applied: list[str] = []
    config_inactive: list[str] = []
    # list-table never consults Sphinx (_validate_list_table_args already
    # rejects --sphinx-src/--build-dir as *explicit* flags for this verb,
    # same rationale as --fast) — found by code review: this branch only
    # checked --fast (fix_only/diff_only), so a configured sphinx-src/
    # build-dir was silently APPLIED for list-table too, which then made
    # the later foreign-files/conf.py checks (Sphinx-mode-only) reject an
    # otherwise-valid list-table run. --config itself stays active either
    # way — it still roots project/Git-scope discovery for this verb.
    sphinx_inactive = args.fix_only or args.diff_only or args.command in {"compare", "list-table", "entitle"}
    # CR-43: fast mode and entitle never run Sphinx, but they find includers
    # through a configured source directory (_discovery_sphinx_src).
    discovery_only = args.fix_only or args.diff_only or args.command == "entitle"
    if args.sphinx_src is None and "sphinx-src" in config:
        if sphinx_inactive:
            reason = "--fast" if (args.fix_only or args.diff_only) else args.command
            state = "discovery-only" if discovery_only else "inactive"
            config_inactive.append(f"sphinx-src={config['sphinx-src']} {state} ({reason})")
        else:
            configured = pathlib.Path(config["sphinx-src"]).expanduser()
            args.sphinx_src = configured if configured.is_absolute() else (loaded_config.root / configured).resolve()
            config_applied.append(f"sphinx-src={config['sphinx-src']}")
    if args.build_dir is None and "build-dir" in config:
        if sphinx_inactive:
            reason = "--fast" if (args.fix_only or args.diff_only) else args.command
            config_inactive.append(f"build-dir={config['build-dir']} inactive ({reason})")
        elif args.sphinx_src is None:
            config_inactive.append(f"build-dir={config['build-dir']} inactive (no sphinx-src)")
        else:
            configured = pathlib.Path(config["build-dir"]).expanduser()
            args.build_dir = configured if configured.is_absolute() else (loaded_config.root / configured).resolve()
            config_applied.append(f"build-dir={config['build-dir']}")
    # Check once before the config echo or any verified command can load Sphinx.
    if args.sphinx_src is not None and not sphinx_inactive:
        _sphinx._require_sphinx_version()
    # CR-43 (D9a): configured role patterns are echoed like every other
    # setting: applied by a title-model command, inactive for the others.
    for role in ("standalone", "fragments"):
        patterns = loaded_config.roles.get(role, ())
        if patterns:
            setting = f"{role}={','.join(patterns)}"
            if args.command in _ROLE_COMMANDS:
                config_applied.append(setting)
            else:
                config_inactive.append(f"{setting} inactive ({args.command})")
    if config_source and not args.quiet:
        config_details = [*config_applied, *config_inactive]
        print(
            f"config: {config_source} — "
            + (", ".join(config_details) if config_details else "no option values applied from this file")
        )

    # A discovery-only source decides where a "/" include points, so a typo
    # must not silently change discovery; conf.py is checked for, never run.
    discovery = _discovery_sphinx_src(args, loaded_config) if discovery_only else None
    if discovery is not None and not (discovery / "conf.py").is_file():
        command = "entitle" if args.command == "entitle" else f"{args.command} --fast"
        print(
            f"check_rst: no conf.py found in sphinx-src {discovery} — {command} never runs Sphinx, "
            "but uses its source directory to find includers"
        )
        sys.exit(1)

    if args.command == "compare":
        _run_git_comparison(args, project_root)
    if args.command == "entitle":
        _run_entitle(args, loaded_config)

    runtime_metadata = _runtime_metadata(
        verified=args.sphinx_src is not None,
        word_samples=bool(word_samples),
    )

    if explicit_build_dir and args.sphinx_src is None and not args.diff_only:
        _require_verified_sphinx("--build-dir")

    if args.no_toctree and args.sphinx_src is None:
        _require_verified_sphinx("--no-toctree")
    # The old "--no-toctree requires one of outline/outline-only/json/
    # context" half is now structurally impossible: --no-toctree only
    # exists on check/outline/context's own parsers, and each of those
    # already guarantees the condition on its own (check via
    # _validate_check_args requiring --format=json; outline's own
    # set_defaults(outline=True); context's own args.context backfill) —
    # see docs/roadmap.rst, "Subcommands: flag-soup incompatibilities
    # become verbs".

    # --sphinx-src is a deliberate opt-in to Phase 2; a path given without a
    # conf.py in it is a mistake worth failing on immediately, not silently
    # skipping (see module docstring, "Phase 2 — Sphinx build integrity check").
    if not args.diff_only and args.sphinx_src is not None and not (args.sphinx_src / "conf.py").is_file():
        print(f"check_rst: no conf.py found in --sphinx-src {args.sphinx_src}")
        sys.exit(1)

    if not args.diff_only and args.build_dir is not None:
        existing = args.build_dir
        while not existing.exists() and existing.parent != existing:
            existing = existing.parent
        if not existing.is_dir():
            print(f"check_rst: --build-dir {args.build_dir}: {existing} is not a directory")
            sys.exit(1)

    sphinx_settings: _SphinxSettings | None = None
    if args.sphinx_src is not None and args.command in {
        "check",
        "fix",
        "diff",
        "outline",
        "context",
        "refs",
        "targets",
    }:
        # Report the resolved options without changing the paths used for the build.
        config_from_cli = args.config is not None or args.no_config
        sphinx_settings = {
            "config": {
                "path": str(loaded_config.root / config_source) if config_source else None,
                "origin": "cli" if config_from_cli else "discovery" if config_source else "default",
            },
            "source": {
                "path": os.path.abspath(args.sphinx_src),
                "origin": "cli" if explicit_sphinx_src else "configuration",
            },
            "build_dir": {
                "path": os.path.abspath(args.build_dir) if args.build_dir is not None else None,
                "origin": "cli" if explicit_build_dir else "configuration" if args.build_dir is not None else "default",
            },
        }

    if args.command == "refs":
        _run_refs(args, runtime_metadata, sphinx_settings)
    if args.command == "targets":
        _run_targets(args, runtime_metadata, sphinx_settings)

    with _timing.PHASE_TIMINGS.phase(_timing.CONFIGURATION_DISCOVERY):
        files, whole_file, report_paths = _discover_and_validate_files(args, project_root)
    fast_hygiene_only = (args.fix_only or args.diff_only) and args.no_adornments
    # list-table uses Git to select files, then checks each conversion whole-file.
    if not whole_file and not fast_hygiene_only and args.command != "list-table":
        _helpers._preflight_changed_line_ranges(
            files, project_root, failure_suffix="; 0 file(s) fixed" if args.fix else ""
        )
    args.declared_roles, args.role_record = (
        _resolve_declared_roles(args, loaded_config, files) if args.command in _ROLE_COMMANDS else (None, None)
    )
    if (
        args.command == "context"
        and args.sphinx_src is not None
        and not args.no_adornments
        and files[0].resolve().is_relative_to(args.sphinx_src.resolve())
    ):
        assert sphinx_settings is not None
        print(_format_sphinx_settings(sphinx_settings))
        _run_prepared_context(args, loaded_config, files, project_root)
    # CR-43: check, full fix and full diff judge each file in its include
    # contexts, and check also judges a selected fragment's includers.
    if (
        args.command in {"check", "fix", "diff", "outline", "context"}
        and not (args.fix_only or args.diff_only)
        and (not args.no_adornments or args.command in {"fix", "diff"})
    ):
        with _timing.PHASE_TIMINGS.phase(_timing.INCLUDE_UNIVERSE):
            args.include_planning, joined = _full_include_planning(
                args, loaded_config, files, report_paths=report_paths
            )
    else:
        args.include_planning, joined = {}, []
    _populate_reader_contexts(args, files)
    args.unjudged_includers = len(joined)
    args.whole_file_paths = frozenset(pathlib.Path(os.path.abspath(includer)) for includer, _fragment in joined)
    if args.command == "check":
        for includer, fragment in joined:
            files.append(includer)
            if not args.quiet:
                print(f"check_rst: also checking {includer}, which includes {fragment} (whole-file, read-only)")

    if args.command == "list-table":
        _run_list_table(files, only=args.only, skip=args.skip, apply=args.apply, quiet=args.quiet)

    if args.fix_only:
        if whole_file:
            selection = "recursive" if args.recursive else "explicit"
            scope = f"{selection}/whole-file; hygiene and hierarchy are whole-file"
        else:
            scope = "Git-selected/diff-scoped adornment geometry; hygiene and hierarchy are whole-file"
        include_guards, unjudged_includers = _fast_include_data(
            args, loaded_config, files, verb="fix", report_paths=report_paths
        )
        _run_fix_only(
            files,
            whole_file,
            include_structure=not args.no_adornments,
            project_root=project_root,
            scope=scope,
            quiet=args.quiet,
            verbose=args.verbose,
            report_paths=report_paths,
            include_guards=include_guards,
            unjudged_includers=len(unjudged_includers),
        )

    if args.context is not None:
        context_path = pathlib.Path(os.path.abspath(files[0]))
        context_sphinx_src = args.sphinx_src
        if context_sphinx_src is not None and not files[0].resolve().is_relative_to(context_sphinx_src.resolve()):
            context_sphinx_src = None
            print(f"{files[0]}: outside sphinx-src — Phase 0/1 only")
        with _sphinx_build_lock(args.build_dir if context_sphinx_src is not None else None):
            sys.exit(
                _run_context_query(
                    args.context,
                    files[0],
                    project_root,
                    context_sphinx_src,
                    args.build_dir if context_sphinx_src is not None else None,
                    args.no_toctree,
                    args.contextual_outline_depths.get(context_path),
                    args.contextual_line_depths.get(context_path),
                    args.contextual_structure_findings.get(context_path),
                    args.outline_refusals.get(context_path),
                )
            )

    if args.diff_only:
        include_guards, unjudged_includers = _fast_include_data(
            args, loaded_config, files, verb="diff", report_paths=report_paths
        )
        _run_diff_only(
            files,
            whole_file,
            project_root,
            no_adornments=args.no_adornments,
            report_paths=report_paths,
            include_guards=include_guards,
            unjudged_includers=len(unjudged_includers),
        )

    if args.sphinx_src is not None and not hasattr(args, "sphinx_documents"):
        # CR-43 L6: which selected files Sphinx reads as documents decides
        # their build scope, also where no include planning ran.  An
        # unloadable configuration keeps the old scope, so Phase 2 reports it.
        with _timing.PHASE_TIMINGS.phase(_timing.PLANNING_FACTS):
            facts = _sphinx.planning_facts(args.sphinx_src)
        args.sphinx_documents = facts.documents if facts.loaded else None
    pipeline_timing = (
        _timing.PHASE_TIMINGS.phase(_timing.DOCTREE_RELATIONSHIPS)
        if args.command == "outline"
        else contextlib.nullcontext()
    )
    with pipeline_timing:
        _run_check_pipeline(
            args,
            files,
            whole_file,
            project_root,
            runtime_metadata,
            word_samples,
            suppress_findings,
            config_source,
            config_applied,
            config_inactive,
            # The sidecar is project configuration: discovered beside the selected
            # config, and skipped by --no-config like the config itself.
            None if args.no_config else load_retained(loaded_config.root),
            report_paths=report_paths,
            sphinx_settings=None if args.command == "outline" and explicit_quiet else sphinx_settings,
        )


def _requested_output_limit(argv: list[str]) -> int | None:
    """Return a valid bootstrap limit without replacing argparse validation."""
    if any(option in argv for option in ("-h", "--help", "--version", "--contract-version")):
        return None
    with contextlib.redirect_stderr(io.StringIO()):
        try:
            args = _build_cli_parser().parse_args(argv)
        except SystemExit:
            return None
    if args.command not in {"check", "fix", "outline"}:
        return None
    requested = args.max_output_lines
    return requested if requested is not None and requested >= 2 else None


def _json_check_requested(argv: list[str]) -> bool:
    """Recognize check's JSON writer before project/config validation runs."""
    if "-h" in argv or "--help" in argv:
        return False
    try:
        command_index = argv.index("check")
    except ValueError:
        return False
    tail = argv[command_index + 1 :]
    return "--format=json" in tail or any(
        token == "--format" and index + 1 < len(tail) and tail[index + 1] == "json" for index, token in enumerate(tail)
    )


# Commands that build a title model honour the include roles (D9a), and
# entitle shares fast mode's use of them (D9c); every other command accepts
# and ignores them, like --build-dir.
_ROLE_COMMANDS = frozenset({"check", "fix", "diff", "outline", "context", "entitle"})


def _discovery_sphinx_src(args: argparse.Namespace, loaded_config: LoadedConfig) -> pathlib.Path | None:
    """Return the Sphinx source directory that include discovery uses (D9d).

    fix --fast, diff --fast and entitle never run Sphinx, so a configured
    sphinx-src is discovery-only for them.  It is still a fact about the
    project: it says where a leading "/" include points, and it is searched
    as a root.  Ignoring it would hide a Sphinx-rooted includer from the
    very commands that refuse on one.
    """
    if args.sphinx_src is not None:
        return pathlib.Path(args.sphinx_src)
    configured = loaded_config.values.get("sphinx-src")
    if configured is None:
        return None
    path = pathlib.Path(configured).expanduser()
    return path if path.is_absolute() else (loaded_config.root / path).resolve()


def _resolve_declared_roles(
    args: argparse.Namespace,
    loaded_config: LoadedConfig,
    files: list[pathlib.Path],
) -> tuple[_includes.DeclaredRoles | None, dict[str, list[dict[str, Any]]] | None]:
    """Match the configured and command-line role patterns, or exit 1.

    Configured patterns come first and start from the configuration file's
    directory; command-line ones add to them and start from the working
    directory.  --no-config has already dropped the configured ones.
    """
    cwd = pathlib.Path.cwd()
    declared: list[_includes.RolePattern] = []
    if loaded_config.source:
        for role in ("standalone", "fragments"):
            declared.extend(
                _includes.RolePattern(role, pattern, loaded_config.source, loaded_config.root)
                for pattern in loaded_config.roles.get(role, ())
            )
    declared.extend(_includes.RolePattern("standalone", pattern, "--standalone", cwd) for pattern in args.standalone)
    declared.extend(_includes.RolePattern("fragments", pattern, "--fragment", cwd) for pattern in args.fragment)
    if not declared:
        return None, None
    roots, _uncovered = _includes.discovery_roots(
        files,
        config_root=loaded_config.root if loaded_config.source else None,
        sphinx_src=_discovery_sphinx_src(args, loaded_config),
        cwd=cwd,
    )
    try:
        roles = _includes.resolve_roles(declared, roots)
    except _includes.RolePatternError as exc:
        print(f"check_rst: {exc.declared.source}: {exc}")
        sys.exit(1)

    def shown(path: pathlib.Path) -> str:
        absolute = pathlib.Path(os.path.abspath(path))
        return absolute.relative_to(cwd).as_posix() if absolute.is_relative_to(cwd) else absolute.as_posix()

    record: dict[str, list[dict[str, Any]]] = {"standalone": [], "fragments": []}
    for item, matched in roles.matches:
        record[item.role].append(
            {"pattern": item.pattern, "source": item.source, "matches": [shown(path) for path in matched]}
        )
    return roles, record


def _include_refusal_text(guard: _includes.IncludeGuard, verb: str, *, configured: bool) -> str:
    """Word an include guard as a refusal, with this command's own remedy.

    Only a possible include site, on either side, has a full-mode remedy:
    full fix or diff can confirm and compose it.  entitle has no full mode,
    and fix does not wrap, so it says only that it judges one file alone.
    A declared fragment, an uncovered file and an incomplete graph each
    need the user's action instead.
    """
    judged = (
        ", and entitle judges one file alone"
        if verb == "entitle"
        else f", which fast mode cannot judge — run full {verb} to judge it in context"
    )
    if guard.kind == "included":
        return f"this file may be included by {guard.evidence}, so its title levels depend on that document{judged}"
    if guard.kind == "fragment":
        return (
            f"this file is declared a fragment ({guard.evidence}), so its title levels depend on an includer "
            "check_rst cannot see — edit its titles by hand, or remove the declaration if it is not a fragment"
        )
    if guard.kind == "includes":
        return f"this file includes {guard.evidence}, so its hierarchy depends on what that file adds{judged}"
    if guard.kind == "transformed":
        return (
            f"its title levels depend on include contexts this project's Sphinx configuration may transform "
            f"({guard.evidence}), so check_rst cannot compose them — edit its titles by hand in context"
        )
    if guard.kind == "uncomposable":
        return (
            f"its title levels depend on the include at {guard.evidence}, which check_rst cannot compose "
            f"({guard.reason}) — edit its titles by hand in context"
        )
    if guard.kind == "unresolved":
        return (
            f"the include graph is incomplete: {guard.evidence}, which Docutils reads from the filesystem root "
            "and Sphinx from its source directory, and no Sphinx source is configured, so check_rst cannot tell "
            "which file it names — set sphinx-src in the configuration, or write the path relative to the "
            "including file"
        )
    if guard.kind == "uncovered":
        remedy = (
            "select the file inside the active configuration's directory, or pass --config FILE for its project"
            if configured
            else (
                "without a configuration, run from a working directory that contains it, move it into a Git "
                "worktree, or pass --config FILE for a configuration whose directory contains it"
            )
        )
        return (
            f"this file lies outside every discovery root ({guard.evidence}), so check_rst cannot search for "
            f"its includers — {remedy}"
        )
    return (
        f"the include graph is incomplete: {guard.evidence} cannot be read, so check_rst cannot rule out that "
        "it includes this file — make it readable or ignore it"
    )


def _full_include_planning(
    args: argparse.Namespace,
    loaded_config: LoadedConfig,
    files: list[pathlib.Path],
    *,
    prepared_facts: _sphinx.PlanningFacts | None = None,
    report_paths: ReportPaths = DEFAULT_REPORT_PATHS,
) -> tuple[dict[pathlib.Path, IncludePlanning], list[tuple[pathlib.Path, str]]]:
    """Return, by canonical path, each file's full-mode include planning
    (CR-43 P4 and P5), plus unselected includers for check, fix, or diff.

    A file absent from the planning keeps today's standalone plan and check.
    check also judges every transitive includer of a selected file, read-only
    and whole-file (P5c), so that an edit which leaves a fragment consistent
    but breaks the document including it still fails the check.  Each joined
    includer comes paired with the selected file that brought it in.  fix and
    diff use the same list to qualify their results.
    """
    # Verified mode reads the project's own facts (P4c): its documents,
    # its source suffixes, and whether it may transform an include.
    if args.sphinx_src is not None:
        if prepared_facts is None:
            with _timing.PHASE_TIMINGS.phase(_timing.PLANNING_FACTS):
                facts = _sphinx.planning_facts(args.sphinx_src)
        else:
            facts = prepared_facts
    else:
        facts = None
    # Which files Sphinx reads as documents decides how a joined includer's
    # effective structure is checked (P5c, Codex's three sets).
    args.sphinx_documents = facts.documents if facts is not None and facts.loaded else None
    universe = _includes.IncludeUniverse(
        files,
        roles=args.declared_roles,
        config_root=loaded_config.root if loaded_config.source else None,
        sphinx_src=_discovery_sphinx_src(args, loaded_config),
        cwd=pathlib.Path.cwd(),
        suffixes=facts.suffixes if facts is not None else (".rst",),
        report_paths=report_paths.selected,
    )
    composer = _contexts.Composer(universe)
    composer.confirm_sites()
    joined: list[tuple[pathlib.Path, str]] = []
    if args.command in {"check", "fix", "diff"}:
        # Lexical identity throughout: two aliases of one file are two
        # documents, each with its own includes (Codex's P5 review).
        joined = [
            (pathlib.Path(universe.shown(includer)), universe.displayed(fragment))
            for includer, fragment in _includes.unselected_lexical_includers(universe, files)
        ]
    if args.no_adornments:
        # The advisory still uses the confirmed graph in hygiene-only mode.
        return {}, joined
    planning: dict[pathlib.Path, IncludePlanning] = {}
    planning_files = [*files, *(includer for includer, _fragment in joined if args.command == "check")]
    for path in planning_files:
        plan = _contexts.full_mode_planning(universe, composer, path, facts)
        if plan.guard is None and plan.stage is None:
            continue
        guard = plan.guard
        own_site = guard.site if guard is not None and guard.site is not None else None
        anchor = own_site.line if own_site is not None and own_site.canonical_includer == path.resolve() else None
        if guard is not None and anchor is None:
            anchor = _contexts.contributed_anchor(composer, path)
        planning[pathlib.Path(os.path.abspath(path))] = IncludePlanning(
            guard_text=(
                None
                if guard is None
                else _include_refusal_text(guard, args.command, configured=bool(loaded_config.source))
            ),
            guard_kind=guard.kind if guard is not None else None,
            stage=plan.stage,
            standalone=plan.standalone,
            anchor=anchor,
        )
    return planning, joined


def _populate_reader_contexts(
    args: argparse.Namespace,
    files: list[pathlib.Path],
    *,
    materialize_structure_findings: bool = True,
) -> None:
    """Materialize contextual reader inputs and fail-closed refusals."""
    args.contextual_outline_depths = {}
    args.contextual_line_depths = {}
    args.contextual_structure_findings = {}
    args.outline_refusals = {}
    if args.command not in {"outline", "context"}:
        return
    for path in files:
        absolute = pathlib.Path(os.path.abspath(path))
        planning = args.include_planning.get(absolute)
        if planning is None:
            continue
        depths, line_depths, refusal = (
            planning.stage.reader_result(args.command) if planning.stage is not None else ({}, {}, None)
        )
        if planning.guard_text is not None:
            line = planning.anchor or 1
            text = f"{args.command} cannot report one structure: {planning.guard_text}"
        elif refusal is not None:
            line, text = refusal.lineno, refusal.text
        else:
            args.contextual_outline_depths[absolute] = depths
            args.contextual_line_depths[absolute] = line_depths
            if materialize_structure_findings and args.command == "context" and planning.stage is not None:
                lines = planning.stage.composer.disk_lines(planning.stage.own)
                if lines is not None:
                    args.contextual_structure_findings[absolute] = planning.stage.check(lines, None)
            continue
        args.outline_refusals[absolute] = (line, text)


def _run_prepared_context(
    args: argparse.Namespace,
    loaded_config: LoadedConfig,
    files: list[pathlib.Path],
    project_root: pathlib.Path,
) -> NoReturn:
    """Run one verified context query from one command-scoped Sphinx app."""
    assert args.context is not None
    assert args.sphinx_src is not None
    path = files[0]
    absolute = pathlib.Path(os.path.abspath(path))
    keep_build = args.build_dir is not None
    actual_build_dir = (
        args.build_dir if args.build_dir is not None else pathlib.Path(tempfile.mkdtemp(prefix="check_rst_context_"))
    )
    prepared_result: tuple[Any, str] | None = None
    with _sphinx_build_lock(args.build_dir):
        try:
            with contextlib.ExitStack() as app_stack:
                with _timing.PHASE_TIMINGS.phase(_timing.PLANNING_FACTS):
                    prepared = app_stack.enter_context(
                        _sphinx.prepared_sphinx_application(args.sphinx_src, actual_build_dir)
                    )
                with _timing.PHASE_TIMINGS.phase(_timing.INCLUDE_UNIVERSE):
                    args.include_planning, joined = _full_include_planning(
                        args,
                        loaded_config,
                        files,
                        prepared_facts=prepared.facts,
                    )
                _populate_reader_contexts(args, files, materialize_structure_findings=False)
                args.whole_file_paths = frozenset(
                    pathlib.Path(os.path.abspath(includer)) for includer, _fragment in joined
                )
                refusal = args.outline_refusals.get(absolute)
                if refusal is None:
                    with _timing.PHASE_TIMINGS.phase(_timing.VERIFIED_ENVIRONMENT):
                        prepared_result = prepared.build_checked(files=[path])
            # Leaving the prepared context restores Sphinx's process-global
            # Docutils namespace before _run_context_query constructs Document.
            _populate_reader_contexts(args, files)
            refusal = args.outline_refusals.get(absolute)
            sys.exit(
                _run_context_query(
                    args.context,
                    path,
                    project_root,
                    args.sphinx_src,
                    actual_build_dir,
                    args.no_toctree,
                    args.contextual_outline_depths.get(absolute),
                    args.contextual_line_depths.get(absolute),
                    args.contextual_structure_findings.get(absolute),
                    refusal,
                    prepared_result,
                )
            )
        finally:
            if not keep_build:
                shutil.rmtree(actual_build_dir, ignore_errors=True)


def _fast_include_refusals(
    args: argparse.Namespace,
    loaded_config: LoadedConfig,
    files: list[pathlib.Path],
    *,
    verb: str,
) -> dict[pathlib.Path, tuple[str, str]]:
    """Return each guarded path's CR-43 reason kind and refusal text."""
    guards, _includers = _fast_include_data(args, loaded_config, files, verb=verb)
    return guards


def _fast_include_data(
    args: argparse.Namespace,
    loaded_config: LoadedConfig,
    files: list[pathlib.Path],
    *,
    verb: str,
    report_paths: ReportPaths = DEFAULT_REPORT_PATHS,
) -> tuple[dict[pathlib.Path, tuple[str, str]], tuple[tuple[pathlib.Path, pathlib.Path], ...]]:
    """Return rendered guards and unselected includers from one fast scan."""
    guards, includers = _includes.fast_include_analysis(
        files,
        roles=args.declared_roles,
        config_root=loaded_config.root if loaded_config.source else None,
        sphinx_src=_discovery_sphinx_src(args, loaded_config),
        cwd=pathlib.Path.cwd(),
        report_paths=report_paths.selected,
    )
    configured = bool(loaded_config.source)
    rendered = {
        path: (guard.kind, _include_refusal_text(guard, verb, configured=configured)) for path, guard in guards.items()
    }
    return rendered, includers


def _json_failure_document(message: str, exit_code: int) -> dict[str, Any]:
    """Return the schema-v1 result used before per-file state exists."""
    errors = [] if exit_code == 0 else [{"kind": "command", "message": message}]
    return {
        "schema_version": 1,
        "mode": "unavailable",
        "runtime": {"check_rst": {"version": __version__, "contract_version": _CLI_CONTRACT_VERSION}},
        "config": None,
        "files": [],
        "errors": errors,
        "summary": {
            "files_checked": 0,
            "errors": len(errors),
            "warnings": 0,
            "suppressed": {"warnings": 0, "fixable": 0, "restatements": 0},
            "retained": 0,
            "lines": 0,
            "empty_lines": 0,
            "chars": 0,
            "bytes": 0,
        },
        "stale_retentions": [],
    }


def _run_json_check() -> NoReturn:
    """Make every recognizable JSON check produce exactly one JSON object."""
    captured_stdout = io.StringIO()
    captured_stderr = io.StringIO()
    caught: SystemExit | None = None
    exit_code = 0
    with contextlib.redirect_stdout(captured_stdout), contextlib.redirect_stderr(captured_stderr):
        try:
            _main()
        except SystemExit as exc:
            caught = exc
            exit_code = exc.code if isinstance(exc.code, int) else 1
    captured_output = captured_stdout.getvalue()
    report = captured_output.strip()
    diagnostics = captured_stderr.getvalue()
    data: Any | None = None
    report_start = 0
    decoder = json.JSONDecoder()
    for candidate in (index for index, char in enumerate(captured_output) if char == "{"):
        try:
            decoded, end = decoder.raw_decode(captured_output, candidate)
        except json.JSONDecodeError:
            continue
        if captured_output[end:].strip() == "":
            data = decoded
            report_start = candidate
            break
    if data is None:
        message = "\n".join(part for part in (report, diagnostics.strip()) if part)
        data = _json_failure_document(message, exit_code)
    else:
        noise = captured_output[:report_start]
        if noise or diagnostics:
            sys.stderr.write(noise + diagnostics)
            sys.stderr.flush()
    _output._write_utf8(sys.stdout, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    raise caught if caught is not None else SystemExit(exit_code)


def _main_with_output_policy() -> None:
    """Run the CLI, installing the whole-report sink when requested."""
    _helpers._require_docutils_version()
    _helpers._require_pygit2_version()
    if _json_check_requested(sys.argv[1:]):
        _run_json_check()
    _output._configure_stdout_for_filesystem_paths(sys.stdout)
    limit = _requested_output_limit(sys.argv[1:])
    if limit is None:
        _main()
        return

    # _ACTIVE_OUTPUT_BUDGET now lives in ._output, not in this module's own
    # globals -- a bare "global _ACTIVE_OUTPUT_BUDGET" here would rebind a
    # DIFFERENT (this module's own, never-read) name instead of the one
    # _emit_final_status actually reads, since Python's global statement
    # only ever affects the current module's namespace. Rebind through the
    # module object itself so the mutation lands where it's read from.
    target = sys.stdout
    sink = OutputBudgetSink(limit, target)
    previous = _output._ACTIVE_OUTPUT_BUDGET
    _output._ACTIVE_OUTPUT_BUDGET = sink
    caught: SystemExit | None = None
    exit_code = 0
    try:
        with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
            try:
                _main()
            except SystemExit as exc:
                caught = exc
                exit_code = exc.code if isinstance(exc.code, int) else 1
    finally:
        _output._ACTIVE_OUTPUT_BUDGET = previous
    sink.finish(exit_code)
    if caught is not None:
        raise caught


def main() -> None:
    """Run one CLI invocation with worktree snapshots bounded to its lifetime."""
    with _helpers._changed_line_ranges_invocation():
        _main_with_output_policy()


if __name__ == "__main__":
    main()
