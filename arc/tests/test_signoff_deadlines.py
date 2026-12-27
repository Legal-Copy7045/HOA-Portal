"""Neighbor acknowledgements with a deadline (0.48.0): reminders 7 and 2
days before it (email to a neighbor with a login, a paper reminder on My
items for one without), then at the deadline the request goes to the
committee with each silent neighbor recorded as "no response after N
reminders" (neither for nor against); a late answer is still recorded and
shown to the committee; rule arc.signoff_on_no_response = wait keeps it
waiting; everyone concerned is told; all audited."""

from __future__ import annotations

import datetime

import pytest
import time_machine
from django.core import mail
from django.urls import reverse

from arc import services as arc
from arc import signoffs
from arc.models import ArcRequest, ArcState, SignoffLapse, SignoffReminder, SignoffRequest
from audit.models import AuditEvent
from community import services as community
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from documents.attachments import attach
from documents.tests.helpers import pdf

pytestmark = pytest.mark.django_db
SENT = datetime.datetime(2027, 3, 1, 15, tzinfo=datetime.UTC)
DEADLINE = datetime.date(2027, 3, 15)  # 14 days (the default)


@pytest.fixture
def w(settings, django_capture_on_commit_callbacks):
    settings.PORTAL_BASE_URL = "https://portal.example.com"
    applicant_lot, left_lot, right_lot = LotFactory(), LotFactory(), LotFactory()
    board = make_member(board=True)
    intake = make_member(roles=[Role.MANAGER])
    applicant = make_member(lots=[applicant_lot])
    neighbor = make_member(lots=[left_lot])  # right_lot has no owner with a login
    signoffs.set_neighbors(applicant_lot, left=left_lot, right=right_lot, actor=board)
    with time_machine.travel(SENT, tick=False):
        req = arc.create_request(
            lot=applicant_lot, title="Rear fence", description="4 ft aluminum", actor=applicant
        )
        attach(req, pdf("plans.pdf"), actor=applicant)
        with django_capture_on_commit_callbacks(execute=True):
            arc.ARC.apply(req, "request_acknowledgements", actor=applicant)
        # The neighbor without a login is "asked" on paper: mark it sent.
        with system_access("t"):
            SignoffRequest.objects.filter(arc_request=req, lot=right_lot).update(sent_at=SENT)
    with system_access("t"):
        left = SignoffRequest.objects.get(arc_request=req, lot=left_lot)
        right = SignoffRequest.objects.get(arc_request=req, lot=right_lot)
    return {
        "board": board,
        "intake": intake,
        "applicant": applicant,
        "neighbor": neighbor,
        "req": req,
        "left": left,
        "right": right,
    }


def _day(d):
    return time_machine.travel(datetime.datetime(d.year, d.month, d.day, 14, tzinfo=datetime.UTC))


def test_reminders_seven_and_two_days_before(w, django_capture_on_commit_callbacks):
    assert signoffs.deadline(w["req"]) == DEADLINE
    mail.outbox.clear()
    with _day(DEADLINE - datetime.timedelta(days=8)):
        assert signoffs.run_deadlines() == {"email": 0, "paper": 0, "lapsed": 0}
    with (
        _day(DEADLINE - datetime.timedelta(days=7)),
        django_capture_on_commit_callbacks(execute=True),
    ):
        assert signoffs.run_deadlines() == {"email": 1, "paper": 1, "lapsed": 0}
        assert signoffs.run_deadlines() == {"email": 0, "paper": 0, "lapsed": 0}  # once
    assert [m.to for m in mail.outbox] == [[w["neighbor"].email]]
    assert "Please respond by March 15, 2027" in mail.outbox[0].body
    with _day(DEADLINE - datetime.timedelta(days=2)):
        assert signoffs.run_deadlines()["email"] == 1
    with system_access("t"):
        assert SignoffReminder.objects.filter(signoff=w["left"]).count() == 2
        assert SignoffReminder.objects.filter(signoff=w["right"], channel="paper").count() == 2
    # The paper reminder is on the committee's My items.
    from core.my_items import items_for

    assert any("Mail a paper reminder" in i.title for i in items_for(w["intake"]))
    assert AuditEvent.objects.filter(action="arc.signoff_reminded").count() == 4


