"""Amazon SES and the email usage counter (0.87.0): the persona walk.

``email.ses_key``: only the sysadmin enters SES's keys on Keys and
connections, tested first (a fake AWS answers GetAccount and the queue),
audited by name, the board emailed; at the High security level another board
member approves before they are used. Every other login is refused with
nothing changed; nobody signed in goes to sign-in.

``email.ses_delivery``: a notice to an owner goes through SES; SES's report of
a hard bounce, read from the SQS queue, marks that owner's address on their
own My profile only (another owner sees nothing of it); a forged report for
another message or recipient changes nothing; System status shows SES, its
sandbox state and the count to the sysadmin, never an address.

``email.usage_limits``: a board member or the sysadmin sets the daily and
monthly limits (audited); everyone else is refused with nothing changed; at
80% the board is emailed once and the sysadmin's dashboard shows the Email
usage check; email still
goes. Fictional data only; no network.
"""

from __future__ import annotations

import datetime
import json

import pytest
from django.urls import reverse
from django.utils import timezone

from core.tests.ops_pages import ops_page
from regression.scenarios import matrix
from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db

REGION = "us-east-1"
KEY_ID = "AKIA" + "PERSONA000000000"  # nosec B105 - fictional
SECRET = "PERSONA" + "p" * 33  # nosec B105 - fictional
QUEUE = f"https://sqs.{REGION}.amazonaws.com/" + "000000000000/persona-reports"
SENDER = "Oak Creek Persona <portal@oakcreek-persona.example>"
VALUES = {
    "SES_REGION": REGION,
    "SES_ACCESS_KEY_ID": KEY_ID,
    "SES_SECRET_ACCESS_KEY": SECRET,
    "SES_CONFIGURATION_SET": "persona-events",
    "SES_QUEUE_URL": QUEUE,
}


def others(function: str, *allowed: str) -> list[str]:
    return [k for k in matrix.BY_KEY[function].who if k not in allowed]


def _sys(reason="persona ses"):
    from core.scoping import system_access

    return system_access(reason)


def to_sign_in(response) -> bool:
    return response.status_code == 302 and response["Location"].startswith(reverse("account_login"))


class FakeAws:
    """SES v2 and SQS's JSON protocol; nothing reaches the network."""

    def __init__(self):
        self.sent: list[dict] = []
        self.queue: list[dict] = []
        self.n = 0

    def __call__(self, method, url, data, headers, timeout):
        if not url.startswith(f"https://email.{REGION}.amazonaws.com/") and not url.startswith(
            f"https://sqs.{REGION}.amazonaws.com/"
        ):
            return 404, {}, b"{}"
        target = headers.get("X-Amz-Target", "")
        if target == "AmazonSQS.ReceiveMessage":
            return 200, {}, json.dumps({"Messages": self.queue[:10]}).encode()
        if target == "AmazonSQS.DeleteMessage":
            handle = json.loads(data)["ReceiptHandle"]
            self.queue = [m for m in self.queue if m["ReceiptHandle"] != handle]
            return 200, {}, b"{}"
        if target == "AmazonSQS.GetQueueAttributes":
            return 200, {}, b'{"Attributes": {"ApproximateNumberOfMessages": "0"}}'
        if url.endswith("/v2/email/account"):
            quota = {"Max24HourSend": 200.0, "SentLast24Hours": 0.0}
            answer = {"ProductionAccessEnabled": False, "SendingEnabled": True, "SendQuota": quota}
            return 200, {}, json.dumps(answer).encode()
        if url.endswith("/v2/email/outbound-emails"):
            self.n += 1
            self.sent.append(json.loads(data))
            return 200, {}, json.dumps({"MessageId": self.mid(self.n)}).encode()
        return 404, {}, b"{}"

    @staticmethod
    def mid(n: int) -> str:
        return f"0100persona{n:06d}-000000"

    def report(self, message_id: str, address: str) -> None:
        event = {
            "eventType": "Bounce",
            "mail": {"messageId": message_id},
            "bounce": {
                "bounceType": "Permanent",
                "timestamp": (timezone.now() - datetime.timedelta(minutes=1)).isoformat(),
                "bouncedRecipients": [{"emailAddress": address, "status": "5.1.1"}],
            },
        }
        body = json.dumps({"Type": "Notification", "Message": json.dumps(event)})
        self.queue.append({"ReceiptHandle": f"r{len(self.queue)}", "Body": body})


@pytest.fixture
def aws(world, settings, monkeypatch):
    from comms import ses
    from core import credential_checks, credentials

    for name in VALUES:
        setattr(settings, name, "")
    credentials.forget()
    fake = FakeAws()
    monkeypatch.setattr(ses, "transport", fake)
    # A save tests the typed values through the real SES check against the fake.
    monkeypatch.setattr(credential_checks, "TESTERS", dict(credential_checks.TESTERS))
    return fake


