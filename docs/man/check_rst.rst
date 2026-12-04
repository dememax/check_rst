.. Copyright (C) 2026 Maxime P. DEMENTYEV
.. SPDX-License-Identifier: GPL-3.0-only
.. Main command manual page — check_rst project

##############
check_rst(1)
##############

******
NAME
******

check_rst - check, fix, and query reStructuredText and Sphinx documentation

**********
SYNOPSIS
**********

.. code-block:: text

   check_rst [GLOBAL-OPTION]... COMMAND [COMMAND-OPTION]... [FILE]...
   check_rst --help
   check_rst --version
   check_rst --contract-version

*************
DESCRIPTION
*************

``check_rst`` is a deterministic front end for reStructuredText.  A command
is required: ``check`` and ``diff`` serve reviewers, ``fix``, ``list-table``,
and ``entitle`` perform bounded source transformations.  ``outline`` and
``context`` query document structure; verified ``targets`` and ``refs`` query
the live Sphinx project.  ``compare`` explains
changes between Git states or two prior machine-readable reports, and
``hierarchy`` prints the live adornment order.

The executable natively processes ``.rst`` files.  Sphinx verification is
available for trusted projects.  Markdown is not a native input format; see
:manpage:`check_rst-formats(7)`.

****************
GLOBAL OPTIONS
****************

Global options precede the command, in the same style as Git.

``--config FILE``
   Load ``FILE`` instead of discovering configuration in the working
   directory.

``--no-config``
   Disable configuration discovery and use command-line defaults.

``--sphinx-src DIR``
   Use ``DIR`` as the Sphinx source tree, enabling verified Phase 2 and Phase
   3.  The source tree is never inferred automatically.  Verified commands
   check for Sphinx ``>=9.2,<10`` before loading project configuration.

``--build-dir DIR``
   Reuse ``DIR`` for Sphinx output.  It requires ``--sphinx-src``; otherwise a
   temporary build directory is removed after the run.

``--standalone PATTERN``
   Add a standalone role for every matching regular file.  This says that a
   file included elsewhere is also read as a document of its own.  Repeatable;
   quote glob patterns so the shell does not expand them.

``--fragment PATTERN``
   Declare that every matching regular file has an include context outside
   the files check_rst can discover.  Structural mutations then fail closed.
   Repeatable; quote glob patterns.

The two roles are independent and add to declarations from configuration.
``--no-config`` drops configured declarations but keeps command-line ones.
They affect commands that build a title model and are accepted but ignored by
commands that do not.  See :manpage:`check_rst-config(5)` for matching and
discovery-root rules.

``--version``
   Print the package version, copyright holder, and SPDX license expression.

``--contract-version``
   Print the integer CLI contract version for downstream wrappers.
   Increment it when a wrapper-visible command-line or JSON runtime contract becomes incompatible.
   Keep it stable for package releases whose existing wrapper contract remains
   compatible; it is independent of the package version and the JSON
   ``schema_version``.

****************
FILE SELECTION
****************

Explicit files are processed in full.  With no files, Git selects changed and
untracked ``.rst`` files and diagnostics are limited to changed lines where
the command supports findings.  ``--recursive`` treats positional paths as
directories and processes every matching file in full.  ``--git-scope``
instead treats positional files as an allowlist over Git selection.  An
existing directory passed without ``--recursive`` is a usage error, even
beside a valid RST file; it is never silently dropped as a non-RST operand.
``--exclude PATTERN`` (repeatable, valid only with ``--recursive``) skips a
discovered file whose path matches ``PATTERN`` via ``pathlib.PurePath.match``
— a bare filename with no slash matches that name at any depth under the
recursive root.

If Git status or a required changed-line diff fails, the command reports one
worktree error before judging selected files or writing fixes.

********
PHASES
********

Phase 0 checks byte hygiene.  Phase 1 checks RST formatting, hierarchy, and
directives.  Phase 2 resolves Sphinx-aware structure, using the live project
when verified and documented heuristics otherwise.  Phase 3 runs a real
Sphinx build only in verified mode.

*************
EXIT STATUS
*************

``0`` means the requested operation succeeded.  ``1`` means attention is
required: one or more ERRORs, a refused or unresolved query, or a preview whose
output shows that files would change.
``1`` is also the status for a runtime failure the tool detects itself —
including an incompatible combination of otherwise individually valid
options, or an operational failure such as an unreadable file or a Git or
Sphinx build error.  ``2`` is reserved for an argparse-level syntax error
recognized before any command runs at all: an unrecognized option, a
missing required argument, or a value of the wrong type.  WARNINGs do not by
themselves select status ``1``.

****************
TRUST BOUNDARY
****************

Verified mode imports the selected project's ``conf.py`` and extensions,
which execute Python code.  Use it only with trusted projects.

**********
EXAMPLES
**********

.. code-block:: console

   $ check_rst check
   $ check_rst --sphinx-src docs check docs/guide.rst
   $ check_rst diff document.rst
   $ check_rst compare --staged
   $ check_rst outline document.rst
   $ check_rst targets --exact adopting-new-project
   $ check_rst refs --target adopting-new-project
   $ check_rst entitle "Reference Guide" document.rst --apply

**************
MANUAL PAGES
**************

From a source checkout, build and install all registered manual pages below a
private prefix with:

.. code-block:: console

   $ python3.14 tools/install_man_pages.py --prefix "$HOME/opt"
   $ export MANPATH="$HOME/opt/share/man${MANPATH:+:$MANPATH}"

Distribution packagers can stage pages below a package root with ``--prefix
/usr --destdir "$pkgdir"``.  Python wheels do not select a host manual-page
directory.  ``--skip-build --build-dir DIR`` reuses an existing Sphinx man
build, while ``--no-index`` leaves live-prefix index maintenance to the
caller.

***********************
COPYRIGHT AND LICENSE
***********************

Copyright (C) 2026 Maxime P. DEMENTYEV.  ``check_rst`` is licensed under the
GNU General Public License version 3 only, identified by the SPDX expression
``GPL-3.0-only``.

**********
SEE ALSO
**********

:manpage:`check_rst-check(1)`, :manpage:`check_rst-fix(1)`,
:manpage:`check_rst-diff(1)`, :manpage:`check_rst-outline(1)`,
:manpage:`check_rst-list-table(1)`, :manpage:`check_rst-entitle(1)`,
:manpage:`check_rst-hierarchy(1)`, :manpage:`check_rst-reports(1)`,
:manpage:`check_rst-config(5)`, :manpage:`check_rst-json(5)`,
:manpage:`check_rst-formats(7)`, :manpage:`check_rst-rules(7)`,
:manpage:`check_rst-workflow(7)`