def test_at_the_deadline_the_request_moves_on_and_silence_is_no_response(
    w, client, django_capture_on_commit_callbacks
):
    for days in (7, 2):
        with _day(DEADLINE - datetime.timedelta(days=days)):
            signoffs.run_deadlines()
    signoffs.respond(
        w["left"],
        position="approved",
        signer_name="Nora Neighbor",
        channel="portal",
        actor=w["neighbor"],
    )
    mail.outbox.clear()
    with _day(DEADLINE):
        assert signoffs.run_deadlines()["lapsed"] == 0  # the deadline day itself still counts
    with (
        _day(DEADLINE + datetime.timedelta(days=1)),
        django_capture_on_commit_callbacks(execute=True),
    ):
        assert signoffs.run_deadlines()["lapsed"] == 1
    w["req"].refresh_from_db()
    assert w["req"].state == ArcState.SUBMITTED
    with system_access("t"):
        lapse = SignoffLapse.objects.get(signoff=w["right"])
        w["right"].refresh_from_db()
    assert lapse.words == "No response after 2 reminders" and w["right"].state == "no_response"
    to = [m.to[0] for m in mail.outbox]
    assert w["applicant"].email in to
    assert "recorded as 'no response'" in next(
        m.body for m in mail.outbox if m.to == [w["applicant"].email]
    )
    assert AuditEvent.objects.get(action="arc.signoffs_lapsed").metadata["no_response"] == 1
    client.force_login(w["board"])
    page = client.get(reverse("arc_detail", args=[w["req"].pk])).content.decode()
    assert "No response after 2 reminders" in page and "1 no response" in page


def test_a_late_answer_is_recorded_and_shown_to_the_committee(w, client):
    with _day(DEADLINE + datetime.timedelta(days=1)):
        signoffs.run_deadlines()
        signoffs.respond(
            w["left"],
            position="objected",
            signer_name="Nora Neighbor",
            comment="Blocks my view",
            channel="portal",
            actor=w["neighbor"],
        )
    w["left"].refresh_from_db()
    assert w["left"].state == "objected"
    event = AuditEvent.objects.filter(action="arc.signoff_answered").latest("id")
    assert event.metadata["late"] is True
    client.force_login(w["board"])
    page = client.get(reverse("arc_detail", args=[w["req"].pk])).content.decode()
    assert 'data-testid="late-answers"' in page and "Late answer" in page


def test_wait_keeps_the_request_waiting(w):
    community.set_rule(
        key="arc.signoff_on_no_response", value="wait", citation="ARC guidelines §3", actor=SYSTEM
    )
    with _day(DEADLINE + datetime.timedelta(days=5)):
        assert signoffs.run_deadlines()["lapsed"] == 0
    w["req"].refresh_from_db()
    assert w["req"].state == ArcState.NEIGHBORS
    with pytest.raises(community.CommunityError):
        community.set_rule(
            key="arc.signoff_on_no_response", value="wait", citation="", actor=SYSTEM
        )


def test_the_stage_strip_shows_the_deadline(w):
    from core import workflow

    w["req"].refresh_from_db()
    path = workflow.stages_for(w["req"])
    assert path._due(w["req"]) == DEADLINE


# --- Never once it isn't needed any more (D-STILL-NEEDED, owner 2026-12-27) --------------------

DECIDED = (ArcState.APPROVED, ArcState.APPROVED_WITH_CONDITIONS, ArcState.DENIED)


def _decided(w, state=ArcState.APPROVED):
    """Decided before the neighbors answered; the copy in ``w["req"]`` still says waiting."""
    type(w["req"]).objects.unscoped("t").filter(pk=w["req"].pk).update(state=state)


@pytest.mark.parametrize("state", DECIDED)
def test_no_reminder_once_the_request_is_decided(w, state, django_capture_on_commit_callbacks):
    _decided(w, state)
    mail.outbox.clear()
    with (
        _day(DEADLINE - datetime.timedelta(days=2)),
        django_capture_on_commit_callbacks(execute=True),
    ):
        assert signoffs.run_deadlines() == {"email": 0, "paper": 0, "lapsed": 0}
        with pytest.raises(signoffs.SignoffError, match="not reminded any more"):
            signoffs.send_signoffs(w["req"], actor=w["applicant"])  # the page was open already
    with system_access("t"):
        assert not SignoffReminder.objects.exists()
    assert not mail.outbox


