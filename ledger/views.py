import datetime

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from audit.services import record_event
from community.account_views import my_account_people
from community.home_picker import HomeField
from community.models import Lot
from community.rules import rule, rule_with_citation
from community.terms import term_text
from core import conflicts, features, pdf, policy
from core.money import MoneyField, format_cents, parse_cents
from core.workflow import WorkflowError
from documents import attachments
from documents.attachments import pdf_response
from governance import record_sources
from ledger import accounts as ledger_accounts
from ledger import (
    allocation,
    collection_holds,
    late_fee_auto,
    period_statements,
    prepaid_gap,
    services,
)
from ledger.accounts import CURRENT
from ledger.models import (
    Budget,
    BudgetStatus,
    CollectionCase,
    CollectionLetter,
    EntryKind,
    IncomeSource,
    LedgerEntry,
    LineKind,
    ResaleRequest,
)
from ledger.models_auto import HoldReason
from payments.checkout import payable_lot_ids
from payments.providers import config as payments_config
from payments.services import (
    check_fee_words,
    checks_accepted,
    disclosure,
    online_payments_enabled,
    payment_options,
)


def _date(**kw):
    return forms.DateField(widget=forms.DateInput(attrs={"type": "date"}), **kw)


class PaymentForm(forms.Form):
    amount_cents = MoneyField(label="Amount ($)")
    received_on = _date(initial=timezone.localdate)
    method = forms.ChoiceField(
        choices=[
            ("check", "Check"),
            ("ach", "ACH"),
            ("cash", "Cash"),
            ("money_order", "Money order"),
            ("other", "Other"),
        ]
    )
    reference = forms.CharField(
        max_length=40, required=False, help_text="Check number - never account numbers."
    )
    apply_to = forms.TypedMultipleChoiceField(
        coerce=int,
        required=False,
        label="Apply payment to\u2026",
        widget=forms.CheckboxSelectMultiple,
    )

    def __init__(self, *args, open_charges=(), accounts=(), **kwargs):
        super().__init__(*args, **kwargs)
        from ledger import allocation

        self.fields["apply_to"].help_text = (
            "Leave all unchecked for the usual order. What is owed in interest, late fees, "
            "collection costs and past-due months is paid first either way (68 Pa.C.S. § 5315)."
            if allocation.follows_law()
            else "Leave all unchecked for the usual order, the Declaration's."
        )
        numbers = {a.pk: a.number for a in accounts}
        self.fields["apply_to"].choices = [
            (
                c.entry.pk,
                f"{c.label}: {c.title} ({format_cents(c.open_cents)} open)"
                + (
                    f" \u00b7 account {numbers.get(c.entry.account_id, '(none)')}"
                    if len(numbers) > 1
                    else ""
                ),
            )
            for c in open_charges
        ]
        if not open_charges:
            del self.fields["apply_to"]
        _account_field(self, accounts)


def _account_field(form, accounts) -> None:
    """An "Account" choice when the lot has had more than one owner: a
    former owner's account stays open to the board for what is still owed
    either way (D33-acctfix-1). Blank: the account the date falls in."""
    if len(accounts) < 2:
        return
    form.fields["account_id"] = forms.TypedChoiceField(
        coerce=int,
        required=False,
        empty_value=None,
        label="Account",
        choices=[("", "The owners' account on that date")]
        + [
            (
                a.pk,
                f"{a.number} \u00b7 {'current owners' if a.is_active else 'former owner'}"
                + (f" ({_signed(a.balance_cents)})" if a.balance_cents else ""),
            )
            for a in accounts
        ],
        help_text="Payments and credits pay only charges of the same account.",
    )


def _signed(cents: int) -> str:
    return f"owes {format_cents(cents)}" if cents > 0 else f"credit {format_cents(-cents)}"


class ChargeForm(forms.Form):
    # A free-form "Other charge" is a charge-back now (owner decision
    # 2026-11-30, D146 addendum): Charge back a cost, with its rule, a second
    # board member and the owners' notice. Fees priced by rule (resale
    # certificates) post from their own pages.
    kind = forms.ChoiceField(choices=[(EntryKind.LATE_FEE, "Late fee (disabled pending review)")])
    amount_cents = MoneyField(label="Amount ($)")
    description = forms.CharField(max_length=200)

    def __init__(self, *args, accounts=(), **kwargs):
        super().__init__(*args, **kwargs)
        _account_field(self, accounts)


class CreditForm(forms.Form):
    amount_cents = MoneyField(label="Amount ($)")
    description = forms.CharField(max_length=200, label="Reason")

    def __init__(self, *args, accounts=(), **kwargs):
        super().__init__(*args, **kwargs)
        _account_field(self, accounts)


def _flash(request, fn, ok):
    try:
        result = fn()
    except (services.LedgerError, WorkflowError) as exc:
        messages.error(request, str(exc))
        return None
    messages.success(request, ok)
    return result


# --- Owner -----------------------------------------------------------------------------


def _ownership_start(user, lot_id):
    """Where the money pages start for someone on today's account: when
    that account began, whoever joined it later (D-OWN-ERA, owner
    2026-12-15: the household shares one account). Only for a person on the
    account (also the homeowner view, which has the previewed lot's scope)."""
    if lot_id not in policy.roles_for(user).account_lot_ids:
        return None
    return ledger_accounts.household_since(lot_id)


def _attach_receipts(user, lot_id, rows) -> None:
    """A Receipt link on each statement line that is an online payment
    (owner 2026-12-18, D-RECEIPT-LINE): the same PDF the receipt email
    carries. Only payments the viewer's scope reaches, on the account they
    were paid on: never a former owner's (SEC-001); the download view checks
    again."""
    from django.urls import reverse

    from ledger.accounts import current_account_id
    from payments.models import StripePayment

    entry_ids = [r.entry_id for r in rows if r.entry_id and r.payment_cents]
    # Refund lines get theirs even when no payment line is shown (CodeRabbit,
    # PR 293: a payment moved to another account after its refund).
    if not entry_ids:
        _attach_refund_receipts(user, lot_id, rows)
        return
    payments = {
        p.entry_id: p
        for p in StripePayment.objects.for_user(user).filter(
            lot_id=lot_id,
            entry_id__in=entry_ids,
            entry__account_id=current_account_id(lot_id),
        )
    }
    for r in rows:
        p = payments.get(r.entry_id)
        if p is not None:
            r.receipt_url = reverse("payment_receipt", args=[p.pk])
            r.receipt_number = p.receipt_number
    _attach_refund_receipts(user, lot_id, rows)


def _attach_refund_receipts(user, lot_id, rows) -> None:
    """The same receipt icon on each line that is an online refund (owner
    2026-12-19, D-REFUND-RECEIPT), scoped exactly like payment receipts:
    refunds of payments the viewer's scope reaches, booked on today's account;
    ``refund_receipt`` checks again."""
    from django.urls import reverse

    from ledger.accounts import current_account_id
    from ledger.models import LedgerEntry
    from payments.models import EventKind, StripeEvent
    from payments.refund_receipts import refund_id_of

    entry_ids = [r.entry_id for r in rows if r.entry_id and r.charge_cents and not r.receipt_url]
    if not entry_ids:
        return
    account_id = current_account_id(lot_id)
    refund_ids = {
        e.pk: refund_id_of(e)
        for e in LedgerEntry.objects.for_user(user).filter(
            pk__in=entry_ids, kind="refund", lot_id=lot_id, account_id=account_id
        )
    }
    refund_ids = {k: v for k, v in refund_ids.items() if v}
    if not refund_ids:
        return
    events = {
        e.stripe_id: e
        for e in StripeEvent.objects.for_user(user).filter(
            kind=EventKind.REFUND_SEEN,
            stripe_id__in=set(refund_ids.values()),
            payment__lot_id=lot_id,
        )
    }
    # The rows are the refund entries of this account, so a refund booked on the copy of a
    # moved payment shows here and never on the account it left (stand-in SIR-952).
    for r in rows:
        event = events.get(refund_ids.get(r.entry_id, ""))
        if event is not None:
            r.receipt_url = reverse("refund_receipt", args=[event.pk])
            r.receipt_number = event.receipt_number


def _autopay_short(lot_id: int, short: dict | None, a: dict) -> dict | None:
    """The "autopay won't clear this" note's words and links (D-AUTOPAY-SHORT)."""
    from payments import hub

    if not short:
        return None
    if short["annual"]:
        pays = term_text("the year's {terms}")
    elif short["with_installments"]:
        pays = term_text("each month's {term} and special assessment installments")
    else:
        pays = term_text("each month's {term}")
    left = format_cents(short["left_cents"])
    owed = "past due" if short["late"] else "owed now"
    amount = left.lstrip("$").replace(",", "")
    return {
        "lead": "Autopay won't clear this.",
        "text": (
            f"Your next automatic payment, on {short['when']:%b} {short['when'].day}, pays only "
            f"{pays}, so {left} {owed} stays on your account until you pay it."
        ),
        "pay_label": f"Pay {left} now",
        "pay_url": (hub.option_url(lot_id, hub.PAY, amount=amount) if a["can_pay_online"] else ""),
        "include_url": a["include_url"] if short["installments_cents"] else "",
        "installments": format_cents(short["installments_cents"]),
    }


# Auto-pay set-up and changes need only the signed-in session (D168
# withdrew D46's password or passkey re-check).
@login_required
def my_account(request):
    return render_my_account(request)


def _autopay_paused_words() -> str:
    from payments import autopay_pause, opening_hold

    return autopay_pause.owner_line() if autopay_pause.paused() else opening_hold.OWNER_LINE


def _autopay_waits(lot_id: int) -> bool:
    from payments import autopay_pause, opening_hold

    return autopay_pause.paused() or opening_hold.holds(lot_id)


def render_my_account(request, *, lot_id=None, option="", **state):
    """My account. Make a Payment (owner, 2026-11-29) opens the option named
    by ``?option=`` and ``?home=``, or, after a posted payment form,
    ``option`` for ``lot_id`` with that form's quote or error (``state``)."""
    from community.models import CommunityProfile
    from core import preview as owner_preview
    from ledger import go_live
    from payments import hub
    from payments.autopay import autopay_enabled
    from payments.autopay import for_payer as autopay_for_payer
    from payments.autopay import mark_upcoming as autopay_mark_upcoming
    from payments.autopay import paying as autopay_paying
    from payments.autopay import pays_installments as autopay_pays_installments
    from payments.autopay import shortfall as autopay_shortfall
    from payments.autopay import status_line as autopay_status_line
    from payments.bank_status import covers_balance
    from payments.bank_status import processing as bank_processing

    policy.require(request.user, "ledger.view_own")
    if lot_id is None:
        option, lot_id = hub.chosen(request)
        state = {}
    online = online_payments_enabled(request)
    payable = payable_lot_ids(request.user) if online else frozenset()
    accounts = []
    roles = policy.roles_for(request.user)
    for lot in Lot.objects.for_user(request.user).filter(pk__in=roles.account_lot_ids):
        since = _ownership_start(request.user, lot.pk)
        statement = services.owner_statement(lot.pk, since)
        # Today's ownership account only (D33-acctfix-1).
        open_charges = services.owner_open_charges(
            allocation.open_charges(lot.pk, since=since, account=CURRENT)
            if since is not None
            else []  # no account today: nothing is this household's (EXP-002)
        )
        accounts.append(
            {
                "lot": lot,
                "open_charges": open_charges,
                # U13: what the amount due is made of, under the amount.
                "made_of": services.due_breakdown(open_charges, statement.balance),
                "open_before": (
                    allocation.open_before(lot.pk, since, account=CURRENT) if since else 0
                ),
                "unapplied": allocation.unapplied_credit(lot.pk, account=CURRENT),
                "statement": statement,
                "period_years": period_statements.years(since or _account_opened(lot.pk)),
                # Newest first, the last three months shown and the rest
                # behind "Show full year" (0.67.0, WD-HOME-002).
                **_statement_parts(services.statement_rows(statement)),
                # Charge-backs on the statement, with their rule (0.54.0).
                "chargebacks": _chargebacks_on(request.user, statement),
                "due": services.amount_due(lot.pk),
                # Dues at each month's amount, and installments due (D149);
                # only the next 90 days (owner 2026-12-08, 0.88.0).
                "upcoming": services.upcoming_within(
                    statement.balance, lot_id=lot.pk, days=UPCOMING_DAYS
                ),
                "upcoming_days": UPCOMING_DAYS,
                "pay_options": payment_options(statement.balance) if online else [],
                "can_pay_online": lot.pk in payable,
                # Resale certificates are asked for by an owner on the deed
                # (WT-001): contacts see a line saying so, not a link to a 403.
                "is_owner": lot.pk in roles.owned_lot_ids,
                # Checks the association wrote to this account's owners (D52).
                "checks_to_you": _checks_to_you(lot.pk),
                # Payment plans (D76) and special assessments (D75).
                **_plans_and_special(request, lot.pk),
                **my_account_people(request.user, lot.pk),
            }
        )
        a = accounts[-1]
        _attach_receipts(request.user, lot.pk, a["rows"])
        # Bank payments on their way (owner, 2026-11-30): everyone who sees
        # the account, the current account and the viewer's own time only.
        a["bank_processing"] = bank_processing(request.user, lot.pk, since) if online else []
        # Automatic payments (D46): payers only, feature on.
        a["autopay"] = autopay_for_payer(request.user, lot) if online else None
        # #674: money paid ahead that runs short because the monthly amount rose.
        a["prepaid_gap"] = prepaid_gap.line_for_home(lot.pk) if statement.balance < 0 else ""
        # The go-live grace period's line (owner, 2026-12-01).
        a["grace"] = go_live.owner_line(lot.pk)
        # G3 (owner 2026-12-21): before the portal's first charge, nothing is
        # due here; owners keep paying as they do today.
        a["first_charge"] = go_live.nothing_due_words()
        # The one-line status, for everyone who sees the account (2026-11-29).
        a["autopay_line"] = autopay_status_line(lot.pk) if online else None
        # G6: the board paused every automatic payment.
        a["autopay_paused"] = (
            bool(a["autopay_line"])
            # only homes whose autopay is on (SIR-505, SIR-604)
            and a["autopay_line"]["chip"]
            not in ("Autopay: Off", "Autopay: Paused", "Autopay: Being set up")
            and _autopay_waits(lot.pk)
        )
        # Which upcoming charges autopay pays (B082): the dues, and special
        # assessment installments only when the payer included them in the
        # monthly payment (owner 2026-12-10); never a payment plan installment.
        a["autopay_paying"] = bool(online and autopay_paying(lot.pk))
        a["autopay_installments"] = a["autopay_paying"] and autopay_pays_installments(lot.pk)
        autopay_mark_upcoming(lot.pk, a["upcoming"], on=a["autopay_paying"])
        # How to pay an installment autopay does not pay (owner 2026-12-10):
        # Pay now, or include special assessments in monthly auto-pay.
        a["pay_now_url"] = (
            hub.option_url(lot.pk, hub.PAY)
            if a["can_pay_online"] and not a["first_charge"]  # SIR-603: nothing taken yet
            else ""
        )
        a["include_url"] = (
            hub.option_url(lot.pk, hub.MONTHLY, include=1)
            if a["can_pay_online"]
            and a["autopay"]
            and a["autopay"]["status"] == "on"
            and a["autopay"]["schedule"] != hub.ANNUAL
            else ""
        )
        # Owner 2026-12-14: with a special assessment still to pay, a line
        # under the autopay status says whether autopay includes it, with
        # "Include in monthly payment" when it does not.
        a["special_autopay"] = (
            {"included": a["autopay_installments"], "include_url": a["include_url"]}
            if a["autopay_paying"]
            and any(
                row["status"] in ("due", "upcoming")
                for sa in a["special_assessments"]
                for row in sa.get("installments", [])
            )
            else None
        )
        # Owner 2026-12-18 (D-AUTOPAY-SHORT): autopay never pays an open
        # balance, so say when the next payment won't clear what is owed now,
        # with Pay (the rest prefilled) and Include in monthly payment.
        a["autopay_short"] = (
            _autopay_short(lot.pk, autopay_shortfall(lot.pk), a)
            if a["can_pay_online"]
            and a["autopay_line"]
            and a["autopay_line"]["tone"] == "success"
            # Nothing is paid here before the first portal charge (G3; #426 SIR-701).
            and not a["first_charge"]
            else None
        )
        if a["autopay_line"] and a["autopay_line"]["fix"] and a["autopay"]:
            schedule = a["autopay"]["schedule"] or hub.MONTHLY
            a["autopay_line"]["fix_url"] = hub.option_url(lot.pk, schedule)
        # Make a Payment: payers only, online payments on.
        a["make_payment"] = (
            hub.panel(
                request,
                lot,
                option=option if lot.pk == lot_id else "",
                autopay_info=a["autopay"],
                **(state if lot.pk == lot_id else {}),
            )
            if a["can_pay_online"]
            else None
        )
        a["payments_ending"] = hub.ending(request.user, lot, online=online)
        # Preview as owner (owner 2026-11-30): the preview cannot pay, so say
        # where the owner's Make a Payment panel would be instead of hiding it.
        a["preview_pay_note"] = bool(
            online
            and a["make_payment"] is None
            and statement.balance > 0
            and owner_preview.current_for(request.user) is not None
        )
        # Bank payments on their way that cover the whole amount due (owner
        # 2026-12-13): "Payment processing" instead of "Past due", and the pay
        # buttons stay but are not drawn as the urgent next step.
        a["processing_full"] = covers_balance(a["bank_processing"], statement.balance)
        if a["make_payment"] is not None:
            # A payment already on its way: say so beside the form, never block.
            a["make_payment"]["processing"] = a["bank_processing"]
            a["make_payment"]["calm"] = a["processing_full"]
    profile = CommunityProfile.get()
    return render(
        request,
        "ledger/my_account.html",
        {
            "accounts": accounts,
            "online": online,
            "can_request_resale": policy.can(request.user, "resale.request")
            and any(a["is_owner"] for a in accounts),
            "test_mode": online and not payments_config().livemode,
            "disclosure": disclosure() if online else "",
            "payable_to": profile.legal_name,
            # No mailing address yet: those who may set it get a link to it.
            "can_set_remit": policy.can(request.user, "community.manage_rules"),
            "remit_lines": [line for line in profile.remit_to.splitlines() if line.strip()],
            # Owner, 2026-12-01: check instructions only while checks are accepted.
            "checks_ok": checks_accepted(request),
            "autopay_paused_words": _autopay_paused_words(),
            # D-FEES (owner 2026-12-17): the check fee, before the owner pays by check.
            "check_fee_words": check_fee_words(),
            "autopay_on": online and autopay_enabled(request),
        },
    )


