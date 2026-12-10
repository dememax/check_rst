# Copyright (C) 2026 Maxime P. DEMENTYEV
# SPDX-License-Identifier: GPL-3.0-only
# Shared check/fix/diff execution pipeline — check_rst project

from __future__ import annotations

import collections
import dataclasses
import json
import os
import pathlib
import re
import shutil
import sys
import tempfile
from typing import TYPE_CHECKING, Any, NoReturn

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable

    from ._contexts import ContextStage
    from ._reports import _SphinxSettings


from . import _contexts, _reports, _sphinx, _timing
from ._composition import CompositionIndex
from ._document import Document, build_outline
from ._formatting import (
    _apply_fix_plan,
    _fix_resolved_title_diagnostics,
    _pending_fixable_titles,
    _plan_fix,
    _structure_plan,
    _title_style_events,
    check_adornments,
    check_hierarchy,
    check_single_top_level,
    render_plan_diff,
)
from ._helpers import (
    _JSON_SCHEMA_VERSION,
    _in_scope,
    _preflight_changed_line_ranges,
    _read_normalized,
    _relative_to_root,
)
from ._lint import check_directives, check_homoglyphs, check_nested_inline_markup
from ._output import (
    ReportPaths,
    _emit_final_status,
    _emit_report_line,
    _in_source_order,
    _print_findings,
    _print_outline_entries,
    _print_structural_refusal_status,
    _print_unjudged_includer_status,
    _report_kind,
)
from ._reports import _docname_id, _format_runtime, _format_sphinx_settings, _json_file_model
from ._retained import RETAINED_FILE, RetainedSet, Retention, annotate_retention
from ._sphinx import (
    _attach_did_you_mean,
    _build_sphinx_env_checked,
    _docname_for,
    _findings_from_sphinx_output,
    _is_proven_title_restatement,
    _merge_toctree_clusters,
    _source_was_transformed,
    _toctree_anomalies,
    check_bare_filenames,
    check_multiple_toctree_parents,
    find_code_blocks,
    find_conditionals,
    find_includes,
    find_toctrees,
    nest_composed_clusters,
    partition_composed_entries,
)
from ._types import (
    Finding,
    FindingCode,
    FixPlan,
    FixResult,
    LocalEntry,
    MergedEntry,
    OutlineEntry,
    PendingTitle,
    ResolvedTitleDiagnostics,
    Severity,
    ToctreeEntry,
    WordStatsUnavailable,
    _plural,
)


@dataclasses.dataclass(slots=True)
class _PipelineState:
    """Mutable facts accumulated once across the selected document set.

    The CLI phases share these facts, but no longer share a long register of
    loosely related local variables.  Keeping the state explicit makes each
    phase helper's inputs and mutations inspectable and type-checked.
    """

    report_paths: ReportPaths = dataclasses.field(default_factory=ReportPaths)
    total_errors: int = 0
    hidden_errors: int = 0
    whole_file: bool = True
    total_warnings: int = 0
    files_checked: int = 0
    documents: dict[pathlib.Path, Document] = dataclasses.field(default_factory=dict)
    json_records: dict[pathlib.Path, dict[str, Any]] = dataclasses.field(default_factory=dict)
    total_lines: int = 0
    empty_lines: int = 0
    total_chars: int = 0
    total_bytes: int = 0
    total_spaces: int = 0
    char_counter: collections.Counter[str] = dataclasses.field(default_factory=collections.Counter)
    word_counter: collections.Counter[str] = dataclasses.field(default_factory=collections.Counter)
    char_len_sum: int = 0
    char_len_min: int = 0
    char_len_max: int = 0
    byte_len_sum: int = 0
    byte_len_min: int = 0
    byte_len_max: int = 0
    fixed_files: set[str] = dataclasses.field(default_factory=set)
    include_refusal_kinds: collections.Counter[str] = dataclasses.field(default_factory=collections.Counter)
    would_change: set[str] = dataclasses.field(default_factory=set)
    suppressed_fixable: collections.Counter[pathlib.Path] = dataclasses.field(default_factory=collections.Counter)
    suppressed_fixable_details: dict[pathlib.Path, list[Finding]] = dataclasses.field(
        default_factory=lambda: collections.defaultdict(list)
    )
    # Findings a deliberate filter hid, kept apart from the visible totals so a
    # summary never presents "hidden" as "absent" (decided 2026-09-26).
    suppressed_warnings: int = 0
    suppressed_restatements: int = 0
    # Resolved physical file -> Sphinx title diagnostics fix provably removes.
    title_restatements: dict[pathlib.Path, ResolvedTitleDiagnostics] = dataclasses.field(default_factory=dict)
    # Selected malformed titles whose exact post-fix autosectionlabel can be
    # proven after the live Sphinx configuration is available (CR-34).
    pending_titles: list[PendingTitle] = dataclasses.field(default_factory=list)

    # Retained-WARNING sidecar state: the loaded decisions, how many WARNINGs
    # they hid, which sources a whole-file check judged for staleness, cached
    # owning-source lines for included findings, and the stale entries.
    retained: RetainedSet | None = None
    retained_count: int = 0
    judged_paths: set[str] = dataclasses.field(default_factory=set)
    owner_lines: dict[str, list[str] | None] = dataclasses.field(default_factory=dict)
    stale_retentions: list[Retention] = dataclasses.field(default_factory=list)
    sphinx_findings_json: list[dict[str, Any]] | None = None
    fix_plans: dict[pathlib.Path, FixPlan] = dataclasses.field(default_factory=dict)
    fix_results: dict[pathlib.Path, FixResult] = dataclasses.field(default_factory=dict)
    fix_errors: dict[pathlib.Path, str] = dataclasses.field(default_factory=dict)


def _outline_in_include_context(
    args: argparse.Namespace,
    path: pathlib.Path,
    entries: list[OutlineEntry],
    source_root: pathlib.Path,
) -> list[OutlineEntry]:
    """Project the reader result stored on *args* onto one outline."""
    contextual: dict[pathlib.Path, dict[tuple[pathlib.Path, int], int]] = getattr(args, "contextual_outline_depths", {})
    depths = contextual.get(pathlib.Path(os.path.abspath(path)))
    return _contexts.project_reader_outline(path, entries, source_root, depths)


def _line_depths_in_include_context(
    args: argparse.Namespace,
    path: pathlib.Path,
) -> dict[tuple[pathlib.Path, int], int] | None:
    """Return agreed enclosing depths for contributed physical lines."""
    contextual: dict[pathlib.Path, dict[tuple[pathlib.Path, int], int]] = getattr(args, "contextual_line_depths", {})
    return contextual.get(pathlib.Path(os.path.abspath(path)))


def _outline_reader_refusal(args: argparse.Namespace, path: pathlib.Path) -> tuple[int, str] | None:
    refusals: dict[pathlib.Path, tuple[int, str]] = getattr(args, "outline_refusals", {})
    return refusals.get(pathlib.Path(os.path.abspath(path)))


# CR-43: refusals a plan carries because of its include contexts.  The
# standalone title-model refusals are check's own findings, so Phase 1
# already reports those.
_INCLUDE_REFUSAL_CODES = frozenset({FindingCode.INCLUDE_CONTEXT_UNAVAILABLE, FindingCode.INCLUDE_CONTEXT_CONFLICT})


# Structural codes whose fix never changes which lines are titles or their
# styles: the same in every context (rule 1).  A proven title's
# non-preferred character is a style fact of the character itself (Codex's
# P5 review, L1).  The title-model refusals stay reported too, whatever the
# context: they are the file's own ambiguities.
_CONTEXT_INDEPENDENT_CODES = frozenset(
    {
        FindingCode.ADORNMENT_LENGTH,
        FindingCode.ADORNMENT_TITLE_SPACES,
        FindingCode.ADORNMENT_BLANK_AFTER,
        FindingCode.HIERARCHY_NONPREFERRED_CHAR,
        FindingCode.ADORNMENT_SHARED_LINE,
        FindingCode.ADORNMENT_UNSEPARATED_TITLE,
        FindingCode.HIERARCHY_AMBIGUOUS_STYLE,
    }
)


