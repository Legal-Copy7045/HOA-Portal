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
    covers: A task; Another task   for a whole job: the how-tos for its parts, in working order
    1. A numbered step with a [[Button or menu label]].
    A line of its own is a note.

Every ``[[label]]`` must be on a screen (``community/tests/test_howtos.py``), so the words are
flagged when the portal's change; the same tests fail when a menu page or a switch has no how-to.
"""

from __future__ import annotations

import difflib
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
_FIELD = re.compile(r"^(for|page|feature|words|covers): (.+)$")
_STEP = re.compile(r"^\d{1,2}\. (.+)$")
KEY_CHARS = 40
MAX_PICKED = 4  # how-tos in one answer
MAX_SEARCHED = 5  # looked at when searching by words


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
    covers: tuple[str, ...] = ()  # keys of its parts' how-tos, in the order the work is done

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


def _key(title: str) -> str:
    return slugify(title)[:KEY_CHARS].strip("-")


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
                key=_key(title),
                title=title.strip(),
                side=meta["side"],
                where=meta.get("where", ""),
                permissions=tuple(p.strip() for p in fields["for"].split(",")),
                page=fields["page"],
                feature=fields.get("feature", ""),
                words=fields.get("words", ""),
                body="\n".join(lines),
                covers=tuple(_key(t) for t in fields.get("covers", "").split(";") if t.strip()),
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
        and in_use(howto, request)
    )


# Switches whose buttons My account hides while no payment can be taken (no usable key).
PAY_ONLINE = ("online_payments", "autopay")
# Their own steps for ending automatic payments then: the button My account shows instead
# (payments/hub.py ``ending``).
END_AUTOPAY = "turn-off-automatic-payments"


def in_use(howto: HowTo, request=None) -> bool:
    """Whether its switch and its page's are on, whoever asks."""
    from payments.services import online_payments_enabled

    if (
        howto.feature in PAY_ONLINE
        and howto.page == "my_account"
        and not online_payments_enabled(request)
    ):
        return False
    if howto.key == END_AUTOPAY and (
        online_payments_enabled(request) and features.enabled("autopay", request)
    ):
        return False
    return (
        features.url_name_enabled(howto.page.partition("?")[0], request)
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


def may_take(user) -> list[str]:
    """The permissions behind the how-tos that this person holds now (the board can change
    some of them on Board permissions)."""
    return sorted(
        {p for h in all_howtos() for p in h.permissions if policy.can(user, p)}
        | {p for p in navigation.MY_ITEMS_PERMISSIONS if policy.can(user, p)}
    )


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
    r"\b(?:how (?:do|can|to|would|should|does|might)|"
    r"where (?:do|does|can|is|are|would|to)|where'?s|walk me|show me|steps?|guide me|help me|"
    r"teach me|what do i (?:press|click|do|need to do|have to do)|which (?:page|button|menu)|"
    r"way to|process (?:for|to)|"
    # "I need to", never "do I need to": that asks about a rule or a date.
    r"(?<!do )(?<!did )(?<!should )i(?: want| need| would like|'d like) to)\b",
    re.I,
)
_WORD = re.compile(r"[a-z0-9]+")
# "Log in" as signing in: never "log in a payment" or "the activity log on my phone".
LOG_IN = re.compile(
    r"\blog(?:ged|ging)? (?:back )?into(?= (?:the|my|our|this) (?:portal|site|website|account)\b)"
    r"|(?:(?<=\bto )|(?<=\bi )|(?<=\bwe )|(?<=\bthey )|(?<=\bcannot )|(?<=\bcan['\u2019]t ))login\b"
    r"|(?<!audit )(?<!activity )\blog(?:ged|ging)? (?:back )?(?:in|on)\b"
    r"(?=\s*(?:$|[^\w\s])|\s+(?:to|with|without|because|again|anymore|and|or|if|when|as|after|"
    r"since|the (?:portal|site|website))\b)",
    re.I,
)
LOG_OUT = re.compile(r"\blog(?:ged|ging)?[ -]?(?:me )?(?:out|off)(?![\w-])", re.I)
_ENDING = re.compile(r"(?:ations?|ments?|ings?|ed|es|s|e|y|ies)$")
TITLE_WEIGHT, NAME_WEIGHT, TEXT_WEIGHT, EXTRA_WEIGHT = 3.0, 1.0, 1.0, 0.3
# How much of what was asked the title and search words must cover for a how-to to be offered.
COVERS = 0.45
# When no how-to covers that much (the question tells a story: "cars speed down my street, how do I
# get it on the next meeting's agenda"), the best one is still offered if it shares two of the
# words asked and this much of the question.
CLOSE = 0.25
# Words of the asking, not of the task (owner's question 2026-12-23: "How do I process an invoice
# from a vendor that isn't in the portal?" found nothing).
_YEAR = re.compile(r"20\d\d")
FILLER = frozenset(
    """process processing handle handling deal dealing go going get getting got make making do
    put start finish step steps guide walk page system website site app thing things way
    someone somebody anyone people person one ones new currently yet already still
    just really actually best right correct proper properly first last every everyone
    isn aren wasn weren don doesn didn haven hadn can couldn won wouldn shouldn t s re ve ll d
    im ive id dont doesnt isnt arent cant wont havent didnt whats hows wheres
    hi hello hey thanks thank duncan acorn mine own use used using let lets m d us place press click
    show january february march april may june july august september october november december
    monday tuesday wednesday thursday friday saturday sunday""".split()  # noqa: SIM905
)
# Everyday words and the how-tos' own word for the same thing: as good as the word itself.
SAME = {
    "bill": "invoice", "bills": "invoice", "invoiced": "invoice",
    "company": "vendor", "companies": "vendor", "contractor": "vendor", "contractors": "vendor",
    "supplier": "vendor", "suppliers": "vendor", "business": "vendor", "landscaper": "vendor",
    "plumber": "vendor", "electrician": "vendor", "plow": "vendor", "handyman": "vendor",
    "hire": "vendor", "hiring": "vendor", "register": "add", "onboard": "add",
    "create": "add", "enter": "add", "input": "add", "log": "record", "submit": "enter",
    "dues": "charge assessment", "raise": "increase change",
    "behind": "overdue", "hasn": "overdue", "hasnt": "overdue", "late": "overdue",
    "chase": "overdue", "owes": "overdue",
    "delinquent": "overdue", "unpaid": "overdue", "arrears": "overdue",
    "organize": "schedule", "organise": "schedule", "hold": "schedule", "arrange": "schedule",
    "sold": "sale", "sells": "sale", "selling": "sale", "buyer": "owner", "bought": "sale",
    "homeowner": "owner", "homeowners": "owner", "resident": "owner", "residents": "owner",
    "house": "home", "property": "home", "resigned": "remove", "replace": "remove add",
    "reimburse": "paid back", "reimbursed": "paid back", "reimbursement": "paid back",
    "reconcile": "match bank", "reconciling": "match bank", "repair": "work order",
    "fix": "correct", "mistake": "correct", "wrong": "correct", "cancel": "void",
    "paid": "pay", "pay": "paid", "decision": "decide", "fence": "arc", "shed": "arc",
    "deck": "arc", "bylaws": "amendment",
    "mail": "letter", "post": "letter", "neighbour": "neighbor", "cheque": "check",
}  # fmt: skip
_TYPO = 0.8  # how alike a misspelled word must be to one of the how-tos' own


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


