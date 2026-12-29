"""Board letters (D-LETTERS, owner 2026-12-21): a letter from the board to
one person or company, an owner too, written in the portal, its wording agreed by
the board, signed in the portal (D121 electronic signatures, with the signers'
signature pictures placed on the letter's signature lines, D-ESIGN-ART) and
mailed by the print-and-mail service, printed and mailed by hand, or emailed.

The steps, in order (the owner: "don't send it for signing until the wording
is agreed"):

1. **Write** (``letters.write``, board): recipient name and address, subject,
   "Dear ...", the body, the closing, who signs (offices, board members by
   name, or all board members) and whether it says "CERTIFIED AND REGULAR
   MAIL". Every edit is a new ``BoardLetterVersion``; nothing is overwritten.
2. **Comment and agree** (``letters.agree``): any board member comments;
   the wording is agreed when a board member who did not write the current
   version agrees to it (approval rule ``board_letters.agree``, D181: in
   setup mode or as the sole board member the writer agrees alone, recorded
   as such). An edit after that is a new version that needs agreeing again.
3. **Send for signing** (``esign.send``): only the agreed wording. The PDF
   (letterhead, both addresses where the print-and-mail service prints them,
   the date, subject, body, closing and one signature line per signer)
   is filed in the library (board only) and sent as an envelope; each signer's line is that signer's
   signature place. The rest is D121: consent, typed name, SHA-256, the
   signed copy filed. The letter itself says who signed and when, and how to
   check it, so no certificate page follows (D-ONE-SHEET).
4. **Mail** (``mail.print``) the signed copy: through the print-and-mail
   service (PostGrid; First-Class, or Certified with or without a return
   receipt plus First-Class; the pre-launch hold and a test system refuse a
   live letter, D173), or printed and marked "mailed by hand" with the date
   and how. Or put aside with a reason. Each is one closing event.
5. **Or email** (``mail.print``, D-LETTER-WAYS): to an owner who chose email the
   portal sends the signed PDF; a letter a person emailed themselves is marked
   with its date. Neither for a letter that has to go by mail
   (``by_mail_only``). An emailed letter is done, but can still be mailed.
6. **Or only file it** (``file_only``, D-ONE-PATH): signed and kept in the library,
   nothing sent; it can still be sent later.

A letter can also start as a finished PDF (``uploaded``, D-ONE-PATH): the board agrees
and signs that very file, and the ways to send it are the same. A PDF signed under
Signatures becomes such a letter without anybody signing again (``from_signing``).

The right home (D-RIGHT-HOME): the address is compared with where the owner gets mail
today whenever the letter is about to go (``address_doubt``), an uploaded page with the
recipient chosen (``address_found``), and PostGrid's record with both.

Audit: ids, version numbers, counts and codes only (``board_letter.*``),
never the recipient, the address or the text.
"""

from __future__ import annotations

import datetime
import hashlib
import logging
import uuid
from dataclasses import dataclass, field

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from audit.services import record_event
from core import approval_rules, pdf, policy
from core.leftover_files import removed_on_failure
from core.locks import lock
from core.scoping import system_access
from documents.board_letter_models import BOARD_LETTER_END
from documents.models import (
    BoardLetter,
    BoardLetterEvent,
    BoardLetterEventKind,
    BoardLetterVersion,
    SignatureEnvelope,
    SignedDocument,
    SignerSlot,
)

logger = logging.getLogger(__name__)

AREA = "Board letters"  # My items' area
AGREE_RULE = "board_letters.agree"  # its approval rule (D181, core.approval_rules)
MAX_SIGNER_LINES = 6
FIRST_CLASS, CERTIFIED, CERTIFIED_RECEIPT = "first_class", "certified", "certified_receipt"
MAIL_CLASSES = (
    (FIRST_CLASS, "First-Class"),
    (CERTIFIED, "Certified + First-Class"),
    (CERTIFIED_RECEIPT, "Certified with return receipt + First-Class"),
)
CERTIFIED_LINE = "CERTIFIED AND REGULAR MAIL"
# The events that end a letter (a PostGrid test-mode send mails nothing, so
# it is not one); the model's one-end constraint has the same condition.
END_Q = BOARD_LETTER_END

EMAIL_KINDS = (BoardLetterEventKind.EMAILED, BoardLetterEventKind.EMAILED_HAND)
# After these the letter waits for nobody, but it can still be mailed.
SOFT_ENDS = (*EMAIL_KINDS, BoardLetterEventKind.FILED)
ABOUT = "board_letter"  # core.email.mail_about area of the portal's own email

# States, read from the events.
DRAFT, AGREED, SIGNING, SIGNED, FILED, EMAILED, MAILED, SET_ASIDE = (
    "draft",
    "agreed",
    "signing",
    "signed",
    "filed",
    "emailed",
    "mailed",
    "set_aside",
)
STATE_WORDS = {
    DRAFT: "Draft: wording not agreed yet",
    AGREED: "Wording agreed: ready to send for signing",
    SIGNING: "Out for signing",
    SIGNED: "Signed: ready to send",
    FILED: "Signed and filed: nothing sent",
    EMAILED: "Sent by email",
    MAILED: "Mailed",
    SET_ASIDE: "Put aside",
}
# A letter that can be mailed: one that was emailed or only filed can be mailed as well.
MAILABLE = (SIGNED, FILED, EMAILED)


# What ends a send that was started: from then on nothing is unknown.
SEND_KNOWN = (
    BoardLetterEventKind.MAILED_SERVICE,
    BoardLetterEventKind.NOT_SENT,
    BoardLetterEventKind.CHECKED,
)


# Two pieces, each tried twice with three requests, and their cancels, at PostGrid's
# timeout (30 seconds): past this a send with no end is one the portal stopped in.
LONGEST_SEND = datetime.timedelta(minutes=15)


class LetterError(ValueError):
    """A step that cannot be taken as asked; the message is safe to show."""


def _clean(value: str, limit: int) -> str:
    return " ".join((value or "").split())[:limit]


def _text(value: str, limit: int) -> str:
    text = (value or "").replace("\r\n", "\n").strip()
    if len(text) > limit:
        raise LetterError(f"Keep it under {limit:,} characters.")
    return text


def canonical(v) -> str:
    """The words a version consists of: what an agreement is bound to."""
    return "\n".join(
        [
            v.recipient_name,
            v.recipient_address,
            v.subject,
            v.salutation,
            v.body,
            v.closing,
            "certified" if v.certified_note else "",
            ",".join(v.signers),
            # Only when set, so earlier versions keep their fingerprint.
            *(["mail only"] if v.mail_only else []),
            *([f"owner {v.owner_key}"] if v.owner_key else []),
            *(
                [f"attachment {v.attachment.sha256} {v.attachment.words}"]
                if v.attachment_id
                else []
            ),
            *([f"uploaded {v.uploaded.sha256}"] if v.uploaded_id else []),
        ]
    )


def address_lines(text: str) -> list[str]:
    return [" ".join(x.split()) for x in (text or "").splitlines() if x.strip()]


def recipient_lines(version: BoardLetterVersion) -> list[str]:
    """The name and address as the letter prints them."""
    return [version.recipient_name, *address_lines(version.recipient_address)]


# --- Reading ------------------------------------------------------------------------------


@dataclass
class LetterState:
    letter: BoardLetter
    version: BoardLetterVersion
    status: str
    agreed: BoardLetterEvent | None = None
    sent: BoardLetterEvent | None = None
    envelope: SignatureEnvelope | None = None
    envelope_status: str = ""
    signed: SignedDocument | None = None
    end: BoardLetterEvent | None = None
    events: list = field(default_factory=list)

    @property
    def uncanceled(self) -> list[str]:
        """PostGrid's pieces from failed sends that it did not confirm
        canceling: they may still be mailed, so nothing more is sent."""
        out: list[str] = []
        for event in self.events:
            ids = event.provider_orders.split()
            if event.kind == BoardLetterEventKind.CANCEL_FAILED:
                out += [x for x in ids if x not in out]
            elif event.kind == BoardLetterEventKind.CANCELED:
                out = [x for x in out if x not in ids]
            elif event.kind == BoardLetterEventKind.CHECKED:
                out = []
        return out

    @property
    def unanswered(self) -> BoardLetterEvent | None:
        """A live send whose end is not known (PostGrid's answer was lost, or
        the portal stopped in between): PostGrid may have taken a piece that
        has no number here, so nothing more is sent until someone looked."""
        out = None
        for event in self.events:
            if event.kind in (BoardLetterEventKind.SENDING, BoardLetterEventKind.LOST):
                out = event
            elif event.kind in SEND_KNOWN:
                out = None
        return out

    @property
    def sending_now(self) -> bool:
        """A send PostGrid has not answered yet: not lost, just wait for it."""
        event = self.unanswered
        return (
            event is not None
            and event.kind == BoardLetterEventKind.SENDING
            and event.at > timezone.now() - LONGEST_SEND
        )

    @property
    def to_check(self) -> int | None:
        """The newest step that left something to look for at PostGrid; what a
        person says they checked is this one, never a later send's."""
        if not (self.uncanceled or self.unanswered):
            return None
        kinds = (
            BoardLetterEventKind.SENDING,
            BoardLetterEventKind.LOST,
            BoardLetterEventKind.CANCEL_FAILED,
        )
        return max(e.pk for e in self.events if e.kind in kinds)

    @property
    def signed_by(self) -> list[tuple[str, str]]:
        """(name, office) of who signed, as they signed; empty until signed."""
        if self.signed is None:
            return []
        from documents import esign

        return [
            (s.signature.typed_name, s.signature.office_label)
            for s in esign.state(self.envelope).slots
            if s.status == esign.SIGNED
        ]

    @property
    def final(self):
        """The signed file that is sent: the copy without the certificate page when one was
        made (``esign.short_copy``), else the signed document (its ``version``, ``pages``)."""
        from documents import esign, services

        short = esign.short_copy(self.signed)
        return short if short and services.downloadable(short.version) else self.signed

    @property
    def emailed(self) -> BoardLetterEvent | None:
        return next((e for e in reversed(self.events) if e.kind in EMAIL_KINDS), None)

    @property
    def words(self) -> str:
        return STATE_WORDS[self.status]

    @property
    def editable(self) -> bool:
        return self.status in (DRAFT, AGREED)


