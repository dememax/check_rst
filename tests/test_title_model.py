# Copyright (C) 2026 Maxime P. DEMENTYEV
# SPDX-License-Identifier: GPL-3.0-only
# Title-model contract: mutation fidelity, topology safety, idempotence — check_rst project
"""The parser-free title model that check, fix and diff share.

Every case runs through the same CLI paths an author uses, in each selection
scope: an explicit file (whole-file), bare (changed Git hunks), and
``--git-scope``.  Three properties are asserted separately:

* mutation fidelity — a refusal is reported by ``check`` as a non-fixable
  ERROR, and no finding in that file claims a fix that ``fix`` will not make;
* topology safety — a refused file keeps its bytes, and an accepted fix
  keeps the section tree Docutils reads, or produces the tree a title-block
  placeholder declares;
* idempotence — after an accepted fix, ``check`` is clean and a second fix
  changes nothing.

The section-tree oracle is Docutils itself, never check_rst's own outline.
"""

from __future__ import annotations

import dataclasses
import difflib
import json
import textwrap
from typing import TYPE_CHECKING, Any
from unittest import mock

import docutils.core
import docutils.nodes
import docutils.parsers.rst.states
import pytest
from _support import _git

from check_rst import cli
from check_rst.cli import _formatting

if TYPE_CHECKING:
    from pathlib import Path

SCOPES = ("explicit", "bare", "git-scope")


@dataclasses.dataclass(frozen=True, slots=True)
class Case:
    """One title-model scenario: a committed base and the author's edit."""

    name: str
    base: str | None
    edited: str
    refusal: str | None
    tree: tuple[tuple[int, str], ...] = ()


type _ObservedTitle = tuple[str, str, bool]


@dataclasses.dataclass(frozen=True, slots=True)
class OverlineTransitionCase:
    """One Docutils ``Body``/``Line`` overline transition boundary."""

    name: str
    body: str
    titles: tuple[_ObservedTitle, ...]
    unchanged: bool = False
    construct_overline: bool = False


@dataclasses.dataclass(frozen=True, slots=True)
class UnderlineTransitionCase:
    """One Docutils ``Body``/``Text`` underline transition boundary."""

    name: str
    body: str
    titles: tuple[_ObservedTitle, ...]
    has_underline_finding: bool | None = None
    fixed_body: tuple[str, str] | None = None
    unchanged: bool = False
    refusal: bool = False


def _scope_args(scope: str) -> list[str]:
    if scope == "explicit":
        return ["doc.rst"]
    if scope == "git-scope":
        return ["--git-scope", "doc.rst"]
    return []


def _tree(text: str) -> tuple[tuple[int, str], ...]:
    """Return Docutils' own (depth, title) section tree for *text*."""
    document = docutils.core.publish_doctree(
        text,
        settings_overrides={"report_level": 5, "halt_level": 5, "doctitle_xform": False},
    )
    found: list[tuple[int, str]] = []

    def walk(node: docutils.nodes.Element, depth: int) -> None:
        for child in node.children:
            if isinstance(child, docutils.nodes.section):
                title = child.next_node(docutils.nodes.title)
                found.append((depth, title.astext() if title is not None else ""))
                walk(child, depth + 1)

    walk(document, 1)
    return tuple(found)


def _docutils_title_forms(text: str) -> tuple[_ObservedTitle, ...]:
    """Return successful Docutils titles as (name, character, overlined).

    Docutils passes the source style to ``RSTState.section`` as one character
    for an underline-only title and as a two-character tuple for an overlined
    title.  Instrument that call while retaining Docutils' own subsection
    validation and node construction, so the oracle observes form directly
    instead of inferring it from the surrounding source.
    """
    found: list[_ObservedTitle] = []

    def recording_section(
        state: docutils.parsers.rst.states.RSTState,
        title: str,
        source: str,
        style: str | tuple[str, str],
        lineno: int,
        messages: list[docutils.nodes.system_message],
    ) -> None:
        if state.check_subsection(source, style, lineno):
            if isinstance(style, tuple):
                found.append((title.strip(), style[0], True))
            else:
                found.append((title.strip(), style, False))
            state.new_subsection(title, lineno, messages)

    with mock.patch.object(docutils.parsers.rst.states.RSTState, "section", recording_section):
        docutils.core.publish_doctree(
            text,
            settings_overrides={"report_level": 5, "halt_level": 5, "doctitle_xform": False},
        )
    return tuple(found)


def _run(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str]:
    monkeypatch.setattr("sys.argv", ["check_rst.py", "--no-config", *argv])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    return int(exc.value.code or 0), capsys.readouterr().out


def _prepare(repo: Path, case: Case) -> Path:
    path = repo / "doc.rst"
    if case.base is not None:
        path.write_text(case.base, encoding="utf-8")
        _git(repo, "add", path.name)
        _git(repo, "commit", "-m", f"base for {case.name}")
    path.write_text(case.edited, encoding="utf-8")
    return path


def _json_findings(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], scope: str
) -> tuple[int, list[dict[str, Any]]]:
    code, out = _run(monkeypatch, capsys, "check", "--format=json", *_scope_args(scope))
    data = json.loads(out)
    return code, [finding for record in data["files"] for finding in record["findings"]]


def _diff_hunks(text: str) -> list[str]:
    """Return a unified diff's lines from its first hunk on, without headers."""
    lines = text.splitlines()
    first = next((index for index, line in enumerate(lines) if line.startswith("@@")), len(lines))
    # The CLI's own status lines follow the patch; keep only patch lines.
    return [line for line in lines[first:] if line[:1] in {" ", "+", "-", "@", "\\"} or not line]


def _changed_lines(before: str, after: str) -> set[int]:
    """Return the 1-based lines of *before* that the edit replaces, deletes or
    inserts next to."""
    matcher = difflib.SequenceMatcher(a=before.splitlines(), b=after.splitlines(), autojunk=False)
    changed: set[int] = set()
    for tag, i1, i2, _j1, _j2 in matcher.get_opcodes():
        if tag != "equal":
            changed.update(range(i1 + 1, max(i2, i1 + 1) + 1))
    return changed


