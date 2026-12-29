"""The single authorization policy (CLAUDE.md "Authorization", decision D4).

Every permission check in the portal goes through ``can()`` / ``require()``.
Who holds which role is computed from dated records at the moment of the
check - never cached on the login - so ending an ownership, seat or role
takes effect on the very next request.

Role groups:

* ``owner``        - an active Ownership (access limited to those lots)
* ``board``        - an active BoardSeat
* ``arc_reviewer``, ``auditor``, ``sysadmin`` - active RoleAssignments

Offices (president, ...) grant nothing extra by default: every board member
can perform every board action. The board may narrow one of its own actions
to certain offices (Board permissions, D170, ``core.board_matrix``),
applied in ``can`` / ``require`` with a fallback so nothing is stranded.
"""

from __future__ import annotations

import contextlib
import contextvars
import datetime
from dataclasses import dataclass, field

from django.core.exceptions import PermissionDenied
from django.utils import timezone

OWNER = "owner"
BOARD = "board"
ARC_REVIEWER = "arc_reviewer"
AUDITOR = "auditor"
SYSADMIN = "sysadmin"
MANAGER = "manager"  # management-company staff: data entry, never approvals or votes
# People on an account who are not on the deed (Milestone 3 accounts).
AUTHORIZED = "authorized_contact"  # sees the account, raises requests
VIEW_ONLY = "view_only_contact"  # sees the account and notices, cannot act
TENANT = "tenant"  # community documents and news, their own requests
FORMER_OWNER = "former_owner"  # read-only: their own records from their time
COMMITTEE_MEMBER = "committee_member"  # sees and works in their own committees' spaces
ACCOUNT_VIEWERS = frozenset({OWNER, AUTHORIZED, VIEW_ONLY})
RESIDENTS = ACCOUNT_VIEWERS | {TENANT}
# Groups whose actions concern only their own lot or records.
SELF_SERVICE = RESIDENTS | {FORMER_OWNER}

MEMBERS = frozenset({OWNER, BOARD, ARC_REVIEWER, AUDITOR, MANAGER})
# Community pages (news, calendar, documents, meetings, policies).
COMMUNITY = MEMBERS | RESIDENTS

