.. Copyright (C) 2026 Maxime P. DEMENTYEV
.. SPDX-License-Identifier: GPL-3.0-only
.. Detailed operational guide and CLI contract — check_rst project

###########
check_rst
###########

.. contents:: Contents
   :depth: 3
   :local:

``check_rst`` is a **deterministic front end** for reStructuredText and
Sphinx documentation.  It performs the symbolic processing that language
models are structurally weak at, and exposes verified document structure
for reading and editing.  Viewed as a CLI utility it is a linter — the
least interesting way to view it; for an AI assistant working in this
repository it is a **delegation contract**, and this page explains that
contract: what to delegate, how, and why.

Concretely, it is a four-phase checker and fixer: byte hygiene
(Phase 0), RST formatting rules (Phase 1), Sphinx-aware structure
resolution (Phase 2), and a real ``sphinx-build`` integrity check
(Phase 3).  Automatic configuration treats the current working directory
as the project root; ``--config FILE`` selects a project explicitly from
any directory, and ``--no-config`` skips configuration entirely.  Both, like
``--sphinx-src``/``--build-dir``, are global options given before the verb
(``check_rst --config FILE check file.rst``, git-style, not
``check_rst check --config FILE file.rst``).  Install the console entry
point once, then invoke ``check_rst`` from the documentation project being
checked.

**************************
Supported source formats
**************************

The governing principle is format-agnostic: deterministic software should
own exact source geometry and parser-verifiable transformations.  The current
executable is deliberately format-specific.  It natively accepts ``.rst``
files and understands Sphinx projects when verified mode is enabled.
Explicit non-RST paths, including ``.md``, are ignored with a clear
``no .rst files in the list — nothing to do`` result; they are not parsed as
RST and are never rewritten.  An existing directory is a scope request, not a
non-RST file: without ``--recursive`` it is refused instead of being silently
dropped, including when another operand is a valid RST file.

Markdown can still use the documented Pandoc bridge: convert it to temporary
RST, then run ``check_rst check --skip-fixable converted.rst``.  That is an
analysis path, not a Markdown editing path.  Findings identify converted-RST
lines, source mapping is not preserved, and round-trip changes can be lossy.
Native Markdown analysis remains deferred because the bridge already proves
the semantic checks are useful without pretending the RST fixer can safely
edit another format.

``check_rst --help`` is deliberately concise: each flag's line names one
action and its result in a single clause, using the same notions, actions,
roles, and terms as this page and :doc:`rules` — a reminder for someone who
already knows the shape, not the explanation itself.  That explanation
lives here and in :doc:`rules`, once, so independent copies cannot drift:
read this page for the mechanics, :doc:`rules` for why a WARNING stays a
human judgment call, and ``--help`` only to recall an exact command, flag, or
default.  The help output gives an actionable canonical URL for installed
users and identifies the copyright holder and GPL-3.0-only license;
``--version`` repeats that release identity.  Concise manual pages provide the
same retrieval path for systems that install them, without embedding the
entire guide in terminal output.

