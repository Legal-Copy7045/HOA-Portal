"""Governing documents read into the Setup guide (the setup wizard, D103).

The board lists the association's Declaration, Bylaws, Rules and Regulations
and amendments (uploaded through the document library's own upload path, or
picked from documents already there), then asks Gemini to read them. The
reading is a background job (``community.tasks.read_governing_documents``)
that sends the scanned-clean files (or their extracted text) with the list of
governing rules and gets back, for each rule the documents answer, a value,
the document, section and page, a short quote and a confidence.

Nothing the reader says is trusted: every item is checked here (a known rule
key, a value that passes the rule's own input rules and limits, a known
document, a page that exists, a quote that really is in that document's text
where the text can be extracted) and anything else is dropped. What is left
is stored as append-only ``RuleProposal`` rows and shown beside each setting
in the wizard. Nothing is applied until a board member confirms it (as
proposed, or edited), which saves the rule through ``services.set_rule``
with the citation filled from the proposal; a decision is a new
``RuleProposalDecision`` row. Logs and audit events carry rule keys, ids and
counts only, never document text or quotes.

Who: the board (``community.manage_rules``), like every wizard step. The
manager uploads governing documents in the library but does not decide
settings.
"""

from __future__ import annotations

import datetime
import io
import logging
import re
import unicodedata
import zipfile
from dataclasses import dataclass, field
from xml.sax.handler import (  # nosec B406 - names only; defusedxml parses
    ContentHandler,
    feature_namespaces,
)

from django.db import IntegrityError, transaction
from django.utils import timezone

from audit.services import record_event
from core import policy
from core.text import single_line

log = logging.getLogger(__name__)

PERMISSION = "community.manage_rules"
FOLDER_NAME = "Governing documents"
SINGLE_KINDS = ("declaration", "bylaws", "rules")
AMENDMENT = "amendment"
# Library categories the uploads are filed under (records retention keeps both).
CATEGORY = {
    "declaration": "governing",
    "bylaws": "governing",
    "amendment": "governing",
    "rules": "policies",
}
DEFAULT_TITLES = {
    "declaration": "Declaration",
    "bylaws": "Bylaws",
    "rules": "Rules and Regulations",
    "amendment": "Amendment to the Declaration",
}
# Rule groups never proposed from the documents: security floors and server
# thresholds are the portal's own, not the covenants'.
NOT_FROM_DOCUMENTS = frozenset({"Account recovery", "Server warnings", "Go-live grace period"})
# Single rules never proposed from the documents: the everyday name for the
# charge is the board's plain-words choice, never the covenants' title
# (D-EVERYDAY-TERM).
KEYS_NOT_FROM_DOCUMENTS = frozenset({"charge.everyday_term"})
HIGH_CONFIDENCE = 80
MIN_QUOTE = 12  # shorter quotes ("15 days") match anywhere: not a check
MAX_QUOTE = 300
MAX_SECTION = 80
MAX_VALUE = 60
FILE_LIMIT = 15 * 1024 * 1024  # a document larger than this is not read
INLINE_LIMIT = 10 * 1024 * 1024  # files sent as they are, together (base64 adds a third)
TEXT_BATCH = 400_000  # characters of extracted text per request
MAX_PAGES = 500
MAX_ITEMS = 400
STALE_MINUTES = 30  # a queued or running reading older than this no longer blocks


class DocReadError(ValueError):
    """A refusal people can read."""


def _dues_default():
    from ledger.services import dues_default_effective

    return dues_default_effective()


def _models():
    from community import models

    return models


# --- Which documents ---------------------------------------------------------------------


@dataclass
class Sources:
    single: dict = field(default_factory=dict)  # kind -> Document or None
    amendments: list = field(default_factory=list)

    def all(self) -> list[tuple[str, object]]:
        out = [(k, self.single[k]) for k in SINGLE_KINDS if self.single.get(k) is not None]
        return out + [(AMENDMENT, d) for d in self.amendments]

    @property
    def count(self) -> int:
        return len(self.all())


