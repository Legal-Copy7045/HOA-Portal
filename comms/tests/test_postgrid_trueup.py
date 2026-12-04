"""PostGrid's monthly bill against the portal's estimates (owner 2026-11-30)."""

import datetime

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import postgrid_trueup as trueup
from comms.models import PostGridTrueUp, ProviderMailing
from comms.tests.test_print_mail import (
    _case_copy,
    _live,
    w,  # noqa: F401 - the shared fixture
)
from community.models import Role
from community.tests.factories import make_member
from documents.attachments import attachments_for
from documents.models import ScanResult
from operations.models import Invoice

pytestmark = pytest.mark.django_db


def _sent(w, settings):  # noqa: F811
    from comms import print_mail

    from comms import papermail

    _live(w, settings)
    # A one-page letter with nothing enclosed: $1.16 with the address page.
    mailing = papermail.create_mailing(
        actor=w["board"],
        defaults=papermail.source_defaults(),
        subject="Pool opening (test)",
        body="Dear {owner_names},\n\nThe pool opens soon.",
        everyone=True,
        lot_id=w["lot_a"].pk,
    )
    return print_mail.send(mailing, actor=w["board"], category=w["postage"])


def _this_month():
    return timezone.localdate().replace(day=1)


def test_a_higher_bill_enters_the_difference_as_postgrids_invoice(w, settings):  # noqa: F811
    result = _sent(w, settings)
    assert trueup.estimated_cents(_this_month()) == result.estimated_cents == 116
    row = trueup.record(month=_this_month(), bill_cents=200, actor=w["manager"])
    assert row.difference_cents == 84 and row.estimated_cents == 116
    invoice = row.invoice
    assert invoice.vendor.name == "PostGrid" and invoice.amount_cents == 84
    assert invoice.number == f"PG-BILL-{_this_month():%Y-%m}" and invoice.state == "draft"
    ev = AuditEvent.objects.get(action="mailing.postgrid_trued_up")
    assert ev.metadata["difference_cents"] == 84 and ev.metadata["invoice_id"] == invoice.pk


def test_a_lower_bill_posts_nothing(w, settings):  # noqa: F811
    _sent(w, settings)
    before = Invoice.objects.count()
    row = trueup.record(month=_this_month(), bill_cents=100, actor=w["board"])
    assert row.difference_cents == -16 and row.invoice is None
    assert Invoice.objects.count() == before


def test_once_per_month_until_corrected(w, settings):  # noqa: F811
    _sent(w, settings)
    first = trueup.record(month=_this_month(), bill_cents=116, actor=w["board"])
    with pytest.raises(trueup.TrueUpError):
        trueup.record(month=_this_month(), bill_cents=120, actor=w["board"])
    with pytest.raises(trueup.TrueUpError):
        trueup.reverse(first, reason="", actor=w["board"])
    reversal = trueup.reverse(first, reason="Typed the wrong total", actor=w["board"])
    assert reversal.reverses == first and reversal.bill_cents == -116
    again = trueup.record(month=_this_month(), bill_cents=130, actor=w["board"])
    assert again.difference_cents == 14
    with pytest.raises(trueup.TrueUpError):
        trueup.reverse(first, reason="Twice", actor=w["board"])
    assert PostGridTrueUp.objects.unscoped("t").count() == 3


def test_a_month_not_yet_started_is_refused(w):  # noqa: F811
    nxt = (_this_month() + datetime.timedelta(days=40)).replace(day=1)
    with pytest.raises(trueup.TrueUpError):
        trueup.record(month=nxt, bill_cents=100, actor=w["board"])


def test_other_months_and_test_mode_mailings_are_not_counted(w, settings):  # noqa: F811
    from comms import print_mail

    _case, _letter, mailing = _case_copy(w)
    print_mail.send(mailing, actor=w["board"], category=w["postage"])  # test key: not live
    assert trueup.estimated_cents(_this_month()) == 0
    last = (_this_month() - datetime.timedelta(days=1)).replace(day=1)
    assert trueup.estimated_cents(last) == 0
    assert ProviderMailing.objects.unscoped("t").filter(live=False).count() == 1


