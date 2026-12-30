"""The Community guide (D-COMMUNITY-GUIDE, owner 2026-12-18: "There's probably a bunch of
questions that homeowners would ask, trash, recycling, utilities, etc ... How do we answer
those types of questions through the AI helper?"; "allow the board to add a question and an
answer if we're seeing trend in acorn"; "Build it ... I'll edit them on the portal").

Optional feature ``community_guide`` (on by default). The board fills in ready-made topics
(``community.guide_catalogue``) and adds its own questions and answers; owners read them as
one page (Help, Community guide); Acorn answers from the filled topics with the topic, the
month it was last checked and a "check with them" line for anything run outside the HOA.

* Facts only, never a rule: rules stay in the governing documents (``RULE_WORDS`` warns).
* Public details only: offices, companies, their numbers and websites; links are https://
  and shown, never opened (Acorn has no web access).
* Every save is a new ``GuideEntry`` row (append-only); the newest row of a key is current.
* Any one board member edits (``community_guide.edit``); it's information, not a decision.
* Questions Acorn couldn't answer (``AssistantQuestion``, no names) are grouped by meaning
  for the board's Needs the board tab, each with Add an answer.
"""

from __future__ import annotations

import datetime
import json
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from django.db import transaction
from django.utils import timezone

from community import guide_catalogue as catalogue
from core import policy

FEATURE = "community_guide"
VIEW = "community_guide.view"
EDIT = "community_guide.edit"
MAX_VALUE = 300
MAX_NOTE = 2000
MAX_QUESTION = 200
# Every way a group of questions was asked is saved with its answer (Helper insights), so the
# group leaves the list; 12 left the rest behind (#378 SIR-504).
MAX_WORDINGS = 30
# 1 MB (catch-up #331: 100 answers of 2,000 characters made a 218 KB file the old 200 KB
# limit refused). Board answers have no count limit, so a guide past about 450 full-length
# answers still exports over it.
MAX_IMPORT_BYTES = 1_000_000
QA_PREFIX = "qa-"
# Board guidance for Acorn (owner 2026-12-21: "guidance to help direct Gemini, rather than
# absolute answers"): kept like a board answer, but its text is an instruction the AI reads
# below its own rules, never a passage owners see or Acorn quotes.
GUIDANCE_PREFIX = "gd-"
BOARD_PREFIXES = (QA_PREFIX, GUIDANCE_PREFIX)
MAX_GUIDANCE_MATCHES = 3
CHECK_CHOICES = (1, 3, 6, 12, 24)

# Words that make an answer read like a rule (owner: facts only; rules stay in the governing
# documents). A warning, never a refusal.
RULE_WORDS = re.compile(
    r"\b(must not|must|shall|prohibited|not allowed|not permitted|is permitted|are permitted|"
    r"fine of|will be fined|violation)\b",
    re.I,
)
# A personal-looking detail in a note: an email at a free mail provider (offices use their
# own domains). Public office numbers are the point of the guide, so numbers are allowed.
PERSONAL_EMAIL = re.compile(
    r"[\w.+-]+@(gmail|yahoo|hotmail|outlook|icloud|aol|me|live|msn|comcast|verizon)\.\w+", re.I
)


class GuideError(Exception):
    """A save the board needs to fix (shown on the form)."""


# The answers file's own version (catch-up #551): 2 since it can hold guidance for Acorn. A
# file from a newer portal may hold parts this one would leave out without a word.
FILE_VERSION = 2


class AlreadyAnswered(GuideError):
    """A new board question that a live board answer already has (Helper insights' Answer
    it, checked under the numbering lock so two quick saves never make two answers)."""


class WordingTaken(GuideError):
    """Another wording of a new question already has an answer or guidance of the other kind."""


# --- Reading ----------------------------------------------------------------------------------


def state_pack() -> str:
    from community.rules import rule

    return (rule("guide.state_pack") or "").strip().lower()


def topics() -> list[catalogue.Topic]:
    """The ready-made topics for this community: the core ones and its state's pack."""
    pack = state_pack()
    return [t for t in catalogue.TOPICS if not t.pack or t.pack == pack]


def current() -> dict:
    """key -> the newest GuideEntry of each key."""
    from community.models import GuideEntry

    out: dict = {}
    for row in GuideEntry.objects.order_by("key", "-saved_at", "-id"):
        out.setdefault(row.key, row)
    return out


def filled(entry) -> bool:
    if entry is None or entry.switched_off or entry.removed:
        return False
    if entry.key.startswith(BOARD_PREFIXES):
        return bool(entry.note.strip())
    return any(str(v).strip() for v in (entry.values or {}).values()) or bool(entry.note.strip())


def months_between(earlier: datetime.date, later: datetime.date) -> int:
    return (
        (later.year - earlier.year) * 12
        + later.month
        - earlier.month
        - (1 if later.day < earlier.day else 0)
    )


def stale(entry, today=None) -> bool:
    if entry is None or entry.checked_on is None:
        return False
    today = today or timezone.localdate()
    return months_between(entry.checked_on, today) >= max(1, entry.check_months or 12)


INSIDE = re.compile(r"\b(hoa|association|board|residents?|neighbors?)\b", re.I)


def runs_outside(entry) -> bool:
    """Run by someone outside the HOA (a township, a utility): Acorn adds "check with them"."""
    name = (entry.runner or "").strip()
    return bool(name) and not INSIDE.search(name)


