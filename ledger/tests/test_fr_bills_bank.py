"""Full review 2026-12-28, bills and the bank (findings B1 to B9): each test
passes with the fix and asserts the right behavior."""

from __future__ import annotations

import datetime

import pytest

from community.models import Role
from community.tests.factories import make_member
from core.models import FeatureSetting
from core.policy import SYSTEM
from ledger import accounting
from ledger.bankfeeds import csvfile, imports, services
from ledger.books import funds
from ledger.books.models import Fund, PeriodClose
from ledger.models import AccountingSetup, BankTransaction
from operations import services as operations
from operations.models import ExpenseCategory, Invoice, Vendor

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]
FIXED_DAY = datetime.date(2027, 1, 20)
DAY = datetime.date(2027, 1, 10)


@pytest.fixture
def w():
    for key in ("bank_feeds", "books"):
        FeatureSetting.objects.create(key=key, enabled=True)
    funds.ensure_default_categories()
    board = make_member(board=True)
    setup = AccountingSetup.get()
    setup.opening_cash_on = datetime.date(2026, 12, 31)
    setup.save()
    conn = services.add_file_account(display_name="Operating", actor=board)
    funds.save_account(
        conn, fund=Fund.OPERATING, is_primary=True, opening_balance_cents=0, actor=SYSTEM
    )
    return {
        "board": board,
        "board2": make_member(board=True),
        "manager": make_member(roles=[Role.MANAGER]),
        "conn": conn,
        "lawns": Vendor.objects.create(name="Bramblewick Lawns LLC (test)"),
        "ponds": Vendor.objects.create(name="Tanglefoot Ponds (test)"),
        "cat": ExpenseCategory.objects.create(code="5200", name="Landscaping"),
    }


def bill(w, cents, *, vendor="lawns", number="B-1", day=DAY):
    return Invoice.objects.create(
        vendor=w[vendor],
        number=number,
        invoice_date=day,
        amount_cents=cents,
        category=w["cat"],
        state="approved",
        entered_by=w["manager"],
    )


def line(w, cents, text="ACH DEBIT BRAMBLEWICK LAWNS", *, day=12):
    return BankTransaction.objects.create(
        connection=w["conn"],
        bank_id=f"fr{BankTransaction.objects.count()}",
        posted_on=DAY.replace(day=day),
        amount_cents=-cents,
        description=text,
        source="csv",
    )


# --- B3: PNC's CSV (unsigned amounts with a DEBIT/CREDIT column) -----------------------------

PNC = (
    "5001234567,2026/11/01,2026/11/30,1000.00,1318.00\n"
    '2026/11/03,450.00,"DEPOSIT","","D0450","CREDIT"\n'
    '2026/11/05,120.00,"CHECK 1043","","1043","DEBIT"\n'
    '2026/11/07,12.00,"SERVICE CHARGE","","","DEBIT"\n'
)


def test_b3_unsigned_amounts_take_their_sign_from_the_debit_credit_column():
    rows = csvfile._rows(PNC)
    lines, skipped, _reading = imports.parse_rows(
        rows, {"date": 0, "description": 2, "amount": 1}, "csv"
    )
    # The deposit is money in, the check and the service charge are money out.
    assert [x.amount_cents for x in lines] == [45_000, -12_000, -1_200]
    assert skipped == 0
    # "Money out is positive" changes nothing where the column says which way.
    flipped, _s, _r = imports.parse_rows(
        rows, {"date": 0, "description": 2, "amount": 1, "flip": True}, "csv"
    )
    assert [x.amount_cents for x in flipped] == [45_000, -12_000, -1_200]


def test_b3_signed_amounts_are_left_alone_beside_a_debit_credit_column():
    text = (
        "Date,Amount,Description,Type\n"
        "2026/11/03,450.00,DEPOSIT,CREDIT\n"
        "2026/11/05,-120.00,CHECK 1043,DEBIT\n"
    )
    lines, _skipped, _reading = imports.parse_rows(
        csvfile._rows(text), {"date": 0, "description": 2, "amount": 1}, "csv"
    )
    assert [x.amount_cents for x in lines] == [45_000, -12_000]


def test_b3_a_total_row_without_a_date_does_not_switch_the_column_off():
    rows = csvfile._rows(PNC + ',1582.00,"Total","","",""\n')
    lines, skipped, _reading = imports.parse_rows(
        rows, {"date": 0, "description": 2, "amount": 1}, "csv"
    )
    assert [x.amount_cents for x in lines] == [45_000, -12_000, -1_200]
    assert skipped == 1


