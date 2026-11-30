"""The print-and-mail choices compared, for the board's "Print and mail
service" page (owner 2026-11-30: "give the pros and cons of each ... in regards
to what features are available and the ability to auto post costs depending on
what's being sent").

All of the comparison lives here, as data, so it is tested and easy to update.
It says what each service can do and how a mailing's cost reaches the books;
prices are never written here as fact: PostGrid's come from the board's price
rules (``print_mail.*``), DocuPost and Click2Mail quote at send time.

Sources (last reviewed 2026-11-30): PostGrid's API reference
(postgrid.readme.io: letters, tracking, carrier tracking) and published
prices; DocuPost's API reference v2.0.0 (api.docupost.com/openapi.yaml);
Click2Mail's MOL Pro REST API documentation (developers.click2mail.com),
read from search results only.
"""

from __future__ import annotations

from dataclasses import dataclass, field

LAST_REVIEWED = "2026-11-30"

SELF, POSTGRID, DOCUPOST, CLICK2MAIL = "self", "postgrid", "docupost", "click2mail"

# How a mailing's cost reaches the books.
EXACT = "exact"
ESTIMATE = "estimate"
BY_HAND = "by_hand"
COST_WORDS = {
    EXACT: "Exact cost posted automatically",
    ESTIMATE: "Estimated from the price table; check against the monthly bill",
    BY_HAND: "Not tracked: enter the postage by hand",
}

# The kinds of mailing the cost table covers (rows).
MAILING_KINDS = (
    ("regular_notice", "Regular notice (budget, meeting)"),
    ("collection_regular", "Collection notice, regular mail"),
    ("collection_certified", "Collection notice, certified with return receipt"),
    ("owner_statement", "Owner statement"),
)

# Yes / no / partly, shown as words.
YES, NO, PARTLY = "yes", "no", "partly"


@dataclass(frozen=True)
class Choice:
    key: str
    name: str
    selectable: bool
    summary: str
    can_do: tuple[tuple[str, str, str], ...]  # (feature, yes/no/partly, note)
    costs: dict[str, str]  # mailing kind -> EXACT / ESTIMATE / BY_HAND
    owner_charge: str  # how a collection notice's cost can go on the owner's account
    pros: tuple[str, ...]
    cons: tuple[str, ...]
    prices: str  # where the prices come from (never a figure stated as fact)
    credential: str = ""  # the Keys and connections service key, if any
    not_yet: str = ""
    extra: dict = field(default_factory=dict)


def _all(value: str) -> dict[str, str]:
    return {kind: value for kind, _label in MAILING_KINDS}


