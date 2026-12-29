"""Invoices entered from the outside services' real bills (D-SERVICE-INVOICES), and PostGrid's
month and total filled in from its uploaded bill. Made-up figures; no provider is asked."""

from __future__ import annotations

import datetime
import io

import pytest
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone
from pypdf import PdfReader

from audit.models import AuditEvent
from comms import papermail_views, postgrid_trueup
from comms.models import PostGridTrueUp
from community.models import BoardSeat, Role
from community.tests.factories import LotFactory, make_member
from core import ai, my_items
from core.models import ServiceBill
from core.scoping import system_access
from documents import attachments as attachments_mod
from documents.models import ScanResult
from operations import service_invoices as si
from operations import services
from operations.demo_files import text_pdf
from operations.models import (
    BillReading,
    ExpenseCategory,
    Invoice,
    ReimbursementClaim,
    ServiceBilling,
    ServiceInvoice,
    ServiceInvoiceRule,
    Vendor,
)
from operations.onboarding_models import OnboardingRound

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]
FIXED_DAY = datetime.date(2026, 12, 22)
DEC, NOV, OCT = (datetime.date(2026, m, 1) for m in (12, 11, 10))
NOV_30 = datetime.date(2026, 11, 30)


@pytest.fixture
def w():
    return {
        "board": make_member(board=True),
        "board2": make_member(board=True),
        "manager": make_member(roles=[Role.MANAGER]),
        "sysadmin": make_member(roles=[Role.SYSADMIN]),
        "auditor": make_member(roles=[Role.AUDITOR]),
        "owner": make_member(lots=[LotFactory()]),
        "cat": ExpenseCategory.objects.create(code="6155", name="Software"),
    }


def _bill(service="twilio", month=NOV, dollars="3.10", final=True):
    return ServiceBill.objects.create(
        service=service,
        month=month,
        amount_micros=round(float(dollars) * 1_000_000),
        final=final,
        read_at=timezone.now(),
    )


def _billed_after(w, service="twilio"):
    """D-SERVICE-TOPUPS: first the board says the service bills it afterward."""
    ServiceBilling.objects.get_or_create(
        service=service, defaults={"how": "after", "first_month": NOV, "set_by": w["board"]}
    )


def _rule(w, service="twilio", **over):
    mine = si.suggested_vendor(service) if service in si.VENDORS else None
    if mine is None and service in si.VENDORS and not {"add_vendor", "vendor_id"} & set(over):
        mine = Vendor.objects.create(name=si.VENDORS[service])
    vendor = {"vendor_id": mine.pk} if mine else {"add_vendor": True}
    if "vendor_id" in over:
        vendor = {}
    if service in si.VENDORS:
        _billed_after(w, service)
    fields = {"category_id": w["cat"].pk, "actor": w["board"], **vendor, **over}
    return si.set_rule(service, **fields)


def _same(row, dup, **who):
    return si.decide(row.pk, same_as=f"invoice:{dup.pk}", cents=row.amount_cents, **who)


def _enter(row, **who):
    return si.decide(row.pk, cents=row.amount_cents, **who)


def _typed(w, vendor, *, number="T-1", cents=310, day=NOV_30):
    return services.create_invoice(
        vendor=vendor,
        number=number,
        invoice_date=day,
        amount_cents=cents,
        category=w["cat"],
        actor=w["manager"],
    )


# --- What is entered ---------------------------------------------------------------------------


def test_a_closed_months_real_bill_becomes_one_coded_invoice_waiting_for_the_board(w):
    _bill(dollars="3.105")
    _rule(w)
    inv = Invoice.objects.get()
    assert (inv.vendor.name, inv.number) == ("Twilio", "TWILIO-2026-11")
    assert (inv.amount_cents, inv.category, inv.invoice_date) == (311, w["cat"], NOV_30)
    assert inv.state == "pending_approval" and inv.required_approvals >= 1
    assert inv.entered_by == w["board"] and "November 2026" in inv.description
    si.enter_all()
    assert Invoice.objects.count() == 1
    event = AuditEvent.objects.get(action="invoice.service_bill")
    assert event.metadata["state"] == "entered" and event.metadata["amount_cents"] == 311


def test_the_invoice_carries_what_the_service_reported(w):
    bill = _bill(dollars="3.10")
    bill.lines = [["Text <b>messages", 2_900_000], ["Other", 200_000]]
    bill.save()
    _rule(w)
    att = attachments_mod.attachments_for(Invoice.objects.get()).get()
    with att.file.open("rb") as handle:
        data = handle.read()
    text = " ".join(p.extract_text() for p in PdfReader(io.BytesIO(data)).pages)
    for words in ("What Twilio reported for November 2026", "not Twilio's own invoice"):
        assert words in " ".join(text.split())
    assert "Generated from the portal on Dec 22, 2026" in " ".join(text.split())
    assert "Text <b>messages" in text and "$2.90" in text and "$3.10" in text


