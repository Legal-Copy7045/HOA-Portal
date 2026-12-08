"""Guard (owner 2026-12-08, "no quick and dirty"): every persona scenario meets
the quality bar in quality.py. No database needed."""

from regression.scenarios import quality

GOOD = """
import pytest

@pytest.mark.scenario("x")
def test_allowed(world, as_, effects):
    response = as_("p").get("/")
    assert response.status_code == 200
    assert "Persona" in response.content.decode()

@pytest.mark.scenario("x")
def test_refused(world, as_, effects):
    assert as_("p").get("/").status_code in (403, 404)
    assert effects.nothing_changed(), effects.changes()

@pytest.mark.scenario("x")
@pytest.mark.quality_exempt("the page is only a redirect, checked by its own unit test")
def test_exempt(world, as_):
    assert as_("p").get("/").status_code == 302
"""

BAD = """
import pytest

@pytest.mark.scenario("x")
def test_status_only(world, as_):
    status = as_("p").get("/").status_code
    assert status == 200

@pytest.mark.scenario("x")
def test_refusal_without_state(world, as_):
    with pytest.raises(PermissionDenied):
        do()
    assert "Persona" not in page

@pytest.mark.scenario("x")
@pytest.mark.quality_exempt()
def test_exempt_without_reason(world, as_):
    assert as_("p").get("/").status_code == 302
"""


def test_the_checker_passes_good_scenarios_and_flags_weak_ones():
    assert quality.check_source(GOOD) == []
    problems = {p.test: p.rule for p in quality.check_source(BAD)}
    assert "status code" in problems["test_status_only"]
    assert "nothing changed" in problems["test_refusal_without_state"]
    assert "reason" in problems["test_exempt_without_reason"]


def test_every_persona_scenario_meets_the_quality_bar():
    problems = quality.check()
    assert problems == [], "\n".join(str(p) for p in problems)
