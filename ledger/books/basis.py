"""The reporting basis (D138): accrual (the official basis by default) or
modified cash (a supplementary view), both from the same records.

The official basis is a governing rule per fiscal year with a citation:
the newest agreed ``ReportingBasisChange`` for that year or an earlier one,
else accrual (the owner's decision of 2026-11-29 and the association's past
practice). A closed year keeps the basis it closed on (recorded in its
close; a year closed before D138 was on modified cash), so statements
already issued stay as they were.

Changing it: a board member proposes, with a citation, for the **next**
fiscal year only (never a year under way or closed); a different board
member agrees. Both need a fresh second factor (``core.fresh_mfa``). Two
people at every security level (its approval rule, ``core.approval_rules``, D181; by default); in
initial setup mode one board member with a fresh second factor completes it
alone, recorded as approved alone (D112). Every step is audited.
"""

from __future__ import annotations

from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from core import request_cache
from core.locks import lock
from core.policy import SYSTEM, require
from ledger.books import periods
from ledger.books.models import Basis, PeriodKind, ReportingBasisChange, ReportingBasisDecision

ACCRUAL, MODIFIED_CASH = Basis.ACCRUAL, Basis.MODIFIED_CASH
BASES = (ACCRUAL, MODIFIED_CASH)
DEFAULT = ACCRUAL
DEFAULT_CITATION = (
    "Owner's decision of 2026-11-29 (D138) and the association's past practice (its books "
    "were kept on an accrual basis). Confirm with the preparer: the governing documents "
    "have not been checked for a required basis."
)
SUPPLEMENTARY = "Supplementary — not the association's reporting basis"
LABELS = {ACCRUAL: "Accrual basis", MODIFIED_CASH: "Modified cash basis"}
DESCRIPTIONS = {
    ACCRUAL: (
        "Owner charges are income when charged; a vendor's cost is an expense when its "
        "invoice is approved (a cost covering a period is spread over its months, the rest "
        "shown as prepaid), and unpaid approved invoices are accounts payable; other "
        "spending is an expense when paid."
    ),
    MODIFIED_CASH: ("Owner charges are income when charged; expenses are recorded when paid."),
}

RULE = "books.basis"  # its approval rule (D181, core.approval_rules)


class BasisError(ValueError):
    """A refusal with a message safe to show."""


def _user(actor):
    return None if actor is SYSTEM else actor


def clean(value) -> str | None:
    """A basis from a form or query string, or None."""
    return value if value in BASES else None


# --- The official basis ---------------------------------------------------------------------


def _agreed():
    return ReportingBasisChange.objects.filter(decision__agreed=True)


def official_basis(fiscal_year: int) -> str:
    """The basis the year's statements are on (worked out once while a page is only read)."""
    return request_cache.remember(
        f"books.official_basis:{fiscal_year}", lambda: _official_basis(fiscal_year)
    )


def _official_basis(fiscal_year: int) -> str:
    close = periods.standing_closes(PeriodKind.YEAR).get(periods.year_key(fiscal_year))
    if close is not None:
        # Closed before D138: the statements then were on modified cash.
        return (close.summary or {}).get("basis") or MODIFIED_CASH
    row = (
        _agreed()
        .filter(fiscal_year__lte=fiscal_year)
        .order_by("-fiscal_year", "-decision__decided_at", "-id")
        .first()
    )
    return row.basis if row else DEFAULT


def official_for(day) -> str:
    return official_basis(periods.fiscal_year_of(day))


def citation_for(fiscal_year: int) -> str:
    close = periods.standing_closes(PeriodKind.YEAR).get(periods.year_key(fiscal_year))
    if close is not None:
        return "As the year closed (statements already issued stay as they were)."
    row = (
        _agreed()
        .filter(fiscal_year__lte=fiscal_year)
        .order_by("-fiscal_year", "-decision__decided_at", "-id")
        .first()
    )
    return row.citation if row else DEFAULT_CITATION


def statement_text(basis: str, official: str) -> str:
    """The sentence every statement, PDF and CSV carries."""
    text = f"Basis: {LABELS[basis].lower()}. {DESCRIPTIONS[basis]}"
    if basis != official:
        return f"{text} {SUPPLEMENTARY}."
    return f"{text} The association's reporting basis. Figures are from the portal's books."


def years() -> list[dict]:
    """Last, this and next fiscal year with their official basis."""
    now = periods.fiscal_year_of(timezone.localdate())
    out = []
    for fy in (now - 1, now, now + 1):
        out.append(
            {
                "fiscal_year": fy,
                "basis": official_basis(fy),
                "label": LABELS[official_basis(fy)],
                "citation": citation_for(fy),
                "closed": periods.is_closed_period(periods.year_key(fy), PeriodKind.YEAR),
                "under_way": fy == now,
            }
        )
    return out


def pending():
    return (
        ReportingBasisChange.objects.filter(decision__isnull=True)
        .select_related("proposed_by")
        .order_by("proposed_at", "id")
        .first()
    )


def history(limit: int = 20) -> list:
    return list(
        ReportingBasisChange.objects.select_related("proposed_by", "decision__decided_by")[:limit]
    )


# --- Changing it --------------------------------------------------------------------------------