STATEMENT_RECENT_MONTHS = 3
# My account's Upcoming charges (owner 2026-12-08: "We should show the next 90
# days only, and title it 'Upcoming Charges (next 90 days)'").
UPCOMING_DAYS = 90


def _statement_parts(rows, today=None) -> dict:
    """My account's statement newest first (0.67.0, WD-HOME-002): the lines
    of the last three months (this one and the two before) in ``recent``,
    the earlier ones (and the balance brought forward) in ``older``."""
    today = today or timezone.localdate()
    month = today.month - (STATEMENT_RECENT_MONTHS - 1)
    year = today.year
    while month < 1:
        month += 12
        year -= 1
    start = datetime.date(year, month, 1)
    newest = list(reversed(rows))
    return {
        "rows": newest,
        "recent_rows": [r for r in newest if r.posted_on and r.posted_on >= start],
        "older_rows": [r for r in newest if not r.posted_on or r.posted_on < start],
        "recent_from": start,
    }


def _features_enabled(key: str, request) -> bool:
    from core import features

    return features.enabled(key, request)


def _plans_and_special(request, lot_id: int) -> dict:
    """My account (D75, D76): the home's current payment plan and its special
    assessments, while those features are on."""
    from core import features
    from ledger import payment_plans, special_assessments

    out = {"payment_plans": [], "special_assessments": []}
    if features.enabled("payment_plans", request):
        out["payment_plans"] = payment_plans.for_owner(request.user, lot_id)
    if features.enabled("special_assessments", request):
        out["special_assessments"] = special_assessments.for_lot(lot_id)
    return out


def _checks_to_you(lot_id: int) -> list[dict]:
    from ledger import disbursements

    return disbursements.checks_for_account(ledger_accounts.current_account_id(lot_id))


def _numbered(rows) -> list:
    """Resale requests with their lot-based numbers (117-01) in one query."""
    rows = list(rows)
    ResaleRequest.fill_numbers(rows)
    return rows


@login_required
def my_statement_pdf(request, lot_id):
    policy.require(request.user, "ledger.view_own")
    if lot_id not in policy.roles_for(request.user).account_lot_ids:
        raise Http404
    lot = get_object_or_404(Lot.objects.for_user(request.user), pk=lot_id)
    since = _ownership_start(request.user, lot.pk)
    if request.GET.get("period"):
        # "Statement for..." (0.55): today's account, from this owner's
        # ownership start to today, whatever dates were asked for.
        return _period_statement(
            request,
            lot,
            ledger_accounts.current_account_id(lot.pk),
            lo=since or _account_opened(lot.pk),
            back=reverse("my_account"),
        )
    record_event(
        "ledger.statement_downloaded",
        request=request,
        actor=request.user,
        target=lot,
        metadata={"lot_id": lot.pk},
    )
    return pdf_response(
        services.statement_pdf(lot, since=since),
        f"statement-lot-{lot.number}.pdf",
    )


def _account_opened(lot_id: int):
    """When today's account of the home opened (a household member has
    no ownership start of their own)."""
    from community.models import Account
    from core.scoping import system_access

    with system_access("period statement account"):
        return (
            Account.objects.filter(pk=ledger_accounts.current_account_id(lot_id))
            .values_list("opened_on", flat=True)
            .first()
        )


def _statement_sends(user, lot_id: int) -> list[dict]:
    if not policy.can(user, "statements.send"):
        return []
    from ledger import statement_send

    return statement_send.history(lot_id)


def _paper_statements(user, lot_id: int) -> list[dict]:
    if not policy.can(user, "mail.print"):
        return []
    from comms.services import paper_statements_for_lot

    return paper_statements_for_lot(lot_id)


def _period_statement(request, lot, account_id, *, lo, hi=None, back: str):
    return period_statements.download(request, lot, account_id, lo=lo, hi=hi, back=back)


# --- Board ledger ----------------------------------------------------------------------------


def _finance(request):
    if not (policy.can(request.user, "finance.view") or policy.can(request.user, "ledger.manage")):
        policy.require(request.user, "finance.view")


def _month(value: str) -> tuple[int, int]:
    """'2026-12' from a month picker -> (2026, 12); (0, 0) when not valid."""
    try:
        year, month = (int(part) for part in (value or "").strip().split("-"))
    except ValueError:
        return 0, 0
    if not (2000 <= year <= 2100 and 1 <= month <= 12):
        return 0, 0
    return year, month


@login_required
def ledger_home(request):
    _finance(request)
    if request.method == "POST" and request.POST.get("action") == "late_fees":
        today = timezone.localdate()
        _flash(
            request,
            lambda: late_fee_auto.post_by_hand(today, actor=request.user, request=request),
            "Late fees posted to the homes on the late list.",
        )
        return redirect("ledger_home")
    if request.method == "POST":
        year, month = _month(request.POST.get("period", ""))
        if not year:
            messages.error(request, "Choose the month to charge.")
            return redirect("ledger_home")
        from community import owned_homes

        without = owned_homes.uncounted_homes(datetime.date(year, month, 1))
        _flash(
            request,
            lambda: services.post_monthly_assessments(
                year=year, month=month, actor=request.user, request=request
            ),
            term_text("Monthly {term} posted (homes already charged for that month were skipped).")
            + (f" {owned_homes.no_charge_words(without)}." if without else ""),
        )
        return redirect("ledger_home")
    bal = services.balances()
    lots = sorted(Lot.objects.for_user(request.user), key=lambda lot: lot.sort_key)
    today = timezone.localdate()
    next_month = (today.replace(day=1) + datetime.timedelta(days=32)).replace(day=1)
    with_balance = request.GET.get("balance") == "1"
    # With automatic posting on, the card shows its status instead of the
    # picker, and the button only when this month's run looks missed (D48).
    from ledger import go_live

    auto_post = bool(rule("dues.auto_post"))
    auto = services.auto_post_status() if auto_post else None
    if auto is not None:
        from ledger import autopost

        missed = autopost.missed()
        auto["missed"] = missed is not None
        auto["reason_text"] = missed["reason_text"] if missed else ""
        auto["next"] = autopost.next_run(auto)
        auto["waiting"] = go_live.posting_waits(auto["month"])
        # Months no run takes: posted here by hand (D-FIRST-CHARGE-WAITS).
        auto["skipped"] = go_live.skipped_month(today)
        auto["by_hand"] = auto["skipped"] or go_live.awaiting_first_charge_date(auto["month"])
    # Months in words, not the browser's month grid (D48): the next month not
    # yet posted is chosen, starting from next month, or this month when it was missed.
    default_period = f"{next_month:%Y-%m}"
    # Months before the portal's first charge are never posted (G3): not
    # offered (#452; posting one is refused anyway), unless already posted.
    month_options = [
        m
        for m in services.assessment_months(today)
        if m["posted"] or not go_live.period_before_first_charge(*map(int, m["value"].split("-")))
    ]
    open_months = [
        m["value"]
        for m in month_options
        if not m["posted"]
        and not go_live.period_before_first_charge(*map(int, m["value"].split("-")))
    ]
    if services.this_month_missed(month_options, today):
        default_period = f"{today:%Y-%m}"  # D-GOLIVE-FIXES
    if auto is not None and auto["skipped"]:
        default_period = f"{auto['skipped']:%Y-%m}"
    if default_period not in open_months:
        later = [v for v in open_months if v > default_period]
        default_period = later[0] if later else (open_months[-1] if open_months else "")
    # The amount in effect for the month shown (D149): each option names its own.
    shown = auto["period"] if auto is not None else default_period
    if not default_period and go_live.before_first_charge():
        shown = f"{go_live.first_charge_on():%Y-%m}"
    dues = services.dues_amount_for_period(shown) if shown else 0
    if not dues:
        dues = max((m["amount_cents"] for m in month_options), default=0)
    return render(
        request,
        "ledger/home.html",
        {
            # "With a balance" filter (WT-029): homes owing or in credit.
            "rows": [
                (lot, bal.get(lot.pk, 0)) for lot in lots if not with_balance or bal.get(lot.pk, 0)
            ],
            "with_balance": with_balance,
            "home_count": len(lots),
            # Counts on the filter links, and how many paid-up homes the
            # "With a balance" view leaves out (WT-037).
            "balance_count": (owing := sum(1 for lot in lots if bal.get(lot.pk, 0))),
            "paid_up_count": len(lots) - owing,
            "total_owed": sum(v for v in bal.values() if v > 0),
            "total_credit": -sum(v for v in bal.values() if v < 0),
            "default_period": default_period,
            "month_options": month_options,
            # Only while its month is not offered yet (SIR-507).
            "first_charge_on": go_live.before_first_charge()
            if shown not in {m["value"] for m in month_options}
            else None,
            "auto_post": auto_post,
            "auto": auto,
            "can_change_settings": policy.can(request.user, "community.manage_rules"),
            "dues_cents": dues,
            "dues_lots": len(lots),
            "dues_total": dues * len(lots),
            "can_manage": policy.can(request.user, "ledger.manage"),
            "late": late_fee_auto.rows(today),
            "late_fee": rule_with_citation("late_fee.cents"),
            "late_auto": late_fee_auto.panel(today),
            "late_fee_cited": services.late_fee_cited(),
            "can_post_late_fees": policy.can(request.user, "late_fee.post"),
        },
    )


LEDGER_PAGE_SIZE = 25


