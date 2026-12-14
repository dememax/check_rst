# Copyright (C) 2026 Maxime P. DEMENTYEV
# SPDX-License-Identifier: GPL-3.0-only
# Phase 2/3 Sphinx integration (verified build, references, toctrees) — check_rst project

from __future__ import annotations

import collections
import contextlib
import dataclasses
import difflib
import fcntl
import io
import os
import pathlib
import re
import stat
import subprocess
import sys
from typing import TYPE_CHECKING, cast

import docutils.nodes

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

    import sphinx.application
    import sphinx.environment


from . import _helpers
from ._composition import (
    CompositionIndex,
    instrument_sphinx_include,
    mark_include_read_after,
    mark_include_read_before,
    mark_source_read_after,
    mark_source_read_before,
)
from ._document import (
    Document,
    _outline_preview,
    _resolve_document,
    build_outline,
)
from ._document import (
    find_includes as find_document_includes,
)
from ._helpers import (
    CALL_COUNTS,
    _block_depth,
    _has_non_prose_ancestor,
    _indented_extent,
    _node_line,
    _relative_to_root,
)
from ._types import (
    CodeBlockEntry,
    ConditionalEntry,
    Finding,
    FindingCode,
    IncludeEntry,
    LocalEntry,
    MergedEntry,
    OutlineEntry,
    PendingTitle,
    ReferenceEntry,
    ResolvedTitleDiagnostics,
    Severity,
    SourceProvenance,
    SphinxSource,
    ToctreeEntry,
)

# Sphinx warning line formats:
#   /abs/path/file.rst:line: WARNING: message [tag]
#   /abs/path/file.rst: WARNING: message [tag]
# Some project/configuration diagnostics have no source line.  Preserve those
# with line 0 instead of silently dropping them.
_WARNING_RE = re.compile(
    r"^(?P<path>.+\.rst)(?::(?P<line>\d+))?: "
    r"(?P<level>WARNING|ERROR): (?P<msg>.+)$"
)


def _require_sphinx_version() -> None:
    """Check the verified runtime's major/minor range, including prereleases."""
    import sphinx

    version: object = getattr(sphinx, "version_info", None)
    installed = "unknown"
    suffixes = {"alpha": "a", "beta": "b", "candidate": "rc", "final": ""}
    if isinstance(version, tuple) and len(version) == 5:
        major, minor, micro, releaselevel, serial = version
        if (
            all(type(part) is int and part >= 0 for part in (major, minor, micro, serial))
            and isinstance(releaselevel, str)
            and releaselevel in suffixes
        ):
            if (9, 2) <= (major, minor) < (10, 0):
                return
            suffix = suffixes[releaselevel]
            prerelease = f"{suffix}{serial}" if suffix else ""
            installed = f"{major}.{minor}.{micro}{prerelease}"
    print(f"check_rst: Sphinx >=9.2,<10 is required; found {installed}")
    raise SystemExit(1)


@contextlib.contextmanager
def _sphinx_docutils_namespace() -> Iterator[None]:
    """Scope Sphinx's Docutils state, including the canonical role registry.

    Sphinx's ``docutils_namespace`` restores the local directive and role
    caches, but its ``code`` role registration mutates ``_role_registry``
    permanently.  Restore that one omitted registry only after Sphinx has
    finished, preserving the original mapping object as well as its entries.
    The language importer caches remain warm: they are harmless import caches,
    not dispatch registries.
    """
    from docutils.parsers.rst import roles
    from sphinx.util.docutils import docutils_namespace

    registry_object = vars(roles).get("_role_registry")
    if not isinstance(registry_object, dict):
        raise RuntimeError("Docutils canonical role registry is unavailable")
    registry = cast("dict[str, object]", registry_object)
    entries = dict(registry)
    try:
        with docutils_namespace():
            yield
    finally:
        registry.clear()
        registry.update(entries)
        # types-docutils intentionally omits Docutils' private registry.
        roles._role_registry = registry  # type: ignore[attr-defined]


# Strips ANSI SGR escape codes (colored terminal output) before _WARNING_RE
# matching.  Confirmed necessary (2026-07-20): Sphinx's IN-PROCESS build
# colorizes its console stream even when the target is an io.StringIO()
# with no real isatty() — the leading "\x1b[31m" breaks _WARNING_RE's '^'
# anchor, silently dropping every match.  Defensive on the subprocess path
# too (run_sphinx): if sphinx-build's own color detection ever disagrees
# with ours, the same anchor break would apply there.
_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*m")


_INTEGRITY_BUILDER = "html"


@contextlib.contextmanager
def _sphinx_build_lock(build_dir: pathlib.Path | None) -> Iterator[None]:
    """Serialize complete check_rst consumers of one persistent Sphinx cache.

    Sphinx writes its environment and doctree pickles in place.  A second
    process can otherwise read a partially-written pickle after its own build
    returns; the resulting ``EOFError`` occurs outside the guarded build call.
    Callers therefore hold this process lock through every use of the returned
    environment and through Phase 3, not merely around ``Sphinx.build()``.
    Temporary per-command build directories pass ``None`` and need no lock.
    """
    if build_dir is None:
        yield
        return

    try:
        build_dir.mkdir(parents=True, exist_ok=True)
        lock_stream = (build_dir / ".check_rst.lock").open("a+b")
    except OSError as exc:
        detail = " ".join(str(exc).splitlines())
        print(f"check_rst: Sphinx build lock failed for {build_dir}: {detail}")
        raise SystemExit(1) from exc
    with lock_stream:
        try:
            fcntl.flock(lock_stream.fileno(), fcntl.LOCK_EX)
        except OSError as exc:
            detail = " ".join(str(exc).splitlines())
            print(f"check_rst: Sphinx build lock failed for {build_dir}: {detail}")
            raise SystemExit(1) from exc
        try:
            yield
        finally:
            fcntl.flock(lock_stream.fileno(), fcntl.LOCK_UN)


def _construct_sphinx_application(
    sphinx_src: pathlib.Path,
    build_dir: pathlib.Path,
    warning_stream: io.StringIO,
) -> sphinx.application.Sphinx:
    """Construct the unbuilt application shared by planning and a build."""
    from sphinx.application import Sphinx

    return Sphinx(
        srcdir=str(sphinx_src),
        confdir=str(sphinx_src),
        outdir=str(build_dir / "_dummy"),
        doctreedir=str(build_dir / ".doctrees"),
        buildername="dummy",
        status=io.StringIO(),
        warning=warning_stream,
    )


def _build_sphinx_application(
    app: sphinx.application.Sphinx,
    warning_stream: io.StringIO,
    files: list[pathlib.Path] | None = None,
    *,
    torn_out: set[pathlib.Path] | None = None,
) -> tuple[sphinx.environment.BuildEnvironment, str]:
    """Instrument and build one already-constructed Sphinx application."""
    CALL_COUNTS["_build_sphinx_env"] += 1
    # The real Include directive erases its own control point while inserting
    # parsed input.  Wrap it only inside Sphinx's registry namespace and leave
    # standard comment markers in the doctree.
    instrument_sphinx_include()
    app.connect("include-read", mark_include_read_before, priority=-sys.maxsize)
    app.connect("include-read", mark_include_read_after, priority=sys.maxsize)
    app.connect("source-read", mark_source_read_before, priority=-sys.maxsize)
    app.connect("source-read", mark_source_read_after, priority=sys.maxsize)
    checked_paths = tuple(path.resolve() for path in files) if files else ()
    reread_snapshot: dict[pathlib.Path, tuple[int, int, int, int, int]] = {}

    def source_signature(path: pathlib.Path) -> tuple[int, int, int, int, int]:
        stat = path.stat()
        return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)

    def env_get_outdated(
        _app: sphinx.application.Sphinx,
        env: sphinx.environment.BuildEnvironment,
        added: set[str],
        changed: set[str],
        _removed: set[str],
    ) -> list[str]:
        docnames = []
        for path in checked_paths:
            docname = env.path2doc(str(path))
            if docname is not None and docname in env.found_docs:
                docnames.append(docname)
        return docnames

    def snapshot_reread_docs(
        _app: sphinx.application.Sphinx,
        env: sphinx.environment.BuildEnvironment,
        docnames: list[str],
    ) -> None:
        # env-before-read-docs receives the final set after native staleness,
        # every listener, globbed toctrees, and removals.
        for docname in docnames:
            try:
                doc_path = pathlib.Path(env.doc2path(docname)).resolve()
                reread_snapshot[doc_path] = source_signature(doc_path)
            except OSError:
                continue

    if checked_paths:
        app.connect("env-get-outdated", env_get_outdated)
    if torn_out is not None:
        app.connect("env-before-read-docs", snapshot_reread_docs, priority=sys.maxsize)
    app.build()
    if torn_out is not None:
        for doc_path, before in reread_snapshot.items():
            try:
                after = source_signature(doc_path)
            except OSError:
                torn_out.add(doc_path)
                continue
            if after != before:
                torn_out.add(doc_path)
    return app.env, warning_stream.getvalue()