# action -> role groups allowed to perform it. Keep this the only such table.
PERMISSIONS: dict[str, frozenset[str]] = {
    # Reading
    "lot.view_own": ACCOUNT_VIEWERS,
    "lot.view_all": frozenset({BOARD, AUDITOR, MANAGER}),
    # Preview as owner: see the portal as one lot's owner sees it (read-only).
    "portal.preview_as_owner": frozenset({BOARD, MANAGER}),
    # Demo mode (D97, POC only): view the portal as a demo test persona.
    "demo.switch": frozenset({BOARD, SYSADMIN}),
    # Sign-in page picture (no owner data): board, or a sysadmin for operations.
    "branding.manage": frozenset({BOARD, SYSADMIN}),
    # Microsoft Clarity on the site (owner 2026-12-05: "it doesn't need all the
    # sign-offs"): one board member or the sysadmin, like Branding.
    "clarity.manage": frozenset({BOARD, SYSADMIN}),
    # D182: this site's default color scheme (a sysadmin of that site). Not an
    # elevated action, so not on the Approval rules page.
    "site_scheme.manage": frozenset({SYSADMIN}),
    # Site use (built-in analytics, owner 2026-12-05): counts only, board only.
    "analytics.view": frozenset({BOARD}),
    "audit.view_sysadmin_activity": frozenset({BOARD, AUDITOR}),
    # 0.109.0 (D-ACTIVITY): everything the portal did, background tasks too.
    "audit.view_activity": frozenset({BOARD, AUDITOR}),
    # 0.109.0 (D-SENDS): every email and letter sent, with the service's reference.
    "comms.view_deliveries": frozenset({BOARD, MANAGER, AUDITOR}),
    "system.view_status": frozenset({SYSADMIN}),
    # Helper insights (D-HELPER-INSIGHTS, owner 2026-12-18): inside System administration.
    "system.helper_insights": frozenset({SYSADMIN}),
    # D-SERVICE-COSTS (owner 2026-12-22): what the outside services cost, and the
    # prices typed in there. Figures only: never the books.
    "system.service_costs": frozenset({BOARD, SYSADMIN}),
    # D-SIGNIN-EASY (owner 2026-12-21): failed sign-ins (counts) and passwords.
    "system.signin_insights": frozenset({SYSADMIN}),
    "system.password_purge": frozenset({SYSADMIN}),
    # Claude connections (D-CONNECTOR): who has Claude connected, and ending one.
    "system.connector_review": frozenset({SYSADMIN}),
    # The email usage counter's daily and monthly limits (0.87.0): a board
    # member or a sysadmin, audited; not an elevated action.
    "email.usage_limits": frozenset({BOARD, SYSADMIN}),
    # Community register and definition
    "person.manage": frozenset({BOARD}),
    # Merge a duplicate person record into another, and undo it (D-MERGE).
    "person.merge": frozenset({BOARD}),
    # Suspend and remove a login (D-SUSPEND, owner 2026-12-03,
    # accounts/suspension.py): the board and the sysadmin suspend (the
    # sysadmin only board and staff logins); a second board member confirms
    # an emergency suspension; the board lifts, proposes and approves a
    # removal. The manager never decides.
    "login.suspend": frozenset({BOARD, SYSADMIN}),
    "login.suspend_confirm": frozenset({BOARD}),
    "login.lift": frozenset({BOARD}),
    "login.remove_propose": frozenset({BOARD}),
    "login.remove_approve": frozenset({BOARD}),
    "login.suspensions_view": frozenset({BOARD, SYSADMIN}),
    "ownership.manage": frozenset({BOARD}),
    "seat.manage": frozenset({BOARD}),
    "office.manage": frozenset({BOARD}),
    "role.arc_reviewer.manage": frozenset({BOARD}),
    "role.auditor.manage": frozenset({BOARD}),
    "role.manager.manage": frozenset({BOARD}),
    "community.manage_rules": frozenset({BOARD}),
    "automation.stop": frozenset({BOARD}),  # never narrowed (core.board_matrix.LOCKED)
    # Within the board's maximum; starts with the President and the Treasurer
    # (core.board_matrix.DEFAULTS, D-AUTOMATIONS).
    "automation.set_tolerances": frozenset({BOARD}),
    "directory.view": frozenset({OWNER, BOARD, MANAGER}),
    # The lot map's street names (owner 2026-12-10): one board member, audited;
    # not an elevated action.
    "lot_map.manage": frozenset({BOARD}),
    # Sysadmin: two different board members to grant, one to revoke (D4)
    "role.sysadmin.nominate": frozenset({BOARD}),
    "role.sysadmin.approve": frozenset({BOARD}),
    "role.sysadmin.revoke": frozenset({BOARD}),
    # Accounts
    # Creating an invitation decides whose mailbox controls a person: board only.
    # Sysadmins may re-send or revoke existing ones (review finding A1).
    "invite.send": frozenset({BOARD}),
    "invite.resend": frozenset({BOARD, SYSADMIN}),
    "invite.revoke": frozenset({BOARD, SYSADMIN}),
    "mfa_reset.start": frozenset({BOARD}),
    "mfa_reset.approve": frozenset({BOARD}),
    # BUG-001 (owner 2026-12-01): a second board member confirms a passkey or
    # app added from a phone-code session before it lifts the elevation guard.
    "new_method.confirm": frozenset({BOARD}),
    # Self-service account recovery (D58): any board member may cancel one
    # that looks wrong; the person cancels their own from a signed-in page.
    "account_recovery.cancel": frozenset({BOARD}),
    # D104: shorten a waiting recovery: one board member proposes (after an
    # identity check), a different one approves. Never the manager or a sysadmin.
    "account_recovery.shorten_propose": frozenset({BOARD}),
    "account_recovery.shorten_approve": frozenset({BOARD}),
    # Communications
    "announcement.view": COMMUNITY,
    "announcement.publish": frozenset({BOARD, MANAGER}),
    "faq.manage": frozenset({BOARD, MANAGER}),
    "calendar.view": COMMUNITY,
    "calendar.manage": frozenset({BOARD, MANAGER}),
    "task.manage": frozenset({BOARD, MANAGER}),
    # Documents
    "document.view_owner": COMMUNITY,
    "document.view_board": frozenset({BOARD, AUDITOR, MANAGER}),
    "document.manage": frozenset({BOARD, MANAGER}),
    # D-ADD-DOC (owner 2026-12-22): upload any file and be shown where it
    # belongs; each form it opens still asks for its own permission.
    "document.add": frozenset({BOARD, MANAGER}),
    # D194 (reviewer Q3, 2026-12-10): "Goes with the home" is a board decision;
    # the manager sees the state read-only.
    "document.goes_with_home": frozenset({BOARD}),
    # Governance
    "meeting.view": COMMUNITY,
    "meeting.manage": frozenset({BOARD, MANAGER}),
    # 0.94.0: confirming the year's base operational calendar (its meetings
    # and publication deadlines) is the board's decision; the manager reads
    # the proposed plan (meeting.manage) and never confirms it.
    "calendar.plan": frozenset({BOARD}),
    # Executive sessions (their pages, minutes and packets): the board and the
    # manager; never the auditor (owner 2026-12-08), whom the board shares a
    # specific document with if an audit needs it.
    "meeting.view_executive": frozenset({BOARD, MANAGER}),
    "resolution.view": COMMUNITY,
    "resolution.record": frozenset({BOARD}),
    "records_request.submit": frozenset({OWNER}),
    "records_request.manage": frozenset({BOARD, MANAGER}),
    "vote.view": MEMBERS | {AUTHORIZED, VIEW_ONLY},
    "vote.cast": frozenset({OWNER}),
    "vote.manage": frozenset({BOARD}),
    # Live turnout and who has voted (never choices) while voting is open (D61).
    "vote.turnout": frozenset({BOARD, MANAGER}),
    # Architectural review
    "arc.submit": frozenset({OWNER}),
    "arc.view_all": frozenset({BOARD, ARC_REVIEWER, MANAGER, AUDITOR}),
    "arc.intake": frozenset({BOARD, ARC_REVIEWER, MANAGER}),
    "arc.decide": frozenset({ARC_REVIEWER}),
    "arc.appeal_decide": frozenset({BOARD}),
    "arc.configure": frozenset({BOARD}),
    # 0.71.0: confirming what an emailed paper form shows before it counts
    # (an acknowledgement is a governance record); never the manager.
    "arc.paper_confirm": frozenset({BOARD, ARC_REVIEWER}),
    # Owner 2026-12-12: whoever decides ARC requests may also mail the
    # decision letter through the print-and-mail service, ARC letters only.
    # A reviewer never opens Paper mail or sees the address: the letter goes
    # straight to the service (comms.document_send, ``granted_for``).
    "arc.letter_mail": frozenset({BOARD, ARC_REVIEWER, MANAGER}),
    # Compliance
    "violation.view_all": frozenset({BOARD, MANAGER, AUDITOR}),
    "violation.manage": frozenset({BOARD, MANAGER}),
    # Uphold, dismiss and mark cured: decisions about an owner, board only (D49).
    "violation.decide": frozenset({BOARD}),
    # Operations and money
    "vendor.manage": frozenset({BOARD, MANAGER}),
    # Vendor onboarding (D79): the manager invites and reads submissions; only
    # board members approve, configure, open W-9s (tax IDs) and dispose of them.
    "vendor.onboarding_invite": frozenset({BOARD, MANAGER}),
    "vendor.onboarding_review": frozenset({BOARD, MANAGER}),
    "vendor.onboarding_approve": frozenset({BOARD}),
    "vendor.onboarding_configure": frozenset({BOARD}),
    "vendor.w9_view": frozenset({BOARD}),
    "vendor.w9_dispose": frozenset({BOARD}),
    # Owner requests: owners, household members and tenants raise them
    # (view-only contacts and former owners cannot).
    "request.submit": frozenset({OWNER, AUTHORIZED, TENANT}),
    # Former owners read their old requests inside My history (streamlining).
    "request.view_own": RESIDENTS,
    "request.manage": frozenset({BOARD, MANAGER}),
    "followup.view": frozenset({BOARD, MANAGER}),
    "workorder.manage": frozenset({BOARD, MANAGER}),
    "invoice.enter": frozenset({BOARD, MANAGER}),
    # D-SERVICE-INVOICES (owner 2026-12-22): which expense line an outside service's
    # monthly bill is entered on; the invoice still goes through approval.
    "invoice.from_service": frozenset({BOARD}),
    "contract.manage": frozenset({BOARD, MANAGER}),
    "compliance.manage": frozenset({BOARD, MANAGER}),
    # Inspections and upkeep (D-INSPECT, owner 2026-12-18): the board and the
    # manager see and record every plan; a facilities committee's members see
    # and record only the plans naming their committee (operations/inspections.py
    # checks the committee); the board and the manager set plans up; closing a
    # finding without work is the board's.
    # The menu entry and hub tile; a facilities volunteer (COMMITTEE_MEMBER)
    # reaches their plans from My committees and My items instead.
    "inspection.menu": frozenset({BOARD, MANAGER, AUDITOR}),
    # Owner 2026-12-18 ("Short status"): the upkeep card on Our community.
    "inspection.status": COMMUNITY,
    "inspection.view": frozenset({BOARD, MANAGER, AUDITOR, COMMITTEE_MEMBER}),
    "inspection.record": frozenset({BOARD, MANAGER, COMMITTEE_MEMBER}),
    "inspection.plan_manage": frozenset({BOARD, MANAGER}),
    "inspection.finding_close": frozenset({BOARD}),
    "invoice.approve": frozenset({BOARD}),
    "invoice.record_payment": frozenset({BOARD, MANAGER}),
    "finance.view": frozenset({BOARD, AUDITOR, MANAGER}),
    # G-11: the Treasurer signs the monthly disbursement register (the office is
    # checked in operations/register.py).
    "register.sign": frozenset({BOARD}),
    "ledger.view_own": ACCOUNT_VIEWERS,
    "history.view_own": frozenset({FORMER_OWNER}),
    "account.manage": frozenset({BOARD, MANAGER}),
    "roster.view": frozenset({BOARD, MANAGER, AUDITOR}),
    # Owners (on the deed) ask to add or remove people; the board approves.
    "account.request_change": frozenset({OWNER}),
    "account.approve_change": frozenset({BOARD}),
    # Committees: the board creates them and appoints members; members work
    # in their own committee's space (checked per committee in governance).
    "committee.view": frozenset({BOARD, MANAGER, AUDITOR, COMMITTEE_MEMBER}),
    "committee.view_all": frozenset({BOARD, MANAGER, AUDITOR}),
    "committee.manage": frozenset({BOARD}),
    # 0.78.0: the My committees menu entry and page (current members only;
    # the board, manager and auditor read every committee from elsewhere).
    "committee.mine": frozenset({COMMITTEE_MEMBER}),
    # Social committee (owner 2026-12-04, 0.72.0). Each is checked per
    # committee in governance.committee_settings / comms.social: only the
    # active members of that (social) committee, never another committee's
    # members, never a former owner (committee roles end with the home).
    # The board's part (kind, sender name, budget line) is committee.manage.
    # A committee approves no spending: none of these is a money action.
    "committee.sender_propose": frozenset({COMMITTEE_MEMBER}),
    "committee.spending_view": frozenset({BOARD, MANAGER, AUDITOR, COMMITTEE_MEMBER}),
    # Answer replies to the committee's emails (its own conversations).
    "committee.reply": frozenset({BOARD, COMMITTEE_MEMBER}),
    # Create, change and cancel the committee's own Social events, with
    # RSVP limits, guests and volunteer slots; publish their announcements.
    "social.event_manage": frozenset({BOARD, COMMITTEE_MEMBER}),
    "social.announce": frozenset({BOARD, COMMITTEE_MEMBER}),
    # Who answered an RSVP: the running committee's members (the board has
    # event.rsvp_names).
    "social.rsvp_names": frozenset({COMMITTEE_MEMBER}),
    # Bring lists: residents sign themselves up; the running committee's
    # members add a line for someone else ("added by"), and change any line.
    "event.bring": frozenset({OWNER, AUTHORIZED, TENANT}),
    "event.bring_for_others": frozenset({COMMITTEE_MEMBER}),
    "ledger.manage": frozenset({BOARD, MANAGER}),
    # Moving a payment or credit to another ownership account of the lot
    # decides whose money it is: a board decision, not data entry.
    "ledger.reassign": frozenset({BOARD}),
    # Reversing an owner's charge (dues, assessments, fees, other charges,
    # interest, collection costs) is a board decision (D146): the board
    # reverses or approves a proposal; the manager proposes, and reverses
    # alone only an entry they themselves posted the same day.
    "ledger.reverse_charge": frozenset({BOARD}),
    "ledger.propose_reversal": frozenset({BOARD, MANAGER}),
    # A credit on an owner's account forgives money owed just as a reversal
    # does (owner decision 2026-11-30, D146 addendum B): board members post
    # it; the manager proposes it and a board member approves.
    "ledger.credit_owner": frozenset({BOARD}),
    "ledger.propose_credit": frozenset({BOARD, MANAGER}),
    # Charging a late fee is a board decision (the manager prepares the list).
    "late_fee.post": frozenset({BOARD}),
    # Letter wording, letterhead and resale certificate facts: the board.
    "letters.manage": frozenset({BOARD}),
    # Switching optional features on and off: the board.
    "features.manage": frozenset({BOARD}),
    # Deposits, reconciliation, chart of accounts: data entry (manager) or board.
    "accounting.manage": frozenset({BOARD, MANAGER}),
    "budget.manage": frozenset({BOARD}),
    # D115: the manager drafts budgets (lines, months, Balance to Zero); adopting
    # and restating by board resolution are the board's.
    "budget.draft": frozenset({BOARD, MANAGER}),
    "budget.adopt": frozenset({BOARD}),
    "budget.view_owner": ACCOUNT_VIEWERS | {BOARD, MANAGER, AUDITOR},
    "collections.manage": frozenset({BOARD, MANAGER}),
    "collections.refer": frozenset({BOARD}),
    # Go-live (D169): the collection stage carried over from the previous
    # manager, the opening statements and the double-payment check: board only.
    "collections.carry_over": frozenset({BOARD}),
    "statements.opening_send": frozenset({BOARD}),
    # One home's statement sent now (owner 2026-12-02): routine, like the
    # monthly statements and Paper mail, so the board and the manager; never
    # on one's own home (core.conflicts, D65).
    "statements.send": frozenset({BOARD, MANAGER}),
    "payments.double_check": frozenset({BOARD}),
    "resale.request": frozenset({OWNER, BOARD, MANAGER}),
    "resale.manage": frozenset({BOARD, MANAGER}),
    "reports.view": frozenset({BOARD, AUDITOR, MANAGER}),
    # Text alerts (Milestone 4; owner 2026-12-24, D-TEXT-CHOICES): anyone with a
    # home here, the board and the manager may choose urgent notices; reminders
    # and payment messages are for those who can pay. The board sends urgent ones.
    "sms.opt_in": RESIDENTS | {BOARD, MANAGER},
    "sms.payment_texts": frozenset({OWNER, AUTHORIZED}),
    "sms.send_urgent": frozenset({BOARD}),
    # --- Reservations, access review, retention (Milestone 4) ---
    # Common-area bookings: residents request (per-area rules decide whether
    # household members and tenants may); board or manager confirm.
    "reservation.view": COMMUNITY,
    "reservation.request": frozenset({OWNER, AUTHORIZED, TENANT}),
    "reservation.manage": frozenset({BOARD, MANAGER}),
    "reservation.configure": frozenset({BOARD}),
    # Quarterly review of every login's access: the board only (sysadmins get
    # operations pages, never owner data).
    "access_review.record": frozenset({BOARD}),
    # Clearing former owners' contact details under the retention rule.
    "retention.manage": frozenset({BOARD}),
    # --- Meeting packets (M5) ---
    # Assembling a packet is meeting preparation, like meeting.manage and
    # document.manage, so the manager may build one (it approves nothing).
    "meeting.packet_build": frozenset({BOARD, MANAGER}),
    # --- Paper mail (D55) ---
    # Preparing, printing and marking letters mailed is data entry; it
    # decides nothing (who gets paper follows each owner's own choice).
    "mail.print": frozenset({BOARD, MANAGER}),
    # Owner communications (owner 2026-12-07, comms/owner_comms.py): the
    # manager or a board member drafts a notice and both see its page and
    # delivery; only a board member approves it (a decision).
    "owner_comms.view": frozenset({BOARD, MANAGER}),
    "owner_comms.draft": frozenset({BOARD, MANAGER}),
    "owner_comms.approve": frozenset({BOARD}),
    # --- Surveys (M5): informal, non-binding opinion surveys ---
    # The survey's own audience setting narrows who sees and answers each one
    # (owners only, or owners and account contacts including tenants).
    "survey.view": COMMUNITY,
    # View-only contacts see a residents survey (and shared results) but
    # cannot answer: "sees, cannot act" (regression R2-005).
    "survey.respond": frozenset({OWNER, AUTHORIZED, TENANT}),
    "survey.manage": frozenset({BOARD}),
    # A committee's own surveys (D114): its active members draft, open, close
    # and read them (checked per committee in governance.surveys); the board
    # keeps survey.manage over every survey. Never binding, never board power.
    "survey.committee_manage": frozenset({BOARD, COMMITTEE_MEMBER}),
    # --- Event RSVPs and volunteer sign-ups (rsvp) ---
    # Residents who can see an event answer it (view-only contacts and former
    # owners cannot); board or manager set it up; only the board sees names.
    "event.rsvp": frozenset({OWNER, AUTHORIZED, TENANT}),
    "event.rsvp_manage": frozenset({BOARD, MANAGER}),
    "event.rsvp_names": frozenset({BOARD}),
    # --- Reserve plan (reserves) ---
    # The board, manager and auditor see the plan; changing or adopting it
    # is a board decision. Owners see the adopted plan's summary only.
    "reserves.view": frozenset({BOARD, AUDITOR, MANAGER}),
    "reserves.manage": frozenset({BOARD}),
    "reserves.view_summary": ACCOUNT_VIEWERS | {BOARD, MANAGER, AUDITOR},
    # --- Investments (0.54.0): CDs, Treasuries, money market, brokerage ---
    # Finance readers see the holdings (last four digits only); the board
    # records purchases, interest, maturities and rollovers; a second board
    # member approves a purchase with reserve money (always two, D111).
    # Owners see only the fund totals in the reserve figure.
    "investments.view": frozenset({BOARD, AUDITOR, MANAGER}),
    "investments.manage": frozenset({BOARD}),
    "investments.approve": frozenset({BOARD}),
    # --- Bank feed (bankfeeds, optional feature "bank_feeds") ---
    # Seeing the bank lines: finance readers. Connecting a bank or ending a
    # connection: the board only. Syncing, importing statement files and
    # matching lines to the cash book: data entry (manager) or board.
    "bank_feed.view": frozenset({BOARD, MANAGER, AUDITOR}),
    "bank_feed.connect": frozenset({BOARD}),
    "bank_feed.sync": frozenset({BOARD, MANAGER}),
    "bank_feed.import": frozenset({BOARD, MANAGER}),
    "bank_feed.match": frozenset({BOARD, MANAGER}),
    # Reversing a committed statement import (D123): the board decides; the
    # manager may only ask for it.
    "bank_feed.reverse_import": frozenset({BOARD}),
    "bank_feed.request_reversal": frozenset({BOARD, MANAGER}),
    # --- Online payments (D32-payments) ---
    # Owners on the deed and household members pay their own account; never
    # view-only contacts, tenants, former owners or (as such) the manager.
    "payments.pay": frozenset({OWNER, AUTHORIZED}),
    # D-OWNER-SETUP (owner 2026-12-19): an owner on the deed invites another
    # owner of the same home, by email only (accounts.home_signup).
    "coowner.invite": frozenset({OWNER}),
    # The owner setup wizard (D-OWNER-SETUP): owners on the deed only.
    "owner_setup.use": frozenset({OWNER}),
    # Closing online-payment problems (mismatches, refunds, disputes): board.
    "payments.manage": frozenset({BOARD}),
    # Explain and close a Stripe reconciliation difference (D-STRIPE-CLOSE):
    # the board or the manager proposes with a reason; a different board
    # member confirms (the manager never decides).
    "payments.difference_propose": frozenset({BOARD, MANAGER}),
    "payments.difference_confirm": frozenset({BOARD}),
    # Refund requests for online payments (D-REFUND-REQUEST): a board member
    # asks (payments.manage); a different board member approves; the refund
    # itself is made in the Stripe Dashboard (the portal's key cannot).
    "payments.refund_approve": frozenset({BOARD}),
    # --- Community streamlining (community builder) ---
    # Board and committees: names, offices and committee members, for everyone
    # who sees the community pages; a board member's photo and contact details
    # only as the neighbor directory shows them to the viewer (0.89.0).
    "board_committees.view": COMMUNITY,
    # Our community (0.81.0, owner 2026-12-06): one page of what is going on;
    # each card also needs its own page's permission and feature.
    "community.overview": COMMUNITY,
    # --- Who can do what (D113): the role map, generated from this table ---
    # The full map (every action, every role, with the extra rules) is for the
    # people who run or check the association; everyone signed in sees the
    # simplified page of their own kind of access.
    "rolemap.view": frozenset({BOARD, MANAGER, AUDITOR, SYSADMIN}),
    "rolemap.view_simple": COMMUNITY | {FORMER_OWNER, SYSADMIN, COMMITTEE_MEMBER},
    # --- Minutes approval (fixgov, SEC-003) ---
    # Uploading or attaching draft minutes is data entry (meeting.manage);
    # recording that the board approved them is a board decision.
    "minutes.adopt": frozenset({BOARD}),
    # --- Server tasks (hosttasks, D36) ---
    # Starting a backup, restore drill or other host task: sysadmins only.
    # The board sees the history (who asked, when, the outcome); no owner data.
    "system.run_task": frozenset({SYSADMIN}),
    "system.view_tasks": frozenset({BOARD, SYSADMIN}),
    # The printed emergency access sheet (D-EMERGENCY-SHEET): a sysadmin
    # prints it (system.run_task); a sysadmin or a board member, whoever is at
    # the envelope, confirms that it is there and still right.
    "system.confirm_emergency_sheet": frozenset({BOARD, SYSADMIN}),
    # Failed work (D-FAILED-WORK): see what the portal could not finish by itself,
    # run it again or take it off the list. Running again allows nothing new.
    "failed_work.handle": frozenset({BOARD, SYSADMIN}),
    # --- Keys and connections (D93) ---
    # Entering, testing and removing third-party service keys: sysadmins only
    # (after a fresh passkey or authenticator check). Stripe and SimpleFIN
    # changes wait for a board member who did not enter them.
    "system.manage_keys": frozenset({SYSADMIN}),
    # Bank connections (D148): naming, adding and removing a connection is the
    # sysadmin's, next to its key; its key follows the SimpleFIN rules above.
    "bank_feed.manage_connections": frozenset({SYSADMIN}),
    "system.approve_keys": frozenset({BOARD}),
    # --- Security level (D111) and initial setup mode (D112) ---
    # Seeing the level and setup mode: every staff role. Raising the level is
    # one board member; lowering it is a board member and a second one
    # (core.security_level). Any board member may cancel a delayed-with-notice
    # action (core.delayed) or end setup mode early; re-entering setup mode is
    # a sysadmin's, only on the POC (core.setup_mode.reentry_allowed).
    "security.view": frozenset({BOARD, MANAGER, AUDITOR, SYSADMIN}),
    "security.change_level": frozenset({BOARD}),
    "delayed.cancel": frozenset({BOARD}),
    # Approval rules (D181): see every rule; tighten at once or propose a
    # loosening (a board member must agree to a sysadmin's).
    "approval_rules.view": frozenset({BOARD, SYSADMIN}),
    "approval_rules.change": frozenset({BOARD, SYSADMIN}),
    # Board permissions (D170): every board member reads which offices
    # may take each board action; one proposes a change and a second agrees
    # (both with a fresh second-factor check, core.board_matrix).
    "board_permissions.view": frozenset({BOARD}),
    "board_permissions.change": frozenset({BOARD}),
    "setup_mode.end": frozenset({BOARD}),
    # D-SETUPREOPEN (0.105.0): a board member asks to reopen setup mode; a
    # different board member agrees (delayed.cancel, approval rule
    # setup_mode.reopen).
    "setup_mode.reopen": frozenset({BOARD}),
    # The sole board member (D177): the list of steps done alone, and the
    # next board member's acknowledgement of it.
    "sole_board.view": frozenset({BOARD}),
    "sole_board.acknowledge": frozenset({BOARD}),
    # Configuration export and import (D-CONFIG, owner 2026-12-03): one
    # person exports (a board member or the sysadmin; only the sysadmin may
    # include service keys), with a fresh second factor; the board imports,
    # only into a blank install, as the setup wizard's first step.
    "config.export": frozenset({BOARD, SYSADMIN}),
    "config.import": frozenset({BOARD}),
    "setup_mode.reenter": frozenset({SYSADMIN}),
    # Testers (D163, test systems only): the only people a test
    # system's email, push and texts reach. A sysadmin keeps the list.
    "testers.manage": frozenset({SYSADMIN}),
    # A board member adds someone from People with "Add as tester" on their
    # page (D163 addendum, owner 2026-12-02): the board already reads their
    # contact details; the sysadmin's role still opens no owner data.
    "testers.add_person": frozenset({BOARD}),
    # The pre-launch message hold (D173, owner 2026-12-07, comms/mailhold.py):
    # board and staff see it; only a board member opens mail to the community
    # (never the manager, never a sysadmin not on the board); a board member
    # or a sysadmin switches the hold back on.
    "mail_hold.view": frozenset({BOARD, MANAGER, ARC_REVIEWER, AUDITOR, SYSADMIN}),
    "mail_hold.open": frozenset({BOARD}),
    "mail_hold.close": frozenset({BOARD, SYSADMIN}),
    # --- Disbursements (D52, optional feature "disbursements") ---
    # The manager prepares (proposes, prints, records check numbers and
    # clearing); approving, declining and voiding a check are board decisions.
    "disbursement.view": frozenset({BOARD, MANAGER, AUDITOR}),
    "disbursement.propose": frozenset({BOARD, MANAGER}),
    "disbursement.approve": frozenset({BOARD}),
    "disbursement.issue": frozenset({BOARD, MANAGER}),
    "disbursement.void": frozenset({BOARD}),
    # --- Capital contribution on a sale (0.55.0) ---
    # Recorded with the transfer (ownership.manage); an exemption is a board
    # decision by a second board member; board, manager and auditor read them.
    "capital_contribution.view": frozenset({BOARD, MANAGER, AUDITOR}),
    "capital_contribution.decide": frozenset({BOARD}),
    # --- Renewals and records retention (D72) ---
    # Renewals: board, manager and auditor see them; recording a policy, a
    # vendor certificate or a contract's renewal terms is data entry (manager
    # too); deciding whether a contract is renewed is the board's.
    "renewals.view": frozenset({BOARD, MANAGER, AUDITOR}),
    "renewals.record": frozenset({BOARD, MANAGER}),
    "renewals.decide": frozenset({BOARD}),
    # Disposing of records past their retention period (two board members)
    # and legal holds: the board only.
    "records_retention.manage": frozenset({BOARD}),
    # Who opened or downloaded a document, from the audit trail (no IPs).
    "document.access_history": frozenset({BOARD, AUDITOR}),
    # --- Owner help (D73, optional feature "owner_help") ---
    # Help pages and the welcome page: everyone who sees the community pages
    # (not former owners: their login shows their own history only). The
    # board adds its own words to a help page. The getting-started checklist
    # is for residents (owners, account contacts, tenants).
    # A sysadmin reads them too (WD-010: Help in their menu).
    "help.view": COMMUNITY | {SYSADMIN},
    "help.edit": frozenset({BOARD}),
    # Residents; sysadmins get their own setup checklist (owner, 2026-11-30); the board and
    # ARC reviewers their first-month list, with or without a home (community/first_month.py).
    "help.checklist": RESIDENTS | {SYSADMIN, BOARD, ARC_REVIEWER},
    # Illustrated guides in Help (owner 2026-12-12, community/guides.py): each role
    # reads its own guide; the board reads every guide so it can help the others.
    "guide.owners": RESIDENTS | {BOARD, MANAGER},
    # The help assistant (D-ASSISTANT, feature "help_assistant"): whoever reads
    # the owners' guide may ask it; answers come from that guide and the
    # adopted governing documents only.
    "assistant.ask": RESIDENTS | {BOARD, MANAGER},
    # Release B: the questions people asked (no names), for the board.
    "assistant.review": frozenset({BOARD}),
    # D-CONNECTOR (owner 2026-12-21, feature "claude_connector"): connect Claude to the
    # portal and read, as oneself, what one's own pages show. Board seat holders only:
    # never owners, tenants, contacts, the manager or a sysadmin without a seat.
    "connector.use": frozenset({BOARD}),
    # The Community guide (D-COMMUNITY-GUIDE, feature "community_guide"): everyday facts
    # (trash, utilities, the township) the board fills in; everyone who reads Help reads it,
    # any one board member edits it (information, not a decision; owner 2026-12-18).
    "community_guide.view": COMMUNITY | {SYSADMIN},
    "community_guide.edit": frozenset({BOARD}),
    "guide.board": frozenset({BOARD}),
    "guide.manager": frozenset({BOARD, MANAGER}),
    "guide.arc": frozenset({BOARD, ARC_REVIEWER}),
    "guide.auditor": frozenset({BOARD, AUDITOR}),
    "guide.sysadmin": frozenset({BOARD, SYSADMIN}),
    # --- Books and close (D69-D71, features "books", "financial_statements") ---
    # The manager codes bank lines, enters statement balances and notes
    # differences (preparing); rules, money differences, waivers, closing
    # and reopening are board decisions, and a reopen or a money difference
    # needs a second board member.
    "books.view": frozenset({BOARD, MANAGER, AUDITOR}),
    # Financial controls (0.55.0): the bank signers register (board records
    # changes by resolution; the manager and the auditor read it) and the
    # segregation-of-duties view (board and auditor, read-only).
    "signers.view": frozenset({BOARD, MANAGER, AUDITOR}),
    "signers.manage": frozenset({BOARD}),
    "controls.view": frozenset({BOARD, AUDITOR}),
    "books.setup": frozenset({BOARD}),
    # The chart of accounts (0.54.0): the board adds, renames, renumbers and
    # retires accounts; the manager and auditor read it (books.view).
    "books.manage": frozenset({BOARD}),
    "books.code": frozenset({BOARD, MANAGER}),
    "books.rules": frozenset({BOARD}),
    "books.balance": frozenset({BOARD, MANAGER}),
    "books.difference": frozenset({BOARD, MANAGER}),
    "books.difference_agree": frozenset({BOARD}),
    "books.waive_late_fee": frozenset({BOARD}),
    "books.close": frozenset({BOARD}),
    "books.reopen_request": frozenset({BOARD}),
    "books.reopen_approve": frozenset({BOARD}),
    # D138: the official reporting basis, from the next fiscal year (two board members).
    "books.basis_change": frozenset({BOARD}),
    # Start the books where the historic import ends (owner, 2026-11-29):
    # the start date and every opening balance from the last historic month;
    # one board member asks, a different one confirms, each with a fresh
    # second factor (alone in initial setup mode).
    "books.start_from_history": frozenset({BOARD}),
    # Matching and unmatching from the reconciliation workbench (D123).
    "books.reconcile_match": frozenset({BOARD}),
    # Adjusting journal entries (0.54.0): the manager and board members enter
    # (prepare) a balanced entry; a different board member approves it (alone
    # in initial setup mode), never the person who entered it.
    "books.journal_enter": frozenset({BOARD, MANAGER}),
    "books.journal_approve": frozenset({BOARD}),
    # Charge-backs (0.54.0): a board member proposes charging an association
    # cost to one home's account under a cited rule; a different board member
    # approves; never on one's own home (core.conflicts).
    "chargeback.propose": frozenset({BOARD}),
    "chargeback.approve": frozenset({BOARD}),
    # Finance extras (0.55). Loans between funds: a board member proposes one
    # under a resolution with its repayment schedule, a different board member
    # approves (always two); recording the transfers is coding bank lines.
    "interfund.view": frozenset({BOARD, MANAGER, AUDITOR}),
    "interfund.propose": frozenset({BOARD}),
    "interfund.approve": frozenset({BOARD}),
    "interfund.record": frozenset({BOARD, MANAGER}),
    # Petty cash (optional feature "petty_cash"): the board sets the fund up
    # and records replenishment checks; the custodian (or a board member)
    # records receipts; someone other than the custodian counts the box.
    "petty_cash.view": frozenset({BOARD, MANAGER, AUDITOR}),
    "petty_cash.manage": frozenset({BOARD}),
    "petty_cash.record": frozenset({BOARD, MANAGER}),
    # Annual payment slips for every home (owners print their own home's).
    "payment_slips.print": frozenset({BOARD, MANAGER}),
    # Reserve study import: the manager or a board member uploads and
    # previews; applying it to the plan is the board's (reserves.manage).
    "reserves.import": frozenset({BOARD, MANAGER}),
    "statements.view": frozenset({BOARD, MANAGER, AUDITOR}),
    "books.package": frozenset({BOARD, AUDITOR}),
    # The on-demand audit export (D105): board and auditor, like the package.
    "books.audit_export": frozenset({BOARD, AUDITOR}),
    # Financial anomaly checks (D106): the manager and the auditor see the
    # findings; only a board member dismisses one or opens a task.
    "anomaly.view": frozenset({BOARD, MANAGER, AUDITOR}),
    "anomaly.run": frozenset({BOARD, MANAGER}),
    "anomaly.decide": frozenset({BOARD}),
    # Tax worksheet, 1099 files and copies (D71-tax).
    "tax.view": frozenset({BOARD, AUDITOR}),
    # --- Finance options (D80-D85), each an optional feature ---
    # Interest on overdue balances (D80): posting by hand and reversing an
    # interest charge are board decisions; the task posts as SYSTEM.
    "interest.post": frozenset({BOARD}),
    "interest.reverse": frozenset({BOARD}),
    # Collections legal tracking (D82): legal matters are board-only records,
    # and charging costs to an owner's account is a board decision.
    "legal.view": frozenset({BOARD}),
    "legal.record": frozenset({BOARD}),
    "legal.post_costs": frozenset({BOARD}),
    # Capital projects (D83): the manager keeps the record; approving a
    # project or a change order is the board's. Owners see a summary of the
    # projects the board shows them.
    "capital_project.view": frozenset({BOARD, MANAGER, AUDITOR}),
    "capital_project.manage": frozenset({BOARD, MANAGER}),
    "capital_project.approve": frozenset({BOARD}),
    "capital_project.view_summary": RESIDENTS | {BOARD, MANAGER, AUDITOR},
    # Insurance claims (D85): board and manager record; accepting a
    # settlement and closing a claim are board decisions. Never owners.
    "insurance.view": frozenset({BOARD, MANAGER, AUDITOR}),
    "insurance.record": frozenset({BOARD, MANAGER}),
    "insurance.decide": frozenset({BOARD}),
    # --- Finance gaps (D75-D78) ---
    # Special assessments: the board levies (under a resolution) and cancels
    # future installments; finance readers see them; owners see their own
    # charges on My account. Posting due installments is ledger.manage.
    "special_assessment.view": frozenset({BOARD, MANAGER, AUDITOR}),
    "special_assessment.levy": frozenset({BOARD}),
    # Payment plans: the manager may prepare one; a board member other than
    # the preparer approves; owners on the deed acknowledge their own.
    "payment_plan.prepare": frozenset({BOARD, MANAGER}),
    "payment_plan.approve": frozenset({BOARD}),
    "payment_plan.acknowledge": frozenset({OWNER}),
    # Bad-debt write-offs (0.55.0): the manager may propose; a board member
    # other than the proposer approves (never the manager). Recording money
    # received for written-off charges is data entry; applying an owner's
    # existing credit to a written-off debt is a board decision.
    "writeoff.propose": frozenset({BOARD, MANAGER}),
    "writeoff.approve": frozenset({BOARD}),
    "writeoff.recover": frozenset({BOARD, MANAGER}),
    "writeoff.apply_credit": frozenset({BOARD}),
    # Expense reimbursements: claims are board and committee work (owner
    # decision 0.44.0, D95), so board members and committee members claim;
    # an owner on neither does not. A board member other than the claimant
    # approves; paying is data entry (D66 limits who pays a board member).
    "reimbursement.submit": frozenset({BOARD, COMMITTEE_MEMBER}),
    # The "My reimbursements" link on the Finance overview and a committee's
    # page (D95): the same people who may claim.
    "reimbursement.menu": frozenset({BOARD, COMMITTEE_MEMBER}),
    "reimbursement.view_all": frozenset({BOARD, MANAGER, AUDITOR}),
    "reimbursement.approve": frozenset({BOARD}),
    "reimbursement.pay": frozenset({BOARD, MANAGER}),
    # Vendor checks: printing and recording them is data entry; voiding is
    # the board's.
    "vendor_check.view": frozenset({BOARD, MANAGER, AUDITOR}),
    "vendor_check.issue": frozenset({BOARD, MANAGER}),
    "vendor_check.void": frozenset({BOARD}),
    # --- Electronic signatures (D121, feature "esign") ---
    # The board sees, sends, replaces signers on and cancels envelopes and
    # keeps the standing acknowledgements; the manager does none of it (it
    # never decides). Signing is per slot: only the login named on the slot,
    # who is a board or committee member for now. Verifying a copy: anyone
    # signed in with a role.
    "esign.view": frozenset({BOARD}),
    "esign.send": frozenset({BOARD}),
    "esign.sign": frozenset({BOARD, COMMITTEE_MEMBER}),
    "esign.verify": COMMUNITY | {FORMER_OWNER, COMMITTEE_MEMBER, ARC_REVIEWER, AUDITOR, SYSADMIN},
    # Board letters (D-LETTERS): letters to one person or company,
    # written, agreed, signed (esign) and mailed or emailed by the board.
    "letters.view": frozenset({BOARD}),
    "letters.write": frozenset({BOARD}),
    "letters.agree": frozenset({BOARD}),
    # Incident response (D108): the board and sysadmins declare and work an
    # incident; the auditor reads it. No owner data on these pages.
    "incident.view": frozenset({BOARD, SYSADMIN, AUDITOR}),
    "incident.manage": frozenset({BOARD, SYSADMIN}),
    # Unified history of an election (D110): counts of ballots per day and
    # its audit trail, never which home or how it voted.
    "election.history": frozenset({BOARD, MANAGER, AUDITOR}),
    # --- Board agenda and decisions (D124) ---
    # The board and the manager see the agenda (private items included) and
    # prepare it: add items, draft motions, attach documents, order a
    # meeting's agenda. Sending for approval, voting or signing, recording a
    # meeting's votes, accepting owners' topics and publishing the agenda
    # and minutes are the board's. Owners ask for a topic (owners on the
    # deed and household members) and see only what is published.
    "agenda.view": frozenset({BOARD, MANAGER}),
    "agenda.prepare": frozenset({BOARD, MANAGER}),
    "agenda.send": frozenset({BOARD}),
    "agenda.decide": frozenset({BOARD}),
    "agenda.publish": frozenset({BOARD}),
    # The guided meeting (D-LIVE): a serving board member's "I'm here" on
    # their own device, after a fresh passkey or app check; it covers their
    # votes in that meeting on that browser session (6 hours at most).
    "meeting.check_in": frozenset({BOARD}),
    # QR check-in (owner 2026-12-10, D196): anyone who may see the meeting
    # scans the code on the screen, signs in and taps "I'm here" (name and
    # arrival time, once); the board member running it adds a walk-in by
    # hand. A committee meeting's code is its committee chair's to turn on.
    "meeting.arrive": COMMUNITY,
    "meeting.walk_in": frozenset({BOARD}),
    # Action items from a meeting's notes: the board and the manager assign
    # them (to a board member or the manager) and mark them done.
    "meeting.action_items": frozenset({BOARD, MANAGER}),
    "agenda.request_topic": frozenset({OWNER, AUTHORIZED}),
    "meetings.archive": COMMUNITY,
    # --- The Annual Board Letter (D128) ---
    # The board writes it (facts sheet, draft, signer), a board member other
    # than the one who sent it approves it, and the signer (the president,
    # else the board's chosen signer) signs and publishes it with a fresh
    # second factor. Owners read the published letter in Documents and on
    # their dashboard; the manager and auditor have no part in it.
    "letter.manage": frozenset({BOARD}),
    "letter.approve": frozenset({BOARD}),
    "letter.sign": frozenset({BOARD}),
    # --- Historic data (D129) and finance insights (D130) ---
    # The manager may upload a package and see its preview (preparing); the
    # import itself, the category mapping and corrections are the board's.
    "historic.view": frozenset({BOARD, MANAGER, AUDITOR}),
    "historic.upload": frozenset({BOARD, MANAGER}),
    "historic.map": frozenset({BOARD}),
    "historic.commit": frozenset({BOARD}),
    "historic.decide": frozenset({BOARD}),
    # Noting an unexplained month-end difference with a reason (D139): the
    # same people who import.
    "historic.note": frozenset({BOARD}),
    # "Where our money stands": association totals only, nothing per home;
    # the same readers as the owners' Budget and money (tenants do not
    # see the association's finances).
    "insights.view_owner": ACCOUNT_VIEWERS | {BOARD, MANAGER, AUDITOR},
    "insights.view": frozenset({BOARD, MANAGER, AUDITOR}),
    # Marking an income account one-off changes how trends read: board.
    "insights.flag": frozenset({BOARD}),
    # --- The association inbox (0.70.0, feature "inbox", docs/claude/inbox.md) ---
    # The board and the manager read and sort the Inbox; the auditor reads it
    # (read-only); ARC reviewers read and sort the ARC topic's tab only (the
    # scoped querysets in comms.models narrow them). An email only adds words
    # to a conversation: no Inbox action approves, votes or decides anything.
    # Blocking a sender and deleting junk (Other email, bulk filed at import;
    # never a record, 0.71.0): board and manager. Purging stored originals: a
    # board member with a fresh second factor, a second board member at High
    # (D111). Saving an address for a person (D-INBOX-ADDRESS, owner
    # 2026-12-04): one board member or the manager with a fresh check, never
    # their own household, the person and the board told
    # (``inbox.save_address_propose``); ``inbox.save_address_approve`` only
    # decides proposals made before 0.71.0. Topic addresses, the block list
    # and the inbox settings: the board.
    "inbox.view": frozenset({BOARD, MANAGER, AUDITOR, ARC_REVIEWER}),
    "inbox.act": frozenset({BOARD, MANAGER, ARC_REVIEWER}),
    "inbox.junk": frozenset({BOARD, MANAGER}),
    # 0.73.0: select several emails in the Inbox list and file them under one
    # item of any kind (never owners, the auditor or an ARC reviewer alone).
    "inbox.file_many": frozenset({BOARD, MANAGER}),
    "inbox.purge": frozenset({BOARD}),
    "inbox.purge_approve": frozenset({BOARD}),
    "inbox.save_address_propose": frozenset({BOARD, MANAGER}),
    "inbox.save_address_approve": frozenset({BOARD}),
    "inbox.configure": frozenset({BOARD}),
    # Inbox speed (0.74.0, owner 2026-12-04). "Jane is handling this": the
    # board and the manager claim an email (or its conversation), and take
    # one over with a note. Snooze and follow-up reminders: whoever sorts the
    # Inbox. Saved replies go into a thread's message box for staff who
    # write there (edited and sent by a person, never sent by themselves).
    # The daily Inbox email: board members (each turns it off for their own
    # login). Filing rules and saved replies are kept with inbox.configure.
    "inbox.claim": frozenset({BOARD, MANAGER}),
    # Owner 2026-12-04 (review S3): snoozing hides mail from everyone's
    # waiting list, so board and manager only; reminders for oneself also
    # for ARC reviewers.
    "inbox.snooze": frozenset({BOARD, MANAGER}),
    "inbox.follow_up": frozenset({BOARD, MANAGER, ARC_REVIEWER}),
    "inbox.saved_reply_use": frozenset({BOARD, MANAGER, ARC_REVIEWER}),
    "inbox.digest": frozenset({BOARD}),
    # Replies to several people on a thread (0.73.0, D-MULTI-REPLY, owner
    # 2026-12-04): the board and the manager address a reply on a request,
    # ARC request, notice or work order to more people (people on the
    # thread, other People, outside addresses; outside ones get the text by
    # plain email and their own reply code), take them off and revoke codes;
    # only from the board side of that thread (never one's own matter).
    # Anonymous mode on a thread ("Another Homeowner" for the owner side):
    # the board decides, never the manager; switching it off needs a second
    # board member at the High security level (comms.thread_anonymity).
    # Owner 2026-12-04 (review F4): on ARC and violation threads only a
    # board member adds people (``thread.recipients_notices``); the manager
    # may on requests and work orders. "Discard as spam or phishing" on an
    # outside or participant message (review F5): the same people who may
    # add people to that thread, as the inbox's junk rules.
    "thread.recipients": frozenset({BOARD, MANAGER}),
    "thread.recipients_notices": frozenset({BOARD}),
    "thread.discard": frozenset({BOARD, MANAGER}),
    "thread.anonymous": frozenset({BOARD}),
    # --- Community vendor reviews (D140, optional feature "vendor_reviews") ---
    # Anyone with community pages reads approved reviews and may report one
    # (former owners keep no current community pages). Owners, authorized
    # contacts and tenants write; view-only contacts only read. Only a board
    # member decides (never the manager, who sees the queue); a board member
    # never decides their own home's review (core.conflicts). Merging
    # duplicate entries, linking one to an association vendor and editing the
    # trades list are the board's.
    "vendor_review.view": COMMUNITY,
    "vendor_review.report": COMMUNITY,
    "vendor_review.write": frozenset({OWNER, AUTHORIZED, TENANT}),
    "vendor_review.queue": frozenset({BOARD, MANAGER}),
    "vendor_review.moderate": frozenset({BOARD}),
    "vendor_review.merge": frozenset({BOARD}),
    "vendor_review.manage": frozenset({BOARD}),
    # --- Volunteering (D-VOLUNTEER, owner 2026-12-18, optional feature "volunteering") ---
    # Anyone with community pages sees the activities; volunteering needs a
    # login and is for owners, household members and tenants (view-only
    # contacts only read). An activity is run by its committee's active
    # members and the board (operations.volunteering.runs narrows
    # volunteer.run to the activity's own committee). The manager and the
    # auditor see the board side and change nothing. A new version of the
    # volunteer terms is the board's.
    "volunteer.view": COMMUNITY,
    "volunteer.take_part": frozenset({OWNER, AUTHORIZED, TENANT}),
    "volunteer.run": frozenset({BOARD, COMMITTEE_MEMBER}),
    "volunteer.view_all": frozenset({BOARD, MANAGER, AUDITOR, COMMITTEE_MEMBER}),
    "volunteer.terms_adopt": frozenset({BOARD}),
}

