"""Who can do what (D113): a live map of the permission table.

Everything that says *who* is read from ``core.policy.PERMISSIONS`` at the
moment of the request, never copied: adding or changing an action there
changes the map. This module adds only what a table of role groups cannot
say by itself:

* ``AREAS``: a plain-English label and an area for every policy action (a
  test fails when an action has none, so the map is never silently
  incomplete);
* the extra rules the code enforces on top of the table, each tied to the
  policy action it narrows: own-matter refusal (``core.conflicts``), "never
  whoever did the previous step", the two-person thresholds read from the
  governing rules as they stand today, and the fresh passkey or
  authenticator check (``core.fresh_mfa``).

Offices (president, treasurer...) grant nothing extra by default; an action
the board narrowed to certain offices (Board permissions, D170,
``core.board_matrix``) carries a note naming them.
"""

from __future__ import annotations

from dataclasses import dataclass

from core import policy
from core.money import format_cents

# --- Roles (the columns) -------------------------------------------------------------------


@dataclass(frozen=True)
class RoleColumn:
    key: str  # the policy group
    label: str
    blurb: str
    resident: bool  # shown on the simplified page everyone sees


ROLE_COLUMNS: tuple[RoleColumn, ...] = (
    RoleColumn(policy.OWNER, "Owner", "On the deed of a home.", True),
    RoleColumn(
        policy.AUTHORIZED,
        "Household member",
        "Added to an account by the board; may act for it.",
        True,
    ),
    RoleColumn(policy.VIEW_ONLY, "View-only contact", "Sees the account; cannot act.", True),
    RoleColumn(policy.TENANT, "Tenant", "Community pages and their own requests.", True),
    RoleColumn(
        policy.FORMER_OWNER,
        "Former owner",
        "Read-only history of their own time as an owner.",
        True,
    ),
    RoleColumn(
        policy.COMMITTEE_MEMBER,
        "Committee member",
        "Works in the committees they belong to; no board or staff power.",
        False,
    ),
    RoleColumn(
        policy.ARC_REVIEWER, "ARC reviewer", "An owner volunteer on the review committee.", False
    ),
    RoleColumn(policy.BOARD, "Board member", "An active board seat.", False),
    RoleColumn(
        policy.MANAGER, "Manager", "Management-company staff: data entry, never decisions.", False
    ),
    RoleColumn(policy.AUDITOR, "Auditor", "Reads the books and records; changes nothing.", False),
    RoleColumn(
        policy.SYSADMIN, "Sysadmin", "Runs the server; sees no owner data by the role.", False
    ),
)
ROLES = {r.key: r for r in ROLE_COLUMNS}
RESIDENT_ROLES = tuple(r.key for r in ROLE_COLUMNS if r.resident)

# --- Actions: area and plain label ---------------------------------------------------------