# --- email.ses_key --------------------------------------------------------------------------


def _save(client, **extra):
    return client.post(
        reverse("keys_service", args=["ses"]),
        {
            "check": "keys-confirmed",
            "action": "save",
            "confirm": "on",
            "use_for_sending": "on",
            **VALUES,
            "DEFAULT_FROM_EMAIL": SENDER,
            **extra,
        },
    )


def _changes():
    from core.models import CredentialChange

    with _sys():
        return list(CredentialChange.objects.filter(service="ses").order_by("pk"))


@pytest.mark.scenario("email.ses_key", persona="sysadmin")
def test_ses_key_the_sysadmin_saves_it_tested_audited_and_a_board_member_approves_at_high(
    world, as_, effects, aws
):
    from core import credentials, security_level

    security_level.set_initial(security_level.HIGH)
    effects.mark()
    response = _save(as_("sysadmin"))
    assert response.status_code == 302, response.content.decode()[-2000:]
    (change,) = _changes()
    assert change.test_ok is True and change.approvals_needed == 1
    assert credentials.change_state(change).state == credentials.PENDING
    assert credentials.get("SES_SECRET_ACCESS_KEY") == ""  # not in use until approved
    assert aws.sent == []  # the test sent no email
    saved = effects.audit("system.credential_saved")[-1]
    assert saved.actor_id == world.user("sysadmin").pk and saved.metadata["service"] == "ses"
    assert SECRET not in str(saved.metadata)
    to = {r for m in effects.emails for r in (*m.to, *m.bcc)}
    assert {world[k].email for k in P.BOARD} & to
    assert all(SECRET not in m.body + m.subject for m in effects.emails)
    url = reverse("keys_change", args=[change.pk])
    response = as_("president").post(url, {"check": "keys-confirmed", "decision": "approve"})
    assert response.status_code == 302
    assert credentials.change_state(change).state == credentials.ACTIVE
    assert credentials.get("SES_SECRET_ACCESS_KEY") == SECRET
    assert credentials.get("EMAIL_PROVIDER") == "ses"
    assert effects.audit("system.credential_decided")[-1].actor_id == world.user("president").pk


@pytest.mark.scenario("email.ses_key")
@pytest.mark.parametrize("who", others("email.ses_key", "sysadmin", "anonymous"))
def test_ses_key_nobody_but_the_sysadmin_enters_it(world, as_, effects, aws, who):
    from core import credentials

    effects.mark()
    assert _save(as_(who)).status_code == 403
    assert as_(who).get(reverse("keys_service", args=["ses"])).status_code == 403
    assert _changes() == [] and credentials.get("SES_SECRET_ACCESS_KEY") == ""
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("email.ses_key", persona="anonymous")
def test_ses_key_nobody_signed_in_goes_to_sign_in(world, as_, effects, aws):
    effects.mark()
    assert to_sign_in(_save(as_("anonymous")))
    assert _changes() == []
    assert effects.nothing_changed(), effects.changes()


# --- email.ses_delivery ---------------------------------------------------------------------


@pytest.fixture
def ses_sending(aws, settings):
    from comms import bounces
    from core import features
    from core.policy import SYSTEM

    for name, value in VALUES.items():
        setattr(settings, name, value)
    settings.EMAIL_PROVIDER = "ses"
    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
    settings.EMAIL_REDIRECT_ALL_TO = ""
    features.set_feature(bounces.FEATURE, True, actor=SYSTEM)
    return aws


def _notice_to(world, aws, key: str) -> str:
    from django.core.mail import send_mail

    from core import email as portal_email

    with portal_email.mail_kind("notice"):
        assert send_mail("Annual meeting notice", "The annual meeting.", None, [world[key].email])
    return FakeAws.mid(aws.n)


def _pull():
    from comms import delivery

    return delivery.pull()


@pytest.mark.scenario("email.ses_delivery", persona="sole_owner")
def test_ses_delivery_a_hard_bounce_shows_on_the_owners_own_profile(
    world, as_, effects, ses_sending
):
    mid = _notice_to(world, ses_sending, "sole_owner")
    assert ses_sending.sent[-1]["Destination"] == {"ToAddresses": [world["sole_owner"].email]}
    ses_sending.report(mid, world["sole_owner"].email)
    effects.mark()
    result = _pull()
    assert result["state"] == "ok" and result["stored"] == 1 and result["hard"] == 1
    assert ses_sending.queue == []  # stored, then deleted
    assert effects.audit("comms.delivery_read")[-1].metadata["provider"] == "ses"
    page = as_("sole_owner").get(reverse("my_profile")).content.decode()
    assert world["sole_owner"].email in page and "Our email to" in page


