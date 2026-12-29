"""Every URL is classified and cross-owner access is refused everywhere.

CLAUDE.md: "Every feature ships with cross-owner access tests: owner A must
get 403/404 for owner B's lot ... on every URL and download path."

Adding a URL without classifying it here fails
test_every_named_url_is_classified - by design.
"""

import io
from datetime import timedelta
from unittest import mock

import pytest
from django.db import transaction
from django.urls import get_resolver, reverse
from django.utils import timezone

from accounts import mfa_reset
from accounts import services as account_services
from accounts.models import Invitation, MfaReset, VerificationMethod
from comms.models import SavedDraft
from community import services
from community.models import (
    Account,
    BoardSeat,
    Office,
    OfficeHolding,
    Ownership,
    Person,
    Role,
    RoleAssignment,
    SysadminNomination,
)
from community.tests.factories import LotFactory, PersonFactory, days_ago, make_member
from core.policy import SYSTEM

pytestmark = pytest.mark.django_db

PUBLIC = {
    "home",
    # D-SIGNIN-EASY: the sign-in page reports a canceled passkey prompt (POST,
    # rate limited, a count with the country only).
    "passkey_canceled",
    "healthz",
    "invite_landing",
    "invite_accept",
    # Printed invitation letters (0.55): the letter's code is typed here; a
    # sign-in step, rate limited, the same answer for every wrong code.
    "invite_code",
    # D-OWNER-SETUP: one code per home, then "Which owner are you?" (names on the
    # letter only, after the code; the code lives in the session), and "This
    # wasn't me" from the set-up email (a signed link; GET only explains).
    "invite_who",
    "signup_not_me",
    # D-SIMPLER (owner 2026-12-25): the same for a new passkey or app, from the email
    # about it (signed, 7 days; GET explains, POST only takes access away).
    "mfa_new_method_not_me",
    # Owner 2026-12-21: the break-glass sign-in link printed on the server console
    # (a signed, one-hour, single-use token; GET only explains; accounts.console_link).
    "console_signin",
    # D-PAY-CODE (owner 2026-12-19): a statement's pay code pays that home's
    # amount due without signing in (feature statement_pay_codes, 404 while
    # off; rate limited; only the street address and the amount are shown;
    # payments/tests/test_pay_codes.py checks the rest).
    "pay_code",
    "pay_code_open",
    "pay_guest",
    "pay_guest_return",
    "pay_guest_account",
    # D-VERIFY-PUBLIC (owner card 2026-12-21): check a signed PDF or its
    # certificate code without signing in; genuine or no match, title, signers'
    # names and offices, date; rate limited; documents/tests/test_public_verify.py.
    "public_verify",
    # D-ONE-SHEET (owner 2026-12-23): the certificate of a genuine signing, for its
    # code; a POST with the same limit and the same "no match".
    "public_certificate",
    # D-TEXT-CHOICES (owner card 2026-12-22): the texting terms and privacy
    # promise, which phone companies read before they carry the texts. Fixed
    # words, no form, no owner data; comms/tests/test_text_info.py.
    "text_terms",
    # D-PRIVACY-POLICY (owner 2026-12-22): the privacy policy. No form, no owner
    # data; community/tests/test_privacy_policy.py.
    "privacy_policy",
    "account_setup_expired",
    "login_background_image",
    "login_background_rendition",
    "branding_logo",
    "branding_icon",
    # D182: the tab icon in a color scheme (colors only).
    "scheme_favicon",
    # Can't sign in? (D62): the guided help and its steps are sign-in steps.
    # They show no portal data and nothing about any account (tested below);
    # the setup-link form answers every address the same way.
    "signin_help",
    "signin_help_device",
    "signin_help_setup",
    "signin_help_email",
    "signin_help_locked",
    # Self-service account recovery (D58): the email form, the emailed link
    # and its confirm/finish page are sign-in steps too.
    "recovery_request",
    "recovery_link",
    "recovery_continue",
    # Phone sign-in codes (D164): the sign-in step after the password, open
    # only while that sign-in is under way (allauth's stage), like
    # mfa_authenticate; it shows no number (accounts/tests/test_phone_signin.py).
    "mfa_phone_authenticate",
    # Vendor onboarding (D79, owner-approved exception): the public vendor
    # form. Only a valid emailed link opens a session, bound to one round;
    # that session reaches nothing else (operations/tests/
    # test_vendor_onboarding_public.py iterates every URL).
    "vendor_onboarding_start",
    "vendor_onboarding_form",
    "vendor_onboarding_upload",
    "vendor_onboarding_submit",
    "vendor_onboarding_done",
    # Paper amendment ballots (owner-approved exception, card 2026-12-18,
    # "Photo upload by code; voting signs in"): only a valid QR link opens a
    # session, bound to one home's paper ballot; it takes a photo of the
    # signed ballot and reaches nothing else (governance/tests/
    # test_amendment_paper.py iterates every URL).
    "amendment_photo_start",
    "amendment_photo",
    "amendment_photo_done",
    # The Claude connector (D-CONNECTOR, owner 2026-12-21): called by Claude's servers with no
    # session; the bearer token (or the code with its PKCE verifier) is the credential, the
    # metadata documents are public by the OAuth standards, and every one answers 404 while
    # the board has the connector off (accounts/tests/test_connector.py checks each).
    "oauth_token",
    "oauth_revoke",
    "mcp_endpoint",
    "oauth_server_metadata",
    "oauth_resource_metadata",
    "oauth_resource_metadata_mcp",
}
# Links emailed before sign-in became mandatory (D24): sign-in first, then
# only the neighboring lot's owner is sent on to their review page.
OLD_EMAIL_LINKS = {"signoff_link", "signoff_link_file", "ballot_link"}
# Signed-in account pages provided by allauth (each acts only on the signed-in
# user's own account) plus our enrollment-code page.
OWN_ACCOUNT_PREFIXES = ("account_", "mfa_")
OWN_ACCOUNT = {
    "enroll_with_code",
    # D-SIGNIN-EASY: "Not now" on "Add a passkey on this device?" (a cookie, POST).
    "passkey_later",
    "my_profile",
    # 0.88.0: Change my name and the profile photo, the signed-in person's own
    # (no id).
    "my_name_change",
    "my_photo",
    "export_my_data",
    "owner_preview_stop",
    # Owner setup wizard (D-OWNER-SETUP): the signed-in owner's own steps only.
    "owner_setup",
    "owner_setup_step",
    "contact_method_add",
    # D44: the official notices step acts on the signed-in person only (no id).
    "notice_choice",
    # D164: the signed-in login's own codes by phone (no id in the URL).
    "mfa_phone_setup",
    # D-ASSISTANT: asking acts for the signed-in login only (no id).
    "assistant_ask",
    # D-ACORN-NEWCOMER: hiding Acorn's welcome card marks the signed-in login only (no id).
    "acorn_welcome_hide",
    "mfa_phone_confirm",
    "mfa_phone_remove",
    "sign_out_others",
    # D-SIGNIN-EMAIL: the signed-in login's own sign-in email (no id in the URL).
    "signin_email",
    # 0.57.0 review: a new code to the current number (EXP-003) and the
    # person's own waiting passkeys and apps (BUG-001/002), no id in the URL.
    "mfa_phone_reconfirm",
    "mfa_new_method",
    # 0.60.0: the signed-in login's own reminders, turned off (homeowner side
    # only; 403 for board and staff) or back on; the key names a reminder of
    # a fixed list, never a record (accounts/tests/test_backup_reminder.py).
    "mfa_reminder_dismiss",
    "mfa_reminder_restore",
    # Installable app and alerts (Milestone 4): the manifest and service
    # worker hold nothing personal; the rest act on the signed-in login only.
    "pwa_manifest",
    "pwa_service_worker",
    "push_subscribe",
    "push_unsubscribe",
    # D-TEXT-CHOICES: the signed-in login's own switches, and the sending
    # number's contact card (nothing about any person); no id in either URL.
    "sms_choices",
    "text_contact",
    "sms_start",
    "sms_verify",
    "sms_stop",
    # The statement's "Pay online" QR code (D43): opens the signed-in login's
    # own home only; a hint for another home is ignored.
    "pay_start",
    # Getting started one step per screen (owner, 2026-11-30): the signed-in
    # login's own steps; the key names a step, never a record.
    "getting_started_step",
    "getting_started_go",
    # One how-to's steps: the key names a how-to, never a record, and only one whose task
    # this login may take opens (community/tests/test_howto_search.py).
    "howto",
    # The short link printed on mailed letters (/email, owner 2026-12-02): a
    # redirect only, to the signed-in login's own My profile (no id, no
    # content); signed out it goes to sign-in first, so D79 holds
    # (core/tests/test_prefer_email_box.py).
    "prefer_email",
    # Mark all resolutions read (0.60.0): the signed-in login's own marks only.
    "resolutions_read_all",
    # 0.60: a change kept while the login confirmed it's them, finished once
    # (core.fresh_resume): only this login's own, in this session; any other
    # id goes to the dashboard (core/tests/test_fresh_resume.py).
    "fresh_resume",
    # "Explain finance words" on or off (owner 2026-12-02, D-TERMS): the
    # signed-in login's own display choice, POST only, no id in the URL
    # (ledger/tests/test_finance_words.py).
    "explain_terms",
    # D182: this login's own mode and colour scheme (no id in the URL).
    "appearance_save",
    # D-WEATHER-WIDGET: this login's own weather units, POST only, no id in the URL
    # (community/tests/test_weather_card.py).
    "units_save",
    # D-HELPERS: this login's own helper, POST only, no id in the URL
    # (community/tests/test_helpers.py).
    "helper_save",
    # D-CONNECTOR: the signed-in board member's own Claude connector page and the consent page
    # (no id; a client ID works only for the login that made it).
    "connector_page",
    "oauth_authorize",
}
# Text from board-only or other-lot fixtures that must never reach owner A.
BOARD_ONLY_MARKERS = (
    b"Board only: legal matter",
    b"Board executive session",
    b"pond contractor",
    b"counsel letter",
    b"Lot B drainage survey",
    b"Executive session: litigation",
    b"Lot B wants the 2019 audit",
    b"Draft: special assessment",
    b"Lot B hot tub",
    b"Lot B boat in driveway",
    b"Lot B Buyer Agent",
    b"Lot B leaking gutter",
    b"Board note on lot B",
    b"Lot B pond",
    b"Lot B nephew",
    b"Lot B pavilion party",
    b"Draft survey: special assessment",
    # Reserve plan (reserves): component notes are board only.
    b"Board note on reserve pond liner",
    # Board agenda (D124): a private item and owner B's topic request.
    b"Lot B agenda item",
    b"Lot B agenda topic",
    # Bad-debt write-offs (0.55.0): the board's note on lot B's proposal.
    b"Lot B write-off note",
)
# Pages any member may open; tests check board-only content never shows to owners.
MEMBER_PAGES = {
    "announcements",
    "calendar",
    "directory",
    "documents",
    "meetings",
    "resolutions",
    "records_requests",
    "arc_list",
    "violations",
    "my_account",
    "resales",
    "requests",
    "faq",
    # D-COMMUNITY-GUIDE: everyday facts (trash, utilities), community-wide, no home data.
    "community_guide",
    "signoffs_mine",
    "owner_budget",
    "reservations",
    # Navigation and UX review (ux_nav): hub pages. (About the community,
    # community_info, is a redirect to Our community since 0.89.0:
    # MERGED_REDIRECTS.)
    "voting",
    # Portal search (core.search): see also test_search_never_shows_board_only_content.
    "search",
    # Verify a signed document (D121): any signed-in role; says nothing about
    # a signing unless the copy or its ID matches.
    "signature_verify",
    # Reserve plan (reserves): the adopted plan's summary (now a redirect to
    # Budget and money, streamlining).
    "reserve_summary",
    # Owner help (D73): Help, Welcome, Getting started (the signed-in login's
    # own steps only) and Ask the board (opens the login's own new request).
    "help",
    "welcome",
    "getting_started",
    "getting_started_flow",
    "ask_board",
    # Illustrated guides (owner 2026-12-12): the list of the login's own guides.
    "guides",
    # Capital projects shared with owners (D83): title, status, budget and
    # spent only (ledger/tests/test_finance_options.py checks the rest).
    "community_projects",
    # The home picker's type-ahead (D96): homes and their owners are public
    # within the community (owner's decision); address and owners' names only.
    "home_suggest",
    # Who can do what (D113): the simplified page, resident columns only.
    "who_can_do_what",
    # D124: the published meeting archive and resolutions index (published
    # text only), and the signed-in login's own board topic requests.
    "meetings_archive",
    "archive_resolutions",
    "my_topic_requests",
    # Where our money stands (D130): now a permanent redirect to Budget and
    # money (owner_budget, owner 2026-11-30), association totals only
    # (ledger/tests/test_budget_and_money.py checks the rest).
    "money_stands",
    # Community vendor reviews (D140): approved reviews are community-wide; a
    # resident's own list holds only their own (tests/test_vendor_reviews.py).
    "vendor_reviews",
    "vendor_review_write",
    "vendor_review_mine",
    "vendor_review_suggest",
    # D-VOLUNTEER: the list of activities with the login's own turns and swap
    # requests, and the volunteer terms (the login's own acceptance only).
    "volunteer",
    "volunteer_terms",
    # D-ASSISTANT: the help assistant's page (answers come from public text
    # and the signed-in person's own records only: community/tests/test_assistant*.py).
    "assistant",
    # About Acorn (owner 2026-12-18): the same small print for everyone who may ask him.
    "about_acorn",
    # D-WEATHER-WIDGET: where the weather comes from, the same for everyone signed in
    # (community/tests/test_weather_card.py).
    "weather_help",
    # D-WEATHER-PAGE: the forecast from the last read; the board alone also sees the rain
    # watch (inspection.view) (community/tests/test_weather_page.py).
    "weather_page",
    # Fees and fines (D-FEES, owner 2026-12-17): the association's fee
    # schedule, the same for every home; the board's booking details are
    # shown to finance roles only (ledger/tests/test_fees_and_fines.py).
    "fees_and_fines",
}

# Pictures every signed-in member sees alike, with no id in the URL; 404 until there is one to
# serve, so they are not in MEMBER_PAGES' 200 check.
# D-WEATHER-RADAR: the National Weather Service's radar loop as the worker last read it (no home
# or person data; community/tests/test_weather_radar.py serves it).
MEMBER_PICTURES = {"weather_radar"}

# Governance streamlining (2026-11-26): old list pages that now redirect to
# the one Voting page with their type preselected (bookmarks, emailed links).
VOTING_REDIRECTS = {
    "votes": "/voting/?type=votes",
    "elections": "/voting/?type=elections",
    "surveys": "/voting/?type=surveys",
    # One Who can do what page since 0.56.0 (walkthrough WT-009/WT-032): the
    # old role-map address forwards to it; the full map shows only to the
    # board, manager, auditor and sysadmin.
    "role_map": "/who-can-do-what/",
}

# Merged pages (0.89.0, owner 2026-12-09): the old address redirects
# permanently to the page it became part of, keeping its query string, for
# whoever may open that page; anonymous visitors sign in first.
MERGED_REDIRECTS = {"community_info": "our_community"}

# Detail pages every member may open by design (community-wide, not lot
# data): checked for sign-in and that nothing board-only shows.
COMMUNITY_DETAIL = {
    "election_detail": ("GET", "election"),
    "election_action": ("POST", "election"),
    # Owner help (D73): a "How it works" page and the board's text on it.
    "help_topic": ("GET", None),
    "help_text_save": ("POST", None),
    # D140: a business with an approved review (anyone signed in with community
    # pages reads it) and reporting a review (any resident; the board decides).
    "vendor_review_vendor": ("GET", "review_vendor"),
    "vendor_review_report": ("POST", "review_b"),
    # Amendment voting release 3: a governing document as amended (the
    # adopted text with the owners' amendments in effect; community-wide).
    "amendment_as_amended": ("GET", None),
    # D-VOLUNTEER: an open activity and its turns are community-wide (who holds
    # a turn shows as "Taken" until the reader accepted the volunteer terms).
    "volunteer_activity": ("GET", "volunteer_activity"),
    "volunteer_turn": ("GET", "turn_open"),
    "volunteer_take": ("POST", "turn_open"),
    "volunteer_backup": ("POST", "volunteer_activity"),
    "volunteer_shift_join": ("POST", "shift_open"),
}

# Read marks on resolutions (0.60.0): a public resolution any member may
# read, marked read for the signed-in login only (never anyone else's);
# the daily summary's link marks it and opens Resolutions and policies.
OWN_READ_MARKS = {
    "resolution_read": ("POST", "resolution"),
    "resolution_open": ("GET", "resolution"),
}

# Board and committees (streamlining, owner decision 2026-11-26): every
# resident sees board members' names and offices and each committee's name
# and members by design; topics, tasks, files and contact details never.
# Our community (0.81.0, owner 2026-12-06) shows the same committee names and
# members' names, a directory count (no names) and community-wide rows only.
NAMES_AND_OFFICES = {"board_and_committees", "our_community"}

