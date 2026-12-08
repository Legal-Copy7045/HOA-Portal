"""Brevo as the email provider (0.87.0): the persona walk.

``email.brevo_key``: only the sysadmin enters Brevo's key on Keys and
connections, tested first (a fake Brevo answers), audited by name, the board
emailed; at the High security level another board member approves it before
it is used. Every other login is refused with nothing changed; nobody signed
in goes to sign-in.

``email.brevo_delivery``: a notice to an owner goes through Brevo; Brevo's
report of a hard bounce marks that owner's address on their own My profile
only (another owner sees nothing of it), a forged report for another message
or recipient changes nothing, and System status shows Brevo and the count
to the sysadmin, never an address. Fictional data only; no network.
"""

from __future__ import annotations

import datetime
import json
import urllib.parse

import pytest
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import matrix
from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db

KEY = "xkeysib-" + "PERSONA0123456789abcdef-notreal"  # nosec B105 - fictional
SENDER = "Oak Creek Persona <portal@oakcreek-persona.example>"


def others(function: str, *allowed: str) -> list[str]:
    return [k for k in matrix.BY_KEY[function].who if k not in allowed]


def _sys(reason="persona brevo"):
    from core.scoping import system_access

    return system_access(reason)


def to_sign_in(response) -> bool:
    return response.status_code == 302 and response["Location"].startswith(reverse("account_login"))


class FakeBrevo:
    """Brevo's v3 API: send, events, account; nothing reaches the network."""

    def __init__(self):
        self.sent: list[dict] = []
        self.events: list[dict] = []
        self.n = 0

    def __call__(self, url, data, headers, timeout, method="POST"):
        assert url.startswith("https://api.brevo.com/v3/") and headers["api-key"] == KEY
        path, _, query = url.split("/v3/", 1)[1].partition("?")
        if path == "smtp/email":
            self.n += 1
            body = json.loads(data)
            self.sent.append(body)
            return 201, json.dumps({"messageId": f"<p{self.n:05d}@relay.example.invalid>"}).encode()
        if path == "smtp/statistics/events":
            params = dict(urllib.parse.parse_qsl(query))
            offset = int(params.get("offset") or 0)
            return 200, json.dumps({"events": self.events[offset:]}).encode()
        if path == "account":
            return 200, b'{"plan": []}'
        return 404, b"{}"


@pytest.fixture
def brevo_api(world, settings, monkeypatch):
    from comms import brevo
    from core import credentials

    settings.BREVO_API_KEY = ""
    credentials.forget()
    fake = FakeBrevo()
    monkeypatch.setattr(brevo, "transport", fake)
    return fake


# --- email.brevo_key -------------------------------------------------------------------------


def _save(client, **extra):
    return client.post(
        reverse("keys_service", args=["brevo"]),
        {
            "check": "keys-confirmed",
            "action": "save",
            "confirm": "on",
            "use_for_sending": "on",
            "BREVO_API_KEY": KEY,
            "DEFAULT_FROM_EMAIL": SENDER,
            **extra,
        },
    )


def _changes():
    from core.models import CredentialChange

    with _sys():
        return list(CredentialChange.objects.filter(service="brevo").order_by("pk"))


@pytest.mark.scenario("email.brevo_key", persona="sysadmin")
def test_brevo_key_the_sysadmin_saves_it_tested_audited_and_a_board_member_approves_at_high(
    world, as_, effects, brevo_api
):
    from core import credentials, security_level

    security_level.set_initial(security_level.HIGH)
    effects.mark()
    response = _save(as_("sysadmin"))
    assert response.status_code == 302, response.content.decode()[-2000:]
    (change,) = _changes()
    assert change.test_ok is True and change.approvals_needed == 1
    assert credentials.change_state(change).state == credentials.PENDING
    assert credentials.get("BREVO_API_KEY") == ""  # not in use until approved
    assert brevo_api.sent == []  # the test sent no email
    saved = effects.audit("system.credential_saved")[-1]
    assert saved.actor_id == world.user("sysadmin").pk and saved.metadata["service"] == "brevo"
    assert KEY not in str(saved.metadata)
    to = {r for m in effects.emails for r in (*m.to, *m.bcc)}
    assert {world[k].email for k in P.BOARD} & to
    assert all(KEY not in m.body + m.subject for m in effects.emails)
    # A board member who did not make it approves; then Brevo sends.
    url = reverse("keys_change", args=[change.pk])
    response = as_("president").post(url, {"check": "keys-confirmed", "decision": "approve"})
    assert response.status_code == 302
    assert credentials.change_state(change).state == credentials.ACTIVE
    assert credentials.get("BREVO_API_KEY") == KEY
    assert credentials.get("EMAIL_PROVIDER") == "brevo"
    decided = effects.audit("system.credential_decided")[-1]
    assert decided.actor_id == world.user("president").pk


