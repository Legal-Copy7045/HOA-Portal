# ruff: noqa: F811  (the shared fixtures)
"""A send that shows its cost authorizes it (D-SEND-AUTHORIZES): nobody approves that
invoice again, anybody else's send goes to the board, and nothing here undoes a send."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import papermail, print_mail, service_send
from comms import postgrid_trueup as trueup
from comms.mail_prices import KEYS
from comms.models import PaperMailSettings
from comms.tests.test_postgrid_trueup import _sent, _this_month
from comms.tests.test_print_mail import _case_copy, _live, w  # noqa: F401
from community.tests.factories import make_member
from core.append_only import AppendOnlyError
from core.models import FeatureSetting
from core.policy import SYSTEM
from documents.attachments import attachments_for
from ledger.bankfeeds import services as feeds
from ledger.books import funds
from ledger.books.models import Fund, InvoiceAccrual
from ledger.models import AccountingSetup, BankTransaction, JournalEntry
from operations import authorize, services, standing, use_charges, vendor_onboarding
from operations.models import ExpenseCategory, Invoice, SpendAuthorization, Vendor

pytestmark = pytest.mark.django_db


def _mailing(w):
    return papermail.create_mailing(
        actor=w["board"],
        defaults=papermail.source_defaults(),
        subject="Pool opening (test)",
        body="Dear {owner_names},\n\nThe pool opens soon.",
        everyone=True,
        lot_id=w["lot_a"].pk,
    )


def test_a_board_members_send_authorizes_its_cost(w, settings, client):
    result = _sent(w, settings)
    invoice = result.invoice
    assert (invoice.state, invoice.amount_cents) == ("approved", 106)
    row = invoice.authorization
    assert (row.person, row.standing, row.estimated_cents) == (w["board"], None, 106)
    assert not invoice.approvals.exists()
    assert InvoiceAccrual.objects.filter(invoice=invoice).exists()  # in the books
    event = AuditEvent.objects.get(action="invoice.authorized")
    assert event.actor == w["board"] and event.metadata["basis"] == "person"
    with pytest.raises(AppendOnlyError):
        row.save()
    client.force_login(w["board2"])
    page = client.get(reverse("invoice_detail", args=[invoice.pk])).content.decode()
    assert "authorized this cost" in page and "Nobody has to approve it again" in page


def test_the_send_page_says_so_before_the_send(w, settings, client):
    _live(w, settings)
    mailing = _mailing(w)
    for who, words in (("board", "Sending it authorizes this cost"), ("manager", "A board member")):
        client.force_login(w[who])
        page = client.get(reverse("paper_mail_detail", args=[mailing.pk])).content.decode()
        assert words in page and "about $1.06" in page


def test_a_managers_send_goes_to_the_board_with_a_page_about_it(w, settings):
    _live(w, settings)
    invoice = print_mail.send(_mailing(w), actor=w["manager"], category=w["postage"]).invoice
    assert invoice.state == "pending_approval" and invoice.entered_by == w["manager"]
    assert not SpendAuthorization.objects.exists()
    (page,) = attachments_for(invoice)
    assert page.label == "What the mailing cost"
    services.approve(invoice, actor=w["board"])
    invoice.refresh_from_db()
    assert invoice.state == "approved"


def test_an_amount_that_needs_two_approvals_still_gets_them(w, settings, monkeypatch):
    monkeypatch.setattr(services, "_approvals_by_rule", lambda invoice: 2)
    invoice = _sent(w, settings).invoice
    assert (invoice.state, invoice.required_approvals) == ("pending_approval", 2)


def test_a_senders_own_interest_goes_to_the_board(w, settings, monkeypatch):
    monkeypatch.setattr(services, "own_interest", lambda user, invoice: "It is their own")
    assert _sent(w, settings).invoice.state == "pending_approval"


def test_a_send_authorizes_only_about_what_it_showed(w, settings, monkeypatch):
    assert authorize.allows(100, 100 + 25_00) and not authorize.allows(100, 101 + 25_00)
    assert authorize.allows(80_00, 120_00) and not authorize.allows(80_00, 120_01)
    monkeypatch.setattr(authorize, "OVER_CENTS", 0)
    monkeypatch.setattr(print_mail.Plan, "total_cents", property(lambda self: 50))
    invoice = _sent(w, settings).invoice  # $1.06 came out, $0.50 was on the page
    assert invoice.state == "pending_approval" and not SpendAuthorization.objects.exists()


def test_a_price_that_rises_after_send_was_pressed_is_not_what_was_shown(w, settings, monkeypatch):
    _live(w, settings)
    mailing = _mailing(w)
    send, _made = service_send.queue(
        mailing, actor=w["board"], category=w["postage"], background=False
    )
    assert send.shown_cents == 106
    monkeypatch.setattr(authorize, "OVER_CENTS", 0)
    monkeypatch.setattr(print_mail.mail_prices, "current", lambda: dict.fromkeys(KEYS, 50_00))
    service_send.run(send.pk)
    invoice = print_mail.provider_mailing(mailing).invoice
    assert invoice.amount_cents > 159 and invoice.state == "pending_approval"


def test_an_automation_turned_off_while_it_sends_approves_nothing(w, charged):
    result, _charge = charged
    st = use_charges.in_force(result.invoice.vendor_id)
    invoice = services.create_invoice(
        vendor=result.invoice.vendor,
        number="PG-LATE",
        invoice_date=timezone.localdate(),
        amount_cents=106,
        category=w["postage"],
        actor=SYSTEM,
    )
    standing.stop(st.approval.pk, actor=w["board"])
    authorize.after_send(
        invoice, actor=SYSTEM, standing=st.approval, shown_cents=106, what="Paper mail"
    )
    invoice.refresh_from_db()
    assert invoice.state == "pending_approval"


def test_an_invoice_that_stays_a_draft_is_told_to_the_board(w, settings, monkeypatch):
    """#786: the letters went; an invoice nobody was asked about is failed work."""
    from core import failed_work
    from core.models import FailedWork

    def broken(*args, **kwargs):
        raise OSError("the file store is down")

    monkeypatch.setattr(authorize, "allows", broken)
    invoice = _sent(w, settings).invoice
    row = FailedWork.objects.get()
    assert (row.name, row.count) == ("mailing_invoice", 1) and row.key.endswith(f":{invoice.pk}")
    assert failed_work.title(row) == "The cost of 1 mailing was not sent on for approval"
    assert "Invoices" in failed_work.work_of(row).do