@dataclass
class Item:
    """One topic or board answer as shown (owner page, board page, Acorn)."""

    key: str
    section: str
    title: str
    rows: list = field(default_factory=list)  # [(label, text)]
    note: str = ""
    runner: str = ""
    link: str = ""
    checked_on: datetime.date | None = None
    check_months: int = 12
    stale: bool = False
    outside: bool = False
    is_qa: bool = False
    is_guidance: bool = False
    question: str = ""
    wordings: list = field(default_factory=list)
    topic: object = None
    entry: object = None
    answered: bool = False
    switched_off: bool = False

    @property
    def anchor(self) -> str:
        return f"g-{self.key}"


def _item(topic, entry, today) -> Item:
    if topic is not None:
        values = (entry.values or {}) if entry else {}
        rows = [(f.label, str(values.get(f.key, "")).strip()) for f in topic.fields]
        rows = [(label, text) for label, text in rows if text]
        title, section, key = topic.title, topic.section, topic.key
    else:
        rows, title, section, key = [], entry.question, entry.section, entry.key
    return Item(
        key=key,
        section=section,
        title=title,
        rows=rows,
        note=(entry.note.strip() if entry else ""),
        runner=(entry.runner.strip() if entry else ""),
        link=(entry.link.strip() if entry else ""),
        checked_on=entry.checked_on if entry else None,
        check_months=(entry.check_months if entry else (topic.check_months if topic else 12)),
        stale=stale(entry, today),
        outside=runs_outside(entry) if entry else False,
        is_qa=topic is None,
        is_guidance=bool(entry and topic is None and entry.key.startswith(GUIDANCE_PREFIX)),
        question=entry.question if (entry and topic is None) else "",
        wordings=[w for w in (entry.wordings or "").splitlines() if w.strip()] if entry else [],
        topic=topic,
        entry=entry,
        answered=filled(entry),
        switched_off=bool(entry and entry.switched_off),
    )


def items(*, include_blank: bool = False, today=None) -> list[Item]:
    """Every topic (filled ones only unless ``include_blank``) and every board answer, in
    catalogue order."""
    today = today or timezone.localdate()
    rows = current()
    out = []
    for topic in topics():
        item = _item(topic, rows.get(topic.key), today)
        if item.answered or include_blank:
            out.append(item)
    for key, entry in sorted(rows.items(), key=lambda kv: kv[1].saved_at):
        if key.startswith(QA_PREFIX) and not entry.removed:
            item = _item(None, entry, today)
            if item.answered or include_blank:
                out.append(item)
    return out


def sections_with(items_: list[Item]) -> list[dict]:
    """The sections in order, each with its items."""
    order = [*catalogue.SECTIONS, catalogue.QA_SECTION]
    by: dict[str, list] = {}
    for it in items_:
        by.setdefault(it.section, []).append(it)
    return [{"section": s, "items": by[s.key]} for s in order if by.get(s.key)]


def get_item(key: str, today=None):
    today = today or timezone.localdate()
    entry = current().get(key)
    topic = catalogue.BY_KEY.get(key)
    if topic is not None:
        if topic not in topics():
            return None
        return _item(topic, entry, today)
    if key.startswith(BOARD_PREFIXES) and entry is not None and not entry.removed:
        return _item(None, entry, today)
    return None


def guidance_items(today=None) -> list[Item]:
    """The board's live guidance for Acorn, oldest first. Board pages only: never on the
    owners' page, in search or in Acorn's library (``items()`` leaves it out)."""
    today = today or timezone.localdate()
    return [
        _item(None, entry, today)
        for key, entry in sorted(current().items(), key=lambda kv: kv[1].saved_at)
        if key.startswith(GUIDANCE_PREFIX) and filled(entry)
    ]


def guidance_for(question: str, today=None) -> list[Item]:
    """The board's guidance for questions like this one, best first (at most
    ``MAX_GUIDANCE_MATCHES``). Matched on its question and wordings: the same question as
    saved, or most of a wording's words (stemmed) in the question, so "when's bulk trash
    pickup" finds guidance saved for "bulk trash pickup day". Off with the feature."""
    from core import features

    if not features.enabled(FEATURE):
        return []
    asked = _as_saved(question)
    words = {_stem(w) for w in words_of(question)}
    if not asked:
        return []
    scored = []
    for it in guidance_items(today):
        best = 0.0
        for phrase in [it.question, *it.wordings]:
            if _as_saved(phrase) == asked:
                best = 2.0
                break
            pw = {_stem(w) for w in words_of(phrase)}
            if not pw:
                continue
            share = len(pw & words) / len(pw)
            # Every word of a short wording, or most (60%) of a longer one.
            if share >= (1.0 if len(pw) <= 2 else 0.6):
                best = max(best, share)
        if best:
            scored.append((best, it))
    scored.sort(key=lambda si: -si[0])
    return [it for _, it in scored[:MAX_GUIDANCE_MATCHES]]


def counts(today=None) -> dict:
    all_items = items(include_blank=True, today=today)
    ready = [i for i in all_items if not i.is_qa]
    return {
        "topics": len(ready),
        "answered": sum(1 for i in ready if i.answered),
        "off": sum(1 for i in ready if i.switched_off),
        "blank": sum(1 for i in ready if not i.answered and not i.switched_off),
        "qa": sum(1 for i in all_items if i.is_qa and i.answered),
    }