def test_the_bill_file_is_checked_and_scanned(w, settings, monkeypatch):  # noqa: F811
    from documents import attachments

    _sent(w, settings)
    monkeypatch.setattr(attachments, "scan", lambda f: (ScanResult.CLEAN, "test"))
    bill = SimpleUploadedFile("bill.csv", b"date,amount\n2026-11-30,2.00\n", "text/csv")
    row = trueup.record(month=_this_month(), bill_cents=200, bill_file=bill, actor=w["board"])
    assert [a.label for a in attachments_for(row)] == ["PostGrid's bill"]


def test_an_infected_bill_file_stores_nothing(w, settings, monkeypatch):  # noqa: F811
    from documents import attachments

    _sent(w, settings)
    monkeypatch.setattr(attachments, "scan", lambda f: (ScanResult.INFECTED, "test"))
    bill = SimpleUploadedFile("bill.pdf", b"%PDF-1.4\n%%EOF\n", "application/pdf")
    with pytest.raises(trueup.TrueUpError):
        trueup.record(month=_this_month(), bill_cents=200, bill_file=bill, actor=w["board"])
    assert not PostGridTrueUp.objects.unscoped("t").exists()


def test_the_page_for_the_board_and_manager_only(w, settings, client):  # noqa: F811
    _sent(w, settings)
    url = reverse("postgrid_bill")
    for who in ("board", "manager"):
        client.force_login(w[who])
        # The page opens on last month (the usual bill); this month on request.
        page = client.get(url, {"month": f"{_this_month():%Y-%m}"}).content.decode()
        assert 'data-testid="postgrid-estimate">$1.16<' in page
    client.force_login(w["manager"])
    client.post(url, {"action": "record", "month": f"{_this_month():%Y-%m}", "bill": "2.00"})
    assert PostGridTrueUp.objects.unscoped("t").get().difference_cents == 84
    for user in (
        w["owner_a"],
        make_member(roles=[Role.AUDITOR]),
        make_member(roles=[Role.SYSADMIN]),
    ):
        client.force_login(user)
        assert client.get(url).status_code == 404
        assert client.post(url, {"month": "2026-11", "bill": "1.00"}).status_code == 404
    assert PostGridTrueUp.objects.unscoped("t").count() == 1


# --- A lower bill prepares an adjusting journal entry (owner 2026-11-30) ---------------------


def _books(w):  # noqa: F811
    from core.policy import SYSTEM
    from ledger.books import funds
    from ledger.books.models import Fund
    from ledger.models import AccountingSetup, BankConnection

    funds.ensure_default_categories()
    setup = AccountingSetup.get()
    setup.opening_cash_on = _this_month() - datetime.timedelta(days=40)
    setup.opening_cash_cents = 100000
    setup.save()
    op = BankConnection.objects.create(provider="file", display_name="Op", created_by=w["board"])
    funds.save_account(
        op, fund=Fund.OPERATING, is_primary=True, opening_balance_cents=100000, actor=SYSTEM
    )


def test_a_lower_bill_prepares_an_adjusting_entry_waiting_for_a_second_member(w, settings):  # noqa: F811
    from ledger.books import adjustments, funds
    from ledger.models_adjustments import JournalLine

    _books(w)
    _sent(w, settings)
    row = trueup.record(month=_this_month(), bill_cents=100, actor=w["board"])
    entry = row.journal_entry
    assert entry is not None and row.journal_problem == ""
    assert adjustments.status(entry) == "waiting"
    assert entry.reason.startswith(f"PostGrid bill {_this_month():%Y-%m} lower than the estimates")
    assert entry.basis == "accrual" and entry.total_cents == 16
    lines = {
        (x.account, x.debit_cents, x.credit_cents) for x in JournalLine.objects.filter(entry=entry)
    }
    assert lines == {(funds.PAYABLE_ACCOUNT, 16, 0), ("5350 Postage and printing", 0, 16)}
    # The person who entered it cannot approve it; another board member does.
    with pytest.raises(adjustments.JournalError):
        adjustments.approve(entry, actor=w["board"])
    adjustments.approve(entry, actor=w["board2"])
    assert adjustments.status(entry) == "approved"


def test_the_manager_prepares_it_and_a_board_member_approves(w, settings, client):  # noqa: F811
    from ledger.books import adjustments

    _books(w)
    _sent(w, settings)
    row = trueup.record(month=_this_month(), bill_cents=100, actor=w["manager"])
    assert row.journal_entry is not None
    with pytest.raises(Exception):  # noqa: B017 - the manager never approves
        adjustments.approve(row.journal_entry, actor=w["manager"])
    client.force_login(w["manager"])
    page = client.get(reverse("postgrid_bill")).content.decode()
    assert 'data-testid="postgrid-journal-waiting">Waiting for a second board member<' in page
    adjustments.approve(row.journal_entry, actor=w["board"])


