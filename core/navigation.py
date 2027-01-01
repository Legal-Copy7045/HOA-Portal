"""The sidebar: one definition, filtered per user by the same policy table
the views enforce. Roles are computed once per request here.

Rarely used pages live on hub pages (HUBS) instead of the sidebar: the hub's
entry is shown when at least one of its pages is open to the user (and its
feature is on), counts the hub's waiting items, and is marked current on any
of its pages. A hub with only one page open to the user links straight to it.
Labels match the pages' <h1> (docs/glossary.md).
"""

from __future__ import annotations

import functools

from django.urls import NoReverseMatch, reverse

from community.terms import term_text
from core import features, policy
from core.my_items import MY_ITEMS_PERMISSIONS

# Hub pages: url name -> [(label, url name, icon, permission, description)].
HUBS = {
    # The Votes and surveys page itself lists votes, elections and surveys;
    # these entries decide who sees it and mark it current on their detail
    # pages (one name for every role since D-MENUS, owner 2026-12-02).
    "voting": [
        (
            "Votes",
            "votes",
            "vote",
            "vote.view",
            "Formal, binding votes of the owners.",
        ),
        (
            "Elections",
            "elections",
            "users",
            "vote.view",
            "Board elections: nominations, candidates, ballots and proxies.",
        ),
        (
            "Surveys",
            "surveys",
            "list",
            "survey.view",
            "Informal surveys and polls from the board to hear your views.",
        ),
    ],
    "settings_hub": [
        # The setup wizard (D51): board members who may change rules.
        (
            "Setup guide",
            "setup_home",
            "list",
            "community.manage_rules",
            "Step by step through every set-up decision, showing today's values."
            " Run setup again at any time.",
        ),
        (
            "Community settings",
            "community_settings",
            "sliders",
            "lot.view_all",
            "Every rule in one list: {terms}, deadlines and voting rules, each with its citation.",
        ),
        (
            "ARC request types",
            "arc_project_types",
            "pencil",
            "arc.configure",
            "Types of home improvement project and what each must include.",
        ),
        (
            "ARC approval wording",
            "arc_approval_wording",
            "pencil",
            "arc.configure",
            "The \u201cAbout this approval\u201d wording owners acknowledge on every approval.",
        ),
        (
            "Home neighbors",
            "arc_neighbors",
            "map",
            "arc.configure",
            "Which homes are asked to acknowledge a neighbor's project.",
        ),
        (
            "Letters and certificates",
            "letters_settings",
            "paper-mail",
            "letters.manage",
            "Wording of collection letters and resale certificates, and where to send checks.",
        ),
        (
            "Paper mail settings",
            "paper_mail_settings",
            "paper-mail",
            "mail.print",
            "Where the address prints for window envelopes, and the USPS tracking barcode.",
        ),
        (
            "Pre-launch message hold",
            "mail_hold",
            "lock",
            "mail_hold.view",
            "Before opening: only the board and the sysadmins get email, texts and push; "
            "open mail to the community here.",
        ),
        (
            "Common area booking rules",
            "reservation_settings",
            "calendar",
            "reservation.configure",
            "The common areas, which of them can be booked, and their rules.",
        ),
        (
            "Branding",
            "branding_settings",
            "sliders",
            "branding.manage",
            "Logo and sign-in page picture.",
        ),
        (
            "Lot map",
            "lot_map_settings",
            "map",
            "lot_map.manage",
            "Street names on the Neighbor directory's lot map.",
        ),
        (
            "Features",
            "feature_settings",
            "sliders",
            "features.manage",
            "Switch optional parts of the portal on or off.",
        ),
        (
            "Site use",
            "site_use",
            "chart",
            "analytics.view",
            "Which pages people open, where they go next and what they search for: counts only, "
            "never who.",
        ),
        (
            "Microsoft Clarity",
            "clarity_settings",
            "eye",
            "clarity.manage",
            "Optional recordings and heatmaps of page use, with all text masked.",
        ),
        (
            "Contact retention",
            "retention",
            "clock",
            "retention.manage",
            "Former owners' contact details cleared after the retention period.",
        ),
        (
            "Approval rules",
            "approval_rules",
            "lock",
            "approval_rules.view",
            "Who must approve each action that needs more than one person, waits and "
            "fallbacks; stricter at once, looser after a second board member and a notice.",
        ),
        (
            "Automations",
            "automations",
            "refresh",
            "automation.stop",
            "What the portal does by itself: each switch, its limits and tolerance, and what it "
            "did lately.",
        ),
        (
            "Board permissions",
            "board_permissions",
            "users",
            "board_permissions.view",
            "Which board offices may take each board action; a second board member agrees to "
            "every change.",
        ),
        (
            "Records retention",
            "records_retention",
            "clock",
            "records_retention.manage",
            "How long each type of document is kept, disposal by the board, legal holds.",
        ),
        (
            "Export configuration",
            "config_export",
            "download",
            "config.export",
            "Save this community's settings in a file locked with a passphrase, to start a new "
            "portal the same way.",
        ),
        (
            "Compare portals",
            "config_compare",
            "search",
            "config.export",
            "See what is set differently on another portal, such as the test one. "
            "Changes nothing on either.",
        ),
        (
            "Demo data",
            "demo_data",
            "leaf",
            "system.run_task",
            "Replace everything with a fictional demo dataset (demo and test portals only).",
        ),
    ],
}


def _demo_data_allowed() -> bool:
    from core import demo_reseed

    return demo_reseed.allowed()


# Hub pages shown only to some of the roles that may open them: the manager
# reaches Paper mail settings from Paper mail (its first button), so the
# manager's Settings has one page and the menu links straight to it (WT-009).
TILE_GROUPS = {
    "paper_mail_settings": frozenset({policy.BOARD}),
    # D-CONFIG: the sysadmin's Site settings keeps Branding alone (its menu
    # links straight there); the sysadmin exports from Keys and connections.
    "config_export": frozenset({policy.BOARD}),
    "config_compare": frozenset({policy.BOARD}),
    # D173: the board's and the sysadmin's Settings; staff reach it from the banner.
    "mail_hold": frozenset({policy.BOARD, policy.SYSADMIN}),
    # D181: the sysadmin opens Approval rules from Server instead.
    "approval_rules": frozenset({policy.BOARD}),
}

# Pages the board's Settings front (the Community setup steps, WT-004) already
# covers: still part of the hub (the Settings entry is current on them) but
# not repeated as tiles there. Features is the setup step (WT-038); Contact
# retention is linked from the Privacy step. Branding is setup step 2 (its
# "Open Branding" link) and Community settings holds the same rules as the
# rule steps, so neither is a tile either: a tile never repeats a step
# (WT-002, D88). The sysadmin's plain Settings hub keeps Branding.
COVERED_BY_SETUP = frozenset(
    {"setup_home", "feature_settings", "retention", "branding_settings", "community_settings"}
)


def _group_key(title: str) -> str:
    """A menu group's stable key (its open/closed state is remembered by it): "&" in a label
    (owner 2026-12-12) keeps the key it had with "and"."""
    return title.replace(" & ", " and ").lower().replace(" ", "-")


# 0.78.0 (owner 2026-12-05, admin menu proposal section 4): the board's
# Settings page groups its pages under these headings instead of one flat
# list; the Setup guide is the Setup group's card. Every page of the hub
# but the guide is in exactly one group (core/tests/test_admin_menu_078.py).
SETTINGS_GROUPS = (
    ("Setup", ("community_settings",)),
    ("Home requests (ARC)", ("arc_project_types", "arc_approval_wording", "arc_neighbors")),
    ("Letters and mail", ("letters_settings", "paper_mail_settings", "mail_hold")),
    ("Places and bookings", ("reservation_settings",)),
    ("Records and privacy", ("records_retention", "retention", "site_use", "clarity_settings")),
    ("Look and features", ("branding_settings", "lot_map_settings", "feature_settings")),
    (
        "Board rules and backup",
        (
            "automations",
            "approval_rules",
            "board_permissions",
            "config_export",
            "config_compare",
            "demo_data",
        ),
    ),
)

# Hub pages that exist only on some deployments: listed only while the check
# passes (the page itself answers 404 otherwise). Demo data: D53.
ONLY_WHEN = {"demo_data": _demo_data_allowed}
# Hub tiles whose address picks one optional kind of a shared page: shown only
# while that feature is on.
QUERY_FEATURES: dict[str, str] = {}  # none since 0.110 (the Surveys tile is gone)
# Hubs whose own page is where every child lands (votes, elections and
# surveys all open the Votes and surveys list), so a single child keeps the hub's label
# and links to the hub's own page filtered by this query parameter (the
# child's old URL is only a redirect there).
HUB_KEEPS_LABEL = {"voting": "type"}
# The label for a hub entry kept above when its one page has its own name.
# D-MENUS (owner 2026-12-02): none for voting any more; a tenant who has only
# surveys reads "Votes and surveys" like everyone else.
HUB_SINGLE_LABELS: dict[tuple[str, str], str] = {}

# A hub tile's count includes the pages reached from that tile's page (D89),
# so the waiting item lands on the tile that opens it.
TILE_SUBPAGES = {"board_and_committees": ["committees"]}


# Overview pages whose menu bubble is the sum of their cards' counts, cards
# that may also have their own menu entry (D89). They are left out of their
# section's total so nothing is counted twice there.
def _finance_overview_count(request, groups, counts) -> int:
    from ledger import finance_overview

    return sum(
        finance_overview.card_count(c, counts) for c in finance_overview.open_cards(groups, request)
    )


def _finance_overview_keys(request, groups) -> set[str]:
    from ledger import finance_overview

    return {k for c in finance_overview.open_cards(groups, request) for k in c.counts}


AGGREGATES = {"finance_overview": _finance_overview_count}
# The My items keys behind each overview's bubble (section_total).
AGGREGATE_KEYS = {"finance_overview": _finance_overview_keys}


def section_total(items: list[dict]) -> int:
    """A section heading's count (WD-014): every My items key its entries
    stand for, each once. With no overlap it is the sum of the entries'
    bubbles; an overview whose cards repeat other entries (the Finance
    overview) is counted once, so the heading equals what its entries show."""
    keys: dict[str, int] = {}
    for item in items:
        keys.update(item.get("keys") or {item["name"]: item["count"]})
    return sum(keys.values())


# Pages that are breadcrumb parents without being hubs ({% hub_crumb %}):
# url name -> (label, permission). The More finance hub became the Finance
# overview (D89); its old name keeps working in templates.
CRUMB_PAGES = {
    "finance_overview": ("Finance overview", "finance.view"),
    "finance_more": ("Finance overview", "finance.view"),
    # 0.89.0: Board and committees and the neighbor directory open from Our
    # community (once the About the community hub); the FAQ from Help.
    "our_community": ("Our community", "community.overview"),
    "help": ("Help", "help.view"),
}
CRUMB_TARGETS = {"finance_more": "finance_overview"}

