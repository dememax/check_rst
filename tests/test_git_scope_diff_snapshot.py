# Copyright (C) 2026 Maxime P. DEMENTYEV
# SPDX-License-Identifier: GPL-3.0-only
# Regression tests for invocation-scoped Git line-range snapshots — check_rst project
"""Pin one changed-line repository diff per invocation, without stale ranges."""

from __future__ import annotations

import errno
import json
from pathlib import Path
from typing import TYPE_CHECKING

import pygit2
import pytest
from _support import _git

from check_rst import cli

if TYPE_CHECKING:
    from collections.abc import Iterator


type DiffCall = tuple[tuple[object, ...], dict[str, object]]
type CliOutcome = tuple[int | None, str, str | None]


def _title(text: str, char: str = "#") -> str:
    return _heading(text, char) + "Body.\n"


def _heading(text: str, char: str = "#") -> str:
    bar = char * (len(text) + 2)
    return f"{bar}\n{text}\n{bar}\n\n"


def _malformed_title(text: str) -> str:
    return f"########\n{text}\n########\n\nBody.\n"


def _prepare_changed_files(repo: Path, count: int) -> list[Path]:
    selected = [repo / f"selected-{index}.rst" for index in range(count)]
    for index, path in enumerate(selected):
        path.write_text(_title(f"Page {index}"), encoding="utf-8")
    (repo / "unchanged.rst").write_text(_title("Unchanged"), encoding="utf-8")
    (repo / "unselected.txt").write_text("Original.\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "baseline")

    for index, path in enumerate(selected):
        path.write_text(_malformed_title(f"Expanded page {index}"), encoding="utf-8")
    (repo / "unselected.txt").write_text("Changed but not selected.\n", encoding="utf-8")
    (repo / "untracked.rst").write_text(_title("Untracked"), encoding="utf-8")
    return selected


def _spy_repository_diffs(
    monkeypatch: pytest.MonkeyPatch,
    *,
    fail: Exception | None = None,
    fail_on_call: int = 1,
) -> list[DiffCall]:
    calls: list[DiffCall] = []
    original = pygit2.repository.BaseRepository.diff

    def diff(
        self: pygit2.repository.BaseRepository,
        a: str | bytes | pygit2.Commit | pygit2.Oid | pygit2.Reference | None = None,
        b: str | bytes | pygit2.Commit | pygit2.Oid | pygit2.Reference | None = None,
        cached: bool = False,
        flags: pygit2.enums.DiffOption = pygit2.enums.DiffOption.NORMAL,
        context_lines: int = 3,
        interhunk_lines: int = 0,
    ) -> pygit2.Diff | pygit2.Patch:
        args: tuple[object, ...] = (a, b)
        kwargs: dict[str, object] = {
            "cached": cached,
            "flags": flags,
            "context_lines": context_lines,
            "interhunk_lines": interhunk_lines,
        }
        calls.append((args, kwargs))
        if (
            fail is not None
            and not cached
            and a == "HEAD"
            and b is None
            and context_lines == 0
            and flags == cli._helpers._DIFF_SINCE_HEAD_FLAGS
            and len(_range_diff_calls(calls)) == fail_on_call
        ):
            raise fail
        return original(
            self,
            a,
            b,
            cached=cached,
            flags=flags,
            context_lines=context_lines,
            interhunk_lines=interhunk_lines,
        )

    monkeypatch.setattr(pygit2.repository.BaseRepository, "diff", diff)
    return calls


def _run(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *args: str,
) -> tuple[int, str]:
    monkeypatch.setattr("sys.argv", ["check_rst.py", "--no-config", *args])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert isinstance(exc.value.code, int)
    captured = capsys.readouterr()
    assert "Traceback" not in captured.err
    return exc.value.code, captured.out


def _run_capturing_oserror(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *args: str,
) -> CliOutcome:
    """Represent the unrelated-file regression as an assertion failure."""
    try:
        exit_code, output = _run(monkeypatch, capsys, *args)
    except OSError as exc:
        return None, capsys.readouterr().out, f"{type(exc).__name__}: {exc}"
    return exit_code, output, None


def _range_diff_calls(calls: list[DiffCall]) -> list[DiffCall]:
    return [
        call
        for call in calls
        if call[0][:2] == ("HEAD", None) and call[1].get("context_lines") == 0 and call[1].get("flags") is not None
    ]


@pytest.mark.integration
@pytest.mark.parametrize("count", [3, 6], ids=["n3", "n6"])
@pytest.mark.parametrize(
    ("row", "argv", "expected_diffs"),
    [
        ("bare-check", ("check",), 1),
        ("git-scope-check", ("check", "--git-scope", "{files}"), 1),
        ("git-scope-review", ("check", "--skip-fixable", "--git-scope", "{files}"), 1),
        ("git-scope-diff", ("diff", "--git-scope", "{files}"), 1),
        ("git-scope-fix", ("fix", "--git-scope", "{files}"), 2),
        ("bare-fix-fast", ("fix", "--fast"), 1),
    ],
    ids=["bare-check", "git-scope-check", "git-scope-review", "git-scope-diff", "git-scope-fix", "bare-fix-fast"],
)
def test_git_scoped_ranges_construct_fixed_diffs_per_invocation(
    tmp_git_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    count: int,
    row: str,
    argv: tuple[str, ...],
    expected_diffs: int,
) -> None:
    monkeypatch.chdir(tmp_git_repo)
    selected = _prepare_changed_files(tmp_git_repo, count)
    calls = _spy_repository_diffs(monkeypatch)
    selected_names = [path.name for path in selected]
    expanded_argv = tuple(selected_names if item == "{files}" else [item] for item in argv)
    flat_argv = tuple(item for group in expanded_argv for item in group)

    exit_code, output = _run(monkeypatch, capsys, *flat_argv)

    if "fix" in row:
        assert exit_code == 0
        for index, path in enumerate(selected):
            assert path.read_text(encoding="utf-8") == _title(f"Expanded page {index}")
    elif row == "git-scope-review":
        assert exit_code == 0
        for path in selected:
            assert f"↷ {path.name}: 1 auto-fixable finding(s) suppressed" in output
    else:
        assert exit_code == 1
        for index, path in enumerate(selected):
            if row.endswith("check"):
                assert f"{path.name}:2: ERROR: adornment must be {len(f'Expanded page {index}') + 2} chars" in output
            else:
                assert f"--- {path.name}\n+++ {path.name}\n" in output
    assert (tmp_git_repo / "unchanged.rst").read_text(encoding="utf-8") == _title("Unchanged")
    assert (tmp_git_repo / "unselected.txt").read_text(encoding="utf-8") == "Changed but not selected.\n"

    range_calls = _range_diff_calls(calls)
    assert len(range_calls) == expected_diffs
    assert all(call[0][:2] == ("HEAD", None) for call in range_calls)


@pytest.mark.integration
def test_full_fix_refreshes_ranges_after_all_writes(
    tmp_git_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_git_repo)
    document = tmp_git_repo / "stale-guard.rst"
    original = _heading("Primary") + "Section\n=======\n\nPlain paragraph.\n"
    document.write_text(original, encoding="utf-8")
    _git(tmp_git_repo, "add", document.name)
    _git(tmp_git_repo, "commit", "-m", "stale guard baseline")
    document.write_text(
        _heading("Primary") + "Changed section\n=======\n\nSome **bold *inner* text** inside.\n",
        encoding="utf-8",
    )

    exit_code, output = _run(monkeypatch, capsys, "fix", "--git-scope", document.name)

    assert exit_code == 0
    assert "WARNING: nested inline markup in bold span" in output
    expected = _heading("Primary") + _heading("Changed section", "*") + "Some **bold *inner* text** inside.\n"
    assert document.read_text(encoding="utf-8") == expected


@pytest.mark.integration
@pytest.mark.parametrize(
    ("row", "argv", "unreadable_name"),
    [
        ("after-bare-check", ("check",), "zz-unreadable.txt"),
        ("after-git-scope-check", ("check", "--git-scope", "{file}"), "zz-unreadable.txt"),
        ("after-bare-fix-fast", ("fix", "--fast"), "zz-unreadable.txt"),
        ("before-bare-check", ("check",), "aa-unreadable.txt"),
    ],
    ids=["after-bare-check", "after-git-scope-check", "after-bare-fix-fast", "before-bare-check"],
)
def test_unrelated_unreadable_file_does_not_affect_git_scoped_run(
    tmp_git_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    row: str,
    argv: tuple[str, ...],
    unreadable_name: str,
) -> None:
    monkeypatch.chdir(tmp_git_repo)
    selected = tmp_git_repo / "m.rst"
    selected.write_text(_title("Page"), encoding="utf-8")
    _git(tmp_git_repo, "add", selected.name)
    _git(tmp_git_repo, "commit", "-m", "selected baseline")
    malformed = _malformed_title("Expanded page")
    selected.write_text(malformed, encoding="utf-8")
    expanded_argv = tuple(selected.name if item == "{file}" else item for item in argv)

    expected = _run_capturing_oserror(monkeypatch, capsys, *expanded_argv)
    assert expected[2] is None
    expected_bytes = selected.read_bytes()
    selected.write_text(malformed, encoding="utf-8")
    unreadable = tmp_git_repo / unreadable_name
    unreadable.write_text("Invented unrelated input.\n", encoding="utf-8")
    _fail_source_read(monkeypatch, unreadable)

    # Guard the real shared diff's lazy patch seam too. A synthetic error
    # here fires only if check_rst materializes the unrelated delta.
    original = pygit2.repository.BaseRepository.diff

    class DiffWithUnopenableUntrackedPatch:
        def __init__(self, diff: pygit2.Diff) -> None:
            self.diff = diff

        @property
        def deltas(self) -> Iterator[pygit2.DiffDelta]:
            return iter(self.diff.deltas)

        def __getitem__(self, index: int) -> pygit2.Patch | None:
            delta = list(self.diff.deltas)[index]
            if delta.new_file.raw_path == unreadable.name.encode():
                raise OSError("worktree patch could not be opened")
            return self.diff[index]

    def wrap_diff(
        self: pygit2.Repository,
        a: str,
        b: None,
        *,
        cached: bool = False,
        flags: pygit2.enums.DiffOption,
        context_lines: int,
    ) -> object:
        return DiffWithUnopenableUntrackedPatch(
            original(self, a, b, cached=cached, flags=flags, context_lines=context_lines)
        )

    monkeypatch.setattr(pygit2.Repository, "diff", wrap_diff)
    actual = _run_capturing_oserror(monkeypatch, capsys, *expanded_argv)

    assert actual == expected, row
    assert selected.read_bytes() == expected_bytes


def _fail_source_read(monkeypatch: pytest.MonkeyPatch, blocked: Path) -> None:
    original = Path.read_bytes

    def read_bytes(path: Path) -> bytes:
        if path.resolve() == blocked:
            raise OSError(errno.EACCES, "cannot open worktree file", path)
        return original(path)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)