@login_required
def lot_ledger(request, pk):
    _finance(request)
    lot = get_object_or_404(Lot.objects.for_user(request.user), pk=pk)
    entries = list(
        LedgerEntry.objects.for_user(request.user).filter(lot=lot).select_related("reversed_by")
    )
    notes = services.moved_notes(entries)
    from ledger.returned_checks import RETURNABLE, method_of

    running = 0
    for e in entries:
        e.moved_note = notes.get(e.pk, "")
        # U10: the home's balance after each entry, as on the statement.
        running += e.amount_cents
        e.running_cents = running
        # 0.55.0: "Check returned by the bank" on a paper or bank payment.
        e.returnable = (
            e.kind == EntryKind.PAYMENT
            and method_of(e) in RETURNABLE
            and getattr(e, "reversed_by", None) is None
        )
    # D100: the entries a page at a time, newest first, so the first page holds
    # the recent activity and its Reverse / Move actions (review BUG-002,
    # 0.46.0). The balance and ages above use all of them; the Statement PDF
    # lists every entry in date order.
    from core.lists import paginate

    page = paginate(request, entries[::-1], LEDGER_PAGE_SIZE)
    # D-REFUND-REQUEST: "Refund this payment" on an online payment, and the
    # home's refund requests (the board's; payments.manage asks).
    from payments import pay_codes
    from payments import services as payment_services

    refundable = (
        payment_services.refundable_entry_ids(lot.pk)
        if policy.can(request.user, "payments.manage")
        else {}
    )
    from operations import claim_credit

    claims = claim_credit.claims_on(lot)  # undone from the claim, never reversed here
    for e in page:
        e.claim_id = claims.get(e.pk)
        e.refund_payment_id = (
            refundable.get(e.pk) if getattr(e, "reversed_by", None) is None else None
        )
    open_charges = allocation.open_charges(lot.pk)
    lot_accounts = ledger_accounts.lot_accounts(lot.pk)
    # Own matters (D65): one's own home's account is read here like any
    # other, but entries on it are another board member's to make.
    own = conflicts.own_matter(request.user, lot)
    # Reversing an owner's charge (D146): the board reverses; the manager
    # proposes, except an entry they posted today.
    from ledger import charge_reversals, disbursements

    waiting_reversals = charge_reversals.waiting_for_lot(request.user, lot.pk)
    for req in waiting_reversals:
        req.can_decide = charge_reversals.may_approve(request.user, req)
        req.can_withdraw = req.proposed_by_id == request.user.pk
    return render(
        request,
        "ledger/lot.html",
        {
            "lot": lot,
            "waiting_reversals": waiting_reversals,
            "pay_codes_working": 0 if own else pay_codes.working_count(request.user, lot),
            "refund_requests": payment_services.refund_requests_for_lot(request.user, lot.pk),
            "waiting_reversal_entry_ids": {r.entry_id for r in waiting_reversals},
            "credit_is_proposal": not policy.can(request.user, "ledger.credit_owner"),
            "propose_only_ids": {
                e.pk for e in page if not services.reverses_alone(request.user, e)
            },
            "charge_again": {} if own else services.charge_again_choices(lot, entries),
            # A refund by check is taken back by voiding the check (#650).
            "refund_check_ids": disbursements.check_entry_ids(e.pk for e in page),
            "own_matter": own,
            "own_note": conflicts.note_for(lot, request.user),
            # On one's own home it stays unseen, as for every owner; the only board
            # member (D177) sees that there is one, to lift it, but not why.
            "hold": None if own else collection_holds.in_force(lot.pk),
            "hold_is_own": conflicts.is_own(request.user, lot),
            "hold_reasons": HoldReason.choices,
            "can_hold": policy.can(request.user, collection_holds.PLACE) and not own,
            "can_lift": policy.can(request.user, collection_holds.LIFT) and not own,
            "entries": page,
            "page": page,
            "entry_count": len(entries),
            "balance": services.balance(lot.pk),
            "aging": (aging := services.aging(lot.pk)),
            "aging_columns": services.aging_columns(aging),
            "can_manage": policy.can(request.user, "ledger.manage") and not own,
            # Bad-debt write-offs (0.55.0): propose from the account's open charges.
            "can_write_off": policy.can(request.user, "writeoff.propose")
            and not own
            and _writeoff_candidates(lot.pk, open_charges),
            "can_reassign": policy.can(request.user, "ledger.reassign")
            and len(lot_accounts) > 1
            and not own,
            "lot_accounts": lot_accounts,
            "period_years": period_statements.years(
                min((a.opened_on for a in lot_accounts), default=None)
            ),
            # One home's statement sent now (owner 2026-12-02).
            "can_send_statement": policy.can(request.user, "statements.send") and not own,
            "statement_sends": _statement_sends(request.user, lot.pk),
            # Paper statements mailed to this home (0.55, the paper mail log).
            "paper_statements": _paper_statements(request.user, lot.pk),
            "open_charges": open_charges,
            # Former owners' accounts with money still owed either way.
            "former_accounts": [a for a in lot_accounts if not a.is_active and a.balance_cents],
            # Dated when nobody owned the home on record (D-OWN-ERA).
            "no_owner_cents": services.balance(lot.pk, account=None) if lot_accounts else 0,
            "payment_form": PaymentForm(
                open_charges=open_charges,
                accounts=lot_accounts,
                initial=(closing := _closing_payment(request, lot)),
            ),
            "closing_payment": closing,
            # Ids of their own: each has an Amount and a Description box on the same page.
            "charge_form": ChargeForm(accounts=lot_accounts, auto_id="charge-%s"),
            "credit_form": CreditForm(accounts=lot_accounts, auto_id="credit-%s"),
            "move_notices": services.open_move_notices(lot.pk, user=request.user),
            "open_case": CollectionCase.objects.for_user(request.user)
            .filter(lot=lot)
            .exclude(state="closed")
            .first(),
        },
    )


def _closing_payment(request, lot) -> dict:
    """The payment form filled in from a payoff page (``?payoff=<request>``,
    D-PAYOFF): what the seller's account gets of the closing's check. The
    buyer's capital contribution is recorded with the transfer."""
    from core.money import format_cents

    wanted = request.POST.get("payoff", "") or request.GET.get("payoff", "")
    if not (wanted.isascii() and wanted.isdigit()) or len(wanted) > 9:
        return {}
    req = ResaleRequest.objects.for_user(request.user).filter(pk=wanted, lot=lot).first()
    revisions = services.certificate_revisions(req) if req is not None else []
    if not revisions or revisions[-1].payoff_cents is None:
        return {}
    cents = revisions[-1].payoff_cents - (revisions[-1].payoff_contribution_cents or 0)
    if not cents:
        return {}
    return {
        "amount_cents": format_cents(cents).lstrip("$"),
        "account_id": req.account_id,
        "request": req,
    }


def _writeoff_candidates(lot_id, open_charges) -> bool:
    """Open charges not already in a write-off waiting for the board."""
    from ledger.writeoffs import pending_charge_ids

    pending = pending_charge_ids(lot_id) if open_charges else set()
    return any(c.entry.pk not in pending for c in open_charges)


@login_required
@require_POST
def lot_ledger_action(request, pk, action):
    _finance(request)
    lot = get_object_or_404(Lot.objects.for_user(request.user), pk=pk)
    actor = request.user
    lot_accounts = ledger_accounts.lot_accounts(lot.pk)
    if action == "payment":
        form = PaymentForm(
            request.POST, open_charges=allocation.open_charges(lot.pk), accounts=lot_accounts
        )
        if form.is_valid():
            from ledger import payoff as payoffs

            closing = _closing_payment(request, lot).get("request")
            pays_closing = closing is not None and payoffs.pays(
                closing, lot.pk, form.cleaned_data.get("account_id") or closing.account_id
            )
            _flash(
                request,
                lambda: services.record_payment(
                    lot=lot,
                    closing=closing,
                    actor=actor,
                    request=request,
                    **form.cleaned_data,
                ),
                "Payment recorded as the closing's payment, so its payoff page counts as paid."
                if pays_closing
                else "Payment recorded.",
            )
    elif action == "charge":
        form = ChargeForm(request.POST, accounts=lot_accounts)
        if form.is_valid():
            _flash(
                request,
                lambda: services.post_charge(
                    lot=lot, actor=actor, request=request, **form.cleaned_data
                ),
                "Charge posted.",
            )
    elif action == "credit":
        form = CreditForm(request.POST, accounts=lot_accounts)
        if form.is_valid():
            if policy.can(actor, "ledger.credit_owner"):
                _flash(
                    request,
                    lambda: services.post_credit(
                        lot=lot, actor=actor, request=request, **form.cleaned_data
                    ),
                    "Credit posted.",
                )
            else:
                # The manager's credit is a proposal a board member approves
                # (owner decision 2026-11-30, D146 addendum B).
                from ledger import charge_reversals

                data = form.cleaned_data
                _flash(
                    request,
                    lambda: charge_reversals.propose_credit(
                        lot=lot,
                        amount_cents=data["amount_cents"],
                        reason=data["description"],
                        account_id=data.get("account_id"),
                        actor=actor,
                        request=request,
                    ),
                    "Credit proposed. A board member approves it before it posts.",
                )
    elif action == "reverse":
        entry = get_object_or_404(
            LedgerEntry.objects.for_user(actor), pk=request.POST.get("entry"), lot=lot
        )
        _flash(
            request,
            lambda: services.reverse_entry(
                entry, reason=request.POST.get("reason", ""), actor=actor, request=request
            ),
            "Reversal posted.",
        )
    elif action == "chargeagain":
        entry = get_object_or_404(
            LedgerEntry.objects.for_user(actor), pk=request.POST.get("entry"), lot=lot
        )
        shown = request.POST.get("cents", "")
        _flash(
            request,
            lambda: services.charge_month_again(
                entry,
                seen_cents=int(shown) if shown.isdecimal() else 0,  # 0: never the amount
                actor=actor,
                request=request,
            ),
            "The month is charged again.",
        )
    elif action == "hold":
        _flash(
            request,
            lambda: collection_holds.place(
                lot,
                reason=request.POST.get("reason", ""),
                note=request.POST.get("note", ""),
                actor=actor,
                request=request,
            ),
            "On hold: no reminder, notice or late fee goes to this home until the board lifts it.",
        )
    elif action == "lifthold":
        former = request.POST.get("former", "")  # a former owner's account, from Collections
        seen = request.POST.get("hold", "")
        _flash(
            request,
            lambda: collection_holds.lift(
                lot,
                note=request.POST.get("note", ""),
                actor=actor,
                request=request,
                former=int(former) if former.isdecimal() else None,
                seen=int(seen) if seen.isdecimal() else None,
            ),
            "The hold is lifted.",
        )
    elif action == "proposereversal":
        from ledger import charge_reversals

        entry = get_object_or_404(
            LedgerEntry.objects.for_user(actor), pk=request.POST.get("entry"), lot=lot
        )
        _flash(
            request,
            lambda: charge_reversals.propose(
                entry, reason=request.POST.get("reason", ""), actor=actor, request=request
            ),
            "Reversal proposed. A board member approves it before it posts.",
        )
    elif action in ("approvereversal", "refusereversal"):
        from ledger import charge_reversals
        from ledger.models import ChargeReversalRequest

        req = get_object_or_404(
            ChargeReversalRequest.objects.for_user(actor), pk=request.POST.get("proposal"), lot=lot
        )
        if action == "approvereversal":
            _flash(
                request,
                lambda: charge_reversals.approve(
                    req, note=request.POST.get("note", ""), actor=actor, request=request
                ),
                "Approved and posted.",
            )
        else:
            _flash(
                request,
                lambda: charge_reversals.refuse(
                    req, note=request.POST.get("note", ""), actor=actor, request=request
                ),
                "Withdrawn." if req.proposed_by_id == actor.pk else "Refused.",
            )
    elif action == "reassign":
        entry = get_object_or_404(
            LedgerEntry.objects.for_user(actor), pk=request.POST.get("entry"), lot=lot
        )
        try:
            account_id = int(request.POST.get("account") or 0)
        except ValueError:
            account_id = 0
        _flash(
            request,
            lambda: services.reassign_entry(
                entry,
                account_id=account_id,
                reason=request.POST.get("reason", ""),
                actor=actor,
                request=request,
            ),
            "Moved. The original is reversed on its old account and a copy is on the chosen one.",
        )
    elif action == "movechecked":
        from ledger.models import EntryMoveNotice

        notice = get_object_or_404(
            EntryMoveNotice.objects.for_user(actor),
            pk=request.POST.get("notice"),
            lot=lot,
        )
        _flash(
            request,
            lambda: services.check_move_notice(notice, actor=actor, request=request),
            "Moved entries marked checked.",
        )
    elif action == "cancelpaycodes":
        from payments import pay_codes

        if pay_codes.cancel_all(actor, lot, request=request):
            messages.success(
                request, "Pay codes canceled. This home's next statement brings a new one."
            )
        else:
            messages.info(request, "No pay code of this home works now. Nothing to cancel.")
    elif action == "collection":
        # "Open collection case": go to the lot's open case, creating it if
        # there is none yet.
        policy.require(actor, "collections.manage")
        existing = (
            CollectionCase.objects.for_user(actor).filter(lot=lot).exclude(state="closed").first()
        )
        if existing is not None:
            return redirect("collection_detail", pk=existing.pk)
        case = _flash(
            request,
            lambda: services.open_case(lot=lot, actor=actor, request=request),
            "Collection case opened.",
        )
        if case:
            return redirect("collection_detail", pk=case.pk)
    else:
        raise Http404
    return redirect("lot_ledger", pk=lot.pk)


# Three rows to start (WT-033); "Add another row" adds more without losing
# what was typed (in place with JavaScript, by re-posting the form without).
BATCH_ROWS = 3
BATCH_MAX_ROWS = 60


def _batch_row(request, i, lots_by_pk, today):
    """One row of the Record payments form: (values, payment or None, errors)."""
    from core.money import parse_cents

    values = {
        "lot": (request.POST.get(f"lot_{i}") or "").strip(),
        "amount": (request.POST.get(f"amount_{i}") or "").strip(),
        "check": " ".join((request.POST.get(f"check_{i}") or "").split())[:40],
        "date": (request.POST.get(f"date_{i}") or "").strip(),
    }
    if not (values["lot"] or values["amount"] or values["check"]):
        return values, None, []
    errors = []
    # The home is typed or picked by street address (D96; a lot number is
    # still accepted), resolved among the homes this person may post to.
    from community import home_picker

    try:
        lot = home_picker.resolve(values["lot"], lots_by_pk.values())
    except home_picker.HomeNotFound as exc:
        lot = None
        errors.append(exc.message)
    else:
        if lot is None:
            errors.append("Choose the home: type part of its address.")
    try:
        amount = parse_cents(values["amount"])
    except ValueError:
        amount = None
        errors.append("Enter the amount in dollars, e.g. 75.00.")
    try:
        received_on = datetime.date.fromisoformat(values["date"]) if values["date"] else today
    except ValueError:
        received_on = None
        errors.append("Enter the date received.")
    if errors:
        return values, None, errors
    payment = services.BatchPayment(lot, amount, received_on, values["check"])
    return values, payment, services.check_payment(payment, today=today)


