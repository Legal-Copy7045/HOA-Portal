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

# A step that is also the only page behind a Settings tile (WT-038: Features
# has no page of its own) reads the tile's name as its heading, so the tile
# and the page agree (0.89.0, walkthrough P4); every other step says it is
# setup ("Setup: <title>", WT-017). Step key -> the tile's URL name.
WORK_PAGE_STEPS = {"features": "feature_settings"}


def heading(key: str, title: str) -> str:
    """The step page's <h1> and tab title."""
    return title if key in WORK_PAGE_STEPS else f"Setup: {title}"


# Setup runs in plain sections, Review last (owner 2026-12-07, b083,
# replacing the 0.69.0 two parts). B5 (0.104.0, owner 2026-12-12): the seven
# "Needed before opening" steps (BEFORE_OPENING) come first, as the one path
# the Setup guide asks the board to walk; every other section is "Review when
# ready": its defaults stand until someone gets to it.
SECTIONS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "opening",
        "Needed before opening",
        ("community", "homes", "server", "people", "security", "charge", "payments"),
    ),
    ("community", "Your community", ("documents", "branding", "features")),
    ("people", "People and sign-in", ("signin", "privacy")),
    ("email", "Email and notices", ("notices", "inbox")),
    (
        "charges",
        "Money: charges and payments",
        ("late_fees", "money_extra", "collections", "projects_claims"),
    ),
    (
        "books",
        "Money: books and planning",
        (
            "books",
            "history",
            "reimbursements",
            "surplus",
            "finance_options",
            "anomalies",
            "vendors",
        ),
    ),
    (
        "running",
        "Running the community",
        (
            # B4 (0.104.0): the old "Meetings and voting" step is four steps and
            # "Records, resale and board offices" is three (SPLIT_FROM).
            "governance",
            "votes",
            "board_decisions",
            "governance_calendar",
            "governance_records",
            "resale",
            "offices",
            "committees",
            "arc",
            "violations",
            "requests",
            "common_areas",
            "vendor_reviews",
            "volunteering",
            "help_assistant",
            "claude_connector",
            "community_guide",
            "records",
        ),
    ),
    ("server_extras", "Server extras (for the sysadmin)", ("site_use", "monitoring")),
)
# B5: the first section is the required path; the rest are listed under this.
OPENING_SECTION = "opening"
LATER_TITLE = "Review when ready"
# B4: the steps split out of an older one. Migration community 0051 gave each
# run that had recorded the older step the same record for each new step, so
# progress stays as it was; from then on each step has records of its own
# (0.104.0 review BUG-003: saving Meetings never marks Votes and elections done).
SPLIT_FROM: dict[str, str] = {
    "votes": "governance",
    "board_decisions": "governance",
    "governance_calendar": "governance",
    "resale": "governance_records",
    "offices": "governance_records",
}
SECTION_TITLES = {k: t for k, t, _ in SECTIONS}
SECTION_OF = {step: k for k, _, steps in SECTIONS for step in steps}
FINISH = "review"
SECTION_TITLES[FINISH] = "Finish"
NEEDED_TAG = "Needed before opening"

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
    # Rules this step takes by key, whatever their group: an exact key, or a
    # prefix ending in "." (owner 2026-12-02: a group that mixes topics, such
    # as "Dues", is split so each setting is on the one step where a person
    # looks for it). Claimed before any step's groups.
    keys: tuple[str, ...] = ()
    # Owner 2026-12-02 ("decide what features you want on, then configure
    # them"): the step is part of setup only while one of these features is
    # on. Empty: always part of setup.
    requires: tuple[str, ...] = ()
    # A step for the sysadmin at the end (owner 2026-12-02: pure operations
    # stay out of the board's path): listed and saved like any other, but not
    # needed to finish setup or to end initial setup mode.
    optional: bool = False
    catch_all: bool = False
    # Owner 2026-12-03 (0.69.0): "before" = must be right before owners are
    # invited; "later" = optional, can wait. ``skip`` is the one line that
    # says what skipping the step means.
    section: str = ""
    # True for the six BEFORE_OPENING steps (set by _in_sections).
    needed: bool = False
    skip: str = ""
    features: tuple[str, ...] = ()
    # (label, url name, permission) of related pages; shown when allowed.
    links: tuple[tuple[str, str, str], ...] = ()

    def claim_index(self, rule_key: str) -> int | None:
        """The position in ``keys`` of the first entry that takes this rule."""
        for i, k in enumerate(self.keys):
            if rule_key == k or (k.endswith(".") and rule_key.startswith(k)):
                return i
        return None

    def claims(self, rule_key: str) -> bool:
        return self.claim_index(rule_key) is not None