CHOICES: tuple[Choice, ...] = (
    Choice(
        key=SELF,
        name="Print it yourself",
        selectable=True,
        summary="The portal makes the letters, envelopes and labels with the USPS barcode; "
        "someone prints, stuffs and posts them.",
        can_do=(
            ("Regular First-Class", YES, "You post them."),
            ("Certified", PARTLY, "At the post office, by hand."),
            ("Certified with electronic return receipt", PARTLY, "At the post office, by hand."),
            ("USPS tracking events", YES, "With the USPS barcode and Informed Visibility."),
            ("Address check", NO, ""),
            ("Test mode", NO, "Nothing is sent until you post it."),
            ("Price quote before sending", NO, ""),
            ("Actual cost reported", NO, ""),
            ("Account balance shown", NO, ""),
            ("Pay as you go, no minimum", YES, "Postage only."),
        ),
        costs=_all(BY_HAND),
        owner_charge="Only by hand: enter the postage paid on the collection case (with the "
        "board's rule and its citation).",
        pros=(
            "No outside service sees owners' names and addresses.",
            "No account to open or fund.",
        ),
        cons=(
            "Someone has to print, stuff, post and record each mailing.",
            "Certified mail means a trip to the post office.",
            "Postage is entered by hand, so nothing reaches the books automatically.",
        ),
        prices="Postage at the post office.",
    ),
    Choice(
        key=POSTGRID,
        name="PostGrid",
        selectable=True,
        summary="Prints and mails each letter, adds its own address page and USPS barcode.",
        can_do=(
            ("Regular First-Class", YES, ""),
            ("Certified", YES, ""),
            ("Certified with electronic return receipt", YES, "No receipt file through the API."),
            ("USPS tracking events", YES, "Scanned, out for delivery, returned to sender."),
            ("Address check", YES, "PostGrid verifies addresses sent with a live key."),
            ("Test mode", YES, "A test key mails nothing."),
            ("Price quote before sending", NO, "Its API has no prices."),
            ("Actual cost reported", NO, "Orders carry no price; only the monthly bill."),
            ("Account balance shown", NO, "Billed to a card or bank account."),
            ("Pay as you go, no minimum", YES, "Free plan up to 500 letters a month."),
        ),
        costs=_all(ESTIMATE),
        owner_charge="Automatically when sent, at the estimated price (with the board's rule "
        "and its citation).",
        pros=(
            "The lowest certified price we found among services that publish one.",
            "Detailed USPS tracking, including letters returned to sender.",
            "A test key that mails nothing.",
        ),
        cons=(
            "No price or balance in its API: costs are estimates from the price table, to be "
            "checked against PostGrid's monthly bill.",
            "A collection notice's cost charged to the owner is the estimate, not the bill.",
        ),
        prices="From the board's price table (Community settings, Print and mail service).",
        credential="postgrid",
    ),
    Choice(
        key=DOCUPOST,
        name="DocuPost",
        selectable=True,
        summary="Prints and mails each letter from a prepaid balance; quotes the exact price "
        "before sending and reports what each letter cost.",
        can_do=(
            ("Regular First-Class", YES, ""),
            ("Certified", YES, ""),
            (
                "Certified with electronic return receipt",
                YES,
                "No receipt file through the API; the tracking number is shown.",
            ),
            ("USPS tracking events", PARTLY, "Being printed, in the mail, delivered."),
            ("Address check", NO, "Not in its API."),
            ("Test mode", YES, "Sandbox Mode, switched in DocuPost: mails and bills nothing."),
            ("Price quote before sending", YES, "The exact price, shown before you confirm."),
            ("Actual cost reported", YES, "Each letter's cost once accepted."),
            ("Account balance shown", YES, "With a low-balance reminder."),
            ("Pay as you go, no minimum", YES, "A prepaid balance you top up."),
        ),
        costs=_all(EXACT),
        owner_charge="Automatically once DocuPost accepts it, at the exact cost (with the "
        "board's rule and its citation).",
        pros=(
            "The exact price before you send, and the exact cost in the books afterwards: "
            "nothing to check against a bill.",
            "The prepaid balance is shown, and sending is refused if it would not cover the price.",
        ),
        cons=(
            "A higher certified price than PostGrid in the prices we found.",
            "Letters are sent as the letter's words (HTML), so the portal's letterhead logo "
            "is not printed; very long letters must be printed yourself.",
            "Less detailed tracking; no address check.",
            "The balance has to be topped up in DocuPost.",
        ),
        prices="Quoted live by DocuPost when you send.",
        credential="docupost",
    ),
    Choice(
        key=CLICK2MAIL,
        name="Click2Mail",
        selectable=False,
        summary="A long-standing USPS mailing partner with a REST API and a prepaid credit "
        "balance.",
        can_do=(
            ("Regular First-Class", YES, ""),
            ("Certified", YES, ""),
            (
                "Certified with electronic return receipt",
                YES,
                "The signed electronic receipt comes back as a file.",
            ),
            ("USPS tracking events", YES, "Intelligent Mail tracking, updated daily."),
            ("Address check", YES, "CASS address checking."),
            ("Test mode", YES, "A separate staging account that never mails."),
            ("Price quote before sending", YES, "A cost estimate for each job."),
            ("Actual cost reported", PARTLY, "Per job, as billed."),
            ("Account balance shown", YES, "Its credit balance."),
            ("Pay as you go, no minimum", YES, ""),
        ),
        costs={
            "regular_notice": ESTIMATE,
            "collection_regular": ESTIMATE,
            "collection_certified": ESTIMATE,
            "owner_statement": ESTIMATE,
        },
        owner_charge="Planned: at the job's cost estimate (with the board's rule and its "
        "citation).",
        pros=(
            "The signed certified-mail receipt as a file, useful as proof of notice.",
            "Address checking and Intelligent Mail tracking.",
        ),
        cons=(
            "Its API signs in with the account's username and password rather than a key.",
            "Its single-letter prices were not published where we looked.",
            "Not built yet.",
        ),
        prices="Quoted by Click2Mail when you send (planned).",
        not_yet="Coming after 0.55.0: not selectable yet.",
    ),
)

BY_KEY = {c.key: c for c in CHOICES}
SELECTABLE = tuple(c.key for c in CHOICES if c.selectable)


def cost_table() -> list[dict]:
    """Rows = kinds of mailing, one cell per choice, in words."""
    return [
        {
            "label": label,
            "cells": [
                {
                    "choice": c.key,
                    "name": c.name,
                    "how": c.costs[kind],
                    "words": COST_WORDS[c.costs[kind]],
                }
                for c in CHOICES
            ],
        }
        for kind, label in MAILING_KINDS
    ]
