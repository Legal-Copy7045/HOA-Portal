#!/usr/bin/env python3
"""The nightly walkthrough on the owner's PC (.github/workflows/nightly-walkthrough.yml, owner 2026-12-08).

    python3 .github/scripts/nightly_walk.py due          # run=true|false, name=walkthrough-<date>-<shortsha> to $GITHUB_OUTPUT
    python3 .github/scripts/nightly_walk.py mark         # record this commit as walked (after the upload)
    python3 .github/scripts/nightly_walk.py pins         # exit 1 when the commit changes pinned dependencies vs main
    python3 .github/scripts/nightly_walk.py artifact DIR # make DIR safe to upload; exit 1 if it is not

`due`: skipped quietly (green) when this commit was already walked: a marker file per commit beside the
runner's checkouts (<runner work dir>/_hoa_nightly_walk/<repository>/<sha>), as test_database.sh keeps
its files there; GitHub's runners start empty, so a run there always walks. FORCE=true always runs.

`pins`: a branch other than main that changes pinned dependencies (.github/changes.yaml group "pins":
requirements, package files, Dockerfiles, workflows and their scripts) is never run on the owner's PC
(EXP-001); start it again with runner "github".

`artifact`: the repository is public, so the report folder is checked before upload even though it holds
the fictional demo community only: sign-in material (session files, secrets, passkey files) is removed,
then every file must be report.html, walkthrough.json or a screenshot (JPEG or PNG) under shots/; no
links; no credential-looking line, private term (PRIVACY_DENYLIST) or server address in the text; no
image metadata (the repository's privacy guard). Standard library only.
"""

from __future__ import annotations

import os
import re
import subprocess  # nosec B404 - fixed git commands
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import privacy_guard  # noqa: E402

SIGN_IN_FILES = frozenset(
    {
        "page-sessions.json",
        "walk-sessions.json",
        "walk-secrets.json",
        "passkey-user.json",
        "effort-spec.json",
    }
)
TOP_FILES = frozenset({"report.html", "walkthrough.json"})
SHOT_SUFFIXES = frozenset({".jpg", ".png"})
# A server address or a sign-in cookie in the report would mean something leaked from the run.
LEAKS = re.compile(r"127\.0\.0\.1|localhost|sessionid=|csrftoken=", re.I)
KEEP_MARKERS = 60


def marker_dir() -> Path | None:
    workspace = os.environ.get("RUNNER_WORKSPACE", "")
    if os.environ.get("RUNNER_ENVIRONMENT") != "self-hosted" or not workspace:
        return None
    repo = re.sub(r"[^A-Za-z0-9._-]", "_", os.environ.get("GITHUB_REPOSITORY", "unknown"))
    return Path(workspace).parent / "_hoa_nightly_walk" / repo