# Role groups that require MFA... every account requires it (decision D5);
# kept explicit for the coverage check below.
PRIVILEGED_GROUPS = frozenset({BOARD, ARC_REVIEWER, AUDITOR, SYSADMIN, MANAGER})
# Elevated roles (D164 addendum, owner 2026-12-08): a board seat, the manager,
# an ARC reviewer, the auditor and the sysadmin (an office, and the
# is_staff / is_superuser flags, count too; see accounts.phone_signin).
# Everything else, a login with no role at all included, is homeowner-side.
ELEVATED = PRIVILEGED_GROUPS


class _System:
    """Actor for trusted internal callers (bootstrap, seed data, migrations).

    Never available to a request: views always pass ``request.user``.
    """

    def __repr__(self) -> str:
        return "SYSTEM"


SYSTEM = _System()


@dataclass(frozen=True)
class Roles:
    groups: frozenset[str] = frozenset()
    owned_lot_ids: frozenset[int] = frozenset()
    person_id: int | None = None
    offices: frozenset[str] = field(default_factory=frozenset)
    # (lot_id, start date of the current ownership) for each owned lot, so lot
    # records from before this owner's time can be hidden (review A4).
    owned_since: tuple[tuple[int, datetime.date], ...] = ()
    # Lots whose account this person may see: owners plus authorized and
    # view-only contacts (tenants see community pages only).
    account_lot_ids: frozenset[int] = frozenset()
    # (lot_id, since) for account contacts: the account's opening date.
    contact_since: tuple[tuple[int, datetime.date], ...] = ()
    tenant_lot_ids: frozenset[int] = frozenset()
    # Lots where this person is a household member (may act for the
    # account); view-only contacts are in account_lot_ids but not here.
    authorized_lot_ids: frozenset[int] = frozenset()
    # The login these roles belong to (None in the homeowner view).
    user_id: int | None = None
    committee_ids: frozenset[int] = frozenset()
    chair_committee_ids: frozenset[int] = frozenset()
    # Former owners: (lot_id, start, end) of each past ownership period, and
    # the dormant accounts they were on (read-only history).
    former_periods: tuple[tuple[int, datetime.date, datetime.date], ...] = ()
    former_account_ids: frozenset[int] = frozenset()
    # (lot_id, day, moment): where a sale day splits between the two owners
    # (0.109, review EXP-002): records made on that day before the transfer
    # was recorded are the seller's, from it on the buyer's. A day with no
    # entry splits at midnight (the buyer's day).
    era_moments: tuple[tuple[int, datetime.date, datetime.datetime], ...] = ()
    # (lot_id, start, end, began, ended): the same for each former period, whose
    # first and last day split at moments of their own (``_former_moments``).
    former_moments: tuple[tuple, ...] = ()
    # (lot_id, from, until): times on a home whose sale was changed later
    # (``Lot.record_spans``): this person was the owner on record then
    # (``kept_spans``) or somebody else was (``barred_spans``), whatever the
    # dates say now.
    kept_spans: tuple[tuple[int, datetime.datetime, datetime.datetime], ...] = ()
    barred_spans: tuple[tuple[int, datetime.datetime, datetime.datetime], ...] = ()
    # View as a person (test systems only, core.preview): the previewed
    # person, whose own filed requests the preview reads. None otherwise; the
    # viewer stays ``person_id``/``user_id`` (nothing is done as them).
    previewed_person_id: int | None = None
    previewed_user_id: int | None = None
    # The day the newest board seat, office or ARC reviewer role began: when the first-month
    # list starts. Never a permission.
    volunteer_since: datetime.date | None = None

    @property
    def filer_person_id(self) -> int | None:
        """Whose filed requests count as "my own" for reading."""
        if self.previewed_person_id is not None:
            return self.previewed_person_id
        return self.person_id

    @property
    def filer_user_id(self) -> int | None:
        """The login whose filed requests count as "my own" for reading."""
        if self.previewed_person_id is not None:
            return self.previewed_user_id
        return self.user_id

    @property
    def lot_since(self) -> dict[int, datetime.date]:
        """When this person's view of each account lot begins."""
        return {**dict(self.contact_since), **dict(self.owned_since)}

    def has(self, group: str) -> bool:
        return group in self.groups