def _build_sphinx_env(
    sphinx_src: pathlib.Path,
    build_dir: pathlib.Path,
    files: list[pathlib.Path] | None = None,
    *,
    torn_out: set[pathlib.Path] | None = None,
) -> tuple[sphinx.environment.BuildEnvironment, str]:
    """Build a real, in-process Sphinx environment rooted at *sphinx_src*.

    Returns (env, warning_text): warning_text is this build's own captured
    console warning stream, in the same 'path:line: LEVEL: msg' shape
    run_sphinx's subprocess produces (parse with
    _findings_from_sphinx_output).  The caller MUST surface it — this
    build's own structural docutils warnings (e.g. an inconsistent title
    style) are otherwise lost for good: they get resolved into the doctree
    this function writes to the shared --build-dir, so Phase 3's separate
    sphinx-build subprocess finds that doctree already fresh and never
    re-parses the file to reproduce them (confirmed by direct
    reproduction, 2026-07-20 — see _findings_from_sphinx_output).

    *torn_out*, if given, is populated with the resolved path of every
    source file whose on-disk identity or high-resolution change metadata
    changed between Sphinx's final pre-read event and the moment this build
    finished — a real concurrent write landing during this exact build,
    not a guess.
    Confirmed against Sphinx 9.1's own ``read()``: its native
    ``env-get-outdated`` staleness scan covers every found doc, not just
    the ones *files* forces, so a sibling document elsewhere in the same
    project can legitimately be re-read here too, and can be caught
    mid-write by a concurrent editor under real parallel use (dogfooding,
    2026-09-14: 6 parallel agents sharing one --build-dir, transient extra
    ``misc.highlighting_failure`` warnings on one run, gone on 3 immediate
    re-runs — see _build_sphinx_env_checked, which retries on this signal).
    Left untouched when *torn_out* is None, so omitting it preserves every
    existing caller's behavior exactly.

    Uses the "dummy" builder: resolves the full environment and every
    document's doctree (directives, options, cross-references) exactly as a
    real build would, but writes no HTML output. This is what lets Phase 2
    parse Sphinx-only directive options (code-block's :caption:/:linenos:,
    etc.) that Phase 1's bare docutils parser doesn't know about, without
    the AttributeError a hand-registered directive would raise — Sphinx's
    own CodeBlock reaches for self.env, which exists here precisely because
    this is a genuine Sphinx application, not a bare docutils parse (confirmed
    by direct testing: registering Sphinx's real CodeBlock directive onto a
    bare docutils parser crashes on a caption with no explicit language,
    content that already exists in this project's own calendar/ files).

    doctreedir is shared with Phase 3's --build-dir so a doctree computed by
    one phase is reused by the other rather than recomputed twice.

    Building a Sphinx app registers its own directives/roles (its "toctree",
    "code-block", etc.) into docutils' process-global registry, and that
    registration outlives the app — confirmed by direct testing: a bare
    docutils parse running later in the same process inherited Sphinx's
    "toctree" directive and crashed the exact self.env way this function
    exists to avoid, breaking Phase 1 for the rest of the process. check_rst's
    _sphinx_docutils_namespace() wraps Sphinx's namespace and additionally
    restores the canonical _role_registry, so the construction and build are
    scoped inside it; get_doctree() afterwards is a pure unpickle of an
    already-built tree and needs no registry state.

    When *files* is given, those checked documents are deliberately re-read
    even if Sphinx's incremental environment considers them unchanged.  This
    reproduces persistent read-time diagnostics without discarding the shared
    environment or re-reading unrelated documents: ``env-get-outdated`` is
    Sphinx's supported hook for adding selected docnames to the incremental
    read set.
    """
    warning_stream = io.StringIO()
    with _sphinx_docutils_namespace():
        app = _construct_sphinx_application(sphinx_src, build_dir, warning_stream)
        return _build_sphinx_application(app, warning_stream, files, torn_out=torn_out)


@dataclasses.dataclass(frozen=True, slots=True)
class PlanningFacts:
    """What the Sphinx project decides about include contexts (CR-43 P4c).

    ``documents`` are the canonical paths of the environment's documents,
    each a standalone context (D9b).  ``suffixes`` are its source suffixes,
    the scan population (D9d).  ``transform``, when set, names why an
    include may add something other than its target's lines (Q4).
    ``loaded`` is False when the configuration could not be loaded: then
    nothing is known, not even which files are documents.
    """

    documents: frozenset[pathlib.Path]
    suffixes: tuple[str, ...]
    transform: str | None
    loaded: bool = True


def _planning_facts_from_app(app: sphinx.application.Sphinx) -> PlanningFacts:
    """Snapshot immutable include-planning facts from a constructed app.

    The caller takes this snapshot before instrumenting the application.  The
    listener exclusions make that boundary explicit and fail safe if a future
    caller snapshots after check_rst has connected its own observation hooks:
    only a listener not owned by check_rst is project transform evidence.
    """
    from docutils.parsers.rst import directives
    from sphinx.directives.other import Include as SphinxInclude

    documents = frozenset(pathlib.Path(app.env.doc2path(name)).resolve() for name in app.env.found_docs)
    suffixes = tuple(dict.fromkeys((".rst", *app.config.source_suffix)))
    own_listeners = {
        "include-read": frozenset({mark_include_read_before, mark_include_read_after}),
        "source-read": frozenset({mark_source_read_before, mark_source_read_after}),
    }

    def has_project_listener(event: str) -> bool:
        ignored = own_listeners[event]
        return any(
            getattr(listener, "handler", None) not in ignored for listener in app.events.listeners.get(event, ())
        )

    transform = None
    # Sphinx adds these to every document it parses, where a title style in
    # either shifts the first-encounter ranking the composition models.
    if app.config.rst_prolog:
        transform = "an rst_prolog"
    elif app.config.rst_epilog:
        transform = "an rst_epilog"
    elif has_project_listener("include-read"):
        transform = "an include-read handler"
    elif has_project_listener("source-read"):
        transform = "a source-read handler"
    elif vars(directives).get("_directives", {}).get("include") is not SphinxInclude:
        transform = "an extension's include directive"
    return PlanningFacts(documents, suffixes, transform)


@dataclasses.dataclass(slots=True)
class PreparedSphinxApplication:
    """One command-scoped app, snapshotted before build instrumentation."""

    sphinx_src: pathlib.Path
    build_dir: pathlib.Path
    app: sphinx.application.Sphinx
    warning_stream: io.StringIO
    facts: PlanningFacts

    def build_checked(self, files: list[pathlib.Path] | None = None) -> tuple[sphinx.environment.BuildEnvironment, str]:
        """Build this app once; reconstruct only for a genuine torn retry."""

        def first_build(torn: set[pathlib.Path]) -> tuple[sphinx.environment.BuildEnvironment, str]:
            return _build_sphinx_application(self.app, self.warning_stream, files, torn_out=torn)

        return _checked_sphinx_build(first_build, self.sphinx_src, self.build_dir, files)


@contextlib.contextmanager
def prepared_sphinx_application(
    sphinx_src: pathlib.Path, build_dir: pathlib.Path
) -> Iterator[PreparedSphinxApplication]:
    """Keep Sphinx's public registry namespace alive through planning/build.

    The caller exits this context before any bare ``Document`` parse.  Include
    planning may temporarily narrow the process registries through
    ``_builtins_only``; that context restores this Sphinx namespace each time.
    """
    warning_stream = io.StringIO()
    with _sphinx_docutils_namespace():
        try:
            app = _construct_sphinx_application(sphinx_src, build_dir, warning_stream)
            # A persistent environment restores the project discovered by its
            # last build.  Repeat the builder's discovery step before freezing
            # planning facts so document additions, removals, and current
            # exclude/include patterns have the same meaning as in a fresh app.
            app.env.find_files(app.config, app.builder)
        except Exception as exc:
            detail = " ".join(str(exc).splitlines())
            print(f"check_rst: Sphinx environment build failed: {type(exc).__name__}: {detail}")
            raise SystemExit(1) from exc
        yield PreparedSphinxApplication(
            sphinx_src,
            build_dir,
            app,
            warning_stream,
            _planning_facts_from_app(app),
        )


def planning_facts(sphinx_src: pathlib.Path) -> PlanningFacts:
    """Read the project's include facts from a constructed, unbuilt app.

    Constructing the application executes conf.py and sets up every
    extension, which is enough: the environment discovers its documents,
    the configuration holds the suffixes, and the event manager and the
    directive registry show any transformation.  A bare application has no
    prolog or epilog, no include-read or source-read listener, and registers
    Sphinx's own include, so any other state comes from the project.  Nothing is built, and the
    output goes to a throwaway directory inside Sphinx's registry namespace.
    """
    import io
    import tempfile

    from sphinx.application import Sphinx

    with tempfile.TemporaryDirectory(prefix="check-rst-facts-") as scratch, _sphinx_docutils_namespace():
        try:
            app = Sphinx(
                srcdir=str(sphinx_src),
                confdir=str(sphinx_src),
                outdir=str(pathlib.Path(scratch) / "out"),
                doctreedir=str(pathlib.Path(scratch) / "doctrees"),
                buildername="dummy",
                status=io.StringIO(),
                warning=io.StringIO(),
            )
        # Any failure of conf.py or an extension: a broken configuration is
        # Phase 2's to report, and until then nothing about the project's
        # includes is known.
        except Exception:
            return PlanningFacts(frozenset(), (".rst",), "a configuration check_rst cannot load", loaded=False)
        return _planning_facts_from_app(app)


