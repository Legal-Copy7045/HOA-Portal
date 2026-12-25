"""Make a Payment on My account (owner, 2026-11-29: "pay up to a year ahead;
one payments page with three options"). A fake stands in for api.stripe.com:
nothing here reaches the network."""

import datetime
import html
import re

import pytest
from django.urls import reverse
from django.utils import timezone

from community import services as community
from community.models import Role
from community.tests.factories import days_ago, make_member
from core.money import format_cents
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import allocation
from ledger import services as ledger
from ledger.models import LedgerEntry
from payments import autopay, hub, stripe_api
from payments import checkout as flow
from payments.models import AutopaySetup, CheckoutState, PendingCheckout, SetupState
from payments.tests.test_autopay import _enrol as enrol_monthly
from payments.tests.test_autopay import _fresh
from payments.tests.test_autopay import _start as start_autopay
from payments.tests.test_stripe import _contact

pytestmark = pytest.mark.django_db

YEAR = 12 * 20_000  # the aw world's dues: $200.00 a month


def _hub(client, lot, option, **extra):
    query = {"option": option, "home": lot.pk, **extra}
    return client.get(reverse("my_account"), query)


def _section(page: str, testid: str) -> str:
    match = re.search(rf'data-testid="{testid}".*?</section>', page, re.S)
    return html.unescape(match.group(0)) if match else ""


def _pay_off(aw):
    ledger.record_payment(
        lot=aw["lot"],
        amount_cents=15_000,
        received_on=timezone.localdate(),
        reference="1001",
        actor=aw["board"],
    )
    assert flow.payable_cents(aw["lot"].pk) == 0


def _checkouts():
    with system_access("t"):
        return list(PendingCheckout.objects.order_by("id"))


# --- The three options -------------------------------------------------------------------


def test_owner_sees_make_a_payment_with_three_options(client, aw):
    client.force_login(aw["owner"])
    page = client.get(reverse("my_account")).content.decode()
    assert "<h3>Make a payment</h3>" in page
    for label, option in (
        ("Make a one-time payment", "pay"),
        ("Set up monthly auto-pay", "monthly"),
        ("Set up annual auto-pay", "annual"),
    ):
        assert label in page
        assert hub.option_url(aw["lot"].pk, option).replace("&", "&amp;") in page
    # Nothing is open until an option is chosen; the old section is gone.
    assert 'data-testid="one-time"' not in page and "Pay assessments automatically" not in page
    page = _hub(client, aw["lot"], "pay").content.decode()
    assert 'data-testid="one-time"' in page and 'aria-current="true"' in page
    # The amount step (owner 2026-12-15): where the account stands, then the amount box.
    assert "Balance due: <strong>$150.00</strong>" in page and "Next: choose how to pay" in page


def test_the_options_stack_on_phones_with_44px_targets():
    from pathlib import Path

    css = Path("static/css/site.css").read_text()
    assert (
        ".make-payment-options .btn {" in css
        and "min-height: 44px" in css.split(".make-payment-options .btn {")[1].split("}")[0]
    )
    assert (
        "@media (max-width: 640px) { .make-payment-options { grid-template-columns: "
        "minmax(0, 1fr); } }" in css
    )


def test_old_addresses_redirect_to_the_option(client, aw):
    lot = aw["lot"].pk
    client.force_login(aw["owner"])
    response = client.get(reverse("pay_online", args=[lot]))
    assert response.status_code == 302
    assert response["Location"] == hub.option_url(lot, "pay", all=1)
    response = client.get(reverse("pay_online", args=[lot]) + "?choose=1")
    assert response["Location"] == hub.option_url(lot, "pay", choose=1)
    response = client.get(reverse("pay_start"))
    assert response["Location"] == hub.option_url(lot, "pay", all=1)
    _fresh(client, aw["owner"])
    response = client.get(reverse("autopay", args=[lot]))
    assert response.status_code == 302 and response["Location"] == hub.option_url(lot, "monthly")
    # The annual schedule in use opens the annual option.
    _fresh(client, aw["owner"])
    client.post(
        reverse("autopay_start", args=[lot]),
        {"method": "card", "schedule": "annual", "annual_month": "3"},
    )
    with system_access("t"):
        setup = AutopaySetup.objects.latest("id")
    aw["fake"].complete_setup(setup.session_id)
    client.get(reverse("autopay_return", args=[setup.pk]), {"session_id": setup.session_id})
    response = client.get(reverse("autopay", args=[lot]))
    assert response["Location"] == hub.option_url(lot, "annual")