NO_ROLES = Roles()


# The groups "View as a person" (owner 2026-11-30) shows: the community side
# only. Board, manager, ARC reviewer, auditor and sysadmin powers are never
# previewed, so a preview can never reach a page the viewer could not open.
COMMUNITY_SIDE = frozenset({OWNER, AUTHORIZED, VIEW_ONLY, TENANT, FORMER_OWNER, COMMITTEE_MEMBER})


def community_roles_of(person, on=None) -> Roles:
    """The person's community-side roles (staff groups and offices dropped),
    as no login (``user_id`` None, so nothing can be paid or cast)."""
    from dataclasses import replace

    roles = _roles_of_person(person, on, user_id=None)
    return replace(roles, groups=roles.groups & COMMUNITY_SIDE, offices=frozenset())


def _preview_roles(preview, on) -> Roles:
    """Preview (core.preview): a person's community-side permissions and
    scope ("View as a person"), or the owner of one lot's ("Preview as
    owner" of a home with nobody on the deed), always with the viewer's own
    person (no impersonation: personal pages, ballots and messages stay the
    viewer's)."""
    from dataclasses import replace

    from community.models import Ownership, Person
    from core.scoping import system_access

    with system_access("policy: owner preview"):
        person_id = (
            Person.objects.filter(user_id=preview.user_id).values_list("pk", flat=True).first()
        )
        target = Person.objects.filter(pk=preview.person_id).first() if preview.person_id else None
    if target is not None:
        return replace(
            community_roles_of(target, on),
            person_id=person_id,
            previewed_person_id=target.pk,
            previewed_user_id=target.user_id,
        )
    with system_access("policy: owner preview"):
        starts = list(
            Ownership.objects.filter(lot_id=preview.lot_id)
            .active(on)
            .values_list("start_date", flat=True)
        )
    since = min(starts) if starts else (on or timezone.localdate())
    return Roles(
        frozenset({OWNER}),
        frozenset({preview.lot_id}),
        person_id,
        frozenset(),
        ((preview.lot_id, since),),
        account_lot_ids=frozenset({preview.lot_id}),
    )