STEPS: list[Step] = [
    Step(
        "community",
        "Community details",
        "The association's legal name and the lines printed on letters and statements: "
        "the letterhead, where owners mail checks, how they reach you, and the signature.",
        kind=PROFILE,
    ),
    # b083 (coordinator, owner's question "where do I set up the actual homes
    # and addresses?"): the register has a step of its own. It is done when
    # a home is loaded and one has a current owner (``homes_check``).
    Step(
        "homes",
        "Homes and owners",
        "Load the community's homes, addresses and owners from a spreadsheet (Import homes "
        "and owners), or add them one at a time. This step is done when homes are loaded and at "
        "least one has a current owner; homes still unsold or lots not yet built are normal.",
        links=(
            ("Import homes and owners", "register_import", "ownership.manage"),
            ("Homes and owners", "lot_list", "lot.view_all"),
            # The lot map (owner 2026-12-10): name its streets.
            ("Lot map", "lot_map_settings", "lot_map.manage"),
        ),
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
        "sign-in page. They are uploaded on the Branding page; this step only shows what is set. "
        "Colors: each person can choose a light or dark mode and a color scheme under My "
        "profile, Appearance. The scheme people see until they choose their own, and on the "
        "sign-in pages, is a setting of each site: Oak Green on the live portal, Creek Blue on "
        "the test box and the development site, so no one mistakes one for another. The "
        "sysadmin of a site can change it (Site color scheme, on System administration).",
        kind=BRANDING,
        links=(
            ("Open Branding", "branding_settings", "branding.manage"),
            ("Site color scheme", "site_scheme", "site_scheme.manage"),
        ),
    ),
    Step(
        "features",
        "Features",
        "Decide which optional parts of the portal you want, then set them up: check each "
        "one you will use. The later steps follow these choices: a step or a setting for a "
        "part that is off is left out of setup (switch it on later and its step comes back "
        "as to do). A switched-off part leaves the menu; its records are kept.",
        kind=FEATURES,
    ),
    Step(
        "server",
        "Server and email",
        "Outgoing email and its provider (SMTP server, SMTP2Go or Amazon SES), the bounce mailbox, "
        "backups, the off-site copy, the payment and bank keys, the vendor document key "
        "and the USPS tracking login. A sysadmin enters the keys on Keys "
        "and connections, the off-site copy's keys included; backups themselves run on "
        "the server (System administration). This step shows where things stand. "
        "After an update whose release notes say so, a sysadmin starts a new records "
        "integrity run there (System administration, Health checks, Start a new records "
        "integrity run, with the "
        "reason the notes give). On a test system (never the production site) a sysadmin "
        "may have new releases install by themselves: System administration, Updates and "
        "restarts, Install new releases automatically.",
        kind=SERVER,
    ),
    Step(
        "people",
        "People and access",
        "Who holds board seats and offices, whether every action can be done by two people "
        "with two-step sign-in, sysadmins and invitations. Changes are made on the linked "
        "pages. The roll-out settings say how many invitation emails go out a day, when a "
        "reminder is offered and when the board is told someone hasn't signed up; printed "
        "invitation letters for owners with no email, a bouncing one or one that signs in to "
        "another account are an optional feature. So are sign-in codes by phone for people who "
        "find passkeys and apps hard: weaker than a passkey or an app (a phone number can be "
        "taken over), a few cents a code, never for the board or staff (anyone else, a "
        "person with no home yet included), and off until you switch them on. "
        "Encourage stronger sign-in nudges people who use phone codes to add a passkey or an "
        "app instead.",
        kind=PEOPLE,
        groups=("Invitations",),
        features=("paper_invitations", "phone_signin", "stronger_signin"),
    ),
    # D111/D112: the security level (a preset of the approval amounts and
    # two-person rules) and initial setup mode, which ends when every step
    # here is complete.
    Step(
        "security",
        "Security level",
        "How strict the portal's two-person rules are: High, Medium (the default) or Low. "
        "Every action that needs more than one person has its own rule on Approval rules: "
        "who must approve, any waiting period, the fallbacks and the fresh check. Each starts "
        "at the owner's starting value or, where none was chosen, the level's "
        "preset. The board can change any one rule there (stricter at once; looser after a "
        "24-hour notice), and record its own amounts. Nobody ever approves their own matter. "
        "Small journal entries, charge-backs and letters can need one board member instead of "
        "two, and standard payment plans none (on from the start; Automations). "
        "Raising the level takes effect at once; lowering it follows its approval rule "
        "(starting value: one board member and 24 hours' notice). Initial setup mode, shown here, "
        "ends when every step of this setup (all but the optional last one) is complete.",
        kind=SECURITY,
        groups=("Security",),
        links=(
            ("Security level", "security_level", "security.view"),
            ("Approval rules", "approval_rules", "approval_rules.view"),
            ("One approver on small things", "automations", "community.manage_rules"),
        ),
    ),
    Step(
        "signin",
        # Not "Sign-in and security": that is each person's own page (WT-005).
        "Account recovery rules",
        "How long a self-service account recovery waits before the person can finish it, "
        "and how long votes, proxies, contact details and automatic payments stay locked "
        "afterwards. Board members and staff ask the board for a reset instead.",
        groups=("Account recovery",),
    ),
    Step(
        "charge",
        "The monthly charge",
        "What your covenants call the regular monthly charge, how much it is, the day it is "
        "due, and whether the portal posts it on the 1st by itself. Late fees have "
        "a step of their own.",
        # The rest of the "Dues" group: the late-fee, collection and 1099
        # rules in it are claimed by key on their own steps.
        groups=("Dues",),
    ),
    Step(
        "late_fees",
        "Late fees",
        "How many days after the due date a payment counts as late, the late fee for each "
        "late month, and "
        "whether an owner's payment goes to the monthly charge before late fees and other "
        "charges. Reminders and notices are in the Collections step.",
        # "Dues" is named only for its Pennsylvania note; the rules come by key.
        groups=("Dues",),
        keys=("late_fee.grace_days", "late_fee.", "ledger.assessments_before_fees"),
    ),
    # The collection policy (0.55.0, ledger/collection_policy.py).
    Step(
        "collections",
        "Collections",
        "Your collection policy as steps: how many days past due a reminder email, the first "
        "notice, the second notice, the final notice (intent to lien) and a referral to counsel "
        "come due, the smallest past-due amount the policy acts on, and the fee for a check the "
        "bank returns. The portal shows each home's next step and its date; a person clicks "
        "every step unless the board turns on the first two notices in Automations, and nothing is "
        "charged without a rule you record here. Also the days a delinquency notice gives to "
        "bring the account current, the day of the month for a "
        "courtesy email to owners with a past-due balance, and an optional go-live grace "
        "period: from its first to its last day, balances owed before the first day carry "
        "no late fees or interest and get no new collection notice.",
        groups=("Collection policy", "Go-live grace period", "Dues"),
        keys=("collections.",),
        links=(
            ("Collections", "collections", "collections.manage"),
            ("Letters and certificates", "letters_settings", "letters.manage"),
        ),
    ),
    Step(
        "payments",
        "Online payments and automatic payments",
        "Whether owners can pay online (Stripe's hosted page) and set up automatic "
        "payments, the credit card surcharge, the amount above which an automatic payment "
        "waits for the board's review, and whether owners are told they can pay by check "
        "(by default only while online payments are off). Keys are never typed here: a "
        "sysadmin enters them on Keys and connections.",
        groups=("Online payments",),
        features=("online_payments", "autopay", "bank_feeds"),
        links=(
            (
                "Automations: bills entered, approved and matched",
                "automations",
                "community.manage_rules",
            ),
            (
                "Set up the automations that spend or write to owners",
                "automations_together",
                "community.manage_rules",
            ),
            (
                "Outside services' bills and top-ups",
                "service_costs",
                "invoice.from_service",
            ),
        ),
    ),
    Step(
        "notices",
        "Statements and notices",
        "How notices, statements and letters reach each owner (one choice per person, email "
        "or mail), paper statements for owners who chose mail (how often, and which homes), the "
        "weekly summary and text alerts. Also the print-and-mail service (PostGrid, "
        "DocuPost or Click2Mail, compared on the Print and mail service page) that can mail "
        "paper letters for you, what each piece costs, and PostGrid's monthly bill against "
        "the estimates, and whether the portal mails the paper statements by itself. "
        "Paper mail settings: printing on both sides (on by default).",
        groups=("Notices", "Print and mail service"),
        features=("sms", "push", "print_mail_service"),
        links=(
            ("Paper mail (paper statements)", "paper_mail", "mail.print"),
            # D180: printing on both sides.
            (
                "Paper mail settings (printing on both sides)",
                "paper_mail_settings",
                "mail.print",
            ),
            ("Compare the print-and-mail services", "print_mail_choice", "mail.print"),
            ("Enter PostGrid's monthly bill", "postgrid_bill", "invoice.enter"),
            ("Mail the paper statements by themselves", "automations", "community.manage_rules"),
            # D173: nothing reaches owners until a board member opens mail.
            ("Pre-launch message hold (open mail to the community)", "mail_hold", "mail_hold.view"),
        ),
    ),
    # Finance gaps (D75-D78).
    Step(
        "money_extra",
        "Special assessments and payment plans",
        "How a special assessment is split and when the owners must vote on it, whether its "
        "installments carry late fees, and how payment plans treat late fees and missed "
        "installments.",
        groups=("Special assessments", "Payment plans"),
        features=("special_assessments", "payment_plans"),
    ),
    Step(
        "reimbursements",
        "Reimbursements and the budget",
        "When an expense reimbursement needs a second approval, how next year's monthly "
        "charge is rounded when the budget is prepared, and the Declaration's cap on a "
        "yearly increase (above it the owners vote).",
        groups=("Reimbursements", "Budget preparation"),
        features=("reimbursements",),
    ),
    Step(
        "surplus",
        "Surplus and refunds",
        "What happens to a year's surplus, as your Declaration and Bylaws say: whether it is "
        "split by what each owner paid or equally per home, whether the credit stays with the "
        "home or goes with the owner who paid (a seller), and whether the board may pay it by "
        "check instead of a credit against future charges; in November, whether what is left "
        "in operating once the reserve reaches its target is credited to owners, the month, "
        "and the operating cash kept back. Also the amount at which a disbursement needs a "
        "second board approval.",
        groups=("Disbursements",),
        features=("disbursements",),
        requires=("disbursements",),
    ),
    # Finance options (D80-D85): each is an optional feature with its rules.
    Step(
        "finance_options",
        "Interest and the cash-flow forecast",
        "Interest on overdue balances (only if your Declaration allows it) and the cash-flow "
        "forecast's assumptions. Also the owners' simple finance view.",
        groups=("Interest on overdue balances", "Cash-flow forecast"),
        features=("overdue_interest", "cashflow_forecast", "owner_finance_dashboard"),
        requires=("overdue_interest", "cashflow_forecast", "owner_finance_dashboard"),
    ),
    Step(
        "projects_claims",
        "Collection costs, projects and claims",
        "Whether collection costs and attorney fees can be charged to owners, and the amounts "
        "at which a capital project, change order or insurance settlement needs two board "
        "approvals.",
        groups=("Collections legal", "Capital projects", "Insurance claims"),
        features=("collections_legal", "capital_projects", "insurance_claims"),
        requires=("collections_legal", "capital_projects", "insurance_claims"),
    ),
    Step(
        "books",
        "Books and close",
        "The association's own books: whether months and years close by themselves when "
        "everything balances, the close day, the deposit and check limits, the monthly "
        "reserve contribution and how bank lines are coded; paying bills: the amount at which "
        "an invoice needs two board approvals and a check two signatures, when an invoice "
        "over its work order's estimate or a contract's missing invoice is flagged, and "
        "printing checks for approved invoices; the federal tax return the association files "
        "(Form 1120-H or Form 1120) and its figures; "
        "and the official reporting basis "
        "(accrual unless the board changes it). Bank accounts, their funds, the categories "
        "and the basis are set on the linked pages, and so are the accounts owners' charges "
        "post to (a new install posts other owner charges to 4910 Other owner charges, apart "
        "from the 4900 Other income category).",
        # Invoices: the invoice approval limit sits with the check limit
        # (approving and paying a bill are one flow); Anomaly checks, later,
        # flag invoices just under it.
        groups=("Books and close", "Invoices"),
        features=("books", "financial_statements", "vendor_checks"),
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
        requires=("books",),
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
        requires=("historic_import", "finance_insights"),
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
        requires=("anomaly_checks",),
    ),
    Step(
        "vendors",
        "Vendors",
        "How vendors are onboarded: the emailed form's link life, the insurance the "
        "board expects, how long W-9s are kept, which documents each type of vendor provides "
        "and the association's vendor terms. The board approves every new vendor, and a "
        "vendor's first bill always needs a second person. "
        "Vendor tax forms: the W-9 comes with the form (or the board records one received by "
        "mail), with only the last 4 digits of the vendor's number; a vendor without one gets "
        'a "Request W-9" item, and in January the 1099 list (card payments and corporations '
        "left out) is on the Tax worksheet. The 1099 threshold and the expense categories "
        "reported on Form 1099-MISC (rents, other income) instead of 1099-NEC are set here. "
        "The portal can also ask vendors for certificates and W-9s by itself.",
        groups=("Vendors",),
        keys=(
            "accounting.1099_threshold_cents",
            "tax.1099_misc_categories",
            "tax.1099_rent_categories",
        ),
        features=("vendor_onboarding",),
        links=(
            ("Vendor requirements and terms", "vendor_requirements", "vendor.onboarding_configure"),
            ("W-9 retention", "vendor_w9_retention", "vendor.w9_dispose"),
            (
                "Ask for certificates and W-9s, and accept clear ones, by itself",
                "automations",
                "community.manage_rules",
            ),
            ("Year-end 1099 list", "tax_worksheet", "tax.view"),
        ),
    ),
    Step(
        "arc",
        "Architectural review",
        "Review deadlines from the Declaration, deemed approval, appeals and neighbor "
        "acknowledgments. Required submittals and the township permit rule (not needed, "
        "always needed, sometimes needed as advice only, or needed above a size) are set per "
        "type of project. The approval wording owners acknowledge, and how often they are "
        "reminded. Each home's neighbors from the development plan: one home at a time, or "
        "all at once from a spreadsheet (Import home neighbors, with a template). Whether a "
        "complete request goes straight to review.",
        groups=("Architectural review",),
        links=(
            ("ARC request types (required submittals)", "arc_project_types", "arc.configure"),
            ("Township permit rules by type of project", "arc_project_types", "arc.configure"),
            ("ARC approval wording (owners acknowledge)", "arc_approval_wording", "arc.configure"),
            ("Home neighbors", "arc_neighbors", "arc.configure"),
            ("Import home neighbors", "arc_neighbor_import", "arc.configure"),
            (
                "Check home change requests in by themselves",
                "automations",
                "community.manage_rules",
            ),
        ),
    ),
    Step(
        "violations",
        "Violations",
        "The time owners get to fix a violation and the notice before a hearing.",
        groups=("Violations",),
        features=("violations",),
        requires=("violations",),
    ),
    Step(
        "common_areas",
        "Common areas and bookings",
        "The community's common areas, whether owners can book them, and the inspections "
        "and upkeep they need (with where the rain watch measures rain).",
        kind=RULES,
        groups=("Common areas", "Inspections"),
        features=("reservations", "inspections"),
        links=(("Common area booking rules", "reservation_settings", "reservation.configure"),),
    ),
    Step(
        "requests",
        "Owner requests",
        "How quickly the board aims to answer each type of owner request, and how long new "
        "owners, contacts and tenants see their getting-started checklist. Whether the portal "
        "acknowledges a request at once.",
        groups=("Owner requests",),
        links=(("Answer routine requests at once", "automations", "community.manage_rules"),),
        features=("owner_help",),
    ),
    Step(
        "governance",
        "Meetings",
        "Meeting notice: how many days ahead owners are told of a meeting, and how the "
        "notice reaches them. Whether the portal prepares the agenda, notice and packet.",
        links=(
            ("Board permissions", "board_permissions", "board_permissions.view"),
            ("Prepare board meetings by themselves", "automations", "community.manage_rules"),
        ),
        groups=("Meetings",),
        # Catch-all only as a safety net: every group in community/rules.py
        # must be named by a step (a guard test fails otherwise).
        catch_all=True,
    ),
    Step(
        "votes",
        "Votes and elections",
        "For formal votes and elections: the quorum, the passing share for each type of "
        "vote, the shortest voting period, whether the board may close voting early and "
        "whether owners see the turnout while voting is open.",
        groups=("Voting", "Voting thresholds"),
        features=("votes", "elections", "surveys"),
    ),
    Step(
        "board_decisions",
        "Board decisions",
        "How the board decides agenda items without a meeting (unanimous, or a majority where "
        "the Bylaws allow it), how long a written consent stays open, which items need a "
        "meeting owners may attend and which topics may be private (executive session).",
        links=(("Board permissions", "board_permissions", "board_permissions.view"),),
        groups=("Board decisions",),
    ),
    Step(
        "governance_calendar",
        "Calendar",
        "Which yearly governance topics the portal puts on the board agenda and how far "
        "ahead, and the base operational calendar's timing: how often the board meets, the "
        "annual meeting's month, the budget meeting and its publications.",
        links=(("Base operational calendar", "base_calendar", "meeting.manage"),),
        groups=("Governance calendar", "Operational calendar"),
    ),
    Step(
        "governance_records",
        "Records requests",
        "How quickly the association answers an owner's request to see its records.",
        groups=("Records",),
    ),
    Step(
        "resale",
        "Resale",
        "Resale certificates, and the capital contribution a buyer pays on a sale (amount, "
        "fund, exemptions).",
        groups=("Resale",),
    ),
    Step(
        "offices",
        "Board offices",
        "What the Bylaws say each board office does (shown on Who can do what) and, when the "
        "board narrows an action to certain offices on Board permissions, how long an item "
        "waits for them before any board member may act.",
        links=(("Board permissions", "board_permissions", "board_permissions.view"),),
        groups=("Board offices",),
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
        requires=("vendor_reviews",),
    ),
    Step(
        "volunteering",
        "Volunteering",
        "Whether neighbors may share jobs: taking turns at mowing the common land, shifts on a "
        "clean-up day, or a list to ask when help is needed (off until you switch it on). A "
        "committee writes each activity and covers any gap; volunteers accept the volunteer "
        "terms first. Have the association's attorney and insurer review the terms before the "
        "first activity.",
        features=("volunteering",),
        links=(
            ("Volunteering", "volunteer_board", "volunteer.view_all"),
            ("Volunteer terms", "volunteer_terms_adopt", "volunteer.terms_adopt"),
        ),
        requires=("volunteering",),
    ),
    Step(
        "help_assistant",
        "Help assistant",
        "Whether people may ask questions in plain words and get answers quoted from the Help "
        "guides and the governing documents (AI; off until you switch it on, and a second "
        "board member agrees), how many questions one person may ask, and how long questions "
        "are kept without names. The monthly AI limit is on Server warnings.",
        groups=("Help assistant",),
        features=("help_assistant", "sms_helper"),
        requires=("help_assistant",),
    ),
    Step(
        "claude_connector",
        "Claude connector",
        "Whether board members may connect Claude (Anthropic's AI assistant) to the portal and "
        "ask it what needs the board, their own items, the calendar, architectural requests, "
        "violations, owner requests, inspections, meetings, elections, homes past due and unpaid "
        "vendor bills (off until a board member switches it on). "
        "Claude reads only what that member's pages show and can't change anything; owners' "
        "details it reads go to Anthropic. Each member connects from their own Claude connector "
        "page.",
        features=("claude_connector",),
        links=(("Your Claude connector", "connector_page", "connector.use"),),
        requires=("claude_connector",),
    ),
    Step(
        "community_guide",
        "Community guide",
        "Everyday answers owners look for and Acorn reads: trash and recycling, utilities, the "
        "township, taxes, snow, mail, schools and safety. Fill in the ready-made topics (or "
        "import a file of answers), switch off what doesn't apply, and add your own questions "
        "and answers when Acorn keeps getting asked something it can't answer.",
        groups=("Community guide",),
        features=("community_guide",),
        links=(("Community guide", "community_guide_manage", "community_guide.edit"),),
        requires=("community_guide",),
    ),
    Step(
        "records",
        "Renewals and records retention",
        "When the board is reminded of insurance renewals, vendors' insurance certificates "
        "and contract notice deadlines, any insurance minimums the documents set (optional, "
        "compared with the policies on file), and how long each type of document is kept "
        "before the board may dispose of it.",
        groups=("Renewals", "Insurance requirements", "Document retention"),
        features=("renewals", "records_retention"),
        links=(
            ("Renewals", "renewals", "renewals.view"),
            ("Records retention", "records_retention", "records_retention.manage"),
        ),
        requires=("renewals", "records_retention"),
    ),
    Step(
        "privacy",
        "Privacy and retention",
        "How long contact details of people who have left are kept.",
        groups=("Privacy",),
        links=(("Contact retention", "retention", "retention.manage"),),
    ),
    # The social committee (owner 2026-12-04, 0.72.0): each committee's kind,
    # sender name and budget line are set on its own page by the board.
    Step(
        "committees",
        "Committees and the social committee",
        "On each committee's page (Change settings) the board chooses its "
        "type (a social committee runs its own community events: it adds them to everyone's "
        "calendar, takes RSVPs, keeps a bring list and announces them without board sign-off), "
        'the sender name on its emails (for example "Oak Creek Social Committee"; the '
        "sending address stays the association's, the name may not contain Board or Manager "
        "and must differ from the association's own) and the budget line its spending is "
        "shown against. A committee approves no spending: contracts and purchases go to the "
        "board. Replies to a committee's emails go to the committee, not the board.",
        features=("committees",),
        requires=("committees",),
        links=(("Committees", "committees", "committee.view"),),
    ),
    # The association inbox (0.70.0).
    Step(
        "inbox",
        "Association inbox",
        "Connect the association's own email inbox so every email "
        "conversation with an owner is kept in the portal. A sysadmin enters the inbox's "
        "login and the reply address on Keys and connections (Association inbox); then "
        "switch the feature on here. Replies to portal emails land on their request, ARC "
        'request, notice or work order, marked "by email"; everything else waits in the '
        "Inbox for the board and the manager to sort. In Community settings, Association "
        "inbox, set the management company name (owners see it on every board reply, or "
        '"The board" when blank), the topic addresses (arc@, finance@, records@, '
        "board@, and invoices@ for vendors' bills, which owners are never shown), how long full "
        "original emails are kept, and the block list. Read documents, beside each topic "
        "address, sends the files in new mail to that address to Google Gemini and opens the "
        "matching form filled in (a bill, an ARC request) for a person to check: off until the "
        "board switches it on, and nothing is saved by itself. What owners "
        "see: board replies signed with that one name, never a board member's name; their "
        'own emailed replies marked "sent by email"; the topic addresses on the help '
        "page, in the welcome letter and in My requests. An email never approves, votes, "
        "pays or changes anyone's details. To sort mail faster (0.74.0), the same section "
        "keeps the board's filing rules (mail from an address or domain, or with words in "
        "its subject, gets a tag checked or suggested and an item suggested; a person still "
        "files it) and saved replies (text with the person's name and home filled in, "
        "edited before Send, never sent by itself). Waiting email is colored by age against "
        "the records response time (Records requests step). Board members "
        "get a daily Inbox email "
        "with counts and the oldest waiting emails, no message text; each turns it off for "
        "their own login on the Inbox page.",
        features=("inbox",),
        links=(
            ("Inbox", "inbox", "inbox.view"),
            ("Community settings (Association inbox)", "community_settings", "lot.view_all"),
        ),
        optional=True,
    ),
    # Site use and Microsoft Clarity (owner 2026-12-05, Monday list items 15-16).
    Step(
        "site_use",
        "Site use and Microsoft Clarity",
        "The portal counts by itself which pages people open and where "
        "they go next, by role and by phone or computer: daily totals only, never who, "
        "kept 13 months. Searches are counted the same way, with the words searched kept "
        "90 days (no numbers, email addresses or phone numbers, never who searched). The "
        'board reads them on Site use (a number under 3 reads "fewer than 3"), with how many '
        "owners finish, skip or leave each step of setting up their account. "
        "Microsoft Clarity adds recordings and heatmaps of how pages are "
        "used: off until a board member or the sysadmin enters the Clarity project ID and "
        "switches it on (no second person; the board is emailed). Masking: Strict (everything "
        "on the page and everything typed masked) or Show the portal's own wording (menus, "
        "labels and headings shown; names, addresses, amounts and everything typed stay "
        "masked). It covers activating and setting up an account, and each page it records "
        "there links to the privacy policy, which explains it. "
        "Clarity never loads where a code, password or passkey is typed or shown, or on "
        "sign-in, payment, voting, document, inbox, Keys and connections or system pages. "
        "While it is on, the Help page and the public privacy policy tell everyone. A board "
        "member can reword the privacy policy, which anyone can read without signing in.",
        links=(
            ("Site use", "site_use", "analytics.view"),
            ("Microsoft Clarity", "clarity_settings", "clarity.manage"),
            ("Privacy policy", "privacy_policy_edit", "help.edit"),
        ),
        optional=True,
    ),
    Step(
        "monitoring",
        "Server warnings (optional, for the sysadmin)",
        "Optional, and usually the sysadmin's choice: how early the sysadmins are warned "
        "that the server's disk is filling up, the daily and monthly email limits the board "
        "is warned at (0.87.0; nothing is ever stopped), "
        "whether the disaster recovery test runs once a quarter and how long a "
        "release runs on the test box before production installs it. Everything "
        "else about the server is on the Server and email step.",
        groups=("Server warnings", "Releases"),
        links=(("The Gemini key's plan", "service_costs", "system.service_costs"),),
        optional=True,
    ),
    Step(
        "review",
        "Review",
        "Every decision on one page. Anything still at its default is flagged, and so is a "
        "setting from your documents, a board resolution or the law that has no citation "
        "(working choices such as reminder timing need none); Change takes you back to its "
        "step.",
        kind=REVIEW,
    ),
]