def test_another_board_member_approves_never_the_one_who_chose_the_line(w, monkeypatch):
    monkeypatch.setattr(attachments_mod, "scan", lambda f: (ScanResult.CLEAN, "test"))
    _bill()
    _rule(w)
    inv = Invoice.objects.get()
    with pytest.raises((services.OperationsError, services.WorkflowError, PermissionDenied)):
        services.approve(inv, actor=w["board"])
    inv.refresh_from_db()
    assert inv.state == "pending_approval"
    assert services.approve(inv, actor=w["board2"]).state == "approved"


def test_an_estimate_an_open_month_an_older_month_and_a_zero_bill_are_never_entered(w):
    _bill(month=DEC, final=False)
    _bill(month=OCT)  # before the board's choice
    _bill("amazon", dollars="-0.04")
    _bill("cloudflare", dollars="0.004")
    for service in si.VENDORS:
        _rule(w, service)
    si.enter_all()
    assert not Invoice.objects.exists() and not ServiceInvoice.objects.exists()


def test_nothing_is_entered_until_the_board_chooses_and_after_it_stops(w):
    _bill()
    assert si.enter_all() == 0 and not Invoice.objects.exists()
    _rule(w)
    si.stop_rule("twilio", actor=w["board2"])
    ServiceBill.objects.create(
        service="twilio", month=DEC, amount_micros=5_000_000, final=True, read_at=timezone.now()
    )
    assert si.enter_all() == 0 and Invoice.objects.count() == 1


def test_a_month_is_never_entered_again_after_its_invoice_is_rejected(w):
    _bill()
    _rule(w)
    services.reject(Invoice.objects.get(), note="Not ours", actor=w["board2"])
    _rule(w)
    si.enter_all()
    assert Invoice.objects.count() == 1


def test_only_services_with_a_real_bill_can_be_chosen(w):
    for service in ("stripe", "postgrid", "docupost", "click2mail", "gemini", ""):
        with pytest.raises(si.ServiceInvoiceError):
            _rule(w, service)
    with pytest.raises(si.ServiceInvoiceError):
        _rule(w, category_id=None, add_vendor=True)
    ExpenseCategory.objects.update(active=False)
    with pytest.raises(si.ServiceInvoiceError):
        _rule(w, add_vendor=True)
    assert not ServiceInvoiceRule.objects.exists() and not Vendor.objects.exists()


def test_the_vendor_on_the_list_is_used_and_never_added_twice(w):
    mine = Vendor.objects.create(name="Twilio Inc.")
    aws = Vendor.objects.create(name="AWS")
    assert _rule(w).vendor == mine
    assert _rule(w, "amazon").vendor == aws
    assert Vendor.objects.count() == 2


def test_the_worker_enters_after_it_reads_and_one_failure_never_stops_another(w, monkeypatch):
    from core.tasks import read_service_bills

    _rule(w)
    _rule(w, "amazon")
    _bill()
    _bill("amazon", dollars="0.34")
    real = si._create

    def create(rule, *args, **kwargs):
        if rule.service == "twilio":
            raise si.ServiceInvoiceError("no")
        return real(rule, *args, **kwargs)

    monkeypatch.setattr(si, "_create", create)
    read_service_bills(0)
    assert [i.number for i in Invoice.objects.all()] == ["AWS-2026-11"]
    monkeypatch.setattr(si, "_create", real)
    si.enter_all()
    assert Invoice.objects.count() == 2


def test_a_retired_expense_line_stops_it_and_the_board_is_told(w):
    _rule(w)
    ExpenseCategory.objects.update(active=False)
    _bill()
    assert si.enter_all() == 0
    assert any("aren't being entered" in i.title for i in my_items.items_for(w["board2"]))


# --- Looks already entered -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("cents", "day"),
    [(310, NOV_30), (329, datetime.date(2026, 12, 4)), (500, datetime.date(2026, 11, 2))],
)
def test_a_bill_already_typed_in_is_held_not_entered_twice(w, cents, day):
    vendor = Vendor.objects.create(name="Twilio")
    typed = _typed(w, vendor, cents=cents, day=day)
    _bill()
    _rule(w)
    assert Invoice.objects.get() == typed
    row = ServiceInvoice.objects.get()
    assert row.state == "held"
    assert any("looks already entered" in i.title for i in my_items.items_for(w["board2"]))
    assert not any("looks already" in i.title for i in my_items.items_for(w["manager"]))
    _same(row, typed, actor=w["board2"])
    si.enter_all()
    assert Invoice.objects.count() == 1
    with pytest.raises(si.ServiceInvoiceError):
        _enter(row, actor=w["board"])