AREAS: tuple[tuple[str, dict[str, str]], ...] = (
    (
        "My home and account",
        {
            "lot.view_own": "See your own home and its account",
            "ledger.view_own": "See your own account: charges, payments and balance",
            "history.view_own": "See your own records from your time as an owner",
            "payments.pay": "Pay your account online",
            "account.request_change": "Ask to add or remove people on your account or deed",
            "coowner.invite": "Invite the other owner of your home by email",
            "owner_setup.use": "Use the owner setup steps after signing up",
            "sms.opt_in": "Choose to get text alerts",
            "sms.payment_texts": "Choose texts about payments and what is due",
            "budget.view_owner": "See the budget",
            "insights.view_owner": "See where the association's money stands",
            "reserves.view_summary": "See the reserve plan summary",
            "capital_project.view_summary": "See the summary of capital projects",
            "payment_plan.acknowledge": "Accept your own payment plan",
        },
    ),
    (
        "Community pages",
        {
            "announcement.view": "Read announcements",
            "calendar.view": "See the calendar",
            "document.view_owner": "Open the community documents",
            "meeting.view": "See meetings and agendas",
            "meetings.archive": "Read published agendas and minutes",
            "agenda.request_topic": "Ask the board to put a topic on a meeting's agenda",
            "resolution.view": "Read resolutions and policies",
            "board_committees.view": "See who is on the board and the committees",
            "community.overview": "Open Our community (what is going on)",
            "directory.view": "Use the neighbor directory",
            "lot_map.manage": "Name the streets on the lot map",
            "reservation.view": "See common-area bookings",
            "help.view": "Read the help pages",
            "help.checklist": "Use the getting-started checklist",
            "guide.owners": "Read the illustrated guide for owners and residents",
            "assistant.ask": "Ask the help assistant a question",
            "assistant.review": "See the questions asked of the help assistant (no names)",
            "connector.use": "Connect Claude to read the portal as yourself (board members)",
            "community_guide.view": "Read the Community guide (trash day, utilities, who to call)",
            "community_guide.edit": "Fill in the Community guide and its questions and answers",
            "guide.board": "Read the illustrated guide for board members",
            "guide.manager": "Read the illustrated guide for the manager",
            "guide.arc": "Read the illustrated guide for ARC reviewers",
            "guide.auditor": "Read the illustrated guide for the auditor",
            "guide.sysadmin": "Read the illustrated guide for the system administrator",
            "rolemap.view_simple": "See the simplified Who can do what page",
            "event.rsvp": "Answer an event RSVP or volunteer sign-up",
            "event.bring": "Sign up to bring something to an event",
            "vendor_review.view": "Read neighbors' reviews of businesses they hired",
            "vendor_review.report": "Report a review to the board",
            "vendor_review.write": "Write a review of a business you hired",
            "volunteer.view": "See volunteer activities, their turns and shifts",
            "volunteer.take_part": "Volunteer: take a turn or a shift, answer a call for help",
        },
    ),
    (
        "Requests and maintenance",
        {
            "request.submit": "Send a request to the board",
            "request.view_own": "Read your own requests",
            "request.manage": "Work owner requests (assign, reply, close)",
            "followup.view": "See follow-up dates on requests and cases",
            "workorder.manage": "Create and manage work orders",
            "inspection.menu": "Open Inspections & upkeep from the menu",
            "inspection.status": "See when the common areas were last inspected",
            "inspection.view": "See inspections and findings (facilities committee: its plans)",
            "inspection.record": "Record inspections with photos (facilities committee: its plans)",
            "inspection.plan_manage": "Set up inspection and upkeep plans",
            "inspection.finding_close": "Close a finding without work",
            "records_request.submit": "Ask to see association records",
            "records_request.manage": "Handle records requests",
            "resale.request": "Ask for a resale certificate",
            "resale.manage": "Prepare and issue resale certificates",
            "reservation.request": "Request a common-area booking",
            "reservation.manage": "Confirm, change or cancel bookings",
            "reservation.configure": "Set the common areas and their booking rules",
        },
    ),
    (
        "Architectural review",
        {
            "arc.submit": "Submit an architectural request for your home",
            "arc.view_all": "Read every architectural request",
            "arc.intake": "Check an architectural request is complete and start review",
            "arc.paper_confirm": "Confirm what an emailed paper ARC form shows before it counts",
            "arc.letter_mail": "Mail an ARC decision letter through the print-and-mail service",
            "arc.decide": "Decide an architectural request (approve, deny, conditions)",
            "arc.appeal_decide": "Decide an appeal of an architectural decision",
            "arc.configure": "Set the review rules and deadlines",
        },
    ),
    (
        "Violations",
        {
            "violation.view_all": "See every violation",
            "violation.manage": "Record violations and send notices",
            "violation.decide": "Uphold, dismiss or mark a violation cured",
        },
    ),
    (
        "Voting and surveys",
        {
            "vote.view": "See votes and elections",
            "vote.cast": "Cast your home's vote",
            "vote.manage": "Create and run votes and elections",
            "election.history": "See an election's history (counts, never how a home voted)",
            "agenda.view": "See the board agenda, private items included",
            "agenda.prepare": "Add agenda items, draft motions and order a meeting's agenda",
            "agenda.send": "Send an agenda item for board approval",
            "agenda.decide": "Vote on or sign a board decision, or record a meeting's votes",
            "meeting.check_in": "Vote at a live board meeting from the live page on your own "
            "device (confirm it's you first when your sign-in won't last the meeting)",
            "meeting.arrive": "Check in at a meeting with its QR code (I'm here)",
            "meeting.walk_in": "Add a walk-in to a meeting's attendance by hand",
            "meeting.action_items": "Turn a meeting note into an action item and mark it done",
            "agenda.publish": "Publish agendas and minutes, and accept owners' topics",
            "vote.turnout": "See live turnout and who has voted (never the choices)",
            "survey.view": "See surveys",
            "survey.respond": "Answer a survey",
            "survey.manage": "Create and run any survey",
            "survey.committee_manage": "Run surveys for your own committee",
            "vendor_review.queue": "See the vendor review moderation queue",
            "vendor_review.moderate": "Approve, decline or hide a vendor review",
            "vendor_review.merge": "Merge duplicate vendors in the community directory",
            "vendor_review.manage": "Edit community vendors, link and set trades",
            "volunteer.run": "Run your committee's volunteer activities (set up, assign, cover)",
            "volunteer.view_all": "See who volunteers, the gaps and the work done log",
            "volunteer.terms_adopt": "Adopt a new version of the volunteer terms",
        },
    ),
    (
        "Meetings, records and announcements",
        {
            "announcement.publish": "Publish announcements",
            "inbox.view": "Read the association Inbox (ARC reviewers: the ARC tab only)",
            "inbox.act": "Sort Inbox email: add to an item, make a new item, link, file",
            "inbox.junk": "Block a sender and delete junk (Other email, bulk mail in Filed)",
            "inbox.file_many": "Select several Inbox emails and file them under one item",
            "inbox.purge": "Purge stored original emails older than a chosen age",
            "inbox.purge_approve": "Approve another board member's purge of original emails",
            "inbox.save_address_propose": "Save an emailed address for a person (never own "
            "household; they and the board are told)",
            "inbox.save_address_approve": "Approve saving an address proposed before 0.71.0",
            "inbox.configure": "Keep the topic addresses, block list and inbox settings",
            "inbox.claim": "Say you're handling an Inbox email, or take one over with a note",
            "inbox.snooze": "Snooze an Inbox email until a date",
            "inbox.follow_up": "Set a follow-up reminder on an Inbox email for yourself",
            "inbox.saved_reply_use": "Use the board's saved replies in a message box",
            "inbox.digest": "Get the daily Inbox email (each turns it off for their login)",
            "thread.recipients": "Reply to several people on a thread, outside addresses "
            "included (they get the text by email)",
            "thread.recipients_notices": "Add people to an ARC request's or a notice's "
            "conversation",
            "thread.discard": "Discard an outside or added person's message as spam or phishing",
            "thread.anonymous": "Turn Anonymous mode on or off on a thread (owners see "
            '"Another Homeowner")',
            "letter.manage": "Prepare the Annual Board Letter (facts, draft, signer)",
            "letter.approve": "Approve another board member's Annual Board Letter",
            "letter.sign": "Sign and publish the Annual Board Letter (the signer)",
            "faq.manage": "Edit the frequently asked questions",
            "calendar.manage": "Add and cancel calendar events",
            "event.rsvp_manage": "Set up event RSVPs and volunteer slots",
            "event.rsvp_names": "See who answered an RSVP",
            "task.manage": "Manage recurring deadlines and board tasks",
            "document.view_board": "Open board-only documents",
            "document.add": "Add any document and be shown where it belongs",
            "document.manage": "Add and organize documents",
            "document.goes_with_home": "Decide which home documents go to the next owner",
            "esign.view": "See documents sent for signature",
            "esign.send": "Send a document for signature",
            "esign.sign": "Sign a document sent to you",
            "esign.verify": "Check a signed document",
            "letters.view": "See the board's letters to outside people and companies",
            "letters.write": "Write and change a board letter, send it for signing",
            "letters.agree": "Agree another board member's wording of a board letter",
            "document.access_history": "See who opened a document",
            "meeting.manage": "Plan meetings, notices and minutes",
            "calendar.plan": "Confirm the year's base calendar of meetings and deadlines",
            "meeting.view_executive": "See executive sessions, their minutes and packets",
            "meeting.packet_build": "Build a meeting packet",
            "minutes.adopt": "Record that the board approved minutes",
            "resolution.record": "Record a resolution or written consent",
            "mail.print": "Print and mark paper mail",
            "owner_comms.view": "See owner notices and how each home gets them",
            "comms.view_deliveries": "See each email and letter sent and its delivery status",
            "owner_comms.draft": "Draft an owner notice for the board to approve",
            "owner_comms.approve": "Approve an owner notice (email and paper go out together)",
            "sms.send_urgent": "Send an urgent text alert",
        },
    ),
    (
        "Committees",
        {
            "committee.view": "Open a committee's space",
            "committee.view_all": "Open every committee's space",
            "committee.manage": "Create committees and appoint members",
            "committee.mine": "Open the committees you sit on",
            "committee.sender_propose": "Propose a sender name for your committee's emails",
            "committee.spending_view": "See a committee's budget line and spending",
            "committee.reply": "Answer replies to your committee's emails",
            "social.event_manage": "Create, change and cancel your social committee's events",
            "social.announce": "Announce your social committee's events",
            "social.rsvp_names": "See who answered your social committee's RSVPs",
            "event.bring_for_others": "Add a bring-list line for someone else (shown as yours)",
        },
    ),
    (
        "People, homes and roles",
        {
            "lot.view_all": "See every home and owner",
            "roster.view": "See the roster with accounts and contact details",
            "person.manage": "Add and edit people",
            "person.merge": "Merge two records of the same person, or undo a merge",
            "ownership.manage": "Record ownership and sales",
            "seat.manage": "Seat or end a board member",
            "office.manage": "Record offices (president, treasurer...)",
            "account.manage": "Manage ownership accounts and contacts",
            "account.approve_change": "Approve a request to add or remove an owner or contact",
            "role.arc_reviewer.manage": "Appoint ARC reviewers",
            "role.auditor.manage": "Appoint an auditor",
            "role.manager.manage": "Appoint the manager",
            "retention.manage": "Clear former owners' contact details",
            "access_review.record": "Record the quarterly review of who has access",
            "portal.preview_as_owner": "Preview the portal as one home's owner",
        },
    ),
    (
        "Sign-in and security",
        {
            "invite.send": "Invite someone to sign in",
            "invite.resend": "Re-send an invitation",
            "invite.revoke": "Cancel an invitation",
            "mfa_reset.start": "Start a two-step sign-in reset for someone",
            "mfa_reset.approve": "Approve a two-step sign-in reset",
            "new_method.confirm": "Confirm a new passkey or app of someone with a role",
            "login.suspend": "Suspend a login (a board or staff login: an emergency suspension "
            "that lifts by itself after 24 hours unless confirmed)",
            "login.suspend_confirm": "Confirm another board member's emergency suspension",
            "login.lift": "Lift a login's suspension",
            "login.remove_propose": "Propose removing a login for good, or decline a proposal",
            "login.remove_approve": "Approve removing a login for good",
            "login.suspensions_view": "See suspended and removed logins",
            "account_recovery.cancel": "Cancel a sign-in recovery that looks wrong",
            "account_recovery.shorten_propose": "Propose shortening an account recovery's wait",
            "account_recovery.shorten_approve": "Approve shortening an account recovery's wait",
            "security.view": "See the security level",
            "security.change_level": "Raise or propose lowering the security level",
            "approval_rules.view": "See the approval rules",
            "approval_rules.change": "Make an approval rule stricter, or propose a looser one",
            "delayed.cancel": "Cancel or agree to an action waiting out its notice period",
            "setup_mode.end": "End initial setup mode early",
            "setup_mode.reopen": "Ask to reopen initial setup mode (a second board member agrees)",
            "sole_board.view": "See the steps a sole board member completed alone",
            "sole_board.acknowledge": "Acknowledge the steps a sole board member completed alone",
            "setup_mode.reenter": "Enter initial setup mode again (test site only)",
            "testers.manage": "Keep the Testers list (test site only)",
            "testers.add_person": "Add someone from People as a tester (test site only)",
            "incident.view": "Read incident records",
            "incident.manage": "Declare and work an incident",
            "role.sysadmin.nominate": "Nominate a sysadmin",
            "role.sysadmin.approve": "Approve a sysadmin",
            "role.sysadmin.revoke": "Remove a sysadmin",
            "audit.view_sysadmin_activity": "See what sysadmins did",
            "audit.view_activity": "Read the Activity log (every action, the portal's too)",
        },
    ),
    (
        "Money: bills and payments",
        {
            "invoice.enter": "Enter a vendor invoice",
            "invoice.from_service": "Say how the outside services are paid, and enter their "
            "bills or match their top-ups",
            "automation.stop": "See the automations, and turn one off or decline it",
            "automation.set_tolerances": "Set an automation's tolerance, up to the most the board "
            "approved",
            "invoice.approve": "Approve a vendor invoice",
            "invoice.record_payment": "Record that an invoice was paid",
            "contract.manage": "Record and manage contracts",
            "disbursement.view": "See disbursements (checks and refunds)",
            "disbursement.propose": "Propose a disbursement",
            "disbursement.approve": "Approve a disbursement",
            "disbursement.issue": "Print and record disbursement checks",
            "disbursement.void": "Void a disbursement",
            "register.sign": "Sign the monthly disbursement register (Treasurer)",
            "capital_contribution.view": "See capital contributions on sales",
            "capital_contribution.decide": "Decide a capital contribution exemption",
            "vendor_check.view": "See vendor checks",
            "vendor_check.issue": "Print and record vendor checks",
            "vendor_check.void": "Void a vendor check",
            "reimbursement.submit": "Claim back an expense you paid",
            "reimbursement.menu": "See My reimbursements",
            "reimbursement.view_all": "See every expense claim",
            "reimbursement.approve": "Approve an expense claim",
            "reimbursement.pay": "Pay an approved expense claim",
            "special_assessment.view": "See special assessments",
            "special_assessment.levy": "Levy or cancel a special assessment",
            "capital_project.view": "See capital projects in full",
            "capital_project.manage": "Keep the record of a capital project",
            "capital_project.approve": "Approve a capital project or change order",
            "insurance.view": "See insurance claims",
            "insurance.record": "Record an insurance claim",
            "insurance.decide": "Accept a settlement or close an insurance claim",
        },
    ),
    (
        "Money: owner accounts and collections",
        {
            "ledger.manage": "Record payments and post fees priced by rule by hand",
            "ledger.reassign": "Move a payment or credit to another account",
            "ledger.reverse_charge": "Reverse an owner's charge, or approve a proposed reversal",
            "ledger.propose_reversal": "Propose reversing an owner's charge",
            "ledger.credit_owner": "Credit an owner's account, or approve a proposed credit",
            "ledger.propose_credit": "Propose a credit on an owner's account",
            "late_fee.post": "Charge a late fee",
            "interest.post": "Post interest on an overdue balance",
            "interest.reverse": "Reverse an interest charge",
            "collections.manage": "Work collection cases and letters",
            "collections.refer": "Refer a case to the attorney",
            "collections.carry_over": "Record the collection stage carried over at go-live",
            "statements.opening_send": "Send the opening statements at go-live",
            "statements.send": "Send one home's statement now (email or mail)",
            "payments.double_check": "Review possible double payments after go-live",
            "legal.view": "See legal matters in collections",
            "legal.record": "Record legal matters",
            "legal.post_costs": "Charge legal costs to an owner's account",
            "payment_plan.prepare": "Prepare a payment plan",
            "payment_plan.approve": "Approve a payment plan",
            "writeoff.propose": "Propose writing off an owner's uncollectible charges",
            "writeoff.approve": "Approve or decline a write-off",
            "writeoff.recover": "Record money received for written-off charges",
            "writeoff.apply_credit": "Apply an owner's credit to written-off charges",
            "payments.manage": "Close online-payment problems, refunds and disputes",
            "payments.difference_propose": "Propose closing an explained difference with Stripe",
            "payments.difference_confirm": "Confirm closing an explained difference with Stripe",
            "payments.refund_approve": "Approve a refund of an online payment",
            "letters.manage": "Set letter wording and the resale certificate facts",
        },
    ),
    (
        "Money: books, reports and budget",
        {
            "finance.view": "See finance pages",
            "reports.view": "See reports",
            "statements.view": "See financial statements",
            "accounting.manage": "Record deposits, reconcile and keep the chart of accounts",
            "books.view": "See the books",
            "books.manage": "Add, rename, renumber or retire accounts in the chart of accounts",
            "signers.view": "See who signs on the bank accounts",
            "signers.manage": "Record bank signers added or removed by resolution",
            "controls.view": "See who holds which money duty (segregation of duties)",
            "books.setup": "Set up the books",
            "books.code": "Code bank lines to accounts",
            "books.rules": "Set the bank-line coding rules",
            "books.balance": "Enter statement balances",
            "books.difference": "Note a difference found in reconciling",
            "books.difference_agree": "Agree a money difference",
            "books.waive_late_fee": "Waive a late fee",
            "books.close": "Close a period",
            "books.reopen_request": "Ask to reopen a closed period",
            "books.reopen_approve": "Approve reopening a closed period",
            "books.basis_change": "Propose or agree a change of the reporting basis",
            "books.start_from_history": "Ask or confirm starting the books where the history ends",
            "books.journal_enter": "Enter an adjusting journal entry",
            "books.journal_approve": "Approve an adjusting journal entry",
            "chargeback.propose": "Propose charging a cost to a home's account",
            "chargeback.approve": "Approve charging a cost to a home's account",
            "interfund.view": "See loans between funds",
            "interfund.propose": "Propose a loan between funds",
            "interfund.approve": "Approve a loan between funds",
            "interfund.record": "Record a loan's transfers between the bank accounts",
            "petty_cash.view": "See petty cash",
            "petty_cash.manage": "Set up and replenish petty cash",
            "petty_cash.record": "Record petty cash receipts and counts",
            "payment_slips.print": "Print payment slips for every home",
            "reserves.import": "Upload a reserve study for preview",
            "books.package": "Open the year-end package",
            "tax.view": "See the tax worksheet and 1099 files",
            "budget.manage": "Prepare and adopt the budget",
            "budget.draft": "Draft a budget",
            "budget.adopt": "Adopt or restate a budget by resolution",
            "books.audit_export": "Export the books for an audit",
            "anomaly.view": "See financial anomaly findings",
            "anomaly.run": "Run the financial anomaly checks",
            "anomaly.decide": "Decide on a financial anomaly finding",
            "historic.view": "See historic data from before the portal",
            "historic.upload": "Upload and preview a historic data package",
            "historic.map": "Map historic categories to the accounts",
            "historic.commit": "Import historic data",
            "historic.decide": "Accept or reject a historic data correction",
            "historic.note": "Note an unexplained month-end difference in historic data",
            "insights.view": "See the board's finance insights",
            "insights.flag": "Mark an income account as one-off in the insights",
            "reserves.view": "See the reserve plan in full",
            "reserves.manage": "Change and adopt the reserve plan",
            "bank_feed.view": "See bank lines",
            "bank_feed.connect": "Connect or end a bank connection",
            "bank_feed.sync": "Sync the bank feed",
            "bank_feed.import": "Import bank statement files",
            "bank_feed.match": "Match bank lines to the cash book",
            "bank_feed.request_reversal": "Ask for a statement import to be reversed",
            "bank_feed.reverse_import": "Reverse a statement import",
            "bank_feed.manage_connections": "Add, name or end a bank connection and its key",
            "investments.view": "See the association's investments",
            "investments.manage": "Record investments, interest and redemptions",
            "investments.approve": "Approve a reserve investment purchase",
            "books.reconcile_match": "Match lines in the reconciliation workbench",
            "renewals.view": "See renewals (insurance, certificates, contracts)",
            "renewals.record": "Record a renewal",
            "renewals.decide": "Decide whether a contract renews",
            "records_retention.manage": "Dispose of records past retention, and legal holds",
        },
    ),
    (
        "Vendors",
        {
            "vendor.manage": "Keep the vendor list",
            "vendor.onboarding_invite": "Invite a vendor to onboard",
            "vendor.onboarding_review": "Read vendor onboarding forms",
            "vendor.onboarding_approve": "Approve a vendor",
            "vendor.onboarding_configure": "Set up vendor onboarding",
            "vendor.w9_view": "Open a vendor's W-9",
            "vendor.w9_dispose": "Dispose of a vendor's W-9",
            "compliance.manage": "Manage compliance records",
        },
    ),
    (
        "Settings and features",
        {
            "community.manage_rules": "Change governing rules and run the Setup guide",
            "features.manage": "Switch optional features on and off",
            "branding.manage": "Change the sign-in page picture",
            "clarity.manage": "Switch Microsoft Clarity on or off",
            "site_scheme.manage": "Choose this site's default color scheme",
            "email.usage_limits": "Set the daily and monthly email limits the board is warned at",
            "mail_hold.view": "See the pre-launch message hold and how many messages it held",
            "mail_hold.open": "Open mail to the community (switch the pre-launch message hold off)",
            "mail_hold.close": "Switch the pre-launch message hold back on",
            "analytics.view": "See Site use (page counts, never who)",
            "help.edit": "Add the board's own words to help pages",
            "demo.switch": "View the demo as a test persona (demo mode only)",
            "rolemap.view": "See the full role map",
            "board_permissions.view": "See which board offices may take each board action",
            "board_permissions.change": "Propose or agree to a change of the board permissions",
            "config.export": "Export the community's configuration to a passphrase-locked file",
            "config.import": "Start a new, empty portal from an exported configuration",
        },
    ),
    (
        "Server and operations",
        {
            "system.view_status": "See server status",
            "system.view_tasks": "See the history of server tasks",
            "system.confirm_emergency_sheet": "Confirm the printed emergency sheet is in its "
            "envelope and still right",
            "failed_work.handle": "See what the portal could not finish by itself and run it again",
            "system.helper_insights": "See helper usage counts (Helper insights)",
            "system.signin_insights": "See failed sign-in counts (Sign-in insights)",
            "system.service_costs": "See what the outside services cost and type in fixed prices",
            "system.password_purge": "See who has a password and remove passwords",
            "system.connector_review": "See who has Claude connected and end a connection",
            "system.run_task": "Run server tasks (backup, restore, update)",
            "system.manage_keys": "Enter, test and remove third-party service keys",
            "system.approve_keys": "Approve a Stripe or Teller key change",
        },
    ),
)

