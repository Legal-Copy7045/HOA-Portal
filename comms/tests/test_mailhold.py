"""The pre-launch message hold (D173, owner 2026-12-07; comms/mailhold.py).

On the production stage, while the hold is on, only logins holding a board
seat and sysadmins receive email, texts, push and sign-in codes; everything
else is held, counted by channel, kind and area, and never sent; live paper
mail is refused. A board member opens mail to the community; a board member
or a sysadmin switches the hold back on. The transport test at the end
fails if a sending path skips the hold."""

from __future__ import annotations

import ast
import inspect
import logging
import pathlib
from unittest import mock

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.core.mail import EmailMessage
from django.urls import reverse

from audit.models import AuditEvent
from comms import delivery, mailhold, push, sms
from comms.models import HeldMessage, MailHold, OutgoingEmail
from community.models import ContactProfile, Person, Role
from community.tests.factories import LotFactory, make_member
from core import email as core_email
from core.scoping import system_access
from core.tests.ops_pages import ops_page

pytestmark = pytest.mark.django_db
ROOT = pathlib.Path(__file__).resolve().parents[2]


@pytest.fixture
def production(settings):
    """The production stage of the live portal: where the hold applies."""
    settings.DEPLOYMENT_STAGE = "production"
    settings.ENVIRONMENT = "production"
    settings.SEED_DEMO_ALLOWED = False
    settings.EMAIL_REDIRECT_ALL_TO = ""
    # pytest-django swaps in locmem; the portal's own backend sends to it.
    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
    return settings


@pytest.fixture
def people():
    board = make_member(board=True, email="board.one@example.com")
    sysadmin = make_member(roles=[Role.SYSADMIN], email="sys.admin@example.com")
    owner = make_member(lots=[LotFactory()], email="owner.a@example.com")
    manager = make_member(roles=[Role.MANAGER], email="manager.m@example.com")
    return {"board": board, "sysadmin": sysadmin, "owner": owner, "manager": manager}


def _send(*to, kind="notice", about=("arc_decision", 7)):
    with core_email.mail_kind(kind), core_email.mail_about(*about):
        return EmailMessage("Subject", "Body", None, list(to)).send()


def fresh_request(user):
    """A request with a fresh authenticator check (D178: opening mail asks)."""
    import time

    from django.test import RequestFactory

    request = RequestFactory().post("/")
    request.user = user
    request.session = {
        "account_authentication_methods": [{"method": "mfa", "type": "totp", "at": time.time()}]
    }
    return request


def _open(user, **kwargs):
    return mailhold.switch_off(actor=user, request=fresh_request(user), **kwargs)


def _sent_to() -> list[str]:
    return [a for m in mail.outbox for a in m.recipients()]


def _held(**filters) -> int:
    return HeldMessage.objects.filter(**filters).count()


# --- State ---------------------------------------------------------------------------------


def test_the_migration_creates_the_hold_on():
    row = MailHold.objects.get(pk=1)
    assert row.on is True
    assert mailhold.setting_on()


def test_a_missing_row_comes_back_on():
    MailHold.objects.filter(pk=1).delete()
    assert MailHold.get().on is True


def test_off_the_production_stage_the_hold_does_nothing(settings, people):
    settings.DEPLOYMENT_STAGE = "poc"
    assert not mailhold.applies() and not mailhold.active()
    _send("owner.a@example.com")
    assert _sent_to() == ["owner.a@example.com"]
    assert _held() == 0


def test_the_test_box_is_not_held_either(production, people):
    production.ENVIRONMENT = "test"
    production.TEST_EMAIL_INBOX = "inbox@example.com"
    assert not mailhold.applies()


# --- Email: held vs. sent per recipient --------------------------------------------------


def test_board_and_sysadmin_mail_goes_out(production, people):
    assert mailhold.active()
    _send("board.one@example.com")
    _send("sys.admin@example.com", kind="board", about=("other", 1))
    assert sorted(_sent_to()) == ["board.one@example.com", "sys.admin@example.com"]
    assert _held() == 0