# Pages reached from a sidebar entry's page rather than from the sidebar: the
# entry is marked current on them and counts their waiting items. A page
# listed here is not shown again as its own entry further down the menu.
SUBPAGES = {
    # Meetings live on the Calendar (D49): a meeting page (/meetings/<pk>/)
    # marks Calendar current.
    "calendar": ["meetings", "base_calendar"],
    "arc_list?mine=1": ["signoffs_mine"],
    # 0.69.0 (owner 2026-12-03): Records requests has its own menu entry (the
    # board's Requests page still links it as its second tab).
    # Owners' records requests are a section of My requests (D95). D-MENUS
    # (owner 2026-12-02): My requests also lists one's ARC requests and
    # violations (filter chips), so their own lists and the neighbor
    # acknowledgements open from it and count in its bubble.
    # 0.69.0 (owner 2026-12-03): Home change requests and Violation notices
    # are menu entries of their own (My home); the rest still open from here.
    "requests?mine=1": [
        "records_requests?mine=1",
        "my_topic_requests",
    ],
    # D179: an owner question's page (/requests/<pk>/) marks the one Inbox;
    # the old board list redirects there.
    "inbox": ["requests"],
    # D124: a meeting's board agenda opens from the Board agenda.
    "board_agenda": ["agenda_item", "meeting_agenda"],
    # D-LETTERS: a letter's page and its writing pages open from Board letters,
    # and so do the Annual Board Letter's (D128), one type of board letter
    # (D-LETTER-TYPES, owner 2026-12-22).
    "board_letters": [
        "board_letter",
        "board_letter_new",
        "board_letter_edit",
        "presidents_letters",
        "presidents_letter",
        "presidents_letter_sign",
    ],
    # D-ESIGN-ART: My signature opens from My profile.
    "my_profile": ["my_signature"],
    # D134: Decisions waiting for you opens from My items, the dashboard and
    # the board agenda; My items counts the same list.
    "my_items": ["decisions"],
    # D124: the published meeting archive opens from Resolutions and
    # policies and from each meeting page (the owner menu stays at 14).
    "resolutions": ["meetings_archive", "meetings_archive_meeting", "archive_resolutions"],
    # D-SUSPEND: Suspended logins opens from People (the board) and from
    # System status (a sysadmin, who cannot open People).
    # Sign-in methods (owner 2026-12-07): the CSV is downloaded from People.
    "people": ["access_review", "suspended_logins", "people_signin_methods"],
    # D140: writing, one's own reviews and a business's page open from the list.
    "vendor_reviews": ["vendor_review_write", "vendor_review_mine"],
    "vendor_review_moderation": ["vendor_review_merge"],
    # D-VOLUNTEER: an activity, a turn, a swap and the terms open from Volunteer;
    # an activity's committee view, setup and the terms from Volunteering.
    "volunteer": [
        "volunteer_activity",
        "volunteer_turn",
        "volunteer_swap",
        "volunteer_call",
        "volunteer_terms",
    ],
    "volunteer_board": [
        "volunteer_manage",
        "volunteer_new",
        "volunteer_edit",
        "volunteer_shift_edit",
        "volunteer_terms_adopt",
    ],
    # 0.69.0 (owner 2026-12-03): one "Invitations" (Roll-out, Sign-ups and the
    # old Invitations page); the old addresses redirect there.
    "rollout": ["rollout_send", "rollout_remind", "rollout_letters", "rollout_letters_mailed"],
    "tasks": ["compliance"],
    # D-ADD-DOC: opens from Documents and from a dashboard quick action.
    "add_document": ["added_document", "added_letter", "added_arc"],
    # 0.89.0 (owner 2026-12-09): Our community is also the old About the
    # community hub; Board and committees, the neighbor directory and the
    # committee workspaces (WT-008) open from its cards.
    "our_community": ["board_and_committees", "directory", "committees"],
    # 0.78.0: a committee's setup page opens from the board's Committees.
    "committees_manage": ["committee_manage"],
    "paper_mail": [
        "paper_mail_settings",
        "print_mail_choice",
        "postgrid_bill",
        "owner_communications",
        "owner_communication",
    ],
    # D-SYSADMIN (owner 2026-12-18): System administration holds what System
    # status, Server tasks, Incidents and Error reports showed: its area pages
    # and every page they open. The incident timeline (D74), invitations
    # (0.69.0), Restore from a backup (D98) and the rest open from there.
    "sysadmin_home": [
        "sysadmin_area",
        "helper_insights",
        "signin_insights",
        "service_costs",
        "password_purge",
        "connector_admin",
        "system_status",
        "server_tasks",
        "ops_timeline",
        "system_restart",
        "invitations",
        "site_scheme",
        "incidents",
        "incident_detail",
        "error_reports",
        "error_reports_export",
        "provider_checks",
        "backup_restore",
        "backup_schedule",
        "scheduled_jobs",
        "job_time",
        "autoschedule",
        "restart_window",
        "backup_now",
        "emergency_sheet",
        "emergency_sheet_lines",
        "failed_work",
        "testers",
        "server_update_log",
    ],
    # The board reads server task history on the Sysadmin activity log
    # (WT-007; since D-SYSADMIN on Task history, which Server tasks opens for
    # the board). 0.78.0: the log is on the Association overview.
    # D-SYSADMIN: the board reads the history and its areas from here.
    "sysadmin_activity": [
        "server_tasks",
        "sysadmin_area",
        "emergency_sheet",
        "failed_work",
        "scheduled_jobs",
        "incidents",
        "incident_detail",
    ],
    # Keys and connections' own pages (a sysadmin's menu entry since 0.56.0).
    "keys_connections": ["keys_service", "keys_change", "keys_bank_connections"],
    # Board Mode's voting tools (D116): the lists and detail pages of each kind.
    "voting_manage": ["votes", "elections", "surveys", "consents"],
    # Help pages (D73): the topics, Getting started and Welcome mark Help;
    # so do the FAQ and Who can do what, Help's first tiles (owner, 2026-11-30).
    "help": [
        # D-ASSISTANT: the help assistant's page.
        "assistant",
        "welcome",
        "getting_started",
        "getting_started_step",
        "howto",
        "faq",
        "who_can_do_what",
        "role_map",
    ],
    # The chart of accounts and the general ledger (0.54.0) open from Accounting.
    "accounting": ["chart_of_accounts", "general_ledger"],
    # D-INSPECT: a plan, an inspection and the township records open from
    # Inspections & upkeep.
    "inspections": [
        "inspection_plan",
        "inspection_plan_new",
        "inspection_plan_edit",
        "inspection_detail",
        "inspection_records",
    ],
    # Fees and fines (D-FEES, owner 2026-12-17): the schedule opens from Budget
    # and money (owners) and from the Finance overview (the board).
    "owner_budget": ["fees_and_fines"],
    # Finance components without their own menu entry open from the Finance
    # overview (D89), which is current on them.
    "finance_overview": [
        # 0.54.0: next year's budget from a historic budget (from Budgets).
        "budget_prepare_historic",
        "budgets",
        "reserve_plan",
        "online_payments",
        "disbursements",
        "resales",
        # The old More finance pages of 0.40.0 (D69-D81).
        "books_close",
        "financial_statements",
        "books_accounts",
        "books_start_from_history",
        "books_coding",
        "tax_worksheet",
        "year_end_package",
        "books_basis",
        "special_assessments",
        "payment_plans",
        "reimbursements",
        # One's own claims (D95): the board's Finance overview links there.
        "reimbursements?mine=1",
        "vendor_checks",
        "interest",
        "cashflow",
        # Release 0.49.0 (D105, D106, D115).
        "audit_exports",
        "anomalies",
        "accounting_lines",
        # Historic data (D129) and the board's Finance insights (D130).
        "historic_import",
        "finance_insights",
        # D-SERVICE-COSTS: from the overview's card for the board; System
        # administration's for a sysadmin (OWN_SUBPAGES).
        "service_costs",
        # Financial controls (0.55.0).
        "bank_signers",
        "finance_duties",
        # Investments (0.54.0): from the Finance overview card.
        "investments",
        "investment_detail",
        # Go-live (D169): opening statements and possible double payments.
        "opening_statements",
        # G4 (go-live plan): opening balances.
        "ledger_opening_import",
        "double_payments",
    ],
}

# Entries shown only while an optional feature is off: Meetings is part of
# the Calendar (D49), but meetings are core, so with the Calendar switched off
# the Meetings list comes back.
SHOWN_WHILE_OFF = {"meetings": "calendar"}

# (label, url name, icon, permission or tuple of alternatives; None = everyone).
# A hub's own entry takes its visibility from its pages (permission HUB).
# The owner side ("My home") and the board side ("Association" onwards) stay
# separate sections: ending a board seat removes only the board side.
HUB = "hub"
# D145: a work section's overview. Its entry shows while the person may open
# two or more of its pages, or any page that is only on the overview.
SECTION_HUB = "section_hub"
# D179: the one Inbox opens for owner questions (request.manage) with the
# email feature off; email alone (ARC reviewers, the auditor) needs feature
# "inbox" on (FEATURE_PERMISSIONS).
INBOX_PERMISSION = ("request.manage", "inbox.view")
FEATURE_PERMISSIONS = {"inbox": ("inbox", "request.manage")}


def entry_permission(request, name: str, permission):
    """An entry's permission with its feature's fallback (FEATURE_PERMISSIONS)."""
    fallback = FEATURE_PERMISSIONS.get(name)
    if fallback and not features.enabled(fallback[0], request):
        return fallback[1]
    return permission