AREA_NAMES = tuple(name for name, _ in AREAS)
LABELS: dict[str, str] = {a: label for _, rows in AREAS for a, label in rows.items()}
AREA_OF: dict[str, str] = {a: name for name, rows in AREAS for a in rows}

# --- Extra rules the code enforces ---------------------------------------------------------

# Staff steps on a matter the actor is a party to are refused (core.conflicts,
# D65): the board member, manager or reviewer cannot advance their own home's
# request, case, booking, charge or payment. Each is a staff-only action.
OWN_MATTER_ACTIONS = frozenset(
    {
        "request.manage",
        "workorder.manage",
        "arc.intake",
        "arc.decide",
        "arc.appeal_decide",
        "violation.manage",
        "violation.decide",
        "records_request.manage",
        "resale.manage",
        "reservation.manage",
        "account.manage",
        "account.approve_change",
        "collections.manage",
        "collections.refer",
        "collections.carry_over",
        "statements.send",
        "payments.double_check",
        "legal.record",
        "legal.post_costs",
        "chargeback.propose",
        "chargeback.approve",
        "ledger.manage",
        "ledger.reassign",
        "ledger.reverse_charge",
        "ledger.propose_reversal",
        "late_fee.post",
        "interest.post",
        "interest.reverse",
        "books.waive_late_fee",
        "payments.manage",
        "payments.difference_propose",
        "payments.difference_confirm",
        "payments.refund_approve",
        "payment_plan.prepare",
        "payment_plan.approve",
        "writeoff.propose",
        "writeoff.approve",
        "writeoff.recover",
        "writeoff.apply_credit",
        "disbursement.propose",
        "disbursement.approve",
        "disbursement.issue",
        "disbursement.void",
        "capital_contribution.decide",
        "special_assessment.levy",
        "owner_comms.approve",
        "vendor_review.moderate",
        "person.merge",
        "login.suspend",
        "login.suspend_confirm",
        "login.lift",
        "login.remove_propose",
        "login.remove_approve",
    }
)
# Staff roles for whom the own-matter refusal applies (people with staff powers).
OWN_MATTER_ROLES = frozenset({policy.BOARD, policy.MANAGER, policy.ARC_REVIEWER})

