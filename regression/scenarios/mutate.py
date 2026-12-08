"""The persona suite's mutation check (owner, 2026-12-08: "repeatable, robust,
no quick and dirty"): does each scenario really check the rule it names?

For every permission a function exercises (``matrix.DECISIONS[...].permissions``)
two mutants are made, each run against that function's scenarios only
(``SCENARIO_FUNCTION``):

* **grant**: the first persona the matrix says is refused, has a login and
  lacks the permission (``personas.GROUPS``) is given it;
* **revoke**: the first persona the matrix says is allowed, has a login and
  holds the permission loses it.

Then four side-effect mutants (``mutants.SIDE_EFFECTS``: no audit, no mail,
own-matter refusals off, scoping off) each run against the whole suite; the
report shows which functions' scenarios caught each.

A mutant is *killed* when at least one scenario fails, *survived* when all
pass. A survivor listed in ``matrix.DECISIONS[...].equivalent`` with a reason
is *equivalent* (unkillable by design, e.g. a tenant given ``vote.cast`` still
has no home to vote for). Score = killed / (mutants - equivalent).

    python3 -m regression.scenarios.mutate                 # everything
    python3 -m regression.scenarios.mutate --function vote.ballots --no-side-effects
    python3 -m regression.scenarios.mutate --list          # the plan only

Each run uses its own test database (``<DATABASE_URL name>_mut<N>``, reused
between runs: the first migrates), ``--jobs`` at a time (default 3). Output:
``regression/out/mutation-report.json`` and ``.md``, and one summary line.
Not part of the normal pytest run.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import queue
import subprocess  # nosec B404 - fixed command lists only
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
OUT = HERE.parent / "out"
PY = str(ROOT / ".venv" / "bin" / "python") if (ROOT / ".venv").exists() else sys.executable
RUN_SECONDS = 3 * 3600  # the owner's floor for any test run's limit


@dataclass
class Mutant:
    label: str
    spec: dict
    function: str  # "" for a whole-suite side-effect mutant
    status: str = "planned"  # killed | survived | equivalent | error | skipped
    detail: str = ""
    seconds: float = 0.0
    caught_by: list[str] = field(default_factory=list)  # side effects: functions that went red


def plan(functions: list[str] | None = None, side_effects: bool = True) -> list[Mutant]:
    from core import policy
    from regression.scenarios import matrix, mutants
    from regression.scenarios.personas import BY_KEY, GROUPS

    def holds(persona: str, action: str) -> bool:
        return bool(GROUPS.get(persona, frozenset()) & policy.PERMISSIONS[action])

    out: list[Mutant] = []
    for key, d in matrix.DECISIONS.items():
        if functions and key not in functions:
            continue
        f = matrix.BY_KEY[key]
        logins = [p for p in dict.fromkeys(f.who) if BY_KEY[p].login and p != "unenrolled"]
        refused = [p for p in logins if p in d.refused]
        allowed = [p for p in logins if p not in d.refused]
        chosen = {t[1] for t in d.targets}  # an action with targets uses only those
        for kind, action, persona in d.targets:
            out.append(
                Mutant(
                    f"{kind}:{action}:{persona}",
                    {"kind": kind, "action": action, "persona": persona},
                    key,
                )
            )
        for action in d.permissions:
            # Grant: the refused persona closest to those allowed (most role groups in
            # common with the allowed holders), so the permission is what stands between.
            holders = set().union(*(GROUPS[p] for p in allowed if holds(p, action)))
            lacking = [p for p in refused if not holds(p, action)]
            lacking.sort(key=lambda p: -len(GROUPS[p] & holders))
            if action not in chosen and lacking:
                out.append(
                    Mutant(
                        f"grant:{action}:{lacking[0]}",
                        {"kind": "grant", "action": action, "persona": lacking[0]},
                        key,
                    )
                )
            target = next((p for p in allowed if holds(p, action)), None)
            if action not in chosen and target:
                out.append(
                    Mutant(
                        f"revoke:{action}:{target}",
                        {"kind": "revoke", "action": action, "persona": target},
                        key,
                    )
                )
    if side_effects and not functions:
        out += [Mutant(kind, {"kind": kind}, "") for kind in mutants.SIDE_EFFECTS]
    return out


def _database(base: str, slot: int) -> str:
    head, _, name = base.rpartition("/")
    return f"{head}/{name}_mut{slot}"


def _pytest(mutant: Mutant, database: str, workers: int) -> tuple[int, str, Path]:
    results = Path(tempfile.mkdtemp(prefix="mutant-"))
    env = {
        **os.environ,
        "DATABASE_URL": database,
        "DJANGO_SETTINGS_MODULE": "core.settings.test",
        "SCENARIO_RESULTS_DIR": str(results),
    }
    env.pop("PERSONA_OUTPUTS", None)
    if mutant.spec:
        env["PERSONA_MUTANT"] = json.dumps(mutant.spec)
    if mutant.function:
        env["SCENARIO_FUNCTION"] = mutant.function
    cmd = [PY, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", "--reuse-db"]
    if workers > 1:
        cmd += ["-n", str(workers)]
        cmd.remove("-x")
    cmd.append(str(HERE))
    proc = subprocess.run(  # nosec B603 - fixed command list
        cmd, cwd=ROOT, env=env, capture_output=True, text=True, timeout=RUN_SECONDS
    )
    return proc.returncode, (proc.stdout + proc.stderr)[-3000:], results


def _failed_functions(results: Path) -> list[str]:
    names = set()
    for file in results.glob("results-*.json"):
        for row in json.loads(file.read_text(encoding="utf-8")):
            if row["status"] == "fail":
                names.add(row["function"])
    return sorted(names)


def run(mutants: list[Mutant], *, jobs: int, base: str) -> None:
    from regression.scenarios import matrix

    slots: queue.Queue[int] = queue.Queue()
    for n in range(jobs):
        slots.put(n)

    def one(m: Mutant) -> None:
        slot = slots.get()
        started = time.time()
        try:
            whole_suite = not m.function
            code, text, results = _pytest(m, _database(base, slot), 3 if whole_suite else 1)
            if code == 0:
                equivalent = dict(matrix.DECISIONS[m.function].equivalent) if m.function else {}
                if m.label in equivalent:
                    m.status, m.detail = "equivalent", equivalent[m.label]
                else:
                    m.status = "survived"
            elif code == 1:
                m.status = "killed"
                m.caught_by = _failed_functions(results)
                m.detail = next(
                    (line for line in text.splitlines() if line.startswith("FAILED")), ""
                )[:300]
            elif code == 5:
                m.status, m.detail = "skipped", "no scenario selected"
            else:
                m.status, m.detail = "error", text.splitlines()[-1][:300] if text else str(code)
        finally:
            m.seconds = round(time.time() - started, 1)
            slots.put(slot)
        print(
            f"  {m.status:10} {m.label} ({m.function or 'whole suite'}, {m.seconds}s)", flush=True
        )

    # The whole-suite side-effect runs need three workers each: run them one at a time first.
    whole = [m for m in mutants if not m.function]
    for m in whole:
        one(m)
    with concurrent.futures.ThreadPoolExecutor(jobs) as pool:
        list(pool.map(one, [m for m in mutants if m.function]))


def score(mutants: list[Mutant]) -> dict:
    counts = {
        s: sum(1 for m in mutants if m.status == s)
        for s in ("killed", "survived", "equivalent", "error", "skipped")
    }
    judged = counts["killed"] + counts["survived"]
    counts["total"] = len(mutants)
    counts["score"] = round(100 * counts["killed"] / judged, 1) if judged else 0.0
    return counts


# Where each side-effect mutant cuts in (file, the line that starts with this text).
SIDE_WHERE = {
    "no_audit": ("audit/services.py", "def record_event("),
    # Django's EmailMessage.send is not in this repository: the mutant's own line.
    "no_mail": ("regression/scenarios/mutants.py", '    if kind == "no_mail":'),
    "no_own_matter": ("core/conflicts.py", "def own_matter("),
    "no_scoping": ("core/scoping.py", "    def for_user("),
}
SIDE_CHANGED = {
    "no_audit": "record_event writes nothing",
    "no_mail": "EmailMessage.send sends nothing",
    "no_own_matter": "own-matter refusals (own_matter, refuse) never refuse",
    "no_scoping": "scoped querysets ignore scope for any login with a role",
}


def _line_of(rel: str, start: str) -> int:
    path = ROOT / rel
    try:
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if line.startswith(start) or line.lstrip().startswith(start.lstrip()):
                return n
    except OSError:
        pass
    return 0


def where(m: Mutant) -> str:
    """file:line of what the mutant changes: the permission's line in the map
    (core/policy.py PERMISSIONS) or the function a side-effect mutant replaces."""
    kind = m.spec.get("kind")
    if kind in ("grant", "revoke"):
        rel, start = "core/policy.py", f'    "{m.spec["action"]}":'
    else:
        rel, start = SIDE_WHERE.get(kind, ("regression/scenarios/mutants.py", "def apply("))
    n = _line_of(rel, start)
    return f"{rel}:{n}" if n else rel


def changed(m: Mutant) -> str:
    kind = m.spec.get("kind")
    if kind == "grant":
        return f"{m.spec['persona']} given {m.spec['action']}"
    if kind == "revoke":
        return f"{m.spec['persona']} loses {m.spec['action']}"
    return SIDE_CHANGED.get(kind, kind or "")


def by_function(mutants: list[Mutant]) -> dict[str, dict]:
    out: dict[str, list[Mutant]] = {}
    for m in mutants:
        out.setdefault(m.function or "whole suite (side effects)", []).append(m)
    return {k: score(v) for k, v in sorted(out.items())}


def summary(mutants: list[Mutant]) -> str:
    """The job summary: overall score, the score per function, the survivors
    with where and what was changed."""
    totals = score(mutants)
    lines = [
        "## Persona suite: mutation check",
        "",
        f"**Score {totals['score']}%**: {totals['killed']} killed, {totals['survived']} survived, "
        f"{totals['equivalent']} equivalent (reviewed), {totals['error']} errors, of "
        f"{totals['total']} mutants.",
        "",
        "| Function | Score | Killed | Survived | Equivalent | Errors |",
        "|---|---|---|---|---|---|",
    ]
    for key, t in by_function(mutants).items():
        lines.append(
            f"| `{key}` | {t['score']}% | {t['killed']} | {t['survived']} | {t['equivalent']} "
            f"| {t['error']} |"
        )
    bad = [m for m in mutants if m.status in ("survived", "error")]
    lines += ["", "### Surviving mutants" if bad else "No mutant survived.", ""]
    if bad:
        lines += [
            "| Status | Function | Where | What was changed | Mutant |",
            "|---|---|---|---|---|",
        ]
        for m in sorted(bad, key=lambda m: (m.status, m.function, m.label)):
            lines.append(
                f"| {m.status} | `{m.function or 'whole suite'}` | `{where(m)}` | {changed(m)} "
                f"| `{m.label}` |"
            )
    return "\n".join(lines) + "\n"


def report(mutants: list[Mutant], path: Path = OUT) -> str:
    totals = score(mutants)
    path.mkdir(parents=True, exist_ok=True)
    (path / "mutation-report.json").write_text(
        json.dumps(
            {
                "totals": totals,
                "functions": by_function(mutants),
                "mutants": [
                    {**asdict(m), "where": where(m), "changed": changed(m)} for m in mutants
                ],
            },
            indent=1,
        ),
        encoding="utf-8",
    )
    lines = [
        "# Persona suite: mutation check",
        "",
        f"Score {totals['score']}%: {totals['killed']} killed, {totals['survived']} survived, "
        f"{totals['equivalent']} equivalent (reviewed), {totals['error']} errors, "
        f"{totals['skipped']} skipped, of {totals['total']} mutants.",
        "",
        "| Status | Mutant | Function | Detail |",
        "|---|---|---|---|",
    ]
    order = {"survived": 0, "error": 1, "equivalent": 2, "skipped": 3, "killed": 4}
    for m in sorted(mutants, key=lambda m: (order.get(m.status, 5), m.function, m.label)):
        detail = m.detail
        if not m.function and m.status == "killed":
            detail = f"caught by {len(m.caught_by)} functions: {', '.join(m.caught_by)}"
        lines.append(f"| {m.status} | `{m.label}` | {m.function or 'whole suite'} | {detail} |")
    (path / "mutation-report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (path / "mutation-summary.md").write_text(summary(mutants), encoding="utf-8")
    return (
        f"mutation: {totals['total']} mutants, {totals['killed']} killed, "
        f"{totals['survived']} survived, {totals['equivalent']} equivalent; score {totals['score']}%"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--function", action="append", help="only this function (repeatable)")
    parser.add_argument(
        "--functions", default="", help="comma-separated functions (the workflow's input)"
    )
    parser.add_argument("--no-side-effects", action="store_true")
    parser.add_argument("--list", action="store_true", help="print the plan and stop")
    parser.add_argument("--jobs", type=int, default=3)
    args = parser.parse_args(argv)
    sys.path.insert(0, str(ROOT))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "core.settings.test")
    wanted = list(args.function or []) + [
        f.strip() for f in (args.functions or "").split(",") if f.strip()
    ]
    if wanted:
        from regression.scenarios import matrix

        unknown = sorted(set(wanted) - set(matrix.BY_KEY))
        if unknown:
            print(f"mutation: unknown functions {unknown} (see regression/scenarios/matrix.py)")
            return 2
    mutants = plan(wanted or None, side_effects=not args.no_side_effects)
    if args.list:
        for m in mutants:
            print(f"{m.function or 'whole suite':32} {m.label}")
        print(f"{len(mutants)} mutants")
        return 0
    base = os.environ.get("DATABASE_URL", "postgres://hoa_owner:hoa_owner@localhost:5432/hoa")
    print(f"mutation: {len(mutants)} mutants, {args.jobs} at a time", flush=True)
    run(mutants, jobs=max(1, args.jobs), base=base)
    line = report(mutants)
    print(line)
    return 1 if score(mutants)["survived"] or score(mutants)["error"] else 0


if __name__ == "__main__":
    sys.exit(main())
