"""A home's yearly summary (D202, owner 2026-12-10: "a one-click yearly
summary per home, scoped to the ownership era").

For a chosen calendar year, one page and one PDF (with the house letterhead)
showing, for each ownership era of the home that touches the year:

* the balance at the start and at the end of the era's part of the year;
* assessments and special assessments billed, other charges (fees, interest,
  collection costs, charge-backs: each with the citation recorded on its
  ledger line when it was charged), payments, credits, refunds and
  reversals (``letters.period_totals``, the same figures as "Statement
  for...");
* payment plans on the era's account;
* ARC requests submitted or decided, violations opened or closed, and the
  home's documents added in that time.

Who sees what (the caller picks the reader's side):

* ``for_owner``: only the reader's own eras, from their roles: the current
  owner (or household member) from their own start on the home's current
  account, and each former ownership period on its own account up to the
  day before the sale. A sale in the year splits it: each side sees its part
  and never the other's. Records are read through the owner's own scope
  (``core.scoping.own_records``), so D194 and the era rules apply exactly as
  on their other pages.
* ``for_board``: board, manager and auditor (``finance.view``): every
  account of the home that touches the year, each marked with its owners and
  dates, and the year's records read through ``for_user``.

The money comes from ``ledger.services.period_statement`` through
``period_statements.statement``; nothing here adds up money of its own
except grouping the period's entries by kind. Nothing here writes anything.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field

from django.utils import timezone

from community.models import Account, Ownership
from core.scoping import system_access

ONE_DAY = datetime.timedelta(days=1)
# Kinds listed one by one under "Other charges" (each line carries the
# citation it was charged under).
OTHER_CHARGE_KINDS = (
    "late_fee",
    "interest",
    "legal_cost",
    "resale_fee",
    "other_charge",
    "capital_contrib",
)
CLOSED_VIOLATION_STATES = ("cured", "dismissed", "upheld", "closed")
# The steps that end a violation's case, first one counts as "closed" (B-4).
RESOLVED_VIOLATION_STATES = ("cured", "dismissed", "upheld")


class SummaryError(ValueError):
    """A year that cannot be read."""


@dataclass
class Era:
    """One ownership account's part of the year."""

    account: Account
    start: datetime.date  # inclusive, within the year
    end: datetime.date  # inclusive, within the year and never after today
    opened_on: datetime.date  # the account's opening (bought), for the board's marks
    closed_on: datetime.date | None  # the sale day (sold), for the board's marks
    first: bool = False  # the home's first account (no "bought" mark: never a sale)
    owners: str = ""  # board side only: the owners on the account
    own: bool = False  # the reader's own era (owner side)
    statement: object = None
    totals: list = field(default_factory=list)
    other_charges: list = field(default_factory=list)
    plans: list = field(default_factory=list)

    @property
    def label(self) -> str:
        return f"{_short(self.start)} to {_short(self.end)}"

    @property
    def opening_balance(self) -> int:
        return self.statement.brought_forward

    @property
    def closing_balance(self) -> int:
        return self.statement.balance

    @property
    def starts_in_year(self) -> bool:
        """The "bought" mark: the account opened in this year, Jan 1 included
        (B-7 of the 0.91.0 review), never on the home's first account."""
        return not self.first and self.opened_on >= datetime.date(self.start.year, 1, 1)

    @property
    def ends_in_year(self) -> bool:
        return self.closed_on is not None and self.closed_on <= datetime.date(
            self.start.year, 12, 31
        )

    def holds(self, day: datetime.date) -> bool:
        return self.start <= day <= self.end


@dataclass
class Summary:
    lot: object
    year: int
    board: bool
    eras: list = field(default_factory=list)
    arc: list = field(default_factory=list)
    violations: list = field(default_factory=list)
    documents: list = field(default_factory=list)

    @property
    def start(self) -> datetime.date:
        return datetime.date(self.year, 1, 1)

    @property
    def end(self) -> datetime.date:
        return datetime.date(self.year, 12, 31)

    @property
    def empty(self) -> bool:
        return not self.eras


def _short(day: datetime.date) -> str:
    return f"{day:%b} {day.day}, {day.year}"


def default_year(today: datetime.date | None = None) -> int:
    """Last year: the one a summary is usually asked for (taxes, escrow)."""
    return (today or timezone.localdate()).year - 1


