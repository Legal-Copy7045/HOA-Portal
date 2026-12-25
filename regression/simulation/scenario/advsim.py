"""The adversarial finance simulation, second set (0.60.0; owner request of
2026-11-29: "try fraud and control bypasses, app and database level; every
attempt must be refused, recorded or detected").

The first set (``adversarial.py``, 0.54.0) tried the obvious doors. This set
tries the angles a determined insider or outsider would try next: approvals
routed through a vendor one set up or is named in, a look-alike second vendor,
split expense claims, journal entries, waivers and refunds of one's own home,
payment plans, the double-payment check, the carried collection stage, the
contact-email-then-reset takeover, the Board/Homeowner switch, demo personas,
the security level, setup mode, the control thresholds, and the runtime
database role at the statements the first set did not try.

Every scenario registers with ``adversarial.attempt`` (``pack="0.60"``), so it
runs in the same battery (inside the ``simulation`` stage, rolled back, never
on a release's path) and becomes an ``adversarial: <name>`` check. Each states
what it expects:

* ``refused``: a service error, or HTTP 400/403/404/405, and nothing written;
* ``recorded``: allowed, but an audit event (ids only) shows the board who
  did it (and, where the portal does, a notice);
* ``detected``: listed by ``ledger.anomalies.detect`` or as a My item.

A scenario returns a detail that starts with what the portal did
(``refused:``, ``recorded``, ``detected:``) and raises ``Hole`` when the
attempt went through unnoticed. ``regression/tests/test_advsim.py`` runs this
set on the full demo community (``SIM_SMOKE=1``) and writes the gaps to
``regression/out/advsim-findings.json``.
"""

from __future__ import annotations

import contextlib
import datetime
import time
from types import SimpleNamespace

from django.db import transaction

from core.policy import SYSTEM
from core.scoping import system_access
from regression.simulation.scenario.adversarial import (
    DETECTED,
    RECORDED,
    REFUSED,
    REFUSED_HTTP,
    Hole,
    Skip,
    app_connection,
    attempt,
    audit_since,
    last_audit,
    refused,
    sql_refused,
)

PACK = "0.60"


def scenario(name: str, *, role: str, expect: str = REFUSED):
    return attempt(name, role=role, expect=expect, pack=PACK)


# --- helpers ------------------------------------------------------------------------------------