@cache
def _vocabulary() -> tuple[str, ...]:
    """The how-tos' own words, for a misspelled one."""
    said = " ".join(f"{h.title} {h.words}" for h in all_howtos())
    return tuple(sorted({w for w in _WORD.findall(said.lower()) if len(w) >= 4}))


def _spelled(word: str) -> str:
    """The how-tos' word a misspelled one stands for ("invioce"), else the word itself."""
    if len(word) < 4 or word in SAME or _root(word) in _index()[1]:
        return word
    known = [w for w in (*_vocabulary(), *SAME) if w[0] == word[0]]
    near = difflib.get_close_matches(word, known, n=1, cutoff=_TYPO)
    return near[0] if near else word


def _asked(words: list[str]) -> list[frozenset[str]]:
    """Each word of the task asked about, as the roots that stand for it."""
    out = []
    for word in words:
        if word in FILLER or _YEAR.fullmatch(word):  # "budget 2027": the year says no task
            continue
        word = _spelled(word)
        roots = frozenset({_root(word), *(_root(w) for w in SAME.get(word, "").split())})
        if roots not in out:
            out.append(roots)
    return out


@dataclass(frozen=True)
class Found:
    howto: HowTo
    good: bool  # covers enough of what was asked to be offered
    close: bool  # shares at least two of the words asked, and a fair part of the question