# "Never whoever did the previous step": the step's actor cannot also take the
# next one. action -> text.
PREVIOUS_STEP = {
    "invoice.approve": "not the person who entered, sent in or submitted it",
    "disbursement.approve": "not the person who proposed it",
    "reimbursement.approve": "not the person who claimed",
    "payment_plan.approve": "not the person who prepared it",
    "ledger.reverse_charge": "not the person who proposed it (the manager reverses alone only "
    "an entry they posted the same day)",
    "writeoff.approve": "not the person who proposed it",
    "account.approve_change": "not the requester, nor the person added or removed",
    "role.sysadmin.approve": "not the board member who nominated",
    "mfa_reset.approve": "not the person who started it, nor for your own login or household",
    "new_method.confirm": "never for your own login",
    "books.reopen_approve": "not the board member who asked",
    "books.journal_approve": "not the person who entered it",
    "chargeback.approve": "not the board member who proposed it",
    "payments.difference_confirm": "not the person who proposed closing it",
    "payments.refund_approve": "not the board member who asked for the refund",
    "interfund.approve": "not the board member who proposed it",
    "system.approve_keys": "not the person who entered the change",
    "capital_project.approve": "not the person who entered it",
    "capital_contribution.decide": "not the board member who recorded the transfer",
    "account_recovery.shorten_approve": "not the board member who proposed it",
    "person.merge": "not the board member who proposed the merge or its undo",
    "login.suspend_confirm": "not the person who suspended it, nor for your own login",
    "login.remove_approve": "not the board member who proposed it, nor for your own login",
    "owner_comms.approve": "the one who wrote it may, unless the Approval rules ask for "
    "another board member",
    "login.lift": "at the High security level, a board or staff login's suspension is lifted "
    "by a board member who did not suspend or confirm it",
}

