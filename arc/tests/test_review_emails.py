"""The people who decide a request hear of it before it approves itself
(D-PRACTICE-YEAR, #655 point 1). Fictional data only."""

from __future__ import annotations

import datetime

import pytest
import time_machine
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from arc import review_emails, services
from arc.models import ArcRequest, ArcState, Decision
from arc.tests import test_arc
from community import services as community
from community.models import ContactProfile, Role
from community.tests.factories import make_member
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db

w = test_arc.w
submitted = test_arc.submitted


@pytest.fixture(autouse=True)
def _sends_are_recorded(settings):
    """The portal's own mail path, which keeps the record of who had each email."""
    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"


def _to(words: str) -> list[str]:
    return sorted(a for m in mail.outbox if words in m.subject for a in m.to)


def _days_left(req, left: int) -> int:
    day = req.review_due_on - datetime.timedelta(days=left)
    at = timezone.make_aware(datetime.datetime.combine(day, datetime.time(10)))
    with time_machine.travel(at, tick=False):
        return review_emails.run_reminders()


def _second_reviewer(w):
    community.set_rule(
        key="arc.approvals_required", value="2", citation="Declaration §9.3", actor=SYSTEM
    )
    return make_member(roles=[Role.ARC_REVIEWER])


def test_the_reviewers_are_told_when_a_review_starts_once(w):
    req = submitted(w)
    mail.outbox = []
    assert review_emails.send_started(req.pk) == 1
    (message,) = mail.outbox
    assert message.to == [w["reviewer"].email]  # never the recused neighbor, nor the board
    assert message.subject == f"[Board] Your vote is needed: ARC request #{req.pk}"
    assert services.long_date(req.review_due_on) in message.body
    assert "approved without a vote" in message.body
    assert reverse("arc_detail", args=[req.pk]) in message.body
    assert "Rear fence" not in message.subject + message.body  # what it is about: behind sign-in
    assert review_emails.send_started(req.pk) == 0


@pytest.mark.parametrize("deemed", ["true", "false"])
def test_the_email_says_what_the_deadline_does(w, deemed):
    community.set_rule(
        key="arc.deemed_approval", value=deemed, citation="Declaration §9.4", actor=SYSTEM
    )
    req = submitted(w)
    mail.outbox = []
    review_emails.send_started(req.pk)
    assert ("approved without a vote" in mail.outbox[0].body) == (deemed == "true")


def test_accepting_queues_the_email_with_the_request(w, monkeypatch):
    told = []
    monkeypatch.setattr(review_emails, "tell_started", lambda req: told.append(req.pk))
    req = submitted(w)
    assert told == [req.pk]


def test_a_changed_request_back_in_review_is_told_again(w, monkeypatch):
    req = submitted(w)
    review_emails.send_started(req.pk)
    told = []
    monkeypatch.setattr(review_emails, "tell_started", lambda req: told.append(req.review_round))
    services._resume_clock(req, SYSTEM)
    assert told == [2]
    mail.outbox = []
    assert review_emails.send_started(req.pk) == 1
    assert "back in review with changes" in mail.outbox[0].body


def test_a_request_decided_meanwhile_tells_nobody(w):
    req = submitted(w)
    services.decide(req, outcome=ArcState.APPROVED, actor=w["reviewer"])
    mail.outbox = []
    assert review_emails.send_started(req.pk) == 0


def test_two_reminders_before_the_deadline_each_once(w):
    req = submitted(w)
    mail.outbox = []
    assert _days_left(req, 11) == 0
    assert _days_left(req, 10) == 1
    assert _days_left(req, 9) == 0  # the same one
    assert _days_left(req, 3) == 1
    assert _days_left(req, 2) == 0
    assert _days_left(req, -1) == 0
    assert [m.to for m in mail.outbox] == [[w["reviewer"].email]] * 2
    assert "the review ends in 10 days" in mail.outbox[0].subject
    assert "the review ends in 3 days" in mail.outbox[1].subject
    assert all("Rear fence" not in m.subject for m in mail.outbox)


def test_a_missed_day_sends_the_reminder_late(w):
    req = submitted(w)
    mail.outbox = []
    assert _days_left(req, 1) == 1 and "ends tomorrow" in mail.outbox[0].subject


def test_reminders_leave_out_who_voted_and_who_is_recused(w):
    other = _second_reviewer(w)
    req = submitted(w)
    services.decide(req, outcome=ArcState.APPROVED, actor=w["reviewer"])
    req.refresh_from_db()
    assert req.state == ArcState.IN_REVIEW
    mail.outbox = []
    assert _days_left(req, 10) == 1
    assert mail.outbox[0].to == [other.email]


def test_no_reminder_right_after_the_review_started(w):
    community.set_rule(key="arc.review_days", value="8", citation="Declaration §9.3", actor=SYSTEM)
    req = submitted(w)
    assert _days_left(req, 7) == 0
    assert _days_left(req, 6) == 1


def test_no_deadline_means_no_reminder(w):
    req = submitted(w)
    ArcRequest.objects.unscoped("t").filter(pk=req.pk).update(review_due_on=None)
    assert review_emails.run_reminders() == 0


def test_one_requests_failure_never_stops_the_next(w, monkeypatch):
    first, second = submitted(w), submitted(w)
    mailed = len(mail.outbox)
    real = review_emails._remind

    def one_fails(req, today):
        if req.pk == first.pk:
            raise RuntimeError("boom")
        return real(req, today)

    monkeypatch.setattr(review_emails, "_remind", one_fails)
    with pytest.raises(RuntimeError, match="1 review reminder"):  # the job is tried again
        _days_left(second, 10)
    assert len(mail.outbox) == mailed + 1