def _checked_sphinx_build(
    first_build: Callable[[set[pathlib.Path]], tuple[sphinx.environment.BuildEnvironment, str]],
    sphinx_src: pathlib.Path,
    build_dir: pathlib.Path,
    files: list[pathlib.Path] | None = None,
    *,
    report_path: Callable[[pathlib.Path], str] = str,
) -> tuple[sphinx.environment.BuildEnvironment, str]:
    """Run one supplied build and reconstruct once only after a torn read."""
    try:
        torn: set[pathlib.Path] = set()
        env, warning_text = first_build(torn)
        if torn:
            retry_files = list(files or [])
            retry_identities = {path.resolve() for path in retry_files}
            retry_files.extend(path for path in sorted(torn) if path.resolve() not in retry_identities)
            torn = set()
            env, warning_text = _build_sphinx_env(sphinx_src, build_dir, retry_files, torn_out=torn)
        if torn:
            names = ", ".join(report_path(path) for path in sorted(torn))
            print(
                f"check_rst: source changed while Sphinx was building and stayed unstable "
                f"after one retry: {names}\n"
                "hint: another process is likely editing this concurrently — findings "
                "touching it in this run may reflect a torn read; rerun once that edit settles."
            )
        return env, warning_text
    except Exception as exc:
        detail = " ".join(str(exc).splitlines())
        print(f"check_rst: Sphinx environment build failed: {type(exc).__name__}: {detail}")
        raise SystemExit(1) from exc


def _build_sphinx_env_checked(
    sphinx_src: pathlib.Path,
    build_dir: pathlib.Path,
    files: list[pathlib.Path] | None = None,
    *,
    report_path: Callable[[pathlib.Path], str] = str,
) -> tuple[sphinx.environment.BuildEnvironment, str]:
    """CLI boundary for _build_sphinx_env: one diagnostic, never a traceback.

    Also retries the build exactly once, transparently, if *torn_out* came
    back non-empty — a source file this build read genuinely changed while
    it was running (see _build_sphinx_env's own docstring). Confirmed
    dogfooding evidence (2026-09-14, 6 parallel agents sharing one
    --build-dir) showed this clears on an immediate re-run every time it
    was observed, so the common case self-heals silently rather than
    surfacing a result the caller has no reason to distrust. Still torn
    after that one retry is a different, persistent signal — reported by
    name rather than silently trusted, but still returned rather than
    raised: a torn read is not a build failure.
    """

    def first_build(torn: set[pathlib.Path]) -> tuple[sphinx.environment.BuildEnvironment, str]:
        return _build_sphinx_env(sphinx_src, build_dir, files, torn_out=torn)

    return _checked_sphinx_build(first_build, sphinx_src, build_dir, files, report_path=report_path)


def _source_was_transformed(env: sphinx.environment.BuildEnvironment, docname: str) -> bool:
    """Return whether a ``source-read`` listener changed this root source."""
    transformed: set[str] = getattr(env, "_check_rst_transformed_sources", set())
    return docname in transformed


def resolve_html_structure(
    env: sphinx.environment.BuildEnvironment,
    docname: str,
) -> docutils.nodes.document:
    """Return a fresh doctree with conditions resolved as Phase 3 HTML sees them.

    The environment stores the parser-effective doctree, before ``only`` and
    ``ifconfig`` are applied.  That representation is correct for outline
    honesty, but it cannot prove a single-title violation: a peer section in a
    false branch does not exist in the HTML integrity build.  Resolve exactly
    Sphinx's two standard conditional containers on a fresh load, preserving
    the stored tree and its include provenance markers.

    Verified mode already executes trusted ``conf.py`` and extensions.
    Evaluating ``ifconfig`` here has the same trust boundary and namespace as
    Sphinx's own ``doctree-resolved`` listener.  An invalid expression is
    excluded from this structural proof; Phase 3 reports the expression error.
    """
    from sphinx import addnodes
    from sphinx.ext.ifconfig import ifconfig
    from sphinx.util.nodes import process_only_nodes
    from sphinx.util.tags import Tags

    # Sphinx caches the pickle bytes and loads a private tree on every call.
    # Its settings refer to the live environment, which this proof only reads.
    tree = env.get_doctree(docname)
    configured_tags = {
        tag
        for tag in env._app.tags
        if tag not in {env._app.builder.name, env._app.builder.format} and not tag.startswith(("builder_", "format_"))
    }
    tags = Tags(
        configured_tags
        | {
            _INTEGRITY_BUILDER,
            f"format_{_INTEGRITY_BUILDER}",
            f"builder_{_INTEGRITY_BUILDER}",
        }
    )
    process_only_nodes(tree, tags)

    namespace = {confval.name: confval.value for confval in env.config}
    namespace.update(env.config.__dict__.copy())
    namespace["builder"] = _INTEGRITY_BUILDER
    for node in list(tree.findall(ifconfig)):
        try:
            enabled = bool(eval(str(node["expr"]), namespace))
        except Exception:
            # Sphinx's own listener will emit the authoritative expression
            # error.  Do not compound it with an unproven title diagnostic.
            enabled = False
        node.replace_self(node.children if enabled else docutils.nodes.comment())

    # Defensive assertion: both standard control containers must be gone from
    # the tree used for a hard structural conclusion.
    assert not any(isinstance(node, (addnodes.only, ifconfig)) for node in tree.findall())
    return tree


def _docname_for(env: sphinx.environment.BuildEnvironment, path: pathlib.Path) -> str | None:
    """Return the Sphinx docname for *path*, or None if it isn't part of
    this Sphinx project's document tree (not reachable from --sphinx-src).

    env.path2doc() is a pure path transform — it happily returns a docname-
    shaped string for a path outside srcdir entirely (confirmed by direct
    testing), so reachability is checked separately against env.found_docs,
    the set of documents Sphinx actually read.
    """
    docname = env.path2doc(str(path.resolve()))
    if docname is None or docname not in env.found_docs:
        return None
    return docname


def _resolve_xref_target(
    env: sphinx.environment.BuildEnvironment, refdoc: str, reftype: str, target: str
) -> str | None:
    """Resolve a pending_xref's raw target to the real docname it points
    at, or None if unresolvable.

    The SAME lookup Sphinx itself performs — sphinx.util.docname_join for
    :doc: (confirmed by direct read of sphinx.domains.std's own
    _resolve_doc_xref), env.domaindata['std']['anonlabels'] for :ref:/
    :term: (confirmed by direct probe: docutils already lowercases a
    :ref: role's target at parse time, matching anonlabels' own keys) —
    so a reference this reports as resolved is exactly one Phase 3 would
    accept.  Any other reftype (a domain this tool has no resolver for)
    returns None rather than guessing.
    """
    if reftype == "doc":
        from sphinx.util import docname_join

        docname = docname_join(refdoc, target)
        return docname if docname in env.found_docs else None
    if reftype in ("ref", "term"):
        anonlabels = env.domaindata.get("std", {}).get("anonlabels", {})
        entry = anonlabels.get(target.lower())
        return entry[0] if entry else None
    return None


def find_references(env: sphinx.environment.BuildEnvironment, docname: str) -> list[ReferenceEntry]:
    """Every role and toctree reference *docname* itself writes, in document
    order — its OUTGOING document graph.

    Reads the raw, still-unresolved sphinx.addnodes.pending_xref nodes
    env.get_doctree() carries: resolution happens later, during a
    builder's write phase, and is never written back to the pickled
    doctree (confirmed by direct probe, 2026-07-22) — exactly the target
    text the author wrote, before Sphinx joins/looks it up.

    Toctree nodes are different: Sphinx resolves them during reading and
    stores the actual child docnames in ``includefiles``.  Consuming that
    list includes explicit entries and every glob expansion while excluding
    external URLs, exactly matching the live document graph.
    """
    from sphinx.addnodes import pending_xref, toctree

    doc = env.get_doctree(docname)
    entries: list[ReferenceEntry] = []
    for node in doc.findall():
        if isinstance(node, pending_xref):
            reftype = node.get("reftype", "")
            target = node.get("reftarget", "")
            resolved = _resolve_xref_target(env, docname, reftype, target)
            exact_line = _helpers._inline_source_line(node)
            lineno = _node_line(node) if exact_line is None else exact_line
            entries.append(ReferenceEntry(docname, lineno, reftype, target, resolved))
        elif isinstance(node, toctree):
            # Explicit cast: the empty-tuple .get() fallback alone leaves
            # mypy unable to infer the generator's element type (same root
            # cause as _expand_one_toctree's includefiles annotation).
            entries.extend(
                ReferenceEntry(
                    docname,
                    _node_line(node),
                    "toctree",
                    target,
                    target,
                )
                for target in cast("list[str]", node.get("includefiles", ()))
            )
    return entries