# Always needs a second person.
ALWAYS_SECOND = {
    "seat.manage": "a second board member approves a new seat (after the start-up exception)",
    "books.basis_change": "a second board member agrees a change of the reporting basis",
    "books.start_from_history": "a second board member confirms starting the books from history",
    "books.journal_approve": "a second board member approves an adjusting journal entry",
    "chargeback.approve": "a second board member approves a charge-back to a home's account",
    "payments.difference_confirm": "a second board member confirms closing a difference with "
    "Stripe (alone only in initial setup mode)",
    "interfund.approve": "a second board member approves a loan between funds",
    "payments.refund_approve": "a second board member approves refunding an online payment "
    "(alone only by the approval rule, initial setup mode or as the board's only member)",
    "login.remove_approve": "a second board member approves removing a login (alone only in "
    "initial setup mode)",
}

# Disposing of W-9s and records follows its approval rule (D181; by default
# two board members at High; at Medium and Low one board member, taking
# effect after a 7-day notice to the board, any board member may cancel).
DISPOSAL_ACTIONS = {
    "records_retention.manage": "records",
    "vendor.w9_dispose": "W-9s",
}


def disposal_words() -> str:
    """The records disposal approval rule in force (D181), in words."""
    from core import approval_rules

    key = "records.dispose"
    if approval_rules.needs_second(key):
        return "two board members dispose of {what} (Approval rules)"
    wait = approval_rules.show_value(
        approval_rules.REGISTRY[key], approval_rules.WAIT, approval_rules.wait_hours(key)
    )
    if wait == "none":
        return "one board member disposes of {what} (Approval rules)"
    notice = wait + ("' notice" if wait.endswith("s") else "'s notice")
    return (
        "one board member disposes of {what}, taking effect after " + notice + " to the "
        "board (any board member may cancel; Approval rules)"
    )


