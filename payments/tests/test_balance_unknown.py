"""Before the opening balances are loaded the portal states no balance in writing
(D-BALANCE-UNKNOWN, go-live rehearsal 2026-12-27). Fictional data only."""

from __future__ import annotations

import datetime

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from community import services as community
from community.tests.test_transfer_flow import BUYER_EMAIL, _consent, _walk
from community.tests.test_transfer_flow import w as sale  # noqa: F401
from core.policy import SYSTEM
from ledger import letters, opening_import, resale, services
from ledger.tests.test_payoff_page import _ask, _rules_before_0870, home  # noqa: F401
from ledger.tests.test_payoff_page import w as home_w  # noqa: F401
from payments import opening_hold

pytestmark = pytest.mark.django_db
CITE = "Board resolution 2027-02 (test)"


def _rule(key, value):
    community.set_rule(key=key, value=value, citation=CITE, actor=SYSTEM)


def _first_charge_ahead():
    _rule("golive.first_charge_on", f"{timezone.localdate() + datetime.timedelta(days=30)}")


def test_the_balance_is_unknown_until_loaded_or_recorded_as_none(sale):  # noqa: F811
    lot = sale["lot"].pk
    assert not opening_hold.balance_unknown(lot)  # no first charge on record, not live
    _first_charge_ahead()
    assert opening_hold.balance_unknown(lot)
    _rule("golive.no_opening_balances", "true")
    assert not opening_hold.balance_unknown(lot)


def test_a_live_portal_without_a_first_charge_date_does_not_know_it(sale, settings):  # noqa: F811
    settings.DEPLOYMENT_STAGE = settings.ENVIRONMENT = "production"
    settings.SEED_DEMO_ALLOWED = False
    settings.EMAIL_REDIRECT_ALL_TO = ""
    lot = sale["lot"].pk
    assert opening_hold.balance_unknown(lot)
    _rule("dues.monthly_cents", "4000")  # a month posted by hand loads no old balance
    today = timezone.localdate()
    services.post_monthly_assessments(year=today.year, month=today.month, actor=sale["board"])
    assert opening_hold.balance_unknown(lot)
    _rule("golive.no_opening_balances", "true")
    assert not opening_hold.balance_unknown(lot)


def test_the_sellers_notice_states_no_balance(
    client,
    sale,  # noqa: F811
    django_capture_on_commit_callbacks,
):
    _consent(sale["seller_person"])
    _first_charge_ahead()
    review, _ = _walk(
        client, sale, owners=[BUYER_EMAIL], capture=django_capture_on_commit_callbacks
    )
    assert "transfer-balance-unknown" in review
    (notice,) = [m for m in mail.outbox if m.to == [sale["seller"].email]]
    assert "nothing is owed" not in notice.body and not notice.attachments
    assert "doesn't state your balance" in notice.body
    lot = sale["lot"].pk
    done = client.get(reverse("lot_transfer_done", args=[lot])).content.decode()
    assert "done-statement" not in done
    assert not [m for m in mail.outbox if "settlement statement" in m.body.lower()]
    assert client.get(reverse("lot_transfer_statement", args=[lot])).status_code == 404
    # Said in My history too.
    client.force_login(sale["seller"])
    page = client.get(reverse("my_history")).content.decode()
    assert "Nothing is owed" not in page and "from before the portal aren" in page


def test_no_payoff_page_or_certificate_says_nothing_is_owed(home):  # noqa: F811
    obj = _ask(home)
    assert resale.BALANCE_FIRST not in resale.issue_problems(obj)
    _first_charge_ahead()
    assert resale.BALANCE_FIRST in resale.issue_problems(obj)
    _rule("golive.no_opening_balances", "true")
    assert resale.BALANCE_FIRST not in resale.issue_problems(obj)


def test_an_account_statement_says_that_old_balances_are_missing(sale):  # noqa: F811
    def words():
        paras, _ = letters.statement_paragraphs(sale["lot"])
        return " ".join(str(p) for p in paras)

    assert "Nothing to pay. Thank you." in words()
    _first_charge_ahead()
    assert "Nothing to pay. Thank you." not in words()
    assert "aren't loaded yet" in words()


def test_a_home_left_out_of_the_load_stays_unknown(sale, monkeypatch):  # noqa: F811
    lot, other = sale["lot"].pk, sale["other"].pk
    monkeypatch.setattr(opening_import, "loaded_lot_ids", lambda: {other})
    monkeypatch.setattr(opening_hold, "_left_out_lot_ids", lambda: {lot})
    assert opening_hold.balance_unknown(lot)
    assert not opening_hold.balance_unknown(other)