def sources() -> Sources:
    """The documents listed now: the newest ADDED row of each single kind
    (unless taken off since), and every amendment added and not removed.
    Archived documents drop out."""
    from documents.models import Document

    m = _models()
    single: dict[str, int | None] = dict.fromkeys(SINGLE_KINDS)
    amendments: dict[int, bool] = {}
    for row in m.GoverningSource.objects.order_by("at", "id"):
        added = row.action == m.GoverningSource.Action.ADDED
        if row.kind == AMENDMENT:
            if added:
                amendments[row.document_id] = True
            else:
                amendments.pop(row.document_id, None)
        elif added:
            single[row.kind] = row.document_id
        elif single.get(row.kind) == row.document_id:
            single[row.kind] = None
    ids = {i for i in single.values() if i} | set(amendments)
    docs = {
        d.pk: d
        for d in Document.objects.unscoped("governing documents for setup")
        .filter(pk__in=ids, archived=False)
        .select_related("current_version")
    }
    return Sources(
        single={k: docs.get(i) if i else None for k, i in single.items()},
        amendments=[docs[i] for i in amendments if i in docs],
    )


def _require(actor) -> None:
    policy.require(actor, PERMISSION)


def governing_folder(*, actor):
    """The library's "Governing documents" folder (all owners), made on first use."""
    from documents import services as documents
    from documents.models import Folder, Visibility

    folder = Folder.objects.filter(name=FOLDER_NAME, parent__isnull=True).first()
    if folder is not None:
        return folder
    return documents.create_folder(name=FOLDER_NAME, visibility=Visibility.OWNERS, actor=actor)


def library_choices(user):
    """Documents the board may list as governing documents: community-wide or
    board-only, not archived, with a file. Never one home's or a committee's."""
    from documents.models import Document, Visibility

    return (
        Document.objects.for_user(user)
        .filter(
            archived=False,
            current_version__isnull=False,
            visibility__in=[Visibility.OWNERS, Visibility.BOARD],
        )
        .order_by("title")
    )


def _check_kind(kind: str) -> None:
    if kind not in SINGLE_KINDS and kind != AMENDMENT:
        raise DocReadError("Choose which governing document this is.")


def add_source(kind: str, document, *, actor, request=None):
    """List a library document as the Declaration, Bylaws, Rules and
    Regulations, or an amendment."""
    _require(actor)
    _check_kind(kind)
    if not library_choices(actor).filter(pk=document.pk).exists():
        raise DocReadError(
            "Choose a community-wide or board document from the library (not one home's "
            "or a committee's, and not archived)."
        )
    m = _models()
    with transaction.atomic():
        row = m.GoverningSource.objects.create(kind=kind, document=document, by=actor)
        record_event(
            "setup.governing_document_added",
            actor=actor,
            request=request,
            target=document,
            metadata={"kind": kind},
        )
        _read_if_scanned(document, actor, request)
    return row


def _read_if_scanned(document, actor, request) -> None:
    """A listed PDF is read in the background when it turns out to be a scan
    (D-SCAN-TEXT): queued now when its malware scan has passed, otherwise by
    the sweep once it has."""
    from community import scantext

    scantext.queue(document, actor=actor, request=request)


def remove_source(kind: str, document, *, actor, request=None):
    """Take a document off the list (it stays in the library)."""
    _require(actor)
    _check_kind(kind)
    listed = sources()
    on_list = (
        any(d.pk == document.pk for d in listed.amendments)
        if kind == AMENDMENT
        else getattr(listed.single.get(kind), "pk", None) == document.pk
    )
    if not on_list:
        raise DocReadError("That document is not on the list.")
    m = _models()
    with transaction.atomic():
        row = m.GoverningSource.objects.create(
            kind=kind, document=document, action=m.GoverningSource.Action.REMOVED, by=actor
        )
        record_event(
            "setup.governing_document_removed",
            actor=actor,
            request=request,
            target=document,
            metadata={"kind": kind},
        )
    return row