def section_counts(today=None) -> list[dict]:
    out = []
    for group in sections_with(items(include_blank=True, today=today)):
        its = group["items"]
        out.append(
            {
                "section": group["section"],
                "total": len(its),
                "answered": sum(1 for i in its if i.answered),
                "off": sum(1 for i in its if i.switched_off),
            }
        )
    return out


def needs_checking(today=None) -> list[Item]:
    return [i for i in items(today=today) if i.stale]


def search(q: str, today=None) -> list[Item]:
    words = [w for w in re.findall(r"[a-z0-9]+", (q or "").lower()) if len(w) > 1]
    if not words:
        return []
    found = []
    for it in items(today=today):
        text = " ".join(
            [
                it.title,
                it.note,
                it.runner,
                *(f"{a} {b}" for a, b in it.rows),
                *it.wordings,
                " ".join(it.topic.asks) if it.topic else "",
            ]
        ).lower()
        if all(w in text for w in words):
            found.append(it)
    return found


# --- What Acorn reads ---------------------------------------------------------------------------


def passage_text(it: Item, today=None) -> str:
    today = today or timezone.localdate()
    lines = [it.title]
    if it.is_qa and it.wordings:
        lines.append("Also asked as: " + "; ".join(it.wordings))
    lines += [f"{label}: {text}" for label, text in it.rows]
    if it.note:
        lines.append(it.note)
    if it.link:
        lines.append(f"Website: {it.link}")
    if it.checked_on:
        lines.append(f"Checked {it.checked_on:%B %Y}.")
    if it.outside:
        lines.append(f"Run by {it.runner}, so check with them for changes.")
    if it.stale and it.checked_on:
        lines.append(
            f"This was last checked {months_between(it.checked_on, today)} months ago and may "
            "be out of date."
        )
    return "\n".join(lines)


def passages(today=None) -> list[dict]:
    """The filled topics and board answers as Acorn's library passages (source "community"):
    everyone who may ask Acorn reads them."""
    from django.urls import NoReverseMatch, reverse

    from core import features

    if not features.enabled(FEATURE):
        return []
    try:
        base = reverse("community_guide")
    except NoReverseMatch:
        return []
    out = []
    for it in items(today=today):
        section = catalogue.SECTION_BY_KEY.get(it.section)
        name = section.title if section else "Community guide"
        out.append(
            {
                "source": "community",
                "kind": it.section,
                "title": "Community guide",
                "label": f"Community guide: {name}: {it.title}",
                "url": f"{base}#{it.anchor}",
                "text": passage_text(it, today),
            }
        )
    return out


# --- Saving -------------------------------------------------------------------------------------


def _clean(text, limit: int, what: str) -> str:
    text = (text or "").replace("\r\n", "\n").strip()
    if len(text) > limit:
        raise GuideError(f"Please keep {what} under {limit:,} characters.")
    return text


def clean_link(link: str) -> str:
    """A website shown beside an answer: https:// only (http:// and bare addresses become
    https://), no sign-in details; Acorn shows it and never opens it."""
    link = (link or "").strip()
    if not link:
        return ""
    if not re.match(r"^[a-z][a-z0-9+.-]*://", link, re.I):
        link = "https://" + link
    parts = urlsplit(link)
    if parts.scheme.lower() not in ("http", "https"):
        raise GuideError("The website must start with https://.")
    host = parts.hostname or ""
    if parts.username or parts.password or "." not in host or re.search(r"\s", link):
        raise GuideError("That doesn't look like a website address.")
    link = "https://" + link.split("://", 1)[1]
    if len(link) > 300:
        raise GuideError("Please keep the website under 300 characters.")
    return link


def warnings(text: str) -> list[str]:
    out = []
    if RULE_WORDS.search(text or ""):
        out.append(
            "This reads like a rule. Rules belong in the governing documents, so Acorn quotes "
            "them from there; keep the guide to facts."
        )
    return out


def _check_personal(text: str) -> None:
    if PERSONAL_EMAIL.search(text or ""):
        raise GuideError(
            "That looks like a personal email address. The guide holds offices and businesses "
            "only, never a neighbor's details."
        )


def _months(value) -> int:
    try:
        months = int(value)
    except (TypeError, ValueError):
        months = 12
    return months if months in CHECK_CHOICES else 12


def _record(entry, action: str, actor, request, **meta) -> None:
    from audit.services import record_event

    record_event(
        action,
        actor=None if actor is policy.SYSTEM else actor,
        request=request,
        target=entry,
        metadata={"key": entry.key, **meta},
    )


def _topics_lock() -> None:
    """One change to the topics at a time, held until it commits: an import never
    switches off, or fills over, a topic someone saves meanwhile (catch-up #464).
    Taken before the answers' lock (``_answers_lock``), never after it."""
    from community.models import GuideEntry
    from core.locks import lock

    lock(GuideEntry, "topics")


def _answers_lock() -> None:
    from community.models import GuideEntry
    from core.locks import lock

    lock(GuideEntry, QA_PREFIX)


