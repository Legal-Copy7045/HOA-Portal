"""Renewal and expiry tracking (D72).

The association is self-managed, so nobody professional watches its
renewals. Three kinds of item are tracked, each with a deadline:

* the association's own insurance policies (``InsurancePolicy``): the end of
  the term, unless a later term has been recorded as its renewal;
* vendors' insurance certificates: vendor onboarding's expiry (D79), else
  the vendor's ``insurance_expires_on`` (set by each new
  ``VendorCertificate``), for active vendors;
* active contracts with an end date: for a contract that renews by itself
  (``ContractTerms.renewal == auto``) the last day to give notice of
  cancellation (end less ``notice_days``); otherwise the end itself. Once a
  self-renewing contract's end passes without a decision to cancel, the next
  term (``renews_for_months``) is tracked.

From rule ``renewals.*_days`` before its deadline an item is on the board's
My items and the Renewals page; past it, it is flagged red ("expired").
The board gets one email per item and threshold (the rule's days, then 30,
7 and on the day), recorded in append-only ``RenewalReminder`` rows so a
threshold is never mailed twice. A contract's term is settled by a board
decision (``RenewalDecision``: renew, cancel or let it end; never the
manager); a policy by recording its next term; a certificate by recording
a new one.

Recording (policies, certificates, contract terms) is data entry: board or
manager (``renewals.record``). Every document attached becomes a version in
the document library (category Insurance or Contracts, board only), so the
retention schedule (documents/retention.py) applies to it.
"""

from __future__ import annotations

import calendar
import datetime
from dataclasses import dataclass

from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from community.rules import rule
from core.policy import SYSTEM, require
from core.scoping import system_access
from documents import services
from documents.models import (
    Category,
    ContractTerms,
    InsurancePolicy,
    PolicyKind,
    RenewalChoice,
    RenewalDecision,
    RenewalReminder,
    RenewalSetAside,
    RenewalType,
    SetAsideAction,
    VendorCertificate,
    Visibility,
)

POLICY, VENDOR, CONTRACT = "policy", "vendor", "contract"
RULES = {
    POLICY: "renewals.insurance_reminder_days",
    VENDOR: "renewals.vendor_certificate_reminder_days",
    CONTRACT: "renewals.contract_notice_lead_days",
}
# Emails after the first reminder: this many days before the deadline.
THRESHOLDS = (30, 7, 0)


class RenewalError(ValueError):
    pass


def reminder_days(kind: str) -> int:
    return int(rule(RULES[kind]) or 0)


def add_months(day: datetime.date, months: int) -> datetime.date:
    month = day.month - 1 + months
    year, month = day.year + month // 12, month % 12 + 1
    return datetime.date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


@dataclass
class Renewal:
    kind: str
    obj: object
    title: str
    what: str  # "Policy ends", "Certificate expires", ...
    deadline: datetime.date
    days: int  # reminder window (rule)
    url: str
    today: datetime.date
    term_ends_on: datetime.date | None = None  # contracts
    decision: RenewalDecision | None = None
    # WD-BOARD-001 (0.68.0): the latest "handled" or "snooze" for this
    # deadline, if any (RenewalSetAside).
    set_aside: RenewalSetAside | None = None

    @property
    def days_left(self) -> int:
        return (self.deadline - self.today).days

    @property
    def handled(self) -> bool:
        return self.set_aside is not None and self.set_aside.action == SetAsideAction.HANDLED

    @property
    def snoozed(self) -> bool:
        return (
            self.set_aside is not None
            and self.set_aside.action == SetAsideAction.SNOOZE
            and self.set_aside.until > self.today
        )

    @property
    def expired(self) -> bool:
        return self.decision is None and not self.handled and self.deadline < self.today

    @property
    def due(self) -> bool:
        """In the reminder window (or past the deadline) and not settled,
        handled or snoozed."""
        return (
            self.decision is None
            and not self.handled
            and not self.snoozed
            and self.days_left <= self.days
        )

    @property
    def may_set_aside(self) -> bool:
        """Past its deadline (or due) and not settled: it can be marked
        handled or snoozed."""
        return self.decision is None and not self.handled and self.days_left <= self.days

    @property
    def tone(self) -> str:
        if self.expired:
            return "danger"
        return "warning" if self.due else "success"

    @property
    def status(self) -> str:
        if self.decision is not None:
            return f"Decided: {self.decision.get_decision_display().lower()}"
        if self.handled:
            return "Handled"
        if self.snoozed:
            from core.dates import short_date

            return f"Snoozed until {short_date(self.set_aside.until)}"
        if self.expired:
            return "Expired" if self.kind != CONTRACT else "Deadline passed"
        if self.days_left == 0:
            return "Due today"
        if self.due:
            return f"Due in {self.days_left} day{'s' if self.days_left != 1 else ''}"
        return "Current"

    @property
    def key(self) -> tuple[str, int]:
        return (self.kind, self.obj.pk)


