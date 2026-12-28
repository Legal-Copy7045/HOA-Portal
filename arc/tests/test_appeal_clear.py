"""D-APPEAL-CLEAR (owner 2026-12-24): a denial says not to start the work and
how and by when to appeal, in the letter and in the email to every owner of the
home who chose email; one reminder a week before the deadline; the appeal is a
section of its own on the request; the board is told when an owner appeals."""

from __future__ import annotations

import datetime
from types import SimpleNamespace

import pytest
import time_machine
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from arc import appeals, notify, services
from arc.models import ApprovalReminder, ArcRequest, ArcState
from arc.tests import test_approval_acknowledgement as ack
from arc.tests import test_arc
from community import services as community
from community.models import ContactProfile, Ownership, Role
from community.tests.factories import LotFactory, days_ago, make_member
from core.my_items import items_for
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.pdftext import page_total, pdf_text
from core.workflow import WorkflowError

pytestmark = pytest.mark.django_db

w = test_arc.w
submitted = test_arc.submitted


def _deny(w, reasons="Too tall"):
    req = submitted(w)
    decision = services.decide(
        req,
        outcome=ArcState.DENIED,
        reasons=reasons,
        actor=w["reviewer"],
        citation="Declaration § 9.3",
    )
    req.refresh_from_db()
    return req, decision


def _appeal(w, req, note="We will move it back"):
    return services.ARC.apply(req, "appeal", actor=w["owner"], note=note)


def _letter(req, decision) -> str:
    return " ".join(pdf_text(services.decision_letter(req, decision)).split())


def _to() -> list[str]:
    return sorted(a for m in mail.outbox for a in m.to)


def _no_deadline(w):
    community.set_rule(key="arc.appeal_days", value="", citation="", actor=SYSTEM)


def _run_reminders_in(req, days_left: int) -> int:
    """The daily run on the day ``days_left`` before the deadline."""
    day = req.appeal_due_on - datetime.timedelta(days=days_left)
    at = timezone.make_aware(datetime.datetime.combine(day, datetime.time(10)))
    with time_machine.travel(at, tick=False):
        return appeals.run_reminders()


# --- The letter ------------------------------------------------------------------------------


def test_every_denial_letter_says_not_to_start_the_work(w):
    req, decision = _deny(w)
    text = _letter(req, decision)
    assert services.NO_WORK == "Do not start this work. It has not been approved."
    assert text.index("Denied") < text.index(services.NO_WORK) < text.index("Reasons:")
    _appeal(w, req)
    services.decide_appeal(
        req,
        outcome=ArcState.DENIED,
        reasons="We agree",
        citation="Declaration §9.3",
        actor=w["board"],
    )
    req.refresh_from_db()
    on_appeal = req.decisions.get(is_appeal=True)
    text = _letter(req, on_appeal)
    assert services.NO_WORK in text and "disagree" not in text
    assert services.APPEAL_FINAL in text
    other = submitted(w)
    approved = services.decide(other, outcome=ArcState.APPROVED, actor=w["reviewer"])
    assert services.NO_WORK not in _letter(other, approved)


def test_the_letter_boxes_the_appeal_and_stays_on_one_page(w):
    req, decision = _deny(w, reasons="\n\n".join(["The setback is ten feet here. " * 6] * 3))
    due = services.long_date(req.appeal_due_on)
    text = _letter(req, decision)
    assert f"If you disagree: appeal by {due}" in text
    assert f"and, on request #{req.pk}, say why you disagree and press Appeal to the board." in text
    assert "You can appeal once" in text
    assert page_total(services.decision_letter(req, decision)) == 1


@pytest.mark.parametrize("outcome", [ArcState.DENIED, ArcState.APPROVED_WITH_CONDITIONS])
def test_without_appeal_days_letter_and_email_name_no_deadline(w, outcome):
    _no_deadline(w)
    req = submitted(w)
    decision = services.decide(
        req,
        outcome=outcome,
        reasons="Too tall",
        conditions="Black only",
        citation="Declaration § 9.3",
        actor=w["reviewer"],
    )
    req.refresh_from_db()
    assert req.appeal_due_on is None
    assert "appeal" in _letter(req, decision).lower()
    with system_access("t"):
        _, body = notify.decision_email(decision, req)
    assert "appeal" in body.lower()
    for text in (_letter(req, decision), body):
        assert "None" not in text and "Appeal by" not in text and "appeal by" not in text
    assert _appeal(w, req).state == ArcState.APPEAL