def head() -> str:
    return subprocess.run(  # nosec B603 B607
        ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()


def due(sha: str, force: bool = False, markers: Path | None = None) -> tuple[bool, str]:
    if force:
        return True, "run by hand with force"
    if markers is None:
        return True, "no record of earlier walks on this runner"
    if (markers / sha).is_file():
        return False, f"commit {sha[:7]} was already walked"
    return True, f"commit {sha[:7]} has not been walked"


def mark(sha: str, markers: Path | None) -> None:
    if markers is None:
        return
    markers.mkdir(parents=True, exist_ok=True)
    (markers / sha).write_text(
        datetime.now(UTC).isoformat(timespec="seconds") + "\n", encoding="utf-8"
    )
    old = sorted(markers.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)[KEEP_MARKERS:]
    for path in old:
        path.unlink(missing_ok=True)


def artifact_name(sha: str, when: datetime | None = None) -> str:
    when = when or datetime.now(UTC)
    return f"walkthrough-{when:%Y-%m-%d}-{sha[:7]}"


def pin_patterns(text: str | None = None) -> list[str]:
    """The "pins" group of .github/changes.yaml. Read before anything is installed, with the
    system Python, which may lack PyYAML on the PC: then the flow list is read directly."""
    text = text if text is not None else (ROOT / ".github" / "changes.yaml").read_text()
    try:
        import yaml
    except ImportError:
        found = re.search(r"^\s+pins:\s*\[(.*?)\]\s*(?:#.*)?$", text, re.M | re.S)
        if not found:
            raise SystemExit("no pins group in .github/changes.yaml") from None
        return re.findall(r"'([^']*)'", found.group(1))
    return list(yaml.safe_load(text)["groups"]["pins"])


def pinned_changes(files: list[str]) -> list[str]:
    pins = [re.compile(p) for p in pin_patterns()]
    return [f for f in files if any(p.search(f) for p in pins)]


def clean(dest: Path) -> list[str]:
    """Remove sign-in material anywhere in dest; the paths removed."""
    removed = []
    for path in sorted(dest.rglob("*")):
        if path.name in SIGN_IN_FILES and (path.is_file() or path.is_symlink()):
            path.unlink()
            removed.append(path.relative_to(dest).as_posix())
    return removed


def problems(dest: Path) -> list[str]:
    """Why dest must not be uploaded (nothing: it may)."""
    if not dest.is_dir():
        return [f"{dest} does not exist"]
    found = [f"{name}: missing" for name in sorted(TOP_FILES) if not (dest / name).is_file()]
    rules = privacy_guard.denylist()
    for path in sorted(dest.rglob("*")):
        rel = path.relative_to(dest).as_posix()
        if path.is_symlink():
            found.append(f"{rel}: a link")
            continue
        if path.is_dir():
            if rel != "shots" and not rel.startswith("shots/"):
                found.append(f"{rel}: an unexpected folder")
            continue
        if path.name in SIGN_IN_FILES:
            found.append(f"{rel}: sign-in material")
            continue
        data = path.read_bytes()
        if rel.startswith("shots/"):
            suffix = path.suffix.lower()
            if suffix not in SHOT_SUFFIXES:
                found.append(f"{rel}: not an expected file type")
            elif suffix == ".png" and data[:8] != b"\x89PNG\r\n\x1a\n":
                found.append(f"{rel}: not a PNG image")
            elif suffix == ".jpg" and data[:3] != b"\xff\xd8\xff":
                found.append(f"{rel}: not a JPEG image")
            elif privacy_guard.check_image(rel, data, "nightly walkthrough artifact: "):
                found.append(f"{rel}: image metadata")
            continue
        if rel not in TOP_FILES:
            found.append(f"{rel}: not an expected file")
            continue
        if b"\0" in data:
            found.append(f"{rel}: binary data in a text file")
            continue
        for n, line in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
            if privacy_guard.CREDENTIALS.search(line):
                found.append(f"{rel}:{n}: looks like a credential")
            if LEAKS.search(line):
                found.append(f"{rel}:{n}: a server address or sign-in cookie")
            for i, rule in enumerate(rules, 1):
                if rule.search(line):
                    found.append(f"{rel}:{n}: matches private term #{i}")
    return found


def _output(**values: str) -> None:
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as fh:
            for key, value in values.items():
                fh.write(f"{key}={value}\n")


def main(argv: list[str]) -> int:
    command = argv[0] if argv else ""
    if command == "due":
        sha = head()
        run, why = due(sha, os.environ.get("FORCE", "") == "true", marker_dir())
        print(("nightly walkthrough due: " if run else "nightly walkthrough skipped: ") + why)
        _output(run="true" if run else "false", sha=sha, name=artifact_name(sha))
        return 0
    if command == "mark":
        mark(head(), marker_dir())
        return 0
    if command == "pins":
        files = subprocess.run(  # nosec B603 B607
            ["git", "diff", "--name-only", "FETCH_HEAD", "HEAD"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.split()
        changed = pinned_changes(files)
        for path in changed:
            print(f"::error::{path} is a pinned dependency changed from main")
        if changed:
            print(
                "This branch changes pinned dependencies, which never run on the owner's PC (EXP-001): "
                "run the workflow again with runner 'github'."
            )
        return 1 if changed else 0
    if command == "artifact" and len(argv) == 2:
        dest = Path(argv[1])
        for rel in clean(dest):
            print(f"removed {rel}")
        found = problems(dest)
        for line in found:
            print(f"::error::{line}")
        print(f"nightly walkthrough artifact: {len(found)} problem(s)")
        return 1 if found else 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