# Roles are remembered on the user object (one per request) and recomputed
# whenever anything that grants a role changes in this process: the
# generation below is bumped by signals on those models and by the few bulk
# updates that bypass signals (optimization review A1: 500+ queries a page).
_ROLES_GENERATION = [0]


def invalidate_roles(*args, **kwargs) -> None:
    _ROLES_GENERATION[0] += 1


def roles_for(user, on: datetime.date | None = None) -> Roles:
    if user is None or not getattr(user, "is_authenticated", False) or not user.is_active:
        return NO_ROLES
    from core.preview import current_for

    preview = current_for(user)
    if preview is not None:
        if on is not None:
            return _preview_roles(preview, on)
        # Once per request and preview, like the viewer's own roles below.
        key = (_ROLES_GENERATION[0], timezone.localdate(), preview)
        cached = getattr(user, "_preview_roles_cache", None)
        if cached is not None and cached[0] == key:
            return cached[1]
        roles = _preview_roles(preview, None)
        with contextlib.suppress(AttributeError):
            user._preview_roles_cache = (key, roles)
        return roles
    if on is not None:
        return _compute_roles(user, on)
    cached = getattr(user, "_roles_cache", None)
    generation = (_ROLES_GENERATION[0], timezone.localdate())
    if cached is not None and cached[0] == generation:
        return cached[1]
    roles = _compute_roles(user, None)
    with contextlib.suppress(AttributeError):
        user._roles_cache = (generation, roles)
    return roles


