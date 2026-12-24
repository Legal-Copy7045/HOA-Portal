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
COLLECTION = "collection_notices"  # D-COLLECT-AUTO
LATE_FEES = "late_fees"  # D-LATE-FEE-AUTO
NOTICES = "notices"  # D-NOTICE-AUTO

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
        exceptions="Another amount, two bills that fit, or a payment with no bill.",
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
        refuse="comms.auto_mail.refuse_own",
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
register(
    Spec(
        COLLECTION,
        title="Send the first two collection notices",
        does="On working days, the portal takes the collection policy's reminder email, first "
        "notice and second notice when each is due. Notices go on paper through PostGrid, with "
        "a copy by email.",
        exceptions="The final notice and everything after it, a home on hold or on a payment plan, "
        "one with an open billing question or a payment on its way, and a board member's own home.",
        asks="sending the first two collection notices by itself",
        anchor_page="collections",
        anchor="overdue",
        expense_line=True,
        limits=(
            Limit(
                "day_notices",
                "The most notices in one day",
                unit="notices",
                help="With more than this due, none goes and the board is told.",
                default=5,
            ),
            Limit(
                "owed_cents",
                "Leave a home to a person when it owes more than",
                default=1_000_00,
                tolerance=True,
            ),
            Limit("batch_cents", "The most one mailed notice may cost", default=20_00),
            Limit(
                "bank_days",
                "The oldest the bank information may be",
                unit="days",
                help="So nobody who has just paid gets a letter.",
                default=3,
            ),
        ),
        not_ready="ledger.collection_auto.not_ready",
        refuse="comms.auto_mail.refuse_own",
        recent="ledger.collection_auto.recent",
    )
)
register(
    Spec(
        LATE_FEES,
        title="Post the late fees",
        does="After the grace period, the portal adds the board's late fee to each home whose "
        "charge is still unpaid, once a month.",
        exceptions="A waiver, a home on hold, and one with a payment on its way or a bank deposit "
        "that may be theirs.",
        asks="posting late fees by itself",
        anchor_page="ledger_home",
        anchor="late-this-month",
        limits=(
            Limit("fee_cents", "The most one late fee may be"),
            Limit(
                "homes",
                "The most homes in one month",
                unit="homes",
                help="With more than this late, none is posted and the board is told.",
                default=10,
            ),
            Limit(
                "bank_days",
                "The oldest the bank information may be",
                unit="days",
                help="So nobody who has just paid is charged.",
                default=3,
            ),
        ),
        not_ready="ledger.late_fee_auto.not_ready",
        recent="ledger.late_fee_auto.recent",
    )
)
register(
    Spec(
        NOTICES,
        title="Send the standard budget and board meeting notices",
        does="Once the board adopted the budget, or put a board meeting on the calendar, the "
        "portal sends the standard notice by email and paper together.",
        exceptions="A notice whose wording somebody changed, the proposed budget, and every notice "
        "of an annual or special owners' meeting.",
        asks="sending the standard budget and board meeting notices by itself",
        anchor_page="owner_communications",
        anchor="notices",
        expense_line=True,
        limits=(
            Limit("batch_cents", "The most one notice may cost to mail"),
            Limit(
                "days_ahead",
                "Send a board meeting's notice this long before it",
                unit="days",
                help="At least the days your governing documents ask for.",
                default=14,
            ),
        ),
        not_ready="comms.notice_auto.not_ready",
        refuse="comms.auto_mail.refuse_own",
        recent="comms.notice_auto.recent",
        check="comms.notice_auto.check_limits",
    )
)