def save_topic(
    key: str,
    *,
    values: dict,
    note: str = "",
    runner: str = "",
    link: str = "",
    check_months=12,
    checked: bool = True,
    actor,
    request=None,
):
    """A new version of a ready-made topic's answers."""
    from community.models import GuideEntry

    policy.require(actor, EDIT)
    topic = catalogue.BY_KEY.get(key)
    if topic is None or topic not in topics():
        raise GuideError("Unknown topic.")
    clean = {}
    for f in topic.fields:
        text = _clean(values.get(f.key, ""), MAX_VALUE, f.label.lower())
        _check_personal(text)
        if text:
            clean[f.key] = text
    note = _clean(note, MAX_NOTE, "the note")
    _check_personal(note)
    runner = _clean(runner, 100, "who runs it")
    link = clean_link(link)
    today = timezone.localdate()
    with transaction.atomic():
        _topics_lock()
        before = current().get(key)
        if not clean and not note and before is None:
            raise GuideError("Fill in at least one box, or switch the topic off.")
        entry = GuideEntry.objects.create(
            key=key,
            section=topic.section,
            values=clean,
            note=note,
            runner=runner,
            link=link,
            check_months=_months(check_months),
            checked_on=today if checked else (before.checked_on if before else today),
            switched_off=False,
            saved_by=None if actor is policy.SYSTEM else actor,
        )
        _record(entry, "community_guide.saved", actor, request, kind="topic")
    return entry


def _copy(before, actor, **changes):
    from community.models import GuideEntry

    data = {
        "key": before.key,
        "section": before.section,
        "question": before.question,
        "wordings": before.wordings,
        "values": before.values,
        "note": before.note,
        "runner": before.runner,
        "link": before.link,
        "check_months": before.check_months,
        "checked_on": before.checked_on,
        "switched_off": before.switched_off,
        "removed": before.removed,
    }
    data.update(changes)
    return GuideEntry.objects.create(**data, saved_by=None if actor is policy.SYSTEM else actor)


def mark_checked(key: str, *, actor, request=None):
    """ "Still right": the same answer, checked today."""
    policy.require(actor, EDIT)
    with transaction.atomic():
        _topics_lock()
        _answers_lock()
        before = current().get(key)
        if before is None or not filled(before):
            raise GuideError("There's nothing to mark checked yet.")
        entry = _copy(before, actor, checked_on=timezone.localdate())
        _record(entry, "community_guide.checked", actor, request)
    return entry


def switch(key: str, *, off: bool, actor, request=None):
    """Switch a ready-made topic off (not for this community) or back on."""
    from community.models import GuideEntry

    policy.require(actor, EDIT)
    topic = catalogue.BY_KEY.get(key)
    if topic is None or topic not in topics():
        raise GuideError("Unknown topic.")
    with transaction.atomic():
        _topics_lock()
        before = current().get(key)
        if before is not None and before.switched_off == off:
            raise GuideError("Nothing changed.")
        if before is None:
            entry = GuideEntry.objects.create(
                key=key,
                section=topic.section,
                check_months=topic.check_months,
                switched_off=off,
                saved_by=None if actor is policy.SYSTEM else actor,
            )
        else:
            entry = _copy(before, actor, switched_off=off)
        _record(entry, "community_guide.switched", actor, request, off=off)
    return entry


def _wordings(text) -> str:
    seen, out = set(), []
    for line in (text or "").replace("\r\n", "\n").split("\n"):
        line = line.strip()[:MAX_QUESTION].strip()
        if line and line.lower() not in seen:
            seen.add(line.lower())
            out.append(line)
    if len(out) > MAX_WORDINGS:
        raise GuideError(f"Please keep it to {MAX_WORDINGS} other wordings.")
    return "\n".join(out)


def _next_qa_key(prefix: str = QA_PREFIX) -> str:
    from community.models import GuideEntry

    numbers = [
        int(k[len(prefix) :])
        for k in GuideEntry.objects.filter(key__startswith=prefix)
        .values_list("key", flat=True)
        .distinct()
        if k[len(prefix) :].isdigit()
    ]
    return f"{prefix}{max(numbers, default=0) + 1}"


def save_answer(
    key: str | None,
    *,
    question: str,
    answer: str,
    section: str = "qa",
    wordings: str = "",
    runner: str = "",
    link: str = "",
    check_months=12,
    actor,
    request=None,
    refuse_answered: bool = False,
    guidance: bool = False,
):
    """Add a board question and answer (``key`` None) or save a new version of one.
    ``refuse_answered``: a new one whose question is already a live board question or
    wording raises ``AlreadyAnswered`` (checked again under the lock). ``guidance``: a new
    one is the board's guidance for Acorn (``gd-``), not an exact answer; a saved one keeps
    its kind (its key)."""
    from community.models import GuideEntry

    policy.require(actor, EDIT)
    question = _clean(question, MAX_QUESTION, "the question")
    answer = _clean(answer, MAX_NOTE, "the answer")
    if not question:
        raise GuideError("Write the question.")
    if not answer:
        raise GuideError("Write the guidance for Acorn." if guidance else "Write the answer.")
    _check_personal(question)
    _check_personal(answer)
    if section not in catalogue.SECTION_BY_KEY:
        section = "qa"
    wordings = _wordings(wordings)
    runner = _clean(runner, 100, "who runs it")
    link = clean_link(link)
    if guidance or (key or "").startswith(GUIDANCE_PREFIX):
        # Guidance is only its words: no section, runner or website (stand-in SIR-506).
        section, runner, link = "qa", "", ""
    with transaction.atomic():
        # One board answer at a time: a new one gets the next number.
        _answers_lock()
        now = current()
        asked = [question, *wordings.splitlines()]
        if key is None:
            _refuse_taken(now, asked, guidance=guidance, same_kind=refuse_answered)
            key = _next_qa_key(GUIDANCE_PREFIX if guidance else QA_PREFIX)
            added = True
        else:
            before = now.get(key)
            if not key.startswith(BOARD_PREFIXES) or before is None or before.removed:
                raise GuideError("Unknown question.")
            # Only what this change adds: one saved beside the other kind before can be edited.
            had = {_as_saved(w) for w in [before.question, *(before.wordings or "").splitlines()]}
            _refuse_taken(
                now,
                ["" if _as_saved(w) in had else w for w in asked],
                guidance=key.startswith(GUIDANCE_PREFIX),
            )
            added = False
        entry = GuideEntry.objects.create(
            key=key,
            section=section,
            question=question,
            wordings=wordings,
            note=answer,
            runner=runner,
            link=link,
            check_months=_months(check_months),
            checked_on=timezone.localdate(),
            saved_by=None if actor is policy.SYSTEM else actor,
        )
        kind = (
            ("guidance_added" if added else "guidance")
            if key.startswith(GUIDANCE_PREFIX)
            else ("added" if added else "qa")
        )
        _record(entry, "community_guide.saved", actor, request, kind=kind)
    return entry


