"""Step-by-step how-tos the help assistant guides people with (D-ASSISTANT-HOWTO, owner
2026-12-23: "I want him to know how to use the portal so he can guide people").

Short tasks written from ``docs/manual`` as plain text in ``community/howto_files/*.txt``: where
to go, what to press, in what order. The assistant finds them, the portal shows the steps word
for word with a button to the page (``community/assistant.py``); the AI never writes a step.

File format::

    side: home            (or board: hidden in a board member's homeowner view)
    where: Homeowner Mode
    ---
    ### A task
    for: agenda.send               the permission(s) that take the step, any of them
    page: board_agenda             the page's URL name, with an optional ?query
    feature: consents              optional: the switch it needs, besides the page's own
    words: other words people use  searched, never shown
    1. A numbered step with a [[Button or menu label]].
    A line of its own is a note.

Every ``[[label]]`` must be on a screen (``community/tests/test_howtos.py``), so the words are
flagged when the portal's change; the same tests fail when a menu page or a switch has no how-to.
"""

from __future__ import annotations

import itertools
import math
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from django.urls import NoReverseMatch, reverse
from django.utils.html import format_html, format_html_join
from django.utils.text import slugify

from core import features, navigation, policy

HERE = Path(__file__).resolve().parent / "howto_files"
LABEL = re.compile(r"\[\[([^\[\]\n]{1,80})\]\]")
_FIELD = re.compile(r"^(for|page|feature|words): (.+)$")
_STEP = re.compile(r"^\d{1,2}\. (.+)$")
KEY_CHARS = 40
MAX_SENT = 3  # to the AI with a how or where question, besides the passages; else MAX_OTHER
MAX_OTHER = 1


@dataclass(frozen=True)
class HowTo:
    key: str
    title: str
    side: str  # home or board
    where: str
    permissions: tuple[str, ...]
    page: str
    feature: str
    words: str
    body: str

    @property
    def labels(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(LABEL.findall(self.body)))

    @property
    def text(self) -> str:
        """The steps as they are searched, sent to the AI and shown."""
        return LABEL.sub(r"\1", self.body)

    @property
    def url(self) -> str:
        name, _, query = self.page.partition("?")
        try:
            return reverse(name) + (f"?{query}" if query else "")
        except NoReverseMatch:
            return ""


def _parse(name: str, text: str) -> list[HowTo]:
    head, sep, body = text.partition("\n---\n")
    if not sep:
        raise ValueError(f"how-tos {name}: no '---' after the header")
    meta = dict(line.split(": ", 1) for line in head.splitlines() if ": " in line)
    if meta.get("side") not in ("home", "board"):
        raise ValueError(f"how-tos {name}: side must be home or board")
    out = []
    for block in re.split(r"(?m)^### ", body)[1:]:
        title, _, rest = block.partition("\n")
        fields, lines = {}, []
        for line in rest.strip().splitlines():
            m = _FIELD.match(line) if not lines else None
            if m:
                fields[m.group(1)] = m.group(2).strip()
            elif line.strip():
                lines.append(line.strip())
        if not (fields.get("for") and fields.get("page") and lines):
            raise ValueError(f"how-to {title!r}: needs for, page and its steps")
        out.append(
            HowTo(
                key=slugify(title)[:KEY_CHARS].strip("-"),
                title=title.strip(),
                side=meta["side"],
                where=meta.get("where", ""),
                permissions=tuple(p.strip() for p in fields["for"].split(",")),
                page=fields["page"],
                feature=fields.get("feature", ""),
                words=fields.get("words", ""),
                body="\n".join(lines),
            )
        )
    return out


@cache
def all_howtos() -> tuple[HowTo, ...]:
    out: list[HowTo] = []
    for path in sorted(HERE.glob("*.txt")):
        out.extend(_parse(path.stem, path.read_text(encoding="utf-8")))
    return tuple(out)


def get(key: str) -> HowTo | None:
    return next((h for h in all_howtos() if h.key == key), None)


