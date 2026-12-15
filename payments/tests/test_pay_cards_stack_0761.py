"""The One-time payment cards with the Cheapest first (owner, 2026-12-05);
side by side on a wide screen and one above another on a phone since
2026-12-15, like the auto-pay cards ("consistent across all 3 options"). Fictional data; a fake stands in
for Stripe."""

import html
import re
from pathlib import Path

import pytest
from django.core import mail
from django.urls import reverse

from core.scoping import system_access
from payments import hub, saved_bank, sync
from payments.tests.test_saved_bank import _account, _save, _start
from payments.tests.test_saved_bank_costs import _page, _show
from payments.tests.test_stripe import _contact, fake, w  # noqa: F401

pytestmark = pytest.mark.django_db


def _order(page: str) -> list[str]:
    out = []
    for form in re.findall(r'<form[^>]*class="stat pay-method".*?</form>', page, re.S):
        if 'data-testid="pay-saved-bank"' in form:
            out.append("saved")
        else:
            out.append(re.search(r'name="method" value="(\w+)"', form).group(1))
    return out


def _first_card(page: str) -> str:
    return re.search(r'<form[^>]*class="stat pay-method".*?</form>', page, re.S).group(0)


def test_the_cheapest_card_is_first_and_the_cards_sit_side_by_side(client, w):  # noqa: F811
    _show()
    page = _page(client, w["owner"], w["lot"])
    assert _order(page) == ["bank", "debit", "credit"]
    assert 'data-testid="cheapest"' in _first_card(page)
    # Owner 2026-12-15: side by side like the auto-pay cards (one above another on a phone).
    assert '<div class="pay-methods grid grid-3 pay-cards" data-testid="pay-methods">' in page


def test_a_cheapest_saved_bank_moves_to_the_top(client, w):  # noqa: F811
    _save(client, w)
    page = _page(client, w["owner"], w["lot"])
    assert _order(page) == ["saved", "bank", "debit", "credit"]
    assert 'data-testid="cheapest"' in _first_card(page)
    assert page.count('data-testid="cheapest"') == 1


def test_whichever_card_is_cheapest_goes_first_the_rest_keep_their_order():
    class Quote:
        base_cents = 5_000
        options = [
            {"method": "bank", "total_cents": 5_100, "hoa_cost_cents": 40},
            {"method": "debit", "total_cents": 5_000, "hoa_cost_cents": 175},
            {"method": "credit", "total_cents": 5_150, "hoa_cost_cents": 179},
        ]

    cards = hub._pay_options(Quote(), {"usable": False})["pay_cards"]
    assert [c["method"] for c in cards] == ["debit", "bank", "credit"]
    assert [c["cheapest"] for c in cards] == [True, False, False]


def test_the_cards_are_three_across_and_one_per_row_on_a_phone():
    css = (Path(__file__).resolve().parents[2] / "static/css/site.css").read_text()
    assert not re.search(r"\.pay-methods \{[^}]*flex-direction: column", css)
    assert re.search(r"\.grid-3\.pay-cards:has\(> \.stat\) \{ grid-template-columns: minmax\(0, 1fr\)", css)


def test_save_this_bank_is_ticked_by_default(client, w):  # noqa: F811
    # Owner, 2026-12-05: "default to have 'save my bank account' to be on".
    # Unticking still pays without saving (test_saved_bank: save_bank False).
    page = _page(client, w["owner"], w["lot"])
    box = re.search(r'<input type="checkbox" name="save_bank"[^>]*>', page).group(0)
    assert box.endswith(" checked>")
    # Owner 2026-12-15: one short line that never reads like auto-pay.
    assert "Remember this bank for next time</label>" in page
    assert "Only used when you choose it; nothing is taken automatically." in page
    assert "standing debit authorization" not in page


# --- Told when the bank is saved (owner, 2026-12-05: "If I remove the account
# and then save another one, it doesn't appear to prompt me that it's saved") ---


def _status_page(client, checkout) -> str:
    response = client.get(reverse("pay_return", args=[checkout.pk]))
    assert response.status_code == 200
    return html.unescape(response.content.decode())


def _status(page: str) -> str:
    """The save-bank line's text, tags removed."""
    found = re.search(r'data-testid="save-bank-status">(.*?)</p>', page, re.S)
    return re.sub(r"<[^>]+>", "", found.group(1)) if found else ""


def _saved_mail():
    return [m for m in mail.outbox if "Bank account saved for future payments" in m.subject]


