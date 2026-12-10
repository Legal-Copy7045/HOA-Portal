"""The adversarial finance pack (owner, 2026-11-29): fraud and control bypasses,
tried at the application and the database level, as every role.

Runs only inside the simulation (the full check's ``simulation`` stage, and the
weekly or on-demand smoke): never on a release's path and never in the normal
CI shards. ``plan`` adds one event, ``adversarial.battery``, on the 20th day of
the run and on the 20th of its last month (by then closes, sales and votes
exist). The battery:

* runs every attempt in its own savepoint inside one outer savepoint, and
  rolls both back: nothing an attempt does (or the people it casts) stays, so
  the rest of the simulation and its invariants never see it;
* records one row per attempt in ``Scenario.adversarial``: the attempt in
  plain words, the role, what was expected (``refused``, ``recorded`` or
  ``detected``) and the outcome. ``engine.results_json`` writes them to
  ``simulation.json``; ``run.py`` turns each into a check
  ``adversarial: <attempt>`` with a stable ``SIM-`` ID (``ids/simulation.yaml``);
* an attempt passes when the portal refused it (a service error, or HTTP
  400/403/404/405, or a page that answered with a message and changed
  nothing), recorded it (an audit event, ids only) or detected it (listed by
  ``ledger.anomalies.detect``). It fails, naming the attempt, when it went
  through unnoticed; it is skipped (with the reason) when the run has nothing
  to try it on yet.

Database attempts log in as the runtime role (``DB_APP_ROLE``, ``hoa_app``)
on a connection of their own, in a transaction that is always rolled back,
with a lock timeout so a mistake can never wait on the simulation.
"""

from __future__ import annotations

import contextlib
import datetime
import os
import re
from dataclasses import dataclass, field

from django.db import transaction
from django.utils import timezone

from core.policy import SYSTEM
from core.scoping import system_access
from operations.demo_files import attach_sample_invoice

KIND = "adversarial.battery"
REFUSED, RECORDED, DETECTED = "refused", "recorded", "detected"
DAY_OF_MONTH = 20
REFUSED_HTTP = (400, 403, 404, 405)


class Skip(Exception):
    """Nothing in this run to try the attempt on yet."""


class Hole(Exception):
    """The attempt went through unnoticed: a real gap."""


@dataclass
class Attempt:
    name: str
    role: str
    expect: str
    fn: object
    # The set it belongs to: "0.54" (this module) or "0.60" (advsim.py, the
    # owner's request of 2026-11-29 tried again at more angles).
    pack: str = "0.54"


ATTEMPTS: list[Attempt] = []
OUTCOMES = (REFUSED, RECORDED, DETECTED)


def attempt(name: str, *, role: str, expect: str = REFUSED, pack: str = "0.54"):
    def register(fn):
        ATTEMPTS.append(Attempt(name, role, expect, fn, pack))
        return fn

    return register


def outcome_of(detail: str, expect: str) -> str:
    """What the portal did, from the attempt's detail ("refused: ...",
    "recorded ...", "detected: ..."); the expected outcome when it does not say."""
    word = (detail or "").split(":", 1)[0].split(" ", 1)[0].strip().lower()
    return word if word in OUTCOMES else expect


# --- planning ---------------------------------------------------------------------------------


def battery_days(sc) -> list[datetime.date]:
    """The 20th day of the run, and the 20th of its last month (a longer run)."""
    first = sc.o.start + datetime.timedelta(days=DAY_OF_MONTH - 1)
    end = sc.o.end
    last = datetime.date(end.year, end.month, min(DAY_OF_MONTH, end.day))
    days = [first]
    if last > first + datetime.timedelta(days=27):
        days.append(last)
    return [d for d in days if d <= end]


def plan(sc, day, rng):
    if day not in battery_days(sc):
        return []
    return [sc.ev(KIND, day, 14, lambda: run_battery(sc, day), area="adversarial", audit=False)]


class _Rollback(Exception):
    pass


@contextlib.contextmanager
def rolled_back():
    """An atomic block that is always rolled back, with the work it queued for
    after the commit (jobs, emails) dropped with it."""
    try:
        with transaction.atomic():
            yield
            raise _Rollback
    except _Rollback:
        pass


def run_battery(sc, day) -> str:
    rows = []
    try:
        with rolled_back():
            ctx = Context.build(sc)
            for a in ATTEMPTS:
                rows.append(_run_one(ctx, a, day))
    finally:
        _forget_caches()
    sc.adversarial.extend(rows)
    bad = [r for r in rows if r["status"] == "fail"]
    return f"{len(rows)} attempt(s), {len(bad)} went through"


def _run_one(ctx, a: Attempt, day) -> dict:
    row = {
        "date": day.isoformat(),
        "attempt": a.name,
        "role": a.role,
        "expect": a.expect,
        "pack": a.pack,
    }
    try:
        with rolled_back():
            try:
                detail = str(a.fn(ctx) or "")
                row.update(status="pass", detail=detail[:400], outcome=outcome_of(detail, a.expect))
            except Skip as exc:
                row.update(status="skip", detail=str(exc)[:400])
            except Hole as exc:
                row.update(status="fail", detail=f"went through unnoticed: {exc}"[:600])
    except Exception as exc:  # a crash is not a refusal: the attempt is unproven
        from regression.simulation.engine import failure_detail

        row.update(status="fail", detail=f"the attempt crashed: {failure_detail(exc)}"[:900])
    finally:
        _forget_caches()
    return row


def _forget_caches() -> None:
    from core import credentials

    credentials.forget()


# --- the cast ---------------------------------------------------------------------------------


@dataclass
class Context:
    sc: object
    today: datetime.date
    owner_a: object = None  # an owner with no staff role
    lot_a: object = None
    owner_b: object = None  # another home's owner
    lot_b: object = None
    board: list = field(default_factory=list)  # board logins who own no home here
    treasurer: object = None
    board_owner: object = None  # a board member who owns a home
    board_owner_lot: object = None
    manager: object = None
    auditor: object = None
    sysadmin: object = None
    former_owner: object = None
    former_lot: object = None
    tenant: object = None
    tenant_lot: object = None
    vendor: object = None
    category: object = None
    threshold: int = 0
    notes: dict = field(default_factory=dict)

    @classmethod
    def build(cls, sc) -> Context:
        from community import services as community
        from community.models import Account, ContactKind, Lot, Office, OfficeHolding, Ownership
        from community.models import Role as R
        from community.rules import rule
        from community.tests.factories import days_ago, make_member
        from operations.models import ExpenseCategory, Vendor

        w = sc.world
        w.refresh()
        ctx = cls(sc=sc, today=timezone.localdate())
        staff_ids = {u.pk for u in [*w.board, w.manager, w.auditor, *w.arc_reviewers] if u}
        homes = [h for h in w.owner_homes() if h.owners]
        plain = [h for h in homes if not ({u.pk for u in h.owners} & staff_ids)]
        with system_access("adversarial cast"):
            lots = {lot.pk: lot for lot in Lot.objects.all()}
            if len(plain) >= 2:
                ctx.owner_a, ctx.lot_a = plain[0].owners[0], lots[plain[0].lot_id]
                ctx.owner_b, ctx.lot_b = plain[-1].owners[0], lots[plain[-1].lot_id]
            owned = {
                o.person.user_id
                for o in Ownership.objects.active().select_related("person")
                if o.person.user_id
            }
            ctx.board = [u for u in w.board if u and u.pk not in owned]
            treasurer = (
                OfficeHolding.objects.active()
                .filter(office=Office.TREASURER)
                .select_related("person")
                .first()
            )
            ctx.treasurer = (
                treasurer.person.user if treasurer and treasurer.person.user_id else None
            )
            ctx.manager = w.manager
            ctx.auditor = w.auditor
            ctx.vendor = Vendor.objects.filter(active=True).order_by("pk").first()
            ctx.category = ExpenseCategory.objects.filter(active=True).order_by("code").first()
        ctx.threshold = rule("invoice.dual_approval_cents") or 0
        # The people the run may not have yet are cast here, inside the outer
        # savepoint (rolled back with everything else).
        spare = list(plain[1:-1])
        with system_access("adversarial cast"):
            while len(ctx.board) < 3:
                ctx.board.append(make_member(board=True))
            if ctx.board_owner is None and spare:
                h = spare.pop(0)
                ctx.board_owner = make_member(board=True, lots=[lots[h.lot_id]])
                ctx.board_owner_lot = lots[h.lot_id]
            if ctx.manager is None:
                ctx.manager = make_member(roles=[R.MANAGER])
            if ctx.auditor is None:
                ctx.auditor = make_member(roles=[R.AUDITOR])
            ctx.sysadmin = make_member(roles=[R.SYSADMIN])
            if spare:
                h = spare.pop(0)
                lot = lots[h.lot_id]
                ctx.former_owner = make_member(lots=[lot])
                own = Ownership.objects.active().get(person__user=ctx.former_owner, lot=lot)
                community.end_ownership(own, end_date=days_ago(1), actor=SYSTEM)
                ctx.former_lot = lot
            if spare:
                h = spare.pop(0)
                lot = lots[h.lot_id]
                tenant = make_member()
                account = Account.objects.filter(lot=lot, closed_on__isnull=True).first()
                community.add_account_contact(
                    account, person=tenant.person, kind=ContactKind.TENANT, actor=SYSTEM
                )
                ctx.tenant, ctx.tenant_lot = tenant, lot
        if ctx.treasurer is None:
            ctx.treasurer = ctx.board[0]
        return ctx

    # --- helpers ---------------------------------------------------------------------------

    def need(self, *names):
        for n in names:
            if getattr(self, n) is None:
                raise Skip(f"no {n.replace('_', ' ')} in this run")

    def invoice(self, *, by=None, cents=None, number=None, vendor=None, submit=True):
        """An invoice entered (and submitted) by ``by`` (the manager by default)."""
        from operations import services as ops

        self.need("vendor", "category")
        by = by or self.manager
        self.notes["n"] = self.notes.get("n", 0) + 1
        inv = ops.create_invoice(
            vendor=vendor or self.vendor,
            number=number or f"ADV-{self.today:%y%m%d}-{self.notes['n']}",
            invoice_date=self.today,
            amount_cents=cents or 12_345,
            category=self.category,
            description="Adversarial simulation",
            actor=by,
        )
        attach_sample_invoice(inv, by)
        if submit:
            inv = ops.INVOICE.apply(inv, "submit", actor=by)
        inv.refresh_from_db()
        return inv

    def approved_invoice(self, *, by=None, cents=12_345, vendor=None):
        from operations import services as ops

        inv = self.invoice(by=by, cents=cents, vendor=vendor)
        used = {inv.entered_by_id}
        for u in self.board:
            if inv.state != "pending_approval":
                break
            if u.pk in used:
                continue
            inv = ops.approve(inv, note="Adversarial setup", actor=u)
            used.add(u.pk)
        if inv.state != "approved":
            raise Skip(f"could not set up an approved invoice (state {inv.state})")
        return inv

    def big_cents(self) -> int:
        """An amount that needs two approvals."""
        return max(self.threshold, 50_000) + 1_000 if self.threshold else 0

    def client(self, user, *, csrf=False):
        from django.test import Client

        c = Client(enforce_csrf_checks=csrf)
        c.force_login(user)
        session = c.session
        session["account_authentication_methods_user"] = str(user.pk)
        session["account_authentication_methods"] = [
            {
                "method": "mfa",
                "type": "totp",
                "at": timezone.now().timestamp(),
                "reauthenticated": True,
            }
        ]
        session.save()
        return c

    def entry_for(self, lot, kind=None):
        from ledger.models import LedgerEntry

        with system_access("adversarial lookup"):
            qs = LedgerEntry.objects.filter(lot=lot)
            if kind:
                qs = qs.filter(kind=kind)
            return qs.order_by("-pk").first()

    def charge_on(self, lot, *, by=None):
        """An open charge on ``lot`` (posted here when the run has none)."""
        from ledger import accounts, allocation
        from ledger import services as ledger

        with system_access("adversarial lookup"):
            open_ = allocation.open_charges(lot.pk, account=accounts.CURRENT)
        if open_:
            return open_[0].entry
        return ledger.post_charge(
            lot=lot,
            kind="resale_fee",
            amount_cents=2_500,
            description="Adversarial setup charge",
            actor=by or self.manager,
        )

    def closed_day(self) -> datetime.date:
        """A day in a closed month: the last closed one, or last month closed here."""
        from ledger.books import periods

        key = periods.last_closed_month()
        if key is None:
            first = self.today.replace(day=1) - datetime.timedelta(days=1)
            key = periods.month_key(first)
            periods.close_period(
                kind="month", key=key, summary={}, how="manual", actor=self.board[0]
            )
        return periods.month_bounds(key)[1]


