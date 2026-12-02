"""The print-and-mail choices compared, for the board's "Print and mail
service" page: one matrix, a column per option and a row per thing that
matters (owner 2026-12-02, replacing the earlier cards of pros and cons).

All of the comparison lives here, as data, so it is tested and easy to update.
Prices are never written here as fact: PostGrid's and Click2Mail's come from
the board's price rules (``print_mail.*``), shown as "Your price table: $X";
DocuPost quotes at send time. Whether a service is set up on this portal
(Not set up / Test mode / Live) is worked out when the page is shown.

Sources (last reviewed 2026-11-30; Click2Mail 2026-12-02, when it was
built): PostGrid's API reference (postgrid.readme.io: letters, tracking,
carrier tracking) and published prices; DocuPost's API reference v2.0.0
(api.docupost.com/openapi.yaml); Click2Mail's MOL Pro REST API documentation
(developers.click2mail.com; the details the portal relies on are listed in
comms/click2mail.py).
"""

from __future__ import annotations

from dataclasses import dataclass

LAST_REVIEWED = "2026-12-02"

SELF, POSTGRID, DOCUPOST, CLICK2MAIL = "self", "postgrid", "docupost", "click2mail"

# A cell's mark, always shown with words (never colour alone).
YES, NO, PARTLY, INFO = "yes", "no", "partly", "info"
MARK_WORDS = {YES: "Yes", NO: "No", PARTLY: "Partly", INFO: ""}

# Price placeholders filled from the board's price rules when the page is shown.
PRICE_LETTER = "{letter}"
PRICE_CERTIFIED = "{certified}"
PRICE_RECEIPT = "{receipt}"

# The rows, in order: (key, label).
ROWS = (
    ("regular", "Regular First-Class letter"),
    ("certified", "Certified mail"),
    ("receipt", "Certified with electronic return receipt"),
    ("print", "Colour and both sides"),
    ("tracking", "Tracking (Intelligent Mail, certified)"),
    ("returned", "Letters returned to sender"),
    ("test_mode", "Test or staging mode"),
    ("costs", "How costs are recorded"),
    ("login", "Sign-in the service needs"),
)
ROW_KEYS = tuple(key for key, _label in ROWS)


@dataclass(frozen=True)
class Choice:
    key: str
    name: str
    selectable: bool
    cells: dict[str, tuple[str, str]]  # row key -> (mark, words)
    credential: str = ""  # the Keys and connections service key, if any
    estimated: bool = False  # costs from the board's price table


CHOICES: tuple[Choice, ...] = (
    Choice(
        key=SELF,
        name="Print and mail it yourself",
        selectable=True,
        cells={
            "regular": (YES, "Postage at the post office"),
            "certified": (PARTLY, "At the post office, by hand"),
            "receipt": (PARTLY, "At the post office, by hand"),
            "print": (YES, "Your own printer"),
            "tracking": (PARTLY, "USPS barcode; scans with a USPS tracking login"),
            "returned": (PARTLY, "Comes back to the association; nothing recorded"),
            "test_mode": (NO, "Nothing is sent until you post it"),
            "costs": (NO, "Postage entered by hand"),
            "login": (INFO, "None"),
        },
    ),
    Choice(
        key=POSTGRID,
        name="PostGrid",
        selectable=True,
        credential="postgrid",
        estimated=True,
        cells={
            "regular": (YES, PRICE_LETTER),
            "certified": (YES, PRICE_CERTIFIED),
            "receipt": (YES, PRICE_RECEIPT),
            "print": (PARTLY, "Black and white; both sides on request"),
            "tracking": (YES, "Intelligent Mail scans and certified tracking"),
            "returned": (YES, "Reported; a My items reminder to check the address"),
            "test_mode": (YES, "A test key mails nothing"),
            "costs": (PARTLY, "Estimate from your price table; check the monthly bill"),
            "login": (INFO, "API key"),
        },
    ),
    Choice(
        key=DOCUPOST,
        name="DocuPost",
        selectable=True,
        credential="docupost",
        cells={
            "regular": (YES, "Exact price quoted by DocuPost before sending"),
            "certified": (YES, "Exact price quoted before sending"),
            "receipt": (YES, "Exact price quoted before sending"),
            "print": (PARTLY, "Both sides on request; the letter's words only, no logo"),
            "tracking": (PARTLY, "Printing, in the mail, delivered; certified number"),
            "returned": (NO, "Not reported; a letter not sent is a My item"),
            "test_mode": (YES, "Sandbox Mode, switched in DocuPost"),
            "costs": (YES, "Actual cost DocuPost charged, from a prepaid balance"),
            "login": (INFO, "API token"),
        },
    ),
    Choice(
        key=CLICK2MAIL,
        name="Click2Mail",
        selectable=True,
        credential="click2mail",
        estimated=True,
        cells={
            "regular": (YES, PRICE_LETTER),
            "certified": (YES, PRICE_CERTIFIED),
            "receipt": (YES, PRICE_RECEIPT),
            "print": (PARTLY, "Black and white; both sides on request"),
            "tracking": (YES, "Intelligent Mail scans and certified tracking"),
            "returned": (YES, "Reported; a My items reminder to check the address"),
            "test_mode": (YES, "A separate staging site that never mails"),
            "costs": (PARTLY, "Estimate from your price table; check the statement"),
            "login": (INFO, "User name and password"),
        },
    ),
)

BY_KEY = {c.key: c for c in CHOICES}
SELECTABLE = tuple(c.key for c in CHOICES if c.selectable)


def _price_words(cents: int, *, extra: bool = False) -> str:
    from core.money import format_cents

    if not cents:
        return "Your price table: not set"
    return f"Your price table: {'+' if extra else ''}{format_cents(cents)}"


def matrix(prices: dict[str, int]) -> list[dict]:
    """Rows of the comparison, each with one cell per choice (mark, its
    words, and the words to show). ``prices``: letter, certified and receipt
    cents from the board's price rules."""
    fill = {
        PRICE_LETTER: _price_words(prices.get("letter", 0)),
        PRICE_CERTIFIED: _price_words(prices.get("certified", 0), extra=True),
        PRICE_RECEIPT: _price_words(prices.get("receipt", 0), extra=True),
    }
    out = []
    for key, label in ROWS:
        cells = []
        for c in CHOICES:
            mark, words = c.cells[key]
            cells.append(
                {
                    "choice": c.key,
                    "name": c.name,
                    "mark": mark,
                    "mark_words": MARK_WORDS[mark],
                    "words": fill.get(words, words),
                }
            )
        out.append({"key": key, "label": label, "cells": cells})
    return out


def recommendation(states: dict[str, str], current: str) -> str:
    """One line derived from what is set up here, or "" when there is
    nothing to say. ``states``: choice key -> "none" / "test" / "live" /
    "set" for the services with a login."""
    ready = [BY_KEY[k].name for k, state in states.items() if state != "none"]
    names = {c.key: c.name for c in CHOICES}
    if current != SELF and states.get(current) == "none":
        return (
            f"The current choice, {names[current]}, is not set up yet: letters cannot be sent "
            "through it until its sign-in is entered on Keys and connections."
        )
    if not ready:
        return "No service is set up yet, so letters are printed and mailed here."
    if len(ready) == 1:
        return f"Only {ready[0]} is set up on this portal."
    return ""
