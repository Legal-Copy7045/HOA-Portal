"""Outside services paid in advance: their top-ups on the bank statement (D-SERVICE-TOPUPS,
owner 2026-12-24).

The board says once how each service is paid (``choose``):

* **Topped up in advance**: the money that leaves the bank is the expense, usage
  is information. No usage bill is ever entered as an invoice.
* **Billed afterward**: the month's bill is entered as before
  (``operations.service_invoices``), from the first month the association pays.
* **Not on the association's account yet**: nothing is entered; somebody else pays.

For a service paid in advance a board member proposes a rule (words of the
bank's description, expense line, a limit for one top-up and for a month) and a
different one approves it (approval rule ``service.topup``). That approval
authorizes every top-up within the limits: the portal books them as the bank
lines come in, and people see only the exceptions (owner 2026-12-24, "auto-match
... and only show exceptions"). Those wait for a board member: a line over a
limit, one that looks like an invoice or an expense claim, one booked before and
undone, and money coming back.

Booking is the bank line's ordinary coding (``ledger.books.coding.code_line``),
undone on the same page. Only lines of the association's own paying bank
account are looked at, so a card of a board member never mixes in.
"""

from __future__ import annotations

import datetime
import re
from dataclasses import dataclass, field

from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from core import conflicts
from core.locks import lock
from core.money import format_cents
from core.policy import SYSTEM, can, require
from operations.models import (
    ExpenseCategory,
    Invoice,
    InvoicePayment,
    ServiceInvoiceRule,
    Vendor,
)
from operations.service_topup_models import (
    PaidHow,
    ServiceBilling,
    ServiceTopUp,
    ServiceTopUpRule,
    ServiceTopUpStep,
    TopUpStep,
)

PERMISSION = "invoice.from_service"
RULE = "service.topup"  # its approval rule (D181, core.approval_rules)
SERVICES = {
    "twilio": "Twilio",
    "gemini": "Google Gemini",
    "postgrid": "PostGrid",
    "amazon": "Amazon Web Services",
    "cloudflare": "Cloudflare",
}
ALIASES = {
    "amazon": ("AWS", "Amazon", "Amazon SES"),
    "twilio": ("Twilio SendGrid",),
    "gemini": ("Google", "Gemini", "Google Cloud"),
}
OPEN_STATES = ("draft", "pending_approval", "approved")


class TopUpError(ValueError):
    """A refusal with a message safe to show."""


# --- How each service is paid -------------------------------------------------------------


def paid_how(service: str) -> str:
    """``PaidHow`` value, or "" while the board hasn't said."""
    return (
        ServiceBilling.objects.filter(service=service).values_list("how", flat=True).first() or ""
    )


def owed_on(service: str, day: datetime.date) -> bool:
    """Whether the association owes what the service bills for ``day``: billed
    afterward from its first month on, or nobody said yet."""
    row = ServiceBilling.objects.filter(service=service).first()
    return row is None or (row.how == PaidHow.AFTER and day >= row.first_month)


def prepaid(service: str) -> bool:
    return paid_how(service) == PaidHow.PREPAID


def _names(service: str) -> tuple[str, ...]:
    return (SERVICES[service], *ALIASES.get(service, ()))


def vendors(service: str) -> list[Vendor]:
    from operations.bills import same_name

    return [v for v in Vendor.objects.all() if any(same_name(v.name, n) for n in _names(service))]


def _refuse_own(actor, service: str, action: str, request) -> None:
    """D65: a board member a vendor's conflict disclosure names takes no step on
    its money. Called before a transaction, so the audit record stays."""
    for vendor in vendors(service):
        conflicts.refuse(
            actor,
            Invoice(vendor=vendor),
            area="invoice",
            action=action,
            request=request,
            error=TopUpError,
        )


def first_months() -> list[datetime.date]:
    """The months from which the association may start paying a service's bill."""
    from core.service_costs import add_months, first_of

    now = first_of(timezone.localdate())
    return [add_months(now, n) for n in (-1, 0, 1, 2)]