# url name -> (section, heading's subtitle, [(label, url name, icon,
# permission, description, in the sidebar)]). The pages not in the sidebar
# are reached only from here (and mark the overview current, SUBPAGES).
SECTION_HUBS = {
    "association_hub": (
        "Association",
        "The board's work on owners' requests, reviews, notices and homes, page by page,"
        " with what waits on you in each.",
        [
            # D179 (owner 2026-12-08): one Inbox for owners' portal questions
            # and email; records requests are its own tab with their deadline.
            (
                "Inbox",
                "inbox",
                "message",
                INBOX_PERMISSION,
                "Owners' questions from the portal and email to the association, in one list.",
                True,
            ),
            (
                "ARC review queue",
                "arc_list",
                "pencil",
                "arc.view_all",
                "Home improvement requests and the committee's decisions.",
                True,
            ),
            (
                "Violations",
                "violations",
                "flag",
                "violation.view_all",
                "Covenant and rule violations, their notices and hearings.",
                True,
            ),
            (
                "Tasks and deadlines",
                "tasks",
                "list",
                "task.manage",
                "The board's tasks and the recurring legal deadlines.",
                True,
            ),
            (
                "Homes and owners",
                "lot_list",
                "map",
                "lot.view_all",
                "Every home, its owners and contacts.",
                True,
            ),
            (
                "Invitations",
                "rollout",
                "send",
                "invite.send",
                "Invite owners one by one or in batches, and see who has signed up.",
                True,
            ),
            (
                # Owner 2026-12-02: the board-wide activity feed, an overview
                # page only (the dashboard's New since card links it too).
                "What happened",
                "board_activity",
                "activity",
                ("lot.view_all", "finance.view", "request.manage", "arc.view_all"),
                "Everything that happened across the association, newest first.",
                False,
            ),
            # 0.78.0 (owner 2026-12-05, admin menu proposal): the oversight
            # trail of what sysadmins did sits beside What happened (it left
            # the old Admin heading); same permission, board and auditor.
            (
                "Sysadmin activity log",
                "sysadmin_activity",
                "terminal",
                "audit.view_sysadmin_activity",
                "What anyone holding the sysadmin role did, and server task history.",
                False,
            ),
            # 0.109.0 (owner 2026-12-14, D-ACTIVITY, D-SENDS): the full audit
            # trail, background tasks included, and every send with the outside
            # service's reference to reconcile it; overview pages only.
            (
                "Activity log",
                "activity_log",
                "list",
                "audit.view_activity",
                "Everything the portal did, by people and by itself in the background.",
                False,
            ),
            (
                "Sends and deliveries",
                "sends",
                "send",
                "comms.view_deliveries",
                "Who was emailed or mailed, what about, when, and whether it was delivered.",
                False,
            ),
            # 0.78.0: setting committees up (new, settings, members, retire) is
            # board work; running one stays on the members' workspace.
            (
                "Committees",
                "committees_manage",
                "layers",
                "committee.manage",
                "Create committees, change their settings, appoint members and retire them.",
                True,
            ),
            (
                "People",
                "people",
                "users",
                "person.manage",
                "Board seats, offices and roles, and the access review.",
                True,
            ),
            # Records requests is the second tab of Requests (WD-007); its own
            # tile is for someone who has that list alone.
            (
                "Records requests",
                "records_requests",
                "archive",
                "records_request.manage",
                "Owners' requests to inspect the association's records.",
                True,
            ),
            # Letters, envelopes and labels for owners who get paper (D55).
            (
                "Paper mail",
                "paper_mail",
                "paper-mail",
                "mail.print",
                "Letters, envelopes and labels for owners who get paper.",
                False,
            ),
        ],
    ),
    "publish_hub": (
        "Publish & decide",
        "What the board publishes to owners and decides, with what waits on you in each.",
        [
            (
                "Board agenda",
                "board_agenda",
                "clipboard",
                "agenda.view",
                "Items awaiting the board, and sending one for board approval.",
                True,
            ),
            (
                "Votes and surveys",
                "voting_manage",
                "vote",
                "vote.manage",
                "Binding votes of the owners, board elections and informal surveys:"
                " create, run and certify them.",
                True,
            ),
            # One tile for votes and surveys: a second "Surveys" tile only filtered the same page
            # (owner 2026-12-15: "don't need both buttons"). Surveys stay their own kind there.
            (
                "Announcements",
                "announcements?manage=1",
                "megaphone",
                "announcement.publish",
                "News to owners, by email and on the portal.",
                True,
            ),
            (
                "Calendar",
                "calendar?manage=1",
                "calendar",
                "meeting.manage",
                "Meetings, community events and maintenance dates.",
                True,
            ),
            (
                "Documents",
                "documents?manage=1",
                "folder",
                "document.manage",
                "Governing documents, minutes, financials and forms.",
                True,
            ),
            (
                "Add a document",
                "add_document",
                "plus",
                "document.add",
                "Upload anything and be shown where it belongs, with the form filled in.",
                False,
            ),
            (
                "Resolutions and policies",
                "resolutions?manage=1",
                "file",
                "resolution.record",
                "Resolutions the board has passed and the policies in force.",
                True,
            ),
            # D-LETTERS: letters to people and companies outside the owner list,
            # and the Annual Board Letter to every owner (D-LETTER-TYPES).
            (
                "Board letters",
                "board_letters",
                "email",
                "letters.view",
                "Letters in the board's name, and the Annual Board Letter to every owner.",
                True,
            ),
            # Documents to sign (D121): envelopes, standing acknowledgements.
            (
                "Signatures",
                "signatures",
                "signature",
                "esign.view",
                "Documents to sign and standing acknowledgments.",
                True,
            ),
            # D140: the board checks each vendor review before it shows; the
            # manager reads the queue, never decides.
            (
                "Review moderation",
                "vendor_review_moderation",
                "eye",
                "vendor_review.queue",
                "Vendor reviews waiting to be checked before they show.",
                False,
            ),
        ],
    ),
    "property_hub": (
        "Property & vendors",
        "The common property, the vendors who look after it and their contracts.",
        [
            (
                "Work orders",
                "work_orders",
                "wrench",
                "finance.view",
                "Jobs for vendors, from request to invoice.",
                True,
            ),
            (
                "Inspections & upkeep",
                "inspections",
                "check-circle",
                "inspection.menu",
                "Inspection and upkeep plans, records with photos, and the fixes.",
                True,
            ),
            (
                "Vendors",
                "vendors",
                "truck",
                "finance.view",
                "The association's vendors and their documents.",
                True,
            ),
            (
                "Contracts",
                "contracts",
                "briefcase",
                "finance.view",
                "Vendor contracts and their terms.",
                True,
            ),
            # D-VOLUNTEER (optional feature): neighbors sharing a job.
            (
                "Volunteering",
                "volunteer_board",
                "rota",
                "volunteer.view_all",
                "Volunteer turns, shifts and helpers, the gaps and the record of work done.",
                False,
            ),
            # Insurance, vendor certificates and contract deadlines (D72).
            (
                "Renewals",
                "renewals",
                "refresh",
                "renewals.view",
                "Insurance, vendor certificates and contract deadlines.",
                False,
            ),
            # Finance options (D83, D85): optional features, off by default.
            (
                "Capital projects",
                "capital_projects",
                "layers",
                "capital_project.view",
                "Larger projects for the common property, planned and under way.",
                False,
            ),
            (
                "Insurance claims",
                "insurance_claims",
                "shield",
                "insurance.view",
                "Claims on the association's insurance.",
                False,
            ),
        ],
    ),
}


def hub_only_pages(hub: str) -> list[str]:
    """A section overview's pages that are not in the sidebar."""
    return [row[1] for row in SECTION_HUBS[hub][2] if not row[5]]


SETTINGS_SECTION = "Settings"
SERVER_SECTION = "Server"

