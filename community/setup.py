"""Community setup wizard (decision D51): the steps, which governing rules
each step shows, and the progress of each run.

The rule steps are driven by data: every ``RuleSpec`` in
``community.rules.REGISTRY`` lands in the first step that names its group
(and, where a step lists key prefixes, whose prefix the key starts with). A
step that names a group without prefixes takes the rest of that group, and
the step marked ``catch_all`` takes rules of any group no step names. So a
rule added later appears in its group's step without editing this file.

Saving never happens here: the views call the same services as Community
settings, Letters and certificates and Features (``set_rule``,
``update_profile``, ``update_letter_settings``, ``features.set_feature``),
which check permission and audit. This module records only progress
(``SetupStepRecord``, append-only) and audits it with the step key and run
number.

Who: board members (``community.manage_rules``). The manager never; a
sysadmin has no access (no owner data by virtue of the role: the server
side is on System status and Server tasks).
"""

from __future__ import annotations

from dataclasses import dataclass

from django.db import IntegrityError, transaction

from core import policy

PERMISSION = "community.manage_rules"

PROFILE, DOCUMENTS, BRANDING, RULES, FEATURES, PEOPLE, SERVER, REVIEW, SECURITY = (
    "profile",
    "documents",
    "branding",
    "rules",
    "features",
    "people",
    "server",
    "review",
    "security",
)


@dataclass(frozen=True)
class Step:
    key: str
    title: str
    intro: str
    kind: str = RULES
    groups: tuple[str, ...] = ()
    prefixes: tuple[str, ...] = ()
    catch_all: bool = False
    features: tuple[str, ...] = ()
    # (label, url name, permission) of related pages; shown when allowed.
    links: tuple[tuple[str, str, str], ...] = ()


