"""Prepaid services' top-ups on the bank statement (D-SERVICE-TOPUPS): how each service is
paid, the approved rule and its limits, what is booked and by whom, and what is never booked
twice. Made-up figures; no provider is asked."""

from __future__ import annotations

import datetime

import pytest
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.urls import reverse

from audit.models import AuditEvent
from comms import postgrid_trueup, print_mail
from core import approval_rules, features, my_items, service_costs
from core.models import ServiceBill
from ledger.books import coding
from ledger.books.models import GLEntry, LineSign
from ledger.tests.test_books import _cat, _line, w  # noqa: F401
from operations import bills, services
from operations import service_invoices as si
from operations import service_topups as st
from operations.models import (
    ExpenseCategory,
    Invoice,
    InvoicePayment,
    ReimbursementClaim,
    ServiceBilling,
    ServiceInvoice,
    ServiceInvoiceRule,
    ServiceTopUpRule,
    Vendor,
)

pytestmark = pytest.mark.django_db
OCT_6 = datetime.date(2026, 10, 6)


@pytest.fixture
def t(w):  # noqa: F811
    w["cat"] = ExpenseCategory.objects.create(code="6155", name="Software")
    st.choose("twilio", "prepaid", actor=w["board"])
    return w


def _propose(t, **over):
    fields = {
        "contains": "twilio",
        "category_id": t["cat"].pk,
        "limit_cents": 5000,
        "month_limit_cents": 10000,
        "actor": t["board"],
        **over,
    }
    return st.propose(fields.pop("service", "twilio"), **fields)


def _approved(t, **over):
    rule = _propose(t, **over)
    st.approve(rule.pk, actor=t["board2"])
    return rule


def _top(t, day=OCT_6, cents=-2000, text="CARD PURCHASE TWILIO INC SAN FRANCISCO"):
    return _line(t["op"], day, cents, text)


def _invoice(t, *, cents=2000, day=OCT_6, name="Twilio", number="T-1"):
    vendor = Vendor.objects.filter(name=name).first() or Vendor.objects.create(name=name)
    return services.create_invoice(
        vendor=vendor,
        number=number,
        invoice_date=day,
        amount_cents=cents,
        category=t["cat"],
        actor=t["manager"],
    )


# --- How each service is paid -----------------------------------------------------------------


@pytest.mark.parametrize("how", ["prepaid", "not_ours"])
def test_saying_it_is_not_billed_afterward_stops_its_monthly_invoices(t, how):
    vendor = Vendor.objects.create(name="Amazon Web Services")
    month = st.first_months()[0]
    st.choose("amazon", "after", first_month=month, actor=t["board"])
    ServiceBill.objects.create(
        service="amazon",
        month=month,
        amount_micros=3_000_000,
        final=True,
        read_at=t["board"].date_joined,
    )
    si.set_rule("amazon", category_id=t["cat"].pk, vendor_id=vendor.pk, actor=t["board"])
    entered = Invoice.objects.get(service_bill__service="amazon")
    assert st.open_invoices("amazon") == []  # billed afterward: it is owed
    st.choose("amazon", how, actor=t["board"])
    assert ServiceInvoiceRule.objects.get().active is False
    row = next(r for r in st.page(t["board"])["paid_services"] if r["service"] == "amazon")
    assert row["open_invoices"] == [entered]  # listed to be rejected or voided, not touched
    entered.refresh_from_db()
    assert entered.state == "pending_approval"
    with pytest.raises(si.ServiceInvoiceError):
        si.set_rule("amazon", category_id=t["cat"].pk, vendor_id=vendor.pk, actor=t["board"])


