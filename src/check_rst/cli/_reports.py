# Copyright (C) 2026 Maxime P. DEMENTYEV
# SPDX-License-Identifier: GPL-3.0-only
# Word-stats, context, refs formatting, and snapshot comparison — check_rst project

from __future__ import annotations

import collections
import dataclasses
import difflib
import functools
import importlib.metadata
import json
import pathlib
import platform
import re
import shutil
import sys
import tempfile
from typing import TYPE_CHECKING, Any, Literal, NoReturn, TypedDict, cast

import docutils.nodes
import pygit2

from check_rst import __version__

if TYPE_CHECKING:
    import sphinx.environment


from . import _contexts, _helpers, _timing
from ._composition import CompositionIndex
from ._document import Document, build_outline
from ._formatting import (
    check_adornments,
    check_hierarchy,
    check_single_top_level,
)
from ._labels import LabelDefinition, explicit_labels
from ._lint import check_directives, check_homoglyphs, check_nested_inline_markup
from ._sphinx import (
    _build_sphinx_env_checked,
    _docname_for,
    _findings_from_sphinx_output,
    _merge_toctree_clusters,
    _source_was_transformed,
    check_bare_filenames,
    check_multiple_toctree_parents,
    find_code_blocks,
    find_conditionals,
    find_includes,
    find_incoming_references,
    find_references,
    find_toctrees,
    nest_composed_clusters,
    partition_composed_entries,
    resolve_html_structure,
)
from ._types import (
    AdmonitionEntry,
    BlockQuoteEntry,
    CodeBlockEntry,
    CommentEntry,
    ConditionalEntry,
    ContextMatch,
    Finding,
    IncludeEntry,
    ListEntry,
    LocalEntry,
    OutlineEntry,
    ReferenceEntry,
    SourceProvenance,
    StopwordsUnavailable,
    TableEntry,
    ToctreeEntry,
    WordStatsUnavailable,
    _plural,
)


def _entry_asdict(entry: object) -> dict[str, Any]:
    """Serialize a structural dataclass without private ordering machinery."""
    value: dict[str, Any] = dataclasses.asdict(cast("Any", entry))
    if isinstance(entry, OutlineEntry):
        value["labels"] = [{"name": name, "line": line} for name, line in entry.labels]
        value["targets"] = [
            {"name": name, "line": line, "target_kind": kind, "target_line": target_line}
            for name, line, kind, target_line in entry.targets
        ]
    value.pop("site", None)
    if "source_start" in value and value["source_start"] is None:
        value["source_start"] = value.get("lineno", 0)
    provenance = value.get("provenance")
    if provenance is None:
        value.pop("provenance", None)
    elif isinstance(provenance, dict):
        provenance.pop("order", None)
        chain = provenance.get("include_chain", [])
        if isinstance(chain, (list, tuple)):
            for site in chain:
                if isinstance(site, dict):
                    site.pop("line_offset", None)
                    site.pop("end_line", None)
                    site.pop("order", None)
    return value


def _format_references(
    path: pathlib.Path,
    outgoing: list[ReferenceEntry],
    incoming: list[ReferenceEntry],
) -> str:
    lines = [f"References: {path}", "outgoing:"]
    if outgoing:
        for e in outgoing:
            status = e.resolved if e.resolved is not None else "BROKEN"
            lines.append(f"  {e.lineno}: {e.reftype} -> {e.target} ({status})")
    else:
        lines.append("  (none)")
    lines.append("incoming:")
    if incoming:
        lines.extend(f"  {e}" for e in incoming)
    else:
        lines.append("  (none)")
    return "\n".join(lines)


def _runtime_metadata(verified: bool, word_samples: bool) -> dict[str, Any]:
    """Return versions of the runtime components that affect results."""
    sphinx_runtime: dict[str, str | None] | None = None
    if verified or word_samples:
        try:
            sphinx_version = importlib.metadata.version("Sphinx")
        except importlib.metadata.PackageNotFoundError:
            sphinx_version = None
        sphinx_runtime = {"version": sphinx_version}

    stemmer_runtime: dict[str, str | None] | None = None
    if word_samples:
        try:
            stemmer_version = importlib.metadata.version("snowballstemmer")
        except importlib.metadata.PackageNotFoundError:
            stemmer_version = None
        stemmer_runtime = {"version": stemmer_version}

    return {
        "check_rst": {"version": __version__, "contract_version": _helpers._CLI_CONTRACT_VERSION},
        "python": {
            "version": platform.python_version(),
            "executable": sys.executable,
        },
        "docutils": {"version": getattr(docutils, "__version__", None)},
        "pygit2": {
            "version": getattr(pygit2, "__version__", None),
            "libgit2_version": str(pygit2.LIBGIT2_VERSION),
        },
        "sphinx": sphinx_runtime,
        "snowballstemmer": stemmer_runtime,
    }


def _format_runtime(metadata: dict[str, Any]) -> str:
    """Render _runtime_metadata as one concise human-readable line."""
    parts = [
        f"check_rst {metadata['check_rst']['version']}",
        f"Python {metadata['python']['version']}",
    ]
    if metadata["sphinx"] is not None:
        parts.append(f"Sphinx {metadata['sphinx']['version'] or 'unknown'}")
    parts.append(f"docutils {metadata['docutils']['version'] or 'unknown'}")
    parts.append(
        f"pygit2 {metadata['pygit2']['version'] or 'unknown'}"
        f"/libgit2 {metadata['pygit2']['libgit2_version'] or 'unknown'}"
    )
    if metadata["snowballstemmer"] is not None:
        parts.append(f"snowballstemmer {metadata['snowballstemmer']['version'] or 'unavailable'}")
    return "runtime: " + ", ".join(parts)


class _SphinxSetting(TypedDict):
    path: str | None
    origin: Literal["cli", "configuration", "discovery", "default"]


class _SphinxSettings(TypedDict):
    """Effective Sphinx settings with absolute paths for JSON."""

    config: _SphinxSetting
    source: _SphinxSetting
    build_dir: _SphinxSetting


def _format_sphinx_settings(settings: _SphinxSettings) -> str:
    """Render the effective paths in working-directory coordinates."""
    cwd = pathlib.Path.cwd()

    def path_with_origin(setting: _SphinxSetting) -> str:
        assert setting["path"] is not None
        path = pathlib.Path(setting["path"])
        shown = path.relative_to(cwd) if path.is_relative_to(cwd) else path
        origin = "CLI" if setting["origin"] == "cli" else setting["origin"]
        return f"{shown} ({origin})"

    config = settings["config"]
    if config["path"] is not None:
        config_text = path_with_origin(config)
    else:
        config_text = "disabled (CLI)" if config["origin"] == "cli" else "none (default)"
    build = settings["build_dir"]
    build_text = (
        "temporary directory (default, removed after the run)" if build["path"] is None else path_with_origin(build)
    )
    return (
        f"Sphinx settings: config={config_text}, "
        f"sphinx-src={path_with_origin(settings['source'])}, build-dir={build_text}"
    )


_WORD_TOKEN_RE = re.compile(r"\w+")


_CYRILLIC_RE = re.compile("[\u0430-\u044f\u0451]")  # lowercase Cyrillic incl. io


def _find_stopwords(mod: object, names: tuple[str, ...]) -> frozenset[str]:
    """Return the stopword set exposed on *mod* under any of *names*.

    Raises StopwordsUnavailable, never a placeholder, when none resolve
    to a non-empty set — a stat silently omitted here is a stat nobody
    notices went missing."""
    for name in names:
        found = getattr(mod, name, None)
        if found:
            return frozenset(found)
    tried = " or ".join(names)
    mod_name = getattr(mod, "__name__", repr(mod))
    raise StopwordsUnavailable(f"{mod_name} has neither {tried}")


@functools.cache
def _stopword_sets() -> dict[str, frozenset[str]]:
    """The en/ru/fr stopword lists this trilingual journal needs, from
    sphinx.search.  Kept per-language: besides filtering, the en/fr
    lists double as a deterministic language detector — whichever list
    a document's tokens hit more often is the document's Latin
    language, and picks the Latin stemmer (Max, on a downstream project's French
    page: "wrong language taken as a base for another language").

    Raises StopwordsUnavailable — never returns None — when sphinx.search
    isn't importable or its internals have moved again; see
    _find_stopwords."""
    try:
        import sphinx.search.en
        import sphinx.search.fr
        import sphinx.search.ru
    except ImportError as exc:
        raise StopwordsUnavailable(f"sphinx.search not importable: {exc}") from exc
    return {
        "en": _find_stopwords(sphinx.search.en, ("ENGLISH_STOPWORDS", "english_stopwords")),
        "ru": _find_stopwords(sphinx.search.ru, ("RUSSIAN_STOPWORDS", "russian_stopwords")),
        "fr": _find_stopwords(sphinx.search.fr, ("FRENCH_STOPWORDS", "french_stopwords")),
    }