def remove_answer(key: str, *, actor, request=None):
    policy.require(actor, EDIT)
    with transaction.atomic():
        _answers_lock()
        before = current().get(key)
        if not key.startswith(BOARD_PREFIXES) or before is None or before.removed:
            raise GuideError("Unknown question.")
        entry = _copy(before, actor, removed=True)
        _record(entry, "community_guide.removed", actor, request)
    return entry


def history(key: str, limit: int = 10) -> list:
    from community.models import GuideEntry

    return list(
        GuideEntry.objects.filter(key=key)
        .select_related("saved_by")
        .order_by("-saved_at", "-id")[:limit]
    )


# --- Importing answers (the board's first fill) ---------------------------------------------


def import_answers(raw: bytes, *, actor, request=None) -> dict:
    """Answers from a file the board uploads (JSON, never stored): ``{"topics": {key:
    {"values": {...}, "note", "runner", "link", "check_months"}}, "answers": [{"question",
    "answer", "section", "wordings", "runner", "link"}], "switch_off": [key]}``. Fills only
    topics that are blank now, so the board's own edits are never overwritten."""
    policy.require(actor, EDIT)
    if len(raw) > MAX_IMPORT_BYTES:
        raise GuideError("That file is too big for a guide (1 MB at most).")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise GuideError("That isn't a guide answers file (JSON).") from None
    if not isinstance(data, dict):
        raise GuideError("That isn't a guide answers file.")
    version = data.get("version", 1)
    if not isinstance(version, int) or isinstance(version, bool) or version > FILE_VERSION:
        raise GuideError(
            "That file is from a newer version of the portal, which may hold parts this one "
            "can't read. Update this portal first; nothing was imported."
        )
    # 0.140.0 review BUG-003: a wrong shape is the form's error, never a server error.
    if not isinstance(data.get("topics") or {}, dict):
        raise GuideError('In a guide answers file, "topics" holds topics by their key.')
    for part in ("answers", "guidance", "switch_off"):
        if not isinstance(data.get(part) or [], list):
            raise GuideError(f'In a guide answers file, "{part}" is a list.')
    done = {"filled": 0, "kept": 0, "added": 0, "off": 0, "skipped": 0}
    filled_now: set[str] = set()
    with transaction.atomic():
        # What the guide holds now, read once nobody else can change it (catch-up #464).
        _topics_lock()
        _answers_lock()
        now = current()
        for key, spec in (data.get("topics") or {}).items():
            topic = catalogue.BY_KEY.get(str(key))
            if topic is None or topic not in topics() or not isinstance(spec, dict):
                done["skipped"] += 1
                continue
            entry = now.get(topic.key)
            # 0.140.0 review BUG-001: a topic the board switched off is the board's edit too.
            if filled(entry) or (entry is not None and entry.switched_off):
                done["kept"] += 1
                continue
            values = spec.get("values") or {}
            if not isinstance(values, dict):
                done["skipped"] += 1
                continue
            labels = {f.label.lower(): f.key for f in topic.fields}
            values = {labels.get(str(k).lower(), str(k)): str(v) for k, v in values.items()}
            known = {f.key for f in topic.fields}
            if (
                not any(v.strip() for k, v in values.items() if k in known)
                and not str(spec.get("note") or "").strip()
            ):
                # BUG-003: nothing usable for this topic: skip it, don't fail the whole import.
                done["skipped"] += 1
                continue
            # Owner 2026-12-19: a refused import names the topic and the field, with its length,
            # so the board can find it in the file (nothing is imported until it is fixed).
            for f in topic.fields:
                size = len(values.get(f.key, "").replace("\r\n", "\n").strip())
                if size > MAX_VALUE:
                    raise GuideError(
                        f'"{topic.title}" ({topic.key}), {f.label}: {size:,} characters, over '
                        f"the {MAX_VALUE:,} limit. Shorten it in the file and import again; "
                        "nothing was imported."
                    )
            try:
                save_topic(
                    topic.key,
                    values=values,
                    note=str(spec.get("note") or ""),
                    runner=str(spec.get("runner") or ""),
                    link=str(spec.get("link") or ""),
                    check_months=spec.get("check_months") or topic.check_months,
                    actor=actor,
                    request=request,
                )
            except GuideError as exc:
                raise GuideError(
                    f'"{topic.title}" ({topic.key}): {exc} Nothing was imported.'
                ) from None
            done["filled"] += 1
            filled_now.add(topic.key)
        # BUG-002: a removed answer may come back; an answer repeated in the file is added once.
        # Its identity is the question AND the answer (catch-up #331): two answers to "Who
        # plows?" (township roads, the HOA's lanes) both come back.
        # A question the guide already answers is kept as the board has it now, so an older
        # export never brings back old wording (stand-in SIR-531).
        answered = {
            _answer_identity(e.question, "")[0]
            for e in now.values()
            if e.key.startswith(QA_PREFIX) and not e.removed
        }
        existing: set = set()
        for spec in data.get("answers") or []:
            if not isinstance(spec, dict):
                done["skipped"] += 1
                continue
            question = str(spec.get("question") or "")
            identity = _answer_identity(question, str(spec.get("answer") or ""))
            if identity in existing or identity[0] in answered:
                done["kept"] += 1
                continue
            wordings = spec.get("wordings") or ""
            if isinstance(wordings, list):
                wordings = "\n".join(str(w) for w in wordings)
            try:
                save_answer(
                    None,
                    question=question,
                    answer=str(spec.get("answer") or ""),
                    section=str(spec.get("section") or "qa"),
                    wordings=str(wordings),
                    runner=str(spec.get("runner") or ""),
                    link=str(spec.get("link") or ""),
                    check_months=spec.get("check_months") or 12,
                    actor=actor,
                    request=request,
                )
            except (
                AlreadyAnswered,
                WordingTaken,
            ):  # the guide holds it as guidance: kept as it is now
                done["kept"] += 1
                continue
            except GuideError as exc:
                name = question.strip()[:60] or "(no question)"
                raise GuideError(f'Answer "{name}": {exc} Nothing was imported.') from None
            existing.add(identity)
            done["added"] += 1
        # The board's guidance for Acorn (from an export): added like an answer, kept apart.
        guided = {
            e.question.strip().lower()
            for e in now.values()
            if e.key.startswith(GUIDANCE_PREFIX) and not e.removed
        }
        for spec in data.get("guidance") or []:
            if not isinstance(spec, dict):
                done["skipped"] += 1
                continue
            question = str(spec.get("question") or "")
            if question.strip().lower() in guided:
                done["kept"] += 1
                continue
            wordings = spec.get("wordings") or ""
            if isinstance(wordings, list):
                wordings = "\n".join(str(w) for w in wordings)
            try:
                save_answer(
                    None,
                    question=question,
                    answer=str(spec.get("guidance") or ""),
                    wordings=str(wordings),
                    actor=actor,
                    request=request,
                    guidance=True,
                )
            except (AlreadyAnswered, WordingTaken):  # the guide holds it as an exact answer
                done["kept"] += 1
                continue
            except GuideError as exc:
                name = question.strip()[:60] or "(no question)"
                raise GuideError(f'Guidance "{name}": {exc} Nothing was imported.') from None
            guided.add(question.strip().lower())
            done["added"] += 1
        now = current()
        for key in data.get("switch_off") or []:
            entry = now.get(str(key))
            # A topic the board had already filled is never switched off; one filled from this
            # file and listed as switched off was exported that way (its answers kept, #328).
            if (filled(entry) and str(key) not in filled_now) or (
                entry is not None and entry.switched_off
            ):
                done["kept"] += 1
                continue
            try:
                switch(str(key), off=True, actor=actor, request=request)
                done["off"] += 1
            except GuideError:
                done["skipped"] += 1
    from audit.services import record_event

    record_event(
        "community_guide.imported",
        actor=None if actor is policy.SYSTEM else actor,
        request=request,
        metadata={k: done[k] for k in ("filled", "added", "off")},
    )
    return done


