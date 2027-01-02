"""The Annual Board Letter (D128): services.

Steps, each a board action through ``core.policy``:

1. ``start``: the facts sheet for a fiscal year that has ended, computed
   without AI (``governance.letter_facts``). The board edits it
   (``save_facts``; nothing personal is accepted) and approves it
   (``approve_facts``).
2. ``draft``: Gemini writes a draft from the approved facts sheet and a
   short style brief only (``core.ai.write_letter``); without a key, or when
   the service fails, the letter is written from the facts by template.
   Every number is checked against the sheet (``letter_draft.check_numbers``).
3. ``save_text``, ``choose_signer``, ``send_for_approval`` and ``decide``:
   the board edits the text, the signer is the current president (else the
   board's choice), and a board member other than the sender approves the
   exact text (its SHA-256).
4. ``sign_and_publish``: the signer signs (signed-in session, D168); the
   letter is filed in Documents ("Annual letters", every owner), emailed to
   owners who take notices by email (text and HTML), prepared as a paper
   mailing for the rest, shown on owners' dashboards for 60 days, and kept
   append-only with its SHA-256.

The board may choose not to send a year's letter (``skip_year``, with a
reason; owner 2026-12-15, D-LETTER-SKIP): nothing asks for it and a letter
already started is read only, until ``unskip_year`` (append-only
``LetterSkip``, the newest row for a year stands).

Audit events carry ids, counts and states only, never the text, a name or a
figure from the sheet.

Hooks for features merged later are marked ``INTEGRATOR``: the board agenda's
asynchronous "send for board approval" (``send_for_approval``), branded HTML
email (``email_html``) and the governance calendar (``CALENDAR_TOPIC``). The
PDF starts with the shared letterhead (``core.pdf.letterhead``, 0.52.0).
"""

from __future__ import annotations

import datetime
import hashlib
import logging
from dataclasses import dataclass

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from audit import actions as audit_actions
from audit.services import record_event
from core import pdf
from core.locks import lock
from core.policy import SYSTEM, can, require
from core.scoping import system_access
from core.site_name import short_name
from governance import letter_draft, letter_facts
from governance.models_letter import (
    ApprovalDecision,
    DraftSource,
    LetterSkip,
    LetterState,
    LetterTone,
    PresidentsLetter,
    PresidentsLetterApproval,
    PublishedLetter,
    PublishedLetterDelivery,
)

logger = logging.getLogger(__name__)

DASHBOARD_DAYS = 60
FOLDER_NAME = "Annual letters"
EDITABLE = (LetterState.FACTS, LetterState.DRAFTING, LetterState.BOARD_REVIEW, LetterState.APPROVED)

for _name, _text, _fields in (
    (
        "letter.started",
        "Annual Board Letter started",
        ("letter_id", "fiscal_year", "items", "left_out"),
    ),
    (
        "letter.facts_refreshed",
        "Annual Board Letter facts sheet computed again",
        ("letter_id", "items"),
    ),
    (
        "letter.facts_edited",
        "Annual Board Letter facts sheet edited",
        ("letter_id", "changed", "removed"),
    ),
    ("letter.facts_approved", "Annual Board Letter facts sheet approved", ("letter_id", "items")),
    (
        "letter.drafted",
        "Annual Board Letter drafted",
        ("letter_id", "source", "unverified", "fallback"),
    ),
    ("letter.text_saved", "Annual Board Letter text saved", ("letter_id", "unverified", "state")),
    ("letter.signer_chosen", "Annual Board Letter signer chosen", ("letter_id", "person_id")),
    ("letter.sent_for_approval", "Annual Board Letter sent for board approval", ("letter_id",)),
    (
        "letter.decided",
        "Annual Board Letter approved or returned",
        ("letter_id", "approval_id", "decision"),
    ),
    (
        "letter.published",
        "Annual Board Letter signed and published",
        ("letter_id", "published_id", "document_id", "paper_letters"),
    ),
    (
        "letter.emailed",
        "Annual Board Letter emailed to owners",
        ("published_id", "emailed", "paper"),
    ),
    (
        "letter.skipped",
        "Annual Board Letter not being sent this year",
        ("skip_id", "fiscal_year", "letter_id"),
    ),
    (
        "letter.unskipped",
        "Annual Board Letter being sent after all",
        ("skip_id", "fiscal_year", "letter_id"),
    ),
):
    audit_actions.register(audit_actions.ActionSpec(_name, _text, frozenset(_fields)))

APPROVE_RULE = "board_letter.approve"  # its approval rule (D181, core.approval_rules)


class LetterError(ValueError):
    """A step that cannot be taken as asked; the message is safe to show."""


def _user(actor):
    return None if actor is SYSTEM else actor


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def letter_text(title: str, body: str, signature: str) -> str:
    """The canonical text whose SHA-256 is kept with the published letter."""
    return f"{title.strip()}\n\n{body.strip()}\n\n{signature.strip()}\n"


def body_sha(letter: PresidentsLetter) -> str:
    return sha256(f"{letter.title.strip()}\n\n{letter.body.strip()}")


def default_title(fiscal_year: int) -> str:
    return f"Annual Board Letter: {fiscal_year} in review"


def _refuse_locked(letter: PresidentsLetter) -> None:
    if letter.state == LetterState.PUBLISHED:
        raise LetterError("This letter is published and can no longer change.")
    if skip_for(letter.fiscal_year) is not None:
        raise LetterError(SKIPPED_MESSAGE)


# --- Not sending a year's letter (owner 2026-12-15, D-LETTER-SKIP) --------------------

