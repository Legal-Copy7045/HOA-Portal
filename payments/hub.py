"""Make a Payment, on My account (owner, 2026-11-29: "one payments page with
three options"). One section per home the signed-in person may pay for,
with three buttons: Make a one-time payment, Set up monthly auto-pay and Set
up annual auto-pay. Each opens its own short form in place, server-rendered
from ``?option=`` and ``?home=`` (no scripts needed). The address only picks
what is shown: who may pay, which charges and how much are always worked out
again on the server, and a ``home`` the person may not pay for opens nothing.

The forms post to the existing endpoints (``pay_online`` for the quote,
``pay_checkout``, ``pay_saved_bank``, ``saved_bank_remove``,
``autopay_start``, ``autopay_schedule``, ``autopay_cancel``); the old
pages (``pay_online`` and ``autopay`` by GET) redirect here.
"""

from __future__ import annotations

import re

from django.urls import reverse

from core.money import format_cents, parse_cents
from core.scoping import system_access
from payments import bank_status, costs
from payments import checkout as flow
from payments import services as fees

_PLAIN_AMOUNT = re.compile(r"\d{1,7}(\.\d{2})?")

PAY, MONTHLY, ANNUAL = "pay", "monthly", "annual"
OPTIONS = (PAY, MONTHLY, ANNUAL)
AUTOPAY_OPTIONS = (MONTHLY, ANNUAL)


def anchor(lot_id: int) -> str:
    return f"make-payment-{lot_id}"


def option_url(lot_id: int, option: str, **extra) -> str:
    """My account with one option open for one home."""
    query = f"?option={option}&home={lot_id}"
    for key, value in extra.items():
        query += f"&{key}={value}"
    return reverse("my_account") + query + "#" + anchor(lot_id)


def panel_url(lot_id: int) -> str:
    """My account at this home's Make a payment panel, no option open: where
    a form that closes the panel returns, so the page stays where the person
    was (owner, 2026-12-02) instead of starting again at the top."""
    return reverse("my_account") + "#" + anchor(lot_id)


def chosen(request) -> tuple[str, int | None]:
    """(option, home) from the address; ("", None) when either is not valid."""
    option = request.GET.get("option", "")
    home = request.GET.get("home", "")
    if option not in OPTIONS or not (home.isascii() and home.isdigit() and len(home) <= 9):
        return "", None
    return option, int(home)


def _button(option: str, info: dict | None) -> str:
    if option == PAY:
        return "Make a one-time payment"
    word = "Monthly" if option == MONTHLY else "Annual"
    if info and info["status"] != "off" and (info["schedule"] or MONTHLY) == option:
        state = "on" if info["status"] == "on" else "paused"
        return f"{word} auto-pay: {state} (change or stop)"
    return f"Set up {word.lower()} auto-pay"


NO_YEARLY_WORDS = (
    "A sale of this home is on record, so a yearly payment can't be set up. You can pay month "
    "by month until the sale."
)


def ending(user, lot, *, online: bool = False) -> dict | None:
    """While online payments (or automatic payments alone) are off: what a payer can still
    end, automatic payments and the account's saved bank (D-SWEEP-LEFTOVERS). None with
    neither, or for someone who may not pay for the home."""
    from payments import autopay as auto
    from payments import saved_bank
    from payments.providers import config

    may_pay = lot.pk in flow.payable_lot_ids(user)
    if not may_pay or (online and auto.autopay_enabled()):
        return None
    with system_access("my account: what can be ended while payments are off"):
        account = auto._current_account(lot.pk)
        if account is None:
            return None
        status = auto.state(account.pk).status
        bank = None if online else saved_bank.current(account.pk)  # else in the panel
    if status == auto.OFF and bank is None:
        return None
    cfg = config()
    return {
        "lot": lot,
        "anchor": anchor(lot.pk),
        "online": online,
        "autopay": status != auto.OFF,
        "paused": status == auto.PAUSED,
        "bank_label": saved_bank.label(bank) if bank is not None else "",
        # With no usable key the portal can't ask Stripe to let go of it.
        "at_provider": cfg.available or cfg.held,
    }