def upload(kind: str, file, *, title: str = "", board_only: bool = False, actor, request=None):
    """Upload through the document library's own path (type check, size
    limit, malware scan, private storage, versions). A Declaration, Bylaws
    or Rules already listed gets a new version; otherwise a new document is
    filed in "Governing documents" (all owners), or kept board-only."""
    from documents import services as documents
    from documents.models import Visibility

    _require(actor)
    _check_kind(kind)
    current = sources().single.get(kind) if kind in SINGLE_KINDS else None
    try:
        with documents.keeps_infected(actor, request), transaction.atomic():
            if current is not None:
                if board_only and current.visibility != Visibility.BOARD:
                    # A new version keeps the document's visibility: owners
                    # would see a file chosen as board only (CodeRabbit sweep).
                    raise DocReadError(
                        "The listed document is open to owners, so a new version would be "
                        "too. Upload it without Board only, or remove the listed one first."
                    )
                documents.add_version(
                    current,
                    file=file,
                    note="Uploaded in the Setup guide",
                    actor=actor,
                    request=request,
                )
                current.refresh_from_db(fields=["current_version"])
                _read_if_scanned(current, actor, request)
                return current
            folder = None if board_only else governing_folder(actor=actor)
            document = documents.create_document(
                title=single_line(title)[:200] or DEFAULT_TITLES[kind],
                category=CATEGORY[kind],
                visibility=Visibility.BOARD if board_only else Visibility.OWNERS,
                folder=folder,
                file=file,
                actor=actor,
                request=request,
            )
            add_source(kind, document, actor=actor, request=request)
    except documents.DocumentError as exc:
        raise DocReadError(str(exc)) from exc
    return document


def readable(document) -> tuple[bool, str]:
    """Whether the document's current file may be read: present, passed the
    scan rule, not disposed of, and not too large."""
    from documents.services import downloadable

    version = document.current_version
    if version is None:
        return False, "No file."
    if not downloadable(version):
        return False, "Waiting for its malware scan."
    if version.size > FILE_LIMIT:
        return False, "Too large to read (15 MB at most)."
    return True, ""


def downloadable_now(version) -> bool:
    """Passed its malware scan and not disposed of (no size limit)."""
    from documents.services import downloadable

    return downloadable(version)


# --- Readings ----------------------------------------------------------------------------


def ai_ready() -> bool:
    from core import ai

    return ai.papers_ready()


def latest_reading():
    return _models().DocumentReading.objects.order_by("-created_at", "-id").first()


def current_reading():
    """The newest finished reading: its proposals are the ones shown."""
    m = _models()
    return (
        m.DocumentReading.objects.filter(state=m.DocumentReading.State.DONE)
        .order_by("-created_at", "-id")
        .first()
    )


def _in_progress():
    m = _models()
    since = timezone.now() - datetime.timedelta(minutes=STALE_MINUTES)
    return m.DocumentReading.objects.filter(
        state__in=[m.DocumentReading.State.QUEUED, m.DocumentReading.State.RUNNING],
        created_at__gte=since,
    ).first()


def request_reading(*, actor, request=None):
    """Queue a reading of every listed document that may be read."""
    _require(actor)
    from core import ai

    if ai.papers_stopped():
        raise DocReadError(ai.NOT_CONFIRMED)
    if not ai_ready():
        raise DocReadError(
            "Reading the documents needs the Gemini key: a sysadmin enters it on System "
            "status, Keys and connections."
        )
    listed = sources().all()
    if not any(readable(doc)[0] for _kind, doc in listed):
        raise DocReadError(
            "Add the Declaration, Bylaws or Rules and Regulations first (each file must "
            "pass its malware scan)."
        )
    if _in_progress() is not None:
        raise DocReadError("The documents are being read already. Refresh in a minute.")
    m = _models()
    with transaction.atomic():
        reading = m.DocumentReading.objects.create(requested_by=actor)
        record_event(
            "setup.document_reading_requested",
            actor=actor,
            request=request,
            target=reading,
            metadata={"documents": len(listed)},
        )
    from community.tasks import read_governing_documents

    transaction.on_commit(lambda: read_governing_documents.defer(reading_id=reading.pk))
    return reading


# --- Text of a document ------------------------------------------------------------------