def test_a_members_expense_claim_for_the_same_bill_holds_it(w):
    with system_access("test"):
        ReimbursementClaim.objects.create(
            claimant=w["owner"].person,
            submitted_by=w["owner"],
            payee="Twilio",
            description="Paid on my card",
            spent_on=NOV_30,
            amount_cents=310,
            category=w["cat"],
        )
    _bill()
    _rule(w)
    assert ServiceInvoice.objects.get().state == "held" and not Invoice.objects.exists()


def test_a_held_bill_that_is_another_one_is_entered_by_whoever_says_so(w):
    _typed(w, Vendor.objects.create(name="Twilio"), cents=999)
    _bill()
    _rule(w)
    row = _enter(ServiceInvoice.objects.get(), actor=w["board2"])
    assert row.invoice.entered_by == w["board2"] and row.invoice.state == "pending_approval"
    assert row.invoice.amount_cents == 310


def test_whoever_approves_it_is_told_it_looked_already_entered(w):
    from operations import bills

    _typed(w, Vendor.objects.create(name="Twilio"))
    _bill()
    _rule(w)
    invoice = _enter(ServiceInvoice.objects.get(), actor=w["board2"]).invoice
    assert [key for key, _words in bills.approver_warnings(invoice)] == ["bill_duplicate"]
    event = AuditEvent.objects.get(action="invoice.warnings_confirmed")
    assert event.metadata["warnings"] == "duplicate"


def test_only_the_invoice_chosen_is_matched(client, w):
    vendor = Vendor.objects.create(name="Twilio")
    first = _typed(w, vendor)
    second = _typed(w, vendor, number="T-2", cents=125, day=DEC.replace(day=3))
    _bill()
    _rule(w)
    row = ServiceInvoice.objects.get()
    assert len(row.matched) == 2
    for wrong in ("", "invoice:999999", f"claim:{first.pk}"):
        with pytest.raises(si.ServiceInvoiceError, match="Choose which one"):
            si.decide(row.pk, same_as=wrong, cents=row.amount_cents, actor=w["board2"])
    client.force_login(w["board2"])
    html = client.get(reverse("service_costs")).content.decode()
    assert f'value="invoice:{first.pk}"' in html and f'value="invoice:{second.pk}"' in html
    _post(client, action="held-same", bill=str(row.pk), cents="310", match=f"invoice:{first.pk}")
    row.refresh_from_db()
    assert row.state == "same" and row.matched == [f"invoice:{first.pk}"]
    # The other one is December's, and still holds it.
    _bill(month=DEC, dollars="1.25")
    si.enter_all()
    held = ServiceInvoice.objects.get(month=DEC)
    assert held.state == "held" and held.matched == [f"invoice:{second.pk}"]


@pytest.fixture
def onboarding_on():
    from core.models import FeatureSetting

    FeatureSetting.objects.create(key="vendor_onboarding", enabled=True)


def test_a_vendor_added_here_waits_for_the_board(w, onboarding_on):
    _billed_after(w)
    _bill()
    rule = si.set_rule("twilio", category_id=w["cat"].pk, actor=w["board"], add_vendor=True)
    assert not rule.vendor.active and "waits for the board" in si.problem(rule)
    assert si.enter_all() == 0 and not Invoice.objects.exists()
    # The expense line can be corrected meanwhile; adding it twice says why not.
    other = ExpenseCategory.objects.create(code="6160", name="Messages")
    rule = _rule(w, vendor_id=rule.vendor_id, category_id=other.pk)
    assert rule.category == other
    with pytest.raises(si.ServiceInvoiceError, match="waits for the board"):
        _rule(w, vendor_id=None, add_vendor=True)
    rule.vendor.active = True
    rule.vendor.save()
    assert si.enter_all() == 1


def test_with_vendor_onboarding_off_an_added_vendor_is_used_at_once(w):
    _billed_after(w)
    _bill()
    rule = si.set_rule("twilio", category_id=w["cat"].pk, actor=w["board"], add_vendor=True)
    assert rule.vendor.active and Invoice.objects.count() == 1


def test_nothing_is_entered_for_someone_who_left_the_board(w):
    _rule(w)
    _bill()
    with system_access("test"):
        seat = BoardSeat.objects.filter(person=w["board"].person)
        seat.update(ended_on=timezone.localdate(), end_reason="resigned")
    assert si.enter_all() == 0
    assert "no longer on the board" in si.problem(ServiceInvoiceRule.objects.get())
    _rule(w, actor=w["board2"])
    assert Invoice.objects.get().entered_by == w["board2"]


