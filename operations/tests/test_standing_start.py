"""Automations that are on from the start (D-SIMPLER-AUTO, owner 2026-12-25)."""

from __future__ import annotations

import dataclasses

import pytest
from django.core import mail
from django.urls import reverse

from audit.models import AuditEvent
from community.tests.factories import make_member
from core import security_level
from operations import standing, standing_start
from operations.standing_models import StandingApproval, StandingHow

pytestmark = pytest.mark.django_db

START = {
    "bills_enter",
    "bills_pay",
    "vendor_reminders",
    "meeting_prep",
    "learned_rules",
    "routine_answers",
    "next_budget",
    "restore_test",
    "one_journal",
    "one_chargeback",
    "one_letter",
    "standard_plans",
}


@pytest.fixture
def ready(monkeypatch):
    """Everything that starts can work."""
    for kind in START:
        monkeypatch.setitem(
            standing.SPECS, kind, dataclasses.replace(standing.SPECS[kind], not_ready="")
        )


def test_only_what_spends_nothing_and_leaves_the_arc_to_people_starts():
    assert {s.kind for s in standing.SPECS.values() if s.start} == START
    for spec in (standing.SPECS[k] for k in START):
        assert not spec.expense_line and not spec.per_vendor, spec.kind
        assert all(x.default is not None for x in spec.limits if x.required), spec.kind
    assert not standing.SPECS["arc_check_in"].start  # "keep arcs with the human"


def test_they_turn_on_once_with_one_email(ready, django_capture_on_commit_callbacks):
    board = [make_member(board=True), make_member(board=True)]
    with django_capture_on_commit_callbacks(execute=True):
        assert set(standing_start.run()) == START
    sent = [m for m in mail.outbox if "12 automations were turned on" in m.subject]
    assert sorted(a for m in sent for a in m.to) == sorted(u.email for u in board)
    assert "Prepare board meetings" in sent[0].body and "turn any of it off" in sent[0].body
    on = standing.in_force("one_journal")
    assert on.from_start and on.people == set() and on.limits["each_cents"] == 100_00
    assert AuditEvent.objects.filter(action="standing.step").count() == len(START)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        assert standing_start.run() == []
    assert not mail.outbox


def test_one_that_cant_work_yet_waits_and_the_page_says_so(ready, client, monkeypatch):
    board = make_member(board=True)
    spec = dataclasses.replace(
        standing.SPECS["bills_pay"], not_ready="operations.tests.test_standing_start.missing"
    )
    monkeypatch.setitem(standing.SPECS, "bills_pay", spec)
    assert set(standing_start.run()) == START - {"bills_pay"}
    client.force_login(board)
    page = client.get(reverse("automations")).content.decode()
    assert "It turns on by itself once this is done." in page and "On from the start" in page
    monkeypatch.setitem(standing.SPECS, "bills_pay", dataclasses.replace(spec, not_ready=""))
    assert standing_start.run() == ["bills_pay"]


def missing() -> str:
    return "Turn on Bank feeds first."


def test_nothing_starts_before_there_is_a_board(ready):
    make_member()
    assert standing_start.run() == []
    assert not StandingApproval.objects.exists()


def test_what_the_board_set_declined_or_turned_off_is_left_alone(ready):
    one, two = make_member(board=True), make_member(board=True)
    declined = standing.propose("next_budget", limits={"days_before": 90}, actor=one)
    standing.stop(declined.pk, actor=two)
    waiting = standing.propose("meeting_prep", limits={"days_ahead": 10}, actor=one)
    assert set(standing_start.run()) == START - {"next_budget", "meeting_prep"}
    assert standing.in_force("next_budget") is None
    standing.approve(waiting.pk, actor=two)
    standing.stop(standing.in_force("routine_answers").approval.pk, actor=one)
    assert standing_start.run() == []
    assert standing.in_force("routine_answers") is None


def test_the_board_changes_one_that_started(ready):
    one, two = make_member(board=True), make_member(board=True)
    standing_start.run()
    with pytest.raises(standing.StandingError, match="Nothing was changed"):
        standing.propose(
            "one_journal", limits={"each_cents": 100_00, "total_cents": 300_00}, actor=one
        )
    # Lower counts at once; higher needs another board member.
    standing.propose("one_journal", limits={"each_cents": 50_00, "total_cents": 300_00}, actor=one)
    now = standing.in_force("one_journal")
    assert now.limits["each_cents"] == 50_00 and now.from_start and now.lowered_by == one
    row = standing.propose(
        "one_journal", limits={"each_cents": 200_00, "total_cents": 300_00}, actor=one
    )
    assert standing.in_force("one_journal").limits["each_cents"] == 50_00
    standing.approve(row.pk, actor=two)
    now = standing.in_force("one_journal")
    assert now.limits["each_cents"] == 200_00 and now.how == StandingHow.SECOND
    assert now.people == {one, two}


def test_the_board_is_emailed_when_one_goes_off_or_on(ready, django_capture_on_commit_callbacks):
    """#702: every switch, never a changed limit."""
    one, two = make_member(board=True), make_member(board=True)
    standing_start.run()
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        standing.stop(standing.in_force("one_letter").approval.pk, actor=one)
    assert {m.subject.split("] ")[-1] for m in mail.outbox} == {"An automation was turned off"}
    assert "One board member for a board letter" in mail.outbox[0].body
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        row = standing.propose("one_letter", actor=one)
    assert not [m for m in mail.outbox if "turned on" in m.subject]
    with django_capture_on_commit_callbacks(execute=True):
        standing.approve(row.pk, actor=two)
    assert [m for m in mail.outbox if m.subject.endswith("An automation was turned on")]
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        standing.propose(
            "one_journal", limits={"each_cents": 50_00, "total_cents": 300_00}, actor=one
        )
    assert not mail.outbox


def test_the_hourly_job_turns_them_on(ready):
    from operations.tasks import automations_start

    make_member(board=True)
    assert automations_start(timestamp=0) == len(START)


def test_at_high_a_second_approver_is_never_spared_unasked(ready):
    make_member(board=True)
    security_level.set_initial(security_level.HIGH)
    small = {k for k in START if standing.SPECS[k].rule == standing.ONE_APPROVER_RULE}
    assert len(small) == 4 and set(standing_start.run()) == START - small
    assert not standing_start.waits(standing.SPECS["one_journal"])