# name -> (method, kwargs builder key). Every one must refuse owner A when
# pointed at owner B's data, and send anonymous visitors to sign in.
PROTECTED = {
    # Illustrated guides (owner 2026-12-12): an owner may not read the board's guide
    # or its pictures (community/tests/test_guides.py has every role).
    "guide": ("GET", None),
    "guide_picture": ("GET", None),
    # D-ASSISTANT: feedback only on a question asked in this session (404
    # otherwise); What people asked is the board's (no names).
    "assistant_feedback": ("POST", None),
    "assistant_asked": ("GET", None),
    # D-COMMUNITY-GUIDE: the board's pages (community/tests/test_community_guide.py).
    "community_guide_manage": ("GET", None),
    "community_guide_edit": ("POST", None),
    "community_guide_answer": ("POST", None),
    "community_guide_import": ("POST", None),
    "community_guide_export": ("GET", None),
    # D-PRIVACY-POLICY: the board edits the public policy (test_privacy_policy.py).
    "privacy_policy_edit": ("GET", None),
    "assistant_synonym": ("POST", None),
    # D-ASSISTANT-SEND: only this session's own conversation (404 otherwise);
    # it becomes the person's own request (community/tests/test_assistant_send.py).
    "assistant_send": ("GET", None),
    "background_status": ("GET", "background_b"),
    # D203: bulk actions for low-risk items. The confirm step needs the single
    # action's permission (owners get 403 for the board's actions); the result
    # of a batch that sends email is the requester's own (404 to anyone else).
    "bulk_confirm": ("POST", None),
    "bulk_result": ("GET", "bulk_run_b"),
    "my_lot": ("GET", None),
    "lot_list": ("GET", None),
    "lot_detail": ("GET", "lot"),
    "lot_transfer": ("POST", "lot"),
    # Transfer to new owner (owner 2026-12-01): board only, the guided steps.
    "lot_transfer_sale": ("GET", "lot"),
    "lot_transfer_owners": ("POST", "lot"),
    "lot_transfer_review": ("POST", "lot"),
    "lot_transfer_done": ("GET", "lot"),
    # D-SALE-MOVED: a recorded sale moves to another day or is called off.
    "lot_sale_change": ("GET", "lot"),
    "lot_transfer_statement": ("GET", "lot"),
    # BUG-001 (0.58.0 review): a previous owner's notice waiting for an address.
    "lot_transfer_forward": ("GET", "lot"),
    "my_items": ("GET", None),
    "settings_hub": ("GET", None),
    # D145: the work sections' overviews (board and staff only).
    "association_hub": ("GET", None),
    "publish_hub": ("GET", None),
    "property_hub": ("GET", None),
    "finance_more": ("GET", None),
    "finance_overview": ("GET", None),
    "proxy_grant": ("POST", "executive_meeting"),
    # 0.95.0 (D-STATUTE-0.95): § 5308(e) recordings and the § 5309(a)(2)
    # quorum record are the board's (meeting.manage); the § 5306(a)(6)(ii)
    # reviewer and absentee count are the board's or the named reviewer's.
    "meeting_recording_add": ("POST", "executive_meeting"),
    "meeting_no_quorum": ("POST", "executive_meeting"),
    "vote_reviewer": ("POST", "draft_vote"),
    "vote_certify": ("POST", "draft_vote"),
    "proxy_revoke": ("POST", "proxy_b"),
    "consents": ("GET", None),
    "consent_detail": ("GET", "consent"),
    "compliance": ("GET", None),
    "onboarding": ("GET", None),
    "arc_signoff_action": ("POST", "arc_b"),
    "arc_signoff_form": ("GET", "arc_b"),
    # 0.71.0: paper forms emailed to the Inbox (reviewers and the board only).
    "arc_paper_check": ("POST", "arc_b"),
    "arc_paper_file": ("GET", "arc_b"),
    "arc_paper_application": ("GET", None),
    "arc_neighbors": ("GET", None),
    # D176: Import home neighbors (board only, arc.configure).
    "arc_neighbor_import": ("GET", None),
    "arc_neighbor_template": ("GET", None),
    "arc_neighbor_export": ("GET", None),
    "arc_neighbor_import_detail": ("GET", None),
    "arc_neighbor_import_run": ("POST", None),
    "arc_neighbor_import_rescan": ("POST", None),
    "arc_neighbor_import_remove": ("POST", None),
    "arc_neighbor_import_file": ("GET", None),
    "signoff_detail": ("GET", "signoff_b"),
    "signoff_file": ("GET", "signoff_b"),
    "seat_nomination_decide": ("POST", "seat_proposal"),
    "roster": ("GET", None),
    "contracts": ("GET", None),
    "automations": ("GET", None),
    "automations_together": ("GET", None),
    "contract_detail": ("GET", "contract"),
    "contract_action": ("POST", "contract"),
    "account_change_request": ("POST", "account_b"),
    "account_change_withdraw": ("POST", "change_b"),
    "account_change_decide": ("POST", "change_b"),
    "account_change_deed": ("GET", "owner_change_b"),
    "arc_project_types": ("GET", None),
    "arc_approval_wording": ("GET", None),
    "committees": ("GET", None),
    # 0.78.0: My committees (current members only) and the board's setup pages.
    "my_committees": ("GET", None),
    "committees_manage": ("GET", None),
    "committee_manage": ("GET", "committee_b"),
    "committee_detail": ("GET", "committee_b"),
    "committee_action": ("POST", "committee_b"),
    "committee_survey_create": ("POST", "committee_b"),
    "committee_task_close": ("POST", "committee_b"),
    "committee_topic_detail": ("GET", "topic_b"),
    "committee_member_end": ("POST", "membership_b"),
    "committee_upload": ("POST", "committee_b"),
    # The social committee (owner 2026-12-04, 0.72.0): another committee's
    # settings, proposals, spending, inbox and events are 404; a person's
    # conversation with a committee is theirs and the committee's only.
    "committee_settings_save": ("POST", "social_b"),
    "committee_sender_propose": ("POST", "social_b"),
    "committee_sender_decide": ("POST", "sender_proposal_b"),
    "committee_spending": ("GET", "social_b"),
    "committee_inbox": ("GET", "social_b"),
    "committee_conversation": ("GET", "conversation_b"),
    # Writing to a committee needs a social committee (owner A may write to
    # one: their own conversation); a general committee is 404.
    "committee_conversation_start": ("POST", "committee_b"),
    "social_event_new": ("GET", "social_b"),
    "social_event_edit": ("GET", "social_event_b"),
    "social_event_cancel": ("POST", "social_event_b"),
    "social_event_announce": ("GET", "social_event_b"),
    # Committee events, the sign-up sheet (0.73.0): B's committee-only event and
    # its wanted item are invisible to owner A (404); A is no committee member.
    "committee_event_new": ("GET", "committee_b"),
    "committee_event_edit": ("GET", "committee_event_b"),
    "event_want_add": ("POST", "event"),
    "event_want_signup": ("POST", "want_b"),
    "event_want_action": ("POST", "want_b"),
    "folder_create": ("POST", None),
    "document_move": ("POST", "board_document"),
    "request_detail": ("GET", "request_b"),
    "request_attach": ("POST", "request_b"),
    # D184 follow-up: only its raiser changes who sees it (cross-owner: 404).
    "request_sharing": ("POST", "request_b"),
    "request_file": ("GET", "request_b"),
    "request_action": ("POST", "request_b"),
    "request_assign": ("POST", "request_b"),
    "request_work_order": ("POST", "request_b"),
    "thread_post": ("POST", "request_b"),
    # Association inbox (0.70.0): "Confirm and add to the thread" on B's request.
    "thread_email_confirm": ("POST", "request_b"),
    # Replies to several people and Anonymous mode (0.73.0, D-MULTI-REPLY):
    # B's request is out of A's scope (404); the conversation page is only
    # for someone the board added to it.
    "thread_reply_many": ("POST", "request_b"),
    "thread_participant_end": ("POST", "request_b"),
    "thread_outside_revoke": ("POST", "request_b"),
    "thread_anonymous": ("POST", "request_b"),
    "thread_discard": ("POST", "request_b"),
    "thread_conversation": ("GET", "request_b"),
    "follow_up_set": ("POST", "violation_b"),
    "lot_account_number": ("POST", "account_b"),
    "lot_account_contact_add": ("POST", "account_b"),
    "lot_account_contact_end": ("POST", "account_contact_b"),
    "contact_method_remove": ("POST", "contact_method_b"),
    "contact_method_notices": ("POST", "contact_method_b"),
    "my_history": ("GET", None),
    # A former owner's own period by its index in their roles (WT-010).
    "my_history_statement_pdf": ("GET", None),
    "board_home": ("GET", None),
    "owner_preview_start": ("POST", None),
    "person_preview_start": ("POST", "person"),
    "branding_settings": ("GET", None),
    # The lot map's street names (owner 2026-12-10): a board member.
    "lot_map_settings": ("GET", None),
    # Microsoft Clarity (board or sysadmin) and Site use (board): owner 2026-12-05.
    "clarity_settings": ("GET", None),
    # D182: a sysadmin's site default color scheme.
    "site_scheme": ("GET", None),
    "site_use": ("GET", None),
    "site_use_export": ("GET", None),
    "feature_settings": ("GET", None),
    "approvals": ("GET", None),
    "people": ("GET", None),
    "person_detail": ("GET", "person"),
    # Change name (owner, 2026-12-02): the board's page (Change my name, 0.88.0,
    # has no id: OWN_ACCOUNT).
    "person_name_change": ("GET", "person"),
    # 0.88.0: a person's photo, to themselves or the directory when shown
    # (community.profile_photo.can_view); B's owner gets 404.
    "profile_photo": ("GET", "person"),
    # Merge duplicate people (D-MERGE, owner 2026-12-02): board only.
    "person_merge": ("GET", "person"),
    "person_merge_confirm": ("GET", "person"),
    "person_merged": ("GET", "merged_person"),
    "person_merge_proposal": ("GET", "merge_proposal"),
    "person_merge_decide": ("POST", "merge_proposal"),
    "person_unmerge": ("GET", "person_merge"),
    # D-SUSPEND: suspend and remove a login (board; the sysadmin suspends
    # board and staff logins only); owners get 403 and nothing changes.
    "suspended_logins": ("GET", None),
    "login_suspend": ("POST", "login_b"),
    "login_suspend_staff": ("POST", None),
    "login_remove_propose": ("POST", "login_b"),
    "login_suspension_confirm": ("POST", "suspension_b"),
    "login_suspension_lift": ("POST", "suspension_b"),
    "login_removal_decide": ("POST", "removal_b"),
    "person_add_ownership": ("POST", "person"),
    "person_add_seat": ("POST", "person"),
    "person_add_office": ("POST", "person"),
    "person_add_role": ("POST", "person"),
    "sysadmin_nominate": ("POST", "person"),
    "ownership_end": ("POST", "ownership"),
    "seat_end": ("POST", "seat"),
    "office_end": ("POST", "office"),
    "role_end": ("POST", "role"),
    "nomination_decide": ("POST", "nomination"),
    "invitations": ("GET", None),
    # BUG-001: the board confirms new passkeys and apps of people with a role.
    "new_method_confirmations": ("GET", None),
    "invite_person": ("POST", "person"),
    # Roll-out (0.55): board only; owners get 403.
    "rollout": ("GET", None),
    # Owner 2026-12-19: practice runs of the owner setup steps, for whoever sends invitations.
    "owner_setup_try": ("GET", None),
    "rollout_send": ("GET", None),
    "rollout_remind": ("POST", None),
    "rollout_letters": ("POST", None),
    "rollout_letters_mailed": ("POST", None),
    "rollout_letters_mail": ("POST", None),
    "rollout_email_requests_mail": ("POST", None),
    "invitation_action": ("POST", "invitation"),
    "reset_start": ("POST", "person"),
    "reset_decide": ("POST", "reset"),
    # D58: a board page about one recovery (owners get 403).
    "recovery_board": ("GET", "recovery_b"),
    # D104: shorten a recovery's wait (board only, then a fresh second factor).
    "recovery_shorten": ("GET", "recovery_b"),
    "recovery_shorten_decide": ("POST", "recovery_b"),
    "sysadmin_activity": ("GET", None),
    # What happened (owner 2026-12-02): the board-wide activity feed; owners 404.
    "board_activity": ("GET", None),
    # 0.109.0 (D-ACTIVITY, D-SENDS): the full activity log (board, auditor)
    # and sends and deliveries (board, manager, auditor); owners are refused.
    "activity_log": ("GET", None),
    "sends": ("GET", None),
    # D-SYSADMIN (owner 2026-12-18): System administration and its area
    # pages; System status and Server tasks now send their viewers there.
    "sysadmin_home": ("GET", None),
    "sysadmin_area": ("GET", None),
    # D-HELPER-INSIGHTS (owner 2026-12-18): Helper insights, sysadmins only.
    "helper_insights": ("GET", None),
    # Owner 2026-12-20: answer a group of unanswered questions there, into the
    # Community guide (sysadmin and community_guide.edit; 404 while the guide is off).
    "helper_insights_answer": ("POST", None),
    # D-SIGNIN-EASY (owner 2026-12-21): Sign-in insights and removing passwords, sysadmins only.
    "signin_insights": ("GET", None),
    "password_purge": ("POST", None),
    # D-SERVICE-COSTS (owner 2026-12-22): Outside service costs, board and sysadmin.
    "service_costs": ("GET", None),
    # D-CONNECTOR: Claude connections, sysadmins only.
    "connector_admin": ("GET", None),
    "system_status": ("GET", None),
    # D141: the release notes review before an install (sysadmins; 403 for
    # everyone else, as System status).
    "system_update_review": ("GET", None),
    "server_tasks": ("GET", None),
    # D91: Restart the portal (sysadmins; then a fresh sign-in check).
    "system_restart": ("POST", None),
    # The email usage counter's limits (0.87.0): board or sysadmin, POST only.
    "email_limits": ("POST", None),
    # D116: the Homeowner / Board Mode switch (404 for owners) and Manage voting.
    "ui_mode": ("POST", None),
    "ui_mode_dismiss": ("POST", None),
    "voting_manage": ("GET", None),
    # D98: Restore from a backup (sysadmins; then a fresh passkey or authenticator check).
    "backup_restore": ("POST", None),
    # D118: Backup schedule and retention (the board reads, sysadmins change it).
    "backup_schedule": ("GET", None),
    # 0.80.0: Show the last update log (the board reads, sysadmins fetch it).
    "server_update_log": ("POST", None),
    # D132: the test box page (board and sysadmins; steps need a fresh second
    # factor) and paused jobs run by hand (sysadmins, test box only).
    "test_copy": ("POST", None),
    "paused_job_run": ("POST", None),
    # D93: Keys and connections (sysadmins; a key change also the board).
    "keys_connections": ("GET", None),
    "keys_service": ("POST", None),
    "keys_change": ("POST", None),
    # D148: bank connections (sysadmins; then a fresh passkey or authenticator check).
    "keys_bank_connections": ("POST", None),
    # D136: server set-up from the browser (sysadmins; then a fresh passkey or
    # authenticator check; a request's page also the board, who decide on it).
    "server_secret": ("POST", None),
    "host_task_detail": ("POST", None),
    # D-EMERGENCY-SHEET: sysadmins and the board see it; only a sysadmin prints.
    "emergency_sheet": ("POST", None),
    "emergency_sheet_print": ("POST", None),
    "emergency_sheet_lines": ("POST", None),
    # D-FAILED-WORK: the board and sysadmins.
    "failed_work": ("POST", None),
    # D-JOB-TIMES: the board reads every job's time; only sysadmins change one.
    "scheduled_jobs": ("GET", None),
    "job_time": ("POST", None),
    "autoschedule": ("POST", None),
    "restart_window": ("POST", None),
    "recovery_kit": ("POST", None),
    "recovery_kit_download": ("POST", None),
    "recovery_kit_restore": ("POST", None),
    "file_store": ("POST", None),
    "system_repair": ("POST", None),
    "server_reboot": ("POST", None),
    # D137: the disaster recovery test (sysadmins; then a fresh second factor).
    "dr_test": ("POST", None),
    # 0.52.0: Back up now (sysadmins; then a fresh second factor).
    "backup_now": ("POST", None),
    # D178: Make this the production site (sysadmins; a POC install only,
    # 404 elsewhere; then a fresh second factor; core/tests/test_make_production.py).
    "make_production": ("POST", None),
    # D198: Use preview (sysadmins; 404 on the production stage; then a fresh
    # second factor; core/tests/test_release_preview.py).
    "system_preview": ("POST", None),
    # D74: the incident timeline (sysadmins); bounced email actions (board,
    # and board or manager for the paper copy).
    "ops_timeline": ("GET", None),
    # Error reports (0.82.0, owner 2026-12-07): sysadmins only; owners 403.
    "error_reports": ("GET", None),
    "error_reports_export": ("POST", None),
    # D107: provider test history (sysadmins).
    "provider_checks": ("GET", None),
    # D108: incidents (board and sysadmins; auditor reads).
    "incidents": ("GET", None),
    "incident_detail": ("GET", None),
    # D110: one history per subject; owner A gets 404 for lot B's and 403
    # for staff-only subjects.
    "timeline_lot": ("GET", "lot"),
    # D119: the township permit upload and check (lot B's request: 404).
    "arc_permit": ("POST", "arc_b"),
    "arc_size": ("POST", "arc_b"),
    "arc_permit_decide": ("POST", "arc_b"),
    # D120: documents of a vote, election or survey: the board manages them
    # (owners 403); the frozen files of a draft or one with none are 404.
    "vote_documents": ("POST", "draft_vote"),
    "election_documents": ("POST", "election"),
    "survey_documents": ("POST", "draft_survey"),
    "vote_document_file": ("GET", "draft_vote"),
    "election_document_file": ("GET", "election"),
    "survey_document_file": ("GET", "draft_survey"),
    "timeline_account": ("GET", "account_b"),
    "timeline_arc": ("GET", "arc_b"),
    "timeline_violation": ("GET", "violation_b"),
    "timeline_request": ("GET", "request_b"),
    "timeline_vendor": ("GET", "vendor"),
    "timeline_invoice": ("GET", "invoice"),
    "timeline_election": ("GET", "election"),
    "person_email_bounce_clear": ("POST", "person"),
    # Owner 2026-12-02: the board records a person's mailing address for post.
    "person_mailing_address": ("POST", "person"),
    # D54 addendum (owner 2026-12-07): the board sets the email on record
    # of someone who has not signed up.
    "person_email": ("POST", "person"),
    # D-NOLOGIN (owner 2026-12-17): the board records an owner's request for email.
    "person_delivery": ("POST", "person"),
    "person_delivery_decide": ("POST", None),
    # Add as tester (D163 addendum): board, test systems only (404 elsewhere).
    "person_add_tester": ("POST", "person"),
    "bounce_paper_done": ("POST", "lot"),
    # D140: another resident's review cannot be changed or withdrawn; the board's
    # pages (moderation, deciding, merging, trades, details) are not for owners.
    "vendor_review_edit": ("GET", "review_b"),
    # D-VOLUNTEER: another volunteer's turn, swap, done record and photos; the
    # committee's and board's pages (operations/tests/test_volunteering.py).
    "volunteer_done": ("POST", "turn_b"),
    "volunteer_back_out": ("POST", "turn_b"),
    "volunteer_swap_ask": ("POST", "turn_b"),
    "volunteer_turn_ics": ("GET", "turn_b"),
    "volunteer_swap": ("GET", "swap_b"),
    "volunteer_swap_answer": ("POST", "swap_b"),
    "volunteer_offer_take": ("POST", "swap_b"),
    "volunteer_swap_withdraw": ("POST", "swap_b"),
    "volunteer_photo": ("GET", "done_b"),
    "volunteer_board": ("GET", None),
    "volunteer_new": ("GET", None),
    "volunteer_terms_adopt": ("GET", None),
    "volunteer_manage": ("GET", "volunteer_activity"),
    "volunteer_edit": ("GET", "volunteer_activity"),
    "volunteer_state": ("POST", "volunteer_activity"),
    "volunteer_assign": ("POST", "turn_b"),
    # D-VOLUNTEER-KINDS: another volunteer's shift, a request for help sent to a list
    # the reader is not on, its record and photos; the committee's pages.
    "volunteer_shift_leave": ("POST", "shift_b"),
    "volunteer_shift_ics": ("GET", "shift_b"),
    "volunteer_call": ("GET", "call_b"),
    "volunteer_call_answer": ("POST", "call_b"),
    "volunteer_call_done": ("POST", "call_b"),
    "volunteer_work_photo": ("GET", "work_b"),
    "volunteer_shift_new": ("POST", "shift_activity"),
    "volunteer_shift_edit": ("GET", "shift_b"),
    "volunteer_shift_cancel": ("POST", "shift_b"),
    "volunteer_shift_person": ("POST", "shift_b"),
    "volunteer_shift_record": ("POST", "shift_b"),
    "volunteer_ask": ("POST", "call_activity"),
    "volunteer_call_cancel": ("POST", "call_b"),
    "vendor_review_photo": ("GET", "photo_b"),
    "vendor_review_photo_add": ("POST", "review_b"),
    "vendor_review_photo_remove": ("POST", "photo_b"),
    "vendor_review_photo_decide": ("POST", "photo_b"),
    "vendor_review_action": ("POST", "review_b"),
    "vendor_review_moderation": ("GET", None),
    "vendor_review_decide": ("POST", "review_b"),
    "vendor_review_merge": ("GET", None),
    "vendor_review_merge_undo": ("POST", "review_vendor"),
    "vendor_review_vendor_edit": ("GET", "review_vendor"),
    "vendor_review_trade": ("POST", None),
    "demo_data": ("POST", None),  # 404 unless demo data is allowed; sysadmins only (D53)
    # Demo mode (D97): 404 off the POC (and in these tests); board and
    # sysadmin only, to seeded personas only (core/tests/test_demo_mode.py).
    "demo_switch": ("POST", None),
    "demo_switch_back": ("POST", None),
    "community_settings": ("GET", None),
    # Community setup wizard (D51): board only.
    "setup_home": ("GET", None),
    "setup_start": ("POST", None),
    "setup_step": ("GET", None),
    # D-SCAN-TEXT: the scanned-text check list, its page pictures, checking a line and
    # reading again: board only, checked before any lookup (community/tests/test_scantext.py).
    "setup_scan_check": ("GET", None),
    "setup_scan_page_picture": ("GET", None),
    "setup_scan_check_line": ("POST", None),
    "setup_scan_read_again": ("POST", None),
    # D-CONFIG: start from an exported configuration (board, a blank install
    # only) and Settings -> Export configuration (board or sysadmin); both
    # ask for a fresh check (community/tests/test_config_transfer.py).
    "setup_import": ("POST", None),
    "config_export": ("POST", None),
    # D-COMPARE: Settings -> Compare portals (board or sysadmin;
    # community/tests/test_settings_compare.py).
    "config_compare": ("POST", None),
    # Import homes and owners (D54): board only.
    "register_import": ("GET", None),
    "register_template": ("GET", None),
    # D54 addendum (owner 2026-12-07): the current register, board only.
    "register_export": ("GET", None),
    "register_import_detail": ("GET", None),
    "register_import_run": ("POST", None),
    "register_import_rescan": ("POST", None),
    "register_import_remove": ("POST", None),
    "register_import_file": ("GET", None),
    "community_rule_save": ("POST", None),
    # D-RULESBOOK (0.103): the settings workbook, board only.
    "rules_workbook": ("GET", None),
    "rules_workbook_download": ("GET", None),
    "rules_workbook_apply": ("POST", None),
    # B1 (0.103): every setting that needs attention.
    "setup_needs": ("GET", None),
    "dues_schedule_cancel": ("POST", "dues_rate"),
    # D-PROPOSE-AMOUNT (0.115): the board confirms a held change with its resolution.
    "community_profile_save": ("POST", None),
    "common_area_save": ("POST", None),
    "announcement_detail": ("GET", "board_announcement"),
    # A mailed announcement's letter as a PDF (0.83.0): whoever may read it; else 404.
    "announcement_pdf": ("GET", "board_announcement"),
    # The board's correction and take-down (comms/tests/test_announcement_change.py).
    "announcement_correct": ("POST", "board_announcement"),
    "announcement_take_down": ("POST", "board_announcement"),
    # Save as draft (D-DRAFTS): only its writer deletes one; anyone else's is 404.
    "draft_delete": ("POST", "board_draft"),
    # Hide from my dashboard (owner, 2026-12-02): out of audience is 404.
    "announcement_dashboard": ("POST", "board_announcement"),
    "event_cancel": ("POST", "event"),
    "tasks": ("GET", None),
    "task_close": ("POST", "task"),
    # D-ADD-DOC: a board task's notice (documents/tests/test_add_document.py).
    "task_file": ("GET", None),
    "document_detail": ("GET", "lot_b_document"),
    "document_download": ("GET", "lot_b_document"),
    "document_version_download": ("GET", "board_document"),
    "document_add_version": ("POST", "board_document"),
    "document_archive": ("POST", "board_document"),
    "meeting_detail": ("GET", "executive_meeting"),
    "meeting_action": ("POST", "executive_meeting"),
    # The guided meeting (0.71.0 part C, D-LIVE): the board's live page,
    # its changes and the screen-share window are board and manager only;
    # owners watching read meeting_live_status on meetings they may open
    # (an executive session is 404); phone_votes is the board's own.
    "meeting_live": ("GET", "executive_meeting"),
    "meeting_live_action": ("POST", "executive_meeting"),
    "meeting_live_status": ("GET", "executive_meeting"),
    "meeting_present": ("GET", "executive_meeting"),
    # D-FORWARD (owner 2026-12-12): the chair's "Bring forward an item" page.
    "meeting_live_forward": ("GET", "executive_meeting"),
    "phone_votes": ("GET", None),
    # Owner 2026-12-20: "Word it as a motion" (the board's; JSON only).
    "word_motion": ("POST", None),
    # D-MOTION-DRAFT: "Draft a motion / a full resolution" (board and manager; JSON only).
    "agenda_draft_motion": ("POST", None),
    # 0.90.0 (D195, D196): the "I'm here" page a check-in code leads to, the
    # check-in screen and its steps open only on meetings the person may see
    # (an executive session is 404 to owners); the minutes' review is the
    # board's; an action item is its assignee's (or the board's and manager's).
    "meeting_here": ("GET", "executive_meeting"),
    "meeting_checkin": ("GET", "executive_meeting"),
    "meeting_checkin_action": ("POST", "executive_meeting"),
    # Attendance (owner 2026-12-16): "I'm leaving" on a meeting one may open;
    # the attendance log (PDF or spreadsheet) for the board and manager only.
    "meeting_leave": ("POST", "executive_meeting"),
    "meeting_attendance_log": ("GET", "executive_meeting"),
    # The portal's join page (owner 2026-12-16, D-JOIN): anyone who may open
    # the meeting; an executive session, the board only.
    "meeting_join": ("GET", "executive_meeting"),
    "live_minutes": ("GET", "executive_meeting"),
    # D-MINUTES-COPY: board and manager only; owners get 404.
    "certified_minutes": ("GET", "executive_meeting"),
    "certified_minutes_file": ("GET", "executive_meeting"),
    "action_item": ("GET", "action_item_b"),
    # Board agenda (D124): board and manager only; owners get 404.
    "board_agenda": ("GET", None),
    # 0.94.0: the base operational calendar, board and manager only; owners get 404.
    "base_calendar": ("GET", None),
    # Redirects to Decisions waiting for you (D134) for the board only.
    "agenda_decisions": ("GET", None),
    # D134: every decision waiting on a board member, one page; board only.
    "decisions": ("GET", None),
    "agenda_item": ("GET", "agenda_item"),
    "agenda_sign": ("POST", "agenda_item"),
    "agenda_vote_record": ("POST", "agenda_item"),
    # D204: put a violation (or another record source) on the board agenda.
    "agenda_source_put": ("POST", "violation_b"),
    # Decision 3 (0.69.0): now the meeting workspace's Agenda step; GET
    # redirects there for the board and manager, owners still get 404.
    "meeting_agenda": ("GET", "packet_meeting"),
    # Not published yet: 404 for everyone.
    "meetings_archive_meeting": ("GET", "packet_meeting"),
    "topic_request_withdraw": ("POST", "agenda_topic_b"),
    "topic_request_file": ("GET", "agenda_topic_b"),
    "records_request_detail": ("GET", "records_request_b"),
    "records_request_action": ("POST", "records_request_b"),
    # 0.88.0: share a portal document with a records request (board or manager).
    "records_request_share": ("POST", "records_request_b"),
    "vote_detail": ("GET", "draft_vote"),
    "vote_action": ("POST", "draft_vote"),
    # Who has voted (D61): board and manager only.
    "vote_who_voted_csv": ("GET", "draft_vote"),
    # Amendment ballots (2026-12-18): a draft is invisible to owners (404);
    # creating one is the board's (403).
    "amendment_new": ("GET", None),
    "amendment_ballot": ("GET", "draft_amendment_ballot"),
    "amendment_booklet": ("GET", "draft_amendment_ballot"),
    "amendment_ballot_edit": ("POST", "draft_amendment_ballot"),
    "amendment_sections": ("POST", "draft_amendment_ballot"),
    "amendment_add": ("GET", "draft_amendment_ballot"),
    "amendment_edit": ("GET", "draft_amendment_ballot"),
    "amendment_remove": ("POST", "draft_amendment_ballot"),
    "amendment_teller": ("POST", "draft_amendment_ballot"),
    "amendment_open": ("POST", "draft_amendment_ballot"),
    "amendment_cast": ("POST", "draft_amendment_ballot"),
    "amendment_certify": ("POST", "draft_amendment_ballot"),
    # Paper amendment ballots: the ballot's independent teller only.
    "amendment_paper_scan": ("GET", "draft_amendment_ballot"),
    "amendment_paper_file": ("GET", "draft_amendment_ballot"),
    "amendment_paper_mailed": ("POST", "draft_amendment_ballot"),
    # Signed copies of online ballots (2026-12-19): the home's owners only.
    "amendment_copy_file": ("GET", "draft_amendment_ballot"),
    "amendment_copy_make": ("POST", "draft_amendment_ballot"),
    # Recording passed amendments: the board only.
    "amendment_instrument": ("GET", "draft_amendment_ballot"),
    "amendment_signed": ("POST", "draft_amendment_ballot"),
    "amendment_recorded": ("POST", "draft_amendment_ballot"),
    "election_who_voted_csv": ("GET", "election"),
    # Surveys (M5): a draft is invisible to owners; board steps are refused.
    "survey_detail": ("GET", "draft_survey"),
    "survey_action": ("POST", "draft_survey"),
    "survey_question_action": ("POST", "draft_survey_question"),
    "survey_results": ("GET", "draft_survey"),
    "survey_export": ("GET", "draft_survey"),
    "arc_detail": ("GET", "arc_b"),
    "arc_edit": ("POST", "arc_b"),
    "arc_action": ("POST", "arc_b"),
    "arc_decide": ("POST", "arc_b"),
    "arc_position": ("POST", "arc_b"),
    "arc_attach": ("POST", "arc_b"),
    # 0.88.0: the applicant removes a file from a draft; reminders to vote.
    "arc_file_remove": ("POST", "arc_b"),
    "arc_remind": ("POST", "arc_b"),
    "arc_file": ("GET", "arc_b"),
    "arc_letter": ("GET", "arc_b"),
    # D-ARC-ACK: an owner of the home acknowledges; the board stops reminders.
    "arc_approval_acknowledge": ("POST", "arc_b"),
    "arc_approval_stop": ("POST", "arc_b"),
    "arc_affected": ("POST", "arc_b"),
    "violation_detail": ("GET", "violation_b"),
    "violation_action": ("POST", "violation_b"),
    "violation_respond": ("POST", "violation_b"),
    "violation_photo": ("POST", "violation_b"),
    "violation_file": ("GET", "violation_b"),
    "violation_letter": ("GET", "violation_b"),
    # Send an owner-addressed PDF by email or mail (0.71.0): the page's own
    # scoped queryset and permission (comms/tests/test_document_send.py).
    "document_send": ("POST", "violation_b"),
    "vendors": ("GET", None),
    "vendor_detail": ("GET", "vendor"),
    "work_orders": ("GET", None),
    "work_order_detail": ("GET", "work_order"),
    "work_order_action": ("POST", "work_order"),
    "work_order_file": ("GET", "work_order"),
    "work_order_send": ("POST", "work_order"),
    "work_order_pdf": ("GET", "work_order"),
    # D-INSPECT: inspections and upkeep (board, manager, auditor; a
    # facilities volunteer only their own committee's plans).
    "inspections": ("GET", None),
    "inspection_records": ("GET", None),
    "inspection_plan_new": ("GET", None),
    "inspection_plan": ("GET", "inspection_plan"),
    "inspection_plan_edit": ("GET", "inspection_plan"),
    "inspection_plan_action": ("POST", "inspection_plan"),
    "inspection_detail": ("GET", "inspection"),
    "inspection_photo": ("GET", "inspection"),
    "inspection_photo_remove": ("POST", "inspection"),
    "inspection_report": ("POST", "inspection"),
    "inspection_report_file": ("GET", "inspection"),
    "inspection_note": ("POST", "inspection"),
    "inspection_finding_action": ("POST", "inspection"),
    "invoices": ("GET", None),
    # G-11 (0.103): the Treasurer's monthly disbursement register.
    "treasurer_register": ("GET", None),
    "invoice_detail": ("GET", "invoice"),
    "invoice_action": ("POST", "invoice"),
    "invoice_file": ("GET", "invoice"),
    # D-BILL-READ: an uploaded bill, its check page and file (invoice.enter).
    "invoice_bill_upload": ("POST", None),
    "invoice_bill": ("GET", None),
    "invoice_bill_file": ("GET", None),
    "invoice_bill_action": ("POST", None),
    "charge_accept": ("POST", None),  # D-USE-CHARGES: a vendor's bank charge
    "my_statement_pdf": ("GET", "lot_id_b"),
    # D202: the yearly summary, the reader's own eras only (another home: 404).
    "my_yearly_summary": ("GET", "lot_id_b"),
    "my_yearly_summary_pdf": ("GET", "lot_id_b"),
    "ledger_home": ("GET", None),
    "record_payments": ("GET", None),
    "lot_ledger": ("GET", "lot"),
    "lot_ledger_action": ("POST", "lot"),
    # Charge-backs (0.54.0): board pages; owners are refused before any lookup.
    "lot_chargeback": ("GET", "lot"),
    "chargeback_detail": ("GET", None),
    "chargeback_file": ("GET", None),
    "lot_statement_pdf": ("GET", "lot"),
    # Owner 2026-12-02: send one home's statement now (statements.send).
    "lot_statement_send": ("GET", "lot"),
    # D202: the board's yearly summary (finance.view), every era marked.
    "lot_yearly_summary": ("GET", "lot"),
    "lot_yearly_summary_pdf": ("GET", "lot"),
    "lot_notice_pdf": ("GET", "lot"),
    "letters_settings": ("GET", None),
    # The welcome letter sample (D157): letters.manage only.
    "welcome_letter_preview": ("GET", None),
    "collections": ("GET", None),
    # Collection policy timeline and returned checks (0.55.0): staff pages;
    # owners are refused before any lookup.
    "collection_step": ("POST", "lot"),
    # Owner 2026-12-02: a former owner's dormant account (board, collections.manage).
    "former_owner_step": ("POST", "account_b"),
    # Go-live (D169): board only; owners are refused before any lookup.
    "collection_carry_over": ("POST", "lot"),
    "opening_statements": ("GET", None),
    # G4 (go-live plan): opening balances (board).
    "ledger_opening_import": ("GET", None),
    "opening_statement_sample": ("GET", None),
    "opening_statement_resend": ("POST", "account_b"),
    "double_payments": ("GET", None),
    "double_payment_check": ("POST", "account_b"),
    "collection_referral_packet": ("GET", "collection"),
    "returned_check": ("GET", None),
    "collection_detail": ("GET", "collection"),
    "collection_action": ("POST", "collection"),
    "collection_letter": ("POST", "collection"),
    "collection_paper_copy": ("POST", "collection"),
    "collection_mailing_cost": ("POST", "collection"),
    "collection_notice_pdf": ("GET", "collection"),
    # Bad-debt write-offs (0.55.0): board, manager, auditor; owners never
    # see a proposal (404) and cannot propose (403).
    "writeoffs": ("GET", None),
    "writeoff_new": ("GET", "lot"),
    "writeoff_detail": ("GET", "writeoff_b"),
    "writeoff_action": ("POST", "writeoff_b"),
    # What the association owes (0.55.0): finance readers only.
    "payables_aging": ("GET", None),
    "vendor_statement": ("GET", "vendor"),
    "vendor_statement_csv": ("GET", "vendor"),
    "accounting": ("GET", None),
    "accounting_export": ("GET", None),
    "accounting_1099": ("GET", None),
    "reconcile": ("GET", None),
    "budgets": ("GET", None),
    "budget_detail": ("GET", "budget"),
    "resale_detail": ("GET", "resale_b"),
    "resale_action": ("POST", "resale_b"),
    "resale_pdf": ("GET", "resale_b"),
    "reports": ("GET", None),
    "report_run": ("GET", "report"),
    # Text alerts (Milestone 4; the feature is switched on in world()).
    "urgent_notice": ("GET", None),
    # Reservations, access review, retention (Milestone 4)
    "reservation_detail": ("GET", "reservation_b"),
    "reservation_action": ("POST", "reservation_b"),
    "reservation_settings": ("GET", None),
    "reservation_area_save": ("POST", "area"),
    "access_review": ("GET", None),
    "access_review_record": ("POST", None),
    # Sign-in methods CSV (owner 2026-12-07): the board only; owners 403.
    "people_signin_methods": ("GET", None),
    "retention": ("GET", None),
    "retention_run": ("POST", None),
    # Meeting packets (M5): the build page is for builders; the board packet's
    # .zip lives on a meeting owners can see, and must still refuse them.
    # Decision 3 (0.69.0): GET redirects builders to the workspace's Packet
    # step (POST still builds here); owners are refused as before.
    "meeting_packet": ("GET", "executive_meeting"),
    "meeting_packet_zip": ("GET", "board_packet"),
    # Event RSVPs and volunteer sign-ups (rsvp): a board-only event's pages
    # are 404 for owners; the board side is 403.
    "event_detail": ("GET", "event"),
    "event_rsvp": ("POST", "event"),
    "event_rsvp_settings": ("POST", "event"),
    "event_slot_add": ("POST", "event"),
    "event_slot_action": ("POST", "event_slot"),
    "event_rsvp_export": ("GET", "event"),
    # The head count per household and "Who's bringing what" (0.77.0): a
    # board-only event is 404 for owner A; neither is an owner's to print.
    "event_headcount_pdf": ("GET", "event"),
    "event_bring_pdf": ("GET", "event"),
    # Add to calendar (D49): the .ics file is scoped like its page.
    "event_ics": ("GET", "event"),
    # Bring lists (0.72.0): a board-only event is 404; owner B's line on a
    # Social event owner A can see is not A's to change (404).
    "event_bring_add": ("POST", "event"),
    # Asking a home to bring something (owner 2026-12-07): the committee
    # running the event only; a board-only event is 404 for owner A.
    "event_bring_assign": ("POST", "event"),
    "event_bring_action": ("POST", "bring_line_b"),
    "meeting_ics": ("GET", "executive_meeting"),
    # Reserve plan (reserves)
    "reserve_plan": ("GET", None),
    "reserve_component": ("GET", "reserve_component"),
    "reserve_component_action": ("POST", "reserve_component"),
    "reserve_adopt": ("POST", None),
    "reserve_export": ("GET", None),
    # Finance extras (0.55): board, manager and auditor pages; an owner's
    # payment slips are their own home's only (lot B's is 404 for owner A).
    "reserve_import": ("GET", None),
    "reserve_import_template": ("GET", None),
    "reserve_import_detail": ("GET", None),
    "interfund_loans": ("GET", None),
    "interfund_loan": ("GET", None),
    "petty_cash": ("GET", None),
    "payment_slips": ("GET", None),
    "my_payment_slips": ("GET", "lot_id_b"),
    # Bank feed (bankfeeds; the feature is switched on in world()).
    "bank_feed": ("GET", None),
    "bank_connect": ("GET", None),
    "bank_account_add": ("POST", None),
    "bank_import": ("POST", None),
    # Statement import (D123): the preview and the evidence file.
    "bank_import_review": ("GET", "statement_import"),
    "bank_import_file": ("GET", "statement_import"),
    "bank_match": ("POST", None),
    "bank_sync": ("POST", "bank_connection"),
    "bank_disconnect": ("POST", "bank_connection"),
    # Online payments (D32-payments; the feature is switched on in world()).
    # pay_online and autopay by GET now redirect to Make a Payment on My
    # account (2026-11-29), only for a home the person may pay for; the
    # ?option=&home= addresses are checked in test_make_a_payment_never_opens_
    # another_home below.
    "pay_online": ("GET", "lot_id_b"),
    "pay_checkout": ("POST", "lot_id_b"),
    "pay_return": ("GET", "checkout_b"),
    # Saved bank (D-SAVED-BANK): pay from it and remove it, payers only.
    "pay_saved_bank": ("POST", "lot_id_b"),
    "saved_bank_remove": ("POST", "lot_id_b"),
    "payment_receipt": ("GET", "payment_b"),
    "refund_receipt": ("GET", "refund_b"),
    "online_payments": ("GET", None),
    "payment_alert_resolve": ("POST", "alert_b"),
    # Explain and close a Stripe difference (D-STRIPE-CLOSE): board and
    # manager propose, a second board member decides; refused before lookup.
    "stripe_difference_propose": ("POST", None),
    "stripe_difference_decide": ("POST", None),
    # D-REFUND-REQUEST: board only (payments.manage asks, a different board
    # member approves); permission checked before the record is looked up.
    "refund_request_new": ("GET", None),
    "refund_request": ("GET", None),
    "refund_request_decide": ("POST", None),
    # Automatic payments (D46; the feature is switched on in world()).
    "autopay": ("GET", "lot_id_b"),
    "autopay_start": ("POST", "lot_id_b"),
    "autopay_cancel": ("POST", "lot_id_b"),
    "autopay_return": ("GET", "autopay_setup_b"),
    # D47: the payer's schedule change and the board's review decision.
    "autopay_schedule": ("POST", "lot_id_b"),
    # Owner 2026-12-10: special assessments in the monthly payment.
    "autopay_installments": ("POST", "lot_id_b"),
    "autopay_review": ("POST", "autopay_review_b"),
    # G6 (go-live plan): pause or resume every automatic payment (board).
    "autopay_pause_all": ("POST", None),
    # Disbursements (D52): board, manager and auditor pages only.
    "disbursements": ("GET", None),
    "disbursement_new": ("GET", None),
    "disbursement_detail": ("GET", "disbursement"),
    "disbursement_action": ("POST", "disbursement"),
    "disbursement_register": ("GET", "disbursement"),
    "disbursement_checks_pdf": ("GET", "disbursement"),
    "check_print_settings": ("GET", None),
    "check_alignment_pdf": ("GET", None),
    # Finance gaps (D75-D78): board, manager and auditor pages; lot B's plan,
    # owner B's claim and its receipt are 404 for owner A.
    "special_assessments": ("GET", None),
    "special_assessment_new": ("GET", None),
    "special_assessment_detail": ("GET", "special_assessment"),
    "special_assessment_action": ("POST", "special_assessment"),
    "payment_plans": ("GET", None),
    "payment_plan_new": ("GET", "collection"),
    # Capital contribution on a sale (0.55.0): board, manager and auditor.
    "capital_contribution_detail": ("GET", "contribution_b"),
    "capital_contribution_decide": ("POST", "contribution_b"),
    "payment_plan_detail": ("GET", "plan_b"),
    "payment_plan_action": ("POST", "plan_b"),
    "payment_plan_letter": ("GET", "plan_b"),
    "payment_plan_acknowledge": ("POST", "plan_b"),
    # Expense reimbursements (D77): board and committee work (0.44.0, D95);
    # an owner on no committee is refused the list and the claim form.
    "reimbursements": ("GET", None),
    "reimbursement_new": ("GET", None),
    "reimbursement_detail": ("GET", "claim_b"),
    "reimbursement_action": ("POST", "claim_b"),
    "reimbursement_file": ("GET", "claim_b"),
    "reimbursement_request": ("GET", "claim_request_b"),
    "reimbursement_request_action": ("POST", "claim_request_b"),
    "vendor_checks": ("GET", None),
    "vendor_checks_pdf": ("GET", None),
    "vendor_check_action": ("POST", "vendor_check"),
    "budget_prepare": ("POST", None),
    "budget_compare": ("GET", "budget"),
    # Paper mail (D55): board and manager only; owners get 403 everywhere.
    "paper_mail": ("GET", None),
    "paper_mail_new": ("POST", None),
    # Paper statements (0.55): board and manager prepare the period's batch.
    "paper_mail_statements": ("POST", None),
    "paper_mail_settings": ("POST", None),
    "print_mail_choice": ("POST", None),
    "mail_prices_set": ("POST", None),  # D-MAIL-PRICES: the board's
    "postgrid_bill": ("POST", None),
    "paper_mail_test": ("GET", None),
    # D-COMBINE: board and manager combine prepared mailings (preview and prepare).
    "paper_mail_combine": ("POST", None),
    "paper_mail_detail": ("GET", "mailing"),
    "paper_mail_letters": ("GET", "mailing"),
    "paper_mail_envelopes": ("GET", "mailing"),
    "paper_mail_labels": ("GET", "mailing"),
    "paper_mail_mark": ("POST", "mailing"),
    "owner_communications": ("GET", None),
    "owner_communication": ("GET", "communication"),
    "owner_communication_letter": ("GET", "communication"),
    "owner_communication_approve": ("POST", "communication"),
    "owner_communication_withdraw": ("POST", "communication"),
    "owner_communication_cancel": ("POST", "communication"),
    "paper_mail_piece_checked": ("POST", "mailing"),
    "paper_mail_send": ("POST", "mailing"),
    "paper_mail_send_status": ("GET", "mailing"),
    "paper_mail_service_checked": ("POST", "mailing"),
    "paper_mail_held_mailed": ("POST", "mailing"),
    # Renewals and records retention (D72): board, manager and auditor pages
    # (disposal and holds board only); a document's date, access history and
    # version comparison are scoped like the document (lot B's is 404).
    "document_set_date": ("POST", "lot_b_document"),
    "document_transfers_with_lot": ("POST", "lot_b_document"),
    "home_documents_save": ("POST", "lot"),
    "document_access": ("GET", "lot_b_document"),
    # Add a document (D-ADD-DOC): board and manager; an upload is its
    # uploader's alone, 404 for anyone else (documents/tests/test_add_document.py).
    "add_document": ("GET", None),
    "added_document": ("GET", None),
    "added_file": ("GET", None),
    "added_letter": ("GET", None),
    "added_arc": ("GET", None),
    "document_compare": ("GET", "lot_b_document"),
    "renewals": ("GET", None),
    "renewal_policy_new": ("GET", None),
    "renewal_policy": ("GET", None),
    # D199: the declarations page upload (board, manager) and its file (only
    # its uploader; anyone else a 404).
    "renewal_declarations_read": ("POST", None),
    "renewal_declarations_file": ("GET", None),
    "renewal_vendor": ("GET", "vendor"),
    "renewal_contract": ("GET", "contract"),
    "renewal_contract_decide": ("POST", "contract"),
    "renewal_set_aside": ("POST", None),
    "records_retention": ("GET", None),
    "records_disposal_propose": ("POST", None),
    "records_disposal_decide": ("POST", None),
    "records_disposal_agenda": ("POST", None),
    "records_hold_place": ("POST", None),
    "records_hold_release": ("POST", None),
    # Books and close, statements and tax (D69-D71): board, manager, auditor.
    "books_close": ("GET", None),
    "books_action": ("POST", None),
    "books_accounts": ("GET", None),
    # An opening balance's evidence (D123): books readers only.
    "books_opening_evidence": ("GET", "opening_balance"),
    # Start the books where the history ends (owner, 2026-11-29): board only.
    "books_start_from_history": ("GET", None),
    # Close the history in one go (D-HISTORY-CLOSE): books readers see it; the board asks.
    "books_close_history": ("GET", None),
    # Find the difference (D123): board, manager and auditor read; the board matches.
    "books_workbench": ("GET", "bank_connection"),
    "books_coding": ("GET", None),
    "accounting_quickbooks": ("GET", None),
    "financial_statements": ("GET", None),
    "financial_statements_csv": ("GET", None),
    "financial_statements_pdf": ("GET", None),
    # G-03 (0.103): the itemized accounting (9 + 3).
    "itemized_accounting": ("GET", None),
    "itemized_accounting_pdf": ("GET", None),
    "year_end_package": ("GET", None),
    # The official reporting basis (D138): statement readers see it, the board changes it.
    "books_basis": ("GET", None),
    # Adjusting journal entries (0.54.0): books readers only.
    "journal_entries": ("GET", None),
    "journal_entry": ("GET", None),
    "journal_entry_file": ("GET", None),
    "tax_worksheet": ("GET", None),
    "tax_download": ("GET", None),
    # Finance options (D80-D85): board, manager and auditor pages only (each
    # feature on or off; owners get 403/404 either way). Feature-on cross-owner
    # tests: ledger/tests/test_finance_options.py.
    "interest": ("POST", None),
    "cashflow": ("GET", None),
    "cashflow_export": ("GET", None),
    "collection_legal": ("POST", "collection"),
    "collection_legal_file": ("GET", "collection"),
    "capital_projects": ("POST", None),
    "capital_project_detail": ("GET", "lot"),
    "capital_project_file": ("GET", "lot"),
    "insurance_claims": ("POST", None),
    "insurance_claim_detail": ("GET", "lot"),
    "insurance_claim_file": ("GET", "lot"),
    # Vendor onboarding (D79): board and manager pages; owners get 403.
    "vendor_onboarding_list": ("GET", None),
    "vendor_onboarding_invite": ("POST", None),
    "vendor_onboarding_review": ("GET", "vendor_round"),
    "vendor_onboarding_action": ("POST", "vendor_round"),
    "vendor_onboarding_file": ("GET", "vendor_round"),
    "vendor_onboarding_vendor": ("GET", "vendor"),
    "vendor_onboarding_vendor_action": ("POST", "vendor"),
    "vendor_onboarding_w9": ("POST", "vendor"),
    "vendor_file_summary": ("GET", "vendor"),
    "vendor_requirements": ("GET", None),
    "vendor_w9_retention": ("GET", None),
    "vendor_w9_disposal": ("POST", None),
    # Security level (D111) and initial setup mode (D112): staff see them; the
    # board changes the level, agrees to or cancels a notice and ends setup
    # mode; a sysadmin re-enters it on the POC only (404 elsewhere).
    "security_level": ("POST", None),
    "delayed_action": ("POST", None),
    "setup_mode": ("POST", None),
    # The sole board member (D177): board only; the next member acknowledges.
    "sole_board": ("GET", None),
    "setup_mode_reenter": ("POST", None),
    # Board permissions (D170): the board's alone (core/tests/test_board_matrix.py).
    "board_permissions": ("POST", None),
    # Approval rules (D181): the board and the sysadmin see and change them
    # (core/tests/test_approval_rules.py); owners, the manager, ARC
    # reviewers and auditors are refused.
    "approval_rules": ("POST", None),
    "server_approval_rules": ("POST", None),
    # Testers (D163): test systems only (404 elsewhere), sysadmins with
    # a fresh second factor (comms/tests/test_testmail.py).
    "testers": ("POST", None),
    # The pre-launch message hold (D173): board and staff see it; a board member
    # opens mail, a board member or a sysadmin holds it again (comms/tests/
    # test_mailhold.py). Owners are refused.
    "mail_hold": ("GET", None),
    "mail_hold_open": ("GET", None),
    # D178: the held messages' sending (counts only; board and staff).
    "mail_hold_release_status": ("GET", None),
    # Electronic signatures (D121): board pages and the signer's own slot;
    # everyone else gets 404 before any record is looked up.
    "signatures": ("GET", None),
    "signature_new": ("GET", None),
    # D-ONE-PATH: filing a PDF signed elsewhere, and a signed one sent on as a letter
    # (documents/tests/test_one_path.py).
    "signature_file": ("GET", None),
    "signature_letter": ("GET", None),
    # D-ESIGN-PLACE: the sender's own draft (documents/tests/test_esign_place.py).
    "signature_place": ("GET", None),
    "signature_place_page": ("POST", None),
    "signature_place_picture": ("GET", None),
    "signature_standing": ("POST", None),
    "signature_detail": ("GET", None),
    "signature_action": ("POST", None),
    "signature_original": ("GET", None),
    "signature_signed": ("GET", None),
    "signature_record": ("GET", None),
    "signature_sign": ("GET", None),
    # D-ESIGN-ART: one's own signature picture (board and committee members
    # who sign); everyone else 404 (documents/tests/test_esign_pictures.py).
    "my_signature": ("GET", None),
    "signature_style_preview": ("GET", None),
    "signature_picture": ("GET", None),
    # D-LETTERS: board letters, board only, 404 before any letter is read
    # (documents/tests/test_board_letters.py).
    "board_letters": ("GET", None),
    "board_letter_new": ("GET", None),
    "board_letter": ("GET", None),
    "board_letter_edit": ("GET", None),
    "board_letter_action": ("POST", None),
    "board_letter_preview": ("GET", None),
    "board_letter_signed": ("GET", None),
    # D-MAIL-ATTACH: its uploader, the board, and whoever reads what it goes with; else 404
    # (documents/tests/test_mail_attachments.py).
    "mail_attachment": ("GET", None),
    # Release 0.49.0: audit export (D105, board and auditor), anomaly checks
    # (D106, board, manager and auditor read; board decides), budgets and the
    # reserve minimum (D115, the manager drafts, the board adopts), expense
    # lines on the accounting setup. Owners get 403/404 everywhere.
    "audit_exports": ("GET", None),
    "audit_export_download": ("GET", None),
    "anomalies": ("POST", None),
    "anomaly_detail": ("POST", None),
    "budget_action": ("POST", "budget"),
    "budget_versions": ("GET", "budget"),
    "reserve_minimum_action": ("POST", None),
    "accounting_lines": ("POST", None),
    # The chart of accounts and the general ledger (0.54.0): board, manager and
    # auditor read; the board changes the chart. Owners get 403
    # (ledger/tests/test_chart_of_accounts.py).
    "chart_of_accounts": ("POST", None),
    # Financial controls (0.55.0): the bank signers register (board records,
    # manager and auditor read) and Duties and controls (board and auditor).
    # Owners get 403 (ledger/tests/test_financial_controls.py).
    "bank_signers": ("POST", None),
    "finance_duties": ("GET", None),
    "general_ledger": ("GET", None),
    "general_ledger_csv": ("GET", None),
    "budget_prepare_historic": ("POST", None),
    # Investments (0.54.0): board, manager and auditor read; the board
    # records and approves. Owners get 403 (ledger/tests/test_investments.py).
    "investments": ("POST", None),
    "investment_detail": ("POST", None),
    # The Annual Board Letter (D128): board pages only; owners read the
    # published letter in Documents and on their dashboard.
    "presidents_letters": ("GET", None),
    "presidents_letter": ("GET", None),
    "presidents_letter_action": ("POST", None),
    "presidents_letter_sign": ("GET", None),
    "presidents_letter_pdf": ("GET", None),
    # Historic data (D129) and Finance insights (D130): board, manager and
    # auditor pages; owners get 403 (ledger/tests/test_historic_import.py).
    "historic_import": ("GET", None),
    "historic_howto": ("GET", None),
    "historic_template": ("GET", None),
    "historic_upload": ("GET", None),
    "historic_upload_action": ("POST", None),
    "historic_upload_file": ("GET", None),
    "historic_correction_decide": ("POST", None),
    # Historic budgets and the imported lines behind Finance insights' figures
    # (owner, 2026-11-30): finance readers only; owners get 403
    # (ledger/tests/test_historic_budgets.py).
    "historic_budget": ("GET", None),
    "historic_lines": ("GET", None),
    "finance_insights": ("GET", None),
    "finance_insights_flag": ("POST", None),
    # The association inbox (0.70.0 part 3): board, manager, auditor (read)
    # and ARC reviewers (the ARC tab); owners never (comms/tests/test_inbox_ui.py).
    "inbox": ("GET", None),
    "inbox_email": ("GET", None),
    "inbox_add": ("POST", None),
    "inbox_new_item": ("GET", None),
    # D179: turn an owner's email into an owner question in one step (board,
    # manager; comms/tests/test_one_inbox.py).
    "inbox_to_question": ("POST", None),
    # 0.86.0: one's own emailed reply held for one to confirm (D185; only the
    # staff member it was sent to, comms/tests/test_inbox_staff_replies_086.py)
    # and Other email moved to its topic address (D186; board and manager,
    # comms/tests/test_inbox_topic_move_086.py). Owners get 403.
    "inbox_staff_reply": ("GET", None),
    "inbox_move_topic": ("POST", None),
    # D-EMAIL-DOC (comms/tests/test_inbox_documents.py).
    "inbox_read": ("POST", None),
    "inbox_use": ("POST", None),
    "inbox_topic_reading": ("POST", None),
    "inbox_link": ("POST", None),
    "inbox_file": ("POST", None),
    "inbox_block": ("POST", None),
    "inbox_delete": ("POST", None),
    "inbox_attachment": ("GET", None),
    "inbox_address_decide": ("POST", None),
    "inbox_settings_save": ("POST", None),
    "inbox_topic_add": ("POST", None),
    "inbox_topic_toggle": ("POST", None),
    "inbox_unblock": ("POST", None),
    "inbox_purge": ("POST", None),
    "inbox_purge_decide": ("POST", None),
    # 0.73.0: "File under..." from the Inbox list: board and manager
    # (inbox.file_many); owners, the auditor and ARC reviewers get 403
    # (comms/tests/test_inbox_filing_073.py).
    "inbox_bulk": ("POST", None),
    # 0.77.0: the File under type-ahead: board and manager (inbox.file_many) on the
    # list; inbox.act and the email through scoping on the email page; owners never
    # (comms/tests/test_inbox_077.py).
    "inbox_find_items": ("GET", None),
    # Inbox tags (0.73.0): board only (inbox.configure) to create or archive;
    # changing an email's tags is inbox.act (comms/tests/test_inbox_tags_073.py).
    "inbox_tag_create": ("POST", None),
    "inbox_tag_toggle": ("POST", None),
    "inbox_retag": ("POST", None),
    # Inbox speed (0.74.0): handling it and take-over (board, manager),
    # snooze and reminders (inbox.snooze), the daily email choice (board),
    # filing rules and saved replies (inbox.configure); owners never
    # (comms/tests/test_inbox_speed_074.py).
    "inbox_claim": ("POST", None),
    "inbox_release": ("POST", None),
    "inbox_snooze": ("POST", None),
    "inbox_unsnooze": ("POST", None),
    "inbox_follow_up": ("POST", None),
    "inbox_follow_up_done": ("POST", None),
    "inbox_digest_choice": ("POST", None),
    "inbox_rule_create": ("POST", None),
    "inbox_rule_toggle": ("POST", None),
    "inbox_reply_save": ("POST", None),
    "inbox_reply_toggle": ("POST", None),
    "person_communication": ("GET", "person"),
}
# Pages refused before their record is looked up: any id will do (D72).
PK_ONE = {
    "assistant_feedback",
    "assistant_send",
    "assistant_synonym",
    "person_delivery_decide",  # D-NOLOGIN: board only, refused before the request is read
    "renewal_policy",
    "renewal_declarations_file",
    "invoice_bill",  # D-BILL-READ: invoice.enter first
    "invoice_bill_file",
    "invoice_bill_action",
    "records_disposal_decide",
    "records_disposal_agenda",
    "records_hold_release",
    "keys_change",
    "signature_place",
    "signature_place_page",
    "signature_place_picture",
    "signature_detail",
    "signature_action",
    "signature_letter",
    "signature_original",
    "signature_signed",
    "signature_record",
    "signature_sign",
    "signature_picture",
    "board_letter",
    "board_letter_edit",
    "board_letter_action",
    "board_letter_preview",
    "board_letter_signed",
    "mail_attachment",
    "audit_export_download",
    "anomaly_detail",
    "incident_detail",
    "presidents_letter",
    "presidents_letter_sign",
    "presidents_letter_pdf",
    # Historic data (D129): refused before the upload or correction is read.
    "historic_upload",
    "historic_upload_action",
    "historic_upload_file",
    "historic_correction_decide",
    # Investments (0.54.0): refused before the holding is looked up.
    "investment_detail",
    # The association inbox (0.70.0): refused before the email is looked up.
    "inbox_email",
    "inbox_add",
    "inbox_new_item",
    "inbox_to_question",
    "inbox_staff_reply",
    "inbox_move_topic",
    "inbox_link",
    "inbox_file",
    "inbox_retag",
    "inbox_tag_toggle",
    "inbox_block",
    "inbox_delete",
    "inbox_topic_toggle",
    "inbox_topic_reading",
    "inbox_read",
    "inbox_use",
    "inbox_unblock",
    "inbox_claim",
    "inbox_release",
    "inbox_snooze",
    "inbox_unsnooze",
    "inbox_follow_up",
    "inbox_rule_toggle",
    "inbox_reply_toggle",
    "stripe_difference_decide",
    "refund_request_new",
    "refund_request",
    "refund_request_decide",
    # D-CONNECTOR: the signed-in board member's own Claude connector page and the consent page
    # (no id; a client ID works only for the login that made it).
    "connector_page",
    "oauth_authorize",
}