@dataclasses.dataclass(frozen=True, slots=True)
class IncludePlanning:
    """A selected file's full-mode include planning, as Phase 1 uses it.

    *guard_text* words an unavailable context, *stage* judges the available
    ones, *standalone* says whether the file's standalone use is a context,
    and *anchor* is the 1-based line of the file's own include that check_rst
    cannot compose, when the uncertainty comes only through it.
    """

    guard_text: str | None = None
    guard_kind: str | None = None
    stage: ContextStage | None = None
    standalone: bool = True
    anchor: int | None = None


def _sphinx_scope(args: argparse.Namespace, files: list[pathlib.Path]) -> tuple[list[pathlib.Path], list[pathlib.Path]]:
    """Return the Sphinx build targets and the joined Sphinx documents.

    CR-43 P5c keeps three sets apart (Codex's P5 review).  Phase 1 judges
    every file.  The build targets are the requested files that Sphinx reads
    as documents: they alone are re-read, built and scoped for Sphinx's own
    warnings.  A requested source Sphinx excludes is no target, never
    rejected for that (L6): exclusion classifies nothing under D9, and the
    source may be a fragment or a Docutils document of its own.  A joined
    includer Sphinx reads as a document has its effective structure checked
    in Phase 2 from the environment, even with no target, without becoming
    one.  Any other file gets Docutils' structural check in Phase 1.  When
    the documents are unknown (an unloadable configuration), every requested
    file under sphinx-src stays a target, so Phase 2 reports the failure.
    """
    if args.sphinx_src is None:
        return [], []
    joined: frozenset[pathlib.Path] = getattr(args, "whole_file_paths", frozenset())
    documents: frozenset[pathlib.Path] | None = getattr(args, "sphinx_documents", None)
    source = args.sphinx_src.resolve()
    requested = [path for path in files if pathlib.Path(os.path.abspath(path)) not in joined]
    if documents is None:
        return [path for path in requested if path.resolve().is_relative_to(source)], []
    targets = [path for path in requested if path.resolve() in documents]
    joined_documents = [
        path for path in files if pathlib.Path(os.path.abspath(path)) in joined and path.resolve() in documents
    ]
    return targets, joined_documents


def _include_planning(args: argparse.Namespace, path: pathlib.Path) -> IncludePlanning:
    """Return *path*'s full-mode include planning, by its lexical path: two
    aliases of one file are two documents with their own contexts."""
    planning: dict[pathlib.Path, IncludePlanning] = getattr(args, "include_planning", {})
    return planning.get(pathlib.Path(os.path.abspath(path)), IncludePlanning())


def _judged_in_context(
    planning: IncludePlanning,
    lines: list[str],
    ranges: list[tuple[int, int]] | None,
    standalone_findings: list[Finding],
    *,
    plan_refused: bool,
) -> list[Finding]:
    """Return a file's structural findings judged in its include contexts.

    P5a: the available contexts' findings replace the standalone ones; with
    none, a file that has no standalone use keeps only the findings that are
    the same in every context.  P5b, beside an unavailable context: a finding
    is fixable only when fix applies it, so a refused title-model change
    leaves none fixable (rules 2 and 3), and one retainable WARNING says
    what cannot be judged (rule 5).  It sits on the file's own uncomposable
    include, or else on its first title; a file with neither gets none.
    *plan_refused* says that fix or diff already reported the refusal.
    """
    if planning.stage is not None:
        findings = planning.stage.check(lines, ranges)
    elif planning.standalone:
        findings = list(standalone_findings)
    else:
        findings = [finding for finding in standalone_findings if finding.code in _CONTEXT_INDEPENDENT_CODES]
    if planning.guard_text is None:
        return findings
    candidate = (planning.stage or _structure_plan)(lines, ranges)[0]
    if [style for _index, style in _title_style_events(lines)] != [
        style for _index, style in _title_style_events(candidate)
    ]:
        findings = [dataclasses.replace(finding, fixable=False) for finding in findings]
    titles = _title_style_events(lines)
    anchor = planning.anchor or (titles[0][0] + 1 if titles else None)
    if anchor is not None and not plan_refused:
        findings.append(
            Finding(
                lineno=anchor,
                severity=Severity.WARNING,
                text=planning.guard_text,
                fixable=False,
                code=FindingCode.INCLUDE_CONTEXT_UNAVAILABLE,
            )
        )
    return findings


def _plan_normal_fixes(
    args: argparse.Namespace,
    files: list[pathlib.Path],
    whole_file: bool,
    project_root: pathlib.Path,
    state: _PipelineState,
) -> None:
    """Plan the complete full-pipeline fix selection before any write."""
    for path in files:
        filename = state.report_paths.file(path)
        planning = _include_planning(args, path)
        include_guard, structure = planning.guard_text, planning.stage
        try:
            state.fix_plans[path] = _plan_fix(
                path,
                whole_file,
                include_structure=not args.no_adornments,
                include_blank_lines=args.normalize_blank_lines,
                collapse_title_spaces=args.collapse_title_spaces,
                single_space_prose=args.single_space_prose,
                project_root=project_root,
                include_guard=include_guard,
                include_guard_kind=planning.guard_kind,
                structure=structure,
            )
        except UnicodeDecodeError as exc:
            err_line = exc.object.count(b"\n", 0, exc.start) + 1
            _emit_report_line(
                f"{filename}:{err_line}: ERROR: not valid UTF-8 ({exc.reason} at byte offset {exc.start})",
                "ERROR",
            )
            state.total_errors += 1
        except OSError as exc:
            _emit_report_line(
                f"check_rst: {filename}: ERROR: cannot read input: {state.report_paths.error(exc)}", "ERROR"
            )
            state.total_errors += 1
        except RuntimeError as exc:
            _emit_report_line(f"check_rst: {filename}: ERROR: {exc}", "ERROR")
            state.total_errors += 1

    if state.total_errors:
        _emit_final_status(
            f"check_rst: {len(files)} file(s) selected, {state.total_errors} input error(s), 0 file(s) fixed"
        )
        raise SystemExit(1)


def _apply_normal_fixes(files: list[pathlib.Path], state: _PipelineState) -> None:
    """Write every full-pipeline plan before any post-write range read."""
    for path in files:
        try:
            state.fix_results[path] = _apply_fix_plan(state.fix_plans[path])
        except (OSError, RuntimeError) as exc:
            state.fix_errors[path] = state.report_paths.error(exc)


def _apply_retentions(
    state: _PipelineState,
    path: pathlib.Path,
    document: Document,
    findings: list[Finding],
    project_root: pathlib.Path,
) -> list[Finding]:
    """Annotate retainable WARNINGs with their span digest and retention.

    Identity paths are project-relative: the checked file's own path for root
    content, the composition's physical source for included content.
    """
    root = project_root.resolve()
    own = _relative_to_root(path.resolve(), root)

    def owning_path(finding: Finding) -> str | None:
        if finding.source is None:
            return own.as_posix() if own is not None else None
        source = pathlib.PurePath(finding.source)
        return None if source.is_absolute() else source.as_posix()

    def owning_line(finding: Finding) -> str | None:
        if finding.source is None:
            lines: list[str] | None = document.lines
        else:
            if finding.source not in state.owner_lines:
                try:
                    state.owner_lines[finding.source] = _read_normalized(root / finding.source).splitlines()
                except OSError, UnicodeError:
                    state.owner_lines[finding.source] = None
            lines = state.owner_lines[finding.source]
        return lines[finding.lineno - 1] if lines is not None and finding.lineno <= len(lines) else None

    return annotate_retention(findings, state.retained, owning_path, owning_line)


def _report_retained(
    args: argparse.Namespace,
    path: pathlib.Path,
    retained_v: list[Finding],
    project_root: pathlib.Path,
    report_paths: ReportPaths,
) -> None:
    """Name retained WARNINGs without reporting them as open findings.

    The count uses the checked file's report path. Each verbose reason
    uses the owning source path from the retention's sidecar identity.
    """
    if not retained_v or args.quiet:
        return
    print(f"↷ {report_paths.file(path)}: {len(retained_v)} retained WARNING(s)")
    if args.verbose:
        own = _relative_to_root(path.resolve(), project_root.resolve())
        for finding in retained_v:
            location = finding.source or (own.as_posix() if own is not None else str(path))
            print(f"  retained {location}:{finding.lineno} [{finding.code}]: {finding.retained}")


def _hidden_warnings(args: argparse.Namespace, findings: list[Finding]) -> int:
    """Count the WARNINGs --no-warnings hides from *findings*."""
    return sum(1 for finding in findings if finding.severity == Severity.WARNING) if args.no_warnings else 0


