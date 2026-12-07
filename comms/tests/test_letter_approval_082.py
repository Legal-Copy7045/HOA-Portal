"""Drafted paper letters approved by the board before mailing (owner
2026-12-07: "Board approves the letters, then queue them for mailing - a
reminder should be sent if the board doesn't send them within 3 days of
approval"). Wired for the special assessment notice; comms.letter_approval
is the reusable step.
"""

from __future__ import annotations

import datetime
import time
from types import SimpleNamespace
from unittest import mock

import pytest
import time_machine
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from audit.models import AuditEvent
from comms import letter_approval, papermail, print_mail
from comms.models import (
    LetterApproval,
    LetterApprovalDecision,
    LetterReminder,
    Mailing,
)
from community import services as community
from community.models import ContactProfile, Lot, Person
from core import fresh_mfa, security_level, setup_mode
from core.append_only import AppendOnlyError
from core.models import SoloApproval
from core.my_items import items_for
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import special_assessments as sa_service
from ledger.tests.test_finance_gaps import w  # noqa: F401

pytestmark = pytest.mark.django_db

NOW = datetime.datetime(2026, 12, 7, 15, tzinfo=datetime.UTC)
DAY = datetime.date(2026, 12, 7)
D = datetime.timedelta


@pytest.fixture(autouse=True)
def _today():
    with time_machine.travel(NOW, tick=False):
        yield


def _consent(*users):
    with system_access("t"):
        for user in users:
            ContactProfile.objects.update_or_create(
                person=Person.objects.get(user=user), defaults={"electronic_notice_consent": True}
            )


def _notice(w, *, custom=None):  # noqa: F811
    """Levy and send the notice (board member ``w["board"]``): owner 0 takes
    email, the other homes get paper letters held for approval."""
    _consent(w["owners"][0])
    if custom is not None:
        community.set_rule(
            key="special_assessment.equal_shares", value="false", citation="t", actor=SYSTEM
        )
    sa = sa_service.levy(
        title="Pond dredging",
        purpose="Dredge the pond",
        total_cents=40_000,
        due_dates=[DAY + D(days=30)],
        resolution_ref="Resolution 2026-20",
        custom=custom,
        actor=w["board"],
    )
    sa_service.send_notice(sa, actor=w["board"], on_worker=True)
    approval = letter_approval.latest(sa_service.LETTER_SOURCE, sa.pk)
    assert approval is not None
    return sa, approval