def test_without_the_books_the_true_up_is_kept_and_says_why(w, settings):  # noqa: F811
    _sent(w, settings)
    row = trueup.record(month=_this_month(), bill_cents=100, actor=w["board"])
    assert row.journal_entry is None and "No adjusting entry was prepared" in row.journal_problem
    assert PostGridTrueUp.objects.unscoped("t").count() == 1


def test_no_permission_to_enter_journal_entries_is_said_plainly(w, settings, monkeypatch):  # noqa: F811
    from core import policy

    _books(w)
    _sent(w, settings)
    real = policy.can
    monkeypatch.setattr(
        policy, "can", lambda user, action: action != "books.journal_enter" and real(user, action)
    )
    row = trueup.record(month=_this_month(), bill_cents=100, actor=w["board"])
    assert row.journal_entry is None
    assert row.journal_problem.startswith("You may not enter journal entries")


def test_a_correction_waits_until_its_invoice_is_rejected_and_reentry_works(w, settings):  # noqa: F811
    # BUG-006 (0.55.0 full check): correcting a month left its invoice in force
    # and entering the month again with a higher bill crashed on the number.
    from operations import services as ops

    _sent(w, settings)
    first = trueup.record(month=_this_month(), bill_cents=200, actor=w["board"])
    with pytest.raises(trueup.TrueUpError, match="Reject or void its invoice"):
        trueup.reverse(first, reason="Wrong total", actor=w["board"])
    ops.INVOICE.apply(first.invoice, "void", actor=w["board2"], note="Wrong total")
    trueup.reverse(first, reason="Wrong total", actor=w["board"])
    again = trueup.record(month=_this_month(), bill_cents=250, actor=w["board"])
    assert again.invoice.number == f"PG-BILL-{_this_month():%Y-%m}-2"
    assert again.invoice.amount_cents == 134


def test_a_correction_waits_until_its_journal_entry_is_refused(w, settings):  # noqa: F811
    from ledger.books import adjustments

    _books(w)
    _sent(w, settings)
    first = trueup.record(month=_this_month(), bill_cents=100, actor=w["board"])
    with pytest.raises(trueup.TrueUpError, match="Refuse its adjusting journal entry"):
        trueup.reverse(first, reason="Wrong total", actor=w["board"])
    adjustments.refuse(first.journal_entry, note="Wrong total", actor=w["board2"])
    trueup.reverse(first, reason="Wrong total", actor=w["board"])
    again = trueup.record(month=_this_month(), bill_cents=90, actor=w["board"])
    assert again.journal_entry is not None and again.journal_entry != first.journal_entry


def test_a_correction_works_once_its_approved_entry_is_reversed(w, settings):  # noqa: F811
    # BUG-002 (0.56.0 review): an approved entry kept outcome "approved" for
    # good, so the true-up could never be corrected even after the reversal.
    from ledger.books import adjustments

    _books(w)
    _sent(w, settings)
    first = trueup.record(month=_this_month(), bill_cents=100, actor=w["board"])
    entry = first.journal_entry
    adjustments.approve(entry, actor=w["board2"])
    with pytest.raises(trueup.TrueUpError, match="Refuse its adjusting journal entry"):
        trueup.reverse(first, reason="Wrong total", actor=w["board"])
    reversal = adjustments.reverse(
        entry, entry_on=entry.entry_on, reason="Wrong total", actor=w["board"]
    )
    # The reversal waits for a second member: the entry still stands.
    with pytest.raises(trueup.TrueUpError, match="Refuse its adjusting journal entry"):
        trueup.reverse(first, reason="Wrong total", actor=w["board"])
    adjustments.approve(reversal, actor=w["board2"])
    trueup.reverse(first, reason="Wrong total", actor=w["board"])
    again = trueup.record(month=_this_month(), bill_cents=90, actor=w["board"])
    assert again.journal_entry is not None and again.journal_entry != entry
    # Nothing was edited: the original entry is still approved.
    entry.refresh_from_db()
    assert adjustments.status(entry) == "approved"