def _answer_identity(question: str, answer: str) -> tuple[str, str]:
    return (" ".join(question.split()).lower(), " ".join(answer.split()).lower())


def export_answers(*, actor, request=None) -> dict:
    """The guide as a file of answers, in the format ``import_answers`` reads (owner
    2026-12-19: "add an export of the answers as well"): every filled topic with its values
    under the field labels (a switched-off topic's too, so its answers come back with it,
    catch-up #328 SIR-509), the board's own questions and answers, and the topics switched
    off. Importing it into an empty guide gives the same guide back, except ``checked_on``:
    it is there for the reader, and an import counts as checked on the day it is imported
    (so the next check falls due from then)."""
    policy.require(actor, EDIT)
    now = current()
    out_topics: dict = {}
    for topic in topics():
        entry = now.get(topic.key)
        kept_off = entry is not None and entry.switched_off and not entry.removed
        if not filled(entry) and not (
            kept_off
            and (any(str(v).strip() for v in (entry.values or {}).values()) or entry.note.strip())
        ):
            continue
        values = {
            f.label: str(entry.values.get(f.key, ""))
            for f in topic.fields
            if str(entry.values.get(f.key, "")).strip()
        }
        spec = {"values": values}
        for name in ("note", "runner", "link"):
            if getattr(entry, name):
                spec[name] = getattr(entry, name)
        spec["check_months"] = entry.check_months
        if entry.checked_on:
            spec["checked_on"] = entry.checked_on.isoformat()
        out_topics[topic.key] = spec
    answers = []
    for entry in sorted(
        (e for e in now.values() if e.key.startswith(QA_PREFIX) and filled(e)),
        key=lambda e: int(e.key[len(QA_PREFIX) :]) if e.key[len(QA_PREFIX) :].isdigit() else 0,
    ):
        spec = {
            "question": entry.question,
            "answer": entry.note,
            "section": entry.section,
            "wordings": [w for w in (entry.wordings or "").splitlines() if w.strip()],
        }
        for name in ("runner", "link"):
            if getattr(entry, name):
                spec[name] = getattr(entry, name)
        spec["check_months"] = entry.check_months
        if entry.checked_on:
            spec["checked_on"] = entry.checked_on.isoformat()
        answers.append(spec)
    switched_off = sorted(
        k for k, e in now.items() if not k.startswith(QA_PREFIX) and e.switched_off
    )
    guidance = [
        {"question": it.question, "guidance": it.note, "wordings": it.wordings}
        for it in guidance_items()
    ]
    data = {
        "version": FILE_VERSION,
        "topics": out_topics,
        "answers": answers,
        "switch_off": switched_off,
    }
    if guidance:
        data["guidance"] = guidance
    from audit.services import record_event

    record_event(
        "community_guide.exported",
        actor=None if actor is policy.SYSTEM else actor,
        request=request,
        metadata={"topics": len(out_topics), "answers": len(answers), "off": len(switched_off)},
    )
    return data