@functools.cache
def _prose_stemmers() -> tuple[object, object, object]:
    """(cyrillic, latin, extra-french) stemmers.  The first two GROUP
    inflections — the displayed word is always a real surface form, never
    a stem; Latin routes to the English stemmer (French words group
    slightly imperfectly — a cosmetic approximation of grouping, never of
    display).  The French stemmer is the extra suppressor for the
    rare-words sibling annotation: probed on a real downstream document, the
    naive annotation was ~80% French inflections; any stemmer agreeing
    the two words are one suppresses the pair."""
    try:
        import snowballstemmer
    except ImportError as exc:
        raise WordStatsUnavailable(f"snowballstemmer not importable: {exc}") from exc
    return (
        snowballstemmer.stemmer("russian"),
        snowballstemmer.stemmer("english"),
        snowballstemmer.stemmer("french"),
    )


def _prose_word_groups(
    prose_texts: list[str],
) -> dict[str, collections.Counter[str]]:
    """Stem-grouped word counts over *prose_texts*.

    Two passes: the first counts en/fr stopword hits — the stopword lists
    doubling as a deterministic language detector — so the second can
    route Latin tokens to the RIGHT stemmer (French inflections like
    vérifie/vérifier/vérifiée group only under the French stemmer; the
    old always-English routing mis-based French documents).  Cyrillic
    always routes to Russian.  Tokens containing digits are identifier
    debris (git hashes, timestamps), excluded from all word statistics.

    Raises WordStatsUnavailable when either the stopword tables or the
    required stemmers are unavailable.
    """
    sets = _stopword_sets()
    stop = frozenset().union(*sets.values())
    kept: list[str] = []
    en_hits = 0
    fr_hits = 0
    for text in prose_texts:
        for word in _WORD_TOKEN_RE.findall(text.lower()):
            if word in sets["en"]:
                en_hits += 1
            if word in sets["fr"]:
                fr_hits += 1
            if len(word) <= 2 or word in stop or any(ch.isdigit() for ch in word):
                continue
            kept.append(word)
    stemmers = _prose_stemmers()
    groups: dict[str, collections.Counter[str]] = {}
    for word in kept:
        cyr, lat_en, lat_fr = stemmers
        lat = lat_fr if fr_hits > en_hits else lat_en
        key = (cyr if _CYRILLIC_RE.search(word) else lat).stemWord(word)  # type: ignore[attr-defined]
        groups.setdefault(key, collections.Counter())[word] += 1
    return groups


def _top_prose_words(prose_texts: list[str], n: int) -> tuple[list[tuple[str, int]], int]:
    """Return (n most frequent meaningful words, count of suppressed word
    groups beyond n) — bounded output, never silent truncation.

    Raises WordStatsUnavailable when either the stopword tables or the
    required stemmers are unavailable."""
    groups = _prose_word_groups(prose_texts)
    ranked = sorted(
        ((sum(forms.values()), forms) for forms in groups.values()),
        key=lambda item: (-item[0], item[1].most_common(1)[0][0]),
    )
    top = [(forms.most_common(1)[0][0], total) for total, forms in ranked[:n]]
    return top, max(0, len(ranked) - n)


def _one_edit_apart(a: str, b: str) -> bool:
    """True when *a* and *b* differ by exactly one edit: a substitution,
    an insertion/deletion, or an adjacent transposition — the classical
    shape of a typo.  Chosen over a similarity-ratio cutoff after the
    ratio missed a real, confessed, journal-attested mistake by 0.013:
    ratio(померял, померил) = 0.857 < the 0.87 cutoff, while the word
    occurs once against 146 correct occurrences."""
    la, lb = len(a), len(b)
    if abs(la - lb) > 1 or a == b:
        return False
    if la == lb:
        diffs = [i for i in range(la) if a[i] != b[i]]
        if len(diffs) == 1:
            return True
        return (
            len(diffs) == 2 and diffs[1] == diffs[0] + 1 and a[diffs[0]] == b[diffs[1]] and a[diffs[1]] == b[diffs[0]]
        )
    if la > lb:
        a, b = b, a  # a is the shorter
    i = 0
    while i < len(a) and a[i] == b[i]:
        i += 1
    return a[i:] == b[i + 1 :]


def _rare_prose_words(prose_texts: list[str], n: int) -> tuple[list[tuple[str, str | None, int]], int]:
    """The other extreme (Max, 2026-07-19), in its honest form: once-only
    prose words as (word, closest frequent sibling or None, sibling count)
    — the tool states the deterministic facts, the human judges typo vs
    morphology vs legitimate word.

    A MUTUAL pair — two once-words one edit apart, the small-page typo
    signature — is one symmetric fact and is reported once, as
    ``a ↔ b``, never as two reciprocal annotations (the "loop" display
    Max flagged).  Pairs sort first, then one-directional annotations
    (a rare word with a more frequent sibling one edit away —
    substitution, insertion/deletion, or adjacent transposition: the
    classical typo shape) — on a single page they are the spell-scan candidates —
    then plain once-words alphabetically.  Suppressions keep precision
    honest: identifier debris (mixed alphanumerics: git hashes,
    timestamps) is excluded, and a sibling pair unified by ANY stemmer
    (ru/en/fr) is a mere inflection, not a candidate (probed on the real
    downstream document: without this, ~80% of annotations were French
    morphology).

    Raises WordStatsUnavailable when either the stopword tables or the
    required stemmers are unavailable.
    """
    groups = _prose_word_groups(prose_texts)
    once: list[str] = []
    surfaces: dict[str, int] = {}
    for forms in groups.values():
        total = sum(forms.values())
        surface = forms.most_common(1)[0][0]
        surfaces[surface] = total
        if total == 1:  # debris already excluded at the groups level
            once.append(surface)
    stemmers = _prose_stemmers()
    annotated: list[tuple[str, str | None, int]] = []
    plain: list[tuple[str, str | None, int]] = []
    # Any other word can be the sibling — a small page's typo pair is two
    # once-words one edit apart (fameworks/frameworks, found by Max on a
    # real note); a frequency threshold on the sibling blinded exactly
    # that primary use-case.  Most frequent sibling preferred.
    by_frequency = sorted(surfaces, key=lambda w: (-surfaces[w], w))
    siblings: dict[str, str | None] = {}
    for word in sorted(once):
        sibling = next(
            (f for f in by_frequency if f != word and _one_edit_apart(word, f)),
            None,
        )
        if sibling is not None and any(
            st.stemWord(word) == st.stemWord(sibling)  # type: ignore[attr-defined]
            for st in stemmers
        ):
            sibling = None  # inflection, not a candidate
        siblings[word] = sibling
    pairs: list[tuple[str, str | None, int]] = []
    for word in sorted(once):
        sibling = siblings[word]
        if sibling is None:
            plain.append((word, None, 0))
        elif siblings.get(sibling) == word:
            if word < sibling:  # report the symmetric fact once
                pairs.append((word, sibling, surfaces[sibling]))
        else:
            annotated.append((word, sibling, surfaces[sibling]))
    ordered = pairs + annotated + plain
    return ordered[:n], max(0, len(ordered) - n)


def _docname_id(path: pathlib.Path, project_root: pathlib.Path | None = None) -> str:
    """Stable document name for section ids: path relative to the project
    root, without extension — the autosectionlabel prefix convention."""
    root = _helpers.PROJECT_ROOT if project_root is None else project_root
    relative = _helpers._relative_to_root(path.resolve(), root)
    return str(relative.with_suffix("")) if relative is not None else path.stem


