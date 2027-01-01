#!/usr/bin/env python3
"""The weekly scheduled full check (.github/workflows/full-check.yml, owner 2026-12-01).

    python3 .github/scripts/full_check.py due        # run=true|false to $GITHUB_OUTPUT (FORCE=true: always run)
    python3 .github/scripts/full_check.py artifact   # make regression/out safe to upload; exit 1 if it is not

`due`: the full check is skipped when main has not changed since the newest full check logged in
regression/RUNS.md (regression/release_logs.py: full_check_covers_head; only run records changed).

`artifact`: the repository is public, so the artifact is checked before upload even though it holds the
fictional demo community only. The sign-in material of the throwaway demo sites (session keys, the passkey
user's password, authenticator secrets), the simulation's database snapshots and stored files, and the walk flows'
made-up upload files are removed, and the PC's own folder names, which hold its user's name, are left out of the
text files; then every file left must be one of the expected types (results, logs, reports, briefs, screenshots), and the
repository's privacy guard (.github/scripts/privacy_guard.py) checks the text for anything that looks like a
credential (and the private terms when PRIVACY_DENYLIST is set) and the screenshots for camera or location
metadata. Standard library only.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "regression" / "out"
sys.path.insert(0, str(ROOT / "regression"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import privacy_guard  # noqa: E402
import release_logs  # noqa: E402

# Written by regression/page_setup.py for the browser stages: sign-in to a demo site that is gone once the job
# ends, but never published.
SIGN_IN_FILES = (
    "page-sessions.json",
    "walk-sessions.json",
    "walk-secrets.json",
    "passkey-user.json",
)
# Database snapshots (pg_dump) and stored files: the reviewers read the results, not the databases.
# flow-files: the made-up PDFs the walk's flows upload (regression/flows/scene_vendor_onboarding.py); inputs,
# not results (the 2026-12-13 run refused them as an unexpected file type and uploaded nothing).
REMOVED_DIRS = ("simulation", "media", "previous", "flow-files")
EXPECTED_SUFFIXES = frozenset({".json", ".md", ".html", ".log", ".xml", ".txt", ".yaml", ".png"})


def due(force: bool = False, root: Path = ROOT) -> tuple[bool, str]:
    if force:
        return True, "run by hand with force"
    covered, why = release_logs.full_check_covers_head(root)
    return (not covered), why


def clean(out: Path = OUT) -> list[str]:
    """Remove what never goes in the artifact; the paths removed, relative to out."""
    removed = []
    for name in SIGN_IN_FILES:
        path = out / name
        if path.is_file() or path.is_symlink():
            path.unlink()
            removed.append(name)
    for name in REMOVED_DIRS:
        path = out / name
        if path.is_symlink():
            path.unlink()
            removed.append(name)
        elif path.is_dir():
            shutil.rmtree(path)
            removed.append(name + "/")
    # The walk before this one, kept aside while this one crawled (run.py set_earlier_crawl_aside,
    # catch-up #258): only needed when this run's crawl did not finish.
    earlier = out / "walkthrough-earlier"
    if earlier.is_dir() and not earlier.is_symlink() and (out / "walkthrough.json").is_file():
        shutil.rmtree(earlier)
        removed.append("walkthrough-earlier/")
    return removed


def leave_out_folders(out: Path = OUT, environ=os.environ) -> int:
    """The machine's own folders in the text files (logs, briefs) as "checkout", "runner" and "home"; the number
    of files changed."""
    workspace = environ.get("RUNNER_WORKSPACE", "")
    named = [
        (environ.get("GITHUB_WORKSPACE", ""), "checkout"),
        (str(Path(workspace).parent) if workspace else "", "runner"),
        (environ.get("HOME", ""), "home"),
    ]
    changed = 0
    for path in sorted(out.rglob("*")) if out.is_dir() else []:
        if path.is_symlink() or not path.is_file() or path.suffix.lower() in (".png", ""):
            continue
        before = after = path.read_bytes()
        for folder, name in named:
            if len(folder) > 5:  # never "/" or "/root"
                after = after.replace(folder.encode(), name.encode())
        if after != before:
            path.write_bytes(after)
            changed += 1
    return changed


def problems(out: Path = OUT) -> list[str]:
    """Why regression/out must not be uploaded (nothing: it may)."""
    found = []
    if not out.is_dir():
        return [f"{out} does not exist"]
    rules = privacy_guard.denylist()
    found += [f"private term #{n} can't be read" for n in privacy_guard.broken_terms()]
    for path in sorted(out.rglob("*")):
        rel = path.relative_to(out).as_posix()
        if path.is_symlink():
            found.append(f"{rel}: a link")
            continue
        if path.is_dir():
            continue
        if path.name in SIGN_IN_FILES:
            found.append(f"{rel}: sign-in material")
            continue
        if path.suffix.lower() not in EXPECTED_SUFFIXES:
            found.append(f"{rel}: not an expected file type")
            continue
        data = path.read_bytes()
        if path.suffix.lower() == ".png":
            if data[:8] != b"\x89PNG\r\n\x1a\n":
                found.append(f"{rel}: not a PNG image")
            elif privacy_guard.check_image(rel, data, "full-check artifact: "):
                found.append(f"{rel}: image metadata")
            continue
        if b"\0" in data[:8000]:
            found.append(f"{rel}: binary data in a text file")
            continue
        for n, line in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
            if privacy_guard.CREDENTIALS.search(line):
                found.append(f"{rel}:{n}: looks like a credential")
            for i, rule in enumerate(rules, 1):
                if rule.search(line):
                    found.append(f"{rel}:{n}: matches private term #{i}")
    return found


def main(argv: list[str]) -> int:
    command = argv[0] if argv else ""
    if command == "due":
        run, why = due(os.environ.get("FORCE", "") == "true")
        print(("full check due: " if run else "full check skipped: ") + why)
        output = os.environ.get("GITHUB_OUTPUT")
        if output:
            with open(output, "a", encoding="utf-8") as fh:
                fh.write(f"run={'true' if run else 'false'}\n")
        return 0
    if command == "artifact":
        for rel in clean():
            print(f"removed regression/out/{rel}")
        print(f"folder names left out of {leave_out_folders()} file(s)")
        found = problems()
        for line in found:
            print(f"::error::{line}")
        print(f"full-check artifact: {len(found)} problem(s)")
        return 1 if found else 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