def _owned_findings_filter(
    path: pathlib.Path,
    files: list[pathlib.Path],
    project_root: pathlib.Path,
) -> Callable[[list[Finding]], list[Finding]]:
    """Return a filter dropping findings another selected input reports.

    A source-intrinsic finding in an included fragment describes that
    fragment's own text.  When the fragment is itself a selected input, its
    own run reports the finding in its own coordinates; repeating it from
    every including root would print and count one physical finding twice.
    Composition-dependent findings — the effective single-title rule — are
    never passed through this filter: they exist only in the composed root.
    """
    root = path.resolve()
    inputs = {selected.resolve() for selected in files}

    def owned_elsewhere(finding: Finding) -> bool:
        if finding.source is None or finding.source.startswith("<"):
            return False
        owner = pathlib.Path(finding.source)
        owner = (owner if owner.is_absolute() else project_root / owner).resolve()
        return owner != root and owner in inputs

    return lambda findings: [finding for finding in findings if not owned_elsewhere(finding)]


def _root_finding_in_scope(finding: Finding, document: Document, whole_file: bool) -> bool:
    """Return whether a finding located in *document* is in changed scope.

    Included-source ownership is handled separately through composition.  This
    predicate covers root-owned Phase 2 findings and Sphinx diagnostics whose
    structured physical path is the selected root.  An unlocated Sphinx build
    failure is project-wide and must remain visible.
    """
    if whole_file:
        return True
    scope_line = finding.order[0] if finding.source is not None and finding.order else finding.lineno
    return scope_line <= 0 or _in_scope(document.ranges, scope_line, scope_line)


def _sphinx_finding_in_scope(
    finding: Finding,
    documents: dict[pathlib.Path, Document],
    whole_file: bool,
) -> bool:
    """Apply changed-line scope to a structured Sphinx diagnostic."""
    if whole_file or finding.sphinx is None or finding.sphinx.path is None:
        return True
    physical = finding.sphinx.path.resolve()
    for path, document in documents.items():
        if path.resolve() == physical:
            return _root_finding_in_scope(finding, document, whole_file=False)
        for include in document.includes:
            included_path = pathlib.Path(include.resolved)
            if not included_path.is_absolute():
                included_path = document.project_root / included_path
            if included_path.resolve() != physical:
                continue
            provenance = include.provenance
            scope_line = (
                provenance.include_chain[0].lineno
                if provenance is not None and provenance.include_chain
                else include.lineno
            )
            if _in_scope(document.ranges, scope_line, scope_line):
                return True
    return False


