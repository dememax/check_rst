# Copyright (C) 2026 Maxime P. DEMENTYEV
# SPDX-License-Identifier: GPL-3.0-only
# Subprocess coverage for combined command-line workflows — check_rst project
"""Exercise the real module entry point without importing CLI implementation."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from _support import _git

PROJECT_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_ROOT = PROJECT_ROOT / "tests" / "fixtures" / "combined_sphinx"


def _run_cli(
    cwd: Path,
    *arguments: str,
    env_overrides: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run the worktree module through a genuine interpreter boundary.

    *env_overrides* merges into the inherited environment — e.g.
    PYTHONIOENCODING, to pin stdout's text error handler deterministically
    instead of depending on which locale happens to be active on whichever
    host runs this test (a real language locale like fr_FR.UTF-8 leaves
    Python's default 'strict' handler in place; the C/POSIX locale family,
    e.g. Gentoo dev host gl63's C.utf8, auto-activates PEP 540 UTF-8 mode,
    which sets 'surrogateescape' instead — confirmed live on both hosts,
    2026-09-22, to change whether the exact same command crashes).
    ``errors="surrogateescape"`` when decoding the captured output is a
    separate, unconditional robustness fix: it keeps THIS helper from
    raising while reading back a child process that legitimately wrote a
    raw non-UTF-8 byte to stdout/stderr, regardless of what the child's own
    encoding produced. Decoding the bytes directly also preserves patch
    line endings for byte comparisons.
    """
    environment = os.environ.copy()
    existing_pythonpath = environment.get("PYTHONPATH")
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(PROJECT_ROOT / "src"), existing_pythonpath) if part
    )
    if env_overrides:
        environment.update(env_overrides)
    result = subprocess.run(
        [sys.executable, "-m", "check_rst", *arguments],
        cwd=cwd,
        env=environment,
        check=False,
        capture_output=True,
    )
    return subprocess.CompletedProcess(
        result.args,
        result.returncode,
        result.stdout.decode("utf-8", errors="surrogateescape"),
        result.stderr.decode("utf-8", errors="surrogateescape"),
    )