def extract_pages(data: bytes, content_type: str) -> list[str] | None:
    """The document's text, page by page, or None when it has none (a scan,
    an image, an unreadable or encrypted file). Hostile input is expected:
    any failure is "no text"."""
    try:
        if content_type == "application/pdf":
            return _pdf_pages(data)
        if content_type == "text/plain":
            text = data.decode("utf-8", errors="replace")
            pages = text.split("\f")[:MAX_PAGES]
            return pages if any(p.strip() for p in pages) else None
        if content_type.endswith("wordprocessingml.document"):
            return _docx_pages(data)
    except Exception as exc:  # hostile or broken file: no text, never a crash
        log.warning("governing document text unreadable", extra={"exc_type": type(exc).__name__})
        return None
    return None


def version_pages(version, data: bytes) -> list[str] | None:
    """A version's text page by page: the checked reading of a scan when it
    has one (D-SCAN-TEXT: agreed and checked lines only), else the file's own
    text."""
    from community import scantext

    return scantext.pages_for(version) or extract_pages(data, version.content_type)


def _pdf_pages(data: bytes) -> list[str] | None:
    import pypdf

    reader = pypdf.PdfReader(io.BytesIO(data))
    if reader.is_encrypted and not reader.decrypt(""):
        return None
    pages = []
    for i, page in enumerate(reader.pages):
        if i >= MAX_PAGES:
            break
        try:
            pages.append(page.extract_text() or "")
        except Exception:  # one bad page: no text for it
            pages.append("")
    return pages if any(p.strip() for p in pages) else None


class _WordText(ContentHandler):
    """The words of a Word file's paragraphs, a line for each."""

    NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"

    def __init__(self):
        super().__init__()
        self.out: list[str] = []
        self.in_text = 0
        self.started = False

    def startElementNS(self, name, qname, attrs):
        if name == (self.NS, "t"):
            self.in_text += 1
        elif name == (self.NS, "p"):
            if self.started:
                self.out.append("\n")
            self.started = True

    def endElementNS(self, name, qname):
        if name == (self.NS, "t"):
            self.in_text -= 1

    def characters(self, content):
        if self.in_text:
            self.out.append(content)


def _docx_pages(data: bytes) -> list[str] | None:
    from defusedxml import sax

    handler = _WordText()
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        info = archive.getinfo("word/document.xml")
        if info.file_size > 20 * 1024 * 1024:
            return None
        # Read as a stream, each letter once: a small file can hold millions of
        # parts, or paragraphs inside paragraphs, and an emailed one is read by
        # itself (D-EMAIL-DOC).
        parser = sax.make_parser()
        parser.setFeature(feature_namespaces, True)
        parser.setContentHandler(handler)
        with archive.open(info) as part:
            parser.parse(part)
    text = "".join(handler.out)
    return [text] if text.strip() else None


_QUOTES = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2013": "-",
        "\u2014": "-",
        "\u00a0": " ",
        "\u00ad": "",
    }
)


def normalize(text: str) -> str:
    """Text as compared: compatibility forms, one kind of quote and dash, no
    hyphenation at line ends, case and spacing ignored."""
    text = unicodedata.normalize("NFKC", text or "").translate(_QUOTES)
    text = re.sub(r"(\w)-[ \t]*\n[ \t]*(\w)", r"\1\2", text)
    return " ".join(text.casefold().split())


def check_quote(quote: str, page: int | None, pages: list[str] | None) -> tuple[str, int | None]:
    """(quote check, page): whether the quote occurs on the page given, on
    another page (which is then the page), or not at all."""
    m = _models()
    qc = m.RuleProposal.QuoteCheck
    if not pages:
        return qc.NO_TEXT, page
    wanted = normalize(quote)
    if len(wanted) < MIN_QUOTE:
        return qc.NOT_FOUND, page
    normalized = [normalize(p) for p in pages]
    if page and 1 <= page <= len(pages) and wanted in normalized[page - 1]:
        return qc.FOUND, page
    for i, text in enumerate(normalized, start=1):
        if wanted in text:
            return qc.OTHER_PAGE, i
    # A quote running over a page break.
    joined = " ".join(normalized)
    if wanted in joined:
        return qc.OTHER_PAGE, page
    return qc.NOT_FOUND, page