def test_reviewers_and_board_are_told_of_an_approval_by_the_deadline(w, monkeypatch):
    told = []
    monkeypatch.setattr(review_emails, "tell_deemed", lambda d: told.append(d.pk))
    req = submitted(w)
    day = req.review_due_on + datetime.timedelta(days=1)
    assert services.apply_deemed_approvals(day) == 1
    decision = Decision.objects.get(request=req)
    assert told == [decision.pk]
    mail.outbox = []
    assert review_emails.send_deemed(decision.pk) == 2
    assert _to("approved by the deadline") == sorted([w["reviewer"].email, w["board"].email])
    assert "without a vote" in mail.outbox[0].body and "Rear fence" not in mail.outbox[0].subject
    assert review_emails.send_deemed(decision.pk) == 0  # once each


def test_an_approval_by_a_vote_is_not_announced_as_deemed(w):
    req = submitted(w)
    decision = services.decide(req, outcome=ArcState.APPROVED, actor=w["reviewer"])
    mail.outbox = []
    assert review_emails.send_deemed(decision.pk) == 0


# --- Pages (#654 points 3 and 4) --------------------------------------------------------------


def test_only_who_may_open_the_sends_page_gets_its_link(client, w):
    from django.template.loader import render_to_string

    row = {"pk": 1, "label": "Home", "state": "pending", "sends": [{"tone": "ok", "chip": "Sent"}]}
    signoff = {"rows": [row], "counts": {}, "objections": []}

    def shown(user) -> bool:
        html = render_to_string(
            "arc/_signoffs.html",
            {"signoff": signoff, "signoff_sends_shown": True, "user": user, "obj": {"pk": 1}},
        )
        assert "Emails:" in html
        return reverse("sends") in html

    assert shown(w["board"]) and not shown(w["reviewer"])
    client.force_login(w["reviewer"])
    assert client.get(reverse("sends")).status_code == 403


@pytest.mark.parametrize("who, told", [("board", True), ("reviewer", False), ("manager", False)])
def test_only_the_board_reads_that_the_inbox_is_not_set_up(client, w, monkeypatch, who, told):
    from arc import paper_views

    monkeypatch.setattr(paper_views, "_inbox_address", lambda: "")
    client.force_login(w[who])
    response = client.get(reverse("arc_paper_application"))
    assert response.status_code == 200
    page = response.content.decode()
    assert ("association inbox is not set up" in page) == told
    assert ("The form says how to return it." in page) == (not told)


def _digest(user):
    with system_access("t"):
        ContactProfile.objects.update_or_create(
            person=user.person, defaults={"board_email_mode": "daily"}
        )


def test_who_chose_a_digest_gets_the_start_there_and_the_last_reminder_at_once(w):
    from comms.models import BoardDigestItem

    _digest(w["reviewer"])
    req = submitted(w)
    mail.outbox = []
    assert review_emails.send_started(req.pk) == 0
    assert _days_left(req, 10) == _days_left(req, 9) == 0
    assert BoardDigestItem.objects.filter(user=w["reviewer"]).count() == 1
    assert _days_left(req, 3) == 1 and mail.outbox[0].to == [w["reviewer"].email]


def test_a_review_for_a_board_meeting_says_so(w):
    from arc.models import ArcRequest, VoteStage

    req = submitted(w)
    with system_access("t"):
        ArcRequest.objects.filter(pk=req.pk).update(
            referred_stage=VoteStage.REVIEW, referred_at=timezone.now()
        )
    mail.outbox = []
    review_emails.send_started(req.pk)
    assert mail.outbox and all("voted on at a board meeting" in m.body for m in mail.outbox)
    assert not any("request and vote" in m.body for m in mail.outbox)


def test_a_recused_board_member_reads_nothing_of_these_on_the_sends_page(w):
    """Review: the key "12.1.10" names request 12 to the recusal check too."""
    from django.apps import apps

    from comms import sends, testmail

    req = submitted(w)
    for area, pk in (
        (review_emails.STARTED_ABOUT, f"{req.pk}.1"),
        ("arc_review_due", f"{req.pk}.1.10"),
    ):
        assert sends._send_matter(area, pk, testmail.ABOUT_ITEMS, apps) == req


def test_a_decided_or_voted_review_is_not_reminded_about(w):
    """D-STILL-NEEDED: the digest and the message hold ask again."""
    from core import reminders

    req = submitted(w)
    needed = reminders.ref("arc_review", f"{req.pk}.{req.review_round or 1}")
    assert reminders.needed(needed, w["reviewer"]) and not reminders.needed(needed, w["owner"])
    assert not reminders.needed(reminders.ref("arc_review", f"{req.pk}.7"))  # another round
    assert not reminders.about_done(f"arc_review_due:{req.pk}.{req.review_round or 1}.3")
    ArcRequest.objects.unscoped("t").filter(pk=req.pk).update(state=ArcState.APPROVED)
    mail.outbox = []
    assert not reminders.needed(needed)
    assert reminders.about_done(f"arc_review_due:{req.pk}.{req.review_round or 1}.3")
    assert review_emails._remind(req, req.review_due_on) == 0 and not mail.outbox  # a stale copy