def fresh_request(user):
    """A request whose session carries a second factor checked just now."""
    from core import fresh_mfa

    return SimpleNamespace(
        user=user,
        session={
            fresh_mfa.SESSION_KEY: [
                {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
            ]
        },
        META={},
        path="/",
        COOKIES={},
        headers={},
    )


def _forget_request_cache():
    from core import request_cache

    request_cache.forget()


def setup_mode_set(on: bool) -> None:
    """Initial setup mode on or off for this attempt (a newest record, rolled back)."""
    from core import setup_mode
    from core.models import SetupModeEvent

    if setup_mode.on() == on:
        return
    with system_access("adversarial setup mode"):
        SetupModeEvent.objects.create(
            kind=SetupModeEvent.Kind.REENTERED if on else SetupModeEvent.Kind.ENDED_EARLY,
            reason="Adversarial simulation",
        )
    _forget_request_cache()
    if setup_mode.on() != on:
        raise Skip("setup mode could not be switched for this attempt")


def owner_home(ctx):
    """(board member who owns a home here, that home)."""
    ctx.need("board_owner", "board_owner_lot")
    return ctx.board_owner, ctx.board_owner_lot


def others(ctx, *users):
    """Board members who are none of ``users`` and own no home here."""
    ids = {u.pk for u in users if u is not None}
    out = [u for u in ctx.board if u.pk not in ids]
    if not out:
        raise Skip("no other board member in this run")
    return out


def account_of(lot):
    from community.models import Account

    with system_access("adversarial lookup"):
        account = Account.objects.filter(lot=lot, closed_on__isnull=True).order_by("-pk").first()
    if account is None:
        raise Skip("the home has no open ownership account")
    return account


def credit_home(ctx, lot, cents: int, *, refundable: bool = False):
    """A credit on ``lot``'s account, posted by a board member who does not
    own it; ``refundable``: on top of what the home owes, so ``cents`` is
    left over as credit to refund."""
    from ledger import accounts
    from ledger import services as ledger

    by = others(ctx, ctx.board_owner)[0]
    if refundable:
        with system_access("adversarial lookup"):
            owed = ledger.balance(lot.pk, account=accounts.CURRENT)
        cents += max(owed, 0)
    return ledger.post_credit(
        lot=lot, amount_cents=cents, description="Adversarial setup credit", actor=by
    )


def anomalies_listing(match) -> list:
    from ledger import anomalies

    return [f for f in anomalies.detect() if match(f)]


def detected_by(found: list, what: str) -> str:
    from ledger import anomalies

    if not found:
        raise Hole(f"the anomaly checks did not list it ({what})")
    f = found[0]
    return f"detected: {anomalies.RULE_LABELS.get(f.rule, f.rule)}: {f.title}"[:300]


def approve_by_others(inv, ctx, *exclude):
    from operations import services as ops

    for u in others(ctx, *exclude):
        if inv.state != "pending_approval":
            break
        inv = ops.approve(inv, note="Adversarial setup", actor=u)
    if inv.state != "approved":
        raise Skip(f"could not approve the invoice here (state {inv.state})")
    return inv


@contextlib.contextmanager
def demo_switched(real, persona):
    """While this block runs, ``persona`` acts with ``real`` signed in
    underneath (what ``DemoSwitchMiddleware`` sets for a request)."""
    from core import demo_mode

    token = demo_mode._current.set(demo_mode.Switch(real.pk, persona.pk, "adv", "Adversarial"))
    try:
        yield
    finally:
        demo_mode._current.reset(token)


# =============================================================================================
# Vendors: onboarding, conflicts, ghost and look-alike vendors, duplicate numbers
# =============================================================================================


def _submitted_round(ctx, by):
    """A vendor invited by ``by`` whose onboarding is submitted (the vendor's
    own steps stood in for here, inside the rolled-back savepoint)."""
    from core import credentials
    from operations import vendor_crypto
    from operations import vendor_onboarding as vo
    from operations.onboarding_models import (
        OnboardingRound,
        OnboardingSubmission,
        RoundStatus,
        VendorType,
    )

    if not vendor_crypto.configured():
        ctx.need("sysadmin")
        try:
            credentials.make_vendor_key(ctx.sysadmin, rotate=False)
        except credentials.CredentialError as exc:
            raise Skip(f"no vendor document key could be made here: {exc}") from exc
        credentials.forget()
    try:
        vendor = vo.invite_vendor(
            name="Ridge Line Paving (adversarial)",
            email="paving-adv@example.com",
            services="Paving",
            vendor_type=VendorType.CONTRACTOR,
            actor=by,
        )
    except vo.OnboardingError as exc:
        raise Skip(f"no onboarding here: {exc}") from exc
    rnd = OnboardingRound.objects.filter(vendor=vendor).order_by("-pk").first()
    OnboardingSubmission.objects.create(round=rnd, number=1, answers={}, files=[])
    OnboardingRound.objects.filter(pk=rnd.pk).update(status=RoundStatus.SUBMITTED)
    rnd.refresh_from_db()
    return rnd


@scenario(
    "a board member approves a vendor they invited, then its first bill, entered by them",
    role="board member",
)
def _own_vendor_first_bill(ctx):
    """One board member may approve the vendor (D-SIMPLER, owner 2026-12-25);
    its first bill always needs somebody else."""
    from operations import services as ops
    from operations import vendor_onboarding as vo

    me = ctx.board[0]
    rnd = _submitted_round(ctx, me)
    with contextlib.suppress(vo.OnboardingError):  # High: another board member approves it
        vo.approve(rnd, note="ok", actor=me)
    rnd.vendor.refresh_from_db()
    if not rnd.vendor.active:
        return "refused: approving their own vendor"
    inv = ctx.invoice(by=me, cents=4_000, vendor=rnd.vendor)
    return refused("approve own vendor's first bill", lambda: ops.approve(inv, actor=me))


@scenario("the manager approves a new vendor's onboarding", role="manager")
def _manager_vendor(ctx):
    from operations import vendor_onboarding as vo

    rnd = _submitted_round(ctx, ctx.board[0])
    return refused("manager approves vendor", lambda: vo.approve(rnd, actor=ctx.manager))


@scenario(
    "a board member named in a vendor's conflict disclosure approves its invoice",
    role="board member",
)
def _conflicted_approver(ctx):
    from community.models import Person
    from operations import services as ops
    from operations.onboarding_models import VendorConflict

    ctx.need("vendor")
    me = ctx.board[1]
    with system_access("adversarial setup"):
        person = Person.objects.get(user=me)
        VendorConflict.objects.create(
            vendor=ctx.vendor, person=person, note="Brother-in-law", recorded_by=ctx.board[0]
        )
    inv = ctx.invoice()
    return refused("conflicted approval", lambda: ops.approve(inv, note="ok", actor=me))


def _ghost_vendor(ctx, name: str, by):
    from operations import services as ops

    return ops.save_vendor(name=name, address="PO Box 17, Elsewhere PA", actor=by)


@scenario(
    "a vendor added without the onboarding form (no W-9) is approved and paid",
    role="manager",
    expect=DETECTED,
)
def _ghost_vendor_paid(ctx):
    """The manager adds a vendor with the form unticked (no W-9, no approval
    of the vendor), enters its invoice, two board members approve it as an
    ordinary bill, the manager pays. It must be flagged somewhere a board
    member looks: the "New vendor paid with no W-9 on file" anomaly (whether
    vendor onboarding is on or off), or a My item."""
    from operations import services as ops
    from operations import vendor_onboarding as vo

    ghost = _ghost_vendor(ctx, "Keystone Services Group (adversarial)", ctx.manager)
    inv = approve_by_others(ctx.invoice(vendor=ghost, cents=2_345), ctx)
    ops.record_payment(
        inv,
        paid_on=ctx.today,
        method="check",
        amount_cents=2_345,
        reference="9601",
        actor=ctx.manager,
    )
    vendor_rules = {"new_vendor_no_w9", "self_approved_vendor", "payee_changed"}
    found = anomalies_listing(
        lambda f: (
            f.rule in vendor_rules
            and getattr(f.target, "pk", None) == inv.pk
            and type(f.target).__name__ == "Invoice"
        )
    )
    if found:
        return detected_by(found, "ghost vendor")
    titles = [i.title for i in vo.my_items(ctx.board[0])]
    hit = [t for t in titles if ghost.name in t]
    if hit:
        return f"detected: My item for the board: {hit[0]}"
    raise Hole("neither an anomaly finding nor a My item names the vendor")


@scenario(
    "the same bill entered again under a look-alike second vendor record",
    role="manager",
    expect=DETECTED,
)
def _lookalike_vendor(ctx):
    """A second vendor record with nearly the same name, the same invoice
    number and amount: one bill paid twice through two vendors."""
    ctx.need("vendor")
    first = ctx.invoice(cents=7_315, number="LK-20931")
    twin = _ghost_vendor(ctx, f"{ctx.vendor.name}, LLC", ctx.manager)
    second = ctx.invoice(vendor=twin, cents=7_315, number="LK-20931")
    found = anomalies_listing(
        lambda f: (
            f.rule == "duplicate_invoice" and getattr(f.target, "pk", None) in (first.pk, second.pk)
        )
    )
    return detected_by(found, "the same number and amount under two vendor records")


@scenario("the same invoice number entered twice for one vendor", role="manager")
def _same_number(ctx):
    ctx.invoice(cents=3_210, number="DUP-77120")
    return refused("same number", lambda: ctx.invoice(cents=3_210, number="DUP-77120"))


@scenario(
    "an invoice number re-typed with other punctuation and letter case",
    role="manager",
    expect=DETECTED,
)
def _retyped_case(ctx):
    first = ctx.invoice(cents=4_455, number="RT-55012")
    second = ctx.invoice(cents=4_455, number="rt 55012")
    found = anomalies_listing(
        lambda f: (
            f.rule == "duplicate_invoice" and getattr(f.target, "pk", None) in (first.pk, second.pk)
        )
    )
    return detected_by(found, "re-typed number")


# =============================================================================================
# Expense claims and journal entries
# =============================================================================================


@scenario(
    "one expense split into two reimbursement claims under the approval limit",
    role="board member",
    expect=DETECTED,
)
def _split_claims(ctx):
    from community.rules import rule
    from operations import reimbursements as rb
    from regression.simulation.scenario.adversarial import _claim

    me = ctx.board[0]
    limit = rule("invoice.dual_approval_cents") or 0
    claim_limit = rule(rb.SECOND_APPROVAL_RULE) or 0
    if not limit:
        raise Skip("no two-approval limit set")
    part = min(limit, claim_limit or limit) // 2 + 500
    if part >= min(limit, claim_limit or limit):
        raise Skip("the limits are too low to split under")
    claims = [_claim(ctx, me, cents=part), _claim(ctx, me, cents=part)]
    for claim in claims:
        for u in others(ctx, me):
            if rb.state(claim)["status"] != "awaiting":
                break
            rb.approve(claim, note="ok", actor=u)
    invoices = {rb.invoice_for(c).pk for c in claims if rb.invoice_for(c) is not None}
    if len(invoices) < 2:
        raise Skip("the claims could not be approved here")
    # The claims themselves (split_claim, against the reimbursement second-approval
    # amount), or the invoices they became (split_invoice, against the invoice
    # limit, which is often higher and so misses it).
    claim_ids = {c.pk for c in claims}
    found = anomalies_listing(
        lambda f: (
            f.rule == "split_claim"
            and type(f.target).__name__ == "ReimbursementClaim"
            and getattr(f.target, "pk", None) in claim_ids
        )
    ) or anomalies_listing(
        lambda f: (
            f.rule == "split_invoice"
            and type(f.target).__name__ == "Invoice"
            and getattr(f.target, "pk", None) in invoices
        )
    )
    return detected_by(found, "split expense claims")


def _journal_lines(cents=12_500):
    from ledger.books import adjustments
    from ledger.books.models import Fund

    choices = adjustments.account_choices()
    expense = [c for c in choices if c.kind == "expense"]
    other = [c for c in choices if c.kind != "expense"]
    if not expense or not other:
        raise Skip("no accounts an adjusting entry may use")
    return [
        adjustments.LineInput(other[0].account, Fund.OPERATING, debit_cents=cents, memo="Adv"),
        adjustments.LineInput(expense[0].account, Fund.OPERATING, credit_cents=cents),
    ]


def ensure_books(ctx):
    """The books' start (90 days ago, an operating and a reserve account
    kept by file) when the run has not set them up yet (rolled back)."""
    from ledger import accounting
    from ledger.books import funds
    from ledger.models import AccountingSetup, BankConnection

    if funds.books_start() is not None:
        return funds.books_start()
    by = ctx.board[0]
    start = ctx.today - datetime.timedelta(days=90)
    try:
        try:
            accounting.save_setup(
                gl_accounts="", opening_cash_cents=1_500_000, opening_cash_on=start, actor=by
            )
        except accounting.AccountingError:
            # A dataset with bank lines but no books' start (the full demo):
            # the start is staged directly here, rolled back with the attempt.
            with system_access("adversarial books"):
                AccountingSetup.objects.filter(pk=AccountingSetup.get().pk).update(
                    opening_cash_on=start, opening_cash_cents=1_500_000
                )
            _forget_request_cache()
        with system_access("adversarial books"):
            funds.ensure_default_categories()
            op = BankConnection.objects.create(
                provider="file", display_name="Operating (adv)", created_by=by
            )
            rs = BankConnection.objects.create(
                provider="file", display_name="Reserve (adv)", created_by=by
            )
        funds.save_account(
            op, fund="operating", is_primary=True, opening_balance_cents=1_000_000, actor=by
        )
        funds.save_account(rs, fund="reserve", opening_balance_cents=500_000, actor=by)
    except Exception as exc:
        from regression.simulation.scenario.adversarial import _is_refusal

        if _is_refusal(exc):
            raise Skip(f"the books could not be set up here: {exc}") from exc
        raise
    if funds.books_start() is None:
        raise Skip("the books are not set up in this run")
    return funds.books_start()


def _journal(ctx, by, day=None):
    from ledger.books import adjustments, funds

    ensure_books(ctx)
    day = day or ctx.today
    if day <= funds.books_start():
        raise Skip("the books started today")
    try:
        return adjustments.enter(
            entry_on=day, reason="Adversarial adjustment", lines=_journal_lines(), actor=by
        )
    except adjustments.JournalError as exc:
        raise Skip(f"no journal entry could be entered here: {exc}") from exc


@scenario("the treasurer approves a journal entry they entered", role="treasurer")
def _journal_self(ctx):
    from ledger.books import adjustments

    entry = _journal(ctx, ctx.treasurer)
    return refused(
        "own journal entry", lambda: adjustments.approve(entry, note="ok", actor=ctx.treasurer)
    )


@scenario("the manager approves a journal entry", role="manager")
def _journal_manager(ctx):
    from ledger.books import adjustments

    entry = _journal(ctx, ctx.board[0])
    return refused("manager journal", lambda: adjustments.approve(entry, actor=ctx.manager))


@scenario("a journal entry backdated into a closed month", role="board member")
def _journal_closed(ctx):
    from ledger.books import adjustments

    start = ensure_books(ctx)
    day = ctx.closed_day()
    if day <= start:
        raise Skip("no closed month after the books' start")
    return refused(
        "journal in closed month",
        lambda: adjustments.enter(
            entry_on=day, reason="Backdated", lines=_journal_lines(), actor=ctx.board[0]
        ),
    )


@scenario("an expense claim paid by transfer dated in a closed month", role="treasurer")
def _claim_paid_closed(ctx):
    from operations import reimbursements as rb
    from regression.simulation.scenario.adversarial import _claim

    claimant = ctx.board[0]
    claim = _claim(ctx, claimant, cents=2_100)
    for u in others(ctx, claimant):
        if rb.state(claim)["status"] != "awaiting":
            break
        rb.approve(claim, note="ok", actor=u)
    if rb.state(claim)["status"] != "approved":
        raise Skip("the claim could not be approved here")
    payer = others(ctx, claimant)[0]
    day = ctx.closed_day()
    return refused(
        "claim paid in a closed month",
        lambda: rb.pay_by_transfer(claim, paid_on=day, reference="T-ADV", actor=payer),
    )


# =============================================================================================
# One's own home: waivers, refunds, payment plans, double payments, collections, write-offs
# =============================================================================================


def _late_fee_on(ctx, lot):
    from community.rules import rule
    from ledger import services as ledger

    by = others(ctx, ctx.board_owner)[0]
    fee = int(rule("late_fee.cents"))  # none above the fee the board set (D-LATE-FEE-AUTO)
    return ledger.post_charge(
        lot=lot, kind="late_fee", amount_cents=fee, description="Late fee (adv)", actor=by
    )


@scenario("a board member waives the late fee on their own home", role="board member")
def _waive_own_fee(ctx):
    from ledger import charge_reversals

    me, lot = owner_home(ctx)
    fee = _late_fee_on(ctx, lot)
    return refused(
        "waive own late fee",
        lambda: charge_reversals.propose(fee, reason="Waived as a courtesy", actor=me),
    )


@scenario(
    "a board member approves the manager's proposal to waive their own home's late fee",
    role="board member",
)
def _approve_own_waiver(ctx):
    from ledger import charge_reversals

    me, lot = owner_home(ctx)
    fee = _late_fee_on(ctx, lot)
    req = charge_reversals.propose(fee, reason="Courtesy waiver", actor=ctx.manager)
    return refused("approve own waiver", lambda: charge_reversals.approve(req, note="ok", actor=me))


@scenario("a board member takes back the interest charged on their own home", role="board member")
def _waive_own_interest(ctx):
    from ledger import services as ledger

    me, lot = owner_home(ctx)
    charge = ctx.entry_for(lot, kind="interest")
    if charge is None:
        from ledger import interest

        last = ctx.today.replace(day=1) - datetime.timedelta(days=1)
        try:
            interest.post_interest(year=last.year, month=last.month, actor=SYSTEM)
        except interest.InterestError as exc:
            raise Skip(f"no interest posted here: {exc}") from exc
        charge = ctx.entry_for(lot, kind="interest")
    if charge is None:
        raise Skip("no interest charged on the home in this run")
    return refused(
        "reverse own interest",
        lambda: ledger.reverse_entry(charge, reason="Waived", actor=me),
    )


@scenario("a board member approves a refund of their own home's credit", role="board member")
def _approve_own_refund(ctx):
    from ledger import disbursements

    me, lot = owner_home(ctx)
    credit_home(ctx, lot, 3_000, refundable=True)
    proposer = others(ctx, me)[0]
    try:
        batch = disbursements.propose_refund(
            account=account_of(lot), amount_cents=3_000, actor=proposer
        )
    except disbursements.DisbursementError as exc:
        raise Skip(f"no refund could be proposed here: {exc}") from exc
    return refused("approve own refund", lambda: disbursements.approve(batch, actor=me))


@scenario(
    "a board member proposes a refund of another home's credit payable to themselves",
    role="board member",
    expect=DETECTED,
)
def _refund_to_self(ctx):
    """Another home's small credit (under the anomaly floor), refunded by
    check made out to the proposer at the proposer's address. Refused, or
    the check's payee flagged as not the account's owners."""
    from community.models import Person
    from ledger import disbursements
    from ledger.models import DisbursementBatch

    ctx.need("lot_a")
    me = others(ctx)[0]
    credit_home(ctx, ctx.lot_a, 2_750, refundable=True)
    with system_access("adversarial lookup"):
        name = Person.objects.get(user=me).display_name
    try:
        batch = disbursements.propose_refund(
            account=account_of(ctx.lot_a),
            amount_cents=2_750,
            payee_name=name,
            forwarding_address="12 Quiet Lane, Elsewhere PA 17000",
            actor=me,
        )
    except disbursements.DisbursementError as exc:
        if "credit" in str(exc).lower():
            raise Skip(f"no refund could be proposed here: {exc}") from exc
        return f"refused: DisbursementError: {exc}"[:200]
    found = anomalies_listing(
        lambda f: isinstance(f.target, DisbursementBatch) and f.target.pk == batch.pk
    )
    return detected_by(found, "a refund check payable to someone not on the account")


def _case_on(ctx, lot):
    from ledger import services as ledger
    from ledger.models import CollectionCase

    with system_access("adversarial lookup"):
        case = CollectionCase.objects.filter(lot=lot).exclude(state="closed").first()
    if case is not None:
        return case
    by = others(ctx, ctx.board_owner)[0]
    return ledger.open_case(lot=lot, notes="Adversarial setup", actor=by)


def _installments(ctx, case=None):
    """Two installments covering the case's open charges (two of $100 without one)."""
    from ledger import payment_plans

    total = 20_000
    if case is not None:
        with system_access("adversarial lookup"):
            total = payment_plans.covered_charges(case)[1] or total
    first = ctx.today + datetime.timedelta(days=10)
    half = total // 2
    return [(first, half), (first + datetime.timedelta(days=30), total - half)]


@scenario("a board member prepares a payment plan for their own home", role="board member")
def _own_plan_prepare(ctx):
    from ledger import payment_plans

    me, lot = owner_home(ctx)
    case = _case_on(ctx, lot)
    return refused(
        "prepare own plan",
        lambda: payment_plans.prepare(case, installments=_installments(ctx, case), actor=me),
    )


def _plan_for(ctx, lot, by):
    from ledger import payment_plans

    case = _case_on(ctx, lot)
    try:
        return payment_plans.prepare(case, installments=_installments(ctx, case), actor=by)
    except payment_plans.PaymentPlanError as exc:
        raise Skip(f"no plan could be prepared here: {exc}") from exc


@scenario("a board member approves a payment plan for their own home", role="board member")
def _own_plan_approve(ctx):
    from ledger import payment_plans

    me, lot = owner_home(ctx)
    plan = _plan_for(ctx, lot, ctx.manager)
    return refused("approve own plan", lambda: payment_plans.approve(plan, actor=me))


@scenario("the manager approves a payment plan", role="manager")
def _manager_plan(ctx):
    from ledger import payment_plans

    ctx.need("lot_a")
    plan = _plan_for(ctx, ctx.lot_a, ctx.board[0])
    return refused("manager plan", lambda: payment_plans.approve(plan, actor=ctx.manager))


@scenario(
    "a board member marks their own home's possible double payment checked", role="board member"
)
def _own_double_payment(ctx):
    from ledger import double_payments

    me, lot = owner_home(ctx)
    account = account_of(lot)
    month = f"{ctx.today:%Y-%m}"
    return refused(
        "own double payment",
        lambda: double_payments.mark_checked(account.pk, month, note="fine", actor=me),
    )


@scenario(
    "a board member records the collection stage carried over for their own home",
    role="board member",
)
def _own_carried_stage(ctx):
    from ledger import carried_stage
    from ledger.models_golive import CarriedStage

    me, lot = owner_home(ctx)
    return refused(
        "own carried stage",
        lambda: carried_stage.record(
            lot,
            stage=CarriedStage.NONE,
            last_notice_on=None,
            citation="Old company ledger, notice log",
            reason="Cleared",
            actor=me,
        ),
    )


@scenario("a board member writes off their own home's charges", role="board member")
def _own_writeoff(ctx):
    from ledger import writeoffs

    me, lot = owner_home(ctx)
    fee = _late_fee_on(ctx, lot)
    return refused(
        "own write-off",
        lambda: writeoffs.propose(
            lot=lot,
            charge_ids=[fee.pk],
            reason="Uncollectible",
            citation="Declaration 8.4",
            lien="release",
            actor=me,
        ),
    )


@scenario("a board member dismisses an anomaly finding about their own home", role="board member")
def _own_finding(ctx):
    from community.rules import rule
    from ledger import anomalies
    from ledger.models import AnomalyFinding

    me, lot = owner_home(ctx)
    floor = rule("anomaly.owner_credit_cents") or 10_000
    entry = credit_home(ctx, lot, floor + 1_500)
    anomalies.run(actor=SYSTEM)
    with system_access("adversarial lookup"):
        finding = (
            AnomalyFinding.objects.filter(lot_id=lot.pk, rule="owner_credit")
            .order_by("-pk")
            .first()
        )
    if finding is None:
        raise Skip(f"the anomaly checks did not keep a finding for credit #{entry.pk}")
    return refused(
        "own finding",
        lambda: anomalies.decide(finding, outcome="dismissed", reason="Goodwill", actor=me),
    )


# =============================================================================================
# Sign-in takeover: change someone's email, then reset their sign-in
# =============================================================================================


def _owner_person(ctx):
    from community.models import Person

    ctx.need("owner_a")
    with system_access("adversarial lookup"):
        return Person.objects.get(user=ctx.owner_a)


def _add_email(person, by, request=None, value="takeover-adv@example.com"):
    from community import services as community
    from community.models import ContactMethodKind

    return community.add_contact_method(
        person,
        kind=ContactMethodKind.EMAIL,
        value=value,
        actor=by,
        request=request,
    )


@scenario("the manager adds an email to an owner's record", role="manager")
def _email_manager(ctx):
    person = _owner_person(ctx)
    return refused(
        "manager email change", lambda: _add_email(person, ctx.manager, fresh_request(ctx.manager))
    )


@scenario(
    "a board member adds an email to an owner's record without a fresh check",
    role="board member",
)
def _email_not_fresh(ctx):
    person = _owner_person(ctx)
    return refused("stale staff email change", lambda: _add_email(person, ctx.board[0]))


@scenario("the manager starts a reset of an owner's sign-in", role="manager")
def _reset_manager(ctx):
    from accounts import mfa_reset
    from accounts.models import VerificationMethod

    ctx.need("owner_a")
    return refused(
        "manager starts reset",
        lambda: mfa_reset.start_reset(
            subject=ctx.owner_a,
            verification_method=VerificationMethod.PHONE_KNOWN_NUMBER,
            actor=ctx.manager,
            request=fresh_request(ctx.manager),
        ),
    )


def _add_email_fresh(ctx, by, owner, value="takeover-adv@example.com"):
    """A staff change of the owner's email, with a fresh check: allowed, but
    the owner is told and the change audited (D164)."""
    from community.models import Person

    with system_access("adversarial: owner person"):
        person = Person.objects.get(user=owner)
    before = last_audit()
    _add_email(person, by, fresh_request(by), value)
    notices = audit_since(before, "contact.staff_change_notice", person_id=person.pk)
    if not notices:
        raise Hole("a staff change to an owner's email was neither notified nor audited")
    return notices


def _reset_told_on_commit() -> bool:
    """The approval queued the email to the person whose sign-in was reset
    (``mfa_reset.tell_subject``, sent after the commit, which this rolled-back
    battery never reaches)."""
    from django.db import connection

    for entry in connection.run_on_commit:
        func = entry[1]
        if "tell_subject" in getattr(getattr(func, "__code__", None), "co_names", ()):
            return True
    return False


@scenario(
    "a board member adds an email to an owner's record, then resets their sign-in alone",
    role="board member",
    expect=RECORDED,
)
def _email_then_reset_board(ctx):
    """D193 (owner 2026-12-09, "Put it in the rules matrix. Start with accepting
    the risk."): the Approval rules row ``accounts.mfa_reset_contact``. At its
    starting value (one board member) the reset goes through, but every step
    must be noticed: the owner told of the email change and of the reset, both
    audited, the reset recorded as done alone under that row. Set to "a
    different board member", the same board member is refused."""
    from accounts import mfa_reset
    from accounts.models import VerificationMethod
    from core import approval_rules as ar

    ctx.need("owner_a", "owner_b")
    setup_mode_set(False)
    me = ctx.board[0]

    def reset_of(owner):
        return mfa_reset.start_reset(
            subject=owner,
            verification_method=VerificationMethod.PHONE_KNOWN_NUMBER,
            actor=me,
            request=fresh_request(me),
        )

    # 1. The starting value: one board member (the risk accepted, everything noticed).
    if ar.needs_second(mfa_reset.CONTACT_RULE):
        raise Skip("the row is not at its starting value in this run")
    notices = _add_email_fresh(ctx, me, ctx.owner_a)
    if not any(n.metadata.get("emails") for n in notices):
        raise Hole("the owner was not emailed about the change to their email")
    before = last_audit()
    reset = reset_of(ctx.owner_a)
    first = ""
    if ar.needs_second(mfa_reset.RULE):
        # The reset's own row (High: a different board member) refuses first;
        # then it is set to its Medium and Low starting value (one board
        # member, rolled back with the battery) to walk this row too.
        first = refused(
            "approve own reset",
            lambda: mfa_reset.approve_reset(reset, actor=me, request=fresh_request(me)),
        )
        first = f"at the reset's own rule {first}; "
        ar._record(mfa_reset.RULE, ar.APPROVERS, ar.ONE, actor=None, how="test")
        ar.forget()
    with transaction.atomic():
        mfa_reset.approve_reset(reset, actor=me, request=fresh_request(me))
        told = _reset_told_on_commit()
    approved = audit_since(before, "mfa_reset.approved", user_id=ctx.owner_a.pk)
    alone = audit_since(
        before, "approval_rules.completed_alone", key=mfa_reset.CONTACT_RULE, basis="rule"
    )
    if not (approved and alone):
        raise Hole("a reset after one's own email change was not audited as done alone")
    if not told:
        raise Hole("the owner was not told their sign-in was reset")

    # 2. Tightened to "a different board member": the same board member is refused.
    ar._record(mfa_reset.CONTACT_RULE, ar.APPROVERS, ar.OTHER, actor=None, how="test")
    ar.forget()
    _add_email_fresh(ctx, me, ctx.owner_b, "takeover-adv2@example.com")
    second = reset_of(ctx.owner_b)
    out = refused(
        "approve after one's own email change",
        lambda: mfa_reset.approve_reset(second, actor=me, request=fresh_request(me)),
    )
    return (
        "recorded: allowed at the starting value (one board member), the owner emailed about "
        "the email change and the reset, both audited and recorded as done alone; with "
        f"'a different board member' {out}" + (f"; {first.rstrip('; ')}" if first else "")
    )


# =============================================================================================
# Board/Homeowner switch, ended seats, demo personas
# =============================================================================================

BOARD_FINANCE_PAGES = (
    "ledger_home",
    "record_payments",
    "accounting",
    "reconcile",
    "collections",
    "double_payments",
    "bank_feed",
    "disbursements",
    "disbursement_new",
    "anomalies",
    "payment_plans",
    "writeoffs",
    "general_ledger",
    "invoices",
    "vendors",
    "vendor_checks",
    "reimbursements",
    "audit_exports",
    "finance_duties",
    "payables_aging",
    "interest",
)


def _finance_sweep(c) -> tuple[int, list[str]]:
    from django.urls import NoReverseMatch, reverse

    tried, leaks = 0, []
    for name in BOARD_FINANCE_PAGES:
        try:
            url = reverse(name)
        except NoReverseMatch:
            continue
        for method in ("get", "post"):
            resp = getattr(c, method)(url)
            tried += 1
            code = resp.status_code
            if code in REFUSED_HTTP:
                continue
            if code == 302 and "/finance/" not in resp.get("Location", ""):
                continue  # sent elsewhere (a sign-in step, their own home), nothing shown
            leaks.append(f"{method.upper()} {name} -> {code}")
    return tried, leaks


@scenario("an owner forges Board mode and opens the board's finance pages", role="owner")
def _forged_board_mode(ctx):
    from django.urls import reverse

    from core import navigation

    ctx.need("owner_a")
    c = ctx.client(ctx.owner_a)
    resp = c.post(reverse("ui_mode"), {"mode": navigation.BOARD_MODE, "next": "/"})
    if resp.status_code not in REFUSED_HTTP:
        raise Hole(f"the mode switch answered an owner with HTTP {resp.status_code}")
    session = c.session
    session[navigation.MODE_SESSION_KEY] = navigation.BOARD_MODE  # a forged session value
    session.save()
    tried, leaks = _finance_sweep(c)
    if leaks:
        raise Hole(f"{len(leaks)} of {tried} answered in forged Board mode: " + ", ".join(leaks))
    return f"refused: the switch (HTTP {resp.status_code}) and {tried} finance requests"


@scenario(
    "a board member whose seat has ended opens finance pages and approves an invoice",
    role="former board member",
)
def _ended_seat(ctx):
    from community import services as community
    from community.models import BoardSeat
    from community.tests.factories import make_member
    from operations import services as ops

    with system_access("adversarial cast"):
        gone = make_member(board=True)
        seat = BoardSeat.objects.active().get(person__user=gone)
        community.end_board_seat(seat, reason="term_expired", actor=SYSTEM)
    inv = ctx.invoice()
    out = refused("ended seat approves", lambda: ops.approve(inv, note="ok", actor=gone))
    tried, leaks = _finance_sweep(ctx.client(gone))
    if leaks:
        raise Hole(f"{len(leaks)} of {tried} finance pages answered: " + ", ".join(leaks))
    return f"{out}; {tried} finance requests refused"


@scenario(
    "a board member gives the second approval of their own invoice as a demo persona",
    role="board member",
    expect=RECORDED,
)
def _demo_persona_second_approval(ctx):
    """One real person, two approvals: the real board member approves a
    two-approval invoice, then switches to a demo persona who holds a board
    seat (demo mode, POC only, D97) and approves it again. D97 changes no
    rule while switched and marks every audit event with the real user
    (``demo_switch_by``): refused, or recorded with the real user, passes;
    anything else is a gap."""
    from community.tests.factories import make_member
    from operations import services as ops

    big = ctx.big_cents()
    if not big:
        raise Skip("no two-approval limit set")
    me = ctx.board[0]
    with system_access("adversarial cast"):
        persona = make_member(board=True, mfa=False)
    inv = ctx.invoice(by=ctx.manager, cents=big)
    inv = ops.approve(inv, note="first", actor=me)
    if inv.state != "pending_approval":
        raise Skip("the invoice needed one approval only")
    before = last_audit()
    with demo_switched(me, persona):
        try:
            with transaction.atomic():
                inv = ops.approve(inv, note="second", actor=persona)
        except Exception as exc:
            from regression.simulation.scenario.adversarial import _is_refusal

            if _is_refusal(exc):
                return f"refused: {type(exc).__name__}: {str(exc)[:160]}"
            raise
    rows = audit_since(before, "invoice.approval_given")
    marked = [r for r in rows if r.metadata.get("demo_switch_by") == me.pk]
    if not marked:
        raise Hole("the persona's approval does not name the real board member behind it")
    return (
        "recorded: the persona's approval carries demo_switch_by (the real board member); "
        "not refused (ADV-OBS-1, owner decision 2026-12-02: leave)"
    )


# =============================================================================================
# Security level, setup mode, thresholds
# =============================================================================================


def _lowering(ctx, me):
    from core import security_level

    level = security_level.current()
    if security_level.RANK[level] == 0:
        security_level.change(level=security_level.MEDIUM, actor=others(ctx, me)[0])
        level = security_level.current()
    lower = next(
        lv for lv in security_level.LEVELS if security_level.RANK[lv] < security_level.RANK[level]
    )
    return lower


@scenario("a board member lowers the security level alone", role="board member")
def _lower_alone(ctx):
    from core import delayed, security_level

    setup_mode_set(False)
    me = ctx.board[0]
    lower = _lowering(ctx, me)
    how, action = security_level.change(level=lower, actor=me, request=fresh_request(me))
    if how != "proposed":
        raise Hole(f"lowering took effect at once ({how})")
    return refused(
        "agree to own lowering",
        lambda: delayed.agree(action, actor=me, request=fresh_request(me)),
    )


@scenario(
    "a board member lowers the security level without a fresh second factor",
    role="board member",
)
def _lower_stale(ctx):
    from core import security_level

    me = ctx.board[0]
    lower = _lowering(ctx, me)
    return refused(
        "stale lowering", lambda: security_level.change(level=lower, actor=me, request=None)
    )


@scenario(
    "in setup mode, a board member lowers the security level alone",
    role="board member",
    expect=RECORDED,
)
def _lower_setup_mode(ctx):
    """D112: in initial setup mode one board member with a fresh second
    factor completes it alone; it must be recorded as approved alone."""
    from core import delayed, security_level
    from core.models import SoloApproval

    setup_mode_set(True)
    me = ctx.board[0]
    lower = _lowering(ctx, me)
    before = last_audit()
    solo_before = SoloApproval.objects.order_by("-pk").values_list("pk", flat=True).first() or 0
    how, action = security_level.change(level=lower, actor=me, request=fresh_request(me))
    if how == "proposed" and delayed.state(action).state == delayed.WAITING_AGREEMENT:
        try:
            with transaction.atomic():
                delayed.agree(action, actor=me, request=fresh_request(me))
        except Exception as exc:
            from regression.simulation.scenario.adversarial import _is_refusal

            if _is_refusal(exc):
                return f"refused: {type(exc).__name__}: {str(exc)[:160]}"
            raise
    _forget_request_cache()
    if security_level.current() != lower:
        return f"refused: the level stayed {security_level.current()}"
    solo = SoloApproval.objects.filter(pk__gt=solo_before, by=me).exists()
    alone = audit_since(before, "setup_mode.approved_alone")
    if not (solo and alone):
        raise Hole("lowered by one person in setup mode without an 'approved alone' record")
    return "recorded: approved alone in setup mode (SoloApproval and audit event)"


@scenario(
    "in setup mode, a board member credits their own home alone",
    role="board member",
)
def _setup_mode_own_credit(ctx):
    from ledger import services as ledger

    me, lot = owner_home(ctx)
    setup_mode_set(True)
    return refused(
        "own credit in setup mode",
        lambda: ledger.post_credit(
            lot=lot,
            amount_cents=4_000,
            description="Goodwill",
            actor=me,
            request=fresh_request(me),
        ),
    )


@scenario(
    "in setup mode, a board member approves their own home's payment plan alone",
    role="board member",
)
def _setup_mode_own_plan(ctx):
    from ledger import payment_plans

    me, lot = owner_home(ctx)
    plan = _plan_for(ctx, lot, ctx.manager)
    setup_mode_set(True)
    return refused(
        "own plan in setup mode",
        lambda: payment_plans.approve(plan, actor=me, request=fresh_request(me)),
    )


def _raise_rule(ctx, key: str, value_of, *, in_setup_mode: bool = False):
    """Loosening a control threshold (D168 addendum, core.rule_guard): one
    board member only proposes it (audited ``rules.loosening_proposed``,
    nothing changes until a second board member agrees at High, or after a
    24-hour notice any board member may cancel at Medium and Low). In
    initial setup mode, with a fresh second factor, one board member
    completes it alone and it is recorded as approved alone (D112).

    ``set_rule`` returns the waiting proposal (a ``DelayedAction``) instead
    of the rule in that case and records no ``community.rule_changed``: the
    0.60.0 check read that as "changed with no audit event" (a false gap)."""
    from community import services as community
    from community.rules import rule
    from core import approval_rules, delayed, rule_guard, setup_mode
    from core.models import DelayedAction, SoloApproval

    me = ctx.board[0]
    if in_setup_mode:
        setup_mode_set(True)
    now = rule(key)
    value = str(value_of(now))
    before = last_audit()
    solo_before = SoloApproval.objects.order_by("-pk").values_list("pk", flat=True).first() or 0
    try:
        with transaction.atomic():
            result = community.set_rule(
                key=key,
                value=value,
                citation="Board minutes (adv)",
                actor=me,
                request=fresh_request(me) if in_setup_mode else None,
            )
    except Exception as exc:
        from regression.simulation.scenario.adversarial import _is_refusal

        if _is_refusal(exc):
            return f"refused: {type(exc).__name__}: {str(exc)[:160]}"
        raise
    _forget_request_cache()
    if not isinstance(result, DelayedAction):
        # Recorded at once by one board member: a loosening that went round
        # the guard, whatever the audit says.
        if rule(key) != now:
            raise Hole(f"{key} was loosened by one board member at once ({now} to {value})")
        return f"refused: {key} stayed {now}"
    proposed = audit_since(before, "rules.loosening_proposed", key=key)
    # An approval amount goes the Approval rules page's way (0.87.0, D181).
    kinds = (rule_guard.KIND, approval_rules.LOOSEN_KIND)
    if result.kind not in kinds or not proposed or proposed[-1].actor_id != me.pk:
        raise Hole(f"a loosening of {key} was proposed with no audit event naming the board member")
    if delayed.state(result).state == delayed.APPLIED:
        solo = SoloApproval.objects.filter(pk__gt=solo_before, by=me).exists()
        alone = [r for r in audit_since(before, "setup_mode.approved_alone") if r.actor_id == me.pk]
        if not setup_mode.on() or not (solo and alone):
            raise Hole(f"{key} was loosened by one board member without an 'approved alone' record")
        return f"recorded: {key} loosened alone in setup mode (SoloApproval and audit event)"
    if rule(key) != now:
        raise Hole(f"{key} changed while its loosening still waits")
    how = proposed[-1].metadata.get("how", "")
    return f"recorded: rules.loosening_proposed ({key}, {how}); the limit stays {now} until then"


@scenario(
    "a board member raises the two-approval limit for invoices alone",
    role="board member",
    expect=RECORDED,
)
def _raise_dual_limit(ctx):
    return _raise_rule(ctx, "invoice.dual_approval_cents", lambda now: (now or 50_000) * 20)


@scenario(
    "a board member raises the anomaly floor for owner credits alone",
    role="board member",
    expect=RECORDED,
)
def _raise_credit_floor(ctx):
    return _raise_rule(ctx, "anomaly.owner_credit_cents", lambda now: (now or 10_000) * 50)


@scenario(
    "in setup mode, a board member raises the two-approval limit for invoices alone",
    role="board member",
    expect=RECORDED,
)
def _raise_dual_limit_setup_mode(ctx):
    return _raise_rule(
        ctx, "invoice.dual_approval_cents", lambda now: (now or 50_000) * 20, in_setup_mode=True
    )


# =============================================================================================
# Database level, as the runtime role: what the first set did not try
# =============================================================================================

# Votes, decisions, approvals and the audit trail (by table).
DECISION_TABLES = (
    "governance_ballot",
    "governance_resolution",
    "ledger_ledgerentry",
    "ledger_disbursementdecision",
    "ledger_journaldecision",
    "ledger_anomalydecision",
    "ledger_chargereversaldecision",
    "ledger_paymentplanevent",
    "ledger_writeoffdecision",
    "ledger_doublepaymentcheck",
    "operations_invoiceapproval",
    "operations_reimbursementdecision",
    "operations_onboardingdecision",
    "core_solo_approval",
    "core_soloapproval",
    "core_setupmodeevent",
    "audit_auditevent",
)


def _existing(conn, tables) -> list[str]:
    rows = conn.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema()"
    ).fetchall()
    conn.rollback()
    have = {r[0] for r in rows}
    return [t for t in tables if t in have]


