# Copyright (C) 2026 Maxime P. DEMENTYEV
# SPDX-License-Identifier: GPL-3.0-only
# Source hygiene, formatting checks, and deterministic fix planning — check_rst project

from __future__ import annotations

import bisect
import dataclasses
import difflib
import io
import itertools
import pathlib
import re
from typing import TYPE_CHECKING

import docutils.nodes
import docutils.parsers.rst.states

from . import _helpers
from ._composition import CompositionIndex
from ._document import (
    Document,
    _resolve_document,
    build_outline,
)
from ._helpers import (
    _DOCUTILS_MIN_ADORNMENT_LEN,
    HIERARCHY,
    PREFERRED_HIERARCHY,
    _atomic_write_bytes,
    _canonical_title,
    _changed_line_ranges,
    _docutils_title_diagnostics,
    _in_scope,
    _is_adornment,
    _is_title_underline,
    _normalize_source,
    _normalize_source_detailed,
    _read_normalized,
    _read_source,
    analyze_block,
    iter_title_blocks,
)
from ._types import (
    Finding,
    FindingCode,
    FixPlan,
    FixResult,
    PendingTitle,
    ResolvedTitleDiagnostics,
    Severity,
    TextSpaceCounts,
    TitleBlock,
    _TextSpaceEdit,
    _TextSpaceEvidence,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from ._types import OutlineEntry


def check_hygiene(path: pathlib.Path) -> list[Finding]:
    """Phase 0 lint.  All findings have severity ERROR and are --fix-able."""
    return Document(path).hygiene


def fix_hygiene(path: pathlib.Path) -> bool:
    """Apply Phase 0 normalization to *path* in-place.

    Returns True if the file was modified.  Must run before the adornment/
    hierarchy fixers in a fix pass, so they read the cleaned bytes.
    Whole-file by nature (like the hierarchy check): a line-ending policy
    can't be meaningfully diff-scoped.
    """
    raw = _read_source(path)
    normalized, _ = _normalize_source(raw)
    if normalized == raw:
        return False
    _atomic_write_bytes(path, normalized.encode("utf-8"))
    return True


type _TitleStyle = tuple[str, bool]
type _PhysicalLines = Mapping[int, str] | None


_BULLET_ITEM_MARKER_RE = re.compile(r"^[ \t]*[-+*][ \t]+")
_PROVEN_NON_TEXT_TRANSITIONS = (
    "bullet",
    "field_marker",
    "doctest",
    "line_block",
    "grid_table_top",
    "simple_table_top",
    "explicit_markup",
    "anonymous",
)
_BODY_CONSTRUCTS_FOLLOWED_BY_TITLE = frozenset({"bullet", "line_block", "anonymous"})


def _body_transition_match(name: str, line: str) -> re.Match[str] | None:
    """Match one Docutils Body transition without running its parser."""
    pattern = docutils.parsers.rst.states.Body.patterns[name]
    if isinstance(pattern, re.Pattern):
        return pattern.match(line)
    return re.match(pattern, line)


def _candidate_starts_body(lines: list[str], index: int) -> bool:
    """Whether the parser-free model proves Body state at ``index``.

    A blank separator (or the start of the file) is direct proof.  The title
    model already treats a flush-left line after a bullet item as a new body
    construct: the unindent ends the list, although Docutils may warn that the
    list itself lacked a blank separator.  An enumerator is not equivalent:
    with an unindented next line Docutils corrects it to ordinary text.
    """
    return index == 0 or not lines[index - 1].strip() or _BULLET_ITEM_MARKER_RE.match(lines[index - 1]) is not None


def _is_proven_non_title_construct(lines: list[str], index: int) -> bool:
    """Whether Docutils must consume ``lines[index]`` as a Body construct.

    The patterns are Docutils' own for the supported dependency lane, but a
    pattern match is not always proof.  An enumerator directly above the
    candidate underline corrects to ordinary text because that next line is
    neither blank, indented nor the next enumerator.  An option marker also
    corrects to text unless the same line supplies a description after the
    marker.  All other selected transitions consume their matching line even
    when the construct later reports malformed content.
    """
    if not _candidate_starts_body(lines, index):
        return False
    line = lines[index]
    if any(_body_transition_match(name, line) is not None for name in _PROVEN_NON_TEXT_TRANSITIONS):
        return True
    option = _body_transition_match("option_marker", line)
    return option is not None and bool(line[option.end() :].strip())


def _is_short_line_title_text(lines: list[str], index: int) -> bool:
    """Whether Docutils rewinds a short ``Line`` as title text.

    In Body state one repeated punctuation character first enters ``Line``.
    When another adornment immediately follows, ``Line.underline`` rewinds a
    one-to-three-character first line through ``short_overline``; Body then
    reprocesses it as the title text consumed by ``Text.underline``.  Four or
    more characters stay an invalid overline/transition marker, and outside
    proven Body state the correction does not apply.  The caller still gives
    higher-priority Body constructs their precedence before accepting it.
    """
    line = lines[index]
    return _candidate_starts_body(lines, index) and _is_adornment(line) and len(line) < 4


def _body_construct_transition(lines: list[str], index: int) -> str | None:
    """Return the higher-priority Body transition owning ``lines[index]``.

    Only a proven Body position has transition precedence.  Of the repeated
    punctuation that can also look like a short overline, bullets, line blocks,
    doctests and anonymous targets are consumed before Docutils' ``line``
    transition.
    """
    if not _candidate_starts_body(lines, index):
        return None
    return next(
        (name for name in _PROVEN_NON_TEXT_TRANSITIONS if _body_transition_match(name, lines[index]) is not None),
        None,
    )


def _is_docutils_overline_title(lines: list[str], block: TitleBlock) -> bool:
    """Whether Docutils reads *block* as an overlined title in this source.

    At a proven Body position, a higher-priority construct owns the first line
    before ``Line`` can see it.  Otherwise ``Line.text`` accepts an overline
    shorter than four only when its rstripped underline matches exactly and its
    rstripped, tab-expanded title is no wider than the overline.  Four or more
    characters keep Docutils' diagnostic overline behavior, including the
    existing mismatched-adornment finding.
    """
    overline_index = block.index - 1
    if not _candidate_starts_body(lines, overline_index):
        return True
    if _body_construct_transition(lines, overline_index) is not None:
        return False
    overline = block.over.rstrip()
    if len(overline) >= 4:
        return True
    if overline != block.under.rstrip():
        return False
    title_width = docutils.utils.column_width(block.title.rstrip().expandtabs(8))
    return title_width <= len(overline)


def _overline_title_blocks(lines: list[str]) -> list[TitleBlock]:
    """Return apparent blocks that Docutils actually reads as titles."""
    return [block for block in iter_title_blocks(lines) if _is_docutils_overline_title(lines, block)]


def _underline_candidates(
    lines: list[str],
    doctree: docutils.nodes.document | None = None,
) -> list[tuple[int, str]]:
    """Return (0-based title-line index, status) for every underline-only candidate.

    ``status`` is ``"title"`` for a candidate the model accepts.  Two kinds are
    held back instead of guessed:

    * ``"shared"`` — the adornment line is also the overline of a complete
      title block below it.  Each adornment line has one owner, and nothing
      in the source says which one the author meant (see
      _shared_adornment_findings).
    * ``"unproven"`` — the parser-free model fails closed: without a blank
      separator, the apparent title can be the last line of a prose
      paragraph.  Only reported when no doctree is given.
    """
    multiline_paragraph_lines: set[int] = set()
    if doctree is not None:
        for paragraph in doctree.findall(docutils.nodes.paragraph):
            start = paragraph.line
            if not isinstance(start, int) or "\n" not in paragraph.rawsource:
                continue
            multiline_paragraph_lines.update(range(start - 1, start - 1 + len(paragraph.rawsource.splitlines())))
    block_overlines = {block.index - 1 for block in _overline_title_blocks(lines)}
    candidates: list[tuple[int, str]] = []
    for underline_index in range(1, len(lines)):
        underline = lines[underline_index]
        if not _is_title_underline(underline) or len(underline) < _DOCUTILS_MIN_ADORNMENT_LEN:
            continue
        title_index = underline_index - 1
        title = lines[title_index]
        if (
            not title.strip()
            or title != title.lstrip()
            or (_is_adornment(title) and not _is_short_line_title_text(lines, title_index))
        ):
            continue
        if _is_proven_non_title_construct(lines, title_index):
            continue
        preceding_construct = (
            _body_construct_transition(lines, title_index - 1)
            if title_index > 0 and (_is_adornment(lines[title_index - 1]) or lines[title_index - 1] == "..")
            else None
        )
        follows_body_construct = preceding_construct in _BODY_CONSTRUCTS_FOLLOWED_BY_TITLE or (
            preceding_construct == "explicit_markup" and lines[title_index - 1] == ".."
        )
        if preceding_construct is not None and not follows_body_construct:
            continue
        if underline_index >= 2 and _is_adornment(lines[underline_index - 2]) and not follows_body_construct:
            continue
        if title_index in multiline_paragraph_lines:
            continue
        if len(underline) < 4 and len(underline) < docutils.utils.column_width(title.strip()):
            continue
        if (
            doctree is None
            and title_index > 0
            and lines[title_index - 1].strip()
            and _BULLET_ITEM_MARKER_RE.match(lines[title_index - 1]) is None
            and not follows_body_construct
        ):
            candidates.append((title_index, "unproven"))
            continue
        if underline_index in block_overlines:
            candidates.append((title_index, "shared"))
            continue
        candidates.append((title_index, "title"))
    return candidates


def _title_style_events(
    lines: list[str],
    doctree: docutils.nodes.document | None = None,
) -> list[tuple[int, _TitleStyle]]:
    """Return (0-based title-line index, style) for every title occurrence.

    Docutils identifies a style by both its character and whether it has an
    overline.  Collapsing those two styles into one character can silently
    move a section when a document contains both forms.  A shared adornment
    line stays with the block that uses it as an overline; the underline-only
    reading is reported as an ambiguity, never modeled.
    """
    events: list[tuple[int, _TitleStyle]] = [
        (block.index, (block.over[0], True)) for block in _overline_title_blocks(lines)
    ]
    events.extend(
        (title_index, (lines[title_index + 1][0], False))
        for title_index, status in _underline_candidates(lines, doctree)
        if status == "title"
    )
    events.sort(key=lambda event: event[0])
    return events


def _shared_adornment_findings(lines: list[str]) -> list[Finding]:
    """Report each adornment line that is both an underline and an overline.

    Candidate geometry: a text line, an adornment line, a title, an adornment
    line, with no blank line between them.  Docutils reads the first
    adornment line as the text line's underline; the explicit title-block
    placeholder convention means it as the block's overline.  Neither
    reading is safe to apply, so the finding is never fixable and blocks
    every title change in the file.
    """
    findings: list[Finding] = []
    for title_index, status in _underline_candidates(lines):
        if status != "shared":
            continue
        shared = title_index + 1
        text, block_title = lines[title_index].strip(), lines[shared + 1].strip()
        findings.append(
            Finding(
                lineno=shared + 1,
                severity=Severity.ERROR,
                text=(
                    f"line {shared + 1} is both the underline of {text!r} and the overline of "
                    f"{block_title!r}; Docutils reads it as an underline, so {text!r} would become a "
                    f"section title — if {text!r} is text, add a blank line before the overline; if it "
                    "is a title, give it its own underline and a blank line"
                ),
                fixable=False,
                code=FindingCode.ADORNMENT_SHARED_LINE,
            )
        )
    return findings


def _title_char_events(lines: list[str]) -> list[tuple[int, str]]:
    """Return (0-based line index, char) for EVERY title occurrence, in
    document order — full overline+title+underline blocks AND underline-only
    titles alike.  The legacy ``iter_underline_only`` helper's
    MIN_UNDERLINE_ONLY_LEN promotion-safety floor does not define this shared
    model of titles Docutils parses.

    Shared by the hierarchy discovery helpers below: one collapses this to
    first appearances, while the other follows every occurrence to recover
    established nesting depth.
    """
    return [(index, style[0]) for index, style in _title_style_events(lines)]


def _first_appearance_adornments(lines: list[str]) -> list[tuple[str, int]]:
    """Return (char, 1-based lineno) for each distinct adornment character's
    first appearance as a title, in document order.

    Found by direct reproduction (2026-07-21, on a document with two
    genuine but short titles like "Doc"/"###" and "Sub"/"***", 3-char
    underlines, never yet promoted to full blocks): the previous
    title-blocks-only scan was blind to them entirely, so the FIRST
    character it had ever seen was whichever established, longer-titled
    heading came later in the document — and the remap then "corrected"
    that character to HIERARCHY's rank-1 slot, silently colliding it with
    a DIFFERENT heading already using that slot.  The result was a
    genuinely inconsistent document (the same char at two different
    depths) that no later fix run could ever converge out of, since the
    scanner's blind spot never changes: check_rst itself never saw an
    error, only a fresh, independent docutils/Sphinx parse did.
    """
    seen: dict[str, int] = {}
    for idx, char in _title_char_events(lines):
        seen.setdefault(char, idx + 1)
    return list(seen.items())


def _established_depths(lines: list[str]) -> list[tuple[str, int, int]]:
    """Return (char, 1-based lineno, established nesting depth) for each
    distinct adornment character's first appearance as a title, in
    document order — the nesting-depth-aware replacement for treating
    first-appearance ORDER as if it were always nesting DEPTH.

    Mirrors docutils' own real title-level inference exactly (the same
    rule already named, from the checking side, in docs/roadmap.rst's
    docutils-asymmetry entries): reusing an already-established character
    always RETURNS to its established depth, whatever the current nesting
    position; a brand-new character becomes exactly one level deeper than
    whatever title was most recently processed.  A single running
    ``current_depth`` plus a permanent char->depth dict is sufficient to
    replicate this — no explicit stack of open sections needed, since a
    "return to an established level" never needs to know exactly which
    deeper sections it closes, only what level it returns to.

    Found live (sagui, 2026-08-10, re-syncing a pandoc-converted document):
    two `*`-level sibling sections, each with exactly one child heading —
    the first child still in pandoc's own native, not-yet-promoted style
    (an underline-only char never before seen); the second child already
    hand-authored correctly, using this project's own actual canonical
    character for that shared depth.  Both children establish the SAME
    depth (each is the first, and only, child of a `*`-level section) but
    _first_appearance_adornments's flat, order-only view had no way to
    know that — it assigned them two DIFFERENT ranks purely because one
    heading's text happened to sit earlier in the file, silently
    corrupting the already-correct second one.  This function's depth
    tracking naturally converges both characters onto the SAME target
    rank; the already-correct one becomes an identity mapping (excluded
    from _compute_hierarchy_remap's returned pairs), the not-yet-promoted
    one gets remapped onto it.
    """
    return [(style[0], lineno, depth) for style, lineno, depth in _established_style_depths(lines)]


def _established_style_depths(
    lines: list[str],
    doctree: docutils.nodes.document | None = None,
) -> list[tuple[_TitleStyle, int, int]]:
    """Return each distinct Docutils title style and its established depth."""
    established: dict[_TitleStyle, int] = {}
    current_depth = 0
    result: list[tuple[_TitleStyle, int, int]] = []
    for idx, style in _title_style_events(lines, doctree):
        if style in established:
            current_depth = established[style]
        else:
            current_depth += 1
            established[style] = current_depth
            result.append((style, idx + 1, current_depth))
    return result


def check_single_top_level(
    path: pathlib.Path,
    doc: Document | None = None,
    *,
    doctree: docutils.nodes.document | None = None,
    source_root: pathlib.Path | None = None,
    root_transformed: bool = False,
) -> list[Finding]:
    """A document may have only one level-1 title — it is the document's
    own title, and Sphinx/docutils only promote a top-level section to
    that role when it is the SOLE one (Max, 2026-07-23: "the level-1
    heading can only be one — it represents the document's title").

    A second top-level section is syntactically valid RST — confirmed
    live, 2026-07-26: a real sphinx-build at -vv/-n emits nothing about
    it, at any verbosity — but neither section then gets promoted, and a
    real HTML build's toctree entry pointing at that file shows BOTH
    sections as separate top-level entries instead of one: a real, silent
    defect, not a style preference.

    ERROR and non-fixable are independent facts: the effective structure is
    invalid even though choosing the page title is an author decision.
    ``--skip-fixable`` therefore retains this finding.

    Consume docutils' effective section tree, not the root source's adornment
    characters.  Parsed includes can contribute peer sections with their own
    physical source coordinates; a verified caller can additionally supply a
    Sphinx doctree after resolving builder conditions.
    """
    document = _resolve_document(path, doc)
    entries = build_outline(
        path,
        doc=document,
        doctree=doctree,
        source_root=source_root,
        root_transformed=root_transformed,
    )
    top_level = [entry for entry in entries if entry.depth == 1]
    if len(top_level) < 2:
        return []

    first = top_level[0]

    # The outermost include is always in the document checked here, named
    # by its own lexical path: provenance sources are canonical, and an
    # alias is a document of its own (Codex's P5 review).
    working = pathlib.Path.cwd()
    shown = path.relative_to(working) if path.is_absolute() and path.is_relative_to(working) else path

    def through(entry: OutlineEntry) -> str:
        """Name the include an included title comes through (CR-43): the
        finding carries the fragment's coordinates, but the document to
        check is the one that includes it."""
        chain = entry.provenance.include_chain if entry.provenance is not None else ()
        if not chain:
            return ""
        return f"; {entry.title!r} comes through the include at {shown}:{chain[0].lineno}, so check {shown}"

    return [
        Finding(
            lineno=(entry.lineno if entry.provenance is None or entry.provenance.exact else 0),
            severity=Severity.ERROR,
            text=(
                f"second effective top-level title {entry.title!r} follows "
                f"{first.title!r} ({entry.style!r} style) — a document may have only one title; "
                f"multiple titles leave none promoted as the document title{through(entry)}"
            ),
            source=entry.provenance.source if entry.provenance is not None else None,
            fixable=False,
            code=FindingCode.HIERARCHY_SECOND_TITLE,
            order=CompositionIndex.order_key(entry.provenance),
        )
        for entry in top_level[1:]
    ]


def check_adornments(path: pathlib.Path, whole_file: bool, doc: Document | None = None) -> list[Finding]:
    """Lint adornment blocks.  All findings have severity ERROR.

    Reads through _read_normalized() — hygiene defects (BOM, CRLF, trailing
    whitespace) are Phase 0 findings, not cascade errors here.
    Each block is validated against its canonical form from analyze_block —
    the same values _compute_adornment_fixes applies — so a reported
    expectation is always exactly what fix would produce.  The expected
    length is the canonical (stripped) title's display width + 2; see
    _canonical_title for why display width, not code points.
    """
    doc = _resolve_document(path, doc)
    return adornment_findings(doc.lines, None if whole_file else doc.ranges, doc.doctree)


def adornment_findings(
    lines: list[str],
    ranges: list[tuple[int, int]] | None,
    doctree: docutils.nodes.document | None = None,
    physical_lines: _PhysicalLines = None,
) -> list[Finding]:
    """check_adornments on *lines*: the findings for the lines in *ranges*,
    by the same parser-free model fix applies.  *doctree*, when given, only
    words what that model cannot prove.  CR-43 calls it on composed lines."""

    def err(code: FindingCode, lineno: int, text: str) -> Finding:
        return Finding(lineno=lineno, severity=Severity.ERROR, text=text, fixable=True, code=code)

    refusals = _structure_refusals(lines, ranges, doctree)
    if refusals:
        # Mutation fidelity: fix makes no title or adornment change to this
        # file, so no finding here may claim to be fixable.
        return list(refusals)

    # Mutation findings come from the same parser-free model fix uses; the
    # doctree only words what that model cannot prove (CR-29).
    findings: list[Finding] = _unseparated_title_findings(
        lines,
        doctree,
        blocking=False,
        physical_lines=physical_lines,
    )
    modeled_titles = dict(_title_style_events(lines))

    # Detect underline-only titles (overline is required) in the shared
    # parser-free model, so every one reported here is one fix promotes.
    for title_index, style in modeled_titles.items():
        if style[1]:
            continue
        underline_index = title_index + 1
        if _in_scope(ranges, underline_index, underline_index + 1):
            findings.append(
                err(
                    FindingCode.ADORNMENT_UNDERLINE_ONLY,
                    underline_index + 1,
                    "underline-only title — add matching overline (check_rst rule: overline + underline required)",
                )
            )

    # Validate overline + underline blocks (length, spaces, surrounding blanks)
    # against their canonical form — the same one the fixer applies.
    for block in _overline_title_blocks(lines):
        i = block.index
        if not _in_scope(ranges, i - 1, i + 3):
            continue

        lineno = block.lineno  # 1-based line of the title text
        c = analyze_block(block)
        displayed_title = _physical_title(lines, block.index, physical_lines)

        if c.char_mismatch:
            findings.append(
                err(
                    FindingCode.ADORNMENT_CHAR_MISMATCH,
                    lineno,
                    f"overline char '{block.over[0]}' differs from underline char '{block.under[0]}'",
                )
            )
            continue

        if c.wrong_length:
            findings.append(
                err(
                    FindingCode.ADORNMENT_LENGTH,
                    lineno,
                    f"adornment must be {c.expected} chars for title "
                    f"{displayed_title!r} (over={len(block.over)}, under={len(block.under)})",
                )
            )
        if c.title_spaces:
            findings.append(err(FindingCode.ADORNMENT_TITLE_SPACES, lineno, "title has leading or trailing spaces"))
        if i >= 2 and lines[i - 2] != "":
            findings.append(
                err(FindingCode.ADORNMENT_BLANK_BEFORE, lineno - 1, "empty separator line required before the overline")
            )
        if i + 2 < len(lines) and lines[i + 2] != "":
            findings.append(
                err(FindingCode.ADORNMENT_BLANK_AFTER, lineno + 2, "empty separator line required after the underline")
            )

    return findings


def _compute_adornment_fixes(lines: list[str], ranges: list[tuple[int, int]] | None) -> list[str]:
    """Return a new lines list with all auto-fixable adornment violations corrected.

    Fixable:
    - wrong adornment length
    - mismatched overline/underline characters
    - leading/trailing spaces in title
    - missing blank line before overline or after underline
    - underline-only title: overline is added using the same character as the
      underline, after the shared title model applies Docutils' conditional
      title-width rule

    NOT handled here: hierarchy character remapping is a separate concern —
    _compute_structure_fixes() composes _compute_hierarchy_remap's remap
    with this function so one fix run converges.

    All patterns are collected from the original lines and processed in descending
    index order so that line insertions do not shift the positions of patterns
    that have not yet been visited.
    """
    result = list(lines)

    # Collect underline-only patterns (underline at i, title at i-1) and
    # overline+title+underline blocks (title at i) via the shared generators,
    # then process largest-first.  Only the indices are kept: the fix loop
    # below re-reads and re-validates against the mutating `result` list,
    # since an earlier insertion may have shifted a later pattern.
    modeled_titles = dict(_title_style_events(lines))
    fixable: list[tuple[int, str]] = [
        (title_index + 1, "underline_only") for title_index, style in modeled_titles.items() if not style[1]
    ] + [(block.index, "block") for block in _overline_title_blocks(lines)]

    fixable.sort(key=lambda x: x[0], reverse=True)

    for idx, kind in fixable:
        if kind == "underline_only":
            i = idx
            if not _in_scope(ranges, i, i + 1):
                continue
            if not _is_title_underline(result[i]):
                continue  # earlier insertion shifted this index away from the adornment

            char = result[i][0]
            title, expected = _canonical_title(result[i - 1])

            result[i] = char * expected
            result[i - 1] = title
            result.insert(i - 1, char * expected)  # insert overline before title
            # After: overline at i-1, title at i, underline at i+1

            if i + 2 < len(result) and result[i + 2] != "":
                result.insert(i + 2, "")
            if i >= 2 and result[i - 2] != "":
                result.insert(i - 1, "")

        else:  # "block": title at i, overline at i-1, underline at i+1
            i = idx
            if not _in_scope(ranges, i - 1, i + 3):
                continue
            if not (
                i >= 1 and i + 1 < len(result) and _is_adornment(result[i - 1]) and _is_title_underline(result[i + 1])
            ):
                continue  # safety: earlier insertion may have shifted this index

            # Analyze the block as it stands in the mutating buffer — not
            # the original lines — then apply its canonical values.
            c = analyze_block(TitleBlock(i, result[i - 1], result[i], result[i + 1]))

            if c.char_mismatch:
                result[i + 1] = c.char * len(result[i + 1])

            if len(result[i - 1]) != c.expected:
                result[i - 1] = c.char * c.expected
            if len(result[i + 1]) != c.expected:
                result[i + 1] = c.char * c.expected

            if c.title_spaces:
                result[i] = c.title

            if i + 2 < len(result) and result[i + 2] != "":
                result.insert(i + 2, "")
            if i >= 2 and result[i - 2] != "":
                result.insert(i - 1, "")

    return result


def check_hierarchy(path: pathlib.Path, doc: Document | None = None, *, whole_file: bool = True) -> list[Finding]:
    """Verify each adornment char's established nesting depth is a prefix
    of HIERARCHY.

    Always whole-file — hierarchy is a document-level property.

    THE rule is _compute_hierarchy_remap's: the document's distinct
    adornment characters, by ESTABLISHED NESTING DEPTH (_established_depths
    — not raw first-appearance order; the two differ once sibling subtrees
    are involved, see that function's docstring), must equal HIERARCHY[:n]
    exactly — starting at '#', no skipped or reordered ranks.  The check
    consumes the very remap fix applies, so the two cannot disagree:
    every ERROR here is exactly one remapped character there, and a
    document with no ERRORs is left unmodified by the fixer
    (fix_structure).  (The previous transition-only check validated
    consecutive rank steps but never the starting rank, so a document
    offset from the top — e.g. '*'-only — passed the check yet was
    silently rewritten by --fix; found 2026-07-18 while evaluating
    check/fix rule duplication.)

    A character outside PREFERRED_HIERARCHY (the tool's 6 default
    characters) additionally gets a WARNING, once per distinct
    character at its first appearance — a style suggestion, independent
    of the ERROR-level order rule.
    """
    document = _resolve_document(path, doc)
    return hierarchy_findings(document.lines, None if whole_file else document.ranges)


def hierarchy_findings(lines: list[str], ranges: list[tuple[int, int]] | None) -> list[Finding]:
    """check_hierarchy on *lines*, whose hierarchy is whole: *ranges* only
    scopes the titles another finding already reports.  CR-43 calls it on
    composed lines."""
    refusals = _structure_refusals(lines, ranges)
    punctuation_refused = _has_short_punctuation_refusal(refusals)
    if refusals and not punctuation_refused:
        # The remap depends on a reading fix refuses to choose; check_adornments
        # reports the ambiguity itself.
        return []
    # The same parser-free remap fix applies (CR-29).
    remap = _compute_hierarchy_remap(lines)
    findings: list[Finding] = []

    warned: set[str] = set()
    for style, lineno, depth in _established_style_depths(lines):
        char = style[0]
        if char not in PREFERRED_HIERARCHY and char not in warned:
            warned.add(char)
            findings.append(
                Finding(
                    lineno,
                    Severity.WARNING,
                    f"adornment {char!r} is valid but outside the tool's preferred hierarchy {PREFERRED_HIERARCHY!r}",
                    code=FindingCode.HIERARCHY_NONPREFERRED_CHAR,
                )
            )
        if style in remap:
            target = remap[style]
            if target[0] == char:
                if all(
                    # The same window check_adornments scopes its finding by.
                    _in_scope(ranges, title_index + 1, title_index + 2)
                    for title_index, event_style in _title_style_events(lines)
                    if event_style == style
                ):
                    # check_adornments already reports each of these titles
                    # as underline-only; only titles outside the checked
                    # lines need this level-wide announcement.
                    continue
                if punctuation_refused:
                    text = (
                        f"underline-only {char!r} titles are this document's level {depth}, but the "
                        f"hierarchy's level-{depth} style is {char!r} with an overline; adding that overline "
                        "would hide a short punctuation title, so structural fixes for this file are refused"
                    )
                else:
                    text = (
                        f"underline-only {char!r} titles are this document's level {depth}, but the "
                        f"hierarchy's level-{depth} style is {char!r} with an overline (fix adds the "
                        f"overline to every {char!r} title of this level)"
                    )
            else:
                if punctuation_refused:
                    overline = " and add an overline" if not style[1] and target[1] else ""
                    text = (
                        f"adornment {char!r} is this document's level {depth}, but hierarchy level {depth} "
                        f"is {target[0]!r} — established nesting depth must follow the hierarchy from '#' down; "
                        f"remapping {char!r} to {target[0]!r}{overline} would hide a short punctuation title, "
                        "so structural fixes for this file are refused"
                    )
                else:
                    text = (
                        f"adornment {char!r} is this document's level {depth}, but "
                        f"hierarchy level {depth} is {target[0]!r} — established "
                        f"nesting depth must follow the hierarchy from '#' down "
                        f"(fix remaps {char!r} to {target[0]!r}"
                        + (" and adds an overline)" if not style[1] and target[1] else ")")
                    )
            findings.append(
                Finding(
                    lineno,
                    Severity.ERROR,
                    text,
                    fixable=not punctuation_refused,
                    code=FindingCode.HIERARCHY_ORDER,
                )
            )
    return findings


def _compute_hierarchy_remap(
    lines: list[str],
    doctree: docutils.nodes.document | None = None,
) -> dict[_TitleStyle, _TitleStyle]:
    """Return a source-style to target-style hierarchy mapping.

    Extracts each adornment char's ESTABLISHED NESTING DEPTH from *lines*
    (_established_depths — nesting-depth-aware, not the same as raw
    first-appearance order once sibling subtrees are involved) and maps
    each one directly to HIERARCHY[depth - 1], returning only the
    non-identity pairs.  Returns an empty dict when no remapping is needed.

    THE single definition of the hierarchy rule: check_hierarchy derives
    its ERROR findings from this same mapping (one ERROR per pair), so the
    check and fix cannot disagree about what is a violation.

    Depth-indexed lookup rather than a positional zip against the
    established chars in scan order matters specifically when two
    DIFFERENT characters establish the SAME depth via independent sibling
    subtrees (found live, sagui, 2026-08-10 — see _established_depths):
    a positional zip would give them two different target ranks purely by
    which one's text came first; depth-indexed lookup gives them the SAME
    target rank, exactly as two subtrees at the same conceptual depth
    should end up.  An already-correct character mapping to its own
    depth's HIERARCHY slot is an identity pair and is never included.

    Applies uniformly across all of HIERARCHY (all 32 valid RST adornment
    characters), not just PREFERRED_HIERARCHY's 6 — a deliberate choice: a
    document using only a non-preferred character (e.g. '~' throughout) has
    correct == HIERARCHY[:1] == '#', so fix rewrites it into the preferred
    set the same way it already remaps preferred characters that are merely
    out of order (see docs/guide.rst, "What fix computes for you" — this
    was already established behavior for the preferred 6; this extends it
    uniformly rather than special-casing non-preferred characters).
    """
    # The canonical style of every level has an overline (check_rst's rule).
    # An underline-only style therefore always maps to an overlined target,
    # and the remap gives every title of that style its overline at once,
    # inside and outside the changed lines.  Promoting only the titles in
    # scope would split one style into two Docutils levels (CR-42).
    return {
        style: (HIERARCHY[depth - 1], True)
        for style, _lineno, depth in _established_style_depths(lines, doctree)
        if style != (HIERARCHY[depth - 1], True)
    }


def _translated_ranges(
    before: list[str],
    after: list[str],
    ranges: list[tuple[int, int]] | None,
) -> list[tuple[int, int]] | None:
    """Translate inclusive source ranges across deterministic line edits."""
    if ranges is None:
        return None
    matcher = difflib.SequenceMatcher(a=before, b=after, autojunk=False)
    opcodes = matcher.get_opcodes()
    translated: list[tuple[int, int]] = []
    for start, end in ranges:
        old_start, old_end = start - 1, end
        positions: list[int] = []
        for tag, i1, i2, j1, j2 in opcodes:
            overlap_start = max(old_start, i1)
            overlap_end = min(old_end, i2)
            if overlap_start >= overlap_end:
                continue
            if tag == "equal":
                positions.extend(range(j1 + overlap_start - i1, j1 + overlap_end - i1))
            elif j1 < j2:
                positions.extend(range(j1, j2))
            else:
                positions.append(min(j1, max(0, len(after) - 1)))
        if positions:
            translated.append((min(positions) + 1, max(positions) + 1))
    return translated


def _apply_hierarchy_remap(lines: list[str], remap: dict[_TitleStyle, _TitleStyle]) -> list[str]:
    """Apply a remap computed from the unchanged source title topology."""
    current = list(lines)
    for title_index, style in reversed(_title_style_events(lines)):
        target = remap.get(style)
        if target is None:
            continue
        target_char, target_overline = target
        title, expected = _canonical_title(current[title_index])
        if style[1]:
            current[title_index] = title
            current[title_index + 1] = target_char * expected
            if target_overline:
                current[title_index - 1] = target_char * expected
                block_start = title_index - 1
                underline_index = title_index + 1
            else:
                del current[title_index - 1]
                block_start = title_index - 1
                underline_index = title_index
        else:
            current[title_index] = title
            current[title_index + 1] = target_char * expected
            if target_overline:
                current.insert(title_index, target_char * expected)
                block_start = title_index
                underline_index = title_index + 2
            else:
                block_start = title_index
                underline_index = title_index + 1
        if underline_index + 1 < len(current) and current[underline_index + 1] != "":
            current.insert(underline_index + 1, "")
        if block_start > 0 and current[block_start - 1] != "":
            current.insert(block_start, "")
    return current


_BLOCKED_SUFFIX = "; title fixes for this file wait until this is resolved"
_SHORT_PUNCTUATION_REFUSAL = "short punctuation title"
_UNSEPARATED_TITLE_REMEDY = (
    "if it is a title, add a blank line before it (before its overline, if it has one); if it is text, "
    "mark the block as literal or break the title-like punctuation"
)


def _physical_title(lines: list[str], title_index: int, physical_lines: _PhysicalLines) -> str:
    """Return a title's stripped physical spelling when its origin is whole.

    Include composition expands tabs before the lexical title model measures
    geometry.  Findings still identify a title at its physical coordinate, so
    their quote uses the corresponding physical line.  A missing mapping is a
    standalone title or an unproven partial origin and deliberately retains the
    composed spelling.
    """
    source = lines[title_index] if physical_lines is None else physical_lines.get(title_index, lines[title_index])
    return source.strip()


def _short_punctuation_title_refusals(lines: list[str]) -> list[Finding]:
    """Refuse the overline that would make a short punctuation title vanish.

    Docutils recognizes the underline-only shape only by rewinding a short
    potential overline into title text.  Wrapping that text in check_rst's
    normal overline form instead returns it to ``Line.underline``, where it is
    an invalid marker rather than a title.  No parser-free structural edit is
    safe for a file whose requested fix depends on this shape.
    """
    findings: list[Finding] = []
    for title_index, status in _underline_candidates(lines):
        if status != "title" or not _is_short_line_title_text(lines, title_index):
            continue
        title = lines[title_index].strip()
        findings.append(
            Finding(
                lineno=title_index + 1,
                severity=Severity.ERROR,
                text=(
                    f"{_SHORT_PUNCTUATION_REFUSAL} {title!r} cannot take the required overline: "
                    "Docutils would stop treating it as title text; structural fixes for this file are refused"
                ),
                fixable=False,
                code=FindingCode.ADORNMENT_UNDERLINE_ONLY,
            )
        )
    return findings


def _has_short_punctuation_refusal(findings: tuple[Finding, ...]) -> bool:
    """Return whether *findings* are the fail-closed punctuation refusal."""
    return bool(findings) and all(finding.text.startswith(_SHORT_PUNCTUATION_REFUSAL) for finding in findings)


def _mixed_style_findings(lines: list[str], ranges: list[tuple[int, int]] | None) -> list[Finding]:
    """Report every title whose character the document uses in both forms.

    Candidate geometry: one adornment character used by at least one
    overlined title and at least one underline-only title.  The
    reStructuredText specification makes those two distinct styles, so
    Docutils reads two levels; the former placeholder convention meant one.
    The source cannot say which the author meant: a first occurrence, a new
    file or a document changing conventions has no history to consult, and
    the document-wide remap would rewrite such titles outside the changed
    lines too.  So the whole document is refused, whatever the scope
    (D4, CR-28, CR-39).

    Every underline-only title of such a character is reported.  In hunk
    scope an overlined title of it inside the changed lines is reported as
    well, because the edit may be that title; whole-file scope reports only
    the underline-only titles, which keeps a page with many overlined titles
    readable.  Each message names both resolutions.
    """
    forms: dict[str, dict[bool, list[int]]] = {}
    for title_index, (char, overline) in _title_style_events(lines):
        forms.setdefault(char, {}).setdefault(overline, []).append(title_index)
    free = _next_free_adornment_char(lines)
    alternative = f" such as {free!r}" if free is not None else ""
    findings: list[Finding] = []
    for char, by_form in forms.items():
        if len(by_form) < 2:
            continue
        overlined, underlined = by_form[True], by_form[False]
        first_over, first_under = lines[overlined[0]].strip(), lines[underlined[0]].strip()
        for title_index in underlined:
            title = lines[title_index].strip()
            findings.append(
                Finding(
                    lineno=title_index + 1,
                    severity=Severity.ERROR,
                    text=(
                        f"underline-only title {title!r} uses {char!r}, which this document also uses with an "
                        f"overline (line {overlined[0] + 1}: {first_over!r}); Docutils reads the two forms as "
                        f"different levels, so fix cannot tell which level {title!r} belongs to — give "
                        f"{title!r} an overline like {first_over!r} to put it at that level, or use another "
                        f"adornment character{alternative} to keep it a level of its own"
                    ),
                    fixable=False,
                    code=FindingCode.HIERARCHY_AMBIGUOUS_STYLE,
                )
            )
        for title_index in overlined:
            if ranges is None or not _in_scope(ranges, title_index - 1, title_index + 3):
                continue
            title = lines[title_index].strip()
            findings.append(
                Finding(
                    lineno=title_index + 1,
                    severity=Severity.ERROR,
                    text=(
                        f"title {title!r} uses {char!r} with an overline, while this document also uses "
                        f"{char!r} without one (line {underlined[0] + 1}: {first_under!r}); Docutils reads "
                        f"the two forms as different levels, so fix cannot tell which level {title!r} belongs "
                        f"to — drop its overline to put it at {first_under!r}'s level, or use another "
                        f"adornment character{alternative} to keep it a level of its own"
                    ),
                    fixable=False,
                    code=FindingCode.HIERARCHY_AMBIGUOUS_STYLE,
                )
            )
    findings.sort(key=lambda finding: finding.lineno)
    return findings


def _unseparated_title_findings(
    lines: list[str],
    doctree: docutils.nodes.document | None,
    *,
    blocking: bool,
    physical_lines: _PhysicalLines = None,
) -> list[Finding]:
    """Report each title candidate the parser-free model cannot prove.

    Candidate geometry: an underline-only title directly after a non-blank
    line that is not a list item.  Docutils may read it as a section title
    (after a field list or a comment) or as the end of a paragraph; the
    parser-free model fails closed and models neither.  Without a doctree
    (fix and diff) the explanation stays neutral; with one (check) it names
    Docutils' reading.  All are non-fixable.  A candidate Docutils reads as
    paragraph text is a WARNING, because that paragraph is valid RST, unless
    it blocks a fix; every other candidate is an ERROR.
    """
    docutils_titles: set[int] = set()
    if doctree is not None:
        docutils_titles = {
            title_index for title_index, status in _underline_candidates(lines, doctree) if status == "title"
        }
    findings: list[Finding] = []
    for block in _overline_title_blocks(lines):
        construct_index = block.index - 2
        if construct_index < 0 or not _is_proven_non_title_construct(lines, construct_index):
            continue
        construct = lines[construct_index].strip()
        title = _physical_title(lines, block.index, physical_lines)
        findings.append(
            Finding(
                lineno=block.index + 1,
                severity=Severity.ERROR,
                text=(
                    f"Docutils reads {construct!r} as markup, not as a title; the title block for {title!r} "
                    f"directly follows it without a blank line, so fix cannot prove its overline — "
                    f"{_UNSEPARATED_TITLE_REMEDY}" + (_BLOCKED_SUFFIX if blocking else "")
                ),
                fixable=False,
                code=FindingCode.ADORNMENT_UNSEPARATED_TITLE,
            )
        )
    for title_index, status in _underline_candidates(lines):
        if status != "unproven":
            continue
        title = _physical_title(lines, title_index, physical_lines)
        if doctree is None:
            text = (
                f"{title!r} directly follows a non-blank line, so fix cannot tell whether it is a "
                f"section title — {_UNSEPARATED_TITLE_REMEDY}"
            )
        elif title_index in docutils_titles:
            text = (
                f"Docutils reads {title!r} as a section title, but it directly follows a non-blank "
                f"line, so fix cannot prove it is one — {_UNSEPARATED_TITLE_REMEDY}"
            )
        else:
            # Docutils reads valid paragraph text, so on its own this is a
            # WARNING; while it blocks a fix it is an ERROR (CR-41).
            text = (
                f"{title!r} and the line under it directly follow a non-blank line, so Docutils reads "
                f"them as paragraph text — {_UNSEPARATED_TITLE_REMEDY}"
            )
        findings.append(
            Finding(
                lineno=title_index + 1,
                severity=Severity.ERROR
                if blocking or doctree is None or title_index in docutils_titles
                else Severity.WARNING,
                text=text + (_BLOCKED_SUFFIX if blocking else ""),
                fixable=False,
                code=FindingCode.ADORNMENT_UNSEPARATED_TITLE,
            )
        )
    findings.sort(key=lambda finding: finding.lineno)
    return findings


type StructureStage = Callable[[list[str], list[tuple[int, int]] | None], tuple[list[str], tuple[Finding, ...]]]
"""A fix plan's structural stage: lines and 1-based ranges in, the fixed lines
and the refusals that block them out.  ``_structure_plan`` judges a file alone;
``_contexts.ContextStage`` judges it in its include contexts (CR-43)."""


def _structure_plan(
    lines: list[str],
    ranges: list[tuple[int, int]] | None,
    doctree: docutils.nodes.document | None = None,
) -> tuple[list[str], tuple[Finding, ...]]:
    """Return the structural fix and the ambiguities that refuse it.

    Fix never chooses between two readings of the same source.  When the
    shared parser-free title model holds an ambiguity, the file keeps every
    title and adornment line unchanged, and each ambiguity is returned as a
    non-fixable ERROR for check to report and fix and diff to refuse with.

    A title candidate the model cannot prove refuses only a fix that would
    change something: the remaining fix may depend on it (a correct heading
    was remapped around one, CR-29), and nothing is left to protect when the
    fix is empty.  *doctree* only words the findings; it never changes which
    files are refused, so check and the parser-free fix agree.
    """
    shared = _shared_adornment_findings(lines)
    if shared:
        return list(lines), tuple(shared)
    mixed = _mixed_style_findings(lines, ranges)
    if mixed:
        return list(lines), tuple(mixed)
    fixed = _unblocked_structure_fixes(lines, ranges)
    if fixed != lines:
        short_punctuation = _short_punctuation_title_refusals(lines)
        if short_punctuation:
            return list(lines), tuple(short_punctuation)
        unseparated = _unseparated_title_findings(lines, doctree, blocking=True)
        if unseparated:
            return list(lines), tuple(unseparated)
    return fixed, ()


def _structure_refusals(
    lines: list[str],
    ranges: list[tuple[int, int]] | None,
    doctree: docutils.nodes.document | None = None,
) -> tuple[Finding, ...]:
    """Return the title-model ambiguities that block this file's structural fix."""
    return _structure_plan(lines, ranges, doctree)[1]


def _compute_structure_fixes(lines: list[str], ranges: list[tuple[int, int]] | None) -> list[str]:
    """Return the structural fix, or *lines* unchanged when it is refused."""
    return _structure_plan(lines, ranges)[0]


def _unblocked_structure_fixes(lines: list[str], ranges: list[tuple[int, int]] | None) -> list[str]:
    """Compose the hierarchy remap with adornment fixes — one converging pass.

    The remap is a whole-document property (a character's rank has no
    meaning per-hunk), so it rewrites adornment lines regardless of
    *ranges*.  Every line it rewrites therefore joins the adornment-fix
    scope: after fix writes the file, git would report those lines as
    changed anyway — fixing their geometry in the same pass is what makes
    bare fix converge in one run instead of two.  (Found in a downstream project's
    coding-standards.rst, 2026-07-20: pass 1 remapped chars document-wide
    but preserved wrong widths outside the diff scope; only the write
    itself pulled those lines into scope for a second pass.)
    """
    if ranges is None:
        promoted = _compute_adornment_fixes(lines, None)
        return _apply_hierarchy_remap(promoted, _compute_hierarchy_remap(promoted))
    remapped = _apply_hierarchy_remap(lines, _compute_hierarchy_remap(lines))
    translated_ranges = _translated_ranges(lines, remapped, ranges)
    return _compute_adornment_fixes(remapped, translated_ranges)


def fix_structure(
    path: pathlib.Path,
    whole_file: bool,
    *,
    project_root: pathlib.Path | None = None,
) -> bool:
    """Apply hierarchy remap + adornment fixes to *path* in-place, one pass.

    Returns True if the file was modified, False if it was already correct.
    """
    text = _read_normalized(path)
    lines = text.splitlines()
    trailing_newline = text.endswith("\n")
    ranges = None if whole_file else _changed_line_ranges(path, project_root)

    new_lines = _compute_structure_fixes(lines, ranges)
    if new_lines == lines:
        return False

    _atomic_write_bytes(
        path,
        ("\n".join(new_lines) + ("\n" if trailing_newline else "")).encode("utf-8"),
    )
    return True


def diff_structure(path: pathlib.Path, whole_file: bool) -> str:
    """Return a unified diff of what fix_structure would change.

    Returns an empty string when no fixes are needed.  Previews the
    composed result — remapped characters at canonical widths — never
    the remap-only intermediate a two-pass sequence would show.
    """
    text = _read_normalized(path)
    lines = text.splitlines()
    ranges = None if whole_file else _changed_line_ranges(path)

    new_lines = _compute_structure_fixes(lines, ranges)
    if new_lines == lines:
        return ""

    pstr = str(path)
    return "".join(
        difflib.unified_diff(
            [line + "\n" for line in lines],
            [line + "\n" for line in new_lines],
            fromfile=pstr,
            tofile=pstr,
        )
    )


def _next_free_adornment_char(lines: list[str]) -> str | None:
    """Return the first HIERARCHY character not yet used as a title
    adornment anywhere in *lines*, or None if all 32 are already in use.

    Reusing an already-established character for entitle's own new
    placeholder would make it a SIBLING of whatever established that
    character's depth (docutils' own rule: an already-seen style always
    returns to its established depth), not a new, shallower parent — the
    one thing entitle must never do.  A genuinely unused character is
    always assigned exactly one level deeper than nothing (depth 1),
    regardless of what the rest of the document already contains.
    """
    used = {char for _, char in _title_char_events(lines)}
    return next((char for char in HIERARCHY if char not in used), None)


def _first_title_start(lines: list[str]) -> int | None:
    """Return the first title block's start, including its overline."""
    events = _title_char_events(lines)
    if not events:
        return None
    idx, _char = events[0]
    block_starts = {block.index for block in _overline_title_blocks(lines)}
    return idx - 1 if idx in block_starts else idx


_ENTITLE_FRONT_MATTER_TYPES = (
    docutils.nodes.comment,
    docutils.nodes.substitution_definition,
    docutils.nodes.target,
)
_TOP_LEVEL_INCLUDE_RE = re.compile(r"^\.\.\s+include::(?:\s|$)")


def _entitle_insertion(lines: list[str]) -> int:
    """Return the boundary between leading front matter and document body.

    The first title is not a sufficient boundary: valid introductory prose
    may precede it, while a titleless document may still begin with comments,
    targets, or substitutions.  Bare Docutils already distinguishes those
    nodes, so use its live parse rather than guessing from ``..`` prefixes.
    External file insertion and raw content are disabled: placement must not
    expand entitle's one-file trust boundary.  A body node without source
    coordinates is refused; inserting on a guessed line could leave content
    outside the new wrapper.
    """
    document = _helpers._parse_rst(
        pathlib.Path("<entitle>"),
        text="\n".join(lines),
        allow_external_content=False,
    )
    first_title = _first_title_start(lines)
    for node in document.children:
        if isinstance(node, _ENTITLE_FRONT_MATTER_TYPES):
            continue
        if isinstance(node, docutils.nodes.section) and first_title is not None:
            return first_title
        lineno = node.line
        if not isinstance(lineno, int) or lineno < 1:
            raise ValueError(
                f"cannot determine where {node.__class__.__name__} body content starts; the document was not changed"
            )
        return lineno - 1

    # An empty document has no front matter to preserve.  If Docutils found
    # only front-matter nodes, append the title after their complete source.
    return len(lines) if document.children else 0


def _compute_entitle_lines(lines: list[str], name: str) -> list[str]:
    """Insert *name* as a new depth-1 title above *lines*' existing
    top-level content, then renormalize the whole document with the same
    hierarchy remap + adornment fixer ``fix`` already uses.

    Raises ValueError when *name* cannot become a title (empty, spans
    more than one line, or is itself indistinguishable from a bare
    adornment line — any of these would make the inserted placeholder
    invisible to iter_title_blocks/iter_underline_only, silently
    producing a no-op instead of a new title), or when every adornment
    character is already in use (never silently reuse one — that risks
    an incorrect nesting rather than a clean failure).

    A blank line always follows the new placeholder, even though a
    bare underline-only candidate does not strictly need one: without
    it, an EXISTING underline-only title glued directly after the
    insertion point would let the placeholder's own underline be
    misread as that title's overline, merging two distinct titles into
    one (found by direct trace before this was ever run — not assumed).
    Docutils requires a blank line before an overline in the first
    place, so no equivalent gap is needed on the leading side; a
    missing one there is already one of _compute_adornment_fixes' own
    fixable cases.
    """
    stripped = name.strip()
    if not stripped:
        raise ValueError("entitle name must not be empty")
    if "\n" in name or "\r" in name:
        raise ValueError("entitle name must be a single line")
    if _is_adornment(stripped):
        raise ValueError(f"entitle name {name!r} is indistinguishable from an adornment line")
    # Entitle deliberately reads and writes one physical source.  A top-level
    # include can contribute the live sections that need a common parent, but
    # the disabled-external-content placement parse cannot see them.  Refuse
    # even include modes that may ultimately be non-structural: deciding their
    # effect would itself expand this command's one-file parsing boundary.
    if any(_TOP_LEVEL_INCLUDE_RE.match(line) for line in lines):
        raise ValueError("top-level include composition is outside entitle's one-file safety boundary")
    # A refused plan changes nothing, which would leave the inserted title raw
    # and nothing demoted, so refuse first.  Judge the file as written, so the
    # refusal carries check's code and source line and quotes lines and a
    # remedy of that file; entitle always changes the structure, so a
    # candidate the model cannot prove blocks it.
    refusals = (
        _shared_adornment_findings(lines)
        or _mixed_style_findings(lines, None)
        or _unseparated_title_findings(lines, None, blocking=True)
    )
    if refusals:
        first = refusals[0]
        raise ValueError(f"title structure is ambiguous at line {first.lineno} ({first.code}): {first.text}")
    char = _next_free_adornment_char(lines)
    if char is None:
        raise ValueError("every adornment character is already in use — cannot add a new top-level title")
    insertion = _entitle_insertion(lines)
    separator = [""] if insertion > 0 and lines[insertion - 1] else []
    inserted = [*separator, name, char * 9, ""]
    new_lines = [*lines[:insertion], *inserted, *lines[insertion:]]
    fixed, introduced = _structure_plan(new_lines, None)
    if introduced:
        # Unreachable while the inserted title uses a free character between
        # blank lines: it can neither share an adornment line, nor mix forms,
        # nor follow a non-blank line.  Fail closed if that ever changes.
        raise ValueError(f"the inserted title would make the title structure ambiguous ({introduced[0].code})")
    return fixed


def _compute_entitle_text(source: str, name: str) -> str:
    """Return entitle's complete raw-to-final transformation."""
    normalized, _findings = _normalize_source(source)
    trailing_newline = normalized.endswith("\n")
    new_lines = _compute_entitle_lines(normalized.splitlines(), name)
    return "\n".join(new_lines) + ("\n" if trailing_newline else "")


def _diff_lines(text: str) -> list[str]:
    """Keep LF-framed patch lines and mark an unterminated final line."""
    lines = io.StringIO(text, newline="\n").readlines()
    if lines and not lines[-1].endswith("\n"):
        # Keep the marker attached to its logical line through diff matching.
        lines[-1] += "\n\\ No newline at end of file\n"
    return lines


def render_unified_diff(path: pathlib.Path, original: str, fixed: str) -> str:
    """Render a patch between the exact source and write-plan texts."""
    pstr = str(path)
    return "".join(
        difflib.unified_diff(
            _diff_lines(original),
            _diff_lines(fixed),
            fromfile=pstr,
            tofile=pstr,
        )
    )


def diff_entitle(path: pathlib.Path, name: str) -> str:
    """Return a unified diff of inserting *name* as this document's new
    depth-1 title.  Never empty: entitle always changes something."""
    source = _read_source(path)
    fixed = _compute_entitle_text(source, name)

    return render_unified_diff(path, source, fixed)


def fix_entitle(path: pathlib.Path, name: str) -> bool:
    """Insert *name* as this document's new depth-1 title, in place.

    Returns True (entitle always changes something) after a successful
    write, matching fix_structure's boolean shape for a consistent
    caller contract even though the False branch cannot occur here.
    """
    source = _read_source(path)
    fixed = _compute_entitle_text(source, name)
    if fixed == source:
        return False

    _atomic_write_bytes(path, fixed.encode("utf-8"))
    return True


def diff_fixes(
    path: pathlib.Path,
    whole_file: bool,
    *,
    include_structure: bool,
    include_blank_lines: bool = False,
    collapse_title_spaces: bool = False,
    single_space_prose: bool = False,
    project_root: pathlib.Path | None = None,
    include_guard: str | None = None,
    structure: StructureStage | None = None,
) -> str:
    """Return one raw-to-final diff for the fix stages enabled by the CLI.

    Hygiene normalization feeds the structure fixer in ``--fix`` mode, and
    the opt-in blank-line stage follows both, so ``--diff`` must preview that
    same composition.  Diffing from the raw source also makes hygiene-only
    changes (including trailing whitespace) visible instead of losing them
    behind ``_read_normalized``.
    """
    return render_plan_diff(
        _plan_fix(
            path,
            whole_file,
            include_structure=include_structure,
            include_blank_lines=include_blank_lines,
            collapse_title_spaces=collapse_title_spaces,
            single_space_prose=single_space_prose,
            project_root=project_root,
            include_guard=include_guard,
            structure=structure,
        )
    )


def render_plan_diff(plan: FixPlan) -> str:
    """Return the raw-to-final unified diff of *plan*, or "" when unchanged."""
    if not plan.changed:
        return ""
    return render_unified_diff(plan.path, plan.original, plan.fixed)


def _apply_structure_to_text(
    text: str, ranges: list[tuple[int, int]] | None, structure: StructureStage | None = None
) -> str:
    """Return *text* after the converging raw-line structural fixer."""
    lines = text.splitlines()
    trailing_newline = text.endswith("\n")
    fixed = "\n".join((structure or _structure_plan)(lines, ranges)[0])
    return fixed + ("\n" if trailing_newline else "")


def _title_spans(lines: list[str]) -> list[tuple[int, int]]:
    """Return each title's 1-based inclusive physical span, in document order.

    A block spans overline through underline; an underline-only title spans
    its text and underline.  These are the same scanners the fixer rewrites
    through, and fix never adds or removes a title, so the k-th span before
    and after fixing belong to the same title even when inserted overlines
    or blank lines shift every line number below it.
    """
    return [
        (title_index, title_index + 2) if style[1] else (title_index + 1, title_index + 2)
        for title_index, style in _title_style_events(lines)
    ]


def _diagnostics_by_title(
    spans: list[tuple[int, int]],
    diagnostics: list[tuple[int, FindingCode]],
) -> set[tuple[int, FindingCode]]:
    """Map (line, code) diagnostics to (title ordinal, code); drop unowned lines."""
    starts = [start for start, _end in spans]
    owned: set[tuple[int, FindingCode]] = set()
    for line, code in diagnostics:
        ordinal = bisect.bisect_right(starts, line) - 1
        if ordinal >= 0 and line <= spans[ordinal][1]:
            owned.add((ordinal, code))
    return owned


def _pending_fixable_titles(
    path: pathlib.Path,
    document: Document,
    ranges: list[tuple[int, int]] | None,
    findings: list[Finding],
    source: str,
) -> tuple[PendingTitle, ...]:
    """Return selected titles a pending adornment fix would restore.

    This is CR-34's parser-free half of the proof. A candidate must own an
    exact fixable adornment finding, be absent from Docutils' current section
    tree, survive the same structural computation ``fix`` uses, and keep its
    ordinal across that computation. First-encounter style rank in the fixed
    model supplies the section depth used by autosectionlabel's maximum-depth
    setting. Any disagreement fails closed.
    """
    before_events = _title_style_events(document.lines)
    before_spans = _title_spans(document.lines)
    owned = _diagnostics_by_title(
        before_spans,
        [
            (finding.lineno, finding.code)
            for finding in findings
            if finding.fixable and finding.source is None and finding.code.value.startswith("adornment.")
        ],
    )
    owned_ordinals = {ordinal for ordinal, _code in owned}
    if not owned_ordinals:
        return ()

    current_lines = {
        entry.lineno for entry in build_outline(path, doc=document) if entry.provenance is None and entry.lineno > 0
    }
    fixed = _apply_structure_to_text(document.text, ranges)
    if fixed == document.text:
        return ()
    fixed_lines = fixed.splitlines()
    after_events = _title_style_events(fixed_lines)
    if len(before_events) != len(after_events):
        return ()

    style_depths: dict[_TitleStyle, int] = {}
    pending: list[PendingTitle] = []
    for ordinal, ((before_index, _before_style), (after_index, after_style)) in enumerate(
        zip(before_events, after_events, strict=True)
    ):
        depth = style_depths.setdefault(after_style, len(style_depths) + 1)
        lineno = before_index + 1
        if ordinal not in owned_ordinals or lineno in current_lines:
            continue
        pending.append(
            PendingTitle(
                path=path.resolve(),
                source=source,
                lineno=lineno,
                title=fixed_lines[after_index].strip(),
                depth=depth,
            )
        )
    return tuple(pending)


def _fix_resolved_title_diagnostics(
    path: pathlib.Path,
    text: str,
    ranges: list[tuple[int, int]] | None,
) -> ResolvedTitleDiagnostics:
    """Return the title diagnostics that fix provably removes from *text*.

    Candidate geometry: every title diagnostic docutils reports inside a
    title's physical span of the normalized source.  Semantic predicate: the
    same diagnostic class is absent from that same title after applying the
    exact structural fix ``fix --fast`` would write for this scope.  A Sphinx
    title diagnostic is a restatement of a suppressed fixable defect only
    when it matches one returned (span, code) pair — a same-title link alone
    is not proof, because a fixed title can still skip a level.

    Fail-closed: an unchanged fix, a different title count after fixing, or
    a diagnostic bare docutils does not reproduce yields no proof, and the
    Sphinx diagnostic stays visible.
    """
    fixed = _apply_structure_to_text(text, ranges)
    if fixed == text:
        return frozenset()
    before_spans = _title_spans(text.splitlines())
    after_spans = _title_spans(fixed.splitlines())
    if len(before_spans) != len(after_spans):
        return frozenset()
    before = _diagnostics_by_title(before_spans, _docutils_title_diagnostics(path, text))
    after = _diagnostics_by_title(after_spans, _docutils_title_diagnostics(path, fixed))
    return frozenset((before_spans[ordinal], code) for ordinal, code in before - after)


def _changed_line_count(before: str, after: str) -> int:
    """Count lines affected by replacements, insertions, or deletions."""
    matcher = difflib.SequenceMatcher(a=before.splitlines(), b=after.splitlines(), autojunk=False)
    return sum(max(i2 - i1, j2 - j1) for tag, i1, i2, j1, j2 in matcher.get_opcodes() if tag != "equal")


def _plan_fix(
    path: pathlib.Path,
    whole_file: bool,
    *,
    include_structure: bool,
    include_blank_lines: bool = False,
    collapse_title_spaces: bool = False,
    single_space_prose: bool = False,
    project_root: pathlib.Path | None = None,
    include_guard: str | None = None,
    include_guard_kind: str | None = None,
    structure: StructureStage | None = None,
) -> FixPlan:
    """Compute a fix, refusing a title-model change the include guard forbids.

    *include_guard* is the refusal text for a file whose include context the
    caller cannot judge (CR-43): a possible fragment, a declared one, an
    uncovered file, or an incomplete include graph.  The file may still change
    in every way that keeps its title model, meaning its titles and their
    styles in order: byte hygiene, the editorial stages, and pure adornment
    geometry.  Such a change is the same in every context.  A plan that would
    add, drop or restyle a title is replaced by the plan without the
    structural stage, carrying an include.context-unavailable refusal anchored
    on the first title that would change.

    *structure* replaces the standalone structural stage: full mode passes
    one that judges the file in its include contexts, so the guard then
    weighs the edit those contexts agree on.
    """

    def planned(enabled: bool) -> FixPlan:
        return _plan_fix_unguarded(
            path,
            whole_file,
            include_structure=enabled,
            include_blank_lines=include_blank_lines,
            collapse_title_spaces=collapse_title_spaces,
            single_space_prose=single_space_prose,
            project_root=project_root,
            structure=structure,
        )

    plan = planned(include_structure)
    if include_guard is None or not include_structure:
        return plan
    normalized, _findings, _counts = _normalize_source_detailed(plan.original)
    before = _title_style_events(normalized.splitlines())
    after = _title_style_events(plan.fixed.splitlines())
    if [style for _index, style in before] == [style for _index, style in after]:
        return plan
    changed = next((old for old, new in zip(before, after, strict=False) if old[1] != new[1]), None)
    if changed is None:
        changed = before[len(after)] if len(before) > len(after) else after[len(before)]
    unstructured = planned(False)
    refusal = Finding(
        lineno=changed[0] + 1,
        severity=Severity.ERROR,
        text=include_guard,
        fixable=False,
        code=FindingCode.INCLUDE_CONTEXT_UNAVAILABLE,
    )
    return dataclasses.replace(
        unstructured,
        refusals=(*plan.refusals, refusal),
        include_refusal_kind=include_guard_kind,
    )


def _plan_fix_unguarded(
    path: pathlib.Path,
    whole_file: bool,
    *,
    include_structure: bool,
    include_blank_lines: bool = False,
    collapse_title_spaces: bool = False,
    single_space_prose: bool = False,
    project_root: pathlib.Path | None = None,
    structure: StructureStage | None = None,
) -> FixPlan:
    """Compute and verify a complete deterministic fix without writing.

    Phase 0 feeds the opt-in editorial text stage, then Phase 1 structural
    correction, then the opt-in blank-line normalizer.  Re-applying every
    enabled pure computation to the target is the local convergence
    postcondition; failure aborts the caller's complete plan set before any
    file is mutated.
    """
    original = _read_source(path)
    normalized, _findings, counts = _normalize_source_detailed(original)
    ranges = None if whole_file or not include_structure else _changed_line_ranges(path, project_root)
    # A malformed underline-only placeholder may not yet be a title node, so
    # title-space evidence cannot classify it until the structural pass adds
    # the required overline.  Materialize that structure first, collapse the
    # now-proven title text, then rebuild geometry from the collapsed title in
    # the same plan.  Reapplying this composition is a fixed point.
    stage = structure or _structure_plan
    editorial_source = (
        _apply_structure_to_text(normalized, ranges, stage)
        if include_structure and collapse_title_spaces
        else normalized
    )
    editorial_fixed, space_counts = _normalize_text_spaces(
        path,
        editorial_source,
        collapse_titles=collapse_title_spaces,
        single_space_prose=single_space_prose,
    )
    structure_fixed = _apply_structure_to_text(editorial_fixed, ranges, stage) if include_structure else editorial_fixed
    refusals = stage(editorial_fixed.splitlines(), ranges)[1] if include_structure else ()
    fixed = structure_fixed
    blank_lines_removed = 0
    if include_blank_lines:
        fixed, blank_lines_removed = _normalize_blank_lines(path, fixed)
    counts = counts.with_structural_lines(
        _changed_line_count(editorial_fixed, structure_fixed) if include_structure else 0
    )

    convergence_ranges = _translated_ranges(normalized.splitlines(), fixed.splitlines(), ranges)
    converged, _findings, _counts = _normalize_source_detailed(fixed)
    if include_structure and collapse_title_spaces:
        converged = _apply_structure_to_text(converged, convergence_ranges, stage)
    converged, _space_counts = _normalize_text_spaces(
        path,
        converged,
        collapse_titles=collapse_title_spaces,
        single_space_prose=single_space_prose,
    )
    if include_structure:
        converged = _apply_structure_to_text(converged, convergence_ranges, stage)
    if include_blank_lines:
        converged, _removed = _normalize_blank_lines(path, converged)
    if converged != fixed:
        raise RuntimeError("deterministic fix plan did not converge in one pass")

    return FixPlan(
        path=path,
        original=original,
        fixed=fixed,
        counts=counts,
        text_space_counts=space_counts,
        blank_lines_removed=blank_lines_removed,
        refusals=refusals,
    )


def _apply_fix_plan(plan: FixPlan) -> FixResult:
    """Write one precomputed plan and return its structured result."""
    if plan.changed:
        if plan.path.read_bytes() != plan.original.encode("utf-8"):
            raise RuntimeError("source changed after fix planning; file left untouched")
        _atomic_write_bytes(plan.path, plan.fixed.encode("utf-8"))
    return FixResult(path=plan.path, changed=plan.changed, counts=plan.counts)


def _blank_line_candidate(text: str) -> tuple[str, int]:
    """Collapse every redundant separator or EOF blank run mechanically.

    This helper knows only source geometry.  Its result must never be used
    without the doctree-equivalence gate in :func:`_normalize_blank_lines`:
    an apparently empty separator can be content in a literal-like block.
    A leading run before real content is removed completely.  At EOF, the one
    empty ``split`` element that represents a normal final newline is retained;
    duplicates are candidates for the same semantic gate as interior
    separators.  An all-blank source has no first element and is retained.
    """
    lines = text.split("\n")
    output: list[str] = []
    removed = 0
    index = 0
    while index < len(lines):
        if lines[index] != "":
            output.append(lines[index])
            index += 1
            continue

        end = index
        while end < len(lines) and lines[end] == "":
            end += 1
        run_length = end - index
        is_leading_before_content = index == 0 and end < len(lines)
        has_preceding_content = index > 0
        if is_leading_before_content:
            removed += run_length
        elif has_preceding_content and run_length > 1:
            output.append("")
            removed += run_length - 1
        else:
            output.extend(lines[index:end])
        index = end
    return "\n".join(output), removed


def _doctree_fingerprint(path: pathlib.Path, text: str) -> str:
    """Return docutils' semantic tree representation for a source variant."""
    # docutils ships no inline types, so pformat() is Any to mypy even though
    # its runtime contract is text.  Materialize that boundary explicitly.
    return str(_helpers._parse_rst(path, text=text).pformat())


def _normalize_blank_lines(path: pathlib.Path, text: str) -> tuple[str, int]:
    """Collapse only separator and EOF blank runs invisible to docutils.

    *text* is the Phase 0-normalized source.  First try the common case as one
    parse: if collapsing every candidate preserves the complete doctree,
    accept it.  If any whitespace-preserving construct makes that batch
    unsafe, retry each run independently so safe block separators elsewhere
    in the same document are still normalized.
    This semantic gate is the reason the operation is opt-in and unavailable
    in the parser-free ``fix --fast`` / ``diff --fast`` modes.
    Contract: ``docs/guide.rst``, "Opt-in blank-line
    normalization".
    """
    candidate, candidate_removed = _blank_line_candidate(text)
    if not candidate_removed:
        return text, 0

    fingerprint = _doctree_fingerprint(path, text)
    if _doctree_fingerprint(path, candidate) == fingerprint:
        return candidate, candidate_removed

    current = text
    removed = 0
    cursor = 0
    while True:
        lines = current.split("\n")
        index = cursor
        while index < len(lines) and lines[index] != "":
            index += 1
        if index == len(lines):
            break
        end = index
        while end < len(lines) and lines[end] == "":
            end += 1
        run_length = end - index
        is_leading_before_content = index == 0 and end < len(lines)
        has_preceding_content = index > 0
        if is_leading_before_content:
            replacement: list[str] = []
            removed_in_trial = run_length
        elif has_preceding_content and run_length > 1:
            replacement = [""]
            removed_in_trial = run_length - 1
        else:
            cursor = end
            continue

        trial = "\n".join([*lines[:index], *replacement, *lines[end:]])
        if _doctree_fingerprint(path, trial) == fingerprint:
            current = trial
            removed += removed_in_trial
            cursor = index + len(replacement)
        else:
            cursor = end
    return current, removed


def fix_blank_lines(path: pathlib.Path) -> int:
    """Apply parser-equivalent blank-separator normalization to *path*.

    Return the number of source lines removed.  A zero result performs no
    write, preserving timestamps and making the operation a fixed point.
    """
    text = _read_normalized(path)
    normalized, removed = _normalize_blank_lines(path, text)
    if removed:
        _atomic_write_bytes(path, normalized.encode("utf-8"))
    return removed


_INTERNAL_ASCII_SPACES_RE = re.compile(r"(?<=\S) {2,}(?=\S)")


_TEXT_NODE_SPACES_RE = re.compile(r" {2,}")


def _grid_table_line_indexes(text: str) -> set[int]:
    """Return source rows lexically owned by complete grid-table blocks."""
    lines = text.splitlines()
    owned: set[int] = set()
    index = 0
    while index < len(lines):
        stripped = lines[index].lstrip()
        if not (stripped.startswith("+") and stripped.endswith("+") and "-" in stripped):
            index += 1
            continue
        end = index
        while end < len(lines) and lines[end].lstrip().startswith(("+", "|")):
            end += 1
        if end - index >= 3 and lines[end - 1].lstrip().startswith("+"):
            owned.update(range(index, end))
        index = max(end, index + 1)
    return owned


_LITERAL_DIRECTIVE_RE = re.compile(r"^\s*\.\.\s+(?:code|code-block|sourcecode|raw|parsed-literal|math)::(?:\s|$)")


def _literal_block_line_indexes(text: str) -> set[int]:
    """Return indented source rows owned by literal or fixed-text blocks."""
    lines = text.splitlines()
    owned: set[int] = set()
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not (stripped.endswith("::") or _LITERAL_DIRECTIVE_RE.match(line)):
            continue
        base_indent = len(line) - len(line.lstrip())
        content = index + 1
        while content < len(lines) and not lines[content].strip():
            content += 1
        if content >= len(lines) or len(lines[content]) - len(lines[content].lstrip()) <= base_indent:
            continue
        end = content
        while end < len(lines):
            if lines[end].strip() and len(lines[end]) - len(lines[end].lstrip()) <= base_indent:
                break
            end += 1
        owned.update(range(content, end))
    return owned


def _simple_table_protected_spans(text: str) -> dict[int, list[tuple[int, int]]]:
    """Return structural column-padding spans for lexical simple tables."""
    lines = text.splitlines()
    protected: dict[int, list[tuple[int, int]]] = {}
    open_rules: dict[tuple[tuple[int, int], ...], int] = {}
    for index, line in enumerate(lines):
        if not line.strip():
            open_rules.clear()
            continue
        if re.fullmatch(r"\s*=+(?:\s+=+)+\s*", line) is None:
            continue
        runs = tuple(match.span() for match in re.finditer(r"=+", line))
        start = open_rules.get(runs)
        if start is not None:
            gaps = [(left[1], right[0]) for left, right in itertools.pairwise(runs)]
            for row_index in range(start, index + 1):
                row = lines[row_index]
                protected[row_index] = [(0, len(row))] if re.fullmatch(r"\s*=+(?:\s+=+)+\s*", row) is not None else gaps
        open_rules[runs] = index
    return protected


def _fixed_text_line_indexes(text: str) -> set[int]:
    """Return source rows whose repeated spaces are structural or literal."""
    return _grid_table_line_indexes(text) | _literal_block_line_indexes(text)


def _editable_text_scope(node: docutils.nodes.Text) -> str | None:
    """Return the permitted editorial owner for a visible Text node.

    Paragraph and title descendants are eligible, including ordinary
    emphasis/strong/link labels.  Fixed-text and semantic inline constructs
    are protected: their spacing may be payload or lookup syntax rather than
    prose.  Attributes (notably link targets and generated ids) are compared
    separately by the tree model.
    """
    protected = (
        docutils.nodes.literal,
        docutils.nodes.math,
        docutils.nodes.raw,
        docutils.nodes.problematic,
        docutils.nodes.substitution_reference,
    )
    parent = node.parent
    while parent is not None:
        if isinstance(parent, protected):
            return None
        if isinstance(parent, docutils.nodes.title):
            return "title"
        if isinstance(parent, docutils.nodes.paragraph):
            return "prose"
        parent = parent.parent
    return None


def _text_space_evidence(path: pathlib.Path, text: str) -> _TextSpaceEvidence:
    """Build the permitted-delta model for one source variant.

    Eligible Text values are single-spaced in the comparison model while the
    number of original runs is retained separately.  Therefore an accepted
    edit must satisfy both predicates: identical canonical structure and an
    exact run-count reduction matching every proposed source edit.
    """
    document = _helpers._parse_rst(path, text=text)
    title_runs = 0
    prose_runs = 0

    def model(node: docutils.nodes.Node) -> object:
        nonlocal title_runs, prose_runs
        if isinstance(node, docutils.nodes.Text):
            value = str(node)
            scope = _editable_text_scope(node)
            if scope is not None:
                run_count = len(_TEXT_NODE_SPACES_RE.findall(value))
                if scope == "title":
                    title_runs += run_count
                else:
                    prose_runs += run_count
                value = _TEXT_NODE_SPACES_RE.sub(" ", value)
            return ("Text", value)

        attributes: object = ()
        if isinstance(node, docutils.nodes.Element):
            attributes = _helpers._freeze_node_attribute(node.attributes)
        return (
            node.__class__.__module__,
            node.__class__.__qualname__,
            attributes,
            tuple(model(child) for child in node.children),
        )

    return _TextSpaceEvidence(
        tree=model(document),
        counts=TextSpaceCounts(title_runs=title_runs, prose_runs=prose_runs),
    )


def _title_line_indexes(text: str) -> set[int]:
    """Return exact 0-based source lines owned by complete or short titles."""
    lines = text.splitlines()
    return {title_index for title_index, _style in _title_style_events(lines)}


def _text_space_edits(
    text: str,
    *,
    collapse_titles: bool,
    single_space_prose: bool,
) -> list[_TextSpaceEdit]:
    """Collect internal ASCII-space candidates with source ownership labels."""
    title_lines = _title_line_indexes(text)
    fixed_lines = _fixed_text_line_indexes(text)
    simple_table_spans = _simple_table_protected_spans(text)
    edits: list[_TextSpaceEdit] = []
    offset = 0
    for line_index, physical_line in enumerate(text.splitlines(keepends=True)):
        line = physical_line[:-1] if physical_line.endswith("\n") else physical_line
        if line_index in fixed_lines:
            scope = None
        elif line_index in title_lines:
            scope = "title" if collapse_titles else None
        else:
            scope = "prose" if single_space_prose else None
        if scope is not None:
            edits.extend(
                _TextSpaceEdit(offset + match.start(), offset + match.end(), scope)
                for match in _INTERNAL_ASCII_SPACES_RE.finditer(line)
                if not any(
                    match.start() < protected_end and match.end() > protected_start
                    for protected_start, protected_end in simple_table_spans.get(line_index, [])
                )
            )
        offset += len(physical_line)
    return sorted(edits, key=lambda edit: edit.start, reverse=True)


def _apply_text_space_edits(text: str, edits: list[_TextSpaceEdit]) -> str:
    """Apply non-overlapping edits ordered from greatest source offset down."""
    result = text
    for edit in edits:
        result = result[: edit.start] + " " + result[edit.end :]
    return result


def _expected_text_space_counts(edits: list[_TextSpaceEdit]) -> TextSpaceCounts:
    return TextSpaceCounts(
        title_runs=sum(edit.scope == "title" for edit in edits),
        prose_runs=sum(edit.scope == "prose" for edit in edits),
    )


def _is_permitted_text_space_delta(
    before: _TextSpaceEvidence,
    after: _TextSpaceEvidence,
    edits: list[_TextSpaceEdit],
) -> bool:
    """Require unchanged structure plus one eligible Text delta per edit."""
    expected = _expected_text_space_counts(edits)
    return (
        before.tree == after.tree
        and before.counts.title_runs - after.counts.title_runs == expected.title_runs
        and before.counts.prose_runs - after.counts.prose_runs == expected.prose_runs
    )


def _apply_permitted_text_space_edits(
    path: pathlib.Path,
    text: str,
    edits: list[_TextSpaceEdit],
    before: _TextSpaceEvidence,
) -> tuple[str, TextSpaceCounts, _TextSpaceEvidence]:
    """Accept proven edit batches, bisecting mixed safe/unsafe candidates.

    Edits are descending by offset.  The higher-offset half is resolved first,
    so accepted shortening never invalidates offsets in the lower half.  This
    preserves per-source-edit provenance without paying one full parse for
    every candidate in the common all-safe case.
    """
    if not edits:
        return text, TextSpaceCounts(), before

    trial = _apply_text_space_edits(text, edits)
    after = _text_space_evidence(path, trial)
    if _is_permitted_text_space_delta(before, after, edits):
        return trial, _expected_text_space_counts(edits), after
    if len(edits) == 1:
        return text, TextSpaceCounts(), before

    midpoint = len(edits) // 2
    higher = edits[:midpoint]
    lower = edits[midpoint:]
    current, higher_counts, current_evidence = _apply_permitted_text_space_edits(
        path,
        text,
        higher,
        before,
    )
    current, lower_counts, current_evidence = _apply_permitted_text_space_edits(
        path,
        current,
        lower,
        current_evidence,
    )
    return current, higher_counts + lower_counts, current_evidence


def _normalize_text_spaces(
    path: pathlib.Path,
    text: str,
    *,
    collapse_titles: bool,
    single_space_prose: bool,
) -> tuple[str, TextSpaceCounts]:
    """Apply exactly the requested, structurally proven editorial deltas."""
    if not collapse_titles and not single_space_prose:
        return text, TextSpaceCounts()
    edits = _text_space_edits(
        text,
        collapse_titles=collapse_titles,
        single_space_prose=single_space_prose,
    )
    if not edits:
        return text, TextSpaceCounts()
    before = _text_space_evidence(path, text)
    normalized, counts, _after = _apply_permitted_text_space_edits(path, text, edits, before)
    return normalized, counts


def fix_text_spaces(
    path: pathlib.Path,
    *,
    collapse_titles: bool,
    single_space_prose: bool,
) -> TextSpaceCounts:
    """Write requested editorial text spacing and return accepted run counts."""
    text = _read_normalized(path)
    normalized, counts = _normalize_text_spaces(
        path,
        text,
        collapse_titles=collapse_titles,
        single_space_prose=single_space_prose,
    )
    if counts.total:
        _atomic_write_bytes(path, normalized.encode("utf-8"))
    return counts
