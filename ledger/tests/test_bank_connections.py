"""Several bank connections at once and the Stripe financial account
provider (D148, 0.55): named connections, each with its own credential entry
on Keys and connections and the SimpleFIN approval rules; every association
bank account linked to one connection's account or to statement files only;
an existing single SimpleFIN setup becomes one connection with nothing typed
again; the Stripe client reads financial accounts, balances and posted
transactions (exact signed cents, Stripe's id as the bank id, pagination,
rate limits, test and live mode) and never moves money. Fake bridges and a
fake Stripe answer every request: no network, fictional data only."""

from __future__ import annotations

import base64
import datetime
import json
import logging
import pathlib
import re
import time
import urllib.parse

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import credential_checks, credentials
from core.credential_checks import TestResult as Result
from core.models import CredentialChange, FeatureSetting
from ledger.bankfeeds import connections, feed, simplefin, stripe_fa
from ledger.bankfeeds.base import BankFeedError
from ledger.bankfeeds.models import BankFeedFetch, FeedConnection, SimpleFINAccount
from ledger.bankfeeds.stripe_fa import StripeFAError
from ledger.models import BankBalance, BankConnection, BankTransaction

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _rules_before_0870(monkeypatch):
    """These tests walk the two-person path (the rows pinned below); the
    owner's starting values (D181 addendum) are tested in
    core/tests/test_approval_rules_start.py."""
    from core.tests.approval_before import before_0870

    before_0870(monkeypatch, "keys.bank_connection", "keys.stripe_change", "keys.pin_move")


HOST = "beta-bridge.simplefin.org"
# Fictional bridge logins and Stripe keys: never real.
LOGINS = {
    "a": ("TESTONLYuserA", "TESTONLYpassA"),
    "b": ("TESTONLYuserB", "TESTONLYpassB"),
}
ACCESS = {k: f"https://{u}:{p}@{HOST}/simplefin" for k, (u, p) in LOGINS.items()}
STRIPE_KEY = "rk_" + "test_TESTONLYfictionalread0001"
STRIPE_KEY_LIVE = "rk_" + "live_TESTONLYfictionalread0002"
FULL_KEY = "sk_" + "test_TESTONLYfictionalfull0003"
ACCT = "acct_TESTONLYassoc01"
ROUTING = "110000000"  # fictional routing number Stripe's answer carries; never kept
ACCOUNT_NUMBER = "000123456789"  # fictional; only its last four may be kept


def _epoch(day: datetime.date) -> int:
    return int(timezone.make_aware(datetime.datetime.combine(day, datetime.time(12))).timestamp())


class TwoBridges:
    """Two SimpleFIN Bridge logins (two banks), told apart by the login."""

    def __init__(self):
        today = timezone.localdate()
        self.calls = []
        self.accounts = {
            "a": [
                {
                    "id": "ACT-a-operating",
                    "name": "First Bank Checking (1111)",
                    "currency": "USD",
                    "balance": "1000.00",
                    "balance-date": _epoch(today),
                    "org": {"name": "First Example Bank (fictional)"},
                    "transactions": [
                        {
                            "id": "TX-a1",
                            "posted": _epoch(today - datetime.timedelta(days=1)),
                            "amount": "100.00",
                            "description": "DEPOSIT",
                        }
                    ],
                }
            ],
            "b": [
                {
                    "id": "ACT-b-reserve",
                    "name": "Second Bank Savings (2222)",
                    "currency": "USD",
                    "balance": "5000.00",
                    "balance-date": _epoch(today),
                    "org": {"name": "Second Example Bank (fictional)"},
                    "transactions": [
                        {
                            "id": "TX-b1",
                            "posted": _epoch(today - datetime.timedelta(days=2)),
                            "amount": "-25.00",
                            "description": "FEE",
                        }
                    ],
                }
            ],
        }

    def __call__(self, method, url, headers, data):
        self.calls.append((method, url))
        for key, (user, password) in LOGINS.items():
            auth = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
            if headers.get("Authorization") == auth:
                rows = self.accounts[key]
                query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
                if "balances-only" in query:
                    rows = [{k: v for k, v in a.items() if k != "transactions"} for a in rows]
                return 200, json.dumps({"errors": [], "accounts": rows}).encode()
        return 403, b""


# Stripe's documented example of a storage account's deposit insurance
# (docs.stripe.com/api/v2/money-management/financial-accounts/object:
# ``storage.deposit_insurance_eligibility`` is an array of ``{bank_name,
# currencies, type}``, ``bank_name`` e.g. ``fifth_third``, ``type`` ``fdic`` or
# ``fdic_passthrough``; present only with ``include[0]=storage.deposit_insurance_eligibility``).
PASSTHROUGH = [{"bank_name": "fifth_third", "currencies": ["usd"], "type": "fdic_passthrough"}]