def test_the_file_is_the_portals_own_and_adds_up(w):
    bill = _bill()
    bill.lines = [["Text messages", 2_000_000]]
    bill.save()
    _rule(w)
    file = attachments_mod.attachments_for(Invoice.objects.get()).get()
    assert file.uploaded_by is None
    text = PdfReader(io.BytesIO(si.bill_page(bill))).pages[0].extract_text()
    assert "Other" in text and "$1.10" in text


def test_last_months_own_invoice_never_holds_this_months(w):
    _bill()
    _rule(w)
    ServiceBill.objects.create(
        service="twilio", month=DEC, amount_micros=3_100_000, final=True, read_at=timezone.now()
    )
    si.enter_all()
    assert Invoice.objects.count() == 2 and not ServiceInvoice.objects.filter(state="held")


def test_the_database_keeps_one_row_a_month(w):
    fields = {"month": NOV, "amount_cents": 1, "vendor": Vendor.objects.create(name="Twilio")}
    ServiceInvoice.objects.create(service="twilio", state="held", **fields)
    with pytest.raises(IntegrityError), transaction.atomic():
        ServiceInvoice.objects.create(service="twilio", state="held", **fields)
    with pytest.raises(IntegrityError), transaction.atomic():
        ServiceInvoice.objects.create(service="amazon", state="entered", **fields)
    with pytest.raises(PermissionError):
        ServiceInvoice.objects.get().delete()


def test_a_name_the_board_uses_for_the_same_vendor_is_still_noticed(w):
    _typed(w, Vendor.objects.create(name="Twilio SendGrid Email"))
    vendor = Vendor.objects.create(name="Twilio")
    _bill()
    _rule(w, vendor_id=vendor.pk)
    assert ServiceInvoice.objects.get().state == "held" and Invoice.objects.count() == 1


def test_cloudflares_own_billing_period_is_used(w):
    typed = _typed(w, Vendor.objects.create(name="Cloudflare"), cents=777, day=DEC.replace(day=18))
    bill = _bill("cloudflare", dollars="5.00")
    _rule(w, "cloudflare")
    assert not ServiceInvoice.objects.exists()  # stored before its period was kept: it waits
    bill.starts_on, bill.ends_on = NOV.replace(day=16), DEC.replace(day=15)
    bill.save()
    si.enter_all()
    row = ServiceInvoice.objects.get()
    assert row.state == "held" and row.matched == [f"invoice:{typed.pk}"]
    inv = _enter(row, actor=w["board2"]).invoice
    assert inv.invoice_date == DEC.replace(day=15)
    assert "November 16, 2026 to December 15, 2026" in inv.description


def test_a_bill_matched_to_one_month_never_holds_the_next(w):
    typed = _typed(w, Vendor.objects.create(name="Twilio"), day=DEC.replace(day=3))
    _bill()
    _rule(w)
    _same(ServiceInvoice.objects.get(), typed, actor=w["board2"])
    _bill(month=DEC)
    si.enter_all()
    assert Invoice.objects.exclude(pk=typed.pk).get().number == "TWILIO-2026-12"


def test_a_held_bill_still_shows_its_match_after_another_vendor_is_chosen(w):
    typed = _typed(w, Vendor.objects.create(name="Twilio"))
    _bill()
    _rule(w)
    other = Vendor.objects.create(name="Lakeview Messaging")
    _rule(w, vendor_id=other.pk)
    assert [d["key"] for d in si.held(w["board"])[0]["alike"]] == [f"invoice:{typed.pk}"]


def test_a_held_bill_the_service_changed_is_shown_again_before_it_is_entered(w):
    _typed(w, Vendor.objects.create(name="Twilio"))
    bill = _bill()
    _rule(w)
    bill.amount_micros = 4_200_000
    bill.save()
    row = ServiceInvoice.objects.get()
    with pytest.raises(si.ServiceInvoiceError, match=r"changed this bill to \$4.20"):
        _enter(row, actor=w["board2"])
    row.refresh_from_db()
    assert row.state == "held" and row.amount_cents == 420
    # Someone else's page still shows the old amount.
    for answer in ({}, {"same_as": f"invoice:{Invoice.objects.get().pk}"}):
        with pytest.raises(si.ServiceInvoiceError, match="Check it"):
            si.decide(row.pk, cents=310, actor=w["board"], **answer)
    ServiceBill.objects.update(final=False)
    with pytest.raises(si.ServiceInvoiceError, match="can still change"):
        _enter(row, actor=w["board2"])
    ServiceBill.objects.update(final=True)
    assert _enter(row, actor=w["board2"]).invoice.amount_cents == 420


