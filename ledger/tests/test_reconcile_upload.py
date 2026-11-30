"""Reconcile a bank statement with an uploaded statement (D123): the upload
comes back to the reconcile page, which since D146 is the books'
per-account reconciliation."""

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
from ledger.bankfeeds import services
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


def test_an_upload_with_a_reconcile_date_returns_to_reconcile(client, w):
    """D146: the upload still comes back to Reconcile a statement, which now
    uses the books' per-account reconciliation (here the books have not
    started, so it says so) and records nothing itself."""
    client.force_login(w["manager"])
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
    assert parse_qs(url.query)["date"] == [DAY.isoformat()]
    assert BankTransaction.objects.filter(statement_import=imp).count() == 2
    html = client.get(back["Location"]).content.decode()
    assert 'data-testid="books-not-started"' in html
    client.post(
        reverse("reconcile"),
        {"statement_date": DAY.isoformat(), "statement_balance": "1438.00"},
    )
    assert not BankReconciliation.objects.exists()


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


def test_owners_cannot_reach_the_reconcile_page(client, w):
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    assert client.get(reverse("reconcile") + f"?date={DAY.isoformat()}").status_code in (403, 404)