def state(letter: BoardLetter) -> LetterState:
    from documents import esign

    version = letter.versions.order_by("-number").first()
    events = list(BoardLetterEvent.objects.filter(letter=letter).select_related("actor", "version"))
    end = next(
        (
            e
            for e in events
            if e.kind in (BoardLetterEventKind.MAILED_HAND, BoardLetterEventKind.SET_ASIDE)
            or (e.kind == BoardLetterEventKind.MAILED_SERVICE and e.live)
        ),
        None,
    )
    for kinds in (EMAIL_KINDS, (BoardLetterEventKind.FILED,)):
        end = end or next((e for e in reversed(events) if e.kind in kinds), None)
    agreed = next(
        (
            e
            for e in reversed(events)
            if e.kind == BoardLetterEventKind.AGREED and e.version_id == version.pk
        ),
        None,
    )
    sent = next(
        (
            e
            for e in reversed(events)
            if e.kind == BoardLetterEventKind.SENT and e.version_id == version.pk
        ),
        None,
    )
    out = LetterState(letter, version, DRAFT, agreed=agreed, sent=sent, end=end, events=events)
    if sent is not None:
        out.envelope = sent.envelope
        env_state = esign.state(sent.envelope)
        out.envelope_status = env_state.status
        out.signed = SignedDocument.objects.filter(envelope=sent.envelope).first()
    if end is not None:
        out.status = (
            SET_ASIDE
            if end.kind == BoardLetterEventKind.SET_ASIDE
            else EMAILED
            if end.kind in EMAIL_KINDS
            else FILED
            if end.kind == BoardLetterEventKind.FILED
            else MAILED
        )
    elif out.signed is not None:
        out.status = SIGNED
    elif sent is not None and out.envelope_status in (esign.OPEN, esign.DECLINED):
        # A decline leaves the signing open: the board replaces the signer or
        # cancels it on the signing's page; only then may the wording change.
        out.status = SIGNING
    elif agreed is not None and sent is None:
        out.status = AGREED
    else:
        # Never agreed, or its signing was canceled: the wording is changed
        # (a new version) and agreed again.
        out.status = DRAFT
    return out


def may_view(user) -> bool:
    return policy.can(user, "letters.view")


def letters(user):
    if not may_view(user):
        return BoardLetter.objects.none()
    return BoardLetter.objects.all()


def ended_q() -> Q:
    """The events after which a letter waits for nobody."""
    return END_Q | Q(kind__in=SOFT_ENDS)


def open_letters(user):
    """The letters not mailed, emailed or put aside yet."""
    ended = BoardLetterEvent.objects.filter(ended_q(), letter=OuterRef("pk"))
    return letters(user).exclude(Exists(ended))


def get(user, pk) -> BoardLetter:
    from django.http import Http404

    found = letters(user).filter(pk=pk).first()
    if found is None:
        raise Http404
    return found


# --- 1. Write -----------------------------------------------------------------------------


def _new_ref() -> str:
    year = timezone.localdate().year
    prefix = f"L-{year}-"
    count = BoardLetter.objects.filter(ref__startswith=prefix).count()
    return f"{prefix}{count + 1:03d}"


def letter_signer_line(value: str) -> bool:
    """A board letter is signed in the board's name: all board members, an
    office or a board member by name (never a committee's members)."""
    value = (value or "").strip()
    return value == "board" or value.startswith(("office:", "person:"))


def signer_choices() -> list[tuple[str, str]]:
    from documents import esign

    return [(v, label) for v, label in esign.signer_choices() if not v or letter_signer_line(v)]


def owner_choices() -> list[tuple[str, str]]:
    """The owners a letter can be to, for the form."""
    from community.services import letter_owners

    rows = [
        (f"{person_id}:{lot_id}", f"{name}, {street}")
        for person_id, lot_id, name, street in letter_owners()
    ]
    return [("", "Not an owner"), *rows]


def _owner_ids(owner: str) -> tuple[int | None, int | None]:
    person, _, lot = (owner or "").strip().partition(":")
    if not person:
        return None, None
    if not (person.isdecimal() and lot.isdecimal() and len(owner) < 40):
        raise LetterError("Choose the owner from the list.")
    return int(person), int(lot)


def owner_key_now(version: BoardLetterVersion) -> str:
    """The owner chosen, as the form's list names them today (after a merge, the
    record that was kept)."""
    from community.services import kept_person_id

    if not version.owner_person_id:
        return ""
    return f"{kept_person_id(version.owner_person_id)}:{version.owner_lot_id}"


def owner_way(version: BoardLetterVersion):
    """How the owner the letter is to gets mail (``community.services.letter_way``):
    None for anyone else, and for someone who no longer owns that home."""
    from community.services import letter_way

    if not version.owner_person_id:
        return None
    return letter_way(version.owner_person_id, version.owner_lot_id)


@dataclass(frozen=True)
class AddressDoubt:
    """Why a signed letter must not simply be mailed where it says (D-RIGHT-HOME)."""

    left_home: str = ""  # a home the person sold or left: never mailed there
    today: str = ""  # where the owner gets mail now, when the letter says something else
    printed: str = ""  # what it says

    @property
    def words(self) -> str:
        if self.left_home:
            return (
                f"This letter is addressed to {self.left_home}, a home the person it is to has "
                "sold or left. Don't mail it: write a new one to where they get mail now."
            )
        return (
            f"This letter is addressed to {', '.join(self.printed.splitlines())}, but its owner "
            f"gets mail at {', '.join(self.today.splitlines())} today."
        )


def address_doubt(version: BoardLetterVersion) -> AddressDoubt | None:
    """Read again whenever the letter is about to go: its address was written down when
    the letter was, and the home may have sold or the owner's address changed since."""
    from community import right_home
    from community.services import kept_person_id

    address = version.recipient_address
    if not version.owner_person_id:
        left = right_home.left_by_name(version.recipient_name, address)
        return AddressDoubt(left_home=left) if left else None
    person_id = kept_person_id(version.owner_person_id)
    if left := right_home.left_home_at(address, [person_id]):
        return AddressDoubt(left_home=left)
    today = right_home.address_today(person_id, version.owner_lot_id)
    if today and not right_home.same_address(address, today):
        return AddressDoubt(today=today, printed=address)
    return None


def _refuse_wrong_address(version: BoardLetterVersion, *, address_seen: str) -> None:
    """``address_seen``: today's address, as the page showed it to whoever chose to mail
    the letter to the one on it all the same."""
    doubt = address_doubt(version)
    if doubt is None:
        return
    if doubt.left_home:
        raise LetterError(f"Not sent. {doubt.words}")
    if " ".join(address_seen.split()) != " ".join(doubt.today.split()):
        raise LetterError(
            f"Not sent. {doubt.words} If the letter is right all the same, check "
            '"Mail it to the address on the letter" and send it again.'
        )


def other_name(version: BoardLetterVersion, way) -> bool:
    """Whether the letter names somebody else than the owner chosen, who gets its email."""
    from operations import one_approver

    return not one_approver.same_name(version.recipient_name, way.name)


def _version_fields(
    *,
    recipient_name: str,
    recipient_address: str,
    subject: str,
    salutation: str,
    body: str,
    closing: str,
    certified_note: bool,
    signers: list[str],
    owner: str = "",
    mail_only: bool = False,
    attachment=None,
    kept_owner: str = "",
    uploaded=None,
    signed: bool = False,
) -> dict:
    """``kept_owner``: the owner of the version being changed, who may have
    sold since; anyone newly chosen must own the home today. ``uploaded``: the letter is
    this PDF. ``signed``: it is signed already, so nobody is asked."""
    from documents import esign

    person_id, lot_id = _owner_ids(owner)
    name = _clean(recipient_name, 120)
    lines = address_lines(recipient_address)
    if person_id is not None:
        from community.services import letter_way

        way = letter_way(person_id, lot_id)
        if way is None and owner.strip() != kept_owner:
            raise LetterError("That person does not own that home today: choose the owner again.")
        if way is not None:
            name = name or _clean(way.name, 120)
            lines = lines or address_lines(way.address)
    subject = _clean(subject, 200)
    if not name:
        raise LetterError("Who is the letter to? Add the recipient's name.")
    if not lines:
        raise LetterError("Add the recipient's mailing address.")
    if len(lines) > 5:
        raise LetterError("The address has at most five lines (with the name, six).")
    if not subject:
        raise LetterError("Add a subject line.")
    body = "" if uploaded else _text(body, 12000)
    if not body and not uploaded:
        raise LetterError("Write the letter.")
    lines_in = [x for x in (signers or []) if (x or "").strip()][:MAX_SIGNER_LINES]
    if any(not letter_signer_line(x) for x in lines_in):
        raise LetterError("A board letter is signed by board members or officers only.")
    try:
        parsed = esign.parse_lines(lines_in)
    except esign.EsignError as exc:
        raise LetterError(str(exc)) from exc
    if not parsed and not signed:
        raise LetterError("Choose who signs the letter.")
    return {
        "recipient_name": name,
        "recipient_address": "\n".join(lines),
        "subject": subject,
        "salutation": "" if uploaded else _clean(salutation, 120),
        "body": body,
        "closing": _clean(closing, 60) or "Sincerely,",
        "certified_note": bool(certified_note) and not uploaded,
        "signers": [x.strip() for x in lines_in],
        "mail_only": bool(mail_only),
        "owner_person_id": person_id,
        "owner_lot_id": lot_id,
        "attachment": attachment,
        "uploaded": uploaded,
    }


def to_address(version: BoardLetterVersion):
    """The recipient as a service is told it (``postgrid.Address``), or None when it does
    not read as a US address."""
    from comms import postgrid

    return postgrid.parse_address(
        version.recipient_name, address_lines(version.recipient_address), company=True
    )


def _refuse_other_address(data: bytes, version: BoardLetterVersion) -> None:
    """An uploaded page that names somebody else than the recipient chosen."""
    from documents import letter_address

    to = to_address(version)
    if to is None:
        return
    found = letter_address.read(data, to)
    if found.kind == letter_address.OTHER:
        raise LetterError(
            f"Not saved. The PDF is addressed to {found.printed}, but you chose "
            f"{', '.join(recipient_lines(version))}. Choose the right recipient, or upload the "
            "right letter."
        )