def _compute_roles(user, on) -> Roles:
    roles = held_roles(user, on)
    if roles.groups & PRIVILEGED_GROUPS:
        # Elevation guard (D164): a login that uses phone sign-in codes
        # holds a privileged role's powers only once it has a passkey or an
        # authenticator app and used it in this session (core/elevation.py).
        # Until then it is homeowner-side only. Never waived, setup mode
        # included (setup_mode.may_act_alone asks this map for "board").
        from dataclasses import replace

        from core import elevation

        if elevation.held_back(user):
            return replace(roles, groups=roles.groups - PRIVILEGED_GROUPS, offices=frozenset())
    return roles


def held_roles(user, on=None) -> Roles:
    """The roles the records give this login, before the elevation guard
    (who is appointed, not what they may do now). For the guard itself, phone
    sign-in eligibility and the My items task; never for a permission."""
    from community.models import Person
    from core.scoping import system_access

    with system_access("policy: compute roles"):
        person = Person.objects.filter(user=user).only("pk").first()
    if person is None:
        return NO_ROLES
    return _roles_of_person(person, on, user_id=user.pk)


def _roles_of_person(person, on, *, user_id: int | None) -> Roles:
    """Every role this person holds on ``on`` (today by default)."""
    from community.models import BoardSeat, OfficeHolding, Ownership, RoleAssignment
    from core.scoping import system_access

    with system_access("policy: compute roles"):
        spans = dict(
            Ownership.objects.filter(person=person)
            .active(on)
            .values_list("lot_id", "lot__record_spans")
        )
        lots = frozenset(spans)
        since, moments = _continuous_ownership_starts(person, lots)
        groups = set()
        if lots:
            groups.add(OWNER)
        seats = list(
            BoardSeat.objects.filter(person=person).active(on).values_list("term_start", flat=True)
        )
        if seats:
            groups.add(BOARD)
        granted = list(
            RoleAssignment.objects.filter(person=person)
            .active(on)
            .values_list("role", "start_date")
        )
        groups.update(role for role, _start in granted)
        held = list(
            OfficeHolding.objects.filter(person=person)
            .active(on)
            .values_list("office", "start_date")
        )
        offices = frozenset(office for office, _start in held)
        contacts = _account_contacts(person, on)
        former = _former_ownerships(person, lots | frozenset(contacts["account"]), on)
        former_moments = _former_moments(person, former["periods"]) if former["periods"] else ()
        contact_days = {(k, v) for k, v in contacts["since"].items() if k not in lots}
        if contact_days:
            # The buyer's household members and view-only contacts split the
            # sale day where the buyer does (0.109.0 review EXP-003).
            moments.update(_buyer_recorded_moments(contact_days, last=True, late=True))
        spans = {k: v for k, v in {**spans, **contacts["spans"], **former["spans"]}.items() if v}
        kept, barred = _changed_sale_spans(person, spans) if spans else ((), ())
        committees = _committees(person, on) if (lots or BOARD in groups) else {}
    if contacts["authorized"]:
        groups.add(AUTHORIZED)
    if contacts["view_only"]:
        groups.add(VIEW_ONLY)
    if contacts["tenant"]:
        groups.add(TENANT)
    if former["periods"]:
        groups.add(FORMER_OWNER)
    if committees:
        groups.add(COMMITTEE_MEMBER)
    contact_since = {k: v for k, v in contacts["since"].items() if k not in lots}
    return Roles(
        frozenset(groups),
        lots,
        person.pk,
        offices,
        tuple(sorted(since.items())),
        account_lot_ids=lots | frozenset(contacts["account"]),
        contact_since=tuple(sorted(contact_since.items())),
        tenant_lot_ids=frozenset(contacts["tenant"]),
        authorized_lot_ids=frozenset(contacts["authorized"]),
        former_periods=tuple(sorted(former["periods"])),
        former_account_ids=frozenset(former["accounts"]),
        era_moments=tuple(sorted((lot, day, at) for (lot, day), at in moments.items())),
        former_moments=former_moments,
        kept_spans=kept,
        barred_spans=barred,
        user_id=user_id,
        committee_ids=frozenset(committees),
        chair_committee_ids=frozenset(k for k, v in committees.items() if v == "chair"),
        volunteer_since=max(
            [
                *seats,
                *(start for _office, start in held),
                *(start for role, start in granted if role == ARC_REVIEWER),
            ],
            default=None,
        ),
    )


