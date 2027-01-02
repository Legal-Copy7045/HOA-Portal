"""Optional features the board switches on and off (Milestone 4).

A switched-off feature disappears from the menu, its pages answer 404 for
everyone, and its "my items" entries are hidden. Its records stay in the
database untouched: switching it back on shows them again. Core functions
(lots, people, ARC, the ledger, documents, meetings, audit) cannot be
switched off.
"""

from __future__ import annotations

import functools
from dataclasses import dataclass

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.urls import Resolver404, resolve


@dataclass(frozen=True)
class Feature:
    key: str
    label: str
    description: str
    default: bool
    url_names: frozenset[str]


def _f(key, label, description, url_names, default=True) -> Feature:
    return Feature(key, label, description, default, frozenset(url_names))


FEATURES: list[Feature] = [
    _f(
        "announcements",
        "Announcements",
        "Board news posted to owners.",
        {"announcements", "announcement_detail"},
    ),
    _f(
        "calendar",
        "Calendar",
        "Community events and meeting dates, with RSVPs and volunteer sign-ups.",
        {
            "calendar",
            "event_cancel",
            "event_ics",
            # Event RSVPs and volunteer sign-ups (rsvp)
            "event_detail",
            "event_rsvp",
            "event_rsvp_settings",
            "event_slot_add",
            "event_slot_action",
            "event_rsvp_export",
            # Bring lists (0.72.0)
            "event_bring_add",
            "event_bring_action",
        },
    ),
    _f("faq", "FAQ", "Frequently asked questions page.", {"faq"}),
    # Owner help (D73): help pages, the welcome page and the getting-started
    # checklist. "Ask the board" (ask_board) stays on: it opens a request.
    _f(
        "owner_help",
        "Help and getting started",
        "Plain-language help pages that read today's rules, a welcome page after the first "
        "sign-in and a getting-started checklist for new owners, contacts and tenants.",
        {
            "help",
            "help_topic",
            "help_text_save",
            "howto",
            "welcome",
            "getting_started",
            "getting_started_flow",
            "getting_started_step",
            "getting_started_go",
            # The illustrated guides (0.100.0 review SEC-001): behind Help too.
            "guides",
            "guide",
            "guide_picture",
        },
    ),
    _f(
        "directory",
        "Neighbor directory",
        "Owners' names and addresses; each owner may add an email and phone, or hide.",
        {"directory"},
    ),
    _f(
        "lot_map",
        "Lot map",
        "A map of the community's lots on the Neighbor directory: address, lot number and "
        "owners' names; email and phone only for owners listed in the directory.",
        {"lot_map_settings"},
    ),
    _f(
        "committees",
        "Committees",
        "Committee spaces with members, tasks and files.",
        {
            "committees",
            "committee_detail",
            "committee_action",
            "committee_task_close",
            "committee_topic_detail",
            "committee_member_end",
            "committee_upload",
            # The social committee (0.72.0)
            "committee_settings_save",
            "committee_sender_propose",
            "committee_sender_decide",
            "committee_spending",
            "committee_inbox",
            "committee_conversation",
            "committee_conversation_start",
            "social_event_new",
            "social_event_edit",
            "social_event_cancel",
            "social_event_announce",
            # 0.78.0: the board's committee setup pages and My committees.
            "committees_manage",
            "committee_manage",
            "my_committees",
        },
    ),
    _f(
        "votes",
        "Votes",
        "Formal (binding) votes of the owners. Polls are surveys.",
        {
            "votes",
            "vote_detail",
            "vote_action",
            "vote_who_voted_csv",
            "vote_documents",
            "vote_document_file",
        },
    ),
    _f(
        "elections",
        "Elections and proxies",
        "Board elections, nominations, proxies.",
        {
            "elections",
            "election_detail",
            "election_action",
            "election_who_voted_csv",
            "election_documents",
            "election_document_file",
            "proxy_grant",
            "proxy_revoke",
        },
    ),
    # --- Surveys (M5) ---
    _f(
        "surveys",
        "Surveys",
        "Informal multi-question surveys of owners (and, if chosen, tenants).",
        {
            "surveys",
            "survey_detail",
            "committee_survey_create",
            "survey_action",
            "survey_question_action",
            "survey_results",
            "survey_export",
            "survey_documents",
            "survey_document_file",
        },
    ),
    _f(
        "consents",
        "Written consents",
        "Board resolutions adopted by unanimous written consent (on Resolutions and policies).",
        {"consents", "consent_detail"},
    ),
    _f(
        "records_requests",
        "Records requests",
        "Owners' requests to inspect association records.",
        {"records_requests", "records_request_detail", "records_request_action"},
    ),
    # The Budget and money page ("owner_budget") is in ANY_OF below: it is
    # on while this, the reserve plan, the finance summary or Finance
    # insights is on, and shows only the parts on.
    _f("owner_budget", "Budget for owners", "The adopted budget shown to owners.", set()),
    _f(
        "violations",
        "Violations",
        "Covenant violation notices, responses and hearings.",
        {
            "violations",
            "violation_detail",
            "violation_action",
            "violation_respond",
            "violation_photo",
            "violation_file",
            "violation_letter",
        },
    ),
    _f(
        "work_orders",
        "Work orders and vendors",
        "Vendors and work orders for maintenance.",
        {
            "work_orders",
            "work_order_detail",
            "work_order_action",
            # The send, its PDF preview and the work order's files (persona suite, B084:
            # they still answered with the feature off).
            "work_order_send",
            "work_order_pdf",
            "work_order_file",
            "vendors",
            "vendor_detail",
            "request_work_order",
        },
    ),
    _f(
        "contracts",
        "Contracts",
        "Vendor contracts and renewal dates.",
        {"contracts", "contract_detail", "contract_action"},
    ),
    # --- Renewals and records retention (D72) ---
    _f(
        "renewals",
        "Renewals",
        "Reminders before the association's insurance policies, vendors' insurance "
        "certificates and contract notice deadlines run out.",
        {
            "renewals",
            "renewal_set_aside",
            "renewal_policy_new",
            "renewal_policy",
            "renewal_vendor",
            "renewal_contract",
            "renewal_contract_decide",
        },
    ),
    _f(
        "records_retention",
        "Records retention",
        "Each type of document kept for its retention period, then listed for the "
        "board to dispose of; legal holds stop disposal.",
        {
            "records_retention",
            "records_disposal_propose",
            "records_disposal_decide",
            "records_hold_place",
            "records_hold_release",
        },
    ),
    _f(
        "resale",
        "Resale certificates",
        "Resale certificate requests and issuing.",
        {"resales", "resale_detail", "resale_action", "resale_pdf"},
    ),
    _f(
        "compliance",
        "Compliance calendar",
        "Filing and renewal reminders for the board.",
        {"compliance"},
    ),
    _f(
        "reservations",
        "Common area reservations",
        "Owners book common areas (such as a pavilion), once the board adds one.",
        {
            "reservations",
            "reservation_detail",
            "reservation_action",
            "reservation_settings",
            "reservation_area_save",
        },
        default=False,
    ),
    # Installable app alerts (Milestone 4). The app itself (manifest, offline
    # styles) is always on; these need keys or a provider in the environment.
    _f(
        "push",
        "Push notifications",
        "Owners can get update alerts on their phone or computer (needs VAPID keys).",
        # Turning alerts off is never gated: owners can always stop them and
        # remove what is stored, even while the board has the feature off
        # (review R2-008). Same for "sms_stop" below.
        {"push_subscribe"},
        default=False,
    ),
    _f(
        "sms",
        "Urgent text messages",
        "Residents, the board and the manager can opt in to texts; the board sends urgent "
        "notices (needs an SMS provider).",
        {"sms_choices", "text_contact", "urgent_notice"},
        default=False,
    ),
    # --- Reserve plan (reserves) ---
    _f(
        "reserves",
        "Reserve plan",
        "An in-house reserve study: what will need replacing, when, and the reserve "
        "contribution that keeps the fund above zero.",
        {
            "reserve_plan",
            "reserve_component",
            "reserve_component_action",
            "reserve_adopt",
            "reserve_export",
            "reserve_summary",
        },
    ),
    # Bank feed (bankfeeds, D32-bankfeeds): SimpleFIN Bridge or statement files (D123).
    _f(
        "bank_feeds",
        "Bank feed",
        "The Bank feed page: bank lines from SimpleFIN Bridge or statement files (CSV, Excel, "
        "OFX, PDF), matched for reconciliation. Statement files can be uploaded on Reconcile a "
        "statement whether this is on or off; a PDF statement is read by Gemini when its "
        "key is set and confirmed as a paid one.",
        # Statement import (bank_import, its review and file) is not gated (owner 2026-12-15):
        # Reconcile a statement offers it with no bank connection and the feature off.
        {
            "bank_feed",
            "bank_connect",
            "bank_sync",
            "bank_disconnect",
            "bank_account_add",
            "bank_match",
        },
        default=False,
    ),
    # Online payments (D32-payments): also needs Stripe keys on Keys and connections.
    # Not saved_bank_remove here nor autopay_cancel below: a payer can always stop
    # (D-SWEEP-0179-4; the views check who pays for the home).
    _f(
        "online_payments",
        "Online payments",
        "Owners pay by bank account, debit card or credit card on Stripe's hosted page "
        "(needs Stripe keys on Keys and connections).",
        {
            "pay_start",
            "pay_online",
            "pay_checkout",
            "pay_saved_bank",
            # Removing a saved bank stays possible while payments are off (D-SWEEP-LEFTOVERS),
            # as does "autopay_cancel" below.
            "pay_return",
            "payment_receipt",
            "refund_receipt",
            "online_payments",
            "payment_alert_resolve",
        },
        default=False,
    ),
    # Disbursements (D52): surplus distributions and refunds of owners' credit.
    _f(
        "disbursements",
        "Disbursements",
        "Money paid back to owners: surplus distributions and refunds of a former owner's "
        "credit, by statement credit or check, with board approval.",
        {
            "disbursements",
            "disbursement_new",
            "disbursement_detail",
            "disbursement_action",
            "disbursement_register",
            "disbursement_checks_pdf",
            "check_print_settings",
            "check_alignment_pdf",
        },
    ),
    # Books and close (D69, D70): the association's own books, for a
    # self-managed association (on by default).
    _f(
        "books",
        "Books and month-end close",
        "The association's own books: bank accounts by fund (operating, reserve), bank lines "
        "coded to categories by rules, and the month and year close that runs by itself when "
        "everything balances.",
        {
            "books_close",
            "books_action",
            "books_accounts",
            "books_opening_evidence",
            "books_start_from_history",
            "books_workbench",
            "books_coding",
            "accounting_quickbooks",
        },
    ),
    # Financial statements and the year-end package (D71).
    _f(
        "financial_statements",
        "Financial statements",
        "Balance sheet by fund, income and expenses against the budget, reserve activity, "
        "the annual accounting and the year-end package for the treasurer and the tax "
        "preparer.",
        {
            "financial_statements",
            "financial_statements_csv",
            "financial_statements_pdf",
            "year_end_package",
            "books_basis",
            "tax_worksheet",
            "tax_download",
            "audit_exports",
            "audit_export_download",
        },
    ),
    # Financial anomaly checks (D106): explainable daily rules.
    _f(
        "anomaly_checks",
        "Financial anomaly checks",
        "A daily check of the books with plain rules: duplicate invoices, payments soon after "
        "a payee change, unusual amounts, large owner credits, bank balances without lines, "
        "funds below zero and more. The board reviews each finding.",
        {"anomalies", "anomaly_detail"},
    ),
    # --- Historic data (D129) and finance insights (D130) ---
    _f(
        "historic_import",
        "Historic data",
        "Bring in the association's figures from before the portal (management company "
        "reports) for trends and history: a template, a preview with checks, re-imports "
        "that add only new rows, and corrections the board accepts or rejects. Kept apart "
        "from the books and marked unaudited.",
        {
            "historic_import",
            "historic_upload",
            "historic_upload_action",
            "historic_upload_file",
            "historic_correction_decide",
            "historic_template",
            "historic_howto",
            "historic_budget",
            "historic_lines",
        },
    ),
    _f(
        "finance_insights",
        "Finance insights",
        "Where our money stands on the owners' Budget and money page (cash, reserve, money "
        "in and out, spending against the budget, the reserve over time, in charts and plain "
        "words, association totals only) and a board page of trends: seasonal budget "
        "tracking, collections, "
        "the reserve path, year over year, cost per home and cash runway.",
        {"money_stands", "finance_insights", "finance_insights_flag"},
    ),
    # --- Finance gaps (D75-D78) ---
    _f(
        "special_assessments",
        "Special assessments",
        "One-off assessments for a purpose such as a capital project, levied under a board "
        "resolution (and the owners' vote where required), in one sum or installments posted "
        "on their due dates.",
        {
            "special_assessments",
            "special_assessment_new",
            "special_assessment_detail",
            "special_assessment_action",
        },
    ),
    _f(
        "payment_plans",
        "Payment plans",
        "Installment plans for owners behind on their account: prepared, approved by a board "
        "member, tracked installment by installment, ending as completed or defaulted.",
        {
            "payment_plans",
            "payment_plan_new",
            "payment_plan_detail",
            "payment_plan_action",
            "payment_plan_letter",
            "payment_plan_acknowledge",
        },
    ),
    _f(
        "reimbursements",
        "Expense reimbursements",
        "Board members and committee members claim back association expenses they paid, "
        "with the receipt; another board member approves and the treasurer pays.",
        {
            "reimbursements",
            "reimbursement_new",
            "reimbursement_detail",
            "reimbursement_action",
            "reimbursement_file",
            "reimbursement_request",
            "reimbursement_request_action",
        },
    ),
    _f(
        "vendor_checks",
        "Checks",
        "Print checks for approved invoices and reimbursements on the association's check "
        "stock, with a check register, voids and clearing.",
        {"vendor_checks", "vendor_checks_pdf", "vendor_check_action"},
    ),
    # Automatic payments of the monthly assessment (D46): also needs
    # "online_payments" on and Stripe keys on Keys and connections.
    _f(
        "autopay",
        "Automatic payments",
        "Owners can have each monthly assessment, or twelve months once a year, paid "
        "automatically from a saved bank account or card (Stripe; needs Online payments on).",
        {
            "autopay",
            "autopay_start",
            "autopay_return",
            "autopay_schedule",
            "autopay_review",
        },
        default=False,
    ),
    # USPS tracking of paper mail (D60): also needs the USPS login on Keys
    # and connections and the tracking barcode on.
    _f(
        "usps_tracking",
        "USPS tracking",
        "Reads USPS scans of barcoded paper mail a few times a day and flags letters with no "
        "scan after 5 days (needs a USPS login on Keys and connections).",
        {"paper_mail_piece_checked"},
        default=False,
    ),
    # The print-and-mail service (D155): PostGrid mails paper letters;
    # needs its key on Keys and connections (a test key mails nothing).
    _f(
        "print_mail_service",
        "Print and mail service",
        "Paper mail can be sent through PostGrid, DocuPost or Click2Mail (the board chooses) "
        "instead of printed here: regular or certified mail, tracked, with the cost entered as "
        "the service's invoice (needs the service's key or login on Keys and connections).",
        {
            "paper_mail_send",
            "paper_mail_send_status",
            "paper_mail_service_checked",
            "paper_mail_held_mailed",
        },
        default=False,
    ),
    # Bounced email (D74): also needs the bounce mailbox's login on Keys and
    # connections.
    _f(
        "bounce_tracking",
        "Bounced email",
        "Marks addresses that do not accept mail and asks for a paper copy when an official "
        "notice bounces. The bounces come from SMTP2Go's or Amazon SES's delivery reports when "
        "email goes through one of them, otherwise from the association's bounce mailbox "
        "every 20 minutes (needs the mailbox's login on Keys and connections).",
        {"person_email_bounce_clear", "bounce_paper_done"},
        default=False,
    ),
    # The association inbox (0.70.0, docs/claude/inbox.md): reads the
    # association's IMAP mailbox every 2 minutes; replies land on their
    # thread, everything else waits in the Inbox. Off until the board turns
    # it on; also needs the "Association inbox" card on Keys and connections.
    # The Inbox pages (part 3) add their URL names here. D179 (owner
    # 2026-12-08): the Inbox list itself ("inbox") is also the board's list of
    # owner questions, so it stays open with this off; its email parts follow
    # the feature in the view (comms.inbox_one).
    _f(
        "inbox",
        "Association inbox",
        "Reads the association's email inbox every 2 minutes: replies to portal emails land "
        "on their request, ARC request, notice or work order, and everything else waits in "
        "the Inbox for the board and the manager to sort. An email can only add words to a "
        "conversation; it never approves, votes, pays or changes anyone's details (needs the "
        "inbox's login on Keys and connections).",
        {
            "thread_email_confirm",
            "inbox_email",
            "inbox_staff_reply",
            "inbox_move_topic",
            "inbox_to_question",
            "inbox_add",
            "inbox_new_item",
            "inbox_link",
            "inbox_file",
            "inbox_block",
            "inbox_delete",
            "inbox_attachment",
            "inbox_address_decide",
            "inbox_settings_save",
            "inbox_topic_add",
            "inbox_topic_toggle",
            "inbox_topic_reading",
            "inbox_read",
            "inbox_use",
            "inbox_unblock",
            "inbox_purge",
            "inbox_purge_decide",
            "inbox_bulk",
            "inbox_find_items",
            "inbox_tag_create",
            "inbox_tag_toggle",
            "inbox_retag",
            "inbox_claim",
            "inbox_release",
            "inbox_snooze",
            "inbox_unsnooze",
            "inbox_follow_up",
            "inbox_follow_up_done",
            "inbox_digest_choice",
            "inbox_rule_create",
            "inbox_rule_toggle",
            "inbox_reply_save",
            "inbox_reply_toggle",
            "person_communication",
        },
        default=False,
    ),
    # Roll-out (0.55): printed invitation letters with a one-time activation code
    # for owners with no email, a bouncing one or one another account uses (accounts/rollout.py).
    _f(
        "paper_invitations",
        "Printed invitation letters",
        "For owners with no email on record, one that bounces or one that signs in to another "
        "account: the board prints one letter per home with a one-time activation code and a QR "
        "code, valid for the days set "
        'under Invitations. An owner types the code at "Have an activation code?" on the '
        "sign-in page, picks their name, confirms an email address of their own with an "
        "emailed code and chooses a passkey, an authenticator app or a text code, as with "
        "any invitation.",
        {
            "rollout_letters",
            "rollout_letters_mail",
            "rollout_letters_mailed",
            "invite_code",
            "invite_who",
        },
        default=False,
    ),
    # Statement pay codes (D-PAY-CODE, owner 2026-12-19): an approved
    # exception to "no anonymous page" for paying one home's amount due.
    _f(
        "statement_pay_codes",
        "Pay codes on statements",
        "Each statement mailed or emailed to a home where no owner has a login carries a new "
        "16-character pay code, with a QR code on paper and a link in the email. Anyone "
        "holding the statement or reading the email can pay that "
        "home's amount due online without signing in, at the pay page the statement names: "
        "the page shows the home and the amount "
        "only, never history, and offers bank, debit or credit as usual. Autopay "
        "and saved banks still need an account, and the page offers to activate one (it lists "
        "the home's owners without a login by first name and last initial, with part of "
        "the email hidden behind dots when two read the same). A code "
        "works for the days set under Online payments, and stops when an owner signs up, "
        "when someone leaves the home's account, or when the board cancels it on the home's "
        "account page. Needs online payments.",
        {"pay_code", "pay_code_open", "pay_guest", "pay_guest_return", "pay_guest_account"},
        default=False,
    ),
    # Phone sign-in codes (D164, owner 2026-12-01): an owner-only exception
    # to "strong authentication for everyone", off by default. The pages are
    # gated by the services (removing one's codes always works), so no URL
    # names here.
    _f(
        "phone_signin",
        "Sign-in codes by phone (not for the board or staff)",
        "Homeowners, their account contacts and anyone else without a board seat, office "
        "or staff role (now or in the last 30 days), a newly invited person with no home "
        "yet included, who find passkeys and authenticator apps hard may instead get a "
        "one-time code by text or phone call after their emailed code (Twilio Verify, set up "
        "on Keys and connections). Board members and staff always use a passkey or an app. "
        "On the production portal, while the pre-launch message hold is on and owner "
        "sign-ups are closed, the option shows as available once the board opens "
        "sign-ups, or after go-live. "
        "Trade-off: a phone number can be taken over by someone who tricks "
        "the phone company (a SIM swap) or reused after it is given up, so it "
        "is weaker than a passkey or an app; each text or call costs a few cents. The "
        "portal limits codes per person and per address, checks the number with the phone "
        "company first (internet phone numbers are always refused; the SIM swap and "
        "reassigned number checks are skipped while Twilio has not approved them for the "
        "account, which leaves those two risks uncaught, and used once it does), waits 24 "
        "hours before a new number works and emails the owner when "
        "their phone, email or payment details change. Switching it off stops these "
        "sign-ins: owners who use only codes by phone then need account recovery.",
        set(),
        default=False,
    ),
    # Encourage stronger sign-in (owner 2026-12-07): homeowners whose only
    # second factor is a phone code see a dismissible notice and a My items
    # entry suggesting a passkey or authenticator app (accounts/stronger_signin.py).
    # It only asks; it never blocks or weakens anything, so it is an ordinary
    # feature (no fresh check). Off by default, like phone codes themselves.
    _f(
        "stronger_signin",
        "Encourage stronger sign-in",
        "Homeowners who sign in with a code by text message or phone call, and have no "
        "passkey or authenticator app, see a short note after they sign in explaining why "
        "a passkey or an app is safer, with a button to add one, and a step under For you to do. "
        "They can hide the note for 30 days; it never stops anyone from signing in, and "
        "they may keep their phone codes as a backup. People shows how many sign in with "
        "phone codes only and how many have added a passkey or app since this was "
        "switched on.",
        set(),
        default=False,
    ),
    # --- Finance options (D80-D85), all off by default ---
    _f(
        "overdue_interest",
        "Interest on overdue balances",
        "Simple interest on past-due assessments, posted once a month at the Declaration's "
        "rate (only if the Declaration allows it; set the rate with its citation).",
        {"interest"},
        default=False,
    ),
    _f(
        "cashflow_forecast",
        "Cash-flow forecast",
        "The next 12 months of operating and reserve cash, with what-if changes and a warning "
        "when a month runs low.",
        {"cashflow", "cashflow_export"},
        default=False,
    ),
    _f(
        "collections_legal",
        "Liens and legal collection",
        "On a collection case: attorney referral, demand letters, liens, lawsuits, costs, money "
        "recovered and the lien release (board only).",
        {"collection_legal", "collection_legal_file"},
        default=False,
    ),
    _f(
        "capital_projects",
        "Capital projects",
        "Big projects with their budget, approvals, change orders, contracts, invoices and "
        "progress; owners see a short summary of the ones the board shares.",
        {
            "capital_projects",
            "capital_project_detail",
            "capital_project_file",
            "community_projects",
        },
        default=False,
    ),
    # Budget and money (owner_budget, in ANY_OF): with this on, owners see
    # only operating vs reserve and budget vs actual there (D84).
    _f(
        "owner_finance_dashboard",
        "Owners' finance summary",
        "Budget and money shows owners just two things in its budget part: operating vs "
        "reserve money, and the budget against what was actually spent this year.",
        set(),
        default=False,
    ),
    _f(
        "insurance_claims",
        "Insurance claims",
        "Claims on the association's insurance: dates, adjuster, deadlines, settlement "
        "approval and money received (board and manager).",
        {"insurance_claims", "insurance_claim_detail", "insurance_claim_file"},
        default=False,
    ),
    _f(
        "petty_cash",
        "Petty cash",
        "A petty cash box with a custodian and a fixed float: receipts charged to expense "
        "accounts, replenishment checks and a monthly count by someone other than the custodian "
        "(board and manager).",
        {"petty_cash"},
        default=False,
    ),
    _f(
        "vendor_onboarding",
        "Vendor onboarding",
        "New vendors fill in an emailed form (W-9, insurance, licenses, conflicts) and the board "
        "approves them before they can be paid; documents are encrypted in the portal "
        "(needs the vendor document key on Keys and connections).",
        {
            # The public form (D79): the only pages besides sign-in without sign-in.
            "vendor_onboarding_start",
            "vendor_onboarding_form",
            "vendor_onboarding_upload",
            "vendor_onboarding_submit",
            "vendor_onboarding_done",
            # Board and manager pages.
            "vendor_onboarding_list",
            "vendor_onboarding_invite",
            "vendor_onboarding_review",
            "vendor_onboarding_action",
            "vendor_onboarding_file",
            "vendor_onboarding_vendor",
            "vendor_onboarding_vendor_action",
            "vendor_onboarding_w9",
            "vendor_file_summary",
            "vendor_requirements",
            "vendor_w9_retention",
            "vendor_w9_disposal",
        },
        default=False,
    ),
    # Electronic signatures (D121): board acknowledgements signed in the portal.
    _f(
        "esign",
        "Electronic signatures",
        "The board sends documents to sign (conflict-of-interest disclosures, codes of conduct, "
        "minutes sign-off...); signers type their full name while signed in, and the "
        "signed PDF is filed in the library, with a Signing Details sheet at its end only when "
        "a signature is not on the document's own pages (a board letter also says there when "
        "each was given). Anyone signed in can "
        "check a copy on Verify a signed document, and anyone holding a signed PDF can "
        "check it at /verify/ without signing in. Signers add a signature picture (their name "
        "in a handwriting style, or drawn). Board letters to one person or company are "
        "written or uploaded, agreed, signed, then mailed, emailed or only filed here too.",
        {
            "signatures",
            "signature_new",
            "signature_file",
            "signature_letter",
            # D-ESIGN-PLACE: click where each signature goes on the pages.
            "signature_place",
            "signature_place_page",
            "signature_place_picture",
            "signature_standing",
            "signature_verify",
            # D-VERIFY-PUBLIC: the no-sign-in Verify page.
            "public_verify",
            "public_certificate",
            "signature_sign",
            "signature_detail",
            "signature_action",
            "signature_original",
            "signature_signed",
            "signature_record",
            # D-ESIGN-ART: the signer's own signature picture.
            "my_signature",
            "signature_style_preview",
            "signature_picture",
            # D-LETTERS: board letters, agreed, signed here and mailed. The list
            # (board_letters) is not here: it also has the Annual Board Letter,
            # which needs no signing (D-LETTER-TYPES).
            "board_letter_new",
            "board_letter",
            "board_letter_edit",
            "board_letter_action",
            "board_letter_preview",
            "board_letter_signed",
        },
    ),
]
# The owners' daily summary on paper (0.60.0): on by default (owner 2026-12-02).
FEATURES.append(
    _f(
        "summary_paper",
        "Paper copies of the daily summary",
        "Owners who have no email get the day's resolutions passed and minutes published in a "
        "Paper mail batch for the board to print and mail (one letter per home); the "
        "Resolutions page shows how many letters each resolution went in.",
        set(),
    )
)
FEATURES.append(
    _f(
        "vendor_reviews",
        "Vendor reviews",
        "Residents review businesses they hired for their homes (landscapers, plumbers...), "
        "with up to four photos of the work; the board checks each review and photo before it "
        "shows, and merges duplicate businesses.",
        {
            "vendor_reviews",
            "vendor_review_vendor",
            "vendor_review_suggest",
            "vendor_review_write",
            "vendor_review_edit",
            "vendor_review_action",
            "vendor_review_mine",
            "vendor_review_report",
            "vendor_review_moderation",
            "vendor_review_decide",
            "vendor_review_merge",
            "vendor_review_merge_undo",
            "vendor_review_vendor_edit",
            "vendor_review_trade",
            "vendor_review_photo",
            "vendor_review_photo_add",
            "vendor_review_photo_remove",
            "vendor_review_photo_decide",
        },
        default=False,
    )
)
# Volunteering (D-VOLUNTEER, owner 2026-12-18): off until the board turns it on.
FEATURES.append(
    _f(
        "volunteering",
        "Volunteering",
        "Neighbors share a job by taking turns (lawn care first), sign up for shifts on a set "
        "date, or join a list to be asked when help is needed. A committee writes what the job "
        "is and covers any gap; reminders, a backup list, and a record of the work with photos. "
        "Volunteers accept the volunteer terms first.",
        {
            "volunteer",
            "volunteer_terms",
            "volunteer_activity",
            "volunteer_backup",
            "volunteer_turn",
            "volunteer_take",
            "volunteer_done",
            "volunteer_back_out",
            "volunteer_swap_ask",
            "volunteer_turn_ics",
            "volunteer_swap",
            "volunteer_swap_answer",
            "volunteer_offer_take",
            "volunteer_swap_withdraw",
            "volunteer_photo",
            "volunteer_board",
            "volunteer_new",
            "volunteer_terms_adopt",
            "volunteer_manage",
            "volunteer_edit",
            "volunteer_state",
            "volunteer_assign",
            # Shifts on a set date and help when needed (D-VOLUNTEER-KINDS)
            "volunteer_shift_join",
            "volunteer_shift_leave",
            "volunteer_shift_ics",
            "volunteer_shift_new",
            "volunteer_shift_edit",
            "volunteer_shift_cancel",
            "volunteer_shift_person",
            "volunteer_shift_record",
            "volunteer_call",
            "volunteer_call_answer",
            "volunteer_call_done",
            "volunteer_call_cancel",
            "volunteer_ask",
            "volunteer_work_photo",
        },
        default=False,
    )
)
FEATURES.append(
    _f(
        "help_assistant",
        "Help assistant (AI)",
        "An Ask Acorn button on every page: people ask in plain words and get a short "
        "answer with the exact words quoted from the Help guides and the governing documents, "
        "or are sent to Ask the board. Uses AI within the monthly AI limit; turning it on "
        "needs a second board member.",
        {
            "assistant",
            "assistant_ask",
            "assistant_feedback",
            "assistant_asked",
            "assistant_synonym",
            "assistant_send",
            "helper_save",
        },
        default=False,
    )
)
# Text the portal's number, the helper answers (D-SMS-HELPER, owner 2026-12-31). Only with
# "sms" and "help_assistant" on too (comms.sms_helper.available).
FEATURES.append(
    _f(
        "sms_helper",
        "Text the helper",
        "People who confirmed their cell number can text the portal's number and their helper "
        "answers. A question it can't answer goes to the board's Inbox, and they get a text when "
        "the board replies. People can ask about their own balance, last payment, home, violations "
        "and requests; statements, how they pay and the board's lists are a link to sign in. "
        "Needs Urgent text messages and the Help assistant on. Each "
        "answer costs about as much as two or three texts.",
        set(),
        default=False,
    )
)
# The Claude connector (D-CONNECTOR, owner 2026-12-21): board members connect Claude to
# the portal, read only. Off by default; one board member switches it on (owner
# 2026-12-29) or off; off ends every connection at once (accounts.connector.end_all).
FEATURES.append(
    _f(
        "claude_connector",
        "Claude connector (AI, board only)",
        "Board members may connect Claude (Anthropic's AI assistant) to the portal and ask it "
        "what needs the board, their own items, the calendar, architectural requests, "
        "violations, owner requests, inspections, meetings, votes, elections, homes past due, "
        "vendors, vendor bills, the books, the governing rules, what was sent and the "
        "portal's logs, "
        "from any Claude chat. Claude reads only what that board member's pages show, gets lot "
        "numbers instead of owners' names and home addresses, and can't change anything. Each "
        "member connects with a fresh passkey or authenticator check; connections last 30 days "
        "and can be renewed. One board member turns it on or off; switching it off ends every "
        "connection.",
        {
            "connector_page",
            "connector_admin",
            "oauth_authorize",
            "oauth_token",
            "oauth_revoke",
            "mcp_endpoint",
            "oauth_server_metadata",
            "oauth_resource_metadata",
            "oauth_resource_metadata_mcp",
        },
        default=False,
    )
)
# The Community guide (D-COMMUNITY-GUIDE, owner 2026-12-18): everyday facts the board fills in.
FEATURES.append(
    _f(
        "community_guide",
        "Community guide",
        "One page of everyday answers the board keeps up to date: trash and recycling day, "
        "utilities, the township, taxes, snow, mail, schools and safety, each with the month "
        "it was last checked. Acorn answers from it too, and the board adds its own questions "
        "and answers when people keep asking something.",
        {
            "community_guide",
            "community_guide_manage",
            "community_guide_edit",
            "community_guide_answer",
            "community_guide_import",
            "community_guide_export",
            "helper_insights_answer",
        },
    )
)
# Acorn dressed for the day (D-ACORN-LOOKS, owner 2026-12-18): board members can turn his looks
# off. No pages of their own: community.acorn_looks reads them.
FEATURES.append(
    _f(
        "acorn_seasonal",
        "The helper's holiday and season looks",
        "The help assistant's helper (Acorn or whoever a person picked) dresses for holidays, "
        "the seasons, community events, the annual meeting and a new owner's first week, and "
        "greets people for the day. Answers never change. Off: the everyday look.",
        set(),
    )
)
FEATURES.append(
    _f(
        "acorn_night_cap",
        "The helper's night cap",
        "From 10 PM to 6 AM community time the helper wears a night cap. Off: no night cap.",
        set(),
    )
)
# Inspections and upkeep (D-INSPECT, owner 2026-12-18): on by default; the
# Declaration's stormwater duties (Exhibit C) need written records.
FEATURES.append(
    _f(
        "inspections",
        "Inspections & upkeep",
        "Plans for inspecting and looking after the common property (such as the stormwater "
        "basin): reminders when a round is due or after heavy rain, each inspection's checklist "
        "with photos, problems sent on as work orders, and one PDF of the records for the "
        "township.",
        {
            "inspections",
            "inspection_records",
            "inspection_plan_new",
            "inspection_plan",
            "inspection_plan_edit",
            "inspection_plan_action",
            "inspection_detail",
            "inspection_photo",
            "inspection_photo_remove",
            "inspection_report",
            "inspection_report_file",
            "inspection_note",
            "inspection_finding_action",
        },
    )
)
BY_KEY = {f.key: f for f in FEATURES}
# Shared endpoints that act on another feature's records, by their "kind"
# URL argument (SEC-011): off with that feature.
SHARED_BY_KIND = {
    "thread_post": {
        "violation": "violations",
        "work_order": "work_orders",
        "committee_topic": "committees",
        "committee_mail": "committees",
    },
    "follow_up_set": {"violation": "violations", "work_order": "work_orders"},
}
BY_URL = {name: f.key for f in FEATURES for name in f.url_names}
# Pages that show several features' records: on while any of them is on
# (the page itself leaves out the parts that are off).
BUDGET_AND_MONEY = frozenset(
    {"owner_budget", "reserves", "owner_finance_dashboard", "finance_insights"}
)
ANY_OF = {
    "voting": frozenset({"votes", "elections", "surveys"}),
    "voting_manage": frozenset({"votes", "elections", "surveys"}),
    # Budget and money (owner, 2026-11-30): the budget, the reserve summary
    # and the money part (once Where our money stands, whose old address
    # forwards there): on while any part is on, each part hidden while off.
    "owner_budget": BUDGET_AND_MONEY,
    "money_stands": BUDGET_AND_MONEY,
}


