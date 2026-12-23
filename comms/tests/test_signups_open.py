"""Sign-ups open while the pre-launch message hold is on (G1/G2, go-live
plan, owner 2026-12-21; comms/signups.py, comms/mailhold.py).

A board member asks and a different board member agrees; then account mail
(sign-in mail, phone sign-in codes, number confirmations) and the home
invitation letters pass the hold, and everything else stays held. Closing is
one board member's or a sysadmin's, at once; holding mail again closes
sign-ups too."""

from __future__ import annotations

import time

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.core.mail import EmailMessage
from django.test import RequestFactory
from django.urls import reverse

from audit.models import AuditEvent
from comms import mailhold, signups
from comms.models import HeldMessage, MailHold, Mailing
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import delayed
from core import email as core_email
from core.policy import SYSTEM

pytestmark = pytest.mark.django_db


@pytest.fixture
def production(settings):
    settings.DEPLOYMENT_STAGE = "production"
    settings.ENVIRONMENT = "production"
    settings.SEED_DEMO_ALLOWED = False
    settings.EMAIL_REDIRECT_ALL_TO = ""
    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
    return settings


@pytest.fixture
def people():
    return {
        "a": make_member(board=True, email="board.a@example.com"),
        "b": make_member(board=True, email="board.b@example.com"),
        "sysadmin": make_member(roles=[Role.SYSADMIN], email="sys.admin@example.com"),
        "manager": make_member(roles=[Role.MANAGER], email="manager.m@example.com"),
        "owner": make_member(lots=[LotFactory()], email="owner.a@example.com"),
    }


def fresh(user):
    request = RequestFactory().post("/")
    request.user = user
    request.session = {
        "account_authentication_methods": [{"method": "mfa", "type": "totp", "at": time.time()}]
    }
    return request


def _open(people):
    action = signups.propose_open(actor=people["a"], request=fresh(people["a"]))
    delayed.agree(action, actor=people["b"], request=fresh(people["b"]))
    return action


def _signin_mail(to):
    with core_email.signin_mail():
        return EmailMessage("Your sign-in code", "1234-5678", None, [to]).send()


def _statement(to):
    with core_email.mail_kind("statement"), core_email.mail_about("statement", 1):
        return EmailMessage("Your statement", "Body", None, [to]).send()


def _sent_to():
    return [a for m in mail.outbox for a in m.recipients()]


# --- Opening needs two board members -------------------------------------------------------


def test_sign_ups_start_closed():
    assert MailHold.get().signups_open is False
    assert not mailhold.signups_open()


def test_one_board_member_asks_and_nothing_opens_yet(production, people):
    action = signups.propose_open(actor=people["a"], request=fresh(people["a"]))
    assert delayed.state(action).state == delayed.WAITING_AGREEMENT
    assert not mailhold.signups_open()
    assert signups.pending() == action


def test_a_different_board_member_agrees_and_sign_ups_open(production, people):
    _open(people)
    assert mailhold.signups_open()
    row = MailHold.get()
    assert row.signups_changed_at is not None
    assert row.signups_changed_by == people["a"]
    assert AuditEvent.objects.filter(
        action="comms.signups_changed", metadata__on=True, metadata__setting="mail_hold.signups"
    ).exists()


def test_the_one_who_asked_cannot_agree(production, people):
    action = signups.propose_open(actor=people["a"], request=fresh(people["a"]))
    with pytest.raises(delayed.DelayedError):
        delayed.agree(action, actor=people["a"], request=fresh(people["a"]))
    assert not mailhold.signups_open()


def test_asking_needs_a_fresh_check(production, people):
    request = RequestFactory().post("/")
    request.user = people["a"]
    request.session = {}
    with pytest.raises(signups.SignupsError):
        signups.propose_open(actor=people["a"], request=request)
    assert signups.pending() is None


@pytest.mark.parametrize("who", ["manager", "sysadmin", "owner"])
def test_only_a_board_member_asks(production, people, who):
    with pytest.raises((PermissionDenied, signups.SignupsError)):
        signups.propose_open(actor=people[who], request=fresh(people[who]))


def test_a_second_ask_waits_for_the_first(production, people):
    signups.propose_open(actor=people["a"], request=fresh(people["a"]))
    with pytest.raises(signups.SignupsError, match="already waiting"):
        signups.propose_open(actor=people["b"], request=fresh(people["b"]))