# Two-person thresholds, read from the governing rules as they stand today:
# action -> (rule key, wording with {amount}).
THRESHOLD_RULES = {
    "invoice.approve": ("invoice.dual_approval_cents", "2nd approver at {amount} or more"),
    "disbursement.approve": (
        "disbursement.second_approval_cents",
        "2nd approver at {amount} or more",
    ),
    "reimbursement.approve": (
        "reimbursement.second_approval_cents",
        "2nd approver at {amount} or more",
    ),
    "capital_project.approve": (
        "capital.second_approval_cents",
        "2nd approver at {amount} or more",
    ),
    "insurance.decide": ("insurance.second_approval_cents", "2nd approver at {amount} or more"),
}

# The fresh passkey (or authenticator code until a passkey exists) check
# (core.fresh_mfa, D168, owner 2026-12-01): asked ONLY for destructive or
# security-root actions, within the security level's one window (5 minutes
# at High, 30 at Medium and Low, the board may set 1-30). Everything else
# (approvals that need a second person, signing, publishing, voting,
# autopay, routine server tasks) needs only the signed-in session; sign-in
# itself always needs strong authentication. Each entry names the actions
# behind a policy action that ask; core/tests/test_fresh_registry.py checks
# this list against core.fresh_mfa.REGISTRY and the code.
FRESH_MFA_ACTIONS = {
    "system.manage_keys": "every key and connection change on Keys and connections (pins and "
    "switching live payments on included), and showing a key's last four",
    "system.approve_keys": "approving or refusing a key change, and deciding a server task "
    "that changes a server secret, the recovery kit, Ubuntu Pro or removes files",
    "system.run_task": "changing a server secret, making, downloading or restoring a recovery "
    "kit, seeing or printing where things are kept (the emergency sheet), restoring a backup, "
    "removing the local copies of files, Ubuntu Pro, keeping "
    "fewer backups than the defaults, making this the production site, and using a preview "
    "of the next release on a test system (routine tasks never ask)",
    # D178: opening mail may send what waited to the whole community.
    "mail_hold.open": "opening mail to the community and choosing which held messages are sent",
    "connector.use": "making a Claude connector client ID, and allowing Claude to read the "
    "portal as oneself or renewing that (D-CONNECTOR)",
    "records_retention.manage": "proposing or confirming a disposal of records",
    "vendor.w9_dispose": "proposing or confirming the disposal of a W-9",
    "security.change_level": "proposing or agreeing to lower the security level",
    "community.manage_rules": "proposing or agreeing to keep a passkey or app check valid "
    "longer than the security level's preset",
    "setup_mode.reenter": "entering initial setup mode again (test server only)",
    "role.sysadmin.nominate": "nominating a sysadmin",
    "role.sysadmin.approve": "approving a sysadmin nomination",
    "seat.manage": "recording, proposing or approving a board seat (an owners' election never "
    "asks)",
    "office.manage": "recording an office",
    "role.arc_reviewer.manage": "granting the ARC reviewer role",
    "role.auditor.manage": "granting the auditor role",
    "role.manager.manage": "granting the manager role",
    "mfa_reset.start": "starting a reset of someone's sign-in methods",
    "mfa_reset.approve": "approving a reset of someone's sign-in methods",
    "account_recovery.shorten_propose": "proposing a shorter account recovery wait",
    "account_recovery.shorten_approve": "approving a shorter account recovery wait",
    "new_method.confirm": "confirming a passkey or app added from a phone-code session",
    "features.manage": "switching phone sign-in codes on or off",
    "inbox.purge": "purging stored original emails older than a chosen age",
    "inbox.purge_approve": "approving another board member's purge of original emails",
    "config.export": "exporting the community's configuration",
    "config.import": "importing a configuration into a new, empty portal",
    "board_permissions.change": "proposing or agreeing to a change of the board permissions "
    "(which offices may take each board action)",
    "person.merge": "merging two records of the same person, proposing or approving a merge, "
    "and undoing one",
    "login.suspend": "suspending a login",
    "login.suspend_confirm": "confirming an emergency suspension",
    "login.lift": "lifting a suspension",
    "login.remove_propose": "proposing to remove a login",
    "login.remove_approve": "approving the removal of a login",
    # The association inbox (0.70.0 part 3): a second board member agreeing
    # to save an emailed address for a person (core.delayed, agree_needs_fresh).
    "inbox.save_address_approve": "approving a saved email address for a person from the Inbox",
    "meeting.check_in": "voting at a live board meeting from the live page (D-LIVE-OPEN, owner "
    "2026-12-17): the page open is enough while the session's passkey or app sign-in is at most "
    "12 hours older than the planned end plus an hour; otherwise one check when the page opens, "
    "before the meeting starts; it covers the member's votes in that meeting on that browser "
    "session until the planned end plus an hour (D-LIVE), nothing else",
}
# Self-service steps that ask too (D164, no policy action of their own).
FRESH_MFA_SELF = (
    "Adding, confirming or removing the sign-in phone, or an email, on a login that uses "
    "phone sign-in codes",
    "Adding or removing a passkey or authenticator app, or making new recovery codes, on a "
    "board, staff or sysadmin login that already has one",
)
FRESH_MFA_MODULES = ("core/keys_views.py", "core/server_task_views.py")


