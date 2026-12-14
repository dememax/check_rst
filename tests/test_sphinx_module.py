# Copyright (C) 2026 Maxime P. DEMENTYEV
# SPDX-License-Identifier: GPL-3.0-only
# Tests for check_rst.cli's _sphinx domain (Phase 2/3 Sphinx integration) — check_rst project

from __future__ import annotations

import collections
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import textwrap
import types
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest
from _support import _GOOD_BLOCK, BuildSphinxEnv, _build_multi_file_env, _git
from docutils.parsers.rst.directives.misc import Include as DocutilsInclude

from check_rst import cli
from check_rst.cli import _composition, _document, _formatting, _helpers, _lint, _pipeline, _reports, _sphinx, _types

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

    import docutils.nodes
    import sphinx.environment


@pytest.mark.unit
def test_normalise_source_outside_source_root_falls_back_to_absolute_path(tmp_path: Path) -> None:
    """A node's own recorded source can legitimately sit outside the
    configured source_root (e.g. an include pulling from outside the
    project tree) — must report the resolved absolute path, not raise."""
    outside = tmp_path / "outside" / "file.rst"
    source_root = tmp_path / "docs"

    result = _composition._normalise_source(str(outside), source_root)

    assert result == str(outside.resolve())


@pytest.mark.integration
def test_clip_span_unknown_encoding_hits_unparenthesized_except(tmp_path: Path) -> None:
    """Regression coverage for _clip_span's PEP 758 unparenthesized
    multi-except (Python 3.14 syntax, not a Python-2 typo — see the
    comment at its definition): an unknown codec name must raise
    LookupError from path.read_text, land in that except clause, and
    fall back to the inexact/no-span result rather than propagating."""
    target = tmp_path / "fragment.rst"
    target.write_text("Body.\n", encoding="utf-8")

    result = _composition._clip_span(target, {"encoding": "totally-bogus-codec-xyz"})

    assert result == (0, None, False)


@pytest.mark.integration
def test_composition_source_lines_unknown_encoding_hits_unparenthesized_except(tmp_path: Path) -> None:
    """Same PEP 758 except clause, the second of this module's two sites
    (CompositionIndex.source_lines) — an include whose declared encoding
    doesn't exist must fall back to an empty line list, not crash or
    silently propagate LookupError."""
    root = tmp_path / "index.rst"
    (tmp_path / "fragment.rst").write_text("Body.\n", encoding="utf-8")
    doctree = _helpers._parse_rst(root, "Index\n=====\n")
    composition = _composition.CompositionIndex(doctree, root, tmp_path)
    provenance = _types.SourceProvenance(
        source="fragment.rst",
        origin=_types.SourceOrigin.INCLUDE,
        include_chain=(
            _types.IncludeSite(
                source="index.rst",
                lineno=1,
                target="fragment.rst",
                mode="parsed",
                options=(("encoding", "totally-bogus-codec-xyz"),),
            ),
        ),
        exact=True,
    )

    lines = composition.source_lines(provenance, root, ["Index", "====="])

    assert lines == []


@pytest.mark.integration
def test_docname_for_unreachable_file_returns_none(tmp_path: Path) -> None:
    """A file outside the Sphinx project's source tree resolves to None,
    not a crash — Phase 2 must be able to skip it gracefully."""
    (tmp_path / "conf.py").write_text('project = "test"\nextensions = []\n', encoding="utf-8")
    (tmp_path / "index.rst").write_text("Title\n=====\n", encoding="utf-8")
    env, _ = _sphinx._build_sphinx_env(tmp_path, tmp_path / "_build")
    outside = tmp_path.parent / "not_in_this_project.rst"
    assert _sphinx._docname_for(env, outside) is None


@pytest.mark.integration
def test_verified_structure_finders_share_prefetched_doctree_and_composition(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "conf.py").write_text('project = "test"\nextensions = []\n', encoding="utf-8")
    root = tmp_path / "index.rst"
    root.write_text(
        "Index\n=====\n\n.. include:: fragment.rst\n\n.. code-block:: python\n\n   pass\n",
        encoding="utf-8",
    )
    (tmp_path / "fragment.rst").write_text("Included\n--------\n", encoding="utf-8")
    env, _warnings = _sphinx._build_sphinx_env(tmp_path, tmp_path / "_build")
    document = _document.Document(root, tmp_path)
    tree = env.get_doctree("index")
    composition = _composition.CompositionIndex(tree, root, tmp_path)

    def reject_refetch(_docname: str) -> None:
        raise AssertionError("duplicate env.get_doctree call")

    monkeypatch.setattr(env, "get_doctree", reject_refetch)

    assert _sphinx.find_code_blocks(
        env,
        "index",
        document.lines,
        document,
        doctree=tree,
        composition=composition,
    )
    assert _document.build_outline(
        root,
        doc=document,
        doctree=tree,
        source_root=tmp_path,
        composition=composition,
    )
    assert (
        _sphinx.find_toctrees(
            env,
            "index",
            document,
            doctree=tree,
            composition=composition,
        )
        == []
    )
    assert _sphinx.find_includes(
        env,
        "index",
        document,
        doctree=tree,
        composition=composition,
    )
    assert (
        _sphinx.find_conditionals(
            env,
            "index",
            document,
            doctree=tree,
            composition=composition,
        )
        == []
    )


@pytest.mark.integration
def test_cli_verified_mode_accepts_orphan_inside_sphinx_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Toctree reachability is not Sphinx membership: orphans are still parsed."""
    (tmp_path / "conf.py").write_text('project = "test"\n', encoding="utf-8")
    (tmp_path / "index.rst").write_text("Index\n=====\n", encoding="utf-8")
    orphan = tmp_path / "orphan.rst"
    orphan.write_text(_GOOD_BLOCK, encoding="utf-8")
    monkeypatch.setattr(
        "sys.argv",
        [
            "check_rst.py",
            "--sphinx-src",
            str(tmp_path),
            "check",
            "--quiet",
            str(orphan),
        ],
    )

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 0
    assert "not part of" not in capsys.readouterr().out


@pytest.mark.integration
def test_html_title_enforcement_resolves_standard_conditionals(tmp_path: Path) -> None:
    """Only the branch active for check_rst's HTML integrity build is structural."""
    (tmp_path / "conf.py").write_text(
        'project = "test"\nextensions = ["sphinx.ext.ifconfig"]\nshow_extra = False\n',
        encoding="utf-8",
    )
    document_path = tmp_path / "index.rst"
    document_path.write_text(
        textwrap.dedent("""\
            #####
            Index
            #####

            .. only:: html

               ##########
               HTML title
               ##########

            .. only:: latex

               ###########
               LaTeX title
               ###########

            .. ifconfig:: show_extra

               ############
               Hidden title
               ############
            """),
        encoding="utf-8",
    )
    env, _warnings = _sphinx._build_sphinx_env(tmp_path, tmp_path / "_build")
    doctree = _sphinx.resolve_html_structure(env, "index")

    findings = _formatting.check_single_top_level(
        document_path,
        doc=_document.Document(document_path, tmp_path),
        doctree=doctree,
        source_root=tmp_path,
    )

    assert len(findings) == 1
    assert findings[0].severity == "ERROR"
    assert "HTML title" in findings[0].text
    assert "LaTeX title" not in findings[0].text
    assert "Hidden title" not in findings[0].text


@pytest.mark.integration
def test_html_title_enforcement_preserves_conf_py_custom_tags(tmp_path: Path) -> None:
    (tmp_path / "conf.py").write_text(
        'project = "test"\ntags.add("edition")\n',
        encoding="utf-8",
    )
    document_path = tmp_path / "index.rst"
    document_path.write_text(
        textwrap.dedent("""\
            #######
            Index
            #######

            .. only:: edition

               ##########
               Tagged title
               ##########
            """),
        encoding="utf-8",
    )
    env, _warnings = _sphinx._build_sphinx_env(tmp_path, tmp_path / "_build")

    findings = _formatting.check_single_top_level(
        document_path,
        doc=_document.Document(document_path, tmp_path),
        doctree=_sphinx.resolve_html_structure(env, "index"),
        source_root=tmp_path,
    )

    assert len(findings) == 1
    assert "Tagged title" in findings[0].text


@pytest.fixture
def html_conditional_env(tmp_path: Path) -> sphinx.environment.BuildEnvironment:
    (tmp_path / "conf.py").write_text(
        'project = "test"\nextensions = ["sphinx.ext.ifconfig"]\nrelease = "testing"\ntags.add("edition")\n',
        encoding="utf-8",
    )
    (tmp_path / "fragment.inc").write_text("Included paragraph.\n", encoding="utf-8")
    (tmp_path / "index.rst").write_text(
        textwrap.dedent("""\
            #######
            Index
            #######

            .. include:: fragment.inc

            .. only:: html

               ############
               HTML title
               ############

            .. only:: latex

               #############
               LaTeX title
               #############

            .. only:: edition

               ##############
               Edition title
               ##############

            .. ifconfig:: builder == 'html' and release == 'testing'

               ############
               Testing title
               ############

            .. ifconfig:: release == 'stable'

               ############
               Stable title
               ############

            .. ifconfig:: missing_option

               ############
               Invalid title
               ############
            """),
        encoding="utf-8",
    )
    env, _warnings = _sphinx._build_sphinx_env(tmp_path, tmp_path / "_build")
    return env


