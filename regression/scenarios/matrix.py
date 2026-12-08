"""The role x function matrix of the persona suite (B083).

``FUNCTIONS`` lists every function the scenarios walk, by a stable key, with
its area, a title, the catalogue files (``regression/catalogue/*.yaml``) it
belongs to, and the personas whose outcome the matrix expects to see tested
(``who``: every persona by default). A scenario marks itself
``@pytest.mark.scenario("<function>")`` (and its persona, by marker or the
``who`` parameter); ``conftest.py`` writes each result per worker to
``regression/out/scenarios/results-*.json``.

``python3 -m regression.scenarios.matrix`` merges those files into
``regression/out/scenarios-coverage.json`` and ``scenarios-coverage.md``:
for every function x persona, pass, fail, skip or not covered; per function,
which personas are covered; and the totals. The stage ``scenarios`` of
``regression/run.py`` runs it after the tests. ``--check`` exits 1 when a
function in ``FUNCTIONS`` has no scenario at all, or a scenario names a
function that is not listed.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path

from regression.scenarios.personas import (
    EMAIL_OWNERS,
    KEYS,
    LOGINS,
    OWNER_LOGINS,
    OWNERS,
    PAPER_OWNERS,
    PERSONAS,
)

HERE = Path(__file__).resolve().parent
OUT = HERE.parent / "out"
RESULTS = OUT / "scenarios"

ALL = KEYS
SIGNED_IN = LOGINS


@dataclass(frozen=True)
class Function:
    key: str
    area: str
    title: str
    catalogue: tuple[str, ...]
    who: tuple[str, ...] = ALL


F = Function
_BOARD = ("president", "treasurer", "secretary", "director")
_OWNERS = tuple(OWNERS)
_EMAIL_OWNERS = EMAIL_OWNERS
_PAPER = PAPER_OWNERS
_NOT_DEED = ("tenant", "authorized", "view_only", "household_no_login", "former_owner")
_WITH_MFA = tuple(k for k in LOGINS if k != "unenrolled")
# The books area walks every login and the visitor (refused ones included).
_BOOKS_WALKED = (*LOGINS, "anonymous")
FUNCTIONS: tuple[Function, ...] = (
    # Sign-in and access
    F(
        "auth.sign_in",
        "Sign-in",
        "Password then authenticator code signs in",
        ("accounts.yaml",),
        _WITH_MFA,
    ),
    F(
        "auth.password_only_refused",
        "Sign-in",
        "A password alone never signs in",
        ("accounts.yaml",),
        _WITH_MFA,
    ),
    F(
        "auth.unenrolled_only_enrolls",
        "Sign-in",
        "A login without a second factor can only enroll",
        ("accounts.yaml",),
        ("unenrolled",),
    ),
    F(
        "auth.anonymous_refused",
        "Sign-in",
        "Nothing but sign-in and the vendor form is open anonymously",
        ("accounts.yaml", "hardening.yaml"),
        ("anonymous",),
    ),
    F(
        "access.permission_rules",
        "Access",
        "Permission map rules per role (manager never decides, sysadmin no owner data, former owner read-only...)",
        ("people_homes_roles.yaml", "role_map.yaml"),
        tuple(k for k in LOGINS if k not in ("authorized",)),
    ),
    F(
        "access.home_pages",
        "Access",
        "Another home's page 404; My account shows own homes only",
        ("homeowner_ux.yaml", "owner_pages_054.yaml"),
        _WITH_MFA,
    ),
    F(
        "access.board_pages",
        "Access",
        "Homes list and System status refused to everyone else",
        ("board_pages_067.yaml",),
        _WITH_MFA,
    ),
    F(
        "sysadmin.no_owner_data",
        "Staff",
        "Sysadmin: no owner data page opens",
        ("people_homes_roles.yaml",),
        ("sysadmin",),
    ),
    # Household and people
    F(
        "household.rsvp",
        "Events",
        "Household RSVP: every co-owner and authorized contact answers together",
        ("events_077.yaml", "events_082.yaml"),
        (
            "joint_a",
            "joint_b",
            "authorized",
            "mixed_sole",
            "mixed_joint",
            "sole_owner",
            "two_lots",
            "director",
            "tenant",
            "view_only",
            "former_owner",
        ),
    ),
    F(
        "events.visibility",
        "Events",
        "Member events reach residents; board events stay with the board",
        ("events.yaml",),
        _WITH_MFA,
    ),
    F(
        "account_change.request",
        "People",
        "Owner asks to add a contact; another board member decides",
        ("people_homes_roles.yaml",),
        (
            "sole_owner",
            "joint_a",
            "mixed_sole",
            "two_lots",
            "authorized",
            "view_only",
            "tenant",
            "former_owner",
            "sysadmin",
            "manager",
            "president",
        ),
    ),
    # Notices and mail
    F(
        "notice.recipients",
        "Notices",
        "Who gets official notices: consent, paper, no login, contacts never",
        ("paper_mail.yaml",),
        (*_EMAIL_OWNERS, *_PAPER, *_NOT_DEED, "manager", "auditor", "sysadmin"),
    ),
    F(
        "notice.special_assessment",
        "Notices",
        "Special assessment notice: emails to email owners, paper letters for the rest",
        ("finance_gaps.yaml", "paper_mail.yaml", "assessment_fixes_082.yaml"),
        (*_EMAIL_OWNERS, *_PAPER, *_NOT_DEED, "manager"),
    ),
    F(
        "notice.meeting",
        "Notices",
        "Meeting notice: emailed by the worker, then Prepare paper notices",
        ("calendar_meetings.yaml", "paper_mail.yaml"),
        (
            *_EMAIL_OWNERS,
            *_PAPER,
            *_NOT_DEED,
            "manager",
            "sole_owner",
            "committee_chair",
            "sysadmin",
        ),
    ),
    F(
        "notice.announcement",
        "Notices",
        "Announcements reach everyone who can read the audience",
        ("streamline_community.yaml",),
        _WITH_MFA,
    ),
    # Money
    F(
        "ledger.balances",
        "Finance",
        "Balances: credit, arrears, two homes, the sold home",
        ("payments.yaml", "statements.yaml"),
        (*_OWNERS, "former_owner"),
    ),
    F(
        "ledger.charge_reversal",
        "Finance",
        "Charge reversal: manager proposes, a board member approves, never own home",
        ("charge_reversals_054.yaml",),
        (
            *_BOARD,
            "manager",
            "auditor",
            "sole_owner",
            "arc_reviewer",
            "sysadmin",
            "tenant",
            "committee_chair",
        ),
    ),
    F(
        "special_assessment.levy",
        "Finance",
        "Levy a special assessment: board only, every home charged, audit",
        ("finance_gaps.yaml",),
        _WITH_MFA,
    ),
    F(
        "collections.case",
        "Finance",
        "Collection case on the home in arrears: board steps, never own home",
        ("collections_055.yaml",),
        (*_BOARD, "manager", "auditor", "arrears_owner", "sole_owner", "tenant", "sysadmin"),
    ),
    F(
        "autopay.state",
        "Finance",
        "Automatic payments: on for its owner only; others' page refused",
        ("payments.yaml",),
        (*_OWNERS, "tenant", "view_only", "former_owner", "manager", "sysadmin"),
    ),
    # Governance
    F(
        "vote.ballots",
        "Governance",
        "Formal vote: one ballot per home, co-owners told, non-owners none",
        ("governance.yaml", "who_votes_counts_067.yaml"),
        (
            *OWNER_LOGINS,
            "tenant",
            "authorized",
            "view_only",
            "former_owner",
            "manager",
            "auditor",
            "sysadmin",
        ),
    ),
    F(
        "arc.request",
        "ARC",
        "ARC request: owners apply, others 404, reviewers open it, applicant recused, manager never decides",
        ("arc_approval_ack.yaml",),
        (
            "sole_owner",
            "joint_a",
            "authorized",
            "two_lots",
            "arc_reviewer",
            "tenant",
            "view_only",
            "former_owner",
            "manager",
            "sysadmin",
            "committee_member",
            *_BOARD,
        ),
    ),
    F(
        "owner_request.submit",
        "Requests",
        "Owner request: owners, contacts and tenants file; board told; others 404",
        ("homeowner_ux.yaml",),
        (
            "sole_owner",
            "joint_a",
            "joint_b",
            "authorized",
            "tenant",
            "two_lots",
            "paper_owner",
            "view_only",
            "former_owner",
            "sysadmin",
            "manager",
            "auditor",
            "committee_chair",
        ),
    ),
    F(
        "committee.space",
        "Committees",
        "Committee space and surveys: own committee only",
        ("social_committee_072.yaml", "surveys.yaml"),
        (
            "committee_chair",
            "committee_member",
            "other_committee",
            "sole_owner",
            "tenant",
            "former_owner",
            "sysadmin",
            *_BOARD,
        ),
    ),
    # Vendors
    F(
        "vendor.onboarding_form",
        "Vendors",
        "Vendor form shows nothing without its link; review pages need the board",
        ("vendor_onboarding.yaml",),
        ("vendor", "anonymous"),
    ),
    # People and governance, second batch (test_people_governance_more.py)
    F(
        "violation.report",
        "Compliance",
        "Violation: board/manager report and notice; owner sees it after the notice; notice sent by email or Paper mail; others 404; manager never decides; never on own home",
        ("governance.yaml", "document_send_071.yaml"),
        (
            *_BOARD,
            "manager",
            "sole_owner",
            "paper_owner",
            "tenant",
            "arc_reviewer",
            "auditor",
            "sysadmin",
            "joint_a",
            "view_only",
            "former_owner",
            "committee_chair",
        ),
    ),
    F(
        "records_request.submit",
        "Governance",
        "Records request: owners file; the other board members get it in My items; others 404; non-owners refused",
        ("governance.yaml",),
        (
            "sole_owner",
            "joint_a",
            "two_lots",
            "paper_owner",
            "president",
            "tenant",
            "authorized",
            "view_only",
            "former_owner",
            "sysadmin",
            "manager",
            "committee_member",
        ),
    ),
    F(
        "document.visibility",
        "Documents",
        "A home's document for that home and the board side only; board documents for the board side only",
        ("documents_renewals.yaml",),
        (
            "joint_a",
            "joint_b",
            "authorized",
            "view_only",
            *_BOARD,
            "manager",
            "auditor",
            "sole_owner",
            "mixed_sole",
            "tenant",
            "former_owner",
            "committee_chair",
            "arc_reviewer",
            "sysadmin",
        ),
    ),
    F(
        "reservation.request",
        "Community",
        "Bookings: owners and tenants (when allowed) request; another board member confirms; never own home",
        ("community.yaml",),
        (
            "sole_owner",
            "tenant",
            "two_lots",
            "joint_b",
            "view_only",
            "authorized",
            "former_owner",
            "sysadmin",
            "president",
        ),
    ),
    F(
        "login.suspension",
        "People",
        "Login suspension: the board suspends owners; the sysadmin only board/staff logins (board emailed); never own login or household",
        ("login_suspension_065.yaml",),
        (
            "president",
            "director",
            "manager",
            "auditor",
            "sole_owner",
            "committee_chair",
            "tenant",
            "sysadmin",
        ),
    ),
    F(
        "sysadmin.nomination",
        "People",
        "Sysadmin role: one board member nominates, a different one approves; no self-nomination; off-board refused",
        ("people_homes_roles.yaml",),
        ("secretary", "director", "manager", "sole_owner", "sysadmin", "auditor"),
    ),
    F(
        "transfer.sale",
        "People",
        "Sale: leaving owner told by email or a Paper mail letter to the forwarding address, then read-only; buyer sees only their time; only another board member transfers",
        ("transfer_flow_058.yaml",),
        ("sole_owner", "paper_owner", "buyer", "manager", "sysadmin", "president"),
    ),
    # Finance, second batch (test_finance_more.py)
    F(
        "invoice.approve",
        "Finance",
        "Invoice: board/manager enter, board approves (two above the rule), entrant never",
        ("invoice_spending_055.yaml", "operations.yaml"),
        (*_BOARD, "manager", "auditor", "sysadmin", "sole_owner", "tenant", "committee_chair"),
    ),
    F(
        "disbursement.board_member_payee",
        "Finance",
        "Check to a board member's account: another board member only, never the manager or the payee (D66)",
        ("disbursements.yaml",),
        ("treasurer", "manager", "director", "secretary"),
    ),
    F(
        "payment_plan",
        "Finance",
        "Payment plan: prepared, approved by a different board member, owner agrees, never own home",
        ("collections_055.yaml", "finance_extras_055.yaml"),
        (
            "president",
            "treasurer",
            "manager",
            "arrears_owner",
            "auditor",
            "sysadmin",
            "sole_owner",
            "tenant",
        ),
    ),
    F(
        "statements.send",
        "Finance",
        "Send a home's statement: each owner exactly once (email or Paper mail), contacts/tenant/former owner no letter, never own home",
        ("statement_send_064.yaml", "paper_statements_055.yaml"),
        (
            "sole_owner",
            "joint_a",
            "joint_b",
            "credit_owner",
            "arrears_owner",
            "paper_owner",
            "paper_no_login",
            "tenant",
            "view_only",
            "former_owner",
            "auditor",
            "sysadmin",
            "treasurer",
        ),
    ),
    F(
        "collections.letter",
        "Finance",
        "Collection notice: PDF, email copy, paper copy queued; never own home; owners refused",
        ("collections_055.yaml", "letter_history_b070.yaml"),
        (
            "manager",
            "director",
            "president",
            "arrears_owner",
            "sole_owner",
            "auditor",
            "sysadmin",
            "tenant",
        ),
    ),
    F(
        "budget.notice",
        "Notices",
        "Proposed budget notice by the worker, then Prepare paper notices; board only",
        ("budget_grid.yaml", "paper_mail.yaml"),
        (*_EMAIL_OWNERS, *_PAPER, "tenant", "former_owner", "manager", "auditor", "sysadmin"),
    ),
    F(
        "security_level.change",
        "Security",
        "Raise at once by one board member; lowering needs two fresh board members then 7 days",
        ("security_level.yaml",),
        (*_BOARD, "manager", "auditor", "sysadmin", "sole_owner", "committee_chair"),
    ),
    # 0.83.0: owner communications and the mail hold (test_owner_comms_083.py)
    F(
        "comms.approval",
        "Notices",
        "0.83.0: one record, one approval by a board member who did not write it; each person by email or paper from the same record; a bounce queues the letter",
        ("owner_comms_083.yaml", "paper_mail.yaml"),
        (
            *_BOARD,
            "manager",
            "auditor",
            "sysadmin",
            "sole_owner",
            "committee_chair",
            "arc_reviewer",
            *_EMAIL_OWNERS,
            *_PAPER,
            "tenant",
            "authorized",
            "view_only",
            "household_no_login",
            "former_owner",
        ),
    ),
    F(
        "comms.paper_reminders",
        "Notices",
        "0.83.0: unmailed letters remind the board on day 3, then every 3 days, at most 3; My items on the board side only",
        ("owner_comms_083.yaml",),
        ("president", "manager", "sole_owner", "paper_owner", "tenant", "sysadmin"),
    ),
    F(
        "statements.monthly_paper",
        "Finance",
        "0.83.0: monthly paper statements for paper homes with a balance owed (every paper home by option); routine, the print service waits for the board",
        ("owner_comms_083.yaml", "paper_statements_055.yaml"),
        ("paper_no_login", "sole_no_login", "paper_owner"),
    ),
    F(
        "announcement.mailed",
        "Notices",
        "0.83.0: a mailed announcement: the email has the full text and a link, no attachment; paper homes get the letter; the portal offers a PDF",
        ("owner_comms_083.yaml", "streamline_community.yaml"),
        (
            "sole_owner",
            "joint_a",
            "two_lots",
            "phone_only",
            "paper_owner",
            "paper_no_login",
            "sole_no_login",
        ),
    ),
    F(
        "notice.one_owner_rule",
        "Notices",
        "D174 (off by default): a notice emailed to one owner covers the home; a bounce still sends a letter",
        ("owner_comms_083.yaml",),
        ("sole_no_login", "president"),
    ),
    F(
        "mail.prelaunch_hold",
        "Notices",
        "D173: on production while held, only board and sysadmins get mail; held never sent later; only a board member opens it; testers play no part",
        ("mail_hold_173.yaml",),
        (
            *_BOARD,
            "sysadmin",
            "manager",
            "auditor",
            "sole_owner",
            "paper_owner",
            "tenant",
            "phone_only",
        ),
    ),
    # 0.83.0: register, homes and setup (test_register_homes_083.py)
    F(
        "register.import",
        "People",
        "0.83.0: homes without owners and lots still being built load; joint-owner rows (shared email to the first owner, Lane/Ln one address, repeats skipped with a note); board only",
        ("register_import.yaml",),
        (
            "president",
            "treasurer",
            "secretary",
            "manager",
            "auditor",
            "sysadmin",
            "sole_owner",
            "authorized",
            "tenant",
        ),
    ),
    F(
        "register.reupload",
        "People",
        "0.83.0: re-upload fills missing emails with a fresh check, never the importer's own household; differences keep the portal's by default; owners never change from a file; Download the current register reads back unchanged; board only",
        ("register_import.yaml",),
        (
            "president",
            "treasurer",
            "secretary",
            "manager",
            "auditor",
            "sysadmin",
            "sole_owner",
            "authorized",
            "tenant",
        ),
    ),
    F(
        "person.email_on_record",
        "People",
        "0.83.0: Email on record before sign-up (fresh check) cancels old invitation links; locked once signed up; never one's own household; board only",
        ("people_homes_roles.yaml",),
        (
            "president",
            "secretary",
            "director",
            "manager",
            "auditor",
            "sysadmin",
            "sole_owner",
            "authorized",
            "tenant",
        ),
    ),
    F(
        "homes.ownerless",
        "Finance",
        "0.83.0 D175: a home without an owner owes no dues and is not counted for quorum; the first owner's first month is by the day; sales, co-owners and old deeds pay whole months",
        ("finance_gaps.yaml", "who_votes_counts_067.yaml"),
        ("treasurer", "president", "buyer", "sole_owner", "joint_a", "mixed_sole", "director"),
    ),
    F(
        "setup.sections",
        "Setup",
        "0.83.0: the Setup guide in seven sections, Your community first, the Homes and owners step, seven Needed before opening; board only",
        ("setup_sections_b083.yaml",),
        (
            "president",
            "treasurer",
            "secretary",
            "director",
            "manager",
            "auditor",
            "sysadmin",
            "sole_owner",
            "authorized",
            "tenant",
        ),
    ),
    F(
        "names.renamed",
        "Community",
        "0.83.0: Household member (not Authorized contact) and Annual Board Letter (not President's letter)",
        ("presidents_letter.yaml", "people_homes_roles.yaml"),
        ("joint_a", "joint_b", "president", "secretary"),
    ),
    # 0.81.0 / 0.82.0 (test_features_081_082.py, test_stronger_signin_082.py)
    F(
        "arc.permit_advice",
        "ARC",
        "0.81.0: a Sometimes-needed permit is advice, never blocks approval",
        ("arc_township_permits_073.yaml", "permit_sometimes_081.yaml"),
        ("arc_reviewer", "president"),
    ),
    F(
        "community.our_community",
        "Community",
        "0.81.0: Our community cards by role, no directory names",
        ("community.yaml", "our_community_081.yaml"),
        tuple(k for k in LOGINS if k != "unenrolled"),
    ),
    F(
        "special_assessment.my_account",
        "Finance",
        "0.82.0: a levy shows in My account with the autopay state",
        ("money_pay_067.yaml", "assessment_fixes_082.yaml"),
        (
            "sole_owner",
            "joint_a",
            "two_lots",
            "autopay_owner",
            "credit_owner",
            "arrears_owner",
            "authorized",
            "view_only",
            "tenant",
            "former_owner",
        ),
    ),
    F(
        "events.calendar_card",
        "Events",
        "0.82.0: no Cancel this event on the calendar card; the event page keeps it",
        ("committee_events_073.yaml",),
        ("president", "manager", "sole_owner", "tenant"),
    ),
    F(
        "events.bring_assign",
        "Events",
        "0.82.0: committees assign bring items to a home, the home told",
        ("bring_other_qty_0771.yaml", "events_082.yaml"),
        (
            "other_committee",
            "committee_member",
            "sole_owner",
            "tenant",
            "joint_a",
            "joint_b",
            "authorized",
            "view_only",
        ),
    ),
    F(
        "people.signin_methods",
        "People",
        "0.82.0: People shows sign-in methods, the CSV is the board's (audited), no phone numbers",
        ("login_suspension_065.yaml", "mfa_debug_082.yaml"),
        (*_BOARD, "sole_owner", "phone_only", "manager", "sysadmin", "auditor", "anonymous"),
    ),
    F(
        "signin.stronger",
        "Sign-in",
        "0.82.0: Encourage stronger sign-in: board switches it; text-code homeowner nudged, hides it, adds an app; nobody else",
        ("mfa_debug_082.yaml",),
        (
            *_BOARD,
            "manager",
            "auditor",
            "sysadmin",
            "sole_owner",
            "tenant",
            "authorized",
            "phone_only",
        ),
    ),
    F(
        "sysadmin.error_reports",
        "Staff",
        "0.82.0: Error reports for the sysadmin, 7-day purge, export",
        ("alerts.yaml", "mfa_debug_082.yaml"),
        ("sysadmin", "president", "manager", "auditor", "sole_owner", "phone_only"),
    ),
    # Books and finance controls (B084, regression/scenarios/test_area_books.py): who is
    # allowed and refused is in DECISIONS; the personas with no login are not applicable.
    F(
        "books.pages",
        "Books",
        "Books and finance pages: board/manager/auditor as the policy says; everyone else refused",
        ("books.yaml", "financial_controls_055.yaml"),
        _BOOKS_WALKED,
    ),
    F(
        "books.close",
        "Books",
        "Month close: closed month refuses postings, two board members reopen; manager codes, board makes rules",
        ("books.yaml",),
        _BOOKS_WALKED,
    ),
    F(
        "books.basis",
        "Books",
        "Official reporting basis: next year only, two board members, nobody else",
        ("accrual_basis.yaml",),
        _BOOKS_WALKED,
    ),
    F(
        "books.accrual",
        "Books",
        "Approved invoice accrues; a board member voids it (board emailed); never the manager or its entrant",
        ("accrual_basis.yaml",),
        _BOOKS_WALKED,
    ),
    F(
        "books.chart",
        "Books",
        "Chart of accounts: board changes, manager/auditor read; general ledger CSV audited",
        ("chart_of_accounts_054.yaml",),
        _BOOKS_WALKED,
    ),
    F(
        "books.config_export",
        "Books",
        "Configuration export carries the books only for a login that may view them; fresh check; import refused when in use",
        ("config_books_066.yaml",),
        _BOOKS_WALKED,
    ),
    F(
        "books.journal",
        "Books",
        "Journal entry: board/manager enter, another board member approves; closed month refused; reversal not edit",
        ("journal_chargebacks_054.yaml",),
        _BOOKS_WALKED,
    ),
    F(
        "books.chargeback",
        "Books",
        "Charge-back: board proposes, another approves, the home's owners and authorized contact emailed; never own home",
        ("journal_chargebacks_054.yaml",),
        _BOOKS_WALKED,
    ),
    F(
        "books.writeoff",
        "Books",
        "Write-off: board/manager propose, another board member approves, case closed; never own home",
        ("writeoffs_payables_055.yaml",),
        _BOOKS_WALKED,
    ),
    F(
        "books.payables",
        "Books",
        "What the association owes and vendor statements: board, manager, auditor only",
        ("writeoffs_payables_055.yaml",),
        _BOOKS_WALKED,
    ),
    F(
        "finance.reserves",
        "Finance",
        "Reserve plan: board plans and adopts (append-only); owners see the summary without notes",
        ("reserves.yaml",),
        _BOOKS_WALKED,
    ),
    F(
        "finance.investments",
        "Finance",
        "Investments: reserve purchase waits for a second board member; last four only",
        ("investments_054.yaml",),
        _BOOKS_WALKED,
    ),
    F(
        "finance.controls",
        "Finance",
        "Bank signers (board, with a resolution), duties page (board, auditor), increase cap",
        ("financial_controls_055.yaml",),
        _BOOKS_WALKED,
    ),
    F(
        "finance.options",
        "Finance",
        "Finance options 404 while off; interest posted by the board once a month; capital project two approvals",
        ("finance_options.yaml",),
        _BOOKS_WALKED,
    ),
    F(
        "finance.audit_export",
        "Finance",
        "Audit export: board or auditor, signed zip verified, downloads audited",
        ("finance_049.yaml",),
        _BOOKS_WALKED,
    ),
    F(
        "finance.anomalies",
        "Finance",
        "Anomaly findings: staff see, only the board decides, never on one's own action",
        ("finance_049.yaml",),
        _BOOKS_WALKED,
    ),
    F(
        "finance.budgets",
        "Finance",
        "Budget: manager drafts, balance to zero, only the board adopts",
        ("finance_049.yaml",),
        _BOOKS_WALKED,
    ),
    F(
        "finance.streamline",
        "Finance",
        "Open collection case once from the home; reprint from the case; Record checks quick action",
        ("streamline-finance.yaml",),
        _BOOKS_WALKED,
    ),
    F(
        "finance.query_budget",
        "Finance",
        "Pages do not grow with the number of homes; settings read once per page",
        ("query_budget_054.yaml",),
        _WITH_MFA,
    ),
)
BY_KEY = {f.key: f for f in FUNCTIONS}


# --- Settings variants (owner, 2026-12-08: "checks on/off ... covered") ---------------------
#
# The settings, rules and features that change what a function does. ``VARIANTS[function]``
# is a tuple of groups; the axes of a group are crossed (accept checks yes/no/auto x online
# payments on/off is six states), groups are walked separately. ``Axis.values`` empty means
# every value the setting has (variants.values_of). Setting names: ``rule:<key>``,
# ``feature:<key>``, ``delivery``, ``mail_hold``, ``security_level``, ``setup_mode``
# (variants.py). A scenario walks them with ``@variants.cases(function)``;
# test_variants_guard.py fails when a declared state has no scenario, and flags settings read
# in ``MODULES[function]`` (the product code on the function's path) that are neither declared
# nor listed in ``NOT_VARIANTS[function]`` with the reason.


@dataclass(frozen=True)
class Axis:
    setting: str
    values: tuple[str, ...] = ()
    why: str = ""


A = Axis
_CHECKS = A("rule:payments.accept_checks", why="how to pay by check: yes, no, automatic")
_ONLINE = A("feature:online_payments", why="online payments usable (feature and provider)")
_ONLINE_ON = A("feature:online_payments", ("on",))
_AUTOPAY = A("feature:autopay", why="the autopay line and button")
_DELIVERY = A("delivery", why="the owner's own choice: notices by email or on paper")
_ONE_OWNER = A("rule:notices.one_owner_by_email_is_enough", why="D174 one-owner rule")
_SETUP = A("setup_mode", why="D112: one board member completes two-person steps alone")
_LEVEL = A("security_level", why="D111: approvals needed follow the level")
_HOLD = A("mail_hold", why="D173: the pre-launch hold on the production stage")

VARIANTS: dict[str, tuple[tuple[Axis, ...], ...]] = {
    # Books and finance controls (B084)
    "books.close": ((_LEVEL,), (_SETUP,)),
    "books.basis": ((_LEVEL,), (_SETUP,)),
    "books.journal": ((_LEVEL,), (_SETUP,)),
    "books.chargeback": ((_SETUP,),),
    "finance.investments": (
        (_SETUP,),
        (
            A(
                "rule:disbursement.second_approval_cents",
                ("50000", "25000"),
                "operating money at or above it waits for a second board member",
            ),
        ),
    ),
    "finance.controls": (
        (A("rule:checks.two_signatures_cents", ("", "25000"), "the check says two signatures"),),
        (A("rule:assessment.max_increase_bp", ("", "1000"), "the Declaration's yearly cap"),),
    ),
    "finance.options": (
        (A("feature:overdue_interest"),),
        (A("feature:cashflow_forecast"),),
        (A("feature:capital_projects"),),
        (A("feature:insurance_claims"),),
        (
            A(
                "rule:capital.second_approval_cents",
                ("500000", "100000"),
                "two board members at or above it",
            ),
        ),
        (_SETUP,),
    ),
    "finance.reserves": ((A("feature:reserves"),),),
    "finance.anomalies": ((A("feature:anomaly_checks"),),),
    # Finance and statements
    "statements.send": ((_CHECKS, _ONLINE), (_ONLINE_ON, _AUTOPAY), (_DELIVERY,)),
    "statements.monthly_paper": (
        (A("rule:statements.paper_frequency", ("off", "monthly")),),
        (A("rule:statements.paper_every_home"),),
        (_CHECKS, _ONLINE),
        (_ONLINE_ON, _AUTOPAY),
        (_ONE_OWNER,),
    ),
    "collections.letter": (
        (_CHECKS, _ONLINE),
        (_ONLINE_ON, _AUTOPAY),
        (A("rule:collections.notice_days", ("10", "30"), why="days to pay in the notice"),),
    ),
    "autopay.state": ((_ONLINE, _AUTOPAY),),
    # Notices
    "notice.special_assessment": ((_DELIVERY,), (_ONE_OWNER,)),
    "notice.one_owner_rule": ((_ONE_OWNER,),),
    "notice.meeting": ((_DELIVERY,), (_ONE_OWNER,)),
    "budget.notice": ((_DELIVERY,), (_ONE_OWNER,)),
    "announcement.mailed": ((_DELIVERY,), (_ONE_OWNER,)),
    "special_assessment.my_account": ((_ONLINE, _AUTOPAY),),
    "comms.approval": ((_LEVEL,), (_SETUP,)),
    "mail.prelaunch_hold": ((_HOLD,), (_SETUP,)),
}

# The product modules on each declared function's path (the undeclared-setting check).
MODULES: dict[str, tuple[str, ...]] = {
    # Books and finance controls (B084)
    "books.close": ("ledger/books/periods.py",),
    "books.basis": ("ledger/books/basis.py",),
    "books.journal": ("ledger/books/adjustments.py",),
    "books.chargeback": ("ledger/chargebacks.py",),
    "finance.investments": ("ledger/investments.py",),
    "finance.controls": ("ledger/signers.py", "ledger/dues_cap.py"),
    "finance.options": ("ledger/interest.py", "operations/capital_projects.py"),
    "finance.reserves": ("ledger/reserve_plan.py",),
    "finance.anomalies": ("ledger/anomalies.py",),
    "statements.send": ("ledger/statement_send.py", "ledger/letters.py"),
    "statements.monthly_paper": ("comms/paper_statements.py",),
    "collections.letter": ("ledger/letters.py",),
    "autopay.state": ("payments/autopay.py",),
    "notice.special_assessment": ("comms/owner_comms.py",),
    "notice.one_owner_rule": ("comms/owner_comms.py",),
    "notice.meeting": ("comms/owner_comms.py",),
    "budget.notice": ("comms/owner_comms.py",),
    "announcement.mailed": ("comms/owner_comms.py",),
    "special_assessment.my_account": ("payments/autopay.py",),
    "comms.approval": ("comms/owner_comms.py",),
    "mail.prelaunch_hold": ("comms/mailhold.py",),
}

_DUE_DAY = "a date printed on the statement, not a branch in what it does"
_APPROVAL = "how the notice is approved: walked under comms.approval"
_ONE_OWNER_ELSEWHERE = "who gets a letter: walked under notice.one_owner_rule"
NOT_VARIANTS: dict[str, dict[str, str]] = {
    # Books and finance controls (B084)
    "finance.investments": {
        "rule:govcal.investment_maturities_days": "how early the maturity reminder shows on "
        "My items (a date window), not who may buy or approve",
    },
    "finance.options": {
        "feature:special_assessments": "whether installments earn interest: special "
        "assessments are walked under special_assessment.*",
        **{
            f"rule:interest.{k}": "a parameter of the interest amount (rate, dates, minimum), set by the scenario's fixture and checked in its arithmetic; each branch is walked in ledger/tests/test_finance_options.py"
            for k in (
                "annual_rate_bp",
                "grace_days",
                "include_fees",
                "max_annual_rate_bp",
                "min_balance_cents",
                "posting_day",
                "suspend_on_payment_plan",
            )
        },
    },
    "finance.anomalies": {
        **{
            f"rule:anomaly.{k}": "a threshold or window of one anomaly rule (each rule is walked in ledger/tests/test_anomalies.py); the scenario's $400.00 credit is above the default owner-credit threshold"
            for k in (
                "business_hours_end",
                "business_hours_start",
                "check_gap_max",
                "duplicate_window_days",
                "history_min_count",
                "history_multiple",
                "just_under_percent",
                "large_min_cents",
                "lookback_days",
                "new_vendor_days",
                "owner_credit_cents",
                "payee_change_days",
                "reversal_cluster_count",
                "reversal_cluster_days",
                "round_amount_cents",
                "split_window_days",
                "unusual_actor_days",
            )
        },
        "rule:anomaly.email_summary": "whether the board gets the summary email after a run, "
        "not what is found or who decides",
        "rule:invoice.dual_approval_cents": "a threshold or window of one anomaly rule (each rule is walked in ledger/tests/test_anomalies.py); the scenario's $400.00 credit is above the default owner-credit threshold",
        "rule:reimbursement.second_approval_cents": "a threshold or window of one anomaly rule (each rule is walked in ledger/tests/test_anomalies.py); the scenario's $400.00 credit is above the default owner-credit threshold",
    },
    "statements.send": {
        "rule:dues.due_day": _DUE_DAY,
        "rule:collections.notice_days": "collection notices only: walked under collections.letter",
    },
    "collections.letter": {"rule:dues.due_day": _DUE_DAY},
    "autopay.state": {
        "rule:dues.due_day": "the day autopay charges, a date, not a branch of the state",
        "rule:payments.autopay_review_cents": "the review threshold of the autopay run (worker)",
        "setup_mode": "the review of a large autopay run, not the owner's autopay state",
    },
    "notice.special_assessment": {"setup_mode": _APPROVAL, "security_level": _APPROVAL},
    "notice.meeting": {"setup_mode": _APPROVAL, "security_level": _APPROVAL},
    "budget.notice": {"setup_mode": _APPROVAL, "security_level": _APPROVAL},
    "announcement.mailed": {"setup_mode": _APPROVAL, "security_level": _APPROVAL},
    "special_assessment.my_account": {
        "rule:dues.due_day": "the day autopay charges, a date, not a branch of what is shown",
        "rule:payments.autopay_review_cents": "the review threshold of the autopay run (worker)",
        "setup_mode": "the review of a large autopay run, not what My account shows",
    },
    "notice.one_owner_rule": {"setup_mode": _APPROVAL, "security_level": _APPROVAL},
    "comms.approval": {"rule:notices.one_owner_by_email_is_enough": _ONE_OWNER_ELSEWHERE},
}


def variants_of(key: str) -> list[dict[str, str]]:
    """Every declared state of ``key``'s settings (needs Django for rules)."""
    from regression.scenarios import variants

    return variants.combinations(key)