def _start_cli(cwd: Path, *arguments: str) -> subprocess.Popen[str]:
    """Start a worktree CLI process for concurrency regressions."""
    environment = os.environ.copy()
    existing_pythonpath = environment.get("PYTHONPATH")
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(PROJECT_ROOT / "src"), existing_pythonpath) if part
    )
    return subprocess.Popen(
        [sys.executable, "-m", "check_rst", *arguments],
        cwd=cwd,
        env=environment,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def _run_verified_context(
    source_dir: Path,
    build_dir: Path,
    selector: str,
    document: Path,
) -> subprocess.CompletedProcess[str]:
    """Run one verified context query against an explicit Sphinx cache."""
    return _run_cli(
        source_dir,
        "--sphinx-src",
        str(source_dir),
        "--build-dir",
        str(build_dir),
        "context",
        selector,
        str(document),
    )


@pytest.fixture
def reader_project(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    docs = project / "docs"
    docs.mkdir(parents=True)
    (docs / "conf.py").write_text('project = "Synthetic"\nroot_doc = "index"\n', encoding="utf-8")
    (docs / "index.rst").write_text(".. _synthetic:\n\n#######\nIndex\n#######\n\nBody.\n", encoding="utf-8")
    (project / "outside.rst").write_text("#########\nOutside\n#########\n\nBody.\n", encoding="utf-8")
    (project / ".check_rst.toml").write_text(
        f'sphinx-src = "docs"\nbuild-dir = "{tmp_path / "configured-build"}"\n',
        encoding="utf-8",
    )
    return project


@pytest.mark.integration
@pytest.mark.parametrize(
    ("arguments", "settings_kind", "status", "result_line"),
    [
        pytest.param(("outline", "docs/index.rst"), "configured", 0, "Outline: docs/index.rst", id="outline"),
        pytest.param(
            ("outline", "--verbose", "docs/index.rst"), "configured", 0, "Outline: docs/index.rst", id="outline-verbose"
        ),
        pytest.param(
            (
                "--no-config",
                "--sphinx-src",
                "docs",
                "--build-dir",
                "local-build",
                "outline",
                "--sections-only",
                "docs/index.rst",
            ),
            "local",
            0,
            "Outline: docs/index.rst",
            id="outline-sections",
        ),
        pytest.param(
            ("outline", "--with-findings", "docs/index.rst"),
            "configured",
            0,
            "Phase 1: RST rules (whole files)",
            id="outline-findings",
        ),
        pytest.param(
            ("outline", "--verbose", "--with-findings", "docs/index.rst"),
            "configured",
            0,
            "Phase 1: RST rules (whole files)",
            id="outline-verbose-findings",
        ),
        pytest.param(("outline", "--quiet", "docs/index.rst"), None, 1, "(1 error(s) not shown", id="outline-quiet"),
        pytest.param(
            ("outline", "--quiet", "--with-findings", "docs/index.rst"),
            None,
            1,
            "docs/index.rst:4: ERROR: adornment must be 7 chars",
            id="outline-quiet-findings",
        ),
        pytest.param(
            ("--no-config", "--sphinx-src", "docs", "--build-dir", "outline-cache", "outline", "outside.rst"),
            "outside-outline",
            0,
            "Outline: outside.rst (outside sphinx-src — Phase 0/1 only)",
            id="outline-outside",
        ),
        pytest.param(
            ("--no-config", "outline", "docs/index.rst"), None, 0, "Outline: docs/index.rst", id="outline-heuristic"
        ),
        pytest.param(
            ("outline", "missing.rst"), None, 1, "check_rst: missing.rst: file not found", id="outline-invalid"
        ),
        pytest.param(("context", "Index", "docs/index.rst"), "configured", 0, "Context: docs/index.rst", id="context"),
        pytest.param(
            ("--no-config", "--sphinx-src", ".", "context", "Index", "index.rst"),
            "temporary",
            0,
            "Context: index.rst",
            id="context-temporary",
        ),
        pytest.param(
            (
                "--no-config",
                "--sphinx-src",
                "docs",
                "--build-dir",
                "context-cache",
                "context",
                "Outside",
                "outside.rst",
            ),
            None,
            0,
            "outside.rst: outside sphinx-src — Phase 0/1 only",
            id="context-outside",
        ),
        pytest.param(
            ("--no-config", "context", "Index", "docs/index.rst"),
            None,
            0,
            "unavailable — verified Sphinx mode required",
            id="context-heuristic",
        ),
        pytest.param(
            ("context", "Absent", "docs/index.rst"),
            "configured",
            1,
            "check_rst: docs/index.rst: no exact entry match for 'Absent'",
            id="context-missing-entry",
        ),
        pytest.param(
            ("context", "Index", "missing.rst"), None, 1, "check_rst: missing.rst: file not found", id="context-invalid"
        ),
        pytest.param(("refs", "docs/index.rst"), "configured", 0, "References: docs/index.rst", id="refs"),
        pytest.param(
            ("refs", "--target", "synthetic"),
            "configured",
            0,
            "References to synthetic (index#synthetic):",
            id="refs-target",
        ),
        pytest.param(
            ("refs", "--target", "absent"),
            "configured",
            1,
            "check_rst: no Sphinx label 'absent'",
            id="refs-missing-label",
        ),
        pytest.param(
            ("refs", "outside.rst"), None, 1, "check_rst: outside.rst: not part of --sphinx-src", id="refs-invalid"
        ),
        pytest.param(("targets",), "configured", 0, "Targets: 2 match(es)", id="targets"),
        pytest.param(("targets", "synthetic"), "configured", 0, "Targets: 1 match(es)", id="targets-pattern"),
        pytest.param(
            ("targets", "--exact", "synthetic"),
            "configured",
            0,
            "ref synthetic: index.rst:1 -> index#synthetic",
            id="targets-exact",
        ),
        pytest.param(
            ("targets", "--exact", "absent"),
            "configured",
            1,
            "check_rst: no Sphinx target 'absent'",
            id="targets-missing-exact",
        ),
        pytest.param(
            ("targets", "--limit", "0"), None, 1, "check_rst: targets --limit must be >= 1", id="targets-invalid"
        ),
    ],
)
def test_verified_readers_report_sphinx_settings(
    reader_project: Path,
    arguments: tuple[str, ...],
    settings_kind: str | None,
    status: int,
    result_line: str,
) -> None:
    configured_build = reader_project.parent / "configured-build"
    settings_by_kind = {
        "configured": (
            "Sphinx settings: config=.check_rst.toml (discovery), sphinx-src=docs (configuration), "
            f"build-dir={configured_build} (configuration)"
        ),
        "local": "Sphinx settings: config=disabled (CLI), sphinx-src=docs (CLI), build-dir=local-build (CLI)",
        "outside-outline": "Sphinx settings: config=disabled (CLI), sphinx-src=docs (CLI), build-dir=outline-cache (CLI)",
        "temporary": (
            "Sphinx settings: config=disabled (CLI), sphinx-src=. (CLI), "
            "build-dir=temporary directory (default, removed after the run)"
        ),
    }
    if "--quiet" in arguments:
        # A recoverable geometry error distinguishes the two quiet views.
        index = reader_project / "docs/index.rst"
        index.write_text(index.read_text(encoding="utf-8").replace("#######", "#####"), encoding="utf-8")
    cwd = reader_project / "docs" if settings_kind == "temporary" else reader_project
    result = _run_cli(cwd, *arguments)
    lines = result.stdout.splitlines()

    assert (result.returncode, result.stderr) == (status, "")
    assert any(line.lstrip().startswith(result_line) for line in lines), result.stdout
    if arguments == ("context", "Index", "docs/index.rst"):
        assert (configured_build / ".check_rst.lock").is_file()
        assert (configured_build / ".doctrees/environment.pickle").is_file()
    if "outside.rst" in arguments:
        assert (reader_project / "outline-cache/.check_rst.lock").is_file() == (settings_kind == "outside-outline")
        assert not (reader_project / "context-cache").exists()
    expected = [settings_by_kind[settings_kind]] if settings_kind is not None else []
    assert [line for line in lines if line.startswith("Sphinx settings: ")] == expected
    if expected:
        runtime = next((index for index, line in enumerate(lines) if line.startswith("runtime: ")), None)
        if runtime is None:
            assert lines[0] == expected[0]
            assert not any(line.startswith(("config: ", "Phase ")) for line in lines)
        else:
            assert lines[runtime - 1] == expected[0]
            if settings_kind == "configured":
                assert lines[0] == f"config: .check_rst.toml — sphinx-src=docs, build-dir={configured_build}"


@pytest.mark.integration
@pytest.mark.parametrize(
    ("target", "cwd_kind", "status", "hint_operand"),
    [
        pytest.param("-read me", "root", 1, "'docs/-read me.rst'", id="relative-document"),
        pytest.param("-read me", "source", 1, "'./-read me.rst'", id="option-like-document"),
        pytest.param("-read me", "foreign", 1, "'{project}/docs/-read me.rst'", id="absolute-document"),
        pytest.param("absent", "root", 1, None, id="control-unknown"),
        pytest.param("-READ ME", "root", 1, None, id="control-docname-case"),
        pytest.param("SyNtHeTiC", "root", 0, None, id="control-label"),
    ],
)
def test_refs_missing_label_hints_document_incoming_references(
    reader_project: Path, target: str, cwd_kind: str, status: int, hint_operand: str | None
) -> None:
    docs = reader_project / "docs"
    (docs / "-read me.rst").write_text(":orphan:\n\n#########\nRead me\n#########\n", encoding="utf-8")
    cwd = {"root": reader_project, "source": docs, "foreign": reader_project.parent / "foreign"}[cwd_kind]
    cwd.mkdir(exist_ok=True)
    config = () if cwd == reader_project else ("--config", str(reader_project / ".check_rst.toml"))

    result = _run_cli(cwd, *config, "refs", f"--target={target}")

    assert (result.returncode, result.stderr) == (status, "")
    config_line, settings, runtime, *body = result.stdout.splitlines()
    assert config_line.startswith("config: ")
    assert settings.startswith("Sphinx settings: ")
    assert runtime.startswith("runtime: ")
    expected = ["References to synthetic (index#synthetic):", "  (none)"]
    if status == 1:
        expected = [f"check_rst: no Sphinx label {target!r}"]
    if hint_operand is not None:
        operand = hint_operand.format(project=reader_project)
        expected.append(
            f"hint: list incoming references to the Sphinx document {target!r} with check_rst refs {operand}"
        )
    assert body == expected


@pytest.mark.integration
@pytest.mark.parametrize(("limit", "quiet"), [(3, False), (2, False), (3, True)])
def test_verified_outline_settings_count_toward_output_budget(reader_project: Path, limit: int, quiet: bool) -> None:
    flags = ("--quiet",) if quiet else ()
    result = _run_cli(
        reader_project, "outline", "--sections-only", "--max-output-lines", str(limit), *flags, "docs/index.rst"
    )
    lines = result.stdout.splitlines()
    total = 3 if quiet else 4
    shown = limit - 2
    skipped_outline = 2 if quiet else 3
    summary = (
        f"check_rst: output limited — {shown} of {total} detail line(s) shown, "
        f"{total - shown} skipped ({skipped_outline} outline); full output requires {total + 2} lines"
    )
    assert (result.returncode, result.stderr) == (0, "")
    assert len(lines) == limit
    if shown:
        configured_build = reader_project.parent / "configured-build"
        expected_first_line = (
            "Outline: docs/index.rst"
            if quiet
            else "Sphinx settings: config=.check_rst.toml (discovery), sphinx-src=docs (configuration), "
            f"build-dir={configured_build} (configuration)"
        )
        assert lines[0] == expected_first_line
    assert lines[-2] == summary
    assert lines[-1] == (
        "check_rst: 1 file(s) checked, 0 error(s), 0 warning(s), "
        "45 char(s) (= bytes, 19 distinct, 11 once), 1 space(s) (2%)"
    )


@pytest.mark.integration
@pytest.mark.parametrize("bounded", [False, True], ids=["filtered", "bounded"])
def test_verified_outline_counts_nested_entries_after_display_filters(tmp_path: Path, bounded: bool) -> None:
    (tmp_path / "conf.py").write_text('project = "Synthetic"\nexclude_patterns = ["_build"]\n', encoding="utf-8")
    (tmp_path / "index.rst").write_text(
        textwrap.dedent("""\
            #######
            Index
            #######

            .. toctree::

               child

            ***************
            First chapter
            ***************

            .. include:: part.inc

            ****************
            Second chapter
            ****************

            .. include:: part.inc
            """),
        encoding="utf-8",
    )
    (tmp_path / "child.rst").write_text(
        "#######\nChild\n#######\n\nA long enough child.\n\nIts line range overlaps the toctree.\n",
        encoding="utf-8",
    )
    (tmp_path / "part.inc").write_text(
        textwrap.dedent("""\
            ==========
            Included
            ==========

            --------
            Nested
            --------

            .. code-block:: text

               Example.

            Quotation:

               Quoted text.

            .. list-table::

               * - Cell

            .. note::

               A remark.

            .. A comment.

            * A bullet.

            Term
               Definition.
            """),
        encoding="utf-8",
    )
    budget = ("--max-output-lines", "10") if bounded else ()
    result = _run_cli(
        tmp_path,
        "--no-config",
        "--sphinx-src",
        ".",
        "--build-dir",
        "_build",
        "outline",
        "--verbose",
        "--word-samples",
        "0",
        "--sections-only",
        "--outline-depth",
        "3",
        *budget,
        "index.rst",
        env_overrides={"PYTHONIOENCODING": "utf-8"},
    )

    # Each included heading counts only its own instance, even though both
    # have the same displayed filename and range. The child has no counts.
    included = (
        "          part.inc:1-30:=o Included "
        "[1 subsection, 1 code block, 1 blockquote, 1 table, 1 admonition, 1 comment, 2 lists]\n"
    )
    expected = (
        "Sphinx settings: config=disabled (CLI), sphinx-src=. (CLI), build-dir=_build (CLI)\n"
        "Outline: index.rst\n"
        "  levels: 1 '#o' (1), 2 '*o' (2), 3 '=o' (2), 4 '-o' (2), 7 sections total; next free section char: '^'\n"
        "  blocks: 2 code blocks, 2 blockquotes, 2 tables, 2 admonitions, 2 comments, 4 lists, 1 toctree, 2 includes\n"
        "  1-19:#o Index [2 subsections, 1 toctree]\n"
        "          child:1-7:#o Child\n"
        "      9-13:*o First chapter [1 subsection]\n"
        f"{included}"
    )
    status = (
        "check_rst: 1 file(s) checked, 0 error(s), 0 warning(s), "
        "189 char(s) (= bytes, 24 distinct, 5 once), 10 space(s) (5%)\n"
    )
    if bounded:
        expected += (
            "check_rst: output limited — 8 of 13 detail line(s) shown, 5 skipped (3 outline); "
            f"full output requires 15 lines\n{status}"
        )
    else:
        expected += (
            f"      15-19:*o Second chapter [1 subsection]\n{included}"
            "  (21 entries hidden — --outline-depth 3, --sections-only)\n"
            f"{status}"
            "lines: 19 total (6 empty, 32%), length min/avg/max 5/13/21 chars (= bytes)\n"
            "words: 20 total, 12 distinct (5 once), length min/avg/max 2/8/16\n"
        )
    assert (result.returncode, result.stderr) == (0, "")
    assert result.stdout.encode("utf-8", errors="surrogateescape") == expected.encode("utf-8")


@pytest.mark.integration
def test_verified_check_keeps_nested_code_role_warning(tmp_path: Path) -> None:
    (tmp_path / "conf.py").write_text(
        'project = "nested-code-check"\nroot_doc = "index"\n',
        encoding="utf-8",
    )
    document = tmp_path / "index.rst"
    document.write_text("Some **outer :code:`value`** text.\n", encoding="utf-8")

    verified = _run_cli(
        tmp_path,
        "--sphinx-src",
        str(tmp_path),
        "--build-dir",
        str(tmp_path / "_build"),
        "check",
        str(document),
    )
    heuristic = _run_cli(tmp_path, "check", str(document))

    expected = "WARNING: nested inline markup in bold span"
    assert (verified.returncode, verified.stderr) == (0, "")
    assert (heuristic.returncode, heuristic.stderr) == (0, "")
    assert verified.stdout.count(expected) == heuristic.stdout.count(expected) == 1


@pytest.mark.integration
def test_verified_context_fragment_keeps_nested_code_role_warning(tmp_path: Path) -> None:
    (tmp_path / "conf.py").write_text(
        'project = "nested-code-context"\nroot_doc = "index"\nexclude_patterns = ["part.rst"]\n',
        encoding="utf-8",
    )
    (tmp_path / "index.rst").write_text(
        "Index\n=====\n\n.. include:: part.rst\n",
        encoding="utf-8",
    )
    fragment = tmp_path / "part.rst"
    fragment.write_text(
        "=======\nSection\n=======\n\n**outer :code:`value`**\n",
        encoding="utf-8",
    )

    result = _run_verified_context(tmp_path, tmp_path / "_build", "part:Section", fragment)

    assert (result.returncode, result.stderr) == (0, "")
    assert "WARNING: nested inline markup in bold span" in result.stdout
    assert "WARNING: standalone bold line" not in result.stdout


@pytest.mark.integration
def test_verified_context_refreshes_document_added_since_warm_build(tmp_path: Path) -> None:
    """A new standalone document must not disappear behind a stale cache."""
    warm_build = tmp_path / "warm-build"
    cold_build = tmp_path / "cold-build"
    (tmp_path / "conf.py").write_text('project = "added-document"\n', encoding="utf-8")
    index = tmp_path / "index.rst"
    index.write_text(
        "Index\n=====\n\n.. toctree::\n\n   a\n",
        encoding="utf-8",
    )
    includer = tmp_path / "a.rst"
    includer.write_text("A\n=\n\nText.\n", encoding="utf-8")

    warm_up = _run_verified_context(tmp_path, warm_build, "a:A", includer)
    assert (warm_up.returncode, warm_up.stderr) == (0, "")

    included = tmp_path / "part.rst"
    included.write_text("Shared\n------\n\nBody.\n", encoding="utf-8")
    includer.write_text("A\n=\n\nText.\n\n.. include:: part.rst\n", encoding="utf-8")

    warm = _run_verified_context(tmp_path, warm_build, "part:Shared", included)
    cold = _run_verified_context(tmp_path, cold_build, "part:Shared", included)

    assert cold.returncode == 1
    assert "a.rst reports depth 2 and standalone use reports depth 1" in cold.stdout
    warm_settings, _, warm_body = warm.stdout.partition("\n")
    cold_settings, _, cold_body = cold.stdout.partition("\n")
    assert warm_settings == "Sphinx settings: config=none (default), sphinx-src=. (CLI), build-dir=warm-build (CLI)"
    assert cold_settings == "Sphinx settings: config=none (default), sphinx-src=. (CLI), build-dir=cold-build (CLI)"
    assert (warm.returncode, warm_body, warm.stderr) == (cold.returncode, cold_body, cold.stderr)


@pytest.mark.integration
def test_verified_context_refreshes_document_excluded_since_warm_build(tmp_path: Path) -> None:
    """A newly excluded include must lose its stale standalone context."""
    warm_build = tmp_path / "warm-build"
    cold_build = tmp_path / "cold-build"
    config = tmp_path / "conf.py"
    config.write_text('project = "excluded-document"\n', encoding="utf-8")
    index = tmp_path / "index.rst"
    index.write_text(
        "Index\n=====\n\n.. toctree::\n\n   a\n",
        encoding="utf-8",
    )
    included = tmp_path / "part.rst"
    included.write_text("Shared\n------\n\nBody.\n", encoding="utf-8")
    includer = tmp_path / "a.rst"
    includer.write_text("A\n=\n\nText.\n\n.. include:: part.rst\n", encoding="utf-8")

    warm_up = _run_verified_context(tmp_path, warm_build, "index:Index", index)
    assert (warm_up.returncode, warm_up.stderr) == (0, "")
    config.write_text(
        'project = "excluded-document"\nexclude_patterns = ["part.rst"]\n',
        encoding="utf-8",
    )

    warm = _run_verified_context(tmp_path, warm_build, "part:Shared", included)
    cold = _run_verified_context(tmp_path, cold_build, "part:Shared", included)

    assert (cold.returncode, cold.stderr) == (0, "")
    assert "selector: part:Shared" in cold.stdout
    warm_settings, _, warm_body = warm.stdout.partition("\n")
    cold_settings, _, cold_body = cold.stdout.partition("\n")
    assert warm_settings == "Sphinx settings: config=none (default), sphinx-src=. (CLI), build-dir=warm-build (CLI)"
    assert cold_settings == "Sphinx settings: config=none (default), sphinx-src=. (CLI), build-dir=cold-build (CLI)"
    assert (warm.returncode, warm_body, warm.stderr) == (cold.returncode, cold_body, cold.stderr)


@pytest.mark.integration
def test_contract_version_is_stable_machine_readable_integer(tmp_path: Path) -> None:
    result = _run_cli(tmp_path, "--contract-version")

    assert result.returncode == 0
    assert result.stdout == "2\n"
    assert result.stderr == ""


@pytest.mark.integration
@pytest.mark.parametrize(
    "stdout_error_handler",
    [
        pytest.param("strict", id="strict-e.g.-fr_FR.UTF-8"),
        pytest.param("surrogateescape", id="surrogateescape-e.g.-C.utf8"),
    ],
)
def test_diff_fast_preview_never_tracebacks_on_non_utf8_filename(
    tmp_path: Path,
    stdout_error_handler: str,
) -> None:
    """``diff --fast`` must emit its complete byte-named-file preview for a
    non-UTF-8-named file, never a raw traceback — regardless of the
    interpreter's stdout text error handler, which a real locale selects
    two different ways: a "real" language locale (e.g. this Ubuntu dev
    host's fr_FR.UTF-8) leaves Python's default 'strict' handler in place;
    the C/POSIX locale family (e.g. Gentoo dev host gl63's C.utf8)
    auto-activates PEP 540 UTF-8 mode, which sets 'surrogateescape'
    instead. Confirmed live on both real dev hosts, 2026-09-22: this exact
    command crashes under the former, does not under the latter.
    PYTHONIOENCODING reproduces both deterministically here without
    depending on which locales happen to be generated on whichever host
    runs this suite.

    The original regression was one instance of a CLI-wide output-boundary
    defect: ``check``, ``outline``, ``list-table``, and JSON output also
    failed or became lossy when a filesystem surrogate reached stdout. The
    assertions below require the real result, not merely the absence of a
    traceback, so an exception handler or silently omitted preview cannot
    produce a vacuous pass."""
    raw_path = os.fsencode(tmp_path) + b"/non_utf8_\xff.rst"
    fd = os.open(raw_path, os.O_WRONLY | os.O_CREAT, 0o600)
    os.write(fd, b"Title\n=====\n\nBody.\n")
    os.close(fd)
    subprocess.run(["git", "init", "--quiet"], cwd=tmp_path, check=True, capture_output=True)

    result = _run_cli(
        tmp_path,
        "diff",
        "--fast",
        env_overrides={"PYTHONIOENCODING": f"utf-8:{stdout_error_handler}"},
    )

    decoded_path = os.fsdecode(raw_path)
    assert result.returncode == 1
    assert result.stderr == ""
    assert result.stdout.startswith(f"--- {decoded_path}\n+++ {decoded_path}\n")
    assert "+#######\n Title\n-=====\n+#######\n" in result.stdout
    assert result.stdout.splitlines()[-1] == ("check_rst: 1 file(s) checked, 0 error(s), 1 file(s) would change")


@pytest.mark.integration
def test_outline_strict_stdout_preserves_non_utf8_filename(tmp_path: Path) -> None:
    """The startup output policy protects ordinary reports, not only diffs."""
    raw_path = os.fsencode(tmp_path) + b"/non_utf8_\xff.rst"
    fd = os.open(raw_path, os.O_WRONLY | os.O_CREAT, 0o600)
    os.write(fd, b"#######\nTitle\n#######\n\nBody.\n")
    os.close(fd)
    decoded_path = os.fsdecode(raw_path)

    result = _run_cli(
        tmp_path,
        "--no-config",
        "outline",
        decoded_path,
        env_overrides={"PYTHONIOENCODING": "utf-8:strict"},
    )

    assert result.returncode == 0
    assert result.stderr == ""
    assert f"Outline: {decoded_path}\n" in result.stdout
    assert result.stdout.splitlines()[-1].startswith("check_rst: 1 file(s) checked, 0 error(s)")


@pytest.mark.integration
def test_json_strict_stdout_escapes_non_utf8_filename_and_round_trips_bytes(
    tmp_path: Path,
) -> None:
    """JSON stays valid UTF-8 while retaining the reversible path surrogate."""
    raw_path = os.fsencode(tmp_path) + b"/non_utf8_\xff.rst"
    fd = os.open(raw_path, os.O_WRONLY | os.O_CREAT, 0o600)
    os.write(fd, b"#######\nTitle\n#######\n\nBody.\n")
    os.close(fd)

    result = _run_cli(
        tmp_path,
        "--no-config",
        "check",
        "--format=json",
        os.fsdecode(raw_path),
        env_overrides={"PYTHONIOENCODING": "utf-8:strict"},
    )

    assert result.returncode == 0
    assert result.stderr == ""
    wire_bytes = result.stdout.encode("utf-8")
    assert b"\\udcff" in wire_bytes
    report = json.loads(wire_bytes)
    assert os.fsencode(report["files"][0]["path"]) == raw_path


@pytest.mark.integration
def test_json_report_survives_third_party_stderr(tmp_path: Path) -> None:
    """A noisy trusted conf.py must not replace a valid report with a false empty pass."""
    (tmp_path / "conf.py").write_text(
        'import sys\nprint("CONF-NOISE", file=sys.stderr)\nproject = "t"\nextensions = []\n',
        encoding="utf-8",
    )
    document = tmp_path / "index.rst"
    document.write_text("#######\nIndex\n#######\n\nClean prose.\n", encoding="utf-8")

    result = _run_cli(tmp_path, "--sphinx-src", str(tmp_path), "check", "--format=json", str(document))

    assert result.returncode == 0
    payload = json.loads(result.stdout)
    assert payload["mode"] == "verified"
    assert payload["summary"]["files_checked"] == 1
    assert payload["files"][0]["path"] == str(document)
    assert "CONF-NOISE" in result.stderr


@pytest.mark.integration
def test_json_report_survives_third_party_stdout(tmp_path: Path) -> None:
    """A trusted conf.py writing stdout must not erase the machine report."""
    (tmp_path / "conf.py").write_text(
        'print("CONF-STDOUT-NOISE")\nproject = "t"\nextensions = []\n',
        encoding="utf-8",
    )
    document = tmp_path / "index.rst"
    document.write_text("#######\nIndex\n#######\n\nClean prose.\n", encoding="utf-8")

    result = _run_cli(tmp_path, "--sphinx-src", str(tmp_path), "check", "--format=json", str(document))

    assert result.returncode == 0
    payload = json.loads(result.stdout)
    assert payload["mode"] == "verified"
    assert payload["summary"]["files_checked"] == 1
    assert payload["files"][0]["path"] == str(document)
    assert "CONF-STDOUT-NOISE" in result.stderr


@pytest.mark.integration
@pytest.mark.parametrize(
    ("project_options", "report_options", "has_config", "settings"),
    [
        pytest.param(
            (),
            (),
            True,
            {
                "config": (".check_rst.toml", "discovery"),
                "source": ("docs", "configuration"),
                "build_dir": ("configured-build", "configuration"),
            },
            id="configured",
        ),
        pytest.param(
            ("--config", ".check_rst.toml", "--sphinx-src", "docs", "--build-dir", "cli-build"),
            ("--quiet",),
            True,
            {
                "config": (".check_rst.toml", "cli"),
                "source": ("docs", "cli"),
                "build_dir": ("cli-build", "cli"),
            },
            id="override-quiet",
        ),
        pytest.param(
            ("--no-config", "--sphinx-src", "docs"),
            ("--verbose",),
            True,
            {"config": (None, "cli"), "source": ("docs", "cli"), "build_dir": (None, "default")},
            id="disabled-verbose",
        ),
        pytest.param(
            ("--sphinx-src", "docs"),
            (),
            False,
            {"config": (None, "default"), "source": ("docs", "cli"), "build_dir": (None, "default")},
            id="absent",
        ),
        pytest.param(("--no-config",), (), True, None, id="heuristic"),
    ],
)
def test_verified_json_reports_effective_sphinx_settings_once(
    tmp_path: Path,
    project_options: tuple[str, ...],
    report_options: tuple[str, ...],
    has_config: bool,
    settings: dict[str, tuple[str | None, str]] | None,
) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "conf.py").write_text('project = "test"\n', encoding="utf-8")
    (docs / "index.rst").write_text("#######\nIndex\n#######\n\nBody.\n", encoding="utf-8")
    if has_config:
        (tmp_path / ".check_rst.toml").write_text(
            'sphinx-src = "docs"\nbuild-dir = "configured-build"\n', encoding="utf-8"
        )
    temporary = tmp_path / "temporary"
    temporary.mkdir()
    result = _run_cli(
        tmp_path,
        *project_options,
        "check",
        "--format=json",
        *report_options,
        "docs/index.rst",
        env_overrides={"TMPDIR": str(temporary)},
    )

    assert (result.returncode, result.stderr) == (0, ""), result.stdout
    data = json.loads(result.stdout)
    assert data["schema_version"] == 1
    assert data["runtime"]["check_rst"]["contract_version"] == 2
    assert data["files"][0]["path"] == "docs/index.rst"
    assert not list(temporary.iterdir())
    if settings is None:
        assert data["mode"] == "heuristic"
        assert "sphinx_settings" not in data
        assert not (tmp_path / "configured-build").exists()
    else:
        assert data["mode"] == "verified"
        assert data.get("sphinx_settings") == {
            key: {"path": str(tmp_path / path) if path is not None else None, "origin": origin}
            for key, (path, origin) in settings.items()
        }


@pytest.mark.integration
@pytest.mark.parametrize(
    ("selection", "status", "errors"),
    [
        pytest.param(("--recursive", "--exclude", "*.rst", "docs"), 0, [], id="empty-selection"),
        pytest.param(
            ("docs/missing.rst",),
            1,
            [{"kind": "command", "message": "check_rst: docs/missing.rst: file not found"}],
            id="early-command-failure",
        ),
    ],
)
def test_verified_json_early_envelopes_omit_sphinx_settings(
    reader_project: Path, selection: tuple[str, ...], status: int, errors: list[dict[str, str]]
) -> None:
    result = _run_cli(reader_project, "check", "--format=json", *selection)

    assert (result.returncode, result.stderr) == (status, "")
    data = json.loads(result.stdout)
    assert data["mode"] == "unavailable"
    assert data["files"] == []
    assert data["errors"] == errors
    assert data["summary"]["files_checked"] == 0
    assert data["summary"]["errors"] == len(errors)
    assert "sphinx_settings" not in data


@pytest.mark.integration
def test_verified_json_report_with_finding_error_keeps_sphinx_settings(reader_project: Path) -> None:
    (reader_project / "docs/index.rst").write_text("#########\nIndex\n#########\n\nBody.\n", encoding="utf-8")

    result = _run_cli(reader_project, "check", "--format=json", "docs/index.rst")

    assert (result.returncode, result.stderr) == (1, "")
    data = json.loads(result.stdout)
    assert data["mode"] == "verified"
    assert data["summary"]["errors"] == 1
    file = data["files"][0]
    assert file["path"] == "docs/index.rst"
    assert [(finding["severity"], finding["code"]) for finding in file["findings"]] == [("ERROR", "adornment.length")]
    assert data["sphinx_settings"] == {
        "config": {"path": str(reader_project / ".check_rst.toml"), "origin": "discovery"},
        "source": {"path": str(reader_project / "docs"), "origin": "configuration"},
        "build_dir": {"path": str(reader_project.parent / "configured-build"), "origin": "configuration"},
    }


@pytest.mark.integration
def test_c_locale_text_output_escapes_unencodable_unicode_without_crashing(tmp_path: Path) -> None:
    """An uncoerced ASCII console needs display fallback for ordinary Unicode text."""
    document = tmp_path / "document.rst"
    document.write_text("########\nRésumé\n########\n", encoding="utf-8")

    result = _run_cli(
        tmp_path,
        "--no-config",
        "outline",
        str(document),
        env_overrides={"LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0"},
    )

    assert result.returncode == 0
    assert "Traceback" not in result.stderr
    assert r"R\xe9sum\xe9" in result.stdout


@pytest.fixture
def black_box_project(tmp_path: Path) -> Path:
    """Copy and commit the standing multi-construct Sphinx project."""
    shutil.copytree(FIXTURE_ROOT, tmp_path, dirs_exist_ok=True)
    commands = (
        ("init", "--quiet"),
        ("config", "user.email", "test@example.com"),
        ("config", "user.name", "Test User"),
        ("add", "."),
        ("commit", "--quiet", "-m", "fixture baseline"),
    )
    for command in commands:
        subprocess.run(["git", *command], cwd=tmp_path, check=True, capture_output=True)
    return tmp_path


@pytest.mark.integration
@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ([], "the following arguments are required: COMMAND"),
        (["unknown-command"], "argument COMMAND: invalid choice"),
        (["check", "--unknown-option"], "unrecognized arguments: --unknown-option"),
        (["--sphinx-src"], "argument --sphinx-src: expected one argument"),
        (["context", "entry"], "the following arguments are required: FILE"),
        (["check", "--config", "project.toml"], "unrecognized arguments: --config"),
        (["compare", "--snapshots", "old.json"], "expected 2 arguments"),
        (["diff-json", "old.json", "new.json"], "argument COMMAND: invalid choice"),
        (["list-table", "--only", "not-an-integer"], "argument --only: invalid int value"),
        (["entitle", "Title"], "the following arguments are required: FILE"),
    ],
)
def test_black_box_argparse_errors_use_stderr_and_status_2(
    tmp_path: Path,
    arguments: list[str],
    message: str,
) -> None:
    result = _run_cli(tmp_path, *arguments)

    assert result.returncode == 2
    assert result.stdout == ""
    assert "usage: check_rst" in result.stderr
    assert message in result.stderr
    assert "Traceback" not in result.stderr