STEPS: list[Step] = [
    Step(
        "community",
        "Community details",
        "The association's legal name and the lines printed on letters and statements: "
        "the letterhead, where owners mail checks, how they reach you, and the signature.",
        kind=PROFILE,
    ),
    # D103: the governing documents, read by Gemini into proposals that the
    # later steps show beside each setting for a person to confirm.
    Step(
        "documents",
        "Governing documents",
        "Upload the Declaration (covenants), the Bylaws, the Rules and Regulations and any "
        "amendments, or pick them from the document library. The portal can then read them "
        "and propose the settings on the next steps, each with the article, page and words "
        "it came from, for you to confirm.",
        kind=DOCUMENTS,
        links=(("Document library", "documents", "document.view_owner"),),
    ),
    Step(
        "branding",
        "Branding",
        "The logo (a default leaf is used until you upload one) and the picture behind the "
        "sign-in page. They are uploaded on the Branding page; this step only shows what is set.",
        kind=BRANDING,
        links=(("Open Branding", "branding_settings", "branding.manage"),),
    ),
    Step(
        "charge",
        "The monthly charge",
        "What your covenants call the regular monthly charge, how much it is, the day it is "
        "due, and whether the portal posts it on the 1st by itself.",
        groups=("Dues",),
        prefixes=("charge.", "dues."),
    ),
    Step(
        "late_fees",
        "Late fees and collections",
        "When a payment is late, what the late fee is, whether fees post by themselves, "
        "and the notice periods of the collection letters. Also the invoice approval limit.",
        groups=("Dues", "Invoices"),
        links=(("Letters and certificates", "letters_settings", "letters.manage"),),
    ),
    # The collection policy (0.55.0, ledger/collection_policy.py).
    Step(
        "collections",
        "Collections",
        "Your collection policy as steps: how many days past due a reminder email, the first "
        "notice, the second notice, the final notice (intent to lien) and a referral to counsel "
        "come due, the smallest past-due amount the policy acts on, and the fee for a check the "
        "bank returns. The portal shows each home's next step and its date; a person clicks "
        "every step, and nothing is charged without a rule you record here. Also an optional "
        "go-live grace period: from its first to its last day, balances owed before the "
        "first day carry no late fees or interest and get no new collection notice.",
        groups=("Collection policy", "Go-live grace period"),
        links=(
            ("Collections", "collections", "collections.manage"),
            ("Letters and certificates", "letters_settings", "letters.manage"),
        ),
    ),
    Step(
        "surplus",
        "Surplus and refunds",
        "What happens to a year's surplus, as your Declaration and Bylaws say: whether it is "
        "split by what each owner paid or equally per home, whether the credit stays with the "
        "home or goes with the owner who paid (a seller), and whether the board may pay it by "
        "check instead of a credit against future charges. Also the amount at which a "
        "disbursement needs a second board approval.",
        groups=("Disbursements",),
        features=("disbursements",),
    ),
    # Finance options (D80-D85): each is an optional feature with its rules.
    Step(
        "finance_options",
        "Interest, forecast, legal, projects and claims",
        "Interest on overdue balances (only if your Declaration allows it), the cash-flow "
        "forecast's assumptions, whether collection costs and attorney fees can be charged "
        "to owners, and the amounts at which a capital project, change order or insurance "
        "settlement needs two board approvals. Also the owners' simple finance view.",
        groups=(
            "Interest on overdue balances",
            "Collections legal",
            "Cash-flow forecast",
            "Capital projects",
            "Insurance claims",
        ),
        features=(
            "overdue_interest",
            "cashflow_forecast",
            "collections_legal",
            "capital_projects",
            "owner_finance_dashboard",
            "insurance_claims",
        ),
    ),
    Step(
        "books",
        "Books and close",
        "The association's own books: whether months and years close by themselves when "
        "everything balances, the close day, the deposit and check limits, the monthly "
        "reserve contribution and how bank lines are coded, the amount at which a check needs "
        "two signatures, and the official reporting basis "
        "(accrual unless the board changes it). Bank accounts, their funds, the categories "
        "and the basis are set on the linked pages, and so are the accounts owners' charges "
        "post to (a new install posts other owner charges to 4910 Other owner charges, apart "
        "from the 4900 Other income category).",
        groups=("Books and close",),
        features=("books", "financial_statements"),
        links=(
            ("Bank accounts and funds", "books_accounts", "books.setup"),
            ("Bank categories and rules", "books_coding", "books.view"),
            ("Month and year close", "books_close", "books.view"),
            # D138: the official reporting basis by fiscal year (two board members).
            ("Reporting basis", "books_basis", "statements.view"),
            # 0.54.0: the one chart of accounts (numbers, names, types, funds,
            # parents), the same list the budget, invoices and categories use.
            ("Chart of accounts", "chart_of_accounts", "books.view"),
            # 0.52.0: the accounts owners' charges post to (Accounting, Setup).
            ("Accounts for owner charges", "accounting", "accounting.manage"),
            ("Audit export", "audit_exports", "books.audit_export"),
            # 0.55.0: who signs on each bank account, and who holds which duty.
            ("Bank signers", "bank_signers", "signers.view"),
            ("Duties and controls", "finance_duties", "controls.view"),
        ),
    ),
    # Financial anomaly checks (D106).
    Step(
        "anomalies",
        "Anomaly checks",
        "The daily financial checks: how far back they look, when two invoices look like "
        "duplicates, how soon after a payee change a payment is flagged, what counts as an "
        "unusual amount or a large owner credit, business hours, reversal clusters and check "
        "number gaps, and whether the board gets an email summary. The checks decide nothing: "
        "a board member reviews each finding.",
        groups=("Anomaly checks",),
        features=("anomaly_checks",),
        links=(("Anomaly checks", "anomalies", "anomaly.view"),),
    ),
    # Historic data (D129) and finance insights (D130): optional.
    Step(
        "history",
        "Bring in history",
        "Optional: the association's figures from before the portal, from the management "
        "company's monthly reports, so owners and the board see trends from the start. "
        "Download the template, upload the package, check the preview and map its "
        "categories; importing again later adds only new rows. The figures stay apart from "
        "the books, marked unaudited.",
        features=("historic_import", "finance_insights"),
        links=(
            ("Historic data", "historic_import", "historic.view"),
            ("How to fill it in", "historic_howto", "historic.view"),
            # Owner, 2026-11-29: the books' start and openings from the last month.
            (
                "Start the books where the history ends",
                "books_start_from_history",
                "books.start_from_history",
            ),
            ("Finance insights", "finance_insights", "insights.view"),
        ),
    ),
    Step(
        "vendors",
        "Vendors",
        "How vendors are onboarded (D79): the emailed form's link life, the insurance the "
        "board expects, how long W-9s are kept, which documents each kind of vendor provides "
        "and the association's vendor terms. Two board members approve every new vendor. "
        "Vendor tax forms: the W-9 comes with the form (or the board records one received by "
        "mail), with only the last 4 digits of the vendor's number; a vendor without one gets "
        'a "Request W-9" item, and in January the 1099 list (threshold on the Dues step, '
        "card payments and corporations left out) is on the Tax worksheet.",
        groups=("Vendors",),
        features=("vendor_onboarding",),
        links=(
            ("Vendor requirements and terms", "vendor_requirements", "vendor.onboarding_configure"),
            ("W-9 retention", "vendor_w9_retention", "vendor.w9_dispose"),
            ("Year-end 1099 list", "tax_worksheet", "tax.view"),
        ),
    ),
    # Finance gaps (D75-D78).
    Step(
        "money_extra",
        "Special assessments, payment plans and reimbursements",
        "How a special assessment is split and when the owners must vote on it, whether its "
        "installments carry late fees; how payment plans treat late fees and missed "
        "installments; when an expense reimbursement needs a second approval; how next "
        "year's monthly charge is rounded when the budget is prepared, and the Declaration's "
        "cap on a yearly increase (above it the owners vote).",
        groups=("Special assessments", "Payment plans", "Reimbursements", "Budget preparation"),
        features=("special_assessments", "payment_plans", "reimbursements", "vendor_checks"),
    ),
    Step(
        "payments",
        "Online payments and automatic payments",
        "Whether owners can pay online (Stripe's hosted page) and set up automatic "
        "payments, the credit card surcharge, the amount above which an automatic payment "
        "waits for the board's review, and whether owners are told they can pay by check "
        "(by default only while online payments are off). Keys are never typed here: a "
        "sysadmin enters them on System status, Keys and connections.",
        groups=("Online payments",),
        features=("online_payments", "autopay", "bank_feeds"),
    ),
    Step(
        "notices",
        "Statements and notices",
        "How official notices reach owners, the monthly statement email, paper statements "
        "by post for owners who get no statement email (how often, and which homes), the "
        "weekly summary and text alerts. Also the print-and-mail service (PostGrid, "
        "DocuPost or Click2Mail, compared on the Print and mail service page) that can mail "
        "paper letters for you, what each piece costs, and PostGrid's monthly bill against "
        "the estimates.",
        groups=("Notices", "Print and mail service"),
        features=("sms", "push", "print_mail_service"),
        links=(
            ("Paper mail (paper statements)", "paper_mail", "mail.print"),
            ("Compare the print-and-mail services", "print_mail_choice", "mail.print"),
            ("Enter PostGrid's monthly bill", "postgrid_bill", "invoice.enter"),
        ),
    ),
    Step(
        "arc",
        "Architectural review",
        "Review deadlines from the Declaration, deemed approval, appeals and neighbor "
        "acknowledgements. Required submittals are set per kind of project.",
        groups=("Architectural review",),
        links=(
            ("ARC request types (required submittals)", "arc_project_types", "arc.configure"),
            ("Home neighbors", "arc_neighbors", "arc.configure"),
        ),
    ),
    Step(
        "violations",
        "Violations",
        "The time owners get to fix a violation and the notice before a hearing.",
        groups=("Violations",),
        features=("violations",),
    ),
    Step(
        "common_areas",
        "Common areas and bookings",
        "The community's common areas, and whether owners can book them.",
        kind=RULES,
        groups=("Common areas",),
        features=("reservations",),
        links=(("Common area booking rules", "reservation_settings", "reservation.configure"),),
    ),
    Step(
        "requests",
        "Owner requests",
        "How quickly the board aims to answer each kind of owner request, and how long new "
        "owners, contacts and tenants see their getting-started checklist (D73).",
        groups=("Owner requests",),
        features=("owner_help",),
    ),
    Step(
        "governance",
        "Meetings, voting, records and resale",
        "Meeting notice; for formal votes and elections the quorum, the passing share, the "
        "shortest voting period, whether the board may close voting early and whether owners "
        "see the turnout while voting is open; how the board decides agenda items without a "
        "meeting (unanimous, or a majority where the Bylaws allow it), how long a written "
        "consent stays open, which items need a meeting owners may attend and which topics "
        "may be private (executive session); which yearly governance topics the portal puts on "
        "the board agenda and how far ahead; records requests and resale certificates, and the "
        "capital contribution a buyer pays on a sale (amount, fund, exemptions); and what the "
        "Bylaws say each board office does (shown on Who can do what); and, when the board narrows "
        "an action to certain offices on Board permissions, how long an item waits for them "
        "before any board member may act.",
        links=(("Board permissions", "board_permissions", "board_permissions.view"),),
        groups=(
            "Meetings",
            "Voting",
            "Board decisions",
            "Governance calendar",
            "Records",
            "Resale",
            "Board offices",
        ),
        # Catch-all only as a safety net: every group in community/rules.py
        # must be named by a step (a guard test fails otherwise).
        catch_all=True,
        features=("votes", "elections", "surveys"),
    ),
    Step(
        "vendor_reviews",
        "Community vendor reviews",
        "Whether residents may review businesses they hired for their own homes (off until "
        "you switch it on), and how many new reviews one person may write in a day. The board "
        "checks every review, new business and edit before it shows, and merges duplicates.",
        groups=("Vendor reviews",),
        features=("vendor_reviews",),
        links=(
            ("Review moderation", "vendor_review_moderation", "vendor_review.queue"),
            ("Merge vendors", "vendor_review_merge", "vendor_review.merge"),
        ),
    ),
    Step(
        "privacy",
        "Privacy and retention",
        "How long contact details of people who have left are kept.",
        groups=("Privacy",),
        links=(("Contact retention", "retention", "retention.manage"),),
    ),
    Step(
        "records",
        "Renewals and records retention",
        "When the board is reminded of insurance renewals, vendors' insurance certificates "
        "and contract notice deadlines, and how long each kind of document is kept before "
        "two board members may dispose of it (D72).",
        groups=("Renewals", "Document retention"),
        features=("renewals", "records_retention"),
        links=(
            ("Renewals", "renewals", "renewals.view"),
            ("Records retention", "records_retention", "records_retention.manage"),
        ),
    ),
    Step(
        "signin",
        # Not "Sign-in and security": that is each person's own page (WT-005).
        "Account recovery rules",
        "How long a self-service account recovery waits before the person can finish it, "
        "and how long votes, proxies, contact details and automatic payments stay locked "
        "afterwards. Staff roles always use the two-board-member reset.",
        groups=("Account recovery",),
    ),
    Step(
        "monitoring",
        "Server warnings",
        "How early the sysadmins are warned that the server's disk is filling up (D74), "
        "whether the disaster recovery test runs once a quarter (D137) and how long a "
        "release runs on the test box before production installs it (D132). Everything "
        "else about the server is on the Server and email step.",
        groups=("Server warnings", "Releases"),
    ),
    Step(
        "features",
        "Features",
        "Every optional part of the portal, on or off. A switched-off feature leaves the "
        "menu; its records are kept.",
        kind=FEATURES,
    ),
    # D111/D112: the security level (a preset of the approval amounts and
    # two-person rules) and initial setup mode, which ends when every step
    # here is complete.
    Step(
        "security",
        "Security level",
        "How strict the portal's two-person rules are: High, Medium (the default) or Low. "
        "Each level is a preset of the approval amounts and of who must agree; the board can "
        "still record its own amounts on Community settings. Some steps always need two "
        "people at every level. Raising the level takes effect at once; lowering it needs a "
        "second board member and 7 days' notice. Initial setup mode, shown here, ends when "
        "every step of this setup is complete.",
        kind=SECURITY,
        groups=("Security",),
        links=(("Security level", "security_level", "security.view"),),
    ),
    Step(
        "people",
        "People and access",
        "Who holds board seats and offices, whether every action can be done by two people "
        "with two-step sign-in, sysadmins and invitations. Changes are made on the linked "
        "pages. The roll-out settings say how many invitation emails go out a day, when a "
        "reminder is offered and when the board is told someone hasn't signed up; printed "
        "invitation letters for owners with no email or a bouncing one are an optional "
        "feature. So are sign-in codes by phone for homeowners who find passkeys and apps "
        "hard: weaker than a passkey or an app (a phone number can be taken over), a few "
        "cents a code, never for the board or staff, and off until you switch them on.",
        kind=PEOPLE,
        groups=("Invitations",),
        features=("paper_invitations", "phone_signin"),
    ),
    Step(
        "server",
        "Server and email",
        "Outgoing email and its provider (SMTP server or SMTP2Go), the bounce mailbox, "
        "backups, the off-site copy, the payment and bank keys, the vendor document key "
        "and the USPS tracking login. A sysadmin enters the keys on System status, Keys "
        "and connections, the off-site copy's keys included; backups themselves run on "
        "the server (System status, Server tasks). This step shows where things stand.",
        kind=SERVER,
    ),
    Step(
        "review",
        "Review",
        "Every decision on one page. Anything still at its default or missing a citation "
        "is flagged; Change takes you back to its step.",
        kind=REVIEW,
    ),
]
BY_KEY = {s.key: s for s in STEPS}
# Keys and connections (D93): the service keys each step depends on, shown
# there as configured / not configured with where a sysadmin enters them
# (System status -> Keys and connections). Every service is on some step
# (community/tests/test_setup_wizard_guard.py).
KEY_SERVICES: dict[str, tuple[str, ...]] = {
    "documents": ("ai",),
    "payments": ("stripe", "simplefin", "payments_live"),
    # The AI model is its own setting (0.52.0), next to the key.
    "arc": ("ai", "ai_model"),
    "vendors": ("vendor_key",),
    "notices": ("usps", "postgrid", "docupost", "click2mail"),
    # The seal on signed documents (D121).
    "governance": ("esign_seal",),
    # Sign-in codes by phone (D164).
    "people": ("twilio_verify",),
    "server": (
        "smtp2go",
        "smtp",
        "bounce",
        "stripe",
        "simplefin",
        "usps",
        "postgrid",
        "docupost",
        "click2mail",
        "ai",
        "ai_model",
        "vendor_key",
        "esign_seal",
        # Server set-up from the browser (D136).
        "offsite_backup",
        # D137: the read-only key the recovery kit and the DR test use.
        "offsite_readonly",
        "file_store_r2",
        "sms",
        "twilio_verify",
        "push",
        "payments_live",
        "livepatch",
        # The test box's public key (D132).
        "test_box",
    ),
}
# Bank connections (D148): every connection's own key entry beyond the first
# SimpleFIN one is shown on these steps as one "Bank connections" row listing
# each connection (the entries exist only once a connection holds them).
BANK_CONNECTION_STEPS = ("payments", "server")