# --- What is tracked ----------------------------------------------------------------------


def _policies(today) -> list[Renewal]:
    days = reminder_days(POLICY)
    out = []
    for p in InsurancePolicy.objects.filter(renewed_by__isnull=True):
        out.append(
            Renewal(
                POLICY,
                p,
                f"{p.get_kind_display()} insurance ({p.carrier})",
                "Policy ends",
                p.ends_on,
                days,
                reverse("renewal_policy", args=[p.pk]),
                today,
            )
        )
    return out


def vendor_coi_expiry(vendor) -> datetime.date | None:
    """The day the vendor's certificate of insurance expires, or None when
    none is on file. The one place renewals reads it: vendor onboarding's
    ``coi_expires_on`` (D79), which falls back to the vendor's own
    ``insurance_expires_on`` for vendors older than onboarding (and takes the
    later of the two, so a certificate recorded here after onboarding counts)."""
    from operations import vendor_onboarding

    expires = vendor_onboarding.coi_expires_on(vendor)
    return expires if expires is not None else vendor.insurance_expires_on


def _vendors(today) -> list[Renewal]:
    from operations.models import Vendor

    days = reminder_days(VENDOR)
    out = []
    for v in Vendor.objects.filter(active=True):
        expires = vendor_coi_expiry(v)
        if expires is None:
            continue
        out.append(
            Renewal(
                VENDOR,
                v,
                f"{v.name}: insurance certificate",
                "Certificate expires",
                expires,
                days,
                reverse("renewal_vendor", args=[v.pk]),
                today,
            )
        )
    return out


def contract_term(contract, terms: ContractTerms | None, today, decisions: dict) -> tuple:
    """(term end, deadline, decision) of the contract's current term."""
    end = contract.ends_on
    auto = terms is not None and terms.renewal == RenewalType.AUTO
    if auto and terms.renews_for_months:
        # A term that passed without a decision to cancel renewed by itself.
        for _ in range(600):
            decision = decisions.get((contract.pk, end))
            if end >= today or (decision is not None and decision.decision != RenewalChoice.RENEW):
                break
            end = add_months(end, terms.renews_for_months)
    deadline = end - datetime.timedelta(days=terms.notice_days) if auto else end
    return end, deadline, decisions.get((contract.pk, end))


def _contracts(today) -> list[Renewal]:
    from operations.models import Contract

    days = reminder_days(CONTRACT)
    contracts = list(
        Contract.objects.filter(state="active", ends_on__isnull=False).select_related("vendor")
    )
    terms = {t.contract_id: t for t in ContractTerms.objects.filter(contract__in=contracts)}
    decisions = {
        (d.contract_id, d.term_ends_on): d
        for d in RenewalDecision.objects.filter(contract__in=contracts)
    }
    out = []
    for c in contracts:
        t = terms.get(c.pk)
        end, deadline, decision = contract_term(c, t, today, decisions)
        if decision is not None and end < today:
            continue  # decided, and that term is over
        auto = t is not None and t.renewal == RenewalType.AUTO
        out.append(
            Renewal(
                CONTRACT,
                c,
                f"{c.vendor.name}: {c.title}",
                "Notice to cancel due" if auto and t.notice_days else "Contract ends",
                deadline,
                days,
                reverse("renewal_contract", args=[c.pk]),
                today,
                term_ends_on=end,
                decision=decision,
            )
        )
    return out


