from django.contrib.auth.decorators import login_required
from django.shortcuts import render

from core import my_items, policy

# A long queue stays short on a phone (D100, WT-020; by kind since 0.54.0,
# WT-027): items are grouped by kind (Decisions, Approvals, Requests,
# Renewals, Votes, Other), most urgent first within each group; each group
# shows its first few items with "Show N more" for the rest, and only the
# first group (and any with overdue items) starts open; every group's heading
# keeps its count, so nothing is out of reach. Which items appear is
# core.my_items' alone: this only arranges them.
GROUP_SHOWN = 4
GROUPS_OPEN = 1
# A short queue is never folded (owner, 2026-12-02): when the whole page holds
# this many items or fewer every group starts open, so a group's count always
# sits over its rows in sight.
ALL_OPEN_UP_TO = 12

# "Setup" first (owner, 2026-12-02): set-up warnings are rows like any other
# item, so the side's count ("Board work 4 need you", the switch, the badge)
# equals the rows listed on the page.
KINDS = ("Setup", "Decisions", "Approvals", "Requests", "Renewals", "Votes", "Checks", "Other")
KIND_OF_AREA = {
    "Setup": "Setup",
    "Board agenda": "Decisions",
    "Resolutions and policies": "Decisions",
    "Architectural review": "Decisions",
    "Violations": "Decisions",
    "Collections": "Decisions",
    "Finance overview": "Decisions",
    "Second approvals": "Approvals",
    "Invoices": "Approvals",
    "Homes and owners": "Approvals",
    "Signatures": "Approvals",
    "Review moderation": "Approvals",
    "Committees": "Approvals",
    "Owner requests": "Requests",
    "Records requests": "Requests",
    "Common area bookings": "Requests",
    "Work orders": "Requests",
    "Renewals": "Renewals",
    "Recurring deadlines": "Renewals",
    "Records retention": "Renewals",
    "Vendors": "Renewals",
    "Voting": "Votes",
}


def kind_of(item) -> str:
    # Automatic financial checks are looked at, not voted on: with the decisions
    # they made "Decisions 30" lead to a page of 7 (issue 693).
    if item.nav == "anomalies":
        return "Checks"
    kind = KIND_OF_AREA.get(item.area, "Other")
    return "Approvals" if kind == "Other" and item.decision else kind


def _parts(user, items) -> list[dict]:
    """My items for someone with a home and board (or committee) work, in the
    dashboard's two parts (WT-003, D64): "Board work" first when anything
    waits there, then "Your home". Everyone else keeps one list (one part
    with no heading)."""
    from core.dashboard import WORK_GROUPS

    if not items:
        return []
    groups = policy.roles_for(user).groups
    if not (groups & policy.RESIDENTS and groups & WORK_GROUPS):
        return [{"key": "all", "title": "", "items": items, "counts": my_items.counts(items)}]
    board = [i for i in items if i.side != my_items.HOME]
    home = [i for i in items if i.side == my_items.HOME]
    parts = [
        {"key": "board", "title": "work", "items": board, "counts": my_items.counts(board)},
        {"key": "home", "title": "Your home", "items": home, "counts": my_items.counts(home)},
    ]
    if not board:
        parts.reverse()
    return [p for p in parts if p["items"]]


def _groups(part: dict, *, page_total: int | None = None) -> list[dict]:
    """The part's items by kind (in KINDS order), most urgent first within
    each kind (overdue, legal deadlines, then due soonest), folded. A page
    holding ``ALL_OPEN_UP_TO`` items or fewer opens every group."""
    from django.utils.text import slugify

    by_kind: dict[str, list] = {}
    for item in part["items"]:
        by_kind.setdefault(kind_of(item), []).append(item)
    out = []
    total = len(part["items"]) if page_total is None else page_total
    all_open = total <= ALL_OPEN_UP_TO
    for kind in KINDS:
        items = sorted(by_kind.get(kind, []), key=my_items.priority)
        if not items:
            continue
        areas = []
        for item in items:
            if item.area not in areas:
                areas.append(item.area)
        overdue = sum(1 for i in items if i.overdue)
        out.append(
            {
                "kind": kind,
                "id": f"kind-{part['key']}-{slugify(kind)}",  # us-english: keep (an element id)
                # The dashboard's group links (#area-<part>-<area>) land here.
                "area_ids": [f"area-{part['key']}-{slugify(a)}" for a in areas],
                "areas": areas,
                "count": len(items),
                "overdue": overdue,
                "shown": items[:GROUP_SHOWN],
                "rest": items[GROUP_SHOWN:],
                "open": all_open
                or kind == "Setup"
                or sum(g["kind"] != "Setup" for g in out) < GROUPS_OPEN
                or bool(overdue),
            }
        )
    return out