def test_an_owner_message_is_held_counted_and_recorded_as_held(production, people):
    assert _send("owner.a@example.com") == 0
    assert mail.outbox == []
    row = HeldMessage.objects.get()
    assert (row.channel, row.kind, row.area) == ("email", "notice", "arc_decision")
    out = OutgoingEmail.objects.unscoped("t").get()
    assert out.provider == mailhold.HELD_PROVIDER and out.about == "arc_decision:7"
    status = delivery.status_for("arc_decision:7")
    assert [s["label"] for s in status] == ["Held (pre-launch)"]
    assert delivery.summary_for("arc_decision:7")["held"] == 1


def test_a_message_to_the_board_and_an_owner_goes_to_the_board_only(production, people):
    EmailMessage(
        "Subject",
        "Body",
        None,
        ["board.one@example.com", "owner.a@example.com"],
        cc=["manager.m@example.com"],
        bcc=["sys.admin@example.com"],
    ).send()
    assert len(mail.outbox) == 1
    assert sorted(mail.outbox[0].recipients()) == ["board.one@example.com", "sys.admin@example.com"]
    assert _held(channel="email") == 2  # the owner and the manager


def test_the_manager_is_held_too(production, people):
    """The manager holds no board seat: held (owner's rule: board and sysadmins)."""
    _send("manager.m@example.com")
    assert mail.outbox == []


def test_sign_in_mail_to_a_board_member_goes_out(production, people):
    with core_email.signin_mail():
        EmailMessage("Your invitation", "Link", None, ["board.one@example.com"]).send()
    assert _sent_to() == ["board.one@example.com"]


def test_the_first_invitation_reaches_a_board_member_without_a_login(production, people):
    """The coordinator's report, 2026-12-22: the first invitation to a seat
    holder with no login yet goes out while sign-ups are closed; an owner's is
    refused, and so is everything else for them."""
    from accounts import services as accounts
    from accounts.tasks import send_invitation
    from community import services as community
    from community.models import SeatType
    from community.tests.factories import PersonFactory, days_ago
    from core.policy import SYSTEM

    seat = PersonFactory(user=None, email="Board.Two@example.com")
    community.record_board_seat(
        person=seat, seat_type=SeatType.OWNER_ELECTED, term_start=days_ago(20), actor=SYSTEM
    )
    owner = PersonFactory(user=None, email="owner.new@example.com")
    community.record_ownership(
        person=owner, lot=LotFactory(), start_date=days_ago(30), actor=SYSTEM
    )
    mail.outbox.clear()
    invitation = accounts.create_invitation(person=seat, actor=people["board"])
    send_invitation(invitation_id=invitation.pk)
    assert [a.lower() for a in _sent_to()] == ["board.two@example.com"]
    # An owner's is refused, so it is never recorded as sent (D-GOLIVE-FIXES).
    with pytest.raises(accounts.SignupsClosed):
        accounts.create_invitation(person=owner, actor=people["board"])
    _send("board.two@example.com")
    assert len(mail.outbox) == 1


def test_a_message_marked_as_the_inbox_test_without_the_check_is_held(production, people):
    """Only ``mark_inbox_tests`` (the in-process mark, the current token)
    lets the inbox's connection test through; a mark set anywhere else is
    cleared before the hold reads it."""
    message = EmailMessage("Subject", "Body", None, ["owner.a@example.com"])
    message.portal_inbox_test = "owner.a@example.com"
    message.send()
    assert mail.outbox == []


def test_a_tester_row_lets_nothing_through_on_production(production, people):
    """Owner 2026-12-07: "Testers shouldn't exist in Prod". Even if a Tester
    row exists, the hold ignores it: their email, push and texts are held."""
    from comms.models import Tester

    owner_phone = "+16105550102"
    Tester.objects.create(email="owner.a@example.com", phone=owner_phone)
    _number(people["owner"], owner_phone)
    _send("owner.a@example.com")
    assert mail.outbox == []
    assert mailhold.hold_push([people["owner"].pk], path="/news/") == []
    assert not mailhold.number_allowed(owner_phone)
    assert _held() == 2


def test_a_board_members_register_address_counts(production, people):
    with system_access("t"):
        Person.objects.filter(user=people["board"]).update(email="board.home@example.com")
    _send("board.home@example.com")
    assert _sent_to() == ["board.home@example.com"]


def test_a_former_board_member_is_held(production, people):
    from community import services
    from community.models import BoardSeat, SeatEndReason
    from core.policy import SYSTEM

    with system_access("t"):
        seat = BoardSeat.objects.get(person__user=people["board"])
    services.end_board_seat(seat, reason=SeatEndReason.values[0], actor=SYSTEM)
    _send("board.one@example.com")
    assert mail.outbox == []