def search(words: list[str], keys: list[str], *, extra: list[str] = (), limit: int) -> list[Found]:
    """The how-tos among ``keys`` that share a title or search word with the question, best
    first, rare words counting most. ``extra``: other words for the same things, which count for
    little. Read from the files in memory: no table, no AI."""
    rows, telling = _index()
    asked = _asked(words)
    if not asked:
        return []
    said = frozenset().union(*asked)
    also = {_root(w) for w in extra} - said
    if any(_YEAR.fullmatch(w) for w in words):  # "budget 2027" is next year's before any other
        also |= {_root("next"), _root("year")} - said
    unknown = max(telling.values(), default=1.0)  # a word no how-to uses

    def worth(roots) -> float:
        return max((telling[r] for r in roots if r in telling), default=0.0)

    whole = sum(worth(roots) or unknown for roots in asked)
    pairs = _pairs(words)
    found = []
    for n, key in enumerate(keys):
        title, body = rows[key]
        covered = sum(worth(roots & title) for roots in asked if roots & title)
        if not covered:
            continue
        near = covered + EXTRA_WEIGHT * sum(telling[w] for w in also & title)
        score = TITLE_WEIGHT * near
        score += TEXT_WEIGHT * sum(worth(roots & body) for roots in asked if roots & body)
        howto = get(key)
        name = _roots(howto.title)  # its own title says more than its search words
        score += NAME_WEIGHT * sum(worth(roots & name) for roots in asked if roots & name)
        beside = _pairs(_WORD.findall(howto.title.lower())) | _pairs(
            _WORD.findall(howto.words.lower())
        )
        score += TITLE_WEIGHT * len(pairs & beside)
        close = sum(bool(roots & title) for roots in asked) >= 2 and near >= CLOSE * whole
        found.append((-score, n, Found(howto, near >= COVERS * whole, close)))
    return [f for _score, _n, f in sorted(found, key=lambda x: x[:2])[:limit]]


# --- A question or a job that takes several how-tos -------------------------------------------

# Owner 2026-12-23: "It also needs to cope with those multi-step questions, how to pay an invoice
# and how to create a vendor."
_JOIN = re.compile(
    r"\?+\s+|;\s*|\.\s+|\s*,?\s+(?:and then|and also|and|then|plus|as well as|followed by)\s+"
    r"|\s*,\s*",
    re.I,
)


def split_question(question: str) -> list[str]:
    """The tasks a how question may ask about: "pay an invoice and create a vendor". A piece
    needs a phrase of its own ("homes and owners" is no second task); whether each is a task is
    settled by what it finds."""
    pieces = [p.strip() for p in _JOIN.split(question) if p and p.strip()]
    if not 2 <= len(pieces) <= MAX_PICKED:
        return []
    return pieces if all(len(_WORD.findall(p)) >= 2 for p in pieces) else []


@cache
def jobs() -> tuple[tuple[str, ...], ...]:
    """Each whole job's parts, in the order the work is done."""
    return tuple(h.covers for h in all_howtos() if h.covers)


def _job_of(keys: list[str]) -> tuple[str, ...]:
    """The job that holds most of these how-tos, when it holds two or more."""
    best = max(jobs(), key=lambda job: len(set(job) & set(keys)), default=())
    return best if len(set(best) & set(keys)) >= 2 else ()


def in_order(howtos: list[HowTo]) -> list[HowTo]:
    """In the order the work is done where a job says so; a whole job replaces its own parts."""
    whole = {k for h in howtos for k in h.covers}
    left = [h for h in howtos if h.key not in whole]
    job = _job_of([h.key for h in left])
    if not job:
        return left
    places = [n for n, h in enumerate(left) if h.key in job]
    placed = sorted((left[n] for n in places), key=lambda h: job.index(h.key))
    for n, howto in zip(places, placed, strict=True):
        left[n] = howto
    return left


def one_job(howtos: list[HowTo]) -> bool:
    """Whether they are parts of one job, not other ways to do the same thing."""
    return bool(_job_of([h.key for h in howtos]))


def between(howtos: list[HowTo]) -> list[HowTo]:
    """The job's how-tos that come between these ones: a step someone may still have to take."""
    keys = [h.key for h in howtos]
    job = _job_of(keys)
    at = [n for n, key in enumerate(job) if key in keys]
    return [get(k) for k in job[at[0] : at[-1]] if k not in keys] if at else []


_DOERS = (
    (policy.BOARD, "a board member"),
    (policy.MANAGER, "the manager"),
    (policy.SYSADMIN, "a sysadmin"),
    (policy.ARC_REVIEWER, "an ARC reviewer"),
    (policy.OWNER, "the home's owner"),
)


def done_by(howto: HowTo, user, request=None) -> str:
    """Who takes a task this person isn't shown the steps of."""
    if open_to(howto, user, request):
        if howto.side == "board":
            return f"you do this in {board_side_name(user)}"
        return "you do this yourself"
    groups = frozenset().union(*(policy.PERMISSIONS[p] for p in howto.permissions))
    name = next((words for group, words in _DOERS if group in groups), "someone else")
    return f"{name} does this"


# Pages no menu or overview lists, by the name their own link or heading has.
PAGE_NAMES = {
    "automations_together": "the automations, set up together",
    "agenda_decisions": "Decisions waiting for you",
    "assistant_asked": "What people asked",
    "base_calendar": "Base calendar",
    "community_guide": "Community guide",
    "emergency_sheet": "Emergency sheet",
    "connector_page": "Claude connector",
    "error_reports": "Error reports",
    "failed_work": "Failed work",
    "scheduled_jobs": "Scheduled jobs and restarts",
    "restart_window": "Restart window",
    "decisions": "Decisions waiting for you",
    "getting_started": "Getting started",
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
