"""PostGrid's monthly bill against the portal's estimates (owner 2026-11-30)."""

import datetime

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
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
from core.scoping import system_access
from documents.attachments import attachments_for
from documents.models import ScanResult
from operations.models import Invoice

pytestmark = pytest.mark.django_db


def _sent(w, settings):  # noqa: F811
    from comms import papermail, print_mail

    _live(w, settings)
    # A one-page letter with nothing enclosed: $1.06 with both addresses on it.
    mailing = papermail.create_mailing(
        actor=w["board"],
        defaults=papermail.source_defaults(),
        subject="Pool opening (test)",
        body="Dear {owner_names},\n\nThe pool opens soon.",
        everyone=True,
        lot_id=w["lot_a"].pk,
    )
    return print_mail.send(mailing, actor=w["board"], category=w["postage"])


def _estimate(month):
    return sum(p.cents for p in trueup.suggested(*trueup.month_dates(month)))


def _this_month():
    return timezone.localdate().replace(day=1)


def test_a_higher_bill_enters_the_difference_as_postgrids_invoice(w, settings):  # noqa: F811
    result = _sent(w, settings)
    assert _estimate(_this_month()) == result.estimated_cents == 106
    row = trueup.record(month=_this_month(), bill_cents=200, actor=w["manager"])
    assert row.difference_cents == 94 and row.estimated_cents == 106
    invoice = row.invoice
    assert invoice.vendor.name == "PostGrid" and invoice.amount_cents == 94
    assert invoice.number == f"PG-BILL-{_this_month():%Y-%m}" and invoice.state == "draft"
    ev = AuditEvent.objects.get(action="mailing.postgrid_trued_up")
    assert ev.metadata["difference_cents"] == 94 and ev.metadata["invoice_id"] == invoice.pk


def test_a_lower_bill_posts_nothing(w, settings):  # noqa: F811
    _sent(w, settings)
    before = Invoice.objects.count()
    row = trueup.record(month=_this_month(), bill_cents=100, actor=w["board"])
    assert row.difference_cents == -6 and row.invoice is None
    assert Invoice.objects.count() == before


def test_once_per_month_until_corrected(w, settings):  # noqa: F811
    _sent(w, settings)
    first = trueup.record(month=_this_month(), bill_cents=106, actor=w["board"])
    with pytest.raises(trueup.TrueUpError):
        trueup.record(month=_this_month(), bill_cents=120, actor=w["board"])
    with pytest.raises(trueup.TrueUpError):
        trueup.reverse(first, reason="", actor=w["board"])
    reversal = trueup.reverse(first, reason="Typed the wrong total", actor=w["board"])
    assert reversal.reverses == first and reversal.bill_cents == -106
    again = trueup.record(month=_this_month(), bill_cents=130, actor=w["board"])
    assert again.difference_cents == 24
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
    assert _estimate(_this_month()) == 0
    last = (_this_month() - datetime.timedelta(days=1)).replace(day=1)
    assert _estimate(last) == 0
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
        assert 'data-testid="postgrid-estimate">$1.06<' in page
    client.force_login(w["manager"])
    client.post(url, {"action": "record", "month": f"{_this_month():%Y-%m}", "bill": "2.00"})
    assert PostGridTrueUp.objects.unscoped("t").get().difference_cents == 94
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
    assert entry.basis == "accrual" and entry.total_cents == 6
    lines = {
        (x.account, x.debit_cents, x.credit_cents) for x in JournalLine.objects.filter(entry=entry)
    }
    assert lines == {(funds.PAYABLE_ACCOUNT, 6, 0), ("5350 Postage and printing", 0, 6)}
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
    assert again.invoice.amount_cents == 144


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


# --- Several bills a month, each with its own mailings (D-POSTGRID-BILLS) ----------------------


def _sent_on(row, day):
    """Move a mailing to a day (the table is append-only: a test's shortcut)."""
    at = timezone.make_aware(datetime.datetime.combine(day, datetime.time(21, 0)))
    with connection.cursor() as cur:
        cur.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cur.execute("ALTER TABLE comms_providermailing DISABLE TRIGGER USER")
        cur.execute("UPDATE comms_providermailing SET sent_at = %s WHERE id = %s", [at, row.pk])
        cur.execute("ALTER TABLE comms_providermailing ENABLE TRIGGER USER")
    return row


