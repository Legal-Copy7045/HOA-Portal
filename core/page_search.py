"""Search provider: the portal's own pages by name (owner's report, 0.48.0:
"server tasks page is really hard to find").

Typing "server tasks", "backup" or "restore" finds Server tasks; "keys" or
"smtp" finds Keys and connections. Only pages this person's menu would show
(the same permission each menu entry uses, ``core.navigation.allowed``) and
pages that are switched on; nothing here reads records, so it shows nothing
a person could not already open.
"""

from __future__ import annotations

from django.urls import NoReverseMatch, reverse

from core import features, navigation, policy
from core.search import LIMIT, Result, contains, register

# Pages that are not menu entries of their own but are often looked for,
# with the permission their page checks.
EXTRA = (
    ("Server tasks", "server_tasks", "system.view_tasks"),
    ("Add a document", "add_document", "document.add"),
    # D-SYSADMIN: no longer menu entries; they open from System administration.
    ("Incidents", "incidents", "system.run_task"),
    ("Error reports", "error_reports", "system.view_status"),
    ("Keys and connections", "keys_connections", "system.manage_keys"),
    ("Restore from a backup", "backup_restore", "system.run_task"),
    ("Scheduled jobs and restarts", "scheduled_jobs", "system.view_tasks"),
    ("Failed work", "failed_work", "failed_work.handle"),
    ("Emergency sheet", "emergency_sheet", "system.view_tasks"),
    ("Restart the portal", "system_restart", "system.run_task"),
    ("Incident timeline", "ops_timeline", "system.view_status"),
    # The first tiles of Help, no longer menu entries (owner, 2026-11-30).
    ("Getting started", "getting_started", "help.checklist"),
    ("Welcome", "welcome", "help.view"),
    ("Frequently asked questions", "faq", "announcement.view"),
    ("Who can do what", "who_can_do_what", "rolemap.view_simple"),
)
# Other words people use for a page.
KEYWORDS = {
    # Both types of board letter (D-LETTER-TYPES).
    "board_letters": "annual board letter yearly year-end president letter to owners "
    "write a letter company vendor",
    "add_document": "upload file scan paper contract quote certificate insurance letter notice "
    "statement sort",
    "server_tasks": "backup backups restore drill restart update install host security "
    "upkeep maintenance server vm",
    "keys_connections": "keys api key smtp smtp2go ses amazon aws email relay stripe teller usps "
    "gemini credentials secrets passwords",
    "sysadmin_home": "system status health checks status monitoring email server admin "
    "administration dashboard graphs trends memory disk",
    "error_reports": "errors error log logs debug bugs problems traceback support export",
    "backup_restore": "backup restore",
    "failed_work": "failed work jobs did not finish run again retry recover error stopped late",
    "emergency_sheet": "emergency access envelope breakglass break glass locked out lockout print",
    "scheduled_jobs": "scheduled jobs times schedule cron automatic nightly when does it run "
    "restart window reboot maintenance",
    "system_restart": "restart reboot",
    "owner_budget": "budget reserves reserve money where our money stands finances charts "
    "spending percent funded",
    "getting_started": "setup set up checklist first steps new start finish setting up",
    "welcome": "welcome new start",
    "faq": "faq questions answers",
    "who_can_do_what": "roles permissions access who can",
}


def _pages(user):
    groups = policy.roles_for(user).groups
    seen: set[str] = set()
    for _title, items in navigation.SECTIONS:
        for label, name, _icon, permission in items:
            if permission in (navigation.HUB, navigation.SECTION_HUB) or name in seen:
                continue
            if navigation.allowed(groups, permission):
                seen.add(name)
                yield label, name
    # D145: the pages that live only on a section's overview.
    for _section, _text, rows in navigation.SECTION_HUBS.values():
        for label, name, _icon, permission, _desc, _in_menu in rows:
            if name not in seen and navigation.allowed(groups, permission):
                seen.add(name)
                yield label, name
    for label, name, permission in EXTRA:
        if name not in seen and policy.can(user, permission):
            seen.add(name)
            yield label, name


def page_names(user) -> set[str]:
    """The URL names of the pages the user can open from a menu, a hub or the search."""
    names = {name.partition("?")[0] for _label, name in _pages(user)}
    return {name for name in names if features.url_name_enabled(name)}


@register("pages", "Pages", url_name="search")
def pages(user, q):
    out = []
    for label, name in _pages(user):
        base = name.partition("?")[0]
        if not features.url_name_enabled(base):
            continue
        # Each word on its own: "budget 2027" finds nothing here, "keys api" finds its page.
        if not all(contains(word, label, KEYWORDS.get(base, "")) for word in q.split()):
            continue
        try:
            url = reverse(base)
        except NoReverseMatch:
            continue
        if "?" in name:
            url += "?" + name.partition("?")[2]
        out.append(Result(title=label, url=url, detail="Page"))
    return out[:LIMIT]
