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
from core.scoping import system_access

pytestmark = pytest.mark.django_db


def _owner(minutes_ago: int = 24 * 60):
    user = make_member(lots=[LotFactory()])
    joined = timezone.now() - datetime.timedelta(minutes=minutes_ago)
    get_user_model().objects.filter(pk=user.pk).update(date_joined=joined)
    return get_user_model().objects.get(pk=user.pk)


def test_the_wizard_visit_holds_the_item_back_and_the_next_sign_in_shows_it(client):
    from community import owner_setup as wiz
    from community.models import OwnerSetupProgress

    owner = _owner()
    client.force_login(owner)  # signs in, then finishes the wizard in this visit
    for step in (wiz.HOME, wiz.REACH, wiz.PAY, wiz.HELPER, wiz.DONE):
        wiz.mark(owner, step)
    assert checklist.first_visit(owner)
    assert "Finish setting up" not in client.get(reverse("home")).content.decode()
    # Stand-in SIR-1101: a later visit, still signed in (owners stay signed in 90 days).
    later = timezone.now() + datetime.timedelta(hours=checklist.HOLD_HOURS, minutes=1)
    assert not checklist.first_visit(owner, now=later)
    with system_access("t"):
        OwnerSetupProgress.objects.filter(person__user=owner).update(
            finished_at=timezone.now() - datetime.timedelta(hours=checklist.HOLD_HOURS, minutes=1)
        )
    assert not checklist.first_visit(owner)
    # Its name after the setup steps said "all set" (#670).
    assert "More to set up · " in client.get(reverse("home")).content.decode()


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
    # Stand-in SIR-1105: off, even when the getting-started step was skipped.
    with mock.patch("community.checklist.autopay_on", return_value=False):
        page = client.get(reverse("owner_setup_step", args=[wiz.DONE])).content.decode()
    row = page[page.index('data-testid="wizard-done-pay"') :]
    row = row[: row.index("</li>")]
    assert "set it up any time on My account" in row


def test_a_seat_without_a_home_waits_for_the_end_of_setup():
    """Stand-in SIR-1102: a Blank start seats the first board member before the register
    import links their home, so "End their seat" waits for the first setup to end."""
    from core import my_items, setup_mode

    board = make_member(board=True)
    with mock.patch.object(setup_mode, "first_setup", return_value=True):
        titles = [i.title for i in my_items.items_for(board)]
        assert not any(t.startswith("End ") and t.endswith("board seat") for t in titles)
    with mock.patch.object(setup_mode, "first_setup", return_value=False):
        titles = [i.title for i in my_items.items_for(board)]
        assert any(t.startswith("End ") and t.endswith("board seat") for t in titles)


def test_only_the_first_setup_hides_a_seat_without_a_home():
    """Catch-up #416: not setup mode entered or opened again later."""
    from core import setup_mode
    from core.models import SetupModeEvent

    kinds = SetupModeEvent.Kind
    for kind in kinds:
        SetupModeEvent.objects.create(kind=kind)
        assert setup_mode.first_setup() is (kind == kinds.STARTED), kind
    assert setup_mode.on() is False


def test_the_summary_names_a_backup_when_the_owner_has_a_passkey():
    """Stand-in SIR-1104."""
    found = checklist.Checklist(
        [
            checklist.Step("signin", "Add a backup sign-in method", "", "/", False, "Set up"),
            checklist.Step("contact", "Check your contact details", "", "/", False, "Open"),
        ]
    )
    count, line = checklist.summary(found)
    assert count == 2 and "a backup sign-in" in line and "a passkey" not in line
    # An optional step is never counted: it would not keep the item either (#431 BUG-004).
    found.steps.append(
        checklist.Step("sms", "Text alerts", "", "/", False, "Set up", optional=True)
    )
    assert checklist.summary(found) == (count, line)


# --- Owner 2026-12-21: "There needs to be an ability to pay, that's the most important
# piece" / "setup payment and not surpress it to future activities". ---------------------------


@pytest.fixture
def payable():
    from core import features
    from core.policy import SYSTEM

    features.set_feature("autopay", True, actor=SYSTEM)  # the page's own feature gate
    with mock.patch("payments.services.online_payments_enabled", return_value=True):
        yield


def _titles(owner):
    from core.my_items import items_for

    return [i.title for i in items_for(owner)]


def test_set_up_payments_shows_at_once_and_is_never_held_or_hidden(client, payable):
    from community import owner_setup as wiz
    from community.models import HelpMark

    owner = _owner()
    for step in (wiz.HOME, wiz.REACH, wiz.PAY, wiz.HELPER, wiz.DONE):
        wiz.mark(owner, step)  # Paying skipped in the wizard
    assert checklist.first_visit(owner)
    url = checklist.payment_url(owner)
    assert url.startswith("/") and "Set up payments" in _titles(owner)
    assert not any(t.startswith("Finish setting up") for t in _titles(owner))  # held back
    client.force_login(owner)
    page = client.get(reverse("home")).content.decode()
    assert "Set up payments" in page and f'href="{url}"' in page
    # Not now, Don't show again and a skipped getting-started step leave it in place.
    checklist.mark(
        owner, HelpMark.Kind.DISMISSED, checklist.SNOOZE + timezone.localdate().isoformat()
    )
    checklist.mark(owner, HelpMark.Kind.DISMISSED, checklist.ALL)
    checklist.mark(owner, HelpMark.Kind.DISMISSED, "autopay")
    assert "Set up payments" in _titles(owner)


def test_set_up_payments_goes_once_automatic_payments_are_on(payable):
    owner = _owner()
    with mock.patch("community.checklist._autopay_offer", return_value=([1], True)):
        assert checklist.payment_url(owner) == ""
        assert "Set up payments" not in _titles(owner)
    with mock.patch("community.checklist._autopay_offer", return_value=None):
        assert checklist.payment_url(owner) == ""


def test_a_bank_account_waiting_for_verification_counts_as_set_up(payable):
    """Stand-in SIR-501: no second set-up while the first waits for the bank's check."""
    owner = _owner()
    assert checklist.payment_url(owner)
    waiting = mock.Mock(exists=mock.Mock(return_value=True))
    with mock.patch("payments.models.AutopaySetup.objects.filter", return_value=waiting):
        assert checklist.payment_url(owner) == ""


def test_finish_setting_up_leaves_payments_to_their_own_item():
    found = checklist.Checklist(
        [
            checklist.Step("autopay", "Pay automatically", "", "/", False, "Set up", optional=True),
            checklist.Step("contact", "Check your contact details", "", "/", False, "Open"),
        ]
    )
    count, line = checklist.summary(found)
    assert count == 1 and "automatic payments" not in line
    only_pay = checklist.Checklist([found.steps[0]])
    assert not checklist.finish_shows(only_pay)


def test_the_done_page_offers_set_up_payments_when_paying_was_skipped(client, payable):
    from community import owner_setup as wiz

    owner = _owner()
    for step in (wiz.HOME, wiz.REACH, wiz.PAY):
        wiz.mark(owner, step)
    client.force_login(owner)
    page = client.get(reverse("owner_setup_step", args=[wiz.DONE])).content.decode()
    assert 'data-testid="wizard-done-setup-pay"' in page
    assert f'href="{checklist.payment_url(owner)}"' in page