def years(first: datetime.date | None, today: datetime.date | None = None) -> list[int]:
    """Years offered, newest first, from ``first`` to this year (at most 30)."""
    this = (today or timezone.localdate()).year
    start = (first or datetime.date(this, 1, 1)).year
    return list(range(this, start - 1, -1))[:30]


def read_year(value, offered: list[int], today: datetime.date | None = None) -> int:
    """The year asked for (last year by default); SummaryError when it is not
    one of ``offered``."""
    if value in (None, ""):
        year = default_year(today)
        if offered and year not in offered:
            year = offered[0] if year > offered[0] else offered[-1]
        return year
    try:
        year = int(str(value).strip())
    except (TypeError, ValueError):
        raise SummaryError("Choose a year from the list.") from None
    if year not in offered:
        raise SummaryError("Choose a year from the list.")
    return year


# --- The eras -----------------------------------------------------------------------------


def _clip(account, lo, hi, year, today) -> Era | None:
    """The part of ``lo``..``hi`` (inclusive, None open) within the year and
    never after today; None when nothing is left."""
    start = max(lo, datetime.date(year, 1, 1))
    end = min(hi or datetime.date(year, 12, 31), datetime.date(year, 12, 31), today)
    if end < start:
        return None
    return Era(account, start, end, account.opened_on, account.closed_on)


def _period_account(accounts, start, end):
    """Of a former owner's accounts on one lot, the one for the period
    ``start``..``end`` (``community.account_views._period_account``: My
    history's choice, so both show the same account)."""
    from community.account_views import _period_account as pick

    return pick(accounts, start, end)


def owner_first_day(user, lot) -> datetime.date | None:
    """The first day of this reader's own time with the home (for the year
    list), None when they never had any."""
    windows = _owner_windows(user, lot)
    return min((lo for _account, lo, _hi in windows), default=None)


def _owner_windows(user, lot) -> list[tuple]:
    """(account, first day, last day or None) of each of the reader's own
    eras on this home: the current account from their own start, and each
    former ownership period up to the day before the sale."""
    from core import policy
    from ledger.accounts import current_account_id

    roles = policy.roles_for(user)
    out = []
    with system_access("yearly summary: the reader's own accounts"):
        if lot.pk in roles.account_lot_ids:
            account = Account.objects.filter(pk=current_account_id(lot.pk)).first()
            if account is not None:
                # The household's whole account (D-OWN-ERA).
                out.append((account, account.opened_on, None))
        periods = [p for p in roles.former_periods if p[0] == lot.pk]
        if periods:
            mine = list(
                Account.objects.filter(pk__in=roles.former_account_ids, lot_id=lot.pk).order_by(
                    "opened_on", "id"
                )
            )
            for _lot_id, start, end in periods:
                account = _period_account(mine, start, end)
                if account is not None:
                    out.append((account, start, end - ONE_DAY if end else None))
    return out


def _board_windows(lot) -> list[tuple]:
    with system_access("yearly summary: the home's accounts"):
        accounts = list(Account.objects.filter(lot_id=lot.pk).order_by("opened_on", "id"))
    return [(a, a.opened_on, a.closed_on - ONE_DAY if a.closed_on else None) for a in accounts]


def board_first_day(lot) -> datetime.date | None:
    return min((lo for _a, lo, _hi in _board_windows(lot)), default=None)


def _owner_names(eras: list[Era]) -> None:
    """The owners on each account (board side): one query for all."""
    ids = [e.account.pk for e in eras]
    with system_access("yearly summary: owners on each account"):
        rows = list(
            Ownership.objects.filter(account_id__in=ids)
            .order_by("person__display_name", "person_id")
            .values_list("account_id", "person_id", "person__display_name")
        )
    names: dict[int, list[str]] = {}
    for account_id, _person_id, name in rows:
        if name not in names.setdefault(account_id, []):
            names[account_id].append(name)
    from community.services import _names

    for e in eras:
        e.owners = _names(names.get(e.account.pk, []))


# --- What each era holds ------------------------------------------------------------------


