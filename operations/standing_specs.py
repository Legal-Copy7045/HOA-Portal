"""The automations the board can turn on (D-AUTOMATIONS): one entry each. The work,
the checks and the exceptions are in the module each entry names."""

from __future__ import annotations

from operations.standing import Limit, Spec, register

BILLS_ENTER = "bills_enter"
BILLS_ROUTINE = "bills_routine"
BILLS_PAY = "bills_pay"

register(
    Spec(
        BILLS_ENTER,
        title="Enter and submit clear bills",
        does="A bill from a vendor whose bills the board has approved before, uploaded or "
        "emailed, is entered on the vendor's usual expense line, linked to its contract and "
        "submitted for approval.",
        exceptions="A new vendor, payment details that are new or printed on the bill, a possible "
        "duplicate, a higher amount than usual, or anything that didn't read clearly.",
        asks="entering and submitting clear bills by itself",
        anchor_page="invoices",
        anchor="bills",
        limits=(
            Limit(
                "over_percent",
                "Leave a bill to a person when it is above the vendor's usual amount by more than",
                unit="percent",
                default=25,
                tolerance=True,
                least=0,
            ),
        ),
        not_ready="operations.bill_auto.not_ready",
        recent="operations.bill_auto.recent",
    )
)
register(
    Spec(
        BILLS_ROUTINE,
        title="Approve routine bills",
        does="A bill from a vendor on this list, close enough to its expected amount and within "
        "the year's limit, is approved by the board's decision here. A person still pays it.",
        exceptions="A vendor not on the list, a bill outside its tolerance, several in a row above "
        "the expected amount, over the year's limit or over the budget, "
        "typed in instead of read by the portal, with bank details printed on it, "
        "changed vendor details, or a possible duplicate.",
        asks="approving routine bills",
        anchor_page="invoices",
        anchor="invoices",
        expense_line=True,
        per_vendor=True,
        limits=(
            Limit("expected_cents", "Expected amount of one bill"),
            Limit(
                "tolerance_percent",
                "Tolerance",
                unit="percent",
                help="How far a bill may be above or below the expected amount. With both, the "
                "smaller one counts. With neither, only the exact amount is approved.",
                required=False,
                tolerance=True,
                least=0,
            ),
            Limit("tolerance_cents", "Tolerance", required=False, tolerance=True, least=0),
            Limit("year_cents", "The most for a fiscal year, all this vendor's bills together"),
        ),
        check="operations.routine_bills.check_limits",
        refuse="operations.routine_bills.refuse_own",
        recent="operations.routine_bills.recent",
        loosens="operations.routine_bills.loosens",
    )
)
register(
    Spec(
        BILLS_PAY,
        title="Record bill payments from the bank statement",
        does="A bank line that names one vendor and is exactly one of its approved bills, or all "
        "of them together, is recorded as the payment. No money moves.",
        exceptions="Another amount, two bills that fit, other words beside the vendor's name the "
        "first time, a payment that may be recorded already, or one with no bill.",
        asks="recording bill payments from the bank statement by itself",
        anchor_page="invoices",
        anchor="bank-payments",
        not_ready="ledger.bankfeeds.settle.not_ready",
        recent="ledger.bankfeeds.settle.recent",
    )
)
