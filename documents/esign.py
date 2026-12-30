"""Electronic signatures in the portal (D121): board acknowledgements now,
built to take owners and vendors later.

* Send (board, ``esign.send``): a library PDF or a new upload (the normal
  upload path: checked, scanned, private), signers by name (board members),
  by office (resolved from today's office holdings), all board members, or
  all members of a committee (with a login). Any order, or one after another.
  Warnings (an empty office, a person in two slots, no login) are shown
  before anything is sent; sending anyway needs a tick.
* Sign (the slot's own login only, ``esign.sign``): the signer opens the exact
  bytes, ticks the ESIGN / Pennsylvania UETA consent and types their full name
  in their own signed-in session; since D168 no fresh check is asked, and a
  fresh passkey or authenticator check, when there was one, is recorded
  (``core.fresh_mfa``). Or declines with a reason.
* Replace a signer, remind, cancel, or send a changed document as a new
  envelope (board). Every change is a new append-only row.
* Completion: the signed PDF (``documents.esign_pdf``), sealed when a
  certificate is set up (``documents.esign_seal``), filed in the library next
  to the original, its SHA-256 recorded.
* Verification (anyone signed in with a role): a copy is hashed in memory
  (never stored) and compared.

Audit events carry ids, counts and codes only: never document text, names
or the typed name. Signature events keep no IP address.
"""

from __future__ import annotations

import datetime
import hashlib
import logging
import re
import secrets
import unicodedata
from dataclasses import dataclass, field

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.db.models import F
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from core import capacity, policy
from core.leftover_files import removed_on_failure
from core.locks import lock
from core.policy import SYSTEM
from core.scoping import system_access
from documents.models import (
    AdoptedSignature,
    Category,
    ChosenAs,
    Document,
    DocumentVersion,
    EnvelopeKind,
    EventKind,
    SignatureEnvelope,
    SignatureEvent,
    SignatureStyle,
    SignedCopy,
    SignedDocument,
    SignerSlot,
    SigningOrder,
    SignMethod,
    StandingAcknowledgement,
    Visibility,
)

logger = logging.getLogger(__name__)

# The consent wording, by version (D-CONSENT-WORDING, 2026-12-21). Each signature keeps the
# version it agreed to (``SignatureEvent.consent_version``) and the certificate prints the
# wording of every version its signers agreed to, so a change never rewrites a past consent.
# Since D168 no fresh passkey or authenticator check is asked at signing: 2026-12-21 says so.
CONSENT_TEXTS = {
    "2026-11-29": (
        "By signing electronically I agree that my electronic signature (my full name typed "
        "below, confirmed with my passkey or authenticator app) is my signature on this document "
        "and has the same effect as my handwritten signature, under the federal Electronic "
        "Signatures in Global and National Commerce Act (15 U.S.C. § 7001 et seq.) and the "
        "Pennsylvania Uniform Electronic Transactions Act (73 P.S. § 2260.101 et seq.). I "
        "agree to do this by electronic means. I may instead decline, and I may ask the board "
        "for a paper copy of this document and of the signed record at no charge."
    ),
    "2026-12-21": (
        "By signing electronically I agree that my electronic signature (my full name typed "
        "below while signed in to my own portal account, with any signature picture I choose) "
        "is my signature on this document "
        "and has the same effect as my handwritten signature, under the federal Electronic "
        "Signatures in Global and National Commerce Act (15 U.S.C. § 7001 et seq.) and the "
        "Pennsylvania Uniform Electronic Transactions Act (73 P.S. § 2260.101 et seq.). I "
        "agree to do this by electronic means. I may instead decline, and I may ask the board "
        "for a paper copy of this document and of the signed record at no charge."
    ),
}
CONSENT_VERSION = "2026-12-21"
CONSENT_LABEL = "I have read this document and agree to sign it electronically."
CONSENT_TEXT = CONSENT_TEXTS[CONSENT_VERSION]
REF_ALPHABET = "23456789ABCDEFGHJKMNPQRSTVWXYZ"
REF_RE = re.compile(r"^S-[0-9A-Z]{10}$")
MAX_SIGNER_LINES = 10
MAX_SIGNERS = 40
REMIND_EVERY_DAYS = 3
AUTO_REMINDERS = 5
MANUAL_REMINDER_GAP = datetime.timedelta(hours=1)
STANDING_DUE_DAYS = 30
VERIFY_MAX_BYTES = 25 * 1024 * 1024
VERIFY_PER_HOUR = 30

OPEN, DECLINED, COMPLETED, CANCELLED = "open", "declined", "completed", "cancelled"
STATUS_WORDS = {
    OPEN: "Waiting for signatures",
    DECLINED: "Declined by a signer",
    COMPLETED: "Completed",
    CANCELLED: "Canceled",
}
SIGNED, READY, WAITING, CLOSED = "signed", "ready", "waiting", "closed"
SLOT_WORDS = {
    SIGNED: "Signed",
    "declined": "Declined",
    READY: "Waiting for their signature",
    WAITING: "Waits for the signer before them",
    CLOSED: "Not signed",
}
METHOD_FOR_FACTOR = {"webauthn": SignMethod.PASSKEY, "totp": SignMethod.AUTHENTICATOR}


class EsignError(ValueError):
    """A step was refused; the message is safe to show."""


def _consent_lines(st) -> list[tuple[str, str]]:
    """The consent wording of every version this envelope's signers agreed to,
    oldest first; the current wording when nobody signed (D-CONSENT-WORDING)."""
    versions = sorted(
        {s.signature.consent_version for s in st.slots if getattr(s, "signature", None)} - {""}
    )
    if not versions:
        versions = [CONSENT_VERSION]
    if len(versions) == 1:
        text = CONSENT_TEXTS.get(versions[0], CONSENT_TEXT)
        return [("small", CONSENT_LABEL + " " + text)]
    return [
        ("small", f"Wording {v}: " + CONSENT_LABEL + " " + CONSENT_TEXTS.get(v, CONSENT_TEXT))
        for v in versions
    ]


def signing_method(request) -> str | None:
    """The fresh second factor this request has, as a signature method: a
    passkey, else an authenticator app (``core.fresh_mfa``), never a
    password, emailed code or recovery code; None when nothing is fresh.
    Since D168 it is recorded, never required (electronic signatures and
    the board's written consents, ``governance.agenda.SIGNING_CHECK``)."""
    from core import fresh_mfa

    return METHOD_FOR_FACTOR.get(fresh_mfa.fresh_type(request) or "")


# --- Reading an envelope's state ----------------------------------------------------------


@dataclass
class SlotState:
    slot: SignerSlot
    status: str
    signature: SignatureEvent | None = None
    decline: SignatureEvent | None = None

    @property
    def words(self) -> str:
        return SLOT_WORDS[self.status]


@dataclass
class EnvelopeState:
    envelope: SignatureEnvelope
    status: str
    slots: list[SlotState] = field(default_factory=list)
    events: list[SignatureEvent] = field(default_factory=list)
    replaced: list[SignerSlot] = field(default_factory=list)

    @property
    def words(self) -> str:
        return STATUS_WORDS[self.status]

    @property
    def is_open(self) -> bool:
        return self.status in (OPEN, DECLINED)

    @property
    def signed_count(self) -> int:
        return sum(1 for s in self.slots if s.status == SIGNED)

    def slot_state(self, slot) -> SlotState | None:
        return next((s for s in self.slots if s.slot.pk == slot.pk), None)


def state(envelope: SignatureEnvelope) -> EnvelopeState:
    events = list(envelope.events.select_related("slot", "actor"))
    slots = list(
        envelope.slots.unscoped("envelope state: signer slots")
        .select_related("person", "user")
        .order_by("position", "id")
    )
    replaced_ids = {s.replaces_id for s in slots if s.replaces_id}
    active = [s for s in slots if s.pk not in replaced_ids]
    by_slot = {}
    for e in events:
        if e.slot_id and e.kind in (EventKind.SIGNED, EventKind.DECLINED):
            by_slot[e.slot_id] = e
    ended = {e.kind for e in events if e.kind in (EventKind.COMPLETED, EventKind.CANCELLED)}
    states: list[SlotState] = []
    blocked = False  # sequential: an earlier slot is not signed yet
    for s in active:
        outcome = by_slot.get(s.pk)
        if outcome is not None and outcome.kind == EventKind.SIGNED:
            states.append(SlotState(s, SIGNED, signature=outcome))
            continue
        if outcome is not None:
            states.append(SlotState(s, "declined", decline=outcome))
            blocked = True
            continue
        if ended:
            states.append(SlotState(s, CLOSED))
        elif envelope.order == SigningOrder.SEQUENTIAL and blocked:
            states.append(SlotState(s, WAITING))
        else:
            states.append(SlotState(s, READY))
        if envelope.order == SigningOrder.SEQUENTIAL:
            blocked = True
    if EventKind.CANCELLED in ended:
        status = CANCELLED
    elif EventKind.COMPLETED in ended:
        status = COMPLETED
    elif any(s.status == "declined" for s in states):
        status = DECLINED
    else:
        status = OPEN
    return EnvelopeState(
        envelope, status, states, events, [s for s in slots if s.pk in replaced_ids]
    )


def all_signed(st: EnvelopeState) -> bool:
    return bool(st.slots) and all(s.status == SIGNED for s in st.slots)


# --- Who signs --------------------------------------------------------------------------


@dataclass
class Signer:
    person: object
    user: object
    chosen_as: str
    office: str = ""
    committee: object = None
    labels: list[str] = field(default_factory=list)


def office_label(code: str) -> str:
    from community.models import Office

    return dict(Office.choices).get(code, code)


def _board_people(on) -> dict[int, object]:
    from community.models import BoardSeat

    with system_access("esign: board members"):
        seats = BoardSeat.objects.active(on).select_related("person", "person__user")
        return {s.person_id: s.person for s in seats}


def parse_lines(lines: list[str]) -> list[tuple]:
    """Form lines ("person:12", "office:treasurer", "board", "committee:3")
    as (kind, value) pairs, in order; blanks dropped."""
    from community.models import Office

    out = []
    for raw in lines[:MAX_SIGNER_LINES]:
        raw = (raw or "").strip()
        if not raw:
            continue
        kind, _, value = raw.partition(":")
        if kind == "board" and not value:
            out.append(("board", None))
        elif kind == "office" and value in Office.values:
            out.append(("office", value))
        elif kind in ("person", "committee") and value.isdigit():
            out.append((kind, int(value)))
        else:
            raise EsignError("One of the signer lines is not something the portal knows.")
    return out