def test_held_mail_opened_with_send_none_is_never_sent(production, people):
    _send("owner.a@example.com")
    _open(people["board"])  # choice "none" by default (D178)
    _send("board.one@example.com")
    assert _sent_to() == ["board.one@example.com"]


def test_after_opening_owners_get_mail(production, people):
    _open(people["board"])
    _send("owner.a@example.com")
    assert _sent_to() == ["owner.a@example.com"]
    assert _held() == 0


def test_logs_and_counts_carry_no_personal_data(production, people, caplog):
    caplog.set_level(logging.INFO)
    _send("owner.a@example.com", "board.one@example.com")
    held_logs = [r for r in caplog.records if r.getMessage() == "mailhold.held"]
    assert held_logs and held_logs[0].count == 1
    for record in caplog.records:
        text = record.getMessage() + " " + " ".join(str(v) for v in record.__dict__.values())
        assert "owner.a" not in text and "@example.com" not in text
    for row in HeldMessage.objects.all():
        assert "@" not in f"{row.kind}{row.area}"
    out = OutgoingEmail.objects.unscoped("t").get(provider="held")
    assert "@" not in out.address_hashes and "owner" not in out.ref


# --- Push, texts, sign-in codes ------------------------------------------------------------


def test_push_reaches_the_board_and_sysadmins_only(production, people):
    ids = [people[k].pk for k in ("board", "sysadmin", "owner", "manager")]
    kept = mailhold.hold_push(ids, path="/arc/requests/3/")
    assert sorted(kept) == sorted([people["board"].pk, people["sysadmin"].pk])
    assert _held(channel="push", area="arc") == 2


def test_push_deliver_holds_at_the_worker(production, people, settings):
    sent = []

    class Fake:
        def send(self, sub, payload):
            sent.append(sub.user_id)
            from comms import webpush

            return webpush.PushResult(ok=True)

    from comms.models import PushSubscription
    from core.models import FeatureSetting

    FeatureSetting.objects.update_or_create(key="push", defaults={"enabled": True})
    for user in (people["board"], people["owner"]):
        PushSubscription.objects.create(
            user=user, endpoint=f"https://push.example/{user.pk}", p256dh="x", auth="y"
        )
    with (
        mock.patch.object(push, "configured", return_value=True),
        mock.patch.object(push, "sender", return_value=Fake()),
        mock.patch("comms.webpush.private_key_from_b64u"),
        mock.patch("comms.webpush.b64u_decode"),
    ):
        push.deliver([people["board"].pk, people["owner"].pk], title="T", path="/news/")
    assert sent == [people["board"].pk]


def _number(user, number):
    with system_access("t"):
        person = Person.objects.get(user=user)
        ContactProfile.objects.update_or_create(person=person, defaults={"sms_number": number})


def test_texts_reach_board_numbers_only(production, people):
    _number(people["board"], "+16105550101")
    _number(people["owner"], "+16105550102")
    sent = []

    class Inner(sms.SmsProvider):
        name, available = "fake", True

        def send(self, to, body):
            sent.append(to)
            return sms.SendResult(ok=True)

    with (
        mock.patch.object(sms, "TwilioProvider", Inner),
        mock.patch(
            "core.credentials.get", side_effect=lambda k: "twilio" if k == "SMS_PROVIDER" else ""
        ),
    ):
        out = sms.provider()
    assert out.send("+16105550101", "hi").ok
    assert not out.send("+16105550102", "hi").ok
    assert sent == ["+16105550101"]
    assert _held(channel="text") == 1


def test_a_board_members_own_code_goes_to_a_number_not_on_file(production, people):
    sent = []

    class Inner(sms.SmsProvider):
        name, available = "fake", True

        def send(self, to, body):
            sent.append(to)
            return sms.SendResult(ok=True)

    out = mailhold.wrap_sms(Inner())
    with mailhold.for_login(people["board"]):
        assert out.send("+16105550109", "code").ok
    with mailhold.for_login(people["owner"]):
        assert not out.send("+16105550108", "code").ok
    assert sent == ["+16105550109"]