.. important::

   If you read nothing else: writing, declare a new section with a
   9-character check_rst title placeholder (check_rst's own convention) in
   the style of its sibling titles — in this project's convention, the same
   line above and below the title — then run
   ``check_rst check --skip-fixable`` (review non-fixable findings) → ``check_rst fix
   --fast`` (bare form when the whole dirty RST set is yours) →
   ``check_rst check`` (confirm clean).  In a shared dirty worktree, add the
   same ``--git-scope path/to/owned.rst`` allowlist to all three commands.
   Reading, run ``check_rst context <entry> <file>`` for a known entry, or
   ``check_rst outline <file>`` otherwise, before editing; having read the
   file earlier changes nothing.  Everything below is why those two habits
   are enough.

*******************
Documentation set
*******************

This page is the operational entry point.  Read the narrower companion
whose subject matches the task instead of loading implementation history
and the roadmap on every use:

* :doc:`example` — one complete check/fix/analyse demonstration;
* :doc:`knowledge-base` — checking an agent-maintained knowledge base;
* :doc:`rules` — why semantic WARNINGs remain human decisions;
* :doc:`development` — the feedback loop and evidence from real use;
* :doc:`roadmap` — open, completed, deferred, and declined ideas;
* :doc:`integration` — installation, documentation layers, tests, and
  history;
* :doc:`man/index` — concise command and concept manual pages generated by
  Sphinx.

***********************************************
The contract: delegate syntax, keep semantics
***********************************************

An LLM processes text as tokens, not characters.  Exact character
counting is therefore statistically plausible rather than reliable — and
Journal, the multilingual notes corpus check_rst was extracted from (see
:doc:`integration`), contains many Cyrillic titles, where tokenization is even
less related to character count (``Конфигурация`` is a handful of tokens
whose boundaries say nothing about its 12 characters).  Display-width
rules (CJK counts 2 columns, combining accents 0) make hand-computation
worse still.  Asking an LLM to produce an adornment of exactly
``column_width(title) + 2`` is asking it to reconstruct information its
internal representation never held.

The task split follows directly:

.. list-table:: Who does what
   :header-rows: 1

   * - Task
     - Owner
   * - Choosing document structure, wording, section nesting
     - AI (semantic)
   * - Judging whether a bold line is really a heading
     - AI (semantic)
   * - Choosing which inline role survives when RST cannot nest two roles
     - AI (semantic)
   * - Synthesizing notes into summary or aggregation pages
     - AI (semantic)
   * - Computing adornment widths, characters, and required title separators
     - ``check_rst fix`` (deterministic)
   * - Normalizing leading, repeated separator, and terminal blank lines
     - ``check_rst fix --normalize-blank-lines`` (opt-in, parser-verified)
   * - Collapsing repeated spaces in visible section-title text
     - ``check_rst fix --collapse-title-spaces`` (opt-in, permitted delta)
   * - Enforcing single-space style in eligible paragraph text
     - ``check_rst fix --single-space-prose`` (opt-in, permitted delta)
   * - Converting an aligned grid/simple table to list-table syntax
     - ``check_rst list-table`` (opt-in, whole-file canonical-tree equality)
   * - Tracking the 32-character adornment hierarchy
     - ``check_rst hierarchy`` (deterministic)
   * - Line endings, BOM, byte hygiene
     - ``check_rst fix`` (deterministic)
   * - Detecting inline markup silently trapped inside another inline role
     - ``check_rst`` (deterministic)
   * - Recovering a file's section tree and code-block inventory
     - ``check_rst outline`` (deterministic)
   * - Verifying ``:doc:``/``:ref:`` cross-references actually resolve
     - ``check_rst`` Phase 3 (deterministic)

The pipeline is the one compilers have used for decades: the AI emits
*semantic intent*, the tool materializes *valid source*.  A probabilistic
stage followed by a deterministic stage is strictly more robust than two
probabilistic stages — the second stage no longer compounds uncertainty.

The principle behind the whole project, stated once in full: **the goal
is not to make the AI better at reStructuredText — it is to stop
requiring the AI to perform work that deterministic software can perform
perfectly.**  Both halves of the contract follow from it: the writing
workflow delegates syntax generation, the reading workflow delegates
structure recovery.  Nothing in the principle is specific to RST — it
extends to any format whose syntax is low-entropy but character-exact.

**********************************************************
Writing RST: declare intent, let the tool materialize it
**********************************************************

==================================
Title styles: character and form
==================================

reStructuredText has no fixed list of heading levels.  A title's *style* is
its adornment character together with its form, underline only or overline
and underline: "Underline-only adornment styles are distinct from
overline-and-underline styles that use the same character"
(`reStructuredText Markup Specification, "Sections"
<https://docutils.sourceforge.io/docs/ref/rst/restructuredtext.html#sections>`__).
Docutils ranks styles in the order it first encounters them: the first style
is level 1, the next new style level 2, and so on.  A newly encountered style
always receives the next rank, so a title in a new style is not simply "one
level deeper".  When that rank is more than one level below the title's
position, Docutils reports ``Inconsistent title style: skip from level N to
M`` and creates no section at all; the title and its text fold into the
section above.

For example, a page whose titles first use ``#``, ``*``, ``=`` and ``-``, all
with an overline, has four styles.  An underline-only ``*`` title written later
inside a level-3 section is a fifth style: its rank is 5, two levels below its
position, so the section is lost.  Written with the overline, as its ``*``
siblings are, it is a level-2 section.

The same character in two forms is therefore two styles, and that can be
deliberate, valid reStructuredText.  A common style in the Docutils and Sphinx
documentation overlines the page title with ``=`` and underlines its sections
with ``=`` only: two distinct styles, ranks 1 and 2.  Before 0.7.2, check_rst
collapsed such a pair into one style and restructured those documents; that
damage was check_rst's, not Docutils behaviour.  check_rst now refuses a
document that uses one character in both forms, because the source cannot say
which reading its author meant (see `Refused fixes`_).

Choosing the document title is a separate, later step.  After parsing,
Docutils' DocTitle transform promotes a single top-level section at the start
of the document to the document title
(`reStructuredText Primer, "Document Title / Subtitle"
<https://docutils.sourceforge.io/docs/user/rst/quickstart.html#document-title-subtitle>`__),
which is why a page title uses a style of its own.  Style discovery decides the
ranks; the promotion only lifts that one section's title into the document.

check_rst models the same distinction.  Docutils keys an underline-only style
by its character and an overlined one by the pair of overline and underline
characters, which must be identical ("Title overline & underline mismatch"
otherwise); check_rst normalizes both to the character plus whether an
overline is present.  The key is equivalent; the representation is
check_rst's own.  ``outline`` and ``context`` show each title's style as a
token, the character followed by ``o`` (overline and underline) or ``u``
(underline only), such as ``*o`` or ``*u``, and a bare ``n`` when the source
does not prove the style.  The parser implementation is ``check_subsection``
and the two ``style =`` assignments in ``docutils/parsers/rst/states.py``,
pinned to the supported release rather than a moving branch:

* Docutils 0.23, tag ``docutils-0.23``, revision r10339:
  `states.py <https://sourceforge.net/p/docutils/code/10339/tree/tags/docutils-0.23/docutils/parsers/rst/states.py>`__,
  lines 431, 2919 and 3157.

==========================
The placeholder workflow
==========================

A *check_rst title placeholder* is an authoring convention of check_rst, not a
reStructuredText, Docutils or Sphinx term.  It is a title written with
adornment lines of a fixed nine-character length; it declares the title's
intended style while ``fix`` computes its geometry.
Never write finished adornments.  Declare that a section exists and let
``fix`` compute everything else::

    *********
    Sensors
    *********

Those two 9-character lines are not finished syntax — they are metadata
meaning "a new section starts here, at this level".  ``check_rst fix``
turns them into a correct overline and underline, exactly two columns wider
than the title's display width.  Nine characters is the convention because it
needs no counting and the tool needs at least 4 to recognize an adornment
attempt at all.  A title longer than the lines draws a "Title overline too
short" warning from Docutils until ``fix`` runs; ``--skip-fixable`` suppresses
it as a proven restatement of the fixable geometry.

The split of responsibility is precise: the *length* is always the tool's
job, but the *character and form* are your declaration of which level the
section belongs to.  Write the placeholder exactly like the sibling titles at
the target level: ``outline`` shows each sibling's style token, ``*o`` for an
overline and underline, ``*u`` for an underline only.

* when they have an overline, as this project's convention requires, write
  the same line above and below the title;
* when they have only an underline, as in a page that has not been
  normalized yet, write only the underline.

For a genuinely new depth, use the next free section character that
``outline`` reports.  Leave a blank line before and after the placeholder: an
overline written directly under a text line is also that line's underline.

Never use one character both with and without an overline in a file.  The
two forms are two styles (see `Title styles: character and form`_), so a
title in the other form gets the next free rank instead of its siblings'
level, and where that rank is illegal it is no section at all; ``fix``
refuses such a file rather than guess (see `Refused fixes`_).
Earlier versions of this guide recommended an underline-only placeholder
even below overlined siblings.  That form is exactly this ambiguity:
check_rst 0.7.1 resolved it by nesting the new section one or two levels too
deep, and later versions refuse it.

``fix`` remaps characters only when the document's first-appearance order
deviates from the project ranking; it cannot read your mind about intended
depth — that is the semantic half of the contract, and it stays yours.

When creating a whole new multi-level file, you may write every title with
an underline only, choosing characters in the order the levels first appear
(``#`` for the page title, then ``*``, ``=``, ``-``, ``^``, ``"``): with no
overlined title yet, no character appears in both forms.  The lengths never
matter.  :doc:`example` shows such a draft before ``fix`` ever touched it.

==============================================
Source verbosity buys geometry and retrieval
==============================================

RST itself permits underline-only section titles.  This project deliberately
requires both an overline and an underline, exactly two display columns wider
than the title.  That convention is not source-compact: it consumes more
characters and lines than an ATX Markdown heading, and changing a title makes
the old adornment widths stale.  The placeholder workflow exists so the
creator declares semantic structure without manually paying that measurement
cost.

The extra geometry is intentional.  A cold human reader can find section
boundaries and hierarchy while scanning source before reading the prose.  A
fresh-context AI can ask the parsed model for a named section, its verified
range, and its surroundings.  Automation receives an actual section node
instead of typography whose structural meaning must be guessed.  The project
accepts a larger byte count where it buys those repeated human, AI, and
automation benefits.

.. list-table::
   :header-rows: 1
   :widths: 24 35 41

   * - Measure
     - Informal bold or compact markup
     - Real project-style RST section
   * - Source compactness
     - Fewer characters, separators, and blank lines
     - More physical markup; geometry delegated to ``fix``
   * - Human scanning
     - Dense source with a weak inline cue
     - Strong, pre-attentive boundaries and visible hierarchy
   * - AI retrieval
     - Often requires a full read or lexical search
     - Named outline entry, selector, range, and targeted context
   * - Automation
     - Emphasis may have no structural meaning
     - Explicit doctree node and stable section identity

This is a lifecycle compactness trade: spend source lines once when doing so
prevents repeated full reads, fuzzy searches, and ambiguous edits later.  It
does not justify heading inflation.  Short co-equal legend, checklist,
classification, and chronological-register entries remain more honestly
represented as lists; decorative emphasis should become prose.  The
role/instance/context gate and the ``promote``/``retain``/``rewrite``
dispositions are specified in :doc:`rules`.

Markdown still wins the local syntax comparison: a real Markdown heading is
compact, visually recognizable, and easy to search.  When Markdown is the
primary source, promote an independently meaningful bold opener to a real
Markdown heading upstream; Pandoc is the bridge that lets ``check_rst``
audit that structure, not a reason to replace Markdown with RST.

Section titles also help orient ordinary patches because distinctive nearby
heading lines are recognizable context, while ``check_rst`` provides the
stronger guarantees: verified ranges and selectors, plus zero-context hunk
ownership in ``compare``.  Do not claim that Git currently puts RST
titles into hunk headers automatically: this repository has no RST diff
driver configured in ``.gitattributes``.  A future driver could make titles
formal hunk anchors, but that would be a separate integration enhancement,
not a present ``check_rst`` feature.

==========================================================
The same principle applies to numbered lists: use ``#.``
==========================================================

The identical reasoning, a different construct: never hand-write
``10.``, ``11.`` on a growing enumerated list.  Use ``#.`` (RST's own
auto-numbering marker) for every item instead, and let docutils
compute the actual digits — the same "declare intent, the tool
materializes syntax" split as the placeholder workflow above, just
applied to sequence numbers instead of adornment lengths.

Found live in :doc:`roadmap` (2026-07-26): its "Agreed
direction" register had grown to an explicitly-numbered 11-item list — ``1.``
through ``11.``, each digit hand-typed — the exact failure mode the
placeholder workflow exists to prevent, just for counting instead of
measuring.  Adding a 12th item means correctly knowing 11 items
already exist; inserting one in the middle means correctly
renumbering every item after it by hand — precise sequential counting
is exactly the class of task an AI performs unreliably, whether the
thing being counted is characters in a title or items in a list.
``#.`` sidesteps both failure modes at once: the count is never
tracked by hand, and an insertion anywhere never requires touching
any other line.

To differentiate a nested list from its parent visually, use a
DIFFERENT numbering style per level, not per item: ``#.`` alone always
renders arabic (confirmed by direct probe — it carries no memory of a
different style, so a ``#.``-only list can never render as
``a.``/``b.``/``c.``), but writing one real, explicit marker on a
nested list's FIRST item establishes that level's own style, and every
item after it can go straight back to ``#.``, auto-continuing
correctly in that same style — confirmed by direct probe::

    #. first
    #. second

       a. explicit — establishes THIS list as loweralpha
       #. auto-continues as 'b.'
       #. auto-continues as 'c.'

    #. third

Exactly one hand-typed marker per nesting level (never one per item)
is the actual floor: the parent needs none at all (``#.`` alone
already defaults to arabic), and each deeper level needs only its own
first item to declare a style — ``a.`` for lowercase-alpha, ``A.`` for
uppercase, ``i.`` / ``I.`` for roman.  This is exactly how the roadmap's
"Reference intelligence" sub-list is written.

=============================================
The same principle scales to whole subtrees
=============================================

The placeholder workflow is the smallest case of a larger fact: the
hierarchy fixer (``check_hierarchy``; "Hierarchy" in "What ``fix``
computes for you" below) remaps character-to-depth over an
*already-valid* section tree — every heading's true depth, as docutils
infers it from first-appearance order — one document at a time.  It
never discovers that tree; it relabels one that already exists.  That
single fact is what makes every operation below just a text splice
followed by one ``fix`` call, and it is also exactly what the
silent-failure mode in :doc:`rules` ("A relocated subtree's old
character can silently land it at the wrong depth") exploits: a splice
can hand the fixer a tree that is internally consistent but not the one
the author intended, and the fixer has no way to tell the difference.

The one precondition every operation below shares: each side of a
splice must independently pass its own hierarchy check (0 ERRORs, run
standalone) *before* the splice, not after.  ``fix`` guarantees a
clean *remap* of an already-valid tree; it makes no claim about
*discovering or repairing* one, so a source that was never valid on its
own stays invalid — merely relabeled — once spliced into something
bigger.

---------------------------------------------------------------------------
Extract (hoist, lift out — not *promote*) a subtree into its own document
---------------------------------------------------------------------------

Splitting an oversized page into several: cut a whole section — title
plus everything nested under it — out of the source document and paste
it, characters unchanged, as the entirety of a new file.  Run
``check_rst fix`` on the new file alone.  Its former section title
becomes the new document's own level-1 title; every descendant's
character shifts up to match, because first-appearance order in the new
file starts completely fresh — there is nothing else in it to collide
with.

Deliberately not called *promote*: this project already uses that word
for a different, adjacent operation — turning a bold pseudo-heading
into a real section (:doc:`rules`, "Bold pseudo-headings create their
own outline failure").  Both operations raise a passage's structural
status, but one changes an author's *typesetting choice* into a real
heading, and this one changes an *already-real* heading's document —
reusing the word across both would make either sense ambiguous on its
own. *Hoist* and *lift out* are offered as synonyms precisely so a
search for either still lands here even though this page settles on
*extract*.

Real example (a downstream project, 2026-08-06): a 3655-line
``coding-standards.rst`` — nearly double the next-largest page in its
own documentation set — split into six per-topic files of roughly
330-1000 lines each, one ``fix`` call per file, no manual adornment
work at all.

--------------------------------------------------------------------------
Wrap (group, nest under a new parent — not *merge*) two or more siblings
--------------------------------------------------------------------------

Two sections that are currently peers at the same depth, both wanted
under one new shared parent: write a placeholder title *above* both of
them, at one level shallower, and run ``fix`` once over the combined
result.  The siblings' own characters do not need to change — they
were already correct for their depth relative to a parent one level up
from them; only the new wrapper title (the placeholder) needs fixing.
Safe with no precondition beyond the usual one, because both siblings
already share one consistent character history: they descended from the
same already-normalized document, so nothing about the wrap introduces
a character that document has not already assigned a single, consistent
depth.

Deliberately not called *merge*: this project already uses that word
for Git merge conflicts (see "History protection" below, and
``.check_rst.toml``'s own unresolved-merge rejection) — a completely
unrelated sense that a reader searching this guide for either meaning
would otherwise collide with. *Group* and *nest under a new parent* are
offered as synonyms for the same reason as *extract*/*hoist* above.

Real example (the same downstream-project split, 2026-08-06): two
former same-level sections, one covering a base reactive library and one
covering its own list/object extension, wrapped under one new shared
title — because the two were never independently meaningful; the
extension's own patterns read as unmotivated without the base library's
primitives explained first.

-----------------------------------------------------------------
Insert a subtree into an *existing*, already-populated document
-----------------------------------------------------------------

The operation this guide has not yet had a real worked case for
(illustrative only — flagged as such rather than invented evidence, the
same honesty standard :doc:`roadmap` holds itself to for
unconfirmed items): take a subtree — anything from one section to a
whole small standalone document — and land it at a specific target
depth *inside* a bigger host document that already has its own
established characters.

Physical position in the pasted-together result is what determines the
target depth (first-appearance order is a whole-file computation, run
once after the splice, never per-fragment) — but the subtree's *own old
characters* were assigned relative to a document that no longer exists
after the splice, and reusing one of the host's already-established
characters at a different true depth is exactly the risk :doc:`rules`
describes. The reliable recipe: before pasting, rewrite the incoming
subtree's headings as placeholders that declare their levels in the host
(title text kept, old adornments erased) — the same placeholder this page
opened with, using the host's character and form for each level where a
heading lands, or a character the host does not use yet for a level it does
not have.  Then nothing about the pasted content can collide with anything
the host already owns. Paste that neutralized form at the intended
position, then run ``fix`` once on the combined file; the fixer has nothing
left to misinterpret, only fresh titles to size correctly for wherever they
physically landed.

================================================
Titles should carry information, not structure
================================================

The tool cannot check this — it is entirely semantic, not a WARNING
candidate — but it belongs stated explicitly rather than assumed
obvious, the same way bold-as-heading is called out in
:doc:`rules` rather than left implicit (Max, 2026-07-24): a
section title should say what is
*in* the section, not merely that a section exists.  ``Rationale``
tells a reader nothing a bare heading marker didn't already say;
``Rationale about determinism in production`` does.  A child section
does not need to repeat context its parent already established — the
parent's own title already scopes it — so the added specificity is
about the child's *own* content, not a restatement of the whole path
to it.  This is the AI's half of the contract (deciding what a section
is about), not the tool's; there is no deterministic test for "is this
title specific enough."

=====================
The three-step loop
=====================

Within a configured Git project::

    check_rst check --skip-fixable   # 1. review non-fixable findings
    check_rst fix --fast             # 2. bare form only — mutate without validation phases
    check_rst check                  # 3. confirm clean

When unrelated or user-owned RST changes share the worktree, preserve the
same Git-diff protection while selecting only your file::

    check_rst check --skip-fixable --git-scope path/to/owned.rst
    check_rst fix --fast --git-scope path/to/owned.rst
    check_rst check --git-scope path/to/owned.rst

No long options: ``.check_rst.toml`` at the repo root declares
``sphinx-src`` and ``build-dir``, so both ``check`` commands already run
verified with Phase 3.  The intervening ``fix --fast`` uses the configured
Sphinx source for include discovery only.  See "Per-repo configuration"
below for the full contract.

Step 1 shows only what deterministic mutation cannot settle (see "What the
tool deliberately leaves to you").  This normally means WARNINGs, but a proven
invalid structure that needs an author's decision — such as two effective page
titles — is a non-fixable ERROR and returns status 1.  The pass reports how many
auto-fixable findings were suppressed per file.  For a tracked Git selection,
it also counts those findings whose anchors fall outside the changed lines.
Use ``check_rst diff --fast`` with the same selection to preview the edits
before Step 2.

Step 1 hides a Sphinx title diagnostic only when it provably restates a
suppressed finding: docutils reproduces it on the same title, and it disappears
once the exact fix ``fix --fast`` would write is simulated.  A level skip that
survives the fix, any diagnostic that cannot be proven a restatement, and
unrelated Sphinx warnings remain visible and keep their effect on the exit
status.

Step 2 plans the complete selected set, applies every deterministic fix, and
stops without parsing or building.  Step 3 is the single full validation run
and verifies convergence — a clean pass is a machine-checked guarantee, not an
impression.  The fixed ``--build-dir`` keeps repeat runs cheap: Sphinx
recompiles only changed pages.

==================================================
Retained WARNINGs: recording a reviewed decision
==================================================

Step 1's semantic review gives every WARNING a disposition (see
:doc:`rules`); a ``retain`` decision is stored in a committed
``.check_rst-retained.toml`` beside the project's ``.check_rst.toml``, so a
reviewed WARNING stops looking unreviewed without touching the source —
adopted or generated files cannot carry inline annotations::

    version = 1

    [[retain]]
    path = "docs/rules.rst"
    code = "pseudo-heading.bold-opener"
    source-sha256 = "…"
    reason = "One item in a compact, co-equal register."

The identity is the project-relative owning source path (an included
fragment's own path), the rule ``code``, and ``source-sha256``, the SHA-256 of
the finding's whitespace-normalized source line.  ``check --format=json``
prints the ``code`` and ``source_sha256`` of every retainable WARNING, which
are the values to copy.  The line number is not identity, so edits elsewhere
keep the decision; neither is the message wording.  ``reason`` is mandatory.
``reviewer`` and ``date`` are optional metadata, never matched.

Only exactly located WARNINGs can be retained; an ERROR is never hidden.  A
retained WARNING leaves the text report but stays counted — a per-file
``↷ … retained WARNING(s)`` line and a summary total, each reason under
``--verbose`` — and stays in JSON with ``retained: {reason}``.  When a
whole-file check finds no WARNING for an entry, because the construct changed
or was removed, the entry is reported as a stale WARNING to update or delete; a
hunk-scoped run does not judge staleness.  Verbose reasons and stale warnings use
the sidecar's project-relative owning path.  Malformed entries fail loudly, and
``--no-config`` ignores the file like any project configuration.

===============================
What ``fix`` computes for you
===============================

* Byte hygiene: BOM removal, CRLF/CR and exotic line separators to LF,
  trailing whitespace on every source line (Unix LF policy, whole-file).
* Adornment geometry: display-width+2 lengths on both sides, overline
  synthesis for placeholder underlines, and insertion of a missing blank
  separator after a title block or between two title blocks.
* Hierarchy: remaps adornment styles so their established nesting depths
  match the project ranking — the check and the remap are the same
  computation, so a clean check guarantees ``fix`` changes nothing.  Every
  level's target style has an overline.  When a level's titles have only an
  underline, ``fix`` adds the overline to all of them at once, inside and
  outside the changed lines: Docutils treats a character with and without an
  overline as two styles, so an overline on one title alone would move that
  title to a level of its own.

Repeated blank separators are intentionally absent from that default list.
They need the separate, parser-verified operation below because an empty source
line can be literal content rather than disposable geometry.

===============
Refused fixes
===============

``fix`` never chooses between two readings of the same source.  When the
title model of a file is ambiguous, ``check`` reports a non-fixable ERROR, so
``--skip-fixable`` keeps it visible.  ``fix --fast`` and ``diff --fast`` print
``fix refused`` with the same explanation; full ``fix`` and ``diff`` report it
as that Phase 1 ERROR.  Every path exits 1.  No title or adornment line of that
file changes; byte hygiene still applies.  Resolve the ambiguity in the
source as the message says, then run ``fix`` again.

Choosing a reading would be unsafe because either choice can leave a clean
``check`` behind.  check_rst 0.7.1 chose the ordinary reStructuredText reading
in bare mode and silently nested new sections one or two levels too deep;
whole-file ``fix`` chose the other reading and flattened pages whose titles
used the two forms as real levels.  A refusal is visible, and it costs one
edit.

------------------------------
Short punctuation title text
------------------------------

Docutils treats a line of one to three copies of one punctuation character
as title text when a title underline immediately follows it.  Its Body state
first considers bullets, fields, option lists, doctest prompts, line blocks,
tables, explicit markup and anonymous targets; those constructs keep their
usual meaning.  A repeated line of four or more characters remains a possible
overline or transition, not title text, and repeated punctuation inside an
overlined block is not its title.

``check`` reports the underline-only and hierarchy findings for a short
punctuation title.  ``fix`` cannot safely add the normally required overline:
the overline would make Docutils stop treating the punctuation as a title and
would change later section depths.  Full and fast fixes therefore refuse every
structural change in that file, naming the title's line.  Rewrite a real title
so its source is not one repeated punctuation character; if the punctuation
was meant as prose or a divider, separate or mark it up so it is no longer in
the title-and-underline shape.

--------------------------------------------
One character with and without an overline
--------------------------------------------

The reStructuredText specification makes an underline-only title and an
overline-and-underline title with the same character two different styles, so
Docutils reads them as two levels.  check_rst's former placeholder convention
used an underline-only title to mean the level of the overlined titles with
that character.  The source cannot say which reading the author meant: a new
title, a new file, or a document changing its convention has no history to
consult, and the hierarchy remap would rewrite such titles outside the changed
lines too.  So ``fix`` refuses every document that uses one character in both
forms, whatever the scope of the edit (``hierarchy.ambiguous-style``).

``check`` reports each underline-only title of that character.  In bare or
``--git-scope`` mode it also reports an overlined title of that character
inside the changed lines, because the edit may be that title.  Each message
names a title of the other form.

To resolve it, decide which level each reported title belongs to:

* To put it at the level of the titles in the other form, write it in their
  form.  To join overlined titles, add a copy of the underline above the
  title; to join underline-only titles, delete the overline.
* To give it a level of its own, give that level another adornment character,
  for example the next free character that ``check_rst outline`` reports.
  Replace the character in the title's adornment lines; their length can
  stay.

Lengths never matter here: ``fix`` computes them once the document is
unambiguous.  For example, ``New`` below is underline-only ``*``, while
``First`` is overlined ``*``::

    *******
    First
    *******

    Text.

    New
    *********

To make ``New`` a sibling of ``First``, add the same line above it.  To make
it a subsection of ``First``, use another character, such as ``=``, for its
underline.

----------------------------------------
An adornment line shared by two titles
----------------------------------------

An adornment line can be both the underline of the text line above it and the
overline of a title block below it (``adornment.shared-line``)::

    Text.
    *********
    New section
    *********

Docutils reads it as an underline, so ``Text.`` would become a section title;
the title-block placeholder convention means it as the overline of ``New
section``.  If the line above is text, add a blank line before the overline.
If it is a title, give it its own underline and a blank line.

-----------------------------------------
A title directly after a non-blank line
-----------------------------------------

A title written directly after a non-blank line that is not a bullet item
(``adornment.unseparated-title``) has no proven reading.  After a field list
or a comment, Docutils reads it as a section title; after a paragraph line, it
reads paragraph text, and the section is lost.  The parser-free ``fix`` cannot
tell which, and the rest of the fix can depend on it, so the file is refused
whenever ``fix`` would otherwise change something.  The diagnostic names both
safe remedies::

   if it is a title, add a blank line before it (before its overline, if it has one); if it is text, mark the block as literal or break the title-like punctuation

A bullet item is the exception because an unindent ends it.  In this geometry,
an enumerated item followed by an unindented line is ordinary text to Docutils,
not proof that a new body construct begins.

For a real title, add the blank line.  For a diff, code, or console transcript,
mark the text as a literal block with ``::`` or ``.. code-block:: text``.  For a
single punctuation line meant as prose, break the title-like run; for example,
write ``\.....`` instead of ``.....``.

When nothing else would change, there is nothing to refuse, and ``fix``
leaves the file alone.  ``check`` still reports a title that Docutils reads
this way as a non-fixable ERROR, because ``fix`` cannot complete it, and a
lost title that Docutils reads as paragraph text as a WARNING.

=================================================
``hierarchy``: inspect the live character order
=================================================

``check_rst hierarchy`` prints every adornment character accepted by the
installed Docutils runtime in check_rst's ordering, distinguishing the six
preferred characters from the remaining valid fallbacks.  It is a runtime
capability query, not a description of any particular document.  Use
``outline --sections-only FILE`` for the document-specific mapping from
characters to established depths and for the first unused character.

Those two answers support different editing decisions.  To add a sibling at an
existing depth, copy the character that ``outline`` already reports for that
depth; a free character is wrong because it declares a new style.  Use a free
character only when deliberately establishing a previously unseen depth.  A
free character has no intrinsic level number: Docutils assigns its depth from
where that style first appears, so the legend's ``next free section char``
means "unassigned and preferred by check_rst", not "the character for depth
N".  Re-run ``outline`` after the edit to verify the resulting attachment and
depth instead of inferring either from the character alone.

=================================
Opt-in blank-line normalization
=================================

Use ``--normalize-blank-lines`` only with ordinary ``fix`` or ``diff``::

    check_rst diff --normalize-blank-lines path/to/document.rst
    check_rst fix --normalize-blank-lines path/to/document.rst

The operation considers leading empty lines before content and repeated
empty-line runs between content or at EOF, and changes a run only when the
complete docutils tree remains identical.  Interior runs retain one separator.
Terminal runs retain the single empty ``split`` element representing the
normal Unix final newline, so ``Text.\n\n\n`` becomes ``Text.\n`` rather than
losing termination.  It first
verifies the common all-runs candidate in one parse.  If a literal,
parsed-literal, raw, or other whitespace-preserving construct makes that
unsafe, each run is retried independently: safe block separators elsewhere in
the same document still collapse, while content-bearing runs remain byte for
byte.  A leading run is removed completely when a first non-empty document
line exists; an all-blank file remains unchanged because it has no first
element and therefore no useful leading-versus-trailing distinction.

This is an explicit whole-document source normalization for every selected
file, including files selected through ``--git-scope``.  Preview it when source
history matters.  The option is rejected with ``fix --fast`` and
``diff --fast``: their defining contract is that no RST parser runs, whereas
this operation's safety proof is the parse comparison itself.  Internal spaces
inside a title or paragraph remain editorial content and are never changed by
this option.

===============================
Opt-in editorial text spacing
===============================

Two separate modifiers expose two separate authoring decisions::

    check_rst diff --collapse-title-spaces path/to/document.rst
    check_rst fix --collapse-title-spaces path/to/document.rst
    check_rst diff --single-space-prose path/to/document.rst
    check_rst fix --single-space-prose path/to/document.rst

``--collapse-title-spaces`` changes visible text owned by section titles.
``--single-space-prose`` changes eligible visible text owned by paragraphs,
including ordinary emphasis, link labels, and list-item paragraphs.  The two
scopes are independent and may be requested together.  Title edits run before
the structural fixer so their adornment widths are recomputed in the same
plan.

These are editorial transformations, not parser-equivalent hygiene.  Only an
internal run of two or more ASCII U+0020 spaces between non-space characters
is replaced with one ASCII space.  Leading and trailing whitespace,
indentation, tabs, non-breaking or other Unicode spaces, and newlines are not
candidates.  Literal and inline-literal text, raw content, code, math, and
substitution payloads are protected.  RST syntax such as list-marker spacing
and aligned-table geometry is protected by the source scanner.  Ordinary
paragraph text inside a valid simple-table cell remains eligible; only the
cell's visible text changes, while borders and inter-column padding remain
byte-stable.  The semantic gate still proves the complete result.

The gate is a permitted-delta proof over complete before/after docutils trees.
It requires identical node shape, attributes, targets, and generated ids after
eligible title and paragraph Text values are canonicalized to one space, plus
an exact eligible Text-node run reduction for every accepted source edit.  The
common case is verified as one batch.  If syntax or protected content makes a
mixed batch unsafe, the candidates are bisected and retried from later source
offsets to earlier ones, so valid prose edits survive without shifting the
untried ranges.

The proof establishes *where* a change lands; it cannot establish the author's
stylistic intent.  For example, a paragraph timestamp such as ``Max  20 h 01``
is eligible prose and will become ``Max 20 h 01`` when the prose policy is
explicitly selected.  Established two-space sentence separators are also
common: evaluation found 466 such runs in the ``check_rst`` documentation
alone.  Across the Journal corpus, 13,227 internal repeated-space runs included
7,598 table-shaped and 4,050 indented occurrences, while only 22 runs were in
section titles.  Those facts are why the options are named,
separate, whole-document, and never part of default ``fix``.  Preview the
selected files and choose the style deliberately.

Like blank-line normalization, both modifiers require ordinary ``fix`` or
``diff`` and are rejected by parser-free ``fix --fast`` and ``diff --fast``.

=======================================================
History protection: bare mode and selective Git scope
=======================================================

Bare ``check_rst fix`` uses Git status to select the existing
changed/untracked ``.rst`` files, resolving status paths against Git's
worktree root even when invoked from a subdirectory.  Adornment geometry is
scoped to the same hunks as ``git diff -U0 HEAD``.  Two
document-level policies are deliberately wider: Phase 0 byte hygiene
(BOM/line-ending/control/trailing-whitespace normalization) is whole-file, and
hierarchy style remapping is whole-document because a heading style's
character and overline presence have no per-hunk meaning.  A heading rewritten
by that remap receives one complete canonical block in the same plan, including
its length and overline form; headings whose style is not remapped remain
outside the hunk-local geometry pass.

When Git selects files without operands, text reports from ``check``, ``fix``
and ``diff`` name selected files relative to the worktree root.  For example,
``sub/a.rst`` appears the same from the root and from ``sub/``.  This also
applies to reports in fast mode.  Explicit operands, including the
``--git-scope`` allowlist, are shown as supplied.  JSON paths and unified diff
headers retain their existing spelling, so a preview can contain a
worktree-relative report path and an absolute patch path for the same file.

For tracked files in bare mode or ``--git-scope``, ``check --skip-fixable``
prints an advisory if any suppressed fixable findings are anchored outside
the changed lines.  Several findings can share an anchor, and one finding
can lead to several physical edits.  The advisory appears in text output even
with ``--quiet``.  Untracked files and explicit whole-file inputs have no
changed-line comparison.

Hunks are root-file coordinates, so they never select an included fragment's
lines directly.  A scoped semantic finding from included content — a
pseudo-heading, mistyped directive, or nested inline markup — enters the run
when the root's include directive itself changed, and not otherwise.  A
fragment that is itself a selected input reports its own findings once, in its
own run, instead of again from every file that includes it.

Repository discovery, status, diff ranges, index membership, and merge
conflicts use ``pygit2`` rather than the Git CLI.  Since version 1.20,
``pygit2`` exposes non-UTF-8 Git paths through Python's surrogate-escape
representation, including the status and diff APIs used here.  ``check_rst``
checks that minimum version at startup even when installation metadata was
bypassed.  The installed command does not require a ``git`` executable.

That byte-preserving contract continues through human-readable output.  CLI
startup changes a strict UTF-8 stream to ``surrogateescape``, preserving raw
filename bytes in diff headers.  A strict non-UTF-8 stream uses
``backslashreplace`` so ordinary Unicode text remains printable.  A caller's
explicit non-strict policy remains untouched, including an explicitly selected
non-UTF-8 ``surrogateescape`` policy.  JSON is written as UTF-8 bytes
independently of the locale stream and represents an undecodable filename byte
through a reversible ``\uDC80``--``\uDCFF`` escape.

Every explicitly selected blank-line or editorial-spacing modifier is also a
whole-document policy.  Git scope limits which files may change; it does not
turn a document-wide style request into a hunk-local one.

Passing a filename (or ``--recursive``) makes adornment geometry
whole-file too — including pre-existing, deliberately non-standard
adornments in historical files that must not be renormalized, such as
Journal's archived ``calendar/`` notes.  Fix a specific file in full only when the user explicitly
confirms that file should be normalized.

``--git-scope`` is the safe exception to that explicit-file rule.  Its
positional files are an allowlist intersected with Git's
changed/untracked ``.rst`` set: unchanged names are ignored, files outside
the selected worktree are rejected before any write, and selected tracked
files keep bare mode's ``git diff -U0 HEAD`` adornment scope.  The same two
document-level exceptions still apply: byte hygiene and hierarchy-style remap
operate on the whole selected document.  Use this mode when the worktree
contains other RST edits that do not belong to the current task.

Selected paths share one changed-line diff for each worktree snapshot.
The tool reads patches only for paths whose changed ranges it needs.

If Git status or a required changed-line diff fails, the command reports
one error for the worktree before checking, previewing, or writing selected
files.  A file outside the allowlist can still prevent Git from building the
shared diff.  In ``check --format=json``, the report has a command error and
an empty file list.  Full ``fix`` refreshes the changed-line diff after
writing.  If that refresh fails, the command reports the failure and the
completed writes stay in place.  ``list-table`` uses Git scope only to select
files and validates each conversion on the whole file.

Before any phase or fixer starts, one atomic preflight validates the
complete selected set: every explicit input is a regular file, an
existing ``--build-dir`` is a directory, and Git reports no unresolved merge
entries.  A selected file outside ``--sphinx-src`` is valid Phase 0/1 input
and is labeled as heuristic; only files inside that tree enter Phases 2 and 3.
One invalid input aborts the whole operation;
valid siblings are not partially modified.  In particular, conflict
separators such as ``=======`` are also legal RST adornments and could
otherwise be promoted/remapped as headings, so an unmerged file fails
with ``unresolved Git merge conflict — resolve before checking or
fixing``.  If selection produces no existing RST files, no phase runs.

=======================================
Fast mechanical mutation and previews
=======================================

``fix --fast`` is the write-side counterpart of ``diff --fast``.  It plans
every selected file before writing, applies only Phase 0 byte hygiene and the
raw-line adornment/hierarchy fixer, verifies that the computed result is a
local fixed point, and stops.  It never runs the remaining Phase 1 rules,
docutils parsing, statistics, the Sphinx environment, or the Sphinx build.  A
changed file is success; input, write, and non-convergence failures are the
only non-zero outcomes.  Run an ordinary check afterwards for the semantic
and Sphinx validation::

    check_rst fix --fast --git-scope path/to/owned.rst
    check_rst check --git-scope path/to/owned.rst

Before writing, the default output states whether adornment geometry is
Git-diff-scoped or whole-file.  Each changed file then receives a structured
count such as ``1 BOM, 42 CRLF line endings, 3 trailing whitespace lines,
2 structural lines``.  The final status line is always last.  ``--verbose``
additionally names mechanically clean files, while ``--quiet`` reduces a
successful run to the status footer, plus the unselected-includer hint when
that footer needs qualification.  ``--no-adornments`` deliberately leaves a
hygiene-only mutation pass.

When an include guard makes ordinary ``fix`` or ``fix --fast`` refuse
structural changes, the line immediately before the unchanged final status
counts the refused files and names the reason kinds.  If unselected includers
also remain unjudged, their hint comes first, so the structural-refusal line
stays immediately before the final status.  A byte-hygiene change still counts
the file as fixed; the added line distinguishes that safe partial mutation
from the refused structural work.

``--normalize-blank-lines``, ``--collapse-title-spaces``, and
``--single-space-prose`` are deliberately rejected here.  They are not raw
mechanical fast-path operations: their acceptance predicates require the
docutils comparisons described above.

Project configuration still roots Git discovery, but configured
``sphinx-src`` and ``build-dir`` values are reported inactive because this mode
does not use them.  Explicit ``--sphinx-src``/``--build-dir`` and
``--skip-fixable`` are rejected rather than silently ignored.  File selection,
``--git-scope``, ``--recursive``/``--exclude``, whole-file hygiene/hierarchy
exceptions, path preflight, and unresolved-merge rejection otherwise match
ordinary ``fix``.

``diff`` previews the composed result of both default fixers, plus any
requested editorial-spacing and blank-line stages, and then continues
through the normal findings, statistics, and Sphinx phases.  When the only
question is "what would the deterministic fix change?", ``diff --fast``
prints that same unified diff and stops before those phases.  It exits 1
when a change would be made (or an input error occurs) and 0 when the
selected files are already mechanically clean::

    check_rst diff --fast --git-scope path/to/owned.rst

The mode is intentionally self-contained: file/configuration selection,
``--git-scope``, ``--recursive``/``--exclude``, ``--no-adornments`` and
``--quiet`` may shape the preview; checking/reporting options do not mix
with it.  Use ordinary ``diff`` when the same invocation must also run
the full validation pipeline.

=============================================================
Why you can trust fix: adornments and hygiene, nothing else
=============================================================

Default ``fix`` touches adornment geometry and byte hygiene, never prose
content, and that is provable rather than conventional: it has exactly two
fixers.  ``fix_hygiene`` (Phase 0: BOM removal, CRLF/CR/exotic line
separators to LF, control whitespace to space, and parser-ignored trailing
whitespace on every source line) and ``fix_structure`` (Phase 1: adornment
geometry and hierarchy remap).  Neither has a code path that reaches a prose
line's words or meaningful whitespace: the all-line right strip exactly
materializes what docutils' own ``string2lines()`` already does before parsing.
A dedicated test pins this as a general,
whole-document property — not scenario-by-scenario, one document
exercising every fixer path (underline-only synthesis, wrong-length
correction, hierarchy remap, BOM/CRLF/trailing-whitespace normalization) at
once, asserting every prose line's semantic content survives, in order.  If you want the
same confidence the hard way: ``check_rst diff`` before trusting any
normalize, same as "Fixing foreign content needs one extra caution"
below recommends — this section is why that recommendation is
safe to act on, not just cautious phrasing.

Byte hygiene runs before anything parses the file, and specifically
before Phase 1, for a concrete reason: Python and docutils split lines
on FS/GS/RS, NEL, and U+2028/U+2029, and treat VT/FF as control
whitespace; git does not split on any of them.  One such character
anywhere in a file silently desynchronizes every line number docutils
reports from the line number git — and a human — sees, for the rest of
the file; normalizing them to LF first is what keeps every later
phase's line numbers trustworthy.  Hygiene always resolves and reports first,
and every later phase reads the file through that one normalized pass, so a
hygiene defect is diagnosed once, as its own root cause, instead of cascading
into a false adornment finding.  The incident that established this order is
recorded under "Operational history behind the guide" in :doc:`development`.

``--normalize-blank-lines`` is a deliberately visible exception, never an
implicit expansion of that promise.  It reaches meaningful source whitespace
only after the user opts in, and accepts a candidate only when docutils' full
before/after tree is identical.  It never changes words or internal prose
spacing; a content-bearing blank run simply fails the equivalence predicate and
is retained.

The two editorial-spacing modifiers are a different, equally visible
exception.  Their option names state the requested style, and their proof
allows only the exact eligible visible Text-node space reductions described
above while holding structure, attributes, targets, and ids constant.  This is
strictly narrower than arbitrary prose rewriting but deliberately broader than
tree identity.  Omitting the modifiers preserves the default guarantee.

=========================================================
list-table: convert without hand-reconstructing a table
=========================================================

A real prose-heavy table was clearer as a ``.. list-table::`` than as its
original aligned grid, but the manual conversion (recompute column
geometry, re-flow every multi-line cell by hand, re-check every inline
role survived) was expensive enough that an AI session doing the edit
declined it as disproportionate work.  ``list-table`` is that mechanical
burden absorbed into the tool, the same principle as fix's own adornment
geometry — a computation, not a judgment call::

    check_rst list-table doc.rst              # dry-run diff, every eligible table
    check_rst list-table --apply doc.rst      # write
    check_rst list-table --only 2 doc.rst     # just the 2nd table, in document order
    check_rst list-table --skip 2 doc.rst     # every table except the 2nd

Both repeat and combine: given together, ``--only`` narrows to its own
ordinals first, then ``--skip`` removes any of its ordinals from that
narrowed set — not the reverse, and not independent passes.

---------------------------
Scope and table numbering
---------------------------

Bare grid/simple tables and ``.. table::``-wrapped ones convert.  Captions
may be single-line or continued directive arguments.  Options shared by
``table`` and ``list-table`` — ``:name:``, ``:class:``, ``:align:``,
``:width:``, and explicit ``:widths:`` — carry across.  ``:widths: grid``
becomes the effective numeric geometry Docutils derived from the aligned
source.  ``:widths: auto`` retains automatic writer layout while preserving
that same parsed geometry as explicit list-table widths.

An ordinal means the Nth table shown by ``outline``, 1-based in document
order, not the Nth convertible table.  Existing list-tables and CSV tables
therefore retain their positions: the former report ``UNCHANGED`` and the
latter ``REFUSED`` as out of scope.  A later aligned table keeps the ordinal
visible in the source outline; ``--only`` and ``--skip`` use that same
namespace.

Parsed includes retain that same composed-document numbering, but conversion
remains a one-file mutation: a table owned by an ``.. include::`` target is
reported as ``list-table.included-source`` and left unchanged.  Run
``list-table`` on the reported physical source directly.  This ownership
check happens before source-range recovery, so an included table's line number
is never interpreted against unrelated text at the same line in the including
file.

The conversion and its semantic proof run in bare Docutils mode, never a
Sphinx environment.  Explicit ``--sphinx-src``/``--build-dir`` arguments are
incompatible; values from project configuration are reported inactive for
this verb.  ``--config`` itself remains active because it still roots file
and Git-scope discovery.

---------------------------------
Preview, apply, and exit status
---------------------------------

The default is a read-only unified diff.  It exits 1 when at least one file
would change or an error occurred, and 0 when there is neither.  ``--apply``
writes every independently proven conversion and exits 1 only when an error
occurred; an ordinary refusal alone does not make the run fail.

One refused or errored table in the default scope does not discard other
proven tables.  Under ``--apply``, those other tables are still written; a
table error makes the command exit 1 after the safe writes.  By contrast, an
``--only``-named table that cannot convert is fatal for that file and leaves
the whole file untouched, because that exact conversion was requested.

``--quiet`` suppresses progress and per-file status notices, not findings,
refusals, explicitly requested dry-run diffs, or the final summary.  The
summary counts converted, refused, and errored tables and classifies ordinary
refusals; a refusal is never followed by the misleading fallback "no eligible
tables to convert".

----------------------------------------
Unchanged, refused, and error outcomes
----------------------------------------

Each non-conversion names its source line and stable ``list-table.*`` code,
identifies the table by ordinal, kind, dimensions, and caption, then states
its impact and a next action:

* ``UNCHANGED`` means the source is already a list-table.
* ``REFUSED`` means the source is understood but conversion is out of scope
  or lacks an equivalent representation.  CSV tables are out of scope; a
  merged row or column has no list-table representation; a table physically
  owned by an included source must be converted by running the command on that
  source.  An inner table explicitly selected without its aligned ancestor
  also lacks an independent physical source range; include or first convert
  that ancestor.
* ``ERROR`` means selection, source capture, parsing, or semantic proof failed
  — for example an unknown ordinal, a ``source-model`` invariant, or a
  ``semantic-proof`` divergence.  The
  ``list-table.unlocated-aligned-table`` code specifically means table
  discovery reported a position that is neither an editable aligned-table
  start nor physically enclosed by an aligned-table ancestor.  The converter
  never guesses past one.

----------------------------------------
Semantic proof and source preservation
----------------------------------------

Each cell's markup, references, nested blocks, and logical line structure are
carried into the generated list-table; container indentation and table
padding are regenerated without trailing whitespace.  Source outside the
exact selected block, including its CRLF/LF convention, remains byte-for-byte
untouched.

Conversion preserves the grid cell's existing logical line breaks.  It does
not reflow prose to a new width; reflow is a separate editorial operation.

The guarantee mirrors "Why you can trust fix" above: a whole-file
canonical-tree comparison (not ``astext()``, not a visual diff) gates each
table candidate, and a final comparison gates the combined write.  Deriving
generated ``:widths:`` from the aligned table's column geometry preserves its
exact Docutils ``colwidth`` values.  For ``:widths: auto``, the generated
list-table combines those explicit values with Docutils' own
``colwidths-auto`` class: writers retain automatic layout and other doctree
consumers retain the source geometry.  The comparison normalizes two pieces
of syntax/position bookkeeping that do not change document meaning:

* Docutils adds ``'colwidths-given'`` to a list-table whenever ``:widths:`` is
  explicit, but never to the equivalent aligned table.
* A ``system_message`` node's physical ``line`` attribute shifts when the
  same ambiguous cell source moves under list-table syntax.

Every other node class, attribute, text value, and child relationship must
match.  A divergence leaves that table unchanged and is reported with the
first differing tree path.

-----------------------------------------------
Nested tables: ancestor-first bulk conversion
-----------------------------------------------

A table nested inside an aligned-table cell initially exists only as content
framed by the ancestor's physical borders, so it cannot be replaced
independently.  In the default bulk scope, ``list-table`` converts the
ancestor in memory, discovers the inner ``.. table::`` at its now-exact source
range, and continues ancestor-first until no selected descendant remains.
Every intermediate candidate and the aggregate still require whole-file tree
equality; only the final aggregate can be written.

An explicit ``--only`` never authorizes an unselected ancestor conversion.
Selecting an inner table alone therefore remains a contextual
``list-table.nested-aligned-table`` refusal: include its ancestor in the scope,
or convert the ancestor first and rerun the inner selection.

------------------------------------
Unexpected modeled table positions
------------------------------------

``list-table.nested-aligned-table`` is emitted only after physical source
geometry establishes an enclosing grid or simple table.  Its ancestor-first
action is therefore applicable to the reported source.

``list-table.unlocated-aligned-table`` has a different meaning: the modeled
line contains neither an editable table start nor a position inside an aligned
table.  It is a known, still unexplained symptom rather than a structural
verdict: in the one real occurrence, a table that had converted cleanly was
refused after unrelated edits elsewhere in the file, and the next run on the
same document converted it again.  Rerun ``list-table`` on the current file
before restructuring anything.  If the refusal recurs, preserve the complete
diagnostic, the source file, and its current Git diff in a bug report.  The
source is left unchanged at that position.

======================================================
entitle: wrap a document under a new top-level title
======================================================

For a self-contained physical source, the documented remediation for a
``second effective top-level title`` ERROR (see "``outline``: the structural
oracle" below) used to be a manual placeholder-workflow exercise: type the new
title above everything else, using the outline legend's own "next free section
char" so it doesn't collide with anything already there, then run ``fix``.
``entitle`` performs exactly that bounded operation::

    check_rst entitle "Reference Guide" document.rst            # preview
    check_rst entitle "Reference Guide" document.rst --apply    # write

``NAME`` becomes the document's new depth-1 title; whatever top-level
content already existed — a single title and its whole subtree, or the two
same-styled titles the ERROR itself names — becomes ``NAME``'s children,
one level deeper than before.  The whole document is then renormalized
with the same hierarchy and adornment engine ``fix`` already uses: every
character and width is recomputed, never hand-picked, the same "declare
intent, let the tool materialize it" split this whole section argues for.
Leading front matter (comments, hyperlink targets, and substitution
definitions; this very page's own two-line copyright comment, for example)
stays exactly where it is, above the new title, including in a titleless
document.  Ordinary introductory prose and field lists are body content: even
when they appear before the first existing section, the new title is inserted
before them and wraps them.  That placement lets Docutils promote the new
section to the document title and a following bibliographic field list to
document metadata.

Choosing ``NAME`` itself remains the human half of the contract, the same
principle "Titles should carry information, not structure" above states
for any title: a title that only says a section exists tells a reader
nothing a bare heading marker didn't already say.  ``entitle`` computes
the mechanics; it has no opinion about whether "Reference Guide" is the
right name for this particular document.

Preview-by-default, ``--apply`` to write — the same convention
``list-table`` established for a verb that changes document structure, not
just geometry.  The preview compares the raw source with the exact text
``--apply`` will write, so any composed byte-hygiene normalization and a
missing final newline are visible rather than hidden behind a normalized
input.  ``NAME`` must be non-empty, a single line, and not itself
indistinguishable from a bare adornment line (a run of one repeated
character); the exhausted-hierarchy case (all 32 valid adornment
characters already in use) is refused rather than silently reusing one.
The command is fully self-contained, like ``hierarchy``: one explicit file, no
project or Sphinx settings apply.  A top-level ``include`` directive is refused
before a diff is emitted or bytes are written, even for an include mode that
might ultimately be non-structural.  Following the directive to distinguish
those modes would itself cross the one-file parsing boundary.  Effective
top-level titles contributed by includes or Sphinx transformations therefore
need a manual composition-aware restructure, followed by a fresh ``outline``;
``entitle`` must not propose a locally valid wrapper that leaves the composed
defect intact.

******************************************************
Reading RST: verified structure instead of inference
******************************************************

RST structure is implicit — a ``***********`` line means "level 2" only
by first-appearance convention, and an LLM reading raw markup *infers*
the tree, imperfectly, burning context on parser work.  ``check_rst``
externalizes that parse: **it is the parser you consult instead of
reconstructing structure yourself.**

The acceptance reader here is deliberately cold: an unfamiliar human
reviewer, a fresh-context AI, or automation with no authoring-session memory.
A warm author or in-context AI may understand weakly encoded structure from
memory or a prior full read, but that compensation must not be used as the
document-quality gate.  Structure that serves the cold human through visible
geometry generally also serves the fresh AI through the parsed model; both
lose when a concept that should be independently retrievable exists only as
bold prose.

===================================================
Choose the structural query before reading source
===================================================

Do not start with a raw-text search and then try to reconstruct structure from
the matching lines.  Choose the query from what is known before opening source:

.. list-table:: Structural reading decisions
   :header-rows: 1
   :widths: 27 24 49

   * - What is known
     - First query
     - Why
   * - The target or surrounding structure is unknown
     - ``outline FILE``
     - It exposes the hierarchy, entry kinds, composition, and complete
       physical ranges without a linear read.
   * - One exact heading, explicit label, selector, term, caption, or preview
       is known within a file
     - ``context ENTRY FILE``
     - Knowing the entry is the reason to query it directly, not an exception
       that makes ``grep`` safe.  The result supplies its range, path,
       relatives, findings, and references.
   * - A Sphinx label is known, but its file is not
     - ``targets --exact LABEL``
     - The live registry locates its definition and resolved destination
       without guessing which document owns it.
   * - The structural entry and its current range are known
     - A targeted source read of that range
     - This reads the bytes that will be reviewed or edited without asking a
       text search to infer the entry's boundaries.
   * - The problem is validation output volume
     - The semantic and budget controls below
     - ``--quiet``, structural filters, or ``--max-output-lines`` preserve the
       documented status and omission contract; a pipe does not.

A remembered title or line number proves neither the entry's current depth and
parent nor that the title is unique.  It also says nothing about an included
source, a toctree descendant, or extension-transformed content.  Prior reading
does not change those facts.  Run ``context`` when the entry is known; run
``outline`` when it is not; use ``targets --exact`` when a label is known but
its file is not.  Only then read the reported physical range.  A range reported
by a current query may be read directly while the source is unchanged; after
an edit that can shift lines, rerun the query rather than trusting the
remembered coordinate.  Raw text search remains valid for literal,
non-structural inventory the model does not expose, but a text match is never
evidence of depth, parentage, or entry boundaries.

=============================================
What a reader command's exit status answers
=============================================

``outline`` is the validation pipeline with a structure view; the other reader
commands answer a query.  Their exit statuses therefore mean different things:

.. list-table:: Reader-command exit status
   :header-rows: 1
   :widths: 16 40 44

   * - Command
     - Exit 0
     - Exit 1
   * - ``outline``
     - Validation found no ERROR, and every required include context was
       available and agreed
     - Validation found an ERROR, even when the structure-only view hides it;
       include contexts disagree or cannot be judged; or the selected file is
       outside every discovery root
   * - ``context``
     - The query resolved to exactly one entry in agreeing, available contexts,
       even when its briefing lists an ERROR
     - No entry matched, several did, include contexts disagree or cannot be
       judged, or the selected file is outside every discovery root
   * - ``targets``
     - The listing was produced, including zero matches
     - ``--exact`` found no target, or verified mode is missing
   * - ``refs``
     - The reference report was produced
     - The file or ``--target`` label is not part of the project, or verified
       mode is missing
   * - ``hierarchy``
     - The report was produced
     - A semantic incompatibility or runtime failure was detected

Every command returns 2 only for an argparse command-line syntax error.

====================================
``outline``: the structural oracle
====================================

::

    check_rst outline <file>

Run where the project's ``.check_rst.toml`` declares ``sphinx-src`` (or with an
explicit ``--sphinx-src DIR`` before the command), ``outline`` prints the
document's structure as data: a compressed representation — a hundred headings
instead of thousands of lines — that answers "where does my new section attach,
and at what level" without interpretation.  Read it **before editing when the
target or its surrounding structure is not already known from a current model
query, and again after any edit that could have moved things**.  Having read a
file once does not make a remembered line number trustworthy after your own
inserts shift everything below it; a fresh ``outline`` run is authoritative, a
stale mental line map never is.  Consulting it first and again after editing is
cheaper on both budgets at once: less context spent, fewer structural mistakes.

------------------------------------
Outline legends: levels and blocks
------------------------------------

The ``levels:`` legend lists each depth with its title styles and
section count, the document's total section count, and the first free
character in check_rst's canonical order (or an explicit ``no free section
char`` when every valid character is present, or ``unknown`` while any
section's style is unproven), stated once because the mapping
is constant within a document.  The free character answers which character is
currently unassigned without subtracting the observed set by hand.  It can
establish a new outer level when inserted before a self-contained document's
existing sections; it does not identify the character for an existing sibling
depth, and by itself it is no repair for included or transformed top-level
titles.  A ``blocks:`` line then totals code blocks, block quotes, and tables
document-wide, and is omitted when the document has none.

------------------------------
Outline entries and previews
------------------------------

Entries follow in document order, each indented four spaces per level:

.. list-table:: Outline entry kinds
   :header-rows: 1
   :widths: 22 78

   * - Entry
     - What it shows
   * - Section
     - Its range, its title style token (``*o``, ``*u``, or ``n`` when the
       source proves no style; see `Title styles: character and form`_), its
       title, and a bracketed count of direct subsections and of every block
       anywhere in its subtree
   * - Code block
     - Its language unquoted (``code-block (python)``) and a content preview
   * - Block quote
     - A preview of the quoted text; quote zones are exempt from the
       pseudo-heading warnings, so seeing them explains absent findings
   * - Table
     - Its syntax kind (``grid``, ``simple``, ``table``, ``list``, ``csv``),
       row-by-column dimensions, caption when present, and a preview chaining
       every row's cells
   * - Admonition, comment, list
     - Their own previews; see "Block previews" below, including the
       two-level list contract and the suspicious-comment marker
   * - Include, conditional, toctree
     - Composition entries; see "Parsed composition" below

Every preview is whitespace-collapsed and bounded at 74 characters,
``...``-truncated when it does not fit: a quick identity for the entry, never
its full content.

----------------
Outline ranges
----------------

Each entry reports its full physical extent, starting at a title overline when
one exists, so the range feeds a targeted source read with no arithmetic.
Wherever check_rst informs about a line number it reports the range instead,
wherever a range applies; findings keep single-line anchors because they point
*at* a defect, not over a span.

---------------------------------
Outline filters: depth and kind
---------------------------------

``--outline-depth N`` bounds the view under one contract: **the depth limit
trims entries, never information**.  The ``levels:``/``blocks:`` legend always
describes the whole document, a section's bracketed counts always reflect its
full subtree, and a hidden-entries note counts what was trimmed.
``--sections-only`` is the orthogonal filter by kind instead of depth: every
leaf entry — code block, block quote, table, admonition, comment, list —
disappears regardless of depth, for a pure table-of-contents view.  The same
"trims display, never information" contract applies, and the two flags
compose.

---------------------------------
Outline output modes and status
---------------------------------

Bare ``outline`` shows structure and hides progress banners and finding
lines.  A verified run still starts with ``Sphinx settings:``, which counts
toward ``--max-output-lines``.  Explicit ``--quiet`` hides the settings line.
The footer still counts findings, the exit status stays honest, and a hidden
ERROR count is named with the option that shows it.  ``--with-findings``
restores the complete validation report.
For machine consumption use ``check --format=json``: the same model as one JSON
object, with findings, stable section ids, and every entry's preview, kind, and
dimension fields.  The exit-status contract is summarized under "What a reader
command's exit status answers" above.

-----------------------------------------
Outline sources: verified and heuristic
-----------------------------------------

With ``--sphinx-src`` the section and code-block structure comes from a real
Sphinx environment; without it, from a clearly labeled heuristic — trust the
label.  Tables are the one kind exempt from that split: a Sphinx build keeps no
trace of which RST syntax produced a table (a grid table, a simple table, and
the table, list-table, and csv-table directives all produce the identical
doctree shape), so ``kind`` always comes from the raw source text, verified
mode or not.

=======================================================
Parsed composition: includes, origins, and conditions
=======================================================

``outline`` reports an active ``.. include::`` as a structural control point
and prefixes every included entry with its physical source, for example
``fragment.rst:12:* Included section``.  The included section participates in
the effective hierarchy of the owner document, but its line and adornment are
never read from the owner's unrelated source lines.  Nested include chains
and a toctree written inside an included fragment preserve both kinds of
provenance.  Its section selector and JSON id use that source without the
``.rst`` suffix (for example ``fragment:Included section``), so repeated
titles in the owner and fragment do not collide.

Include cycles remain visible.  Cycle identity includes the resolved source
and the four clipping options; including a different fragment of an already
active file is therefore not mislabeled as a cycle.  In verified Sphinx mode,
nested include paths follow Sphinx itself and resolve from the root source
document's directory.

The reported structure is ``parser-effective``.  Sphinx has parsed includes,
configured prologue/epilogue text, directives, and extension-provided source,
but builder post-transforms have not yet selected ``only`` or ``ifconfig``
branches.  Those containers are consequently shown as
``builder-dependent``.  When a ``source-read`` or ``include-read`` listener
changes text, JSON provenance reports ``exact: false`` and text output uses an
unknown ``n`` style token rather than presenting generated coordinates as an
editable source fact.

======================================
Include contexts and discovery roots
======================================

A file inserted by ``.. include::`` has no standalone hierarchy authority.
Its title styles acquire depths from the document that includes it.  Reading
or fixing that fragment alone can therefore turn an ordinary section into a
page title, flatten it, or report a second top-level title that does not exist
in the composed document.  check_rst calls each effective reading a
*context*: every visible includer and clipping range, plus a standalone use
when one is declared or Sphinx proves the file is also a document.

Full ``check``, ``fix`` and ``diff`` parse each possible include, compose the
selected file in every context, and judge its context-dependent title findings
there.  A structural edit is safe only when every required context is
available, every context needs the same physical edit, the edit stays inside
the selected file, and each includer's section tree revalidates.  Conflicting
available contexts produce ``include.context-conflict``.  A context that
cannot be inspected produces ``include.context-unavailable``: a non-fixable
ERROR when a structural mutation is refused, or an exactly anchored,
retainable WARNING from ``check`` when nothing is proven wrong.  A fragment
with no context-dependent structure produces no such warning.

``check`` also joins a selected fragment's transitive includers read-only and
whole-file.  This is deliberate even in Git-hunk scope: the fragment can be
locally consistent while making an unchanged includer invalid.  ``fix`` and
``diff`` never mutate or preview an unselected includer.  When such includers
exist, ``fix`` and ``diff`` print one line counting the includers that
``check`` would join.  Their ``--fast`` modes count possible includers from
the conservative lexical scan.  The line directs the author to run ``check``
on the same files and appears even with ``--quiet`` or ``--no-adornments``.
The preview commands write it to standard output before any patch hunks.
With ``--no-adornments``, full ``fix`` and ``diff`` still discover and
confirm include sites for this advisory.  They skip contextual title planning.
This keeps the cost of scanning for includers even during a hygiene-only run.

``outline`` and ``context`` project sections and leaves back to their physical
files while showing their effective depths; they print one answer only when
every context agrees and none is unavailable.  Content after a title Docutils
drops remains in the last surviving parsed section rather than disappearing
with the title.  Where a contextual briefing cannot safely carry a
document-level title finding, ``context`` says to run ``check`` instead of
presenting the fragment's unrelated standalone diagnosis.

Fast ``fix``/``diff`` and ``entitle`` cannot parse away false include-looking
text.  They therefore use a conservative lexical boundary: a possible
structural include, a declared fragment, an incomplete scan, or an uncovered
file protects structural changes.  Full mode may later prove that an include
inside a comment or literal block is only text.  A configured ``sphinx-src``
is discovery-only in fast mode and ``entitle``: it establishes paths and the
meaning of a leading ``/`` but never executes ``conf.py``.

Full mode still fails closed where an isolated parse cannot reproduce the
consumer: a confirmed indented or nested include, ``:parser:``, a replaced
``include`` directive, ``source-read``/``include-read`` handlers, or configured
``rst_prolog``/``rst_epilog`` makes that context unavailable.  A structural
include argument beginning with ``/`` is likewise unavailable when no Sphinx
source is known, because Docutils and Sphinx give it different roots; configure
``sphinx-src`` to state which reading applies.

Two independent declarations supply facts the scan cannot infer.  They are
global options, before the command, and may also be arrays in
``.check_rst.toml``::

    standalone = ["appendix.rst"]
    fragments = ["parts/**/*.rst"]

``--standalone PATTERN`` adds a standalone context to matching files;
``--fragment PATTERN`` declares an unseen, therefore unavailable, include
context.  Both may cover one file.  Command-line patterns add to configured
ones; ``--no-config`` drops only the configured patterns.  Quote command-line
globs so check_rst, not the shell, expands them.  ``*``, ``?`` and ``[...]``
stay inside one path component; ``**`` as a whole component spans directories;
hidden names require an explicitly dotted component.  A pattern that matches
no regular file is an error.  Configuration patterns are relative to the
configuration directory; command-line patterns are relative to the working
directory or absolute, but may not escape the established roots.

Those roots define the closed world check_rst can search:

* an active configuration's directory, plus a Sphinx source outside it;
* otherwise, each selected file's Git worktree;
* outside Git, the working directory for selected files beneath it.

A selected file outside every discovery root is refused for structural
mutation and by the two readers.  With a configuration, select files beneath
its directory, or pass ``--config FILE`` for the intended project.  Without a
configuration, a file inside a Git worktree is covered by that worktree;
outside Git, a file beneath the working directory is covered by it.  To cover
an otherwise uncovered file, run from a containing working directory, move it
into a Git worktree, or pass ``--config FILE`` for a configuration whose
directory contains it.  Conversely, an includer outside all roots is invisible,
so its target looks standalone unless ``fragments``/``--fragment`` protects it.
Automatic discovery scans ``.rst`` files, active Sphinx source suffixes in
full mode, and every reached target whatever its suffix.  It skips an ignored
includer and never descends into ``.git`` or a directory symlink.  Role
patterns do include ignored regular files, so generated fragments remain
declarable.  Fast discovery knows only ``.rst`` includers: when a
non-``.rst`` includer can contribute structure, declare its target with
``--fragment`` or the ``fragments`` key.  An unreadable part of the search
universe makes the graph incomplete and structural changes fail closed.

========================================================
Entry selectors: stable sections and universal aliases
========================================================

Every entry in the heterogeneous outline stream has a universal selector of
the form ``docname:kind@line``.  The kind label is lowercased and each run of
non-alphanumeric characters becomes one hyphen: for example, ``code block``
becomes ``code-block`` and ``toctree cycle`` becomes ``toctree-cycle``.
Current list kinds similarly produce selectors such as
``docname:enumerated-item@line``; the vocabulary is deliberately extensible,
not a closed list that must be updated whenever another entry class appears.

Sections additionally have a stable, title-based selector,
``docname:Title``.  That preferred form is also the section ``id`` stored by
``check --format=json`` and matched by ``compare --snapshots``; repeated titles gain ``#2``, ``#3``,
and so on.  Universal ``kind@line`` aliases are accepted by ``context`` for
sections too, but are not JSON ids.  When exact semantic text is ambiguous,
copy the generated selector from ``context``'s candidate report — its spelling
and occurrence suffix are authoritative.

The superficially similar ``@line``/``@docname:line`` suffix printed beside a
top or rare prose word is only a source jump target.  It is not an entry
selector and cannot be passed to ``context``.

=================================================
``context``: one entry without the full outline
=================================================

``--sections-only`` is intentionally blind to list items and every other
leaf entry; the complete outline is intentionally exhaustive.  When one
view hides the target and the other is too large, do not return to raw
``grep`` (see "Piping anti-patterns" below).  Ask the document model
for the one entry directly::

    check_rst context 'roadmap:Table queries' \
        docs/roadmap.rst

``context ENTRY`` is a read-only query requiring exactly
one positional ``.rst`` file.  It resolves the same heterogeneous entry
stream that ``outline`` prints — sections, list containers and items,
code-blocks, blockquotes, tables, admonitions, comments, toctrees, and future
entry classes, using the selector scheme above or exact title, term, caption,
or preview text.  Resolution is exact, never fuzzy; even an anonymous list
container or empty block remains addressable through its generated selector.
An exact known heading is the strongest reason to start here: remembering its
text does not prove its range, uniqueness, parent, depth, or physical owner.

When the selected file is a fragment in a structural include graph, full
``context`` reports the entry in that include context, under the same
agreement rule as ``outline``.  Physical ranges and source owners stay those
of the fragment (including a nested fragment), while section and leaf depths
reflect their effective nesting in the composing document.  Every available
includer, repeated occurrence, and declared standalone use must prove one
structure.  If their depths disagree, an occurrence cannot be paired, or an
include context is unavailable, the command exits 1 without presenting the
standalone briefing as authoritative.  A refusal about nested content is
anchored on the selected file's include line and names the nested physical
location.  Projection follows the composed position of every leaf, not its
standalone container: when Docutils drops an inconsistent title, the content
after it remains at the depth of the last surviving parsed section.  If the
briefing cannot safely attribute a document-level title finding to the local
entry, it tells the reader to run ``check`` rather than quote a standalone
finding that contradicts the contextual structure.

A unique match reports its selector, kind, exact physical range and depth.  It
reports the title line separately when an overline makes it differ from the
range start, then the full enclosing section/container path; its parent,
previous and next sibling, and direct children; findings whose anchors fall in
the selected range; outgoing
references written inside that range; and document-level incoming
references.  References require verified Sphinx mode; heuristic mode says
explicitly that they are unavailable.  Child/reference lists are bounded
with a suppression count rather than silently truncated.

An exact semantic value may legitimately occur more than once.  In that
case the command exits 1 and prints compact candidates with selector, kind,
range, and parent path instead of guessing; at most 20 are printed, followed
by the suppressed count.  Repeat the command with the chosen selector.

No exact match also exits 1.  When the query is a case-sensitive prefix of
the selector or entry text of exactly one entry, the ``unique prefix match:``
line shows that entry's selector and physical range.  Up to 3 textually
closest candidates can follow, with the prefix entry shown only once.
For example, a plain-ASCII guess at a title with a curly quote or arrow can
surface the exact selector so the exact string can be copied without a
round-trip through ``outline``.  Pass that selector as the entry argument to
the next ``context`` query.  These hints preserve exact selection.  An
unrelated query gets the plain miss.

A unique resolution exits 0 even when the briefing
contains an applicable ERROR: the exit status answers whether the query was
resolved, not whether the document validates.  ``context`` prepares an
edit; the three-step validation loop still validates it.

====================
Targets and labels
====================

``check_rst targets [PATTERN]`` lists valid Sphinx ``:ref:`` labels and
``:doc:`` document names from the live project environment.  The optional
pattern is a case-insensitive substring of a target name or title.  Output is
bounded to 30 rows by default; ``--limit N`` changes that budget, and the
suppressed count is always reported.  This command requires verified Sphinx
mode.  It includes labels created by extensions such as
``sphinx.ext.autosectionlabel`` as well as explicit ``.. _label:`` targets.

Use ``check_rst targets --exact NAME`` when the spelling is known but the
defining file is not.  It reports the physical definition line when one can
be established, the owning document and Sphinx anchor, and the target title
when available.  An unknown source line is reported as such, never guessed.
``:doc:`` names are document targets, not explicit labels.

Within a known file, ``context LABEL FILE`` resolves an explicit internal
label to its destination and reports the separate definition line.  A label
before a heading selects that section.  A label before other content reports
the enclosing section when one exists, and identifies the content kind and
destination line; the enclosing section must not be mistaken for the label's
actual target.  A standalone label without an enclosing section still gets a
definition and destination briefing.
``outline`` prints explicit section labels beside their headings and other
internal labels as ``targets`` metadata on the containing section.  These
annotations remain visible under ``--sections-only``.  Literal text that
merely resembles a target inside a code block is not a definition.
The ``check --format=json`` outline records carry structured ``labels``
(section definitions) and ``targets`` (other definitions) arrays with physical
source lines.

=============================================================
Block previews: know what's inside without opening the file
=============================================================

Every code-block, blockquote, table, admonition, comment, and list
item in ``outline`` carries a preview of its own content — not just
its location and kind.  This is the difference between a table of
contents and an index: a bare list of headings tells you a section
exists, a preview tells you *what is in it*, at a glance, at the exact
spot a full read would cost the most context.

Five previously separate facts unify into one (a sixth, lists, works
differently enough to earn its own section below): is this code-block
actually the code you think it is (``code-block (python):
READ_INTERVAL = 300 # seconds, not prose`` settles it without opening
the file); does this table have the columns and sample rows you
expect (``Table (list, 3x2), "Sensor readings": Time Temp 09:00 21.4
09:05 21.6``); does this blockquote say what the surrounding prose
claims it says; does a ``.. note::``/``.. important::`` carry the
weight its placement implies, or is it filler (``admonition
(important): If you read nothing else: ...`` — this page's own tl;dr,
found live to be completely invisible to ``outline`` before this
entry kind existed, even though docutils parsed it fine all along);
and is this comment really just a comment, or a directive that lost
its second colon (``comment "code: bash echo hi" [suspicious — looks like a
mistyped directive]`` — the preview carries the hidden body too).  All five
kinds share one contract —
whitespace-collapsed, 74-character-bounded, ``...``-truncated — so
scanning an outline for "what's really here" never means learning a
second format per entry kind.  The generic ``.. admonition:: Title``
form carries an explicit title too, the same role as a table's
caption — the other nine named admonitions (``note``, ``warning``,
``important``, …) never have one.  Blockquotes are also the one place
quoted material is visible in the outline at all: they are exempt from
the bold/rubric heading-substitute warnings *because* they are
quotation, and the preview is what lets you confirm that exemption is
doing the right thing on a specific quote, not just trust it in the
abstract.

The practical payoff: a large ``outline --recursive`` audit
becomes skimmable.  Where a corpus-wide grep for a suspicious code
snippet or a mis-captioned table used to mean opening candidate files
one by one, the preview usually answers the question from the outline
line itself.

=======================================================
Verbosity levels: ``--quiet``, default, ``--verbose``
=======================================================

Three honest levels, not two flags bolted onto an undifferentiated default:
every line the tool prints belongs to exactly one level.

.. list-table:: The ladder
   :header-rows: 1
   :widths: 15 40 45

   * - Level
     - Flag
     - Shows
   * - 0
     - ``--quiet``
     - Findings, each repeated finding kind's shared rationale, the one-line
       summary, and anything explicitly requested (``outline``, ``diff``,
       ``--format=json``)
   * - 1
     - *(default)*
     - Level 0, plus phase banners, per-file progress notices, the
       config echo, and — deliberately not demoted — the outline's
       ``levels:`` legend
   * - 2
     - ``--verbose``
     - Level 1, plus finding codes on ordinary ``check`` finding lines,
       the outline's ``blocks:`` summary, the footer's
       ``lines:``/``words:`` counts, top/rare prose words, and the
       bold/rubric WARNING extra detail (the actual text, a preview of
       the following paragraph, the enclosing section title —
       everything needed to judge promote-vs-leave with no file read
       at all)

With ``check --verbose``, the rule code in brackets follows the severity,
as in ``page.rst:5: ERROR: [hygiene.trailing-whitespace] ...``.  The code
precedes the ``[project-wide]`` marker when present.

``--quiet`` and ``--verbose`` are mutually exclusive; argparse rejects their
combination with exit status 2.  The ``levels:`` legend is the one deliberate
exception folded *into*
the default rather than promoted out of it: section structure and its
next free character are core information an AI orients by on every read,
not verbose detail — the legend was already unconditional whenever
``outline`` ran, and stays that way.  ``blocks:`` — one line, but strictly a
summary the entries below
it already contain — is the one demoted alongside the genuinely
detailed lines.

``--word-samples N`` is the ladder's one deliberate escape hatch: it
promotes top/rare prose words at *any* level, ``--quiet`` included,
independent of ``--verbose`` — the only footer lines the verbosity level does
not decide, because a
targeted typo-scan is sometimes exactly what a quiet run is for.
Omit it and the level decides (10 under ``--verbose``, hidden
otherwise); ``--word-samples 0`` disables the lines even under
``--verbose`` — an explicit request always wins, in either direction.
This also unifies what used to be two independent, silently
mismatched defaults: the footer's old hardcoded 13 and the ``--format=json``
model's old hardcoded 10 are now the one shared, flag-controlled value.

Real output, same file, three levels::

    $ check_rst check --quiet station.rst
    station.rst:11: WARNING: bold paragraph opener 'Note:'
      (bold paragraph opener: AI documents often use this pattern as an
      informal heading; choose a reviewed disposition: promote, retain,
      rewrite, or restructure)
    check_rst: 1 file(s) checked, 0 error(s), 1 warning(s), 719 char(s)
      (87 distinct, 31 once), 835 byte(s), 112 space(s) (16%)

    $ check_rst check --quiet --word-samples 3 station.rst
    station.rst:11: WARNING: bold paragraph opener 'Note:'
      (bold paragraph opener: AI documents often use this pattern as an
      informal heading; choose a reviewed disposition: promote, retain,
      rewrite, or restructure)
    check_rst: 1 file(s) checked, 0 error(s), 1 warning(s), 719 char(s)
      (87 distinct, 31 once), 835 byte(s), 112 space(s) (16%)
    top prose words: sensor (6 @11), датчик (4 @5), readings (3 @25) (yet 36 suppressed)
    rare prose words: batery @14 ↔ battery @11, sensro @13 (~sensor 6x), advice @16 (yet 31 suppressed)

Level 0 stayed level 0 — the summary line is identical in both runs —
and one flag alone reached into it for exactly the one thing worth
seeing under a quiet loop.  The full ``--verbose`` picture (``blocks:``,
``lines:``, ``words:``, top/rare at their default of 10) is in the
worked demonstration in :doc:`example`.

Costs, not just display, respect the level: ``_top_prose_words``/
``_rare_prose_words`` — the stopword-filtering, stemmer-grouping
machinery — are never even *called* when nothing would show their
result, not merely printed and discarded.  A ``--recursive`` audit
across hundreds of files at the default level pays zero stemmer cost;
asking with ``--word-samples``/``--verbose`` is what turns the
machinery on, precisely when its answer is wanted.

=================================
A hard whole-report line budget
=================================

Semantic selectors remain the first choice, but sometimes the real constraint
is simply a caller's context window.  ``--max-output-lines N`` caps the emitted
text report without stopping the checker or replacing its exit status.  ``N``
has a minimum of two.  When truncation is necessary, the last two lines are
reserved for an output-limit statistics line and the authoritative final
status::

    check_rst check --max-output-lines 40 --git-scope path/to/owned.rst

The first ``N - 2`` lines are the ordinary output after ``--quiet``,
bare ``outline``, ``--sections-only``, ``--outline-depth``, and other
semantic display controls have already acted.  The statistics line then says
how many detail lines were shown and skipped, classifies suppressed
ERROR/WARNING diagnostics and outline records, and gives the limit required
for the complete current report.  When nothing is suppressed, no limiter
trailer is printed and the normal status line remains last.  The status line is
also last after truncated verbose line/word statistics::

    check_rst: output limited — 0 of 154 detail line(s) shown, 154 skipped (1 ERROR, 3 WARNING, 61 outline); full output requires 156 lines
    check_rst: 12 file(s) checked, 1 error(s), 4 warning(s), ...

The sink retains only the permitted prefix and counters; the validation itself
continues to completion.  A diagnostic hidden past the limit therefore still
changes the footer totals and exit status.  Input, configuration, and preflight
failures on commands that accept the option receive the same bounded shape
when their output actually exceeds the limit.  Argparse errors on commands
that do not accept the option remain ordinary stderr diagnostics.  Counts
refer to newline-delimited program output, not terminal-wrapped display rows.

The initial compatibility boundary protects formats whose completeness is
part of their meaning.  ``check``, ``fix`` (bare or ``--fast``), and
``outline`` accept the limit.  ``check --format=json``, ``compare``,
``refs``, ``targets``, ``context``, and ``diff`` (bare or ``--fast`` — the flag
is not even defined on ``diff``'s own parser) reject it: truncated JSON must
not become invalid or look complete, and a truncated patch must not look
applicable.

===========================================
Reducing output without hiding the result
===========================================

This is not a fourth verbosity level.  Verbosity changes how much narration
accompanies the same query; most useful reductions instead ask a smaller,
well-defined question of the document model.  Output grows along independent
axes: selected files, progress narration, structural breadth, entry kinds and
depths, diagnostic volume, and mutation candidates.  Choose the control that
matches the axis.  A shorter answer is trustworthy only when its omitted
information is either irrelevant to that question or explicitly counted.

.. list-table:: Output-reduction axes
   :header-rows: 1
   :widths: 18 27 28 27

   * - Axis
     - Control
     - What remains authoritative
     - What is deliberately omitted
   * - Progress narration
     - ``--quiet`` on ``check``, ``fix``, ``outline``, or ``list-table``
     - Findings, requested reports or previews, final summary, and exit status
     - Phase banners, progress notices, config echo, and optional statistics
   * - Structural kinds and depth
     - ``outline --sections-only`` and/or ``--outline-depth N``
     - Whole-document legends, subtree counts, and an explicit hidden-entry
       count
     - Leaf kinds and/or entries below the requested depth
   * - Navigation expansion
     - ``--no-toctree`` on ``outline``, ``context``, or ``check --format=json``
     - The selected source document's own structure and includes
     - Structure reached only by following its toctree edges
   * - One known entry
     - ``context ENTRY FILE``, optionally with ``--no-toctree``
     - Exact range, path, immediate relatives, anchored findings, and
       references for the selected entry
     - Unrelated entries elsewhere in the effective document
   * - Hard text budget
     - ``--max-output-lines N`` on ``check``, ``fix``, or ``outline``
     - Complete validation, exit status, final summary, and classified counts
       of hidden detail
     - Detail lines beyond the retained prefix
   * - Table conversion candidates
     - ``list-table --only N`` and/or ``--skip N``
     - A complete diff or write result for the selected table scope
     - Conversions outside that explicitly requested scope
   * - File selection
     - Explicit files, ``--git-scope``, or ``--recursive --exclude PATTERN``
     - The documented whole-file or changed-line contract for selected files
     - Unselected files; this changes audit scope, not just presentation

In verified mode, ``--no-toctree`` changes reported navigation expansion
only.  Verified setup, include contexts, and incoming references remain
complete; the flag is not a performance option.

The safest escalation order is therefore semantic before positional:

1. Ask only for the needed product.  Use ``outline`` for structure,
   ``context`` for one entry, ``targets`` for project label discovery,
   ``refs`` for reference relationships, and
   ``hierarchy`` for the adornment ranking instead of extracting those facts
   from a complete ``check`` report.
2. Remove narration with ``--quiet``.  This is the only general reduction
   that preserves every diagnostic line and the complete status.
3. Bound reported structural breadth with ``--sections-only``,
   ``--outline-depth``, or ``--no-toctree`` when the omitted branch is outside
   the question.  For an index page whose toctree reaches a whole
   documentation set, the last flag changes the output from "the effective
   navigation subtree" to "this file" without reducing verified work —
   neither answer is universally correct.
4. Use ``--max-output-lines`` only when the caller has a hard context budget.
   It is safe as a validation result, not lossless as a transcript: inspect
   the reported suppressed classes and rerun with the stated full-output
   limit or a narrower semantic query when hidden detail matters.

For example::

    # Every diagnostic and the final status, without progress narration.
    check_rst check --quiet docs/guide.rst

    # This physical file's section tree, without leaves or toctree descendants.
    check_rst outline --sections-only --no-toctree docs/index.rst

    # One exact entry, without expanding navigation below the selected file.
    check_rst context --no-toctree 'guide:Piping anti-patterns' docs/guide.rst

    # A complete validation whose omitted detail remains counted and visible.
    check_rst check --quiet --max-output-lines 40 --git-scope docs/guide.rst

Do not use ``--no-warnings``, ``--skip-fixable``, ``--no-adornments``,
``--no-directives``, or ``--fast`` as generic verbosity controls.  They change
which findings or phases exist in the result.  They are valid only when an
errors-only, non-fixable-only, or deliberately reduced-phase question was
actually requested.

Some outputs are atomic and consequently have no line-budget option.
``check --format=json`` and ``compare --snapshots`` must remain valid complete data;
``diff`` and ``list-table`` previews must remain complete patches; ``refs``,
``targets``, ``context``, and ``hierarchy`` are purpose-specific answers for
which no line budget is defined.  Use ``--quiet`` where supported, but never
manufacture a partial JSON object or patch with ``head`` or ``tail``.

======================
Piping anti-patterns
======================

Two shell reflexes reach for a generic text filter to solve a problem
``check_rst`` already has a dedicated, honest answer for.  Both share
the same failure shape: a filter bounds output by *position* (byte
count, line count, pattern match) with no idea which line carries the
information that matters.  Prefer the tool's explicit verbosity,
semantic-filter, and structured-report contracts, whose omissions are
defined rather than accidental.

``tail``/``head`` to limit how much scrolls by
  Guessing a line count and piping through it risks cutting the
  summary line (the actual finding/error counts and exit-code-
  relevant totals) or a real entry past the cut, silently — the
  truncation carries no signal that anything was lost.  The pipeline's
  apparent success can also be ``head``'s exit status rather than
  ``check_rst``'s unless the caller preserves the producer status.
  ``--quiet``, bare ``outline``, and ``--sections-only`` already bound
  output through explicit display contracts, while ``--outline-depth``
  additionally reports exactly how many entries it hid.  Reach for one
  of these first; when only a hard line budget fits, use
  ``--max-output-lines`` above.  A piped line-count guess that happens not
  to lose anything today is luck, not a guarantee for the next file.

``grep`` to recover one thing from a noisier whole
  Two different temptations, two different existing answers.  Findings
  buried in progress noise: ``--quiet`` already strips everything but
  findings, their once-per-kind shared rationale, the requested report,
  and the summary — see "De-facto compiler output" below, which is what made the old
  ``grep '^⚠'``/``grep 'WARNING:'`` habit largely moot.  One specific
  structural entry buried in a large ``outline``: ``context ENTRY``
  (see above) resolves it exactly, with its full sibling/parent/
  reference context attached — something no grep over raw markup can
  reconstruct.

``--no-warnings`` is not an answer to either reflex.  It is a destructive
finding-class filter, not a non-destructive verbosity control: it removes
WARNING diagnostics from the report, and the summary then says how many it
suppressed (``0 warning(s) (3 suppressed by --no-warnings)``).  Use it only
when an errors-only answer is explicitly wanted, never as a generic way to
shorten an ordinary validation report.

Neither rule is absolute.  A deliberately targeted pipeline over a separately
retained, complete report — ``grep`` for one known, stable substring while the
full result and producer exit code remain inspectable — can be a reasonable
*addition* to a check.  It is not permission to search raw RST for a heading:
an exact known heading belongs to ``context``, while unknown structure belongs
to ``outline``.  Never pipe *instead of* running the validation loop's own
steps; use a pipe only alongside the complete report when the native controls
genuinely do not fit.

==========================
De-facto compiler output
==========================

By default, finding lines are bare ``path:line: WARNING: message`` or
``path:line: ERROR: message`` — nothing before the path, nothing
decorating the severity word beyond the word itself.  This is the
shape generic tooling already knows how to consume: an IDE's
jump-to-error, a build-task problem matcher, anything that expects
gcc/clang/mypy-style diagnostics.  A leading glyph — even a single,
consistent one — breaks that: it puts a character before the path
that the tooling's pattern doesn't expect.

For bare Git selection, resolve selected file paths in findings from the
worktree root, even when the command runs from a subdirectory.

``--quiet`` is the supported way to see findings without progress narration.
A leading glyph was once tried and removed; that history is recorded under
"Operational history behind the guide" in :doc:`development`, and historical
roadmap examples of it are evidence, not recommended usage.

The one thing that is *not* a per-finding diagnostic — the shared
rationale a repeated finding kind prints once per run (see "Verbosity
levels" above and :doc:`example`) — stays
un-decorated too, but for the opposite reason: it was never meant to
look like a diagnostic line at all.  It carries no path, no line, no
severity word, the same shape as the outline's ``levels:``/``blocks:``
legend lines — metadata about the run, not a location a reader would
ever jump to.

Within each phase, findings print in source order, whichever checker produced
them: effective composition order first — included content sits at its
``include`` directive — then line, then a fixed rule order.  A shared
rationale prints directly after the first finding it explains, so it can never
look attached to an unrelated finding above it.  JSON findings follow the same
order.  A line check_rst could not prove ends with ``(approximate line)`` and
carries ``location_exact: false`` in JSON; the finding still counts.

===========================================
Phase 3: Sphinx integrity and diagnostics
===========================================

After adding ``:doc:``/``:ref:`` links (the daily business of summary and
aggregation pages), the check with ``--sphinx-src`` runs a real
``sphinx-build`` and reports broken references in the checked files.
An LLM writes links confidently; this is the stage that catches the
wrong ones.  Malformed RST can visually resemble correct RST and fool
both humans and models — docutils is not fooled.  When the parser and
your impression disagree, the parser is right.

The subprocess always uses the same Python interpreter as ``check_rst``;
it never picks an unrelated ``sphinx-build`` from ``PATH``.  A non-zero
Sphinx exit is always an ERROR even when the captured output contains only
WARNINGs, so a failed build cannot look successful merely because it also
printed a selected-file warning.  The runtime preamble records the Python,
docutils, pygit2, and libgit2 versions that shaped source selection and
checking; verified mode adds Sphinx.

Some useful Sphinx concerns are not reliable selected-file diagnostics.
In particular, a document can be included by multiple toctree entries —
twice in one parent or once from each of several parents — while Sphinx
anchors or phrases the concern somewhere other than the file being checked.
Phase 2 therefore derives that anomaly from Sphinx's resolved
``env.toctree_includes`` graph and reports it against every selected parent
or child implicated in it.  The graph check survives incremental-cache
reuse; retaining the configured build directory remains the normal,
fast path.

A broken reference's own WARNING names its likely fix, as in this Journal
example: ``unknown document: 'calendar/2026/07/2026-07-1/Notes' [ref.doc] —
did you mean: 'calendar/2026/07/2026-07-17/Notes'?``.  The suggestion comes from the
SAME live Sphinx environment Phase 2 already built for this run —
``env.found_docs`` for a broken ``:doc:``, ``env.domaindata['std']
['anonlabels']`` for a broken ``:ref:`` — matched with
``difflib.get_close_matches`` (cutoff 0.6); never ``objects.inv``,
which needs a completed HTML build and holds less than the env
already in hand.  No candidate close enough means no suggestion is
appended — the WARNING is unchanged, not padded with a guess nobody
asked for.

An undefined ``:ref:`` label can also name a selected title which a pending
adornment fix will restore.  The WARNING remains visible.  When the live
project has ``sphinx.ext.autosectionlabel`` loaded, and its document-prefix
and maximum-depth settings prove that the fixed title produces exactly the
missing label, the diagnostic names the title and source line, asks for a
rerun after ``fix``, and puts that exact label first in ``did you mean``.
The annotation is withheld when any part of that proof is missing — for
example, when the title's file was not selected or the configured depth
excludes it.  An ordinary fuzzy match is never presented as proof of a
pending label.

This closes the "guess and wait" loop that broken
references used to leave entirely to you: previously, fixing a typo'd
target meant re-running the whole check to find out if your guess was
right; now the first run already names it.

=================================================
refs: who this file points at, who points at it
=================================================

``check_rst refs FILE`` (with project configuration, or explicit
``--sphinx-src``) prints two lists: every
``:doc:``/``:ref:``/``:term:`` target and resolved toctree child *FILE*
itself writes (``outgoing:``), and every OTHER file whose role or
toctree edge resolves to *FILE* (``incoming:``).  Toctree globs are
shown as the actual child documents Sphinx expanded them into.  The incoming
half answers the question summary-page maintenance keeps asking — in Journal,
"which aggregation pages already point at this calendar note" — which otherwise
means a corpus-wide grep and manual cross-checking; here it is one command.  A self-contained mode, same
family as ``compare --snapshots``: incompatible flags or extra file arguments
are rejected, never silently ignored.

Both lists come from the SAME live Sphinx environment Phase 2 already
builds — never ``objects.inv``.  Outgoing reads *FILE*'s own doctree
for ``sphinx.addnodes.pending_xref`` nodes: the raw, still-unresolved
target text an author wrote, present because resolution happens later,
during a builder's write phase, and is never written back to the
pickled doctree (confirmed by direct probe, 2026-07-22).  Toctree edges
come from each node's Sphinx-resolved ``includefiles`` list — explicit
entries and glob expansions, but not external URLs.  Incoming is that
combined scan run once per document across the whole project, kept to
whatever resolves to *FILE*'s own docname — measured at ~2.6 seconds
across Journal's 1444 documents, fine for an on-demand
command, not something to pay on every default run.  A role target that
doesn't resolve prints ``BROKEN`` in the outgoing list — Phase 3 already
reports why (and, since the previous section, suggests the fix); this
list exists to show what's THERE, not to duplicate that diagnosis.

``check_rst refs --target LABEL`` instead reports uses of one valid Sphinx
label across the project, including uses in the defining document.  It
requires the written label name to match and resolve, so references to other
labels in the same file are excluded.  Use ``targets --exact LABEL`` to
locate the definition; use ``refs --target LABEL`` to find its users.

A missing label still exits 1.  If its spelling exactly matches a Sphinx
document name, the diagnostic suggests ``check_rst refs FILE`` to list the
document's incoming references.  The suggested file path is relative to the
working directory when it lies beneath it and absolute otherwise.

=============================================
compare: explain changes that already exist
=============================================

``diff`` previews what check_rst's own fixer *would* change.  ``compare``
instead explains changes already present between Git states.  With no state
option it compares ``HEAD`` to the worktree, including staged and unstaged
content while reporting their hunk counts separately and listing each
component hunk under ``Change sources``::

    $ check_rst compare
    Comparison: HEAD -> worktree (1 staged hunk, 1 unstaged hunk)
    docs/guide.rst: modified, 2 hunks (+3 -3)
      82 -> 82: section "Documentation set" [owned]
      92 -> 92: section "Documentation set" [owned]
    Section comparison:
      docs/guide.rst: topology/adornments unchanged
    Change sources:
      staged: docs/guide.rst 79 -> 79
      unstaged: docs/guide.rst 92 -> 92

``Section comparison`` reuses the same topology/adornment facts described
below for ``--snapshots``.  It prints for every changed file, even when
nothing structural moved — stating that fact explicitly is the point,
rather than a block that only appears when there is something to report.

Use ``--staged`` for ``HEAD`` to index, ``--unstaged`` for index to
worktree, ``--from REV`` for a revision to the worktree, or ``--from OLD
--to NEW`` for two revisions.  Positional paths form an allowlist over
the selected Git changes; unchanged files are not invented.  Added,
untracked, deleted, exact renamed/copied, and unborn-HEAD files have explicit
outcomes.  A rename remains relevant when either its old or new path has the
``.rst`` suffix, so moving a document to a non-RST format is not silently
lost.  Non-UTF-8 input and a worktree that changes while it is being read fail
visibly instead of producing a mixed-state report.

The compact report uses zero-context Git deltas to map each hunk to the
deepest owning section.  A hunk crossing owners remains ``mixed`` and content
outside a parsed section remains ``unmapped``.  ``--patch`` appends Git's
unified patch; ``-U N``/``--unified N`` sets its context and implies
``--patch``.  Context is presentation only: it never expands the ranges used
for ownership or semantic classification.

For a portable before/after artifact, ``compare --snapshots OLD.json
NEW.json`` answers the structural question from two ``check --format=json``
dumps without reading the current RST project::

    $ check_rst check --format=json guide.rst > before.json
    ... edit guide.rst: add a "Rollback" section with a bold opener ...
    $ check_rst check --format=json guide.rst > after.json
    $ check_rst compare --snapshots before.json after.json
    Summary:
      files_checked: 1 -> 1 (0)
      errors: 0 -> 0 (0)
      warnings: 0 -> 1 (+1)

    guide.rst: changed
      outline: +1 section(s), topology changed
        + guide:Rollback
      findings: +1 added, -0 resolved
        + WARNING: bold paragraph opener 'Emergency stop:'

One line answers "did the edit do what I think it did": one new section, which
changes the topology by definition, and one new WARNING to review — not "same
warning count, same categories as before" verified by eye across two large
blobs.  Surviving sections are compared independently for adornment, depth,
parent, and relative sibling order.  Therefore inserting a sibling does not
falsely report every later sibling as reordered, while changing only the
adornment convention produces the explicit result ``topology unchanged`` plus
one ``adornment changed: ID ('#o' -> '*o')`` line per affected section.  The
comparison uses complete title styles, so changing only a title's form, for
example from ``*o`` to ``*u``, is such an adornment change too.  A snapshot
written before outline recorded the form shows characters only
(``('#' -> '*')``); against it, identical source never appears to change
style.

Matching is deliberately not by line number: files are matched by path,
outline entries by their stable ``docname:title`` id (the section identity
defined under "Entry selectors" above), findings by ``(severity, text)``.
A finding that only *shifted* lines because of an unrelated earlier
edit must never appear as both resolved and added — matching on content
instead of position is what makes that true.  Sphinx findings are compared
the same way, separately from per-file findings, so one warning replacing
another cannot disappear behind an unchanged warning count.  The comparison
also warns when schema, heuristic/verified mode, or runtime provenance
differs; a Sphinx-version change is evidence about the comparison, not a
structural document change.  Self-contained: no RST
is read or checked, and project, patch, and file-selection flags do not apply
alongside it — the two arguments are always JSON files, never the documents themselves.
Malformed JSON, a non-object top level, or data missing the required
``files``/``summary`` report shape fails with a clean diagnostic rather
than a traceback or an invented empty comparison.

.. _adopting-new-project:

*****************************************
Adopting ``check_rst`` in a new project
*****************************************

A new project should not copy this guide into its contributor instructions.
It should carry the few facts and decisions that only that repository can
know, then point to the installed command and this documentation for the
universal contract.  The result must still be self-contained for a cold
reader: a contributor or agent arriving with no conversation history needs to
know which files are maintained, which command may write, and how to recover
structure before editing.

The adoption order matters.  Declare the Sphinx facts, inspect the existing
tree read-only, decide whether a full-tree baseline really exists, and only
then connect an aggregate formatter or release gate.  Doing those steps in the
opposite order can turn an unknown historical corpus into an accidental
whole-file normalization request.

===========================
Declare the project facts
===========================

Install ``check_rst`` once for the host as described in :doc:`integration`,
make its launcher available on ``PATH`` to interactive and non-interactive
processes, and verify the interface actually being adopted::

    check_rst --version
    check_rst --help
    check_rst check --help

Record a minimum version in project instructions when the workflow depends on
a particular subcommand or safety predicate.  Do not infer a version from a
remembered installation path.

At the repository root, commit the confirmed Sphinx facts::

    sphinx-src = "docs"
    build-dir = "/tmp/my-project-sphinx-build"

Use ``sphinx-src = "."`` when ``conf.py`` is at the repository root.  Choose a
per-project build directory so unrelated repositories never share doctrees.
Verified mode imports ``conf.py`` and every configured extension, so enable it
only for a trusted project and ensure those extensions are importable by the
same interpreter that runs ``check_rst``.  The next section specifies the
complete configuration contract.

===============================================
Establish the baseline before enabling writes
===============================================

Run the first tree audit read-only from the repository root::

    check_rst check --skip-fixable --recursive docs
    check_rst diff --fast --recursive docs
    check_rst check --recursive docs

The first command still reports non-fixable ERRORs and can exit 1.  The second
returns 1 when it has a patch to show.  Neither result authorizes a bulk fix:
review semantic WARNINGs, generated or externally owned files, and the full
mechanical preview before deciding what the project maintains.

There are three useful outcomes:

- A clean tree can become an explicit full-scan baseline.
- A historical tree with unrelated findings should begin with bare Git scope;
  normalize it later in dedicated, reviewable changes rather than hiding the
  debt or absorbing it into the first feature edit.
- Generated, vendored, or externally authored RST may remain outside the
  maintained baseline.  Record the ownership reason and use a direct native
  recursive command with repeatable ``--exclude`` patterns for the supported
  remainder.

For routine edits, the project adopts the same safe loop regardless of the
full-tree decision::

    check_rst check --skip-fixable
    check_rst fix --fast
    check_rst check

Bare mode is the ordinary Git-scoped workflow.  Explicit filenames and
``--recursive`` are deliberate whole-file requests.  When unrelated RST edits
share the worktree, pass the same owned-file allowlist with ``--git-scope`` to
all three commands.

=====================================================
Keep a cold-reader contract in project instructions
=====================================================

An ``AGENTS.md``, ``CLAUDE.md``, contributor guide, or equivalent instruction
file should explain the local workflow without becoming a fork of
``check_rst`` documentation.  This is a suitable starting template::

    RST uses the system-installed check_rst command.  Universal syntax,
    options, and semantic rules belong to check_rst COMMAND --help and its
    guide/rules documentation; this repository records only local facts.

    .check_rst.toml declares <Sphinx source> and <build directory>.  After an
    RST edit run:

        check_rst check --skip-fixable
        check_rst fix --fast
        check_rst check

    Review WARNINGs and non-fixable ERRORs before mutation.  Bare selection is
    Git-scoped; explicit files and --recursive mean whole-file intent.  In a
    shared dirty worktree use the same owned-file --git-scope allowlist on all
    three commands.  fix --fast takes no Sphinx options.  Put explicit
    --sphinx-src and --build-dir only on the two check commands.

    For a new heading, write a nine-character check_rst title placeholder (a
    check_rst convention, not RST syntax) in the style of its sibling titles,
    as outline shows it on their lines: *o means the same line above and
    below the title, *u an underline only.  Leave a blank line before and
    after.  Use outline's next free section character for a new depth.  Let
    fix --fast compute the adornment geometry; never count adornment
    characters, not even in a scratch file.  Never use one character both
    with and without an overline in a file: Docutils reads the two forms as
    two styles, and fix refuses that ambiguity.

    Global options such as --sphinx-src and --no-config go before the
    command: check_rst --no-config check FILE.

    For a cold reader, use check_rst outline FILE when the structure or target
    is unknown and check_rst context ENTRY FILE for one known entry or
    explicit label.  Use check_rst targets --exact LABEL when its file is
    unknown.  These queries report physical locations.  Use refs FILE for
    document links, refs --target LABEL for exact label uses, and compare to
    explain an existing Git change.  Read a reported range directly; a raw
    text match alone cannot establish depth, parentage, or entry boundaries.
    Do not truncate check_rst output or a diff preview with a pipe.

Replace the angle-bracket facts and add only repository-specific policy:
maintained directories, exclusions, generated-document provenance, ownership
boundaries, release commands, required launchers, and a minimum compatible
version when one exists.  Keep the explanation of the three-step loop and the
reader-command choice: a bare list of commands is not enough for a fresh
contributor to distinguish semantic review, mutation, and final validation.
Check the installed command's help before adopting newly added reader verbs
in a downstream instruction file; a worktree implementation and an older
installed command can report the same version before the next release.

Do not copy the exact adornment hierarchy, width/spacing rules, phase
internals, option matrices, or historical bug rationale.  Those details are
owned here and by the installed help; copying them creates an independently
stale contract without adding a project decision.

========================================================
Add ``check_formatting`` only after the scope decision
========================================================

``check_formatting`` is an optional aggregate orchestrator, not a replacement
for ``check_rst``'s semantic pre-fix review.  It resolves the system
``check_rst`` command from ``PATH``.  Add ``rst`` to the consuming project's
``.check_formatting.toml`` only after the normal Git-scoped workflow works::

    checks = ["python", "mypy", "rst"]

If the first audit established a maintained full documentation baseline, also
declare its recursive root::

    [rst]
    dir = "docs"

The default aggregate scope preserves ``check_rst``'s bare Git selection.
Explicit files remain whole-file requests.  ``check_formatting --all`` maps
the RST checker to a recursive scan and therefore requires ``[rst].dir``.
Omitting that table for a historical corpus is deliberate: ordinary changed-
file checks still work, while an unconditional RST scan fails clearly instead
of silently substituting a smaller scope.

The aggregate wrapper does not translate its generic ignore file into native
RST exclusions.  If one external document must stay outside a release audit,
split the gate and preserve that fact in the consuming project::

    check_formatting --all --checks python mypy
    check_rst check --recursive docs --exclude external-document.rst

Use the actual non-RST checker names configured by the project.  The precise
adapter mapping and configuration schema belong to `check_formatting's own
documentation <https://github.com/dememax/check_formatting/blob/main/docs/check_formatting.rst>`_;
the consuming project should document only why it chose its scope and
exceptions.

======================================
Verify the adoption as a cold reader
======================================

Before treating the integration as complete, verify all of these from a fresh
shell and repository root:

- ``check_rst --version`` resolves the intended system installation.
- Output names the committed configuration and the expected Sphinx source.
- The read-only recursive audit has an explicit disposition for every
  generated, external, or historical file.
- A disposable fixture or dedicated test branch completes the changed-file
  three-step loop without risking untouched project history.
- ``outline`` for an unknown target and ``context`` for a known entry both
  provide usable physical ranges without a raw-text search.
- ``targets --exact LABEL`` locates a known label whose file is unknown, and
  ``refs --target LABEL`` reports its exact users.
- Shared-worktree instructions preserve the same ``--git-scope`` allowlist
  across review, fix, and final validation.
- If ``check_formatting`` is enabled, its ordinary RST scope passes; its
  ``--all`` RST scope either passes against a declared ``[rst].dir`` or fails
  intentionally because the project documented that no full baseline exists.
- Project documentation records local scope and exceptions, while contributor
  instructions retain the cold-reader workflow and link back here for the
  universal rules.

**************************************************************
Per-repo configuration: ``.check_rst.toml`` and ``--config``
**************************************************************

A repository declares its own facts in ``.check_rst.toml`` at its root
(the whole file is the table; ``pyproject.toml [tool.check_rst]`` is
the alternative — the dedicated file wins when both exist).  This
repository's own file, complete::

    sphinx-src = "docs"
    build-dir = "/tmp/check-rst-sphinx-build"

The two optional role keys are arrays of glob patterns::

    standalone = ["appendix.rst"]
    fragments = ["parts/**/*.rst"]

``standalone`` says that a file is also a document of its own even when a
visible file includes it.  ``fragments`` says that an includer exists outside
the discovery roots.  The detailed matching and safety contract is under
"Include contexts and discovery roots" above.

With the path keys committed, the
bare commands run in verified mode with Phase 3 — the three-step loop
needs no long options, and every repo can carry different facts (a
repo whose ``conf.py`` sits at its root instead uses ``sphinx-src = "."``).

This is **declaration, not auto-detection** — nothing is guessed,
someone committed these values.  Automatic discovery and explicit
selection have separate, deterministic contracts.

====================================================
Automatic discovery stays at the working directory
====================================================

Without ``--config`` there is no parent-directory walking: run
``check_rst check`` from the repo root to apply its declaration.  Bare Git
selection resolves porcelain paths against
``git rev-parse --show-toplevel`` when invoked from a repository
subdirectory, but it does not implicitly inherit a parent directory's
check-rst configuration.

=============================================
Explicit selection works from any directory
=============================================

Pass either supported file explicitly to select its project from an
unrelated working directory::

    check_rst --config /repo/.check_rst.toml check /repo/docs/page.rst
    check_rst --config /repo/pyproject.toml check /repo/docs/page.rst

The dedicated file's whole document remains the table; an explicitly
selected ``pyproject.toml`` uses ``[tool.check_rst]``.  ``--config``
suppresses automatic discovery in the invocation directory.  A relative
config filename is itself resolved from that invocation directory.

Relative ``sphinx-src`` and ``build-dir`` values resolve from the
selected config's directory.  With no positional files, bare Git
selection and diff scoping also run from that directory::

    check_rst --config /repo/.check_rst.toml check

Positional files and ``--recursive`` directories retain normal CLI
semantics: their relative paths resolve from the invocation directory,
not the config directory.

===========================
Applied values are echoed
===========================

When a configuration file is loaded, a non-quiet run starts with a line such
as ``config: .check_rst.toml — sphinx-src=docs, build-dir=/tmp/check-rst-sphinx-build``
for automatic discovery (this repository's own echo), or the selected config's
absolute path for ``--config``.  The ``--format=json`` model carries the same
``config`` object saying which file supplied which values.
Its ``roles`` member records every declaration, its source and its matches.

In verified mode, full ``check``, ``fix`` and ``diff``, ``outline --with-findings``,
``refs`` and ``targets`` print a ``Sphinx settings:`` line before ``runtime:``.
Structure-only ``outline`` and verified ``context`` put it first in the report.
The line shows the effective configuration file, Sphinx source and build
directory, with the origin of each.  Paths beneath the working directory
are relative to it, the working directory itself is ``.``, and other paths
are absolute.  A temporary build is described as the default policy.
Explicit ``--quiet`` suppresses the line on commands that accept it.
Normal verified ``check --format=json`` reports carry the same settings in
the ``sphinx_settings`` member with absolute paths and the default build
represented by a null path.

The JSON model also carries a schema version and structured runtime metadata.
Normal verified output prints the corresponding concise
``runtime: check_rst …, Python …, Sphinx …, docutils …, pygit2 …/libgit2 …`` line.
When prose-word sampling is requested, snowballstemmer's version joins the
runtime record because it affects grouping and typo candidates.

===============================
CLI paths override; roles add
===============================

The config's TOML and schema are always validated.  An overridden path
value is not applied or checked for ``conf.py``/directory existence.  A
config-supplied ``build-dir`` without ``sphinx-src`` is reported as inactive
and never created; it may be a valid partial declaration overridden by a
later CLI invocation.  In contrast, an explicit ``--build-dir`` without a
resolved Sphinx source is almost certainly a command mistake and fails with
both remedies: ``--sphinx-src DIR`` or ``--config FILE``.
Role options do not override: repeatable ``--standalone`` and ``--fragment``
patterns add to the configured arrays.  ``--no-config`` removes the configured
ones while retaining command-line declarations.

=============================================
Unknown keys and invalid values fail loudly
=============================================

A typo'd ``sphix-src`` or ``fragment`` silently ignored would be worse than no config
at all (the same fail-loudly precedent as ``--sphinx-src`` without a
``conf.py``).  An explicitly requested config that is missing, not a
regular file, malformed TOML, or empty also fails before Git discovery,
any checking phase, or ``fix``.  A malformed, unmatched, unreadable, or
root-escaping role pattern likewise fails and names its source.  ``refs`` and ``targets`` accept ``--config``
because they need project settings; ``compare --snapshots`` rejects it because
that mode is self-contained and reads no RST project.  Git-backed ``compare``
accepts ``--config`` to select the repository root.

The same actionable verified-mode error applies to every query or option
that needs a live Sphinx environment: ``refs``, ``targets``, explicit
``--build-dir``, and
``--no-toctree``.  On ``check`` the last also requires ``--format=json``;
otherwise it would do nothing.  On ``outline`` and ``context`` — the other
two verbs that carry ``--no-toctree`` — an outline consumer is guaranteed
by the verb itself, so no separate requirement applies.

For a foreign repository: run heuristic (no flags) until its
``conf.py`` location is confirmed, then propose committing a
``.check_rst.toml`` there — after which that repo's bare commands are
verified too, and its facts travel with its history.

******************
Auditing a scope
******************

For a directory of notes, a project's docs tree, or an external repository::

    check_rst check --recursive <dir> --skip-fixable        # non-fixable findings
    check_rst diff --fast --recursive <dir>                 # fast mechanical preview
    check_rst diff --recursive <dir>                        # preview plus complete validation
    check_rst check --recursive <dir> --exclude <name> ...  # skip specific files

Multi-document review has a correct order, not just a correct command
set: normalize each document before reasoning across all of them,
never the reverse — a hierarchy question asked against an unverified
file gets an unverified answer.  Concretely: (1) ``--skip-fixable``
surfaces this document's own latent structural candidates (bold
openers, rubrics); (2) the AI turns the ones that are genuine sections
into real placeholder headings; (3) ``fix`` normalizes the result;
(4) a bare confirm run verifies convergence; only once every document
in scope has been through 1–4 does (5) cross-document reasoning
(``refs``, ``compare``, a summary or aggregation page) run against
verified structure instead of raw markup.  Skipping straight to step 5
on a scope that never passed 1–4 means every cross-document answer
inherits whatever the unverified documents got wrong.

Before any ``fix`` across an audited scope, check the target repository for
uncommitted changes and preview with ``diff``.  A normalization pass must never
mix with somebody else's in-progress edits; when such edits exist, protect them
with ``--git-scope`` or wait until they are committed.

``--recursive`` discovers ``*.rst`` natively (no shell, so spaced
filenames are safe) and always checks in full — which is exactly why an
audit never runs ``fix`` automatically (see History protection).  The
``--exclude`` option is valid only with ``--recursive``; using it in any
other mode is an argument error rather than a silently ignored filter.
Matching is ``pathlib.PurePath.match()``, repeatable: a bare filename
pattern (``coding-standards.rst``, no slash) matches that name at *any*
depth under the recursive root, not only a full-path exact match.
Likewise, ``--outline-depth`` must be at least 1, and it exists only on
``outline``'s own parser, so passing it elsewhere is an ordinary
"unrecognized argument," not a runtime combination check.  Output modes
are separated structurally now, not merely rejected at runtime:
``outline`` (structure-only by default) and ``check --format=json`` are
different subcommands, so ``--sections-only``/``--outline-depth`` —
defined only on ``outline``'s own parser — can never even be passed
alongside ``--format=json``; and ``check --format=json`` cannot fix
files.  ``--no-warnings``, when
explicitly chosen for a query, filters warnings consistently from per-file
findings, Sphinx findings, word-statistics diagnostics, and the summary.
:doc:`rules` documents each semantic rule's rationale and its allowed
dispositions.

******************************************************************
Standalone documents and foreign projects: the two Phase 2 modes
******************************************************************

The tool is routinely pointed at unrelated repositories' documentation trees
and at standalone
documents — a single exported ``.rst``, a pasted cheatsheet, a file with
no Sphinx project around it at all.  ``check_rst`` has an explicit answer
for that situation, and knowing which mode you are in matters.

======================================
Verified mode: with ``--sphinx-src``
======================================

``--sphinx-src DIR`` builds a real, in-process Sphinx environment: the
structure behind ``outline`` (headings *and* code-blocks) is resolved
exactly as a real build would resolve it, and Phase 3 runs
``sphinx-build`` for cross-reference integrity.  Verified mode requires
Sphinx ``>=9.2,<10``.  The CLI checks the range before loading the project's
``conf.py`` and extensions, as described in :doc:`integration`.  ``DIR`` must
contain ``conf.py``.

Selected files that Sphinx reads as documents use verified Phases 2 and 3.
A selected ``.rst`` outside ``DIR`` or excluded by Sphinx still gets Phase 0/1
checks and fixes.  The file record in JSON identifies its heuristic mode.

The location is **never auto-detected**, even when a ``conf.py`` is
sitting right there in the working directory.  This is deliberate: a
tool that sometimes guesses your Sphinx configuration and sometimes
doesn't, with no way to suppress the guess, is worse than one that is
always explicit.  A configured project states the location as a fact in its
``.check_rst.toml`` (this repository declares ``docs``); for any other
repository it must be *confirmed* — ask the user when genuinely unknown — and
each repo should get its own ``--build-dir`` (e.g.
``/tmp/<repo>-sphinx-build``).

``--build-dir`` itself is optional even in verified mode: omit it and a
unique temporary directory is created for the run and removed again
once it finishes, at the cost of Sphinx recompiling every page fresh
each time (see "The three-step loop" above on why a fixed
``--build-dir`` is worth setting for repeat runs); pass it explicitly
and you are responsible for its own cleanup instead.  Concurrent check_rst
processes that name the same persistent build directory serialize their full
verified cache use through ``.check_rst.lock``.  Sphinx writes environment and
doctree pickles in place, so this covers both the build and later reads; use
separate build directories when actual parallel Sphinx work is required.

Verified ``outline``, ``context``, ``refs`` and ``targets`` can write to the build
directory while answering a query.  Their ``Sphinx settings:`` line identifies
the effective destination before cache use.  For ``outline``, those settings
apply to the command even when every selected file uses heuristic structure.

That lock protects the build directory's own cache artifacts, not arbitrary
source files elsewhere in the project.  Resolving cross-references needs an
up-to-date environment, so any sibling document that changed — not only the
one explicitly checked — is legitimately re-read as part of one build; if
something outside check_rst (another agent's edit, an editor's save) is
writing that sibling at that exact moment, the read can tear.  check_rst
detects this directly rather than trusting a possibly-torn result: every root
document in Sphinx's final reread set is snapshotted at the last supported
event before reading and rechecked after the build.  The signature includes
device and inode identity, size, and nanosecond mtime/ctime, so atomic
replacement and a same-size write with a preserved mtime remain visible; a
mismatch proves a concurrent change landed during this exact build.  The first
such build retries once, silently, explicitly forcing every suspect document
back into Sphinx's reread set rather than relying on its mtime cache — this
clears every time it has been observed under real parallel agent use.  Still
unstable after that retry is a persistent signal, not noise: reported
explicitly by file name rather than folded into the findings, without failing
the run.  Files consumed inside a document by ``include`` or
``literalinclude`` are Sphinx dependencies, not root documents in this event's
reread set, and are outside this detector's stated boundary.

==========================================
Heuristic mode: without ``--sphinx-src``
==========================================

Omit ``--sphinx-src`` and nothing is guessed: Phase 3 is skipped
entirely, and Phase 2's code-block detection switches to a pure
text-search fallback, **clearly labeled as heuristic in the output**.
Everything else keeps full strength — Phase 0 hygiene, all Phase 1
rules, the placeholder workflow and ``fix``, heading outlines — none
of that ever needed Sphinx.

Why the heuristic exists at all: bare docutils cannot parse Sphinx-only
directive options (``:caption:``, ``:linenos:``, …) — the directive
fails and the code-block *silently vanishes* from the parse tree rather
than being detected.  An AST-based detector therefore loses recall
invisibly, the worst way to lose it.  The text search restores full
recall at the cost of two known, accepted limitations, both found by
real corpus differential tests and documented in the tool:

* a ``.. code-block::`` merely *quoted as example text* inside another
  real code-block is double-counted — without an AST there is nothing
  to guard against it (a cheatsheet documenting RST syntax itself hits
  this repeatedly);
* the ``code``, ``code-block``, and ``sourcecode`` aliases are treated
  as equivalent even though docutils' ``code`` accepts fewer options —
  per-alias validation would mean hardcoding a slice of Sphinx's own
  directive registry.

============================
How to treat the two modes
============================

-----------------
Trust the label
-----------------

Heuristic output says it is heuristic; treat its code-block inventory
as best-effort, never as verified fact.  When a task depends on exact
structure, obtain the ``conf.py`` location and re-run in verified mode.

-----------------------------------------------
Sphinx membership is not toctree reachability
-----------------------------------------------

A source file under ``DIR`` can be absent from every toctree and still
be a real Sphinx document: Sphinx discovers and parses such orphans into
``env.found_docs``.  It remains valid verified input.  "Not part of the
``--sphinx-src`` environment" instead means Sphinx did not discover the
file at all (outside ``DIR``, excluded by configuration, or not a source
type); that is a hard error, never a heuristic fallback.

------------------------------------------------
Fixing foreign content needs one extra caution
------------------------------------------------

``fix`` remaps adornment characters to *this* project's preferred
ranking — a document written entirely with ``~`` headings gets
rewritten to ``#``.  On content from another project, always run
``diff`` first and confirm the rewrite is wanted; and check the
target repo for uncommitted changes before writing, the same
Git-hygiene precaution "Auditing a scope" above already recommends
before any multi-document normalization pass.

--------------------------------------------
Adopting and re-syncing a foreign document
--------------------------------------------

A foreign document adopted into a project — for example Markdown converted with
pandoc, normalized with ``fix``, and periodically re-synced from upstream —
has two kinds of decisions.  ``fix`` reproduces the adornments on every re-sync;
the semantic decisions it cannot infer are not reproduced.  Record them where
they survive the next conversion:

* A reviewed ``retain`` decision belongs in ``.check_rst-retained.toml``, whose
  source-digest identity survives line shifts across re-syncs (see "Retained
  WARNINGs: recording a reviewed decision").
* A bold-to-heading promotion must be re-applied after each conversion; list
  it in the adopted file's own header so the judgment is neither silently lost
  nor silently redone differently.

Before any structural operation, run ``outline --sections-only`` and read the
source from its beginning through the first reported section.  The legend shows
whether there is one depth-1 section or a competing-title defect, and the
source start shows whether front matter or introductory body content changes
how that section functions.  If the document already has one intended title,
edit its text in place to rename it.  Use ``entitle`` only to deliberately
preserve the existing top-level content as a visible child of a new title, or
to repair competing titles in a self-contained source.  Always run the preview
and review the complete diff as a separate step before ``--apply``: seeing the
old title remain one level deeper is the evidence that the operation wraps
rather than renames.  The sessions that established these rules are recorded
under "Operational history behind the guide" in :doc:`development`.
