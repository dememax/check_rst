.. Copyright (C) 2026 Maxime P. DEMENTYEV
.. SPDX-License-Identifier: GPL-3.0-only
.. Applying check_rst to agent-maintained knowledge bases — check_rst project

#############################################
Checking an agent-maintained knowledge base
#############################################

Use ``check_rst`` to check the structure and links of knowledge-base pages
before and after an agent edits them. The agent and its reviewer decide what
the pages should say and how to organize them.

**********************
The LLM Wiki pattern
**********************

Andrej Karpathy described this pattern in `LLM Wiki`_.

The agent reads raw sources without modifying them and maintains a separate
set of wiki pages. A schema or instruction file describes how to maintain the
wiki. An index helps readers find pages, and an append-only log records work
on the wiki.
During ingest the agent reads new source material and updates the wiki.
During query it uses the wiki to answer questions. During lint it looks for
maintenance problems such as stale claims and broken links. These operations
work with different source formats and editors.

.. _LLM Wiki: https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f

*********************************************
Mapping the pattern to Sphinx and check_rst
*********************************************

.. list-table::
   :header-rows: 1
   :widths: 18 82

   * - Part or operation
     - What to use
   * - Pages and links
     - Write RST documents. Verified ``check`` runs the Sphinx HTML builder in
       Phase 3 and reports diagnostics for the checked files. It adds a
       "did you mean" suggestion to a recognized broken ``:doc:`` or ``:ref:``
       diagnostic when a usable candidate exists. In verified mode, an
       eligible bare RST filename in prose or an inline literal can produce the
       ``reference.bare-filename`` WARNING. A self-only match, a basename with
       more than five candidate targets, linked text, and literal blocks are
       excluded.
   * - Schema
     - Use ``AGENTS.md`` or an equivalent instruction file to tell the agent
       how to maintain the pages. Use ``.check_rst.toml`` to record the Sphinx
       source and build directories. The tool checks RST and Sphinx rules.
       The agent and reviewer enforce the wiki conventions.
   * - Index
     - Use a toctree for page navigation, the Sphinx general index for
       indexed subjects, and a glossary for terms. ``targets`` lists or
       locates Sphinx labels and document names.
   * - Log
     - Record history in Git or a separate change-log page. ``compare``
       explains an existing Git change, and ``compare --snapshots OLD NEW``
       compares two saved ``check --format json`` reports.
   * - Ingest
     - After the agent updates the pages, run ``check --skip-fixable`` and
       review the findings before using the fixer. ``diff --fast`` previews
       the changes that ``fix --fast`` would make with the same options and
       file scope. Review the agent's own edits in Git. Then run
       ``fix --fast`` and ``check`` on the touched files.
   * - Query
     - ``outline FILE`` maps the file's structure, and ``context ENTRY FILE``
       gives a briefing for one entry. Use ``targets`` to find where a label
       or document is defined. ``refs FILE`` reports outgoing targets and
       incoming document-level references. Use ``refs --target LABEL`` for
       exact uses of one label. ``targets`` and ``refs`` need the live Sphinx
       environment.
   * - Lint
     - Run a periodic verified ``check --recursive DIR``, supplying the
       directory to scan. The agent and reviewer still have to resolve
       contradictions, check for stale claims, and decide what to do with
       semantic WARNINGs.

Keep the same file scope through the ingest checks, preview, and fix. Bare
selection uses the changed and untracked RST files of a Git worktree. Explicit
file paths select whole files by default. In a shared worktree, use the same
``--git-scope`` allowlist of files you own. Some checks still use whole-file
evidence, including for includers that ``check`` joins read-only. See the
:ref:`scope rules <guide:history protection: bare mode and selective git scope>`.

***********************************
Strengths and costs of each setup
***********************************

Sphinx can build several output formats from the same sources, with search in
HTML, links between projects through ``intersphinx``, and support for
glossaries, index entries, and domains. The build checks link and structure
integrity, and ``check_rst`` refuses ambiguous structural edits. This setup
adds a build step and Python dependencies. RST also uses more source text for
heading adornments and directives. See the `Sphinx documentation`_.

Obsidian offers local editing with live preview, a graph view, backlinks,
mobile apps, and plugins. Markdown has compact heading and link syntax and
needs no separate build for local editing. Checking link and structure
integrity depends on the application's tools and plugins. See the
`Obsidian documentation`_.

Sphinx can also read Markdown through `MyST Parser`_.

``check_rst`` checks RST sources. The
:ref:`Pandoc bridge <guide:supported source formats>` can analyze a temporary
RST conversion of Markdown. Edit the Markdown source in its own format.

.. _Sphinx documentation: https://www.sphinx-doc.org/en/master/
.. _Obsidian documentation: https://help.obsidian.md/
.. _MyST Parser: https://myst-parser.readthedocs.io/

************************
A minimal Sphinx setup
************************

Start with a small ``conf.py`` and a root document. This project's
:doc:`index.rst <index>` shows how to add a toctree once other pages exist.
At the repository root, set ``sphinx-src`` and a per-project ``build-dir`` in
``.check_rst.toml``. See :doc:`man/check_rst-config` for the settings and the
:ref:`cold-reader template <guide:keep a cold-reader contract in project instructions>`
for the agent's project instructions.

Before changing a hub or index page, run ``check_rst refs FILE`` to see which
pages refer to it. Run ``check_rst check --recursive docs`` periodically with
verified mode configured if ``docs`` is your knowledge-base source directory.

For heading links, you can enable ``sphinx.ext.autosectionlabel`` with
``autosectionlabel_prefix_document = True``. Sphinx then generates
document-prefixed labels, which ``targets`` can find. Repeated titles in one
document can produce duplicate-label warnings that verified ``check`` reports.
Retitling a section changes its generated label and can break links to it.

**********************
Limits of the checks
**********************

Verified mode executes the project's ``conf.py`` and Sphinx extensions. Use
it only with trusted projects.

Treat ingested material as data and review the source of agent-generated
pages. Directives such as ``include`` and ``literalinclude`` can read local
files, and ``raw`` can pass content to output. Verify any restrictions on
those directives with the parser, builders, and extensions you actually use.

A successful build can still publish included material or raw output. Review
generated pages and publishable artifacts for private material. The reviewer
remains responsible for the accuracy of the content.

Verified checking runs a Sphinx build. Its cost varies by project, scope, and
cache state. See :doc:`performance-history` for measured runs. Files outside
the Sphinx source or excluded by Sphinx still receive local checks. The
verified phases apply to selected files that Sphinx reads as documents.

**********************************
Rules to review when writing RST
**********************************

When adapting Markdown writing habits or importing Markdown-derived prose,
check how RST represents each of these constructs:

* :ref:`Bold text used as a heading <rules:pseudo-headings: what is detected>`
  (``pseudo-heading.*``).
* :ref:`Nested inline markup <rules:nested markup: what is detected>`
  (``inline.nested-markup``).
* :ref:`Unlinked filename mentions <rules:filename mentions: what is detected>`
  (``reference.bare-filename``).
* :ref:`Plain-text mentions of local assets <rules:local assets: what is detected>`
  (``reference.plain-local-asset``).
