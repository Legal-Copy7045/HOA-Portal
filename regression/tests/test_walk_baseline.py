"""The walk's stored baseline (0.98.0, regression/walk_baseline.py): what a save keeps, what a
comparison reports, and the walkthrough stage's warning check."""

from __future__ import annotations

import json

from regression import run, walk_baseline


def _results(*rows):
    return [
        {"id": f"WALK-{n:04d}", "check": c, "status": s, "detail": d}
        for n, (c, s, d) in enumerate(rows, 1)
    ]


def _write(tmp_path, rows):
    path = tmp_path / "walkthrough-checks.json"
    path.write_text(json.dumps({"stage": "walkthrough", "results": rows}), encoding="utf-8")
    return path


def test_a_save_keeps_counts_and_only_what_did_not_pass_without_details(tmp_path):
    rows = _results(
        ("flow: Lot map", "pass", ""),
        ("dark phone: owner /directory/ color contrast", "warn", "Page text for a person"),
        ("flow: Autopay", "fail", "step 2 (owner2): page text"),
        ("old check", "skip", walk_baseline.NOT_RUN),
        ("baseline: no new failures", "skip", "no stored baseline"),
    )
    baseline = tmp_path / "walk.json"
    data = walk_baseline.save(_write(tmp_path, rows), baseline)
    assert sorted(data["counts"].items()) == [("fail", 1), ("pass", 1), ("warn", 1)]
    assert [r["check"] for r in data["not_passing"]] == [
        "dark phone: owner /directory/ color contrast",
        "flow: Autopay",
    ]
    stored = baseline.read_text(encoding="utf-8")
    assert "page text" not in stored.lower() and "detail" not in stored
    assert json.loads(stored)["version"]


def test_compare_names_new_and_fixed_checks_only_among_those_run(tmp_path):
    baseline = tmp_path / "walk.json"
    walk_baseline.save(
        _write(tmp_path, _results(("a", "fail", ""), ("b", "pass", ""), ("c", "warn", ""))),
        baseline,
    )
    now = _results(("a", "pass", ""), ("b", "fail", ""))  # "c" not walked this time
    diff = walk_baseline.compare_results(now, baseline)
    assert diff["new"] == ["b"] and diff["fixed"] == ["a"]


def test_a_stored_warning_that_now_fails_is_new(tmp_path):
    """0.98.0 review BUG-004: a check that got worse counts as new; one that stayed
    a warning, or got better, does not."""
    baseline = tmp_path / "walk.json"
    walk_baseline.save(
        _write(tmp_path, _results(("c", "warn", ""), ("d", "warn", ""), ("e", "fail", ""))),
        baseline,
    )
    now = _results(("c", "fail", ""), ("d", "warn", ""), ("e", "warn", ""))
    diff = walk_baseline.compare_results(now, baseline)
    assert diff["new"] == ["c"] and diff["fixed"] == []


def test_no_baseline_means_no_comparison(tmp_path):
    assert walk_baseline.compare_results(_results(("a", "fail", "")), tmp_path / "none") == {}


def test_the_stage_warns_never_fails_on_new_failures(tmp_path, monkeypatch):
    baseline = tmp_path / "walk.json"
    walk_baseline.save(_write(tmp_path, _results(("a", "pass", ""))), baseline)
    monkeypatch.setattr(run.walk_baseline, "BASELINE", baseline)  # run.py imports it bare
    st = run.Stage.__new__(run.Stage)
    st.results = _results(("a", "fail", ""))
    added = []
    st.add = lambda check, status, detail="", evidence="": added.append((check, status))
    run.baseline_check(st)
    assert added == [("baseline: no new failures", "warn")]


def test_the_gate_stops_on_any_layout_failure_and_on_new_other_failures(tmp_path):
    """0.110 (D-WALK-GATE): a layout failure always stops the release, old or new; any other
    check stops it only when it passed in the baseline and fails now."""
    before = _results(
        ("desktop: board /arc/ buttons keep a gap above the next section", "fail", ""),
        ("flow: Autopay", "fail", ""),
        ("flow: Lot map", "pass", ""),
    )
    baseline = tmp_path / "walk.json"
    walk_baseline.save(_write(tmp_path, before), baseline)
    now = _results(
        ("desktop: board /arc/ buttons keep a gap above the next section", "fail", ""),
        ("phone: owner /account/ every icon draws", "fail", ""),
        ("flow: Autopay", "fail", ""),
        ("flow: Lot map", "fail", ""),
        ("flow layout: Lot map", "fail", ""),
        ("flow: Statute", "pass", ""),
    )
    stops = walk_baseline.gate(_write(tmp_path, now), baseline, scoped=False)
    assert sorted(stops) == [
        "layout: desktop: board /arc/ buttons keep a gap above the next section",
        "layout: flow layout: Lot map",
        "layout: phone: owner /account/ every icon draws",
        "new: flow: Lot map",
    ]


def test_the_gate_is_clear_on_a_clean_walk(tmp_path):
    rows = _results(
        ("flow: Lot map", "pass", ""), ("desktop: owner / every icon draws", "pass", "")
    )
    baseline = tmp_path / "walk.json"
    walk_baseline.save(_write(tmp_path, rows), baseline)
    assert walk_baseline.gate(_write(tmp_path, rows), baseline, scoped=False) == []


def test_the_gate_stops_when_a_planned_flow_never_reported(tmp_path):
    """0.110 review BUG-001: a crashed flow lane must not let the walk pass."""
    rows = _results(("flow: Lot map", "pass", ""), ("flows: owner_vote ran", "fail", "no result"))
    baseline = tmp_path / "walk.json"
    walk_baseline.save(_write(tmp_path, rows), baseline)
    assert walk_baseline.gate(_write(tmp_path, rows), baseline, scoped=False) == [
        "missing: flows: owner_vote ran"
    ]
