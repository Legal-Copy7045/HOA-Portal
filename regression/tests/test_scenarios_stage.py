"""The persona suite's stage and coverage report (B083). No database needed."""

from __future__ import annotations

import json

from regression import run
from regression.scenarios import matrix, personas


def test_the_scenarios_stage_is_a_default_stage_but_not_in_check():
    assert run.PREFIX["scenarios"] == "SCN"
    assert "scenarios" in run.DEFAULT_STAGES and "scenarios" in run.PARALLEL
    assert run.STAGES["scenarios"] is run.stage_scenarios
    assert run.chosen_stages(["--stage", "scenarios"]) == ["scenarios"]


def test_the_unit_stage_leaves_the_scenarios_to_their_own_stage():
    assert not [p for p in run._test_files() if "scenarios" in p.parts]


def test_scenario_check_names_are_stable():
    assert (
        run.scenario_key("test_x[treasurer]", "test_finance.py")
        == "scenarios: finance::test_x[treasurer]"
    )


def test_every_function_names_known_personas_and_unique_keys():
    keys = [f.key for f in matrix.FUNCTIONS]
    assert len(keys) == len(set(keys))
    for f in matrix.FUNCTIONS:
        assert set(f.who) <= set(personas.KEYS), f.key
        assert f.who, f.key


def test_the_coverage_report_marks_pass_fail_and_gaps(tmp_path):
    f = matrix.FUNCTIONS[0]
    first, second = f.who[0], f.who[1]
    rows = [
        {"function": f.key, "persona": first, "test": "t1", "status": "pass", "detail": ""},
        {"function": f.key, "persona": second, "test": "t2", "status": "fail", "detail": "x"},
        {"function": "no.such", "persona": first, "test": "t3", "status": "pass", "detail": ""},
    ]
    (tmp_path / "results-gw0.json").write_text(json.dumps(rows))
    cov = matrix.coverage(matrix.load_results(tmp_path))
    cells = cov["functions"][f.key]["personas"]
    assert cells[first]["status"] == "pass"
    assert cells[second]["status"] == "fail"
    assert cov["unknown_functions"] == ["no.such"]
    assert matrix.FUNCTIONS[-1].key in cov["uncovered_functions"]
    text = matrix.markdown(cov)
    assert "| `" + f.key in text and "FAIL" in text