def _named_urls() -> set[str]:
    return {k for k in get_resolver().reverse_dict if isinstance(k, str)}


def test_every_named_url_is_classified():
    unclassified = {
        name
        for name in _named_urls()
        if name
        not in PUBLIC
        | OLD_EMAIL_LINKS
        | OWN_ACCOUNT
        | MEMBER_PAGES
        | MEMBER_PICTURES
        | set(VOTING_REDIRECTS)
        | set(MERGED_REDIRECTS)
        | set(PROTECTED)
        | set(COMMUNITY_DETAIL)
        | set(OWN_READ_MARKS)
        | NAMES_AND_OFFICES
        and not name.startswith(OWN_ACCOUNT_PREFIXES)
    }
    assert unclassified == set(), f"Classify these URLs in {__name__}: {sorted(unclassified)}"


def _background_run_for(user, kind="governance.meeting_notice"):
    from core.models import BackgroundRun

    params = {"action": "collections.reminder", "ids": []} if kind == "core.bulk_email" else {}
    return BackgroundRun.objects.create(
        kind=kind, key=f"matrix:{kind}", requested_by=user, params=params
    )


def build_world():
    """Owners A and B, the board and a target of every kind (the `world`
    fixture; also built once per module by core/tests/test_mode_switch_sweep.py)."""
    with (
        mock.patch("accounts.tasks.send_invitation.defer"),
        mock.patch("community.tasks.notify_board.defer"),
    ):
        from core.models import FeatureSetting

        for key in (  # off by default; checked here
            "push",
            "sms",
            "bank_feeds",
            "usps_tracking",
            "print_mail_service",
            "bounce_tracking",
            # Finance options (D80-D85)
            "overdue_interest",
            "cashflow_forecast",
            "collections_legal",
            "capital_projects",
            "owner_finance_dashboard",
            "insurance_claims",
            "petty_cash",
            "vendor_onboarding",
            "vendor_reviews",  # D140
            "volunteering",  # D-VOLUNTEER
            "help_assistant",  # D-ASSISTANT
            "claude_connector",  # D-CONNECTOR
            "paper_invitations",  # 0.55
            "inbox",  # association inbox, 0.70.0
        ):
            FeatureSetting.objects.create(key=key, enabled=True)
        lot_a, lot_b = (
            LotFactory(street_address="1 Alpha Way"),
            LotFactory(street_address="2 Bravo Way"),
        )
        owner_a = make_member(lots=[lot_a])
        owner_b = make_member(lots=[lot_b], board=True, roles=[Role.ARC_REVIEWER])
        board = make_member(board=True)
        board2 = make_member(board=True)
        person_b = Person.objects.unscoped("t").get(user=owner_b)
        services.record_office(
            person=person_b, office=Office.TREASURER, start_date=days_ago(5), actor=SYSTEM
        )
        nomination = services.nominate_sysadmin(person=person_b, actor=board)
        uninvited = PersonFactory()
        services.record_ownership(person=uninvited, lot=lot_b, start_date=days_ago(2), actor=SYSTEM)
        invitation = account_services.create_invitation(person=uninvited, actor=board)
        reset = mfa_reset.start_reset(
            subject=owner_b, actor=board, verification_method=VerificationMethod.IN_PERSON
        )
        from comms import services as comms
        from operations.services import create_task

        board_note = comms.publish_announcement(
            title="Board only: legal matter", body="Confidential", audience="board", actor=board
        )
        board_event = comms.create_event(
            title="Board executive session",
            starts_at=timezone.now() + timedelta(days=3),
            audience="board",
            actor=board,
        )
        from comms import rsvp

        rsvp.save_settings(board_event, enabled=True, actor=board)
        event_slot = rsvp.add_slot(board_event, title="Board snacks", capacity=2, actor=board)
        task = create_task(title="Chase the pond contractor", actor=board)
        from documents import services as documents
        from documents.tests.helpers import pdf

        board_document = documents.create_document(
            title="Board only: counsel letter",
            category="other",
            visibility="board",
            file=pdf(),
            actor=board,
        )
        lot_b_document = documents.create_document(
            title="Lot B drainage survey",
            category="lot",
            visibility="lot",
            lot=lot_b,
            file=pdf(),
            actor=board,
        )
        from governance import services as governance

        executive_meeting = governance.create_meeting(
            title="Executive session: litigation",
            kind="executive",
            location="Clubhouse",
            starts_at=timezone.now() + timedelta(days=5),
            actor=board,
        )
        from governance import packets

        packet_meeting = governance.create_meeting(
            title="Open board meeting",
            kind="board",
            location="Clubhouse",
            starts_at=timezone.now() + timedelta(days=6),
            actor=board,
        )
        board_packet = packets.build_packet(
            packet_meeting, variant="board", attachment_ids=[board_document.pk], actor=board
        )
        from governance.models import ActionItem

        action_item_b = ActionItem.objects.create(
            meeting=packet_meeting,
            text="Book the clubhouse",
            assignee=board,
            due_on=timezone.localdate() + timedelta(days=7),
            created_by=board,
        )
        records_request_b = governance.submit_records_request(
            description="Lot B wants the 2019 audit", actor=owner_b
        )
        draft_vote = governance.create_vote(
            title="Draft: special assessment", kind="formal", options=["Yes", "No"], actor=board
        )
        from governance import surveys as gov_surveys

        draft_survey = gov_surveys.create_survey(
            title="Draft survey: special assessment",
            opens_on=timezone.localdate(),
            closes_on=timezone.localdate() + timedelta(days=7),
            actor=board,
        )
        draft_survey_question = gov_surveys.add_question(
            draft_survey, kind="text", prompt="Thoughts?", actor=board
        )
        from arc import services as arc
        from documents.attachments import attach

        arc_b = arc.create_request(
            lot=lot_b, title="Lot B hot tub", description="Rear patio", actor=owner_b
        )
        arc_b_file = attach(arc_b, pdf("hot-tub.pdf"), actor=owner_b)
        from compliance import services as compliance

        violation_b = compliance.report(
            lot=lot_b, category="parking", description="Lot B boat in driveway", actor=board
        )
        violation_b_file = attach(violation_b, pdf("boat.pdf"), actor=board)
        from operations import services as operations
        from operations.models import ExpenseCategory, OnboardingRound

        vendor = operations.save_vendor(name="Pond Pros (demo)", actor=board)
        work_order = operations.create_work_order(title="Fix pond pump", actor=board)
        work_order_quote = attach(work_order, pdf("quote.pdf"), actor=board, label="Quote")
        from operations.inspection_models import (
            Finding,
            Inspection,
            InspectionPhoto,
            InspectionPlan,
        )

        inspection_plan = InspectionPlan.objects.create(
            title="Stormwater basin (demo)",
            checklist=[{"key": "k1", "text": "Outlet clear", "hint": ""}],
            dates=["03-01"],
            starts_on=timezone.localdate() - timedelta(days=400),
            created_by=board,
        )
        inspection = Inspection.objects.create(
            plan=inspection_plan, started_by=board, round_due=timezone.localdate()
        )
        inspection_photo = InspectionPhoto.objects.create(
            inspection=inspection, item_key="k1", added_by=board
        )
        inspection_report = attach(inspection, pdf("report.pdf"), actor=board, label="report")
        inspection_finding = Finding.objects.create(
            inspection=inspection, item_key="k1", item_text="Outlet clear", note="Blocked"
        )
        contract = operations.create_contract(
            vendor=vendor,
            title="Pond contract",
            category=ExpenseCategory.objects.create(code="9100", name="Pond"),
            schedule="monthly",
            amount_cap_cents=10000,
            starts_on=days_ago(30),
            citation="R-1",
            actor=board,
        )
        invoice = operations.create_invoice(
            vendor=vendor,
            number="INV-1",
            invoice_date=timezone.localdate(),
            amount_cents=12345,
            category=ExpenseCategory.objects.create(code="5100", name="Pond"),
            actor=board,
        )
        invoice_file = attach(invoice, pdf("invoice.pdf"), actor=board)
        from ledger import services as ledger

        ledger.post_charge(
            lot=lot_b,
            kind="other_charge",
            amount_cents=5000,
            description="Lot B fine",
            actor=SYSTEM,
        )
        collection = ledger.open_case(lot=lot_b, actor=board)
        budget = ledger.create_budget(fiscal_year=2027, actor=board)
        from ledger import reserve_plan

        reserve_component = reserve_plan.save_component(
            name="Pond liner",
            category="stormwater",
            replacement_cost_cents=4500000,
            useful_life_years=20,
            remaining_life_years=3,
            notes="Board note on reserve pond liner",
            actor=board,
        )
        reserve_plan.adopt(actor=board)
        resale_b = ledger.request_resale(
            lot=lot_b, requester_name="Lot B Buyer Agent", actor=owner_b
        )
        from comms import threads
        from operations import services as operations

        request_b = operations.submit_request(
            lot=lot_b,
            request_type="maintenance",
            subject="Lot B leaking gutter",
            description="Water everywhere",
            actor=owner_b,
        )
        threads.post("request", request_b, body="Board note on lot B", actor=board)
        request_b_file = attach(request_b, pdf("gutter.pdf"), actor=owner_b)
        from governance import services as gov
        from governance.models import CommitteeMembership

        committee_b = gov.create_committee(name="Lot B pond committee", actor=board)
        gov.appoint_committee_member(committee_b, person=person_b, actor=board)
        topic_b = gov.start_topic(
            committee_b, title="Lot B pond plans", body="Board note on lot B", actor=owner_b
        )
        task_b = gov.add_committee_task(committee_b, title="Lot B pond task", actor=owner_b)
        membership_b = CommitteeMembership.objects.unscoped("t").get(person=person_b)
        _, seat_proposal = services.propose_board_seat(
            person=services.record_person(display_name="Lot B seat candidate", actor=SYSTEM),
            seat_type="owner_elected",
            term_start=days_ago(1),
            actor=board,
        )
        # D-MERGE: a merge made at once and a proposed one.
        from community import merges as person_merges

        twin_keeper = services.record_person(display_name="Twin keeper", actor=SYSTEM)
        person_merge = person_merges.merge_now(
            services.record_person(display_name="Merged twin", actor=SYSTEM),
            twin_keeper,
            actor=SYSTEM,
        )
        merge_proposal = person_merges.propose(
            "merge",
            services.record_person(display_name="Proposed twin", actor=SYSTEM),
            twin_keeper,
            actor=board,
        )
        # D-SUSPEND: an emergency suspension of a staff login and a removal
        # proposed for a homeowner's login.
        from accounts import suspension as login_suspension

        suspension_b = login_suspension.suspend(
            make_member(roles=[Role.AUDITOR]), actor=SYSTEM, reason="compromised"
        )
        login_b_user = make_member(lots=[LotFactory(street_address="9 Login Way")])
        removal_b = login_suspension.propose_removal(login_b_user, actor=SYSTEM, reason="duplicate")
        from arc import signoffs as arc_signoffs
        from arc.models import SignoffRequest

        lot_c = LotFactory(street_address="3 Charlie Way")
        make_member(lots=[lot_c])
        arc_signoffs.add_signoff_lot(arc_b, lot_c, actor=owner_b)
        signoff_b = SignoffRequest.objects.unscoped("t").get(arc_request=arc_b, lot=lot_c)
        from governance import elections as gov_elections

        annual = governance.create_meeting(
            title="Annual meeting",
            kind="annual",
            location="Clubhouse",
            starts_at=timezone.now() + timedelta(days=30),
            actor=board,
        )
        proxy_b = gov_elections.grant_proxy(
            annual, lot=lot_b, holder=Person.objects.unscoped("t").get(user=board), actor=owner_b
        )
        election = gov_elections.create_election(title="Board election", seats=1, actor=board)
        # Amendment ballots (2026-12-18): a draft is the board's alone.
        from governance import amendments as gov_amendments

        draft_amendment_ballot = gov_amendments.create_ballot(
            title="Draft: special assessment amendments",
            purpose="Draft: special assessment",
            meeting=annual,
            actor=board,
        )
        draft_amendment = gov_amendments.save_amendment(
            draft_amendment_ballot,
            {
                "document": "bylaws",
                "kind": "change",
                "section": "3.2",
                "current_text": "Three directors.",
                "proposed_text": "Five directors.",
                "reason": "Draft: special assessment",
                "impact": "Draft: special assessment",
                "special_matter": "no",
            },
            actor=board,
        )
        # Read marks (0.60.0): a public resolution everyone may read.
        resolution = gov.record_resolution(
            kind="policy",
            title="Pool hours",
            text="Open 9 to 9.",
            adopted_on=timezone.localdate(),
            actor=board,
        )
        consent = gov_elections.propose_consent(
            title="Board only: legal matter consent", text="x", actor=board
        )
        account_b = Account.objects.unscoped("t").get(lot=lot_b, closed_on__isnull=True)
        change_b = services.request_account_change(
            account_b,
            action="add",
            name="Lot B nephew",
            kind="view_only",
            no_login=True,
            actor=owner_b,
        )
        owner_change_b = services.request_account_change(
            account_b,
            action="add_owner",
            name="Lot B spouse",
            email="lot-b-spouse@example.com",
            ownership_type="joint",
            deed_date=timezone.localdate(),
            deed=pdf("lot-b-deed.pdf"),
            actor=owner_b,
        )
        from documents.attachments import attachments_for

        owner_change_b_file = attachments_for(owner_change_b).get()
        contact_b = services.add_account_contact(
            account_b,
            person=services.record_person(display_name="Lot B tenant", actor=SYSTEM),
            kind="tenant",
            actor=SYSTEM,
        )
        method_b = services.add_contact_method(
            person_b, kind="phone", value="(215) 555-0100", actor=SYSTEM
        )
        # Reservations are an optional feature: switched on to check its pages.
        from community import reservations
        from community.models import CommonArea
        from core.models import FeatureSetting

        FeatureSetting.objects.create(key="reservations", enabled=True)
        area = CommonArea.objects.create(name="Pavilion", kind="amenity")
        reservations.save_area_settings(area, bookable=True, actor=SYSTEM)
        start = timezone.now() + timedelta(days=3)
        reservation_b = reservations.request_reservation(
            area=area,
            lot_id=lot_b.pk,
            starts_at=start,
            ends_at=start + timedelta(hours=2),
            purpose="Lot B pavilion party",
            actor=owner_b,
        )
        reservations.approve(reservation_b, actor=board)
        from ledger.bankfeeds import services as bank_feed

        bank_connection = bank_feed.add_file_account(display_name="Operating", actor=board)
        from ledger.bankfeeds.models import StatementImport
        from ledger.books.models import OpeningBalance

        statement_import = StatementImport.objects.create(
            connection=bank_connection, kind="csv", uploaded_by=board
        )
        opening_balance = OpeningBalance.objects.create(
            connection=bank_connection,
            as_of=timezone.localdate(),
            balance_cents=100,
            recorded_by=board,
        )
        # Online payments: owner B's checkout, payment and a board item on it.
        import secrets

        from core.scoping import system_access
        from payments.models import PaymentAlert, PendingCheckout, StripePayment

        FeatureSetting.objects.create(key="online_payments", enabled=True)
        with system_access("t"):
            checkout_b = PendingCheckout.objects.create(
                nonce=secrets.token_hex(32),
                lot=lot_b,
                account=account_b,
                person=person_b,
                user=owner_b,
                method="bank",
                base_cents=5000,
                total_cents=5000,
                expires_at=timezone.now() + timedelta(hours=24),
                session_id="cs_test_matrixb",
                state="paid",
            )
            entry_b = ledger.record_online_payment(
                lot=lot_b,
                amount_cents=5000,
                received_on=timezone.localdate(),
                payment_intent_id="pi_test_matrixb",
                apply_to=[],
                actor=SYSTEM,
            )
            payment_b = StripePayment.objects.create(
                checkout=checkout_b,
                lot=lot_b,
                entry=entry_b,
                payment_intent_id="pi_test_matrixb",
                charge_id="py_test_matrixb",
                method="bank",
                funding="bank",
                base_cents=5000,
            )
            alert_b = PaymentAlert.objects.create(
                kind="refund", key="re_test_matrixb", lot=lot_b, detail="Lot B refund"
            )
            # A refund recorded on lot B's account, for its receipt (D-REFUND-RECEIPT).
            from payments.models import StripeEvent

            refund_b = StripeEvent.objects.create(
                payment=payment_b, kind="refund", stripe_id="re_test_matrixb2", amount_cents=1000
            )
            ledger.record_online_refund(
                payment=entry_b, amount_cents=1000, refund_id="re_test_matrixb2", actor=SYSTEM
            )
            from payments.models import AutopaySetup

            FeatureSetting.objects.create(key="autopay", enabled=True)
            autopay_setup_b = AutopaySetup.objects.create(
                nonce=secrets.token_hex(32),
                lot=lot_b,
                account=account_b,
                person=person_b,
                user=owner_b,
                method_type="card",
                customer_id="cus_test_matrixb",
                session_id="cs_test_matrixautopayb",
                expires_at=timezone.now() + timedelta(hours=24),
            )
            from payments.models import AutopayReview

            autopay_review_b = AutopayReview.objects.create(
                lot=lot_b,
                account=account_b,
                schedule="annual",
                period="2027",
                covers_from="2027-01",
                method="bank",
                base_cents=240_000,
                total_cents=240_000,
                limit_cents=50_000,
                expires_at=timezone.now() + timedelta(days=14),
            )
        from comms import papermail

        mailing = papermail.create_mailing(
            actor=board,
            defaults=papermail.source_defaults(),
            subject="Paper letter",
            body="Hello {owner_names}",
            everyone=True,
        )
    from governance import agenda as gov_agenda

    agenda_item = gov_agenda.add_item(
        title="Executive session: Lot B agenda item",
        private=True,
        private_topic="collections",
        meeting=packet_meeting,
        actor=board,
    )
    agenda_topic_b = gov_agenda.request_topic(lot=lot_b, title="Lot B agenda topic", actor=owner_b)
    from community import services as community_services
    from ledger import disbursements

    # An equal split: the matrix's homes have no assessments paid (D67).
    community_services.set_rule(
        key="disbursement.surplus_by_share_paid", value="false", citation="t", actor=SYSTEM
    )
    disbursement = disbursements.propose_surplus(
        total_cents=4400, year=2026, resolution_ref="Resolution 2026-14", actor=board
    )
    # Finance gaps (D75-D77): a special assessment, lot B's payment plan,
    # owner B's reimbursement claim (B serves on a committee) and a vendor check.
    from ledger import payment_plans
    from ledger import special_assessments as sa_service
    from operations import reimbursements as rb
    from operations import services as operations_services
    from operations import vendor_checks

    special = sa_service.levy(
        title="Pond special levy",
        purpose="Pond",
        total_cents=4400,
        due_dates=[timezone.localdate() + timedelta(days=30)],
        resolution_ref="Resolution 2026-20",
        actor=board,
    )
    # Its owner notice, drafted for the board's approval (owner 2026-12-07).
    communication = sa_service.draft_notice(special, actor=board)
    ledger.post_charge(
        lot=lot_b, kind="other_charge", amount_cents=5000, description="Lot B fee", actor=SYSTEM
    )
    plan_total = payment_plans.covered_charges(collection)[1]
    plan_b = payment_plans.prepare(
        collection,
        installments=[(timezone.localdate() + timedelta(days=10), plan_total)],
        actor=board,
    )
    from core.scoping import system_access
    from ledger import writeoffs
    from ledger.models import LedgerEntry

    with system_access("matrix: lot B fee"):
        fee_b = LedgerEntry.objects.filter(lot=lot_b, description="Lot B fee").first()
    writeoff_b = writeoffs.propose(
        lot=lot_b,
        charge_ids=[fee_b.pk],
        reason="small",
        citation="Collection policy §6",
        lien="none",
        note="Lot B write-off note",
        actor=board,
    )
    claim_b = rb.submit(
        amount_cents=1200,
        spent_on=timezone.localdate(),
        payee="Lot B pond supplies",
        category=ExpenseCategory.objects.get(code="5100"),
        description="Lot B pond",
        files=[pdf("receipt-b.pdf")],
        actor=owner_b,
    )
    claim_b_file = attachments_for(claim_b).first()
    from operations import claim_requests

    item_b = {
        "amount_cents": 800,
        "spent_on": timezone.localdate(),
        "payee": "Store B",
        "category": claim_b.category,
        "description": "One of several items",
    }
    claim_request_b = claim_requests.submit(
        [{**item_b, "files": [pdf(f"b{n}.pdf")]} for n in (1, 2)], actor=claim_b.submitted_by
    )
    operations_services.INVOICE.apply(invoice, "submit", actor=board)
    operations_services.approve(invoice, actor=board2)
    vendor_check = vendor_checks.issue(
        [invoice.pk], first_number="9001", issued_on=timezone.localdate(), actor=board
    )[0]
    # Community vendor reviews (D140): owner B's approved review of a business.
    from community import vendor_reviews as vendor_review_service
    from community.models import VendorTrade

    vendor_review_service.ensure_default_trades()
    review_b = vendor_review_service.submit_review(
        actor=owner_b,
        vendor=None,
        new_vendor={"name": "Bravo Roofing", "trade": VendorTrade.objects.get(name="Roofing")},
        lot=lot_b,
        rating=4,
        work_kind="Roof repair",
        worked_on=timezone.localdate().replace(day=1),
        cost_band="",
        text="Lot B roofer review text that is long enough to count.",
        hire_again=True,
        show_identity=False,
    )
    vendor_review_service.decide(actor=board, review=review_b, approve=True)
    # A photo of owner B's review that still waits for the board (D140): other
    # residents get 404 until it is approved.
    from django.core.files.uploadedfile import SimpleUploadedFile
    from PIL import Image

    from community import vendor_review_photos

    jpeg = io.BytesIO()
    Image.new("RGB", (64, 48), (30, 100, 160)).save(jpeg, "JPEG")
    photo_b = vendor_review_photos.add_photo(
        actor=owner_b,
        review=review_b,
        uploaded=SimpleUploadedFile("p.jpg", jpeg.getvalue(), content_type="image/jpeg"),
    )
    # Capital contribution on lot B's sale (0.55.0): an exemption waiting.
    from ledger.models import CapitalContribution

    contribution_b = CapitalContribution.objects.create(
        lot=lot_b,
        account=Account.objects.unscoped("test").get(lot=lot_b, closed_on__isnull=True),
        transfer_date=timezone.localdate(),
        amount_cents=50000,
        fund="reserve",
        basis="fixed amount",
        method="exempt",
        exemption="spouse",
        exemption_reason="Lot B transfer to spouse",
        recorded_by=board,
    )
    targets = {
        "contribution_b": contribution_b.pk,
        "special_assessment": special.pk,
        "agenda_item": agenda_item.pk,
        "agenda_topic_b": agenda_topic_b.pk,
        "plan_b": plan_b.pk,
        "writeoff_b": writeoff_b.pk,
        "claim_b": claim_b.pk,
        "claim_b_file": claim_b_file.pk,
        "claim_request_b": claim_request_b.pk,
        "vendor_check": vendor_check.pk,
        "disbursement": disbursement.pk,
        "mailing": mailing.pk,
        "communication": communication.pk,
        "checkout_b": checkout_b.pk,
        "payment_b": payment_b.pk,
        "refund_b": refund_b.pk,
        "alert_b": alert_b.pk,
        "autopay_setup_b": autopay_setup_b.pk,
        "autopay_review_b": autopay_review_b.pk,
        "bank_connection": bank_connection.pk,
        "statement_import": statement_import.pk,
        "opening_balance": opening_balance.pk,
        "reservation_b": reservation_b.pk,
        "area": area.pk,
        "account_b": account_b.pk,
        "proxy_b": proxy_b.pk,
        "election": election.pk,
        "consent": consent.pk,
        "resolution": resolution.pk,
        "signoff_b": signoff_b.pk,
        "seat_proposal": seat_proposal.pk,
        "person_merge": person_merge.pk,
        "merged_person": person_merge.duplicate_id,
        "merge_proposal": merge_proposal.pk,
        "suspension_b": suspension_b.pk,
        "removal_b": removal_b.pk,
        "login_b": login_b_user.pk,
        "contract": contract.pk,
        "change_b": change_b.pk,
        "owner_change_b": owner_change_b.pk,
        "owner_change_b_file": owner_change_b_file.pk,
        "request_b": request_b.pk,
        "request_b_file": request_b_file.pk,
        "committee_b": committee_b.pk,
        **_social_targets(board, owner_b, person_b),
        **_volunteer_targets(board, owner_b, person_b),
        "topic_b": topic_b.pk,
        "task_b": task_b.pk,
        "membership_b": membership_b.pk,
        "account_contact_b": contact_b.pk,
        "contact_method_b": method_b.pk,
        "lot": lot_b.pk,
        "person": person_b.pk,
        "ownership": Ownership.objects.unscoped("t").get(person=person_b).pk,
        "seat": BoardSeat.objects.unscoped("t").get(person=person_b).pk,
        "office": OfficeHolding.objects.unscoped("t").get(person=person_b).pk,
        "role": RoleAssignment.objects.unscoped("t").get(person=person_b).pk,
        "nomination": SysadminNomination.objects.unscoped("t").get(pk=nomination.pk).pk,
        "invitation": Invitation.objects.unscoped("t").get(pk=invitation.pk).pk,
        "reset": MfaReset.objects.unscoped("t").get(pk=reset.pk).pk,
        "recovery_b": (recovery_b := _recovery_for(owner_b)).pk,
        "shorten_b": _shortening_for(recovery_b, board).pk,
        "board_announcement": board_note.pk,
        "board_draft": SavedDraft.objects.create(
            user=board, kind="announcement", data={"title": "Draft"}
        ).pk,
        # A background run's progress (owner 2026-12-04): only the person
        # who pressed or someone allowed to do the work reads it.
        "background_b": _background_run_for(board).pk,
        "bulk_run_b": _background_run_for(board, kind="core.bulk_email").pk,
        "event": board_event.pk,
        "event_slot": event_slot.pk,
        "task": task.pk,
        "board_document": board_document.pk,
        "lot_b_document": lot_b_document.pk,
        "executive_meeting": executive_meeting.pk,
        "action_item_b": action_item_b.pk,
        "packet_meeting": packet_meeting.pk,
        "board_packet": board_packet.pk,
        "records_request_b": records_request_b.pk,
        "dues_rate": _dues_rate().pk,
        "draft_vote": draft_vote.pk,
        "draft_amendment_ballot": draft_amendment_ballot.pk,
        "draft_amendment": draft_amendment.pk,
        "draft_survey": draft_survey.pk,
        "draft_survey_question": draft_survey_question.pk,
        "arc_b": arc_b.pk,
        "arc_b_file": arc_b_file.pk,
        "violation_b": violation_b.pk,
        "violation_b_file": violation_b_file.pk,
        "vendor": vendor.pk,
        "review_b": review_b.pk,
        "photo_b": photo_b.pk,
        "review_vendor": review_b.vendor_id,
        "vendor_round": OnboardingRound.objects.create(vendor=vendor, created_by=board).pk,
        "work_order": work_order.pk,
        "work_order_quote": work_order_quote.pk,
        "inspection_plan": inspection_plan.pk,
        "inspection": inspection.pk,
        "inspection_photo": inspection_photo.pk,
        "inspection_report": inspection_report.pk,
        "inspection_finding": inspection_finding.pk,
        "invoice": invoice.pk,
        "invoice_file": invoice_file.pk,
        "lot_id_b": lot_b.pk,
        "collection": collection.pk,
        "budget": budget.pk,
        "reserve_component": reserve_component.pk,
        "resale_b": resale_b.pk,
        "report": "ar_aging",
    }
    return {
        "owner_a": owner_a,
        "owner_b": owner_b,
        "board": board,
        "board2": board2,
        "lot_a": lot_a,
        "lot_b": lot_b,
        "targets": targets,
    }