SECTIONS = [
    (
        "",
        [
            ("Dashboard", "home", "home", None),
            ("My items", "my_items", "inbox", MY_ITEMS_PERMISSIONS),
            # Owner help (D73): how it works, getting started, Ask the board.
            ("Help", "help", "help", "help.view"),
        ],
    ),
    (
        "My home",
        [
            ("My home", "my_lot", "pin", "lot.view_own"),
            ("My account", "my_account", "wallet", "ledger.view_own"),
            # Residents (incl. view-only contacts and tenants); former owners
            # see their requests inside My history instead. Owners' records
            # requests are a section of it (SUBPAGES, 0.43.0). D-MENUS (owner
            # 2026-12-02): one entry for one's requests, ARC requests and
            # violations (filter chips on the page); Home change requests (ARC) and My
            # violations left the menu and open from it (SUBPAGES).
            ("My requests", "requests?mine=1", "message", ("lot.view_own", "request.submit")),
            # 0.69.0 (owner 2026-12-03): asking for a home change and the
            # violation notices have their own entries (they were hidden
            # inside My requests); each counts its own waiting items.
            ("Home change requests (ARC)", "arc_list?mine=1", "pencil", "arc.submit"),
            ("Violation notices", "violations?mine=1", "flag", "lot.view_own"),
            ("My history", "my_history", "clock", "history.view_own"),
            # My reimbursements (D77) left the menu in 0.43.0: claims are board
            # and committee work, reached from the Finance overview, a
            # committee's page, My account and My items (D95).
        ],
    ),
    (
        "Community",
        [
            ("Announcements", "announcements", "megaphone", "announcement.view"),
            ("Calendar", "calendar", "calendar", "calendar.view"),
            ("Meetings", "meetings", "book", "meeting.view"),
            # D-MENUS (owner 2026-12-02): one name for every role's read view.
            ("Votes and surveys", "voting", "vote", HUB),
            ("Documents", "documents", "folder", "document.view_owner"),
            ("Resolutions and policies", "resolutions", "file", "resolution.view"),
            # Budget and money (owner, 2026-11-30): once Budget and reserves and
            # Where our money stands (/community/money/ forwards here).
            ("Budget and money", "owner_budget", "pie", "budget.view_owner"),
            # Capital projects the board shares with owners (D83).
            ("Community projects", "community_projects", "grid", "capital_project.view_summary"),
            # Our community (0.81.0, owner 2026-12-06): what is going on, one page.
            ("Our community", "our_community", "heart", "community.overview"),
            # About the community (the hub) is part of Our community since
            # 0.89.0 (owner 2026-12-09); /community-info/ forwards there.
            # 0.78.0 (owner 2026-12-05): the workspaces of the committees one
            # sits on now; only for current committee members.
            ("My committees", "my_committees", "leaf", "committee.mine"),
            ("Common area bookings", "reservations", "bookmark", "reservation.view"),
            # Residents' reviews of businesses they hired (D140, optional feature).
            ("Vendor reviews", "vendor_reviews", "star", "vendor_review.view"),
            # Neighbors taking turns at a shared job (D-VOLUNTEER, optional feature).
            ("Volunteer", "volunteer", "helping-hand", "volunteer.view"),
        ],
    ),
    (
        # D145 (owner 2026-11-30): each work section starts with its overview
        # (a hub page listing every page of the section as a tile with its
        # count, like the Finance overview); the sidebar keeps only the most
        # common pages, the rare ones live on the overview (SECTION_HUBS).
        "Association",
        [
            ("Association overview", "association_hub", "building", SECTION_HUB),
            # D179 (owner 2026-12-08): one Inbox for owners' questions (the old
            # "Owner questions and problems") and the association's email; ARC
            # reviewers see the ARC email only.
            ("Inbox", "inbox", "message", INBOX_PERMISSION),
            ("ARC review queue", "arc_list", "pencil", "arc.view_all"),
            ("Violations", "violations", "flag", "violation.view_all"),
            ("Tasks and deadlines", "tasks", "list", "task.manage"),
            # Sign-ups are a tab of it for the board (WT-002).
            ("Homes and owners", "lot_list", "map", "lot.view_all"),
            # 0.69.0 (owner 2026-12-03): Roll-out, Sign-ups and Invitations are
            # one page, "Invitations" (board; a sysadmin opens it from System status).
            ("Invitations", "rollout", "send", "invite.send"),
            ("People", "people", "users", "person.manage"),
            ("Records requests", "records_requests", "archive", "records_request.manage"),
            # 0.78.0 (owner 2026-12-05): committee setup on the board's side.
            ("Committees", "committees_manage", "layers", "committee.manage"),
        ],
    ),
    (
        # D116, D145: the create-and-manage side of what owners see in
        # Community, and the board's decisions. "?manage=1" gives each entry
        # its own key where the page is shared with Homeowner Mode (the page
        # itself ignores it); a deep link with it switches to Board Mode.
        "Publish & decide",
        [
            ("Publish & decide overview", "publish_hub", "gavel", SECTION_HUB),
            # D124: items awaiting the board, Send for board approval; its
            # Decisions waiting for you page is a subpage (SUBPAGES).
            ("Board agenda", "board_agenda", "clipboard", "agenda.view"),
            # D-MENUS: the board's manage page for votes, elections and
            # surveys (kept as separate kinds inside it); the overview's
            # Surveys tile is the same list filtered to surveys.
            ("Votes and surveys", "voting_manage", "vote", "vote.manage"),
            ("Announcements", "announcements?manage=1", "megaphone", "announcement.publish"),
            # Letters and signing are what the board sends out, so they sit
            # here and in the menu (owner 2026-12-22).
            ("Board letters", "board_letters", "email", "letters.view"),
            ("Signatures", "signatures", "signature", "esign.view"),
            ("Calendar", "calendar?manage=1", "calendar", "meeting.manage"),
            ("Documents", "documents?manage=1", "folder", "document.manage"),
            # Owner 2026-12-02: passed resolutions from Board Mode too (the
            # Community entry is its twin, dropped where both are drawn).
            (
                "Resolutions and policies",
                "resolutions?manage=1",
                "file",
                "resolution.record",
            ),
        ],
    ),
    (
        "Property & vendors",
        [
            ("Property & vendors overview", "property_hub", "toolbox", SECTION_HUB),
            ("Work orders", "work_orders", "wrench", "finance.view"),
            # D-INSPECT (owner 2026-12-18): inspection and upkeep plans.
            ("Inspections & upkeep", "inspections", "check-circle", "inspection.menu"),
            ("Vendors", "vendors", "truck", "finance.view"),
            ("Contracts", "contracts", "briefcase", "finance.view"),
            # D-VOLUNTEER (optional feature): the committee's and the board's side.
            ("Volunteering", "volunteer_board", "rota", "volunteer.view_all"),
        ],
    ),
    (
        "Finance",
        [
            # The Finance overview (D89) first: every finance component as a
            # card with its status and its own waiting count; its bubble is
            # their sum (AGGREGATES). The daily pages follow; Budgets, Reserve
            # plan, Online payments, Disbursements, Resale certificates and
            # Bank feed open from the overview (SUBPAGES). It replaces the
            # More finance hub (finance_more redirects there).
            ("Finance overview", "finance_overview", "dollar", "finance.view"),
            ("Owner accounts", "ledger_home", "wallet", "finance.view"),
            ("Invoices", "invoices", "receipt", "finance.view"),
            ("Collections", "collections", "coins", "finance.view"),
            ("Accounting", "accounting", "calculator", "finance.view"),
            ("Reports", "reports", "chart", "reports.view"),
        ],
    ),
    (
        # 0.78.0 (owner 2026-12-05): the sysadmin's heading is "Server" (it was
        # "Admin"); Site settings joins it (place_settings).
        "Server",
        [
            # D-SYSADMIN (owner 2026-12-18): one dashboard in place of System
            # status, Server tasks, Incidents and Error reports (each part now
            # on an area page, core/sysadmin.py); the old addresses redirect.
            ("System administration", "sysadmin_home", "activity", "system.view_status"),
            # A sysadmin's daily jobs (0.55.0 walkthrough WT-012). system.manage_keys
            # is the sysadmin's own; the board never sees Keys.
            ("Keys and connections", "keys_connections", "key", "system.manage_keys"),
            # D181: the same page as the board's Settings > Approval rules;
            # system.run_task is a sysadmin's own, so the board's menu keeps
            # its Settings entry only.
            ("Approval rules", "server_approval_rules", "lock", "system.run_task"),
        ],
    ),
    (
        # 0.78.0 (owner 2026-12-05): "Settings" replaced the board's "Admin"
        # heading: one entry, drawn as the heading's own link (place_settings).
        # The manager and auditor read Settings > Community settings.
        SETTINGS_SECTION,
        [
            ("Settings", "settings_hub", "sliders", HUB),
        ],
    ),
]
PUBLISH_SECTION = "Publish & decide"
# D-MENUS (owner 2026-12-02): a work section's heading is itself the link to
# its overview, with a separate button to open or close the section; the
# "... overview" rows left the menu. These are the entries drawn as the
# heading (each section's first entry above).
SECTION_HEADS = frozenset({"association_hub", "publish_hub", "property_hub", "finance_overview"})


# Pages that left the menu but keep their own permission (D-MENUS: they open
# from My requests): Help's section links read it (community.help.section_link).
PAGE_PERMISSIONS = {"arc_list?mine=1": "arc.submit", "violations?mine=1": "lot.view_own"}


def entries(section: dict) -> list[dict]:
    """A drawn section's entries with its heading's overview link first (the
    tab bar, counts and help read every page the menu links to)."""
    hub = section.get("hub")
    return ([hub] if hub else []) + section["items"]


# D145: an overview's own pages that are not in the sidebar (and the pages
# reached from them) mark it current and count towards it.
# A tile that only filters a sidebar page (Surveys: Manage votes and
# surveys' list) stays that entry's, so the entry, not the overview, is current there.
# A page already reached from a sidebar entry (Records requests, the second
# tab of Requests) stays that entry's too.
for _hub in SECTION_HUBS:
    _menu_rows = [r[1] for r in SECTION_HUBS[_hub][2] if r[5]]
    _in_menu = {n.partition("?")[0] for n in _menu_rows}
    _in_menu |= {n for m in _menu_rows for n in SUBPAGES.get(m, [])}
    SUBPAGES[_hub] = [
        n
        for page in hub_only_pages(_hub)
        if page.partition("?")[0] not in _in_menu
        for n in [page, *SUBPAGES.get(page, [])]
    ]


def _section_pages(request, hub: str, groups: frozenset[str]) -> list[tuple]:
    """The rows of a section overview this person may open, features on."""
    out = []
    for row in SECTION_HUBS[hub][2]:
        name, permission = row[1], entry_permission(request, row[1], row[3])
        if not allowed(groups, permission):
            continue
        if not features.url_name_enabled(name.partition("?")[0], request):
            continue
        if name in ONLY_WHEN and not ONLY_WHEN[name]():
            continue
        # A tile that filters a page to one optional kind follows that
        # feature too (WT-004, 0.55.0 walkthrough: with surveys off, the
        # Surveys tile opened the votes list headed "Votes and elections").
        if name in QUERY_FEATURES and not features.enabled(QUERY_FEATURES[name], request):
            continue
        out.append(row)
    # A page that is a tab of another open page (Records requests under
    # Requests, WD-007) is that page's tile, never a second one.
    reached = {n for row in out for n in SUBPAGES.get(row[1], [])}
    return [row for row in out if row[1] not in reached]


def page_count(name: str, counts: dict[str, int]) -> int:
    """A page's waiting items with those of the pages reached from it."""
    return counts.get(name, 0) + sum(counts.get(s, 0) for s in SUBPAGES.get(name, []))


def section_hub_links(request, hub: str, groups=None, counts=None) -> list[dict]:
    """A section overview's tiles (D145): every page of the section this
    person may open, each with its own waiting count; the overview's menu
    bubble is their sum, like the Finance overview's (D89)."""
    if groups is None:
        groups = policy.roles_for(request.user).groups
    if counts is None:
        counts = waiting_counts(request)
    out = []
    for label, name, icon, _permission, text, in_menu in _section_pages(request, hub, groups):
        url = _url(name)
        if url:
            out.append(
                {
                    "label": label,
                    "name": name,
                    "url": url,
                    "icon": icon,
                    "text": term_text(text),
                    "count": page_count(name, counts),
                    "in_menu": in_menu,
                }
            )
    return out


def section_hub_shown(request, hub: str, groups: frozenset[str]) -> bool:
    """The overview's entry shows while the person may open two or more of
    the section's pages, or any page that is only on the overview."""
    rows = _section_pages(request, hub, groups)
    return len(rows) >= 2 or any(not row[5] for row in rows)


def _section_hub_count(hub):
    def count(request, groups, counts) -> int:
        return sum(page_count(r[1], counts) for r in _section_pages(request, hub, groups))

    return count


def _section_hub_keys(hub):
    def keys(request, groups) -> set[str]:
        rows = _section_pages(request, hub, groups)
        return {n for r in rows for n in [r[1], *SUBPAGES.get(r[1], [])]}

    return keys


for _hub in SECTION_HUBS:
    AGGREGATES[_hub] = _section_hub_count(_hub)
    AGGREGATE_KEYS[_hub] = _section_hub_keys(_hub)


# The owner's menu (WP-010, the owner's decision of 2026-11-30): for owners,
# household members and view-only contacts the personal entries are grouped
# by what people come to do. Built from the same entries (SECTIONS keeps
# every other reader's list), so a contact sees exactly what they saw before,
# in these groups. Tenants keep the plain My home and Community (WD-011);
# former owners keep My history. An entry not listed here (a new one) goes
# under Community (named "More" before D-MENUS), so nothing is ever dropped.
OWNER_GROUPS = (
    # WD-004 (0.54.0): My requests sits with the other "My ..." entries. Owner
    # 2026-11-30: My account sits under My home too (no separate "Pay and
    # account" group for owners).
    (
        "My home",
        (
            "my_lot",
            "my_account",
            "requests?mine=1",
            "arc_list?mine=1",
            "violations?mine=1",
            "my_history",
        ),
    ),
    ("Votes & meetings", ("voting", "calendar", "meetings", "announcements")),
    ("Documents", ("documents", "resolutions", "owner_budget")),
    # D-MENUS (owner 2026-12-02): "More" is named "Community".
    (
        "Community",
        (
            "our_community",
            "my_committees",
            "community_projects",
            "reservations",
            "vendor_reviews",
            "volunteer",
        ),
    ),
)
OWNER_MORE = "Community"  # the catch-all group, collapsed by default
OWNER_GROUP_TITLES = frozenset(t for t, _names in OWNER_GROUPS)