@pytest.fixture
def three(w, settings):  # noqa: F811
    """Three mailings of $1.06, on the 10th, 11th and 20th of last month."""
    last = (_this_month() - datetime.timedelta(days=1)).replace(day=1)
    rows = [
        _sent_on(_sent(w, settings).provider_mailing, last.replace(day=n)) for n in (10, 11, 20)
    ]
    return {**w, "rows": rows, "day": lambda n: last.replace(day=n)}


def _bill(t, first, last, number, cents, **over):
    return trueup.record(
        starts_on=t["day"](first),
        ends_on=t["day"](last),
        bill_number=number,
        bill_cents=cents,
        actor=t["board"],
        **over,
    )


def test_each_bill_covers_its_own_mailings_and_none_counts_twice(three):
    # PostGrid's own clock was a day ahead: sent on the 10th and 11th, billed the 11th.
    first = _bill(three, 11, 11, "TEST-0001", 212)
    assert (first.estimated_cents, first.difference_cents) == (212, 0)
    with system_access("test"):
        assert first.pieces.count() == 2
    assert trueup.label(first).endswith(f"11, {first.month:%Y}")
    # The next bill's dates meet the first one's: only what is left counts.
    second = _bill(three, 11, 20, "TEST-0002", 150)
    assert (second.estimated_cents, second.difference_cents) == (106, 44)
    assert second.invoice.number == "PG-BILL-TEST-0002"
    assert trueup.open_pieces() == []


def test_the_same_bill_is_never_entered_twice(three):
    _bill(three, 11, 11, "TEST-0001", 212)
    for number, first, last in (
        ("test-0001", 12, 20),  # the number, however it is typed
        ("", 11, 12),  # no number: dates that meet another bill's
    ):
        with pytest.raises(trueup.TrueUpError, match="already entered"):
            _bill(three, first, last, number, 212)
    assert _bill(three, 12, 20, "", 106).difference_cents == 0


def test_the_person_says_which_mailings_are_on_the_bill(three):
    a, b, _c = (f"m{r.pk}" for r in three["rows"])
    row = _bill(three, 11, 11, "TEST-0001", 106, pieces=[b])
    assert row.estimated_cents == 106 and row.difference_cents == 0
    assert next(p.key for p in trueup.open_pieces()) == a
    with pytest.raises(trueup.TrueUpError, match="another bill"):
        _bill(three, 11, 20, "TEST-0002", 106, pieces=[b])
    with pytest.raises(trueup.TrueUpError):
        _bill(three, 11, 20, "TEST-0002", 106, pieces=["m999999", "x"])


def test_a_mailing_whose_invoice_was_voided_counts_in_full_when_billed(three):
    from operations import services as ops

    row = three["rows"][0]
    ops.INVOICE.apply(
        row.invoice, "void_approved", actor=three["board2"], note="Paid by somebody else"
    )
    assert [p.key for p in trueup.open_pieces()] == [f"m{r.pk}" for r in three["rows"][1:]]
    assert _bill(three, 11, 11, "TEST-0001", 212).difference_cents == 106


def test_a_corrected_bill_frees_its_mailings(three):
    first = _bill(three, 11, 11, "TEST-0001", 212)
    trueup.reverse(first, reason="Wrong total", actor=three["board"])
    assert len(trueup.open_pieces()) == 3
    again = _bill(three, 11, 11, "TEST-0001", 220)
    assert again.invoice.number == "PG-BILL-TEST-0001-2"


def test_a_month_entered_before_bills_had_dates_still_covers_its_mailings(three):
    with system_access("test"):
        PostGridTrueUp.objects.create(
            month=three["day"](1),
            bill_cents=318,
            estimated_cents=318,
            difference_cents=0,
            entered_by=three["board"],
        )
    assert trueup.open_pieces() == []
    with pytest.raises(trueup.TrueUpError, match="entered for the whole month"):
        _bill(three, 11, 20, "TEST-0002", 100)


def test_dates_that_make_no_sense_are_refused(three):
    with pytest.raises(trueup.TrueUpError):
        _bill(three, 20, 11, "TEST-0001", 100)
    today = timezone.localdate()
    for first, last in (
        (today + datetime.timedelta(days=1), today + datetime.timedelta(days=2)),
        (today - datetime.timedelta(days=500), today),
        (None, None),
    ):
        with pytest.raises(trueup.TrueUpError):
            trueup.record(starts_on=first, ends_on=last, bill_cents=1, actor=three["board"])
    assert not PostGridTrueUp.objects.unscoped("t").exists()