def _run_phase1(
    args: argparse.Namespace,
    files: list[pathlib.Path],
    whole_file: bool,
    project_root: pathlib.Path,
    word_samples: int,
    suppress_findings: bool,
    state: _PipelineState,
) -> None:
    """Run byte/RST checks and accumulate one normalized document per file."""
    show_code = args.command == "check" and args.verbose
    report_paths = state.report_paths
    # ------------------------------------------------------------------ Phase 1
    mode_tag = " [fix]" if args.fix else " [diff]" if args.diff else ""
    if not args.quiet:
        scope = "whole files" if whole_file else "changed Git hunks"
        print(f"Phase 1: RST rules{mode_tag} ({scope})")
        print("-" * 40)

    joined: frozenset[pathlib.Path] = getattr(args, "whole_file_paths", frozenset())
    targets, joined_documents = _sphinx_scope(args, files)
    sphinx_owned = {pathlib.Path(os.path.abspath(path)) for path in [*targets, *joined_documents]}
    for path in files:
        pstr = report_paths.file(path)
        # A fragment's includer, joined to the check (CR-43 P5c), is judged
        # whole-file even when the run is scoped to Git hunks.
        is_joined = pathlib.Path(os.path.abspath(path)) in joined
        file_whole = whole_file or is_joined
        if not path.exists():
            if args.json:
                state.json_records[path] = {
                    "path": str(path),
                    "error": "file not found",
                    "outline": [],
                    "findings": [],
                }
            else:
                _emit_report_line(f"{pstr}: ERROR: file not found", "ERROR")
            state.total_errors += 1
            continue

        verified_path = pathlib.Path(os.path.abspath(path)) in sphinx_owned
        if args.sphinx_src is not None and not verified_path and not args.quiet:
            inside = path.resolve().is_relative_to(args.sphinx_src.resolve())
            print(f"{pstr}: {'not a Sphinx document' if inside else 'outside sphinx-src'} — Phase 0/1 only")
        state.files_checked += 1
        outline_refusal = _outline_reader_refusal(args, path)
        if outline_refusal is not None:
            refusal_line, text = outline_refusal
            _emit_report_line(f"{pstr}:{refusal_line}: ERROR: {text}", "ERROR")
            state.total_errors += 1

        # Phase 0 — byte hygiene, before anything parses the file.  Always
        # whole-file (a line-ending policy can't be diff-scoped), independent
        # of --no-adornments, and every finding is --fix-able, so
        # --skip-fixable suppresses them all.  In fix mode the complete
        # selection was already planned and written as one batch.  The plan's
        # counts supply the original-state hygiene progress category while the
        # fresh Document below observes the post-write range snapshot.
        # Phase 0 is also where a non-UTF-8 file surfaces: a clean per-file
        # ERROR, never a UnicodeDecodeError traceback (found by probe,
        # 2026-07-18 — same traceback-instead-of-diagnostic class as the
        # not-a-git-repo case).
        document = Document(path, project_root)
        if args.json:
            state.json_records[path] = {
                "path": str(path),
                "mode": "verified" if verified_path else "heuristic",
                "outline": [],
                "findings": [],
            }
        try:
            hygiene_v = [] if args.fix else document.hygiene
        except UnicodeDecodeError as exc:
            # Detection is deterministic (UTF-8 validity is a hard fact);
            # repair is not — the source encoding is knowledge only the
            # human has (0xE9 is 'é' in Latin-1, 'й' in CP1251, 'И' in
            # KOI8-R, and Latin-1 "successfully" decodes anything, so
            # detection can't even fail loudly).  So: never fixable, the
            # ERROR survives --skip-fixable, and the diagnostic hands the
            # human the remedy shape with the one fact left blank.
            err_line = exc.object.count(b"\n", 0, exc.start) + 1
            msg = (
                f"not valid UTF-8 ({exc.reason} at byte offset {exc.start}, "
                f"line {err_line}) — file skipped; if you know the source "
                "encoding: iconv -f <encoding> -t utf-8"
            )
            if args.json:
                state.json_records[path]["error"] = msg
            else:
                _emit_report_line(f"{pstr}:{err_line}: ERROR: {msg}", "ERROR")
            state.total_errors += 1
            continue
        except OSError as exc:
            msg = f"cannot read input: {report_paths.error(exc)}"
            if args.json:
                state.json_records[path]["error"] = msg
            else:
                _emit_report_line(f"check_rst: {pstr}: ERROR: {msg}", "ERROR")
            state.total_errors += 1
            continue
        include_refusals: list[Finding] = []
        if args.fix:
            plan = state.fix_plans[path]
            include_refusals = [refusal for refusal in plan.refusals if refusal.code in _INCLUDE_REFUSAL_CODES]
            if path in state.fix_errors:
                _emit_report_line(f"check_rst: {pstr}: ERROR: cannot write fix: {state.fix_errors[path]}", "ERROR")
                state.total_errors += 1
                continue
            result = state.fix_results[path]
            if result.changed:
                state.fixed_files.add(str(path))
            if plan.include_refusal_kind is not None:
                state.include_refusal_kinds[plan.include_refusal_kind] += 1
            hygiene_fixed = any(
                (
                    plan.counts.bom,
                    plan.counts.crlf,
                    plan.counts.lone_cr,
                    plan.counts.line_separators,
                    plan.counts.control_whitespace,
                    plan.counts.trailing_whitespace,
                )
            )
            if not args.quiet and hygiene_fixed:
                print(f"✓ {pstr}: hygiene fix applied (line endings / BOM / trailing whitespace)")
            if not args.quiet and plan.text_space_counts.total:
                print(f"✓ {pstr}: {plan.text_space_counts.describe()}")
            if not args.quiet and plan.counts.structural_lines:
                print(f"✓ {pstr}: adornment/hierarchy fix applied")
            if not args.quiet and plan.blank_lines_removed:
                noun = _plural(plan.blank_lines_removed, "line")
                print(f"✓ {pstr}: {plan.blank_lines_removed} redundant blank {noun} removed")
        elif hygiene_v:
            if args.skip_fixable:
                state.suppressed_fixable[path] += len(hygiene_v)
                state.suppressed_fixable_details[path].extend(hygiene_v)
            else:
                if args.diff:
                    state.would_change.add(str(path))  # fix_hygiene would rewrite this file
                if args.json:
                    state.json_records[path]["findings"].extend(hygiene_v)
                e, w = _print_findings(
                    hygiene_v, pstr, args.no_warnings, suppress_findings, show_code=show_code, report_paths=report_paths
                )
                state.total_errors += e
                state.hidden_errors += e if suppress_findings else 0
                state.total_warnings += w

        if args.diff:
            planning = _include_planning(args, path)
            include_guard, structure = planning.guard_text, planning.stage
            diff_plan = _plan_fix(
                path,
                whole_file,
                include_structure=not args.no_adornments,
                include_blank_lines=args.normalize_blank_lines,
                collapse_title_spaces=args.collapse_title_spaces,
                single_space_prose=args.single_space_prose,
                project_root=project_root,
                include_guard=include_guard,
                include_guard_kind=planning.guard_kind,
                structure=structure,
            )
            include_refusals = [refusal for refusal in diff_plan.refusals if refusal.code in _INCLUDE_REFUSAL_CODES]
            ds = render_plan_diff(diff_plan)
            if ds:
                state.would_change.add(str(path))
                print(ds, end="")
            elif not args.quiet:
                print(f"  {pstr}: no hygiene/adornment/hierarchy fixes needed")
        if args.fix:
            # The composed fix plan wrote to disk — the facade's explicit lifecycle:
            # construct a fresh Document for the post-fix checks and stats.
            document = Document(path, project_root)

        # Phase 1 collects every checker's findings and prints them once, in
        # source order (decided 2026-09-26): checker order and Docutils'
        # table traversal must not decide what a reader sees first.
        phase1_v: list[Finding] = list(include_refusals)
        adornments_clean = False
        if not args.no_adornments:
            adornment_v = check_adornments(path, file_whole, doc=document)
            hierarchy_v = check_hierarchy(path, doc=document, whole_file=file_whole)
            # Verified mode must use Sphinx's effective parse (extensions,
            # source mutation, includes, and HTML-resolved conditions), so its
            # single-title check runs in Phase 2 after the environment exists.
            single_top_v = check_single_top_level(path, doc=document) if not verified_path else []
            planning = _include_planning(args, path)
            if planning.stage is not None or planning.guard_text is not None:
                # CR-43 P5 (K5): a file with include contexts is judged in
                # them, never as the standalone document it may not be.  In
                # fix and diff, the plan's own refusals are already reported.
                adornment_v = _judged_in_context(
                    planning,
                    document.lines,
                    None if file_whole else document.ranges,
                    adornment_v + hierarchy_v,
                    plan_refused=bool(include_refusals),
                )
                if args.fix or args.diff:
                    adornment_v = [finding for finding in adornment_v if finding.code not in _INCLUDE_REFUSAL_CODES]
                hierarchy_v = []
                if not (planning.stage.has_standalone if planning.stage is not None else planning.standalone):
                    single_top_v = []
            all_v = adornment_v + hierarchy_v + single_top_v
            adornments_clean = not all_v
            if verified_path and not is_joined and not args.fix:
                relative = _relative_to_root(path.resolve(), project_root.resolve())
                state.pending_titles.extend(
                    _pending_fixable_titles(
                        path,
                        document,
                        None if file_whole else document.ranges,
                        all_v,
                        report_paths.selected.get(path, str(relative) if relative is not None else str(path)),
                    )
                )
            if args.skip_fixable:
                # Severity and repairability are independent.  Suppress only
                # findings explicitly owned by the deterministic fixer; a
                # non-fixable structural ERROR still affects the exit status.
                fixable_v = [finding for finding in all_v if finding.fixable]
                phase1_v.extend(finding for finding in all_v if not finding.fixable)
                state.suppressed_fixable[path] += len(fixable_v)
                state.suppressed_fixable_details[path].extend(fixable_v)
                if fixable_v and verified_path:
                    # Phase 3 may hide a Sphinx title diagnostic only as a
                    # proven restatement of what fix resolves for this exact
                    # file and scope; the proof needs this parse and scope.
                    state.title_restatements[path.resolve()] = _fix_resolved_title_diagnostics(
                        path,
                        document.text,
                        None if file_whole else document.ranges,
                    )
            else:
                phase1_v.extend(all_v)

        own = _owned_findings_filter(path, files, project_root)
        # WARNING-only families: choosing one of two roles, judging a
        # pseudo-heading, or confirming a script slip is semantic.
        phase1_v.extend(own(check_nested_inline_markup(path, file_whole, doc=document)))
        directive_v: list[Finding] | None = None
        if not args.no_directives:
            directive_v = own(check_directives(path, file_whole, args.verbose, doc=document))
            phase1_v.extend(directive_v)
        phase1_v.extend(own(check_homoglyphs(path, doc=document)))

        phase1_v = _apply_retentions(state, path, document, _in_source_order(phase1_v), project_root)
        open_v = [finding for finding in phase1_v if finding.retained is None]
        retained_v = [finding for finding in phase1_v if finding.retained is not None]
        if file_whole:
            # Only a whole-file check can prove that an entry no longer
            # matches anything; a hunk-scoped run never judges staleness.
            own_path = _relative_to_root(path.resolve(), project_root.resolve())
            if own_path is not None:
                state.judged_paths.add(own_path.as_posix())
            state.judged_paths.update(include.resolved for include in document.includes)
        if args.json:
            state.json_records[path]["findings"].extend(phase1_v)
        e, w = _print_findings(
            open_v, pstr, args.no_warnings, suppress_findings, show_code=show_code, report_paths=report_paths
        )
        state.total_errors += e
        state.hidden_errors += e if suppress_findings else 0
        state.total_warnings += w
        state.suppressed_warnings += _hidden_warnings(args, open_v)
        state.retained_count += len(retained_v)
        if adornments_clean and not args.diff and not args.quiet:
            print(f"✓ {pstr}: adornments + hierarchy OK")
        # A success line states that the family found nothing, never merely
        # that a filter hid what it found.
        if directive_v == [] and not args.quiet:
            print(f"✓ {pstr}: directives OK")
        _report_retained(args, path, retained_v, project_root, report_paths)

        if args.skip_fixable and state.suppressed_fixable[path]:
            if not args.quiet:
                print(f"↷ {pstr}: {state.suppressed_fixable[path]} auto-fixable finding(s) suppressed")
                if args.verbose:
                    details = ", ".join(
                        f"{finding.code.value}@{finding.lineno}" for finding in state.suppressed_fixable_details[path]
                    )
                    print(f"  suppressed: {details}")
            if not file_whole and not args.json:
                # The Git selection preflight cached these ranges. None keeps
                # all anchors in scope, as for an untracked file.
                ranges = document.ranges
                outside = sum(
                    not _in_scope(ranges, finding.lineno, finding.lineno)
                    for finding in state.suppressed_fixable_details[path]
                )
                if outside:
                    print(
                        f"↷ {pstr}: {outside} suppressed fixable finding(s) outside the changed lines. "
                        "Run diff --fast to preview fix --fast."
                    )

        # Footer statistics, from the same normalized read Phase 0 defines —
        # in fix mode this is the file's final, post-fix state.  Empty
        # lines are RST's block delimiter, so the empty/total ratio is a
        # quick structure signal.
        state.documents[path] = document
        stat_text = document.text
        stat_lines = document.lines
        state.total_lines += len(stat_lines)
        state.empty_lines += sum(1 for line in stat_lines if not line.strip())
        state.total_chars += len(stat_text)
        state.total_bytes += len(stat_text.encode("utf-8"))
        state.total_spaces += stat_text.count(" ")
        # Frequency counters (Max, 2026-07-19): words at Phase 0 level are
        # whitespace-separated tokens of the raw normalized text — markup
        # included ('#######' is a token); deliberately not a prose count.
        # For chars the once-only set is tiny and is an oddity scan (a stray
        # variation selector, a lone Vietnamese letter); for words it would
        # be degenerate (~73% of any prose vocabulary occurs once), so words
        # get counts only.
        state.char_counter.update(stat_text)
        state.word_counter.update(stat_text.split())
        # Line-length spread over NON-empty lines (min over all lines would
        # trivially be 0); max is the over-long-line signal.  Two measures,
        # chars (code points) and bytes, shown collapsed when they coincide
        # — same rule as the character totals.
        for line in stat_lines:
            if line.strip():
                n = len(line)
                state.char_len_sum += n
                state.char_len_min = n if state.char_len_min == 0 else min(state.char_len_min, n)
                state.char_len_max = max(state.char_len_max, n)
                b = len(line.encode("utf-8"))
                state.byte_len_sum += b
                state.byte_len_min = b if state.byte_len_min == 0 else min(state.byte_len_min, b)
                state.byte_len_max = max(state.byte_len_max, b)

    # A Sphinx application loads project extensions into this Python process.
    # _sphinx_docutils_namespace() restores Sphinx's directive/role/node
    # registrations, including the canonical _role_registry, but arbitrary
    # extensions may mutate other process-global state.  When a later report
    # will need the bare-docutils tree and Phase 1 did not already force it
    # (notably --no-directives), materialize that cached tree BEFORE constructing
    # Sphinx.  Derived outline/block/prose properties can then be evaluated later
    # without running a parser in the extension-mutated process.
    if args.sphinx_src is not None and (args.outline or args.json or word_samples):
        for document_model in state.documents.values():
            _ = document_model.doctree