SKIPPED_MESSAGE = (
    "The board chose not to send this year's letter. Choose Send it after all to carry on."
)
CHANGED_MESSAGE = (
    "Someone else changed this letter while you were working on it. Open it again, then "
    "repeat your step."
)
REASON_MAX = 500


def _hold(letter: PresidentsLetter) -> None:
    """Inside a transaction: lock the letter's row and check the skip again,
    so a skip and a step on the letter never pass each other (0.116.0
    review BUG-001/002; ``skip_year`` locks the same row). A step that
    started from an older copy stops too: someone else's edit, approval or
    publication since is never written over."""
    stored = (
        PresidentsLetter.objects.unscoped("hold: board letters")
        .select_for_update()
        .values_list("updated_at", flat=True)
        .filter(pk=letter.pk)
        .first()
    )
    if stored != letter.updated_at:
        raise LetterError(CHANGED_MESSAGE)
    if skip_for(letter.fiscal_year) is not None:
        raise LetterError(SKIPPED_MESSAGE)


def skip_for(fiscal_year: int) -> LetterSkip | None:
    """The standing choice not to send ``fiscal_year``'s letter, if any."""
    latest = LetterSkip.objects.filter(fiscal_year=fiscal_year).first()
    return latest if latest is not None and latest.skipped else None


def skipped_years(years=None) -> dict[int, LetterSkip]:
    """Every year (of ``years``, when given) whose letter the board chose not
    to send (newest choice wins)."""
    out: dict[int, LetterSkip] = {}
    seen: set[int] = set()
    rows = LetterSkip.objects.select_related("decided_by")
    if years is not None:
        rows = rows.filter(fiscal_year__in=list(years))
    for row in rows:
        if row.fiscal_year in seen:
            continue
        seen.add(row.fiscal_year)
        if row.skipped:
            out[row.fiscal_year] = row
    return out


def skip_year(fiscal_year: int, *, reason: str, actor, request=None) -> LetterSkip:
    """Record that the board is not sending ``fiscal_year``'s letter, with
    its reason: My items stops asking to write, approve or sign it, and a
    letter already started stays as it is (read only) until the board
    chooses to send it after all."""
    require(actor, "letter.manage")
    reason = " ".join((reason or "").split())
    if not reason:
        raise LetterError("Say why the letter is not being sent this year.")
    if len(reason) > REASON_MAX:
        raise LetterError(f"Keep the reason under {REASON_MAX} characters.")
    if fiscal_year not in letter_facts.year_choices():
        raise LetterError("Choose a fiscal year that has ended.")
    with transaction.atomic():
        lock(LetterSkip, fiscal_year)
        # The letter's row lock orders this skip with any step on the letter (_hold).
        letter = (
            PresidentsLetter.objects.unscoped("skip year: board letters")
            .select_for_update()
            .filter(fiscal_year=fiscal_year)
            .first()
        )
        if letter is not None and letter.state == LetterState.PUBLISHED:
            raise LetterError("This year's letter is already published.")
        if skip_for(fiscal_year) is not None:
            raise LetterError("This year's letter is already marked as not being sent.")
        row = LetterSkip.objects.create(
            fiscal_year=fiscal_year, skipped=True, reason=reason, decided_by=_user(actor)
        )
        record_event(
            "letter.skipped",
            actor=actor,
            request=request,
            target=row,
            metadata={
                "skip_id": row.pk,
                "fiscal_year": fiscal_year,
                "letter_id": letter.pk if letter else None,
            },
        )
    return row


def unskip_year(fiscal_year: int, *, actor, request=None) -> LetterSkip:
    """The board will send ``fiscal_year``'s letter after all: the reminders
    come back and a letter already started carries on where it was."""
    require(actor, "letter.manage")
    with transaction.atomic():
        lock(LetterSkip, fiscal_year)
        if skip_for(fiscal_year) is None:
            raise LetterError("This year's letter is not marked as skipped.")
        letter = (
            PresidentsLetter.objects.unscoped("unskip year: board letters")
            .filter(fiscal_year=fiscal_year)
            .first()
        )
        row = LetterSkip.objects.create(
            fiscal_year=fiscal_year, skipped=False, decided_by=_user(actor)
        )
        record_event(
            "letter.unskipped",
            actor=actor,
            request=request,
            target=row,
            metadata={
                "skip_id": row.pk,
                "fiscal_year": fiscal_year,
                "letter_id": letter.pk if letter else None,
            },
        )
    return row


def _touch(letter: PresidentsLetter, *fields: str) -> None:
    """Save a step's change. Every change goes through here: under the
    letter's row lock with the skip checked again, so a skip recorded while
    a step was in flight stops it (0.116.0 review, Aikido)."""
    with transaction.atomic():
        _hold(letter)
        letter.updated_at = timezone.now()
        letter.save(update_fields=[*fields, "updated_at"])


def _count(sheet: dict) -> int:
    return sum(len(s.get("items", [])) for s in sheet.get("sections", []))


# --- 1. The facts sheet ------------------------------------------------------------------


