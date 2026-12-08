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

from regression.scenarios import decisions_bank_payments as _bp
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
    # --- B084 area: bank and payments (test_area_bank_payments.py; personas decided in
    # decisions_bank_payments.py) ---
    F(
        "dues.schedule_typed",
        "Finance",
        "A board member types the monthly amount; it starts next month (or this month)",
        ("dues_schedule_055.yaml",),
        _bp.who("dues.schedule_typed"),
    ),
    F(
        "dues.schedule_cancel",
        "Finance",
        "A board member cancels a scheduled monthly amount before it starts (append-only)",
        ("dues_schedule_055.yaml",),
        _bp.who("dues.schedule_cancel"),
    ),
    F(
        "dues.schedule_budget",
        "Finance",
        "Adopting a budget by written consent schedules its monthly amount from its first month",
        ("dues_schedule_055.yaml",),
        _bp.who("dues.schedule_budget"),
    ),
    F(
        "dues.upcoming_installments",
        "Finance",
        "Upcoming charges list special assessment installments on one's own home",
        ("dues_schedule_055.yaml",),
        _bp.who("dues.upcoming_installments"),
    ),
    F(
        "capital_contribution.charge",
        "Finance",
        "Recording a sale charges the buyer the capital contribution, or records it paid at closing",
        ("capital_contribution_055.yaml",),
        _bp.who("capital_contribution.charge"),
    ),
    F(
        "capital_contribution.exemption",
        "Finance",
        "An exemption waits for a second board member; never the recorder or one's own sale",
        ("capital_contribution_055.yaml",),
        _bp.who("capital_contribution.exemption"),
    ),
    F(
        "capital_contribution.seller_credit",
        "Finance",
        "The sold home's page names the seller's credit with a refund link",
        ("capital_contribution_055.yaml",),
        _bp.who("capital_contribution.seller_credit"),
    ),
    F(
        "finance.overview",
        "Finance",
        "Finance overview: cards by permission for the board and finance staff",
        ("finance_overview.yaml",),
        _bp.who("finance.overview"),
    ),
    F(
        "finance.bank_tiles",
        "Finance",
        "Bank tiles: the bank's balance, its source and date, last four only, links by permission",
        ("bank_position_053.yaml",),
        _bp.who("finance.bank_tiles"),
    ),
    F(
        "finance.one_money",
        "Finance",
        "One money source on the overview; one reconciliation engine that records nothing",
        ("one_money_055.yaml",),
        _bp.who("finance.one_money"),
    ),
    F(
        "finance.one_money_owners",
        "Finance",
        "Owners' Budget and money and the resale certificate read the same labelled figure",
        ("one_money_055.yaml",),
        _bp.who("finance.one_money_owners"),
    ),
    F(
        "finance.quickfix_owner_words",
        "Finance",
        "My account says Charge and what the amount due is made of",
        ("finance_quickfix_055.yaml",),
        _bp.who("finance.quickfix_owner_words"),
    ),
    F(
        "finance.quickfix_home_account",
        "Finance",
        "Home account: one Record payments control and the balance after each entry",
        ("finance_quickfix_055.yaml",),
        _bp.who("finance.quickfix_home_account"),
    ),
    F(
        "finance.quickfix_deposits",
        "Finance",
        "Payments to deposit start unticked; nothing ticked records nothing",
        ("finance_quickfix_055.yaml",),
        _bp.who("finance.quickfix_deposits"),
    ),
    F(
        "finance.quickfix_tax_card",
        "Finance",
        "The overview's tax card never shows a passed due date",
        ("finance_quickfix_055.yaml",),
        _bp.who("finance.quickfix_tax_card"),
    ),
    F(
        "bank_feed.pages",
        "Finance",
        "Bank feed page: actions by role",
        ("bankfeeds.yaml",),
        _bp.who("bank_feed.pages"),
    ),
    F(
        "bank_feed.statement_import",
        "Finance",
        "Statement import: preview, commit once, audit without descriptions or account numbers",
        ("bankfeeds.yaml",),
        _bp.who("bank_feed.statement_import"),
    ),
    F(
        "bank_feed.reversal",
        "Finance",
        "Reversing an import: the manager asks, a board member reverses; lines voided and kept",
        ("bankfeeds.yaml",),
        _bp.who("bank_feed.reversal"),
    ),
    F(
        "bank_feed.matching",
        "Finance",
        "A deposit is matched only by its reference; a match never moves a date",
        ("bankfeeds.yaml",),
        _bp.who("bank_feed.matching"),
    ),
    F(
        "bank_feed.simplefin",
        "Finance",
        "SimpleFIN: the board links an account, the manager syncs; lines stored once, key never shown",
        ("bankfeeds.yaml",),
        _bp.who("bank_feed.simplefin"),
    ),
    F(
        "bank_feed.connections",
        "Finance",
        "Bank connections: only the sysadmin adds or removes one; the board is told",
        ("bank_connections_055.yaml",),
        _bp.who("bank_feed.connections"),
    ),
    F(
        "bank_feed.auto_match_checks",
        "Finance",
        "A transfer is never auto-matched to a check; a person codes both sides",
        ("auto_match_checks_062.yaml",),
        _bp.who("bank_feed.auto_match_checks"),
    ),
    F(
        "payments.bank_processing",
        "Payments",
        "A processing bank payment shows to that account's people; failure and return emailed to the payer",
        ("bank_payments_owner_053.yaml",),
        _bp.who("payments.bank_processing"),
    ),
    F(
        "payments.pay_panel",
        "Payments",
        "Autopay in words on My account; the dashboard says Pay now only while not covered",
        ("pay_panel_077.yaml",),
        _bp.who("payments.pay_panel"),
    ),
    F(
        "payments.processing_costs",
        "Payments",
        "HOA processing costs: set by the board, audited by setting name",
        ("processing_costs_b076.yaml",),
        _bp.who("payments.processing_costs"),
    ),
    F(
        "payments.cost_cards",
        "Payments",
        "Payment cards show HOA costs and one Cheapest badge, own home only",
        ("processing_costs_b076.yaml",),
        _bp.who("payments.cost_cards"),
    ),
    F(
        "payments.saved_bank",
        "Payments",
        "Saved bank: the saver pays from it after confirming; other payers only remove; a sale ends it",
        ("saved_bank_076.yaml", "pay_panel_077.yaml"),
        _bp.who("payments.saved_bank"),
    ),
    F(
        "payments.stripe_differences",
        "Payments",
        "Stripe differences: one proposes, a different board member confirms; never one's own home",
        ("stripe_difference_close_070.yaml",),
        _bp.who("payments.stripe_differences"),
    ),
    F(
        "payments.how_to_pay_variants",
        "Payments",
        "Checks accepted (yes/no/auto) x online payments on/off, autopay and fee settings: what owners are told",
        ("pay_panel_077.yaml", "processing_costs_b076.yaml"),
        _bp.who("payments.how_to_pay_variants"),
    ),
    F(
        "payments.delivery_variants",
        "Payments",
        "A statement goes by email or paper as each owner chose, with the pay lines of the settings",
        ("bank_payments_owner_053.yaml",),
        _bp.who("payments.delivery_variants"),
    ),
    F(
        "finance.bank_connection_variants",
        "Finance",
        "Bank tiles with a feed, statements only, or no bank account at all",
        ("bank_position_053.yaml",),
        _bp.who("finance.bank_connection_variants"),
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
    # B084 area: what owners are told about paying (test_area_bank_payments.py)
    "payments.how_to_pay_variants": (
        (_CHECKS, _ONLINE),
        (_ONLINE_ON, _AUTOPAY),
        (_ONLINE_ON, A("rule:payments.credit_card_surcharge_bp", ("0", "300"), why="card fee")),
        (_ONLINE_ON, A("rule:payments.show_processing_costs", why="HOA costs on the cards")),
    ),
}

# The product modules on each declared function's path (the undeclared-setting check).
MODULES: dict[str, tuple[str, ...]] = {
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
    "payments.how_to_pay_variants": ("payments/services.py", "payments/costs.py"),
}

_DUE_DAY = "a date printed on the statement, not a branch in what it does"
_APPROVAL = "how the notice is approved: walked under comms.approval"
_ONE_OWNER_ELSEWHERE = "who gets a letter: walked under notice.one_owner_rule"
NOT_VARIANTS: dict[str, dict[str, str]] = {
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
    # B084 area, bank and payments: every persona decided per function in
    # decisions_bank_payments.py (403, 404, hidden or allowed, n/a with its reason).
    **{
        key: D(
            _bp.refused(key),
            _bp.na(key),
            _bp.PERMISSIONS[key],
            _bp.EQUIVALENT.get(key, ()),
            _bp.TARGETS.get(key, ()),
        )
        for key in _bp.DECISIONS
    },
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
