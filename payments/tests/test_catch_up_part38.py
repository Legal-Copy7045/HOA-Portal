"""Catch-up 0.179.6: a pay code that an owner's sign-up ended says so (owner 2026-12-24).
Fictional data only."""

from __future__ import annotations

import datetime
from types import SimpleNamespace

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from core.models import FeatureSetting
from payments import pay_codes
from payments.models import StatementPayCode
from payments.tests.test_pay_codes import _checkouts, _no_login, _open
from payments.tests.test_stripe import w as w

pytestmark = pytest.mark.django_db

SAYS = "an owner of the home now has an account"
SIGN_IN = "Sign in to pay"


@pytest.fixture
def raw(w):
    FeatureSetting.objects.create(key=pay_codes.FEATURE, enabled=True)
    _no_login(w)
    return pay_codes.issue(w["lot"])


def _sign_up(w):
    get_user_model().objects.filter(pk=w["owner"].pk).update(is_active=True)


def _typed(client, code):
    return client.post(reverse("pay_code"), {"code": code})


@pytest.mark.parametrize("ask", [_typed, _open])
def test_a_code_ended_by_a_sign_up_offers_to_sign_in(client, w, raw, ask):
    _sign_up(w)
    page = ask(client, raw).content.decode()
    assert SAYS in page and SIGN_IN in page
    assert f"{reverse('account_login')}?next={reverse('pay_start')}" in page
    assert "Check it against your latest statement" not in page
    assert w["lot"].street_address not in page  # nothing about the home or who signed up
    assert pay_codes.SESSION_KEY not in client.session


@pytest.mark.parametrize("ask", [_typed, _open])
@pytest.mark.parametrize("why", ["wrong", "expired", "canceled", "sold", "someone_left"])
def test_any_other_code_never_tells_that_the_home_has_an_account(
    client, w, raw, ask, why, monkeypatch
):
    _sign_up(w)
    rows = StatementPayCode.objects.unscoped("test")
    if why == "wrong":
        raw = pay_codes.issue(w["lot"])[:-1] + "2"
        rows.all().delete()
    elif why == "expired":
        rows.update(expires_at=timezone.now() - datetime.timedelta(minutes=1))
    elif why == "canceled":
        rows.update(revoked_at=timezone.now())
    elif why == "sold":
        monkeypatch.setattr("ledger.accounts.current_account_id", lambda lot_id: 0)
    else:
        monkeypatch.setattr(pay_codes, "_someone_left_since", lambda row: True)
    page = ask(client, raw).content.decode()
    assert SAYS not in page and SIGN_IN not in page
    assert "Check it against your latest statement" in page


def test_an_owner_who_signs_up_while_the_page_is_open_is_told_once(client, w, raw):
    _open(client, raw)
    _sign_up(w)
    page = client.post(reverse("pay_guest"), {"method": "bank"}, follow=True).content.decode()
    assert SAYS in page and SIGN_IN in page
    assert _checkouts() == []
    assert SAYS not in client.get(reverse("pay_code")).content.decode()


def test_a_working_code_still_opens_the_pay_page(client, w, raw):
    assert reverse("pay_guest") in _open(client, raw)["Location"]
    assert not pay_codes.signed_up_instead(raw)


def test_coming_back_from_paying_says_nothing_later_about_another_code(client, w, raw):
    _open(client, raw)
    _sign_up(w)
    here = SimpleNamespace(session=dict(client.session))
    assert pay_codes.from_session(here, tell=False) is None  # as the return page asks
    assert not pay_codes.signed_up_meanwhile(here)