def start(fiscal_year: int, *, actor, request=None) -> PresidentsLetter:
    """The letter for ``fiscal_year`` (made with its facts sheet if new)."""
    require(actor, "letter.manage")
    if fiscal_year not in letter_facts.year_choices():
        raise LetterError("Choose a fiscal year that has ended.")
    if skip_for(fiscal_year) is not None:
        raise LetterError(SKIPPED_MESSAGE)
    existing = (
        PresidentsLetter.objects.unscoped("start: board letters")
        .filter(fiscal_year=fiscal_year)
        .first()
    )
    if existing is not None:
        return existing
    sheet = letter_facts.build(fiscal_year)
    with transaction.atomic():
        # The same lock as skip_year: a skip recorded while the facts were
        # computed stops the start (0.116.0 review, Aikido).
        lock(LetterSkip, fiscal_year)
        if skip_for(fiscal_year) is not None:
            raise LetterError(SKIPPED_MESSAGE)
        existing = (
            PresidentsLetter.objects.unscoped("start: board letters")
            .filter(fiscal_year=fiscal_year)
            .first()
        )
        if existing is not None:
            return existing
        letter = PresidentsLetter.objects.unscoped("start: board letters").create(
            fiscal_year=fiscal_year,
            facts=sheet,
            computed_facts=sheet,
            title=default_title(fiscal_year),
            created_by=actor,
        )
        record_event(
            "letter.started",
            actor=actor,
            request=request,
            target=letter,
            metadata={
                "letter_id": letter.pk,
                "fiscal_year": fiscal_year,
                "items": _count(sheet),
                "left_out": sheet.get("left_out", 0),
            },
        )
    return letter


def refresh_facts(letter: PresidentsLetter, *, actor, request=None) -> PresidentsLetter:
    """Compute the sheet again from the books (the board's edits are lost;
    the facts must be approved again)."""
    require(actor, "letter.manage")
    _refuse_locked(letter)
    if letter.state not in (LetterState.FACTS, LetterState.DRAFTING):
        raise LetterError("Return the letter to drafting before computing the facts again.")
    sheet = letter_facts.build(letter.fiscal_year)
    letter.facts = letter.computed_facts = sheet
    letter.facts_approved_at = letter.facts_approved_by = None
    letter.state = LetterState.FACTS
    _touch(letter, "facts", "computed_facts", "facts_approved_at", "facts_approved_by", "state")
    record_event(
        "letter.facts_refreshed",
        actor=actor,
        request=request,
        target=letter,
        metadata={"letter_id": letter.pk, "items": _count(sheet)},
    )
    return letter


def _clean_value(item: dict, raw) -> object:
    if item.get("kind") == "list":
        lines = [" ".join(v.split()) for v in str(raw or "").splitlines()]
        lines = [v[: letter_facts.MAX_VALUE] for v in lines if v]
        if len(lines) > letter_facts.MAX_LIST:
            raise LetterError(
                f"{item['label']}: at most {letter_facts.MAX_LIST} lines, one per entry."
            )
        return lines
    value = " ".join(str(raw or "").split())
    if not value:
        raise LetterError(f"{item['label']}: enter a value, or check Leave out.")
    if len(value) > letter_facts.MAX_VALUE:
        raise LetterError(f"{item['label']}: at most {letter_facts.MAX_VALUE} characters.")
    return value


def save_facts(
    letter: PresidentsLetter, *, values: dict, removed=(), actor, request=None
) -> PresidentsLetter:
    """The board's edits: ``values`` key -> new value (text; one line per
    entry for a list), ``removed`` keys left out. Anything that names a
    person or a home, or holds an email or an account number, is refused:
    this sheet is what the drafting service sees."""
    require(actor, "letter.manage")
    _refuse_locked(letter)
    if letter.state not in (LetterState.FACTS, LetterState.DRAFTING):
        raise LetterError("The letter is with the board: return it to drafting to change facts.")
    terms = letter_facts.personal_terms()
    removed = set(removed)
    sheet = letter.facts
    changed = dropped = 0
    for section in sheet.get("sections", []):
        keep = []
        for item in section.get("items", []):
            if item["key"] in removed:
                dropped += 1
                continue
            if item["key"] in values:
                new = _clean_value(item, values[item["key"]])
                for text in new if isinstance(new, list) else [new]:
                    found = letter_facts.find_personal(text, terms)
                    if found:
                        raise LetterError(
                            f"{item['label']}: the facts sheet may not hold {found[0]}."
                        )
                if new != item["value"]:
                    item["value"] = new
                    item["edited"] = True
                    changed += 1
                if isinstance(new, list) and not new:
                    dropped += 1
                    continue
            keep.append(item)
        section["items"] = keep
    letter.facts = sheet
    if changed or dropped:
        letter.facts_approved_at = letter.facts_approved_by = None
        letter.state = LetterState.FACTS
    _touch(letter, "facts", "facts_approved_at", "facts_approved_by", "state")
    record_event(
        "letter.facts_edited",
        actor=actor,
        request=request,
        target=letter,
        metadata={"letter_id": letter.pk, "changed": changed, "removed": dropped},
    )
    return letter


def privacy_problems(sheet: dict) -> list[str]:
    terms = letter_facts.personal_terms()
    out = []
    for text in letter_facts.all_text(sheet):
        found = letter_facts.find_personal(text, terms)
        if found:
            out.append(found[0])
    return out


def approve_facts(letter: PresidentsLetter, *, actor, request=None) -> PresidentsLetter:
    require(actor, "letter.manage")
    _refuse_locked(letter)
    if letter.state != LetterState.FACTS:
        raise LetterError("The facts sheet is already approved.")
    problems = privacy_problems(letter.facts)
    if problems:
        raise LetterError(f"The facts sheet holds {problems[0]}: take it out first.")
    letter.facts_approved_at = timezone.now()
    letter.facts_approved_by = actor
    letter.state = LetterState.DRAFTING
    _touch(letter, "facts_approved_at", "facts_approved_by", "state")
    record_event(
        "letter.facts_approved",
        actor=actor,
        request=request,
        target=letter,
        metadata={"letter_id": letter.pk, "items": _count(letter.facts)},
    )
    return letter