@pytest.mark.integration
def test_html_title_proof_loads_once_without_copying_environment(
    html_conditional_env: sphinx.environment.BuildEnvironment, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = html_conditional_env
    get_doctree = env.get_doctree
    getstate = type(env).__getstate__
    loaded: list[str] = []
    environment_copies = 0

    def counted_load(docname: str) -> docutils.nodes.document:
        loaded.append(docname)
        return get_doctree(docname)

    def counted_getstate(instance: sphinx.environment.BuildEnvironment) -> dict[str, object]:
        nonlocal environment_copies
        if instance is env:
            environment_copies += 1
        return getstate(instance)

    monkeypatch.setattr(env, "get_doctree", counted_load)
    monkeypatch.setattr(type(env), "__getstate__", counted_getstate)

    _sphinx.resolve_html_structure(env, "index")

    assert loaded == ["index"]
    assert environment_copies == 0


@pytest.mark.integration
def test_html_title_proof_resolves_conditions_on_an_isolated_tree(
    html_conditional_env: sphinx.environment.BuildEnvironment,
) -> None:
    from docutils import nodes
    from sphinx.addnodes import only
    from sphinx.ext.ifconfig import ifconfig

    env = html_conditional_env
    stored = env.get_doctree("index").pformat()
    proof = _sphinx.resolve_html_structure(env, "index")
    raw = env.get_doctree("index")

    assert len(list(raw.findall(only))) == 3
    assert len(list(raw.findall(ifconfig))) == 3
    assert raw.pformat() == stored
    assert list(proof.findall(only)) == []
    assert list(proof.findall(ifconfig)) == []
    assert [title.astext() for title in proof.findall(nodes.title)] == [
        "Index",
        "Testing title",
        "HTML title",
        "Edition title",
    ]
    assert len(list(proof.findall(_composition.is_include_marker))) == 1

    next(proof.findall(nodes.title))[0] = nodes.Text("Mutated title")
    assert raw.pformat() == stored
    assert env.get_doctree("index").pformat() == stored


@pytest.mark.integration
def test_verified_cli_checks_source_read_effective_titles(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verified mode must not reuse Phase 1's pre-extension title answer."""
    (tmp_path / "conf.py").write_text(
        textwrap.dedent("""\
            project = "test"

            def add_title(app, docname, source):
                if docname == "index":
                    source[0] += "\\n##########\\nInjected\\n##########\\n"

            def setup(app):
                app.connect("source-read", add_title)
            """),
        encoding="utf-8",
    )
    document = tmp_path / "index.rst"
    document.write_text("#######\nIndex\n#######\n", encoding="utf-8")
    monkeypatch.setattr(
        "sys.argv",
        [
            "check_rst",
            "--sphinx-src",
            str(tmp_path),
            "check",
            "--skip-fixable",
            str(document),
        ],
    )

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 1
    output = capsys.readouterr().out
    assert "index.rst:0: ERROR: second effective top-level title 'Injected'" in output


@pytest.mark.integration
def test_skip_fixable_does_not_hide_a_non_fixable_title_level_skip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A genuinely non-fixable Sphinx-phase "Inconsistent title style"
    ERROR must survive --skip-fixable, even though this file's own
    adornment check ran the --skip-fixable code path with nothing
    actually fixable to suppress (fixable_v == [], since the adornments
    here are already syntactically valid).  ``Counter[path] += 0`` still
    inserts a zero-valued key (dogfooding report, 2026-09-18); a stale
    reading of that key's mere presence — rather than its value — once
    made the former path-plus-message duplicate filter treat this ERROR
    as an already-reported-and-fixed duplicate.  Restatements now need
    a fix-simulation proof, which a file with nothing to fix never has."""
    (tmp_path / "conf.py").write_text('project = "t"\nextensions = []\n', encoding="utf-8")
    doc = tmp_path / "doc.rst"
    doc.write_text(
        "###########\n"
        "Doc Title\n"
        "###########\n"
        "\n"
        "*********\n"
        "Section\n"
        "*********\n"
        "\n"
        "========\n"
        "Subsec\n"
        "========\n"
        "\n"
        "---------\n"
        "Deepest\n"
        "---------\n"
        "\n"
        "Body text under the deepest section.\n"
        "\n"
        "*************\n"
        "Section Two\n"
        "*************\n"
        "\n"
        "---------\n"
        "Skipped\n"
        "---------\n"
        "\n"
        "A level 3 title never appears between depth-2 'Section Two' and\n"
        "this depth-4 title -- a genuine, non-fixable level skip.\n",
        encoding="utf-8",
    )
    (tmp_path / "index.rst").write_text("Index\n=====\n\n.. toctree::\n\n   doc\n", encoding="utf-8")
    monkeypatch.setattr(
        "sys.argv",
        ["check_rst", "--sphinx-src", str(tmp_path), "check", "--skip-fixable", str(doc)],
    )

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert "Inconsistent title style: skip from level 2 to 4" in out
    assert "1 error(s)" in out


# Valid geometry and hierarchy for check_rst, but "Skipped" reuses the
# already-established depth-4 character directly under a depth-2 section:
# docutils reports a genuine level skip at line 24 that fix cannot resolve.
_LEVEL_SKIP_DOC = textwrap.dedent("""\
    #######
    Title
    #######

    *********
    Section
    *********

    ========
    Subsec
    ========

    ---------
    Deepest
    ---------

    Text.

    *****
    Two
    *****

    ---------
    Skipped
    ---------

    Text.
    """)


# _LEVEL_SKIP_DOC with one unrelated fixable defect: "Deepest" has a
# 7-character overline and underline, which fix widens to 9.  Docutils
# accepts that geometry, so Sphinx reports only the surviving level skip.
_LEVEL_SKIP_BESIDE_FIXABLE_DOC = _LEVEL_SKIP_DOC.replace("---------\nDeepest\n---------", "-------\nDeepest\n-------")

# The fixable defect and the Sphinx ERROR sit on the SAME title: "Padded"
# is underline-only (fix adds its overline), and docutils treats that
# underline-only style as new, reporting a skip from level 2 to 5.  After
# fix, "Padded" reuses the depth-4 over/underline style directly under a
# depth-2 section: the skip survives as 2 to 4.  A same-title link would
# wrongly call the pre-fix ERROR a restatement.
# The skipped title reuses the overlined "-" style of "Deepest" (level 4)
# directly under level 2, with a too-short adornment as its fixable defect:
# fix repairs the geometry, and the level skip survives.  An underline-only
# "-" here would instead be a refused mixed style beside that overlined "-".
_LEVEL_SKIP_ON_FIXABLE_TITLE_DOC = _LEVEL_SKIP_DOC.replace("---------\nSkipped\n---------", "----\nPadded\n----")

# A genuine restatement: the over/underline characters differ (fixable in
# Phase 1) and docutils reports the same mismatch as an ERROR.  After fix
# the title is canonical and Sphinx is silent.
_MISMATCH_RESTATEMENT_DOC = "=======\nTitle\n-------\n\nText.\n"


def _write_verified_doc(tmp_path: Path, text: str) -> Path:
    (tmp_path / "conf.py").write_text('project = "t"\nextensions = []\nroot_doc = "doc"\n', encoding="utf-8")
    doc = tmp_path / "doc.rst"
    doc.write_text(text, encoding="utf-8")
    return doc


def _verified_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *command: str,
) -> tuple[int, str]:
    argv = ["check_rst", "--sphinx-src", str(tmp_path), "--build-dir", str(tmp_path / "_build"), *command]
    monkeypatch.setattr("sys.argv", argv)
    with pytest.raises(SystemExit) as exc:
        cli.main()
    return int(exc.value.code or 0), capsys.readouterr().out


@pytest.mark.integration
def test_verified_outline_and_context_use_source_title_spelling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Sphinx SmartQuotes must not alter the navigation key readers copy."""
    source_title = '*Vue* d\'ensemble -- "test"'
    display_title = 'Vue d\'ensemble -- "test"'
    adornment = "#" * (len(source_title) + 2)
    doc = _write_verified_doc(
        tmp_path,
        f".. _vue-label:\n\n{adornment}\n{source_title}\n{adornment}\n\nBody.\n",
    )

    outline_code, outline = _verified_run(tmp_path, monkeypatch, capsys, "outline", str(doc))
    context_code, context = _verified_run(tmp_path, monkeypatch, capsys, "context", display_title, str(doc))

    assert outline_code == 0
    assert display_title in outline
    assert source_title not in outline
    assert "Vue d\u2019ensemble" not in outline
    assert "labels: vue-label@1" in outline
    assert context_code == 0
    assert display_title in context
    assert "labels: vue-label@1" in context


@pytest.mark.integration
def test_skip_fixable_keeps_surviving_level_skip_beside_a_fixable_defect(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """One real fixable defect must not license hiding every title ERROR.

    The 2026-09-18 report's remaining case: a file-wide path-plus-message
    match treated the surviving level skip as a restatement merely because
    an unrelated title in the same file had a fixable width.
    """
    doc = _write_verified_doc(tmp_path, _LEVEL_SKIP_BESIDE_FIXABLE_DOC)

    code, out = _verified_run(tmp_path, monkeypatch, capsys, "check", "--skip-fixable", str(doc))

    assert code == 1
    assert "sphinx:24: ERROR: doc.rst: Inconsistent title style: skip from level 2 to 4." in out
    assert "doc.rst: 1 auto-fixable finding(s) suppressed" in out
    assert "1 error(s)" in out


@pytest.mark.integration
def test_skip_fixable_keeps_level_skip_on_the_fixable_title_itself(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    doc = _write_verified_doc(tmp_path, _LEVEL_SKIP_ON_FIXABLE_TITLE_DOC)

    code, out = _verified_run(tmp_path, monkeypatch, capsys, "check", "--skip-fixable", str(doc))

    assert code == 1
    assert "sphinx:24: ERROR: doc.rst: Inconsistent title style: skip from level 2 to 4." in out
    assert "1 error(s)" in out


@pytest.mark.integration
@pytest.mark.parametrize(
    "text",
    [_LEVEL_SKIP_BESIDE_FIXABLE_DOC, _LEVEL_SKIP_ON_FIXABLE_TITLE_DOC, _MISMATCH_RESTATEMENT_DOC],
    ids=["beside-fixable", "on-fixable-title", "mismatch-restatement"],
)
def test_skip_fixable_exit_status_matches_check_after_fix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    text: str,
) -> None:
    """Invariant: --skip-fixable cannot change exit status because of a
    finding that survives fix.  Every Phase 1 defect in these fixtures is
    fixable, so the pre-fix skip-fixable status must equal the post-fix
    check status exactly."""
    # Run from the project, so a discovery root covers the file (D9d).
    monkeypatch.chdir(tmp_path)
    doc = _write_verified_doc(tmp_path, text)

    skip_fixable_code, _ = _verified_run(tmp_path, monkeypatch, capsys, "check", "--skip-fixable", str(doc))
    monkeypatch.setattr("sys.argv", ["check_rst", "fix", "--fast", str(doc)])
    with pytest.raises(SystemExit) as fix_exit:
        cli.main()
    capsys.readouterr()
    fix_code = fix_exit.value.code
    after_fix_code, after_fix_out = _verified_run(tmp_path, monkeypatch, capsys, "check", str(doc))

    assert fix_code == 0
    assert skip_fixable_code == after_fix_code, after_fix_out


@pytest.mark.unit
def test_proven_title_restatement_requires_matching_file_code_and_span(tmp_path: Path) -> None:
    """Fail-closed: a Sphinx title diagnostic is hidden only when its file,
    code, and line match a proven fix-resolved diagnostic.  Anything else —
    including one bare docutils never reproduced, which therefore has no
    proof — stays visible: that conservative over-report is accepted."""
    doc = (tmp_path / "doc.rst").resolve()
    code = _types.FindingCode.SPHINX_TITLE_UNDERLINE_TOO_SHORT
    resolved = {doc: frozenset({((9, 10), code)})}

    def sphinx_finding(
        lineno: int,
        finding_code: _types.FindingCode = code,
        path: Path | None = doc,
    ) -> _types.Finding:
        return _types.Finding(
            lineno,
            _types.Severity.WARNING,
            "doc.rst: Title underline too short.",
            code=finding_code,
            sphinx=_types.SphinxSource(path, "Title underline too short."),
        )

    assert _sphinx._is_proven_title_restatement(sphinx_finding(10), resolved)
    assert not _sphinx._is_proven_title_restatement(sphinx_finding(12), resolved)
    assert not _sphinx._is_proven_title_restatement(
        sphinx_finding(10, _types.FindingCode.SPHINX_INCONSISTENT_TITLE_STYLE), resolved
    )
    assert not _sphinx._is_proven_title_restatement(sphinx_finding(10, path=tmp_path / "other.rst"), resolved)
    assert not _sphinx._is_proven_title_restatement(sphinx_finding(10, path=None), resolved)
    unowned = _types.Finding(10, _types.Severity.WARNING, "doc.rst: Title underline too short.", code=code)
    assert not _sphinx._is_proven_title_restatement(unowned, resolved)


@pytest.mark.integration
def test_title_enforcement_keeps_rst_epilogue_provenance(tmp_path: Path) -> None:
    """Synthetic Sphinx content remains visible without a fake physical line."""
    (tmp_path / "conf.py").write_text(
        'project = "test"\nrst_epilog = "\\n########\\nEpilogue\\n########\\n"\n',
        encoding="utf-8",
    )
    document_path = tmp_path / "index.rst"
    document_path.write_text("#######\nIndex\n#######\n", encoding="utf-8")
    env, _warnings = _sphinx._build_sphinx_env(tmp_path, tmp_path / "_build")

    findings = _formatting.check_single_top_level(
        document_path,
        doc=_document.Document(document_path, tmp_path),
        doctree=_sphinx.resolve_html_structure(env, "index"),
        source_root=tmp_path,
    )

    assert len(findings) == 1
    assert findings[0].source == "<rst_epilogue>"
    assert findings[0].lineno == 0
    assert "Epilogue" in findings[0].text


@pytest.mark.integration
def test_cli_verified_mode_judges_an_excluded_source_in_phase_1(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """CR-43 L6 (Codex's P5 approval review): exclusion is no classification
    under D9.  A source Sphinx excludes may be a Docutils or Pandoc document
    of its own, so with no includer it is judged as a standalone document in
    Phase 0/1, never rejected for its Sphinx membership, and it is no build
    target.  (Until L6 this pinned the rejection.)"""
    (tmp_path / "conf.py").write_text(
        'project = "test"\nexclude_patterns = ["excluded.rst"]\n',
        encoding="utf-8",
    )
    (tmp_path / "index.rst").write_text("Index\n=====\n", encoding="utf-8")
    excluded = tmp_path / "excluded.rst"
    excluded.write_text(_GOOD_BLOCK, encoding="utf-8")
    monkeypatch.setattr(
        "sys.argv",
        [
            "check_rst.py",
            "--sphinx-src",
            str(tmp_path),
            "check",
            str(excluded),
        ],
    )

    with pytest.raises(SystemExit) as exc:
        cli.main()

    out = capsys.readouterr().out
    assert exc.value.code == 0, out
    assert "not part of the --sphinx-src environment" not in out
    assert f"{excluded}: not a Sphinx document — Phase 0/1 only" in out


# '-' is fixed at level 4 by "L4 under 3" (nested #->*->=->-); "L reused
# wrongly" then reuses '-' directly under a level-2 parent ("L2 B"),
# skipping the already-established level 3 ('=') — a real docutils ERROR,
# confirmed by direct probe: "Inconsistent title style: skip from level 2
# to 4."
_INCONSISTENT_TITLE_STYLE_RST = textwrap.dedent("""\
    Title
    #####

    L2 A
    ****

    L3 under A
    ==========

    L4 under 3
    ----------

    L2 B
    ****

    L reused wrongly
    ----------------
    """)


@pytest.mark.unit
def test_find_findings_from_sphinx_output_parses_console_lines() -> None:
    """_findings_from_sphinx_output (shared by run_sphinx's subprocess
    parsing and Phase 2's captured-warning parsing) turns a raw
    'path:line: LEVEL: msg' console line into a Finding, filtered to the
    given files."""
    raw = "/some/repo/index.rst:16: ERROR: Inconsistent title style: skip from level 2 to 4.\n"
    findings = _sphinx._findings_from_sphinx_output(raw, [Path("/some/repo/index.rst")])
    assert len(findings) == 1
    assert findings[0].severity == "ERROR"
    assert "Inconsistent title style" in findings[0].text


@pytest.mark.unit
def test_findings_from_sphinx_output_accepts_warning_without_line_number() -> None:
    """Sphinx emits some file-scoped diagnostics without ``:line:``.

    ``toc.not_included`` is a common example.  It still references the
    checked file and must not disappear merely because Sphinx has no more
    precise source anchor to report.
    """
    raw = "/some/repo/orphan.rst: WARNING: document isn't included in any toctree [toc.not_included]\n"

    findings = _sphinx._findings_from_sphinx_output(raw, [Path("/some/repo/orphan.rst")])

    assert len(findings) == 1
    assert findings[0].lineno == 0
    assert findings[0].severity == "WARNING"
    assert "toc.not_included" in findings[0].text


@pytest.mark.unit
def test_findings_from_sphinx_output_strips_ansi_color_codes() -> None:
    """The actual root cause, pinned directly: Sphinx's in-process build
    colorizes its console stream even into an io.StringIO() with no real
    isatty() — confirmed live — and the leading '\\x1b[31m' broke
    _WARNING_RE's '^' anchor, silently dropping every match."""
    raw = "\x1b[31m/some/repo/index.rst:16: ERROR: Inconsistent title style: skip from level 2 to 4.\x1b[39;49;00m\n"
    findings = _sphinx._findings_from_sphinx_output(raw, [Path("/some/repo/index.rst")])
    assert len(findings) == 1
    assert findings[0].severity == "ERROR"
    assert "Inconsistent title style" in findings[0].text
    assert "\x1b" not in findings[0].text


@pytest.mark.integration
def test_sphinx_findings_carry_structured_physical_origin(tmp_path: Path) -> None:
    """A Sphinx diagnostic's owning file is data, not a text prefix.

    Duplicate proof must compare physical files, so the parser records the
    resolved file Sphinx named, its own message, and its line.  The pseudo
    filename ``sphinx`` and the path-prefixed text remain presentation only.
    """
    target = tmp_path / "docs" / "doc.rst"
    target.parent.mkdir()
    target.write_text("Doc\n", encoding="utf-8")
    link = tmp_path / "link.rst"
    link.symlink_to(target)
    raw = (
        f"{target}:24: ERROR: Inconsistent title style: skip from level 2 to 4.\n"
        f"{target}: WARNING: document isn't included in any toctree [toc.not_included]\n"
    )

    findings = _sphinx._findings_from_sphinx_output(raw, [link], tmp_path)

    assert [finding.sphinx for finding in findings] == [
        _types.SphinxSource(target.resolve(), "Inconsistent title style: skip from level 2 to 4."),
        _types.SphinxSource(target.resolve(), "document isn't included in any toctree [toc.not_included]"),
    ]
    assert [finding.lineno for finding in findings] == [24, 0]
    assert [finding.source for finding in findings] == [None, None]
    assert findings[0].text == "docs/doc.rst: Inconsistent title style: skip from level 2 to 4."


@pytest.mark.integration
def test_unlocated_sphinx_build_failure_keeps_sphinx_origin(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def failed_build(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args=[], returncode=2, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", failed_build)
    [finding] = _sphinx.run_sphinx([tmp_path / "doc.rst"], tmp_path / "_build", tmp_path, tmp_path)
    assert finding.sphinx == _types.SphinxSource(None, finding.text)


@pytest.mark.integration
def test_check_rst_findings_have_no_sphinx_origin(tmp_path: Path) -> None:
    path = tmp_path / "doc.rst"
    path.write_text("####\nTitle\n####\n\n**Opener.** text.\n", encoding="utf-8")
    findings = [*_formatting.check_adornments(path, whole_file=True), *_lint.check_directives(path, True)]
    assert findings
    assert [finding.sphinx for finding in findings] == [None] * len(findings)


@pytest.mark.integration
def test_verified_sphinx_findings_keep_legacy_presentation(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Characterization: structured origins do not change text or JSON output.

    Rendering Sphinx diagnostics at their physical location is a separate,
    explicitly decided output-contract change.
    """
    (rst_repo / "conf.py").write_text('project = "test"\nextensions = []\nroot_doc = "doc"\n', encoding="utf-8")
    doc = rst_repo / "doc.rst"
    doc.write_text(
        _LEVEL_SKIP_DOC,
        encoding="utf-8",
    )
    argv = ["check_rst.py", "--sphinx-src", str(rst_repo), "--build-dir", str(rst_repo / "_build"), "check"]

    monkeypatch.setattr("sys.argv", [*argv, str(doc)])
    with pytest.raises(SystemExit):
        cli.main()
    assert "sphinx:24: ERROR: doc.rst: Inconsistent title style: skip from level 2 to 4." in capsys.readouterr().out

    monkeypatch.setattr("sys.argv", [*argv, "--format=json", str(doc)])
    with pytest.raises(SystemExit):
        cli.main()
    records = json.loads(capsys.readouterr().out)["sphinx_findings"]
    assert records == [
        {
            "lineno": 24,
            "severity": "ERROR",
            "text": "doc.rst: Inconsistent title style: skip from level 2 to 4.",
            "source": None,
            "fixable": False,
            "location_exact": True,
            "scope": "source",
            "code": "sphinx.inconsistent-title-style",
        }
    ]


@pytest.mark.unit
def test_run_sphinx_nonzero_with_only_warning_adds_failure_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A matching warning must not mask sphinx-build's failed exit status."""
    document = tmp_path / "index.rst"
    document.write_text(_GOOD_BLOCK, encoding="utf-8")
    warning = f"{document}:4: WARNING: warning emitted before fatal failure\n"

    command: list[str] = []

    def failed_run(args: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        command.extend(args)
        return subprocess.CompletedProcess(args=["sphinx-build"], returncode=2, stdout=warning, stderr="fatal\n")

    monkeypatch.setattr("check_rst.cli._sphinx.subprocess.run", failed_run)
    findings = _sphinx.run_sphinx([document], tmp_path / "_build", tmp_path, tmp_path)

    assert any(f.severity == "WARNING" for f in findings)
    assert any(f.severity == "ERROR" and "exited 2" in f.text for f in findings)
    assert command[:3] == [sys.executable, "-m", "sphinx"]


@pytest.mark.unit
def test_runtime_metadata_names_behavior_affecting_dependencies() -> None:
    runtime = _reports._runtime_metadata(verified=True, word_samples=True)

    assert runtime["check_rst"]["version"] == "0.7.7"
    assert runtime["python"]["version"]
    assert runtime["python"]["executable"] == sys.executable
    assert runtime["docutils"]["version"]
    assert runtime["pygit2"]["version"]
    assert re.fullmatch(r"\d+\.\d+\.\d+", runtime["pygit2"]["libgit2_version"])
    assert runtime["sphinx"]["version"]
    assert runtime["snowballstemmer"]["version"]


@pytest.mark.integration
def test_cli_version_reports_release_identity(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("sys.argv", ["check_rst", "--version"])

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 0
    assert capsys.readouterr().out == (
        "check_rst 0.7.7\nCopyright (C) 2026 Maxime P. DEMENTYEV\nLicense: GPL-3.0-only\n"
    )


@pytest.mark.integration
def test_planning_facts_snapshot_ignores_tool_listeners_and_keeps_project_facts(tmp_path: Path) -> None:
    from sphinx.application import Sphinx

    (tmp_path / "conf.py").write_text(
        'project = "facts"\nsource_suffix = {".rst": "restructuredtext", ".txt": "restructuredtext"}\n',
        encoding="utf-8",
    )
    index = tmp_path / "index.rst"
    extra = tmp_path / "extra.txt"
    index.write_text("Index\n=====\n", encoding="utf-8")
    extra.write_text("Extra\n=====\n", encoding="utf-8")

    with _sphinx._sphinx_docutils_namespace():
        app = Sphinx(
            srcdir=str(tmp_path),
            confdir=str(tmp_path),
            outdir=str(tmp_path / "_facts" / "out"),
            doctreedir=str(tmp_path / "_facts" / "doctrees"),
            buildername="dummy",
            status=io.StringIO(),
            warning=io.StringIO(),
        )
        app.connect("include-read", _composition.mark_include_read_before)
        app.connect("include-read", _composition.mark_include_read_after)
        app.connect("source-read", _composition.mark_source_read_before)
        app.connect("source-read", _composition.mark_source_read_after)
        snapshot = getattr(_sphinx, "_planning_facts_from_app", None)

        assert callable(snapshot)
        facts = snapshot(app)

    assert facts == _sphinx.PlanningFacts(
        frozenset({index.resolve(), extra.resolve()}),
        (".rst", ".txt"),
        None,
    )


@pytest.mark.integration
def test_verified_context_reuses_one_locked_application_cold_and_warm(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import sphinx.application
    import sphinx.util.docutils
    from docutils.parsers.rst import directives, roles

    read_log = tmp_path / "source-read.log"
    (tmp_path / "conf.py").write_text(
        textwrap.dedent(f"""\
            from pathlib import Path

            project = "prepared-context"
            root_doc = "index"

            def record_source_read(app, docname, source):
                with Path({str(read_log)!r}).open("a", encoding="utf-8") as stream:
                    stream.write(docname + "\\n")

            def setup(app):
                app.connect("source-read", record_source_read)
            """),
        encoding="utf-8",
    )
    selected = tmp_path / "index.rst"
    selected.write_text(_INCONSISTENT_TITLE_STYLE_RST, encoding="utf-8")
    (tmp_path / "other.rst").write_text("Other\n=====\n\nSee :doc:`index`.\n", encoding="utf-8")

    lock_active = False
    namespace_depth = 0
    construction_lock_states: list[bool] = []
    snapshot_lock_states: list[bool] = []
    build_lock_states: list[bool] = []
    incoming_lock_states: list[bool] = []
    parse_registries_restored: list[bool] = []
    registry_differences: list[tuple[set[str], set[str], set[str]]] = []
    directive_registry = dict(vars(directives).get("_directives", {}))
    role_registry = dict(vars(roles).get("_role_registry", {}))
    local_roles = dict(vars(roles).get("_roles", {}))
    assert role_registry.get("code") is roles.code_role

    def restored_registry(current: dict[str, object], baseline: dict[str, object]) -> bool:
        return baseline.keys() <= current.keys() and all(
            current[name] is baseline.get(name) or getattr(current[name], "__module__", "").startswith("docutils.")
            for name in current
        )

    real_lock = _sphinx._sphinx_build_lock
    real_namespace = sphinx.util.docutils.docutils_namespace

    @contextlib.contextmanager
    def recording_namespace() -> Iterator[None]:
        nonlocal namespace_depth
        with real_namespace():
            namespace_depth += 1
            try:
                yield
            finally:
                namespace_depth -= 1

    @contextlib.contextmanager
    def recording_lock(build_dir: Path | None) -> Iterator[None]:
        nonlocal lock_active
        with real_lock(build_dir):
            lock_active = True
            try:
                yield
            finally:
                lock_active = False

    real_init = cast("Callable[..., None]", sphinx.application.Sphinx.__init__)

    def recording_init(self: sphinx.application.Sphinx, *args: object, **kwargs: object) -> None:
        construction_lock_states.append(lock_active)
        real_init(self, *args, **kwargs)

    real_snapshot = _sphinx._planning_facts_from_app

    def recording_snapshot(app: sphinx.application.Sphinx) -> _sphinx.PlanningFacts:
        snapshot_lock_states.append(lock_active)
        return real_snapshot(app)

    real_build = cast("Callable[..., None]", sphinx.application.Sphinx.build)

    def recording_build(self: sphinx.application.Sphinx, *args: object, **kwargs: object) -> None:
        build_lock_states.append(lock_active)
        real_build(self, *args, **kwargs)

    real_incoming = _sphinx.find_incoming_references

    def recording_incoming(
        env: sphinx.environment.BuildEnvironment, target_docname: str
    ) -> list[_types.ReferenceEntry]:
        incoming_lock_states.append(lock_active)
        return real_incoming(env, target_docname)

    real_parse = _helpers._parse_rst

    def recording_parse(
        path: Path,
        text: str | None = None,
        *,
        track_composition: bool = False,
        allow_external_content: bool = True,
    ) -> docutils.nodes.document:
        current_directives = dict(vars(directives).get("_directives", {}))
        current_role_registry = dict(vars(roles).get("_role_registry", {}))
        current_local_roles = dict(vars(roles).get("_roles", {}))
        parse_registries_restored.append(
            namespace_depth == 0
            and restored_registry(current_directives, directive_registry)
            and current_role_registry == role_registry
            and restored_registry(current_local_roles, local_roles)
        )
        registry_differences.append(
            (
                {
                    name
                    for name in current_directives.keys() | directive_registry.keys()
                    if current_directives.get(name) is not directive_registry.get(name)
                },
                {
                    f"{name}:{getattr(current_role_registry.get(name), '__module__', '')}"
                    for name in current_role_registry.keys() | role_registry.keys()
                    if current_role_registry.get(name) is not role_registry.get(name)
                },
                {
                    name
                    for name in current_local_roles.keys() | local_roles.keys()
                    if current_local_roles.get(name) is not local_roles.get(name)
                },
            )
        )
        return real_parse(
            path,
            text,
            track_composition=track_composition,
            allow_external_content=allow_external_content,
        )

    monkeypatch.setattr(cli, "_sphinx_build_lock", recording_lock)
    monkeypatch.setattr(sphinx.util.docutils, "docutils_namespace", recording_namespace)
    monkeypatch.setattr(sphinx.application.Sphinx, "__init__", recording_init)
    monkeypatch.setattr(_sphinx, "_planning_facts_from_app", recording_snapshot)
    monkeypatch.setattr(sphinx.application.Sphinx, "build", recording_build)
    monkeypatch.setattr(_reports, "find_incoming_references", recording_incoming)
    monkeypatch.setattr(_helpers, "_parse_rst", recording_parse)

    cold_code, cold = _verified_run(tmp_path, monkeypatch, capsys, "context", "Title", str(selected))
    read_log.write_text("", encoding="utf-8")
    warm_code, warm = _verified_run(tmp_path, monkeypatch, capsys, "context", "Title", str(selected))

    assert (cold_code, warm_code) == (0, 0)
    assert cold == warm
    assert "Inconsistent title style" in cold
    assert "incoming (document-level):" in cold
    assert "other:" in cold
    assert read_log.read_text(encoding="utf-8").splitlines() == ["index"]
    assert len(construction_lock_states) == 2
    assert all(construction_lock_states)
    assert snapshot_lock_states == [True, True]
    assert build_lock_states == [True, True]
    assert incoming_lock_states == [True, True]
    assert parse_registries_restored
    assert all(parse_registries_restored), registry_differences
    assert restored_registry(dict(vars(directives).get("_directives", {})), directive_registry)
    assert dict(vars(roles).get("_role_registry", {})) == role_registry
    assert role_registry.get("code") is roles.code_role
    assert restored_registry(dict(vars(roles).get("_roles", {})), local_roles)


@pytest.mark.integration
def test_sphinx_entry_points_restore_canonical_role_registry(tmp_path: Path) -> None:
    from docutils.parsers.rst import roles

    (tmp_path / "conf.py").write_text('project = "role-restoration"\n', encoding="utf-8")
    (tmp_path / "index.rst").write_text("Index\n=====\n", encoding="utf-8")
    registry = vars(roles).get("_role_registry")
    assert isinstance(registry, dict)
    entries = dict(registry)

    def assert_restored() -> None:
        assert vars(roles).get("_role_registry") is registry
        assert registry == entries
        assert registry.get("code") is roles.code_role

    assert_restored()
    _sphinx.planning_facts(tmp_path)
    assert_restored()
    with _sphinx.prepared_sphinx_application(tmp_path, tmp_path / "prepared-build"):
        pass
    assert_restored()
    _sphinx._build_sphinx_env(tmp_path, tmp_path / "full-build")
    assert_restored()


@pytest.mark.integration
def test_verified_context_refusal_does_not_build_sphinx(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import sphinx.application

    (tmp_path / "conf.py").write_text('project = "refused-context"\n', encoding="utf-8")
    part = tmp_path / "part.rst"
    part.write_text("Shared\n------\n", encoding="utf-8")
    build_calls = 0
    real_build = cast("Callable[..., None]", sphinx.application.Sphinx.build)

    def recording_build(self: sphinx.application.Sphinx, *args: object, **kwargs: object) -> None:
        nonlocal build_calls
        build_calls += 1
        real_build(self, *args, **kwargs)

    monkeypatch.setattr(sphinx.application.Sphinx, "build", recording_build)
    monkeypatch.chdir(tmp_path)

    monkeypatch.setattr(
        "sys.argv",
        [
            "check_rst",
            "--sphinx-src",
            str(tmp_path),
            "--build-dir",
            str(tmp_path / "_build"),
            "--fragment",
            "part.rst",
            "context",
            "Shared",
            str(part),
        ],
    )
    with pytest.raises(SystemExit) as exc:
        cli.main()
    code = int(exc.value.code or 0)
    out = capsys.readouterr().out

    assert code == 1
    assert "context cannot report one structure" in out
    assert build_calls == 0


@pytest.mark.integration
def test_verified_context_discovery_failure_is_clean_error_not_traceback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from sphinx.application import Sphinx
    from sphinx.errors import DocumentError

    (tmp_path / "conf.py").write_text('project = "failed-discovery"\n', encoding="utf-8")
    selected = tmp_path / "index.rst"
    selected.write_text("Index\n=====\n", encoding="utf-8")
    real_construct = _sphinx._construct_sphinx_application

    def construct_with_failed_discovery(
        sphinx_src: Path,
        build_dir: Path,
        warning_stream: io.StringIO,
    ) -> Sphinx:
        app = real_construct(sphinx_src, build_dir, warning_stream)
        assert isinstance(app, Sphinx)

        def fail_discovery(*_args: object, **_kwargs: object) -> None:
            raise DocumentError("invented discovery failure")

        monkeypatch.setattr(app.env, "find_files", fail_discovery)
        return app

    monkeypatch.setattr(_sphinx, "_construct_sphinx_application", construct_with_failed_discovery)
    monkeypatch.chdir(tmp_path)
    outcome: tuple[int, str] | BaseException
    try:
        outcome = _verified_run(tmp_path, monkeypatch, capsys, "context", "Index", str(selected))
    except BaseException as exc:
        outcome = exc

    assert not isinstance(outcome, BaseException), f"discovery escaped as {type(outcome).__name__}"
    code, out = outcome
    assert code == 1
    assert out == (
        "Sphinx settings: config=none (default), sphinx-src=. (CLI), build-dir=_build (CLI)\n"
        "check_rst: Sphinx environment build failed: DocumentError: invented discovery failure\n"
    )
    assert "Traceback" not in out


@pytest.mark.integration
def test_verified_context_torn_read_retries_with_one_replacement_application(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import sphinx.application

    (tmp_path / "conf.py").write_text('project = "torn-context"\nroot_doc = "index"\n', encoding="utf-8")
    selected = tmp_path / "index.rst"
    selected.write_text("Title\n=====\n\nBefore.\n", encoding="utf-8")
    constructions = 0
    builds = 0
    real_init = cast("Callable[..., None]", sphinx.application.Sphinx.__init__)
    real_build = cast("Callable[..., None]", sphinx.application.Sphinx.build)

    def recording_init(self: sphinx.application.Sphinx, *args: object, **kwargs: object) -> None:
        nonlocal constructions
        constructions += 1
        real_init(self, *args, **kwargs)

    def first_build_changes_source(self: sphinx.application.Sphinx, *args: object, **kwargs: object) -> None:
        nonlocal builds
        builds += 1
        real_build(self, *args, **kwargs)
        if builds == 1:
            selected.write_text("Title\n=====\n\nChanged after read.\n", encoding="utf-8")

    monkeypatch.setattr(sphinx.application.Sphinx, "__init__", recording_init)
    monkeypatch.setattr(sphinx.application.Sphinx, "build", first_build_changes_source)

    code, out = _verified_run(tmp_path, monkeypatch, capsys, "context", "Title", str(selected))

    assert code == 0, out
    assert builds == 2
    assert constructions == 2
    assert "stayed unstable after one retry" not in out


@pytest.mark.integration
def test_verified_context_fragment_is_byte_identical_cold_and_warm_and_cleans_temporary_build(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / "conf.py").write_text(
        'project = "fragment-context"\nroot_doc = "index"\nexclude_patterns = ["part.rst"]\n',
        encoding="utf-8",
    )
    (tmp_path / "index.rst").write_text(
        "Index\n=====\n\nSection\n-------\n\n.. include:: part.rst\n",
        encoding="utf-8",
    )
    part = tmp_path / "part.rst"
    part.write_text("Shared\n~~~~~~\n\nBody.\n", encoding="utf-8")
    created: list[Path] = []
    real_mkdtemp = tempfile.mkdtemp

    def recording_mkdtemp(
        suffix: str | None = None,
        prefix: str | None = None,
        dir: str | os.PathLike[str] | None = None,
    ) -> str:
        path = real_mkdtemp(suffix=suffix, prefix=prefix, dir=dir)
        if prefix == "check_rst_context_":
            created.append(Path(path))
        return path

    monkeypatch.setattr(tempfile, "mkdtemp", recording_mkdtemp)
    monkeypatch.chdir(tmp_path)

    def run() -> tuple[int, str]:
        monkeypatch.setattr(
            "sys.argv",
            ["check_rst", "--no-config", "--sphinx-src", ".", "context", "part:Shared", "part.rst"],
        )
        with pytest.raises(SystemExit) as exc:
            cli.main()
        return int(exc.value.code or 0), capsys.readouterr().out

    cold_code, cold = run()
    warm_code, warm = run()

    assert (cold_code, warm_code) == (0, 0)
    assert cold == warm
    assert "selector: part:Shared" in cold
    assert "depth: 3" in cold
    assert len(created) == 2
    assert not any(path.exists() for path in created)


@pytest.mark.integration
def test_build_sphinx_env_returns_its_own_warning_text(tmp_path: Path) -> None:
    """_build_sphinx_env must return its captured warning stream, not
    just the env — the whole point of the fix: the caller MUST see it."""
    (tmp_path / "conf.py").write_text('project = "t"\nextensions = []\n', encoding="utf-8")
    (tmp_path / "index.rst").write_text(_INCONSISTENT_TITLE_STYLE_RST, encoding="utf-8")
    _env, warning_text = _sphinx._build_sphinx_env(tmp_path, tmp_path / "_build")
    assert "Inconsistent title style" in warning_text


@pytest.mark.integration
def test_build_sphinx_env_reemits_persistent_warning_with_cached_build_dir(
    tmp_path: Path,
) -> None:
    """Re-read checked documents without discarding the incremental cache.

    The documented edit/fix/recheck loop deliberately reuses its Sphinx
    build directory for speed.  A checked document must reproduce its
    persistent diagnostic, while an unrelated unchanged document must stay
    cached and avoid a second ``source-read`` event.
    """
    read_log = tmp_path / "source-read.log"
    (tmp_path / "conf.py").write_text(
        textwrap.dedent(f"""\
            from pathlib import Path

            project = "t"
            extensions = []

            def record_source_read(app, docname, source):
                with Path({str(read_log)!r}).open("a", encoding="utf-8") as fh:
                    fh.write(docname + "\\n")

            def setup(app):
                app.connect("source-read", record_source_read)
            """),
        encoding="utf-8",
    )
    checked = tmp_path / "index.rst"
    checked.write_text(_INCONSISTENT_TITLE_STYLE_RST, encoding="utf-8")
    (tmp_path / "other.rst").write_text(_GOOD_BLOCK, encoding="utf-8")
    build_dir = tmp_path / "_build"

    _env, first_warning_text = _sphinx._build_sphinx_env(tmp_path, build_dir)
    read_log.write_text("", encoding="utf-8")
    _env, second_warning_text = _sphinx._build_sphinx_env(tmp_path, build_dir, files=[checked])

    assert "Inconsistent title style" in first_warning_text
    assert "Inconsistent title style" in second_warning_text
    assert read_log.read_text(encoding="utf-8").splitlines() == ["index"]


@pytest.mark.integration
def test_run_sphinx_rewrites_selected_document_with_persistent_build_dir(tmp_path: Path) -> None:
    """Write-phase warnings belong to the checked result on every run.

    Supplying the selected source operands asks Sphinx to write those pages
    even when its persistent environment considers them unchanged, without
    the project-wide work of ``-a``.
    """
    (tmp_path / "conf.py").write_text('project = "t"\nextensions = []\n', encoding="utf-8")
    checked = tmp_path / "index.rst"
    checked.write_text("Index\n=====\n\n.. code-block:: nosuchlexer\n\n   x\n", encoding="utf-8")
    other = tmp_path / "other.rst"
    other.write_text("Other\n=====\n", encoding="utf-8")
    build_dir = tmp_path / "_build"

    first = _sphinx.run_sphinx([checked], build_dir, tmp_path, tmp_path)
    other_output = build_dir / "other.html"
    second = _sphinx.run_sphinx([checked], build_dir, tmp_path, tmp_path)

    assert any("nosuchlexer" in finding.text for finding in first)
    assert any("nosuchlexer" in finding.text for finding in second)
    assert not other_output.exists()


@pytest.mark.integration
def test_verified_git_scope_omits_old_phase2_and_phase3_findings(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The changed-line promise applies to verified rules and Sphinx too."""
    (rst_repo / "conf.py").write_text('project = "t"\nextensions = []\n', encoding="utf-8")
    document = rst_repo / "index.rst"
    document.write_text(
        "#######\nIndex\n#######\n\nnotes.txt\n\nBroken :doc:`missing`.\n",
        encoding="utf-8",
    )
    (rst_repo / "notes.txt").write_text("notes\n", encoding="utf-8")
    _git(rst_repo, "add", ".")
    _git(rst_repo, "commit", "-m", "base warnings")
    document.write_text(document.read_text(encoding="utf-8") + "\nChanged prose.\n", encoding="utf-8")
    monkeypatch.setattr(
        "sys.argv",
        [
            "check_rst.py",
            "--sphinx-src",
            str(rst_repo),
            "--build-dir",
            str(rst_repo / "_build"),
            "check",
            "--git-scope",
            str(document),
        ],
    )

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 0
    output = capsys.readouterr().out
    assert "notes.txt names a real local asset" not in output
    assert "unknown document" not in output


@pytest.mark.integration
def test_verified_git_scope_keeps_line_zero_sphinx_warning_as_project_wide(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A diagnostic with no physical line cannot be proved outside a changed hunk."""
    monkeypatch.chdir(rst_repo)
    (rst_repo / "conf.py").write_text('project = "t"\nextensions = []\n', encoding="utf-8")
    (rst_repo / "index.rst").write_text("#######\nIndex\n#######\n", encoding="utf-8")
    _git(rst_repo, "add", ".")
    _git(rst_repo, "commit", "-m", "base")
    document = rst_repo / "new.rst"
    document.write_text("#####\nNew\n#####\n", encoding="utf-8")

    def run(*options: str) -> str:
        monkeypatch.setattr(
            "sys.argv",
            [
                "check_rst.py",
                "--sphinx-src",
                ".",
                "--build-dir",
                "_build",
                "check",
                "--git-scope",
                *options,
                document.name,
            ],
        )
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        return capsys.readouterr().out

    output = run()
    assert "document isn't included in any toctree" in output
    assert "project-wide" in output

    warning_text = "new.rst: document isn't included in any toctree [toc.not_included]"
    verbose = run("--verbose")
    assert [line for line in verbose.splitlines() if "document isn't included in any toctree" in line] == [
        f"sphinx:0: WARNING: [sphinx.diagnostic] [project-wide] {warning_text}"
    ]

    report = json.loads(run("--format=json"))
    warning = next(
        finding for finding in report["sphinx_findings"] if "document isn't included in any toctree" in finding["text"]
    )
    assert warning["scope"] == "project-wide"
    assert warning["text"] == warning_text


@pytest.mark.unit
def test_phase2_included_finding_uses_outer_include_line_for_scope(tmp_path: Path) -> None:
    root = tmp_path / "root.rst"
    document = _document.Document(root, tmp_path, source_text="")
    document.__dict__["ranges"] = [(5, 5)]
    finding = _types.Finding(
        20,
        _types.Severity.WARNING,
        "included warning",
        source="fragment.rst",
        code=_types.FindingCode.REFERENCE_BARE_FILENAME,
        order=(5, 1),
    )

    assert _pipeline._root_finding_in_scope(finding, document, whole_file=False)
    document.__dict__["ranges"] = [(6, 6)]
    assert not _pipeline._root_finding_in_scope(finding, document, whole_file=False)


@pytest.mark.unit
def test_phase3_included_diagnostic_uses_include_line_for_scope(tmp_path: Path) -> None:
    root = tmp_path / "root.rst"
    fragment = tmp_path / "fragment.rst"
    document = _document.Document(root, tmp_path, source_text="")
    document.__dict__["ranges"] = [(5, 5)]
    document.__dict__["includes"] = [_types.IncludeEntry(5, 1, "fragment.rst", "fragment.rst", "parsed")]
    finding = _types.Finding(
        20,
        _types.Severity.WARNING,
        "fragment.rst:20: WARNING: included warning",
        code=_types.FindingCode.SPHINX_DIAGNOSTIC,
        sphinx=_types.SphinxSource(fragment, "included warning"),
    )

    assert _pipeline._sphinx_finding_in_scope(finding, {root: document}, whole_file=False)
    document.__dict__["ranges"] = [(6, 6)]
    assert not _pipeline._sphinx_finding_in_scope(finding, {root: document}, whole_file=False)


@pytest.mark.integration
def test_verified_run_checks_outside_rst_in_phase1_with_visible_mode(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    docs = rst_repo / "docs"
    docs.mkdir()
    (docs / "conf.py").write_text('project = "t"\nextensions = []\n', encoding="utf-8")
    inside = docs / "index.rst"
    inside.write_text("#######\nIndex\n#######\n", encoding="utf-8")
    outside = rst_repo / "CHANGES.rst"
    outside.write_text("#########\nChanges\n#########\n", encoding="utf-8")
    monkeypatch.setattr(
        "sys.argv",
        ["check_rst.py", "--sphinx-src", str(docs), "check", str(inside), str(outside)],
    )

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 0
    output = capsys.readouterr().out
    assert f"{outside}: outside sphinx-src — Phase 0/1 only" in output
    assert "not part of --sphinx-src" not in output


@pytest.mark.integration
def test_reader_commands_label_file_outside_sphinx_source(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    docs = rst_repo / "docs"
    docs.mkdir()
    (docs / "conf.py").write_text('project = "t"\nextensions = []\n', encoding="utf-8")
    outside = rst_repo / "CHANGES.rst"
    outside.write_text("#########\nChanges\n#########\n", encoding="utf-8")
    prefix = ["check_rst.py", "--sphinx-src", str(docs)]

    monkeypatch.setattr("sys.argv", [*prefix, "outline", str(outside)])
    with pytest.raises(SystemExit) as outline_exit:
        cli.main()
    outline = capsys.readouterr().out

    monkeypatch.setattr("sys.argv", [*prefix, "context", "Changes", str(outside)])
    with pytest.raises(SystemExit) as context_exit:
        cli.main()
    context = capsys.readouterr().out

    assert outline_exit.value.code == 0
    assert context_exit.value.code == 0
    assert "outside sphinx-src — Phase 0/1 only" in outline
    assert "outside sphinx-src — Phase 0/1 only" in context
    assert "no --sphinx-src given" not in outline


@pytest.mark.integration
def test_json_marks_outside_sphinx_file_as_heuristic(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    docs = rst_repo / "docs"
    docs.mkdir()
    (docs / "conf.py").write_text('project = "t"\nextensions = []\n', encoding="utf-8")
    outside = rst_repo / "CHANGES.rst"
    outside.write_text("#########\nChanges\n#########\n", encoding="utf-8")
    monkeypatch.setattr(
        "sys.argv",
        ["check_rst.py", "--sphinx-src", str(docs), "check", "--format=json", str(outside)],
    )

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["files"][0]["mode"] == "heuristic"


@pytest.mark.integration
def test_build_sphinx_env_torn_out_stays_empty_without_concurrent_write(tmp_path: Path) -> None:
    """The common case: nothing raced this build, so *torn_out* — an
    explicit opt-in, defaulting to None for every existing caller — stays
    empty rather than manufacturing a false positive."""
    (tmp_path / "conf.py").write_text('project = "t"\nextensions = []\n', encoding="utf-8")
    (tmp_path / "index.rst").write_text(_GOOD_BLOCK, encoding="utf-8")
    torn: set[Path] = set()

    _sphinx._build_sphinx_env(tmp_path, tmp_path / "_build", torn_out=torn)

    assert torn == set()


@pytest.mark.integration
def test_build_sphinx_env_torn_out_flags_a_file_rewritten_during_the_build(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A source file whose on-disk signature differs across the monitored
    build window is a real concurrent-change signal, not a guessed warning
    classification.  This does not claim to force an OS-level torn read:
    deterministically mutate the file after Sphinx's own ``build()`` returns
    but before this function's post-build check to isolate the detector's
    postcondition from Sphinx parsing behavior."""
    import sphinx.application

    (tmp_path / "conf.py").write_text('project = "t"\nextensions = []\n', encoding="utf-8")
    target = tmp_path / "index.rst"
    target.write_text(_GOOD_BLOCK, encoding="utf-8")
    real_build = sphinx.application.Sphinx.build

    def build_then_mutate(
        self: sphinx.application.Sphinx,
        force_all: bool = False,
        filenames: Sequence[Path] = (),
    ) -> None:
        real_build(self, force_all, filenames)
        target.write_text(target.read_text(encoding="utf-8") + "\nMore.\n", encoding="utf-8")

    monkeypatch.setattr(sphinx.application.Sphinx, "build", build_then_mutate)
    torn: set[Path] = set()

    _sphinx._build_sphinx_env(tmp_path, tmp_path / "_build", torn_out=torn)

    assert torn == {target.resolve()}


@pytest.mark.integration
def test_build_sphinx_env_torn_out_covers_docs_added_by_another_listener(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Snapshot Sphinx's final read set, not only its native stale set and
    check_rst's explicitly forced files.  An extension may add a document
    from its own ``env-get-outdated`` listener; Sphinx reads it in this same
    build, so a concurrent rewrite must be detected there too."""
    import sphinx.application

    (tmp_path / "conf.py").write_text(
        'project = "t"\n'
        "extensions = []\n\n"
        "def force_sibling(app, env, added, changed, removed):\n"
        '    return ["sibling"]\n\n'
        "def setup(app):\n"
        '    app.connect("env-get-outdated", force_sibling)\n',
        encoding="utf-8",
    )
    index = tmp_path / "index.rst"
    index.write_text(_GOOD_BLOCK, encoding="utf-8")
    sibling = tmp_path / "sibling.rst"
    sibling.write_text("Sibling\n=======\n\nBefore.\n", encoding="utf-8")
    build_dir = tmp_path / "_build"
    _sphinx._build_sphinx_env(tmp_path, build_dir)
    real_build = sphinx.application.Sphinx.build

    def build_then_mutate(
        self: sphinx.application.Sphinx,
        force_all: bool = False,
        filenames: Sequence[Path] = (),
    ) -> None:
        real_build(self, force_all, filenames)
        sibling.write_text("Sibling\n=======\n\nChanged after read.\n", encoding="utf-8")

    monkeypatch.setattr(sphinx.application.Sphinx, "build", build_then_mutate)
    torn: set[Path] = set()

    _sphinx._build_sphinx_env(tmp_path, build_dir, [index], torn_out=torn)

    assert torn == {sibling.resolve()}


@pytest.mark.integration
def test_build_sphinx_env_torn_out_detects_same_size_rewrite_with_restored_mtime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Size plus a floating-point mtime is not a sufficient write
    fingerprint: editors or synchronization tools can preserve timestamps,
    and coarse filesystems can collapse distinct writes.  The metadata
    signature must still notice a same-size replacement whose mtime is put
    back after Sphinx reads it."""
    import sphinx.application

    (tmp_path / "conf.py").write_text('project = "t"\nextensions = []\n', encoding="utf-8")
    target = tmp_path / "index.rst"
    target.write_text("Title\n=====\n\nBefore.\n", encoding="utf-8")
    before = target.stat()
    real_build = sphinx.application.Sphinx.build

    def build_then_mutate(
        self: sphinx.application.Sphinx,
        force_all: bool = False,
        filenames: Sequence[Path] = (),
    ) -> None:
        real_build(self, force_all, filenames)
        target.write_text("Title\n=====\n\nChanged\n", encoding="utf-8")
        os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))

    monkeypatch.setattr(sphinx.application.Sphinx, "build", build_then_mutate)
    torn: set[Path] = set()

    _sphinx._build_sphinx_env(tmp_path, tmp_path / "_build", torn_out=torn)

    assert torn == {target.resolve()}


@pytest.mark.unit
def test_build_sphinx_env_checked_silently_retries_once_on_torn_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A torn read that clears on retry — the dogfooding evidence this
    guards against (2026-09-14, 6 parallel agents: 3 extra warnings on one
    run, gone on 3 immediate re-runs) — must self-heal silently: no
    diagnostic printed, the retried build's own result returned.  The
    unstable document itself must be forced into that retry even when its
    mtime would not make Sphinx consider it stale again."""
    calls = 0
    files_by_call: list[list[Path] | None] = []
    sentinel_env = types.SimpleNamespace()

    def fake_build_sphinx_env(
        _sphinx_src: Path,
        _build_dir: Path,
        _files: list[Path] | None = None,
        *,
        torn_out: set[Path] | None = None,
    ) -> tuple[object, str]:
        nonlocal calls
        calls += 1
        files_by_call.append(_files)
        if torn_out is not None and calls == 1:
            torn_out.add(tmp_path / "sibling.rst")
        return sentinel_env, "warning text"

    monkeypatch.setattr(_sphinx, "_build_sphinx_env", fake_build_sphinx_env)

    env, warning_text = _sphinx._build_sphinx_env_checked(tmp_path, tmp_path / "_build")

    assert calls == 2
    assert files_by_call == [None, [tmp_path / "sibling.rst"]]
    assert cast("object", env) is sentinel_env
    assert warning_text == "warning text"
    assert capsys.readouterr().out == ""


@pytest.mark.unit
def test_build_sphinx_env_checked_warns_when_torn_read_persists_after_retry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Still torn after one retry is a persistent signal, not noise: report
    it explicitly by name rather than silently trusting possibly-unreliable
    findings, and still return the build result rather than raising."""
    target = tmp_path / "sibling.rst"
    sentinel_env = types.SimpleNamespace()

    def fake_build_sphinx_env(
        _sphinx_src: Path,
        _build_dir: Path,
        _files: list[Path] | None = None,
        *,
        torn_out: set[Path] | None = None,
    ) -> tuple[object, str]:
        if torn_out is not None:
            torn_out.add(target)
        return sentinel_env, "warning text"

    monkeypatch.setattr(_sphinx, "_build_sphinx_env", fake_build_sphinx_env)

    env, warning_text = _sphinx._build_sphinx_env_checked(tmp_path, tmp_path / "_build")

    assert cast("object", env) is sentinel_env
    assert warning_text == "warning text"
    out = capsys.readouterr().out
    assert "stayed unstable after" in out
    assert str(target) in out
    assert "rerun once that edit settles" in out


@pytest.mark.integration
def test_cli_materializes_required_docutils_model_before_sphinx(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """No lazy bare-Docutils parse may first occur after extension loading.

    ``--no-directives`` normally avoids Phase 1's doctree consumer, while
    prose-word sampling still needs that doctree later.  Materialize it
    before constructing Sphinx so extension side effects cannot influence
    the bare parser.
    """
    (rst_repo / "conf.py").write_text('project = "t"\nextensions = []\n', encoding="utf-8")
    p = rst_repo / "test.rst"
    p.write_text(_GOOD_BLOCK, encoding="utf-8")
    events: list[str] = []
    original_parse = _helpers._parse_rst

    def recording_parse(
        path: Path,
        text: str | None = None,
        *,
        track_composition: bool = False,
    ) -> docutils.nodes.document:
        events.append("docutils")
        return original_parse(path, text, track_composition=track_composition)

    env = types.SimpleNamespace(
        found_docs={"test"},
        domaindata={},
        path2doc=lambda _path: "test",
    )

    def recording_sphinx_build(*_args: object, **_kwargs: object) -> tuple[object, str]:
        events.append("sphinx")
        return env, ""

    monkeypatch.setattr(_helpers, "_parse_rst", recording_parse)
    monkeypatch.setattr(_sphinx, "_build_sphinx_env", recording_sphinx_build)
    monkeypatch.setattr(_sphinx, "run_sphinx", lambda *_args: [])
    monkeypatch.setattr(_reports, "_top_prose_words", lambda *_args: ([], 0))
    monkeypatch.setattr(_reports, "_rare_prose_words", lambda *_args: ([], 0))
    monkeypatch.setattr(
        "sys.argv",
        [
            "check_rst.py",
            "--sphinx-src",
            str(rst_repo),
            "check",
            "--no-directives",
            "--word-samples",
            "1",
            str(p),
        ],
    )

    with pytest.raises(SystemExit) as exc:
        cli.main()

    capsys.readouterr()
    assert exc.value.code == 0
    assert events == ["docutils", "sphinx"]


@pytest.mark.integration
def test_cli_verified_mode_surfaces_phase2_inconsistent_title_style(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """End to end, the real regression: a fresh --build-dir, verified
    mode, --outline (so Phase 2 actually resolves structure) — the
    ERROR must reach the user, not vanish between Phase 2 and Phase 3."""
    (rst_repo / "conf.py").write_text('project = "t"\nextensions = []\n', encoding="utf-8")
    p = rst_repo / "index.rst"
    p.write_text(_INCONSISTENT_TITLE_STYLE_RST, encoding="utf-8")

    monkeypatch.setattr(
        "sys.argv",
        [
            "check_rst.py",
            "--sphinx-src",
            str(rst_repo),
            "--build-dir",
            str(rst_repo / "_build"),
            "outline",
            "--with-findings",
            str(p),
        ],
    )
    with pytest.raises(SystemExit) as exc:
        cli.main()
    out = capsys.readouterr().out
    assert "Inconsistent title style" in out
    assert exc.value.code == 1


@pytest.mark.integration
def test_cli_verified_mode_deduplicates_same_phase2_and_phase3_finding(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """One Sphinx diagnostic emitted by both builds is one user finding."""
    (rst_repo / "conf.py").write_text('project = "t"\nextensions = []\n', encoding="utf-8")
    p = rst_repo / "test.rst"
    p.write_text(_GOOD_BLOCK, encoding="utf-8")
    raw_warning = f"{p}:5: WARNING: repeated Sphinx diagnostic [review.test]\n"
    env = types.SimpleNamespace(
        found_docs={"test"},
        domaindata={},
        path2doc=lambda _path: "test",
    )
    duplicate = _types.Finding(
        lineno=5,
        severity=_types.Severity.WARNING,
        text="test.rst: repeated Sphinx diagnostic [review.test]",
        code=_types.FindingCode.SPHINX_DIAGNOSTIC,
        sphinx=_types.SphinxSource(p.resolve(), "repeated Sphinx diagnostic [review.test]"),
    )
    monkeypatch.setattr(
        _sphinx,
        "_build_sphinx_env",
        lambda *_args, **_kwargs: (env, raw_warning),
    )
    monkeypatch.setattr(_sphinx, "run_sphinx", lambda *_args: [duplicate])
    monkeypatch.setattr("sys.argv", ["check_rst.py", "--sphinx-src", str(rst_repo), "check", str(p)])

    with pytest.raises(SystemExit) as exc:
        cli.main()

    out = capsys.readouterr().out
    assert exc.value.code == 0
    assert out.count("repeated Sphinx diagnostic") == 1
    assert "0 error(s), 1 warning(s)" in out


@pytest.mark.unit
def test_did_you_mean_finds_close_match() -> None:
    result = _sphinx._did_you_mean("idnex", ["index", "other"])
    assert result is not None
    assert "index" in result


@pytest.mark.unit
def test_did_you_mean_returns_none_when_nothing_close() -> None:
    assert _sphinx._did_you_mean("totally-unrelated-xyz", ["index"]) is None


@pytest.mark.integration
def test_attach_did_you_mean_unknown_document_suggests_close_docname(
    build_sphinx_env: BuildSphinxEnv,
) -> None:
    env, _docname = build_sphinx_env("Title\n=====\n")
    finding = _types.Finding(
        4,
        _types.Severity.WARNING,
        "unknown document: 'idnex' [ref.doc]",
        code=_types.FindingCode.SPHINX_DIAGNOSTIC,
    )
    result = _sphinx._attach_did_you_mean(finding, env)
    assert "did you mean" in result.text
    assert "'index'" in result.text


@pytest.mark.integration
def test_attach_did_you_mean_toctree_nonexisting_document(
    build_sphinx_env: BuildSphinxEnv,
) -> None:
    """'toctree contains reference to nonexisting document' has no colon
    before the quoted target — a different shape than 'unknown document:'."""
    env, _docname = build_sphinx_env("Title\n=====\n")
    finding = _types.Finding(
        4,
        _types.Severity.WARNING,
        "toctree contains reference to nonexisting document 'idnex' [toc.not_readable]",
        code=_types.FindingCode.SPHINX_DIAGNOSTIC,
    )
    result = _sphinx._attach_did_you_mean(finding, env)
    assert "did you mean" in result.text
    assert "'index'" in result.text


@pytest.mark.integration
def test_attach_did_you_mean_undefined_label_suggests_close_label(
    build_sphinx_env: BuildSphinxEnv,
) -> None:
    env, _docname = build_sphinx_env("Title\n=====\n\n.. _real-label:\n\nSection\n-------\n")
    finding = _types.Finding(
        4,
        _types.Severity.WARNING,
        "undefined label: 'real-labl' [ref.ref]",
        code=_types.FindingCode.SPHINX_DIAGNOSTIC,
    )
    result = _sphinx._attach_did_you_mean(finding, env)
    assert "did you mean" in result.text
    assert "'real-label'" in result.text


@pytest.mark.integration
@pytest.mark.parametrize(
    ("extension", "prefix", "maxdepth", "select_target", "annotated"),
    [
        (True, True, 2, True, True),
        (True, True, 1, True, False),
        (True, False, 2, True, False),
        (False, True, 2, True, False),
        (True, True, 2, False, False),
    ],
    ids=["complete-proof", "past-maxdepth", "wrong-prefix", "extension-absent", "target-not-selected"],
)
def test_cli_undefined_label_names_pending_fixable_title_only_on_complete_proof(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    extension: bool,
    prefix: bool,
    maxdepth: int,
    select_target: bool,
    annotated: bool,
) -> None:
    """CR-34: never replace an undefined-label warning with a guess.

    Annotate it only when the active autosectionlabel settings prove that
    fixing one selected malformed title creates exactly the missing label.
    """
    extensions = "['sphinx.ext.autosectionlabel']" if extension else "[]"
    (rst_repo / "conf.py").write_text(
        f"project = 'Labels'\nextensions = {extensions}\n"
        f"autosectionlabel_prefix_document = {prefix!r}\n"
        f"autosectionlabel_maxdepth = {maxdepth}\n",
        encoding="utf-8",
    )
    (rst_repo / "index.rst").write_text(
        "Index\n=====\n\n.. toctree::\n\n   a\n   b\n",
        encoding="utf-8",
    )
    target = rst_repo / "a.rst"
    target.write_text(
        "###\nA\n###\n\n=====\nNew section\n====\n\nText.\n",
        encoding="utf-8",
    )
    reference = rst_repo / "b.rst"
    reference.write_text(
        "###\nB\n###\n\n.. _a:new sections:\n\nSee :ref:`a:New section`.\n",
        encoding="utf-8",
    )
    selected = [str(target), str(reference)] if select_target else [str(reference)]
    monkeypatch.setattr(
        "sys.argv",
        [
            "check_rst.py",
            "--sphinx-src",
            str(rst_repo),
            "check",
            "--skip-fixable",
            *selected,
        ],
    )

    with pytest.raises(SystemExit) as exc:
        cli.main()

    out = capsys.readouterr().out
    assert exc.value.code == 0
    assert "undefined label: 'a:new section'" in out
    if annotated:
        assert "target 'New section' at a.rst:6 has a pending fixable adornment — rerun after fix" in out
        assert "did you mean: 'a:new section'," in out
    else:
        assert "pending fixable adornment" not in out


@pytest.mark.integration
def test_attach_did_you_mean_no_suggestion_when_nothing_close(
    build_sphinx_env: BuildSphinxEnv,
) -> None:
    env, _docname = build_sphinx_env("Title\n=====\n")
    finding = _types.Finding(
        4,
        _types.Severity.WARNING,
        "unknown document: 'zzz-nothing-alike-qqq' [ref.doc]",
        code=_types.FindingCode.SPHINX_DIAGNOSTIC,
    )
    result = _sphinx._attach_did_you_mean(finding, env)
    assert result.text == finding.text


@pytest.mark.integration
def test_attach_did_you_mean_leaves_unrelated_findings_unchanged(
    build_sphinx_env: BuildSphinxEnv,
) -> None:
    env, _docname = build_sphinx_env("Title\n=====\n")
    finding = _types.Finding(
        4,
        _types.Severity.WARNING,
        "Inconsistent title style: skip from level 2 to 4.",
        code=_types.FindingCode.SPHINX_INCONSISTENT_TITLE_STYLE,
    )
    result = _sphinx._attach_did_you_mean(finding, env)
    assert result.text == finding.text


@pytest.mark.integration
def test_cli_did_you_mean_suggested_for_broken_doc_reference(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """End to end, real sphinx-build subprocess (Phase 3): a typo'd :doc:
    target gets a suggestion naming the real docname, right in the same
    WARNING line."""
    (rst_repo / "conf.py").write_text('project = "test"\nextensions = []\n', encoding="utf-8")
    (rst_repo / "other-page.rst").write_text("Other Page\n==========\n", encoding="utf-8")
    p = rst_repo / "index.rst"
    p.write_text("Title\n=====\n\n:doc:`other-pge`\n", encoding="utf-8")

    monkeypatch.setattr("sys.argv", ["check_rst.py", "--sphinx-src", str(rst_repo), "check", str(p)])
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out
    assert "unknown document" in out
    assert "did you mean" in out
    assert "other-page" in out


# Mentions and roles late in multiline paragraphs: after a multiline link,
# inside inline literals, and repeated on different lines.  Each finding
# must name its token's own physical line, not the paragraph's first line.
_INLINE_ANCHOR_DOC = textwrap.dedent("""\
    A
    =

    First line of a long paragraph with
    a `multi line
    link <https://example.com>`_ then
    guide.rst in plain text and ``plan.md``
    and finally ``guide.rst`` here, plus
    ``guide.rst`` again on its own line.

    Before :doc:`guide` there is text,
    and a second role
    :doc:`other` on its own line.

    .. toctree::

       guide
       other
    """)


def _inline_anchor_env(tmp_path: Path) -> sphinx.environment.BuildEnvironment:
    (tmp_path / "plan.md").write_text("# Plan\n", encoding="utf-8")
    return _build_multi_file_env(
        tmp_path,
        {"a": _INLINE_ANCHOR_DOC, "guide": "Guide\n=====\n", "other": "Other\n=====\n"},
    )


@pytest.mark.integration
def test_bare_filename_and_asset_findings_anchor_to_their_mention_lines(tmp_path: Path) -> None:
    env = _inline_anchor_env(tmp_path)
    findings = _sphinx.check_bare_filenames(env, "a", _document.Document(tmp_path / "a.rst", tmp_path))

    assert sorted((finding.lineno, finding.code) for finding in findings) == [
        (7, "reference.bare-filename"),
        (7, "reference.plain-local-asset"),
        (8, "reference.bare-filename"),
        (9, "reference.bare-filename"),
    ]


@pytest.mark.integration
def test_unproven_mention_line_is_marked_approximate(tmp_path: Path) -> None:
    env = _build_multi_file_env(
        tmp_path,
        {
            "a": "A\n=\n\n:guide.rst: a field name has no line of its own\n\n.. toctree::\n\n   guide\n",
            "guide": "Guide\n=====\n",
        },
    )
    findings = _sphinx.check_bare_filenames(env, "a", _document.Document(tmp_path / "a.rst", tmp_path))

    assert [(f.code, f.location_exact) for f in findings] == [("reference.bare-filename", False)]


@pytest.mark.integration
def test_references_anchor_to_their_role_lines(tmp_path: Path) -> None:
    env = _inline_anchor_env(tmp_path)
    roles = [(entry.lineno, entry.target) for entry in _sphinx.find_references(env, "a") if entry.reftype == "doc"]

    assert roles == [(11, "guide"), (13, "other")]


@pytest.mark.integration
def test_bare_filenames_attribute_included_mentions_to_their_fragment(tmp_path: Path) -> None:
    """A mention inside an included fragment belongs to the fragment's
    coordinates, and two include occurrences are one physical finding."""
    (tmp_path / "frag.inc").write_text("Intro.\n\nSee guide.rst for details.\n", encoding="utf-8")
    env = _build_multi_file_env(
        tmp_path,
        {
            "a": "A\n=\n\nRoot.\n\n.. include:: frag.inc\n\n.. include:: frag.inc\n\n.. toctree::\n\n   guide\n",
            "guide": "Guide\n=====\n",
        },
    )
    doc = _document.Document(tmp_path / "a.rst")

    findings = _sphinx.check_bare_filenames(env, "a", doc)

    assert [(f.source, f.lineno, f.code) for f in findings] == [("frag.inc", 3, "reference.bare-filename")]


@pytest.mark.integration
def test_bare_filenames_flags_mention_matching_known_docname(tmp_path: Path) -> None:
    env = _build_multi_file_env(
        tmp_path,
        {
            "a": "A\n=\n\nSee guide.rst for details.\n",
            "guide": "Guide\n=====\n",
        },
    )
    doc = _document.Document(tmp_path / "a.rst")
    violations = _sphinx.check_bare_filenames(env, "a", doc)
    assert len(violations) == 1
    assert violations[0].severity == "WARNING"
    assert "guide" in violations[0].text


@pytest.mark.unit
def test_local_asset_suffix_protocol_is_explicit_and_stable() -> None:
    assert (
        frozenset(
            {
                ".cfg",
                ".conf",
                ".csv",
                ".diff",
                ".ini",
                ".json",
                ".jsonl",
                ".log",
                ".markdown",
                ".md",
                ".patch",
                ".toml",
                ".tsv",
                ".txt",
                ".xml",
                ".yaml",
                ".yml",
            }
        )
        == _sphinx._TEXT_ASSET_SUFFIXES
    )
    assert frozenset({".gif", ".jpeg", ".jpg", ".png", ".svg", ".webp"}) == _sphinx._IMAGE_ASSET_SUFFIXES


@pytest.mark.integration
@pytest.mark.parametrize("asset_name", ["plan.md", "diagram.svg"])
def test_bare_filenames_flags_existing_local_text_and_image_assets(
    tmp_path: Path,
    asset_name: str,
) -> None:
    env = _build_multi_file_env(
        tmp_path,
        {"a": f"A\n=\n\nRequired reading: ``{asset_name}``.\n"},
    )
    (tmp_path / asset_name).write_text("asset\n", encoding="utf-8")
    doc = _document.Document(tmp_path / "a.rst", tmp_path)

    violations = _sphinx.check_bare_filenames(env, "a", doc)

    assert len(violations) == 1
    assert violations[0].severity == "WARNING"
    assert asset_name in violations[0].text
    assert ":download:" in violations[0].text


@pytest.mark.integration
def test_bare_filenames_resolves_project_relative_local_asset_path(tmp_path: Path) -> None:
    sphinx_src = tmp_path / "docs"
    sphinx_src.mkdir()
    env = _build_multi_file_env(
        sphinx_src,
        {"proreus-gui/roadmap": ("Roadmap\n=======\n\nRequired reading: ``docs/proreus-gui/milestone-d-plan.md``.\n")},
    )
    asset = sphinx_src / "proreus-gui" / "milestone-d-plan.md"
    asset.write_text("plan\n", encoding="utf-8")
    doc = _document.Document(sphinx_src / "proreus-gui" / "roadmap.rst", tmp_path)

    violations = _sphinx.check_bare_filenames(env, "proreus-gui/roadmap", doc)

    assert len(violations) == 1
    assert "docs/proreus-gui/milestone-d-plan.md" in violations[0].text


@pytest.mark.integration
@pytest.mark.parametrize(
    ("body", "asset_name"),
    [
        (
            "Read ``plan.md``.\n\nDownload it: :download:`the plan <plan.md>`.\n",
            "plan.md",
        ),
        (
            "Read ``sample.txt`` below.\n\n.. literalinclude:: sample.txt\n",
            "sample.txt",
        ),
        (
            "Read ``included.txt`` below.\n\n.. include:: included.txt\n",
            "included.txt",
        ),
        (
            "View ``diagram.svg`` below.\n\n.. image:: diagram.svg\n",
            "diagram.svg",
        ),
        (
            "View ``figure.svg`` below.\n\n.. figure:: figure.svg\n",
            "figure.svg",
        ),
    ],
)
def test_bare_filenames_ignores_local_asset_integrated_by_sphinx(
    tmp_path: Path,
    body: str,
    asset_name: str,
) -> None:
    (tmp_path / asset_name).write_text("asset\n", encoding="utf-8")
    env = _build_multi_file_env(tmp_path, {"a": f"A\n=\n\n{body}"})
    doc = _document.Document(tmp_path / "a.rst", tmp_path)

    assert _sphinx.check_bare_filenames(env, "a", doc) == []


@pytest.mark.integration
def test_bare_filenames_treats_file_role_as_intentional_filename_mention(tmp_path: Path) -> None:
    env = _build_multi_file_env(
        tmp_path,
        {"a": "A\n=\n\nEdit :file:`settings.toml` locally.\n"},
    )
    (tmp_path / "settings.toml").write_text("key = 'value'\n", encoding="utf-8")
    doc = _document.Document(tmp_path / "a.rst", tmp_path)

    assert _sphinx.check_bare_filenames(env, "a", doc) == []


@pytest.mark.integration
def test_bare_filenames_does_not_globally_match_local_asset_basename(tmp_path: Path) -> None:
    env = _build_multi_file_env(
        tmp_path,
        {"guide/a": "A\n=\n\nRequired reading: ``plan.md``.\n"},
    )
    unrelated = tmp_path / "other" / "plan.md"
    unrelated.parent.mkdir()
    unrelated.write_text("unrelated plan\n", encoding="utf-8")
    doc = _document.Document(tmp_path / "guide" / "a.rst", tmp_path)

    assert _sphinx.check_bare_filenames(env, "guide/a", doc) == []


@pytest.mark.integration
def test_bare_filenames_ignores_configured_sphinx_source_suffix(tmp_path: Path) -> None:
    (tmp_path / "conf.py").write_text(
        "project = 'test'\nroot_doc = 'a'\nsource_suffix = {'.rst': 'restructuredtext', '.txt': 'restructuredtext'}\n",
        encoding="utf-8",
    )
    (tmp_path / "a.rst").write_text("A\n=\n\nSee ``guide.txt``.\n", encoding="utf-8")
    (tmp_path / "guide.txt").write_text("Guide\n=====\n", encoding="utf-8")
    env, _warnings = _sphinx._build_sphinx_env(tmp_path, tmp_path / "_build")
    doc = _document.Document(tmp_path / "a.rst", tmp_path)

    assert "guide" in env.found_docs
    assert _sphinx.check_bare_filenames(env, "a", doc) == []


@pytest.mark.integration
@pytest.mark.parametrize("asset_location", ["missing", "outside"])
def test_bare_filenames_ignores_unresolved_or_outside_source_asset(
    tmp_path: Path,
    asset_location: str,
) -> None:
    sphinx_src = tmp_path / "docs"
    sphinx_src.mkdir()
    env = _build_multi_file_env(
        sphinx_src,
        {"a": "A\n=\n\nRequired reading: ``private-plan.md``.\n"},
    )
    if asset_location == "outside":
        (tmp_path / "private-plan.md").write_text("private\n", encoding="utf-8")
    doc = _document.Document(sphinx_src / "a.rst", tmp_path)

    assert _sphinx.check_bare_filenames(env, "a", doc) == []


@pytest.mark.integration
def test_bare_filenames_attributes_included_asset_mention_to_fragment(tmp_path: Path) -> None:
    env = _build_multi_file_env(
        tmp_path,
        {
            "index": "Index\n=====\n\n.. include:: fragments/note.rst\n",
            "fragments/note": ("Included note\n-------------\n\nRead ``included-plan.md`` before continuing.\n"),
        },
    )
    asset = tmp_path / "fragments" / "included-plan.md"
    asset.write_text("plan\n", encoding="utf-8")
    doc = _document.Document(tmp_path / "index.rst", tmp_path)

    violations = _sphinx.check_bare_filenames(env, "index", doc)

    assert len(violations) == 1
    assert violations[0].lineno == 4
    assert violations[0].source == "fragments/note.rst"


@pytest.mark.integration
def test_bare_filenames_asset_outside_disjoint_project_root_uses_absolute_path(tmp_path: Path) -> None:
    """resolved_target's ValueError fallback: --sphinx-src can legitimately
    sit outside the selected project root (a supported, documented
    configuration, confirmed live before writing this test) — the asset's
    resolved target must still be reported, as an absolute path, not
    silently dropped."""
    sphinx_src = tmp_path / "sphinxsrc"
    sphinx_src.mkdir()
    project_root = tmp_path / "proj"
    project_root.mkdir()
    env = _build_multi_file_env(
        sphinx_src,
        {"index": "Index\n=====\n\nSee data.csv for details.\n"},
    )
    (sphinx_src / "data.csv").write_text("a,b\n", encoding="utf-8")
    doc = _document.Document(sphinx_src / "index.rst", project_root)

    violations = _sphinx.check_bare_filenames(env, "index", doc)

    assert len(violations) == 1
    assert str(sphinx_src / "data.csv") in violations[0].text


@pytest.mark.integration
def test_bare_filenames_included_asset_source_outside_disjoint_project_root_uses_absolute_path(
    tmp_path: Path,
) -> None:
    """_finding_source's own ValueError fallback: an included fragment's
    physical source must still be reported as an absolute path when the
    selected project root doesn't contain the Sphinx source tree, rather
    than raising or silently dropping the finding's source attribution."""
    sphinx_src = tmp_path / "sphinxsrc"
    sphinx_src.mkdir()
    project_root = tmp_path / "proj"
    project_root.mkdir()
    env = _build_multi_file_env(
        sphinx_src,
        {
            "index": "Index\n=====\n\n.. include:: fragment.rst\n",
            "fragment": "Included\n--------\n\nSee data.csv for details.\n",
        },
    )
    (sphinx_src / "data.csv").write_text("a,b\n", encoding="utf-8")
    doc = _document.Document(sphinx_src / "index.rst", project_root)

    violations = _sphinx.check_bare_filenames(env, "index", doc)

    assert len(violations) == 1
    assert violations[0].source == str(sphinx_src / "fragment.rst")


@pytest.mark.integration
def test_bare_filenames_ignores_self_mention(tmp_path: Path) -> None:
    env = _build_multi_file_env(
        tmp_path,
        {
            "a": "A\n=\n\nThis file, a.rst, describes itself.\n",
        },
    )
    doc = _document.Document(tmp_path / "a.rst")
    assert _sphinx.check_bare_filenames(env, "a", doc) == []


@pytest.mark.integration
def test_bare_filenames_ignores_unknown_filename(tmp_path: Path) -> None:
    env = _build_multi_file_env(
        tmp_path,
        {
            "a": "A\n=\n\nSee nonexistent.rst for details.\n",
        },
    )
    doc = _document.Document(tmp_path / "a.rst")
    assert _sphinx.check_bare_filenames(env, "a", doc) == []


@pytest.mark.integration
def test_bare_filenames_lists_multiple_candidates_when_ambiguous(
    tmp_path: Path,
) -> None:
    env = _build_multi_file_env(
        tmp_path,
        {
            "a": "A\n=\n\nSee guide.rst for details.\n",
            "sub1/guide": "Guide One\n=========\n",
            "sub2/guide": "Guide Two\n=========\n",
        },
    )
    doc = _document.Document(tmp_path / "a.rst")
    violations = _sphinx.check_bare_filenames(env, "a", doc)
    assert len(violations) == 1
    assert "sub1/guide" in violations[0].text
    assert "sub2/guide" in violations[0].text


@pytest.mark.integration
def test_bare_filenames_skips_when_too_many_candidates_share_basename(
    tmp_path: Path,
) -> None:
    """Real evidence: this Journal's own corpus has 1072 files named
    'Notes.rst' — a bare mention of that basename is not a specific,
    actionable reference candidate, so it must stay silent rather than
    dump an unusable wall of candidates."""
    files = {"a": "A\n=\n\nSee notes.rst for details.\n"}
    for i in range(10):
        files[f"day{i}/notes"] = f"Day {i}\n=====\n"
    env = _build_multi_file_env(tmp_path, files)
    doc = _document.Document(tmp_path / "a.rst")
    assert _sphinx.check_bare_filenames(env, "a", doc) == []


@pytest.mark.integration
@pytest.mark.parametrize(
    ("mention", "dotted_document", "targets"),
    [
        ("my.index.rst", False, []),
        ("my.index.rst", True, ["my.index"]),
        ("index.rst.bak", False, []),
        ("index.rst/backup", False, []),
        ("https://example.test/index.rst", False, []),
        (r"C:\index.rst", False, []),
    ],
)
def test_bare_filenames_match_whole_rst_tokens(
    tmp_path: Path, mention: str, dotted_document: bool, targets: list[str]
) -> None:
    files = {"reader": f"Reader\n======\n\nSee ``{mention}``.\n", "index": "Index\n=====\n"}
    if dotted_document:
        files["my.index"] = "Dotted\n======\n"
    env = _build_multi_file_env(tmp_path, files)

    findings = _sphinx.check_bare_filenames(env, "reader", _document.Document(tmp_path / "reader.rst"))

    assert [finding.text.split(" possible target(s): ")[1] for finding in findings] == [
        repr(target) for target in targets
    ]


@pytest.mark.integration
@pytest.mark.parametrize("alternatives", [0, 1, 5, 6])
def test_bare_filenames_apply_candidate_limit_after_self_exclusion(tmp_path: Path, alternatives: int) -> None:
    files = {"pages/topic": "Topic\n=====\n\nRead topic.rst.\n\nRead (topic.rst), too.\n"}
    for number in reversed(range(alternatives)):
        files[f"other{number}/topic"] = "Other\n=====\n"
    env = _build_multi_file_env(tmp_path, files)
    findings = _sphinx.check_bare_filenames(env, "pages/topic", _document.Document(tmp_path / "pages/topic.rst"))
    candidates = ", ".join(repr(f"other{number}/topic") for number in range(alternatives))

    assert [(finding.lineno, finding.text.split(" possible target(s): ")[1]) for finding in findings] == (
        [(4, candidates), (6, candidates)] if 1 <= alternatives <= 5 else []
    )


@pytest.mark.integration
@pytest.mark.parametrize(
    "mention",
    [
        "other-repo/index.rst",
        "/elsewhere/index.rst",
        "{outside}/index.rst",
        "excluded/index.rst",
        "links/index.rst",
        "other/topic.rst",
        "./reader.rst",
        "~/examples/index.rst",
        "sub/topic.rst",
    ],
)
def test_bare_filenames_reject_unproven_qualified_targets(tmp_path: Path, mention: str) -> None:
    source = tmp_path / "docs"
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "index.rst").write_text("Outside\n=======\n", encoding="utf-8")
    (source / "links").mkdir(parents=True)
    (source / "links/index.rst").symlink_to(outside / "index.rst")
    (source / "conf.py").write_text(
        "project = 'test'\nroot_doc = 'pages/reader'\n"
        "exclude_patterns = ['excluded/**', 'sub/topic.rst']\n"
        "source_suffix = {'.rst': 'restructuredtext', '.txt': 'restructuredtext'}\n",
        encoding="utf-8",
    )
    spelling = mention.format(outside=outside)
    for name in (
        "pages/reader.rst",
        "other/reader.rst",
        "index.rst",
        "excluded/index.rst",
        "other/topic.rst",
        "pages/other/topic.rst",
        "sub/topic.rst",
        "sub/topic.txt",
        "~/examples/index.rst",
    ):
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        body = f"\nSee ``{spelling}``.\n" if name == "pages/reader.rst" else ""
        path.write_text(f"Title\n=====\n{body}", encoding="utf-8")
    env, _warnings = _sphinx._build_sphinx_env(source, tmp_path / "build")
    doc = _document.Document(source / "pages/reader.rst", tmp_path)

    assert "links/index" in env.found_docs
    assert "excluded/index" not in env.found_docs
    assert Path(env.doc2path("sub/topic")) == source / "sub/topic.txt"
    assert _sphinx.check_bare_filenames(env, "pages/reader", doc) == []


@pytest.mark.integration
def test_bare_filenames_file_role_suppresses_documents_and_assets(tmp_path: Path) -> None:
    (tmp_path / "sample.txt").write_text("sample\n", encoding="utf-8")
    env = _build_multi_file_env(
        tmp_path,
        {
            "reader": (
                "Reader\n======\n\n"
                "Edit :file:`index.rst`, :file:`sub/topic.rst`, "
                ":file:`~/examples/index.rst` or :file:`sample.txt`.\n\n"
                "Read index.rst.\n\nRead sub/topic.rst.\n\nRead sample.txt before continuing.\n"
            ),
            "index": "Index\n=====\n",
            "sub/topic": "Topic\n=====\n",
        },
    )
    findings = _sphinx.check_bare_filenames(env, "reader", _document.Document(tmp_path / "reader.rst", tmp_path))

    assert [(finding.lineno, finding.code) for finding in findings] == [
        (6, "reference.bare-filename"),
        (8, "reference.bare-filename"),
        (10, "reference.plain-local-asset"),
    ]


@pytest.mark.integration
@pytest.mark.parametrize("base", ["source", "project", "absolute", "include", "include-absolute", "same-destination"])
def test_bare_filenames_resolve_a_qualified_document_exactly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, base: str
) -> None:
    source = tmp_path / "docs"
    (source / "fragments").mkdir(parents=True)
    included = base in {"include", "include-absolute"}
    root = "reader" if base == "same-destination" else "pages/reader"
    target = "fragments/topic" if included else "sub/topic"
    mention = {
        "project": "docs/sub/topic.rst",
        "absolute": str(source / "sub/topic.rst"),
    }.get(base, "./topic.rst" if included else "sub/topic.rst")
    body = f"See {mention}.\n"
    fragment = source / "fragments/note.inc"
    if included:
        fragment.write_text(f"Introduction.\n\n{body}", encoding="utf-8")
        body = ".. include:: ../fragments/note.inc\n"
        # Docutils writes a relative source only with a common top-level directory.
        invocation = tmp_path / "invocation"
        invocation.mkdir()
        monkeypatch.chdir(invocation if base == "include" else tmp_path.anchor)
    env = _build_multi_file_env(
        source,
        {root: f"Reader\n======\n\n{body}", target: "Topic\n=====\n", "other/topic": "Other\n=====\n"},
    )
    if included:
        recorded = "../docs/fragments/note.inc" if base == "include" else str(fragment)
        assert any(node.source == recorded for node in env.get_doctree(root).findall())
    findings = _sphinx.check_bare_filenames(env, root, _document.Document(source / f"{root}.rst", tmp_path))

    location = ("docs/fragments/note.inc", 3) if included else (None, 4)
    assert [(finding.source, finding.lineno, finding.location_exact) for finding in findings] == [(*location, True)]
    assert findings[0].text == (
        f"{mention} mentioned as plain text — did you mean a :doc:/:ref: cross-reference? possible target(s): {target!r}"
    )


@pytest.mark.integration
def test_cli_qualified_filename_findings_keep_the_verified_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(_helpers, "PROJECT_ROOT", tmp_path)
    docs = tmp_path / "docs"
    (docs / "fragments").mkdir(parents=True)
    (docs / "conf.py").write_text("project = 'test'\nroot_doc = 'reader'\n", encoding="utf-8")
    (docs / "reader.rst").write_text(
        "########\nReader\n########\n\n"
        "Read index.rst.\n\n"
        ".. include:: fragments/note.inc\n\n"
        ".. include:: fragments/note.inc\n\n"
        "Read sample.txt and then index.rst.\n\n"
        "Read :doc:`fragments/topic.rst <fragments/topic>` or this example::\n\n"
        "   fragments/topic.rst\n\n"
        ".. toctree::\n\n   index\n   fragments/topic\n",
        encoding="utf-8",
    )
    (docs / "index.rst").write_text("#######\nIndex\n#######\n", encoding="utf-8")
    (docs / "fragments/topic.rst").write_text("#######\nTopic\n#######\n", encoding="utf-8")
    (docs / "fragments/note.inc").write_text("Introduction.\n\nRead ./topic.rst.\n", encoding="utf-8")
    (docs / "sample.txt").write_text("sample\n", encoding="utf-8")
    command = ["check_rst", "--no-config", "--sphinx-src", "docs", "--build-dir", "build", "check"]

    def run(*options: str) -> str:
        monkeypatch.setattr(sys, "argv", [*command, *options, "docs/reader.rst"])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        return capsys.readouterr().out

    text = run()
    data = json.loads(run("--format=json"))
    assert data["schema_version"] == 1
    rows = data["files"][0]["findings"]
    assert [(row["source"], row["lineno"], row["code"]) for row in rows] == [
        (None, 5, "reference.bare-filename"),
        ("docs/fragments/note.inc", 3, "reference.bare-filename"),
        (None, 11, "reference.bare-filename"),
        (None, 11, "reference.plain-local-asset"),
    ]
    assert all(row["severity"] == "WARNING" and row["location_exact"] and not row["fixable"] for row in rows)
    messages = [row["text"] for row in rows]
    assert messages == [
        "index.rst mentioned as plain text — did you mean a :doc:/:ref: cross-reference? possible target(s): 'index'",
        "./topic.rst mentioned as plain text — did you mean a :doc:/:ref: cross-reference? "
        "possible target(s): 'fragments/topic'",
        "index.rst mentioned as plain text — did you mean a :doc:/:ref: cross-reference? possible target(s): 'index'",
        "sample.txt names a real local asset but is mentioned as plain text — "
        "use :download:, include/literalinclude, image/figure, or :file: when "
        "reader access is intentionally unnecessary; resolved target: 'docs/sample.txt'",
    ]
    assert [line for line in text.splitlines() if ": WARNING: " in line] == [
        f"{row['source'] or 'docs/reader.rst'}:{row['lineno']}: WARNING: {row['text']}" for row in rows
    ]


@pytest.fixture
def verified_context_filename_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> collections.Counter[str]:
    from sphinx.environment import BuildEnvironment

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(_helpers, "PROJECT_ROOT", tmp_path)
    docs = tmp_path / "docs"
    (docs / "fragments").mkdir(parents=True)
    (docs / "conf.py").write_text('project = "test"\n', encoding="utf-8")
    (docs / "index.rst").write_text(
        "#######\nIndex\n#######\n\nRead guide.rst.\n\n"
        ".. only:: html\n\n   HTML body.\n\n"
        ".. toctree::\n\n   guide\n   fragments/topic\n\n"
        ".. include:: fragments/note.inc\n",
        encoding="utf-8",
    )
    (docs / "guide.rst").write_text("#######\nGuide\n#######\n", encoding="utf-8")
    (docs / "fragments" / "topic.rst").write_text("#######\nTopic\n#######\n", encoding="utf-8")
    (docs / "fragments" / "note.inc").write_text(
        "**********\nFragment\n**********\n\n"
        "Read guide.rst.\n\nRead ./topic.rst.\n\n"
        ".. code-block:: text\n\n   Example.\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "check_rst",
            "--no-config",
            "--sphinx-src",
            "docs",
            "--build-dir",
            "build",
            "context",
            "Index",
            "docs/index.rst",
        ],
    )

    counts: collections.Counter[str] = collections.Counter()
    query_code = _reports._run_context_query.__code__
    bare_code = _sphinx.check_bare_filenames.__code__
    load_code = BuildEnvironment.get_doctree.__code__
    index_code = _composition.CompositionIndex.__init__.__code__
    shared_tree: docutils.nodes.document | None = None
    shared_index: _composition.CompositionIndex | None = None
    snapshots: list[tuple[str, tuple[_types.SourceProvenance | None, ...]]] = []
    memo_sizes: list[int] = []
    findings: list[_types.Finding] = []

    def snapshot() -> None:
        assert shared_tree is not None
        assert shared_index is not None
        provenance = tuple(shared_index.provenance(node) for node in shared_tree.findall())
        snapshots.append((shared_tree.pformat(), provenance))
        memo_sizes.append(len(shared_index._source_lines))

    def observe(frame: types.FrameType, event: str, argument: object) -> None:
        nonlocal shared_tree, shared_index
        parent = frame.f_back
        if parent is None or event not in {"call", "return"}:
            return
        caller = parent.f_code
        # Count only the reader's initial parser-effective preparation and
        # the filename check, leaving title proof and relationship loads out.
        if event == "call" and caller in (query_code, bare_code):
            if frame.f_code is load_code and frame.f_locals["docname"] == "index":
                counts["get_doctree"] += 1
            elif frame.f_code is index_code:
                counts["CompositionIndex"] += 1
        if frame.f_code is index_code and caller is query_code and event == "return":
            shared_tree = cast("docutils.nodes.document", frame.f_locals["doctree"])
            shared_index = cast("_composition.CompositionIndex", frame.f_locals["self"])
            snapshot()
        elif frame.f_code is bare_code and caller is query_code:
            snapshot()
            if event == "return":
                findings.extend(cast("list[_types.Finding]", argument))

    previous_profile = sys.getprofile()
    sys.setprofile(observe)
    try:
        with pytest.raises(SystemExit) as exc:
            cli.main()
    finally:
        sys.setprofile(previous_profile)
    snapshot()

    assert exc.value.code == 0
    assert len(snapshots) == 4
    assert all(state == snapshots[0] for state in snapshots[1:])
    assert memo_sizes[0] == 0 < memo_sizes[1] == memo_sizes[2] == memo_sizes[3]
    assert [(finding.source, finding.code, finding.fixable) for finding in findings] == [
        (None, "reference.bare-filename", False),
        ("docs/fragments/note.inc", "reference.bare-filename", False),
        ("docs/fragments/note.inc", "reference.bare-filename", False),
    ]
    bare = "5: WARNING: guide.rst mentioned as plain text — did you mean a :doc:/:ref: cross-reference? "
    bare += "possible target(s): 'guide'"
    qualified = (
        "7: WARNING: ./topic.rst mentioned as plain text — did you mean a :doc:/:ref: cross-reference? "
        "possible target(s): 'fragments/topic'"
    )
    assert [str(finding) for finding in findings] == [bare, bare, qualified]
    output = capsys.readouterr()
    assert [line for line in output.out.splitlines() if ": WARNING: " in line] == [f"  {bare}"]
    assert output.err == ""
    return counts


@pytest.mark.integration
@pytest.mark.parametrize("operation", ["get_doctree", "CompositionIndex"])
def test_verified_context_bare_filename_check_reuses_parser_effective_inputs(
    verified_context_filename_work: collections.Counter[str], operation: str
) -> None:
    assert verified_context_filename_work[operation] == 1


@pytest.mark.unit
def test_bare_filenames_uses_document_without_sphinx_doctree_loader(tmp_path: Path) -> None:
    path = tmp_path / "index.rst"
    path.write_text("#######\nIndex\n#######\n\nRead guide.rst.\n", encoding="utf-8")
    doc = _document.Document(path, tmp_path)
    env = cast("sphinx.environment.BuildEnvironment", types.SimpleNamespace(found_docs={"index", "guide"}))

    assert _sphinx.check_bare_filenames(env, "index", doc) == [
        _types.Finding(
            5,
            _types.Severity.WARNING,
            "guide.rst mentioned as plain text — did you mean a :doc:/:ref: cross-reference? possible target(s): 'guide'",
            code=_types.FindingCode.REFERENCE_BARE_FILENAME,
        )
    ]


@pytest.mark.integration
def test_bare_filenames_skips_literal_block_content(tmp_path: Path) -> None:
    env = _build_multi_file_env(
        tmp_path,
        {
            "a": "A\n=\n\n::\n\n    See guide.rst for details.\n",
            "guide": "Guide\n=====\n",
        },
    )
    doc = _document.Document(tmp_path / "a.rst")
    assert _sphinx.check_bare_filenames(env, "a", doc) == []


@pytest.mark.integration
def test_bare_filenames_flags_mention_inside_inline_literal(tmp_path: Path) -> None:
    """The real downstream-project evidence's own shape: a filename wrapped in double
    backticks as the author's own emphasis, not code output."""
    env = _build_multi_file_env(
        tmp_path,
        {
            "a": "A\n=\n\nDocumented in ``guide.rst`` under Section One.\n",
            "guide": "Guide\n=====\n",
        },
    )
    doc = _document.Document(tmp_path / "a.rst")
    assert len(_sphinx.check_bare_filenames(env, "a", doc)) == 1


@pytest.mark.integration
@pytest.mark.parametrize(
    "reference",
    [
        ":doc:`guide.rst <guide>`",
        "`guide.rst <https://example.com/guide.rst>`_",
    ],
)
def test_bare_filenames_ignores_already_linked_filename_labels(tmp_path: Path, reference: str) -> None:
    env = _build_multi_file_env(
        tmp_path,
        {
            "a": f"A\n=\n\nSee {reference} for details.\n",
            "guide": "Guide\n=====\n",
        },
    )
    doc = _document.Document(tmp_path / "a.rst")

    assert _sphinx.check_bare_filenames(env, "a", doc) == []


@pytest.mark.integration
def test_cli_bare_filenames_warning_shown(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (rst_repo / "conf.py").write_text('project = "test"\nextensions = []\nroot_doc = "a"\n', encoding="utf-8")
    (rst_repo / "a.rst").write_text("A\n=\n\nSee guide.rst for details.\n", encoding="utf-8")
    (rst_repo / "guide.rst").write_text("Guide\n=====\n", encoding="utf-8")
    monkeypatch.setattr(
        "sys.argv",
        [
            "check_rst.py",
            "--sphinx-src",
            str(rst_repo),
            "check",
            str(rst_repo / "a.rst"),
        ],
    )
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out
    assert "WARNING:" in out
    assert "guide" in out


@pytest.mark.integration
def test_cli_local_asset_warning_shown(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (rst_repo / "conf.py").write_text('project = "test"\nextensions = []\nroot_doc = "a"\n', encoding="utf-8")
    (rst_repo / "a.rst").write_text("A\n=\n\nRequired reading: ``plan.md``.\n", encoding="utf-8")
    (rst_repo / "plan.md").write_text("# Plan\n", encoding="utf-8")
    monkeypatch.setattr(
        "sys.argv",
        [
            "check_rst.py",
            "--sphinx-src",
            str(rst_repo),
            "check",
            str(rst_repo / "a.rst"),
        ],
    )

    with pytest.raises(SystemExit):
        cli.main()

    out = capsys.readouterr().out
    assert "WARNING: plan.md names a real local asset" in out
    assert "use :download:, include/literalinclude, image/figure, or :file:" in out


@pytest.mark.integration
def test_cli_json_bare_filenames_included(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (rst_repo / "conf.py").write_text('project = "test"\nextensions = []\nroot_doc = "a"\n', encoding="utf-8")
    (rst_repo / "a.rst").write_text("A\n=\n\nSee guide.rst for details.\n", encoding="utf-8")
    (rst_repo / "guide.rst").write_text("Guide\n=====\n", encoding="utf-8")
    monkeypatch.setattr(
        "sys.argv",
        [
            "check_rst.py",
            "--sphinx-src",
            str(rst_repo),
            "check",
            "--format=json",
            str(rst_repo / "a.rst"),
        ],
    )
    with pytest.raises(SystemExit):
        cli.main()
    data = json.loads(capsys.readouterr().out)
    findings = data["files"][0]["findings"]
    assert any(f["severity"] == "WARNING" and "guide" in f["text"] for f in findings)


@pytest.mark.integration
def test_sphinx_src_omitted_runs_heuristic_phase2_skips_phase3(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """No --sphinx-src at all: Phase 2 still runs, but in labeled heuristic
    mode (no real Sphinx env is built) — only Phase 3 (which has no
    heuristic equivalent) is actually skipped."""
    p = rst_repo / "test.rst"
    p.write_text(_GOOD_BLOCK, encoding="utf-8")

    monkeypatch.setattr("sys.argv", ["check_rst.py", "check", str(p)])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "Phase 2: Python Sphinx rules (heuristic — no --sphinx-src given" in out
    assert "Phase 3: Sphinx build — skipped (no --sphinx-src given)" in out


@pytest.mark.integration
def test_sphinx_src_missing_conf_py_errors_before_phase1(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """--sphinx-src DIR with no conf.py in DIR is a hard error, not a skip —
    and it happens before Phase 1 even starts."""
    p = rst_repo / "test.rst"
    p.write_text(_GOOD_BLOCK, encoding="utf-8")
    empty_dir = rst_repo / "not_sphinx"
    empty_dir.mkdir()

    monkeypatch.setattr("sys.argv", ["check_rst.py", "--sphinx-src", str(empty_dir), "check", str(p)])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert "no conf.py found" in out
    assert "Phase 1" not in out


@pytest.mark.integration
def test_sphinx_src_valid_dir_runs_phase2_and_phase3(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """--sphinx-src DIR with a real conf.py in DIR runs both Phase 2 and
    Phase 3, in that order."""
    p = rst_repo / "index.rst"
    p.write_text(_GOOD_BLOCK + "\n.. toctree::\n", encoding="utf-8")
    (rst_repo / "conf.py").write_text('project = "test"\nextensions = []\n', encoding="utf-8")

    monkeypatch.setattr("sys.argv", ["check_rst.py", "--sphinx-src", str(rst_repo), "check", str(p)])
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out
    assert "Phase 2: Python Sphinx rules" in out
    assert "Phase 3: Sphinx build integrity" in out
    assert "runtime: check_rst 0.7.7, Python " in out
    assert "Sphinx " in out
    assert "docutils " in out
    assert out.index("Phase 2: Python Sphinx rules") < out.index("Phase 3: Sphinx build integrity")


@pytest.mark.integration
def test_cli_invalid_sphinx_configuration_is_clean_error_not_traceback(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (rst_repo / "conf.py").write_text("this is not valid Python(\n", encoding="utf-8")
    document = rst_repo / "index.rst"
    document.write_text(_GOOD_BLOCK, encoding="utf-8")
    monkeypatch.setattr(
        "sys.argv",
        ["check_rst.py", "--sphinx-src", str(rst_repo), "check", str(document)],
    )

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert "Sphinx environment build failed" in out
    assert "ConfigError" in out
    assert "syntax error" in out
    assert "Traceback" not in out


@pytest.mark.integration
def test_outline_without_sphinx_src_shows_heuristic_headings_and_code_blocks(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """--outline with no --sphinx-src: the merged structure now prints
    during Phase 2 (heuristic mode), never Phase 1 — one place for
    --outline's output regardless of whether --sphinx-src is given."""
    p = rst_repo / "test.rst"
    p.write_text(
        "Chapter One\n===========\n\n.. code-block:: bash\n\n   echo hi\n",
        encoding="utf-8",
    )

    monkeypatch.setattr("sys.argv", ["check_rst.py", "outline", "--with-findings", str(p)])
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out

    phase1_block = out[out.index("Phase 1: RST rules") : out.index("Phase 2: Python Sphinx rules")]
    assert "Outline:" not in phase1_block

    phase2_block = out[out.index("Phase 2: Python Sphinx rules") : out.index("Phase 3:")]
    assert "Outline:" in phase2_block
    assert "levels: 1 '=u'" in phase2_block
    assert "1-6:=u Chapter One" in phase2_block
    assert "code-block" in phase2_block


@pytest.mark.integration
def test_outline_with_sphinx_src_merges_headings_and_code_blocks(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """--outline with --sphinx-src: headings and code-blocks appear together,
    sorted by line, in ONE block under Phase 2 — not split across phases."""
    p = rst_repo / "index.rst"
    p.write_text(
        "Chapter One\n===========\n\n.. code-block:: bash\n\n   echo hi\n",
        encoding="utf-8",
    )
    (rst_repo / "conf.py").write_text('project = "test"\nextensions = []\n', encoding="utf-8")

    monkeypatch.setattr(
        "sys.argv",
        [
            "check_rst.py",
            "--sphinx-src",
            str(rst_repo),
            "outline",
            "--with-findings",
            str(p),
        ],
    )
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out

    # Phase 1 must not print its own separate outline when --sphinx-src is given.
    phase1_block = out[out.index("Phase 1: RST rules") : out.index("Phase 2: Python Sphinx rules")]
    assert "Outline:" not in phase1_block

    phase2_block = out[out.index("Phase 2: Python Sphinx rules") : out.index("Phase 3:")]
    assert "Outline:" in phase2_block
    heading_idx = phase2_block.index("1-6:=u Chapter One")
    code_idx = phase2_block.index("code-block")
    assert heading_idx < code_idx  # heading (line 1) before code-block (line 4)


@pytest.mark.integration
def test_outline_with_sphinx_src_uses_sphinx_doctree_for_headings(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verified mode must derive sections, not only code blocks, from Sphinx.

    Bare docutils cannot parse ``only`` and drops its nested content.  The
    dummy Sphinx builder does parse ``.. only:: dummy`` and its nested
    section is therefore part of the verified structure promised by
    ``--outline``.
    """
    (rst_repo / "conf.py").write_text('project = "test"\nextensions = []\n', encoding="utf-8")
    p = rst_repo / "index.rst"
    p.write_text(
        textwrap.dedent("""\
            #######
            Title
            #######

            .. only:: dummy

               ********
               Nested
               ********

               Body.
            """),
        encoding="utf-8",
    )
    monkeypatch.setattr(_sphinx, "run_sphinx", lambda *_args: [])
    monkeypatch.setattr(
        "sys.argv",
        [
            "check_rst.py",
            "--sphinx-src",
            str(rst_repo),
            "outline",
            "--no-adornments",
            "--no-directives",
            str(p),
        ],
    )

    with pytest.raises(SystemExit):
        cli.main()

    out = capsys.readouterr().out
    assert "Title" in out
    assert "Nested" in out


@pytest.mark.integration
def test_verified_outline_attributes_included_heading_to_physical_source(
    tmp_path: Path,
) -> None:
    """An expanded include must not reuse the owner's lines or adornment.

    This is the prerequisite characterization for effective-document rules:
    the section participates in index's hierarchy, while its editable source
    remains fragment.rst line 4 and its adornment remains ``*``.
    """
    (tmp_path / "conf.py").write_text('project = "test"\nextensions = []\n', encoding="utf-8")
    index = tmp_path / "index.rst"
    index.write_text(
        "#####\nIndex\n#####\n\n.. include:: fragment.rst\n",
        encoding="utf-8",
    )
    (tmp_path / "fragment.rst").write_text(
        ".. provenance offset\n\nIncluded\n********\n\nBody.\n",
        encoding="utf-8",
    )

    env, _ = _sphinx._build_sphinx_env(tmp_path, tmp_path / "_build")
    document = _document.Document(index, tmp_path)
    entries = _document.build_outline(
        index,
        doc=document,
        doctree=env.get_doctree("index"),
        source_root=tmp_path,
    )

    included = next(entry for entry in entries if entry.title == "Included")
    assert (included.lineno, included.char, included.end) == (3, "*", 6)
    assert included.provenance == _types.SourceProvenance(
        source="fragment.rst",
        origin=_types.SourceOrigin.INCLUDE,
        include_chain=(
            _types.IncludeSite(
                source="index.rst",
                lineno=5,
                target="fragment.rst",
                mode="parsed",
            ),
        ),
    )


@pytest.mark.integration
def test_verified_include_entries_preserve_nested_clipped_chain(tmp_path: Path) -> None:
    """Nested includes retain every owner edge and correct start-line offsets."""
    (tmp_path / "conf.py").write_text('project = "test"\nextensions = []\n', encoding="utf-8")
    index = tmp_path / "index.rst"
    index.write_text(
        "#####\nIndex\n#####\n\n.. include:: parts/outer.rst\n   :start-line: 2\n",
        encoding="utf-8",
    )
    parts = tmp_path / "parts"
    parts.mkdir()
    (parts / "outer.rst").write_text(
        "discarded\ndiscarded too\n\nOuter\n*****\n\n.. include:: parts/inner.rst\n",
        encoding="utf-8",
    )
    (parts / "inner.rst").write_text("Inner\n=====\n", encoding="utf-8")

    env, _ = _sphinx._build_sphinx_env(tmp_path, tmp_path / "_build")
    document = _document.Document(index, tmp_path)
    tree = env.get_doctree("index")
    headings = _document.build_outline(index, doc=document, doctree=tree, source_root=tmp_path)
    includes = _sphinx.find_includes(env, "index", document, doctree=tree)

    assert [
        (entry.provenance.source if entry.provenance else None, entry.lineno, entry.target) for entry in includes
    ] == [
        (None, 5, "parts/outer.rst"),
        ("parts/outer.rst", 7, "parts/inner.rst"),
    ]
    inner = next(entry for entry in headings if entry.title == "Inner")
    assert inner.provenance is not None
    assert [site.target for site in inner.provenance.include_chain] == [
        "parts/outer.rst",
        "parts/inner.rst",
    ]
    assert next(entry for entry in headings if entry.title == "Outer").lineno == 4


@pytest.mark.integration
def test_toctree_inside_include_retains_include_provenance(tmp_path: Path) -> None:
    """Navigation composition nested in source composition keeps both edges."""
    (tmp_path / "conf.py").write_text('project = "test"\nextensions = []\n', encoding="utf-8")
    index = tmp_path / "index.rst"
    index.write_text("Index\n=====\n\n.. include:: navigation.rst\n", encoding="utf-8")
    (tmp_path / "navigation.rst").write_text(
        ".. toctree::\n   :maxdepth: 1\n\n   child\n",
        encoding="utf-8",
    )
    (tmp_path / "child.rst").write_text("Child\n=====\n", encoding="utf-8")

    env, _ = _sphinx._build_sphinx_env(tmp_path, tmp_path / "_build")
    clusters = _sphinx.find_toctrees(env, "index", _document.Document(index, tmp_path))

    container = clusters[0][0]
    assert isinstance(container, _types.ToctreeEntry)
    assert (container.lineno, container.end) == (1, 4)
    assert container.provenance is not None
    assert container.provenance.source == "navigation.rst"
    assert isinstance(clusters[0][1], _types.OutlineEntry)
    assert clusters[0][1].docname == "child"

    tree = env.get_doctree("index")
    headings = _document.build_outline(index, doctree=tree, source_root=tmp_path)
    includes = _sphinx.find_includes(env, "index", doctree=tree)
    local, include_clusters = _sphinx.partition_composed_entries([*headings, *includes])
    nested_includes, root_toctrees = _sphinx.nest_composed_clusters(include_clusters, clusters)
    combined = _sphinx._merge_toctree_clusters(local, [*nested_includes, *root_toctrees])
    assert [type(entry) for entry in combined] == [
        _types.OutlineEntry,
        _types.IncludeEntry,
        _types.ToctreeEntry,
        _types.OutlineEntry,
    ]


@pytest.mark.integration
@pytest.mark.parametrize(
    ("reverse_options", "expected_cycles"),
    [
        ("", [("part.rst", None), ("index.rst", "index.rst")]),
        (
            "   :start-after:\n",
            [("part.rst", None), ("index.rst", None), ("part.rst", "part.rst")],
        ),
    ],
)
def test_verified_include_cycle_distinguishes_absent_and_empty_clip(
    tmp_path: Path,
    reverse_options: str,
    expected_cycles: list[tuple[str, str | None]],
) -> None:
    """An explicit empty clip moves Docutils' cycle one include deeper."""
    (tmp_path / "conf.py").write_text('project = "test"\nextensions = []\n', encoding="utf-8")
    index = tmp_path / "index.rst"
    index.write_text("Index\n=====\n\n.. include:: part.rst\n", encoding="utf-8")
    (tmp_path / "part.rst").write_text(
        f".. include:: index.rst\n{reverse_options}",
        encoding="utf-8",
    )

    env, _ = _sphinx._build_sphinx_env(tmp_path, tmp_path / "_build")
    document = _document.Document(index, tmp_path)
    includes = _sphinx.find_includes(env, "index", document)

    assert [(entry.target, entry.cycle) for entry in includes] == expected_cycles
    assert includes[1].provenance is not None
    assert includes[1].provenance.source == "part.rst"


@pytest.mark.integration
def test_standard_include_cycle_uses_docutils_resolved_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reactive cycle detection must use Docutils' resolved source identity.

    ``<name>`` standard includes resolve below Docutils' standard include
    directory, not relative to the owning document.  The proactive estimate
    therefore cannot identify this cycle; only the post-failure state can.
    """
    standard_includes = tmp_path / "standard-includes"
    standard_includes.mkdir()
    monkeypatch.setattr(DocutilsInclude, "standard_include_path", str(standard_includes))
    index = tmp_path / "index.rst"
    index.write_text("Index\n=====\n\n.. include:: <cycle.rst>\n", encoding="utf-8")
    (standard_includes / "cycle.rst").write_text(
        ".. include:: <cycle.rst>\n",
        encoding="utf-8",
    )

    tree = _helpers._parse_rst(index, track_composition=True)
    includes = _document.find_includes(index, doctree=tree, source_root=tmp_path)

    assert len(includes) == 2
    assert includes[1].target == "<cycle.rst>"
    assert includes[1].resolved == "standard-includes/cycle.rst"
    assert includes[1].cycle == "standard-includes/cycle.rst"


@pytest.mark.integration
def test_missing_include_target_is_not_misreported_as_a_cycle(tmp_path: Path) -> None:
    """The reactive branch reads Docutils' own live clip_options/include_log
    instead of matching its diagnostic's wording — confirm it doesn't
    false-positive on some *other* DirectiveError a failed include raises
    (a missing target), only on a genuine circular inclusion."""
    (tmp_path / "conf.py").write_text('project = "test"\nextensions = []\n', encoding="utf-8")
    index = tmp_path / "index.rst"
    index.write_text("Index\n=====\n\n.. include:: nonexistent.rst\n", encoding="utf-8")

    env, warnings = _sphinx._build_sphinx_env(tmp_path, tmp_path / "_build")
    document = _document.Document(index, tmp_path)
    includes = _sphinx.find_includes(env, "index", document)

    assert "nonexistent.rst" in warnings
    assert len(includes) == 1
    assert includes[0].target == "nonexistent.rst"
    assert includes[0].cycle is None


@pytest.mark.integration
def test_include_cycle_identity_allows_disjoint_clip_of_active_source(tmp_path: Path) -> None:
    """Filename alone is not a cycle: Docutils keys the active edge by clipping too."""
    (tmp_path / "conf.py").write_text('project = "test"\nextensions = []\n', encoding="utf-8")
    index = tmp_path / "index.rst"
    index.write_text(
        "Index\n=====\n\nBody fragment.\n\n.. include:: index.rst\n   :start-line: 3\n   :end-line: 4\n",
        encoding="utf-8",
    )

    env, _ = _sphinx._build_sphinx_env(tmp_path, tmp_path / "_build")
    includes = _sphinx.find_includes(env, "index", _document.Document(index, tmp_path))

    assert len(includes) == 1
    assert includes[0].resolved == "index.rst"
    assert includes[0].cycle is None
    assert includes[0].site is not None
    assert includes[0].site.clip == (3, 4, None, None)


@pytest.mark.integration
def test_disjoint_self_include_restores_outer_provenance_after_clip(tmp_path: Path) -> None:
    """Leaving a nested self-clip must pop back to the outer include site."""
    (tmp_path / "conf.py").write_text('project = "test"\nextensions = []\n', encoding="utf-8")
    index = tmp_path / "index.rst"
    index.write_text("Index\n=====\n\n.. include:: fragment.rst\n", encoding="utf-8")
    fragment = tmp_path / "fragment.rst"
    fragment.write_text(
        "Fragment\n--------\n\nBefore.\n\nMARKERSTART\nClipped paragraph.\nMARKEREND\n\n"
        ".. include:: fragment.rst\n"
        "   :start-after: MARKERSTART\n"
        "   :end-before: MARKEREND\n\n"
        "Trailing\n~~~~~~~~\n",
        encoding="utf-8",
    )

    env, _ = _sphinx._build_sphinx_env(tmp_path, tmp_path / "_build")
    document = _document.Document(index, tmp_path)
    outline = _document.build_outline(
        index,
        doc=document,
        doctree=env.get_doctree("index"),
        source_root=tmp_path,
    )

    trailing = next(entry for entry in outline if entry.title == "Trailing")
    assert trailing.lineno == 14
    assert trailing.provenance is not None
    assert [site.target for site in trailing.provenance.include_chain] == ["fragment.rst"]


@pytest.mark.integration
@pytest.mark.parametrize(
    ("options", "mode"),
    [
        ("   :literal:\n", "literal"),
        ("   :code: python\n", "code:python"),
        ("   :parser: rst\n", "parser:Parser"),
    ],
)
def test_include_modes_are_explicit(tmp_path: Path, options: str, mode: str) -> None:
    """Literal, code, and custom-parser inclusion are not conflated."""
    (tmp_path / "conf.py").write_text('project = "test"\nextensions = []\n', encoding="utf-8")
    index = tmp_path / "index.rst"
    index.write_text(f"Index\n=====\n\n.. include:: payload.rst\n{options}", encoding="utf-8")
    (tmp_path / "payload.rst").write_text("Payload\n-------\n", encoding="utf-8")

    env, _ = _sphinx._build_sphinx_env(tmp_path, tmp_path / "_build")
    tree = env.get_doctree("index")
    include = _sphinx.find_includes(env, "index", _document.Document(index, tmp_path), doctree=tree)[0]

    assert include.mode == mode
    assert include.site is not None
    assert include.site.exact is True
    headings = _document.build_outline(index, doctree=tree, source_root=tmp_path)
    assert ("Payload" in [entry.title for entry in headings]) is options.startswith("   :parser:")


@pytest.mark.integration
def test_start_after_end_before_preserve_physical_heading_line(tmp_path: Path) -> None:
    """Text clipping maps logical parser lines back to the selected source span."""
    (tmp_path / "conf.py").write_text('project = "test"\nextensions = []\n', encoding="utf-8")
    index = tmp_path / "index.rst"
    index.write_text(
        "Index\n=====\n\n.. include:: fragment.rst\n   :start-after: BEGIN\n   :end-before: END\n",
        encoding="utf-8",
    )
    (tmp_path / "fragment.rst").write_text(
        "discarded\nBEGIN\nIncluded\n--------\nBody.\nEND\ndiscarded\n",
        encoding="utf-8",
    )

    env, _ = _sphinx._build_sphinx_env(tmp_path, tmp_path / "_build")
    tree = env.get_doctree("index")
    headings = _document.build_outline(index, doctree=tree, source_root=tmp_path)

    included = next(entry for entry in headings if entry.title == "Included")
    assert (included.lineno, included.end, included.char) == (3, 5, "-")
    assert included.provenance is not None
    assert included.provenance.exact is True


@pytest.mark.integration
def test_verified_conditionals_declare_parser_effective_resolution(tmp_path: Path) -> None:
    """Stored doctrees expose conditions without pretending they are resolved."""
    (tmp_path / "conf.py").write_text(
        'project = "test"\nextensions = ["sphinx.ext.ifconfig"]\nfeature = True\n',
        encoding="utf-8",
    )
    index = tmp_path / "index.rst"
    index.write_text(
        textwrap.dedent("""\
            Index
            =====

            .. only:: html

               HTML
               ----

            .. ifconfig:: feature

               Feature
               -------
            """),
        encoding="utf-8",
    )

    env, _ = _sphinx._build_sphinx_env(tmp_path, tmp_path / "_build")
    entries = _sphinx.find_conditionals(env, "index", _document.Document(index, tmp_path))

    assert [(entry.kind, entry.expression, entry.resolution) for entry in entries] == [
        ("only", "html", "builder-dependent"),
        ("ifconfig", "feature", "builder-dependent"),
    ]


@pytest.mark.integration
def test_verified_source_read_mutation_marks_root_coordinates_inexact(tmp_path: Path) -> None:
    """Extension-rewritten source must not masquerade as physical root lines."""
    (tmp_path / "conf.py").write_text(
        textwrap.dedent("""\
            project = "test"

            def rewrite(app, docname, source):
                source[0] = "Injected\\n========\\n\\n" + source[0]

            def setup(app):
                app.connect("source-read", rewrite)
            """),
        encoding="utf-8",
    )
    index = tmp_path / "index.rst"
    index.write_text("Physical\n--------\n", encoding="utf-8")

    env, _ = _sphinx._build_sphinx_env(tmp_path, tmp_path / "_build")
    entries = _document.build_outline(
        index,
        doc=_document.Document(index, tmp_path),
        doctree=env.get_doctree("index"),
        source_root=tmp_path,
        root_transformed=_sphinx._source_was_transformed(env, "index"),
    )

    assert entries[0].title == "Injected"
    assert entries[0].char == "?"
    assert entries[0].source_start == 0
    assert entries[0].provenance is not None
    assert entries[0].provenance.origin == _types.SourceOrigin.TRANSFORMED
    assert entries[0].provenance.exact is False


@pytest.mark.integration
def test_rst_prologue_heading_has_synthetic_provenance(tmp_path: Path) -> None:
    """Configured RST injection is structural but has no editable file range."""
    (tmp_path / "conf.py").write_text(
        'project = "test"\nrst_prolog = "Prologue\\n========"\n',
        encoding="utf-8",
    )
    index = tmp_path / "index.rst"
    index.write_text("Physical\n--------\n", encoding="utf-8")

    env, _ = _sphinx._build_sphinx_env(tmp_path, tmp_path / "_build")
    entries = _document.build_outline(
        index,
        doc=_document.Document(index, tmp_path),
        doctree=env.get_doctree("index"),
        source_root=tmp_path,
    )

    prologue = next(entry for entry in entries if entry.title == "Prologue")
    assert prologue.char == "?"
    assert prologue.source_start == 0
    assert prologue.provenance is not None
    assert prologue.provenance.source == "<rst_prologue>"
    assert prologue.provenance.origin == _types.SourceOrigin.RST_PROLOGUE


@pytest.mark.integration
def test_verified_include_read_mutation_marks_include_chain_inexact(tmp_path: Path) -> None:
    """An extension-mutated fragment remains visible but is not called physical."""
    (tmp_path / "conf.py").write_text(
        textwrap.dedent("""\
            project = "test"

            def rewrite(app, path, docname, source):
                source[0] = source[0].replace("Included", "Generated")

            def setup(app):
                app.connect("include-read", rewrite)
            """),
        encoding="utf-8",
    )
    index = tmp_path / "index.rst"
    index.write_text("#######\nIndex\n#######\n\n.. include:: fragment.rst\n", encoding="utf-8")
    (tmp_path / "fragment.rst").write_text("**********\nIncluded\n**********\n", encoding="utf-8")

    env, _ = _sphinx._build_sphinx_env(tmp_path, tmp_path / "_build")
    tree = env.get_doctree("index")
    entries = _document.build_outline(
        index,
        doc=_document.Document(index, tmp_path),
        doctree=tree,
        source_root=tmp_path,
    )

    generated = next(entry for entry in entries if entry.title == "Generated")
    assert generated.char == "?"
    assert generated.source_start == 0
    assert generated.provenance is not None
    assert generated.provenance.origin == _types.SourceOrigin.INCLUDE
    assert generated.provenance.exact is False


@pytest.mark.integration
def test_cli_verified_outline_and_json_expose_composition_controls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The provenance model is a public text and JSON contract, not hidden AST state."""
    (tmp_path / "conf.py").write_text('project = "test"\nextensions = []\n', encoding="utf-8")
    index = tmp_path / "index.rst"
    index.write_text("#######\nIndex\n#######\n\n.. include:: fragment.rst\n", encoding="utf-8")
    (tmp_path / "fragment.rst").write_text("**********\nIncluded\n**********\n", encoding="utf-8")
    monkeypatch.setattr(_sphinx, "run_sphinx", lambda *_args: [])
    monkeypatch.setattr(
        "sys.argv",
        [
            "check_rst.py",
            "--sphinx-src",
            str(tmp_path),
            "outline",
            "--verbose",
            "--with-findings",
            str(index),
        ],
    )

    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 0
    output = capsys.readouterr().out
    assert '5: include "fragment.rst" (parsed)' in output
    assert "fragment.rst:1-3:*o Included" in output
    assert "1 include" in output

    monkeypatch.setattr(
        "sys.argv",
        ["check_rst.py", "--sphinx-src", str(tmp_path), "check", "--format", "json", str(index)],
    )
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 0
    data = json.loads(capsys.readouterr().out)
    model = data["files"][0]
    assert model["structure_stage"] == "parser-effective"
    assert model["includes"][0]["resolved"] == "fragment.rst"
    included = next(entry for entry in model["outline"] if entry["title"] == "Included")
    assert included["source_start"] == 1
    assert included["lineno"] == 2
    assert included["provenance"]["source"] == "fragment.rst"


@pytest.mark.integration
def test_multiple_toctree_check_flags_same_child_twice_in_one_parent(
    tmp_path: Path,
) -> None:
    env = _build_multi_file_env(
        tmp_path,
        {
            "index": "Index\n=====\n\n.. toctree::\n\n   child\n   child\n",
            "child": "Child\n=====\n",
        },
    )

    findings = _sphinx.check_multiple_toctree_parents(env, [tmp_path / "index.rst"])

    assert len(findings) == 1
    assert findings[0].severity == "WARNING"
    assert findings[0].lineno == 4
    assert "child" in findings[0].text
    assert "index" in findings[0].text


@pytest.mark.integration
def test_multiple_toctree_check_flags_child_under_distinct_parents(
    tmp_path: Path,
) -> None:
    env = _build_multi_file_env(
        tmp_path,
        {
            "index": "Index\n=====\n",
            "parent-a": "Parent A\n========\n\n.. toctree::\n\n   child\n",
            "parent-b": "Parent B\n========\n\n.. toctree::\n\n   child\n",
            "child": "Child\n=====\n",
        },
    )

    findings = _sphinx.check_multiple_toctree_parents(env, [tmp_path / "parent-a.rst", tmp_path / "child.rst"])

    assert len(findings) == 2
    assert {f.severity for f in findings} == {"WARNING"}
    assert all("parent-a" in f.text and "parent-b" in f.text for f in findings)


@pytest.mark.integration
def test_multiple_toctree_check_single_reference_is_clean(tmp_path: Path) -> None:
    env = _build_multi_file_env(
        tmp_path,
        {
            "index": "Index\n=====\n\n.. toctree::\n\n   child\n",
            "child": "Child\n=====\n",
        },
    )

    assert _sphinx.check_multiple_toctree_parents(env, [tmp_path / "index.rst", tmp_path / "child.rst"]) == []


@pytest.mark.integration
def test_cli_selected_toctree_parent_surfaces_child_anchored_anomaly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The selected parent must surface a concern Sphinx anchors to its child."""
    (tmp_path / "conf.py").write_text(
        'project = "test"\nextensions = []\nroot_doc = "index"\n',
        encoding="utf-8",
    )
    parent = tmp_path / "index.rst"
    parent.write_text(
        "#######\nIndex\n#######\n\n.. toctree::\n\n   child\n   child\n",
        encoding="utf-8",
    )
    (tmp_path / "child.rst").write_text("#######\nChild\n#######\n", encoding="utf-8")
    monkeypatch.setattr(_sphinx, "run_sphinx", lambda *_args: [])
    monkeypatch.setattr(
        "sys.argv",
        [
            "check_rst.py",
            "--sphinx-src",
            str(tmp_path),
            "check",
            "--quiet",
            str(parent),
        ],
    )

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert f"{parent}:5: WARNING:" in out
    assert "child" in out


@pytest.mark.integration
def test_multiple_toctree_check_survives_persistent_cache_rerun(tmp_path: Path) -> None:
    (tmp_path / "conf.py").write_text('project = "test"\nextensions = []\n', encoding="utf-8")
    parent = tmp_path / "index.rst"
    parent.write_text("Index\n=====\n\n.. toctree::\n\n   child\n   child\n", encoding="utf-8")
    (tmp_path / "child.rst").write_text("Child\n=====\n", encoding="utf-8")
    build_dir = tmp_path / "_build"

    _sphinx._build_sphinx_env(tmp_path, build_dir, files=[parent])
    env, _warnings = _sphinx._build_sphinx_env(tmp_path, build_dir, files=[parent])

    findings = _sphinx.check_multiple_toctree_parents(env, [parent])
    assert len(findings) == 1


@pytest.mark.integration
def test_toctree_child_doctree_is_fetched_only_once_per_encounter(
    rst_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Found by code review: _expand_one_toctree fetched a child
    document's doctree once (to build its own outline entries via
    build_outline) and then a SECOND time, redundantly, inside
    _expand_toctrees's own recursive scan for that same child's toctree
    directives -- for every included child, leaf or not, since
    env.get_doctree() unpickles a fresh document object from disk on
    every single call (BuildEnvironment keeps no doctree cache of its
    own) rather than reusing the one _expand_one_toctree already has in
    hand.
    """
    (rst_repo / "conf.py").write_text('project = "test"\nextensions = []\n', encoding="utf-8")
    parent = rst_repo / "index.rst"
    parent.write_text("Index\n=====\n\n.. toctree::\n\n   child\n", encoding="utf-8")
    (rst_repo / "child.rst").write_text("Child\n=====\n", encoding="utf-8")

    env, _warnings = _sphinx._build_sphinx_env(rst_repo, rst_repo / "_build", files=[parent])

    calls: collections.Counter[str] = collections.Counter()
    real_get_doctree = env.get_doctree

    def counting_get_doctree(docname: str) -> docutils.nodes.document:
        calls[docname] += 1
        doctree: docutils.nodes.document = real_get_doctree(docname)
        return doctree

    monkeypatch.setattr(env, "get_doctree", counting_get_doctree)

    _sphinx.find_toctrees(env, "index")

    assert calls["child"] == 1, f"child.rst's doctree was fetched {calls['child']} time(s), expected exactly 1"


@pytest.mark.integration
def test_toctree_recurses_into_included_documents(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A single-level toctree pulls in each target's own headings, depth
    offset by the toctree container's own depth (Index=1, Section A=2,
    so sub1's own top heading — locally depth 1 — lands at 2+1=3)."""
    (rst_repo / "conf.py").write_text('project = "test"\nextensions = []\n', encoding="utf-8")
    (rst_repo / "index.rst").write_text(
        textwrap.dedent("""\
            Index
            =====

            Section A
            ---------

            .. toctree::
               :maxdepth: 2

               sub1
               sub2
            """),
        encoding="utf-8",
    )
    (rst_repo / "sub1.rst").write_text("Sub One\n=======\n\nSub One Child\n-------------\n", encoding="utf-8")
    (rst_repo / "sub2.rst").write_text("Sub Two\n=======\n", encoding="utf-8")

    monkeypatch.setattr(
        "sys.argv",
        [
            "check_rst.py",
            "--sphinx-src",
            str(rst_repo),
            "outline",
            str(rst_repo / "index.rst"),
        ],
    )
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out

    assert "toctree (2 entries, maxdepth=2)" in out
    assert "sub1:1-5:=u Sub One" in out
    assert "sub1:4-5:-u Sub One Child" in out
    assert "sub2:1-2:=u Sub Two" in out
    # Depth math: sub1's own local depth-1 title lands one level deeper
    # than the toctree container that pulled it in (10-space indent),
    # its own local depth-2 child one level deeper still.
    assert "          7-11: toctree (2 entries, maxdepth=2)" in out
    assert "              sub1:1-5:=u Sub One" in out
    assert "                  sub1:4-5:-u Sub One Child" in out


@pytest.mark.integration
def test_toctree_recurses_across_multiple_levels(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A nested toctree (sub1 -> subsub1) is followed recursively, not
    only one level deep — --outline-depth is the only bound, never a
    per-toctree :maxdepth:."""
    (rst_repo / "conf.py").write_text('project = "test"\nextensions = []\n', encoding="utf-8")
    (rst_repo / "index.rst").write_text("Index\n=====\n\n.. toctree::\n\n   sub1\n", encoding="utf-8")
    (rst_repo / "sub1.rst").write_text("Sub One\n=======\n\n.. toctree::\n\n   subsub1\n", encoding="utf-8")
    (rst_repo / "subsub1.rst").write_text("Sub Sub One\n===========\n", encoding="utf-8")

    monkeypatch.setattr(
        "sys.argv",
        [
            "check_rst.py",
            "--sphinx-src",
            str(rst_repo),
            "outline",
            str(rst_repo / "index.rst"),
        ],
    )
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out

    assert "sub1:1-6:=u Sub One" in out
    assert "subsub1:1-2:=u Sub Sub One" in out
    # Provenance belongs only to entries pulled from another document:
    # the root container is local to index.rst and stays bare, while the
    # nested container must be self-identifying when read as one line.
    assert "index:4-6: toctree" not in out
    assert "sub1:4-6: toctree (1 entry, maxdepth=unlimited)" in out
    # subsub1 must appear strictly after sub1's own toctree line, nested
    # one level deeper than sub1's own heading.
    assert out.index("sub1:1-6:=u Sub One") < out.index("subsub1:1-2:=u Sub Sub One")


@pytest.mark.integration
def test_toctree_cycle_is_reported_and_does_not_hang(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """index -> a -> b -> index: the revisit of 'index' stops that branch
    with a visible marker instead of recursing forever."""
    (rst_repo / "conf.py").write_text('project = "test"\nextensions = []\n', encoding="utf-8")
    (rst_repo / "index.rst").write_text("Index\n=====\n\n.. toctree::\n\n   a\n", encoding="utf-8")
    (rst_repo / "a.rst").write_text("Doc A\n=====\n\n.. toctree::\n\n   b\n", encoding="utf-8")
    (rst_repo / "b.rst").write_text("Doc B\n=====\n\n.. toctree::\n\n   index\n", encoding="utf-8")

    monkeypatch.setattr(
        "sys.argv",
        [
            "check_rst.py",
            "--sphinx-src",
            str(rst_repo),
            "outline",
            str(rst_repo / "index.rst"),
        ],
    )
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out

    assert "a:1-6:=u Doc A" in out
    assert "b:1-6:=u Doc B" in out
    assert "toctree cycle" in out
    assert "b:4: toctree cycle" in out
    assert "'index' is already an ancestor" in out


@pytest.mark.integration
def test_toctree_diamond_shows_heading_again_without_reexpanding(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A document reachable via two different toctrees (a->b and index->b,
    non-cyclic) gets its heading twice, but its own nested toctree is only
    walked once — the second occurrence shows no nested toctree line."""
    (rst_repo / "conf.py").write_text('project = "test"\nextensions = []\n', encoding="utf-8")
    (rst_repo / "index.rst").write_text("Index\n=====\n\n.. toctree::\n\n   a\n   b\n", encoding="utf-8")
    (rst_repo / "a.rst").write_text("Doc A\n=====\n\n.. toctree::\n\n   b\n", encoding="utf-8")
    (rst_repo / "b.rst").write_text("Doc B\n=====\n\nBody of B.\n", encoding="utf-8")

    monkeypatch.setattr(
        "sys.argv",
        [
            "check_rst.py",
            "--sphinx-src",
            str(rst_repo),
            "outline",
            str(rst_repo / "index.rst"),
        ],
    )
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out

    assert out.count("b:1-4:=u Doc B") == 2


@pytest.mark.integration
def test_toctree_sections_only_hides_container_keeps_cross_file_headings(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """--sections-only hides the toctree CONTAINER marker (a leaf) but
    keeps the cross-file headings it pulled in (real sections)."""
    (rst_repo / "conf.py").write_text('project = "test"\nextensions = []\n', encoding="utf-8")
    (rst_repo / "index.rst").write_text("Index\n=====\n\n.. toctree::\n\n   sub1\n", encoding="utf-8")
    (rst_repo / "sub1.rst").write_text("Sub One\n=======\n", encoding="utf-8")

    monkeypatch.setattr(
        "sys.argv",
        [
            "check_rst.py",
            "--sphinx-src",
            str(rst_repo),
            "outline",
            "--sections-only",
            str(rst_repo / "index.rst"),
        ],
    )
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out

    assert "toctree (" not in out
    assert "sub1:1-2:=u Sub One" in out


@pytest.mark.integration
def test_toctree_outline_depth_bounds_across_file_boundary(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """--outline-depth applies uniformly to depth, including nested
    documents pulled in via toctree — not just this file's own headings."""
    (rst_repo / "conf.py").write_text('project = "test"\nextensions = []\n', encoding="utf-8")
    (rst_repo / "index.rst").write_text("Index\n=====\n\n.. toctree::\n\n   sub1\n", encoding="utf-8")
    (rst_repo / "sub1.rst").write_text("Sub One\n=======\n\nSub One Child\n-------------\n", encoding="utf-8")

    monkeypatch.setattr(
        "sys.argv",
        [
            "check_rst.py",
            "--sphinx-src",
            str(rst_repo),
            "outline",
            "--outline-depth",
            "2",
            str(rst_repo / "index.rst"),
        ],
    )
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out

    # The toctree container itself is shallow enough to stay visible, but
    # sub1's own title AND its own child heading both land deeper than
    # --outline-depth 2 once offset by the container's depth — hidden on
    # both sides of the file boundary, uniformly, not just locally.
    assert "toctree (1 entry, maxdepth=unlimited)" in out
    assert "Sub One" not in out
    assert "2 deeper entries hidden — --outline-depth 2" in out


@pytest.mark.integration
def test_no_toctree_flag_suppresses_recursion(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """--no-toctree opts out of toctree recursion entirely."""
    (rst_repo / "conf.py").write_text('project = "test"\nextensions = []\n', encoding="utf-8")
    (rst_repo / "index.rst").write_text("Index\n=====\n\n.. toctree::\n\n   sub1\n", encoding="utf-8")
    (rst_repo / "sub1.rst").write_text("Sub One\n=======\n", encoding="utf-8")

    monkeypatch.setattr(
        "sys.argv",
        [
            "check_rst.py",
            "--sphinx-src",
            str(rst_repo),
            "outline",
            "--no-toctree",
            str(rst_repo / "index.rst"),
        ],
    )
    with pytest.raises(SystemExit):
        cli.main()
    # Search only the Outline: section's own body, not the whole capture —
    # pytest's own tmp_path for THIS test's name literally contains
    # "no_toctree", which would false-positive a bare substring check
    # against the full output (which echoes the checked file's path).
    out = capsys.readouterr().out
    outline_body = out[out.index("levels:") :]

    assert "toctree" not in outline_body
    assert "Sub One" not in outline_body


@pytest.mark.integration
def test_toctree_json_shape_includes_toctrees_and_cross_file_ids(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """--json reports local and foreign toctree-container provenance and
    merges cross-file headings into "outline" with their OWN document's
    id — never the requesting file's id."""
    (rst_repo / "conf.py").write_text('project = "test"\nextensions = []\n', encoding="utf-8")
    (rst_repo / "index.rst").write_text("Index\n=====\n\n.. toctree::\n\n   sub1\n", encoding="utf-8")
    (rst_repo / "sub1.rst").write_text("Sub One\n=======\n\n.. toctree::\n\n   subsub1\n", encoding="utf-8")
    (rst_repo / "subsub1.rst").write_text("Sub Sub One\n===========\n", encoding="utf-8")

    monkeypatch.setattr(
        "sys.argv",
        [
            "check_rst.py",
            "--sphinx-src",
            str(rst_repo),
            "check",
            "--format=json",
            str(rst_repo / "index.rst"),
        ],
    )
    with pytest.raises(SystemExit):
        cli.main()
    data = json.loads(capsys.readouterr().out)
    file_record = data["files"][0]

    assert len(file_record["toctrees"]) == 2
    assert file_record["toctrees"][0]["item_count"] == 1
    assert [entry["docname"] for entry in file_record["toctrees"]] == [None, "sub1"]
    ids = {e["id"] for e in file_record["outline"]}
    assert "sub1:Sub One" in ids
    assert "subsub1:Sub Sub One" in ids
    assert "index:Index" in ids


@pytest.mark.integration
def test_toctree_invisible_without_sphinx_src(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Heuristic mode (no --sphinx-src) never recurses: toctree is not
    even a recognized directive to bare docutils."""
    (rst_repo / "sub1.rst").write_text("Sub One\n=======\n", encoding="utf-8")
    p = rst_repo / "index.rst"
    p.write_text("Index\n=====\n\n.. toctree::\n\n   sub1\n", encoding="utf-8")

    monkeypatch.setattr("sys.argv", ["check_rst.py", "outline", str(p)])
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out

    assert "sub1:" not in out
    assert "Sub One" not in out
