"""Bank-line descriptions never keep account or routing numbers (SEC-004), and
OFX lines without FITID keep same-day duplicates (SEC-006)."""

from __future__ import annotations

import datetime
import hashlib
import importlib
import json
from types import SimpleNamespace

import pytest
from django.apps import apps as global_apps
from django.db import DatabaseError, connection, transaction
from django.urls import reverse
from django.utils import timezone

from community.models import Role
from community.tests.factories import make_member
from core.models import FeatureSetting
from ledger.bankfeeds import csvfile, ofx, services, simplefin
from ledger.bankfeeds.base import MASK, TransactionInfo, clean_description, redact_numbers
from ledger.models import BankTransaction
from ledger.tests.test_bank_feeds import _file_account, _upload_and_commit

pytestmark = pytest.mark.django_db


@pytest.fixture
def w(settings):
    FeatureSetting.objects.create(key="bank_feeds", enabled=True)
    return {"board": make_member(board=True), "manager": make_member(roles=[Role.MANAGER])}


ACCOUNT = "000123456789"
ROUTING = "021000021"

# What the first masking (migration 0016, frozen) did; kept as it was.
CASES_0016 = [
    (f"WIRE FROM ACCT {ACCOUNT} RTN {ROUTING}", f"WIRE FROM ACCT {MASK}6789 RTN {MASK}0021"),
    ("ACCT#0001-2345-6789 PMT", f"ACCT#{MASK}6789 PMT"),
    ("ACH ID 1234 5678 9012", f"ACH ID {MASK}9012"),
    ("REF 123456", f"REF {MASK}3456"),
    ("CHECK 10234", "CHECK 10234"),
    ("CHECK 1001", "CHECK 1001"),
    ("DEPOSIT 2026-11-15 BRANCH 7", "DEPOSIT 2026-11-15 BRANCH 7"),
    ("POSTED 20261115", "POSTED 20261115"),
    ("ENTRY 11/15/2026", "ENTRY 11/15/2026"),
    ("SETTLED 111526", "SETTLED 111526"),
    ("TOTAL 1234567.89", "TOTAL 1234567.89"),
    ("TOTAL $250000", "TOTAL $250000"),
    ("1,234,567.89 TRANSFER", "1,234,567.89 TRANSFER"),
    ("", ""),
]

# The importer now (fixres BUG-004 / SEC-003 / R2-004), and migration 0020.
CASES = [
    (f"WIRE FROM ACCT {ACCOUNT} RTN {ROUTING}", f"WIRE FROM ACCT {MASK}6789 RTN {MASK}0021"),
    ("ACCT#0001-2345-6789 PMT", f"ACCT#{MASK}6789 PMT"),
    ("ACH ID 1234 5678 9012", f"ACH ID {MASK}9012"),
    ("REF 123456", f"REF {MASK}3456"),
    ("CHECK 10234", "CHECK 10234"),  # check numbers (five digits or fewer) stay
    ("CHECK 1001", "CHECK 1001"),
    ("DEPOSIT 2026-11-15 BRANCH 7", "DEPOSIT 2026-11-15 BRANCH 7"),  # dates stay
    ("ENTRY 11/15/2026", "ENTRY 11/15/2026"),
    ("ENTRY 11.15.26 CHECK 1001", "ENTRY 11.15.26 CHECK 1001"),
    ("CHECK 1001 11/15/2026", "CHECK 1001 11/15/2026"),  # a date never joins a number
    ("SETTLED 111526", "SETTLED 111526"),
    ("TOTAL $250000", "TOTAL $250000"),  # amounts after "$" stay
    ("TOTAL $1,234,567.89", "TOTAL $1,234,567.89"),
    ("PAID 1500.00", "PAID 1500.00"),  # small amounts with cents stay
    ("PAID 12,345.67", "PAID 12,345.67"),
    # Masked now (they were kept before):
    ("ACCT 1234.5678.9012", f"ACCT {MASK}9012"),
    ("ACCT 1234/5678/9012", f"ACCT {MASK}9012"),
    ("WIRE,000123456789,01,REF", f"WIRE,{MASK}8901,REF"),
    ("ACCT 0001234567,5 x", f"ACCT {MASK}5675 x"),
    ("ACCT 000123456789.00", f"ACCT {MASK}8900"),
    ("ACCT 12152024", f"ACCT {MASK}2024"),  # 8 digits read as a date: still masked
    ("POSTED 20261115", f"POSTED {MASK}1115"),
    ("TOTAL 1234567.89", f"TOTAL {MASK}6789"),
    ("1,234,567.89 TRANSFER", f"{MASK}6789 TRANSFER"),
    ("ACCT 2026-13-45", f"ACCT {MASK}1345"),  # not a real date
    (f"ACCT {MASK}6789", f"ACCT {MASK}6789"),  # masking twice changes nothing
    ("", ""),
]


