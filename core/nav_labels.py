"""Menu labels that depend on who reads them (walkthrough 0.53.0, WD-002 and
WD-007), kept beside the sidebar definition rather than inside it: the menu
entry, the page's <h1> and the breadcrumbs all read the same function, so the
label still equals the heading for every role (docs/glossary.md).

- The Settings hub (/board/setup/) is "Settings" for whoever has the
  association's settings on it (board; manager and auditor go straight to
  Community settings). Someone who has only site pieces there (a sysadmin:
  Branding, Demo data) reads "Site settings".
- Voting for someone who can read votes and results but never vote, answer
  or start one (manager, auditor) reads "Votes and results"; someone who has
  only surveys (a tenant) reads "Surveys" (WT-018, WD-006).
"""

from __future__ import annotations

from core import policy

SETTINGS = "Settings"
SITE_SETTINGS = "Site settings"
VOTING = "Voting"
SURVEYS = "Surveys"
VOTES_AND_RESULTS = "Votes and results"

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
    (manager, auditor). A view-only contact keeps the owners' "Voting"."""
    groups = _groups(who)
    return (
        bool(groups & policy.PRIVILEGED_GROUPS)
        and _allowed(groups, "vote.view")
        and not any(_allowed(groups, p) for p in _TAKES_PART)
    )


def voting_label(who) -> str:
    """The Voting list's name for this person: menu, heading and breadcrumbs."""
    groups = _groups(who)
    if not _allowed(groups, "vote.view") and _allowed(groups, "survey.view"):
        return SURVEYS
    if read_only_voting(groups):
        return VOTES_AND_RESULTS
    return VOTING


def apply(nav: dict, groups: frozenset[str]) -> None:
    """Rename the built menu's entries in place (core.navigation.build's
    sections; the tab bar holds the same entry dicts)."""
    for section in nav.get("sections", []):
        for item in section["items"]:
            name = item.get("name", "")
            if name == "settings_hub" and item["label"] == SETTINGS:
                item["label"] = settings_label(groups)
            elif name == "voting" and item["label"] == VOTING:
                item["label"] = voting_label(groups)