def _keep_upload(file, fields: dict, *, actor, request, written: list):
    """The uploaded letter in the library, board only: the file the board agrees and
    signs. Not kept when it can't be signed or is addressed to somebody else."""
    from documents import esign, services
    from documents.models import Category, Visibility

    if (file.name or "").lower().rsplit(".", 1)[-1] != "pdf":
        raise LetterError("Upload the letter as a PDF. Save a Word file as a PDF first.")
    try:
        esign.check_file(file)
        file.seek(0)
        _refuse_other_address(file.read(), BoardLetterVersion(**fields))
        file.seek(0)
        document = services.create_document(
            title=f"Letter: {fields['subject']}"[:200],
            category=Category.OTHER,
            visibility=Visibility.BOARD,
            file=file,
            dated_on=timezone.localdate(),
            description="A board letter uploaded as a PDF.",
            actor=actor,
            request=request,
        )
    except (services.DocumentError, esign.EsignError) as exc:
        raise LetterError(str(exc)) from exc
    written.append(document.current_version.file)
    if not services.downloadable(document.current_version):
        raise LetterError(
            "The malware scanner did not answer, so the letter was not saved. Try again in a few "
            "minutes."
        )
    return document.current_version


def _with_upload(fields: dict, file, kept, *, actor, request, written: list) -> dict:
    """``fields`` of a letter that is a PDF: the new ``file``, or the one it has."""
    if file is not None:
        kept = _keep_upload(file, fields, actor=actor, request=request, written=written)
    elif kept is not None:
        _refuse_other_address(_file_bytes(kept), BoardLetterVersion(**fields))
    return {**fields, "uploaded": kept}


def _file_bytes(version) -> bytes:
    """A library file, as its fingerprint says it was (D-RIGHT-HOME), and only while the
    malware scan lets the library give it out."""
    from documents import services

    if not services.downloadable(version):
        raise LetterError(
            "The letter's file can't be opened now: the malware scan holds it back. Its page in "
            "the library says why."
        )
    with version.file.open("rb") as f:
        data = f.read()
    if hashlib.sha256(data).hexdigest() != version.sha256:
        raise LetterError("The letter's file is not the one that was kept: nothing was done.")
    return data


def _add_version(letter: BoardLetter, fields: dict, actor) -> BoardLetterVersion:
    number = (letter.versions.order_by("-number").values_list("number", flat=True).first() or 0) + 1
    v = BoardLetterVersion(letter=letter, number=number, created_by=actor, **fields)
    v.sha256 = hashlib.sha256(canonical(v).encode()).hexdigest()
    v.save()
    return v


def create(*, actor, request=None, file=None, **fields) -> BoardLetter:
    """``file``: the letter as a finished PDF, instead of ``body`` (D-ONE-PATH)."""
    policy.require(actor, "letters.write")
    clean = _version_fields(**fields, uploaded=file)
    with removed_on_failure() as written, transaction.atomic():
        transaction.on_commit(written.clear)
        clean = _with_upload(
            {**clean, "uploaded": None}, file, None, actor=actor, request=request, written=written
        )
        lock(BoardLetter, 0)
        letter = BoardLetter.objects.create(ref=_new_ref(), created_by=actor)
        version = _add_version(letter, clean, actor)
        record_event(
            "board_letter.created",
            actor=actor,
            request=request,
            target=letter,
            metadata={"letter_id": letter.pk, "version": version.number},
        )
    return letter


def revise(letter: BoardLetter, *, actor, request=None, file=None, **fields) -> BoardLetterVersion:
    """A changed wording: a new version (it needs agreeing again). ``file``: a changed
    PDF, for a letter that is one."""
    policy.require(actor, "letters.write")
    before = letter.versions.order_by("-number").first()
    own = ""
    theirs = still_theirs(letter, actor)
    if not theirs:
        own = _refuse_own(letter, actor=actor, action="revise", request=request)
    owner = (fields.get("owner") or "").strip()
    earlier = owner_key_now(before)
    if owner and earlier and owner != earlier:
        # Another owner: the earlier one's name and address, left as they were
        # on the form, are replaced by the new owner's.
        if _clean(fields["recipient_name"], 120) == before.recipient_name:
            fields["recipient_name"] = ""
        if "\n".join(address_lines(fields["recipient_address"])) == before.recipient_address:
            fields["recipient_address"] = ""
    if file is not None and not before.uploaded_id:
        raise LetterError("This letter is written here: change its wording instead.")
    clean = _version_fields(**fields, kept_owner=earlier, uploaded=before.uploaded)
    with removed_on_failure() as written, transaction.atomic():
        transaction.on_commit(written.clear)
        clean = _with_upload(
            {**clean, "uploaded": None},
            file,
            before.uploaded,
            actor=actor,
            request=request,
            written=written,
        )
        lock(BoardLetter, letter.pk)
        st = state(letter)
        if theirs and not still_theirs(letter, actor):
            raise LetterError("The wording was agreed meanwhile: open the letter again.")
        if not st.editable:
            raise LetterError(
                "The letter is out for signing or done: cancel the signing first to change it."
                if st.status == SIGNING
                else "This letter can no longer change."
            )
        probe = BoardLetterVersion(letter=letter, **clean)
        # After a canceled signing the same words may go to the board again.
        same = hashlib.sha256(canonical(probe).encode()).hexdigest() == st.version.sha256
        if same and st.sent is None:
            raise LetterError("Nothing changed.")
        version = _add_version(letter, clean, actor)
        record_event(
            "board_letter.revised",
            actor=actor,
            request=request,
            target=letter,
            metadata={"letter_id": letter.pk, "version": version.number},
        )
        _alone(own, letter, actor=actor, action="revise", request=request)
    return version


# --- 2. Comment and agree -----------------------------------------------------------------


def comment(letter: BoardLetter, *, actor, text: str, request=None) -> BoardLetterEvent:
    policy.require(actor, "letters.view")
    text = _text(text, 2000)
    if not text:
        raise LetterError("Write your comment.")
    with transaction.atomic():
        lock(BoardLetter, letter.pk)
        st = state(letter)
        if st.end is not None:
            raise LetterError("This letter is done.")
        event = BoardLetterEvent.objects.create(
            letter=letter,
            version=st.version,
            kind=BoardLetterEventKind.COMMENT,
            actor=actor,
            text=text,
        )
        record_event(
            "board_letter.commented",
            actor=actor,
            request=request,
            target=letter,
            metadata={"letter_id": letter.pk, "version": st.version.number},
        )
    return event


OWN_LETTER = (
    "This letter is to you, your home or a vendor you have an interest in: another board member "
    "handles it."
)


def to_the_writer(version: BoardLetterVersion) -> bool:
    """Whether the letter seems to go to its own writer, their home or a vendor of theirs."""
    from operations import one_approver

    return one_approver.to_own(version, version.created_by)


def own_letter(version: BoardLetterVersion, user) -> bool:
    """For the page: whether the letter is to ``user``, their household or a vendor of
    theirs, so another board member takes its next steps (own matters, D65). False when
    setup mode or being the sole board member lets them finish it alone."""
    from operations import one_approver

    return not approval_rules.could_fall_back(AGREE_RULE, user) and one_approver.to_own(
        version, user
    )


def still_theirs(letter: BoardLetter, user) -> bool:
    """Whether ``user`` started the letter and nobody has agreed any of its wording yet:
    they may change it or put it aside, also when it is to themself."""
    return (
        letter.created_by_id == user.pk
        and not letter.events.filter(kind=BoardLetterEventKind.AGREED).exists()
    )


def _refuse_own(letter: BoardLetter, *, actor, action: str, request) -> str:
    """Nobody sends or puts aside a letter to themself with board powers (D65), but in
    setup mode or as the sole board member: that basis is returned, for ``_alone`` once
    the step is taken. Before the step's transaction, so the audit of a refusal stays."""
    from core import conflicts
    from operations import one_approver

    version = state(letter).version
    if not one_approver.to_own(version, actor):
        return ""
    if alone := approval_rules.fallback(AGREE_RULE, actor, request):
        return alone
    conflicts.audit_refusal(actor, letter, area=ABOUT, action=action, request=request)
    raise LetterError(
        approval_rules.refusal(AGREE_RULE, OWN_LETTER, starter=False, request=request)
    )


def _alone(basis: str, letter: BoardLetter, *, actor, action: str, request) -> None:
    """Record, with the step, that somebody took it on a letter to themself."""
    if basis:
        approval_rules.record_alone(
            AGREE_RULE, actor, request, f"board_letter.{action}", letter, basis=basis
        )


def writer_could_agree(version: BoardLetterVersion, user) -> bool:
    """For the page: whether ``user`` wrote this wording and may agree it alone now (a fresh
    check, when needed, is asked on the click)."""
    from operations import one_approver

    if version.created_by_id != user.pk:
        return False
    if to_the_writer(version):
        return approval_rules.could_fall_back(AGREE_RULE, user)  # never the days waited
    return approval_rules.starter_could_finish(
        AGREE_RULE,
        user,
        started_at=version.created_at,
        within_limit=one_approver.letter(version, user),
    )