def test_with_mail_open_there_is_nothing_to_open(production, people):
    MailHold.objects.filter(pk=1).update(on=False)
    with pytest.raises(signups.SignupsError, match="already open"):
        signups.propose_open(actor=people["a"], request=fresh(people["a"]))


# --- What passes ---------------------------------------------------------------------------


def test_closed_sign_ups_hold_an_owners_sign_in_mail(production, people):
    _signin_mail("owner.a@example.com")
    assert "owner.a@example.com" not in _sent_to()


def test_open_sign_ups_let_account_mail_through(production, people):
    _open(people)
    mail.outbox.clear()
    _signin_mail("owner.a@example.com")
    assert _sent_to() == ["owner.a@example.com"]


def test_statements_and_notices_stay_held_with_sign_ups_open(production, people):
    _open(people)
    mail.outbox.clear()
    before = HeldMessage.objects.count()
    _statement("owner.a@example.com")
    assert "owner.a@example.com" not in _sent_to()
    assert HeldMessage.objects.count() == before + 1


def test_phone_sign_in_codes_pass_only_with_sign_ups_open(production, people):
    assert mailhold.holds_code(people["owner"]) is True
    _open(people)
    assert mailhold.holds_code(people["owner"]) is False


def test_phone_codes_are_offered_only_with_sign_ups_open(production, people, monkeypatch):
    """The set-up step follows the hold too: refused as after go-live while
    sign-ups are closed, offered once they are open."""
    from types import SimpleNamespace

    from accounts import phone_signin
    from core.models import FeatureSetting

    FeatureSetting.objects.create(key="phone_signin", enabled=True)
    monkeypatch.setattr(phone_signin, "provider", lambda: SimpleNamespace(available=True))
    owner = people["owner"]
    person = owner.person
    assert phone_signin.enrol_refusal(owner) == "golive"
    assert phone_signin.community_reasons() == ["golive"]
    assert phone_signin.board_reasons(person) == ["golive"]
    _open(people)
    assert phone_signin.enrol_refusal(owner) == ""
    assert phone_signin.community_reasons() == []
    assert phone_signin.board_reasons(person) == []
    signups.close(actor=people["a"])
    assert phone_signin.enrol_refusal(owner) == "golive"


def test_a_changed_sign_in_phone_is_told_at_once_only_with_sign_ups_open(
    production, people, monkeypatch, django_capture_on_commit_callbacks
):
    """The "if it wasn't you" notice follows the codes it warns about."""
    from types import SimpleNamespace

    from accounts import phone_signin

    owner = people["owner"]
    row = SimpleNamespace(usable_number=lambda: "")
    monkeypatch.setattr(phone_signin, "method_of", lambda user: row)

    def told():
        mail.outbox.clear()
        with django_capture_on_commit_callbacks(execute=True):
            phone_signin.notify_change(owner, "phone_added")
        return [m for m in mail.outbox if "Your account details changed" in m.subject]

    assert told() == []
    _open(people)
    assert "owner.a@example.com" in {to for m in told() for to in m.to}
    signups.close(actor=people["a"])
    assert told() == []


@pytest.mark.parametrize(
    "notice",
    ["passkey", "recovery codes", "password", "purged", "suspended", "contact", "old address"],
)
def test_security_notices_reach_an_owner_without_phone_codes_with_sign_ups_open(
    production, people, notice, django_capture_on_commit_callbacks
):
    """A changed sign-in is told at once while sign-ups are open, for owners
    who don't use phone codes too (#440, SIR-1351); held again once closed."""
    from types import SimpleNamespace

    from accounts import new_methods, password_purge, password_reset, suspension
    from community import services as community

    owner = people["owner"]
    send = {
        "passkey": lambda: new_methods._tell(
            owner, SimpleNamespace(type="webauthn"), "added to", held=False
        ),
        "recovery codes": lambda: new_methods._tell(owner, None, "made for", held=False),
        "password": lambda: password_reset._password_changed_notice(owner),
        "purged": lambda: password_purge._tell(owner.pk),
        "suspended": lambda: suspension._tell_person(owner, "Your login was suspended", "Body."),
        # Release 0.158 review SEC-001: the association changed their details.
        "contact": lambda: community._staff_change_notice(
            owner.person, "email", "added", actor=people["manager"], request=None
        ),
        "old address": lambda: community._tell_old_address_email_changed(
            "owner.a@example.com", choice_reset=False
        ),
    }[notice]

    def told():
        mail.outbox.clear()
        with django_capture_on_commit_callbacks(execute=True):
            send()
        return "owner.a@example.com" in _sent_to()

    assert told() is False
    _open(people)
    assert told() is True
    signups.close(actor=people["a"])
    assert told() is False


