"""Owner, 0.60.0: "emails need to ensure they carry enough information".
Each rewritten email names the item, the outcome, what to do and the link
(docs/emails.md), and keeps the privacy rules: no private agenda
title, no thread message text, nothing to a reader who cannot open the item.
Fictional data only."""

from __future__ import annotations

import datetime
from types import SimpleNamespace

import pytest
from django.conf import settings
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from community.tests.factories import LotFactory, make_member
from governance import agenda

pytestmark = pytest.mark.django_db
DASH = chr(0x2013)  # the en dash between the counts


@pytest.fixture
def board():
    lots = [LotFactory(street_address=f"{n} Heron Way") for n in (1, 2, 3)]
    return [make_member(board=True, lots=[lot]) for lot in lots]


def _link(name, *args):
    return settings.PORTAL_BASE_URL + reverse(name, args=args)


# --- Board agenda (the owner's example) ------------------------------------------------------


def test_consent_sent_and_closed_name_the_item_outcome_and_link(
    board, django_capture_on_commit_callbacks
):
    item = agenda.add_item(title="Repave the pond path", needs_decision=True, actor=board[0])
    with django_capture_on_commit_callbacks(execute=True):
        decision = agenda.send(
            item, path="consent", motion_text="Repave it in May.", actor=board[0]
        )
    sent = [m for m in mail.outbox if "approve or object" in m.subject]
    assert sent and all("Repave the pond path" in m.subject for m in sent)
    assert all("Repave it in May." in m.body and "What to do:" in m.body for m in sent)
    assert all(_link("agenda_item", item.pk) in m.body for m in sent)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        for p in board:
            agenda.sign(decision, approve=True, fresh=True, actor=p)
    (closed,) = {m.subject: m for m in mail.outbox if "approved" in m.subject}.values()
    assert closed.subject == f"[Board] Board agenda: “Repave the pond path” approved 3{DASH}0"
    assert f"The written consent on “Repave the pond path” closed: approved 3{DASH}0." in (
        closed.body
    )
    assert "Votes: 3 approved, 0 objected" in closed.body
    assert "Resolution" in closed.body and "What to do: Nothing to do." in closed.body
    assert _link("agenda_item", item.pk) in closed.body
    assert "has closed" not in closed.body  # the old one-liner is gone


def test_a_lapsed_consent_says_where_it_went(board, django_capture_on_commit_callbacks):
    item = agenda.add_item(title="Buy a new mower", needs_decision=True, actor=board[0])
    decision = agenda.send(item, path="consent", actor=board[0])
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        agenda.sign(decision, approve=False, fresh=True, actor=board[1])
    m = next(m for m in mail.outbox if "lapsed" in m.subject)
    assert f"“Buy a new mower” lapsed after an objection (0{DASH}1)" in m.subject
    assert "What to do:" in m.body and _link("agenda_item", item.pk) in m.body


def test_private_items_are_named_by_number_only(board, django_capture_on_commit_callbacks):
    item = agenda.add_item(
        title="Quokka matter at 9 Heron Way",
        private=True,
        private_topic="collections",
        needs_decision=True,
        actor=board[0],
    )
    with django_capture_on_commit_callbacks(execute=True):
        decision = agenda.send(item, path="consent", motion_text="Refer Quokka.", actor=board[0])
        for p in board:
            agenda.sign(decision, approve=True, fresh=True, actor=p)
    assert mail.outbox
    for m in mail.outbox:
        assert "Quokka" not in m.subject + m.body
        assert f"private item #{item.pk}" in m.subject
    assert any(f"approved 3{DASH}0" in m.subject and "EX-" in m.body for m in mail.outbox)


def test_offline_comment_names_who_and_until(board, django_capture_on_commit_callbacks):
    item = agenda.add_item(title="Pool hours", needs_decision=True, actor=board[0])
    with django_capture_on_commit_callbacks(execute=True):
        agenda.start_offline(item, actor=board[0])
    until = item.offline_until
    subjects = [m.subject for m in mail.outbox]
    assert any("“Pool hours” is discussed offline until" in s for s in subjects)
    assert str(until.year) in subjects[0]
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        agenda.add_comment(item, body="Summer only?", actor=board[1])
    (m, *_rest) = mail.outbox
    assert "New comment on “Pool hours”" in m.subject
    assert "Summer only?" not in m.body  # the comment stays behind the sign-in
    assert _link("agenda_item", item.pk) in m.body


