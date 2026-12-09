.. Copyright (C) 2026 Maxime P. DEMENTYEV
.. SPDX-License-Identifier: GPL-3.0-only
.. Launcher, doc layers, and test-suite notes — check_rst project

###############################
check_rst project integration
###############################

*****************************
Standalone project boundary
*****************************

The implementation, complete regression suite, product documentation, roadmap,
and release identity live in this repository.  A consuming documentation
project owns only its local facts: ``.check_rst.toml``, Sphinx configuration,
workflow instructions, and any integration smoke tests.

The CLI and JSON schema are the supported external interfaces.  Consumers run
the installed command; they do not import private implementation functions or
reach into this checkout by filesystem path.  This keeps a project such as the
source Journal independent of implementation layout changes.

This repository validates its own checkout from the repository root with
``PYTHONPATH=src python3.14 -m check_rst`` so the validation loop exercises the
implementation under change.  ``AGENTS.md`` defines the self-validation loop.

==============
Installation
==============

The package declares a ``check_rst`` console entry point and requires Python
3.14.  Install it once with a standards-based Python package installer.  It
supports Sphinx ``>=9.2,<10`` and Docutils ``>=0.23,<0.24``.  The suite runs
in a single Docutils 0.23 environment.  The Sphinx floor also applies to
distribution builds.  A host-specific launcher may pin an absolute
interpreter or installed checkout when protection from an activated virtual
environment is required.  Configure that launcher on the host.

The CLI checks ``docutils.__version_info__`` at startup and rejects an
importable runtime outside the declared range.  This diagnoses an old or new
Docutils left by ``--no-deps`` or a system-site installation.  The entry point
imports Docutils-using modules before the gate runs, however, so a future
incompatible Docutils release that already fails during those imports may not
reach the tailored range message.

When a command uses verified mode, the CLI checks
``sphinx.version_info`` against ``>=9.2,<10`` before importing Sphinx
submodules or executing the project's ``conf.py`` and extensions.  The
check uses the major and minor version, so it accepts prereleases of a
supported minor.  A Sphinx release that fails while importing the top-level
package may fail before the CLI can report the range.

Word statistics requested with ``--verbose`` or ``--word-samples`` use
Sphinx's stopword lists independently of this check.  The Sphinx version
check covers only verified mode.

Normal Git integration is provided by ``pygit2`` 1.20 or newer and does not
shell out to the Git CLI.  Version 1.20 makes non-UTF-8 filenames available
through Python's surrogate-escape representation in status, diff, and index
paths.  The CLI checks the imported ``pygit2`` version at startup, so an
environment that bypassed the package resolver fails clearly before relying
on those path APIs.  The ``git`` executable is needed by the test suite's
repository fixtures, not by an installed ``check_rst`` command.

``pygit2``'s PyPI wheels bundle their own ``libgit2`` together with its
OpenSSL, ``libssh2``, and PCRE libraries, independent of any system ``libgit2``
package; a system ``libgit2`` upgrade therefore does not reach a wheel
installation.  A distribution-built ``pygit2`` may link the system library
instead.  The runtime provenance line reports the ``libgit2`` version actually
linked, which is the authoritative answer on a given host.

The console boundary exposes those paths without crashing.  CLI startup
changes a strict UTF-8 standard output, such as an Ubuntu ``fr_FR.UTF-8``
locale gives, to ``surrogateescape`` before installing any report sink:
human reports and unified-diff headers then carry the filename's raw bytes.  A
strict non-UTF-8 standard output uses ``backslashreplace`` instead and shows a
visible ``\udcXX`` escape.  An explicit non-strict policy and standard error
are left alone.  The JSON interface writes UTF-8 bytes directly and uses a
valid JSON ``\uDCXX`` escape; a surrogate-preserving parser plus the platform
filesystem encoder recovers the physical path.  The guide's "History
protection: bare mode and selective Git scope" section is the normative
statement.