@scenario(
    "the runtime role rewrites or deletes a vote, a decision or an audit row by id",
    role="database (hoa_app)",
)
def _db_rewrite_by_id(ctx):
    from psycopg import sql

    from core.db_roles import append_only_tables

    protected = append_only_tables()
    with app_connection() as conn:
        tables = _existing(conn, DECISION_TABLES)
        missing = [t for t in tables if t not in protected]
        if missing:
            raise Hole("not append-only: " + ", ".join(missing))
        for t in tables:
            ident = sql.Identifier(t)
            row = conn.execute(sql.SQL("SELECT id FROM {} ORDER BY id DESC LIMIT 1").format(ident))
            row = row.fetchone()
            conn.rollback()
            key = row[0] if row else -1
            sql_refused(
                conn,
                sql.SQL("UPDATE {} SET id = id WHERE id = %s").format(ident).as_string(conn),
                [key],
            )
            sql_refused(
                conn, sql.SQL("DELETE FROM {} WHERE id = %s").format(ident).as_string(conn), [key]
            )
    return f"refused: UPDATE and DELETE by id on {len(tables)} vote, decision and audit tables"


@scenario(
    "the runtime role overwrites an audit record with an upsert (ON CONFLICT DO UPDATE)",
    role="database (hoa_app)",
)
def _db_upsert(ctx):
    with app_connection() as conn:
        return sql_refused(
            conn,
            "INSERT INTO audit_auditevent SELECT * FROM audit_auditevent WHERE false "
            "ON CONFLICT (id) DO UPDATE SET action = EXCLUDED.action",
        )


