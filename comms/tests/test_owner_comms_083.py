"""Owner communications (0.83.0, owner decisions 2026-12-07):

* "one notice, one approval, and consistent information through both
  methods": the special assessment, meeting and budget notices are written
  once, approved once by a board member who did not write them, then
  emailed to owners who chose email and mailed to everyone else with the
  same words;
* "methodology just a delivery mechanism": who gets what is decided per
  person from their own choice; a bounced email gets the same notice on
  paper;
* the paper not marked mailed 3 days after it went out reminds the board on
  day 3, then every 3 days, at most 3 times; a meeting notice also warns
  before its notice rule is missed.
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
from comms import owner_comms, papermail, print_mail
from comms.models import (
    CommunicationDecision,
    CommunicationDelivery,
    CommunicationReminder,
    Mailing,
    MailingKind,
    OwnerCommunication,
)
from community import services as community
from community.models import ContactProfile, Lot, Person
from community.tests.factories import make_member
from core import approval_rules as ar
from core import fresh_mfa, security_level, setup_mode
from core.append_only import AppendOnlyError
from core.models import SoloApproval
from core.my_items import items_for
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import special_assessments as sa_service
from ledger.models_finance_gaps import SpecialAssessmentNotice
from ledger.tests.test_finance_gaps import w  # noqa: F401

pytestmark = pytest.mark.django_db

NOW = datetime.datetime(2026, 12, 7, 15, tzinfo=datetime.UTC)
DAY = datetime.date(2026, 12, 7)
D = datetime.timedelta


@pytest.fixture(autouse=True)
def _today():
    with time_machine.travel(NOW, tick=False), mock.patch("core.background._defer"):
        yield


def _consent(*users):
    with system_access("t"):
        for user in users:
            ContactProfile.objects.update_or_create(
                person=Person.objects.get(user=user), defaults={"electronic_notice_consent": True}
            )


def _levy(w, custom=None):  # noqa: F811
    if custom is not None:
        community.set_rule(
            key="special_assessment.equal_shares", value="false", citation="t", actor=SYSTEM
        )
    return sa_service.levy(
        title="Pond dredging",
        purpose="Dredge the pond",
        total_cents=40_000,
        due_dates=[DAY + D(days=30)],
        resolution_ref="Resolution 2026-20",
        custom=custom,
        actor=w["board"],
    )


def _drafted(w, *, by="board", custom=None):  # noqa: F811
    """Owner 0 takes email; the other homes get paper."""
    _consent(w["owners"][0])
    sa = _levy(w, custom=custom)
    return sa, sa_service.draft_notice(sa, actor=w[by])


def _sent(w):  # noqa: F811
    sa, comm = _drafted(w)
    owner_comms.approve(comm, actor=w["board2"])
    mail.outbox.clear()
    return sa, comm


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


def _mailings():
    with system_access("t"):
        return list(Mailing.objects.order_by("id"))


# --- Drafting: nothing goes out ------------------------------------------------------------


def test_a_drafted_notice_sends_nothing_until_approved(w):  # noqa: F811
    sa, comm = _drafted(w, by="manager")
    st = owner_comms.status(comm)
    assert st.state == owner_comms.WAITING and st.release is None
    assert comm.kind == "special_assessment" and comm.source_id == sa.pk
    assert comm.drafted_by_id == w["manager"].pk
    assert comm.matter_lot_ids == []  # every home: nobody's own matter
    assert "Pond dredging" in comm.subject and "[" not in comm.subject
    assert comm.facts["total"] == "$400.00"
    assert not mail.outbox and _mailings() == []
    assert not SpecialAssessmentNotice.objects.exists()
    # On board members' My items (not the manager's: they draft, never decide).
    assert any("Approve the special assessment notice" in t for t in _titles(w["board"]))
    assert not any(t.startswith("Approve") for t in _titles(w["manager"]))
    # One live draft per source.
    with pytest.raises(sa_service.SpecialAssessmentError, match="waiting"):
        sa_service.draft_notice(sa, actor=w["board"])
    [drafted] = _audits("owner_comm.drafted")
    assert set(drafted.metadata) <= {"communication_id", "kind", "replaces", "approval_required"}


def test_approval_sends_email_and_queues_paper_from_one_record(w):  # noqa: F811
    sa, comm = _drafted(w)
    st = owner_comms.approve(comm, actor=w["board2"])
    assert st.state == owner_comms.SENT and st.paper == owner_comms.PAPER_OPEN
    [mailing] = _mailings()
    assert st.release.mailing_id == mailing.pk
    notice = SpecialAssessmentNotice.objects.get(assessment=sa)
    assert notice.mailing_id == mailing.pk and notice.sent_by_id == w["board2"].pk
    # Per person, from their own choice: owner 0 by email, the others on paper.
    with system_access("t"):
        rows = list(CommunicationDelivery.objects.filter(communication=comm))
    by_lot = {(r.lot_id, r.channel) for r in rows}
    assert (w["lots"][0].pk, "email") in by_lot
    assert (w["lots"][1].pk, "paper") in by_lot and (w["lots"][2].pk, "paper") in by_lot
    assert all(r.mailing_id == mailing.pk for r in rows if r.channel == "paper")
    assert {g["lot"] for g in mailing.groups} == {
        lot for lot, ch in by_lot if ch == "paper"
    } - set()
    # The emails go from the worker run; done here at once.
    owner_comms.deliver_now(comm)
    [message] = mail.outbox
    assert message.to == [w["owners"][0].email]
    [audit] = _audits("owner_comm.released")
    assert audit.metadata["email_people"] == 1 and audit.metadata["mailing_id"] == mailing.pk


def test_the_email_and_the_letter_carry_identical_words_and_facts(w):  # noqa: F811
    """One source of the wording: the email is the record's subject and
    body (with the site's name before the subject and the signature after);
    the letter is the same subject and body."""
    _sa, comm = _sent(w)
    owner_comms.deliver_now(comm)
    [message] = mail.outbox
    st = owner_comms.status(comm)
    with system_access("t"):
        mailing = Mailing.objects.get(pk=st.release.mailing_id)
    from community.services import paper_mail_letters

    letter = papermail.rendered_text(mailing, paper_mail_letters(mailing.groups[:1])[0])
    assert letter["subject"] == comm.subject
    assert letter["body"] == comm.body
    assert message.subject.endswith(comm.subject)
    assert message.body.startswith(comm.body + "\n\n-- \n")
    # Every fact on the record is stated in both.
    for value in ("$400.00", "Resolution 2026-20", f"{DAY + D(days=30):%B %-d, %Y}"):
        assert value in letter["body"] and value in message.body


# --- Who approves ---------------------------------------------------------------------------


def test_the_manager_drafts_and_prints_but_never_approves(client, w):  # noqa: F811
    _sa, comm = _drafted(w, by="manager")
    client.force_login(w["manager"])
    assert client.get(reverse("owner_communication", args=[comm.pk])).status_code == 200
    pdf = client.get(reverse("owner_communication_letter", args=[comm.pk]))
    assert pdf.status_code == 200 and pdf["Content-Type"] == "application/pdf"
    assert client.post(reverse("owner_communication_approve", args=[comm.pk])).status_code == 403
    assert client.post(reverse("owner_communication_withdraw", args=[comm.pk])).status_code == 403
    with pytest.raises(PermissionDenied):
        owner_comms.approve(comm, actor=w["manager"])
    assert owner_comms.status(comm).state == owner_comms.WAITING
    with system_access("t"):
        assert not CommunicationDecision.objects.exists()


def test_owners_reach_nothing(client, w):  # noqa: F811
    _sa, comm = _drafted(w)
    for owner in (w["owners"][1], w["owners"][0]):
        client.force_login(owner)
        assert client.get(reverse("owner_communications")).status_code == 403
        for name in ("owner_communication", "owner_communication_letter"):
            assert client.get(reverse(name, args=[comm.pk])).status_code in (403, 404)
        for name in (
            "owner_communication_approve",
            "owner_communication_withdraw",
            "owner_communication_cancel",
        ):
            assert client.post(reverse(name, args=[comm.pk])).status_code in (403, 404)
        with pytest.raises(PermissionDenied):
            owner_comms.approve(comm, actor=owner)
        with system_access("t"):
            assert not OwnerCommunication.objects.for_user(owner).exists()
            assert not CommunicationDelivery.objects.for_user(owner).exists()


def _ask_for(approvers):
    """The board asks for another board member on notices (what High starts with)."""
    ar._record(owner_comms.RULE, ar.APPROVERS, approvers, actor=None, how="t")
    ar.forget()


def test_the_writer_cannot_approve_where_the_board_asks_for_another(client, w):  # noqa: F811
    _ask_for(ar.OTHER)
    _sa, comm = _drafted(w)
    refusal = owner_comms.approval_refusal(comm, w["board"])
    assert refusal and "drafted this notice" in refusal
    with pytest.raises(owner_comms.CommunicationError):
        owner_comms.approve(comm, actor=w["board"])
    assert not any("Approve" in t for t in _titles(w["board"]))
    client.force_login(w["board"])
    page = client.get(reverse("owner_communication", args=[comm.pk])).content.decode()
    assert 'data-testid="approve-refusal"' in page and 'data-testid="approve-notice"' not in page
    client.force_login(w["board2"])
    page = client.get(reverse("owner_communication", args=[comm.pk])).content.decode()
    assert 'data-testid="approve-notice"' in page and 'data-testid="notice-waiting"' in page


def test_high_security_needs_two_board_members(w):  # noqa: F811
    security_level.set_initial(security_level.HIGH)
    _sa, comm = _drafted(w)
    st = owner_comms.approve(comm, actor=w["board2"])
    assert st.state == owner_comms.WAITING and st.approvers == {w["board2"].pk}
    assert not mail.outbox and _mailings() == []
    with pytest.raises(owner_comms.CommunicationError, match="different board member"):
        owner_comms.approve(comm, actor=w["board2"])
    st = owner_comms.approve(comm, actor=w["board_owner"])
    assert st.state == owner_comms.SENT and st.need == 2
    assert [a.metadata["complete"] for a in _audits("owner_comm.approved")] == [False, True]


def test_one_who_approved_finishes_it_when_fewer_are_needed(w):  # noqa: F811
    _ask_for(ar.TWO)
    _sa, comm = _drafted(w)
    owner_comms.approve(comm, actor=w["board2"], request=_fresh(w["board2"]))
    assert owner_comms.approval_refusal(comm, w["board2"])
    _ask_for(ar.ONE)
    # On the lists of the two who may finish it now: who approved, and who wrote it.
    here = reverse("owner_communication", args=[comm.pk])
    for user in (w["board"], w["board2"]):
        assert next(i.title for i in items_for(user) if i.url == here).startswith("Send ")
    st = owner_comms.approve(comm, actor=w["board2"], request=_fresh(w["board2"]))
    assert st.state == owner_comms.SENT


def test_a_page_opened_before_anothers_approval_never_sends_unasked(client, w):  # noqa: F811
    """It said "when another board member approves it too"; now this approval sends it."""
    _ask_for(ar.TWO)
    _sa, comm = _drafted(w)
    client.force_login(w["board2"])
    here = reverse("owner_communication", args=[comm.pk])
    assert 'name="waits" value="1"' in client.get(here).content.decode()
    third = make_member(board=True)
    owner_comms.approve(comm, actor=third, request=_fresh(third))
    approve = reverse("owner_communication_approve", args=[comm.pk])
    page = client.post(approve, {"waits": "1"}, follow=True).content.decode()
    assert "approved it meanwhile" in page and "data-send-check" in page
    with pytest.raises(owner_comms.SendsNow):  # nothing of it is recorded
        owner_comms.approve(comm, actor=w["board2"], waits=True, request=_fresh(w["board2"]))
    assert owner_comms.status(comm).approvers == {third.pk}
    assert owner_comms.status(comm).state == owner_comms.WAITING


@pytest.mark.parametrize("asked", [ar.OTHER, ar.TWO])
def test_setup_mode_one_board_member_with_a_fresh_check_completes_alone(client, w, asked):  # noqa: F811
    _ask_for(asked)
    setup_mode.start()
    _sa, comm = _drafted(w)
    # It goes at once, so the page asks for SEND and never says it waits for another.
    client.force_login(w["board"])
    page = client.get(reverse("owner_communication", args=[comm.pk])).content.decode()
    assert 'data-send-word="SEND"' in page and "when another board member" not in page
    with pytest.raises(owner_comms.CommunicationError, match="setup mode"):
        owner_comms.approve(comm, actor=w["board"])
    st = owner_comms.approve(comm, actor=w["board"], request=_fresh(w["board"]))
    assert st.state == owner_comms.SENT
    with system_access("t"):
        assert CommunicationDecision.objects.get().alone is True
    assert SoloApproval.objects.filter(action="owner_comms.approve").count() == 1
    assert _audits("owner_comm.approved")[-1].metadata["alone"] is True


def test_nobody_approves_a_notice_about_their_own_home(w):  # noqa: F811
    with system_access("t"):
        own_lot = Lot.objects.get(street_address="4 Bravo Way")
    _sa, comm = _drafted(w, custom={own_lot.pk: 30_000, w["lots"][1].pk: 10_000})
    assert comm.matter_lot_ids == sorted([own_lot.pk, w["lots"][1].pk])
    with pytest.raises(owner_comms.CommunicationError, match="own matter"):
        owner_comms.approve(comm, actor=w["board_owner"])
    [refused] = _audits("policy.own_matter_refused")
    assert refused.metadata["area"] == "owner notices"
    assert not any("Approve" in t for t in _titles(w["board_owner"]))
    assert owner_comms.approve(comm, actor=w["board2"]).state == owner_comms.SENT


def test_a_community_wide_notice_is_not_a_board_members_own_matter(w):  # noqa: F811
    _sa, comm = _drafted(w)
    assert owner_comms.approval_refusal(comm, w["board_owner"]) is None


def test_withdraw_and_cancel_are_new_records(client, w):  # noqa: F811
    security_level.set_initial(security_level.HIGH)
    sa, comm = _drafted(w)
    owner_comms.approve(comm, actor=w["board2"])
    with pytest.raises(owner_comms.CommunicationError, match="why"):
        owner_comms.withdraw(comm, actor=w["board_owner"], note=" ")
    client.force_login(w["board_owner"])
    client.post(reverse("owner_communication_withdraw", args=[comm.pk]), {"note": "Wrong due date"})
    st = owner_comms.status(comm)
    assert st.state == owner_comms.WAITING and not st.approvers
    # The manager cancels the draft; a new draft names the one it replaces.
    owner_comms.cancel(comm, actor=w["board"], note="Re-levy coming")
    assert owner_comms.status(comm).state == owner_comms.CANCELLED
    again = sa_service.draft_notice(sa, actor=w["manager"])
    assert again.replaces_id == comm.pk
    with system_access("t"):
        kinds = list(CommunicationDecision.objects.order_by("id").values_list("kind", flat=True))
        decision = CommunicationDecision.objects.first()
    assert kinds == ["approve", "withdraw", "cancel"]
    with pytest.raises(AppendOnlyError):
        decision.note = "changed"
        decision.save()
    with pytest.raises(AppendOnlyError):
        again.body = "changed"
        again.save()
    assert not mail.outbox and _mailings() == []


def test_a_sent_notice_cannot_be_drafted_again(w):  # noqa: F811
    sa, comm = _sent(w)
    with pytest.raises(sa_service.SpecialAssessmentError, match="already sent"):
        sa_service.draft_notice(sa, actor=w["board"])
    with pytest.raises(owner_comms.CommunicationError):
        owner_comms.approve(comm, actor=w["board_owner"])


# --- Bounces: the same notice on paper (D74) ------------------------------------------------


def test_a_bounced_email_gets_the_same_notice_on_paper_once(client, w):  # noqa: F811
    _sa, comm = _sent(w)
    with system_access("t"):
        person = Person.objects.get(user=w["owners"][0])
    made = owner_comms.on_bounce(person.pk, f"owner_comm:{comm.pk}")
    assert len(made) == 1
    with system_access("t"):
        copy = Mailing.objects.get(pk=made[0])
        row = CommunicationDelivery.objects.get(communication=comm, reason="bounced")
    assert copy.subject == comm.subject and copy.body == comm.body
    assert {g["lot"] for g in copy.groups} == {w["lots"][0].pk}
    assert row.mailing_id == copy.pk and row.lot_id == w["lots"][0].pk
    assert owner_comms.on_bounce(person.pk, f"owner_comm:{comm.pk}") == []  # once
    assert owner_comms.on_bounce(person.pk, "meeting_notice:1") == []  # not ours
    assert owner_comms.for_mailing(copy) == comm
    client.force_login(w["manager"])
    page = client.get(reverse("owner_communication", args=[comm.pk])).content.decode()
    assert 'data-testid="notice-homes"' in page and "Email bounced: paper copy" in page


# --- Reminders ------------------------------------------------------------------------------


def _run(day: datetime.date) -> int:
    at = datetime.datetime.combine(day, datetime.time(13), tzinfo=datetime.UTC)
    with time_machine.travel(at, tick=False):
        return owner_comms.send_reminders()


def test_reminders_on_day_3_then_every_3_days_at_most_3(w):  # noqa: F811
    _sent(w)
    assert _run(DAY + D(days=1)) == 0
    assert _run(DAY + D(days=2)) == 0
    assert _run(DAY + D(days=3)) == 1
    board = len(mail.outbox)
    assert board == 3 and len({m.subject for m in mail.outbox}) == 1
    message = mail.outbox[0]
    assert "paper letters not mailed" in message.subject
    assert "Pond dredging" in message.body and "Reminder 1 of 3" in message.body
    assert _run(DAY + D(days=3)) == 0
    assert _run(DAY + D(days=5)) == 0
    assert _run(DAY + D(days=6)) == 1
    assert _run(DAY + D(days=8)) == 0
    assert _run(DAY + D(days=9)) == 1
    assert "No more reminders" in mail.outbox[-1].body
    for n in (12, 15, 30):
        assert _run(DAY + D(days=n)) == 0
    with system_access("t"):
        assert CommunicationReminder.objects.count() == 3
    assert [a.metadata["number"] for a in _audits("owner_comm.reminder_sent")] == [1, 2, 3]
    with time_machine.travel(NOW + D(days=30), tick=False):
        [item] = [i for i in items_for(w["manager"]) if "Mail the paper letters" in i.title]
    assert item.tone == "danger" and item.due == DAY + D(days=3)


def test_a_missed_run_sends_one_reminder_not_several(w):  # noqa: F811
    _sent(w)
    assert _run(DAY + D(days=10)) == 1
    with system_access("t"):
        assert CommunicationReminder.objects.get().number == 1


def test_the_my_item_turns_overdue_on_day_3(w):  # noqa: F811
    _sent(w)
    [item] = [i for i in items_for(w["board"]) if "Mail the paper letters" in i.title]
    assert item.tone == "warning"
    assert not any("not marked as mailed" in t for t in _titles(w["board"]))  # not twice
    with time_machine.travel(NOW + D(days=3), tick=False):
        [item] = [i for i in items_for(w["board"]) if "Mail the paper letters" in i.title]
    assert item.tone == "danger"


@pytest.mark.parametrize("people", [0, 3])
def test_the_my_item_names_emails_only_when_some_went_out(w, people):  # noqa: F811
    """#655 point 9: "the emails went out" when every owner gets paper."""
    import dataclasses

    _sa, comm = _sent(w)
    st = owner_comms.status(comm)
    st.release.email_people = people
    with mock.patch.object(owner_comms, "status", return_value=dataclasses.replace(st)):
        [item] = [i for i in items_for(w["board"]) if "Mail the paper letters" in i.title]
        mail.outbox = []
        owner_comms._remind(st, 1)
    assert ("the emails went out" in item.detail) == bool(people)
    assert ("no emails to send" in item.detail) == (not people)
    assert ("The emails have gone out" in mail.outbox[0].body) == bool(people)


@pytest.mark.parametrize("how", ["mailed", "cancelled", "service"])
def test_no_reminder_once_mailed_cancelled_or_with_the_service(w, how):  # noqa: F811
    _sa, comm = _sent(w)
    mailing_id = owner_comms.status(comm).release.mailing_id
    with system_access("t"):
        mailing = Mailing.objects.get(pk=mailing_id)
    if how == "mailed":
        papermail.record_mailed(mailing, actor=w["manager"], mailed_on=DAY)
    elif how == "cancelled":
        papermail.record_mailed(mailing, actor=w["manager"], discard=True)
    patch = mock.patch.object(
        print_mail, "provider_mailing", return_value=object() if how == "service" else None
    )
    with patch:
        for n in (3, 6, 9):
            assert _run(DAY + D(days=n)) == 0
        assert not any("Mail the paper letters" in t for t in _titles(w["manager"]))
    assert not mail.outbox
    with system_access("t"):
        assert not CommunicationReminder.objects.exists()


def test_reminders_stop_after_mailing_part_way(w):  # noqa: F811
    _sa, comm = _sent(w)
    assert _run(DAY + D(days=3)) == 1
    with system_access("t"):
        mailing = Mailing.objects.get(pk=owner_comms.status(comm).release.mailing_id)
    with time_machine.travel(NOW + D(days=4), tick=False):
        papermail.record_mailed(mailing, actor=w["manager"], mailed_on=DAY + D(days=4))
    assert _run(DAY + D(days=6)) == 0 and _run(DAY + D(days=9)) == 0


def test_reminder_emails_and_audit_carry_no_personal_data(w):  # noqa: F811
    _sent(w)
    _run(DAY + D(days=3))
    body = mail.outbox[0].body
    assert "Alpha Way" not in body
    with system_access("t"):
        for person in Person.objects.all():
            assert str(person) not in body
    for event in _audits("owner_comm.reminder_sent"):
        assert set(event.metadata) == {"communication_id", "number", "recipients"}
    for event in _audits("owner_comm.released"):
        assert all(isinstance(v, int | str) for v in event.metadata.values())


# --- The meeting notice --------------------------------------------------------------------


def _meeting(board, days_ahead=20):
    from governance import services as gov

    return gov.create_meeting(
        title="Annual owners' meeting",
        kind="annual",
        starts_at=NOW + D(days=days_ahead),
        location="Community room (fictional)",
        agenda="1. Budget",
        actor=board,
    )


def _notice_days(days):
    community.set_rule(
        key="meeting.owner_notice_days", value=str(days), citation="Bylaws §3 (test)", actor=SYSTEM
    )


def test_the_manager_drafts_the_meeting_notice_and_a_board_member_sends_it(client, w):  # noqa: F811
    from governance import services as gov

    _consent(w["owners"][0])
    meeting = _meeting(w["board2"])
    client.force_login(w["manager"])
    response = client.post(reverse("meeting_action", args=[meeting.pk, "notice"]))
    comm = gov.notice_status(meeting)["communication"]
    assert response.url == reverse("owner_communication", args=[comm.pk])
    meeting.refresh_from_db()
    assert meeting.notice_sent_at is None and not mail.outbox  # the manager alone sends nothing
    with pytest.raises(PermissionDenied):
        owner_comms.approve(comm, actor=w["manager"])
    st = owner_comms.approve(comm, actor=w["board"])
    owner_comms.deliver_now(comm)
    meeting.refresh_from_db()
    assert st.state == owner_comms.SENT and meeting.notice_sent_at is not None
    with system_access("t"):
        mailing = Mailing.objects.get(pk=st.release.mailing_id)
    assert mailing.kind == MailingKind.MEETING and mailing.meeting_id == meeting.pk
    assert mailing.body == comm.body and "Community room" in comm.body
    [message] = mail.outbox
    assert message.body.startswith(comm.body)
    assert [e.action for e in AuditEvent.objects.filter(action="meeting.noticed")]


def test_a_meeting_notice_warns_before_the_notice_rule_is_missed(w):  # noqa: F811
    from governance import services as gov

    _notice_days(10)
    meeting = _meeting(w["board2"], days_ahead=12)  # mail by Dec 9
    comm = gov.draft_notice(meeting, actor=w["manager"])
    st = owner_comms.approve(comm, actor=w["board"])
    assert owner_comms.deadline_of(comm) == DAY + D(days=2)
    assert st.mail_by == DAY + D(days=2)  # earlier than day 3
    mail.outbox.clear()
    assert _run(DAY) == 0
    assert _run(DAY + D(days=1)) == 1  # the day before the rule date: the warning
    assert "Mail the paper notice now" in mail.outbox[0].subject
    assert "governing rule" in mail.outbox[0].body
    assert _run(DAY + D(days=2)) == 0  # once
    assert _run(DAY + D(days=3)) == 1  # then the usual reminders
    with system_access("t"):
        numbers = sorted(CommunicationReminder.objects.values_list("number", flat=True))
    assert numbers == [0, 1]


def test_a_meeting_notice_already_sent_the_old_way_keeps_its_history(client, w):  # noqa: F811
    from django.utils import timezone

    from governance.models import Meeting

    meeting = _meeting(w["board2"])
    Meeting.objects.filter(pk=meeting.pk).update(notice_sent_at=timezone.now())
    client.force_login(w["board"])
    page = client.get(reverse("meeting_detail", args=[meeting.pk]) + "?step=notice")
    assert page.status_code == 200
    html = page.content.decode()
    assert 'data-testid="step-notice"' not in html


def test_paper_mail_offers_a_hand_made_notice_only_for_one_sent_before_0_83(client, w):  # noqa: F811
    """Owner 2026-12-07 ("OK"): once no notice from before 0.83.0 waits, the
    hand-run "Prepare meeting/budget notice" options are gone."""
    from django.utils import timezone

    from governance import services as gov
    from governance.models import Meeting

    old = _meeting(w["board2"])
    new = _meeting(w["board2"], days_ahead=25)
    client.force_login(w["manager"])
    html = client.get(reverse("paper_mail")).content.decode()
    assert 'data-testid="legacy-meeting-notice"' not in html  # nothing sent the old way
    # A notice sent before 0.83.0 (no owner communication), paper not prepared:
    Meeting.objects.filter(pk=old.pk).update(notice_sent_at=timezone.now())
    html = client.get(reverse("paper_mail")).content.decode()
    assert 'data-testid="legacy-meeting-notice"' in html
    assert f'<option value="{old.pk}">' in html and f'<option value="{new.pk}">' not in html
    assert client.get(reverse("paper_mail_new") + f"?meeting={old.pk}").status_code == 200
    # A meeting on the layer is refused by hand, even by address.
    gov.draft_notice(new, actor=w["manager"])
    response = client.get(reverse("paper_mail_new") + f"?meeting={new.pk}")
    assert response.status_code == 302 and response.url == reverse("paper_mail")
    # Once its paper notice is prepared, the option disappears.
    with system_access("t"):
        defaults = papermail.source_defaults(meeting=Meeting.objects.get(pk=old.pk))
    papermail.create_mailing(
        actor=w["manager"],
        defaults=defaults,
        subject=defaults["subject"],
        body=defaults["body"],
        everyone=True,
        lot_id=None,
    )
    html = client.get(reverse("paper_mail")).content.decode()
    assert 'data-testid="legacy-meeting-notice"' not in html


def test_a_budget_notice_sent_before_0_83_is_offered_until_its_paper_is_prepared(w):  # noqa: F811
    from django.utils import timezone

    from ledger.models import Budget
    from operations.tests.test_compliance import budget as make_budget

    budget = make_budget.__wrapped__(w["board"])
    assert papermail.legacy_budget_notices([budget]) == []
    Budget.objects.filter(pk=budget.pk).update(proposed_notice_sent_at=timezone.now())
    budget.refresh_from_db()
    assert papermail.legacy_budget_notices([budget]) == [(budget, "proposed")]
    defaults = papermail.source_defaults(budget=budget, stage="proposed")
    papermail.create_mailing(
        actor=w["manager"],
        defaults=defaults,
        subject=defaults["subject"],
        body=defaults["body"],
        everyone=True,
        lot_id=None,
    )
    assert papermail.legacy_budget_notices([budget]) == []


# --- The budget notices --------------------------------------------------------------------


def test_budget_notices_are_drafted_and_approved_and_may_go_again(w):  # noqa: F811
    from ledger import services as ledger
    from operations.tests.test_compliance import budget as make_budget

    _consent(w["owners"][0])
    budget = make_budget.__wrapped__(w["board"])
    comm = ledger.draft_budget_notice(budget, stage="proposed", actor=w["manager"])
    with pytest.raises(PermissionDenied):
        owner_comms.approve(comm, actor=w["manager"])
    st = owner_comms.approve(comm, actor=w["board"])
    budget.refresh_from_db()
    assert st.state == owner_comms.SENT and budget.proposed_notice_sent_at is not None
    with system_access("t"):
        mailing = Mailing.objects.get(pk=st.release.mailing_id)
    assert mailing.kind == MailingKind.BUDGET and mailing.budget_stage == "proposed"
    assert mailing.body == comm.body
    again = ledger.draft_budget_notice(budget, stage="proposed", actor=w["board"])
    assert again.replaces_id == comm.pk


# --- Announcements by mail -----------------------------------------------------------------


def test_an_announcement_also_mailed_waits_for_approval_then_goes_both_ways(client, w):  # noqa: F811
    from comms.models import Announcement

    client.force_login(w["manager"])
    response = client.post(
        reverse("announcements"),
        {
            "title": "Pool opening",
            "body": "The pool opens on May 30.",
            "audience": "members",
            "also_mail": "on",
        },
    )
    with system_access("t"):
        comm = OwnerCommunication.objects.get(kind="announcement")
    assert response.url == reverse("owner_communication", args=[comm.pk])
    assert not Announcement.objects.exists() and _mailings() == []  # nothing yet
    with pytest.raises(PermissionDenied):
        owner_comms.approve(comm, actor=w["manager"])
    st = owner_comms.approve(comm, actor=w["board"])
    [announcement] = Announcement.objects.all()
    assert announcement.title == "Pool opening" and announcement.body == comm.body
    with system_access("t"):
        mailing = Mailing.objects.get(pk=st.release.mailing_id)
    assert mailing.subject == "Pool opening" and mailing.body == "The pool opens on May 30."
    assert announcement.communication_id == comm.pk
    # Owner 2026-12-07: each home by its chosen method; nobody here chose
    # email, so every home gets the letter (the emails: the next test).


def _mailed_announcement(client, w):  # noqa: F811
    from comms.models import Announcement

    _consent(w["owners"][0])
    client.force_login(w["manager"])
    client.post(
        reverse("announcements"),
        {
            "title": "Pool opening",
            "body": "The pool opens on May 30.\n\nBring your pool tag.",
            "audience": "members",
            "also_mail": "on",
        },
    )
    with system_access("t"):
        comm = OwnerCommunication.objects.get(kind="announcement")
    owner_comms.approve(comm, actor=w["board"])
    return comm, Announcement.objects.get(communication=comm)


def test_a_mailed_announcements_email_is_the_letters_full_text_with_a_link(client, w):  # noqa: F811
    from django.conf import settings

    comm, announcement = _mailed_announcement(client, w)
    mail.outbox.clear()
    with mock.patch("comms.tasks.email_announcement.defer") as link_email:
        owner_comms.deliver_now(comm)
    link_email.assert_not_called()
    subject, body = owner_comms.letter_text(comm)
    assert mail.outbox, "the email homes get it by email"
    link = settings.PORTAL_BASE_URL + reverse("announcement_detail", args=[announcement.pk])
    owner_email = set(owner_comms.email_people(comm))
    with system_access("t"):
        paper_people = set(
            CommunicationDelivery.objects.filter(communication=comm, channel="paper").values_list(
                "person_id", flat=True
            )
        )
    assert owner_email and not (owner_email & paper_people)  # one method per person
    for message in mail.outbox:
        assert subject in message.subject
        assert body in message.body  # the letter's words, in full
        assert link in message.body
        assert not message.attachments  # owner: "don't email it"


def test_a_mailed_announcement_offers_its_letter_as_a_pdf(client, w):  # noqa: F811
    from comms import services as comms_services

    _comm, announcement = _mailed_announcement(client, w)
    client.force_login(w["owners"][1])  # a paper home may download it too
    page = client.get(reverse("announcement_detail", args=[announcement.pk]))
    assert b'data-testid="announcement-pdf"' in page.content
    response = client.get(reverse("announcement_pdf", args=[announcement.pk]))
    assert response.status_code == 200 and response["Content-Type"] == "application/pdf"
    # An announcement that was not mailed has no letter.
    plain = comms_services.publish_announcement(
        title="Trash day", body="Trash moves to Tuesday.", actor=w["board"]
    )
    assert client.get(reverse("announcement_pdf", args=[plain.pk])).status_code == 404
    page = client.get(reverse("announcement_detail", args=[plain.pk]))
    assert b'data-testid="announcement-pdf"' not in page.content


def test_the_announcement_pdf_names_no_owner(w):  # noqa: F811
    from comms import services as comms_services

    _consent(w["owners"][0])
    comm = comms_services.draft_mailed_announcement(
        title="Pool opening", body="The pool opens on May 30.", actor=w["manager"]
    )
    owner_comms.approve(comm, actor=w["board"])
    with mock.patch("core.pdf.render", return_value=b"%PDF") as render:
        owner_comms.letter_pdf(comm)
    text = repr(render.call_args.args[0])
    assert "The pool opens on May 30." in text
    with system_access("t"):
        names = [p.display_name for p in Person.objects.all() if p.display_name]
    assert names and not any(name in text for name in names)


def test_an_unticked_announcement_publishes_at_once_as_before(client, w):  # noqa: F811
    from comms.models import Announcement

    client.force_login(w["manager"])
    client.post(
        reverse("announcements"),
        {"title": "Trash day", "body": "Trash moves to Tuesday.", "audience": "members"},
    )
    assert Announcement.objects.filter(title="Trash day").exists()
    with system_access("t"):
        assert not OwnerCommunication.objects.exists()


# --- Monthly statements on paper -----------------------------------------------------------


def test_paper_statements_go_out_with_the_statement_run_once_a_month(w):  # noqa: F811
    from comms import paper_statements
    from comms import services as comms_services

    community.set_rule(key="dues.monthly_cents", value="18500", citation="t", actor=SYSTEM)
    with (
        mock.patch.object(paper_statements, "ready", return_value=True),
        mock.patch.object(paper_statements, "frequency", return_value=paper_statements.MONTHLY),
    ):
        first = comms_services.mail_paper_statements(year=2026, month=12)
        again = comms_services.mail_paper_statements(year=2026, month=12)
    assert first is not None and again == first  # a rerun makes nothing new
    with system_access("t"):
        comm = OwnerCommunication.objects.get(pk=first)
        batches = list(Mailing.objects.filter(kind=MailingKind.STATEMENT))
    assert comm.approval_required is False and comm.drafted_by_id is None
    st = owner_comms.status(comm)
    assert st.state == owner_comms.SENT and st.release.released_by_id is None
    if batches:
        [batch] = batches
        assert st.release.mailing_id == batch.pk and batch.created_by_id is None
        assert st.paper_waiting  # queued on Paper mail, with the usual reminders
    with pytest.raises(owner_comms.CommunicationError):
        owner_comms.approve(comm, actor=w["board"])