def tracked(today: datetime.date | None = None) -> list[Renewal]:
    """Every tracked item, soonest deadline first."""
    today = today or timezone.localdate()
    with system_access("renewals: tracked items"):
        items = _policies(today) + _vendors(today) + _contracts(today)
        latest: dict = {}
        # Only an item due or past due can have been set aside (its deadline
        # is part of the key): no query at all while nothing is due.
        if any(r.may_set_aside for r in items):
            for row in RenewalSetAside.objects.order_by("at", "id"):
                latest[(row.kind, row.object_id, row.deadline)] = row
    for r in items:
        r.set_aside = latest.get((r.kind, r.obj.pk, r.deadline))
    return sorted(items, key=lambda r: (r.decision is not None, r.deadline, r.title))


SNOOZE_DAYS = (30, 60, 90)


def set_aside(
    kind: str,
    object_id: int,
    deadline: datetime.date,
    *,
    action: str,
    note: str = "",
    days: int | None = None,
    actor,
    request=None,
) -> RenewalSetAside:
    """WD-BOARD-001 (0.68.0): mark a due renewal handled (dealt with outside
    the portal; a note says how) or snooze it for 30, 60 or 90 days, so it
    stops filling My items and the reminder emails. Board or manager
    (``renewals.record``); a contract term marked handled is the board's
    (``renewals.decide``), as its decision is, and so is snoozing one: a
    snoozed notice-to-cancel deadline can pass unseen, so the manager may not
    (security review 0.68.0 EXP-001). A snooze is not extended while it runs
    (EXP-002). Append-only, audited."""
    require(actor, "renewals.record")
    if action not in SetAsideAction.values:
        raise RenewalError("Choose handled or snooze.")
    if kind == CONTRACT:
        require(actor, "renewals.decide")
    item = next(
        (
            r
            for r in tracked()
            if r.kind == kind and r.obj.pk == object_id and r.deadline == deadline
        ),
        None,
    )
    if item is None or not item.may_set_aside:
        raise RenewalError("This renewal is not waiting any more.")
    if action == SetAsideAction.SNOOZE and item.snoozed:
        raise RenewalError("This renewal is already snoozed.")
    note = " ".join((note or "").split())[:300]
    until = None
    if action == SetAsideAction.HANDLED:
        if not note:
            raise RenewalError("Add a note saying how it was handled.")
    else:
        if days not in SNOOZE_DAYS:
            raise RenewalError("Snooze for 30, 60 or 90 days.")
        until = timezone.localdate() + datetime.timedelta(days=days)
    with transaction.atomic():
        row = RenewalSetAside.objects.create(
            kind=kind,
            object_id=object_id,
            deadline=deadline,
            action=action,
            until=until,
            note=note,
            by=actor,
        )
        record_event(
            "renewals.set_aside",
            actor=_actor(actor),
            request=request,
            target=row,
            metadata={
                "kind": kind,
                "object_id": object_id,
                "deadline": deadline.isoformat(),
                "action": action,
                "until": until.isoformat() if until else "",
            },
        )
    return row


def due(today: datetime.date | None = None) -> list[Renewal]:
    return [r for r in tracked(today) if r.due]


def _left_for_people(items: list[Renewal], today, *, my_items: bool = False) -> list[Renewal]:
    """Without the vendors' certificates the portal asks for by itself
    (D-VENDOR-CHASE); the Renewals page still lists them. ``my_items``: nor those it
    gave up on, which have their own line there."""
    if not any(r.kind == VENDOR for r in items):
        return items
    from operations import vendor_chase

    asked = vendor_chase.handled_vendors(today, with_unanswered=my_items)
    return [r for r in items if r.kind != VENDOR or r.obj.pk not in asked]


