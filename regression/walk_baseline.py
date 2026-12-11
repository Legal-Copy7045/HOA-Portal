"""The walk's stored baseline (0.98.0, owner 2026-12-11: "yes" to the coverage audit, which
found that walk results were never kept, so a walk could not say what got worse).

    python3 regression/walk_baseline.py save      # after a whole walk: keep its results
    python3 regression/walk_baseline.py compare   # print what changed since the baseline

``save`` reads the walkthrough stage's results (``regression/out/walkthrough-checks.json``)
and writes ``regression/baselines/walk.json``: the version, commit and date, the count of
checks by status, and every check that did not pass (its stable ID, name and status; never
the detail, which can carry page text). Save only after a whole walk (every role, every
flow), and commit the file with the release it describes.

``compare`` lists the checks that pass in the baseline and do not pass now ("new"), and the
other way round ("fixed"). The walkthrough stage runs it at its end and records one check,
``baseline: no new failures``: a warning (never a failure) when there are new ones, since a
subset walk (``WALK_ROLES``, ``WALK_FLOWS_ONLY``) or another machine can differ."""

from __future__ import annotations

import json
import subprocess  # nosec B404 - git only, fixed arguments
import sys
from datetime import UTC, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "out" / "walkthrough-checks.json"
BASELINE = HERE / "baselines" / "walk.json"
NOT_RUN = "not produced by this run"
OWN_CHECK = "baseline: "  # the comparison's own check is never part of a baseline


def _kept(r: dict) -> bool:
    return r.get("detail") != NOT_RUN and not str(r.get("check", "")).startswith(OWN_CHECK)


def _results(path: Path = RESULTS) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return [r for r in data.get("results", []) if _kept(r)]


def summary(results: list[dict]) -> dict:
    counts: dict[str, int] = {}
    for r in results:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    not_passing = sorted(
        (
            {"id": r["id"], "check": r["check"], "status": r["status"]}
            for r in results
            if r["status"] != "pass"
        ),
        key=lambda r: r["id"],
    )
    return {"counts": dict(sorted(counts.items())), "not_passing": not_passing}


def _git(*args: str) -> str:
    out = subprocess.run(  # nosec B603 B607
        ["git", *args], cwd=HERE.parent, capture_output=True, text=True, check=False
    )
    return out.stdout.strip()


def save(results_path: Path = RESULTS, baseline: Path | None = None) -> dict:
    baseline = baseline or BASELINE
    data = {
        "version": (HERE.parent / "VERSION").read_text(encoding="utf-8").strip(),
        "commit": _git("rev-parse", "--short=9", "HEAD"),
        "date": datetime.now(UTC).strftime("%Y-%m-%d %H:%M"),
        **summary(_results(results_path)),
    }
    baseline.parent.mkdir(parents=True, exist_ok=True)
    baseline.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
    return data


def compare(results_path: Path = RESULTS, baseline: Path | None = None) -> dict:
    """{"since": version, "new": [...], "fixed": [...]} (each a check name), or {} when there
    is no baseline or no results."""
    if not results_path.is_file():
        return {}
    return compare_results(_results(results_path), baseline)


ORDER = ("pass", "skip", "warn", "fail")  # better to worse


def _rank(status: str) -> int:
    return ORDER.index(status) if status in ORDER else len(ORDER) - 1


def compare_results(results: list[dict], baseline: Path | None = None) -> dict:
    """The same, for results in memory (the walkthrough stage's own, before it writes them).
    Checks the stage did not produce are left out."""
    baseline = baseline or BASELINE
    if not baseline.is_file():
        return {}
    base = json.loads(baseline.read_text(encoding="utf-8"))
    results = [r for r in results if r.get("check") and _kept(r)]
    was = {r["check"]: r.get("status", "fail") for r in base.get("not_passing", [])}
    ran = {r["check"] for r in results}
    now = {r["check"]: r["status"] for r in results if r["status"] != "pass"}
    # A check that got worse is new too: a stored skip or warning that now fails
    # (0.98.0 review BUG-004). Ranked pass < skip < warn < fail.
    worse = {c for c, st in now.items() if c not in was or _rank(st) > _rank(was[c])}
    return {
        "since": base.get("version", "?"),
        "new": sorted(worse),
        # Only checks this walk ran can be called fixed (a subset walk skips the rest).
        "fixed": sorted((set(was) & ran) - set(now)),
    }


def main(argv: list[str]) -> int:
    if argv[:1] == ["save"]:
        data = save()
        print(f"saved {BASELINE.relative_to(HERE.parent)}: {data['counts']}")
        return 0
    if argv[:1] == ["compare"]:
        diff = compare()
        if not diff:
            print("no baseline or no walk results to compare")
            return 0
        print(f"since {diff['since']}: {len(diff['new'])} new, {len(diff['fixed'])} fixed")
        for name in diff["new"]:
            print(f"  new: {name}")
        for name in diff["fixed"]:
            print(f"  fixed: {name}")
        return 0
    print(__doc__.split("\n\n", 2)[1])
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