def _fa(
    fa_id, name, cents, *, livemode=False, insurance=PASSTHROUGH, currency="usd", status="open"
):
    """A v2 FinancialAccount in the shape of Stripe's documented example:

        {"id": "fa_65NvTFNd...", "object": "v2.money_management.financial_account",
         "balance": {"available": {"usd": {"value": 0, "currency": "usd"}},
                     "inbound_pending": {...}, "outbound_pending": {...}},
         "country": "US", "created": "2023-02-24T22:48:56.363Z",
         "display_name": "Sample FinancialAccount", "livemode": true,
         "metadata": null, "status": "open",
         "storage": {"holds_currencies": ["usd"]}, "type": "storage"}

    (fictional values)."""
    return {
        "id": fa_id,
        "object": "v2.money_management.financial_account",
        "display_name": name,
        "type": "storage",
        "status": status,
        "livemode": livemode,
        "metadata": None,
        "created": "2026-01-05T12:00:00.000Z",
        "country": "US",
        "storage": {
            "holds_currencies": [currency],
            "deposit_insurance_eligibility": insurance,
        },
        "balance": {
            "available": {currency: {"value": cents, "currency": currency}},
            "inbound_pending": {currency: {"value": 0, "currency": currency}},
            "outbound_pending": {currency: {"value": 0, "currency": currency}},
        },
    }


