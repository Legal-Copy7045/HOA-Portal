"""D-FAILED-WORK: everything the portal does by itself says what its failure means and how it
recovers. A new background job, page run, server task or health check without an entry in
``core/failed_work_kinds.py`` fails here."""

import pytest
from django.urls import reverse

from core import background, failed_work, health, job_health
from core.failed_work_kinds import (
    AGAIN,
    CHECKS,
    CHECKS_LEFT_OUT,
    JOBS,
    MODES,
    NEXT,
    PAGE,
    RUNS,
    SAME_CHECK,
    SERVER_EFFECTS,
    THE_PAGE,
)
from core.models import HostTask


def _tasks() -> dict[str, str]:
    from procrastinate.contrib.django import app

    app.perform_import_paths()
    return {
        job_health.short_name(name): name
        for name in app.tasks
        if not name.startswith(("procrastinate.", "builtin"))
    }


def test_every_background_job_says_how_it_recovers():
    ours = set(_tasks())
    assert ours - set(JOBS) == set(), "add these jobs to core/failed_work_kinds.py JOBS"
    assert set(JOBS) - ours == set(), "these jobs are gone: take them out of JOBS"


def test_every_background_job_has_a_name_people_know():
    assert set(JOBS) - set(job_health.WORDS) == set(), "add these to core/job_health.py WORDS"


def test_every_kind_of_page_work_is_listed():
    background._load()
    ours = {kind for kind in background.KINDS if not kind.startswith("test.")}  # other tests'
    assert ours == set(RUNS)


def test_page_work_that_can_not_go_on_is_not_run_again():
    background._load()
    for name, work in RUNS.items():
        assert work.mode != AGAIN or background.KINDS[name].resumable, name


def test_page_work_that_writes_to_owners_waits_for_the_day():
    assert RUNS["comms.owner_communication"].people and RUNS["ledger.opening_statements"].people


def test_every_health_check_is_the_boards_or_has_a_reason():
    keys = {key for key, _label, _fn in health.CHECKS}
    named = {SAME_CHECK.get(name, name) for name in CHECKS}
    assert keys == named | set(CHECKS_LEFT_OUT) and set(SAME_CHECK) <= set(CHECKS)
    assert not set(CHECKS) & set(CHECKS_LEFT_OUT)


def test_the_server_tasks_named_exist():
    assert set(SERVER_EFFECTS) <= set(HostTask.Kind.values)
    for kind in HostTask.Kind.values:
        assert failed_work.server_work(kind).effect


ALL = [
    *((f"job {n}", w) for n, w in JOBS.items()),
    *((f"run {n}", w) for n, w in RUNS.items()),
    *((f"check {n}", c[2]) for n, c in CHECKS.items()),
    *((f"server {n}", failed_work.server_work(n)) for n in (*SERVER_EFFECTS, "install_update")),
]


def test_every_entry_is_complete():
    for name, work in ALL:
        assert work.mode in MODES, name
        assert work.effect.endswith(".") and len(work.effect) < 200, name
        assert bool(work.do) == (work.mode == PAGE or work.asks), (
            f"{name}: only a person's step has words"
        )
        if work.mode == PAGE:
            assert work.page, f"{name}: say where a person does it"
        if work.page:
            assert reverse(work.page), name
        for words in (work.effect, work.do):
            assert "\N{EM DASH}" not in words and "counsel" not in words, name


def test_a_covered_job_names_a_scheduled_job_that_is_reported_itself():
    crons = failed_work._crons()
    for name, work in JOBS.items():
        if work.covered and work.covered != THE_PAGE:
            other = JOBS[work.covered]
            assert work.covered in crons and not other.covered, name
        if work.mode == NEXT and not work.covered:
            assert name in crons, f"{name} has no next run"


@pytest.mark.parametrize(
    "name",
    ["email_committee_announcement", "send_urgent_sms", "email_presidents_letter", "notify_board"],
)
def test_what_people_could_get_twice_is_never_run_again(name):
    assert JOBS[name].mode != AGAIN