def find_incoming_references(env: sphinx.environment.BuildEnvironment, target_docname: str) -> list[ReferenceEntry]:
    """Every OTHER document's reference that resolves to *target_docname*
    — the inverse of find_references, built by scanning every document's
    doctree once (confirmed by direct probe, 2026-07-22: ~2.6s across
    the 1444 documents of Journal, the corpus this tool was extracted from —
    fine for an on-demand refs call, not something to run on every default invocation)."""
    incoming: list[ReferenceEntry] = []
    for docname in sorted(env.found_docs):
        if docname == target_docname:
            continue
        for entry in find_references(env, docname):
            if entry.resolved == target_docname:
                incoming.append(entry)
    return incoming


def find_target_references(env: sphinx.environment.BuildEnvironment, label: str) -> list[ReferenceEntry]:
    """Find uses of one resolved label, including uses in its own document."""
    anonlabels = env.domaindata.get("std", {}).get("anonlabels", {})
    destination = anonlabels.get(label.lower())
    if destination is None:
        return []
    uses: list[ReferenceEntry] = []
    for docname in sorted(env.found_docs):
        for entry in find_references(env, docname):
            if entry.reftype == "ref" and entry.target.lower() == label.lower() and entry.resolved == destination[0]:
                uses.append(entry)
    return uses


def _toctree_anomalies(
    env: sphinx.environment.BuildEnvironment,
) -> dict[str, list[str]]:
    """The project-wide multiple-toctree-parent graph, derived once from
    ``env.toctree_includes`` — split out of check_multiple_toctree_parents
    (found by code review: that function rebuilt this same graph from
    scratch on every call, but its one real per-file caller, Phase 2's
    ``for path in files`` loop, invokes it once per file against the SAME,
    already-built env — O(files) redundant rebuilds of one project-wide
    graph). Callers that only ever check one file at a time (context,
    always exactly one document per invocation, with its own freshly
    built env) can still let check_multiple_toctree_parents compute this
    lazily; a caller processing many files against one shared env should
    compute this once up front and pass it through instead."""
    CALL_COUNTS["_toctree_anomalies"] += 1
    parents_by_child: dict[str, list[str]] = {}
    for parent, children in getattr(env, "toctree_includes", {}).items():
        for child in children:
            parents_by_child.setdefault(child, []).append(parent)
    return {child: parents for child, parents in parents_by_child.items() if len(parents) > 1}


def check_multiple_toctree_parents(
    env: sphinx.environment.BuildEnvironment,
    files: list[pathlib.Path],
    anomalies: dict[str, list[str]] | None = None,
) -> list[Finding]:
    """Report selected documents implicated in repeated toctree inclusion.

    Sphinx records the authoritative resolved graph in
    ``env.toctree_includes`` but only logs its own concern at INFO level,
    anchored to the child document.  Deriving the finding from the graph
    keeps it independent of Sphinx's console wording and lets a selected
    parent surface a problem that Sphinx itself locates on an unselected
    child.  Repeating one child twice in the same parent and including it
    from two distinct parents are both represented by more than one parent
    occurrence and are intentionally treated alike.

    *anomalies*: pass the result of a single shared ``_toctree_anomalies(env)``
    call when checking many files against the same env, so the project-wide
    graph is derived once rather than once per file; omitted (None), it is
    computed here, on this one call — correct for a single-file caller.
    """
    if anomalies is None:
        anomalies = _toctree_anomalies(env)
    findings: list[Finding] = []
    for path in files:
        docname = _docname_for(env, path)
        if docname is None:
            continue
        for child, parents in sorted(anomalies.items()):
            if docname != child and docname not in parents:
                continue
            lineno = 0
            if docname in parents:
                lineno = next(
                    (
                        entry.lineno
                        for entry in find_references(env, docname)
                        if entry.reftype == "toctree" and entry.resolved == child
                    ),
                    0,
                )
            counts = collections.Counter(parents)
            parent_list = ", ".join(
                f"{parent!r}" + (f" ({count} times)" if count > 1 else "") for parent, count in sorted(counts.items())
            )
            findings.append(
                Finding(
                    lineno,
                    Severity.WARNING,
                    f"document {child!r} is referenced by multiple toctree entries: {parent_list}",
                    code=FindingCode.TOCTREE_MULTIPLE_PARENTS,
                )
            )
    return findings


def find_toctrees(
    env: sphinx.environment.BuildEnvironment,
    docname: str,
    doc: Document | None = None,
    *,
    doctree: docutils.nodes.document | None = None,
    composition: CompositionIndex | None = None,
) -> list[list[ToctreeEntry | OutlineEntry]]:
    """Return one CLUSTER per top-level ``.. toctree::`` directive in
    *docname* — each cluster a self-contained ``[container, *pulled-in
    entries]`` list, recursively expanded across every document that
    directive points at, in turn (2026-07-26) — the first entry kind
    whose items can point outside the file being outlined.

    One cluster per ROOT-level directive, not one flat list, so a
    caller merging this into *docname*'s own local outline entries can
    splice each cluster in at its container's real position without
    re-sorting a cross-file entry by its (meaningless-here) foreign
    line number — see _merge_toctree_clusters.

    Verified mode only: toctree is invisible to bare docutils entirely
    (confirmed by direct probe — without a real Sphinx environment it
    is not even recognized as a directive, let alone resolved), so
    there is no heuristic-mode equivalent — the same constraint as
    refs/check_bare_filenames.

    Depth continues seamlessly across the file boundary: a toctree
    container sits at _block_depth within its OWN document; each
    document it points at is entered at that container's own depth, so
    document's own LOCAL headings (already depth 1 for its own title,
    2 for its own subsections, from build_outline) land at
    container_depth + local_depth — confirmed by direct probe against
    a real 2-level nested project that this matches exactly how deep a
    heading reached by list nesting or section nesting alone would
    land, so --outline-depth needs no special case to bound it.

    Two things full, unbounded recursion needs, neither silent:

    * Lazy cycle detection — the current traversal PATH (the chain of
      docnames walked to reach this point) is tracked, not a
      precomputed whole-project graph.  The moment a toctree would
      recurse into a docname already on that path, that branch stops
      with a visible ToctreeEntry(cycle=...) marker naming it, and its
      siblings continue normally.
    * Diamond de-duplication — a docname already fully expanded via a
      DIFFERENT, non-cyclic path (a document reachable from more than
      one toctree is an entirely normal project shape, not an error)
      still gets its own heading entry the second time it is reached,
      but is not expanded again — avoiding duplicate, potentially large
      output for the same real subtree.
    """
    from sphinx.addnodes import toctree as toctree_node_cls

    document = _resolve_document(pathlib.Path(env.doc2path(docname)), doc)
    # env.get_doctree(), never document.doctree: a toctree node's
    # includefiles/maxdepth attributes are populated by Sphinx's own
    # toctree-directive processing during the environment read, which a
    # bare docutils parse of the same file never runs — confirmed by
    # direct probe (see find_toctrees' own docstring: toctree is
    # "invisible to bare docutils entirely").  This applies at EVERY
    # level of recursion, including the root docname itself, not only
    # the children — document.doctree is used only for .lines below.
    tree = env.get_doctree(docname) if doctree is None else doctree
    if composition is None:
        composition = CompositionIndex(
            tree,
            document.path,
            pathlib.Path(env.srcdir),
            root_transformed=_source_was_transformed(env, docname),
        )
    seen = {docname}
    return [
        _expand_one_toctree(
            node,
            env,
            document,
            depth_offset=0,
            path=(docname,),
            seen=seen,
            composition=composition,
        )
        for node in tree.findall(toctree_node_cls)
    ]


def _composition_source_lines(
    composition: CompositionIndex,
    provenance: SourceProvenance | None,
    document: Document,
) -> list[str]:
    return composition.source_lines(provenance, document.path, document.lines)


def find_includes(
    env: sphinx.environment.BuildEnvironment,
    docname: str,
    doc: Document | None = None,
    *,
    doctree: docutils.nodes.document | None = None,
    composition: CompositionIndex | None = None,
) -> list[IncludeEntry]:
    """Return every parsed include edge, including visible cycle refusals.

    Sphinx and Docutils normally erase an include directive after inserting
    its input.  ``_build_sphinx_env`` instruments the registered directive
    with inert comment markers, giving repeated and nested inclusions distinct
    identities without changing rendered output.
    """
    document = _resolve_document(pathlib.Path(env.doc2path(docname)), doc)
    tree = env.get_doctree(docname) if doctree is None else doctree
    return find_document_includes(
        document.path,
        doc=document,
        doctree=tree,
        source_root=pathlib.Path(env.srcdir),
        root_transformed=_source_was_transformed(env, docname),
        composition=composition,
    )


