"""SimpleFIN Bridge feed (D123): the Setup Token and its single claim, the
Access URL as a write-only secret on Keys and connections (approval, pinned
bridge host), exact cents, the account mapping, the daily sync within the
bridge's limits, dedupe, pending lines, errors on System status, and that the
Access URL never reaches a page, a log or the audit log. A fake bridge
answers every request: no network."""

from __future__ import annotations

import base64
import datetime
import json
import logging
import time
import urllib.parse
from decimal import Decimal
from unittest import mock

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import credential_checks, credentials, health
from core.models import CredentialChange, CredentialValue, FeatureSetting
from core.policy import SYSTEM
from ledger.bankfeeds import feed, jobs, services, simplefin
from ledger.bankfeeds.base import TransactionInfo
from ledger.bankfeeds.models import BankFeedFetch, SimpleFINAccount
from ledger.bankfeeds.simplefin import SimpleFINError
from ledger.models import BankBalance, BankConnection, BankTransaction

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _rules_before_0870(monkeypatch):
    """These tests walk the two-person path (the rows pinned below); the
    owner's starting values (D181 addendum) are tested in
    core/tests/test_approval_rules_start.py."""
    from core.tests.approval_before import before_0870

    before_0870(monkeypatch, "keys.bank_connection", "keys.pin_move")


HOST = "beta-bridge.simplefin.org"
USER, PASSWORD = "TESTONLYuser", "TESTONLYsecretpass"  # fictional
ACCESS = f"https://{USER}:{PASSWORD}@{HOST}/simplefin"
CLAIM = f"https://{HOST}/simplefin/claim/TESTONLYclaimtoken"
TOKEN = base64.b64encode(CLAIM.encode()).decode()


def _epoch(day: datetime.date, hour: int = 12) -> int:
    moment = timezone.make_aware(datetime.datetime.combine(day, datetime.time(hour)))
    return int(moment.timestamp())


class FakeBridge:
    """SimpleFIN Bridge, answering the portal's requests from memory."""

    def __init__(self):
        self.calls: list[tuple[str, str, dict]] = []
        self.claimed = False
        self.status = 200
        self.errors: list[str] = []
        today = timezone.localdate()
        self.accounts = [
            {
                "id": "ACT-operating",
                "name": "Example Checking (0101)",
                "currency": "USD",
                "balance": "25000.00",
                "balance-date": _epoch(today),
                "org": {"name": "Example Community Bank (fictional)", "domain": "example.org"},
                "transactions": [
                    {
                        "id": "TX-1",
                        "posted": _epoch(today - datetime.timedelta(days=2)),
                        "amount": "450.00",
                        "description": "DEPOSIT",
                        "payee": "",
                        "memo": "",
                    },
                    {
                        "id": "TX-2",
                        "posted": _epoch(today - datetime.timedelta(days=1)),
                        "amount": Decimal("-12.34"),
                        "description": "SERVICE CHARGE",
                    },
                    {
                        "id": "TX-P",
                        "posted": 0,
                        "pending": True,
                        "amount": "-99.00",
                        "description": "PENDING CARD",
                    },
                    {"id": "TX-BAD", "posted": _epoch(today), "amount": "1.005"},
                ],
            },
            {
                "id": "ACT-reserve",
                "name": "Example Savings x0202",
                "currency": "USD",
                "balance": "40000.00",
                "balance-date": _epoch(today),
                "transactions": [],
            },
        ]

    def __call__(self, method, url, headers, data):
        self.calls.append((method, url, dict(headers)))
        parts = urllib.parse.urlsplit(url)
        if method == "POST" and "/claim/" in parts.path:
            if self.claimed:
                return 403, b""
            self.claimed = True
            return 200, ACCESS.encode()
        if self.status != 200:
            return self.status, b""
        expected = "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
        if headers.get("Authorization") != expected:
            return 403, b""
        query = urllib.parse.parse_qs(parts.query)
        rows = self.accounts
        if "account" in query:
            rows = [a for a in rows if a["id"] in query["account"]]
        if "balances-only" in query:
            rows = [{k: v for k, v in a.items() if k != "transactions"} for a in rows]
        body = {"errors": self.errors, "accounts": rows}
        return 200, json.dumps(body, default=str).encode()


