"""Guard (B083, coordinator 2026-12-07): the persona suite keeps up with the
catalogue. Every ``regression/catalogue/*.yaml`` file is mapped to a
persona-suite function (``matrix.FUNCTIONS``) or listed in
``catalogue_map.yaml`` with a reviewed reason; the frozen baseline of
role-facing files not yet walked never grows. No database needed."""

from pathlib import Path

import yaml

from regression.scenarios import matrix

HERE = Path(__file__).resolve().parent
CATALOGUE = HERE.parent / "catalogue"
MAP = yaml.safe_load((HERE / "catalogue_map.yaml").read_text(encoding="utf-8"))
# The baseline when the suite was built (B083). Lower it as files get mapped; never raise it.
BASELINE_MAX = 33
REASONS = {"tooling", "layout_or_wording", "server_or_deployment", "person_only"}


def _files() -> set[str]:
    return {p.name for p in CATALOGUE.glob("*.yaml")}


def _mapped() -> set[str]:
    return {c for f in matrix.FUNCTIONS for c in f.catalogue}


def test_every_catalogue_file_has_a_persona_scenario_or_a_reviewed_reason():
    listed = set(MAP["not_persona"]) | set(MAP["baseline_b083"])
    missing = sorted(_files() - _mapped() - listed)
    assert missing == [], (
        "These catalogue files have no persona scenario: map each to a function in "
        "regression/scenarios/matrix.py (with a scenario that walks it), or, if no role "
        f"does anything differently, list it under not_persona in catalogue_map.yaml: {missing}"
    )


def test_the_functions_name_real_catalogue_files():
    assert sorted(_mapped() - _files()) == []


def test_the_baseline_never_grows_and_holds_only_unmapped_files():
    baseline = set(MAP["baseline_b083"])
    assert len(baseline) <= BASELINE_MAX, "add a scenario instead of growing the baseline"
    assert sorted(baseline & _mapped()) == [], "mapped now: remove these from baseline_b083"
    assert sorted(baseline - _files()) == []


def test_every_not_persona_entry_gives_a_known_reason():
    assert set(MAP["not_persona"].values()) <= REASONS
    assert sorted(set(MAP["not_persona"]) & _mapped()) == []


# --- Every persona decided for every function (matrix.DECISIONS) ------------------------------


def test_every_function_has_a_decision_for_every_persona():
    from regression.scenarios.personas import KEYS

    missing = sorted(set(matrix.BY_KEY) - set(matrix.DECISIONS))
    assert missing == [], f"add a matrix.DECISIONS entry for: {missing}"
    assert sorted(set(matrix.DECISIONS) - set(matrix.BY_KEY)) == []
    for key in matrix.BY_KEY:
        decided = matrix.decision(key)
        assert set(decided) == set(KEYS), key
        assert all(decided.values()), key


def test_refused_personas_are_walked_and_not_applicable_ones_give_a_reason():
    for key, d in matrix.DECISIONS.items():
        f = matrix.BY_KEY[key]
        assert set(d.refused) <= set(f.who), (
            f"{key}: refused but not walked: {set(d.refused) - set(f.who)}"
        )
        not_walked = [p for p in matrix.KEYS if p not in f.who]
        if not_walked:
            assert d.na.strip(), f"{key}: {len(not_walked)} personas are n/a without a reason"


def test_mutated_permissions_exist_and_equivalents_give_reasons():
    from core import policy

    for key, d in matrix.DECISIONS.items():
        unknown = [a for a in d.permissions if a not in policy.PERMISSIONS]
        assert unknown == [], f"{key}: unknown permissions {unknown}"
        for label, reason in d.equivalent:
            assert label and reason.strip(), key
