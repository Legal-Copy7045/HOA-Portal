"""Who takes the manager's work when no manager serves (owner 2026-12-08,
0.88.0): "If there's no manager, all Manager activities should default to all
board members."

The manager's work reaches people three ways, and each asks here:

* My items and dashboards: almost every manager step is a permission the
  board holds too (``core.policy``: BOARD and MANAGER), so those items already
  reach every board member who may take them. The few to-dos given to one
  role only (the ARC completeness check, WD-BOARD-029) ask
  :func:`manager_serving` and go to the board when it is False.
* Emails: staff notices are addressed by permission (board and manager
  alike), never to the manager alone, so with no manager they reach the
  board members; recused board members are left out as before.
* Words: the stage tracker's "Next:" line ("The manager: issue the
  certificate") goes through :func:`who_words`, which names the board when no
  manager serves.

Presentation and routing only, never a permission: the manager still never
decides, and board members already may take every step the manager may.
"""

from __future__ import annotations

# Leading words of a "Next:" line that name the manager, and what they say
# when no manager serves. Longest first: "The manager or a board member"
# must not be read as "The manager".
_NO_MANAGER_WORDS = (
    ("The manager or a board member", "A board member"),
    ("The board or manager", "The board"),
    ("The board or the manager", "The board"),
    ("The treasurer or manager", "The treasurer or another board member"),
    ("The manager", "The board"),
)


def manager_serving() -> bool:
    """Whether a community manager with an active login serves now (an open
    manager role assignment). Kept for the request (one query per page)."""
    from community.models import RoleAssignment
    from core import policy, request_cache
    from core.scoping import system_access

    def read() -> bool:
        with system_access("who does the manager's work"):
            return (
                RoleAssignment.objects.active()
                .filter(
                    role=policy.MANAGER,
                    person__user__isnull=False,
                    person__user__is_active=True,
                )
                .exists()
            )

    return request_cache.remember("core.manager_serving", read)


def who_words(text: str) -> str:
    """A "Next:" line with the manager named: the same line naming the board
    when no manager serves; any other text unchanged."""
    if not text or "anager" not in text:
        return text
    for words, instead in _NO_MANAGER_WORDS:
        if text.startswith(words) and text[len(words) : len(words) + 1] in ("", ":", " ", ","):
            if manager_serving():
                return text
            return instead + text[len(words) :]
    return text


def who_must_act(permission: str, obj=None) -> list:
    """The active logins who must act on ``obj`` with ``permission``: everyone
    holding it (the board and, when one serves, the manager: so with no
    manager the board members alone), less anyone whose own matter it is
    (D65). Logins the elevation guard holds back (D164) are kept, as the
    staff thread emails keep them: the email backend swaps their mail for its
    notice."""
    from accounts.models import User
    from core import conflicts, elevation, policy

    out = []
    for user in User.objects.filter(is_active=True).order_by("pk"):
        if not (policy.can(user, permission) or elevation.role_could(user, permission)):
            continue
        if obj is not None and conflicts.is_own(user, obj):
            continue
        out.append(user)
    return out


def tell_who_must_act(
    permission: str,
    obj,
    *,
    subject: str,
    lines: list[str],
    link: str,
    area: str,
    due=None,
    exclude=None,
) -> int:
    """A "[Board]" notice to :func:`who_must_act` (digests respected, D133):
    what arrived, what to do and the link; no personal data in the subject.
    Sent after the current transaction commits; never to ``exclude`` (the
    person who just acted). Returns how many."""
    from django.conf import settings

    from comms.notify import send_update

    skip = getattr(exclude, "pk", None)
    emails = {u.email for u in who_must_act(permission, obj) if u.email and u.pk != skip}
    if not emails:
        return 0
    url = f"{settings.PORTAL_BASE_URL}{link}"
    body = "\n\n".join([*lines, url, f"-- \n{settings.SITE_NAME}"])
    send_update(emails, subject=subject, body=body, link=link, board=True, area=area, due=due)
    return len(emails)
