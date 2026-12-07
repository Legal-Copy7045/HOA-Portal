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
BASELINE_MAX = 100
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