def agree(letter: BoardLetter, *, actor, version_number: int, request=None) -> BoardLetterEvent:
    """Agree to the current wording (exactly the version the page showed)."""
    from operations import one_approver

    policy.require(actor, "letters.agree")
    approval_rules.require_fresh(AGREE_RULE, request, error=LetterError)
    if own_letter(state(letter).version, actor):  # refused below: this record stays
        from core import conflicts

        conflicts.audit_refusal(actor, letter, area=ABOUT, action="agree", request=request)
    with transaction.atomic():
        lock(BoardLetter, letter.pk)
        st = state(letter)
        version = st.version
        if version.number != version_number:
            raise LetterError("The wording changed since you opened the letter: read it again.")
        if st.status != DRAFT:
            raise LetterError(
                "This wording is already agreed." if st.agreed else "This letter can't change now."
            )
        if st.sent is not None:
            raise LetterError(
                "This version's signing was canceled: change the wording to make a new "
                "version first."
            )
        alone = ""
        own = one_approver.to_own(version, actor)
        if own or version.created_by_id == actor.pk:
            # Own matters (D65): only setup mode or a sole board member, never the
            # days waited, so no start is passed for them.
            started = None if own else version.created_at
            within = one_approver.letter(version, actor)  # D-ONE-APPROVER
            if own:
                alone = approval_rules.fallback(AGREE_RULE, actor, request)
            else:
                alone = approval_rules.alone(
                    AGREE_RULE, actor, request, started_at=started, within_limit=within
                )
            if not alone:
                raise LetterError(
                    approval_rules.refusal(
                        AGREE_RULE,
                        OWN_LETTER if own else "Another board member agrees the wording you wrote.",
                        starter=not own,
                        request=request,
                        started_at=started,
                        within_limit=within,
                    )
                )
        if alone == approval_rules.BASIS_STANDING:
            one_approver.still_within(
                one_approver.ONE_LETTER, lambda: one_approver.letter(version, actor), LetterError
            )
        event = BoardLetterEvent.objects.create(
            letter=letter,
            version=version,
            kind=BoardLetterEventKind.AGREED,
            actor=actor,
            alone=alone[:12],
        )
        if alone:
            approval_rules.record_alone(
                AGREE_RULE, actor, request, "board_letter.agreed", letter, basis=alone
            )
        record_event(
            "board_letter.agreed",
            actor=actor,
            request=request,
            target=letter,
            metadata={"letter_id": letter.pk, "version": version.number, "alone": alone},
        )
    return event


# --- 3. The PDF and sending for signing ---------------------------------------------------


def _signer_line(signer) -> str:
    from core import capacity

    found = capacity.board_member(signer.person)
    return found.line if found is not None else "Board of Directors"


def render(version: BoardLetterVersion, signers: list, *, on: datetime.date):
    """The letter as PDF bytes and where each signer's signature goes:
    ``(bytes, [Spot ...])``, a spot per signer in order (key = position)."""
    from community.models import CommunityProfile

    profile = CommunityProfile.get()
    # D-ONE-SHEET: laid out so a print-and-mail service puts both addresses on
    # the letter itself, with room under each signature for when it was signed.
    with pdf.layout(pdf.STAMPED):
        p = _paragraphs(version, signers, on, profile)
        with pdf.tightened(pdf.tidy_step(p)):
            data, spots = pdf.render_with_spots(p, title=pdf.plain(version.subject))
    if version.attachment_id:
        # Part of what is signed, mailed and emailed (D-MAIL-ATTACH).
        from documents import mail_attachments

        try:
            data = mail_attachments.behind(data, version.attachment)
        except mail_attachments.AttachmentError as exc:
            raise LetterError(str(exc)) from exc
    return data, spots


def _paragraphs(version: BoardLetterVersion, signers: list, on: datetime.date, profile) -> list:
    p = pdf.letter_opening(
        recipient=recipient_lines(version),
        date=on,
        subject=pdf.plain(version.subject),
        salutation=pdf.plain(version.salutation),
        before_subject=[CERTIFIED_LINE] if version.certified_note else (),
        name=profile.legal_name or None,
        later=f"{pdf.plain(version.recipient_name)} | {pdf.long_date(on)}",
    )
    p += pdf.paragraphs(pdf.plain(version.body))
    p += [("keep", ""), ("normal", pdf.plain(version.closing)), ("gap", ""), ("gap", "")]
    if signers:
        # Across the page, as many to a row as fit, in signer order (owner
        # 2026-12-21); each block stays whole on one page.
        cells = [
            pdf.SignatureCell(
                box=pdf.SignatureBox(key=n, width=150, height=24),
                name=pdf.plain(s.person.display_name),
                line=pdf.plain(_signer_line(s)),
                stamp=True,
            )
            for n, s in enumerate(signers, start=1)
        ]
        p += [("signatures", cells)]
    else:  # a preview before anyone is named
        box = pdf.SignatureBox(key=1, width=150, height=24)
        p += [("signature", box), ("normal", "Board of Directors")]
    if version.attachment_id:
        from documents import mail_attachments

        p += [("gap", ""), ("normal", pdf.plain(mail_attachments.line(version.attachment)))]
    return p


def resolve_signers(version: BoardLetterVersion):
    from documents import esign

    try:
        return esign.resolve(esign.parse_lines(version.signers))
    except esign.EsignError as exc:
        raise LetterError(str(exc)) from exc


def preview_pdf(letter: BoardLetter, user) -> bytes:
    """The current wording as it will print, dated today (signature lines
    empty)."""
    policy.require(user, "letters.view")
    version = state(letter).version
    if version.uploaded_id:
        return _file_bytes(version.uploaded)
    signers, _warnings = resolve_signers(version)
    data, _spots = render(version, signers, on=timezone.localdate())
    return data


def pages(letter: BoardLetter, st: LetterState, signers: list) -> int:
    """How many pages the letter prints on (0: not known, or not asked for)."""
    if st.status in (SIGNED, FILED):
        return st.final.pages
    if st.status != AGREED or not signers:
        return 0
    from documents import esign_pdf

    try:
        if st.version.uploaded_id:
            return esign_pdf.page_count(_file_bytes(st.version.uploaded))
        data, _spots = render(st.version, signers, on=timezone.localdate())
    except (LetterError, OSError):  # a file can't be read: the page still opens, to replace it
        return 0
    return esign_pdf.page_count(data)


def send_for_signing(
    letter: BoardLetter,
    *,
    actor,
    order: str = "any",
    due_on: datetime.date | None = None,
    message: str = "",
    send_anyway: bool = False,
    spot_preset: str = "",
    request=None,
):
    """The envelope; or, for an uploaded letter whose signatures are placed by clicking
    on its pages (``esign_place.PLACE``), the draft that goes on to them: the letter is out
    for signing once that is sent (``placed``). ``spot_preset``: for an uploaded one only."""
    from documents import esign, esign_place, services
    from documents.models import Category, Visibility

    policy.require(actor, "letters.write")
    policy.require(actor, "esign.send")
    if due_on is not None and due_on < timezone.localdate():
        # Checked before the letter's PDF is stored (esign.send checks it too).
        raise LetterError("The due date is in the past.")
    own = _refuse_own(letter, actor=actor, action="send", request=request)
    # The letter's PDF goes again when it isn't sent (#428).
    with removed_on_failure() as written, transaction.atomic():
        transaction.on_commit(written.clear)
        lock(BoardLetter, letter.pk)
        st = state(letter)
        if st.status != AGREED:
            raise LetterError(
                "Only agreed wording is sent for signing."
                if st.status == DRAFT
                else "This letter was already sent for signing."
            )
        version = st.version
        doubt = address_doubt(version)
        if doubt is not None and doubt.left_home:
            raise LetterError(f"Not sent for signing. {doubt.words}")
        signers, warnings = resolve_signers(version)
        if not signers:
            raise LetterError("Nobody would sign: " + (" ".join(warnings) or "add a signer."))
        if warnings and not send_anyway:
            raise LetterError("Check the signers first: " + " ".join(warnings))
        if version.uploaded_id:
            to_sign = {
                "title": f"Letter {letter.ref}: {version.subject}"[:200],
                "kind": "general",
                "document": version.uploaded.document,
                "order": order,
                "due_on": due_on,
                "message": message,
                "request": request,
            }
            try:
                if spot_preset == esign_place.PLACE:
                    _refuse_newer_file(version)
                    return esign_place.start(
                        actor=actor, lines=version.signers, letter_version=version, **to_sign
                    )
                envelope = esign.send(
                    actor=actor,
                    signers=signers,
                    send_anyway=True,  # the warnings were shown and confirmed above
                    spot_preset=spot_preset,
                    expected_version=version.uploaded_id,
                    **to_sign,
                )
            except esign.EsignError as exc:
                raise LetterError(str(exc)) from exc
            _out_for_signing(letter, version, envelope, actor=actor, request=request)
            _alone(own, letter, actor=actor, action="send", request=request)
            return envelope
        today = timezone.localdate()
        data, spots = render(version, signers, on=today)
        by_key = {s.key: s for s in spots}
        placed = []
        for n in range(1, len(signers) + 1):
            s = by_key.get(n)
            placed.append(None if s is None else (s.page, s.x, s.y, s.w, s.h))
        upload = SimpleUploadedFile(
            f"letter-{letter.ref}.pdf", data, content_type="application/pdf"
        )
        try:
            document = services.create_document(
                title=f"Letter {letter.ref}: {version.subject}"[:200],
                category=Category.OTHER,
                visibility=Visibility.BOARD,
                file=upload,
                dated_on=today,
                description=f"Board letter {letter.ref}, version {version.number}.",
                actor=actor,
                request=request,
            )
            written.append(document.current_version.file)
            if not services.downloadable(document.current_version):
                raise LetterError(
                    "The malware scanner did not answer, so the letter was not sent for signing. "
                    "Try again in a few minutes."
                )
            envelope = esign.send(
                actor=actor,
                title=f"Letter {letter.ref}: {version.subject}"[:200],
                kind="general",
                signers=signers,
                document=document,
                order=order,
                due_on=due_on,
                message=message,
                send_anyway=True,  # the warnings were shown and confirmed above
                spots=placed,
                request=request,
            )
        except (services.DocumentError, esign.EsignError) as exc:
            raise LetterError(str(exc)) from exc
        _out_for_signing(letter, version, envelope, actor=actor, request=request)
        _alone(own, letter, actor=actor, action="send", request=request)
    return envelope


def _refuse_newer_file(version: BoardLetterVersion) -> None:
    if version.uploaded.document.current_version.pk != version.uploaded_id:
        raise LetterError(
            "The library has a newer version of this letter's PDF than the one the board agreed: "
            "upload the changed PDF here, so the board agrees it."
        )


def _out_for_signing(letter, version, envelope, *, actor, request) -> BoardLetterEvent:
    event = BoardLetterEvent.objects.create(
        letter=letter,
        version=version,
        kind=BoardLetterEventKind.SENT,
        actor=actor,
        envelope=envelope,
    )
    record_event(
        "board_letter.sent_for_signing",
        actor=actor,
        request=request,
        target=letter,
        metadata={
            "letter_id": letter.pk,
            "version": version.number,
            "envelope_id": envelope.pk,
            "signers": SignerSlot.objects.unscoped("board letter: how many sign")
            .filter(envelope=envelope)
            .count(),
        },
    )
    return event


