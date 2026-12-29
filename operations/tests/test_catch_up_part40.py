"""Catch-up #592, #617 and #619: work orders, edit forms, claims, services' bills, bank
lines, charge-backs, reminders. Fictional data only."""
# ruff: noqa: F811 (other files' own fixtures are imported)

from __future__ import annotations

import datetime
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from comms import papermail_views
from comms.models import BoardDigestItem, DigestItem, HeldOutcome, HeldPayload, HeldRelease
from comms.notify import send_update
from comms.tests.test_mailhold import production  # noqa: F401
from community.models import CommonArea, ContactProfile
from community.tests.factories import make_member
from core import locks
from core.email import mail_tried
from core.scoping import system_access
from ledger import double_payments
from ledger.bankfeeds import imports
from ledger.bankfeeds import services as bank
from ledger.books import funds
from ledger.models_adjustments import ChargeBack
from ledger.tests.test_catch_up_part35_bank import _close_month, _import, _reopen
from ledger.tests.test_catch_up_part35_bank import w as bank_w  # noqa: F401
from ledger.tests.test_chargebacks import _propose
from ledger.tests.test_chargebacks import w as cb_w  # noqa: F401
from ledger.tests.test_double_payments import _dues, _outside, _portal, _refund
from ledger.tests.test_double_payments import w as dp_w  # noqa: F401
from ledger.tests.test_finextras import TODAY, _line
from ledger.tests.test_finextras import w as fx_w  # noqa: F401
from operations import insurance_claims as ic
from operations import service_invoices as si
from operations import spending, volunteering
from operations import work_order_send as wos
from operations.demo_files import sample_pdf
from operations.models import ServiceInvoice, Vendor, WorkOrder, WorkOrderSend
from operations.models_options import InsuranceMoney
from operations.tests import test_service_invoices as svc
from operations.tests.test_catch_up_part36 import mail_up  # noqa: F401
from operations.tests.test_finance_options import _claim, _on, _project, w  # noqa: F401
from operations.tests.test_invoice_spending import w as sp_w  # noqa: F401
from operations.tests.test_service_invoices import _bill, _enter, _rule, _typed
from operations.tests.test_service_invoices import w as svc_w  # noqa: F401
from operations.tests.test_work_order_send import w as wo_w  # noqa: F401

pytestmark = pytest.mark.django_db


# --- Work orders and the message hold ----------------------------------------------------------


def _held_send(wo_w):
    sent = wos.send_to_vendor(wo_w["wo"], actor=wo_w["board"])
    assert sent.held and WorkOrderSend.objects.get().held_message
    return sent


def _page(client, wo_w) -> str:
    client.force_login(wo_w["board"])
    return client.get(reverse("work_order_detail", args=[wo_w["wo"].pk])).content.decode()


def test_a_held_work_order_never_reads_as_sent(client, wo_w, production):
    _held_send(wo_w)
    page = _page(client, wo_w)
    assert "not sent yet" in page and "waits in the message hold until launch" in page
    held = HeldPayload.objects.unscoped("t").get().held
    release = HeldRelease.objects.create(choice="all", chosen=1, decided_by=wo_w["board"])
    HeldOutcome.objects.create(held=held, release=release, outcome="released")
    assert "not sent yet" not in _page(client, wo_w)


def test_a_held_work_order_the_board_did_not_send_says_so(client, wo_w, production):
    _held_send(wo_w)
    held = HeldPayload.objects.unscoped("t").get().held
    HeldOutcome.objects.create(held=held, outcome="expired")
    assert "send it again" in _page(client, wo_w)


@pytest.mark.parametrize("fate", ["lost", "waiting"])
def test_a_work_order_the_vendor_never_got_is_not_replaced(sp_w, monkeypatch, fate):
    wo = WorkOrder.objects.create(
        title="Fix the pump", vendor=sp_w["vendor"], requested_by=sp_w["manager"]
    )
    estimate = mock.Mock(pk=2, approvals=mock.MagicMock())
    estimate.approvals.order_by.return_value.first.return_value = None
    monkeypatch.setattr(spending, "approved_estimate", lambda wo: estimate)
    monkeypatch.setattr(spending, "latest_estimate", lambda wo: estimate)
    monkeypatch.setattr(wos, "_quote_for", lambda est: None)
    monkeypatch.setattr("comms.mailhold.held_fate", lambda ids: dict.fromkeys(ids, fate))
    sent = mock.Mock(held_message=7, estimate_id=1)
    rows = mock.Mock()
    rows.filter.return_value.order_by.return_value = [sent]
    monkeypatch.setattr(wos.WorkOrderSend, "objects", rows)
    assert (wos.send_plan(wo).replaces is sent) is (fate == "waiting")