def test_a_number_confirmation_passes_but_other_texts_stay_held(production, people):
    from comms.sms import SendResult, SmsProvider

    sent = []

    class Fake(SmsProvider):
        name = "fake"
        available = True

        def send(self, to, body):
            sent.append(to)
            return SendResult(ok=True)

    provider = mailhold.wrap_sms(Fake())
    _open(people)
    with mailhold.for_login(people["owner"]):
        assert provider.send("+12155550101", "code").ok
    assert provider.send("+12155550102", "a reminder").ok is False
    assert sent == ["+12155550101"]


# --- Home letters (G2) ---------------------------------------------------------------------


def _mailing(kind):
    from django.utils import timezone

    return Mailing.objects.create(
        kind="letter",
        subject="Letter",
        body="",
        audience="all",
        shared_values={"document": {"kind": kind, "key": "1"}},
        groups=[],
        homes_count=1,
        letters_count=1,
        letter_date=timezone.localdate(),
    )


def test_home_letters_pass_only_with_sign_ups_open(production, people):
    letter = _mailing(mailhold.HOME_LETTER_KIND)
    other = _mailing("arc_decision")
    assert mailhold.paper_refused(True, mailing_id=letter.pk)
    _open(people)
    assert not mailhold.paper_refused(True, mailing_id=letter.pk)
    assert mailhold.paper_refused(True, mailing_id=other.pk)


def test_the_service_is_ready_for_home_letters_only_inside_the_send(production, people):
    _open(people)
    assert mailhold.paper_refused(True)
    with mailhold.home_letters():
        assert not mailhold.paper_refused(True)


def test_a_home_letter_send_is_checked_by_its_mailing(production, people):
    _open(people)
    other = _mailing("arc_decision")
    with (
        mailhold.home_letters(),
        mailhold.paper_context(other.pk),
        pytest.raises(mailhold.MailHoldError),
    ):
        mailhold.refuse_paper(live=True, service="postgrid")
    letter = _mailing(mailhold.HOME_LETTER_KIND)
    with mailhold.paper_context(letter.pk):
        mailhold.refuse_paper(live=True, service="postgrid")  # passes


# --- Closing -------------------------------------------------------------------------------


@pytest.mark.parametrize("who", ["a", "sysadmin"])
def test_a_board_member_or_sysadmin_closes_at_once(production, people, who):
    _open(people)
    signups.close(actor=people[who], request=fresh(people[who]))
    assert not mailhold.signups_open()
    mail.outbox.clear()
    _signin_mail("owner.a@example.com")
    assert "owner.a@example.com" not in _sent_to()
    assert AuditEvent.objects.filter(action="comms.signups_changed", metadata__on=False).exists()


def test_the_manager_cannot_close(production, people):
    _open(people)
    with pytest.raises(PermissionDenied):
        signups.close(actor=people["manager"])


def test_closing_cancels_a_waiting_ask(production, people):
    action = signups.propose_open(actor=people["a"], request=fresh(people["a"]))
    signups.close(actor=people["b"])
    assert delayed.state(action).state == delayed.CANCELLED
    assert not mailhold.signups_open()


def test_holding_mail_again_closes_sign_ups(production, people):
    _open(people)
    MailHold.objects.filter(pk=1).update(on=False)
    from core import request_cache

    request_cache.forget("mailhold.")
    mailhold.switch_on(actor=people["a"])
    assert not mailhold.signups_open()


def test_the_board_is_told_when_sign_ups_open(
    production, people, django_capture_on_commit_callbacks
):
    from community import tasks

    told = []
    original = tasks.notify_board.defer
    tasks.notify_board.defer = lambda **kw: told.append(kw["kind"])
    try:
        with django_capture_on_commit_callbacks(execute=True):
            _open(people)
    finally:
        tasks.notify_board.defer = original
    assert "signups_opened" in told


