# Copyright (C) 2026 Maxime P. DEMENTYEV
# SPDX-License-Identifier: GPL-3.0-only
# Tests for check_rst.cli's _config domain (.check_rst.toml/pyproject.toml) — check_rst project

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from _support import _BAD_BLOCK, _GOOD_BLOCK, _git

from check_rst import cli
from check_rst.cli import _helpers, _sphinx

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.integration
def test_config_dedicated_file_applies_and_is_echoed(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (rst_repo / "conf.py").write_text('project = "t"\nextensions = []\n', encoding="utf-8")
    (rst_repo / ".check_rst.toml").write_text(
        f'sphinx-src = "{rst_repo}"\nbuild-dir = "{rst_repo}/_build"\n',
        encoding="utf-8",
    )
    p = rst_repo / "index.rst"
    p.write_text(_GOOD_BLOCK, encoding="utf-8")

    monkeypatch.setattr("sys.argv", ["check_rst.py", "check", str(p)])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "config: .check_rst.toml" in out  # applied values are echoed
    assert "sphinx-src" in out
    assert "Phase 3: Sphinx build integrity" in out  # verified mode ON via config


@pytest.mark.integration
def test_config_pyproject_table_applies(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (rst_repo / "conf.py").write_text('project = "t"\nextensions = []\n', encoding="utf-8")
    (rst_repo / "pyproject.toml").write_text(
        f'[tool.check_rst]\nsphinx-src = "{rst_repo}"\nbuild-dir = "{rst_repo}/_build"\n',
        encoding="utf-8",
    )
    p = rst_repo / "index.rst"
    p.write_text(_GOOD_BLOCK, encoding="utf-8")

    monkeypatch.setattr("sys.argv", ["check_rst.py", "check", str(p)])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "config: pyproject.toml" in out
    assert "Phase 3: Sphinx build integrity" in out


@pytest.mark.integration
def test_config_build_dir_without_sphinx_source_is_reported_inactive(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = rst_repo / ".check_rst.toml"
    config.write_text('build-dir = "_build"\n', encoding="utf-8")
    document = rst_repo / "doc.rst"
    document.write_text(_GOOD_BLOCK, encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["check_rst.py", "check", str(document)])

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "config: .check_rst.toml" in out
    assert "build-dir=_build inactive (no sphinx-src)" in out
    assert "Phase 3: Sphinx build — skipped" in out
    assert not (rst_repo / "_build").exists()


@pytest.mark.integration
def test_config_cli_flags_override(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """CLI always wins: a config pointing at a conf.py-less directory must
    not be path-validated when the CLI supplies its own --sphinx-src."""
    bad = rst_repo / "not_sphinx"
    bad.mkdir()
    (rst_repo / ".check_rst.toml").write_text(f'sphinx-src = "{bad}"\n', encoding="utf-8")
    (rst_repo / "conf.py").write_text('project = "t"\nextensions = []\n', encoding="utf-8")
    p = rst_repo / "index.rst"
    p.write_text(_GOOD_BLOCK, encoding="utf-8")

    monkeypatch.setattr(
        "sys.argv",
        [
            "check_rst.py",
            "--sphinx-src",
            str(rst_repo),
            "--build-dir",
            str(rst_repo / "_build"),
            "check",
            str(p),
        ],
    )
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 0  # config's bad path never used
    out = capsys.readouterr().out
    assert "no conf.py" not in out


@pytest.mark.integration
def test_config_unknown_key_fails_loudly(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A typo'd key is a mistake worth failing on immediately — same
    precedent as a --sphinx-src without conf.py."""
    (rst_repo / ".check_rst.toml").write_text('sphix-src = "."\n', encoding="utf-8")
    p = rst_repo / "test.rst"
    p.write_text(_GOOD_BLOCK, encoding="utf-8")

    monkeypatch.setattr("sys.argv", ["check_rst.py", "check", str(p)])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert "sphix-src" in out
    assert "unknown key" in out


@pytest.mark.integration
def test_no_config_skips_auto_discovery(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """--no-config runs as if the working directory declared no project
    facts at all — a valid, discoverable .check_rst.toml is never applied
    (no "config: ..." echo, no verified Sphinx mode from its sphinx-src)."""
    (rst_repo / ".check_rst.toml").write_text('sphinx-src = "."\n', encoding="utf-8")
    p = rst_repo / "test.rst"
    p.write_text(_GOOD_BLOCK, encoding="utf-8")

    monkeypatch.setattr("sys.argv", ["check_rst.py", "--no-config", "check", str(p)])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "config:" not in out
    assert "Sphinx" not in out.split("\n")[0]  # runtime line carries no Sphinx version


@pytest.mark.integration
def test_no_config_skips_even_a_malformed_config(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The strongest evidence discovery is truly skipped, not just
    deprioritized: a committed .check_rst.toml with an unknown key would
    normally fail loudly on discovery alone (test_config_unknown_key_fails_
    loudly above) — --no-config must never even read it, let alone validate
    it, so the same file causes no error at all here."""
    (rst_repo / ".check_rst.toml").write_text('sphix-src = "."\n', encoding="utf-8")
    p = rst_repo / "test.rst"
    p.write_text(_GOOD_BLOCK, encoding="utf-8")

    monkeypatch.setattr("sys.argv", ["check_rst.py", "--no-config", "check", str(p)])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "unknown key" not in out


@pytest.mark.integration
def test_no_config_rejects_explicit_config(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """--no-config and --config are a direct contradiction — one says skip
    config loading, the other explicitly requests it; neither can silently
    win over the other."""
    config = rst_repo / "check-rst.toml"
    config.write_text('sphinx-src = "."\n', encoding="utf-8")
    p = rst_repo / "test.rst"
    p.write_text(_GOOD_BLOCK, encoding="utf-8")

    monkeypatch.setattr(
        "sys.argv",
        ["check_rst.py", "--no-config", "--config", str(config), "check", str(p)],
    )
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert "--no-config is incompatible with --config" in out


@pytest.mark.integration
def test_config_dedicated_file_wins_over_pyproject(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (rst_repo / "conf.py").write_text('project = "t"\nextensions = []\n', encoding="utf-8")
    (rst_repo / ".check_rst.toml").write_text(
        f'sphinx-src = "{rst_repo}"\nbuild-dir = "{rst_repo}/_build"\n',
        encoding="utf-8",
    )
    (rst_repo / "pyproject.toml").write_text('[tool.check_rst]\nsphinx-src = "/nonexistent"\n', encoding="utf-8")
    p = rst_repo / "index.rst"
    p.write_text(_GOOD_BLOCK, encoding="utf-8")

    monkeypatch.setattr("sys.argv", ["check_rst.py", "check", str(p)])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "config: .check_rst.toml" in out


@pytest.mark.integration
def test_empty_dedicated_config_stops_discovery_and_selects_heuristic_mode(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A dedicated file is an intentional discovery boundary even when it
    contains only comments; pyproject must not silently enable conf.py."""
    (rst_repo / ".check_rst.toml").write_text("# Deliberately heuristic.\n", encoding="utf-8")
    (rst_repo / "pyproject.toml").write_text('[tool.check_rst]\nsphinx-src = "."\n', encoding="utf-8")
    marker = rst_repo / "conf-ran"
    (rst_repo / "conf.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran')\nproject = 't'\n",
        encoding="utf-8",
    )
    document = rst_repo / "index.rst"
    document.write_text(_GOOD_BLOCK, encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["check_rst.py", "check", str(document)])

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "Phase 3: Sphinx build — skipped" in out
    assert not marker.exists()
    assert "config: .check_rst.toml — no option values applied from this file" in out.splitlines()


@pytest.mark.integration
def test_config_echo_suppressed_when_quiet(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (rst_repo / "conf.py").write_text('project = "t"\nextensions = []\n', encoding="utf-8")
    (rst_repo / ".check_rst.toml").write_text(
        f'sphinx-src = "{rst_repo}"\nbuild-dir = "{rst_repo}/_build"\n',
        encoding="utf-8",
    )
    p = rst_repo / "index.rst"
    p.write_text(_GOOD_BLOCK, encoding="utf-8")

    monkeypatch.setattr("sys.argv", ["check_rst.py", "check", "--quiet", str(p)])
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out
    assert "config:" not in out


@pytest.mark.integration
def test_explicit_config_from_foreign_cwd_resolves_relative_values_from_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """--config names the project explicitly: its paths are config-relative,
    while the process may run from an entirely unrelated directory."""
    project = tmp_path / "project"
    docs = project / "docs"
    docs.mkdir(parents=True)
    (docs / "conf.py").write_text('project = "test"\n', encoding="utf-8")
    document = docs / "index.rst"
    document.write_text(_GOOD_BLOCK, encoding="utf-8")
    config = project / ".check_rst.toml"
    config.write_text(
        'sphinx-src = "docs"\nbuild-dir = "_build"\n',
        encoding="utf-8",
    )
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    monkeypatch.chdir(foreign)
    monkeypatch.setattr(_helpers, "PROJECT_ROOT", foreign)
    monkeypatch.setattr(
        "sys.argv",
        [
            "check_rst.py",
            "--config",
            str(config.relative_to(foreign, walk_up=True)),
            "check",
            str(document),
        ],
    )

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert f"config: {config.resolve()}" in out
    assert f"Phase 2: Python Sphinx rules ({project / '_build'})" in out
    assert f"Phase 3: Sphinx build integrity ({project / '_build'})" in out
    expected = (
        f"Sphinx settings: config={config} (CLI), sphinx-src={docs} (configuration), "
        f"build-dir={project / '_build'} (configuration)"
    )
    lines = out.splitlines()
    runtime = next(i for i, line in enumerate(lines) if line.startswith("runtime: "))
    assert lines[runtime - 1] == expected


@pytest.mark.integration
@pytest.mark.parametrize("verbosity", [(), ("--verbose",)], ids=["default", "verbose"])
@pytest.mark.parametrize(
    ("options", "source", "cache", "has_config", "settings"),
    [
        pytest.param(
            (),
            "docs",
            "configured-build",
            True,
            "config=.check_rst.toml (discovery), sphinx-src=docs (configuration), build-dir=configured-build (configuration)",
            id="configured",
        ),
        pytest.param(
            ("--config", ".check_rst.toml", "--sphinx-src", "alternate", "--build-dir", "cli-build"),
            "alternate",
            "cli-build",
            True,
            "config=.check_rst.toml (CLI), sphinx-src=alternate (CLI), build-dir=cli-build (CLI)",
            id="override",
        ),
        pytest.param(
            ("--sphinx-src", "alternate"),
            "alternate",
            "configured-build",
            True,
            "config=.check_rst.toml (discovery), sphinx-src=alternate (CLI), build-dir=configured-build (configuration)",
            id="source-override",
        ),
        pytest.param(
            ("--build-dir", "cli-build"),
            "docs",
            "cli-build",
            True,
            "config=.check_rst.toml (discovery), sphinx-src=docs (configuration), build-dir=cli-build (CLI)",
            id="build-override",
        ),
        pytest.param(
            ("--no-config", "--sphinx-src", "."),
            ".",
            None,
            True,
            "config=disabled (CLI), sphinx-src=. (CLI), build-dir=temporary directory (default, removed after the run)",
            id="disabled",
        ),
        pytest.param(
            ("--sphinx-src", "docs"),
            "docs",
            None,
            False,
            "config=none (default), sphinx-src=docs (CLI), build-dir=temporary directory (default, removed after the run)",
            id="absent",
        ),
    ],
)
def test_verified_check_reports_sphinx_setting_origins(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    options: tuple[str, ...],
    source: str,
    cache: str | None,
    has_config: bool,
    settings: str,
    verbosity: tuple[str, ...],
) -> None:
    directory = tmp_path / source
    directory.mkdir(exist_ok=True)
    (directory / "conf.py").write_text('project = "test"\n', encoding="utf-8")
    (directory / "index.rst").write_text(_GOOD_BLOCK, encoding="utf-8")
    if has_config:
        (tmp_path / ".check_rst.toml").write_text(
            'sphinx-src = "docs"\nbuild-dir = "configured-build"\n', encoding="utf-8"
        )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["check_rst", *options, "check", *verbosity, str(directory / "index.rst")])

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 0
    assert {lock.parent.name for lock in tmp_path.glob("*/.check_rst.lock")} == ({cache} if cache else set())
    lines = capsys.readouterr().out.splitlines()
    runtime = next(i for i, line in enumerate(lines) if line.startswith("runtime: "))
    expected = f"Sphinx settings: {settings}"
    assert [line for line in lines if line.startswith("Sphinx settings: ")] == [expected]
    assert lines[runtime - 1] == expected


@pytest.mark.integration
def test_explicit_config_bare_run_discovers_git_changes_from_config_root(
    tmp_git_repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """With no positional files, --config also defines where bare Git
    discovery and diff scoping run; invocation cwd must be irrelevant."""
    folder = tmp_git_repo / "settings"
    folder.mkdir()
    document = folder / "changed.rst"
    # The committed error must stay out of scope when only the appended line
    # changes; this proves diff queries use the config-selected repository.
    document.write_text(_BAD_BLOCK, encoding="utf-8")
    config = folder / ".check_rst.toml"
    config.write_text('build-dir = "_build"\n', encoding="utf-8")
    _git(tmp_git_repo, "add", "settings")
    _git(tmp_git_repo, "commit", "-m", "base")
    document.write_text(_BAD_BLOCK + "\nChanged.\n", encoding="utf-8")
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    monkeypatch.chdir(foreign)
    monkeypatch.setattr(_helpers, "PROJECT_ROOT", foreign)
    monkeypatch.setattr("sys.argv", ["check_rst.py", "--config", str(config), "check"])

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "1 file(s) checked" in out
    assert "no changed .rst files" not in out
    assert "✓ settings/changed.rst: directives OK" in out.splitlines()


@pytest.mark.integration
def test_explicit_config_suppresses_cwd_config_discovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    config = project / ".check_rst.toml"
    config.write_text('build-dir = "_build"\n', encoding="utf-8")
    document = project / "index.rst"
    document.write_text(_GOOD_BLOCK, encoding="utf-8")
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (foreign / ".check_rst.toml").write_text('sphix-src = "typo must not be loaded"\n', encoding="utf-8")
    monkeypatch.chdir(foreign)
    monkeypatch.setattr(_helpers, "PROJECT_ROOT", foreign)
    monkeypatch.setattr("sys.argv", ["check_rst.py", "--config", str(config), "check", str(document)])

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert f"config: {config.resolve()}" in out
    assert "unknown key" not in out


@pytest.mark.integration
def test_explicit_pyproject_config_uses_tool_table(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    config = project / "pyproject.toml"
    config.write_text('[tool.check_rst]\nbuild-dir = "_build"\n', encoding="utf-8")
    document = project / "index.rst"
    document.write_text(_GOOD_BLOCK, encoding="utf-8")
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    monkeypatch.chdir(foreign)
    monkeypatch.setattr(_helpers, "PROJECT_ROOT", foreign)
    monkeypatch.setattr("sys.argv", ["check_rst.py", "--config", str(config), "check", str(document)])

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 0
    assert f"config: {config.resolve()}" in capsys.readouterr().out


@pytest.mark.integration
def test_explicit_config_json_uses_config_root_for_document_ids(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = tmp_path / "project"
    docs = project / "docs"
    docs.mkdir(parents=True)
    config = project / ".check_rst.toml"
    config.write_text('build-dir = "_build"\n', encoding="utf-8")
    document = docs / "index.rst"
    document.write_text(_GOOD_BLOCK, encoding="utf-8")
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    monkeypatch.chdir(foreign)
    monkeypatch.setattr(_helpers, "PROJECT_ROOT", foreign)
    monkeypatch.setattr(
        "sys.argv",
        [
            "check_rst.py",
            "--config",
            str(config),
            "check",
            "--format=json",
            str(document),
        ],
    )

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 0
    data = json.loads(capsys.readouterr().out)
    assert data["config"]["source"] == str(config.resolve())
    assert data["files"][0]["outline"][0]["id"] == "docs/index:Title"


@pytest.mark.integration
@pytest.mark.parametrize(
    ("problem", "message"),
    [
        ("missing", "file not found"),
        ("directory", "not a regular file"),
        ("malformed", "invalid TOML"),
        ("empty", "does not declare check_rst settings"),
    ],
)
def test_explicit_config_errors_cleanly_before_actions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    problem: str,
    message: str,
) -> None:
    config = tmp_path / "selected.toml"
    if problem == "directory":
        config.mkdir()
    elif problem == "malformed":
        config.write_text('sphinx-src = ["unterminated"\n', encoding="utf-8")
    elif problem == "empty":
        config.write_text("", encoding="utf-8")

    def unexpected_action(*_args: object, **_kwargs: object) -> None:
        pytest.fail("invalid explicit config must stop before Git or Sphinx")

    monkeypatch.setattr(_helpers, "_changed_rst_files", unexpected_action)
    monkeypatch.setattr(_sphinx, "_build_sphinx_env", unexpected_action)
    monkeypatch.setattr(_sphinx, "run_sphinx", unexpected_action)
    monkeypatch.setattr("sys.argv", ["check_rst.py", "--config", str(config), "check"])

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert "--config" in out
    assert message in out
    assert "Phase 1" not in out


@pytest.mark.integration
def test_explicit_config_values_are_overridden_by_cli_paths(
    rst_repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_dir = tmp_path / "config-project"
    config_dir.mkdir()
    config = config_dir / ".check_rst.toml"
    config.write_text(
        'sphinx-src = "missing"\nbuild-dir = "occupied"\n',
        encoding="utf-8",
    )
    (rst_repo / "conf.py").write_text('project = "test"\n', encoding="utf-8")
    document = rst_repo / "index.rst"
    document.write_text(_GOOD_BLOCK, encoding="utf-8")
    build_dir = rst_repo / "_build"
    monkeypatch.setattr(
        "sys.argv",
        [
            "check_rst.py",
            "--config",
            str(config),
            "--sphinx-src",
            str(rst_repo),
            "--build-dir",
            str(build_dir),
            "check",
            str(document),
        ],
    )

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "no conf.py" not in out
    assert "not a directory" not in out
    assert f"Phase 2: Python Sphinx rules ({build_dir})" in out
    assert f"Phase 3: Sphinx build integrity ({build_dir})" in out
    assert f"config: {config.resolve()} — no option values applied from this file" in out.splitlines()


@pytest.mark.integration
def test_refs_accepts_explicit_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / "conf.py").write_text('project = "test"\n', encoding="utf-8")
    document = tmp_path / "index.rst"
    document.write_text(_GOOD_BLOCK, encoding="utf-8")
    config = tmp_path / ".check_rst.toml"
    config.write_text('sphinx-src = "."\nbuild-dir = "_build"\n', encoding="utf-8")
    monkeypatch.setattr(
        "sys.argv",
        ["check_rst.py", "--config", str(config), "refs", str(document)],
    )

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 0
    assert f"References: {document}" in capsys.readouterr().out


@pytest.mark.integration
def test_call_counts_heuristic_run_never_builds_sphinx(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """CALL_COUNTS pin the execution stack (Max, 2026-07-19): a bare
    heuristic-mode run must never build a Sphinx environment nor run
    sphinx-build.  This is exactly the regression the counters caught the
    day they were added — a config leak made "heuristic" CLI tests silently
    run full Journal builds; wall-clock raised suspicion, the counters
    proved it deterministically, and this assertion now FAILS instead of
    merely running slowly."""
    p = rst_repo / "test.rst"
    p.write_text(_GOOD_BLOCK, encoding="utf-8")

    _helpers.CALL_COUNTS.clear()
    monkeypatch.setattr("sys.argv", ["check_rst.py", "check", str(p)])
    with pytest.raises(SystemExit):
        cli.main()

    assert _helpers.CALL_COUNTS["_build_sphinx_env"] == 0
    assert _helpers.CALL_COUNTS["run_sphinx"] == 0
    assert _helpers.CALL_COUNTS["_load_config"] == 1
    assert _helpers.CALL_COUNTS["_parse_rst"] >= 1


@pytest.mark.integration
def test_call_counts_verified_run_builds_exactly_once(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verified mode: one env build and one sphinx-build PER RUN, never per
    file — the counters make the O(1)-vs-O(files) distinction a test fact
    instead of a performance impression."""
    (rst_repo / "conf.py").write_text('project = "t"\nextensions = []\n', encoding="utf-8")
    a = rst_repo / "index.rst"
    a.write_text(_GOOD_BLOCK, encoding="utf-8")
    b = rst_repo / "other.rst"
    b.write_text(_GOOD_BLOCK, encoding="utf-8")

    _helpers.CALL_COUNTS.clear()
    monkeypatch.setattr(
        "sys.argv",
        [
            "check_rst.py",
            "--sphinx-src",
            str(rst_repo),
            "--build-dir",
            str(rst_repo / "_build"),
            "check",
            str(a),
            str(b),
        ],
    )
    with pytest.raises(SystemExit):
        cli.main()

    assert _helpers.CALL_COUNTS["_build_sphinx_env"] == 1
    assert _helpers.CALL_COUNTS["run_sphinx"] == 1


@pytest.mark.integration
def test_call_counts_toctree_anomalies_computed_once_per_run(
    rst_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Found by code review: check_multiple_toctree_parents rebuilt the
    whole project-wide parents_by_child/anomalies graph from
    env.toctree_includes from scratch on every call, but Phase 2's own
    loop called it once PER FILE with the same, unchanged env — O(files)
    redundant rebuilds of one project-wide graph. _toctree_anomalies
    (the split-out, cacheable half) must run exactly once per run, no
    matter how many files are selected, the same one-computation
    contract test_call_counts_verified_run_builds_exactly_once already
    pins for _build_sphinx_env/run_sphinx."""
    (rst_repo / "conf.py").write_text('project = "t"\nextensions = []\n', encoding="utf-8")
    a = rst_repo / "index.rst"
    a.write_text(_GOOD_BLOCK, encoding="utf-8")
    b = rst_repo / "other.rst"
    b.write_text(_GOOD_BLOCK, encoding="utf-8")

    _helpers.CALL_COUNTS.clear()
    monkeypatch.setattr(
        "sys.argv",
        [
            "check_rst.py",
            "--sphinx-src",
            str(rst_repo),
            "--build-dir",
            str(rst_repo / "_build"),
            "check",
            str(a),
            str(b),
        ],
    )
    with pytest.raises(SystemExit):
        cli.main()

    assert _helpers.CALL_COUNTS["_toctree_anomalies"] == 1
