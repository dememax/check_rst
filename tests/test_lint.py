# Copyright (C) 2026 Maxime P. DEMENTYEV
# SPDX-License-Identifier: GPL-3.0-only
# Semantic warning checker tests — check_rst project

from __future__ import annotations

import json
from typing import TYPE_CHECKING
from unittest import mock

import docutils.nodes
import pytest
from _support import _git, _rst

from check_rst import cli
from check_rst.cli import _document, _formatting, _helpers, _lint, _sphinx, _types

if TYPE_CHECKING:
    from pathlib import Path

    from _support import BuildSphinxEnv


@pytest.mark.unit
def test_homoglyph_words_flags_confusable_minority() -> None:
    # Cyrillic А (U+0410) + Latin "uthor" — the real corpus catch.  # noqa: RUF003
    matches = list(_lint._homoglyph_words_in("See Аuthor for details."))  # noqa: RUF001
    assert len(matches) == 1
    assert matches[0][2] == "Аuthor"  # noqa: RUF001


@pytest.mark.unit
def test_homoglyph_words_ignores_pure_single_script() -> None:
    assert list(_lint._homoglyph_words_in("Purely English text here.")) == []
    assert list(_lint._homoglyph_words_in("Совсем русский текст здесь.")) == []


@pytest.mark.unit
def test_homoglyph_words_ignores_non_confusable_minority_letter() -> None:
    """'VPNом' — Latin majority 'VPN' + Cyrillic minority 'ом'; 'о' is
    confusable but 'м' is not, so NOT every minority letter qualifies."""  # noqa: RUF002
    assert list(_lint._homoglyph_words_in("используя VPNом провод")) == []  # noqa: RUF001


@pytest.mark.unit
def test_homoglyph_words_ignores_tied_script_counts() -> None:
    # One Cyrillic confusable + one Latin letter: 1-vs-1 is ambiguous, skip.
    assert list(_lint._homoglyph_words_in("аb")) == []  # noqa: RUF001


@pytest.mark.unit
def test_homoglyph_words_ignores_legitimate_non_confusable_notation() -> None:
    # 'jьmati' — Proto-Slavic notation; Cyrillic ь has no Latin confusable.
    assert list(_lint._homoglyph_words_in("jьmati")) == []


@pytest.mark.integration
def test_check_homoglyphs_flags_known_confusable_typo(tmp_path: Path) -> None:
    p = _rst(tmp_path, "Title\n=====\n\nSee Аuthor for details.\n")  # noqa: RUF001
    violations = _lint.check_homoglyphs(p)
    assert len(violations) == 1
    assert violations[0].severity == "WARNING"
    assert "Аuthor" in violations[0].text  # noqa: RUF001


@pytest.mark.integration
def test_check_homoglyphs_ignores_clean_trilingual_prose(tmp_path: Path) -> None:
    """Cyrillic and Latin coexisting on the same line/paragraph — this
    corpus's normal case — must stay silent; only a single mixed-script
    WORD is ever suspicious."""
    p = _rst(
        tmp_path,
        "Title\n=====\n\nЗапустил check_rst и Sphinx, всё собралось чисто.\n",  # noqa: RUF001
    )
    assert _lint.check_homoglyphs(p) == []


@pytest.mark.integration
def test_check_homoglyphs_skips_literal_block_content(tmp_path: Path) -> None:
    p = _rst(
        tmp_path,
        "Title\n=====\n\n::\n\n    Аuthor in a code block.\n",  # noqa: RUF001
    )
    assert _lint.check_homoglyphs(p) == []


@pytest.mark.integration
def test_check_homoglyphs_skips_comment_content(tmp_path: Path) -> None:
    p = _rst(tmp_path, "Title\n=====\n\n.. Аuthor in a comment.\n")  # noqa: RUF001
    assert _lint.check_homoglyphs(p) == []


@pytest.mark.integration
def test_check_homoglyphs_does_not_skip_block_quote(tmp_path: Path) -> None:
    """Unlike check_directives' bold/rubric exemption, quoted material is
    still checked — a garbled word is still garbled regardless of who
    originally typed it."""
    p = _rst(
        tmp_path,
        "Title\n=====\n\nHe wrote:\n\n    See Аuthor for details.\n",  # noqa: RUF001
    )
    assert len(_lint.check_homoglyphs(p)) == 1


@pytest.mark.integration
def test_check_homoglyphs_lineno_precise_within_multiline_paragraph(
    tmp_path: Path,
) -> None:
    """A docutils Text node spans the WHOLE paragraph, so the base line
    from _node_line alone would only ever report the paragraph's first
    line; the exact line comes from counting embedded newlines up to the
    match position within that node's own text."""
    p = _rst(
        tmp_path,
        """\
        Title
        =====

        Line one of a paragraph that just keeps
        going for a while, and then eventually
        on this very line we hit Аuthor as a typo.
        """,  # noqa: RUF001
    )
    violations = _lint.check_homoglyphs(p)
    assert len(violations) == 1
    assert violations[0].lineno == 6


@pytest.mark.integration
def test_check_homoglyphs_multiple_occurrences_all_reported(tmp_path: Path) -> None:
    p = _rst(
        tmp_path,
        "Title\n=====\n\nАuthor wrote about Сalibration twice.\n",  # noqa: RUF001
    )
    assert len(_lint.check_homoglyphs(p)) == 2


@pytest.mark.integration
def test_cli_homoglyphs_warning_shown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    p = _rst(tmp_path, "Title\n=====\n\nSee Аuthor for details.\n")  # noqa: RUF001
    monkeypatch.setattr("sys.argv", ["check_rst.py", "check", str(p)])
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out
    assert "WARNING:" in out
    assert "Аuthor" in out  # noqa: RUF001