@login_required
def record_payments(request):
    """Enter a stack of checks on one page (managers and the board), then
    offer to put them in a deposit."""
    from ledger import accounting as acc

    policy.require(request.user, "ledger.manage")
    today = timezone.localdate()
    if request.method == "POST" and request.POST.get("section") == "deposit":
        policy.require(request.user, "accounting.manage")
        try:
            acc.create_deposit(
                entry_ids=[
                    i for i in request.POST.getlist("entries") if i.isascii() and i.isdigit()
                ],
                deposited_on=_date(request.POST.get("deposited_on"), today),
                bank_reference=request.POST.get("bank_reference", ""),
                actor=request.user,
                request=request,
            )
        except acc.AccountingError as exc:
            messages.error(request, str(exc))
            return redirect("record_payments")
        messages.success(request, "Deposit recorded.")
        return redirect("accounting")
    lots = list(Lot.objects.for_user(request.user).order_by("street_address", "number"))
    lots_by_pk = {lot.pk: lot for lot in lots}
    try:
        count = int(request.POST.get("rows") or request.GET.get("rows") or BATCH_ROWS)
    except ValueError:
        count = BATCH_ROWS
    count = max(1, min(count, BATCH_MAX_ROWS))
    rows = [{"values": {"date": today.isoformat()}, "errors": []} for _ in range(count)]
    if request.method == "POST" and request.POST.get("more"):
        # "Add another row" without JavaScript: the same rows as typed, one
        # more empty row, nothing checked or recorded yet.
        for i in range(count):
            values, _payment, _errors = _batch_row(request, i, lots_by_pk, today)
            rows[i] = {"values": values, "errors": []}
        if count < BATCH_MAX_ROWS:
            rows.append({"values": {"date": today.isoformat()}, "errors": []})
            count += 1
    elif request.method == "POST":
        payments, has_errors = [], False
        for i in range(count):
            values, payment, errors = _batch_row(request, i, lots_by_pk, today)
            rows[i] = {"values": values, "errors": errors}
            has_errors = has_errors or bool(errors)
            if payment and not errors:
                payments.append(payment)
        if not has_errors:
            try:
                entries = services.record_payments(payments, actor=request.user, request=request)
            except services.LedgerError as exc:
                messages.error(request, str(exc))
            else:
                messages.success(request, f"{len(entries)} payment(s) recorded.")
                ids = ",".join(str(e.pk) for e in entries)
                return redirect(f"{request.path}?recorded={ids}")
        else:
            messages.error(request, "Fix the rows marked below; nothing was recorded.")
    for i, row in enumerate(rows):
        row["name"], row["err_id"] = f"lot_{i}", f"err_{i}"
    recorded = []
    ids = [
        int(i) for i in request.GET.get("recorded", "").split(",") if i.isascii() and i.isdigit()
    ][:100]
    if ids and request.method == "GET":
        undeposited = {e.pk for e in acc.undeposited_payments()}
        recorded = [
            (e, e.pk in undeposited)
            for e in LedgerEntry.objects.for_user(request.user)
            .filter(pk__in=ids, kind=EntryKind.PAYMENT)
            .select_related("lot")
        ]
    return render(
        request,
        "ledger/record_payments.html",
        {
            "lots": lots,
            "rows": rows,
            "row_count": count,
            "max_rows": BATCH_MAX_ROWS,
            "today": today,
            "recorded": recorded,
            "recorded_total": sum(-e.amount_cents for e, _ in recorded),
            "can_deposit": policy.can(request.user, "accounting.manage")
            and any(open_ for _, open_ in recorded),
        },
    )


@login_required
def lot_statement_pdf(request, pk, kind):
    _finance(request)
    lot = get_object_or_404(Lot.objects.for_user(request.user), pk=pk)
    if kind == "statement" and request.GET.get("period"):
        # The board's "Statement for..." (0.55): any of this home's accounts
        # (today's by default), any dates up to today.
        account_id = request.GET.get("account") or ledger_accounts.current_account_id(lot.pk)
        try:
            account_id = int(account_id)
        except (TypeError, ValueError):
            raise Http404 from None
        return _period_statement(
            request, lot, account_id, lo=None, back=reverse("lot_ledger", args=[lot.pk])
        )
    record_event(
        "ledger.statement_downloaded",
        request=request,
        actor=request.user,
        target=lot,
        metadata={"lot_id": lot.pk},
    )
    return pdf_response(
        # The board prints this to mail: the prefer-email box (owner 2026-12-02).
        services.statement_pdf(lot, reminder=kind == "reminder", mailed=True),
        f"{kind}-lot-{lot.number}.pdf",
    )


def _mail_classes():
    from comms.document_send import CLASSES

    return CLASSES


def _statement_question(plan) -> dict:
    """How the statement goes and each mail class's price, for the question before
    it is sent (D-ASK)."""
    if plan is None:
        return {}
    from core.money import format_cents
    from core.send_confirm import ways

    parts = [ways(email=len(plan.emails))]
    rows = [(value, label, "") for value, label in _mail_classes()]
    if plan.letters:
        n, prices = len(plan.letters), plan.service["prices"]
        how = plan.service["how"]
        parts.append(f"{n} letter{'s' if n != 1 else ''} {how[0].lower()}{how[1:]}")
        rows = [
            (value, label, f"{label}, about {format_cents(prices[value])}" if prices else "")
            for value, label, _how in rows
        ]
    return {"ask_how": "; ".join(filter(None, parts)), "mail_rows": rows}


@login_required
def lot_statement_send(request, pk):
    """Send this home's statement now (owner 2026-12-02): GET shows the
    choices and, once chosen, who gets it and how (nothing is sent by
    looking); POST sends. Another home, or one the reader may not see, is
    not found; the permission is ``statements.send`` (board and manager),
    never on one's own home."""
    from ledger import statement_send

    lot = get_object_or_404(Lot.objects.for_user(request.user), pk=pk)
    policy.require(request.user, "statements.send")
    back = reverse("lot_ledger", args=[lot.pk])
    own = conflicts.own_matter(request.user, lot)
    account = statement_send.current_account(lot)
    data = request.POST if request.method == "POST" else request.GET
    channel = data.get("channel", "")
    period = data.get("period", "") or statement_send.CURRENT
    if period in ("year", "fiscal", "range"):
        # From "Statement for..." on the home's account page (owner 2026-12-04).
        chosen = str(data.get("account") or "")
        if account is not None and chosen and chosen != str(account.pk):
            messages.error(
                request,
                "Send goes to the current owners only. Download a former owners' "
                "statement and print it.",
            )
            return redirect(back)
        try:
            period = statement_send.custom_key(data)
        except statement_send.StatementSendError as exc:
            messages.error(request, str(exc))
            return redirect(back)
    if request.method == "POST":
        try:
            result = statement_send.send(
                lot,
                channel=channel,
                period=period,
                again=data.get("again") == "1",
                mail_class=data.get("mail_class") or "first_class",
                actor=request.user,
                request=request,
            )
        except statement_send.SentRecently as exc:
            messages.warning(request, str(exc))
            query = f"?channel={channel}&period={period}&again=1"
            return redirect(reverse("lot_statement_send", args=[lot.pk]) + query)
        except statement_send.StatementSendError as exc:
            messages.error(request, str(exc))
            return redirect(back)
        messages.success(request, statement_send.result_message(result))
        return redirect(back)
    plan = error = None
    if channel and not own and account is not None:
        try:
            plan = statement_send.plan(lot, channel=channel, period=period, actor=request.user)
        except statement_send.StatementSendError as exc:
            error = str(exc)
    return render(
        request,
        "ledger/statement_send.html",
        {
            "lot": lot,
            "own_matter": own,
            "own_note": conflicts.note_for(lot, request.user),
            "account": account,
            "channels": statement_send.StatementSend.CHANNELS,
            "channel": channel or statement_send.CHOSEN,
            "period": period,
            "periods": statement_send.offered(account, period) if account else [],
            "plan": plan,
            "error": error,
            "again": data.get("again") == "1",
            "mail_classes": _mail_classes(),
            **_statement_question(plan),
            "can_mail": policy.can(request.user, "mail.print"),
            "recent_minutes": statement_send.RECENT_MINUTES,
        },
    )


# --- Collections -----------------------------------------------------------------------------


COLLECTIONS_PAGE_SIZE = 15


@login_required
def collections(request):
    _finance(request)
    from core.lists import paginate
    from ledger import collection_auto
    from ledger import collection_policy as cp

    # 0.55.0: with a collection policy recorded, every home past due is
    # listed with its case status and next step (the policy may act before
    # 30 days); without one, the homes over 30 days as before.
    on = cp.active()
    lines = cp.timelines() if on else {}
    notes = collection_auto.notes(list(lines.values()))
    rows = services.delinquent_lots(min_age_days=1 if on else 30)
    if on:
        rows = [r for r in rows if r[0].pk in lines and lines[r[0].pk].past_due_cents > 0]
    delinquent = []
    for lot, bal, a in rows:
        t = lines.get(lot.pk)
        if t is not None:
            t.may_take = cp.may_take(request.user, t)
            t.auto_taking, t.auto_waits = notes.get(lot.pk, (False, ""))
            if t.hold is not None:
                _hide_own_hold(t, conflicts.is_own(request.user, lot))
        delinquent.append((lot, bal, services.aging_columns(a), t))
    cases = list(CollectionCase.objects.for_user(request.user).select_related("lot"))
    page = paginate(request, delinquent, COLLECTIONS_PAGE_SIZE)
    # D203: the reminders due on this page, for the bulk bar (low-risk only:
    # never a letter, a referral or a case step).
    from core import bulk

    remind_ids = (
        [
            lot.pk
            for lot, _bal, _cols, t in page
            if t is not None and t.due and t.may_take and t.next_key == cp.REMINDER
        ]
        if bulk.offered(request.user, "collections.reminder")
        else []
    )
    # D100 (WT-021): the overdue homes a page at a time with the total on top,
    # open cases first and closed ones folded below them (every case stays
    # listed; nothing is removed from the record).
    return render(
        request,
        "ledger/collections.html",
        {
            "page": page,
            "auto": collection_auto.panel(),
            "remind_ids": remind_ids,
            "delinquent_count": len(delinquent),
            "delinquent_total": sum(row[1] for row in delinquent),
            "policy_on": on,
            "policy_steps": cp.steps() if on else [],
            "can_set_policy": policy.can(request.user, "community.manage_rules"),
            "open_cases": [c for c in cases if c.state != "closed"],
            "closed_cases": [c for c in cases if c.state == "closed"],
            "bucket_labels": list(services.BUCKET_LABELS.values()),
            # D169: the stage carried over from the previous manager.
            **_carried_context(request),
            # Owner 2026-12-02: former owners still owing on their old account.
            "former_rows": _former_rows(request.user),
            "can_lift": policy.can(request.user, collection_holds.LIFT),
        },
    )


def _former_rows(user) -> list:
    from ledger import former_owners

    rows = former_owners.standings()
    for row in rows:
        row.may_act = former_owners.may_act(user, row.account)
        if row.bankrupt and former_owners.is_own(user, row.account):
            row.status = "Former owner: paused"  # the reason isn't shown to its own person
    return rows


def _carried_context(request) -> dict:
    from ledger import carried_stage
    from ledger.models import CarriedStage

    rows = carried_stage.opening_rows(request.user)
    if not rows:
        return {}
    return {
        "carried_rows": rows,
        "carried_choices": CarriedStage.choices,
        "carried_day": carried_stage.day_zero(),
    }


def _next_letter(case):
    from ledger import accounting as acc
    from ledger.models import LetterKind

    kind = acc.next_letter(case)
    if kind is None or case.state in ("closed", "referred", "payment_plan"):
        return None  # the service refuses it in each of these
    from ledger.collection_policy import is_sellers_case

    if is_sellers_case(case) or collection_holds.in_force(case.lot_id):
        return None  # never offered after a sale, or on hold: the service refuses it
    return {"label": LetterKind(kind).label, "due_on": acc.letter_due_on(case)}


@login_required
def collection_detail(request, pk):
    _finance(request)
    case = get_object_or_404(CollectionCase.objects.for_user(request.user), pk=pk)
    actions = [
        t
        for t in services.COLLECTION.available(case, request.user)
        if t.action not in ("send_reminder", "send_second_reminder", "send_final_notice")
        # D76: a payment plan's ending moves the case (service only).
        and not t.action.startswith("plan_end_")
    ]
    # Own matters (D65): one's own home's collection case is read-only here.
    own = conflicts.page_context(request.user, case, services.COLLECTION)
    from comms import papermail

    can_collect = policy.can(request.user, "collections.manage") and not own["own_matter"]
    sold = papermail.case_account_closed(case)
    return render(
        request,
        "ledger/collection_detail.html",
        {
            **own,
            "can_collect": can_collect,
            "obj": case,
            "balance": services.balance(case.lot_id),
            "actions": actions,
            "note_required_for": [t.label for t in actions if t.note_required],
            "history": services.COLLECTION.history(case),
            "next_letter": _next_letter(case),
            "letters": _case_letters(request, case),
            **_mailing_costs(request, case, own["own_matter"]),
            "can_paper_copy": case.state not in ("closed", "referred")
            and not own["own_matter"]
            and policy.can(request.user, "collections.manage")
            and policy.can(request.user, "mail.print")
            and not sold
            and collection_holds.in_force(case.lot_id) is None,
            # A reprint is addressed to today's owners, so it is refused once sold (#490).
            "can_reprint": can_collect and not sold,
            "action_url_name": "collection_action",
            # 0.55.0: the packet for counsel and the policy's next step.
            "can_packet": policy.can(request.user, "collections.refer") and not own["own_matter"],
            "policy_step": _policy_step(case, conflicts.is_own(request.user, case)),
            **_case_plan(request, case, own["own_matter"]),
        },
    )


def _policy_step(case, own_matter: bool):
    from ledger import collection_policy as cp

    if case.state == "closed" or not cp.active():
        return None
    t = cp.timeline(case.lot, case=case)
    _hide_own_hold(t, own_matter)
    return t


def _hide_own_hold(t, own_matter: bool) -> None:
    """Why one's own home is on hold is not theirs to see, as for every owner."""
    if own_matter and t.hold is not None:
        t.status = "Paused"


