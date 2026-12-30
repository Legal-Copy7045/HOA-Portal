"""Standing approvals: every automation's switch and limits (D-AUTOMATIONS, owner
2026-12-24: "configurable and on/off somehow, and within tolerances").

An automation (``Spec``) is off until a board member proposed it with its limits
and another approved it (approval rule ``automation.turn_on``; in initial setup
mode, or as the only board member, one person does both and the page says so,
with a place for the board resolution that covers it, ``cite``). The portal then takes the step by
itself within the limits and shows people only the exceptions. Turning one on,
raising a limit or changing its expense line needs that approval; any board member
turns one off at once, and lowering a limit counts at once. A change is a
new row: nothing is edited.
Those marked ``start`` are on from the start (D-SIMPLER, owner 2026-12-25): they save
work, spend nothing and send owners no bill, fee or notice
(``operations.standing_start``). The board is emailed at every switch on or off.
Within the board's approval the Treasurer or the President sets the tolerances
alone (owner 2026-12-24; ``automation.set_tolerances``, whose offices the board
chooses on Board permissions): a limit marked ``tolerance`` is approved by the
board as a maximum, ``set_tolerances`` sets what counts now up to it, and the
board is told by email each time. Read
``State.limits``, never the approval's own.
The page "Automations" (``operations.standing_views``) is made from these entries.

An automation asks ``in_force(kind)`` before it acts and ``hold(state)`` in the
transaction that saves each action (``standing_acts.record`` does it), so nothing is
saved once the board turned it off or changed a limit; ``still(id)`` before a step
outside a transaction, such as an email.
"""

from __future__ import annotations

import datetime
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from django.db import transaction
from django.urls import reverse
from django.utils.module_loading import import_string

from audit.services import record_event
from core import request_cache
from core.locks import lock
from core.money import format_cents
from core.policy import can, require
from operations.models import ExpenseCategory
from operations.standing_models import StandingApproval, StandingApprovalStep
from operations.standing_models import StandingHow as How
from operations.standing_models import StandingStepKind as Step

WAITING, IN_FORCE, OVER = "waiting", "approved", "over"
RULE = "automation.turn_on"  # its approval rule (D181, core.approval_rules)
ONE_APPROVER_RULE = "automation.one_approver"  # that of those that spare a second approver
PERMISSION = "community.manage_rules"  # the board
STOP_PERMISSION = "automation.stop"  # every board member's, never narrowed; opens the page
SET_PERMISSION = "automation.set_tolerances"  # the offices the board chose
MOST = 100_000_000  # $1,000,000, or as many of any other unit: a typing mistake


class StandingError(ValueError):
    """A refusal with a message safe to show."""


@dataclass(frozen=True)
class Limit:
    """One number the board sets; a higher one lets the portal do more. One that
    isn't required and is left out means there is no such limit."""

    key: str
    label: str
    unit: str = "cents"  # cents, percent, days
    help: str = ""
    default: int | None = None
    required: bool = True
    tolerance: bool = False  # the board approves a maximum; an officer sets it
    least: int = 1

    def words(self, value: int) -> str:
        if self.unit == "cents":
            return format_cents(value)
        return f"{value}%" if self.unit == "percent" else f"{value} {self.unit}"


@dataclass(frozen=True)
class Spec:
    kind: str
    title: str  # the switch's name
    does: str  # what happens once it is on, in one or two sentences
    asks: str  # My items: "Approve the portal ..."
    anchor_page: str  # where it shows its work (a URL name) and the part of that page
    anchor: str
    exceptions: str = ""  # what still comes to a person, in one sentence
    permission: str = PERMISSION
    rule: str = RULE
    limits: tuple[Limit, ...] = ()
    expense_line: bool = False
    per_vendor: bool = False  # one approval in force for each vendor
    mails: bool = False  # through the paid mail service, whose own people take no step
    start: bool = False  # on by itself once it can work, until a board member turns it off
    # Dotted names, imported when asked:
    check: str = ""  # (limits): raises StandingError when they don't go together
    not_ready: str = ""  # () -> why it can't be turned on yet, or ""
    # (actor, action, request), with vendor= when it is per vendor: raises on an own matter
    refuse: str = ""
    recent: str = ""  # () -> [(when, words, url)], newest first
    job: str = ""  # the scheduled job that does it; none: it works when something comes in
    # Whether the change from ``old`` to ``new`` limits lets the portal do more;
    # default: any limit higher, new or gone.
    # A function or its dotted name.
    loosens: Callable[[dict, dict], bool] | str | None = None

    @property
    def url(self) -> str:
        return f"{reverse(self.anchor_page)}#{self.anchor}"


