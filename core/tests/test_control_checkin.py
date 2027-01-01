"""The daily check-in with the provider's control portal (D-CONTROL-CHECKIN, owner 2027-01-01).

Numbers go out once a day, and only after a sysadmin saved an address and a key. Nothing comes
back: whatever the control portal answers, or when it doesn't, this portal is the same as before.
All data is fictional."""

from __future__ import annotations

import datetime
import http.client
import io
import json
import logging
import time
import urllib.error

import pytest
from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from community.models import AssistantTally, Lot, Role
from community.tests.factories import make_member
from core import control_checkin, credential_checks, credentials
from core.models import AIUsage, Heartbeat

pytestmark = pytest.mark.django_db

URL = "https://control.example.org"
KEY = "hoac_" + "TESTONLY" * 5 + "abc"
NOON = datetime.datetime(2027, 1, 20, 12, tzinfo=datetime.UTC)


class _Response:
    def __init__(self, status):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, *args):
        raise AssertionError("the control portal's answer is never read")

    read1 = readline = read


@pytest.fixture
def control(monkeypatch):
    """A stand-in control portal: what it was sent, and what it answers."""

    class Control:
        status, error = 200, None

    fake = Control()
    fake.sent = []

    class Opener:
        def open(self, request, timeout):
            fake.sent.append((request, timeout))
            if fake.error:
                raise fake.error
            if fake.status >= 300:
                raise urllib.error.HTTPError(URL, fake.status, "no", {}, io.BytesIO(b"{}"))
            return _Response(fake.status)

    monkeypatch.setattr(control_checkin.urllib.request, "build_opener", lambda *a: Opener())
    monkeypatch.setattr(credential_checks, "host_problem", lambda host: "")
    monkeypatch.setattr(credential_checks, "resolve", lambda host: ["93.184.216.34"])
    return fake


@pytest.fixture
def saved(settings):
    settings.CONTROL_PORTAL_URL = URL
    settings.CONTROL_PORTAL_KEY = KEY


def _bodies(control):
    return [json.loads(request.data) for request, _timeout in control.sent]


def test_nothing_is_sent_until_both_entries_are_saved(control, settings):
    assert control_checkin.check_in(NOON) == "off"
    settings.CONTROL_PORTAL_URL = URL
    assert control_checkin.check_in(NOON) == "off"
    assert control.sent == [] and not Heartbeat.objects.filter(name__startswith="control").exists()


def test_a_check_in_says_the_version_the_homes_and_counts_and_nothing_else(control, saved):
    make_member(email="casey@example.org")
    assert control_checkin.check_in(NOON) == "sent"
    ((request, timeout),) = control.sent
    assert request.full_url == URL + "/v1/usage" and request.get_method() == "POST"
    assert request.get_header("Authorization") == f"Bearer {KEY}" and timeout <= 10
    (body,) = _bodies(control)
    assert body == {
        "month": "2027-01",
        "version": settings.APP_RELEASE,
        "homes": Lot.objects.unscoped("test").count(),
        "counts": {
            "letters": 0,
            "texts": None,
            "ai_answers": 0,
            "bank_payments": 0,
            "card_payments": 0,
        },
    }
    assert Heartbeat.objects.get(name=control_checkin.OK).at == NOON


def test_only_the_months_answered_questions_count():
    """Questions, not calls to the AI: one question can take two calls."""
    for day, value, count in [
        (datetime.date(2027, 1, 1), "answered", 2),
        (datetime.date(2027, 1, 31), "answered", 3),
        (datetime.date(2027, 1, 31), "mine", 4),
        (datetime.date(2027, 2, 1), "answered", 10),
        (datetime.date(2026, 12, 31), "answered", 20),
        (datetime.date(2027, 1, 5), "not_found", 40),
        (datetime.date(2027, 1, 5), "failed", 80),
    ]:
        AssistantTally.objects.create(day=day, dimension="outcome", value=value, count=count)
    AssistantTally.objects.create(
        day=datetime.date(2027, 1, 5), dimension="topic", value="answered", count=160
    )
    AIUsage.objects.create(at=NOON, feature="assistant", model="m", ok=True)
    assert control_checkin.report(NOON.date())["counts"]["ai_answers"] == 9