def resolve(lines: list[tuple], on: datetime.date | None = None):
    """The signers ``lines`` name today (offices from today's holdings), in
    order, one slot per person, and the warnings to show before sending."""
    from community.models import OfficeHolding, Person
    from governance.models import Committee, CommitteeMembership

    on = on or timezone.localdate()
    board = _board_people(on)
    signers: list[Signer] = []
    warnings: list[str] = []
    seen: dict[int, Signer] = {}

    def add(person, chosen_as, label, office="", committee=None):
        user = getattr(person, "user", None)
        if user is None or not user.is_active:
            warnings.append(f"{person.display_name} has no portal login, so was left out.")
            return
        if person.pk in seen:
            first = seen[person.pk]
            first.labels.append(label)
            warnings.append(
                f"{person.display_name} holds two signer slots ({' and '.join(first.labels)}): "
                "they sign once."
            )
            return
        s = Signer(person, user, chosen_as, office, committee, [label])
        seen[person.pk] = s
        signers.append(s)

    with system_access("esign: resolve signers"):
        for kind, value in lines:
            if kind == "board":
                for person in sorted(board.values(), key=lambda p: (p.display_name, p.pk)):
                    add(person, ChosenAs.BOARD, "board member")
            elif kind == "person":
                person = board.get(value)
                if person is None:
                    raise EsignError("Only current board members can be chosen by name.")
                add(person, ChosenAs.PERSON, "by name")
            elif kind == "office":
                holding = (
                    OfficeHolding.objects.active(on)
                    .filter(office=value)
                    .select_related("person", "person__user")
                    .first()
                )
                if holding is None:
                    warnings.append(
                        f"No one holds the office of {office_label(value).lower()} today, so "
                        "that line was left out."
                    )
                    continue
                add(holding.person, ChosenAs.OFFICE, office_label(value).lower(), office=value)
            elif kind == "committee":
                committee = Committee.objects.filter(pk=value, active=True).first()
                if committee is None:
                    raise EsignError("That committee is not active.")
                members = (
                    CommitteeMembership.objects.active(on)
                    .filter(committee=committee)
                    .values_list("person_id", flat=True)
                )
                people = Person.objects.filter(pk__in=list(members)).select_related("user")
                if not people:
                    warnings.append(f"The {committee.name} committee has no members today.")
                for person in sorted(people, key=lambda p: (p.display_name, p.pk)):
                    add(person, ChosenAs.COMMITTEE, f"{committee.name} member", committee=committee)
    if len(signers) > MAX_SIGNERS:
        raise EsignError(f"An envelope can have at most {MAX_SIGNERS} signers.")
    return signers, warnings


def signer_choices(on=None) -> list[tuple[str, str]]:
    """The options of each signer line on the send form."""
    from community.models import Office
    from governance.models import Committee

    on = on or timezone.localdate()
    out = [("", "(none)"), ("board", "All board members")]
    out += [(f"office:{code}", f"Office: {label}") for code, label in Office.choices]
    for person in sorted(_board_people(on).values(), key=lambda p: (p.display_name, p.pk)):
        out.append((f"person:{person.pk}", f"Board member: {person.display_name}"))
    for c in Committee.objects.filter(active=True).order_by("name"):
        out.append((f"committee:{c.pk}", f"All members of the {c.name} committee"))
    return out


# --- Sending ------------------------------------------------------------------------------


def _new_ref() -> str:
    return "S-" + "".join(secrets.choice(REF_ALPHABET) for _ in range(10))


def _read(version: DocumentVersion) -> bytes:
    with version.file.open("rb") as fh:
        return fh.read()


def check_file(file) -> int:
    """The pages of an uploaded PDF, before it is filed in the library:
    refused after that, a second try would file it twice."""
    from documents import esign_pdf, validation

    try:
        validation.check_upload(file, allowed={"pdf"})
        file.seek(0)
        pages = esign_pdf.page_count(file.read())
    except (validation.UploadRejected, esign_pdf.PdfProblem) as exc:
        raise EsignError(str(exc)) from exc
    file.seek(0)
    return pages


def _sendable(version: DocumentVersion) -> tuple[bytes, int]:
    from documents import esign_pdf, services

    if version.content_type != "application/pdf":
        raise EsignError("Only PDF documents can be sent for signature.")
    if not services.downloadable(version):
        raise EsignError(
            "The file has not passed its malware scan yet. Send it once the library shows it "
            "as available."
        )
    data = _read(version)
    if hashlib.sha256(data).hexdigest() != version.sha256:
        raise EsignError("The stored file does not match its recorded fingerprint.")
    try:
        pages = esign_pdf.page_count(data)
    except esign_pdf.PdfProblem as exc:
        raise EsignError(str(exc)) from exc
    return data, pages


def pdf_documents(user):
    """Library documents the board may send: current version a PDF."""
    return (
        Document.objects.for_user(user)
        .filter(archived=False, current_version__content_type="application/pdf")
        .select_related("current_version")
        .order_by("title")
    )


def _actor_user(actor):
    return None if actor is SYSTEM else actor


# --- Signature pictures (D-ESIGN-ART) ------------------------------------------------------

SPOT_W, SPOT_H = 150.0, 24.0  # a stamped signature's box, in points (a pen signature's size)
SPOT_EDGE, SPOT_FOOT = 54.0, 96.0  # side margin, and the box's foot above the page's edge
SPOT_PRESETS = (
    ("", "On the Signing Details sheet only"),
    ("last_left", "On the last page, bottom left (side by side)"),
    ("last_right", "On the last page, bottom right (side by side)"),
)


