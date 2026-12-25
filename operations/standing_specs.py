"""The automations the board can turn on (D-AUTOMATIONS): one entry each. The work,
the checks and the exceptions are in the module each entry names."""

from __future__ import annotations

from operations.standing import Limit, Spec, register

BILLS_ENTER = "bills_enter"
BILLS_ROUTINE = "bills_routine"
BILLS_PAY = "bills_pay"
STATEMENTS = "statements"  # D-STATEMENT-AUTO
REMINDERS = "vendor_reminders"  # D-VENDOR-CHASE
CERTIFICATES = "vendor_certificates"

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
register(
    Spec(
        STATEMENTS,
        title="Mail the paper statements",
        does="Once the month's assessment is posted, the portal sends the paper statements to "
        "PostGrid by itself.",
        exceptions="A batch over the limit or out of the ordinary, a home whose balance jumped, "
        "whose payment may be at the bank or that is with the attorney, and an address that "
        "can't be used.",
        asks="mailing the paper statements by itself",
        anchor_page="paper_mail",
        anchor="statements",
        expense_line=True,
        limits=(
            Limit("batch_cents", "The most one batch may cost"),
            Limit(
                "rise_cents",
                "Hold a home's statement when its balance rose by more than",
                help="On top of the assessments charged since the last statement.",
                default=100_00,
                tolerance=True,
            ),
        ),
        not_ready="comms.statement_autosend.not_ready",
        refuse="comms.statement_autosend.refuse_own",
        recent="comms.statement_autosend.recent",
    )
)
register(
    Spec(
        REMINDERS,
        title="Ask vendors for insurance certificates and W-9s",
        does="The portal emails a vendor its secure form before its insurance certificate runs "
        "out, or when a W-9 is missing, and reminds it twice. Vendors whose type of work needs "
        "no such document are never asked.",
        exceptions="A vendor that hasn't answered after two reminders, and a certificate that ran "
        "out over 60 days ago.",
        asks="asking vendors for insurance certificates and W-9s by itself",
        anchor_page="vendors",
        anchor="vendor-chase",
        limits=(
            Limit(
                "every_days",
                "Days without an answer before the next email",
                unit="days",
                default=7,
            ),
        ),
        not_ready="operations.vendor_chase.not_ready",
        recent="operations.vendor_chase.recent",
        check="operations.vendor_chase.check_limits",
        # Neither more nor fewer days lets the portal do anything new.
        loosens=lambda old, new: False,
    )
)
register(
    Spec(
        CERTIFICATES,
        title="Accept a vendor's clear insurance certificate",
        does="The portal reads a new certificate and, when every point is clear and the cover is "
        "at least what the board requires, updates the vendor's date.",
        exceptions="An unclear certificate, lower cover than the board requires, and any form with "
        "a W-9 or another document in it.",
        asks="accepting vendors' clear insurance certificates by itself",
        anchor_page="vendors",
        anchor="vendor-chase",
        not_ready="operations.certificate_reader.not_ready",
        recent="operations.certificate_reader.recent",
    )
)