SPECS: dict[str, Spec] = {}


def register(spec: Spec) -> Spec:
    SPECS[spec.kind] = spec
    return spec


@dataclass
class State:
    """A standing approval and where it stands."""

    approval: StandingApproval
    status: str
    approved_by: object = None
    approved_at: datetime.datetime | None = None
    proposed_by: object = None
    lowered_by: object = None  # whoever only lowered its limits since
    lowered_at: datetime.datetime | None = None
    how: str = ""  # how it was approved (StandingHow)
    resolution: str = ""  # the board resolution that covers it, once added
    set_by: object = None  # the officer who set a tolerance last
    set_at: datetime.datetime | None = None
    tolerances: dict = field(default_factory=dict)
    people: set = field(default_factory=set)  # the board members whose approval it is
    chain: list[int] = field(default_factory=list)  # it and those it only lowered

    @property
    def limits(self) -> dict:
        """The limits that count now."""
        return {**self.approval.limits, **self.tolerances}

    @property
    def alone(self) -> bool:
        return self.how == How.ALONE

    @property
    def from_start(self) -> bool:
        return self.how == How.START

    @property
    def behind(self) -> list:
        """``people`` in a fixed order, for the pages."""
        return sorted(self.people, key=lambda u: u.pk)

    @property
    def spec(self) -> Spec:
        return SPECS[self.approval.kind]

    @property
    def limit_words(self) -> list[tuple[str, str]]:
        """(label, value) of each limit, for the page."""
        have, most = self.limits, self.approval.limits
        return [
            (
                x.label,
                x.words(have[x.key])
                + (f" (at most {x.words(most[x.key])})" if have[x.key] != most[x.key] else ""),
            )
            for x in self.spec.limits
            if x.key in have
        ]


def state(approval: StandingApproval) -> State:
    st = State(approval, WAITING, proposed_by=approval.proposed_by)
    for s in approval.steps.all():
        if s.step == Step.APPROVED:
            st.status, st.approved_by, st.approved_at = IN_FORCE, s.by, s.at
            _stands_on(st, s)
        elif s.step == Step.CITED:
            st.resolution = s.note
        elif s.step == Step.SET:
            st.tolerances = s.values
            if s.how != How.LOWERED:  # carried over from the one before: nobody set it
                st.set_by, st.set_at = s.by, s.at
        else:
            st.status = OVER
    return st


def _stands_on(st: State, step) -> None:
    """How it was approved and by whom. One whose limits were only lowered stands on
    the approval it replaced: its people, its resolution and, when one person set
    that one alone, that too."""
    row = st.approval
    st.how, st.people = step.how, {row.proposed_by, step.by} - {None}
    st.chain.append(row.pk)
    if step.how == How.LOWERED:
        st.lowered_by, st.lowered_at = step.by, step.at
    while step.how == How.LOWERED:
        step = (
            StandingApprovalStep.objects.filter(
                approval__kind=row.kind,
                approval__vendor_id=row.vendor_id,
                approval__pk__lt=step.approval_id,
                step=Step.APPROVED,
            )
            .select_related("approval__proposed_by", "by")
            .order_by("-approval__pk")
            .first()
        )
        if step is None:
            return
        st.how, st.people = step.how, {step.approval.proposed_by, step.by} - {None}
        st.proposed_by, st.approved_by, st.approved_at = step.approval.proposed_by, step.by, step.at
        st.chain.append(step.approval_id)
        said = step.approval.steps.filter(step=Step.CITED).last()
        if said is not None and not st.resolution:
            st.resolution = said.note


def states(kind: str | None = None, vendor_id: int | None = None) -> list[State]:
    """Those waiting or in force, newest first; of one automation, or of every one."""
    rows = StandingApproval.objects.exclude(steps__step__in=[Step.DECLINED, Step.ENDED])
    if kind is not None:
        rows = rows.filter(kind=kind)
    if vendor_id is not None:
        rows = rows.filter(vendor_id=vendor_id)
    rows = rows.select_related("category", "vendor", "proposed_by").prefetch_related("steps__by")
    return [state(r) for r in rows if r.kind in SPECS]


def shown(kind: str) -> State | None:
    """``in_force`` for what a page shows: every automation in one query, once per
    request. What acts asks ``in_force``."""
    return in_force(kind) if request_cache.active() else _in_force(states(), kind)


