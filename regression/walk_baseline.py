"""The walk's stored baseline (0.98.0, owner 2026-12-11: "yes" to the coverage audit, which
found that walk results were never kept, so a walk could not say what got worse).

    python3 regression/walk_baseline.py save      # after a whole walk: keep its results
    python3 regression/walk_baseline.py compare   # print what changed since the baseline
    python3 regression/walk_baseline.py gate      # the release gate (0.110): exit 1 on a failure
                                                  # new since the reference walk; low findings
                                                  # (how a page looks) are listed, never a stop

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
import re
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


# Low findings (0.120.2, D-WALK-LOWS, owner 2026-12-16: "when we find a low severity issue, such
# as cut-off text or non-functional issues, can we let the test pass, and build the fix into a
# future release?"). A check about how a page looks (spacing, alignment, cut-off or wrapping text,
# sizes, wording of labels and headings) never stops a release: the gate lists it, the nightly
# whole walk of main keeps it on the morning list, and the next release fixes it. What a page or
# a flow does (errors, downloads, who sees what, flows that finish) still stops it; a layout
# problem that blocks a button shows up there, as the flow that presses it. Words from the check
# names in regression/walkthrough.js and layout_rules.js RULE_CHECKS, and the flows' "flow
# layout:" checks (regression/tests/test_walk_baseline.py holds every RULE_CHECKS name low).
LOW_WORDS = (
    "has no sideways scroll",
    "nothing runs off screen or out of its box",
    "buttons and boxes do not overlap or touch",
    "buttons in a row share height and top",
    "has no large empty gap beside a short column",
    "buttons keep a gap above the next section",
    "tables compared side by side line up their columns",
    "menu items stay on one line",
    "status chips stay on one line",
    "event titles are not underlined at rest",
    "every circle is round",
    "tap targets at least",
    "menu entries are at least",
    "top bar is the Menu icon",
    "the mode switch has two visible segments",
    "no duplicate labels in the menu",
    "matches its page heading",
    "landing page has an obvious next step",
    "flow layout: ",
    "dark phone: ",
)


_RULE_CHECK = re.compile(r"\[\s*'\w+'\s*,\s*'([^']+)'\s*\]")


def rule_words(source: str | None = None) -> tuple[str, ...]:
    """The check words of every rule in regression/layout_rules.js ``RULE_CHECKS``, read
    from the file itself: a new layout rule is low the moment it is added, never by being
    copied onto a list (catch-up #336, D-WALK-LOWS). An unreadable file gives none (the
    guard test then fails, never a release)."""
    if source is None:
        try:
            source = (HERE / "layout_rules.js").read_text(encoding="utf-8")
        except OSError:
            return ()
    start = source.find("const RULE_CHECKS")
    if start < 0:
        return ()
    block = source[start : source.find("];", start)]
    return tuple(_RULE_CHECK.findall(block))


_RULES: tuple[str, ...] | None = None


def low(check: str) -> bool:
    """A finding about how a page looks: listed, never a stop (D-WALK-LOWS). Every layout
    rule (``rule_words``) and every check on ``LOW_WORDS``."""
    global _RULES
    if _RULES is None:
        _RULES = rule_words()
    return any(w in check for w in LOW_WORDS) or any(w in check for w in _RULES)


def _missing(r: dict) -> bool:
    return r["status"] == "fail" and (r["check"] == "flows ran" or r["check"].startswith("flows: "))


def _new_failing(results: list[dict], baseline: Path | None) -> set[str] | None:
    """Checks failing now that did not fail in the reference walk; None with nothing to compare."""
    diff = compare_results(results, baseline)
    if not diff:
        return None
    now_failing = {r["check"] for r in results if r["status"] == "fail"}
    return {c for c in diff["new"] if c in now_failing}


# D-TIMING (owner 2026-12-19: "a page not loading fully for a test, a timing issue isn't a reason
# to start a whole test run again"): a flow that failed from timing (the browser timed out, a
# navigation was interrupted or aborted, the page went away under it, or the retry alone failed at
# another step) does not stop the release. It is named in one warning and recorded across runs
# (regression/flaky.py record). A portal error never counts as timing: an HTTP 5xx in the detail,
# or any request error in the walk's server logs (then every flow failure stops as before).
TIMING = re.compile(
    r"TimeoutError|Timeout \d+ ?ms exceeded|timed out|interrupted by another navigation"
    r"|ERR_ABORTED|net::ERR_|Target (page, context or browser )?(has been )?closed"
    r"|Execution context was destroyed|frame was detached"
    r"|failed at a different step when retried alone",
    re.IGNORECASE,
)
REAL = re.compile(r"HTTP 5\d\d|Server Error|Traceback", re.IGNORECASE)
TIMING_TITLE = "Timing failure (not blocking)"  # regression/flaky.py TITLE
LOGS = HERE / "out" / "logs"


def server_errors(logs: Path = LOGS) -> int:
    """Request errors (HTTP 500s, logged by django.request at ERROR) in the walk's server logs."""
    count = 0
    for log in sorted(logs.glob("walk*server.log")) if logs.is_dir() else []:
        for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
            if '"logger": "django.request"' in line and '"level": "ERROR"' in line:
                count += 1
    return count