@pytest.mark.scenario("email.ses_delivery", persona="two_lots")
def test_ses_delivery_another_owner_sees_nothing_and_a_forged_report_changes_nothing(
    world, as_, effects, ses_sending
):
    from comms import bounces
    from comms.models import EmailBounce

    mid = _notice_to(world, ses_sending, "sole_owner")
    ses_sending.report(FakeAws.mid(99999), world["two_lots"].email)  # not the portal's
    ses_sending.report(mid, world["two_lots"].email)  # not that message's recipient
    effects.mark()
    result = _pull()
    assert result["skipped"] == 2 and result["stored"] == 0
    page = as_("two_lots").get(reverse("my_profile")).content.decode()
    assert "Our email to" not in page and world["sole_owner"].email not in page
    with _sys():
        assert not EmailBounce.objects.exists()
    assert bounces.bouncing(world["two_lots"].person) == []


@pytest.mark.scenario("email.ses_delivery", persona="sysadmin")
def test_ses_delivery_system_status_shows_ses_its_sandbox_and_the_count(
    world, as_, effects, ses_sending
):
    mid = _notice_to(world, ses_sending, "sole_owner")
    ses_sending.report(mid, world["sole_owner"].email)
    _pull()
    page = ops_page(as_("sysadmin"), "system_status").content.decode()
    card = page.split('id="email"', 1)[1].split("</details>", 1)[0]
    assert "Amazon SES (HTTP API)" in card and "Sandbox" in card
    assert "Bounces in the last 7 days</dt><dd>1" in card
    assert world["sole_owner"].email not in page and SECRET not in page


# --- email.usage_limits ---------------------------------------------------------------------


def _limits(client, daily="300", monthly="4000"):
    return client.post(reverse("email_limits"), {"daily": daily, "monthly": monthly})


@pytest.mark.scenario("email.usage_limits")
@pytest.mark.parametrize("who", [*P.BOARD, "sysadmin"])
def test_usage_limits_a_board_member_or_the_sysadmin_sets_them_audited(world, as_, effects, who):
    from comms import usage
    from community.rules import rule

    effects.mark()
    assert _limits(as_(who)).status_code == 302
    assert rule(usage.DAILY_RULE) == 300 and rule(usage.MONTHLY_RULE) == 4000
    changed = effects.audit("community.rule_changed")
    assert {e.metadata["key"] for e in changed} == {usage.DAILY_RULE, usage.MONTHLY_RULE}
    assert all(e.actor_id == world.user(who).pk for e in changed)


@pytest.mark.scenario("email.usage_limits")
@pytest.mark.parametrize("who", others("email.usage_limits", *P.BOARD, "sysadmin", "anonymous"))
def test_usage_limits_everyone_else_is_refused(world, as_, effects, who):
    from comms import usage
    from community.rules import rule

    effects.mark()
    assert _limits(as_(who)).status_code in (403, 404)
    assert rule(usage.DAILY_RULE) == 0
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("email.usage_limits", persona="anonymous")
def test_usage_limits_nobody_signed_in_goes_to_sign_in(world, as_, effects):
    from comms import usage
    from community.rules import rule

    effects.mark()
    assert to_sign_in(_limits(as_("anonymous")))
    assert rule(usage.DAILY_RULE) == 0
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("email.usage_limits", persona="sysadmin")
def test_usage_limits_at_80_percent_the_board_is_told_once_and_email_still_goes(
    world, as_, effects, settings
):
    from django.core.mail import send_mail

    from comms import usage
    from comms.models import OutgoingEmail

    settings.EMAIL_PROVIDER = "smtp"
    assert _limits(as_("sysadmin"), daily="10", monthly="0").status_code == 302
    with _sys():
        OutgoingEmail.objects.create(
            ref="persona-usage-1", provider="smtp", mail_kind="notice", recipients=8,
            sent_at=timezone.now(),
        )  # fmt: skip
    effects.mark()
    (notice,) = usage.check()
    assert (notice.period, notice.percent, notice.count, notice.limit) == ("day", 80, 8, 10)
    told = [m for m in effects.emails if "80% of the daily limit" in m.subject]
    assert {world[k].email for k in P.BOARD} <= {a for m in told for a in m.to}
    assert world["sole_owner"].email not in {a for m in told for a in m.to}
    assert usage.check() == []  # once per day
    home = as_("sysadmin").get(reverse("home")).content.decode()
    assert "Email usage" in home  # the sysadmin's dashboard: the failing check
    effects.mark()
    assert send_mail("Still goes", "Body", None, [world["sole_owner"].email]) == 1
    assert effects.emailed("sole_owner")