def _txn(txn_id, cents, day, *, status="posted", pending=0, livemode=False, currency="usd"):
    """A v2 Transaction in the shape of Stripe's documented example:

        {"id": "trxn_65NygiBH...", "object": "v2.money_management.transaction",
         "amount": {"value": -1000, "currency": "usd"},
         "balance_impact": {"available": {"value": -1000, "currency": "usd"},
                            "inbound_pending": {"value": 0, "currency": "usd"},
                            "outbound_pending": {"value": 0, "currency": "usd"}},
         "category": "outbound_transfer", "created": "2023-03-24T22:06:37.343Z",
         "financial_account": "fa_65Nvnn...", "flow": {..., "type": "outbound_transfer"},
         "livemode": true, "status": "posted",
         "status_transitions": {"posted_at": "2023-03-24T22:06:35.409Z", "void_at": null}}

    (fictional values; money out is negative, money in positive)."""
    at = timezone.make_aware(datetime.datetime.combine(day, datetime.time(15)))
    stamp = at.astimezone(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    impact = {
        "available": {"value": cents if status == "posted" else 0, "currency": currency},
        "inbound_pending": {"value": pending if pending > 0 else 0, "currency": currency},
        "outbound_pending": {"value": pending if pending < 0 else 0, "currency": currency},
    }
    return {
        "id": txn_id,
        "object": "v2.money_management.transaction",
        "amount": {"value": cents if status == "posted" else pending, "currency": currency},
        "balance_impact": impact,
        "category": "received_credit" if cents > 0 else "outbound_payment",
        "description": "Assessment deposit" if cents > 0 else "Landscaping vendor",
        "financial_account": "fa_TESTONLYoperating",
        "livemode": livemode,
        "status": status,
        "created": stamp,
        "flow": None,
        "status_transitions": {
            "posted_at": stamp if status == "posted" else None,
            "void_at": stamp if status == "void" else None,
        },
    }


class FakeStripe:
    """Stripe's v2 money management API (GET only), with pages and a 429."""

    def __init__(self):
        today = timezone.localdate()
        self.calls: list[tuple[str, dict]] = []
        self.rate_limit_once = False
        self.live = False
        self.accounts = [
            _fa("fa_TESTONLYoperating", "Operating", 1_234_567),
            _fa("fa_TESTONLYreserve", "Reserve", 9_900_00, insurance=[]),
        ]
        self.addresses = {}  # financial account -> FinancialAddress rows (default: one)
        self.txns = {
            "fa_TESTONLYoperating": [
                _txn("trxn_TESTONLY001", 45_000, today - datetime.timedelta(days=3)),
                _txn("trxn_TESTONLY002", -12_345, today - datetime.timedelta(days=2)),
                _txn("trxn_TESTONLY003", 0, today, status="pending", pending=7_500),
                _txn("trxn_TESTONLY004", 99, today, status="void"),
                _txn("trxn_TESTONLY005", 1_00, today - datetime.timedelta(days=1)),
            ],
            "fa_TESTONLYreserve": [],
        }

    def _page(self, rows, path, query, size=2, absolute=False):
        """A v2 list page: ``data``, ``next_page_url`` (null on the last
        page) and ``previous_page_url``; the page token is ``page``."""
        start = int(query.get("page", ["0"])[0])
        body = {"data": rows[start : start + size], "next_page_url": None}
        body["previous_page_url"] = None
        if start + size < len(rows):
            rest = {k: v[0] for k, v in query.items() if k != "page"}
            rest["page"] = str(start + size)
            nxt = f"{path}?{urllib.parse.urlencode(rest)}"
            body["next_page_url"] = f"https://api.stripe.com{nxt}" if absolute else nxt
        return body

    def _address(self, fa):
        """A FinancialAddress in the shape of Stripe's documented list
        example (``bank_account.aba`` with ``account_number``,
        ``routing_number``, ``bank_name`` and ``last4``), fictional values."""
        four = "4321" if fa.endswith("operating") else "8765"
        return {
            "id": "finaddr_TESTONLY" + four,
            "object": "v2.money_management.financial_address",
            "type": "bank_account",
            "bank_account": {
                "type": "aba",
                "currency": "usd",
                "country": "us",
                "aba": {
                    "account_number": ACCOUNT_NUMBER[:-4] + four,
                    "routing_number": ROUTING,
                    "bank_name": "Example Partner Bank (fictional)",
                    "last4": four,
                    "account_holder_name": "Oak Creek Farms HOA (fictional)",
                },
            },
            "financial_account": fa,
            "status": "active",
            "created": "2026-01-05T12:00:00.000Z",
            "settlement_currency": "usd",
            "livemode": self.live,
        }

    def __call__(self, url, headers):
        parts = urllib.parse.urlsplit(url)
        self.calls.append((parts.path, dict(headers)))
        assert parts.hostname == "api.stripe.com"
        if headers.get("Authorization") not in (
            f"Bearer {STRIPE_KEY}",
            f"Bearer {STRIPE_KEY_LIVE}",
        ):
            return 401, b"", {}
        if self.rate_limit_once:
            self.rate_limit_once = False
            return 429, b"", {"Retry-After": "1"}
        query = urllib.parse.parse_qs(parts.query)
        # Every v2 call names the documented version; v1 keeps the payments one.
        if parts.path.startswith("/v2/"):
            assert headers.get("Stripe-Version") == "2026-11-18.endive"
            assert 1 <= int(query.get("limit", ["10"])[0]) <= 20
        else:
            assert headers.get("Stripe-Version") == stripe_fa.V1_API_VERSION
        if parts.path == "/v1/account":
            body = {"id": ACCT, "object": "account"}
        elif parts.path == "/v2/money_management/financial_accounts":
            assert query["include[0]"] == ["storage.deposit_insurance_eligibility"]
            rows = [dict(a, livemode=self.live) for a in self.accounts]
            # Without ``statuses`` closed accounts are not returned (the docs).
            rows = [a for a in rows if a["status"] != "closed"]
            body = self._page(rows, parts.path, query, size=1, absolute=True)
        elif parts.path == "/v2/money_management/financial_addresses":
            fa = query["financial_account"][0]
            rows = self.addresses.get(fa, [self._address(fa)])
            body = {"data": rows, "next_page_url": None, "previous_page_url": None}
        elif parts.path == "/v2/money_management/transactions":
            assert "created_gte" not in query and query["created[gte]"][0].endswith("Z")
            rows = [dict(t, livemode=self.live) for t in self.txns[query["financial_account"][0]]]
            body = self._page(rows, parts.path, query)
        else:
            return 404, b"", {}
        return 200, json.dumps(body).encode(), {}


@pytest.fixture
def bridges(monkeypatch):
    fake = TwoBridges()
    monkeypatch.setattr(simplefin, "transport", fake)
    return fake


@pytest.fixture
def stripe(monkeypatch):
    fake = FakeStripe()
    monkeypatch.setattr(stripe_fa, "transport", fake)
    monkeypatch.setattr(stripe_fa, "sleep", lambda s: None)
    return fake


@pytest.fixture
def w(settings, bridges, stripe):
    """Three connections at once: two SimpleFIN logins and a Stripe
    financial account, their credentials as the server fallback."""
    settings.SIMPLEFIN_ACCESS_URL = ACCESS["a"]
    settings.SIMPLEFIN_2_ACCESS_URL = ACCESS["b"]
    settings.STRIPE_FA_1_KEY = STRIPE_KEY
    settings.DEPLOYMENT_STAGE = "local"
    FeatureSetting.objects.create(key="bank_feeds", enabled=True)
    credentials.forget()
    admin = make_member(roles=[Role.SYSADMIN])
    first = connections.ensure_first_simplefin()
    second = connections.add(name="Second bank", provider="simplefin", actor=admin)
    fa = connections.add(name="Stripe treasury", provider="stripe_fa", actor=admin)
    return {
        "first": first,
        "second": second,
        "fa": fa,
        "admin": admin,
        "board": make_member(board=True),
        "board2": make_member(board=True),
        "manager": make_member(roles=[Role.MANAGER]),
        "owner": make_member(lots=[LotFactory()]),
    }


def _link_all(w):
    linked = {}
    for source in (w["first"], w["second"], w["fa"]):
        feed.refresh_accounts(source, actor=w["board"])
        for sf in feed.simplefin_accounts(source):
            linked[sf.external_id] = feed.map_account(sf, actor=w["board"])
    return linked


# --- Several connections at once -------------------------------------------------------------


def test_three_connections_each_with_its_own_credential_entry(w):
    assert w["first"].credential == "simplefin"
    assert w["second"].credential == "simplefin_2"
    assert w["fa"].credential == "stripe_fa_1"
    assert connections.secret(w["second"]) == ACCESS["b"]
    assert connections.secret(w["fa"]) == STRIPE_KEY
    assert all(connections.configured(c) for c in (w["first"], w["second"], w["fa"]))
    with pytest.raises(BankFeedError, match="already has that name"):
        connections.add(name="second BANK", provider="simplefin", actor=w["admin"])


def test_accounts_of_two_connections_are_linked_and_synced_separately(w, bridges, stripe):
    linked = _link_all(w)
    assert set(linked) == {
        "ACT-a-operating",
        "ACT-b-reserve",
        "fa_TESTONLYoperating",
        "fa_TESTONLYreserve",
    }
    assert linked["ACT-a-operating"].feed == w["first"]
    assert linked["ACT-b-reserve"].feed == w["second"]
    assert linked["fa_TESTONLYoperating"].provider == "stripe_fa"
    result = feed.sync(actor=w["board"])
    assert result["new"] == 2 + 3  # one line each from the bridges, three posted at Stripe
    lines = {
        (t.connection.feed.name, t.bank_id, t.amount_cents, t.source)
        for t in BankTransaction.objects.all()
    }
    assert ("SimpleFIN", "sfin:TX-a1", 10000, "simplefin") in lines
    assert ("Second bank", "sfin:TX-b1", -2500, "simplefin") in lines
    assert ("Stripe treasury", "stripe:trxn_TESTONLY002", -12345, "stripe_fa") in lines
    # Each SimpleFIN login was asked with its own access (its own budget).
    assert feed.requests_today(w["first"]) == 2 and feed.requests_today(w["second"]) == 2
    # The per-account button syncs that account's connection only.
    before = len(bridges.calls)
    feed.sync(linked["ACT-b-reserve"], actor=w["board"])
    assert len(bridges.calls) == before + 1
    assert BankFeedFetch.objects.filter(feed=w["second"], kind="sync").count() == 2


def test_an_account_has_one_source(w):
    linked = _link_all(w)
    sf = SimpleFINAccount.objects.get(feed=w["second"], external_id="ACT-b-reserve")
    with pytest.raises(BankFeedError, match="already feeds"):
        feed.map_account(sf, actor=w["board"])
    other = SimpleFINAccount.objects.get(feed=w["fa"], external_id="fa_TESTONLYreserve")
    feed.disconnect(linked["fa_TESTONLYreserve"], actor=w["board"])
    with pytest.raises(BankFeedError, match="one source"):
        feed.map_account(other, connection=linked["ACT-b-reserve"], actor=w["board"])
    # The database holds the rule too: a fed account names its connection.
    from django.db import IntegrityError, transaction

    with pytest.raises(IntegrityError), transaction.atomic():
        BankConnection.objects.create(
            provider="stripe_fa",
            display_name="No connection",
            external_account_id="fa_x",
            created_by=w["board"],
        )


def test_the_bank_tiles_read_each_accounts_own_connection(w):
    from ledger import bank_position

    linked = _link_all(w)
    feed.sync(actor=w["board"])
    op = bank_position.feed_figure(linked["fa_TESTONLYoperating"])
    assert op.cents == 1_234_567 and op.source == bank_position.FEED
    assert bank_position.feed_figure(linked["ACT-b-reserve"]).cents == 500_000
    assert BankBalance.objects.filter(source="stripe_fa").count() == 2


def test_health_names_the_connection_with_a_problem(w, stripe):
    linked = _link_all(w)
    feed.sync(actor=w["board"])
    assert feed.health() == (True, "Synced in the last 3 days")
    stripe.accounts = []  # the account is gone at Stripe
    assert feed.sync(linked["fa_TESTONLYoperating"], actor=w["board"])["missing"] == 2
    ok, words = feed.health()
    assert not ok and words.startswith("Stripe treasury:")


def test_daily_task_syncs_every_connection_once(w):
    _link_all(w)
    assert feed.sync_all() == 3
    assert feed.sync_all() == 0  # each synced in the last RESYNC_HOURS


# --- An existing single SimpleFIN setup ----------------------------------------------------


def test_migration_moves_an_existing_simplefin_setup_to_one_connection(settings, bridges):
    """0101: the accounts mirrored before 0.55 and the saved entry become the
    connection "SimpleFIN" holding the same entry: nothing is typed again."""
    import importlib

    from django.apps import apps

    module = importlib.import_module("ledger.migrations.0052_bankfeeds_connections")
    settings.SIMPLEFIN_ACCESS_URL = ""
    credentials.forget()
    sf = SimpleFINAccount.objects.create(external_id="ACT-old", name="Old checking")
    CredentialChange.objects.create(service="simplefin", kind="set", approvals_needed=0)
    module.existing_simplefin_to_connection(apps, None)
    conn = FeedConnection.objects.get()
    assert (conn.name, conn.provider, conn.credential) == ("SimpleFIN", "simplefin", "simplefin")
    sf.refresh_from_db()
    assert sf.feed == conn


def test_migration_leaves_an_install_without_simplefin_alone():
    import importlib

    from django.apps import apps

    module = importlib.import_module("ledger.migrations.0052_bankfeeds_connections")
    module.existing_simplefin_to_connection(apps, None)
    assert not FeedConnection.objects.exists()


def test_an_env_only_simplefin_setup_gets_its_connection_on_first_use(settings, bridges):
    settings.SIMPLEFIN_ACCESS_URL = ACCESS["a"]
    FeatureSetting.objects.create(key="bank_feeds", enabled=True)
    credentials.forget()
    board = make_member(board=True)
    feed.refresh_accounts(actor=board)  # the old call, no connection named
    conn = FeedConnection.objects.get()
    assert conn.credential == "simplefin" and feed.access_url() == ACCESS["a"]
    made = feed.map_account(SimpleFINAccount.objects.get(), actor=board)
    assert made.feed == conn and feed.sync(actor=board)["new"] == 1


# --- The Stripe financial account provider -------------------------------------------------


def test_stripe_accounts_balances_last_four_and_insurance_note(stripe):
    snap = stripe_fa.fetch(STRIPE_KEY, balances_only=True)
    by_id = {a.external_id: a for a in snap.accounts}
    op = by_id["fa_TESTONLYoperating"]
    assert (op.name, op.last_four, op.currency, op.balance_cents) == (
        "Operating",
        "4321",
        "USD",
        1_234_567,
    )
    assert op.note == ("Deposit insurance: FDIC pass-through at Fifth Third (as Stripe reports it)")
    assert by_id["fa_TESTONLYreserve"].note.startswith("Deposit insurance: not eligible")
    # Two pages of accounts were read (pagination by next_page_url).
    pages = [p for p, _ in stripe.calls if p.endswith("/financial_accounts")]
    assert len(pages) == 2


def test_stripe_lines_are_signed_cents_with_stripes_id_and_posted_only(stripe):
    snap = stripe_fa.fetch(STRIPE_KEY, account_ids=("fa_TESTONLYoperating",))
    (account,) = snap.accounts
    got = {(x.bank_id, x.amount_cents) for x in account.lines}
    assert got == {
        ("stripe:trxn_TESTONLY001", 45_000),
        ("stripe:trxn_TESTONLY002", -12_345),
        ("stripe:trxn_TESTONLY005", 100),
    }
    assert account.pending == 1 and account.skipped == 1  # pending and void
    # Five transactions over three pages of two.
    assert len([p for p, _ in stripe.calls if p.endswith("/transactions")]) == 3


@pytest.mark.parametrize("value", [1.5, True, "12.50", "abc", None, 10**12])
def test_stripe_amounts_must_be_whole_minor_units(value):
    with pytest.raises(StripeFAError):
        stripe_fa.minor_units(value)


def test_stripe_lines_are_stored_once(w, stripe):
    _link_all(w)
    first = feed.sync(source=w["fa"], actor=w["board"])
    again = feed.sync(source=w["fa"], actor=w["board"])
    assert first["new"] == 3 and again["new"] == 0 and again["seen"] == 3
    assert BankTransaction.objects.filter(source="stripe_fa").count() == 3


def test_stripe_rate_limit_is_retried_then_reported(stripe, monkeypatch):
    stripe.rate_limit_once = True
    assert stripe_fa.account_id(STRIPE_KEY) == ACCT
    monkeypatch.setattr(stripe_fa, "transport", lambda url, headers: (429, b"", {}))
    with pytest.raises(StripeFAError) as exc:
        stripe_fa.account_id(STRIPE_KEY)
    assert exc.value.code == "too_many"


def test_stripe_pages_are_followed_on_the_same_path_only(stripe, monkeypatch):
    def evil(url, headers):
        body = {"data": [], "next_page_url": "https://elsewhere.example.org/v2/x"}
        return 200, json.dumps(body).encode(), {}

    monkeypatch.setattr(stripe_fa, "transport", evil)
    with pytest.raises(StripeFAError):
        stripe_fa.fetch(STRIPE_KEY, balances_only=True)


def test_stripe_next_page_url_to_another_path_is_refused(stripe, monkeypatch):
    def sideways(url, headers):
        body = {"data": [], "next_page_url": "/v2/money_management/financial_addresses?page=x"}
        return 200, json.dumps(body).encode(), {}

    monkeypatch.setattr(stripe_fa, "transport", sideways)
    with pytest.raises(StripeFAError):
        stripe_fa.fetch(STRIPE_KEY, balances_only=True)


def test_stripe_only_open_us_dollar_accounts_are_listed(stripe):
    stripe.accounts += [
        _fa("fa_TESTONLYopening", "Opening", 0, status="pending"),
        _fa("fa_TESTONLYeuros", "Euros", 500, currency="eur"),
        _fa("fa_TESTONLYclosed", "Closed", 0, status="closed"),
    ]
    snap = stripe_fa.fetch(STRIPE_KEY, balances_only=True)
    assert {a.external_id for a in snap.accounts} == {
        "fa_TESTONLYoperating",
        "fa_TESTONLYreserve",
    }


def test_stripe_insurance_note_needs_the_included_field(stripe):
    stripe.accounts[0]["storage"]["deposit_insurance_eligibility"] = None
    stripe.accounts[1]["storage"]["deposit_insurance_eligibility"] = [
        {"bank_name": "fifth_third", "currencies": ["usd"], "type": "fdic"},
        {"bank_name": "fifth_third", "currencies": ["eur"], "type": "fdic_passthrough"},
    ]
    by_id = {a.external_id: a for a in stripe_fa.fetch(STRIPE_KEY, balances_only=True).accounts}
    assert by_id["fa_TESTONLYoperating"].note == ""
    assert by_id["fa_TESTONLYreserve"].note == (
        "Deposit insurance: FDIC (deposit account) at Fifth Third (as Stripe reports it)"
    )


def test_stripe_address_last_four_from_the_active_aba_address(stripe):
    archived = stripe._address("fa_TESTONLYoperating")
    archived.update(status="archived")
    archived["bank_account"]["aba"]["last4"] = "1111"
    active = stripe._address("fa_TESTONLYoperating")
    del active["bank_account"]["aba"]["last4"]  # the object reference does not list it
    active["bank_account"]["aba"]["account_number"] = "000555502468"
    stripe.addresses["fa_TESTONLYoperating"] = [archived, active]
    by_id = {a.external_id: a for a in stripe_fa.fetch(STRIPE_KEY, balances_only=True).accounts}
    assert by_id["fa_TESTONLYoperating"].last_four == "2468"
    assert by_id["fa_TESTONLYoperating"].org_name == "Example Partner Bank (fictional)"


def test_stripe_lines_skip_other_currencies_accounts_and_ids(stripe):
    today = timezone.localdate()
    other_fa = _txn("trxn_TESTONLY006", 700, today)
    other_fa["financial_account"] = "fa_TESTONLYreserve"
    stripe.txns["fa_TESTONLYoperating"] = [
        _txn("trxn_TESTONLY001", 45_000, today),
        _txn("trxn_TESTONLY007", 300, today, currency="eur"),
        _txn("notatrxn_TESTONLY", 200, today),
        other_fa,
    ]
    (account,) = stripe_fa.fetch(STRIPE_KEY, account_ids=("fa_TESTONLYoperating",)).accounts
    assert [x.bank_id for x in account.lines] == ["stripe:trxn_TESTONLY001"]
    assert account.skipped == 3


def test_stripe_test_and_live_mode_rules(settings, stripe):
    settings.DEPLOYMENT_STAGE = "local"
    assert stripe_fa.key_problem(STRIPE_KEY) == ""
    assert stripe_fa.key_problem(STRIPE_KEY_LIVE) == "live_off_production"
    assert stripe_fa.key_problem(FULL_KEY) == "full_key"
    settings.DEPLOYMENT_STAGE = "production"
    assert stripe_fa.key_problem(STRIPE_KEY) == "test_in_production"
    assert stripe_fa.key_problem(STRIPE_KEY_LIVE) == ""
    # A test-mode key that gets live objects back is refused.
    settings.DEPLOYMENT_STAGE = "local"
    stripe.live = True
    with pytest.raises(StripeFAError) as exc:
        stripe_fa.fetch(STRIPE_KEY, balances_only=True)
    assert exc.value.code == "mode_mismatch"


def test_setup_mode_refuses_a_live_stripe_financial_account_key(settings):
    from core import setup_mode

    settings.DEPLOYMENT_STAGE = "production"
    from unittest import mock

    with mock.patch.object(setup_mode, "on", return_value=True):
        assert stripe_fa.key_problem(STRIPE_KEY_LIVE) == "live_in_setup_mode"
        with pytest.raises(credentials.CredentialError, match="setup mode"):
            setup_mode.refuse_live_keys("stripe_fa_1", {"STRIPE_FA_1_KEY": STRIPE_KEY_LIVE})


def test_the_keys_test_reads_the_account_and_pins_it(w, stripe):
    result = credential_checks.run("stripe_fa_1", {"STRIPE_FA_1_KEY": STRIPE_KEY})
    assert result.ok and result.account_ref == ACCT
    assert "Nothing was moved" in result.words and STRIPE_KEY not in result.words
    bad = credential_checks.run("stripe_fa_1", {"STRIPE_FA_1_KEY": FULL_KEY})
    assert not bad.ok and bad.code == "format"


def test_no_money_moving_calls_exist():
    """The Stripe financial account client only ever reads: no POST, and no
    payment, transfer or payout endpoint anywhere in the bank feed code."""
    here = pathlib.Path(stripe_fa.__file__).parent
    source = (here / "stripe_fa.py").read_text()
    assert re.search(r"\bPOST\b", source.split('"""', 2)[2].replace("but a GET", "")) is None
    assert 'method="GET"' in source and "data=" not in source.split("def _transport", 1)[1][:600]
    forbidden = (
        "outbound_payment",
        "outbound_transfer",
        "/v1/transfers",
        "/v1/payouts",
        "/v2/money_management/outbound",
        "/v1/treasury/outbound",
        "payment_intents",
        "stripe_api",
    )
    for path in here.glob("*.py"):
        text = path.read_text()
        code = re.sub(r'""".*?"""', "", text, flags=re.S)
        for word in forbidden:
            assert word not in code, (path.name, word)
    assert set(stripe_fa._PATHS) == {
        "/v1/account",
        "/v2/money_management/financial_accounts",
        "/v2/money_management/financial_addresses",
        "/v2/money_management/transactions",
    }
    assert not hasattr(stripe_fa, "post")


def test_the_routing_and_account_numbers_are_never_kept(w):
    _link_all(w)
    feed.sync(source=w["fa"], actor=w["board"])
    stored = json.dumps(
        list(SimpleFINAccount.objects.values()) + list(BankConnection.objects.values()),
        default=str,
    )
    assert ROUTING not in stored and ACCOUNT_NUMBER[:-4] not in stored
    assert SimpleFINAccount.objects.get(external_id="fa_TESTONLYoperating").last_four == "4321"


def test_the_key_never_reaches_a_log_the_audit_or_a_page(client, w, caplog):
    caplog.set_level(logging.DEBUG)
    _link_all(w)
    feed.sync(actor=w["board"])
    session_user = w["admin"]
    client.force_login(session_user)
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
    ]
    session.save()
    page = client.get(reverse("keys_connections")).content.decode()
    assert "Stripe treasury" in page and "Second bank" in page
    texts = [page, caplog.text] + [json.dumps(e.metadata) for e in AuditEvent.objects.all()]
    for text in texts:
        for secret in (STRIPE_KEY, LOGINS["a"][1], LOGINS["b"][1]):
            assert secret not in text


