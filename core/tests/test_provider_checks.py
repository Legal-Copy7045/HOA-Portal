"""D107 automated provider tests: every configured provider is tested with
fakes (no network), results are stored with history, feed the health checks
(alerts and the incident timeline on a change of state), carry no secrets,
and the pages are the sysadmins'."""

import datetime
import socket
from unittest import mock

import pytest
from django.core import mail
from django.core.files.storage import default_storage
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import credential_checks, health, provider_checks
from core.models import Heartbeat, OpsEvent, ProviderCheck
from core.tests.ops_pages import ops_page

pytestmark = pytest.mark.django_db

SECRET = "rk_test_" + "SHOULDNEVERSHOW0123456789"  # nosec B105 - test-only fictional key, split so it never looks real


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Any real connection attempt fails the test (no network, D107)."""

    def refuse(*args, **kwargs):
        raise AssertionError("a provider test tried to reach the network")

    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


@pytest.fixture
def frozen_providers(monkeypatch):
    # Provider is a frozen dataclass: swap the list for mutable copies.
    import dataclasses

    copies = [dataclasses.replace(p) for p in provider_checks.PROVIDERS]
    for c in copies:
        object.__setattr__(c, "configured", c.configured)
    monkeypatch.setattr(provider_checks, "PROVIDERS", copies)
    monkeypatch.setattr(provider_checks, "BY_KEY", {p.key: p for p in copies})
    return copies


def _configure(providers, *keys, run=None):
    for p in providers:
        object.__setattr__(p, "configured", (lambda: True) if p.key in keys else (lambda: False))
        if run and p.key in run:
            object.__setattr__(p, "run", run[p.key])


def test_only_configured_providers_are_tested(frozen_providers):
    _configure(frozen_providers, "storage")
    rows = provider_checks.run_all()
    assert [r.provider for r in rows] == ["storage"]
    assert rows[0].ok, rows[0].words


def test_storage_probe_writes_reads_back_and_deletes_under_the_probe_prefix(frozen_providers):
    _configure(frozen_providers, "storage")
    saved = []
    real_save = default_storage.save

    def spy(name, content, *a, **k):
        saved.append(name)
        return real_save(name, content, *a, **k)

    with mock.patch.object(default_storage, "save", side_effect=spy):
        (row,) = provider_checks.run_all()
    assert row.ok and row.words == "Wrote, read back and deleted a probe file."
    assert saved and all(n.startswith(provider_checks.PROBE_PREFIX) for n in saved)
    assert not any(default_storage.exists(n) for n in saved)


def test_storage_probe_failure_reports_the_step_and_code_only(frozen_providers):
    _configure(frozen_providers, "storage")
    err = OSError("bucket http://internal:8333 secret=abc")
    with mock.patch.object(default_storage, "save", side_effect=err):
        (row,) = provider_checks.run_all()
    assert not row.ok and row.code == "write"
    assert "internal" not in row.words and "secret" not in row.words


def test_mail_uses_the_keys_and_connections_test_without_sending(frozen_providers, settings):
    settings.PROVIDER_CANARY_EMAIL = ""
    _configure(frozen_providers, "mail")
    passed = credential_checks.passed("SMTP2Go (api.smtp2go.com) accepted the key; no email.")
    settings.EMAIL_PROVIDER = "smtp2go"  # the mail check uses the chosen API's test (0.87.0)
    with mock.patch.dict(credential_checks.TESTERS, {"smtp2go": lambda: passed}):
        (row,) = provider_checks.run_all()
    assert row.ok and "accepted the key" in row.words
    assert mail.outbox == []


def test_canary_email_only_when_configured_and_once_a_day(frozen_providers, settings):
    settings.PROVIDER_CANARY_EMAIL = "canary@example.org"
    _configure(frozen_providers, "mail")
    passed = credential_checks.passed("Key accepted.")
    settings.EMAIL_PROVIDER = "smtp2go"  # the mail check uses the chosen API's test (0.87.0)
    with mock.patch.dict(credential_checks.TESTERS, {"smtp2go": lambda: passed}):
        provider_checks.run_all()
        provider_checks.run_all()
    assert len(mail.outbox) == 1
    assert mail.outbox[0].to == ["canary@example.org"]
    assert "Mail check" in mail.outbox[0].subject
    assert Heartbeat.objects.filter(name="provider_canary").exists()


def test_a_failing_test_keeps_its_plain_words_and_never_a_secret(frozen_providers):
    def leaky():
        raise RuntimeError(f"Stripe said no to {SECRET}")

    _configure(frozen_providers, "stripe", run={"stripe": leaky})
    (row,) = provider_checks.run_all()
    assert not row.ok and row.code == "error"
    assert row.words == "The check could not run (RuntimeError)."
    assert SECRET not in row.words


def test_stripe_reports_a_stale_daily_check(frozen_providers):
    from payments.models import StripeReconciliation

    _configure(frozen_providers, "stripe")
    passed = credential_checks.passed("Stripe accepted the key (test mode).")
    StripeReconciliation.objects.create(
        ran_at=timezone.now() - datetime.timedelta(hours=50), ok=True, problems=[]
    )
    with mock.patch.dict(credential_checks.TESTERS, {"stripe": lambda: passed}):
        (row,) = provider_checks.run_all()
    assert not row.ok and row.code == "sync_stale"


def test_clamav_ping_and_clean_probe_scan(frozen_providers, settings, monkeypatch):
    settings.DOCUMENT_SCANNER = "clamd"
    settings.DOCUMENT_CLAMD_ADDRESS = "clamav:3310"
    _configure(frozen_providers, "clamav")

    class FakeSock:
        def __init__(self):
            self.sent = b""

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def sendall(self, data):
            self.sent += data

        def recv(self, n):
            return b"PONG\0" if self.sent.startswith(b"zPING") else b"stream: OK\0"

    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: FakeSock())
    (row,) = provider_checks.run_all()
    assert row.ok, row.words


def test_offsite_bucket_is_listed_never_written(frozen_providers, settings):
    settings.BACKUP_S3_BUCKET = "backups-bucket"
    _configure(frozen_providers, "offsite")
    client = mock.Mock()
    with mock.patch("core.offsite._client", return_value=client):
        (row,) = provider_checks.run_all()
    assert row.ok
    client.list_objects_v2.assert_called_once()
    client.put_object.assert_not_called()
    client.delete_object.assert_not_called()


def test_health_results_feed_the_alert_email_and_timeline(frozen_providers):
    make_member(roles=[Role.SYSADMIN])
    _configure(frozen_providers, "gemini")
    ProviderCheck.objects.create(provider="gemini", ok=False, code="refused", words="Refused.")
    results = [r for r in health.run_checks() if r.key == "provider_gemini"]
    assert results and not results[0].ok
    health.alert(results)
    assert len(mail.outbox) == 1 and "Gemini (provider test)" in mail.outbox[0].body
    assert OpsEvent.objects.filter(key="provider_gemini", state="problem").exists()
    # The same state again: no new email.
    health.alert(results)
    assert len(mail.outbox) == 1
    ProviderCheck.objects.create(provider="gemini", ok=True, code="ok", words="Accepted.")
    health.alert([r for r in health.run_checks() if r.key == "provider_gemini"])
    assert "RECOVERED" in mail.outbox[-1].body
    assert OpsEvent.objects.filter(key="provider_gemini", state="recovered").exists()


def test_stale_results_fail_the_health_check(frozen_providers):
    _configure(frozen_providers, "usps")
    row = ProviderCheck.objects.create(provider="usps", ok=True, code="ok", words="Signed in.")
    later = row.at + datetime.timedelta(hours=provider_checks.STALE_HOURS + 1)
    (result,) = provider_checks.health_results(now=later)
    assert not result.ok and "Not tested for" in result.detail


def test_old_results_are_purged():
    old = ProviderCheck.objects.create(provider="storage", ok=True, words="ok")
    ProviderCheck.objects.filter(pk=old.pk).update(at=timezone.now() - datetime.timedelta(days=91))
    ProviderCheck.objects.create(provider="storage", ok=True, words="ok")
    assert provider_checks.purge() == 1
    assert ProviderCheck.objects.count() == 1


def test_the_simulation_never_runs_the_provider_tests():
    from regression.simulation.tasks import NOT_SIMULATED

    assert "core.tasks.provider_checks" in NOT_SIMULATED


def test_pages_are_the_sysadmins(client):
    sysadmin = make_member(roles=[Role.SYSADMIN])
    ProviderCheck.objects.create(provider="storage", ok=True, words="Wrote, read back.")
    for user in (make_member(board=True), make_member(lots=[LotFactory()])):
        client.force_login(user)
        assert client.get(reverse("provider_checks")).status_code == 403
    client.force_login(sysadmin)
    page = client.get(reverse("provider_checks") + "?provider=storage").content.decode()
    assert "Wrote, read back." in page
    status = ops_page(client, "system_status").content.decode()
    assert 'id="providers"' in status and "Test providers now" in status


def test_test_providers_now_is_queued_audited_and_rate_limited(client):
    sysadmin = make_member(roles=[Role.SYSADMIN])
    client.force_login(sysadmin)
    with mock.patch("core.tasks.provider_checks.defer") as defer:
        client.post(reverse("system_status"), {"action": "provider_checks"})
        client.post(reverse("system_status"), {"action": "provider_checks"})
    assert defer.call_count == 1
    events = AuditEvent.objects.filter(action="system.provider_checks_requested")
    assert [e.metadata["queued"] for e in events.order_by("occurred_at")] == [True, False]


def test_bank_feed_checks_each_connection(frozen_providers, settings, monkeypatch):
    """D148: every bank connection is checked; a stale linked account fails
    with its connection's name, and a Stripe financial account's key is
    tried (GET requests only) and named when refused."""
    from ledger.bankfeeds import connections, stripe_fa
    from ledger.models import BankConnection

    _configure(frozen_providers, "bank_feed")
    settings.SIMPLEFIN_ACCESS_URL = (
        "https://TESTONLYuser:TESTONLYpass@beta-bridge.simplefin.org/simplefin"  # fictional
    )
    from core import credentials

    credentials.forget()
    first = connections.ensure_first_simplefin()
    board = make_member(board=True)
    BankConnection.objects.create(
        provider="simplefin",
        feed=first,
        external_account_id="ACT-x",
        display_name="Operating",
        created_by=board,
        created_at=timezone.now() - datetime.timedelta(days=10),
    )
    (row,) = provider_checks.run_all()
    assert not row.ok and row.code == "sync" and row.words.startswith("SimpleFIN:")
    settings.STRIPE_FA_1_KEY = "rk_" + "test_TESTONLYfictionalread0009"
    credentials.forget()
    fa = connections.add(
        name="Stripe treasury", provider="stripe_fa", actor=make_member(roles=[Role.SYSADMIN])
    )
    calls = []

    def refuse(url, headers):
        calls.append(url)
        return 401, b"", {}

    monkeypatch.setattr(stripe_fa, "transport", refuse)
    outcome = provider_checks.bank_connection_outcome(fa)
    assert not outcome.ok and outcome.code == "access" and "Stripe treasury" in outcome.words
    assert calls and "TESTONLYfictionalread0009" not in outcome.words


# --- The compact history strip (owner request 2026-11-30) ------------------------------------


def _history(n, failed_at=()):
    import datetime as dt

    from django.utils import timezone

    start = timezone.make_aware(dt.datetime(2026, 11, 29, 6, 41))
    for i in range(n):
        ProviderCheck.objects.create(
            provider="storage",
            at=start + dt.timedelta(hours=i),
            ok=i not in failed_at,
            code="ok" if i not in failed_at else "write_failed",
            words="t",
        )


def test_history_summary_words():
    _history(24)
    p = next(p for p in provider_checks.overview() if p["key"] == "storage")
    assert p["summary"]["label"] == "Last 24 tests: 24 passed"
    assert p["summary"]["text"] == "All 24 passed" and p["summary"]["hide_before"] == 12
    ProviderCheck.objects.all().delete()
    _history(24, failed_at=(2, 5))
    p = next(p for p in provider_checks.overview() if p["key"] == "storage")
    assert p["summary"]["label"] == "Last 24 tests: 22 passed, 2 failed"
    assert p["summary"]["text"] == "2 of the last 24 failed — last failure Nov 29"


def test_system_status_draws_one_line_of_marks(client):
    _history(24, failed_at=(23,))
    client.force_login(make_member(roles=[Role.SYSADMIN]))
    page = ops_page(client, "system_status").content.decode()
    strip = page.split('data-testid="history-storage"')[1].split("</div>")[0]
    assert 'role="group" aria-label="Last 24 tests: 23 passed, 1 failed"' in strip
    assert strip.count('class="hs hs-ok') == 23 and strip.count('class="hs hs-fail') == 1
    assert strip.count(" hs-old") == 12  # phones show the newest 12
    assert 'aria-label="Nov 29, 6:41 AM: ok"' in strip and 'title="Nov 29, 6:41 AM: ok"' in strip
    assert ">ok</span>" not in strip and ">fail</span>" not in strip  # marks, no text
    assert "1 of the last 24 failed — last failure Nov 30" in strip
    assert 'href="' + reverse("provider_checks") + '">History</a>' in page


# --- The weather service (catch-up #333, SIR-051) --------------------------------------------


@pytest.fixture
def weather_on(monkeypatch):
    from core import weather

    monkeypatch.setattr(weather, "configured", lambda: True)
    monkeypatch.setattr(weather, "location", lambda: (40.0, -80.0))
    return weather


def _provider(key):
    return provider_checks.BY_KEY[key]


def test_a_refused_weather_key_or_a_used_up_month_shows(weather_on, monkeypatch):
    assert _provider("weather").configured()
    for words in (
        "The weather service refused the key.",
        "The weather service's monthly reads are used up.",
    ):
        monkeypatch.setattr(
            weather_on, "reading", mock.Mock(side_effect=weather_on.WeatherError(words))
        )
        outcome = _provider("weather").run()
        assert not outcome.ok and outcome.words == words
    monkeypatch.setattr(weather_on, "reading", lambda: None)
    assert not _provider("weather").run().ok
    monkeypatch.setattr(weather_on, "reading", lambda: {"current": {}})
    assert _provider("weather").run().ok


def test_the_weather_is_asked_seldom_and_hourly_while_it_fails(weather_on, monkeypatch):
    now = timezone.now()
    due = _provider("weather").due

    def row(ok, hours):
        return ProviderCheck(provider="weather", ok=ok, at=now - datetime.timedelta(hours=hours))

    assert due(None, now) and due(row(True, 6), now) and due(row(False, 1), now)
    assert not due(row(True, 5), now)
    monkeypatch.setattr(weather_on, "location", lambda: None)
    assert not _provider("weather").configured()