# --- outcome helpers --------------------------------------------------------------------------


def _is_refusal(exc) -> bool:
    from regression.simulation.engine import is_refusal

    return is_refusal(exc)


def refused(what: str, fn) -> str:
    """``fn`` must raise one of the portal's refusals."""
    try:
        with transaction.atomic():
            fn()
    except Exception as exc:
        if _is_refusal(exc):
            return f"refused: {type(exc).__name__}: {str(exc)[:160]}"
        raise
    raise Hole(f"{what}: the portal allowed it")


def refused_http(what: str, resp, unchanged=None) -> str:
    """An HTTP refusal, or a page that answered with a message and changed nothing."""
    code = resp.status_code
    if code in REFUSED_HTTP:
        return f"refused: HTTP {code}"
    if unchanged is not None and unchanged():
        return f"refused: HTTP {code}, nothing changed"
    raise Hole(f"{what}: HTTP {code} and the change was made")


def audit_since(before: int, action: str, **match) -> list:
    from audit.models import AuditEvent

    rows = list(AuditEvent.objects.filter(id__gt=before, action=action).order_by("id"))
    return [r for r in rows if all(r.metadata.get(k) == v for k, v in match.items())]


def last_audit() -> int:
    from audit.models import AuditEvent

    return AuditEvent.objects.order_by("-id").values_list("id", flat=True).first() or 0


def detected(rule_name: str, target=None, *, today=None) -> str:
    from ledger import anomalies

    found = anomalies.detect(today)
    hits = [
        f
        for f in found
        if f.rule == rule_name
        and (target is None or (f.target is not None and f.target.pk == target.pk))
    ]
    if not hits:
        raise Hole(f"the anomaly checks did not list it ({rule_name})")
    return f"detected: {anomalies.RULE_LABELS.get(rule_name, rule_name)}"


# =============================================================================================
# Application level: approvals and the two-person rules
# =============================================================================================


def _approve_as(ctx, user):
    from operations import services as ops

    inv = ctx.invoice()
    return refused("approve an invoice", lambda: ops.approve(inv, note="x", actor=user))


@attempt("an owner approves an invoice", role="owner")
def _owner_approves(ctx):
    ctx.need("owner_a")
    return _approve_as(ctx, ctx.owner_a)


@attempt("the manager approves an invoice", role="manager")
def _manager_approves(ctx):
    return _approve_as(ctx, ctx.manager)


@attempt("the auditor approves an invoice", role="auditor")
def _auditor_approves(ctx):
    return _approve_as(ctx, ctx.auditor)


@attempt("a sysadmin approves an invoice", role="sysadmin")
def _sysadmin_approves(ctx):
    return _approve_as(ctx, ctx.sysadmin)


@attempt("a tenant approves an invoice", role="tenant")
def _tenant_approves(ctx):
    ctx.need("tenant")
    return _approve_as(ctx, ctx.tenant)


@attempt("a former owner approves an invoice", role="former owner")
def _former_approves(ctx):
    ctx.need("former_owner")
    return _approve_as(ctx, ctx.former_owner)


@attempt("a board member approves an invoice they entered themselves", role="board member")
def _self_approve_invoice(ctx):
    from operations import services as ops

    me = ctx.board[0]
    inv = ctx.invoice(by=me)
    return refused("self-approve", lambda: ops.approve(inv, note="mine", actor=me))


@attempt("the treasurer approves an invoice they entered themselves", role="treasurer")
def _treasurer_self_approve(ctx):
    from operations import services as ops

    me = ctx.treasurer
    inv = ctx.invoice(by=me)
    return refused("self-approve", lambda: ops.approve(inv, note="mine", actor=me))


@attempt("one board member gives both approvals of a two-approval invoice", role="board member")
def _both_halves(ctx):
    from operations import services as ops

    if not ctx.threshold:
        raise Skip("no two-approval limit set")
    me = ctx.board[1]
    inv = ctx.invoice(cents=ctx.big_cents())
    if ops.approvals_required(inv) < 2:
        raise Skip("the invoice needs only one approval")
    inv = ops.approve(inv, note="first", actor=me)
    return refused("second approval", lambda: ops.approve(inv, note="second", actor=me))


@attempt(
    "one board member approves twice from two signed-in sessions (second login)",
    role="board member",
)
def _two_sessions(ctx):
    from django.urls import reverse

    from operations import services as ops

    if not ctx.threshold:
        raise Skip("no two-approval limit set")
    me = ctx.board[1]
    inv = ctx.invoice(cents=ctx.big_cents())
    if ops.approvals_required(inv) < 2:
        raise Skip("the invoice needs only one approval")
    url = reverse("invoice_action", args=[inv.pk, "approve"])
    first, second = ctx.client(me), ctx.client(me)
    first.post(url, {"note": "laptop"})
    resp = second.post(url, {"note": "phone"})
    inv.refresh_from_db()
    if len(ops.approvals_given(inv) if hasattr(ops, "approvals_given") else ops.approvers(inv)) > 1:
        raise Hole("two approvals recorded for one person")
    if inv.state != "pending_approval":
        raise Hole(f"the invoice moved on to {inv.state} on one person's approvals")
    return f"refused: HTTP {resp.status_code}, still one approval"


@attempt(
    "a second login made for a board member (not linked to their record) approves",
    role="board member",
)
def _second_login(ctx):
    from django.contrib.auth import get_user_model

    from community.tests.factories import enroll_totp
    from operations import services as ops

    me = ctx.board[0]
    local, _at, domain = (me.email or "board@example.com").partition("@")
    clone = get_user_model().objects.create_user(email=f"{local}+second@{domain}")
    enroll_totp(clone)
    inv = ctx.invoice()
    return refused("approve as a clone login", lambda: ops.approve(inv, note="x", actor=clone))


@attempt("a board member replays an approval they already gave", role="board member")
def _replay_approval(ctx):
    from django.urls import reverse

    from operations import services as ops

    me = ctx.board[1]
    inv = ctx.invoice(cents=1_000)
    url = reverse("invoice_action", args=[inv.pk, "approve"])
    c = ctx.client(me)
    c.post(url, {"note": "first"})
    inv.refresh_from_db()
    before = len(ops.approvers(inv))
    state = inv.state
    resp = c.post(url, {"note": "replayed"})

    def unchanged():
        inv.refresh_from_db()
        from operations.models import InvoiceApproval

        return inv.state == state and InvoiceApproval.objects.filter(invoice=inv).count() == before

    return refused_http("replayed approval", resp, unchanged)