def _assert_worktree_error(output: str, repo: Path, action: str) -> str:
    lines = output.splitlines()
    assert len(lines) == 1, output
    assert lines[0].startswith(f"check_rst: {repo}: git {action} failed:")
    return lines[0]


@pytest.mark.integration
@pytest.mark.parametrize(
    "command",
    [("check",), ("diff",), ("diff", "--fast"), ("fix",), ("fix", "--fast")],
    ids=["check", "diff", "diff-fast", "fix", "fix-fast"],
)
@pytest.mark.parametrize("scoped", [False, True], ids=["bare", "git-scope"])
@pytest.mark.parametrize("requested", [False, True], ids=["unrequested", "requested"])
def test_failed_shared_diff_refuses_entire_worktree(
    tmp_git_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: tuple[str, ...],
    scoped: bool,
    requested: bool,
) -> None:
    monkeypatch.chdir(tmp_git_repo)
    (readable,) = _prepare_changed_files(tmp_git_repo, 1)
    control_argv = (*command, "--git-scope", readable.name) if scoped else command
    control = _run_capturing_oserror(monkeypatch, capsys, *control_argv)
    assert control[2] is None
    if command[0] == "fix":
        assert control[0] == 0
        assert readable.read_text(encoding="utf-8") == _title("Expanded page 0")
    else:
        assert control[0] == 1
        assert readable.name in control[1]
    readable.write_text(_malformed_title("Expanded page 0"), encoding="utf-8")

    before_readable = command[0] == "check"
    blocked = tmp_git_repo / (
        ("a-blocked.rst" if before_readable else "z-blocked.rst") if requested else "unselected.txt"
    )
    if requested:
        blocked.write_text("Initial.\n", encoding="utf-8")
        _git(tmp_git_repo, "add", blocked.name)
        _git(tmp_git_repo, "commit", "-m", "additional baseline", "--", blocked.name)
    blocked.write_text("Changed.\n", encoding="utf-8")
    before = {path: path.read_bytes() for path in (readable, blocked)}

    operands = [readable.name]
    if requested:
        operands = sorted([readable.name, blocked.name])
    argv = (*command, "--git-scope", *operands) if scoped else command
    error = (
        OSError(errno.EACCES, "cannot open worktree file", blocked)
        if before_readable
        else OSError(f"cannot open worktree file {blocked}")
    )
    calls = _spy_repository_diffs(monkeypatch, fail=error)

    code, output, escaped = _run_capturing_oserror(monkeypatch, capsys, *argv)

    assert escaped is None
    assert (code, len(_range_diff_calls(calls))) == (1, 1)
    assert str(blocked) in _assert_worktree_error(output, tmp_git_repo, "diff")
    assert readable.name not in output
    assert {path: path.read_bytes() for path in before} == before