def find_conditionals(
    env: sphinx.environment.BuildEnvironment,
    docname: str,
    doc: Document | None = None,
    *,
    doctree: docutils.nodes.document | None = None,
    composition: CompositionIndex | None = None,
) -> list[ConditionalEntry]:
    """Return condition-bearing containers from the parser-effective tree.

    ``env.get_doctree`` is stored before builder post-transforms resolve
    ``only`` and ``ifconfig``.  Reporting them as ``builder-dependent`` is an
    honesty condition: the dummy builder's tags must not be mistaken for the
    consuming project's eventual HTML/LaTeX/etc. structure.
    """
    from sphinx.addnodes import only as only_node
    from sphinx.ext.ifconfig import ifconfig

    document = _resolve_document(pathlib.Path(env.doc2path(docname)), doc)
    tree = env.get_doctree(docname) if doctree is None else doctree
    if composition is None:
        composition = CompositionIndex(
            tree,
            document.path,
            pathlib.Path(env.srcdir),
            root_transformed=_source_was_transformed(env, docname),
        )
    entries: list[ConditionalEntry] = []
    for node in tree.findall():
        # isinstance against the real ifconfig class (same import
        # resolve_html_structure already uses in this file) rather than
        # duck-typing by __module__/__name__ — this also narrows node's
        # static type to only_node | ifconfig, both Element subclasses, so
        # no separate cast is needed for the .get() call below.
        if isinstance(node, only_node):
            kind = "only"
        elif isinstance(node, ifconfig):
            kind = "ifconfig"
        else:
            continue
        provenance = composition.provenance(node)
        logical_line = _node_line(node)
        lineno = composition.physical_line(node, logical_line)
        lines = _composition_source_lines(composition, provenance, document)
        end = _indented_extent(lines, lineno) if lines else lineno
        entries.append(
            ConditionalEntry(
                lineno=lineno,
                depth=_block_depth(node),
                kind=kind,
                expression=str(node.get("expr", "")),
                end=end,
                provenance=provenance,
            )
        )
    return entries


def _composed_entry_order(entry: MergedEntry) -> tuple[int, ...]:
    """Return a cross-source order key anchored by every include site."""
    if isinstance(entry, IncludeEntry) and (entry.provenance is None or not entry.provenance.include_chain):
        return (-1,)
    provenance = getattr(entry, "provenance", None)
    nested_sites = provenance.include_chain[1:] if provenance is not None else ()
    anchors = tuple(site.lineno for site in nested_sites)
    rank = 0 if isinstance(entry, (IncludeEntry, ToctreeEntry)) else 1
    site = getattr(entry, "site", None)
    order = provenance.order if provenance is not None else getattr(site, "order", 0)
    return (*anchors, entry.lineno, rank, order)


def partition_composed_entries(
    entries: list[LocalEntry],
) -> tuple[list[LocalEntry], list[list[LocalEntry]]]:
    """Separate root-owned entries from per-root-include ordered clusters.

    Foreign physical line numbers are never sortable against the root file's
    coordinates.  This is the include equivalent of toctree clustering: each
    root include is anchored at its directive line, while its nested controls
    and headings retain expanded-doctree order inside that indivisible cluster.
    """
    root_entries: list[LocalEntry] = []
    clusters_by_site: dict[object, list[LocalEntry]] = {}

    for entry in entries:
        if not isinstance(entry, IncludeEntry):
            continue
        if (entry.provenance is None or not entry.provenance.include_chain) and entry.site is not None:
            clusters_by_site[entry.site] = [entry]

    for entry in entries:
        if isinstance(entry, IncludeEntry) and (entry.provenance is None or not entry.provenance.include_chain):
            continue
        provenance = getattr(entry, "provenance", None)
        if provenance is not None and provenance.include_chain:
            cluster = clusters_by_site.get(provenance.include_chain[0])
            if cluster is not None:
                cluster.append(entry)
                continue
        root_entries.append(entry)

    root_entries.sort(key=lambda entry: entry.lineno)
    clusters = [sorted(cluster, key=_composed_entry_order) for cluster in clusters_by_site.values()]
    clusters.sort(key=lambda cluster: cluster[0].lineno)
    return root_entries, clusters


def nest_composed_clusters(
    include_clusters: list[list[LocalEntry]],
    foreign_clusters: list[list[ToctreeEntry | OutlineEntry]],
) -> tuple[list[list[MergedEntry]], list[list[MergedEntry]]]:
    """Nest toctrees owned by included sources inside their include cluster."""
    by_root_site: dict[object, list[list[MergedEntry]]] = {}
    root_foreign: list[list[MergedEntry]] = []
    for cluster in foreign_clusters:
        if not cluster:
            continue
        container = cluster[0]
        provenance = getattr(container, "provenance", None)
        widened = cast("list[MergedEntry]", cluster)
        if provenance is not None and provenance.include_chain:
            by_root_site.setdefault(provenance.include_chain[0], []).append(widened)
        else:
            root_foreign.append(widened)

    composed: list[list[MergedEntry]] = []
    for include_cluster in include_clusters:
        if not include_cluster:
            continue
        root = include_cluster[0]
        root_site = root.site if isinstance(root, IncludeEntry) else None
        units: list[list[MergedEntry]] = [[entry] for entry in include_cluster]
        if root_site is not None:
            units.extend(by_root_site.pop(root_site, ()))
        units.sort(key=lambda unit: _composed_entry_order(unit[0]))
        composed.append([entry for unit in units for entry in unit])

    # Never silently discard a branch if an old cached doctree lacks the
    # matching include marker needed to reconstruct its nesting.
    for unmatched in by_root_site.values():
        root_foreign.extend(unmatched)
    return composed, root_foreign


def _expand_toctrees(
    env: sphinx.environment.BuildEnvironment,
    docname: str,
    document: Document,
    depth_offset: int,
    path: tuple[str, ...],
    seen: set[str],
    doctree: docutils.nodes.document | None = None,
    composition: CompositionIndex | None = None,
) -> list[ToctreeEntry | OutlineEntry]:
    """Flatten every toctree directive found in *docname* (used only when
    recursing INTO a child document — its own toctree directives, if
    more than one, all nest inside the single cluster of the directive
    that brought us here, so no per-directive clustering is needed at
    this level; only find_toctrees' own root call needs clusters).

    env.get_doctree(docname), never document.doctree — see find_toctrees.
    Pass an already-fetched *doctree* when the caller has one in hand
    (see _expand_one_toctree, which fetches it once for build_outline
    and would otherwise make this function fetch the exact same document
    a second time — env.get_doctree() unpickles fresh from disk on every
    call, with no cache of its own, so a second fetch is a real, avoidable
    read, not just a style nit). Only find_toctrees' own root call has no
    prior fetch to reuse, hence the default.
    """
    from sphinx.addnodes import toctree as toctree_node_cls

    if doctree is None:
        doctree = env.get_doctree(docname)
    if composition is None:
        composition = CompositionIndex(
            doctree,
            document.path,
            pathlib.Path(env.srcdir),
            root_transformed=_source_was_transformed(env, docname),
        )
    entries: list[ToctreeEntry | OutlineEntry] = []
    for node in doctree.findall(toctree_node_cls):
        entries.extend(_expand_one_toctree(node, env, document, depth_offset, path, seen, composition))
    return entries


def _expand_one_toctree(
    node: docutils.nodes.Element,
    env: sphinx.environment.BuildEnvironment,
    document: Document,
    depth_offset: int,
    path: tuple[str, ...],
    seen: set[str],
    composition: CompositionIndex,
) -> list[ToctreeEntry | OutlineEntry]:
    """Expand a single ``toctree`` doctree node: its own container entry,
    the headings of every document it includes, and — recursively —
    each of those documents' own toctrees, in turn."""
    local_depth = _block_depth(node)
    toctree_depth = depth_offset + local_depth
    # Explicit element type: the empty-tuple fallback alone leaves mypy unable
    # to infer list()'s element type from node.get()'s generic overload.
    includefiles: list[str] = list(node.get("includefiles", ()))
    maxdepth = node.get("maxdepth", -1)
    provenance = composition.provenance(node)
    start = composition.physical_line(node, _node_line(node))
    lines = _composition_source_lines(composition, provenance, document)
    end = _indented_extent(lines, start) if includefiles else start
    # path[0] is the document the caller asked to outline.  Provenance is
    # emitted only after crossing that file boundary: stamping the root too
    # would make local and foreign containers indistinguishable again.
    source_docname = path[-1] if len(path) > 1 else None
    entries: list[ToctreeEntry | OutlineEntry] = [
        ToctreeEntry(
            start,
            toctree_depth,
            len(includefiles),
            maxdepth,
            end,
            docname=source_docname,
            provenance=provenance,
        )
    ]

    for child_docname in includefiles:
        if child_docname in path:
            entries.append(
                ToctreeEntry(
                    start,
                    toctree_depth + 1,
                    cycle=child_docname,
                    docname=source_docname,
                    provenance=provenance,
                )
            )
            continue

        child_path = pathlib.Path(env.doc2path(child_docname))
        child_doctree = env.get_doctree(child_docname)
        child_composition = CompositionIndex(
            child_doctree,
            child_path,
            pathlib.Path(env.srcdir),
            root_transformed=_source_was_transformed(env, child_docname),
        )
        child_headings = build_outline(
            child_path,
            doctree=child_doctree,
            source_root=pathlib.Path(env.srcdir),
            root_transformed=_source_was_transformed(env, child_docname),
        )
        for h in child_headings:
            entries.append(
                dataclasses.replace(
                    h,
                    depth=toctree_depth + h.depth,
                    docname=child_docname,
                )
            )

        if child_docname in seen:
            # Diamond: already expanded via a different, non-cyclic path
            # — its headings are shown again (real content, reachable
            # from here too) but not recursed into again.
            continue
        seen.add(child_docname)
        child_document = Document(child_path)
        entries.extend(
            _expand_toctrees(
                env,
                child_docname,
                child_document,
                depth_offset=toctree_depth,
                path=(*path, child_docname),
                seen=seen,
                doctree=child_doctree,
                composition=child_composition,
            )
        )
    return entries