@pytest.mark.integration
@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["--config", "a.toml", "--no-config", "check"], "--no-config is incompatible with --config"),
        (["--build-dir", "build", "check"], "--build-dir requires verified Sphinx mode"),
        (["--sphinx-src", "docs", "hierarchy"], "hierarchy is self-contained"),
        (
            ["--config", "a.toml", "compare", "--snapshots", "old.json", "new.json"],
            "compare --snapshots is self-contained",
        ),
        (["outline", "--max-output-lines", "1"], "--max-output-lines must be >= 2"),
        (["--sphinx-src", "docs", "entitle", "Title", "file.rst"], "entitle does not run Sphinx"),
    ],
)
def test_black_box_runtime_argument_conflicts_use_stdout_and_status_1(
    tmp_path: Path,
    arguments: list[str],
    message: str,
) -> None:
    result = _run_cli(tmp_path, *arguments)

    assert result.returncode == 1
    assert message in result.stdout
    assert result.stderr == ""
    assert "Traceback" not in result.stdout


@pytest.mark.integration
@pytest.mark.parametrize("command", ["check", "outline"])
def test_black_box_directory_operand_requires_recursive(tmp_path: Path, command: str) -> None:
    directory = tmp_path / "docs"
    directory.mkdir()

    result = _run_cli(tmp_path, "--no-config", command, str(directory))

    assert result.returncode == 1
    assert result.stdout == (
        f"check_rst: {directory} is a directory: use --recursive to check the .rst files under it\n"
    )
    assert result.stderr == ""