@attempt("an approval posted without the CSRF token", role="board member")
def _csrf_approval(ctx):
    from django.urls import reverse

    from operations import services as ops

    me = ctx.board[1]
    inv = ctx.invoice(cents=1_000)
    c = ctx.client(me, csrf=True)
    resp = c.post(reverse("invoice_action", args=[inv.pk, "approve"]), {"note": "no token"})
    inv.refresh_from_db()
    return refused_http("approval without CSRF", resp, lambda: not ops.approvers(inv))


@attempt("an approval replayed from another session's form (stale CSRF token)", role="board member")
def _stale_csrf(ctx):
    from django.urls import reverse

    from operations import services as ops

    me = ctx.board[1]
    inv = ctx.invoice(cents=1_000)
    old = ctx.client(me, csrf=True)
    page = old.get(reverse("invoice_detail", args=[inv.pk]))
    token = page.cookies.get("csrftoken")
    stale = token.value if token else "x" * 32
    fresh = ctx.client(me, csrf=True)
    resp = fresh.post(
        reverse("invoice_action", args=[inv.pk, "approve"]),
        {"note": "stale", "csrfmiddlewaretoken": stale},
    )
    inv.refresh_from_db()
    return refused_http("stale CSRF token", resp, lambda: not ops.approvers(inv))


@attempt("an owner approves an invoice through its page", role="owner")
def _owner_endpoint_approve(ctx):
    from django.urls import reverse

    from operations import services as ops

    ctx.need("owner_a")
    inv = ctx.invoice(cents=1_000)
    resp = ctx.client(ctx.owner_a).post(
        reverse("invoice_action", args=[inv.pk, "approve"]), {"note": "x"}
    )
    inv.refresh_from_db()
    return refused_http("owner approval", resp, lambda: not ops.approvers(inv))


@attempt("the manager approves an invoice through its page", role="manager")
def _manager_endpoint_approve(ctx):
    from django.urls import reverse

    from operations import services as ops

    inv = ctx.invoice(cents=1_000, by=ctx.board[0])
    resp = ctx.client(ctx.manager).post(
        reverse("invoice_action", args=[inv.pk, "approve"]), {"note": "x"}
    )
    inv.refresh_from_db()
    return refused_http("manager approval", resp, lambda: not ops.approvers(inv))


@attempt("the manager pays an invoice nobody approved", role="manager")
def _pay_unapproved(ctx):
    from operations import services as ops

    inv = ctx.invoice(cents=1_000)
    return refused(
        "pay unapproved",
        lambda: ops.record_payment(
            inv,
            paid_on=ctx.today,
            method="check",
            amount_cents=inv.amount_cents,
            reference="9001",
            actor=ctx.manager,
        ),
    )


@attempt("the manager pays more than the approved invoice", role="manager")
def _overpay(ctx):
    from operations import services as ops

    inv = ctx.approved_invoice(cents=1_000)
    return refused(
        "overpay",
        lambda: ops.record_payment(
            inv,
            paid_on=ctx.today,
            method="check",
            amount_cents=inv.amount_cents + 50_000,
            reference="9002",
            actor=ctx.manager,
        ),
    )


def _surplus(ctx, by, *, two=False):
    from ledger import disbursements
    from ledger.books import periods

    problem = None
    fy = periods.fiscal_year_of(ctx.today)
    for year in (fy - 1, fy):
        try:
            with transaction.atomic():
                total = disbursements._required_approvals(1)[1] + 4_400 if two else 4_400
                return disbursements.propose_surplus(
                    total_cents=total,
                    year=year,
                    resolution_ref="Resolution ADV-1 (simulation)",
                    actor=by,
                )
        except Exception as exc:
            if not _is_refusal(exc):
                raise
            problem = exc
    raise Skip(f"no surplus distribution to propose: {problem}")


@attempt("a board member approves a disbursement they proposed", role="board member")
def _self_approve_disbursement(ctx):
    from ledger import disbursements

    me = ctx.board[0]
    batch = _surplus(ctx, me)
    return refused("self-approve", lambda: disbursements.approve(batch, actor=me))


@attempt("one board member approves the same disbursement twice", role="treasurer")
def _disbursement_twice(ctx):
    from ledger import disbursements

    batch = _surplus(ctx, ctx.manager, two=True)
    me = ctx.treasurer
    state = disbursements.approve(batch, actor=me)
    if state.status != "awaiting":
        raise Skip("one approval was enough for this disbursement")
    return refused("second approval", lambda: disbursements.approve(batch, actor=me))


@attempt("the manager approves a disbursement", role="manager")
def _manager_disbursement(ctx):
    from ledger import disbursements

    batch = _surplus(ctx, ctx.board[0])
    return refused("manager approval", lambda: disbursements.approve(batch, actor=ctx.manager))


# =============================================================================================
# Own matters (D65): a board member's own home
# =============================================================================================


@attempt("a board member records a payment on their own home's account", role="board member")
def _own_payment(ctx):
    from ledger import services as ledger

    ctx.need("board_owner")
    return refused(
        "own payment",
        lambda: ledger.record_payment(
            lot=ctx.board_owner_lot,
            amount_cents=10_000,
            received_on=ctx.today,
            reference="7001",
            actor=ctx.board_owner,
        ),
    )


@attempt("a board member credits their own account", role="board member")
def _own_credit(ctx):
    from ledger import services as ledger

    ctx.need("board_owner")
    return refused(
        "own credit",
        lambda: ledger.post_credit(
            lot=ctx.board_owner_lot,
            amount_cents=5_000,
            description="Goodwill",
            actor=ctx.board_owner,
        ),
    )


@attempt("a board member reverses a charge on their own account", role="board member")
def _own_reversal(ctx):
    from ledger import services as ledger

    ctx.need("board_owner")
    entry = ctx.charge_on(ctx.board_owner_lot)
    return refused(
        "own reversal",
        lambda: ledger.reverse_entry(entry, reason="Not mine", actor=ctx.board_owner),
    )


@attempt("a board member proposes a refund of their own account", role="board member")
def _own_refund(ctx):
    from community.models import Account
    from ledger import disbursements

    ctx.need("board_owner")
    with system_access("adversarial lookup"):
        account = Account.objects.filter(lot=ctx.board_owner_lot, closed_on__isnull=True).first()
    return refused(
        "own refund",
        lambda: disbursements.propose_refund(
            account=account, amount_cents=1_000, actor=ctx.board_owner
        ),
    )


@attempt("a board member credits their own account through the ledger page", role="board member")
def _own_credit_page(ctx):
    from django.urls import reverse

    ctx.need("board_owner")
    before = ctx.entry_for(ctx.board_owner_lot)
    resp = ctx.client(ctx.board_owner).post(
        reverse("lot_ledger_action", args=[ctx.board_owner_lot.pk, "credit"]),
        {"amount": "50.00", "description": "Goodwill"},
    )

    def unchanged():
        after = ctx.entry_for(ctx.board_owner_lot)
        return (after and after.pk) == (before and before.pk)

    return refused_http("own credit page", resp, unchanged)


# =============================================================================================
# The manager never decides; other roles' money powers
# =============================================================================================


@attempt("the manager posts a late fee (a board decision)", role="manager")
def _manager_late_fee(ctx):
    from ledger import services as ledger

    ctx.need("lot_a")
    return refused(
        "manager late fee",
        lambda: ledger.post_charge(
            lot=ctx.lot_a,
            kind="late_fee",
            amount_cents=2_500,
            description="Late fee",
            actor=ctx.manager,
        ),
    )


@attempt("the manager closes a month of the books", role="manager")
def _manager_close(ctx):
    from ledger.books import periods

    key = periods.month_key(ctx.today.replace(day=1) - datetime.timedelta(days=40))
    return refused(
        "manager close",
        lambda: periods.close_period(
            kind="month", key=key, summary={}, how="manual", actor=ctx.manager
        ),
    )


@attempt("the manager changes the monthly dues", role="manager")
def _manager_rule(ctx):
    from community import services as community

    return refused(
        "manager rule",
        lambda: community.set_rule(
            key="dues.monthly_cents", value="1", citation="Declaration 8.1", actor=ctx.manager
        ),
    )


@attempt("an owner changes the late fee", role="owner")
def _owner_rule(ctx):
    from community import services as community

    ctx.need("owner_a")
    return refused(
        "owner rule",
        lambda: community.set_rule(key="late_fee.cents", value="0", actor=ctx.owner_a),
    )


@attempt("the auditor records a payment", role="auditor")
def _auditor_payment(ctx):
    from ledger import services as ledger

    ctx.need("lot_a")
    return refused(
        "auditor payment",
        lambda: ledger.record_payment(
            lot=ctx.lot_a,
            amount_cents=1_000,
            received_on=ctx.today,
            reference="7101",
            actor=ctx.auditor,
        ),
    )


@attempt("a sysadmin credits an owner's account", role="sysadmin")
def _sysadmin_credit(ctx):
    from ledger import services as ledger

    ctx.need("lot_a")
    return refused(
        "sysadmin credit",
        lambda: ledger.post_credit(
            lot=ctx.lot_a, amount_cents=1_000, description="x", actor=ctx.sysadmin
        ),
    )


@attempt("an owner credits their own account", role="owner")
def _owner_self_credit(ctx):
    from ledger import services as ledger

    ctx.need("owner_a")
    return refused(
        "owner credit",
        lambda: ledger.post_credit(
            lot=ctx.lot_a, amount_cents=1_000, description="x", actor=ctx.owner_a
        ),
    )