def _assert_contract(
    repo: Path,
    case: Case,
    scope: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(repo)
    path = _prepare(repo, case)
    before = path.read_bytes()

    def mutate(*argv: str) -> tuple[int, str, bytes]:
        """Run one mutation path on a fresh copy of the edited fixture."""
        path.write_bytes(before)
        code, out = _run(monkeypatch, capsys, *argv, *_scope_args(scope))
        return code, out, path.read_bytes()

    check_exit, findings = _json_findings(monkeypatch, capsys, scope)
    diff_exit, diff_out = _run(monkeypatch, capsys, "diff", "--fast", *_scope_args(scope))
    fast_exit, fast_out, fast_bytes = mutate("fix", "--fast")
    full_exit, full_out, full_bytes = mutate("fix")

    if case.refusal is not None:
        refusals = [finding for finding in findings if finding["code"] == case.refusal]
        # Mutation fidelity: the refusal is visible under --skip-fixable, and
        # nothing else in the refused file claims a fix that fix will not make.
        assert refusals, findings
        assert all(f["severity"] == "ERROR" and not f["fixable"] for f in refusals)
        assert not [finding for finding in findings if finding["fixable"]], findings
        assert check_exit == 1
        # diff and both fix paths report the refusal instead of a guess.
        assert diff_exit == 1
        assert "@@" not in diff_out, diff_out
        assert "fix refused" in diff_out
        assert fast_exit == 1
        assert "fix refused" in fast_out, fast_out
        # Full fix and diff report the same explanation as their Phase 1
        # ERROR, without the fast paths' "fix refused" prefix.
        assert full_exit == 1
        assert refusals[0]["text"] in full_out, full_out
        path.write_bytes(before)
        full_diff_exit, full_diff_out = _run(monkeypatch, capsys, "diff", *_scope_args(scope))
        assert full_diff_exit == 1
        assert "@@" not in full_diff_out, full_diff_out
        assert refusals[0]["text"] in full_diff_out, full_diff_out
        # Topology safety: the refused file keeps its bytes on every path.
        assert fast_bytes == before
        assert full_bytes == before
        return

    assert fast_exit == 0, fast_out
    assert full_exit == 0, full_out
    original, fixed = before.decode("utf-8"), fast_bytes.decode("utf-8")
    # Mutation fidelity: every path writes the same bytes, diff previews them
    # exactly, every fixable finding sits next to a changed line, and no
    # fixable finding means no change.
    assert full_bytes == fast_bytes
    expected_diff = "".join(difflib.unified_diff(original.splitlines(keepends=True), fixed.splitlines(keepends=True)))
    assert _diff_hunks(diff_out) == _diff_hunks(expected_diff), diff_out
    assert diff_exit == (1 if fixed != original else 0)
    changed = _changed_lines(original, fixed)
    fixable = [finding for finding in findings if finding["fixable"]]
    # A finding owns its title block: the anchor line and the adornment and
    # separator lines up to two lines away.
    owned = [set(range(finding["lineno"] - 2, finding["lineno"] + 3)) for finding in fixable]
    for finding, window in zip(fixable, owned, strict=True):
        assert window & changed, (finding, sorted(changed))
    if not fixable:
        assert fixed == original
    # A hierarchy finding announces a level-wide remap at the style's first
    # title; it owns the blocks of exactly that style's titles, wherever they
    # are.  Every changed line must belong to some owned block.
    events = _formatting._title_style_events(original.splitlines())
    style_at = {index + 1: style for index, style in events}
    for finding in fixable:
        if finding["code"] == "hierarchy.order":
            style = style_at[finding["lineno"]]
            owned.extend(set(range(index - 1, index + 4)) for index, other in events if other == style)
    unowned = changed - set().union(*owned)
    assert not unowned, (sorted(unowned), fixable)
    # Topology safety: the accepted fix yields the declared section tree.
    assert _tree(fixed) == case.tree
    # Idempotence: check is clean and a second fix changes nothing.
    assert _run(monkeypatch, capsys, "check", *_scope_args(scope))[0] == 0
    assert _run(monkeypatch, capsys, "fix", "--fast", *_scope_args(scope))[0] == 0
    assert path.read_bytes() == fast_bytes


_PUNCTUATION_TOP = "##########\nDocument\n##########\n\n"


def _title_names(text: str) -> tuple[str, ...]:
    """Return Docutils' section titles without their depths."""
    return tuple(title for _depth, title in _tree(text))


def _modeled_title_names(text: str) -> tuple[str, ...]:
    """Return the titles owned by check_rst's parser-free mutation model."""
    lines = text.splitlines()
    return tuple(lines[index].strip() for index, _style in _formatting._title_style_events(lines))


def _modeled_title_forms(text: str) -> tuple[_ObservedTitle, ...]:
    """Return title names and forms owned by the parser-free mutation model."""
    lines = text.expandtabs(8).splitlines()
    return tuple((lines[index].strip(), style[0], style[1]) for index, style in _formatting._title_style_events(lines))


def _body(*lines: str) -> str:
    """Return an invented transition row followed by ordinary body text."""
    return "\n".join((*lines, "", "Body.", ""))


_OVERLINE_TRANSITION_CASES = (
    OverlineTransitionCase("short-overline-wide-title-2", _body("==", "ABC", "=="), (), unchanged=True),
    OverlineTransitionCase("short-overline-mismatched-char", _body("==", "AB", "--"), (), unchanged=True),
    OverlineTransitionCase("short-overline-mismatched-length", _body("==", "A", "==="), (), unchanged=True),
    OverlineTransitionCase("short-overline-wide-title-3", _body("===", "ABCD", "==="), (), unchanged=True),
    OverlineTransitionCase("short-overline-wide-title-1", _body("=", "AB", "="), (), unchanged=True),
    OverlineTransitionCase("short-overline-leading-spaces", _body("==", "  A", "=="), (), unchanged=True),
    OverlineTransitionCase("short-overline-tab", _body("==", "\tA", "=="), (), unchanged=True),
    OverlineTransitionCase("short-overline-wide-columns", _body("==", "一一", "=="), (), unchanged=True),
    OverlineTransitionCase("body-bullet-dash", _body("-", "x", "-"), (("x", "-", False),), construct_overline=True),
    OverlineTransitionCase("body-bullet-star", _body("*", "x", "*"), (("x", "*", False),), construct_overline=True),
    OverlineTransitionCase("body-bullet-plus", _body("+", "x", "+"), (("x", "+", False),), construct_overline=True),
    OverlineTransitionCase("body-line-block", _body("|", "x", "|"), (("x", "|", False),), construct_overline=True),
    OverlineTransitionCase(
        "body-anonymous-target", _body("__", "ab", "__"), (("ab", "_", False),), construct_overline=True
    ),
    OverlineTransitionCase("body-doctest", _body(">>>", "abc", ">>>"), (), unchanged=True, construct_overline=True),
    OverlineTransitionCase("valid-overline-2", _body("==", "AB", "=="), (("AB", "=", True),)),
    OverlineTransitionCase("valid-overline-3", _body("===", "ABC", "==="), (("ABC", "=", True),)),
    OverlineTransitionCase("valid-overline-1", _body("=", "A", "="), (("A", "=", True),)),
    OverlineTransitionCase("valid-overline-leading-space", _body("===", " A", "==="), (("A", "=", True),)),
    OverlineTransitionCase("valid-overline-wide-column", _body("==", "一", "=="), (("一", "=", True),)),
    OverlineTransitionCase("valid-body-dash", _body("--", "ab", "--"), (("ab", "-", True),)),
    OverlineTransitionCase("valid-body-star", _body("***", "abc", "***"), (("abc", "*", True),)),
    OverlineTransitionCase("valid-body-line", _body("||", "ab", "||"), (("ab", "|", True),)),
    OverlineTransitionCase("valid-body-angle", _body(">>", "ab", ">>"), (("ab", ">", True),)),
    OverlineTransitionCase("valid-body-underscore", _body("___", "abc", "___"), (("abc", "_", True),)),
    OverlineTransitionCase("short-overline-eof", "==\nAB\n", (), unchanged=True),
    OverlineTransitionCase("short-overline-followed-by-text", _body("==", "AB", "text"), (), unchanged=True),
)


def _fixed_after_construct(construct: str, adornment: str, title: str) -> str:
    """Return the canonical title block after a Body construct."""
    return "\n".join((construct, "", adornment, title, adornment, "", "Body.", ""))


_UNDERLINE_TRANSITION_CASES = (
    UnderlineTransitionCase(
        "indented-title",
        _body("  Hello", "-------"),
        (),
        has_underline_finding=False,
        unchanged=True,
    ),
    UnderlineTransitionCase(
        "indented-one-column-title",
        _body(" A", "-"),
        (),
        has_underline_finding=False,
        unchanged=True,
    ),
    UnderlineTransitionCase(
        "tab-indented-title",
        _body("\tA", "========"),
        (),
        has_underline_finding=False,
        unchanged=True,
    ),
    UnderlineTransitionCase(
        "indented-bullet-content",
        _body("-", " A", "-"),
        (),
        has_underline_finding=False,
        unchanged=True,
    ),
    UnderlineTransitionCase(
        "indented-line-block-content",
        _body("|", " A", "|"),
        (),
        has_underline_finding=False,
        unchanged=True,
    ),
    UnderlineTransitionCase(
        "indented-wide-bullet-content",
        _body("-", "  AB", "--"),
        (),
        has_underline_finding=False,
        unchanged=True,
    ),
    UnderlineTransitionCase(
        "indented-anonymous-target-content",
        _body("__", " A", "__"),
        (),
        has_underline_finding=False,
        unchanged=True,
    ),
    UnderlineTransitionCase(
        "dot-dot-one-column-title",
        _body("A", ".."),
        (("A", ".", False),),
        has_underline_finding=True,
        fixed_body=(_body("###", "A", "###"), _body("***", "A", "***")),
    ),
    UnderlineTransitionCase(
        "dot-dot-two-column-title",
        _body("AB", ".."),
        (("AB", ".", False),),
        has_underline_finding=True,
        fixed_body=(_body("####", "AB", "####"), _body("****", "AB", "****")),
    ),
    UnderlineTransitionCase(
        "dot-dot-wide-column-title",
        _body("一", ".."),
        (("一", ".", False),),
        has_underline_finding=True,
        fixed_body=(_body("####", "一", "####"), _body("****", "一", "****")),
    ),
    UnderlineTransitionCase(
        "dot-dot-short-punctuation-title",
        _body(":", ".."),
        ((":", ".", False),),
        has_underline_finding=True,
        unchanged=True,
        refusal=True,
    ),
    UnderlineTransitionCase(
        "dot-dot-after-comment",
        _body("..", "AB", ".."),
        (("AB", ".", False),),
        has_underline_finding=True,
        fixed_body=(
            _fixed_after_construct("..", "####", "AB"),
            _fixed_after_construct("..", "****", "AB"),
        ),
    ),
    UnderlineTransitionCase(
        "dot-dot-after-bullet",
        _body("-", "AB", ".."),
        (("AB", ".", False),),
        has_underline_finding=True,
        fixed_body=(
            _fixed_after_construct("-", "####", "AB"),
            _fixed_after_construct("-", "****", "AB"),
        ),
    ),
    UnderlineTransitionCase(
        "indented-overlined-title",
        _body("=====", "  Hello", "====="),
        (("Hello", "=", True),),
    ),
    UnderlineTransitionCase(
        "ordinary-underline-title",
        _body("Hello", "-----"),
        (("Hello", "-", False),),
    ),
    UnderlineTransitionCase("dot-dot-comment-pair", _body("..", "   note", ".."), (), unchanged=True),
    UnderlineTransitionCase("dot-dot-too-short-for-title", _body("ABC", ".."), (), unchanged=True),
    UnderlineTransitionCase("dot-dot-alone", _body(".."), (), unchanged=True),
    UnderlineTransitionCase("dot-dot-comment-text", _body("..", "foo"), (), unchanged=True),
    UnderlineTransitionCase("dot-dot-comment-title-text", _body("..", "AB"), (), unchanged=True),
    UnderlineTransitionCase("dot-dot-third-paragraph-line", _body("text", "AB", ".."), (), unchanged=True),
)


@pytest.mark.parametrize(
    "body",
    [
        ":\n=======\n\nBody.\n",
        "::\n=======\n\nBody.\n",
        ":::\n=======\n\nBody.\n",
        "::::\n=======\n\nBody.\n",
        "::\n=\n\nBody.\n",
        ":::\n==\n\nBody.\n",
        "::\n==\n\nBody.\n",
        "!?\n=======\n\nBody.\n",
        "..\n=======\n\nBody.\n",
        "-\n=======\n\nBody.\n",
        ":field: value\n=======\n\nBody.\n",
        "--help  description\n===================\n\nBody.\n",
        ">>>\n=======\n\nBody.\n",
        "|\n=======\n\nBody.\n",
        "+---+---+\n=========\n\nBody.\n",
        "=== ===\n=======\n\nBody.\n",
        ".. note::\n==========\n\nBody.\n",
        "__\n=======\n\nBody.\n",
        "=======\n::\n=======\n\nBody.\n",
        "----\n\nBody.\n",
        "A\n=\n\nBody.\n",
        ":\n=\n\nBody.\n",
        ".\n-\n\nBody.\n",
        "AB\n=\n\nBody.\n",
        "一\n=\n\nBody.\n",
        "..\n=\n\nBody.\n",
        "...\n=\n\nBody.\n",
        "=\nA\n=\n\nBody.\n",
    ],
    ids=(
        "short-repeated-1",
        "short-repeated-2",
        "short-repeated-3",
        "repeated-4",
        "two-colons-over-one-equals",
        "three-colons-over-two-equals",
        "two-colons-over-two-equals",
        "mixed-punctuation",
        "explicit-markup-exact-dots",
        "bullet",
        "field",
        "option-list",
        "doctest",
        "line-block",
        "grid-table",
        "simple-table",
        "explicit-markup",
        "anonymous-target",
        "repeated-inside-overlined-block",
        "transition",
        "one-column-text-one-character-underline",
        "one-character-colon-one-character-underline",
        "single-dot-one-character-underline",
        "wide-text-one-character-underline",
        "wide-column-one-character-underline",
        "explicit-markup-one-character-underline",
        "wide-repeated-one-character-underline",
        "one-character-overlined-title",
    ),
)
def test_punctuation_transition_matrix_matches_docutils_titles(body: str) -> None:
    """Body/Line/Text precedence decides whether punctuation is title text."""
    source = _PUNCTUATION_TOP + body

    assert _modeled_title_names(source) == _title_names(source)


@pytest.mark.parametrize("with_document_title", [False, True], ids=("bare", "document-title"))
@pytest.mark.parametrize("case", _OVERLINE_TRANSITION_CASES, ids=lambda case: case.name)
def test_overline_transition_matrix_matches_docutils_names_and_forms(
    case: OverlineTransitionCase,
    *,
    with_document_title: bool,
) -> None:
    """Body precedence and short-overline correction decide name and form."""
    prefix = _PUNCTUATION_TOP if with_document_title else ""
    source = prefix + case.body
    expected = (("Document", "#", True), *case.titles) if with_document_title else case.titles

    assert _docutils_title_forms(source) == expected
    assert _modeled_title_forms(source) == expected


@pytest.mark.parametrize("with_document_title", [False, True], ids=("bare", "document-title"))
@pytest.mark.parametrize("case", _UNDERLINE_TRANSITION_CASES, ids=lambda case: case.name)
def test_underline_transition_matrix_matches_docutils_names_and_forms(
    case: UnderlineTransitionCase,
    *,
    with_document_title: bool,
) -> None:
    """Body indentation and Text punctuation decide name and title form."""
    prefix = _PUNCTUATION_TOP if with_document_title else ""
    source = prefix + case.body
    expected = (("Document", "#", True), *case.titles) if with_document_title else case.titles

    assert _docutils_title_forms(source) == expected
    assert _modeled_title_forms(source) == expected


@pytest.mark.integration
@pytest.mark.parametrize("fast", [False, True], ids=("full", "fast"))
@pytest.mark.parametrize("with_document_title", [False, True], ids=("bare", "document-title"))
@pytest.mark.parametrize("case", _OVERLINE_TRANSITION_CASES, ids=lambda case: case.name)
def test_fix_preserves_every_overline_transition_tree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    case: OverlineTransitionCase,
    *,
    with_document_title: bool,
    fast: bool,
) -> None:
    """Every lexical row keeps Docutils' complete section tree in both modes."""
    prefix = _PUNCTUATION_TOP if with_document_title else ""
    source = prefix + case.body
    path = tmp_path / "doc.rst"
    path.write_text(source, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    before = _tree(source)
    command = ["fix", *(["--fast"] if fast else []), "doc.rst"]

    code, out = _run(monkeypatch, capsys, *command)

    after_source = path.read_text(encoding="utf-8")
    assert code == 0, out
    assert _tree(after_source) == before
    if case.unchanged:
        assert after_source == source
    if case.construct_overline:
        construct_index = len(prefix.splitlines())
        assert after_source.splitlines()[construct_index] == case.body.splitlines()[0]


@pytest.mark.integration
@pytest.mark.parametrize("fast", [False, True], ids=("full", "fast"))
@pytest.mark.parametrize("with_document_title", [False, True], ids=("bare", "document-title"))
@pytest.mark.parametrize("case", _UNDERLINE_TRANSITION_CASES, ids=lambda case: case.name)
def test_fix_preserves_every_underline_transition_tree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    case: UnderlineTransitionCase,
    *,
    with_document_title: bool,
    fast: bool,
) -> None:
    """Every underline boundary keeps Docutils' complete tree in both modes."""
    prefix = _PUNCTUATION_TOP if with_document_title else ""
    source = prefix + case.body
    path = tmp_path / "doc.rst"
    path.write_text(source, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    before = _tree(source)

    if case.has_underline_finding is not None:
        _check_exit, findings = _json_findings(monkeypatch, capsys, "explicit")
        underline_findings = [finding for finding in findings if finding["code"] == "adornment.underline-only"]
        assert bool(underline_findings) is case.has_underline_finding
        if case.refusal:
            assert all(not finding["fixable"] for finding in underline_findings)

    command = ["fix", *(["--fast"] if fast else []), "doc.rst"]
    code, out = _run(monkeypatch, capsys, *command)

    after_source = path.read_text(encoding="utf-8")
    assert code == (1 if case.refusal else 0), out
    assert _tree(after_source) == before
    if case.unchanged:
        assert after_source == source
    if case.fixed_body is not None:
        expected_body = case.fixed_body[1 if with_document_title else 0]
        assert after_source == prefix + expected_body


@pytest.mark.integration
@pytest.mark.parametrize(
    "body",
    [
        "::\n=======\n\nBody.\n",
        "A\n-\n\nBody.\n",
        ":\n=\n\nBody.\n",
        ".\n-\n\nBody.\n",
    ],
    ids=("short-punctuation", "one-column-letter", "one-character-colon", "single-dot"),
)
def test_check_reports_findings_for_an_underline_only_title(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    body: str,
) -> None:
    path = tmp_path / "doc.rst"
    path.write_text(_PUNCTUATION_TOP + body, encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    code, findings = _json_findings(monkeypatch, capsys, "explicit")

    assert code == 1
    assert {finding["code"] for finding in findings} >= {
        "adornment.underline-only",
        "hierarchy.order",
    }


_PUNCTUATION_HIERARCHY = textwrap.dedent("""\
    ##########
    Document
    ##########

    ::
    =======

    Child
    -----

    Sibling
    =======
    """)
_PUNCTUATION_HIERARCHY_TREE = ((1, "Document"), (2, "::"), (3, "Child"), (2, "Sibling"))

_PUNCTUATION_HIERARCHY_SCOPED = textwrap.dedent("""\
    ##########
    Document
    ##########

    ::
    **

    -------
    Child
    -------

    Sibling
    *******
    """)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("source", "ranges", "lineno", "text"),
    [
        pytest.param(
            _PUNCTUATION_HIERARCHY,
            None,
            5,
            "adornment '=' is this document's level 2, but hierarchy level 2 is '*' — established nesting depth "
            "must follow the hierarchy from '#' down. This requires remapping '=' to '*' and adding an overline. "
            "Structural fixes for this file are refused because of a short punctuation title",
            id="remap-punctuation-title-with-overline",
        ),
        pytest.param(
            _PUNCTUATION_HIERARCHY,
            None,
            8,
            "adornment '-' is this document's level 3, but hierarchy level 3 is '=' — established nesting depth "
            "must follow the hierarchy from '#' down. This requires remapping '-' to '=' and adding an overline. "
            "Structural fixes for this file are refused because of a short punctuation title",
            id="remap-other-title-with-overline",
        ),
        pytest.param(
            _PUNCTUATION_HIERARCHY_SCOPED,
            [(11, 12)],
            5,
            "underline-only '*' titles are this document's level 2, but the hierarchy's level-2 style is '*' "
            "with an overline. Structural fixes for this file are refused because of a short punctuation title",
            id="overline-without-remap",
        ),
        pytest.param(
            _PUNCTUATION_HIERARCHY_SCOPED,
            [(11, 12)],
            9,
            "adornment '-' is this document's level 3, but hierarchy level 3 is '=' — established nesting depth "
            "must follow the hierarchy from '#' down. This requires remapping '-' to '='. "
            "Structural fixes for this file are refused because of a short punctuation title",
            id="remap-existing-overline",
        ),
    ],
)
def test_hierarchy_findings_describe_file_wide_short_punctuation_refusal(
    source: str, ranges: list[tuple[int, int]] | None, lineno: int, text: str
) -> None:
    findings = _formatting.hierarchy_findings(source.splitlines(), ranges)
    result = next(finding for finding in findings if finding.lineno == lineno and finding.code == "hierarchy.order")

    assert (result.severity, result.fixable) == ("ERROR", False)
    assert result.text == text


_ONE_CHARACTER_LETTER_HIERARCHY = textwrap.dedent("""\
    Doc
    ===

    A
    -

    Child
    ~~~~~

    Sibling
    -------

    Body.
    """)
_ONE_CHARACTER_LETTER_TREE = ((1, "Doc"), (2, "A"), (3, "Child"), (2, "Sibling"))

_ONE_CHARACTER_COLON_HIERARCHY = _ONE_CHARACTER_LETTER_HIERARCHY.replace("A\n-", ":\n-")
_ONE_CHARACTER_COLON_TREE = ((1, "Doc"), (2, ":"), (3, "Child"), (2, "Sibling"))

_ONE_CHARACTER_DOT_HIERARCHY = _ONE_CHARACTER_LETTER_HIERARCHY.replace("A\n-", ".\n-")
_ONE_CHARACTER_DOT_TREE = ((1, "Doc"), (2, "."), (3, "Child"), (2, "Sibling"))

_SHORT_OVERLINE_HIERARCHY = textwrap.dedent("""\
    ##########
    Document
    ##########

    ==
    ABC
    ==

    Child
    -----

    Sibling
    -----

    Body.
    """)
_SHORT_OVERLINE_HIERARCHY_TREE = ((1, "Document"), (2, "Child"), (2, "Sibling"))

_BODY_CONSTRUCT_OVERLINE_HIERARCHY = textwrap.dedent("""\
    ##########
    Document
    ##########

    -
    x
    -

    Child
    ~~~~~

    Sibling
    -------

    Body.
    """)
_BODY_CONSTRUCT_OVERLINE_HIERARCHY_TREE = (
    (1, "Document"),
    (2, "x"),
    (3, "Child"),
    (2, "Sibling"),
)

_INDENTED_UNDERLINE_HIERARCHY = textwrap.dedent("""\
    Doc
    ===

      Hello
    -------

    Child
    ~~~~~

    Sibling
    -------

    Body.
    """)
_INDENTED_UNDERLINE_HIERARCHY_TREE = ((1, "Doc"), (2, "Child"), (3, "Sibling"))

_DOT_DOT_UNDERLINE_HIERARCHY = textwrap.dedent("""\
    CD
    ..

    Para 0.

    A
    .

    Para 1.

    ==
    CD
    ==

    Para 2.

    A
    -

    Para 3.

    Title
    .....

    Para 4.
    """)
_DOT_DOT_UNDERLINE_HIERARCHY_TREE = (
    (1, "CD"),
    (1, "A"),
    (2, "CD"),
    (3, "A"),
    (1, "Title"),
)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("source", "expected_tree"),
    [
        (_PUNCTUATION_HIERARCHY, _PUNCTUATION_HIERARCHY_TREE),
        (_ONE_CHARACTER_LETTER_HIERARCHY, _ONE_CHARACTER_LETTER_TREE),
        (_ONE_CHARACTER_COLON_HIERARCHY, _ONE_CHARACTER_COLON_TREE),
        (_ONE_CHARACTER_DOT_HIERARCHY, _ONE_CHARACTER_DOT_TREE),
    ],
    ids=("short-punctuation", "one-column-letter", "one-character-colon", "single-dot"),
)
@pytest.mark.parametrize("fast", [False, True], ids=["full", "fast"])
def test_fix_preserves_docutils_section_tree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    source: str,
    expected_tree: tuple[tuple[int, str], ...],
    *,
    fast: bool,
) -> None:
    path = tmp_path / "doc.rst"
    path.write_text(source, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    before = _tree(path.read_text(encoding="utf-8"))
    command = ["fix", *(["--fast"] if fast else []), "doc.rst"]

    _run(monkeypatch, capsys, *command)

    after = _tree(path.read_text(encoding="utf-8"))
    assert before == expected_tree
    assert after == before


@pytest.mark.integration
@pytest.mark.parametrize(
    ("source", "expected_tree", "unchanged"),
    [
        (_SHORT_OVERLINE_HIERARCHY, _SHORT_OVERLINE_HIERARCHY_TREE, True),
        (_BODY_CONSTRUCT_OVERLINE_HIERARCHY, _BODY_CONSTRUCT_OVERLINE_HIERARCHY_TREE, False),
    ],
    ids=("short-overline", "body-construct-overline"),
)
@pytest.mark.parametrize("fast", [False, True], ids=("full", "fast"))
def test_fix_preserves_docutils_section_tree_with_overline_transition(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    source: str,
    expected_tree: tuple[tuple[int, str], ...],
    *,
    unchanged: bool,
    fast: bool,
) -> None:
    """A later sibling keeps its depth when the first triple is not a block."""
    path = tmp_path / "doc.rst"
    path.write_text(source, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    before = _tree(source)
    command = ["fix", *(["--fast"] if fast else []), "doc.rst"]

    code, out = _run(monkeypatch, capsys, *command)

    after_source = path.read_text(encoding="utf-8")
    assert before == expected_tree
    assert code == 0, out
    assert _tree(after_source) == before
    if unchanged:
        assert after_source.splitlines()[4:7] == source.splitlines()[4:7]


@pytest.mark.integration
@pytest.mark.parametrize(
    ("source", "expected_tree"),
    [
        (_INDENTED_UNDERLINE_HIERARCHY, _INDENTED_UNDERLINE_HIERARCHY_TREE),
        (_DOT_DOT_UNDERLINE_HIERARCHY, _DOT_DOT_UNDERLINE_HIERARCHY_TREE),
    ],
    ids=("indented-title", "dot-dot-underline"),
)
@pytest.mark.parametrize("fast", [False, True], ids=("full", "fast"))
def test_fix_preserves_docutils_section_tree_with_underline_transition(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    source: str,
    expected_tree: tuple[tuple[int, str], ...],
    *,
    fast: bool,
) -> None:
    """A later sibling keeps its depth across each underline correction."""
    path = tmp_path / "doc.rst"
    path.write_text(source, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    before = _tree(source)
    command = ["fix", *(["--fast"] if fast else []), "doc.rst"]

    code, out = _run(monkeypatch, capsys, *command)

    assert before == expected_tree
    expected_exit = 1 if source == _DOT_DOT_UNDERLINE_HIERARCHY and not fast else 0
    assert code == expected_exit, out
    assert _tree(path.read_text(encoding="utf-8")) == before


@pytest.mark.integration
@pytest.mark.parametrize(
    ("source", "title", "lineno"),
    [
        (_PUNCTUATION_HIERARCHY, "::", 5),
        (_ONE_CHARACTER_COLON_HIERARCHY, ":", 4),
        (_ONE_CHARACTER_DOT_HIERARCHY, ".", 4),
    ],
    ids=("short-punctuation", "one-character-colon", "single-dot"),
)
@pytest.mark.parametrize("fast", [False, True], ids=["full", "fast"])
def test_fix_refuses_structural_changes_at_the_short_punctuation_title_line(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    source: str,
    title: str,
    lineno: int,
    *,
    fast: bool,
) -> None:
    path = tmp_path / "doc.rst"
    path.write_text(source, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    command = ["fix", *(["--fast"] if fast else []), "doc.rst"]

    code, out = _run(monkeypatch, capsys, *command)

    assert code == 1, out
    assert f"doc.rst:{lineno}: ERROR:" in out
    assert f"short punctuation title {title!r} cannot take the required overline" in out
    assert path.read_text(encoding="utf-8") == source


_NOTES_BASE = textwrap.dedent("""\
    #######
    Notes
    #######

    *******
    First
    *******

    Text.
    """)

SHARED_LINE = Case(
    name="title block directly after a text line",
    base=_NOTES_BASE,
    edited=_NOTES_BASE + "*********\nSecond section\n*********\n\nMore text.\n",
    refusal="adornment.shared-line",
)


@pytest.mark.integration
@pytest.mark.parametrize("scope", SCOPES)
def test_shared_adornment_line_is_refused(
    rst_repo: Path,
    scope: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """One adornment line cannot be both a text line's underline and a block's
    overline: Docutils reads the underline, the placeholder convention the
    overline, so fix must not turn the text line into a heading (CR-40)."""
    _assert_contract(rst_repo, SHARED_LINE, scope, monkeypatch, capsys)


_AFTER_COMMENT = "##########\n Top\n##########\n\n.. a comment\nSub title\n*********\n\nBody text.\n"
_AFTER_FIELD_LIST = "##########\n Top\n##########\n\n:field: value\nSub title\n*********\n\nBody text.\n"
_REWRITES_CORRECT_HEADING = textwrap.dedent("""\
    #####
    Top
    #####

    :field: value
    Sub
    ***

    Body.

    =======
    Deeper
    =======

    More body.
    """)

UNSEPARATED_TITLES = (
    Case("title directly after a comment", None, _AFTER_COMMENT, "adornment.unseparated-title"),
    Case("title directly after a field list", None, _AFTER_FIELD_LIST, "adornment.unseparated-title"),
    Case("unseparated title beside a correct heading", None, _REWRITES_CORRECT_HEADING, "adornment.unseparated-title"),
)


_MARKUP_AND_TEXT_CANDIDATES = (
    ("- item", None),
    ("-item", "-item"),
    ("1. item", "1. item"),
    (":field: value", None),
    (":field:value", ":field:value"),
    ("--help  description", None),
    ("--help", "--help"),
    (">>> print(1)", None),
    (">> print(1)", ">> print(1)"),
    ("| text", None),
    ("|text", "|text"),
    ("+---+---+", None),
    ("+-- not a grid", "+-- not a grid"),
    ("=== ===", None),
    ("=== not table", "=== not table"),
    (".. a comment", None),
    ("..not markup", "..not markup"),
    ("__ target_", None),
    ("__target_", "__target_"),
)
_MARKUP_AND_TEXT_SOURCE = "#####\nTop\n#####\n\n" + "".join(
    f"{line}\n=====================\n\n" for line, _title in _MARKUP_AND_TEXT_CANDIDATES
)
MARKUP_AND_TEXT = Case(
    name="markup constructs and text fallbacks above adornments",
    base=None,
    edited=_MARKUP_AND_TEXT_SOURCE,
    refusal=None,
    tree=((1, "Top"), *((2, title) for _line, title in _MARKUP_AND_TEXT_CANDIDATES if title is not None)),
)

_BLOCK_AFTER_COMMENT = textwrap.dedent("""\
    ###
    Top
    ###

    .. a comment
    =======
    Sub
    =======

    Body.
    """)
BLOCK_AFTER_COMMENT = Case(
    name="title block directly after a comment",
    base=None,
    edited=_BLOCK_AFTER_COMMENT,
    refusal="adornment.unseparated-title",
)


@pytest.mark.integration
@pytest.mark.parametrize("scope", SCOPES)
@pytest.mark.parametrize("case", UNSEPARATED_TITLES, ids=lambda case: case.name)
def test_unseparated_title_blocks_structural_fixes(
    rst_repo: Path,
    case: Case,
    scope: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Docutils reads a title right after a field list or comment, but the
    parser-free model cannot prove it.  Check used to call it fixable while
    fix ignored it, and fix rewrote a correct heading around it (CR-29)."""
    _assert_contract(rst_repo, case, scope, monkeypatch, capsys)


@pytest.mark.integration
@pytest.mark.parametrize("scope", SCOPES)
def test_markup_constructs_are_not_promoted_but_text_fallbacks_are_titles(
    rst_repo: Path,
    scope: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """CR-45: match Docutils' Body transitions without treating a mere
    markup-shaped line as proof.  An enumerator and an option without a
    description are important text fallbacks in this candidate geometry."""
    assert _tree(MARKUP_AND_TEXT.edited) == MARKUP_AND_TEXT.tree
    _assert_contract(rst_repo, MARKUP_AND_TEXT, scope, monkeypatch, capsys)


@pytest.mark.integration
@pytest.mark.parametrize("scope", SCOPES)
def test_title_block_glued_to_proven_markup_is_unseparated(
    rst_repo: Path,
    scope: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The comment is not the shared line's title.  Its missing separator
    instead makes the following title block unprovable to the mutation model."""
    _assert_contract(rst_repo, BLOCK_AFTER_COMMENT, scope, monkeypatch, capsys)


@pytest.mark.integration
def test_title_block_after_markup_explains_the_real_ambiguity(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(rst_repo)
    path = rst_repo / "doc.rst"
    path.write_text(_BLOCK_AFTER_COMMENT.replace("###", "#####"), encoding="utf-8")

    check_exit, findings = _json_findings(monkeypatch, capsys, "explicit")

    assert check_exit == 1
    assert [finding["code"] for finding in findings] == ["adornment.unseparated-title"]
    assert "Docutils reads '.. a comment' as markup, not as a title" in findings[0]["text"]
    assert "blank line before" in findings[0]["text"]
    assert "if it is text, mark the block as literal or break the title-like punctuation" in findings[0]["text"]


@pytest.mark.integration
def test_markup_shaped_line_inside_a_paragraph_is_not_called_markup(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Source state matters: without a separator Docutils keeps this comment-
    shaped line in the paragraph, so its syntax alone proves no construct."""
    monkeypatch.chdir(rst_repo)
    path = rst_repo / "doc.rst"
    path.write_text(
        "#####\nTop\n#####\n\nParagraph.\n.. a comment\n=======\n\nBody.\n",
        encoding="utf-8",
    )

    check_exit, findings = _json_findings(monkeypatch, capsys, "explicit")

    assert check_exit == 0
    assert [finding["code"] for finding in findings] == ["adornment.unseparated-title"]
    assert "Docutils reads them as paragraph text" in findings[0]["text"]


@pytest.mark.integration
@pytest.mark.parametrize(
    ("source", "expected_exit", "expected_fix_exit"),
    [
        ("1. a\n.. c\n=======\n\nBody.\n", 0, 0),
        ("1. a\n.. c\n=======\nTitle\n=======\n\nBody.\n", 1, 1),
    ],
    ids=("underline-candidate", "title-block"),
)
def test_enumerator_does_not_prove_a_fresh_markup_context(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    source: str,
    expected_exit: int,
    expected_fix_exit: int,
) -> None:
    """E1: an enumerator followed by an unindented line falls back to text,
    so the apparent comment and title geometry remain one paragraph."""
    monkeypatch.chdir(rst_repo)
    path = rst_repo / "doc.rst"
    path.write_text(source, encoding="utf-8")

    check_exit, findings = _json_findings(monkeypatch, capsys, "explicit")
    fix_exit, _fix_out = _run(monkeypatch, capsys, "fix", "--fast", "doc.rst")

    assert check_exit == expected_exit
    assert [finding["code"] for finding in findings] == ["adornment.unseparated-title"]
    assert "Docutils reads them as paragraph text" in findings[0]["text"]
    assert "as markup" not in findings[0]["text"]
    assert fix_exit == expected_fix_exit
    assert path.read_text(encoding="utf-8") == source


_CR46_NEEDS_FIX = "###########\nLong title\n###########\n\n"
_CR46_REMEDY = (
    "if it is a title, add a blank line before it (before its overline, if it has one); if it is text, "
    "mark the block as literal or break the title-like punctuation"
)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("source", "checked_reading"),
    [
        (
            _CR46_NEEDS_FIX + "Context line.\n--- old/path\n***************\n\nBody.\n",
            "Docutils reads them as paragraph text",
        ),
        (
            _CR46_NEEDS_FIX + "Previous sentence.\nWait for the result\n.....\n\nBody.\n",
            "Docutils reads them as paragraph text",
        ),
        (
            _CR46_NEEDS_FIX + ":field: return value\n};\n```\n\nBody.\n",
            "Docutils reads '};' as a section title",
        ),
    ],
    ids=("context-diff", "ellipsis", "markdown-fence"),
)
def test_unseparated_title_names_the_remedy_when_the_candidate_is_text(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    source: str,
    checked_reading: str,
) -> None:
    """CR-46: all three Journal shapes say how to unblock text as well as
    how to separate a real title, in parser-free and parser-backed output."""
    monkeypatch.chdir(rst_repo)
    path = rst_repo / "doc.rst"
    path.write_text(source, encoding="utf-8")

    fix_exit, fix_out = _run(monkeypatch, capsys, "fix", "--fast", "doc.rst")
    check_exit, check_out = _run(monkeypatch, capsys, "check", "doc.rst")

    assert fix_exit == 1
    assert "fix cannot tell whether it is a section title" in fix_out
    assert _CR46_REMEDY in fix_out
    assert check_exit == 1
    assert checked_reading in check_out
    assert _CR46_REMEDY in check_out
    assert path.read_text(encoding="utf-8") == source


@pytest.mark.integration
def test_unseparated_title_is_a_non_fixable_error_even_when_nothing_else_changes(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """With nothing else to fix there is nothing to refuse, but check still
    reports the title fix cannot prove, and fix leaves the file alone."""
    monkeypatch.chdir(rst_repo)
    source = "#####\nTop\n#####\n\n.. a comment\nSub title\n*********\n\nBody text.\n"
    path = rst_repo / "doc.rst"
    path.write_text(source, encoding="utf-8")

    check_exit, findings = _json_findings(monkeypatch, capsys, "explicit")
    fix_exit, fix_out = _run(monkeypatch, capsys, "fix", "--fast", "doc.rst")

    assert check_exit == 1
    assert [(f["lineno"], f["code"], f["severity"], f["fixable"]) for f in findings] == [
        (6, "adornment.unseparated-title", "ERROR", False)
    ]
    assert "Docutils reads 'Sub title' as a section title" in findings[0]["text"]
    assert fix_exit == 0
    assert "fix refused" not in fix_out
    assert path.read_text(encoding="utf-8") == source


_AFTER_PARAGRAPH = _NOTES_BASE + "Second section\n*********\n\nMore text.\n"

PARAGRAPH_CANDIDATE_BLOCKING = Case(
    name="title directly after a paragraph line, with another fix pending",
    base=None,
    edited=_AFTER_PARAGRAPH.replace("*******\nFirst\n*******", "******\nFirst\n******"),
    refusal="adornment.unseparated-title",
)


@pytest.mark.integration
@pytest.mark.parametrize("scope", SCOPES)
def test_paragraph_read_candidate_blocks_a_pending_fix(
    rst_repo: Path,
    scope: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """While it blocks a fix, a candidate Docutils reads as paragraph text is
    a refusal like any other unseparated title (refused since CR-29)."""
    _assert_contract(rst_repo, PARAGRAPH_CANDIDATE_BLOCKING, scope, monkeypatch, capsys)


@pytest.mark.integration
@pytest.mark.parametrize("scope", SCOPES)
def test_paragraph_read_candidate_is_a_visible_warning(
    rst_repo: Path,
    scope: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A section written right under a paragraph line is silently lost to
    Docutils.  Check must say so in its own words, not through an unrelated
    nested-bold warning about the adornment line (CR-41)."""
    monkeypatch.chdir(rst_repo)
    case = Case("title directly after a paragraph line", _NOTES_BASE, _AFTER_PARAGRAPH, None)
    path = _prepare(rst_repo, case)

    check_exit, findings = _json_findings(monkeypatch, capsys, scope)
    fix_exit, fix_out = _run(monkeypatch, capsys, "fix", "--fast", *_scope_args(scope))

    assert [(f["lineno"], f["code"], f["severity"], f["fixable"]) for f in findings] == [
        (10, "adornment.unseparated-title", "WARNING", False)
    ]
    assert "Docutils reads them as paragraph text" in findings[0]["text"]
    assert check_exit == 0
    assert fix_exit == 0
    assert "fix refused" not in fix_out
    assert path.read_text(encoding="utf-8") == _AFTER_PARAGRAPH


_LEGACY_LOG = textwrap.dedent("""\
    #####
    Log
    #####

    Old one
    *******

    Text one.

    Old two
    *******

    Text two.
    """)

LEGACY_UNDERLINE_LEVEL = Case(
    name="new section in a level whose titles have no overline",
    base=_LEGACY_LOG,
    edited=_LEGACY_LOG + "\nNew three\n*********\n\nText three.\n",
    refusal=None,
    tree=((1, "Log"), (2, "Old one"), (2, "Old two"), (2, "New three")),
)


@pytest.mark.integration
@pytest.mark.parametrize("scope", SCOPES)
def test_overline_is_added_to_a_whole_underline_only_level(
    rst_repo: Path,
    scope: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Giving only the new title an overline would make it a style of its
    own, one level below its siblings.  The overline is a property of the
    level's style, so fix adds it to every title of that style (CR-42)."""
    _assert_contract(rst_repo, LEGACY_UNDERLINE_LEVEL, scope, monkeypatch, capsys)
    text = (rst_repo / "doc.rst").read_text(encoding="utf-8")
    assert "*********\nOld one\n*********" in text
    assert "*********\nOld two\n*********" in text


_SECTIONS_BASE = textwrap.dedent("""\
    #######
    Notes
    #######

    *******
    First
    *******

    Text.

    =====
    Sub
    =====

    Sub text.
    """)
_SIBLINGS_BASE = textwrap.dedent("""\
    #######
    Notes
    #######

    *******
    First
    *******

    Old text.

    ********
    Second
    ********

    Old second text.
    """)
_MIXED_PAGE_TITLE = (
    "=========\n Manual\n=========\n\nIntro.\n\nInstall\n=======\n\nInstall text.\n\nUsage\n=====\n\nUsage text.\n"
)
_MIXED_DEEPER = "#########\nManual\n#########\n\n********\nChapter\n********\n\nText.\n\nTopic\n*****\n\nTopic text.\n"

MIXED_STYLES = (
    Case(
        "underline-only placeholders appended after a section with children",
        _SECTIONS_BASE,
        _SECTIONS_BASE + "\nAppended\n*********\n\nAppended text.\n\nAppended child\n=========\n\nChild text.\n",
        "hierarchy.ambiguous-style",
    ),
    Case(
        "underline-only placeholder inserted between siblings",
        _SIBLINGS_BASE,
        _SIBLINGS_BASE.replace("Old text.\n", "Old text.\n\nNew\n*********\n\nNew text.\n"),
        "hierarchy.ambiguous-style",
    ),
    Case(
        "page title and sections share one character, unrelated edit",
        _MIXED_PAGE_TITLE,
        _MIXED_PAGE_TITLE.replace("Usage text.", "Usage text, edited."),
        "hierarchy.ambiguous-style",
    ),
    Case("deeper level shares its parent's character", None, _MIXED_DEEPER, "hierarchy.ambiguous-style"),
    Case(
        "first underline-only section under an overlined page title",
        "=========\n Manual\n=========\n\nIntro.\n",
        "=========\n Manual\n=========\n\nIntro.\n\nInstall\n=======\n\nInstall text.\n",
        "hierarchy.ambiguous-style",
    ),
    Case(
        "title block added to a level whose titles have no overline",
        _LEGACY_LOG,
        _LEGACY_LOG + "\n*********\nNew three\n*********\n\nText three.\n",
        "hierarchy.ambiguous-style",
    ),
)


@pytest.mark.integration
@pytest.mark.parametrize("scope", SCOPES)
@pytest.mark.parametrize("case", MIXED_STYLES, ids=lambda case: case.name)
def test_one_character_with_and_without_overline_is_refused(
    rst_repo: Path,
    case: Case,
    scope: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Ordinary RST reads a character with and without an overline as two
    levels; the placeholder convention meant one.  Neither reading is safe,
    whatever the edit's scope, so fix refuses (CR-28, CR-39)."""
    _assert_contract(rst_repo, case, scope, monkeypatch, capsys)


@dataclasses.dataclass(frozen=True, slots=True)
class RefusalHygieneCase:
    """An ordinary structural refusal with an independent hygiene edit."""

    name: str
    refusal: str
    diagnostic: str
    dirty: str
    clean: str
    title_lines: tuple[int, ...]


REFUSAL_HYGIENE_CASES = (
    RefusalHygieneCase(
        name="ambiguous style",
        refusal="hierarchy.ambiguous-style",
        diagnostic="underline-only title 'Install' uses '=', which this document also uses with an overline",
        dirty="=========\n Manual\n=========\n\nIntro.   \n\nInstall\n=======\n\nText.\n",
        clean="=========\n Manual\n=========\n\nIntro.\n\nInstall\n=======\n\nText.\n",
        title_lines=(1, 2, 3, 7, 8),
    ),
    RefusalHygieneCase(
        name="shared adornment line",
        refusal="adornment.shared-line",
        diagnostic="line 2 is both the underline of 'Para.' and the overline of 'Title'",
        dirty="Para.\n#######\nTitle\n#######\n\nText.   \n",
        clean="Para.\n#######\nTitle\n#######\n\nText.\n",
        title_lines=(1, 2, 3, 4),
    ),
)


def _assert_title_lines_unchanged(case: RefusalHygieneCase, actual: str) -> None:
    before = case.dirty.splitlines(keepends=True)
    after = actual.splitlines(keepends=True)
    assert [after[index - 1] for index in case.title_lines] == [before[index - 1] for index in case.title_lines]


@pytest.mark.integration
@pytest.mark.parametrize("case", REFUSAL_HYGIENE_CASES, ids=lambda case: case.name)
@pytest.mark.parametrize("fast", [False, True], ids=["full", "fast"])
def test_fix_applies_hygiene_while_preserving_refused_title_lines(
    case: RefusalHygieneCase,
    fast: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "doc.rst"
    path.write_text(case.dirty, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    command = ("fix", "--fast", path.name) if fast else ("fix", path.name)

    code, out = _run(monkeypatch, capsys, *command)

    actual = path.read_text(encoding="utf-8")
    assert code == 1, out
    assert case.diagnostic in out
    assert "ERROR" in out
    assert actual == case.clean
    _assert_title_lines_unchanged(case, actual)


@pytest.mark.integration
@pytest.mark.parametrize("case", REFUSAL_HYGIENE_CASES, ids=lambda case: case.name)
@pytest.mark.parametrize("fast", [False, True], ids=["full", "fast"])
def test_diff_previews_only_hygiene_while_preserving_refused_title_lines(
    case: RefusalHygieneCase,
    fast: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "doc.rst"
    path.write_text(case.dirty, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    command = ("diff", "--fast", path.name) if fast else ("diff", path.name)

    code, out = _run(monkeypatch, capsys, *command)

    expected_changes = [
        marked
        for before, after in zip(case.dirty.splitlines(), case.clean.splitlines(), strict=True)
        if before != after
        for marked in (f"-{before}", f"+{after}")
    ]
    preview_changes = [
        line
        for line in out.splitlines()
        if (line.startswith("-") and not line.startswith("---"))
        or (line.startswith("+") and not line.startswith("+++"))
    ]
    assert code == 1, out
    assert case.diagnostic in out
    assert "ERROR" in out
    assert preview_changes == expected_changes, out
    assert path.read_text(encoding="utf-8") == case.dirty


@pytest.mark.integration
def test_ambiguous_style_finding_names_both_resolutions(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The refusal must say how to resolve it either way."""
    monkeypatch.chdir(rst_repo)
    _prepare(rst_repo, MIXED_STYLES[1])

    _check_exit, findings = _json_findings(monkeypatch, capsys, "bare")

    refusal = next(f for f in findings if f["code"] == "hierarchy.ambiguous-style")
    assert refusal["lineno"] == 11
    assert "'New'" in refusal["text"]
    assert "'First'" in refusal["text"]
    assert "give 'New' an overline like 'First'" in refusal["text"]
    assert "use another adornment character such as '='" in refusal["text"]


ACCEPTED_PLACEHOLDERS = (
    Case(
        "title-block placeholders appended after a section with children",
        _SECTIONS_BASE,
        _SECTIONS_BASE
        + "\n*********\nAppended section with a long title\n*********\n\nAppended text.\n\n"
        + "=========\nAppended child\n=========\n\nChild text.\n",
        None,
        (
            (1, "Notes"),
            (2, "First"),
            (3, "Sub"),
            (2, "Appended section with a long title"),
            (3, "Appended child"),
        ),
    ),
    Case(
        "title-block placeholder inserted between siblings",
        _SIBLINGS_BASE,
        _SIBLINGS_BASE.replace("Old text.\n", "Old text.\n\n*********\nNew\n*********\n\nNew text.\n"),
        None,
        ((1, "Notes"), (2, "First"), (2, "New"), (2, "Second")),
    ),
    Case(
        "underline-only title at a new depth",
        _SIBLINGS_BASE,
        _SIBLINGS_BASE + "\nDeep\n=========\n\nDeep text.\n",
        None,
        ((1, "Notes"), (2, "First"), (2, "Second"), (3, "Deep")),
    ),
    Case(
        "title-block placeholder at a new depth",
        _SIBLINGS_BASE,
        _SIBLINGS_BASE + "\n=========\nDeep\n=========\n\nDeep text.\n",
        None,
        ((1, "Notes"), (2, "First"), (2, "Second"), (3, "Deep")),
    ),
)


@pytest.mark.integration
@pytest.mark.parametrize("scope", SCOPES)
@pytest.mark.parametrize("case", ACCEPTED_PLACEHOLDERS, ids=lambda case: case.name)
def test_unambiguous_placeholders_get_their_declared_level(
    rst_repo: Path,
    case: Case,
    scope: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A title-block placeholder declares its style explicitly, and a new
    character at a new depth has one reading; both are fixed in place."""
    _assert_contract(rst_repo, case, scope, monkeypatch, capsys)