def _case_plan(request, case, own_matter: bool) -> dict:
    """The collection case's payment plan (D76), and whether one can be set up."""
    from core import features
    from ledger import payment_plans

    if not features.enabled("payment_plans", request):
        return {}
    plan = payment_plans.plan_for_case(case)
    return {
        "plan": payment_plans.overview(plan) if plan else None,
        "can_plan": plan is None
        and case.state in payment_plans.PLAN_STATES
        and policy.can(request.user, "payment_plan.prepare")
        and not own_matter,
    }


@login_required
@require_POST
def collection_action(request, pk, action):
    case = get_object_or_404(CollectionCase.objects.for_user(request.user), pk=pk)
    if action not in services.COLLECTION.transitions:
        raise Http404
    _flash(
        request,
        lambda: services.COLLECTION.apply(
            case, action, actor=request.user, note=request.POST.get("note", ""), request=request
        ),
        "Updated.",
    )
    return redirect("collection_detail", pk=case.pk)


# --- Budgets ---------------------------------------------------------------------------------


class LineForm(forms.Form):
    """Add a line (owner, 2026-11-30): Type first, then ONE Category whose
    list follows the Type (``budget_line_form``; static/js/budget-line.js
    keeps only the chosen Type's list, without script both lists show under
    their own headings). The model field stays ``kind``."""

    kind = forms.ChoiceField(label="Type", choices=LineKind.choices, initial=LineKind.EXPENSE)
    name = forms.CharField(max_length=120)
    annual_cents = MoneyField(label="Annual amount ($)")
    # A CharField with a select: ``resolve`` alone checks the value, so a
    # value from the other list gets the type's own message.
    category = forms.CharField(label="Category", required=False, widget=forms.Select)

    def __init__(self, *args, actor=None, request=None, **kwargs):
        from ledger import budget_line_form

        super().__init__(*args, **kwargs)
        self.actor, self.request = actor, request
        kind = (self.data.get("kind") if self.is_bound else None) or LineKind.EXPENSE
        field = self.fields["category"]
        field.widget.choices = [("", "Choose…"), *budget_line_form.category_groups(kind)]
        field.widget.attrs["data-budget-category"] = "kind"
        self.fields["kind"].widget.attrs["data-budget-type"] = ""

    def clean(self):
        from ledger import budget_line_form

        data = super().clean()
        kind = data.get("kind")
        if kind:
            try:
                data["category"], data["income_source"] = budget_line_form.resolve(
                    kind, data.get("category", ""), actor=self.actor, request=self.request
                )
            except services.LedgerError as exc:
                self.add_error("category", str(exc))
        return data


@login_required
def budgets(request):
    _finance(request)
    if request.method == "POST":
        policy.require(request.user, "budget.draft")
        if "code" in request.POST:
            policy.require(request.user, "budget.manage")
            from operations import services as ops

            try:
                ops.save_category(
                    code=request.POST.get("code", ""),
                    name=request.POST.get("name", ""),
                    actor=request.user,
                    request=request,
                )
                messages.success(request, "Category added.")
            except ops.OperationsError as exc:
                messages.error(request, str(exc))
            return redirect("budgets")
        budget = _flash(
            request,
            lambda: services.create_budget(
                fiscal_year=int(request.POST.get("fiscal_year") or 0),
                actor=request.user,
                request=request,
            ),
            "Budget created.",
        )
        return redirect("budget_detail", pk=budget.pk) if budget else redirect("budgets")
    ctx = _budget_tiles(request)
    ctx["tile_pairs"] = [
        (ctx["current"], ctx["prepare_current"]),
        (ctx["next"], ctx["prepare_next"]),
    ]
    return render(request, "ledger/budgets.html", ctx)


