"""Menu labels that depend on who reads them (walkthrough 0.53.0, WD-002 and
WD-007), kept beside the sidebar definition rather than inside it: the menu
entry, the page's <h1> and the breadcrumbs all read the same function, so the
label still equals the heading for every role (docs/glossary.md).

- The Settings hub (/board/setup/) is "Settings" for whoever has the
  association's settings on it (board; manager and auditor go straight to
  Community settings). Someone who has only site pieces there (a sysadmin:
  Branding, Demo data) reads "Site settings".
- The voting pages have one name for every reader (D-MENUS, owner
  2026-12-02, replacing "Voting", "Votes and results" and "Surveys"): the
  read view (/voting/) is "Votes and surveys" for owners, contacts, tenants,
  the manager and the auditor; the board's manage page (/voting/manage/) is
  "Votes and surveys" too (0.84.0). Binding votes and informal surveys stay
  separate kinds inside the pages. Someone who reads but never votes
  (manager, auditor) gets a read-only note on the page (read_only_voting).
"""

from __future__ import annotations

from core import policy

SETTINGS = "Settings"
SITE_SETTINGS = "Site settings"
VOTING = "Votes and surveys"
MANAGE_VOTING = "Votes and surveys"
# The phone tab bar's short form of VOTING (D-MENUS).
VOTING_TAB = "Votes"
SURVEYS = "Surveys"
# 0.78.0 (owner 2026-12-05): the board's side of a page owners also read had a
# "Manage …" label; 0.84.0 (owner 2026-12-08) dropped the prefix to save a line
# in the menu, so both sides share one name (a menu that draws both drops the
# Community twin, navigation._drop_board_tool_twins).
MANAGE_PAGES = {
    "announcements": ("Announcements", "Announcements", "announcement.publish"),
    "calendar": ("Calendar", "Calendar", "meeting.manage"),
    "documents": ("Documents", "Documents", "document.manage"),
    "resolutions": (
        "Resolutions and policies",
        "Resolutions and policies",
        "resolution.record",
    ),
}

# What makes the Settings hub the association's settings rather than the site's.
_ASSOCIATION_SETTINGS = ("community.manage_rules", "lot.view_all")
# Taking part in, or running, votes, elections and surveys.
_TAKES_PART = (
    "vote.cast",
    "vote.manage",
    "survey.respond",
    "survey.manage",
    "survey.committee_manage",
)


def _allowed(groups: frozenset[str], permission: str) -> bool:
    return bool(policy.PERMISSIONS[permission] & groups)


def _groups(who) -> frozenset[str]:
    if isinstance(who, frozenset | set):
        return frozenset(who)
    return policy.roles_for(who).groups


def settings_label(who) -> str:
    """ "Settings" or "Site settings" for a user (or their role groups)."""
    groups = _groups(who)
    if any(_allowed(groups, p) for p in _ASSOCIATION_SETTINGS):
        return SETTINGS
    return SITE_SETTINGS


def read_only_voting(who) -> bool:
    """Staff who read votes and results but never vote, answer or start one
    (manager, auditor). A view-only contact reads as an owner does."""
    groups = _groups(who)
    return (
        bool(groups & policy.PRIVILEGED_GROUPS)
        and _allowed(groups, "vote.view")
        and not any(_allowed(groups, p) for p in _TAKES_PART)
    )


def voting_label(who=None) -> str:
    """The voting list's name: menu, heading and breadcrumbs. One name for
    every role since D-MENUS (the argument is kept for the callers)."""
    return VOTING


def apply(nav: dict, groups: frozenset[str]) -> None:
    """Rename the built menu's entries in place (core.navigation.build's
    sections; the tab bar holds the same entry dicts)."""
    for section in nav.get("sections", []):
        for item in section["items"]:
            name = item.get("name", "")
            if name == "settings_hub" and item["label"] == SETTINGS:
                item["label"] = settings_label(groups)
            elif name == "voting":
                item["label"] = voting_label(groups)


def page_label(name: str, request) -> str:
    """A shared page's heading (the same name on the board's side, 0.84.0);
    menu label = heading either way."""
    plain, manage, permission = MANAGE_PAGES[name]
    user = getattr(request, "user", None)
    if (
        request is not None
        and request.GET.get("manage") == "1"
        and user is not None
        and user.is_authenticated
        and policy.can(user, permission)
    ):
        return manage
    return plain
