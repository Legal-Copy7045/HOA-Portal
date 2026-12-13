"""My account payment panel (owner, 2026-12-05; Monday list item 7):
a saved bank the payer may use is shown alone, the other ways behind
"Choose other payment methods" (no scripts needed); the separate "Saved
bank: ... (saved by you ...)" line is gone and Remove sits in the saved-bank
card; automatic payments read "Autopay: Monthly", "Autopay: Yearly" (green)
or "Autopay: Off" (red). Fictional data; a fake stands in for Stripe."""

import html
import re

import pytest
from django.urls import reverse

from payments import hub
from payments.tests.test_autopay import _enrol as enrol_monthly
from payments.tests.test_autopay import _fresh
from payments.tests.test_saved_bank import _events, _save
from payments.tests.test_saved_bank_costs import _page
from payments.tests.test_stripe import _contact, fake, w  # noqa: F401

pytestmark = pytest.mark.django_db


def _saved_card(page: str) -> str:
    return re.search(
        r'<form[^>]*class="stat pay-method" data-testid="pay-saved-bank">.*?</form>', page, re.S
    ).group(0)


def _others(page: str) -> str:
    found = re.search(r'<details class="pay-other-methods".*?</details>', page, re.S)
    return found.group(0) if found else ""


# --- 7a: the saved bank alone, the others behind "Choose other payment methods" ---------------


def test_a_usable_saved_bank_is_shown_alone_with_the_others_behind_a_disclosure(client, w):  # noqa: F811
    _save(client, w)
    page = _page(client, w["owner"], w["lot"])
    card = _saved_card(page)
    assert "Pay $50.00 from CHASE ••6789" in card
    others = _others(page)
    assert "<summary>Choose other payment methods</summary>" in others
    # The other ways are all there, closed by default (no "open"), no scripts.
    assert '<details class="pay-other-methods" data-testid="pay-other-methods">' in others
    for method in ("bank", "debit", "credit"):
        assert f'name="method" value="{method}"' in others
    # The saved card comes first and is not repeated inside the disclosure.
    assert page.index('data-testid="pay-saved-bank"') < page.index("pay-other-methods")
    assert 'data-testid="pay-saved-bank"' not in others
    assert page.count('data-testid="cheapest"') == 1


def test_without_a_saved_bank_every_card_is_shown_as_before(client, w):  # noqa: F811
    page = _page(client, w["owner"], w["lot"])
    assert 'data-testid="pay-other-methods"' not in page
    assert "Choose other payment methods" not in page
    assert 'data-testid="pay-saved-bank"' not in page
    for method in ("bank", "debit", "credit"):
        assert f'name="method" value="{method}"' in page


def test_hub_splits_the_saved_card_from_the_others():
    class Quote:
        base_cents = 5_000
        options = [
            {"method": "bank", "total_cents": 5_000, "hoa_cost_cents": 40},
            {"method": "debit", "total_cents": 5_000, "hoa_cost_cents": 175},
            {"method": "credit", "total_cents": 5_150, "hoa_cost_cents": 179},
        ]

    out = hub._pay_options(Quote(), {"usable": True})
    assert out["saved_card"]["method"] == hub.SAVED_BANK
    assert [c["method"] for c in out["other_cards"]] == ["bank", "debit", "credit"]
    unusable = hub._pay_options(Quote(), {"usable": False})
    assert unusable["saved_card"] is None and unusable["other_cards"] == unusable["pay_cards"]
    empty = hub._pay_options(None, None)
    assert empty["saved_card"] is None and empty["other_cards"] == []


# --- 7b: no separate "saved by you" line; Remove inside the card, still confirmed -----------


def test_the_saved_by_you_line_is_gone_and_remove_is_in_the_card(client, w):  # noqa: F811
    _save(client, w)
    page = _page(client, w["owner"], w["lot"])
    assert "saved by you" not in page
    assert '<div class="saved-bank" data-testid="saved-bank">' not in page
    card = _saved_card(page)
    form_id = f"{hub.anchor(w['lot'].pk)}-remove-bank"
    assert f'form="{form_id}"' in card and 'data-testid="saved-bank-remove"' in card
    assert "Remove saved bank" in card
    # The remove form is outside the card (forms never nest) and still confirms.
    remove = re.search(rf'<form[^>]*id="{form_id}"[^>]*>', page).group(0)
    assert f'action="{reverse("saved_bank_remove", args=[w["lot"].pk])}"' in remove
    assert 'data-confirm="Remove the saved bank account?' in remove
    assert page.count('data-testid="saved-bank-remove"') == 1


