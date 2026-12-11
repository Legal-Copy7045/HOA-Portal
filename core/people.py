"""People are shown by name, never by a number (owner's instruction).

Model ``__str__`` methods stay as ids on purpose: they reach logs and error
reports, which must not carry personal data. Pages use these helpers.
"""

from __future__ import annotations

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
        name = Person.objects.filter(user_id=user.pk).values_list("display_name", flat=True).first()
    name = name or NO_NAME
    user._display_name = name
    return name


def known_name(user) -> str:
    """The Person's display name, or "" for a login with no name on record:
    for greetings and "<first name> from your household", which read better
    without a name than with the neutral label (0.96.0 review BUG-003)."""
    name = display_name(user)
    return "" if name == NO_NAME else name
