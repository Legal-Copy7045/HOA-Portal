"""The owner setup wizard (D-OWNER-SETUP, owner 2026-12-19): full screen, four
short skippable steps for owners on the deed, progress recorded as times only,
and one reminder a week after stopping."""

from __future__ import annotations

import datetime

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import owner_setup
from community.models import ContactProfile, OwnerSetupProgress
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access

pytestmark = pytest.mark.django_db


@pytest.fixture
def owner(client):
    user = make_member(lots=[LotFactory()])
    client.force_login(user)
    return user


def _row(user):
    with system_access("t"):
        return OwnerSetupProgress.objects.get(person__user=user)


def test_only_owners_on_the_deed(client):
    client.force_login(make_member(board=True))
    assert client.get(reverse("owner_setup")).status_code == 403


def test_it_starts_at_the_first_step_full_screen(client, owner):
    response = client.get(reverse("owner_setup"))
    assert response["Location"] == reverse("owner_setup_step", args=["home"])
    page = client.get(response["Location"]).content.decode()
    assert 'class="auth-card wizard-card"' in page
    assert 'id="sidebar"' not in page
    assert "Step 1 of 3" in page  # no helper step while the help assistant is off
    assert "Skip for now" in page


def test_every_step_can_be_skipped_and_only_times_are_kept(client, owner):
    for step in ("home", "reach", "pay"):
        response = client.post(reverse("owner_setup_step", args=[step]), {"action": "skip"})
        assert response.status_code == 302
    assert response["Location"] == reverse("owner_setup_step", args=["done"])
    page = client.get(response["Location"]).content.decode()
    assert "You're all set!" in page
    row = _row(owner)
    assert row.home_at and row.reach_at and row.pay_at and row.finished_at
    assert not owner_setup.due(owner)
    steps = AuditEvent.objects.filter(action="owner_setup.step").values_list("metadata", flat=True)
    assert {m["step"] for m in steps} == {"home", "reach", "pay", "done"}


def test_reach_records_the_notice_choice(client, owner):
    page = client.get(reverse("owner_setup_step", args=["reach"])).content.decode()
    assert "By email" in page and "By mail" in page
    assert "Text me about urgent things" not in page  # texts off
    client.post(reverse("owner_setup_step", args=["reach"]), {"action": "next", "delivery": "post"})
    with system_access("t"):
        profile = ContactProfile.objects.get(person__user=owner)
    assert profile.consent_changed_at is not None and not profile.electronic_notice_consent


def test_urgent_texts_show_only_when_on_and_connected(client, owner, monkeypatch):
    from comms import sms

    monkeypatch.setattr(sms, "available", lambda request=None: True)
    monkeypatch.setattr(sms, "can_send", lambda: False)
    page = client.get(reverse("owner_setup_step", args=["reach"])).content.decode()
    assert "Text me about urgent things" not in page  # on, but no provider
    monkeypatch.setattr(sms, "can_send", lambda: True)
    page = client.get(reverse("owner_setup_step", args=["reach"])).content.decode()
    assert "Text me about urgent things" in page


def test_paying_says_covered_when_the_household_already_pays(client, owner, monkeypatch):
    monkeypatch.setattr(
        owner_setup,
        "household_autopay",
        lambda user, lot: {"who": "Casey Lee", "kind": "bank account", "schedule": "Monthly"},
    )
    page = client.get(reverse("owner_setup_step", args=["pay"])).content.decode()
    assert "Casey Lee already set up" in page and "so you're covered" in page
    assert 'data-testid="wizard-autopay"' not in page  # never a second set-up


def test_paying_never_names_the_supplier(client, owner):
    page = client.get(reverse("owner_setup_step", args=["pay"])).content.decode().lower()
    assert "stripe" not in page


def test_an_unknown_step_is_404(client, owner):
    assert client.get(reverse("owner_setup_step", args=["keys"])).status_code == 404


