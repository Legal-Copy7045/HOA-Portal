"""The daily mail check under the pre-launch message hold (D-CANARY-HOLD)."""

from __future__ import annotations

import pytest

from comms.models import HeldMessage
from community.models import Role
from community.tests.factories import make_member

pytestmark = pytest.mark.django_db


@pytest.fixture
def production(settings):
    settings.DEPLOYMENT_STAGE = "production"
    settings.ENVIRONMENT = "production"
    settings.SEED_DEMO_ALLOWED = False
    settings.EMAIL_REDIRECT_ALL_TO = ""
    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
    return settings


def test_the_daily_mail_check_passes_and_sends_nothing_while_the_hold_is_on(production):
    from django.core import mail

    from core import provider_checks

    make_member(board=True, email="board.one@example.com")
    make_member(roles=[Role.SYSADMIN], email="sys.admin@example.com")
    production.PROVIDER_CANARY_EMAIL = "mailcheck@outside.example"
    first = provider_checks._canary()
    second = provider_checks._canary()  # the next hourly run
    assert first.ok and second.ok, (first.words, second.words)
    assert "waits" in first.words
    assert HeldMessage.objects.count() == 0 and mail.outbox == []


def test_the_check_goes_to_a_board_members_address_under_the_hold(production):
    from django.core import mail

    from core import provider_checks

    make_member(board=True, email="board.one@example.com")
    production.PROVIDER_CANARY_EMAIL = "board.one@example.com"
    assert provider_checks._canary().ok
    assert len(mail.outbox) == 1
