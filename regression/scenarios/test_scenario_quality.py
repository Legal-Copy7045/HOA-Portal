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


def test_every_scenario_module_runs_in_savepoints():
    """0.86.0: the persona world is shared by every scenario module a worker
    runs in a row (package scope), so a module whose tests ran outside
    pytest-django's savepoint could leave changes for the next module. Every
    module is marked django_db but these guards, which use no database and no
    persona fixture."""
    import re
    from pathlib import Path

    no_database = {"test_catalogue_guard.py", "test_scenario_quality.py", "test_variants_guard.py"}
    uses_persona = re.compile(
        r"^def test_\w+\([^)]*\b(world|as_|effects|variant|approve_communication|run_tasks)\b",
        re.M,
    )
    # 0.86.0 release review (B8): a test that commits (a transactional database,
    # a live server) leaves its rows behind for the next module too.
    committing = re.compile(
        r"django_db\([^)]*transaction\s*=\s*True|\btransactional_db\b|\blive_server\b"
        r"|\bdjango_db_serialized_rollback\b|TransactionTestCase|LiveServerTestCase"
    )
    unmarked, guards_using_fixtures, commits = [], [], []
    for path in sorted(Path(__file__).resolve().parent.glob("test_*.py")):
        text = path.read_text(encoding="utf-8")
        if path.name in no_database:
            if path.name != Path(__file__).name and uses_persona.search(text):
                guards_using_fixtures.append(path.name)
        elif "django_db" not in text:
            unmarked.append(path.name)
        if path.name != Path(__file__).name and committing.search(text):
            commits.append(path.name)
    assert unmarked == [] and guards_using_fixtures == [] and commits == [], (
        unmarked,
        guards_using_fixtures,
        commits,
    )


def test_the_savepoint_guard_catches_tests_that_commit():
    """The patterns the guard above refuses (B8)."""
    import re

    committing = re.compile(
        r"django_db\([^)]*transaction\s*=\s*True|\btransactional_db\b|\blive_server\b"
        r"|\bdjango_db_serialized_rollback\b|TransactionTestCase|LiveServerTestCase"
    )
    for text in (
        "pytestmark = pytest.mark.django_db(transaction=True)",
        "def test_x(transactional_db, world):",
        "def test_y(live_server):",
        "class T(TransactionTestCase):",
    ):
        assert committing.search(text), text
    assert not committing.search("pytestmark = pytest.mark.django_db")