def _run_sphinx_phases(
    args: argparse.Namespace,
    files: list[pathlib.Path],
    whole_file: bool,
    project_root: pathlib.Path,
    word_samples: int,
    suppress_findings: bool,
    state: _PipelineState,
) -> None:
    """Run heuristic or verified Sphinx structure and build checks."""
    show_code = args.command == "check" and args.verbose
    report_paths = state.report_paths
    # ------------------------------------------------------------ Phase 2 & 3
    if not args.quiet:
        print()
    # The build targets: the requested files under sphinx-src (P5c).
    verified_files, joined_documents = _sphinx_scope(args, files)
    inside = args.sphinx_src is not None and any(
        path.resolve().is_relative_to(args.sphinx_src.resolve()) for path in files
    )
    no_sphinx_reason = (
        "no --sphinx-src given"
        if args.sphinx_src is None
        else "no selected file is a Sphinx document"
        if inside
        else "selected files are outside sphinx-src"
    )
    if args.sphinx_src is None or not (verified_files or joined_documents):
        if not args.quiet:
            reason = no_sphinx_reason
            print(
                f"Phase 2: Python Sphinx rules (heuristic — {reason}: "
                "code-block detection is best-effort text search, not a real Sphinx "
                "parse; bare-filename and toctree checks are skipped; pass "
                "--sphinx-src for verified results)"
            )
            print("-" * 40)

        outside_sphinx = args.sphinx_src is not None and not verified_files
        if args.outline or args.json:
            for path in files:
                if args.outline and _outline_reader_refusal(args, path) is not None:
                    continue
                # phase2_doc, not document: a fresh, independently-typed
                # local (Document | None, narrowed below) — reusing
                # "document" here shadows Phase 1's Document-typed local
                # of the same name and mypy infers one function-scope type
                # from its first assignment (Max, 2026-07-20: pre-existing
                # mypy debt closed).
                phase2_doc = state.documents.get(path)
                if phase2_doc is None:
                    continue
                code_blocks = phase2_doc.code_blocks_heuristic
                include_entries = phase2_doc.includes
                if args.json:
                    state.json_records[path].update(
                        _json_file_model(
                            phase2_doc,
                            code_blocks,
                            word_samples,
                            include_entries=include_entries,
                            structure_stage="parser-effective",
                            project_root=project_root,
                        )
                    )
                    if state.json_records[path]["stats"]["word_stats_error"]:
                        if args.no_warnings:
                            state.suppressed_warnings += 1
                        else:
                            state.total_warnings += 1
                if args.outline and not args.json:
                    contextual_outline = _outline_in_include_context(args, path, phase2_doc.outline, project_root)
                    contextual_leaves = _reports._project_context_entry_depths(
                        path,
                        [
                            *include_entries,
                            *code_blocks,
                            *phase2_doc.block_quotes,
                            *phase2_doc.tables,
                            *phase2_doc.admonitions,
                            *phase2_doc.comments,
                            *phase2_doc.lists,
                        ],
                        phase2_doc.outline,
                        project_root,
                        getattr(args, "contextual_outline_depths", {}).get(pathlib.Path(os.path.abspath(path))),
                        _line_depths_in_include_context(args, path),
                    )
                    heuristic_entries: list[LocalEntry] = [*contextual_outline, *contextual_leaves]
                    heuristic_root, include_clusters = partition_composed_entries(heuristic_entries)
                    heuristic_combined: list[MergedEntry] = _merge_toctree_clusters(
                        heuristic_root,
                        include_clusters,
                    )
                    with _timing.PHASE_TIMINGS.phase(_timing.QUERY_FORMATTING), _report_kind("outline"):
                        suffix = " (outside sphinx-src — Phase 0/1 only)" if outside_sphinx else ""
                        print(f"Outline: {path}{suffix}")
                        _print_outline_entries(
                            heuristic_combined,
                            args.outline_depth,
                            args.verbose,
                            args.sections_only,
                        )
        elif not args.quiet:
            print("  (no Python code-block findings — run outline to see the resolved structure)")

        if not args.quiet:
            print()
            skip_reason = no_sphinx_reason
            print(f"Phase 3: Sphinx build — skipped ({skip_reason})")
    else:
        keep_build = args.build_dir is not None
        build_dir = args.build_dir if keep_build else pathlib.Path(tempfile.mkdtemp(prefix="check_rst_"))

        try:
            if not args.quiet:
                print(f"Phase 2: Python Sphinx rules ({build_dir})")
                print("-" * 40)

            with _timing.PHASE_TIMINGS.phase(_timing.VERIFIED_ENVIRONMENT):
                env, phase2_warning_text = _build_sphinx_env_checked(
                    args.sphinx_src, build_dir, files=verified_files, report_path=report_paths.resolved_file
                )
            unavailable = [path for path in verified_files if _docname_for(env, path) is None]
            if unavailable:
                for path in unavailable:
                    print(f"check_rst: {report_paths.file(path)}: not part of the --sphinx-src environment")
                raise SystemExit(1)
            # Phase 2's OWN build warnings — see _build_sphinx_env's
            # docstring for why these would otherwise vanish between here
            # and Phase 3.  Merged into sphinx_v below and reported
            # together: same console-output shape, same "sphinx" prefix,
            # one combined print/count site.
            phase2_v = _findings_from_sphinx_output(phase2_warning_text, verified_files, project_root)
            # Computed once for the whole selection, not once per file below
            # (found by code review: check_multiple_toctree_parents used to
            # rebuild this same project-wide graph on every iteration of this
            # very loop, against the one shared env it never changes for).
            toctree_anomalies = _toctree_anomalies(env)
            joined_set = {pathlib.Path(os.path.abspath(path)) for path in joined_documents}
            for path in [*verified_files, *joined_documents]:
                # A joined document's effective structure only: its other
                # verified checks belong to a run that selects it.
                structure_only = pathlib.Path(os.path.abspath(path)) in joined_set
                bare_filename_doc = state.documents.get(path)
                if bare_filename_doc is None:
                    continue
                bare_filename_docname = _docname_for(env, path)
                if bare_filename_docname is None:
                    continue
                bare_filename_v = (
                    []
                    if structure_only
                    else _owned_findings_filter(path, files, project_root)(
                        check_bare_filenames(env, bare_filename_docname, bare_filename_doc)
                    )
                )
                multiple_toctree_v = (
                    [] if structure_only else check_multiple_toctree_parents(env, [path], anomalies=toctree_anomalies)
                )
                single_top_v: list[Finding] = []
                if not args.no_adornments:
                    get_doctree = getattr(env, "get_doctree", None)
                    effective_doctree = (
                        _sphinx.resolve_html_structure(env, bare_filename_docname)
                        if callable(get_doctree)
                        else bare_filename_doc.doctree
                    )
                    single_top_v = check_single_top_level(
                        path,
                        doc=bare_filename_doc,
                        doctree=effective_doctree,
                        source_root=args.sphinx_src,
                        root_transformed=_source_was_transformed(env, bare_filename_docname),
                    )
                # Not phase2_v: that name holds Phase 2's own Sphinx build
                # warnings, which Phase 3 reports.
                verified_candidates = [
                    finding
                    for finding in [*bare_filename_v, *single_top_v, *multiple_toctree_v]
                    if _root_finding_in_scope(finding, bare_filename_doc, whole_file or structure_only)
                ]
                verified_v = _apply_retentions(
                    state,
                    path,
                    bare_filename_doc,
                    _in_source_order(verified_candidates),
                    project_root,
                )
                verified_open_v = [finding for finding in verified_v if finding.retained is None]
                verified_retained_v = [finding for finding in verified_v if finding.retained is not None]
                if args.json:
                    state.json_records[path]["findings"].extend(verified_v)
                e, w = _print_findings(
                    verified_open_v,
                    report_paths.file(path),
                    args.no_warnings,
                    suppress_findings,
                    show_code=show_code,
                    report_paths=report_paths,
                )
                state.total_errors += e
                state.hidden_errors += e if suppress_findings else 0
                state.total_warnings += w
                state.suppressed_warnings += _hidden_warnings(args, verified_open_v)
                state.retained_count += len(verified_retained_v)
                _report_retained(args, path, verified_retained_v, project_root, report_paths)
            if args.outline or args.json:
                for path in files:
                    if args.outline and _outline_reader_refusal(args, path) is not None:
                        continue
                    # phase2_doc: see the sibling heuristic loop above for
                    # why this isn't named "document".
                    phase2_doc = state.documents.get(path)
                    if phase2_doc is None:
                        continue
                    pstr = str(path)
                    docname = _docname_for(env, path)
                    verified_tree = env.get_doctree(docname) if docname is not None else None
                    verified_composition = (
                        CompositionIndex(
                            verified_tree,
                            path,
                            args.sphinx_src,
                            root_transformed=_source_was_transformed(env, docname),
                        )
                        if docname is not None and verified_tree is not None
                        else None
                    )
                    code_blocks = (
                        find_code_blocks(
                            env,
                            docname,
                            phase2_doc.lines,
                            phase2_doc,
                            doctree=verified_tree,
                            composition=verified_composition,
                        )
                        if docname is not None
                        else []
                    )
                    verified_outline = (
                        build_outline(
                            path,
                            doc=phase2_doc,
                            doctree=verified_tree,
                            source_root=args.sphinx_src,
                            root_transformed=_source_was_transformed(env, docname),
                            composition=verified_composition,
                        )
                        if docname is not None
                        else phase2_doc.outline
                    )
                    if args.outline and not args.json:
                        verified_outline = _outline_in_include_context(
                            args,
                            path,
                            verified_outline,
                            args.sphinx_src,
                        )
                    toctree_clusters = (
                        find_toctrees(
                            env,
                            docname,
                            phase2_doc,
                            doctree=verified_tree,
                            composition=verified_composition,
                        )
                        if docname is not None and not args.no_toctree
                        else []
                    )
                    include_entries = (
                        find_includes(
                            env,
                            docname,
                            phase2_doc,
                            doctree=verified_tree,
                            composition=verified_composition,
                        )
                        if docname is not None
                        else phase2_doc.includes
                    )
                    conditional_entries = (
                        find_conditionals(
                            env,
                            docname,
                            phase2_doc,
                            doctree=verified_tree,
                            composition=verified_composition,
                        )
                        if docname is not None
                        else []
                    )
                    cross_file_headings = [
                        e for cluster in toctree_clusters for e in cluster if isinstance(e, OutlineEntry)
                    ]
                    toctree_containers = [
                        e for cluster in toctree_clusters for e in cluster if isinstance(e, ToctreeEntry)
                    ]
                    if args.json:
                        state.json_records[path].update(
                            _json_file_model(
                                phase2_doc,
                                code_blocks,
                                word_samples,
                                outline_entries=[
                                    *verified_outline,
                                    *cross_file_headings,
                                ],
                                toctree_entries=toctree_containers,
                                include_entries=include_entries,
                                conditional_entries=conditional_entries,
                                structure_stage="parser-effective",
                                project_root=project_root,
                            )
                        )
                        if state.json_records[path]["stats"]["word_stats_error"]:
                            if args.no_warnings:
                                state.suppressed_warnings += 1
                            else:
                                state.total_warnings += 1
                        if docname is None:
                            state.json_records[path]["unreachable"] = (
                                "not part of the --sphinx-src project — code-blocks unavailable"
                            )
                    if args.outline and not args.json:
                        composed_entries: list[LocalEntry] = [
                            *verified_outline,
                            *include_entries,
                            *conditional_entries,
                            *code_blocks,
                            *phase2_doc.block_quotes,
                            *phase2_doc.tables,
                            *phase2_doc.admonitions,
                            *phase2_doc.comments,
                            *phase2_doc.lists,
                        ]
                        local_entries, include_clusters = partition_composed_entries(composed_entries)
                        nested_includes, root_toctrees = nest_composed_clusters(include_clusters, toctree_clusters)
                        clusters = [*nested_includes, *root_toctrees]
                        clusters.sort(key=lambda cluster: cluster[0].lineno if cluster else 0)
                        combined = _merge_toctree_clusters(local_entries, clusters)
                        with _timing.PHASE_TIMINGS.phase(_timing.QUERY_FORMATTING), _report_kind("outline"):
                            if docname is None:
                                print(f"Outline: {pstr} (not part of --sphinx-src project — code-blocks unavailable)")
                            else:
                                print(f"Outline: {pstr}")
                            _print_outline_entries(
                                combined,
                                args.outline_depth,
                                args.verbose,
                                args.sections_only,
                            )
            elif not args.quiet:
                print("  (no Python code-block findings — run outline to see the resolved structure)")

            if not verified_files:
                # Phase 2 ran only for a joined document's effective
                # structure (L6): no selected file is a build target.
                if not args.quiet:
                    print()
                    print("Phase 3: Sphinx build — skipped (no selected file is a Sphinx document)")
                sphinx_v = list(phase2_v)
            else:
                if not args.quiet:
                    print()
                    print(f"Phase 3: Sphinx build integrity ({build_dir})")
                    print("-" * 40)
                with _timing.PHASE_TIMINGS.phase(_timing.VERIFIED_ENVIRONMENT):
                    sphinx_v = phase2_v + _sphinx.run_sphinx(
                        [f for f in verified_files if f.exists()],
                        build_dir,
                        args.sphinx_src,
                        project_root,
                    )
            sphinx_v = [_attach_did_you_mean(f, env, state.pending_titles) for f in sphinx_v]
            # Sphinx's own warnings are scoped to the build targets: a joined
            # includer's are not this run's (P5c).
            target_documents = {path: state.documents[path] for path in verified_files if path in state.documents}
            sphinx_v = [
                finding for finding in sphinx_v if _sphinx_finding_in_scope(finding, target_documents, whole_file)
            ]
            sphinx_v = [
                dataclasses.replace(finding, project_wide=True) if finding.lineno <= 0 else finding
                for finding in sphinx_v
            ]
            # Phase 2 and Phase 3 intentionally inspect the same checked
            # state.documents.  A diagnostic can therefore appear in both streams;
            # Findings are frozen/hashable, so preserve first-seen order while
            # counting and printing an identical finding only once.
            sphinx_v = list(dict.fromkeys(sphinx_v))
            # Source order within Phase 3 too: by input file, then line.  An
            # unlocated diagnostic (no physical file) follows the located ones.
            input_order = {selected.resolve(): index for index, selected in enumerate(files)}
            sphinx_v.sort(
                key=lambda finding: (
                    input_order.get(finding.sphinx.path, len(input_order))
                    if finding.sphinx is not None and finding.sphinx.path is not None
                    else len(input_order),
                    finding.lineno,
                )
            )
            if args.skip_fixable and state.title_restatements:
                # Suppress only proven restatements: a path plus a message
                # class is not proof (dogfooding reports, 2026-09-18 and
                # 2026-09-26) — one fixable width must not hide a surviving
                # level skip elsewhere in the file, or on the fixed title.
                kept_v = [
                    finding
                    for finding in sphinx_v
                    if not _is_proven_title_restatement(finding, state.title_restatements)
                ]
                restatements = len(sphinx_v) - len(kept_v)
                state.suppressed_restatements += restatements
                sphinx_v = kept_v
            else:
                restatements = 0
            hidden = _hidden_warnings(args, sphinx_v)
            state.suppressed_warnings += hidden
            if args.json:
                state.sphinx_findings_json = [
                    _finding_record(f) for f in sphinx_v if not args.no_warnings or f.severity != Severity.WARNING
                ]
            e, w = _print_findings(
                sphinx_v, "sphinx", args.no_warnings, suppress_findings, show_code=show_code, report_paths=report_paths
            )
            if not args.quiet:
                if restatements:
                    print(f"↷ sphinx: {restatements} proven fixable restatement(s) suppressed")
                if hidden:
                    print(f"↷ sphinx: {hidden} warning(s) suppressed by --no-warnings")
                if not sphinx_v and not restatements:
                    print("✓ Sphinx: no warnings or errors in the checked files")
            state.total_errors += e
            state.hidden_errors += e if suppress_findings else 0
            state.total_warnings += w
        finally:
            if not keep_build:
                shutil.rmtree(build_dir, ignore_errors=True)