def open_to(howto: HowTo, user, request=None) -> bool:
    """Whether this person may take the step: its permission, its switch and its page's."""
    return (
        any(policy.can(user, p) for p in howto.permissions)
        # My items is for people with board or staff work: others sign from the email's link.
        and (
            howto.page != "my_items"
            or any(policy.can(user, p) for p in navigation.MY_ITEMS_PERMISSIONS)
        )
        and features.url_name_enabled(howto.page.partition("?")[0], request)
        and (not howto.feature or features.enabled(howto.feature, request))
        and bool(howto.url)
    )


def keys_for(user, request=None, *, board_view: bool) -> list[str]:
    """The how-tos this person's answers may use. The board's are left out of a board member's
    homeowner view, as the board's Help guide is. A committee member with no board or staff role
    has one view only, so the tasks a committee takes too (volunteers, inspections, signing,
    claims) are in it."""
    committee = not has_two_sides(user)
    return [
        h.key
        for h in all_howtos()
        if (board_view or h.side == "home" or (committee and _for_committees(h)))
        and open_to(h, user, request)
    ]


def _for_committees(howto: HowTo) -> bool:
    return any(policy.COMMITTEE_MEMBER in policy.PERMISSIONS[p] for p in howto.permissions)


@cache
def own_words() -> frozenset[str]:
    """The words of the how-tos and the page names, in lower case: the portal's, never a
    person's name (``assistant.scrub_unknown_names``)."""
    said = " ".join(f"{h.title} {h.words} {h.text}" for h in all_howtos())
    said += " ".join([*_menu_labels().values(), *PAGE_NAMES.values()])
    return frozenset(_WORD.findall(said.lower()))


def switches() -> tuple[str, ...]:
    """Every switch a how-to depends on, its page's included."""
    found = {h.feature for h in all_howtos() if h.feature}
    for h in all_howtos():
        name = h.page.partition("?")[0]
        found |= {features.BY_URL[name]} if name in features.BY_URL else set()
        found |= set(features.ANY_OF.get(name, ()))
    return tuple(sorted(found))


def split(text: str) -> list[tuple[str, list[str]]]:
    """The steps as ("ol", steps) and ("p", [line]) blocks, for the page to draw."""
    out: list[tuple[str, list[str]]] = []
    for line in text.splitlines():
        m = _STEP.match(line)
        if m and out and out[-1][0] == "ol":
            out[-1][1].append(m.group(1))
        elif m:
            out.append(("ol", [m.group(1)]))
        else:
            out.append(("p", [line]))
    return out


def marked(line: str) -> str:
    """One line for the page, escaped, with its button and menu names in bold."""
    parts = LABEL.split(line)  # plain, name, plain, name, ..., plain
    pairs = zip(parts[::2], [*parts[1::2], ""], strict=True)
    return format_html_join(
        "",
        "{}{}",
        ((plain, format_html("<strong>{}</strong>", b) if b else "") for plain, b in pairs),
    )


def board_side_name(user) -> str:
    """What this login's working side is called ("Board Mode", "Committee Mode")."""
    return f"{navigation.mode_name(policy.roles_for(user).groups)} Mode"


def has_two_sides(user) -> bool:
    """A login with the Homeowner and Board switch (``core.navigation``)."""
    return navigation.has_toggle(policy.roles_for(user).groups)


# --- Finding the right one -------------------------------------------------------------------

# "How do I...", "where can I...", "walk me through...": what the how-tos are for.
ASKS_HOW = re.compile(
    r"\b(?:how (?:do|can|to|would|should|does|might)|where (?:do|can|is|are|would|to)|where's|"
    r"walk me|show me|steps?|guide me|help me|teach me|what do i (?:press|click|do)|"
    r"which (?:page|button|menu)|way to|"
    # "I need to", never "do I need to": that asks about a rule or a date.
    r"(?<!do )(?<!did )(?<!should )i(?: want| need| would like|'d like) to)\b",
    re.I,
)
_WORD = re.compile(r"[a-z0-9]+")
_ENDING = re.compile(r"(?:ations?|ments?|ings?|ed|es|s|e|y|ies)$")
TITLE_WEIGHT, TEXT_WEIGHT, EXTRA_WEIGHT = 3.0, 1.0, 0.3
# How much of what was asked the title and search words must cover before a how-to is offered.
COVERS = 0.45