def test_b9_the_masked_copy_replaces_the_text_of_skipped_rows():
    from core import maskcopy, maskcopy_fields

    assert maskcopy_fields.FIELDS["ledger.StatementImport"]["mapping"] == maskcopy_fields.JSON_TEXT
    out = maskcopy._json_scrub({"amount": 1, "skipped_rows": [[4, "Pending | CASEY HILLCREST"]]})
    assert out["amount"] == 1 and out["skipped_rows"][0][0] == 4
    assert "CASEY" not in str(out)


# --- B7: the books can be started after bank lines are in -----------------------------------


def _fresh_install_with_a_fed_account(w):
    AccountingSetup.objects.filter(pk=1).update(opening_cash_on=None)  # a fresh install
    # A second account: in the books, no opening balance yet, no bank lines.
    w["plain"] = services.add_file_account(display_name="Savings", actor=w["board"])
    funds.save_account(w["plain"], fund=Fund.RESERVE, opening_balance_cents=None, actor=w["board"])
    feed = services.add_file_account(display_name="Operating (feed)", actor=w["board"])
    funds.save_account(feed, fund=Fund.OPERATING, opening_balance_cents=None, actor=w["board"])
    BankTransaction.objects.create(
        connection=feed,
        bank_id="sfin:fr-1",
        posted_on=datetime.date(2026, 12, 21),
        amount_cents=-4_200,
        description="ACH DEBIT PPL ELECTRIC",
        source="simplefin",
    )
    return feed


@pytest.mark.parametrize("route", ["accounting_setup", "bank_accounts"])
def test_b7_the_books_start_after_bank_lines_are_in_and_then_lock(w, route):
    """Monday: the bank is connected first and its first sync brings bank lines; the
    books have no start date yet. The start and each account's first opening balance
    can still be set (for the fed account and for one without lines), then they lock."""
    from ledger.books import close, opening

    feed = _fresh_install_with_a_fed_account(w)
    start = datetime.date(2026, 12, 31)
    if route == "accounting_setup":  # Accounting setup's Save sets the start
        assert opening.books_start_lock_reason() == ""
        accounting.save_setup(
            gl_accounts=AccountingSetup.get().gl_accounts,
            opening_cash_cents=1_000_000,
            opening_cash_on=start,
            actor=w["board"],
        )
        assert funds.books_start() == start
    # Bank accounts and funds: the first opening balance of the fed account (it sets the
    # start when Accounting setup did not) and of the account without lines.
    for conn, cents in ((feed, 1_000_000), (w["plain"], 250_000)):
        assert opening.lock_reason(conn) == ""
        opening.record(
            conn, as_of=start, balance_cents=cents, actor=w["board"], evidence_required=False
        )
    assert funds.books_start() == start and close.books_in_use()
    assert funds.setup_for(feed.pk).opening_balance_cents == 1_000_000
    assert funds.setup_for(w["plain"].pk).opening_balance_cents == 250_000

    # Afterwards the lock holds as before: the start, and the fed account's balance.
    assert "the start is locked" in opening.books_start_lock_reason()
    with pytest.raises(accounting.AccountingError, match="the start is locked"):
        accounting.save_setup(
            gl_accounts=AccountingSetup.get().gl_accounts,
            opening_cash_cents=1_000_000,
            opening_cash_on=datetime.date(2026, 11, 30),
            actor=w["board"],
        )
    with pytest.raises(funds.BooksError, match="locked"):
        opening.record(
            feed, as_of=start, balance_cents=5, actor=w["board"], evidence_required=False
        )
    with pytest.raises(funds.BooksError, match="locked"):
        funds.save_account(feed, fund=Fund.OPERATING, opening_balance_cents=5, actor=w["board"])
    # The account without lines can still be corrected directly, as before...
    opening.record(
        w["plain"], as_of=start, balance_cents=260_000, actor=w["board"], evidence_required=False
    )
    # ...until a month is closed.
    PeriodClose.objects.create(
        kind="month",
        period="2027-01",
        starts_on=datetime.date(2027, 1, 1),
        ends_on=datetime.date(2027, 1, 31),
        how="manual",
    )
    with pytest.raises(funds.BooksError, match="closed"):
        opening.record(
            w["plain"], as_of=start, balance_cents=1, actor=w["board"], evidence_required=False
        )