def overdue_count(today: datetime.date | None = None) -> int:
    """Items past their deadline with nothing recorded (a policy not renewed,
    a certificate not replaced, a contract term not decided). For a health
    check line (the monitoring work may use it)."""
    return sum(1 for r in tracked(today) if r.expired)


def current_policy(kind: str = PolicyKind.GENERAL_LIABILITY, on=None) -> InsurancePolicy | None:
    on = on or timezone.localdate()
    return (
        InsurancePolicy.objects.filter(kind=kind, starts_on__lte=on, ends_on__gte=on)
        .order_by("-starts_on", "-id")
        .first()
    )


def resale_insurance(profile) -> tuple[int | None, str]:
    """(liability coverage in cents, carrier) for the resale certificate
    (68 Pa.C.S. § 5407): the general liability each-occurrence line of a
    policy in force (D205: a package policy's too), else the current general
    liability policy's limit, else the amounts typed on Letters and
    certificates."""
    from documents import insurance
    from documents.models import LineKind

    for p in insurance.in_force():
        for line in p.coverage_lines.all():
            if line.kind == LineKind.GL_OCCURRENCE and line.limit_cents:
                return line.limit_cents, p.carrier
    policy = current_policy()
    if policy is not None:
        return policy.coverage_cents, policy.carrier
    return profile.resale_insurance_cents, profile.resale_insurance_company


# --- My items and reminder emails -----------------------------------------------------------


def my_items(user, today=None) -> list:
    from core import policy
    from core.dates import short_date
    from core.my_items import Item

    if not policy.can(user, "renewals.record"):
        return []
    items = tracked(today)
    # D205: the insurance check only once a policy is recorded (every policy
    # chain ends in a tracked term), so a board page without one pays no query.
    any_policy = any(r.kind == POLICY for r in items)
    out = _insurance_gap_items(user, today) if any_policy else []
    # WD-BOARD-016: a contract's renewal is the board's to decide; staff who
    # record renewals but never decide (the manager) prepare it for the board.
    decides = policy.can(user, "renewals.decide")
    ready = _left_for_people([r for r in items if r.due], today, my_items=True)
    for r in ready:
        verb = {
            POLICY: "Renew the policy or record the next term",
            VENDOR: "Ask the vendor for a new certificate",
            CONTRACT: (
                "Decide: renew, cancel or let it end"
                if decides
                else "Prepare for the board: the terms and any quotes, so the board can "
                "renew, cancel or let it end"
            ),
        }[r.kind]
        when = "was" if r.expired else "is"
        tone = "danger" if r.expired else "warning"
        if r.kind == CONTRACT and not decides:
            tone = "info"
        out.append(
            Item(
                "Renewals",
                f"{r.title}: {r.what.lower()} {short_date(r.deadline)}",
                f"{verb} (deadline {when} {short_date(r.deadline)})",
                r.url,
                tone,
                r.deadline,
                nav="renewals",
                icon="shield",
            )
        )
    return out