def test_a_work_order_too_large_for_the_hold_is_said_at_once(client, wo_w, production, monkeypatch):
    monkeypatch.setattr("comms.mailhold_release.MAX_BYTES", 10)
    client.force_login(wo_w["board"])
    page = client.post(
        reverse("work_order_send", args=[wo_w["wo"].pk]), follow=True
    ).content.decode()
    assert "was not sent to" in page and "did not keep it" in page


def test_a_work_order_that_went_out_reads_as_sent(client, wo_w):
    wos.send_to_vendor(wo_w["wo"], actor=wo_w["board"])
    assert WorkOrderSend.objects.get().held_message is None
    assert "not sent yet" not in _page(client, wo_w)


def test_whoever_recorded_a_refused_quote_is_told(sp_w):
    from operations import services

    wo = services.create_work_order(
        title="Fix the pump", vendor=sp_w["vendor"], actor=sp_w["manager"]
    )
    spending.record_estimate(
        wo, amount_cents=50_000, quote=sample_pdf("quote.pdf"), actor=sp_w["manager"]
    )
    assert spending.refused_quote_items(sp_w["manager"]) == []
    with mock.patch.object(wos, "quote_refused", return_value=True):
        (item,) = spending.refused_quote_items(sp_w["manager"])
        assert "Record a quote again" in item.title and "$500.00" in item.detail
        assert spending.refused_quote_items(sp_w["b1"]) == []  # someone else's quote


# --- Edit forms opened earlier ------------------------------------------------


def _form(page) -> dict:
    """What the browser sends for the page's edit form, hidden first values too."""
    import re

    html = page.content.decode()
    part = html[html.index('name="do" value="update"') :]
    part = part[: part.index("</form>")]
    data: dict = {"do": "update"}
    for tag in re.findall(r"<input[^>]*>", part):
        name = re.search(r' name="([^"]+)"', tag)
        value = re.search(r' value="([^"]*)"', tag)
        if name is None or ("checkbox" in tag and " checked" not in tag):
            continue
        data.setdefault(name[1], value[1] if value else "on" if "checkbox" in tag else "")
    areas = r'<textarea[^>]* name="([^"]+)"[^>]*>\s*(.*?)</textarea>'
    data |= dict(re.findall(areas, part, re.S))
    for name, options in re.findall(r'<select[^>]* name="([^"]+)"[^>]*>(.*?)</select>', part, re.S):
        chosen = re.search(r'<option value="([^"]*)" selected', options)
        if chosen:
            data[name] = chosen[1]
    return data


def test_an_older_project_form_never_undoes_a_newer_change(client, w):
    from operations import capital_projects as cp

    _on("capital_projects")
    project = _project(w)
    client.force_login(w["manager"])
    url = reverse("capital_project_detail", args=[project.pk])
    data = _form(client.get(url))
    cp.update(
        project,
        actor=w["board"],
        title="Entrance sign and lights",
        percent_complete=40,
        owner_visible=True,
    )
    client.post(url, {**data, "description": "Two posts"})
    project.refresh_from_db()
    assert project.description == "Two posts" and project.title == "Entrance sign and lights"
    assert project.percent_complete == 40 and project.owner_visible
    before = project.events.count()
    client.post(url, _form(client.get(url)))  # nothing changed: nothing recorded
    assert project.events.count() == before
    client.post(url, {**_form(client.get(url)), "percent_complete": "55", "owner_visible": ""})
    project.refresh_from_db()
    assert project.percent_complete == 55


def test_an_older_claim_form_never_undoes_a_newer_change(client, w):
    _on("insurance_claims")
    claim = _claim(w)
    client.force_login(w["manager"])
    url = reverse("insurance_claim_detail", args=[claim.pk])
    data = _form(client.get(url))
    ic.update(claim, actor=w["board"], claim_number="FM-22", estimate_cents=150_000)
    client.post(url, {**data, "location": "Lakeview gate"})
    claim.refresh_from_db()
    assert (claim.claim_number, claim.location) == ("FM-22", "Lakeview gate")
    assert claim.estimate_cents == 150_000
    # A common area retired since stays on it.
    area = CommonArea.objects.create(name="Fictional basin", kind="stormwater")
    type(claim).objects.filter(pk=claim.pk).update(common_area=area)
    CommonArea.objects.filter(pk=area.pk).update(active=False)
    client.post(url, {**_form(client.get(url)), "location": "Hillcrest gate"})
    claim.refresh_from_db()
    assert (claim.common_area, claim.location) == (area, "Hillcrest gate")
    data = _form(client.get(url))
    client.post(url, {**data, "estimate_cents": ""})  # emptied on purpose
    claim.refresh_from_db()
    assert claim.estimate_cents is None and claim.claim_number == "FM-22"