@pytest.fixture
def bridge(monkeypatch):
    fake = FakeBridge()
    monkeypatch.setattr(simplefin, "transport", fake)
    return fake


@pytest.fixture
def w(settings, bridge):
    settings.SIMPLEFIN_ACCESS_URL = ACCESS  # the server fallback, so no approval is needed here
    FeatureSetting.objects.create(key="bank_feeds", enabled=True)
    credentials.forget()
    return {
        "board": make_member(board=True),
        "board2": make_member(board=True),
        "manager": make_member(roles=[Role.MANAGER]),
        "owner": make_member(lots=[LotFactory()]),
        "admin": make_member(roles=[Role.SYSADMIN]),
    }


def _reauth(client, user):
    client.force_login(user)
    session = client.session
    session["account_authentication_methods_user"] = str(user.pk)
    session["account_authentication_methods"] = [
        {"method": "password", "at": timezone.now().timestamp(), "reauthenticated": True}
    ]
    session.save()


def _mapped(w):
    feed.refresh_accounts(actor=w["board"])
    op = SimpleFINAccount.objects.get(external_id="ACT-operating")
    return feed.map_account(op, display_name="Operating checking", actor=w["board"])


# --- The protocol --------------------------------------------------------------------------


def test_setup_token_decodes_to_a_claim_url_on_the_bridge_only():
    assert simplefin.decode_setup_token(TOKEN) == CLAIM
    assert simplefin.decode_setup_token(TOKEN.rstrip("=") + "\n") == CLAIM  # padding, spaces
    for bad in ("", "not base64 !!", base64.b64encode(b"\xff\xfe").decode()):
        with pytest.raises(SimpleFINError, match="not a SimpleFIN Setup Token"):
            simplefin.decode_setup_token(bad)
    for url in (
        "https://evil.example.com/simplefin/claim/x",
        "http://beta-bridge.simplefin.org/simplefin/claim/x",
        "https://beta-bridge.simplefin.org:8443/simplefin/claim/x",
    ):
        with pytest.raises(SimpleFINError):
            simplefin.decode_setup_token(base64.b64encode(url.encode()).decode())


def test_access_url_is_checked_and_never_shown():
    access = simplefin.parse_access_url(ACCESS)
    assert access.host == HOST and access.base == f"https://{HOST}/simplefin"
    assert PASSWORD not in repr(access) and USER not in repr(access)
    for bad in (
        f"https://{HOST}/simplefin",  # no credentials
        "https://u:p@evil.example.com/simplefin",
        f"http://u:p@{HOST}/simplefin",
        f"https://u:p@{HOST}/simplefin?x=1",
    ):
        with pytest.raises(SimpleFINError):
            simplefin.parse_access_url(bad)


def test_claim_posts_once_and_returns_the_access_url(bridge):
    assert simplefin.claim(TOKEN) == ACCESS
    method, url, headers = bridge.calls[0]
    assert method == "POST" and url == CLAIM and "Authorization" not in headers
    with pytest.raises(SimpleFINError, match="already used"):
        simplefin.claim(TOKEN)


def test_claim_refuses_an_access_url_for_another_host(monkeypatch):
    monkeypatch.setattr(
        simplefin, "transport", lambda *a: (200, b"https://u:p@bridge.simplefin.org/simplefin")
    )
    with pytest.raises(SimpleFINError, match="SimpleFIN Bridge host"):
        simplefin.claim(TOKEN)


@pytest.mark.parametrize(
    ("raw", "cents"),
    [
        ("-33293.43", -3329343),
        ("100", 10000),
        ("1.50000", 150),
        ("0.1", 10),
        ("-0.01", -1),
        ("+7.00", 700),
        ("999999999.99", 99999999999),
        (Decimal("12.34"), 1234),
        (Decimal("-1E+2"), -10000),
        (42, 4200),
        (" 3.20 ", 320),
    ],
)
def test_amounts_are_exact_cents(raw, cents):
    assert simplefin.to_cents_exact(raw) == cents


@pytest.mark.parametrize(
    "raw", ["1.005", "0.001", 1.5, True, None, "", "abc", "1e3", "1,234.00", "$5", "10000000000.00"]
)
def test_odd_amounts_are_refused_never_rounded(raw):
    with pytest.raises(SimpleFINError):
        simplefin.to_cents_exact(raw)