# --- Approval rules for a connection's key -----------------------------------------------


@pytest.mark.parametrize(
    "entry,name,ref,other",
    [
        ("stripe_fa_1", "STRIPE_FA_1_KEY", ACCT, "acct_TESTONLYother9"),
        ("simplefin_2", "SIMPLEFIN_2_ACCESS_URL", f"{HOST}#aaaa", f"{HOST}#bbbb"),
    ],
)
def test_a_connection_key_follows_the_simplefin_rules(settings, entry, name, ref, other):
    settings.STRIPE_FA_1_KEY = settings.SIMPLEFIN_2_ACCESS_URL = ""
    credentials.forget()
    admin = make_member(roles=[Role.SYSADMIN])
    board = make_member(board=True)
    both = make_member(board=True, roles=[Role.SYSADMIN])
    value = STRIPE_KEY if entry.startswith("stripe") else ACCESS["b"]
    change = credentials.save(both, entry, {name: value}, test=Result(True, "ok", "ok", ref))
    assert change.approvals_needed == 1 and change.wait_hours == 0
    assert credentials.get(name) == ""  # waits for a board member who did not enter it
    with pytest.raises(credentials.CredentialError):
        credentials.decide(both, change, "approve")  # never the person who made it
    credentials.decide(board, change, "approve")
    assert credentials.get(name) == value and credentials.pin(entry) == ref
    with pytest.raises(credentials.CredentialError, match="different"):
        credentials.save(admin, entry, {name: value}, test=Result(True, "ok", "ok", other))
    moved = credentials.save(
        admin, entry, {name: value}, test=Result(True, "ok", "ok", other), pin_change=True
    )
    assert moved.approvals_needed == credentials.PIN_CHANGE_APPROVALS
    assert moved.wait_hours == credentials.PIN_CHANGE_WAIT_HOURS