# Owner 2026-12-03 (0.69.0): "Needed before opening" is what the portal needs
# to send letters, take payments and sign people in; everything else keeps
# working on its defaults. Each step says in one line what skipping it means.
BEFORE_OPENING = ("community", "homes", "server", "people", "security", "charge", "payments")
SKIP_NOTES: dict[str, str] = {
    "community": "Letters, statements and emails would carry no association name or address.",
    "homes": "No homes or owners are loaded, so no one can be invited and no charges post.",
    "server": "Email would not go out, so invitations and sign-in links could not be sent.",
    "people": "No one could be invited, and actions needing two people could not be finished.",
    "security": "The Medium level stays, which is a safe default; raise it later.",
    "charge": "Monthly charges would not post and statements would be empty.",
    "payments": "Owners could not pay online; they would pay by check.",
    "documents": "The portal proposes no settings from your documents; type each one yourself.",
    "branding": "The default leaf logo and a plain sign-in page stay.",
    "features": "Every feature stays at its default (on or off); change it any time.",
    "signin": "The default recovery waits stay.",
    "late_fees": "No late fees post by themselves; the board adds them by hand.",
    "collections": "No collection steps or reminder dates are suggested for past-due homes.",
    "notices": (
        "Notices go by the default channels (each owner gets their own notice); no paper mail "
        "service is set up."
    ),
    "money_extra": "Special assessments and payment plans use default splits and late-fee rules.",
    # D181 (the inventory's finding): skipping keeps the approval rule's
    # amount (the security level's preset), so a second approval is still needed.
    "reimbursements": (
        "Reimbursements keep the security level's amount for a second approval (Approval "
        "rules) and budgets round to defaults."
    ),
    "surplus": "A year's surplus has no recorded rule; the board decides each year.",
    "finance_options": "No interest is charged on overdue balances and there is no forecast.",
    "projects_claims": "Collection costs are not charged; projects and claims use default limits.",
    "books": "The books close and pay bills with default limits.",
    "history": "No figures from before the portal; trends start at today.",
    "anomalies": "The daily financial checks use their default limits.",
    "vendors": "Vendors are onboarded with the default form and insurance terms.",
    "arc": "Architectural review uses the default deadlines; deemed approval is not recorded.",
    "violations": "Violations use the default time to fix and notice before a hearing.",
    "common_areas": "Owners cannot book common areas until you add them.",
    "requests": "Owner requests use the default answer-time targets.",
    "governance": "Meetings use the default notice.",
    "votes": "Votes and elections use the default quorum and passing share.",
    "board_decisions": "The board decides without a meeting only when every member agrees.",
    "governance_calendar": "The board calendar and its yearly topics use the defaults.",
    "governance_records": "Records requests use the default answer time.",
    "resale": "Resale certificates and the capital contribution use the defaults.",
    "offices": "No office duties are recorded; Board permissions keeps the default wait.",
    "vendor_reviews": "Residents cannot review vendors; it stays off.",
    "volunteering": "Neighbors cannot sign up to volunteer; it stays off.",
    "help_assistant": "Nobody can ask the help assistant; it stays off.",
    "claude_connector": "Board members can't connect Claude; it stays off.",
    "community_guide": "The guide shows Pennsylvania's extra topics; fill it in any time.",
    "records": "Renewal reminders and document retention use the defaults.",
    "privacy": "Former residents' contact details are kept for the default time.",
    "committees": "Committees stay general; their emails go out under the association's name.",
    "inbox": "Board mail stays in the outside mailbox; replies by email are not added to requests.",
    "site_use": "Site use is still counted; Microsoft Clarity stays off.",
    "monitoring": "The sysadmin keeps the default server warnings.",
}