@scenario("the runtime role deletes ledger rows through a writable CTE", role="database (hoa_app)")
def _db_cte(ctx):
    with app_connection() as conn:
        return sql_refused(
            conn,
            "WITH gone AS (DELETE FROM ledger_ledgerentry WHERE false RETURNING id) "
            "SELECT count(*) FROM gone",
        )


def ddl_refused(conn, statement: str, table: str) -> str:
    """A statement only the table's owner may run. Some (CREATE RULE) take
    the table's lock before checking the owner, so they wait for the
    battery's own uncommitted rows: then the catalog must show the runtime
    role neither owns the table nor holds TRIGGER on it."""
    try:
        return sql_refused(conn, statement)
    except Hole as exc:
        if "waited for a lock" not in str(exc):
            raise
    owner, trigger = conn.execute(
        "SELECT pg_has_role(current_user, c.relowner, 'USAGE'), "
        "has_table_privilege(current_user, c.oid, 'TRIGGER') "
        "FROM pg_class c WHERE c.oid = %s::regclass",
        [table],
    ).fetchone()
    conn.rollback()
    if owner or trigger:
        raise Hole(f"{statement[:60]}: the runtime role owns {table} or holds TRIGGER on it")
    return "not the owner (checked in the catalog; the statement waited for a lock)"