# --- Every persona decided for every function (coordinator, 2026-12-08) ---------------------
#
# For each function: ``refused`` lists the personas it is walked for whose outcome is a refusal
# or "it does not reach them" (nothing happens); every other persona in ``who`` is *allowed*
# (they may do it, or the outcome reaches them). Personas outside ``who`` are *not applicable*,
# for the reason ``na``. ``permissions``: the ``core.policy`` actions the function's scenarios
# exercise; ``mutate.py`` grants each to a refused persona and takes it from an allowed one.
# ``equivalent``: mutants reviewed as unkillable by design (the persona is refused, or allowed,
# for another reason the scenarios do check), as {mutant label: reason}. ``targets``: the
# mutants to make instead of mutate.py's default choice of persona, for an action.
# test_catalogue_guard.py checks every function has a decision and that it covers everyone.


@dataclass(frozen=True)
class Decision:
    refused: tuple[str, ...] = ()
    na: str = ""
    permissions: tuple[str, ...] = ()
    equivalent: tuple[tuple[str, str], ...] = ()
    # Mutants to make instead of the default choice, as (kind, action, persona): the persona who
    # actually takes the step in the scenarios (e.g. the board member who approves a notice).
    targets: tuple[tuple[str, str, str], ...] = ()


_NO_LOGIN = (
    "No login of their own (sole_no_login, paper_no_login, household_no_login, vendor, "
    "anonymous), or no second factor yet (unenrolled: auth.unenrolled_only_enrolls)"
)
_NOT_WALKED = (
    "Not a party to this function; their permissions are checked by access.permission_rules"
)
_RECIPIENT_NA = (
    "Has no login to receive by email and is not on a deed (vendor, anonymous) or is the "
    "invited login without a home (unenrolled)"
)
_NOT_DEED_STAFF = (
    "tenant",
    "authorized",
    "view_only",
    "household_no_login",
    "former_owner",
    "manager",
)
_NON_OWNERS = (
    "tenant",
    "authorized",
    "view_only",
    "former_owner",
    "manager",
    "auditor",
    "sysadmin",
)


