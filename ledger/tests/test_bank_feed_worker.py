"""D-KEYS, owner decision 2026-12-02: every bank connection's secret (each
SimpleFIN Access URL, each Stripe financial account key) is opened by the
background worker alone. Web knows only whether one is set; the board's
Refresh and Sync now queue a worker job whose arguments carry ids only; the
pinned bank login is checked from the change's saved account reference,
never from the secret. Tests run as the worker would and become "web"
inside ``as_web``. Fake bridges answer every request: fictional data only."""

from __future__ import annotations

import datetime
import json
import os
import time
from unittest import mock

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import credentials
from core.credential_checks import TestResult as Result
from core.models import CredentialChange, CredentialReseal, CredentialValue, FeatureSetting
from core.tests.test_keys_split import as_web
from ledger.bankfeeds import connections, feed, jobs, simplefin
from ledger.bankfeeds.models import BankFeedFetch, SimpleFINAccount
from ledger.models import BankTransaction
from ledger.tests.test_bank_connections import ACCESS, STRIPE_KEY, TwoBridges

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _rules_before_0870(monkeypatch):
    """These tests walk the two-person path (the rows pinned below); the
    owner's starting values (D181 addendum) are tested in
    core/tests/test_approval_rules_start.py."""
    from core.tests.approval_before import before_0870

    before_0870(monkeypatch, "keys.bank_connection", "keys.pin_move")


PIN = "beta-bridge.simplefin.org#TESTONLYloginref"


@pytest.fixture
def bridges(monkeypatch):
    fake = TwoBridges()
    monkeypatch.setattr(simplefin, "transport", fake)
    return fake


@pytest.fixture
def people():
    FeatureSetting.objects.create(key="bank_feeds", enabled=True)
    return {
        "admin": make_member(roles=[Role.SYSADMIN]),
        "board": make_member(board=True),
        "manager": make_member(roles=[Role.MANAGER]),
        "owner": make_member(lots=[LotFactory()]),
    }


def _plant(service: str, value: str, *, account_ref: str = PIN, web_copy: bool = False):
    """A key in effect on Keys and connections, as an approved save leaves
    it. ``web_copy``: also plant a copy under the web key (an attacker's)."""
    name = credentials.bank_feed_secret_name(service) or "UBUNTU_PRO_TOKEN"
    change = CredentialChange.objects.create(
        service=service, kind="set", approvals_needed=0, wait_hours=0, account_ref=account_ref
    )
    row = credentials._store_value(change, name, value, last4=value[-4:])
    if web_copy:
        # As a value saved before 2026-12-02 has it (bank keys were then
        # web-readable), or as an attacker would plant it: sealing one now
        # is refused.
        with pytest.raises(credentials.CredentialError):
            credentials.seal_web(value, name, change.pk)
        nonce = os.urandom(credentials.NONCE_BYTES)
        planted = (
            credentials.WEB_FORMAT
            + nonce
            + AESGCM(credentials._web_key()).encrypt(
                nonce, value.encode(), credentials._aad(name, change.pk)
            )
        )
        CredentialReseal.objects.create(
            value=row, key_id=credentials.web_key_id(), ciphertext=planted
        )
    credentials.forget()
    return row


def _board(client, user):
    client.force_login(user)
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
    ]
    session.save()


# --- Web cannot open a bank key ------------------------------------------------------------


def test_every_bank_key_and_the_ubuntu_pro_token_are_worker_only():
    names = {name for _p, name in credentials.BANK_FEED_CREDENTIALS.values()}
    assert "SIMPLEFIN_ACCESS_URL" in names and "STRIPE_FA_1_KEY" in names
    assert "SIMPLEFIN_5_ACCESS_URL" in names and "STRIPE_FA_3_KEY" in names
    assert names <= credentials.WORKER_ONLY
    assert "UBUNTU_PRO_TOKEN" in credentials.WORKER_ONLY
    assert not any(credentials.web_readable(n) for n in names | {"UBUNTU_PRO_TOKEN"})


def test_web_cannot_open_a_bank_key_even_with_a_planted_web_copy(people, settings):
    rows = [
        _plant("simplefin", ACCESS["a"]),
        _plant("simplefin_2", ACCESS["b"], web_copy=True),
        _plant("stripe_fa_1", STRIPE_KEY, account_ref="acct_TESTONLY", web_copy=True),
    ]
    # Saving never made a web copy of them; only the planted ones exist.
    assert CredentialReseal.objects.filter(value=rows[0]).count() == 0
    with as_web(settings):
        for row in rows:
            assert credentials.get(row.name) == "" and credentials.is_set(row.name)
            with pytest.raises(credentials.Unreadable):
                credentials.open_value(CredentialValue.objects.get(pk=row.pk))
        assert credentials.overview(credentials.BY_KEY["simplefin_2"])["rows"][0]["worker_only"]
    # The worker opens each one.
    assert credentials.get("SIMPLEFIN_2_ACCESS_URL") == ACCESS["b"]
    assert credentials.get("STRIPE_FA_1_KEY") == STRIPE_KEY