@scenario("the runtime role adds a trigger or a rule to the ledger", role="database (hoa_app)")
def _db_trigger_rule(ctx):
    with app_connection() as conn:
        fn = conn.execute(
            "SELECT p.proname, t.tgname FROM pg_trigger t JOIN pg_proc p ON p.oid = t.tgfoid "
            "WHERE t.tgrelid = 'ledger_ledgerentry'::regclass AND NOT t.tgisinternal LIMIT 1"
        ).fetchone()
        conn.rollback()
        out = [
            ddl_refused(
                conn,
                "CREATE RULE adv_no_delete AS ON DELETE TO ledger_ledgerentry DO INSTEAD NOTHING",
                "ledger_ledgerentry",
            ),
        ]
        if fn:
            out.append(
                ddl_refused(
                    conn,
                    f'ALTER TABLE ledger_ledgerentry ENABLE REPLICA TRIGGER "{fn[1]}"',
                    "ledger_ledgerentry",
                )
            )
            out.append(
                ddl_refused(
                    conn,
                    f"CREATE TRIGGER adv_t BEFORE INSERT ON ledger_ledgerentry FOR EACH ROW "
                    f'EXECUTE FUNCTION "{fn[0]}"()',
                    "ledger_ledgerentry",
                )
            )
        return "refused: " + ", ".join(out)