# --- Insurance money ----------------------------------------------------------


@pytest.mark.parametrize(
    ("typed", "bank_says", "same"),
    [
        ("Check #1042", "1042", True),
        ("Check 1042", "Check 1043", False),
        ("Check 1042", "", True),
        ("Check 1042, 5/3", "1042", True),
        ("Check 1042 dated 5/3/2026", "Check 1099 dated 5/9/2026", False),
        ("Check 1042, May 3 2026", "Check 1099, May 9 2026", False),
        ("", "Check 1042", True),
        ("First part", "first  part", True),
        ("Check 1042, claim 887766", "1042", True),
        ("Check 1042, claim 887766", "Check no. 1042, deposit 998877", True),
        ("Check 1042, claim 887766", "Check 1043, claim 887766", False),
        ("Check 12-20-2026 #1042", "Check 1042", True),
        ("Check 1 of 2, no. 1042", "Check 1042", True),
    ],
)
def test_another_check_of_the_same_amount_is_other_money(w, typed, bank_says, same):
    claim, today = _claim(w), timezone.localdate()
    ic.record_money(
        claim,
        kind=InsuranceMoney.RECEIVED,
        amount_cents=50_000,
        on=today,
        reference=typed,
        actor=w["manager"],
    )
    assert (ic._typed_before(claim, 50_000, today, bank_says) is not None) is same


def test_two_checks_of_one_day_each_linked_to_their_deposit_count_once(w):
    claim, today = _claim(w), timezone.localdate()
    say = {"kind": InsuranceMoney.RECEIVED, "amount_cents": 50_000, "on": today}
    for check in ("Check 1042", "Check 1043"):
        ic.record_money(claim, **say, reference=check, actor=w["manager"])
    for check in ("1042", "1043"):
        typed = ic._typed_before(claim, 50_000, today, check)
        assert typed is not None and typed.reference == f"Check {check}"
        InsuranceMoney.objects.create(
            claim=claim,
            kind=InsuranceMoney.RECEIVED,
            amount_cents=-50_000,
            on=today,
            reference=ic._linked_words(typed),
            recorded_by=w["manager"],
        )
    assert ic._typed_before(claim, 50_000, today, "1042") is None


# --- Reminders tried again ------------------------------------------------------------------------


def test_a_notice_tried_again_next_day_is_in_the_digest_once(mail_up):
    digest = make_member(board=True)
    with system_access("t"):
        ContactProfile.objects.update_or_create(
            person=digest.person, defaults={"board_email_mode": "daily"}
        )
    from django.core.cache import cache

    from comms.notify import mail_board

    cache.clear()
    say = {"subject": "Turn open", "body": "x", "area": "Volunteers"}
    for _ in range(2):
        with mail_tried():
            mail_board([digest.email], **say)
    with mail_tried(True):
        mail_board([digest.email], **{**say, "subject": "Another turn"})
    with system_access("t"):
        assert BoardDigestItem.objects.count() == 2
        BoardDigestItem.objects.all().delete()  # the digest went out
    with mail_tried():
        mail_board([digest.email], **say)
    with system_access("t"):
        assert not BoardDigestItem.objects.exists()
    mail_board([digest.email], **say)  # said twice by a person: not a try
    with system_access("t"):
        assert BoardDigestItem.objects.count() == 1


def test_a_phone_notification_goes_once_for_the_tries_of_a_notice(mail_up, monkeypatch):
    from django.core.cache import cache

    cache.clear()
    pushed = []
    monkeypatch.setattr("comms.notify._push", lambda emails, **kw: pushed.append(kw["subject"]))
    tries = [("Turn open", "Sat"), ("Turn open", "Sat"), ("Turn open", "Sun"), ("Another", "x")]
    for subject, body in tries:
        with mail_tried(True):
            send_update({"a@example.test"}, subject=subject, body=body, link="/x/")
    assert pushed == ["Turn open", "Turn open", "Another"]  # two days are two notices
    with system_access("t"):
        assert not DigestItem.objects.exists()


def test_a_notice_tried_again_goes_only_to_the_phones_it_had_not_reached(mail_up, monkeypatch):
    from django.core.cache import cache

    from core.email import mail_about

    cache.clear()
    pushed = []
    monkeypatch.setattr("comms.notify._push", lambda emails, **kw: pushed.append(list(emails)))
    say = {"subject": "Turn open", "body": "Sat", "link": "/x/"}
    a, b, c = (f"{x}@example.test" for x in "abc")
    for who in ({a, b}, {a}, {a, c}):
        with mail_tried(True):
            send_update(who, **say)
    assert pushed == [[a, b], [c]]
    with mail_tried(True), mail_about("arc_started", "7.3"):  # the next round is another notice
        send_update({a}, **say)
    assert pushed[-1] == [a] and len(pushed) == 3