def _load() -> dict[str, bool]:
    from core.models import FeatureSetting

    stored = dict(FeatureSetting.objects.values_list("key", "enabled"))
    return {f.key: stored.get(f.key, f.default) for f in FEATURES}


def states(request=None) -> dict[str, bool]:
    """Every feature's on/off; read once per request (also when the caller
    has no ``request`` at hand: core.request_cache, never across requests)."""
    from core import request_cache

    if request is not None:
        cached = getattr(request, "_feature_states", None)
        if cached is None:
            cached = request._feature_states = request_cache.remember("features", _load)
        return cached
    return request_cache.remember("features", _load)


def enabled(key: str, request=None) -> bool:
    return states(request).get(key, True)


def url_name_enabled(url_name: str | None, request=None) -> bool:
    if url_name in ANY_OF:
        return any(enabled(k, request) for k in ANY_OF[url_name])
    key = BY_URL.get(url_name or "")
    return key is None or enabled(key, request)


@functools.lru_cache(maxsize=4096)
def _feature_of_path(path: str, urlconf: str) -> str | None:
    """The feature an address belongs to. Only the portal's fixed list of addresses decides
    it, so it is worked out once per address and not once per page (D-SPEED-SHARED)."""
    try:
        match = resolve(path, urlconf)
    except Resolver404:
        return None
    return BY_URL.get(match.url_name or "")