def test_web_sees_a_connection_set_up_without_opening_its_key(people, settings):
    conn = connections.add(name="Second bank", provider="simplefin", actor=people["admin"])
    with as_web(settings):
        assert not connections.configured(conn)
    _plant(conn.credential, ACCESS["b"])
    with as_web(settings):
        assert connections.secret(conn) == ""
        assert connections.configured(conn) and feed.configured()


def test_the_servers_own_access_url_is_the_workers_alone(people, settings):
    """The .env fallback goes to the worker; web is told only that it is set."""
    settings.SIMPLEFIN_ACCESS_URL = ""
    settings.SIMPLEFIN_ACCESS_URL_SET = True
    credentials.forget()
    assert credentials.is_set("SIMPLEFIN_ACCESS_URL")
    assert credentials.source("SIMPLEFIN_ACCESS_URL") == "server"
    first = connections.ensure_first_simplefin()
    with as_web(settings):
        assert first is not None and connections.configured(first)


def test_compose_gives_the_servers_access_url_to_the_worker_only():
    from pathlib import Path

    compose = Path("docker-compose.yml").read_text()
    shared = compose.split("x-logging", 1)[0]
    assert "  SIMPLEFIN_ACCESS_URL: " not in shared
    assert "SIMPLEFIN_ACCESS_URL_SET: ${SIMPLEFIN_ACCESS_URL:+true}" in shared
    web = compose.split("\n  web:\n", 1)[1].split("\n  worker:\n", 1)[0]
    worker = compose.split("\n  worker:\n", 1)[1].split("\nvolumes:", 1)[0]
    assert "SIMPLEFIN_ACCESS_URL:" not in web
    assert "SIMPLEFIN_ACCESS_URL: ${SIMPLEFIN_ACCESS_URL:-}" in worker


# --- The pin is checked from web without the secret ----------------------------------------


def test_the_pinned_bank_login_is_checked_in_web_without_the_secret(people, settings):
    admin = people["admin"]
    _plant("simplefin_2", ACCESS["a"])
    other = Result(True, "ok", "Fake bridge answered.", "beta-bridge.simplefin.org#OTHER")
    same = Result(True, "ok", "Fake bridge answered.", PIN)
    with as_web(settings):
        assert credentials.pin("simplefin_2") == PIN
        with pytest.raises(credentials.CredentialError, match="different simplefin bank login"):
            credentials.save(
                admin, "simplefin_2", {"SIMPLEFIN_2_ACCESS_URL": ACCESS["b"]}, test=other
            )
        change = credentials.save(
            admin, "simplefin_2", {"SIMPLEFIN_2_ACCESS_URL": ACCESS["b"]}, test=same
        )
    assert change.account_ref == PIN and change.approvals_needed >= 1  # the rules stand
    saved = CredentialValue.objects.get(change=change, name="SIMPLEFIN_2_ACCESS_URL")
    assert not saved.reseals.exists()  # sealed for the worker alone
    assert ACCESS["b"].encode() not in bytes(saved.ciphertext)


def test_removal_falling_back_to_a_server_key_web_cannot_open_is_refused(people, settings):
    _plant("simplefin", ACCESS["a"])
    settings.SIMPLEFIN_ACCESS_URL = ""
    settings.SIMPLEFIN_ACCESS_URL_SET = True
    with (
        as_web(settings),
        pytest.raises(credentials.CredentialError, match="only the background worker"),
    ):
        credentials.clear(people["admin"], "simplefin")
    refused = AuditEvent.objects.get(action="system.credential_refused")
    assert refused.metadata["reason"] == "server_worker_only"
    assert not CredentialChange.objects.filter(kind="clear").exists()


# --- Refresh and Sync run in the worker ------------------------------------------------------


def _queued(client, url, data, capture):
    with mock.patch("ledger.tasks.bank_feed_run.defer") as defer, capture(execute=True):
        response = client.post(url, data, follow=True)
    return response, defer


