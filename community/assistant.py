"""The help assistant (D-ASSISTANT, owner 2026-12-17; optional feature
"help_assistant", off by default; ``community/models_assistant.py``).

People ask in plain words ("can I put in a fence?") and get a short answer
with the exact words of the Help guide or governing document it rests on,
a link to the next step, or "Ask the board". The owner's rules:

* Grounded only in the portal's own text, never the internet: the AI gets
  the question and a few passages found here, no tools and no search
  grounding (``core.ai.answer_question``), and must say which passages it
  used. A summary the cited passages don't support (a number or most of its
  words not in them) is dropped and the person is sent to the board.
* Quotes are copied by the portal from the stored text, never written by the
  AI; links come only from :data:`NEXT_STEPS`, never from the answer.
* The library: the owners' Help guide (every ``###`` task) and the adopted
  governing documents: the Declaration, Bylaws, Rules and amendments listed
  on the setup wizard's Governing documents step (``community.docread``)
  that owners can see. A document whose title says Draft or Proposed is left
  out (owner: drafts are ignored until adopted).
* A question that names one document ("what do the bylaws say about
  fences") is searched across ALL of them (owner 2026-12-17), and the answer
  says when the named document is silent.
* Nothing identifiable is sent (owner 2026-12-17: the free key is fine "as
  long as we don't pass identifiable info"): email addresses, phone numbers,
  the community's street addresses and lot numbers and the register's names
  are replaced by "[removed]" before anything leaves the portal.
* Limits: ``assistant.per_day`` and ``assistant.per_month`` per person and
  the portal-wide monthly AI limit (``core.ai_usage``). The button is hidden
  when the AI can't be used (no key, the limit reached, the daily provider
  test failing, a call failed in the last minutes).
* Questions are kept without names for ``assistant.keep_days`` days
  (:func:`purge`, daily).
"""

from __future__ import annotations

import datetime
import hashlib
import logging
import re
from dataclasses import dataclass, field

from django.db import transaction
from django.db.models import Q
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from audit.services import record_event
from community import assistant_mine
from core import policy

log = logging.getLogger(__name__)

FEATURE = "help_assistant"
PERMISSION = "assistant.ask"
GUIDE_SLUG = "owners"
MAX_QUESTION = 300
MAX_PASSAGES = 8  # sent to the AI
PASSAGE_CHARS = 1500  # a section longer than this is split
QUOTE_CHARS = 700  # shown under an answer
USE_KEEP_DAYS = 40
REMOVED = "[removed]"

KIND_NAMES = {
    "declaration": "Declaration",
    "bylaws": "Bylaws",
    "rules": "Rules and Regulations",
    "amendment": "Amendment",
}
# Words in a question that name a document: they say where the person
# looked, never limit where the portal looks.
NAMED = {
    "declaration": re.compile(r"\b(declaration|covenants?|cc&?rs?)\b", re.I),
    "bylaws": re.compile(r"\bby-?laws?\b", re.I),
    "rules": re.compile(r"\brules?\b(?:\s+and\s+regulations)?", re.I),
}
DRAFT = re.compile(r"\b(draft|proposed)\b", re.I)

# The only links an answer may carry: key -> (label, URL name, permission).
NEXT_STEPS = {
    "arc": ("Open Architectural requests", "arc_list", "arc.submit"),
    "pay": ("Open My account", "my_account", "payments.pay"),
    "requests": ("Open Requests", "requests", "request.submit"),
    "documents": ("Open Documents", "documents", "document.view_owner"),
    "meetings": ("Open Meetings", "meetings", "meeting.view"),
    "votes": ("Open Votes", "votes", "vote.view"),
    "help": ("Open Help", "help", "help.view"),
    "vendors": ("Open Vendor reviews", "vendor_reviews", "vendor_review.view"),
    # Board and manager pages (release B), offered only in the board view.
    "my_items": ("Open My items", "my_items", "assistant.ask"),
    "arc_queue": ("Open Architectural requests", "arc_list", "arc.view_all"),
    "invoices": ("Open Invoices", "invoices", "invoice.enter"),
    "approval_rules": ("Open Approval rules", "approval_rules", "approval_rules.view"),
    "inbox": ("Open the Inbox", "inbox", "inbox.view"),
}
BOARD_STEPS = frozenset({"arc_queue", "invoices", "approval_rules", "inbox"})