def test_no_reminder_when_it_is_decided_while_the_daily_job_runs(
    w, monkeypatch, django_capture_on_commit_callbacks
):
    real = signoffs._run_deadline
    out = {"email": 0, "paper": 0, "lapsed": 0}
    mail.outbox.clear()
    with (
        _day(DEADLINE + datetime.timedelta(days=1)),
        django_capture_on_commit_callbacks(execute=True),
    ):
        monkeypatch.setattr(signoffs, "_run_deadline", lambda *a: (_decided(w), real(*a)))
        signoffs.run_deadlines()
        assert signoffs._remind(w["left"], 1, DEADLINE) == ""
        real(w["req"], DEADLINE, signoffs._reminder_offsets(), True, out)
    assert out == {"email": 0, "paper": 0, "lapsed": 0} and not mail.outbox
    with system_access("t"):
        assert not SignoffReminder.objects.exists() and not SignoffLapse.objects.exists()


def test_no_reminder_when_it_is_decided_before_the_email_leaves(
    w, django_capture_on_commit_callbacks
):
    mail.outbox.clear()
    with (
        _day(DEADLINE - datetime.timedelta(days=2)),
        django_capture_on_commit_callbacks(execute=True),
    ):
        assert signoffs._remind(w["left"], 1, DEADLINE) == "email"
        _decided(w)
    assert not mail.outbox


@pytest.mark.parametrize("decided", [True, False])
def test_the_weekly_summary_drops_a_reminder_of_a_decided_request(
    w, decided, django_capture_on_commit_callbacks
):
    from comms import notify
    from comms.models import DigestItem
    from community.models import ContactProfile

    with system_access("t"):
        ContactProfile.objects.update_or_create(
            person=w["neighbor"].person, defaults={"weekly_digest": True}
        )
    mail.outbox.clear()
    with (
        _day(DEADLINE - datetime.timedelta(days=2)),
        django_capture_on_commit_callbacks(execute=True),
    ):
        signoffs.run_deadlines()
    with system_access("t"):
        assert DigestItem.objects.filter(user=w["neighbor"]).count() == 1
    if decided:
        _decided(w)
    assert notify.send_digests() == (0 if decided else 1)
    assert len(mail.outbox) == (0 if decided else 1)
    with system_access("t"):
        assert not DigestItem.objects.exists()


def test_an_answered_neighbor_is_not_reminded(w):
    from core import reminders

    needed = reminders.ref("arc_neighbor", w["left"].pk)
    assert reminders.needed(needed)
    signoffs.respond(
        w["left"],
        position="approved",
        signer_name="Nora Neighbor",
        channel="portal",
        actor=w["neighbor"],
    )
    assert not reminders.needed(needed)


def test_a_draft_records_nobody_as_asked(w):
    """0.212.0 review: a draft's neighbors can't open it, so its first request is not used up."""
    _decided(w, ArcState.DRAFT)
    w["req"].refresh_from_db()
    with system_access("t"):
        SignoffRequest.objects.filter(pk=w["left"].pk).update(sent_at=None, last_emailed_at=None)
    with pytest.raises(signoffs.SignoffError, match="first"):
        signoffs.send_signoffs(w["req"], actor=w["applicant"])
    w["left"].refresh_from_db()
    assert w["left"].sent_at is None and w["left"].last_emailed_at is None


def test_an_email_of_an_earlier_round_is_not_needed(w):
    from core import reminders

    old = reminders.ref("arc_neighbor", w["left"].pk, w["left"].ask_round)
    assert reminders.needed(old)
    with system_access("t"):
        SignoffRequest.objects.filter(pk=w["left"].pk).update(ask_round=w["left"].ask_round + 1)
    assert not reminders.needed(old)


def test_nobody_is_recorded_as_silent_once_the_request_is_withdrawn(w):
    with system_access("t"):
        req = w["left"].arc_request
        ArcRequest.objects.filter(pk=req.pk).update(state=ArcState.WITHDRAWN)
    assert signoffs._lapse_all(req, DEADLINE) == 0
    with system_access("t"):
        assert not SignoffLapse.objects.filter(signoff__arc_request=req).exists()