def test_sign_up_ends_in_the_wizard_for_an_owner(client):
    from accounts.tests.test_passwordless import _accept_passwordless, _invited_owner
    from community.tests.factories import enroll_totp

    _person, token = _invited_owner()
    _accept_passwordless(client, token)
    from accounts.models import User

    enroll_totp(User.objects.get(email="morgan.lee@example.com"))
    response = client.post(reverse("account_setup_done"))
    assert response["Location"] == reverse("owner_setup")


def test_one_reminder_a_week_after_stopping(client, owner):
    client.post(reverse("owner_setup_step", args=["home"]), {"action": "skip"})
    row = _row(owner)
    with system_access("t"):
        OwnerSetupProgress.objects.filter(pk=row.pk).update(
            last_step_at=timezone.now() - datetime.timedelta(days=8)
        )
    mail.outbox = []
    assert owner_setup.remind_stalled() == 1
    assert "Finish setting up" in mail.outbox[-1].subject
    assert reverse("owner_setup") in mail.outbox[-1].body
    assert owner_setup.remind_stalled() == 0  # only one


def test_no_reminder_before_a_week_or_once_finished(client, owner):
    client.post(reverse("owner_setup_step", args=["home"]), {"action": "skip"})
    assert owner_setup.remind_stalled() == 0
    with system_access("t"):
        OwnerSetupProgress.objects.filter(person__user=owner).update(
            last_step_at=timezone.now() - datetime.timedelta(days=8),
            finished_at=timezone.now(),
        )
    assert owner_setup.remind_stalled() == 0


def test_the_board_sees_steps_done_never_choices(client, owner):
    client.post(reverse("owner_setup_step", args=["home"]), {"action": "skip"})
    client.post(reverse("owner_setup_step", args=["reach"]), {"action": "next", "delivery": "post"})
    board = make_member(board=True)
    client.force_login(board)
    page = client.get(reverse("rollout")).content.decode()
    assert 'data-testid="owner-setup-table"' in page
    table = page.split('data-testid="owner-setup-table"', 1)[1].split("</table>", 1)[0]
    assert "By mail" not in table and "post" not in table.lower().replace("<td", "")
    assert table.count("Not yet") >= 1


def test_owners_cannot_see_the_board_table(client, owner):
    assert client.get(reverse("rollout")).status_code == 403


@pytest.fixture
def helpers_on():
    from unittest import mock

    from community import assistant
    from core import features
    from core.policy import SYSTEM

    with mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"):
        features.set_feature(assistant.FEATURE, True, actor=SYSTEM)
        yield


def test_the_helper_step_picks_a_friend_and_all_set_shows_them(client, owner, helpers_on):
    from community import helpers

    page = client.get(reverse("owner_setup_step", args=["home"])).content.decode()
    assert "Step 1 of 4" in page
    page = client.get(reverse("owner_setup_step", args=["helper"])).content.decode()
    assert 'data-testid="wizard-helper-marina"' in page
    assert page.count('id="acorn-nut"') == 1  # the colours once per page
    client.post(
        reverse("owner_setup_step", args=["helper"]), {"action": "next", "helper": "marina"}
    )
    owner.refresh_from_db()
    assert owner.helper == "marina" and owner.helper_asked
    assert not helpers.should_ask(owner)
    page = client.get(reverse("owner_setup_step", args=["done"])).content.decode()
    assert 'data-testid="wizard-done-helper"' in page and "Marina" in page


def test_skipping_the_helper_keeps_the_community_pick_and_is_not_asked_again(
    client, owner, helpers_on
):
    from community import helpers

    client.post(reverse("owner_setup_step", args=["helper"]), {"action": "skip"})
    owner.refresh_from_db()
    assert owner.helper == "" and owner.helper_asked
    assert not helpers.should_ask(owner)


def test_an_unknown_helper_is_refused(client, owner, helpers_on):
    client.post(
        reverse("owner_setup_step", args=["helper"]), {"action": "next", "helper": "no-such"}
    )
    owner.refresh_from_db()
    assert owner.helper == ""
