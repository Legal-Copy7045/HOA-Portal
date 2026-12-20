#!/usr/bin/env python3
"""Clean up after a release on the development machine (owner, 2026-12-03).

Builders and integration runs leave git worktrees beside the main checkout and Postgres
databases behind them (test_hoa_*_gw0, hoa_b067_*, ...). Left to grow, they fill the disk
and make Postgres take minutes to recover after a container restart. Run this once the
release tag is confirmed, and before starting the next release's builders:

    python3 scripts/dev_cleanup.py            # show what would go
    python3 scripts/dev_cleanup.py --apply    # remove it

It keeps the main checkout, the worktree it runs from, any worktree changed in the last
half hour, any worktree or database whose name contains a --keep word, and the server's
own databases. A worktree with uncommitted changes is saved first as a binary-safe patch
in ~/old-worktree-patches/ (named so two folders never overwrite each other). Branches
stay in git, so no commit is lost. Development only: it refuses any database that is not
on this machine.
"""

from __future__ import annotations

import argparse
import os
import pathlib
import re
import subprocess  # nosec B404
import sys
from urllib.parse import urlparse

ALWAYS_KEEP_DBS = {"postgres", "template0", "template1", "hoa"}
# Only plain names are ever dropped, so a name can never carry SQL (EXP-001, 0.67.0).
PLAIN_NAME = re.compile(r"^[a-z0-9_]+$")
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", ""}


def worktrees_to_remove(paths: list[str], here: str, keep: list[str]) -> list[str]:
    """Every worktree except the main checkout (git lists it first), the one this runs
    from, and those whose folder name holds a keep word."""
    out = []
    for i, p in enumerate(paths):
        if i == 0 or os.path.realpath(p) == os.path.realpath(here):
            continue
        name = pathlib.PurePath(p).name
        if any(k and k in name for k in keep):
            continue
        out.append(p)
    return out


def databases_to_drop(names: list[str], keep: list[str]) -> list[str]:
    """Every plainly named database except the server's own and those holding a keep word."""
    return [
        n
        for n in names
        if n not in ALWAYS_KEEP_DBS and PLAIN_NAME.match(n) and not any(k and k in n for k in keep)
    ]


# A worktree touched more recently than this is someone's live work: left alone (BUG-004).
RECENT_MINUTES = 30


def is_recent(mtimes: list[float], now: float, minutes: int = RECENT_MINUTES) -> bool:
    """True when any of these modification times is within the last ``minutes``."""
    return any(now - m < minutes * 60 for m in mtimes)


def patch_name(path: str, stamp: str) -> str:
    """A patch file name that two worktrees with the same folder name never share."""
    import hashlib

    digest = hashlib.sha256(path.encode()).hexdigest()[:8]
    return f"{pathlib.PurePath(path).name}-{digest}-{stamp}.patch"


def _recently_active(tree: str) -> bool:
    """The worktree's index, HEAD or any changed file moved in the last half hour."""
    import time

    git_dir = pathlib.Path(_run(["git", "-C", tree, "rev-parse", "--absolute-git-dir"]).strip())
    paths = [git_dir / "index", git_dir / "HEAD"]
    for line in _run(["git", "-C", tree, "status", "--porcelain"]).splitlines():
        paths.append(pathlib.Path(tree) / line[3:].split(" -> ")[-1])
    return is_recent([p.stat().st_mtime for p in paths if p.exists()], time.time())


def _run(cmd: list[str], **kw) -> str:
    return subprocess.run(cmd, check=True, capture_output=True, text=True, **kw).stdout  # noqa: S603  # nosec B603


def _worktrees(here: str) -> list[str]:
    """All worktrees; git lists the main checkout first."""
    out = _run(["git", "-C", here, "worktree", "list", "--porcelain"])
    return [line.split(" ", 1)[1] for line in out.splitlines() if line.startswith("worktree ")]


def _psql(url: str, sql: str) -> str:
    return _run(["psql", url, "-Atc", sql])


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--apply", action="store_true", help="remove; without it, only list")
    ap.add_argument("--keep", action="append", default=[], help="keep names containing this")
    ap.add_argument("--here", default=str(pathlib.Path(__file__).resolve().parents[1]))
    args = ap.parse_args()

    url = os.environ.get(
        "CLEANUP_DATABASE_URL", "postgres://hoa_owner:hoa_owner@localhost:5432/postgres"
    )
    if (urlparse(url).hostname or "") not in LOCAL_HOSTS:
        print("Refusing: the database is not on this machine.", file=sys.stderr)
        return 2

    all_trees = _worktrees(args.here)
    main_checkout = all_trees[0]
    trees = worktrees_to_remove(all_trees, args.here, args.keep)
    try:
        dbs = databases_to_drop(_psql(url, "select datname from pg_database").split(), args.keep)
    except (subprocess.CalledProcessError, FileNotFoundError):
        print("Postgres is not reachable; databases left alone.", file=sys.stderr)
        dbs = []

    print(f"{len(trees)} worktrees and {len(dbs)} databases to remove")
    for t in trees:
        print("  worktree", t)
    for d in dbs:
        print("  database", d)
    if not args.apply:
        print("Nothing removed (add --apply).")
        return 0

    import time

    stamp = time.strftime("%Y%m%d-%H%M%S")
    patches = pathlib.Path.home() / "old-worktree-patches"
    for t in trees:
        if pathlib.Path(t).exists():
            if _recently_active(t):
                print("  kept (changed in the last half hour)", t)
                continue
            if _run(["git", "-C", t, "status", "--porcelain"]).strip():
                patches.mkdir(exist_ok=True)
                _run(["git", "-C", t, "add", "-A"])
                (patches / patch_name(t, stamp)).write_text(
                    _run(["git", "-C", t, "diff", "--cached", "--binary"])
                )
        remove = ["git", "-C", main_checkout, "worktree", "remove", "--force", t]
        subprocess.run(remove, capture_output=True)  # noqa: S603  # nosec B603
    subprocess.run(["git", "-C", main_checkout, "worktree", "prune"], check=False)  # noqa: S603, S607  # nosec B603 B607
    for d in dbs:
        _psql(url, f'drop database if exists "{d}" with (force)')
    print("Done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
