#!/usr/bin/env python3
"""Clean up after a release on the development machine (owner, 2026-12-03).

Builders and integration runs leave git worktrees beside the main checkout and Postgres
databases behind them (test_hoa_*_gw0, hoa_b067_*, ...). Left to grow, they fill the disk
and make Postgres take minutes to recover after a container restart. Run this once the
release tag is confirmed, and before starting the next release's builders:

    python3 scripts/dev_cleanup.py            # show what would go
    python3 scripts/dev_cleanup.py --apply    # remove it

It keeps the main checkout, the worktree it runs from, any worktree changed in the last
half hour, any worktree or database whose name contains a --keep word, and every database
that does not look like a test or builder one (--also names another to drop; the portal's
own database is never dropped). A worktree with uncommitted changes is saved first as a
binary-safe patch in ~/old-worktree-patches/ (named so two folders never overwrite each
other). Branches stay in git, and commits on no branch or tag get one (kept/...), so no
commit is lost. Development only: it refuses any database that is not on this machine.
"""

from __future__ import annotations

import argparse
import os
import pathlib
import re
import subprocess  # nosec B404
import sys
from urllib.parse import parse_qsl, unquote, urlparse

ALWAYS_KEEP_DBS = {"postgres", "template0", "template1", "hoa"}
# Only plain names are ever dropped, so a name can never carry SQL (EXP-001, 0.67.0).
PLAIN_NAME = re.compile(r"^[a-z0-9_]+$")
# Databases the tests and the builders make: test_..., hoa_b067_..., hoa5. Anything
# else may be an application's own and is left alone.
DISPOSABLE = re.compile(r"^(test_[a-z0-9_]+|hoa_b[0-9]{2,4}(_[a-z0-9_]+)?|hoa_?[0-9]+)$")
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", ""}
# scheme://user:password@host:port/name?options, any other sign in a part percent-encoded (#606).
PLAIN_ADDRESS = re.compile(
    r"postgres(?:ql)?://(?:[^\s/?#@\[\]\\:]+(?::[^\s/?#@\[\]\\:]*)?@)?"
    r"(?:[A-Za-z0-9.-]*|\[[0-9A-Fa-f:.]+\])(?::[0-9]+)?(?:/[^\s/?#\\]*)?(?:\?[^\s#\\]*)?"
)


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


def databases_to_drop(
    names: list[str],
    keep: list[str],
    *,
    also: tuple[str, ...] = (),
    in_use: frozenset[str] = frozenset(),
) -> list[str]:
    """The disposable databases, and those named in ``also``, except the server's own, the
    portal's configured one and those holding a keep word."""
    return [
        n
        for n in names
        if (DISPOSABLE.match(n) or n in also)
        and PLAIN_NAME.match(n)
        and n not in ALWAYS_KEEP_DBS
        and n not in in_use
        and not any(k and k in n for k in keep)
    ]


def configured_databases(folders: list[str], env: dict[str, str]) -> frozenset[str]:
    """The portal's own database as the environment or a checkout's .env names it."""
    found = {env.get("HOA_DB_NAME", ""), urlparse(env.get("DATABASE_URL", "")).path.lstrip("/")}
    for folder in folders:
        path = pathlib.Path(folder) / ".env"
        if not path.is_file():
            continue
        for line in path.read_text(errors="replace").splitlines():
            m = re.match(r"\s*(?:export\s+)?(HOA_DB_NAME|DATABASE_URL)\s*=\s*(.*)", line)
            if m:
                value = m.group(2).split(" #")[0].strip().strip("\"'")
                found.add(
                    value if m.group(1) == "HOA_DB_NAME" else urlparse(value).path.lstrip("/")
                )
    return frozenset(found - {""})


def is_local(url: str) -> bool:
    """True only when libpq would really connect to this machine. ``hostaddr`` in the query
    wins over the host, a query ``host`` too, and a service file can name any server."""
    if not PLAIN_ADDRESS.fullmatch(url):  # Python and libpq may read a malformed one differently
        return False
    parts = urlparse(url)
    if parts.scheme not in ("postgres", "postgresql") or parts.netloc.count("@") > 1:
        return False
    if "," in unquote(parts.netloc):  # libpq tries several hosts in turn
        return False
    if (parts.hostname or "") not in LOCAL_HOSTS:
        return False
    return not {k for k, _ in parse_qsl(parts.query, keep_blank_values=True)} & {
        "host",
        "hostaddr",
        "service",
        "servicefile",
    }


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


