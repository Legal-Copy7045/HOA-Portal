"""Owner help "Switching to the portal" (owner, 2026-12-01): set up the new
way to pay first, then stop the old one; bank bill pay; the old management
company's drafts; an old card on file; paying once, automatic payments and
turning them off (the labels My account shows); a check paragraph only while
checks are accepted; the go-live grace period when one is recorded. No
script or command names. Owners and staff see it; tenants do not."""

from __future__ import annotations

import datetime
import html
import re

import pytest
from django.urls import reverse
from django.utils import timezone

from community import help as helpdocs
from community import services as community
from community.tests.factories import LotFactory, make_member
from core.models import FeatureSetting
from core.policy import SYSTEM

pytestmark = pytest.mark.django_db
URL = reverse("help_topic", args=["switching-to-the-portal"])


@pytest.fixture
def w():
    lot = LotFactory()
    return {"owner": make_member(lots=[lot]), "board": make_member(board=True)}


@pytest.fixture
def online(settings):
    settings.PAYMENTS_PROVIDER = "stripe"
    settings.STRIPE_SECRET_KEY = "rk_test_" + "K" * 24
    settings.DEPLOYMENT_STAGE = "poc"
    for key in ("online_payments", "autopay"):
        FeatureSetting.objects.update_or_create(key=key, defaults={"enabled": True})


def _page(client, user) -> str:
    client.force_login(user)
    response = client.get(URL)
    assert response.status_code == 200
    return html.unescape(response.content.decode())


def test_owners_and_the_board_see_it_and_it_is_listed_on_help(client, w):
    page = _page(client, w["owner"])
    assert "Switching to the portal" in page
    assert "First set up the new way, then stop the old one" in page
    assert "Bill pay" in page and "old management company" in page
    assert "refunded to you or credited to your account" in page
    assert "card numbers are never copied" in page
    assert URL in client.get(reverse("help")).content.decode()
    assert "Switching to the portal" in _page(client, w["board"])


def test_tenants_do_not_see_it(client, w):
    from community.models import Account, Person
    from community.services import add_account_contact
    from core.scoping import system_access

    lot = LotFactory()
    make_member(lots=[lot])
    tenant = make_member()
    with system_access("t"):
        account = Account.objects.get(lot=lot, closed_on__isnull=True)
        person = Person.objects.get(user=tenant)
    add_account_contact(account, person=person, kind="tenant", actor=SYSTEM)
    client.force_login(tenant)
    assert client.get(URL).status_code == 404


def test_pay_once_autopay_and_turning_it_off_use_my_accounts_labels(client, w, online):
    page = _page(client, w["owner"])
    for label in (
        "Make a one-time payment",
        "Set up monthly auto-pay",
        "Set up annual auto-pay",
        "Monthly auto-pay: on (change or stop)",
        "Turn off automatic payments",
        "Change the payment method or turn automatic payments off",
    ):
        assert label in page, label
    # The labels really are the ones My account shows.
    from pathlib import Path

    from django.conf import settings

    template = (Path(settings.BASE_DIR) / "templates/payments/_make_payment.html").read_text()
    assert "Turn off automatic payments" in template
    assert "Change the payment method or turn automatic payments off" in template
    from payments import hub

    assert hub._button(hub.PAY, None) == "Make a one-time payment"
    assert hub._button(hub.MONTHLY, None) == "Set up monthly auto-pay"
    on = {"status": "on", "schedule": hub.MONTHLY}
    assert hub._button(hub.MONTHLY, on) == "Monthly auto-pay: on (change or stop)"


def test_check_paragraph_only_while_checks_are_accepted(client, w, online):
    assert "Paying by check" not in _page(client, w["owner"])
    community.set_rule(
        key="payments.accept_checks", value="yes", citation="Board resolution", actor=SYSTEM
    )
    assert "Paying by check" in _page(client, w["owner"])


def test_without_online_payments_checks_are_explained_and_no_pay_buttons(client, w):
    page = _page(client, w["owner"])
    assert "Paying by check" in page and "Make a one-time payment" not in page


def test_the_grace_period_is_explained_when_recorded(client, w):
    today = timezone.localdate()
    end = today + datetime.timedelta(days=30)
    for key, day in (("golive.grace_start", today), ("golive.grace_end", end)):
        community.set_rule(key=key, value=day.isoformat(), citation="Res. 2026-12", actor=SYSTEM)
    page = _page(client, w["owner"])
    assert "If you owe a balance from before" in page
    assert f"{end:%B} {end.day}, {end.year} (Res. 2026-12)" in page


def test_the_grace_period_covering_every_charge_is_explained(client, w):
    today = timezone.localdate()
    end = today + datetime.timedelta(days=60)
    for key, value in (
        ("golive.grace_start", today.isoformat()),
        ("golive.grace_end", end.isoformat()),
        ("golive.grace_all_charges", "true"),
    ):
        community.set_rule(key=key, value=value, citation="Res. 2027-03", actor=SYSTEM)
    page = _page(client, w["owner"])
    assert "No late fees while you switch" in page
    assert "If you owe a balance from before" not in page
    assert "including the monthly charges made in that time" in page


def test_no_script_or_command_names(w, online):
    topic = helpdocs.BY_SLUG["switching-to-the-portal"]
    text = helpdocs.plain_text(topic)
    assert not re.search(r"\.sh\b|\.py\b|manage\.py|sudo|docker|systemctl|\$ ", text)


def test_search_finds_it_for_owners(w):
    from core import search

    hits = [
        r.title
        for group in search.search(w["owner"], "bill pay")
        if group.area.key == "help"
        for r in group.results
    ]
    assert "Switching to the portal" in hits