def test_pay_x_opens_the_quote_for_every_open_charge(client, aw):
    client.force_login(aw["owner"])
    page = client.get(reverse("pay_online", args=[aw["lot"].pk]), follow=True).content.decode()
    assert "Choose how to pay $150.00" in page and 'data-testid="paying-all"' in page


# --- One-time payment ---------------------------------------------------------------------


def test_nothing_due_allows_up_to_a_year_and_refuses_more(client, aw):
    _pay_off(aw)
    client.force_login(aw["owner"])
    page = _hub(client, aw["lot"], "pay").content.decode()
    assert 'data-testid="nothing-due"' not in page
    assert "Nothing is due now. You can pay ahead, up to <strong>$2,400.00</strong>." in page
    assert "Open charges are paid first, oldest first" in page
    assert "the rest becomes credit for future assessments ($200.00 a month)" in page
    url = reverse("pay_online", args=[aw["lot"].pk])
    page = client.post(url, {"amount": "2400.00"}).content.decode()
    assert "Choose how to pay $2,400.00" in page
    assert "$2,471.99" in page  # credit card total, capped at the cost (PC-1)
    page = client.post(url, {"amount": "2400.01"}).content.decode()
    assert "You can pay up to $2,400.00 online: a year of assessments ahead." in page
    assert "Choose how to pay" not in page
    # The form goes to #...-choose: the reason has that id, so the page opens at it (#671).
    assert page.split('role="alert"')[0].rsplit("<div", 1)[1].count('-choose"') == 1
    # The checkout checks again on the server.
    response = client.post(
        reverse("pay_checkout", args=[aw["lot"].pk]), {"method": "bank", "amount": "2400.01"}
    )
    assert response.status_code == 200 and b"a year of assessments ahead" in response.content
    assert not _checkouts()
    response = client.post(
        reverse("pay_checkout", args=[aw["lot"].pk]), {"method": "bank", "amount": "2400.00"}
    )
    assert b'href="https://checkout.stripe.com/' in response.content
    (checkout,) = _checkouts()
    assert checkout.base_cents == YEAR and checkout.charge_ids == []


def _credit(aw, cents):
    """Pay the $150.00 due plus ``cents`` ahead, leaving that much credit."""
    ledger.record_payment(
        lot=aw["lot"],
        amount_cents=15_000 + cents,
        received_on=timezone.localdate(),
        reference="1002",
        actor=aw["board"],
    )
    assert flow.credit_cents(aw["lot"].pk) == cents


def test_the_year_ahead_limit_subtracts_credit_already_on_the_account(client, aw):
    """BUG-005: a year of dues less the existing credit, so prepaying cannot
    repeat without end; the form shows the right maximum."""
    _credit(aw, 60_000)
    assert flow.typed_limit_cents(aw["lot"].pk) == YEAR - 60_000
    client.force_login(aw["owner"])
    page = html.unescape(_hub(client, aw["lot"], "pay").content.decode())
    assert "you have a <strong>$600.00 credit</strong>" in page
    assert "You can pay ahead, up to <strong>$1,800.00</strong>." in page
    url = reverse("pay_online", args=[aw["lot"].pk])
    assert "Choose how to pay $1,800.00" in client.post(url, {"amount": "1800.00"}).content.decode()
    page = client.post(url, {"amount": "1800.01"}).content.decode()
    assert "You can pay up to $1,800.00 online" in page and "Choose how to pay" not in page
    response = client.post(
        reverse("pay_checkout", args=[aw["lot"].pk]), {"method": "bank", "amount": "1800.01"}
    )
    assert b"You can pay up to $1,800.00 online" in response.content and not _checkouts()