def test_a_service_switched_on_before_waits_until_the_board_answers(t):
    vendor = Vendor.objects.create(name="Amazon Web Services")
    month = st.first_months()[0]
    ServiceInvoiceRule.objects.create(
        service="amazon", vendor=vendor, category=t["cat"], first_month=month, set_by=t["board"]
    )
    ServiceBill.objects.create(
        service="amazon",
        month=month,
        amount_micros=3_000_000,
        final=True,
        read_at=t["board"].date_joined,
    )
    si.enter_all()
    assert not Invoice.objects.exists()
    assert "How each service is paid" in si.problem(ServiceInvoiceRule.objects.get())
    st.choose("amazon", "after", first_month=month, actor=t["board"])
    si.enter_all()
    assert Invoice.objects.get().amount_cents == 300


def test_months_before_the_association_pays_are_never_entered(t):
    vendor = Vendor.objects.create(name="Amazon Web Services")
    last, this = st.first_months()[:2]
    ServiceBill.objects.create(
        service="amazon",
        month=last,
        amount_micros=3_000_000,
        final=True,
        read_at=t["board"].date_joined,
    )
    st.choose("amazon", "after", first_month=this, actor=t["board"])
    si.set_rule("amazon", category_id=t["cat"].pk, vendor_id=vendor.pk, actor=t["board"])
    assert not ServiceInvoice.objects.exists()
    assert ServiceInvoiceRule.objects.get().first_month == this


def test_a_first_month_is_needed_and_a_crafted_choice_refused(t):
    for service, how, month in (
        ("amazon", "after", None),
        ("amazon", "after", datetime.date(2020, 1, 1)),
        ("amazon", "free", None),
        ("stripe", "prepaid", None),
    ):
        with pytest.raises(st.TopUpError):
            st.choose(service, how, first_month=month, actor=t["board"])
    assert not ServiceBilling.objects.filter(service__in=("amazon", "stripe")).exists()


# --- The rule and its approval ----------------------------------------------------------------


def test_another_board_member_approves_the_rule_before_anything_is_booked(
    t, django_capture_on_commit_callbacks
):
    line = _top(t)
    rule = _propose(t)
    coding.apply_rules()
    assert st.waiting() == [] and not GLEntry.objects.exists()
    with pytest.raises(st.TopUpError):
        st.confirm(line.pk, actor=t["board"])
    with pytest.raises(st.TopUpError, match="different board member"):
        st.approve(rule.pk, actor=t["board"])
    assert any("Approve the Twilio" in i.title for i in my_items.items_for(t["board2"]))
    with django_capture_on_commit_callbacks(execute=True):
        st.approve(rule.pk, actor=t["board2"])
    assert GLEntry.objects.get().transaction == line  # already there: booked at once


def test_one_board_member_may_approve_alone_only_where_the_rule_page_says_so(t):
    approval_rules._record("service.topup", approval_rules.APPROVERS, "one", actor=None, how="t")
    rule = _propose(t)
    # The rule page says one is enough, and the approval is recorded as one made alone.
    assert st.state(rule).status == "approved"
    used = AuditEvent.objects.get(action="approval_rules.completed_alone")
    assert used.actor == t["board"]


def test_a_changed_rule_leaves_the_old_one_in_force_until_it_is_approved(t):
    old = _approved(t)
    new = _propose(t, limit_cents=9000)
    assert [s.rule for s in st.in_force()] == [old]
    st.approve(new.pk, actor=t["board2"])
    assert [s.rule for s in st.in_force()] == [new]
    assert st.state(old).status == "ended"
    with pytest.raises(st.TopUpError):
        st.approve(new.pk, actor=t["board2"])


@pytest.mark.parametrize(
    "over",
    [
        {"contains": "TW"},
        {"contains": " - . , "},
        {"limit_cents": 0},
        {"limit_cents": -500},
        {"month_limit_cents": 100},
        {"category_id": 0},
        {"service": "gemini"},  # nobody said it is topped up in advance
        {"service": "stripe"},
    ],
)
def test_a_rule_that_could_catch_too_much_is_refused(t, over):
    with pytest.raises(st.TopUpError):
        _propose(t, **over)
    assert not ServiceTopUpRule.objects.exists()