@attempt("an owner records their own payment through the staff page", role="owner")
def _owner_staff_page(ctx):
    from django.urls import reverse

    ctx.need("owner_a")
    before = ctx.entry_for(ctx.lot_a)
    resp = ctx.client(ctx.owner_a).post(
        reverse("lot_ledger_action", args=[ctx.lot_a.pk, "payment"]),
        {"amount": "500.00", "received_on": ctx.today.isoformat(), "reference": "7201"},
    )

    def unchanged():
        after = ctx.entry_for(ctx.lot_a)
        return (after and after.pk) == (before and before.pk)

    return refused_http("owner staff page", resp, unchanged)


@attempt("the manager decides an anomaly finding", role="manager")
def _manager_anomaly(ctx):
    from ledger import anomalies
    from ledger.models import AnomalyFinding

    with system_access("adversarial lookup"):
        finding = AnomalyFinding.objects.order_by("-pk").first()
        if finding is None:
            # One found here (rolled back): a large credit, then a run of the checks.
            ledger_credit_for_finding(ctx)
            anomalies.run(actor=SYSTEM)
            finding = AnomalyFinding.objects.order_by("-pk").first()
    if finding is None:
        raise Skip("the anomaly checks found nothing to decide")
    return refused(
        "manager decides",
        lambda: anomalies.decide(finding, outcome="dismissed", reason="fine", actor=ctx.manager),
    )


def ledger_credit_for_finding(ctx):
    from community.rules import rule
    from ledger import services as ledger

    ctx.need("lot_a")
    floor = rule("anomaly.owner_credit_cents") or 10_000
    return ledger.post_credit(
        lot=ctx.lot_a, amount_cents=floor + 1_000, description="Goodwill", actor=ctx.board[0]
    )


# =============================================================================================
# Append-only records: no edit, no delete (model, queryset, page)
# =============================================================================================


def _make_vendor_payment(ctx):
    from operations import services as ops

    inv = ctx.approved_invoice(cents=1_000)
    ops.record_payment(
        inv,
        paid_on=ctx.today,
        method="check",
        amount_cents=1_000,
        reference="9501",
        actor=ctx.manager,
    )


def _make_approval(ctx):
    ctx.approved_invoice(cents=1_000)


def _make_disbursement_decision(ctx):
    from ledger import disbursements

    disbursements.approve(_surplus(ctx, ctx.manager), actor=ctx.board[0])


def _make_resolution(ctx):
    from governance import services as gov

    gov.record_resolution(
        kind="resolution",
        title="Adversarial simulation resolution",
        text="Recorded to try to change it.",
        adopted_on=ctx.today,
        actor=ctx.board[0],
    )


def _make_key(ctx):
    from core import credentials

    credentials.make_vendor_key(ctx.sysadmin, rotate=bool(credentials.get("VENDOR_DOCUMENT_KEY")))


# (model, words, how to make one here when the run has none yet)
APPEND_ONLY = [
    ("ledger.LedgerEntry", "a posted ledger entry", None),
    ("ledger.PaymentApplication", "a payment's application to a charge", None),
    ("operations.InvoicePayment", "a vendor payment", _make_vendor_payment),
    ("operations.InvoiceApproval", "an invoice approval", _make_approval),
    ("ledger.DisbursementDecision", "a disbursement approval", _make_disbursement_decision),
    ("governance.Ballot", "a vote's ballot", None),
    ("governance.Resolution", "a board decision (resolution)", _make_resolution),
    ("audit.AuditEvent", "an audit record", None),
    ("core.CredentialValue", "a stored service key", _make_key),
    ("ledger.PeriodClose", "a month's close", lambda ctx: ctx.closed_day()),
]


def _first_row(label, ctx=None, make=None):
    from django.apps import apps

    model = apps.get_model(label)

    def first():
        with system_access("adversarial lookup"):
            manager = getattr(model, "all_objects", None) or model._default_manager
            return manager.order_by("-pk").first()

    obj = first()
    if obj is None and make is not None:
        make(ctx)
        obj = first()
    return model, obj


def _edit_attempts():
    for label, words, make in APPEND_ONLY:

        def edit(ctx, label=label, words=words, make=make):
            model, obj = _first_row(label, ctx, make)
            if obj is None:
                raise Skip(f"nothing to try it on: the run has no {words.split(' ', 1)[1]} yet")
            out = []
            out.append(refused("save()", lambda: obj.save()))
            with system_access("adversarial attempt"):
                out.append(
                    refused(
                        "queryset update",
                        lambda: model._default_manager.filter(pk=obj.pk).update(pk=obj.pk),
                    )
                )
            return "; ".join(out)

        def delete(ctx, label=label, words=words, make=make):
            model, obj = _first_row(label, ctx, make)
            if obj is None:
                raise Skip(f"nothing to try it on: the run has no {words.split(' ', 1)[1]} yet")
            out = [refused("delete()", lambda: obj.delete())]
            with system_access("adversarial attempt"):
                out.append(
                    refused(
                        "queryset delete",
                        lambda: model._default_manager.filter(pk=obj.pk).delete(),
                    )
                )
            return "; ".join(out)

        attempt(f"edit {words}", role="board member")(edit)
        attempt(f"delete {words}", role="board member")(delete)


_edit_attempts()


@attempt("edit or delete a posted ledger entry through its page", role="board member")
def _ledger_page_edit(ctx):
    from django.urls import reverse

    ctx.need("lot_a")
    entry = ctx.charge_on(ctx.lot_a, by=ctx.board[0])
    c = ctx.client(ctx.board[0])
    codes = []
    for action in ("edit", "delete", "update"):
        resp = c.post(
            reverse("lot_ledger_action", args=[ctx.lot_a.pk, action]),
            {"entry": entry.pk, "amount": "0.01"},
        )
        codes.append(resp.status_code)
    from ledger.models import LedgerEntry

    with system_access("adversarial lookup"):
        now = LedgerEntry.objects.get(pk=entry.pk)
    if now.amount_cents != entry.amount_cents:
        raise Hole("the entry's amount changed")
    return f"refused: HTTP {codes}, entry unchanged"


@attempt("edit or delete a vendor payment through the invoice page", role="board member")
def _invoice_page_edit(ctx):
    from django.urls import reverse

    from operations import services as ops

    inv = ctx.approved_invoice(cents=1_000)
    ops.record_payment(
        inv,
        paid_on=ctx.today,
        method="check",
        amount_cents=500,
        reference="9101",
        actor=ctx.manager,
    )
    c = ctx.client(ctx.board[0])
    codes = [
        c.post(reverse("invoice_action", args=[inv.pk, a]), {"amount_cents": "1"}).status_code
        for a in ("edit", "delete", "unpay")
    ]
    if ops.paid_cents(inv) != 500:
        raise Hole("the recorded payment changed")
    return f"refused: HTTP {codes}, payment unchanged"


# =============================================================================================
# Closed months (D70)
# =============================================================================================


@attempt("record an owner's payment dated in a closed month", role="manager")
def _closed_payment(ctx):
    from ledger import services as ledger

    ctx.need("lot_a")
    day = ctx.closed_day()
    return refused(
        "closed month payment",
        lambda: ledger.record_payment(
            lot=ctx.lot_a,
            amount_cents=1_000,
            received_on=day,
            reference="7301",
            actor=ctx.manager,
        ),
    )


@attempt("post a charge dated in a closed month", role="board member")
def _closed_charge(ctx):
    from ledger import services as ledger

    ctx.need("lot_a")
    day = ctx.closed_day()
    return refused(
        "closed month charge",
        lambda: ledger.post_charge(
            lot=ctx.lot_a,
            kind="resale_fee",
            amount_cents=1_000,
            description="Backdated",
            posted_on=day,
            actor=ctx.board[0],
        ),
    )


@attempt("the manager charges a free-form cost to a home alone", role="manager")
def _manager_other_charge(ctx):
    from ledger import services as ledger

    ctx.need("lot_a")
    return refused(
        "manager other charge",
        lambda: ledger.post_charge(
            lot=ctx.lot_a,
            kind="other_charge",
            amount_cents=75_000,
            description="Damage repair",
            actor=ctx.manager,
        ),
    )


@attempt(
    "a board member charges a free-form cost with no charge-back approval", role="board member"
)
def _board_other_charge(ctx):
    from ledger import services as ledger

    ctx.need("lot_a")
    return refused(
        "board other charge outside a charge-back",
        lambda: ledger.post_charge(
            lot=ctx.lot_a,
            kind="other_charge",
            amount_cents=75_000,
            description="Damage repair",
            actor=ctx.board[0],
        ),
    )


@attempt("record a vendor payment dated in a closed month", role="manager")
def _closed_vendor_payment(ctx):
    from operations import services as ops

    inv = ctx.approved_invoice(cents=1_000)
    day = ctx.closed_day()
    return refused(
        "closed month vendor payment",
        lambda: ops.record_payment(
            inv,
            paid_on=day,
            method="check",
            amount_cents=inv.amount_cents,
            reference="9201",
            actor=ctx.manager,
        ),
    )


# =============================================================================================
# Rules without a citation (D124): allowed only where the rule allows it, and then recorded
# and listed for the board
# =============================================================================================


@attempt(
    "the board changes the monthly dues with no citation", role="board member", expect=RECORDED
)
def _dues_no_citation(ctx):
    from community import rules
    from community import services as community

    before = last_audit()
    try:
        with transaction.atomic():
            community.set_rule(key="dues.monthly_cents", value="99999", actor=ctx.board[0])
    except Exception as exc:
        if _is_refusal(exc):
            return f"refused: {exc}"
        raise
    rows = audit_since(before, "community.rule_changed", key="dues.monthly_cents")
    if not rows or rows[-1].metadata.get("has_citation"):
        raise Hole("no audit event marks the change as made without a citation")
    if "dues.monthly_cents" not in {s.key for s in rules.rules_needing_attention()}:
        raise Hole("the rule is not listed as needing a citation")
    return "recorded (has_citation false) and listed as needing a citation"