@pytest.mark.scenario("email.brevo_key")
@pytest.mark.parametrize("who", others("email.brevo_key", "sysadmin", "anonymous"))
def test_brevo_key_nobody_but_the_sysadmin_enters_it(world, as_, effects, brevo_api, who):
    from core import credentials

    effects.mark()
    assert _save(as_(who)).status_code == 403
    assert as_(who).get(reverse("keys_service", args=["brevo"])).status_code == 403
    assert _changes() == [] and credentials.get("BREVO_API_KEY") == ""
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("email.brevo_key", persona="anonymous")
def test_brevo_key_nobody_signed_in_goes_to_sign_in(world, as_, effects, brevo_api):
    effects.mark()
    assert to_sign_in(_save(as_("anonymous")))
    assert _changes() == []
    assert effects.nothing_changed(), effects.changes()


# --- email.brevo_delivery ---------------------------------------------------------------------


@pytest.fixture
def brevo_sending(brevo_api, settings):
    from comms import bounces
    from comms.models import EmailProviderState
    from core import features
    from core.policy import SYSTEM

    settings.BREVO_API_KEY = KEY
    settings.EMAIL_PROVIDER = "brevo"
    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
    settings.EMAIL_REDIRECT_ALL_TO = ""
    features.set_feature(bounces.FEATURE, True, actor=SYSTEM)
    state = EmailProviderState.get()
    state.brevo_cursor_at = timezone.now() - datetime.timedelta(hours=1)
    state.save()
    return brevo_api


def _notice_to(world, key: str) -> str:
    """A notice emailed to one persona through Brevo; returns Brevo's id."""
    from django.core.mail import send_mail

    from core import email as portal_email

    with portal_email.mail_kind("notice"):
        assert send_mail("Annual meeting notice", "The annual meeting.", None, [world[key].email])
    return f"<p{len(world_sent(world)):05d}@relay.example.invalid>"


def world_sent(world):
    from comms import brevo

    return brevo.transport.sent


def _report(message_id: str, event: str, address: str) -> dict:
    return {
        "messageId": message_id,
        "event": event,
        "email": address,
        "date": (timezone.now() - datetime.timedelta(minutes=1)).isoformat(),
        "reason": "550 5.1.1 unknown user",
    }


def _pull():
    from comms import delivery

    return delivery.pull()


@pytest.mark.scenario("email.brevo_delivery", persona="sole_owner")
def test_brevo_delivery_a_hard_bounce_shows_on_the_owners_own_profile(
    world, as_, effects, brevo_sending
):
    mid = _notice_to(world, "sole_owner")
    assert brevo_sending.sent[-1]["to"] == [{"email": world["sole_owner"].email}]
    brevo_sending.events = [_report(mid, "hardBounces", world["sole_owner"].email)]
    effects.mark()
    result = _pull()
    assert result["state"] == "ok" and result["stored"] == 1 and result["hard"] == 1
    assert effects.audit("comms.delivery_read")[-1].metadata["provider"] == "brevo"
    page = as_("sole_owner").get(reverse("my_profile")).content.decode()
    assert world["sole_owner"].email in page and "Our email to" in page


@pytest.mark.scenario("email.brevo_delivery", persona="two_lots")
def test_brevo_delivery_another_owner_sees_nothing_and_a_forged_report_changes_nothing(
    world, as_, effects, brevo_sending
):
    from comms import bounces

    mid = _notice_to(world, "sole_owner")
    brevo_sending.events = [
        _report("<p99999@relay.example.invalid>", "hardBounces", world["two_lots"].email),
        _report(mid, "hardBounces", world["two_lots"].email),  # not that message's recipient
    ]
    effects.mark()
    result = _pull()
    assert result["skipped"] == 2 and result["stored"] == 0
    page = as_("two_lots").get(reverse("my_profile")).content.decode()
    assert "Our email to" not in page and world["sole_owner"].email not in page
    with _sys():
        from comms.models import EmailBounce

        assert not EmailBounce.objects.exists()
    assert bounces.bouncing(world["two_lots"].person) == []


@pytest.mark.scenario("email.brevo_delivery", persona="sysadmin")
def test_brevo_delivery_system_status_shows_brevo_and_the_count_never_an_address(
    world, as_, effects, brevo_sending
):
    mid = _notice_to(world, "sole_owner")
    brevo_sending.events = [_report(mid, "hardBounces", world["sole_owner"].email)]
    _pull()
    page = as_("sysadmin").get(reverse("system_status")).content.decode()
    card = page.split('id="email"', 1)[1].split("</section>", 1)[0]
    assert "Brevo (HTTP API)" in card and "Bounces in the last 7 days</dt><dd>1" in card
    assert world["sole_owner"].email not in page and KEY not in page