def _committees(person, on) -> dict[int, str]:
    """Active committee memberships: committee id -> role. Only counted while
    the person owns a lot or sits on the board (a seller leaves with the lot)."""
    from governance.models import CommitteeMembership

    rows = (
        CommitteeMembership.objects.filter(person=person, committee__active=True)
        .active(on)
        .values_list("committee_id", "role")
    )
    return dict(rows)


def serving_committee_people(committee_id, on=None) -> set[int]:
    """Person ids of a committee's active members who still count as members
    here: they own a lot or sit on the board, the same rule ``roles_for``
    applies. For mail lists and audience counts, so a seller whose row is
    still open gets no committee mail (#706). The caller holds scope access."""
    from community.models import BoardSeat, Ownership
    from governance.models import CommitteeMembership

    ids = set(
        CommitteeMembership.objects.filter(committee_id=committee_id, committee__active=True)
        .active(on)
        .values_list("person_id", flat=True)
    )
    if not ids:
        return ids
    owners = set(
        Ownership.objects.filter(person_id__in=ids).active(on).values_list("person_id", flat=True)
    )
    board = set(
        BoardSeat.objects.filter(person_id__in=ids).active(on).values_list("person_id", flat=True)
    )
    return ids & (owners | board)


def _account_contacts(person, on) -> dict:
    """Lots where this person is an account contact or tenant, by kind."""
    from django.db.models import Q

    from community.models import AccountContact, ContactKind, today

    on = on or today()
    out = {"authorized": set(), "view_only": set(), "tenant": set(), "account": set()}
    out |= {"since": {}, "spans": {}}
    rows = (
        AccountContact.objects.filter(person=person)
        .active(on)
        # Open on ``on``: a sale recorded ahead closes the account on its
        # date, and the contacts keep their roles until then (CodeRabbit sweep).
        .filter(Q(account__closed_on__isnull=True) | Q(account__closed_on__gt=on))
        .values_list("kind", "account__lot_id", "account__opened_on", "account__lot__record_spans")
    )
    for kind, lot_id, opened_on, spans in rows:
        if kind == ContactKind.TENANT:
            out["tenant"].add(lot_id)
            continue
        out["authorized" if kind == ContactKind.AUTHORIZED else "view_only"].add(lot_id)
        out["account"].add(lot_id)
        out["spans"][lot_id] = spans
        out["since"][lot_id] = min(opened_on, out["since"].get(lot_id, opened_on))
    return out


def _former_ownerships(person, current_lots, on) -> dict:
    """Ended ownerships of lots this person no longer sees: read-only history."""
    from community.models import Ownership

    on = on or timezone.localdate()
    periods, accounts, home_spans = set(), set(), {}
    for lot_id, start, end, account_id, spans in Ownership.objects.filter(
        person=person, end_date__isnull=False, end_date__lte=on
    ).values_list("lot_id", "start_date", "end_date", "account_id", "lot__record_spans"):
        if lot_id in current_lots:
            continue
        periods.add((lot_id, start, end))
        home_spans[lot_id] = spans
        if account_id:
            accounts.add(account_id)
    return {"periods": periods, "accounts": accounts, "spans": home_spans}


def _changed_sale_spans(person, spans_by_lot: dict) -> tuple[tuple, tuple]:
    """(kept, barred): the ``Lot.record_spans`` of these homes, split by whether this
    person was an owner on record then (D-SALE-CHANGED-ERA): a co-owner who had left, or
    was not added yet, was not. A household member or contact of that account is neither:
    the dates decide for them. Three queries, only for a home whose sale was changed."""
    from community.models import AccountContact, Ownership

    own: dict[int, list[tuple]] = {}
    for pk, account_id, created, end in Ownership.objects.filter(
        person=person, lot_id__in=spans_by_lot
    ).values_list("pk", "account_id", "created_at", "end_date"):
        own.setdefault(account_id, []).append((pk, created, end))
    ends: dict[int, list[tuple]] = {}
    for pk, made, end in (
        Ownership.history.filter(id__in=[row[0] for rows in own.values() for row in rows])
        .order_by("history_date", "history_id")
        .values_list("id", "history_date", "end_date")
    ):
        ends.setdefault(pk, []).append((made, end))
    household = set(
        AccountContact.objects.filter(person=person, account__lot_id__in=spans_by_lot).values_list(
            "account_id", flat=True
        )
    )
    kept, barred = [], []
    for lot_id, spans in spans_by_lot.items():
        for account_id, first, until in read_spans(spans):
            theirs = sorted(
                _deed_within(created, end, ends.get(pk, []), first, until)
                for pk, created, end in own.get(account_id, [])
            )
            reached = first
            for start, stop in theirs:
                if start >= stop or stop <= reached:
                    continue
                if start > reached and account_id not in household:
                    barred.append((lot_id, reached, start))
                kept.append((lot_id, max(start, reached), stop))
                reached = stop
            if reached < until and account_id not in household:
                barred.append((lot_id, reached, until))
    return tuple(sorted(kept)), tuple(sorted(barred))


def _deed_within(created, end, history: list[tuple], first, until) -> tuple:
    """(from, until) of the part of a time before a changed sale in which this ownership
    was on record: from when it was recorded, to its end as the portal knew it then. The
    end the changed sale gave it later says nothing about that time."""
    known, since = (None, None) if history else (end, None)
    for made, value in history:
        if made >= until:
            break
        if value != known:
            known, since = value, made
    stop = until
    if known is not None:
        # The end date is no longer theirs; one recorded late counts from its recording.
        over = datetime.datetime.combine(
            known, datetime.time.min, tzinfo=timezone.get_current_timezone()
        )
        stop = min(until, max(over, since or over))
    return max(first, created), stop


def read_spans(spans) -> list[tuple[int, datetime.datetime, datetime.datetime]]:
    """``Lot.record_spans`` as (account id, from, until)."""
    return [
        (
            s["account"],
            datetime.datetime.fromisoformat(s["from"]),
            datetime.datetime.fromisoformat(s["until"]),
        )
        for s in spans or []
    ]


def _continuous_ownership_starts(person, lots) -> tuple[dict, dict]:
    """For each currently owned lot, when this person's *unbroken* ownership
    began, and when that start was recorded (for the sale-day split).

    Re-recording an ownership (adding a spouse, a deed into a trust) ends one
    record and starts another the same day; the owner's history must not
    disappear because of it (re-audit of the 2026-11 review).
    """
    from django.db.models import Q

    from community.models import Ownership

    since: dict[int, datetime.date] = {}
    moments: dict[tuple[int, datetime.date], datetime.datetime] = {}
    if not lots:
        return since, moments
    periods: dict[int, list[tuple]] = {}
    others_ended: set[tuple[int, datetime.date]] = set()
    # A sale called off never happened: nobody's time begins or ends with it.
    rows = Ownership.objects.filter(
        Q(person=person) | Q(end_date__isnull=False),
        Q(account=None) | Q(account__called_off_at=None),
        lot_id__in=lots,
    )
    for person_id, lot_id, start, end, created in rows.values_list(
        "person_id", "lot_id", "start_date", "end_date", "created_at"
    ):
        if person_id == person.pk:
            periods.setdefault(lot_id, []).append((start, end, created))
        else:
            others_ended.add((lot_id, end))
    for lot_id, spans in periods.items():
        spans.sort(key=lambda p: p[0], reverse=True)  # newest first
        start, created = spans[0][0], spans[0][2]
        for earlier_start, earlier_end, earlier_created in spans[1:]:
            if earlier_end is None or earlier_end >= start - datetime.timedelta(days=1):
                start, created = min(start, earlier_start), earlier_created
            else:
                break
        since[lot_id] = start
        # Where a seller's ownership ended that day, the buyer's time begins
        # at the moment the sale was recorded: on the day itself (EXP-002) or,
        # recorded late, days after the deed's date: until then the portal
        # dealt with the seller as the owner, and what they filed stays theirs
        # (D-SALE-RECORDED-LATE). Recorded ahead: the buyer's whole day.
        if (lot_id, start) in others_ended and timezone.localtime(created).date() >= start:
            moments[(lot_id, start)] = created
    return since, moments


def _former_moments(person, periods) -> tuple:
    """(lot, start, end, began, ended) for each former period: where its first
    and its last day split. ``began`` is when this owner was recorded, on a
    day somebody else sold on (None: the whole day is theirs, as it is for a
    home's first owner). ``ended`` is when the next owner was recorded on that
    day, however the two steps were entered (0.109.0 review EXP-004/BUG-005),
    or else when this end was. Each period has its own two moments: a home can
    be sold twice in one day (#512). Two queries, only for former owners."""
    from django.db.models import Q

    from community.models import Ownership

    recorded: dict[tuple, list[datetime.datetime]] = {}
    for lot_id, start, end, made in (
        Ownership.history.filter(person_id=person.pk, end_date__isnull=False)
        .order_by("history_date", "history_id")
        .values_list("lot_id", "start_date", "end_date", "history_date")
    ):
        recorded.setdefault((lot_id, start, end), []).append(made)
    days = {day for _lot, start, end in periods for day in (start, end)}
    rows: dict[int, list[tuple]] = {}
    for row in (
        Ownership.objects.filter(lot_id__in={lot for lot, _start, _end in periods})
        .filter(Q(start_date__in=days) | Q(end_date__in=days))
        .values_list(
            "lot_id",
            "person_id",
            "account_id",
            "start_date",
            "end_date",
            "created_at",
            "account__called_off_at",
        )
    ):
        rows.setdefault(row[0], []).append(row[1:])
    out = []
    for lot_id, start, end in sorted(periods):
        near = rows.get(lot_id, [])
        own = [r for r in near if (r[0], r[2], r[3]) == (person.pk, start, end)]
        account, created = own[0][1], own[0][4]
        if own[0][5] is not None:
            # Their sale was called off: nothing by the dates, only what came while
            # they were on record (``kept_spans``).
            out.append((lot_id, start, end, None, None))
            continue
        # An end recorded with a sale since called off was taken back with it.
        off = max((r[5] for r in near if r[5] is not None), default=None)
        near = [r for r in near if r[5] is None]
        began = None
        # Recorded on the day or, late, after it: their time began when they
        # were recorded (D-SALE-RECORDED-LATE).
        if timezone.localtime(created).date() >= start and any(
            r[3] == start and (r[2] < start or (r[1] != account and r[4] < created)) for r in near
        ):
            began = created
        after = [
            r[4]
            for r in near
            if r[2] == end and (start < end or (r[1] != account and r[4] > created))
        ]
        buyers = [at for at in after if timezone.localtime(at).date() == end]
        at = min(buyers, default=None)
        if at is None:
            # Not recorded on the day itself: when this end was recorded, or the next
            # owner if that came first (a deed date corrected later moves nothing).
            ends = recorded.get((lot_id, start, end), [])
            ended = next((e for e in ends if off is None or e > off), next(iter(ends), None))
            at = min([*after, ended]) if ended is not None else None
        out.append((lot_id, start, end, began, _era_end(end, at) if at is not None else None))
    return tuple(out)