def panel(request, lot, *, option: str = "", autopay_info=None, **state) -> dict:
    """What the Make a Payment section shows for one home. ``state`` carries
    a quote or an error from a posted form (``quote``, ``error``, ``amount``,
    ``chosen``, ``paying_all``, ``choose``)."""
    from payments import autopay as auto
    from payments import saved_bank

    monthly = auto._monthly_cents()
    year = auto.yearly_cents()
    due = flow.payable_cents(lot.pk)
    info = autopay_info
    # Release 0.155 stand-in SIR-506: no one-time Pay before the portal's
    # first charge (checkout refuses it; My account says nothing is due yet).
    from ledger import go_live
    from ledger.accounts import current_account_id

    first = go_live.before_first_charge()
    # A yearly payment can't be set up once a sale is on record (#411); one that
    # is on keeps its button, to stop it.
    account = current_account_id(lot.pk)
    yearly_on = bool(info and info["status"] != "off" and info["schedule"] == ANNUAL)
    with system_access("make a payment: a sale on record"):
        no_yearly = account is not None and not yearly_on and auto._sale_ahead(account)
    out = {
        "lot": lot,
        "anchor": anchor(lot.pk),
        "option": option,
        "monthly_cents": monthly,
        "yearly_cents": year,
        "due_cents": due,
        "limit_cents": flow.typed_limit_cents(lot.pk),
        "credit_cents": flow.credit_cents(lot.pk),
        "processing_cents": flow.processing_cents(lot.pk),
        "full_credit_words": flow.FULL_CREDIT_WORDS,
        "on_its_way_words": flow.ON_ITS_WAY_WORDS,
        "autopay": info,
        "buttons": [
            {"option": o, "label": _button(o, info), "url": option_url(lot.pk, o)}
            for o in ((PAY, MONTHLY, ANNUAL) if info is not None else (PAY,))
            if not (o == PAY and first) and not (o == ANNUAL and no_yearly)
        ],
        "disclosure": fees.disclosure(),
        # Truthy only when a credit card payment can carry a surcharge.
        "surcharge_bp": fees.surcharge_bp() if fees.surcharge_applies() else 0,
        "surcharge_text": fees.surcharge_words(),
        "review_cents": auto.review_cents(),
        # D-SAVED-BANK: the account's saved bank (or a failed one) and
        # whether this payer may pay from it.
        "saved_bank": saved_bank.for_payer(request.user, lot),
        # D-B076-COSTS: the HOA's processing cost under each Pay button.
        "show_costs": costs.shown(),
        # Owner 2026-12-10: "include special assessments" opened from a notice.
        "include": request.GET.get("include") == "1",
    }
    if first:
        # Release 0.155 stand-in SIR-951: a Pay link from elsewhere (dashboard,
        # My items, the sidebar) lands here and reads why there is no Pay.
        out["first_charge_words"] = go_live.nothing_due_words(first)
    if option == ANNUAL and no_yearly:
        option = out["option"] = ""
        if info is not None:
            out["no_yearly_words"] = NO_YEARLY_WORDS
    if option == PAY and not first:
        out.update(_one_time(request, lot, due, **state))
        out.update(_pay_options(out.get("quote"), out["saved_bank"]))
    elif option in AUTOPAY_OPTIONS and info is not None:
        out.update(_autopay(lot, option, info, monthly, request.GET.get("month")))
    elif option:
        out["option"] = ""
    return out


def _one_time(
    request,
    lot,
    due,
    *,
    quote=None,
    error="",
    amount=None,
    chosen=None,
    paying_all=False,
    choose=False,
) -> dict:
    open_charges = flow._own_open_charges(request.user, lot)
    if quote is None and not error and not choose and request.GET.get("all") and open_charges:
        # "Pay $X" (dashboard, statement QR, My items): every open charge
        # quoted at once, so the payer chooses the method first.
        try:
            quote = flow.quote_all(request.user, lot)
            paying_all = True
        except flow.PaymentError:
            quote = None
    if amount is None:
        amount = format_cents(due).lstrip("$").replace(",", "") if due > 0 and not quote else ""
        # "Pay the rest now" (D-AUTOPAY-SHORT): an amount from the address,
        # only a plain figure no more than what is due; the form checks again.
        asked = request.GET.get("amount", "")
        if not quote and _PLAIN_AMOUNT.fullmatch(asked) and 0 < parse_cents(asked) <= due:
            amount = asked
    picked = chosen if chosen is not None else []
    if quote is not None:
        picked = quote.charge_ids
    from ledger import allocation
    from ledger.accounts import CURRENT

    shares, credit, waiting = [], 0, []
    fees_first = allocation.law_puts_first(open_charges)
    if quote is not None and not paying_all and open_charges:
        waiting = bank_status.all_on_the_way(lot.pk)
        shares, credit = allocation.preview(
            lot.pk,
            quote.base_cents,
            quote.charge_ids,
            account=CURRENT,
            coming=waiting,
        )
    return {
        "open_charges": open_charges,
        # What the payment pays, charge by charge: the law puts fees and what is past due
        # before the charges chosen (D-LAW-ORDER).
        "shares": shares,
        "shares_credit_cents": credit,
        "shares_wait": bool(waiting),  # worked out as if those on their way arrive first
        "fees_first": fees_first,
        "chosen": set(picked),
        "amount": amount,
        "error": error,
        "quote": quote,
        "base_text": format_cents(quote.base_cents) if quote else "",
        "paying_all": paying_all,
        "choose": choose or bool(request.GET.get("choose")),
    }