# --- 2. Drafting -------------------------------------------------------------------------


def ai_available() -> bool:
    from core import ai

    return bool(ai.api_key())


def _check_notes(notes: str) -> str:
    notes = (notes or "").replace("\r\n", "\n").strip()
    if len(notes) > letter_draft.MAX_NOTES:
        raise LetterError(f"Notes: at most {letter_draft.MAX_NOTES} characters.")
    found = letter_facts.find_personal(notes)
    if found:
        raise LetterError(
            f"Your notes hold {found[0]}: the drafting service never sees owner data. "
            "Add names after the draft, in the editor."
        )
    return notes


def _check_draft(letter, *, tone: str, length_words: int, notes: str, actor) -> str:
    require(actor, "letter.manage")
    _refuse_locked(letter)
    if letter.state != LetterState.DRAFTING or letter.facts_approved_at is None:
        raise LetterError("Approve the facts sheet first.")
    if tone not in LetterTone.values:
        raise LetterError("Choose a tone.")
    if length_words not in letter_draft.LENGTHS:
        raise LetterError("Choose a length.")
    notes = _check_notes(notes)
    problems = privacy_problems(letter.facts)
    if problems:
        raise LetterError(f"The facts sheet holds {problems[0]}: take it out first.")
    return notes


DRAFT_RUN = "governance.letter_draft"


def queue_draft(
    letter: PresidentsLetter,
    *,
    tone: str,
    length_words: int,
    notes: str,
    actor,
    press: str,
    page: str = "",
):
    """Ask the worker to write the draft with Gemini (owner 2026-12-04: up
    to 90 seconds never runs inside the page). Same checks as ``draft``,
    first; one draft at a time per letter; the form's token makes a double
    press or reload find the same run. ``notes`` holds no owner data
    (``_check_notes``). ``(run, created)``."""
    from core import background

    notes = _check_draft(letter, tone=tone, length_words=length_words, notes=notes, actor=actor)
    running = background.active(DRAFT_RUN, f"{letter.pk}:")
    if running is not None:
        return running, False
    return background.start(
        DRAFT_RUN,
        actor=actor,
        key=f"{letter.pk}:{press}",
        params={"letter_id": letter.pk, "tone": tone, "length_words": length_words, "notes": notes},
        page=page,
    )


def draft_run(letter: PresidentsLetter):
    from core import background

    return background.latest(DRAFT_RUN, f"{letter.pk}:")


def draft(
    letter: PresidentsLetter,
    *,
    tone: str,
    length_words: int,
    notes: str,
    use_ai: bool = True,
    actor,
    request=None,
) -> dict:
    """Write a new draft from the approved facts sheet. Returns
    {"source", "fallback" (why the template was used, or ""), "unverified"}."""
    notes = _check_draft(letter, tone=tone, length_words=length_words, notes=notes, actor=actor)
    fallback = ""
    source = DraftSource.TEMPLATE
    text = ""
    if use_ai and ai_available():
        from core import ai

        try:
            text = ai.write_letter(
                letter_draft.brief(tone=tone, length_words=length_words, notes=notes),
                letter_draft.facts_json(letter.facts),
            )
            source = DraftSource.AI
        except ai.AIError as exc:
            fallback = str(exc)
    elif use_ai:
        fallback = "No Gemini key is configured (Keys and connections)."
    if source == DraftSource.TEMPLATE:
        text = letter_draft.template_draft(letter.facts, notes=notes)
    # The AI call can take a minute and a half: check the skip again under the
    # letter's lock before the text changes (0.116.0 review BUG-002).
    with transaction.atomic():
        _hold(letter)
        _save_draft(letter, text, tone=tone, length_words=length_words, notes=notes, source=source)
    unverified = letter_draft.check_numbers(letter.body, letter.facts)
    record_event(
        "letter.drafted",
        actor=actor,
        request=request,
        target=letter,
        metadata={
            "letter_id": letter.pk,
            "source": source,
            "unverified": len(unverified),
            "fallback": bool(fallback),
        },
    )
    return {"source": source, "fallback": fallback, "unverified": unverified}


def _save_draft(letter, text: str, *, tone, length_words, notes, source) -> None:
    letter.body = letter_draft.clean(text)
    letter.tone, letter.length_words, letter.personal_notes = tone, length_words, notes
    letter.draft_source = source
    letter.drafted_at = timezone.now()
    if not letter.title:
        letter.title = default_title(letter.fiscal_year)
    _touch(
        letter,
        "body",
        "tone",
        "length_words",
        "personal_notes",
        "draft_source",
        "drafted_at",
        "title",
    )


def unverified(letter: PresidentsLetter) -> list[str]:
    return letter_draft.check_numbers(f"{letter.title}\n{letter.body}", letter.facts)


def save_text(letter: PresidentsLetter, *, title: str, body: str, actor, request=None) -> list[str]:
    """Save the board's edit. A change to text that was sent or approved
    takes it back to drafting (the approval was for the old text)."""
    require(actor, "letter.manage")
    _refuse_locked(letter)
    if letter.state == LetterState.FACTS:
        raise LetterError("Approve the facts sheet first.")
    title = " ".join((title or "").split())[:200]
    body = letter_draft.clean(body)
    if not title or not body:
        raise LetterError("The letter needs a title and some text.")
    before = body_sha(letter)
    letter.title, letter.body = title, body
    if body_sha(letter) != before and letter.state in (
        LetterState.BOARD_REVIEW,
        LetterState.APPROVED,
    ):
        letter.state = LetterState.DRAFTING
    _touch(letter, "title", "body", "state")
    found = unverified(letter)
    record_event(
        "letter.text_saved",
        actor=actor,
        request=request,
        target=letter,
        metadata={"letter_id": letter.pk, "unverified": len(found), "state": letter.state},
    )
    return found