def test_a_full_year_of_credit_refuses_more(client, aw):
    _credit(aw, YEAR)
    assert flow.typed_limit_cents(aw["lot"].pk) == 0
    client.force_login(aw["owner"])
    page = html.unescape(_hub(client, aw["lot"], "pay").content.decode())
    assert flow.FULL_CREDIT_WORDS in page and 'name="amount"' not in page
    url = reverse("pay_online", args=[aw["lot"].pk])
    assert flow.FULL_CREDIT_WORDS in html.unescape(
        client.post(url, {"amount": "1.00"}).content.decode()
    )
    response = client.post(
        reverse("pay_checkout", args=[aw["lot"].pk]), {"method": "bank", "amount": "1.00"}
    )
    assert flow.FULL_CREDIT_WORDS in html.unescape(response.content.decode())
    assert not _checkouts()


def test_a_year_ahead_by_bank_still_processing_limits_the_next(client, aw):
    """0.53.0 full check: a one-time bank payment still processing is money
    on its way: the year-ahead limit counts it like credit, so a second year
    ahead cannot be paid while the first clears."""
    from payments.models import CheckoutState

    _pay_off(aw)
    assert flow.typed_limit_cents(aw["lot"].pk) == YEAR
    first = flow.start(aw["owner"], aw["lot"], method="bank", amount_cents=YEAR - 40_000)
    checkout = _checkouts()[-1]
    assert first and checkout.base_cents == YEAR - 40_000
    # Started, not yet on its way: no change.
    assert flow.typed_limit_cents(aw["lot"].pk) == YEAR
    PendingCheckout.objects.unscoped("t").filter(pk=checkout.pk).update(
        state=CheckoutState.PROCESSING
    )
    assert flow.processing_cents(aw["lot"].pk) == YEAR - 40_000
    assert flow.typed_limit_cents(aw["lot"].pk) == 40_000
    client.force_login(aw["owner"])
    page = html.unescape(_hub(client, aw["lot"], "pay").content.decode())
    assert "$2,000.00 in bank payments is still on its way" in page
    assert "up to <strong>$400.00</strong>" in page
    url = reverse("pay_online", args=[aw["lot"].pk])
    page = client.post(url, {"amount": "400.01"}).content.decode()
    assert "You can pay up to $400.00 online" in page and "Choose how to pay" not in page
    # The rest of the year, too: then nothing more.
    PendingCheckout.objects.unscoped("t").filter(pk=checkout.pk).update(
        base_cents=YEAR, total_cents=YEAR + checkout.surcharge_cents
    )
    assert flow.typed_limit_cents(aw["lot"].pk) == 0
    with pytest.raises(flow.PaymentError, match="already on its way"):
        flow.quote(aw["owner"], aw["lot"], amount_cents=10_000)
    count = len(_checkouts())
    response = client.post(
        reverse("pay_checkout", args=[aw["lot"].pk]), {"method": "bank", "amount": "100.00"}
    )
    assert flow.ON_ITS_WAY_WORDS in html.unescape(response.content.decode())
    assert len(_checkouts()) == count
    # Once it clears (or fails) the limit no longer counts it.
    PendingCheckout.objects.unscoped("t").filter(pk=checkout.pk).update(state=CheckoutState.FAILED)
    assert flow.typed_limit_cents(aw["lot"].pk) == YEAR


