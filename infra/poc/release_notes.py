#!/usr/bin/env python3
"""Release notes for the update agent (D141): for every release tag newer than
the running version, the tag's CHANGELOG.md section, the same text as the
GitHub Release body (.github/scripts/release_notes.py).

Run by infra/poc/portal-agent.sh after each update check; prints one JSON
object on stdout and nothing else:

  {"releases_url": "https://github.com/<owner>/<repo>/releases",
   "releases": [{"version": "0.49.0", "date": "2026-12-01", "notes": "..."}, ...]}

newest release first. It reads only the local repository (git tag, git show):
no network. The agent writes the JSON through a psql variable; the portal
only reads it and escapes it when it shows it.

  release_notes.py --repo DIR [--as-user USER] --running 0.48.0 --latest 0.50.0

A preview of the next release (D198): the tag, its version, the commit and the
draft notes, the "## Unreleased" section of CHANGELOG.md at that commit:

  release_notes.py --repo DIR [--as-user USER] --preview-tag preview/0.90.0-1 --commit <40 hex>

  {"tag": "preview/0.90.0-1", "version": "0.90.0", "number": 1,
   "commit": "<40 hex>", "notes": "..."}
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess  # nosec B404
import sys

VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
MAX_RELEASES = 20
MAX_NOTES = 8000  # characters per release
MAX_TOTAL = 90000  # characters of JSON; psql variables travel on a command line
PREVIEW_RE = re.compile(r"^preview/(\d{1,4}\.\d{1,4}\.\d{1,4})-(\d{1,4})$")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
URL_RE = re.compile(r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def version_key(v: str) -> tuple[int, int, int]:
    a, b, c = v.split(".")
    return int(a), int(b), int(c)


def section(changelog: str, version: str) -> tuple[str, str] | None:
    """(date, notes) of ``## <version> — <date>`` in a CHANGELOG, or None."""
    m = re.search(
        rf"^## \[?{re.escape(version)}\]?(?P<rest>[^\n]*)\n(?P<body>.*?)(?=^## |\Z)",
        changelog,
        re.M | re.S,
    )
    if not m:
        return None
    d = re.search(r"\d{4}-\d{2}-\d{2}", m.group("rest"))
    return (d.group(0) if d else ""), m.group("body").strip()


def unreleased(changelog: str) -> str:
    """The first ``## Unreleased...`` section of a CHANGELOG (the next
    release's draft notes), or ''."""
    m = re.search(r"^## Unreleased[^\n]*\n(?P<body>.*?)(?=^## |\Z)", changelog, re.M | re.S)
    return m.group("body").strip()[:MAX_NOTES] if m else ""


def preview(tag: str, commit: str, changelog: str) -> dict:
    m = PREVIEW_RE.match(tag)
    if not m or not COMMIT_RE.match(commit):
        raise ValueError("bad preview")
    return {
        "tag": tag,
        "version": m.group(1),
        "number": int(m.group(2)),
        "commit": commit,
        "notes": unreleased(changelog),
    }


def releases(changelogs: dict[str, str], running: str, latest: str) -> list[dict]:
    """The sections for every version in (running, latest], newest first.
    ``changelogs`` maps a version to the CHANGELOG.md text at its tag."""
    out = []
    for v in sorted(changelogs, key=version_key, reverse=True):
        if not (version_key(running) < version_key(v) <= version_key(latest)):
            continue
        found = section(changelogs[v], v)
        if found is None:
            continue
        date, notes = found
        out.append({"version": v, "date": date, "notes": notes[:MAX_NOTES]})
    return out[:MAX_RELEASES]


def releases_url(remote: str) -> str:
    """The GitHub releases page of an origin URL (https or git@), else ''."""
    remote = remote.strip()
    remote = re.sub(r"^git@github\.com:", "https://github.com/", remote)
    remote = re.sub(r"^(ssh://)?git@github\.com/", "https://github.com/", remote)
    remote = re.sub(r"^https://[^@/]*@", "https://", remote)  # never keep credentials
    remote = re.sub(r"\.git$", "", remote).rstrip("/")
    return remote + "/releases" if URL_RE.match(remote) else ""


def fit(items: list[dict]) -> list[dict]:
    while items and len(json.dumps(items)) > MAX_TOTAL:
        items = items[:-1]  # drop the oldest
    return items


def _git(repo: str, user: str | None, *args: str) -> str:
    cmd = ["git", "-C", repo, *args]
    if user and user != "root":
        cmd = ["sudo", "-u", user, "-H", *cmd]
    # Fixed argument lists, never a shell; the values are version numbers and paths.
    return subprocess.run(  # noqa: S603  # nosec B603
        cmd, check=True, capture_output=True, text=True, timeout=60
    ).stdout


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--repo", required=True)
    p.add_argument("--as-user")
    p.add_argument("--running")
    p.add_argument("--latest")
    p.add_argument("--preview-tag")
    p.add_argument("--commit")
    a = p.parse_args(argv)
    if a.preview_tag is not None:
        if not (PREVIEW_RE.match(a.preview_tag) and COMMIT_RE.match(a.commit or "")):
            print("bad preview", file=sys.stderr)
            return 2
        try:
            text = _git(a.repo, a.as_user, "show", f"{a.commit}:CHANGELOG.md")
        except subprocess.CalledProcessError:
            text = ""
        print(json.dumps(preview(a.preview_tag, a.commit, text)))
        return 0
    if not (a.running and a.latest):
        print("--running and --latest are needed", file=sys.stderr)
        return 2
    if not (VERSION_RE.match(a.running) and VERSION_RE.match(a.latest)):
        print("bad version", file=sys.stderr)
        return 2
    tags = _git(a.repo, a.as_user, "tag", "--merged", "origin/main", "--list", "v*").split()
    changelogs = {}
    for tag in tags:
        v = tag[1:]
        if not VERSION_RE.match(v) or not (
            version_key(a.running) < version_key(v) <= version_key(a.latest)
        ):
            continue
        try:
            changelogs[v] = _git(a.repo, a.as_user, "show", f"{tag}:CHANGELOG.md")
        except subprocess.CalledProcessError:
            continue
    try:
        url = releases_url(_git(a.repo, a.as_user, "remote", "get-url", "origin"))
    except subprocess.CalledProcessError:
        url = ""
    items = fit(releases(changelogs, a.running, a.latest))
    print(json.dumps({"releases_url": url[:200], "releases": items}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