def test_json_numbers_are_read_as_decimals_not_floats():
    body = json.dumps(
        {"accounts": [{"id": "A", "name": "X", "balance": 0.1, "transactions": []}]}
    ).replace('"balance": 0.1', '"balance": 1234567.89')
    (account,) = simplefin.parse_accounts(body.encode()).accounts
    assert account.balance_cents == 123456789


def test_fetch_asks_for_at_most_90_days_with_basic_auth(bridge):
    today = timezone.localdate()
    snap = simplefin.fetch(
        ACCESS, start=today - datetime.timedelta(days=400), account_ids=("ACT-operating",)
    )
    _method, url, headers = bridge.calls[-1]
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    span = int(query["end-date"][0]) - int(query["start-date"][0])
    assert span <= 90 * 86400 + 3600 and query["account"] == ["ACT-operating"]
    assert USER not in url and PASSWORD not in url and headers["Authorization"].startswith("Basic")
    (account,) = snap.accounts
    assert [x.bank_id for x in account.lines] == ["sfin:TX-1", "sfin:TX-2"]
    assert [x.amount_cents for x in account.lines] == [45000, -1234]
    assert account.pending == 1 and account.skipped == 1
    assert account.last_four == "0101" and account.org_name.startswith("Example Community")


def test_only_the_bridge_hosts_are_called(monkeypatch, settings):
    calls = []
    monkeypatch.setattr(simplefin, "transport", lambda *a: calls.append(a) or (200, b"{}"))
    with pytest.raises(SimpleFINError):
        simplefin.fetch("https://u:p@example.com/simplefin")
    settings.SIMPLEFIN_HOSTS = ["bridge.example.org"]
    with pytest.raises(SimpleFINError):
        simplefin.fetch(ACCESS)
    assert calls == []


def test_errors_are_reported_by_code_and_status_only(monkeypatch, caplog):
    for status, code in ((0, "network"), (403, "auth"), (402, "payment"), (500, "http")):
        monkeypatch.setattr(simplefin, "transport", lambda *a, s=status: (s, b"secret body"))
        with caplog.at_level(logging.WARNING), pytest.raises(SimpleFINError) as exc:
            simplefin.fetch(ACCESS, balances_only=True)
        assert exc.value.code == code
    assert PASSWORD not in caplog.text and "secret body" not in caplog.text
    handler = simplefin._NoRedirect()
    with pytest.raises(Exception, match="redirect refused"):
        handler.redirect_request(
            urllib.request.Request(f"https://{HOST}/simplefin/accounts"),
            None,
            302,
            "",
            {},
            "https://evil.example.com/",
        )


# --- Mapping and syncing -------------------------------------------------------------------


def test_mapping_is_board_only_and_by_name_and_last_four(w):
    with pytest.raises(Exception, match=r"bank_feed\.connect"):
        feed.refresh_accounts(actor=w["manager"])
    feed.refresh_accounts(actor=w["board"])
    labels = sorted(a.label for a in feed.simplefin_accounts())
    assert labels[0].startswith("Example Checking (0101) ··0101")
    op = SimpleFINAccount.objects.get(external_id="ACT-operating")
    with pytest.raises(Exception, match=r"bank_feed\.connect"):
        feed.map_account(op, actor=w["manager"])
    existing = services.add_file_account(
        display_name="Operating", last_four_digits="9999", actor=w["board"]
    )
    with pytest.raises(services.BankFeedError, match="ends 0101"):
        feed.map_account(op, connection=existing, actor=w["board"])
    conn = feed.map_account(op, actor=w["board"])
    assert conn.provider == "simplefin" and conn.account_last_four == "0101"
    with pytest.raises(services.BankFeedError, match="already feeds"):
        feed.map_account(op, actor=w["board"])