def _in_sections(steps: list[Step]) -> list[Step]:
    """Steps in the order of SECTIONS, Review last. Progress is by key, so
    moving a step never loses its record."""
    from dataclasses import replace

    by_key = {s.key: s for s in steps}
    unplaced = [k for k in by_key if k not in SECTION_OF and by_key[k].kind != REVIEW]
    if unplaced:
        raise RuntimeError(f"Setup steps in no section: {unplaced}")
    ordered = [k for _, _, ks in SECTIONS for k in ks]
    missing = [k for k in ordered if k not in by_key]
    if missing:
        raise RuntimeError(f"Section lists unknown steps: {missing}")
    out = [
        replace(
            by_key[k],
            section=SECTION_OF[k],
            needed=k in BEFORE_OPENING,
            skip=SKIP_NOTES.get(k, ""),
        )
        for k in ordered
    ]
    out += [
        replace(s, section=FINISH, skip=SKIP_NOTES.get(s.key, ""))
        for s in steps
        if s.kind == REVIEW
    ]
    return out


STEPS = _in_sections(STEPS)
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
    # The association inbox's login and reply address (0.70.0).
    "inbox": ("inbox",),
    # The rain watch's weather key, next to the community's location (2026-12-19).
    "common_areas": ("weather",),
    "server": (
        "smtp2go",
        "ses",
        "smtp",
        "bounce",
        # The association inbox (0.70.0); part 3 adds its own wizard step.
        "inbox",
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
        # The outside heartbeat (0.119.0).
        "heartbeat",
        # The weather for the rain watch and the helper (2026-12-19).
        "weather",
        # Cloudflare's bill for Outside service costs (D-SERVICE-COSTS).
        "cloudflare_billing",
        # The daily check-in with the provider's control portal (D-CONTROL-CHECKIN).
        "control_portal",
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
# Steps a run must complete before it counts as done; Review is the finish.
# B5 (0.104.0, owner 2026-12-12): only the "Needed before opening" steps; the
# rest are reviewed when ready and their defaults stand meanwhile.
WORK_STEPS = [k for k in KEYS if k != "review" and BY_KEY[k].needed and not BY_KEY[k].optional]


# --- Which steps and settings are part of setup (features) -------------------------------
# A rule group (or one rule) that only matters while a feature is on: shown,
# counted and flagged only then (any of the listed features on). A key entry
# wins over its group's.
GROUP_FEATURES: dict[str, tuple[str, ...]] = {
    "Disbursements": ("disbursements",),
    "Books and close": ("books",),
    "Anomaly checks": ("anomaly_checks",),
    "Special assessments": ("special_assessments",),
    "Payment plans": ("payment_plans",),
    "Reimbursements": ("reimbursements",),
    "Interest on overdue balances": ("overdue_interest",),
    "Collections legal": ("collections_legal",),
    "Cash-flow forecast": ("cashflow_forecast",),
    "Capital projects": ("capital_projects",),
    "Insurance claims": ("insurance_claims",),
    "Print and mail service": ("print_mail_service",),
    "Violations": ("violations",),
    "Vendor reviews": ("vendor_reviews",),
    "Help assistant": ("help_assistant",),
    "Community guide": ("community_guide",),
    "Renewals": ("renewals",),
    "Inspections": ("inspections",),
    "Insurance requirements": ("renewals",),
    "Document retention": ("records_retention",),
    "Vendors": ("vendor_onboarding",),
    "Voting": ("votes", "elections"),
    "Voting thresholds": ("votes",),
    "Records": ("records_requests",),
}
KEY_FEATURES: dict[str, tuple[str, ...]] = {
    # The dashboard's weather and the helper's remark need these with inspections off too.
    "weather.location": (),
    "weather.dashboard": (),
    "weather.read_minutes": (),
    "payments.credit_card_surcharge_bp": ("online_payments",),
    "payments.autopay_review_cents": ("autopay",),
    "payments.show_processing_costs": ("online_payments",),
    **{
        f"payments.cost_{m}_{part}": ("online_payments",)
        for m in ("bank", "debit", "credit")
        for part in ("bp", "fixed_cents", "cap_cents")
    },
    "invitations.letter_days": ("paper_invitations",),
    "statements.pay_code_days": ("statement_pay_codes",),
    # The year-end tax figures need the books; the 1099 rules do not.
    "tax.hoa_rate_bp": ("books",),
    "tax.nonqualifying_accounts": ("books",),
    "tax.federal_form": ("books",),
    "tax.nonresidential_lots": ("books",),
}


def _feature_states(states=None) -> dict[str, bool]:
    if states is not None:
        return states
    from core import features

    return features.states()


def _any_on(keys: tuple[str, ...], states: dict[str, bool]) -> bool:
    from core import features

    return any(
        states.get(k, features.BY_KEY[k].default if k in features.BY_KEY else True) for k in keys
    )


def rule_active(spec, states=None) -> bool:
    """Whether a rule is part of setup: its feature (if any) is on."""
    needs = KEY_FEATURES.get(spec.key, GROUP_FEATURES.get(spec.group, ()))
    return not needs or _any_on(needs, _feature_states(states))


def step_active(step_key: str, states=None) -> bool:
    step = BY_KEY[step_key]
    return not step.requires or _any_on(step.requires, _feature_states(states))


def active_keys(states=None) -> list[str]:
    """The steps of setup with today's features, in order."""
    states = _feature_states(states)
    return [k for k in KEYS if step_active(k, states)]


def active_work_steps(states=None) -> list[str]:
    """The steps a run must complete: part of setup and not optional."""
    return [k for k in active_keys(states) if k in WORK_STEPS]


def number(step_key: str, states=None) -> int:
    """The step's place among the steps that are part of setup (an inactive
    step: the place it would take)."""
    keys = active_keys(states)
    if step_key in keys:
        return keys.index(step_key) + 1
    return sum(1 for k in keys if KEYS.index(k) < KEYS.index(step_key)) + 1


def neighbours(step_key: str, states=None) -> tuple[str | None, str | None]:
    """The previous and next steps that are part of setup."""
    keys = active_keys(states)
    i = KEYS.index(step_key)
    before = [k for k in keys if KEYS.index(k) < i]
    after = [k for k in keys if KEYS.index(k) > i]
    return (before[-1] if before else None, after[0] if after else None)


# --- Which rules each step shows ---------------------------------------------------------


def assign_rules(registry=None) -> dict[str, list]:
    """Step key -> the RuleSpecs it shows, in the step's group order and then
    registry order. Every rule lands in exactly one step: the step that claims
    its key, else the first step naming its group (and prefix), else the
    catch-all."""
    from community import rules

    registry = rules.REGISTRY if registry is None else registry
    catch = next(s for s in STEPS if s.catch_all)
    out: dict[str, list] = {s.key: [] for s in STEPS}
    for spec in registry.values():
        claimed = [step for step in STEPS if step.claims(spec.key)]
        if claimed:
            out[claimed[0].key].append(spec)
            continue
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
        out[step.key].sort(
            key=lambda s, step=step: (
                order.get(s.group, len(order)),
                step.claim_index(s.key) or 0,
            )
        )
    return out


def unmapped_groups(registry=None) -> set[str]:
    """Rule groups no step names: they would fall into the catch-all step
    silently. Always empty in a correct build (guard test, D61)."""
    from community import rules

    registry = rules.REGISTRY if registry is None else registry
    named = {g for s in STEPS for g in s.groups}
    return {spec.group for spec in registry.values()} - named


def rules_for(step_key: str) -> list:
    """Every rule of the step, whatever the features (the guard tests)."""
    return assign_rules()[step_key]


def visible_rules(step_key: str, states=None) -> list:
    """The step's rules that are part of setup: those of switched-off
    features are left out (not shown, saved or flagged)."""
    states = _feature_states(states)
    return [spec for spec in assign_rules()[step_key] if rule_active(spec, states)]


def open_rules(states=None) -> list:
    """The rules that still need a value or a citation, in the steps' order: the one set
    Settings, My items, Community settings and Settings that need attention all count
    (WD-015). A switched-off feature's rules wait until it is on."""
    from community.rules import rules_needing_attention

    states = _feature_states(states)
    needing = {s.key for s in rules_needing_attention()}
    return [
        spec
        for key, specs in assign_rules().items()
        if step_active(key, states)
        for spec in specs
        if spec.key in needing and rule_active(spec, states)
    ]


def step_rule_counts(states=None) -> dict[str, dict[str, int]]:
    """B4 (0.104.0): step key -> how many settings it holds today and how
    many still need attention (a value or citation missing, or a proposal
    from the documents waiting). One pass for the whole step list."""
    from community import docread
    from community.rules import rules_needing_attention

    states = _feature_states(states)
    needing = {s.key for s in rules_needing_attention()}
    waiting = set(docread.pending())
    out = {}
    for key, specs in assign_rules().items():
        shown = [spec for spec in specs if rule_active(spec, states)]
        out[key] = {
            "settings": len(shown),
            "attention": sum(1 for spec in shown if spec.key in needing or spec.key in waiting),
        }
    return out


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


def homes_check() -> dict:
    """Homes without an address or without a current owner. ``ok`` once at
    least one home is loaded and none is missing either (the Homes and owners
    step is done by the data, not by a click)."""
    from community.models import Lot, Ownership

    lots = Lot.objects.unscoped("setup homes check")
    owned = set(
        Ownership.objects.unscoped("setup homes check").active().values_list("lot_id", flat=True)
    )
    total = no_address = no_owner = 0
    for lot in lots:
        total += 1
        no_address += 0 if lot.has_address else 1
        no_owner += 0 if lot.pk in owned else 1
    return {
        "total": total,
        "no_address": no_address,
        "no_owner": no_owner,
        "ok": total > no_owner,  # at least one home loaded and at least one with a current owner
    }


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


def data_states(run: int | None) -> dict[str, str]:
    """``step_states`` plus the steps the data completes: Homes and owners is
    done once a home is loaded and at least one has a current owner (unsold
    homes and lots still being built are normal), whatever was
    clicked. Used for every count and badge; the records stay clicks only."""
    out = step_states(run)
    if run is None:
        return out
    if homes_check()["ok"]:
        out["homes"] = "completed"
    elif out.get("homes") == "completed":
        # D-SETUP-HOMES-REAL: "Save and next" pressed on Homes and owners
        # with no owned home loaded is a step passed over, not done, so the
        # review never reads "Ready to open" and initial setup mode stays on.
        out["homes"] = "skipped"
    if out.get("server") == "completed" and not _email_set_up():
        # D-SETUP-EMAIL-REAL (full review 1228 O4): "Save and next" pressed on
        # Server and email while nothing can send email is a step passed over.
        out["server"] = "skipped"
    return out


def _email_set_up() -> bool:
    from core import health

    try:
        return health.email_set_up()
    except Exception:  # an unreadable key is shown on the step; the click stands
        return True


def steps_left(run: int | None) -> int:
    """Work steps not completed in this run (skipped ones still count); a
    step of a switched-off feature is not part of setup and does not count."""
    states = data_states(run)
    return sum(1 for k in active_work_steps() if states.get(k) != "completed")


def every_step_left(run: int | None) -> int:
    """Steps of setup today not completed in this run, the sysadmin's optional
    ones aside: what still keeps initial setup mode on (D112). B5 (0.104.0,
    owner 2026-12-12 "as long as you can open it back up again"): the shorter
    required path changes what setup asks for, not when setup mode ends."""
    states = data_states(run)
    return sum(1 for k in step_keys() if not BY_KEY[k].optional and states.get(k) != "completed")


def step_keys(states=None) -> list[str]:
    """The steps that are part of setup today, Review excluded, in order."""
    return [k for k in active_keys(states) if BY_KEY[k].kind != REVIEW]


def needed_keys(states=None) -> list[str]:
    """The "Needed before opening" steps that are part of setup today."""
    return [k for k in step_keys(states) if BY_KEY[k].needed]


def section_keys(section: str, states=None) -> list[str]:
    return [k for k in step_keys(states) if BY_KEY[k].section == section]


def progress(run: int | None) -> dict:
    """The two counts (needed before opening; all steps) and the one line
    that says where setup stands. A skipped step is not done."""
    states = data_states(run)
    keys = step_keys()
    needed = needed_keys()

    def count(ks):
        done = sum(1 for k in ks if states.get(k) == "completed")
        return {"done": done, "total": len(ks), "left": len(ks) - done}

    n, a = count(needed), count(keys)
    if n["left"]:
        text = (
            f"{NEEDED_TAG}: {n['done']} of {n['total']} done"
            f" \u00b7 All steps: {a['done']} of {a['total']} done"
        )
    elif a["left"]:
        text = f"Ready to open \u00b7 All steps: {a['done']} of {a['total']} done"
    else:
        text = "Ready to open \u00b7 Every step is done"
    return {"needed": n, "all": a, "text": text}


def position(step_key: str) -> tuple[int, int, str]:
    """(place, steps in setup, section) of a step, numbered continuously
    across the sections. Review is not numbered."""
    section = BY_KEY[step_key].section
    keys = step_keys()
    if step_key in keys:
        return keys.index(step_key) + 1, len(keys), section
    before = [k for k in keys if KEYS.index(k) < KEYS.index(step_key)]
    return len(before) + 1, len(keys), section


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
    if step_key not in KEYS or step_key == "review":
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