def _budget_tiles(request) -> dict:
    """The Budgets page (0.49.0): one tile per fiscal year, the current and
    next years apart and labelled, older years folded under Past budgets."""
    from ledger import budget_versions
    from ledger.books.periods import fiscal_year_of
    from ledger.budget_prep import paying_homes

    current = fiscal_year_of(timezone.localdate())
    historic_years = set(_historic_budget_years(request))

    def tile(budget, label, year=None):
        if budget is None:
            return {"label": label, "budget": None, "year": year}
        s = budget_versions.summary(budget)
        assessments = sum(
            x.annual_cents
            for x in budget.lines.all()
            if x.kind == LineKind.INCOME and x.income_source == IncomeSource.ASSESSMENTS
        )
        return {
            "label": label,
            "budget": budget,
            "s": s,
            "per_home_month": (
                -(-assessments // (paying_homes(budget) * 12))
                if paying_homes(budget) and assessments
                else 0
            ),
            "versions": budget.versions.count(),
            # The portal budget wins; the imported history's figures for the
            # same year stay one link away.
            "historic_also": budget.fiscal_year in historic_years,
        }

    by_year = {b.fiscal_year: b for b in Budget.objects.all()}

    def from_history(year):
        # 0.54.0: an empty slot whose year before has only a historic budget
        # starts from it (mapped through the chart of accounts).
        if year in by_year or by_year.get(year - 1) is not None:
            return None
        return year - 1 if year - 1 in historic_years else None

    historic = []
    if historic_years:
        from ledger.historic import budgets as historic_budgets

        for y in sorted(historic_years - set(by_year), reverse=True):
            report = historic_budgets.report(y)
            if report is not None:
                historic.append(
                    {"label": f"Historic budget FY{y}", "year": y, "s": report["summary"]}
                )
    current_tile = tile(by_year.get(current), f"Current year \u2013 FY{current}", current)
    current_tile["from_history"] = from_history(current)
    next_tile = tile(by_year.get(current + 1), f"Next year \u2013 FY{current + 1}", current + 1)
    next_tile["from_history"] = from_history(current + 1)
    return {
        "current_year": current,
        "current": current_tile,
        "next": next_tile,
        "past": [
            tile(b, f"FY{b.fiscal_year}")
            for y, b in sorted(by_year.items(), reverse=True)
            if y < current
        ],
        "later": [
            tile(b, f"FY{b.fiscal_year}") for y, b in sorted(by_year.items()) if y > current + 1
        ],
        # D78: "Start next year's budget": only into an empty slot, from the
        # year before it (with lines).
        "prepare_next": _with_lines(by_year.get(current)) if current + 1 not in by_year else None,
        "prepare_current": _with_lines(by_year.get(current - 1))
        if current not in by_year
        else None,
        "historic": historic,
        "can_manage": policy.can(request.user, "budget.manage"),
        "can_draft": policy.can(request.user, "budget.draft"),
        "can_adopt": policy.can(request.user, "budget.adopt"),
    }


def _historic_budget_years(request) -> list[int]:
    """Fiscal years with imported budget rows, for finance readers while the
    Historic data feature is on (D129); empty otherwise."""
    from ledger.historic import budgets as historic_budgets

    if not features.enabled("historic_import", request) or not policy.can(
        request.user, "historic.view"
    ):
        return []
    return historic_budgets.years()


@login_required
@require_GET
def historic_budget(request, fiscal_year):
    """A historic budget (owner, 2026-11-30): read-only, read from the
    imported history every time (the newest values), never a portal Budget.
    The same grid as an adopted budget: planned from the budget rows mapped to
    the chart, actual from the imported lines (signed, D139)."""
    from ledger import budget_grid
    from ledger.historic import budgets as historic_budgets
    from ledger.historic.models import UNAUDITED

    _finance(request)
    policy.require(request.user, "historic.view")
    if fiscal_year not in _historic_budget_years(request):
        raise Http404
    report = historic_budgets.report(fiscal_year)
    if report is None:
        raise Http404
    return render(
        request,
        "ledger/historic_budget.html",
        {
            "fiscal_year": fiscal_year,
            "report": report,
            "grid": (grid := budget_grid.lines(report, timezone.localdate())),
            "balgrid": budget_grid.balance(report["summary"], report["months"], align=grid),
            "bal": report["summary"],
            "portal_budget": Budget.objects.filter(fiscal_year=fiscal_year).first(),
            "unaudited": UNAUDITED,
            # 0.54.0: the next year's draft can start from this budget.
            "can_prepare": policy.can(request.user, "budget.manage")
            and not Budget.objects.filter(fiscal_year=fiscal_year + 1).exists(),
        },
    )


def _with_lines(budget):
    return budget if budget is not None and budget.lines.exists() else None


def _prepare_source():
    latest = Budget.objects.order_by("-fiscal_year").first()
    return latest if latest and latest.lines.exists() else None


@login_required
def budget_detail(request, pk):
    _finance(request)
    budget = get_object_or_404(Budget, pk=pk)
    if request.method == "POST":
        policy.require(request.user, "budget.draft")
        if request.POST.get("notice") in ("proposed", "adopted"):
            # Drafted for the board's approval (owner 2026-12-07): the manager
            # or a board member drafts; a board member other than the drafter
            # approves; then email and paper go out together.
            policy.require(request.user, "owner_comms.draft")
            try:
                comm = services.draft_budget_notice(
                    budget, stage=request.POST["notice"], actor=request.user, request=request
                )
            except services.LedgerError as exc:
                messages.error(request, str(exc))
                return redirect("budget_detail", pk=budget.pk)
            from comms import owner_comms

            messages.success(
                request,
                f"The notice is drafted. {owner_comms.approvers_line()}; then the "
                "emails go out and the paper letters are queued.",
            )
            return redirect("owner_communication", pk=comm.pk)
        if request.POST.get("adopt"):
            # 0.48.0: the board adopts a budget through the board agenda (a
            # written consent, or the next meeting where the rule
            # board.open_meeting_items says so), never by this button alone.
            policy.require(request.user, "budget.adopt")
            from governance import agenda
            from ledger import budget_versions, dues_cap

            problem = budget_versions.balance_problem(budget) or dues_cap.adoption_problem(budget)
            if budget.status != BudgetStatus.DRAFT:
                messages.error(request, "Only a draft budget is adopted.")
            elif problem:
                messages.error(request, problem)
            else:
                item = agenda.propose("budget", budget, actor=request.user, request=request)
                messages.success(
                    request,
                    "On the board agenda: send it for board approval there (written consent, "
                    "or the next board meeting).",
                )
                return redirect("agenda_item", pk=item.pk)
        else:
            # One transaction: an expense line made for a chosen chart account
            # is kept only if the line is added (PR 187 review).
            with transaction.atomic():
                form = LineForm(request.POST, actor=request.user, request=request)
                if form.is_valid():
                    try:
                        services.add_line(
                            budget, actor=request.user, request=request, **form.cleaned_data
                        )
                    except services.LedgerError as exc:
                        on_category = str(exc).startswith(("Expense lines", "Income lines"))
                        form.add_error("category" if on_category else None, str(exc))
                    else:
                        messages.success(request, "Line added.")
                        return redirect("budget_detail", pk=budget.pk)
                transaction.set_rollback(True)
            # A refused line comes back with what was typed (forms rule).
            messages.error(request, "Check the line.")
            return render(
                request,
                "ledger/budget_detail.html",
                _budget_detail_context(request, budget, form=form),
            )
        return redirect("budget_detail", pk=budget.pk)
    return render(request, "ledger/budget_detail.html", _budget_detail_context(request, budget))


def _increase_votes(budget) -> list:
    from ledger import dues_cap

    if budget.status != "adopted" or not dues_cap.check(1, 1).cap_bp:
        return []
    return dues_cap.vote_choices()


def _budget_detail_context(request, budget, *, line_forms=None, form=None, restate=None) -> dict:
    """The budget page's context; ``line_forms`` re-shows typed line edits
    (a refused save keeps what was typed, never a redirect)."""
    from comms import notice_auto
    from ledger import budget_grid

    report = services.budget_vs_actual(budget)
    extra = _budget_049(request, budget, line_forms=line_forms, restate=restate)
    return {
        "budget": budget,
        "report": report,
        "historic_also": budget.fiscal_year in _historic_budget_years(request),
        "grid": (grid := budget_grid.lines(report, timezone.localdate())),
        "balgrid": budget_grid.balance(extra["bal"], report["months"], align=grid),
        "form": form or LineForm(),
        "form_open": form is not None,
        "can_manage": policy.can(request.user, "budget.manage"),
        # Owner notices (owner 2026-12-07): drafted here, approved on their page.
        "can_draft_notice": policy.can(request.user, "owner_comms.draft"),
        "notices": {
            stage: services.budget_notice_status(budget, stage) for stage in ("proposed", "adopted")
        },
        "auto_notice": notice_auto.budget_words(budget),
        **extra,
        "reserve": _reserve_suggestion(request),
        # Paper copies of a notice emailed before 0.83.0 (D55); since then the
        # notice's own letters go out with it.
        "paper_homes": _paper_homes(request.user)
        if (budget.proposed_notice_sent_at or budget.adopted_notice_sent_at)
        and not any(services.budget_notice_status(budget, s) for s in ("proposed", "adopted"))
        else None,
    }


def _budget_049(request, budget, *, line_forms=None, restate=None) -> dict:
    """D115: the operating budget's balance, line editing and restatement."""
    from ledger import budget_line_form, budget_versions
    from ledger.views_049 import _resolutions

    lines = budget_versions.lines_of(budget)
    return {
        "bal": budget_versions.summary(budget, lines),
        "edit_lines": lines,
        # Owner 2026-12-15: on a draft the reserve contribution is the rest
        # of the assessment (one line, set by Balance to Zero), never typed.
        "line_forms": budget_line_form.rows(
            [x for x in lines if budget.status != "draft" or not budget_versions.is_rest_line(x)],
            services.fiscal_months(budget.fiscal_year),
            line_forms,
        ),
        "lines_open": bool(line_forms),
        "can_draft": policy.can(request.user, "budget.draft"),
        "can_adopt": policy.can(request.user, "budget.adopt"),
        "resolutions": _resolutions() if budget.status != "draft" else [],
        # The restatement form (board), with what was typed after a refusal;
        # its "Add a line" rows (owner, 2026-11-30).
        "restate": restate or {},
        # Over the assessment cap a restatement takes the owners' vote (owner 2026-11-30).
        "increase_votes": _increase_votes(budget),
        "restate_rows": budget_line_form.new_line_rows((restate or {}).get("rows")),
        **_restate_editor(request, budget, restate),
        "version_count": budget.versions.count(),
        "month_numbers": list(range(1, 13)),
        **_budget_dues(budget),
        **_budget_split(request, budget),
        **_budget_cap(request, budget),
        "can_change_dues": policy.can(request.user, "community.manage_rules"),
    }


def _restate_editor(request, budget, restate) -> dict:
    """Owner 2026-12-15: restating opens the lines as the draft editor does,
    months that have begun locked as budgeted with their actuals beside them;
    the effective month is next month or later."""
    if budget.status != "adopted" or not policy.can(request.user, "budget.adopt"):
        return {}
    import calendar
    import datetime

    from ledger import budget_line_form, budget_prep

    report = services.budget_vs_actual(budget)
    actuals = {row["line"].pk: row["actual"] for row in report["rows"]}
    locked = budget_line_form.locked_months(budget)
    months = services.fiscal_months(budget.fiscal_year)
    open_months = [
        {"value": f"{y}-{m:02d}-01", "label": f"{calendar.month_name[m]} {y}"}
        for y, m in months[locked:]
    ]
    chosen = (restate or {}).get("effective_on") or (open_months[0]["value"] if open_months else "")
    first = datetime.date(*months[locked], 1) if open_months else None
    from ledger import dues

    amount = dues.amount_for(first.year, first.month) if first else None
    return {
        "restate_lines": budget_line_form.restate_rows(
            budget, (restate or {}).get("lines"), actuals
        ),
        "restate_open_months": open_months,
        "restate_effective": chosen,
        "restate_locked": locked,
        "restate_amount": amount,
        "restate_homes": budget_prep.paying_homes(budget),
        "restate_all_homes": budget_prep.homes(),
    }


def _budget_dues(budget) -> dict:
    """D149: what adopting the draft schedules, or what this budget scheduled
    (cancelled or not), for the budget page."""
    from ledger import dues
    from ledger.models import AssessmentRate

    amount, citation = dues.current_with_citation()
    now = {
        "current": amount,
        "citation": citation,
        "scheduled": [r for r in dues.scheduled() if r["applies"]],
        "held": dues.held(),
    }
    if budget.status == "draft":
        return {
            "dues_preview": dues.preview_for_budget(budget),
            "dues_rates": [],
            "dues_now": now,
        }
    rates = list(
        AssessmentRate.objects.filter(budget=budget)
        .select_related("cancellation")
        .order_by("effective_month", "created_at")
    )
    return {
        "dues_preview": None,
        "dues_rates": [{"rate": r, "cancelled": hasattr(r, "cancellation")} for r in rates],
        "dues_now": now,
    }


def _budget_split(request, budget) -> dict:
    """Owner 2026-12-12: where each home's monthly amount goes (one source,
    ``budget_prep.assessment_split``), whether this person may propose the
    amount (owner 2026-12-15) and the too-low-spending warning."""
    from ledger import budget_prep

    split = budget_prep.assessment_split(budget)
    draft = budget.status == "draft"
    return {
        "split": split,
        # Owner 2026-12-15: "Propose assessment amount" (whoever drafts; the
        # board adopts), not while the draft is with the board.
        "with_the_board": draft and _with_the_board(budget),
        "can_propose": draft
        and policy.can(request.user, "budget.draft")
        and not _with_the_board(budget),
        "spending": budget_prep.spending_check(budget, split) if draft else None,
    }


def _with_the_board(budget) -> bool:
    from governance import agenda_sources

    return agenda_sources.with_the_board("budget", budget.pk)


def _budget_cap(request, budget) -> dict:
    """0.55.0: the Declaration's cap on the yearly increase (ledger/dues_cap.py)."""
    from ledger import dues_cap

    cap = dues_cap.budget_check(budget)
    approval = dues_cap.approval_for(budget, cap) if cap.over else None
    return {
        "cap": cap,
        "cap_approval": approval,
        "cap_votes": dues_cap.vote_choices()
        if cap.over and approval is None and budget.status == "draft"
        else [],
    }


def _paper_homes(user):
    from comms import services as comms_services

    return comms_services.paper_homes_count(user)


def _reserve_suggestion(request):
    """The latest adopted reserve plan's contribution, for the budget page."""
    from core import features
    from ledger import reserve_plan, reserves

    if not features.enabled("reserves", request):
        return None
    snapshot = reserve_plan.latest_snapshot()
    if snapshot is None:
        return None
    lots = Lot.objects.unscoped("reserve per-lot figure").count()
    return {
        "snapshot": snapshot,
        "per_lot_month": reserves.per_lot_monthly(snapshot.needed_contribution_cents, lots),
        "lots": lots,
    }


# --- Resale certificates -------------------------------------------------------------------


class ResaleForm(forms.Form):
    purpose = forms.ChoiceField(
        label="What do you need?",
        choices=ResaleRequest.PURPOSES,
        initial=ResaleRequest.SALE,
        required=False,
    )
    lot = forms.ModelChoiceField(queryset=Lot.objects.none(), label="Home")
    requester_name = forms.CharField(max_length=120, label="Requested by (name)")
    requester_email = forms.EmailField(required=False, label="Email for updates")
    expected_settlement = _date(required=False, label="Closing date, if known")

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        lots = Lot.objects.for_user(user)
        if not policy.can(user, "resale.manage"):
            # An owner picks from their own homes (a short list).
            lots = lots.filter(pk__in=policy.roles_for(user).owned_lot_ids)
            self._fill_in_for_owner(user, lots)
        else:
            # The board and manager pick any home by street address (D96).
            self.fields["lot"] = HomeField(label="Home")
        self.fields["lot"].queryset = lots.order_by("street_address", "number")

    def clean_purpose(self):
        return self.cleaned_data["purpose"] or ResaleRequest.SALE

    def _fill_in_for_owner(self, user, lots):
        """WP-HOME-026 (0.68.0): an owner asking for their own home's
        certificate starts with it filled in: their only home (no empty
        choice), their own name and sign-in email. They can still change the
        name and email (a closing agent may ask on their behalf)."""
        from community.models import Person

        own = list(lots[:2])
        if len(own) == 1:
            self.fields["lot"].empty_label = None
            self.initial.setdefault("lot", own[0].pk)
        person = Person.objects.for_user(user).filter(user=user).first()
        if person is not None:
            self.initial.setdefault("requester_name", person.display_name)
        self.initial.setdefault("requester_email", user.email)


@login_required
def resales(request):
    policy.require(request.user, "resale.request")
    form = ResaleForm(request.POST or None, user=request.user)
    if request.method == "POST":
        if form.is_valid():
            obj = _flash(
                request,
                lambda: services.request_resale(
                    # A payoff page issued in the same step asks nobody to issue it.
                    tell=form.cleaned_data["purpose"] == ResaleRequest.SALE,
                    actor=request.user,
                    request=request,
                    **form.cleaned_data,
                ),
                "Request received.",
            )
            if obj:
                if obj.payoff_only:
                    _issue_at_once(request, obj)
                    obj.refresh_from_db()
                    if obj.state != "issued":
                        services.tell_resale_requested(obj, actor=request.user)
                return redirect("resale_detail", pk=obj.pk)
        return redirect("resales")
    return render(
        request,
        "ledger/resales.html",
        {
            "rows": _numbered(ResaleRequest.objects.for_user(request.user).select_related("lot")),
            "form": form,
            "can_manage": policy.can(request.user, "resale.manage"),
        },
    )


@login_required
def resale_detail(request, pk):
    obj = get_object_or_404(ResaleRequest.objects.for_user(request.user), pk=pk)
    # Own matters (D65): the certificate for one's own home is another board
    # member's (or the manager's) to prepare and issue.
    own = conflicts.page_context(request.user, obj, services.RESALE)
    if obj.payoff_only and "blocked_steps" in own:
        own["blocked_steps"] = services.payoff_steps(own["blocked_steps"])
    can_manage = policy.can(request.user, "resale.manage") and not own["own_matter"]
    from ledger import payoff as payoffs
    from ledger import resale, resale_history

    if (
        request.method == "POST"
        and not obj.payoff_only
        and policy.can(request.user, "resale.manage")
    ):
        _flash(
            request,
            lambda: services.save_disclosures(
                obj,
                request.POST.get("other_disclosures", ""),
                actor=request.user,
                request=request,
                unit_answer=request.POST.get("unit_conditions_answer", ""),
                unit_text=request.POST.get("unit_conditions", ""),
                answers=(
                    {f: request.POST.get(f, "") for f in resale.PER_CERT_FIELDS}
                    if request.POST.get("section") == "answers"
                    else None
                ),
            ),
            "Answers saved."
            + (" They print on a corrected certificate." if obj.state == "issued" else ""),
        )
        if obj.state == "issued":
            return redirect(reverse("resale_detail", args=[obj.pk]) + "?correct=1#correct")
        return redirect("resale_detail", pk=obj.pk)
    from documents import esign_seal

    issuing = can_manage and obj.state in ("submitted", "in_progress")
    # D-RESALE-CORRECT: an issued certificate can be corrected by those who
    # prepare it (never on their own home's, D65).
    correcting = can_manage and obj.state == "issued" and not obj.payoff_only
    revisions = services.certificate_revisions(obj) if obj.state == "issued" else []
    # D-NEEDS: the certificate's own answers, prefilled from the last certificate
    # until the board saves them here.
    start, start_from = ({}, "")
    if issuing and not obj.payoff_only and not resale.answered(obj):
        start, start_from = resale.prefill(obj)
    cert_answers = {f: start[f] if start else getattr(obj, f) for f in resale.PER_CERT_FIELDS}
    return render(
        request,
        "ledger/resale_detail.html",
        {
            **own,
            "obj": obj,
            # The list is for people who may ask for a certificate; a household member who may
            # read this one gets no link to a page that refuses them (0.110 walk).
            "can_list": policy.can(request.user, "resale.request"),
            "can_manage": can_manage,
            # D192: what Issue still needs, who signs and whether it is sealed.
            "issue_needs": (
                resale.issue_problems(obj, request.user) if issuing or correcting else []
            ),
            "signs_as": resale.signatory(request.user) if issuing or correcting else None,
            # What the certificate will state from the home's violation records,
            # shown before Issue (rest review 12-25).
            "on_file": resale.violations_on_file(obj.lot) if issuing or correcting else [],
            "on_file_links": policy.can(request.user, "violation.view_all"),
            "correcting": correcting,
            "revisions": revisions,
            "current_revision": revisions[-1] if revisions else None,
            "five_days": (_five_days(revisions[-1]) if revisions and not obj.payoff_only else None),
            # D-RESALE-HISTORY: steps, certificates, sends, mailings, downloads.
            "cert_history": resale_history.history(obj, request.user),
            "cert_answers": cert_answers,
            "cert_prefilled_from": start_from,
            "seal_ready": esign_seal.configured() is not None if issuing or correcting else False,
            "actions": services.resale_steps(obj, request.user),
            # D-PAYOFF: the issued page's figures, and where its check is recorded.
            "payoff": _payoff_card(request.user, obj, revisions),
            "payoff_draft": payoffs.figures(obj) if issuing and obj.payoff_only else None,
            "history": services.RESALE.history(obj),
            "action_url_name": "resale_action",
            # 0.91.0 (D204): put it on the board agenda, where the board decides it.
            "put_agenda": (
                None if obj.payoff_only else record_sources.put_offer(request.user, "resale", obj)
            ),
            # 0.55.0: what the certificate states the buyer pays on the transfer.
            "capital_contribution": "" if obj.payoff_only else _capital_contribution_text(obj),
        },
    )


def _issue_at_once(request, obj) -> None:
    """The board or manager asking for a payoff page gets it in the same step
    (D-PAYOFF): asking and issuing are one press unless something is missing,
    or the home is their own (D65)."""
    from ledger import resale

    if "issue" not in {t.action for t in services.resale_steps(obj, request.user)}:
        return

    def step():
        with resale.issuing(request):
            return services.RESALE.apply(obj, "issue", actor=request.user, request=request)

    _flash(request, step, "Payoff page issued.")


def _payoff_card(user, obj, revisions) -> dict | None:
    """What the issued payoff page says to pay and until when; for those who
    record payments, the link that fills in the closing's check."""
    if not revisions or revisions[-1].payoff_cents is None:
        return None
    from ledger import payoff as payoffs

    last, paid = revisions[-1], payoffs.is_paid(obj)
    may_record = policy.can(user, "ledger.manage") and not conflicts.own_matter(user, obj)
    due = last.payoff_cents - (last.payoff_contribution_cents or 0)
    return {
        "total_cents": last.payoff_cents,
        "contribution_cents": last.payoff_contribution_cents,
        "good_through": last.good_through,
        "ended": last.good_through < timezone.localdate(),
        "paid": paid,
        "record_url": (
            f"{reverse('lot_ledger', args=[obj.lot_id])}?payoff={obj.pk}#record-payment"
            if may_record and due and not paid
            else ""
        ),
    }


def _five_days(revision) -> dict:
    """The buyer's five days under 68 Pa.C.S. § 5407(d) run from when the
    certificate is provided; the earliest that can be is the day the current
    certificate was issued (a corrected one starts them again, owner
    2026-12-13)."""
    import datetime

    start = max(timezone.localtime(revision.issued_at).date(), timezone.localdate())
    return {"from": start, "until": start + datetime.timedelta(days=5)}


def _capital_contribution_text(obj) -> str:
    from ledger.capital_contribution import certificate_text, resale_date

    return certificate_text(resale_date(obj.expected_settlement))


@login_required
@require_POST
def resale_action(request, pk, action):
    obj = get_object_or_404(ResaleRequest.objects.for_user(request.user), pk=pk)
    if action not in services.RESALE.transitions:
        raise Http404
    from ledger import resale

    def step():
        with resale.issuing(request):
            return services.RESALE.apply(
                obj, action, actor=request.user, note=request.POST.get("note", ""), request=request
            )

    _flash(request, step, "Updated.")
    return redirect("resale_detail", pk=obj.pk)


@login_required
def resale_pdf(request, pk):
    """The certificate: before issue a draft (those who prepare it); once
    issued the stored copy, the newest unless ``?certificate=N`` names an
    earlier one (D-RESALE-CORRECT, kept and marked superseded); ``?preview=1``
    on an issued one, a draft of a corrected certificate (those who prepare
    it). Every download is on the certificate's history (D-RESALE-HISTORY)."""
    obj = get_object_or_404(ResaleRequest.objects.for_user(request.user), pk=pk)
    from core import conflicts

    # Drafts as the page offers them (review SEC-001): never on one's own
    # home's certificate (D65).
    can_manage = policy.can(request.user, "resale.manage") and not conflicts.own_matter(
        request.user, obj
    )
    if obj.state != "issued" and not can_manage:
        raise Http404
    issued = obj.state == "issued"
    preview = not issued or (can_manage and request.GET.get("preview") == "1")
    revision = None
    if issued and not preview:
        revisions = services.certificate_revisions(obj)
        wanted = request.GET.get("certificate", "")
        if wanted:
            revision = next((r for r in revisions if str(r.number) == wanted), None)
            if revision is None:
                raise Http404
        elif revisions:
            revision = revisions[-1]

    def downloaded():
        record_event(
            "resale.certificate_downloaded",
            request=request,
            actor=request.user,
            target=obj,
            metadata={
                "lot_id": obj.lot_id,
                "revision": revision.number if revision is not None else None,
                "preview": preview,
            },
        )

    if not preview:
        if revision is not None:
            response = attachments.serve(request, obj, revision.attachment_id)
        else:
            stored = services.issued_certificate(obj)
            if stored is None:
                raise Http404
            response = attachments.serve(request, obj, stored.pk)
        # Only a download actually served is on the history (review SEC-002).
        downloaded()
        return response
    downloaded()
    if issued:
        return pdf_response(
            services.corrected_certificate_preview(obj),
            f"resale-certificate-{obj.pk}-correction-draft.pdf",
        )
    name = "payoff-page" if obj.payoff_only else "resale-certificate"
    return pdf_response(services.resale_certificate(obj), f"{name}-{obj.pk}.pdf")


@login_required
def owner_budget(request):
    """Budget and money (owner, 2026-11-30): one owners' page for what were
    Budget and reserves and Where our money stands. The association's budget
    as owners see it (summary lines only, each with its actual so far and a
    plain status), the adopted reserve plan's summary (no board notes), the
    annual accounting of closed years, and the money part (D130: cash,
    reserve, the operating result with its working, charts, spending by
    category, the reserve over time, year by year). Each part shows while
    its feature is on (core.features.ANY_OF); with the owners' finance
    summary on (D84) the budget part is operating vs reserve and the budget
    against actual instead. ``?fy=`` shows another year with figures
    (checked by ``insights.choose_year``). Association totals only, never a
    home, and never how many homes are paid up (the board's to know)."""
    from core import features
    from ledger import insights

    policy.require(request.user, "budget.view_owner")
    current = insights.current_year()
    fy = insights.choose_year(request.GET.get("fy"))
    past = fy < current
    money_stands = _money_stands_link(request)
    ctx = {}
    if money_stands:
        # The owners' view only (board=False): no collections figures.
        ctx.update(insights.owner_view(fiscal_year=fy))
    ctx.update(
        {
            "year_choices": insights.year_choices(fy),
            "fiscal_year": fy,
            "past": past,
            "unaudited": _unaudited(),
            "money_stands": money_stands,
            # Owner 2026-12-12: where each home's monthly amount goes.
            "owner_split": None if past else _owner_split(request),
        }
    )
    if features.enabled("owner_finance_dashboard", request):
        # Owners' finance summary (D84): just operating vs reserve and the
        # budget against actual (ledger/owner_finance.py).
        from ledger import owner_finance

        # One budget against actual (owner, 2026-12-02: "duplicative, one bit
        # pulling from history and the other isn't"): insights.budget_progress,
        # the imported history's months and the portal's books, for the
        # current year as for a past one.
        if past:
            year = ctx if money_stands else insights.owner_view(fiscal_year=fy)
            ctx.update(
                {
                    "funds": year["funds"],
                    "funds_source": year["funds_source"],
                    "year_source": year["year_source"],
                }
            )
        else:
            ctx["funds"] = owner_finance.fund_balances()
        ctx["progress"] = insights.budget_progress(fy)
        ctx["finance_summary"] = True
        return render(request, "ledger/budget_and_money.html", _basis_once(ctx))
    show_budget = features.enabled("owner_budget", request)
    show_reserves = features.enabled("reserves", request) and policy.can(
        request.user, "reserves.view_summary"
    )
    budget = historic_summary = progress = None
    if show_budget:
        if past:
            budget = Budget.objects.filter(fiscal_year=fy, status=BudgetStatus.ADOPTED).first()
            if budget is None:
                from ledger.historic import budgets as historic_budgets

                historic_summary = historic_budgets.owner_summary(fy)
            progress = insights.budget_progress(fy)
        else:
            budget = services.owner_visible_budget()
            year = (
                budget.fiscal_year
                if budget is not None and budget.status == BudgetStatus.ADOPTED
                else current
            )
            progress = insights.budget_progress(year)
        if progress is not None and progress["source"] is None:
            progress = None
    snapshot = reserve_now = None
    if show_reserves:
        from ledger import owner_finance, reserve_plan

        snapshot = reserve_plan.latest_snapshot()
        if snapshot is not None and not past:
            # D147: today's reserve and percent funded from the one money
            # source; the plan's own figures are labelled "at adoption".
            reserve_now = owner_finance.fund_balances()
    ctx.update(
        {
            "show_budget": show_budget,
            "show_reserves": show_reserves,
            "budget": budget,
            "summary": services.budget_summary(budget) if budget else historic_summary,
            "historic_summary": historic_summary,
            "progress": progress,
            # The amount in effect today and a change scheduled (D149).
            "dues": services.dues_current_with_citation(),
            "dues_change": services.dues_next_change(),
            "snapshot": snapshot,
            "reserve_now": reserve_now,
            # The annual accounting of closed fiscal years (D71): the figures
            # the Declaration has owners receive; nothing per home.
            "annual_accounting": _owner_annual_accounting(request),
        }
    )
    return render(request, "ledger/budget_and_money.html", _basis_once(ctx))


def _owner_split(request):
    """Where each home's monthly amount goes, for owners (owner 2026-12-12),
    from the budget owners see (adopted, or proposed and sent out): the same
    figures as the budget page and the notices. Shown only while it matches
    the amount actually charged for the budget's year (an amount the board
    changed on Community settings since would make it wrong), so it is never
    a figure owners do not pay."""
    from core import features
    from ledger import budget_prep, dues

    if not (
        features.enabled("owner_budget", request)
        or features.enabled("owner_finance_dashboard", request)
    ):
        return None
    budget = services.owner_visible_budget()
    if budget is None:
        return None
    split = budget_prep.assessment_split(budget)
    if not split["homes"] or not split["monthly_cents"]:
        return None
    if budget.status == BudgetStatus.ADOPTED:
        year, first = services.fiscal_months(budget.fiscal_year)[0]
        month = max(datetime.date(year, first, 1), timezone.localdate().replace(day=1))
        if dues.amount_for(month.year, month.month) != split["monthly_cents"]:
            return None
    return {"split": split, "budget": budget}


def _basis_once(ctx: dict) -> dict:
    """Budget and money states where its figures come from once, at the top
    (owner, 2026-12-02): the money part's sources and basis when it shows,
    else the budget comparison's. The money part's spending table then
    leaves the operating lines to the budget part (``spend_in_budget``)."""
    progress = ctx.get("progress")
    if (
        progress is not None
        and not progress.get("source")
        and not any(g["rows"] for g in progress.get("groups", []))
    ):
        progress = ctx["progress"] = None
    if ctx.get("money_stands") and progress:
        # One set of figures on the page (0.67.0, WD-HOME-022).
        from ledger import insights

        insights.align_with_progress(ctx, progress)
    if ctx.get("money_stands"):
        ctx["page_sources"], ctx["page_basis"] = ctx.get("sources"), ctx.get("basis_line")
    elif progress:
        ctx["page_sources"], ctx["page_basis"] = progress["sources"], progress["basis_line"]
    ctx["page_ledger_months"] = (progress or {}).get("ledger_months") or []
    ctx["spend_in_budget"] = bool(progress and ctx.get("money_stands"))
    groups = ctx.get("spend_groups") or []
    ctx["spend_table"] = (
        [g for g in groups if g["fund"] != "operating"] if ctx["spend_in_budget"] else groups
    )
    return ctx


def _unaudited() -> str:
    from ledger.historic.models import UNAUDITED

    return UNAUDITED


def _money_stands_link(request) -> bool:
    """The money part of Budget and money (D130, once Where our money stands)."""
    from core import features

    return features.enabled("finance_insights", request) and policy.can(
        request.user, "insights.view_owner"
    )


def _owner_annual_accounting(request) -> list:
    from core import features

    if not features.enabled("financial_statements", request):
        return []
    from ledger.books import statements

    return statements.owner_annual_accounting()


# --- Letters and certificates (Milestone 4) ----------------------------------------------


@login_required
def letters_settings(request):
    from comms import print_mail
    from community import services as community
    from community.models import CommunityProfile
    from ledger import letters
    from ledger.models import LetterKind

    policy.require(request.user, "letters.manage")
    if request.method == "POST":
        section = request.POST.get("section")
        try:
            if section in ("welcome", "welcome_launch", "welcome_household"):
                from community import welcome_letter

                try:
                    welcome_letter.save(
                        subject=request.POST.get("subject", ""),
                        body=request.POST.get("body", ""),
                        actor=request.user,
                        request=request,
                        kind={
                            "welcome_household": welcome_letter.HOUSEHOLD,
                            "welcome_launch": welcome_letter.LAUNCH,
                        }.get(section, welcome_letter.OWNER),
                    )
                except welcome_letter.WelcomeLetterError as exc:
                    raise services.LedgerError(str(exc)) from exc
            elif section == "template":
                services.save_letter_template(
                    request.POST.get("kind", ""),
                    subject=request.POST.get("subject", ""),
                    body=request.POST.get("body", ""),
                    certified=request.POST.get("certified") == "on",
                    actor=request.user,
                    request=request,
                )
            else:
                from core.money import parse_cents

                values = {
                    f: request.POST.get(f, "")
                    for f in community.LETTER_FIELDS + community.RESALE_TEXT_FIELDS
                }
                for f in community.RESALE_MONEY_FIELDS:
                    raw = (request.POST.get(f) or "").strip()
                    values[f] = parse_cents(raw) if raw else None
                community.update_letter_settings(actor=request.user, request=request, **values)
        except (services.LedgerError, community.CommunityError, ValueError) as exc:
            messages.error(
                request,
                str(exc)
                if not isinstance(exc, ValueError)
                else "Check the amounts (dollars, e.g. 125000.00).",
            )
        else:
            messages.success(request, "Saved.")
        return redirect("letters_settings")
    return render(
        request,
        "ledger/letters_settings.html",
        {
            "profile": CommunityProfile.get(),
            # "C/O" and no name: every service refuses it (D-POSTGRID-WHY).
            "return_problem": print_mail.return_problem() if print_mail.sender_address() else None,
            "legal_name_note": pdf.legal_name_note(),
            "reserve_snapshot": _adopted_reserves(request),
            "templates": [letters.template(k) for k in LetterKind.values],
            "placeholders": letters.PLACEHOLDERS,
            **_welcome_context(),
        },
    )


def _welcome_context() -> dict:
    from community import welcome_letter
    from community.terms import term_text

    subject, body, version = welcome_letter.current()
    h_subject, h_body, h_version = welcome_letter.current(welcome_letter.HOUSEHOLD)
    l_subject, l_body, l_version = welcome_letter.current(welcome_letter.LAUNCH)
    return {
        "welcome_subject": subject,
        "welcome_body": body,
        "welcome_version": version,
        "welcome_history": welcome_letter.history(),
        "launch_subject": l_subject,
        "launch_body": l_body,
        "launch_version": l_version,
        "launch_history": welcome_letter.history(kind=welcome_letter.LAUNCH),
        # Until it is saved, the board's own welcome letter goes to them too.
        "launch_uses_welcome": welcome_letter.launch_or_owner() != welcome_letter.LAUNCH,
        "household_subject": h_subject,
        "household_body": h_body,
        "household_version": h_version,
        "household_history": welcome_letter.history(kind=welcome_letter.HOUSEHOLD),
        "welcome_placeholders": {k: term_text(v) for k, v in welcome_letter.PLACEHOLDERS.items()},
        "welcome_after_sale": welcome_letter.after_sale_enabled(),
    }


@login_required
def welcome_letter_preview(request):
    """The welcome letter with made-up owner details, as a PDF (D157)."""
    from community import welcome_letter

    policy.require(request.user, "letters.manage")
    kind = request.GET.get("kind")
    if kind not in welcome_letter.KINDS:
        kind = welcome_letter.OWNER
    response = pdf_response(
        welcome_letter.preview_pdf(request.user, kind), "welcome-letter-sample.pdf"
    )
    response["Content-Disposition"] = 'inline; filename="welcome-letter-sample.pdf"'
    return response


def _adopted_reserves(request):
    from core import features
    from ledger import reserve_plan

    return reserve_plan.latest_snapshot() if features.enabled("reserves", request) else None


@login_required
def lot_notice_pdf(request, pk, kind):
    """Old address of the lot-page notice buttons. Delinquency letters now
    come only from the collection case (streamlining 2026-11-26): send people
    to the lot's case, or back to the lot's account to open one."""
    _finance(request)
    lot = get_object_or_404(Lot.objects.for_user(request.user), pk=pk)
    if kind not in ("statement", "first", "second", "final"):
        raise Http404
    cases = CollectionCase.objects.for_user(request.user).filter(lot=lot)
    case = cases.exclude(state="closed").first() or cases.order_by("-pk").first()
    if case is not None:
        return redirect("collection_detail", pk=case.pk)
    messages.info(
        request,
        "Delinquency letters are sent from the collection case. "
        'Use "Open collection case" on this page first.',
    )
    return redirect("lot_ledger", pk=lot.pk)


@login_required
def collection_notice_pdf(request, pk, kind):
    """Reprint a notice (or the statement) from the collection case."""
    _finance(request)
    case = get_object_or_404(CollectionCase.objects.for_user(request.user), pk=pk)
    if kind not in ("statement", "first", "second", "final"):
        raise Http404
    from comms import papermail

    if papermail.case_account_closed(case):  # it would be addressed to today's owners
        messages.error(request, papermail.CASE_ACCOUNT_CLOSED)
        return redirect("collection_detail", pk=case.pk)
    data = services.generate_notice(case.lot, kind, actor=request.user, request=request)
    return pdf_response(data, f"{kind}-lot-{case.lot.number}.pdf")


# --- Money tools (Milestone 4 part 3) ------------------------------------------------------


def _chargebacks_on(user, statement) -> list:
    from ledger import chargebacks

    return chargebacks.on_entries(user, [e.pk for e in statement.entries])


def _date(value, default=None):
    import datetime

    try:
        return datetime.date.fromisoformat((value or "").strip())
    except ValueError:
        return default


def _money(value) -> int:
    from core.money import parse_cents

    return parse_cents(value)


class AccountingSetupForm(forms.Form):
    """Accounting setup: one optional account per kind of entry (empty keeps
    the standard account) and the opening bank balance with its date, which
    go together (owner request 2026-11-26)."""

    opening_cash = MoneyField(label="Opening bank balance", required=False, allow_negative=True)
    opening_cash_on = forms.DateField(
        label="As of", required=False, widget=forms.DateInput(attrs={"type": "date"})
    )

    def __init__(self, *args, **kwargs):
        from ledger import accounting as acc

        super().__init__(*args, **kwargs)
        for key in acc.GL_LABELS:
            self.fields[f"gl_{key}"] = forms.CharField(required=False, max_length=80)

    def clean(self):
        data = super().clean()
        amount, on = data.get("opening_cash"), data.get("opening_cash_on")
        if "opening_cash" in self.errors or "opening_cash_on" in self.errors:
            return data
        if amount is not None and on is None:
            self.add_error("opening_cash_on", "Enter the date of the opening balance.")
        if on is not None and amount is None:
            self.add_error("opening_cash", "Enter the opening balance for that date.")
        return data


@login_required
def accounting(request):
    """Export, deposits, reconciliation, 1099 worksheet and setup."""
    import datetime

    from ledger import accounting as acc
    from ledger.models import AccountingSetup, BankReconciliation, DepositBatch

    _finance(request)
    can_manage = policy.can(request.user, "accounting.manage")
    if request.method == "POST":
        policy.require(request.user, "accounting.manage")
        section = request.POST.get("section")
        try:
            if section == "deposit":
                acc.create_deposit(
                    entry_ids=request.POST.getlist("entries"),
                    deposited_on=_date(request.POST.get("deposited_on"), timezone.localdate()),
                    bank_reference=request.POST.get("bank_reference", ""),
                    actor=request.user,
                    request=request,
                )
                messages.success(request, "Deposit recorded.")
            elif section == "void":
                batch = get_object_or_404(DepositBatch, pk=request.POST.get("batch") or 0)
                acc.void_deposit(batch, actor=request.user, request=request)
                messages.success(request, "Deposit voided; its payments are undeposited again.")
            elif section == "setup":
                return _accounting_setup_save(request)
            else:
                raise Http404
        except acc.AccountingError as exc:
            messages.error(request, str(exc))
        except ValueError:
            messages.error(request, "Check the amount (dollars, e.g. 1250.00).")
        return redirect("accounting")
    if request.GET.get("tab") == "setup":
        policy.require(request.user, "accounting.manage")
        return _accounting_setup_page(request, AccountingSetupForm(initial=_setup_initial()))
    today = timezone.localdate()
    year = int(request.GET.get("year") or today.year - (1 if today.month < 4 else 0))
    undeposited = list(acc.undeposited_payments()) if can_manage else []
    # U15: the Tax worksheet's 1099 section, when it can be opened, is the one copy.
    tax_on = features.enabled("financial_statements", request) and policy.can(
        request.user, "tax.view"
    )
    return render(
        request,
        "ledger/accounting.html",
        {
            "can_manage": can_manage,
            "books_on": features.enabled("books", request),
            # 0.54.0: the chart of accounts and the general ledger.
            "books_view": policy.can(request.user, "books.view"),
            # Journal entries (0.54.0): books readers, while the books are on.
            "journal_on": features.enabled("books", request)
            and policy.can(request.user, "books.view"),
            "bank_feed_on": features.enabled("bank_feeds", request)
            and policy.can(request.user, "bank_feed.view"),
            "undeposited": undeposited,
            "undeposited_total": abs(sum(e.amount_cents for e in undeposited)),
            "batches": DepositBatch.objects.all()[:20],
            "reconciliations": BankReconciliation.objects.all()[:12],
            "setup_summary": acc.setup_summary(AccountingSetup.get()),
            # D147: the one money source, its source named.
            "money": _money_position(),
            "year": year,
            "vendors_1099": [] if tax_on else acc.vendor_1099_totals(year),
            "tax_worksheet_on": tax_on,
            "month_start": today.replace(day=1),
            "last_month_start": (today.replace(day=1) - datetime.timedelta(days=1)).replace(day=1),
            "today": today,
        },
    )


def _money_position():
    from ledger import money

    return money.position()


def _setup_initial() -> dict:
    from core.templatetags.portal import cents_plain
    from ledger.models import AccountingSetup

    setup = AccountingSetup.get()
    if setup.opening_cash_on is None and not setup.opening_cash_cents:
        return {}
    return {
        "opening_cash": cents_plain(setup.opening_cash_cents),
        "opening_cash_on": setup.opening_cash_on,
    }


def _accounting_setup_page(request, form, status=200):
    """Accounting's Setup tab: accounts grouped under plain headings, then
    the opening balance (owner request 2026-11-26)."""
    from ledger import accounting as acc
    from ledger.models import AccountingSetup

    typed, start_seen = None, acc.start_mark(AccountingSetup.get())
    if form.is_bound:
        # Drawn again after an error with what was typed: the mark is the one that came
        # with it, so a second press is refused too until the page is opened anew.
        start_seen = form.data.get("start_seen", "")[:40]
        typed = {key: form.data.get(f"gl_{key}", "") for key in acc.GL_LABELS}
    return render(
        request,
        "ledger/accounting_setup.html",
        {
            "form": form,
            "groups": acc.setup_groups(AccountingSetup.get(), typed),
            "summary": acc.setup_summary(AccountingSetup.get()),
            "opening_lock": _opening_lock(),
            "start_seen": start_seen,
            "books_on": features.enabled("books", request),
        },
        status=status,
    )


def _opening_lock() -> str:
    """D123: why the books' start and opening balance no longer change."""
    from ledger.books.opening import books_start_lock_reason
    from ledger.models import AccountingSetup

    if AccountingSetup.get().opening_cash_on is None:
        return ""
    return books_start_lock_reason()


def _accounting_setup_save(request):
    from ledger import accounting as acc
    from ledger.models import AccountingSetup

    form = AccountingSetupForm(request.POST)
    if not form.is_valid():
        return _accounting_setup_page(request, form)
    data = form.cleaned_data
    try:
        acc.save_setup(
            gl_accounts=acc.gl_text(
                AccountingSetup.get(), {key: data[f"gl_{key}"] for key in acc.GL_LABELS}
            ),
            opening_cash_cents=data["opening_cash"] or 0,
            opening_cash_on=data["opening_cash_on"],
            start_seen=request.POST.get("start_seen", "")[:40],
            actor=request.user,
            request=request,
        )
    except acc.AccountingError as exc:
        form.add_error(None, str(exc))
        return _accounting_setup_page(request, form)
    messages.success(request, "Accounting setup saved.")
    return redirect(reverse("accounting") + "?tab=setup")


@login_required
def accounting_export(request):
    from django.http import HttpResponse

    from ledger import accounting as acc

    _finance(request)
    policy.require(request.user, "finance.view")
    start = _date(request.GET.get("start"))
    end = _date(request.GET.get("end"))
    if not start or not end:
        messages.error(request, "Choose the start and end dates.")
        return redirect("accounting")
    try:
        data = acc.export_csv(start, end, actor=request.user, request=request)
    except acc.AccountingError as exc:
        messages.error(request, str(exc))
        return redirect("accounting")
    response = HttpResponse(data, content_type="text/csv")
    response["Content-Disposition"] = f'attachment; filename="journal-{start}-{end}.csv"'
    return response


@login_required
def accounting_1099(request, year):
    from django.http import HttpResponse

    from ledger import accounting as acc

    _finance(request)
    policy.require(request.user, "finance.view")
    response = HttpResponse(
        acc.vendor_1099_csv(int(year), actor=request.user, request=request),
        content_type="text/csv",
    )
    response["Content-Disposition"] = f'attachment; filename="1099-worksheet-{year}.csv"'
    return response


@login_required
def reconcile(request):
    """Accounting's "Reconcile a bank statement" (D147): one reconciliation
    engine, the books' per-account reconciliation the month close uses
    (``ledger.books.journal.reconcile_account``). With one bank account in
    the books this goes straight to its page (Find the difference); with
    several it lists each with the books' figure and links to its page.
    Before the books start it says so and links to starting them. Nothing is
    recorded here any more; earlier reconciliations stay readable on
    Accounting."""
    import datetime

    from ledger.bankfeeds.views import statement_upload_context
    from ledger.books import close as books_close
    from ledger.books import funds as books_funds
    from ledger.books import journal, periods

    # Reading it is the books' read permission (the auditor included, like
    # the per-account pages it links to; 0.55.0 full check PAGE-2098).
    policy.require(request.user, "books.view")
    if request.method == "POST":
        policy.require(request.user, "accounting.manage")
        messages.error(
            request,
            "Bank statements are reconciled for each bank account on its own page in the books.",
        )
        return redirect("reconcile")
    statement_date = _date(request.GET.get("date"))
    today = timezone.localdate()
    as_of = statement_date or (today.replace(day=1) - datetime.timedelta(days=1))
    as_of = min(as_of, today)
    in_use = books_close.books_in_use()
    accounts = books_funds.accounts() if in_use else []
    period = periods.month_key(as_of)
    can_view_books = policy.can(request.user, "books.view")
    if in_use and len(accounts) == 1 and can_view_books:
        return redirect(
            reverse("books_workbench", args=[accounts[0].connection_id]) + f"?period={period}"
        )
    rows = []
    for setup in accounts:
        rec = journal.reconcile_account(setup, as_of)
        rows.append(
            {
                "setup": setup,
                "rec": rec,
                "url": reverse("books_workbench", args=[setup.connection_id]) + f"?period={period}",
            }
        )
    return render(
        request,
        "ledger/reconcile.html",
        {
            "in_use": in_use,
            "books_on": features.enabled("books", request),
            "can_view_books": can_view_books,
            "can_setup_books": policy.can(request.user, "books.setup"),
            "as_of": as_of,
            "rows": rows,
            # D169: possible double payments in the first 60 days.
            "double_payments": _double_payment_count(request),
            **statement_upload_context(request.user, accounts, as_of),
        },
    )


def _double_payment_count(request) -> int:
    from ledger import double_payments

    return double_payments.count_for(request.user)


def _case_letters(request, case) -> list:
    """The case's letters, each with what became of its paper copy (#689)."""
    from comms import services as comms

    letters = list(CollectionLetter.objects.for_user(request.user).filter(case=case))
    if policy.can(request.user, "mail.print"):
        for letter in letters:
            letter.copied = comms.case_copy_state(letter)
    return letters


def _mailing_costs(request, case, own_matter: bool) -> dict:
    """D155: each letter's mailing cost on the owner's account, and
    whether this person may enter the postage for a notice mailed by hand."""
    from comms import papermail
    from ledger import collection_costs
    from ledger.models_collect import CollectionMailingCost

    costs = {
        c.letter_id: c
        for c in CollectionMailingCost.objects.for_user(request.user).filter(letter__case=case)
    }
    ok, _citation = collection_costs.allowed()
    return {
        "mailing_costs": costs,
        "can_charge_postage": ok
        and not own_matter
        and case.state != "closed"
        and policy.can(request.user, "ledger.manage")
        and policy.can(request.user, "collections.manage")
        and not papermail.case_costs_misplaced(case),
    }


@login_required
@require_POST
def collection_mailing_cost(request, pk):
    """D155: charge the postage paid for a notice the board mailed itself
    to the owner's account (only with the board's cited rule)."""
    from ledger import collection_costs

    case = get_object_or_404(CollectionCase.objects.for_user(request.user), pk=pk)
    policy.require(request.user, "collections.manage")
    letter = get_object_or_404(
        CollectionLetter.objects.for_user(request.user).filter(case=case),
        pk=request.POST.get("letter") or 0,
    )
    from comms import services as comms

    if comms.case_letter_sent_by_service(letter):
        messages.error(request, "This notice went through the print-and-mail service.")
        return redirect("collection_detail", pk=case.pk)
    try:
        amount = parse_cents(request.POST.get("amount", ""))
    except ValueError:
        amount = 0
    from core import conflicts

    try:
        conflicts.refuse(
            request.user,
            case,
            area="collection",
            action="mailing_cost",
            request=request,
            error=collection_costs.MailingCostError,
        )
        row = collection_costs.charge(
            letter, amount, how="by_hand", actor=request.user, request=request
        )
    except collection_costs.MailingCostError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request, f"{format_cents(row.amount_cents)} postage charged to the owner's account."
        )
    return redirect("collection_detail", pk=case.pk)


