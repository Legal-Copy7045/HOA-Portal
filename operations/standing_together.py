"""The automations that spend money or write to owners, set up together (D-SIMPLER,
owner 2026-12-25): one page with the limits filled in, one approval by a second board
member, one board resolution for all of them. The rules are those of each one
(``operations.standing``): the same approval rule, own matters and limits.
"""

from __future__ import annotations

import datetime
import itertools
from dataclasses import dataclass, field

from django.db import transaction
from django.utils import timezone
from django.utils.module_loading import import_string

from community.models import Lot
from core.scoping import system_access
from operations import standing, standing_specs
from operations.models import ExpenseCategory, Invoice, Vendor
from operations.standing import SPECS, Spec, StandingError

ROUTINE = standing_specs.BILLS_ROUTINE
KINDS = (
    standing_specs.STATEMENTS,
    standing_specs.COLLECTION,
    standing_specs.LATE_FEES,
    standing_specs.NOTICES,
    standing_specs.CERTIFICATES,
    ROUTINE,
)
APPROVED = ("approved", "paid")
MOST_A_YEAR = 53  # weekly bills
LEAST_BILLS = 3  # a vendor's approved bills in a year before the page suggests it
ALIKE_PERCENT = 25  # and how far apart they may be
PAGES = 2  # of a statement or a notice, for the suggested cost
_POSTAGE = ("postage", "mailing", "printing", "office")


@dataclass
class Offer:
    """One line of the page: an automation, or one vendor's routine bills."""

    spec: Spec
    vendor: Vendor | None = None
    category_id: int | None = None
    limits: dict = field(default_factory=dict)
    not_ready: str = ""

    @property
    def key(self) -> str:
        return f"{self.spec.kind}-{self.vendor.pk}" if self.vendor else self.spec.kind

    @property
    def title(self) -> str:
        return self.spec.title + (f": {self.vendor.name}" if self.vendor else "")