def before_placed(draft, *, actor, request=None) -> str:
    """Before the places clicked for an uploaded letter are sent (``esign_place.send``):
    nobody sends their own matter. Outside its transaction, so a refusal's record stays."""
    from documents import esign

    if draft.letter_version is None:
        return ""
    try:
        return _refuse_own(draft.letter_version.letter, actor=actor, action="send", request=request)
    except LetterError as exc:
        raise esign.EsignError(str(exc)) from exc


def placed(version: BoardLetterVersion, envelope, *, own: str, actor, request=None) -> None:
    """The signature places of an uploaded letter were clicked and sent
    (``esign_place.send``, in its transaction): it is out for signing now. Refused when the
    letter changed since."""
    letter = version.letter
    lock(BoardLetter, letter.pk)
    st = state(letter)
    if st.status != AGREED or st.version.pk != version.pk:
        raise LetterError(
            f"Letter {letter.ref} changed, or was sent for signing, since you opened this page: "
            "go back to the letter."
        )
    doubt = address_doubt(version)
    if doubt is not None and doubt.left_home:
        raise LetterError(f"Not sent for signing. {doubt.words}")
    _out_for_signing(letter, version, envelope, actor=actor, request=request)
    _alone(own, letter, actor=actor, action="send", request=request)


# --- A PDF signed under Signatures (D-ONE-PATH) -------------------------------------------


def of_signing(envelope: SignatureEnvelope) -> BoardLetter | None:
    """The board letter a signing belongs to: the newest one that was not put aside."""
    sent = BoardLetterEvent.objects.filter(
        kind=BoardLetterEventKind.SENT, envelope=envelope
    ).select_related("letter")
    aside = BoardLetterEvent.objects.filter(
        kind=BoardLetterEventKind.SET_ASIDE, letter=OuterRef("letter")
    )
    found = sent.exclude(Exists(aside)).order_by("-pk").first()
    return found.letter if found is not None else None


def may_become_letter(envelope: SignatureEnvelope, user) -> bool:
    """Whether the signing's page offers "Send this as a letter"."""
    from documents.letter_sheet import written_here
    from documents.public_verify import _executive

    return (
        policy.can(user, "letters.write")
        and SignedDocument.objects.filter(envelope=envelope).exists()
        and of_signing(envelope) is None
        and not written_here(envelope)
        and not _executive(envelope)
    )


def from_signing(envelope: SignatureEnvelope, *, actor, request=None, **fields) -> BoardLetter:
    """A letter out of a PDF everybody has signed under Signatures: ready to send, and
    nobody signs again. Its signers signed this very file, so there is no wording left to
    agree, unless the board asks for two members and only one was ever involved. It takes
    no attachment: nobody signed or agreed one."""
    policy.require(actor, "letters.write")
    if not may_become_letter(envelope, actor):
        raise LetterError("This signing can't be sent as a letter.")
    alone = _signed_by_one(envelope, actor=actor, request=request)
    clean = _version_fields(
        **fields,
        salutation="",
        body="",
        closing="",
        certified_note=False,
        signers=[],
        uploaded=envelope.version,
        signed=True,
    )
    clean = _with_upload(clean, None, envelope.version, actor=actor, request=request, written=[])
    with transaction.atomic():
        lock(SignatureEnvelope, envelope.pk)
        if not may_become_letter(envelope, actor):
            raise LetterError("This signing is a letter already: open it from Board letters.")
        lock(BoardLetter, 0)
        letter = BoardLetter.objects.create(ref=_new_ref(), created_by=actor)
        version = _add_version(letter, clean, actor)
        BoardLetterEvent.objects.create(
            letter=letter,
            version=version,
            kind=BoardLetterEventKind.SENT,
            actor=actor,
            envelope=envelope,
        )
        record_event(
            "board_letter.from_signing",
            actor=actor,
            request=request,
            target=letter,
            metadata={"letter_id": letter.pk, "envelope_id": envelope.pk},
        )
        if alone:
            approval_rules.record_alone(
                AGREE_RULE, actor, request, "board_letter.from_signing", letter, basis=alone
            )
    return letter


def _signed_by_one(envelope: SignatureEnvelope, *, actor, request) -> str:
    """ "" when another board member signed or sent the document too; else the basis on
    which one board member may do this alone (``AGREE_RULE``), or a refusal."""
    with system_access("board letter: who signed the document"):
        slots = SignerSlot.objects.filter(envelope=envelope, replaced_by__isnull=True)
        people = [envelope.created_by, *(s.user for s in slots.select_related("user"))]
    if any(p.pk != actor.pk and policy.can(p, "letters.agree") for p in people):
        return ""  # a committee member's signature is not the board's
    alone = approval_rules.alone(AGREE_RULE, actor, request, started_at=envelope.created_at)
    if not alone:
        raise LetterError(
            approval_rules.refusal(
                AGREE_RULE,
                "Only you signed this document. Another board member sends it on as a letter.",
                request=request,
                started_at=envelope.created_at,
            )
        )
    return alone


def file_only(letter: BoardLetter, *, actor, request=None) -> BoardLetterEvent:
    """Signed and kept: the signed copy is in the library already, and nothing is sent."""
    policy.require(actor, "letters.write")
    own = _refuse_own(letter, actor=actor, action="file", request=request)
    with transaction.atomic():
        lock(BoardLetter, letter.pk)
        st = state(letter)
        if st.status != SIGNED:
            raise LetterError(
                "This letter is already filed or sent."
                if st.end is not None
                else "Only a signed letter is filed."
            )
        if st.to_check:
            raise LetterError(
                "An earlier send through PostGrid is not settled, so the letter may still be "
                "mailed: do what the letter's page says about it first."
            )
        event = _close(
            letter,
            actor=actor,
            kind=BoardLetterEventKind.FILED,
            request=request,
            metadata={"mail_class": "", "live": False},
            version=st.version,
        )
        _alone(own, letter, actor=actor, action="file", request=request)
    return event


# --- 4. Mail ------------------------------------------------------------------------------


def signed_bytes(st: LetterState) -> bytes:
    if st.signed is None:
        raise LetterError("The letter is not signed yet.")
    return _file_bytes(st.final.version)


def whole_letter(st: LetterState) -> bytes:
    """The signed copy as it is mailed or emailed by hand: with an uploaded letter's
    attachment behind it (one written here has it in the signed copy)."""
    from documents import mail_attachments

    data = signed_bytes(st)
    if not st.version.uploaded_id or not st.version.attachment_id:
        return data
    try:
        return mail_attachments.behind(data, st.version.attachment)
    except mail_attachments.AttachmentError as exc:
        raise LetterError(str(exc)) from exc


def address_found(st: LetterState):
    """What an uploaded letter's own page says about who it is to
    (``letter_address.Found``); None for one written here, which prints the recipient."""
    from documents import letter_address

    if not st.version.uploaded_id:
        return None
    to = to_address(st.version)
    if to is None:
        return letter_address.Found(letter_address.UNREAD)
    data = signed_bytes(st) if st.signed is not None else _file_bytes(st.version.uploaded)
    return letter_address.read(data, to)


def _refuse_unseen(st: LetterState, *, compared: bool) -> bool:
    """An uploaded letter goes only when its page names the recipient, or a person says
    they compared it (``compared``). Returns whether it is their word that counts."""
    from documents import letter_address

    found = address_found(st)
    if found is None or found.kind == letter_address.SAME:
        return False
    to = ", ".join(recipient_lines(st.version))
    if found.kind == letter_address.OTHER:
        raise LetterError(
            f"Not sent. The letter is addressed to {found.printed}, but it would go to {to}. Put "
            "it aside and start again with the right recipient."
        )
    if not compared:
        raise LetterError(
            f"Not sent. The portal can't read on the letter that it is to {to}. Open the signed "
            'copy, compare, then check "The letter is to this name and address" and send it again.'
        )
    return True


def mail_copy(st: LetterState):
    """What PostGrid is sent (``letter_address.MailCopy``): made from the signed copy each
    time, with a separate attachment behind it."""
    from documents import letter_address, letter_sheet

    data = whole_letter(st)
    if not st.version.uploaded_id:
        # D-ONE-SHEET: on a letter laid out for it, PostGrid prints the addresses on
        # the first page; an earlier one still needs PostGrid's own address page.
        return letter_address.MailCopy(data, address_page=not letter_sheet.laid_out(st.envelope))
    to = to_address(st.version)
    if to is None:
        return letter_address.MailCopy(data, address_page=True)
    return letter_address.mail_copy(data, to)


def mailed_copy_pdf(letter: BoardLetter, user) -> bytes:
    """The very pages PostGrid is sent, to look at before they go: the place for the
    addresses is empty when PostGrid prints them there."""
    from core import pdf_pages

    policy.require(user, "letters.view")
    copy = mail_copy(state(letter))
    if copy.address_page:
        return copy.pdf
    try:
        return pdf_pages.clear_address_zone(copy.pdf)
    except ValueError as exc:
        raise LetterError(
            "The mailed copy can't be made: print the signed copy and mail it by hand."
        ) from exc


def _close(letter, *, actor, kind, request, metadata: dict, **fields) -> BoardLetterEvent:
    """Record how the letter ended (or, for a PostGrid test-mode send, the
    try, which is not an end: test mode mails nothing)."""
    if BoardLetterEvent.objects.filter(END_Q, letter=letter).exists():
        raise LetterError("This letter is already marked as mailed or put aside.")
    if kind in (*SOFT_ENDS, BoardLetterEventKind.SET_ASIDE) and (
        BoardLetterEvent.objects.filter(kind__in=EMAIL_KINDS, letter=letter).exists()
    ):
        raise LetterError("This letter was already sent by email.")
    event = BoardLetterEvent.objects.create(letter=letter, kind=kind, actor=actor, **fields)
    record_event(
        "board_letter.closed",
        actor=actor,
        request=request,
        target=letter,
        metadata={"letter_id": letter.pk, "how": kind, **metadata},
    )
    return event