def test_sync_stores_posted_lines_once_with_balances_and_counts(w, bridge):
    conn = _mapped(w)
    result = services.sync(actor=w["manager"])
    assert result["new"] == 2 and result["pending"] == 1 and result["skipped"] == 1
    lines = list(BankTransaction.objects.filter(connection=conn).order_by("posted_on"))
    assert [(x.bank_id, x.amount_cents, x.source) for x in lines] == [
        ("sfin:TX-1", 45000, "simplefin"),
        ("sfin:TX-2", -1234, "simplefin"),
    ]
    balance = BankBalance.objects.get(connection=conn)
    assert balance.balance_cents == 2500000 and balance.source == "simplefin"
    assert services.sync(actor=SYSTEM)["new"] == 0  # dedupe by SimpleFIN's id
    assert BankTransaction.objects.filter(connection=conn).count() == 2
    # Only the mapped account was asked for.
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(bridge.calls[-1][1]).query)
    assert query["account"] == ["ACT-operating"]


def test_a_feed_line_already_imported_from_a_file_is_not_stored_twice(w):
    conn = _mapped(w)
    day = timezone.localdate() - datetime.timedelta(days=2)
    services.store_lines(
        conn,
        [TransactionInfo("csv:x", day, 45000, "Deposit at branch")],
        source="csv",
        actor=w["board"],
    )
    result = services.sync(actor=w["board"])
    assert result["new"] == 1 and result["seen"] == 1
    assert BankTransaction.objects.filter(connection=conn, amount_cents=45000).count() == 1


def test_the_bridge_is_asked_only_a_few_times_a_day(w):
    _mapped(w)  # one request (the account list)
    services.sync(actor=w["board"])
    services.sync(actor=w["board"])
    services.sync(actor=w["board"])
    assert feed.requests_left() == 0
    with pytest.raises(SimpleFINError, match="Too many requests"):
        services.sync(actor=w["board"])
    assert feed.requests_today() == feed.REQUESTS_PER_DAY


def test_daily_task_skips_after_a_recent_sync_and_with_the_feature_off(w, bridge):
    _mapped(w)
    assert services.sync_all() == 1
    calls = len(bridge.calls)
    assert services.sync_all() == 0 and len(bridge.calls) == calls
    FeatureSetting.objects.filter(key="bank_feeds").update(enabled=False)
    assert services.sync_all() == 0


def test_a_refused_access_marks_reconnect_and_fails_the_health_row(w, bridge):
    conn = _mapped(w)
    services.sync(actor=w["board"])
    with mock_checks():
        assert _health_row().ok
    bridge.status = 403
    with pytest.raises(SimpleFINError):
        services.sync(actor=SYSTEM)
    conn.refresh_from_db()
    assert conn.status == "needs_reauth" and conn.last_error_status == 403
    with mock_checks():
        row = _health_row()
    assert not row.ok and "Setup Token" in row.detail
    failed = AuditEvent.objects.filter(action="bank_feed.sync_failed").get()
    assert failed.metadata == {"connection_id": conn.pk, "status": 403}


def test_bridge_problems_show_on_system_status(w, bridge):
    _mapped(w)
    bridge.errors = ["Connection to Example Community Bank may need attention"]
    services.sync(actor=w["board"])
    with mock_checks():
        row = _health_row()
    assert not row.ok and "Bridge reports a problem" in row.detail
    assert BankFeedFetch.objects.filter(kind="sync").first().bridge_errors == 1


def test_stopping_the_feed_keeps_the_lines_and_files_still_import(w):
    conn = _mapped(w)
    services.sync(actor=w["board"])
    with pytest.raises(Exception, match=r"bank_feed\.connect"):
        services.disconnect(conn, actor=w["manager"])
    services.disconnect(conn, actor=w["board"])
    conn.refresh_from_db()
    assert conn.provider == "file" and conn.status == "active" and not conn.external_account_id
    assert BankTransaction.objects.filter(connection=conn).count() == 2


def test_audit_and_logs_never_carry_the_access_url_or_descriptions(w, caplog):
    with caplog.at_level(logging.DEBUG):
        _mapped(w)
        services.sync(actor=w["board"])
    dumped = json.dumps([e.metadata for e in AuditEvent.objects.all()])
    for secret in (PASSWORD, USER, "DEPOSIT", "SERVICE CHARGE", "Example Checking"):
        assert secret not in dumped
    assert PASSWORD not in caplog.text and USER not in caplog.text


# --- Pages ---------------------------------------------------------------------------------