def choose(service: str, how: str, *, first_month=None, actor, request=None) -> ServiceBilling:
    """The board says how a service is paid. Anything but "billed afterward"
    also stops entering its monthly bills."""
    from operations.service_invoices import VENDORS

    require(actor, PERMISSION)
    if service not in SERVICES or how not in PaidHow.values:
        raise TopUpError("Choose how the service is paid from the list.")
    if how == PaidHow.AFTER:
        kept = ServiceBilling.objects.filter(service=service, how=how, first_month=first_month)
        if first_month is None or (first_month not in first_months() and not kept.exists()):
            raise TopUpError("Choose the first month whose bill the association pays.")
    else:
        first_month = None
    _refuse_own(actor, service, "service_paid", request)
    with transaction.atomic():
        # One at a time with whoever switches the bills on (``set_rule``), then the same
        # order as the worker entering bills: the invoice rule first.
        if service in VENDORS:
            lock(ServiceInvoiceRule, list(VENDORS).index(service))
        rule = ServiceInvoiceRule.objects.select_for_update().filter(service=service).first()
        lock(ServiceBilling, list(SERVICES).index(service))
        row = ServiceBilling.objects.filter(service=service).first() or ServiceBilling(
            service=service
        )
        before = row.first_month
        row.how, row.first_month, row.set_by, row.set_at = how, first_month, actor, timezone.now()
        row.save()
        if how != PaidHow.PREPAID:
            # Paid in advance again later, it needs a rule a second person approves again.
            lock(ServiceTopUpRule, list(SERVICES).index(service))
            for st in _states(service):
                if st.status in ("waiting", "approved"):
                    _end(st, actor=actor, request=request, note="No longer topped up in advance")
        if rule is not None and rule.active:
            if how == PaidHow.AFTER:
                if first_month != before:  # also an earlier one: a month dealt with stays so
                    rule.first_month = first_month
                    rule.save(update_fields=["first_month"])
            else:
                rule.active, rule.trouble = False, ""
                rule.save(update_fields=["active", "trouble"])
                record_event(
                    "invoice.service_rule_set",
                    actor=actor,
                    request=request,
                    target=rule,
                    metadata={"service": service, "on": False},
                )
        record_event(
            "service.paid_how_set",
            actor=actor,
            request=request,
            target=row,
            metadata={"service": service, "how": how},
        )
    return row


def open_invoices(service: str) -> list[Invoice]:
    """Invoices the portal entered for the service and nobody paid yet, of the
    time the association doesn't pay for: all of them, or those before the
    first month when it is billed afterward. They are to be rejected or voided."""
    billing = ServiceBilling.objects.filter(service=service).first()
    first = billing.first_month if billing and billing.how == PaidHow.AFTER else None
    if service == "postgrid":
        rows = Invoice.objects.filter(vendor__in=vendors(service), number__startswith="PG-")
        rows = rows.filter(invoice_date__lt=first) if first else rows
    else:
        rows = Invoice.objects.filter(service_bill__service=service)
        rows = rows.filter(service_bill__month__lt=first) if first else rows
    return list(
        rows.filter(state__in=OPEN_STATES, payments__isnull=True)
        .select_related("vendor")
        .order_by("invoice_date", "pk")
    )


# --- The rule and its approval ------------------------------------------------------------


@dataclass
class State:
    """A rule and where it stands."""

    rule: ServiceTopUpRule
    status: str  # waiting, approved, declined, ended


def state(rule: ServiceTopUpRule) -> State:
    st = State(rule, "waiting")
    for s in rule.steps.all():
        if s.step == TopUpStep.APPROVED:
            st.status = "approved"
        else:
            st.status = str(s.step)
    return st


def _states(service: str | None = None) -> list[State]:
    rows = ServiceTopUpRule.objects.select_related("category", "proposed_by").prefetch_related(
        "steps"
    )
    if service is not None:
        rows = rows.filter(service=service)
    return [state(r) for r in rows]


def in_force(service: str | None = None) -> list[State]:
    """Approved rules of services that are paid in advance."""
    found = [s for s in _states(service) if s.status == "approved"]
    if not found:
        return []
    ahead = set(
        ServiceBilling.objects.filter(how=PaidHow.PREPAID).values_list("service", flat=True)
    )
    return [s for s in found if s.rule.service in ahead]


def _text(value: str) -> str:
    return " ".join((value or "").upper().split())