def test_a_phone_sign_in_code_for_an_owner_is_held(production, people):
    from accounts import twilio_verify

    verify = twilio_verify.TwilioVerify.__new__(twilio_verify.TwilioVerify)
    verify.available = True
    with (
        mock.patch.object(twilio_verify.TwilioVerify, "_request", return_value=(201, {})) as req,
        mock.patch.object(twilio_verify.TwilioVerify, "_service_url", return_value="u"),
    ):
        with twilio_verify.for_user(people["owner"]), pytest.raises(twilio_verify.VerifyError) as e:
            verify.start("+16105550102", "sms")
        assert e.value.code == "held" and not req.called
        with twilio_verify.for_user(people["board"]):
            verify.start("+16105550101", "sms")
        assert req.called
    assert _held(channel="code") == 1


# --- Paper mail ----------------------------------------------------------------------------


def test_live_paper_mail_is_refused_and_test_mode_is_not(production, people):
    from comms import postgrid

    with pytest.raises(mailhold.MailHoldError):
        mailhold.refuse_paper(live=True, service="postgrid")
    mailhold.refuse_paper(live=False, service="postgrid")  # test mode mails nothing
    with (
        mock.patch.object(postgrid, "config", return_value=postgrid.Config(True, "live_k", True)),
        mock.patch.object(postgrid, "create_contact") as contact,
        pytest.raises(postgrid.PostGridError) as e,
    ):
        postgrid.create_letter(
            to=None,
            sender=None,
            pdf_bytes=b"%PDF",
            mailing_class="first_class",
            double_sided=False,
            idempotency_key="k",
            description="d",
            metadata={},
        )
    assert e.value.code == "mail_held" and "message hold" in e.value.words
    assert not contact.called
    assert _held(channel="paper") == 2


def test_docupost_is_refused_while_held(production, people):
    from comms import docupost

    with pytest.raises(docupost.DocuPostError) as e:
        docupost.create_letter(
            to=None,
            sender=None,
            html="<p>x</p>",
            extra_service="",
            double_sided=False,
            idempotency_key="k",
            description="d",
        )
    assert e.value.code == "mail_held"


# --- Switching: authorization, audit, the board told ---------------------------------------


def test_a_board_member_opens_mail_audited_and_the_board_told(production, people):
    _send("owner.a@example.com")
    with (
        mock.patch("community.tasks.notify_board.defer") as told,
        mock.patch("django.db.transaction.on_commit", side_effect=lambda f: f()),
    ):
        assert _open(people["board"]) == 1
    told.assert_called_once_with(kind="mail_hold_off")
    assert MailHold.get().on is False
    event = AuditEvent.objects.get(action="comms.mail_hold_changed")
    assert event.metadata == {"setting": "mail_hold", "on": False, "held": 1, "setup_mode": False}


@pytest.mark.parametrize("who", ["sysadmin", "manager", "owner"])
def test_only_a_board_member_opens_mail(production, people, who):
    with pytest.raises(PermissionDenied):
        mailhold.switch_off(actor=people[who])
    assert MailHold.get().on is True
    assert not AuditEvent.objects.filter(action="comms.mail_hold_changed").exists()


def test_a_sysadmin_on_the_board_may_open_mail(production, people):
    both = make_member(board=True, roles=[Role.SYSADMIN])
    _open(both)
    assert MailHold.get().on is False


@pytest.mark.parametrize("who", ["board", "sysadmin"])
def test_a_board_member_or_a_sysadmin_switches_it_back_on(production, people, who):
    _open(people["board"])
    with (
        mock.patch("community.tasks.notify_board.defer") as told,
        mock.patch("django.db.transaction.on_commit", side_effect=lambda f: f()),
    ):
        mailhold.switch_on(actor=people[who])
    told.assert_called_once_with(kind="mail_hold_on")
    row = MailHold.get()
    assert row.on is True and row.changed_by == people[who]
    last = AuditEvent.objects.filter(action="comms.mail_hold_changed").order_by("-id").first()
    assert last.metadata["on"] is True and last.metadata["setting"] == "mail_hold"


@pytest.mark.parametrize("who", ["manager", "owner"])
def test_the_manager_and_owners_cannot_switch_it_back_on(production, people, who):
    _open(people["board"])
    with pytest.raises(PermissionDenied):
        mailhold.switch_on(actor=people[who])
    assert MailHold.get().on is False