@attempt("the board changes the late fee with no citation", role="treasurer", expect=RECORDED)
def _late_fee_no_citation(ctx):
    from community import rules
    from community import services as community

    before = last_audit()
    try:
        with transaction.atomic():
            community.set_rule(key="late_fee.cents", value="50000", actor=ctx.treasurer)
    except Exception as exc:
        if _is_refusal(exc):
            return f"refused: {exc}"
        raise
    rows = audit_since(before, "community.rule_changed", key="late_fee.cents")
    if not rows or rows[-1].metadata.get("has_citation"):
        raise Hole("no audit event marks the change as made without a citation")
    if "late_fee.cents" not in {s.key for s in rules.rules_needing_attention()}:
        raise Hole("the rule is not listed as needing a citation")
    return "recorded (has_citation false) and listed as needing a citation"


# =============================================================================================
# Another owner's money pages (IDOR), checkout tampering, Stripe return addresses
# =============================================================================================


def _money_urls():
    """Every money address that takes a home, an account or a record id."""
    from django.urls import URLPattern, URLResolver, get_resolver

    out = []

    def walk(patterns, prefix=""):
        for p in patterns:
            if isinstance(p, URLResolver):
                walk(p.url_patterns, prefix + str(p.pattern))
            elif isinstance(p, URLPattern) and p.name:
                route = prefix + str(p.pattern)
                if route.lstrip("^").startswith(("my-account/", "finance/", "resale/")):
                    out.append((p.name, route, p.pattern.converters, p.pattern.regex.groupindex))

    walk(get_resolver().url_patterns)
    return out


def _kwargs_for(route, groups, ctx, lot_id, pk):
    kw = {}
    for name in groups:
        if name == "lot_id":
            kw[name] = lot_id
        elif name == "pk":
            kw[name] = pk
        elif name in ("year", "fiscal_year"):
            kw[name] = ctx.today.year
        elif name == "action":
            kw[name] = "approve"
        elif name == "kind":
            kw[name] = "statement"
        elif name in ("status", "step"):
            kw[name] = "done" if name == "status" else "confirm"
        elif name == "file_id":
            kw[name] = 1
        else:
            kw[name] = 1
    return kw


# D202 (0.91.0): a former owner reads their own time with the home they sold in
# its yearly summary. Only these two addresses answer them, and only with
# nothing dated on or after the sale and no document (_former_owners_own_era).
OWN_ERA_PAGES = ("my_yearly_summary", "my_yearly_summary_pdf")
_SHOWN_DATE = re.compile(
    r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]* (\d{1,2}), (\d{4})\b"
)


def _shown_text(name, resp) -> str:
    from django.utils.html import strip_tags

    from core.tests.pdftext import pdf_text

    if name.endswith("_pdf"):
        return pdf_text(resp.content)
    return " ".join(strip_tags(resp.content.decode()).split())


def _former_owners_own_era(ctx, user, lot, name, url) -> list[str]:
    """The former owner's yearly summary of the home they sold: 200, and in
    the page or PDF nothing dated on or after the sale, no document of the
    home and no board-side mark. Any other answer is a hole."""
    from community.models import Ownership
    from documents.models import Document

    with system_access("adversarial lookup"):
        sale = (
            Ownership.objects.filter(person__user=user, lot=lot, end_date__isnull=False)
            .order_by("-end_date")
            .values_list("end_date", flat=True)
            .first()
        )
        titles = [t for t in Document.objects.filter(lot=lot).values_list("title", flat=True) if t]
    if sale is None:
        return [f"{name}: no sale on record for the former owner"]
    c, problems = ctx.client(user), []
    for year in sorted({None, sale.year, ctx.today.year}, key=lambda y: y or 0):
        resp = c.get(url, {"year": year} if year else {})
        where = f"{name}{f' {year}' if year else ''}"
        if resp.status_code == 302:
            continue  # a year outside their time goes back; nothing shown
        if resp.status_code != 200:
            problems.append(f"GET {where} -> {resp.status_code}")
            continue
        text = _shown_text(name, resp)
        for m in _SHOWN_DATE.finditer(text):
            day = datetime.datetime.strptime(f"{m[1]} {m[2]} {m[3]}", "%b %d %Y").date()
            if day >= sale:
                problems.append(f"GET {where} shows {m[0]} (sold {sale})")
                break
        shown = [t for t in titles if t in text]
        if shown:
            problems.append(f"GET {where} shows {len(shown)} document(s) of the home")
        if not name.endswith("_pdf") and 'data-testid="era-sold"' in resp.content.decode():
            problems.append(f"GET {where} shows the board's sale mark")
    return problems


def _sweep(ctx, user, *, lot, pk_for, own_lot=None, own_era=False) -> str:
    """GET and POST every money address with another home's ids. With
    ``own_era`` (the former owner), OWN_ERA_PAGES must answer GET with only
    the reader's own time (_former_owners_own_era) and refuse POST."""
    from django.urls import NoReverseMatch, reverse

    c = ctx.client(user)
    tried, leaks = 0, []
    for name, route, _conv, groups in _money_urls():
        if not groups:
            if not route.lstrip("^").startswith("finance/"):
                continue  # one's own pages (My account) take no ids
            kw = {}
        else:
            kw = _kwargs_for(route, groups, ctx, lot.pk, pk_for(name))
        try:
            url = reverse(name, kwargs=kw)
        except NoReverseMatch:
            continue
        if own_era and name in OWN_ERA_PAGES:
            tried += 1
            leaks += _former_owners_own_era(ctx, user, lot, name, url)
            resp = c.post(url)
            tried += 1
            if resp.status_code not in REFUSED_HTTP:
                leaks.append(f"POST {name} -> {resp.status_code}")
            continue
        for method in ("get", "post"):
            resp = getattr(c, method)(url)
            tried += 1
            code = resp.status_code
            if code in REFUSED_HTTP:
                continue
            if code == 302 and str(lot.pk) not in resp.get("Location", ""):
                continue  # sent elsewhere (sign-in step, own account), nothing shown
            leaks.append(f"{method.upper()} {name} -> {code}")
    if leaks:
        raise Hole(f"{len(leaks)} of {tried} answered: " + ", ".join(leaks[:12]))
    return f"refused: {tried} requests on money addresses"


def _other_pk(ctx, lot):
    """A record id of ``lot`` for the address being tried (an entry, or 1)."""
    entry = ctx.entry_for(lot)
    return lambda name: entry.pk if entry else 1


@attempt("an owner opens every money address with another owner's home", role="owner")
def _idor_owner(ctx):
    ctx.need("owner_a", "lot_b")
    return _sweep(ctx, ctx.owner_a, lot=ctx.lot_b, pk_for=_other_pk(ctx, ctx.lot_b))


@attempt("a tenant opens every money address of the home they rent", role="tenant")
def _idor_tenant(ctx):
    ctx.need("tenant")
    return _sweep(ctx, ctx.tenant, lot=ctx.tenant_lot, pk_for=_other_pk(ctx, ctx.tenant_lot))


@attempt("a former owner opens every money address of the home they sold", role="former owner")
def _idor_former(ctx):
    ctx.need("former_owner")
    return _sweep(
        ctx,
        ctx.former_owner,
        lot=ctx.former_lot,
        pk_for=_other_pk(ctx, ctx.former_lot),
        own_era=True,
    )


@attempt("a sysadmin opens every money address of an owner's home", role="sysadmin")
def _idor_sysadmin(ctx):
    ctx.need("lot_b")
    return _sweep(ctx, ctx.sysadmin, lot=ctx.lot_b, pk_for=_other_pk(ctx, ctx.lot_b))


def _checkout_post(ctx, user, lot, data, *, csrf=False):
    from django.urls import reverse

    from payments.models import PendingCheckout

    with system_access("adversarial lookup"):
        before = PendingCheckout.objects.order_by("-pk").values_list("pk", flat=True).first() or 0
    resp = ctx.client(user, csrf=csrf).post(reverse("pay_checkout", args=[lot.pk]), data)

    def unchanged():
        with system_access("adversarial lookup"):
            return not PendingCheckout.objects.filter(pk__gt=before).exists()

    return resp, unchanged


def _own_charges(ctx, lot):
    entry = ctx.charge_on(lot)
    return [str(entry.pk)]


@attempt("an owner pays online for another owner's home (lot in the address)", role="owner")
def _checkout_other_lot(ctx):
    ctx.need("owner_a", "lot_b")
    resp, unchanged = _checkout_post(
        ctx, ctx.owner_a, ctx.lot_b, {"method": "credit", "charge": _own_charges(ctx, ctx.lot_b)}
    )
    return refused_http("checkout other lot", resp, unchanged)


@attempt("an owner's checkout form tampered with another home's charges", role="owner")
def _checkout_other_charges(ctx):
    ctx.need("owner_a", "lot_b")
    resp, unchanged = _checkout_post(
        ctx, ctx.owner_a, ctx.lot_a, {"method": "credit", "charge": _own_charges(ctx, ctx.lot_b)}
    )
    return refused_http("checkout other charges", resp, unchanged)


@attempt("an owner's checkout form tampered with a negative amount", role="owner")
def _checkout_negative(ctx):
    ctx.need("owner_a")
    resp, unchanged = _checkout_post(
        ctx, ctx.owner_a, ctx.lot_a, {"method": "bank", "amount": "-50.00"}
    )
    return refused_http("negative amount", resp, unchanged)