def test_one_time_checkout_refuses_real_money_in_setup_mode(client, aw, monkeypatch):
    """SEC-001: real setup mode (not a patched reader); a live key's checkout
    is refused and nothing is recorded; a test-mode checkout still runs."""
    from core import setup_mode
    from payments.providers import Config

    if setup_mode.start() is None:  # the world had setup mode before: enter it again
        from core.models import SetupModeEvent

        SetupModeEvent.objects.create(kind=SetupModeEvent.Kind.REENTERED, reason="test")
    assert setup_mode.on()
    live = Config(True, "stripe", True, True, "")
    monkeypatch.setattr(flow, "config", lambda: live)
    client.force_login(aw["owner"])
    response = client.post(
        reverse("pay_checkout", args=[aw["lot"].pk]), {"method": "bank", "amount": "150.00"}
    )
    assert b"payments that move real money are refused" in response.content
    assert not _checkouts()
    with pytest.raises(flow.PaymentError, match="real money"):
        flow.start(aw["owner"], aw["lot"], method="bank", amount_cents=15_000)
    monkeypatch.setattr(flow, "config", lambda: Config(True, "stripe", False, True, ""))
    response = client.post(
        reverse("pay_checkout", args=[aw["lot"].pk]), {"method": "bank", "amount": "150.00"}
    )
    assert b'href="https://checkout.stripe.com/' in response.content


def test_with_a_balance_the_limit_is_the_greater_of_balance_and_a_year(client, aw):
    client.force_login(aw["owner"])
    url = reverse("pay_online", args=[aw["lot"].pk])
    # $150.00 due, dues $2,400.00 a year: up to the year.
    page = client.post(url, {"amount": "2400.00"}).content.decode()
    assert "Choose how to pay $2,400.00" in page
    assert b"a year of assessments ahead" in client.post(url, {"amount": "2400.01"}).content
    # Dues of $10.00 a month: the $150.00 balance is the greater.
    community.set_rule(key="dues.monthly_cents", value="1000", citation="Decl. 8.1", actor=SYSTEM)
    page = _hub(client, aw["lot"], "pay").content.decode()
    assert "($10.00 a month)" in page
    assert "Balance due: <strong>$150.00</strong>. You can pay any amount up to $150.00." in page
    assert "Choose how to pay $150.00" in client.post(url, {"amount": "150.00"}).content.decode()
    page = client.post(url, {"amount": "150.01"}).content.decode()
    assert "You can pay up to the balance due, $150.00." in page


def test_a_payment_ahead_pays_open_charges_then_future_assessments(client, aw):
    lot = aw["lot"]
    client.force_login(aw["owner"])
    response = client.post(
        reverse("pay_checkout", args=[lot.pk]), {"method": "debit", "amount": "1150.00"}
    )
    assert b'href="https://checkout.stripe.com/' in response.content
    (checkout,) = _checkouts()
    aw["fake"].pay(checkout.session_id, funding="debit")
    client.get(reverse("pay_return", args=[checkout.pk]), {"session_id": checkout.session_id})
    with system_access("t"):
        checkout.refresh_from_db()
    assert checkout.state == CheckoutState.PAID
    # The open charges first (oldest first), the rest is credit.
    assert allocation.charge_status(aw["c1"]) == "paid"
    assert allocation.charge_status(aw["c2"]) == "paid"
    assert allocation.unapplied_credit(lot.pk) == 100_000
    # Each assessment is paid from the credit as it is charged.
    due = aw["due"]
    ledger.post_monthly_assessments(year=due.year, month=due.month, actor=aw["board"])
    with system_access("t"):
        dues = LedgerEntry.objects.get(lot=lot, kind="assessment", period=aw["period"])
    assert allocation.charge_status(dues) == "paid"
    assert allocation.unapplied_credit(lot.pk) == 80_000
    page = client.get(reverse("my_account")).content.decode()
    assert "$800.00 credit" in page