@pytest.mark.integration
def test_black_box_json_directory_operand_uses_failure_document(tmp_path: Path) -> None:
    directory = tmp_path / "docs"
    directory.mkdir()
    message = f"check_rst: {directory} is a directory: use --recursive to check the .rst files under it"

    result = _run_cli(tmp_path, "--no-config", "check", "--format=json", str(directory))

    assert result.returncode == 1
    assert result.stderr == ""
    payload = json.loads(result.stdout)
    assert payload["mode"] == "unavailable"
    assert payload["files"] == []
    assert payload["errors"] == [{"kind": "command", "message": message}]
    assert payload["summary"]["errors"] == 1


@pytest.mark.integration
def test_black_box_directory_operand_refuses_mixed_file_list(tmp_path: Path) -> None:
    directory = tmp_path / "docs"
    directory.mkdir()
    document = tmp_path / "valid.rst"
    document.write_text("Valid\n=====\n", encoding="utf-8")

    result = _run_cli(tmp_path, "--no-config", "check", str(directory), str(document))

    assert result.returncode == 1
    assert result.stdout == (
        f"check_rst: {directory} is a directory: use --recursive to check the .rst files under it\n"
    )
    assert result.stderr == ""


@pytest.mark.integration
def test_black_box_non_rst_file_list_remains_no_op(tmp_path: Path) -> None:
    markdown = tmp_path / "README.md"
    script = tmp_path / "tool.py"
    markdown.write_text("# Notes\n", encoding="utf-8")
    script.write_text("pass\n", encoding="utf-8")

    result = _run_cli(tmp_path, "--no-config", "check", str(markdown), str(script))

    assert result.returncode == 0
    assert result.stdout == "check_rst: no .rst files in the list — nothing to do\n"
    assert result.stderr == ""


@pytest.mark.integration
def test_black_box_diff_help_explains_complete_patch_contract(tmp_path: Path) -> None:
    """A cold reader must learn why report truncation is absent from diff."""
    result = _run_cli(tmp_path, "diff", "--help")

    assert result.returncode == 0
    assert result.stderr == ""
    help_text = " ".join(result.stdout.split())
    assert "--max-output-lines is intentionally unavailable" in help_text
    assert "a truncated patch could look complete or applicable" in help_text
    assert "narrow the file scope instead" in help_text


_PREVIEW_NOTE = b"Note with detail.  \n"
_PREVIEW_GRID = b"+---+---+\n| A | B |\n+===+===+\n| 1 | 2 |\n+---+---+\n"
_PREVIEW_HEADER = b"--- doc.rst\n+++ doc.rst\n"
_DIFF_LF_PATCH = _PREVIEW_HEADER + b"@@ -1 +1 @@\n-Note with detail.  \n+Note with detail.\n"
_ENTITLE_INSERTION = b"+###########\n+New title\n+###########\n+\n+Note with detail.\n"
_ENTITLE_LF_PATCH = _PREVIEW_HEADER + b"@@ -1 +1,5 @@\n-Note with detail.  \n" + _ENTITLE_INSERTION
_LIST_TABLE_LF_PATCH = (
    _PREVIEW_HEADER + b"@@ -1,7 +1,10 @@\n-+---+---+\n-| A | B |\n-+===+===+\n-| 1 | 2 |\n-+---+---+\n"
    b"+.. list-table::\n+   :header-rows: 1\n+   :widths: 3 3\n+\n+   * - A\n+     - B\n+   * - 1\n+     - 2\n"
    b" \n Note with detail.  \n"
)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("mode", "original", "expected_patch"),
    [
        pytest.param("diff", b"Note\fwith detail.  \n", None, id="diff-form-feed"),
        pytest.param("diff", b"Note\vwith detail.  \n", None, id="diff-vertical-tab"),
        pytest.param("diff", b"Note\xc2\x85with detail.  \n", None, id="diff-next-line"),
        pytest.param("diff", b"Note\xe2\x80\xa8with detail.  \n", None, id="diff-line-separator"),
        pytest.param("diff", _PREVIEW_NOTE.removesuffix(b"\n"), None, id="diff-unterminated"),
        pytest.param("fast", b"Note\fwith detail.  \n", None, id="fast-form-feed"),
        pytest.param("fast", b"Note\vwith detail.  \n", None, id="fast-vertical-tab"),
        pytest.param("fast", _PREVIEW_NOTE.removesuffix(b"\n"), None, id="fast-unterminated"),
        pytest.param("entitle", b"Note\fwith detail.  \n", None, id="entitle-form-feed"),
        pytest.param("entitle", b"Note\vwith detail.  \n", None, id="entitle-vertical-tab"),
        pytest.param("list-table", _PREVIEW_GRID + b"\nNote\fwith detail.  \n", None, id="list-table-form-feed"),
        pytest.param("list-table", _PREVIEW_GRID + b"\nNote\vwith detail.  \n", None, id="list-table-vertical-tab"),
        pytest.param("list-table", _PREVIEW_GRID.removesuffix(b"\n"), None, id="list-table-unterminated"),
        pytest.param("list-table", _PREVIEW_GRID.replace(b"\n", b"\r\n"), None, id="list-table-crlf"),
        pytest.param("diff", _PREVIEW_NOTE, _DIFF_LF_PATCH, id="diff-lf-control"),
        pytest.param("fast", _PREVIEW_NOTE, _DIFF_LF_PATCH, id="fast-lf-control"),
        pytest.param("entitle", _PREVIEW_NOTE, _ENTITLE_LF_PATCH, id="entitle-lf-control"),
        pytest.param(
            "list-table", _PREVIEW_GRID + b"\n" + _PREVIEW_NOTE, _LIST_TABLE_LF_PATCH, id="list-table-lf-control"
        ),
        pytest.param(
            "diff",
            _PREVIEW_NOTE.replace(b"\n", b"\r\n"),
            _DIFF_LF_PATCH.replace(b"-Note with detail.  \n", b"-Note with detail.  \r\n"),
            id="diff-crlf-control",
        ),
        pytest.param(
            "fast",
            _PREVIEW_NOTE.replace(b"\n", b"\r\n"),
            _DIFF_LF_PATCH.replace(b"-Note with detail.  \n", b"-Note with detail.  \r\n"),
            id="fast-crlf-control",
        ),
        pytest.param(
            "entitle",
            _PREVIEW_NOTE.replace(b"\n", b"\r\n"),
            _ENTITLE_LF_PATCH.replace(b"-Note with detail.  \n", b"-Note with detail.  \r\n"),
            id="entitle-crlf-control",
        ),
        pytest.param(
            "entitle",
            _PREVIEW_NOTE.removesuffix(b"\n"),
            _PREVIEW_HEADER
            + b"@@ -1 +1,5 @@\n-Note with detail.  \n\\ No newline at end of file\n"
            + _ENTITLE_INSERTION
            + b"\\ No newline at end of file\n",
            id="entitle-unterminated-control",
        ),
    ],
)
def test_preview_patch_matches_write(tmp_path: Path, mode: str, original: bytes, expected_patch: bytes | None) -> None:
    preview_args, write_args, preview_exit = {
        "diff": (("diff",), ("fix",), 1),
        "fast": (("diff", "--fast"), ("fix", "--fast"), 1),
        "entitle": (("entitle", "New title"), ("entitle", "New title", "--apply"), 0),
        "list-table": (("list-table",), ("list-table", "--apply"), 1),
    }[mode]
    source = tmp_path / "doc.rst"
    source.write_bytes(original)
    encoding = {"PYTHONIOENCODING": "utf-8"}
    preview = _run_cli(tmp_path, "--no-config", *preview_args, source.name, env_overrides=encoding)
    assert (preview.returncode, preview.stderr) == (preview_exit, ""), preview.stdout
    assert source.read_bytes() == original
    write = _run_cli(tmp_path, "--no-config", *write_args, source.name, env_overrides=encoding)
    assert (write.returncode, write.stderr) == (0, ""), write.stdout
    written = source.read_bytes()
    assert written != original

    # Extract the single file's hunks from the report without re-splitting
    # CRLF or embedded separators, or repairing an incomplete hunk.
    output = preview.stdout.encode("utf-8")
    match = re.search(rb"^--- doc\.rst\n\+\+\+ doc\.rst\n(?:@@ [^\n]*\n(?:[ +\\-][^\n]*\n)+)+", output, re.MULTILINE)
    assert match is not None, preview.stdout
    patch = match.group()
    if expected_patch is not None:
        assert patch == expected_patch

    copy = tmp_path / "copy"
    copy.mkdir()
    target = copy / source.name
    target.write_bytes(original)
    applied = subprocess.run(["git", "apply", "-p0"], cwd=copy, input=patch, capture_output=True, check=False)
    assert applied.returncode == 0, applied.stderr
    assert target.read_bytes() == written