def sale_day_split(
    lot_id: int, day: datetime.date, *, last: bool = False
) -> datetime.datetime | None:
    """When the sale of a home on ``day`` was recorded, if on the day itself:
    before it the day is the seller's, from it the buyer's. With no buyer
    recorded that day, when the seller's end was recorded (as
    ``_former_moments``). None when no ownership ended on ``day``. ``last``: for a home
    sold twice that day, when the sale to the owner who stayed was recorded."""
    from django.db.models import Min

    from community.models import Ownership

    split = _buyer_recorded_moments({(lot_id, day)}, last=last).get((lot_id, day))
    if split is not None:
        return split
    rows = Ownership.objects.filter(lot_id=lot_id, end_date=day).values_list(
        "pk", "account__called_off_at"
    )
    ended = [pk for pk, off in rows if off is None]
    made = Ownership.history.filter(id__in=ended, end_date=day)
    if off := max((off for _pk, off in rows if off is not None), default=None):
        made = made.filter(history_date__gt=off)
    at = made.aggregate(at=Min("history_date"))["at"]
    return _split_moment(day, at) if at is not None else None


def _buyer_recorded_moments(days, *, last: bool = False, late: bool = False) -> dict:
    """(lot, day) -> when the first ownership starting that day was recorded
    (``last``: the first of those that outlast the day, for a home sold twice
    on it), for days some other ownership of the lot ended on (a sale) and the buyer
    was recorded on the day itself. A later change of the deed that day that keeps the
    buyer's account moves nothing: the first moment on that account counts (#597). One query."""
    from django.db.models import Q

    from community.models import Ownership

    if not days:
        return {}
    lots = {lot for lot, _day in days}
    rows = Ownership.objects.filter(lot_id__in=lots).filter(
        Q(start_date__in={d for _l, d in days}) | Q(end_date__in={d for _l, d in days}),
        Q(account=None) | Q(account__called_off_at=None),
    )
    starts: dict[tuple, datetime.datetime] = {}
    ended: set[tuple] = set()
    found = list(rows.values_list("lot_id", "start_date", "end_date", "created_at", "account_id"))
    stayed = {
        (lot, start, account)
        for lot, start, end, _created, account in found
        if account is not None and end != start
    }
    for lot_id, start, end, created, account_id in found:
        # Not the owner this contact came with, unless their account went on.
        sold_at_once = last and end == start and (lot_id, start, account_id) not in stayed
        on = timezone.localtime(created).date()
        # ``late``: also a sale recorded days after the deed's date (whose
        # records these are: D-SALE-RECORDED-LATE).
        if (lot_id, start) in days and (on == start or (late and on > start)) and not sold_at_once:
            key = (lot_id, start)
            starts[key] = min(created, starts.get(key, created))
        if end is not None and (lot_id, end) in days:
            ended.add((lot_id, end))
    return {key: at for key, at in starts.items() if key in ended}


def _split_moment(day: datetime.date, recorded: datetime.datetime) -> datetime.datetime:
    """Where ``day`` splits between seller and buyer: the moment the change was
    recorded, kept within that day (recorded ahead: midnight, the buyer's whole
    day; recorded afterwards: the end of the day, the seller's whole day)."""
    tz = timezone.get_current_timezone()
    first = datetime.datetime.combine(day, datetime.time.min, tzinfo=tz)
    last = first + datetime.timedelta(days=1)
    return min(max(recorded, first), last)


def _era_end(day: datetime.date, recorded: datetime.datetime) -> datetime.datetime:
    """Where a seller's time on record ends: the moment the sale was recorded,
    never before the day of the deed (recorded ahead: midnight, the buyer's
    whole day). Recorded late, days after the deed's date, it is that later
    moment: the seller was the owner on record until then, and what they filed
    in those days stays theirs (D-SALE-RECORDED-LATE)."""
    first = datetime.datetime.combine(
        day, datetime.time.min, tzinfo=timezone.get_current_timezone()
    )
    return max(recorded, first)


def refused_while_switched(action: str) -> bool:
    """Demo mode (D97; review fixes 0.45.0), deny by default: while a board
    member views the POC as a demo persona, no operations permission holds:
    every ``system.*`` action and every action only sysadmins hold (server
    tasks, restore, updates, keys, status, and any added later)."""
    return action.startswith("system.") or PERMISSIONS[action] <= {SYSADMIN}


# A narrow grant for one step (owner 2026-12-12): inside ``granted_for`` one
# login may do the listed actions, and only those, whatever its roles. Used
# only by code paths that checked their own, narrower permission first
# (an ARC reviewer mailing an ARC decision letter: comms.document_send).
GRANTABLE = frozenset({"mail.print", "invoice.enter", "vendor.manage"})
_GRANT: contextvars.ContextVar[tuple[int, frozenset[str]] | None] = contextvars.ContextVar(
    "policy_grant", default=None
)


@contextlib.contextmanager
def granted_for(user, actions, *, because: str):
    """Let ``user`` do ``actions`` (a subset of ``GRANTABLE``) for the
    duration of the block. ``because`` names the step (for readers); the
    step's own audit names the person."""
    actions = frozenset(actions)
    if not actions or not actions <= GRANTABLE or not because:
        raise ValueError("Grant only GRANTABLE actions, with a reason.")
    if user is SYSTEM or getattr(user, "pk", None) is None:
        raise ValueError("A grant is for one signed-in login.")
    if _GRANT.get() is not None:
        raise ValueError("Grants do not nest.")
    token = _GRANT.set((user.pk, actions))
    try:
        yield
    finally:
        _GRANT.reset(token)


def _granted(user, action) -> bool:
    grant = _GRANT.get()
    return (
        grant is not None
        and action in grant[1]
        and user is not SYSTEM
        and getattr(user, "pk", None) == grant[0]
    )


def _check(user, action, on=None, *, matter=None, since=None, second=None):
    """(allowed, board permissions fallback reason or "", narrowed refusal)."""
    if action not in PERMISSIONS:
        raise KeyError(f"Unknown action {action!r}; add it to core.policy.PERMISSIONS")
    if user is SYSTEM:
        return True, "", False
    if refused_while_switched(action):
        from core import demo_mode

        if demo_mode.current() is not None:
            return False, "", False
    if _granted(user, action):
        return True, "", False
    roles = roles_for(user, on)
    through = PERMISSIONS[action] & roles.groups
    if not through:
        return False, "", False
    if through == {BOARD}:
        # Board permissions (D170): the board may narrow its own actions
        # to certain offices; held through another role, nothing changes.
        from core import board_matrix

        ok, reason = board_matrix.decide(
            user, roles, action, matter=matter, since=since, second=second
        )
        return ok, reason, not ok
    return True, "", False


def can(
    user,
    action: str,
    on: datetime.date | None = None,
    *,
    matter=None,
    since=None,
    second: bool | None = None,
) -> bool:
    """Whether ``user`` may perform ``action``. ``matter`` (the record acted
    on), ``since`` (when it started waiting) and ``second`` (a second
    approval) let the board permissions' fallback judge (core.board_matrix)."""
    return _check(user, action, on, matter=matter, since=since, second=second)[0]


def require(
    user,
    action: str,
    *,
    matter=None,
    since=None,
    second: bool | None = None,
    request=None,
) -> None:
    """Raise PermissionDenied (HTTP 403) unless ``user`` may perform ``action``.
    Using the board permissions' fallback is audited (ids only)."""
    ok, reason, narrowed = _check(user, action, matter=matter, since=since, second=second)
    if ok:
        if reason:
            from core import board_matrix

            board_matrix.audit_fallback(user, action, reason, matter=matter, request=request)
        return
    if narrowed:
        from core import board_matrix

        board_matrix.audit_refused(user, action, matter=matter, request=request)
        raise board_matrix.NarrowedError(board_matrix.refusal(action, user))
    raise PermissionDenied(action)


def is_sysadmin(user) -> bool:
    return user is not SYSTEM and roles_for(user).has(SYSADMIN)


def _people_by_group() -> dict[str, set[int]]:
    """Everyone holding each group, in three queries (optimization A2), read
    once per page (core.request_cache: a form sent always reads them)."""
    from core import request_cache

    found = request_cache.remember("policy.people_by_group", _read_people_by_group)
    return {group: set(people) for group, people in found.items()}


def _read_people_by_group() -> dict[str, set[int]]:
    from community.models import BoardSeat, Ownership, RoleAssignment
    from core.scoping import system_access

    out: dict[str, set[int]] = {}
    with system_access("policy: coverage"):
        out[BOARD] = set(BoardSeat.objects.active().values_list("person_id", flat=True))
        out[OWNER] = set(Ownership.objects.active().values_list("person_id", flat=True))
        for role, person_id in (
            RoleAssignment.objects.active()
            .filter(role__in=[ARC_REVIEWER, AUDITOR, SYSADMIN, MANAGER])
            .values_list("role", "person_id")
        ):
            out.setdefault(role, set()).add(person_id)
    return out


def people_able_to(action: str, by_group: dict[str, set[int]] | None = None) -> set[int]:
    """Person IDs who can currently perform ``action``."""
    by_group = by_group if by_group is not None else _people_by_group()
    groups = PERMISSIONS[action] & {BOARD, OWNER, ARC_REVIEWER, AUDITOR, SYSADMIN, MANAGER}
    people: set[int] = set()
    for group in groups:
        found = by_group.get(group, set())
        if group == BOARD and groups == {BOARD}:
            # Board permissions (D170): an action narrowed to offices.
            from core import board_matrix

            found = board_matrix.able_people(action, set(found))
        people |= found
    return people


def thinly_covered_actions(minimum: int = 2) -> dict[str, int]:
    """Actions fewer than ``minimum`` people can perform (decision D4 warning).

    Owner-only actions are excluded: they concern one's own lot. From step 5
    on, only people with MFA enrolled count.
    """
    from core.policy_mfa import people_with_mfa

    with_mfa = people_with_mfa()
    by_group = _people_by_group()
    result = {}
    for action, groups in PERMISSIONS.items():
        if groups & SELF_SERVICE:
            continue  # owner/resident actions concern one's own lot or records
        able = people_able_to(action, by_group)
        if with_mfa is not None:
            able &= with_mfa
        if len(able) < minimum:
            result[action] = len(able)
    return result