def test_some_charges_can_still_be_chosen(client, aw):
    client.force_login(aw["owner"])
    page = _hub(client, aw["lot"], "pay", choose=1).content.decode()
    assert "<details open><summary>Pay only some charges</summary>" in page
    page = client.post(
        reverse("pay_online", args=[aw["lot"].pk]), {"charge": [aw["c2"].pk]}
    ).content.decode()
    assert "Choose how to pay $50.00" in page


# --- Monthly and annual auto-pay -------------------------------------------------------------


def test_monthly_and_annual_set_up_from_my_account(client, aw):
    lot = aw["lot"]
    client.force_login(aw["owner"])
    response = _hub(client, lot, "monthly")
    assert response.status_code == 200  # no re-check (D168)
    monthly = _section(_hub(client, lot, "monthly").content.decode(), "autopay-monthly")
    assert 'name="schedule" value="monthly"' in monthly and 'name="annual_month"' not in monthly
    assert (
        "Monthly: $200.00 each month on the 5th, for that month's assessment, less any "
        "credit on the account; credit cards add a surcharge of up to 3% on the whole amount, "
        "never more than our cost of accepting the card ($6.00 on $200.00)." in monthly
    )
    assert "Bank account (no fee)" in monthly and "+ $6.00 surcharge, each month" in monthly
    assert "Set up with debit card" in monthly and "Set up with credit card" in monthly
    assert "<summary>How this works</summary>" in monthly
    annual = _section(_hub(client, lot, "annual").content.decode(), "autopay-annual")
    assert 'name="schedule" value="annual"' in annual and 'name="annual_month"' in annual
    assert "Once a year: $2,400.00 once a year in" in annual
    assert "($71.99 on $2,400.00)" in annual and "+ $71.99 surcharge, once a year" in annual
    assert "about $" not in annual.lower()
    assert "the credit simply runs out earlier or later" in annual
    limit = format_cents(autopay.review_cents())
    assert f"Payments above {limit} wait for the board's review" in annual
    start = reverse("autopay_start", args=[lot.pk])
    assert f'action="{start}"' in monthly and f'action="{start}"' in annual
    client.post(start, {"method": "card", "schedule": "annual", "annual_month": "4"})
    with system_access("t"):
        setup = AutopaySetup.objects.latest("id")
    assert (setup.schedule, setup.annual_month) == ("annual", 4)
    client.post(start, {"method": "us_bank_account", "schedule": "monthly"})
    with system_access("t"):
        setup = AutopaySetup.objects.latest("id")
    assert (setup.schedule, setup.annual_month) == ("monthly", None)
    # A refused set-up goes back to the option it came from.
    response = client.post(start, {"method": "", "schedule": "annual", "annual_month": "4"})
    assert response["Location"] == hub.option_url(lot.pk, "annual")


def test_autopay_on_is_shown_instead_of_a_second_set_up(client, aw):
    lot = aw["lot"]
    enrol_monthly(client, aw, "card")
    _fresh(client, aw["owner"])
    page = _hub(client, lot, "monthly").content.decode()
    assert "Monthly auto-pay: on (change or stop)" in page
    assert "Set up monthly auto-pay" not in page and "Set up annual auto-pay" in page
    monthly = _section(page, "autopay-monthly")
    assert "Paying monthly from your Visa ending 4242" in monthly
    assert "Turn off automatic payments" in monthly
    assert "Use a different bank account or card" in monthly
    # The annual option offers the switch, not another set-up.
    annual = _section(_hub(client, lot, "annual").content.decode(), "autopay-annual")
    assert 'data-testid="autopay-switch"' in annual
    assert reverse("autopay_schedule", args=[lot.pk]) in annual
    assert reverse("autopay_start", args=[lot.pk]) not in annual
    response = client.post(
        reverse("autopay_schedule", args=[lot.pk]),
        {"schedule": "annual", "annual_month": "6", "authorize": "1"},
    )
    assert response["Location"] == hub.option_url(lot.pk, "annual")
    page = _hub(client, lot, "annual").content.decode()
    assert "Annual auto-pay: on (change or stop)" in page
    assert "Paying once a year in June" in _section(page, "autopay-annual")