def test_a_month_that_cannot_be_entered_is_told_and_never_stops_the_next(w, monkeypatch):
    from documents.services import DocumentError

    _rule(w)
    _bill()
    _bill(month=DEC)
    real = si.bill_page

    def page(bill):
        if bill.month == NOV:
            raise DocumentError("That file was refused.")
        return real(bill)

    monkeypatch.setattr(si, "bill_page", page)
    assert si.enter_all() == 1
    assert Invoice.objects.get().number == "TWILIO-2026-12"
    item = next(i for i in my_items.items_for(w["board2"]) if "aren't being entered" in i.title)
    assert "November 2026" in item.detail and "refused" in item.detail
    assert not si.working()
    monkeypatch.setattr(si, "bill_page", real)
    assert si.enter_all() == 1 and si.working() == {"twilio"}


def test_a_refused_file_is_said_on_the_page_and_the_bill_stays_held(client, w, monkeypatch):
    from documents.services import DocumentError

    _typed(w, Vendor.objects.create(name="Twilio"))
    _bill()
    _rule(w)

    def refused(*args, **kwargs):
        raise DocumentError("That file was refused.")

    monkeypatch.setattr(attachments_mod, "attach", refused)
    client.force_login(w["board2"])
    bill = str(ServiceInvoice.objects.get().pk)
    assert (
        "That file was refused."
        in _post(client, action="held-enter", bill=bill, cents="310").content.decode()
    )
    assert ServiceInvoice.objects.get().state == "held" and Invoice.objects.count() == 1


def test_a_voided_invoice_with_the_months_number_never_blocks_it(w):
    old = _typed(w, Vendor.objects.create(name="Twilio"), number="TWILIO-2026-11", cents=9)
    Invoice.objects.filter(pk=old.pk).update(state="void")
    _bill()
    _rule(w)
    row = ServiceInvoice.objects.get()
    if row.state == "held":
        row = _enter(row, actor=w["board2"])
    assert row.invoice.number == "TWILIO-2026-11-2"


@pytest.fixture
def named_in_disclosure(monkeypatch):
    """Make a person the one the vendor's conflict disclosure names."""
    from operations import vendor_onboarding

    people = set()
    monkeypatch.setattr(
        vendor_onboarding, "person_conflicted", lambda user, vendor_id: user.pk in people
    )
    return lambda user: people.add(user.pk)


def test_nobody_the_vendors_disclosure_names_has_its_bills_entered(w, named_in_disclosure):
    vendor = Vendor.objects.create(name="Twilio")
    _rule(w)
    named_in_disclosure(w["board"])
    _bill()
    assert si.enter_all() == 0 and not Invoice.objects.exists()
    assert "conflict-of-interest" in si.problem(ServiceInvoiceRule.objects.get())
    with pytest.raises(si.ServiceInvoiceError):
        _rule(w)
    # Another board member saves it, and the bill goes in under their name.
    _rule(w, actor=w["board2"])
    assert Invoice.objects.get().entered_by == w["board2"]
    row = ServiceInvoice.objects.create(
        service="twilio", month=OCT, amount_cents=1, state="held", vendor=vendor
    )
    for answer in ({"same_as": "invoice:1"}, {"cents": 1}):
        with pytest.raises(si.ServiceInvoiceError, match=r"disclosure|conflict"):
            si.decide(row.pk, actor=w["board"], **answer)
    row.refresh_from_db()
    assert row.state == "held"


def test_a_vendor_is_chosen_and_never_added_a_second_time(w):
    _billed_after(w)
    _billed_after(w, "amazon")
    with pytest.raises(si.ServiceInvoiceError, match="Choose the vendor"):
        si.set_rule("twilio", category_id=w["cat"].pk, actor=w["board"])
    aws = Vendor.objects.create(name="Amazon", active=False)
    with pytest.raises(si.ServiceInvoiceError, match="active again"):
        si.set_rule("amazon", category_id=w["cat"].pk, actor=w["board"], add_vendor=True)
    aws.active = True
    aws.save()
    with pytest.raises(si.ServiceInvoiceError, match="already on the vendor list"):
        si.set_rule("amazon", category_id=w["cat"].pk, actor=w["board"], add_vendor=True)
    assert Vendor.objects.count() == 1


# --- The page and who may use it ---------------------------------------------------------


@pytest.fixture
def twilio(settings):
    settings.SMS_ACCOUNT_SID, settings.SMS_AUTH_TOKEN = "AC" + "1" * 32, "TESTONLY" + "t" * 24


def _post(client, **data):
    return client.post(reverse("service_costs"), data, follow=True)