def test_accounts_page_is_board_only_after_a_fresh_sign_in(
    client, w, django_capture_on_commit_callbacks
):
    for who in ("owner", "manager"):
        client.force_login(w[who])
        assert client.get(reverse("bank_connect")).status_code in (403, 404)
        assert client.post(reverse("bank_connect"), {"action": "refresh"}).status_code in (
            403,
            404,
        )
    client.force_login(w["board"])
    assert client.get(reverse("bank_connect")).status_code == 200  # no re-check (D168)
    # The background worker reads the list (D-KEYS, 2026-12-02).
    with (
        mock.patch("ledger.tasks.bank_feed_run.defer") as defer,
        django_capture_on_commit_callbacks(execute=True),
    ):
        client.post(reverse("bank_connect"), {"action": "refresh"})
    assert jobs.run(**defer.call_args.kwargs)
    sf = SimpleFINAccount.objects.get(external_id="ACT-operating")
    client.post(reverse("bank_connect"), {"action": "map", "sf": sf.pk, "target": "new"})
    conn = BankConnection.objects.get(provider="simplefin")
    page = client.get(reverse("bank_connect")).content.decode()
    assert "Example Checking" in page and f"Feeds <strong>{conn.label}" in page
    assert PASSWORD not in page and USER not in page and HOST not in page
    feed_page = client.get(reverse("bank_feed")).content.decode()
    assert PASSWORD not in feed_page and "requests left today" in feed_page


def test_owner_cannot_reach_any_bank_page(client, w):
    conn = _mapped(w)
    client.force_login(w["owner"])
    assert client.post(reverse("bank_sync", args=[conn.pk])).status_code in (403, 404)
    assert client.post(reverse("bank_disconnect", args=[conn.pk])).status_code in (403, 404)
    assert not BankFeedFetch.objects.filter(kind="sync").exists()


# --- Keys and connections ------------------------------------------------------------------


def _mfa(client, user):
    client.force_login(user)
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
    ]
    session.save()


def _post_token(client, action="save", token=TOKEN):
    return client.post(
        reverse("keys_service", args=["simplefin"]),
        {
            "check": "keys-confirmed",
            "action": action,
            "SIMPLEFIN_ACCESS_URL": token,
            "confirm": "on",
        },
    )


def test_testing_a_token_does_not_claim_it_and_saving_claims_it_once(client, w, bridge, settings):
    settings.SIMPLEFIN_ACCESS_URL = ""
    credentials.forget()
    _mfa(client, w["admin"])
    page = _post_token(client, action="test").content.decode()
    assert "claimed only when you save" in page and not bridge.claimed
    assert TOKEN not in page and CLAIM not in page
    _post_token(client)
    assert bridge.claimed
    change = CredentialChange.objects.get(service="simplefin")
    assert change.approvals_needed == 1 and change.account_ref.startswith(f"{HOST}#")
    assert change.account_ref == simplefin.login_ref(
        HOST, simplefin.fetch(ACCESS, balances_only=True).accounts
    )
    (value,) = CredentialValue.objects.filter(change=change)
    assert ACCESS.encode() not in bytes(value.ciphertext) and PASSWORD not in value.last4
    assert feed.access_url() == ""  # waits for a board member who did not enter it
    credentials.decide(w["board"], change, "approve")
    assert feed.access_url() == ACCESS
    # A second save of the same token: the bridge refuses it, nothing is saved.
    _mfa(client, w["admin"])
    _post_token(client)
    assert CredentialChange.objects.filter(service="simplefin").count() == 1
    for text in [m.body for m in mail.outbox] + [
        json.dumps(e.metadata) for e in AuditEvent.objects.all()
    ]:
        assert PASSWORD not in text and TOKEN not in text and "TESTONLYclaimtoken" not in text


def test_a_token_for_another_host_is_refused_before_any_request(client, w, bridge, settings):
    settings.SIMPLEFIN_ACCESS_URL = ""
    credentials.forget()
    _mfa(client, w["admin"])
    evil = base64.b64encode(b"https://evil.example.com/simplefin/claim/x").decode()
    _post_token(client, token=evil)
    assert bridge.calls == [] and not CredentialChange.objects.exists()