# --- Who may pay ------------------------------------------------------------------------------


def test_only_payers_see_and_use_it(client, aw):
    lot = aw["lot"]
    # Owner B: their own home only; A's options and data never open.
    _fresh(client, aw["owner_b"])
    for option in ("pay", "monthly", "annual"):
        page = _hub(client, lot, option).content.decode()
        assert "1 Alpha Way" not in page and hub.anchor(lot.pk) not in page
        assert 'data-testid="one-time"' not in page
    for name in ("pay_online", "autopay"):
        assert client.get(reverse(name, args=[lot.pk])).status_code == 404
    assert client.post(reverse("pay_online", args=[lot.pk]), {"amount": "10"}).status_code == 404
    others = [
        _contact(lot, "tenant"),
        _contact(lot, "view_only"),
        make_member(roles=[Role.MANAGER]),
        make_member(board=True),
    ]
    for user in others:
        _fresh(client, user)
        response = _hub(client, lot, "pay")
        assert response.status_code in (200, 403, 404)
        assert b'data-testid="make-payment"' not in response.content
        assert client.post(reverse("pay_online", args=[lot.pk]), {"amount": "10"}).status_code in (
            403,
            404,
        )
        assert client.post(
            reverse("pay_checkout", args=[lot.pk]), {"method": "bank", "amount": "10"}
        ).status_code in (403, 404)
    assert not _checkouts()


def test_former_owner_sees_no_payment_options(client, aw):
    buyer = community.record_person(display_name="Buyer", actor=SYSTEM)
    community.transfer_lot(aw["lot"], new_owners=[buyer], transfer_date=days_ago(0), actor=SYSTEM)
    _fresh(client, aw["owner"])
    response = _hub(client, aw["lot"], "pay")
    assert b'data-testid="make-payment"' not in response.content
    assert client.get(reverse("pay_online", args=[aw["lot"].pk])).status_code in (403, 404)


# --- Rate limit -------------------------------------------------------------------------------


def test_rate_limit_says_when_and_skips_starts_that_never_reached_stripe(client, aw, monkeypatch):
    monkeypatch.setattr(flow, "MAX_STARTS_PER_HOUR", 2)
    client.force_login(aw["owner"])
    url = reverse("pay_checkout", args=[aw["lot"].pk])
    data = {"method": "bank", "charge": aw["c1"].pk}
    real = stripe_api.create_checkout_session

    def down(*args, **kwargs):
        raise stripe_api.StripeError(503)

    monkeypatch.setattr(stripe_api, "create_checkout_session", down)
    for _ in range(3):
        assert b"could not start" in client.post(url, data).content
    assert all(c.state == CheckoutState.FAILED and not c.session_id for c in _checkouts())
    monkeypatch.setattr(stripe_api, "create_checkout_session", real)
    for _ in range(2):
        assert b'href="https://checkout.stripe.com/' in client.post(url, data).content
    page = client.post(url, data).content.decode()
    first = next(c for c in _checkouts() if c.session_id)
    when = flow.clock_text(first.created_at + datetime.timedelta(hours=1))
    assert f"Too many attempts. Please try again after {when}." in page
    assert re.search(r"after \d{1,2}:\d\d [AP]M", page)


def test_clock_text_is_community_time(settings):
    from community import site_time

    moment = datetime.datetime(2026, 7, 1, 23, 42, tzinfo=datetime.UTC)
    zone = site_time.zone()
    local = moment.astimezone(zone)
    expected = f"{local.hour % 12 or 12}:{local.minute:02d} {'AM' if local.hour < 12 else 'PM'}"
    assert flow.clock_text(moment, now=moment).startswith(expected)