@dataclass(frozen=True)
class Note:
    kind: str  # own, previous, second, fresh
    short: str
    long: str


def notes_for(action: str, role: str, thresholds: dict[str, str] | None = None) -> list[Note]:
    """The extra rules that narrow ``action`` for ``role`` (who holds it)."""
    notes: list[Note] = []
    if action in OWN_MATTER_ACTIONS and role in OWN_MATTER_ROLES:
        notes.append(
            Note(
                "own",
                "not own home",
                "Refused on your own home's matter, or one you are a party to: "
                "another board member handles it.",
            )
        )
    if action in PREVIOUS_STEP:
        notes.append(
            Note("previous", PREVIOUS_STEP[action], PREVIOUS_STEP[action].capitalize() + ".")
        )
    if action in THRESHOLD_RULES:
        key, wording = THRESHOLD_RULES[action]
        amount = (thresholds or {}).get(key)
        if amount:
            short = wording.format(amount=amount)
            notes.append(
                Note("second", short, f"A second, different board member must approve: {short}.")
            )
    if action in ALWAYS_SECOND:
        notes.append(Note("second", "2nd person", ALWAYS_SECOND[action].capitalize() + "."))
    if action in DISPOSAL_ACTIONS:
        words = disposal_words().format(what=DISPOSAL_ACTIONS[action])
        short = "2nd person" if words.startswith("two") else "7-day notice"
        notes.append(Note("second", short, words[0].upper() + words[1:] + "."))
    if action in FRESH_MFA_ACTIONS:
        notes.append(
            Note(
                "fresh",
                "fresh passkey",
                f"A passkey (or authenticator code) used in the last {fresh_window_words()} for "
                f"{FRESH_MFA_ACTIONS[action]}; a password or emailed code is not enough.",
            )
        )
    if role == policy.BOARD:
        office = _office_note(action)
        if office is not None:
            notes.append(office)
    if role == policy.FORMER_OWNER:
        notes.append(Note("readonly", "read only", "A former owner can read, never change."))
    return notes


def _office_note(action: str) -> Note | None:
    """Board permissions (D170): the offices a narrowed action is left to."""
    from core import board_matrix

    if action not in board_matrix.narrowable():
        return None
    try:
        ticked = board_matrix._read_or_cached().get(action, board_matrix.starting(action))
    except Exception:  # no database (start-up checks): nothing narrowed
        return None
    if ticked == frozenset(board_matrix.COLUMN_KEYS):
        return None
    names = ", ".join(
        board_matrix.COLUMN_LABELS[c] for c in board_matrix.COLUMN_KEYS if c in ticked
    )
    return Note(
        "office",
        f"{names} only",
        f"The board gave this to: {names} (Board permissions). Any board member may act when "
        "those offices are vacant, have a conflict on the matter, or it has waited "
        f"{board_matrix.fallback_days()} days.",
    )


def fresh_window_words() -> str:
    """The one window as it stands today ("15 minutes")."""
    from core import fresh_mfa

    return fresh_mfa.window_words()


def fresh_checked() -> list[str]:
    """Exactly the actions that ask for a fresh passkey or app check, in words."""
    return [w[0].upper() + w[1:] for w in FRESH_MFA_ACTIONS.values()] + list(FRESH_MFA_SELF)