def _json_file_model(
    document: Document,
    code_blocks: list[CodeBlockEntry],
    word_samples: int,
    outline_entries: list[OutlineEntry] | None = None,
    toctree_entries: list[ToctreeEntry] | None = None,
    include_entries: list[IncludeEntry] | None = None,
    conditional_entries: list[ConditionalEntry] | None = None,
    structure_stage: str = "parser-effective",
    project_root: pathlib.Path | None = None,
) -> dict[str, Any]:
    """The per-file document model for JSON output: outline with stable ids,
    code-blocks, blockquote previews, statistics.

    word_samples == 0 (default outside --verbose/--word-samples, Max,
    2026-07-20) skips top_words/rare_words entirely — null, no error —
    same "pay for what you don't use" contract as the text footer: the
    stopword/stemmer machinery is never touched unless requested.

    toctree_entries (2026-07-26): the toctree CONTAINER markers found by
    find_toctrees, reported separately under "toctrees" — the headings
    they pull in from other documents are real sections, so they are
    merged straight into "outline" instead.  Both entry kinds expose a
    nullable docname: None for this file, the source docname after crossing
    a toctree boundary."""
    docname = _docname_id(document.path, project_root)
    outline = []
    outline_id_counts: collections.Counter[str] = collections.Counter()
    for entry in outline_entries if outline_entries is not None else document.outline:
        d = _entry_asdict(entry)
        # Physical include ownership outranks the toctree traversal docname:
        # context selectors and text output identify the source an editor can
        # actually open. A plain cross-file heading without provenance still
        # uses its Sphinx docname rather than the requesting document's id.
        source_id = entry.provenance.source.removesuffix(".rst") if entry.provenance is not None else None
        base_id = f"{source_id or entry.docname or docname}:{entry.title}"
        outline_id_counts[base_id] += 1
        occurrence = outline_id_counts[base_id]
        d["id"] = base_id if occurrence == 1 else f"{base_id}#{occurrence}"
        outline.append(d)
    toctrees = []
    for toctree_entry in toctree_entries or []:
        toctrees.append(_entry_asdict(toctree_entry))
    # top_words/rare_words null + word_stats_error set is an explicit,
    # typed failure signal (never a bare null with no reason) — see
    # StopwordsUnavailable.  null with word_stats_error also null means
    # "not requested", distinguishable from "requested but unavailable".
    top_words: tuple[list[tuple[str, int]], int] | None
    rare_words: tuple[list[tuple[str, str | None, int]], int] | None
    word_stats_error: str | None
    if word_samples:
        try:
            top_words = _top_prose_words([document.prose_text], word_samples)
            rare_words = _rare_prose_words([document.prose_text], word_samples)
            word_stats_error = None
        except WordStatsUnavailable as exc:
            top_words = rare_words = None
            word_stats_error = str(exc)
    else:
        top_words = rare_words = None
        word_stats_error = None
    return {
        "structure_stage": structure_stage,
        "outline": outline,
        "toctrees": toctrees,
        "includes": [_entry_asdict(e) for e in include_entries or []],
        "conditionals": [_entry_asdict(e) for e in conditional_entries or []],
        "code_blocks": [_entry_asdict(e) for e in code_blocks],
        "block_quotes": [_entry_asdict(e) for e in document.block_quotes],
        "tables": [_entry_asdict(e) for e in document.tables],
        "admonitions": [_entry_asdict(e) for e in document.admonitions],
        "comments": [_entry_asdict(e) for e in document.comments],
        "lists": [_entry_asdict(e) for e in document.lists],
        "stats": {
            "lines": len(document.lines),
            "empty_lines": sum(1 for line in document.lines if not line.strip()),
            "chars": len(document.text),
            "bytes": len(document.text.encode("utf-8")),
            "spaces": document.text.count(" "),
            "chars_distinct": len(set(document.text)),
            "chars_once": [
                f"U+{ord(c):04X}" for c in sorted(ch for ch, n in collections.Counter(document.text).items() if n == 1)
            ],
            "words": len(document.text.split()),
            "words_distinct": len(set(document.text.split())),
            # (top-10 list, suppressed-count) — same no-silent-truncation
            # contract as the footer.
            "top_words": top_words,
            # ([word, sibling|null, sibling-count], suppressed) — the other
            # extreme: once-only words with the closest-frequent-sibling
            # FACT; typo-vs-morphology judgment stays human.
            "rare_words": rare_words,
            "word_stats_error": word_stats_error,
        },
    }


def _generic_entry_kind(entry: object) -> str:
    """Human-readable kind derived from a class name, with useful refinements.

    The fallback is deliberately generic: adding a new ``SomethingEntry`` to
    the outline stream automatically makes it resolvable by context.
    """
    if isinstance(entry, OutlineEntry):
        return "section"
    if isinstance(entry, ListEntry):
        if entry.item_count is not None:
            return f"{entry.kind} list"
        return f"{entry.kind} item"
    if isinstance(entry, CodeBlockEntry):
        return "code block"
    if isinstance(entry, BlockQuoteEntry):
        return "blockquote"
    if isinstance(entry, AdmonitionEntry):
        return f"{entry.kind} admonition"
    if isinstance(entry, ToctreeEntry):
        return "toctree cycle" if entry.cycle is not None else "toctree"
    name = type(entry).__name__
    if name.endswith("Entry"):
        name = name[:-5]
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name).lower()
    return words or "entry"