def _heads(here: str) -> dict[str, str]:
    """Worktree -> its commit, for those on no branch; also one whose folder is gone."""
    heads, tree, head = {}, "", ""
    for line in _run(["git", "-C", here, "worktree", "list", "--porcelain"]).splitlines():
        key, _, value = line.partition(" ")
        if key == "worktree":
            tree = value
        elif key == "HEAD":
            head = value
        elif key == "detached":
            heads[tree] = head
    return heads


def _psql(url: str, sql: str) -> str:
    # These variables would name another server behind the checked address.
    redirects = ("PGHOST", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE")
    if not urlparse(url).hostname and any(os.environ.get(name) for name in redirects):
        # Without them it would mean another server here than the one they name (#622).
        raise SystemExit("Refusing: name the database server in CLEANUP_DATABASE_URL.")
    env = {k: v for k, v in os.environ.items() if k not in redirects}
    return _run(["psql", url, "-Atc", sql], env=env)


def keep_detached_commits(main: str, tree: str, stamp: str) -> str:
    """Name a branch kept/... for a worktree whose commits no branch or tag holds (its folder
    may be gone already); the branch, or nothing when there was no need."""
    head = _heads(main).get(tree)
    if not head or not head.strip("0"):
        return ""
    if _run(["git", "-C", main, "for-each-ref", "--contains", head]).strip():
        return ""
    branch = "kept/" + patch_name(tree, stamp).removesuffix(".patch").replace(" ", "-")
    _run(["git", "-C", main, "branch", branch, head])
    return branch


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--apply", action="store_true", help="remove; without it, only list")
    ap.add_argument("--keep", action="append", default=[], help="keep names containing this")
    ap.add_argument("--also", action="append", default=[], help="also drop this database")
    ap.add_argument("--here", default=str(pathlib.Path(__file__).resolve().parents[1]))
    args = ap.parse_args()

    url = os.environ.get(
        "CLEANUP_DATABASE_URL", "postgres://hoa_owner:hoa_owner@localhost:5432/postgres"
    )
    if not is_local(url):
        print("Refusing: the database is not on this machine.", file=sys.stderr)
        return 2

    all_trees = _worktrees(args.here)
    main_checkout = all_trees[0]
    trees = worktrees_to_remove(all_trees, args.here, args.keep)
    try:
        dbs = databases_to_drop(
            _psql(url, "select datname from pg_database").split(),
            args.keep,
            also=tuple(args.also),
            in_use=configured_databases([main_checkout, args.here], dict(os.environ)),
        )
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
    unsaved = False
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
        try:
            kept = keep_detached_commits(main_checkout, t, stamp)
        except subprocess.CalledProcessError:
            print("  kept (its commits could not be saved)", t)
            unsaved = True
            continue
        if kept:
            print("  commits saved as branch", kept)
        remove = ["git", "-C", main_checkout, "worktree", "remove", "--force", t]
        subprocess.run(remove, capture_output=True)  # noqa: S603  # nosec B603
    # The prune forgets every worktree whose folder is gone, the ones --keep names too.
    for t in all_trees[1:]:
        if t in trees or pathlib.Path(t).exists():
            continue
        try:
            kept = keep_detached_commits(main_checkout, t, stamp)
        except subprocess.CalledProcessError:
            print("  kept (its commits could not be saved)", t)
            unsaved = True
            continue
        if kept:
            print("  commits saved as branch", kept)
    if not unsaved:  # pruning would forget a gone folder's commits
        subprocess.run(["git", "-C", main_checkout, "worktree", "prune"], check=False)  # noqa: S603, S607  # nosec B603 B607
    for d in dbs:
        _psql(url, f'drop database if exists "{d}" with (force)')
    print("Done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