def test_the_page_lists_the_mailings_and_takes_the_checked_ones(three, client):
    client.force_login(three["manager"])
    url, day = reverse("postgrid_bill"), three["day"]
    dates = {"starts_on": f"{day(11)}", "ends_on": f"{day(11)}"}
    page = client.get(url, dates).content.decode()
    assert page.count('name="piece"') == 3 and page.count(" checked>") == 2
    assert 'data-testid="postgrid-estimate">$2.12<' in page
    a = f"m{three['rows'][0].pk}"
    data = {"action": "record", "listed": "1", "piece": [a], "number": "TEST-0001", **dates}
    client.post(url, {**data, "bill": "1.06"})
    row = PostGridTrueUp.objects.unscoped("t").get()
    assert (row.estimated_cents, row.bill_number, row.starts_on) == (106, "TEST-0001", day(11))
    page = client.get(url, dates).content.decode()
    assert "TEST-0001" in page and page.count('name="piece"') == 2
    # Nothing checked is an answer too: the whole bill is the difference.
    del data["piece"]
    client.post(url, {**data, "number": "TEST-0002", "bill": "1.00"})
    assert PostGridTrueUp.objects.unscoped("t").get(bill_number="TEST-0002").difference_cents == 100


def test_outside_service_costs_adds_a_months_bills_and_what_is_on_none(three):
    from core import service_costs

    _bill(three, 11, 11, "TEST-0001", 200)
    month = three["day"](1)

    def figure():
        return service_costs._postgrid([month], {}, lambda service: True).figures[month]

    assert (figure().micros, figure().kind) == (3_060_000, service_costs.ESTIMATED)
    _bill(three, 12, 20, "TEST-0002", 110)
    assert (figure().micros, figure().kind) == (3_100_000, service_costs.TYPED)


def test_a_numbered_bill_after_a_whole_month_entry_covers_the_later_mailings(three):
    day = three["day"]
    entered = timezone.make_aware(datetime.datetime.combine(day(15), datetime.time(12, 0)))
    with system_access("test"):
        PostGridTrueUp.objects.create(
            month=day(1),
            bill_cents=212,
            estimated_cents=212,
            difference_cents=0,
            entered_by=three["board"],
            entered_at=entered,
        )
    late = f"m{three['rows'][2].pk}"
    assert [p.key for p in trueup.open_pieces()] == [late]
    with pytest.raises(trueup.TrueUpError, match="entered for the whole month"):
        _bill(three, 11, 20, "TEST-0002", 106)  # may be the bill already entered
    with pytest.raises(trueup.TrueUpError, match="entered for the whole month"):
        _bill(three, 20, 20, "TEST-0002", 106, pieces=[])
    assert _bill(three, 20, 20, "TEST-0002", 106).difference_cents == 0


def test_a_refused_bill_keeps_what_was_typed_and_checked(three, client):
    client.force_login(three["manager"])
    url, day = reverse("postgrid_bill"), three["day"]
    b = f"m{three['rows'][1].pk}"
    data = {
        "action": "record",
        "listed": "1",
        "piece": [b],
        "number": "TEST-0009",
        "starts_on": f"{day(11)}",
        "ends_on": f"{day(11)}",
        "bill": "a lot",
    }
    page = client.post(url, data)
    text = page.content.decode()
    assert page.status_code == 400 and "bill total" in text
    assert text.count(" checked>") == 1 and f'value="{b}" checked' in text
    assert 'value="TEST-0009"' in text and 'value="a lot"' in text
    assert f'value="{day(11)}"' in text


@pytest.mark.parametrize(
    ("first", "last"), [("0001-01-01", "0001-01-02"), ("9999-12-01", "9999-12-31")]
)
def test_a_year_at_the_edge_of_the_calendar_shows_the_usual_page(three, client, first, last):
    client.force_login(three["manager"])
    page = client.get(reverse("postgrid_bill"), {"starts_on": first, "ends_on": last})
    assert page.status_code == 200 and "postgrid-pieces" in page.content.decode()


def test_a_mailing_without_an_invoice_is_not_added_to_the_bill_that_has_it(three):
    from core import service_costs
    from operations import services as ops

    row = three["rows"][0]
    ops.INVOICE.apply(
        row.invoice, "void_approved", actor=three["board2"], note="Paid by somebody else"
    )
    _bill(three, 10, 20, "TEST-0001", 318)
    month = three["day"](1)
    figure = service_costs._postgrid([month], {}, lambda service: True).figures[month]
    assert (figure.micros, figure.kind) == (3_180_000, service_costs.TYPED)