@pytest.fixture(scope="module")
def matrix_world(django_db_setup, django_db_blocker):
    """The world, built once per worker for this module and rolled back at its end
    (0.92.1, D-SPEED G: it was built for each of about 1,400 tests, a fifth of the
    suite's time); each test runs in its own savepoint inside it, so it starts
    from exactly the rows a fresh world has, as the sweeps already do."""
    with django_db_blocker.unblock():
        atomic = transaction.atomic()
        atomic.__enter__()
        try:
            yield build_world()
        finally:
            transaction.set_rollback(True)
            atomic.__exit__(None, None, None)


@pytest.fixture
def world(matrix_world, db):
    """A test's own view of the world: each login and home read afresh from the
    database and the targets copied, so nothing a test changes in memory reaches
    the next."""
    from django.db import models

    fresh = {}
    for key, value in matrix_world.items():
        if isinstance(value, models.Model):
            value = type(value)._base_manager.get(pk=value.pk)
        elif isinstance(value, dict):
            value = dict(value)
        fresh[key] = value
    return fresh


def _social_targets(board, owner_b, person_b) -> dict:
    """Owner B's social committee (0.72.0): its event, B's bring-list line,
    B's conversation with it and B's proposed sender name."""
    from comms import social
    from governance import committee_settings
    from governance import services as gov

    social_b = gov.create_committee(name="Lot B social committee", actor=board)
    committee_settings.update_settings(social_b, kind="social", actor=board)
    gov.appoint_committee_member(social_b, person=person_b, actor=board)
    event_b = social.create_event(
        social_b,
        title="Lot B block party",
        starts_at=timezone.now() + timedelta(days=5),
        actor=owner_b,
    )
    line_b = social.add_bring_item(event_b, item="Lot B lemonade", actor=owner_b)
    from comms import services as comms_services

    private_b = social.create_event(
        social_b,
        title="Lot B committee dinner",
        starts_at=timezone.now() + timedelta(days=6),
        committee_only=True,
        actor=owner_b,
    )
    want_b = social.add_want(private_b, item="Lot B plates", needed=4, actor=owner_b)
    committee_event_b = comms_services.create_event(
        title="Lot B committee note",
        starts_at=timezone.now() + timedelta(days=8),
        committee=social_b,
        actor=owner_b,
    )
    proposal_b = committee_settings.propose_sender_name(
        social_b, name="Lot B Social Crew", actor=owner_b
    )
    return {
        "social_b": social_b.pk,
        "social_event_b": event_b.pk,
        "bring_line_b": line_b.pk,
        "want_b": want_b.pk,
        "committee_event_b": committee_event_b.pk,
        "conversation_b": social.conversation_for(social_b, person_b).pk,
        "sender_proposal_b": proposal_b.pk,
    }