def test_remove_from_the_card_removes_it(client, w):  # noqa: F811
    _save(client, w)
    client.force_login(w["owner"])
    response = client.post(reverse("saved_bank_remove", args=[w["lot"].pk]))
    assert response.status_code == 302
    assert _events()[-1].kind == "removed"
    page = _page(client, w["owner"], w["lot"])
    assert 'data-testid="pay-saved-bank"' not in page and "pay-other-methods" not in page
    assert "-remove-bank" not in page


def test_the_amount_step_names_the_saved_bank_with_remove(client, w):  # noqa: F811
    # Before the cards (no quote yet) the payer can still see and remove it.
    _save(client, w)
    client.force_login(w["owner"])
    page = html.unescape(client.get(hub.option_url(w["lot"].pk, hub.PAY)).content.decode())
    line = re.search(r'<p class="small saved-bank" data-testid="saved-bank">.*?</p>', page, re.S)
    assert line and "CHASE ••6789" in line.group(0) and "Remove saved bank" in line.group(0)
    assert "saved by you" not in page


def test_another_payer_keeps_a_short_line_with_remove_and_no_pay_card(client, w):  # noqa: F811
    _save(client, w)
    authorized = _contact(w["lot"], "authorized")
    page = _page(client, authorized, w["lot"])
    line = re.search(r'<div class="saved-bank" data-testid="saved-bank">.*?</div>', page, re.S)
    assert line and "saved by another payer of this home" in line.group(0)
    assert 'data-testid="saved-bank-remove"' in line.group(0)
    assert 'data-testid="pay-saved-bank"' not in page and "pay-other-methods" not in page
    for method in ("bank", "debit", "credit"):
        assert f'name="method" value="{method}"' in page


def test_another_owner_never_sees_the_saved_bank_or_its_remove_form(client, w):  # noqa: F811
    _save(client, w)
    page = _page(client, w["owner_b"], w["other_lot"])
    assert "CHASE" not in page and "pay-other-methods" not in page
    assert reverse("saved_bank_remove", args=[w["lot"].pk]) not in page
    # B's own address for A's home opens nothing (out of scope).
    client.force_login(w["owner_b"])
    other = client.get(hub.option_url(w["lot"].pk, hub.PAY, all=1)).content.decode()
    assert "CHASE" not in other and "-remove-bank" not in other
    response = client.post(reverse("saved_bank_remove", args=[w["lot"].pk]))
    assert response.status_code == 404


def test_a_view_only_contact_sees_no_payment_panel_or_remove(client, w):  # noqa: F811
    _save(client, w)
    viewer = _contact(w["lot"], "view_only")
    client.force_login(viewer)
    page = client.get(reverse("my_account")).content.decode()
    assert 'data-testid="make-payment"' not in page and "-remove-bank" not in page


# --- 7c: Autopay: Monthly / Yearly (green) or Off (red) --------------------------------------


def _chip_line(client, user) -> tuple[str, str]:
    client.force_login(user)
    page = client.get(reverse("my_account")).content.decode()
    line = re.search(r'<p class="autopay-line" data-testid="autopay-line">(.*?)</p>', page, re.S)
    return (line.group(1) if line else ""), page


def test_autopay_off_reads_off_in_red_as_text(client, aw):
    line, _ = _chip_line(client, aw["owner"])
    assert '<span class="status tone-danger" data-testid="autopay-chip">Autopay: Off</span>' in line
    assert ">On<" not in line


def test_autopay_monthly_and_yearly_read_their_schedule_in_green(client, aw):
    lot = aw["lot"]
    enrol_monthly(client, aw, "card")
    line, _ = _chip_line(client, aw["owner"])
    assert (
        '<span class="status tone-success" data-testid="autopay-chip">Autopay: Monthly</span>'
        in line
    )
    # The panel's own status chip says the same.
    _fresh(client, aw["owner"])
    panel = client.get(hub.option_url(lot.pk, hub.MONTHLY)).content.decode()
    assert 'data-testid="autopay-chip">Autopay: Monthly</span>' in panel
    assert 'class="status tone-success">On</span>' not in panel
    # The annual option offers the switch with the same chip.
    annual = client.get(hub.option_url(lot.pk, hub.ANNUAL)).content.decode()
    switch = re.search(r'<p data-testid="autopay-switch">.*?</p>', annual, re.S).group(0)
    assert "Autopay: Monthly" in switch
    client.post(
        reverse("autopay_schedule", args=[lot.pk]),
        {"schedule": "annual", "annual_month": "6", "authorize": "1"},
    )
    line, _ = _chip_line(client, aw["owner"])
    assert 'tone-success" data-testid="autopay-chip">Autopay: Yearly</span>' in line
    assert "Paying once a year in June" in line
    panel = client.get(hub.option_url(lot.pk, hub.ANNUAL)).content.decode()
    assert 'data-testid="autopay-chip">Autopay: Yearly</span>' in panel


