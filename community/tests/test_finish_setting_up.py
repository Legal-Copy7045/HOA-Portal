"""Owner 2026-12-21 ("as frictionless as possible ... delay some of the messages to a
later sign-in"): one Finish setting up item for what is left, held back in the session
that signing up starts; Not now hides it for 30 days; the statement email's autopay line
goes only to homes without autopay; a skipped Paying step earns no check mark."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from community import checklist
from community.tests.factories import LotFactory, make_member

pytestmark = pytest.mark.django_db


def _owner(minutes_ago: int = 24 * 60):
    user = make_member(lots=[LotFactory()])
    joined = timezone.now() - datetime.timedelta(minutes=minutes_ago)
    get_user_model().objects.filter(pk=user.pk).update(date_joined=joined)
    return get_user_model().objects.get(pk=user.pk)


def test_the_wizard_visit_holds_the_item_back_and_the_next_sign_in_shows_it(client):
    from community import owner_setup as wiz

    owner = _owner()
    client.force_login(owner)  # signs in, then finishes the wizard in this visit
    for step in (wiz.HOME, wiz.REACH, wiz.PAY, wiz.HELPER, wiz.DONE):
        wiz.mark(owner, step)
    owner = get_user_model().objects.get(pk=owner.pk)
    assert checklist.first_visit(owner)
    assert "Finish setting up" not in client.get(reverse("home")).content.decode()
    client.logout()
    client.force_login(owner)  # the next sign-in
    owner = get_user_model().objects.get(pk=owner.pk)
    assert not checklist.first_visit(owner)
    assert "Finish setting up · " in client.get(reverse("home")).content.decode()


def test_no_wizard_no_hold():
    assert not checklist.first_visit(_owner())


def test_owners_see_one_item_and_no_backup_to_do(client):
    from core.my_items import items_for

    owner = _owner()
    titles = [i.title for i in items_for(owner)]
    assert "Add a backup sign-in method" not in titles
    count, line = checklist.summary(checklist.for_user(owner))
    assert count >= 1 and line[0].isupper()
    assert line.startswith("Your contact details")  # set-up steps lead, a passkey later


def test_a_snooze_key_from_another_shape_is_ignored(client):
    owner = _owner()
    from community.models import HelpMark

    checklist.mark(owner, HelpMark.Kind.DISMISSED, checklist.SNOOZE + "not-a-date")
    assert not checklist.snoozed(owner)


def test_statement_email_names_autopay_only_for_homes_without_it():
    from payments import services

    with (
        mock.patch("payments.services.autopay_on", return_value=True),
        mock.patch("payments.services.checks_accepted", return_value=False),
    ):
        without = services.email_pay_lines(pay_link="https://x.example/", online=True)
        with_it = services.email_pay_lines(
            pay_link="https://x.example/", online=True, has_autopay=True
        )
    assert services.AUTOPAY_LINE in without
    assert services.AUTOPAY_LINE not in with_it


def test_a_skipped_paying_step_has_no_check_mark(client):
    from community import owner_setup as wiz

    owner = _owner()
    for step in (wiz.HOME, wiz.REACH, wiz.PAY):
        wiz.mark(owner, step)
    client.force_login(owner)
    with mock.patch("community.newcomer.payment_link", return_value="/account/"):
        page = client.get(reverse("owner_setup_step", args=[wiz.DONE])).content.decode()
    row = page[page.index('data-testid="wizard-done-pay"') :]
    row = row[: row.index("</li>")]
    assert "set it up any time on My account" in row
