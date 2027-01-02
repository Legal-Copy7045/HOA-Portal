"""What each person sees on their home page: their numbers and their to-dos.

Everything goes through the same permission table and scoped managers as the
pages it links to, so a dashboard never shows more than the user could open.
The to-dos are core.my_items (the same list as My items and the sidebar
bubbles), so they can never disagree.
"""

from __future__ import annotations

import datetime

from django.urls import reverse
from django.utils import timezone

from core import policy


def _can(groups, action) -> bool:
    return bool(policy.PERMISSIONS[action] & groups)


def _n(count: int, singular: str, plural: str) -> str:
    return f"{count} {singular if count == 1 else plural}"


def owner_panel(user, roles) -> dict:
    """The balance tile per account. Open votes, ARC requests and notices are
    to-dos already, so they have no tiles; "Pay $X" is on the balance to-do
    (core.my_items)."""
    from community.models import Lot
    from ledger.services import owner_statement

    accounts = []
    for lot in Lot.objects.for_user(user).filter(pk__in=roles.account_lot_ids):
        # The household's whole account (D-OWN-ERA, owner 2026-12-15).
        accounts.append({"lot": lot, "balance": owner_statement(lot.pk, None).balance})
    return {"accounts": accounts, "proxy_meetings": proxy_meetings(user)}


def system_panel() -> dict:
    """A sysadmin-only login's home: the System status summary (health only,
    never owner data)."""
    from core import host_tasks
    from core.health import run_checks
    from core.views import _update_status

    health = run_checks()
    failing = [r for r in health if not r.ok]
    agent_ok = host_tasks.agent_ok()
    return {
        # Each failing check with what it means and the one button that fixes
        # it (WT-010, D100; WD-BOARD-012: one sentence of impact each).
        "failing": [(r, check_action(r.key, agent_ok=agent_ok)) for r in failing],
        "checks": len(health),
        "update": _update_status(),
    }


# Where a sysadmin fixes a failing health check: (button label, URL). Checks
# not listed open System status, which explains each one.
CHECK_ACTIONS = {
    "backups": ("Back up now", "backup_now", ""),
    "email": ("Open Keys and connections", "keys_connections", ""),
    "email_delivery": ("Open Keys and connections", "keys_connections", ""),
    # D-SYSADMIN: "area:<slug>" opens a System administration area page.
    "email_usage": ("Open Email and AI usage", "area:usage", "#email"),
    "ai_usage": ("Open Email and AI usage", "area:usage", "#ai"),
    "bounce_mailbox": ("Open Keys and connections", "keys_connections", ""),
    "payments": ("Open Keys and connections", "keys_connections", ""),
    "bank_feed": ("Open Keys and connections", "keys_connections", ""),
    "worker": ("Restart the portal", "system_restart", ""),
    "jobs": ("Open Errors and jobs", "area:errors", "#jobs"),
    "dr_test": ("Open Disaster recovery test", "dr_test", ""),
    "reboot_required": ("Restart the server", "server_reboot", ""),
    "tunnel_software": ("Open Updates and restarts", "area:updates", "#tunnel-connector"),
    "server_updates": ("Open Updates and restarts", "area:updates", "#server-updates"),
}

# The fixes the server's agent carries out: while it does not answer, none of
# them can start, so the one fix is to repair it first (WP-BOARD-010).
AGENT_FIXES = frozenset({"backups", "worker", "dr_test", "reboot_required"})