def _step(rule, step, *, actor, request, note="", how="") -> ServiceTopUpStep:
    row = ServiceTopUpStep.objects.create(
        rule=rule, step=step, by=actor, note=" ".join((note or "").split())[:300]
    )
    record_event(
        "service.topup_rule_step",
        actor=actor,
        request=request,
        target=rule,
        metadata={"rule_id": rule.pk, "service": rule.service, "step": str(step), "how": how},
    )
    return row


def _end(st: State, *, actor, request, note="") -> None:
    step = TopUpStep.DECLINED if st.status == "waiting" else TopUpStep.ENDED
    _step(st.rule, step, actor=actor, request=request, note=note)


def _locked(rule_id) -> State:
    """The rule's state after its lock (append-only: an advisory lock)."""
    rule = ServiceTopUpRule.objects.filter(pk=rule_id).first() if rule_id else None
    if rule is None:
        raise TopUpError("That rule is no longer there.")
    # One lock a service, so two rules of one service are never both approved.
    lock(ServiceTopUpRule, list(SERVICES).index(rule.service))
    return state(rule)


def propose(
    service: str,
    *,
    contains: str,
    category_id,
    limit_cents: int,
    month_limit_cents: int,
    actor,
    request=None,
) -> ServiceTopUpRule:
    """A board member proposes which bank lines are the service's top-ups. The
    rule in force stays until this one is approved."""
    from core import approval_rules

    require(actor, PERMISSION)
    if not prepaid(service):
        raise TopUpError("Say first that this service is topped up in advance.")
    contains = _text(contains)[:80].strip()
    if len(re.sub(r"[^A-Z0-9]", "", contains)) < 4:
        raise TopUpError("Give at least four letters the bank's description contains.")
    category = ExpenseCategory.objects.filter(pk=category_id or 0, active=True).first()
    if category is None:
        raise TopUpError("Choose the expense line.")
    if not limit_cents or limit_cents <= 0 or not month_limit_cents or month_limit_cents <= 0:
        raise TopUpError("Enter the most for one top-up and for a month.")
    if month_limit_cents < limit_cents:
        raise TopUpError("The month's limit can't be below the limit for one top-up.")
    _refuse_own(actor, service, "topup_propose", request)
    alone = approval_rules.alone(RULE, actor, request)
    with transaction.atomic():
        # One proposal at a time over all services, then the service's own lock.
        lock(ServiceTopUpRule, len(SERVICES))
        for other in _states():
            if (
                other.rule.service != service
                and other.status in ("waiting", "approved")
                and (other.rule.contains in contains or contains in other.rule.contains)
            ):
                raise TopUpError(
                    f"These words also fit {SERVICES[other.rule.service]}'s top-ups. Use more of "
                    "the bank's description."
                )
        lock(ServiceTopUpRule, list(SERVICES).index(service))
        if not prepaid(service):
            raise TopUpError("Say first that this service is topped up in advance.")
        for st in _states(service):
            if st.status == "waiting":  # the newest proposal replaces it
                _step(st.rule, TopUpStep.DECLINED, actor=actor, request=request, note="Replaced")
        rule = ServiceTopUpRule.objects.create(
            service=service,
            contains=contains,
            category=category,
            limit_cents=limit_cents,
            month_limit_cents=month_limit_cents,
            proposed_by=actor,
        )
        record_event(
            "service.topup_rule_proposed",
            actor=actor,
            request=request,
            target=rule,
            metadata={
                "rule_id": rule.pk,
                "service": service,
                "category_id": category.pk,
                "limit_cents": limit_cents,
                "month_limit_cents": month_limit_cents,
            },
        )
        if alone:
            _approve(rule, actor, request, alone)
    return rule


def _approve(rule, actor, request, alone: str) -> None:
    from core import approval_rules

    if alone:
        approval_rules.record_alone(
            RULE, actor, request, "service.topup_approve", rule, basis=alone
        )
    for st in _states(rule.service):
        if st.status == "approved":
            _step(st.rule, TopUpStep.ENDED, actor=actor, request=request, note="Replaced")
    _step(
        rule, TopUpStep.APPROVED, actor=actor, request=request, how="alone" if alone else "second"
    )
    transaction.on_commit(book_waiting)