def _refuse_year(fiscal_year: int) -> None:
    now = periods.fiscal_year_of(timezone.localdate())
    if periods.is_closed_period(periods.year_key(fiscal_year), PeriodKind.YEAR):
        raise BasisError(f"Fiscal year {fiscal_year} is closed: its basis stays as it closed.")
    if fiscal_year <= now:
        raise BasisError(
            f"Fiscal year {fiscal_year} is under way: a change of basis takes effect from the "
            f"next fiscal year ({now + 1}) only."
        )
    if fiscal_year != now + 1:
        raise BasisError(
            f"A change of basis can be made only for the next fiscal year ({now + 1})."
        )


def propose(
    *, fiscal_year: int, basis: str, citation: str, note: str = "", actor, request=None
) -> ReportingBasisChange:
    from core import approval_rules

    require(actor, "books.basis_change")
    if basis not in BASES:
        raise BasisError("Choose accrual or modified cash.")
    citation = " ".join((citation or "").split())[:200]
    if len(citation) < 3:
        raise BasisError(
            "Give the citation: the board resolution or the preparer's advice this follows."
        )
    _refuse_year(fiscal_year)
    if basis == official_basis(fiscal_year):
        raise BasisError(f"Fiscal year {fiscal_year} is already on the {LABELS[basis].lower()}.")
    alone = approval_rules.alone(RULE, actor, request)
    with transaction.atomic():
        from ledger.models import AccountingSetup

        # One change at a time: serialise on the books' setup row.
        AccountingSetup.objects.select_for_update().get(pk=AccountingSetup.get().pk)
        if ReportingBasisChange.objects.filter(decision__isnull=True).exists():
            raise BasisError("A change of basis is already waiting for a second board member.")
        change = ReportingBasisChange.objects.create(
            fiscal_year=fiscal_year,
            basis=basis,
            citation=citation,
            note=(note or "").strip()[:500],
            proposed_by=actor,
        )
        record_event(
            "books.basis_change_proposed",
            actor=actor,
            request=request,
            target=change,
            metadata={"fiscal_year": fiscal_year, "basis": basis},
        )
        if alone:
            ReportingBasisDecision.objects.create(change=change, agreed=True, decided_by=actor)
            approval_rules.record_alone(
                RULE, actor, request, "books.basis_change", change, basis=alone
            )
            record_event(
                "books.basis_changed",
                actor=actor,
                request=request,
                target=change,
                metadata={"fiscal_year": fiscal_year, "basis": basis, "how": "alone"},
            )
    if not alone:
        approval_rules.announce_notice(
            RULE,
            actor,
            what=f"change the official reporting basis from fiscal year {fiscal_year}",
            started_at=change.proposed_at,
        )
    return change


def decide(
    change: ReportingBasisChange, *, agree: bool, note: str = "", actor, request=None
) -> ReportingBasisDecision:
    """A different board member agrees, or any board member declines; the
    proposer declining withdraws it (no fresh check, D168)."""
    require(actor, "books.basis_change")
    note = (note or "").strip()[:500]
    alone = ""
    if agree:
        if change.proposed_by_id == actor.pk:
            from core import approval_rules

            # Its approval rule (D181): by default the proposer alone after a
            # 7-day notice any board member may decline, with a fresh check.
            alone = approval_rules.alone(RULE, actor, request, started_at=change.proposed_at)
            if not alone:
                raise BasisError(
                    approval_rules.refusal(
                        RULE,
                        "A different board member must agree to a change you proposed.",
                        request=request,
                        started_at=change.proposed_at,
                    )
                )
        _refuse_year(change.fiscal_year)
    elif change.proposed_by_id != actor.pk and len(note) < 3:
        raise BasisError("Say why the change is declined.")
    with transaction.atomic():
        # Append-only: an advisory lock, never a row lock (core.locks).
        lock(ReportingBasisChange, change.pk)
        change = ReportingBasisChange.objects.get(pk=change.pk)
        if ReportingBasisDecision.objects.filter(change=change).exists():
            raise BasisError("This change is already decided.")
        decision = ReportingBasisDecision.objects.create(
            change=change, agreed=bool(agree), note=note, decided_by=actor
        )
        if alone:
            from core import approval_rules

            approval_rules.record_alone(
                RULE, actor, request, "books.basis_change", change, basis=alone
            )
        record_event(
            "books.basis_changed" if agree else "books.basis_change_declined",
            actor=actor,
            request=request,
            target=change,
            metadata={
                "fiscal_year": change.fiscal_year,
                "basis": change.basis,
                "how": ("alone" if alone else "agreed") if agree else "declined",
            },
        )
    return decision


def board_items(user) -> list:
    """A waiting change for every other board member (core.my_items)."""
    from django.urls import reverse

    from core.my_items import Item as MyItem
    from core.policy import can

    change = pending()
    if change is None or not can(user, "books.basis_change") or change.proposed_by_id == user.pk:
        return []
    url = reverse("books_basis")
    return [
        MyItem(
            "Finance overview",
            f"Agree or decline the {LABELS[change.basis].lower()} from fiscal year "
            f"{change.fiscal_year}",
            "Another board member proposed changing the official reporting basis.",
            url,
            "warning",
            action_label="Decide",
            action_url=url,
        )
    ]