def mailed_by_hand(
    letter: BoardLetter,
    *,
    actor,
    mailed_on: datetime.date | None,
    mail_class: str,
    request=None,
) -> BoardLetterEvent:
    policy.require(actor, "mail.print")
    if mail_class not in dict(MAIL_CLASSES):
        raise LetterError("Say how it was mailed.")
    mailed_on = mailed_on or timezone.localdate()
    if mailed_on > timezone.localdate():
        raise LetterError("The mailing date is in the future.")
    own = _refuse_own(letter, actor=actor, action="mailed_hand", request=request)
    with transaction.atomic():
        lock(BoardLetter, letter.pk)
        st = state(letter)
        if st.status not in MAILABLE:
            raise LetterError("Only a signed letter is mailed.")
        if mailed_on < timezone.localtime(st.signed.created_at).date():
            raise LetterError("The mailing date is before the letter was signed.")
        event = _close(
            letter,
            actor=actor,
            kind=BoardLetterEventKind.MAILED_HAND,
            request=request,
            metadata={"mail_class": mail_class, "live": True},
            version=st.version,
            mailed_on=mailed_on,
            mail_class=mail_class,
            live=True,
        )
        _alone(own, letter, actor=actor, action="mailed_hand", request=request)
    return event


def set_aside(letter: BoardLetter, *, actor, reason: str, request=None) -> BoardLetterEvent:
    policy.require(actor, "letters.write")
    reason = _text(reason, 500)
    if not reason:
        raise LetterError("Say why the letter is not being sent.")
    own = ""
    theirs = still_theirs(letter, actor)
    if not theirs:
        own = _refuse_own(letter, actor=actor, action="set_aside", request=request)
    with transaction.atomic():
        lock(BoardLetter, letter.pk)
        st = state(letter)
        if theirs and not still_theirs(letter, actor):
            raise LetterError("The wording was agreed meanwhile: open the letter again.")
        if st.status == SIGNING:
            raise LetterError("Cancel its signing on the signing's page first.")
        # A piece PostGrid may still mail is settled first (SIR-524); what it
        # did confirm is kept, so the refusal is raised after the commit.
        problem = None
        if st.status in (SIGNED, FILED) and st.to_check:
            problem = _settle_uncanceled(letter, st, actor=actor, request=request)
            if problem is not None and st.unanswered is not None:
                problem = LetterError(f"Not put aside. {_unanswered_words(letter, st)}")
            elif problem is not None:
                problem = LetterError(
                    "Not put aside. PostGrid has not confirmed canceling every piece, so one may "
                    "still be mailed. Cancel it on PostGrid's dashboard, then put the letter "
                    "aside again; if it was mailed, mark the letter as mailed instead."
                )
        if problem is None:
            event = _close(
                letter,
                actor=actor,
                kind=BoardLetterEventKind.SET_ASIDE,
                request=request,
                metadata={"mail_class": "", "live": False},
                version=st.version,
                text=reason,
            )
            _alone(own, letter, actor=actor, action="set_aside", request=request)
            return event
    raise problem


# --- Email (D-LETTER-WAYS) ----------------------------------------------------------------


def _emailable(st: LetterState) -> None:
    """Refuse a letter that can't be emailed, or marked as emailed, now."""
    if st.status == EMAILED:
        raise LetterError("This letter was already sent by email.")
    if st.status not in (SIGNED, FILED):
        raise LetterError("Only a signed letter is sent.")
    if st.version.by_mail_only:
        raise LetterError("This letter has to go by mail.")
    if st.to_check:
        raise LetterError(
            "An earlier send through PostGrid is not settled, so the letter may still be mailed: "
            "do what the letter's page says about it first."
        )


def owner_email_held(way) -> bool:
    """Whether the pre-launch message hold (D173) keeps the portal's email from this owner."""
    from comms import mailhold

    return mailhold.active() and not all(mailhold.address_allowed(a) for a in way.emails)


def email_to_owner(
    letter: BoardLetter, *, actor, address_compared: bool = False, request=None
) -> tuple[BoardLetterEvent, int]:
    """The signed PDF by email to the owner the letter is to, who chose email
    (``owner_way``): at their email and the extra ones they asked notices to go
    to. Returns the event and how many addresses it could not be sent to; when
    none took it, nothing is recorded and the letter still waits to be sent."""
    policy.require(actor, "mail.print")
    own = _refuse_own(letter, actor=actor, action="email", request=request)
    problem: LetterError | None = None
    with transaction.atomic():
        # One send at a time per letter: a double press never emails it twice.
        lock(BoardLetter, letter.pk)
        st = state(letter)
        _emailable(st)
        if not st.version.owner_person_id:
            raise LetterError("Only a letter to an owner goes the way they chose.")
        way = owner_way(st.version)
        if way is None:
            raise LetterError(f"{st.version.recipient_name} no longer owns the home: mail it.")
        if not way.emails:
            raise LetterError(f"{way.why} Send the letter by mail.")
        if owner_email_held(way):
            raise LetterError(
                "The pre-launch message hold is on, so the portal emails nothing to owners yet. "
                "Mail the letter, or email it yourself and mark it as sent."
            )
        _refuse_unseen(st, compared=address_compared)
        failed = _email(letter, st, way.emails)
        if failed == len(way.emails):
            # The refusals the email service gave are kept: raised after the commit.
            problem = LetterError(
                "The email could not be sent and nothing was recorded: try again in a few "
                "minutes, or mail the letter."
            )
        else:
            event = _close(
                letter,
                actor=actor,
                kind=BoardLetterEventKind.EMAILED,
                request=request,
                metadata={"mail_class": "", "live": True},
                version=st.version,
                mailed_on=timezone.localdate(),
                live=True,
            )
            _alone(own, letter, actor=actor, action="email", request=request)
    if problem is not None:
        raise problem
    return event, failed


def _email(letter, st: LetterState, addresses: list[str]) -> int:
    """One message per address; how many could not be sent."""
    from django.conf import settings
    from django.core.mail import EmailMessage, get_connection
    from django.urls import reverse

    from core.email import KIND_HEADER, NOTICE, mail_about
    from core.site_name import short_name

    files = [(f"letter-{letter.ref}.pdf", signed_bytes(st), "application/pdf")]
    if st.version.uploaded_id and st.version.attachment_id:  # not part of what was signed
        from documents import mail_attachments

        try:
            files.append(mail_attachments.email_file(st.version.attachment))
        except mail_attachments.AttachmentError as exc:
            raise LetterError(str(exc)) from exc
    # The subject line names the letter by its number only: what it is about may be private.
    subject = f"[{short_name()}] A letter from the board ({letter.ref})"
    body = "\n".join(
        [
            f"The board of {settings.SITE_NAME} has sent you a letter: {st.version.subject}.",
            "",
            "The signed letter is attached to this email as a PDF. It comes by email because "
            "that is the way you chose to hear from the association.",
            "",
            "You can check that it is genuine here, without signing in:",
            settings.PORTAL_BASE_URL + reverse("public_verify"),
            "",
            f"-- \n{settings.SITE_NAME}",
        ]
    )
    try:
        connection = get_connection(fail_silently=False)
    except Exception:
        logger.warning("board_letter.email_failed", extra={"failed": len(addresses)})
        return len(addresses)
    failed = 0
    for address in addresses:
        message = EmailMessage(
            subject, body, None, [address], connection=connection, headers={KIND_HEADER: NOTICE}
        )
        for found in files:
            message.attach(*found)
        try:
            with mail_about(ABOUT, letter.pk):
                taken = message.send()
        except Exception:
            taken = 0
        failed += not taken
    if failed:
        logger.warning("board_letter.email_failed", extra={"failed": failed})
    return failed


def emailed_by_hand(
    letter: BoardLetter, *, actor, sent_on: datetime.date | None, request=None
) -> BoardLetterEvent:
    """A person emailed the signed copy from their own email program."""
    policy.require(actor, "mail.print")
    sent_on = sent_on or timezone.localdate()
    if sent_on > timezone.localdate():
        raise LetterError("The date it was emailed is in the future.")
    own = _refuse_own(letter, actor=actor, action="emailed_hand", request=request)
    with transaction.atomic():
        lock(BoardLetter, letter.pk)
        st = state(letter)
        _emailable(st)
        if sent_on < timezone.localtime(st.signed.created_at).date():
            raise LetterError("The date it was emailed is before the letter was signed.")
        event = _close(
            letter,
            actor=actor,
            kind=BoardLetterEventKind.EMAILED_HAND,
            request=request,
            metadata={"mail_class": "", "live": True},
            version=st.version,
            mailed_on=sent_on,
            live=True,
        )
        _alone(own, letter, actor=actor, action="emailed_hand", request=request)
    return event


def email_problem(st: LetterState) -> bool:
    """Whether the portal's own email of the letter is known to have reached nobody: by
    the email service's reports, or by what came back to the bounce mailbox."""
    from comms import bounces, sends

    if st.emailed is None or st.emailed.kind != BoardLetterEventKind.EMAILED:
        return False
    rows = sends.for_about(f"{ABOUT}:{st.letter.pk}")
    back = bounces.came_back(f"{ABOUT}:{st.letter.pk}")
    return bool(rows) and all(s.state == sends.FAILED or s.at in back for s in rows)


def service_status(request=None) -> tuple[bool, str]:
    """Whether the signed letter can go through the print-and-mail service
    now, and why not (PostGrid only)."""
    from comms import print_mail

    ready, why = print_mail.service_ready(enclosure=True, request=request)
    if not ready:
        return False, why
    if print_mail.provider() != print_mail.POSTGRID:
        return False, (
            f"board letters go through PostGrid; the chosen service is "
            f"{print_mail.provider_name()}: print it and mail it by hand"
        )
    return True, ""


def _copies(mail_class: str) -> list[tuple[str, str]]:
    """(copy, PostGrid's mailing class) of each piece."""
    from comms import postgrid
    from comms.models import ProviderPiece

    regular = (ProviderPiece.REGULAR, postgrid.FIRST_CLASS)
    if mail_class == FIRST_CLASS:
        return [regular]
    receipt = mail_class == CERTIFIED_RECEIPT
    return [
        (ProviderPiece.CERTIFIED, postgrid.CERTIFIED_RECEIPT if receipt else postgrid.CERTIFIED),
        regular,
    ]