# --- Questions Acorn couldn't answer ----------------------------------------------------------

STOP = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "can",
        "could",
        "do",
        "does",
        "for",
        "from",
        "get",
        "got",
        "has",
        "have",
        "how",
        "i",
        "if",
        "in",
        "is",
        "it",
        "its",
        "me",
        "my",
        "of",
        "on",
        "or",
        "our",
        "should",
        "the",
        "there",
        "this",
        "to",
        "us",
        "was",
        "we",
        "what",
        "whats",
        "when",
        "where",
        "which",
        "who",
        "whos",
        "why",
        "will",
        "with",
        "would",
        "you",
        "your",
        "any",
        "about",
        "tell",
        "know",
        "need",
    ]
)


def words_of(text: str) -> list[str]:
    out = []
    for w in re.findall(r"[a-z]+", (text or "").lower()):
        if len(w) > 2 and w not in STOP:
            out.append(w[:-1] if w.endswith("s") and len(w) > 4 else w)
    return out


def _stem(w: str) -> str:
    return w[:-1] if w.endswith("s") and len(w) > 4 else w


def topic_for(words: set[str]):
    """The ready-made topic that best answers these words. Each shared word counts 1/n,
    n being how many topics use it, so a common word ("nearby", "call") alone never
    picks a topic; a rare one ("library") or two fairly common ones ("dog park") do."""
    all_topics = topics()
    df: dict[str, int] = {}
    stems = {}
    for topic in all_topics:
        tw = {_stem(w) for w in topic.words}
        stems[topic.key] = tw
        for w in tw:
            df[w] = df.get(w, 0) + 1
    best, score = None, 0.0
    for topic in all_topics:
        hits = words & stems[topic.key]
        s = sum(1 / df[w] for w in hits)
        if s > score:
            best, score = topic, s
    return best if score >= 0.5 else None


@dataclass
class Gap:
    """A group of questions Acorn couldn't answer, which may mean the same thing."""

    question: str  # the most common wording
    count: int
    wordings: list
    topic: object = None  # a ready-made topic that would answer it (blank today)
    rule_like: bool = False  # about a rule, not a fact
    guided: bool = False  # the board's guidance for it led to no answer


RULE_TOPICS = re.compile(
    r"\b(allowed|permitted|can i (put|park|build|keep|fly|have|paint|install)|how (tall|high|many)|"
    r"rules?\b)",
    re.I,
)


def _board_questions(now: dict, prefix: str) -> dict:
    """Every live board question and wording of one kind, lower case, as saved (cut to
    ``MAX_QUESTION``), with the number of its saved copy."""
    out: dict = {}
    for e in now.values():
        if not e.key.startswith(prefix) or e.removed:
            continue
        for w in [e.question, *(e.wordings or "").splitlines()]:
            if w.strip():
                key = w.strip().lower()
                out[key] = max(out.get(key, 0), e.pk)
    return out


def guidance_marks(used) -> str:
    """What a question left unanswered keeps of the guidance in play: "Guidance for Acorn
    (12, 15)", the numbers of the saved copies. No time: a question keeps its day only."""
    numbers = ", ".join(str(it.entry.pk) for it in used)
    return f"{GUIDANCE_MARK} ({numbers})"


GUIDANCE_MARK = "Guidance for Acorn"


def _marked(sources: str) -> set[int]:
    if not (sources or "").startswith(GUIDANCE_MARK + " ("):
        return set()
    return {int(n) for n in re.findall(r"\d+", sources)}


def _as_saved(text) -> str:
    """A question or wording as it is saved and compared: trimmed, cut to ``MAX_QUESTION``,
    trimmed again (a cut can end on a space), lower case."""
    return (text or "").strip()[:MAX_QUESTION].strip().lower()


def answered_words(text: str) -> str:
    """Why a new answer to this question is refused, "" when nothing stands in its way: the
    board's exact answer has it, or its guidance for Acorn, which is taken down or changed
    first (catch-up #545), so that Acorn never has both."""
    now, asked = current(), _as_saved(text)
    for prefix in (QA_PREFIX, GUIDANCE_PREFIX):
        if asked in _board_questions(now, prefix):
            return _taken_words(text, prefix, guidance=False)
    return ""