def test_the_letter_never_changes_after_it_was_sent(w):
    """After the appeal, the committee's letter still gives its own deadline; a
    denial from before this wording prints as it did."""
    req, decision = _deny(w)
    before = _letter(req, decision)
    _appeal(w, req)
    services.decide_appeal(
        req,
        outcome=ArcState.DENIED,
        reasons="We agree",
        citation="Declaration §9.3",
        actor=w["board"],
    )
    req.refresh_from_db()
    assert req.appeal_due_on is None and _letter(req, decision) == before
    old, denial = _deny(w)
    denial.plain_appeal = False
    text = _letter(old, denial)
    assert services.NO_WORK not in text and "If you disagree" not in text
    assert "You may appeal this decision to the board" in text


# --- One appeal, then a final decision --------------------------------------------------------


def _reachable(start) -> set:
    seen, todo = set(), {start}
    while todo:
        state = todo.pop()
        for t in services.ARC.transitions.values():
            if state in t.sources and t.target not in seen:
                seen.add(t.target)
                todo.add(t.target)
    return seen


def test_one_appeal_only_from_every_state():
    """No path leads from an appeal back to a decision that can be appealed."""
    after = _reachable(ArcState.APPEAL)
    # Withdrawn: the home was sold while the appeal was open (review 12-28, S1).
    assert after == {ArcState.APPEAL_DECIDED, ArcState.COMPLETED, ArcState.WITHDRAWN}
    assert not after & set(services.APPEALABLE)


@pytest.mark.parametrize("outcome", list(services.APPEAL_OUTCOMES))
def test_one_appeal_only_whatever_the_board_decides(client, w, outcome):
    req, _ = _deny(w)
    _appeal(w, req)
    with pytest.raises(WorkflowError):
        _appeal(w, req)
    services.decide_appeal(
        req,
        outcome=outcome,
        reasons="Our view",
        conditions="Black only",
        citation="Declaration §9.3",
        actor=w["board"],
    )
    req.refresh_from_db()
    assert req.state == ArcState.APPEAL_DECIDED
    client.force_login(w["owner"])
    client.post(reverse("arc_action", args=[req.pk, "appeal"]), {"note": "Again"})
    req.refresh_from_db()
    assert req.state == ArcState.APPEAL_DECIDED
    page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert 'data-testid="wf-step-appeal"' not in page
    final = "the board&#x27;s decision is final" in page or "the board's decision is final" in page
    assert final is (outcome == ArcState.DENIED)
    # Even if its state were ever put back, the decided appeal refuses another.
    ArcRequest.objects.unscoped("t").filter(pk=req.pk).update(state=ArcState.DENIED)
    req.refresh_from_db()
    with pytest.raises(WorkflowError, match="already decided an appeal"):
        _appeal(w, req)


# --- The email -------------------------------------------------------------------------------


def test_the_denial_email_gives_the_deadline_steps_and_a_named_button(w):
    req, decision = _deny(w)
    mail.outbox.clear()
    assert notify.send_decision_email(decision.pk) == 1
    message = mail.outbox[0]
    due = services.long_date(req.appeal_due_on)
    assert f"Outcome: Denied\nAppeal by: {due}\n" in message.body
    assert "Do not start this work. It has not been approved." in message.body
    assert "Appeal to the board" in message.body and "Too tall" not in message.body
    assert message.attachments == []
    assert message.portal_buttons == {notify.page_link(req): "Read the decision or appeal"}
    from core.email_html import render_html

    html = render_html(message.subject, message.body, "notice", buttons=message.portal_buttons)
    assert ">Read the decision or appeal</a>" in html and "Open the link" not in html


def test_a_denial_reaches_every_owner_who_chose_email_and_nobody_else(w):
    chose, paper = make_member(lots=[w["lot"]]), make_member(lots=[w["lot"]])
    former = make_member(lots=[w["lot"]])
    neighbor = make_member(lots=[w["neighbor_lot"]])
    ack._consent(chose, former, neighbor)
    with system_access("t"):
        Ownership.objects.filter(person=former.person).update(end_date=days_ago(5))
        ContactProfile.objects.filter(person=paper.person).update(electronic_notice_consent=False)
    _req, decision = _deny(w)
    mail.outbox.clear()
    notify.send_decision_email(decision.pk)
    assert _to() == sorted([w["owner"].email, chose.email])
    bodies = {m.to[0]: m.body for m in mail.outbox}
    assert "decided your request on" in bodies[w["owner"].email]
    assert "decided the request for your home on" in bodies[chose.email]
    # A retry never emails an address twice.
    sent = len(mail.outbox)
    with system_access("t"):
        from comms import bounces
        from comms.models import OutgoingEmail

        for address in _to():
            OutgoingEmail.objects.get_or_create(
                about=notify.about(decision),
                address_hash=bounces.address_hash(address),
                defaults={
                    "mail_kind": "notice",
                    "provider": "ses",
                    "ref": bounces.address_hash(address)[:40],
                },
            )
    assert notify.send_decision_email(decision.pk) == 0 and len(mail.outbox) == sent


