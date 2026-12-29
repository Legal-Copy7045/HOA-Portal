"""The automations the board can turn on (D-AUTOMATIONS): one entry each. The work,
the checks and the exceptions are in the module each entry names."""

from __future__ import annotations

from operations.standing import ONE_APPROVER_RULE, Limit, Spec, register

BILLS_ENTER = "bills_enter"
BILLS_ROUTINE = "bills_routine"
BILLS_PAY = "bills_pay"
USE_CHARGES = "use_charges"  # D-USE-CHARGES
STATEMENTS = "statements"  # D-STATEMENT-AUTO
REMINDERS = "vendor_reminders"  # D-VENDOR-CHASE
CERTIFICATES = "vendor_certificates"
MEETINGS = "meeting_prep"  # D-MEETING-PREP
CODING = "learned_rules"  # D-LEARN-RULES
ARC_CHECK_IN = "arc_check_in"  # D-ARC-CHECK-IN
ANSWERS = "routine_answers"  # D-ROUTINE-ANSWERS
BUDGET = "next_budget"  # D-AUTO-BUDGET
RESTORE_TEST = "restore_test"  # D-TEST-IS-DRILL
ONE_JOURNAL = "one_journal"  # D-ONE-APPROVER, and the three below
ONE_CHARGEBACK = "one_chargeback"
ONE_LETTER = "one_letter"
PLANS = "standard_plans"
COLLECTION = "collection_notices"  # D-COLLECT-AUTO
LATE_FEES = "late_fees"  # D-LATE-FEE-AUTO
NOTICES = "notices"  # D-NOTICE-AUTO

register(
    Spec(
        BILLS_ENTER,
        title="Enter and submit clear bills",
        start=True,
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
        start=True,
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
        USE_CHARGES,
        title="Settle charges of a vendor that bills as you use it",
        does="Some vendors, such as PostGrid, charge the association's account as it uses them. "
        "The portal matches each charge on the bank statement with that vendor's oldest unpaid "
        "invoices here. A difference within the tolerance goes on the same expense lines, so "
        "the books show what the bank took.",
        exceptions="A larger difference, a charge over the limit, one that fits more than one "
        "set of invoices or none, an invoice not approved yet, and money back.",
        asks="settling this vendor's bank charges by itself",
        anchor_page="invoices",
        anchor="bank-payments",
        per_vendor=True,
        limits=(
            Limit("charge_cents", "The most one charge may be"),
            Limit(
                "tolerance_percent",
                "Tolerance",
                unit="percent",
                help="How far a charge may be above or below the invoices it covers. With both, "
                "the smaller one counts. With neither, only the exact amount settles.",
                required=False,
                tolerance=True,
                least=0,
            ),
            Limit("tolerance_cents", "Tolerance", required=False, tolerance=True, least=0),
        ),
        not_ready="ledger.bankfeeds.settle.not_ready",
        refuse="operations.routine_bills.refuse_own",
        recent="operations.use_charges.recent",
        loosens="operations.use_charges.loosens",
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
        mails=True,
        recent="comms.statement_autosend.recent",
        job="mail_statements",
    )
)
register(
    Spec(
        REMINDERS,
        title="Ask vendors for insurance certificates and W-9s",
        start=True,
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
        job="vendor_reminders",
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
        exceptions="An unclear or scanned certificate, lower cover than the board requires, "
        "and any form with a W-9 or another document in it.",
        asks="accepting vendors' clear insurance certificates by itself",
        anchor_page="vendors",
        anchor="vendor-chase",
        not_ready="operations.certificate_reader.not_ready",
        recent="operations.certificate_reader.recent",
    )
)

# --- Meetings and routine board tasks (D-MEETING-PREP and on) -----------------------------