def asks_how(question: str) -> bool:
    return bool(ASKS_HOW.search((question or "").replace("\u2019", "'")))


def _root(word: str) -> str:
    """ "votes", "voting" and "vote" alike; never shorter than three letters."""
    cut = _ENDING.sub("", word)
    return (cut if len(cut) >= 3 else word)[:7]


def _roots(text: str) -> frozenset[str]:
    return frozenset(_root(w) for w in _WORD.findall(text.lower()))


def _pairs(words: list[str]) -> set[tuple[str, str]]:
    """Words side by side ("written consent"): two that belong together say more."""
    roots = [_root(w) for w in words]
    return set(itertools.pairwise(roots))


@cache
def _index() -> tuple[dict[str, tuple[frozenset[str], frozenset[str]]], dict[str, float]]:
    """Each how-to's title and body words, and how telling each word is across them all."""
    rows = {h.key: (_roots(f"{h.title} {h.words}"), _roots(h.text)) for h in all_howtos()}
    seen: dict[str, int] = {}
    for title, body in rows.values():
        for word in title | body:
            seen[word] = seen.get(word, 0) + 1
    return rows, {w: math.log(1 + len(rows) / n) for w, n in seen.items()}


def search(words: list[str], keys: list[str], *, extra: list[str] = (), limit: int) -> list[HowTo]:
    """The how-tos among ``keys`` that fit the question's ``words`` best, rare words counting
    most. ``extra``: other words for the same things, which count for little. Read from the files
    in memory: no table, no AI."""
    rows, telling = _index()
    asked = {_root(w) for w in words}
    also = {_root(w) for w in extra} - asked
    if not asked:
        return []
    most = max(telling.values(), default=1.0)
    whole = sum(telling.get(w, most) for w in asked)
    found = []
    for n, key in enumerate(keys):
        title, body = rows[key]
        covered = sum(telling[w] for w in asked & title)
        covered += EXTRA_WEIGHT * sum(telling[w] for w in also & title)
        if covered < COVERS * whole:
            continue
        score = TITLE_WEIGHT * covered + TEXT_WEIGHT * sum(telling[w] for w in asked & body)
        howto = get(key)
        beside = _pairs(_WORD.findall(howto.title.lower())) | _pairs(
            _WORD.findall(howto.words.lower())
        )
        score += TITLE_WEIGHT * len(_pairs(words) & beside)
        found.append((-score, n, key))
    return [get(key) for _score, _n, key in sorted(found)[:limit]]


# Pages no menu or overview lists, by the name their own link or heading has.
PAGE_NAMES = {
    "agenda_decisions": "Decisions waiting for you",
    "assistant_asked": "What people asked",
    "base_calendar": "Base calendar",
    "community_guide": "Community guide",
    "error_reports": "Error reports",
    "helper_insights": "Helper insights",
    "incidents": "Incidents",
    "interfund_loans": "Loans between funds",
    "my_profile": "My profile",
    "my_signature": "My signature",
    "payment_slips": "Payment slips",
    "petty_cash": "Petty cash",
    "print_mail_choice": "Print and mail service",
    "reconcile": "Reconcile a bank statement",
    "record_payments": "Record payments",
    "register_import": "Import homes and owners",
    "signature_verify": "Verify a signed document",
}


@cache
def _menu_labels() -> dict[str, str]:
    """Each page's name in the menu, by its URL name (with any query)."""
    from ledger.finance_overview import CARDS

    rows = [r for _title, items in navigation.SECTIONS for r in items]
    rows += [r for hub in navigation.SECTION_HUBS.values() for r in hub[2]]
    rows += [r for hub in navigation.HUBS.values() for r in hub]
    out: dict[str, str] = {}
    for row in rows:
        out.setdefault(row[1], row[0])
    for card in CARDS:
        out.setdefault(card.url_name, card.label)
    return out


def button(howto: HowTo) -> tuple[str, str]:
    """(label, address) of the button to the how-to's page."""
    names = _menu_labels()
    name = howto.page.partition("?")[0]
    label = names.get(howto.page) or names.get(name) or PAGE_NAMES.get(name)
    return (f"Open {label}" if label else "Open the page"), howto.url