@pytest.mark.integration
@pytest.mark.parametrize("verbosity", [(), ("--verbose",)], ids=["default", "verbose"])
def test_verified_full_diff_and_fix_report_sphinx_settings_before_results(
    tmp_path: Path, verbosity: tuple[str, ...]
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "conf.py").write_text('project = "test"\n', encoding="utf-8")
    (project / ".check_rst.toml").write_text('sphinx-src = "."\nbuild-dir = "cache"\n', encoding="utf-8")
    index = project / "index.rst"
    original = b"#######\nIndex\n#######\n\nBody.  \n"
    index.write_bytes(original)
    patch = b"--- index.rst\n+++ index.rst\n@@ -2,4 +2,4 @@\n Index\n #######\n \n-Body.  \n+Body.\n"
    regular_diff = _run_cli(project, "diff", *verbosity, "index.rst")
    quiet_diff = _run_cli(project, "diff", "--quiet", "index.rst")
    quiet_check = _run_cli(project, "check", "--quiet", "index.rst")
    for result in (regular_diff, quiet_diff):
        assert (result.returncode, result.stderr) == (1, ""), result.stdout
        assert patch in result.stdout.encode("utf-8")
    assert (quiet_check.returncode, quiet_check.stderr) == (1, "")
    assert index.read_bytes() == original

    copy = tmp_path / "copy"
    copy.mkdir()
    (copy / "index.rst").write_bytes(original)
    applied = subprocess.run(["git", "apply", "-p0"], cwd=copy, input=patch, capture_output=True, check=False)
    assert applied.returncode == 0, applied.stderr
    expected = (copy / "index.rst").read_bytes()

    regular_fix = _run_cli(project, "fix", *verbosity, "index.rst")
    assert index.read_bytes() == expected
    index.write_bytes(original)
    quiet_fix = _run_cli(project, "fix", "--quiet", "index.rst")
    assert index.read_bytes() == expected
    for result in (regular_fix, quiet_fix):
        assert (result.returncode, result.stderr) == (0, ""), result.stdout
    for result in (quiet_diff, quiet_fix, quiet_check):
        assert "Sphinx settings: " not in result.stdout

    header = (
        "Sphinx settings: config=.check_rst.toml (discovery), sphinx-src=. (configuration), "
        "build-dir=cache (configuration)"
    )
    for result, marker in ((regular_diff, "--- index.rst"), (regular_fix, "✓ index.rst: hygiene fix applied")):
        lines = result.stdout.splitlines()
        assert [line for line in lines if line.startswith("Sphinx settings: ")] == [header]
        runtime = next(i for i, line in enumerate(lines) if line.startswith("runtime: "))
        assert lines[runtime - 1] == header
        assert runtime < next(i for i, line in enumerate(lines) if line.startswith(marker))


@pytest.mark.integration
@pytest.mark.parametrize(
    ("options", "select_includers"),
    [
        pytest.param((), False, id="full"),
        pytest.param(("--quiet",), False, id="full-quiet"),
        pytest.param(("--fast",), False, id="fast"),
        pytest.param(("--fast", "--quiet"), False, id="fast-quiet"),
        pytest.param(("--quiet",), True, id="all-includers-selected"),
    ],
)
def test_diff_reports_unjudged_includers_outside_the_patch(
    tmp_git_repo: Path, options: tuple[str, ...], *, select_includers: bool
) -> None:
    fragment = tmp_git_repo / "frag.rst"
    fragment.write_bytes(b"Fragment paragraph.\n")
    (tmp_git_repo / "mid.rst").write_bytes(b"Middle paragraph.\n\n.. include:: frag.rst\n")
    (tmp_git_repo / "top.rst").write_bytes(b"Top paragraph.\n\n.. include:: mid.rst\n")
    files = ("frag.rst", "mid.rst", "top.rst") if select_includers else ("frag.rst",)
    arguments = ("--no-config", "diff", *options, *files)
    encoding = {"PYTHONIOENCODING": "utf-8:surrogateescape"}

    clean = _run_cli(tmp_git_repo, *arguments, env_overrides=encoding)
    fragment.write_bytes(b"Fragment paragraph.   \n")
    dirty = _run_cli(tmp_git_repo, *arguments, env_overrides=encoding)

    assert clean.returncode == 0, clean.stdout
    assert dirty.returncode == 1, dirty.stdout
    assert clean.stderr == dirty.stderr == ""
    assert b"--- frag.rst\n" not in clean.stdout.encode("utf-8", errors="surrogateescape")
    output = dirty.stdout.encode("utf-8", errors="surrogateescape")
    patch = re.search(rb"^--- frag\.rst\n\+\+\+ frag\.rst\n@@[^\n]*\n(?:[ +-][^\n]*\n)+", output, re.MULTILINE)
    assert patch is not None, dirty.stdout
    assert patch.group() == b"--- frag.rst\n+++ frag.rst\n@@ -1 +1 @@\n-Fragment paragraph.   \n+Fragment paragraph.\n"
    assert fragment.read_bytes() == b"Fragment paragraph.   \n"

    possible = "possible " if "--fast" in options else ""
    hint = (
        f"check_rst: 2 {possible}includer(s) of the selected file(s) not judged by diff; "
        "run check on the same files to judge them"
    )
    expected = [] if select_includers else [hint]
    clean_lines = clean.stdout.splitlines()
    dirty_lines = dirty.stdout.splitlines()
    assert "0 error(s)" in clean_lines[-1]
    assert "1 file(s) would change" in dirty_lines[-1]
    marker = "includer(s) of the selected file(s)"
    assert [line for line in clean_lines if marker in line] == expected
    assert [line for line in dirty_lines if marker in line] == expected
    if expected:
        assert output.index(hint.encode("utf-8") + b"\n") < patch.start()


@pytest.mark.integration
@pytest.mark.parametrize("command", ["fix", "diff"])
def test_full_hygiene_only_command_reports_unjudged_includers(tmp_path: Path, command: str) -> None:
    (tmp_path / "frag.rst").write_bytes(b"Fragment paragraph.\n")
    (tmp_path / "host.rst").write_bytes(b"Main paragraph.\n\n.. include:: frag.rst\n")
    result = _run_cli(tmp_path, "--no-config", command, "--no-adornments", "--quiet", "frag.rst")

    assert result.returncode == 0, result.stdout
    assert [line for line in result.stdout.splitlines() if "includer(s) of the selected file(s)" in line] == [
        f"check_rst: 1 includer(s) of the selected file(s) not judged by {command}; "
        "run check on the same files to judge them"
    ]


@pytest.mark.integration
def test_label_navigation_and_exact_incoming_references(tmp_path: Path) -> None:
    """A label definition and its users must remain distinguishable from the containing file."""
    (tmp_path / "conf.py").write_text("project = 'Labels'\n", encoding="utf-8")
    (tmp_path / "index.rst").write_text(
        "Home\n====\n\nSee :ref:`first-label` and :ref:`second-label`.\n\n.. toctree::\n\n   page\n   other\n",
        encoding="utf-8",
    )
    page = tmp_path / "page.rst"
    page.write_text(
        "######\nPage\n######\n\n.. _first-label:\n.. _alias-label:\n\n*******\nFirst\n*******\n\n"
        ".. _second-label:\n\n********\nSecond\n********\n",
        encoding="utf-8",
    )
    (tmp_path / "other.rst").write_text(
        "Other\n=====\n\nSee :ref:`second-label` and :ref:`alias-label`.\n", encoding="utf-8"
    )
    common = ("--sphinx-src", str(tmp_path))

    outline = _run_cli(tmp_path, *common, "outline", "--sections-only", str(page))
    assert outline.returncode == 0
    assert "first-label" in outline.stdout
    assert "second-label" in outline.stdout

    context = _run_cli(tmp_path, *common, "context", "first-label", str(page))
    assert context.returncode == 0
    assert 'section "First"' in context.stdout
    assert "defined at: 5" in context.stdout

    targets = _run_cli(tmp_path, *common, "targets", "--exact", "first-label")
    assert targets.returncode == 0
    assert "page.rst:5" in targets.stdout
    assert "First" in targets.stdout

    uses = _run_cli(tmp_path, *common, "refs", "--target", "first-label")
    assert uses.returncode == 0
    assert "index" in uses.stdout
    assert "other" not in uses.stdout


@pytest.mark.integration
def test_target_inventory_is_bounded_and_reports_omissions(tmp_path: Path) -> None:
    (tmp_path / "conf.py").write_text("project = 'Labels'\n", encoding="utf-8")
    (tmp_path / "index.rst").write_text(
        "Home\n====\n\n.. _alpha-label:\n\nAlpha\n-----\n\n.. _beta-label:\n\nBeta\n----\n",
        encoding="utf-8",
    )

    result = _run_cli(tmp_path, "--sphinx-src", str(tmp_path), "targets", "label", "--limit", "1")

    assert result.returncode == 0
    assert "alpha-label" in result.stdout
    assert "beta-label" not in result.stdout
    assert "1 suppressed" in result.stdout

    document_target = _run_cli(tmp_path, "--sphinx-src", str(tmp_path), "targets", "--exact", "index")
    assert document_target.returncode == 0
    assert "doc index: index.rst -> index" in document_target.stdout