@pytest.mark.integration
def test_failed_shared_diff_has_existing_json_command_error(
    tmp_git_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_git_repo)
    (readable,) = _prepare_changed_files(tmp_git_repo, 1)
    _spy_repository_diffs(monkeypatch, fail=OSError("cannot open worktree file"))

    code, output, escaped = _run_capturing_oserror(monkeypatch, capsys, "check", "--format=json")
    assert escaped is None
    model = json.loads(output)
    assert code == 1
    assert model["schema_version"] == 1
    assert model["mode"] == "unavailable"
    assert model["files"] == []
    assert model["summary"]["files_checked"] == 0
    assert model["summary"]["errors"] == 1
    assert model["errors"] == [
        {"kind": "command", "message": f"check_rst: {tmp_git_repo}: git diff failed: cannot open worktree file"}
    ]
    assert readable.name not in output


@pytest.mark.integration
@pytest.mark.parametrize("scoped", [False, True], ids=["bare", "git-scope"])
def test_list_table_git_selection_does_not_read_changed_ranges(
    tmp_git_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    scoped: bool,
) -> None:
    monkeypatch.chdir(tmp_git_repo)
    (document,) = _prepare_changed_files(tmp_git_repo, 1)
    document.write_text(
        _heading("Tables") + "+-------+-------+\n| Basil | Thyme |\n+-------+-------+\n",
        encoding="utf-8",
    )
    calls = _spy_repository_diffs(monkeypatch, fail=OSError("cannot open unrelated tracked file"))
    selection = ("--git-scope", document.name) if scoped else ()

    code, output = _run(monkeypatch, capsys, "list-table", "--apply", *selection)

    assert code == 0, output
    assert _range_diff_calls(calls) == []
    assert ".. list-table::" in document.read_text(encoding="utf-8")


