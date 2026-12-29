"""What a menu or tile count stands for (0.89.0, owner on the preview: the
People entry showed "(1)" and the People page did not say what it was).

Any page whose menu entry or hub tile shows a count shows, at the top, a
"Waiting for you" strip listing each counted item, worded as on My items,
with a link to where it is dealt with; the five most urgent show and "Show
all N" opens the rest, so the page's own title stays in the first screen. An
item counted from a page reached from this one (People counts the access review) names that page.

The strip is built from the same data as the menu: the drawn entry's
``count`` and ``keys`` (core.navigation.build) and the request's My items
list (core.my_items.items_for_request, on the current mode's side), so the
numbers always match and no query is added (both are computed once per
request). Presentation only: it lists what the menu already counts for
this person, never a permission.
"""

from __future__ import annotations

import datetime
from urllib.parse import parse_qsl, urlsplit

# Pages that are themselves the list of what waits: the strip would repeat them.
# The Inbox opens on "Needs reply" with the menu's own number, and the Finance
# overview leads with "To decide" and says how many wait in all (issue 695).
SELF_EXPLAINED = {"home", "my_items", "inbox", "finance_overview"}

# The strip stands above the page's own title, so it stays short: the most
# urgent lines, the rest one press away (issue 695). One line more than this is
# shown rather than folded.
SHOWN = 5

# Counts that are not My items (core.my_items.nav_counts): how the strip says them.
EXTRAS = {
    "inbox": (
        "email conversation waiting to be sorted",
        "email conversations waiting to be sorted",
    ),
    "resolutions": ("unread resolution or policy", "unread resolutions and policies"),
}

# Pages reached from a menu page (core.navigation.SUBPAGES, TILE_SUBPAGES)
# that have no menu entry of their own to take a name from.
PAGE_NAMES = {
    "access_review": "Access review",
    "suspended_logins": "Suspended logins",
    "people_signin_methods": "Sign-in methods",
    "committees": "Committees",
    "meetings": "Meetings",
    "signoffs_mine": "Neighbor acknowledgments",
    "records_requests?mine=1": "My records requests",
    "my_topic_requests": "Board meeting topics",
    "requests": "Owner questions",
}


def _labels() -> dict[str, str]:
    from core import navigation

    out = {}
    for _title, items in navigation.SECTIONS:
        for label, name, _icon, _perm in items:
            out.setdefault(name, label)
    for tiles in navigation.HUBS.values():
        for label, name, *_rest in tiles:
            out.setdefault(name, label)
    for _title, _text, pages in navigation.SECTION_HUBS.values():
        for label, name, *_rest in pages:
            out.setdefault(name, label)
    from ledger import finance_overview

    for card in finance_overview.CARDS:
        out.setdefault(card.url_name, card.label)
        for key in card.counts:
            out.setdefault(key, card.label)
    out.update(PAGE_NAMES)
    return out


def page_name(key: str) -> str:
    return _labels().get(key) or key.partition("?")[0].replace("_", " ").capitalize()


def _matches(url: str, request) -> int:
    """-1 when ``url`` is not this page; else how many of its query
    parameters the request carries (the most specific entry wins)."""
    parts = urlsplit(url)
    if parts.path != request.path:
        return -1
    wanted = parse_qsl(parts.query)
    if any(request.GET.get(k) != v for k, v in wanted):
        return -1
    return len(wanted)


def _entry_for(request, nav: dict) -> dict | None:
    from core import navigation

    best, score = None, -1
    for section in nav.get("sections", []):
        for item in navigation.entries(section):
            s = _matches(item.get("url", ""), request)
            if s > score:
                best, score = item, s
    return best