STOP = frozenset(
    """a about above after again all am an and any are as at be been before being below
    between both but by can could did do does doing down during each few for from further
    had has have having he her here hers him his how i if in into is it its itself just
    me more most my myself no nor not now of off on once only or other our out over own
    same she should so some such than that the their them then there these they this
    those through to too under until up very was we were what when where which while who
    whom why will with would you your yours allowed allow okay ok please tell say says
    said hoa association portal anything something need want know question""".split()  # noqa: SIM905
)
WORD = re.compile(r"[a-z0-9]+")


class AssistantError(Exception):
    """Refused; the message is safe to show."""


# --- Availability ----------------------------------------------------------------------------


def _periods(now=None):
    from comms import usage

    return usage.periods(now)


def uses(user, now=None) -> dict:
    from community.models import AssistantUse

    p = _periods(now)
    rows = AssistantUse.objects.filter(user=user)
    return {
        "today": rows.filter(at__gte=p["day"][1], at__lt=p["day"][2]).count(),
        "month": rows.filter(at__gte=p["month"][1], at__lt=p["month"][2]).count(),
    }


def limits() -> dict:
    from community.rules import rule

    return {
        "day": int(rule("assistant.per_day") or 10),
        "month": int(rule("assistant.per_month") or 60),
    }


def state(user, request=None) -> str:
    """What the button shows: "" (hidden), "ready" or "used_up" (Back
    tomorrow / next month)."""
    from core import ai_usage, features

    if not features.enabled(FEATURE, request) or not policy.can(user, PERMISSION):
        return ""
    if not ai_usage.usable():
        return ""
    used, lim = uses(user), limits()
    if used["today"] >= lim["day"] or used["month"] >= lim["month"]:
        return "used_up"
    return "ready"


def used_up_words(user) -> str:
    used, lim = uses(user), limits()
    if used["month"] >= lim["month"]:
        return f"You've asked {lim['month']} questions this month: back next month."
    return f"You've asked {lim['day']} questions today: back tomorrow."


# --- Personal details out -------------------------------------------------------------------

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
PHONE = re.compile(r"(?<!\w)(\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}(?!\w)")
LOT = re.compile(r"\b(lot|plot|home|house|unit)\s*(no\.?|number|#)?\s*\d{1,4}\b", re.I)
LONG_NUMBER = re.compile(r"\b\d{5,}\b")


def _register_words() -> tuple[list[str], list[str]]:
    """(street names, full names) of the community, longest first."""
    from community.models import Lot, Person

    streets, names = set(), set()
    for address in Lot.objects.unscoped("assistant: remove addresses").values_list(
        "street_address", flat=True
    ):
        line = (address or "").strip().splitlines()
        m = re.match(r"\s*\d+[a-z]?\s+(.+)", line[0] if line else "", re.I)
        if m and len(m.group(1)) >= 3:
            streets.add(m.group(1).strip())
    for display, legal in Person.objects.unscoped("assistant: remove names").values_list(
        "display_name", "legal_name"
    ):
        for name in (display, legal):
            name = " ".join((name or "").split())
            if len(name.split()) >= 2:
                names.add(name)
    order = lambda xs: sorted(xs, key=len, reverse=True)  # noqa: E731
    return order(streets), order(names)


def scrub(text: str) -> str:
    """The question with personal details replaced by "[removed]"."""
    text = " ".join((text or "").split())[:MAX_QUESTION]
    text = EMAIL.sub(REMOVED, text)
    text = PHONE.sub(REMOVED, text)
    streets, names = _register_words()
    for street in streets:
        text = re.sub(rf"\b\d+[a-z]?\s+{re.escape(street)}\b", REMOVED, text, flags=re.I)
    for name in names:
        text = re.sub(rf"\b{re.escape(name)}\b", REMOVED, text, flags=re.I)
        last = name.split()[-1]
        if len(last) >= 3:
            text = re.sub(
                rf"\b(mr|mrs|ms|miss|dr)\.?\s+{re.escape(last)}\b", REMOVED, text, flags=re.I
            )
    text = LOT.sub(lambda m: f"{m.group(1)} {REMOVED}", text)
    return LONG_NUMBER.sub(REMOVED, text)