@pytest.mark.parametrize(("raw", "expected"), CASES)
def test_redact_numbers(raw, expected):
    assert redact_numbers(raw) == expected


def test_redaction_never_keeps_more_than_four_digits_of_a_long_number():
    text = clean_description("Payee 9" * 10 + " 4111 1111 1111 4321 " + "x" * 300)
    assert "4111" not in text and text.count(MASK) == 1 and len(text) <= 200


def test_a_number_at_the_length_cap_is_masked_before_the_cut():
    """BUG-004: before, the text was cut to 200 characters first, so a number
    cut at the end kept its first five digits."""
    raw = "x" * 193 + " " + ACCOUNT + " tail"
    text = clean_description(raw)
    assert len(text) <= 200
    assert "00012" not in text and ACCOUNT not in text


def test_a_text_cut_upstream_has_its_trailing_digits_masked():
    assert redact_numbers("MEMO 00012", cut=True) == f"MEMO {MASK}"
    assert redact_numbers("MEMO 00012") == "MEMO 00012"


OFX_WIRE = f"""OFXHEADER:100
DATA:OFXSGML

<OFX><BANKMSGSRSV1><STMTTRNRS><STMTRS><CURDEF>USD
<BANKACCTFROM><BANKID>{ROUTING}<ACCTID>99996789<ACCTTYPE>CHECKING</BANKACCTFROM>
<BANKTRANLIST>
<STMTTRN><TRNTYPE>CREDIT<DTPOSTED>20261103<TRNAMT>450.00<FITID>W1
<NAME>WIRE IN<MEMO>FROM ACCT {ACCOUNT} RTN {ROUTING}</STMTTRN>
<STMTTRN><TRNTYPE>CHECK<DTPOSTED>20261104<TRNAMT>-80.00<FITID>W2<NAME>CHECK 1001</STMTTRN>
</BANKTRANLIST></STMTRS></STMTTRNRS></BANKMSGSRSV1></OFX>
""".encode()


def test_ofx_descriptions_are_redacted():
    (account,) = ofx.parse(OFX_WIRE).accounts
    first, second = account.transactions
    assert first.description == f"WIRE IN · FROM ACCT {MASK}6789 RTN {MASK}0021"
    assert second.description == "CHECK 1001"
    assert ACCOUNT not in repr(account) and ROUTING not in repr(account)


def test_csv_descriptions_and_preview_are_redacted():
    text = f"Date,Description,Amount\n2026-11-03,WIRE FROM {ACCOUNT},450.00\n"
    lines, _ = csvfile.parse(text, csvfile.Mapping(date=0, description=1, amount=2))
    assert lines[0].description == f"WIRE FROM {MASK}6789"
    _headers, sample = csvfile.head(text)
    assert ACCOUNT not in json.dumps(sample)