# One sentence per check: what is affected while it fails (WD-BOARD-012).
CHECK_IMPACT = {
    "database": "The portal can't read or save anything.",
    "worker": "Scheduled work (emails, reminders, statements, file scans) is not running.",
    "disk": "When the disk is full the portal can't save anything.",
    "storage": "Documents and uploads can't be saved or opened.",
    "signatures": "Uploaded files are not checked for malware.",
    "scan_queue": "Uploaded files are waiting for their malware check.",
    "errors": "Some pages are failing for the people using them.",
    "jobs": "A scheduled job is failing, so its emails or postings may be missing.",
    "email": "Email from the portal (notices, invitations, reminders) is not going out.",
    "email_delivery": "Email that bounces or is not delivered goes unnoticed.",
    "email_usage": "The email provider may refuse or hold email once its own limit is reached.",
    "ai_usage": "At the monthly AI limit every AI feature stops and the work is done by hand.",
    "bounce_mailbox": "Bounced email, official notices included, goes unnoticed.",
    "backups": "If the server failed now, the portal's data could not be brought back.",
    "dr_test": "Nobody has proven yet that a full restore from the off-site backup works.",
    "record_chain": "The check that records were not changed found a problem.",
    "memory": "The portal may slow down or stop.",
    "tunnel_network": "Part of the server's network protection is not in place.",
    "tunnel_software": "Nobody can reach the portal while the tunnel is not connected.",
    "server_updates": "The server's own software may miss security fixes or run a failed version.",
    "egress_firewall": "Part of the server's network protection is not in place.",
    "reboot_required": "Installed security updates wait for a restart to take effect.",
    "connections": "The portal may stop answering when the database is full of connections.",
    "storage_growth": "The disk or file store may fill up soon.",
    "bank_feed": "New bank transactions are not coming into the books.",
    "payments": "Owners can't pay online.",
    "payment_failures": "Some online payments are failing.",
    "assessment_posting": "This month's charges may not be on owners' accounts.",
    "demo_data": "Loading demo data could replace the real records.",
    "usps_tracking": "Mailed notices can't be tracked.",
}


def check_action(key: str, *, agent_ok: bool = True) -> dict:
    if key in AGENT_FIXES and not agent_ok:
        label, name, anchor = ("Repair the server connection", "system_repair", "")
    else:
        label, name, anchor = CHECK_ACTIONS.get(
            key, ("Open Health checks", "area:health", f"#check-{key}")
        )
    if name.startswith("area:"):
        from core import sysadmin

        url = sysadmin.url(name[5:])
    else:
        url = reverse(name)
    return {"label": label, "url": url + anchor, "impact": CHECK_IMPACT.get(key, "")}


# Roles that are never assigned anything (no My items): their dashboard
# shows the pages they use most instead of an always-empty to-do card (WT-016).
ROLE_SHORTCUTS = {
    policy.AUDITOR: ["reports", "accounting", "sysadmin_activity", "community_settings"],
    policy.SYSADMIN: ["sysadmin_home", "sysadmin_activity"],
}


def role_shortcuts(user, roles, request=None) -> list[dict]:
    """Shortcuts for a login whose roles never receive to-dos (auditor,
    sysadmin), or [] for anyone who can (staff with a queue, residents,
    former owners)."""
    from core import navigation
    from core.my_items import MY_ITEMS_PERMISSIONS

    if any(policy.can(user, p) for p in MY_ITEMS_PERMISSIONS):
        return []
    if roles.groups & (policy.RESIDENTS | {policy.FORMER_OWNER, policy.BOARD}):
        return []
    names: list[str] = []
    for group, pages in ROLE_SHORTCUTS.items():
        if group in roles.groups:
            names += [n for n in pages if n not in names]
    return navigation.shortcuts(request, names, roles.groups) if names else []


def quick_actions(user, roles) -> list[dict]:
    out = []
    # "Record payments received" is also offered on My items ({% quick_actions %}).
    if _can(roles.groups, "ledger.manage"):
        out.append(
            {
                "label": "Record payments received",
                "url": reverse("record_payments"),
                "icon": "receipt",
            }
        )
    if _can(roles.groups, "request.submit"):
        out.append(
            {
                "label": "Ask the board",
                "url": reverse("requests") + "?mine=1&new=1#new-request",
                "icon": "message",
            }
        )
    # Governing documents, My profile and Sign-in and security are in the
    # menu (Documents, the account links at its top) and the checklist, so
    # they are not repeated here (WT-018, D100).
    if roles.groups & policy.ACCOUNT_VIEWERS and _can(roles.groups, "arc.submit"):
        out.append(
            {
                "label": "Home change requests (ARC)",
                "url": reverse("arc_list") + "?mine=1",
                "icon": "pencil",
            }
        )
    return out


def proxy_meetings(user) -> list:
    """Coming meetings where owners vote (an election is attached), so the
    dashboard can offer "Can't attend? Give a proxy"."""
    if not policy.can(user, "vote.cast"):
        return []
    from governance.models import Election, ElectionState, Meeting

    ids = Election.objects.filter(
        state__in=[ElectionState.NOMINATIONS, ElectionState.VOTING],
        meeting__isnull=False,
    ).values_list("meeting_id", flat=True)
    return list(
        Meeting.objects.for_user(user)
        .filter(pk__in=ids, status="scheduled", starts_at__gte=timezone.now())
        .order_by("starts_at")[:2]
    )