def _in_force(found: list[State], kind: str, vendor_id: int | None = None) -> State | None:
    return next(
        (
            s
            for s in found
            if s.approval.kind == kind
            and s.status == IN_FORCE
            and vendor_id in (None, s.approval.vendor_id)
        ),
        None,
    )


def in_force(kind: str, vendor_id: int | None = None) -> State | None:
    """The approval that counts now. Read afresh by the worker and by a form that is
    sent; a page that is only read asks for several automations and reads them all
    once (D-SPEED-SHARED), and a write on the way drops what it read."""
    if request_cache.active():
        return _in_force(request_cache.remember("standing_states", states), kind, vendor_id)
    return _in_force(states(kind, vendor_id), kind, vendor_id)


def on_since(kind: str, vendor_id: int | None = None) -> datetime.datetime | None:
    """Since when it has been on without a break: a changed limit replaces the
    approval, but doesn't turn it off."""
    start = None
    for s in StandingApprovalStep.objects.filter(
        approval__kind=kind, approval__vendor_id=vendor_id, step__in=[Step.APPROVED, Step.ENDED]
    ).order_by("pk"):
        if s.step == Step.APPROVED:
            start = start or s.at
        elif s.how != How.REPLACED:
            start = None
    return start


def still(approval_id: int) -> bool:
    """Whether this very approval is still in force."""
    row = StandingApproval.objects.filter(pk=approval_id).first()
    return row is not None and state(row).status == IN_FORCE


def same(st: State) -> bool:
    """Whether ``st`` is in force with the same limits as when it was read."""
    row = StandingApproval.objects.get(pk=st.approval.pk)  # its steps read again
    now = state(row)
    return now.status == IN_FORCE and now.limits == st.limits


def hold(st: State) -> bool:
    """``same`` in the transaction that saves an action: turning it off or changing it
    waits for that transaction, or comes first."""
    lock_kind(st.approval.kind)
    return same(st)


def refuse_own(actor, spec: Spec, action: str, request, vendor) -> None:
    """D65, before any transaction so the audit record stays."""
    if spec.refuse:
        named = {"vendor": vendor} if spec.per_vendor else {}
        import_string(spec.refuse)(actor, action, request, **named)


def _pairs(numbers: dict) -> str:
    return ",".join(f"{k}={v}" for k, v in sorted(numbers.items()))


def _add(approval, step, *, actor, request, how="", note="", values=None) -> None:
    StandingApprovalStep.objects.create(
        approval=approval, step=step, by=actor, how=how, note=note, values=values or {}
    )
    record_event(
        "standing.step",
        actor=actor,
        request=request,
        target=approval,
        metadata={
            "kind": approval.kind,
            "step": str(step),
            "how": how,
            "values": _pairs(values or {}),
        },
    )


def lock_kind(kind: str) -> None:
    lock("operations_standing", kind)


def _spec(kind: str) -> Spec:
    if kind not in SPECS:
        raise StandingError("Choose the automation from the list.")
    return SPECS[kind]


def checked(spec: Spec, limits: dict) -> dict:
    out = {}
    for x in spec.limits:
        value = limits.get(x.key)
        if value is None:
            if x.required:
                raise StandingError(f"Enter: {x.label.lower()}.")
            continue
        if not isinstance(value, int) or not x.least <= value <= MOST:
            low = "above zero" if x.least else "of zero or more"
            raise StandingError(f"{x.label}: enter a number {low}.")
        if x.unit == "percent" and value > 100:
            raise StandingError(f"{x.label}: enter 100% or less.")
        out[x.key] = value
    if spec.check:
        import_string(spec.check)(out)
    return out


def _carried(spec: Spec, on: State, limits: dict) -> dict:
    """The tolerances an officer set, kept when the approval is replaced: a new
    one never puts them back to the maximum by itself."""
    return {
        x.key: min(on.tolerances[x.key], limits[x.key])
        for x in spec.limits
        if x.tolerance and x.key in limits and x.key in on.tolerances
    }


def _tightens(spec: Spec, on: State, category, limits: dict) -> bool:
    """The change only narrows what is approved already, and what counts now: no
    second person."""
    old = on.approval
    if old.category_id != (category.pk if category else None):
        return False
    if spec.loosens is not None:
        loosens = spec.loosens
        if isinstance(loosens, str):
            loosens = import_string(loosens)
        counts = {**limits, **_carried(spec, on, limits)}
        return not loosens(old.limits, limits) and not loosens(on.limits, counts)
    return set(old.limits) <= set(limits) and all(limits[k] <= old.limits[k] for k in old.limits)