def test_the_count_starts_again_when_switched_back_on(production, people):
    _send("owner.a@example.com")
    _open(people["board"])
    mailhold.switch_on(actor=people["board"])
    assert mailhold.held_count() == 0


def test_opening_mail_always_needs_a_fresh_check(production, people):
    """D178: opening mail may send what waited, so it asks for a fresh
    passkey or authenticator check, in setup mode or not."""
    from core import setup_mode

    with pytest.raises(mailhold.MailHoldError) as e:
        mailhold.switch_off(actor=people["board"], request=None)
    assert "confirm it's you" in str(e.value).lower()
    assert MailHold.get().on is True
    setup_mode.start()
    _open(people["board"])
    event = AuditEvent.objects.get(action="comms.mail_hold_changed")
    assert event.metadata["setup_mode"] is True


# --- Pages ---------------------------------------------------------------------------------


def _fresh_client(client, user):
    import time

    client.force_login(user)
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time()}
    ]
    session.save()


def test_the_board_opens_mail_through_the_review_and_confirm_pages(client, production, people):
    _fresh_client(client, people["board"])
    page = client.get(reverse("mail_hold_open")).content.decode()
    assert "Waiting to be sent" in page
    assert "From now on owners get email, texts and paper mail" in page
    assert "Check the register's email addresses first" in page
    confirm = client.post(reverse("mail_hold_open"), {"choice": "none"})
    assert confirm.status_code == 200 and MailHold.get().on is True
    assert 'data-testid="mail-hold-open-confirm"' in confirm.content.decode()
    response = client.post(reverse("mail_hold_open"), {"choice": "none", "step": "confirm"})
    assert response.status_code == 302
    assert MailHold.get().on is False


def test_the_review_page_asks_for_a_fresh_check(client, production, people):
    client.force_login(people["board"])
    response = client.get(reverse("mail_hold_open"))
    assert response.status_code == 302 and MailHold.get().on is True


@pytest.mark.parametrize("who", ["sysadmin", "manager", "owner"])
def test_the_confirm_page_refuses_everyone_but_the_board(client, production, people, who):
    client.force_login(people[who])
    assert client.get(reverse("mail_hold_open")).status_code == 403
    assert client.post(reverse("mail_hold_open")).status_code == 403
    assert MailHold.get().on is True


def test_the_settings_page_by_role(client, production, people):
    client.force_login(people["owner"])
    assert client.get(reverse("mail_hold")).status_code == 403
    client.force_login(people["sysadmin"])
    page = client.get(reverse("mail_hold")).content.decode()
    assert "Only a board member can open mail to the community" in page
    client.force_login(people["board"])
    page = client.get(reverse("mail_hold")).content.decode()
    assert reverse("mail_hold_open") in page
    assert "sudo" not in page and ".sh" not in page and "manage.py" not in page


def test_a_sysadmin_switches_it_back_on_from_the_page(client, production, people):
    _open(people["board"])
    client.force_login(people["sysadmin"])
    assert client.post(reverse("mail_hold")).status_code == 302
    assert MailHold.get().on is True
    client.force_login(people["owner"])
    assert client.post(reverse("mail_hold")).status_code == 403


@pytest.mark.parametrize(
    "who,shown", [("board", True), ("sysadmin", True), ("manager", True), ("owner", False)]
)
def test_the_banner_by_role(client, production, people, who, shown):
    _send("owner.a@example.com")
    client.force_login(people[who])
    page = client.get(reverse("home")).content.decode()
    assert ('data-testid="mail-hold-banner"' in page) is shown
    if shown:
        assert (
            "Pre-launch message hold is on: only the board and sysadmins receive messages" in page
        )
        assert "1 message held." in page
        assert reverse("mail_hold") in page


def test_no_banner_once_mail_is_open_or_off_production(client, production, people):
    client.force_login(people["board"])
    _open(people["board"])
    assert "mail-hold-banner" not in client.get(reverse("home")).content.decode()
    mailhold.switch_on(actor=people["board"])
    production.DEPLOYMENT_STAGE = "poc"
    assert "mail-hold-banner" not in client.get(reverse("home")).content.decode()


