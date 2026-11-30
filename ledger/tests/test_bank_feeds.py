"""Bank feed (bankfeeds, D32-bankfeeds, D123): statement parsers (OFX/QFX,
CSV), file import through the pages, matching into the reconciliation and
permissions. The SimpleFIN feed is tested in test_simplefin.py, the statement
import preview in test_statement_import.py."""

from __future__ import annotations

import datetime
import json
import re
from unittest import mock

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.append_only import AppendOnlyError
from core.models import FeatureSetting
from documents.validation import UploadRejected, check_upload
from ledger import accounting as acc
from ledger import services as ledger_services
from ledger.bankfeeds import csvfile, matching, ofx, services
from ledger.bankfeeds.base import (
    BalanceInfo,
    BankFeedError,
    TransactionInfo,
    clean_text,
    to_cents,
)
from ledger.models import (
    BankConnection,
    BankMatch,
    BankTransaction,
    ReconciledItem,
)
from operations.models import ExpenseCategory, Invoice, InvoicePayment, Vendor

pytestmark = pytest.mark.django_db


def _today():
    return timezone.localdate()


@pytest.fixture
def w(settings):
    FeatureSetting.objects.create(key="bank_feeds", enabled=True)
    board = make_member(board=True)
    lot = LotFactory()
    owner = make_member(lots=[lot])
    manager = make_member(roles=[Role.MANAGER])
    auditor = make_member(roles=[Role.AUDITOR])
    return {"board": board, "owner": owner, "manager": manager, "auditor": auditor, "lot": lot}


def _reauth(client, user):
    client.force_login(user)
    session = client.session
    session["account_authentication_methods_user"] = str(user.pk)
    session["account_authentication_methods"] = [
        {"method": "password", "at": timezone.now().timestamp(), "reauthenticated": True}
    ]
    session.save()


# --- OFX parser ---------------------------------------------------------------------------

OFX_SGML = b"""OFXHEADER:100
DATA:OFXSGML
VERSION:102
CHARSET:1252

<OFX>
<SIGNONMSGSRSV1><SONRS><STATUS><CODE>0<SEVERITY>INFO</STATUS><DTSERVER>20261120</SONRS></SIGNONMSGSRSV1>
<BANKMSGSRSV1><STMTTRNRS><TRNUID>1<STMTRS><CURDEF>USD
<BANKACCTFROM><BANKID>031000053<ACCTID>123456789<ACCTTYPE>CHECKING</BANKACCTFROM>
<BANKTRANLIST><DTSTART>20261101<DTEND>20261120
<STMTTRN><TRNTYPE>CREDIT<DTPOSTED>20261103120000[-5:EST]<TRNAMT>450.00
<FITID>F1<NAME>DEPOSIT &amp; CO<MEMO>Branch 7</STMTTRN>
<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>20261110<TRNAMT>-2,500.00<FITID>F2<NAME>CHECK 1001</STMTTRN>
<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>2026BAD<TRNAMT>-1.00<FITID>F3<NAME>broken</STMTTRN>
<STMTTRN><TRNTYPE>CREDIT<DTPOSTED>20261103<TRNAMT>450.00<FITID>F1<NAME>DUPLICATE ID</STMTTRN>
</BANKTRANLIST>
<LEDGERBAL><BALAMT>12000.00<DTASOF>20261120</LEDGERBAL>
</STMTRS></STMTTRNRS></BANKMSGSRSV1>
</OFX>
"""