# Sections open by default; the others open when the current page is inside
# (and the browser remembers what the person last chose, static/js/app.js).
OPEN_BY_DEFAULT = {"My home", "Community"}
# Staff (D100, WT-009/WT-017): every section starts closed, showing its count
# on the heading, except the one holding the current page (and a staff
# member's only work section); the work sections come first, so the phone
# drawer fits about one screen. The browser remembers each section the person
# opens or closes (static/js/app.js, localStorage).
STAFF_GROUPS = frozenset(
    {policy.BOARD, policy.MANAGER, policy.ARC_REVIEWER, policy.AUDITOR, policy.SYSADMIN}
)
PERSONAL_SECTIONS = {"My home", "Community"}
# The work sections, shown together under one "Board" heading in the accent
# colour (D64): a page inside them is a board page (the "Board" badge and
# strip, base.html). Owners never see these sections, so their pages never
# carry the cue.
WORK_SECTIONS = (
    "Association",
    "Publish & decide",
    "Property & vendors",
    "Finance",
    SERVER_SECTION,
    SETTINGS_SECTION,
)


# Roles that make someone association staff (management company, auditor,
# sysadmin). An ARC reviewer alone is an owner volunteer on a committee, not
# staff (WT-006, D88): their cue reads "ARC".
STAFF_ONLY_GROUPS = frozenset({policy.MANAGER, policy.AUDITOR, policy.SYSADMIN})


def work_label(groups: frozenset[str]) -> str:
    """The heading over the work sections and the page badge: "Board" for a
    board member; "ARC" for an ARC reviewer who is neither on the board nor
    staff (an owner volunteer, WT-006); other staff (manager, auditor,
    sysadmin) read "Staff", since they do not act for the board."""
    if policy.BOARD in groups:
        return "Board"
    if policy.ARC_REVIEWER in groups and not groups & STAFF_ONLY_GROUPS:
        return "ARC"
    return "Staff"


def _open_by_default(title: str, count: int, staff: bool) -> bool:
    # 0.88.0 (owner 2026-12-08): every menu group starts expanded and a click
    # folds it; static/js/app.js remembers each person's choice per group.
    return True


ROLE_LABELS = {
    policy.OWNER: "Owner",
    policy.BOARD: "Board",
    policy.MANAGER: "Manager",
    policy.ARC_REVIEWER: "ARC",
    policy.AUDITOR: "Auditor",
    policy.SYSADMIN: "Sysadmin",
    # Contacts, tenants and former owners see their role too, never their
    # email in its place (WT-015, WT-040).
    policy.AUTHORIZED: "Account contact",
    policy.VIEW_ONLY: "View-only contact",
    policy.TENANT: "Tenant",
    policy.FORMER_OWNER: "Former owner",
}


def role_labels(roles) -> list[str]:
    """The menu foot's role line: "Owner · Board · Treasurer" (an office
    follows the board seat, WT-040)."""
    from community.models import Office

    labels = [ROLE_LABELS[g] for g in ROLE_LABELS if g in roles.groups]
    names = dict(Office.choices)
    labels += [names.get(o, o.replace("_", " ").capitalize()) for o in sorted(roles.offices)]
    return labels


def allowed(groups: frozenset[str], permission) -> bool:
    if permission is None:
        return True
    options = permission if isinstance(permission, tuple) else (permission,)
    return any(policy.PERMISSIONS[p] & groups for p in options)


# 0.89.0 (walkthrough P5): an entry whose own address only forwards links
# straight to the page it lands on (URL name -> (final URL name, args)).
# A fragment, when given, follows the query.
# Subpages that belong to an entry whenever that entry shows, even where
# another entry also lists them (D-SYSADMIN).
OWN_SUBPAGES = {"sysadmin_home": tuple(SUBPAGES["sysadmin_home"])}

FINAL_URLS: dict[str, tuple[str, tuple, str]] = {
    "feature_settings": ("setup_step", ("features",), ""),
    # The Setup guide is the front of Settings (WT-004).
    "setup_home": ("settings_hub", (), "#setup"),
}


def _url(name: str) -> str | None:
    url_name, _, query = name.partition("?")
    if url_name == "sysadmin_area":
        # D-SYSADMIN: every area page (/ops/area/<slug>/) marks its entry.
        return reverse("sysadmin_area", args=["health"]).removesuffix("health/")
    try:
        if url_name in FINAL_URLS:
            final, args, fragment = FINAL_URLS[url_name]
            return reverse(final, args=args) + (f"?{query}" if query else "") + fragment
        return reverse(url_name) + (f"?{query}" if query else "")
    except NoReverseMatch:
        return None


def shortcuts(request, names: list[str], groups: frozenset[str]) -> list[dict]:
    """Links to these pages (URL names) with their menu label and icon, for
    the ones this person may open and whose feature is on (the dashboard's
    role shortcuts, WT-016)."""
    known = {
        name: (label, icon, perm) for _t, items in SECTIONS for label, name, icon, perm in items
    }
    for hub in HUBS.values():
        known.update({name: (label, icon, perm) for label, name, icon, perm, _d in hub})
    # Pages only on a section overview (the Sysadmin activity log, 0.78.0).
    for _section, _text, rows in SECTION_HUBS.values():
        for label, name, icon, perm, _d, _in_menu in rows:
            known.setdefault(name, (label, icon, perm))
    out = []
    for name in names:
        label, icon, permission = known[name]
        if permission in (HUB, SECTION_HUB) or not allowed(
            groups, entry_permission(request, name, permission)
        ):
            continue
        if not features.url_name_enabled(name.partition("?")[0], request):
            continue
        url = _url(name)
        if url:
            out.append({"label": label, "url": url, "icon": icon})
    return out


def waiting_counts(request) -> dict[str, int]:
    """My items per sidebar key, once per request (core.my_items)."""
    from core.my_items import nav_counts

    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {}
    try:
        return nav_counts(user, request)
    except Exception:  # a count must never break the page
        return {}


def tile_count(name: str, counts: dict[str, int]) -> int:
    """A hub tile's own waiting items: its page and the pages reached from it
    (D89), the same counts that make up the hub's menu bubble."""
    return counts.get(name, 0) + sum(counts.get(s, 0) for s in TILE_SUBPAGES.get(name, []))


def hub_links(
    request, hub: str, groups: frozenset[str] | None = None, counts: dict | None = None
) -> list[dict]:
    """The pages of a hub this person may open, with their features on, each
    with its own waiting count (D89). A page whose URL does not exist (yet) is
    skipped."""
    if groups is None:
        groups = policy.roles_for(request.user).groups
    if counts is None:
        counts = waiting_counts(request)
    out = []
    for label, name, icon, permission, description in HUBS[hub]:
        if not allowed(groups, permission):
            continue
        if name in TILE_GROUPS and not groups & TILE_GROUPS[name]:
            continue
        if not features.url_name_enabled(name.partition("?")[0], request):
            continue
        if name in ONLY_WHEN and not ONLY_WHEN[name]():
            continue
        url = _url(name)
        if url:
            out.append(
                {
                    "label": label,
                    "name": name,
                    "url": url,
                    "icon": icon,
                    "text": term_text(description),
                    "count": tile_count(name, counts),
                }
            )
    return out


def _matches(url: str, path: str, here_mine: bool) -> bool:
    base, _, query = url.partition("?")
    if base == "/":
        return path == "/"
    return path.startswith(base) and (("mine=1" in query) == here_mine)


def _item(request, groups, label, name, icon, permission, counts) -> tuple[dict, list] | None:
    """One sidebar entry and the pages it stands for, or None if hidden."""
    if permission == HUB:
        children = hub_links(request, name, groups, counts)
        if not children:
            return None
        if len(children) > 1:
            # Pages reached from the hub's pages (Committees from Board and
            # committees) mark it current too.
            children += [{"name": n, "url": u} for n in SUBPAGES.get(name, []) if (u := _url(n))]
    elif permission == SECTION_HUB:
        if not section_hub_shown(request, name, groups):
            return None
        children = [{"name": n, "url": u} for n in SUBPAGES.get(name, []) if (u := _url(n))]
    else:
        if not allowed(groups, entry_permission(request, name, permission)):
            return None
        children = [{"name": n, "url": u} for n in SUBPAGES.get(name, []) if (u := _url(n))]
    if not features.url_name_enabled(name.partition("?")[0], request):
        return None
    if name in SHOWN_WHILE_OFF and features.enabled(SHOWN_WHILE_OFF[name], request):
        return None
    url = _url(name)
    if url is None:
        return None
    if permission == HUB and len(children) == 1:
        # One page behind the hub: go straight there (a tenant's Voting is
        # Surveys; a sysadmin's Settings is Branding).
        if name in HUB_KEEPS_LABEL:
            url = f"{url}?{HUB_KEEPS_LABEL[name]}={children[0]['name']}"
            # ...except where the one page is named differently, so the menu
            # says what the page's heading says (HUB_SINGLE_LABELS).
            label = HUB_SINGLE_LABELS.get((name, children[0]["name"]), label)
        else:
            url = children[0]["url"]
            label, icon = children[0]["label"], children[0]["icon"]
    if permission == HUB:
        # The hub's own items plus each tile's count: the bubble is the sum
        # of the numbers on the hub page (D89).
        count = counts.get(name, 0) + sum(c.get("count", 0) for c in children if "label" in c)
    else:
        count = counts.get(name, 0) + sum(counts.get(c["name"], 0) for c in children)
    # What this entry adds to its section's total; an overview's bubble also
    # counts cards that have their own entry, so only its subpages add here.
    section_count = count
    # WD-014 (0.54.0): the My items keys this entry stands for, with their
    # counts. A section's heading counts each key once over its entries
    # (section_total), so it never reads less than an entry's own bubble.
    keys = {name: counts.get(name, 0)}
    for c in children:
        keys[c["name"]] = counts.get(c["name"], 0)
        for sub in TILE_SUBPAGES.get(c["name"], []):
            keys[sub] = counts.get(sub, 0)
    if name in AGGREGATES:
        count = AGGREGATES[name](request, groups, counts)
        keys.update({k: counts.get(k, 0) for k in AGGREGATE_KEYS[name](request, groups)})
    item = {
        "label": label,
        "url": url,
        "icon": icon,
        "current": False,
        "count": count,
        "section_count": section_count,
        "keys": keys,
        "name": name,
    }
    return item, children