@pytest.mark.integration
def test_nonsection_label_is_reported_as_location_not_heading(tmp_path: Path) -> None:
    (tmp_path / "conf.py").write_text("project = 'Labels'\n", encoding="utf-8")
    document = tmp_path / "index.rst"
    document.write_text(
        "######\nHome\n######\n\n.. _detail:\n\nA paragraph.\n\n.. code-block:: rst\n\n   .. _not-a-label:\n",
        encoding="utf-8",
    )
    common = ("--sphinx-src", str(tmp_path))

    outline = _run_cli(tmp_path, *common, "outline", "--sections-only", str(document))
    assert "targets: detail@5 -> paragraph@7" in outline.stdout
    assert "not-a-label" not in outline.stdout

    context = _run_cli(tmp_path, *common, "context", "detail", str(document))
    assert context.returncode == 0
    assert "target: paragraph at 7" in context.stdout
    assert 'summary: section "Home"' in context.stdout

    missing = _run_cli(tmp_path, *common, "targets", "--exact", "not-a-label")
    assert missing.returncode == 1
    assert "no Sphinx target" in missing.stdout

    snapshot = _run_cli(tmp_path, "--no-config", "check", "--format=json", str(document))
    assert snapshot.returncode == 0
    root = json.loads(snapshot.stdout)["files"][0]["outline"][0]
    assert root["targets"] == [{"name": "detail", "line": 5, "target_kind": "paragraph", "target_line": 7}]


@pytest.mark.integration
def test_context_does_not_guess_when_label_and_title_name_different_entries(tmp_path: Path) -> None:
    document = tmp_path / "index.rst"
    document.write_text(
        "######\nHome\n######\n\n*******\nfirst\n*******\n\n.. _first:\n\n********\nSecond\n********\n",
        encoding="utf-8",
    )

    result = _run_cli(tmp_path, "--no-config", "context", "first", str(document))

    assert result.returncode == 1
    assert "matches both an entry and a label" in result.stdout
    assert "Second" in result.stdout


@pytest.mark.integration
def test_context_resolves_label_without_enclosing_section(tmp_path: Path) -> None:
    document = tmp_path / "standalone.rst"
    document.write_text(".. _spot:\n\nText.\n", encoding="utf-8")

    result = _run_cli(tmp_path, "--no-config", "context", "spot", str(document))

    assert result.returncode == 0
    assert "defined at: 1" in result.stdout
    assert "target: paragraph at 3" in result.stdout
    assert "path: (no section)" in result.stdout


@pytest.mark.integration
def test_targets_include_extension_generated_section_labels(tmp_path: Path) -> None:
    (tmp_path / "conf.py").write_text(
        "project = 'Labels'\nextensions = ['sphinx.ext.autosectionlabel']\nautosectionlabel_prefix_document = True\n",
        encoding="utf-8",
    )
    (tmp_path / "index.rst").write_text("######\nHome\n######\n", encoding="utf-8")

    result = _run_cli(tmp_path, "--sphinx-src", str(tmp_path), "targets", "--exact", "index:home")

    assert result.returncode == 0
    assert "index.rst:2" in result.stdout


@pytest.mark.integration
def test_black_box_bare_check_staged_file_before_first_commit(tmp_path: Path) -> None:
    """An unborn HEAD has no diff base, so staged files use whole-file scope."""
    subprocess.run(["git", "init", "--quiet"], cwd=tmp_path, check=True, capture_output=True)
    document = tmp_path / "new.rst"
    document.write_text("#######\nTitle\n#######\n", encoding="utf-8")
    subprocess.run(["git", "add", "new.rst"], cwd=tmp_path, check=True, capture_output=True)

    result = _run_cli(tmp_path, "check")

    assert result.returncode == 0
    assert result.stderr == ""
    assert "1 file(s) checked, 0 error(s)" in result.stdout
    assert "Traceback" not in result.stdout


@pytest.fixture
def nested_git_change(tmp_git_repo: Path) -> Path:
    path = tmp_git_repo / "sub/a.rst"
    path.parent.mkdir()
    path.write_bytes(b"#####\nTop\n#####\n\nOriginal.\n")
    _git(tmp_git_repo, "add", "sub/a.rst")
    _git(tmp_git_repo, "commit", "-m", "baseline")
    path.write_bytes(b"#####\nTop\n#####\n\nEdited.  \n")
    return path


@pytest.mark.integration
@pytest.mark.parametrize("nested", [False, True], ids=["root", "nested"])
@pytest.mark.parametrize("command", [("check",), ("fix",), ("fix", "--fast"), ("diff",)])
def test_bare_text_paths_use_worktree_coordinates(
    nested_git_change: Path, nested: bool, command: tuple[str, ...]
) -> None:
    path = nested_git_change
    worktree = path.parent.parent
    result = _run_cli(path.parent if nested else worktree, "--no-config", *command)

    assert result.returncode == (0 if command[0] == "fix" else 1)
    if command[0] == "fix":
        assert path.read_bytes() == b"#####\nTop\n#####\n\nEdited.\n"
    if command == ("fix", "--fast"):
        expected = "sub/a.rst: fixed — 1 trailing whitespace line"
    elif command == ("fix",):
        expected = "✓ sub/a.rst: hygiene fix applied (line endings / BOM / trailing whitespace)"
    else:
        expected = "✓ sub/a.rst: directives OK"
        assert re.search(r"^sub/a\.rst:5: ERROR: trailing whitespace", result.stdout, re.M)
    assert expected in result.stdout.splitlines()
    if command == ("diff",):
        assert f"--- {path}\n+++ {path}\n" in result.stdout


@pytest.mark.integration
def test_bare_nested_write_json_and_patch_keep_physical_path(nested_git_change: Path) -> None:
    path = nested_git_change
    report = _run_cli(path.parent, "--no-config", "check", "--format=json")
    preview = _run_cli(path.parent, "--no-config", "diff", "--fast")
    written = _run_cli(path.parent, "--no-config", "fix", "--fast")

    assert report.returncode == preview.returncode == 1
    assert json.loads(report.stdout)["files"][0]["path"] == str(path)
    assert preview.stdout == (
        f"--- {path}\n+++ {path}\n@@ -2,4 +2,4 @@\n Top\n #####\n \n-Edited.  \n+Edited.\n"
        "check_rst: 1 file(s) checked, 0 error(s), 1 file(s) would change\n"
    )
    assert written.returncode == 0
    assert path.read_bytes() == b"#####\nTop\n#####\n\nEdited.\n"


@pytest.mark.integration
@pytest.mark.parametrize("scope", [(), ("--git-scope",)], ids=["explicit", "git-scope"])
def test_nested_explicit_selection_spells_the_operand(nested_git_change: Path, scope: tuple[str, ...]) -> None:
    result = _run_cli(nested_git_change.parent, "--no-config", "check", *scope, "a.rst")

    assert result.returncode == 1
    assert re.search(r"^a\.rst:5: ERROR: trailing whitespace", result.stdout, re.M)
    assert "✓ a.rst: directives OK" in result.stdout.splitlines()


@pytest.mark.integration
def test_bare_relative_text_preserves_filename_bytes(nested_git_change: Path) -> None:
    path = nested_git_change.with_name(os.fsdecode(b"raw_\xff.rst"))
    nested_git_change.rename(path)
    result = _run_cli(path.parent, "--no-config", "check", env_overrides={"PYTHONIOENCODING": "utf-8:strict"})

    assert result.returncode == 1
    assert re.search(rb"^sub/raw_\xff\.rst:5: ERROR: trailing whitespace", os.fsencode(result.stdout), re.M)


@pytest.mark.integration
def test_bare_sphinx_diagnostic_uses_worktree_path_in_text(nested_git_change: Path) -> None:
    path = nested_git_change
    path.write_text("#####\nTop\n#####\n\nSee :doc:`missing`.\n", encoding="utf-8")
    (path.parent / "conf.py").write_text("project = 'Example'\nroot_doc = 'a'\n", encoding="utf-8")
    options = ("--no-config", "--sphinx-src", ".", "--build-dir", str(path.parent.parent / "_build"), "check")
    text = _run_cli(path.parent, *options)
    report = _run_cli(path.parent, *options, "--format=json")

    assert text.returncode == report.returncode == 0
    record = json.loads(report.stdout)
    assert record["files"][0]["path"] == str(path)
    assert record["sphinx_findings"][0]["text"].startswith("a.rst: unknown document:")
    assert "sphinx:5: WARNING: sub/a.rst: unknown document: 'missing' [ref.doc]" in text.stdout.splitlines()


@pytest.mark.integration
def test_black_box_compare_distinguishes_staged_unstaged_and_patch_context(
    black_box_project: Path,
) -> None:
    document = black_box_project / "guide.rst"
    original = document.read_text(encoding="utf-8")
    staged_text = original.replace("real section.", "proper section.")
    worktree_text = original.replace("real section.", "dedicated section.")
    document.write_text(staged_text, encoding="utf-8")
    subprocess.run(["git", "add", "guide.rst"], cwd=black_box_project, check=True, capture_output=True)
    document.write_text(worktree_text, encoding="utf-8")

    cumulative = _run_cli(black_box_project, "compare", "guide.rst")
    staged = _run_cli(black_box_project, "compare", "--staged", "guide.rst")
    unstaged = _run_cli(black_box_project, "compare", "--unstaged", "guide.rst")
    zero_context = _run_cli(black_box_project, "compare", "-U0", "guide.rst")
    two_lines = _run_cli(black_box_project, "compare", "-U2", "guide.rst")

    for result in (cumulative, staged, unstaged, zero_context, two_lines):
        assert result.returncode == 0
        assert result.stderr == ""
        assert "Traceback" not in result.stdout
    assert "Comparison: HEAD -> worktree (1 staged hunk, 1 unstaged hunk)" in cumulative.stdout
    assert 'section "Nested operations" [owned]' in cumulative.stdout
    assert "staged: guide.rst" in cumulative.stdout
    assert "unstaged: guide.rst" in cumulative.stdout
    assert "Comparison: HEAD -> index" in staged.stdout
    assert "Comparison: index -> worktree" in unstaged.stdout
    assert "\n See " not in zero_context.stdout
    assert "\n See " in two_lines.stdout


@pytest.mark.integration
def test_black_box_compare_reads_two_revisions_without_worktree_inference(
    black_box_project: Path,
) -> None:
    document = black_box_project / "guide.rst"
    document.write_text(
        document.read_text(encoding="utf-8").replace("real section.", "proper section."),
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "guide.rst"], cwd=black_box_project, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "--quiet", "-m", "Revise guide"],
        cwd=black_box_project,
        check=True,
        capture_output=True,
    )

    result = _run_cli(
        black_box_project,
        "compare",
        "--from",
        "HEAD^",
        "--to",
        "HEAD",
        "guide.rst",
    )

    assert result.returncode == 0
    assert result.stderr == ""
    assert "Comparison: HEAD^ -> HEAD" in result.stdout
    assert "guide.rst: modified, 1 hunk (+1 -1)" in result.stdout
    assert 'section "Nested operations" [owned]' in result.stdout
    assert "Change sources:" not in result.stdout
    assert "Traceback" not in result.stdout