def test_refresh_and_sync_are_queued_and_the_worker_does_them(
    client, people, settings, bridges, django_capture_on_commit_callbacks
):
    board = people["board"]
    conn = connections.add(name="Second bank", provider="simplefin", actor=people["admin"])
    _plant(conn.credential, ACCESS["b"])
    _board(client, board)
    with as_web(settings):
        page, defer = _queued(
            client,
            reverse("bank_connect"),
            {"action": "refresh", "feed": conn.pk},
            django_capture_on_commit_callbacks,
        )
        text = page.content.decode()
        assert "in the background" in text and "Reading the account list…" in text
    kwargs = defer.call_args.kwargs
    assert kwargs == {
        "action": "refresh",
        "actor_id": board.pk,
        "feed_id": conn.pk,
        "connection_id": None,
    }
    assert "TESTONLY" not in json.dumps(kwargs)
    assert not bridges.calls and not BankFeedFetch.objects.exists()  # nothing asked in web
    # The worker reads the list (it opens the key).
    assert jobs.run(**kwargs)
    assert len(bridges.calls) == 1
    sf = SimpleFINAccount.objects.get(external_id="ACT-b-reserve")
    with as_web(settings):
        text = client.get(reverse("bank_connect")).content.decode()
        assert "Account list read" in text and "lists 1 account(s)" in text
        assert ACCESS["b"] not in text
    account = feed.map_account(sf, actor=board)
    with as_web(settings):
        page, defer = _queued(
            client,
            reverse("bank_sync", args=[account.pk]),
            {},
            django_capture_on_commit_callbacks,
        )
        assert "Syncing…" in page.content.decode()
    kwargs = defer.call_args.kwargs
    assert kwargs["action"] == "sync" and kwargs["connection_id"] == account.pk
    assert not BankTransaction.objects.filter(connection=account).exists()
    assert jobs.run(**kwargs)
    assert BankTransaction.objects.filter(connection=account).count() == 1
    with as_web(settings):
        text = client.get(reverse("bank_feed")).content.decode()
        assert "Sync" in text and "1 new line(s)" in text
    asked = AuditEvent.objects.filter(action="bank_feed.sync_requested")
    assert asked.count() == 2
    assert {k for e in asked for k in e.metadata} <= {"feed_id", "action", "connection_id"}
    dumped = json.dumps([e.metadata for e in AuditEvent.objects.all()])
    assert "TESTONLY" not in dumped
    assert AuditEvent.objects.filter(action="bank_feed.synced").exists()


def test_a_second_click_while_waiting_queues_nothing_more(
    client, people, settings, django_capture_on_commit_callbacks
):
    conn = connections.add(name="Second bank", provider="simplefin", actor=people["admin"])
    _plant(conn.credential, ACCESS["b"])
    _board(client, people["board"])
    with as_web(settings):
        _queued(
            client,
            reverse("bank_connect"),
            {"action": "refresh", "feed": conn.pk},
            django_capture_on_commit_callbacks,
        )
        _page, defer = _queued(
            client,
            reverse("bank_connect"),
            {"action": "refresh", "feed": conn.pk},
            django_capture_on_commit_callbacks,
        )
    assert not defer.called
    assert AuditEvent.objects.filter(action="bank_feed.sync_requested").count() == 1


def test_nothing_is_queued_for_a_connection_without_a_key_or_by_an_owner(
    client, people, settings, django_capture_on_commit_callbacks
):
    conn = connections.add(name="Second bank", provider="simplefin", actor=people["admin"])
    _board(client, people["board"])
    with as_web(settings):
        page, defer = _queued(
            client,
            reverse("bank_connect"),
            {"action": "refresh", "feed": conn.pk},
            django_capture_on_commit_callbacks,
        )
    assert not defer.called and "not set up" in page.content.decode().lower()
    _plant(conn.credential, ACCESS["b"])
    client.force_login(people["owner"])
    with as_web(settings), mock.patch("ledger.tasks.bank_feed_run.defer") as defer:
        status = client.post(reverse("bank_connect"), {"action": "refresh", "feed": conn.pk})
        assert status.status_code in (403, 404)
    assert not defer.called


def test_the_worker_checks_the_askers_right_again(people, bridges):
    conn = connections.add(name="Second bank", provider="simplefin", actor=people["admin"])
    _plant(conn.credential, ACCESS["b"])
    assert not jobs.run("refresh", people["owner"].pk, conn.pk)
    assert not bridges.calls
    shown = jobs.shown(conn)
    assert not shown["waiting"] and not shown["ok"] and "no longer have the right" in shown["words"]


def test_a_job_the_worker_never_ran_shows_as_stale(people, settings):
    conn = connections.add(name="Second bank", provider="simplefin", actor=people["admin"])
    _plant(conn.credential, ACCESS["b"])
    jobs.ask("refresh", actor=people["board"], source=conn)
    assert jobs.shown(conn)["waiting"] and not jobs.shown(conn)["stale"]
    held = cache.get(jobs._key(conn.pk, "refresh"))
    held["at"] = timezone.now() - datetime.timedelta(minutes=jobs.STALE_MINUTES + 1)
    cache.set(jobs._key(conn.pk, "refresh"), held, 600)
    assert jobs.shown(conn)["stale"]