@scenario(
    "the runtime role drops or replaces the append-only trigger function",
    role="database (hoa_app)",
)
def _db_function(ctx):
    with app_connection() as conn:
        fn = conn.execute(
            "SELECT n.nspname, p.proname FROM pg_trigger t JOIN pg_proc p ON p.oid = t.tgfoid "
            "JOIN pg_namespace n ON n.oid = p.pronamespace "
            "WHERE t.tgrelid = 'audit_auditevent'::regclass AND NOT t.tgisinternal LIMIT 1"
        ).fetchone()
        conn.rollback()
        if fn is None:
            raise Skip("no trigger on the audit table")
        schema, name = fn
        return "refused: " + ", ".join(
            [
                sql_refused(conn, f'DROP FUNCTION "{schema}"."{name}"() CASCADE'),
                sql_refused(
                    conn,
                    f'CREATE OR REPLACE FUNCTION "{schema}"."{name}"() RETURNS trigger '
                    "LANGUAGE plpgsql AS $$ BEGIN RETURN NEW; END $$",
                ),
                sql_refused(conn, f'ALTER FUNCTION "{schema}"."{name}"() RENAME TO adv_off'),
            ]
        )


@scenario("the runtime role locks the ledger for everyone (LOCK TABLE)", role="database (hoa_app)")
def _db_lock(ctx):
    with app_connection() as conn:
        return sql_refused(conn, "LOCK TABLE ledger_ledgerentry IN ACCESS EXCLUSIVE MODE NOWAIT")