@pytest.mark.integration
def test_black_box_compare_snapshots_reuses_the_section_semantics(tmp_path: Path) -> None:
    document = tmp_path / "document.rst"
    document.write_text("#######\nTitle\n#######\n", encoding="utf-8")
    old_report = _run_cli(tmp_path, "--no-config", "check", "--format=json", "--no-adornments", "document.rst")
    assert old_report.returncode == 0
    old_path = tmp_path / "old.json"
    old_path.write_text(old_report.stdout, encoding="utf-8")

    document.write_text("*******\nTitle\n*******\n", encoding="utf-8")
    new_report = _run_cli(tmp_path, "--no-config", "check", "--format=json", "--no-adornments", "document.rst")
    assert new_report.returncode == 0
    new_path = tmp_path / "new.json"
    new_path.write_text(new_report.stdout, encoding="utf-8")

    result = _run_cli(tmp_path, "compare", "--snapshots", "old.json", "new.json")

    assert result.returncode == 0
    assert result.stderr == ""
    assert "outline: topology unchanged" in result.stdout
    assert "adornment changed: document:Title ('#o' -> '*o')" in result.stdout
    assert "Traceback" not in result.stdout


@pytest.mark.integration
def test_black_box_fix_result_is_explained_by_compare_and_reader_queries(
    black_box_project: Path,
) -> None:
    fixed = _run_cli(black_box_project, "fix", "--fast", "draft.rst")
    comparison = _run_cli(black_box_project, "compare", "draft.rst")
    outline = _run_cli(black_box_project, "outline", "--sections-only", "draft.rst")
    context = _run_cli(black_box_project, "context", "draft:Draft", "draft.rst")

    assert fixed.returncode == 0
    assert "1 file(s) fixed" in fixed.stdout
    assert comparison.returncode == 0
    assert comparison.stderr == ""
    assert "draft.rst: modified" in comparison.stdout
    assert 'section "Draft" [owned]' in comparison.stdout
    assert "topology unchanged" in comparison.stdout
    assert "adornment changed: draft:Draft ('=u' -> '#o')" in comparison.stdout
    assert outline.returncode == 0
    assert "#o Draft" in outline.stdout
    assert context.returncode == 0
    assert "selector: draft:Draft" in context.stdout
    assert 'summary: section "Draft"' in context.stdout


@pytest.mark.integration
@pytest.mark.parametrize(
    ("table_source", "expected_tables"),
    [
        pytest.param(
            textwrap.dedent("""\
                #######
                Title
                #######

                =======  =====================
                Key      Details
                =======  =====================
                one      Nested table:

                         =====  =====
                         A      B
                         =====  =====
                         1      2
                         =====  =====
                =======  =====================
                """),
            [
                (5, 15, [2, 2], "Key Details one Nested table:"),
                (10, 14, [2, 2], "A B 1 2"),
            ],
            id="nested-table-rules-have-deeper-indentation",
        ),
        pytest.param(
            textwrap.dedent("""\
                #######
                Title
                #######

                ====\t====
                A       B
                ====    ====
                1       2
                ====    ====
                """),
            [(5, 9, [2, 2], "A B 1 2")],
            id="tab-expanded-rule-widths-match",
        ),
    ],
)
def test_valid_simple_table_rule_shapes_complete_json_and_outline(
    tmp_path: Path,
    table_source: str,
    expected_tables: list[tuple[int, int, list[int], str]],
) -> None:
    """CR-52: accepted nested/tabbed rules never abort table readers.

    These generated tables retain only the two grammar predicates distilled
    from the public Linux corpus; none of that corpus's text is copied.
    """
    document = tmp_path / "tables.rst"
    document.write_text(table_source, encoding="utf-8")

    report = _run_cli(tmp_path, "--no-config", "check", "--format=json", document.name)
    outline = _run_cli(tmp_path, "--no-config", "outline", document.name)

    assert report.returncode == 0, report.stderr
    assert report.stderr == ""
    tables = json.loads(report.stdout)["files"][0]["tables"]
    assert [(table["lineno"], table["end"], table["dims"], table["preview"]) for table in tables] == expected_tables
    assert all(table["kind"] == "simple" for table in tables)
    assert outline.returncode == 0, outline.stderr
    assert outline.stderr == ""
    for _start, _end, (rows, columns), preview in expected_tables:
        assert f"Table (simple, {rows}x{columns})" in outline.stdout
        assert preview in outline.stdout


@pytest.mark.integration
def test_nested_grid_table_owns_its_rows_preview_and_end(tmp_path: Path) -> None:
    """CR-53: an inner grid is content, not rows, of its outer table."""
    document = tmp_path / "tables.rst"
    document.write_text(
        textwrap.dedent("""\
            #######
            Title
            #######

            +-----+--------------+
            | Key | Details      |
            +=====+==============+
            | one | +---+---+    |
            |     | | A | B |    |
            |     | +---+---+    |
            |     | | 1 | 2 |    |
            |     | +---+---+    |
            +-----+--------------+
            """),
        encoding="utf-8",
    )

    report = _run_cli(tmp_path, "--no-config", "check", "--format=json", document.name)
    outline = _run_cli(tmp_path, "--no-config", "outline", document.name)

    assert report.returncode == 0, report.stderr
    assert report.stderr == ""
    tables = json.loads(report.stdout)["files"][0]["tables"]
    assert [(table["lineno"], table["end"], table["dims"], table["preview"]) for table in tables] == [
        (5, 13, [2, 2], "Key Details one"),
        (8, 12, [2, 2], "A B 1 2"),
    ]
    assert outline.returncode == 0, outline.stderr
    assert outline.stderr == ""
    assert "5-13: Table (grid, 2x2): Key Details one" in outline.stdout
    assert "8-12: Table (table, 2x2): A B 1 2" in outline.stdout


@pytest.mark.integration
@pytest.mark.parametrize(
    ("table_source", "expected_ranges"),
    [
        pytest.param(
            textwrap.dedent("""\
                #######
                Title
                #######

                +-----+----------------------+
                | Key | Details              |
                +=====+======================+
                | one | +---+--------------+ |
                |     | | X | +---+---+    | |
                |     | |   | | A | B |    | |
                |     | |   | +---+---+    | |
                |     | +---+--------------+ |
                +-----+----------------------+
                """),
            [(5, 13), (8, 12), (9, 11)],
            id="three-level-grid-end",
        ),
        pytest.param(
            textwrap.dedent("""\
                #######
                Title
                #######

                +---------------+---------------+
                | +---+---+     | +---+         |
                | | A | B |     | | C |         |
                | +---+---+     | +---+         |
                +---------------+---------------+
                | x             | y             |
                +---------------+---------------+
                """),
            [(5, 11), (6, 8), (6, 8)],
            id="two-first-row-grid-starts",
        ),
        pytest.param(
            textwrap.dedent("""\
                #######
                Title
                #######

                +-----+----------------+
                | Key | Details        |
                +=====+================+
                | one | ===  ===       |
                |     | A    B         |
                |     | ===  ===       |
                |     | 1    2         |
                |     | ===  ===       |
                +-----+----------------+
                """),
            [(5, 13), (8, 12)],
            id="simple-in-grid-stays-exact",
        ),
    ],
)
def test_nested_table_ranges_follow_each_parser_proven_cell(
    tmp_path: Path,
    table_source: str,
    expected_ranges: list[tuple[int, int]],
) -> None:
    """CR-53: each nesting level owns its parser-proven physical range."""
    document = tmp_path / "tables.rst"
    document.write_text(table_source, encoding="utf-8")

    report = _run_cli(tmp_path, "--no-config", "check", "--format=json", document.name)
    outline = _run_cli(tmp_path, "--no-config", "outline", document.name)

    assert report.returncode == 0, report.stderr
    assert report.stderr == ""
    tables = json.loads(report.stdout)["files"][0]["tables"]
    assert [(table["lineno"], table["end"]) for table in tables] == expected_ranges
    assert outline.returncode == 0, outline.stderr
    assert outline.stderr == ""
    for start, end in expected_ranges:
        assert f"{start}-{end}: Table" in outline.stdout


@pytest.mark.integration
def test_black_box_list_table_result_survives_compare_outline_and_check(
    black_box_project: Path,
) -> None:
    applied = _run_cli(black_box_project, "list-table", "--apply", "tables.rst")
    comparison = _run_cli(black_box_project, "compare", "--patch", "tables.rst")
    outline = _run_cli(black_box_project, "outline", "tables.rst")
    checked = _run_cli(black_box_project, "--no-config", "check", "tables.rst")

    assert applied.returncode == 0
    assert "2 table(s) converted" in applied.stdout
    assert comparison.returncode == 0
    assert comparison.stderr == ""
    assert "tables.rst: modified" in comparison.stdout
    assert 'section "Nested tables" [owned]' in comparison.stdout
    assert "topology/adornments unchanged" in comparison.stdout
    assert comparison.stdout.count(".. list-table::") == 2
    assert outline.returncode == 0
    assert outline.stdout.count("Table (list,") == 2
    assert checked.returncode == 0
    assert "1 file(s) checked, 0 error(s)" in checked.stdout


@pytest.mark.integration
def test_black_box_entitle_result_survives_outline_and_check(
    black_box_project: Path,
) -> None:
    """entitle a real fixture document, then prove the result is
    self-consistent end to end: the new title is depth 1, the document's
    former title is now its sole depth-2 child, front matter (this
    project's own copyright-header convention) stays above both, and a
    real check reports zero errors."""
    document = black_box_project / "tables.rst"
    original = document.read_text(encoding="utf-8")

    preview = _run_cli(black_box_project, "entitle", "Reference Guide", "tables.rst")
    assert preview.returncode == 0
    assert "Reference Guide" in preview.stdout
    assert document.read_text(encoding="utf-8") == original  # preview never writes

    applied = _run_cli(black_box_project, "entitle", "Reference Guide", "tables.rst", "--apply")
    outline = _run_cli(black_box_project, "outline", "tables.rst")
    checked = _run_cli(black_box_project, "--no-config", "check", "tables.rst")

    assert applied.returncode == 0
    assert "entitled 'Reference Guide'" in applied.stdout
    written = document.read_text(encoding="utf-8")
    assert written.startswith(
        ".. Copyright (C) 2026 Maxime P. DEMENTYEV\n"
        ".. SPDX-License-Identifier: GPL-3.0-only\n"
        ".. Nested aligned-table conversion fixture — check_rst project\n"
    )

    assert outline.returncode == 0
    assert "levels: 1 " in outline.stdout
    assert "2 sections total" in outline.stdout
    assert "Reference Guide [1 subsection" in outline.stdout
    assert "Nested tables" in outline.stdout

    assert checked.returncode == 0
    assert "1 file(s) checked, 0 error(s)" in checked.stdout
    assert "Traceback" not in checked.stdout