_B = frozenset(("president", "treasurer", "secretary", "director"))
_BMA = _B | {"manager", "auditor"}
_BOOKS_NA = (
    "No login of their own (sole_no_login, paper_no_login, household_no_login) or the vendor "
    "(onboarding form only): nothing to sign in with"
)


def _books_refused(allowed) -> tuple[str, ...]:
    """The books area's walked personas outside ``allowed``."""
    return tuple(k for k in _BOOKS_WALKED if k not in allowed)


D = Decision
DECISIONS: dict[str, Decision] = {
    "auth.sign_in": D((), _NO_LOGIN),
    "auth.password_only_refused": D(tuple(k for k in LOGINS if k != "unenrolled"), _NO_LOGIN),
    "auth.unenrolled_only_enrolls": D(("unenrolled",), "Every other login has a second factor"),
    "auth.anonymous_refused": D(("anonymous",), "Signed-in personas: auth.sign_in"),
    "access.permission_rules": D(
        ("manager", "auditor", "sysadmin", "former_owner", "tenant", "view_only", "unenrolled"),
        "No login (rules apply to logins); authorized contacts are checked as household "
        "members in household.rsvp and owner_request.submit",
    ),
    "access.home_pages": D(
        tuple(
            k
            for k in LOGINS
            if k not in ("president", "treasurer", "secretary", "director", "manager", "auditor")
            and k != "unenrolled"
        ),
        _NO_LOGIN,
        ("lot.view_all", "ledger.view_own"),
    ),
    "access.board_pages": D(
        tuple(
            k
            for k in LOGINS
            if k
            not in (
                "president",
                "treasurer",
                "secretary",
                "director",
                "manager",
                "auditor",
                "sysadmin",
            )
            and k != "unenrolled"
        ),
        _NO_LOGIN,
        ("lot.view_all", "system.view_status"),
    ),
    "sysadmin.no_owner_data": D(
        ("sysadmin",), "The rule is about the sysadmin only", ("lot.view_all", "finance.view")
    ),
    "household.rsvp": D(("view_only", "former_owner"), _NOT_WALKED, ("event.rsvp",)),
    "events.visibility": D(
        ("sysadmin", "former_owner"),
        _NO_LOGIN,
        ("calendar.view", "document.view_board"),
        targets=(
            ("grant", "document.view_board", "sole_owner"),
            ("grant", "calendar.view", "sysadmin"),
            ("revoke", "calendar.view", "sole_owner"),
        ),
        equivalent=(
            (
                "grant:calendar.view:sysadmin",
                "An event also needs announcement.view in its own queryset (comms Event.for_user), which the sysadmin lacks: refused either way, and the sysadmin scenario asserts it",
            ),
        ),
    ),
    "account_change.request": D(
        ("authorized", "view_only", "tenant", "former_owner", "sysadmin", "manager", "president"),
        _NOT_WALKED,
        ("account.request_change", "account.approve_change"),
        targets=(
            ("grant", "account.request_change", "authorized"),
            ("revoke", "account.request_change", "sole_owner"),
            ("grant", "account.approve_change", "manager"),
            ("revoke", "account.approve_change", "secretary"),
        ),
        equivalent=(
            (
                "grant:account.request_change:authorized",
                "request_account_change also requires an owner on the deed of that account; the household member's refusal is asserted either way",
            ),
        ),
    ),
    "notice.recipients": D((*_NOT_DEED_STAFF, "auditor", "sysadmin"), _RECIPIENT_NA),
    "notice.special_assessment": D(
        _NOT_DEED_STAFF,
        _RECIPIENT_NA + "; the sysadmin and auditor: notice.recipients",
        ("special_assessment.levy", "owner_comms.approve"),
        targets=(
            ("revoke", "special_assessment.levy", "president"),
            ("revoke", "owner_comms.approve", "treasurer"),
        ),
    ),
    "notice.meeting": D(
        (*_NOT_DEED_STAFF, "sysadmin"),
        _RECIPIENT_NA + "; the auditor: notice.recipients",
        ("meeting.manage", "owner_comms.approve"),
        targets=(
            ("revoke", "meeting.manage", "secretary"),
            ("revoke", "owner_comms.approve", "president"),
        ),
    ),
    "notice.announcement": D(("former_owner", "sysadmin"), _NO_LOGIN, ("announcement.view",)),
    "ledger.balances": D((), "Not an owner or former owner: no balance of their own"),
    "ledger.charge_reversal": D(
        ("auditor", "sole_owner", "arc_reviewer", "sysadmin", "tenant", "committee_chair"),
        _NOT_WALKED,
        ("ledger.propose_reversal", "ledger.reverse_charge"),
        targets=(
            ("revoke", "ledger.propose_reversal", "manager"),
            ("grant", "ledger.propose_reversal", "sole_owner"),
        ),
        equivalent=(
            (
                "grant:ledger.propose_reversal:sole_owner",
                "propose() also requires ledger.manage, which no owner holds; the refusal is asserted either way",
            ),
        ),
    ),
    "special_assessment.levy": D(
        tuple(
            k
            for k in LOGINS
            if k not in ("president", "treasurer", "secretary", "director", "unenrolled")
        ),
        _NO_LOGIN,
        ("special_assessment.levy",),
    ),
    "collections.case": D(
        ("arrears_owner", "sole_owner", "tenant", "sysadmin"),
        _NOT_WALKED,
        ("collections.manage",),
        targets=(
            ("grant", "collections.manage", "sole_owner"),
            ("revoke", "collections.manage", "president"),
        ),
    ),
    "autopay.state": D(
        ("tenant", "view_only", "former_owner", "manager", "sysadmin"),
        _NOT_WALKED,
        ("payments.pay",),
        equivalent=(
            (
                "grant:payments.pay:tenant",
                "The page is for the payer's own home; a tenant pays for none, so it is 404 either way (asserted)",
            ),
        ),
    ),
    "vote.ballots": D(
        _NON_OWNERS,
        "No login to vote with, or no second factor (unenrolled)",
        ("vote.cast",),
        equivalent=(
            (
                "grant:vote.cast:tenant",
                "A formal ballot is per home owned (ballot_choices_for reads owned homes); a tenant owns none, refused either way (asserted)",
            ),
        ),
    ),
    "arc.request": D(
        (
            "authorized",
            "tenant",
            "view_only",
            "former_owner",
            "manager",
            "sysadmin",
            "committee_member",
        ),
        _NOT_WALKED,
        ("arc.submit", "arc.view_all", "arc.decide"),
        targets=(
            ("grant", "arc.submit", "authorized"),
            ("revoke", "arc.submit", "sole_owner"),
            ("grant", "arc.decide", "manager"),
            ("revoke", "arc.decide", "arc_reviewer"),
        ),
        equivalent=(
            (
                "grant:arc.submit:authorized",
                "create_request also requires an owner of the home; a household member is refused either way (asserted)",
            ),
            (
                "grant:arc.decide:manager",
                'Deciding also needs a member of the ARC committee who is not recused (arc/services.py _vote: "Only a committee member who is not recused can decide"); the manager is none, so the state stays (asserted)',
            ),
        ),
    ),
    "owner_request.submit": D(
        ("view_only", "former_owner", "sysadmin", "manager", "auditor", "committee_chair"),
        _NOT_WALKED,
        ("request.submit",),
        equivalent=(
            (
                "grant:request.submit:view_only",
                "submit_request also requires that the person may raise requests for that home (_may_raise_for); a view-only contact may not, refused either way (asserted)",
            ),
        ),
    ),
    "committee.space": D(
        ("other_committee", "sole_owner", "tenant", "former_owner", "sysadmin"),
        _NOT_WALKED,
        ("committee.view_all", "survey.committee_manage"),
        equivalent=(
            (
                "grant:survey.committee_manage:sole_owner",
                "create_committee_survey also requires an active member of that committee; a non-member is refused either way (asserted)",
            ),
        ),
    ),
    "vendor.onboarding_form": D(
        ("vendor", "anonymous"), "Signed-in personas never use the vendor form"
    ),
    "violation.report": D(
        (
            "tenant",
            "arc_reviewer",
            "auditor",
            "sysadmin",
            "joint_a",
            "view_only",
            "former_owner",
            "committee_chair",
        ),
        _NOT_WALKED,
        ("violation.manage", "violation.decide"),
        targets=(
            ("grant", "violation.decide", "arc_reviewer"),
            ("revoke", "violation.decide", "president"),
            ("grant", "violation.manage", "sole_owner"),
            ("revoke", "violation.manage", "president"),
        ),
    ),
    "records_request.submit": D(
        (
            "tenant",
            "authorized",
            "view_only",
            "former_owner",
            "sysadmin",
            "manager",
            "committee_member",
        ),
        _NOT_WALKED,
        ("records_request.submit",),
    ),
    "document.visibility": D(
        (
            "sole_owner",
            "mixed_sole",
            "tenant",
            "former_owner",
            "committee_chair",
            "arc_reviewer",
            "sysadmin",
        ),
        _NOT_WALKED,
        # The board side sees every document through lot.view_all (ScopedQuerySet.for_user),
        # owners their own through Document.scope_for_owner behind document.view_owner.
        ("lot.view_all", "document.view_owner"),
        equivalent=(
            (
                "grant:document.view_owner:sysadmin",
                "a login with no homes or committees reaches no document through scope_for_owner (asserted)",
            ),
            (
                "grant:document.view_owner:former_owner",
                "Document.scope_for_owner reaches only the documents of homes owned now; the sold home's document stays 404 (asserted)",
            ),
        ),
    ),
    "reservation.request": D(
        ("view_only", "authorized", "former_owner", "sysadmin"),
        _NOT_WALKED,
        ("reservation.request", "reservation.manage"),
        targets=(
            ("grant", "reservation.request", "view_only"),
            ("revoke", "reservation.request", "sole_owner"),
            ("grant", "reservation.manage", "sole_owner"),
            ("revoke", "reservation.manage", "director"),
        ),
        equivalent=(
            (
                "grant:reservation.request:view_only",
                "A booking is for a home the person may act for; a view-only contact may not act for one, refused either way (asserted)",
            ),
        ),
    ),
    "login.suspension": D(
        ("manager", "auditor", "sole_owner", "committee_chair", "tenant"),
        _NOT_WALKED,
        ("login.suspend",),
        equivalent=(
            (
                "grant:login.suspend:sole_owner",
                "Picking an owner's login to suspend needs a board seat (suspension_views._subject -> _is_board); anyone else reaches only board and staff logins, so the owner stays active either way (asserted)",
            ),
        ),
    ),
    "sysadmin.nomination": D(
        ("manager", "sole_owner", "sysadmin", "auditor"),
        _NOT_WALKED,
        ("role.sysadmin.nominate", "role.sysadmin.approve"),
        targets=(
            ("revoke", "role.sysadmin.nominate", "president"),
            ("grant", "role.sysadmin.nominate", "sole_owner"),
            ("revoke", "role.sysadmin.approve", "secretary"),
            ("grant", "role.sysadmin.approve", "manager"),
        ),
        equivalent=(
            (
                "grant:role.sysadmin.nominate:sole_owner",
                "The nominee's person record is read through Person.for_user; an owner reaches only their own household's records, so the nomination page is 404 either way (asserted)",
            ),
        ),
    ),
    "transfer.sale": D(
        ("manager", "sysadmin"),
        _NOT_WALKED,
        ("ownership.manage",),
        targets=(
            ("revoke", "ownership.manage", "treasurer"),
            ("grant", "ownership.manage", "manager"),
        ),
    ),
    "invoice.approve": D(
        ("auditor", "sysadmin", "sole_owner", "tenant", "committee_chair"),
        _NOT_WALKED,
        ("invoice.approve", "invoice.enter"),
    ),
    "disbursement.board_member_payee": D(
        ("manager",),
        _NOT_WALKED,
        ("disbursement.approve", "disbursement.issue"),
        targets=(
            ("revoke", "disbursement.approve", "director"),
            ("grant", "disbursement.approve", "manager"),
            ("revoke", "disbursement.issue", "secretary"),
            ("grant", "disbursement.issue", "manager"),
        ),
        equivalent=(
            (
                "grant:disbursement.issue:manager",
                "The manager already holds disbursement.issue; the D66 payee rule refuses them (DisbursementError, asserted)",
            ),
        ),
    ),
    "payment_plan": D(
        ("auditor", "sysadmin", "sole_owner", "tenant"),
        _NOT_WALKED,
        ("payment_plan.prepare", "payment_plan.approve"),
        targets=(
            ("revoke", "payment_plan.prepare", "treasurer"),
            ("grant", "payment_plan.prepare", "sole_owner"),
            ("revoke", "payment_plan.approve", "director"),
            ("grant", "payment_plan.approve", "auditor"),
        ),
        equivalent=(
            (
                "grant:payment_plan.approve:auditor",
                "Approving moves the collection case's payment_plan step, which needs collections.manage (ledger/services.py); the auditor lacks it and the approval is rolled back: still proposed, nothing changed (asserted)",
            ),
        ),
    ),
    "statements.send": D(
        ("tenant", "view_only", "former_owner", "auditor", "sysadmin"),
        _NOT_WALKED,
        ("statements.send",),
    ),
    "collections.letter": D(
        ("arrears_owner", "sole_owner", "auditor", "sysadmin", "tenant"),
        _NOT_WALKED,
        ("collections.manage",),
        targets=(
            ("grant", "collections.manage", "sole_owner"),
            ("revoke", "collections.manage", "director"),
        ),
        equivalent=(
            (
                "grant:collections.manage:sole_owner",
                "The collection_letter view finds only cases the user may see (ledger/views.py); another owner's case is 404 before the permission (no letter, no email, nothing changed: asserted)",
            ),
        ),
    ),
    "budget.notice": D(
        ("tenant", "former_owner", "manager", "auditor", "sysadmin"),
        _RECIPIENT_NA + "; household contacts: notice.recipients",
        # Drafting checks budget.draft (ledger/services.py _check_budget_notice), not
        # budget.manage (mutation run 2026-12-08).
        ("budget.draft", "owner_comms.approve"),
        targets=(
            ("revoke", "budget.draft", "treasurer"),
            ("revoke", "owner_comms.approve", "secretary"),
            ("grant", "owner_comms.approve", "manager"),
        ),
    ),
    "security_level.change": D(
        ("manager", "auditor", "sysadmin", "sole_owner", "committee_chair"),
        _NOT_WALKED,
        ("security.change_level",),
    ),
    "comms.approval": D(
        (
            "manager",
            "auditor",
            "sysadmin",
            "tenant",
            "authorized",
            "view_only",
            "household_no_login",
            "former_owner",
        ),
        _RECIPIENT_NA,
        ("owner_comms.approve", "owner_comms.draft"),
    ),
    "comms.paper_reminders": D(("sole_owner", "paper_owner", "tenant", "sysadmin"), _NOT_WALKED),
    "statements.monthly_paper": D(
        (), "Only homes on paper are walked; email homes: statements.send"
    ),
    "announcement.mailed": D(
        (), "Recipients by channel are walked here; refusals: notice.announcement"
    ),
    "notice.one_owner_rule": D(
        (), "The rule concerns a home with an emailed owner and a paper co-owner"
    ),
    "mail.prelaunch_hold": D(
        ("manager", "auditor", "sole_owner", "paper_owner", "tenant", "phone_only"),
        _NOT_WALKED,
        ("mail_hold.open", "mail_hold.close"),
        targets=(
            ("revoke", "mail_hold.close", "secretary"),
            ("grant", "mail_hold.close", "sole_owner"),
            ("revoke", "mail_hold.open", "president"),
            ("grant", "mail_hold.open", "sole_owner"),
        ),
    ),
    "register.import": D(
        ("manager", "auditor", "sysadmin", "sole_owner", "authorized", "tenant"),
        _NOT_WALKED,
        # community/register_import.py checks ownership.manage at every step; person.manage
        # as well where people are written (mutation run 2026-12-08).
        ("ownership.manage", "person.manage"),
        targets=(
            ("grant", "ownership.manage", "sole_owner"),
            ("revoke", "ownership.manage", "president"),
            ("grant", "person.manage", "sole_owner"),
            ("revoke", "person.manage", "president"),
        ),
        equivalent=(
            (
                "grant:person.manage:sole_owner",
                "Every register step requires ownership.manage, which the owner lacks: refused either way (asserted)",
            ),
        ),
    ),
    "register.reupload": D(
        ("manager", "auditor", "sysadmin", "sole_owner", "authorized", "tenant"),
        _NOT_WALKED,
        # community/register_import.py checks ownership.manage at every step; person.manage
        # as well where people are written (mutation run 2026-12-08).
        ("ownership.manage", "person.manage"),
        targets=(
            ("grant", "ownership.manage", "sole_owner"),
            ("revoke", "ownership.manage", "president"),
            ("grant", "person.manage", "sole_owner"),
            ("revoke", "person.manage", "president"),
        ),
        equivalent=(
            (
                "grant:person.manage:sole_owner",
                "Every register step requires ownership.manage, which the owner lacks: refused either way (asserted)",
            ),
        ),
    ),
    "person.email_on_record": D(
        ("manager", "auditor", "sysadmin", "sole_owner", "authorized", "tenant"),
        _NOT_WALKED,
        ("person.manage",),
        equivalent=(
            (
                "grant:person.manage:sole_owner",
                "The page reads the person through the scoped queryset (community/views.py _scoped): another household's record is 404 before the email changes (asserted)",
            ),
        ),
    ),
    "homes.ownerless": D(
        (), "The rule concerns homes and their owners' charges, walked for those homes"
    ),
    "setup.sections": D(
        ("manager", "auditor", "sysadmin", "sole_owner", "authorized", "tenant"), _NOT_WALKED
    ),
    "names.renamed": D((), "Wording seen by a household's owners and the board"),
    "arc.permit_advice": D(
        (), "Advice shown on ARC requests, walked for the reviewer and the board"
    ),
    "community.our_community": D(("sysadmin", "former_owner"), _NO_LOGIN, ("community.overview",)),
    "special_assessment.my_account": D(
        ("tenant", "former_owner"),
        _NOT_WALKED,
        ("ledger.view_own",),
        equivalent=(
            (
                "grant:ledger.view_own:tenant",
                "My account lists the homes on the person's own accounts (roles.account_lot_ids); a tenant has none, so nothing is shown either way (asserted)",
            ),
        ),
    ),
    "events.calendar_card": D(("sole_owner", "tenant"), _NOT_WALKED),
    "events.bring_assign": D(
        ("committee_member", "sole_owner", "tenant", "view_only"), _NOT_WALKED
    ),
    "people.signin_methods": D(
        ("sole_owner", "phone_only", "manager", "sysadmin", "auditor", "anonymous"),
        _NOT_WALKED,
        ("person.manage", "access_review.record"),
    ),
    "signin.stronger": D(
        ("manager", "auditor", "sysadmin", "sole_owner", "tenant", "authorized"),
        _NOT_WALKED,
        ("features.manage",),
    ),
    "sysadmin.error_reports": D(
        ("president", "manager", "auditor", "sole_owner", "phone_only"),
        _NOT_WALKED,
        ("system.view_status",),
    ),
    # Books and finance controls (B084): refused = the walked personas the policy refuses.
    "books.pages": D(
        _books_refused(_BMA | {"sysadmin"}),
        _BOOKS_NA,
        (
            "books.view",
            "finance.view",
            "controls.view",
            "books.audit_export",
            "config.export",
            "books.start_from_history",
        ),
    ),
    "books.close": D(
        _books_refused(_B),
        _BOOKS_NA,
        ("books.reopen_request", "books.reopen_approve"),
        targets=(
            ("grant", "books.reopen_request", "manager"),
            ("revoke", "books.reopen_request", "treasurer"),
            ("grant", "books.reopen_approve", "manager"),
            ("revoke", "books.reopen_approve", "treasurer"),
        ),
    ),
    "books.basis": D(
        _books_refused(_B),
        _BOOKS_NA,
        ("books.basis_change",),
        targets=(
            ("grant", "books.basis_change", "manager"),
            ("revoke", "books.basis_change", "treasurer"),
        ),
    ),
    "books.accrual": D(
        _books_refused(_B),
        _BOOKS_NA,
        ("invoice.approve",),
        targets=(
            ("grant", "invoice.approve", "manager"),
            ("revoke", "invoice.approve", "treasurer"),
        ),
    ),
    "books.chart": D(
        _books_refused(_B),
        _BOOKS_NA,
        ("books.manage",),
        targets=(
            ("grant", "books.manage", "manager"),
            ("revoke", "books.manage", "treasurer"),
        ),
    ),
    "books.config_export": D(
        _books_refused(_B | {"sysadmin"}),
        _BOOKS_NA,
        ("config.export",),
        targets=(
            ("grant", "config.export", "manager"),
            ("revoke", "config.export", "treasurer"),
        ),
    ),
    "books.journal": D(
        _books_refused(_B | {"manager"}),
        _BOOKS_NA,
        ("books.journal_enter", "books.journal_approve"),
        targets=(
            ("grant", "books.journal_enter", "auditor"),
            ("revoke", "books.journal_enter", "manager"),
            ("grant", "books.journal_approve", "manager"),
            ("revoke", "books.journal_approve", "treasurer"),
        ),
    ),
    "books.chargeback": D(
        _books_refused(_B),
        _BOOKS_NA,
        ("chargeback.propose", "chargeback.approve"),
        targets=(
            ("grant", "chargeback.propose", "manager"),
            ("revoke", "chargeback.propose", "treasurer"),
            ("grant", "chargeback.approve", "manager"),
            ("revoke", "chargeback.approve", "treasurer"),
        ),
    ),
    "books.writeoff": D(
        _books_refused(_B | {"manager"}),
        _BOOKS_NA,
        ("writeoff.propose", "writeoff.approve"),
        targets=(
            ("grant", "writeoff.propose", "auditor"),
            ("revoke", "writeoff.propose", "manager"),
            ("grant", "writeoff.approve", "manager"),
            ("revoke", "writeoff.approve", "treasurer"),
        ),
    ),
    "books.payables": D(_books_refused(_BMA), _BOOKS_NA, ("finance.view",)),
    "finance.reserves": D(
        _books_refused(_B),
        _BOOKS_NA,
        ("reserves.manage",),
        targets=(
            ("grant", "reserves.manage", "manager"),
            ("revoke", "reserves.manage", "treasurer"),
        ),
    ),
    "finance.investments": D(
        _books_refused(_B),
        _BOOKS_NA,
        ("investments.manage", "investments.approve"),
        targets=(
            ("grant", "investments.manage", "manager"),
            ("revoke", "investments.manage", "treasurer"),
            ("grant", "investments.approve", "manager"),
            ("revoke", "investments.approve", "treasurer"),
        ),
    ),
    "finance.controls": D(
        _books_refused(_B),
        _BOOKS_NA,
        ("signers.manage",),
        targets=(
            ("grant", "signers.manage", "manager"),
            ("revoke", "signers.manage", "treasurer"),
        ),
    ),
    "finance.options": D(
        _books_refused(_B),
        _BOOKS_NA,
        ("interest.post", "capital_project.approve"),
        targets=(
            ("grant", "interest.post", "manager"),
            ("revoke", "interest.post", "treasurer"),
            ("grant", "capital_project.approve", "manager"),
            ("revoke", "capital_project.approve", "treasurer"),
        ),
    ),
    "finance.audit_export": D(
        _books_refused(_B | {"auditor"}),
        _BOOKS_NA,
        ("books.audit_export",),
        targets=(
            ("grant", "books.audit_export", "manager"),
            ("revoke", "books.audit_export", "treasurer"),
        ),
    ),
    "finance.anomalies": D(
        _books_refused(_B),
        _BOOKS_NA,
        ("anomaly.decide",),
        targets=(
            ("grant", "anomaly.decide", "manager"),
            ("revoke", "anomaly.decide", "treasurer"),
        ),
    ),
    "finance.budgets": D(
        _books_refused(_B),
        _BOOKS_NA,
        ("budget.adopt",),
        targets=(
            ("grant", "budget.adopt", "manager"),
            ("revoke", "budget.adopt", "treasurer"),
        ),
    ),
    "finance.streamline": D(
        _books_refused(_B | {"manager"}),
        _BOOKS_NA,
        ("collections.manage",),
        targets=(
            ("grant", "collections.manage", "auditor"),
            ("revoke", "collections.manage", "manager"),
        ),
    ),
    "finance.query_budget": D(
        (),
        _BOOKS_NA + "; query budgets are measured on signed-in pages, "
        "and a login without a second factor reaches only enrollment (unenrolled, anonymous)",
    ),
}


