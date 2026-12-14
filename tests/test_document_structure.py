# Copyright (C) 2026 Maxime P. DEMENTYEV
# SPDX-License-Identifier: GPL-3.0-only
# Document structure discovery and outline tests — check_rst project

from __future__ import annotations

import itertools
import json
import textwrap
from typing import TYPE_CHECKING, Any

import docutils.nodes
import docutils.parsers.rst
import docutils.parsers.rst.directives
import docutils.parsers.rst.roles
import docutils.parsers.rst.states
import pytest
from _support import _GOOD_BLOCK, _rst
from docutils.parsers.rst.directives.admonitions import Note

from check_rst import cli
from check_rst.cli import _document, _formatting, _lint, _sphinx

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from _support import BuildSphinxEnv


@pytest.mark.integration
def test_outline_overline_underline_title(tmp_path: Path) -> None:
    """A top-level overline+underline title is depth 1, char is the adornment used."""
    p = _rst(
        tmp_path,
        """\
        #######
        Root
        #######

        Some text.
        """,
    )
    entries = _document.build_outline(p)
    assert len(entries) == 1
    entry = entries[0]
    assert entry.lineno == 2
    assert entry.source_start == 1
    assert str(entry) == "1-5:#o Root"
    assert entry.depth == 1
    assert entry.char == "#"
    assert entry.title == "Root"


@pytest.mark.integration
def test_outline_nested_nesting_depth(tmp_path: Path) -> None:
    """Depth reflects this document's own nesting order, not the project's
    canonical hierarchy position of the adornment character."""
    p = _rst(
        tmp_path,
        """\
        Abc
        ***

        Some text.

        Xyz
        ===

        Another text.
        """,
    )
    entries = _document.build_outline(p)
    assert [(e.lineno, e.depth, e.char, e.title) for e in entries] == [
        (1, 1, "*", "Abc"),
        (6, 2, "=", "Xyz"),
    ]
    assert [entry.source_start for entry in entries] == [1, 6]


@pytest.mark.integration
def test_outline_does_not_claim_previous_adjacent_underline_as_overline(tmp_path: Path) -> None:
    """Parsed ownership disambiguates identical neighboring adornments."""
    p = _rst(
        tmp_path,
        """\
        First
        =====
        Third
        =====
        """,
    )

    entries = _document.build_outline(p)

    assert [entry.source_start for entry in entries] == [1, 3]


@pytest.mark.integration
def test_bare_outline_exposes_include_boundary_and_foreign_blocks(tmp_path: Path) -> None:
    """Bare Docutils mode uses the same physical ownership model as Sphinx."""
    root = tmp_path / "index.rst"
    root.write_text("Index\n=====\n\n.. include:: fragment.rst\n", encoding="utf-8")
    (tmp_path / "fragment.rst").write_text(
        "Included\n--------\n\n.. note:: Included note.\n",
        encoding="utf-8",
    )
    document = _document.Document(root, tmp_path)

    included = next(entry for entry in document.outline if entry.title == "Included")
    assert included.provenance is not None
    assert included.provenance.source == "fragment.rst"
    assert str(document.includes[0]) == '    4: include "fragment.rst" (parsed)'
    assert str(document.admonitions[0]).lstrip().startswith("fragment.rst:4: admonition")
    assert document.comments == []  # the invisible include marker is not author content


@pytest.mark.integration
def test_outline_label_in_include_keeps_fragment_line_coordinates(tmp_path: Path) -> None:
    root = tmp_path / "index.rst"
    root.write_text("Index\n=====\n\n.. include:: fragment.rst\n", encoding="utf-8")
    (tmp_path / "fragment.rst").write_text(".. _fragment-label:\n\nFragment\n--------\n", encoding="utf-8")

    document = _document.Document(root, tmp_path)
    section = next(entry for entry in document.outline if entry.title == "Fragment")

    assert section.provenance is not None
    assert section.provenance.source == "fragment.rst"
    assert section.labels == (("fragment-label", 1),)


@pytest.mark.integration
def test_bare_outline_reads_included_adornment_with_declared_encoding(tmp_path: Path) -> None:
    """Physical source recovery must use the include directive's encoding."""
    root = tmp_path / "index.rst"
    root.write_text(
        "Index\n=====\n\n.. include:: fragment.rst\n   :encoding: latin-1\n",
        encoding="utf-8",
    )
    (tmp_path / "fragment.rst").write_bytes("Café\n----\n".encode("latin-1"))

    included = next(entry for entry in _document.Document(root, tmp_path).outline if entry.title == "Café")

    assert included.char == "-"


@pytest.mark.integration
def test_bare_outline_strips_utf8_bom_from_included_heading(tmp_path: Path) -> None:
    """An included file gets the same BOM normalization as a root document."""
    root = tmp_path / "index.rst"
    root.write_text("Index\n=====\n\n.. include:: fragment.rst\n", encoding="utf-8")
    (tmp_path / "fragment.rst").write_bytes(b"\xef\xbb\xbfIncluded\n--------\n")

    included = _document.Document(root, tmp_path).outline[1]

    assert included.title == "Included"
    assert included.char == "-"


@pytest.mark.integration
def test_composition_preserves_unknown_line_inside_clipped_include(tmp_path: Path) -> None:
    """The line-0 sentinel is not a logical line to shift by the clip offset."""
    root = tmp_path / "index.rst"
    fragment = tmp_path / "fragment.rst"
    root.write_text(
        "Index\n=====\n\n.. include:: fragment.rst\n   :start-line: 2\n",
        encoding="utf-8",
    )
    fragment.write_text("discarded\ndiscarded\nIncluded text.\n", encoding="utf-8")
    document = _document.Document(root, tmp_path)
    generated = docutils.nodes.paragraph("", "Generated without a source coordinate")
    generated.source = str(fragment)
    document.doctree += generated

    lineno, _lines, provenance = document.source_context(generated)

    assert provenance is not None
    assert provenance.source == "fragment.rst"
    assert lineno == 0


@pytest.mark.integration
def test_composition_preserves_empty_include_endpoint(tmp_path: Path) -> None:
    """A real endpoint of zero is distinct from an unknown endpoint."""
    root = tmp_path / "index.rst"
    fragment = tmp_path / "fragment.rst"
    root.write_text(
        "Index\n=====\n\n.. include:: fragment.rst\n   :end-line: 0\n",
        encoding="utf-8",
    )
    fragment.write_text("not selected\n", encoding="utf-8")
    document = _document.Document(root, tmp_path)
    _node, site, owner, _record = document.composition.include_nodes[0]
    provenance = document.composition.included_provenance(site, owner)

    assert site.end_line == 0
    assert document.composition.source_end(provenance, ["not selected"]) == 0


@pytest.mark.integration
def test_single_top_level_uses_included_heading_source(tmp_path: Path) -> None:
    """An included peer title is an effective second title at its physical source."""
    root = tmp_path / "index.rst"
    root.write_text(
        "#####\nIndex\n#####\n\n.. include:: fragment.rst\n",
        encoding="utf-8",
    )
    fragment = tmp_path / "fragment.rst"
    fragment.write_text("########\nIncluded\n########\n", encoding="utf-8")

    findings = _formatting.check_single_top_level(
        root,
        doc=_document.Document(root, tmp_path),
    )

    assert len(findings) == 1
    assert findings[0].severity == "ERROR"
    assert findings[0].source == "fragment.rst"
    assert findings[0].lineno == 2
    assert "Included" in findings[0].text


