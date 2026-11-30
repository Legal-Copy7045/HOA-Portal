"""Reconcile a bank statement with an uploaded statement (D123; owner: "Should
this allow you to upload a bank statement?"): upload from the page, the
preview, back on commit with the ending balance filled in and its source
shown, matched items ticked, the statement kept as the recorded
reconciliation's evidence, the account named at the top."""

from __future__ import annotations

import datetime
import re
from urllib.parse import parse_qs, urlsplit

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.models import FeatureSetting
from ledger import accounting as acc
from ledger import services as ledger_services
from ledger.bankfeeds import matching, services
from ledger.bankfeeds.models import StatementImport
from ledger.models import BankReconciliation, BankTransaction

pytestmark = pytest.mark.django_db

DAY = datetime.date(2026, 10, 31)
CSV = (
    "Date,Description,Amount,Balance\n"
    "2026-10-03,DEPOSIT D0450,450.00,1450.00\n"
    "2026-10-20,SERVICE CHARGE,-12.00,1438.00\n"
)


@pytest.fixture
def w():
    FeatureSetting.objects.create(key="bank_feeds", enabled=True)
    board = make_member(board=True)
    manager = make_member(roles=[Role.MANAGER])
    conn = services.add_file_account(display_name="Operating", last_four_digits="0101", actor=board)
    services.add_file_account(display_name="Reserve", actor=board)
    lot = LotFactory()
    payment = ledger_services.record_payment(
        lot=lot, amount_cents=45000, received_on=datetime.date(2026, 10, 2), actor=manager
    )
    deposit = acc.create_deposit(
        entry_ids=[payment.pk],
        deposited_on=datetime.date(2026, 10, 2),
        bank_reference="D0450",
        actor=board,
    )
    return {"board": board, "manager": manager, "conn": conn, "deposit": deposit, "lot": lot}


def test_upload_from_the_reconcile_page_and_back(client, w):
    client.force_login(w["manager"])
    page = client.get(reverse("reconcile") + f"?date={DAY.isoformat()}&feed={w['conn'].pk}")
    html = page.content.decode()
    assert "Upload the statement" in html and "Statement closing date" in html
    assert "Account: Operating ··0101" in html
    response = client.post(
        reverse("bank_import"),
        {
            "account": w["conn"].pk,
            "file": SimpleUploadedFile("october.csv", CSV.encode()),
            "period_start": "2026-10-01",
            "period_end": DAY.isoformat(),
            "reconcile_date": DAY.isoformat(),
        },
    )
    imp = StatementImport.objects.get()
    review = reverse("bank_import_review", args=[imp.pk])
    assert response["Location"] == review
    client.post(
        review,
        {
            "action": "map",
            "col_date": "0",
            "col_description": "1",
            "col_amount": "2",
            "col_balance": "3",
        },
    )
    imp.refresh_from_db()
    back = client.post(
        review, {"action": "commit", "line": list(imp.lines.values_list("pk", flat=True))}
    )
    url = urlsplit(back["Location"])
    assert url.path == reverse("reconcile")
    query = parse_qs(url.query)
    assert query == {
        "date": [DAY.isoformat()],
        "feed": [str(w["conn"].pk)],
        "import": [str(imp.pk)],
    }
    assert BankTransaction.objects.filter(statement_import=imp).count() == 2
    # The deposit line carries its reference: a person confirms the match, and it is ticked.
    line = BankTransaction.objects.get(description="DEPOSIT D0450")
    matching.confirm(line, kind="deposit", object_id=w["deposit"].pk, actor=w["manager"])
    html = client.get(back["Location"]).content.decode()
    assert (
        'value="1438.00"' in html and "Filled in from the uploaded statement (october.csv" in html
    )
    assert re.search(rf'name="deposits" value="{w["deposit"].pk}"[^>]* checked', html)
    assert f'name="statement_import" value="{imp.pk}"' in html
    client.post(
        reverse("reconcile"),
        {
            "statement_date": DAY.isoformat(),
            "statement_balance": "1438.00",
            "deposits": [w["deposit"].pk],
            "statement_import": imp.pk,
        },
    )
    rec = BankReconciliation.objects.get()
    assert rec.statement_import_id == imp.pk and rec.connection_id == w["conn"].pk
    accounting = client.get(reverse("accounting")).content.decode()
    assert reverse("bank_import_file", args=[imp.pk]) in accounting


def test_an_upload_from_the_bank_feed_page_returns_to_the_bank_feed(client, w):
    client.force_login(w["manager"])
    client.post(
        reverse("bank_import"),
        {"account": w["conn"].pk, "file": SimpleUploadedFile("october.csv", CSV.encode())},
    )
    imp = StatementImport.objects.get()
    review = reverse("bank_import_review", args=[imp.pk])
    client.post(
        review, {"action": "map", "col_date": "0", "col_description": "1", "col_amount": "2"}
    )
    imp.refresh_from_db()
    back = client.post(
        review, {"action": "commit", "line": list(imp.lines.values_list("pk", flat=True))}
    )
    assert back["Location"] == reverse("bank_feed")


def test_a_draft_or_unknown_import_fills_nothing(client, w):
    client.force_login(w["board"])
    draft = StatementImport.objects.create(connection=w["conn"], kind="csv", uploaded_by=w["board"])
    html = client.get(
        reverse("reconcile") + f"?date={DAY.isoformat()}&import={draft.pk}"
    ).content.decode()
    assert "Filled in from the uploaded statement" not in html
    assert 'name="statement_import"' not in html


def test_owners_cannot_reach_the_reconcile_page(client, w):
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    assert client.get(reverse("reconcile") + f"?date={DAY.isoformat()}").status_code in (403, 404)