def _insurance_gap_items(user, today=None) -> list:
    """D205, advisory since the owner's 2026-12-13 simplification: for the
    board, an info line for each minimum the board noted that the policies
    in force fall below (the fidelity formula against the current reserve
    balance included); nothing for an empty minimum and never a danger item.
    When required coverage has lapsed, the task to notify every owner
    (§ 5312(c), the statute's own notice duty) with a draft letter in Paper
    mail (never sent by itself). Nothing before the first policy is
    recorded. Shown while each lasts."""
    from core import policy
    from core.my_items import Item
    from documents import insurance

    if not policy.can(user, "renewals.decide"):
        return []
    today = today or timezone.localdate()
    chk = insurance.check(today)
    if not chk.any_policy:
        return []
    page = reverse("renewals") + "#insurance-requirements"
    out = []
    for r in chk.below:
        out.append(
            Item(
                "Renewals",
                f"{insurance.BELOW}: {r.label}",
                f"You noted {r.needed}; on file: {r.found}. Worth a word with the agent at "
                "renewal, or change the minimum if it no longer applies.",
                page,
                "info",
                today,
                nav="renewals",
                icon="shield",
            )
        )
    step = insurance.lapse_step(chk, today) if policy.can(user, "mail.print") else None
    words = " and ".join(insurance.LAPSE_WORDS[c] for c, _d in chk.lapsed)
    if step is not None and step.notify:
        # § 5312(c): open until the letter to every owner is marked mailed.
        if step.waiting_mailing is not None:
            detail = (
                f"The letter to every owner is prepared in Paper mail (mailing "
                f"#{step.waiting_mailing}): print it and mark it mailed. This task closes then."
            )
            url = reverse("paper_mail_detail", args=[step.waiting_mailing])
        else:
            detail = (
                f"The association's {words} is not in force. Every owner is to be told "
                "promptly by hand delivery or prepaid U.S. mail: a draft letter to every owner "
                "is ready in Paper mail to check, change and print. Nothing is sent by itself."
            )
            url = reverse("paper_mail_new") + "?notice=insurance_lapse&everyone=1"
        out.append(
            Item(
                "Renewals",
                "Notify all owners (§ 5312(c))",
                detail,
                url,
                "warning",
                today,
                nav="renewals",
                icon="shield",
            )
        )
    elif step is not None and step.still_missing:
        out.append(
            Item(
                "Renewals",
                "Coverage still missing",
                f"Owners were told on {step.mailed_on:%B} {step.mailed_on.day}, "
                f"{step.mailed_on.year} (mailing #{step.mailed_mailing}) and the association's "
                f"{words} is still not in force. Record the new policy under Renewals; no new "
                "letter is needed.",
                page,
                "warning",
                today,
                nav="renewals",
                icon="shield",
            )
        )
    return out


def thresholds(days: int) -> list[int]:
    return sorted({days, *(t for t in THRESHOLDS if t <= days)}, reverse=True)


def _subject(fresh) -> str:
    """The first (soonest) renewal by name and date, and how many more."""
    from core.dates import short_date

    first, _t = min(fresh, key=lambda pair: pair[0].deadline)
    more = len(fresh) - 1
    tail = f" (+{more} more)" if more else ""
    return f"Renewal due {short_date(first.deadline)}: {first.title}{tail}"[:200]


def _reference(r: Renewal) -> str:
    return f"{r.kind}~{r.obj.pk}~{r.deadline}"


def reminder_needed(args, user=None) -> bool:
    """Whether one of these is still to be renewed by its date (``core.reminders``): not
    renewed, decided, handled or snoozed since."""
    today = timezone.localdate()
    waiting = [r for r in tracked(today) if r.decision is None and not r.handled and not r.snoozed]
    return bool({_reference(r) for r in _left_for_people(waiting, today)} & set(args))


def send_reminders(today: datetime.date | None = None) -> int:
    """Email the board about items that crossed a threshold since the last
    email (one email per run, one reminder per item and threshold)."""
    from django.conf import settings

    from comms import board_notice
    from core import reminders
    from core.dates import short_date

    today = today or timezone.localdate()
    fresh = []
    for r in _left_for_people(due(today), today):
        crossed = [t for t in thresholds(r.days) if r.days_left <= t]
        if not crossed:
            continue
        threshold = min(crossed)
        with system_access("renewal reminders"):
            exists = RenewalReminder.objects.filter(
                kind=r.kind, object_id=r.obj.pk, deadline=r.deadline, threshold=threshold
            ).exists()
        if not exists:
            fresh.append((r, threshold))
    if not fresh:
        return 0
    lines = "\n".join(
        f"- {r.title}: {r.what.lower()} {short_date(r.deadline)}"
        + (
            " (passed)"
            if r.expired
            else f" (in {r.days_left} day{'s' if r.days_left != 1 else ''})"
            if r.days_left
            else " (today)"
        )
        for r, _t in fresh
    )
    body = (
        f"These renewals need the board:\n\n{lines}\n\n"
        "What to do: renew each one (or record that it is not being renewed) before its date. "
        f"You can do that on the Renewals "
        f"page:\n{settings.PORTAL_BASE_URL}{reverse('renewals')}\n\n-- \n"
        f"{settings.SITE_NAME}"
    )
    with transaction.atomic():
        for r, threshold in fresh:
            try:
                with transaction.atomic():
                    RenewalReminder.objects.create(
                        kind=r.kind, object_id=r.obj.pk, deadline=r.deadline, threshold=threshold
                    )
            except IntegrityError:
                continue  # another worker sent it a moment ago
        record_event("renewals.reminders_sent", actor=None, metadata={"items": len(fresh)})
        # Kept with the reminder's record, and tried again until it goes.
        board_notice.record(
            _subject(fresh),
            body,
            area="Renewals",
            due=min(r.deadline for r, _t in fresh),
            reminder=reminders.ref("renewals", *(_reference(r) for r, _t in fresh)),
        )
    return len(fresh)