def test_the_keys_test_of_an_access_url_reads_balances_only(w, bridge):
    result = credential_checks.run("simplefin", {"SIMPLEFIN_ACCESS_URL": ACCESS})
    assert result.ok and result.account_ref.startswith(f"{HOST}#") and "2 account" in result.words
    assert "ending 0101" in result.words
    assert "balances-only=1" in bridge.calls[-1][1]
    assert BankFeedFetch.objects.filter(kind="test", ok=True).exists()


# --- helpers for the health row --------------------------------------------------------------


class mock_checks:
    def __enter__(self):
        from unittest import mock

        self._patch = mock.patch.object(
            health, "CHECKS", [("bank_feed", "Bank feed", health._bank_feed)]
        )
        self._patch.start()

    def __exit__(self, *exc):
        self._patch.stop()


def _health_row():
    return next((r for r in health.run_checks() if r.key == "bank_feed"), None)


# --- The bank's posting date (BUG-014) -------------------------------------------------------


def _utc(*args) -> int:
    return int(datetime.datetime(*args, tzinfo=datetime.UTC).timestamp())


@pytest.mark.parametrize(
    ("epoch", "day"),
    [
        # Date-only postings (midnight UTC) keep their date: never the evening before.
        (_utc(2026, 3, 1), datetime.date(2026, 3, 1)),
        (_utc(2027, 1, 1), datetime.date(2027, 1, 1)),
        (_utc(2026, 10, 31), datetime.date(2026, 10, 31)),
        # A real moment is the association's local date (America/New_York).
        (_utc(2026, 3, 1, 3, 30), datetime.date(2026, 2, 28)),
        (_utc(2026, 4, 1, 3, 59), datetime.date(2026, 3, 31)),
        (_utc(2026, 4, 1, 4, 0, 1), datetime.date(2026, 4, 1)),
        (_utc(2026, 3, 1, 12), datetime.date(2026, 3, 1)),
        (_utc(2026, 2, 28, 23, 59, 59), datetime.date(2026, 2, 28)),
    ],
)
def test_posted_dates_near_midnight_and_month_end(settings, epoch, day):
    from django.utils import timezone as tz

    settings.TIME_ZONE = "America/New_York"
    tz.activate("America/New_York")
    try:
        assert simplefin._date(epoch) == day
        assert simplefin._date(str(epoch)) == day
    finally:
        tz.deactivate()


def test_a_date_only_posting_on_the_first_stays_in_its_month(settings):
    from django.utils import timezone as tz

    tz.activate("America/New_York")
    try:
        account = simplefin._account(
            {
                "id": "ACT-1",
                "name": "Operating 1234",
                "balance": "10.00",
                "balance-date": _utc(2026, 3, 1),
                "transactions": [{"id": "T1", "posted": _utc(2026, 3, 1), "amount": "40.00"}],
            }
        )
    finally:
        tz.deactivate()
    assert account.balance_on == datetime.date(2026, 3, 1)
    assert [x.posted_on for x in account.lines] == [datetime.date(2026, 3, 1)]


# --- The pin is the bank login (EXP-004) -----------------------------------------------------


def test_the_login_ref_follows_the_accounts_not_the_token(bridge):
    snap = simplefin.fetch(ACCESS, balances_only=True)
    ref = simplefin.login_ref(HOST, snap.accounts)
    assert ref.startswith(f"{HOST}#") and len(ref) <= 64
    assert simplefin.login_ref(HOST, list(reversed(snap.accounts))) == ref  # order-free
    bridge.accounts = bridge.accounts[:1]  # another login: other accounts
    other = simplefin.login_ref(HOST, simplefin.fetch(ACCESS, balances_only=True).accounts)
    assert other != ref
    assert simplefin.login_ref(HOST, []) == ""


def test_an_empty_account_list_cannot_be_pinned(w, bridge):
    bridge.accounts = []
    result = credential_checks.run("simplefin", {"SIMPLEFIN_ACCESS_URL": ACCESS})
    assert not result.ok and result.code == "no_accounts" and result.account_ref == ""


def test_a_claimed_token_whose_accounts_cannot_be_read_is_not_saved(w, bridge):
    bridge.status = 500
    before = credential_checks.passed("read", HOST)
    result = credential_checks.after_prepare("simplefin", {"SIMPLEFIN_ACCESS_URL": ACCESS}, before)
    assert not result.ok and "nothing was saved" in result.words and not result.account_ref