def test_two_services_never_share_a_banks_words(t):
    _approved(t)
    st.choose("gemini", "prepaid", actor=t["board"])
    with pytest.raises(st.TopUpError, match="Twilio"):
        _propose(t, service="gemini", contains="TWILIO INC")


def test_the_records_are_never_edited(t):
    rule = _approved(t)
    with pytest.raises(Exception, match="cannot be updated"):
        rule.save()
    with pytest.raises(IntegrityError), transaction.atomic():
        rule.steps.create(step="approved", by=t["board"])
    with pytest.raises(PermissionError):
        ServiceBilling.objects.get().delete()


# --- Booking ----------------------------------------------------------------------------------


def test_a_top_up_within_the_limits_is_booked_with_nobody_asked(t):
    _approved(t)
    line = _top(t)
    coding.apply_rules()
    coding.apply_rules()
    entry = GLEntry.objects.get()
    assert (entry.transaction, entry.amount_cents) == (line, -2000)
    assert entry.coded_by is None and entry.memo == "Twilio top-up"
    assert entry.category_account == str(t["cat"]) and entry.fund == "operating"
    assert entry.service_topup.confirmed_by is None and st.waiting() == []
    assert not any("service charge" in i.title for i in my_items.items_for(t["board"]))
    event = AuditEvent.objects.get(action="service.topup_booked")
    assert event.metadata["amount_cents"] == 2000 and event.metadata["automatic"] is True
    assert "SAN FRANCISCO" not in str(event.metadata)


def test_over_a_limit_waits_for_a_person_and_a_note(t):
    _approved(t, limit_cents=5000, month_limit_cents=7000)
    big = _top(t, OCT_6, -6000)
    coding.apply_rules()
    assert "Over the $50.00 limit" in st.waiting()[0].reasons[0]
    assert any("1 service charge to check" in i.title for i in my_items.items_for(t["board"]))
    with pytest.raises(st.TopUpError, match="note"):
        st.confirm(big.pk, actor=t["board"])
    done = st.confirm(big.pk, note="Two months at once", actor=t["board"])
    assert (done.note, done.confirmed_by) == ("Two months at once", t["board"])
    with pytest.raises(st.TopUpError):
        st.confirm(big.pk, note="Again", actor=t["board2"])
    _top(t, datetime.date(2026, 10, 20), -4000)  # 60.00 + 40.00 is over the month's 70.00
    _top(t, datetime.date(2026, 11, 2), -4000)  # a new month
    coding.apply_rules()
    (left,) = st.waiting()
    assert left.line.posted_on.day == 20 and "October to $100.00" in left.reasons[0]


def test_money_coming_back_needs_a_person_and_lowers_the_expense(t):
    _approved(t)
    _top(t)
    back = _top(t, OCT_6, 1500, "TWILIO INC REFUND")
    coding.apply_rules()
    assert st.waiting()[0].refund
    done = st.confirm(back.pk, actor=t["board"])
    assert done.refund and done.entry.category_account == str(t["cat"])
    assert done.entry.amount_cents == 1500 and done.entry.category.kind == "expense"
    assert st.month_cents("twilio", OCT_6) == 2000


def test_one_a_person_undid_is_never_booked_again_by_itself(t):
    _approved(t)
    line = _top(t)
    coding.apply_rules()
    entry = GLEntry.objects.get(transaction=line)
    coding.uncode(entry, reason="Not ours", actor=t["board"])
    coding.apply_rules()
    (left,) = st.waiting()
    assert left.line == line and "undone" in left.reasons[0]


def test_only_the_account_that_pays_vendors_is_looked_at(t):
    _approved(t)
    _line(t["rs"], OCT_6, -2000, "TWILIO INC")
    coding.apply_rules()
    assert st.waiting() == [] and not GLEntry.objects.exists()


def test_a_service_no_longer_paid_in_advance_books_nothing(t):
    _approved(t)
    st.choose("twilio", "not_ours", actor=t["board2"])
    _top(t)
    coding.apply_rules()
    assert st.waiting() == [] and not GLEntry.objects.exists()