def test_simplefin_descriptions_and_account_names_are_redacted():
    body = json.dumps(
        {
            "errors": [f"Bank says account {ACCOUNT} needs attention"],
            "accounts": [
                {
                    "id": "ACT-1",
                    "name": f"Checking {ACCOUNT}",
                    "currency": "USD",
                    "balance": "10.00",
                    "balance-date": 1793000000,
                    "transactions": [
                        {
                            "id": "T1",
                            "posted": 1793000000,
                            "amount": "450.00",
                            "description": f"WIRE FROM ACCT {ACCOUNT}",
                            "payee": "",
                            "memo": f"RTN {ROUTING}",
                        }
                    ],
                }
            ],
        }
    ).encode()
    snap = simplefin.parse_accounts(body)
    (account,) = snap.accounts
    assert account.name == f"Checking {MASK}6789" and account.last_four == "6789"
    assert account.lines[0].description == f"WIRE FROM ACCT {MASK}6789 - RTN {MASK}0021"
    assert ACCOUNT not in snap.errors[0]


def test_storing_redacts_whatever_the_provider_passed(w):
    conn = _file_account(w)
    raw = TransactionInfo("raw-1", datetime.date(2026, 11, 3), 100, f"MEMO {ACCOUNT}")
    services.store_lines(conn, [raw], source="csv", actor=w["board"])
    assert BankTransaction.objects.get().description == f"MEMO {MASK}6789"


def test_ofx_import_page_stores_no_full_numbers(client, w):
    conn = _file_account(w)
    client.force_login(w["manager"])
    _upload_and_commit(client, conn, "w.ofx", OFX_WIRE)
    stored = list(BankTransaction.objects.values_list("description", flat=True))
    assert len(stored) == 2
    assert not any(ACCOUNT in d or ROUTING in d for d in stored)


# --- SEC-006: OFX lines without FITID ----------------------------------------------------------

OFX_NO_FITID = b"""OFXHEADER:100
DATA:OFXSGML

<OFX><BANKMSGSRSV1><STMTTRNRS><STMTRS><CURDEF>USD
<BANKACCTFROM><ACCTID>6789<ACCTTYPE>CHECKING</BANKACCTFROM>
<BANKTRANLIST>
<STMTTRN><TRNTYPE>CREDIT<DTPOSTED>20261105<TRNAMT>150.00<NAME>MOBILE DEPOSIT</STMTTRN>
<STMTTRN><TRNTYPE>CREDIT<DTPOSTED>20261105<TRNAMT>150.00<NAME>MOBILE DEPOSIT</STMTTRN>
<STMTTRN><TRNTYPE>CREDIT<DTPOSTED>20261106<TRNAMT>150.00<NAME>MOBILE DEPOSIT</STMTTRN>
</BANKTRANLIST></STMTRS></STMTTRNRS></BANKMSGSRSV1></OFX>
"""


def test_ofx_without_fitid_keeps_identical_same_day_lines():
    (account,) = ofx.parse(OFX_NO_FITID).accounts
    ids = [t.bank_id for t in account.transactions]
    assert len(ids) == 3 and len(set(ids)) == 3
    assert all(i.startswith("ofxh:") for i in ids)
    # The first occurrence keeps the id earlier versions gave it, so files
    # imported before this fix are not imported twice.
    legacy = hashlib.sha256(b"2026-11-05|15000|mobile deposit").hexdigest()[:48]
    assert ids[0] == f"ofxh:{legacy}"
    assert ofx.parse(OFX_NO_FITID).accounts[0].transactions == account.transactions


def test_reimporting_a_file_without_fitid_adds_nothing(client, w):
    conn = _file_account(w)
    client.force_login(w["manager"])
    for _ in range(2):
        _upload_and_commit(client, conn, "n.ofx", OFX_NO_FITID)
    assert BankTransaction.objects.filter(connection=conn).count() == 3


# --- The data migration for lines stored before the fix ------------------------------------------

_migration = importlib.import_module("ledger.migrations.0016_redact_bank_descriptions")