def approve(rule_id, *, actor, request=None) -> ServiceTopUpRule:
    """A board member other than the proposer approves the rule and its limits."""
    from core import approval_rules

    require(actor, PERMISSION)
    rule = ServiceTopUpRule.objects.filter(pk=rule_id or 0).first()
    if rule is None or state(rule).status != "waiting":
        raise TopUpError("This rule is already decided.")
    if not prepaid(rule.service):
        raise TopUpError("This service is no longer topped up in advance.")
    if not rule.category.active:
        raise TopUpError("Its expense line is no longer used. Propose the rule again.")
    _refuse_own(actor, rule.service, "topup_approve", request)
    alone = ""
    if rule.proposed_by_id == actor.pk:
        alone = approval_rules.finish_alone(
            RULE,
            actor,
            request,
            words="A different board member must approve a top-up rule you proposed.",
            error=TopUpError,
            started_at=rule.proposed_at,
        )
    else:
        approval_rules.require_fresh(RULE, request, error=TopUpError)
    with transaction.atomic():
        if _locked(rule.pk).status != "waiting" or not prepaid(rule.service):
            raise TopUpError("This rule is already decided.")
        _approve(rule, actor, request, alone)
    return rule


def stop(rule_id, *, actor, request=None) -> None:
    """Decline (or withdraw) a waiting rule, or end the one in force."""
    require(actor, PERMISSION)
    rule = ServiceTopUpRule.objects.filter(pk=rule_id or 0).first()
    if rule is not None:
        _refuse_own(actor, rule.service, "topup_stop", request)
    with transaction.atomic():
        st = _locked(rule_id)
        if st.status not in ("waiting", "approved"):
            raise TopUpError("This rule has already ended.")
        _end(st, actor=actor, request=request)


# --- Bank lines ------------------------------------------------------------------------------


def booked(start, end):
    """The top-ups and refunds in the books between two dates, for the register."""
    rows = _standing().filter(entry__posted_on__range=(start, end))
    return rows.select_related("entry", "rule__category").order_by("entry__posted_on", "pk")


def _standing():
    """Top-ups whose booking nobody undid."""
    return ServiceTopUp.objects.filter(entry__reversed_by__isnull=True)


def fits(rule: ServiceTopUpRule, line) -> bool:
    return bool(line.amount_cents) and rule.contains in _text(line.description)


def _paying() -> set[int]:
    from ledger.bankfeeds.matching import paying_connection_ids

    return paying_connection_ids()


def held_line_ids(lines) -> set[int]:
    """The lines that are a prepaid service's: the general coding rules leave
    them to this module."""
    rules = in_force()
    if not rules:
        return set()
    paying = _paying()
    return {
        line.pk
        for line in lines
        if line.connection_id in paying and any(fits(s.rule, line) for s in rules)
    }


@dataclass
class Waiting:
    """A bank line that fits a rule and is not booked: a top-up, or money back."""

    line: object
    state: State
    refund: bool
    reasons: list[str] = field(default_factory=list)  # why the portal won't book it by itself
    alike: list = field(default_factory=list)  # what already looks like it
    barred: bool = False  # the vendor's money is the reader's own matter (D65)

    @property
    def rule(self) -> ServiceTopUpRule:
        return self.state.rule

    @property
    def name(self) -> str:
        return SERVICES[self.rule.service]

    @property
    def cents(self) -> int:
        return abs(self.line.amount_cents)

    @property
    def needs_note(self) -> bool:
        return bool(self.reasons)


def month_cents(service: str, day: datetime.date) -> int:
    """The service's top-ups already booked from bank lines of ``day``'s month."""
    rows = (
        _standing()
        .filter(
            rule__service=service,
            refund=False,
            entry__transaction__posted_on__year=day.year,
            entry__transaction__posted_on__month=day.month,
        )
        .values_list("entry__amount_cents", flat=True)
    )
    return -sum(rows)


def look_alikes(service: str, cents: int, day: datetime.date, user=None) -> list:
    """Invoices, uploaded bills and expense claims that may be this very
    payment. ``user``: as this person may see them (None: the portal's check)."""
    from operations import bills

    found = {}
    mine = vendors(service)
    asks = [{"vendor": v} for v in mine] + [{"vendor_name": n} for n in _names(service)]
    for who in asks:
        for dup in bills.possible_duplicates(
            **who, amount_cents=cents, invoice_date=day, user=user
        ):
            if dup.kind not in ("topup", "booked"):  # the same amount again is what a top-up does
                found.setdefault((dup.kind, dup.pk), dup)
    # An unpaid invoice of the same amount, whatever its date.
    for inv in Invoice.objects.filter(
        vendor__in=mine, amount_cents=cents, state__in=OPEN_STATES
    ).select_related("vendor"):
        found.setdefault(
            ("invoice", inv.pk),
            bills.Duplicate(
                "invoice",
                inv.pk,
                f"Invoice {inv.number} from {inv.vendor.name}, {format_cents(cents)}, is not paid "
                "yet.",
                reverse("invoice_detail", args=[inv.pk]),
                False,
            ),
        )
    return list(found.values())