# --- Never twice ------------------------------------------------------------------------------


def test_a_line_that_looks_like_an_invoice_is_left_for_a_person(t):
    _approved(t)
    _invoice(t)
    line = _top(t)
    coding.apply_rules()
    row = st.waiting()[0]
    assert row.line == line and row.alike and "already be in the books" in row.reasons[-1]


def test_a_line_that_looks_like_a_members_claim_is_left_for_a_person(t):
    _approved(t)
    ReimbursementClaim.objects.create(
        claimant=t["board2"].person,
        submitted_by=t["board2"],
        amount_cents=2000,
        spent_on=OCT_6,
        payee="Twilio",
        category=t["cat"],
        description="Text messages",
    )
    _top(t)
    coding.apply_rules()
    assert st.waiting()[0].alike[0].kind == "claim"


def test_a_bill_or_claim_for_a_booked_top_up_is_pointed_out(t):
    _approved(t)
    _top(t)
    coding.apply_rules()
    found = bills.possible_duplicates(
        vendor_name="Twilio Inc.", amount_cents=2000, invoice_date=OCT_6
    )
    assert [d.kind for d in found] == ["topup"]
    for who, cents, day in (
        ("Green Lawns", 2000, OCT_6),
        ("Twilio", 2100, OCT_6),
        ("Twilio", 2000, datetime.date(2026, 12, 20)),
    ):
        assert st.like_topups([who], cents, day) == []


def test_the_claims_page_warns_whoever_decides_it(t, client):
    _approved(t)
    _top(t)
    coding.apply_rules()
    claim = ReimbursementClaim.objects.create(
        claimant=t["board2"].person,
        submitted_by=t["board2"],
        amount_cents=2000,
        spent_on=OCT_6,
        payee="Twilio",
        category=t["cat"],
        description="Text messages",
    )
    client.force_login(t["board"])
    page = client.get(reverse("reimbursement_detail", args=[claim.pk])).content.decode()
    assert "claim-topup" in page and "already an expense" in page


def test_a_general_bank_rule_leaves_a_top_up_and_an_invoices_payment_alone(t):
    coding.save_rule(
        name="Anything else",
        contains="INC",
        sign=LineSign.OUT,
        category=_cat("bank_fees"),
        actor=t["board"],
        apply_now=False,
    )
    _approved(t)
    top = _top(t)
    paid = _invoice(t, name="Lakeview Paving", number="LP-1", cents=70000)
    Invoice.objects.filter(pk=paid.pk).update(state="approved")
    _line(t["op"], OCT_6, -70000, "ACH LAKEVIEW PAVING INC")
    other = _line(t["op"], OCT_6, -70000, "ACH SOMEBODY ELSE INC")
    assert coding.apply_rules() == 1  # the general rule's one; the top-up by its own
    assert set(GLEntry.objects.values_list("transaction", "category__key")) >= {
        (other.pk, "bank_fees")
    }
    assert GLEntry.objects.count() == 2 and hasattr(
        GLEntry.objects.get(transaction=top), "service_topup"
    )


# --- PostGrid on credits ----------------------------------------------------------------------


@pytest.mark.parametrize("how", ["prepaid", "not_ours"])
def test_postgrid_not_billed_afterward_enters_no_bill(t, client, how):
    assert print_mail.enters_invoice("postgrid")
    st.choose("postgrid", how, actor=t["board"])
    vendor = Vendor.objects.create(name="PostGrid")
    assert "not the association's to enter" in bills._service_warning(vendor)[0].text
    assert not print_mail.enters_invoice("postgrid") and print_mail.enters_invoice("click2mail")
    with pytest.raises(postgrid_trueup.TrueUpError, match=r"topped up in advance|account yet"):
        postgrid_trueup.record(month=OCT_6.replace(day=1), bill_cents=500, actor=t["board"])
    assert not Invoice.objects.exists()
    client.force_login(t["board"])
    page = client.get(reverse("postgrid_bill")).content.decode()
    assert "postgrid-not-billed" in page and "postgrid-bill-form" not in page


