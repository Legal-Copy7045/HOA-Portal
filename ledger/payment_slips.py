"""Annual payment slips (0.55): a printable set of twelve slips per home for
owners who pay by check, one per month of the year: the account number, the
home, the due date and the amount due that month (the monthly assessment
from ``ledger.services.monthly_assessment_cents``, the one function a dues
schedule plugs into, plus any special assessment installment due that
month), with "Amount enclosed" and where to mail it.

Owners print their own home's set from My account; the board and the
manager print one home's set or every home's in one file (Finance →
Accounting). Downloads are audited (lot ids only).
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass

from audit import actions as audit_actions
from audit.services import record_event
from community.models import CommunityProfile, Lot
from community.rules import rule
from community.terms import charge_term, term_text
from core import pdf
from core.money import format_cents

# Six slips to a sheet (D180; three before): a year's twelve on two sheets,
# each slip still a full-width strip between cut lines.
SLIPS_PER_PAGE = 6
# The tear-off slip's two aligned columns (D180 grid): name and street, then
# the label and its value; a long name ends with an ellipsis.
_SLIP = [(pdf.FLEX, "<"), (17, "<"), (16, ">")]

audit_actions.register(
    audit_actions.ActionSpec(
        "ledger.payment_slips", "Payment slips printed", frozenset({"year", "homes", "lot_id"})
    )
)


@dataclass
class Slip:
    month: datetime.date
    due_on: datetime.date
    parts: list[tuple[str, int]]

    @property
    def amount_cents(self) -> int:
        return sum(c for _label, c in self.parts)


def slips(lot: Lot, year: int) -> list[Slip]:
    """The twelve months of ``year`` for one home."""
    from core.scoping import system_access
    from ledger import services
    from ledger.special_assessments import for_lot

    day = min(int(rule("dues.due_day") or 1), 28)
    term = charge_term()
    # The caller has checked the reader's access to this home.
    with system_access("payment slips: the home's installments"):
        installments = [
            (sa["assessment"].title, row["due_on"], row["amount_cents"])
            for sa in for_lot(lot.pk)
            for row in sa["installments"]
            if row["status"] in ("upcoming", "due") and row["due_on"].year == year
        ]
    out = []
    for m in range(1, 13):
        month = datetime.date(year, m, 1)
        parts = []
        dues = services.monthly_assessment_cents(month)
        if dues:
            parts.append((term_text("Monthly {term}", term), dues))
        for title, due_on, cents in installments:
            if due_on.month == m:
                own = "" if due_on.day == day else f", due {due_on:%B %-d}"
                parts.append((f"{title} installment{own}", cents))
        out.append(Slip(month, datetime.date(year, m, day), parts))
    return out


def _paragraphs(lot: Lot, year: int) -> list[tuple[str, str]]:
    from ledger.letters import _recipients

    profile = CommunityProfile.get()
    names, _salutation, _address, account_number = _recipients(lot)
    remit = [line.strip() for line in (profile.remit_to or "").splitlines() if line.strip()] or [
        profile.legal_name
    ]
    street = lot.street_address or lot.label
    from payments.services import autopay_on, check_lead, online_payments_enabled

    out: list[tuple[str, str]] = [
        *pdf.letterhead(profile.legal_name),
        ("title", f"Payment slips for {year}"),
        ("big", pdf.plain(f"{street} · account {account_number}")),
    ]
    if online_payments_enabled():
        # Online first (owner 2026-12-04): these slips are only for checks.
        from ledger.go_live import online_from

        out.append(
            (
                "note",
                f"**The quickest way to pay{online_from()} is online:** sign in at "
                f"{pdf.portal_address()} and open My account"
                + (", where you can also set up autopay." if autopay_on() else ".")
                + " No slip needed.",
            )
        )
    out.append(
        (
            "note",
            f"{check_lead()}Make it payable to {pdf.plain(profile.legal_name)}, write your "
            "account number on it and send one slip with each check by its due date. If the "
            "board changes the amount during the year, pay the new amount (you will be told) "
            "and print a new set from My account.",
        )
    )
    slip_head = "Paying by check?" if online_payments_enabled() else "Pay by check:"
    for n, s in enumerate(slips(lot, year)):
        if n and n % SLIPS_PER_PAGE == 0:
            out.append(("pagebreak", ""))
        detail = " + ".join(f"{label} {format_cents(c)}" for label, c in s.parts) or "Nothing due"
        out += [
            ("cut", ""),
            (
                "rowhead",
                pdf.grid(
                    [f"{slip_head} {s.month:%B %Y}", "Account number:", account_number], _SLIP
                ),
            ),
            (
                "row",
                pdf.grid(
                    [pdf.plain(names), f"Due {s.due_on:%b %-d}:", format_cents(s.amount_cents)],
                    _SLIP,
                ),
            ),
            ("row", pdf.grid([pdf.plain(street), "Amount enclosed:", "$__________"], _SLIP)),
            ("note", pdf.plain(detail)),
            *[
                ("row", line)
                for line in pdf.grid_rows(
                    [pdf.plain(f"Mail to: {', '.join(remit)}")], [(None, "<")]
                )
            ],
            ("gap", ""),
        ]
    return out


def homes() -> list[Lot]:
    from core.scoping import system_access

    with system_access("payment slips: every home"):
        return sorted(Lot.objects.all(), key=lambda lot: lot.sort_key)


def pdf_for(lots: list[Lot], year: int, *, actor, request=None) -> bytes:
    """One file: each home's set starting on a new page. The caller has
    checked the reader's access to every home."""
    paras: list[tuple[str, str]] = []
    for n, lot in enumerate(lots):
        if n:
            paras.append(("pagebreak", ""))
        paras += _paragraphs(lot, year)
    record_event(
        "ledger.payment_slips",
        actor=actor,
        request=request,
        metadata={
            "year": year,
            "homes": len(lots),
            "lot_id": lots[0].pk if len(lots) == 1 else None,
        },
    )
    return pdf.render(paras, title=f"Payment slips {year}", margin=54)


def years(today: datetime.date) -> list[int]:
    return [today.year, today.year + 1]