# --- The library ----------------------------------------------------------------------------


def _guide_passages() -> list[dict]:
    """One passage per task of every Help guide; who may read each guide is
    decided when searching (``allowed_kinds``)."""
    from community import guides

    out: list[dict] = []
    for slug in guides.SLUGS:
        out.extend(_one_guide(guides.get(slug), slug))
    return out


def _one_guide(guide, slug: str) -> list[dict]:
    if guide is None:
        return []
    url = reverse("guide", args=[slug])
    prefix = "Help guide" if slug == GUIDE_SLUG else guide.title
    out, chapter, task, lines = [], "", None, []

    def close():
        if task is not None and any(x.strip() for x in lines):
            text = _plain_guide("\n".join(lines))
            if text:
                out.append(
                    {
                        "source": "guide",
                        "kind": slug,
                        "title": guide.title,
                        "label": f"{prefix}: {task[0]}",
                        "url": f"{url}#{task[1]}" if task[1] else url,
                        "text": f"{chapter}: {task[0]}\n{text}" if chapter else text,
                    }
                )

    anchors = {t.title: t.anchor for c in guide.chapters for t in c.tasks if t.title}
    for raw in guide.body.splitlines():
        line = raw.strip()
        if line.startswith("## ") and not line.startswith("### "):
            close()
            chapter, task, lines = line[3:].strip(), None, []
        elif line.startswith("### "):
            close()
            title = line[4:].strip()
            task, lines = (title, anchors.get(title, "")), []
        elif task is not None:
            lines.append(raw)
    close()
    return out


def _setting_passages() -> list[dict]:
    """Release B: the portal's current settings as passages, for the board
    and the manager only: each governing or operational rule's value, and
    each approval rule (who approves, from what amount, any wait)."""
    from community import rules
    from core import approval_rules

    out: list[dict] = []
    try:
        rules_url = reverse("community_settings")
    except NoReverseMatch:
        rules_url = ""
    for spec in rules.REGISTRY.values():
        try:
            shown = rules.value_display(spec, rules.rule(spec.key))
        except Exception:  # a rule that can't be read is left out
            log.warning("assistant setting unreadable", extra={"rule": spec.key})
            continue
        text = f"{spec.label}: {shown or 'not set'}."
        if spec.help:
            text += f" {spec.help}"
        out.append(
            {
                "source": "setting",
                "kind": "rule",
                "title": rules.group_title(spec.group) if spec.group else "Settings",
                "label": f"Setting: {spec.label}",
                "url": rules_url,
                "text": text,
            }
        )
    try:
        approvals_url = reverse("approval_rules")
    except NoReverseMatch:
        approvals_url = ""
    for row in approval_rules.rows():
        parts = [f"{s.words}: {s.shown}" for s in row.settings if s.shown not in ("", None)]
        out.append(
            {
                "source": "setting",
                "kind": "approval",
                "title": "Approval rules",
                "label": f"Approval rule: {row.entry.name}",
                "url": approvals_url,
                "text": f"{row.entry.name}. " + "; ".join(parts) + ".",
            }
        )
    return out