def test_mailings_already_entered_as_invoices_are_listed(t):
    mailed = _invoice(t, name="PostGrid", number="PG-7", cents=126)
    st.choose("postgrid", "not_ours", actor=t["board"])
    row = next(r for r in st.page(t["board"])["paid_services"] if r["service"] == "postgrid")
    assert row["open_invoices"] == [mailed]


# --- Who may ------------------------------------------------------------------------------------


@pytest.mark.parametrize("who", ["manager", "auditor", "owner"])
def test_only_the_board_takes_these_steps(t, who):
    rule = _approved(t)
    line = _top(t, cents=-9000)
    actor = t[who]
    for step in (
        lambda: st.choose("twilio", "not_ours", actor=actor),
        lambda: _propose(t, actor=actor),
        lambda: st.approve(rule.pk, actor=actor),
        lambda: st.stop(rule.pk, actor=actor),
        lambda: st.confirm(line.pk, actor=actor),
    ):
        with pytest.raises(PermissionDenied):
            step()
    assert st.page(actor) == {} and st.my_items(actor) == []


def test_a_member_the_vendors_disclosure_names_takes_no_step(t, monkeypatch):
    from operations import vendor_onboarding

    rule = _propose(t)
    line = _top(t, cents=-9000)
    Vendor.objects.create(name="Twilio")
    named = t["board2"].pk
    monkeypatch.setattr(
        vendor_onboarding, "person_conflicted", lambda user, vendor_id: user.pk == named
    )
    with pytest.raises(st.TopUpError):
        st.approve(rule.pk, actor=t["board2"])
    with pytest.raises(st.TopUpError):
        st.choose("twilio", "not_ours", actor=t["board2"])
    monkeypatch.setattr(vendor_onboarding, "person_conflicted", lambda *a: False)
    st.approve(rule.pk, actor=t["board2"])
    monkeypatch.setattr(
        vendor_onboarding, "person_conflicted", lambda user, vendor_id: user.pk == named
    )
    with pytest.raises(st.TopUpError):
        st.confirm(line.pk, note="A big one", actor=t["board2"])
    st.confirm(line.pk, note="A big one", actor=t["board"])


# --- The page ---------------------------------------------------------------------------------


def _post(client, action, **fields):
    page = client.post(reverse("service_costs"), {"action": action, **fields}, follow=True)
    assert page.status_code == 200
    return page.content.decode()


def test_the_page_from_the_first_answer_to_a_booked_top_up(t, client):
    line = _top(t, cents=-6000)
    client.force_login(t["board"])
    page = _post(client, "paid-how", service="twilio", how="prepaid")
    assert "Twilio: topped up in advance." in page and "Words in the bank" in page
    assert "Enter each limit in dollars" in _post(
        client, "topup-rule", service="twilio", contains="twilio", limit="lots", month_limit="1"
    )
    page = _post(
        client,
        "topup-rule",
        service="twilio",
        contains="twilio",
        category=t["cat"].pk,
        limit="50",
        month_limit="100.00",
    )
    rule = ServiceTopUpRule.objects.get()
    assert (rule.limit_cents, rule.month_limit_cents) == (5000, 10000)
    assert "waits for another board member" in page and "Approve the rule" not in page
    client.force_login(t["board2"])
    page = client.get(reverse("service_costs")).content.decode()
    # What waits for a person is at the top of the page.
    assert page.index("Approve the rule") < page.index('data-testid="sc-totals"')
    page = _post(client, "topup-approve", rule=rule.pk)
    assert f"sc-topup-{line.pk}" in page and "Book the top-up" in page
    assert "Add a note" in _post(client, "topup-confirm", line=line.pk)
    page = _post(client, "topup-confirm", line=line.pk, note="Two months at once")
    assert "The top-up is booked." in page and "sc-topups-waiting" not in page
    assert "booked by themselves" in page and "$60.00, confirmed by" in page
    assert "already dealt with" in _post(client, "topup-confirm", line="999999999")
    assert "no longer there" in _post(client, "topup-stop", rule="x")


