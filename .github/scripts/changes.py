#!/usr/bin/env python3
"""Which CI groups this run needs (project standard, STANDARD.md 1.2). Writes to $GITHUB_OUTPUT:
  <group>=true|false for every group in .github/changes.yaml, full=true|false, release=true|false.

pull_request: by the files the PR changes (BASE...HEAD). push to main: no group; release=true when VERSION has no
v<VERSION> tag. schedule / workflow_dispatch: every group, full=true (dispatch with RELEASE_INPUT=true on main also
releases an untagged VERSION). Locally: EVENT=pull_request BASE=origin/main HEAD=HEAD python3 .github/scripts/changes.py
"""
import os
import re
import subprocess
import sys
from pathlib import Path

import yaml  # preinstalled on GitHub's ubuntu runners

cfg = yaml.safe_load(Path(".github/changes.yaml").read_text()) or {}
groups = cfg.get("groups", {})
compile_all = lambda pats: [re.compile(p) for p in pats or []]  # noqa: E731
ignore, shared = compile_all(cfg.get("ignore")), compile_all(cfg.get("shared"))
patterns = {g: compile_all(p) for g, p in groups.items()}
event = os.environ.get("EVENT", "")
out = {g: False for g in groups}
full = release = False


def untagged() -> bool:
    v = Path("VERSION").read_text().strip()
    return subprocess.run(["git", "ls-remote", "--exit-code", "--tags", "origin", f"refs/tags/v{v}"],
                          capture_output=True).returncode != 0


def pinned_since_main() -> bool:
    """True when HEAD changes a file of the pins group (or a shared file) against
    origin/main's merge base, or when that cannot be told."""
    # --no-renames: a moved or deleted pinned file counts by its old path too (0.91.1 review).
    diff = subprocess.run(["git", "diff", "--no-renames", "--name-only", "origin/main...HEAD"],
                          capture_output=True, text=True)
    if diff.returncode != 0:
        return True
    pins = patterns.get("pins", [])
    return any(any(p.search(f) for p in [*pins, *shared]) for f in diff.stdout.split()
               if not any(p.search(f) for p in ignore))


if event == "pull_request":
    files = subprocess.run(["git", "diff", "--no-renames", "--name-only", f"{os.environ['BASE']}...{os.environ['HEAD']}"],
                           capture_output=True, text=True, check=True).stdout.split()
    for f in files:
        if any(p.search(f) for p in ignore):
            continue
        hit = [g for g, ps in patterns.items() if any(p.search(f) for p in ps)]
        if any(p.search(f) for p in shared):
            out = {g: True for g in groups}
            break
        if not hit:
            # An unknown file starts every slow group (safe default) but is not a
            # pinned dependency, so it never sends the tests to GitHub's runners
            # (0.81.0: each release's review note did, so every release's suite ran on GitHub).
            out.update({g: True for g in groups if g != "pins"})
            continue
        for g in hit:
            out[g] = True
elif event == "push":
    release = untagged()
else:  # schedule, workflow_dispatch
    out = {g: True for g in groups}
    full = True
    if event == "workflow_dispatch" and os.environ.get("GITHUB_REF", "") != "refs/heads/main":
        # A run started by hand on another branch (0.91.1, owner 2026-12-10): pins is
        # whether the branch changes a pinned file against main, so a release branch
        # that changes none runs on the owner's PC instead of GitHub's runners. When
        # main cannot be compared, pins stays true (GitHub's runners, EXP-003).
        out["pins"] = pinned_since_main()
    release = os.environ.get("RELEASE_INPUT") == "true" and os.environ.get("GITHUB_REF") == "refs/heads/main" and untagged()

out.update(full=full, release=release)
lines = [f"{k}={'true' if v else 'false'}" for k, v in out.items()]
print("\n".join(lines))
if os.environ.get("GITHUB_OUTPUT"):
    with open(os.environ["GITHUB_OUTPUT"], "a") as fh:
        fh.write("\n".join(lines) + "\n")
sys.exit(0)
