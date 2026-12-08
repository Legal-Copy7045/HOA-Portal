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
        ("arc_affected_acknowledgements_062.yaml",),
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
        "0.56.0: two matching votes decide; too few reviewers -> board meeting; send back; appeals",
        ("arc_two_votes_056.yaml",),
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
    #     email, paper; pre-launch mail hold: off, on (production stage).
    #   governance.voting_page: features votes, elections, surveys: on, off each; feature
    #     consents: on, off; rule vote.quorum_percent citation: real, demo placeholder.
    #   board.actions: feature renewals: on, off.
    F(
        "board.agenda",
        "Board meetings",
        "Board agenda: written consent, own-home abstention, manager prepares only, private "
        "items, publishing, owners' topics",
        ("board_agenda.yaml",),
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
        "board.meeting_workspace",
        "Board meetings",
        "Meeting workspace: five steps, notice drafted and approved by another board member, "
        "owners' public page",
        ("meeting_workspace_069.yaml",),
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
        "404, no session to sign-in",
        ("esign.yaml",),
        # variants: esign switch on/off (every page 404 when off)
        ALL,
    ),
    F(
        "esign.verify",
        "Governance",
        "Verify a signed document: every signed-in persona checks a copy (nothing stored); the "
        "signers are shown to the board only; a changed copy is not genuine",
        ("esign.yaml",),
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
        ("governing_docs_048.yaml",),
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
        "(D66), approvals by the security level or the board's rule, scoped to the claimant",
        ("claims_044.yaml",),
        tuple(
            k
            for k in ALL
            if k
            not in ("sole_no_login", "paper_no_login", "household_no_login", "unenrolled", "vendor")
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
    # --- governance area part A (B084, fork a) ---
    "arc.acknowledgements": ("arc/signoffs.py", "arc/signoff_views.py"),
    "arc.multiple_choices": ("arc/choices.py", "arc/views.py"),
    "arc.paper_inbox": ("arc/paper.py", "arc/paper_views.py"),
    "arc.two_votes": ("arc/services.py", "arc/views.py"),
    # --- end part A ---
    # --- governance area part B (B084, fork b) ---
    "board.agenda": ("governance/agenda.py", "governance/govcal.py", "core/batch_decisions.py"),
    "board.guided_meeting": ("governance/live_meeting.py", "governance/live_views.py"),
    "board.meeting_workspace": ("governance/services.py", "comms/owner_comms.py"),
    "governance.voting_page": ("governance/voting_views.py", "governance/views.py"),
    "board.actions": ("documents/renewals.py", "core/decisions.py"),
    # --- end part B ---
    # --- governance area part C (B084, fork c) ---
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
    # --- governance area part A (B084, fork a) ---
    "arc.acknowledgements": {
        "rule:arc.signoff_auto_confirm": (
            "acknowledgments read from scanned forms by Gemini (needs the AI key): no persona "
            "step differs; arc/tests/test_signoff_reading covers it"
        ),
    },
    "arc.two_votes": {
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
    },
    # --- end part A ---
    # --- governance area part B (B084, fork b) ---
    "board.agenda": {
        "rule:board.executive_session_topics": "the private topics offered on the item form; "
        "the private-item scenarios use a topic in the default list",
        "feature:reserves": "the calendar's reserve-plan topic and the reserve plan's own "
        "switch: on as the scene of the reserve-plan scenario",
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
}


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