@pytest.mark.integration
def test_cli_single_top_level_include_uses_compiler_style_physical_location(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "index.rst"
    root.write_text(
        "#######\nIndex\n#######\n\n.. include:: fragment.rst\n",
        encoding="utf-8",
    )
    (tmp_path / "fragment.rst").write_text(
        "##########\nIncluded\n##########\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "sys.argv",
        ["check_rst", "check", "--skip-fixable", str(root)],
    )

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 1
    output = capsys.readouterr().out
    assert "fragment.rst:2: ERROR: second effective top-level title 'Included'" in output


@pytest.mark.integration
def test_outline_sibling_depth_resets_after_nested_child(tmp_path: Path) -> None:
    """A sibling section after a nested child must return to the parent's depth."""
    p = _rst(
        tmp_path,
        """\
        Chapter One
        ===========

        Some text.

        Sub A
        -----

        More.

        Chapter Two
        ===========

        Other text.
        """,
    )
    entries = _document.build_outline(p)
    assert [(e.depth, e.title) for e in entries] == [
        (1, "Chapter One"),
        (2, "Sub A"),
        (1, "Chapter Two"),
    ]


@pytest.mark.integration
def test_outline_empty_for_file_with_no_sections(tmp_path: Path) -> None:
    """A file with no section titles at all returns an empty outline."""
    p = _rst(tmp_path, "Just a plain paragraph, no headings.\n")
    assert _document.build_outline(p) == []


@pytest.mark.integration
def test_outline_str_format(tmp_path: Path) -> None:
    """str() of an entry matches the documented '{line}: Level {depth} (char): {title}' shape."""
    p = _rst(
        tmp_path,
        """\
        Abc
        ***

        Some text.

        Xyz
        ===

        Another text.
        """,
    )
    entries = _document.build_outline(p)
    # Lean format: line range, adornment char, title — depth is the
    # indentation (4 spaces per level); the char was omitted 2026-07-18
    # ("lives in the legend, not on every entry"), reversed 2026-07-20
    # after repeated real mistakes picking the wrong char for a new
    # heading — every entry now states its own char directly.
    assert str(entries[0]) == "1-9:*u Abc [1 subsection]"
    assert str(entries[1]) == "    6-9:=u Xyz"


@pytest.mark.integration
def test_outline_non_preferred_char_shown_not_placeholder(tmp_path: Path) -> None:
    """A heading using a valid-but-non-preferred adornment char (e.g. '~')
    now shows the real character, not the old '?' placeholder — this is
    the original real-corpus finding (downstream-project/docs/product-gui/
    product-yocto-readme.rst uses '~' as a heading underline) that this
    whole widened-recognition change exists to fix."""
    p = _rst(
        tmp_path,
        """\
        Title
        ~~~~~

        Some text.
        """,
    )
    entries = _document.build_outline(p)
    assert len(entries) == 1
    assert entries[0].char == "~"


@pytest.mark.integration
def test_code_blocks_language_and_no_language(
    build_sphinx_env: BuildSphinxEnv,
) -> None:
    """A code-block with a language and one without a-language-but-with-a-
    Sphinx-only-option (:caption:) are both found — the second is exactly
    the case that motivated this whole phase: bare docutils silently misses
    it, a real Sphinx env resolves it to the project's default highlight
    language instead of crashing or vanishing."""
    env, docname = build_sphinx_env(
        """\
        Title
        =====

        .. code-block::
           :caption: Adding code block sample

           commit 61e2bee8fd
           Author: X

        .. code-block:: bash

           echo hi
        """
    )
    entries = _sphinx.find_code_blocks(env, docname)
    assert [e.language for e in entries] == ["default", "bash"]


@pytest.mark.integration
def test_code_blocks_plain_literal_and_parsed_literal_excluded(
    build_sphinx_env: BuildSphinxEnv,
) -> None:
    """A plain '::' literal block and '.. parsed-literal::' are not code-blocks."""
    env, docname = build_sphinx_env(
        """\
        Title
        =====

        A plain literal block::

           just literal text, not a directive

        .. parsed-literal::

           *parsed* literal
        """
    )
    assert _sphinx.find_code_blocks(env, docname) == []


@pytest.mark.integration
def test_code_blocks_depth_matches_enclosing_section(
    build_sphinx_env: BuildSphinxEnv,
) -> None:
    """A code-block's depth is one level deeper than the section it's inside."""
    env, docname = build_sphinx_env(
        """\
        Chapter One
        ===========

        Sub A
        -----

        .. code-block:: python

           pass
        """
    )
    entries = _sphinx.find_code_blocks(env, docname)
    assert len(entries) == 1
    assert entries[0].depth == 3  # Chapter One=1, Sub A=2, code-block=3


@pytest.mark.integration
def test_code_blocks_nested_fake_marker_not_double_counted(
    build_sphinx_env: BuildSphinxEnv,
) -> None:
    """A '.. code-block::' line quoted as example text inside a real
    code-block must not be counted as a second, separate entry — Sphinx
    never re-parses literal content, so this must stay at exactly one."""
    env, docname = build_sphinx_env(
        """\
        Title
        =====

        .. code-block:: rst

           .. code-block:: python

              print("hi")

        Text after.
        """
    )
    entries = _sphinx.find_code_blocks(env, docname)
    assert len(entries) == 1
    assert entries[0].language == "rst"


@pytest.mark.integration
def test_code_blocks_with_linenos_option_still_found(
    build_sphinx_env: BuildSphinxEnv,
) -> None:
    """A code-block carrying a Sphinx-only option (:linenos:) alongside an
    explicit language is still detected — no crash, no silent miss."""
    env, docname = build_sphinx_env(
        """\
        Title
        =====

        .. code-block:: python
           :linenos:

           pass
        """
    )
    entries = _sphinx.find_code_blocks(env, docname)
    assert len(entries) == 1
    assert entries[0].language == "python"


@pytest.mark.integration
def test_code_blocks_str_format(
    build_sphinx_env: BuildSphinxEnv,
) -> None:
    """str() matches the documented '{line}: code-block (lang): preview' shape."""
    env, docname = build_sphinx_env(
        """\
        Title
        =====

        .. code-block:: bash

           echo hi
        """
    )
    entries = _sphinx.find_code_blocks(env, docname)
    assert str(entries[0]) == "    4: code-block (bash): echo hi"


@pytest.mark.integration
def test_code_blocks_preview_whitespace_collapsed(
    build_sphinx_env: BuildSphinxEnv,
) -> None:
    """The real (Sphinx AST) detector's preview collapses multi-line content
    to one space-joined line, same contract as the heuristic detector."""
    env, docname = build_sphinx_env(
        """\
        Title
        =====

        .. code-block:: python

           x = 1
           y   =    2
        """
    )
    entries = _sphinx.find_code_blocks(env, docname)
    assert entries[0].preview == "x = 1 y = 2"


@pytest.mark.integration
def test_heuristic_code_blocks_short_alias_code_detected(tmp_path: Path) -> None:
    """'.. code::' (the short alias) must be detected, not just the long
    '.. code-block::' form — confirmed by direct testing that a real Sphinx
    env treats both identically (same 'language' attribute on the node),
    and that a real project (downstream-project/docs) uses '.. code::'
    exclusively: the original regex matched 0 of 75 real code-blocks
    there because it only recognized the long form."""
    p = _rst(
        tmp_path,
        """\
        Title
        =====

        .. code:: bash

           echo hi
        """,
    )
    entries = _document.find_code_blocks_heuristic(p)
    assert len(entries) == 1
    assert entries[0].language == "bash"


@pytest.mark.integration
def test_heuristic_code_blocks_sourcecode_alias_detected(tmp_path: Path) -> None:
    """'.. sourcecode::' is a third alias Sphinx treats identically to
    'code-block' (confirmed by direct testing) and must also be detected."""
    p = _rst(
        tmp_path,
        """\
        Title
        =====

        .. sourcecode:: python

           print("hi")
        """,
    )
    entries = _document.find_code_blocks_heuristic(p)
    assert len(entries) == 1
    assert entries[0].language == "python"


@pytest.mark.integration
def test_heuristic_code_blocks_capitalized_directive_detected(tmp_path: Path) -> None:
    """Docutils resolves directive names case-insensitively (confirmed:
    directive lookup normalizes the name via .lower() before the registry
    match), so '.. Code-Block::' is exactly as valid RST as
    '.. code-block::' and must not silently vanish from the heuristic scan
    just because the raw text uses different letter casing."""
    p = _rst(
        tmp_path,
        """\
        Title
        =====

        .. Code-Block:: bash

           echo hi
        """,
    )
    entries = _document.find_code_blocks_heuristic(p)
    assert len(entries) == 1
    assert entries[0].language == "bash"


@pytest.mark.integration
def test_heuristic_code_blocks_language_and_bare(tmp_path: Path) -> None:
    """A code-block with a language and a bare one (no language, no options)
    are both found, in order. language is None for the bare one — heuristic
    mode has no conf.py to resolve a default highlight_language against, and
    must not pretend to know one."""
    p = _rst(
        tmp_path,
        """\
        Title
        =====

        .. code-block:: bash

           echo hi

        .. code-block::

           no language here
        """,
    )
    entries = _document.find_code_blocks_heuristic(p)
    assert [e.language for e in entries] == ["bash", None]


@pytest.mark.integration
def test_heuristic_code_blocks_follow_clipped_include_composition(tmp_path: Path) -> None:
    """Bare recovery scans each parsed include occurrence in composed order."""
    root = tmp_path / "index.rst"
    root.write_text(
        """\
Root
====

.. code-block:: text

   before

.. include:: fragment.rst
   :start-after: START
   :end-before: STOP

.. code-block:: text

   after
""",
        encoding="utf-8",
    )
    (tmp_path / "fragment.rst").write_text(
        """\
.. code-block:: excluded-before

   no

START
Included
--------

.. code-block:: python
   :caption: Parsed only by Sphinx

   print("included")
STOP

.. code-block:: excluded-after

   no
""",
        encoding="utf-8",
    )

    entries = _document.find_code_blocks_heuristic(root, _document.Document(root, tmp_path))

    assert [entry.language for entry in entries] == ["text", "python", "text"]
    included = entries[1]
    assert included.lineno == 9
    assert included.end == 12
    assert included.depth == 3
    assert included.preview == 'print("included")'
    assert included.provenance is not None
    assert included.provenance.source == "fragment.rst"


@pytest.mark.integration
def test_heuristic_code_blocks_with_caption_no_language_still_found(
    tmp_path: Path,
) -> None:
    """A code-block with a Sphinx-only option (:caption:) and no language —
    the exact case bare docutils silently drops entirely — is still found:
    this is the whole reason the heuristic exists."""
    p = _rst(
        tmp_path,
        """\
        Title
        =====

        .. code-block::
           :caption: Adding code block sample

           commit 61e2bee8fd
           Author: X
        """,
    )
    entries = _document.find_code_blocks_heuristic(p)
    assert len(entries) == 1
    assert entries[0].language is None


@pytest.mark.integration
def test_heuristic_code_blocks_with_linenos_option_still_found(tmp_path: Path) -> None:
    """A code-block carrying :linenos: alongside an explicit language is
    still found and its language is still read correctly."""
    p = _rst(
        tmp_path,
        """\
        Title
        =====

        .. code-block:: python
           :linenos:

           pass
        """,
    )
    entries = _document.find_code_blocks_heuristic(p)
    assert len(entries) == 1
    assert entries[0].language == "python"


@pytest.mark.integration
def test_heuristic_code_blocks_plain_literal_and_parsed_literal_excluded(
    tmp_path: Path,
) -> None:
    """A plain '::' literal block and '.. parsed-literal::' don't match the
    '.. code-block::' marker at all, so they're excluded same as before."""
    p = _rst(
        tmp_path,
        """\
        Title
        =====

        A plain literal block::

           just literal text, not a directive

        .. parsed-literal::

           *parsed* literal
        """,
    )
    assert _document.find_code_blocks_heuristic(p) == []


@pytest.mark.integration
def test_heuristic_code_blocks_depth_from_build_outline(tmp_path: Path) -> None:
    """depth comes from the nearest preceding heading in build_outline, one
    level deeper — same convention as the real Sphinx-based detector."""
    p = _rst(
        tmp_path,
        """\
        Chapter One
        ===========

        Sub A
        -----

        .. code-block:: python

           pass
        """,
    )
    entries = _document.find_code_blocks_heuristic(p)
    assert len(entries) == 1
    assert entries[0].depth == 3  # Chapter One=1, Sub A=2, code-block=3


@pytest.mark.integration
def test_heuristic_code_blocks_no_preceding_heading_is_depth_1(tmp_path: Path) -> None:
    """A code-block with no heading above it at all is depth 1 (top-level)."""
    p = _rst(
        tmp_path,
        """\
        .. code-block:: bash

           echo hi
        """,
    )
    entries = _document.find_code_blocks_heuristic(p)
    assert len(entries) == 1
    assert entries[0].depth == 1


@pytest.mark.integration
def test_heuristic_code_blocks_nested_fake_marker_is_double_counted(
    tmp_path: Path,
) -> None:
    """KNOWN, ACCEPTED limitation: a '.. code-block::' quoted as example text
    inside another real code-block IS double-counted — there is no AST here
    to guard against it, unlike the real Sphinx-based find_code_blocks. This
    test documents the limitation as a deliberate, reviewed trade-off, not a
    bug to silently fix later without noticing the behavior changed."""
    p = _rst(
        tmp_path,
        """\
        Title
        =====

        .. code-block:: rst

           .. code-block:: python

              print("hi")

        Text after.
        """,
    )
    entries = _document.find_code_blocks_heuristic(p)
    assert len(entries) == 2
    assert [e.language for e in entries] == ["rst", "python"]


@pytest.mark.integration
def test_heuristic_code_blocks_str_format(tmp_path: Path) -> None:
    """str() matches the same '{range}: code-block (lang): preview' shape as the real detector."""
    p = _rst(
        tmp_path,
        """\
        Title
        =====

        .. code-block:: bash

           echo hi
        """,
    )
    entries = _document.find_code_blocks_heuristic(p)
    assert str(entries[0]) == "    4-6: code-block (bash): echo hi"


@pytest.mark.integration
def test_heuristic_code_block_preview_skips_options_and_blank_separator(
    tmp_path: Path,
) -> None:
    """The preview is the block's own CONTENT — the directive's ':caption:'
    option line and the blank separator before the code starts are never
    mistaken for content (Max, 2026-07-20)."""
    p = _rst(
        tmp_path,
        """\
        Title
        =====

        .. code-block:: bash
           :caption: Example
           :linenos:

           echo hi
        """,
    )
    entries = _document.find_code_blocks_heuristic(p)
    assert len(entries) == 1
    assert entries[0].preview == "echo hi"
    assert "Example" not in entries[0].preview


@pytest.mark.integration
def test_heuristic_code_block_preview_whitespace_collapsed(tmp_path: Path) -> None:
    """Leading/trailing indentation and internal multi-space/multi-line gaps
    all collapse to single spaces — cut unnecessary spaces before output
    (Max, 2026-07-20)."""
    p = _rst(
        tmp_path,
        "Title\n=====\n\n.. code-block:: python\n\n    x = 1\n\n    y   =    2\n",
    )
    entries = _document.find_code_blocks_heuristic(p)
    assert len(entries) == 1
    assert entries[0].preview == "x = 1 y = 2"


@pytest.mark.integration
def test_heuristic_code_block_preview_truncated(tmp_path: Path) -> None:
    """The preview is bounded at 74 chars, truncated with '...' — a quick
    identity, not the block's full content."""
    long_line = "x = 1  # " + "word " * 20
    p = _rst(tmp_path, f"Title\n=====\n\n.. code-block:: python\n\n    {long_line}\n")
    entries = _document.find_code_blocks_heuristic(p)
    assert len(entries) == 1
    assert entries[0].preview.endswith("...")
    assert len(entries[0].preview) <= 77


@pytest.mark.integration
def test_adornments_dot_comment_pair_not_title(tmp_path: Path) -> None:
    """Regression: two '..' comment lines around an indented note matched the
    over/title/under shape ('.' is a valid adornment char) and --fix rewrote
    the comment into a dotted section title — a destructive content change.
    docutils parses '..' as a comment marker, never a title adornment."""
    p = _rst(
        tmp_path,
        """\
        ##########
         Chapter
        ##########

        ..
           internal note, not for output
        ..

        Real text.
        """,
    )
    violations = _formatting.check_adornments(p, whole_file=True)
    assert not any("internal note" in v for v in violations)

    # The title block above the comment is deliberately broken, so a diff
    # exists — but the comment itself must only ever appear as unchanged
    # context, never on a +/- line, and no dotted adornment may be added.
    diff = _formatting.diff_structure(p, True)
    changed = [
        line for line in diff.splitlines() if line.startswith(("+", "-")) and not line.startswith(("+++", "---"))
    ]
    assert not any("internal note" in line for line in changed)
    assert not any(set(line[1:]) == {"."} for line in changed)


@pytest.mark.integration
def test_fix_dot_comment_pair_unchanged(tmp_path: Path) -> None:
    """--fix must leave a '..' comment block byte-identical."""
    content = textwrap.dedent("""\
        #########
        Chapter
        #########

        ..
           internal note, not for output
        ..

        Real text.
        """)
    p = tmp_path / "comments.rst"
    p.write_text(content, encoding="utf-8")

    assert _formatting.fix_structure(p, True) is False
    assert p.read_text(encoding="utf-8") == content


@pytest.mark.integration
def test_outline_children_counts(tmp_path: Path) -> None:
    """Every heading reports its number of DIRECT subsections."""
    p = _rst(
        tmp_path,
        """\
        Root
        ####

        Sub A
        *****

        Leaf A1
        =======

        Sub B
        *****
        """,
    )
    entries = _document.build_outline(p)
    assert [(e.title, e.children) for e in entries] == [
        ("Root", 2),
        ("Sub A", 1),
        ("Leaf A1", 0),
        ("Sub B", 0),
    ]


@pytest.mark.integration
def test_outline_str_shows_subsection_count(tmp_path: Path) -> None:
    """str() appends '[N subsection(s)]' for parents; leaves stay unchanged
    — zero-children entries keep the exact historical format."""
    p = _rst(
        tmp_path,
        """\
        Root
        ####

        Sub A
        *****

        Sub B
        *****
        """,
    )
    entries = _document.build_outline(p)
    assert str(entries[0]) == "1-8:#u Root [2 subsections]"
    assert str(entries[1]) == "    4-5:*u Sub A"  # trailing blank trimmed


@pytest.mark.integration
def test_cli_outline_depth_limits_levels(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """--outline-depth N hides deeper headings and reports how many were
    hidden — bounded output, never silent truncation."""
    p = rst_repo / "test.rst"
    p.write_text(
        "Root\n####\n\nSub\n***\n\nDeep\n====\n\nDeeper\n------\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "sys.argv",
        ["check_rst.py", "outline", "--with-findings", "--outline-depth", "2", str(p)],
    )
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out
    assert "Root" in out
    assert "Sub" in out
    # The legend always describes the WHOLE document (Max: "output all
    # information, it's not heavy") — under a depth limit it reveals what
    # exists below the cut, composing with the hidden-entries note; only
    # the entries themselves are trimmed.
    assert "levels: 1 '#u' (1), 2 '*u' (1), 3 '=u' (1), 4 '-u' (1)" in out
    assert "Deep" not in out.replace("Deeper", "").replace("deeper", "")
    assert "Deeper" not in out
    assert "2 deeper entries hidden" in out


@pytest.mark.integration
def test_cli_outline_depth_hides_deep_code_blocks(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The depth limit applies to code-block entries too — they carry the
    same nesting depth as headings.  Runs with --quiet (composition of the
    two flags), which also keeps the Phase 2 banner's own 'code-block'
    wording out of the assertion's way."""
    p = rst_repo / "test.rst"
    p.write_text(
        "Root\n####\n\nSub\n***\n\n.. code-block:: python\n\n    x = 1\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "sys.argv",
        [
            "check_rst.py",
            "outline",
            "--with-findings",
            "--quiet",
            "--outline-depth",
            "2",
            str(p),
        ],
    )
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out
    assert "Sub" in out
    assert "code-block" not in out
    assert "1 deeper entry hidden" in out


@pytest.mark.integration
def test_cli_outline_legend_line_replaces_per_entry_level_info(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The depth-to-char mapping is per-document constant (docutils fixes a
    char's level at first appearance), so --outline states it ONCE in a
    legend line instead of repeating 'Level N (c)' on every entry (Max,
    2026-07-18: 'too many Level N').  Depth stays recoverable from a lone
    grepped line via its indentation — 4 spaces per level.  The char
    itself, however, IS repeated on every entry again since 2026-07-20
    (reversed: picking the right char for a NEW heading needs it directly,
    not cross-referenced against the legend) — this test's name predates
    that reversal but still pins the legend's own dedup, which stands."""
    p = rst_repo / "test.rst"
    p.write_text(
        "Root\n####\n\nSub A\n*****\n\nDeep\n====\n\nSub B\n*****\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("sys.argv", ["check_rst.py", "outline", "--with-findings", "--quiet", str(p)])
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out
    assert "levels: 1 '#u' (1), 2 '*u' (2), 3 '=u' (1)" in out
    assert "Level" not in out.replace("levels:", "")
    assert "  1-11:#u Root [2 subsections]" in out
    assert "      4-8:*u Sub A [1 subsection]" in out
    assert "          7-8:=u Deep" in out


@pytest.mark.integration
def test_cli_outline_legend_shows_total_sections(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The levels legend also states the document's total section count —
    a plain sum of the per-level counts, so a reader doesn't have to add
    '1 + 2 + 1' by hand (Max, 2026-07-20)."""
    p = rst_repo / "test.rst"
    p.write_text(
        "Root\n####\n\nSub A\n*****\n\nDeep\n====\n\nSub B\n*****\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("sys.argv", ["check_rst.py", "outline", "--with-findings", "--quiet", str(p)])
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out
    assert ("levels: 1 '#u' (1), 2 '*u' (2), 3 '=u' (1), 4 sections total; next free section char: '-'") in out


@pytest.mark.integration
def test_cli_outline_blocks_summary_line(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Apart from levels (sections), --outline also reports the document's
    total code-block and blockquote counts (Max, 2026-07-20) — a single
    summary line, singular/plural worded, shown only when either exists."""
    p = rst_repo / "test.rst"
    p.write_text(
        "Root\n####\n\n"
        ".. code-block:: bash\n\n   echo one\n\n"
        ".. code-block:: bash\n\n   echo two\n\n"
        "He wrote:\n\n    Quoted line.\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "sys.argv",
        ["check_rst.py", "outline", "--with-findings", "--verbose", str(p)],
    )
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out
    assert "blocks: 2 code blocks, 1 blockquote" in out


@pytest.mark.integration
def test_cli_outline_blocks_summary_absent_without_blocks(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """No code-blocks or blockquotes anywhere: the 'blocks:' line is
    omitted entirely, matching the 'levels:' line's own guard when there
    are no sections."""
    p = rst_repo / "test.rst"
    p.write_text("Root\n####\n\nJust a plain paragraph.\n", encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["check_rst.py", "outline", "--with-findings", "--quiet", str(p)])
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out
    assert "blocks:" not in out


@pytest.mark.integration
def test_cli_outline_section_bracket_shows_cumulative_code_and_quote_counts(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A section's bracket note counts code-blocks/blockquotes CUMULATIVELY
    — everything in its line range, including its subsections' own content
    (Max, 2026-07-20: chose whole-subtree totals over direct-children-only).
    Root's own text has none directly, but its subsection's code-block and
    blockquote roll up into Root's count."""
    p = rst_repo / "test.rst"
    p.write_text(
        "Root\n####\n\nSub\n***\n\n.. code-block:: bash\n\n   echo hi\n\nHe wrote:\n\n    Quoted line.\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("sys.argv", ["check_rst.py", "outline", "--with-findings", "--quiet", str(p)])
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out
    root_line = next(ln for ln in out.splitlines() if "Root" in ln)
    sub_line = next(ln for ln in out.splitlines() if "Sub" in ln and "Root" not in ln)
    assert "[1 subsection, 1 code block, 1 blockquote]" in root_line
    assert "[1 code block, 1 blockquote]" in sub_line


@pytest.mark.integration
def test_block_quotes_found_with_preview_and_depth(tmp_path: Path) -> None:
    p = _rst(
        tmp_path,
        """\
        Title
        =====

        Intro paragraph.

            **The Parsing Bug** — quoted answer.

        Sub
        ---

        He wrote:

            Short quote.
        """,
    )
    entries = _document.find_block_quotes(p)
    assert [(e.lineno, e.depth) for e in entries] == [(6, 2), (13, 3)]
    assert entries[0].preview.startswith("The Parsing Bug")
    assert entries[1].preview == "Short quote."


@pytest.mark.integration
def test_block_quotes_no_preceding_heading_is_depth_1(tmp_path: Path) -> None:
    """A blockquote with no enclosing section at all is depth 1 (top-level),
    same convention as test_heuristic_code_blocks_no_preceding_heading_is_depth_1."""
    p = _rst(
        tmp_path,
        """\
        Intro paragraph, no title above it at all.

            A quote with no enclosing section.
        """,
    )
    entries = _document.find_block_quotes(p)
    assert len(entries) == 1
    assert entries[0].depth == 1


@pytest.mark.integration
def test_block_quote_preview_truncated(tmp_path: Path) -> None:
    """The preview is a LIMITED beginning — one collapsed line, truncated
    with '...' — a quick identity, not the quote's content."""
    long_text = "word " * 40
    p = _rst(tmp_path, f"Intro.\n\n    {long_text}\n")
    entries = _document.find_block_quotes(p)
    assert len(entries) == 1
    assert entries[0].preview.endswith("...")
    assert len(entries[0].preview) <= 77


@pytest.mark.integration
def test_block_quote_str_format(tmp_path: Path) -> None:
    p = _rst(tmp_path, "Intro.\n\n    Quoted line.\n")
    entries = _document.find_block_quotes(p)
    assert str(entries[0]) == '3: blockquote "Quoted line."'


@pytest.mark.integration
def test_block_quote_nested_quote_single_entry(tmp_path: Path) -> None:
    """A quote within a quote reports once — the outer entry's preview
    already covers the subtree; a second entry would double-count."""
    p = _rst(tmp_path, "Intro.\n\n    Outer quote.\n\n        Inner quote.\n")
    entries = _document.find_block_quotes(p)
    assert len(entries) == 1
    assert entries[0].preview.startswith("Outer quote.")


@pytest.mark.integration
def test_block_quote_in_literal_block_not_reported(tmp_path: Path) -> None:
    """Indented text inside a real code-block is literal content, never
    parsed as a blockquote — automatic, pinned."""
    p = _rst(tmp_path, ".. code:: text\n\n    looks like\n\n        a quote\n")
    assert _document.find_block_quotes(p) == []


@pytest.mark.integration
def test_cli_outline_includes_blockquotes_in_order(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    p = rst_repo / "test.rst"
    p.write_text(
        "#######\nTitle\n#######\n\nHe wrote:\n\n    Quoted answer text.\n\nAfter.\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("sys.argv", ["check_rst.py", "outline", "--with-findings", "--quiet", str(p)])
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out
    assert 'blockquote "Quoted answer text."' in out
    assert out.index("1-9:#o Title") < out.index('blockquote "Quoted answer text."')


@pytest.mark.integration
def test_cli_outline_depth_trims_blockquotes_too(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    p = rst_repo / "test.rst"
    p.write_text(
        "#######\nTitle\n#######\n\nSub\n***\n\n    Deep quote.\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "sys.argv",
        [
            "check_rst.py",
            "outline",
            "--with-findings",
            "--quiet",
            "--outline-depth",
            "2",
            str(p),
        ],
    )
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out
    # The aggregate legend and the parent section's cumulative bracket both
    # legitimately still mention "blockquote" (Max: totals are never hidden
    # by --outline-depth) — what must actually be absent is the entry
    # ITSELF, i.e. its quoted content.
    assert "Deep quote" not in out
    assert "1 deeper entry hidden" in out


@pytest.mark.integration
def test_cli_outline_only_pure_structure_with_honest_footer(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """--outline-only shows outline + footer, nothing else — but it is a
    DISPLAY filter under the 'trims display, never information' contract:
    findings are still counted in the footer and the exit code stays
    honest."""
    p = rst_repo / "test.rst"
    p.write_text(
        "Title\n#####\n\n**Bold Heading**\n\nHe wrote:\n\n    Quoted.\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("sys.argv", ["check_rst.py", "outline", str(p)])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 1  # the underline-only ERROR still counts
    out = capsys.readouterr().out
    assert "Outline:" in out
    assert "levels: 1 '#u'" in out
    assert 'blockquote "Quoted."' in out
    assert "✗" not in out
    assert "⚠" not in out
    assert "Phase 1" not in out
    assert "1 error(s), 1 warning(s)" in out  # footer keeps the truth


@pytest.mark.integration
def test_cli_outline_only_implies_outline_and_quiet(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """No need to also pass --outline or --quiet — one flag is the point."""
    p = rst_repo / "test.rst"
    p.write_text(_GOOD_BLOCK, encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["check_rst.py", "outline", str(p)])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "Outline:" in out
    assert "3-7:#o Title" in out  # complete heading block and extent (_GOOD_BLOCK)
    assert "Phase 2" not in out


@pytest.mark.integration
def test_cli_outline_only_composes_with_outline_depth(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    p = rst_repo / "test.rst"
    p.write_text("Root\n####\n\nSub\n***\n\nDeep\n====\n", encoding="utf-8")
    monkeypatch.setattr(
        "sys.argv",
        ["check_rst.py", "outline", "--outline-depth", "2", str(p)],
    )
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out
    assert "levels: 1 '#u' (1), 2 '*u' (1), 3 '=u' (1)" in out
    assert "Deep" not in out
    assert "1 deeper entry hidden" in out


@pytest.mark.integration
def test_admonitions_named_kind_no_title(tmp_path: Path) -> None:
    p = _rst(
        tmp_path,
        """\
        Title
        =====

        .. important::

           If you read nothing else: check the outline first.
        """,
    )
    entries = _document.find_admonitions(p)
    assert len(entries) == 1
    e = entries[0]
    assert e.kind == "important"
    assert e.title is None
    assert e.preview == "If you read nothing else: check the outline first."
    assert e.lineno == 4  # the directive's own line


@pytest.mark.integration
def test_admonitions_generic_form_carries_a_title(tmp_path: Path) -> None:
    p = _rst(
        tmp_path,
        """\
        Title
        =====

        .. admonition:: Custom Title

           Body text, custom kind.
        """,
    )
    entries = _document.find_admonitions(p)
    assert len(entries) == 1
    assert entries[0].kind == "admonition"
    assert entries[0].title == "Custom Title"
    assert entries[0].preview == "Body text, custom kind."


@pytest.mark.integration
def test_admonitions_all_ten_kinds_recognized(tmp_path: Path) -> None:
    kinds = [
        "attention",
        "caution",
        "danger",
        "error",
        "hint",
        "important",
        "note",
        "tip",
        "warning",
    ]
    body = "Title\n=====\n\n" + "\n\n".join(f".. {k}::\n\n   Body for {k}." for k in kinds)
    p = _rst(tmp_path, body)
    entries = _document.find_admonitions(p)
    assert [e.kind for e in entries] == kinds


@pytest.mark.integration
def test_admonitions_preview_collapsed_and_truncated(tmp_path: Path) -> None:
    long_body = " ".join(f"word{i}" for i in range(30))
    p = _rst(
        tmp_path,
        f"Title\n=====\n\n.. note::\n\n   {long_body}\n",
    )
    preview = _document.find_admonitions(p)[0].preview
    assert preview.endswith("...")
    assert len(preview) <= _document._OUTLINE_PREVIEW_LEN + 3


@pytest.mark.integration
def test_admonitions_depth_counts_enclosing_sections(tmp_path: Path) -> None:
    p = _rst(
        tmp_path,
        """\
        Root
        ####

        Sub
        ***

        .. note::

           Nested under Sub.
        """,
    )
    e = _document.find_admonitions(p)[0]
    assert e.depth == 3  # Root=1, Sub=2, admonition=3 — same convention as tables


@pytest.mark.integration
def test_cli_outline_admonitions_counted_in_blocks_legend_and_section_brackets(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    p = rst_repo / "test.rst"
    p.write_text(
        "Title\n#####\n\n.. important::\n\n   Read this.\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "sys.argv",
        ["check_rst.py", "outline", "--with-findings", "--verbose", str(p)],
    )
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out
    assert "blocks: 1 admonition" in out
    assert "[1 admonition]" in out  # the enclosing Title section's own bracket count
    assert "admonition (important): Read this." in out


@pytest.mark.integration
def test_cli_json_admonitions(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    p = rst_repo / "test.rst"
    p.write_text(
        "Title\n#####\n\n.. admonition:: Custom\n\n   Body.\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("sys.argv", ["check_rst.py", "check", "--format=json", str(p)])
    with pytest.raises(SystemExit):
        cli.main()
    data = json.loads(capsys.readouterr().out)
    admonitions = data["files"][0]["admonitions"]
    assert len(admonitions) == 1
    assert admonitions[0]["kind"] == "admonition"
    assert admonitions[0]["title"] == "Custom"
    assert admonitions[0]["preview"] == "Body."


@pytest.mark.integration
def test_comments_found_with_preview_and_depth(tmp_path: Path) -> None:
    p = _rst(
        tmp_path,
        """\
        Title
        =====

        .. An ordinary comment, not a directive typo.
        """,
    )
    entries = _document.find_comments(p)
    assert len(entries) == 1
    e = entries[0]
    assert e.preview == "An ordinary comment, not a directive typo."
    assert e.lineno == 4  # the comment's own line
    assert e.depth == 2  # Title=1, comment=2
    assert e.suspicious is False


@pytest.mark.integration
@pytest.mark.parametrize(
    ("source", "expected_end"),
    [
        (".. one line\n\nAfter.\n", 1),
        (".. first\n   second\n   third\n\nAfter.\n", 3),
        (".. code: bash\n\n   echo hi\n   echo two\n\nAfter.\n", 4),
        ("..\n   body\n   two\n\nAfter.\n", 3),
        ("..\n", 1),
    ],
)
def test_comments_report_their_exact_physical_extent(
    tmp_path: Path,
    source: str,
    expected_end: int,
) -> None:
    p = _rst(tmp_path, source)

    entry = _document.find_comments(p)[0]

    assert (entry.lineno, entry.end) == (1, expected_end)


@pytest.mark.integration
def test_consecutive_comments_keep_distinct_source_lines(tmp_path: Path) -> None:
    p = _rst(tmp_path, ".. first\n\n.. second\n\nAfter.\n")

    entries = _document.find_comments(p)

    assert [(entry.lineno, entry.end, entry.preview) for entry in entries] == [
        (1, 1, "first"),
        (3, 3, "second"),
    ]


@pytest.mark.integration
def test_included_comment_keeps_fragment_source_range(tmp_path: Path) -> None:
    root = tmp_path / "index.rst"
    root.write_text("Index\n=====\n\n.. include:: fragment.rst\n", encoding="utf-8")
    (tmp_path / "fragment.rst").write_text(".. first\n   second\n\nTail.\n", encoding="utf-8")

    entry = _document.Document(root, tmp_path).comments[0]

    assert (entry.lineno, entry.end) == (1, 2)
    assert entry.provenance is not None
    assert entry.provenance.source == "fragment.rst"


_GRID_CELL_COMMENTS = textwrap.dedent("""\
    ####
    T
    ####

    Para.

    +------------------+-------+
    | .. note: in cell | plain |
    |                  |       |
    | text             | x     |
    +------------------+-------+
    | row2             | .. c: |
    |                  |       |
    |                  |  body |
    +------------------+-------+
    | .. d: spanning both      |
    +------------------+-------+
    | row4             | .. e: |
    +------------------+-------+

    After.
    """)


def _tables_carry_lines(document: _document.Document) -> bool:
    """Return whether Docutils gave any of the document's tables a line."""
    return any(isinstance(table.line, int) for table in document.doctree.findall(docutils.nodes.table))


def _cell_comments_are_approximate(document: _document.Document) -> bool:
    """Return whether every table-cell comment fell back to an approximate line."""
    _ = document.comments
    return all(
        id(comment) in document._approximate_comments
        for comment in document.doctree.findall(docutils.nodes.comment)
        if _document._nearest_ancestor(comment, docutils.nodes.table) is not None
    )


@pytest.mark.integration
def test_grid_table_cell_comments_report_their_content_lines(tmp_path: Path) -> None:
    """Docutils gives a comment inside a table cell no location, and the
    nearest located ancestor is the table's top border.  Each comment must
    report the physical lines of its own cell content instead.  Without a
    table line proving that border they are approximate (CR-30)."""
    document = _document.Document(_rst(tmp_path, _GRID_CELL_COMMENTS), tmp_path)

    if not _tables_carry_lines(document):
        assert _cell_comments_are_approximate(document)
        return
    assert [(entry.lineno, entry.end) for entry in document.comments] == [(8, 8), (12, 14), (16, 16), (18, 18)]


@pytest.mark.integration
def test_grid_table_comment_location_ignores_docutils_source_metadata(tmp_path: Path) -> None:
    """Docutils releases may attach the root filename to nested comments."""
    document = _document.Document(_rst(tmp_path, _GRID_CELL_COMMENTS), tmp_path)
    for comment in document.doctree.findall(docutils.nodes.comment):
        comment.source = str(document.path)

    if not _tables_carry_lines(document):
        assert _cell_comments_are_approximate(document)
        return
    assert [(entry.lineno, entry.end) for entry in document.comments] == [(8, 8), (12, 14), (16, 16), (18, 18)]


@pytest.mark.integration
def test_grid_table_comment_location_without_docutils_table_metadata(tmp_path: Path) -> None:
    """Exercise the fail-closed path with table line and source removed.

    Without them nothing proves which physical table holds a comment, so
    every cell comment is approximate rather than recovered by position
    (CR-30; exact recovery remains deferred as CR-30b)."""
    document = _document.Document(_rst(tmp_path, _GRID_CELL_COMMENTS), tmp_path)
    for table in document.doctree.findall(docutils.nodes.table):
        table.line = None
        table.source = None
    _ = document.comments

    cell_comments = [
        comment
        for comment in document.doctree.findall(docutils.nodes.comment)
        if _document._nearest_ancestor(comment, docutils.nodes.table) is not None
    ]
    assert len(cell_comments) == 4
    assert all(id(comment) in document._approximate_comments for comment in cell_comments)


@pytest.mark.integration
def test_indented_grid_and_simple_table_cell_comments_report_content_lines(tmp_path: Path) -> None:
    source = textwrap.dedent("""\
        - item

          +-----------+
          | .. a: one |
          +-----------+

        =====  ==========
        A      .. b: two
        B      text
        =====  ==========
        """)
    document = _document.Document(_rst(tmp_path, source), tmp_path)

    if not _tables_carry_lines(document):
        assert _cell_comments_are_approximate(document)
        return
    assert [(entry.lineno, entry.end) for entry in document.comments] == [(4, 4), (8, 8)]


@pytest.mark.integration
def test_mistyped_directive_in_table_cell_warns_at_cell_line(tmp_path: Path) -> None:
    path = _rst(tmp_path, _GRID_CELL_COMMENTS)
    document = _document.Document(path, tmp_path)
    findings = _lint.check_directives(path, True, doc=document)

    assert [finding.code for finding in findings] == ["directive.mistyped"]
    if not _tables_carry_lines(document):
        assert not findings[0].location_exact
        return
    assert [(finding.lineno, finding.location_exact) for finding in findings] == [(8, True)]


def _modeled_entry_range(document: _document.Document, kind: str) -> tuple[int, int]:
    if kind == "section":
        entry = next(
            (candidate for candidate in document.outline if candidate.provenance is not None),
            document.outline[0],
        )
        return entry.lineno, entry.end
    elif kind == "admonition":
        admonition = document.admonitions[0]
        return admonition.lineno, admonition.end
    elif kind == "block_quote":
        block_quote = document.block_quotes[0]
        return block_quote.lineno, block_quote.end
    elif kind == "comment":
        comment = document.comments[0]
        return comment.lineno, comment.end
    elif kind == "list":
        list_entry = document.lists[0]
        return list_entry.lineno, list_entry.end
    elif kind == "code_block":
        code_block = document.code_blocks_heuristic[0]
        return code_block.lineno, code_block.end
    elif kind == "table":
        table = document.tables[0]
        return table.lineno, table.end
    raise AssertionError(f"unhandled modeled entry kind: {kind}")


@pytest.mark.integration
@pytest.mark.parametrize(
    ("kind", "source", "expected_range"),
    [
        ("section", "Part\n====\n\nBody.\n\nNext\n====\n", (1, 4)),
        ("admonition", ".. note::\n\n   Body.\n\nAfter.\n", (1, 3)),
        ("block_quote", "   Quoted.\n   More.\n\nAfter.\n", (1, 2)),
        ("comment", ".. first\n   second\n\nAfter.\n", (1, 2)),
        ("list", "* First.\n\n  More.\n\nAfter.\n", (1, 3)),
        ("code_block", ".. code-block:: python\n\n   print(1)\n\nAfter.\n", (1, 3)),
        ("table", "+---+---+\n| A | B |\n+===+===+\n| 1 | 2 |\n+---+---+\n\nAfter.\n", (1, 5)),
    ],
)
def test_modeled_entry_ranges_stop_before_following_root_content(
    tmp_path: Path,
    kind: str,
    source: str,
    expected_range: tuple[int, int],
) -> None:
    document = _document.Document(_rst(tmp_path, source), tmp_path)

    assert _modeled_entry_range(document, kind) == expected_range


@pytest.mark.integration
@pytest.mark.parametrize(
    ("kind", "source", "expected_range"),
    [
        ("section", "Part\n====\n\nBody.\n", (1, 4)),
        ("admonition", ".. note::\n\n   Body.\n", (1, 3)),
        ("block_quote", "   Quoted.\n   More.\n", (1, 2)),
        ("comment", ".. first\n   second\n", (1, 2)),
        ("list", "* First.\n\n  More.\n", (1, 3)),
        ("code_block", ".. code-block:: python\n\n   print(1)\n", (1, 3)),
        ("table", "+---+---+\n| A | B |\n+===+===+\n| 1 | 2 |\n+---+---+\n", (1, 5)),
    ],
)
def test_modeled_entry_ranges_keep_included_source_coordinates(
    tmp_path: Path,
    kind: str,
    source: str,
    expected_range: tuple[int, int],
) -> None:
    root = tmp_path / "index.rst"
    root.write_text("Index\n=====\n\n.. include:: fragment.rst\n", encoding="utf-8")
    (tmp_path / "fragment.rst").write_text(source, encoding="utf-8")

    document = _document.Document(root, tmp_path)

    assert _modeled_entry_range(document, kind) == expected_range


@pytest.mark.integration
@pytest.mark.parametrize(
    ("kind", "source", "expected_range"),
    [
        ("admonition", "* item\n\n  .. note::\n\n     Body.\n\nSibling.\n", (3, 5)),
        ("block_quote", "* item\n\n     Quoted.\n     More.\n\nSibling.\n", (3, 4)),
        ("comment", "* item\n\n  .. first\n     second\n\nSibling.\n", (3, 4)),
        (
            "table",
            "* item\n\n  +---+---+\n  | A | B |\n  +===+===+\n  | 1 | 2 |\n  +---+---+\n\nSibling.\n",
            (3, 7),
        ),
    ],
)
def test_nested_entry_ranges_stop_before_container_siblings(
    tmp_path: Path,
    kind: str,
    source: str,
    expected_range: tuple[int, int],
) -> None:
    document = _document.Document(_rst(tmp_path, source), tmp_path)

    assert _modeled_entry_range(document, kind) == expected_range


@pytest.mark.integration
def test_include_directive_range_stops_before_following_content(tmp_path: Path) -> None:
    root = tmp_path / "index.rst"
    root.write_text(".. include:: fragment.rst\n   :start-line: 0\n\nAfter.\n", encoding="utf-8")
    (tmp_path / "fragment.rst").write_text("Included.\n", encoding="utf-8")

    entry = _document.Document(root, tmp_path).includes[0]

    assert (entry.lineno, entry.end) == (1, 2)


@pytest.mark.integration
def test_comments_no_preceding_heading_is_depth_1(tmp_path: Path) -> None:
    """Same top-level convention as
    test_heuristic_code_blocks_no_preceding_heading_is_depth_1 and
    test_block_quotes_no_preceding_heading_is_depth_1."""
    p = _rst(tmp_path, ".. A comment with no enclosing section at all.\n")
    entries = _document.find_comments(p)
    assert len(entries) == 1
    assert entries[0].depth == 1


@pytest.mark.integration
def test_comments_preview_collapsed_and_truncated(tmp_path: Path) -> None:
    long_body = " ".join(f"word{i}" for i in range(30))
    p = _rst(tmp_path, f"Title\n=====\n\n.. {long_body}\n")
    preview = _document.find_comments(p)[0].preview
    assert preview.endswith("...")
    assert len(preview) <= _document._OUTLINE_PREVIEW_LEN + 3


@pytest.mark.integration
def test_comments_suspicious_flag_false_for_todo_comment(tmp_path: Path) -> None:
    """'todo' is deliberately excluded from the heuristic (too common a
    genuine idiom) — the comment is still visible, just not tagged."""
    p = _rst(tmp_path, ".. TODO: fix this later\n")
    e = _document.find_comments(p)[0]
    assert e.suspicious is False
    assert "suspicious" not in str(e)


@pytest.mark.integration
def test_cli_outline_comments_counted_in_blocks_legend_and_section_brackets(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    p = rst_repo / "test.rst"
    p.write_text(
        "Title\n#####\n\n.. code: bash\n\n    echo hi\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "sys.argv",
        ["check_rst.py", "outline", "--with-findings", "--verbose", str(p)],
    )
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out
    assert "blocks: 1 comment" in out
    assert "[1 comment]" in out  # the enclosing Title section's own bracket count
    assert "suspicious" in out


@pytest.mark.integration
def test_cli_json_comments(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    p = rst_repo / "test.rst"
    p.write_text(
        "Title\n#####\n\n.. An ordinary comment.\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("sys.argv", ["check_rst.py", "check", "--format=json", str(p)])
    with pytest.raises(SystemExit):
        cli.main()
    data = json.loads(capsys.readouterr().out)
    comments = data["files"][0]["comments"]
    assert len(comments) == 1
    assert comments[0]["preview"] == "An ordinary comment."
    assert comments[0]["suspicious"] is False


@pytest.mark.integration
def test_lists_bullet_container_and_items(tmp_path: Path) -> None:
    p = _rst(
        tmp_path,
        """\
        Title
        =====

        * First item.
        * Second item.
        * Third item.
        """,
    )
    entries = _document.find_lists(p)
    assert len(entries) == 4  # 1 container + 3 items
    container = entries[0]
    assert container.kind == "bullet"
    assert container.marker == "*"
    assert container.item_count == 3
    assert container.depth == 2
    assert container.lineno == 4
    items = entries[1:]
    assert [i.preview for i in items] == ["First item.", "Second item.", "Third item."]
    assert all(i.depth == 3 and i.item_count is None for i in items)


@pytest.mark.integration
def test_lists_bullet_marker_reflects_actual_bullet_char(tmp_path: Path) -> None:
    p = _rst(tmp_path, "Title\n=====\n\n- One.\n- Two.\n")
    entries = _document.find_lists(p)
    assert all(e.marker == "-" for e in entries)


@pytest.mark.integration
def test_lists_enumerated_arabic_markers(tmp_path: Path) -> None:
    p = _rst(tmp_path, "Title\n=====\n\n1. One.\n2. Two.\n3. Three.\n")
    entries = _document.find_lists(p)
    container, *items = entries
    assert container.kind == "enumerated"
    assert container.marker == "1."
    assert container.item_count == 3
    assert [i.marker for i in items] == ["1.", "2.", "3."]


@pytest.mark.integration
def test_lists_enumerated_auto_number(tmp_path: Path) -> None:
    """'#.' auto-numbering renders as plain arabic digits — docutils never
    stores '#' as the item's own marker, only enumtype='arabic'."""
    p = _rst(tmp_path, "Title\n=====\n\n#. One.\n#. Two.\n")
    entries = _document.find_lists(p)
    _container, *items = entries
    assert [i.marker for i in items] == ["1.", "2."]


@pytest.mark.integration
def test_lists_enumerated_alpha_markers(tmp_path: Path) -> None:
    p = _rst(tmp_path, "Title\n=====\n\na) First.\nb) Second.\n")
    entries = _document.find_lists(p)
    _container, *items = entries
    assert [i.marker for i in items] == ["a)", "b)"]


@pytest.mark.integration
def test_lists_definition_items_standalone_no_container(tmp_path: Path) -> None:
    p = _rst(
        tmp_path,
        """\
        Title
        =====

        Term One
            Definition of term one.
        Term Two
            Definition of term two.
        """,
    )
    entries = _document.find_lists(p)
    assert len(entries) == 2  # no container entry, unlike bullet/enumerated
    assert [e.kind for e in entries] == ["definition", "definition"]
    assert [e.marker for e in entries] == ["Term One", "Term Two"]
    assert [e.preview for e in entries] == [
        "Definition of term one.",
        "Definition of term two.",
    ]
    assert all(e.item_count is None for e in entries)


@pytest.mark.integration
def test_lists_nested_bullet_list_depth_increments(tmp_path: Path) -> None:
    """A sub-list nested inside an item lands one level deeper than that
    item, not merely level with the outer container (the exact bug this
    entry kind's depth formula was caught and fixed for, 2026-07-26)."""
    p = _rst(
        tmp_path,
        """\
        Title
        =====

        * Outer item one.

          * Inner item A.
          * Inner item B.

        * Outer item two.
        """,
    )
    entries = _document.find_lists(p)
    by_lineno = {e.lineno: e for e in entries if e.item_count is not None}
    outer_container = by_lineno[4]
    inner_container = by_lineno[6]
    assert outer_container.depth == 2
    assert inner_container.depth == 4  # outer item (3) + 1, not outer container (2) + 1


@pytest.mark.integration
def test_lists_item_extent_includes_continuation_paragraph(tmp_path: Path) -> None:
    p = _rst(
        tmp_path,
        """\
        Title
        =====

        * First item.
        * Second item.

          Continuation paragraph in second item.

        * Third.
        """,
    )
    entries = _document.find_lists(p)
    items = {e.lineno: e for e in entries if e.item_count is None}
    assert items[5].end == 7  # "Second item." through its continuation paragraph
    assert items[4].end == 4  # single-line item, no continuation


@pytest.mark.integration
def test_lists_preview_collapsed_and_truncated(tmp_path: Path) -> None:
    long_text = " ".join(f"word{i}" for i in range(30))
    p = _rst(tmp_path, f"Title\n=====\n\n* {long_text}\n")
    _container, item = _document.find_lists(p)
    assert item.preview.endswith("...")
    assert len(item.preview) <= _document._OUTLINE_PREVIEW_LEN + 3


@pytest.mark.integration
def test_cli_outline_lists_counted_in_blocks_legend_and_section_brackets(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    p = rst_repo / "test.rst"
    p.write_text("Title\n#####\n\n* One.\n* Two.\n", encoding="utf-8")
    monkeypatch.setattr(
        "sys.argv",
        ["check_rst.py", "outline", "--with-findings", "--verbose", str(p)],
    )
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out
    assert "blocks: 1 list" in out
    assert "[1 list]" in out  # the enclosing Title section's own bracket count
    assert "bullet list ('*', 2 items)" in out


@pytest.mark.integration
def test_cli_outline_depth_hides_list_items_keeps_container(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """--outline-depth trims display, never information (house rule) — the
    container (at the section's own child depth) stays visible even when
    its items (one level deeper) are hidden."""
    p = rst_repo / "test.rst"
    p.write_text("Title\n#####\n\n* One.\n* Two.\n", encoding="utf-8")
    monkeypatch.setattr(
        "sys.argv",
        [
            "check_rst.py",
            "outline",
            "--with-findings",
            "--quiet",
            "--outline-depth",
            "2",
            str(p),
        ],
    )
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out
    assert "bullet list" in out
    assert "One." not in out
    assert "deeper entr" in out  # hidden-entries note, never silent truncation


@pytest.mark.integration
def test_cli_sections_only_hides_leaf_entries_keeps_headings(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    p = rst_repo / "test.rst"
    p.write_text(
        "Title\n#####\n\n* One.\n* Two.\n\n.. code-block:: python\n\n   pass\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "sys.argv",
        [
            "check_rst.py",
            "outline",
            "--with-findings",
            "--quiet",
            "--sections-only",
            str(p),
        ],
    )
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out
    assert "Title" in out
    assert "bullet list" not in out
    assert "One." not in out
    assert "code-block" not in out


@pytest.mark.integration
def test_cli_sections_only_keeps_bracket_counts_and_legend(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A display filter trims display, never information: the section's own
    bracketed subtree count and the verbose blocks: legend still reflect
    the leaf entries that are no longer individually shown."""
    p = rst_repo / "test.rst"
    p.write_text("Title\n#####\n\n* One.\n* Two.\n", encoding="utf-8")
    monkeypatch.setattr(
        "sys.argv",
        [
            "check_rst.py",
            "outline",
            "--with-findings",
            "--verbose",
            "--sections-only",
            str(p),
        ],
    )
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out
    assert "[1 list]" in out
    assert "blocks: 1 list" in out


@pytest.mark.integration
def test_cli_sections_only_hidden_note_wording(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A kind-filtered entry isn't necessarily 'deeper', so the note drops
    that word specifically when --sections-only is involved."""
    p = rst_repo / "test.rst"
    p.write_text("Title\n#####\n\n* One.\n* Two.\n", encoding="utf-8")
    monkeypatch.setattr(
        "sys.argv",
        [
            "check_rst.py",
            "outline",
            "--with-findings",
            "--quiet",
            "--sections-only",
            str(p),
        ],
    )
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out
    assert "entries hidden — --sections-only" in out
    assert "deeper entr" not in out


@pytest.mark.integration
def test_cli_sections_only_composes_with_outline_depth(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    p = rst_repo / "test.rst"
    p.write_text(
        "Title\n#####\n\nSub\n===\n\n* One.\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "sys.argv",
        [
            "check_rst.py",
            "outline",
            "--with-findings",
            "--quiet",
            "--sections-only",
            "--outline-depth",
            "1",
            str(p),
        ],
    )
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out
    assert "Title" in out
    assert "Sub" not in out  # depth 2, cut by --outline-depth 1
    assert "bullet list" not in out  # cut by --sections-only
    assert "--outline-depth 1" in out
    assert "--sections-only" in out


@pytest.mark.integration
def test_cli_sections_only_works_with_outline_only(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    p = rst_repo / "test.rst"
    p.write_text("Title\n#####\n\n* One.\n", encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["check_rst.py", "outline", "--sections-only", str(p)])
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out
    assert "Title" in out
    assert "bullet list" not in out


@pytest.mark.integration
def test_admonitions_depth_accounts_for_enclosing_list_item(tmp_path: Path) -> None:
    p = _rst(
        tmp_path,
        """\
        Title
        =====

        * Item one.

          .. note::

             Nested admonition inside a list item.
        """,
    )
    e = _document.find_admonitions(p)[0]
    assert e.depth == 4  # Title=1, bullet list=2, item=3, admonition=4


@pytest.mark.integration
def test_block_quotes_depth_accounts_for_enclosing_list_item(tmp_path: Path) -> None:
    p = _rst(
        tmp_path,
        """\
        Title
        =====

        * Item one.

          He wrote:

              A nested quote inside a list item.
        """,
    )
    e = _document.find_block_quotes(p)[0]
    assert e.depth == 4  # Title=1, bullet list=2, item=3, blockquote=4


@pytest.mark.integration
def test_comments_depth_accounts_for_enclosing_list_item(tmp_path: Path) -> None:
    p = _rst(
        tmp_path,
        """\
        Title
        =====

        * Item one.

          .. A nested comment inside a list item.
        """,
    )
    e = _document.find_comments(p)[0]
    assert e.depth == 4  # Title=1, bullet list=2, item=3, comment=4
    assert (e.lineno, e.end) == (6, 6)


@pytest.mark.integration
def test_tables_depth_accounts_for_enclosing_list_item(tmp_path: Path) -> None:
    """The exact real case that surfaced this bug: a list-table added
    inside a bullet item."""
    p = _rst(
        tmp_path,
        """\
        Title
        =====

        * Item one.

          .. list-table::
             :header-rows: 1

             * - A
               - B
             * - 1
               - 2
        """,
    )
    e = _document.find_tables(p)[0]
    assert e.depth == 4  # Title=1, bullet list=2, item=3, table=4


@pytest.mark.integration
def test_heuristic_code_blocks_depth_ignores_enclosing_list_item(
    tmp_path: Path,
) -> None:
    """KNOWN, ACCEPTED limitation #3 (see find_code_blocks_heuristic's own
    docstring): unlike the other five block finders, this one never
    touches the doctree at all — depth comes purely from build_outline's
    heading positions, "nearest preceding heading + 1" — so it has no way
    to see that a code-block sits inside a list item.  Pinned here as
    accepted, not silently different: depth stays 2 (Title=1, +1), not 4."""
    p = _rst(
        tmp_path,
        """\
        Title
        =====

        * Item one.

          .. code-block:: python

             pass
        """,
    )
    e = _document.find_code_blocks_heuristic(p)[0]
    assert e.depth == 2


@pytest.mark.integration
def test_heuristic_nested_code_block_range_stops_before_list_item_sibling(
    tmp_path: Path,
) -> None:
    p = _rst(
        tmp_path,
        """\
        Title
        =====

        * Item

          .. code-block:: text

             payload

          Following prose in the list item.

        * Next item
        """,
    )

    entry = _document.find_code_blocks_heuristic(p)[0]

    assert entry.end == 8
    assert entry.preview == "payload"


@pytest.mark.integration
def test_code_blocks_depth_accounts_for_enclosing_list_item(
    build_sphinx_env: BuildSphinxEnv,
) -> None:
    env, docname = build_sphinx_env(
        """\
        Title
        =====

        * Item one.

          .. code-block:: python

             pass
        """
    )
    entries = _sphinx.find_code_blocks(env, docname)
    assert len(entries) == 1
    assert entries[0].depth == 4  # Title=1, bullet list=2, item=3, code-block=4


@pytest.mark.integration
def test_tables_grid_table_no_caption(tmp_path: Path) -> None:
    """A bare grid table has no directive at all — kind and the true start
    (the TOP border, not the header content row the AST itself locates)
    both come from scanning the raw source."""
    p = _rst(
        tmp_path,
        "Title\n=====\n\n+-----+-----+\n| G1  | G2  |\n+=====+=====+\n| x   | y   |\n+-----+-----+\n",
    )
    entries = _document.find_tables(p)
    assert len(entries) == 1
    e = entries[0]
    assert e.kind == "grid"
    assert e.caption is None
    assert e.dims == (2, 2)
    assert e.preview == "G1 G2 x y"  # both rows chained, header first
    assert (e.lineno, e.end) == (4, 8)


@pytest.mark.integration
def test_tables_simple_table_no_caption(tmp_path: Path) -> None:
    p = _rst(
        tmp_path,
        "Title\n=====\n\n=====  =====\nA      B\n=====  =====\n1      2\n=====  =====\n",
    )
    entries = _document.find_tables(p)
    assert len(entries) == 1
    e = entries[0]
    assert e.kind == "simple"
    assert e.caption is None
    assert e.dims == (2, 2)
    assert e.preview == "A B 1 2"  # both rows chained, header first
    assert (e.lineno, e.end) == (4, 8)


@pytest.mark.integration
def test_tables_csv_table_detected(tmp_path: Path) -> None:
    p = _rst(
        tmp_path,
        """\
        Title
        =====

        .. csv-table:: CSV Caption
           :header: "H1", "H2"

           "a", "b"
        """,
    )
    entries = _document.find_tables(p)
    assert len(entries) == 1
    e = entries[0]
    assert e.kind == "csv"
    assert e.caption == "CSV Caption"
    assert e.dims == (2, 2)
    assert e.preview == "H1 H2 a b"  # both rows chained, header first


@pytest.mark.integration
def test_tables_csv_table_detected_with_capitalized_directive(tmp_path: Path) -> None:
    """Docutils resolves directive names case-insensitively (confirmed:
    directive lookup normalizes the name via .lower() before the registry
    match), so '.. CSV-Table::' is exactly as valid RST as '.. csv-table::'
    — kind classification must not silently diverge from what a real build
    would parse just because the raw text uses different letter casing."""
    p = _rst(
        tmp_path,
        """\
        Title
        =====

        .. CSV-Table:: CSV Caption
           :header: "H1", "H2"

           "a", "b"
        """,
    )
    entries = _document.find_tables(p)
    assert len(entries) == 1
    assert entries[0].kind == "csv"


@pytest.mark.integration
def test_tables_captionless_csv_table_detected_with_capitalized_directive(tmp_path: Path) -> None:
    """A captionless '.. CSV-Table::' has no other recoverable signal than
    the raw marker line itself (see _captionless_csv_marker_lines) — that
    rescue must also match case-insensitively, or this falls all the way
    through to the generic 'table' fallback instead of 'csv'."""
    p = _rst(
        tmp_path,
        """\
        Title
        =====

        .. CSV-Table::
           :header: "H1", "H2"

           "a", "b"
        """,
    )
    entries = _document.find_tables(p)
    assert len(entries) == 1
    assert entries[0].kind == "csv"


@pytest.mark.integration
def test_captionless_csv_fallback_ignores_marker_text_in_literal_blocks(tmp_path: Path) -> None:
    """The compatibility path for a table node without its own source line
    must locate a parsed directive, not an earlier marker-shaped literal."""
    p = _rst(
        tmp_path,
        """\
        Title
        =====

        .. code-block:: rst

           .. csv-table::
              :header: "Fake"

              "not", "a real table"

        .. csv-table::
           :header: "A", "B"

           "1", "2"
        """,
    )
    document = _document.Document(p)
    for table in document.doctree.findall(docutils.nodes.table):
        table.line = None

    entries = _document.find_tables(p, document)

    assert len(entries) == 1
    assert (entries[0].lineno, entries[0].end) == (11, 14)


@pytest.mark.integration
def test_captionless_csv_fallback_stops_at_its_relative_directive_indent(tmp_path: Path) -> None:
    """A nested directive ends before following prose at its marker's own
    indentation, even though that prose remains indented within a list."""
    p = _rst(
        tmp_path,
        """\
        Title
        =====

        * Item

          .. csv-table::
             :header: "A", "B"

             "1", "2"

          This paragraph belongs to the list item, not to the CSV directive.

        * Next item
        """,
    )
    document = _document.Document(p)
    for table in document.doctree.findall(docutils.nodes.table):
        table.line = None

    entries = _document.find_tables(p, document)

    assert len(entries) == 1
    assert (entries[0].lineno, entries[0].end) == (6, 9)


@pytest.mark.integration
def test_tables_headerless_chains_all_rows(tmp_path: Path) -> None:
    """No :header-rows: means no <thead> at all — the preview still chains
    every row's cells (there's no header row to prefer), same as any
    other table (Max, 2026-07-20: 'the same principle as for snippets for
    code blocks' — the whole table, not a single privileged row)."""
    p = _rst(
        tmp_path,
        """\
        Title
        =====

        .. list-table::
           :header-rows: 0

           * - a
             - b
           * - c
             - d
        """,
    )
    entries = _document.find_tables(p)
    assert len(entries) == 1
    e = entries[0]
    assert e.kind == "list"  # recovered via the indentation scan, no caption needed
    assert e.caption is None
    assert e.preview == "a b c d"


@pytest.mark.integration
def test_tables_end_extends_through_multiline_final_row(tmp_path: Path) -> None:
    """Found live building list-table's acceptance fixture from a real
    grid table whose last row spans two physical lines: docutils' own
    .line tracking only reports a multi-line cell's FIRST physical line,
    so the old approach (extend last_content_line through a trailing
    border only) stopped at that first line instead of the row's real
    continuation and the border past it — silently truncating the
    table's own reported end for any table whose last row is multi-line,
    not just for list-table's own use of it."""
    p = _rst(
        tmp_path,
        "Title\n#####\n\n"
        "+-----+-----+\n| A   | B   |\n+=====+=====+\n| 1   | 2   |\n+-----+-----+\n| x   | y   |\n| ext |     |\n+-----+-----+\n",
    )
    entries = _document.find_tables(p)
    assert len(entries) == 1
    assert (entries[0].lineno, entries[0].end) == (4, 11)


@pytest.mark.integration
def test_simple_table_end_extends_through_multiline_final_row(tmp_path: Path) -> None:
    """Simple-table continuation lines do not start with ``|``.  Their
    exact end therefore comes from the same matching-rule predicate
    Docutils uses to isolate a simple table, not from AST line metadata."""
    p = _rst(
        tmp_path,
        "Title\n#####\n\n"
        "=====  ==========\n"
        "A      B\n"
        "=====  ==========\n"
        "1      first line\n"
        "       second line\n"
        "=====  ==========\n",
    )

    entries = _document.find_tables(p)

    assert len(entries) == 1
    assert (entries[0].lineno, entries[0].end) == (4, 9)


@pytest.mark.integration
def test_directive_simple_table_end_extends_through_multiline_final_row(tmp_path: Path) -> None:
    p = _rst(
        tmp_path,
        "Title\n#####\n\n"
        ".. table:: Caption\n\n"
        "   =====  ==========\n"
        "   A      B\n"
        "   =====  ==========\n"
        "   1      first line\n"
        "          second line\n"
        "   =====  ==========\n",
    )

    entries = _document.find_tables(p)

    assert len(entries) == 1
    assert (entries[0].lineno, entries[0].end) == (4, 11)


type _MatrixTable = tuple[int, int, tuple[int, int], str]

_MATRIX_POSITIONS = {"first": 0, "middle": 1, "last": 2}


def _shift_matrix_tables(tables: list[_MatrixTable], offset: int) -> list[_MatrixTable]:
    return [(start + offset, end + offset, dims, preview) for start, end, dims, preview in tables]


def _grid_table_matrix_source(
    depth: int,
    position: str,
    level: int = 1,
) -> tuple[list[str], list[_MatrixTable]]:
    inner_lines: list[str] = []
    inner_tables: list[_MatrixTable] = []
    if depth > 1:
        inner_lines, inner_tables = _grid_table_matrix_source(depth - 1, position, level + 1)

    left_width = 7
    right_width = max(7, *(map(len, inner_lines) if inner_lines else [0]))
    border = f"+{'-' * (left_width + 2)}+{'-' * (right_width + 2)}+"
    lines = [border]
    own_cells: list[str] = []
    nested_offset = 0
    target = _MATRIX_POSITIONS[position]
    for row_index in range(3):
        left = f"L{level}{row_index + 1}"
        if row_index == target and inner_lines:
            right = ""
            content = inner_lines
            nested_offset = len(lines)
        else:
            right = f"R{level}{row_index + 1}"
            content = [right]
        own_cells.extend((left, right))
        for content_index, value in enumerate(content):
            left_value = left if content_index == 0 else ""
            lines.append(f"| {left_value.ljust(left_width)} | {value.ljust(right_width)} |")
        lines.append(border)

    preview = " ".join(cell for cell in own_cells if cell)
    tables = [(1, len(lines), (3, 2), preview)]
    tables.extend(_shift_matrix_tables(inner_tables, nested_offset))
    return lines, tables


def _simple_table_matrix_source(
    depth: int,
    position: str,
    level: int = 1,
) -> tuple[list[str], list[_MatrixTable]]:
    inner_lines: list[str] = []
    inner_tables: list[_MatrixTable] = []
    if depth > 1:
        inner_lines, inner_tables = _simple_table_matrix_source(depth - 1, position, level + 1)

    left_width = 7
    right_width = max(10, *(map(len, inner_lines) if inner_lines else [0]))
    rule = f"{'=' * left_width}  {'=' * right_width}"
    lines = [rule]
    own_cells: list[str] = []
    nested_offset = 0
    target = _MATRIX_POSITIONS[position]
    for row_index in range(3):
        left = f"L{level}{row_index + 1}"
        if row_index == target and inner_lines:
            right = f"N{level}"
            own_cells.extend((left, right))
            lines.extend((f"{left.ljust(left_width)}  {right}", ""))
            nested_offset = len(lines)
            lines.extend(f"{' ' * (left_width + 2)}{line}" if line else "" for line in inner_lines)
        else:
            right = f"R{level}{row_index + 1}"
            own_cells.extend((left, right))
            lines.append(f"{left.ljust(left_width)}  {right}")
        if row_index < 2:
            lines.append("")
    lines.append(rule)

    tables = [(1, len(lines), (3, 2), " ".join(own_cells))]
    tables.extend(_shift_matrix_tables(inner_tables, nested_offset))
    return lines, tables


def _wrap_table_matrix_source(
    lines: list[str],
    tables: list[_MatrixTable],
    container: str,
) -> tuple[list[str], list[_MatrixTable]]:
    if container == "aligned":
        return lines, tables
    if container == "list-table":
        wrapped = [
            ".. list-table::",
            "",
            "   * - Matrix",
            f"     - {lines[0]}",
            *(f"       {line}" if line else "" for line in lines[1:]),
        ]
        return wrapped, [(1, len(wrapped), (1, 2), "Matrix"), *_shift_matrix_tables(tables, 3)]
    if container == "table-directive":
        wrapped = [".. table:: Matrix", "", *(f"   {line}" if line else "" for line in lines)]
        shifted = _shift_matrix_tables(tables, 2)
        _start, end, dims, preview = shifted[0]
        shifted[0] = (1, end, dims, preview)
        return wrapped, shifted
    raise AssertionError(f"unknown matrix container: {container}")


@pytest.mark.integration
def test_nested_table_matrix_owns_structure_through_every_container(tmp_path: Path) -> None:
    """CR-53: generated parser-valid geometry proves every table's range.

    The 72 cases cross depths 1..4, grid/simple grammars, first/middle/last
    nested rows, and bare aligned/list-table/table-directive containers.
    Every expected range comes from the generated physical geometry; Docutils'
    own parse independently proves the table count and each table's shape.
    """
    problems: list[str] = []
    cases = itertools.product(
        range(1, 5),
        ("grid", "simple"),
        _MATRIX_POSITIONS,
        ("aligned", "list-table", "table-directive"),
    )
    for depth, grammar, position, container in cases:
        source_builder = _grid_table_matrix_source if grammar == "grid" else _simple_table_matrix_source
        lines, expected = source_builder(depth, position)
        lines, expected = _wrap_table_matrix_source(lines, expected, container)
        case = f"depth={depth},grammar={grammar},position={position},container={container}"
        path = tmp_path / f"{depth}-{grammar}-{position}-{container}.rst"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        document = _document.Document(path)

        error_messages = [
            message
            for message in document.doctree.findall(docutils.nodes.system_message)
            if message.get("level", 0) >= 3
        ]
        parsed_shapes: list[tuple[int, int]] = []
        for table in document.doctree.findall(docutils.nodes.table):
            own_rows = [
                row
                for row in table.findall(docutils.nodes.row)
                if _document._nearest_ancestor(row, docutils.nodes.table) is table
            ]
            tgroup = next(table.findall(docutils.nodes.tgroup), None)
            parsed_shapes.append((len(own_rows), tgroup.get("cols", 0) if tgroup is not None else 0))

        entries = _document.find_tables(path, document)
        actual = [(entry.lineno, entry.end, entry.dims, entry.preview) for entry in entries]
        expected_shapes = [dims for _start, _end, dims, _preview in expected]
        if error_messages or parsed_shapes != expected_shapes or actual != expected:
            problems.append(case)

    assert problems == []


@pytest.mark.integration
@pytest.mark.parametrize(
    ("rows", "expected_ranges"),
    [
        pytest.param(
            [
                ("Key", "Details"),
                ("one", ["+---+---+", "| A | B |", "+---+---+"]),
            ],
            [(5, 13), (10, 12)],
            id="owned-first-row-proves-nested-range",
        ),
        pytest.param(
            [
                ("", ""),
                ("one", ["+---+---+", "| A | B |", "+---+---+"]),
            ],
            [(5, 13)],
            id="empty-first-row-omits-unproven-nested-range",
        ),
        pytest.param(
            [
                ("", ""),
                ("one", "plain text"),
                ("two", ["+---+---+", "| A | B |", "+---+---+"]),
            ],
            [(5, 15)],
            id="later-owned-row-cannot-prove-table-top",
        ),
    ],
)
def test_nested_table_does_not_claim_its_table_directive_ancestor_marker(
    tmp_path: Path,
    rows: list[tuple[str, str | list[str]]],
    expected_ranges: list[tuple[int, int]],
) -> None:
    """CR-53: an ancestor directive marker never proves a child range."""
    left_width = 5
    right_width = 14
    border = f"+{'-' * left_width}+{'-' * right_width}+"
    lines = ["#####", "T", "#####", "", ".. table:: Caption", "", f"   {border}"]
    for left, right in rows:
        content = right if isinstance(right, list) else [right]
        for index, value in enumerate(content):
            left_value = left if index == 0 else ""
            lines.append(f"   | {left_value.ljust(left_width - 2)} | {value.ljust(right_width - 2)} |")
        lines.append(f"   {border}")
    path = tmp_path / "tables.rst"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    document = _document.Document(path)
    messages = [
        message for message in document.doctree.findall(docutils.nodes.system_message) if message.get("level", 0) >= 3
    ]
    entries = _document.find_tables(path, document)

    assert messages == []
    assert [(entry.lineno, entry.end) for entry in entries] == expected_ranges


@pytest.mark.integration
def test_non_nested_table_preview_preserves_docutils_system_message_text(tmp_path: Path) -> None:
    """CR-53 excludes nested tables without rewriting other AST text."""
    content = ".. unknown:: value"
    border = f"+{'-' * (len(content) + 2)}+"
    path = tmp_path / "table.rst"
    path.write_text(f"{border}\n| {content} |\n{border}\n", encoding="utf-8")
    document = _document.Document(path)
    table = next(document.doctree.findall(docutils.nodes.table))
    message = next(table.findall(docutils.nodes.system_message)).astext()
    cell_text = " ".join(cell.astext() for row in table.findall(docutils.nodes.row) for cell in row.children)

    entry = _document.find_tables(path, document)[0]

    assert 'No directive entry for "unknown"' in message
    assert cell_text.startswith(message)
    assert entry.preview == _document._outline_preview(cell_text)


@pytest.mark.unit
def test_table_end_stops_at_closing_border_not_past_it() -> None:
    """Found by code review of the fix above: extending through bare
    '|'-led continuation lines with no stopping condition after the
    closing border is found would absorb an unrelated '|'-led construct
    immediately following the table into the table's own reported end
    too. Exercised directly against _table_end rather than through a
    full file parse: RST itself requires a blank line after a table, so
    a real '|'-led line block genuinely adjacent to a table with no
    separator is malformed input docutils itself flags with a system
    message before find_tables' own logic ever matters (confirmed by
    direct probe) — this is a pure-function robustness property of
    _table_end's own two-phase extension (continuation lines, then the
    border, never back to continuation lines afterward), not a
    reachable-on-valid-input scenario, and is worth pinning as such."""
    lines = [
        "+-----+-----+",
        "| A   | B   |",
        "+=====+=====+",
        "| 1   | 2   |",
        "+-----+-----+",
        "| Verse line one",
        "| Verse line two",
    ]
    assert _document._table_end(lines, last_content_line=4) == 5


@pytest.mark.integration
def test_tables_depth_matches_enclosing_section(tmp_path: Path) -> None:
    p = _rst(
        tmp_path,
        """\
        Chapter One
        ===========

        Sub A
        -----

        =====  =====
        A      B
        =====  =====
        1      2
        =====  =====
        """,
    )
    entries = _document.find_tables(p)
    assert len(entries) == 1
    assert entries[0].depth == 3  # Chapter One=1, Sub A=2, table=3


@pytest.mark.integration
def test_tables_str_format_with_caption(tmp_path: Path) -> None:
    """str() matches '{range}: Table (kind, RxC), "caption": preview'."""
    p = _rst(
        tmp_path,
        """\
        Title
        =====

        .. list-table:: My Caption
           :header-rows: 1

           * - A
             - B
           * - x
             - y
        """,
    )
    entries = _document.find_tables(p)
    assert str(entries[0]) == '    4-10: Table (list, 2x2), "My Caption": A B x y'


@pytest.mark.integration
def test_tables_str_format_no_caption(tmp_path: Path) -> None:
    """Without a caption, the '"caption"' clause is omitted entirely —
    same optional-clause contract as code-block's preview."""
    p = _rst(tmp_path, "Title\n=====\n\n=====  =====\nA      B\n=====  =====\n")
    entries = _document.find_tables(p)
    assert str(entries[0]) == "    4-6: Table (simple, 1x2): A B"


@pytest.mark.integration
def test_tables_preview_whitespace_collapsed_and_truncated(tmp_path: Path) -> None:
    long_header = " ".join(f"Column{i}   with   extra   spaces" for i in range(6))
    p = _rst(
        tmp_path,
        f"Title\n=====\n\n.. list-table::\n   :header-rows: 1\n\n   * - {long_header}\n   * - x\n",
    )
    entries = _document.find_tables(p)
    assert len(entries) == 1
    preview = entries[0].preview
    assert "  " not in preview  # no doubled internal spaces
    assert not preview.startswith(" ")
    assert preview.endswith("...")
    assert len(preview) <= 77


@pytest.mark.integration
def test_tables_preview_chains_many_short_rows_then_truncates(tmp_path: Path) -> None:
    """Many rows of short cells chain into ONE line ('A1 A2 A3 B1 B2 B3
    C1 C2 C3 ...', Max, 2026-07-20) before the 74-char/'...' bound ever
    kicks in — confirms truncation is a property of the WHOLE chained
    preview, not of any single row."""
    rows = "".join(f"   * - {r}1\n     - {r}2\n     - {r}3\n" for r in "ABCDEFGHIJ")
    p = _rst(tmp_path, f"Title\n=====\n\n.. list-table::\n   :header-rows: 0\n\n{rows}")
    entries = _document.find_tables(p)
    assert len(entries) == 1
    preview = entries[0].preview
    assert preview.startswith("A1 A2 A3 B1 B2 B3 C1 C2 C3")
    assert preview.endswith("...")
    assert len(preview) <= 77


@pytest.mark.integration
def test_cli_outline_blocks_summary_includes_tables(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    p = rst_repo / "test.rst"
    p.write_text(
        "Root\n####\n\n=====  =====\nA      B\n=====  =====\n1      2\n=====  =====\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "sys.argv",
        ["check_rst.py", "outline", "--with-findings", "--verbose", str(p)],
    )
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out
    assert "blocks: 1 table" in out


@pytest.mark.integration
def test_cli_outline_section_bracket_cumulative_tables(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A table inside a subsection rolls up into the parent's cumulative
    bracket count too, same contract as code-blocks/blockquotes."""
    p = rst_repo / "test.rst"
    p.write_text(
        "Root\n####\n\nSub\n***\n\n=====  =====\nA      B\n=====  =====\n1      2\n=====  =====\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("sys.argv", ["check_rst.py", "outline", "--with-findings", "--quiet", str(p)])
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out
    root_line = next(ln for ln in out.splitlines() if "Root" in ln)
    assert "[1 subsection, 1 table]" in root_line


_CELL_COMMENT_TABLE = textwrap.dedent("""\
    +-------------------+-----+
    | x                 | y   |
    +-------------------+-----+
    | .. code: bash     | z   |
    |                   |     |
    |    echo hi        |     |
    +-------------------+-----+
    """)
_TOP = "#####\nTop\n#####\n\n"
_SMALL_GRID = "   +---------------+---+\n   | .. code: bash | z |\n   +---------------+---+\n\n"
_LIST_TABLE = ".. list-table::\n\n   * - .. code: bash\n     - z\n"
_MATH_GRID = ".. math::\n\n   +-----+-----+\n   | a   | b   |\n   +-----+-----+\n\n"

_CONTAINING_GRID = textwrap.dedent("""\
    +-------------------+-------+
    | prefix            | beta2 |
    |                   |       |
    | .. code: bash     |       |
    +-------------------+-------+
    """)
_MATH_SAME_TEXT = ".. math::\n\n   +---------------+---+\n   | .. code: bash | b |\n   +---------------+---+\n\n"


class _OpaqueNote(docutils.parsers.rst.Directive):
    """A replacement "note" that renders its body elsewhere, as an extension
    might: the body produces no node here at all."""

    has_content = True

    def run(self) -> list[docutils.nodes.Node]:
        return []


class _RestoringOpaqueNote(docutils.parsers.rst.Directive):
    """An opaque "note" that restores Docutils' own Note while it runs."""

    has_content = True

    def run(self) -> list[docutils.nodes.Node]:
        docutils.parsers.rst.directives.register_directive("note", Note)
        return []


_NOTE_REPLACEMENTS: dict[str, type[docutils.parsers.rst.Directive]] = {
    "list-table after a replaced note": _OpaqueNote,
    "list-table after a registry-restoring note": _RestoringOpaqueNote,
}

# The cases are the counterexamples that refuted each lexical recovery during
# 0.7.2, kept as CR-30b's acceptance corpus: none may become exact unless the
# recovery proves which source block produced the table.
# name: (source, other files, findings with usable table metadata).
# Without that metadata every location is approximate (CR-30 contract).
_TABLE_LOCATION_CASES: dict[str, tuple[str, dict[str, str], list[tuple[int, bool]]]] = {
    "after a literal-block table": (
        _TOP + "Example::\n\n   +-----+-----+\n   | a   | b   |\n   +-----+-----+\n\n" + _CELL_COMMENT_TABLE,
        {},
        [(14, True)],
    ),
    "after a code-block copy of itself": (
        _TOP + ".. code-block:: rst\n\n" + textwrap.indent(_CELL_COMMENT_TABLE, "   ") + "\n" + _CELL_COMMENT_TABLE,
        {},
        [(18, True)],
    ),
    "after a comment-body copy of itself": (
        _TOP + "..\n" + textwrap.indent(_CELL_COMMENT_TABLE, "   ") + "\n" + _CELL_COMMENT_TABLE,
        {},
        [(17, True)],
    ),
    "two identical tables": (_TOP + _CELL_COMMENT_TABLE + "\n" + _CELL_COMMENT_TABLE, {}, [(8, True), (16, True)]),
    "inside a table directive": (
        _TOP + ".. table:: Caption\n\n" + textwrap.indent(_CELL_COMMENT_TABLE, "   "),
        {},
        [(0, False)],
    ),
    "list-table after a grid-shaped math block": (_TOP + _MATH_GRID + _LIST_TABLE, {}, [(0, False)]),
    "list-table after an unknown only directive": (
        _TOP + ".. only:: html\n\n" + _SMALL_GRID + _LIST_TABLE,
        {},
        [(0, False)],
    ),
    "list-table after a substitution body": (
        _TOP + ".. |thing| replace::\n\n" + _SMALL_GRID + _LIST_TABLE,
        {},
        [(0, False)],
    ),
    "list-table after a rejected note": (
        _TOP + ".. note::\n   :unknown-option:\n\n" + _SMALL_GRID + _LIST_TABLE,
        {},
        [(0, False)],
    ),
    "list-table after a grid glued to a paragraph": (
        _TOP + "Paragraph.\n" + textwrap.dedent(_SMALL_GRID) + _LIST_TABLE,
        {},
        [(0, False)],
    ),
    "list-table after a grid glued to a list item's text": (
        _TOP + "- item\n" + textwrap.indent(textwrap.dedent(_SMALL_GRID), "  ") + _LIST_TABLE,
        {},
        [(0, False)],
    ),
    "list-table after a grid cell that contains its cell": (
        _TOP + _CONTAINING_GRID + "\n.. list-table::\n\n   * - .. code: bash\n     - beta\n",
        {},
        [(8, True), (0, False)],
    ),
    "list-table after a math grid with the same comment text": (
        _TOP + _MATH_SAME_TEXT + _LIST_TABLE,
        {},
        [(0, False)],
    ),
    "list-table after a replaced note": (_TOP + ".. note::\n\n" + _SMALL_GRID + _LIST_TABLE, {}, [(0, False)]),
    "list-table after a registry-restoring note": (
        _TOP + ".. note::\n\n" + _SMALL_GRID + _LIST_TABLE,
        {},
        [(0, False)],
    ),
    "list-table after a substitution image": (
        _TOP + ".. |thing| image:: x.png\n\n" + _SMALL_GRID + _LIST_TABLE,
        {},
        [(0, False)],
    ),
    "list-table after a rejected container": (
        _TOP + ".. container::\n   :unknown-option:\n\n" + _SMALL_GRID + _LIST_TABLE,
        {},
        [(0, False)],
    ),
    "list-table after a rejected table directive": (
        _TOP + ".. table::\n   :unknown-option:\n\n" + _SMALL_GRID + _LIST_TABLE,
        {},
        [(0, False)],
    ),
    "list-table after a rejected inner note in a valid note": (
        _TOP
        + ".. note::\n\n   Intro.\n\n"
        + textwrap.indent(".. note::\n   :unknown-option:\n\n" + _SMALL_GRID + _LIST_TABLE, "   "),
        {},
        [(0, False)],
    ),
    "inside a valid admonition": (
        _TOP + ".. note::\n\n" + textwrap.indent(_CELL_COMMENT_TABLE, "   "),
        {},
        [(10, True)],
    ),
    "list-table in an included file after a literal copy": (
        _TOP + ".. include:: fragment.rst\n",
        {"fragment.rst": "Example::\n\n" + _SMALL_GRID + _LIST_TABLE},
        [(0, False)],
    ),
}


@pytest.mark.integration
@pytest.mark.parametrize("without_metadata", [False, True], ids=["table-metadata", "no-table-metadata"])
@pytest.mark.parametrize("name", list(_TABLE_LOCATION_CASES))
def test_table_cell_location_is_exact_only_where_docutils_proves_it(
    tmp_path: Path, request: pytest.FixtureRequest, name: str, without_metadata: bool
) -> None:
    """A table-cell comment's line is exact only when Docutils gives the table
    a line at which a physical table block starts.  Otherwise it is
    approximate, never recovered by lexical guessing: six review rounds
    found exact but wrong locations in every recovery heuristic.  Removing
    the metadata exercises that fail-closed contract (CR-30); exact recovery
    without a proven table-block line remains deferred as CR-30b."""
    source, others, with_metadata = _TABLE_LOCATION_CASES[name]
    replacement = _NOTE_REPLACEMENTS.get(name)
    if replacement is not None:
        docutils.parsers.rst.directives.register_directive("note", replacement)
        request.addfinalizer(lambda: docutils.parsers.rst.directives.register_directive("note", Note))
    for other, text in others.items():
        (tmp_path / other).write_text(text, encoding="utf-8")
    path = tmp_path / "doc.rst"
    path.write_text(source, encoding="utf-8")
    document = _document.Document(path, tmp_path)
    if without_metadata:
        for table in document.doctree.findall(docutils.nodes.table):
            table.line = None
            table.source = None
    # The no-table-metadata variant deliberately removes every usable line.
    metadata = any(isinstance(table.line, int) for table in document.doctree.findall(docutils.nodes.table))

    found = [(f.lineno, f.location_exact) for f in _lint.check_directives(path, True, doc=document)]

    if not metadata:
        assert [exact for _line, exact in found] == [False] * len(with_metadata)
    else:
        assert [exact for _line, exact in found] == [exact for _line, exact in with_metadata]
        assert [line for line, exact in found if exact] == [line for line, exact in with_metadata if exact]


_COUNTED_RUNS: list[str] = []


class _CountedDirective(docutils.parsers.rst.Directive):
    """A third-party directive whose run() has a visible side effect."""

    has_content = True

    def run(self) -> list[docutils.nodes.Node]:
        _COUNTED_RUNS.append("run")
        return []


def _counted_role(
    name: str,
    rawtext: str,
    text: str,
    lineno: int,
    inliner: docutils.parsers.rst.states.Inliner,
    options: Mapping[str, Any] | None = None,
    content: Sequence[str] = (),
) -> tuple[Sequence[docutils.nodes.reference], Sequence[docutils.nodes.reference]]:
    """A third-party role whose call has a visible side effect."""
    _COUNTED_RUNS.append("role")
    return [docutils.nodes.reference(rawtext, text)], []


@pytest.mark.integration
@pytest.mark.parametrize("without_metadata", [False, True], ids=["table-metadata", "no-table-metadata"])
@pytest.mark.parametrize(
    ("place", "second"),
    [
        ("beside the table", "z           "),
        ("inside a cell", ".. counted::"),
        ("prefix role in a cell", ":counted:`x`"),
        ("suffix role in a cell", "`x`:counted:"),
    ],
)
def test_locating_a_table_never_reruns_third_party_code(
    tmp_path: Path, request: pytest.FixtureRequest, without_metadata: bool, place: str, second: str
) -> None:
    """Locating a table must not execute a registered third-party directive or
    role a second time: its code may have side effects, and only the
    document parse is inside the trust boundary (Codex's fifth and sixth
    looks at checkpoint A)."""
    docutils.parsers.rst.directives.register_directive("counted", _CountedDirective)
    docutils.parsers.rst.roles.register_local_role("counted", _counted_role)
    request.addfinalizer(lambda: vars(docutils.parsers.rst.directives)["_directives"].pop("counted", None))
    request.addfinalizer(lambda: vars(docutils.parsers.rst.roles)["_roles"].pop("counted", None))
    _COUNTED_RUNS.clear()
    border = "   +---------------+--------------+\n"
    grid = f"{border}   | .. code: bash | {second} |\n{border}"
    sibling = "   .. counted::\n\n" if place == "beside the table" else ""
    path = tmp_path / "doc.rst"
    path.write_text(f"Title\n=====\n\n.. note::\n\n{sibling}{grid}", encoding="utf-8")
    document = _document.Document(path, tmp_path)
    _ = document.doctree
    if without_metadata:
        for table in document.doctree.findall(docutils.nodes.table):
            table.line = None
            table.source = None
    runs_after_parse = len(_COUNTED_RUNS)

    _lint.check_directives(path, True, doc=document)
    _ = document.comments

    assert runs_after_parse == 1
    assert len(_COUNTED_RUNS) == 1


@pytest.mark.integration
@pytest.mark.parametrize("registration", ["local", "canonical"])
@pytest.mark.parametrize("role", [":counted:`x`", "`x`:counted:"], ids=["prefix", "suffix"])
def test_nested_inline_probe_never_runs_third_party_roles(
    tmp_path: Path,
    request: pytest.FixtureRequest,
    registration: str,
    role: str,
) -> None:
    """CR-44: markup hidden inside a bold span is text to the document
    parse, and check_rst's diagnostic probe must not execute its role."""
    registry = "_roles" if registration == "local" else "_role_registry"
    register = (
        docutils.parsers.rst.roles.register_local_role
        if registration == "local"
        else docutils.parsers.rst.roles.register_canonical_role
    )
    register("counted", _counted_role)
    request.addfinalizer(lambda: vars(docutils.parsers.rst.roles)[registry].pop("counted", None))
    _COUNTED_RUNS.clear()
    path = tmp_path / "doc.rst"
    path.write_text(f"Some **bold {role} text** here.\n", encoding="utf-8")
    document = _document.Document(path, tmp_path)

    _ = document.doctree
    assert _COUNTED_RUNS == []

    _lint.check_nested_inline_markup(path, True, doc=document)

    assert _COUNTED_RUNS == []


@pytest.mark.integration
@pytest.mark.parametrize("registration", ["local", "canonical"])
@pytest.mark.parametrize("nested_wrapper", [False, True], ids=["direct-wrapper", "nested-wrapper"])
def test_nested_inline_probe_follows_custom_role_bases(
    tmp_path: Path,
    request: pytest.FixtureRequest,
    registration: str,
    nested_wrapper: bool,
) -> None:
    """H1: Docutils' CustomRole is safe only when every wrapped base role is
    safe; a wrapper chain must not hide a third-party callable."""
    registry = "_roles" if registration == "local" else "_role_registry"
    register = (
        docutils.parsers.rst.roles.register_local_role
        if registration == "local"
        else docutils.parsers.rst.roles.register_canonical_role
    )
    register("counted", _counted_role)

    def clean_roles() -> None:
        role_module = vars(docutils.parsers.rst.roles)
        for name in ("counted", "inner", "myrole"):
            role_module["_roles"].pop(name, None)
        role_module[registry].pop("counted", None)

    request.addfinalizer(clean_roles)
    _COUNTED_RUNS.clear()
    definitions = (
        ".. role:: inner(counted)\n\n.. role:: myrole(inner)" if nested_wrapper else ".. role:: myrole(counted)"
    )
    path = tmp_path / "doc.rst"
    path.write_text(f"{definitions}\n\nSome **bold :myrole:`x` text** here.\n", encoding="utf-8")
    document = _document.Document(path, tmp_path)

    _ = document.doctree
    assert _COUNTED_RUNS == []

    _lint.check_nested_inline_markup(path, True, doc=document)

    assert _COUNTED_RUNS == []