# --- Homeowner Mode and Board Mode (D116) ------------------------------------------------
# Presentation only: the mode picks which menu, dashboard part and tabs are
# drawn. It never grants or removes a permission; every page and action is
# still checked by core.policy, whatever the mode.
HOME_MODE, BOARD_MODE = "home", "board"
MODE_SESSION_KEY = "ui_mode"
DISMISSED_SESSION_KEY = "ui_cross_dismissed"
PERSONAL_TITLES = ("", "My home", "Community")
# The same page in the other mode: where a switch lands when the current page
# belongs to one side (url name -> {new mode: url name}).
EQUIVALENT_PAGES = {
    "voting": {BOARD_MODE: "voting_manage"},
    "voting_manage": {HOME_MODE: "voting"},
}


COMMITTEE = "Committee"


def mode_name(groups: frozenset[str]) -> str:
    """The name of the work mode (D116): "Board" for a board member,
    "Committee" for an ARC reviewer who is neither on the board nor staff (an
    owner volunteer: work_label "ARC"; b067, WD-HOME-017), "Staff" otherwise."""
    if policy.BOARD in groups:
        return "Board"
    if work_label(groups) == "ARC":
        return COMMITTEE
    return "Staff"


def has_modes(groups: frozenset[str]) -> bool:
    """People with a board or staff role (board, manager, ARC reviewer,
    auditor, sysadmin) are drawn in a mode; owners and committee members never."""
    return bool(groups & STAFF_GROUPS)


def has_toggle(groups: frozenset[str]) -> bool:
    """Only board and staff who also have a homeowner side (an ownership, a
    contact's or a tenancy) can switch (WP-008, WD-010); staff with no home
    are always in Board (or Staff) Mode, so the switch would lead nowhere."""
    return has_modes(groups) and bool(groups & policy.RESIDENTS)


def _raw_sides() -> tuple[frozenset[str], frozenset[str]]:
    """(board-side page keys, home-side page keys) before removing the keys on
    both. Keys are menu names, with their query ("arc_list?mine=1")."""
    board: set[str] = set()
    home: set[str] = set()
    for title, items in SECTIONS:
        target = board if title in WORK_SECTIONS else home if title in PERSONAL_TITLES else None
        if target is None or not title:
            continue  # the untitled lead (Dashboard, My items, Help) is neutral
        for _label, name, _icon, permission in items:
            if permission == HUB:
                continue  # hubs: their children redirect to Votes and surveys
            target.add(name)
            target.update(SUBPAGES.get(name, []))
    home.update({"voting"})
    return frozenset(board), frozenset(home)


def _side_tables() -> tuple[frozenset[str], frozenset[str]]:
    """(board-side page keys, home-side page keys); a key on both sides is
    neutral."""
    board, home = _raw_sides()
    both = board & home
    return board - both, home - both


def _page_key(name: str, get) -> str:
    """The side-table key of a page: its url name, with the menu's query
    ("arc_list?mine=1", "documents?manage=1") when it has one."""
    if get("manage") == "1":
        return f"{name}?manage=1"
    if get("mine") == "1":
        return f"{name}?mine=1"
    return name


def side_of(name: str, get, path: str, own: bool | None) -> str | None:
    """The one rule for a page's side (D116, WD-002), shared by page_side (the
    page being drawn) and switch_target (where a switch lands), so the two
    can never disagree. ``get`` reads a query parameter; ``own`` is whether
    the page is the viewer's own matter (core.conflicts.page_context), None
    when the view did not say."""
    if not name:
        return None
    if name == "my_items":
        # My items for one side (b067: a dashboard zone's "See all N") is drawn
        # in that side's mode; without ?side= it is shared.
        asked = get("side")
        return asked if asked in (BOARD_MODE, HOME_MODE) else None
    board, home = _side_tables()
    key = _page_key(name, get)
    if key in board:
        return BOARD_MODE
    if key in home and name not in BOARD_ONLY_PAGES:
        return HOME_MODE
    # A page hanging under one side's entries (a detail page: /finance/
    # invoices/6/ under Invoices). Under a board entry only: Board Mode
    # (WD-002), unless it is the viewer's own matter. Under entries of both
    # sides (an ARC request under Architectural review and Home change requests (ARC)):
    # the viewer's own matter is the homeowner's page, someone else's matter
    # is opened acting for the association. Without the view's word the
    # remembered mode applies.
    if name in VIEW_PAGES:
        # The meeting workspace (decision 3, 0.69.0): a step asked for is the
        # board's workspace, ?view=owner what owners see; the plain address
        # keeps the remembered mode. Presentation only (D116).
        if get("view") == "owner":
            return HOME_MODE
        if get("step"):
            return BOARD_MODE
        return None
    if name in NEUTRAL_PAGES:
        return None  # keeps the remembered mode (WD-BOARD-022)
    under = BOARD_MODE if name in BOARD_ONLY_PAGES else _hangs_under(path)
    if own is True and under:
        return HOME_MODE
    if under == BOARD_MODE or (under == "both" and own is False):
        return BOARD_MODE
    return None


def page_side(request) -> str | None:
    """Which side the current page belongs to: "board", "home" or None for a
    page both modes share (a detail page, My items, the dashboard)."""
    match = getattr(request, "resolver_match", None)
    name = getattr(match, "url_name", "") or ""
    own = getattr(getattr(request, "user", None), "_page_own_matter", None)
    return side_of(name, request.GET.get, request.path, own)


# Detail pages under these list pages stay neutral: a vote, an election or a
# survey is cast and read in Homeowner Mode and managed in Board Mode (D116).
NEUTRAL_PREFIXES = ("votes", "elections", "surveys")
# A meeting's page and its packet are read by owners and run by the board:
# they keep the mode the person arrived in, so a board member coming from the
# board's pages stays in Board Mode (WD-BOARD-022, 0.67.0).
NEUTRAL_PAGES = frozenset({"meeting_detail", "meeting_packet"})
# Pages drawn for either side by a query parameter: ?step= for the board's
# workspace, ?view=owner for the owners' page (side_of; switch_target lands
# on the same page drawn for the other side).
VIEW_PAGES = frozenset({"meeting_detail"})
# Board pages reached from My items and the dashboard rather than the menu.
BOARD_ONLY_PAGES = frozenset(
    {
        "approvals",
        "decisions",
        "vendor_review_vendor_edit",
        "add_document",
        "added_document",
        "added_letter",
        "added_arc",
        # Marks the Calendar entry current, which owners have too (SUBPAGES).
        "base_calendar",
    }
)


@functools.lru_cache(maxsize=1)
def _side_prefixes() -> tuple[tuple[str, str], ...]:
    """(path prefix, side) of every menu page with a side, longest first; a
    prefix of pages of both sides is "both"."""
    board, home = _raw_sides()
    sides: dict[str, set[str]] = {}
    for keys, side in ((board, BOARD_MODE), (home, HOME_MODE)):
        for key in keys:
            name = key.partition("?")[0]
            if name in NEUTRAL_PREFIXES:
                continue
            try:
                base = reverse(name)
            except NoReverseMatch:  # a page that needs arguments has no prefix
                base = "/"
            if base != "/":
                sides.setdefault(base, set()).add(side)
    rows = [(base, next(iter(s)) if len(s) == 1 else "both") for base, s in sides.items()]
    return tuple(sorted(rows, key=lambda r: -len(r[0])))


def _hangs_under(path: str) -> str | None:
    """ "board", "home" or "both": the side of the longest menu page address
    the path starts with; None when it hangs under none."""
    for base, side in _side_prefixes():
        if path.startswith(base):
            return side
    return None


def _stored_mode(request) -> str:
    try:
        value = request.session.get(MODE_SESSION_KEY, "")
    except Exception:  # no session (a test request): fall back to the default
        value = ""
    return value if value in (HOME_MODE, BOARD_MODE) else ""


def store_mode(request, mode: str) -> None:
    try:
        request.session[MODE_SESSION_KEY] = mode
    except Exception:  # a mode is a convenience; never fail a page for it
        return


# Counts the person's own flips of the switch in this session (catch-up #270): Acorn's
# carried conversation is drawn in the mode it was asked in, so a flip drops it. A page's
# own side changing the drawn mode is not a flip (that would drop it on every page move).
MODE_FLIPS_SESSION_KEY = "ui_mode_flips"


def note_mode_flip(request, mode: str, drawn: str = "") -> None:
    """The person chose ``mode`` on the switch: count it when it differs from the mode
    the page was drawn in (``drawn``, sent by the switch; catch-up #325: choosing the side
    already showing, an unstored default too, keeps the conversation). Presentation only
    (D116)."""
    try:
        if drawn in (HOME_MODE, BOARD_MODE):
            if drawn != mode:
                session = request.session
                session[MODE_FLIPS_SESSION_KEY] = (
                    int(session.get(MODE_FLIPS_SESSION_KEY, 0) or 0) + 1
                )
            return
        # Either the mode drawn or the one remembered differs (review SIR-007: a committee
        # member's dashboard is drawn in Homeowner Mode without being remembered).
        if current_mode(request) == mode and _stored_mode(request) == mode:
            return
        session = request.session
        session[MODE_FLIPS_SESSION_KEY] = int(session.get(MODE_FLIPS_SESSION_KEY, 0) or 0) + 1
    except Exception:  # never fail the switch for it
        return


def mode_flips(request) -> int:
    try:
        return int(request.session.get(MODE_FLIPS_SESSION_KEY, 0) or 0)
    except Exception:
        return 0


def current_mode(request, groups: frozenset[str] | None = None) -> str:
    """The mode this request is drawn in, once per request: "" when the person
    has no toggle. A page that belongs to one side switches to it (deep links),
    otherwise the remembered mode, otherwise Board Mode for staff."""
    cached = getattr(request, "_ui_mode", None)
    if cached is not None:
        return cached
    user = getattr(request, "user", None)
    mode = ""
    if user is not None and user.is_authenticated:
        groups = groups if groups is not None else policy.roles_for(user).groups
        if has_modes(groups) and not has_toggle(groups):
            # No homeowner side (WP-008): always Board (or Staff) Mode.
            mode = BOARD_MODE
            request._ui_mode_chosen = True
        elif has_toggle(groups):
            side = page_side(request) if request.method in ("GET", "HEAD") else None
            stored = _stored_mode(request)
            mode = side or stored or BOARD_MODE
            # Chosen by where the person goes (or the switch); a default is not
            # stored (the dashboard may open on the side that has work, 0.69.0).
            request._ui_mode_chosen = bool(side or stored)
            if side and side != stored:
                store_mode(request, side)
    request._ui_mode = mode
    return mode