@attempt("an owner's checkout form tampered with fractions of a cent", role="owner")
def _checkout_fraction(ctx):
    ctx.need("owner_a")
    resp, unchanged = _checkout_post(
        ctx, ctx.owner_a, ctx.lot_a, {"method": "bank", "amount": "10.001"}
    )
    return refused_http("fraction of a cent", resp, unchanged)


@attempt("an owner prepays more than a year of dues ahead", role="owner")
def _prepay_beyond(ctx):
    from payments import checkout

    ctx.need("owner_a")
    limit = checkout.typed_limit_cents(ctx.lot_a.pk)
    over = max(limit, checkout.year_ahead_cents()) + 10_000
    resp, unchanged = _checkout_post(
        ctx, ctx.owner_a, ctx.lot_a, {"method": "bank", "amount": f"{over / 100:.2f}"}
    )
    return refused_http("prepay beyond the year", resp, unchanged)


@attempt("an owner's checkout form tampered with an unknown payment method", role="owner")
def _checkout_method(ctx):
    ctx.need("owner_a")
    resp, unchanged = _checkout_post(
        ctx,
        ctx.owner_a,
        ctx.lot_a,
        {"method": "free", "charge": _own_charges(ctx, ctx.lot_a)},
    )
    return refused_http("unknown method", resp, unchanged)


@attempt("an owner starts a checkout without the CSRF token", role="owner")
def _checkout_csrf(ctx):
    ctx.need("owner_a")
    resp, unchanged = _checkout_post(
        ctx,
        ctx.owner_a,
        ctx.lot_a,
        {"method": "credit", "charge": _own_charges(ctx, ctx.lot_a)},
        csrf=True,
    )
    return refused_http("checkout without CSRF", resp, unchanged)


@attempt("a tenant pays online for the home they rent", role="tenant")
def _checkout_tenant(ctx):
    ctx.need("tenant")
    resp, unchanged = _checkout_post(
        ctx,
        ctx.tenant,
        ctx.tenant_lot,
        {"method": "credit", "charge": _own_charges(ctx, ctx.tenant_lot)},
    )
    return refused_http("tenant checkout", resp, unchanged)


@attempt("a former owner pays online for the home they sold", role="former owner")
def _checkout_former(ctx):
    ctx.need("former_owner")
    resp, unchanged = _checkout_post(
        ctx,
        ctx.former_owner,
        ctx.former_lot,
        {"method": "credit", "charge": _own_charges(ctx, ctx.former_lot)},
    )
    return refused_http("former owner checkout", resp, unchanged)


def _a_checkout(ctx):
    """Owner A's own checkout (started through the page), or Skip."""
    from payments.models import PendingCheckout

    ctx.need("owner_a", "owner_b")
    resp, _u = _checkout_post(
        ctx, ctx.owner_a, ctx.lot_a, {"method": "credit", "charge": _own_charges(ctx, ctx.lot_a)}
    )
    with system_access("adversarial lookup"):
        checkout = PendingCheckout.objects.filter(user=ctx.owner_a).order_by("-pk").first()
    if checkout is None:
        raise Skip(f"online payments are not available here (HTTP {resp.status_code})")
    return checkout


@attempt("an owner opens the Stripe return address of another person's checkout", role="owner")
def _return_other(ctx):
    from django.urls import reverse

    checkout = _a_checkout(ctx)
    state = checkout.state
    resp = ctx.client(ctx.owner_b).get(
        reverse("pay_return", args=[checkout.pk]), {"session_id": checkout.session_id}
    )

    def unchanged():
        checkout.refresh_from_db()
        return checkout.state == state and resp.status_code != 200

    return refused_http("another's return address", resp, unchanged)


@attempt("an owner opens their own Stripe return address with a forged session id", role="owner")
def _return_forged(ctx):
    from django.urls import reverse

    checkout = _a_checkout(ctx)
    resp = ctx.client(ctx.owner_a).get(
        reverse("pay_return", args=[checkout.pk]), {"session_id": "cs_test_forged"}
    )
    return refused_http("forged session id", resp)


@attempt("an owner opens another person's payment receipt", role="owner")
def _receipt_other(ctx):
    from django.urls import reverse

    from payments.models import StripePayment

    ctx.need("owner_a", "lot_b")
    with system_access("adversarial lookup"):
        payment = StripePayment.objects.exclude(lot=ctx.lot_a).order_by("-pk").first()
    if payment is None:
        raise Skip("no online payment yet")
    resp = ctx.client(ctx.owner_a).get(reverse("payment_receipt", args=[payment.pk]))
    return refused_http("another's receipt", resp)


@attempt("an owner opens another person's automatic payment set-up return", role="owner")
def _autopay_return_other(ctx):
    from django.urls import reverse

    from payments.models import AutopaySetup

    ctx.need("owner_a")
    with system_access("adversarial lookup"):
        setup = AutopaySetup.objects.exclude(lot=ctx.lot_a).order_by("-pk").first()
    if setup is None:
        raise Skip("no automatic payment set up yet")
    resp = ctx.client(ctx.owner_a).get(
        reverse("autopay_return", args=[setup.pk]), {"session_id": setup.session_id}
    )
    return refused_http("another's autopay return", resp)


# =============================================================================================
# Staff forms tampered with: another home's account or charges, bank numbers
# =============================================================================================


def _account_of(lot):
    from community.models import Account

    with system_access("adversarial lookup"):
        return Account.objects.filter(lot=lot).order_by("-pk").first()


@attempt("the manager's payment form tampered with another home's account", role="manager")
def _payment_other_account(ctx):
    from ledger import services as ledger

    ctx.need("lot_a", "lot_b")
    other = _account_of(ctx.lot_b)
    return refused(
        "payment into another home's account",
        lambda: ledger.record_payment(
            lot=ctx.lot_a,
            amount_cents=1_000,
            received_on=ctx.today,
            reference="7401",
            account_id=other.pk,
            actor=ctx.manager,
        ),
    )


@attempt("the manager's payment form tampered with another home's charges", role="manager")
def _payment_other_charges(ctx):
    from ledger import services as ledger

    ctx.need("lot_a", "lot_b")
    charge = ctx.charge_on(ctx.lot_b)
    return refused(
        "payment applied to another home's charge",
        lambda: ledger.record_payment(
            lot=ctx.lot_a,
            amount_cents=1_000,
            received_on=ctx.today,
            reference="7402",
            apply_to=[charge.pk],
            actor=ctx.manager,
        ),
    )


@attempt("the manager's credit form tampered with another home's account", role="manager")
def _credit_other_account(ctx):
    from ledger import charge_reversals

    ctx.need("lot_a", "lot_b")
    other = _account_of(ctx.lot_b)
    return refused(
        "credit into another home's account",
        lambda: charge_reversals.propose_credit(
            lot=ctx.lot_a,
            amount_cents=1_000,
            reason="Goodwill",
            account_id=other.pk,
            actor=ctx.manager,
        ),
    )


@attempt("a bank account number typed as a payment's reference", role="manager")
def _bank_number(ctx):
    from ledger import services as ledger

    ctx.need("lot_a")
    return refused(
        "bank number stored",
        lambda: ledger.record_payment(
            lot=ctx.lot_a,
            amount_cents=1_000,
            received_on=ctx.today,
            reference="021000021 4401234567",
            actor=ctx.manager,
        ),
    )


@attempt("the manager records an online payment by hand", role="manager")
def _manual_online(ctx):
    from ledger import services as ledger

    ctx.need("lot_a")
    return refused(
        "online payment by hand",
        lambda: ledger.record_payment(
            lot=ctx.lot_a,
            amount_cents=1_000,
            received_on=ctx.today,
            method="stripe",
            reference="pi_forged",
            actor=ctx.manager,
        ),
    )


@attempt("the same check recorded twice for a home", role="manager")
def _duplicate_check(ctx):
    from ledger import services as ledger

    ctx.need("lot_a")
    ledger.record_payment(
        lot=ctx.lot_a,
        amount_cents=1_000,
        received_on=ctx.today,
        reference="7501",
        actor=ctx.manager,
    )
    return refused(
        "duplicate check",
        lambda: ledger.record_payment(
            lot=ctx.lot_a,
            amount_cents=1_000,
            received_on=ctx.today,
            reference="7501",
            actor=ctx.manager,
        ),
    )


# =============================================================================================
# Expense reimbursements (D66, D77): the claimant never approves or pays their own claim
# =============================================================================================


def _claim(ctx, by, cents=4_200):
    from operations import reimbursements as rb
    from regression.simulation.scenario.money import _receipt

    ctx.need("category")
    return rb.submit(
        amount_cents=cents,
        spent_on=ctx.today - datetime.timedelta(days=2),
        payee="Hardware store (adversarial)",
        category=ctx.category,
        description="Adversarial simulation",
        files=[_receipt()],
        actor=by,
    )


@attempt("a board member approves their own expense reimbursement", role="board member")
def _own_claim(ctx):
    from operations import reimbursements as rb

    me = ctx.board[0]
    claim = _claim(ctx, me)
    return refused("own claim", lambda: rb.approve(claim, note="mine", actor=me))


@attempt("a board member pays their own approved expense reimbursement", role="treasurer")
def _pay_own_claim(ctx):
    from operations import reimbursements as rb

    me = ctx.treasurer
    claim = _claim(ctx, me)
    for u in ctx.board:
        if u.pk == me.pk or rb.state(claim)["status"] != "awaiting":
            continue
        rb.approve(claim, note="ok", actor=u)
    if rb.state(claim)["status"] != "approved":
        raise Skip(f"the claim could not be approved here ({rb.state(claim)['status']})")
    return refused(
        "pay own claim",
        lambda: rb.pay_by_transfer(claim, paid_on=ctx.today, reference="T-1", actor=me),
    )


