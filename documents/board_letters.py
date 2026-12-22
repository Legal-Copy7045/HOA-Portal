"""Board letters (D-LETTERS, owner 2026-12-21): a letter from the board to
someone outside the owner list, written in the portal, its wording agreed by
the board, signed in the portal (D121 electronic signatures, with the signers'
signature pictures placed on the letter's signature lines, D-ESIGN-ART) and
mailed by the print-and-mail service or printed and mailed by hand.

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
   (letterhead, the address at the envelope window, the date, subject, body,
   closing and one signature line per signer) is filed in the library (board
   only) and sent as an envelope; each signer's line is that signer's
   signature place. The rest is D121: consent, typed name, certificate page,
   SHA-256, the signed copy filed.
4. **Mail** (``mail.print``) the signed copy: through the print-and-mail
   service (PostGrid; First-Class, or Certified with or without a return
   receipt plus First-Class; the pre-launch hold and a test system refuse a
   live letter, D173), or printed and marked "mailed by hand" with the date
   and how. Or put aside with a reason. Each is one closing event.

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
from django.utils import timezone

from audit.services import record_event
from core import approval_rules, pdf, policy
from core.locks import lock
from documents.board_letter_models import BOARD_LETTER_END
from documents.models import (
    BoardLetter,
    BoardLetterEvent,
    BoardLetterEventKind,
    BoardLetterVersion,
    SignatureEnvelope,
    SignedDocument,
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

# States, read from the events.
DRAFT, AGREED, SIGNING, SIGNED, MAILED, SET_ASIDE = (
    "draft",
    "agreed",
    "signing",
    "signed",
    "mailed",
    "set_aside",
)
STATE_WORDS = {
    DRAFT: "Draft: wording not agreed yet",
    AGREED: "Wording agreed: ready to send for signing",
    SIGNING: "Out for signing",
    SIGNED: "Signed: ready to mail",
    MAILED: "Mailed",
    SET_ASIDE: "Put aside",
}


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
        ]
    )


def address_lines(text: str) -> list[str]:
    return [" ".join(x.split()) for x in (text or "").splitlines() if x.strip()]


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
        return out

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
        out.status = SET_ASIDE if end.kind == BoardLetterEventKind.SET_ASIDE else MAILED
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
) -> dict:
    from documents import esign

    name = _clean(recipient_name, 120)
    lines = address_lines(recipient_address)
    subject = _clean(subject, 200)
    if not name:
        raise LetterError("Who is the letter to? Add the recipient's name.")
    if not lines:
        raise LetterError("Add the recipient's mailing address.")
    if len(lines) > 5:
        raise LetterError("The address has at most five lines (with the name, six).")
    if not subject:
        raise LetterError("Add a subject line.")
    body = _text(body, 12000)
    if not body:
        raise LetterError("Write the letter.")
    lines_in = [x for x in (signers or []) if (x or "").strip()][:MAX_SIGNER_LINES]
    if any(not letter_signer_line(x) for x in lines_in):
        raise LetterError("A board letter is signed by board members or officers only.")
    try:
        parsed = esign.parse_lines(lines_in)
    except esign.EsignError as exc:
        raise LetterError(str(exc)) from exc
    if not parsed:
        raise LetterError("Choose who signs the letter.")
    return {
        "recipient_name": name,
        "recipient_address": "\n".join(lines),
        "subject": subject,
        "salutation": _clean(salutation, 120),
        "body": body,
        "closing": _clean(closing, 60) or "Sincerely,",
        "certified_note": bool(certified_note),
        "signers": [x.strip() for x in lines_in],
    }


def _add_version(letter: BoardLetter, fields: dict, actor) -> BoardLetterVersion:
    number = (letter.versions.order_by("-number").values_list("number", flat=True).first() or 0) + 1
    v = BoardLetterVersion(letter=letter, number=number, created_by=actor, **fields)
    v.sha256 = hashlib.sha256(canonical(v).encode()).hexdigest()
    v.save()
    return v


def create(*, actor, request=None, **fields) -> BoardLetter:
    policy.require(actor, "letters.write")
    clean = _version_fields(**fields)
    with transaction.atomic():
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


def revise(letter: BoardLetter, *, actor, request=None, **fields) -> BoardLetterVersion:
    """A changed wording: a new version (it needs agreeing again)."""
    policy.require(actor, "letters.write")
    clean = _version_fields(**fields)
    with transaction.atomic():
        lock(BoardLetter, letter.pk)
        st = state(letter)
        if not st.editable:
            raise LetterError(
                "The letter is out for signing or done: cancel the signing first to change it."
                if st.status == SIGNING
                else "This letter can no longer change."
            )
        probe = BoardLetterVersion(letter=letter, **clean)
        if hashlib.sha256(canonical(probe).encode()).hexdigest() == st.version.sha256:
            raise LetterError("Nothing changed.")
        version = _add_version(letter, clean, actor)
        record_event(
            "board_letter.revised",
            actor=actor,
            request=request,
            target=letter,
            metadata={"letter_id": letter.pk, "version": version.number},
        )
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


def agree(letter: BoardLetter, *, actor, version_number: int, request=None) -> BoardLetterEvent:
    """Agree to the current wording (exactly the version the page showed)."""
    policy.require(actor, "letters.agree")
    approval_rules.require_fresh(AGREE_RULE, request, error=LetterError)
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
        if version.created_by_id == actor.pk:
            alone = approval_rules.alone(AGREE_RULE, actor, request, started_at=version.created_at)
            if not alone:
                raise LetterError(
                    approval_rules.refusal(
                        AGREE_RULE,
                        "Another board member agrees the wording you wrote.",
                        request=request,
                        started_at=version.created_at,
                    )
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
    p = pdf.letter_opening(
        recipient=[version.recipient_name, *address_lines(version.recipient_address)],
        date=on,
        subject=pdf.plain(version.subject),
        salutation=pdf.plain(version.salutation),
        before_subject=[CERTIFIED_LINE] if version.certified_note else (),
        name=profile.legal_name or None,
    )
    p += pdf.paragraphs(pdf.plain(version.body))
    p += [("normal", pdf.plain(version.closing)), ("gap", ""), ("gap", "")]
    if signers:
        # Across the page, as many to a row as fit, in signer order (owner
        # 2026-12-21); each block stays whole on one page.
        cells = [
            pdf.SignatureCell(
                box=pdf.SignatureBox(key=n, width=150, height=24),
                name=pdf.plain(s.person.display_name),
                line=pdf.plain(_signer_line(s)),
            )
            for n, s in enumerate(signers, start=1)
        ]
        p += [("signatures", cells)]
    else:  # a preview before anyone is named
        p += [("signature", pdf.SignatureBox(key=1)), ("normal", "Board of Directors")]
    return pdf.render_with_spots(p, title=pdf.plain(version.subject))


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
    signers, _warnings = resolve_signers(version)
    data, _spots = render(version, signers, on=timezone.localdate())
    return data


def send_for_signing(
    letter: BoardLetter,
    *,
    actor,
    order: str = "any",
    due_on: datetime.date | None = None,
    message: str = "",
    send_anyway: bool = False,
    request=None,
) -> SignatureEnvelope:
    from documents import esign, services
    from documents.models import Category, Visibility

    policy.require(actor, "letters.write")
    policy.require(actor, "esign.send")
    if due_on is not None and due_on < timezone.localdate():
        # Checked before the letter's PDF is stored (esign.send checks it too).
        raise LetterError("The due date is in the past.")
    with transaction.atomic():
        lock(BoardLetter, letter.pk)
        st = state(letter)
        if st.status != AGREED:
            raise LetterError(
                "Only agreed wording is sent for signing."
                if st.status == DRAFT
                else "This letter was already sent for signing."
            )
        version = st.version
        signers, warnings = resolve_signers(version)
        if not signers:
            raise LetterError("Nobody would sign: " + (" ".join(warnings) or "add a signer."))
        if warnings and not send_anyway:
            raise LetterError("Check the signers first: " + " ".join(warnings))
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
        BoardLetterEvent.objects.create(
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
                "signers": len(signers),
            },
        )
    return envelope


# --- 4. Mail ------------------------------------------------------------------------------


def signed_bytes(st: LetterState) -> bytes:
    if st.signed is None:
        raise LetterError("The letter is not signed yet.")
    with st.signed.version.file.open("rb") as f:
        return f.read()


def _close(letter, *, actor, kind, request, metadata: dict, **fields) -> BoardLetterEvent:
    """Record how the letter ended (or, for a PostGrid test-mode send, the
    try, which is not an end: test mode mails nothing)."""
    if BoardLetterEvent.objects.filter(END_Q, letter=letter).exists():
        raise LetterError("This letter is already marked as mailed or put aside.")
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
    with transaction.atomic():
        lock(BoardLetter, letter.pk)
        st = state(letter)
        if st.status != SIGNED:
            raise LetterError("Only a signed letter is mailed.")
        if mailed_on < timezone.localtime(st.signed.created_at).date():
            raise LetterError("The mailing date is before the letter was signed.")
        return _close(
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


def set_aside(letter: BoardLetter, *, actor, reason: str, request=None) -> BoardLetterEvent:
    policy.require(actor, "letters.write")
    reason = _text(reason, 500)
    if not reason:
        raise LetterError("Say why the letter is not being sent.")
    with transaction.atomic():
        lock(BoardLetter, letter.pk)
        st = state(letter)
        if st.status == SIGNING:
            raise LetterError("Cancel its signing on the signing's page first.")
        # A piece PostGrid may still mail is settled first (SIR-524); what it
        # did confirm is kept, so the refusal is raised after the commit.
        problem = None
        if st.status == SIGNED and st.uncanceled:
            problem = _settle_uncanceled(letter, st, actor=actor, request=request)
            if problem is not None:
                problem = LetterError(
                    "Not put aside. PostGrid has not confirmed canceling every piece, so one may "
                    "still be mailed. Cancel it on PostGrid's dashboard, then put the letter "
                    "aside again; if it was mailed, mark the letter as mailed instead."
                )
        if problem is None:
            return _close(
                letter,
                actor=actor,
                kind=BoardLetterEventKind.SET_ASIDE,
                request=request,
                metadata={"mail_class": "", "live": False},
                version=st.version,
                text=reason,
            )
    raise problem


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


def mail_by_service(
    letter: BoardLetter,
    *,
    actor,
    mail_class: str,
    category=None,
    request=None,
) -> BoardLetterEvent:
    """The signed copy through PostGrid: one First-Class piece, or a
    Certified piece and a First-Class copy (as Paper mail sends certified
    letters). Live: the service's invoice for the estimate is entered, on
    the expense line chosen. Test mode mails nothing and says so."""
    from comms import mailhold, postgrid, print_mail
    from comms.models import ProviderPiece

    policy.require(actor, "mail.print")
    if mail_class not in dict(MAIL_CLASSES):
        raise LetterError("Choose how to mail it.")
    ready, why = service_status(request)
    if not ready:
        raise LetterError(f"The print-and-mail service can't take it now: {why}.")
    cfg = postgrid.config()
    live = cfg.live
    if live and category is None:
        raise LetterError("Choose the expense line for the service's invoice.")
    sender = print_mail.sender_address()
    if sender is None:
        raise LetterError(
            "The association's return address does not read as a US address "
            "(Letters and certificates)."
        )
    st = state(letter)
    if st.status != SIGNED:
        raise LetterError("Only a signed letter is mailed.")
    to = postgrid.parse_address(
        st.version.recipient_name, address_lines(st.version.recipient_address), company=True
    )
    if to is None:
        raise LetterError(
            "The recipient's address does not read as a US address (street, then \"City, ST "
            '12345"): change the letter (a new version) or print it and mail it by hand.'
        )
    mailhold.refuse_paper(  # D173: the pre-launch message hold, once the letter can go
        live=live, service="postgrid", error=lambda: LetterError(mailhold.PAPER_REFUSED)
    )
    data = signed_bytes(st)
    from documents import esign_pdf

    pages = esign_pdf.page_count(data)
    certified = mail_class != FIRST_CLASS
    receipt = mail_class == CERTIFIED_RECEIPT
    copies = (
        [
            (
                ProviderPiece.CERTIFIED,
                postgrid.CERTIFIED_RECEIPT if receipt else postgrid.CERTIFIED,
            ),
            (ProviderPiece.REGULAR, postgrid.FIRST_CLASS),
        ]
        if certified
        else [(ProviderPiece.REGULAR, postgrid.FIRST_CLASS)]
    )
    # One send at a time per letter: a double press never mails it twice. What
    # a failure leaves at PostGrid is recorded under the same lock and kept, so
    # the refusal is raised only after the commit.
    problem: LetterError | None = None
    cause: Exception | None = None
    with transaction.atomic():
        lock(BoardLetter, letter.pk)
        now = state(letter)
        if now.status != SIGNED:
            raise LetterError("This letter was marked meanwhile.")
        problem = _settle_uncanceled(letter, now, actor=actor, request=request)
        if problem is None:
            orders: list[postgrid.Order] = []
            estimated = 0
            try:
                for copy, mailing_class in copies:
                    order = print_mail._create_with_retry(
                        to=to,
                        sender=sender,
                        pdf_bytes=data,
                        mailing_class=mailing_class,
                        double_sided=False,
                        idempotency_key=uuid.uuid4().hex,
                        description=f"Board letter {letter.ref} ({copy})",
                        metadata={"board_letter": str(letter.pk), "copy": copy},
                    )
                    orders.append(order)  # before the check: it is canceled too
                    if order.live != live:
                        raise postgrid.PostGridError("mode")
                    estimated += print_mail.price(pages, copy, receipt=receipt)
                return _record_service_send(
                    letter,
                    st,
                    [order.id for order in orders],
                    actor=actor,
                    live=live,
                    mail_class=mail_class,
                    estimated=estimated,
                    category=category,
                    request=request,
                )
            except postgrid.PostGridError as exc:
                cause = exc
                start = f"PostGrid: {exc.words}."
                if exc.maybe_taken:  # the piece's number was not kept
                    start += (
                        " It may still have taken the letter: look at PostGrid's dashboard "
                        "before sending it again."
                    )
            except Exception as exc:
                # Anything failing after PostGrid accepted the pieces rolls the
                # record back, so the accepted pieces are canceled too: a second
                # press must never mail the letter twice.
                logger.warning(
                    "board letter %s: recording the send failed", letter.pk, exc_info=True
                )
                cause = exc
                start = "The letter could not be recorded."
            left = _cancel_pieces(letter, st, orders, live=live, actor=actor, request=request)
            problem = LetterError(f"{start}{_canceled_words(orders, left)}")
    raise problem from cause


def _cancel_pieces(letter, st, orders, *, live, actor, request) -> tuple[list[str], int]:
    """Cancel the pieces PostGrid took. A live one it does not confirm
    canceling is remembered (append-only), and blocks another send until it
    is settled. With a live key every piece counts as live, whatever the answer
    said. Returns the live pieces left and how many test ones."""
    left = [order for order in orders if not _is_canceled(order.id)]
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


def _is_canceled(order_id: str) -> bool:
    """Cancel it at PostGrid; True only once PostGrid says it is canceled."""
    from comms import postgrid

    for ask in (postgrid.cancel_letter, postgrid.get_letter):
        try:
            if ask(order_id).status == "cancelled":
                return True
        except postgrid.PostGridError:
            continue
    return False


def _canceled_words(orders, left: tuple[list[str], int]) -> str:
    if not orders:
        return " Nothing was recorded."
    mailable, tests = left
    gone = len(orders) - len(mailable) - tests
    words = f" {gone} of {len(orders)} piece(s) PostGrid had already accepted were canceled."
    if mailable:
        return f"{words} {_uncanceled_words(mailable)}"
    if tests:
        words += f" {tests} test piece(s) stay on PostGrid's dashboard; "
        words += "test pieces are never mailed."
    return f"{words} Nothing was recorded: try again."


def _uncanceled_words(orders: list[str]) -> str:
    return (
        f"PostGrid has not confirmed canceling {', '.join(orders)}, which may still be mailed. "
        "Cancel it on PostGrid's dashboard, then send again; if it was mailed, mark the letter "
        "as mailed instead."
    )


def _settle_uncanceled(letter, st, *, actor, request) -> LetterError | None:
    """Before another send: every piece an earlier failure left at PostGrid
    must be canceled there. None when nothing is left; else the refusal."""
    waiting = st.uncanceled
    done = [order_id for order_id in waiting if _is_canceled(order_id)]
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
    return LetterError(f"Not sent. {_uncanceled_words(left)}") if left else None


def _record_service_send(
    letter, st, orders, *, actor, live, mail_class, estimated, category, request
) -> BoardLetterEvent:
    from comms import print_mail

    with transaction.atomic():  # a savepoint: a failure here leaves nothing behind
        invoice = None
        if live and estimated > 0:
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


def live_service_estimates_cents(start, end) -> int:
    """The estimates of board letters mailed live through PostGrid between
    ``start`` and ``end`` (aware datetimes), for the monthly PostGrid true-up
    (``comms.postgrid_trueup``): each was entered as PostGrid's invoice at its
    estimate, so the month's bill is checked against these too. Test-mode
    sends mail nothing and are never counted."""
    from django.db.models import Sum

    from core.scoping import system_access

    with system_access("postgrid true-up"):
        total = BoardLetterEvent.objects.filter(
            kind=BoardLetterEventKind.MAILED_SERVICE, live=True, at__gte=start, at__lt=end
        ).aggregate(s=Sum("estimated_cents"))["s"]
    return int(total or 0)


def live_service_category(start, end):
    """The expense line of the latest board letter mailed live through
    PostGrid between ``start`` and ``end`` (its invoice's), or None."""
    from core.scoping import system_access

    with system_access("postgrid true-up"):
        event = (
            BoardLetterEvent.objects.filter(
                kind=BoardLetterEventKind.MAILED_SERVICE,
                live=True,
                at__gte=start,
                at__lt=end,
                invoice__isnull=False,
            )
            .select_related("invoice__category")
            .order_by("-at", "-pk")
            .first()
        )
        return event.invoice.category if event else None


# --- My items -----------------------------------------------------------------------------


def my_items(user) -> list:
    """Board letters waiting for this board member: wording to agree (one
    they did not write), and signed letters to mail."""
    from core.my_items import Item

    if not may_view(user):
        return []
    out = []
    for letter in BoardLetter.objects.all()[:100]:
        st = state(letter)
        if (
            st.status == DRAFT
            and st.sent is None
            and st.version.created_by_id != user.pk
            and policy.can(user, "letters.agree")
        ):
            out.append(
                Item(
                    area=AREA,
                    title=f"Agree the wording of letter {letter.ref}",
                    detail=st.version.subject,
                    url=_url(letter),
                )
            )
        elif st.status == SIGNED and policy.can(user, "mail.print"):
            out.append(
                Item(
                    area=AREA,
                    title=f"Mail the signed letter {letter.ref}",
                    detail=st.version.subject,
                    url=_url(letter),
                )
            )
    return out


def _url(letter) -> str:
    from django.urls import reverse

    return reverse("board_letter", args=[letter.pk])
