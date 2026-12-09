.. Copyright (C) 2026 Maxime P. DEMENTYEV
.. SPDX-License-Identifier: GPL-3.0-only
.. Check command manual page — check_rst project

####################
check_rst-check(1)
####################

******
NAME
******

check_rst-check - report reStructuredText and Sphinx findings

**********
SYNOPSIS
**********

.. code-block:: text

   check_rst [GLOBAL-OPTION]... check [OPTION]... [FILE]...

*************
DESCRIPTION
*************

Run Phase 0 byte hygiene, Phase 1 RST lint, Phase 2 structure checks, and,
with ``--sphinx-src``, the Phase 3 Sphinx build.  The command does not modify
source files.

With bare Git selection, text reports show selected paths relative to the
worktree root, regardless of the invocation directory.  Explicit paths,
including ``--git-scope`` operands, are shown as supplied.  JSON keeps the
absolute paths of bare-selected files.

When a selected file is included structurally, title-model findings are judged
in its effective documents rather than in a fictitious standalone reading.
Every transitive includer discovered for that file is joined read-only and
whole-file, including during a Git-hunk run, so damage visible only in an
includer still makes the final check fail.  A context-dependent edit is marked
fixable only when every required context is available and agrees.

Conflicting available contexts produce ``include.context-conflict`` as an
ERROR.  An unavailable context produces an exactly anchored, retainable
``include.context-unavailable`` WARNING when the fragment contains structure
whose level depends on it; a title-free contact block produces none.  A proven
ERROR in an available context remains an ERROR beside that warning.

*******************
IMPORTANT OPTIONS
*******************

``--format text|json``
   Select human-readable output or one complete JSON object on standard
   output.  See :manpage:`check_rst-json(5)`.

``--skip-fixable``
   Hide findings that ``fix`` can resolve while keeping WARNINGs and
   non-fixable ERRORs.  This is the recommended first pass before mutation.
   The summary reports how many auto-fixable findings were suppressed;
   ``--verbose`` also names their rule codes and lines.
   For tracked files in Git scope, a separate text advisory counts any
   suppressed findings anchored outside the changed lines, even with
   ``--quiet``.  A hierarchy remap can rewrite headings throughout a selected
   document.  Use ``check_rst diff --fast`` with the same selection to preview
   the edits.

``--no-warnings``
   Hide WARNING findings while continuing to count and report ERRORs.  The
   summary reports how many WARNINGs were suppressed, and no success line is
   printed for a family whose findings were only hidden.

``--no-adornments``, ``--no-directives``
   Disable the corresponding checks.  ``--no-adornments`` includes title
   geometry, hierarchy, and effective single-title enforcement.  Phase 0
   remains enabled.  ``--no-directives`` skips the pseudo-heading warnings
   (standalone bold, bold paragraph openers, rubric) and the
   mistyped-directive warning, from display and counts; nested-markup and
   homoglyph warnings stay.

``--no-toctree``
   Omit toctree expansion from the reported structure only; verified setup,
   include contexts, and incoming references remain complete, so this is not
   a performance option.  Requires ``--format json``, since a text report has
   no equivalent flag to signal that navigation expansion was suppressed.

``--max-output-lines N``
   Bound the human report without changing the exit status.  The final status
   line is always retained.  Incompatible with ``--format json``, which must
   remain complete and valid.

``--quiet``, ``--verbose``, ``--word-samples N``
   Control progress, supporting detail, and prose-word samples.  ``--quiet``
   and ``--verbose`` are mutually exclusive.  ``--verbose`` adds the finding
   code in brackets after the severity of each ordinary finding line.

*************
EXIT STATUS
*************

Return ``0`` after a successful check without ERROR findings.  Return ``1``
for ERROR findings, incompatible options, or an operational failure such as a
failed Git preflight or an unsupported Sphinx runtime in verified mode.
Return ``2`` for an argparse-level syntax error (see
:manpage:`check_rst(1)`, EXIT STATUS).  WARNINGs alone return ``0``.

**********
EXAMPLES
**********

.. code-block:: console

   $ check_rst check --skip-fixable
   $ check_rst --sphinx-src docs check docs/guide.rst
   $ check_rst check --format json document.rst >report.json

**********
SEE ALSO
**********

:manpage:`check_rst(1)`, :manpage:`check_rst-fix(1)`,
:manpage:`check_rst-json(5)`, :manpage:`check_rst-rules(7)`