def test_one_refused_address_never_stops_the_other_owners(w, monkeypatch):
    from django.core.mail import EmailMessage

    other = make_member(lots=[w["lot"]])
    ack._consent(other)
    _req, decision = _deny(w)
    mail.outbox.clear()
    real = EmailMessage.send

    def flaky(self, *a, **k):
        if self.to == [w["owner"].email]:
            raise ConnectionError
        return real(self, *a, **k)

    monkeypatch.setattr(EmailMessage, "send", flaky)
    with pytest.raises(ConnectionError):
        notify.send_decision_email(decision.pk)
    assert _to() == [other.email]


def _went_to(decision, user):
    from comms import bounces
    from comms.models import OutgoingEmail

    with system_access("t"):
        OutgoingEmail.objects.create(
            ref=f"t{user.pk}",
            provider="ses",
            mail_kind="notice",
            about=notify.about(decision),
            person=user.person,
            address_hash=bounces.address_hash(user.email),
        )


def test_an_applicant_who_was_missed_is_shown_whoever_else_was_emailed(w):
    other = make_member(lots=[w["lot"]])
    ack._consent(other)
    req, decision = _deny(w)
    _went_to(decision, other)

    def shown():
        fresh = ArcRequest.objects.unscoped("t").get(pk=req.pk)
        return notify.unsent_for(fresh, w["manager"]).get(decision.pk, {})

    assert shown()["label"] == "Sending"  # theirs has not gone yet
    type(w["owner"]).objects.filter(pk=w["owner"].pk).update(email="")
    with system_access("t"):
        type(w["owner"].person).objects.filter(pk=w["owner"].person.pk).update(email="")
    assert "Mail or hand over the letter" in shown()["text"]
    # Emailed, then the address was removed: it did go.
    _went_to(decision, w["owner"])
    assert shown() == {}


def test_an_appeal_approved_with_conditions_says_it_is_final(w):
    req, _ = _deny(w)
    _appeal(w, req)
    services.decide_appeal(
        req,
        outcome=ArcState.APPROVED_WITH_CONDITIONS,
        reasons="Fair",
        conditions="Black only",
        actor=w["board"],
    )
    with system_access("t"):
        _subject, body = notify.decision_email(req.decisions.get(is_appeal=True), req)
    assert services.APPEAL_FINAL in body


def test_a_denied_appeal_says_not_to_start_and_offers_no_appeal(w):
    req, _ = _deny(w)
    _appeal(w, req)
    services.decide_appeal(
        req,
        outcome=ArcState.DENIED,
        reasons="We agree",
        citation="Declaration §9.3",
        actor=w["board"],
    )
    decision = req.decisions.get(is_appeal=True)
    mail.outbox.clear()
    notify.send_decision_email(decision.pk)
    body = mail.outbox[0].body
    assert "Do not start this work." in body and "disagree" not in body
    assert "This is the final decision on this request; it cannot be appealed again." in body
    assert list(mail.outbox[0].portal_buttons.values()) == ["Read the board's decision"]


# --- The reminder ----------------------------------------------------------------------------


def test_one_reminder_a_week_before_the_deadline(w):
    req, decision = _deny(w)
    mail.outbox.clear()
    assert _run_reminders_in(req, 8) == 0
    assert _run_reminders_in(req, 7) == 1
    message = mail.outbox[0]
    assert message.to == [w["owner"].email] and "One week left to appeal" in message.subject
    assert f"Appeal by: {services.long_date(req.appeal_due_on)}" in message.body
    assert appeals.appeal_link(req) in message.body
    assert _run_reminders_in(req, 6) == 0 and len(mail.outbox) == 1
    row = ApprovalReminder.objects.get(decision=decision)
    assert (row.channel, row.recipients) == ("appeal", 1)