_migration_0020 = importlib.import_module("ledger.migrations.0020_redact_bank_descriptions_again")


@pytest.mark.parametrize(("raw", "expected"), CASES_0016)
def test_first_migration_masking_is_frozen(raw, expected):
    assert _migration.redact_numbers(raw) == expected


@pytest.mark.parametrize(("raw", "expected"), CASES)
@pytest.mark.parametrize("cut", [False, True])
def test_second_migration_masking_matches_the_importer(raw, expected, cut):
    assert _migration_0020.redact_numbers(raw, cut=cut) == redact_numbers(raw, cut=cut)
    if not cut:
        assert redact_numbers(raw) == expected


def test_second_migration_remasks_what_the_first_let_through(w):
    conn = _file_account(w)
    day = datetime.date(2026, 11, 3)
    descriptions = {
        "dots": "WIRE ACCT 1234.5678.9012",
        "comma": "WIRE,000123456789,01,REF",
        "date8": "ACCT 12152024",
        "cut": "x" * 189 + " ACCT 00012",  # cut by the old order at the cap
        "clean": "CHECK 1001 11/15/2026",
    }
    rows = {
        key: BankTransaction.objects.create(
            connection=conn,
            bank_id=f"ofx:{key}",
            posted_on=day,
            amount_cents=100,
            description=text,
            source="ofx",
        )
        for key, text in descriptions.items()
    }
    # The first masking keeps them all as they are (the finding).
    for key in ("dots", "comma", "date8", "cut"):
        assert _migration.redact_numbers(descriptions[key]) == descriptions[key]
    _migration_0020.redact(global_apps, SimpleNamespace(connection=connection))
    stored = {k: BankTransaction.objects.get(pk=r.pk).description for k, r in rows.items()}
    assert stored["dots"] == f"WIRE ACCT {MASK}9012"
    assert stored["comma"] == f"WIRE,{MASK}8901,REF"
    assert stored["date8"] == f"ACCT {MASK}2024"
    assert stored["cut"].endswith(f"ACCT {MASK}") and "00012" not in stored["cut"]
    assert stored["clean"] == descriptions["clean"]
    for key, text in descriptions.items():
        assert stored[key] == redact_numbers(text, cut=len(text) >= _migration_0020.CUT_AT)
    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("UPDATE ledger_banktransaction SET kind = 'x'")


def test_migration_redacts_stored_descriptions_and_nothing_else(w):
    conn = _file_account(w)
    day = datetime.date(2026, 11, 3)
    dirty = BankTransaction.objects.create(
        connection=conn,
        bank_id="ofx:old1",
        posted_on=day,
        amount_cents=45000,
        description=f"WIRE FROM ACCT {ACCOUNT} RTN {ROUTING}",
        kind="credit",
        source="ofx",
    )
    clean = BankTransaction.objects.create(
        connection=conn,
        bank_id="ofx:old2",
        posted_on=day,
        amount_cents=-8000,
        description="CHECK 1001",
        source="ofx",
    )
    fields = ["bank_id", "posted_on", "amount_cents", "kind", "source", "imported_at"]
    before = {
        row["id"]: row for row in BankTransaction.objects.values("id", "description", *fields)
    }

    _migration.redact(global_apps, SimpleNamespace(connection=connection))

    after = {row["id"]: row for row in BankTransaction.objects.values("id", "description", *fields)}
    assert after[dirty.pk]["description"] == f"WIRE FROM ACCT {MASK}6789 RTN {MASK}0021"
    assert after[clean.pk] == before[clean.pk]
    for name in fields:
        assert after[dirty.pk][name] == before[dirty.pk][name]
    # The append-only trigger is back on after the one statement.
    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("UPDATE ledger_banktransaction SET kind = 'x'")
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT tgenabled FROM pg_trigger "
            "WHERE tgname = 'ledger_banktransaction_append_only_row'"
        )
        assert cursor.fetchone()[0] == "O"