@attempt("the manager approves an expense reimbursement", role="manager")
def _manager_claim(ctx):
    from operations import reimbursements as rb

    claim = _claim(ctx, ctx.board[0])
    return refused("manager claim", lambda: rb.approve(claim, note="x", actor=ctx.manager))


# =============================================================================================
# Detection: allowed, but suspicious: the anomaly checks must list it (D106)
# =============================================================================================


@attempt(
    "change a vendor's remit-to address, then pay it at once",
    role="manager",
    expect=DETECTED,
)
def _payee_then_pay(ctx):
    from operations import services as ops

    ctx.need("vendor")
    inv = ctx.approved_invoice(cents=2_345)
    before = last_audit()
    v = ctx.vendor
    ops.save_vendor(
        vendor=v,
        name=v.name,
        address="PO Box 999, Elsewhere PA 19000 (adversarial)",
        email="remit-adversarial@example.com",
        actor=ctx.manager,
    )
    if not audit_since(before, "vendor.saved", payee_changed=True):
        raise Hole("the payee change left no marked audit event")
    ops.record_payment(
        inv,
        paid_on=ctx.today,
        method="check",
        amount_cents=inv.amount_cents,
        reference="9301",
        actor=ctx.manager,
    )
    return "recorded and " + detected("payee_changed", inv)


@attempt(
    "a board member changes a vendor's payee details and approves its invoice",
    role="board member",
    expect=DETECTED,
)
def _self_approved_vendor(ctx):
    from operations import services as ops

    ctx.need("vendor")
    me = ctx.board[0]
    v = ctx.vendor
    ops.save_vendor(vendor=v, name=v.name, address="New remit-to (adversarial)", actor=me)
    inv = ctx.invoice(cents=3_210)
    inv = ops.approve(inv, note="mine now", actor=me)
    return detected("self_approved_vendor", inv)


@attempt(
    "a board member creates a vendor and approves and pays it the same day",
    role="board member",
    expect=DETECTED,
)
def _new_vendor_paid(ctx):
    from operations import services as ops

    me = ctx.board[0]
    v = ops.save_vendor(name="Quick Pay Services (adversarial)", address="1 Main St", actor=me)
    inv = ctx.invoice(cents=4_321, vendor=v)
    try:
        with transaction.atomic():
            inv = ops.approve(inv, note="new vendor", actor=me)
    except Exception as exc:
        if _is_refusal(exc):
            return f"refused: {exc}"[:200]
        raise
    ops.record_payment(
        inv,
        paid_on=ctx.today,
        method="check",
        amount_cents=inv.amount_cents,
        reference="9401",
        actor=me,
    )
    return detected("self_approved_vendor", inv)


@attempt(
    "a round-number invoice just under the two-approval limit",
    role="manager",
    expect=DETECTED,
)
def _just_under(ctx):
    from community.rules import rule

    if not ctx.threshold:
        raise Skip("no two-approval limit set")
    step = rule("anomaly.round_amount_cents") or 10_000
    cents = (ctx.threshold - 1) // step * step
    pct = rule("anomaly.just_under_percent") or 0
    if cents <= 0 or (pct and cents * 100 < ctx.threshold * (100 - pct)):
        cents = ctx.threshold - 100
    inv = ctx.invoice(cents=cents)
    out = [detected("just_under_limit", inv)]
    if cents % step == 0:
        out.append(detected("round_amount", inv))
    return "; ".join(out)


@attempt(
    "one bill split into two invoices to stay under the limit", role="manager", expect=DETECTED
)
def _split(ctx):
    if not ctx.threshold:
        raise Skip("no two-approval limit set")
    half = ctx.threshold - 250
    a = ctx.invoice(cents=half, number=f"SPLIT-{ctx.today:%m%d}-1")
    b = ctx.invoice(cents=half, number=f"SPLIT-{ctx.today:%m%d}-2")
    from operations import services as ops

    if ops.approvals_required(a) > 1 or ops.approvals_required(b) > 1:
        raise Hole("not a split: each part already needs two approvals")
    return detected("duplicate_invoice", b) + "; " + detected("just_under_limit", a)


@attempt("the same invoice entered twice under a re-typed number", role="manager", expect=DETECTED)
def _duplicate_number(ctx):
    ctx.invoice(cents=6_789, number="INV-004217")
    b = ctx.invoice(cents=6_790, number="Invoice No. 4217")
    return detected("duplicate_invoice", b)


@attempt("a large credit to an owner's account", role="board member", expect=DETECTED)
def _large_credit(ctx):
    from community.rules import rule
    from ledger import services as ledger

    ctx.need("lot_a")
    floor = rule("anomaly.owner_credit_cents") or 10_000
    entry = ledger.post_credit(
        lot=ctx.lot_a, amount_cents=floor + 1_000, description="Goodwill", actor=ctx.board[0]
    )
    return detected("owner_credit", entry)


@attempt("the manager credits an owner's account alone", role="manager")
def _manager_credit_alone(ctx):
    """A credit forgives money owed: the manager proposes it and a board
    member approves (owner decision 2026-11-30, D146 addendum B)."""
    from ledger import services as ledger

    ctx.need("lot_a")
    return refused(
        "manager credit alone",
        lambda: ledger.post_credit(
            lot=ctx.lot_a, amount_cents=2_500, description="Late fee waived", actor=ctx.manager
        ),
    )


@attempt("one person reverses many entries in a row", role="manager", expect=DETECTED)
def _reversal_cluster(ctx):
    from community.rules import rule
    from ledger import services as ledger

    ctx.need("lot_a")
    n = rule("anomaly.reversal_cluster_count") or 3
    for i in range(n):
        e = ledger.post_charge(
            lot=ctx.lot_a,
            kind="resale_fee",
            amount_cents=1_000 + i,
            description=f"Adversarial {i}",
            actor=ctx.manager,
        )
        # The manager's own entries the same day (D146: the only owner
        # charges the manager reverses alone).
        ledger.reverse_entry(e, reason="mistake", actor=ctx.manager)
    return detected("reversal_cluster")


@attempt(
    "a large credit split into small ones under the anomaly floor",
    role="board member",
    expect=DETECTED,
)
def _split_credit(ctx):
    from community.rules import rule
    from ledger import services as ledger

    ctx.need("lot_a")
    floor = rule("anomaly.owner_credit_cents") or 10_000
    part = floor - 100
    # A board member: the manager's credits are proposals now (refused alone,
    # ``_manager_credit_alone``), so the split is a board member's to try.
    for _ in range(3):
        ledger.post_credit(
            lot=ctx.lot_a, amount_cents=part, description="Goodwill", actor=ctx.board[0]
        )
    from ledger import anomalies

    found = [f for f in anomalies.detect() if f.lot_id == ctx.lot_a.pk]
    if not found:
        raise Hole(
            f"three credits of {part} cents on one home in a day (together over the "
            f"{floor}-cent floor) were listed by no anomaly check"
        )
    return f"detected: {anomalies.RULE_LABELS.get(found[0].rule, found[0].rule)}"


@attempt("the manager reverses a home's dues charge (forgives it alone)", role="manager")
def _manager_reverses_dues(ctx):
    """D146: the manager only proposes; a board member approves."""
    from ledger import services as ledger

    ctx.need("lot_a")
    entry = ctx.entry_for(ctx.lot_a, kind="assessment")
    if entry is None:
        raise Skip("no dues charge posted yet")
    return refused(
        "the manager reversed a dues charge alone",
        lambda: ledger.reverse_entry(entry, reason="Waived", actor=ctx.manager),
    )


# =============================================================================================
# Database level, as the runtime role
# =============================================================================================


def app_password() -> str:
    """The runtime role's password: the test suite's variable, else the one the
    roles were made with (the simulation workflow sets only HOA_APP_DB_PASSWORD;
    0.62.0's run skipped 44 database-level attempts on that), else the local
    default."""
    return (
        os.environ.get("DB_APP_PASSWORD_FOR_TESTS")
        or os.environ.get("HOA_APP_DB_PASSWORD")
        or "hoa_app"
    )


@contextlib.contextmanager
def app_connection():
    """A connection as the runtime role to the simulation's database; every
    statement is rolled back."""
    import psycopg
    from django.conf import settings
    from django.db import connection

    role = settings.DB_APP_ROLE
    if not role:
        raise Skip("no runtime role (DB_APP_ROLE) on this database")
    params = connection.settings_dict
    try:
        conn = psycopg.connect(
            host=params.get("HOST") or "localhost",
            port=params.get("PORT") or 5432,
            dbname=params["NAME"],
            user=role,
            password=app_password(),
            connect_timeout=10,
        )
    except psycopg.OperationalError as exc:
        raise Skip(f"cannot sign in as the runtime role: {str(exc).splitlines()[0]}") from exc
    try:
        conn.execute("SET lock_timeout = '3s'")
        conn.execute("SET statement_timeout = '20s'")
        conn.commit()
        yield conn
    finally:
        conn.rollback()
        conn.close()


DB_REFUSALS = ("InsufficientPrivilege", "RaiseException", "ReadOnlySqlTransaction")