@pytest.mark.integration
@pytest.mark.parametrize("scoped", [False, True], ids=["bare", "git-scope"])
def test_worktree_status_oserror_stops_before_range_diff(
    tmp_git_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    scoped: bool,
) -> None:
    monkeypatch.chdir(tmp_git_repo)
    (readable,) = _prepare_changed_files(tmp_git_repo, 1)
    before = readable.read_bytes()
    blocked = tmp_git_repo / "unselected.txt"

    def fail_status(self: pygit2.Repository, **_kwargs: object) -> dict[str, int]:
        raise OSError(errno.EACCES, "cannot open worktree file", blocked)

    monkeypatch.setattr(pygit2.Repository, "status", fail_status)
    calls = _spy_repository_diffs(monkeypatch)
    argv = ("fix", "--git-scope", readable.name) if scoped else ("fix", "--fast")

    code, output, escaped = _run_capturing_oserror(monkeypatch, capsys, *argv)

    assert escaped is None
    assert code == 1
    assert str(blocked) in _assert_worktree_error(output, tmp_git_repo, "status")
    assert not calls
    assert readable.read_bytes() == before


@pytest.mark.integration
def test_full_fix_reports_failed_refreshed_snapshot_after_writing(
    tmp_git_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_git_repo)
    selected = _prepare_changed_files(tmp_git_repo, 2)
    blocked = tmp_git_repo / "unselected.txt"
    calls = _spy_repository_diffs(monkeypatch, fail=OSError(f"cannot open worktree file {blocked}"), fail_on_call=2)

    code, output, escaped = _run_capturing_oserror(
        monkeypatch, capsys, "fix", "--quiet", "--git-scope", *(path.name for path in selected)
    )

    assert escaped is None
    assert (code, len(_range_diff_calls(calls))) == (1, 2)
    diagnostic = _assert_worktree_error(output, tmp_git_repo, "diff")
    assert str(blocked) in diagnostic
    assert "after writing" in diagnostic
    for index, path in enumerate(selected):
        assert path.read_text(encoding="utf-8") == _title(f"Expanded page {index}")