def path_enabled(path: str, request=None, states_: dict | None = None) -> bool:
    key = _feature_of_path(path.split("?", 1)[0], settings.ROOT_URLCONF)
    if key is None:
        return True
    return (states_ if states_ is not None else states(request)).get(key, True)


class FeatureGateMiddleware:
    """Pages of a switched-off feature answer 404."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        match = getattr(request, "resolver_match", None)
        name = match.url_name if match else None
        if (name in BY_URL or name in ANY_OF) and not url_name_enabled(name, request):
            raise Http404
        feature = SHARED_BY_KIND.get(name, {}).get(view_kwargs.get("kind"))
        if feature and not enabled(feature, request):
            raise Http404


# Features that change how people sign in (EXP-004, 0.57.0 review): switching
# one needs a fresh passkey or authenticator-app check, the board is told by
# email (counts only) and the audit records how many people it affects.
SECURITY_FEATURES = frozenset({"phone_signin"})


class FreshCheckNeeded(PermissionError):
    """A sign-in feature was switched without a fresh second factor."""

    def __str__(self) -> str:
        return "Confirm it's you with your passkey or authenticator app first: nothing was changed."


def needs_fresh_check(key: str, request) -> bool:
    """Whether switching ``key`` from this request must first ask for a
    fresh passkey or app check."""
    if key not in SECURITY_FEATURES:
        return False
    from core import fresh_mfa

    return request is None or not fresh_mfa.is_fresh(request)


def needs_fresh_for_rule(rule: str, request) -> bool:
    """Whether an approval rule's fresh check (``core.approval_rules``) is
    not met by this request (``None``: trusted server code)."""
    if request is None:
        return False
    from core import approval_rules, fresh_mfa

    return not fresh_mfa.is_fresh(request, seconds=approval_rules.fresh_seconds(rule, request))


def needs_fresh_to_turn_on(key: str, request) -> bool:
    """Whether switching ``key`` on from this request must first ask for the
    fresh check its two-person rule asks for (alone or as the proposer;
    stand-in review SIR-502), so a page can prompt instead of refusing."""
    if key not in SECOND_PERSON_ON:
        return False
    from core import approval_rules

    rule = SECOND_PERSON_ON[key]
    return approval_rules.fresh_on(rule) and needs_fresh_for_rule(rule, request)


def security_switch_count(key: str) -> int:
    """How many people a sign-in feature affects (phone codes: their users)."""
    if key == "phone_signin":
        from accounts.phone_signin import count_users

        return count_users()
    return 0


def _tell_board_security_switch(key: str, on: bool, count: int) -> None:
    from django.conf import settings
    from django.db import transaction

    label = BY_KEY[key].label
    body = (
        f"{label} {'was switched on' if on else 'was switched off'} by a board member. "
        + (
            f"{count} {'person uses' if count == 1 else 'people use'} it to sign in"
            + (
                " and will need a passkey, an authenticator app or a recovery to sign in."
                if not on
                else "."
            )
            if count
            else "Nobody uses it to sign in yet."
        )
        + f"\n\nTo see the details, sign in at {settings.PORTAL_BASE_URL}. If you did not "
        "expect this, check the audit log and talk to the other board members."
        + f"\n\n-- \n{settings.SITE_NAME}"
    )

    def go():
        from comms.notify import mail_board
        from community.services import board_emails

        mail_board(
            board_emails(),
            subject=f"{label} switched {'on' if on else 'off'}",
            body=body,
            urgent=True,
            area="People and roles",
        )

    transaction.on_commit(go)


# Features whose switching ON needs a second board member (approval rule
# key; D-ASSISTANT, owner 2026-12-17). Off is always one board member's.
SECOND_PERSON_ON = {
    "help_assistant": "assistant.turn_on",
}
TURN_ON_KIND = "feature_turn_on"
# Each feature's proposals have their own notice kind (one approval rule per kind).
# One board member switches the Claude connector on (owner 2026-12-29); its kind stays
# so a request made in 0.227.0 to 0.229.0 can still be agreed to or canceled.
TURN_ON_KINDS = {"help_assistant": TURN_ON_KIND, "claude_connector": "connector_turn_on"}


def pending_turn_on(key: str):
    """The open proposal to switch ``key`` on, else None."""
    from core import delayed

    for action in delayed.open_actions(TURN_ON_KINDS[key]):
        if (action.payload or {}).get("feature") == key:
            return action
    return None


def _propose_turn_on(key: str, actor, request):
    """A proposal (another board member agrees from My items), or None when
    the actor may switch it on alone (setup mode, the sole board member)."""
    from audit.services import record_event
    from core import approval_rules

    rule = SECOND_PERSON_ON[key]
    if not approval_rules.needs_second(rule) or approval_rules.fallback(rule, actor, request):
        return None
    existing = pending_turn_on(key)
    if existing is not None:
        return existing
    proposal = approval_rules.propose(
        rule,
        TURN_ON_KINDS[key],
        actor=actor,
        request=request,
        payload={"feature": key, "proposed_by": actor.pk},
        summary=f"Turn on {BY_KEY[key].label}",
        delay_hours=0,
        approvals_needed=1,
    )
    record_event(
        "feature.switch_proposed",
        actor=actor,
        request=request,
        metadata={"feature": key, "delayed_id": proposal.pk},
    )
    return proposal


def _apply_turn_on(action) -> str:
    """``core.delayed`` handler: a second board member agreed."""
    from django.contrib.auth import get_user_model

    payload = action.payload or {}
    key = payload.get("feature")
    if key not in TURN_ON_KINDS or TURN_ON_KINDS[key] != action.kind:
        return "Unknown feature."
    proposer = get_user_model().objects.filter(pk=payload.get("proposed_by")).first()
    if proposer is None:
        return "The board member who asked is no longer there."
    if enabled(key):
        return "It is already on."
    from core.models import FeatureSetting

    switched = FeatureSetting.objects.filter(key=key).values_list("updated_at", flat=True).first()
    if switched is not None and switched > action.proposed_at:
        # Switched off after this was asked (Aikido 2026-12-17, PR 211): the
        # board's later choice stands; asking again starts a new proposal.
        return "It was switched off after this was asked. Ask again to turn it on."
    from core import request_cache

    request_cache.forget("features")
    try:
        set_feature(key, True, actor=proposer, _agreed=True)
    except PermissionDenied:  # NarrowedError too (review BUG-004)
        return "The board member who asked can no longer switch features."
    return ""


def _cancel_turn_on(key: str, actor, request=None) -> None:
    """Switching a feature off ends any request to turn it on that is still
    waiting for a second board member (Aikido 2026-12-17, PR 211)."""
    from core import delayed

    for action in delayed.open_actions(TURN_ON_KINDS[key]):
        if (action.payload or {}).get("feature") == key:
            try:
                delayed.cancel(
                    action,
                    actor=actor,
                    request=request,
                    note="The feature was switched off.",
                    _system=True,
                )
            except delayed.DelayedError:
                continue


def _settle_turn_on(key: str, actor, request=None) -> None:
    """Switched on by one board member: a request still waiting for a second one
    has what it asked for and leaves My items."""
    from core import delayed

    for action in delayed.open_actions(TURN_ON_KINDS[key]):
        if (action.payload or {}).get("feature") == key:
            delayed.settle(
                action, actor=actor, request=request, note="A board member switched it on."
            )


def _turn_on_url(action) -> str:
    from django.urls import reverse

    key = (action.payload or {}).get("feature")
    return reverse("setup_step", args=[key if key in TURN_ON_KINDS else "help_assistant"])


def register_delayed() -> None:
    from core import delayed

    for key, kind in TURN_ON_KINDS.items():
        delayed.register(
            kind,
            delayed.Handler(
                apply=_apply_turn_on,
                url=_turn_on_url,
                area="Keys, server and data",
                rule_key=SECOND_PERSON_ON.get(key, ""),
            ),
        )


def set_feature(key: str, enabled_: bool, *, actor, request=None, _agreed: bool = False):
    """Switch a feature. Returns a ``core.delayed`` proposal instead when
    switching it on waits for a second board member (``SECOND_PERSON_ON``)."""
    from django.db import transaction
    from django.utils import timezone

    from audit.services import record_event
    from core.models import FeatureSetting
    from core.policy import SYSTEM, require

    require(actor, "features.manage")
    if key not in BY_KEY:
        raise ValueError("Unknown feature.")
    if (
        key in SECOND_PERSON_ON
        and enabled_
        and actor is not SYSTEM
        and not _agreed
        and not enabled(key)
    ):
        proposal = _propose_turn_on(key, actor, request)
        if proposal is not None:
            return proposal
        # Switched on alone: the rule's own fresh check still applies
        # (CodeRabbit sweep), as it would for the proposer.
        from core import approval_rules

        if approval_rules.fresh_on(SECOND_PERSON_ON[key]) and needs_fresh_for_rule(
            SECOND_PERSON_ON[key], request
        ):
            record_event(
                "feature.switch_refused",
                actor=actor,
                request=request,
                outcome="denied",
                metadata={"feature": key, "reason": "not_fresh"},
            )
            raise FreshCheckNeeded()
    security = key in SECURITY_FEATURES and actor is not SYSTEM
    if security and needs_fresh_check(key, request):
        record_event(
            "feature.switch_refused",
            actor=actor,
            request=request,
            outcome="denied",
            metadata={"feature": key, "reason": "not_fresh"},
        )
        raise FreshCheckNeeded()
    was = enabled(key)
    with transaction.atomic():
        # A waiting request first, then the switch: the order in which agreeing to one
        # takes them, so the two never wait for each other.
        if key in TURN_ON_KINDS and not enabled_:
            _cancel_turn_on(key, actor, request)
        elif key in TURN_ON_KINDS and not _agreed:
            _settle_turn_on(key, actor, request)
        row, _created = FeatureSetting.objects.update_or_create(
            key=key,
            defaults={
                "enabled": bool(enabled_),
                "updated_by": None if actor is SYSTEM else actor,
                "updated_at": timezone.now(),
            },
        )
    if key == "claude_connector" and not enabled_:
        # D-CONNECTOR: switched off, every Claude connection ends at once.
        from accounts import connector

        connector.end_all("feature_off", actor=None if actor is SYSTEM else actor, request=request)
    if key in SECOND_PERSON_ON and enabled_ and not was and actor is not SYSTEM and not _agreed:
        from core import approval_rules

        rule = SECOND_PERSON_ON[key]
        basis = approval_rules.fallback(rule, actor, request)
        if basis:
            approval_rules.record_alone(rule, actor, request, "feature.switched", row, basis=basis)
    metadata = {"feature": key, "enabled": bool(enabled_)}
    if key in SECURITY_FEATURES:
        metadata["people"] = security_switch_count(key)
    record_event(
        "feature.switched",
        actor=None if actor is SYSTEM else actor,
        request=request,
        metadata=metadata,
    )
    if key in SECURITY_FEATURES and was != bool(enabled_):
        _tell_board_security_switch(key, bool(enabled_), metadata["people"])
    if request is not None and hasattr(request, "_feature_states"):
        del request._feature_states
    from core import request_cache

    request_cache.forget("features")
    return None