def propose(
    kind: str,
    *,
    limits: dict | None = None,
    category_id=None,
    vendor=None,
    actor,
    request=None,
) -> StandingApproval:
    """A board member turns an automation on, or changes it. The one in force stays
    until this one is approved; a change that only lowers its limits counts at once."""
    from core import approval_rules
    from operations import standing_start

    spec = _spec(kind)
    require(actor, spec.permission)
    if spec.per_vendor != (vendor is not None):
        raise StandingError("Choose the vendor.")
    category = None
    if spec.expense_line:
        category = ExpenseCategory.objects.filter(pk=category_id or 0, active=True).first()
        if category is None:
            raise StandingError("Choose the expense line.")
    limits = checked(spec, limits or {})
    refusal = import_string(spec.not_ready)() if spec.not_ready else ""
    # One that is on but can't work now can still have its limits lowered.
    if refusal and in_force(kind, vendor.pk if vendor is not None else None) is None:
        raise StandingError(refusal)
    refuse_own(actor, spec, "standing_propose", request, vendor)
    alone = approval_rules.alone(spec.rule, actor, request)
    vendor_id = vendor.pk if vendor is not None else None
    with transaction.atomic():
        lock_kind(kind)
        now = states(kind, vendor_id)
        on = next((s for s in now if s.status == IN_FORCE), None)
        if on is not None and on.from_start and standing_start.held(spec):
            on = None  # it no longer counts: nothing to lower
        same = (
            on is not None
            and on.approval.limits == limits
            and on.approval.category_id == (category.pk if category else None)
        )
        # The same limits with other people behind them is no lowering: it needs their approval.
        # One the portal started has nobody behind it: for one that spares an approver, the
        # board may still give that approval.
        if on is not None and on.from_start:
            others = same and spec.rule == ONE_APPROVER_RULE
        else:
            others = same and (on.alone or actor not in on.people)
        tighter = on is not None and not others and _tightens(spec, on, category, limits)
        for st in now:
            if st.status == WAITING:  # the newest proposal replaces it
                _add(st.approval, Step.DECLINED, actor=actor, request=request, how=How.REPLACED)
        if same and not others:
            raise StandingError("Nothing was changed.")
        row = StandingApproval.objects.create(
            kind=kind, vendor=vendor, category=category, limits=limits, proposed_by=actor
        )
        record_event(
            "standing.proposed",
            actor=actor,
            request=request,
            target=row,
            metadata={
                "kind": kind,
                "vendor_id": vendor_id,
                "category_id": category.pk if category else None,
                "limits": _pairs(limits),
            },
        )
        if tighter:
            record_approval(row, actor, request, how=How.LOWERED)
        elif alone:
            approval_rules.record_alone(
                spec.rule, actor, request, "standing.approve", row, basis=alone
            )
            record_approval(row, actor, request, how=How.ALONE)
    return row


def record_approval(row: StandingApproval, actor, request, *, how: str) -> None:
    from operations import standing_start

    carried, was_on = {}, False
    for st in states(row.kind, row.vendor_id):
        if st.status == IN_FORCE:
            # One the portal started that no longer counts was off already.
            was_on = not (st.from_start and standing_start.held(st.spec))
            _add(st.approval, Step.ENDED, actor=actor, request=request, how=How.REPLACED)
            carried = _carried(SPECS[row.kind], st, row.limits)
    _add(row, Step.APPROVED, actor=actor, request=request, how=how)
    if carried:
        _add(row, Step.SET, actor=actor, request=request, how=How.LOWERED, values=carried)
    if not was_on:
        tell_switch([row], "on", actor)


# In a batch (``telling_once``) the rows wait here for one email.
_batch: ContextVar[list | None] = ContextVar("standing_batch", default=None)


@contextmanager
def telling_once(actor):
    """Several switched on together: the board gets one email, not one each."""
    rows: list[StandingApproval] = []
    token = _batch.set(rows)
    try:
        yield
    finally:
        _batch.reset(token)
    if rows:
        tell_switch(rows, "on", actor)


def title(row: StandingApproval) -> str:
    return SPECS[row.kind].title + (f": {row.vendor.name}" if row.vendor else "")