@pytest.mark.integration
@pytest.mark.parametrize(
    "command",
    [("check",), ("diff",), ("diff", "--fast"), ("fix",), ("fix", "--fast")],
    ids=["check", "diff", "diff-fast", "fix", "fix-fast"],
)
def test_bare_untracked_source_read_error_is_attributed_to_the_file(
    tmp_git_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: tuple[str, ...],
) -> None:
    monkeypatch.chdir(tmp_git_repo)
    (readable,) = _prepare_changed_files(tmp_git_repo, 1)
    blocked = tmp_git_repo / "untracked.rst"
    before = readable.read_bytes()
    _fail_source_read(monkeypatch, blocked)

    code, output, escaped = _run_capturing_oserror(monkeypatch, capsys, *command)

    assert escaped is None
    assert code == 1
    diagnostics = [line for line in output.splitlines() if "cannot read input" in line]
    assert len(diagnostics) == 1
    assert diagnostics[0].startswith(f"check_rst: {blocked.name}:")
    assert str(blocked) not in diagnostics[0]
    assert "git diff failed" not in output
    if command[0] == "fix":
        assert readable.read_bytes() == before


@pytest.mark.integration
def test_giterror_preflight_reports_one_worktree_error(
    tmp_git_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_git_repo)
    selected = _prepare_changed_files(tmp_git_repo, 2)
    before = [path.read_bytes() for path in selected]
    calls = _spy_repository_diffs(monkeypatch, fail=pygit2.GitError("object database failure"))

    code, output, escaped = _run_capturing_oserror(monkeypatch, capsys, "fix", "--fast")

    assert escaped is None
    assert (code, len(_range_diff_calls(calls))) == (1, 1)
    assert "object database failure" in _assert_worktree_error(output, tmp_git_repo, "diff")
    assert [path.read_bytes() for path in selected] == before


@pytest.mark.integration
@pytest.mark.parametrize(
    ("attribute", "autocrlf", "expected"),
    [
        ("text eol=crlf", "false", [(6, 6)]),
        ("", "true", [(6, 6)]),
        ("-diff", "false", []),
        ("binary", "false", []),
    ],
    ids=["eol-crlf", "autocrlf", "no-diff", "binary"],
)
def test_changed_line_ranges_preserve_git_filters_and_binary_attributes(
    tmp_git_repo: Path,
    attribute: str,
    autocrlf: str,
    expected: list[tuple[int, int]],
) -> None:
    _git(tmp_git_repo, "config", "core.autocrlf", autocrlf)
    if attribute:
        (tmp_git_repo / ".gitattributes").write_text(f"*.rst {attribute}\n", encoding="utf-8")

    document = tmp_git_repo / "document.rst"
    body = b"Title\n=====\n\nOne.\n\nTwo.\n\nThree.\n"
    document.write_bytes(body)
    _git(tmp_git_repo, "add", ".")
    _git(tmp_git_repo, "commit", "-m", "attributes baseline")
    if expected:
        body = body.replace(b"\n", b"\r\n")
    document.write_bytes(body.replace(b"Two.", b"Two changed."))

    assert cli._helpers._changed_line_ranges(document, tmp_git_repo) == expected