def _merge_toctree_clusters(
    local_entries: list[LocalEntry],
    clusters: Iterable[Iterable[MergedEntry]],
) -> list[MergedEntry]:
    """Splice each foreign-coordinate cluster into *local_entries*
    (already sorted by lineno) at its own container's position, WITHOUT
    re-sorting the cluster's own contents by their raw line number — a
    cross-file heading's .lineno is a position in ANOTHER file, not
    comparable to this file's own line numbers, so the cluster (already
    in correct document/recursion order from find_toctrees) is spliced
    in as one contiguous, internally-unsorted block.
    """
    merged: list[MergedEntry] = []
    idx = 0
    for source_cluster in clusters:
        cluster = list(source_cluster)
        if not cluster:
            continue
        anchor = cluster[0].lineno
        while idx < len(local_entries) and local_entries[idx].lineno < anchor:
            merged.append(local_entries[idx])
            idx += 1
        merged.extend(cluster)
    merged.extend(local_entries[idx:])
    return merged


# The boundary also recognizes characters from unsupported path spellings.
# This keeps a basename inside a URI, shell path, or drive path from matching.
# Terminal sentence punctuation is allowed. A dot before a suffix is internal.
_RST_FILENAME_RE = re.compile(
    r"(?<![\w./\\\x00@+~:$%#?*&=-])/?(?:[\w.@+-]+/+)*[\w.@+-]+\.rst"
    r"(?!\.*[\w/\\\x00@+~$%#*&=-]|[?:][\w./\\\x00@+~:$%#?*&=-])"
)


# Real evidence, this Journal's own corpus: 1072 files are named
# 'Notes.rst' — a bare mention of that basename is not a specific,
# actionable reference candidate, so a basename shared by more files than
# this must stay silent rather than dump an unusable wall of candidates.
_MAX_BARE_FILENAME_CANDIDATES = 5