# --- Recording ---------------------------------------------------------------------------


def _actor(actor):
    return None if actor is SYSTEM else actor


def _attach(*, existing_document, file, title, category, dated_on, note, actor, request):
    """The library document holding this file: a new version of the earlier
    document when there is one (so the older file is "superseded"), else a
    new board-only document."""
    if file is None:
        return existing_document
    if existing_document is not None:
        services.add_version(existing_document, file=file, note=note, actor=actor, request=request)
        return existing_document
    return services.create_document(
        title=title[:200],
        category=category,
        visibility=Visibility.BOARD,
        file=file,
        dated_on=dated_on,
        actor=actor,
        request=request,
    )


POLICY_FIELDS = (
    "kind",
    "carrier",
    "policy_number",
    "coverage_cents",
    "aggregate_cents",
    "deductible_cents",
    "premium_cents",
    "starts_on",
    "ends_on",
    "notes",
)


def _details(fields: dict) -> dict:
    """D205: the policy-level details among ``fields``, checked."""
    from documents import insurance

    try:
        return insurance.clean_details(fields)
    except insurance.InsuranceError as exc:
        raise RenewalError(str(exc)) from exc


def _coverage(parts, lines):
    """D205: the coverage parts and lines, checked (None: not given)."""
    from documents import insurance

    if parts is None and lines is None:
        return None
    try:
        return insurance.clean_coverage(parts or [], lines or [])
    except insurance.InsuranceError as exc:
        raise RenewalError(str(exc)) from exc


def _check_policy(fields: dict) -> None:
    if fields["kind"] not in PolicyKind.values:
        raise RenewalError("Choose the type of policy.")
    if not (fields.get("carrier") or "").strip():
        raise RenewalError("Enter the insurance company.")
    if not fields.get("coverage_cents") or fields["coverage_cents"] <= 0:
        raise RenewalError("Enter the coverage amount.")
    if fields["ends_on"] <= fields["starts_on"]:
        raise RenewalError("The policy must end after it starts.")