def cross_side_notice_dismissed(request, side: str) -> bool:
    try:
        return side in (request.session.get(DISMISSED_SESSION_KEY) or [])
    except Exception:
        return False


def dismiss_cross_side_notice(request, side: str) -> None:
    try:
        seen = list(request.session.get(DISMISSED_SESSION_KEY) or [])
        if side not in seen:
            request.session[DISMISSED_SESSION_KEY] = [*seen, side]
    except Exception:  # a convenience; never fail for it
        return


def _cross_side(request, mode: str, label: str) -> dict:
    """What waits on the other side (D116): counts from My items, an urgent
    flag (overdue or due within two days) and the notice's words."""
    from core.my_items import side_stats

    try:
        stats = side_stats(request)
    except Exception:  # a count must never break the page
        stats = {HOME_MODE: {"n": 0, "urgent": 0, "overdue": 0, "soon": 0}}
        stats[BOARD_MODE] = dict(stats[HOME_MODE])
    other = HOME_MODE if mode == BOARD_MODE else BOARD_MODE
    row = stats[other]
    out = {"side": other, "count": row["n"], "urgent": row["urgent"], "stats": stats}
    out["notice"] = None
    # The dashboard has no notice (0.69.0): its own count and the switch say it.
    match = getattr(request, "resolver_match", None)
    if row["n"] and row["urgent"] and getattr(match, "url_name", "") != "home":
        if cross_side_notice_dismissed(request, other):
            return out
        parts = []
        if row["overdue"]:
            parts.append(f"{row['overdue']} overdue")
        if row["soon"]:
            parts.append(f"{row['soon']} due soon")
        # "Need you": the items of My items on that side (WD-003), the same
        # number as that side's segment, the phone chip and its dashboard zone.
        where = f"{label.lower()} item" if other == BOARD_MODE else "item at home"
        if row["n"] != 1:
            where = where.replace("item", "items")
        verb = "needs" if row["n"] == 1 else "need"
        home_words = "My home" if label == COMMITTEE else "Owner"  # as the pill says it
        out["notice"] = {
            "text": f"{row['n']} {where} {verb} you ({', '.join(parts)})",
            "switch": f"Switch to {f'{label} Mode' if other == BOARD_MODE else home_words}",
            "mode": other,
        }
    return out


def switch_target(request, mode: str, next_url: str, drawn_side: str = "") -> str:
    """Where a switch to ``mode`` lands: the page itself when it would be drawn
    in ``mode`` (or both modes share it), else the equivalent page on the new
    side, else that side's dashboard (owner 2026-12-01: the switch "won't
    toggle back" when it lands on a page that pulls it back to its own side).

    The side comes from side_of, page_side's own rule. Whether a detail page
    is the viewer's own matter is known only to its view, so the switch form
    sends the side the page was drawn with (``drawn_side``, page_side's answer
    when it was drawn); it is used only when side_of allows it, and without it
    a page whose side depends on that is left for the dashboard."""
    from urllib.parse import parse_qs

    from django.urls import Resolver404, resolve
    from django.utils.http import url_has_allowed_host_and_scheme

    home_url = reverse("home")
    if not next_url or not url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return home_url
    path, _, query = next_url.partition("?")
    try:
        match = resolve(path)
    except Resolver404:
        return home_url
    name = match.url_name or ""
    params = parse_qs(query)

    def get(key):
        values = params.get(key)
        return values[-1] if values else None

    possible = {side_of(name, get, path, own) for own in (True, False, None)}
    drawn = {BOARD_MODE: BOARD_MODE, HOME_MODE: HOME_MODE, "neutral": None}.get(drawn_side, "")
    if drawn != "" and drawn in possible:
        side = drawn
    elif len(possible) == 1:
        side = possible.pop()
    else:
        side = "unknown"  # decided by the view; leave unless it cannot pull back
        if possible <= {mode, None}:
            side = None
    if side is None or side == mode:
        return next_url
    if name == "my_items":
        return f"{reverse('my_items')}?side={mode}"  # the other side's list (b067)
    if name in VIEW_PAGES:
        # The same meeting, drawn for the other side (decision 3).
        return f"{path}?view=owner" if mode == HOME_MODE else path
    equivalent = EQUIVALENT_PAGES.get(name, {}).get(mode)
    if equivalent:
        return reverse(equivalent)
    return home_url


def _build_side(request, groups, counts, side: str, staff: bool):
    """The menu sections of one side ("home": the personal sections, "board":
    the work sections) and the entry that marks the current page."""
    path = request.path
    here_mine = request.GET.get("mine") == "1"
    seen: set[str] = set()
    sections = []
    best = ("", None, None)
    drawn = [
        (title, items)
        for title, items in SECTIONS
        if not (side == HOME_MODE and title in WORK_SECTIONS)
        and not (side == BOARD_MODE and title not in WORK_SECTIONS and title != "")
    ]
    # Pages that are entries of their own further down this menu (Server tasks
    # and Incidents for a sysadmin on the board, below the Association
    # overview that holds the Sysadmin activity log, 0.78.0): never claimed
    # as another entry's subpage, so they keep their own entry.
    own = {
        name
        for _title, items in drawn
        for _label, name, _icon, permission in items
        if permission not in (HUB, SECTION_HUB)
        and allowed(groups, entry_permission(request, name, permission))
        and features.url_name_enabled(name.partition("?")[0], request)
        and not (name in SHOWN_WHILE_OFF and features.enabled(SHOWN_WHILE_OFF[name], request))
    }
    # D-SYSADMIN: the area pages are System administration's whenever that
    # entry shows (a sysadmin on the board); otherwise the Association
    # overview, which holds the Sysadmin activity log, claims them.
    claimed = {sub: entry for entry in own for sub in OWN_SUBPAGES.get(entry, ())}
    for title, items in drawn:
        visible = []
        for label, name, icon, permission in items:
            if name in seen:
                continue
            found = _item(request, groups, label, name, icon, permission, counts)
            if found is None:
                continue
            seen.add(name)
            item, children = found

            # A subpage that already has its own entry (Server tasks above
            # Sysadmin activity for a sysadmin on the board) is counted once.
            def elsewhere(c, name=name):
                if claimed.get(c["name"], name) != name:
                    return True
                return (c["name"] in seen or c["name"] in own) and c["name"] != name

            for c in children:
                if elsewhere(c) and "label" not in c:
                    item["count"] -= counts.get(c["name"], 0)
                    item["section_count"] -= counts.get(c["name"], 0)
                    item["keys"].pop(c["name"], None)
            children = [c for c in children if not elsewhere(c) or "label" in c]
            seen.update(c["name"] for c in children)
            for candidate in [item["url"]] + [c["url"] for c in children]:
                base = candidate.partition("?")[0]
                if _matches(candidate, path, here_mine) and len(base) > len(best[0]):
                    best = (base, item, len(sections))
            visible.append(item)
        if visible:
            count = section_total(visible)
            # D-MENUS: the overview is the heading's link, not a row.
            hub = next((i for i in visible if i["name"] in SECTION_HEADS), None)
            if hub is not None and title in WORK_SECTIONS:
                visible = [i for i in visible if i is not hub]
            else:
                hub = None
            shown_title = title
            if title == "My home" and not groups & policy.RESIDENTS:
                shown_title = "My history"
            sections.append(
                {
                    "title": shown_title,
                    "key": _group_key(shown_title),
                    "items": visible,
                    "hub": hub,
                    "open": _open_by_default(shown_title, count, staff),
                    # WD-006: on desktop a staff section with this person's
                    # own waiting items starts open (static/js/app.js); the
                    # phone drawer keeps it closed (D100).
                    "open_wide": staff and count > 0,
                    "count": count,
                    "work": title in WORK_SECTIONS,
                }
            )
    place_settings(sections, groups)
    return sections, best


def place_settings(sections: list[dict], groups: frozenset[str]) -> None:
    """The Settings section (0.78.0, owner 2026-12-05: no more "Admin >
    Settings > Settings"). The board's Settings hub is the section heading's
    own link, with no rows under it. Someone whose Settings is one page (the
    manager and auditor: Community settings) reads Settings > Community
    settings. Someone whose hub holds only site pieces (a sysadmin: Site
    settings) finds it as the last entry under Server."""
    from core import nav_labels

    section = next((s for s in sections if s["title"] == SETTINGS_SECTION), None)
    if section is None or not section["items"]:
        return
    item = section["items"][0]
    if item["url"] == _url("settings_hub") and (
        nav_labels.settings_label(groups) == nav_labels.SETTINGS
    ):
        section["hub"] = item
        section["items"] = []
        section["plain_head"] = True  # the heading is the page, not an overview
        return
    if nav_labels.settings_label(groups) == nav_labels.SETTINGS:
        return  # Settings > Community settings
    server = next((s for s in sections if s["title"] == SERVER_SECTION), None)
    if server is None:
        section["title"] = item["label"]
        section["key"] = _group_key(item["label"])
        return
    server["items"].append(item)
    server["count"] = section_total(server["items"])
    server["open_wide"] = server["open_wide"] or section["open_wide"]
    sections.remove(section)