_TEXT_ASSET_SUFFIXES = frozenset(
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
_IMAGE_ASSET_SUFFIXES = frozenset({".gif", ".jpeg", ".jpg", ".png", ".svg", ".webp"})
_LOCAL_ASSET_SUFFIXES = _TEXT_ASSET_SUFFIXES | _IMAGE_ASSET_SUFFIXES
_LOCAL_ASSET_SUFFIX_RE = "|".join(
    re.escape(suffix.removeprefix(".")) for suffix in sorted(_LOCAL_ASSET_SUFFIXES, key=len, reverse=True)
)
# Asset paths are deliberately stricter than arbitrary filesystem paths: a
# prose token has no quoting grammar, so spaces would make its boundary
# ambiguous. Inline literals with such paths can be supported separately when
# real evidence supplies the intended syntax.
_LOCAL_ASSET_RE = re.compile(
    rf"(?<![\w/.-])(?P<path>(?:[.\w@+~-]+/)*[.\w@+~-]+\.(?:{_LOCAL_ASSET_SUFFIX_RE}))(?![\w.-])",
    re.IGNORECASE,
)


def _node_source_path(node: docutils.nodes.Node, fallback: pathlib.Path) -> pathlib.Path:
    """Return the nearest physical source Sphinx retained for *node*."""
    current: docutils.nodes.Node | None = node
    while current is not None:
        source = current.source
        if source and not source.startswith("<"):
            return pathlib.Path(source)
        current = current.parent
    return fallback


def _is_inside_file_role(node: docutils.nodes.Node) -> bool:
    """Whether *node* is explicitly marked as a semantic filename."""
    current = node.parent
    while current is not None:
        if isinstance(current, docutils.nodes.literal) and current.get("role") == "file":
            return True
        current = current.parent
    return False


def _source_relative(path: pathlib.Path, root: pathlib.Path, declared_root: pathlib.Path) -> pathlib.Path | None:
    """Strip a trusted source prefix without inspecting the candidate on disk."""
    for prefix in (root, declared_root):
        if path.is_relative_to(prefix):
            return path.relative_to(prefix)
    return None


def _walk_source_file(root: pathlib.Path, relative: pathlib.Path, declared_root: pathlib.Path) -> pathlib.Path | None:
    """Resolve a file one component at a time without following a link outside the source."""
    remaining = collections.deque(relative.parts)
    directory = root
    links = 0
    while remaining:
        part = remaining.popleft()
        if part == "..":
            if directory == root:
                return None
            directory = directory.parent
            continue
        path = directory / part
        try:
            mode = path.lstat().st_mode
            if stat.S_ISLNK(mode):
                # Bound traversal at the same link count as Linux pathname resolution.
                links += 1
                if links > 40:
                    return None
                target = path.readlink()
                if target.is_absolute():
                    relative_target = _source_relative(target, root, declared_root)
                    if relative_target is None:
                        return None
                    target = relative_target
                    directory = root
                remaining.extendleft(reversed(target.parts))
            elif remaining and stat.S_ISDIR(mode):
                directory = path
            else:
                return path if not remaining and stat.S_ISREG(mode) else None
        except OSError:
            return None
    return None


def _resolve_qualified_document(
    env: sphinx.environment.BuildEnvironment, doc: Document, owner: str | None, spelling: str
) -> str | None:
    """Return one registered document reached by the spelling from the allowed bases."""
    srcdir = getattr(env, "srcdir", None)
    if srcdir is None:
        return None
    declared_root = pathlib.Path(srcdir)
    root = declared_root.resolve()
    target = pathlib.Path(spelling)
    paths = {target} if target.is_absolute() else set()
    if not target.is_absolute():
        bases = {declared_root, doc.project_root.absolute()}
        if owner and not owner.startswith("<"):
            # Reverse Docutils' relative_path spelling lexically, including
            # its ".." components. The candidate walk still checks any links.
            bases.add(pathlib.Path(os.path.abspath(owner)).parent)
        for base in bases:
            # A known base outside the source can reach it via leading ".."
            # components. Do not follow any unproved path on the way in.
            parts = target.parts
            while parts and parts[0] == ".." and not (base.is_relative_to(root) or base.is_relative_to(declared_root)):
                base = base.parent
                parts = parts[1:]
            paths.add(base.joinpath(*parts))

    documents: set[str] = set()
    for path in paths:
        relative = _source_relative(path, root, declared_root)
        if relative is None:
            continue
        registered = pathlib.Path(os.path.normpath(declared_root / relative))
        if not registered.is_relative_to(declared_root):
            continue
        registered_relative = registered.relative_to(declared_root)
        docname = env.path2doc(str(registered))
        if docname is None or docname not in env.found_docs or pathlib.Path(env.doc2path(docname)) != registered:
            continue
        resolved = _walk_source_file(root, relative, declared_root)
        if resolved is None:
            continue
        # A link before ".." may give the raw path a different meaning from
        # the lexical path Sphinx registered. Both must identify the same file.
        if relative != registered_relative and resolved != _walk_source_file(root, registered_relative, declared_root):
            continue
        documents.add(docname)
        if len(documents) > 1:
            return None
    return next(iter(documents), None)


def _resolve_local_asset(
    env: sphinx.environment.BuildEnvironment,
    doc: Document,
    owner_source: pathlib.Path,
    target: str,
) -> pathlib.Path | None:
    """Resolve an exact prose asset path without a project-wide basename guess."""
    target_path = pathlib.Path(target)
    if target_path.suffix.lower() not in _LOCAL_ASSET_SUFFIXES:
        return None

    source_root = pathlib.Path(getattr(env, "srcdir", doc.project_root)).resolve()
    roots = (owner_source.parent, source_root, doc.project_root)
    candidates = (target_path,) if target_path.is_absolute() else tuple(root / target_path for root in roots)
    seen: set[pathlib.Path] = set()
    for raw_candidate in candidates:
        candidate = raw_candidate.resolve()
        if candidate in seen:
            continue
        seen.add(candidate)
        try:
            candidate.relative_to(source_root)
        except ValueError:
            continue
        if candidate.is_file() and _docname_for(env, candidate) is None:
            return candidate
    return None


def _integrated_local_assets(
    env: sphinx.environment.BuildEnvironment,
    docname: str,
    doc: Document,
    doctree: docutils.nodes.document,
) -> set[pathlib.Path]:
    """Return assets Sphinx deliberately consumes for this document."""
    source_root = pathlib.Path(getattr(env, "srcdir", doc.project_root))
    integrated: set[pathlib.Path] = set()
    dependencies = getattr(env, "dependencies", {})
    for dependency in dependencies.get(docname, ()):
        path = pathlib.Path(dependency)
        integrated.add((path if path.is_absolute() else source_root / path).resolve())

    # Image collection is builder-aware and may rewrite the URI later. Resolve
    # it while the read-phase doctree still carries the author's local target.
    for image in doctree.findall(docutils.nodes.image):
        uri = image.get("uri")
        if not isinstance(uri, str):
            continue
        owner_source = _node_source_path(image, doc.path)
        resolved = _resolve_local_asset(env, doc, owner_source, uri)
        if resolved is not None:
            integrated.add(resolved)
    return integrated


def _finding_source(path: pathlib.Path, doc: Document) -> str | None:
    """Express an included physical source in the project's coordinates."""
    resolved = path.resolve()
    if resolved == doc.path.resolve():
        return None
    relative = _relative_to_root(resolved, doc.project_root)
    # --sphinx-src may legitimately sit outside the selected project root
    # (confirmed live, not a hypothetical: a disjoint --sphinx-src is a
    # supported configuration) — report the absolute path rather than
    # raising or silently dropping this finding's source attribution.
    return str(relative) if relative is not None else str(resolved)


def check_bare_filenames(
    env: sphinx.environment.BuildEnvironment,
    docname: str,
    doc: Document,
    *,
    doctree_and_composition: tuple[docutils.nodes.document, CompositionIndex] | None = None,
) -> list[Finding]:
    """Flag a real local filename mentioned without reader-facing integration.

    For a bare '<name>.rst', a real :doc:/:ref: cross-reference belongs
    (Max, 2026-07-23,
    evidence from a downstream project: several 'coding-standards.rst' prose mentions in
    that project's own docs are plain text, not links) — the mirror image
    of "did you mean": here a reference is MISSING where one should
    exist, not broken.

    Matched by basename against every known docname's own last path
    segment (env.found_docs).  Silent when the mentioned name matches no
    known doc at all (nothing confident to suggest), matches only THIS
    document's own docname (mentioning your own filename is not a
    missing cross-reference), or matches more than
    _MAX_BARE_FILENAME_CANDIDATES docs (too common a basename to be a
    specific suggestion — confirmed by real evidence, see above).
    Otherwise lists every remaining candidate, never guesses a single one.

    Qualified RST mentions must identify one registered document inside the
    source, checking the physical owner, Sphinx source root and project root
    for relative paths. Ambiguous, unknown and self targets stay silent.

    Supported text and image asset paths use an exact-path confidence gate: the
    exact token must resolve to a regular file inside Sphinx's source tree,
    relative to its physical owner, Sphinx source root, or configured project
    root. Assets never use a project-wide basename index.
    Sphinx dependencies (:download:, include, literalinclude) and image nodes
    prove deliberate asset integration anywhere in the same effective document.
    :file: exempts intentional document and asset filename mentions.

    Scans the same author-facing prose Text nodes as check_homoglyphs
    (_has_non_prose_ancestor) — deliberately including inline literal spans
    (unlike a literal_block): the real evidence is a filename wrapped in
    double backticks as the author's own emphasis, not captured code
    output.  WARNING, not ERROR: converting to a real cross-reference is a
    content decision (which role, which target syntax), never
    auto-fixable. Also widens the skip-set with reference/pending_xref
    (via _has_non_prose_ancestor's extra_types) so a filename already
    inside a real cross-reference is never flagged as a MISSING one.

    A caller may supply the parser-effective tree and its node-keyed index
    together when the document, source root and transformation fact match.
    """
    by_basename: dict[str, list[str]] = {}
    for d in env.found_docs:
        by_basename.setdefault(d.rsplit("/", 1)[-1], []).append(d)

    from sphinx.addnodes import pending_xref

    findings: list[tuple[Finding, tuple[int, ...]]] = []
    # Production uses Sphinx's doctree so genuine pending_xref/reference
    # nodes remain distinguishable from prose.  The fallback keeps this
    # checker usable with the deliberately minimal environment doubles in
    # unit tests and by direct library callers.
    if doctree_and_composition is not None:
        sphinx_doctree, composition = doctree_and_composition
    else:
        get_doctree = getattr(env, "get_doctree", None)
        if callable(get_doctree):
            sphinx_doctree = get_doctree(docname)
            composition = CompositionIndex(
                sphinx_doctree,
                doc.path,
                pathlib.Path(env.srcdir),
                root_transformed=_source_was_transformed(env, docname),
            )
        else:
            sphinx_doctree, composition = doc.doctree, doc.composition
    integrated_assets = _integrated_local_assets(env, docname, doc, sphinx_doctree)
    for text_node in sphinx_doctree.findall(docutils.nodes.Text):
        if _has_non_prose_ancestor(
            text_node, extra_types=(docutils.nodes.reference, pending_xref)
        ) or _is_inside_file_role(text_node):
            continue
        s = str(text_node)
        base_line = _node_line(text_node)
        owner_source = _node_source_path(text_node, doc.path)
        owner_node, owner_provenance = composition.located(text_node)
        occurrence = composition.occurrence(owner_provenance)
        order = composition.order_key(owner_provenance)
        for m in _RST_FILENAME_RE.finditer(s):
            spelling = m.group()
            if "/" in spelling:
                target_docname = _resolve_qualified_document(env, doc, owner_node.source, spelling)
                if target_docname is None or target_docname == docname:
                    continue
                candidates = [target_docname]
            else:
                name = spelling.removesuffix(".rst")
                candidates = sorted(c for c in by_basename.get(name, ()) if c != docname)
                if not candidates or len(candidates) > _MAX_BARE_FILENAME_CANDIDATES:
                    continue
            exact_line = _helpers._inline_source_line(text_node, m.start())
            lineno = base_line + s[: m.start()].count("\n") if exact_line is None else exact_line
            targets = ", ".join(repr(c) for c in candidates)
            findings.append(
                (
                    Finding(
                        lineno,
                        Severity.WARNING,
                        f"{spelling} mentioned as plain text — did you mean a "
                        f":doc:/:ref: cross-reference? possible target(s): {targets}",
                        source=_finding_source(owner_source, doc),
                        code=FindingCode.REFERENCE_BARE_FILENAME,
                        location_exact=exact_line is not None,
                        order=order,
                    ),
                    occurrence,
                )
            )
        for match in _LOCAL_ASSET_RE.finditer(s):
            target = match.group("path")
            asset = _resolve_local_asset(env, doc, owner_source, target)
            if asset is None or asset in integrated_assets:
                continue
            exact_line = _helpers._inline_source_line(text_node, match.start())
            lineno = base_line + s[: match.start()].count("\n") if exact_line is None else exact_line
            # asset is already resolved (by _resolve_local_asset) — same
            # disjoint-project-root fallback as _finding_source, just for
            # the asset's own path rather than its owning source's.
            relative_target = _relative_to_root(asset, doc.project_root)
            resolved_target = str(relative_target) if relative_target is not None else str(asset)
            findings.append(
                (
                    Finding(
                        lineno,
                        Severity.WARNING,
                        f"{target} names a real local asset but is mentioned as plain text — "
                        "use :download:, include/literalinclude, image/figure, or :file: when "
                        f"reader access is intentionally unnecessary; resolved target: {resolved_target!r}",
                        source=_finding_source(owner_source, doc),
                        code=FindingCode.REFERENCE_PLAIN_LOCAL_ASSET,
                        location_exact=exact_line is not None,
                        order=order,
                    ),
                    occurrence,
                )
            )
    return _helpers._collapse_include_repeats(findings)


def find_code_blocks(
    env: sphinx.environment.BuildEnvironment,
    docname: str,
    lines: list[str] | None = None,
    document: Document | None = None,
    *,
    doctree: docutils.nodes.document | None = None,
    composition: CompositionIndex | None = None,
) -> list[CodeBlockEntry]:
    """Return every real code-block in document *docname*, in document order.

    Requires a genuine Sphinx environment (see _build_sphinx_env). Under
    Sphinx's own CodeBlock directive, every recognized code-block carries a
    "language" attribute — set to the explicit argument, or to the
    project's highlight_language when none is given — which is what this
    keys on. A plain "::" literal block or ".. parsed-literal::" never gets
    this attribute, and a ".. code-block::" merely quoted as example text
    inside another literal block never produces its own node at all
    (Sphinx never re-parses literal content), so both are correctly
    excluded without any text-based heuristic.

    lineno is the directive's own line, which Sphinx sets explicitly via
    set_source_info() during parsing — reliable and stable, unlike bare
    docutils' fuzzy (and sometimes None) .line for the same node kind.
    """
    doc = env.get_doctree(docname) if doctree is None else doctree
    root_path = pathlib.Path(env.doc2path(docname))
    owner = _resolve_document(root_path, document)
    if composition is None:
        composition = CompositionIndex(
            doc,
            root_path,
            pathlib.Path(env.srcdir),
            root_transformed=_source_was_transformed(env, docname),
        )
    entries: list[CodeBlockEntry] = []
    for node in doc.findall(docutils.nodes.literal_block):
        lang = node.get("language")
        if lang is None:
            continue
        depth = _block_depth(node)
        logical_line = node.line if isinstance(node.line, int) else 0
        provenance = composition.provenance(node)
        lineno = composition.physical_line(node, logical_line)
        source_lines = _composition_source_lines(composition, provenance, owner)
        if provenance is None and lines is not None:
            source_lines = lines
        should_compute_end = lines is not None or provenance is not None
        end = _indented_extent(source_lines, lineno) if should_compute_end and source_lines and lineno else 0
        preview = _outline_preview(node.astext())
        entries.append(CodeBlockEntry(lineno, depth, lang, preview, end, provenance))
    return entries


def _findings_from_sphinx_output(
    raw_output: str,
    files: list[pathlib.Path],
    project_root: pathlib.Path | None = None,
) -> list[Finding]:
    """Parse sphinx-build-style 'path:line: LEVEL: msg' console lines into
    Findings, filtered to *files*.

    Shared by run_sphinx (Phase 3's separate sphinx-build subprocess) and
    _build_sphinx_env's caller (Phase 2's in-process build) — same console-
    output shape either way, and Phase 2's own warnings need the identical
    treatment: found by direct reproduction (2026-07-20) that Phase 2's
    build captured its warnings into an io.StringIO() nothing read, and
    since it shares --build-dir with Phase 3, the doctree it wrote was
    already fresh by the time Phase 3's separate sphinx-build ran — Sphinx's
    own incremental logic skipped re-parsing, so a real structural ERROR
    (confirmed: 'Inconsistent title style: skip from level 2 to 4') was
    lost between the two phases, never surfacing in either one.
    """
    root = _helpers.PROJECT_ROOT if project_root is None else project_root
    explicit = {f.resolve() for f in files}
    findings: list[Finding] = []
    for raw in _ANSI_ESCAPE_RE.sub("", raw_output).splitlines():
        m = _WARNING_RE.match(raw)
        if m:
            p = pathlib.Path(m.group("path")).resolve()
            if p in explicit:
                rel = _relative_to_root(p, root) or p
                line = m.group("line")
                message = m.group("msg")
                findings.append(
                    Finding(
                        lineno=int(line) if line is not None else 0,
                        severity=Severity(m.group("level")),
                        text=f"{rel}: {message}",
                        code=_helpers._title_message_code(message) or FindingCode.SPHINX_DIAGNOSTIC,
                        sphinx=SphinxSource(p, message),
                    )
                )
    return findings


def _is_proven_title_restatement(
    finding: Finding,
    resolved: dict[pathlib.Path, ResolvedTitleDiagnostics],
) -> bool:
    """Return whether Sphinx merely restated a title defect fix resolves.

    Fail-closed: only a Sphinx diagnostic whose physical file, rule code, and
    line match a title diagnostic proven to disappear after fixing that file
    qualifies (see _formatting._fix_resolved_title_diagnostics).  Anything
    else — another file, another code, an unlocated diagnostic, or no proof
    for this file — stays visible and keeps its effect on exit status.
    """
    origin = finding.sphinx
    if origin is None or origin.path is None:
        return False
    return any(
        code == finding.code and start <= finding.lineno <= end
        for (start, end), code in resolved.get(origin.path, frozenset())
    )


# Matches Sphinx's own two broken-:doc:-target message shapes — note
# "unknown document:" has a colon before the quote, "nonexisting document"
# does not (confirmed by direct probe, 2026-07-22: `sphinx-build` on a typo'd
# `:doc:` role emits "unknown document: 'x' [ref.doc]"; a typo'd toctree
# entry emits "toctree contains reference to nonexisting document 'x'
# [toc.not_readable]" — same target, differently worded).
_BROKEN_DOC_REF_RE = re.compile(r"(?:unknown document: |nonexisting document )'([^']+)'")


_BROKEN_LABEL_REF_RE = re.compile(r"undefined label: '([^']+)'")


def _did_you_mean(target: str, candidates: Iterable[str]) -> str | None:
    """Return a ' — did you mean: ...?' suffix for the closest candidates
    to *target*, or None if nothing is close enough to be worth suggesting."""
    matches = difflib.get_close_matches(target, list(candidates), n=3, cutoff=0.6)
    if not matches:
        return None
    return f" — did you mean: {', '.join(repr(m) for m in matches)}?"


def _pending_autosectionlabel(
    target: str,
    env: sphinx.environment.BuildEnvironment,
    pending_titles: Iterable[PendingTitle],
) -> PendingTitle | None:
    """Return the unique pending title proven to generate *target*.

    Mirror sphinx.ext.autosectionlabel's extension, prefix and maximum-depth
    predicates exactly. A missing or malformed setting, an unreachable file,
    or more than one matching title is not a proof and yields no annotation.
    """
    extensions = getattr(env._app, "extensions", {})
    if not isinstance(extensions, dict) or "sphinx.ext.autosectionlabel" not in extensions:
        return None
    prefix = getattr(env.config, "autosectionlabel_prefix_document", None)
    maxdepth = getattr(env.config, "autosectionlabel_maxdepth", None)
    if not isinstance(prefix, bool) or (
        maxdepth is not None and (not isinstance(maxdepth, int) or isinstance(maxdepth, bool))
    ):
        return None

    matches: list[PendingTitle] = []
    for pending in pending_titles:
        node_depth = pending.depth - 1
        if maxdepth and node_depth >= maxdepth:
            continue
        docname = _docname_for(env, pending.path)
        if docname is None:
            continue
        raw_name = f"{docname}:{pending.title}" if prefix else pending.title
        if docutils.nodes.fully_normalize_name(raw_name) == target:
            matches.append(pending)
    return matches[0] if len(matches) == 1 else None


def _attach_did_you_mean(
    finding: Finding,
    env: sphinx.environment.BuildEnvironment,
    pending_titles: Iterable[PendingTitle] = (),
) -> Finding:
    """Append a 'did you mean' suggestion to a broken-:doc:/:ref: finding,
    using the SAME live Sphinx environment Phase 2 already built for this
    run (env.found_docs, env.domaindata['std']['anonlabels']) — never
    objects.inv, which needs a completed HTML build and holds less than the
    env already in hand.  Findings that aren't a broken :doc:/:ref: (or
    whose target has no close candidate) pass through unchanged.  Closes
    the guess-and-wait loop the contract otherwise leaves to a human/AI on a
    broken cross-reference (Max, 2026-07-22, item 2 of the priority list).
    """
    m = _BROKEN_DOC_REF_RE.search(finding.text)
    if m:
        suggestion = _did_you_mean(m.group(1), env.found_docs)
        if suggestion:
            return dataclasses.replace(finding, text=finding.text + suggestion)
        return finding
    m = _BROKEN_LABEL_REF_RE.search(finding.text)
    if m:
        target = m.group(1)
        anonlabels = env.domaindata.get("std", {}).get("anonlabels", {})
        pending = _pending_autosectionlabel(target, env, pending_titles)
        candidates = list(anonlabels)
        annotation = ""
        if pending is not None:
            candidates.insert(0, target)
            annotation = (
                f" — target {pending.title!r} at {pending.source}:{pending.lineno} has a pending "
                "fixable adornment — rerun after fix"
            )
        suggestion = _did_you_mean(target, dict.fromkeys(candidates))
        if suggestion:
            return dataclasses.replace(finding, text=finding.text + annotation + suggestion)
        if annotation:
            return dataclasses.replace(finding, text=finding.text + annotation)
        return finding
    return finding


def run_sphinx(
    files: list[pathlib.Path],
    build_dir: pathlib.Path,
    sphinx_src: pathlib.Path,
    project_root: pathlib.Path | None = None,
) -> list[Finding]:
    """Run sphinx-build; return ERROR/WARNING findings for the checked files."""
    CALL_COUNTS["run_sphinx"] += 1
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "sphinx",
            "--builder",
            "html",
            str(sphinx_src),
            str(build_dir),
            *(str(path) for path in files),
        ],
        capture_output=True,
        text=True,
    )
    findings = _findings_from_sphinx_output(result.stdout + result.stderr, files, project_root)
    if result.returncode != 0 and not any(finding.severity == Severity.ERROR for finding in findings):
        text = (
            f"sphinx-build exited {result.returncode} "
            "(failure may be outside the checked files — run without file filter)"
        )
        findings.append(
            Finding(
                lineno=0,
                severity=Severity.ERROR,
                text=text,
                code=FindingCode.SPHINX_BUILD_FAILED,
                sphinx=SphinxSource(None, text),
            )
        )
    return findings
