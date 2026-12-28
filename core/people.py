"""People are shown by name, never by a number (owner's instruction).

Model ``__str__`` methods stay as ids on purpose: they reach logs and error
reports, which must not carry personal data. Pages use these helpers.
"""

from __future__ import annotations

from core import request_cache

NO_NAME = "Account holder (no name on record)"


def display_name(user) -> str:
    """The community name of a login: the Person's display name, else a
    neutral label (0.96.0, owner: a login with no person record, such as one
    made on the server, never shows any part of its email), never an id."""
    if user is None or not getattr(user, "pk", None):
        return ""
    cached = getattr(user, "_display_name", None)
    if cached is not None:
        return cached
    from community.models import Person
    from core.scoping import system_access

    with system_access("display name"):
        if request_cache.active():
            # A page names many people: everybody's name in one read (D-SPEED-SHARED).
            name = request_cache.remember(
                "people.display_names",
                lambda: dict(
                    Person.objects.filter(user__isnull=False).values_list("user_id", "display_name")
                ),
            ).get(user.pk)
        else:
            name = (
                Person.objects.filter(user_id=user.pk)
                .values_list("display_name", flat=True)
                .first()
            )
    name = name or NO_NAME
    user._display_name = name
    return name


def known_name(user) -> str:
    """The Person's display name, or "" for a login with no name on record:
    for greetings and "<first name> from your household", which read better
    without a name than with the neutral label (0.96.0 review BUG-003)."""
    name = display_name(user)
    return "" if name == NO_NAME else name


def _name_shared(name: str) -> bool:
    from community.models import Person
    from core.scoping import system_access

    with system_access("audit name"):
        return (
            Person.objects.filter(display_name__iexact=name, user__isnull=False)
            .values("user_id")
            .distinct()
            .count()
            > 1
        )


def audit_name(user) -> str:
    """Who did something, on audit and approval pages (board, staff and
    sysadmins only): the community name, told apart where it alone is not
    enough (0.93.0 review EXP-001, 0.96.0 review BUG-003; owner 2026-12-12).
    A name two logins share adds the login's email; a login with no name on
    record adds its login number, never any part of its email (0.96.0)."""
    if user is None or not getattr(user, "pk", None):
        return ""
    cached = getattr(user, "_audit_name", None)
    if cached is not None:
        return cached
    name = display_name(user)
    if name == NO_NAME:
        name = f"{NO_NAME} (login #{user.pk})"
    elif _name_shared(name) and getattr(user, "email", ""):
        name = f"{name} ({user.email})"
    user._audit_name = name
    return name