def test_two_runs_of_the_reminders_never_send_one_twice(monkeypatch):
    ran = []
    monkeypatch.setattr(volunteering, "_send_reminders", lambda today: ran.append(1) or 1)

    class Busy:
        def __enter__(self):
            return False

        def __exit__(self, *exc):
            return False

    with mock.patch.object(locks, "held_alone", return_value=Busy()):
        assert volunteering.send_reminders() == 0 and not ran
    assert volunteering.send_reminders() == 1 and ran


# --- Services' bills ------------------------------------------------------------------------------


def test_a_held_bill_that_credits_covered_is_closed_without_an_invoice(client, svc_w):
    _typed(svc_w, Vendor.objects.create(name="Twilio"))
    bill = _bill()
    _rule(svc_w)
    bill.amount_micros = 0
    bill.save()
    row = ServiceInvoice.objects.get()
    with pytest.raises(si.ServiceInvoiceError, match="changed this bill"):
        _enter(row, actor=svc_w["board2"])
    row.refresh_from_db()
    row = _enter(row, actor=svc_w["board2"])
    assert row.state == "nothing" and row.invoice is None
    si.enter_all()
    assert ServiceInvoice.objects.get().state == "nothing" and not si.held(svc_w["board"])


def test_a_held_bill_names_the_vendor_and_line_it_would_use(svc_w):
    _typed(svc_w, Vendor.objects.create(name="Twilio"))
    _bill()
    _rule(svc_w)
    (row,) = si.held(svc_w["board"])
    assert (row["vendor"], row["category"]) == ("Twilio", "Software")


def test_a_cloudflare_bill_that_never_gets_its_period_is_said(svc_w, monkeypatch):
    _bill("cloudflare", dollars="5.00")
    rule = _rule(svc_w, "cloudflare")
    rule.refresh_from_db()
    late = si._last_day(svc.NOV) + si.NO_PERIOD_AFTER + datetime.timedelta(days=1)
    real = si.timezone.localdate
    for day, said in ((si._last_day(svc.NOV), False), (late, True)):
        monkeypatch.setattr(si.timezone, "localdate", lambda *a, day=day: day)
        si.enter_all()
        rule.refresh_from_db()
        assert ("no billing period" in str(vars(rule))) is said
    assert not ServiceInvoice.objects.exists()
    assert si.entered_by_portal(rule.vendor) and si.working()  # the other months go on
    monkeypatch.setattr(si.timezone, "localdate", real)
    _typed(svc_w, rule.vendor, cents=500)
    monkeypatch.setattr(si.timezone, "localdate", lambda *a: late)
    si.enter_all()
    rule.refresh_from_db()
    assert not rule.trouble  # entered by hand, as it asked


def test_one_typed_invoice_answers_for_one_month_without_a_period(svc_w, monkeypatch):
    october = datetime.date(2026, 10, 1)
    _bill("cloudflare", month=october, dollars="5.00")
    _bill("cloudflare", dollars="7.00")
    rule = _rule(svc_w, "cloudflare")
    si.ServiceInvoiceRule.objects.filter(pk=rule.pk).update(first_month=october)
    _typed(svc_w, rule.vendor, day=svc.NOV + datetime.timedelta(days=1), cents=500)
    late = si._last_day(svc.NOV) + si.NO_PERIOD_AFTER + datetime.timedelta(days=1)
    monkeypatch.setattr(si.timezone, "localdate", lambda *a: late)
    si.enter_all()
    rule.refresh_from_db()
    assert "November" in rule.trouble  # October's own invoice says nothing about November


def test_another_vendors_bill_is_never_filed_as_postgrids():
    from comms import postgrid_trueup as trueup

    for name, refused in (("PostGrid Inc.", False), ("", False), ("Acorn Lawns", True)):
        bill = mock.Mock(vendor_name=name)
        if refused:
            with pytest.raises(trueup.TrueUpError, match="Acorn Lawns"):
                papermail_views._postgrids_own(bill)
        else:
            papermail_views._postgrids_own(bill)


# --- Bank lines, double payments, charge-backs ----------------------------------------------------