def test_nobody_changes_an_invoice_the_send_approved(w, settings):
    Vendor.objects.create(name="PostGrid", active=False)
    invoice = _sent(w, settings).invoice
    assert invoice.state == "pending_approval"
    with pytest.raises(services.OperationsError, match="already approved"):
        services.set_books_details(invoice, fund=Fund.RESERVE, actor=w["manager"])
    with pytest.raises(services.OperationsError, match="already approved"):
        services.change_expense_line(invoice, w["postage"].pk, actor=w["board2"])


def test_approving_the_vendor_approves_what_waited(w, settings, django_capture_on_commit_callbacks):
    vendor = Vendor.objects.create(name="PostGrid", active=False)
    invoice = _sent(w, settings).invoice
    rnd = vendor_onboarding.submit_without_form(vendor, vendor_type="online", actor=w["manager"])
    with django_capture_on_commit_callbacks(execute=True):
        vendor_onboarding._activate(rnd, vendor_onboarding.latest_submission(rnd))
    invoice.refresh_from_db()
    assert invoice.state == "approved"


def test_a_vendor_the_board_has_not_approved_holds_it_until_then(w, settings):
    vendor = Vendor.objects.create(name="PostGrid", active=False)
    invoice = _sent(w, settings).invoice
    assert invoice.state == "pending_approval"
    assert authorize.finish_waiting() == 0
    Vendor.objects.filter(pk=vendor.pk).update(active=True)
    assert authorize.finish_waiting() == 1
    invoice.refresh_from_db()
    assert invoice.state == "approved"