def test_b7_a_first_opening_balance_is_refused_once_a_month_is_closed(w):
    from ledger.books import opening

    late = services.add_file_account(display_name="Savings", actor=w["board"])
    funds.save_account(late, fund=Fund.RESERVE, opening_balance_cents=None, actor=w["board"])
    BankTransaction.objects.create(
        connection=late,
        bank_id="fr-late",
        posted_on=DAY,
        amount_cents=4_200,
        description="INTEREST",
        source="csv",
    )
    PeriodClose.objects.create(
        kind="month",
        period="2027-01",
        starts_on=datetime.date(2027, 1, 1),
        ends_on=datetime.date(2027, 1, 31),
        how="manual",
    )
    with pytest.raises(funds.BooksError, match="closed"):
        opening.record(
            late,
            as_of=datetime.date(2026, 12, 31),
            balance_cents=1,
            actor=w["board"],
            evidence_required=False,
        )


# --- B8: a bank rule never takes the line of a check the portal already recorded --------------


def _three_checks_booked_by_hand(w, cat):
    from ledger.books import coding

    for n, day in enumerate((4, 5, 6)):
        old = BankTransaction.objects.create(
            connection=w["conn"],
            bank_id=f"fr-old{n}",
            posted_on=datetime.date(2027, 1, day),
            amount_cents=-10_000 - n,
            description=f"CHECK 99{n}",
            check_number=f"99{n}",
            source="csv",
        )
        coding.code_line(old, cat, actor=w["board"])


def test_b8_a_recorded_checks_bank_line_is_matched_not_coded_by_a_rule(w):
    """Three checks from before the books' start cleared in January and were booked by
    hand. A rule on the bare word "CHECK" exists (made by hand). Then check 1043,
    recorded on Bramblewick's invoice, clears: it is the check's line, not a new cost."""
    from ledger import services as ledger_services
    from ledger.bankfeeds import matching
    from ledger.books import coding, journal
    from ledger.books.models import GLCategory, GLEntry

    cat = GLCategory.objects.get(key="utilities")
    _three_checks_booked_by_hand(w, cat)
    # Nothing is offered for "CHECK": the word names nobody.
    assert coding.rule_suggestions() == []
    coding.save_rule(
        name="Checks", contains="CHECK", category=cat, sign="out", apply_now=False, actor=w["board"]
    )

    invoice = bill(w, 48_000)
    ledger_services.accrue_invoice(invoice, actor=SYSTEM)
    operations.record_payment(
        invoice,
        paid_on=DAY,
        method="check",
        reference="1043",
        amount_cents=48_000,
        actor=w["board"],
    )
    cleared = BankTransaction.objects.create(
        connection=w["conn"],
        bank_id="fr-1043",
        posted_on=datetime.date(2027, 1, 14),
        amount_cents=-48_000,
        description="CHECK 1043",
        check_number="1043",
        source="csv",
    )
    other = BankTransaction.objects.create(  # a check the portal knows nothing about
        connection=w["conn"],
        bank_id="fr-0993",
        posted_on=datetime.date(2027, 1, 14),
        amount_cents=-2_500,
        description="CHECK 993",
        check_number="993",
        source="csv",
    )
    # The daily run and every import apply the rules first, then the match.
    assert coding.apply_rules() == 1
    coding.auto_match()
    assert not GLEntry.objects.filter(transaction=cleared).exists()
    assert matching.active_matches().filter(transaction=cleared).exists()
    assert GLEntry.objects.filter(transaction=other).exists()  # the rule still works
    b = journal.balances_as_of(datetime.date(2027, 1, 31), "accrual")
    cash = sum(v for (f, a), v in b.net.items() if a.startswith("1000"))
    assert cash == -(30_003 + 48_000 + 2_500)  # the $480.00 check left the books once


def test_b8_a_rule_is_suggested_only_for_words_that_name_somebody(w):
    from ledger.books import coding
    from ledger.books.models import GLCategory

    cat = GLCategory.objects.get(key="utilities")
    _three_checks_booked_by_hand(w, cat)
    for n, text in enumerate(("DEPOSIT", "ACH DEBIT", "ZELLE TO CASEY HOLLOW")):
        for k in range(3):
            row = BankTransaction.objects.create(
                connection=w["conn"],
                bank_id=f"fr-s{n}{k}",
                posted_on=datetime.date(2027, 1, 7 + k),
                amount_cents=-(7_000 + n) if n else 7_000,
                description=f"{text} {k + 1}",
                source="csv",
            )
            coding.code_line(row, cat, actor=w["board"])
    assert [s["contains"] for s in coding.rule_suggestions()] == ["ZELLE CASEY HOLLOW"]