def decision(key: str) -> dict[str, str]:
    """persona -> "allowed" | "refused" | "n/a: <reason>" for one function."""
    f, d = BY_KEY[key], DECISIONS[key]
    out = {}
    for p in KEYS:
        if p in d.refused:
            out[p] = "refused"
        elif p in f.who:
            out[p] = "allowed"
        else:
            out[p] = f"n/a: {d.na}"
    return out


def load_results(path: Path = RESULTS) -> list[dict]:
    rows: list[dict] = []
    for file in sorted(path.glob("results-*.json")):
        rows.extend(json.loads(file.read_text(encoding="utf-8")))
    return rows


def _worst(statuses: list[str]) -> str:
    for status in ("fail", "pass", "skip"):
        if status in statuses:
            return status
    return "not covered"


def coverage(rows: list[dict]) -> dict:
    """function -> persona -> {status, tests}; plus totals and problems."""
    cells: dict[str, dict[str, dict]] = {f.key: {} for f in FUNCTIONS}
    unknown = sorted({r["function"] for r in rows if r["function"] not in BY_KEY})
    for r in rows:
        if r["function"] not in cells:
            continue
        personas = KEYS if r["persona"] == "*" else (r["persona"],)
        for p in personas:
            cell = cells[r["function"]].setdefault(p, {"statuses": [], "tests": []})
            cell["statuses"].append(r["status"])
            cell["tests"].append(r["test"])
    out: dict = {"functions": {}, "unknown_functions": unknown}
    totals = {"pass": 0, "fail": 0, "skip": 0, "not covered": 0}  # nosec B105 - result counts, not a password
    for f in FUNCTIONS:
        row = {}
        for p in f.who:
            cell = cells[f.key].get(p)
            status = _worst(cell["statuses"]) if cell else "not covered"
            totals[status] += 1
            row[p] = {"status": status, "tests": sorted(set(cell["tests"])) if cell else []}
        out["functions"][f.key] = {
            "area": f.area,
            "title": f.title,
            "catalogue": list(f.catalogue),
            "personas": row,
        }
    out["totals"] = totals
    out["variants"] = variant_coverage(rows)
    out["uncovered_functions"] = [
        k
        for k, v in out["functions"].items()
        if all(c["status"] == "not covered" for c in v["personas"].values())
    ]
    out["failing"] = [
        {
            "function": r["function"],
            "persona": r["persona"],
            "test": r["test"],
            "detail": r["detail"],
        }
        for r in rows
        if r["status"] == "fail"
    ]
    return out