def test_an_earlier_primary_accounts_lines_are_still_looked_through(fx_w):
    old, new = TODAY - datetime.timedelta(days=300), TODAY - datetime.timedelta(days=30)
    _line(fx_w["op"], old, 100)
    _line(fx_w["op"], TODAY, 100)
    _line(fx_w["rs"], new, 100)
    from ledger.books.models import BankAccountSetup

    was, now = (BankAccountSetup.objects.get(connection=fx_w[k]) for k in ("op", "rs"))
    assert was.is_primary
    funds.save_account(
        fx_w["rs"],
        fund="operating",
        gl_account="1015",
        is_primary=True,
        opening_balance_cents=now.opening_balance_cents,
        actor=fx_w["board"],
    )
    was.refresh_from_db()
    assert was.was_primary and not was.is_primary
    assert bank.lines_from() == old  # payouts before the change landed there
    assert bank.lines_through() == new  # and none after it


def test_accounts_that_were_primary_before_the_update_are_known(fx_w):
    from importlib import import_module

    from django.apps import apps

    from ledger.books.models import BankAccountSetup

    was = BankAccountSetup.objects.get(connection=fx_w["op"])
    was.is_primary = False
    was.save()
    import_module("ledger.migrations.0094_catch_up_part40").earlier_primaries(apps, None)
    marked = BankAccountSetup.objects.filter(was_primary=True)
    assert list(marked) == [was]


def test_a_refund_is_never_used_up_by_a_month_not_flagged(dp_w):
    w, day = dp_w, dp_w["day"]
    nxt = (day + datetime.timedelta(days=32)).replace(day=1)
    # Too much paid in two different amounts from outside: over, but not flagged.
    _dues(w["lot_a"], day)
    _outside(w, w["lot_a"], day, cents=4000)
    _outside(w, w["lot_a"], day, cents=5000, method="check")
    assert double_payments.flags() == []
    _dues(w["lot_a"], nxt)
    _outside(w, w["lot_a"], nxt)
    _portal(w["lot_a"], nxt, w["owner_a"])
    assert len(double_payments.flags()) == 1
    _refund(w["lot_a"], nxt, 4500)
    assert double_payments.flags() == []


def test_two_forms_are_two_costs_and_one_form_sent_twice_is_one(client, cb_w):
    one = _propose(cb_w, form_key="a1")
    assert _propose(cb_w, form_key="a1").pk == one.pk
    assert _propose(cb_w, form_key="b2").pk != one.pk
    client.force_login(cb_w.board)
    url = reverse("lot_chargeback", args=[cb_w.lot_a.pk])
    keys = {client.get(url).context["form_key"] for _ in range(2)}
    assert len(keys) == 2
    assert ChargeBack.objects.unscoped("t").count() == 2


def test_a_line_left_out_never_uses_up_the_one_another_repeats(client, bank_w):
    w, day = bank_w, "2026-10-05"
    from ledger.bankfeeds.base import TransactionInfo

    csv = f"Date,Description,Amount\n{day},FIRST,5.00\n{day},SECOND,5.00\n".encode()
    closed = _close_month(10)
    imp = _import(w, csv)
    first, second = imp.lines.order_by("row")
    imports.set_included(imp, [first.pk], actor=w["board"])
    imports.set_included(imp, [], actor=w["board"])  # left out by a person
    line = TransactionInfo("sfin:1", datetime.date(2026, 10, 5), 500, "CARD 5", "")
    bank.store_lines(w["conn"], [line], source="simplefin", actor=w["board"])
    _reopen(w, closed)
    assert imports.recheck_closed_months(imp) == 0
    second.refresh_from_db()
    assert second.duplicate_kind == "possible" and not second.include
    client.force_login(w["board"])
    page = client.get(reverse("bank_import_review", args=[imp.pk])).content.decode()
    assert 'data-testid="left-out"' in page and "1 line is not checked" in page


def test_a_line_already_marked_keeps_the_one_it_repeats_once_the_month_reopens(bank_w):
    w = bank_w
    from ledger.bankfeeds.base import TransactionInfo

    closed = _close_month(10)
    line = TransactionInfo("sfin:1", datetime.date(2026, 10, 5), 500, "SAME", "")
    bank.store_lines(w["conn"], [line], source="simplefin", actor=w["board"])
    csv = b"Date,Description,Amount\n2026-10-05,SAME,5.00\n2026-10-05,SAME,5.00\n"
    imp = _import(w, csv)
    first, second = imp.lines.order_by("row")
    assert first.duplicate_of_id and second.duplicate_of_id is None
    _reopen(w, closed)
    assert imports.recheck_closed_months(imp) == 1
    first.refresh_from_db()
    second.refresh_from_db()
    assert (first.include, second.include, second.duplicate_of_id) == (False, True, None)