def test_the_board_chooses_answers_and_stops_on_the_page(client, w, twilio):
    _billed_after(w)
    _typed(w, Vendor.objects.create(name="Twilio"))
    _bill()
    client.force_login(w["board"])
    html = client.get(reverse("service_costs")).content.decode()
    assert 'data-testid="sc-invoice-twilio"' in html and "sc-invoice-amazon" not in html
    vendor = str(Vendor.objects.get().pk)
    data = {"service": "twilio", "category": str(w["cat"].pk), "vendor": vendor}
    html = _post(client, action="invoice-rule", **data).content.decode()
    assert html.index('data-testid="sc-held"') < html.index('data-testid="sc-totals"')
    assert "Invoice T-1 from Twilio" in html
    bill = str(ServiceInvoice.objects.get().pk)
    assert (
        "press the button again"
        in _post(client, action="held-enter", bill=bill, cents="9").content.decode()
    )
    html = _post(client, action="held-enter", bill=bill, cents="310").content.decode()
    assert "TWILIO-2026-11" in html and 'data-testid="sc-held"' not in html
    assert "already dealt with" in _post(client, action="held-same", bill=bill).content.decode()
    _post(client, action="invoice-stop", service="twilio")
    assert not ServiceInvoiceRule.objects.get().active


def test_the_page_never_preselects_another_vendor(client, w, twilio, onboarding_on):
    _billed_after(w)
    Vendor.objects.create(name="Acme Landscaping")
    client.force_login(w["board"])
    url = reverse("service_costs")
    assert "Add Twilio to the vendor list" in client.get(url).content.decode()
    data = {"service": "twilio", "category": str(w["cat"].pk), "vendor": "new"}
    html = _post(client, action="invoice-rule", **data).content.decode()
    assert "Twilio waits for the board&#x27;s approval as a vendor" in html
    assert "Twilio (waits for approval)" in html
    Vendor.objects.filter(name="Twilio").update(name="Text service")
    html = client.get(url).content.decode()
    assert "Text service (waits for approval)" in html
    assert "Add Twilio to the vendor list" not in html
    Vendor.objects.filter(name="Text service").update(name="Twilio")
    OnboardingRound.objects.update(status="cancelled")
    html = client.get(url).content.decode()
    assert '<option value="">Choose one</option>' in html
    assert "no longer active" in html and "Add Twilio to the vendor list" not in html


def test_a_crafted_post_is_refused_plainly(client, w, twilio):
    client.force_login(w["board"])
    for data in (
        {"action": "invoice-rule", "service": "stripe", "category": str(w["cat"].pk)},
        {"action": "invoice-rule", "service": "twilio", "category": "x"},
        {"action": "invoice-rule", "service": "twilio", "category": "9", "vendor": "99999"},
        {"action": "invoice-stop", "service": "twilio"},
        {"action": "held-same", "bill": "٣"},
        {"action": "held-enter"},
    ):
        assert _post(client, **data).status_code == 200
    assert not ServiceInvoiceRule.objects.exists()


@pytest.mark.parametrize("who", ["manager", "sysadmin", "auditor", "owner"])
def test_only_the_board_chooses_or_answers(client, w, twilio, who):
    _bill()
    row = ServiceInvoice.objects.create(
        service="twilio",
        month=OCT,
        amount_cents=1,
        state="held",
        vendor=Vendor.objects.create(name="Twilio"),
    )
    client.force_login(w[who])
    for data in (
        {"action": "invoice-rule", "service": "twilio", "category": str(w["cat"].pk)},
        {"action": "invoice-stop", "service": "twilio"},
        {"action": "held-same", "bill": str(row.pk)},
    ):
        assert _post(client, **data).status_code in (403, 404)
    for call in (
        lambda: _rule(w, actor=w[who]),
        lambda: si.stop_rule("twilio", actor=w[who]),
        lambda: si.decide(row.pk, same_as="invoice:1", actor=w[who]),
    ):
        with pytest.raises(PermissionDenied):
            call()
    if who == "sysadmin":
        html = client.get(reverse("service_costs")).content.decode()
        assert "sc-invoices" not in html and "sc-held" not in html
    assert not Invoice.objects.exists()


def test_a_bill_uploaded_for_a_vendor_the_portal_enters_warns(w):
    from operations import bills

    rule = _rule(w)
    found = bills._service_warning(rule.vendor, user=w["board"])
    assert [f.key for f in found] == ["service_posted"] and found[0].url == "/ops/costs/"
    # The manager can't open that page, so gets the words alone.
    assert bills._service_warning(rule.vendor, user=w["manager"])[0].url == ""
    # Nor is it said while the portal can't enter them.
    ExpenseCategory.objects.update(active=False)
    assert bills._service_warning(rule.vendor, user=w["board"]) == []
    ExpenseCategory.objects.update(active=True)
    si.stop_rule("twilio", actor=w["board"])
    assert bills._service_warning(rule.vendor) == []