def _tile_for(request, counts: dict[str, int]) -> dict | None:
    """A hub or section-overview tile's page that has no counted menu entry:
    the tile's own count, as its hub draws it."""
    from core import navigation, policy

    groups = None
    hubs = [(h, tiles, False) for h, tiles in navigation.HUBS.items()]
    hubs += [(h, pages, True) for h, (_t, _x, pages) in navigation.SECTION_HUBS.items()]
    for hub, tiles, section in hubs:
        for _label, name, *_rest in tiles:
            url = navigation._url(name)
            if not url or _matches(url, request) < 0:
                continue
            subs = navigation.SUBPAGES if section else navigation.TILE_SUBPAGES
            keys = {name: counts.get(name, 0)}
            for sub in subs.get(name, []):
                keys[sub] = counts.get(sub, 0)
            if not sum(keys.values()):
                continue
            groups = groups or policy.roles_for(request.user).groups
            if section:
                if not navigation.section_hub_shown(request, hub, groups):
                    continue
                links = navigation.section_hub_links(request, hub, groups, counts)
            else:
                links = navigation.hub_links(request, hub, groups, counts)
            for link in links:
                if link["name"] == name and link["count"]:
                    return {"name": name, "count": link["count"], "keys": keys}
    return None


def strip(request, nav: dict) -> dict | None:
    """The strip for this page, or None when its menu or tile count is 0."""
    counts = getattr(request, "_nav_counts", None)
    if not counts or not nav:
        return None
    entry = _entry_for(request, nav)
    if entry is None or not entry.get("count"):
        entry = _tile_for(request, counts)
    if entry is None or not entry.get("count") or entry["name"] in SELF_EXPLAINED:
        return None
    from core import navigation
    from core.my_items import items_for_request, on_side, view_side

    items = on_side(items_for_request(request), view_side(request))
    from core.my_items import priority

    lines = []
    keys = entry.get("keys") or {entry["name"]: entry["count"]}
    ordered = sorted(keys.items(), key=lambda kv: kv[0] != entry["name"])
    for key, n in ordered:
        if not n:
            continue
        own = key == entry["name"]
        where = "" if own else page_name(key)
        where_url = "" if own else (navigation._url(key) or "")
        mine = [i for i in items if i.nav == key]
        for it in mine:
            # 0.106.0 review BUG-001: the tag comes from the item's date, never its tone
            # (many undated items use the warning or danger tone).
            lines.append(
                {
                    "n": 1,
                    "rank": priority(it),
                    "title": it.title,
                    "detail": it.detail,
                    "url": it.url,
                    "tone": it.tone,
                    "status": due_status(it.due),
                    "icon": it.icon,
                    "where": where,
                    "where_url": where_url,
                }
            )
        extra = n - len(mine)
        if extra > 0:
            one, many = EXTRAS.get(key, ("item waiting", "items waiting"))
            lines.append(
                {
                    "n": extra,
                    "rank": LAST,
                    "title": f"{extra} {one if extra == 1 else many}",
                    "detail": "",
                    "url": navigation._url(key) or "",
                    "tone": "info",
                    "status": "",
                    "icon": "",
                    "where": where,
                    "where_url": where_url,
                }
            )
    # Most urgent first over the whole list (equal ones keep the page's own first).
    lines.sort(key=lambda line: line["rank"])
    shown = lines if len(lines) <= SHOWN + 1 else lines[:SHOWN]
    return {
        "count": entry["count"],
        "listed": sum(line["n"] for line in lines),
        "lines": lines,
        "shown": shown,
        "rest": lines[len(shown) :],
    }


# After every item of its own: a count without a list has no date to rank by.
LAST = (99, datetime.date.max)


DUE_SOON_DAYS = 2


def due_status(due) -> str:
    """ "overdue" (its date has passed), "due_soon" (within two days) or "" (no
    date, or later): the Waiting for you row's small tag (owner 2026-12-13)."""
    from django.utils import timezone

    if not isinstance(due, datetime.date):
        return ""
    if isinstance(due, datetime.datetime):
        due = timezone.localdate(due) if timezone.is_aware(due) else due.date()
    today = timezone.localdate()
    if due < today:
        return "overdue"
    if due <= today + datetime.timedelta(days=DUE_SOON_DAYS):
        return "due_soon"
    return ""