@login_required
@require_POST
def collection_paper_copy(request, pk):
    """ "Also prepare a paper copy" of one of this case's letters (WT-006):
    a Paper mail mailing for this home only (D55 records)."""
    from comms import services as comms

    case = get_object_or_404(CollectionCase.objects.for_user(request.user), pk=pk)
    policy.require(request.user, "collections.manage")
    policy.require(request.user, "mail.print")
    letter = get_object_or_404(
        CollectionLetter.objects.for_user(request.user).filter(case=case),
        pk=request.POST.get("letter") or 0,
    )
    try:
        mailing = comms.paper_copy_of_case_letter(
            letter, actor=request.user, request=request, again="again" in request.POST
        )
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("collection_detail", pk=case.pk)
    messages.success(request, "Paper copy prepared for this home. Print it below.")
    return redirect("paper_mail_detail", pk=mailing.pk)


@login_required
@require_POST
def collection_letter(request, pk):
    from ledger import accounting as acc

    case = get_object_or_404(CollectionCase.objects.for_user(request.user), pk=pk)
    try:
        data, kind = acc.generate_case_letter(case, actor=request.user, request=request)
    except acc.AccountingError as exc:
        messages.error(request, str(exc))
        return redirect("collection_detail", pk=case.pk)
    from ledger.collect_views import notice_emailed_message

    messages.success(request, notice_emailed_message(case, kind))
    return pdf_response(data, f"{kind}-notice-lot-{case.lot.number}.pdf")


@login_required
def finance_overview(request):
    """Finance overview (D89): every finance component this person may open,
    with its status, its own waiting count and a link."""
    policy.require(request.user, "finance.view")
    from ledger import finance_overview as overview

    return render(request, "ledger/finance_overview.html", overview.build(request))