def test_letters_are_the_pieces_really_mailed(monkeypatch):
    """Paper mail by piece, DocuPost by what it settled, a certified board letter as two."""
    from comms.models import ProviderMailing, ProviderPieceEvent, ProviderSettlement
    from documents.models import BoardLetterEvent

    asked = {}

    class Rows:
        def __init__(self, name, total=None, orders=()):
            self.name, self.total, self.orders = name, total, orders

        def filter(self, **where):
            asked[self.name] = where
            return self

        def aggregate(self, n):
            return {"n": self.total}

        def count(self):
            return self.total

        def values_list(self, *fields, flat):
            assert fields == ("provider_orders",) and flat
            return self.orders

    monkeypatch.setattr(ProviderMailing, "objects", Rows("mail", 5))
    monkeypatch.setattr(ProviderPieceEvent, "objects", Rows("canceled", 2))
    monkeypatch.setattr(ProviderSettlement, "objects", Rows("settled", 7))
    monkeypatch.setattr(
        BoardLetterEvent, "objects", Rows("board", orders=["letter_1", "letter_2 letter_3", ""])
    )
    assert control_checkin.report(NOON.date())["counts"]["letters"] == (5 - 2) + 7 + 4
    assert asked["mail"]["live"] is True and asked["board"]["live"] is True
    start, end = control_checkin._month(NOON.date())
    assert asked["settled"] == {"settled_at__gte": start, "settled_at__lt": end}


def test_the_first_days_of_a_month_send_the_last_one_again(control, saved):
    control_checkin.check_in(datetime.datetime(2027, 1, 3, 9, tzinfo=datetime.UTC))
    assert [b["month"] for b in _bodies(control)] == ["2026-12", "2027-01"]
    control.sent.clear()
    control_checkin.check_in(datetime.datetime(2027, 1, 4, 9, tzinfo=datetime.UTC))
    assert [b["month"] for b in _bodies(control)] == ["2027-01"]


def test_a_closed_month_is_sent_until_it_got_through(control, saved):
    Heartbeat.objects.create(
        name=control_checkin.OK, at=datetime.datetime(2026, 12, 31, 9, tzinfo=datetime.UTC)
    )
    control_checkin.check_in(datetime.datetime(2027, 1, 8, 9, tzinfo=datetime.UTC))
    control_checkin.check_in(datetime.datetime(2027, 1, 9, 9, tzinfo=datetime.UTC))
    assert [b["month"] for b in _bodies(control)] == ["2026-12", "2027-01", "2027-01"]


def test_the_first_closed_month_waits_too_when_nothing_got_through_yet(control, saved):
    from core.models import CredentialChange

    connected = CredentialChange.objects.create(
        service="control_portal",
        requested_at=datetime.datetime(2026, 12, 20, tzinfo=datetime.UTC),
        requested_by=make_member(roles=[Role.SYSADMIN]),
    )
    assert connected.pk
    control_checkin.check_in(datetime.datetime(2027, 1, 4, 9, tzinfo=datetime.UTC))
    assert [b["month"] for b in _bodies(control)] == ["2026-12", "2027-01"]


@pytest.mark.parametrize(
    "error",
    [urllib.error.URLError("down"), TimeoutError(), OSError("reset"), RuntimeError(KEY)],
    ids=["url-error", "timeout", "os-error", "anything-else"],
)
def test_a_control_portal_that_is_down_troubles_nobody(control, saved, error, caplog):
    from core.tasks import control_checkin as task

    control.error = error
    with caplog.at_level(logging.DEBUG):
        assert task(0) == "failed"
    assert Heartbeat.objects.filter(name=control_checkin.FAILED).exists()
    assert KEY not in caplog.text and "control.example.org" not in caplog.text