def test_autopay_rate_limit_says_when_and_skips_failed_starts(client, aw, monkeypatch):
    monkeypatch.setattr(autopay, "MAX_SETUPS_PER_HOUR", 1)
    _fresh(client, aw["owner"])
    url = reverse("autopay_start", args=[aw["lot"].pk])
    real = stripe_api.create_checkout_session

    def down(*args, **kwargs):
        raise stripe_api.StripeError(503)

    monkeypatch.setattr(stripe_api, "create_checkout_session", down)
    client.post(url, {"method": "card"})
    with system_access("t"):
        assert AutopaySetup.objects.get().state == SetupState.FAILED
    monkeypatch.setattr(stripe_api, "create_checkout_session", real)
    assert b'href="https://checkout.stripe.com/' in client.post(url, {"method": "card"}).content
    response = client.post(url, {"method": "card"}, follow=True)
    with system_access("t"):
        first = AutopaySetup.objects.exclude(session_id=None).get()
    when = flow.clock_text(first.created_at + datetime.timedelta(hours=1))
    assert f"Too many attempts. Please try again after {when}." in response.content.decode()


# --- The automatic payments line (owner, 2026-11-29) ----------------------------------------


def _line(client, user):
    client.force_login(user)
    page = client.get(reverse("my_account")).content.decode()
    match = re.search(r'<p class="autopay-line" data-testid="autopay-line">(.*?)</p>', page, re.S)
    text = html.unescape(re.sub(r"<[^>]+>", "", match.group(1))).strip() if match else ""
    return text, page


def _credit(aw, cents):
    """Pay the two open other charges by check, plus ``cents`` of credit."""
    ledger.record_payment(
        lot=aw["lot"],
        amount_cents=15_000 + cents,
        received_on=timezone.localdate(),
        reference="2002",
        actor=aw["board"],
    )


def _day(aw):
    return f"{aw['due']:%b} {aw['due'].day}"


def test_line_off_then_monthly_by_credit_card_with_the_exact_amount(client, aw):
    line, page = _line(client, aw["owner"])
    assert line == "Autopay: Off"
    assert "status tone-danger" in page
    enrol_monthly(client, aw, "card")
    line, page = _line(client, aw["owner"])
    assert line == (
        f"Autopay: Monthly Paying monthly from your card ending in 4242, next on "
        f"{_day(aw)}: $206.00 ($200.00 + credit card surcharge $6.00)."
    )
    assert "status tone-success" in page and "about" not in line


def test_line_bank_account_with_no_partial_and_full_credit(client, aw):
    enrol_monthly(client, aw, "us_bank_account")
    line, _page = _line(client, aw["owner"])
    assert line.endswith(f"from your bank account ending in 4242, next on {_day(aw)}: $200.00.")
    _credit(aw, 5_000)  # $50.00 credit is applied first
    line, _page = _line(client, aw["owner"])
    assert line.endswith(f"next on {_day(aw)}: $150.00.")
    ledger.record_payment(  # $150.00 more: $200.00 credit covers the assessment
        lot=aw["lot"],
        amount_cents=15_000,
        received_on=timezone.localdate(),
        reference="2003",
        actor=aw["board"],
    )
    line, _page = _line(client, aw["owner"])
    assert line.endswith(f"next on {_day(aw)}: $0.00 (paid from your account credit).")


def test_line_debit_card_and_card_of_unknown_funding(client, aw):
    enrol_monthly(client, aw, "card", funding="debit")
    line, _page = _line(client, aw["owner"])
    assert line.endswith(f"from your card ending in 4242, next on {_day(aw)}: $200.00.")
    enrol_monthly(client, aw, "card", funding="unknown", last4="")
    line, _page = _line(client, aw["owner"])
    assert line.endswith(
        f"from your card, next on {_day(aw)}: $200.00, or $206.00 if it is a credit card "
        "(with the surcharge)."
    )