def _look(line, st: State, user=None) -> Waiting:
    row = Waiting(line, st, refund=line.amount_cents > 0)
    if not st.rule.category.active:
        row.reasons.append("Its expense line is no longer used. Propose the rule again.")
    if row.refund:
        return row
    # Undone by a person: never again by itself.
    if ServiceTopUp.objects.filter(entry__transaction=line).exists():
        row.reasons.append("It was booked before and undone.")
    rule, cents = st.rule, row.cents
    if cents > rule.limit_cents:
        row.reasons.append(f"Over the {format_cents(rule.limit_cents)} limit for one top-up.")
    booked = month_cents(rule.service, line.posted_on)
    if booked + cents > rule.month_limit_cents:
        row.reasons.append(
            f"Takes {line.posted_on:%B} to {format_cents(booked + cents)}, over its "
            f"{format_cents(rule.month_limit_cents)} limit."
        )
    row.alike = look_alikes(rule.service, cents, line.posted_on, user)
    if row.alike:
        row.reasons.append("It may already be in the books.")
    elif _invoices_paid(line).filter(vendor__in=vendors(rule.service)).exists():
        row.reasons.append("A payment of this amount is recorded for one of its invoices.")
    return row


def books_on() -> bool:
    """Whether bank lines are booked at all: the Books feature is on."""
    from core import features

    return features.enabled("books")


def waiting(user=None) -> list[Waiting]:
    """Bank lines that look like a prepaid service's and are not booked."""
    from ledger.books import coding

    rules = in_force() if books_on() else []
    if not rules:
        return []
    out = []
    for line in coding.unhandled_lines(connection_ids=_paying()):
        for st in rules:
            if fits(st.rule, line):
                out.append(_look(line, st, user))
                break
    return out


def _books_category(category: ExpenseCategory):
    """The books category that posts to the expense line, made when missing."""
    from ledger.books import funds
    from ledger.books.models import CategoryKind, GLCategory

    found = GLCategory.objects.filter(
        kind=CategoryKind.EXPENSE, active=True, account__startswith=f"{category.code} "
    ).first()
    return found or funds.save_category(
        name=category.name, account=str(category), kind=CategoryKind.EXPENSE, actor=SYSTEM
    )


def _book(row: Waiting, *, actor, note="", request=None) -> ServiceTopUp:
    from ledger.books import coding
    from ledger.books.funds import BooksError

    by_itself = actor is SYSTEM
    try:
        entry = coding.code_line(
            row.line,
            _books_category(row.rule.category),
            actor=actor,
            memo=f"{row.name} {'refund' if row.refund else 'top-up'}",
            automatic="service_topup" if by_itself else "",
            request=request,
        )
    except BooksError as exc:
        raise TopUpError(str(exc)) from exc
    done = ServiceTopUp.objects.create(
        rule=row.rule,
        entry=entry,
        refund=row.refund,
        confirmed_by=None if by_itself else actor,
        note=" ".join((note or "").split())[:200],
    )
    record_event(
        "service.topup_booked",
        actor=None if by_itself else actor,
        request=request,
        target=done,
        metadata={
            "rule_id": row.rule.pk,
            "service": row.rule.service,
            "line_id": row.line.pk,
            "amount_cents": row.cents,
            "refund": row.refund,
            "automatic": by_itself,
        },
    )
    return done