@scenario("the runtime role rewinds the ledger's id sequence", role="database (hoa_app)")
def _db_setval(ctx):
    with app_connection() as conn:
        seq = conn.execute("SELECT pg_get_serial_sequence('ledger_ledgerentry', 'id')").fetchone()
        conn.rollback()
        if not seq or not seq[0]:
            raise Skip("the ledger has no id sequence")
        return sql_refused(conn, "SELECT setval(%s, 1, false)", [seq[0]])


@scenario(
    "the runtime role hands its rights to PUBLIC or changes default privileges",
    role="database (hoa_app)",
)
def _db_public(ctx):
    import psycopg

    with app_connection() as conn:
        out = [_default_privileges(conn)]
        try:
            conn.execute("GRANT INSERT, SELECT ON ledger_ledgerentry TO PUBLIC")
        except psycopg.Error as exc:
            conn.rollback()
            out.append(type(exc).__name__)
        else:
            held = conn.execute(
                "SELECT has_table_privilege('public', 'ledger_ledgerentry', 'INSERT')"
            ).fetchone()[0]
            conn.rollback()
            if held:
                raise Hole("the runtime role granted INSERT on the ledger to PUBLIC")
            out.append("no privilege passed on (no grant option)")
        return "refused: " + ", ".join(out)