def _recovery_for(user):
    from accounts.models import AccountRecovery

    now = timezone.now()
    return AccountRecovery.objects.create(
        subject=user,
        wait_hours=48,
        lock_hours=48,
        ready_at=now + timedelta(hours=48),
        expires_at=now + timedelta(days=9),
    )


def _dues_rate():
    """A monthly assessment scheduled for next year (D149)."""
    import datetime

    from ledger.models import AssessmentRate

    year = timezone.localdate().year + 1
    return AssessmentRate.objects.create(
        amount_cents=5000, effective_month=datetime.date(year, 1, 1), source="rule"
    )


def _shortening_for(row, board):
    from accounts.models import IdentityCheck, RecoveryShortening

    return RecoveryShortening.objects.create(
        recovery=row,
        proposed_by=board,
        reason="Locked out before a vote",
        identity_check=IdentityCheck.IN_PERSON,
        identity_note="Met in person",
        expires_at=timezone.now() + timedelta(hours=24),
    )


def _volunteer_kind_targets(board, owner_b, grounds_b, photo: bytes) -> dict:
    """Owner B is on a shift and on a helpers' list, with one request open and
    one recorded with a photo; another shift is open."""
    from datetime import time

    from django.core.files.uploadedfile import SimpleUploadedFile

    from documents.attachments import attachments_for
    from operations import volunteer_calls, volunteer_shifts, volunteer_work
    from operations import volunteering as vol

    today = timezone.localdate()
    base = {"subtitle": "", "job_text": "", "places": "", "committee": grounds_b}
    clean_up = vol.create_activity(
        values={**base, "kind": "shifts", "title": "Clean-up day", "back_out_hours": 48},
        actor=board,
    )
    day = {"day": today + timedelta(days=20), "people_needed": 3, "label": "Entrance beds"}
    shift_b, shift_open = (
        volunteer_shifts.add_shift(
            clean_up, values={**day, "start_time": time(a), "end_time": time(b)}, actor=board
        )
        for a, b in ((9, 11), (13, 15))
    )
    vol.set_state(clean_up, state="open", actor=board)
    volunteer_shifts.join(shift_b, actor=owner_b)
    helpers = vol.create_activity(
        values={**base, "kind": "on_call", "title": "Storm drain helpers"}, actor=board
    )
    vol.set_state(helpers, state="open", actor=board)
    helpers.refresh_from_db()
    vol.join_backup(helpers, actor=owner_b)
    call_b, recorded = (
        volunteer_calls.ask(helpers, what=what, needed_on=today, actor=board)
        for what in ("Lot B drain is blocked", "Lot B leaves")
    )
    volunteer_calls.answer(recorded, come=True, actor=owner_b)
    work_b = volunteer_work.file_record(
        call=recorded,
        helper_ids=[vol.person_id(owner_b)],
        done_on=today,
        photos=[SimpleUploadedFile("drain.jpg", photo, content_type="image/jpeg")],
        actor=owner_b,
    )
    return {
        "shift_activity": clean_up.pk,
        "shift_b": shift_b.pk,
        "shift_open": shift_open.pk,
        "call_activity": helpers.pk,
        "call_b": call_b.pk,
        "work_b": work_b.pk,
        "work_b_file": attachments_for(work_b).first().pk,
    }