# --- What is asked, and checking what comes back ----------------------------------------


def _allowed(spec) -> str:
    from community import rules

    limits = []
    if spec.minimum is not None:
        limits.append(f"at least {spec.minimum}")
    if spec.maximum is not None:
        top = (
            rules.bp_display(spec.maximum) + "%"
            if spec.kind == rules.BASIS_POINTS
            else spec.maximum
        )
        limits.append(f"at most {top}")
    words = {
        rules.CENTS: "an amount in dollars and cents, e.g. 25.00",
        rules.DAYS: "a whole number of days, e.g. 30",
        rules.INT: "a whole number, e.g. 3",
        rules.PERCENT: "a whole percent from 0 to 100, e.g. 51",
        rules.BASIS_POINTS: "a percent with up to two decimals, e.g. 2.5",
        rules.BOOL: "yes or no",
        rules.TEXT: "one or two plain words, e.g. Assessment",
        rules.DATE: "a date as YYYY-MM-DD, e.g. 2027-01-31",
    }[spec.kind]
    if spec.kind == rules.TEXT and spec.key not in rules.TERM_RULES:
        words = f"plain text on one line, at most {rules.TEXT_MAX} characters"
    if spec.choices:
        # A choice rule (0.48.0, e.g. board.action_without_meeting): only
        # these keys, so the reader cannot invent a value the rule refuses.
        keys = "; ".join(f"{k} ({label})" for k, label in spec.choices)
        if spec.multiple:
            words = "one or more of these keys, separated by commas, or none: " + keys
        else:
            words = "exactly one of these keys: " + keys
    return words + (f" ({', '.join(limits)})" if limits else "")


def catalogue() -> list[dict]:
    """The rules sent to the reader: key, label, kind, help and the form
    the value must take. Public portal wording only; no data."""
    from community.rules import REGISTRY

    return [
        {
            "key": spec.key,
            "label": spec.shown_label,
            "kind": spec.kind,
            "help": spec.shown_help[:300],
            "allowed": _allowed(spec),
        }
        for spec in REGISTRY.values()
        if spec.group not in NOT_FROM_DOCUMENTS and spec.key not in KEYS_NOT_FROM_DOCUMENTS
    ]


def parse_value(spec, raw) -> str:
    """The stored value for what the reader returned, through the rule's own
    input rules and limits (rule_input.to_stored, rules.validate_value).
    ValueError when it does not fit."""
    from community import rules
    from community.rule_input import to_stored

    if isinstance(raw, bool):
        raw = "yes" if raw else "no"
    if isinstance(raw, int | float):
        raw = str(raw)
    if not isinstance(raw, str):
        raise ValueError("not a value")
    text = single_line(raw)
    if not text or len(text) > MAX_VALUE:
        raise ValueError("empty or too long")
    if spec.kind in (rules.DAYS, rules.INT):
        m = re.fullmatch(
            r"([0-9]{1,6})(?:\s*(?:business |calendar )?days?)?", text, flags=re.IGNORECASE
        )
        if not m:
            raise ValueError("not a whole number")
        text = m.group(1)
    elif spec.kind == rules.BOOL:
        word = text.strip(" .").lower()
        if word in ("yes", "true", "1"):
            text = "true"
        elif word in ("no", "false", "0"):
            text = "false"
        else:
            raise ValueError("not yes or no")
    stored = to_stored(spec, text)
    value = rules.validate_value(spec.key, stored)
    if value == "":
        raise ValueError("empty")
    return value


def _int(value, low: int, high: int) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        number = int(str(value).strip())
    except ValueError:
        return None
    return number if low <= number <= high else None


@dataclass
class Prepared:
    """One document as read: its ref for the reader, and its text."""

    ref: str
    kind: str
    document: object
    version: object
    data: bytes
    content_type: str
    pages: list[str] | None


def citation_for(kind: str, section: str, page: int | None) -> str:
    from community.models import GoverningSource

    label = GoverningSource.Kind(kind).label
    parts = [label + (f" {section}" if section else "")]
    if page:
        parts.append(f"p. {page}")
    return ", ".join(parts)[:200]