# --- PostGrid's month and total from its bill --------------------------------------------


@pytest.fixture
def reader(monkeypatch):
    fake = {
        "document_kind": "bill",
        "vendor_name": "PostGrid",
        "pay_to_name": "",
        "pay_to_address": "",
        "period_start": "2026-11-01",
        "period_end": "2026-11-30",
        "new_charges": "$41.25",
        "currency": "USD",
        "bank_details": "no",
        "payment_change": "no",
        "already_paid": "no",
        "bills_in_file": "1",
    }
    raw = {k: {"value": v, "confidence": 95} for k, v in fake.items()}
    monkeypatch.setattr(ai, "api_key", lambda: "test-key-not-real")
    monkeypatch.setattr(ai, "paid_key", lambda *a: True)
    monkeypatch.setattr(ai, "read_bill", lambda data, kind: raw)
    monkeypatch.setattr(attachments_mod, "scan", lambda f: (ScanResult.CLEAN, "test"))
    return raw


def _pdf(name="postgrid.pdf"):
    payee = "Pay to Hillcrest Holdings"
    return text_pdf(name, ("PostGrid", payee, "Nov 1, 2026 to Nov 30, 2026", "Total $41.25"))


def _read(client):
    url = reverse("postgrid_bill")
    response = client.post(url, {"action": "read", "bill_file": _pdf()}, follow=True)
    return response.content.decode()


def test_postgrids_bill_fills_in_the_month_and_total_and_enters_nothing(client, w, reader):
    client.force_login(w["manager"])
    html = _read(client)
    assert "The portal read November 2026 and $41.25" in html
    assert 'value="41.25"' in html and 'name="starts_on" value="2026-11-01"' in html
    with system_access("test"):
        assert not PostGridTrueUp.objects.exists() and not Invoice.objects.exists()


def test_a_postgrid_bill_of_one_day_fills_in_its_number_dates_and_total(client, w, reader):
    """Laid out as PostGrid's real bills are: a day of "wallet spend", a unit price of a
    tenth of a cent, and wire details at the foot. Made-up numbers."""
    for key, value in {
        "invoice_number": "TESTAAAA-0001",
        "invoice_date": "2026-12-18",
        "due_date": "2026-12-18",
        "period_start": "2026-12-18",
        "period_end": "2026-12-18",
        "new_charges": "$2.32",
        "amount_due": "$2.32 USD",
        "bank_details": "yes",
    }.items():
        reader[key] = {"value": value, "confidence": 95}
    client.force_login(w["manager"])
    bill = text_pdf(
        "wallet.pdf",
        (
            "Invoice number TESTAAAA-0001",
            "$2.32 USD due December 18, 2026",
            "Wallet spend from Dec 18, 2026 to Dec 18, 2026",
            "LETTER_EXTRA_SHEET__US_LETTER__BW 2 $0.10 $0.20",
            "LETTER__USPS_FIRST_CLASS__BW 2 $1.059 $2.12",
            "Amount due $2.32 USD",
            "ACH/Domestic wire instructions",
        ),
    )
    url = reverse("postgrid_bill")
    html = client.post(url, {"action": "read", "bill_file": bill}, follow=True).content.decode()
    assert "The portal read December 18, 2026 and $2.32" in html
    assert 'name="starts_on" value="2026-12-18"' in html and 'value="2.32"' in html
    assert 'value="TESTAAAA-0001"' in html


def test_entering_postgrids_read_bill_files_it_once(client, w, reader, monkeypatch):
    from comms import print_mail

    monkeypatch.setattr(print_mail, "default_category", lambda: w["cat"])
    client.force_login(w["manager"])
    _read(client)
    reading = BillReading.objects.get()
    data = {"month": "2026-11", "bill": "41.25", "reading": str(reading.pk)}
    client.post(reverse("postgrid_bill"), data)
    with system_access("test"):
        row = PostGridTrueUp.objects.get()
    assert (row.month, row.bill_cents) == (NOV, 4125)
    assert attachments_mod.attachments_for(row).count() == 1
    reading.refresh_from_db()
    assert reading.set_aside_at and reading.invoice_id is None
    html = client.post(reverse("postgrid_bill"), data, follow=True).content.decode()
    assert "already dealt with" in html
    with system_access("test"):
        assert PostGridTrueUp.objects.count() == 1