def _report_stale_retentions(args: argparse.Namespace, suppress_findings: bool, state: _PipelineState) -> None:
    """Report sidecar entries a whole-file check no longer matches.

    A changed or deleted construct leaves its entry behind as a reviewable
    WARNING instead of silently accumulating dead policy.
    """
    if state.retained is None:
        return
    state.stale_retentions = state.retained.stale(state.judged_paths)
    for retention in state.stale_retentions:
        if args.no_warnings:
            state.suppressed_warnings += 1
            continue
        state.total_warnings += 1
        if not suppress_findings:
            _emit_report_line(
                f"{RETAINED_FILE}: WARNING: retain entry {retention.entry} "
                f"({retention.path}, {retention.code}) "
                "matches no current WARNING — update or remove it",
                "WARNING",
            )


def _finding_record(finding: Finding) -> dict[str, Any]:
    """Serialize one finding's public JSON fields, in schema order.

    Explicit rather than dataclasses.asdict: the record is the public
    contract, and internal fields such as Finding.sphinx and Finding.order
    stay out.  location_exact and code are additive schema-1 members
    (decided 2026-09-26); text output does not render codes.
    """
    record: dict[str, Any] = {
        "lineno": finding.lineno,
        "severity": finding.severity,
        "text": finding.text,
        "source": finding.source,
        "fixable": finding.fixable,
        "location_exact": finding.location_exact,
        "scope": "project-wide" if finding.project_wide else "source",
        "code": finding.code,
    }
    # Additive retained-WARNING members: the digest an author copies into
    # .check_rst-retained.toml, and the reviewed reason when one applies.
    if finding.source_sha256 is not None:
        record["source_sha256"] = finding.source_sha256
    if finding.retained is not None:
        record["retained"] = {"reason": finding.retained}
    return record