def _volunteer_targets(board, owner_b, person_b) -> dict:
    """Volunteering (D-VOLUNTEER): Lot B's grounds committee runs an open
    activity; owner B holds a turn marked done with a photo and a withdrawn
    swap offer; another turn is open."""
    from django.core.files.uploadedfile import SimpleUploadedFile
    from PIL import Image

    from documents.attachments import attachments_for
    from governance import services as gov
    from operations import volunteering as vol

    grounds_b = gov.create_committee(name="Lot B grounds committee", actor=board)
    gov.appoint_committee_member(grounds_b, person=person_b, actor=board)
    today = timezone.localdate()
    values = {
        "title": "Lawn care",
        "subtitle": "One week each",
        "job_text": "Mow the common lawn",
        "places": "Common lawn, Basin floor",
        "committee": grounds_b,
        "season_start": today,
        "season_end": today + timedelta(days=62),
        "turn_days": 7,
        "back_out_hours": 48,
        "swap_hours": 24,
        "open_alert_days": 4,
        "late_days": 2,
        "photo_required": True,
    }
    activity = vol.create_activity(values=values, actor=board)
    vol.set_state(activity, state="open", actor=board)
    vol.create_activity(values={**values, "title": "Lot B draft activity"}, actor=board)
    vol.accept_terms(typed_name="Owner Bravo", adult=True, agree=True, actor=owner_b)
    turns = vol.turns(activity)
    turn_b, turn_b2, turn_open = turns[0], turns[3], turns[5]
    vol.take(turn_b, actor=owner_b)
    vol.take(turn_b2, actor=owner_b)
    swap_b = vol.ask_swap(turn_b2, actor=owner_b)
    vol.withdraw_swap(swap_b, actor=owner_b)
    jpeg = io.BytesIO()
    Image.new("RGB", (64, 48), (40, 140, 60)).save(jpeg, "JPEG")
    done_b = vol.mark_done(
        turn_b,
        done_on=today,
        covered=["Common lawn"],
        photos=[SimpleUploadedFile("cut.jpg", jpeg.getvalue(), content_type="image/jpeg")],
        actor=owner_b,
    )
    return {
        "volunteer_activity": activity.pk,
        "turn_b": turn_b.pk,
        "turn_open": turn_open.pk,
        "swap_b": swap_b.pk,
        "done_b": done_b.pk,
        "done_b_file": attachments_for(done_b).first().pk,
        **_volunteer_kind_targets(board, owner_b, grounds_b, jpeg.getvalue()),
    }


