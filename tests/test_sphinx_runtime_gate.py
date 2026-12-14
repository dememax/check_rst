# Copyright (C) 2026 Maxime P. DEMENTYEV
# SPDX-License-Identifier: GPL-3.0-only
# CLI compatibility boundary for verified Sphinx — check_rst project

from __future__ import annotations

import builtins
import json
from typing import TYPE_CHECKING

import pytest
import sphinx

from check_rst import cli
from check_rst.cli import _reports

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path


_REQUIREMENT = "check_rst: Sphinx >=9.2,<10 is required; found"
_INDEX = ".. _herbs:\n\n#######\nHerbs\n#######\n\nBasil, thyme, and mint. Basil grows in pots.\n"


@pytest.fixture
def sphinx_project(tmp_git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_git_repo)
    (tmp_git_repo / "gate.toml").write_text('sphinx-src = "."\n', encoding="utf-8")
    (tmp_git_repo / "conf.py").write_text(
        'from pathlib import Path\nPath(__file__).with_name("conf-ran").touch()\nproject = "Herbs"\n',
        encoding="utf-8",
    )
    (tmp_git_repo / "index.rst").write_text(_INDEX, encoding="utf-8")
    return tmp_git_repo


@pytest.fixture
def sphinx_imports(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    imports: list[str] = []
    import_module = builtins.__import__

    def record_import(
        name: str,
        globals: Mapping[str, object] | None = None,
        locals: Mapping[str, object] | None = None,
        fromlist: Sequence[str] | None = (),
        level: int = 0,
    ) -> object:
        if name == "sphinx" or name.startswith("sphinx."):
            imports.append(name)
        return import_module(name, globals, locals, fromlist or (), level)

    monkeypatch.setattr(builtins, "__import__", record_import)
    return imports


def _invoke(monkeypatch: pytest.MonkeyPatch, *args: str) -> object:
    monkeypatch.setattr("sys.argv", ["check_rst", *args])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    return exc.value.code


@pytest.mark.integration
@pytest.mark.parametrize(
    ("installed", "reported"),
    [
        pytest.param((9, 1, 1, "final", 0), "9.1.1", id="old"),
        pytest.param((10, 0, 0, "final", 0), "10.0.0", id="new"),
        pytest.param(None, "unknown", id="missing"),
        pytest.param(("9", 2, 0, "final", 0), "unknown", id="malformed"),
    ],
)
def test_verified_check_refuses_sphinx_version(
    sphinx_project: Path,
    sphinx_imports: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    installed: object,
    reported: str,
) -> None:
    if installed is None:
        monkeypatch.delattr(sphinx, "version_info")
    else:
        monkeypatch.setattr(sphinx, "version_info", installed)

    status = _invoke(monkeypatch, "--config", "gate.toml", "check", "index.rst")

    assert capsys.readouterr() == (f"{_REQUIREMENT} {reported}\n", "")
    assert status == 1
    assert not (sphinx_project / "conf-ran").exists()
    assert not any(name.startswith("sphinx.") for name in sphinx_imports)


@pytest.mark.integration
@pytest.mark.parametrize(
    "installed",
    [
        pytest.param((9, 2, 0, "candidate", 1), id="prerelease"),
        pytest.param((9, 2, 0, "final", 0), id="floor"),
        pytest.param((9, 8, 3, "final", 0), id="later-minor"),
    ],
)
def test_verified_check_accepts_sphinx_version(
    sphinx_project: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    installed: tuple[int, int, int, str, int],
) -> None:
    monkeypatch.setattr(sphinx, "version_info", installed)

    assert _invoke(monkeypatch, "--config", "gate.toml", "check", "--format=json", "index.rst") == 0
    out, err = capsys.readouterr()
    assert json.loads(out)["mode"] == "verified"
    assert err == ""
    assert (sphinx_project / "conf-ran").exists()


@pytest.mark.integration
def test_verified_json_check_refuses_sphinx_version(
    sphinx_project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sphinx, "version_info", (9, 1, 1, "final", 0))

    status = _invoke(monkeypatch, "--config", "gate.toml", "check", "--format=json", "index.rst")
    out, err = capsys.readouterr()
    payload = json.loads(out)

    assert payload.get("errors") == [{"kind": "command", "message": f"{_REQUIREMENT} 9.1.1"}]
    assert (payload["schema_version"], payload["mode"], payload["files"]) == (1, "unavailable", [])
    assert payload["summary"]["errors"] == 1
    assert (status, err) == (1, "")
    assert not (sphinx_project / "conf-ran").exists()


@pytest.mark.integration
def test_verified_fix_refuses_sphinx_version_before_writing(
    sphinx_project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sphinx, "version_info", (9, 1, 1, "final", 0))
    document = sphinx_project / "index.rst"
    original = _INDEX.replace("pots.\n", "pots. \n")
    document.write_text(original, encoding="utf-8")

    status = _invoke(monkeypatch, "--config", "gate.toml", "fix", "index.rst")

    assert document.read_text(encoding="utf-8") == original
    assert capsys.readouterr() == (f"{_REQUIREMENT} 9.1.1\n", "")
    assert status == 1
    assert not (sphinx_project / "conf-ran").exists()


@pytest.mark.integration
@pytest.mark.parametrize(
    "command",
    [
        pytest.param(("diff", "index.rst"), id="diff"),
        pytest.param(("outline", "index.rst"), id="outline"),
        pytest.param(("context", "Herbs", "index.rst"), id="context"),
        pytest.param(("refs", "index.rst"), id="refs"),
        pytest.param(("refs", "--target", "herbs"), id="refs-target"),
        pytest.param(("targets",), id="targets"),
    ],
)
def test_verified_readers_refuse_sphinx_version(
    sphinx_project: Path,
    sphinx_imports: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: tuple[str, ...],
) -> None:
    monkeypatch.setattr(sphinx, "version_info", (9, 1, 1, "final", 0))

    status = _invoke(monkeypatch, "--sphinx-src", ".", *command)

    assert capsys.readouterr() == (f"{_REQUIREMENT} 9.1.1\n", "")
    assert status == 1
    assert not (sphinx_project / "conf-ran").exists()
    assert not any(name.startswith("sphinx.") for name in sphinx_imports)


@pytest.mark.integration
@pytest.mark.parametrize(
    "command",
    [
        pytest.param(("--no-config", "check"), id="heuristic-check"),
        pytest.param(("--config", "gate.toml", "fix", "--fast"), id="fix-fast"),
        pytest.param(("--config", "gate.toml", "diff", "--fast"), id="diff-fast"),
    ],
)
def test_heuristic_check_and_fast_commands_do_not_import_sphinx(
    sphinx_project: Path, sphinx_imports: list[str], monkeypatch: pytest.MonkeyPatch, command: tuple[str, ...]
) -> None:
    monkeypatch.setattr(sphinx, "version_info", (9, 1, 1, "final", 0))

    assert _invoke(monkeypatch, *command, "index.rst") == 0
    assert sphinx_imports == []
    assert not (sphinx_project / "conf-ran").exists()


@pytest.mark.integration
def test_heuristic_word_samples_ignore_sphinx_version(
    sphinx_project: Path,
    sphinx_imports: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    args = ("--no-config", "check", "--word-samples", "5", "index.rst")
    try:
        _reports._stopword_sets.cache_clear()
        monkeypatch.setattr(sphinx, "version_info", (9, 2, 0, "final", 0))
        assert _invoke(monkeypatch, *args) == 0
        accepted = capsys.readouterr()
        assert "top prose words: basil " in accepted.out

        _reports._stopword_sets.cache_clear()
        sphinx_imports.clear()
        monkeypatch.setattr(sphinx, "version_info", (9, 1, 1, "final", 0))
        assert _invoke(monkeypatch, *args) == 0
        assert capsys.readouterr() == accepted
        assert {"sphinx.search.en", "sphinx.search.fr", "sphinx.search.ru"}.issubset(sphinx_imports)
        assert not (sphinx_project / "conf-ran").exists()
    finally:
        _reports._stopword_sets.cache_clear()