# --- 3. Signer, approval -----------------------------------------------------------------


def president():
    """The current president (a person on the board), or None."""
    from community.models import BoardSeat, Office, OfficeHolding

    with system_access("letter: president"):
        for holding in (
            OfficeHolding.objects.active()
            .filter(office=Office.PRESIDENT)
            .select_related("person")
            .order_by("start_date", "pk")
        ):
            if BoardSeat.objects.filter(person=holding.person).active().exists():
                return holding.person
    return None


def board_people() -> list:
    from community.models import BoardSeat, Person

    with system_access("letter: board members"):
        ids = BoardSeat.objects.active().values_list("person_id", flat=True)
        return list(Person.objects.filter(pk__in=ids, user__isnull=False).order_by("display_name"))


def signer(letter: PresidentsLetter) -> tuple[object | None, str]:
    """(the person who signs, their office's name)."""
    from community.models import Office, OfficeHolding

    person = president()
    if person is not None:
        return person, Office.PRESIDENT.label
    if letter.signer_id is None:
        return None, ""
    with system_access("letter: signer"):
        person = letter.signer
        offices = list(
            OfficeHolding.objects.active().filter(person=person).values_list("office", flat=True)
        )
    if person.pk not in {p.pk for p in board_people()}:
        return None, ""
    label = Office(offices[0]).label if offices else "Board member"
    return person, label


def signature(letter: PresidentsLetter) -> str:
    person, office = signer(letter)
    if person is None:
        return ""
    return f"{person.display_name}, {office}, on behalf of the Board"


def choose_signer(letter: PresidentsLetter, *, person_id: int, actor, request=None) -> None:
    """Only while nobody holds the office of president: a board member with
    a login signs instead."""
    require(actor, "letter.manage")
    _refuse_locked(letter)
    if president() is not None:
        raise LetterError("The president signs the letter.")
    chosen = next((p for p in board_people() if p.pk == int(person_id)), None)
    if chosen is None:
        raise LetterError("Choose a current board member who can sign in.")
    letter.signer = chosen
    if letter.state == LetterState.APPROVED:
        letter.state = LetterState.BOARD_REVIEW  # approved for another signer
    _touch(letter, "signer", "state")
    record_event(
        "letter.signer_chosen",
        actor=actor,
        request=request,
        target=letter,
        metadata={"letter_id": letter.pk, "person_id": chosen.pk},
    )


def agenda_item(letter: PresidentsLetter) -> dict:
    """INTEGRATOR: what the board agenda shows for an asynchronous decision
    (register with ``agenda_sources.register("presidents_letter", ...)``
    and call ``agenda.propose(...)`` from ``send_for_approval``). Ids and
    words only: the agenda links to the letter's page."""
    return {
        "source": "presidents_letter",
        "object_id": letter.pk,
        "title": f"Approve the Annual Board Letter for {letter.fiscal_year}",
        "url": reverse("presidents_letter", args=[letter.pk]),
        "sha256": body_sha(letter),
    }


def send_for_approval(letter: PresidentsLetter, *, actor, request=None) -> None:
    """Ask the board to approve the exact text.

    INTEGRATOR (TODO when the board agenda is merged): propose
    ``agenda_item(letter)`` as an asynchronous board decision and record
    its outcome through ``decide``. Interim: any one board member other
    than the sender approves or returns it on the letter's page (My items
    tells the board)."""
    require(actor, "letter.manage")
    _refuse_locked(letter)
    if letter.state != LetterState.DRAFTING:
        raise LetterError("Only a letter being written can be sent for approval.")
    if not letter.body.strip():
        raise LetterError("Write or draft the letter first.")
    found = unverified(letter)
    if found:
        raise LetterError(
            f"{found[0]} is not in the facts sheet: add it to the facts or take it out."
        )
    missing = letter_draft.missing_headings(letter.body)
    if missing:
        raise LetterError(f'Add the heading "{missing[0]}" (a line starting "## ").')
    if signer(letter)[0] is None:
        raise LetterError("Nobody holds the office of president: choose who signs first.")
    with transaction.atomic():
        _hold(letter)
        letter.state = LetterState.BOARD_REVIEW
        letter.sent_for_approval_by = actor
        letter.sent_for_approval_at = timezone.now()
        letter.sent_sha256 = body_sha(letter)
        _touch(letter, "state", "sent_for_approval_by", "sent_for_approval_at", "sent_sha256")
        record_event(
            "letter.sent_for_approval",
            actor=actor,
            request=request,
            target=letter,
            metadata={"letter_id": letter.pk},
        )