def _money(lot, era: Era) -> None:
    from ledger import letters, period_statements

    period = period_statements.Period(era.start, era.end, era.label)
    with system_access("yearly summary: the era's account"):
        era.statement = period_statements.statement(lot.pk, era.account.pk, period)
    era.totals = letters.period_totals(era.statement)
    undone = {e.reverses_id for e in era.statement.entries if e.reverses_id}
    era.other_charges = [
        e
        for e in era.statement.entries
        if e.kind in OTHER_CHARGE_KINDS and e.amount_cents > 0 and e.pk not in undone
    ]


def _plans(eras: list[Era]) -> None:
    """Payment plans on each era's account that were prepared by the era's
    last day and had an installment due in it or were prepared in it. The
    era's account is the reader's own (or the board's), so the plan rows are
    read by account."""
    from ledger import payment_plans
    from ledger.models import PaymentPlan, PaymentPlanEvent, PaymentPlanInstallment

    if not eras:
        return
    by_account = {e.account.pk: e for e in eras}
    with system_access("yearly summary: payment plans on the era's account"):
        plans = list(PaymentPlan.objects.filter(account_id__in=list(by_account)))
        ids = [p.pk for p in plans]
        dues: dict[int, list] = {}
        for i in PaymentPlanInstallment.objects.filter(plan_id__in=ids).order_by("plan", "number"):
            dues.setdefault(i.plan_id, []).append(i)
        events: dict[int, dict] = {}
        for ev in PaymentPlanEvent.objects.filter(plan_id__in=ids):
            events.setdefault(ev.plan_id, {})[ev.kind] = ev
    for plan in sorted(plans, key=lambda p: (p.start_on, p.pk)):
        era = by_account[plan.account_id]
        made = timezone.localdate(plan.created_at)
        due_in = [i for i in dues.get(plan.pk, []) if era.holds(i.due_on)]
        if made > era.end or not (due_in or era.holds(made)):
            continue
        state = payment_plans.status(plan, events.get(plan.pk, {}))
        era.plans.append(
            {
                "plan": plan,
                "status": payment_plans.STATUS_LABELS.get(state, state),
                "total_cents": plan.total_cents,
                "due_in_era": len(due_in),
                "due_in_era_cents": sum(i.amount_cents for i in due_in),
                "citation": plan.rule_citation,
            }
        )


def _windows_q(eras: list[Era], field_name: str):
    from django.db.models import Q

    q = Q(pk__in=[])
    for e in eras:
        q |= Q(**{f"{field_name}__date__gte": e.start, f"{field_name}__date__lte": e.end})
    return q


def _era_of(eras: list[Era], day: datetime.date | None) -> Era | None:
    if day is None:
        return None
    for e in eras:
        if e.holds(day):
            return e
    return None


def _local(moment) -> datetime.date | None:
    return timezone.localdate(moment) if moment else None


def _arc(summary: Summary, scoped) -> None:
    """ARC requests submitted in an era, or with a decision in one."""
    from arc.models import ArcRequest, ArcState, Decision

    eras = summary.eras
    qs = scoped(ArcRequest.objects).filter(lot_id=summary.lot.pk).exclude(state=ArcState.DRAFT)
    decided = Decision.objects.filter(_windows_q(eras, "decided_at")).values("request_id")
    rows = list(
        qs.filter(_windows_q(eras, "submitted_at") | _q_in("pk", decided)).order_by(
            "submitted_at", "pk"
        )
    )
    decisions: dict[int, list] = {}
    for d in Decision.objects.filter(request_id__in=[r.pk for r in rows]).order_by(
        "decided_at", "id"
    ):
        if _era_of(eras, _local(d.decided_at)) is not None:
            decisions.setdefault(d.request_id, []).append(d)
    labels = dict(ArcState.choices)
    for r in rows:
        submitted = _local(r.submitted_at)
        made = decisions.get(r.pk, [])
        era = _era_of(eras, submitted) or (
            _era_of(eras, _local(made[0].decided_at)) if made else None
        )
        summary.arc.append(
            {
                "request": r,
                "title": r.title,
                "submitted": submitted if _era_of(eras, submitted) else None,
                "state": labels.get(r.state, r.state),
                "decisions": [
                    {
                        "outcome": labels.get(d.outcome, d.outcome),
                        "on": _local(d.decided_at),
                        "appeal": d.is_appeal,
                        "citation": d.citation,
                    }
                    for d in made
                ],
                "era": era,
            }
        )