def variant_coverage(rows: list[dict]) -> dict:
    """function -> {settings, states: {state: worst status}, missing}. The
    declared states need Django (a rule's choices); without it only the
    states the run walked are listed."""
    out: dict = {}
    for key, groups in VARIANTS.items():
        walked: dict[str, list[str]] = {}
        for r in rows:
            if r["function"] == key and r.get("variant"):
                walked.setdefault(r["variant"], []).append(r["status"])
        try:
            from regression.scenarios import variants

            declared = [variants.ident(s) for s in variants.combinations(key)]
        except Exception:  # no Django: list what was walked
            declared = sorted(walked)
        out[key] = {
            "settings": [[a.setting for a in group] for group in groups],
            "states": {d: _worst(walked[d]) if d in walked else "not covered" for d in declared},
        }
    return out


SYMBOL = {"pass": "ok", "fail": "FAIL", "skip": "skip", "not covered": "."}  # nosec B105 - legend, not a password


def markdown(cov: dict) -> str:
    t = cov["totals"]
    lines = [
        "# Persona suite: role x function coverage",
        "",
        f"Cells: {t['pass']} pass, {t['fail']} fail, {t['skip']} skip, "
        f"{t['not covered']} not covered (of the personas each function expects).",
        "",
        "Legend: ok = passed, FAIL = failed, skip = skipped, . = not covered, blank = not "
        "expected for that persona.",
        "",
    ]
    keys = [p.key for p in PERSONAS]
    lines.append("| Function | " + " | ".join(keys) + " |")
    lines.append("|---|" + "---|" * len(keys))
    for fkey, f in cov["functions"].items():
        cells = [SYMBOL[f["personas"][k]["status"]] if k in f["personas"] else "" for k in keys]
        lines.append(f"| `{fkey}` {f['title']} | " + " | ".join(cells) + " |")
    if cov.get("variants"):
        lines += ["", "## Settings variants", ""]
        lines.append("| Function | Settings (crossed within a group) | States walked |")
        lines.append("|---|---|---|")
        for fkey, v in cov["variants"].items():
            groups = "; ".join(" x ".join(f"`{n}`" for n in g) for g in v["settings"])
            states = ", ".join(f"{d} {SYMBOL[st]}" for d, st in v["states"].items())
            lines.append(f"| `{fkey}` | {groups} | {states} |")
    if cov["failing"]:
        lines += ["", "## Failing", ""]
        for r in cov["failing"]:
            lines.append(f"- `{r['function']}` x `{r['persona']}`: `{r['test']}` {r['detail']}")
    if cov["uncovered_functions"]:
        lines += ["", "## Functions with no scenario", ""]
        lines += [f"- `{k}`" for k in cov["uncovered_functions"]]
    if cov["unknown_functions"]:
        lines += ["", "## Scenarios naming a function not in FUNCTIONS", ""]
        lines += [f"- `{k}`" for k in cov["unknown_functions"]]
    lines += ["", "Personas:", ""]
    lines += [f"- `{p.key}`: {p.label}" for p in PERSONAS]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--check", action="store_true", help="exit 1 on unlisted or uncovered functions"
    )
    args = parser.parse_args(argv)
    cov = coverage(load_results())
    OUT.mkdir(exist_ok=True)
    (OUT / "scenarios-coverage.json").write_text(json.dumps(cov, indent=1), encoding="utf-8")
    (OUT / "scenarios-coverage.md").write_text(markdown(cov), encoding="utf-8")
    t = cov["totals"]
    print(
        f"persona matrix: {len(FUNCTIONS)} functions x {len(PERSONAS)} personas; "
        f"{t['pass']} pass, {t['fail']} fail, {t['skip']} skip, {t['not covered']} not covered"
    )
    if args.check and (cov["uncovered_functions"] or cov["unknown_functions"]):
        print("uncovered:", cov["uncovered_functions"], "unknown:", cov["unknown_functions"])
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
