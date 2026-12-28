"""Which account is the home's today (catch-up #468): a sale recorded for a later day gives
the seller's account a closing date at once and opens the buyer's account ahead, so "no
closing date" finds the wrong one until that day."""

from __future__ import annotations

import datetime
import re
from pathlib import Path

import pytest
from django.utils import timezone

from community import reservations, services
from community.models import Account, AccountContact, ContactKind
from community.tests.factories import LotFactory, PersonFactory, make_member
from core.policy import SYSTEM
from core.scoping import system_access

ROOT = Path(__file__).resolve().parents[2]

# Readers that ask for "no closing date" on purpose, with the reason.
ALLOWED = {
    "accounts/access_review.py": "with a comparison of the day",
    "ledger/disbursements.py": "the owners at the closing of an account no longer active",
    "ledger/statement_send.py": "a month compared with the closing day",
    "ledger/yearly_summary.py": "a year compared with the closing day",
    "payments/views.py": "a yearly payment never crosses a planned sale",
    "comms/texts.py": "with a comparison of the day the payment is due",
    "community/account_views.py": "accounts for a chosen period, compared with its first day",
    "community/models.py": "the constraints, and is_active, which compares the day too",
    "community/sale_change.py": "the latest sale and whether its buyers left, whatever today is",
    "community/services.py": "with a comparison of the day, or the planned closing itself",
    "core/policy.py": "with a comparison of the day",
    "ledger/books/audit_export.py": "the export's own open or closed column",
    "ledger/capital_contribution.py": "an account that ended the day it began (a sale called off)",
    "ledger/cashflow.py": "homes with an owner, counted once each whoever owns them",
    "ledger/former_owners.py": "a seller's account, closed for good",
    "ledger/models_adjustments.py": "with a comparison of the day",
    "ledger/statement_email.py": "with a comparison of the day",
    "payments/autopay.py": "a yearly payment never crosses a planned sale",
    "payments/saved_bank.py": "no bank is saved once a sale is planned",
    "payments/checkout.py": "no bank is saved once a sale is planned",
}


def test_no_new_reader_takes_no_closing_date_for_open_today():
    found = set()
    for path in ROOT.glob("*/**/*.py"):
        rel = path.relative_to(ROOT).as_posix()
        if any(
            x in rel for x in ("/tests/", "/migrations/", "demo", "regression/", "node_modules")
        ):
            continue
        if re.search(r"closed_on__isnull=True|closed_on is (?:not )?None", path.read_text("utf-8")):
            found.add(rel)
    assert found - set(ALLOWED) == set(), "use community.models.open_account_q or Account.active()"


@pytest.mark.django_db
def test_the_sellers_household_stays_until_the_sales_day():
    lot = LotFactory(street_address="1 Alpha Way")
    since = timezone.localdate() - datetime.timedelta(days=400)
    make_member(lots=[lot], since=since)
    member = make_member()
    with system_access("t"):
        account = Account.objects.get(lot=lot)
        AccountContact.objects.create(
            account=account, person=member.person, kind=ContactKind.AUTHORIZED, start_date=since
        )
        buyer = PersonFactory()
    day = timezone.localdate() + datetime.timedelta(days=20)
    services.transfer_lot(lot, new_owners=[buyer], transfer_date=day, actor=SYSTEM)
    with system_access("t"):
        account.refresh_from_db()
        assert account.closed_on == day
        assert Account.objects.filter(lot=lot, closed_on__isnull=True).exists()  # the buyer's
    from comms import rsvp

    assert member.person.pk in rsvp._household_person_ids(lot.pk, False)
    assert buyer.pk not in rsvp._household_person_ids(lot.pk, False)
    assert rsvp._household_since(lot.pk, False) == account.opened_on
    assert services.current_homes(member.person) == [lot]
    board = make_member(board=True)
    (row,) = services.roster_rows(actor=board)
    assert len(services.roster_rows(actor=board, include_dormant=True)) == 1
    assert row["account"] == account
    # With its people until that day (stand-in SIR-4002).
    assert [c.person for c in row["contacts"]] == [member.person]
    assert len(row["owners"]) == 1 and buyer not in row["owners"]
    assert row["emails"] == [p.email for p in row["owners"] if p.email]
    rules = type("R", (), {"allow_tenants": False, "allow_authorized": True})()
    assert reservations.bookable_lot_ids(member, rules) == {lot.pk}