def staff_panel(user, roles) -> dict:
    from ledger.models import CollectionCase
    from ledger.services import balances
    from operations.models import Invoice, WorkOrder

    g = roles.groups
    stats = []

    if _can(g, "finance.view"):
        bal = balances()
        owed = sum(v for v in bal.values() if v > 0)
        behind = sum(1 for v in bal.values() if v > 0)
        stats.append(
            {
                "label": "Owed by owners",
                "value": owed,
                "money": True,
                "hint": f"{_n(behind, 'home', 'homes')} with a balance",
                "url": reverse("ledger_home"),
                "tone": "warning" if owed else "success",
            }
        )
        stats.append(
            {
                "label": "Invoices awaiting approval",
                "value": Invoice.objects.filter(state="pending_approval").count(),
                "url": reverse("invoices") + "?state=pending_approval",
            }
        )
        stats.append(
            {
                "label": "Open work orders",
                "value": WorkOrder.objects.exclude(state__in=["closed", "cancelled"]).count(),
                "url": reverse("work_orders"),
            }
        )
        stats.append(
            {
                "label": "Collection cases",
                "value": CollectionCase.objects.for_user(user).exclude(state="closed").count(),
                "url": reverse("collections"),
            }
        )
    return {"stats": stats}


# How many to-dos the dashboard lists before "See all in My items": a short
# summary (the counts per group and the top few), never a copy of the My
# items page (D100, WT-001/WT-020). Owners, who have no My items page, see
# every to-do.
TODO_LIMIT = 5
# What you need to do (D-MENUS, owner 2026-12-02): at most three rows,
# overdue first, open votes and surveys as one row, then "See all N".
HOME_STEPS_LIMIT = 3
# Roles whose work is the association's (D64): with a home as well, the
# dashboard has two headed parts, "Your home" and "Board work".
WORK_GROUPS = frozenset({policy.BOARD, policy.MANAGER, policy.AUDITOR, policy.ARC_REVIEWER})
# Quick actions that are board work; the rest are the person's own.
BOARD_QUICK = {"record_payments"}
# Per part of a board member's dashboard (D100): the top three.
PART_LIMIT = 3


def group_links(items, part_key: str) -> list[dict]:
    """One link per My items group with its count and overdue count, to that
    group's card on the My items page (its id is area-<part>-<group>)."""
    from django.utils.text import slugify

    from core.my_items import counts

    base = reverse("my_items")
    if part_key in ("home", "board"):
        base += f"?side={part_key}"  # the part's own list (b067)
    return [
        # Set-up warnings are My items' first group, "Setup" (owner, 2026-12-02).
        {**c, "url": f"{base}#area-{part_key}-{slugify(c['area'])}"}
        for c in counts(items)
    ]


def parts(
    items, quick, can_open_queue, groups=frozenset({policy.BOARD}), totals=None
) -> list[dict]:
    """The dashboard of someone with a home and board work, in two parts:
    "Board work" first when anything waits there (WT-040), "Your home"
    otherwise first. Each holds its to-dos (overdue first) and its quick
    actions; nothing is dropped, the rest is one tap away in My items."""
    from core import my_items
    from core.my_items import HOME

    board_url = {reverse(n) for n in BOARD_QUICK}
    home_items = [i for i in items if i.side == HOME]
    board_items = [i for i in items if i.side != HOME]

    def part(key, title, todos, quick_links):
        shown = todos[:PART_LIMIT] if can_open_queue else todos
        # One definition of "waiting" (WD-003): the side's count from
        # my_items.side_stats, the same as the mode switch, the phone chip and
        # My items (the Getting started item is a row like the others).
        total = max(len(todos), (totals or {}).get(key, {}).get("n", len(todos)))
        soon = timezone.localdate() + datetime.timedelta(days=my_items.SOON_DAYS)
        return {
            # Overdue or due within two days: decides which zone comes first (D116).
            "urgent": sum(1 for t in todos if t.overdue or (t.due and t.due <= soon)),
            "key": key,
            "title": title,
            "todos": shown,
            "more": total - len(shown) if can_open_queue else 0,
            "total": total,
            # Only staff can open the My items page (owners see every to-do).
            "queue": can_open_queue,
            "quick": quick_links,
            # The summary line: counts per group, each a jump into My items.
            "groups": group_links(todos, key) if can_open_queue else [],
        }

    board = part(
        "board",
        # The badge before it carries the label (dash_parts.html), so the
        # heading reads "Board work" once, never "Staff Staff work" (WT-006).
        "work",
        board_items,
        [q for q in quick if q["url"] in board_url],
    )
    home = part(
        "home",
        "Your home",
        home_items,
        [q for q in quick if q["url"] not in board_url],
    )
    return [board, home] if board_items else [home, board]