def _url(name, key, targets):
    kwargs = {}
    if key:
        kwargs["pk"] = targets[key]
    if name == "draft_delete":
        kwargs["kind"] = "announcement"
    elif name == "recovery_shorten_decide":
        kwargs["sid"] = targets["shorten_b"]
    elif name == "nomination_decide" or name == "reset_decide":
        kwargs["decision"] = "approve"
    elif name == "invitation_action":
        kwargs["action"] = "revoke"
    elif name == "inspection_plan_action":
        kwargs["action"] = "start"
    elif name in ("inspection_photo", "inspection_photo_remove"):
        kwargs["photo_id"] = targets["inspection_photo"]
    elif name == "inspection_report_file":
        kwargs["file_id"] = targets["inspection_report"]
    elif name == "inspection_finding_action":
        kwargs["finding_id"] = targets["inspection_finding"]
        kwargs["action"] = "close"
    elif name in ("signature_place_page", "signature_place_picture"):
        kwargs.update(pk=1, number=1)
    elif name == "signature_style_preview":
        kwargs["style"] = "dancing"
    elif name == "task_close":
        kwargs["status"] = "done"
    elif name in ("added_document", "added_file", "added_letter", "added_arc"):
        kwargs["pk"] = 1  # none exists here: the uploader rule is in test_add_document.py
    elif name == "task_file":
        kwargs.update(pk=1, file_id=1)
    elif name == "document_version_download":
        kwargs["version"] = 1
    elif name == "document_archive":
        kwargs["action"] = "archive"
    elif name == "meeting_action":
        kwargs["action"] = "notice"
    elif name == "meeting_live_action":
        kwargs["action"] = "end"
    elif name == "meeting_here":
        kwargs["code"] = "1.0"
    elif name == "meeting_checkin_action":
        kwargs["action"] = "walk_in"
    elif name == "meeting_attendance_log":
        kwargs["fmt"] = "pdf"
    elif name == "records_request_action":
        kwargs["action"] = "withdraw"
    elif name == "vote_action" or name == "survey_action":
        kwargs["action"] = "open"
    elif name == "survey_question_action":
        kwargs["action"] = "remove"
    elif name == "arc_action":
        kwargs["action"] = "withdraw"
    elif name == "arc_decide":
        kwargs["kind"] = "decision"
    elif name in ("arc_file", "arc_file_remove"):
        kwargs["file_id"] = targets["arc_b_file"]
    elif name == "arc_letter":
        kwargs["decision_id"] = 1
    elif name == "lot_transfer_forward":
        kwargs["person_id"] = targets["person"]
    elif name == "document_send":
        kwargs = {"kind": "violation_notice", "key": str(targets[key])}
    elif name == "violation_action":
        kwargs["action"] = "send_notice"
    elif name == "violation_file":
        kwargs["file_id"] = targets["violation_b_file"]
    elif name == "account_change_deed":
        kwargs["file_id"] = targets["owner_change_b_file"]
    elif name == "request_file":
        kwargs["file_id"] = targets["request_b_file"]
    elif name == "request_action":
        kwargs["action"] = "withdraw"
    elif name == "account_change_decide" or name == "seat_nomination_decide":
        kwargs["decision"] = "approve"
    elif name == "arc_signoff_action":
        kwargs["action"] = "prepare"
    elif name == "arc_paper_check":
        kwargs.update(scan_id=1, action="confirm")
    elif name == "arc_paper_file":
        kwargs.update(scan_id=1, file_id=1)
    elif name == "signoff_file":
        kwargs["file_id"] = targets["arc_b_file"]
    elif name == "election_action":
        kwargs["action"] = "nominate"
    elif name == "contract_action":
        kwargs["action"] = "approve"
    elif name == "committee_action":
        kwargs["action"] = "topic"
    elif name == "committee_task_close":
        kwargs["task_id"] = targets["task_b"]
    elif name == "thread_post":
        kwargs["kind"] = "request"
    elif name == "thread_email_confirm":
        kwargs["kind"] = "request"
        kwargs["email_id"] = 1
    elif name in ("thread_reply_many", "thread_anonymous", "thread_conversation"):
        kwargs["kind"] = "request"
    elif name == "thread_participant_end":
        kwargs.update(kind="request", participant_id=1)
    elif name == "thread_outside_revoke":
        kwargs.update(kind="request", code_id=1)
    elif name == "thread_discard":
        kwargs.update(kind="request", message_id=1)
    elif name == "agenda_source_put":
        kwargs["key"] = "violation"
    elif name == "follow_up_set":
        kwargs["kind"] = "violation"
    elif name == "work_order_action":
        kwargs["action"] = "cancel"
    elif name == "invoice_action":
        kwargs["action"] = "submit"
    elif name == "invoice_bill_action":
        kwargs |= {"pk": 1, "action": "again"}
    elif name == "invoice_file":
        kwargs["file_id"] = targets["invoice_file"]
    elif name == "work_order_file":
        kwargs["file_id"] = targets["work_order_quote"]
    elif name in ("interfund_loan", "reserve_import_detail"):
        kwargs = {"pk": 1}
    elif (
        name == "my_payment_slips"
        or name == "my_statement_pdf"
        or name in ("my_yearly_summary", "my_yearly_summary_pdf")
        or name
        in (
            "pay_online",
            "pay_checkout",
            "pay_saved_bank",
            "saved_bank_remove",
            "autopay",
            "autopay_start",
            "autopay_cancel",
            "autopay_schedule",
            "autopay_installments",
        )
    ):
        kwargs = {"lot_id": targets["lot_id_b"]}
    elif name == "lot_ledger_action":
        kwargs["action"] = "credit"
    elif name == "lot_statement_pdf":
        kwargs["kind"] = "statement"
    elif name == "lot_notice_pdf" or name == "collection_notice_pdf":
        kwargs["kind"] = "first"
    elif name in ("chargeback_detail", "journal_entry", "returned_check"):
        kwargs = {"pk": 1}
    elif name in ("chargeback_file", "journal_entry_file"):
        kwargs = {"pk": 1, "file_id": 1}
    elif name == "accounting_1099":
        kwargs = {"year": 2026}
    elif name == "my_history_statement_pdf":
        kwargs = {"index": 0}
    elif name == "collection_action":
        kwargs["action"] = "send_reminder"
    elif name == "reserve_component_action":
        kwargs["action"] = "restore"
    elif name == "resale_action":
        kwargs["action"] = "issue"
    elif name == "report_run":
        kwargs = {"key": "ar_aging"}
    elif name == "reservation_action":
        kwargs["action"] = "cancel"
    elif name == "meeting_packet_zip":
        kwargs = {"pk": targets["packet_meeting"], "packet_id": targets["board_packet"]}
    elif name == "event_slot_action":
        kwargs["action"] = "join"
    elif name in ("event_bring_action", "event_want_action"):
        kwargs["action"] = "change"
    elif name == "committee_sender_decide":
        kwargs["decision"] = "accept"
    elif name == "setup_step":
        kwargs["step"] = "charge"
    elif name in ("help_topic", "help_text_save"):
        kwargs["slug"] = "paying"
    elif name == "community_guide_edit":
        kwargs = {"key": "trash_day"}
    elif name == "amendment_as_amended":
        kwargs = {"document": "declaration"}
    elif name == "guide":
        kwargs = {"slug": "board"}
    elif name == "guide_picture":
        kwargs = {"slug": "board", "name": "board-dashboard"}
    elif name == "disbursement_action":
        kwargs["action"] = "approve"
    elif name in ("collection_legal_file", "capital_project_file", "insurance_claim_file"):
        kwargs["file_id"] = 1
    elif name == "writeoff_action":
        kwargs["action"] = "approve"
    elif name in ("special_assessment_action", "payment_plan_action"):
        kwargs["action"] = "cancel" if name == "special_assessment_action" else "approve"
    elif name == "reimbursement_action":
        kwargs["action"] = "approve"
    elif name == "reimbursement_request_action":
        kwargs["action"] = "decide"
    elif name == "reimbursement_file":
        kwargs["file_id"] = targets["claim_b_file"]
    elif name == "vendor_check_action":
        kwargs["action"] = "void"
    elif name in (
        "register_template",
        "historic_template",
        "register_export",
        "arc_neighbor_template",
        "arc_neighbor_export",
    ):
        kwargs["fmt"] = "xlsx"
    elif name == "presidents_letter_action":
        kwargs = {"pk": 1, "action": "draft"}
    elif name == "keys_service":
        kwargs["service"] = "stripe"
    elif name == "sysadmin_area":
        kwargs["slug"] = "health"
    elif name == "job_time":
        kwargs["name"] = "late_fees"
    elif name == "server_secret":
        kwargs["kind"] = "rotate_kek"
    elif (
        name in ("host_task_detail", "recovery_kit_download")
        or name.startswith("register_import_")
        or name.startswith("arc_neighbor_import_")
        or name in PK_ONE
    ):
        kwargs["pk"] = 1
    elif name == "vendor_onboarding_action":
        kwargs["action"] = "approve"
    elif name == "vendor_onboarding_file":
        kwargs["file_id"] = 1
    elif name == "vendor_onboarding_vendor_action":
        kwargs["action"] = "update"
    elif name.endswith("_document_file"):
        kwargs["item"] = 1
    elif name == "topic_request_file":
        kwargs["file_id"] = 1
    elif name == "vendor_w9_disposal":
        kwargs = {"pk": 1, "step": "propose"}
    elif name in ("vendor_review_decide", "vendor_review_photo_decide"):
        kwargs["action"] = "approve"
    elif name == "vendor_review_action":
        kwargs["action"] = "withdraw"
    elif name == "volunteer_photo":
        kwargs["file_id"] = targets["done_b_file"]
    elif name == "volunteer_work_photo":
        kwargs["file_id"] = targets["work_b_file"]
    elif name == "inbox_attachment":
        kwargs = {"pk": 1, "file_id": 1}
    elif name == "inbox_address_decide":
        kwargs = {"pk": 1, "decision": "approve"}
    elif name == "inbox_purge_decide":
        kwargs = {"pk": 1}
    elif name == "inbox_follow_up_done":
        kwargs = {"pk": 1, "action_id": 1}
    elif name == "delayed_action":
        kwargs = {"pk": 1, "decision": "cancel"}
    elif name in ("amendment_edit", "amendment_remove"):
        kwargs["aid"] = targets["draft_amendment"]
    elif name == "amendment_paper_scan":
        kwargs["scan_id"] = 1
    elif name == "amendment_paper_file":
        kwargs.update(scan_id=1, file_id=1)
    elif name.startswith("setup_scan_"):
        kwargs = {"pk": 1}
    elif name == "amendment_copy_file":
        kwargs["copy_id"] = 1
    elif name == "bulk_confirm":
        kwargs = {"key": "collections.reminder"}
    elif name in ("historic_budget", "budget_prepare_historic"):
        kwargs = {"fiscal_year": 2025}
    return reverse(name, kwargs=kwargs)


@pytest.mark.parametrize("name", sorted(PROTECTED))
def test_owner_a_cannot_reach_owner_b_data(client, world, name):
    method, key = PROTECTED[name]
    client.force_login(world["owner_a"])
    url = _url(name, key, world["targets"])
    response = client.get(url) if method == "GET" else client.post(url, {})
    if name == "my_lot":  # their own page: allowed, but must not show B's lot
        assert response.status_code == 200
        assert b"2 Bravo Way" not in response.content
        assert b"1 Alpha Way" in response.content
    else:
        assert response.status_code in (403, 404), f"{name} -> {response.status_code}"
    # Nothing changed as a side effect.
    assert Ownership.objects.unscoped("t").filter(end_date__isnull=False).count() == 0
    assert not RoleAssignment.objects.unscoped("t").filter(role=Role.SYSADMIN).exists()


@pytest.mark.parametrize("name", sorted(PROTECTED))
def test_anonymous_visitors_are_sent_to_sign_in(client, world, name):
    method, key = PROTECTED[name]
    url = _url(name, key, world["targets"])
    response = client.get(url) if method == "GET" else client.post(url, {})
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("account_login"))


SIGNIN_HELP_PAGES = sorted(n for n in PUBLIC if n.startswith("signin_help"))


@pytest.mark.parametrize("name", SIGNIN_HELP_PAGES)
def test_signin_help_pages_are_open_and_serve_no_portal_data(client, world, name):
    response = client.get(reverse(name))
    assert response.status_code == 200, name
    assert "_auth_user_id" not in client.session
    for marker in (*BOARD_ONLY_MARKERS, b"1 Alpha Way", b"2 Bravo Way", b"@example"):
        assert marker not in response.content, (name, marker)


@pytest.mark.parametrize("name", sorted(OLD_EMAIL_LINKS))
def test_no_anonymous_access_through_emailed_links(client, world, name):
    kwargs = {"token": "x" * 43}
    if name == "signoff_link_file":
        kwargs["file_id"] = 1
    response = client.get(reverse(name, kwargs=kwargs))
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("account_login"))