def test_b8_a_rule_on_a_bare_word_is_flagged_with_one_button_to_end_it(w, client):
    from django.urls import reverse

    from ledger.books import coding
    from ledger.books.models import CodingRule, GLCategory

    cat = GLCategory.objects.get(key="utilities")
    bare = coding.save_rule(
        name="Checks", contains="CHECK", category=cat, sign="out", apply_now=False, actor=w["board"]
    )
    coding.save_rule(
        name="Electric",
        contains="PPL ELECTRIC",
        category=cat,
        sign="out",
        apply_now=False,
        actor=w["board"],
    )
    coding.save_rule(  # a transfer rule on "TRANSFER" is what it says
        name="Transfers",
        contains="ONLINE TRANSFER",
        category=GLCategory.objects.get(key="transfer"),
        sign="out",
        apply_now=False,
        actor=w["board"],
    )
    assert coding.bare_rules() == [bare]
    client.force_login(w["board"])
    page = client.get(reverse("books_coding"))
    assert page.status_code == 200
    text = page.content.decode()
    assert f'data-testid="bare-rule-{bare.pk}"' in text and "End this rule" in text
    assert text.index(f"bare-rule-{bare.pk}") < text.index("Lines waiting")  # at the top
    reply = client.post(reverse("books_coding"), {"action": "end_rule", "rule": bare.pk})
    assert reply.status_code == 302
    assert not CodingRule.objects.get(pk=bare.pk).active and coding.bare_rules() == []
    assert "bare-rule-" not in client.get(reverse("books_coding")).content.decode()


# --- B6: an OFX/QFX file's balance dated after the file's period is not the closing balance --

QFX_JANUARY = b"""OFXHEADER:100
DATA:OFXSGML
VERSION:102

<OFX>
<BANKMSGSRSV1><STMTTRNRS><TRNUID>1<STMTRS><CURDEF>USD
<BANKACCTFROM><BANKID>031000053<ACCTID>5001234567<ACCTTYPE>CHECKING</BANKACCTFROM>
<BANKTRANLIST><DTSTART>20270101<DTEND>20270131
<STMTTRN><TRNTYPE>INT<DTPOSTED>20270115120000[-5:EST]<TRNAMT>10.00<FITID>J1<NAME>INTEREST</STMTTRN>
</BANKTRANLIST>
<LEDGERBAL><BALAMT>2010.00<DTASOF>20270205120000[-5:EST]</LEDGERBAL>
</STMTRS></STMTTRNRS></BANKMSGSRSV1>
</OFX>
"""


def _upload_qfx(w, data, name="january.qfx", **more):
    from django.core.files.uploadedfile import SimpleUploadedFile

    return imports.start(w["conn"], SimpleUploadedFile(name, data), actor=w["manager"], **more)


def test_b6_a_qfx_downloaded_in_february_does_not_set_januarys_closing_balance(w, client):
    """On February 5 the treasurer downloads January (Jan 1 to Jan 31) as QFX. The file's
    LEDGERBAL is the account's balance on the day of the download, $2,010.00: January's
    $10.00 interest plus a $2,000.00 deposit of February 3, which is not in the file."""
    import time_machine
    from django.urls import reverse
    from django.utils import timezone

    from ledger.books import coding, journal
    from ledger.books.models import BankAccountSetup, GLCategory
    from ledger.models import BankBalance

    noon = datetime.datetime.combine(
        datetime.date(2027, 2, 5), datetime.time(12), tzinfo=timezone.get_default_timezone()
    )
    with time_machine.travel(noon, tick=True):
        imp = _upload_qfx(w, QFX_JANUARY)
        imp.refresh_from_db()
        assert imp.closing_cents is None and imp.period_end == datetime.date(2027, 1, 15)
        note = imports.later_balance_note(imp)
        assert "$2,010.00" in note and "February 5, 2027" in note and "Reconcile" in note
        client.force_login(w["manager"])
        page = client.get(reverse("bank_import_review", args=[imp.pk]))
        assert page.status_code == 200 and 'data-testid="later-balance"' in page.content.decode()
        imports.commit(imp, actor=w["manager"], confirm_warnings=True)
        assert not BankBalance.objects.filter(connection=w["conn"]).exists()
        (interest,) = BankTransaction.objects.filter(connection=w["conn"])
        coding.code_line(interest, GLCategory.objects.get(key="interest_income"), actor=w["board"])
        end = datetime.date(2027, 1, 31)
        # The portal does not claim to know January 31's balance from this file...
        assert services.balance_on(w["conn"], end)[0] != 201_000
        rec = journal.reconcile_account(BankAccountSetup.objects.get(connection=w["conn"]), end)
        # ...so January shows no false $2,000.00 difference; the typed balance does the rest.
        assert rec.book_cents == 1_000 and rec.difference != 200_000