def build(user, request=None) -> dict:
    from core import my_items

    roles = policy.roles_for(user)
    data = {"roles": roles}
    items = my_items.items_for_request(request) if request else my_items.items_for(user)
    # Overdue first, then legal deadlines, then dated items (WT-023): a
    # shortened list never leaves out a records request with a legal due date.
    items = sorted(items, key=my_items.priority)
    # WD-BOARD-009: the Association health card, read while My items' reads of
    # who may act are still remembered for this page (no second read).
    from core.dashboard_zones import association_health

    data["health"] = association_health(user)
    # Getting started (D73): the card replaces its own My items entry here.
    from community import checklist

    found = checklist.for_dashboard(user, request)
    # Owner 2026-12-21: Set up payments is a to-do of its own; the card shows only while the
    # Finish setting up item would (a step other than payments that is not optional).
    data["checklist"] = found if checklist.finish_shows(found) else None
    data["checklist_mostly"] = bool(
        data["checklist"] and data["checklist"].done * 2 >= data["checklist"].total
    )
    data["checklist_listed"] = False
    data["texts_todo"] = any(i.kind == my_items.TEXTS_KIND for i in items)
    if data["checklist"] is not None:
        # Whatever is counted is listed (owner, 2026-12-02): the Getting
        # started item stays in the list the counts come from and reads as
        # its next step with Continue; the Finish setting up card is drawn
        # only while no row shows it (``checklist_listed``).
        items = [checklist_step(i, data["checklist"]) for i in items]
    can_open_queue = any(policy.can(user, p) for p in my_items.MY_ITEMS_PERMISSIONS)
    data["todos"] = items[:TODO_LIMIT] if can_open_queue else items
    data["todos_more"] = len(items) - len(data["todos"])
    data["todo_groups"] = group_links(items, "all") if can_open_queue else []
    data["can_open_queue"] = can_open_queue
    # The board agenda's "Decisions waiting for you" from the board zone (0.48.0).
    data["decisions"] = None
    if policy.can(user, "agenda.decide"):
        from core import batch_decisions

        data["decisions"] = batch_decisions.waiting_count(user, items=items)
    if roles.groups & policy.ACCOUNT_VIEWERS:
        data["owner"] = owner_panel(user, roles)
    if roles.groups & {policy.BOARD, policy.MANAGER, policy.AUDITOR, policy.ARC_REVIEWER}:
        data["staff"] = staff_panel(user, roles)
    if roles.groups == {policy.SYSADMIN}:  # sysadmin-only login: operations first
        data["system"] = system_panel()
    data["quick"] = quick_actions(user, roles)
    if (roles.groups & policy.RESIDENTS) and (roles.groups & WORK_GROUPS):
        totals = my_items.side_stats(request) if request is not None else None
        data["parts"] = parts(items, data["quick"], can_open_queue, roles.groups, totals)
    # A sign-in to-do (backup method, new recovery codes, D58) is the
    # login's own, not role work: the role shortcuts still show beside it.
    # Nor is the review of one's own text settings.
    own = [i for i in items if i.area == "Sign-in and security" or i.kind == my_items.TEXTS_KIND]
    if len(own) == len(items) and "system" not in data:
        # A sysadmin-only login has the System status card with a button per
        # failing check instead of a list of its menu entries (WT-010).
        data["shortcuts"] = role_shortcuts(user, roles, request)
    from comms.services import upcoming, with_page_urls

    data["news"], data["events"] = [], []
    if policy.can(user, "announcement.view"):
        from community.models import CommunityProfile

        data["welcome"] = CommunityProfile.get().welcome_message
    if policy.can(user, "announcement.view"):
        # One read of the news for every card (owner, 2026-12-02): this
        # person's audience, not expired, not hidden by this login, urgent
        # first. Latest news sits in the Your home zone, which reads as an
        # owner (WD-007): members' news only there; board-only (and
        # committee) announcements stay on Announcements and in Board Mode.
        from comms.models import Audience
        from comms.services import DASHBOARD_NEWS, dashboard_news

        found = dashboard_news(user, limit=10)
        members = [x for x in found if x[0].audience == Audience.MEMBERS]
        data["latest_news"] = found[:DASHBOARD_NEWS]
        data["latest_news_home"] = (members if data.get("parts") else found)[:DASHBOARD_NEWS]
        data["news"] = (members if data.get("parts") else found)[:4]
        data["events"] = with_page_urls(upcoming(user)[:4], user)
    # The Annual Board Letter (D128): in the community area for 60 days.
    from governance.presidents_letter import dashboard_letter

    data["letter"] = dashboard_letter(user)
    from community import first_month

    data["first_month"] = first_month.dashboard_line(user, request)
    if policy.can(user, "calendar.view"):
        from comms.rsvp import my_upcoming

        data["going"] = my_upcoming(user)
    _zones(data, user, roles, items, request)
    week_rows = getattr(data.get("week"), "rows", [])
    home_steps = (data.get("home") or {}).get("steps")
    home_rows = getattr(home_steps, "rows", []) + getattr(home_steps, "more", [])
    banner = (data.get("home") or {}).get("banner")
    if banner:  # For you to do's top step (owner 2026-12-03) is drawn too
        home_rows = [banner["row"], *home_rows]
    # Where the Getting started row is drawn (its Dismiss form goes there once).
    data["checklist_in_home"] = any(r.item.kind == CHECKLIST_KIND for r in home_rows)
    data["checklist_in_week"] = not data["checklist_in_home"] and any(
        r.item.kind == CHECKLIST_KIND for r in week_rows
    )
    data["checklist_listed"] = data["checklist_in_home"] or data["checklist_in_week"]
    data["checklist_in_todos"] = any(t.kind == CHECKLIST_KIND for t in data["todos"])
    return data