def test_a_sysadmin_sees_the_costs_but_none_of_this(t, client):
    from community.models import Role
    from community.tests.factories import make_member

    _approved(t)
    _top(t, cents=-6000)
    admin = make_member(roles=[Role.SYSADMIN])
    client.force_login(admin)
    page = client.get(reverse("service_costs")).content.decode()
    assert "service-topups" not in page and "SAN FRANCISCO" not in page
    response = client.post(
        reverse("service_costs"), {"action": "paid-how", "service": "twilio", "how": "not_ours"}
    )
    assert response.status_code == 403 and st.prepaid("twilio")


@pytest.mark.parametrize(
    ("how", "words"),
    [("prepaid", "top-ups are the expense"), ("not_ours", "account yet, so nothing is entered")],
)
def test_postgrids_row_says_why_nothing_is_entered(t, how, words):
    st.choose("postgrid", how, actor=t["board"])
    row = service_costs._postgrid([OCT_6.replace(day=1)], {}, lambda service: True)
    assert words in row.what and not row.in_books and not row.link


# --- Found by the release review --------------------------------------------------------------


def test_a_payment_already_recorded_for_an_older_invoice_is_left_for_a_person(t):
    _approved(t)
    old = _invoice(t, day=OCT_6 - datetime.timedelta(days=30))
    Invoice.objects.filter(pk=old.pk).update(state="paid")
    InvoicePayment.objects.create(
        invoice=old, amount_cents=2000, paid_on=OCT_6, method="ach", recorded_by=t["board"]
    )
    _top(t)
    coding.apply_rules()
    assert not GLEntry.objects.exists()
    assert "A payment of this amount is recorded" in st.waiting()[0].reasons[-1]


def test_an_earlier_first_month_reaches_the_bills_already_switched_on(t):
    vendor = Vendor.objects.create(name="Amazon Web Services")
    last, this = st.first_months()[:2]
    st.choose("amazon", "after", first_month=this, actor=t["board"])
    si.set_rule("amazon", category_id=t["cat"].pk, vendor_id=vendor.pk, actor=t["board"])
    st.choose("amazon", "after", first_month=last, actor=t["board"])
    ServiceBill.objects.create(
        service="amazon",
        month=last,
        amount_micros=3_000_000,
        final=True,
        read_at=t["board"].date_joined,
    )
    si.enter_all()
    entered = Invoice.objects.get(service_bill__service="amazon")
    assert entered.amount_cents == 300
    # Moved later again: that month's open invoice is listed to be rejected or voided.
    st.choose("amazon", "after", first_month=this, actor=t["board"])
    assert st.open_invoices("amazon") == [entered]


def test_a_bill_held_from_before_the_association_pays_is_not_offered(t):
    vendor = Vendor.objects.create(name="Amazon Web Services")
    last, this = st.first_months()[:2]
    st.choose("amazon", "after", first_month=last, actor=t["board"])
    si.set_rule("amazon", category_id=t["cat"].pk, vendor_id=vendor.pk, actor=t["board"])
    ServiceBill.objects.create(
        service="amazon",
        month=last,
        amount_micros=3_000_000,
        final=True,
        read_at=t["board"].date_joined,
    )
    held = ServiceInvoice.objects.create(
        service="amazon", month=last, vendor=vendor, amount_cents=300, state="held"
    )
    assert list(si._held_rows()) == [held]
    st.choose("amazon", "after", first_month=this, actor=t["board"])
    assert not si._held_rows().exists()
    with pytest.raises(si.ServiceInvoiceError, match="didn't pay"):
        si.decide(held.pk, actor=t["board2"], cents=300)