def test_no_reminder_once_appealed_sold_past_or_for_a_short_period(w):
    req, _ = _deny(w)
    mail.outbox.clear()
    assert _run_reminders_in(req, -1) == 0
    with system_access("t"):
        Ownership.objects.filter(person=w["owner"].person).update(end_date=days_ago(0))
    assert _run_reminders_in(req, 5) == 0
    with system_access("t"):
        Ownership.objects.filter(person=w["owner"].person).update(end_date=None)
    _appeal(w, req)
    assert _run_reminders_in(req, 5) == 0
    community.set_rule(key="arc.appeal_days", value="7", citation="Declaration §9.5", actor=SYSTEM)
    short, _ = _deny(w)
    assert _run_reminders_in(short, 6) == 0
    assert mail.outbox == []


def test_no_reminder_to_a_login_switched_off(w):
    req, _ = _deny(w)
    type(w["owner"]).objects.filter(pk=w["owner"].pk).update(is_active=False)
    mail.outbox.clear()
    assert _run_reminders_in(req, 7) == 0 and mail.outbox == []


def test_a_failed_reminder_is_tried_again_the_next_day(w, monkeypatch):
    from django.core.mail import EmailMessage

    req, decision = _deny(w)
    mail.outbox.clear()
    real = EmailMessage.send
    monkeypatch.setattr(EmailMessage, "send", lambda self, *a, **k: 1 / 0)
    assert _run_reminders_in(req, 7) == 0
    assert not ApprovalReminder.objects.filter(decision=decision).exists()
    monkeypatch.setattr(EmailMessage, "send", real)
    assert _run_reminders_in(req, 6) == 1
    assert "6 days left to appeal" in mail.outbox[0].subject


# --- The request page ------------------------------------------------------------------------


def test_the_owner_appeals_in_a_section_of_its_own(client, w):
    req, _ = _deny(w)
    client.force_login(w["owner"])
    url = reverse("arc_detail", args=[req.pk])
    page = client.get(url).content.decode()
    assert page.count('data-testid="wf-step-appeal"') == 1
    assert f"If you disagree: appeal by {services.long_date(req.appeal_due_on)}" in page
    assert "Why are you appealing?" in page and "30 days left." in page
    assert services.NO_WORK in page and 'data-testid="next-steps"' not in page
    main = page.index('data-testid="item-main"')
    appeal = page.index('data-testid="wf-step-appeal"')
    assert main < appeal < page.index("<h2>Decisions</h2>")  # first, full width
    # A reason is required.
    client.post(reverse("arc_action", args=[req.pk, "appeal"]), {"note": " "})
    req.refresh_from_db()
    assert req.state == ArcState.DENIED
    client.post(reverse("arc_action", args=[req.pk, "appeal"]), {"note": "Moved <b>back</b>"})
    req.refresh_from_db()
    assert req.state == ArcState.APPEAL
    page = client.get(url).content.decode()
    assert "Your appeal to the board" in page and "Moved &lt;b&gt;back&lt;/b&gt;" in page
    assert 'data-testid="wf-step-appeal"' not in page


def test_the_owner_never_loses_the_end_of_a_long_reason(client, w):
    req, _ = _deny(w)
    client.force_login(w["owner"])
    url = reverse("arc_action", args=[req.pk, "appeal"])
    client.post(url, {"note": "x" * 4001})
    req.refresh_from_db()
    assert req.state == ArcState.DENIED
    reason = "line\r\n" * 798 + "the end!"  # 3,998 characters as typed, 4,796 as sent
    client.post(url, {"note": reason})
    req.refresh_from_db()
    assert req.state == ArcState.APPEAL
    with system_access("t"):
        assert appeals.filed(req).note == reason.replace("\r\n", "\n")


def test_the_owner_sees_no_form_after_the_deadline(client, w):
    req, _ = _deny(w)
    ArcRequest.objects.unscoped("t").filter(pk=req.pk).update(
        appeal_due_on=timezone.localdate() - datetime.timedelta(days=1)
    )
    client.force_login(w["owner"])
    page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert 'data-testid="wf-step-appeal"' not in page
    with pytest.raises(WorkflowError):
        _appeal(w, req)


def test_the_board_and_staff_get_no_appeal_form(client, w):
    req, _ = _deny(w)
    for who in ("board", "reviewer", "manager"):
        client.force_login(w[who])
        page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
        assert 'data-testid="wf-step-appeal"' not in page


def test_another_homes_owner_never_reaches_the_appeal(client, w):
    req, _ = _deny(w)
    _appeal(w, req)
    client.force_login(make_member(lots=[LotFactory()]))
    assert client.get(reverse("arc_detail", args=[req.pk])).status_code == 404


# --- The board is told -----------------------------------------------------------------------


def _areas(user):
    return [i.detail for i in items_for(user) if i.area == "Architectural review"]