def _plain_guide(text: str) -> str:
    text = re.sub(r"(?m)^!\[[^\]]*\]\([^)]*\)\s*$", "", text)
    text = re.sub(r"\[\[([^\]]+)\]\]", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = text.replace("**", "")
    text = re.sub(r"(?m)^>\s*", "", text)
    return "\n".join(x.rstrip() for x in text.splitlines() if x.strip()).strip()


def documents() -> list[tuple[str, object]]:
    """(kind, Document): the adopted governing documents owners can see."""
    from community import docread
    from documents.models import Visibility

    out = []
    for kind, document in docread.sources().all():
        if document.visibility != Visibility.OWNERS or document.archived:
            continue
        if DRAFT.search(document.title or ""):
            continue
        out.append((kind, document))
    return out


# "Section 5.1", "Sec. 5.1", "§ 5.1", or "5.1" opening a line (followed by a
# heading or alone on its line, as recorded documents often print it).
SECTION = re.compile(
    r"(?im)^[ \t]*(?:(?:section|sec\.)[ \t]+|§[ \t]*)(\d{1,2}(?:\.\d{1,3}){0,2})\b"
    r"|^[ \t]*(\d{1,2}\.\d{1,3})(?:[ \t]*$|[ \t]+(?=[A-Z]))"
)
# "(g)" opening a line, with its words after it or on the next line.
ITEM = re.compile(r"(?m)^[ \t]*\(([a-z]{1,2})\)(?:[ \t]+|[ \t]*$)")


def split_sections(text: str) -> list[tuple[str, str]]:
    """(section, text) pieces of a governing document: each Section N.N
    (or § N.N), each lettered item of a section on its own ("5.1(g)"),
    anything still long cut at paragraph ends. Text before the first
    section is section ""."""
    text = text.replace("\r", "")
    marks = [(m.start(), m.group(1) or m.group(2)) for m in SECTION.finditer(text)]
    pieces = []
    starts = [(0, ""), *marks]
    for i, (start, number) in enumerate(starts):
        end = starts[i + 1][0] if i + 1 < len(starts) else len(text)
        body = text[start:end].strip()
        if not body:
            continue
        items = list(ITEM.finditer(body)) if number else []
        if not items:
            pieces.extend((number, chunk) for chunk in _cut(body))
            continue
        head = body[: items[0].start()].strip()
        if head:
            pieces.extend((number, chunk) for chunk in _cut(head))
        for j, m in enumerate(items):
            stop = items[j + 1].start() if j + 1 < len(items) else len(body)
            piece = body[m.start() : stop].strip()
            pieces.extend((f"{number}({m.group(1)})", chunk) for chunk in _cut(piece))
    return [(n, t) for n, t in pieces if len(re.sub(r"\W", "", t)) >= 20]


def _cut(text: str) -> list[str]:
    if len(text) <= PASSAGE_CHARS:
        return [text]
    out, buf = [], ""
    for para in re.split(r"\n\s*\n|\n(?=[A-Z(])", text):
        if buf and len(buf) + len(para) > PASSAGE_CHARS:
            out.append(buf.strip())
            buf = ""
        while len(para) > PASSAGE_CHARS:
            out.append(para[:PASSAGE_CHARS].strip())
            para = para[PASSAGE_CHARS:]
        buf += "\n" + para
    if buf.strip():
        out.append(buf.strip())
    return out


def _document_passages(kind: str, document) -> list[dict] | None:
    """None when the document has no text the portal can read."""
    from community import docread

    ok, _why = docread.readable(document)
    if not ok:
        return None
    version = document.current_version
    with version.file.open("rb") as fh:
        data = fh.read(docread.FILE_LIMIT + 1)
    if len(data) > docread.FILE_LIMIT:
        return None
    pages = docread.extract_pages(data, version.content_type)
    if not pages:
        return None
    name = KIND_NAMES.get(kind, "Document") if kind != "amendment" else document.title
    url = reverse("document_detail", args=[document.pk])
    dated = document.dated_on or timezone.localtime(document.created_at).date()
    out = []
    for number, text in split_sections("\n".join(pages)):
        amends = _amended_section(text) if kind == "amendment" else ""
        out.append(
            {
                "source": "document",
                "kind": kind,
                "document": document,
                "title": document.title,
                "label": f"{name} § {number}" if number else f"{name} (opening)",
                "url": url,
                "text": (f"(Amends § {amends}, dated {dated.isoformat()}.) " if amends else "")
                + text,
                "section": number or "",
                "amends": amends,
                "dated": dated if kind == "amendment" else None,
            }
        )
    return out


AMENDS = re.compile(r"(?:Section|Sec\.|§)\s*(\d{1,2}\.\d{1,2})(?:\s*\(([a-z]{1,2})\))?", re.I)


def _amended_section(text: str) -> str:
    """The section an amendment passage changes: the first section it names
    together with "amend", e.g. "Section 5.1(g) of the Declaration is amended"."""
    if not re.search(r"\bamend", text, re.I):
        return ""
    m = AMENDS.search(text)
    if m is None:
        return ""
    return m.group(1) + (f"({m.group(2).lower()})" if m.group(2) else "")


def _base(section: str) -> str:
    return section.split("(", 1)[0]


def with_amendments(passages: list) -> list:
    """Add every amendment passage that changes a section found (newest
    first), so an answer never quotes a section without what amends it."""
    from community.models import AssistantPassage

    sections = {_base(p.section) for p in passages if p.section and p.kind != "amendment"}
    if not sections:
        return passages
    have = {p.pk for p in passages}
    extra = [
        p
        for p in AssistantPassage.objects.filter(source="document", kind="amendment")
        .exclude(amends="")
        .order_by("-dated", "-position")
        if _base(p.amends) in sections and p.pk not in have
    ]
    return passages + extra[:3]


def _amendments_of(passage, sent: list) -> list:
    if not passage.section or passage.kind == "amendment":
        return []
    found = [
        p
        for p in sent
        if p.kind == "amendment"
        and p.amends
        and _base(p.amends) == _base(passage.section)
        and (p.amends == _base(p.amends) or p.amends == passage.section)
    ]
    return sorted(found, key=lambda p: p.dated or datetime.date.min, reverse=True)


def fingerprint(settings: list[dict] | None = None) -> str:
    from community import guides

    h = hashlib.sha256()
    for slug in guides.SLUGS:
        guide = guides.get(slug)
        h.update(f"|{slug}:".encode() + (guide.body if guide else "").encode())
    for kind, document in documents():
        h.update(f"|{kind}:{document.pk}:{document.current_version_id}:{document.title}".encode())
    for p in settings if settings is not None else _setting_passages():
        h.update(f"|{p['label']}={p['text']}".encode())
    return h.hexdigest()


def ensure_library(*, force: bool = False) -> None:
    """Rebuild the library when the guide or the documents changed."""
    from community.models import AssistantLibrary, AssistantPassage

    settings = _setting_passages()
    want = fingerprint(settings)
    row = AssistantLibrary.objects.filter(pk=1).first()
    if row is not None and row.fingerprint == want and not force:
        return
    passages, unreadable = _guide_passages(), 0
    for kind, document in documents():
        found = _document_passages(kind, document)
        if found is None:
            unreadable += 1
        else:
            passages.extend(found)
    passages.extend(settings)
    with transaction.atomic():
        row, _ = AssistantLibrary.objects.select_for_update().get_or_create(pk=1)
        AssistantPassage.objects.all().delete()
        AssistantPassage.objects.bulk_create(
            AssistantPassage(
                source=p["source"],
                kind=p["kind"],
                document=p.get("document"),
                title=p["title"][:200],
                label=p["label"][:200],
                url=p["url"][:300],
                text=p["text"],
                position=i,
                section=p.get("section", "")[:20],
                amends=p.get("amends", "")[:20],
                dated=p.get("dated"),
            )
            for i, p in enumerate(passages)
        )
        row.fingerprint, row.built_at = want, timezone.now()
        row.passages, row.unreadable = len(passages), unreadable
        row.save()
    log.info("assistant library built", extra={"passages": len(passages)})


# --- Finding passages -----------------------------------------------------------------------


def terms(question: str) -> list[str]:
    """The words to search for: no stop words and no document names."""
    text = question.lower()
    for pattern in NAMED.values():
        text = pattern.sub(" ", text)
    words = [w for w in WORD.findall(text) if w not in STOP and len(w) > 1 and w != "removed"]
    return list(dict.fromkeys(words))[:20]


def allowed(user, request=None) -> dict:
    """What this person's answers may come from (release B): the Help guides
    they may open (only the owners' guide in a board member's homeowner
    view), every adopted document, and the settings in the board view of the
    board and the manager."""
    from community import guides

    board_view = assistant_mine.board_side(user, request)
    slugs = [
        s
        for s in guides.SLUGS
        if policy.can(user, f"guide.{s}") and (board_view or s == GUIDE_SLUG)
    ]
    settings = board_view and (policy.can(user, "guide.board") or policy.can(user, "guide.manager"))
    return {"guides": slugs, "settings": settings}


def find(question: str, limit: int = MAX_PASSAGES, *, scope: dict | None = None) -> list:
    """The best passages for the question, across every document and the
    guide (Postgres full-text search, English stemming, any word)."""
    from django.contrib.postgres.search import SearchQuery, SearchRank, SearchVector

    from community.models import AssistantPassage

    words = terms(question)
    if not words:
        return []
    query = SearchQuery(" | ".join(words), search_type="raw", config="english")
    vector = SearchVector("label", weight="A", config="english") + SearchVector(
        "text", weight="B", config="english"
    )
    scope = scope or {"guides": [GUIDE_SLUG], "settings": False}
    where = Q(source="document") | Q(source="guide", kind__in=scope["guides"])
    if scope["settings"]:
        where |= Q(source="setting")
    return list(
        AssistantPassage.objects.filter(where)
        .annotate(rank=SearchRank(vector, query))
        .filter(rank__gt=0.01)
        .order_by("-rank", "position")[:limit]
    )


# --- Answers --------------------------------------------------------------------------------


@dataclass
class Quote:
    label: str
    text: str
    url: str
    cut: bool = False


@dataclass
class Answer:
    outcome: str  # answered, not_found, failed
    summary: str = ""
    quotes: list[Quote] = field(default_factory=list)
    note: str = ""  # the named document is silent
    next_step: tuple[str, str] | None = None  # (label, url)
    question_id: int | None = None
    mine: object = None  # community.assistant_mine.Mine: filled by the portal


def _audience(user) -> str:
    if policy.can(user, "guide.board"):
        return "board"
    if policy.can(user, "guide.manager"):
        return "manager"
    return "resident"


def _sentences(text: str, n: int = 2) -> str:
    parts = re.split(r"(?<=[.!?])\s+", " ".join((text or "").split()))
    return " ".join(parts[:n]).strip()[:400]


def _stem(word: str) -> str:
    return word[:5]


def supported(summary: str, passages: list, question: str) -> bool:
    """The support check: every number in the summary is in a cited passage,
    and most of its words are in the passages or the question."""
    source = " ".join(p.text for p in passages).lower()
    for number in re.findall(r"\d+(?:[.,]\d+)?", summary):
        if number not in source:
            return False
    words = [w for w in WORD.findall(summary.lower()) if w not in STOP and len(w) > 2]
    if not words:
        return False
    known = {_stem(w) for w in WORD.findall(source + " " + question.lower())}
    hits = sum(1 for w in words if _stem(w) in known)
    return hits * 100 >= len(words) * 60


def _quote(p) -> Quote:
    text = p.text.strip()
    cut = len(text) > QUOTE_CHARS
    if cut:
        text = text[:QUOTE_CHARS].rsplit(" ", 1)[0]
    return Quote(p.label, text, p.url, cut)


def pages_for(user, request=None) -> list[str]:
    """The page keys this person could be sent to: the AI picks from these."""
    return [k for k in sorted(NEXT_STEPS) if _next_step(k, user, request) is not None]


def _next_step(key: str, user, request=None):
    from core import features

    entry = NEXT_STEPS.get(key or "")
    if entry is None:
        return None
    if key in BOARD_STEPS and not assistant_mine.board_side(user, request):
        return None
    label, name, permission = entry
    if not policy.can(user, permission) or not features.url_name_enabled(name, request):
        return None
    try:
        return label, reverse(name)
    except NoReverseMatch:
        return None


def _silent_note(question: str, cited: list) -> str:
    """When the question names a document that the cited passages are not from."""
    from community.models import AssistantPassage

    kinds = {p.kind for p in cited if p.source == "document"}
    if not kinds:
        return ""
    in_library = set(
        AssistantPassage.objects.filter(source="document").values_list("kind", flat=True)
    )
    for kind, pattern in NAMED.items():
        if kind == "rules" and not re.search(r"\brules\s+and\s+regulations\b", question, re.I):
            continue  # "rules" alone is an ordinary word
        if pattern.search(question) and kind not in kinds:
            named = KIND_NAMES[kind]
            found = " and ".join(sorted({KIND_NAMES.get(k, "documents") for k in kinds}))
            if kind not in in_library:
                return (
                    f"The {named} aren't among the community's adopted documents in the "
                    f"portal, so this answer comes from the {found}."
                    if kind != "declaration"
                    else f"This answer comes from the {found}."
                )
            return f"The {named} don't cover this; the {found} does."
    return ""


def _record_question(text, audience, outcome, cited) -> int | None:
    from community.models import AssistantQuestion
    from community.rules import rule

    if int(rule("assistant.keep_days") or 0) <= 0:
        return None
    row = AssistantQuestion.objects.create(
        audience=audience,
        text=text[:500],
        outcome=outcome,
        sources="; ".join(p.label for p in cited)[:500],
    )
    return row.pk


def ask(question: str, *, actor, request=None) -> Answer:
    """Answer one question. Raises AssistantError for a refusal."""
    from community.models import AssistantUse
    from core import ai, ai_usage, features

    policy.require(actor, PERMISSION)
    if not features.enabled(FEATURE, request):
        raise AssistantError("The help assistant is switched off.")
    raw = " ".join((question or "").split())
    if len(raw) < 3:
        raise AssistantError("Type a question first.")
    if len(raw) > MAX_QUESTION:
        raise AssistantError(f"Keep the question under {MAX_QUESTION} characters.")
    if not ai_usage.usable():
        raise AssistantError("The help assistant isn't available just now. Ask the board instead.")
    used, lim = uses(actor), limits()
    if used["today"] >= lim["day"] or used["month"] >= lim["month"]:
        raise AssistantError(used_up_words(actor))
    ensure_library()
    clean = scrub(raw)
    audience = _audience(actor)
    passages = with_amendments(find(clean, scope=allowed(actor, request)))
    answer = Answer("not_found")
    cited: list = []
    if passages or assistant_mine.personal(clean):
        AssistantUse.objects.create(user=actor)
        sent = [
            {"id": f"P{i + 1}", "label": p.label, "text": p.text} for i, p in enumerate(passages)
        ]
        try:
            result = ai.answer_question(clean, sent, pages_for(actor, request))
        except ai.AIError:
            answer = Answer("failed")
        else:
            by_id = {s["id"]: p for s, p in zip(sent, passages, strict=True)}
            ids = [i for i in result.get("passages") or [] if isinstance(i, str)]
            cited = list(dict.fromkeys(by_id[i] for i in ids if i in by_id))[:3]
            for p in list(cited):
                newest = _amendments_of(p, passages)
                if newest and newest[0] not in cited:
                    cited.append(newest[0])  # the newest amendment always shows
            summary = _sentences(str(result.get("summary") or ""))
            if (
                result.get("found") is True
                and cited
                and summary
                and supported(summary, cited, clean)
            ):
                answer = Answer(
                    "answered",
                    summary=summary,
                    quotes=[_quote(p) for p in cited],
                    note=_silent_note(raw, cited),
                    next_step=_next_step(str(result.get("next_step") or ""), actor, request),
                )
            else:
                cited = []
            # Stage 2: the AI only names the kind of question; the figures
            # come from the person's own records and never go to the AI.
            intent = str(result.get("intent") or "none")
            if intent in assistant_mine.INTENTS and intent != "none":
                mine = assistant_mine.answer(intent, actor, request, clean)
                if mine is not None:
                    answer.outcome = "mine" if answer.outcome != "answered" else "answered"
                    answer.mine = mine
    answer.question_id = _record_question(clean, audience, answer.outcome, cited)
    if answer.mine is not None and answer.outcome == "mine":
        answer.question_id = None  # nothing to rate: the portal's own figures
    record_event(
        "assistant.asked",
        actor=actor,
        request=request,
        metadata={"outcome": answer.outcome, "passages": len(cited)},
    )
    return answer


def feedback(question_id: int, helpful: bool, *, actor, request=None) -> None:
    from community.models import AssistantQuestion

    policy.require(actor, PERMISSION)
    AssistantQuestion.objects.filter(pk=question_id, helpful__isnull=True).update(
        helpful=bool(helpful)
    )


def purge(now=None) -> int:
    """Delete questions older than ``assistant.keep_days`` and use rows
    older than 40 days (daily task)."""
    from community.models import AssistantQuestion, AssistantUse
    from community.rules import rule

    now = now or timezone.now()
    keep = int(rule("assistant.keep_days") or 0)
    gone, _ = AssistantQuestion.objects.filter(
        asked_at__lt=now - datetime.timedelta(days=keep)
    ).delete()
    used, _ = AssistantUse.objects.filter(
        at__lt=now - datetime.timedelta(days=USE_KEEP_DAYS)
    ).delete()
    return gone + used