def estimate(st: LetterState, mail_class: str, copy=None) -> int:
    """What mailing the signed copy costs, in cents: the send page shows it and the
    send authorizes it (D-SEND-AUTHORIZES). ``copy``: ``mail_copy``, when it was made."""
    from comms import mail_prices

    counts = _price_counts(st, mail_class, copy or mail_copy(st))
    return mail_prices.to_cents(mail_prices.cost(counts, mail_prices.current()))


def _price_counts(st: LetterState, mail_class: str, copy=None) -> dict[str, int]:
    """How many of each price the letter holds."""
    from comms import mail_prices

    copy = copy or mail_copy(st)
    pages = st.final.pages
    if st.version.uploaded_id and st.version.attachment_id:
        pages += st.version.attachment.pages
    return mail_prices.add(
        mail_prices.parts(
            pages,
            piece,
            receipt=mail_class == CERTIFIED_RECEIPT,
            address_page=copy.address_page,
        )
        for piece, _class in _copies(mail_class)
    )


def mail_by_service(
    letter: BoardLetter,
    *,
    actor,
    mail_class: str,
    category=None,
    address_seen: str = "",
    address_compared: bool = False,
    request=None,
) -> BoardLetterEvent:
    """The signed copy through PostGrid: one First-Class piece, or a
    Certified piece and a First-Class copy (as Paper mail sends certified
    letters). Live: the service's invoice for the estimate is entered, on
    the expense line chosen. Test mode mails nothing and says so."""
    from comms import mailhold, postgrid, print_mail

    policy.require(actor, "mail.print")
    if mail_class not in dict(MAIL_CLASSES):
        raise LetterError("Choose how to mail it.")
    own = _refuse_own(letter, actor=actor, action="mail_service", request=request)
    if mail_class == FIRST_CLASS and state(letter).version.certified_note:
        raise LetterError(f'The letter says "{CERTIFIED_LINE}": choose a certified mailing.')
    ready, why = service_status(request)
    if not ready:
        raise LetterError(f"The print-and-mail service can't take it now: {why}.")
    cfg = postgrid.config()
    live = cfg.live
    if live and category is None:
        raise LetterError("Choose the expense line for the service's invoice.")
    if problem := print_mail.return_problem():
        raise LetterError(str(problem))
    sender = print_mail.sender_address()
    st = state(letter)
    if st.status not in MAILABLE:
        raise LetterError("Only a signed letter is mailed.")
    _refuse_wrong_address(st.version, address_seen=address_seen)
    if hashlib.sha256(canonical(st.version).encode()).hexdigest() != st.version.sha256:
        raise LetterError("The letter's record does not match its fingerprint: nothing was sent.")
    to = to_address(st.version)
    if to is None:
        raise LetterError(
            "The recipient's address does not read as a US address (street, then \"City, ST "
            '12345"): change the letter (a new version) or print it and mail it by hand.'
        )
    mailhold.refuse_paper(  # D173: the pre-launch message hold, once the letter can go
        live=live, service="postgrid", error=lambda: LetterError(mailhold.PAPER_REFUSED)
    )
    by_word = _refuse_unseen(st, compared=address_compared)
    from documents import esign_pdf

    file = st.final.version  # read once: ``final`` looks for a newer copy each time
    sheet = mail_copy(st)
    pages = esign_pdf.page_count(sheet.pdf, limit=None)
    double_sided = pages > 1 and print_mail.double_sided_default()
    copies = _copies(mail_class)
    # One send at a time per letter: a double press never mails it twice. What
    # a failure leaves at PostGrid is recorded under the same lock and kept, so
    # the refusal is raised only after the commit. A live send is recorded
    # before PostGrid is asked, so one whose answer never comes is remembered
    # even when the portal stops in between.
    problem: LetterError | None = None
    cause: Exception | None = None
    started = None
    with transaction.atomic():
        lock(BoardLetter, letter.pk)
        now = state(letter)
        if now.status not in MAILABLE:
            raise LetterError("This letter was marked meanwhile.")
        if now.final.version != file:  # its copy was filed after the file was read
            raise LetterError("The signed letter's file changed just now. Send it again.")
        _refuse_wrong_address(st.version, address_seen=address_seen)  # as it is now
        problem = _settle_uncanceled(letter, now, actor=actor, request=request)
        if problem is None and live:
            started = _note(letter, st, BoardLetterEventKind.SENDING, actor, mail_class)
    if problem is None:
        with transaction.atomic():
            lock(BoardLetter, letter.pk)
            now = state(letter)
            if now.status not in MAILABLE or now.unanswered != started:
                raise LetterError("This letter was marked meanwhile.")
            orders: list[postgrid.Order] = []
            asking = False  # PostGrid was asked, and nothing here has its answer
            try:
                for copy, mailing_class in copies:
                    asking = True
                    order = print_mail._create_with_retry(
                        to=to,
                        sender=sender,
                        pdf_bytes=sheet.pdf,
                        mailing_class=mailing_class,
                        double_sided=double_sided,
                        address_page=sheet.address_page,
                        to_seen=by_word or bool(st.version.uploaded_id),  # read above
                        idempotency_key=uuid.uuid4().hex,
                        description=f"Board letter {letter.ref} ({copy})",
                        metadata={"board_letter": str(letter.pk), "copy": copy},
                    )
                    asking = False
                    orders.append(order)  # before the check: it is canceled too
                    if order.live != live:
                        other = postgrid.PostGridError("mode")
                        other.maybe_taken = False  # its number is known
                        raise other
                    if order.wrong_to or order.unread_to:  # D-RIGHT-HOME: PostGrid's record
                        if order.wrong_to:
                            record_event(
                                "board_letter.wrong_recipient",
                                actor=actor,
                                request=request,
                                target=letter,
                                metadata={"letter_id": letter.pk, "order_id": order.id},
                            )
                        other = postgrid.PostGridError(
                            "wrong_recipient" if order.wrong_to else "unread_recipient"
                        )
                        other.maybe_taken = False
                        raise other
                sent = _record_service_send(
                    letter,
                    st,
                    [order.id for order in orders],
                    actor=actor,
                    live=live,
                    mail_class=mail_class,
                    estimated=estimate(st, mail_class, sheet),
                    category=category,
                    request=request,
                )
                _alone(own, letter, actor=actor, action="mail_service", request=request)
                # The letter went: nothing below undoes it, and it never raises.
                _authorize(letter, sent, request)
                return sent
            except postgrid.PostGridError as exc:
                cause = exc
                lost = exc.maybe_taken  # the piece's number was not kept
                words = exc.words.split("; try again")[0] if lost and live else exc.words
                start = f"PostGrid: {words}."
                if lost and started is None and exc.code == "mode":
                    # The key is a test key, but PostGrid says the piece is live.
                    started = _note(letter, st, BoardLetterEventKind.SENDING, actor, mail_class)
            except Exception as exc:
                # Anything failing after PostGrid accepted the pieces rolls the
                # record back, so the accepted pieces are canceled too: a second
                # press must never mail the letter twice.
                logger.warning(
                    "board letter %s: recording the send failed", letter.pk, exc_info=True
                )
                cause = exc
                lost = asking
                start = "The letter could not be recorded."
            left = _cancel_pieces(letter, st, orders, live=live, actor=actor, request=request)
            lost = lost and started is not None
            start += _canceled_words(orders, left, ended=not lost)
            if lost:
                _note(letter, st, BoardLetterEventKind.LOST, actor, mail_class)
                start += f" {_unanswered_words(letter)}"
            elif started is not None:
                _note(letter, st, BoardLetterEventKind.NOT_SENT, actor, mail_class)
            problem = LetterError(start)
    raise problem from cause


def _note(letter, st, kind, actor, mail_class: str = "", orders=()) -> BoardLetterEvent:
    """A step of a live send, for the letter's own record."""
    return BoardLetterEvent.objects.create(
        letter=letter,
        version=st.version,
        kind=kind,
        actor=actor,
        mail_class=mail_class,
        provider_orders=" ".join(orders),
        live=True,
    )


def checked_dashboard(
    letter: BoardLetter, *, actor, seen: int | None, request=None
) -> BoardLetterEvent:
    """A board member looked at PostGrid's dashboard after a failed send: what
    may have been left there is canceled, or was never taken. The letter can
    then be sent again or put aside, also when PostGrid can no longer be asked
    (its key was changed). ``seen`` is the step the page showed
    (``LetterState.to_check``): a send made since then was not looked for.
    Refused while PostGrid itself answers that it still has one of the pieces,
    or does not answer at all."""
    from comms import postgrid

    policy.require(actor, "mail.print")
    own = _refuse_own(letter, actor=actor, action="checked", request=request)
    with transaction.atomic():
        lock(BoardLetter, letter.pk)
        st = state(letter)
        if st.status not in MAILABLE or not st.to_check:
            raise LetterError("There is nothing to check at PostGrid for this letter.")
        if st.sending_now:
            raise LetterError(_unanswered_words(letter, st))
        if seen != st.to_check:
            raise LetterError(
                "Another send of this letter ended since you opened the page: read it again and "
                "look at PostGrid's dashboard once more."
            )
        try:
            there = [order_id for order_id in st.uncanceled if postgrid.still_there(order_id)]
        except postgrid.PostGridError as exc:
            raise LetterError(
                "PostGrid could not be asked whether it still has the letter: try again in a few "
                "minutes."
            ) from exc
        if there:
            raise LetterError(
                f"PostGrid says it still has {', '.join(there)}: cancel it on its dashboard "
                "first. If it was mailed, mark the letter as mailed instead."
            )
        lost = st.unanswered is not None
        event = _note(letter, st, BoardLetterEventKind.CHECKED, actor, orders=st.uncanceled)
        record_event(
            "board_letter.dashboard_checked",
            actor=actor,
            request=request,
            target=letter,
            metadata={"letter_id": letter.pk, "count": len(st.uncanceled), "lost": lost},
        )
        _alone(own, letter, actor=actor, action="checked", request=request)
        return event