def tell_switch(rows: list[StandingApproval], way: str, actor) -> None:
    """The board hears of every automation switched on or off (#702). ``actor`` None:
    on from the start."""
    from core import delayed

    batch = _batch.get()
    if batch is not None and way == "on":
        batch.extend(rows)
        return
    names = [f"* {title(r)}: {SPECS[r.kind].does}" if way == "on" else title(r) for r in rows]
    what = "An automation was" if len(rows) == 1 else f"{len(rows)} automations were"
    if actor is None and way == "off":
        said = (
            "The portal had started this by itself. The board has since chosen the High "
            "security level, or a rule that wants another board member, so it is off:"
        )
    elif actor is None:
        said = "From now on the portal does this by itself. The board can turn any of it off."
    else:
        said = f"{delayed.name(actor)} turned {way}:"
    end = (
        "Any board member can turn it off, or lower a limit, at once."
        if way == "on"
        else "People do this work again until it is turned back on."
    )
    where = f"#{rows[0].kind}" if len(rows) == 1 else ""
    delayed.tell_board(
        f"{what} turned {way}",
        "\n".join([said, "", *names, "", end]),
        f"{reverse('automations')}{where}",
    )


def _get(approval_id) -> StandingApproval:
    row = StandingApproval.objects.filter(pk=approval_id or 0).first()
    if row is None or row.kind not in SPECS:
        raise StandingError("That approval is no longer there.")
    return row


def approve(approval_id, *, actor, request=None) -> StandingApproval:
    """A board member other than the proposer approves it."""
    from core import approval_rules

    row = _get(approval_id)
    spec = SPECS[row.kind]
    require(actor, spec.permission)
    if state(row).status != WAITING:
        raise StandingError("This is already decided.")
    if row.category is not None and not row.category.active:
        raise StandingError("Its expense line is no longer used. Propose it again.")
    refuse_own(actor, spec, "standing_approve", request, row.vendor)
    alone = ""
    if row.proposed_by_id == actor.pk:
        alone = approval_rules.finish_alone(
            spec.rule,
            actor,
            request,
            words="A different board member must approve what you proposed.",
            error=StandingError,
            started_at=row.proposed_at,
        )
    else:
        approval_rules.require_fresh(spec.rule, request, error=StandingError)
    with transaction.atomic():
        lock_kind(row.kind)
        if state(_get(row.pk)).status != WAITING:
            raise StandingError("This is already decided.")
        if alone:
            approval_rules.record_alone(
                spec.rule, actor, request, "standing.approve", row, basis=alone
            )
        record_approval(row, actor, request, how=How.ALONE if alone else How.SECOND)
    return row


def stop(approval_id, *, seen: str = "", actor, request=None) -> str:
    """Decline (or withdraw) a waiting one, or turn off the one in force: which it
    was. ``seen``: which of the two the person's page showed. Every board member's
    (``STOP_PERMISSION``), whoever may turn one on."""
    row = _get(approval_id)
    require(actor, STOP_PERMISSION)
    with transaction.atomic():
        lock_kind(row.kind)
        row = _get(approval_id)
        was = state(row).status
        if was == OVER:
            raise StandingError("This has already ended.")
        if seen and seen != was:
            raise StandingError("It was approved meanwhile. Turn it off instead, if you want to.")
        step = Step.DECLINED if was == WAITING else Step.ENDED
        _add(row, step, actor=actor, request=request)
        if was == IN_FORCE:
            tell_switch([row], "off", actor)
    return was


def end_by_themselves(rows: list[StandingApproval]) -> None:
    """Those the portal started and the board's own choices rule out now
    (``standing_start.held``). In the caller's transaction, under its locks."""
    for row in rows:
        _add(row, Step.ENDED, actor=None, request=None)
    if rows:
        tell_switch(rows, "off", None)


def may_set_tolerances(st: State, user) -> bool:
    """For the page: ``set_tolerances`` decides."""
    return (
        st.status == IN_FORCE
        and any(x.tolerance and x.key in st.approval.limits for x in st.spec.limits)
        and can(user, SET_PERMISSION, matter=_matter(st.approval))
        and not _interested(st.approval, user)
    )


def _interested(row: StandingApproval, user) -> bool:
    """The vendor has the user's name or email address, or its disclosure names them; the
    same for the mail service of those that mail."""
    from operations.services import own_interest

    if SPECS[row.kind].mails:
        from comms import auto_mail

        return auto_mail.own_interest(user)

    matter = _matter(row)
    return matter is not None and bool(own_interest(user, matter))


