"""The automations the board can turn on (D-AUTOMATIONS): one entry each. The work,
the checks and the exceptions are in the module each entry names."""

from __future__ import annotations

from operations.standing import Limit, Spec, register

BILLS_ENTER = "bills_enter"
BILLS_ROUTINE = "bills_routine"
BILLS_PAY = "bills_pay"
OVERNIGHT = "overnight_install"  # D-AUTO-RELEASE (core.overnight.KIND)
ACCESS = "access_review"  # D-ACCESS-LIGHT (accounts.access_review)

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

# --- Looking after the portal: both loosen security, so each needs its own yes -------------

register(
    Spec(
        OVERNIGHT,
        title="Install new versions at night",
        does="A new version that ran without a problem on the test site for the days below "
        "installs at night, after a fresh backup and while nobody is using the portal. The board "
        "and the system administrators are told by email hours before, and any one of them can "
        "hold updates. The risk: a bad version could reach owners before a person has looked "
        "at it.",
        exceptions="A version that needs a step from a person, a major version, and one that "
        "failed or was canceled once.",
        asks="installing new versions at night by itself",
        anchor_page="",
        anchor="",
        limits=(Limit("test_days", "Days on the test site first", unit="days", default=3),),
        check="core.overnight.check_limits",
        not_ready="core.overnight.not_ready",
        loosens="core.overnight.loosens",
        recent="core.overnight.recent",
        panel="core.overnight.panel",
        panel_template="core/partials/overnight_box.html",
    )
)
register(
    Spec(
        ACCESS,
        title="Lighter access review",
        does="Instead of reading through every login each quarter, the board sees only the logins "
        "that look wrong, as soon as they do: former owners and contacts, unused or new board and "
        "staff access, and logins with no access left. Every login is still read once a year. "
        "The risk: something the portal doesn't notice could stay until that yearly review.",
        exceptions="Each login that looks wrong: a board member ends its access or keeps it with "
        "a reason, never for their own login.",
        asks="showing only the logins that look wrong between yearly access reviews",
        anchor_page="access_review",
        anchor="logins",
        limits=(
            Limit("full_days", "Days between full reviews", unit="days", default=365, least=90),
        ),
        check="accounts.access_review.check_limits",
        not_ready="accounts.access_review.not_ready",
        recent="accounts.access_review.recent",
    )
)
