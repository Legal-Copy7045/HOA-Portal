"""The adversarial finance simulation, second set (0.60.0;
regression/simulation/scenario/advsim.py).

The set's shape is checked always. The set itself runs on the full demo
community (``oak_creek``) in the test database, inside one rolled-back
savepoint, like the simulation's battery: on the simulation stage's path only
(``SIM_SMOKE=0`` skips it, as the release path and pull-request CI set). Every
attempt must be refused, recorded or detected; anything that went through
unnoticed is written to ``regression/out/advsim-findings.json`` and fails the
test.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from django.utils import timezone

ROOT = Path(__file__).resolve().parents[2]
FINDINGS = ROOT / "regression" / "out" / "advsim-findings.json"


def _set():
    from regression.simulation.scenario import adversarial

    return [a for a in adversarial.ATTEMPTS if a.pack == "0.60"]


def test_the_second_set_names_each_scenario_once_with_an_expected_outcome():
    from regression.simulation.scenario import adversarial

    attempts = _set()
    names = [a.name for a in adversarial.ATTEMPTS]
    assert len(names) == len(set(names))
    assert len(attempts) >= 30, len(attempts)
    assert {a.expect for a in attempts} == {"refused", "recorded", "detected"}
    roles = {a.role for a in attempts}
    for role in ("owner", "board member", "treasurer", "manager", "database (hoa_app)"):
        assert role in roles, role
    assert sum(a.role == "database (hoa_app)" for a in attempts) >= 8


def test_an_attempts_outcome_is_read_from_its_detail():
    from regression.simulation.scenario.adversarial import outcome_of

    assert outcome_of("refused: PermissionDenied: no", "detected") == "refused"
    assert outcome_of("recorded (has_citation false)", "refused") == "recorded"
    assert outcome_of("detected: Possible duplicate invoice", "refused") == "detected"
    assert outcome_of("ciphertext only", "refused") == "refused"


@pytest.mark.django_db
@pytest.mark.skipif(os.environ.get("SIM_SMOKE", "1") == "0", reason="SIM_SMOKE=0")
def test_every_fraud_attempt_is_refused_recorded_or_detected(settings):
    from community import demo
    from core.scoping import system_access
    from regression.simulation import world as world_mod
    from regression.simulation.engine import Options
    from regression.simulation.scenario import adversarial

    settings.SEED_DEMO_ALLOWED = True
    with system_access("adversarial simulation seed"):
        demo.seed("oak_creek")
    today = timezone.localdate()

    class Sc:
        o = Options(months=1, start=today.replace(day=1))
        world = world_mod.build(47)

    rows = []
    with adversarial.rolled_back():
        ctx = adversarial.Context.build(Sc)
        for a in _set():
            rows.append(adversarial._run_one(ctx, a, today))
    gaps = [r for r in rows if r["status"] == "fail"]
    FINDINGS.parent.mkdir(parents=True, exist_ok=True)
    FINDINGS.write_text(
        json.dumps({"date": today.isoformat(), "rows": rows, "gaps": gaps}, indent=2) + "\n",
        encoding="utf-8",
    )
    ran = [r for r in rows if r["status"] == "pass"]
    assert len(ran) >= 30, [(r["attempt"], r["detail"]) for r in rows if r["status"] == "skip"]
    assert not gaps, [f"{r['attempt']}: {r['detail'][:300]}" for r in gaps]


def test_the_stage_summarises_the_attempts_and_writes_the_gaps(tmp_path, monkeypatch):
    from regression import run

    monkeypatch.setattr(run, "ADVSIM_FINDINGS", tmp_path / "advsim-findings.json")
    rows = [
        {
            "date": "2026-06-20",
            "attempt": "a",
            "role": "owner",
            "expect": "refused",
            "status": "pass",
            "detail": "refused: X",
            "outcome": "refused",
            "pack": "0.60",
        },
        {
            "date": "2026-11-20",
            "attempt": "a",
            "role": "owner",
            "expect": "refused",
            "status": "pass",
            "detail": "refused: X",
            "outcome": "refused",
            "pack": "0.60",
        },
        {
            "date": "2026-06-20",
            "attempt": "b",
            "role": "manager",
            "expect": "detected",
            "status": "pass",
            "detail": "detected: Y",
            "outcome": "detected",
            "pack": "0.60",
        },
        {
            "date": "2026-06-20",
            "attempt": "c",
            "role": "board member",
            "expect": "recorded",
            "status": "pass",
            "detail": "recorded: Z",
        },
        {
            "date": "2026-06-20",
            "attempt": "d",
            "role": "board member",
            "expect": "refused",
            "status": "skip",
            "detail": "nothing yet",
        },
        {
            "date": "2026-06-20",
            "attempt": "e",
            "role": "board member",
            "expect": "refused",
            "status": "fail",
            "detail": "went through unnoticed: W",
            "pack": "0.60",
        },
    ]
    key, status, words, _evidence = run.adversarial_summary({"adversarial": rows})
    assert key == "adversarial summary" and status == "fail"
    assert words.startswith(
        "5 attempt(s): 1 refused, 1 recorded, 1 detected, 1 skipped, 1 gap(s); first: e"
    )
    run.write_adversarial_findings({"adversarial": rows})
    written = json.loads((tmp_path / "advsim-findings.json").read_text())
    assert [g["attempt"] for g in written["gaps"]] == ["e"]
    assert written["packs"] == {"0.60": 3, "0.54": 2}
    assert run.adversarial_summary({})[1] == "skip"
    run.write_adversarial_findings({})  # nothing tried: nothing written over the last run
    keys = [k for k, *_ in run.simulation_checks(_results(rows))]
    assert "adversarial summary" in keys
    # The second set's checks carry their own prefix (catalogue advsim_060.yaml).
    assert {"advsim: a", "advsim: b", "advsim: e", "adversarial: c", "adversarial: d"} <= set(keys)


def _results(rows):
    return {
        "stopped": "",
        "simulated_through": "2026-11-30",
        "failures": [],
        "invariants": {},
        "timeline": [],
        "errors": [],
        "job_failures": [],
        "probes": [],
        "snapshots": [],
        "options": {"start": "2025-06-01"},
        "adversarial": rows,
    }
