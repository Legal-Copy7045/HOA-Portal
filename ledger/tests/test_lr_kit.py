"""Shared set-up of the deep money check's payment tests (reviewer b)."""

import contextlib
import datetime
from zoneinfo import ZoneInfo

import time_machine
from django.urls import reverse

from community import services as community
from community.models import Account, Person
from core.models import FeatureSetting
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import services as ledger
from ledger.models import LedgerEntry
from payments import autopay, sync
from payments.models import AutopayEvent, PendingCheckout, StripePayment

ET = ZoneInfo("America/New_York")
DUES = 4_000


def D(y, m, d):
    return datetime.date(y, m, d)


@contextlib.contextmanager
def at(y, m, d, hour=12, minute=0):
    with time_machine.travel(datetime.datetime(y, m, d, hour, minute, tzinfo=ET), tick=True):
        yield


def setup_world(w, *, dues=DUES, due_day=1, limit=1_000_000):
    for key, value in (
        ("dues.monthly_cents", dues),
        ("dues.due_day", due_day),
        ("payments.autopay_review_cents", limit),
    ):
        community.set_rule(key=key, value=str(value), citation="Decl. 8", actor=SYSTEM)
    FeatureSetting.objects.create(key="autopay", enabled=True)
    return w


def login(client, user):
    from payments.tests.test_autopay import _fresh

    _fresh(client, user)


def enrol(client, w, lot, user, *, method="us_bank_account", month=None, **saved):
    from payments.tests.test_autopay import _setup

    login(client, user)
    data = {"method": method, "schedule": "annual" if month else "monthly"}
    if month:
        data["annual_month"] = str(month)
    r = client.post(reverse("autopay_start", args=[lot.pk]), data)
    assert r.status_code == 200, r.content[:300]
    s = _setup()
    w["fake"].complete_setup(s.session_id, **saved)
    client.get(reverse("autopay_return", args=[s.pk]), {"session_id": s.session_id})
    s = _setup(s.pk)
    assert s.state == "done"
    with system_access("t"):
        return AutopayEvent.objects.filter(account_id=s.account_id).latest("id")


def account(lot):
    return autopay._current_account(lot.pk)


def post(year, month):
    ledger.post_monthly_assessments(year=year, month=month, actor=SYSTEM)


def due(lot, period):
    with system_access("t"):
        return LedgerEntry.objects.filter(lot=lot, kind="assessment", period=period).latest("id")


def payments(lot):
    with system_access("t"):
        return list(StripePayment.objects.filter(lot=lot).order_by("id"))


def checkouts(lot):
    with system_access("t"):
        return list(PendingCheckout.objects.filter(lot=lot).order_by("id"))


def person(user):
    with system_access("t"):
        return Person.objects.get(user=user)


def accounts(lot):
    with system_access("t"):
        return list(Account.objects.filter(lot=lot).order_by("id"))


def settle(w, lot, *, ok=True, code="insufficient_funds"):
    for c in checkouts(lot):
        if c.state == "processing":
            w["fake"].settle_ach(c.payment_intent_id, ok=ok, code=code)


def pay_once(client, w, lot, user, *, method="bank", status="succeeded", funding="credit", **data):
    """One-time payment on the page; ``data``: amount="12.34" or charge=[...]"""
    login(client, user)
    r = client.post(reverse("pay_checkout", args=[lot.pk]), {"method": method, **data})
    assert r.status_code == 200 and b"checkout.stripe.com" in r.content, r.content[:2000]
    c = checkouts(lot)[-1]
    w["fake"].pay(c.session_id, bank=method == "bank", status=status, funding=funding)
    client.get(reverse("pay_return", args=[c.pk]), {"session_id": c.session_id})
    return checkouts(lot)[-1]


def clearing():
    from ledger.accounting import journal_rows
    from ledger.models import AccountingSetup
    from ledger.tests.accounting_invariants import journal_totals

    gl = AccountingSetup.get().accounts()
    return journal_totals(journal_rows(D(2000, 1, 1), D(2100, 12, 31))).get(
        gl["stripe_clearing"], 0
    )


def bt(w, type_, source, amount, *, fee=0, created=None):
    import time

    row = {
        "id": w["fake"]._id("txn"),
        "type": type_,
        "source": source,
        "amount": amount,
        "fee": fee,
        "net": amount - fee,
        "created": int(created or time.time()),
        "livemode": False,
    }
    w["fake"].balance.append(row)
    return row


__all__ = [n for n in dir() if not n.startswith("__")] + ["sync"]


def poll():
    """What payments.tasks.sync_stripe does every few minutes."""
    sync.poll_open_checkouts()
    sync.poll_processing()
    sync.poll_recorded()
    sync.poll_recent_refunds()
    sync.sync_balance()
