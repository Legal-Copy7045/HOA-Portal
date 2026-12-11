"""No merge-conflict markers in tracked text files (0.91.0 integration).

Three files carried `<<<<<<< HEAD` / `=======` / `>>>>>>> origin/...` blocks
from 0.88.0 to 0.90.0 (two owner manual pages and ui-navigation.md): nothing
looked. A line that starts with seven `<` or `>` and a space (or nothing
more), or is exactly seven `=`, fails here. A file that legitimately shows
them (a page explaining git) goes in ALLOWED with its reason.
"""

from __future__ import annotations

import os
import re
import subprocess  # nosec B404 - git ls-files only, no shell
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

# path -> reason. Keep this short.
ALLOWED: dict[str, str] = {}

# C-6 (0.91.0 review): "=======" with trailing spaces and a diff3 "|||||||"
# base marker count too.
MARKER = re.compile(r"^(<{7}|>{7}|\|{7})( |$)|^={7}[ \t]*$")

# Binary and generated files: not read.
SKIP_SUFFIXES = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf", ".zip", ".gz",
    ".woff", ".woff2", ".ttf", ".otf", ".eot", ".mp4", ".webm", ".sqlite3",
}  # fmt: skip


def _tracked() -> list[str]:
    try:
        out = subprocess.run(  # noqa: S603  # nosec B603 B607 - fixed git command, no shell
            ["git", "-c", f"safe.directory={ROOT}", "ls-files", "-z"],  # noqa: S607
            cwd=ROOT,
            capture_output=True,
            check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        # In CI a missing git is a failure, never a silent skip (C-6).
        if os.environ.get("CI"):
            pytest.fail("git is needed to list the tracked files in CI")
        pytest.skip("not a git checkout")
    return [p for p in out.decode("utf-8", "replace").split("\0") if p]


def findings(paths: list[str], root: Path = ROOT) -> list[str]:
    found = []
    for rel in paths:
        if rel in ALLOWED or Path(rel).suffix.lower() in SKIP_SUFFIXES:
            continue
        path = root / rel
        if not path.is_file():
            continue
        data = path.read_bytes()
        if b"\0" in data[:8192]:
            continue  # binary
        for number, line in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
            if MARKER.match(line):
                found.append(f"{rel}:{number}: {line[:60]}")
    return found


def test_no_tracked_file_has_merge_conflict_markers():
    found = findings(_tracked())
    assert not found, "resolve these merge-conflict markers:\n" + "\n".join(found)


def test_the_guard_finds_each_marker_and_nothing_like_it(tmp_path):
    (tmp_path / "a.md").write_text(
        "text\n<<<<<<< HEAD\nours\n=======\ntheirs\n>>>>>>> origin/x\n", encoding="utf-8"
    )
    (tmp_path / "b.md").write_text(
        "Title\n========\n<<<<<<<<\n== a =======\nx <<<<<<< y\n>>>>>>>>\n", encoding="utf-8"
    )
    assert [f.split(":")[1] for f in findings(["a.md", "b.md"], tmp_path)] == ["2", "4", "6"]


def test_the_guard_finds_trailing_spaces_and_the_diff3_base_marker(tmp_path):
    (tmp_path / "c.md").write_text(
        "<<<<<<< HEAD\nours\n||||||| base\nold\n=======  \ntheirs\n>>>>>>> x\n|||||||| not one\n",
        encoding="utf-8",
    )
    assert [f.split(":")[1] for f in findings(["c.md"], tmp_path)] == ["1", "3", "5", "7"]


def test_a_missing_git_fails_in_ci(monkeypatch):
    def no_git(*a, **k):
        raise OSError("git: not found")

    monkeypatch.setattr(subprocess, "run", no_git)
    monkeypatch.setenv("CI", "true")
    with pytest.raises(pytest.fail.Exception):
        _tracked()


def test_allowed_entries_exist_and_give_a_reason():
    tracked = set(_tracked())
    for path, reason in ALLOWED.items():
        assert path in tracked, path
        assert reason.strip(), path