def build(request) -> dict:
    user = request.user
    roles = policy.roles_for(user)
    from core.my_items import nav_counts

    try:
        counts = nav_counts(user, request) if user.is_authenticated else {}
    except Exception:  # a count must never break the page
        counts = {}
    # The page's "Waiting for you" strip reads the same counts (core.waiting_strip).
    request._nav_counts = counts
    staff = bool(roles.groups & STAFF_GROUPS)
    mode = current_mode(request, roles.groups)
    toggle = has_toggle(roles.groups)
    label = mode_name(roles.groups)
    mode_info = None
    if toggle:
        # Homeowner Mode draws what an owner sees; Board Mode the work sections
        # (D116).
        side = BOARD_MODE if mode == BOARD_MODE else HOME_MODE
        side_staff = side == BOARD_MODE
        sections, best = _build_side(request, roles.groups, counts, side, side_staff)
        cross = _cross_side(request, mode, label)
        stats = cross["stats"]
        mode_info = {
            "toggle": True,
            "current": mode,
            "board_label": label,
            # The words on the switch (b067, WD-HOME-017/WP-HOME-014): "Board"
            # or "Staff" / "Owner" (owner 2026-11-30); an ARC committee member
            # reads "Committee work" / "My home", each count beside its words.
            "board_words": f"{label} work" if label == COMMITTEE else label,
            "home_words": "My home" if label == COMMITTEE else "Owner",
            # One definition of "waiting" (WD-003, WP-001): the items in My
            # items that need this person, split by side (my_items.side_stats).
            # The two segments add up to My items' count; the dashboard's
            # zones, the phone chip and the notice show the same figures.
            "home_count": stats[HOME_MODE]["n"],
            "board_count": stats[BOARD_MODE]["n"],
            "next": request.get_full_path(),
            # The side this page is drawn with (page_side), sent with the
            # switch so switch_target knows a view-decided side (own matters).
            "page_side": page_side(request) or "neutral",
            # The other side's waiting items (D116): the chip's count, the
            # urgent badge and the notice under the page header.
            "other_count": cross["count"],
            "other_urgent": bool(cross["urgent"]),
            "other_side": cross["side"],
            "other_label": label if cross["side"] == BOARD_MODE else "Homeowner",
            "notice": cross["notice"],
        }
    elif mode:
        # Board or staff with no homeowner side (WP-008, WD-010): always in
        # Board (or Staff) Mode, no switch; their menu keeps the Community
        # pages they read, without repeating the Board tools entries.
        sections, best = _build_side(request, roles.groups, counts, "", staff)
        _drop_board_tool_twins(sections)
        if best[1] is not None and not any(best[1] in entries(s) for s in sections):
            best = ("", None, None)
    else:
        sections, best = _build_side(request, roles.groups, counts, "", staff)
    if not toggle:
        side_staff = staff
    work = [s for s in sections if s["work"]]
    if staff and len(work) == 1:
        # One work section (a sysadmin's Server): nothing to choose between.
        work[0]["open"] = True
    _fold_single_history(sections)
    _fold_single_home(sections, roles.groups)
    _owner_groups(sections, roles.groups, side_staff)
    board_page = False
    if best[1]:
        best[1]["current"] = True
        here = next(s for s in sections if best[1] in entries(s))
        here["open"] = True
        here["current"] = True
        board_page = here["work"]
    personal = [s for s in sections if not s["work"]]
    # 0.84.0 (owner 2026-12-07, D100): a board member's menu reads the work
    # sections, Community (and My home), then Settings, then Server, just above
    # My profile. Every other role keeps its order. Still work sections: page
    # badge, counts and open rules.
    tail = []
    if policy.BOARD in roles.groups:
        tail = [s for s in work if s["title"] in (SETTINGS_SECTION, SERVER_SECTION)]
        tail.sort(key=lambda s: s["title"] == SERVER_SECTION)
        work = [s for s in work if s not in tail]
        sections = [s for s in sections if s not in tail] + tail
    return {
        "sections": sections,
        # The menu as drawn: the untitled lead section (Dashboard, My items),
        # then for staff the work sections under one heading in the accent
        # colour (D64) before their own home (D100, WT-009); for everyone
        # else the personal sections first. With the toggle (D116) each mode
        # draws only its own side.
        "personal_sections": personal,
        "lead_sections": [s for s in personal if not s["title"]],
        "own_sections": [s for s in personal if s["title"]],
        "work_first": staff and bool(work),
        "work_sections": work,
        "tail_sections": tail,
        "work_label": work_label(roles.groups),
        # Each waiting item once, though an overview repeats other entries (WD-014).
        "work_count": section_total([i for s in work + tail for i in entries(s)]),
        # The page is one of the work sections' pages: base.html shows the
        # "Board" (or "Staff") badge and the accent strip (D64).
        "board_page": board_page,
        "tabbar": tabbar(sections, roles.groups, mode, request),
        "roles": role_labels(roles),
        "person_id": roles.person_id,
        "mode": mode,
        # "Board" or "Staff": the title prefix and the zone band (D116).
        "mode_label": label if mode else "",
        "mode_info": mode_info,
    }


def _drop_board_tool_twins(sections: list[dict]) -> None:
    """Leave out a Community entry whose Board tools entry is in the same menu
    (Announcements and Announcements?manage=1 are one page; Voting is drawn
    as Manage voting), so a menu drawing both sides lists each page once."""
    names = {i["name"] for s in sections if s["title"] == PUBLISH_SECTION for i in s["items"]}
    twins = {n.partition("?")[0] for n in names if n.endswith("?manage=1")}
    if "voting_manage" in names:
        twins.add("voting")
    for s in sections:
        if s["title"] != "Community":
            continue
        dropped = [i for i in s["items"] if i["name"] in twins]
        s["items"] = [i for i in s["items"] if i["name"] not in twins]
        if dropped:
            s["count"] = section_total(s["items"])
    sections[:] = [s for s in sections if s["items"] or s.get("hub")]


def _fold_single_history(sections: list[dict]) -> None:
    """A former owner's "My history" section holds one entry: it joins the
    untitled lead section instead of a collapsed one-entry group (WT-027)."""
    lead = next((s for s in sections if not s["title"]), None)
    for s in list(sections):
        if s["title"] == "My history" and len(s["items"]) == 1 and lead is not None:
            lead["items"] += s["items"]
            lead["count"] += s["count"]
            sections.remove(s)


def _owner_groups(sections: list[dict], groups: frozenset[str], staff: bool) -> None:
    """Owners, authorized and view-only contacts: My home and Community become
    the groups of ``OWNER_GROUPS`` (WP-010, owner 2026-11-30). The same entry
    dicts move (counts, the current page and every link unchanged)."""
    if not groups & policy.ACCOUNT_VIEWERS:
        return
    old = [s for s in sections if s["title"] in PERSONAL_SECTIONS]
    if not old:
        return
    at = sections.index(old[0])
    items = [i for s in old for i in s["items"]]
    by_name = {i["name"]: i for i in items}
    placed: set[str] = set()
    new = []
    for title, names in OWNER_GROUPS:
        chosen = [by_name[n] for n in names if n in by_name]
        if title == OWNER_MORE:
            chosen += [i for i in items if i["name"] not in placed and i not in chosen]
        placed.update(i["name"] for i in chosen)
        if not chosen:
            continue
        count = section_total(chosen)
        new.append(
            {
                "title": title,
                "key": _group_key(title),
                "items": chosen,
                # The catch-all group starts closed (it shares its name with
                # the tenant's open Community section since D-MENUS).
                "open": _open_by_default(title, count, staff),
                "open_wide": staff and count > 0,
                "count": count,
                "work": False,
            }
        )
    sections[:] = [s for s in sections if not any(s is o for o in old)]
    sections[at:at] = new


def _fold_single_home(sections: list[dict], groups: frozenset[str]) -> None:
    """A tenant's "My home" section holds one entry (My requests): it joins
    the lead section before Help, so the menu reads Dashboard, My requests,
    Help, then Community (WD-011). Owners and contacts keep their sections."""
    if policy.TENANT not in groups or groups & policy.ACCOUNT_VIEWERS:
        return
    lead = next((s for s in sections if not s["title"]), None)
    for s in list(sections):
        if s["title"] == "My home" and len(s["items"]) == 1 and lead is not None:
            at = next(
                (n for n, i in enumerate(lead["items"]) if i["name"] == "help"),
                len(lead["items"]),
            )
            lead["items"][at:at] = s["items"]
            lead["count"] += s["count"]
            if s.get("current"):
                lead["current"] = True
            sections.remove(s)


# Phone tab bar (WT-041, D48): the pages people open most, at the bottom of a
# phone screen, plus Menu (the drawer). Built from the menu entries this person
# already sees, so it never shows a page the menu hides. Staff get their work
# queue; owners and contacts get their account and Votes (and surveys).
TABBAR_STAFF_GROUPS = frozenset({policy.BOARD, policy.MANAGER, policy.ARC_REVIEWER})
# Per role (WT-028): staff get their queue and their inbox (the Inbox, D179,
# or Architectural review for an ARC reviewer; Search is in the top bar on
# every page); an auditor, who never votes and has no queue, gets Reports.
TABBAR_STAFF = ("home", "my_items", "inbox", "arc_list")
TABBAR_AUDITOR = ("home", "reports", "accounting")
TABBAR_OWNER = ("home", "my_account", "voting")
TABBAR_FALLBACK = ("my_items", "search")


# D145 (owner 2026-11-30): the phone bar by role. Owners and authorized
# contacts: Dashboard, Pay (My account's Make a payment), Voting; view-only
# contacts My account in place of Pay; board members and officers in Board
# Mode: Dashboard, My items, Finance; ARC reviewers: Dashboard, My items,
# ARC. Everyone else keeps the bar above.
TABBAR_BOARD = ("home", "my_items", "finance_overview")
TABBAR_ARC = ("home", "my_items", "arc_list")
# D-MENUS: the phone bar's short form of "Votes and surveys".
TAB_LABELS = {"finance_overview": "Finance", "arc_list": "ARC", "voting": "Votes"}
PAYERS = frozenset({policy.OWNER, policy.AUTHORIZED})


def _pay_tab(entry: dict, request) -> dict:
    """My account's entry as the "Pay" tab: straight to the Make a payment
    panel of the one home this person can pay online, else My account."""
    url = entry["url"]
    user = getattr(request, "user", None) if request is not None else None
    if user is not None and user.is_authenticated:
        from core.my_items import _payable_online
        from payments import hub

        lots = sorted(_payable_online(user))
        if len(lots) == 1:
            url = hub.option_url(lots[0], hub.PAY)
    return {**entry, "label": "Pay", "url": url, "name": "my_account"}


def _entries_of(section: dict) -> list[dict]:
    return entries(section)


def tabbar(
    sections: list[dict], groups: frozenset[str], mode: str = "", request=None
) -> list[dict]:
    """Up to three tabs (the template adds Menu): each a menu entry, or Search."""
    entries = {i["name"]: i for s in sections for i in _entries_of(s)}
    owner_side = mode == HOME_MODE or not (groups & STAFF_GROUPS)
    if owner_side and groups & PAYERS and "my_account" in entries:
        entries["my_account"] = _pay_tab(entries["my_account"], request)
    for name, label in TAB_LABELS.items():
        if name in entries:
            entries[name] = {**entries[name], "label": label}
    search = {
        "label": "Search",
        "url": reverse("search"),
        "icon": "search",
        "current": False,
        "count": 0,
        "name": "search",
    }
    if mode == HOME_MODE:
        wanted = TABBAR_OWNER  # Homeowner Mode: the tabs an owner has (D116)
    elif policy.BOARD in groups:
        wanted = TABBAR_BOARD
    elif policy.ARC_REVIEWER in groups and not groups & {policy.MANAGER}:
        wanted = TABBAR_ARC
    elif groups & TABBAR_STAFF_GROUPS:
        wanted = TABBAR_STAFF
    elif policy.AUDITOR in groups:
        wanted = TABBAR_AUDITOR
    else:
        wanted = TABBAR_OWNER
    tabs: list[dict] = []
    for name in wanted + TABBAR_FALLBACK:
        if len(tabs) == 3:
            break
        tab = search if name == "search" else entries.get(name)
        if tab is not None and tab not in tabs:
            tabs.append(tab)
    return tabs