def test_topic_emails_name_the_topic_and_outcome(board, django_capture_on_commit_callbacks):
    owner = make_member(lots=[LotFactory(street_address="7 Wren Lane")])
    req = agenda.request_topic(
        lot=agenda.topic_lots(owner)[0], title="Speed bumps on Wren Lane", actor=owner
    )
    with django_capture_on_commit_callbacks(execute=True):
        agenda.decline_topic(req, reason="The township owns the road.", actor=board[0])
    (m,) = [m for m in mail.outbox if owner.email in m.to]
    assert "declined your topic “Speed bumps on Wren Lane”" in m.subject
    assert "The township owns the road." in m.body and "What to do: Nothing to do." in m.body
    assert _link("my_topic_requests") in m.body


# --- Threads ----------------------------------------------------------------------------------


def test_request_thread_emails_name_the_item_and_never_the_message(
    django_capture_on_commit_callbacks,
):
    from comms import threads
    from operations import services as ops

    lot = LotFactory(street_address="12 Finch Court")
    owner = make_member(lots=[lot])
    staff = make_member(board=True)
    with django_capture_on_commit_callbacks(execute=True):
        req = ops.submit_request(
            lot=lot,
            request_type="maintenance",
            subject="Gate squeaks",
            description="x",
            actor=owner,
        )
    (new,) = [m for m in mail.outbox if staff.email in m.to]
    assert new.subject == f"[Board] Request #{req.pk}: new request"
    assert "Gate squeaks" in new.body and "12 Finch Court" in new.body
    assert "Status: Submitted." in new.body and "What to do:" in new.body
    assert _link("request_detail", req.pk) in new.body
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        threads.post("request", req, body="Secret detail 42", actor=staff)
    (msg,) = [m for m in mail.outbox if owner.email in m.to]
    # 0.70.0: one board voice, a button to the reply, never its text.
    assert msg.subject.endswith(f"The board has replied to your request #{req.pk}")
    assert "Gate squeaks" in msg.body and "Secret detail 42" not in msg.body


def test_owners_never_hear_of_a_notice_before_it_was_sent(django_capture_on_commit_callbacks):
    from comms import threads
    from compliance import services as compliance

    lot = LotFactory(street_address="3 Lark Road")
    owner = make_member(lots=[lot])
    staff = make_member(board=True)
    v = compliance.report(lot=lot, category="trash", description="Bins out", actor=staff)
    with django_capture_on_commit_callbacks(execute=True):
        threads.notify_owner_side("violation", v)
    assert not [m for m in mail.outbox if owner.email in m.to]


# --- ARC --------------------------------------------------------------------------------------


def test_arc_decision_email_names_project_home_outcome_and_next_step():
    from arc.notify import decision_email

    req = SimpleNamespace(
        pk=5, title="New cedar fence", lot=SimpleNamespace(street_address="4 Owl Way")
    )
    decision = SimpleNamespace(
        outcome="approved_with_conditions",
        is_appeal=False,
        deemed=False,
        decided_at=timezone.now(),
    )
    subject, body = decision_email(decision, req)
    assert "“New cedar fence”: approved with conditions" in subject
    assert "4 Owl Way" in body and "Outcome: Approved with conditions." in body
    assert "What to do: You may start the work once you meet the conditions" in body
    assert _link("arc_detail", 5) in body
    denied = SimpleNamespace(**{**vars(decision), "outcome": "denied", "is_appeal": True})
    subject, body = decision_email(denied, req)
    assert subject.endswith("Appeal of “New cedar fence”: denied")


# --- Owners' own mail -------------------------------------------------------------------------