def validate_items(items, prepared: dict[str, Prepared]) -> tuple[list[dict], int]:
    """Keep only what checks out; (proposals, number dropped). One proposal
    per rule: the most confident, a verified quote first."""
    from community.rules import REGISTRY

    allowed = {c["key"] for c in catalogue()}
    m = _models()
    best: dict[str, dict] = {}
    dropped = 0
    if not isinstance(items, list):
        return [], 0
    for item in items[:MAX_ITEMS]:
        if not isinstance(item, dict):
            dropped += 1
            continue
        key = item.get("key")
        doc = prepared.get(str(item.get("document", "")).strip().upper())
        if not isinstance(key, str) or key not in allowed or doc is None:
            dropped += 1
            continue
        spec = REGISTRY[key]
        try:
            value = parse_value(spec, item.get("value"))
        except ValueError:
            dropped += 1
            continue
        pages = doc.pages
        page = _int(item.get("page"), 1, len(pages) if pages else 5000)
        quote = item.get("quote")
        quote = single_line(quote)[:MAX_QUOTE] if isinstance(quote, str) else ""
        section = item.get("section")
        section = single_line(section)[:MAX_SECTION] if isinstance(section, str) else ""
        confidence = _int(item.get("confidence"), 0, 100) or 0
        check, page = check_quote(quote, page, pages)
        proposal = {
            "key": key,
            "value": value,
            "source_kind": doc.kind,
            "document": doc.document,
            "version": doc.version,
            "section": section,
            "page": page,
            "quote": quote,
            "quote_check": check,
            "confidence": confidence,
            "citation": citation_for(doc.kind, section, page),
        }
        verified = check in (m.RuleProposal.QuoteCheck.FOUND, m.RuleProposal.QuoteCheck.OTHER_PAGE)
        rank = (verified, confidence)
        if key in best:
            dropped += 1
            if rank <= best[key]["_rank"]:
                continue
        proposal["_rank"] = rank
        best[key] = proposal
    out = []
    for proposal in best.values():
        proposal.pop("_rank")
        out.append(proposal)
    return out, dropped


def plan_batches(prepared: list[Prepared]) -> list[list[dict]]:
    """What each request sends. All the files as they are when every one is a
    PDF or image and together they are small enough; otherwise each
    document's text with its page marks (split by pages when long), and a
    file with no text on its own."""
    from core import ai

    def as_file(p):
        return {
            "ref": p.ref,
            "kind": _label(p.kind),
            "data": p.data,
            "content_type": p.content_type,
        }

    if all(p.content_type in ai.ALLOWED for p in prepared) and (
        sum(len(p.data) for p in prepared) <= INLINE_LIMIT
    ):
        return [[as_file(p) for p in prepared]]
    batches: list[list[dict]] = []
    current: list[dict] = []
    size = 0

    def flush():
        nonlocal current, size
        if current:
            batches.append(current)
        current, size = [], 0

    for p in prepared:
        if not p.pages:
            if p.content_type in ai.ALLOWED and len(p.data) <= INLINE_LIMIT:
                batches.append([as_file(p)])
            continue
        chunk: list[str] = []
        start = 1
        for i, text in enumerate(p.pages, start=1):
            piece = f"[Page {i}]\n{text}\n"[:TEXT_BATCH]
            if size + len(piece) > TEXT_BATCH and (chunk or current):
                if chunk:
                    current.append(_text_part(p, chunk, start))
                flush()
                chunk, start = [], i
            chunk.append(piece)
            size += len(piece)
        if chunk:
            current.append(_text_part(p, chunk, start))
    flush()
    return batches


def _text_part(p: Prepared, chunk: list[str], start: int) -> dict:
    label = _label(p.kind) + (f" (continued from page {start})" if start > 1 else "")
    return {"ref": p.ref, "kind": label, "text": "".join(chunk)}


def _label(kind: str) -> str:
    from community.models import GoverningSource

    return GoverningSource.Kind(kind).label