def record_policy(
    *,
    actor,
    request=None,
    renews: InsurancePolicy | None = None,
    file=None,
    document=None,
    parts: list | None = None,
    lines: list | None = None,
    **fields,
) -> InsurancePolicy:
    """Record a policy term (or the next term of ``renews``). ``document``: a
    library document already holding this term's file (D199: a declarations
    page that filled in an earlier policy), linked when no file is given.
    D205: the declarations page's details among ``fields``, and its coverage
    ``parts`` and ``lines`` (rows as ``documents.insurance.clean_coverage``
    takes them)."""
    require(actor, "renewals.record")
    details = _details(fields)
    coverage = _coverage(parts, lines)
    fields = {k: fields.get(k) for k in POLICY_FIELDS}
    fields["carrier"] = (fields["carrier"] or "").strip()[:200]
    fields["policy_number"] = (fields["policy_number"] or "").strip()[:60]
    fields["notes"] = fields["notes"] or ""
    if renews is not None:
        fields["kind"] = renews.kind
    _check_policy(fields)
    with services.keeps_infected(actor, request), transaction.atomic():
        if renews is not None:
            renews = InsurancePolicy.objects.select_for_update().get(pk=renews.pk)
            if InsurancePolicy.objects.filter(renews=renews).exists():
                raise RenewalError("That policy's next term is already recorded.")
            if fields["ends_on"] <= renews.ends_on:
                raise RenewalError("The new term must end after the one it renews.")
        label = PolicyKind(fields["kind"]).label
        document = _attach(
            existing_document=renews.document if renews else document,
            file=file,
            title=f"Insurance: {label} ({fields['carrier']})",
            category=Category.INSURANCE,
            dated_on=fields["starts_on"],
            note=f"Term {fields['starts_on']:%b %-d, %Y} to {fields['ends_on']:%b %-d, %Y}",
            actor=actor,
            request=request,
        )
        policy = InsurancePolicy.objects.create(
            **fields, **details, renews=renews, document=document, recorded_by=actor
        )
        record_event(
            "renewals.policy_recorded",
            actor=_actor(actor),
            request=request,
            target=policy,
            metadata={
                "kind": policy.kind,
                "ends_on": policy.ends_on.isoformat(),
                "renews": renews.pk if renews else None,
                # D205: how many of the declarations page's details (never a value).
                "details": sum(1 for v in details.values() if v not in (None, "", "unknown")),
            },
        )
        if coverage is not None:
            from documents import insurance

            insurance.save_coverage(
                policy, parts=coverage[0], lines=coverage[1], actor=_actor(actor), request=request
            )
    return policy


def update_policy(
    policy: InsurancePolicy,
    *,
    actor,
    request=None,
    file=None,
    parts: list | None = None,
    lines: list | None = None,
    **fields,
):
    """Correct a recorded term (the change history keeps the old values), or
    attach its document. D205: its details and coverage too."""
    require(actor, "renewals.record")
    details = _details(fields)
    coverage = _coverage(parts, lines)
    fields = {k: fields[k] for k in POLICY_FIELDS if k in fields}
    with services.keeps_infected(actor, request), transaction.atomic():
        policy = InsurancePolicy.objects.select_for_update().get(pk=policy.pk)
        merged = {k: fields.get(k, getattr(policy, k)) for k in POLICY_FIELDS}
        merged["carrier"] = (merged["carrier"] or "").strip()[:200]
        merged["policy_number"] = (merged["policy_number"] or "").strip()[:60]
        merged["notes"] = merged["notes"] or ""
        if policy.renews_id:
            merged["kind"] = policy.kind
        _check_policy(merged)
        changed = [k for k in POLICY_FIELDS if merged[k] != getattr(policy, k)]
        changed += [k for k, v in details.items() if v != getattr(policy, k)]
        for k in changed:
            setattr(policy, k, {**merged, **details}[k])
        if coverage is not None:
            from documents import insurance

            if insurance.save_coverage(
                policy, parts=coverage[0], lines=coverage[1], actor=_actor(actor), request=request
            ):
                changed.append("coverage")
        if file is not None:
            policy.document = _attach(
                existing_document=policy.document,
                file=file,
                title=f"Insurance: {policy.get_kind_display()} ({policy.carrier})",
                category=Category.INSURANCE,
                dated_on=policy.starts_on,
                note="",
                actor=actor,
                request=request,
            )
            changed.append("document")
        if not changed:
            return policy
        if changed != ["coverage"]:
            policy.save()
        record_event(
            "renewals.policy_changed",
            actor=_actor(actor),
            request=request,
            target=policy,
            metadata={"fields": ",".join(changed)[:200]},
        )
    return policy