OFX_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<?OFX OFXHEADER="200" VERSION="220" SECURITY="NONE"?>
<OFX><CREDITCARDMSGSRSV1><CCSTMTTRNRS><CCSTMTRS><CURDEF>USD</CURDEF>
<CCACCTFROM><ACCTID>4111111111114321</ACCTID></CCACCTFROM>
<BANKTRANLIST><STMTTRN><TRNTYPE>DEBIT</TRNTYPE><DTPOSTED>20261102</DTPOSTED>
<TRNAMT>-12.34</TRNAMT><FITID>X1</FITID><NAME>Caf\xc3\xa9 &lt;Main&gt; &#38; &xxe;</NAME></STMTTRN>
</BANKTRANLIST></CCSTMTRS></CCSTMTTRNRS></CREDITCARDMSGSRSV1></OFX>
"""


def test_ofx_sgml_statement():
    statement = ofx.parse(OFX_SGML)
    (account,) = statement.accounts
    assert account.last_four == "6789"
    assert [t.bank_id for t in account.transactions] == ["ofx:F1", "ofx:F2"]
    first, second = account.transactions
    assert first.posted_on == datetime.date(2026, 11, 3) and first.amount_cents == 45000
    assert first.description == "DEPOSIT & CO · Branch 7" and first.kind == "credit"
    assert second.amount_cents == -250000
    assert account.balance == BalanceInfo(datetime.date(2026, 11, 20), 1200000)
    assert statement.skipped == 1
    assert "031000053" not in repr(statement) and "123456789" not in repr(statement)


def test_ofx_xml_statement_decodes_only_safe_entities():
    (account,) = ofx.parse(OFX_XML).accounts
    assert account.kind == "credit" and account.last_four == "4321"
    (line,) = account.transactions
    assert line.description == "Café <Main> & &xxe;"
    assert line.amount_cents == -1234


@pytest.mark.parametrize(
    "data",
    [
        b'<?xml version="1.0"?><!DOCTYPE OFX [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><OFX></OFX>',
        b"OFXHEADER:100\n<!ENTITY a 'b'>\n<OFX></OFX>",
        b"<OFX><STMTRS><![CDATA[x]]></STMTRS></OFX>",
    ],
)
def test_ofx_refuses_doctype_entities_and_cdata(data):
    with pytest.raises(BankFeedError, match="not allowed"):
        ofx.parse(data)


def test_ofx_refuses_malformed_and_huge_files():
    with pytest.raises(BankFeedError, match="not an OFX"):
        ofx.parse(b"Date,Amount\n2026-11-01,5\n")
    with pytest.raises(BankFeedError, match="No account"):
        ofx.parse(b"<OFX><SIGNONMSGSRSV1></SIGNONMSGSRSV1></OFX>")
    with pytest.raises(BankFeedError, match="too large"):
        ofx.parse(b"<OFX>" + b" " * (ofx.MAX_BYTES + 1))
    with mock.patch.object(ofx, "MAX_TOKENS", 50), pytest.raises(BankFeedError, match="too large"):
        ofx.parse(b"<OFX><STMTRS>" + b"<A>1" * 100 + b"</STMTRS></OFX>")
    # Garbage inside a statement does not crash the reader.
    statement = ofx.parse(b"<OFX><STMTRS><STMTTRN><TRNAMT>abc</STMTTRN></STMTRS></OFX>")
    assert statement.accounts[0].transactions == [] and statement.skipped == 1


def test_amount_and_text_cleaning():
    assert to_cents("1,234.56") == 123456 and to_cents("(40.00)") == -4000
    assert to_cents("$7") == 700 and to_cents("-12,5") == -1250
    for bad in ("", "abc", "1e9", "99999999999999"):
        with pytest.raises(BankFeedError):
            to_cents(bad)
    assert clean_text("a\x00b" + chr(0x202E) + "\nc" + "x" * 500) == ("a b c" + "x" * 500)[:200]


# --- CSV ------------------------------------------------------------------------------------

CSV_SIGNED = (
    "Posting Date,Description,Amount,Balance\n"
    "11/03/2026,Deposit,450.00,1000\n"
    "11/03/2026,Deposit,450.00,1450\n"
    "2026-11-10,=HYPERLINK(evil),-2500.00,0\n"
    "Total,,,\n"
)
CSV_SPLIT = "Date;Memo;Debit;Credit\n2026-11-04;Fee;5.00;\n2026-11-05;Interest;;1.25\n"


def test_csv_mapping_signed_amount_keeps_same_day_duplicates_and_skips_footers():
    headers, _sample = csvfile.head(CSV_SIGNED)
    guess = csvfile.guess(headers)
    assert guess == {"date": 0, "description": 1, "amount": 2, "debit": None, "credit": None}
    lines, skipped = csvfile.parse(CSV_SIGNED, csvfile.Mapping(date=0, description=1, amount=2))
    assert [t.amount_cents for t in lines] == [45000, 45000, -250000]
    assert len({t.bank_id for t in lines}) == 3 and skipped == 1
    again, _ = csvfile.parse(CSV_SIGNED, csvfile.Mapping(date=0, description=1, amount=2))
    assert [t.bank_id for t in again] == [t.bank_id for t in lines]
    flipped, _ = csvfile.parse(
        CSV_SIGNED, csvfile.Mapping(date=0, description=1, amount=2, flip=True)
    )
    assert flipped[0].amount_cents == -45000


def test_csv_mapping_debit_and_credit_columns():
    headers, _ = csvfile.head(CSV_SPLIT)
    assert csvfile.guess(headers)["debit"] == 2 and csvfile.guess(headers)["credit"] == 3
    lines, _ = csvfile.parse(CSV_SPLIT, csvfile.Mapping(date=0, description=1, debit=2, credit=3))
    assert [t.amount_cents for t in lines] == [-500, 125]
    with pytest.raises(BankFeedError):
        csvfile.parse(CSV_SPLIT, csvfile.Mapping(date=0, description=0, amount=2))
    with pytest.raises(BankFeedError):
        csvfile.parse(CSV_SPLIT, csvfile.Mapping(date=0, description=1))


# --- Upload validation ----------------------------------------------------------------------


def test_statement_types_only_where_asked_for_and_checked_by_content():
    with pytest.raises(UploadRejected):
        check_upload(SimpleUploadedFile("s.ofx", OFX_SGML))  # not a library document type
    assert check_upload(SimpleUploadedFile("s.qfx", OFX_SGML), allowed={"qfx"}).ext == "qfx"
    latin = OFX_SGML.replace(b"Branch 7", b"Caf\xe9")  # Windows-1252
    assert check_upload(SimpleUploadedFile("s.ofx", latin), allowed={"ofx"})
    with pytest.raises(UploadRejected):
        check_upload(SimpleUploadedFile("s.ofx", b"MZ\x90\x00binary"), allowed={"ofx"})
    with pytest.raises(UploadRejected):
        check_upload(SimpleUploadedFile("s.ofx", b"just some text"), allowed={"ofx"})


# --- File import through the pages ------------------------------------------------------------


def _file_account(w, last_four=""):
    return services.add_file_account(
        display_name="Operating", last_four_digits=last_four, actor=w["board"]
    )


def _upload_and_commit(client, conn, name, data):
    from ledger.bankfeeds.models import StatementImport

    client.post(
        reverse("bank_import"), {"account": conn.pk, "file": SimpleUploadedFile(name, data)}
    )
    imp = StatementImport.objects.order_by("-id").first()
    lines = [x.pk for x in imp.lines.filter(include=True)]
    client.post(
        reverse("bank_import_review", args=[imp.pk]),
        {"action": "commit", "line": lines, "confirm_warnings": "1"},
    )
    return imp


def test_ofx_import_is_idempotent_and_audited_without_descriptions(client, w):
    conn = _file_account(w)
    client.force_login(w["manager"])
    for _ in range(2):
        _upload_and_commit(client, conn, "nov.ofx", OFX_SGML)
    assert BankTransaction.objects.filter(connection=conn).count() == 2
    conn.refresh_from_db()
    assert conn.account_last_four == "6789"
    events = list(AuditEvent.objects.filter(action="bank_feed.imported").order_by("id"))
    assert [e.metadata["new"] for e in events] == [2, 0]
    assert events[1].metadata["duplicates"] == 2
    dumped = json.dumps([e.metadata for e in AuditEvent.objects.all()])
    assert "DEPOSIT" not in dumped and "CHECK 1001" not in dumped and "6789" not in dumped


def test_import_refuses_a_file_for_another_account(client, w):
    conn = _file_account(w, last_four="0000")
    client.force_login(w["board"])
    client.post(
        reverse("bank_import"), {"account": conn.pk, "file": SimpleUploadedFile("n.ofx", OFX_SGML)}
    )
    assert not BankTransaction.objects.exists()


# One date format for the whole column (D123: a mixed column is refused).
CSV_PAGE = CSV_SIGNED.replace("2026-11-10", "11/10/2026")


def test_csv_import_maps_columns_in_a_second_step(client, w):
    from ledger.bankfeeds.models import StatementImport

    conn = _file_account(w)
    client.force_login(w["manager"])
    page = client.post(
        reverse("bank_import"),
        {"account": conn.pk, "file": SimpleUploadedFile("nov.csv", CSV_PAGE.encode())},
        follow=True,
    )
    assert page.status_code == 200 and b"Which column is which" in page.content
    assert not BankTransaction.objects.exists()
    imp = StatementImport.objects.get()
    review = reverse("bank_import_review", args=[imp.pk])
    bad = client.post(
        review, {"action": "map", "col_date": "0", "col_description": "1"}, follow=True
    )
    assert b"Choose the amount column" in bad.content
    form = {"action": "map", "col_date": "0", "col_description": "1", "col_amount": "2"}
    client.post(review, form)
    imp.refresh_from_db()
    assert imp.status == "preview" and imp.lines.count() == 3
    client.post(
        review,
        {"action": "commit", "line": [x.pk for x in imp.lines.all()], "confirm_warnings": "1"},
    )
    assert BankTransaction.objects.filter(connection=conn, source="csv").count() == 3
    # The same file again: the columns are remembered, every line is a duplicate.
    _upload_and_commit(client, conn, "nov.csv", CSV_PAGE.encode())
    assert BankTransaction.objects.filter(connection=conn, source="csv").count() == 3


def test_bank_lines_are_append_only(w):
    conn = _file_account(w)
    services.store_lines(
        conn, [TransactionInfo("a", _today(), 100, "x")], source="csv", actor=w["board"]
    )
    line = BankTransaction.objects.get()
    line.amount_cents = 5
    with pytest.raises(AppendOnlyError):
        line.save()
    with pytest.raises(AppendOnlyError):
        line.delete()
    with pytest.raises(AppendOnlyError):
        BankTransaction.objects.all().update(amount_cents=1)


# --- Matching into the reconciliation --------------------------------------------------------


@pytest.fixture
def books(w):
    """A deposit of $450 three days ago and a $2,500 vendor payment."""
    today = _today()
    payment = ledger_services.record_payment(
        lot=w["lot"], amount_cents=45000, received_on=today, actor=w["manager"]
    )
    deposit = acc.create_deposit(
        entry_ids=[payment.pk],
        deposited_on=today - datetime.timedelta(days=3),
        bank_reference="D0450",
        actor=w["board"],
    )
    invoice = Invoice.objects.create(
        vendor=Vendor.objects.create(name="Mow Co"),
        number="A1",
        invoice_date=today,
        amount_cents=250000,
        category=ExpenseCategory.objects.create(code="5100", name="Landscaping"),
        entered_by=w["manager"],
        state="paid",
    )
    vendor_payment = InvoicePayment.objects.create(
        invoice=invoice,
        paid_on=today - datetime.timedelta(days=20),
        method="check",
        amount_cents=250000,
        recorded_by=w["board"],
    )
    conn = _file_account(w)
    lines = [
        TransactionInfo("d", today, 45000, "DEPOSIT D0450"),
        TransactionInfo("p", today, -250000, "CHECK 1001"),
        TransactionInfo("far", today - datetime.timedelta(days=30), 45000, "OLD DEPOSIT"),
        TransactionInfo("fee", today, -500, "SERVICE FEE"),
    ]
    services.store_lines(conn, lines, source="csv", actor=w["board"])
    by_id = {t.bank_id: t for t in BankTransaction.objects.all()}
    return {"deposit": deposit, "payment": vendor_payment, "conn": conn, "lines": by_id}


def test_suggestions_by_amount_and_date_window(w, books):
    rows = {r["line"].bank_id: r["candidates"] for r in matching.suggestions()}
    assert [(c.kind, c.object_id) for c in rows["d"]] == [("deposit", books["deposit"].pk)]
    assert rows["d"][0].days_apart == 3
    assert [(c.kind, c.object_id) for c in rows["p"]] == [("payment", books["payment"].pk)]
    assert rows["far"] == [] and rows["fee"] == []


def test_confirmed_match_is_ticked_and_cleared_by_the_reconciliation(client, w, books):
    line = books["lines"]["d"]
    client.force_login(w["manager"])
    client.post(
        reverse("bank_match"),
        {"action": "confirm", "line": line.pk, "kind": "deposit", "object_id": books["deposit"].pk},
    )
    match = BankMatch.objects.get()
    with pytest.raises(BankFeedError):  # the same line or item twice
        matching.confirm(line, kind="deposit", object_id=books["deposit"].pk, actor=w["board"])
    with pytest.raises(BankFeedError):  # wrong amount
        matching.confirm(
            books["lines"]["fee"], kind="payment", object_id=books["payment"].pk, actor=w["board"]
        )
    today = _today()
    page = client.get(reverse("reconcile") + f"?date={today.isoformat()}").content.decode()
    assert re.search(rf'name="deposits" value="{books["deposit"].pk}"[^>]* checked', page)
    assert not re.search(rf'name="payments" value="{books["payment"].pk}"[^>]* checked', page)
    acc.reconcile(
        statement_date=today,
        statement_balance_cents=45000,
        cleared_deposit_ids=[books["deposit"].pk],
        cleared_payment_ids=[],
        actor=w["manager"],
    )
    assert ReconciledItem.objects.filter(kind="deposit", object_id=books["deposit"].pk).exists()
    with pytest.raises(BankFeedError):  # reconciled: the match stays
        matching.undo(match, actor=w["board"])
    meta = AuditEvent.objects.get(action="bank_feed.match_confirmed").metadata
    assert set(meta) == {"connection_id", "kind", "object_id"}


def test_undo_returns_the_line_to_the_lists(w, books):
    line = books["lines"]["p"]
    match = matching.confirm(line, kind="payment", object_id=books["payment"].pk, actor=w["board"])
    assert line.pk not in {t.pk for t in matching.unmatched_lines()}
    matching.undo(match, actor=w["manager"])
    assert line.pk in {t.pk for t in matching.unmatched_lines()}
    assert BankMatch.objects.count() == 2  # the undo is a new row
    with pytest.raises(BankFeedError):
        matching.undo(match, actor=w["board"])


def test_reconcile_page_fills_the_balance_from_the_feed(client, w):
    conn = _file_account(w)
    services.import_ofx(conn, OFX_SGML, actor=w["board"])
    client.force_login(w["board"])
    page = client.get(reverse("reconcile") + "?date=2026-11-20").content.decode()
    assert 'value="12000.00"' in page
    # Ten days earlier: the balance less the lines posted after.
    assert services.feed_balance(conn, datetime.date(2026, 11, 5)) == 1200000 + 250000


# --- Permissions ------------------------------------------------------------------------------


def test_owners_never_see_bank_pages(client, w):
    conn = _file_account(w)
    client.force_login(w["owner"])
    for url in (reverse("bank_feed"), reverse("bank_connect")):  # SimpleFIN accounts too
        assert client.get(url).status_code in (403, 404), url
    for url in (
        reverse("bank_import"),
        reverse("bank_match"),
        reverse("bank_account_add"),
        reverse("bank_sync", args=[conn.pk]),
        reverse("bank_disconnect", args=[conn.pk]),
    ):
        assert client.post(url, {"account": conn.pk}).status_code in (403, 404), url
    page = client.get(reverse("home")).content
    assert b"Bank feed" not in page


def test_manager_imports_and_matches_but_cannot_connect_or_disconnect(client, w):
    conn = _file_account(w)
    _reauth(client, w["manager"])
    assert client.get(reverse("bank_feed")).status_code == 200
    page = client.get(reverse("bank_feed")).content
    assert b"Import a statement" in page and b"Disconnect" not in page
    assert b"SimpleFIN accounts</a>" not in page
    assert client.get(reverse("bank_connect")).status_code == 403
    assert client.post(reverse("bank_disconnect", args=[conn.pk])).status_code == 403
    assert client.post(reverse("bank_account_add"), {"display_name": "Reserve"}).status_code == 302
    assert BankConnection.objects.filter(display_name="Reserve").exists()


def test_auditor_sees_but_cannot_change(client, w):
    conn = _file_account(w)
    client.force_login(w["auditor"])
    page = client.get(reverse("bank_feed"))
    assert page.status_code == 200 and b"Import a statement" not in page.content
    assert client.post(reverse("bank_import"), {"account": conn.pk}).status_code == 403
    assert client.post(reverse("bank_match"), {"action": "confirm"}).status_code == 403


def test_pages_are_gone_with_the_feature_off(client, w):
    FeatureSetting.objects.filter(key="bank_feeds").update(enabled=False)
    client.force_login(w["board"])
    assert client.get(reverse("bank_feed")).status_code == 404
    assert b"Bank feed" not in client.get(reverse("accounting")).content