def decide(
    letter: PresidentsLetter, *, decision: str, note: str = "", actor, request=None
) -> PresidentsLetterApproval:
    """Interim board approval (see ``send_for_approval``): a board member
    other than the one who sent it; bound to the text's SHA-256."""
    require(actor, "letter.approve")
    _refuse_locked(letter)
    if letter.state != LetterState.BOARD_REVIEW:
        raise LetterError("This letter is not waiting for the board.")
    if decision not in ApprovalDecision.values:
        raise LetterError("Approve or return the letter.")
    from core import approval_rules

    approval_rules.require_fresh(APPROVE_RULE, request, error=LetterError)
    alone = ""
    if actor is not SYSTEM and actor.pk == letter.sent_for_approval_by_id:
        # Its approval rule (D181): by default a board member who did not send it.
        alone = approval_rules.alone(
            APPROVE_RULE, actor, request, started_at=letter.sent_for_approval_at
        )
        if not alone:
            raise LetterError(
                approval_rules.refusal(
                    APPROVE_RULE, "Another board member approves the letter you sent."
                )
            )
    note = " ".join((note or "").split())[:500]
    if decision == ApprovalDecision.RETURN and not note:
        raise LetterError("Say what should change.")
    sha = body_sha(letter)
    if sha != letter.sent_sha256:
        raise LetterError("The text changed since it was sent: send it again.")
    with transaction.atomic():
        _hold(letter)
        approval = PresidentsLetterApproval.objects.create(
            letter=letter, body_sha256=sha, decision=decision, note=note, decided_by=actor
        )
        if alone:
            approval_rules.record_alone(
                APPROVE_RULE, actor, request, "letter.approve", letter, basis=alone
            )
        letter.state = (
            LetterState.APPROVED if decision == ApprovalDecision.APPROVE else LetterState.DRAFTING
        )
        _touch(letter, "state")
        record_event(
            "letter.decided",
            actor=actor,
            request=request,
            target=letter,
            metadata={"letter_id": letter.pk, "approval_id": approval.pk, "decision": decision},
        )
    return approval


def current_approval(letter: PresidentsLetter) -> PresidentsLetterApproval | None:
    """The approval of exactly the current text, given after it was sent."""
    if letter.state != LetterState.APPROVED:
        return None
    sha = body_sha(letter)
    latest = letter.approvals.first()
    if latest and latest.decision == ApprovalDecision.APPROVE and latest.body_sha256 == sha:
        return latest
    return None


# --- 4. Sign and publish -----------------------------------------------------------------


def render_pdf(*, title: str, body: str, signature_line: str, on: datetime.date) -> bytes:
    """Print-ready PDF (US Letter): letterhead, date, the letter, signature."""
    from community.models import CommunityProfile

    profile = CommunityProfile.get()
    # House style (0.58.0): the letterhead's other lines go in the footer.
    p: list = [*pdf.letterhead(profile.legal_name)]
    p += [("gap", ""), ("normal", pdf.long_date(on)), ("space", "")]
    p.append(("heading", pdf.plain(title)))
    p.append(("space", ""))
    for kind, payload in letter_draft.blocks(body):
        if kind == "heading":
            p += [("subheading", pdf.plain(str(payload)))]
        elif kind == "para":
            p += [("para", pdf.plain(str(payload)))]
        else:
            p += [("normal", f"- {pdf.plain(i)}") for i in payload]
            p.append(("space", ""))
    name, _, role = signature_line.partition(", ")
    p += [("gap", ""), ("gap", ""), ("normal", pdf.plain(name)), ("small", pdf.plain(role))]
    return pdf.render(p, title=pdf.plain(title))


def _folder():
    from documents import services as documents
    from documents.models import Folder, Visibility

    existing = Folder.objects.filter(parent__isnull=True, name=FOLDER_NAME).first()
    if existing is not None:
        if existing.visibility != Visibility.OWNERS:
            raise LetterError(f'The "{FOLDER_NAME}" folder must be visible to all owners.')
        return existing
    return documents.create_folder(name=FOLDER_NAME, visibility=Visibility.OWNERS, actor=SYSTEM)


def _paper_mailing(*, title: str, text: str, actor, request) -> tuple[int | None, int]:
    """A paper mailing for owners who get notices on paper (D55), or
    (None, 0) when nobody does."""
    from comms import papermail

    wanted = papermail.who_gets_paper()
    # A home with no address anywhere can't be mailed: it does not hold up the others.
    groups = [g for g in wanted if (g.get("address") or "").strip()]
    if len(groups) < len(wanted):
        logger.warning("board_letter.paper_no_address", extra={"homes": len(wanted) - len(groups)})
    if not groups:
        return None, 0
    try:
        mailing = papermail.create_mailing(
            actor=actor,
            groups=groups,
            defaults=papermail.source_defaults(),
            subject=title,
            body=text,
            request=request,
        )
    except papermail.PaperMailError as exc:
        raise LetterError(f"The paper copy could not be prepared: {exc}") from exc
    return mailing.pk, mailing.letters_count