def test_b6_a_balance_on_the_files_last_day_is_still_the_closing_balance(w):
    data = QFX_JANUARY.replace(b"2010.00<DTASOF>20270205", b"10.00<DTASOF>20270131")
    imp = _upload_qfx(w, data)
    imp.refresh_from_db()
    assert imp.closing_cents == 1_000 and imp.period_end == datetime.date(2027, 1, 31)
    assert imports.later_balance_note(imp) == ""
    imports.commit(imp, actor=w["manager"], confirm_warnings=True)
    assert services.balance_on(w["conn"], datetime.date(2027, 1, 31)) == (1_000, False)


def test_b6_without_a_period_in_the_file_a_balance_of_a_later_month_is_not_taken():
    from ledger.bankfeeds.base import BalanceInfo

    last = datetime.date(2027, 1, 28)
    feb, jan = BalanceInfo(datetime.date(2027, 2, 5), 1), BalanceInfo(datetime.date(2027, 1, 31), 1)
    assert imports.later_balance(feb, last, None, None)
    assert not imports.later_balance(jan, last, None, None)
    # The period the person chose at upload decides when the file gives none.
    assert imports.later_balance(feb, last, None, datetime.date(2027, 1, 31))
    assert not imports.later_balance(None, last, None, None)


# --- B9: a CSV row with a doubled quote mark is read; a skipped row is shown ----------------


def _long_csv(last_rows: str) -> str:
    head = "Date,Description,Amount,Balance\n"
    body = "".join(
        f'01/{d:02d}/2027,"POS PURCHASE LAKEVIEW HARDWARE, PA",-{d}.00,"1,{900 - d}.00"\n'
        for d in range(1, 29)
    )
    assert len(head + body * 3) > 4096
    return head + body * 3 + last_rows


COLUMNS = {"date": 0, "description": 1, "amount": 2, "balance": 3}


def test_b9_a_csv_line_with_a_quote_mark_far_down_the_file_is_read():
    text = _long_csv(
        '01/29/2027,"ZELLE TO ""CASEY"" HOLLOW, LLC",-55.00,"1,000.00"\n'
        '01/30/2027,DEPOSIT,10.00,"1,010.00"\n'
    )
    lines, skipped, reading = imports.parse_rows(csvfile._rows(text), COLUMNS, "csv")
    assert skipped == 0 and reading.skipped_rows == [] and len(lines) == 28 * 3 + 2
    (zelle,) = [x for x in lines if x.amount_cents == -5_500]
    assert "CASEY" in zelle.description and zelle.balance_cents == 100_000


def test_b9_the_preview_lists_the_rows_it_skipped(w, client):
    from django.core.files.uploadedfile import SimpleUploadedFile
    from django.urls import reverse

    text = _long_csv(
        "01/29/2027,ZELLE TO CASEY HOLLOW,fifty-five,\n"
        "Total for the period,,-1273.00,\n"
        "01/30/2027,DEPOSIT,10.00,\n"
    )
    lines, skipped, reading = imports.parse_rows(csvfile._rows(text), COLUMNS, "csv")
    assert skipped == 2 and len(lines) == 28 * 3 + 1
    assert reading.skipped_rows == [
        [86, "01/29/2027 | ZELLE TO CASEY HOLLOW | fifty-five"],
        [87, "Total for the period | -1273.00"],
    ]
    imp = imports.start(
        w["conn"], SimpleUploadedFile("january.csv", text.encode()), actor=w["manager"]
    )
    imp = imports.set_mapping(imp, COLUMNS, actor=w["manager"])
    client.force_login(w["manager"])
    page = client.get(reverse("bank_import_review", args=[imp.pk])).content.decode()
    assert 'data-testid="skipped-rows"' in page
    assert "Row 86: 01/29/2027 | ZELLE TO CASEY HOLLOW | fifty-five" in page
    assert "Row 87: Total for the period" in page