@login_required
def my_items_page(request):
    if not any(policy.can(request.user, p) for p in my_items.MY_ITEMS_PERMISSIONS):
        policy.require(request.user, my_items.MY_ITEMS_PERMISSIONS[0])
    items = my_items.items_for_request(request)
    # Set-up warnings (what the Board overview used to show: two-person
    # coverage, board terms past their end, rules missing a value or citation)
    # are the first group, "Setup", rows like any other item (owner,
    # 2026-12-02): every number shown for this person (the sidebar badge, the
    # Board/Owner switch, the part headings, the dashboard) counts exactly the
    # rows listed here.
    #
    # One side at a time (b067, WD-HOME-017, WD-BOARD-001): for board and
    # staff who switch between modes, the page lists the current mode's side
    # (the number on the menu badge and on that side's segment of the switch)
    # unless ?side= asks for the other side or both ("all"); "See all N" on a
    # dashboard zone links here with its side, so the total matches.
    toggle = bool(my_items.view_side(request))
    asked = request.GET.get("side", "")
    if asked == "all":
        side = ""
    elif asked in my_items.SIDES:
        side = asked
    else:
        side = my_items.view_side(request)
    rest = my_items.on_side(items, side)
    overdue_count = sum(1 for i in rest if i.overdue)
    # "Overdue only" (D100): the same page, the overdue items alone.
    only_overdue = request.GET.get("show") == "overdue"
    shown = [i for i in rest if i.overdue] if only_overdue else rest
    parts = _parts(request.user, shown)
    for part in parts:
        part["groups"] = _groups(part, page_total=len(shown))
    stats = my_items.side_stats(request)
    side_links = []
    if toggle or asked in (*my_items.SIDES, "all"):
        from core.navigation import mode_name

        # The switch's words (b067): "Board work", "Committee work", "Staff work".
        work = mode_name(policy.roles_for(request.user).groups)
        side_links = [
            {"key": my_items.BOARD_SIDE, "label": f"{work} work", "n": stats["board"]["n"]},
            {"key": my_items.HOME, "label": "Your home", "n": stats["home"]["n"]},
            {"key": "all", "label": "Both", "n": len(items)},
        ]
        both = stats["board"]["n"] and stats["home"]["n"]
        side_links = [
            s
            for s in side_links
            if s["key"] == (side or "all") or (s["n"] and (s["key"] != "all" or both))
        ]
    from core import decisions

    to_decide = (
        decisions.count(request.user, items=items)
        if side != my_items.HOME and decisions.may_open(request.user)
        else 0
    )
    return render(
        request,
        "core/my_items.html",
        {
            "to_decide": to_decide,
            "items": rest,
            "side": side or ("all" if side_links else ""),
            "side_links": side_links,
            "side_q": f"side={side or 'all'}" if side_links else "",
            "parts": parts,
            "split": any(p["title"] for p in parts),
            "counts": my_items.counts(shown),
            # One definition of "waiting" (WD-003): every item that needs
            # this person, set-up alerts included, as the sidebar badge, the
            # mode switch and the dashboard count them (my_items.side_stats).
            "total": len(rest),
            "side_counts": {k: v["n"] for k, v in stats.items()},
            "overdue_count": overdue_count,
            "only_overdue": only_overdue,
            "texts_todo": any(i.kind == my_items.TEXTS_KIND for i in shown),
        },
    )