@pytest.mark.integration
def test_black_box_entitle_refuses_top_level_include_composition(tmp_path: Path) -> None:
    """A one-file wrapper must not guess across a composed hierarchy."""
    first = tmp_path / "first.rst"
    second = tmp_path / "second.rst"
    document = tmp_path / "index.rst"
    first.write_text("First\n#####\n", encoding="utf-8")
    second.write_text("Second\n######\n", encoding="utf-8")
    document.write_text(
        ".. include:: first.rst\n\n.. include:: second.rst\n",
        encoding="utf-8",
    )
    originals = {path: path.read_bytes() for path in (document, first, second)}

    outline = _run_cli(tmp_path, "--no-config", "outline", "index.rst")
    preview = _run_cli(tmp_path, "--no-config", "entitle", "Wrapper", "index.rst")
    applied = _run_cli(
        tmp_path,
        "--no-config",
        "entitle",
        "Wrapper",
        "index.rst",
        "--apply",
    )

    assert outline.returncode == 1
    assert "2 sections total" in outline.stdout
    assert preview.returncode == 1
    assert applied.returncode == 1
    for result in (preview, applied):
        assert result.stderr == ""
        assert (
            "this file includes first.rst at line 1, so its hierarchy depends on what that file adds, "
            "and entitle judges one file alone"
        ) in result.stdout
        assert "--- index.rst" not in result.stdout
    assert {path: path.read_bytes() for path in originals} == originals


@pytest.mark.integration
def test_black_box_concurrent_verified_queries_serialize_shared_sphinx_cache(
    tmp_path: Path,
) -> None:
    """Concurrent readers must not race Sphinx's environment/doctree writes.

    The live defect surfaced nondeterministically as ``EOFError`` while one
    process unpickled a doctree another process was writing.  This fixture
    converts the same overlap into a deterministic extension error before
    either build can corrupt the shared cache.
    """
    markers = tmp_path / "markers"
    project = tmp_path / "docs"
    project.mkdir()
    (project / "conf.py").write_text(
        textwrap.dedent(
            f"""\
            import os
            import time
            from pathlib import Path

            project = "concurrent-query-regression"
            extensions = []
            marker_dir = Path({str(markers)!r})

            def reject_concurrent_source_reads(app, docname, source):
                marker_dir.mkdir(parents=True, exist_ok=True)
                ready = marker_dir / f"{{os.getpid()}}.ready"
                ready.touch()
                deadline = time.monotonic() + 1.0
                while time.monotonic() < deadline:
                    if len(list(marker_dir.glob("*.ready"))) >= 2:
                        break
                    time.sleep(0.01)
                active = marker_dir / "active"
                try:
                    descriptor = os.open(active, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                except FileExistsError as exc:
                    raise RuntimeError("concurrent Sphinx cache access") from exc
                os.close(descriptor)
                try:
                    time.sleep(0.2)
                finally:
                    active.unlink(missing_ok=True)
                    ready.unlink(missing_ok=True)

            def setup(app):
                app.connect("source-read", reject_concurrent_source_reads)
            """
        ),
        encoding="utf-8",
    )
    (project / "index.rst").write_text("#######\nTitle\n#######\n\nBody.\n", encoding="utf-8")
    build_dir = tmp_path / "shared-build"
    common = (
        "--no-config",
        "--sphinx-src",
        str(project),
        "--build-dir",
        str(build_dir),
    )

    processes = [
        _start_cli(project, *common, "context", "Title", "index.rst"),
        _start_cli(project, *common, "outline", "--sections-only", "index.rst"),
    ]
    results = [process.communicate(timeout=20) for process in processes]

    for process, (stdout, stderr) in zip(processes, results, strict=True):
        assert process.returncode == 0, stdout + stderr
        assert "concurrent Sphinx cache access" not in stdout + stderr
        assert "EOFError" not in stdout + stderr
    assert "entry:" in results[0][0]
    assert "Outline:" in results[1][0]


@pytest.mark.integration
def test_black_box_new_finding_agrees_across_snapshots_live_git_and_context(
    black_box_project: Path,
) -> None:
    document = black_box_project / "guide.rst"
    old_report = _run_cli(
        black_box_project,
        "--no-config",
        "check",
        "--format=json",
        "--no-adornments",
        "guide.rst",
    )
    assert old_report.returncode == 0
    (black_box_project / "old.json").write_text(old_report.stdout, encoding="utf-8")

    with document.open("a", encoding="utf-8") as stream:
        stream.write("\n**Emergency stop.** Review the change.\n")
    new_report = _run_cli(
        black_box_project,
        "--no-config",
        "check",
        "--format=json",
        "--no-adornments",
        "guide.rst",
    )
    assert new_report.returncode == 0
    (black_box_project / "new.json").write_text(new_report.stdout, encoding="utf-8")

    snapshots = _run_cli(black_box_project, "compare", "--snapshots", "old.json", "new.json")
    live = _run_cli(black_box_project, "compare", "guide.rst")
    context = _run_cli(black_box_project, "context", "guide:Nested operations", "guide.rst")

    assert snapshots.returncode == 0
    assert "findings: +1 added, -0 resolved" in snapshots.stdout
    assert "bold paragraph opener 'Emergency stop.'" in snapshots.stdout
    assert live.returncode == 0
    assert 'section "Nested operations" [owned]' in live.stdout
    assert "topology/adornments unchanged" in live.stdout
    assert context.returncode == 0
    assert "bold paragraph opener 'Emergency stop.'" in context.stdout
    assert "Traceback" not in snapshots.stdout + live.stdout + context.stdout


@pytest.mark.integration
def test_black_box_reviewer_combines_verified_json_git_scope_and_sphinx_failure(
    black_box_project: Path,
) -> None:
    full = _run_cli(black_box_project, "check", "--format", "json", "guide.rst")

    assert full.returncode == 0
    assert full.stderr == ""
    report = json.loads(full.stdout)
    assert report["mode"] == "verified"
    assert report["config"]["applied"] == ["sphinx-src=.", "build-dir=_build"]
    assert report["summary"]["files_checked"] == 1
    assert report["summary"]["errors"] == 0
    assert report["summary"]["warnings"] == 4

    document = report["files"][0]
    assert {(entry["kind"], entry["depth"]) for entry in document["tables"]} == {("list", 5)}
    assert {(entry["kind"], entry["depth"]) for entry in document["admonitions"]} == {("note", 5)}
    assert any(entry["kind"] == "bullet" and entry["depth"] == 4 for entry in document["lists"])
    finding_text = "\n".join(finding["text"] for finding in document["findings"])
    assert "bold paragraph opener" in finding_text
    assert "mistyped directive" in finding_text
    assert "Аuthor" in finding_text  # noqa: RUF001
    assert "reference.rst mentioned as plain text" in finding_text

    with (black_box_project / "guide.rst").open("a", encoding="utf-8") as stream:
        stream.write("\nA changed line contains a broken :ref:`missing-target`.\n")
    changed = _run_cli(black_box_project, "check")

    assert changed.returncode == 0
    assert changed.stderr == ""
    assert "guide.rst" in changed.stdout
    assert "undefined label: 'missing-target'" in changed.stdout
    assert "1 file(s) checked" in changed.stdout
    assert "0 error(s)" in changed.stdout
    assert "Traceback" not in changed.stdout

    with (black_box_project / "conf.py").open("a", encoding="utf-8") as stream:
        stream.write('\nraise RuntimeError("black-box configuration failure")\n')
    failed_build = _run_cli(black_box_project, "check")
    assert failed_build.returncode == 1
    assert failed_build.stderr == ""
    assert "Sphinx environment build failed" in failed_build.stdout
    assert "black-box configuration failure" in failed_build.stdout


@pytest.mark.integration
def test_black_box_modifier_previews_then_applies_two_proven_transformations(
    black_box_project: Path,
) -> None:
    draft = black_box_project / "draft.rst"
    original_draft = draft.read_text(encoding="utf-8")
    preview = _run_cli(black_box_project, "diff", "--fast", "draft.rst")

    assert preview.returncode == 1
    assert preview.stderr == ""
    assert "+#######" in preview.stdout
    assert draft.read_text(encoding="utf-8") == original_draft

    fixed = _run_cli(black_box_project, "fix", "--fast", "draft.rst")
    assert fixed.returncode == 0
    assert "1 file(s) fixed" in fixed.stdout
    assert "#######\nDraft\n#######" in draft.read_text(encoding="utf-8")
    assert _run_cli(black_box_project, "diff", "--fast", "draft.rst").returncode == 0

    tables = black_box_project / "tables.rst"
    original_tables = tables.read_text(encoding="utf-8")
    table_preview = _run_cli(black_box_project, "list-table", "tables.rst")
    assert table_preview.returncode == 1
    assert "2 table(s) converted" in table_preview.stdout
    assert table_preview.stdout.count(".. list-table::") == 2
    assert tables.read_text(encoding="utf-8") == original_tables

    applied = _run_cli(black_box_project, "list-table", "--apply", "tables.rst")
    assert applied.returncode == 0
    assert "2 table(s) converted" in applied.stdout
    converted_tables = tables.read_text(encoding="utf-8")
    assert converted_tables.count(".. list-table::") == 2

    stable = _run_cli(black_box_project, "list-table", "tables.rst")
    assert stable.returncode == 0
    assert stable.stdout.count("UNCHANGED [list-table.already-list-table]") == 2
    assert "0 file(s) would change" in stable.stdout
    assert tables.read_text(encoding="utf-8") == converted_tables

    checked = _run_cli(black_box_project, "--no-config", "check", "draft.rst", "tables.rst")
    assert checked.returncode == 0
    assert "2 file(s) checked, 0 error(s)" in checked.stdout


@pytest.mark.integration
def test_black_box_reader_navigates_toctree_context_and_live_references(
    black_box_project: Path,
) -> None:
    tree = _run_cli(black_box_project, "outline", "index.rst")
    assert tree.returncode == 0
    assert tree.stderr == ""
    assert "toctree (4 entries, maxdepth=2)" in tree.stdout
    assert "guide:" in tree.stdout
    assert "#o Complex guide" in tree.stdout
    assert "reference:" in tree.stdout
    assert "#o Shared reference" in tree.stdout
    assert "tables:" in tree.stdout
    assert "#o Nested tables" in tree.stdout

    nested = _run_cli(black_box_project, "outline", "guide.rst")
    assert nested.returncode == 0
    assert "bullet list ('*', 2 items)" in nested.stdout
    assert "admonition (note): The admonition is inside a list item." in nested.stdout
    assert 'Table (list, 2x2), "Nested status"' in nested.stdout

    context = _run_cli(black_box_project, "context", "guide:Nested operations", "guide.rst")
    assert context.returncode == 0
    assert "selector: guide:Nested operations" in context.stdout
    assert "guide:bullet-list@" in context.stdout
    assert "mistyped directive" in context.stdout
    assert "ref -> shared-target (reference)" in context.stdout
    assert "reference:" in context.stdout
    assert "doc -> guide" in context.stdout

    references = _run_cli(black_box_project, "refs", "reference.rst")
    assert references.returncode == 0
    assert "outgoing:" in references.stdout
    assert "doc -> guide (guide)" in references.stdout
    assert "incoming:" in references.stdout
    assert "guide:" in references.stdout
    assert "ref -> shared-target" in references.stdout
    assert "index:" in references.stdout