def run_reading(reading_id: int, *, reader=None) -> int:
    """The worker's job: read the listed documents and store what checks
    out. Returns the number of proposals. ``reader`` replaces the Gemini
    call only for the fictional demo data (community.demo.governing); its
    answer goes through the same checks."""
    m = _models()
    claimed = m.DocumentReading.objects.filter(
        pk=reading_id, state=m.DocumentReading.State.QUEUED
    ).update(state=m.DocumentReading.State.RUNNING)
    if not claimed:
        return 0
    reading = m.DocumentReading.objects.get(pk=reading_id)
    from core import ai

    try:
        return _read(reading, reader)
    except ai.AIError as exc:
        _fail(reading, str(exc))
    except Exception as exc:  # recorded as failed; the type only, never content
        log.warning("governing document reading failed", extra={"exc_type": type(exc).__name__})
        _fail(reading, f"Reading failed ({type(exc).__name__}). Try again later.")
    return 0


def _fail(reading, message: str) -> None:
    m = _models()
    m.DocumentReading.objects.filter(pk=reading.pk).update(
        state=m.DocumentReading.State.FAILED, error=message[:200], finished_at=timezone.now()
    )
    record_event(
        "setup.document_reading_done",
        target=reading,
        metadata={"proposals": 0, "dropped": 0, "documents": 0, "outcome": "failed"},
    )


def _read(reading, reader=None) -> int:
    from core import ai

    reader = reader or ai.read_governing_documents

    prepared: list[Prepared] = []
    meta = []
    for kind, document in sources().all():
        ok, why = readable(document)
        version = document.current_version
        entry = {
            "kind": kind,
            "document_id": document.pk,
            "version_id": getattr(version, "pk", None),
        }
        if not ok:
            meta.append({**entry, "skipped": why})
            continue
        with version.file.open("rb") as fh:
            data = fh.read(FILE_LIMIT + 1)
        if len(data) > FILE_LIMIT:
            meta.append({**entry, "skipped": "Too large to read (15 MB at most)."})
            continue
        pages = version_pages(version, data)
        ref = f"D{len(prepared) + 1}"
        prepared.append(Prepared(ref, kind, document, version, data, version.content_type, pages))
        meta.append({**entry, "ref": ref, "pages": len(pages) if pages else 0, "text": bool(pages)})
    if not prepared:
        raise ai.AIError("None of the listed documents can be read yet (each must pass its scan).")
    batches = plan_batches(prepared)
    if not batches:
        raise ai.AIError("The documents are too large to send and have no text to send instead.")
    items: list = []
    for batch in batches:
        found = reader(batch, catalogue())
        items.extend(found if isinstance(found, list) else [])
    proposals, dropped = validate_items(items, {p.ref: p for p in prepared})
    m = _models()
    with transaction.atomic():
        for proposal in proposals:
            m.RuleProposal.objects.create(reading=reading, **proposal)
        m.DocumentReading.objects.filter(pk=reading.pk).update(
            state=m.DocumentReading.State.DONE,
            documents=meta,
            proposed=len(proposals),
            dropped=dropped,
            finished_at=timezone.now(),
            error="",
        )
        record_event(
            "setup.document_reading_done",
            target=reading,
            metadata={
                "proposals": len(proposals),
                "dropped": dropped,
                "documents": len(prepared),
                "outcome": "done",
            },
        )
    return len(proposals)


# --- Proposals and decisions --------------------------------------------------------------


def pending(reading=None) -> dict:
    """Rule key -> the current reading's proposal no one has decided yet."""
    m = _models()
    reading = reading or current_reading()
    if reading is None:
        return {}
    rows = (
        m.RuleProposal.objects.filter(reading=reading, decision__isnull=True)
        .select_related("document", "version")
        .order_by("key")
    )
    return {p.key: p for p in rows}


def _current(proposal) -> None:
    reading = current_reading()
    if reading is None or proposal.reading_id != reading.pk:
        raise DocReadError("A newer reading replaced this proposal. Use the newer one.")


