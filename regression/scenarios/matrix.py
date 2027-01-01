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
# Everyone who can act or be refused at a page: every login and the anonymous visitor.
_ACTORS = (*LOGINS, "anonymous")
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
        ("homeowner_ux.yaml", "owner_pages_054.yaml", "scoping_sec002.yaml"),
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
        "payments.refund_request",
        "Finance",
        "Refund requests for online payments (D-REFUND-REQUEST): a board member asks, a "
        "different board member approves, never on their own home; nobody off the board asks",
        ("refund_requests.yaml",),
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
        ("arc_approval_ack.yaml", "heic_photos_1224.yaml"),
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
        "arc.letter_mail",
        "ARC",
        "ARC decision letter by mail: reviewers, board and manager send it through the print-and-mail service; the applicant and others cannot",
        ("letters_mail_service.yaml",),
        (
            "arc_reviewer",
            "president",
            "manager",
            "two_lots",
            "tenant",
            "committee_member",
            "sysadmin",
            "sole_owner",
        ),
    ),
    F(
        "owner_request.submit",
        "Requests",
        "Owner request: owners, contacts and tenants file; board told; others 404",
        (
            "homeowner_ux.yaml",
            "inbox_privacy_086.yaml",
        ),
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
        ("governance.yaml", "document_send_071.yaml", "governance_check_1225.yaml"),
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
        "documents.add",
        "Documents",
        "Add a document: board and manager upload, a suggestion, a filled-in form; nobody else "
        "sees the upload",
        ("add_document.yaml",),
        _ACTORS,
    ),
    F(
        "documents.by_email",
        "Documents",
        "An emailed bill: board and manager open its form filled in; nobody else can",
        ("email_documents_1224.yaml",),
        _ACTORS,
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
        (
            "transfer_flow_058.yaml",
            "rest_review_1225.yaml",
            "leftovers_1226.yaml",
            "leftovers_small_1226.yaml",
            "final_fixes_1226.yaml",
            "leftovers_1227.yaml",
            "practice_year_1227.yaml",
            "catch_up_money_1228.yaml",
            "catch_up_records_1228.yaml",
            "catch_up_messages_1228.yaml",
            "reminders_needed_1227.yaml",
            "job_freed.yaml",
            "golive_rehearsal_1227.yaml",
            "launch_review_1227.yaml",
            "full_review_1228.yaml",
            "full_review_1228_2.yaml",
            "final_review_1228.yaml",
        ),
        ("sole_owner", "paper_owner", "buyer", "manager", "sysadmin", "president"),
    ),
    # Finance, second batch (test_finance_more.py)
    F(
        "invoice.approve",
        "Finance",
        "Invoice: board/manager enter, board approves (two above the rule), entrant never by default, nor a vendor's first bill under any rule",
        ("invoice_spending_055.yaml", "operations.yaml", "simpler_1225.yaml"),
        (*_BOARD, "manager", "auditor", "sysadmin", "sole_owner", "tenant", "committee_chair"),
    ),
    F(
        "invoice.bill",
        "Finance",
        "Uploaded bill: board/manager check it into one draft, the board approves; nobody else",
        ("bill_reader_1222.yaml", "typed_invoice_warnings_1223.yaml"),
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
        (
            "statement_send_064.yaml",
            "paper_statements_055.yaml",
            "delivery_choice_086.yaml",
            "paper_fee.yaml",
            "fees_and_fines.yaml",
            "email_no_login.yaml",
            "email_followups.yaml",
        ),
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
    # 0.83.0: owner communications and the message hold (test_owner_comms_083.py)
    F(
        "comms.approval",
        "Notices",
        "0.83.0: one record, sent by a board member, its writer too after typing SEND (D-ASK); each person by email or paper from the same record; a bounce queues the letter",
        (
            "owner_comms_083.yaml",
            "paper_mail.yaml",
            "simpler_1225.yaml",
            "ask_1225.yaml",
            "drafts_1225.yaml",
        ),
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
        "0.83.0: a mailed announcement: the email has the full text and a link, no attachment; paper homes get the letter; the portal offers a PDF, and the writer can preview the letters first",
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
        ("mail_hold_173.yaml", "prelaunch_send.yaml", "golive_signup.yaml"),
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
        ("finance_gaps.yaml", "who_votes_counts_067.yaml", "year_end_1229.yaml"),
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
        ("arc_permit_vote_box.yaml", "arc_township_permits_073.yaml", "permit_sometimes_081.yaml"),
        ("arc_reviewer", "president"),
    ),
    F(
        "community.our_community",
        "Community",
        "0.81.0: Our community cards by role, no directory names; 0.89.0: one page with About the community",
        ("community.yaml", "our_community_081.yaml", "our_community_089.yaml"),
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
        (
            "mfa_debug_082.yaml",
            "phone_codes_086.yaml",
        ),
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
    # B084 area walk: communications and the association inbox (test_area_comms_inbox.py)
    F(
        "inbox.access",
        "Inbox",
        "Inbox tabs: board, manager and auditor every tab, ARC reviewer arc@ only, everyone else refused; feature off 404; Communication tab",
        (
            "inbox_ui_070.yaml",
            "inbox_receiving_070.yaml",
            "one_inbox_086.yaml",
            "inbox_views_090.yaml",
        ),
        (*_WITH_MFA, "anonymous"),
    ),
    F(
        "inbox.receive_reply",
        "Inbox",
        "Emailed replies read by the reader land on their thread (code, known address, provider check); faked, forwarded and other owners' codes held; contacts and former owners never post",
        (
            "inbox_receiving_070.yaml",
            "inbox_auth_071.yaml",
            "inbox_threads_070.yaml",
            "inbox_privacy_086.yaml",
        ),
        (
            *_BOARD,
            "manager",
            "arc_reviewer",
            "committee_chair",
            "committee_member",
            "other_committee",
            "sole_owner",
            "joint_a",
            "joint_b",
            "mixed_sole",
            "mixed_joint",
            "two_lots",
            "phone_only",
            "paper_owner",
            "autopay_owner",
            "credit_owner",
            "arrears_owner",
            "buyer",
            "authorized",
            "tenant",
            "view_only",
            "former_owner",
            "sole_no_login",
            "paper_no_login",
            "household_no_login",
        ),
    ),
    F(
        "inbox.held_confirm",
        "Inbox",
        "Confirm and add to the thread: board and manager, never their own request; auditor and owners refused; a reply after closing back in My items",
        ("inbox_threads_070.yaml",),
        (
            *_BOARD,
            "manager",
            "auditor",
            "arc_reviewer",
            "sysadmin",
            "sole_owner",
            "joint_a",
            "tenant",
            "two_lots",
            "anonymous",
        ),
    ),
    F(
        "inbox.board_voice",
        "Inbox",
        "One board voice: owners see The board (or the company), the email has a button, never the text or writer, and the owner's own reply address; internal notes never go",
        ("inbox_threads_070.yaml", "emails_060.yaml"),
        (*_BOARD, "manager", "auditor", "sole_owner", "joint_a", "joint_b", "tenant"),
    ),
    F(
        "emails.wording",
        "Notices",
        "Emails name the item, home, status, what to do and the link; private agenda items by number only; topic declines give the reason",
        ("emails_060.yaml",),
        (*_BOARD, "manager", "sole_owner", "joint_a", "two_lots"),
    ),
    F(
        "inbox.new_item",
        "Inbox",
        "Make a new item from an email (prefilled, saved only on Save, in the owner's name); ARC requests wait for received complete; add to an item through its scoping; never own household",
        ("inbox_ui_070.yaml",),
        (*_WITH_MFA, "anonymous"),
    ),
    F(
        "inbox.file_block_junk",
        "Inbox",
        "File, block and delete junk: board and manager only; known owners never blocked; mail on an item never deleted",
        ("inbox_ui_070.yaml", "inbox_receiving_070.yaml"),
        (*_WITH_MFA, "anonymous"),
    ),
    F(
        "inbox.link_save_address",
        "Inbox",
        "Link an email to a person and save the address (fresh check), never onto one's own household; keyed hash in the audit",
        ("inbox_ui_070.yaml", "inbox_077.yaml"),
        (*_WITH_MFA, "anonymous"),
    ),
    F(
        "inbox.settings_purge",
        "Inbox",
        "Inbox settings the board's (manager and auditor read); purge with a fresh check, a second board member at High; records append-only",
        ("inbox_ui_070.yaml", "inbox_receiving_070.yaml"),
        (*_WITH_MFA, "anonymous"),
    ),
    F(
        "inbox.speed",
        "Inbox",
        "Claim, take over with a note, snooze, reminders, filing rules and saved replies (board), the daily Inbox email (numbers only); never own household",
        ("inbox_speed_074.yaml",),
        (*_WITH_MFA, "anonymous"),
    ),
    F(
        "inbox.type_ahead_phishing",
        "Inbox",
        "File-under type-ahead within scope; Possible phishing warning on the board side only",
        ("inbox_077.yaml",),
        (*_WITH_MFA, "anonymous"),
    ),
    F(
        "inbox.first_connection",
        "Inbox",
        "D171: the first inbox connection is one sysadmin's with a fresh check and a passing test, live at once, the board emailed; later changes keep the email-key rule",
        ("inbox_first_d171.yaml",),
        (*_WITH_MFA, "anonymous"),
    ),
    F(
        "email.ses_key",
        "Setup",
        "0.87.0 Amazon SES as the email provider: only a sysadmin with a fresh check enters its keys on Keys and connections, tested first with harmless calls; the email row of the approval rules (High: another board member approves); the board told; audited by name",
        ("email_ses_087.yaml",),
        (*_WITH_MFA, "anonymous"),
    ),
    F(
        "email.ses_delivery",
        "Notices",
        "0.87.0 Amazon SES's delivery reports from the SQS queue: a hard bounce SES reports for the portal's own notice marks that owner's address on their My profile only; a forged report for another message or recipient changes nothing; System status shows SES, its sandbox state and the count",
        ("email_ses_087.yaml",),
        ("sole_owner", "two_lots", "sysadmin"),
    ),
    F(
        "email.usage_limits",
        "Setup",
        "0.87.0 email usage counter: a board member or the sysadmin sets the daily and monthly limits (audited, not elevated); at 80% and 100% the board is emailed once per period and the sysadmins' dashboard shows the Email usage check; sending never stops",
        ("email_usage_087.yaml",),
        (*_WITH_MFA, "anonymous"),
    ),
    F(
        "thread.several_people",
        "Inbox",
        "Reply to several people: board and manager; neighbors get the notice, outside addresses the text and their own code; conversation page; Anonymous mode the board's",
        ("thread_people_073.yaml",),
        (*_WITH_MFA, "anonymous"),
    ),
    F(
        "paper.service_send",
        "Paper mail",
        "Send through the print-and-mail service on the worker, followed on the page, once; board and manager only; never one's own home",
        (
            "combined_mailings.yaml",
            "send_progress_071.yaml",
            "own_page_mail_1223.yaml",
        ),
        (*_WITH_MFA, "anonymous", "paper_no_login", "sole_no_login"),
    ),
    F(
        "paper.enclosures",
        "Paper mail",
        "A delinquency notice prints with its statement on every path and leads with paying online; a text-only service refuses it",
        ("letters_enclosures_pay_online.yaml",),
        ("treasurer", "president", "arrears_owner", "sole_owner"),
    ),
    F(
        "paper.partial",
        "Paper mail",
        "One unreadable address: a statement batch goes in part and lists the letter; a notice every owner must get never in part",
        ("partial_send_0681.yaml",),
        ("president", "manager", "secretary", "paper_owner", "auditor"),
    ),
    F(
        "paper.click2mail",
        "Paper mail",
        "Print and mail choice is the board's; Click2Mail staging sends and closes; only a sysadmin enters its login",
        ("click2mail_060.yaml",),
        (*_WITH_MFA, "anonymous"),
    ),
    F(
        "paper.prefer_email",
        "Paper mail",
        "Mailed letters carry the Prefer email box (not collection notices); /email opens the notices choice, one click consents",
        ("prefer_email_060.yaml",),
        (
            "paper_owner",
            "paper_no_login",
            "sole_no_login",
            "arrears_owner",
            "sole_owner",
            "tenant",
            "manager",
            "anonymous",
        ),
    ),
    F(
        "transfer.seller_notice",
        "People",
        "Transfer to new owner tells the previous owners by email (statement attached) or post (forwarding address, statement in the envelope); board only, never own home",
        ("seller_notice_060.yaml",),
        (*_WITH_MFA, "anonymous"),
    ),
    F(
        "paper.statement_period",
        "Paper mail",
        "Send a Statement for... period from the home's account page: board and manager; the home's owner and contacts 403, another home 404",
        ("partial_send_0681.yaml",),
        (
            "president",
            "treasurer",
            "manager",
            "sole_owner",
            "tenant",
            "auditor",
            "two_lots",
            "sysadmin",
            "anonymous",
        ),
    ),
    F(
        "transfer.former_owner_account",
        "People",
        "Former owners still owing: the monthly statement by email once, or on paper to their kept address in one click; the buyer gets nothing",
        ("seller_notice_060.yaml",),
        ("former_owner", "president", "manager", "buyer", "sole_owner", "auditor"),
    ),
    F(
        "mail.hold_area",
        "Notices",
        "D173 where this area sends: thread emails to owners held, to board members sent; live print-and-mail refused, test mode works",
        ("mail_hold_173.yaml", "inbox_threads_070.yaml", "send_progress_071.yaml"),
        ("sole_owner", "president"),
    ),
    F(
        "mail.one_owner_area",
        "Notices",
        "D174 for paper statements: with the rule on, a co-owner of a home emailed the statement gets no paper one",
        ("owner_comms_083.yaml",),
        ("sole_no_login", "paper_no_login"),
    ),
)
# Whoever must act sees it (0.88.0, owner 2026-12-08, test_who_must_act_088.py): every
# persona is checked in each case (its My items and count), with and without a manager.
FUNCTIONS += (
    F(
        "routing.who_must_act",
        "Governance",
        "A matter someone creates (resale certificate, records request, question, ARC, account change, booking, topic, setup link, vendor form, expense claim) reaches exactly those who must act, the board when no manager serves",
        ("manager_records_088.yaml",),
        ALL,
    ),
)
# No seat type or "appointed by" (0.88.0, owner 2026-12-08, test_no_declarant_088.py).
FUNCTIONS += (
    F(
        "people.no_declarant",
        "People",
        "Board seats and ARC members recorded without a seat type or appointing body (owner-elected, board-appointed); no page shows a seat type; stored values kept",
        ("manager_records_088.yaml",),
        ("president", "treasurer", "secretary", "sole_owner"),
    ),
)
# End-to-end hand-offs (0.88.0, owner 2026-12-08: "the process flows end-to-end not just
# each step"; test_flow_*.py): each flow walks every actor in turn, with and without a
# manager, checking after each step who has it waiting (flows.handed_to).
_FLOW_FILES = ("manager_records_088.yaml",)
FUNCTIONS += (
    F(
        "flow.owner_request",
        "Requests",
        "Owner question end to end: ask, reply, owner reply, resolve, reopen; each hand-off checked",
        _FLOW_FILES,
        ("sole_owner",),
    ),
    F(
        "flow.resale",
        "Finance",
        "Resale certificate end to end: request, prepare, issue, the owner told and downloading it",
        # 0.89.0: Issue needs every § 5407(a) answer; D-NEEDS: each missing one links to its
        # field, and the day's answers are given on the certificate (the flow answers them).
        (*_FLOW_FILES, "resale_pdf_089.yaml", "needs_links_d_needs.yaml"),
        ("sole_owner",),
    ),
    F(
        "flow.payoff",
        "Finance",
        "Payoff page by itself end to end: the owner asks, one press issues it, the owner opens it, the closing check's form is filled in",
        ("payoff_page_1225.yaml",),
        ("sole_owner",),
    ),
    F(
        "flow.records_request",
        "Governance",
        "Records request end to end: ask, acknowledge, share a document, fulfil, the owner opens it",
        _FLOW_FILES,
        ("sole_owner",),
    ),
    F(
        "flow.arc",
        "Architectural review",
        "ARC application end to end: submit, completeness, neighbors asked, reviewers, decision, applicant",
        _FLOW_FILES,
        ("sole_owner",),
    ),
    F(
        "flow.account_change",
        "Homes and owners",
        "Account change end to end: the owner asks, the board decides, the owner is told",
        _FLOW_FILES,
        ("sole_owner", "joint_a"),
    ),
    F(
        "flow.vendor_onboarding",
        "Vendors",
        "Vendor onboarding end to end: invited, the form submitted, board review, active",
        (*_FLOW_FILES, "gaps_089.yaml"),
        ("manager",),
    ),
    F(
        "flow.owner_comms",
        "Notices",
        "Owner communication end to end: drafted, approved, emailed and queued on paper, mailed",
        _FLOW_FILES,
        ("manager",),
    ),
    F(
        "flow.reimbursement",
        "Finance",
        "Expense claim end to end: claimed, approved, paid, the claimant told",
        (*_FLOW_FILES, "gaps_089.yaml"),
        ("committee_member",),
    ),
    F(
        "flow.disbursement",
        "Finance",
        "Disbursement end to end: proposed, second approval, paid",
        (*_FLOW_FILES, "gaps_089.yaml"),
        ("treasurer",),
    ),
)
# Area ops/vendors (B084, test_area_ops_vendors.py): every persona is decided for each
# function there (DECISIONS), so each expects all of them.
FUNCTIONS += (
    F(
        "ops.work_order_send",
        "Operations",
        "Send Work Order to Vendor: request for quote or authorized PDF emailed to the vendor, append-only send, own matter refused",
        ("work_order_send.yaml", "workorders_060.yaml"),
        ALL,
    ),
    F(
        "vendors.w9_record",
        "Vendors",
        "A received W-9 recorded by the board or manager, approved by other board members; missing W-9 requested through the vendor's form",
        ("vendor_tax_forms.yaml",),
        ALL,
    ),
    F(
        "vendors.w9_view",
        "Vendors",
        "The masked TIN and the W-9 file: board only, opening audited",
        ("vendor_tax_forms.yaml",),
        ALL,
    ),
    F(
        "vendors.1099_list",
        "Vendors",
        "Year-end 1099 list and filing CSV: board and auditor (no last four for the auditor); the threshold rule",
        ("vendor_tax_forms.yaml", "tax_form_choice_0125.yaml"),
        ALL,
    ),
    F(
        "vendors.reviews_write",
        "Vendors",
        "Vendor reviews: owners, authorized contacts and tenants write; nothing shows before the board decides",
        ("vendor_reviews.yaml",),
        ALL,
    ),
    F(
        "vendors.reviews_read",
        "Vendors",
        "Vendor reviews: community members read approved reviews",
        ("vendor_reviews.yaml",),
        ALL,
    ),
    F(
        "vendors.reviews_decide",
        "Vendors",
        "Vendor reviews: a board member decides (never their own); the manager reads the queue",
        ("vendor_reviews.yaml",),
        ALL,
    ),
    F(
        "ops.background_runs",
        "Operations",
        "Background runs: one press is one run on the worker; the panel only for those allowed",
        ("background_work.yaml",),
        ALL,
    ),
    F(
        "ops.server_tasks",
        "Operations",
        "Restart the portal and Restore from a backup: sysadmin only, confirmed, audited, the board told; result emails; 0.88.0: Free disk space",
        ("ops_043.yaml", "ops_045.yaml", "free_disk_088.yaml"),
        ALL,
    ),
    F(
        "ops.emergency_sheet",
        "Operations",
        "The printed emergency access sheet: only the sysadmin prints it; the sysadmin or a "
        "board member confirms it is in the envelope; nobody else sees it",
        ("emergency_sheet_1222.yaml", "emergency_lines_1224.yaml"),
        ALL,
    ),
    F(
        "ops.failed_work",
        "Operations",
        "Failed work: the board and the sysadmin run again what the portal could not finish",
        ("failed_work_1225.yaml",),
        ALL,
    ),
    F(
        "ops.scheduled_jobs",
        "Operations",
        "Scheduled jobs and restarts: the sysadmin changes a job's time and the restart "
        "window; the board reads both; nobody else sees them",
        ("scheduled_jobs_1226.yaml", "job_log_1230.yaml"),
        ALL,
    ),
    F(
        "ops.provider_tests",
        "Operations",
        "Provider test history: the sysadmin's",
        ("ops_050.yaml",),
        ALL,
    ),
    F(
        "ops.incidents",
        "Operations",
        "Incidents: board or sysadmin declare, work and close; the auditor reads",
        ("ops_050.yaml",),
        ALL,
    ),
    F(
        "ops.home_history",
        "Operations",
        "A home's unified history: its owners and staff; everyone else 404",
        ("ops_050.yaml",),
        ALL,
    ),
    F(
        "ops.vendor_history",
        "Operations",
        "A vendor's unified history: board, manager and auditor",
        ("ops_050.yaml",),
        ALL,
    ),
    F(
        "dashboards.modes",
        "Dashboards",
        "Board Mode and Homeowner Mode: one block at a time; the mode grants and removes nothing",
        ("dashboards_069.yaml", "dashboard_hub_057.yaml", "dashboard_plain.yaml"),
        ALL,
    ),
    F(
        "dashboards.homeowner_home",
        "Dashboards",
        "Homeowner home: own balance and homes only, Pay now never for view-only, For you to do never another home's",
        ("owner_home_todos_0642.yaml", "dashboard_hub_057.yaml", "dashboard_plain.yaml"),
        ALL,
    ),
    F(
        "dashboards.activity",
        "Dashboards",
        "What happened per role; the auditor's read-only start",
        ("dashboard_plain.yaml", "dashboards_069.yaml", "sent_list_1222.yaml"),
        ALL,
    ),
    F(
        "dashboards.board_digest",
        "Dashboards",
        "Board digest: board and staff choose Immediately, daily or weekly; personal mail never held",
        ("dashboard_digest_effort_049.yaml",),
        ALL,
    ),
    F(
        "help.getting_started",
        "Help",
        "Getting started steps per role; help switched off",
        ("owner_help.yaml", "board_first_month_1225.yaml"),
        ALL,
    ),
    F(
        "help.board_text",
        "Help",
        "The board's own words on a help page: board only, escaped, append-only, audited",
        ("owner_help.yaml",),
        ALL,
    ),
    F(
        "help.ask_board",
        "Help",
        "Ask the board: a new request, or what to do instead",
        ("owner_help.yaml",),
        ALL,
    ),
    F(
        "people.profile_home_address",
        "People",
        "My profile: Same as my home's address with the town line, own homes only (each current home, D183)",
        ("ops_0650.yaml",),
        ALL,
    ),
    # B084 area "people and setup" (test_area_people_setup.py): who acts or is refused;
    # every persona's decision is DECISIONS in that file (guarded).
    F(
        "home_picker.suggest",
        "People",
        "The home picker: members find every home by address with owner names only (no contact details, money or audit); nothing for a former owner or the sysadmin; ownerless homes; address-typed forms",
        ("address_045.yaml",),
        _ACTORS,
    ),
    F(
        "fresh_check.sensitive",
        "Sign-in",
        "D168: fresh checks for roles, sign-in resets and someone else's contact details at the level's window; never for ordinary steps; no self-grants",
        ("fresh_checks_059.yaml",),
        _ACTORS,
    ),
    F(
        "community.town_line",
        "Community",
        "The homes' town line: the board sets it; letters to the home carry it, never to a former owner",
        ("home_town_line_0641.yaml",),
        _ACTORS,
    ),
    F(
        "person.merge",
        "People",
        "Merge duplicate people: at once or a second board member at every level; alone only in setup mode; never one's home or record; fresh check; undo",
        ("person_merge_064.yaml",),
        _ACTORS,
    ),
    F(
        "recovery.shorten",
        "Sign-in",
        "D104: two board members shorten a recovery's wait with fresh checks; never one's household or own; never alone at any level or in setup mode; everyone told",
        ("recovery_shorten_048.yaml",),
        _ACTORS,
    ),
    F(
        "register.conflicts",
        "People",
        "Register import conflicts: owned homes left alone, people matched by email, the importer's own home left, infected files refused, first-month proration on or off",
        ("register_import.yaml",),
        _ACTORS,
    ),
    F(
        "rollout.invite",
        "People",
        "Roll-out: statuses, batches under the daily cap, the invitation email, printed letters with the welcome letter and code, reminders, the board's nudge",
        (
            "rollout_055.yaml",
            "welcome_offices_preview_056.yaml",
            "first_day_1225.yaml",
            "golive_fixes_1225.yaml",
        ),
        _ACTORS,
    ),
    F(
        "settings.zone_logo_records",
        "Community",
        "Time zone (board), logo (board or sysadmin), keep every record forever",
        ("settings_048.yaml",),
        _ACTORS,
    ),
    F(
        "settings.page",
        "Community",
        "Community settings: the board edits, the manager and auditor read, a loosening waits (Agree only at High)",
        ("settings_060.yaml",),
        _ACTORS,
    ),
    F(
        "setup.wizard",
        "Setup",
        "The Setup guide: saves through the services with audit; step states; phone codes on or off; My items; no key fields; board only",
        ("setup_wizard.yaml",),
        _ACTORS,
    ),
    F(
        "setup.progress",
        "Setup",
        "One progress line on Settings, My items and every step; section, place, needed tag, skip note; setup mode ends with the last step",
        ("setup_parts_069.yaml",),
        _BOARD,
    ),
    F(
        "setup.order",
        "Setup",
        "The Setup guide's order: Back and Next, nothing saved without typing, Use the default, the printable Review",
        ("wizard_order_064.yaml",),
        _BOARD,
    ),
    F(
        "preview.view_as_person",
        "People",
        "View as a person (test systems): every home, read-only, no board powers, own requests only; never oneself; board, and the manager from a home; not on production",
        ("view_as_person_055.yaml", "welcome_offices_preview_056.yaml"),
        _ACTORS,
    ),
    F(
        "welcome.letter",
        "People",
        "D157: welcome letter versions and PDF preview (board); the after-sale email with its PDF when switched on",
        ("welcome_offices_preview_056.yaml",),
        _ACTORS,
    ),
    F(
        "welcome.own_letter",
        "People",
        "D157: an owner reads the welcome letter for their own home; a household member or "
        "tenant reads the household version (0.84.0); nobody else gets one",
        ("welcome_offices_preview_056.yaml",),
        _ACTORS,
    ),
    F(
        "offices.duties",
        "Governance",
        "D158: the board records an office's duties in the Setup guide; offices add no power",
        ("welcome_offices_preview_056.yaml",),
        _ACTORS,
    ),
    F(
        "offices.read",
        "Governance",
        "D158: everyone signed in reads the board offices and their duties on Who can do what",
        ("welcome_offices_preview_056.yaml",),
        _ACTORS,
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
        # 0.114.0: the same import from Upload a statement on Reconcile, without the Bank feed switch.
        ("bankfeeds.yaml", "page_rework_0113.yaml"),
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
    # Books and finance controls (B084, regression/scenarios/test_area_books.py): who is
    # allowed and refused is in DECISIONS; the personas with no login are not applicable.
    F(
        "books.pages",
        "Books",
        "Books and finance pages: board/manager/auditor as the policy says; everyone else refused",
        (
            "books.yaml",
            "financial_controls_055.yaml",
            "month_end_statements.yaml",
            "finance_fix2.yaml",
        ),
        _BOOKS_WALKED,
    ),
    F(
        "books.close",
        "Books",
        "Month close: closed month refuses postings, two board members reopen; manager codes, board makes rules",
        ("books.yaml", "finance_fix2.yaml"),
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
        ("chart_of_accounts_054.yaml", "finance_fix_0121.yaml"),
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
        (
            "board_waiting_surfaced.yaml",
            "writeoffs_payables_055.yaml",
        ),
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
        ("reserves.yaml", "reserve_due_0111.yaml"),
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
        (
            "assessment_split_0101.yaml",
            "finance_049.yaml",
            "propose_amount_0115.yaml",
        ),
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
    # Fork A (ARC) FUNCTIONS entries for regression/scenarios/matrix.py.
    # Every persona is walked in each function (allowed, refused with the exact code, or the
    # no-login / unenrolled sign-in redirect), so `who` is ALL for each.
    #
    # arc.acknowledgements variants: owner delivery: email login neighbor (joint) / paper-notice
    #   owner with a login (paper_owner: still asked by email link) / no login (paper_no_login:
    #   printed form); arc.signoff_respond_days: 7 / 21 (14 default, minimum 1, cannot be off);
    #   mail hold: off (all tests) / on (production stage, link held).
    #   N/A: security level (no ARC code reads it); feature flags (none gate acknowledgements).
    # arc.multiple_choices variants: a board project type active / switched off.
    #   N/A: security level, mail hold (nothing is sent), delivery choice (owner's own request).
    # arc.paper_inbox variants: inbox feature on (fixture) / off (form without the address).
    #   N/A: security level; mail hold (nothing is emailed out; the inbox reads mail in).
    # arc.two_votes variants: arc.approvals_required 1 / 2 (default; with one reviewer -> board
    #   referral; with two -> committee decides) / 3; arc.appeal_approvals_required 2 / 3;
    #   arc.clock_on_resubmission restart / continue; arc.resubmit_days 90 / 0 (off).
    #   N/A: security level (not read by ARC decisions); mail hold for the decision email is
    #   covered by the mail-hold function itself (comms), not re-walked here.
    F(
        "arc.acknowledgements",
        "ARC",
        "0.62.0/D142: affected homes are asked to acknowledge; neighbors answer and sign as owner of the home asked",
        ("arc_affected_acknowledgements_062.yaml", "arc_paper_files_1224.yaml"),
    ),
    F(
        "arc.multiple_choices",
        "ARC",
        "0.71.0: several kinds and places in one ARC request; cross-owner access unchanged",
        ("arc_multiple_choices_071.yaml",),
    ),
    F(
        "arc.paper_inbox",
        "ARC",
        "0.71.0: paper ARC forms by email to the inbox, checked by a reviewer before they count; blank applications",
        ("arc_paper_inbox_071.yaml",),
    ),
    F(
        "arc.two_votes",
        "ARC",
        "0.56.0: two matching votes decide; too few reviewers -> board meeting; send back; appeals"
        " (0.88.0: Who can vote, Remind, draft file removal, a short appeal referred at filing)",
        ("arc_two_votes_056.yaml", "arc_owner_feedback_088.yaml", "arc_appeal_clear_1224.yaml"),
    ),
    # --- B084 area governance, part B (regression/scenarios/test_area_governance.py) ----------
    # Every persona with a login is walked (allowed or refused with the exact status), plus
    # "anonymous"; the personas without a login (sole_no_login, paper_no_login,
    # household_no_login, vendor) reach no page: see DECISIONS na. The no-login owners are
    # walked as meeting-notice recipients under board.meeting_workspace.
    #
    # Variants (setting: states) covered:
    #   board.agenda: rule board.action_without_meeting: unanimous, majority (Bylaws citation);
    #     rule board.consent_days: default 7, 3; rule board.open_meeting_items: default
    #     (budget, special_assessment), with policy added, none (the budget by consent);
    #     fresh check on a batch of decisions: recent, not recent; rule
    #     govcal.budget_adoption_days: default, 0; initial setup mode: test system, production.
    #     No feature switch exists for the
    #     board agenda; security level: no effect (D168, signing needs the signed-in session).
    #   board.guided_meeting: quorum (code: a majority of serving members): 2 of 4 checked in
    #     (no vote opens), 3 of 4 (opens); fresh check: recent, not recent.
    #   board.meeting_workspace: security level: high (2 approvers), medium, low (1);
    #     rule meeting.owner_notice_days: unset, 10 with citation; notice delivery per owner:
    #     email, paper; pre-launch message hold: off, on (production stage).
    #   governance.voting_page: features votes, elections, surveys: on, off each; feature
    #     consents: on, off; rule vote.quorum_percent citation: real, demo placeholder.
    #   board.actions: feature renewals: on, off.
    F(
        "board.agenda",
        "Board meetings",
        "Board agenda: written consent, own-home abstention, manager prepares only, private "
        "items, publishing, owners' topics",
        # review_fixes_0850.yaml: the 0.85.0 review fixes; its auditor case (M1) is
        # walked here (test_b_auditor_gets_404_on_an_open_meetings_executive_session_minutes).
        (
            "board_agenda.yaml",
            "review_fixes_0850.yaml",
            "record_sources_091.yaml",
            "vote_record_1222.yaml",
            "minutes_offices_1223.yaml",
            "certified_minutes_1223.yaml",
            "motion_draft_1222.yaml",
        ),
        (*SIGNED_IN, "anonymous"),
    ),
    F(
        "board.guided_meeting",
        "Board meetings",
        "Guided meeting: check-in with a fresh check, chair, votes, recusal, phone votes, "
        "owners watching",
        ("guided_meeting_071.yaml",),
        (*SIGNED_IN, "anonymous"),
    ),
    F(
        "board.live_meeting_090",
        "Board meetings",
        "The chair's live meeting (0.90.0): notes, owner votes, QR check-in, minutes approved "
        "on each device and sent to owners, action items",
        (
            "live_meeting_090.yaml",
            "live_bring_forward.yaml",
            "live_now.yaml",
            "live_one_agenda.yaml",
            # Meetings and amendment voting fixes (owner 2026-12-20/21): owners' and
            # committee meetings live, the join page, bring forward, word it as a motion;
            # the amendment booklet and form checks are in governance/tests.
            "meeting_fixes_1220.yaml",
        ),
        (*_BOARD, "manager", "sole_owner", "joint_a"),
    ),
    F(
        "board.meeting_workspace",
        "Board meetings",
        "Meeting workspace: five steps, notice drafted and approved by another board member, "
        "owners' public page",
        ("meeting_workspace_069.yaml", "packet_sections_090.yaml"),
        (*SIGNED_IN, "anonymous", "sole_no_login", "paper_no_login", "household_no_login"),
    ),
    F(
        "governance.voting_page",
        "Votes",
        "One Voting page: board creates votes, proxies for owners' meetings, consents "
        "board-only, minutes upload",
        ("governance_streamline.yaml",),
        (*SIGNED_IN, "anonymous"),
    ),
    F(
        "board.actions",
        "Board meetings",
        "0.68.0 board actions: renewals set aside, ARC decision panel, decisions waiting",
        ("board_actions_068.yaml",),
        (*SIGNED_IN, "anonymous"),
    ),
    # --- Governance part C (B084): regression/scenarios/test_area_governance.py.
    # Every persona is covered by each function below (allowed,
    # refused with the exact status and nothing recorded, or sent to sign-in); esign.seal
    # leaves the five personas without a session as N/A (see HANDBACK notes).
    # Variants: esign switch: on, off | security level: high, medium, low (seal certificate) |
    # Gemini key: absent, present (governing docs reading, letter draft) | mail hold: on (prod),
    # off (default) for the letter's email | notices: email, paper (letter delivery).
    F(
        "esign.envelope",
        "Governance",
        "E-signatures: the board sends from the send page, each signer signs only their own slot "
        "(name, consent, fingerprint), decline/replace/cancel/remind, certified PDF; everyone else "
        "404, no session to sign-in; signature pictures and board letters (D-ESIGN-ART, "
        "D-LETTERS: board only, everyone else 404)",
        (
            "esign.yaml",
            "esign_letters_1221.yaml",
            "letter_ways_1228.yaml",
            "mail_attachments_1228.yaml",
            "one_sheet_1223.yaml",
            "esign_place_1222.yaml",
            "one_page_uploads_1228.yaml",
            "one_path_1229.yaml",
            "letter_tracking_1229.yaml",
        ),
        # variants: esign switch on/off (every page 404 when off)
        ALL,
    ),
    F(
        "esign.verify",
        "Governance",
        "Verify a signed document: every signed-in persona checks a copy (nothing stored); a "
        "completed signing's code shows its signers to everyone who may verify; a changed copy "
        "is not genuine",
        ("esign.yaml", "one_sheet_1223.yaml", "verify_redesign_1229.yaml"),
        ALL,
    ),
    F(
        "esign.seal",
        "Governance",
        "Digital seal certificate: only the sysadmin makes it on Keys and connections; High: "
        "another board member approves and signed PDFs are sealed; Medium/Low: a 24-hour notice "
        "a board member may refuse",
        ("esign.yaml",),
        # variants: security level high/medium/low
        tuple(k for k in LOGINS if k != "unenrolled"),
    ),
    F(
        "esign.signing_capacity",
        "Governance",
        "D142 signing as: office or Director on e-signatures and written consents, Member of the "
        "committee, Owner of <home> on a payment-plan agreement; nobody else signs or agrees",
        ("signing_capacity_142.yaml",),
        ALL,
    ),
    F(
        "board.annual_letter_flow",
        "Governance",
        "Annual Board Letter workflow: start, another board member approves, only the signer "
        "signs, the PDF filed for owners, one multipart email to email owners and paper letters "
        "for the rest, append-only; everyone else 403",
        ("presidents_letter.yaml",),
        # variants: Gemini key absent/present (draft); mail hold on/off; notices email/paper
        ALL,
    ),
    F(
        "setup.governing_docs",
        "Governance",
        "Setup wizard Governing documents: the board lists them for owners, reading needs the "
        "Gemini key and runs on the worker, a board member confirms, edits or rejects each "
        "proposal (append-only, audited without text); everyone else 403",
        ("governing_docs_048.yaml", "scan_text.yaml"),
        # variants: Gemini key absent/present
        ALL,
    ),
    # Governance area, part D (B084): regression/scenarios/test_area_governance.py.
    #
    # election.nominations variants: feature elections: on, off; nominations close date: set,
    #   not set; mail hold (production stage): on (owner held, board delivered), off (default).
    F(
        "election.nominations",
        "Governance",
        "Nominations: nominee emailed and asked on My items, accepts or declines, nobody answers "
        "for them, a standing board member recused (D65/D87), the close date moved only later "
        "by the board",
        ("nominations_060.yaml",),
        tuple(
            k
            for k in ALL
            if k
            not in ("sole_no_login", "paper_no_login", "household_no_login", "unenrolled", "vendor")
        ),
    ),
    # vote.paper_notices variants: owner's notice delivery: email, paper (paper_owner with a
    #   login gets no letter: reach is by login, not by the notice choice).
    F(
        "vote.paper_notices",
        "Governance",
        "Paper voting notices for homes no ballot email reaches (letter PDF), the board and "
        "manager asked to send them, marking them mailed, co-owners told an election ballot was cast",
        ("nominations_060.yaml",),
        tuple(k for k in ALL if k not in ("unenrolled", "vendor", "anonymous")),
    ),
    # resolution.reads variants: none apply (no feature switch or rule changes it).
    F(
        "resolution.reads",
        "Governance",
        "New-resolution badges: each login clears its own, Clear all, append-only marks, "
        "no community pages = 404",
        ("resolutions_read_060.yaml",),
        tuple(
            k
            for k in ALL
            if k
            not in ("sole_no_login", "paper_no_login", "household_no_login", "unenrolled", "vendor")
        ),
    ),
    # resolution.daily_summary variants: feature summary_paper: on, off; weekly-digest reader:
    #   yes, no; mail hold (production stage): on (board delivered, owners held), off.
    F(
        "resolution.daily_summary",
        "Governance",
        "Daily 'Resolutions passed' email to every homeowner login, the paper batch for owners "
        "without a login, the board's Owners told line, the link marks read",
        ("resolutions_read_060.yaml",),
        tuple(k for k in ALL if k not in ("vendor", "anonymous")),
    ),
    # contact.staff_change variants: security level: high (a 10-minute-old check is stale,
    #   refused and audited), medium, low (fresh enough).
    F(
        "contact.staff_change",
        "People",
        "Only the board, with a fresh check, changes someone else's email; the person is told "
        "at every address; the person's own change has no staff notice",
        ("followups_059.yaml",),
        tuple(
            k
            for k in ALL
            if k
            not in ("sole_no_login", "paper_no_login", "household_no_login", "unenrolled", "vendor")
        ),
    ),
    # transfer.sellers_notice variants: none walked here (email vs post is transfer.sale's).
    F(
        "transfer.sellers_notice",
        "People",
        "The previous owners' transfer notice is an official notice, one address per message",
        ("followups_059.yaml",),
        ("sole_owner",),
    ),
    # reimbursement.claim variants: security level: high, medium, low (approvals needed at
    #   $800 and $2,000); governing rule reimbursement.second_approval_cents recorded by the
    #   board ($50); feature reimbursements: on, off.
    F(
        "reimbursement.claim",
        "Finance",
        "Expense claims: board and committee members only, never approve or pay their own "
        "(D66), approvals by the security level or the board's rule, scoped to the claimant; "
        "startup costs owed to the member until repaid (D-ADVANCES)",
        (
            "claims_044.yaml",
            "startup_costs.yaml",
            "claim_credit.yaml",
            "claim_requests.yaml",
            "leftovers_0188.yaml",
        ),
        tuple(
            k
            for k in ALL
            if k
            not in ("sole_no_login", "paper_no_login", "household_no_login", "unenrolled", "vendor")
        ),
    ),
    # --- 0.88.0: My home, My profile and My account (owner 2026-12-08;
    # test_home_profile_088.py) ---
    F(
        "names.own_only",
        "People",
        "0.88.0: Change my name on My profile, one's own name only; another board member approves",
        ("home_profile_088.yaml",),
        (
            "sole_owner",
            "joint_a",
            "two_lots",
            "mixed_sole",
            "authorized",
            "view_only",
            "tenant",
            "president",
            "manager",
        ),
    ),
    F(
        "account_change.transfer_request",
        "People",
        "0.88.0: Request a transfer to a new owner; the recorded transfer closes it",
        ("home_profile_088.yaml",),
        (
            "sole_owner",
            "joint_a",
            "two_lots",
            "authorized",
            "view_only",
            "tenant",
            "former_owner",
            "manager",
            "secretary",
            "director",
        ),
    ),
    F(
        "profile.cards",
        "People",
        "0.88.0: My profile as six cards and Appearance; a profile photo; Install the app removed",
        ("home_profile_088.yaml",),
        ("sole_owner", "paper_owner", "authorized", "tenant", "president", "manager", "auditor"),
    ),
    F(
        "statements.no_consent_by_mail",
        "Notices",
        "0.88.0: without the email choice everything comes by mail, statements included",
        ("home_profile_088.yaml", "delivery_choice_086.yaml"),
        ("sole_owner", "paper_owner", "paper_no_login", "authorized"),
    ),
    F(
        "my_account.upcoming_and_special",
        "Finance",
        "0.88.0: Upcoming charges (next 90 days); a special assessment as N of M payments made",
        ("home_profile_088.yaml",),
        ("sole_owner", "joint_a", "authorized", "tenant", "former_owner"),
    ),
    # B087 walks (test_walks_087.py): the 0.84.0/0.85.0 baseline, phone codes by role, schemes
    F(
        "arc.neighbor_import",
        "ARC",
        "D176: Import home neighbors: upload, check, import and download; board only",
        ("arc_neighbor_import_084.yaml",),
        (
            *_BOARD,
            "manager",
            "sysadmin",
            "auditor",
            "arc_reviewer",
            "committee_chair",
            "sole_owner",
            "tenant",
            "anonymous",
        ),
    ),
    F(
        "server.make_production",
        "Staff",
        "D178: Make this the production site: sysadmin, fresh check, PRODUCTION; hold on; board told",
        ("production_switch_178.yaml",),
        ("sysadmin", "president", "treasurer", "manager", "auditor", "sole_owner", "anonymous"),
    ),
    F(
        "mail_hold.held_review",
        "Notices",
        "D178: opening mail reviews what the hold kept: a board member sends the chosen, the rest discarded",
        ("production_switch_178.yaml",),
        (*_BOARD, "manager", "sysadmin", "auditor", "sole_owner"),
    ),
    F(
        "board.sole_member",
        "Board",
        "D177: a sole board member completes own-matter steps alone with a fresh check, listed for the next member",
        ("sole_board_084.yaml", "setup_alone_0120.yaml"),
        ("president", "treasurer", "manager", "sysadmin", "auditor", "sole_owner"),
    ),
    F(
        "invite.welcome_letter",
        "People",
        "B084: the emailed invitation is the welcome letter (owner, household, no home); board only",
        ("welcome_invite_084.yaml",),
        (
            *_BOARD,
            "paper_no_login",
            "household_no_login",
            "manager",
            "sysadmin",
            "auditor",
            "sole_owner",
            "tenant",
        ),
    ),
    F(
        "signin.phone_codes",
        "Sign-in",
        "D164 addendum: codes by phone for anyone without an elevated role (now or 30 days); the board's note",
        ("phone_codes_086.yaml",),
        (
            *_BOARD,
            "manager",
            "auditor",
            "sysadmin",
            "arc_reviewer",
            "committee_chair",
            "committee_member",
            "other_committee",
            "sole_owner",
            "joint_a",
            "two_lots",
            "paper_owner",
            "arrears_owner",
            "buyer",
            "former_owner",
            "tenant",
            "authorized",
            "view_only",
        ),
    ),
    F(
        "appearance.own_scheme",
        "Profile",
        "D182: every login picks its own mode and color scheme, never another's; not audited",
        ("color_schemes_086.yaml",),
        (*_ACTORS,),
    ),
    F(
        "appearance.site_scheme",
        "Staff",
        "D182: the site's default color scheme: sysadmin only, audited by setting name",
        ("color_schemes_086.yaml",),
        (
            *_BOARD,
            "sysadmin",
            "manager",
            "auditor",
            "arc_reviewer",
            "sole_owner",
            "tenant",
            "anonymous",
        ),
    ),
    # 0.91.0 (D205): insurance policy fields, coverage lines and the requirements
    # check (test_insurance_fields_091.py)
    F(
        "board.insurance_fields_091",
        "Property & vendors",
        "D205: a policy's declarations fields and coverage lines recorded by the board or "
        "the manager; the Declaration's insurance requirements checked, gaps on the board's "
        "My items",
        ("insurance_fields_091.yaml",),
        (*_BOARD, "manager", "auditor", "sole_owner", "anonymous"),
    ),
    # 0.90.0 (D198): Use preview of the next release (test_walks_090_preview.py)
    F(
        "server.release_preview",
        "Staff",
        "D198: Use preview: sysadmin, fresh check, a test system only; the board told",
        ("release_preview_198.yaml",),
        ("sysadmin", "president", "treasurer", "manager", "auditor", "sole_owner", "anonymous"),
    ),
    # 0.91.0 (D203): bulk actions for low-risk items (test_bulk_091.py)
    F(
        "board.bulk_actions",
        "Board",
        "D203: several reminders, Inbox assignments or read marks at once; each item through "
        "its single action (own matters skipped), never a decision",
        ("bulk_actions_091.yaml",),
        ("president", "manager", "auditor", "arc_reviewer", "sole_owner", "anonymous"),
    ),
    # 0.91.0 (D202): a home's yearly summary, era-scoped (test_yearly_summary_091.py)
    F(
        "ledger.yearly_summary",
        "Finance",
        "D202: Yearly summary per home: each side of a sale sees its own part; board, "
        "manager and auditor the whole year with the eras marked",
        ("yearly_summary_091.yaml",),
        (
            "buyer",
            "former_owner",
            "authorized",
            "sole_owner",
            "tenant",
            "president",
            "manager",
            "auditor",
        ),
    ),
)
# 0.92.0: the lot map on the Neighbor directory (test_lot_map_092.py)
FUNCTIONS += (
    F(
        "community.lot_map",
        "Community",
        "0.92.0: lot map on the Neighbor directory: every current owner named, email and phone "
        "only as each owner opted in, former owners never",
        ("lot_map.yaml",),
        ("sole_owner", "president", "manager", "former_owner", "sysadmin", "anonymous"),
    ),
    F(
        "community.lot_map_streets",
        "Community",
        "0.92.0: Settings, Lot map: a board member names the streets (audited by count)",
        ("lot_map.yaml",),
        ("president", "manager", "sysadmin", "sole_owner"),
    ),
)

# 0.94.0: the base operational calendar (test_base_calendar_094.py)
FUNCTIONS += (
    F(
        "board.base_calendar",
        "Board meetings",
        "Base operational calendar: the board confirms a year of required meetings and owner "
        "publication deadlines; the manager reads the plan; nothing is sent to owners",
        ("base_calendar_094.yaml",),
        (*_BOARD, "manager", "auditor", "sole_owner", "anonymous"),
    ),
)
# D-INSPECT: inspections and upkeep (test_inspections_d_inspect.py)
FUNCTIONS += (
    F(
        "ops.inspections",
        "Operations",
        "Inspections & upkeep: board and manager record a round and file it, a finding becomes "
        "a work order; the auditor reads; a facilities committee records only its plan; owners "
        "see the short upkeep status only",
        ("inspections.yaml",),
        (
            *_BOARD,
            "manager",
            "auditor",
            "committee_member",
            "other_committee",
            "sole_owner",
            "anonymous",
        ),
    ),
)
# 0.103.0: settings workbook, Needs page, itemized accounting, disbursement register
# (test_citations_0103.py)
FUNCTIONS += (
    F(
        "settings.citations_0103",
        "Setup",
        "Settings workbook and Settings that need attention (board only); itemized accounting "
        "9 + 3 (staff read, the board publishes); the disbursement register (staff read, only "
        "an officer signs)",
        ("citations_0103.yaml",),
        (*_BOARD, "manager", "auditor", "sole_owner", "anonymous"),
    ),
)
# 0.105.0: setup mode reopened by two board members, typed-matter votes
# (test_setup_reopen_0105.py)
FUNCTIONS += (
    F(
        "security.setup_reopen",
        "Security",
        "Reopen initial setup mode: one board member asks, a different board member agrees, "
        "both fresh; only those two act alone; a vote naming a typed matter takes its type",
        ("setup_reopen_0105.yaml",),
        (*_BOARD, "manager", "auditor", "sysadmin", "sole_owner"),
    ),
)
# 0.112.0: close the imported history in one go (test_history_close_0112.py)
FUNCTIONS += (
    F(
        "books.close_history",
        "Finance",
        "Close the history: one board member asks to close every month and year of the "
        "imported history, a different board member confirms; each closes outside the portal",
        ("history_close_0112.yaml",),
        (*_BOARD, "manager", "auditor", "sysadmin", "sole_owner"),
    ),
)
# D-GUIDES (owner 2026-12-12): illustrated guides in Help, by role (test_guides_d_guides.py)
FUNCTIONS += (
    F(
        "help.guides",
        "Help",
        "Illustrated guides in Help: each role reads its own guide and its pictures, the "
        "board every guide; everyone else is refused",
        ("guides_d_guides.yaml",),
        (
            *_BOARD,
            "manager",
            "auditor",
            "sysadmin",
            "arc_reviewer",
            "sole_owner",
            "tenant",
            "view_only",
            "former_owner",
            "anonymous",
        ),
    ),
)
# D-ASSISTANT (owner 2026-12-17): the help assistant (test_help_assistant.py)
FUNCTIONS += (
    F(
        "help.assistant",
        "Help",
        "Ask Acorn (AI help assistant): residents, the board and the manager ask and get "
        "an answer quoted from the documents; What people asked is the board's (no names); "
        "everyone else is refused",
        ("help_assistant.yaml", "assistant_howtos.yaml", "manuals_match_1226.yaml"),
        (
            *_BOARD,
            "manager",
            "auditor",
            "sysadmin",
            "arc_reviewer",
            "sole_owner",
            "tenant",
            "view_only",
            "former_owner",
            "anonymous",
        ),
    ),
)
# D-COMMUNITY-GUIDE (owner 2026-12-18): the Community guide (test_community_guide.py)
FUNCTIONS += (
    F(
        "help.community_guide",
        "Help",
        "Community guide: everyone with community pages reads the everyday facts the board "
        "fills in; board members fill in topics and add their own questions and answers; "
        "everyone else is refused",
        ("community_guide.yaml",),
        (
            *_BOARD,
            "manager",
            "auditor",
            "sysadmin",
            "arc_reviewer",
            "sole_owner",
            "tenant",
            "view_only",
            "former_owner",
            "anonymous",
        ),
    ),
)
# D-CONNECTOR (owner 2026-12-21): the Claude connector (test_claude_connector_scenarios.py)
FUNCTIONS += (
    F(
        "board.claude_connector",
        "Board",
        "Claude connector: with the board's switch on, each board member opens their own "
        "connector page; everyone else is refused; /mcp asks for a token",
        ("claude_connector.yaml",),
        (
            *_BOARD,
            "manager",
            "auditor",
            "sysadmin",
            "sole_owner",
            "tenant",
            "former_owner",
            "anonymous",
        ),
    ),
)
# D-AMEND (owner 2026-12-18): amendment ballots (test_amendment_ballots.py)
FUNCTIONS += (
    F(
        "governance.amendment_ballots",
        "Governance",
        "Amendment ballots: board members draft a ballot of proposed amendments for a coming "
        "owners' meeting; the manager, auditor, owners and former owners are refused; paper "
        "ballots, the teller and recording are covered by governance/tests",
        ("amendment_ballots.yaml", "final_review_1228.yaml"),
        (*_BOARD, "manager", "auditor", "sole_owner", "former_owner", "anonymous"),
    ),
)
# D-HELPER-INSIGHTS (owner 2026-12-18): Helper insights (test_helper_insights_scenarios.py)
FUNCTIONS += (
    F(
        "sysadmin.helper_insights",
        "Staff",
        "Helper insights: the sysadmin sees which helper people use, what they ask and what it "
        "costs, as counts only; everyone else is refused",
        ("helper_insights.yaml",),
        ("sysadmin", "president", "manager", "auditor", "sole_owner", "phone_only", "anonymous"),
    ),
)
# D-SIGNIN-EASY (owner 2026-12-21): Sign-in insights (test_signin_insights_scenarios.py)
FUNCTIONS += (
    F(
        "sysadmin.signin_insights",
        "Staff",
        "Sign-in insights and removing passwords: the sysadmin sees failed sign-ins as counts "
        "and who still has a password (homeowners as a count); everyone else is refused",
        ("owner_setup_wizard.yaml",),
        ("sysadmin", "president", "manager", "auditor", "sole_owner", "phone_only", "anonymous"),
    ),
)
# D-SERVICE-COSTS (owner 2026-12-22): Outside service costs (test_service_costs_scenarios.py)
FUNCTIONS += (
    F(
        "sysadmin.service_costs",
        "Staff",
        "Outside service costs: the board and the sysadmin see what each outside service costs "
        "and type in a fixed price, which never enters the books; only the board has a real "
        "monthly bill entered as an invoice or says how a service is paid; everyone else is "
        "refused",
        ("service_costs.yaml", "service_invoices.yaml", "service_topups.yaml"),
        ("sysadmin", "president", "manager", "auditor", "sole_owner", "phone_only", "anonymous"),
    ),
)
# D-AUTOMATIONS (owner 2026-12-24): Automations (test_automations_scenarios.py)
FUNCTIONS += (
    F(
        "board.automations",
        "Board",
        "Automations: the board turns on what the portal does by itself with bills, a second "
        "member approving; a routine bill is then approved and its bank line pays it; everyone "
        "else is refused",
        (
            "automations_1224.yaml",
            "leftovers_0188.yaml",
            "simpler_auto_1225.yaml",
            "pages_1229.yaml",
            "pages_0242.yaml",
        ),
        ("president", "sysadmin", "manager", "auditor", "sole_owner", "phone_only", "anonymous"),
    ),
)
# D-SEND-AUTHORIZES, D-USE-CHARGES (owner 2026-12-24): test_use_charges_scenarios.py
FUNCTIONS += (
    F(
        "board.use_charges",
        "Board",
        "A vendor that charges the association as it is used: a bank charge inside the board's "
        "tolerance settles its invoices by itself, a larger one waits for a board member to "
        "accept the difference, and everyone else is refused",
        ("use_charges_1225.yaml",),
        ("president", "sysadmin", "manager", "auditor", "sole_owner", "phone_only", "anonymous"),
    ),
)
# D-COLLECT-AUTO, D-LATE-FEE-AUTO, D-NOTICE-AUTO (owner 2026-12-24): test_collections_auto_scenarios.py
FUNCTIONS += (
    F(
        "board.collections_auto",
        "Board",
        "Collection notices, late fees and standard notices the portal sends, and holding a home "
        "back from collection: the manager holds, only the board lifts, and owners see none of it",
        ("collections_auto_1224.yaml",),
        ("president", "manager", "sole_owner", "phone_only", "anonymous"),
    ),
)
# D-STATEMENT-AUTO, D-VENDOR-CHASE (owner 2026-12-24): test_automatic_work_scenarios.py
FUNCTIONS += (
    F(
        "board.automatic_work",
        "Board",
        "Paper statements that mail themselves and vendors asked for certificates and W-9s: the "
        "board and the manager see what the portal does, only the board gets the link to change "
        "it; everyone else is refused",
        ("statement_autosend_1224.yaml", "vendor_chase_1224.yaml"),
        ("president", "manager", "sole_owner", "phone_only", "anonymous"),
    ),
)
# D-MEETING-PREP and on (owner 2026-12-24): test_routine_work_scenarios.py
FUNCTIONS += (
    F(
        "board.routine_work",
        "Board",
        "What the portal does by itself with meetings, requests, budgets, bank lines and small "
        "approvals: the board sees each switch and what is missing; an owner sees only the "
        "documents offered on their own request; everyone else is refused",
        ("routine_work_1224.yaml",),
        ("president", "manager", "sole_owner", "phone_only", "anonymous"),
    ),
)
# D-SETUP-FUNNEL, D-COMPARE (owner 2026-12-22): test_setup_totals_compare_scenarios.py
FUNCTIONS += (
    F(
        "board.owner_setup_totals",
        "Board",
        "Owner setup totals on Site use: the board sees who finishes and who leaves as counts "
        "with nobody named; everyone else is refused",
        ("setup_funnel.yaml",),
        (
            "president",
            "treasurer",
            "sysadmin",
            "manager",
            "auditor",
            "sole_owner",
            "phone_only",
            "anonymous",
        ),
    ),
    F(
        "board.compare_portals",
        "Board",
        "Compare portals: the board or a sysadmin saves this portal's settings file and compares "
        "another's with it, which changes nothing; everyone else is refused",
        ("compare_portals.yaml",),
        ("president", "sysadmin", "manager", "auditor", "sole_owner", "phone_only", "anonymous"),
    ),
)
# 0.95.0: the Act 115 of 2022 meeting rules (test_meeting_statute_095.py)
FUNCTIONS += (
    F(
        "governance.meeting_statute",
        "Governance",
        "Act 115 of 2022 meeting rules: a candidate asks for a meet-the-candidates session and "
        "the board schedules it (§ 5308(d)); owners' meeting recordings kept six months "
        "(§ 5308(e)); the board names a Bylaws amendment vote's independent reviewer "
        "(§ 5306(a)(6)(ii)); a meeting adjourned for lack of a quorum (§ 5309(a)(2))",
        ("meeting_statute_095.yaml",),
        (*_BOARD, "manager", "auditor", "sole_owner", "anonymous"),
    ),
)
# D-OWNER-SETUP (owner 2026-12-19): the owner setup wizard, owners on a deed only
# (regression/scenarios/test_owner_setup.py).
FUNCTIONS += (
    F(
        "owners.setup_wizard",
        "People",
        "Owner setup wizard: every login on the deed of a current home opens it and skips or "
        "finishes steps; staff, residents not on a deed and former owners are refused",
        ("owner_setup_wizard.yaml",),
        (
            "president",
            "sole_owner",
            "joint_a",
            "manager",
            "auditor",
            "sysadmin",
            "tenant",
            "view_only",
            "former_owner",
            "anonymous",
        ),
    ),
    # Catch-up #298: co-owner invitations and passwordless sign-up walked by persona.
    F(
        "owners.coowner_invite",
        "People",
        "Co-owner invitation from the setup wizard: an owner on the deed invites another owner "
        "of the same home who has no login; staff, residents not on a deed and former owners "
        "are refused",
        ("owner_setup_wizard.yaml",),
        (
            "president",
            "sole_owner",
            "joint_a",
            "manager",
            "auditor",
            "sysadmin",
            "tenant",
            "view_only",
            "former_owner",
            "anonymous",
        ),
    ),
    F(
        "owners.passwordless_signup",
        "People",
        "Passwordless sign-up: an owner without a login accepts an invitation with no password "
        "and goes on to add a passkey or app; a visitor without a valid link gets no login",
        ("owner_setup_wizard.yaml",),
        ("sole_no_login", "anonymous"),
    ),
)
# D-VOLUNTEER (owner 2026-12-18): volunteering (test_volunteering.py).
FUNCTIONS += (
    F(
        "volunteer.take_turn",
        "Community",
        "Volunteering: owners, household members and tenants accept the volunteer terms and "
        "take a turn; the manager, the auditor, the sysadmin, view-only contacts and former "
        "owners are refused",
        ("volunteering.yaml",),
        (
            *_BOARD,
            "manager",
            "auditor",
            "sysadmin",
            "committee_chair",
            "other_committee",
            "sole_owner",
            "tenant",
            "authorized",
            "view_only",
            "former_owner",
            "anonymous",
        ),
    ),
    F(
        "volunteer.run",
        "Community",
        "Volunteering: the activity's committee and the board assign a turn; another "
        "committee, owners, the manager and the auditor are refused",
        ("volunteering.yaml",),
        (
            *_BOARD,
            "manager",
            "auditor",
            "committee_chair",
            "committee_member",
            "other_committee",
            "sole_owner",
            "anonymous",
        ),
    ),
    # D-VOLUNTEER-KINDS (owner 2026-12-22): shifts and help when needed.
    F(
        "volunteer.shift_and_call",
        "Community",
        "Volunteering: owners, household members and tenants sign up for a shift, join a list "
        "and answer a request for help; the manager, the auditor, the sysadmin, view-only "
        "contacts and former owners are refused",
        ("volunteering.yaml",),
        (
            *_BOARD,
            "manager",
            "auditor",
            "sysadmin",
            "committee_chair",
            "other_committee",
            "sole_owner",
            "tenant",
            "authorized",
            "view_only",
            "former_owner",
            "anonymous",
        ),
    ),
    F(
        "volunteer.run_kinds",
        "Community",
        "Volunteering: the activity's committee and the board add a shift and ask the list for "
        "help; another committee, owners, the manager and the auditor are refused",
        ("volunteering.yaml",),
        (
            *_BOARD,
            "manager",
            "auditor",
            "committee_chair",
            "committee_member",
            "other_committee",
            "sole_owner",
            "anonymous",
        ),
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
_DELIVERY = A(
    "delivery",
    why="the owner's one choice (D183): notices, statements and letters by email or paper",
)
_ONE_OWNER = A("rule:notices.one_owner_by_email_is_enough", why="D174 one-owner rule")
_SETUP = A("setup_mode", why="D112: one board member completes two-person steps alone")
_LEVEL = A("security_level", why="D111: approvals needed follow the level")
_HOLD = A("mail_hold", why="D173: the pre-launch hold on the production stage")

VARIANTS: dict[str, tuple[tuple[Axis, ...], ...]] = {
    "signin.phone_codes": (
        (A("feature:phone_signin", why="the board's switch for codes by phone"),),
        (A("mail_hold", why="D173: under the hold codes read available once owner accounts open"),),
    ),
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
        # 0.88.0 (owner 2026-12-08): paper statements are always on; "off" is gone.
        (A("rule:statements.paper_frequency", ("monthly", "quarterly")),),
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
    # B084 area walk: communications and the association inbox
    "inbox.access": ((A("feature:inbox", why="the Inbox and every page of it"),),),
    "inbox.board_voice": ((A("feature:inbox", why="a reply address on thread emails"),),),
    "paper.service_send": (
        (A("feature:print_mail_service", why="Send through the service, or print it yourself"),),
    ),
    "paper.prefer_email": ((_DELIVERY,),),
    "mail.hold_area": ((_HOLD,),),
    "mail.one_owner_area": ((_ONE_OWNER,),),
    # Area ops/vendors (B084, test_area_ops_vendors.py)
    "ops.work_order_send": (
        (A("feature:work_orders", why="every work order page, send included"),),
    ),
    "vendors.w9_record": (
        (A("feature:vendor_onboarding", why="the W-9 pages, or the vendor's record"),),
        (_LEVEL,),
        (_SETUP,),
    ),
    "vendors.reviews_write": ((A("feature:vendor_reviews", why="every review page"),),),
    "vendors.1099_list": (
        (
            A(
                "rule:accounting.1099_threshold_cents",
                ("200000", "60000"),
                why="which vendors the 1099 list includes",
            ),
        ),
    ),
    "help.getting_started": (
        (A("feature:owner_help", why="the help pages; Ask the board stays"),),
        (A("feature:sms", why="the optional texts step"),),
        (_ONLINE_ON, _AUTOPAY),
        (A("rule:notices.electronic_consent_required", why="the notices step"),),
    ),
    # B084 area: what owners are told about paying (test_area_bank_payments.py)
    "payments.how_to_pay_variants": (
        (_CHECKS, _ONLINE),
        (_ONLINE_ON, _AUTOPAY),
        (_ONLINE_ON, A("rule:payments.credit_card_surcharge_bp", ("0", "300"), why="card fee")),
        (_ONLINE_ON, A("rule:payments.show_processing_costs", why="HOA costs on the cards")),
    ),
    # --- governance area part A (B084, fork a) ---
    "arc.acknowledgements": (
        (A("rule:arc.signoff_respond_days", ("7", "21"), why="the neighbor's answer-by date"),),
        (
            A(
                "rule:arc.signoff_on_no_response",
                ("proceed", "wait"),
                why="at the deadline: on to the committee, or wait for every answer",
            ),
        ),
        (A("delivery", why="the neighbor's own notice choice: the link goes by email either way"),),
        (A("mail_hold", why="D173: the neighbor's link held for an owner before launch"),),
    ),
    "arc.paper_inbox": (
        (A("feature:inbox", why="the inbox address and instructions on the printed form"),),
    ),
    "arc.two_votes": (
        # 1 is a loosening (core.rule_guard: a second board member or a 24-hour notice);
        # its state after agreement is walked by a local scenario in test_area_governance.py.
        (A("rule:arc.approvals_required", ("2", "3"), why="matching votes to decide"),),
        (A("rule:arc.appeal_approvals_required", ("2", "3"), why="board votes on an appeal"),),
        (A("rule:arc.clock_on_resubmission", why="the review clock restarts or continues"),),
        (A("rule:arc.resubmit_days", ("0", "90"), why="a request sent back closes, or waits"),),
    ),
    # --- end part A ---
    # --- governance area part B (B084, fork b) ---
    "board.agenda": (
        (A("rule:board.action_without_meeting", why="D124: unanimous, or majority (Bylaws)"),),
        (A("rule:board.consent_days", ("3", "7"), why="how long a written consent stays open"),),
        (
            A(
                "rule:board.open_meeting_items",
                ("budget,special_assessment", "budget,special_assessment,policy", "none"),
                why="kinds never decided by written consent",
            ),
        ),
        (A("rule:govcal.budget_adoption_days", ("0", "30"), why="lead time; 0 switches off"),),
        (A("setup_mode", why="D112 addendum: on a test system only members with a login sign"),),
    ),
    "board.meeting_workspace": (
        (_LEVEL,),
        (A("rule:meeting.owner_notice_days", ("3", "10"), why="the notice step's rule line"),),
        (_DELIVERY,),
        (_HOLD,),
    ),
    "governance.voting_page": (
        (A("feature:votes"),),
        (A("feature:elections"),),
        (A("feature:surveys"),),
        (A("feature:consents", why="the old written-consent address"),),
    ),
    "board.actions": ((A("feature:renewals", why="the set-aside address"),),),
    # --- end part B ---
    # --- governance area part C (B084, fork c) ---
    # (The Gemini key for the governing documents' reading and the letter's draft is a server
    # credential, not a variants.py setting: walked with a local parametrize in the scenarios.)
    "esign.envelope": ((A("feature:esign", why="every e-signature page 404 when off"),),),
    "esign.seal": (
        (A("security_level", why="D111/D93: High a second approver; Medium/Low 24-h notice"),),
        (A("setup_mode", why="D112: never alone for the sysadmin who makes the certificate"),),
    ),
    "board.annual_letter_flow": (
        (A("mail_hold", why="D173: the letter's email held for owners, sent to the board"),),
        (A("delivery", why="the owner's own choice: the letter by email or on paper"),),
    ),
    "setup.governing_docs": (
        (A("setup_mode", why="D112: a proposal that loosens a control saved alone"),),
    ),
    # --- end part C ---
    # --- governance area part D (B084, fork d) ---
    "election.nominations": (
        (A("feature:elections", why="the election pages and every nomination step"),),
        (A("mail_hold", why="D173: the nominee's email held for an owner, sent to the board"),),
    ),
    "vote.paper_notices": (
        (A("delivery", why="the paper owner's own notice choice: no effect on the voting letter"),),
    ),
    "resolution.daily_summary": (
        (A("feature:summary_paper", why="a Paper mail batch for owners without email"),),
        (A("mail_hold", why="D173: the summary email held for owners, sent to the board"),),
    ),
    "contact.staff_change": (
        (A("security_level", why="D111/D168: the fresh-check window, 5 min High, 15 Medium/Low"),),
    ),
    "reimbursement.claim": (
        (A("security_level", why="D111: the second-approval preset, $500/$1,000/$2,500"),),
        (
            A(
                "rule:reimbursement.second_approval_cents",
                ("5000", "50000"),
                why="the board's recorded threshold overrides the preset (stricter values: "
                "raising it above the preset is a waiting proposal, its own flow)",
            ),
        ),
        (A("feature:reimbursements", why="the claim pages"),),
        (A("setup_mode", why="D112: one board member completes a two-approval claim alone"),),
    ),
    # --- end part D ---
}

# The product modules on each declared function's path (the undeclared-setting check).
MODULES: dict[str, tuple[str, ...]] = {
    "signin.phone_codes": ("accounts/phone_signin.py", "accounts/phone_views.py"),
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
    "inbox.access": ("comms/inbox_ui.py",),
    "inbox.board_voice": ("comms/threads.py",),
    "paper.service_send": ("comms/service_send.py", "comms/print_mail.py"),
    "paper.prefer_email": ("core/pdf.py",),
    "mail.hold_area": ("comms/mailhold.py",),
    "mail.one_owner_area": ("comms/paper_statements.py",),
    "ops.work_order_send": ("operations/work_order_send.py",),
    "vendors.w9_record": ("operations/vendor_onboarding.py",),
    "vendors.reviews_write": ("community/vendor_reviews.py",),
    "vendors.1099_list": ("ledger/books/tax.py",),
    "help.getting_started": ("community/checklist.py",),
    "payments.how_to_pay_variants": ("payments/services.py", "payments/costs.py"),
    # --- governance area part A (B084, fork a) ---
    "arc.acknowledgements": ("arc/signoffs.py", "arc/signoff_views.py", "arc/form_files.py"),
    "arc.multiple_choices": ("arc/choices.py", "arc/views.py"),
    "arc.paper_inbox": ("arc/paper.py", "arc/paper_views.py"),
    "arc.two_votes": ("arc/services.py", "arc/views.py"),
    # --- end part A ---
    # --- governance area part B (B084, fork b) ---
    "board.agenda": ("governance/agenda.py", "governance/govcal.py", "core/batch_decisions.py"),
    "board.guided_meeting": ("governance/live_meeting.py", "governance/live_views.py"),
    "board.live_meeting_090": (
        "governance/live_chair.py",
        "governance/live_minutes.py",
        "governance/checkin.py",
        "governance/live_views.py",
    ),
    "board.meeting_workspace": ("governance/services.py", "comms/owner_comms.py"),
    "governance.voting_page": ("governance/voting_views.py", "governance/views.py"),
    "board.actions": ("documents/renewals.py", "core/decisions.py"),
    # --- end part B ---
    # --- governance area part C (B084, fork c) ---
    "documents.add": (
        "documents/add_document.py",
        "documents/add_places.py",
        "documents/add_views.py",
    ),
    "documents.by_email": ("comms/inbox_documents.py", "comms/inbox_views.py"),
    "esign.envelope": ("documents/esign.py", "documents/esign_views.py"),
    "esign.seal": ("documents/esign_seal.py", "core/credentials.py", "core/keys_views.py"),
    "board.annual_letter_flow": (
        "governance/presidents_letter.py",
        "governance/letter_views.py",
        "governance/letter_draft.py",
    ),
    "setup.governing_docs": ("community/docread.py", "community/setup_views.py"),
    # --- end part C ---
    # --- governance area part D (B084, fork d) ---
    "election.nominations": ("governance/elections.py", "governance/election_views.py"),
    "vote.paper_notices": ("governance/paper_voting.py", "comms/papermail_views.py"),
    "resolution.daily_summary": ("governance/resolution_summary.py",),
    "contact.staff_change": (
        "community/services.py",
        "community/account_views.py",
        "core/fresh_mfa.py",
    ),
    "reimbursement.claim": ("operations/reimbursements.py", "operations/payout_views.py"),
    # --- end part D ---
}

_DUE_DAY = "a date printed on the statement, not a branch in what it does"
_APPROVAL = "how the notice is approved: walked under comms.approval"
_ONE_OWNER_ELSEWHERE = "who gets a letter: walked under notice.one_owner_rule"
# D-PRELAUNCH (0.139.0 review BUG-002): owner_comms reads the hold only to
# refuse approving a pre-launch send once mail is open; a usual notice's path
# is the same either way (comms/tests/test_prelaunch_send.py).
_PRELAUNCH_ONLY = (
    "read only for a pre-launch send (refused once the hold is off); a usual notice "
    "takes the same path either way (test_prelaunch_send)"
)
NOT_VARIANTS: dict[str, dict[str, str]] = {
    # D-LETTER-TYPES: both types of board letter share one list.
    "board.annual_letter_flow": {
        "feature:esign": "only offers the other type of board letter beside New letter; the "
        "annual letter's own steps are the same either way (governance/tests/test_letter_types.py)",
    },
    # D-FEES: the check fee only adds one sentence to the check lines; its
    # wording is checked in ledger/tests/test_fees_and_fines.py.
    "payments.how_to_pay_variants": {
        "rule:payments.check_fee_cents": "adds one fee sentence to the pay-by-check lines; "
        "the same path either way (test_fees_and_fines check fee tests)",
    },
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
    "notice.special_assessment": {
        "setup_mode": _APPROVAL,
        "security_level": _APPROVAL,
        "mail_hold": _PRELAUNCH_ONLY,
    },
    "notice.meeting": {
        "setup_mode": _APPROVAL,
        "security_level": _APPROVAL,
        "mail_hold": _PRELAUNCH_ONLY,
    },
    "budget.notice": {
        "setup_mode": _APPROVAL,
        "security_level": _APPROVAL,
        "mail_hold": _PRELAUNCH_ONLY,
    },
    "announcement.mailed": {
        "setup_mode": _APPROVAL,
        "security_level": _APPROVAL,
        "mail_hold": _PRELAUNCH_ONLY,
    },
    "special_assessment.my_account": {
        "rule:dues.due_day": "the day autopay charges, a date, not a branch of what is shown",
        "rule:payments.autopay_review_cents": "the review threshold of the autopay run (worker)",
        "setup_mode": "the review of a large autopay run, not what My account shows",
    },
    "notice.one_owner_rule": {
        "setup_mode": _APPROVAL,
        "security_level": _APPROVAL,
        "mail_hold": _PRELAUNCH_ONLY,
    },
    "comms.approval": {
        "rule:notices.one_owner_by_email_is_enough": _ONE_OWNER_ELSEWHERE,
        "mail_hold": _PRELAUNCH_ONLY,
    },
    # B084 area walk
    "mail.hold_area": {"setup_mode": "who may open the hold: walked under mail.prelaunch_hold"},
    "mail.one_owner_area": {
        "rule:statements.paper_frequency": "set on (monthly) by every scenario: the batch exists",
        "rule:statements.paper_every_home": "set on by every scenario: no home left out for "
        "owing nothing, so only the one-owner rule decides",
        "rule:payments.accept_checks": "what the statement says about paying: statements.monthly_paper",
        "feature:online_payments": "what the statement says about paying: statements.monthly_paper",
        "feature:autopay": "what the statement says about paying: statements.monthly_paper",
    },
    "paper.prefer_email": {
        "feature:paper_invitations": "invitation letters, not the box (people.invitations)",
        "rule:print_mail.letter_cents": "the price on the test page's estimate, not the box",
    },
    "paper.service_send": {
        "rule:print_mail.provider": "which service: PostGrid here, Click2Mail in paper.click2mail, "
        "DocuPost in paper.enclosures",
        "rule:print_mail.letter_cents": "a price in the cost estimate, not a branch of what is sent or to whom",
        "rule:print_mail.extra_page_cents": "a price in the cost estimate, not a branch of what is sent or to whom",
        "rule:print_mail.docupost_low_balance_cents": "a DocuPost balance warning, not PostGrid's send",
    },
    # Area ops/vendors (B084)
    "vendors.w9_record": {
        "rule:vendor.onboarding_link_days": "when the emailed form link expires: a date, "
        "not a branch of recording or approving (unit-tested in test_vendor_onboarding)",
        "rule:vendor.w9_retention_years": "when held W-9 files are disposed of: the W-9 "
        "retention page, not recording one",
        "rule:anomaly.payee_change_days": "how far back a changed vendor address counts when "
        "deciding who approves the vendor's own answer, not recording a W-9 (unit-tested in "
        "test_vendor_chase and test_certificate_reader)",
    },
    "vendors.1099_list": {
        "rule:tax.hoa_rate_bp": "the Form 1120-H tax rate on the tax worksheet, not the 1099 list",
        "rule:tax.nonqualifying_accounts": "Form 1120-H exempt-function income, not the 1099 list",
        "rule:tax.federal_form": "the form named at the top of the tax worksheet, not the 1099 "
        "list (unit-tested in test_tax_form_choice)",
        "rule:tax.nonresidential_lots": "the Form 1120-H 85% test, not the 1099 list "
        "(unit-tested in test_tax_form_choice)",
        "rule:tax.1099_rent_categories": "which expense codes count as rents on 1099-MISC "
        "(unit-tested in test_1099_list)",
        "rule:tax.1099_misc_categories": "which expense codes count for 1099-MISC; saving it is "
        "walked in test_found_bugs_ops_vendors.py (fixed in 0.85.0)",
    },
    "vendors.reviews_write": {
        "rule:vendor_reviews.per_day": "a per-person daily limit on new reviews: how many, "
        "not who may write or what shows (unit-tested: test_rate_limit)",
    },
    "help.getting_started": {
        "rule:help.welcome_days": "how many days the Getting started card stays on the "
        "dashboard after a first sign-in; every persona login is new, so always inside it "
        "(the window's edge is unit-tested: test_the_card_shows_only_in_the_first_days)",
    },
    # --- governance area part A (B084, fork a) ---
    "arc.two_votes": {
        # 0.108 (D-ARC-RETURN): each value and branch is walked in arc/tests.
        "rule:arc.return_votes_required": "how many matching send-back or pending-permit votes "
        "return a request to the owner (1 and 2 walked in arc/tests)",
        "rule:arc.deny_and_return": "whether a Deny vote holds a return for the full committee "
        "(wait and return walked in arc/tests/test_one_vote_returns_0108.py)",
        "rule:arc.appeal_days": (
            "the last day to appeal, a date on the decision; appeals inside it are walked, "
            "the lapse is a unit test (arc/tests/test_two_votes_send_back)"
        ),
        "rule:arc.deemed_approval": (
            "the daily job approving a request nobody decided in time: no persona acts "
            "(arc/tests/test_two_votes_send_back::test_deemed_approval_respects_the_pause)"
        ),
        "rule:arc.review_days": (
            "the review clock's length, a date (review_due_on); set to 45 in the "
            "clock_on_resubmission variant"
        ),
        "rule:arc.refer_days_before_deadline": (
            "the day a review short of reviewers goes to the board meeting (0.88.0): a date; "
            "the personas walk before it and on it (_a_near_deadline), the business-day count "
            "and other values are unit tests (arc/tests/test_owner_feedback_088)"
        ),
    },
    # --- end part A ---
    # --- governance area part B (B084, fork b) ---
    "board.agenda": {
        "rule:board.executive_session_topics": "the private topics offered on the item form; "
        "the private-item scenarios use a topic in the default list",
        "feature:reserves": "the calendar's reserve-plan topic and the reserve plan's own "
        "switch: on as the scene of the reserve-plan scenario",
    },
    "board.live_meeting_090": {
        "rule:meeting.owner_notice_days": "how long the owner vote put from the chair's "
        "screen stays open (a date window), not who may act; walked in "
        "governance/tests/test_live_meeting_090.py::"
        "test_owner_vote_window_is_at_least_the_owners_notice_days",
    },
    "board.meeting_workspace": {
        "rule:records.response_days": "records requests (governance/services.py), not meetings",
        "rule:vote.quorum_percent": "formal votes: their warning is walked under "
        "governance.voting_page",
        "rule:vote.pass_percent": "formal votes, not the meeting workspace",
        "rule:notices.one_owner_by_email_is_enough": "who gets a letter: walked under "
        "notice.one_owner_rule and notice.meeting",
        "setup_mode": "how the notice is approved alone in setup mode: walked under comms.approval",
    },
    "governance.voting_page": {
        "feature:calendar": "meetings on the calendar: the calendar's own scenarios",
    },
    "board.actions": {
        "feature:payment_plans": "a kind of decision on the page (finance area)",
        "feature:reimbursements": "a kind of decision on the page (finance area)",
    },
    # --- end part B ---
    # --- governance area part C (B084, fork c) ---
    "setup.governing_docs": {
        "security_level": "the wizard's own Security level step (community/setup_views.py), "
        "not the governing documents step",
    },
    # --- end part C ---
    # --- governance area part D (B084, fork d) ---
    "election.nominations": {
        "rule:vote.quorum_percent": "the election's tally at certification, not nominations",
    },
    "vote.paper_notices": {
        "rule:print_mail.certified_cents": "print-and-mail service prices, not who gets a letter",
        "rule:print_mail.certified_receipt_cents": "print-and-mail service prices",
        "rule:print_mail.letter_cents": "print-and-mail service prices",
    },
    "contact.staff_change": {
        "rule:notices.electronic_consent_required": "notice consent, not a contact change",
        "feature:volunteering": "opens a seller's volunteer turns at a sale, not a contact change",
        "feature:directory": (
            "the Neighbor directory switch decides what Board and committees shows "
            "(0.89.0), not who may change a contact or who is told"
        ),
        "setup_mode": "setup mode never waives the staff fresh check (read for other steps)",
        "rule:security.confirm_window_minutes": (
            "the window follows the security level's preset unless the board records its own "
            "(walked through security_level)"
        ),
    },
    # --- end part D ---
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


_B084_STAFF_SIDE = (*_BOARD, "manager")
_B084_INBOX_READERS = (*_B084_STAFF_SIDE, "auditor")
_B084_NO_PAGE = (
    "No login of their own (sole_no_login, paper_no_login, household_no_login, vendor) or no "
    "second factor yet (unenrolled): they open no page; anonymous access is walked"
)


def _B084_PAGES_REFUSED(*allowed: str) -> tuple[str, ...]:
    """Every login with a second factor, and nobody signed in, except ``allowed``."""
    return tuple(k for k in (*_WITH_MFA, "anonymous") if k not in allowed)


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
# B084 people and setup.
_SIGNED_OUT = ("anonymous", "unenrolled")
_NO_LOGIN_ONLY = (
    "No login of their own (sole_no_login, paper_no_login, household_no_login, vendor): they "
    "appear only as the subject of others' steps (a letter's recipient, a merged record)"
)
_SETUP_IS_BOARDS = (
    "The Setup guide is the board's: every other persona's refusal is walked in setup.wizard; "
    "no login of their own for the rest"
)


def _all_but(*allowed: str) -> tuple[str, ...]:
    return tuple(k for k in _ACTORS if k not in allowed)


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
    "payments.refund_request": D(
        (
            "manager",
            "auditor",
            "sole_owner",
            "arc_reviewer",
            "sysadmin",
            "tenant",
            "committee_chair",
        ),
        _NOT_WALKED,
        ("payments.manage", "payments.refund_approve"),
        targets=(
            ("revoke", "payments.refund_approve", "treasurer"),
            ("grant", "payments.manage", "manager"),
        ),
    ),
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
    "arc.letter_mail": D(
        ("two_lots", "tenant", "committee_member", "sysadmin", "sole_owner"),
        _NOT_WALKED,
        ("arc.letter_mail",),
        targets=(("revoke", "arc.letter_mail", "arc_reviewer"),),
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
    "documents.add": D(
        tuple(k for k in _ACTORS if k not in (*_BOARD, "manager")),
        "No login of their own (sole_no_login, paper_no_login, household_no_login, vendor)",
        ("document.add",),
    ),
    "documents.by_email": D(
        tuple(k for k in _ACTORS if k not in (*_BOARD, "manager")),
        "No login of their own (sole_no_login, paper_no_login, household_no_login, vendor)",
        ("document.add",),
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
    "invoice.bill": D(
        ("auditor", "sysadmin", "sole_owner", "tenant", "committee_chair"),
        _NOT_WALKED,
        ("invoice.enter",),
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
    # B084 area walk: communications and the association inbox (test_area_comms_inbox.py)
    "inbox.access": D(
        _B084_PAGES_REFUSED(*_B084_INBOX_READERS, "arc_reviewer"),
        _B084_NO_PAGE,
        ("inbox.view",),
    ),
    "inbox.receive_reply": D(
        (
            "tenant",
            "view_only",
            "former_owner",
            "sole_no_login",
            "paper_no_login",
            "household_no_login",
        ),
        "Never issued a reply code: no home or thread of their own (auditor, sysadmin), not a "
        "person (vendor, anonymous; an unknown sender is walked with a stranger's address), or "
        "no second factor yet (unenrolled)",
    ),
    "inbox.held_confirm": D(
        (
            "auditor",
            "arc_reviewer",
            "sysadmin",
            "sole_owner",
            "joint_a",
            "tenant",
            "two_lots",
            "anonymous",
        ),
        "An owner, contact or committee member with no inbox role: refused exactly like "
        "sole_owner, joint_a and two_lots (walked); " + _B084_NO_PAGE,
        ("inbox.act",),
        targets=(("grant", "inbox.act", "auditor"), ("revoke", "inbox.act", "president")),
    ),
    "inbox.board_voice": D(
        ("joint_b", "tenant", "auditor"),
        "Not on the request's thread and no board role: the email and page are walked for the "
        "owner side and the board side; " + _B084_NO_PAGE,
        ("request.manage",),
        targets=(
            ("grant", "request.manage", "auditor"),
            ("revoke", "request.manage", "president"),
        ),
    ),
    "emails.wording": D(
        (),
        "Gets none of these emails: board emails go to board members, owner emails to the owner "
        "who acted (both walked)",
    ),
    "inbox.new_item": D(_B084_PAGES_REFUSED(*_B084_STAFF_SIDE), _B084_NO_PAGE, ("inbox.act",)),
    "inbox.file_block_junk": D(
        _B084_PAGES_REFUSED(*_B084_STAFF_SIDE), _B084_NO_PAGE, ("inbox.act", "inbox.junk")
    ),
    "inbox.link_save_address": D(
        _B084_PAGES_REFUSED(*_B084_STAFF_SIDE),
        _B084_NO_PAGE,
        ("inbox.save_address_propose",),
        equivalent=(
            (
                "grant:inbox.save_address_propose:arc_reviewer",
                "The ARC reviewer, the only login with inbox.act but not this permission, "
                "cannot see people: the person is looked up first (404, walked); every other "
                "refused login lacks inbox.act (403 before the save rule, walked)",
            ),
        ),
    ),
    "inbox.settings_purge": D(
        _B084_PAGES_REFUSED(*_BOARD), _B084_NO_PAGE, ("inbox.configure", "inbox.purge")
    ),
    "inbox.speed": D(
        _B084_PAGES_REFUSED(*_B084_STAFF_SIDE, "arc_reviewer"),
        _B084_NO_PAGE,
        ("inbox.claim", "inbox.snooze", "inbox.configure"),
        targets=(
            ("grant", "inbox.configure", "manager"),
            ("revoke", "inbox.configure", "president"),
        ),
    ),
    "inbox.type_ahead_phishing": D(
        _B084_PAGES_REFUSED(*_B084_STAFF_SIDE, "auditor"), _B084_NO_PAGE, ("inbox.file_many",)
    ),
    "inbox.first_connection": D(
        _B084_PAGES_REFUSED("sysadmin"), _B084_NO_PAGE, ("system.manage_keys",)
    ),
    "email.ses_key": D(
        _B084_PAGES_REFUSED("sysadmin"),
        _B084_NO_PAGE,
        ("system.manage_keys", "system.approve_keys"),
        targets=(
            ("revoke", "system.manage_keys", "sysadmin"),
            ("grant", "system.manage_keys", "president"),
            ("revoke", "system.approve_keys", "president"),
        ),
    ),
    "email.ses_delivery": D(
        ("two_lots",),
        "The reports are read by the worker, not a person; what a person sees is their own "
        "My profile (walked: the bouncing owner, and another owner who sees nothing of it) and "
        "System status (walked: the sysadmin, the only role with it)",
        ("system.view_status",),
    ),
    "email.usage_limits": D(
        _B084_PAGES_REFUSED(*_BOARD, "sysadmin"),
        _B084_NO_PAGE,
        ("email.usage_limits",),
        targets=(
            ("revoke", "email.usage_limits", "sysadmin"),
            ("revoke", "email.usage_limits", "president"),
            ("grant", "email.usage_limits", "manager"),
        ),
    ),
    "thread.several_people": D(
        _B084_PAGES_REFUSED(*_B084_STAFF_SIDE, "two_lots"),
        _B084_NO_PAGE,
        ("thread.recipients", "thread.anonymous"),
        targets=(
            ("grant", "thread.recipients", "auditor"),
            ("revoke", "thread.recipients", "president"),
            ("grant", "thread.anonymous", "manager"),
            ("revoke", "thread.anonymous", "president"),
        ),
    ),
    "paper.service_send": D(
        _B084_PAGES_REFUSED(*_B084_STAFF_SIDE),
        "A household member not on a deed gets no letter (D44) and has no login "
        "(household_no_login); no login at all (vendor) or no second factor (unenrolled)",
        ("mail.print",),
    ),
    "paper.enclosures": D(
        ("arrears_owner", "sole_owner"),
        "A collection notice concerns the arrears owner's home only; every other owner is "
        "refused its pages like sole_owner (walked)",
        ("mail.print",),
    ),
    "paper.partial": D(
        ("paper_owner", "auditor"),
        "Refused Paper mail like every login without mail.print (walked in paper.service_send)",
        ("mail.print",),
    ),
    "paper.statement_period": D(
        ("sole_owner", "tenant", "auditor", "two_lots", "sysadmin", "anonymous"),
        "Refused like the walked persona of the same kind (another home's owner or the home's "
        "tenant 404, the home's owner 403, staff without statements.send); " + _B084_NO_PAGE,
        ("statements.send",),
    ),
    "paper.click2mail": D(
        tuple(k for k in _B084_PAGES_REFUSED(*_BOARD) if k != "sysadmin"),
        _B084_NO_PAGE,
        ("community.manage_rules", "system.manage_keys"),
        targets=(
            ("grant", "community.manage_rules", "manager"),
            ("revoke", "community.manage_rules", "president"),
        ),
    ),
    "paper.prefer_email": D(
        ("arrears_owner", "tenant", "manager", "anonymous"),
        "An owner who chose email notices (like sole_owner) or a contact (like tenant): the "
        "short link is walked for both; household_no_login gets no letter; unenrolled and "
        "vendor have no home",
    ),
    "transfer.seller_notice": D(_B084_PAGES_REFUSED(*_BOARD), _B084_NO_PAGE, ("ownership.manage",)),
    "transfer.former_owner_account": D(
        ("buyer", "sole_owner", "auditor"),
        "No part in a former owner's dormant account: refused Collections like sole_owner "
        "(walked); board members act like the president (walked)",
        ("collections.manage",),
        targets=(
            ("grant", "collections.manage", "auditor"),
            ("revoke", "collections.manage", "president"),
        ),
    ),
    "mail.hold_area": D(
        ("sole_owner",),
        "The hold itself is walked for every role in mail.prelaunch_hold; here only where this "
        "area sends (an owner's thread email, a board member's, a live mailing)",
    ),
    "mail.one_owner_area": D(
        ("sole_no_login",),
        "The rule only changes homes with an email owner and a paper owner (the director's "
        "shared home); others keep their letter (paper_no_login walked)",
    ),
    # B084 area "people and setup" (test_area_people_setup.py): every login and the
    # anonymous visitor is walked; the people without a login of their own are n/a.
    "home_picker.suggest": D(("former_owner", "sysadmin", *_SIGNED_OUT), _NO_LOGIN_ONLY),
    "fresh_check.sensitive": D(
        _all_but(*_BOARD),
        _NO_LOGIN_ONLY,
        ("mfa_reset.start",),
        targets=(
            ("grant", "mfa_reset.start", "arc_reviewer"),
            ("revoke", "mfa_reset.start", "secretary"),
        ),
    ),
    "community.town_line": D(_all_but(*_BOARD), _NO_LOGIN_ONLY, ("community.manage_rules",)),
    "person.merge": D(_all_but(*_BOARD), _NO_LOGIN_ONLY, ("person.merge",)),
    "recovery.shorten": D(
        _all_but(*_BOARD),
        _NO_LOGIN_ONLY,
        ("account_recovery.shorten_propose", "account_recovery.shorten_approve"),
        targets=(
            ("grant", "account_recovery.shorten_approve", "arc_reviewer"),
            ("revoke", "account_recovery.shorten_approve", "treasurer"),
        ),
    ),
    "register.conflicts": D(_all_but(*_BOARD), _NO_LOGIN_ONLY, ("ownership.manage",)),
    "rollout.invite": D(_all_but(*_BOARD), _NO_LOGIN_ONLY, ("invite.send",)),
    "settings.zone_logo_records": D(
        _all_but(*_BOARD, "sysadmin"), _NO_LOGIN_ONLY, ("community.manage_rules", "branding.manage")
    ),
    "settings.page": D(_all_but(*_BOARD, "manager", "auditor"), _NO_LOGIN_ONLY, ("lot.view_all",)),
    "setup.wizard": D(_all_but(*_BOARD), _NO_LOGIN_ONLY, ("community.manage_rules",)),
    "setup.progress": D((), _SETUP_IS_BOARDS),
    "setup.order": D((), _SETUP_IS_BOARDS),
    "preview.view_as_person": D(
        _all_but(*_BOARD, "manager"),
        _NO_LOGIN_ONLY,
        ("portal.preview_as_owner", "person.manage"),
        equivalent=(
            (
                "grant:person.manage:arc_reviewer",
                "Both routes into a preview need portal.preview_as_owner first "
                "(core.preview.start and start_person): person.manage alone starts none; the "
                "person pages it opens are walked in person.merge and access.permission_rules",
            ),
        ),
    ),
    "welcome.letter": D(_all_but(*_BOARD), _NO_LOGIN_ONLY, ("letters.manage",)),
    "welcome.own_letter": D(
        (
            "manager",
            "auditor",
            "former_owner",
            "tenant",
            "authorized",
            "view_only",
            "sysadmin",
            *_SIGNED_OUT,
        ),
        _NO_LOGIN_ONLY,
        ("help.checklist",),
    ),
    "offices.duties": D(_all_but(*_BOARD), _NO_LOGIN_ONLY, ("community.manage_rules",)),
    "offices.read": D(_SIGNED_OUT, _NO_LOGIN_ONLY, ("rolemap.view_simple",)),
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

# Area ops/vendors (B084): generated from test_area_ops_vendors.py's own decisions (every
# persona walked; a refusal there is 403, 404, sent to sign in, or a part that is not drawn).
# test_area_ops_vendors.py::test_every_persona_is_decided_for_every_function keeps them equal.
_OPS_ALL_WALKED = "None: every persona is walked for this function (test_area_ops_vendors.py)"
DECISIONS.update(
    {
        "ops.work_order_send": D(
            (
                "auditor",
                "sysadmin",
                "arc_reviewer",
                "committee_chair",
                "committee_member",
                "other_committee",
                "sole_owner",
                "joint_a",
                "joint_b",
                "mixed_sole",
                "mixed_joint",
                "two_lots",
                "sole_no_login",
                "phone_only",
                "paper_owner",
                "paper_no_login",
                "autopay_owner",
                "credit_owner",
                "arrears_owner",
                "buyer",
                "former_owner",
                "tenant",
                "authorized",
                "view_only",
                "household_no_login",
                "unenrolled",
                "vendor",
                "anonymous",
            ),
            _OPS_ALL_WALKED,
            ("workorder.manage",),
        ),
        "vendors.w9_record": D(
            (
                "auditor",
                "sysadmin",
                "arc_reviewer",
                "committee_chair",
                "committee_member",
                "other_committee",
                "sole_owner",
                "joint_a",
                "joint_b",
                "mixed_sole",
                "mixed_joint",
                "two_lots",
                "sole_no_login",
                "phone_only",
                "paper_owner",
                "paper_no_login",
                "autopay_owner",
                "credit_owner",
                "arrears_owner",
                "buyer",
                "former_owner",
                "tenant",
                "authorized",
                "view_only",
                "household_no_login",
                "unenrolled",
                "vendor",
                "anonymous",
            ),
            _OPS_ALL_WALKED,
            ("vendor.onboarding_invite", "vendor.onboarding_review"),
        ),
        "vendors.w9_view": D(
            (
                "manager",
                "auditor",
                "sysadmin",
                "arc_reviewer",
                "committee_chair",
                "committee_member",
                "other_committee",
                "sole_owner",
                "joint_a",
                "joint_b",
                "mixed_sole",
                "mixed_joint",
                "two_lots",
                "sole_no_login",
                "phone_only",
                "paper_owner",
                "paper_no_login",
                "autopay_owner",
                "credit_owner",
                "arrears_owner",
                "buyer",
                "former_owner",
                "tenant",
                "authorized",
                "view_only",
                "household_no_login",
                "unenrolled",
                "vendor",
                "anonymous",
            ),
            _OPS_ALL_WALKED,
            ("vendor.w9_view",),
            targets=(
                # The manager works the vendor pages and is refused only by vendor.w9_view;
                # the ARC reviewer (the default pick) is refused earlier by the vendor pages.
                ("grant", "vendor.w9_view", "manager"),
                ("revoke", "vendor.w9_view", "president"),
            ),
        ),
        "vendors.1099_list": D(
            (
                "manager",
                "sysadmin",
                "arc_reviewer",
                "committee_chair",
                "committee_member",
                "other_committee",
                "sole_owner",
                "joint_a",
                "joint_b",
                "mixed_sole",
                "mixed_joint",
                "two_lots",
                "sole_no_login",
                "phone_only",
                "paper_owner",
                "paper_no_login",
                "autopay_owner",
                "credit_owner",
                "arrears_owner",
                "buyer",
                "former_owner",
                "tenant",
                "authorized",
                "view_only",
                "household_no_login",
                "unenrolled",
                "vendor",
                "anonymous",
            ),
            _OPS_ALL_WALKED,
            ("tax.view",),
        ),
        "vendors.reviews_write": D(
            (
                "manager",
                "auditor",
                "sysadmin",
                "sole_no_login",
                "paper_no_login",
                "former_owner",
                "view_only",
                "household_no_login",
                "unenrolled",
                "vendor",
                "anonymous",
            ),
            _OPS_ALL_WALKED,
            ("vendor_review.write",),
        ),
        "vendors.reviews_read": D(
            (
                "sysadmin",
                "sole_no_login",
                "paper_no_login",
                "former_owner",
                "household_no_login",
                "unenrolled",
                "vendor",
                "anonymous",
            ),
            _OPS_ALL_WALKED,
            ("vendor_review.view",),
        ),
        "vendors.reviews_decide": D(
            (
                "manager",
                "auditor",
                "sysadmin",
                "arc_reviewer",
                "committee_chair",
                "committee_member",
                "other_committee",
                "sole_owner",
                "joint_a",
                "joint_b",
                "mixed_sole",
                "mixed_joint",
                "two_lots",
                "sole_no_login",
                "phone_only",
                "paper_owner",
                "paper_no_login",
                "autopay_owner",
                "credit_owner",
                "arrears_owner",
                "buyer",
                "former_owner",
                "tenant",
                "authorized",
                "view_only",
                "household_no_login",
                "unenrolled",
                "vendor",
                "anonymous",
            ),
            _OPS_ALL_WALKED,
            ("vendor_review.moderate",),
        ),
        "ops.background_runs": D(
            (
                "manager",
                "sysadmin",
                "arc_reviewer",
                "committee_chair",
                "committee_member",
                "other_committee",
                "sole_owner",
                "joint_a",
                "joint_b",
                "mixed_sole",
                "mixed_joint",
                "two_lots",
                "sole_no_login",
                "phone_only",
                "paper_owner",
                "paper_no_login",
                "autopay_owner",
                "credit_owner",
                "arrears_owner",
                "buyer",
                "former_owner",
                "tenant",
                "authorized",
                "view_only",
                "household_no_login",
                "unenrolled",
                "vendor",
                "anonymous",
            ),
            _OPS_ALL_WALKED,
            ("books.package",),
        ),
        "ops.server_tasks": D(
            (
                "president",
                "treasurer",
                "secretary",
                "director",
                "manager",
                "auditor",
                "arc_reviewer",
                "committee_chair",
                "committee_member",
                "other_committee",
                "sole_owner",
                "joint_a",
                "joint_b",
                "mixed_sole",
                "mixed_joint",
                "two_lots",
                "sole_no_login",
                "phone_only",
                "paper_owner",
                "paper_no_login",
                "autopay_owner",
                "credit_owner",
                "arrears_owner",
                "buyer",
                "former_owner",
                "tenant",
                "authorized",
                "view_only",
                "household_no_login",
                "unenrolled",
                "vendor",
                "anonymous",
            ),
            _OPS_ALL_WALKED,
            ("system.run_task",),
        ),
        "ops.emergency_sheet": D(
            (
                "manager",
                "auditor",
                "arc_reviewer",
                "committee_chair",
                "committee_member",
                "other_committee",
                "sole_owner",
                "joint_a",
                "joint_b",
                "mixed_sole",
                "mixed_joint",
                "two_lots",
                "sole_no_login",
                "phone_only",
                "paper_owner",
                "paper_no_login",
                "autopay_owner",
                "credit_owner",
                "arrears_owner",
                "buyer",
                "former_owner",
                "tenant",
                "authorized",
                "view_only",
                "household_no_login",
                "unenrolled",
                "vendor",
                "anonymous",
            ),
            _OPS_ALL_WALKED,
            ("system.view_tasks", "system.run_task", "system.confirm_emergency_sheet"),
        ),
        "ops.failed_work": D(
            (
                "manager",
                "auditor",
                "arc_reviewer",
                "committee_chair",
                "committee_member",
                "other_committee",
                "sole_owner",
                "joint_a",
                "joint_b",
                "mixed_sole",
                "mixed_joint",
                "two_lots",
                "sole_no_login",
                "phone_only",
                "paper_owner",
                "paper_no_login",
                "autopay_owner",
                "credit_owner",
                "arrears_owner",
                "buyer",
                "former_owner",
                "tenant",
                "authorized",
                "view_only",
                "household_no_login",
                "unenrolled",
                "vendor",
                "anonymous",
            ),
            _OPS_ALL_WALKED,
            ("failed_work.handle",),
        ),
        "ops.scheduled_jobs": D(
            (
                "manager",
                "auditor",
                "arc_reviewer",
                "committee_chair",
                "committee_member",
                "other_committee",
                "sole_owner",
                "joint_a",
                "joint_b",
                "mixed_sole",
                "mixed_joint",
                "two_lots",
                "sole_no_login",
                "phone_only",
                "paper_owner",
                "paper_no_login",
                "autopay_owner",
                "credit_owner",
                "arrears_owner",
                "buyer",
                "former_owner",
                "tenant",
                "authorized",
                "view_only",
                "household_no_login",
                "unenrolled",
                "vendor",
                "anonymous",
            ),
            _OPS_ALL_WALKED,
            ("system.view_tasks", "system.run_task"),
        ),
        "ops.provider_tests": D(
            (
                "president",
                "treasurer",
                "secretary",
                "director",
                "manager",
                "auditor",
                "arc_reviewer",
                "committee_chair",
                "committee_member",
                "other_committee",
                "sole_owner",
                "joint_a",
                "joint_b",
                "mixed_sole",
                "mixed_joint",
                "two_lots",
                "sole_no_login",
                "phone_only",
                "paper_owner",
                "paper_no_login",
                "autopay_owner",
                "credit_owner",
                "arrears_owner",
                "buyer",
                "former_owner",
                "tenant",
                "authorized",
                "view_only",
                "household_no_login",
                "unenrolled",
                "vendor",
                "anonymous",
            ),
            _OPS_ALL_WALKED,
            ("system.view_status",),
        ),
        "ops.incidents": D(
            (
                "manager",
                "arc_reviewer",
                "committee_chair",
                "committee_member",
                "other_committee",
                "sole_owner",
                "joint_a",
                "joint_b",
                "mixed_sole",
                "mixed_joint",
                "two_lots",
                "sole_no_login",
                "phone_only",
                "paper_owner",
                "paper_no_login",
                "autopay_owner",
                "credit_owner",
                "arrears_owner",
                "buyer",
                "former_owner",
                "tenant",
                "authorized",
                "view_only",
                "household_no_login",
                "unenrolled",
                "vendor",
                "anonymous",
            ),
            _OPS_ALL_WALKED,
            ("incident.view", "incident.manage"),
            targets=(
                # The auditor reads incidents and is refused only by incident.manage; the ARC
                # reviewer (the default pick) lacks incident.view, so manage alone opens nothing.
                ("grant", "incident.view", "arc_reviewer"),
                ("revoke", "incident.view", "president"),
                ("grant", "incident.manage", "auditor"),
                ("revoke", "incident.manage", "president"),
            ),
        ),
        "ops.home_history": D(
            (
                "sysadmin",
                "arc_reviewer",
                "committee_chair",
                "committee_member",
                "other_committee",
                "joint_a",
                "joint_b",
                "mixed_sole",
                "mixed_joint",
                "two_lots",
                "sole_no_login",
                "phone_only",
                "paper_owner",
                "paper_no_login",
                "autopay_owner",
                "credit_owner",
                "arrears_owner",
                "buyer",
                "former_owner",
                "tenant",
                "authorized",
                "view_only",
                "household_no_login",
                "unenrolled",
                "vendor",
                "anonymous",
            ),
            _OPS_ALL_WALKED,
            ("lot.view_all",),
        ),
        "ops.vendor_history": D(
            (
                "sysadmin",
                "arc_reviewer",
                "committee_chair",
                "committee_member",
                "other_committee",
                "sole_owner",
                "joint_a",
                "joint_b",
                "mixed_sole",
                "mixed_joint",
                "two_lots",
                "sole_no_login",
                "phone_only",
                "paper_owner",
                "paper_no_login",
                "autopay_owner",
                "credit_owner",
                "arrears_owner",
                "buyer",
                "former_owner",
                "tenant",
                "authorized",
                "view_only",
                "household_no_login",
                "unenrolled",
                "vendor",
                "anonymous",
            ),
            _OPS_ALL_WALKED,
            ("finance.view",),
        ),
        "dashboards.modes": D(
            (
                "manager",
                "auditor",
                "sysadmin",
                "committee_chair",
                "committee_member",
                "other_committee",
                "sole_owner",
                "joint_a",
                "joint_b",
                "mixed_sole",
                "mixed_joint",
                "two_lots",
                "sole_no_login",
                "phone_only",
                "paper_owner",
                "paper_no_login",
                "autopay_owner",
                "credit_owner",
                "arrears_owner",
                "buyer",
                "former_owner",
                "tenant",
                "authorized",
                "view_only",
                "household_no_login",
                "unenrolled",
                "vendor",
                "anonymous",
            ),
            _OPS_ALL_WALKED,
            (),
        ),
        "dashboards.homeowner_home": D(
            (
                "manager",
                "auditor",
                "sysadmin",
                "sole_no_login",
                "paper_no_login",
                "former_owner",
                "tenant",
                "household_no_login",
                "unenrolled",
                "vendor",
                "anonymous",
            ),
            _OPS_ALL_WALKED,
            (),
        ),
        "dashboards.activity": D(
            (
                "sysadmin",
                "committee_chair",
                "committee_member",
                "other_committee",
                "sole_owner",
                "joint_a",
                "joint_b",
                "mixed_sole",
                "mixed_joint",
                "two_lots",
                "sole_no_login",
                "phone_only",
                "paper_owner",
                "paper_no_login",
                "autopay_owner",
                "credit_owner",
                "arrears_owner",
                "buyer",
                "former_owner",
                "tenant",
                "authorized",
                "view_only",
                "household_no_login",
                "unenrolled",
                "vendor",
                "anonymous",
            ),
            _OPS_ALL_WALKED,
            ("lot.view_all", "finance.view", "request.manage", "arc.view_all"),
            equivalent=(
                (
                    "revoke:arc.view_all:president",
                    "the page opens on any of four permissions and the president keeps three; "
                    "the persona world has no submitted ARC request, so no ARC row to lose "
                    "(ARC rows are checked in core/tests/test_board_activity.py)",
                ),
            ),
        ),
        "dashboards.board_digest": D(
            (
                "committee_chair",
                "committee_member",
                "other_committee",
                "sole_owner",
                "joint_a",
                "joint_b",
                "mixed_sole",
                "mixed_joint",
                "two_lots",
                "sole_no_login",
                "phone_only",
                "paper_owner",
                "paper_no_login",
                "autopay_owner",
                "credit_owner",
                "arrears_owner",
                "buyer",
                "former_owner",
                "tenant",
                "authorized",
                "view_only",
                "household_no_login",
                "unenrolled",
                "vendor",
                "anonymous",
            ),
            _OPS_ALL_WALKED,
            (),
        ),
        "help.getting_started": D(
            (
                "manager",
                "auditor",
                "sole_no_login",
                "paper_no_login",
                "former_owner",
                "household_no_login",
                "unenrolled",
                "vendor",
                "anonymous",
            ),
            _OPS_ALL_WALKED,
            ("help.checklist",),
        ),
        "help.board_text": D(
            (
                "manager",
                "auditor",
                "sysadmin",
                "arc_reviewer",
                "committee_chair",
                "committee_member",
                "other_committee",
                "sole_owner",
                "joint_a",
                "joint_b",
                "mixed_sole",
                "mixed_joint",
                "two_lots",
                "sole_no_login",
                "phone_only",
                "paper_owner",
                "paper_no_login",
                "autopay_owner",
                "credit_owner",
                "arrears_owner",
                "buyer",
                "former_owner",
                "tenant",
                "authorized",
                "view_only",
                "household_no_login",
                "unenrolled",
                "vendor",
                "anonymous",
            ),
            _OPS_ALL_WALKED,
            ("help.edit",),
        ),
        "help.ask_board": D(
            (
                "sole_no_login",
                "paper_no_login",
                "household_no_login",
                "unenrolled",
                "vendor",
                "anonymous",
            ),
            _OPS_ALL_WALKED,
            ("request.submit",),
        ),
        "people.profile_home_address": D(
            (
                "manager",
                "auditor",
                "sysadmin",
                "sole_no_login",
                "paper_no_login",
                "former_owner",
                "tenant",
                "view_only",
                "household_no_login",
                "unenrolled",
                "vendor",
                "anonymous",
            ),
            _OPS_ALL_WALKED,
            (),
        ),
    }
)


# --- Governance area (B084, test_area_governance.py) ---------------------------------------
# --- DECISIONS (coordinator 2026-12-08) -----------------------------------------------------
_A_NO_LOGIN = ("sole_no_login", "paper_no_login", "household_no_login", "vendor", "anonymous")
_A_ALL_OTHERS_ACK = tuple(
    k
    for k in KEYS
    if k
    not in (
        "president",
        "treasurer",
        "secretary",
        "director",
        "manager",
        "arc_reviewer",
        "joint_a",
        "joint_b",
        "two_lots",
        "paper_owner",
    )
)
DECISIONS_A = {
    "arc.acknowledgements": Decision(
        # Allowed: board, manager, ARC reviewer (intake: affected homes, paper answers);
        # owners of an asked home (joint_a, joint_b, two_lots, paper_owner) answer.
        refused=_A_ALL_OTHERS_ACK,  # 403 auditor/applicant, 404 out of scope, sign-in/enroll
        na="",
        permissions=("arc.intake",),
        equivalent=(),
        # The default grant (committee_chair) is outside the request's scope, so 404 either
        # way; the auditor reads every request, so arc.intake is all that stands between.
        targets=(("grant", "arc.intake", "auditor"), ("revoke", "arc.intake", "president")),
    ),
    "arc.multiple_choices": Decision(
        # Allowed: every owner with a login files for their own home; staff who read every
        # request open it (board, manager, auditor, ARC reviewer) but never edit it.
        refused=tuple(k for k in KEYS if k not in OWNER_LOGINS),
        na="",
        permissions=("arc.submit", "arc.view_all"),
        equivalent=(),
    ),
    "arc.paper_inbox": Decision(
        # Allowed: board and ARC reviewer check scans (not recused, not their own email);
        # board, manager, ARC reviewer print blank applications; the applicant prints the form.
        refused=tuple(
            k
            for k in KEYS
            if k
            not in (
                "president",
                "treasurer",
                "secretary",
                "director",
                "arc_reviewer",
                "manager",
                "sole_owner",
            )
        ),
        na="",
        permissions=("arc.paper_confirm", "arc.intake"),
        equivalent=(),
        # The manager reads the request (the default grant, committee_chair, does not).
        targets=(
            ("grant", "arc.paper_confirm", "manager"),
            ("revoke", "arc.paper_confirm", "president"),
        ),
    ),
    "arc.two_votes": Decision(
        # Allowed: ARC reviewers vote (arc_reviewer; committee_chair when appointed to the
        # ARC); the board votes at a referral and on appeals; the owner resubmits and appeals.
        refused=tuple(
            k
            for k in KEYS
            if k
            not in (
                "arc_reviewer",
                "committee_chair",
                "president",
                "treasurer",
                "secretary",
                "director",
                "sole_owner",
            )
        ),
        na="",
        permissions=("arc.decide", "arc.appeal_decide", "arc.view_all"),
        equivalent=(),
        # Grants go to personas who read the request (the default, committee_member, is
        # outside it and gets 404 whatever it holds).
        targets=(
            ("grant", "arc.decide", "manager"),
            ("revoke", "arc.decide", "arc_reviewer"),
            ("grant", "arc.appeal_decide", "arc_reviewer"),
            ("revoke", "arc.appeal_decide", "president"),
        ),
    ),
}

# DECISIONS (for the coming matrix.py block) ---------------------------------------------------
_B_OWNERS_AND_HOUSEHOLD = tuple(
    k
    for k in SIGNED_IN
    if k not in (*_BOARD, "manager", "auditor", "sysadmin", "former_owner", "unenrolled")
)
_B_NO_LOGIN_NA = (
    "sole_no_login, paper_no_login, household_no_login and vendor have no login: no page of "
    "this function is reachable to them"
)
DECISIONS_B = {
    "board.agenda": Decision(
        refused=(
            *_B_OWNERS_AND_HOUSEHOLD,
            "auditor",
            "sysadmin",
            "former_owner",
            "manager",
            "unenrolled",
            "anonymous",
        ),
        na=_B_NO_LOGIN_NA + "; the manager is allowed to prepare (add items) and refused "
        "send and sign; owners with a home are allowed their own topic requests",
        permissions=(
            "agenda.view",
            "agenda.prepare",
            "agenda.send",
            "agenda.decide",
            "agenda.publish",
            "agenda.request_topic",
            "owner_comms.approve",
        ),
        equivalent=(
            (
                "grant:agenda.prepare:arc_reviewer",
                "the board agenda's pages open on agenda.view; every persona that has "
                "agenda.view (the board, the manager) already holds agenda.prepare, so no "
                "refused persona is stopped by agenda.prepare alone",
            ),
        ),
        # The board agenda's pages open on agenda.view (404 for everyone else), so a step's
        # own permission is what stands between only for the manager, who reads the pages.
        targets=(
            ("grant", "agenda.send", "manager"),
            ("revoke", "agenda.send", "president"),
            ("grant", "agenda.decide", "manager"),
            ("revoke", "agenda.decide", "secretary"),
            ("grant", "agenda.publish", "manager"),
            ("revoke", "agenda.publish", "president"),
            ("grant", "owner_comms.approve", "manager"),
            ("revoke", "owner_comms.approve", "secretary"),
        ),
    ),
    "board.guided_meeting": Decision(
        refused=(
            *_B_OWNERS_AND_HOUSEHOLD,
            "auditor",
            "sysadmin",
            "former_owner",
            "manager",
            "unenrolled",
            "anonymous",
        ),
        na=_B_NO_LOGIN_NA + "; the manager reads the live and screen-share pages; owners, "
        "household and the auditor watch (meeting.view)",
        permissions=("agenda.view", "agenda.decide", "meeting.check_in", "meeting.view"),
        equivalent=(),
        # The board pages open on agenda.view; checking in and voting also need a serving
        # seat, so those grants go to the manager, who reads the pages and is refused 403.
        targets=(
            ("grant", "agenda.decide", "manager"),
            ("grant", "meeting.check_in", "manager"),
            ("revoke", "agenda.decide", "president"),
            ("revoke", "meeting.check_in", "president"),
        ),
    ),
    "board.live_meeting_090": Decision(
        refused=(),
        na=_B_NO_LOGIN_NA + "; the other owners, household, the auditor, the sysadmin and the "
        "committees take the same check-in path as the two owners walked (meeting.arrive) and get "
        "the same 404 on the board pages as board.guided_meeting walks for every persona",
        permissions=(
            "agenda.decide",
            "minutes.adopt",
            "meeting.arrive",
            "meeting.action_items",
            "meeting.view",
        ),
        equivalent=(),
        # The chair's steps also need the chair's seat, so a grant to the manager is refused by
        # the chair check (403 becomes a refusal message): the manager's test sees it; an owner
        # without meeting.arrive cannot check in.
        targets=(
            ("grant", "agenda.decide", "manager"),
            ("revoke", "agenda.decide", "president"),
            ("revoke", "minutes.adopt", "treasurer"),
            ("revoke", "meeting.arrive", "sole_owner"),
            ("revoke", "meeting.action_items", "president"),
        ),
    ),
    "board.meeting_workspace": Decision(
        refused=(
            *_B_OWNERS_AND_HOUSEHOLD,
            "auditor",
            "sysadmin",
            "former_owner",
            "unenrolled",
            "anonymous",
            "household_no_login",
        ),
        na="vendor has no login and gets no notice; sole_no_login and paper_no_login are "
        "walked as paper-notice recipients, household_no_login as a non-recipient",
        permissions=(
            "meeting.manage",
            "meeting.view",
            "meeting.view_executive",
            "owner_comms.approve",
            "owner_comms.draft",
        ),
        equivalent=(
            (
                "grant:owner_comms.draft:arc_reviewer",
                "the meeting notice is drafted only from the workspace's notice step, which "
                "needs meeting.manage first; every persona refused meeting.manage is refused "
                "there (403) before drafting is asked, and every holder of meeting.manage "
                "already drafts",
            ),
        ),
        # Approving needs the notice's page (owner_comms.view): the manager reads it and is
        # refused only the approval, so the grant goes to the manager.
        targets=(
            ("grant", "owner_comms.approve", "manager"),
            ("revoke", "owner_comms.approve", "secretary"),
            # Owner 2026-12-08: the auditor never sees an executive session.
            ("grant", "meeting.view_executive", "auditor"),
        ),
    ),
    "governance.voting_page": Decision(
        refused=(
            *_B_OWNERS_AND_HOUSEHOLD,
            "auditor",
            "sysadmin",
            "former_owner",
            "manager",
            "unenrolled",
            "anonymous",
        ),
        na=_B_NO_LOGIN_NA + "; owners are allowed the Voting page and a proxy for their own "
        "home; the manager uploads minutes",
        permissions=(
            "vote.view",
            "vote.manage",
            "survey.manage",
            "vote.cast",
            "resolution.record",
            "meeting.manage",
        ),
        equivalent=(
            (
                "grant:meeting.manage:arc_reviewer",
                "uploading minutes (governance.services.upload_minutes) needs document.manage "
                "as well, which only the board and the manager hold; both also hold "
                "meeting.manage, so no refused persona is stopped by meeting.manage alone",
            ),
        ),
    ),
    "board.actions": Decision(
        refused=(
            *_B_OWNERS_AND_HOUSEHOLD,
            "auditor",
            "sysadmin",
            "former_owner",
            "unenrolled",
            "anonymous",
        ),
        na=_B_NO_LOGIN_NA + "; the manager sets a policy aside (renewals.record) but not a "
        "contract term (renewals.decide) and has no Decisions page (agenda.decide)",
        permissions=("renewals.record", "renewals.decide", "agenda.decide"),
        equivalent=(),
        # renewals.decide matters only with renewals.record (a contract term): the manager
        # holds record and is refused decide; the board member who snoozes a term loses it.
        targets=(
            ("grant", "renewals.decide", "manager"),
            ("revoke", "renewals.decide", "director"),
        ),
    ),
}

# --- DECISIONS for governance part C (B084) ------------------------------------------------
# Personas refused by each function (exact status and "nothing happened" in the scenarios);
# everyone in `who` not listed here is allowed some part of it (see HANDBACK decision table).
_C_NO_SESSION = ("sole_no_login", "paper_no_login", "household_no_login", "vendor", "anonymous")
_C_OFF_BOARD = tuple(k for k in LOGINS if k not in _BOARD and k != "unenrolled")
DECISIONS_C = {
    "esign.envelope": Decision(
        refused=(
            *(k for k in _C_OFF_BOARD if k not in ("committee_chair", "committee_member")),
            "unenrolled",
            *_C_NO_SESSION,
        ),
        na="",
        permissions=("esign.view", "esign.send", "esign.sign"),
        equivalent=(
            (
                "grant:esign.sign:arc_reviewer",
                "signing is bound to the slot's own login (esign.slot_for): a persona who was "
                "not asked has no slot, so the signing page stays 404 whatever the permission "
                "(asserted for every login by the someone-else's-slot scenario)",
            ),
        ),
    ),
    "esign.verify": Decision(
        refused=("unenrolled", *_C_NO_SESSION),
        na="",
        permissions=("esign.verify",),
        equivalent=(),
    ),
    "esign.seal": Decision(
        refused=tuple(k for k in LOGINS if k not in ("sysadmin", "unenrolled", *_BOARD)),
        na="unenrolled and the five personas without a session: the Keys pages are "
        "sign-in-only like every page walked as sent-away in the other functions",
        permissions=("system.manage_keys", "system.approve_keys"),
        equivalent=(),
        # The board member who approves the certificate in the scenarios.
        targets=(
            ("grant", "system.approve_keys", "arc_reviewer"),
            ("revoke", "system.approve_keys", "treasurer"),
        ),
    ),
    "esign.signing_capacity": Decision(
        refused=(
            *(
                k
                for k in _C_OFF_BOARD
                if k not in ("committee_chair", "committee_member", "arrears_owner")
            ),
            "unenrolled",
            *_C_NO_SESSION,
        ),
        na="",
        permissions=("resolution.record", "payment_plan.acknowledge", "esign.sign"),
        equivalent=(
            (
                "grant:payment_plan.acknowledge:manager",
                "ledger.payment_plans.may_acknowledge also requires an owner on the plan's "
                "deed today: the manager is refused either way and the scenario asserts no "
                "agreement is recorded",
            ),
            (
                "grant:esign.sign:arc_reviewer",
                "signing is bound to the slot's own login (esign.slot_for): no slot, no signature",
            ),
        ),
        # The owner who agrees to the plan in the scenarios.
        targets=(
            ("grant", "payment_plan.acknowledge", "manager"),
            ("revoke", "payment_plan.acknowledge", "arrears_owner"),
        ),
    ),
    "board.annual_letter_flow": Decision(
        refused=(*_C_OFF_BOARD, "unenrolled", *_C_NO_SESSION),
        na="",
        permissions=("letter.manage", "letter.approve", "letter.sign"),
        equivalent=(
            (
                "grant:letter.approve:arc_reviewer",
                "every letter page is gated by letter.manage first (403 before the decision "
                "runs), asserted with nothing recorded for every login off the board",
            ),
        ),
        # The board member who approves the letter in the scenarios.
        targets=(
            ("grant", "letter.approve", "arc_reviewer"),
            ("revoke", "letter.approve", "treasurer"),
        ),
    ),
    "setup.governing_docs": Decision(
        refused=(*_C_OFF_BOARD, "unenrolled", *_C_NO_SESSION),
        na="",
        permissions=("community.manage_rules",),
        equivalent=(),
    ),
}

# --- DECISIONS (matrix.py DECISIONS block) ------------------------------------------------------
_D_NO_LOGIN_NA = (
    "sole_no_login, paper_no_login, household_no_login and vendor have no login: every page "
    "sends them to sign-in exactly as anonymous, which is walked; unenrolled reaches only "
    "enrollment (auth.unenrolled_only_enrolls)."
)
DECISIONS_D = {
    "election.nominations": Decision(
        refused=(
            "manager",
            "auditor",
            "sysadmin",
            "former_owner",
            "tenant",
            "authorized",
            "view_only",
            "anonymous",
            # answering or reminding for someone else, moving the close (403):
            "arc_reviewer",
            "committee_chair",
            "two_lots",
            "joint_a",
            "paper_owner",
            "phone_only",
            "buyer",
        ),
        na=_D_NO_LOGIN_NA,
        permissions=("vote.cast", "vote.manage"),
        equivalent=(),
        # A board member nominates with vote.manage as well: revoking vote.cast is tested on a
        # plain owner, whose only way to nominate it is.
        targets=(("grant", "vote.cast", "manager"), ("revoke", "vote.cast", "sole_owner")),
    ),
    "vote.paper_notices": Decision(
        refused=(
            "manager",
            "auditor",
            "sysadmin",
            "arc_reviewer",
            "committee_chair",
            "two_lots",
            "joint_a",
            "paper_owner",
            "phone_only",
            "buyer",
            "former_owner",
            "tenant",
            "authorized",
            "view_only",
            "sole_owner",
        ),
        na=(
            "unenrolled, vendor and anonymous: no page of this function is open to them "
            "(login_required, walked for anonymous in election.nominations); the no-login owners "
            "are walked as letter recipients."
        ),
        permissions=("vote.manage", "mail.print"),
        equivalent=(),
    ),
    "resolution.reads": Decision(
        refused=("sysadmin", "former_owner", "anonymous"),
        na=_D_NO_LOGIN_NA,
        permissions=("resolution.view",),
        equivalent=(),
    ),
    "resolution.daily_summary": Decision(
        refused=("tenant", "manager", "auditor", "sysadmin", "former_owner", "unenrolled"),
        na=(
            "vendor and anonymous: not people in the register; the summary is a worker job, "
            "no page sends it."
        ),
        permissions=("resolution.view",),
        equivalent=(),
    ),
    "contact.staff_change": Decision(
        refused=(
            "manager",
            "auditor",
            "sysadmin",
            "arc_reviewer",
            "committee_chair",
            "committee_member",
            "other_committee",
            "joint_a",
            "joint_b",
            "mixed_sole",
            "mixed_joint",
            "two_lots",
            "phone_only",
            "paper_owner",
            "autopay_owner",
            "credit_owner",
            "arrears_owner",
            "buyer",
            "former_owner",
            "tenant",
            "authorized",
            "view_only",
            "anonymous",
        ),
        na=_D_NO_LOGIN_NA,
        permissions=("person.manage",),
        equivalent=(),
        # The manager reads people's records but may not change them: the persona a grant
        # really tests (others cannot see the record at all, 404 by scoping).
        targets=(("grant", "person.manage", "manager"), ("revoke", "person.manage", "president")),
    ),
    "transfer.sellers_notice": Decision(
        refused=(),
        na=(
            "Who may transfer a home (and every refusal) is transfer.sale "
            "(test_people_governance_more.py); this function checks only how the leaving "
            "owner's notice is sent."
        ),
        permissions=("ownership.manage",),
        equivalent=(),
    ),
    "reimbursement.claim": Decision(
        refused=(
            "manager",
            "auditor",
            "sysadmin",
            "arc_reviewer",
            "sole_owner",
            "joint_a",
            "joint_b",
            "mixed_sole",
            "mixed_joint",
            "two_lots",
            "phone_only",
            "paper_owner",
            "buyer",
            "autopay_owner",
            "credit_owner",
            "arrears_owner",
            "former_owner",
            "tenant",
            "authorized",
            "view_only",
            "anonymous",
        ),
        na=_D_NO_LOGIN_NA,
        permissions=(
            "reimbursement.submit",
            "reimbursement.approve",
            "reimbursement.pay",
            "reimbursement.view_all",
        ),
        equivalent=(
            (
                "grant:reimbursement.pay:auditor",
                "recording a payment also needs invoice.record_payment, which the auditor lacks "
                "(operations.services.record_payment): the second permission still refuses (403)",
            ),
        ),
        # Approving and paying need the claim in sight: the manager and auditor read every
        # claim but may not approve (both) or pay (auditor); the treasurer pays in the scenarios.
        targets=(
            ("grant", "reimbursement.approve", "manager"),
            ("revoke", "reimbursement.approve", "president"),
            ("grant", "reimbursement.pay", "auditor"),
            ("revoke", "reimbursement.pay", "treasurer"),
        ),
    ),
}
DECISIONS.update({**DECISIONS_A, **DECISIONS_B, **DECISIONS_C, **DECISIONS_D})
for _flow in (
    "flow.owner_request",
    "flow.resale",
    "flow.payoff",
    "flow.records_request",
    "flow.arc",
    "flow.account_change",
    "flow.vendor_onboarding",
    "flow.owner_comms",
    "flow.reimbursement",
    "flow.disbursement",
):
    # A flow is walked from its first actor; every other actor's hand-off is
    # checked inside it for every persona (flows.handed_to), not walked alone.
    DECISIONS[_flow] = D(
        (),
        "Each flow names its first actor; every persona's My items is checked at each "
        "hand-off inside the flow (regression/scenarios/flows.py)",
        (),
    )
DECISIONS["people.no_declarant"] = D(
    (),
    _NOT_WALKED,
    ("role.arc_reviewer.manage", "seat.manage", "person.manage"),
)
DECISIONS["routing.who_must_act"] = D(
    (),
    "",
    (
        "resale.manage",
        "records_request.manage",
        "request.manage",
        "arc.intake",
        "account.approve_change",
        "reservation.manage",
        "agenda.decide",
        "invite.send",
        "vendor.onboarding_approve",
        "reimbursement.approve",
    ),
)

DECISIONS.update(
    {
        "names.own_only": Decision(
            refused=("mixed_sole", "authorized", "view_only", "tenant", "president", "manager"),
            na=_NOT_WALKED,
            permissions=("account.request_change", "account.approve_change"),
            targets=(
                ("revoke", "account.request_change", "sole_owner"),
                ("grant", "account.request_change", "authorized"),
                ("revoke", "account.approve_change", "secretary"),
                ("grant", "account.approve_change", "manager"),
            ),
            equivalent=(
                (
                    "grant:account.request_change:authorized",
                    "request_own_name_change also requires an owner on the deed today; the "
                    "household member's refusal is asserted either way",
                ),
            ),
        ),
        "account_change.transfer_request": Decision(
            refused=(
                "authorized",
                "view_only",
                "tenant",
                "former_owner",
                "manager",
                "secretary",
                "director",
            ),
            na=_NOT_WALKED,
            permissions=("account.request_change", "ownership.manage"),
            targets=(
                ("revoke", "account.request_change", "sole_owner"),
                ("grant", "account.request_change", "authorized"),
                ("revoke", "ownership.manage", "president"),
            ),
            equivalent=(
                (
                    "grant:account.request_change:authorized",
                    "request_account_change also requires an owner on the deed of that account; "
                    "the household member's refusal is asserted either way",
                ),
            ),
        ),
        "profile.cards": Decision(
            refused=(),
            na=_NOT_WALKED + "; every login sees the same cards (a sample of each group)",
        ),
        "statements.no_consent_by_mail": Decision(
            refused=(),
            na=(
                "Not on a deed or account (staff, tenants, the vendor and the visitor get no "
                "statement); other owners follow the same rule as these choices"
            ),
        ),
        "my_account.upcoming_and_special": Decision(
            refused=("tenant", "former_owner"),
            na=_NOT_WALKED,
            permissions=("ledger.view_own",),
            targets=(("revoke", "ledger.view_own", "sole_owner"),),
        ),
    }
)

_B087_NA = "Not a party to this function; their permissions are checked by access.permission_rules"
DECISIONS.update(
    {
        "arc.neighbor_import": D(
            (
                "manager",
                "sysadmin",
                "auditor",
                "arc_reviewer",
                "committee_chair",
                "sole_owner",
                "tenant",
                "anonymous",
            ),
            _B087_NA,
            ("arc.configure",),
            targets=(
                ("grant", "arc.configure", "manager"),
                ("revoke", "arc.configure", "president"),
            ),
        ),
        "server.make_production": D(
            ("president", "treasurer", "manager", "auditor", "sole_owner", "anonymous"),
            _B087_NA,
            ("system.run_task",),
            targets=(
                ("grant", "system.run_task", "president"),
                ("revoke", "system.run_task", "sysadmin"),
            ),
        ),
        "mail_hold.held_review": D(
            ("manager", "sysadmin", "auditor", "sole_owner"),
            _B087_NA,
            ("mail_hold.open",),
            equivalent=(
                (
                    "grant:mail_hold.open:manager",
                    "the review page also requires a board seat (comms/mailhold_views."
                    "_board_member, D173: only a board member opens mail): the permission "
                    "alone still refuses (403)",
                ),
            ),
            targets=(
                ("grant", "mail_hold.open", "manager"),
                ("revoke", "mail_hold.open", "president"),
            ),
        ),
        "board.sole_member": D(
            ("manager", "sysadmin", "auditor", "sole_owner"),
            _B087_NA,
            ("sole_board.view", "sole_board.acknowledge"),
            targets=(
                ("grant", "sole_board.view", "sole_owner"),
                ("revoke", "sole_board.acknowledge", "treasurer"),
            ),
        ),
        "invite.welcome_letter": D(
            ("manager", "sysadmin", "auditor", "sole_owner", "tenant"),
            "Recipients walked: an owner and a household member without a login (and a "
            "person with no home, built in the scenario); everyone else: people.invitations",
            ("invite.send",),
            targets=(
                ("grant", "invite.send", "manager"),
                ("revoke", "invite.send", "president"),
            ),
        ),
        "signin.phone_codes": D(
            (*_BOARD, "manager", "auditor", "sysadmin", "arc_reviewer"),
            "phone_only already has codes by phone (signin.stronger); the no-login personas "
            "and the vendor have no login; unenrolled signs up (auth.unenrolled_only_enrolls); "
            "the rest of the owners are walked by representatives of each shape",
        ),
        "appearance.own_scheme": D(
            ("unenrolled", "anonymous"),
            _NO_LOGIN,
        ),
        "appearance.site_scheme": D(
            (
                *_BOARD,
                "manager",
                "auditor",
                "arc_reviewer",
                "sole_owner",
                "tenant",
                "anonymous",
            ),
            _B087_NA,
            ("site_scheme.manage",),
            targets=(
                ("grant", "site_scheme.manage", "president"),
                ("revoke", "site_scheme.manage", "sysadmin"),
            ),
        ),
    }
)
# 0.90.0 (D198)
DECISIONS["board.insurance_fields_091"] = D(
    ("auditor", "sole_owner", "anonymous"),
    "The other owners, household and tenants get the same refusal on the board side as "
    "sole_owner (renewals.view is staff only); committees, the ARC reviewer and the sysadmin "
    "hold no renewals permission (access.permission_rules); no login of their own "
    "(sole_no_login, paper_no_login, household_no_login, vendor, unenrolled)",
    ("renewals.view", "renewals.record", "renewals.decide"),
)
DECISIONS["server.release_preview"] = D(
    ("president", "treasurer", "manager", "auditor", "sole_owner", "anonymous"),
    _B087_NA,
    ("system.run_task",),
    targets=(
        ("grant", "system.run_task", "president"),
        ("revoke", "system.run_task", "sysadmin"),
    ),
)


# 0.91.0 (D203)
DECISIONS["board.bulk_actions"] = D(
    ("auditor", "arc_reviewer", "sole_owner", "anonymous"),
    _B087_NA,
    ("collections.manage", "inbox.claim"),
    targets=(
        ("grant", "collections.manage", "sole_owner"),
        ("revoke", "collections.manage", "president"),
    ),
)


DECISIONS["community.lot_map"] = D(
    ("former_owner", "sysadmin", "anonymous"), _B087_NA, ("directory.view",)
)
DECISIONS["community.lot_map_streets"] = D(
    ("manager", "sysadmin", "sole_owner"), _B087_NA, ("lot_map.manage",)
)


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


# 0.91.0 (D202): the yearly summary.
DECISIONS.update(
    {
        "ledger.yearly_summary": Decision(
            refused=("sole_owner", "tenant"),
            na=_NOT_WALKED,
            permissions=("ledger.view_own", "finance.view"),
            targets=(
                ("revoke", "ledger.view_own", "buyer"),
                ("grant", "finance.view", "sole_owner"),
                ("revoke", "finance.view", "auditor"),
            ),
            equivalent=(
                (
                    "grant:ledger.view_own:tenant",
                    "the owner pages also need the home among the reader's own (account lots "
                    "or former periods, yearly_summary_views._owner_lot): still refused (404)",
                ),
                (
                    "grant:ledger.view_own:sole_owner",
                    "they hold it already; the sold home is not theirs: 404 either way",
                ),
            ),
        ),
    }
)


# 0.94.0: the base operational calendar.
DECISIONS["board.base_calendar"] = D(
    ("manager", "auditor", "sole_owner", "anonymous"),
    "The other owners, household and tenants get the same 404 as sole_owner (meeting.manage "
    "is board and manager only); committees, the ARC reviewer and the sysadmin hold no "
    "meeting.manage (access.permission_rules); no login of their own (sole_no_login, "
    "paper_no_login, household_no_login, vendor, unenrolled)",
    ("calendar.plan", "meeting.manage"),
    targets=(
        ("grant", "calendar.plan", "manager"),
        ("revoke", "calendar.plan", "president"),
    ),
)


# D-INSPECT: inspections and upkeep.
DECISIONS["ops.inspections"] = D(
    ("auditor", "other_committee", "sole_owner", "anonymous"),
    "The other owners, household and tenants get the same refusal as sole_owner "
    "(inspection.view is board, manager, auditor and committee members; a committee member "
    "reaches only plans of a facilities committee they sit on); the committee chair is the "
    "same committee as committee_member; the ARC reviewer and the sysadmin hold no "
    "inspection permission (access.permission_rules); no login of their own (sole_no_login, "
    "paper_no_login, household_no_login, vendor, unenrolled)",
    ("inspection.record", "inspection.view"),
)


DECISIONS["settings.citations_0103"] = D(
    ("manager", "auditor", "sole_owner", "anonymous"),
    "The other owners, household and tenants get the same refusal as sole_owner "
    "(community.manage_rules, budget.adopt and register.sign are board only, statements.view "
    "and finance.view board and staff); committees, the ARC reviewer and the sysadmin hold "
    "none of them (access.permission_rules); no login of their own (sole_no_login, "
    "paper_no_login, household_no_login, vendor, unenrolled)",
    ("community.manage_rules", "budget.adopt", "register.sign"),
)

DECISIONS["security.setup_reopen"] = D(
    ("manager", "auditor", "sysadmin", "sole_owner"),
    _NOT_WALKED,
    ("setup_mode.reopen", "delayed.cancel", "vote.manage"),
)

DECISIONS["books.close_history"] = D(
    ("manager", "auditor", "sysadmin", "sole_owner"),
    _NOT_WALKED,
    ("books.close",),
)

# 0.95.0: the Act 115 of 2022 meeting rules.
DECISIONS["governance.meeting_statute"] = D(
    ("manager", "auditor", "sole_owner", "anonymous"),
    "The other owners, household and tenants get the same 404 as sole_owner (meeting.manage "
    "is board and manager only, vote.manage board only); committees, the ARC reviewer and the "
    "sysadmin hold neither (access.permission_rules); no login of their own (sole_no_login, "
    "paper_no_login, household_no_login, vendor, unenrolled)",
    ("meeting.manage", "vote.manage"),
    targets=(
        ("grant", "vote.manage", "manager"),
        ("revoke", "meeting.manage", "president"),
    ),
)

# D-AMEND (owner 2026-12-18): only the board drafts amendment ballots
# (regression/scenarios/test_amendment_ballots.py).
DECISIONS["governance.amendment_ballots"] = D(
    ("manager", "auditor", "sole_owner", "former_owner", "anonymous"),
    "The other owners, household members and tenants get the same 403 as sole_owner (vote.manage "
    "is board only); committees, the ARC reviewer and the sysadmin hold no vote.manage "
    "(access.permission_rules); no login of their own (sole_no_login, paper_no_login, "
    "household_no_login, vendor, unenrolled) is sent to sign in like anonymous",
    ("vote.manage",),
    targets=(("grant", "vote.manage", "manager"),),
)


# D-ASSISTANT (owner 2026-12-17): the help assistant.
DECISIONS["help.assistant"] = D(
    (
        "manager",
        "auditor",
        "sysadmin",
        "arc_reviewer",
        "sole_owner",
        "tenant",
        "view_only",
        "former_owner",
        "anonymous",
    ),
    "Every other owner, household member and committee member holds the same assistant.ask "
    "as sole_owner (residents); no login of their own (sole_no_login, paper_no_login, "
    "household_no_login, vendor, unenrolled) is sent to sign in like anonymous",
    ("assistant.ask", "assistant.review"),
)


# D-COMMUNITY-GUIDE (owner 2026-12-18): everyone with community pages reads the guide; only the
# board edits it (regression/scenarios/test_community_guide.py).
DECISIONS["help.community_guide"] = D(
    (
        "manager",
        "auditor",
        "sysadmin",
        "arc_reviewer",
        "sole_owner",
        "tenant",
        "view_only",
        "former_owner",
        "anonymous",
    ),
    "Every other owner, household member and committee member holds the same "
    "community_guide.view as sole_owner (residents) and no community_guide.edit; no login of "
    "their own (sole_no_login, paper_no_login, household_no_login, vendor, unenrolled) is sent "
    "to sign in like anonymous",
    ("community_guide.view", "community_guide.edit"),
)

# D-GUIDES (owner 2026-12-12): illustrated guides in Help, by role.
DECISIONS["help.guides"] = D(
    (
        "manager",
        "auditor",
        "sysadmin",
        "arc_reviewer",
        "sole_owner",
        "tenant",
        "view_only",
        "former_owner",
        "anonymous",
    ),
    "Every other owner, household member and committee member holds the same guide.owners "
    "as sole_owner (residents); no login of their own (sole_no_login, paper_no_login, "
    "household_no_login, vendor, unenrolled) is sent to sign in like anonymous",
    (
        "guide.owners",
        "guide.board",
        "guide.manager",
        "guide.arc",
        "guide.auditor",
        "guide.sysadmin",
    ),
)


# D-OWNER-SETUP (owner 2026-12-19): owners on a deed use the wizard; everyone else is refused.
DECISIONS["owners.setup_wizard"] = D(
    ("manager", "auditor", "sysadmin", "tenant", "view_only", "former_owner", "anonymous"),
    "Every other owner login (board, committee, joint and mixed owners, two homes, the paper "
    "owner) holds the same owner_setup.use as sole_owner and joint_a; no login of their own "
    "(sole_no_login, paper_no_login, household_no_login, vendor) or no second factor yet "
    "(unenrolled) opens no page; anonymous is sent to sign in",
    ("owner_setup.use",),
)
DECISIONS["owners.coowner_invite"] = D(
    ("manager", "auditor", "sysadmin", "tenant", "view_only", "former_owner", "anonymous"),
    "Every other owner login holds the same coowner.invite as sole_owner and joint_a; no "
    "login of their own (sole_no_login, paper_no_login, household_no_login, vendor) or no "
    "second factor yet (unenrolled) reaches no page; anonymous is sent to sign in",
    ("coowner.invite",),
)
DECISIONS["owners.passwordless_signup"] = D(
    ("anonymous",),
    "Only a person without a login, holding a valid invitation, accepts one (sole_no_login "
    "stands for paper_no_login and household_no_login); every login already has its own "
    "sign-in and is never offered an invitation",
    (),
)
# D-VOLUNTEER (owner 2026-12-18): volunteering.
DECISIONS["volunteer.take_turn"] = D(
    ("manager", "auditor", "sysadmin", "view_only", "former_owner", "anonymous"),
    "Every other owner and committee member holds the same volunteer.take_part as "
    "sole_owner; no login of their own (sole_no_login, paper_no_login, household_no_login, "
    "vendor, unenrolled) is sent to sign in like anonymous (volunteering needs a login)",
    ("volunteer.take_part",),
)
DECISIONS["volunteer.run"] = D(
    ("manager", "auditor", "other_committee", "sole_owner", "anonymous"),
    "Every other owner, household member and the sysadmin hold no volunteer.run (refused like "
    "sole_owner or with no community pages); no login of their own is sent to sign in like "
    "anonymous",
    ("volunteer.run", "volunteer.view_all"),
    equivalent=(
        (
            "grant:volunteer.run:sole_owner",
            "Assigning also needs membership of the activity's committee (volunteering.runs) or a board seat, and the runner pages need volunteer.view_all: the owner is refused either way, and the sole_owner scenario asserts it (catch-up #309)",
        ),
    ),
)
DECISIONS["volunteer.shift_and_call"] = D(
    ("manager", "auditor", "sysadmin", "view_only", "former_owner", "anonymous"),
    "Same permission and people as volunteer.take_turn",
    ("volunteer.take_part",),
)
DECISIONS["volunteer.run_kinds"] = D(
    ("manager", "auditor", "other_committee", "sole_owner", "anonymous"),
    "Same permission and people as volunteer.run",
    ("volunteer.run", "volunteer.view_all"),
    equivalent=(
        (
            "grant:volunteer.run:sole_owner",
            "As for volunteer.run: assigning also needs the activity's committee or a board seat, and the runner pages need volunteer.view_all, so the owner is refused either way (catch-up #548)",
        ),
    ),
)
# D-CONNECTOR (owner 2026-12-21): the Claude connector, board seat holders only.
DECISIONS["board.claude_connector"] = D(
    ("manager", "auditor", "sysadmin", "sole_owner", "tenant", "former_owner", "anonymous"),
    _NOT_WALKED,
    ("connector.use",),
)
# D-HELPER-INSIGHTS (owner 2026-12-18): Helper insights, the sysadmin's only.
DECISIONS["sysadmin.helper_insights"] = D(
    ("president", "manager", "auditor", "sole_owner", "phone_only", "anonymous"),
    _NOT_WALKED,
    ("system.helper_insights",),
)
# D-SERVICE-COSTS (owner 2026-12-22): Outside service costs, the board's and the sysadmin's.
DECISIONS["sysadmin.service_costs"] = D(
    ("manager", "auditor", "sole_owner", "phone_only", "anonymous"),
    _NOT_WALKED,
    ("system.service_costs", "invoice.from_service"),
)
# D-SIGNIN-EASY (owner 2026-12-21): Sign-in insights and removing passwords, sysadmins only.
DECISIONS["sysadmin.signin_insights"] = D(
    ("president", "manager", "auditor", "sole_owner", "phone_only", "anonymous"),
    _NOT_WALKED,
    ("system.signin_insights", "system.password_purge"),
)
# D-AUTOMATIONS (owner 2026-12-24): what the portal does by itself, the board's only.
DECISIONS["board.automations"] = D(
    ("sysadmin", "manager", "auditor", "sole_owner", "phone_only", "anonymous"),
    _NOT_WALKED,
    ("community.manage_rules", "automation.stop"),
)
# D-USE-CHARGES (owner 2026-12-24): accepting what a vendor's bank charge came to.
DECISIONS["board.use_charges"] = D(
    ("sysadmin", "manager", "auditor", "sole_owner", "phone_only", "anonymous"),
    _NOT_WALKED,
    ("invoice.approve", "invoice.record_payment", "bank_feed.match"),
)
# D-COLLECT-AUTO (owner 2026-12-24): holding a home, on its account's page.
DECISIONS["board.collections_auto"] = D(
    ("sole_owner", "phone_only", "anonymous"),
    _NOT_WALKED,
    ("collections.manage",),
)
# D-STATEMENT-AUTO, D-VENDOR-CHASE (owner 2026-12-24): on pages the board and the manager open.
DECISIONS["board.automatic_work"] = D(
    ("sole_owner", "phone_only", "anonymous"),
    _NOT_WALKED,
    ("community.manage_rules",),
)
# D-MEETING-PREP and on (owner 2026-12-24): the board's switches, on the page Automations.
DECISIONS["board.routine_work"] = D(
    ("manager", "sole_owner", "phone_only", "anonymous"),
    _NOT_WALKED,
    ("community.manage_rules",),
)
# D-SETUP-FUNNEL and D-COMPARE (owner 2026-12-22): the board's, and the board's or a sysadmin's.
DECISIONS["board.owner_setup_totals"] = D(
    ("sysadmin", "manager", "auditor", "sole_owner", "phone_only", "anonymous"),
    _NOT_WALKED,
    ("analytics.view",),
)
DECISIONS["board.compare_portals"] = D(
    ("manager", "auditor", "sole_owner", "phone_only", "anonymous"),
    _NOT_WALKED,
    ("config.export",),
)