def _cancel_pieces(letter, st, orders, *, live, actor, request) -> tuple[list[str], int]:
    """Cancel the pieces PostGrid took. A live one it does not confirm
    canceling is remembered (append-only), and blocks another send until it
    is settled. With a live key every piece counts as live, whatever the answer
    said. Returns the live pieces left and how many test ones."""
    from comms import postgrid

    left = [order for order in orders if not postgrid.cancel_confirmed(order.id)]
    mailable = [order.id for order in left if order.live or live]  # a test piece mails nothing
    if mailable:
        BoardLetterEvent.objects.create(
            letter=letter,
            version=st.version,
            kind=BoardLetterEventKind.CANCEL_FAILED,
            actor=actor,
            provider_orders=" ".join(mailable),
            live=True,
        )
        record_event(
            "board_letter.cancel_failed",
            actor=actor,
            request=request,
            target=letter,
            metadata={"letter_id": letter.pk, "count": len(mailable)},
        )
    return mailable, len(left) - len(mailable)


def _canceled_words(orders, left: tuple[list[str], int], *, ended: bool = True) -> str:
    """What became of the pieces a failed send left; ``ended`` False when an
    answer is missing, so trying again is not the next step."""
    if not orders:
        return " Nothing was recorded." if ended else ""
    mailable, tests = left
    gone = len(orders) - len(mailable) - tests
    words = f" {gone} of {len(orders)} piece(s) PostGrid had already accepted were canceled."
    if mailable:
        return f"{words} {_uncanceled_words(mailable, resend=ended)}"
    if tests:
        words += f" {tests} test piece(s) stay on PostGrid's dashboard; "
        words += "test pieces are never mailed."
    return f"{words} Nothing was recorded: try again." if ended else words


def _uncanceled_words(orders: list[str], *, resend: bool = True) -> str:
    words = (
        f"PostGrid has not confirmed canceling {', '.join(orders)}, which may still be mailed. "
        "Cancel it on PostGrid's dashboard"
    )
    if not resend:  # a lost answer is looked for first; its own words follow
        return f"{words}."
    return f"{words}, then send again; if it was mailed, mark the letter as mailed instead."


def _unanswered_words(letter, st: LetterState | None = None) -> str:
    if st is not None and st.sending_now:
        return "The letter is being sent through PostGrid now: look again in a few minutes."
    return (
        "PostGrid's answer was lost, so it may have taken the letter: look for Board letter "
        f"{letter.ref} on PostGrid's dashboard and cancel it if it is there, then press "
        "\"I checked PostGrid's dashboard\" on the letter's page. If it was mailed, mark the "
        "letter as mailed instead."
    )


def _settle_uncanceled(letter, st, *, actor, request) -> LetterError | None:
    """Before another send: every piece an earlier failure left at PostGrid
    must be canceled there, and a lost answer looked for. None when nothing is
    left; else the refusal."""
    from comms import postgrid

    waiting = st.uncanceled
    done = [order_id for order_id in waiting if postgrid.cancel_confirmed(order_id)]
    if done:
        BoardLetterEvent.objects.create(
            letter=letter,
            version=st.version,
            kind=BoardLetterEventKind.CANCELED,
            actor=actor,
            provider_orders=" ".join(done),
            live=True,
        )
        record_event(
            "board_letter.cancel_settled",
            actor=actor,
            request=request,
            target=letter,
            metadata={"letter_id": letter.pk, "count": len(done)},
        )
    left = [order_id for order_id in waiting if order_id not in done]
    words = [_uncanceled_words(left, resend=st.unanswered is None)] if left else []
    if st.unanswered is not None:
        words.append(_unanswered_words(letter, st))
    return LetterError(f"Not sent. {' '.join(words)}") if words else None


def _record_service_send(
    letter, st, orders, *, actor, live, mail_class, estimated, category, request
) -> BoardLetterEvent:
    from comms import print_mail

    with transaction.atomic():  # a savepoint: a failure here leaves nothing behind
        invoice = None
        if live and estimated > 0 and print_mail.enters_invoice("postgrid"):
            from operations import services as ops

            invoice = ops.create_invoice(
                vendor=print_mail._vendor(actor=actor, request=request),
                number=f"PG-L{letter.pk}",
                invoice_date=timezone.localdate(),
                amount_cents=estimated,
                category=category,
                description=(
                    f"Print and mail: board letter {letter.ref}, {len(orders)} piece(s), "
                    "estimated from the price rules; check against PostGrid's monthly bill."
                ),
                actor=actor,
                request=request,
            )
        return _close(
            letter,
            actor=actor,
            kind=BoardLetterEventKind.MAILED_SERVICE,
            request=request,
            metadata={"mail_class": mail_class, "live": live},
            version=st.version,
            mailed_on=timezone.localdate() if live else None,
            mail_class=mail_class,
            provider_orders=" ".join(orders)[:200],
            live=live,
            estimated_cents=estimated,
            invoice=invoice,
        )


def priced(event: BoardLetterEvent) -> dict[str, int]:
    """How many of each price a mailed letter held (``comms.mail_prices``)."""
    st = state(event.letter)
    return _price_counts(st, event.mail_class) if st.signed is not None else {}


def _authorize(letter, sent: BoardLetterEvent, request) -> None:
    if sent.invoice_id is None:
        return
    from operations import authorize

    authorize.after_send(
        sent.invoice,
        actor=sent.actor,
        shown_cents=sent.estimated_cents,
        what=f"Board letter {letter.ref}",
        request=request,
    )


def live_service_events() -> list:
    """Board letters mailed live through PostGrid and entered as its invoice at
    their estimate, for PostGrid's bills (``comms.postgrid_trueup``). Test-mode
    sends mail nothing and are never here."""
    from core.scoping import system_access

    with system_access("postgrid true-up"):
        return list(
            BoardLetterEvent.objects.filter(
                kind=BoardLetterEventKind.MAILED_SERVICE, live=True, invoice__isnull=False
            ).select_related("invoice__category")
        )


# --- My items -----------------------------------------------------------------------------


def _to_look_at(user):
    """The open letters, those emailed lately (their email may come back), and mailed
    ones that came back."""
    from comms.bounces import NOTICE_DAYS
    from documents import letter_tracking

    since = timezone.now() - datetime.timedelta(days=NOTICE_DAYS)
    emailed = BoardLetterEvent.objects.filter(kind__in=EMAIL_KINDS, letter=OuterRef("letter"))
    ended = BoardLetterEvent.objects.filter(
        END_Q
        | Q(kind__in=EMAIL_KINDS, at__lt=since)
        | (Q(kind=BoardLetterEventKind.FILED) & ~Exists(emailed)),
        letter=OuterRef("pk"),
    )
    # A send PostGrid never settled is looked at however long ago the email went.
    asked = (
        BoardLetterEventKind.SENDING,
        BoardLetterEventKind.LOST,
        BoardLetterEventKind.CANCEL_FAILED,
    )
    unsettled = BoardLetterEvent.objects.filter(kind__in=asked, letter=OuterRef("pk"))
    over = BoardLetterEvent.objects.filter(END_Q, letter=OuterRef("pk"))
    return letters(user).filter(
        ~Exists(ended) | (Exists(unsettled) & ~Exists(over)) | letter_tracking.waiting_q()
    )


def my_items(user) -> list:
    """Board letters waiting for this board member: wording to agree (their
    own too when the approval rule asks for nobody else), and signed letters to send."""
    from core.my_items import Item
    from documents import letter_tracking

    if not may_view(user):
        return []
    out = []
    for letter in _to_look_at(user):
        if len(out) >= 100:
            break
        st = state(letter)
        if (
            st.status == DRAFT
            and st.sent is None
            and (
                st.version.created_by_id != user.pk
                or (  # their own to finish (D-ASK)
                    approval_rules.starter_may_approve(AGREE_RULE)
                    and writer_could_agree(st.version, user)
                )
            )
            and policy.can(user, "letters.agree")
            and not own_letter(st.version, user)
        ):
            out.append(
                Item(
                    area=AREA,
                    title=f"Agree the wording of letter {letter.ref}",
                    detail=st.version.subject,
                    url=_url(letter),
                )
            )
        elif st.status in MAILABLE and policy.can(user, "mail.print"):
            if st.status == SIGNED:
                title = f"Send the signed letter {letter.ref}"
            elif st.to_check:
                title = f"Check PostGrid for letter {letter.ref}"
            elif email_problem(st):
                title = f"Mail letter {letter.ref}: its email did not arrive"
            else:
                continue
            if own_letter(st.version, user):
                continue
            out.append(Item(area=AREA, title=title, detail=st.version.subject, url=_url(letter)))
        elif st.status == MAILED and policy.can(user, "mail.print"):
            track = letter_tracking.of_letter(st)
            if track is None or not track.waiting or own_letter(st.version, user):
                continue
            if not all(p.canceled for p in track.waiting):
                title = f"Letter {letter.ref} did not reach its recipient: check the address"
            else:
                title = f"PostGrid did not mail letter {letter.ref}"
            out.append(Item(area=AREA, title=title, detail=st.version.subject, url=_url(letter)))
    return out


def next_step(envelope: SignatureEnvelope, user) -> dict | None:
    """Where a letter's signing leads, for its signing pages: mail it once
    everyone has signed, or who is still to sign (owner 2026-12-23: "I had to
    navigate my own way back to the sending page"). None when the signing is
    not a board letter's, or this person may not see Board letters."""
    if not may_view(user):
        return None
    letter = of_signing(envelope)
    if letter is None:
        return None
    st = state(letter)
    if st.envelope is None or st.envelope.pk != envelope.pk:
        return None  # an earlier version's signing
    from documents import esign

    return {
        "letter": letter,
        "mail": st.status == SIGNED and policy.can(user, "mail.print"),
        "words": "a signer declined" if st.envelope_status == esign.DECLINED else st.words,
        "waiting": [
            s.slot.person.display_name
            for s in esign.state(envelope).slots
            if s.status != esign.SIGNED
        ]
        if st.status == SIGNING and st.envelope_status != esign.DECLINED
        else [],
    }


def _url(letter) -> str:
    from django.urls import reverse

    return reverse("board_letter", args=[letter.pk])