def bank_connection_entries() -> tuple[str, ...]:
    from core import credentials

    return tuple(k for k in credentials.BANK_FEED_CREDENTIALS if k not in ("simplefin",))


KEYS = [s.key for s in STEPS]
# Steps a run must complete (or skip) before Finish; Review is the finish.
WORK_STEPS = [k for k in KEYS if k != "review"]


def number(step_key: str) -> int:
    return KEYS.index(step_key) + 1


def neighbours(step_key: str) -> tuple[str | None, str | None]:
    i = KEYS.index(step_key)
    return (KEYS[i - 1] if i else None, KEYS[i + 1] if i + 1 < len(KEYS) else None)


# --- Which rules each step shows ---------------------------------------------------------


def assign_rules(registry=None) -> dict[str, list]:
    """Step key -> the RuleSpecs it shows, in the step's group order and then
    registry order. Every rule lands in exactly one step."""
    from community import rules

    registry = rules.REGISTRY if registry is None else registry
    catch = next(s for s in STEPS if s.catch_all)
    out: dict[str, list] = {s.key: [] for s in STEPS}
    for spec in registry.values():
        for step in STEPS:
            if spec.group in step.groups and (
                not step.prefixes or spec.key.startswith(step.prefixes)
            ):
                out[step.key].append(spec)
                break
        else:
            out[catch.key].append(spec)
    for step in STEPS:
        order = {g: i for i, g in enumerate(step.groups)}
        out[step.key].sort(key=lambda s: order.get(s.group, len(order)))
    return out