def confirm(line_id, *, note: str = "", actor, request=None) -> ServiceTopUp:
    """A board member says a waiting line is the service's top-up or refund.
    One over a limit, or that looks already entered, needs a note saying why."""
    require(actor, PERMISSION)
    row = next((w for w in waiting(actor) if w.line.pk == line_id), None)
    if row is None:
        raise TopUpError("This bank line is already dealt with.")
    _refuse_own(actor, row.rule.service, "topup_confirm", request)
    with transaction.atomic():
        st = _locked(row.rule.pk)
        if st.status != "approved" or not prepaid(st.rule.service):
            raise TopUpError("The rule just changed. Look at the line again.")
        if not st.rule.category.active:
            raise TopUpError("Its expense line is no longer used. Propose the rule again.")
        row = _look(row.line, st, actor)
        if row.needs_note and len((note or "").strip()) < 3:
            raise TopUpError(f"{row.reasons[0]} Add a note saying why you book it anyway.")
        return _book(row, actor=actor, note=note, request=request)


def book_waiting() -> int:
    """Book, within the approved limits, what nobody needs to look at."""
    done = 0
    for row in waiting():
        if row.refund or row.reasons:
            continue
        try:
            with transaction.atomic():
                st = _locked(row.rule.pk)
                again = _look(row.line, st)
                if st.status == "approved" and prepaid(st.rule.service) and not again.reasons:
                    _book(again, actor=SYSTEM)
                    done += 1
        except TopUpError:
            continue
    return done


# --- Not twice --------------------------------------------------------------------------------


def like_topups(names, cents: int, day) -> list:
    """Top-ups already booked that a bill or claim of this amount, from one of
    ``names``, may be: for ``operations.bills.possible_duplicates``."""
    from operations import bills

    if day is None or not any(names):
        return []
    near = datetime.timedelta(days=bills.CLAIM_DAYS)
    try:
        rows = _standing().filter(
            refund=False,
            entry__amount_cents=-cents,
            entry__transaction__posted_on__range=(day - near, day + near),
        )
    except OverflowError:
        return []
    return [
        bills.Duplicate(
            "topup",
            t.pk,
            f"A {SERVICES[t.rule.service]} top-up of {format_cents(cents)} on the bank statement "
            f"of {t.entry.transaction.posted_on:%b} {t.entry.transaction.posted_on.day}, "
            f"{t.entry.transaction.posted_on.year} is already an expense.",
            reverse("service_costs") + "#service-topups",
            False,
        )
        for t in rows.select_related("rule", "entry__transaction")
        if any(
            bills.same_name(n, mine) or bills.similar_name(n, mine)
            for n in names
            if n
            for mine in _names(t.rule.service)
        )
    ]


def invoiced(line) -> bool:
    """Whether an approved invoice, or a payment recorded for one, of a vendor
    the line names is for exactly this money out: a general coding rule leaves
    it for the match, or the cost would be booked twice."""
    if line.amount_cents >= 0:
        return False
    words = set(_words(line.description))
    names = set(_invoices_paid(line).values_list("vendor__name", flat=True))
    return any(_named(n, words) for n in names)


def _invoices_paid(line):
    """Approved invoices of exactly this money out, and those with a payment of
    it recorded near the line's day that no other line is matched to."""
    from ledger.bankfeeds import matching

    cents = -line.amount_cents
    since = line.posted_on - datetime.timedelta(days=matching.PAYMENT_DAYS_BEFORE)
    until = line.posted_on + datetime.timedelta(days=matching.PAYMENT_DAYS_AFTER)
    used = matching.active_matches().filter(kind="payment").values("object_id")
    return Invoice.objects.filter(
        Q(state="approved", amount_cents=cents, payments__isnull=True)
        | Q(
            payments__in=InvoicePayment.cash.filter(
                amount_cents=cents, paid_on__range=(since, until), taken_back__isnull=True
            ).exclude(pk__in=used)
        )
    )


def _words(text: str) -> list[str]:
    return re.findall(r"[A-Z0-9]+", _text(text))


def _named(name: str, words: set[str]) -> bool:
    """Whether a bank description's ``words`` carry the vendor's name: its first
    word (three letters or more), its first of four or more, or, when every
    word is shorter (AT&T), all of them."""
    mine = [w for w in _words(name) if w != "THE"]
    long = next((w for w in mine if len(w) >= 4), "")
    if long in words or (mine and len(mine[0]) >= 3 and mine[0] in words):
        return True
    return bool(mine) and not long and set(mine) <= words


# --- Shown on Outside service costs -------------------------------------------------------


def _shown(service: str) -> bool:
    """A service of the page: connected, or the board already said something."""
    from core import service_bills
    from core.credentials import is_set

    if service in ("twilio", "amazon", "cloudflare"):
        return service in service_bills.wanted()
    return bool(is_set({"gemini": "GEMINI_API_KEY", "postgrid": "POSTGRID_API_KEY"}[service]))