def test_a_connection_with_a_key_or_an_account_cannot_be_removed(w, settings):
    linked = _link_all(w)
    feed.sync(actor=w["board"])
    with pytest.raises(BankFeedError, match="still feeds"):
        connections.remove(w["second"], actor=w["admin"])
    feed.disconnect(linked["ACT-b-reserve"], actor=w["board"])
    with pytest.raises(BankFeedError, match="server's own settings"):
        connections.remove(w["second"], actor=w["admin"])
    settings.SIMPLEFIN_2_ACCESS_URL = ""
    credentials.forget()
    connections.remove(w["second"], actor=w["admin"])
    assert not connections.live().filter(pk=w["second"].pk).exists()
    assert BankTransaction.objects.filter(bank_id="sfin:TX-b1").exists()  # lines kept
    # A new SimpleFIN connection gets a never-used entry first.
    again = connections.add(name="Third bank", provider="simplefin", actor=w["admin"])
    assert again.credential == "simplefin_3"


def test_adding_a_connection_is_the_sysadmins_and_the_board_is_told(
    w, django_capture_on_commit_callbacks, mailoutbox
):
    for who in ("board", "manager", "owner"):
        with pytest.raises(PermissionDenied):
            connections.add(name="Nope", provider="stripe_fa", actor=w[who])
    with django_capture_on_commit_callbacks(execute=True):
        made = connections.add(name="Stripe reserve", provider="stripe_fa", actor=w["admin"])
    assert made.credential == "stripe_fa_2"
    assert any("Stripe reserve" in m.subject for m in mailoutbox)
    event = AuditEvent.objects.get(action="bank_feed.connection_added", metadata__feed_id=made.pk)
    assert event.metadata["credential"] == "stripe_fa_2"