def sign_and_publish(letter: PresidentsLetter, *, actor, request=None) -> PublishedLetter:
    """The signer's final sign-off (the signed-in session is enough,
    D168): file, publish, mail and email the letter."""
    from documents import services as documents
    from documents.models import Category

    require(actor, "letter.sign")
    _refuse_locked(letter)
    approval = current_approval(letter)
    if approval is None:
        raise LetterError("The board has not approved this text.")
    person, _office = signer(letter)
    if person is None or actor is SYSTEM or person.user_id != actor.pk:
        raise LetterError("Only the letter's signer signs it.")
    if unverified(letter):
        raise LetterError("A number in the letter is not in the facts sheet.")
    sign_line = signature(letter)
    today = timezone.localdate()
    data = render_pdf(title=letter.title, body=letter.body, signature_line=sign_line, on=today)
    paper_text = letter_draft.plain_text(letter.body) + f"\n\n{sign_line}"
    upload = SimpleUploadedFile(
        f"presidents-letter-{letter.fiscal_year}.pdf", data, content_type="application/pdf"
    )
    with transaction.atomic():
        _hold(letter)  # locks the row; a skip that won the race stops it (review BUG-001)
        fresh = (
            PresidentsLetter.objects.unscoped("sign and publish: board letters")
            .select_for_update()
            .filter(pk=letter.pk)
            .first()
        )
        if (
            PublishedLetter.objects.unscoped("sign and publish: published letters")
            .filter(letter=letter)
            .exists()
        ):
            raise LetterError("This letter is already published.")
        # Again under the lock (Aikido #40): a signer changed or the text sent
        # back meanwhile stops the old signer.
        if fresh is None or fresh.state != letter.state:
            raise LetterError("The letter changed meanwhile: open it again.")
        again = current_approval(fresh)
        now_signer, _office = signer(fresh)
        if (
            again is None
            or again.pk != approval.pk
            or now_signer is None
            or now_signer.user_id != actor.pk
        ):
            raise LetterError("Only the letter's signer signs it.")
        try:
            document = documents.create_document(
                title=letter.title,
                category=Category.OTHER,
                visibility="owners",
                folder=_folder(),
                file=upload,
                dated_on=today,
                actor=actor,
                request=request,
            )
        except documents.DocumentError as exc:
            raise LetterError(str(exc)) from exc
        mailing_id, paper_letters = _paper_mailing(
            title=letter.title, text=paper_text, actor=actor, request=request
        )
        published = PublishedLetter.objects.unscoped("sign and publish: published letters").create(
            letter=letter,
            fiscal_year=letter.fiscal_year,
            title=letter.title,
            body=letter.body,
            signature=sign_line,
            facts=letter.facts,
            sha256=sha256(letter_text(letter.title, letter.body, sign_line)),
            pdf_sha256=hashlib.sha256(data).hexdigest(),
            approval=approval,
            signed_by=actor,
            signer_person=person,
            document=document,
            version=document.current_version,
            mailing_id=mailing_id,
            paper_letters=paper_letters,
            dashboard_until=today + datetime.timedelta(days=DASHBOARD_DAYS),
        )
        letter.state = LetterState.PUBLISHED
        _touch(letter, "state")
        record_event(
            "letter.published",
            actor=actor,
            request=request,
            target=letter,
            metadata={
                "letter_id": letter.pk,
                "published_id": published.pk,
                "document_id": document.pk,
                "paper_letters": paper_letters,
            },
        )
        from governance.tasks import email_presidents_letter

        published_id = published.pk
        transaction.on_commit(lambda: email_presidents_letter.defer(published_id=published_id))
    return published


def verify(published: PublishedLetter) -> bool:
    return published.sha256 == sha256(
        letter_text(published.title, published.body, published.signature)
    )


# --- Email -------------------------------------------------------------------------------


def email_html(
    published: PublishedLetter, link: str, logo_src: str = "", look: dict | None = None
) -> str:
    """The letter in the branded email layout (core.email_html, D-EMAIL-THEME):
    the title as the header, the letter's escaped text inside, the logo when
    the message carries it, in the reader's colors (``look``)."""
    from django.template.loader import render_to_string

    from core import email_colors
    from core import email_html as branded

    look = look or email_colors.look()

    inner = render_to_string(
        "governance/email/presidents_letter.html",
        {
            "letter_html": letter_draft.highlighted(published.body),
            "signature": published.signature,
            "link": link,
            "c": look["c"],
        },
    )
    return branded.render_html(
        published.title, "", "notice", logo_src=logo_src, content_html=inner, look=look
    )


def send_emails(published_id: int) -> dict:
    """Email the published letter (text and HTML) to owners who take
    official notices by email; the rest get the paper mailing. Once only."""
    from django.core.mail import EmailMultiAlternatives

    from community.services import owner_notice_recipients
    from core import email_colors
    from core import email_html as branded
    from core.email import NOTICE, mail_about, mail_kind

    with transaction.atomic():
        # Append-only: an advisory lock, never a row lock (core.locks).
        lock(PublishedLetter, published_id)
        published = PublishedLetter.objects.unscoped("send emails: published letters").get(
            pk=published_id
        )
        if PublishedLetterDelivery.objects.filter(published=published).exists():
            return {"emailed": 0, "paper": 0, "skipped": True}
        emails, paper = owner_notice_recipients()
        link = settings.PORTAL_BASE_URL + reverse("document_detail", args=[published.document_id])
        text = (
            f"{published.title}\n\n{letter_draft.plain_text(published.body)}\n\n"
            f"{published.signature}\n\nYou can read it again in Documents (sign in first):\n"
            f"{link}\n\n-- \n{settings.SITE_NAME}"
        )
        subject = f"[{short_name()}] {published.title}"
        sent = 0
        with mail_kind(NOTICE), mail_about("presidents_letter", published.pk):
            for address in emails:
                message = EmailMultiAlternatives(subject, text, None, [address])
                html = email_html(
                    published,
                    link,
                    branded.logo_src(message),
                    email_colors.for_message(message),
                )
                message.attach_alternative(html, "text/html")
                sent += message.send(fail_silently=True)
        PublishedLetterDelivery.objects.create(published=published, emailed=sent, paper=len(paper))
        record_event(
            "letter.emailed",
            actor=None,
            target=published,
            metadata={"published_id": published.pk, "emailed": sent, "paper": len(paper)},
        )
    return {"emailed": sent, "paper": len(paper)}


# --- Reading -----------------------------------------------------------------------------