def _entry_slug(kind: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", kind.lower()).strip("-") or "entry"


def _entry_lineno(entry: object) -> int:
    value = getattr(entry, "lineno", 0)
    return value if isinstance(value, int) else 0


def _entry_source_start(entry: object) -> int:
    value = getattr(entry, "source_start", None)
    return value if isinstance(value, int) else _entry_lineno(entry)


def _entry_end(entry: object) -> int:
    start = _entry_lineno(entry)
    value = getattr(entry, "end", start)
    return value if isinstance(value, int) and value >= start else start


def _entry_depth(entry: object) -> int:
    value = getattr(entry, "depth", 1)
    return value if isinstance(value, int) and value >= 1 else 1


def _entry_string_values(entry: object) -> tuple[str, ...]:
    """All non-empty string fields, generically, as semantic exact matches."""
    values: list[str] = []
    if dataclasses.is_dataclass(entry):
        for field in dataclasses.fields(entry):
            value = getattr(entry, field.name)
            if isinstance(value, str) and value:
                values.append(value)
    else:
        for value in vars(entry).values() if hasattr(entry, "__dict__") else ():
            if isinstance(value, str) and value:
                values.append(value)
    return tuple(dict.fromkeys(values))


def _context_candidates(entries: list[object], local_docname: str) -> list[ContextMatch]:
    universal_counts: collections.Counter[str] = collections.Counter()
    section_counts: collections.Counter[str] = collections.Counter()
    candidates: list[ContextMatch] = []
    for index, entry in enumerate(entries):
        explicit_docname = getattr(entry, "docname", None)
        source_docname = explicit_docname if isinstance(explicit_docname, str) and explicit_docname else local_docname
        provenance = getattr(entry, "provenance", None)
        source = provenance.source if isinstance(provenance, SourceProvenance) else None
        selector_owner = source.removesuffix(".rst") if source is not None else source_docname
        kind = _generic_entry_kind(entry)
        universal_base = f"{selector_owner}:{_entry_slug(kind)}@{_entry_lineno(entry)}"
        universal_counts[universal_base] += 1
        universal_occurrence = universal_counts[universal_base]
        universal_selector = universal_base if universal_occurrence == 1 else f"{universal_base}#{universal_occurrence}"

        selector = universal_selector
        if isinstance(entry, OutlineEntry):
            section_base = f"{selector_owner}:{entry.title}"
            section_counts[section_base] += 1
            occurrence = section_counts[section_base]
            selector = section_base if occurrence == 1 else f"{section_base}#{occurrence}"

        candidates.append(
            ContextMatch(
                index=index,
                entry=entry,
                selector=selector,
                universal_selector=universal_selector,
                kind=kind,
                source_docname=source_docname,
                match_texts=_entry_string_values(entry),
                source=source,
            )
        )
    return candidates


def _resolve_context_matches(entries: list[object], query: str, local_docname: str) -> list[ContextMatch]:
    """Resolve an exact selector first, then exact semantic field text.

    Selector precedence matters for duplicate titles: ``doc:Title`` is the
    stable identity of the first section, while bare ``Title`` deliberately
    remains ambiguous.  No substring/fuzzy fallback may silently choose a
    structurally different entry.
    """
    candidates = _context_candidates(entries, local_docname)
    by_selector = [candidate for candidate in candidates if query in (candidate.selector, candidate.universal_selector)]
    if by_selector:
        return by_selector
    return [candidate for candidate in candidates if query in candidate.match_texts]


def _context_relationships(
    candidates: list[ContextMatch], selected: ContextMatch
) -> tuple[
    ContextMatch | None,
    ContextMatch | None,
    ContextMatch | None,
    list[ContextMatch],
    list[ContextMatch],
]:
    """Return parent, previous/next sibling, direct children, and full path."""
    parents: dict[int, int | None] = {}
    children: dict[int | None, list[int]] = collections.defaultdict(list)
    stack: list[int] = []
    for candidate in candidates:
        depth = _entry_depth(candidate.entry)
        while stack and _entry_depth(candidates[stack[-1]].entry) >= depth:
            stack.pop()
        parent_index = stack[-1] if stack else None
        parents[candidate.index] = parent_index
        children[parent_index].append(candidate.index)
        stack.append(candidate.index)

    parent_index = parents[selected.index]
    parent = candidates[parent_index] if parent_index is not None else None
    sibling_indices = children[parent_index]
    position = sibling_indices.index(selected.index)
    previous = candidates[sibling_indices[position - 1]] if position else None
    following = candidates[sibling_indices[position + 1]] if position + 1 < len(sibling_indices) else None
    direct_children = [candidates[index] for index in children[selected.index]]

    path: list[ContextMatch] = []
    cursor: int | None = selected.index
    while cursor is not None:
        path.append(candidates[cursor])
        cursor = parents[cursor]
    path.reverse()
    return parent, previous, following, direct_children, path


def _project_context_entry_depths(
    path: pathlib.Path,
    entries: list[LocalEntry],
    sections: list[OutlineEntry],
    source_root: pathlib.Path,
    contextual_depths: dict[tuple[pathlib.Path, int], int] | None,
    contextual_line_depths: dict[tuple[pathlib.Path, int], int] | None,
) -> list[LocalEntry]:
    """Carry contextual section depths through their heterogeneous subtrees.

    ``ContextStage.reader_result`` proves title depths and the enclosing
    parsed section at each contributed physical line.  Every other local
    entry's container nesting remains relative to its nearest standalone
    section, but its section base comes from the composed position.  This is
    deliberately not conditional on that standalone title surviving:
    Docutils drops an inconsistent title while retaining the content after
    it in the preceding composed section.
    """
    if contextual_depths is None:
        return entries
    own = path.resolve()

    def physical(entry: LocalEntry) -> pathlib.Path | None:
        provenance = entry.provenance
        if provenance is None:
            return own
        if provenance.source.startswith("<"):
            return None
        source = pathlib.Path(provenance.source)
        return (source if source.is_absolute() else source_root / source).resolve()

    def path_from_source(source: str) -> pathlib.Path:
        candidate = pathlib.Path(source)
        return (candidate if candidate.is_absolute() else source_root / candidate).resolve()

    def anchors(entry: LocalEntry, source: pathlib.Path, line: int) -> list[tuple[pathlib.Path, int]]:
        """Physical positions that nest *entry* through its include chain."""
        result = [(source, line)]
        provenance = entry.provenance
        if provenance is not None:
            result.extend((path_from_source(site.source), site.lineno) for site in reversed(provenance.include_chain))
        return result

    def contextual_depth(entry: LocalEntry, positions: list[tuple[pathlib.Path, int]]) -> int | None:
        if contextual_line_depths is None:
            return None
        for position in positions:
            value = contextual_line_depths.get(position)
            if value is not None:
                return value
        if isinstance(entry, IncludeEntry):
            target = pathlib.Path(entry.resolved)
            resolved = (target if target.is_absolute() else source_root / target).resolve()
            candidates = [
                (line, depth) for (source, line), depth in contextual_line_depths.items() if source == resolved
            ]
            if candidates:
                return min(candidates)[1]
        return None

    physical_sections = [(section, physical(section)) for section in sections]
    projected: list[LocalEntry] = []
    for entry in entries:
        if isinstance(entry, OutlineEntry):
            continue
        source = physical(entry)
        if source is None:
            projected.append(entry)
            continue
        line = _entry_lineno(entry)
        positions = anchors(entry, source, line)
        containing = [
            section
            for section, section_source in physical_sections
            if section_source is not None
            and any(
                section_source == anchor_source and _entry_source_start(section) <= anchor_line <= _entry_end(section)
                for anchor_source, anchor_line in positions
            )
        ]
        contextual = contextual_depth(entry, positions)
        if contextual is None:
            continue
        section_depth = max((candidate.depth for candidate in containing), default=0)
        projected.append(dataclasses.replace(entry, depth=entry.depth + contextual - section_depth))
    return projected


def _context_entry_label(candidate: ContextMatch) -> str:
    entry = candidate.entry
    if isinstance(entry, OutlineEntry):
        # CR-47: a section names its complete style, as outline does, so a
        # reader choosing a sibling's adornment never needs a second query.
        return f'section "{entry.title}" ({entry.style})'
    if isinstance(entry, ListEntry):
        if entry.item_count is not None:
            return f"{entry.kind} list ({entry.marker!r}, {entry.item_count} {_plural(entry.item_count, 'item')})"
        text = entry.marker if entry.kind == "definition" else entry.preview
        return f'{candidate.kind} "{text}"'
    if isinstance(entry, CodeBlockEntry):
        language = entry.language or "no language"
        suffix = f': "{entry.preview}"' if entry.preview else ""
        return f"code block ({language}){suffix}"
    if isinstance(entry, BlockQuoteEntry):
        return f'blockquote "{entry.preview}"'
    if isinstance(entry, TableEntry):
        title = entry.caption or entry.preview
        return f'table "{title}"' if title else "table"
    if isinstance(entry, AdmonitionEntry):
        title = entry.title or entry.preview
        return f'{candidate.kind} "{title}"' if title else candidate.kind
    if isinstance(entry, CommentEntry):
        return f'comment "{entry.preview}"'
    if isinstance(entry, ToctreeEntry):
        return str(entry).strip().split(": ", 1)[-1]
    values = _entry_string_values(entry)
    return f'{candidate.kind} "{values[0]}"' if values else candidate.kind


def _context_candidate_line(candidate: ContextMatch) -> str:
    start = _entry_source_start(candidate.entry)
    end = _entry_end(candidate.entry)
    extent = f"{start}-{end}" if end > start else str(start)
    return f"{candidate.selector} — {_context_entry_label(candidate)} — {extent}"


def _context_findings(
    document: Document,
    title_findings: list[Finding] | None = None,
    structure_findings: list[Finding] | None = None,
) -> list[Finding]:
    """Phase 0/1 findings available without turning the query into a build."""
    findings = list(document.hygiene)
    if structure_findings is None:
        findings.extend(check_adornments(document.path, True, doc=document))
        findings.extend(check_hierarchy(document.path, doc=document))
    else:
        findings.extend(structure_findings)
    if structure_findings is None:
        findings.extend(
            check_single_top_level(document.path, doc=document) if title_findings is None else title_findings
        )
    elif title_findings is not None:
        # A composed root can already attribute this diagnostic to an
        # included physical source.  Keep that contextual evidence; only the
        # standalone adornment/hierarchy pass above is replaced.
        findings.extend(title_findings)
    findings.extend(check_nested_inline_markup(document.path, True, doc=document))
    findings.extend(check_directives(document.path, True, True, doc=document))
    findings.extend(check_homoglyphs(document.path, doc=document))
    return list(dict.fromkeys(findings))


def _bounded_context_lines(lines: list[str], limit: int = 20) -> list[str]:
    shown = lines[:limit]
    hidden = len(lines) - len(shown)
    if hidden:
        shown.append(f"({hidden} more suppressed)")
    return shown


def _format_context(
    source_path: pathlib.Path,
    query: str,
    candidates: list[ContextMatch],
    selected: ContextMatch,
    findings: list[Finding],
    outgoing: list[ReferenceEntry] | None,
    incoming: list[ReferenceEntry] | None,
    label: LabelDefinition | None = None,
    contextual_structure: bool = False,
) -> str:
    parent, previous, following, children, path = _context_relationships(candidates, selected)
    start = _entry_source_start(selected.entry)
    title_line = _entry_lineno(selected.entry)
    end = _entry_end(selected.entry)
    extent = f"{start}-{end}" if end > start else str(start)

    def belongs_to_selected_source(finding: Finding) -> bool:
        if selected.source is None:
            return finding.source is None
        return finding.source == selected.source

    applicable = [
        finding
        for finding in findings
        if belongs_to_selected_source(finding) and (finding.lineno == 0 or start <= finding.lineno <= end)
    ]

    lines = [
        f"Context: {source_path}",
        f"query: {query!r}",
        "entry:",
        f"  selector: {selected.selector}",
        f"  kind: {selected.kind}",
        f"  range: {extent}",
    ]
    if label is not None:
        location = f"{label.source}:" if label.source is not None else ""
        lines.extend(
            [
                f"  label: {label.name}",
                f"  defined at: {location}{label.line}",
                f"  target: {label.target_kind} at {label.target_line}",
            ]
        )
    if isinstance(selected.entry, OutlineEntry) and selected.entry.labels:
        lines.append("  labels: " + ", ".join(f"{name}@{line}" for name, line in selected.entry.labels))
    if isinstance(selected.entry, OutlineEntry) and selected.entry.targets:
        lines.append(
            "  targets: "
            + ", ".join(
                f"{name}@{line} -> {kind}@{target_line}" for name, line, kind, target_line in selected.entry.targets
            )
        )
    if title_line != start:
        lines.append(f"  title line: {title_line}")
    lines.extend(
        [
            f"  depth: {_entry_depth(selected.entry)}",
            f"  summary: {_context_entry_label(selected)}",
            "path:",
        ]
    )
    lines.extend(f"  {_context_candidate_line(item)}" for item in path)
    lines.append(f"parent: {_context_candidate_line(parent)}" if parent is not None else "parent: (none)")
    lines.append("siblings:")
    lines.append(f"  previous: {_context_candidate_line(previous)}" if previous is not None else "  previous: (none)")
    lines.append(f"  next: {_context_candidate_line(following)}" if following is not None else "  next: (none)")
    lines.append("children:")
    if children:
        child_lines = [_context_candidate_line(child) for child in children]
        lines.extend(f"  {line}" for line in _bounded_context_lines(child_lines))
    else:
        lines.append("  (none)")

    lines.append("findings:")
    if applicable:
        lines.extend(f"  {finding}" for finding in applicable)
    elif contextual_structure:
        lines.append("  (none in selected range; run check for document-level contextual title findings)")
    else:
        lines.append("  (none in selected range)")

    lines.append("references:")
    if outgoing is None or incoming is None:
        lines.append("  unavailable — verified Sphinx mode required")
    else:
        scoped_outgoing = [e for e in outgoing if start <= e.lineno <= end]
        lines.append("  outgoing (selected range):")
        if scoped_outgoing:
            formatted = [
                f"{e.lineno}: {e.reftype} -> {e.target} ({e.resolved if e.resolved is not None else 'BROKEN'})"
                for e in scoped_outgoing
            ]
            lines.extend(f"    {line}" for line in _bounded_context_lines(formatted))
        else:
            lines.append("    (none)")
        lines.append("  incoming (document-level):")
        if incoming:
            lines.extend(f"    {line}" for line in _bounded_context_lines([str(entry) for entry in incoming]))
        else:
            lines.append("    (none)")
    return "\n".join(lines)


def _format_context_candidates(
    path: pathlib.Path,
    query: str,
    candidates: list[ContextMatch],
    matches: list[ContextMatch],
) -> str:
    lines = [
        f"check_rst: {path}: context {query!r} is ambiguous: {len(matches)} exact matches",
        "candidates:",
    ]
    candidate_limit = 20
    for match in matches[:candidate_limit]:
        _parent, _previous, _following, _children, entry_path = _context_relationships(candidates, match)
        path_text = " > ".join(item.selector for item in entry_path)
        lines.append(f"  {_context_candidate_line(match)} — path: {path_text}")
    hidden = len(matches) - candidate_limit
    if hidden > 0:
        lines.append(f"  ({hidden} more candidates suppressed)")
    return "\n".join(lines)


_CLOSEST_CANDIDATE_LIMIT = 3
_CLOSEST_CANDIDATE_CUTOFF = 0.6


def _closest_context_candidates(candidates: list[ContextMatch], query: str) -> list[ContextMatch]:
    """Rank *candidates* by textual closeness to *query*, for a "no exact
    match" hint only — never a selection.  A plausible near-ASCII guess at
    a title carrying a curly quote, an arrow, or another non-ASCII
    character should surface its exact selector/title here so it can be
    copied verbatim, without any fuzzy threshold ever choosing a
    structurally different entry outright (see _resolve_context_matches,
    whose exact-match contract this must not weaken).  A query unrelated
    to anything in the document yields nothing, deliberately: a forced
    "closest" match to a below-cutoff candidate would be noise, not help.
    """
    scored: list[tuple[float, int, ContextMatch]] = []
    for candidate in candidates:
        texts = (candidate.selector, candidate.universal_selector, *candidate.match_texts)
        best = max((difflib.SequenceMatcher(None, query, text).ratio() for text in texts), default=0.0)
        if best >= _CLOSEST_CANDIDATE_CUTOFF:
            scored.append((best, candidate.index, candidate))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [candidate for _score, _index, candidate in scored[:_CLOSEST_CANDIDATE_LIMIT]]


def _format_no_exact_match(path: pathlib.Path, query: str, candidates: list[ContextMatch]) -> str:
    lines = [
        f"check_rst: {path}: no exact entry match for {query!r}",
        f"hint: inspect selectors with outline {path}",
    ]
    closest = _closest_context_candidates(candidates, query)
    prefixes = [
        candidate
        for candidate in candidates
        if query
        and any(
            text.startswith(query)
            for text in (candidate.selector, candidate.universal_selector, *candidate.match_texts)
        )
    ]
    if len(prefixes) == 1:
        prefix = prefixes[0]
        lines.append(f"unique prefix match: {_context_candidate_line(prefix)}")
        # Keep the existing ranked list except for the entry already shown.
        closest = [candidate for candidate in closest if candidate is not prefix]
    if closest:
        lines.append("closest candidates:")
        lines.extend(f"  {_context_candidate_line(candidate)}" for candidate in closest)
    return "\n".join(lines)


def _run_context_query(
    query: str,
    path: pathlib.Path,
    project_root: pathlib.Path,
    sphinx_src: pathlib.Path | None,
    build_dir: pathlib.Path | None,
    no_toctree: bool,
    contextual_depths: dict[tuple[pathlib.Path, int], int] | None = None,
    contextual_line_depths: dict[tuple[pathlib.Path, int], int] | None = None,
    contextual_structure_findings: list[Finding] | None = None,
    reader_refusal: tuple[int, str] | None = None,
    prepared_sphinx: tuple[sphinx.environment.BuildEnvironment, str] | None = None,
) -> int:
    """Run the self-contained, read-only context query."""
    if reader_refusal is not None:
        line, text = reader_refusal
        print(f"{path}:{line}: ERROR: {text}")
        return 1
    try:
        with _timing.PHASE_TIMINGS.phase(_timing.DOCTREE_RELATIONSHIPS):
            document = Document(path, project_root)
            _ = document.doctree
    except UnicodeDecodeError as exc:
        line = exc.object.count(b"\n", 0, exc.start) + 1
        print(f"check_rst: {path}:{line}: not valid UTF-8 ({exc.reason})")
        return 1

    env: sphinx.environment.BuildEnvironment | None = None
    sphinx_findings: list[Finding] = []
    outside_sphinx = sphinx_src is not None and not path.resolve().is_relative_to(sphinx_src.resolve())
    if outside_sphinx:
        print(f"{path}: outside sphinx-src — Phase 0/1 only")
    keep_build = build_dir is not None
    actual_build_dir = (
        build_dir if build_dir is not None else pathlib.Path(tempfile.mkdtemp(prefix="check_rst_context_"))
    )
    active_phase = _timing.PHASE_TIMINGS.begin(_timing.DOCTREE_RELATIONSHIPS)
    try:
        if sphinx_src is None or outside_sphinx:
            local_docname = _docname_id(path, project_root)
            code_blocks = document.code_blocks_heuristic
            outline = document.outline
            clusters: list[list[ToctreeEntry | OutlineEntry]] = []
            include_entries = document.includes
            conditional_entries: list[ConditionalEntry] = []
            title_findings = check_single_top_level(path, doc=document)
        else:
            if prepared_sphinx is None:
                with _timing.PHASE_TIMINGS.phase(_timing.VERIFIED_ENVIRONMENT):
                    env, warning_text = _build_sphinx_env_checked(sphinx_src, actual_build_dir, files=[path])
            else:
                env, warning_text = prepared_sphinx
            local = _docname_for(env, path)
            if local is None:
                if contextual_depths is None:
                    print(f"check_rst: {path}: not part of the --sphinx-src project")
                    return 1
                # An excluded fragment is not a Sphinx document of its own,
                # but its verified include graph supplied the agreed depths.
                # Keep its physical standalone model, as verified outline does.
                env = None
                local_docname = _docname_id(path, project_root)
                code_blocks = document.code_blocks_heuristic
                outline = document.outline
                clusters = []
                include_entries = document.includes
                conditional_entries = []
                title_findings = check_single_top_level(path, doc=document)
            else:
                local_docname = local
                verified_tree = env.get_doctree(local_docname)
                verified_composition = CompositionIndex(
                    verified_tree,
                    path,
                    sphinx_src,
                    root_transformed=_source_was_transformed(env, local_docname),
                )
                code_blocks = find_code_blocks(
                    env,
                    local_docname,
                    document.lines,
                    document,
                    doctree=verified_tree,
                    composition=verified_composition,
                )
                outline = build_outline(
                    path,
                    doc=document,
                    doctree=verified_tree,
                    source_root=sphinx_src,
                    root_transformed=_source_was_transformed(env, local_docname),
                    composition=verified_composition,
                )
                clusters = (
                    []
                    if no_toctree
                    else find_toctrees(
                        env,
                        local_docname,
                        document,
                        doctree=verified_tree,
                        composition=verified_composition,
                    )
                )
                include_entries = find_includes(
                    env,
                    local_docname,
                    document,
                    doctree=verified_tree,
                    composition=verified_composition,
                )
                conditional_entries = find_conditionals(
                    env,
                    local_docname,
                    document,
                    doctree=verified_tree,
                    composition=verified_composition,
                )
                title_findings = check_single_top_level(
                    path,
                    doc=document,
                    doctree=resolve_html_structure(env, local_docname),
                    source_root=sphinx_src,
                    root_transformed=_source_was_transformed(env, local_docname),
                )
                sphinx_findings.extend(_findings_from_sphinx_output(warning_text, [path], project_root))
                filename_check_inputs = None
                env_source_root = pathlib.Path(env.srcdir)
                if (
                    sphinx_src.resolve() == env_source_root
                    and verified_composition.root_transformed == _source_was_transformed(env, local_docname)
                ):
                    filename_check_inputs = verified_tree, verified_composition
                sphinx_findings.extend(
                    check_bare_filenames(
                        env,
                        local_docname,
                        document,
                        doctree_and_composition=filename_check_inputs,
                    )
                )
                sphinx_findings.extend(check_multiple_toctree_parents(env, [path]))

        standalone_outline = outline
        outline = _contexts.project_reader_outline(
            path,
            outline,
            sphinx_src or project_root,
            contextual_depths,
        )

        composed_entries = _project_context_entry_depths(
            path,
            [
                *include_entries,
                *conditional_entries,
                *code_blocks,
                *document.block_quotes,
                *document.tables,
                *document.admonitions,
                *document.comments,
                *document.lists,
            ],
            standalone_outline,
            sphinx_src or project_root,
            contextual_depths,
            contextual_line_depths,
        )
        composed_entries.extend(outline)
        local_entries, include_clusters = partition_composed_entries(composed_entries)
        nested_includes, root_toctrees = nest_composed_clusters(include_clusters, clusters)
        structural_clusters = [*nested_includes, *root_toctrees]
        structural_clusters.sort(key=lambda cluster: cluster[0].lineno if cluster else 0)
        entries: list[object] = []
        if structural_clusters:
            entries.extend(_merge_toctree_clusters(local_entries, structural_clusters))
        else:
            entries.extend(local_entries)
        active_phase.stop()
        active_phase = _timing.PHASE_TIMINGS.begin(_timing.QUERY_FORMATTING)
        candidates = _context_candidates(entries, local_docname)
        matches = _resolve_context_matches(entries, query, local_docname)
        selected_label: LabelDefinition | None = None
        is_selector = any(query in (candidate.selector, candidate.universal_selector) for candidate in candidates)
        if not is_selector:
            label_matches = [label for label in explicit_labels(document) if label.name.casefold() == query.casefold()]
            if len(label_matches) == 1:
                label = label_matches[0]
                destination = [
                    candidate
                    for candidate in candidates
                    if isinstance(candidate.entry, OutlineEntry)
                    and candidate.entry.title == label.target_title
                    and candidate.entry.lineno == label.target_line
                    and candidate.source == label.source
                ]
                if not destination:
                    containing = [
                        candidate
                        for candidate in candidates
                        if isinstance(candidate.entry, OutlineEntry)
                        and _entry_source_start(candidate.entry) <= label.target_line <= _entry_end(candidate.entry)
                        and candidate.source == label.source
                    ]
                    destination = containing[-1:]
                if matches and destination and matches != destination:
                    print(f"check_rst: {path}: {query!r} matches both an entry and a label with different destinations")
                    print("entry candidates:")
                    print("\n".join(f"  {_context_candidate_line(candidate)}" for candidate in matches))
                    print("label destination:")
                    print(f"  {_context_candidate_line(destination[0])} — defined at {label.line}")
                    return 1
                if not matches:
                    matches = destination
                if matches == destination:
                    selected_label = label
            elif len(label_matches) > 1:
                print(f"check_rst: {path}: label {query!r} has {len(label_matches)} definitions; cannot choose one")
                return 1
        if not matches:
            if selected_label is not None:
                label = selected_label
                location = f"{label.source}:" if label.source is not None else ""
                print(
                    f"Context: {path}\nquery: {query!r}\n"
                    f"label: {label.name}\ndefined at: {location}{label.line}\n"
                    f"target: {label.target_kind} at {label.target_line}\npath: (no section)"
                )
                return 0
            print(_format_no_exact_match(path, query, candidates))
            return 1
        if len(matches) > 1:
            print(_format_context_candidates(path, query, candidates, matches))
            return 1

        selected = matches[0]
        source_path = path
        selected_document = document
        selected_is_fragment = selected.source is not None
        if selected.source is not None:
            candidate_path = pathlib.Path(selected.source)
            source_path = (
                candidate_path if candidate_path.is_absolute() else (sphinx_src or project_root) / candidate_path
            )
            selected_document = Document(source_path, project_root)
            if env is not None:
                sphinx_findings = _findings_from_sphinx_output(warning_text, [source_path], project_root)
        elif env is not None and selected.source_docname != local_docname:
            source_path = pathlib.Path(env.doc2path(selected.source_docname))
            selected_document = Document(source_path, project_root)
            sphinx_findings = _findings_from_sphinx_output(warning_text, [source_path], project_root)
            sphinx_findings.extend(check_bare_filenames(env, selected.source_docname, selected_document))
            sphinx_findings.extend(check_multiple_toctree_parents(env, [source_path]))
            title_findings = check_single_top_level(
                source_path,
                doc=selected_document,
                doctree=resolve_html_structure(env, selected.source_docname),
                source_root=sphinx_src,
                root_transformed=_source_was_transformed(env, selected.source_docname),
            )

        context_title_findings = title_findings
        if selected.source is not None:
            # The title rule belongs to the composed root document, so retain
            # its effective-structure judgment but only for findings already
            # attributed to this physical fragment. Source-less root findings
            # use another coordinate space and must never be relabeled below.
            context_title_findings = [finding for finding in title_findings if finding.source == selected.source]
        if contextual_structure_findings is None:
            local_findings = _context_findings(selected_document, context_title_findings)
        else:
            # ContextStage findings use the selected root file's coordinates.
            # A nested included entry has another physical coordinate space;
            # do not relabel a document-level finding as if it belonged to
            # that nested source.  The briefing says where to obtain the full
            # contextual judgment instead.
            selected_structure_findings = [] if selected.source is not None else contextual_structure_findings
            local_findings = _context_findings(
                selected_document,
                context_title_findings,
                selected_structure_findings,
            )
        if selected.source is not None:
            local_findings = [
                dataclasses.replace(finding, source=selected.source) if finding.source is None else finding
                for finding in local_findings
            ]
        findings = local_findings + sphinx_findings
        outgoing = (
            find_references(env, selected.source_docname) if env is not None and not selected_is_fragment else None
        )
        incoming = (
            find_incoming_references(env, selected.source_docname)
            if env is not None and not selected_is_fragment
            else None
        )
        print(
            _format_context(
                source_path,
                query,
                candidates,
                selected,
                list(dict.fromkeys(findings)),
                outgoing,
                incoming,
                selected_label,
                contextual_structure_findings is not None,
            )
        )
        return 0
    finally:
        active_phase.stop()
        if not keep_build:
            shutil.rmtree(actual_build_dir, ignore_errors=True)


def _load_json_dump(path: pathlib.Path) -> dict[str, Any]:
    """Load and validate one check_rst JSON dump for ``compare --snapshots``."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        print(f"check_rst: {path}: {exc.strerror}")
        raise SystemExit(1) from exc
    except UnicodeError as exc:
        print(f"check_rst: {path}: not valid UTF-8: {exc}")
        raise SystemExit(1) from exc
    except json.JSONDecodeError as exc:
        print(f"check_rst: {path}: invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}")
        raise SystemExit(1) from exc

    if not isinstance(data, dict):
        print(f"check_rst: {path}: top level must be an object")
        raise SystemExit(1)
    for key in ("files", "summary"):
        if key not in data:
            print(f"check_rst: {path}: missing required key {key!r}")
            raise SystemExit(1)
    if not isinstance(data["files"], list):
        print(f"check_rst: {path}: 'files' must be an array")
        raise SystemExit(1)
    if not isinstance(data["summary"], dict):
        print(f"check_rst: {path}: 'summary' must be an object")
        raise SystemExit(1)

    summary = data["summary"]
    for key in ("files_checked", "errors", "warnings"):
        if key not in summary:
            print(f"check_rst: {path}: summary missing {key!r}")
            raise SystemExit(1)
        if not isinstance(summary[key], int) or isinstance(summary[key], bool):
            print(f"check_rst: {path}: summary {key!r} must be an integer")
            raise SystemExit(1)

    def schema_error(message: str) -> NoReturn:
        print(f"check_rst: {path}: {message}")
        raise SystemExit(1)

    def validate_finding(record: object, label: str) -> None:
        if not isinstance(record, dict):
            schema_error(f"{label} must be an object")
        for key in ("severity", "text"):
            if key not in record:
                schema_error(f"{label} missing {key!r}")
            if not isinstance(record[key], str):
                schema_error(f"{label}.{key} must be a string")
        if "scope" in record and record["scope"] not in {"source", "project-wide"}:
            schema_error(f"{label}.scope must be 'source' or 'project-wide'")

    seen_paths: set[str] = set()
    for i, file_record in enumerate(data["files"]):
        if not isinstance(file_record, dict):
            schema_error(f"files[{i}] must be an object")
        for key in ("path", "outline", "findings"):
            if key not in file_record:
                schema_error(f"files[{i}] missing {key!r}")
        if not isinstance(file_record["path"], str):
            schema_error(f"files[{i}].path must be a string")
        if file_record["path"] in seen_paths:
            schema_error(f"files[{i}].path duplicates {file_record['path']!r}")
        seen_paths.add(file_record["path"])
        if not isinstance(file_record["outline"], list):
            schema_error(f"files[{i}].outline must be an array")
        if not isinstance(file_record["findings"], list):
            schema_error(f"files[{i}].findings must be an array")
        if "error" in file_record and not isinstance(file_record["error"], str):
            schema_error(f"files[{i}].error must be a string")

        seen_ids: set[str] = set()
        for j, entry in enumerate(file_record["outline"]):
            label = f"files[{i}].outline[{j}]"
            if not isinstance(entry, dict):
                schema_error(f"{label} must be an object")
            for key in ("id", "depth", "char"):
                if key not in entry:
                    schema_error(f"{label} missing {key!r}")
            if not isinstance(entry["id"], str):
                schema_error(f"{label}.id must be a string")
            if not isinstance(entry["depth"], int) or isinstance(entry["depth"], bool):
                schema_error(f"{label}.depth must be an integer")
            if not isinstance(entry["char"], str):
                schema_error(f"{label}.char must be a string")
            # CR-47: form is optional, because snapshots written before it
            # existed never recorded it; when present it must be a known form.
            if "form" in entry and entry["form"] not in _OUTLINE_FORMS:
                schema_error(f"{label}.form must be one of 'o', 'u', 'n'")
            if entry["id"] in seen_ids:
                schema_error(f"{label}.id duplicates {entry['id']!r}")
            seen_ids.add(entry["id"])

        for j, finding in enumerate(file_record["findings"]):
            validate_finding(finding, f"files[{i}].findings[{j}]")

    if "sphinx_findings" in data:
        if not isinstance(data["sphinx_findings"], list):
            schema_error("sphinx_findings must be an array")
        for i, finding in enumerate(data["sphinx_findings"]):
            validate_finding(finding, f"sphinx_findings[{i}]")

    return data


@dataclasses.dataclass(frozen=True, slots=True)
class _SectionState:
    """Comparison facts for one stable section id.

    Parentage comes from the ordered depth stream, not from adornment
    characters: changing the source convention must not become a topology
    change.  The nearest preceding shallower section is the parent, which also
    keeps malformed/gapped third-party snapshots deterministic rather than
    indexing an assumed depth stack.
    """

    depth: int
    char: str
    parent: str | None
    # CR-47.  None is the private UNRECORDED state: a snapshot written before
    # the form member existed never recorded it.  That is not "n", which
    # means the run examined the source and could not prove the form, so an
    # old snapshot of identical source never appears to change style.
    form: str | None = None

    @property
    def style(self) -> str:
        """The human style token, or the bare character when unrecorded."""
        if self.form is None:
            return self.char
        return "n" if self.form == "n" else f"{self.char}{self.form}"


_OUTLINE_FORMS = ("o", "u", "n")


def _adornment_changed(old: _SectionState, new: _SectionState) -> bool:
    """Return whether a surviving section's source adornment changed.

    With the form recorded on both sides the complete styles are compared, so
    the same character with and without an overline is a change, and two
    unproven styles ("n" against "n") are no evidence of one.  When either
    side never recorded a form, only the characters can be compared.
    """
    if old.form is not None and new.form is not None:
        return old.style != new.style
    return old.char != new.char


def _adornment_change_values(old: _SectionState, new: _SectionState) -> dict[str, str]:
    """Render a change as style tokens when both forms are recorded."""
    if old.form is not None and new.form is not None:
        return {"old": old.style, "new": new.style}
    return {"old": old.char, "new": new.char}


def _section_states(
    entries: list[dict[str, Any]],
) -> tuple[dict[str, _SectionState], dict[str | None, list[str]]]:
    """Derive per-section state and ordered siblings from an outline stream."""
    states: dict[str, _SectionState] = {}
    children: dict[str | None, list[str]] = collections.defaultdict(list)
    ancestors: list[tuple[int, str]] = []
    for entry in entries:
        section_id = cast("str", entry["id"])
        depth = cast("int", entry["depth"])
        char = cast("str", entry["char"])
        form = cast("str | None", entry.get("form"))
        while ancestors and ancestors[-1][0] >= depth:
            ancestors.pop()
        parent = ancestors[-1][1] if ancestors else None
        states[section_id] = _SectionState(depth=depth, char=char, parent=parent, form=form)
        children[parent].append(section_id)
        ancestors.append((depth, section_id))
    return states, children


def _diff_json_dumps(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """Structured semantic comparison between two saved JSON dumps.

    Logged 2026-07-18, independently re-confirmed 2026-07-21 by a real
    downstream-project session: "several times this session I rewrote a whole file...
    and had to manually eyeball 'same warning count, same categories as
    before' rather than get a machine answer."

    Matches files by path, outline entries by their stable
    'docname:title' id (built for exactly this — see _json_file_model),
    findings by (severity, text).  Deliberately NOT by line number: an
    unrelated earlier edit shifts every line after it, which would
    otherwise show every surviving finding as both resolved and added.
    Section topology is the section set plus its ordered parent graph;
    adornment characters are a separate source-representation fact.
    """
    provenance_keys = ("schema_version", "mode", "runtime")
    provenance_changed = [key for key in provenance_keys if old.get(key) != new.get(key)]

    old_files = {f["path"]: f for f in old.get("files", [])}
    new_files = {f["path"]: f for f in new.get("files", [])}

    def summary_delta(key: str) -> dict[str, int]:
        o = old.get("summary", {}).get(key, 0)
        n = new.get("summary", {}).get(key, 0)
        return {"old": o, "new": n, "delta": n - o}

    summary = {k: summary_delta(k) for k in ("files_checked", "errors", "warnings")}

    files_diff: dict[str, Any] = {}
    for path in sorted(set(old_files) | set(new_files)):
        if path not in new_files:
            files_diff[path] = {"status": "removed"}
            continue
        if path not in old_files:
            files_diff[path] = {"status": "added"}
            continue
        o, n = old_files[path], new_files[path]
        old_entries = cast("list[dict[str, Any]]", o.get("outline", []))
        new_entries = cast("list[dict[str, Any]]", n.get("outline", []))
        old_outline, old_children = _section_states(old_entries)
        new_outline, new_children = _section_states(new_entries)
        common_ids = set(old_outline) & set(new_outline)
        added_ids = sorted(set(new_outline) - set(old_outline))
        removed_ids = sorted(set(old_outline) - set(new_outline))
        adornment_changed = [
            {"id": oid, **_adornment_change_values(old_outline[oid], new_outline[oid])}
            for oid in sorted(common_ids)
            if _adornment_changed(old_outline[oid], new_outline[oid])
        ]
        depth_changed = [
            {"id": oid, "old": old_outline[oid].depth, "new": new_outline[oid].depth}
            for oid in sorted(common_ids)
            if old_outline[oid].depth != new_outline[oid].depth
        ]
        parent_changed = [
            {"id": oid, "old": old_outline[oid].parent, "new": new_outline[oid].parent}
            for oid in sorted(common_ids)
            if old_outline[oid].parent != new_outline[oid].parent
        ]

        # Compare positions only among surviving siblings whose parent also
        # survived unchanged.  An inserted sibling can shift absolute ordinals
        # without reordering any existing pair; a reparented section already
        # has its own exact fact and must not manufacture a second order fact.
        comparable_ids = {oid for oid in common_ids if old_outline[oid].parent == new_outline[oid].parent}
        order_changed: list[dict[str, str | int | None]] = []
        for parent, old_siblings in old_children.items():
            old_order = [oid for oid in old_siblings if oid in comparable_ids]
            new_order = [oid for oid in new_children.get(parent, []) if oid in comparable_ids]
            if old_order == new_order:
                continue
            old_positions = {oid: position for position, oid in enumerate(old_order, start=1)}
            new_positions = {oid: position for position, oid in enumerate(new_order, start=1)}
            order_changed.extend(
                {
                    "id": oid,
                    "parent": parent,
                    "old": old_positions[oid],
                    "new": new_positions[oid],
                }
                for oid in old_order
                if old_positions[oid] != new_positions[oid]
            )
        topology_changed = bool(added_ids or removed_ids or depth_changed or parent_changed or order_changed)

        def finding_key(f: dict[str, Any]) -> tuple[str, str]:
            return (f["severity"], f["text"])

        old_findings = collections.Counter(finding_key(f) for f in o.get("findings", []))
        new_findings = collections.Counter(finding_key(f) for f in n.get("findings", []))
        added_findings = list((new_findings - old_findings).elements())
        resolved_findings = list((old_findings - new_findings).elements())
        error_changed = o.get("error") != n.get("error")

        changed = bool(topology_changed or adornment_changed or added_findings or resolved_findings or error_changed)
        files_diff[path] = {
            "status": "changed" if changed else "unchanged",
            "outline": {
                "added": added_ids,
                "removed": removed_ids,
                "adornment_changed": adornment_changed,
                "depth_changed": depth_changed,
                "parent_changed": parent_changed,
                "order_changed": order_changed,
                "topology_changed": topology_changed,
            },
            "findings": {
                "added": [{"severity": s, "text": t} for s, t in added_findings],
                "resolved": [{"severity": s, "text": t} for s, t in resolved_findings],
            },
            "error": {"old": o.get("error"), "new": n.get("error")} if error_changed else None,
        }

    def sphinx_finding_key(finding: dict[str, Any]) -> tuple[str, str]:
        return (finding["severity"], finding["text"])

    old_sphinx = collections.Counter(sphinx_finding_key(finding) for finding in old.get("sphinx_findings", []))
    new_sphinx = collections.Counter(sphinx_finding_key(finding) for finding in new.get("sphinx_findings", []))
    added_sphinx = list((new_sphinx - old_sphinx).elements())
    resolved_sphinx = list((old_sphinx - new_sphinx).elements())
    return {
        "provenance": {
            "changed": provenance_changed,
            "old": {key: old.get(key) for key in provenance_keys},
            "new": {key: new.get(key) for key in provenance_keys},
        },
        "summary": summary,
        "files": files_diff,
        "sphinx_findings": {
            "added": [{"severity": severity, "text": text} for severity, text in added_sphinx],
            "resolved": [{"severity": severity, "text": text} for severity, text in resolved_sphinx],
        },
    }


def _format_json_diff(diff: dict[str, Any]) -> str:
    """Render _diff_json_dumps' structured result as a snapshot comparison report."""
    lines = ["Summary:"]
    provenance = diff.get("provenance", {})
    if provenance.get("changed"):
        lines.append("  WARNING: comparison provenance differs: " + ", ".join(provenance["changed"]))
    for key, d in diff["summary"].items():
        sign = "+" if d["delta"] > 0 else ""
        lines.append(f"  {key}: {d['old']} -> {d['new']} ({sign}{d['delta']})")

    sphinx_findings = diff.get("sphinx_findings", {})
    added_sphinx = sphinx_findings.get("added", [])
    resolved_sphinx = sphinx_findings.get("resolved", [])
    if added_sphinx or resolved_sphinx:
        lines.append(f"Sphinx findings: +{len(added_sphinx)} added, -{len(resolved_sphinx)} resolved")
        lines.extend(f"  + {finding['severity']}: {finding['text']}" for finding in added_sphinx)
        lines.extend(f"  - {finding['severity']}: {finding['text']}" for finding in resolved_sphinx)

    for path, fd in diff["files"].items():
        status = fd["status"]
        if status in ("added", "removed", "unchanged"):
            lines.append(f"\n{path}: {status}")
            continue

        lines.append(f"\n{path}: changed")
        outline = fd["outline"]
        outline_changed = bool(
            outline["added"]
            or outline["removed"]
            or outline["adornment_changed"]
            or outline["depth_changed"]
            or outline["parent_changed"]
            or outline["order_changed"]
        )
        if outline_changed:
            parts = []
            if outline["added"]:
                parts.append(f"+{len(outline['added'])} section(s)")
            if outline["removed"]:
                parts.append(f"-{len(outline['removed'])} section(s)")
            parts.append("topology changed" if outline["topology_changed"] else "topology unchanged")
            lines.append(f"  outline: {', '.join(parts)}")
            for oid in outline["added"]:
                lines.append(f"    + {oid}")
            for oid in outline["removed"]:
                lines.append(f"    - {oid}")
            for change in outline["adornment_changed"]:
                lines.append(f"    adornment changed: {change['id']} ({change['old']!r} -> {change['new']!r})")
            for change in outline["depth_changed"]:
                lines.append(f"    depth changed: {change['id']} ({change['old']} -> {change['new']})")
            for change in outline["parent_changed"]:
                old_parent = change["old"] if change["old"] is not None else "<document>"
                new_parent = change["new"] if change["new"] is not None else "<document>"
                lines.append(f"    parent changed: {change['id']} ({old_parent} -> {new_parent})")
            for change in outline["order_changed"]:
                parent = change["parent"] if change["parent"] is not None else "<document>"
                lines.append(f"    order changed: {change['id']} under {parent} ({change['old']} -> {change['new']})")

        findings = fd["findings"]
        if findings["added"] or findings["resolved"]:
            lines.append(f"  findings: +{len(findings['added'])} added, -{len(findings['resolved'])} resolved")
            for f in findings["added"]:
                lines.append(f"    + {f['severity']}: {f['text']}")
            for f in findings["resolved"]:
                lines.append(f"    - {f['severity']}: {f['text']}")
        if fd.get("error") is not None:
            lines.append(f"  error: {fd['error']['old']!r} -> {fd['error']['new']!r}")
    return "\n".join(lines)


def _format_section_comparison(diff: dict[str, Any]) -> str:
    """Render only section facts when live Git already supplied file facts."""
    lines = ["Section comparison:"]
    for path, file_diff in diff["files"].items():
        if file_diff["status"] == "unchanged":
            lines.append(f"  {path}: topology/adornments unchanged")
            continue
        if file_diff["status"] in {"added", "removed"}:
            continue
        outline = file_diff["outline"]
        lines.append(f"  {path}: " + ("topology changed" if outline["topology_changed"] else "topology unchanged"))
        for section_id in outline["added"]:
            lines.append(f"    + {section_id}")
        for section_id in outline["removed"]:
            lines.append(f"    - {section_id}")
        for change in outline["adornment_changed"]:
            lines.append(f"    adornment changed: {change['id']} ({change['old']!r} -> {change['new']!r})")
        for change in outline["depth_changed"]:
            lines.append(f"    depth changed: {change['id']} ({change['old']} -> {change['new']})")
        for change in outline["parent_changed"]:
            old_parent = change["old"] if change["old"] is not None else "<document>"
            new_parent = change["new"] if change["new"] is not None else "<document>"
            lines.append(f"    parent changed: {change['id']} ({old_parent} -> {new_parent})")
        for change in outline["order_changed"]:
            parent = change["parent"] if change["parent"] is not None else "<document>"
            lines.append(f"    order changed: {change['id']} under {parent} ({change['old']} -> {change['new']})")
    return "\n".join(lines) if len(lines) > 1 else ""