def test_the_board_is_asked_in_my_items_until_it_votes(client, w):
    community.set_rule(
        key="arc.appeal_approvals_required", value="2", citation="Declaration §9.5", actor=SYSTEM
    )
    make_member(board=True)
    own = make_member(board=True, lots=[w["lot"]])  # recused: their own home
    req, _ = _deny(w)
    _appeal(w, req)
    asked = "An owner appealed: read their reason and vote"
    assert asked in _areas(w["board"])
    assert asked not in _areas(own)
    assert asked not in _areas(w["manager"]) and asked not in _areas(w["reviewer"])
    client.force_login(w["board"])
    page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert "The owner&#x27;s appeal" in page or "The owner's appeal" in page
    assert "We will move it back" in page.split('data-testid="appeal-reason"')[1][:200]
    services.decide_appeal(
        req, outcome=ArcState.DENIED, reasons="No", citation="Declaration §9.3", actor=w["board"]
    )
    assert asked not in _areas(w["board"])


def test_the_board_members_who_may_decide_are_emailed(w):
    second = make_member(board=True)
    own = make_member(board=True, lots=[w["lot"]])
    req, _ = _deny(w)
    _appeal(w, req)
    mail.outbox.clear()
    appeals.send_board_email(req.pk)
    assert _to() == sorted([w["board"].email, second.email]) and own.email not in _to()
    message = mail.outbox[0]
    assert message.subject == f"[Board] Appeal to decide: ARC request #{req.pk}"
    assert appeals.appeal_link(req) in message.body
    assert "We will move it back" not in message.body
    services.decide_appeal(
        req, outcome=ArcState.DENIED, reasons="No", citation="Declaration §9.3", actor=w["board"]
    )
    mail.outbox.clear()
    assert appeals.send_board_email(req.pk) == 0 and mail.outbox == []


def test_the_board_job_is_saved_with_the_appeal(w, monkeypatch):
    from comms import tasks

    jobs = []
    monkeypatch.setattr(
        tasks, "send_arc_appeal_email", SimpleNamespace(defer=lambda **k: jobs.append(k))
    )
    req, _ = _deny(w)
    with pytest.raises(WorkflowError):
        _appeal(w, req, note="  ")
    assert jobs == []
    _appeal(w, req)
    assert jobs == [{"request_id": req.pk}]


def test_a_retry_after_one_failure_emails_only_who_was_missed(w, monkeypatch):
    from comms import notify as comms_notify

    make_member(board=True)
    req, _ = _deny(w)
    _appeal(w, req)
    calls = []
    real = comms_notify.mail_board

    def flaky(emails, **kw):
        calls.append(set(emails))
        if len(calls) == 1:
            raise ConnectionError
        return real(emails, **kw)

    monkeypatch.setattr(comms_notify, "mail_board", flaky)
    mail.outbox.clear()
    with pytest.raises(ConnectionError):
        appeals.send_board_email(req.pk)
    assert len(calls) == 2 and len(mail.outbox) == 1  # the other was still told


def test_one_login_is_asked_exactly_when_it_is_among_those_who_may_vote(w):
    """``may_decide`` (one login, few reads) and ``eligible_ids`` (everybody) never part."""
    own = make_member(board=True, lots=[w["lot"]])
    both = make_member(board=True, roles=[Role.ARC_REVIEWER])
    req = submitted(w)
    services.decide(
        req, outcome=ArcState.DENIED, reasons="Too tall", actor=both, citation="Declaration § 9.3"
    )
    req.refresh_from_db()
    people = [own, both, w["board"], w["reviewer"], w["manager"], w["owner"]]
    seen = {}
    for stage in ("review", "appeal"):
        for referred in ("", "review", "appeal"):
            req.referred_stage = referred
            ids = services.eligible_ids(req, stage)
            seen[stage, referred] = {p.pk for p in people if services.may_decide(p, req, stage)}
            assert seen[stage, referred] == ids & {p.pk for p in people}
    assert both.pk not in seen["appeal", ""] and both.pk in seen["appeal", "appeal"]
    assert all(own.pk not in ids for ids in seen.values())


def test_an_appealed_or_late_denial_is_not_reminded_about(w):
    """D-STILL-NEEDED."""
    from core import reminders

    req, decision = _deny(w)
    needed = reminders.ref("arc_appeal", decision.pk)
    assert reminders.needed(needed)
    after = timezone.now() + datetime.timedelta(days=400)
    with time_machine.travel(after, tick=False):
        assert not reminders.needed(needed)
    _appeal(w, req)
    assert not reminders.needed(needed)