def _q_in(field_name: str, values):
    from django.db.models import Q

    return Q(**{f"{field_name}__in": values})


def _violations(summary: Summary, scoped, reader=None) -> None:
    """Violations opened in an era (reported for the board; for owners, the
    day the notice went, as their pages show it) or closed in one: the first
    day it was cured, dismissed or upheld, from its history (B-4 of the 0.91.0
    review; a record with no history step uses its last change). ``reader``: an owner reads
    each as their pages show it, a former owner as it stood when they left (#746)."""
    from comms.threads import in_owners_era
    from compliance.models import Violation, ViolationCategory, ViolationState
    from compliance.services import rows_as_read
    from core.models import WorkflowEvent
    from core.policy import roles_for

    eras = summary.eras
    opened_field = "created_at" if summary.board else "noticed_at"
    first_end = WorkflowEvent.objects.filter(
        workflow="violation", to_state__in=RESOLVED_VIOLATION_STATES
    )
    ended_ids = first_end.filter(_windows_q(eras, "created_at")).values("object_id")
    closed = _windows_q(eras, "state_changed_at") & _q_in("state", CLOSED_VIOLATION_STATES)
    qs = scoped(Violation.objects).filter(lot_id=summary.lot.pk)
    rows = list(
        qs.filter(
            _windows_q(eras, opened_field)
            | closed
            | _q_in("pk", [int(i) for i in ended_ids.values_list("object_id", flat=True)])
            | _q_in("pk", Violation.noticed_in_former_time(roles_for(reader)) if reader else [])
        ).order_by("created_at", "pk")
    )
    if reader is not None:
        rows = rows_as_read(reader, rows)
    ends: dict[str, datetime.datetime] = {}
    for e in first_end.filter(object_id__in=[str(v.pk) for v in rows]).order_by("created_at", "id"):
        ends.setdefault(e.object_id, e.created_at)

    def era_at(moment) -> Era | None:
        day = _local(moment)
        if day is None or (era := _era_of(eras, day)) is not None:
            return era if day else None
        # After the deed's date, before anybody recorded the sale: still the seller's.
        if reader is None or day.year != summary.year:
            return None
        before = [e for e in eras if e.end < day]
        theirs = before and in_owners_era(summary.lot.pk, moment, reader)
        return before[-1] if theirs else None

    states = dict(ViolationState.choices)
    categories = dict(ViolationCategory.choices)
    for v in rows:
        opened = getattr(v, opened_field)
        ended = ends.get(str(v.pk))
        if ended is None and v.state in CLOSED_VIOLATION_STATES:
            ended = v.state_changed_at
        era = era_at(opened) or era_at(ended)
        if era is None:
            continue
        summary.violations.append(
            {
                "violation": v,
                "category": categories.get(v.category, v.category),
                "opened": _local(opened) if era_at(opened) else None,
                "closed": _local(ended) if era_at(ended) else None,
                "state": states.get(v.state, v.state),
                "era": era,
            }
        )


def _documents(summary: Summary, scoped) -> None:
    """The home's own documents added in the year that the reader may see
    (D194: an owner's scope decides the era, sale day and goes-with-the-home
    included)."""
    from documents.models import Document, Visibility

    qs = scoped(Document.objects).filter(
        lot_id=summary.lot.pk,
        visibility=Visibility.LOT,
        archived=False,
        created_at__date__gte=summary.start,
        created_at__date__lte=summary.end,
    )
    for d in qs.order_by("created_at", "pk"):
        added = _local(d.created_at)
        summary.documents.append(
            {
                "document": d,
                "title": d.title,
                "added": added,
                "goes_with_home": d.transfers_with_lot,
                "era": _era_of(summary.eras, added),
            }
        )


def _build(
    lot,
    year: int,
    windows,
    *,
    board: bool,
    scoped,
    today=None,
    documents: bool = True,
    reader=None,
) -> Summary:
    today = today or timezone.localdate()
    summary = Summary(lot=lot, year=year, board=board)
    first_pk = windows[0][0].pk if board and windows else None  # sorted by opening
    for account, lo, hi in windows:
        era = _clip(account, lo, hi, year, today)
        if era is not None:
            era.own = not board
            era.first = account.pk == first_pk
            summary.eras.append(era)
    summary.eras.sort(key=lambda e: (e.start, e.account.pk))
    if not summary.eras:
        return summary
    if board:
        _owner_names(summary.eras)
    for era in summary.eras:
        _money(lot, era)
    _plans(summary.eras)
    _arc(summary, scoped)
    _violations(summary, scoped, reader)
    if documents:
        _documents(summary, scoped)
    return summary