def unmapped_groups(registry=None) -> set[str]:
    """Rule groups no step names: they would fall into the catch-all step
    silently. Always empty in a correct build (guard test, D61)."""
    from community import rules

    registry = rules.REGISTRY if registry is None else registry
    named = {g for s in STEPS for g in s.groups}
    return {spec.group for spec in registry.values()} - named


def rules_for(step_key: str) -> list:
    return assign_rules()[step_key]


# --- Progress ---------------------------------------------------------------------------


def _records():
    from community.models import SetupStepRecord

    return SetupStepRecord.objects


def current_run() -> int | None:
    """The newest run's number, or None before setup was ever started."""
    from core import request_cache

    return request_cache.remember("setup.current_run", _read_current_run)


def _read_current_run() -> int | None:
    from community.models import SetupStepRecord

    row = (
        _records()
        .filter(action=SetupStepRecord.Action.STARTED)
        .order_by("-run")
        .values_list("run", flat=True)
        .first()
    )
    return row


def finished(run: int | None) -> bool:
    from community.models import SetupStepRecord

    return (
        run is not None
        and _records().filter(run=run, action=SetupStepRecord.Action.FINISHED).exists()
    )


def last_finished():
    """The newest finished run's FINISHED record (its time marks "changed
    since"), or None."""
    from community.models import SetupStepRecord

    return _records().filter(action=SetupStepRecord.Action.FINISHED).order_by("-run").first()


