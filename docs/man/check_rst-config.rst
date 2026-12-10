.. Copyright (C) 2026 Maxime P. DEMENTYEV
.. SPDX-License-Identifier: GPL-3.0-only
.. Configuration file manual page — check_rst project

#####################
check_rst-config(5)
#####################

******
NAME
******

check_rst-config - repository facts for check_rst

*************
DESCRIPTION
*************

Configuration records project identity, not personal policy.  ``check_rst``
supports a dedicated ``.check_rst.toml`` whose whole file is the settings
table, or a ``[tool.check_rst]`` table in ``pyproject.toml``.  When both exist
in the working directory, the dedicated file wins.  Discovery never walks to
parent directories.

******
KEYS
******

``sphinx-src = "DIR"``
   Sphinx source directory, resolved relative to the configuration file.
   For ``fix --fast`` and ``diff --fast``, it is used only for include discovery.

``build-dir = "DIR"``
   Reusable Sphinx build directory, resolved relative to the configuration
   file.  It is meaningful only with a Sphinx source and is inactive in
   ``fix --fast`` and ``diff --fast``.

``standalone = ["PATTERN", ...]``
   Files that remain standalone documents although another visible file
   includes them.  Their standalone reading is one more context to judge.

``fragments = ["PATTERN", ...]``
   Files with at least one includer check_rst cannot see.  That unavailable
   context protects their title structure from an unsupported guess.

The path keys must be strings; the role keys must be arrays of non-empty
pattern strings.  Unknown keys are errors.  Command-line path options override
loaded values, while repeatable ``--standalone`` and ``--fragment`` patterns
add to the configured roles.  A non-quiet run reports the source and which
values were applied or inactive.
Both fast commands reject explicit ``--sphinx-src`` and ``--build-dir``.

Full verified ``check``, ``fix`` and ``diff`` and the verified readers
``outline``, ``context``, ``refs`` and ``targets`` show the effective
configuration file, Sphinx source and build directory with their origins in
the ``Sphinx settings:`` line.  Paths under the working directory are relative
to it, the working directory itself is ``.``, and other paths are absolute.
The default temporary build is described as a policy.  Explicit ``--quiet``
suppresses this line on commands that accept it.
Normal verified JSON checks use absolute paths in ``sphinx_settings``.

************************
PATTERNS AND FILE SETS
************************

Configuration patterns are relative to the configuration directory and may
not be absolute.  ``*``, ``?`` and ``[...]`` stay within one path component;
``**`` as a complete component spans zero or more directories.  A hidden name
matches only an explicitly dotted component, and a directory-only pattern
matches nothing.  An unmatched pattern is an error rather than a silently
disabled safety declaration.

Role patterns match regular files under the discovery roots, including
Git-ignored files.  They never enter ``.git`` or descend through directory
symlinks.  A file symlink is accepted only when its target remains inside a
root.  Automatic includer discovery is narrower: it skips ignored files.
This lets ``fragments`` explicitly protect generated or ignored content while
keeping the automatic scan bounded.

With a configuration, its directory is the first discovery root; a configured
Sphinx source outside it is added.  Without configuration, each selected
file's Git worktree is a root; outside Git, the working directory covers only
selected files beneath it.  A selected file outside every discovery root
cannot have its includers searched.  With a configuration, select files beneath
its directory, or pass ``--config FILE`` for the intended project.  Without a
configuration, a file inside a Git worktree is covered by that worktree;
outside Git, a file beneath the working directory is covered by it.  To cover
an otherwise uncovered file, run from a containing working directory, move it
into a Git worktree, or pass ``--config FILE`` for a configuration whose
directory contains it.  An absolute command-line pattern, or one containing
``..``, may match only inside the union of established roots.

********************
EXPLICIT SELECTION
********************

``--config FILE`` selects a configuration from any working directory and uses
its containing directory as the project root.  ``--no-config`` disables both
file forms.  Both options must precede the command.

**********
SECURITY
**********

A configured Sphinx source enables verified mode, which imports ``conf.py``
and extensions.  Use configuration from trusted projects only.

*********
EXAMPLE
*********

.. code-block:: toml

   sphinx-src = "docs"
   build-dir = "/tmp/example-sphinx-build"
   standalone = ["appendix.rst"]
   fragments = ["parts/**/*.rst"]

**********
SEE ALSO
**********

:manpage:`check_rst(1)`, :manpage:`check_rst-check(1)`