def test_the_autopay_line_is_the_same_for_every_contact_and_never_another_homes(client, aw):
    enrol_monthly(client, aw, "card")
    owner_line, _ = _chip_line(client, aw["owner"])
    for kind in ("authorized", "view_only"):
        line, _ = _chip_line(client, _contact(aw["lot"], kind))
        assert line == owner_line
    # Owner B's home has no automatic payments: Off, never A's Monthly.
    line, page = _chip_line(client, aw["owner_b"])
    assert "Autopay: Off" in line and "Autopay: Monthly" not in page


# --- 8: the dashboard says "Pay now" only while something is not covered -------------------


def _balance_card(client, user) -> str:
    client.force_login(user)
    response = client.get(reverse("home"))
    assert response.status_code == 200
    page = response.content.decode()
    return page.split('data-testid="owner-balance"', 1)[1].split("</section>", 1)[0]


def _pay_by_check(aw, cents):
    from django.utils import timezone

    from ledger import services as ledger

    ledger.record_payment(
        lot=aw["lot"],
        amount_cents=cents,
        received_on=timezone.localdate(),
        reference="3001",
        actor=aw["board"],
    )


def test_dashboard_my_account_while_the_credit_does_not_cover_the_next_payment(client, aw):
    # $150.00 open, paid by check with $50.00 over: a $50.00 credit, and the
    # next $200.00 dues are not covered. Nothing is owed now, so the call to
    # action is My account, not Pay now (owner 2026-12-13).
    _pay_by_check(aw, 20_000)
    card = _balance_card(client, aw["owner"])
    assert "$50.00 credit" in card
    assert 'data-testid="owner-pay-now"' not in card
    assert ">My account</a>" in card and 'data-testid="owner-see-account"' in card


def test_dashboard_my_account_when_the_credit_covers_the_next_payment(client, aw):
    _pay_by_check(aw, 15_000 + 25_000)  # a $250.00 credit covers the $200.00 dues
    card = _balance_card(client, aw["owner"])
    assert "Your credit covers it." in card
    assert 'data-testid="owner-pay-now"' not in card and "Pay now" not in card
    assert (
        f'<a class="btn secondary owner-big-btn" href="{reverse("my_account")}" '
        'data-testid="owner-see-account">My account</a>'
    ) in card


def test_dashboard_pay_now_when_something_is_due(client, aw):
    card = _balance_card(client, aw["owner"])
    assert "You owe $150.00." in card and 'data-testid="owner-see-account"' not in card


def test_dashboard_balance_is_only_ones_own(client, aw):
    _pay_by_check(aw, 15_000 + 25_000)
    card = _balance_card(client, aw["owner_b"])
    assert "$250.00 credit" not in card and "You owe $70.00." in card


def test_owner_balances_buttons_by_coverage(aw):
    import datetime
    from types import SimpleNamespace

    from core import dashboard_zones as zones

    lot = aw["lot"]
    home = {"lot": lot, "balance": -4_000, "pay_now": "", "pay_ahead": "/pay/ahead/"}
    jan = datetime.date(2027, 1, 1)
    uncovered = SimpleNamespace(amount_cents=18_500, due_on=jan, covered_by_credit=False)
    covered = SimpleNamespace(amount_cents=3_000, due_on=jan, covered_by_credit=True)
    owner = aw["owner"]
    (row,) = zones.owner_balances(owner, [{**home, "next": uncovered}], [])
    assert row["pay_url"] == "" and row["account_url"] == reverse("my_account")
    (row,) = zones.owner_balances(owner, [{**home, "next": covered}], [])
    assert row["pay_url"] == "" and row["account_url"] == reverse("my_account")
    assert row["account_label"] == "My account"
    (row,) = zones.owner_balances(owner, [{**home, "balance": 0, "next": None}], [])
    assert row["pay_url"] == "" and row["account_label"] == "My account"
    # Nothing owed and the next payment not covered: still "My account"
    # (owner 2026-12-13), never a Pay button.
    (row,) = zones.owner_balances(owner, [{**home, "balance": 0, "next": uncovered}], [])
    assert row["pay_url"] == "" and row["account_label"] == "My account"
    (row,) = zones.owner_balances(
        owner, [{**home, "balance": 0, "next": uncovered, "pay_ahead": ""}], []
    )
    assert row["pay_url"] == "" and row["account_url"] == reverse("my_account")