def for_owner(user, lot, year: int, today: datetime.date | None = None) -> Summary:
    """The reader's own part of the year (their eras only). The caller has
    checked the reader has an era on this home (``owner_first_day``)."""
    from core import policy
    from core.scoping import own_records

    def scoped(manager):
        return own_records(manager.for_user(user), user)

    # A former owner with no home and no role reads no documents at all (D194).
    return _build(
        lot,
        year,
        _owner_windows(user, lot),
        board=False,
        scoped=scoped,
        today=today,
        documents=policy.can(user, "document.view_owner"),
        reader=user,
    )


def for_board(user, lot, year: int, today: datetime.date | None = None) -> Summary:
    """The whole year, every account marked (board, manager, auditor; the
    caller has checked ``finance.view`` and fetched the home through its
    scope)."""

    def scoped(manager):
        return manager.for_user(user)

    return _build(lot, year, _board_windows(lot), board=True, scoped=scoped, today=today)


def _current_owner_q(model, lot, since, owners):
    """What the current owners of ``lot`` (account opened ``since``) see of
    ``model`` on their own pages (``scope_for_owner`` with their roles): ARC
    requests created in their time or filed by them; violations noticed in
    their time, or still unresolved (carried over to cure); the home's
    documents with a current file, added in their time (by the day: both sides
    see the sale day's, D194) or going with the home."""
    from django.db.models import Q

    from core.policy import sale_day_split

    label = model._meta.label
    on = "noticed_at" if label == "compliance.Violation" else "created_at"
    era = Q(**{"lot_id": lot.pk, f"{on}__date__gte": since})
    recorded = None if label == "documents.Document" else sale_day_split(lot.pk, since, last=True)
    if recorded is not None:
        # The sale day: only what came once the transfer was recorded, as their pages do.
        era &= Q(**{f"{on}__gte": recorded}) | Q(**{f"{on}__date__gt": since})
    if label == "arc.ArcRequest":
        return era | Q(lot_id=lot.pk, applicant_id__in=owners)
    if label == "compliance.Violation":
        from compliance.models import Violation, ViolationState

        unresolved = Q(
            lot_id=lot.pk,
            state__in=[ViolationState.NOTICED, ViolationState.RESPONDED, ViolationState.HEARING],
        )
        # Decided before the sale was recorded: the seller's, as on their pages (#765).
        sellers = Q(pk__in=Violation.sellers_matters([lot.pk]))
        return Q(noticed_at__isnull=False) & ~sellers & (era | unresolved)
    if label == "documents.Document":
        return Q(current_version__isnull=False) & (era | Q(lot_id=lot.pk, transfers_with_lot=True))
    return Q(pk__in=[])


# --- Sending (the board's side, through Send statement) -----------------------------------


def current_era(lot, account, year: int, today: datetime.date | None = None) -> Summary:
    """The current owners' part of ``year``, as their own My account shows it
    (what Send statement emails or mails them): their account only, from its
    opening; violations once their notice went; ARC requests past draft; the
    home's documents added in their time or marked "goes with the home"
    (D194). Never a former owner's era."""
    windows = [(a, lo, hi) for a, lo, hi in _board_windows(lot) if a.pk == account.pk]
    since = account.opened_on
    with system_access("yearly summary: the current account's owners"):
        owners = list(
            Ownership.objects.filter(account_id=account.pk).values_list("person_id", flat=True)
        )

    def scoped(manager):
        # Scoped as the current owners' own pages scope them (C-1 of the 0.91.0
        # review): only rows from their own time on the home, never the seller's
        # requests or violations finished after the sale.
        return manager.all().filter(_current_owner_q(manager.model, lot, since, owners))

    with system_access("yearly summary: the current owners' era, as they see it"):
        summary = _build(lot, year, windows, board=False, scoped=scoped, today=today)
    summary.violations = [v for v in summary.violations if v["violation"].noticed_at is not None]
    summary.documents = [
        d for d in summary.documents if d["goes_with_home"] or d["era"] is not None
    ]
    return summary