@pytest.mark.integration
def test_cli_json_homoglyphs_included(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    p = rst_repo / "test.rst"
    p.write_text("Title\n#####\n\nSee Аuthor for details.\n", encoding="utf-8")  # noqa: RUF001
    monkeypatch.setattr("sys.argv", ["check_rst.py", "check", "--format=json", str(p)])
    with pytest.raises(SystemExit):
        cli.main()
    data = json.loads(capsys.readouterr().out)
    findings = data["files"][0]["findings"]
    assert any(
        f["severity"] == "WARNING" and "Аuthor" in f["text"]  # noqa: RUF001
        for f in findings
    )


@pytest.mark.integration
def test_directives_rubric_flagged(tmp_path: Path) -> None:
    """A .. rubric:: directive must be flagged as a heading substitute."""
    p = _rst(tmp_path, ".. rubric:: My Heading\n\nSome text.\n")
    violations = _lint.check_directives(p, True)
    assert violations
    assert any("rubric" in v for v in violations)


def _cli_rubric_findings(
    path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> tuple[str, list[tuple[str | None, int, str]]]:
    monkeypatch.setattr("sys.argv", ["check_rst.py", "--no-config", "check", "--verbose", str(path)])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 0
    text = capsys.readouterr().out

    monkeypatch.setattr(
        "sys.argv",
        ["check_rst.py", "--no-config", "check", "--verbose", "--format=json", str(path)],
    )
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 0
    findings = json.loads(capsys.readouterr().out)["files"][0]["findings"]
    return text, [
        (finding["source"], finding["lineno"], finding["text"].split("' detected", 1)[0])
        for finding in findings
        if finding["code"] == _types.FindingCode.PSEUDO_HEADING_RUBRIC
    ]


@pytest.mark.integration
def test_rubric_locations_ignore_directive_text_in_literal_blocks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    path = _rst(
        tmp_path,
        """\
        Intro.

        Example::

           Literal text.
           .. rubric:: Fake In Literal

        .. rubric:: Real

        Text.

        .. .. rubric:: Commented

        .. rubric:: Second Real
        """,
    )

    text, findings = _cli_rubric_findings(path, monkeypatch, capsys)

    assert f"{path}:8: WARNING: [pseudo-heading.rubric] '.. rubric:: Real'" in text
    assert f"{path}:14: WARNING: [pseudo-heading.rubric] '.. rubric:: Second Real'" in text
    assert [(lineno, message) for _source, lineno, message in findings] == [
        (8, "'.. rubric:: Real"),
        (14, "'.. rubric:: Second Real"),
    ]


@pytest.mark.integration
def test_rubric_location_ignores_an_earlier_unflagged_block_quote(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    path = _rst(
        tmp_path,
        """\
        Intro.

        Quote:

            Text.

            .. rubric:: In Quote

            More text.

        .. container:: box

           .. rubric:: In Container
        """,
    )
    document = _document.Document(path, tmp_path)
    block_quote = next(document.doctree.findall(docutils.nodes.block_quote))
    assert [rubric.astext() for rubric in block_quote.findall(docutils.nodes.rubric)] == ["In Quote"]

    text, findings = _cli_rubric_findings(path, monkeypatch, capsys)

    assert f"{path}:13: WARNING: [pseudo-heading.rubric] '.. rubric:: In Container'" in text
    assert [(lineno, message) for _source, lineno, message in findings] == [
        (13, "'.. rubric:: In Container"),
    ]


@pytest.mark.integration
def test_clipped_rubric_locations_use_the_surviving_line_and_collapse_duplicates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "frag.rst").write_text(
        "\nPrelude.\n\nMore.\n\n.. rubric:: Clipped\n\nMARK\n\n.. rubric:: Surviving\n\nTail.\n",
        encoding="utf-8",
    )
    (tmp_path / "mid.rst").write_text(
        ".. rubric:: Nested Level\n\nText.\n\n.. include:: frag.rst\n   :start-after: MARK\n",
        encoding="utf-8",
    )
    path = _rst(
        tmp_path,
        """\
        Intro.

        .. include:: frag.rst

        .. include:: frag.rst
           :start-after: MARK

        .. include:: mid.rst
        """,
    )

    text, findings = _cli_rubric_findings(path, monkeypatch, capsys)

    assert "frag.rst:10: WARNING: [pseudo-heading.rubric] '.. rubric:: Surviving'" in text
    assert text.count("'.. rubric:: Surviving' detected") == 1
    assert sorted(findings) == [
        ("frag.rst", 6, "'.. rubric:: Clipped"),
        ("frag.rst", 10, "'.. rubric:: Surviving"),
        ("mid.rst", 1, "'.. rubric:: Nested Level"),
    ]


@pytest.mark.integration
def test_directives_indented_rubric_flagged(tmp_path: Path) -> None:
    """.. rubric:: inside a directive body must also be flagged.

    The fixture is a real directive body (a note admonition).  The
    original fixture was a bare indented rubric at document start —
    which docutils parses as a *blockquote*, not a directive body, so
    the test passed on a false premise; the blockquote exemption
    (quoted material is never a heading substitute) exposed it."""
    p = _rst(tmp_path, ".. note::\n\n   .. rubric:: My Heading\n\nSome text.\n")
    violations = _lint.check_directives(p, True)
    assert violations
    assert any("rubric" in v for v in violations)


@pytest.mark.integration
def test_directives_bold_standalone_flagged(tmp_path: Path) -> None:
    """A line consisting entirely of bold text must be flagged, by the
    actual text it names (see test_directives_standalone_bold_default_
    shows_actual_text — no generic '**...**' placeholder any more)."""
    p = _rst(tmp_path, "**Section Heading**\n\nSome text.\n")
    violations = _lint.check_directives(p, True)
    assert violations
    assert any("Section Heading" in v for v in violations)


@pytest.mark.integration
def test_directives_bold_inline_ok(tmp_path: Path) -> None:
    """Bold text within a sentence must NOT be flagged."""
    p = _rst(tmp_path, "Use **bold** for inline emphasis only.\n")
    assert _lint.check_directives(p, True) == []


@pytest.mark.integration
def test_nested_inline_markup_mid_sentence_flagged(tmp_path: Path) -> None:
    """The dominant real corpus shape must not depend on paragraph position.

    Pandoc preserves Markdown's bold-around-code nesting even though RST does
    not render the inner role.  The old bold-opener check was silent when the
    malformed span occurred mid-sentence, which is where most corpus examples
    occur.
    """
    p = _rst(tmp_path, "Use **``XGrabServer()``** to lock the server.\n")

    findings = _lint.check_nested_inline_markup(p, True)

    assert len(findings) == 1
    assert findings[0].severity == "WARNING"
    assert "nested inline markup in bold span" in findings[0].text
    assert "contains inline literal" in findings[0].text
    assert "XGrabServer" in findings[0].text


@pytest.mark.integration
def test_nested_inline_markup_reports_its_physical_line(tmp_path: Path) -> None:
    """A multiline paragraph must not collapse every inline finding to line 1."""
    p = _rst(tmp_path, "The paragraph starts here\nand uses **``nested``** markup here.\n")

    findings = _lint.check_nested_inline_markup(p, True)

    assert len(findings) == 1
    assert findings[0].lineno == 2


@pytest.mark.integration
def test_nested_inline_markup_diff_scope_uses_physical_line(rst_repo: Path) -> None:
    """A new span on line 2 is in scope; an unchanged line-1 span is not."""
    p = rst_repo / "nested.rst"
    p.write_text("**``old``** starts this paragraph\nand continues plainly.\n", encoding="utf-8")
    _git(rst_repo, "add", "nested.rst")
    _git(rst_repo, "commit", "-m", "add nested fixture")
    p.write_text(
        "**``old``** starts this paragraph\nand adds **``new``** markup.\n",
        encoding="utf-8",
    )

    findings = _lint.check_nested_inline_markup(p, False)

    assert len(findings) == 1
    assert findings[0].lineno == 2
    assert "new" in findings[0].text


@pytest.mark.integration
def test_nested_inline_markup_supersedes_heading_diagnosis(tmp_path: Path) -> None:
    """A more specific syntax diagnosis must suppress misleading advice.

    Before this rule, a leading or standalone ``**``code``**`` span was
    reported as a heading substitute.  Promoting it to a section would not
    repair the lost inline styling, so check_directives must leave this node
    to the nested-markup finding.
    """
    p = _rst(tmp_path, "**``image->data``**\n")

    nested = _lint.check_nested_inline_markup(p, True)
    directives = _lint.check_directives(p, True)

    assert len(nested) == 1
    assert directives == []


@pytest.mark.integration
@pytest.mark.parametrize(
    ("source", "outer", "inner"),
    [
        ("*emphasized ``code`` text*\n", "emphasis", "inline literal"),
        ("**:strong:`role text`**\n", "bold", "bold"),
        ("**`Markdown title reference`**\n", "bold", "interpreted text"),
    ],
)
def test_nested_inline_markup_detects_both_directions_and_role_syntax(
    tmp_path: Path,
    source: str,
    outer: str,
    inner: str,
) -> None:
    """Delegate delimiter and role recognition to docutils' own grammar."""
    p = _rst(tmp_path, source)

    findings = _lint.check_nested_inline_markup(p, True)

    assert len(findings) == 1
    assert f"in {outer} span" in findings[0].text
    assert f"contains {inner}" in findings[0].text


@pytest.mark.integration
@pytest.mark.parametrize(
    "source",
    [
        "``code **bold** code``\n",  # RST syntax quoted as an example.
        "``***********``\n",  # An adornment-like run, not a bold request.
        "``* **term**: definition``\n",  # A quoted list-item pattern.
        "``std::string connected_host_``\n",  # A code identifier, not a reference.
        "``readelf -Ws /lib/*/libc.so.*``\n",  # A shell glob, not emphasis.
    ],
)
def test_outer_inline_literal_is_explicit_data_by_default(tmp_path: Path, source: str) -> None:
    """Decided 2026-09-26 (plan decision #4): an outer inline literal is an
    explicit request to render its content as data.  A fresh parse can show
    that the content *could* be markup, not that the author asked for two
    roles; 45 of 45 sampled cases (this repository and Journal) were quoted
    syntax or code.  Strong and emphasis outers are still checked."""
    p = _rst(tmp_path, source)

    assert _lint.check_nested_inline_markup(p, True) == []


@pytest.mark.unit
def test_findall_node_types_uses_native_docutils_023_tuple() -> None:
    """The supported Node.findall accepts a tuple of element classes."""
    strong = docutils.nodes.strong()
    emphasis = docutils.nodes.emphasis()
    paragraph = docutils.nodes.paragraph("", "plain")
    document = docutils.utils.new_document("test")
    document.extend([strong, emphasis, paragraph])
    node_types = (docutils.nodes.strong, docutils.nodes.emphasis)

    with mock.patch.object(document, "findall", wraps=document.findall) as findall:
        found = list(_helpers._findall_node_types(document, node_types))

    findall.assert_called_once_with(node_types)
    assert found == [strong, emphasis]


@pytest.mark.integration
@pytest.mark.parametrize(
    "source",
    [
        "``int** ptr``\n",  # C++ double pointer: invalid as nested RST strong markup.
        "``x**y``\n",  # Unbalanced/non-boundary delimiters remain plain text.
        "``**``\n",  # An unmatched start string is problematic, not nested markup.
        "``https://example.com/path``\n",  # Implicit URI recognition has no nested delimiters.
        "``author@example.com``\n",  # The same precision rule for implicit email links.
    ],
)
def test_nested_inline_markup_ignores_non_markup_reparse_results(tmp_path: Path, source: str) -> None:
    """Only successful explicit inline constructs count as nested markup."""
    p = _rst(tmp_path, source)

    assert _lint.check_nested_inline_markup(p, True) == []


@pytest.mark.integration
def test_nested_inline_markup_inside_literal_block_is_not_source_markup(
    tmp_path: Path,
) -> None:
    """An RST example in a code block is captured text, not parsed structure."""
    p = _rst(tmp_path, ".. code-block:: rst\n\n   Use **``nested``** here.\n")

    assert _lint.check_nested_inline_markup(p, True) == []


@pytest.mark.integration
def test_nested_inline_markup_inside_block_quote_still_flagged(tmp_path: Path) -> None:
    """Quoted imports still render incorrectly even though they are not headings."""
    p = _rst(tmp_path, "An imported answer said:\n\n   Use **``nested``** here.\n")

    findings = _lint.check_nested_inline_markup(p, True)

    assert len(findings) == 1
    assert _lint.check_directives(p, True) == []


@pytest.mark.integration
def test_cli_nested_inline_markup_reports_each_span_and_one_shared_hint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The CLI exposes every occurrence without repeating its rationale."""
    p = _rst(tmp_path, "Use **``one``** and **``two``** here.\n")
    monkeypatch.setattr("sys.argv", ["check_rst.py", "check", str(p)])

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert out.count("WARNING: nested inline markup in bold span") == 2
    assert out.count("reStructuredText renders only the outer inline role") == 1


@pytest.mark.integration
def test_cli_no_directives_does_not_disable_nested_inline_markup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """--no-directives skips its named lint, not this independent rule."""
    p = _rst(tmp_path, "Use **``nested``** here.\n")
    monkeypatch.setattr("sys.argv", ["check_rst.py", "check", "--no-directives", str(p)])

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 0
    assert "WARNING: nested inline markup" in capsys.readouterr().out


@pytest.mark.integration
def test_cli_json_includes_nested_inline_markup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Automation receives the same specific finding as text mode."""
    p = _rst(tmp_path, "Use **``nested``** here.\n")
    monkeypatch.setattr("sys.argv", ["check_rst.py", "check", "--format=json", str(p)])

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 0
    findings = json.loads(capsys.readouterr().out)["files"][0]["findings"]
    assert any(f["severity"] == "WARNING" and f["text"].startswith("nested inline markup ") for f in findings)


@pytest.mark.integration
def test_nested_inline_reparse_is_cached_across_warning_consumers(
    tmp_path: Path,
) -> None:
    """A Document probes each outer span once even when two checks need it."""
    p = _rst(tmp_path, "Use **``one``** and ``plain literal`` here.\n")
    document = _document.Document(p)
    _helpers.CALL_COUNTS.clear()

    assert len(_lint.check_nested_inline_markup(p, True, doc=document)) == 1
    assert _lint.check_directives(p, True, doc=document) == []

    # Only the strong span is probed; the plain inline literal is data.
    assert _helpers.CALL_COUNTS["_nested_inline_reparse"] == 1


@pytest.mark.integration
def test_directives_bold_opener_in_list_item_flagged(tmp_path: Path) -> None:
    """Reversed 2026-07-20 (Max: "check_rst must warn about those bold
    texts... it's up to the AI - accept or not"): a bold paragraph opener
    inside a list item is exactly the same AI-writing-habit anti-pattern
    the rule exists to catch outside lists — this project converted two
    such lists to real subsections THIS SAME SESSION after independently
    judging them worth restructuring, which is the tool's own philosophy
    ("What the tool deliberately leaves to you") applied to exactly this
    shape: the tool flags, the human/AI decides — it must not
    auto-silence the decision for list items specifically.  The old
    blanket 'any list_item parent is exempt' rule could not distinguish
    a short 'term:' label from a full bold-sentence-plus-prose opener
    using tree shape alone (both are 'bold first child, more children
    follow') — so it silenced both.  No shape-based exemption survives:
    every list-item bold opener now gets the same WARNING a non-list one
    would."""
    p = _rst(
        tmp_path,
        "* **A finding you believe is wrong.**  The tool models docutils;\n  the model can drift from the reality.\n",
    )
    findings = _lint.check_directives(p, True)
    assert len(findings) == 1
    assert findings[0].severity == "WARNING"
    assert "bold paragraph opener" in findings[0].text


@pytest.mark.integration
def test_directives_bold_term_in_list_item_also_flagged(tmp_path: Path) -> None:
    """The short 'term:' idiom is structurally identical (bold first
    child, more children follow) to the opener-plus-prose shape above —
    there is no tree-shape test that tells them apart, and per the
    reversed design neither is auto-exempt any more: judgment stays
    with the AI/human, uniformly, list item or not."""
    p = _rst(tmp_path, "* **term**: definition of the term\n")
    findings = _lint.check_directives(p, True)
    assert len(findings) == 1
    assert findings[0].severity == "WARNING"
    assert "bold paragraph opener" in findings[0].text


@pytest.mark.integration
def test_directives_bold_standalone_in_block_quote_ok(tmp_path: Path) -> None:
    """A standalone bold line inside a blockquote is quoted material, not a heading substitute."""
    p = _rst(
        tmp_path,
        "Он ответил:\n\n    **The Parsing Bug**\n\n    Some quoted explanation.\n",
    )
    assert _lint.check_directives(p, True) == []


@pytest.mark.integration
def test_directives_bold_opener_in_block_quote_ok(tmp_path: Path) -> None:
    """A bold paragraph opener inside a blockquote is quoted material, not a heading substitute."""
    p = _rst(
        tmp_path,
        "He wrote:\n\n    **Note:** this is quoted, not my own heading.\n",
    )
    assert _lint.check_directives(p, True) == []


@pytest.mark.integration
def test_directives_rubric_in_block_quote_ok(tmp_path: Path) -> None:
    """A rubric inside a blockquote is quoted material too — the same
    rationale as quoted bold (promoting it would de-indent the quote,
    misrepresenting a quotation as the author's structure) applies to
    every heading-substitute pattern, so the whole blockquote subtree is
    exempt via SkipNode, the same idiom as literal blocks."""
    p = _rst(
        tmp_path,
        "He wrote:\n\n    .. rubric:: Quoted Heading\n\n    Quoted body.\n",
    )
    assert _lint.check_directives(p, True) == []


@pytest.mark.integration
def test_directives_bold_in_accidental_indent_silent_known_limitation(
    tmp_path: Path,
) -> None:
    """KNOWN, ACCEPTED limitation of the blockquote exemption: RST turns
    any accidentally indented paragraph into a blockquote, so a bold
    pseudo-heading that is merely mis-indented is silently exempt too —
    the tool cannot distinguish quotation intent from stray indentation.
    Accepted because in this corpus indented material is overwhelmingly
    genuine quotation (AI answers, email bodies).  This test pins the
    trade-off so a future change that revisits it does so deliberately."""
    p = _rst(
        tmp_path,
        "Intro paragraph.\n\n  **Setup.** Do the thing.\n",
    )
    assert _lint.check_directives(p, True) == []


@pytest.mark.integration
def test_directives_bold_not_first_child_ok(tmp_path: Path) -> None:
    """Bold text that is not the first element in a paragraph must NOT be flagged."""
    p = _rst(tmp_path, "See **bold term** for details.\n")
    assert _lint.check_directives(p, True) == []


@pytest.mark.integration
def test_directives_bold_opener_period_flagged(tmp_path: Path) -> None:
    """A bold paragraph opener ending with a period must be flagged (AI heading pattern)."""
    p = _rst(tmp_path, "**Memory layout.** Zephyr stores the kernel state here.\n")
    violations = _lint.check_directives(p, True)
    assert violations
    assert any("bold paragraph opener" in v for v in violations)


@pytest.mark.integration
def test_directives_bold_opener_default_shows_actual_text(tmp_path: Path) -> None:
    """Max, 2026-07-20: 'without informing the original text, it's hard to
    judge in one step' — the DEFAULT (non-verbose) message must name the
    actual bold text, not a generic '**...** text' placeholder every
    finding shared, indistinguishable from every other one in a
    19-finding review pass.  Every OTHER directive finding already does
    this by default (rubric shows its own text, the mistyped-directive
    warning shows the actual name) — bold was the inconsistent one."""
    p = _rst(tmp_path, "**Memory\nlayout.** This section explains\nthe architecture.\n")
    violations = _lint.check_directives(p, True)
    assert [finding.text for finding in violations] == ["bold paragraph opener 'Memory layout.'"]


@pytest.mark.integration
def test_directives_standalone_bold_default_shows_actual_text(tmp_path: Path) -> None:
    """Same fix, the other bold-as-heading shape (nothing else in the
    paragraph)."""
    p = _rst(tmp_path, "**Section\nHeading**\n\nSome text.\n")
    violations = _lint.check_directives(p, True)
    assert [finding.text for finding in violations] == ["standalone bold line 'Section Heading'"]


@pytest.mark.integration
def test_directives_bold_opener_colon_flagged(tmp_path: Path) -> None:
    """A bold paragraph opener ending with a colon must be flagged (heading substitute pattern)."""
    p = _rst(
        tmp_path,
        "**Как сбросить:** Command Palette → ``Python: Clear Workspace Interpreter Setting``.\n",
    )
    violations = _lint.check_directives(p, True)
    assert violations
    assert any("bold paragraph opener" in v for v in violations)


@pytest.mark.integration
def test_directives_bold_note_colon_flagged(tmp_path: Path) -> None:
    """**Note:** opener is the same colon pattern and must also be flagged."""
    p = _rst(tmp_path, "**Note:** this is a warning paragraph.\n")
    violations = _lint.check_directives(p, True)
    assert violations
    assert any("bold paragraph opener" in v for v in violations)


@pytest.mark.integration
def test_directives_bold_opener_no_punctuation_flagged(tmp_path: Path) -> None:
    """A bold paragraph opener with no terminal punctuation must also be flagged."""
    p = _rst(tmp_path, "**Overview** This section explains the architecture.\n")
    violations = _lint.check_directives(p, True)
    assert violations
    assert any("bold paragraph opener" in v for v in violations)


@pytest.mark.integration
def test_directives_bold_opener_quoted_flagged(tmp_path: Path) -> None:
    """A bold paragraph opener ending with a closing quote must also be flagged."""
    p = _rst(tmp_path, '**"raw mode"** leaves the terminal in a broken state.\n')
    violations = _lint.check_directives(p, True)
    assert violations
    assert any("bold paragraph opener" in v for v in violations)


@pytest.mark.integration
def test_directives_clean_rst_ok(tmp_path: Path) -> None:
    """A file with no forbidden directives returns an empty violation list."""
    p = _rst(
        tmp_path,
        """\
        Some text with **inline bold** emphasis.

        - A bullet with **bold term**: inline only.
        - Another item.
        """,
    )
    assert _lint.check_directives(p, True) == []


@pytest.mark.integration
def test_directives_default_verbose_false_unchanged(tmp_path: Path) -> None:
    """Omitting verbose must be identical to passing verbose=False explicitly."""
    p = _rst(tmp_path, "**Note:** this is a warning paragraph.\n")
    assert _lint.check_directives(p, True) == _lint.check_directives(p, True, False)


@pytest.mark.integration
def test_directives_rubric_verbose_shows_text_and_section(tmp_path: Path) -> None:
    """Verbose rubric findings must include the rubric text and enclosing section title."""
    p = _rst(
        tmp_path,
        """\
        Chapter One
        ===========

        .. rubric:: See also

        Some text.
        """,
    )
    violations = _lint.check_directives(p, True, True)
    assert violations
    assert any("See also" in v and "Chapter One" in v for v in violations)


@pytest.mark.integration
def test_directives_multiline_rubric_verbose_stays_on_one_output_line(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A multiline rubric title must not split its verbose finding."""
    monkeypatch.chdir(tmp_path)
    path = _rst(
        tmp_path,
        """\
        .. rubric:: Navigation notes
           for operators

        Body text.
        """,
    )
    monkeypatch.setattr("sys.argv", ["check_rst.py", "--no-config", "check", "--verbose", str(path)])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 0

    output_lines = capsys.readouterr().out.splitlines()
    rubric_lines = [line for line in output_lines if "Navigation notes" in line or "for operators" in line]
    assert len(rubric_lines) == 1
    assert "'.. rubric:: Navigation notes for operators'" in rubric_lines[0]


@pytest.mark.integration
def test_directives_bold_standalone_verbose_shows_text(tmp_path: Path) -> None:
    """Verbose standalone-bold findings must include the actual bold text."""
    p = _rst(tmp_path, "**Section\nHeading**\n\nSome text.\n")
    violations = _lint.check_directives(p, True, True)
    assert [finding.text for finding in violations] == ["standalone bold line 'Section Heading' (no enclosing section)"]


@pytest.mark.integration
def test_directives_bold_opener_verbose_shows_text_preview_and_section(
    tmp_path: Path,
) -> None:
    """Verbose bold-opener findings must include the bold text, trailing
    paragraph preview, and enclosing section title."""
    p = _rst(
        tmp_path,
        """\
        Outer
        =====

        Inner
        -----

        **Memory
        layout.** This section explains
        the architecture.
        """,
    )
    violations = _lint.check_directives(p, True, True)
    assert [finding.text for finding in violations] == [
        "bold paragraph opener 'Memory layout.' followed by 'This section explains the architecture.' in section 'Inner'"
    ]


@pytest.mark.integration
def test_directives_verbose_no_enclosing_section(tmp_path: Path) -> None:
    """Verbose findings with no enclosing section must say so rather than
    silently omitting the section clause."""
    p = _rst(tmp_path, "**Overview** This section explains the architecture.\n")
    violations = _lint.check_directives(p, True, True)
    assert violations
    assert any("no enclosing section" in v for v in violations)


@pytest.mark.integration
def test_directives_non_verbose_omits_extra_detail(tmp_path: Path) -> None:
    """Non-verbose findings must stay exactly as terse as before — no bold
    text, no preview, no section title leaking into the default message."""
    p = _rst(
        tmp_path,
        """\
        Chapter One
        ===========

        **Overview** This section explains the architecture.
        """,
    )
    violations = _lint.check_directives(p, True, False)
    assert violations
    assert not any("Chapter One" in v for v in violations)
    assert not any("This section explains the architecture" in v for v in violations)


@pytest.mark.integration
def test_code_blocks_lineno_is_directive_marker_line(
    build_sphinx_env: BuildSphinxEnv,
) -> None:
    """lineno points at the directive's own marker line, stable regardless
    of trailing EOF (unlike bare docutils' .line for the same node kind,
    which is off by one depending on whether anything trails the block)."""
    env, docname = build_sphinx_env(
        """\
        Title
        =====

        .. code-block:: bash

           echo hi
        """
    )
    entries = _sphinx.find_code_blocks(env, docname)
    assert entries[0].lineno == 4


@pytest.mark.integration
def test_directives_rubric_in_code_block_not_flagged(tmp_path: Path) -> None:
    """.. rubric:: inside a .. code-block:: rst example must NOT be flagged.

    docutils skips children of literal_block nodes via SkipNode, so the
    rubric directive written as a code example is never visited.
    """
    p = _rst(
        tmp_path,
        """\
        Use ``.. rubric::`` sparingly.  Example of the directive syntax:

        .. code-block:: rst

           .. rubric:: My Heading

           Some rubric body text.

        Prefer a proper section title instead.
        """,
    )
    assert _lint.check_directives(p, True) == []


@pytest.mark.integration
def test_directives_rubric_in_literal_block_not_flagged(tmp_path: Path) -> None:
    """.. rubric:: inside a :: literal block must NOT be flagged.

    A paragraph ending with ``::`` creates a literal_block node in docutils;
    its children are never visited.
    """
    p = _rst(
        tmp_path,
        """\
        The following is literal text, not a directive::

            .. rubric:: Example Heading

        Back to normal text.
        """,
    )
    assert _lint.check_directives(p, True) == []


@pytest.mark.integration
def test_directives_rubric_in_nested_literal_block_not_flagged(tmp_path: Path) -> None:
    """.. rubric:: in a code-block nested inside .. note:: must NOT be flagged.

    SkipNode applies regardless of nesting depth — the visitor never
    descends into any literal_block subtree.
    """
    p = _rst(
        tmp_path,
        """\
        .. note::

           Usage example::

              .. rubric:: Demo

        Normal text.
        """,
    )
    assert _lint.check_directives(p, True) == []


@pytest.mark.integration
def test_skip_fixable_preserves_directive_warnings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Directive WARNINGs (bold headings, rubric) are still shown with --skip-fixable."""
    p = _rst(tmp_path, "**Bold Heading**\n\nSome text.\n")
    monkeypatch.setattr("sys.argv", ["check_rst.py", "check", "--skip-fixable", str(p)])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "WARNING:" in out


@pytest.mark.unit
def test_normalize_blank_lines_is_conservative_for_unknown_project_directive(
    tmp_path: Path,
) -> None:
    """Bare docutils represents an unknown Sphinx/project directive as a
    diagnostic plus literal source.  Its indented body must remain intact;
    uncertainty is a reason to retain source, never to guess."""
    before = ".. project-specific::\n\n   first\n\n\n   second\n"

    normalized, removed = _formatting._normalize_blank_lines(tmp_path / "foreign.rst", before)

    assert normalized == before
    assert removed == 0


@pytest.mark.integration
def test_comments_suspicious_flag_true_for_known_directive_typo(tmp_path: Path) -> None:
    """Same heuristic as the Phase 1 WARNING (_MISTYPED_DIRECTIVE_RE +
    _KNOWN_DIRECTIVE_NAMES) — a single-colon '.. code: bash' is flagged
    suspicious right where its text is shown."""
    p = _rst(tmp_path, "Text.\n\n.. code: bash\n\n    pandoc --from gfm\n")
    e = _document.find_comments(p)[0]
    assert e.suspicious is True
    assert "suspicious" in str(e)


@pytest.mark.integration
def test_mistyped_directive_warning_anchors_to_comment_marker(tmp_path: Path) -> None:
    p = _rst(tmp_path, ".. code: bash\n\n   echo hidden\n\nAfter.\n")

    findings = _lint.check_directives(p, True)

    assert len(findings) == 1
    assert findings[0].lineno == 1


# Each lint family once, at distinct fragment lines: a homoglyph (1), a
# mistyped directive nested in a list item (5), a bold opener (9), and
# nested inline markup (11).
_LINT_FRAGMENT = (
    "Frag para with \u0410uthor.\n\n- item\n\n  .. code: bash\n\n     echo hi\n\n"
    "**Bold opener.** text\n\nSome **bold *em* text** here.\n"
)


def _write_including_root(tmp_path: Path, include_lines: str) -> Path:
    (tmp_path / "frag.rst").write_text(_LINT_FRAGMENT, encoding="utf-8")
    root = tmp_path / "main.rst"
    root.write_text(f"######\nMain\n######\n\nIntro.\n\n{include_lines}\n**Root opener.** text\n", encoding="utf-8")
    return root


@pytest.mark.integration
def test_included_lint_findings_name_their_owning_source(tmp_path: Path) -> None:
    """A fragment line printed under the root filename points at the wrong
    file: every lint family must carry the physical owning source."""
    root = _write_including_root(tmp_path, ".. include:: frag.rst\n")

    directive = [(f.source, f.lineno, f.code) for f in _lint.check_directives(root, True)]
    assert directive == [
        ("frag.rst", 5, "directive.mistyped"),
        ("frag.rst", 9, "pseudo-heading.bold-opener"),
        (None, 9, "pseudo-heading.bold-opener"),
    ]
    assert [(f.source, f.lineno) for f in _lint.check_homoglyphs(root)] == [("frag.rst", 1)]
    assert [(f.source, f.lineno) for f in _lint.check_nested_inline_markup(root, True)] == [("frag.rst", 11)]


@pytest.mark.integration
def test_fragment_included_twice_reports_each_physical_finding_once(tmp_path: Path) -> None:
    """Two include occurrences of one physical construct are one finding,
    never two indistinguishable lines."""
    root = _write_including_root(tmp_path, ".. include:: frag.rst\n\n.. include:: frag.rst\n")

    directive = [(f.source, f.lineno, f.code) for f in _lint.check_directives(root, True)]
    assert directive == [
        ("frag.rst", 5, "directive.mistyped"),
        ("frag.rst", 9, "pseudo-heading.bold-opener"),
        (None, 11, "pseudo-heading.bold-opener"),
    ]
    assert len(_lint.check_homoglyphs(root)) == 1
    assert len(_lint.check_nested_inline_markup(root, True)) == 1


@pytest.mark.integration
def test_cli_text_and_json_agree_on_included_finding_sources(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    root = _write_including_root(tmp_path, ".. include:: frag.rst\n\n.. include:: frag.rst\n")

    monkeypatch.setattr("sys.argv", ["check_rst.py", "check", str(root)])
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out
    assert out.count("frag.rst:5: WARNING: comment '.. code: …' looks like a mistyped directive") == 1
    assert out.count("frag.rst:9: WARNING: bold paragraph opener 'Bold opener.'") == 1
    assert f"{root}:11: WARNING: bold paragraph opener 'Root opener.'" in out
    assert f"{root}:5: WARNING" not in out
    assert "0 error(s), 5 warning(s)" in out

    monkeypatch.setattr("sys.argv", ["check_rst.py", "check", "--format=json", str(root)])
    with pytest.raises(SystemExit):
        cli.main()
    findings = json.loads(capsys.readouterr().out)["files"][0]["findings"]
    assert sorted((f["source"] or "", f["lineno"]) for f in findings) == [
        ("", 11),
        ("frag.rst", 1),
        ("frag.rst", 5),
        ("frag.rst", 9),
        ("frag.rst", 11),
    ]


_HOMOGLYPH_ANCHOR_TEXT = (
    "Start of a paragraph with\na `multi line\nlink <https://example.com>`_ then \u0410uthor here,\n"
    "and *emphasis with\n\u0410gain* inside, and ``\u0410lpha`` too.\n"
)


@pytest.mark.integration
def test_homoglyph_findings_anchor_to_their_word_lines(tmp_path: Path) -> None:
    """Text nodes split at inline markup, so a word after a multiline link,
    inside emphasis, or inside a literal is not on its paragraph's line."""
    path = tmp_path / "doc.rst"
    path.write_text("H\n=\n\n" + _HOMOGLYPH_ANCHOR_TEXT, encoding="utf-8")

    assert [finding.lineno for finding in _lint.check_homoglyphs(path)] == [6, 8, 8]


@pytest.mark.integration
def test_included_homoglyph_anchors_to_its_fragment_word_line(tmp_path: Path) -> None:
    (tmp_path / "frag.rst").write_text(_HOMOGLYPH_ANCHOR_TEXT, encoding="utf-8")
    root = tmp_path / "main.rst"
    root.write_text("######\nMain\n######\n\n.. include:: frag.rst\n", encoding="utf-8")

    assert [(f.source, f.lineno) for f in _lint.check_homoglyphs(root)] == [
        ("frag.rst", 3),
        ("frag.rst", 5),
        ("frag.rst", 5),
    ]


@pytest.mark.integration
@pytest.mark.parametrize(
    ("source", "line"),
    [
        ("\u0410uthor title\n============\n\nText.\n", 1),
        ("############\n\u0410uthor title\n############\n\nText.\n", 2),
        ("Top\n===\n\nText.\n\n\u0410uthor sub\n----------\n\nMore.\n", 6),
    ],
    ids=["underline-only", "overline", "subsection"],
)
def test_section_title_findings_anchor_to_the_title_text(tmp_path: Path, source: str, line: int) -> None:
    """Docutils records a section title's line as its underline; the word
    is on the title text line above it, and that is a proven location."""
    path = tmp_path / "doc.rst"
    path.write_text(source, encoding="utf-8")

    assert [(f.lineno, f.location_exact) for f in _lint.check_homoglyphs(path)] == [(line, True)]


@pytest.mark.integration
def test_unproven_finding_lines_stay_visible_but_approximate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A field name carries no line or raw source of its own: the finding
    keeps its best line, never pretends it is exact, and never disappears."""
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "doc.rst"
    path.write_text("#######\nTitle\n#######\n\n:\u0410uthor: value\n\nSee \u0410gain here.\n", encoding="utf-8")

    assert [(f.lineno, f.location_exact) for f in _lint.check_homoglyphs(path)] == [(5, False), (7, True)]

    monkeypatch.setattr("sys.argv", ["check_rst.py", "--no-config", "check", str(path)])
    with pytest.raises(SystemExit):
        cli.main()
    lines = capsys.readouterr().out.splitlines()
    assert any(line.startswith(f"{path}:5: WARNING:") and line.endswith("(approximate line)") for line in lines)
    assert any(line.startswith(f"{path}:7: WARNING:") and not line.endswith("(approximate line)") for line in lines)

    monkeypatch.setattr("sys.argv", ["check_rst.py", "--no-config", "check", "--format=json", str(path)])
    with pytest.raises(SystemExit):
        cli.main()
    findings = json.loads(capsys.readouterr().out)["files"][0]["findings"]
    assert [(f["lineno"], f["location_exact"]) for f in findings] == [(5, False), (7, True)]


@pytest.mark.integration
def test_nested_inline_findings_keep_exact_lines(tmp_path: Path) -> None:
    """Guard for the shared locator: definition bodies and line blocks."""
    path = tmp_path / "doc.rst"
    path.write_text(
        "N\n=\n\nterm with a long\n   **bold *em* text** definition\n\n| line one\n| line **bold *em* two**\n",
        encoding="utf-8",
    )

    assert [finding.lineno for finding in _lint.check_nested_inline_markup(path, True)] == [5, 8]


@pytest.mark.integration
def test_git_scope_never_selects_fragment_lines_through_root_hunks(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Root hunks are root coordinates.  Changing root line 5 must not
    select the unchanged fragment's own line 5 through an unchanged include."""
    root = _write_including_root(rst_repo, ".. include:: frag.rst\n")
    _git(rst_repo, "add", "main.rst", "frag.rst")
    _git(rst_repo, "commit", "-m", "baseline")
    root.write_text(root.read_text(encoding="utf-8").replace("Intro.", "Intro, changed."), encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["check_rst.py", "check", "--git-scope", str(root)])

    with pytest.raises(SystemExit):
        cli.main()

    out = capsys.readouterr().out
    assert "mistyped directive" not in out
    assert "bold paragraph opener" not in out


@pytest.mark.integration
def test_git_scope_selects_fragment_findings_through_a_changed_include(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A newly added include directive is a changed root line: the content
    it composes enters this document's scope."""
    root = _write_including_root(rst_repo, "")
    _git(rst_repo, "add", "main.rst", "frag.rst")
    _git(rst_repo, "commit", "-m", "baseline")
    root.write_text(
        root.read_text(encoding="utf-8").replace("Intro.\n\n", "Intro.\n\n.. include:: frag.rst\n\n"),
        encoding="utf-8",
    )
    monkeypatch.setattr("sys.argv", ["check_rst.py", "check", "--git-scope", str(root)])

    with pytest.raises(SystemExit):
        cli.main()

    out = capsys.readouterr().out
    assert "frag.rst:5: WARNING: comment '.. code: …' looks like a mistyped directive" in out
    assert "frag.rst:9: WARNING: bold paragraph opener 'Bold opener.'" in out
    assert "Root opener" not in out


@pytest.mark.integration
def test_selected_fragment_reports_its_findings_in_its_own_run_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """When the fragment is itself an input, its run owns its findings;
    every including root repeating them would print identical lines."""
    monkeypatch.chdir(tmp_path)
    root = _write_including_root(tmp_path, ".. include:: frag.rst\n")
    fragment = tmp_path / "frag.rst"

    monkeypatch.setattr("sys.argv", ["check_rst.py", "check", str(root), str(fragment)])
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out
    assert out.count("bold paragraph opener 'Bold opener.'") == 1
    assert f"{fragment}:9: WARNING: bold paragraph opener 'Bold opener.'" in out
    assert out.count("looks like a mistyped directive") == 1
    assert "0 error(s), 5 warning(s)" in out

    monkeypatch.setattr("sys.argv", ["check_rst.py", "check", "--format=json", str(root), str(fragment)])
    with pytest.raises(SystemExit):
        cli.main()
    files = {record["path"]: record["findings"] for record in json.loads(capsys.readouterr().out)["files"]}
    assert [finding["lineno"] for finding in files[str(root)]] == [9]
    assert sorted(finding["lineno"] for finding in files[str(fragment)]) == [1, 5, 9, 11]


@pytest.mark.integration
def test_tables_table_directive_wraps_simple_table(tmp_path: Path) -> None:
    """'.. table:: Caption' is docutils' own directive for a captioned
    grid/simple table — distinct from Sphinx's list-table/csv-table."""
    p = _rst(
        tmp_path,
        """\
        Title
        =====

        .. table:: Simple Wrapped

           =====  =====
           Col1   Col2
           =====  =====
           v1     v2
           =====  =====
        """,
    )
    entries = _document.find_tables(p)
    assert len(entries) == 1
    e = entries[0]
    assert e.kind == "table"
    assert e.caption == "Simple Wrapped"
    assert e.dims == (2, 2)
    assert e.lineno == 4