def timing(r: dict) -> bool:
    """A failed flow whose detail says it failed from timing, not from the portal."""
    detail = str(r.get("detail") or "")
    return (
        r.get("status") == "fail"
        and str(r.get("check", "")).startswith("flow: ")
        and bool(TIMING.search(detail))
        and not REAL.search(detail)
    )


def timings(results_path: Path = RESULTS, logs: Path = LOGS) -> list[str]:
    """The failing flows classed as timing (none when the server logged a request error)."""
    if server_errors(logs):
        return []
    return sorted(r["check"] for r in _results(results_path) if timing(r))


def gate(
    results_path: Path = RESULTS,
    baseline: Path | None = None,
    scoped: bool | None = None,
    logs: Path = LOGS,
) -> list[str]:
    """What stops a release: a check that does something (not a low finding) failing now and not
    failing in the reference walk, and a flow that never reported. Empty when the walk may pass.

    A pull request's scoped walk (D-WALK-NIGHTLY, owner 2026-12-15) compares with last night's
    walk of main; with nothing to compare, every failure that is not low stops it. The whole
    walk (``scoped`` False) compares with the reference the same way. Low findings never stop
    (D-WALK-LOWS); ``lows`` lists them. Flows that failed from timing never stop (D-TIMING);
    ``timings`` lists them."""
    results = _results(results_path)
    scoped = SCOPE.is_file() if scoped is None else scoped
    stops = [f"missing: {r['check']}" for r in results if _missing(r)]
    new = _new_failing(results, baseline)
    passing = set(timings(results_path, logs))
    if new is None:
        failing = {r["check"] for r in results if r["status"] == "fail"}
        return stops + sorted(
            f"fails: {c}"
            for c in failing
            if not c.startswith("flows") and not low(c) and c not in passing
        )
    return stops + [
        f"new: {c}"
        for c in sorted(new)
        if not c.startswith("flows") and not low(c) and c not in passing
    ]


def lows(results_path: Path = RESULTS, baseline: Path | None = None) -> list[str]:
    """Low findings this walk brings (new since the reference walk, or all failing ones with
    nothing to compare): listed for the next release, never a stop (D-WALK-LOWS)."""
    results = _results(results_path)
    new = _new_failing(results, baseline)
    failing = {r["check"] for r in results if r["status"] == "fail"} if new is None else new
    return sorted(c for c in failing if low(c))


RETRIED = "flow retried: "


def flaky(results_path: Path = RESULTS) -> list[str]:
    """Flows that failed once and passed when retried alone (D-WALK-LOWS): listed, fix the
    cause in the next release."""
    return sorted(r["check"] for r in _results(results_path) if r["check"].startswith(RETRIED))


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


def notice(queued: list[str]) -> None:
    """One notice on the run (GitHub Actions) naming the low findings, check names only."""
    if os.environ.get("GITHUB_ACTIONS") != "true" or not queued:
        return
    body = "%0A".join(
        c.replace("%", "%25").replace("\r", "").replace("\n", " ") for c in queued[:60]
    )
    print(f"::notice title=Low findings for the next release ({len(queued)})::{body}")


def timing_warning(checks: list[str]) -> None:
    """One warning on the run naming the flows passed as timing failures (and the flows that
    passed when retried), check names only: regression/flaky.py record keeps them across runs."""
    if os.environ.get("GITHUB_ACTIONS") != "true" or not checks:
        return
    body = "%0A".join(
        "flow: " + c.replace("%", "%25").replace("\r", "").replace("\n", " ") for c in checks[:20]
    )
    print(f"::warning title={TIMING_TITLE} ({len(checks)})::{body}")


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
        passed = timings()
        if passed:
            print(f"{len(passed)} flow(s) failed from timing: not stopping this release, retried "
                  "in the next run; a second failure goes to the catch-up list (D-TIMING)")  # fmt: skip
            for line in passed:
                print(f"  timing: {line}")
        if server_errors():
            print("the walk's server logged request errors: no flow failure counts as timing")
        retried = [c[len(RETRIED) :] for c in flaky()]
        timing_warning(sorted({c[len("flow: ") :] for c in passed} | set(retried)))
        queued = lows() + flaky()
        if queued:
            print(f"{len(queued)} low finding(s): not stopping this release, fix in the next one "
                  "(the nightly walk keeps them on the morning list)")  # fmt: skip
            for line in queued[:200]:
                print(f"  low: {line}")
            notice(queued)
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