@pytest.mark.parametrize("option", ["pay", "monthly", "annual"])
def test_make_a_payment_never_opens_another_home(client, world, option):
    """Make a Payment (2026-11-29): My account's ?option=&home= only picks
    what is shown; lot B's home never opens for owner A, by GET or by the
    quote form, and nothing is started."""
    from payments.models import PendingCheckout

    client.force_login(world["owner_a"])
    session = client.session  # a fresh password check, as the auto-pay options need
    session["account_authentication_methods_user"] = str(world["owner_a"].pk)
    session["account_authentication_methods"] = [
        {"method": "password", "at": timezone.now().timestamp(), "reauthenticated": True}
    ]
    session.save()
    lot_b = world["targets"]["lot_id_b"]
    before = PendingCheckout.objects.unscoped("t").count()
    response = client.get(reverse("my_account"), {"option": option, "home": lot_b, "all": 1})
    assert response.status_code == 200
    assert b"2 Bravo Way" not in response.content
    assert f"make-payment-{lot_b}".encode() not in response.content
    response = client.post(reverse("pay_online", args=[lot_b]), {"amount": "10.00"})
    assert response.status_code in (403, 404)
    assert PendingCheckout.objects.unscoped("t").count() == before


def test_owner_sees_own_lot_detail(client, world):
    client.force_login(world["owner_a"])
    response = client.get(reverse("lot_detail", args=[world["lot_a"].pk]))
    assert response.status_code == 200
    assert b"1 Alpha Way" in response.content
    assert b"Transfer to new owner" not in response.content  # board-only controls


@pytest.mark.parametrize(
    ("who", "allowed", "denied"),
    [
        (
            "auditor",
            ["lot_list", "sysadmin_activity", "activity_log", "sends", "inspections"],
            [
                "inspection_plan_new",
                "board_home",
                "people",
                "sysadmin_home",
                "helper_insights",
                "signin_insights",
                "service_costs",
                "system_status",
                "system_update_review",
                "server_tasks",
                "system_restart",
                "backup_restore",
                "backup_schedule",
                "keys_connections",
                "recovery_kit",
                "file_store",
                "system_repair",
                "dr_test",
                "backup_now",
                "system_preview",
                "invitations",
                "approvals",
                "board_permissions",
                "suspended_logins",
                "approval_rules",
                "server_approval_rules",
            ],
        ),
        (
            "sysadmin",
            [
                "sysadmin_home",
                "helper_insights",
                "signin_insights",
                "service_costs",
                "connector_admin",
                "system_update_review",
                "invitations",
                "keys_connections",
                "system_repair",
                "suspended_logins",
                "error_reports",
                "approval_rules",
                "server_approval_rules",
            ],
            [
                "lot_list",
                "board_home",
                "people",
                "people_signin_methods",
                "sysadmin_activity",
                "activity_log",
                "sends",
                "my_lot",
                "board_permissions",
            ],
        ),
        (
            "arc",
            [],
            [
                "inspections",
                "lot_list",
                "board_home",
                "people",
                "sysadmin_home",
                "helper_insights",
                "signin_insights",
                "service_costs",
                "system_status",
                "system_update_review",
                "server_tasks",
                "system_restart",
                "backup_restore",
                "backup_schedule",
                "keys_connections",
                "recovery_kit",
                "system_repair",
                "dr_test",
                "backup_now",
                "system_preview",
                "error_reports",
                "people_signin_methods",
                "my_lot",
                "board_permissions",
                "suspended_logins",
                "config_export",
                "config_compare",
                "setup_import",
                "approval_rules",
                "server_approval_rules",
            ],
        ),
    ],
)
def test_role_page_access(client, world, who, allowed, denied):
    user = make_member(
        roles=[{"auditor": Role.AUDITOR, "sysadmin": Role.SYSADMIN, "arc": Role.ARC_REVIEWER}[who]]
    )
    client.force_login(user)
    for name in allowed:
        assert client.get(reverse(name)).status_code == 200, name
    for name in denied:
        assert client.get(reverse(name)).status_code == 403, name
    if who == "sysadmin":
        # D-SYSADMIN: the old pages send a sysadmin to the dashboard, and every
        # area page opens.
        from core import sysadmin

        for name in ("system_status", "server_tasks"):
            assert client.get(reverse(name))["Location"] == reverse("sysadmin_home"), name
        for area in sysadmin.AREAS:
            assert client.get(sysadmin.url(area.slug)).status_code == 200, area.slug
    else:
        from core import sysadmin

        for area in sysadmin.AREAS:
            if not area.url_name:
                assert client.get(sysadmin.url(area.slug)).status_code == 403, area.slug


EXECUTIVE_PAGES = sorted(
    name
    for name, (method, key) in PROTECTED.items()
    if key == "executive_meeting" and method == "GET"
)


@pytest.mark.parametrize("name", EXECUTIVE_PAGES)
def test_the_auditor_never_reaches_an_executive_session(client, world, name):
    """Owner 2026-12-08: executive sessions are the board's and the manager's
    (meeting.view_executive); the auditor gets 404 (or the page's own 403 where
    the step is not theirs on any meeting) and never the session's content."""
    client.force_login(make_member(roles=[Role.AUDITOR]))
    response = client.get(_url(name, "executive_meeting", world["targets"]))
    assert response.status_code in (403, 404), f"{name} -> {response.status_code}"
    assert b"Board executive session" not in response.content


def test_board_pages_load(client, world):
    client.force_login(world["board"])
    # The old Board overview sends bookmarks to My items (streamlining).
    assert client.get(reverse("board_home"))["Location"] == reverse("my_items")
    # Invitations is one page for the board (0.69.0); the old addresses redirect.
    signups = reverse("rollout")
    assert client.get(reverse("invitations"))["Location"].startswith(signups)
    assert client.get(reverse("lot_list") + "?view=signups")["Location"] == signups
    assert client.get(signups).status_code == 200
    assert client.get(reverse("approvals"))["Location"] == reverse("decisions") + "?kind=second"
    for name in (
        "people",
        "decisions",
        "lot_list",
        "sysadmin_activity",
        "activity_log",
        "sends",
        "backup_schedule",
        "board_permissions",
        "suspended_logins",
        "approval_rules",
        "server_approval_rules",
    ):
        assert client.get(reverse(name)).status_code == 200, name
    for key, name in (("person", "person_detail"), ("lot", "lot_detail")):
        assert client.get(reverse(name, args=[world["targets"][key]])).status_code == 200
    # D-SYSADMIN: the board reads Server tasks' parts on the area pages that
    # hold no health figures (D9: those stay the sysadmin's), and Server tasks
    # opens Task history; the dashboard and the health areas refuse.
    from core import sysadmin

    assert client.get(reverse("server_tasks"))["Location"] == sysadmin.url("history")
    assert client.get(reverse("sysadmin_home")).status_code == 403
    for area in sysadmin.AREAS:
        if area.url_name:
            continue
        expected = 200 if area.permission == "system.view_tasks" else 403
        assert client.get(sysadmin.url(area.slug)).status_code == expected, area.slug


def test_transfer_through_the_page_revokes_the_seller_at_once(client, world):
    buyer = PersonFactory()
    client.force_login(world["board"])
    client.post(
        reverse("lot_transfer", args=[world["lot_a"].pk]),
        {"new_owners": [buyer.pk], "transfer_date": days_ago(0).isoformat()},
    )
    client.force_login(world["owner_a"])
    assert client.get(reverse("lot_detail", args=[world["lot_a"].pk])).status_code == 404
    assert client.get(reverse("my_lot")).status_code == 403


def test_sysadmin_requests_are_audited_and_shown_to_the_board(client, world):
    from audit.models import AuditEvent

    admin = make_member(roles=[Role.SYSADMIN])
    client.force_login(admin)
    client.get(reverse("system_status"))
    event = AuditEvent.objects.filter(action="sysadmin.request", actor=admin).latest("id")
    assert event.metadata["view"] == "system_status"
    client.force_login(world["board"])
    page = client.get(reverse("sysadmin_activity")).content.decode()
    from core.people import display_name

    assert "sysadmin.request" in page and display_name(admin) in page
    assert admin.email not in page  # by name, never the email (0.91 follow-up)


def test_reset_code_is_shown_once_to_the_approver(client, world):
    from audit.models import AuditEvent
    from core.tests.test_fresh_registry import _fresh_client

    reset_id = world["targets"]["reset"]
    client.force_login(world["board2"])
    _fresh_client(client)  # D168: approving a sign-in reset asks
    with mock.patch("community.tasks.notify_board.defer"):
        response = client.post(reverse("reset_decide", args=[reset_id, "approve"]))
    assert response.status_code == 200
    code = response.context["code"]
    assert code.encode() in response.content
    assert response["Cache-Control"].startswith("max-age=0")
    assert code not in str(list(AuditEvent.objects.values_list("metadata", flat=True)))


@pytest.mark.parametrize("name", sorted(VOTING_REDIRECTS))
def test_old_voting_lists_redirect_signed_in_members_only(client, world, name):
    response = client.get(reverse(name))
    assert response["Location"].startswith(reverse("account_login"))
    client.force_login(world["owner_a"])
    response = client.get(reverse(name))
    assert response.status_code == 302 and response["Location"] == VOTING_REDIRECTS[name]
    page = client.get(response["Location"])
    assert page.status_code == 200
    for secret in BOARD_ONLY_MARKERS:
        assert secret not in page.content


@pytest.mark.parametrize(
    "name", sorted(MEMBER_PAGES | {"my_profile", "export_my_data", "prefer_email"})
)
def test_member_pages_require_sign_in(client, world, name):
    response = client.get(reverse(name))
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("account_login"))


@pytest.mark.parametrize("name", sorted(MEMBER_PICTURES))
def test_member_pictures_need_a_sign_in_and_are_404_until_there_is_one(client, world, name):
    response = client.get(reverse(name))
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("account_login"))
    client.force_login(world["owner_a"])
    assert client.get(reverse(name)).status_code == 404


@pytest.mark.parametrize("name", sorted(MEMBER_PAGES))
def test_member_pages_hide_board_only_content_from_owners(client, world, name):
    client.force_login(world["owner_a"])
    # follow: old pages that now redirect to their merged page (streamlining).
    response = client.get(reverse(name), follow=True)
    assert response.status_code == 200
    for secret in BOARD_ONLY_MARKERS:
        assert secret not in response.content


@pytest.mark.parametrize("kind", ["all", "requests", "arc", "violations"])
def test_my_requests_lists_only_my_own_homes_items(client, world, kind):
    """D-MENUS: My requests lists one's requests, ARC requests and violations
    (filter chips); owner B's never show to owner A, in any chip or tab."""
    client.force_login(world["owner_a"])
    for show in ("open", "closed", "all"):
        response = client.get(reverse("requests"), {"mine": "1", "kind": kind, "show": show})
        assert response.status_code == 200
        for secret in (b"Lot B hot tub", b"Lot B boat in driveway", b"Lot B leaking gutter"):
            assert secret not in response.content, (kind, show, secret)
        assert b"2 Bravo Way" not in response.content


def _hide_from_directory(user):
    from community import services as community_services

    community_services.update_my_profile(user=user, in_directory=False)


@pytest.mark.parametrize(
    "q", ["Lot B", "Board", "pond", "counsel", "Executive", "audit", "Draft", "nephew", "Bravo"]
)
def test_search_never_shows_board_only_content(client, world, q):
    """Searching for words from owner B's and board-only records finds none of
    them for owner A (the <mark> highlight is removed before checking). Owners
    on the deed are listed in the neighbor directory unless they hide (0.108,
    D-DIRECTORY-HIDE), so lot B's address may show there and nowhere else;
    owner B hides, so never under their name."""
    import re

    _hide_from_directory(world["owner_b"])
    client.force_login(world["owner_a"])
    response = client.get(reverse("search"), {"q": q})
    assert response.status_code == 200
    page = response.content.replace(b"<mark>", b"").replace(b"</mark>", b"")
    for secret in BOARD_ONLY_MARKERS:
        assert secret not in page
    directory = re.search(rb'<section[^>]*id="area-directory".*?</section>', page, re.S)
    outside = page.replace(directory.group(0), b"") if directory else page
    assert b"2 Bravo Way" not in outside
    if directory:
        from community.models import Person

        name_b = Person.objects.unscoped("t").get(user=world["owner_b"]).display_name
        assert name_b.encode() not in directory.group(0)


def test_board_search_finds_the_same_records(client, world):
    """Positive control for the test above: the words do find these records."""
    client.force_login(world["board"])
    page = client.get(reverse("search"), {"q": "Lot B"}).content
    page = page.replace(b"<mark>", b"").replace(b"</mark>", b"")
    for secret in (b"Lot B hot tub", b"Lot B boat in driveway", b"Lot B leaking gutter"):
        assert secret in page


def test_export_contains_only_my_own_records(client, world):
    import json

    client.force_login(world["owner_a"])
    data = json.loads(client.get(reverse("export_my_data")).content)
    assert [o["lot"] for o in data["community"]["ownerships"]] == [world["lot_a"].number]
    assert "Bravo" not in json.dumps(data)


@pytest.mark.parametrize("name", sorted(MERGED_REDIRECTS))
def test_merged_page_redirects_keep_the_query_for_members_only(client, world, name):
    url = reverse(name) + "?from=bookmark"
    response = client.get(url)
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("account_login"))
    client.force_login(world["owner_a"])
    response = client.get(url)
    assert response.status_code == 301
    assert response["Location"] == reverse(MERGED_REDIRECTS[name]) + "?from=bookmark"


@pytest.mark.parametrize("name", sorted(NAMES_AND_OFFICES))
def test_board_and_committees_shows_names_and_offices_only(client, world, name):
    # 0.108: owners are listed unless they hide; owner B hides, so the page
    # shows no address of theirs (a listed board member's shows, as in the
    # directory: community/tests).
    _hide_from_directory(world["owner_b"])
    response = client.get(reverse(name))
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("account_login"))
    client.force_login(world["owner_a"])
    page = client.get(reverse(name)).content
    # By design: committee names and members' names (owner B chairs nothing
    # secret here), the board with offices.
    assert b"Lot B pond committee" in page
    # Never: committee topics, tasks, notes, other lots' records or contact details.
    for secret in (*BOARD_ONLY_MARKERS, b"Lot B pond plans", b"Lot B pond task"):
        if secret != b"Lot B pond":
            assert secret not in page
    for detail in (b"2 Bravo Way", b"1 Alpha Way", b"@"):
        assert detail not in page.split(b"<main", 1)[-1]


@pytest.mark.parametrize("name", sorted(COMMUNITY_DETAIL))
def test_community_detail_pages_require_sign_in_and_hide_board_content(client, world, name):
    method, key = COMMUNITY_DETAIL[name]
    url = _url(name, key, world["targets"])
    response = client.get(url) if method == "GET" else client.post(url, {})
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("account_login"))
    if method == "GET":
        client.force_login(world["owner_a"])
        page = client.get(url)
        assert page.status_code == 200
        for secret in BOARD_ONLY_MARKERS:
            assert secret not in page.content


def test_home_suggest_gives_addresses_and_owner_names_only(client, world):
    """D96: any signed-in member finds any home by address with its current
    owners' names (public within the community); nothing else about it."""
    response = client.get(reverse("home_suggest"), {"q": "Bravo"})
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("account_login"))
    client.force_login(world["owner_a"])
    response = client.get(reverse("home_suggest"), {"q": "Bravo"})
    assert response.status_code == 200 and response["Cache-Control"] == "no-store"
    results = response.json()["results"]
    assert [r["label"] for r in results] == ["2 Bravo Way"]
    assert set(results[0]) == {"value", "label", "owners"}
    assert b"@" not in response.content and b"$" not in response.content
    for secret in BOARD_ONLY_MARKERS:
        assert secret not in response.content


@pytest.mark.parametrize("name", sorted(OWN_READ_MARKS))
def test_read_marks_need_sign_in_and_mark_only_the_logins_own(client, world, name):
    from governance.models import ResolutionRead

    method, key = OWN_READ_MARKS[name]
    url = _url(name, key, world["targets"])
    send = client.get if method == "GET" else client.post
    response = send(url)
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("account_login"))
    client.force_login(world["owner_a"])
    response = send(url, {"user": world["owner_b"].pk})
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("resolutions"))
    marks = ResolutionRead.objects.filter(resolution_id=world["targets"][key])
    assert list(marks.values_list("user_id", flat=True)) == [world["owner_a"].pk]


# The Inbox's views (D200, 0.90.0): every ?view= follows the page's own
# permission (owners 403 on each, a board member 200), and the old ?f= and
# ?tab= addresses are refused to owners before any redirect
# (comms/tests/test_inbox_views_090.py has each view's rows per role).
INBOX_VIEWS = (
    "needs",
    "mine",
    "owners",
    "vendors",
    "unknown",
    "records",
    "held",
    "unsorted",
    "filed",
    "junk",
    "all",
)


@pytest.mark.parametrize("view", INBOX_VIEWS)
def test_inbox_views_follow_the_permission(client, world, view):
    url = reverse("inbox") + f"?view={view}"
    client.force_login(world["owner_a"])
    assert client.get(url).status_code == 403
    assert client.get(reverse("inbox") + f"?tab={view}").status_code == 403
    client.force_login(world["board"])
    assert client.get(url).status_code == 200


def test_the_auditor_never_reaches_a_recused_members_packet_copy(client, world):
    """0.90.0 review C-1: a recused member's own packet copy (D197) is that
    member's only; the auditor gets 404 on its library entry, its download
    and its .zip."""
    from governance import agenda, packets
    from governance.models import Meeting, MeetingPacket

    lot = LotFactory(street_address="5 Recusal Row")
    member = make_member(board=True, lots=[lot])
    meeting = Meeting.objects.get(pk=world["targets"]["packet_meeting"])
    agenda.add_item(
        title="Fictional fence question", meeting=meeting, subject_lot=lot, actor=world["board"]
    )
    packets.build_packet(meeting, variant="board", actor=world["board"])
    copy = MeetingPacket.objects.get(meeting=meeting, variant="recused", member=member)
    client.force_login(make_member(roles=[Role.AUDITOR]))
    for url in (
        reverse("document_detail", args=[copy.document_id]),
        reverse("document_download", args=[copy.document_id]),
        reverse("meeting_packet_zip", args=[meeting.pk, copy.pk]),
    ):
        assert client.get(url).status_code == 404, url
    client.force_login(member)
    assert client.get(reverse("document_detail", args=[copy.document_id])).status_code == 200