def step_states(run: int | None) -> dict[str, str]:
    """Step key -> "completed" or "skipped" (the latest record wins)."""
    from community.models import SetupStepRecord

    if run is None:
        return {}
    out: dict[str, str] = {}
    for step, action in (
        _records()
        .filter(
            run=run,
            action__in=[SetupStepRecord.Action.COMPLETED, SetupStepRecord.Action.SKIPPED],
        )
        .order_by("at", "id")
        .values_list("step", "action")
    ):
        out[step] = action
    return out


def steps_left(run: int | None) -> int:
    """Work steps not completed in this run (skipped ones still count)."""
    states = step_states(run)
    return sum(1 for k in WORK_STEPS if states.get(k) != "completed")


def needs_finishing() -> bool:
    """True until a run is finished, and while a newer run is open."""
    return not finished(current_run())


def _audit(action: str, actor, request, metadata: dict) -> None:
    from audit.services import record_event

    record_event(
        action,
        actor=None if actor is policy.SYSTEM else actor,
        request=request,
        metadata=metadata,
    )


def _by(actor):
    return None if actor is policy.SYSTEM else actor


def start_run(*, actor, request=None) -> int:
    """Start run N+1 (the first run is 1). Two board members starting at once
    get one run between them."""
    from community.models import SetupStepRecord

    policy.require(actor, PERMISSION)
    run = (current_run() or 0) + 1
    try:
        with transaction.atomic():
            SetupStepRecord.objects.create(
                run=run, action=SetupStepRecord.Action.STARTED, by=_by(actor)
            )
            _audit("setup.run_started", actor, request, {"run": run})
    except IntegrityError:
        return current_run()
    return run