CHECKLIST_KIND = "checklist"


def checklist_step(item, found):
    """The dashboard's row for the Getting started item: "Finish setting up · N of M done"
    with Open to the list (owner 2026-12-21)."""
    import dataclasses

    from community import checklist

    if item.url != reverse("getting_started"):
        return item
    # Owner 2026-12-21 ("as frictionless as possible"): one item, "Finish setting up ·
    # N left", naming what is left and opening the short list, with Not now (30 days)
    # and Don't show again beside it.
    count, line = checklist.summary(found)
    if not count:
        return item
    return dataclasses.replace(
        item,
        title=f"{found.name} · {found.done} of {found.total} done",
        detail=line,
        action_label="Open",
        action_url=reverse("getting_started"),
        kind=CHECKLIST_KIND,
    )


def _zones(data, user, roles, items, request) -> None:
    """The guided work hub (0.57.0, core/dashboard_zones.py): Board Mode's
    Your next steps, This week and Money at a glance; Homeowner Mode's What
    you need to do, Your home and Coming up; the counts are My items' own
    (``my_items.side_stats``, the same as the Board/Owner switch)."""
    from core import dashboard_zones as zones
    from core import navigation
    from core.my_items import BOARD_SIDE, HOME

    data["need"] = zones.need_counts(request, items)
    # Someone with both a home and board work has two sides; everyone else
    # one, which holds every item (the switch is not drawn for them).
    both = bool(roles.groups & policy.RESIDENTS and roles.groups & WORK_GROUPS)
    # One dashboard per mode (owner 2026-12-03): only the current mode's side
    # is read, so the page costs what one side costs. Without a request (code
    # that builds the data) both are.
    mode = navigation.current_mode(request) if request is not None and both else ""
    want_board, want_home = mode != navigation.HOME_MODE, mode != navigation.BOARD_MODE
    # A committee member's own balance heads their reviews (owner 2026-12-03).
    committee = both and navigation.mode_name(roles.groups) == navigation.COMMITTEE
    data["auditor_start"] = None
    if roles.groups & WORK_GROUPS == {policy.AUDITOR}:
        # The auditor's read-only start (0.69.0): links, no to-dos.
        data["auditor_start"] = zones.auditor_start(user, items, request)
    if roles.groups & WORK_GROUPS and want_board and not data["auditor_start"]:
        side = BOARD_SIDE if both else None
        data["week"] = zones.this_week(
            user,
            items,
            total=data["need"]["board" if both else "all"]["n"] if request is not None else 0,
            side=side,
        )
        # The visit is remembered when the page itself is drawn, not for tests
        # or code that only builds the data.
        anchor = zones.touch_visit(user) if request is not None else None
        # Plain-language dashboards (owner, 2026-12-02): "New since <the
        # previous sign-in>", else since the end of the previous visit.
        previous = zones.previous_sign_in(user) if request is not None else None
        since = previous or anchor
        data["since"] = zones.since_lines(user, since)
        data["since_at"] = since
        data["since_words"] = zones.since_words(since)
        data["signin"] = {"previous": previous, "line": zones.signin_line(previous)}
        data["needs"] = zones.needs_you(data["week"], items, side)
        data["waiting"] = zones.waiting_on_others(user, items)
        from core import activity

        data["activity_url"] = reverse("board_activity") if activity.may_open(user) else ""
        data["ahead"] = zones.week_ahead(user, items)
        data["glance"] = zones.money_glance(user)
    if (roles.groups & policy.ACCOUNT_VIEWERS or roles.groups & policy.RESIDENTS) and (
        want_home or committee
    ):
        side = HOME if both else None
        homes = zones.your_homes(user, (data.get("owner") or {}).get("accounts", []))
        if not want_home:
            # Board side of a committee member: only the one-line balance.
            data["owed_line"] = zones.owed_line(zones.owner_balances(user, homes, items))
            return
        data["home"] = {
            "steps": zones.this_week(
                user,
                items,
                total=data["need"]["home" if both else "all"]["n"] if request is not None else 0,
                side=side,
                limit=None,
                group_ballots=True,
            ),
            "homes": homes,
            "coming": zones.home_coming(user),
            "letter": data.get("letter"),
            "address": ", ".join(h["lot"].label for h in homes),
            # b068 (WP-HOME-012): a tenant has no account, so no "Your home";
            # the greeting says whose house this is for them instead.
            "tenant_at": _tenant_at(roles),
        }
        # The homeowner home (owner, 2026-12-02): the balance first in plain
        # words, then (owner 2026-12-03, mockup approved) one "For you to do"
        # card: the most urgent step on top, the next ones as lighter rows,
        # then the five large task buttons.
        data["home"]["balances"] = zones.owner_balances(user, homes, items)
        zones.drop_pay_rows(data["home"]["steps"], data["home"]["balances"])
        data["home"]["banner"] = zones.owner_banner(data["home"]["steps"])
        data["home"]["tasks"] = zones.owner_tasks(user, request=request)
        if data["home"]["balances"]:
            # The balance card is the one route to the amount owed (0.67.0,
            # WP-HOME-004): no "See my balance" button repeating it.
            data["home"]["tasks"] = [t for t in data["home"]["tasks"] if t["key"] != "balance"]
        zones.even_grid(data["home"]["tasks"])
        _after_banner(data["home"]["steps"], data["home"]["banner"])