def _barred(user, service: str) -> bool:
    """For a page: whether the service's money is the reader's own matter, so
    its buttons are left out (``_refuse_own`` refuses the step)."""
    return any(conflicts.bars_decision(user, Invoice(vendor=v)) for v in vendors(service))


def _waiting_for(user) -> list[Waiting]:
    """``waiting``, each marked when the reader may not deal with it."""
    rows = waiting(user)
    barred = {s: _barred(user, s) for s in {w.rule.service for w in rows}}
    for row in rows:
        row.barred = barred[row.rule.service]
    return rows


def _by_hand(service: str) -> bool:
    """Billed afterward, but the portal can't read or estimate its bill."""
    from operations.service_invoices import VENDORS

    return service != "postgrid" and service not in VENDORS


def page(user) -> dict:
    """For the board: how each service is paid, its top-up rule and the bank
    lines waiting."""
    from core import approval_rules

    if not can(user, PERMISSION):
        return {}
    billing = {b.service: b for b in ServiceBilling.objects.all()}
    invoicing = set(ServiceInvoiceRule.objects.values_list("service", flat=True))
    states: dict[str, list[State]] = {}
    for st in _states():
        states.setdefault(st.rule.service, []).append(st)
    rows = []
    for service, name in SERVICES.items():
        mine = billing.get(service)
        if mine is None and service not in invoicing and not _shown(service):
            continue
        ahead = mine is not None and mine.how == PaidHow.PREPAID
        standing = states.get(service, []) if ahead else []
        asked = next((s for s in standing if s.status == "waiting"), None)
        current = next((s for s in standing if s.status == "approved"), None)
        barred = _barred(user, service)
        rows.append(
            {
                "service": service,
                "name": name,
                "billing": mine,
                "ahead": ahead,
                "first_month_kept": mine is not None
                and mine.first_month is not None
                and mine.first_month not in first_months(),
                "waiting": asked,
                "barred": barred,
                "by_hand": mine is not None and mine.how == PaidHow.AFTER and _by_hand(service),
                "can_approve": asked is not None
                and not barred
                and approval_rules.decide_offered(
                    RULE, user, asked.rule.proposed_by_id, started_at=asked.rule.proposed_at
                ),
                "current": current,
                "shown": (asked or current),
                "open_invoices": open_invoices(service) if mine is not None else [],
                "recent": list(
                    _standing()
                    .filter(rule__service=service)
                    .select_related("entry__transaction")[:3]
                )
                if ahead
                else [],
            }
        )
    return {
        "paid_services": rows,
        "topups_waiting": _waiting_for(user),
        "topups_books_on": books_on(),
        "paid_choices": PaidHow.choices,
        "first_paid_months": first_months(),
        "topup_categories": ExpenseCategory.objects.filter(active=True),
    }


def my_items(user) -> list:
    from core.my_items import Item

    if not can(user, PERMISSION):
        return []
    from core import approval_rules

    states = _states()
    if not states:  # nothing set up: one query on every page
        return []
    url = f"{reverse('service_costs')}#service-topups"
    ahead = set(
        ServiceBilling.objects.filter(how=PaidHow.PREPAID).values_list("service", flat=True)
    )
    found = [
        (
            f"Approve the {SERVICES[s.rule.service]} top-up rule",
            f"Up to {format_cents(s.rule.limit_cents)} each and "
            f"{format_cents(s.rule.month_limit_cents)} a month on {s.rule.category}.",
        )
        for s in states
        if s.status == "waiting"
        and s.rule.service in ahead
        and approval_rules.decide_offered(
            RULE, user, s.rule.proposed_by_id, started_at=s.rule.proposed_at
        )
        and not _barred(user, s.rule.service)
    ]
    if any(s.status == "approved" for s in states):
        count = sum(not w.barred for w in _waiting_for(user))
        if count:
            found.append(
                (
                    f"{count} service charge{'' if count == 1 else 's'} to check on the "
                    "bank statement",
                    "Over a limit, maybe entered already, or money coming back.",
                )
            )
    return [
        Item("Invoices", title, words, url, "warning", nav="invoices", icon="receipt")
        for title, words in found
    ]