# --- The page ------------------------------------------------------------------------------


def _fresh_client(client, user):
    client.force_login(user)
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time()}
    ]
    session.save()


def test_the_page_asks_agrees_and_closes(client, production, people):
    _fresh_client(client, people["a"])
    page = client.get(reverse("mail_hold")).content.decode()
    assert 'data-testid="signups-open-ask"' in page
    client.post(reverse("mail_hold"), {"action": "signups_open"})
    waiting = signups.pending()
    assert waiting is not None
    page = client.get(reverse("mail_hold")).content.decode()
    assert 'data-testid="signups-waiting"' in page
    assert 'data-testid="signups-agree"' not in page  # the one who asked
    _fresh_client(client, people["b"])
    page = client.get(reverse("mail_hold")).content.decode()
    assert 'data-testid="signups-agree"' in page
    client.post(reverse("delayed_action", args=[waiting.pk, "agree"]))
    assert mailhold.signups_open()
    client.post(reverse("mail_hold"), {"action": "signups_close"})
    assert not mailhold.signups_open()


def test_the_page_shows_no_ask_to_the_manager(client, production, people):
    client.force_login(people["manager"])
    page = client.get(reverse("mail_hold")).content.decode()
    assert 'data-testid="signups-open-ask"' not in page
    response = client.post(reverse("mail_hold"), {"action": "signups_open"})
    assert response.status_code in (302, 403)
    assert signups.pending() is None


def test_the_system_may_close_quietly():
    assert signups.close(actor=SYSTEM, quiet=True) is False


def test_canceling_a_waiting_ask_says_sign_ups_stay_closed(client, production, people):
    # Release 0.155 stand-in SIR-509: a cancel never reads "held again".
    _fresh_client(client, people["a"])
    client.post(reverse("mail_hold"), {"action": "signups_open"})
    assert signups.pending() is not None
    response = client.post(reverse("mail_hold"), {"action": "signups_close"}, follow=True)
    page = response.content.decode()
    assert "Canceled: sign-ups stay closed." in page
    assert "held again" not in page
    assert signups.pending() is None and not mailhold.signups_open()


@pytest.mark.parametrize("how", ["close", "switch_on", "ensure_on"])
def test_the_proposal_is_locked_before_the_hold(production, people, how):
    """#440 SIR-1153: an agreement locks the proposal, then the hold; closing
    takes them in the same order, so the two never wait for each other."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    signups.propose_open(actor=people["a"], request=fresh(people["a"]))
    if how != "close":
        MailHold.objects.update(on=False)
    with CaptureQueriesContext(connection) as queries:
        if how == "close":
            signups.close(actor=people["b"])
        else:  # ensure_on: Make this the production site (SIR-1003)
            getattr(mailhold, how)(actor=people["b"])
    sql = [q["sql"] for q in queries]
    advisory = next(i for i, q in enumerate(sql) if "pg_advisory_xact_lock" in q)
    row = next(i for i, q in enumerate(sql) if "FOR UPDATE" in q and "mailhold" in q)
    assert advisory < row
    assert signups.pending() is None


@pytest.mark.parametrize("how", ["close", "switch_on"])
def test_a_proposal_that_ended_a_moment_earlier_is_no_error(production, people, monkeypatch, how):
    from core import delayed

    signups.propose_open(actor=people["a"], request=fresh(people["a"]))
    if how == "switch_on":
        MailHold.objects.update(on=False)

    def ended(*args, **kwargs):
        raise delayed.DelayedError("This has already ended.")

    monkeypatch.setattr(delayed, "cancel", ended)
    if how == "close":
        with pytest.raises(signups.SignupsError, match="already closed"):
            signups.close(actor=people["b"])
    else:
        mailhold.switch_on(actor=people["b"])
        assert mailhold.setting_on()


def test_holding_mail_twice_at_once_is_no_error(production, people, monkeypatch):
    """SIR-1607: switched on between the look and the lock."""

    def taken(**kwargs):
        MailHold.objects.update(on=True)
        raise mailhold.MailHoldError("The message hold is already on.")

    MailHold.objects.update(on=False)
    monkeypatch.setattr(mailhold, "switch_on", taken)
    assert mailhold.ensure_on(actor=people["b"]) is False