def test_the_status_page_and_an_email_say_the_bank_is_saved(
    client,
    w,  # noqa: F811
    django_capture_on_commit_callbacks,
):
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        checkout = _save(client, w)
    assert "Saved for future payments: CHASE ••6789" in _status(_status_page(client, checkout))
    (message,) = _saved_mail()
    assert message.to == [w["owner"].email]
    assert "CHASE ••6789" in message.body and "Remove" in message.body
    assert "replaces" not in message.body


def test_after_remove_a_newly_saved_bank_is_announced_again(
    client,
    w,  # noqa: F811
    django_capture_on_commit_callbacks,
):
    _save(client, w, charges=[w["c1"]])
    client.post(reverse("saved_bank_remove", args=[w["lot"].pk]))
    with system_access("t"):
        assert saved_bank.current(_account(w["lot"]).pk) is None
    mail.outbox.clear()
    checkout = _start(client, w, charges=[w["c2"]])
    w["fake"].pay(checkout.session_id, bank=True, bank_name="CHASE")
    with django_capture_on_commit_callbacks(execute=True):
        page = _status_page(client, checkout)
    assert _status(page).startswith("Saved for future payments: CHASE")
    assert len(_saved_mail()) == 1


def test_a_processing_payment_says_the_bank_is_saved_once_it_clears(
    client,
    w,  # noqa: F811
    django_capture_on_commit_callbacks,
):
    mail.outbox.clear()
    checkout = _start(client, w)
    pi_id, _ = w["fake"].pay(checkout.session_id, bank=True, status="processing")
    with django_capture_on_commit_callbacks(execute=True):
        page = _status_page(client, checkout)
    assert "will be saved for future payments once this payment clears" in _status(page)
    assert _saved_mail() == []
    w["fake"].settle_ach(pi_id)
    with django_capture_on_commit_callbacks(execute=True):
        sync.poll_processing()
        sync.poll_processing()
    assert len(_saved_mail()) == 1
    assert _status(_status_page(client, checkout)).startswith("Saved for future payments")


def test_no_save_message_without_the_tick_or_on_another_persons_page(client, w):  # noqa: F811
    checkout = _start(client, w, save=False)
    w["fake"].pay(checkout.session_id, bank=True, bank_name="CHASE")
    assert 'data-testid="save-bank-status"' not in _status_page(client, checkout)
    saved = _save(client, w, charges=[w["c2"]])
    client.force_login(w["owner_b"])
    assert client.get(reverse("pay_return", args=[saved.pk])).status_code == 404


# --- 0.76.1 review fixes (R-1..R-3) -----------------------------------------------------


def test_under_a_recovery_lock_the_save_box_is_not_offered(client, w, monkeypatch):  # noqa: F811
    """R-1: with the box pre-ticked, a recently recovered payer would be
    refused on a bank payment; the box is not offered and the lock is said."""
    import datetime

    from django.utils import timezone

    from accounts import recovery

    until = timezone.now() + datetime.timedelta(hours=24)
    monkeypatch.setattr(recovery, "locked_until", lambda user: until)
    page = _page(client, w["owner"], w["lot"])
    assert 'name="save_bank"' not in page
    assert 'data-testid="save-bank-locked"' in page
    assert "sign-in was recently recovered" in page
    # Paying by bank still works (nothing to save).
    checkout = _start(client, w, save=False)
    assert checkout.save_bank is False


def test_a_second_save_of_the_same_bank_says_saved(client, w):  # noqa: F811
    """R-2: two "save" payments on their way at once with the same bank; the
    first keeps it, the second finds it already saved (``_keep`` returns the
    existing row) and must not say "not saved"."""
    from payments.models import CheckoutState, PendingCheckout

    second = _start(client, w, charges=[w["c2"]])  # started first, still open
    _save(client, w, charges=[w["c1"]])  # the other one clears and keeps the bank
    with system_access("t"):
        PendingCheckout.objects.filter(pk=second.pk).update(state=CheckoutState.PAID)
        second.refresh_from_db()
    assert saved_bank.save_status(second) == ("saved", "CHASE ••6789")
    # Another person's paid checkout never borrows this account's saved bank.
    with system_access("t"):
        PendingCheckout.objects.filter(pk=second.pk).update(user=w["owner_b"])
        second.refresh_from_db()
    assert saved_bank.save_status(second)[0] == "not_saved"


def test_after_remove_an_old_status_page_says_it_was_saved(client, w):  # noqa: F811
    """R-3: the old payment's page no longer says the bank is saved."""
    checkout = _save(client, w)
    client.post(reverse("saved_bank_remove", args=[w["lot"].pk]))
    text = _status(_status_page(client, checkout))
    assert "is no longer saved" in text and "CHASE ••6789" in text
