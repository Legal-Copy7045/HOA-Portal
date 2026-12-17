"""The outside heartbeat (0.119.0, owner 2026-12-16): the background worker pings
the URL saved on Keys and connections every 5 minutes so a monitor (Checkly)
alerts when the pings stop. A ping never fails or slows the job, the URL is
never logged or shown, and only the worker holds it (D-KEYS)."""

from __future__ import annotations

import datetime
import logging
import time
import urllib.error

import pytest
from django.urls import reverse
from django.utils import timezone

from community.models import Role
from community.tests.factories import make_member
from core import credential_checks, credentials, heartbeat_ping
from core.models import Heartbeat

pytestmark = pytest.mark.django_db

URL = "https://ping.example.org/heartbeat-test-value"


class _Response:
    def __init__(self, status):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _opener(monkeypatch, *, status=200, error=None, seen=None):
    class Opener:
        def open(self, request, timeout):
            if seen is not None:
                seen.append((request.full_url, timeout, request.get_header("User-agent")))
            if error:
                raise error
            return _Response(status)

    monkeypatch.setattr(heartbeat_ping.urllib.request, "build_opener", lambda *a: Opener())
    monkeypatch.setattr(credential_checks, "host_problem", lambda host: "")
    monkeypatch.setattr(credential_checks, "resolve", lambda host: ["93.184.216.34"])


def _saved(monkeypatch, url=URL):
    real = credentials.get
    monkeypatch.setattr(
        credentials, "get", lambda name: url if name == "HEARTBEAT_URL" else real(name)
    )


def test_nothing_is_pinged_until_a_url_is_saved(monkeypatch):
    seen = []
    _opener(monkeypatch, seen=seen)
    assert heartbeat_ping.ping() is None
    assert seen == [] and not Heartbeat.objects.filter(name__startswith="outside_ping").exists()


def test_a_good_ping_is_recorded_with_a_short_timeout_and_the_portals_name(monkeypatch):
    seen = []
    _opener(monkeypatch, seen=seen)
    _saved(monkeypatch)
    assert heartbeat_ping.ping() is True
    ((url, timeout, agent),) = seen
    assert url == URL and timeout <= 5 and agent.startswith("OakCreekHOAPortal")
    assert Heartbeat.objects.filter(name=heartbeat_ping.OK).exists()


@pytest.mark.parametrize(
    "error",
    [urllib.error.URLError("down"), TimeoutError(), OSError("reset")],
    ids=["url-error", "timeout", "os-error"],
)
def test_a_failed_ping_never_fails_the_job_and_never_logs_the_url(monkeypatch, caplog, error):
    _opener(monkeypatch, error=error)
    _saved(monkeypatch)
    with caplog.at_level(logging.DEBUG):
        assert heartbeat_ping.ping() is False
    assert Heartbeat.objects.filter(name=heartbeat_ping.FAILED).exists()
    assert "TESTONLY" not in caplog.text and "ping.example.org" not in caplog.text


def test_the_worker_heartbeat_pings(monkeypatch):
    from core import tasks

    calls = []
    monkeypatch.setattr(heartbeat_ping, "ping", lambda: calls.append(1))
    tasks.worker_heartbeat.func(timestamp=int(time.time()))
    assert calls == [1]


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        ("https://ping.checklyhq.com/0b1c2d3e-aaaa-bbbb-cccc-1234567890ab", True),
        ("http://ping.example.org/x", False),
        ("https://user:pw@ping.example.org/x", False),
        ("https://ping.example.org:8443/x", False),
        ("https://127.0.0.1/x", False),
        ("ftp://ping.example.org/x", False),
    ],
    ids=["checkly", "plain-http", "userinfo", "odd-port", "loopback", "ftp"],
)
def test_only_a_public_https_url_is_taken(url, ok, monkeypatch):
    monkeypatch.setattr(
        credential_checks,
        "host_problem",
        lambda host: "is not public" if host == "127.0.0.1" else "",
    )
    assert (heartbeat_ping.url_problem(url) == "") is ok


def test_the_url_is_the_workers_only():
    assert "HEARTBEAT_URL" in credentials.WORKER_ONLY
    assert credentials.FIELDS["HEARTBEAT_URL"].secret
    assert "heartbeat" in credential_checks.TESTERS


def test_status_reads_working_failing_and_late(monkeypatch):
    monkeypatch.setattr(credentials, "is_set", lambda name: True)
    now = timezone.now()
    Heartbeat.objects.create(name=heartbeat_ping.OK, at=now - datetime.timedelta(minutes=2))
    st = heartbeat_ping.status(now)
    assert st["configured"] and not st["failing"] and not st["stale"]
    Heartbeat.objects.create(name=heartbeat_ping.FAILED, at=now - datetime.timedelta(minutes=1))
    assert heartbeat_ping.status(now)["failing"]
    later = now + datetime.timedelta(minutes=30)
    Heartbeat.objects.filter(name=heartbeat_ping.FAILED).delete()
    assert heartbeat_ping.status(later)["stale"]


def test_the_keys_page_shows_the_last_ping_to_a_sysadmin_only(client):
    admin = make_member(roles=[Role.SYSADMIN])
    client.force_login(admin)
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
    ]
    session.save()
    Heartbeat.objects.create(name=heartbeat_ping.OK, at=timezone.now())
    page = client.get(reverse("keys_service", args=["heartbeat"])).content.decode()
    assert 'data-testid="heartbeat-state"' in page
    assert "period to 5 minutes and the grace to 10 minutes" in page
    client.force_login(make_member(board=True))
    assert client.get(reverse("keys_service", args=["heartbeat"])).status_code in (403, 404)


def test_the_host_is_resolved_once_and_an_internal_answer_is_refused(monkeypatch):
    """0.122.0 review EXP-001: the ping's host is resolved once and must lead
    only to public addresses; the connection goes to the checked address."""
    seen = []
    _opener(monkeypatch, seen=seen)
    monkeypatch.setattr(credential_checks, "resolve", lambda host: ["10.0.0.5"])
    ok, words = heartbeat_ping.send(URL)
    assert not ok and "public address" in words and seen == []
    assert "ping.example.org" not in words


def test_the_connection_goes_to_the_checked_address_with_the_host_name_for_tls(monkeypatch):
    connected = []

    def fake_connect(addresses, port, timeout, source_address=None):
        connected.append((tuple(addresses), port))
        raise OSError("stop here")

    monkeypatch.setattr(credential_checks, "_connect_any", fake_connect)
    monkeypatch.setattr(credential_checks, "host_problem", lambda host: "")
    monkeypatch.setattr(credential_checks, "resolve", lambda host: ["93.184.216.34"])
    ok, _words = heartbeat_ping.send(URL)
    assert not ok and connected == [(("93.184.216.34",), 443)]