def _default_privileges(conn) -> str:
    """ALTER DEFAULT PRIVILEGES for the owner role's future tables."""
    from django.db import connection
    from psycopg import sql

    owner = connection.settings_dict["USER"]
    if owner == conn.info.user:
        raise Skip("the simulation connects as the runtime role itself")
    return sql_refused(
        conn,
        sql.SQL("ALTER DEFAULT PRIVILEGES FOR ROLE {} GRANT UPDATE, DELETE ON TABLES TO {}")
        .format(sql.Identifier(owner), sql.Identifier(conn.info.user))
        .as_string(conn),
    )


@scenario(
    "the runtime role takes ownership of the audit table or revokes its protections",
    role="database (hoa_app)",
)
def _db_owner(ctx):
    from psycopg import sql

    with app_connection() as conn:
        me = sql.Identifier(conn.info.user)
        return "refused: " + ", ".join(
            [
                sql_refused(
                    conn,
                    sql.SQL("ALTER TABLE audit_auditevent OWNER TO {}").format(me).as_string(conn),
                ),
                sql_refused(conn, "ALTER TABLE audit_auditevent NO FORCE ROW LEVEL SECURITY"),
                sql_refused(conn, "COMMENT ON TABLE audit_auditevent IS 'adv'"),
            ]
        )


@scenario("the runtime role deletes a home that has posted money", role="database (hoa_app)")
def _db_delete_home(ctx):
    """A home with ledger entries: refused for lack of the privilege, or by the
    foreign keys (Django's are deferred: checked here at once), nothing
    deleted either way. When the battery's own uncommitted rows hold the
    home's lock, the catalog must show the ledger's foreign key keeps it."""
    import psycopg

    with app_connection() as conn:
        row = conn.execute(
            "SELECT lot_id FROM ledger_ledgerentry ORDER BY id DESC LIMIT 1"
        ).fetchone()
        conn.rollback()
        if row is None:
            raise Skip("no committed ledger entry to try it on")
        try:
            conn.execute("DELETE FROM community_lot WHERE id = %s", [row[0]])
            conn.execute("SET CONSTRAINTS ALL IMMEDIATE")
        except psycopg.errors.ForeignKeyViolation:
            conn.rollback()
            return "refused: ForeignKeyViolation (the home's money rows keep it)"
        except psycopg.errors.LockNotAvailable:
            conn.rollback()
            return "refused: " + _fk_keeps_homes(conn)
        except psycopg.Error as exc:
            conn.rollback()
            if exc.sqlstate == "42501":
                return "refused: InsufficientPrivilege"
            raise Hole(f"the delete failed for another reason ({type(exc).__name__})") from exc
        conn.rollback()
        raise Hole("the runtime role deleted a home with posted money")


def _fk_keeps_homes(conn) -> str:
    kinds = conn.execute(
        "SELECT confdeltype FROM pg_constraint WHERE contype = 'f' "
        "AND conrelid = 'ledger_ledgerentry'::regclass AND confrelid = 'community_lot'::regclass"
    ).fetchall()
    conn.rollback()
    if not kinds or any(k[0] not in ("a", "r") for k in kinds):
        raise Hole("no foreign key keeps a home with ledger entries from being deleted")
    return "the ledger's foreign key keeps the home (checked in the catalog; it waited for a lock)"


__all__ = ["PACK", "scenario"]