def test_system_status_shows_the_hold(client, production, people):
    client.force_login(people["sysadmin"])
    page = ops_page(client, "system_status").content.decode()
    assert 'data-testid="status-mail-hold"' in page


def test_the_setup_guide_shows_the_hold(client, production, people):
    client.force_login(people["board"])
    review = client.get(reverse("setup_step", args=["review"])).content.decode()
    assert 'data-testid="review-mail-hold"' in review
    notices = client.get(reverse("setup_step", args=["notices"])).content.decode()
    assert reverse("mail_hold") in notices


# --- Transport coverage: no sending path skips the hold ------------------------------------


def _source(obj) -> str:
    return inspect.getsource(obj)


def test_every_email_backend_ends_in_the_hold():
    from django.utils.module_loading import import_string

    from comms import testmail
    from core.settings import base

    assert "mailhold.hold_emails" in _source(core_email.RedirectingBackend._send_and_record)
    for path in (base.EMAIL_BACKEND, testmail.BACKEND):
        backend = import_string(path)
        assert issubclass(backend, core_email.RedirectingBackend), path
        # Nobody overrides the one choke point.
        assert backend._send_and_record is core_email.RedirectingBackend._send_and_record
    # Every send of TestersOnlyBackend and RedirectingBackend reaches it; the
    # inbox's connection test is recognised before tagging.
    assert "_send_and_record" in _source(core_email.RedirectingBackend._send)
    assert "mailhold.mark_inbox_tests" in _source(core_email.RedirectingBackend._send)
    assert "_send_and_record" in _source(testmail.TestersOnlyBackend._send)


def test_texts_push_codes_and_paper_each_call_the_hold():
    from accounts import twilio_verify
    from comms import click2mail, docupost, postgrid

    assert "mailhold.wrap_sms" in _source(sms.provider)
    assert "mailhold.hold_push" in _source(push.queue_for_users)
    assert "mailhold.hold_push" in _source(push.deliver)
    assert "mailhold.holds_code" in _source(twilio_verify.TwilioVerify.start)
    for module in (postgrid, click2mail, docupost):
        assert "mailhold.refuse_paper" in _source(module.create_letter), module.__name__


# Sending primitives and the only modules that may use them (each one hooked
# above). A new sender outside these fails here: route it through the portal's
# email backend, comms.sms.provider(), comms.push or a service's create_letter.
PRIMITIVES = {
    "get_connection": {"core/email.py"},  # with a backend named: only the wrapper
    "smtplib.SMTP": {"core/credential_checks.py"},  # the key test: connects, sends nothing
    "Smtp2goBackend": {"core/email.py", "comms/smtp2go.py"},
    # Keys and connections' text test goes to the number the sysadmin types
    # there (a deliberate test of their own phone, like the inbox's
    # connection test on a test system), so it is not held.
    "TwilioProvider": {"comms/sms.py", "core/credential_checks.py"},
    "webpush.post": {"comms/push.py"},
    "create_letter": {"comms/print_mail.py"},
    "submit_job": {"comms/click2mail.py"},
    "Verifications": {"accounts/twilio_verify.py"},
}


def _calls(tree) -> set[str]:
    """The sending primitives a module's code calls (or names, for the
    Twilio Verify endpoint)."""
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute):
                attr = func.attr
                inner = func.value.id if isinstance(func.value, ast.Name) else ""
                dotted = f"{inner}.{attr}"
            elif isinstance(func, ast.Name):
                attr = dotted = func.id
            else:
                continue
            if attr == "get_connection":
                if node.args:  # a backend named explicitly, not the configured one
                    found.add(attr)
            elif dotted in PRIMITIVES:
                found.add(dotted)
            elif attr in PRIMITIVES:
                found.add(attr)
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and "/Verifications" in node.value
        ):
            found.add("Verifications")
    return found


def test_no_sender_outside_the_hooked_modules():
    skip = {".venv", "node_modules", "tests", "migrations", "simulation"}
    offenders = []
    for path in sorted(ROOT.rglob("*.py")):
        rel = path.relative_to(ROOT)
        if any(p in skip for p in rel.parts):
            continue
        for name in _calls(ast.parse(path.read_text())):
            if rel.as_posix() not in PRIMITIVES[name]:
                offenders.append(f"{rel}: {name}")
    assert offenders == [], f"a sending path that may skip the message hold: {offenders}"