@pytest.mark.parametrize("status", [302, 401, 403, 404, 500, 503])
def test_a_refusal_is_recorded_and_said_without_the_key(control, saved, status):
    control.status = status
    ok, words = control_checkin.send({})
    assert not ok and KEY not in words and "control.example.org" not in words
    assert control_checkin.check_in(NOON) == "failed"


def test_an_answer_changes_nothing_here(control, saved):
    """Whatever it answers, only the time of the check-in is written (its body can't be read:
    the stand-in fails when anybody tries)."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    with CaptureQueriesContext(
        connection,
    ) as seen:
        assert control_checkin.check_in(NOON) == "sent"
    wrote = [q["sql"] for q in seen if q["sql"].startswith(("INSERT", "UPDATE", "DELETE"))]
    assert wrote and all('"core_heartbeat"' in sql for sql in wrote)


def test_an_address_that_leads_inside_is_never_called(control, saved, monkeypatch):
    monkeypatch.setattr(credential_checks, "resolve", lambda host: ["10.0.0.5"])
    assert control_checkin.check_in(NOON) == "failed" and control.sent == []


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("CONTROL_PORTAL_URL", "http://control.example.org"),
        ("CONTROL_PORTAL_URL", "https://user:pw@control.example.org"),
        ("CONTROL_PORTAL_URL", "https://control.example.org/v1/usage"),
        ("CONTROL_PORTAL_URL", "https://control.example.org/?a=1"),
        ("CONTROL_PORTAL_URL", "https://control.example.org/?"),
        ("CONTROL_PORTAL_URL", "https://control.example.org/#"),
        ("CONTROL_PORTAL_KEY", "hoac_short"),
        ("CONTROL_PORTAL_KEY", KEY + "\r\nX-Other: 1"),
    ],
    ids=[
        "plain-http",
        "userinfo",
        "path",
        "query",
        "empty-query",
        "empty-fragment",
        "short-key",
        "header",
    ],
)
def test_a_badly_formed_entry_is_refused(name, value, monkeypatch):
    monkeypatch.setattr(credential_checks, "host_problem", lambda host: "")
    assert credential_checks._d136_problems("control_portal", {name: value}, {})
    good = {"CONTROL_PORTAL_URL": URL, "CONTROL_PORTAL_KEY": KEY}
    assert credential_checks._d136_problems("control_portal", good, good) == []


def test_only_the_worker_opens_the_key_and_a_new_address_needs_it_again():
    assert "CONTROL_PORTAL_KEY" in credentials.WORKER_ONLY
    assert not credentials.web_readable("CONTROL_PORTAL_KEY")
    assert credentials.BY_KEY["control_portal"].endpoint == ("CONTROL_PORTAL_URL",)


def test_the_test_makes_one_real_check_in(control, saved):
    result = credential_checks.TESTERS["control_portal"]()
    assert result.ok and len(control.sent) == 1
    control.status = 401
    refused = credential_checks.TESTERS["control_portal"]()
    assert not refused.ok and "refused the key" in refused.words and KEY not in refused.words


def test_status_reads_working_failing_and_late(saved):
    Heartbeat.objects.create(name=control_checkin.OK, at=NOON)
    now = control_checkin.status(NOON + datetime.timedelta(hours=24))
    assert now["configured"] and not now["failing"] and not now["late"]
    assert control_checkin.status(NOON + datetime.timedelta(hours=50))["late"]
    Heartbeat.objects.create(name=control_checkin.FAILED, at=NOON + datetime.timedelta(hours=24))
    assert control_checkin.status(NOON + datetime.timedelta(hours=50))["failing"]


def test_new_entries_start_with_a_clean_slate(saved):
    """What an earlier address or key did is not shown as the state of the entries in use."""
    from core.models import CredentialChange

    Heartbeat.objects.create(name=control_checkin.FAILED, at=NOON)
    assert control_checkin.status(NOON)["failing"]
    CredentialChange.objects.create(
        service="control_portal",
        kind=CredentialChange.Kind.SET,
        requested_at=NOON + datetime.timedelta(hours=1),
        requested_by=make_member(roles=[Role.SYSADMIN]),
    )
    now = control_checkin.status(NOON + datetime.timedelta(hours=2))
    assert (
        not now["failing"]
        and now["last_failed"] is None
        and now["last_ok"] is None
        and not now["late"]
    )
    assert control_checkin.status(NOON + datetime.timedelta(hours=51))["late"]


def test_several_silent_addresses_share_the_time(monkeypatch):
    import urllib.request

    from core import heartbeat_ping

    waits = []

    def silent(addresses, port, timeout):
        waits.append((len(addresses), timeout))
        raise TimeoutError

    monkeypatch.setattr(credential_checks, "_connect_any", silent)
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), heartbeat_ping._pinned_https(["192.0.2.1"] * 4, total=20)
    )
    with pytest.raises(urllib.error.URLError):
        opener.open("https://control.example.org/", timeout=10)
    assert waits == [(4, 5)]


def test_after_connecting_each_wait_has_its_full_time(monkeypatch):
    """Sharing out the time to connect never shortens the wait for an answer."""
    import ssl
    import urllib.request

    from core import heartbeat_ping

    class Stop(Exception):
        pass

    seen = []

    class Sock:
        def settimeout(self, seconds):
            seen.append(seconds)

    class Context:
        check_hostname, verify_mode = True, ssl.CERT_REQUIRED

        def wrap_socket(self, sock, **kwargs):
            raise Stop

    monkeypatch.setattr(credential_checks, "_connect_any", lambda *a: Sock())
    monkeypatch.setattr(ssl, "create_default_context", lambda *a, **k: Context())
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), heartbeat_ping._pinned_https(["192.0.2.1"] * 8, total=20)
    )
    with pytest.raises(Stop):
        opener.open("https://control.example.org/", timeout=5)
    assert seen == [5]


def test_a_server_that_trickles_its_answer_is_cut_off(monkeypatch):
    """The timeout is for each read: without a limit on the whole call, a server that keeps
    sending a little could hold one of the worker's slots for as long as it likes."""
    import socket
    import ssl
    import threading
    import urllib.request

    from core import heartbeat_ping

    ours, theirs = socket.socketpair()
    stop = threading.Event()

    def trickle():
        while not stop.wait(0.05):
            try:
                theirs.sendall(b"HTTP/1.1 100 Continue\r\n\r\n")
            except OSError:
                return

    class Plain(socket.socket):
        """Our end of the pair, without TLS: only the clock matters here."""

        def do_handshake(self):
            pass

    class Context:
        check_hostname, verify_mode = True, ssl.CERT_REQUIRED

        def wrap_socket(self, sock, **kwargs):
            plain = Plain(fileno=sock.detach())
            plain.settimeout(5)
            return plain

    monkeypatch.setattr(credential_checks, "_connect_any", lambda *a: ours)
    monkeypatch.setattr(ssl, "create_default_context", lambda *a, **k: Context())
    threading.Thread(target=trickle, daemon=True).start()
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), heartbeat_ping._pinned_https(["192.0.2.1"], total=0.5)
    )
    began = time.monotonic()
    try:
        with pytest.raises((OSError, http.client.HTTPException)):
            opener.open("https://control.example.org/", timeout=5)
    finally:
        stop.set()
        theirs.close()
    assert time.monotonic() - began < 4


def test_the_page_says_what_goes_out_to_a_sysadmin_only(client):
    client.force_login(make_member(roles=[Role.SYSADMIN]))
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
    ]
    session.save()
    page = client.get(reverse("keys_service", args=["control_portal"])).content.decode()
    assert 'data-testid="checkin-state"' in page and "Nothing is sent." in page
    assert "no names, addresses, balances or messages" in page
    Heartbeat.objects.create(name=control_checkin.OK, at=timezone.now())
    client.force_login(make_member(board=True))
    assert client.get(reverse("keys_service", args=["control_portal"])).status_code in (403, 404)