SAVED_BANK = "saved_bank"


def _pay_options(quote, saved) -> dict:
    """The One-time payment cards (D-B076-COSTS with D-SAVED-BANK): the
    quote's ways to pay and, when this payer may pay from the account's
    saved bank, that card too, with exactly one of them marked Cheapest.
    The saved bank charges no fee and costs the association what a bank
    payment costs; it comes first, so on a tie with a new bank payment it
    is the one marked (it needs no new bank verification). Copies, so the
    quote's own options stay as quoted. pay_cards is every card in the
    order shown, one above another, the Cheapest at the top (owner,
    2026-12-05); the rest keep their order.

    When this payer may pay from the saved bank, its card is shown alone
    (``saved_card``) and the others (``other_cards``, still Cheapest first)
    sit behind "Choose other payment methods" (owner, 2026-12-05)."""
    if quote is None:
        return {
            "pay_options": [],
            "saved_bank_option": None,
            "pay_cards": [],
            "saved_card": None,
            "other_cards": [],
        }
    options = [dict(o) for o in quote.options]
    sb = None
    if saved and saved.get("usable"):
        sb = {
            "method": SAVED_BANK,
            "total_cents": quote.base_cents,
            "hoa_cost_cents": costs.cost(quote.base_cents, costs.BANK),
        }
    candidates = ([sb] if sb else []) + options
    best = costs.cheapest(candidates) if candidates else ""
    for o in candidates:
        o["cheapest"] = o["method"] == best
    cards = sorted(candidates, key=lambda o: not o["cheapest"])
    return {
        "pay_options": options,
        "saved_bank_option": sb,
        "pay_cards": cards,
        "saved_card": sb,
        "other_cards": [o for o in cards if o is not sb],
    }


def _autopay(lot, option, info, monthly, asked_month=None) -> dict:
    from payments import autopay as auto

    current = info["schedule"] or MONTHLY
    has = info["status"] != "off"
    month = info.get("annual_month") or 1
    if str(asked_month or "").isdigit() and 1 <= int(asked_month) <= 12:
        month = int(asked_month)  # the month the payer chose (autopay_start sent them back)
    # PR 172 review: an annual card shows what a charge in the selected month
    # takes (the authorization's figure), not the year from this month.
    amount = monthly if option == MONTHLY else auto.annual_cents(month)
    return {
        # Automatic payments are on (or paused) on this schedule: show them
        # and how to change or stop them, never a second set-up.
        "autopay_here": has and current == option,
        # On the other schedule: offer the switch, not another set-up.
        "autopay_other": has and current != option,
        "months": [(m, auto.month_name(m)) for m in range(1, 13)],
        "default_month": month,
        "month_now": auto._today().month,
        "authorization": auto.authorization_text(option, month if option == ANNUAL else None),
        "card_surcharge_cents": fees.surcharge(amount, fees.CREDIT),
        "autopay_cards": _autopay_cards(amount),
    }


# Which Stripe set-up each auto-pay card starts. Debit and credit cards share Stripe's card page;
# the surcharge is set by the card Stripe reports, never by the button pressed.
_STRIPE_METHOD = {fees.BANK: "us_bank_account", fees.DEBIT: "card", fees.CREDIT: "card"}
_SET_UP_WITH = {fees.BANK: "bank account", fees.DEBIT: "debit card", fees.CREDIT: "credit card"}


def _autopay_cards(amount_cents: int) -> list[dict]:
    """The auto-pay cards (owner 2026-12-15: "Do costs cards, but split it 3 ways, Bank, Debit,
    Credit and show each"): the One-time payment's ways to pay for one automatic charge, each
    with its total, the HOA's cost and exactly one marked Cheapest, in the order bank, debit,
    credit; side by side on a wide screen, one above another on a phone."""
    cards = fees.payment_options(amount_cents)
    for c in cards:
        c["stripe_method"] = _STRIPE_METHOD[c["method"]]
        c["set_up_with"] = _SET_UP_WITH[c["method"]]
        c["base_cents"] = amount_cents
    return cards
