"""Catch-up #398: emails the mail service failed on, races between two people,
and money typed twice, in the operations area. Fictional data only."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
from django.core import mail
from django.core.mail.backends import smtp
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from community.models import ContactProfile
from community.tests.factories import LotFactory, make_member
from core.email import mail_tried
from core.scoping import system_access
from ledger import autopost
from ledger.models import AssessmentPostingCheck
from operations import capital_projects as cp
from operations import insurance_claims as ic
from operations import register, services, spending, volunteering
from operations import work_order_send as wos
from operations.demo_files import sample_pdf
from operations.models import (
    ComplianceItem,
    DisbursementRegisterSignature,
    RequestState,
    WorkOrder,
)
from operations.models_options import InsuranceMoney
from operations.tasks import MAIL_RETRY, MailNotSent
from operations.tests.test_disbursement_register import MONTH, _pay
from operations.tests.test_disbursement_register import w as reg_w  # noqa: F401
from operations.tests.test_finance_options import _claim, _on, _project, w  # noqa: F401
from operations.tests.test_invoice_spending import w as sp_w  # noqa: F401
from operations.tests.test_work_order_send import w as wo_w  # noqa: F401

pytestmark = pytest.mark.django_db


SMTP = "django.core.mail.backends.smtp.EmailBackend"
LOCMEM = "django.core.mail.backends.locmem.EmailBackend"


@pytest.fixture
def mail_up(settings, monkeypatch):
    """The real mail path (nothing patched inside it) to a mail server that refuses the
    connection; ``mail_up(True)``: from now on it answers."""
    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
    # What a service sends after the commit goes at once: the tests' transaction never ends.
    monkeypatch.setattr(transaction, "on_commit", lambda go, **kw: go())

    def refuse(self):
        raise ConnectionRefusedError

    monkeypatch.setattr(smtp.EmailBackend, "connection_class", property(refuse))

    def switch(up):
        settings.EMAIL_TRANSPORT_BACKEND = LOCMEM if up else SMTP

    switch(False)
    return switch


# --- Emails the mail service failed on ------------------------------------------------------


def test_what_became_of_the_emails_is_counted(mail_up):
    with mail_tried() as counts:
        mail.send_mail("A", "a", None, ["a@example.test"], fail_silently=True)
    assert counts.lost
    mail_up(True)
    with mail_tried() as counts:
        mail.send_mail("A", "a", None, ["a@example.test"], fail_silently=True)
    assert counts.sent == 1 and not counts.lost
    with mail_tried() as counts:
        pass
    assert not counts.lost  # nobody to tell is not a failure


@pytest.mark.parametrize("tried", [False, True])
def test_a_second_try_adds_no_second_digest_line(mail_up, tried):
    from comms.models import BoardDigestItem
    from comms.notify import mail_board

    now, digest = make_member(board=True), make_member(board=True)
    with system_access("t"):
        ContactProfile.objects.update_or_create(
            person=digest.person, defaults={"board_email_mode": "daily"}
        )
    for again in (False, True) if tried else (True,):  # new since the first try: told (#592)
        with mail_tried(again) as counts:
            mail_board([now.email, digest.email], subject="Turn open", body="x", area="Volunteers")
        assert counts.lost  # the one emailed at once was not reached
    with system_access("t"):
        assert BoardDigestItem.objects.count() == 1


def test_deadline_reminders_go_the_next_day_when_the_mail_failed(mail_up):
    board = make_member(board=True)
    due = datetime.date(2027, 5, 1)
    item = services.save_compliance_item(
        title="Insurance renewal",
        category="insurance",
        due_on=due,
        recurrence="annual",
        remind_days=30,
        actor=board,
    )
    with pytest.raises(MailNotSent):
        services.send_compliance_reminders(on=datetime.date(2027, 4, 5))
    with system_access("t"):
        item = ComplianceItem.objects.get(pk=item.pk)
    assert item.reminded_for is None
    mail_up(True)
    assert services.send_compliance_reminders(on=datetime.date(2027, 4, 6)) == 1
    assert services.send_compliance_reminders(on=datetime.date(2027, 4, 7)) == 0


def test_the_missed_month_email_is_tried_again_when_the_mail_failed(mail_up, monkeypatch):
    make_member(board=True)
    month = timezone.localdate().replace(day=1)
    missed = {
        "title": "Not posted",
        "reason_text": "The run did not happen",
        "month": month,
        "period": f"{month:%Y-%m}",
    }
    monkeypatch.setattr(autopost, "missed", lambda now=None: missed)
    assert autopost.check_and_alert() is False
    assert AssessmentPostingCheck.objects.get().emailed_at is None
    mail_up(True)
    # Another error on the way gives the month back too.
    with (
        mock.patch("comms.notify.send_now", side_effect=ValueError("stopped")),
        pytest.raises(ValueError, match="stopped"),
    ):
        autopost.check_and_alert()
    assert AssessmentPostingCheck.objects.get().emailed_at is None
    assert autopost.check_and_alert() is True
    assert autopost.check_and_alert() is False  # once a month


def test_volunteer_notices_are_recorded_only_once_they_were_sent(mail_up, monkeypatch):
    recorded = []
    monkeypatch.setattr(volunteering, "_record_notice", lambda *n: recorded.append(n) or True)

    def run(today):
        for kind in ("week_before", "day_before"):
            if volunteering._once(None, None, kind):
                mail_up(kind == "day_before")
                mail.send_mail("Turn", "x", None, ["a@example.test"], fail_silently=True)
        return 1

    monkeypatch.setattr(volunteering, "_send_reminders", run)
    with pytest.raises(MailNotSent):
        volunteering.send_reminders()
    assert [n[2] for n in recorded] == ["day_before"]


def test_only_a_mail_failure_is_tried_again_at_once():
    """Any other error stopped the run part-way: a second try would take digest lines for
    done that nobody made."""
    assert tuple(MAIL_RETRY.retry_exceptions) == (MailNotSent,)


def test_an_error_part_way_records_no_notice_nobody_got(mail_up, monkeypatch):
    recorded = []
    monkeypatch.setattr(volunteering, "_record_notice", lambda *n: recorded.append(n[2]) or True)
    mail_up(True)

    def run(today):
        for kind in ("week_before", "day_before"):
            volunteering._once(None, None, kind)
            if kind == "day_before":
                raise ValueError("stopped")
            mail.send_mail("Turn", "x", None, ["a@example.test"], fail_silently=True)

    monkeypatch.setattr(volunteering, "_send_reminders", run)
    with pytest.raises(ValueError, match="stopped"):
        volunteering.send_reminders()
    assert recorded == ["week_before"]


# --- Capital projects ------------------------------------------------------------------------


def test_a_budget_is_not_changed_while_the_board_approves(w):  # noqa: F811
    project = _project(w)
    stale = type(project).objects.get(pk=project.pk)
    cp.ask_approval(project, resolution_ref="R-1", actor=w["manager"])
    cp.approve(project, actor=w["board"])
    with pytest.raises(cp.ProjectError):
        cp.update(stale, budget_cents=999_000, actor=w["manager"])
    project.refresh_from_db()
    assert project.budget_cents == 100_000


def test_a_change_order_never_takes_the_budget_below_zero(w):  # noqa: F811
    project = _project(w)
    cp.ask_approval(project, resolution_ref="R-1", actor=w["manager"])
    cp.approve(project, actor=w["board"])
    cp.change_state(project, "start", actor=w["manager"])
    one = cp.propose_change(project, amount_cents=-60_000, reason="Less stone", actor=w["manager"])
    two = cp.propose_change(project, amount_cents=-60_000, reason="No lights", actor=w["manager"])
    assert cp.decide_change(one, decision="approve", actor=w["board"]) == "approved"
    with pytest.raises(cp.ProjectError, match="below zero"):
        cp.decide_change(two, decision="approve", actor=w["board"])
    assert cp.decide_change(two, decision="decline", actor=w["board"], note="Too low")


def test_an_invalid_project_form_saves_nothing_and_says_why(client, w):  # noqa: F811
    _on("capital_projects")
    project = _project(w)
    client.force_login(w["manager"])
    page = client.post(
        reverse("capital_project_detail", args=[project.pk]),
        {"do": "update", "title": "", "budget": "abc"},
        follow=True,
    )
    assert "Nothing was saved." in page.content.decode()
    project.refresh_from_db()
    assert project.title == "Entrance sign" and project.budget_cents == 100_000


# --- Insurance claims ------------------------------------------------------------------------


def test_a_closed_claim_is_not_changed_from_an_older_page(w):  # noqa: F811
    claim = _claim(w)
    stale = type(claim).objects.get(pk=claim.pk)
    type(claim).objects.filter(pk=claim.pk).update(state="closed")
    with pytest.raises(ic.ClaimError, match="Reopen"):
        ic.update(stale, actor=w["manager"], claim_number="X-1")
    with pytest.raises(ic.ClaimError, match="Reopen"):
        ic.record_money(
            stale,
            kind=InsuranceMoney.RECEIVED,
            amount_cents=100,
            on=timezone.localdate(),
            actor=w["manager"],
        )


def test_the_same_money_sent_twice_is_recorded_once(w):  # noqa: F811
    claim = _claim(w)
    money = {
        "kind": InsuranceMoney.RECEIVED,
        "amount_cents": 50_000,
        "on": timezone.localdate(),
        "actor": w["manager"],
    }
    ic.record_money(claim, reference="Check 11", **money)
    with pytest.raises(ic.ClaimError, match="a moment ago"):
        ic.record_money(claim, reference="Check 11", **money)
    ic.record_money(claim, reference="Check 12", **money)
    assert claim.money.count() == 2
    # Taken off again: typing it once more is no repeat.
    ic.record_money(claim, reference="Check 11", **{**money, "amount_cents": -50_000})
    ic.record_money(claim, reference="Check 11", **money)
    assert claim.money.count() == 4


def test_a_typed_receipt_is_found_once_for_its_deposit(w):  # noqa: F811
    claim = _claim(w)
    typed = ic.record_money(
        claim,
        kind=InsuranceMoney.RECEIVED,
        amount_cents=50_000,
        on=timezone.localdate(),
        actor=w["manager"],
    )
    assert ic._typed_before(claim, 50_000, typed.on).pk == typed.pk
    assert ic._typed_before(claim, 40_000, typed.on) is None
    # Another payment of the same amount, months later, is not that receipt.
    later = typed.on + datetime.timedelta(days=90)
    assert ic._typed_before(claim, 50_000, later) is None
    # Taken back weeks later: a correction carries the day it was made.
    InsuranceMoney.objects.create(
        claim=claim,
        kind=InsuranceMoney.RECEIVED,
        amount_cents=-50_000,
        on=typed.on + datetime.timedelta(days=30),
        reference="Typed by mistake",
        recorded_by=w["manager"],
    )
    assert ic._typed_before(claim, 50_000, typed.on) is None


def test_a_reopened_claim_with_its_offer_accepted_can_be_closed(w):  # noqa: F811
    claim = _claim(w)
    with mock.patch.object(ic, "offer_status", return_value="pending"):
        assert ic.available_steps(claim, w["board"])
    offer = ic.record_offer(claim, amount_cents=50_000, note="", actor=w["manager"])
    assert ic.may_accept(offer, w["board"])
    type(claim).objects.filter(pk=claim.pk).update(state="under_review")
    claim.refresh_from_db()
    assert "close" not in [a for a, _l, _n in ic.available_steps(claim, w["board"])]
    with mock.patch.object(ic, "offer_status", return_value="accepted"):
        assert not ic.may_accept(offer, w["board"])  # nothing left to accept in My items
        assert "close" in [a for a, _l, _n in ic.available_steps(claim, w["board"])]
        closed = ic.change_state(claim, "close", actor=w["board"], note="Paid before")
    assert closed.state == "closed"


# --- The Treasurer's register ----------------------------------------------------------------


def test_the_sign_button_shows_only_to_who_may_sign(reg_w):  # noqa: F811
    payments = [_pay(reg_w, 12_500)]
    assert register.may_sign(reg_w["treasurer"], MONTH, payments)
    assert not register.may_sign(reg_w["owner"], MONTH, payments)


def test_a_signature_never_stands_without_its_audit_line(reg_w):  # noqa: F811
    _pay(reg_w, 12_500)
    with (
        mock.patch.object(register, "record_event", side_effect=RuntimeError("audit down")),
        pytest.raises(RuntimeError),
    ):
        register.sign(MONTH, actor=reg_w["treasurer"])
    assert not DisbursementRegisterSignature.objects.exists()


# --- Requests, work orders and deadlines -----------------------------------------------------


def test_a_request_and_its_work_order_are_made_together(wo_w):  # noqa: F811
    lot = LotFactory()
    owner = make_member(lots=[lot])
    req = services.submit_request(
        lot=lot, request_type="maintenance", subject="Curb", description="Broken.", actor=owner
    )
    before = WorkOrder.objects.count()
    with (
        mock.patch.object(services.OWNER_REQUEST, "apply", side_effect=RuntimeError("lost")),
        pytest.raises(RuntimeError),
    ):
        services.request_to_work_order(req, actor=wo_w["board"])
    assert WorkOrder.objects.count() == before
    wo = services.request_to_work_order(req, actor=wo_w["board"])
    assert req.work_order_id == wo.pk and req.state != RequestState.SUBMITTED


def test_an_estimate_needs_its_own_quote_scanned(sp_w):  # noqa: F811
    wo = services.create_work_order(
        title="Fix the pump", vendor=sp_w["vendor"], actor=sp_w["manager"]
    )
    estimate = spending.record_estimate(
        wo, amount_cents=50_000, quote=sample_pdf("quote.pdf"), actor=sp_w["manager"]
    )
    assert spending.has_clean_quote(wo)
    # An older quote passed, this estimate's own has not yet.
    with (
        mock.patch.object(wos, "_quote_for", return_value=None),
        pytest.raises(spending.SpendingError, match="has not passed"),
    ):
        spending.approve_estimate(estimate, actor=sp_w["b1"])
    with mock.patch.object(wos, "_quote_for", return_value=None):
        reason = spending.estimate_block_reason(estimate, sp_w["b1"])
        assert reason == spending.QUOTE_WAITING
        (item,) = spending.approval_items(sp_w["b1"])
        assert "malware scan" in item.detail
        # One that will never pass is for the manager to record again, not to approve.
        with mock.patch.object(wos, "quote_refused", return_value=True):
            assert spending.estimate_block_reason(estimate, sp_w["b1"]) == spending.QUOTE_REFUSED
            assert spending.approval_items(sp_w["b1"]) == []
            with pytest.raises(spending.SpendingError, match="clean file"):
                spending.approve_estimate(estimate, actor=sp_w["b1"])
    assert not wos.quote_refused(estimate)
    spending.approve_estimate(estimate, actor=sp_w["b1"])
    assert spending.approved_estimate(wo) == estimate


def test_the_address_is_saved_only_for_a_work_order_that_left(client, wo_w):  # noqa: F811
    services.set_work_order_vendor(wo_w["wo"], wo_w["bare"], actor=wo_w["board"])
    client.force_login(wo_w["board"])
    client.post(
        reverse("work_order_send", args=[wo_w["wo"].pk]),
        {"to_address": "roof@example.test", "save_email": "1"},
    )
    wo_w["bare"].refresh_from_db()
    assert wo_w["bare"].email == "roof@example.test"
    assert len(mail.outbox) == 1


def test_a_date_left_alone_keeps_its_day_of_the_month():
    board = make_member(board=True)
    values = {
        "title": "Pool permit",
        "category": "insurance",
        "recurrence": "monthly",
        "remind_days": 10,
        "actor": board,
    }
    item = services.save_compliance_item(due_on=datetime.date(2027, 1, 31), **values)
    item = services.complete_compliance_item(item, actor=board)
    assert item.due_on == datetime.date(2027, 2, 28)
    values["title"] = "Pool permit renewal"
    item = services.save_compliance_item(item=item, due_on=item.due_on, **values)
    item = services.complete_compliance_item(item, actor=board)
    assert item.due_on == datetime.date(2027, 3, 31)