def record_vendor_certificate(
    vendor, *, expires_on, insurer="", coverage_cents=None, file=None, actor, request=None
) -> VendorCertificate:
    """A new certificate of insurance; it becomes the vendor's expiry."""
    from operations import services as operations

    require(actor, "renewals.record")
    if expires_on is None:
        raise RenewalError("Enter the date the certificate expires.")
    with services.keeps_infected(actor, request), transaction.atomic():
        earlier = (
            VendorCertificate.objects.filter(vendor=vendor, document__isnull=False)
            .order_by("-recorded_at", "-id")
            .first()
        )
        document = _attach(
            existing_document=earlier.document if earlier else None,
            file=file,
            title=f"Insurance certificate: {vendor.name}",
            category=Category.INSURANCE,
            dated_on=None,
            note=f"Expires {expires_on:%b %-d, %Y}",
            actor=actor,
            request=request,
        )
        certificate = VendorCertificate.objects.create(
            vendor=vendor,
            insurer=(insurer or "").strip()[:200],
            coverage_cents=coverage_cents,
            expires_on=expires_on,
            document=document,
            recorded_by=actor,
        )
        operations.save_vendor(
            vendor=vendor,
            name=vendor.name,
            insurance_expires_on=expires_on,
            actor=actor,
            request=request,
        )
        record_event(
            "renewals.certificate_recorded",
            actor=_actor(actor),
            request=request,
            target=certificate,
            metadata={"vendor_id": vendor.pk, "expires_on": expires_on.isoformat()},
        )
    return certificate


def save_contract_terms(
    contract,
    *,
    renewal: str,
    notice_days: int = 0,
    renews_for_months: int | None = None,
    file=None,
    actor,
    request=None,
) -> ContractTerms:
    require(actor, "renewals.record")
    if renewal not in RenewalType.values:
        raise RenewalError("Choose how the contract renews.")
    if contract.state not in ("draft", "active"):
        raise RenewalError("This contract is no longer in use.")
    notice_days = int(notice_days or 0)
    if notice_days > 730:
        raise RenewalError("Enter the notice period in days (at most 730).")
    if renewal == RenewalType.MANUAL:
        renews_for_months = None
    elif renews_for_months is not None and not 1 <= renews_for_months <= 120:
        raise RenewalError("Each new term is 1 to 120 months.")
    with services.keeps_infected(actor, request), transaction.atomic():
        terms = ContractTerms.objects.select_for_update().filter(contract=contract).first()
        document = _attach(
            existing_document=terms.document if terms else None,
            file=file,
            title=f"Contract: {contract.vendor.name}, {contract.title}",
            category=Category.CONTRACTS,
            dated_on=contract.starts_on,
            note="",
            actor=actor,
            request=request,
        )
        if terms is None:
            terms = ContractTerms(contract=contract)
        terms.renewal = renewal
        terms.notice_days = notice_days
        terms.renews_for_months = renews_for_months
        terms.document = document
        terms.updated_by = actor
        terms.updated_at = timezone.now()
        terms.save()
        record_event(
            "renewals.contract_terms_saved",
            actor=_actor(actor),
            request=request,
            target=contract,
            metadata={
                "contract_id": contract.pk,
                "renewal": renewal,
                "notice_days": notice_days,
            },
        )
    return terms


def current_contract_term(contract, today=None) -> Renewal | None:
    today = today or timezone.localdate()
    return next((r for r in _contracts(today) if r.obj.pk == contract.pk), None)


def decide_contract(contract, *, decision: str, note: str, actor, request=None):
    """The board's decision on the contract's current term (never the
    manager): renew, cancel (notice sent) or let it end."""
    require(actor, "renewals.decide")
    if decision not in RenewalChoice.values:
        raise RenewalError("Choose renew, cancel or let it end.")
    note = " ".join((note or "").split())[:300]
    if not note:
        raise RenewalError("Add a note: the minutes or resolution, or when notice was sent.")
    term = current_contract_term(contract)
    if term is None:
        raise RenewalError("This contract has no end date to decide on.")
    if term.decision is not None:
        raise RenewalError("This term has already been decided.")
    try:
        with transaction.atomic():
            row = RenewalDecision.objects.create(
                contract=contract,
                term_ends_on=term.term_ends_on,
                decision=decision,
                note=note,
                decided_by=actor,
            )
            record_event(
                "renewals.contract_decided",
                actor=_actor(actor),
                request=request,
                target=contract,
                metadata={
                    "contract_id": contract.pk,
                    "term_ends_on": term.term_ends_on.isoformat(),
                    "decision": decision,
                },
            )
    except IntegrityError as exc:
        raise RenewalError("This term has already been decided.") from exc
    return row
