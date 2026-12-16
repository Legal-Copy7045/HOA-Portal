"""The walk's stored baseline (0.98.0, owner 2026-12-11: "yes" to the coverage audit, which
found that walk results were never kept, so a walk could not say what got worse).

    python3 regression/walk_baseline.py save      # after a whole walk: keep its results
    python3 regression/walk_baseline.py compare   # print what changed since the baseline
    python3 regression/walk_baseline.py gate      # the release gate (0.110): exit 1 on a layout
                                                  # failure or any failure new since the baseline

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
import os
import subprocess  # nosec B404 - git only, fixed arguments
import sys
from datetime import UTC, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "out" / "walkthrough-checks.json"
BASELINE = HERE / "baselines" / "walk.json"
# A pull request's walk plan (regression/walk_scope.py, D-WALK-NIGHTLY): present when the walk
# covered only what the pull request changes.
SCOPE = HERE / "out" / "walk-scope.json"


def reference() -> Path:
    """What a walk is compared with: last night's whole walk of main on this machine
    (WALK_REFERENCE, kept by .github/scripts/nightly_walk.py keep, D-WALK-NIGHTLY) when there
    is one, else the stored baseline."""
    night = os.environ.get("WALK_REFERENCE", "").strip()
    if night and Path(night).is_file():
        return Path(night)
    return BASELINE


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
    baseline = baseline or reference()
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


# The layout checks the release never tolerates (0.110, owner 2026-12-14: fail the release on
# spacing, alignment, button rows, overflow and full-width bands). Words from the check names in
# regression/walkthrough.js and layout_rules.js RULE_CHECKS, and the flows' "flow layout:" checks.
LAYOUT_WORDS = (
    "has no sideways scroll",
    "nothing runs off screen or out of its box",
    "buttons and boxes do not overlap or touch",
    "buttons in a row share height and top",
    "has no large empty gap beside a short column",
    "buttons keep a gap above the next section",
    "tables compared side by side line up their columns",
    "menu items stay on one line",
    "status chips stay on one line",
    "no word is broken letter by letter in a squeezed column",
    "fields side by side line up their boxes",
    "no tinted strip runs to one edge of its box only",
    "shows no program names",
    "offers each button once",
    "rows of buttons wrap into tidy lines",
    "labels in one form go one way",
    "headings keep a gap under the box above",
    "no table column is squeezed into a tall strip",
    "every icon draws",
    "buttons side by side keep a gap",
    "an opening section shows its + or arrow",
    "flow layout: ",
)


def gate(
    results_path: Path = RESULTS, baseline: Path | None = None, scoped: bool | None = None
) -> list[str]:
    """What stops a release (0.110): every failing layout check, and every check that passes in
    the baseline and fails now. Empty when the walk may pass.

    A pull request's scoped walk (D-WALK-NIGHTLY, owner 2026-12-15) stops only on what it
    brings: a check that fails now and did not fail in last night's walk of main (layout or
    not), and a flow that never reported. What already failed last night is the morning list's,
    not the release's (see ``already``)."""
    results = _results(results_path)
    scoped = SCOPE.is_file() if scoped is None else scoped
    if scoped:
        diff = compare_results(results, baseline)
        now_failing = {r["check"] for r in results if r["status"] == "fail"}
        stops = [
            f"missing: {r['check']}"
            for r in results
            if r["status"] == "fail"
            and (r["check"] == "flows ran" or r["check"].startswith("flows: "))
        ]
        if not diff:  # nothing to compare with: every failure is the release's
            return stops + sorted(f"fails: {c}" for c in now_failing if not c.startswith("flows"))
        return stops + [
            f"new: {c}" for c in diff["new"] if c in now_failing and not c.startswith("flows")
        ]
    stops = [
        f"layout: {r['check']}"
        for r in results
        if r["status"] == "fail" and any(w in r["check"] for w in LAYOUT_WORDS)
    ]
    # A flow planned and never reported, or no flows at all, always stops (0.110 review BUG-001).
    stops += [
        f"missing: {r['check']}"
        for r in results
        if r["status"] == "fail" and (r["check"] == "flows ran" or r["check"].startswith("flows: "))
    ]
    diff = compare_results(results, baseline)
    now_failing = {r["check"] for r in results if r["status"] == "fail"}
    stops += [
        f"new: {c}"
        for c in diff.get("new", [])
        if c in now_failing
        and not any(w in c for w in LAYOUT_WORDS)
        and not (c == "flows ran" or c.startswith("flows: "))
    ]
    return stops


def already(results_path: Path = RESULTS, baseline: Path | None = None) -> list[str]:
    """Checks failing now that already failed in the reference walk (a scoped walk lets
    these through: they are on the morning list)."""
    results = _results(results_path)
    base = baseline or reference()
    if not base.is_file():
        return []
    was = {r["check"] for r in json.loads(base.read_text(encoding="utf-8")).get("not_passing", [])
           if r.get("status") == "fail"}  # fmt: skip
    return sorted(r["check"] for r in results if r["status"] == "fail" and r["check"] in was)


def main(argv: list[str]) -> int:
    if argv[:1] == ["gate"]:
        stops = gate()
        for line in stops[:2000]:
            print(f"  {line}")
        if SCOPE.is_file():
            old = already()
            print(f"compared with {reference().name}; {len(old)} failing check(s) already "
                  "failed on main last night (the morning list's, not this release's)")  # fmt: skip
            for line in old[:40]:
                print(f"  already: {line}")
        print(f"walk gate: {len(stops)} problem(s)" if stops else "walk gate: clear")
        return 1 if stops else 0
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