def test_a_doubt_about_postgrids_bill_reaches_whoever_approves_it(client, w, reader, monkeypatch):
    from comms import print_mail
    from operations import bills

    monkeypatch.setattr(print_mail, "default_category", lambda: w["cat"])
    reader["payment_change"] = {"value": "yes", "confidence": 95}
    client.force_login(w["manager"])
    _read(client)
    reading = BillReading.objects.get()
    # Left and come back to later: the bill is still offered.
    html = client.get(reverse("postgrid_bill")).content.decode()
    assert 'data-testid="postgrid-open"' in html and f"?reading={reading.pk}" in html
    data = {"month": "2026-11", "bill": "41.25", "reading": str(reading.pk)}
    client.post(reverse("postgrid_bill"), data)
    found = bills.approver_warnings(Invoice.objects.get())
    assert [key for key, _words in found] == ["bill_payment_change"]
    assert AuditEvent.objects.filter(action="invoice.bill_filed").count() == 1
    assert not AuditEvent.objects.filter(action="invoice.bill_set_aside").exists()
    assert "postgrid-open" not in client.get(reverse("postgrid_bill")).content.decode()


def test_a_refused_month_keeps_postgrids_bill_waiting(client, w, reader, monkeypatch):
    from comms import print_mail

    monkeypatch.setattr(print_mail, "default_category", lambda: w["cat"])
    postgrid_trueup.record(month=NOV, bill_cents=0, actor=w["board"])
    client.force_login(w["manager"])
    _read(client)
    reading = BillReading.objects.get()
    data = {"month": "2026-11", "bill": "41.25", "reading": str(reading.pk)}
    html = client.post(reverse("postgrid_bill"), data, follow=True).content.decode()
    assert "already entered" in html
    # The bill is still on the page, to enter for the right month.
    assert f'name="reading" value="{reading.pk}"' in html
    reading.refresh_from_db()
    assert reading.set_aside_at is None


def test_postgrids_page_shows_the_readers_warnings_and_reads_again(client, w, reader, monkeypatch):
    client.force_login(w["manager"])
    reader["vendor_name"] = {"value": "Hillcrest Printing", "confidence": 95}
    reader["payment_change"] = {"value": "yes", "confidence": 95}
    html = _read(client)
    assert "The name on this bill isn&#x27;t PostGrid&#x27;s." in html
    assert "payment details have changed" in html
    BillReading.objects.all().delete()
    reader["pay_to_name"] = {"value": "Hillcrest Holdings", "confidence": 95}
    reader["pay_to_address"] = {"value": "1 Pretend Way", "confidence": 5}
    assert "payment to a different name" in _read(client)
    found = papermail_views._postgrid_warnings(BillReading.objects.get())
    assert {"pay_to_name", "pay_to_unclear"} <= set(found)
    BillReading.objects.all().delete()

    def down(data, kind):
        raise ai.AIError("down")

    good = ai.read_bill
    monkeypatch.setattr(ai, "read_bill", down)
    html = _read(client)
    assert "Try reading it again" in html
    # Left unread, it is still listed, and entering it so tells the approver.
    reading = BillReading.objects.get()
    listed = client.get(reverse("postgrid_bill")).content.decode()
    assert f"?reading={reading.pk}" in listed and "Not read" in listed
    assert papermail_views._postgrid_warnings(reading) == ["unread"]
    monkeypatch.setattr(ai, "read_bill", good)
    data = {"action": "again", "reading": str(BillReading.objects.get().pk)}
    html = client.post(reverse("postgrid_bill"), data, follow=True).content.decode()
    assert "The portal read November 2026" in html and "Try reading it again" not in html


def test_postgrids_bill_with_no_period_or_with_ai_off_is_typed(client, w, reader, monkeypatch):
    client.force_login(w["manager"])
    reader["period_start"] = {"value": "", "confidence": 95}
    assert "could not read the dates on the bill" in _read(client)
    monkeypatch.setattr(ai, "api_key", lambda: "")
    html = client.get(reverse("postgrid_bill")).content.decode()
    assert "postgrid-read-form" not in html and 'name="bill_file"' in html


def test_postgrids_bill_is_a_pdf_and_only_theirs_to_open(client, w, reader):
    client.force_login(w["manager"])
    url = reverse("postgrid_bill")
    assert "Choose PostGrid" in client.post(url, {"action": "read"}, follow=True).content.decode()
    from django.core.files.uploadedfile import SimpleUploadedFile

    sheet = SimpleUploadedFile("bill.csv", b"a,b\n1,2\n", content_type="text/csv")
    client.post(url, {"action": "read", "bill_file": sheet})
    assert not BillReading.objects.exists()
    _read(client)
    pk = BillReading.objects.get().pk
    for who in ("owner", "auditor", "sysadmin"):
        client.force_login(w[who])
        assert client.get(f"{url}?reading={pk}").status_code == 404
        assert client.post(url, {"action": "read", "bill_file": _pdf()}).status_code == 404