def ensure_run(*, actor, request=None) -> int:
    """The open run, starting the first one when there is none. A finished
    run stays finished: rerunning is an explicit "Run setup again"."""
    run = current_run()
    return run if run is not None else start_run(actor=actor, request=request)


def record_step(step_key: str, *, skipped: bool = False, actor, request=None) -> int:
    from community.models import SetupStepRecord

    policy.require(actor, PERMISSION)
    if step_key not in WORK_STEPS:
        raise ValueError("Unknown setup step.")
    run = ensure_run(actor=actor, request=request)
    action = SetupStepRecord.Action.SKIPPED if skipped else SetupStepRecord.Action.COMPLETED
    with transaction.atomic():
        SetupStepRecord.objects.create(run=run, step=step_key, action=action, by=_by(actor))
        _audit(
            "setup.step_skipped" if skipped else "setup.step_completed",
            actor,
            request,
            {"step": step_key, "run": run},
        )
    from core import setup_mode

    setup_mode.check_complete(actor=actor, request=request)  # D112: ends when all are done
    return run


def finish_run(*, actor, request=None) -> int:
    from community.models import SetupStepRecord

    policy.require(actor, PERMISSION)
    run = ensure_run(actor=actor, request=request)
    if finished(run):
        return run
    try:
        with transaction.atomic():
            SetupStepRecord.objects.create(
                run=run, action=SetupStepRecord.Action.FINISHED, by=_by(actor)
            )
            _audit("setup.run_finished", actor, request, {"run": run})
    except IntegrityError:
        pass  # finished by someone else a moment ago
    return run