def _fresh(user):
    return SimpleNamespace(
        user=user,
        session={
            fresh_mfa.SESSION_KEY: [
                {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
            ]
        },
        META={},
        path="/",
    )


def _titles(user):
    return [i.title for i in items_for(user)]


def _audits(action):
    return list(AuditEvent.objects.filter(action=action).order_by("id"))


# --- Drafted letters wait --------------------------------------------------------------------


def test_the_notice_drafts_letters_that_wait_for_approval(w):  # noqa: F811
    sa, approval = _notice(w)
    mailing = approval.mailing
    assert approval.source == "special_assessment" and approval.source_id == sa.pk
    assert approval.prepared_by_id == w["board"].pk
    assert approval.matter_lot_ids == []  # every home: nobody's own matter
    assert letter_approval.status(approval).state == letter_approval.WAITING
    # Not queued for mailing: cannot be marked mailed or sent through a service.
    with pytest.raises(papermail.PaperMailError, match="approval"):
        papermail.record_mailed(mailing, actor=w["manager"], mailed_on=DAY)
    with (
        mock.patch("comms.print_mail.provider", return_value=print_mail.POSTGRID),
        pytest.raises(print_mail.PrintMailError, match="approval"),
    ):
        print_mail.check_send(mailing, actor=w["manager"])
    # Waiting on another board member's My items, not the preparer's or the manager's.
    assert any("Approve the paper letters" in t for t in _titles(w["board2"]))
    assert not any("Approve the paper letters" in t for t in _titles(w["board"]))
    assert not any("paper letters" in t for t in _titles(w["manager"]))
    # Not the plain "not marked as mailed" item either.
    assert not any("not marked as mailed" in t for t in _titles(w["board2"]))
    [requested] = _audits("letters.approval_requested")
    assert requested.metadata["approval_id"] == approval.pk
    assert set(requested.metadata) <= {"approval_id", "source", "letters", "homes", "replaces"}


def test_the_manager_prepares_and_prints_but_never_approves(client, w):  # noqa: F811
    _sa, approval = _notice(w)
    m = approval.mailing
    client.force_login(w["manager"])
    assert client.get(reverse("paper_mail_detail", args=[m.pk])).status_code == 200
    pdf = client.get(reverse("paper_mail_letters", args=[m.pk]))
    assert pdf.status_code == 200 and pdf["Content-Type"] == "application/pdf"
    assert client.post(reverse("paper_mail_approve", args=[m.pk])).status_code == 403
    assert client.post(reverse("paper_mail_withdraw_approval", args=[m.pk])).status_code == 403
    with pytest.raises(PermissionDenied):
        letter_approval.approve(approval, actor=w["manager"])
    assert letter_approval.status(approval).state == letter_approval.WAITING
    assert not LetterApprovalDecision.objects.unscoped("t").exists()


def test_owners_reach_nothing(client, w):  # noqa: F811
    _sa, approval = _notice(w)
    m = approval.mailing
    for owner in (w["owners"][1], w["owners"][0]):  # one who gets a letter, one who does not
        client.force_login(owner)
        for name in (
            "paper_mail_approve",
            "paper_mail_withdraw_approval",
            "paper_mail_prepare_again",
        ):
            assert client.post(reverse(name, args=[m.pk])).status_code in (403, 404)
        assert client.get(reverse("paper_mail_detail", args=[m.pk])).status_code in (403, 404)
        with pytest.raises(PermissionDenied):
            letter_approval.approve(approval, actor=owner)
        with system_access("t"):
            assert not LetterApproval.objects.for_user(owner).exists()
    assert not LetterApprovalDecision.objects.unscoped("t").exists()


def test_a_mailing_without_approval_is_unchanged(w):  # noqa: F811
    """Other paper mail (no approval step) is marked mailed as before."""
    mailing = papermail.create_mailing(
        actor=w["manager"],
        defaults=papermail.source_defaults(),
        subject="Pool opening",
        body="The pool opens in May.",
    )
    assert letter_approval.hold_reason(mailing) == ""
    papermail.record_mailed(mailing, actor=w["manager"], mailed_on=DAY)


# --- Approving -------------------------------------------------------------------------------


def test_another_board_member_approves_and_queues_the_letters(client, w):  # noqa: F811
    _sa, approval = _notice(w)
    m = approval.mailing
    # The preparer is refused (nobody approves their own work).
    refusal = letter_approval.approval_refusal(approval, w["board"])
    assert refusal and "prepared these letters" in refusal
    with pytest.raises(letter_approval.LetterApprovalError):
        letter_approval.approve(approval, actor=w["board"])
    client.force_login(w["board2"])
    page = client.get(reverse("paper_mail_detail", args=[m.pk])).content.decode()
    assert 'data-testid="approve-letters"' in page and 'data-testid="letters-held"' in page
    client.post(reverse("paper_mail_approve", args=[m.pk]), {"note": "Checked the wording"})
    st = letter_approval.status(approval)
    assert st.state == letter_approval.APPROVED and st.approved_on == DAY
    assert st.send_by == DAY + D(days=3)
    [audit] = _audits("letters.approved")
    assert audit.metadata == {
        "approval_id": approval.pk,
        "source": "special_assessment",
        "have": 1,
        "need": 1,
        "complete": True,
        "alone": False,
    }
    # Queued: the board and manager are asked to send them; marking mailed works.
    for user in (w["board"], w["manager"]):
        assert any("Send the approved letters" in t for t in _titles(user))
    assert letter_approval.hold_reason(m) == ""
    page = client.get(reverse("paper_mail_detail", args=[m.pk])).content.decode()
    assert 'data-testid="letters-send-by"' in page and "Mark as mailed" in page
    papermail.record_mailed(m, actor=w["manager"], mailed_on=DAY)
    assert letter_approval.status(approval).state == letter_approval.SENT
    assert not any("approved letters" in t for t in _titles(w["manager"]))


def test_high_security_needs_two_board_members(w):  # noqa: F811
    security_level.set_initial(security_level.HIGH)
    _sa, approval = _notice(w)
    st = letter_approval.approve(approval, actor=w["board2"])
    assert st.state == letter_approval.WAITING and st.approvers == {w["board2"].pk}
    with pytest.raises(letter_approval.LetterApprovalError, match="different board member"):
        letter_approval.approve(approval, actor=w["board2"])
    assert letter_approval.hold_reason(approval.mailing)
    st = letter_approval.approve(approval, actor=w["board_owner"])
    assert st.state == letter_approval.APPROVED and st.need == 2
    assert [a.metadata["complete"] for a in _audits("letters.approved")] == [False, True]


def test_setup_mode_one_board_member_with_a_fresh_check_completes_alone(w):  # noqa: F811
    setup_mode.start()
    _sa, approval = _notice(w)
    # Without a fresh second factor the preparer is still refused.
    with pytest.raises(letter_approval.LetterApprovalError, match="setup mode"):
        letter_approval.approve(approval, actor=w["board"])
    st = letter_approval.approve(approval, actor=w["board"], request=_fresh(w["board"]))
    assert st.state == letter_approval.APPROVED
    assert LetterApprovalDecision.objects.unscoped("t").get().alone is True
    assert SoloApproval.objects.filter(action="mail.approve_letters").count() == 1
    assert _audits("letters.approved")[-1].metadata["alone"] is True


def test_nobody_approves_letters_for_their_own_homes_matter(w):  # noqa: F811
    with system_access("t"):
        own_lot = Lot.objects.get(street_address="4 Bravo Way")
    # An assessment on only some homes, the board member's own among them.
    _sa, approval = _notice(w, custom={own_lot.pk: 30_000, w["lots"][1].pk: 10_000})
    assert approval.matter_lot_ids == sorted([own_lot.pk, w["lots"][1].pk])
    with pytest.raises(letter_approval.LetterApprovalError, match="own matter"):
        letter_approval.approve(approval, actor=w["board_owner"])
    [refused] = _audits("policy.own_matter_refused")
    assert refused.metadata["area"] == "paper letters"
    assert not any("Approve the paper letters" in t for t in _titles(w["board_owner"]))
    # Another board member approves.
    assert letter_approval.approve(approval, actor=w["board2"]).state == letter_approval.APPROVED


def test_a_community_wide_notice_is_not_the_board_members_own_matter(w):  # noqa: F811
    _sa, approval = _notice(w)
    assert letter_approval.approval_refusal(approval, w["board_owner"]) is None
    assert letter_approval.approve(approval, actor=w["board_owner"]).state == "approved"


def test_withdrawal_is_a_new_record_and_the_letters_wait_again(client, w):  # noqa: F811
    _sa, approval = _notice(w)
    letter_approval.approve(approval, actor=w["board2"])
    with pytest.raises(letter_approval.LetterApprovalError, match="why"):
        letter_approval.withdraw(approval, actor=w["board_owner"], note=" ")
    client.force_login(w["board_owner"])
    client.post(
        reverse("paper_mail_withdraw_approval", args=[approval.mailing_id]),
        {"note": "Wrong due date in the letter"},
    )
    assert letter_approval.status(approval).state == letter_approval.WAITING
    assert letter_approval.hold_reason(approval.mailing)
    assert len(_audits("letters.approval_withdrawn")) == 1
    # Approved again: a third row; nothing was edited.
    letter_approval.approve(approval, actor=w["board2"])
    kinds = list(
        LetterApprovalDecision.objects.unscoped("t").order_by("id").values_list("kind", flat=True)
    )
    assert kinds == ["approve", "withdraw", "approve"]
    decision = LetterApprovalDecision.objects.unscoped("t").first()
    with pytest.raises(AppendOnlyError):
        decision.note = "changed"
        decision.save()
    # Once mailed there is nothing to withdraw.
    papermail.record_mailed(approval.mailing, actor=w["manager"], mailed_on=DAY)
    with pytest.raises(letter_approval.LetterApprovalError):
        letter_approval.withdraw(approval, actor=w["board2"], note="late")


def test_cancelled_letters_are_prepared_again_by_the_manager(client, w):  # noqa: F811
    sa, approval = _notice(w)
    papermail.record_mailed(approval.mailing, actor=w["manager"], discard=True)
    assert letter_approval.status(approval).state == letter_approval.CANCELLED
    client.force_login(w["manager"])
    response = client.post(reverse("paper_mail_prepare_again", args=[approval.mailing_id]))
    new = letter_approval.latest(sa_service.LETTER_SOURCE, sa.pk)
    assert new.pk != approval.pk and new.replaces_id == approval.pk
    assert response.url == reverse("paper_mail_detail", args=[new.mailing_id])
    assert letter_approval.status(new).state == letter_approval.WAITING
    assert new.mailing.subject == approval.mailing.subject
    with pytest.raises(letter_approval.LetterApprovalError, match="already"):
        letter_approval.redraft(approval, actor=w["manager"])
    with system_access("t"):
        assert Mailing.objects.count() == 2
    assert _audits("letters.approval_requested")[-1].metadata["replaces"] == approval.pk
    # The assessment's page links the newest letters and their state.
    client.force_login(w["board"])
    page = client.get(reverse("special_assessment_detail", args=[sa.pk])).content.decode()
    assert reverse("paper_mail_detail", args=[new.mailing_id]) in page
    assert "waiting for the board" in page


def test_open_letters_cannot_be_prepared_again(w):  # noqa: F811
    _sa, approval = _notice(w)
    with pytest.raises(letter_approval.LetterApprovalError, match="not sent"):
        letter_approval.redraft(approval, actor=w["manager"])


# --- Reminders -------------------------------------------------------------------------------


def _approved(w):  # noqa: F811
    _sa, approval = _notice(w)
    letter_approval.approve(approval, actor=w["board2"])
    mail.outbox.clear()
    return approval


def _run(day: datetime.date) -> int:
    at = datetime.datetime.combine(day, datetime.time(13), tzinfo=datetime.UTC)
    with time_machine.travel(at, tick=False):
        return letter_approval.send_reminders()


def test_reminders_on_day_3_then_every_3_days_at_most_3(w):  # noqa: F811
    approval = _approved(w)
    assert _run(DAY + D(days=1)) == 0
    assert _run(DAY + D(days=2)) == 0
    assert _run(DAY + D(days=3)) == 1
    board = len(mail.outbox)  # one email per board member
    assert board == 3 and len({m.subject for m in mail.outbox}) == 1
    message = mail.outbox[0]
    assert "approved paper letters not sent" in message.subject
    assert "Pond dredging" in message.body and "Reminder 1 of 3" in message.body
    assert _run(DAY + D(days=3)) == 0  # once a day: the same day again sends nothing
    assert _run(DAY + D(days=5)) == 0
    assert _run(DAY + D(days=6)) == 1
    assert _run(DAY + D(days=8)) == 0
    assert _run(DAY + D(days=9)) == 1
    assert "No more reminders" in mail.outbox[-1].body
    # The cap: no fourth.
    for n in (12, 15, 30):
        assert _run(DAY + D(days=n)) == 0
    assert LetterReminder.objects.unscoped("t").count() == 3
    assert [a.metadata["number"] for a in _audits("letters.reminder_sent")] == [1, 2, 3]
    # ...but the item stays on My items, overdue, until mailed or cancelled.
    with time_machine.travel(NOW + D(days=30), tick=False):
        [item] = [i for i in items_for(w["manager"]) if "approved letters" in i.title]
    assert item.tone == "danger" and item.due == DAY + D(days=3)
    assert letter_approval.status(approval).reminders == 3


def test_a_missed_run_sends_one_reminder_not_several(w):  # noqa: F811
    _approved(w)
    assert _run(DAY + D(days=10)) == 1
    assert LetterReminder.objects.unscoped("t").get().number == 1


def test_the_my_item_turns_overdue_on_day_3(w):  # noqa: F811
    _approved(w)
    [item] = [i for i in items_for(w["board"]) if "approved letters" in i.title]
    assert item.tone == "warning"
    with time_machine.travel(NOW + D(days=3), tick=False):
        [item] = [i for i in items_for(w["board"]) if "approved letters" in i.title]
    assert item.tone == "danger"


@pytest.mark.parametrize("how", ["mailed", "cancelled", "service"])
def test_no_reminder_once_mailed_cancelled_or_sent(w, how):  # noqa: F811
    approval = _approved(w)
    if how == "mailed":
        papermail.record_mailed(approval.mailing, actor=w["manager"], mailed_on=DAY)
    elif how == "cancelled":
        papermail.record_mailed(approval.mailing, actor=w["manager"], discard=True)
    patch = mock.patch("comms.letter_approval._sent", return_value=how == "service")
    with patch:
        for n in (3, 6, 9):
            assert _run(DAY + D(days=n)) == 0
        assert not any("approved letters" in t for t in _titles(w["manager"]))
    assert not mail.outbox and not LetterReminder.objects.unscoped("t").exists()


def test_reminders_stop_after_mailing_part_way(w):  # noqa: F811
    approval = _approved(w)
    assert _run(DAY + D(days=3)) == 1
    with time_machine.travel(NOW + D(days=4), tick=False):
        papermail.record_mailed(approval.mailing, actor=w["manager"], mailed_on=DAY + D(days=4))
    assert _run(DAY + D(days=6)) == 0 and _run(DAY + D(days=9)) == 0
    assert LetterReminder.objects.unscoped("t").count() == 1


def test_a_withdrawn_approval_stops_reminders_and_a_new_one_starts_its_own(w):  # noqa: F811
    approval = _approved(w)
    assert _run(DAY + D(days=3)) == 1
    with time_machine.travel(NOW + D(days=4), tick=False):
        letter_approval.withdraw(approval, actor=w["board_owner"], note="Wrong date")
    assert _run(DAY + D(days=6)) == 0
    with time_machine.travel(NOW + D(days=5), tick=False):
        letter_approval.approve(approval, actor=w["board2"])
    assert _run(DAY + D(days=7)) == 0
    assert _run(DAY + D(days=8)) == 1  # day 3 after the new approval
    assert [r.number for r in LetterReminder.objects.unscoped("t").order_by("id")] == [1, 1]


def test_reminder_emails_and_audit_carry_no_personal_data(w):  # noqa: F811
    _approved(w)
    _run(DAY + D(days=3))
    body = mail.outbox[0].body
    with system_access("t"):
        names = [p.full_name for p in Person.objects.all() if getattr(p, "full_name", "")]
    assert not any(n and n in body for n in names)
    assert "Alpha Way" not in body
    for event in _audits("letters.reminder_sent"):
        assert set(event.metadata) == {"approval_id", "number", "recipients"}