def confirm(
    proposal,
    *,
    actor,
    typed: str | None = None,
    citation: str | None = None,
    request=None,
    bulk: bool = False,
):
    """Save the proposal's value (or the person's edit of it) through
    ``services.set_rule``, citing where it came from. A new decision row."""
    from community import services
    from community.models import GoverningRule
    from community.rule_input import to_stored
    from community.rules import REGISTRY, validate_value

    _require(actor)
    _current(proposal)
    spec = REGISTRY.get(proposal.key)
    if spec is None:
        raise DocReadError("Unknown rule.")
    value = proposal.value
    if typed is not None:
        try:
            value = validate_value(spec.key, to_stored(spec, typed))
        except ValueError as exc:
            raise DocReadError(str(exc)) from exc
        if value == "":
            raise DocReadError("Enter a value, or reject the proposal.")
    cited = single_line(citation if citation is not None else "")[:200] or proposal.citation
    edited = value != proposal.value or cited != proposal.citation
    m = _models()
    row = GoverningRule.objects.filter(key=spec.key).first()
    try:
        with transaction.atomic():
            decision = m.RuleProposalDecision.objects.create(
                proposal=proposal,
                action=m.RuleProposalDecision.Action.EDITED
                if edited
                else m.RuleProposalDecision.Action.CONFIRMED,
                value=value,
                citation=cited,
                by=actor,
            )
            saved = services.set_rule(
                key=spec.key,
                value=value,
                citation=cited,
                notes=row.notes if row else "",
                actor=actor,
                request=request,
                # D149: a monthly {term} read from the documents starts next
                # month (this month while none is in effect).
                effective_month=_dues_default() if spec.key == "dues.monthly_cents" else None,
            )
            if not isinstance(saved, GoverningRule) and not _applied(saved):
                # A loosening waits (D168 addendum): nothing was recorded, so
                # neither is the decision; the proposal stays to act on
                # (0.60.1, full-check review BUG-002).
                raise DocReadError(
                    f"{spec.shown_label}: this value loosens a control, so it can't be confirmed "
                    "here. Change it on Community settings, where another board member agrees "
                    "or the board gets 24 hours' notice."
                )
            record_event(
                "setup.rule_proposal_confirmed",
                actor=actor,
                request=request,
                target=proposal,
                metadata={
                    "key": spec.key,
                    "edited": edited,
                    "quote_check": proposal.quote_check,
                    "confidence": proposal.confidence,
                    "bulk": bulk,
                },
            )
    except IntegrityError as exc:
        raise DocReadError("This proposal has already been dealt with.") from exc
    except services.CommunityError as exc:
        raise DocReadError(str(exc)) from exc
    return decision


def reject(proposal, *, actor, request=None):
    _require(actor)
    _current(proposal)
    m = _models()
    try:
        with transaction.atomic():
            decision = m.RuleProposalDecision.objects.create(
                proposal=proposal, action=m.RuleProposalDecision.Action.REJECTED, by=actor
            )
            record_event(
                "setup.rule_proposal_rejected",
                actor=actor,
                request=request,
                target=proposal,
                metadata={"key": proposal.key},
            )
    except IntegrityError as exc:
        raise DocReadError("This proposal has already been dealt with.") from exc
    return decision


def high_confidence(proposal) -> bool:
    """Eligible for "Confirm all shown": confident and its quote found."""
    return proposal.confidence >= HIGH_CONFIDENCE and proposal.quote_verified


def _applied(action) -> bool:
    """A loosening applied at once: in initial setup mode one board member
    with a fresh check completes it alone (D112, recorded as approved
    alone)."""
    from core import delayed

    try:
        return delayed.state(action).state == delayed.APPLIED
    except Exception:  # not a waiting change: treat as not saved
        return False


def confirm_shown(ids, *, actor, request=None) -> int:
    """Confirm the high-confidence proposals that were shown on the page
    (their ids come back from it). Each is checked again; anything decided,
    replaced or no longer high-confidence is left for a person."""
    _require(actor)
    wanted = {int(i) for i in ids if str(i).isdigit()}
    done = 0
    for proposal in pending().values():
        if proposal.pk in wanted and high_confidence(proposal):
            try:
                confirm(proposal, actor=actor, request=request, bulk=True)
            except DocReadError:
                continue
            done += 1
    return done