def current_thresholds() -> dict[str, str]:
    """Each two-person rule's value today, as money ('' when no value is set)."""
    from community.rules import rule

    out = {}
    for key, _wording in THRESHOLD_RULES.values():
        try:
            value = rule(key)
        except Exception:  # a missing rule must not break the page
            value = None
        out[key] = format_cents(int(value)) if value else ""
    return out


# --- The map -------------------------------------------------------------------------------


def _roles_with(action: str) -> frozenset[str]:
    return policy.PERMISSIONS[action]


def build(
    *,
    role: str = "",
    area: str = "",
    query: str = "",
    resident_only: bool = False,
    thresholds: dict[str, str] | None = None,
) -> dict:
    """The map as the page shows it, straight from ``policy.PERMISSIONS``.

    ``resident_only`` is the simplified page: only the resident columns, and
    only the actions some resident role can do (no staff-only action is
    named). ``role`` keeps the actions that role can do; ``area`` and
    ``query`` narrow the rows.
    """
    columns = [r for r in ROLE_COLUMNS if r.resident or not resident_only]
    if role and role not in {c.key for c in columns}:
        role = ""
    needle = query.strip().lower()
    thresholds = thresholds if thresholds is not None else current_thresholds()
    areas = []
    for name, rows in AREAS:
        if area and name != area:
            continue
        out_rows = []
        for action, label in rows.items():
            holders = _roles_with(action)
            if resident_only and not holders & set(RESIDENT_ROLES):
                continue
            if role and role not in holders:
                continue
            if needle and needle not in label.lower() and needle not in action.lower():
                continue
            cells = []
            for col in columns:
                ok = col.key in holders
                cells.append(
                    {
                        "role": col.key,
                        "ok": ok,
                        "notes": notes_for(action, col.key, thresholds) if ok else [],
                    }
                )
            also = [c.label for c in ROLE_COLUMNS if c.key in holders and c.key != role]
            out_rows.append({"action": action, "label": label, "cells": cells, "also": also})
        if out_rows:
            areas.append({"name": name, "rows": out_rows})
    # An action nobody labelled yet still shows (a test insists it is labelled).
    if not area and not resident_only:
        stray = [a for a in policy.PERMISSIONS if a not in LABELS]
        stray_rows = []
        for action in stray:
            holders = _roles_with(action)
            if (role and role not in holders) or (needle and needle not in action.lower()):
                continue
            cells = [{"role": c.key, "ok": c.key in holders, "notes": []} for c in columns]
            stray_rows.append({"action": action, "label": action, "cells": cells, "also": []})
        if stray_rows:
            areas.append({"name": "Not yet labeled", "rows": stray_rows})
    return {
        "columns": columns,
        "areas": areas,
        "role": role,
        "area": area,
        "query": query,
        "row_count": sum(len(a["rows"]) for a in areas),
        "role_label": ROLES[role].label if role else "",
    }


def extra_rules(thresholds: dict[str, str] | None = None) -> dict:
    """The rules behind the notes, for the panel under the map."""
    thresholds = thresholds if thresholds is not None else current_thresholds()
    board_only = sorted(
        LABELS[a]
        for a, g in policy.PERMISSIONS.items()
        if policy.BOARD in g
        and policy.MANAGER not in g
        and a in LABELS
        and not g & policy.SELF_SERVICE
    )
    return {
        "offices": (
            "Offices (president, vice president, treasurer, secretary) grant nothing extra: "
            "every board member can do every board action, and a seat is what counts, unless "
            "the board narrows one of its actions to certain offices on Board permissions (a "
            "second board member agrees to each change; the note under the action says so). "
            "What each office does under the Bylaws is listed under Board offices."
        ),
        "manager": (
            "The manager prepares and enters; the manager never decides. "
            f"{len(board_only)} actions are the board's alone, among them approving invoices, "
            "deciding architectural requests and violations, changing rules and voting."
        ),
        "own_matter": sorted(LABELS[a] for a in OWN_MATTER_ACTIONS),
        "previous": [(LABELS[a], t) for a, t in PREVIOUS_STEP.items()],
        "second": [
            (LABELS[a], wording.format(amount=thresholds.get(key) or "the amount set in the rules"))
            for a, (key, wording) in THRESHOLD_RULES.items()
        ]
        + [(LABELS[a], t) for a, t in ALWAYS_SECOND.items()]
        + [(LABELS[a], disposal_words().format(what=what)) for a, what in DISPOSAL_ACTIONS.items()],
        "fresh": fresh_checked(),
        "fresh_window": fresh_window_words(),
        "former": sorted(
            LABELS[a]
            for a, g in policy.PERMISSIONS.items()
            if policy.FORMER_OWNER in g and a in LABELS
        ),
    }


# Board offices (owner 2026-12-01, D158): what each office does, from the
# Bylaws as the board recorded it (cited rules ``office.<office>_duties``), and
# the portal jobs that go to that office. Powers stay equal: this is reading
# matter, never a permission.
OFFICE_JOBS = {
    "president": (
        "Signs the Annual Board Letter (the board may choose another signer).",
        "Shown with the office on the bank signers register and the duties view.",
    ),
    "vice_president": ("Shown with the office on the bank signers register and the duties view.",),
    "treasurer": ("Shown with the office on the bank signers register and the duties view.",),
    "secretary": ("Shown with the office on the bank signers register and the duties view.",),
}


def office_duties() -> list[dict]:
    """[{key, label, duties, citation, jobs}] for the four offices."""
    from community.models import Office
    from community.rules import rule_with_citation

    out = []
    for key, label in Office.choices:
        duties, citation = rule_with_citation(f"office.{key}_duties")
        out.append(
            {
                "key": key,
                "label": label,
                "duties": (duties or "").strip(),
                "citation": (citation or "").strip(),
                "jobs": OFFICE_JOBS.get(key, ()),
            }
        )
    return out