register(
    Spec(
        MEETINGS,
        title="Prepare board meetings",
        start=True,
        does="Ahead of each scheduled board meeting the portal puts what waits for the board on "
        "the agenda, drafts the notice to owners and builds the packet with the last minutes. "
        "It builds the packet again when something changes.",
        exceptions="Missing papers, listed on the meeting and in My items. A board member sends "
        "the notice. Motions, votes and minutes stay with the board, and so do annual, special "
        "and executive meetings.",
        asks="preparing board meetings by itself",
        anchor_page="meetings",
        anchor="meetings",
        limits=(Limit("days_ahead", "Days before the meeting to start", unit="days", default=14),),
        check="governance.meeting_prep.check_limits",
        recent="governance.meeting_prep.recent",
        job="prepare_meetings",
        # Earlier or later lets the portal do nothing new.
        loosens=lambda old, new: False,
    )
)
register(
    Spec(
        CODING,
        title="Learn how to book bank lines",
        start=True,
        does="Once the board or the manager booked the same bank line the same way several "
        "times, the portal starts the rule for it, for that bank account and amounts near those "
        "seen. The board gets a list of new rules each month.",
        exceptions="A larger or unusual amount, a line that was booked in more than one way or "
        "that also paid a bill, money in, transfers and refunds. A line naming a vendor with an "
        "open bill waits too.",
        asks="starting rules for bank lines by itself",
        anchor_page="books_coding",
        anchor="rules",
        limits=(
            Limit(
                "times",
                "Times people must have booked it the same way",
                unit="times",
                default=3,
                least=2,
            ),
            Limit(
                "most_cents",
                "The most one line may be",
                default=500_00,
                tolerance=True,
            ),
        ),
        not_ready="ledger.books.learned_rules.not_ready",
        recent="ledger.books.learned_rules.recent",
        loosens="ledger.books.learned_rules.loosens",
    )
)
register(
    Spec(
        ARC_CHECK_IN,
        title="Check home change requests in",
        does="A home change request with every required item goes straight to the committee's "
        "review. The committee decides it as before. The time to answer starts then.",
        exceptions="A request with something missing, a scanned form nobody checked, one made "
        "from paper or an email, and one that was returned before.",
        asks="starting the review of complete home change requests by itself",
        anchor_page="arc_list",
        anchor="results",
        recent="arc.check_in.recent",
        job="check_in",
    )
)
register(
    Spec(
        ANSWERS,
        title="Answer routine owner requests at once",
        start=True,
        does="The portal tells an owner at once that a request or records request arrived, and "
        "offers documents about it that the owner may already open.",
        exceptions="Every request still gets its answer from a person, by the same date as "
        "before. A document an owner can't open is never named.",
        asks="acknowledging owners' requests by itself",
        anchor_page="records_requests",
        anchor="records",
        recent="governance.routine_answers.recent",
    )
)
register(
    Spec(
        BUDGET,
        title="Draft next year's budget",
        start=True,
        does="Before the new fiscal year the portal drafts its budget: each line the higher of "
        "this year's budget and spending, at least what the contracts in force cost, and the "
        "reserve plan's contribution.",
        exceptions="The draft, for the board to change and adopt. A year that already has a "
        "budget is left alone.",
        asks="drafting next year's budget by itself",
        anchor_page="budgets",
        anchor="years",
        limits=(
            Limit("days_before", "Days before the fiscal year starts", unit="days", default=120),
        ),
        check="ledger.auto_budget.check_limits",
        recent="ledger.auto_budget.recent",
        job="draft_next_budget",
        loosens=lambda old, new: False,
    )
)
register(
    Spec(
        RESTORE_TEST,
        title="Count the quarterly recovery test as the restore drill",
        start=True,
        does="Each quarter the portal restores the newest off-site backup into a throwaway copy "
        "and checks it. Once one passes, nobody has to run the restore drill by hand.",
        exceptions="A test that failed, or none that passed in 100 days.",
        asks="counting the quarterly recovery test as the restore drill",
        anchor_page="server_tasks",
        anchor="backups",
        not_ready="core.dr_test.not_a_drill_yet",
        recent="core.dr_test.recent",
        job="dr_test_schedule",
    )
)

_EACH = "The most one may be"
_FRESH = "The board member confirms it's them, and the board is told by email."
register(
    Spec(
        ONE_JOURNAL,
        title="One board member for a small journal entry",
        start=True,
        does="The board member who enters a small journal entry in the operating fund may "
        f"approve it too. {_FRESH}",
        exceptions="A larger one, one over the total, and any entry in the reserve fund or "
        "between funds: a second board member approves it. Also one the manager entered.",
        asks="letting one board member finish a small journal entry",
        anchor_page="journal_entries",
        anchor="entries",
        rule=ONE_APPROVER_RULE,
        limits=(
            Limit("each_cents", _EACH, default=100_00),
            Limit("total_cents", "The most in 30 days, all together", default=300_00),
        ),
        check="operations.one_approver.check_limits",
        recent="operations.one_approver.recent_journal",
    )
)
register(
    Spec(
        ONE_CHARGEBACK,
        title="One board member for a small charge-back",
        start=True,
        does="The board member who enters a small charge to a home may approve it too. The "
        f"owners are told as before. {_FRESH}",
        exceptions="A larger one, or one over the home's total. A board member never charges "
        "their own home.",
        asks="letting one board member finish a small charge-back",
        anchor_page="ledger_home",
        anchor="results",
        rule=ONE_APPROVER_RULE,
        limits=(
            Limit("each_cents", _EACH, default=100_00),
            Limit("total_cents", "The most in 30 days for one home", default=200_00),
        ),
        check="operations.one_approver.check_limits",
        recent="operations.one_approver.recent_chargebacks",
    )
)
register(
    Spec(
        ONE_LETTER,
        title="One board member for a board letter",
        start=True,
        does="The board member who writes a letter to one person or company may agree its "
        f"wording too. It is still signed as before. {_FRESH}",
        exceptions="The Annual Board Letter, and a letter to the writer, their home or a vendor "
        "they have an interest in.",
        asks="letting one board member agree a board letter's wording",
        anchor_page="board_letters",
        anchor="letters",
        rule=ONE_APPROVER_RULE,
        recent="operations.one_approver.recent_letters",
    )
)
register(
    Spec(
        PLANS,
        title="Start a standard payment plan without another approval",
        start=True,
        does="A payment plan within these terms takes effect as soon as a board member or "
        "the manager prepares it: monthly payments from about a month on, none larger than the "
        "first. The board is emailed each time.",
        exceptions="A larger or longer plan, one with a note, and an account whose earlier plan "
        "was missed. Also one the manager prepares, until the board has approved these terms.",
        asks="starting standard payment plans without another approval",
        anchor_page="payment_plans",
        anchor="plans",
        rule=ONE_APPROVER_RULE,
        limits=(
            Limit("total_cents", "The most a plan may cover", default=1000_00),
            Limit("months", "The most monthly payments", unit="payments", default=6),
        ),
        check="operations.one_approver.check_plan",
        recent="operations.one_approver.recent_plans",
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
                help="With more due, the longest due go first, the rest on the next working days.",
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
        mails=True,
        recent="ledger.collection_auto.recent",
        job="collection_notices",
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
                default=20,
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
        job="late_fees",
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
        mails=True,
        recent="comms.notice_auto.recent",
        job="owner_notices",
        check="comms.notice_auto.check_limits",
    )
)