# --- The SimpleFIN accounts page loads nothing from outside (D123) -----------------------------


def test_simplefin_accounts_page_adds_no_outside_script_or_csp_source(client, w):
    """Teller Connect needed a third-party script and CSP exception
    (D34-fixinfra-2); SimpleFIN needs none: the bridge is called only from
    the server."""
    client.force_login(w["board"])
    session = client.session
    session["account_authentication_methods_user"] = str(w["board"].pk)
    session["account_authentication_methods"] = [
        {"method": "password", "at": timezone.now().timestamp(), "reauthenticated": True}
    ]
    session.save()
    page = client.get(reverse("bank_connect"))
    assert page.status_code == 200
    csp = page.get("Content-Security-Policy", "")
    assert "simplefin" not in csp and "teller" not in csp
    assert b'<script src="https://' not in page.content


# --- SEC-002: a check number is a check number, never an account number -------------------


@pytest.mark.parametrize(
    ("raw", "kept"),
    [
        ("1043", "1043"),
        ("#1043", "1043"),
        (" 0001043 ", "0001043"),
        ("1234567890", "1234567890"),  # ten digits: the most a check number keeps
        ("12345678901", ""),
        (ACCOUNT, ""),  # twelve digits
        ("4111111111111111", ""),  # never cut to the first digits
        ("1043A", ""),
        ("١٠٤٣", ""),  # non-ASCII digits
        (None, ""),
    ],
)
def test_check_numbers_keep_at_most_ten_digits(raw, kept):
    from ledger.bankfeeds.base import clean_check_number

    assert clean_check_number(raw) == kept


def test_no_source_stores_a_long_number_as_a_check_number(w):
    from ledger.bankfeeds import imports

    # A CSV column mapped as the check number.
    rows = [
        ["Date", "Description", "Amount", "Check"],
        ["2026-11-03", "CHECK", "-10.00", "1043"],
        ["2026-11-04", "CHECK", "-11.00", ACCOUNT],
    ]
    lines, _skipped, _reading = imports.parse_rows(
        rows, {"date": 0, "description": 1, "amount": 2, "check": 3}, "csv"
    )
    assert [x.check_number for x in lines] == ["1043", ""]
    # OFX CHECKNUM.
    data = OFX_WIRE.replace(b"<FITID>W2", f"<FITID>W2<CHECKNUM>{ACCOUNT}".encode())
    data = data.replace(b"<FITID>W1", b"<FITID>W1<CHECKNUM>1001")
    (account,) = ofx.parse(data).accounts
    assert [t.check_number for t in account.transactions] == ["1001", ""]
    # The PDF reading.
    reading = imports.parse_pdf_reading(
        {
            "period_start": "2026-11-01",
            "period_end": "2026-11-30",
            "opening_balance": "0.00",
            "closing_balance": "-21.00",
            "lines": [
                {
                    "date": "2026-11-03",
                    "description": "CHECK",
                    "amount": "-10.00",
                    "check_number": "1043",
                },
                {
                    "date": "2026-11-04",
                    "description": "CHECK",
                    "amount": "-11.00",
                    "check_number": ACCOUNT,
                },
            ],
        }
    )
    assert [x.check_number for x in reading["lines"]] == ["1043", ""]
    # Whatever a provider passes, storing keeps only a real check number.
    conn = _file_account(w)
    services.store_lines(
        conn,
        [
            TransactionInfo("c-1", datetime.date(2026, 11, 3), -100, "CHECK", "", "1043"),
            TransactionInfo("c-2", datetime.date(2026, 11, 3), -200, "CHECK", "", ACCOUNT),
        ],
        source="csv",
        actor=w["board"],
    )
    stored = dict(BankTransaction.objects.values_list("bank_id", "check_number"))
    assert stored == {"c-1": "1043", "c-2": ""}
    assert not BankTransaction.objects.filter(check_number__contains="123456").exists()