def test_courtesy_reminder_names_home_amount_and_link():
    from ledger.collection_policy import reminder_email

    lot = LotFactory(street_address="8 Robin Lane")
    subject, body = reminder_email(lot, 25_000, datetime.date(2026, 12, 2))
    assert subject.endswith("A friendly reminder: $250.00 past due for 8 Robin Lane")
    assert "as of December 2, 2026" in body and "What to do:" in body
    assert reverse("my_account") in body


def test_reservation_email_names_area_time_and_note(django_capture_on_commit_callbacks):
    from community import reservations

    user = make_member()
    start = timezone.make_aware(datetime.datetime(2026, 12, 12, 14, 0))
    res = SimpleNamespace(
        pk=9,
        requested_by=user,
        area=SimpleNamespace(name="Clubhouse"),
        lot=SimpleNamespace(street_address="2 Teal Court"),
        starts_at=start,
        ends_at=start + datetime.timedelta(hours=2),
        note="Already booked for the holiday party.",
    )
    with django_capture_on_commit_callbacks(execute=True):
        reservations._email(res, "declined")
    (m,) = mail.outbox
    assert "Booking request declined: Clubhouse" in m.subject
    assert "2 Teal Court" in m.body and "holiday party" in m.body and "What to do:" in m.body
    assert _link("reservation_detail", 9) in m.body


def test_review_decline_names_vendor_and_reason(django_capture_on_commit_callbacks):
    from community import vendor_reviews

    user = make_member()
    review = SimpleNamespace(author=user)
    with django_capture_on_commit_callbacks(execute=True):
        vendor_reviews.notify_writer(review, "Your review of Acme Paving was declined", "x")
    (m,) = mail.outbox
    assert "Acme Paving was declined" in m.subject
    assert reverse("vendor_review_mine") in m.body


# --- Board reminders and notices --------------------------------------------------------------


def test_board_reminder_subjects_name_the_first_item_and_count():
    from documents.renewals import _subject
    from operations.services import _compliance_subject

    soon = datetime.date(2027, 1, 5)
    fresh = [
        (SimpleNamespace(title="Property insurance", deadline=soon), 30),
        (SimpleNamespace(title="Pool permit", deadline=soon + datetime.timedelta(days=9)), 30),
    ]
    assert _subject(fresh).startswith("Renewal due") and "Property insurance (+1 more)" in (
        _subject(fresh)
    )
    items = [SimpleNamespace(title="Annual registration", due_on=datetime.date(2027, 3, 1))]
    assert _compliance_subject(items) == "Compliance: Annual registration due March 1"


def test_vendor_onboarding_names_the_vendor(board, django_capture_on_commit_callbacks):
    from operations.vendor_onboarding import _tell_board_submitted

    rnd = SimpleNamespace(pk=3, vendor=SimpleNamespace(name="Acme Paving"))
    with django_capture_on_commit_callbacks(execute=True):
        _tell_board_submitted(rnd, None)
    assert mail.outbox
    for m in mail.outbox:
        assert "Acme Paving submitted its form" in m.subject
        assert "What to do:" in m.body and _link("vendor_onboarding_review", 3) in m.body


def test_board_security_notices_link_the_page_to_act_on(board):
    from community.tasks import notify_board

    notify_board("board_seat_proposed")
    assert mail.outbox
    for m in mail.outbox:
        assert "What to do:" in m.body and _link("approvals") in m.body


def test_financial_checks_subject_counts_the_items(board, django_capture_on_commit_callbacks):
    from ledger.anomalies import _email

    rows = [SimpleNamespace(rule="dup", title=f"Check {n}") for n in (1, 2)]
    _email(rows)
    assert mail.outbox
    assert all("Financial checks: 2 new items to review" in m.subject for m in mail.outbox)
    assert all("What to do:" in m.body and "Check 1" in m.body for m in mail.outbox)


def test_signature_subjects_name_the_document():
    from documents.esign import _quoted

    envelope = SimpleNamespace(title="Insurance renewal 2027", ref="ES-7")
    assert _quoted(envelope) == "\u201cInsurance renewal 2027\u201d (ES-7)"