def spots_for_preset(data: bytes, preset: str, count: int) -> list:
    """Boxes on the last page of ``data``, one per signer, side by side from
    the chosen corner and in rows upward when they do not fit."""
    if preset not in dict(SPOT_PRESETS) or not preset:
        return [None] * count
    from documents import esign_pdf

    try:
        esign_pdf.page_count(data)
        pages, width, height = esign_pdf.last_page_size(data)
    except esign_pdf.PdfProblem as exc:
        raise EsignError(str(exc)) from exc
    if width > esign_pdf.MAX_SIDE or height > esign_pdf.MAX_SIDE:
        raise EsignError(
            "The last page is larger than 11 x 17 inches: put the signatures on the "
            "Signing Details sheet only."
        )
    per_row = max(1, int((width - 2 * SPOT_EDGE + 10) // (SPOT_W + 10)))
    out = []
    for i in range(count):
        row, col = divmod(i, per_row)
        x = SPOT_EDGE + col * (SPOT_W + 10)
        if preset == "last_right":
            x = width - SPOT_EDGE - SPOT_W - col * (SPOT_W + 10)
        y = SPOT_FOOT + row * (SPOT_H + 14)
        if x < 0 or y + SPOT_H > height:
            out.append(None)
            continue
        out.append((pages, x, y, SPOT_W, SPOT_H))
    return out


def _check_spots(spots, pages: int, count: int) -> list:
    from documents import esign_pdf

    if spots is None:
        return [None] * count
    if len(spots) != count:
        raise EsignError("Each signer needs one place for their signature (or none).")
    out = []
    for spot in spots:
        if spot is None:
            out.append(None)
            continue
        page, x, y, w, h = spot
        if type(page) is not int or not 1 <= page <= pages:
            raise EsignError("A signature place is on a page the document does not have.")
        nums = [float(v) for v in (x, y, w, h)]
        if (
            any(v != v or v < 0 or v > esign_pdf.MAX_SIDE for v in nums)
            or nums[2] < 20
            or nums[3] < 10
        ):
            raise EsignError("A signature place is outside the page.")
        out.append((page, *nums))
    return out


def _spot_fields(spot) -> dict:
    if spot is None:
        return {}
    page, x, y, w, h = spot
    return {"spot_page": page, "spot_x": x, "spot_y": y, "spot_w": w, "spot_h": h}


def adopted_for(user) -> AdoptedSignature | None:
    """The signature ``user`` saved (My profile), or None."""
    if user is None or not getattr(user, "pk", None):
        return None
    latest = (
        AdoptedSignature.objects.unscoped("own adopted signature")
        .filter(user_id=user.pk, saved=True)
        .first()
    )
    if latest is None or latest.style == SignatureStyle.REMOVED or not latest.png:
        return None  # removed, or a masked copy's cleared picture
    if latest.style != SignatureStyle.DRAWN:
        from documents import signature_art

        # A styled picture writes the name on file: after a name change it no
        # longer matches the typed name, so it is not offered (adopt it again).
        person = getattr(user, "person", None)
        if person is None or latest.name_text != signature_art.name_text(person.display_name):
            return None
    return latest


def own_adopted(user, pk) -> AdoptedSignature | None:
    """One of ``user``'s own signature pictures by id (a just-once one too)."""
    try:
        pk = int(pk)
    except (TypeError, ValueError):
        return None
    return (
        AdoptedSignature.objects.unscoped("own adopted signature")
        .filter(user_id=getattr(user, "pk", None), pk=pk)
        .exclude(style=SignatureStyle.REMOVED)
        .first()
    )


def _signer_person(actor):
    person = getattr(actor, "person", None)
    if person is None:
        raise EsignError("Your login is not linked to a person in the register.")
    return person


def adopt(*, actor, style: str, strokes: str = "", saved: bool = True, request=None):
    """Make ``actor``'s signature picture: their name as the portal has it
    in a handwriting ``style``, or ``drawn`` from the pad's ``strokes``.
    ``saved``: kept as their signature for next time (My profile);
    otherwise used for one signature only."""
    from documents import signature_art

    policy.require(actor, "esign.sign")
    person = _signer_person(actor)
    if style not in SignatureStyle.values or style == SignatureStyle.REMOVED:
        raise EsignError("Choose a signature style or draw your signature.")
    try:
        art = signature_art.make(style, name=person.display_name, strokes=strokes)
    except signature_art.ArtError as exc:
        raise EsignError(str(exc)) from exc
    row = AdoptedSignature.objects.unscoped("adopt signature").create(
        person=person,
        user=actor,
        style=style,
        name_text=""
        if style == SignatureStyle.DRAWN
        else signature_art.name_text(person.display_name),
        png=art.png,
        width_px=art.width,
        height_px=art.height,
        sha256=hashlib.sha256(art.png).hexdigest(),
        saved=bool(saved),
    )
    record_event(
        "esign.signature_adopted",
        actor=actor,
        target=row,
        channel="web",  # as a signature's own event: no IP address is kept
        metadata={"adopted_id": row.pk, "style": style, "saved": bool(saved)},
    )
    return row


def remove_adopted(*, actor, request=None) -> AdoptedSignature | None:
    """Clear ``actor``'s saved signature (a new "removed" row; the pictures
    already used stay with their signatures)."""
    policy.require(actor, "esign.sign")
    if adopted_for(actor) is None:
        return None
    row = AdoptedSignature.objects.unscoped("remove signature").create(
        person=_signer_person(actor), user=actor, style=SignatureStyle.REMOVED, saved=True
    )
    record_event(
        "esign.signature_adopted",
        actor=actor,
        target=row,
        channel="web",  # as a signature's own event: no IP address is kept
        metadata={"adopted_id": row.pk, "style": SignatureStyle.REMOVED, "saved": True},
    )
    return row


def style_preview(actor, style: str) -> bytes:
    """``actor``'s name in ``style`` as a PNG, for the choice on the page
    (nothing is stored)."""
    from documents import signature_art

    if style not in signature_art.STYLES:
        raise EsignError("Unknown style.")
    return signature_art.from_style(style, _signer_person(actor).display_name).png


def _picture(event, height: float = 24.0):
    """The signature picture of a signature event as a certificate block."""
    from core.pdf import SignatureBox
    from documents import signature_art

    if event.adopted_id is None:
        return None
    try:
        logo = signature_art.logo_block(bytes(event.adopted.png), height_pt=height)
    except Exception:
        logger.exception("esign.picture_unreadable", extra={"event_id": event.pk})
        return None
    # The same printed scale as on the signed pages (signature_art.printed_size).
    w, h = signature_art.printed_size(logo, 180, height - 2)
    return SignatureBox(logo=logo, width=max(w, 40), height=max(h + 2, 16), line=False)


def above_foot(y: float) -> float:
    """A place chosen before 0.225.0 could be a little lower than the line each page's
    foot leaves room for now."""
    from documents.esign_place import FOOT

    return max(y, FOOT)


def _stamps(st) -> list:
    """(page, x, y, w, h, picture) for each signature given with a picture
    whose slot has a place on the original."""
    from documents import signature_art

    out = []
    for s in st.slots:
        e = getattr(s, "signature", None)
        if s.status != SIGNED or e is None or e.adopted_id is None or s.slot.spot is None:
            continue
        try:
            logo = signature_art.logo_block(bytes(e.adopted.png))
        except Exception:
            logger.exception("esign.picture_unreadable", extra={"event_id": e.pk})
            continue
        page, x, y, w, h = s.slot.spot
        y = above_foot(y)
        # Printed at the pen scale, resting on the spot's foot at its left.
        pw, ph = signature_art.printed_size(logo, w, h)
        # The box is never under PlacedImage's 4 points a side (a flat
        # drawing, a very long name or a narrow spot): the picture is still
        # fitted inside it at its own shape (SIR-535).
        out.append((page, x, y, min(max(pw, 4.0), w), min(max(ph, 4.0), h), logo))
    return out


def send(
    *,
    actor,
    title: str,
    kind: str,
    lines: list[tuple] | None = None,
    signers: list[Signer] | None = None,
    document: Document | None = None,
    file=None,
    category: str = Category.OTHER,
    order: str = SigningOrder.ANY,
    due_on: datetime.date | None = None,
    message: str = "",
    share_with_owners: bool = False,
    send_anyway: bool = False,
    created_by=None,
    seat=None,
    standing=None,
    supersedes=None,
    spots: list | None = None,
    spot_preset: str = "",
    expected_version: int | None = None,
    request=None,
) -> SignatureEnvelope:
    """Send a document for signature. ``lines`` from the form (or resolved
    ``signers``); ``document`` from the library or ``file`` to upload.
    D-ESIGN-ART: where each signer's signature picture goes on the original,
    ``spots`` (one ``(page, x, y, w, h)`` or None per signer, in order: a
    letter made in the portal knows its signature lines) or ``spot_preset``
    (``spots_for_preset``); neither: on the certificate page only.
    ``expected_version``: the version the places were chosen on (D-ESIGN-PLACE);
    refused when the document has a newer one."""
    from documents import services

    policy.require(actor, "esign.send")
    title = " ".join((title or "").split())[:200]
    if kind not in EnvelopeKind.values:
        raise EsignError("Choose what type of document this is.")
    if order not in SigningOrder.values:
        raise EsignError("Choose the signing order.")
    if due_on is not None and due_on < timezone.localdate():
        raise EsignError("The due date is in the past.")
    if (document is None) == (file is None):
        raise EsignError("Choose a document from the library or upload a PDF.")
    warnings: list[str] = []
    if signers is None:
        signers, warnings = resolve(lines or [])
    if not signers:
        raise EsignError(
            "Nobody would be asked to sign: " + (" ".join(warnings) or "add a signer.")
        )
    if warnings and not send_anyway:
        raise EsignError("Check the signers first: " + " ".join(warnings))
    sender = created_by or _actor_user(actor)
    if sender is None:
        raise EsignError("An envelope needs a sender.")
    if file is not None:
        if (file.name or "").lower().rsplit(".", 1)[-1] != "pdf":
            raise EsignError("Upload a PDF.")
        check_file(file)
        if spots is None and spot_preset:  # also refused before it is filed
            spots_for_preset(file.read(), spot_preset, len(signers))
            file.seek(0)
        try:
            document = services.create_document(
                title=title or file.name,
                category=category if category in Category.values else Category.OTHER,
                visibility=Visibility.BOARD,
                file=file,
                actor=actor,
                request=request,
            )
        except services.DocumentError as exc:
            raise EsignError(str(exc)) from exc
    elif (
        actor is not SYSTEM and not Document.objects.for_user(actor).filter(pk=document.pk).exists()
    ):
        raise EsignError("That document is not in the library.")
    document.refresh_from_db()
    version = document.current_version
    if version is None:
        raise EsignError("That document has no file yet.")
    if expected_version is not None and version.pk != expected_version:
        raise EsignError(
            "The document has a newer version than the one being sent for signature: send the "
            "document again."
        )
    _data, pages = _sendable(version)
    title = title or document.title
    if spots is None and spot_preset:
        spots = spots_for_preset(_data, spot_preset, len(signers))
    spots = _check_spots(spots, pages, len(signers))
    with transaction.atomic():
        if supersedes is not None:
            # One newer version per envelope: serialise on the envelope it
            # replaces (an advisory lock: envelopes are append-only).
            lock(SignatureEnvelope, supersedes.pk)
            if SignatureEnvelope.objects.filter(supersedes=supersedes).exists():
                raise EsignError("A newer version was already sent.")
        for _ in range(5):
            ref = _new_ref()
            if not SignatureEnvelope.objects.filter(ref=ref).exists():
                break
        envelope = SignatureEnvelope.objects.create(
            ref=ref,
            title=title,
            kind=kind,
            document=document,
            version=version,
            original_sha256=version.sha256,
            original_pages=pages,
            order=order,
            due_on=due_on,
            message=(message or "").strip()[:2000],
            share_with_owners=bool(share_with_owners),
            spot_choice=spot_preset,
            supersedes=supersedes,
            seat=seat,
            standing=standing,
            created_by=sender,
        )
        for position, s in enumerate(signers, start=1):
            SignerSlot.objects.unscoped("send: signer slots").create(
                envelope=envelope,
                position=position,
                person=s.person,
                user=s.user,
                chosen_as=s.chosen_as,
                office=s.office,
                committee=s.committee,
                created_by=_actor_user(actor),
                **_spot_fields(spots[position - 1]),
            )
        SignatureEvent.objects.create(
            envelope=envelope, kind=EventKind.SENT, actor=_actor_user(actor)
        )
        record_event(
            "esign.sent",
            actor=_actor_user(actor),
            request=request,
            target=envelope,
            metadata={
                "envelope_id": envelope.pk,
                "kind": kind,
                "order": order,
                "signers": len(signers),
                "warnings": len(warnings),
                "standing": bool(standing),
                "spots": sum(1 for x in spots if x),
            },
        )
        transaction.on_commit(lambda: _ask_ready(envelope, set()))
    return envelope


# --- Email ---------------------------------------------------------------------------------


def _url(name: str, *args) -> str:
    return settings.PORTAL_BASE_URL + reverse(name, args=args)


def _when(at) -> str:
    return timezone.localtime(at).strftime("%b %-d, %Y %-I:%M %p %Z")


def _quoted(envelope) -> str:
    """The document's title for a subject line (0.60.0: every email names it)."""
    from core.text import single_line

    title = single_line(envelope.title or "")
    if len(title) > 80:
        title = title[:79].rstrip() + "\u2026"
    return f"\u201c{title}\u201d ({envelope.ref})"


def _mail(emails, subject: str, template: str, context: dict) -> None:
    """One plain message per address through comms.notify (board work, sent
    at once unless the member chose a board digest, D133). The template stays simple text."""
    from django.template.loader import render_to_string

    from comms.notify import send_now

    body = render_to_string(template, {"site": settings.SITE_NAME, **context})
    send_now(emails, subject=subject, body=body, board=True, area="Signatures")


def _ask_ready(envelope, already: set[int]) -> None:
    """Email every signer whose turn it is and who was not asked yet."""
    st = state(envelope)
    if not st.is_open:
        return
    for s in st.slots:
        if s.status != READY or s.slot.pk in already or left(s.slot):
            continue
        _mail(
            [s.slot.user.email],
            f"Please sign {_quoted(envelope)}"
            + (f" by {envelope.due_on:%B} {envelope.due_on.day}" if envelope.due_on else ""),
            "documents/esign/email_request.txt",
            {
                "envelope": envelope,
                "link": _url("signature_sign", s.slot.pk),
                "due": envelope.due_on,
            },
        )


def _ready_ids(envelope) -> set[int]:
    return {s.slot.pk for s in state(envelope).slots if s.status == READY}


# --- Signing and declining ---------------------------------------------------------------


def _norm(name: str) -> str:
    name = unicodedata.normalize("NFKC", name or "").casefold()
    name = re.sub(r"\([^)]*\)", " ", name)  # "(demo)" and the like
    return " ".join(re.sub(r"[^\w\s'-]", " ", name).split())


def _own_slot(slot: SignerSlot, actor) -> None:
    """Only the slot's own login acts on it (nobody signs for someone else)."""
    if actor is SYSTEM or getattr(actor, "pk", None) != slot.user_id:
        raise PermissionDenied("esign slot")
    policy.require(actor, "esign.sign")


def _locked(envelope) -> SignatureEnvelope:
    """Serialise work on one envelope and read it fresh. Envelopes are
    append-only, so an advisory lock, never a row lock (core.locks)."""
    lock(SignatureEnvelope, envelope.pk)
    return SignatureEnvelope.objects.get(pk=envelope.pk)


def _office_at_signing(slot) -> str:
    from community.models import BoardSeat, OfficeHolding

    with system_access("esign: office at signing"):
        offices = list(
            OfficeHolding.objects.active()
            .filter(person_id=slot.person_id)
            .values_list("office", flat=True)
        )
        if offices:
            return ", ".join(office_label(o) for o in sorted(offices))[:60]
        if BoardSeat.objects.active().filter(person_id=slot.person_id).exists():
            return "Board member"
    if slot.committee_id:
        return f"{slot.committee.name} member"[:60]
    return "Member"


def left(slot) -> bool:
    """Whether this signer can no longer sign: their role that let them has ended (#685)."""
    return not policy.can(slot.user, "esign.sign")


def signing_as(slot) -> capacity.Capacity:
    """The capacity a slot's signer signs in today (D142): a committee
    member for a committee slot; otherwise the office held that day (with
    the association's name), else "Director" while on the board."""
    if slot.committee_id:
        return capacity.committee_member(slot.committee.name)
    found = capacity.board_member(slot.person)
    if found is not None:
        return found
    return capacity.Capacity(capacity.CapacityKind.SIGNER, _office_at_signing(slot))


def sign(
    slot: SignerSlot,
    *,
    actor,
    typed_name: str,
    consent: bool,
    factor: str | None,
    fingerprint: str,
    adopted: AdoptedSignature | None = None,
    consent_version: str = "",
    finish: bool = True,
    request=None,
) -> SignatureEvent:
    """Record the signer's own signature. ``adopted``: the signature picture
    given with it (D-ESIGN-ART; the signer's own, made by ``adopt``).
    ``factor``: the second factor this session confirmed within the window
    (``fresh_mfa.fresh_type``), recorded as the method when there is one;
    otherwise the signed-in session is the
    method (D168: no fresh check is asked to sign). ``consent_version``: the
    consent wording the page showed, refused when it is no longer the current
    one. ``finish=False``: the caller holds a transaction and calls
    ``finish_if_signed`` after it, so making the signed PDF can never undo the
    signature."""
    _own_slot(slot, actor)
    method = METHOD_FOR_FACTOR.get(factor or "", SignMethod.SESSION)
    if method == SignMethod.SESSION and request is not None:
        from accounts.new_methods import phone_session

        # D164 (claims review 0.59.0, SEC-001): a phone code never signs.
        if phone_session(request, actor):
            raise EsignError(
                "A phone code cannot be used to sign electronically. Sign in with a "
                "passkey or an authenticator app (add one on My profile) and sign again, "
                "or ask the board for a paper copy to sign."
            )
    if not consent:
        raise EsignError("Check that you have read the document and agree to sign electronically.")
    if adopted is not None and (
        adopted.user_id != getattr(actor, "pk", None) or adopted.style == SignatureStyle.REMOVED
    ):
        raise EsignError("Choose your own signature.")
    typed = " ".join((typed_name or "").split())[:150]
    if not typed or _norm(typed) != _norm(slot.person.display_name):
        raise EsignError(
            "Type your full name as the portal has it: " + slot.person.display_name + "."
        )
    if consent_version and consent_version != CONSENT_VERSION:
        raise EsignError(
            "The wording you agree to changed since you opened this page. Read it and sign again."
        )
    with transaction.atomic():
        envelope = _locked(slot.envelope)
        st = state(envelope)
        mine = st.slot_state(slot)
        if not st.is_open:
            raise EsignError("This envelope is no longer open for signatures.")
        if mine is None:
            raise EsignError("This signer was replaced: there is nothing to sign here.")
        if mine.status == SIGNED:
            raise EsignError("You have already signed this document.")
        if mine.status != READY:
            raise EsignError("It is not your turn yet: the signer before you has not signed.")
        if fingerprint != envelope.original_sha256:
            raise EsignError(
                "The document changed since you opened this page. Open it again and sign."
            )
        before = _ready_ids(envelope)
        try:
            event = SignatureEvent.objects.create(
                envelope=envelope,
                slot=slot,
                kind=EventKind.SIGNED,
                actor=actor,
                typed_name=typed,
                consent_version=CONSENT_VERSION,
                method=method,
                office_label=_office_at_signing(slot),
                original_sha256=envelope.original_sha256,
                adopted=adopted,
                **signing_as(slot).fields(),
            )
        except IntegrityError as exc:
            raise EsignError("You have already signed this document.") from exc
        # No request: the audit event keeps no IP address for a signature.
        record_event(
            "esign.signed",
            actor=actor,
            target=envelope,
            channel="web",
            metadata={
                "envelope_id": envelope.pk,
                "slot_id": slot.pk,
                "method": method,
                "picture": adopted.style if adopted is not None else "",
            },
        )
        transaction.on_commit(lambda: _ask_ready(envelope, before))
    if finish:
        finish_if_signed(envelope)
    return event


def finish_if_signed(envelope: SignatureEnvelope) -> None:
    """Make the signed PDF once the last signer has signed; a failure is left
    to the background sweep (``complete_due``)."""
    if all_signed(state(envelope)):
        try:
            complete(envelope)
        except Exception:
            logger.exception("esign.complete_failed", extra={"envelope_id": envelope.pk})


def decline(slot: SignerSlot, *, actor, reason: str, request=None) -> SignatureEvent:
    _own_slot(slot, actor)
    reason = " ".join((reason or "").split())[:500]
    if not reason:
        raise EsignError("Say why you decline, so the board can follow up.")
    with transaction.atomic():
        envelope = _locked(slot.envelope)
        st = state(envelope)
        mine = st.slot_state(slot)
        if st.status not in (OPEN, DECLINED) or mine is None or mine.status in (SIGNED, "declined"):
            raise EsignError("There is nothing left to decline here.")
        try:
            event = SignatureEvent.objects.create(
                envelope=envelope, slot=slot, kind=EventKind.DECLINED, actor=actor, reason=reason
            )
        except IntegrityError as exc:
            raise EsignError("There is nothing left to decline here.") from exc
        record_event(
            "esign.declined",
            actor=actor,
            target=envelope,
            channel="web",
            metadata={"envelope_id": envelope.pk, "slot_id": slot.pk},
        )
        transaction.on_commit(
            lambda: _mail(
                [envelope.created_by.email],
                f"A signer declined {_quoted(envelope)}: replace them, change it or cancel",
                "documents/esign/email_declined.txt",
                {"envelope": envelope, "link": _url("signature_detail", envelope.pk)},
            )
        )
    return event


# --- The board's steps on an open envelope ----------------------------------------------


def _open_for_change(envelope) -> EnvelopeState:
    st = state(envelope)
    if not st.is_open:
        raise EsignError(f"This envelope is {st.words.lower()}: nothing can be changed.")
    return st


def replace_signer(
    slot: SignerSlot, *, actor, person=None, use_office: bool = False, reason: str, request=None
) -> SignerSlot:
    """A new signer in the slot's place (e.g. a new treasurer seated). The
    signatures already given stay valid: the document version is the same."""
    from community.models import OfficeHolding, Person
    from governance.models import CommitteeMembership

    policy.require(actor, "esign.send")
    reason = " ".join((reason or "").split())[:300]
    if not reason:
        raise EsignError("Say why the signer is replaced.")
    with system_access("esign: replacement signer"):
        if use_office:
            if not slot.office:
                raise EsignError("This signer was not chosen by office.")
            holding = OfficeHolding.objects.active().filter(office=slot.office).first()
            if holding is None:
                raise EsignError(f"No one holds the office of {office_label(slot.office)} today.")
            person = holding.person
        if person is None:
            raise EsignError("Choose who signs instead.")
        person = Person.objects.select_related("user").get(pk=person.pk)
        allowed = person.pk in _board_people(timezone.localdate())
        if not allowed and slot.committee_id:
            allowed = (
                CommitteeMembership.objects.active()
                .filter(committee_id=slot.committee_id, person=person)
                .exists()
            )
    if not allowed:
        raise EsignError("The new signer must be a board member (or on the slot's committee).")
    if person.user is None or not person.user.is_active:
        raise EsignError(f"{person.display_name} has no portal login.")
    with transaction.atomic():
        envelope = _locked(slot.envelope)
        st = _open_for_change(envelope)
        mine = st.slot_state(slot)
        if mine is None:
            raise EsignError("This signer was already replaced.")
        if mine.status == SIGNED:
            raise EsignError("This signer has signed: a signature is never taken back.")
        if person.pk in {s.slot.person_id for s in st.slots}:
            raise EsignError(f"{person.display_name} already signs this envelope.")
        before = _ready_ids(envelope)
        # A board letter prints each signer's name and office under their
        # line, so a replacement's picture would sit above someone else's
        # name: it goes on the certificate only. So does a place clicked on a
        # page (D-ESIGN-PLACE), usually a line naming its signer, unless the
        # same office signs there. A preset spot carries over.
        from documents.esign_place import PLACE
        from documents.letter_sheet import written_here

        keep_spot = not written_here(envelope)
        if envelope.spot_choice == PLACE and not use_office:
            keep_spot = False
        new = SignerSlot.objects.unscoped("replace signer: signer slots").create(
            envelope=envelope,
            position=slot.position,
            person=person,
            user=person.user,
            chosen_as=ChosenAs.OFFICE if use_office else ChosenAs.REPLACEMENT,
            office=slot.office if use_office else "",
            committee=slot.committee,
            replaces=slot,
            reason=reason,
            created_by=actor,
            **_spot_fields(slot.spot if keep_spot else None),
        )
        SignatureEvent.objects.create(
            envelope=envelope, slot=new, kind=EventKind.REPLACED, actor=actor, reason=reason
        )
        record_event(
            "esign.signer_replaced",
            actor=actor,
            request=request,
            target=envelope,
            metadata={"envelope_id": envelope.pk, "slot_id": new.pk, "replaced_slot_id": slot.pk},
        )
        transaction.on_commit(lambda: _ask_ready(envelope, before))
    return new


def cancel(envelope: SignatureEnvelope, *, actor, reason: str, request=None) -> SignatureEvent:
    policy.require(actor, "esign.send")
    reason = " ".join((reason or "").split())[:500]
    if not reason:
        raise EsignError("Say why the envelope is canceled.")
    with transaction.atomic():
        envelope = _locked(envelope)
        st = _open_for_change(envelope)
        try:
            event = SignatureEvent.objects.create(
                envelope=envelope, kind=EventKind.CANCELLED, actor=_actor_user(actor), reason=reason
            )
        except IntegrityError as exc:
            raise EsignError("This envelope has already ended.") from exc
        record_event(
            "esign.cancelled",
            actor=_actor_user(actor),
            request=request,
            target=envelope,
            metadata={"envelope_id": envelope.pk},
        )
        waiting = [s.slot.user.email for s in st.slots if s.status in (READY, WAITING)]
        transaction.on_commit(
            lambda: _mail(
                waiting,
                f"Signing canceled: {_quoted(envelope)} (nothing to sign)",
                "documents/esign/email_cancelled.txt",
                {"envelope": envelope},
            )
        )
    return event


def remind(envelope: SignatureEnvelope, *, actor, request=None) -> int:
    """Email the signers whose turn it is again (board: at most once an hour)."""
    if actor is not SYSTEM:
        policy.require(actor, "esign.send")
    with transaction.atomic():
        envelope = _locked(envelope)
        st = state(envelope)
        if st.status != OPEN:
            raise EsignError("Only an open envelope can be resent.")
        last = max((e.at for e in st.events if e.kind == EventKind.REMINDED), default=None)
        if actor is not SYSTEM and last and timezone.now() - last < MANUAL_REMINDER_GAP:
            raise EsignError("A reminder went out less than an hour ago.")
        # Never someone who can no longer sign: whoever sent it is told on My items.
        ready = [s for s in st.slots if s.status == READY and not left(s.slot)]
        if not ready:
            return 0
        SignatureEvent.objects.create(
            envelope=envelope, kind=EventKind.REMINDED, actor=_actor_user(actor)
        )
        record_event(
            "esign.reminded",
            actor=_actor_user(actor),
            request=request,
            target=envelope,
            metadata={"envelope_id": envelope.pk, "signers": len(ready)},
        )
        transaction.on_commit(lambda: _ask_ready(envelope, set()))
    return len(ready)


def send_reminders(now=None) -> int:
    """Daily: an envelope still waiting is resent every few days, a few times."""
    now = now or timezone.now()
    count = 0
    ended = SignatureEvent.objects.filter(kind__in=[EventKind.COMPLETED, EventKind.CANCELLED])
    for envelope in SignatureEnvelope.objects.exclude(pk__in=ended.values("envelope_id")).order_by(
        "id"
    ):
        events = list(envelope.events.all())
        auto = [e for e in events if e.kind == EventKind.REMINDED and e.actor_id is None]
        if len(auto) >= AUTO_REMINDERS:
            continue
        last = max(
            (
                e.at
                for e in events
                if e.kind
                in (EventKind.SENT, EventKind.REMINDED, EventKind.SIGNED, EventKind.REPLACED)
            ),
            default=envelope.created_at,
        )
        if now - last < datetime.timedelta(days=REMIND_EVERY_DAYS):
            continue
        try:
            count += 1 if remind(envelope, actor=SYSTEM) else 0
        except EsignError:
            continue
    return count


def new_version(envelope: SignatureEnvelope, *, actor, file, reason: str = "", request=None):
    """A changed document: a new version in the library and a new envelope to
    the same signers. Signatures on the earlier version do not carry over."""
    from documents import esign_place, services

    policy.require(actor, "esign.send")
    from documents.models import BoardLetterEvent

    if BoardLetterEvent.objects.filter(kind="sent", envelope=envelope).exists():
        # A board letter changes only on its own page, where the board agrees
        # the new wording before it is signed (D-LETTERS).
        raise EsignError(
            "This is a board letter: cancel this signing, then change the wording on the "
            "letter's page, where the board agrees it again."
        )
    st = state(envelope)
    if SignatureEnvelope.objects.filter(supersedes=envelope).exists():
        raise EsignError("A newer version was already sent.")
    if st.status == CANCELLED:
        raise EsignError("This envelope was canceled: send the document again instead.")
    if file is None or (file.name or "").lower().rsplit(".", 1)[-1] != "pdf":
        raise EsignError("Upload the changed document as a PDF.")
    check_file(file)
    # Together: when the new one can't be sent, the earlier one stays open and the
    # changed file is not the library's current version. Only a file still waiting
    # for its malware scan stays in the library, so that it can be scanned.
    try:
        with removed_on_failure() as written, transaction.atomic():
            transaction.on_commit(written.clear)
            envelope = _locked(envelope)
            st = state(envelope)  # a signer may have been replaced meanwhile
            if st.status == CANCELLED:
                raise EsignError("This envelope was canceled: send the document again instead.")
            if SignatureEnvelope.objects.filter(supersedes=envelope).exists():
                raise EsignError("A newer version was already sent.")
            version = services.add_version(
                envelope.document,
                file=file,
                note=f"Changed for signing (replaces signing {envelope.ref})",
                actor=actor,
                request=request,
            )
            written.append(version.file)
            envelope.document.refresh_from_db()
            st = state(envelope)  # and once more after the upload, the slow part
            if services.downloadable(version):
                data, pages = _sendable(version)
                signers = [
                    Signer(
                        s.slot.person,
                        s.slot.user,
                        s.slot.chosen_as,
                        s.slot.office,
                        s.slot.committee,
                    )
                    for s in st.slots
                ]
                spots = esign_place.carried(envelope, [s.slot.spot for s in st.slots], data, pages)
                if st.is_open:
                    cancel(
                        envelope,
                        actor=actor,
                        reason="A changed version of the document was sent as a new envelope.",
                        request=request,
                    )
                return send(
                    actor=actor,
                    title=envelope.title,
                    kind=envelope.kind,
                    signers=signers,
                    document=envelope.document,
                    order=envelope.order,
                    due_on=envelope.due_on
                    if envelope.due_on and envelope.due_on >= timezone.localdate()
                    else None,
                    message=envelope.message,
                    share_with_owners=envelope.share_with_owners,
                    supersedes=envelope,
                    spots=spots,
                    spot_preset=envelope.spot_choice,
                    expected_version=version.pk,
                    request=request,
                )
    except services.InfectedUpload as exc:
        # Its audit record went with the step that was undone.
        exc.recorded = services.record_infected(envelope.document, actor=actor, request=request).pk
        raise EsignError(str(exc)) from exc
    except services.DocumentError as exc:
        raise EsignError(str(exc)) from exc
    raise EsignError(
        "The changed file is in the library, but it has not passed its malware scan yet. Once "
        "the library shows it as available, cancel this signing and send the document again."
    )


def _carried(spot, pages_before: int, pages: int):
    """A place on a changed document, for an envelope sent before the choice was
    recorded (always a preset's): still on the last page when it was there;
    none when its page is gone. See ``esign_place.carried``."""
    if spot is None:
        return None
    page, *box = spot
    page = pages if page == pages_before else page
    return (page, *box) if page <= pages else None


# --- Completion ---------------------------------------------------------------------------


def _certificate(
    envelope: SignatureEnvelope, st: EnvelopeState, seal_sha: str, *, record: bool = False
) -> list:
    """The certificate of completion's pages; ``record``: the signing record
    made later, which stands beside the signed PDF (``record_pdf``)."""
    from core.pdf import letterhead, long_date, plain

    v = envelope.version
    p = [
        # House style (0.58.0); every page already carries the signing footer.
        *letterhead(footer=False),
        ("title", "Signing Details"),
        ("normal", f"**Signing {envelope.ref}** · {settings.SITE_NAME}"),
        # D-VERIFY-PUBLIC: anyone holding the file checks it without signing in.
        (
            "small",
            f"Check this document at {settings.PORTAL_BASE_URL}/verify/ with the code "
            f"{envelope.ref}, or by uploading "
            + ("the signed PDF (not this sheet)." if record else "this file."),
        ),
        ("gap", ""),
        ("normal", "Document: " + plain(envelope.title)),
        ("normal", f"Library version: {v.number} ({plain(v.original_filename)})"),
        ("normal", f"Pages in the original: {envelope.original_pages}"),
        (
            "small",
            "Fingerprint of the original (SHA-256 of the exact file every signer was shown):",
        ),
        ("mono", envelope.original_sha256),
        (
            "normal",
            f"Sent by {plain(_display(envelope.created_by))} on {_when(envelope.created_at)} · "
            + SigningOrder(envelope.order).label.lower(),
        ),
        ("subheading", "Signatures"),
    ]
    for n, s in enumerate((x for x in st.slots if x.status == SIGNED), start=1):
        e = s.signature
        p.append(
            (
                "normal",
                # The name signed under, whatever the person is called now (#685).
                f"{n}. **{plain(e.typed_name or s.slot.person.display_name)}** · "
                f"{plain(e.office_label)}",
            )
        )
        picture = _picture(e)
        if picture is not None:
            p.append(("signature", picture))
        p += [
            ("small", f"Signing as: {plain(e.signing_as_display)}"),
            ("small", f"Signed {_when(e.at)} · typed name: {plain(e.typed_name)}"),
            (
                "small",
                f"Confirmed with: {SignMethod(e.method).label.lower()} · consent wording "
                f"{e.consent_version} · fingerprint seen: {e.original_sha256[:12]}"
                + (" (matches)" if e.original_sha256 == envelope.original_sha256 else " (DIFFERS)"),
            ),
        ]
    history = [
        e
        for e in st.events
        if e.kind in (EventKind.DECLINED, EventKind.REPLACED, EventKind.REMINDED)
    ]
    if history:
        p.append(("subheading", "History"))
        for e in history:
            if e.kind == EventKind.DECLINED:
                line = f"{plain(e.slot.person.display_name)} declined: {plain(e.reason)}"
            elif e.kind == EventKind.REPLACED:
                old = e.slot.replaces.person.display_name if e.slot.replaces_id else "a signer"
                line = (
                    f"{plain(old)} was replaced by {plain(e.slot.person.display_name)}"
                    f" ({plain(e.reason)})"
                )
            else:
                line = "Reminder sent to the signers"
            p.append(("small", f"{_when(e.at)}: {line}"))
    p += [
        ("subheading", "Consent to sign electronically"),
        *_consent_lines(st),
        ("gap", ""),
    ]
    if record:
        return [
            *p,
            (
                "small",
                ("The signed PDF is sealed" if seal_sha else "The signed PDF is not sealed")
                + f"; this sheet is not. Made from the portal's records on "
                f"{long_date(timezone.localdate())}; names other than the signers' are as of "
                "that day.",
            ),
        ]
    p += [
        (
            "small",
            (
                "This file is sealed with the association's document seal certificate (SHA-256 "
                f"{seal_sha[:16]}...): a PDF reader shows if it changed after completion."
            )
            if seal_sha
            else "This file is not digitally sealed (the portal has no seal certificate yet).",
        ),
        (
            "small",
            "Check a copy on the portal: Verify a signed document, or by the signing ID above.",
        ),
    ]
    return p


def _display(user) -> str:
    person = getattr(user, "person", None)
    return getattr(person, "display_name", "") or "a board member"


def complete(envelope: SignatureEnvelope) -> SignedDocument | None:
    """Make, seal and file the signed PDF once every signer has signed.
    Idempotent: a completed envelope is left alone."""
    from documents import esign_pdf, esign_seal, services

    with transaction.atomic():
        envelope = _locked(envelope)
        existing = SignedDocument.objects.filter(envelope=envelope).first()
        if existing:
            return existing
        st = state(envelope)
        if st.status != OPEN or not all_signed(st):
            return None
        original = _read(envelope.version)
        if hashlib.sha256(original).hexdigest() != envelope.original_sha256:
            raise EsignError("The stored original no longer matches its fingerprint.")
        cert = esign_seal.configured()
        seal_sha = cert.sha256 if cert else ""
        from documents import letter_sheet

        stamps, extra = _stamps(st), {}
        alone = letter_sheet.pages_only(envelope, st, original)
        if alone:  # D-ONE-SHEET-UPLOADS
            extra = _on_pages(envelope, st, stamps)
        if letter_sheet.laid_out(envelope):  # D-ONE-SHEET: the letter says it itself
            stamps, notes = letter_sheet.marks(st)
            extra = {"notes": notes, "check": letter_sheet.check_line(envelope.ref)}
            alone = letter_sheet.stands_alone(envelope, st)
        data = esign_pdf.build(
            original,
            [] if alone else _certificate(envelope, st, seal_sha),
            ref=envelope.ref,
            fingerprint=envelope.original_sha256,
            title=envelope.title,
            stamps=stamps,
            **extra,
        )
        # The original kept to the limit when it was sent; its certificate pages come on top.
        pages = esign_pdf.page_count(data, limit=None)
        sealed = False
        if cert:
            data, seal_sha = esign_seal.seal(data, reason=f"Signing {envelope.ref} completed")
            sealed = True
        source = envelope.document
        visibility = Visibility.OWNERS if envelope.share_with_owners else Visibility.BOARD
        folder = source.folder if source.folder and source.folder.visibility == visibility else None
        with system_access("esign: file the signed document"):
            document = Document.objects.create(
                title=f"{envelope.title} (signed)"[:200],
                category=source.category if source.category != Category.LOT else Category.OTHER,
                visibility=visibility,
                folder=folder,
                description=f"Signed copy of signing {envelope.ref}.",
                dated_on=timezone.localdate(),
                created_by=envelope.created_by,
            )
        upload = SimpleUploadedFile(
            f"{envelope.ref}-signed.pdf", data, content_type="application/pdf"
        )
        version = services._store_version(
            document, upload, actor=envelope.created_by, note=f"Signing {envelope.ref}"
        )
        signed = SignedDocument.objects.create(
            envelope=envelope,
            document=document,
            version=version,
            sha256=hashlib.sha256(data).hexdigest(),
            pages=pages,
            sealed=sealed,
            seal_certificate_sha256=seal_sha if sealed else "",
        )
        SignatureEvent.objects.create(envelope=envelope, kind=EventKind.COMPLETED)
        record_event(
            "esign.completed",
            target=envelope,
            metadata={
                "envelope_id": envelope.pk,
                "document_id": document.pk,
                "pages": pages,
                "sealed": sealed,
            },
        )
        emails = {s.slot.user.email for s in st.slots} | {envelope.created_by.email}
        transaction.on_commit(
            lambda: _mail(
                emails,
                f"Signed by everyone: {_quoted(envelope)}",
                "documents/esign/email_completed.txt",
                {"envelope": envelope, "link": _url("signature_signed", envelope.pk)},
            )
        )
    return signed


def _on_pages(envelope, st, stamps: list) -> dict:
    """What ``esign_pdf.build`` gets for a document signed on its own pages."""
    from documents import letter_sheet

    return {
        "notes": letter_sheet.typed_marks(st, stamps),
        "foot": lambda page, pages: letter_sheet.page_foot(envelope.ref, page, pages),
    }


def has_certificate_page(signed: SignedDocument) -> bool:
    """False for a board letter on its own page (D-ONE-SHEET) and for a PDF with
    every signature on its pages (D-ONE-SHEET-UPLOADS)."""
    return signed.pages > signed.envelope.original_pages


def on_certificate(envelope, st: EnvelopeState, signed: SignedDocument | None) -> bool:
    """Whether the signed PDF people get has (or, still open, will have) a
    certificate page. Still open, a reason that needs the file read (a document
    signed here before, a very narrow page) is only known at the end."""
    from documents import letter_sheet, services

    if signed is not None:
        short = short_copy(signed)
        served = short is not None and services.downloadable(short.version)
        return has_certificate_page(signed) and not served
    return not (
        letter_sheet.stands_alone(envelope, st) or letter_sheet.signs_on_pages(envelope, st)
    )


def short_copy(signed: SignedDocument | None) -> SignedCopy | None:
    """The copy without the certificate page, when one was made later."""
    if signed is None:
        return None
    return SignedCopy.objects.filter(signed=signed).select_related("version").first()


def first_signed(version_id: int | None):
    """The first signed file, when ``version_id`` is its copy without the Signing Details
    sheet (a query of version ids, empty otherwise). The copy is the portal's own work, so
    what was approved, agreed or packed with the first file still stands."""
    return SignedCopy.objects.filter(version_id=version_id).values("signed__version_id")


def is_copy_of(version_id: int | None, first_id: int | None) -> bool:
    """Whether ``version_id`` is the portal's own copy of the signed file ``first_id``."""
    return first_signed(version_id).filter(signed__version_id=first_id).exists()


def why_sheet(signed: SignedDocument) -> str:
    """Why the signed PDF people get still ends with the Signing Details sheet, in one
    line for the pages (owner 2026-12-29). The file is not read for it: that can
    take seconds."""
    from documents import esign_seal, letter_sheet, services
    from documents.public_verify import _executive

    envelope = signed.envelope
    st = state(envelope)
    gone = "the stored file was disposed of under the retention schedule"
    if (short := short_copy(signed)) is not None:
        refused = "the malware scan refused the copy without it"
        why = gone if services.disposed(short.version) else refused
    elif any(s.slot.spot is None for s in st.slots):
        why = "somebody signed without a place on the document's own pages"
    elif letter_sheet.written_here(envelope):
        why = "the letter itself has no room for when each person signed"
    elif _executive(envelope):
        why = "the online check doesn't say who signed a document of an executive session"
    elif not letter_sheet.signs_on_pages(envelope, st):
        why = "a typed name is too long for its place on the page"
    elif services.disposed(envelope.version) or services.disposed(signed.version):
        why = gone
    elif _newer_version(signed):
        why = "the library has a newer version of this document, which stays the current one"
    elif _letter_sent(envelope):
        why = "the letter was sent with it"
    elif signed.sealed and esign_seal.configured() is None:
        why = "it is sealed, and the portal has no document seal certificate to seal a copy with"
    elif cache.get(_refused_key(signed)):
        why = "the document was signed here before or a page is too narrow for the line at its foot"
    else:
        return (
            "The Signing Details sheet stays when the document was signed here before or a page "
            "is too narrow for the line at its foot. Otherwise a copy without it is made within "
            "a day."
        )
    return f"It ends with the Signing Details sheet because {why}."


class KeepsSheet(EsignError):
    """No copy can be made without the Signing Details sheet."""

    def __init__(self):
        super().__init__("The Signing Details sheet has to stay on this one.")


TRY_AGAIN = "The copy could not be made now. Try again later."
REFUSED_FOR = 30 * 24 * 3600  # seconds a file's own "no" is remembered: the original never changes


def _refused_key(signed: SignedDocument) -> str:
    return f"esign:keeps-certificate:{signed.pk}"


def _newer_version(signed: SignedDocument) -> bool:
    """Whether somebody filed another version on the signed document: a copy the
    portal makes by itself never takes its place."""
    with system_access("esign: the signed document's current version"):
        current = (
            Document.objects.filter(pk=signed.document_id)
            .values_list("current_version_id", flat=True)
            .first()
        )
    return current != signed.version_id


def _letter_ids(envelope: SignatureEnvelope) -> set[int]:
    """The board letters this signing was made for or turned into."""
    from documents.models import BoardLetterEvent
    from documents.models import BoardLetterEventKind as Kind

    sent = BoardLetterEvent.objects.filter(kind=Kind.SENT, envelope=envelope)
    return set(sent.values_list("letter_id", flat=True))


def _letter_sent(envelope: SignatureEnvelope) -> bool:
    """Whether this signing's letter was sent, or PostGrid may still mail a piece of it:
    its page keeps the file that went out. A send that failed, or was only a test,
    mailed nothing."""
    from documents import board_letters
    from documents.models import BoardLetter
    from documents.models import BoardLetterEventKind as Kind

    went = (Kind.MAILED_HAND, Kind.EMAILED, Kind.EMAILED_HAND)
    for letter in BoardLetter.objects.filter(pk__in=_letter_ids(envelope)):
        events = list(letter.events.all())
        st = board_letters.LetterState(letter, None, "", events=events)
        if st.unanswered or st.uncanceled:
            return True
        if any(e.kind in went or (e.kind == Kind.MAILED_SERVICE and e.live) for e in events):
            return True
    return False


def _keeps_certificate(signed: SignedDocument) -> bool:
    """Whether no copy can be made without the Signing Details sheet, as far as is
    known without reading the file."""
    from documents import letter_sheet, services

    envelope = signed.envelope
    st = state(envelope)
    if not has_certificate_page(signed) or any(s.slot.spot is None for s in st.slots):
        return True
    if services.disposed(envelope.version) or services.disposed(signed.version):
        return True
    if _newer_version(signed) or _letter_sent(envelope):
        return True
    return not letter_sheet.signs_on_pages(envelope, st)


def make_short_copy(envelope: SignatureEnvelope) -> SignedCopy:
    """A copy of a completed signing without its Signing Details sheet
    (D-ONE-SHEET-UPLOADS), from the same original and the same signatures: nobody
    signs again. It is filed as the signed document's newest version; the first
    signed file and its record stay, and Verify answers genuine for both. The
    portal makes it by itself (``leave_out_sheets``, D-SIGNING-DETAILS)."""
    with removed_on_failure() as written, transaction.atomic():
        transaction.on_commit(written.clear)
        return _short_copy(envelope)


def leave_out_sheets() -> int:
    """Sweep (D-SIGNING-DETAILS): signings completed with a Signing Details sheet they
    don't need get their copy without it. One that keeps its sheet is left alone; one
    that can't be made now (no seal certificate, a file still being scanned) is
    looked at again the next day."""
    from documents import letter_sheet

    done = failed = 0
    waiting = SignedDocument.objects.filter(
        short__isnull=True, pages__gt=F("envelope__original_pages")
    ).select_related("envelope", "envelope__version", "version")
    for signed in waiting:
        try:
            if _keeps_certificate(signed) or cache.get(_refused_key(signed)):
                continue
            # Read before anything is locked: that can take seconds.
            envelope = signed.envelope
            original = _read(envelope.version)
            if hashlib.sha256(original).hexdigest() != envelope.original_sha256:
                raise RuntimeError("the stored original no longer matches its fingerprint")
            if not letter_sheet.pages_only(envelope, state(envelope), original):
                cache.set(_refused_key(signed), True, REFUSED_FOR)
                continue
            make_short_copy(envelope)
            done += 1
        except KeepsSheet:
            continue
        except EsignError:
            logger.warning("esign.short_copy_waits", extra={"envelope_id": signed.envelope_id})
        except Exception:  # the PDF, the seal or the file store; nothing is kept
            logger.exception("esign.short_copy_failed", extra={"envelope_id": signed.envelope_id})
            failed += 1
    if failed:  # run again for these only (D-FAILED-WORK)
        raise RuntimeError(f"{failed} signed document(s) could not be copied without the sheet")
    return done


def _short_copy(envelope: SignatureEnvelope) -> SignedCopy:
    from documents import esign_pdf, esign_seal, letter_sheet, services
    from documents.models import BoardLetter, LegalHold

    # A letter being sent finishes first, and then keeps the file that went out. Letters
    # before envelopes, the order ``board_letters`` takes them in.
    letters = _letter_ids(envelope)
    for letter_id in sorted(letters):
        lock(BoardLetter, letter_id)
    # One after the other with a disposal under the retention schedule: it either
    # sees this copy, and leaves the first file, or is done before this looks.
    lock(LegalHold, 0)
    envelope = _locked(envelope)
    if _letter_ids(envelope) != letters:  # a letter was made from it meanwhile, not locked here
        raise EsignError(TRY_AGAIN)
    signed = SignedDocument.objects.filter(envelope=envelope).first()
    if signed is None:
        raise EsignError("This has not been signed by everyone yet.")
    existing = short_copy(signed)
    if existing is not None:
        return existing
    with system_access("esign: the signed document, while its copy is filed"):
        Document.objects.select_for_update(of=("self",)).get(pk=signed.document_id)
    if _keeps_certificate(signed):
        raise KeepsSheet()
    original = _read(envelope.version)
    if hashlib.sha256(original).hexdigest() != envelope.original_sha256:
        raise EsignError("The stored original no longer matches its fingerprint.")
    st = state(envelope)
    if not letter_sheet.pages_only(envelope, st, original):
        raise KeepsSheet()
    stamps = _stamps(st)
    data = esign_pdf.build(
        original,
        [],
        ref=envelope.ref,
        fingerprint=envelope.original_sha256,
        title=envelope.title,
        stamps=stamps,
        **_on_pages(envelope, st, stamps),
    )
    pages = esign_pdf.page_count(data, limit=None)
    seal_sha = ""
    sealed = esign_seal.configured() is not None
    if sealed:
        data, seal_sha = esign_seal.seal(
            data, reason=f"Signing {envelope.ref}: copy without the Signing Details sheet"
        )
    elif signed.sealed:
        raise EsignError(
            "The signed PDF is sealed, but the portal has no document seal certificate now. "
            "Add one on Keys and connections first."
        )
    version = services._store_version(
        signed.document,
        SimpleUploadedFile(f"{envelope.ref}-signed.pdf", data, content_type="application/pdf"),
        actor=SYSTEM,
        note=f"Signing {envelope.ref}, without the Signing Details sheet",
    )
    if not services.downloadable(version):
        # Kept, it would take the first signed file's place while nobody can open it.
        raise EsignError(TRY_AGAIN)
    copy = SignedCopy.objects.create(
        signed=signed,
        version=version,
        sha256=hashlib.sha256(data).hexdigest(),
        pages=pages,
        sealed=sealed,
        seal_certificate_sha256=seal_sha,
        created_by=envelope.created_by,
    )
    record_event(
        "esign.short_copy_made",
        target=envelope,
        metadata={
            "envelope_id": envelope.pk,
            "document_id": signed.document_id,
            "pages": pages,
            "sealed": sealed,
        },
    )
    return copy


def signed_by_hash(digest: str):
    """(signing's record, the file's own row) of exactly a signed file, or (None, None)."""
    signed = (
        SignedDocument.objects.filter(sha256=digest)
        .select_related("envelope", "envelope__version")
        .first()
    )
    if signed is not None:
        return signed, signed
    copy = (
        SignedCopy.objects.filter(sha256=digest)
        .select_related("signed__envelope", "signed__envelope__version")
        .first()
    )
    return (copy.signed, copy) if copy is not None else (None, None)


def record_pdf(signed: SignedDocument) -> bytes:
    """The Signing Details sheet of a completed signing, made when asked for
    from its append-only rows (D-ONE-SHEET: a board letter carries no
    certificate page)."""
    from core import pdf

    envelope = signed.envelope
    with system_access("esign: the signing record"):
        blocks = _certificate(
            envelope, state(envelope), signed.seal_certificate_sha256, record=True
        )
    return pdf.render(blocks, title=f"Signing Details {envelope.ref}")


def complete_due() -> int:
    """Sweep: complete any fully signed envelope whose completion did not run
    (an error after the last signature)."""
    done = failed = 0
    ended = SignatureEvent.objects.filter(kind__in=[EventKind.COMPLETED, EventKind.CANCELLED])
    for envelope in SignatureEnvelope.objects.exclude(pk__in=ended.values("envelope_id")):
        if all_signed(state(envelope)):
            try:
                if complete(envelope):
                    done += 1
            except Exception:
                logger.exception("esign.complete_failed", extra={"envelope_id": envelope.pk})
                failed += 1
    if failed:  # run again for these only (D-FAILED-WORK)
        raise RuntimeError(f"{failed} signed document(s) could not be completed")
    return done


# --- Standing acknowledgements for new board members ------------------------------------


def add_standing(*, document: Document, kind: str, actor, request=None) -> StandingAcknowledgement:
    policy.require(actor, "esign.send")
    if kind not in EnvelopeKind.values:
        raise EsignError("Choose what type of document this is.")
    if document.current_version is None:
        raise EsignError("That document has no file yet.")
    _sendable(document.current_version)
    if StandingAcknowledgement.objects.filter(document=document, active=True).exists():
        raise EsignError("That document is already on the list.")
    item = StandingAcknowledgement.objects.create(document=document, kind=kind, added_by=actor)
    record_event(
        "esign.standing_changed",
        actor=actor,
        request=request,
        target=item,
        metadata={"standing_id": item.pk, "active": True},
    )
    return item


def set_standing_active(item: StandingAcknowledgement, *, active: bool, actor, request=None):
    policy.require(actor, "esign.send")
    item.active = bool(active)
    item.save(update_fields=["active"])  # kept in its change history
    record_event(
        "esign.standing_changed",
        actor=actor,
        request=request,
        target=item,
        metadata={"standing_id": item.pk, "active": bool(active)},
    )
    return item


def send_standing_for_seat(seat) -> int:
    """Send the standing acknowledgements to a newly seated board member: the
    seat has started, was recorded after the item was listed, and the person
    has a login. Each item once per seat."""
    from community.models import BoardSeat

    today = timezone.localdate()
    with system_access("esign: standing acknowledgements"):
        seat = BoardSeat.objects.select_related("person", "person__user").get(pk=seat.pk)
    if not (seat.term_start <= today and (seat.ended_on is None or seat.ended_on > today)):
        return 0
    user = seat.person.user
    if user is None or not user.is_active:
        return 0
    sent = 0
    for item in StandingAcknowledgement.objects.filter(
        active=True, added_at__lte=seat.created_at
    ).select_related("document", "document__current_version"):
        if SignatureEnvelope.objects.filter(seat=seat, standing=item).exists():
            continue
        try:
            send(
                actor=SYSTEM,
                title=item.document.title,
                kind=item.kind,
                signers=[Signer(seat.person, user, ChosenAs.PERSON)],
                document=item.document,
                due_on=today + datetime.timedelta(days=STANDING_DUE_DAYS),
                message="Every new board member is asked to sign this when seated.",
                created_by=item.added_by,
                seat=seat,
                standing=item,
            )
        except (EsignError, IntegrityError):
            logger.warning("esign.standing_not_sent", extra={"standing_id": item.pk})
            continue
        sent += 1
    return sent


def send_conflict_of_interest(*, year: int, due_on: datetime.date | None = None):
    """The governance calendar's yearly conflict-of-interest topic (0.48.0,
    D124): send the board's conflict-of-interest policy (the active standing
    acknowledgement of that kind) to every serving board member as one
    envelope. Returns it, or None when no such document is set up."""
    item = (
        StandingAcknowledgement.objects.filter(active=True, kind=EnvelopeKind.CONFLICT_OF_INTEREST)
        .select_related("document", "document__current_version")
        .order_by("-added_at", "-id")
        .first()
    )
    if item is None or item.document.current_version is None:
        return None
    if due_on is not None and due_on < timezone.localdate():
        due_on = None
    try:
        return send(
            actor=SYSTEM,
            title=f"{item.document.title} ({year})",
            kind=EnvelopeKind.CONFLICT_OF_INTEREST,
            lines=[("board", None)],
            document=item.document,
            due_on=due_on,
            message="The board's yearly conflict-of-interest disclosure (governance calendar).",
            send_anyway=True,
            created_by=item.added_by,
        )
    except (EsignError, IntegrityError):
        logger.warning("esign.coi_not_sent", extra={"standing_id": item.pk})
        return None


def coi_not_sent(on: datetime.date | None = None) -> list[str]:
    """Serving board members the yearly conflict-of-interest envelope can't
    reach (no active login), by name: the agenda item lists them (Aikido
    #42, owner 2026-12-16: send it and flag who is missing)."""
    _signers, warnings = resolve([("board", None)], on)
    suffix = " has no portal login, so was left out."
    return [w[: -len(suffix)] for w in warnings if w.endswith(suffix)]


def standing_sweep() -> int:
    """Daily: seats that started since (a future-dated seat, a person who got
    a login later) get their standing acknowledgements."""
    from community.models import BoardSeat

    if not StandingAcknowledgement.objects.filter(active=True).exists():
        return 0
    with system_access("esign: seats for standing acknowledgements"):
        seats = list(BoardSeat.objects.active())
    return sum(send_standing_for_seat(seat) for seat in seats)


# --- Lists, My items and the pages' lookups ----------------------------------------------


def _board_may_read(user):
    """The envelopes whose document this board member may read in the
    library: a recused member's packet copy, or the full packet of a meeting
    they are recused from, never reaches them through a signature envelope
    (D197, Aikido #52)."""
    from documents.models import Document

    return Document.objects.for_user(user).values("pk")


def envelopes(user):
    policy.require(user, "esign.view")
    return (
        SignatureEnvelope.objects.filter(document__in=_board_may_read(user))
        .select_related("document", "created_by")
        .order_by("-created_at", "-id")
    )


def slot_for(user, pk: int) -> SignerSlot:
    """The signer's own slot, or 404 (another person's slot is never shown)."""
    from django.http import Http404

    slot = (
        SignerSlot.objects.unscoped("slot for: signer slots")
        .filter(pk=pk, user_id=getattr(user, "pk", None))
        .select_related("envelope", "person")
        .first()
    )
    if slot is None:
        raise Http404
    return slot


def may_open(user, envelope: SignatureEnvelope) -> bool:
    """The board (an envelope whose document they may read), and the
    envelope's own signers (any of their slots)."""
    if (
        policy.can(user, "esign.view")
        and _board_may_read(user).filter(pk=envelope.document_id).exists()
    ):
        return True
    return (
        SignerSlot.objects.unscoped("may open: signer slots")
        .filter(envelope=envelope, user_id=getattr(user, "pk", None))
        .exists()
    )


def my_items(user) -> list:
    from core.my_items import Item, _due_tone

    today = timezone.localdate()
    out = []
    ended = SignatureEvent.objects.filter(kind__in=[EventKind.COMPLETED, EventKind.CANCELLED])
    mine = (
        SignatureEnvelope.objects.filter(slots__user=user)
        .exclude(pk__in=ended.values("envelope_id"))
        .distinct()
    )
    for envelope in mine:
        st = state(envelope)
        for s in st.slots:
            if s.slot.user_id == user.pk and s.status == READY:
                out.append(
                    Item(
                        "Signatures",
                        f"Sign: {envelope.title}",
                        "Waiting for your signature"
                        + (f" · due {envelope.due_on:%b %-d}" if envelope.due_on else ""),
                        reverse("signature_sign", args=[s.slot.pk]),
                        _due_tone(envelope.due_on, today),
                        envelope.due_on,
                        icon="pencil",
                    )
                )
    if policy.can(user, "esign.send"):
        for envelope in SignatureEnvelope.objects.filter(created_by=user).exclude(
            pk__in=ended.values("envelope_id")
        ):
            st = state(envelope)
            gone = [
                s.slot.person.display_name for s in st.slots if s.status == READY and left(s.slot)
            ]
            if st.status == OPEN and gone:
                out.append(
                    Item(
                        "Signatures",
                        f"Can't be signed: {envelope.title}",
                        f"{', '.join(gone)} can no longer sign: replace them or cancel",
                        reverse("signature_detail", args=[envelope.pk]),
                        "warning",
                        icon="pencil",
                    )
                )
            if st.status == DECLINED:
                out.append(
                    Item(
                        "Signatures",
                        f"Declined: {envelope.title}",
                        "A signer declined: replace them, send a new version or cancel",
                        reverse("signature_detail", args=[envelope.pk]),
                        "warning",
                        icon="pencil",
                    )
                )
    return out


# --- Verification ---------------------------------------------------------------------------


@dataclass
class Verification:
    outcome: str  # genuine, original, tampered, unknown, unreadable
    envelope: SignatureEnvelope | None = None
    signed: SignedDocument | None = None
    differences: list[str] = field(default_factory=list)
    fingerprint_matches: bool = False
    seal: object = None
    pages: int = 0
    # A resale certificate issued in the portal (D192, 0.89.0).
    resale: object = None
    # D-RESALE-CORRECT (0.107.0): the certificate it matched (number, when
    # issued, who signed) and, when a corrected one replaced it, the newest.
    resale_revision: object = None
    superseded_by: object = None
    # D-VOTE-RECORD: a board vote record made by the portal (its facts).
    record: object = None
    record_facts: object = None
    # D-MINUTES-COPY: a certified copy of approved minutes, and its words.
    copy: object = None
    copy_words: str = ""


def _rate_ok(user) -> bool:
    from core import rate_limit

    # One fixed hour from the first check (catch-up #295 SEC-002).
    return not rate_limit.over(f"esign:verify:{getattr(user, 'pk', 0)}", VERIFY_PER_HOUR)


def show_details(user, envelope: SignatureEnvelope) -> bool:
    """Title and signers: the board, the envelope's signers, or anyone when
    the signed copy is shared with owners (or the viewer holds the file)."""
    return envelope.share_with_owners or may_open(user, envelope)


def verify_copy(data: bytes, *, actor, request=None) -> Verification:
    """Compare an uploaded copy with the signed files (in memory; the copy
    is never stored). Says genuine, or what differs."""
    from documents import esign_pdf, esign_seal

    policy.require(actor, "esign.verify")
    if not _rate_ok(actor):
        raise EsignError("Too many checks in the last hour. Try again later.")
    digest = hashlib.sha256(data).hexdigest()
    result = None
    signed, exact = signed_by_hash(digest)
    if signed is not None:
        result = Verification(
            "genuine",
            signed.envelope,
            signed,
            fingerprint_matches=True,
            seal=esign_seal.validate(data) if exact.sealed else None,
            pages=exact.pages,
        )
    else:
        original = SignatureEnvelope.objects.filter(original_sha256=digest).first()
        if original is not None:
            result = Verification("original", original, fingerprint_matches=True)
    if result is None:
        from governance import agenda, vote_record

        found = vote_record.by_hash(digest)
        # An executive-session decision's record is confirmed only to those
        # who read executive sessions (the auditor never does).
        if found is not None and (
            not vote_record.is_private(found)
            or (
                policy.can(actor, "meeting.view_executive")
                and not agenda.withheld_from(actor, found.result.decision.item)
            )
        ):
            result = Verification(
                "record",
                fingerprint_matches=True,
                record=found,
                record_facts=vote_record.facts(found.result),
            )
    if result is None:
        from governance import certified_minutes

        copy = certified_minutes.by_hash(digest)
        if copy is not None:
            with system_access("verify: a certified copy's meeting"):
                words = (
                    f"{certified_minutes.title_of(copy)}. {certified_minutes.status_words(copy)}"
                )
            result = Verification("minutes", fingerprint_matches=True, copy=copy, copy_words=words)
    if result is None:
        # 0.108 review EXP-001: naming a certificate in a made-up title tells
        # only those who prepare certificates whether it exists.
        result = _resale_check(data, digest, by_title=policy.can(actor, "resale.manage"))
    if result is None:
        if not data[:1024].lstrip().startswith(b"%PDF-"):
            result = Verification("unreadable")
        else:
            result = _compare(data, esign_pdf.inspect(data))
    record_event(
        "esign.verified",
        actor=actor,
        request=request,
        target=result.envelope or result.resale,
        metadata={
            "outcome": result.outcome,
            "envelope_id": result.envelope.pk if result.envelope else None,
            "resale_id": result.resale.pk if result.resale else None,
            **({"record_id": result.record.pk} if result.record is not None else {}),
            **({"copy_id": result.copy.pk} if result.copy is not None else {}),
        },
    )
    return result


RESALE_TITLE = re.compile(
    rb"(?:Resale certificate|Payoff page) (draft )?(\d{1,9})(?:(?:-|\\055)(\d{1,4}))?"
)


def _resale_check(data: bytes, digest: str, *, by_title: bool = True) -> Verification | None:
    """A resale certificate issued here (D192): exactly the issued file
    (its SHA-256), or a copy naming one in its title that differs from it."""
    from documents import esign_seal
    from ledger.models import ResaleCertificateRevision, ResaleRequest

    with system_access("verify: resale certificates"):
        # Every certificate issued, a superseded one too (D-RESALE-CORRECT):
        # still genuine, and the page says which one replaced it.
        revision = (
            ResaleCertificateRevision.objects.filter(sha256=digest, resale__state="issued")
            .select_related("resale")
            .first()
        )
        if revision is not None:
            newest = (
                ResaleCertificateRevision.objects.filter(resale_id=revision.resale_id)
                .order_by("-number")
                .first()
            )
            return Verification(
                "resale_genuine",
                resale=revision.resale,
                resale_revision=revision,
                superseded_by=newest if newest.number != revision.number else None,
                fingerprint_matches=True,
                seal=esign_seal.validate(data) if revision.sealed else None,
            )
        issued = ResaleRequest.objects.filter(issued_sha256=digest, state="issued").first()
        if issued is not None:
            return Verification(
                "resale_genuine",
                resale=issued,
                fingerprint_matches=True,
                seal=esign_seal.validate(data) if issued.sealed else None,
            )
        # 0.108: the title names "<lot>-<NN>" (117-01; the PDF writes the
        # hyphen as "\055" in its title); a certificate made before then
        # names its id alone.
        if not by_title:
            # Anyone else learns only "genuine" (the exact issued file) or no
            # match: whether a home has a resale request stays private.
            return None
        found = RESALE_TITLE.search(data[-200_000:]) or RESALE_TITLE.search(data[:200_000])
        if not found:
            return None
        if found.group(3):
            request = ResaleRequest.by_number_label(int(found.group(2)), int(found.group(3)))
        else:
            request = ResaleRequest.objects.filter(pk=int(found.group(2))).first()
        if request is None:
            return None
        if found.group(1) or request.state != "issued" or not request.issued_sha256:
            # B-11: a draft for review is not the issued copy (nothing was tampered).
            return Verification("resale_draft", resale=request)
        from ledger.services import issued_certificate

        stored = issued_certificate(request)
        original = b""
        if stored is not None:
            with stored.file.open("rb") as fh:  # B-11: closed after reading
                original = fh.read()
        issued = request
    out = Verification("resale_tampered", resale=issued)
    if original and data.startswith(original) and len(data) > len(original):
        out.differences.append(
            "Changes were added to the end of the issued file after it was issued (an "
            "incremental update, e.g. an annotation, form entry or another signature)."
        )
    else:
        out.differences.append(
            "The content differs from the issued file (text, pages or the file's "
            "structure changed)."
        )
    return out


def _compare(data: bytes, seen) -> Verification:
    from documents import esign_pdf, services

    if not seen.readable:
        return Verification("unreadable")
    candidates = SignatureEnvelope.objects.filter(ref__in=sorted(seen.refs)[:5])
    for envelope in candidates:
        signed = SignedDocument.objects.filter(envelope=envelope).first()
        fingerprints = {f[3] for f in seen.footers if f and f[0] == envelope.ref}
        matches = envelope.original_sha256[:12] in fingerprints
        out = Verification(
            "tampered", envelope, signed, fingerprint_matches=matches, pages=seen.pages
        )
        if signed is None:
            out.differences.append(
                "This signing has not been completed, so no copy is genuine yet."
            )
            return out
        if not matches:
            out.differences.append(
                # A letter's footer has no fingerprint; its file does, until it is
                # printed or saved again.
                "It lost the file details that name the document that was signed, as a copy "
                "does when it is printed or saved again."
                if fingerprints == {""}
                else "Its footers name this signing but not the fingerprint of the document "
                "that was signed."
            )
        # Compared with the file it was made from: the first, or the copy
        # without the certificate page (told apart by the total in its footers).
        short = short_copy(signed)
        filed = short if short is not None and seen.stated_total == short.pages else signed
        # A file disposed of under the retention schedule can't be read: its pages
        # were counted when it was filed.
        stored = b"" if services.disposed(filed.version) else _read(filed.version)
        if stored and data.startswith(stored) and len(data) > len(stored):
            out.differences.append(
                "Changes were added to the end of the signed file after it was completed "
                "(an incremental update, e.g. an annotation, form entry or another signature)."
            )
        numbers = seen.page_numbers
        # Pages past what is read (a limit in number and time) are counted, never called
        # missing or out of order (#558).
        looked = seen.looked
        if seen.pages < filed.pages:
            missing = sorted(set(range(1, filed.pages + 1)) - set(numbers))
            if looked < seen.pages:
                missing = []
            words = f"{filed.pages - seen.pages} page(s) were removed"
            if missing and len(missing) == filed.pages - seen.pages <= 20:
                words += " (page " + ", ".join(str(n) for n in missing) + " of the signed file)"
            out.differences.append(
                words + f": the signed file has {filed.pages}, this copy {seen.pages}."
            )
        elif seen.pages > filed.pages:
            extra = sum(1 for f in seen.footers[:looked] if not f)
            out.differences.append(
                f"{seen.pages - filed.pages} page(s) were added: the signed file has "
                f"{filed.pages}, this copy {seen.pages}"
                + (f" ({extra} without the signing footer)." if extra else ".")
            )
        # Pages behind a letter have no number of their own (D-MAIL-ATTACH).
        elif (
            stored
            and numbers != list(range(1, looked + 1))
            and numbers != esign_pdf.inspect(stored).page_numbers[:looked]
        ):
            out.differences.append("The pages are out of order or some were swapped.")
        if not out.differences or (len(out.differences) == 1 and not matches):
            out.differences.append(
                (
                    "The pages are all there, but"
                    if stored and looked >= seen.pages
                    else "It has as many pages as the signed file, but"
                )
                + " the content differs from the signed file (text, pictures or the file's "
                "structure changed)."
            )
        return out
    return Verification("unknown", pages=seen.pages)


def replaced_words(envelope: SignatureEnvelope, *, unfinished: bool = True) -> str:
    """What Verify says of a signing whose document was changed and sent again (#685), or "".
    ``unfinished``: also while the changed one waits for signatures, which the public page
    never tells (D-VERIFY-PUBLIC)."""
    newer, following = None, envelope
    while following is not None:  # a correction may itself have been corrected (SIR-504)
        following = SignatureEnvelope.objects.filter(supersedes=following).order_by("-pk").first()
        if following is None or state(following).status == CANCELLED:
            continue
        if unfinished or SignedDocument.objects.filter(envelope=following).exists():
            newer = following  # publicly, the newest one that is signed
    if newer is None:
        return ""
    signed = SignedDocument.objects.filter(envelope=newer).first()
    if signed is None:
        day = timezone.localtime(newer.created_at)
        return f"A changed version was sent for signatures on {day:%B} {day.day}, {day.year}."
    day = timezone.localtime(signed.created_at)
    return f"Replaced by a newer version, signed by {day:%B} {day.day}, {day.year}."


def verify_ref(ref: str, *, actor, request=None) -> SignatureEnvelope | None:
    policy.require(actor, "esign.verify")
    ref = (ref or "").strip().upper()
    if not REF_RE.match(ref):
        return None
    if not _rate_ok(actor):
        raise EsignError("Too many checks in the last hour. Try again later.")
    envelope = SignatureEnvelope.objects.filter(ref=ref).first()
    if envelope is not None and not may_open(actor, envelope):
        from documents.public_verify import _executive

        if _executive(envelope):
            envelope = None  # as the public page answers someone who only has the code (#685)
    record_event(
        "esign.verified",
        actor=actor,
        request=request,
        target=envelope,
        metadata={"outcome": "by_id", "envelope_id": envelope.pk if envelope else None},
    )
    return envelope