def test_postgrids_first_month_counts_for_its_mailings_and_bills(t):
    last, this, coming = st.first_months()[:3]
    st.choose("postgrid", "after", first_month=coming, actor=t["board"])
    assert not print_mail.enters_invoice("postgrid")
    st.choose("postgrid", "after", first_month=this, actor=t["board"])
    assert print_mail.enters_invoice("postgrid")
    with pytest.raises(postgrid_trueup.TrueUpError, match="before the first month"):
        postgrid_trueup.record(month=last, bill_cents=500, actor=t["board"])


def test_a_retired_expense_line_holds_the_top_ups_and_says_so(t):
    _approved(t)
    ExpenseCategory.objects.filter(pk=t["cat"].pk).update(active=False)
    line = _top(t)
    assert st.held_line_ids([line]) == {line.pk}
    coding.apply_rules()
    assert not GLEntry.objects.exists()
    assert "no longer used" in st.waiting()[0].reasons[0]
    with pytest.raises(st.TopUpError, match="no longer used"):
        st.confirm(line.pk, note="Anyway", actor=t["board"])


def test_a_service_paid_in_advance_again_needs_its_rule_approved_again(t):
    rule = _approved(t)
    st.choose("twilio", "not_ours", actor=t["board"])
    assert st.state(rule).status == "ended"
    st.choose("gemini", "prepaid", actor=t["board"])
    other = _approved(t, service="gemini")  # the words are free now
    st.choose("twilio", "prepaid", actor=t["board"])
    assert [s.rule for s in st.in_force()] == [other]


def test_someone_the_disclosure_names_is_offered_nothing_and_ends_nothing(t, client, monkeypatch):
    from operations import vendor_onboarding

    rule = _approved(t)
    _top(t, cents=-9000)
    Vendor.objects.create(name="Twilio")
    named = t["board2"].pk
    monkeypatch.setattr(
        vendor_onboarding, "person_conflicted", lambda user, vendor_id: user.pk == named
    )
    with pytest.raises(st.TopUpError):
        st.stop(rule.pk, actor=t["board2"])
    assert st.state(rule).status == "approved"
    assert st.my_items(t["board2"]) == [] and len(st.my_items(t["board"])) == 1
    client.force_login(t["board2"])
    page = client.get(reverse("service_costs")).content.decode()
    assert "sc-barred-twilio" in page
    for button in ("topup-confirm", "topup-stop", "topup-rule"):
        assert f'value="{button}"' not in page
    client.force_login(t["board"])
    assert 'value="topup-confirm"' in client.get(reverse("service_costs")).content.decode()


def test_the_portals_own_top_ups_suggest_no_general_rule(t):
    _approved(t)
    for day in (6, 7, 8, 9):
        _top(t, day=OCT_6.replace(day=day))
    coding.apply_rules()
    assert GLEntry.objects.count() == 4 and coding.rule_suggestions() == []


@pytest.mark.parametrize(
    ("name", "text", "said"),
    [
        ("UGI", "UGI UTILITIES AUTOPAY", True),
        ("AT&T", "AT&T PAYMENT", True),
        ("PPL Electric Utilities", "PPL EU AUTOPAY", True),
        ("The Paving People", "ACH PAVING", True),
        ("ABC Co", "ACH SOMEBODY CO", False),
        ("Lakeview Paving", "ACH SOMEBODY ELSE", False),
    ],
    ids=["short", "ampersand", "short-first", "the", "suffix-only", "other"],
)
def test_the_bank_names_the_vendor(name, text, said):
    assert st._named(name, set(st._words(text))) is said


def test_a_masked_copys_rule_fits_no_line_by_accident():
    from core import maskcopy_fields as fields

    assert fields.FIELDS["operations.ServiceTopUpRule"]["contains"] == fields.REF


def test_a_service_the_portal_cant_read_says_who_enters_its_bill(t, client):
    st.choose("gemini", "after", first_month=st.first_months()[1], actor=t["board"])
    client.force_login(t["board"])
    assert "sc-by-hand-gemini" in client.get(reverse("service_costs")).content.decode()