def _emit_json_result(
    args: argparse.Namespace,
    files: list[pathlib.Path],
    runtime_metadata: dict[str, Any],
    config_source: str,
    config_applied: list[str],
    config_inactive: list[str],
    state: _PipelineState,
    *,
    sphinx_settings: _SphinxSettings | None,
) -> NoReturn:
    """Emit the complete JSON contract and exit with the accumulated status."""
    # JSON (check --format=json): the whole model as one JSON object on stdout — nothing else
    # was printed (quiet implied, findings suppressed and captured).
    for rec in state.json_records.values():
        rec["findings"] = [
            _finding_record(f)
            for f in rec.get("findings", [])
            if not args.no_warnings or f.severity != Severity.WARNING
        ]
    role_record = getattr(args, "role_record", None)
    data: dict[str, Any] = {
        "schema_version": _JSON_SCHEMA_VERSION,
        "mode": "verified" if args.sphinx_src is not None else "heuristic",
        "scope": "whole-files" if state.whole_file else "changed-git-hunks",
        "runtime": runtime_metadata,
        # The config-visibility honesty condition holds in JSON too:
        # when a per-repo config supplied values, say which and what.
        # CR-43 (D9a): declared include roles appear here too, with each
        # pattern's source and matches; command-line roles alone give a
        # config object whose source is null.
        "config": (
            {
                "source": config_source or None,
                "applied": config_applied,
                "inactive": config_inactive,
                "roles": role_record or {"standalone": [], "fragments": []},
            }
            if config_source or role_record
            else None
        ),
        "files": [state.json_records[f] for f in files if f in state.json_records],
        "summary": {
            "files_checked": state.files_checked,
            "errors": state.total_errors,
            "warnings": state.total_warnings,
            "suppressed": {
                "warnings": state.suppressed_warnings,
                "fixable": sum(state.suppressed_fixable.values()),
                "restatements": state.suppressed_restatements,
            },
            "retained": state.retained_count,
            "lines": state.total_lines,
            "empty_lines": state.empty_lines,
            "chars": state.total_chars,
            "bytes": state.total_bytes,
        },
    }
    if sphinx_settings is not None:
        data["sphinx_settings"] = sphinx_settings
    if state.sphinx_findings_json is not None:
        data["sphinx_findings"] = state.sphinx_findings_json
    data["stale_retentions"] = [
        {"entry": retention.entry, "path": retention.path, "code": retention.code}
        for retention in state.stale_retentions
    ]
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    # Human reports and unified diffs preserve Unix filename bytes through
    # stdout's surrogateescape policy.  JSON instead promises a UTF-8 text:
    # turn only lone surrogate code points into JSON \uDCXX escapes.  Normal
    # non-ASCII text stays literal, json.loads reconstructs the surrogate, and
    # os.fsencode can therefore recover the original filename byte.
    payload = payload.encode("utf-8", errors="backslashreplace").decode("utf-8")
    print(payload)
    sys.exit(1 if state.total_errors else 0)