# --- Pages and roles -------------------------------------------------------------------------


def _mfa(client, user):
    client.force_login(user)
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
    ]
    session.save()


def test_bank_connection_pages_by_role(client, w):
    url = reverse("keys_bank_connections")
    form = {"check": "keys-confirmed", "action": "add", "name": "X", "provider": "stripe_fa"}
    for who in ("board", "manager", "owner"):
        _mfa(client, w[who])
        assert client.post(url, form).status_code == 403
        assert client.get(reverse("keys_service", args=["stripe_fa_1"])).status_code == 403
    _mfa(client, w["admin"])
    response = client.post(url, form)
    assert response.status_code == 302 and FeedConnection.objects.filter(name="X").exists()
    assert client.get(reverse("keys_service", args=["stripe_fa_1"])).status_code == 200
    # An entry no connection holds is not offered.
    assert client.get(reverse("keys_service", args=["stripe_fa_3"])).status_code == 404
    # Linking accounts is the board's; owners and the manager never.
    for who, code in (("owner", (403, 404)), ("manager", (403,))):
        client.force_login(w[who])
        assert client.get(reverse("bank_connect")).status_code in code


def test_the_bank_connections_page_lists_each_connection(client, w):
    _link_all(w)
    board = w["board"]
    client.force_login(board)
    session = client.session
    session["account_authentication_methods_user"] = str(board.pk)
    session["account_authentication_methods"] = [
        {"method": "password", "at": timezone.now().timestamp(), "reauthenticated": True}
    ]
    session.save()
    page = client.get(reverse("bank_connect")).content.decode()
    for name in ("SimpleFIN", "Second bank", "Stripe treasury"):
        assert name in page
    assert "Deposit insurance: FDIC pass-through" in page and "··4321" in page
    feed_page = client.get(reverse("bank_feed")).content.decode()
    assert "Stripe treasury" in feed_page