def test_trouble_with_the_invoice_never_undoes_the_send(w, settings, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("no")

    monkeypatch.setattr(authorize, "authorize", broken)
    result = _sent(w, settings)
    assert result.invoice.state == "draft" and result.provider_mailing.live
    assert papermail.closing_event(result.provider_mailing.mailing).kind == "mailed"
    monkeypatch.undo()
    # The worker, going on after a stop, authorizes what the send left.
    send = service_send.ServiceSend(mailing=result.provider_mailing.mailing)
    got = service_send._result_from(result.provider_mailing, send)
    assert got["authorized"] and Invoice.objects.get().state == "approved"


def test_the_words_after_a_send(w):
    base = {"live": True, "pieces": 1, "estimated_cents": 106, "invoice": True}
    said = service_send.result_words({**base, "authorized": True})[0][1]
    assert "This send authorized it" in said
    assert "for the board's approval" in service_send.result_words(base)[0][1]


# --- The usual expense line ---------------------------------------------------------------


def test_each_type_of_mailing_has_its_usual_expense_line(w, settings, client):
    legal = ExpenseCategory.objects.create(code="5390", name="Legal notices")
    _case, _letter, notice = _case_copy(w)
    letter = _mailing(w)
    assert print_mail.default_category(print_mail.mail_type(notice)) == w["postage"]
    client.force_login(w["board"])
    url = reverse("paper_mail_settings")
    form = client.get(url).context["form"]
    data = {k: v for k, v in form.initial.items() if v is not None and v is not False}
    assert client.post(url, {**data, "line_collections": legal.pk}).status_code == 302
    assert PaperMailSettings.get().expense_lines == {"collections": legal.pk}
    assert print_mail.default_category(print_mail.mail_type(notice)) == legal
    assert print_mail.default_category(print_mail.mail_type(letter)) == w["postage"]
    assert client.get(url).context["form"]["line_collections"].value() == legal.pk
    _live(w, settings)
    page = client.get(reverse("paper_mail_detail", args=[notice.pk])).content.decode()
    assert f'value="{legal.pk}" selected' in page
    ExpenseCategory.objects.filter(pk=legal.pk).update(active=False)  # retired since
    assert print_mail.default_category("collections") == w["postage"]


# --- PostGrid's charge and its bill -------------------------------------------------------


@pytest.fixture
def charged(w, settings):
    """PostGrid's charges settle by themselves, within $1.00 of the estimate."""
    for key in ("bank_feeds", "books"):
        FeatureSetting.objects.update_or_create(key=key, defaults={"enabled": True})
    funds.ensure_default_categories()
    setup = AccountingSetup.get()
    setup.opening_cash_on = timezone.localdate() - datetime.timedelta(days=400)
    setup.save()
    conn = feeds.add_file_account(display_name="Operating", actor=w["board"])
    funds.save_account(
        conn, fund=Fund.OPERATING, is_primary=True, opening_balance_cents=0, actor=SYSTEM
    )
    result = _sent(w, settings)
    row = standing.propose(
        use_charges.KIND,
        limits={"charge_cents": 100_00, "tolerance_cents": 1_00},
        vendor=result.invoice.vendor,
        actor=w["board"],
    )
    standing.approve(row.pk, actor=w["board2"])

    def charge(cents):
        BankTransaction.objects.create(
            connection=conn,
            bank_id="pg1",
            posted_on=timezone.localdate(),
            amount_cents=-cents,
            description="DEBIT CARD PURCHASE POSTGRID",
            source="csv",
        )
        return use_charges.settle_waiting()

    return result, charge


@pytest.mark.parametrize(("cents", "words"), [(126, "$0.20 more"), (100, "$0.06 less")])
def test_the_mailing_shows_what_the_bank_charged(w, charged, client, cents, words):
    result, charge = charged
    assert charge(cents) == 1
    client.force_login(w["board"])
    url = reverse("paper_mail_detail", args=[result.provider_mailing.mailing_id])
    page = " ".join(client.get(url).content.decode().split())
    assert "estimated $1.06" in page and words in page
    invoice = reverse("invoice_detail", args=[result.invoice.pk])
    assert words in client.get(invoice).content.decode()
    # The bill of the same amount then has nothing to add.
    row = trueup.record(month=_this_month(), bill_cents=cents, actor=w["board"])
    assert row.difference_cents == 0 and row.invoice is None


def test_a_bill_within_the_tolerance_needs_no_approval_and_the_charge_pays_it(w, charged):
    _result, charge = charged
    row = trueup.record(month=_this_month(), bill_cents=126, actor=w["manager"])
    assert row.invoice.state == "approved" and row.invoice.authorization.standing is not None
    assert charge(126) == 1
    assert set(Invoice.objects.values_list("state", flat=True)) == {"paid"}


def test_a_bill_with_no_mailing_on_it_waits_for_the_board(w, charged):
    row = trueup.record(
        month=_this_month(), bill_cents=90, bill_number="X1", pieces=[], actor=w["manager"]
    )
    assert row.invoice.state == "draft"


def test_a_bills_difference_is_matched_with_its_own_mailing(w, charged, settings):
    result, charge = charged
    later = _sent(w, settings)  # went out before the first one's bill came
    row = trueup.record(
        month=_this_month(),
        bill_cents=126,
        pieces=[f"m{result.provider_mailing.pk}"],
        actor=w["board"],
    )
    assert charge(126) == 1
    for invoice, state in ((result.invoice, "paid"), (row.invoice, "paid"), (later.invoice, None)):
        invoice.refresh_from_db()
        assert invoice.state == (state or "approved")
    assert not Invoice.objects.filter(number__startswith="CHARGE-").exists()


def test_a_bill_of_two_mailings_charged_one_by_one_isnt_counted_twice(w, charged, settings):
    result, charge = charged
    later = _sent(w, settings)
    row = trueup.record(
        month=_this_month(),
        bill_cents=232,
        pieces=[f"m{r.provider_mailing.pk}" for r in (result, later)],
        actor=w["board"],
    )
    assert charge(116) == 0
    (waiting,) = use_charges.waiting()
    assert f"{row.invoice.number} already holds a difference" in waiting.why
    with pytest.raises(use_charges.ChargeError, match="already holds a difference"):
        use_charges.accept(waiting.line, [result.invoice.pk], actor=w["board"])
    services.INVOICE.apply(row.invoice, "void_approved", actor=w["board2"], note="Charged singly")
    assert use_charges.settle_waiting() == 1


def test_a_bill_whose_difference_a_lower_charge_entered_again_is_not_corrected(w, charged):
    result, charge = charged
    wider = standing.propose(
        use_charges.KIND,
        limits={"charge_cents": 100_00, "tolerance_cents": 5_00},
        vendor=result.invoice.vendor,
        actor=w["board"],
    )
    standing.approve(wider.pk, actor=w["board2"])
    row = trueup.record(month=_this_month(), bill_cents=300, actor=w["board"])
    assert row.invoice.state == "approved" and charge(290) == 1
    row.invoice.refresh_from_db()
    assert row.invoice.state == "void"  # the larger one carries the correction
    with pytest.raises(trueup.TrueUpError, match="Undo that payment"):
        trueup.reverse(row, reason="Typed wrong", actor=w["board"])


def test_a_bill_outside_the_tolerance_waits_for_the_board(w, charged):
    _result, charge = charged
    row = trueup.record(month=_this_month(), bill_cents=300, actor=w["manager"])
    assert row.invoice.state == "draft"
    assert charge(300) == 0


def test_a_lower_bill_leaves_the_correction_to_the_charge(w, charged):
    _result, charge = charged
    row = trueup.record(month=_this_month(), bill_cents=100, actor=w["board"])
    assert row.journal_entry is None and "bank charge settles" in row.journal_problem
    assert not JournalEntry.objects.exists()
    assert charge(100) == 1


def test_anybody_elses_page_shows_no_send(w, settings, client):
    result = _sent(w, settings)
    client.force_login(make_member())
    url = reverse("paper_mail_detail", args=[result.provider_mailing.mailing_id])
    assert client.get(url).status_code in (403, 404)