def _emit_text_summary(
    args: argparse.Namespace,
    word_samples: int,
    suppress_findings: bool,
    state: _PipelineState,
) -> NoReturn:
    """Emit text statistics and the authoritative final status, then exit."""
    # Word-frequency stats — computed ahead of Line 1 so a WordStatsUnavailable
    # warning is counted in THIS run's state.total_warnings, not just noted after
    # the count already printed (Max, 2026-07-20: "no silent fails anymore;
    # fails must be explicit").  word_samples == 0 (outside --verbose/
    # --word-samples) skips this entirely — the stopword/stemmer machinery
    # is never touched for output nobody asked to see (Max, 2026-07-20:
    # "we shouldn't pay for what we don't use").
    top_result: tuple[list[tuple[str, int]], int] | None = None
    rare_result: tuple[list[tuple[str, str | None, int]], int] | None = None
    word_stats_error: str | None = None
    if word_samples and state.word_counter.total():
        prose_texts = [d.prose_text for d in state.documents.values()]
        try:
            top_result = _reports._top_prose_words(prose_texts, word_samples)
            rare_result = _reports._rare_prose_words(prose_texts, word_samples)
        except WordStatsUnavailable as exc:
            word_stats_error = str(exc)
            if args.no_warnings:
                state.suppressed_warnings += 1
            else:
                state.total_warnings += 1

    # Summary — always, one machine-parseable line (kills the grep -c and
    # exit-code-probe post-processing observed across five AI sessions).
    if not args.quiet:
        print()

    if suppress_findings and state.hidden_errors:
        # A structure-only outline hides findings while its exit status
        # still reflects ERRORs: name the one option that shows them.
        print(f"  ({state.hidden_errors} error(s) not shown — rerun with --with-findings to see them)")

    # Line 1 — run facts and character totals.  Symbols (code points) vs
    # bytes: two numbers when they differ (non-ASCII content), one with a
    # note when they coincide.
    parts = [
        f"check_rst: {state.files_checked} file(s) checked",
        f"{state.total_errors} error(s)",
        f"{state.total_warnings} warning(s)"
        + (f" ({state.suppressed_warnings} suppressed by --no-warnings)" if state.suppressed_warnings else ""),
    ]
    suppressed_fixable = sum(state.suppressed_fixable.values())
    if suppressed_fixable:
        parts.append(f"{suppressed_fixable} auto-fixable finding(s) suppressed")
    if state.retained_count:
        parts.append(f"{state.retained_count} retained WARNING(s)")
    if args.fix:
        parts.append(f"{len(state.fixed_files)} file(s) fixed")
    if args.diff:
        parts.append(f"{len(state.would_change)} file(s) would change")
    if state.total_lines:
        distinct_chars = len(state.char_counter)
        once_chars = sum(1 for n in state.char_counter.values() if n == 1)
        char_detail = f"{distinct_chars} distinct, {once_chars} once"
        if state.total_bytes != state.total_chars:
            parts.append(f"{state.total_chars} char(s) ({char_detail}), {state.total_bytes} byte(s)")
        else:
            parts.append(f"{state.total_chars} char(s) (= bytes, {char_detail})")
        pct_spaces = round(100 * state.total_spaces / state.total_chars) if state.total_chars else 0
        parts.append(f"{state.total_spaces} space(s) ({pct_spaces}%)")
    if args.fix:
        _print_unjudged_includer_status(getattr(args, "unjudged_includers", 0), verb="fix", possible=False)
    _print_structural_refusal_status(state.include_refusal_kinds)
    _emit_final_status(", ".join(parts))
    del parts

    # Line 2 — everything about lines, no mixture with the totals above.
    # --verbose only (Max, 2026-07-20: verbosity-level inventory — cheap to
    # compute, but detailed enough that the default/--quiet loop stays to
    # the one-line summary above; this is exactly the gap independently
    # reported the same day from real usage: "--quiet doesn't quiet the
    # prose-statistics tail").
    if state.total_lines and args.verbose:
        pct = round(100 * state.empty_lines / state.total_lines)
        line2 = f"lines: {state.total_lines} total ({state.empty_lines} empty, {pct}%)"
        nonempty = state.total_lines - state.empty_lines
        if nonempty:
            char_avg = round(state.char_len_sum / nonempty)
            char_triple = f"{state.char_len_min}/{char_avg}/{state.char_len_max}"
            byte_avg = round(state.byte_len_sum / nonempty)
            byte_triple = f"{state.byte_len_min}/{byte_avg}/{state.byte_len_max}"
            if byte_triple != char_triple:
                spread = f"{char_triple} chars / {byte_triple} bytes"
            else:
                spread = f"{char_triple} chars (= bytes)"
            line2 += f", length min/avg/max {spread}"
        print(line2)

    # Line 4 is printed after line 3 below: top prose words — a doctree-level
    # measure (stopword-filtered, stem-grouped), unlike the raw lines above.
    # Line 3 — everything about words (raw-text tokens), same shape as
    # lines.  --verbose only, same reasoning as Line 2 above.
    total_words = state.word_counter.total()
    if total_words and args.verbose:
        distinct_words = len(state.word_counter)
        once_words = sum(1 for n in state.word_counter.values() if n == 1)
        word_len_sum = sum(len(w) * n for w, n in state.word_counter.items())
        word_avg = round(word_len_sum / total_words)
        word_len_min = min(len(w) for w in state.word_counter)
        word_len_max = max(len(w) for w in state.word_counter)
        print(
            f"words: {total_words} total, {distinct_words} distinct "
            f"({once_words} once), length min/avg/max "
            f"{word_len_min}/{word_avg}/{word_len_max}"
        )

    # Line 4 — top/rare prose words.  Gated on word_samples, independently
    # of args.verbose above: --word-samples N promotes this line at any
    # level (--quiet included), the one line-3/4 split where promotion
    # applies (Max, 2026-07-20).
    if total_words and word_samples:
        # First-match locations (Max, 2026-07-19): where to jump.  Found
        # in the RAW file (case-insensitive word match), so the number is
        # openable in an editor even when the word's counted occurrence
        # is a prose node deep in a paragraph.  "@line" for a single
        # file, "@docname:line" across several.
        multi_file = len(state.documents) > 1

        def _first_match(word: str) -> str:
            pattern = re.compile(rf"\b{re.escape(word)}\b", re.IGNORECASE)
            for doc_path, d in state.documents.items():
                for i, line in enumerate(d.lines, 1):
                    if pattern.search(line):
                        return f"@{_docname_id(doc_path)}:{i}" if multi_file else f"@{i}"
            return ""

        if word_stats_error is not None:
            # Explicit and counted (in state.total_warnings above) — never the
            # silent line-omission this replaced (Max, 2026-07-20: "I
            # don't see word frequency at the end of the output. Why?" —
            # because it just vanished).
            if not args.no_warnings and not suppress_findings:
                _emit_report_line(
                    f"WARNING: top/rare prose words unavailable — {word_stats_error}",
                    "WARNING",
                )
        else:
            assert top_result is not None
            assert rare_result is not None
            if top_result[0]:
                tops, suppressed = top_result
                listing = ", ".join(f"{word} ({count} {_first_match(word)})" for word, count in tops)
                note = f" (yet {suppressed} suppressed)" if suppressed else ""
                print(f"top prose words: {listing}{note}")
            if rare_result[0]:
                rare, suppressed = rare_result
                listing = ", ".join(
                    (
                        f"{w} {_first_match(w)} ↔ {sib} {_first_match(sib)}"
                        if cnt == 1
                        else f"{w} {_first_match(w)} (~{sib} {cnt}x)"
                    )
                    if sib
                    else f"{w} {_first_match(w)}"
                    for w, sib, cnt in rare
                )
                note = f" (yet {suppressed} suppressed)" if suppressed else ""
                print(f"rare prose words: {listing}{note}")

    sys.exit(1 if state.total_errors else 0)


def _run_check_pipeline(
    args: argparse.Namespace,
    files: list[pathlib.Path],
    whole_file: bool,
    project_root: pathlib.Path,
    runtime_metadata: dict[str, Any],
    word_samples: int,
    suppress_findings: bool,
    config_source: str,
    config_applied: list[str],
    config_inactive: list[str],
    retained: RetainedSet | None = None,
    *,
    report_paths: ReportPaths,
    sphinx_settings: _SphinxSettings | None,
) -> NoReturn:
    """The check/fix/diff Phase 1-3 pipeline shared by all three verbs
    (they're one algorithm parameterized by args.fix/args.diff/args.json/
    args.outline, not three separate ones — check_single_top_level's own
    Phase 1 loop, Phase 2/3 Sphinx integration, JSON assembly, word-stats,
    and the final summary line, all sharing one pass over *files*).

    Split out of _main() (found by code review: _main was a single
    ~1000-line function with no seams) as the one piece left after the
    already-self-contained early verb branches (compare --snapshots, refs,
    list-table, context, fix --fast, diff --fast/non-fast) are each
    their own function — this is _main()'s true remaining body, not a
    per-verb split, because check/fix/diff genuinely share this walk.
    Always exits: JSON output exits directly; every other path falls
    through to the final summary line's sys.exit.
    """
    # Outline's implicit structure-only quiet hides progress banners, but
    # only explicit quiet suppresses its settings record at dispatch.
    if sphinx_settings is not None and (not args.quiet or args.command == "outline"):
        print(_format_sphinx_settings(sphinx_settings))
    if not args.quiet:
        print(_format_runtime(runtime_metadata))
    if args.diff:
        # Emit before any patch, which can end with an unterminated hunk line.
        _print_unjudged_includer_status(getattr(args, "unjudged_includers", 0), verb="diff", possible=False)

    state = _PipelineState(report_paths=report_paths, retained=retained, whole_file=whole_file)

    if args.fix:
        _plan_normal_fixes(args, files, whole_file, project_root, state)
        _apply_normal_fixes(files, state)
        if not whole_file and any(result.changed for result in state.fix_results.values()):
            _preflight_changed_line_ranges(files, project_root, failure_suffix="; after writing fixes")

    _run_phase1(args, files, whole_file, project_root, word_samples, suppress_findings, state)
    with _sphinx._sphinx_build_lock(args.build_dir if args.sphinx_src is not None else None):
        _run_sphinx_phases(args, files, whole_file, project_root, word_samples, suppress_findings, state)
    _report_stale_retentions(args, suppress_findings, state)
    if args.json:
        _emit_json_result(
            args,
            files,
            runtime_metadata,
            config_source,
            config_applied,
            config_inactive,
            state,
            sphinx_settings=sphinx_settings,
        )
    _emit_text_summary(args, word_samples, suppress_findings, state)
