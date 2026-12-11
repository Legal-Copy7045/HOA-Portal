#!/usr/bin/env python3
"""The readiness run (First-pass quality 2, owner 2026-12-09): the whole suite
in CI's two shards, in CI's order, and once more in a shuffled order.

    python3 regression/run.py readiness [--seed N] [--only shards|shuffle] [--workers N]

* ``shard 0/2`` and ``shard 1/2``: ``pytest --shard K/2 -n W --dist worksteal``,
  exactly as GitHub's runners split the suite (conftest.py ``--shard``).
* ``shuffled``: the whole suite with ``--shuffle-seed SEED`` (core/tests/shuffle.py):
  packages, modules, classes and tests in an order made from the seed. The seed is
  new each run unless ``--seed`` gives one, and is printed before the run starts and
  in the summary, so a failure can be run again in the same order.

The runs follow one another (one machine, D143 "one machine, bounded"). Each uses
the workers' kept template database (core/tests/template_db.py); set
``HOA_TEST_DB_TEMPLATE=0`` to migrate from zero as GitHub's runners do. The
database is ``DATABASE_URL`` when set, else ``REGRESSION_DATABASE_URL`` with
``_ready`` added. Output: ``regression/out/logs/readiness-<run>.log``. A test that
passes in one order and fails in another is fixed at its cause; nothing here
reruns, skips or deselects a test.

Exit 0 when every run passed, 1 otherwise. Standard library only.
"""

from __future__ import annotations

import argparse
import os
import random
import re
import subprocess  # nosec B404 - fixed pytest command lines on this checkout
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
LOGS = HERE / "out" / "logs"
PY = sys.executable
SHARDS = ("0/2", "1/2")


def new_seed() -> int:
    return random.SystemRandom().randrange(1, 10**6)


def workers(value: int | None) -> int:
    if value:
        return value
    env = os.environ.get("PYTEST_WORKERS", "").strip()
    if env.isdigit() and int(env) >= 1:
        return int(env)
    cores = getattr(os, "process_cpu_count", os.cpu_count)() or 1
    return max(1, cores - 1)


def plan(only: str, seed: int, n: int) -> list[tuple[str, list[str]]]:
    """(name, pytest arguments) of each run, in order."""
    spread = ["-n", str(n), "--dist", "worksteal"] if n > 1 else []
    # -rs names every skip in the log: a skipped check is not a pass (0.90.0 lesson).
    base = ["-p", "no:cacheprovider", "-q", "-rfEs", *spread]
    runs = []
    if only in ("", "shards"):
        for shard in SHARDS:
            runs.append((f"shard {shard}", [*base, "--shard", shard]))
    if only in ("", "shuffle"):
        runs.append((f"shuffled (seed {seed})", [*base, "--shuffle-seed", str(seed)]))
    return runs


def environment() -> dict:
    env = dict(os.environ)
    env.setdefault("DJANGO_SETTINGS_MODULE", "core.settings.test")
    env.setdefault("SIM_SMOKE", "0")
    if "DATABASE_URL" not in os.environ:
        base = os.environ.get(
            "REGRESSION_DATABASE_URL", "postgres://hoa_owner:hoa_owner@localhost:5432/hoa"
        )
        env["DATABASE_URL"] = f"{base}_ready"
    return env


SUMMARY = re.compile(r"^=*\s*(.*\b(passed|failed|error|errors|skipped)\b.*?)\s*=*$")


def summary_line(text: str) -> str:
    for line in reversed(text.splitlines()):
        match = SUMMARY.match(line.strip())
        if match and " in " in line:
            return match.group(1)
    return "no pytest summary (see the log)"


def failures(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith(("FAILED ", "ERROR "))]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="run.py readiness", description=__doc__.split("\n")[0])
    parser.add_argument("--seed", type=int, help="the shuffled run's seed (default: a new one)")
    parser.add_argument("--only", choices=["shards", "shuffle"], default="")
    parser.add_argument("--workers", type=int, help="pytest-xdist workers (default: cores - 1)")
    parser.add_argument("pytest_args", nargs="*", help="extra pytest arguments (after --)")
    args = parser.parse_args(argv)
    seed = args.seed if args.seed is not None else new_seed()
    n = workers(args.workers)
    LOGS.mkdir(parents=True, exist_ok=True)
    env = environment()
    if args.only != "shards":
        print(
            f"readiness: shuffle seed {seed} (again: run.py readiness --only shuffle --seed {seed})"
        )
    results = []
    for name, pytest_args in plan(args.only, seed, n):
        log = LOGS / ("readiness-" + re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") + ".log")
        started = time.monotonic()
        print(f"readiness: {name} ...", flush=True)
        with log.open("w") as out:
            proc = subprocess.run(  # nosec B603
                [PY, "-m", "pytest", *pytest_args, *args.pytest_args],
                cwd=ROOT,
                env=env,
                stdout=out,
                stderr=subprocess.STDOUT,
                check=False,
            )
        text = log.read_text(errors="replace")
        minutes = (time.monotonic() - started) / 60
        line = f"{'PASS' if proc.returncode == 0 else 'FAIL'}  {name}: {summary_line(text)}"
        print(f"{line} ({minutes:.0f} min, {log.relative_to(ROOT)})", flush=True)
        for failed in failures(text)[:40]:
            print("      " + failed)
        results.append(proc.returncode == 0)
    if args.only != "shards":
        print(f"readiness: shuffle seed {seed}")
    print("readiness: passed" if all(results) else "readiness: FAILED")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