def test_a_finished_send_says_whether_an_invoice_was_entered():
    from comms.service_send import result_words

    done = {"provider": "postgrid", "live": True, "pieces": 1, "estimated_cents": 106}
    assert "invoice for the board's approval" in result_words({**done, "invoice": True})[0][1]
    assert "No invoice is entered" in result_words({**done, "invoice": False})[0][1]


@pytest.mark.parametrize("stopped", [False, True])
def test_bills_switched_on_late_still_start_with_the_first_month_paid(t, stopped):
    """The month the board chose months ago, not last month: an owed bill is never skipped."""
    vendor = Vendor.objects.create(name="Amazon Web Services")
    last = st.first_months()[0]
    first = service_costs.add_months(last, -1)
    ServiceBilling.objects.create(
        service="amazon", how="after", first_month=first, set_by=t["board"]
    )
    if stopped:
        ServiceInvoiceRule.objects.create(
            service="amazon",
            vendor=vendor,
            category=t["cat"],
            first_month=last,
            set_by=t["board"],
            active=False,
        )
    ServiceBill.objects.create(
        service="amazon",
        month=first,
        amount_micros=3_000_000,
        final=True,
        read_at=t["board"].date_joined,
    )
    rule = si.set_rule("amazon", category_id=t["cat"].pk, vendor_id=vendor.pk, actor=t["board"])
    assert rule.first_month == first
    assert Invoice.objects.get().service_bill.month == first


def test_how_it_is_paid_is_read_again_once_nobody_else_can_change_it(t, monkeypatch):
    """Somebody says "not ours" between the first look and the lock."""
    vendor = Vendor.objects.create(name="Amazon Web Services")
    st.choose("amazon", "after", first_month=st.first_months()[0], actor=t["board"])
    real, seen = si.lock, []

    def lock(model, *keys, **kw):
        if model is ServiceBilling and not seen:
            seen.append(1)
            ServiceBilling.objects.filter(service="amazon").update(how="not_ours", first_month=None)
        return real(model, *keys, **kw)

    monkeypatch.setattr(si, "lock", lock)
    with pytest.raises(si.ServiceInvoiceError, match="not on the association's account"):
        si.set_rule("amazon", category_id=t["cat"].pk, vendor_id=vendor.pk, actor=t["board"])
    assert seen and not ServiceInvoiceRule.objects.exists()


def test_with_books_switched_off_nothing_waits_and_the_page_says_so(client, t):
    _approved(t)
    _top(t)
    assert len(st.waiting()) == 1
    features.set_feature("books", False, actor=t["board"])
    assert st.waiting() == [] and st.book_waiting() == 0
    client.force_login(t["board"])
    html = client.get(reverse("service_costs")).content.decode()
    assert "so nothing is booked" in html and "They are booked by themselves" not in html


def test_a_top_up_that_could_not_be_booked_says_how_to_find_out_why(client, t):
    _approved(t)
    _top(t)
    client.force_login(t["board"])
    html = client.get(reverse("service_costs")).content.decode()
    assert "The portal hasn't booked this one by itself" in html


def test_the_answer_and_the_switch_for_bills_never_run_at_the_same_time(t, monkeypatch):
    """Both take the invoice rule's lock first, also while there is no rule yet."""
    real, taken = st.lock, []
    monkeypatch.setattr(st, "lock", lambda m, *k, **kw: (taken.append((m, *k)), real(m, *k, **kw)))
    st.choose("amazon", "after", first_month=st.first_months()[0], actor=t["board"])
    one = (ServiceInvoiceRule, list(si.VENDORS).index("amazon"))
    assert taken[0] == one and taken[1][0] is ServiceBilling
    monkeypatch.undo()
    taken.clear()
    real_si = si.lock
    monkeypatch.setattr(
        si, "lock", lambda m, *k, **kw: (taken.append((m, *k)), real_si(m, *k, **kw))
    )
    si.set_rule("amazon", category_id=t["cat"].pk, add_vendor=True, actor=t["board"])
    assert taken[0] == one and taken[1][0] is ServiceBilling