def _matter(row: StandingApproval):
    """What a conflict of interest is judged on: the vendor's bills."""
    from operations.models import Invoice

    return Invoice(vendor=row.vendor) if row.vendor is not None else None


def set_tolerances(approval_id, values: dict, *, actor, request=None) -> State:
    """The Treasurer or the President (Board permissions) sets the tolerances, up
    to the maximums the board approved. Counts at once; the board is told."""
    row = _get(approval_id)
    spec = SPECS[row.kind]
    require(actor, SET_PERMISSION, matter=_matter(row), request=request)
    refuse_own(actor, spec, "standing_set", request, row.vendor)
    mine = [x for x in spec.limits if x.tolerance and x.key in row.limits]
    if not mine:
        raise StandingError("This automation has no tolerance to set.")
    wanted = {}
    for x in mine:
        value = values.get(x.key)
        if not isinstance(value, int) or value < x.least:
            raise StandingError(f"Enter: {x.label.lower()}.")
        if value > row.limits[x.key]:
            raise StandingError(
                f"{x.label}: the board approved at most {x.words(row.limits[x.key])}. Going "
                "above it needs the board's approval."
            )
        wanted[x.key] = value
    with transaction.atomic():
        lock_kind(row.kind)
        now = state(_get(row.pk))
        if now.status != IN_FORCE:
            raise StandingError("This is no longer in force.")
        if {k: now.limits[k] for k in wanted} == wanted:
            return now
        _add(row, Step.SET, actor=actor, request=request, values=wanted)
        _tell_tolerances(row, mine, now.limits, wanted, actor)
    return state(_get(row.pk))


def _tell_tolerances(row, mine, before: dict, after: dict, actor) -> None:
    from core import delayed

    lines = [
        f"{x.label}: {x.words(after[x.key])} (was {x.words(before[x.key])}; the board approved at "
        f"most {x.words(row.limits[x.key])})"
        for x in mine
    ]
    delayed.tell_board(
        "An automation's tolerance was changed",
        "\n".join(
            [f"{delayed.name(actor)} set it for this automation.", "", title(row), *lines, ""]
        )
        + "\nAny board member can turn the automation off.",
        f"{reverse('automations')}#{row.kind}",
    )


def resolution_note(note: str) -> str:
    """Which board resolution it is, as typed."""
    note = " ".join((note or "").split())[:300]
    if len(note) < 5:
        raise StandingError("Give the resolution's number or date, such as Resolution 2027-02.")
    return note


def cite(approval_id, *, note: str, actor, request=None) -> StandingApproval:
    """Add the board resolution that covers a standing approval, such as one set
    by one person before there was a second board member."""
    row = _get(approval_id)
    require(actor, SPECS[row.kind].permission)
    note = resolution_note(note)
    with transaction.atomic():
        lock_kind(row.kind)
        if state(_get(row.pk)).status != IN_FORCE:
            raise StandingError("This is no longer in force.")
        _add(row, Step.CITED, actor=actor, request=request, note=note)
    return row


def decidable(st: State, user) -> bool:
    """Whether ``user`` gets the Approve button of a waiting one."""
    from core import approval_rules

    return (
        st.status == WAITING
        and can(user, st.spec.permission)
        and not _interested(st.approval, user)
        and approval_rules.decide_offered(
            st.spec.rule, user, st.approval.proposed_by_id, started_at=st.approval.proposed_at
        )
    )


def my_items(user) -> list:
    """The standing approvals waiting for another board member."""
    from core.my_items import Item
    from operations import standing_together

    if not any(can(user, p) for p in {s.permission for s in SPECS.values()}):
        return []
    mine = [s for s in request_cache.remember("standing_states", states) if decidable(s, user)]
    together = [s for s in mine if s.approval.kind in standing_together.KINDS]
    out = []
    if len(together) > 1:
        out.append(
            Item(
                "Automations",
                f"Approve {len(together)} automations together",
                "A board member proposed them. One approval counts for all of them.",
                reverse("automations_together"),
                "warning",
            )
        )
        mine = [s for s in mine if s not in together]
    return out + [
        Item(
            "Automations",
            f"Approve the portal {st.spec.asks}"
            + (f" for {st.approval.vendor.name}" if st.approval.vendor else ""),
            "A board member proposed it. Nothing changes until another one approves.",
            reverse("automations") + f"#{st.approval.kind}",
            "warning",
        )
        for st in mine
    ]


from operations import standing_specs  # noqa: E402, F401  the automations themselves