def _after_banner(steps, banner) -> None:
    """For you to do (owner 2026-12-03): the top step is not listed again
    under it; the next three rows follow, the rest behind "See all N". N
    (``total``) still counts every waiting item, the top one included."""
    if not banner:
        _first_steps(steps)
        return
    row = banner["row"]
    steps.rows = [r for r in steps.rows if r is not row]
    steps.more = [r for r in steps.more if r is not row]
    _first_steps(steps)
    steps.shown += row.stands_for


def _first_steps(steps) -> None:
    """What you need to do shows its first rows (D-MENUS: three, the most
    urgent first); the rest wait behind "See all N" (My items for those who
    may open it, else unfolded in place), so every counted item is listed."""
    steps.more = steps.rows[HOME_STEPS_LIMIT:]
    steps.rows = steps.rows[:HOME_STEPS_LIMIT]
    steps.shown = sum(r.stands_for for r in steps.rows)


def _tenant_at(roles) -> str:
    """ "Tenant at 104 Fictional Lane" for someone who is only a tenant here
    (addresses are public to every member, D96); "" for anyone else."""
    if policy.TENANT not in roles.groups or roles.groups & policy.ACCOUNT_VIEWERS:
        return ""
    if not roles.tenant_lot_ids:
        return ""
    from community.models import Lot
    from core.scoping import system_access

    with system_access("dashboard: the tenant's own home address"):
        lots = sorted(Lot.objects.filter(pk__in=roles.tenant_lot_ids), key=lambda x: x.sort_key)
    return "Tenant at " + ", ".join(lot.label for lot in lots)