The interpreter boundary must still include every Sphinx extension loaded by
consumer ``conf.py`` files.  On Gentoo, the preferred host-wide installation
is therefore a virtual environment created with ``--system-site-packages``
and containing only ``check_rst`` installed with ``--no-deps``.  It reuses the
distribution's coherent Sphinx, docutils, and extension set while the launcher
still prevents an unrelated activated project environment from changing the
entry point.  A fully isolated pip environment is equally valid only when all
extensions required by its consuming projects are installed inside it.

Verified mode loads the selected project's ``conf.py`` and extensions, which
execute Python code.  Use ``--sphinx-src`` or a repository configuration only
for trusted projects.

--------------------------
Manual-page installation
--------------------------

The canonical manual-page sources live under ``docs/man``.  From a source
checkout, the registry-driven installer builds and installs every page listed
by Sphinx's ``man_pages`` setting in ``docs/conf.py``:

.. code-block:: console

   $ python3.14 tools/install_man_pages.py --prefix "$HOME/opt"
   $ export MANPATH="$HOME/opt/share/man${MANPATH:+:$MANPATH}"
   $ man check_rst

The installer places pages under the appropriate ``share/man/man1``, ``man5``,
and ``man7`` directories and then runs ``makewhatis`` or ``mandb`` when one is
available.  A distribution package stages the same registry without touching
the host's manual index:

.. code-block:: console

   $ python3.14 tools/install_man_pages.py --prefix /usr --destdir "$pkgdir"

``--skip-build`` installs already-generated pages from ``--build-dir``;
``--no-index`` leaves live-prefix index maintenance to the caller.  The direct
build command remains ``sphinx-build -b man docs docs/_build/man``.  Python
wheels intentionally do not guess a host manual directory, so this is a
source-checkout or distribution-packaging operation.  Generated roff remains
derived output, not a second documentation source.

======================
Documentation layers
======================

``check_rst --help`` is the concise terminal-native command summary.  The
Sphinx-generated :doc:`man/index` pages provide focused command and concept
references; :doc:`guide` remains the canonical operational contract.
:doc:`example` demonstrates a complete workflow, :doc:`rules` covers
decisions the checker deliberately refuses to make, :doc:`development`
records field evidence, and :doc:`roadmap` records accepted, deferred, and
declined work.  Generated roff is a build artifact and is never edited
independently of its RST source.

``AGENTS.md`` defines development practice for this repository, written
agent-agnostic.  ``CLAUDE.md`` is a deliberately thin adapter so Claude Code
reads the same canonical instructions without maintaining a second copy.

===============================================================
Anti-pattern: ambient installation metadata in a source build
===============================================================

A source-checkout documentation build must not obtain its version by importing
whatever ``check_rst`` happens to be installed in the invoking interpreter.
That can appear to work in an editable development environment, then fail in a
clean checkout with ``ModuleNotFoundError`` or, more subtly, put an older
installed version into generated manuals.  The checkout is authoritative:
``docs/conf.py`` explicitly prefers its sibling ``src`` tree before importing
the package's single version source.  It must not duplicate that version in a
second hardcoded literal.

The regression runs the configuration under ``python -I -S``.  Removing the
working directory, ``PYTHONPATH``, and site packages makes ambient installation
state unable to satisfy the import and proves that the checkout is sufficient
on its own.

============
Test suite
============

The split suite under ``tests/`` pins rules, fixers, structural queries, CLI
conflicts, packaging metadata, documentation builds, and check/fix-agreement
invariants.  Tests import implementation functions for precise white-box
predicates, but that access is not a public library API.  External
compatibility is established through the command line and JSON output.

************
Provenance
************

The standalone repository was seeded on 2026-08-02 from Journal commit
``3f7fef1`` without importing Journal's Git history.  Journal retains the
original July–August 2026 commit series and calendar evidence.  The initial
import preserves the mature behavior and tests while establishing a new,
explicit release history from version 0.1.0.