def _up(cents: int, step: int = 10_00) -> int:
    """Rounded up to the next ten dollars."""
    return -(-cents // step) * step


def _mailing_cents() -> int:
    """A letter to every home: the most a batch of statements or a notice would cost."""
    from comms import print_mail

    with system_access("automations: a letter to every home"):
        homes = Lot.objects.count()
    each = print_mail.price(PAGES, "regular", receipt=False, address_page=print_mail.adds_page())
    return max(_up(homes * each), 10_00)


def _suggested(spec: Spec) -> dict:
    from community.rules import rule

    out = {x.key: x.default for x in spec.limits if x.default is not None}
    if spec.kind in (standing_specs.STATEMENTS, standing_specs.NOTICES):
        out["batch_cents"] = _mailing_cents()
    if spec.kind == standing_specs.LATE_FEES and rule("late_fee.cents"):
        out["fee_cents"] = int(rule("late_fee.cents"))
    if spec.kind == standing_specs.NOTICES:
        least = int(rule("meeting.owner_notice_days") or 0)
        out["days_ahead"] = max(out["days_ahead"], least)
    return out


def _postage_line(categories) -> int | None:
    for word in _POSTAGE:
        for c in categories:
            if word in c.name.lower():
                return c.pk
    return None


def _bills_a_year(bills: list[Invoice]) -> int:
    """How many bills a year this usual gap between them gives (#808): three monthly bills
    are twelve a year, not three. ``bills`` by date, all from the last year."""
    days = sorted({b.invoice_date for b in bills})
    gaps = sorted((b - a).days for a, b in itertools.pairwise(days))
    if not gaps:
        return len(bills)
    return max(len(bills), min(round(365 / gaps[len(gaps) // 2]), MOST_A_YEAR))


def _vendors(taken: set[int], active: set[int]) -> list[Offer]:
    """Vendors whose bills are regular and alike: one offer each."""
    today = timezone.localdate()
    rows = (
        Invoice.objects.filter(
            state__in=APPROVED,
            invoice_date__gt=today - datetime.timedelta(days=365),
            vendor__active=True,
            contract__isnull=True,  # a contract has limits of its own
            fund="operating",
        )
        .exclude(vendor__in=taken)
        .select_related("vendor")
        .order_by("vendor__name", "invoice_date", "pk")
    )
    bills: dict[Vendor, list[Invoice]] = {}
    for r in rows:
        bills.setdefault(r.vendor, []).append(r)
    out = []
    for vendor, mine in bills.items():
        cents = sorted(i.amount_cents for i in mine)
        middle = cents[len(cents) // 2]
        if len(mine) < LEAST_BILLS or cents[-1] - cents[0] > middle * ALIKE_PERCENT // 100:
            continue
        limits = {
            "expected_cents": middle,
            "tolerance_percent": 10,
            "year_cents": _up(max(sum(cents), middle * _bills_a_year(mine)) * 11 // 10),
        }
        line = mine[-1].category_id
        out.append(Offer(SPECS[ROUTINE], vendor, line if line in active else None, limits))
    return out


def offers() -> list[Offer]:
    """What is neither on nor proposed, with the limits filled in."""
    now = standing.states()
    has = {s.approval.kind for s in now}
    categories = list(ExpenseCategory.objects.filter(active=True))
    out = []
    for kind in KINDS:
        spec = SPECS[kind]
        if spec.per_vendor or kind in has:
            continue
        why = import_string(spec.not_ready)() if spec.not_ready else ""
        line = _postage_line(categories) if spec.expense_line else None
        out.append(Offer(spec, None, line, _suggested(spec), why))
    taken = {s.approval.vendor_id for s in now if s.approval.kind == ROUTINE}
    return out + _vendors(taken, {c.pk for c in categories})


def waiting(user) -> tuple[list[standing.State], list[standing.State]]:
    """The proposed ones: those ``user`` may approve, and the others."""
    rows = [
        s for s in standing.states() if s.status == standing.WAITING and s.approval.kind in KINDS
    ]
    mine = [s for s in rows if standing.decidable(s, user)]
    return mine, [s for s in rows if s not in mine]


def _resolution(note: str) -> str:
    """The resolution's number or date, checked before anything is saved; or ""."""
    note = " ".join((note or "").split())
    return standing.resolution_note(note) if note else ""


def propose(chosen: list[dict], *, note: str = "", actor, request=None) -> list:
    """Propose each of ``chosen`` (kind, limits, category_id, vendor), all or none."""
    if not chosen:
        raise StandingError("Check at least one.")
    note = _resolution(note)
    for c in chosen:
        if c["kind"] not in KINDS:
            raise StandingError("Choose the automation from the list.")
        # Before the transaction, so the record of a refusal stays (D65).
        standing.refuse_own(actor, SPECS[c["kind"]], "standing_propose", request, c.get("vendor"))
    rows = []
    with transaction.atomic(), standing.telling_once(actor):
        for c in chosen:
            name = SPECS[c["kind"]].title + (f": {c['vendor'].name}" if c.get("vendor") else "")
            try:
                rows.append(standing.propose(actor=actor, request=request, **c))
            except StandingError as exc:
                raise StandingError(f"{name}. {exc}") from exc
        _cite([r for r in rows if standing.still(r.pk)], note, actor, request)
    return rows


def approve(ids: list[int], *, note: str = "", actor, request=None) -> list:
    """The second board member's one approval of all of ``ids``, all or none: only what
    their page showed."""
    mine, _others = waiting(actor)
    wanted = [s for s in mine if s.approval.pk in set(ids)]
    if not wanted or len(wanted) != len(set(ids)):
        raise StandingError("The list has changed. Look at it again.")
    note = _resolution(note)
    for s in wanted:
        standing.refuse_own(actor, s.spec, "standing_approve", request, s.approval.vendor)
    with transaction.atomic(), standing.telling_once(actor):
        rows = [standing.approve(s.approval.pk, actor=actor, request=request) for s in wanted]
        _cite(rows, note, actor, request)
    return rows


def _cite(rows, note: str, actor, request) -> None:
    if note:
        for r in rows:
            standing.cite(r.pk, note=note, actor=actor, request=request)


def without_resolution() -> list[standing.State]:
    """In force and with no resolution recorded yet."""
    return [
        s
        for s in standing.states()
        if s.status == standing.IN_FORCE and s.approval.kind in KINDS and not s.resolution
    ]


def cite_all(ids: list[int], note: str, *, actor, request=None) -> int:
    """One resolution for all of ``ids``: those whose wording the page showed."""
    note = standing.resolution_note(note)
    with transaction.atomic():
        rows = [s.approval for s in without_resolution()]
        if not rows or {r.pk for r in rows} != set(ids):
            raise StandingError("The list has changed. Look at it again.")
        _cite(rows, note, actor, request)
    return len(rows)


def open_work() -> bool:
    """Whether the page still has something to do: propose, approve or add a resolution."""
    return bool(
        offers()
        or without_resolution()
        or [
            s
            for s in standing.states()
            if s.status == standing.WAITING and s.approval.kind in KINDS
        ]
    )


def resolution_words(states: list[standing.State]) -> str:
    """A resolution for the board's minutes that covers ``states``."""
    lines = [
        "RESOLVED, that the Board authorizes the Association's portal to take these steps by "
        "itself, within these limits, until the Board or any Board member turns one off:"
    ]
    for n, s in enumerate(states, 1):
        said = [f"{label.lower()}: {value}" for label, value in s.limit_words]
        if s.approval.category:
            said.insert(0, f"expense line {s.approval.category}")
        end = f" ({'; '.join(said)})" if said else ""
        lines.append(f"{n}. {standing.title(s.approval)}{end}.")
    lines.append(
        "Anything outside these limits comes to the Board as before. The Board may change a "
        "limit with the approval of two Board members."
    )
    return "\n".join(lines)
