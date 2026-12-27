"""What the second go-live rehearsal found (2026-12-27): two owners on one inbox, what the
Send letters question says while sign-ups are open under the message hold, the sign-in ways
a letter and the sign-up pages name, and the setup reminder the hold kept back."""

from __future__ import annotations

import datetime

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from accounts import rollout, services
from accounts.models import User
from accounts.tests.test_passwordless import _accept_passwordless, _invited_owner
from accounts.tests.test_rollout import _inv, _owner
from comms.models import MailHold
from community import owner_setup
from community.models import OwnerSetupProgress
from community.tests.factories import LotFactory, make_member
from core import features
from core.scoping import system_access

pytestmark = pytest.mark.django_db


@pytest.fixture
def board():
    return make_member(board=True)


@pytest.fixture
def paper_on(board):
    features.set_feature("paper_invitations", True, actor=board)


@pytest.fixture
def production(settings):
    settings.DEPLOYMENT_STAGE = "production"
    settings.ENVIRONMENT = "production"
    settings.SEED_DEMO_ALLOWED = False
    settings.EMAIL_REDIRECT_ALL_TO = ""
    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"


def _hold(on=True, signups=True):
    MailHold.get()
    MailHold.objects.update(on=on, signups_open=signups)


def _someone_else_signs_in_with(address):
    user = User(email=address)
    user.set_unusable_password()
    user.save()
    return user


# --- Two owners, one inbox ------------------------------------------------------------------


def test_an_invitation_to_an_inbox_already_in_use_says_what_to_do(client):
    _person, token = _invited_owner()
    _someone_else_signs_in_with("morgan.lee@example.com")
    page = client.get(reverse("invite_landing", args=[token]), follow=True)
    text = page.content.decode()
    assert "This email is already in use" in text
    assert "each owner needs their own email address" in text
    assert "passwordless-continue" not in text  # no Continue that can never work
    before = User.objects.count()
    page = client.post(reverse("invite_accept"), {"step": "passwordless"})
    assert "This email is already in use" in page.content.decode()
    assert User.objects.count() == before


def test_a_setup_link_for_the_persons_own_login_still_works(client):
    """The address is in use by the invited person's own login: not somebody else's."""
    person, token = _invited_owner()
    _accept_passwordless(client, token)
    person.refresh_from_db()
    assert person.user_id
    assert services.email_taken(_inv(person)) is False


def test_the_board_sees_whose_email_is_in_use_and_can_send_a_letter(client, board, paper_on):
    shared = _owner("Casey Park (demo)", "shared@example.com", LotFactory(street_address="8 Two"))
    free = _owner("Morgan Lee (demo)", "own@example.com", LotFactory(street_address="9 One"))
    _someone_else_signs_in_with("shared@example.com")
    rows = {e["person"].pk: e for e in rollout.overview().owners}
    assert rows[shared.pk]["email_taken"] and not rows[free.pk]["email_taken"]
    assert not rows[shared.pk]["can_email"] and rows[shared.pk]["can_letter"]
    assert rows[free.pk]["can_email"] and not rows[free.pk]["can_letter"]
    client.force_login(board)
    page = client.get(reverse("rollout")).content.decode()
    assert page.count("rollout-email-taken") == 1
    _data, letters = rollout.print_letters([shared.pk], actor=board)
    assert letters == 1 and _inv(shared).channel == "paper"
    page = client.get(reverse("rollout")).content.decode()
    assert "or send them a letter" not in page  # it has one now


def test_no_reminder_goes_to_an_email_another_account_uses(board):
    person, _token = _invited_owner()
    from accounts.models import Invitation

    with system_access("t"):
        old = timezone.now() - datetime.timedelta(days=8)
        Invitation.objects.update(created_at=old, sent_at=old)
    due = [i.person_id for i in rollout.reminders_due(rollout.overview())]
    assert person.pk in due
    _someone_else_signs_in_with("morgan.lee@example.com")
    due = [i.person_id for i in rollout.reminders_due(rollout.overview())]
    assert person.pk not in due
    with pytest.raises(services.InvitationError, match="already signs in to another account"):
        services.resend_invitation(_inv(person), actor=board)


def test_someone_signed_in_can_sign_out_from_another_persons_invitation(client, board):
    _person, token = _invited_owner()
    client.force_login(board)
    page = client.get(reverse("invite_landing", args=[token]), follow=True).content.decode()
    assert "Sign out first" in page
    assert f'action="{reverse("account_logout")}"' in page.split("Sign out first")[1]


# --- What the question before Send letters by mail says --------------------------------------


def test_invitation_letters_are_said_to_go_by_the_service_while_signups_are_open(
    client, board, paper_on, production, monkeypatch
):
    from comms import print_mail

    monkeypatch.setattr(print_mail, "feature_on", lambda request=None: True)
    monkeypatch.setattr(print_mail, "provider", lambda: print_mail.POSTGRID)
    monkeypatch.setattr(print_mail, "configured", lambda which=None: (True, ""))
    monkeypatch.setattr(print_mail, "test_mode", lambda which=None: False)
    client.force_login(board)
    _hold(signups=True)
    ctx = client.get(reverse("rollout")).context
    assert ctx["invitation_mail_service"]["how"].startswith("By First-Class mail through")
    assert "waiting in Paper mail" in ctx["mail_service"]["how"]  # other letters are held
    _hold(signups=False)
    ctx = client.get(reverse("rollout")).context
    assert "waiting in Paper mail" in ctx["invitation_mail_service"]["how"]


# --- Only the ways to sign in that work -------------------------------------------------------


@pytest.mark.parametrize("reasons,text", [(["off"], False), ([], True)])
def test_signup_pages_and_the_letter_name_only_ways_that_work(client, monkeypatch, reasons, text):
    from accounts import phone_signin

    monkeypatch.setattr(phone_signin, "community_reasons", lambda *a, **k: reasons)
    _person, token = _invited_owner()
    page = client.get(reverse("invite_landing", args=[token]), follow=True).content.decode()
    if text:
        assert "a passkey, an authenticator app or a code by text, and sign in" in page
    else:
        assert "a passkey or an authenticator app, and sign in" in page

    class Inv:
        expires_at = timezone.now()

    lot = LotFactory()
    entry = {"person": _person, "homes": [lot]}
    words = str(
        rollout.getting_started_paragraphs(
            {"invitation": Inv(), "code": "ABCD-EFGH-JKMN-PQRS", "entry": entry}, lot
        )
    )
    assert ("text code" in words) is text


# --- The setup reminder under the hold --------------------------------------------------------


@pytest.mark.parametrize("signups,goes", [(True, True), (False, False)])
def test_the_setup_reminder_goes_while_signups_are_open(production, signups, goes):
    owner = make_member(lots=[LotFactory(number=71)], email="stalled@example.com")
    old = timezone.now() - datetime.timedelta(days=8)
    with system_access("t"):
        OwnerSetupProgress.objects.create(person=owner.person, home_at=old)
        OwnerSetupProgress.objects.update(last_step_at=old)
    _hold(signups=signups)
    mail.outbox = []
    owner_setup.remind_stalled()
    sent = [m for m in mail.outbox if m.to == ["stalled@example.com"]]
    assert bool(sent) is goes