def test_line_annual_shows_the_yearly_total(client, aw):
    _fresh(client, aw["owner"])
    client.post(
        reverse("autopay_start", args=[aw["lot"].pk]),
        {"method": "card", "schedule": "annual", "annual_month": str(aw["due"].month)},
    )
    with system_access("t"):
        setup = AutopaySetup.objects.latest("id")
    aw["fake"].complete_setup(setup.session_id)
    client.get(reverse("autopay_return", args=[setup.pk]), {"session_id": setup.session_id})
    line, _page = _line(client, aw["owner"])
    assert line == (
        f"Autopay: Yearly Paying once a year in {aw['due']:%B} from your card ending in "
        f"4242, next on {_day(aw)}: $2,471.99 ($2,400.00 + credit card surcharge $71.99)."
    )


def test_line_being_set_up_while_a_bank_account_waits(client, aw):
    _fresh(client, aw["owner"])
    client.post(reverse("autopay_start", args=[aw["lot"].pk]), {"method": "us_bank_account"})
    with system_access("t"):
        setup = AutopaySetup.objects.latest("id")
    aw["fake"].complete_setup(setup.session_id, status="requires_action")
    client.get(reverse("autopay_return", args=[setup.pk]), {"session_id": setup.session_id})
    line, page = _line(client, aw["owner"])
    assert line == "Autopay: Being set up"
    assert "status tone-warning" in page


def test_line_paused_and_failed_say_why_with_a_link_to_fix(
    client, aw, django_capture_on_commit_callbacks
):
    from payments.models import AutopayEvent

    enrol_monthly(client, aw, "card")
    due = aw["due"]
    ledger.post_monthly_assessments(year=due.year, month=due.month, actor=aw["board"])
    with system_access("t"):
        pm = AutopayEvent.objects.get().payment_method_id
    aw["fake"].outcomes[pm] = ["decline:insufficient_funds", "decline:insufficient_funds"]
    with django_capture_on_commit_callbacks(execute=True):
        autopay.run()
    line, page = _line(client, aw["owner"])
    assert "The last payment didn't go through; it is tried again on" in line
    assert line.endswith("Fix it")
    assert hub.option_url(aw["lot"].pk, "monthly").replace("&", "&amp;") in page
    # The retry fails too: paused, the reason in plain words.
    with django_capture_on_commit_callbacks(execute=True):
        autopay.retry_due(timezone.now() + datetime.timedelta(days=3, hours=1))
    line, page = _line(client, aw["owner"])
    assert line.startswith("Autopay: Paused A payment from your card ending")
    assert "didn't go through" in line and line.endswith("Fix it")


def test_line_for_contacts_view_only_sees_no_buttons(client, aw):
    enrol_monthly(client, aw, "card")
    owner_line, _page = _line(client, aw["owner"])
    for kind, buttons in (("authorized", True), ("view_only", False)):
        user = _contact(aw["lot"], kind)
        line, page = _line(client, user)
        assert line == owner_line
        assert ('data-testid="make-payment"' in page) is buttons
        assert ("Fix it" in page) is False
    tenant = _contact(aw["lot"], "tenant")
    _line_text, page = _line(client, tenant)
    assert 'data-testid="autopay-line"' not in page


def test_the_first_automatic_payment_is_not_promised_for_a_home_being_sold(client, aw, monkeypatch):
    from community.models import Account
    from ledger import go_live

    setup = start_autopay(client, aw, "card")
    aw["fake"].complete_setup(setup.session_id)
    monkeypatch.setattr(go_live, "autopay_words", lambda *a: "First automatic payment: soon.")
    url = reverse("autopay_return", args=[setup.pk])
    assert "First automatic payment: soon." in client.get(url, follow=True).content.decode()
    with system_access("test"):
        Account.objects.filter(pk=setup.account_id).update(closed_on=timezone.localdate())
    messages = [str(m) for m in client.get(url).wsgi_request._messages]
    assert any("Automatic payments are set up" in m for m in messages)
    assert not any("First automatic payment" in m for m in messages)