def answer_to(text: str, *, guidance: bool = False):
    """The live board answer (its entry) that has this question or wording, or None. With
    ``guidance``, the board's guidance for Acorn that has it."""
    want, prefix = _as_saved(text), GUIDANCE_PREFIX if guidance else QA_PREFIX
    for e in current().values():
        live = e.key.startswith(prefix) and not e.removed
        if live and want in map(_as_saved, [e.question, *(e.wordings or "").splitlines()]):
            return e
    return None


def _taken_words(text: str, prefix: str, *, guidance: bool, wording: bool = False) -> str:
    """The refusal, by which kind (``prefix``) has the question; ``guidance``: what is added."""
    which = f'"{text.strip()[:80]}"' if wording else "that question"
    if prefix == GUIDANCE_PREFIX:
        then = "" if guidance else ", or take it down there first and then add the exact answer"
        return (
            f"The board already gave guidance for Acorn on {which}. Change it in the "
            f"Community guide{then}."
        )
    if guidance:
        return (
            f"The Community guide already has an exact answer to {which}. Change it there, or "
            "take it down first and then give the guidance."
        )
    return f"{which[:1].upper()}{which[1:]} already has an answer in the Community guide."


def _refuse_taken(now: dict, texts: list[str], *, guidance: bool, same_kind: bool = False) -> None:
    """Refuse a question or other wording the other kind already has: an exact answer beside
    guidance for Acorn, or the other way round (#553); ``same_kind``: or its own kind.
    ``texts``: the question first ("" when it isn't new)."""
    other = QA_PREFIX if guidance else GUIDANCE_PREFIX
    prefixes = (QA_PREFIX, GUIDANCE_PREFIX) if same_kind else (other,)
    for prefix in prefixes:
        taken = _board_questions(now, prefix)
        for n, text in enumerate(texts):
            if text.strip() and _as_saved(text) in taken:
                error = WordingTaken if n else AlreadyAnswered
                raise error(_taken_words(text, prefix, guidance=guidance, wording=bool(n)))


def is_answered(text: str) -> bool:
    """The board's exact answer or its guidance already has this question or wording."""
    return bool(answered_words(text))


# A question is kept with the home's number taken out ("What does [removed] have open?").
_REMOVED_HOME = re.compile(r"(?:\b(?:lot|home|house|property|unit)\s+)?\[removed\]", re.I)


def gaps(today=None, limit: int = 20, since=None) -> list[Gap]:
    """Questions Acorn found nothing for in the kept questions (``assistant.keep_days``),
    grouped by meaning: by the blank ready-made topic that would answer them, else by their
    words. Groups whose topic is answered now are left out; most asked first. A question
    the board gave guidance for is left out, unless that guidance as it stands was already in
    play and still led to no answer (``guidance_marks``, catch-up #545). ``since``
    (a datetime) keeps only questions asked from then (Helper insights' period)."""
    from community import assistant_mine
    from community.models import AssistantQuestion

    # Never one past its keeping time that the daily purge hasn't removed yet (#412).
    from community.rules import rule

    keep = int(rule("assistant.keep_days") or 0)
    asked = AssistantQuestion.objects.filter(
        outcome="not_found", asked_at__gte=timezone.now() - datetime.timedelta(days=keep)
    )
    if since is not None:
        asked = asked.filter(asked_at__gte=since)
    rows = asked.values_list("text", "sources")
    now = current()
    answered_qs = _board_questions(now, QA_PREFIX)
    guided_qs = _board_questions(now, GUIDANCE_PREFIX)
    live_guidance = {
        e.pk for e in now.values() if e.key.startswith(GUIDANCE_PREFIX) and not e.removed
    }
    groups: dict[str, dict] = {}
    for text, sources in rows:
        text = (text or "").strip()
        # As saved: a question or wording is kept cut to MAX_QUESTION characters.
        saved = _as_saved(text)
        if not text or saved in answered_qs:
            continue
        guided = guided_qs.get(saved)
        marked = _marked(sources)
        if guided is not None and guided not in marked:
            continue
        # A question about the asker's own account ("When is my next payment") is the portal's
        # to answer from their records, never the guide's (owner 2026-12-21).
        kind = assistant_mine.quick_intent(_REMOVED_HOME.sub("lot 1", text))
        if kind in assistant_mine.FROM_RECORDS:
            continue
        words = set(words_of(text))
        if not words:
            continue
        # A rule-shaped question ("Can I park my RV...") belongs to the governing documents,
        # never to a fact topic that happens to share a word.
        topic = None if RULE_TOPICS.search(text) else topic_for(words)
        if topic is not None:
            if filled(now.get(topic.key)) or (now.get(topic.key) and now[topic.key].switched_off):
                continue
            gk = f"t:{topic.key}"
        else:
            gk = "w:" + " ".join(sorted(words)[:3])
        g = groups.setdefault(gk, {"topic": topic, "texts": {}, "guided": set()})
        # Also guidance for a similar wording that was in play and still stands (#553).
        if guided is not None or marked & live_guidance:
            g["guided"].add(text)
        g["texts"][text] = g["texts"].get(text, 0) + 1
    out = []
    for g in groups.values():
        ranked = sorted(g["texts"].items(), key=lambda kv: (-kv[1], kv[0]))
        first = ranked[0][0]
        out.append(
            Gap(
                question=first,
                count=sum(n for _, n in ranked),
                wordings=[t for t, _ in ranked],
                topic=g["topic"],
                rule_like=bool(RULE_TOPICS.search(first)),
                guided=first in g["guided"],
            )
        )
    out.sort(key=lambda g: (-g.count, g.question))
    return out[:limit]