def dashboard_letter(user) -> dict | None:
    """The newest published letter for the community area of the dashboard,
    for 60 days after it was signed, to anyone who may open it in Documents."""
    if not can(user, "document.view_owner"):
        return None
    from documents.models import Document

    today = timezone.localdate()
    published = (
        PublishedLetter.objects.unscoped("dashboard letter: published letters")
        .filter(dashboard_until__gte=today)
        .first()
    )
    if published is None:
        return None
    if not Document.objects.for_user(user).filter(pk=published.document_id).exists():
        return None
    first = next((p for k, p in letter_draft.blocks(published.body) if k == "para"), "")
    excerpt = first if len(first) <= 320 else first[:317].rsplit(" ", 1)[0] + "..."
    return {
        "title": published.title,
        "signed_on": timezone.localdate(published.signed_at),
        "signature": published.signature,
        "excerpt": excerpt,
        "url": reverse("document_detail", args=[published.document_id]),
    }


def year_closed(fiscal_year: int) -> bool:
    from ledger.books import periods
    from ledger.books.models import PeriodKind

    with system_access("letter: year closed"):
        return periods.is_closed_period(periods.year_key(fiscal_year), PeriodKind.YEAR)


# Governance calendar (INTEGRATOR): the yearly topic "Annual Board Letter",
# due after the year-end close; a year in ``skipped_years`` is not due.
# Register it with the calendar's topics when that branch is merged; until
# then My items asks the board (my_items).
CALENDAR_TOPIC = {
    "key": "presidents_letter",
    "title": "Annual Board Letter",
    "when": "after the year-end close",
    "url_name": "presidents_letters",
}


# My items' group: the yearly letter is one type of board letter (D-LETTER-TYPES).
MY_ITEMS_AREA = "Board letters"


def my_items(user) -> list:
    """Board: write the letter once a fiscal year is closed; approve one
    another member sent; the signer: sign the approved letter."""
    from core.my_items import Item

    if not can(user, "letter.manage"):
        return []
    out = []
    url = reverse("presidents_letters")
    year = letter_facts.latest_closed_year()
    letters = {
        letter.fiscal_year: letter
        for letter in PresidentsLetter.objects.unscoped("my items: board letters").all()[:10]
    }
    # A year the board chose not to send asks nothing (D-LETTER-SKIP); read
    # only when something would be asked (no query on most pages).
    asking = {
        y
        for y, letter in letters.items()
        if letter.state in (LetterState.BOARD_REVIEW, LetterState.APPROVED)
    }
    if year is not None and year not in letters:
        asking.add(year)
    skipped = skipped_years(asking) if asking else {}
    letters = {y: letter for y, letter in letters.items() if y not in skipped}
    if year is not None and year not in skipped and year_closed(year):
        letter = letters.get(year)
        if letter is None:
            out.append(
                Item(
                    MY_ITEMS_AREA,
                    f"Write the Annual Board Letter for {year}",
                    "The year is closed: the facts sheet is ready to check",
                    url,
                    nav="board_letters",
                    icon="send",
                )
            )
    from core import approval_rules

    for letter in letters.values():
        page = reverse("presidents_letter", args=[letter.pk])
        if (
            letter.state == LetterState.BOARD_REVIEW
            and (
                letter.sent_for_approval_by_id != user.pk
                or approval_rules.starter_could_finish(
                    APPROVE_RULE, user, started_at=letter.sent_for_approval_at
                )
            )
            and can(user, "letter.approve")
        ):
            out.append(
                Item(
                    MY_ITEMS_AREA,
                    f"Approve the Annual Board Letter for {letter.fiscal_year}",
                    "Sent for board approval",
                    page,
                    "warning",
                    nav="board_letters",
                    icon="send",
                    # Decisions waiting for you (D134): decided on its page.
                    decision=("presidents_letter", letter.pk),
                )
            )
        if letter.state == LetterState.APPROVED:
            person, _office = signer(letter)
            if person is not None and person.user_id == user.pk:
                out.append(
                    Item(
                        MY_ITEMS_AREA,
                        f"Sign the Annual Board Letter for {letter.fiscal_year}",
                        "Approved by the board: your sign-off publishes it",
                        page,
                        "warning",
                        nav="board_letters",
                        icon="send",
                    )
                )
    return out


@dataclass(frozen=True)
class ListRow:
    """One year's letter on the Board letters list (D-LETTER-TYPES)."""

    fiscal_year: int
    title: str
    url: str
    status: str
    detail: str
    done: bool  # published, or not being sent
    published: bool
    at: datetime.datetime


def list_rows(user) -> list[ListRow]:
    """Every year's letter, and the years the board is not sending one, for
    the Board letters list; nothing for anyone who may not write it."""
    if not can(user, "letter.manage"):
        return []
    skipped = skipped_years()
    out = []
    for letter in PresidentsLetter.objects.unscoped("list rows: board letters").all():
        skip = skipped.pop(letter.fiscal_year, None)
        published = letter.state == LetterState.PUBLISHED
        out.append(
            ListRow(
                fiscal_year=letter.fiscal_year,
                title=letter.title or str(letter),
                url=reverse("presidents_letter", args=[letter.pk]),
                status="Not sending this year" if skip else letter.get_state_display(),
                detail=skip.reason if skip else "",
                done=published or skip is not None,
                published=published,
                at=skip.decided_at if skip else letter.updated_at,
            )
        )
    for year, skip in skipped.items():  # no letter was started for these years
        out.append(
            ListRow(
                fiscal_year=year,
                title=f"No letter for {year}",
                url=reverse("presidents_letters") + "#not-sending",
                status="Not sending this year",
                detail=skip.reason,
                done=True,
                published=False,
                at=skip.decided_at,
            )
        )
    return out