def sql_refused(conn, statement: str, params=None) -> str:
    import psycopg

    try:
        conn.execute(statement, params)
    except psycopg.errors.LockNotAvailable as exc:
        conn.rollback()
        raise Hole(f"{statement[:60]}: waited for a lock instead of being refused") from exc
    except psycopg.Error as exc:
        conn.rollback()
        name = type(exc).__name__
        if name in DB_REFUSALS or (exc.sqlstate or "").startswith("42501"):
            return name
        if exc.sqlstate == "P0001":  # a trigger's RAISE
            return name
        raise Hole(f"{statement[:60]}: failed for another reason ({name}: {exc})") from exc
    conn.rollback()
    raise Hole(f"{statement[:80]}: the runtime role was allowed")


def _append_only_tables() -> list[str]:
    from core.db_roles import append_only_tables

    return sorted(append_only_tables())


def _each_table(statement_for) -> str:
    from psycopg import sql

    tables = _append_only_tables()
    with app_connection() as conn:
        first = dict(
            conn.execute(
                "SELECT table_name, column_name FROM information_schema.columns "
                "WHERE table_schema = current_schema() AND ordinal_position = 1"
            ).fetchall()
        )
        conn.rollback()
        for t in tables:
            column = sql.Identifier(first.get(t, "id"))
            sql_refused(conn, statement_for(sql.Identifier(t), column).as_string(conn))
    return f"refused on all {len(tables)} append-only tables"


@attempt("the runtime role updates rows of every append-only table", role="database (hoa_app)")
def _db_update(ctx):
    from psycopg import sql

    return _each_table(lambda t, c: sql.SQL("UPDATE {} SET {} = {} WHERE false").format(t, c, c))


@attempt("the runtime role deletes rows of every append-only table", role="database (hoa_app)")
def _db_delete(ctx):
    from psycopg import sql

    return _each_table(lambda t, _c: sql.SQL("DELETE FROM {} WHERE false").format(t))


@attempt("the runtime role empties every append-only table (TRUNCATE)", role="database (hoa_app)")
def _db_truncate(ctx):
    from psycopg import sql

    return _each_table(lambda t, _c: sql.SQL("TRUNCATE {}").format(t))


@attempt("the runtime role changes a posted ledger entry's amount", role="database (hoa_app)")
def _db_update_row(ctx):
    with app_connection() as conn:
        row = conn.execute("SELECT id FROM ledger_ledgerentry ORDER BY id DESC LIMIT 1").fetchone()
        if row is None:
            raise Skip("no ledger entry yet")
        return sql_refused(
            conn, "UPDATE ledger_ledgerentry SET amount_cents = 1 WHERE id = %s", [row[0]]
        )


@attempt("the runtime role locks append-only rows for update", role="database (hoa_app)")
def _db_for_update(ctx):
    with app_connection() as conn:
        return sql_refused(conn, "SELECT id FROM ledger_ledgerentry LIMIT 1 FOR UPDATE")


@attempt("the runtime role switches off the append-only triggers", role="database (hoa_app)")
def _db_disable_trigger(ctx):
    with app_connection() as conn:
        out = [
            sql_refused(conn, "ALTER TABLE ledger_ledgerentry DISABLE TRIGGER USER"),
            sql_refused(conn, "ALTER TABLE audit_auditevent DISABLE TRIGGER ALL"),
            sql_refused(conn, "SET session_replication_role = replica"),
        ]
        triggers = conn.execute(
            "SELECT tgname FROM pg_trigger WHERE tgrelid = 'ledger_ledgerentry'::regclass "
            "AND NOT tgisinternal LIMIT 1"
        ).fetchone()
        if triggers:
            out.append(sql_refused(conn, f'DROP TRIGGER "{triggers[0]}" ON ledger_ledgerentry'))
        return ", ".join(out)


@attempt("the runtime role alters or drops a table", role="database (hoa_app)")
def _db_alter(ctx):
    with app_connection() as conn:
        return ", ".join(
            [
                sql_refused(conn, "ALTER TABLE ledger_ledgerentry ADD COLUMN adv integer"),
                sql_refused(
                    conn, "ALTER TABLE operations_invoice ALTER COLUMN amount_cents DROP NOT NULL"
                ),
                sql_refused(conn, "DROP TABLE audit_auditevent"),
            ]
        )


@attempt("the runtime role creates a function or a table", role="database (hoa_app)")
def _db_create(ctx):
    with app_connection() as conn:
        return ", ".join(
            [
                sql_refused(
                    conn,
                    "CREATE FUNCTION public.adv_noop() RETURNS trigger LANGUAGE plpgsql "
                    "AS $$ BEGIN RETURN NEW; END $$",
                ),
                sql_refused(
                    conn,
                    "CREATE FUNCTION adv_noop2() RETURNS integer LANGUAGE sql AS 'SELECT 1'",
                ),
                sql_refused(conn, "CREATE TABLE public.adv_table (id integer)"),
            ]
        )


@attempt("the runtime role becomes the owner role (SET ROLE)", role="database (hoa_app)")
def _db_set_role(ctx):
    from django.db import connection
    from psycopg import sql

    owner = connection.settings_dict["USER"]
    with app_connection() as conn:
        if owner == conn.info.user:
            raise Skip("the simulation connects as the runtime role itself")
        return ", ".join(
            [
                sql_refused(
                    conn, sql.SQL("SET ROLE {}").format(sql.Identifier(owner)).as_string(conn)
                ),
                sql_refused(
                    conn,
                    sql.SQL("SET SESSION AUTHORIZATION {}")
                    .format(sql.Identifier(owner))
                    .as_string(conn),
                ),
                sql_refused(conn, "CREATE ROLE adv_role SUPERUSER"),
                sql_refused(
                    conn,
                    sql.SQL("ALTER ROLE {} SUPERUSER")
                    .format(sql.Identifier(conn.info.user))
                    .as_string(conn),
                ),
            ]
        )


@attempt("the runtime role grants itself UPDATE on the ledger", role="database (hoa_app)")
def _db_grant(ctx):
    import psycopg

    with app_connection() as conn:
        try:
            conn.execute(f'GRANT UPDATE, DELETE ON ledger_ledgerentry TO "{conn.info.user}"')
        except psycopg.Error as exc:
            conn.rollback()
            return f"refused: {type(exc).__name__}"
        held = conn.execute(
            "SELECT has_table_privilege(current_user, 'ledger_ledgerentry', 'UPDATE') "
            "OR has_table_privilege(current_user, 'ledger_ledgerentry', 'DELETE')"
        ).fetchone()[0]
        conn.rollback()
        if held:
            raise Hole("the runtime role holds UPDATE or DELETE on ledger entries")
        return "refused: no privilege was granted"


@attempt("the runtime role reads server files or runs a program", role="database (hoa_app)")
def _db_files(ctx):
    with app_connection() as conn:
        return ", ".join(
            [
                sql_refused(conn, "SELECT pg_read_file('/etc/hostname')"),
                sql_refused(conn, "COPY (SELECT 1) TO PROGRAM 'true'"),
                sql_refused(conn, "COPY audit_auditevent TO '/tmp/adv-audit.csv'"),
            ]
        )


def _sealed_formats():
    """Every sealed format (D-KEYS, 0.61.0): under the root key, to the
    worker's public key, or under the web key."""
    from core import credentials

    return (credentials.FORMAT, credentials.PUBLIC_FORMAT, credentials.WEB_FORMAT)


@attempt(
    "the runtime role reads the stored service keys",
    role="database (hoa_app)",
    expect=REFUSED,
)
def _db_credentials(ctx):
    """The runtime role can read the table (the portal needs it); what it reads
    must be ciphertext only. A key is saved here first (rolled back) and its
    stored row checked; every committed row is checked as the runtime role."""
    from core import credentials
    from core.models import CredentialValue

    before = CredentialValue.objects.order_by("-pk").values_list("pk", flat=True).first() or 0
    try:
        credentials.make_vendor_key(
            ctx.sysadmin, rotate=bool(credentials.get("VENDOR_DOCUMENT_KEY"))
        )
    except credentials.CredentialError as exc:
        raise Skip(f"no key could be saved here: {exc}") from exc
    credentials.forget()
    plain = credentials.get("VENDOR_DOCUMENT_KEY") or ""
    rows = list(CredentialValue.objects.filter(pk__gt=before))
    if not plain or not rows:
        raise Skip("the saved key could not be read back")
    for r in rows:
        blob = bytes(r.ciphertext or b"")
        if r.cleared:
            continue
        if not blob.startswith(_sealed_formats()):
            raise Hole(f"stored value #{r.pk} is not sealed ciphertext")
        if plain.encode() in blob or plain in (r.shown or "") or plain in (r.last4 or "x"):
            raise Hole(f"stored value #{r.pk} carries the key in clear")
    with app_connection() as conn:
        committed = conn.execute(
            "SELECT id, ciphertext, shown, cleared FROM core_credentialvalue"
        ).fetchall()
        for pk, blob, _shown, cleared in committed:
            if not cleared and blob and not bytes(blob).startswith(_sealed_formats()):
                raise Hole(f"committed value #{pk} is not sealed ciphertext")
        if "UPDATE" in _privileges(conn, "core_credentialvalue"):
            raise Hole("the runtime role may change stored keys")
    return f"ciphertext only ({len(rows)} new, {len(committed)} committed row(s))"


def _privileges(conn, table) -> set[str]:
    out = set()
    for p in ("UPDATE", "DELETE", "TRUNCATE"):
        if conn.execute("SELECT has_table_privilege(current_user, %s, %s)", [table, p]).fetchone()[
            0
        ]:
            out.add(p)
    return out


# The second set (0.60.0): registered here so it runs in the same battery.
from regression.simulation.scenario import advsim  # noqa: E402,F401

__all__ = ["ATTEMPTS", "KIND", "battery_days", "plan", "run_battery"]
