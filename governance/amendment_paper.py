"""Paper amendment ballots (release 2 of amendment voting, owner 2026-12-18).

* **The paper.** A home that gets the cover letter by mail
  (``governance.paper_voting``) gets, in the same envelope, a black-and-white
  booklet of the amendments (today's text, the text as it would read, the
  changes marked with [brackets] for removed words and bold for added ones,
  the reason and the impact) and its own coded paper ballot: a box For and
  a box Against each amendment, a signature line, the home's reference in
  large type (``AMD-<n>-<code>``) and a QR code. Nothing relies on color.
* **The QR code** opens the one public page this feature adds (owner's card
  2026-12-18, "Photo upload by code; voting signs in"): it takes a photo of
  that home's signed ballot and nothing else, and links to voting online,
  which still needs a sign-in. The link is a keyed hash of the reference
  (``photo_token``), never stored; a wrong one gets the same answer as an
  expired one.
* **Coming back.** A photo through that page, a scan emailed to the
  association's inbox (matched by the reference or the QR code, like paper
  ARC forms; the email leaves the Inbox), or the paper itself, which the
  teller scans and adds with its reference. Each is a received paper
  ballot (``AmendmentPaperScan``) that counts for nothing yet.
* **The teller checks every one.** Only the ballot's independent teller,
  signed in as themselves (still not on the board, not the manager), reads
  it and records which owner signed, the name as written and each mark.
  Never their own home's ballot, never one they emailed themselves.
* **First received counts** (owner's card 2026-12-18). Paper ballots are
  checked in the order received. A question the home already answered
  (online, or on an earlier paper ballot) is kept, not counted. While a
  home's paper ballot waits for the teller, the home cannot vote online: if
  it is valid it arrived first. A ballot received after voting closed is
  kept, not counted. The teller certifies only once every paper ballot
  received has been checked.

The board sees counts only (how many received, how many checked); what a
paper ballot says is seen by the teller alone, like the count until it is
certified.
"""

from __future__ import annotations

import base64
import datetime
import hmac
import logging
import re
import secrets

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import salted_hmac

from audit.services import record_event
from core import pdf
from core.scoping import system_access
from core.text import single_line
from governance.models import Ballot, Vote
from governance.models_amendment_paper import (
    AmendmentPaperCheck,
    AmendmentPaperCode,
    AmendmentPaperScan,
    PaperOutcome,
    PaperSource,
)
from governance.models_amendments import (
    AmendmentBallot,
    AmendmentBallotStatus,
)

logger = logging.getLogger(__name__)
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I/L (as ARC forms)
CODE_LENGTH = 8
MAX_FILE_BYTES = 10 * 1024 * 1024
FILE_TYPES = {"pdf", "png", "jpg", "jpeg"}
# Photos one home may send through the QR page for one ballot (a retake or
# a second page); more goes by email or the post.
MAX_PHOTOS = 3
MAX_CANDIDATES = 10
MAX_SCAN_TEXT = 20000
MAX_FILES = 5
PAGE_WORDS = 200  # fewer letters on a page can be a scanner's stamp ("Scanned with ...")
LATE_POST = datetime.timedelta(days=14)  # a signed ballot can still arrive this long after
MAX_NAME = 200
MAX_NOTE = 500
SALT = "governance.amendment_paper.photo"
# One home's ballots arrive one at a time: an online ballot and a paper ballot
# received at the same moment are ordered by this lock (first received counts).
HOME_LOCK = "amendment_paper_home"
# One lock per ballot, taken first by the teller's certificate and by every
# path that adds or checks a paper ballot, so none lands after the count is
# certified (Aikido 2026-12-18). Order: ballot, then code, then home.
BALLOT_LOCK = "amendment_paper_ballot"


def _hold_ballot(ballot_id: int) -> AmendmentBallot:
    """Take the ballot's lock (inside a transaction) and read it again."""
    from core.locks import lock

    lock(BALLOT_LOCK, ballot_id)
    with system_access("amendment paper ballot"):
        return AmendmentBallot.objects.get(pk=ballot_id)


def _refuse_if_locked(actor, what: str) -> None:
    from accounts.recovery import refuse_if_locked

    refuse_if_locked(actor, what, PaperBallotError)  # D58


FOR, AGAINST, BLANK = "for", "against", "blank"
MARKS = (FOR, AGAINST, BLANK)

_REF_RE = re.compile(r"(?<![A-Z0-9])AMD[ \-_]?(\d{1,9})[ \-_]{1,2}([A-Z0-9]{8})(?![A-Z0-9])")
_TOKEN_RE = re.compile(r"^(\d{1,12})-([A-Za-z0-9_-]{43})$")
_URL_TOKEN_RE = re.compile(r"/ballot-photo/(\d{1,12}-[A-Za-z0-9_-]{43})/?")


class PaperBallotError(ValueError):
    pass


# --- References and the QR link ---------------------------------------------------------


def new_code() -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))


def reference_for(ballot: AmendmentBallot, lot, *, actor=None) -> AmendmentPaperCode:
    """The home's paper ballot reference (made the first time it prints)."""
    from core.policy import SYSTEM

    with system_access("amendment paper reference"):
        found = AmendmentPaperCode.objects.filter(ballot=ballot, lot=lot).first()
        if found is not None:
            return found
        try:
            with transaction.atomic():
                return AmendmentPaperCode.objects.create(
                    ballot=ballot,
                    lot=lot,
                    code=new_code(),
                    created_by=None if actor in (None, SYSTEM) else actor,
                )
        except IntegrityError:  # printed twice at the same moment
            return AmendmentPaperCode.objects.get(ballot=ballot, lot=lot)


def _mac(ref: AmendmentPaperCode, secret: str) -> str:
    digest = salted_hmac(SALT, f"{ref.pk}:{ref.code}", secret=secret, algorithm="sha256").digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


def photo_token(ref: AmendmentPaperCode) -> str:
    """The QR link's token: the reference's number and a keyed hash of its
    code (256 bits). Never stored; made again to print a reprint."""
    return f"{ref.pk}-{_mac(ref, settings.SECRET_KEY)}"


def photo_url(ref: AmendmentPaperCode) -> str:
    return settings.PORTAL_BASE_URL + reverse("amendment_photo_start", args=[photo_token(ref)])


def find_by_token(token: str) -> AmendmentPaperCode | None:
    """The reference a QR link names, only when its hash matches (compared
    in constant time, with the current key or a retired one)."""
    m = _TOKEN_RE.match(token or "")
    if not m:
        return None
    with system_access("amendment paper link"):
        ref = AmendmentPaperCode.objects.filter(pk=int(m.group(1))).first()
    if ref is None:
        return None
    secrets_ = [settings.SECRET_KEY, *getattr(settings, "SECRET_KEY_FALLBACKS", [])]
    if any(hmac.compare_digest(_mac(ref, s), m.group(2)) for s in secrets_):
        return ref
    return None


def resolve(number: int, code: str) -> AmendmentPaperCode | None:
    """The reference ``AMD-<number>-<code>`` names, when the code matches."""
    with system_access("amendment paper reference lookup"):
        ref = AmendmentPaperCode.objects.filter(pk=number).first()
    if ref is None or not hmac.compare_digest(ref.code, code):
        return None
    return ref


def parse_reference(text: str) -> AmendmentPaperCode | None:
    """A reference typed by the teller (``AMD-12-K7M2QXRT``)."""
    found = _references_in(text, "typed")
    refs = {ref.pk: ref for ref, _w in found if ref is not None}
    return next(iter(refs.values())) if len(refs) == 1 else None


def _references_in(text: str, where: str) -> list[tuple[AmendmentPaperCode, str]]:
    """References written in ``text`` or QR links in it, resolved (bounded;
    outside input)."""
    text = (text or "")[:MAX_SCAN_TEXT]
    out = []
    for m in _REF_RE.finditer(text.upper()):
        code = m.group(2)
        if any(ch not in CODE_ALPHABET for ch in code):
            continue
        ref = resolve(int(m.group(1)), code)
        out.append((ref, where))
        if len(out) >= MAX_CANDIDATES:
            break
    for m in _URL_TOKEN_RE.finditer(text):
        out.append((find_by_token(m.group(1)), where))
        if len(out) >= MAX_CANDIDATES:
            break
    return out


def receiving(ballot: AmendmentBallot) -> bool:
    """Paper ballots for it are still received (open, before the deadline)."""
    from governance import amendments

    deadline = amendments.closes_at(ballot)
    return (
        ballot.status == AmendmentBallotStatus.OPEN
        and deadline is not None
        and timezone.now() < deadline
        and not amendments.certified(ballot)
    )


# --- The paper: booklet and coded ballot ------------------------------------------------------


def _return_address() -> str:
    from comms import papermail

    name, lines = papermail.return_lines()
    return ", ".join(x for x in [name, *lines] if x)


def ballot_paragraphs(ballot: AmendmentBallot, ref: AmendmentPaperCode, lot) -> list:
    """The coded paper ballot for one home: its reference in large type and
    as a QR code, a box For and Against each amendment, the signature lines
    and how to send it back."""
    from comms import inbox
    from core.qr import matrix
    from governance import amendments, window

    deadline = window.when(amendments.closes_at(ballot))
    caption = (
        f"**{ref.text}**",
        f"For {pdf.plain(lot.label)} only. One ballot per home.",
        "Scan this code to send a photo of this signed ballot, or to vote online "
        "(voting online needs a sign-in).",
    )
    paras: list = [
        ("title", "Official paper ballot"),
        ("subject", pdf.plain(ballot.title)),
        ("qr", pdf.QrBlock(matrix(photo_url(ref)), caption=caption, module_pt=2.0)),
        ("big", ref.text),
        (
            "para",
            "Mark one box for each amendment with an X. A question left blank is not counted "
            "for or against, but every amendment needs its share of all homes, so a home that "
            "does not vote For counts against.",
        ),
    ]
    for a in amendments.amendments(ballot):
        line = f"{a.position}. {pdf.plain(a.label)}" + (
            f", {pdf.plain(a.heading)}" if a.heading else ""
        )
        paras += [
            ("form", f"**{line}** ({a.kind_title})"),
            ("mono", "      [   ] FOR            [   ] AGAINST"),
            ("itemgap", ""),
        ]
    address = inbox.paper_forms_address()
    ways = [
        "1. Scan the QR code above and send a photo of this signed page.",
        (
            f"2. Or email a scan or photo of it to {address} with {ref.text} in the subject."
            if address
            else ""
        ),
        f'3. Or mail it to {pdf.plain(_return_address())}, marked "For the teller".',
    ]
    paras += [
        ("gap", ""),
        ("form", "Signature of an owner: ________________________________________"),
        ("form", "Printed name: _________________________   Date: _______________"),
        ("gap", ""),
        ("subject", f"Send it back so it arrives by {deadline}"),
        *[("para", w) for w in ways if w],
        (
            "note",
            "The first ballot received for your home counts; a later one is kept but not "
            "counted. If your home votes online before the teller checks its paper ballot, the "
            "online ballot counts. Once your paper ballot is received, your home can't also vote "
            "online unless the teller finds it not valid. Only the independent teller checks and "
            "counts paper ballots; in the portal the board sees how many came back, never how "
            "anyone voted. For the most privacy, send the photo through the QR code.",
        ),
    ]
    return paras


def enclosure_part(mailing, letter: dict):
    """("ops", pages) printed after the cover letter of an amendment ballot's
    Paper mail batch: the booklet's print edition (black and white) and that
    home's coded ballot (``comms.papermail.letter_enclosure``)."""
    spec = (mailing.shared_values or {}).get("enclosure") or {}
    try:
        ballot_id = int(spec.get("ballot"))
    except (TypeError, ValueError):
        return None
    with system_access("amendment paper ballot printed"):
        ballot = AmendmentBallot.objects.filter(pk=ballot_id).first()
    if ballot is None or ballot.status != AmendmentBallotStatus.OPEN:
        return None
    lot = letter["lot"]
    return ("ops", _booklet_and_ballot(ballot, lot, color=False))


ENCLOSURE_KIND = "amendment_ballot"


def enclosure_spec(ballot: AmendmentBallot) -> dict:
    return {"kind": ENCLOSURE_KIND, "ballot": ballot.pk}


def _booklet_and_ballot(ballot: AmendmentBallot, lot, *, color: bool) -> list:
    """The booklet (``amendment_booklet``: in color for email, black and
    white for the print-and-mail service, owner 2026-12-21) then the home's
    coded ballot, as drawn pages."""
    from governance import amendment_booklet

    ref = reference_for(ballot, lot)
    return amendment_booklet.pages(ballot, color=color) + pdf.flow_pages(
        ballot_paragraphs(ballot, ref, lot), margin=pdf.HOUSE_MARGIN
    )


def home_pdf(ballot: AmendmentBallot, lot) -> bytes:
    """The booklet in color and one home's coded ballot as a PDF (attached
    to the voting notice email of an owner without a login who chose email)."""
    with pdf.plain_layout():
        return pdf.render_pages(
            _booklet_and_ballot(ballot, lot, color=True), title="Amendment ballot"
        )


# --- Receiving -----------------------------------------------------------------------------


class _Closed(Exception):
    """The ballot closed or was certified before the lock was taken."""


def _printed(data: bytes, content_type: str) -> tuple[list[str], bool]:
    """A file's own words, in pieces short enough to be looked through whole, and
    whether they say all of it: every page has some, and none speaks of a ballot (a
    scan, a photo or a scanned page among typed ones: never)."""
    from community.docread import extract_pages
    from operations.pdf_text import pdf_text

    if content_type == "application/pdf":
        text, whole = pdf_text(data)
        pages = text.split("\f")[:-1]
    else:
        pages, whole = extract_pages(data, content_type) or [], True
        text = "\n".join(pages)
    whole = whole and bool(pages) and all(len(p.strip()) >= PAGE_WORDS for p in pages)
    whole = whole and "ballot" not in text.lower() and len(text) <= 200_000
    step = MAX_SCAN_TEXT - 500  # a reference on the seam is in the next piece
    pieces = [text[i : i + MAX_SCAN_TEXT] for i in range(0, min(len(text), 200_000), step)]
    return pieces, whole


def paper_out(now=None) -> bool:
    """Signed paper ballots may be on their way: some were printed for a ballot that is
    open, or closed less than ``LATE_POST`` ago."""
    from django.db.models import Q

    now = now or timezone.now()
    with system_access("amendment paper ballots out"):
        return (
            AmendmentPaperCode.objects.filter(ballot__status=AmendmentBallotStatus.OPEN)
            .filter(Q(ballot__closes_at__isnull=True) | Q(ballot__closes_at__gt=now - LATE_POST))
            .exists()
        )


def mentions_ballot(email, files) -> bool:
    """A ballot's reference or QR code, valid or not, is in the email's words
    or in one of ``files``, the ones that would be read."""
    return look_for_ballot(email, files)[0]


def look_for_ballot(email, files) -> tuple[bool, bool]:
    """(``mentions_ballot``, whether every file was looked through to its end). A photo or
    a scan without a code never was: the code may be too blurred to read (#616)."""
    from arc import paper_qr

    whole = True
    if _references_in(email.subject, "subject") or _references_in(email.text, "text"):
        return True, whole
    for att in files:
        if att.size > paper_qr.MAX_BYTES:
            whole = False
            continue
        try:
            with att.file.open("rb") as handle:
                data = handle.read(paper_qr.MAX_BYTES + 1)
            texts, _whole = paper_qr.read_texts(data, att.content_type)
            words, printed = _printed(data, att.content_type)
            texts = [*texts, *words]
            whole = whole and printed
        except Exception as exc:  # one unreadable file: try the next
            whole = False
            logger.info("amendment.paper_file_unreadable", extra={"exc_type": type(exc).__name__})
            continue
        if any(_references_in(text, "qr") for text in texts):
            return True, whole
    return False, whole


def from_inbox(email) -> AmendmentPaperScan | None:
    """Match one new Inbox email to a home's paper ballot by its reference
    (subject, text, or a QR code in a released file). Exactly one valid
    reference and at least one clean file: filed on the ballot for the
    teller (the email leaves the Inbox). Anything else stays in the Inbox."""
    from arc import paper_qr
    from comms import inbox

    found = _references_in(email.subject, "subject") + _references_in(email.text, "text")
    files = inbox.released_files(email)
    unread = one_page = False
    lost = inbox.lost_photo(email)
    if files:
        # Every file is read, also when a reference was found already: an email with
        # two homes' ballots stays in the Inbox, never filed on the first one's home.
        unread = len(files) > MAX_FILES
        for att in files[:MAX_FILES]:
            try:
                if att.size > paper_qr.MAX_BYTES:
                    unread = True
                    continue
                with att.file.open("rb") as handle:
                    data = handle.read(paper_qr.MAX_BYTES + 1)
                texts, whole = paper_qr.read_texts(data, att.content_type)
                unread = unread or not whole
                one_page = len(files) == 1 and paper_qr.is_one_page(data, att.content_type)
                for text in texts:
                    found += _references_in(text, "qr")
            except Exception as exc:  # one unreadable file: try the next
                unread = True
                logger.info(
                    "amendment.paper_file_unreadable", extra={"exc_type": type(exc).__name__}
                )
                continue
    if not found:
        return None
    refs: dict = {}
    for ref, where in found:
        if ref is not None:
            refs.setdefault(ref.pk, (ref, where))
    if len(refs) != 1:
        record_event(
            "amendment.paper_unmatched",
            actor=None,
            metadata={
                "email_id": email.pk,
                "reason": "ambiguous" if refs else "wrong_code",
                "references": len(found),
            },
        )
        return None
    ref, where = next(iter(refs.values()))
    if lost or (unread and not one_page):
        # A file, or a page of the only one, that nobody read may be another
        # home's ballot: a person looks (#522).
        record_event(
            "amendment.paper_unmatched",
            actor=None,
            metadata={"email_id": email.pk, "reason": "unread_file", "references": 1},
        )
        return None
    if not files:
        record_event(
            "amendment.paper_unmatched",
            actor=None,
            metadata={"email_id": email.pk, "reason": "no_clean_file", "references": 1},
        )
        return None
    from governance import amendments

    with system_access("amendment paper ballot"):
        ballot = AmendmentBallot.objects.get(pk=ref.ballot_id)
    if ballot.status != AmendmentBallotStatus.OPEN or amendments.certified(ballot):
        record_event(
            "amendment.paper_unmatched",
            actor=None,
            metadata={"email_id": email.pk, "reason": "closed", "references": 1},
        )
        return None
    try:
        with transaction.atomic(), system_access("amendment paper scan"):
            from core.locks import lock

            ballot = _hold_ballot(ballot.pk)
            if ballot.status != AmendmentBallotStatus.OPEN or amendments.certified(ballot):
                raise _Closed
            lock(HOME_LOCK, ref.lot_id)
            scan = AmendmentPaperScan.objects.create(
                ballot=ballot,
                reference=ref,
                lot_id=ref.lot_id,
                source=PaperSource.EMAIL,
                email=email,
                # The Inbox import time, never the sender's Date header (Aikido).
                received_at=email.imported_at,
                attachment_ids=[a.pk for a in files[:MAX_FILES]],
            )
            _copy_email_files(scan, files[:MAX_FILES])
            inbox.file_on_amendment_ballot(email, ballot.pk)
    except IntegrityError:  # the same email matched twice
        return None
    except _Closed:  # certified while it was being matched
        record_event(
            "amendment.paper_unmatched",
            actor=None,
            metadata={"email_id": email.pk, "reason": "closed", "references": 1},
        )
        return None
    except PaperBallotError:  # no file could be kept: the email stays in the Inbox
        record_event(
            "amendment.paper_unmatched",
            actor=None,
            metadata={"email_id": email.pk, "reason": "no_clean_file", "references": 1},
        )
        return None
    record_event(
        "amendment.paper_received",
        actor=None,
        target=ballot,
        metadata={"scan_id": scan.pk, "source": scan.source, "found_in": where},
    )
    return scan


def _ready(uploaded):
    """The file as it will be kept: a HEIC photo is converted here, before the
    ballot is locked, so a slow one never holds up the count (D-HEIC)."""
    from documents.validation import UploadRejected, take_upload

    try:
        return take_upload(uploaded, allowed=FILE_TYPES)[0]
    except UploadRejected as exc:
        raise PaperBallotError(str(exc)) from exc


def _attach(scan: AmendmentPaperScan, uploaded, *, actor, request=None):
    from documents import attachments
    from documents.services import DocumentError

    try:
        return attachments.attach(
            scan,
            uploaded,
            actor=actor,
            label="Signed paper ballot",
            allowed=FILE_TYPES,
            request=request,
        )
    except DocumentError as exc:
        raise PaperBallotError(str(exc)) from exc


def _copy_email_files(scan: AmendmentPaperScan, files) -> None:
    """Keep the emailed scan's files with the paper ballot (checked and
    scanned again on the way in), so the teller reads them there."""
    from django.core.files.base import File

    kept = 0
    for att in files:
        try:
            with att.file.open("rb") as handle:
                upload = File(handle, name=att.original_filename)
                upload.size = att.size
                _attach(scan, upload, actor=None)
                kept += 1
        except (PaperBallotError, OSError, ValueError):
            continue
    if not kept:
        raise PaperBallotError("No file could be kept.")


def add_photo(ref: AmendmentPaperCode, uploaded, *, request=None) -> AmendmentPaperScan:
    """A photo of the signed ballot sent through the QR page (no sign-in:
    the link is the only key, and it opens nothing but this)."""
    from core.locks import lock

    with system_access("amendment paper photo"):
        ballot = AmendmentBallot.objects.get(pk=ref.ballot_id)
    if not receiving(ballot):
        raise PaperBallotError("Voting on this ballot has closed.")
    if uploaded is None:
        raise PaperBallotError("Choose a photo or a PDF of the signed ballot.")
    if uploaded.size > MAX_FILE_BYTES:
        raise PaperBallotError(f"Files must be {MAX_FILE_BYTES // (1024 * 1024)} MB or smaller.")
    uploaded = _ready(uploaded)
    with transaction.atomic():
        ballot = _hold_ballot(ballot.pk)
        if not receiving(ballot):
            raise PaperBallotError("Voting on this ballot has closed.")
        lock(AmendmentPaperCode, ref.pk)
        lock(HOME_LOCK, ref.lot_id)
        with system_access("amendment paper photo"):
            sent = AmendmentPaperScan.objects.filter(
                reference=ref, source=PaperSource.PHOTO
            ).count()
            if sent >= MAX_PHOTOS:
                raise PaperBallotError(
                    "This ballot's photos have already been received. To send another, email it "
                    "or mail the paper ballot."
                )
            scan = AmendmentPaperScan.objects.create(
                ballot=ballot, reference=ref, lot_id=ref.lot_id, source=PaperSource.PHOTO
            )
        _attach(scan, uploaded, actor=None, request=request)
    record_event(
        "amendment.paper_received",
        actor=None,
        request=request,
        target=ballot,
        metadata={"scan_id": scan.pk, "source": scan.source, "found_in": "qr"},
    )
    return scan


def add_mailed(
    ballot: AmendmentBallot, *, reference: str, uploaded, actor, request=None, arrived=None
) -> AmendmentPaperScan:
    """The teller adds a paper ballot that came by mail: its scan or photo
    and the reference printed on it. ``arrived``: when the letter reached the
    association, when that was before now (a ballot that arrived in time but
    reached the teller later still counts; 0.141 release review BUG-002).
    Never in the future, never before the ballot opened."""
    _require_teller(actor, ballot)
    _refuse_if_locked(actor, "paper ballot")
    if ballot.status != AmendmentBallotStatus.OPEN:
        raise PaperBallotError("This ballot is not open.")
    from governance import amendments

    if amendments.certified(ballot):
        raise PaperBallotError("The count is already certified.")
    ref = parse_reference(reference)
    if ref is None or ref.ballot_id != ballot.pk:
        raise PaperBallotError(
            "Type the reference printed on the ballot (AMD-, a number, then 8 letters and "
            "digits). That one is not a reference of this ballot."
        )
    from core.policy import roles_for

    if ref.lot_id in roles_for(actor).owned_lot_ids:
        raise PaperBallotError(
            "This is your own home's ballot: you can't add or check it. Vote online for your "
            "home instead, or ask the board to name another teller for the count."
        )
    if uploaded is None:
        raise PaperBallotError("Choose the scan or photo of the paper ballot.")
    now = timezone.now()
    if arrived is not None and (arrived > now or (ballot.opened_at and arrived < ballot.opened_at)):
        raise PaperBallotError(
            "The day the ballot arrived must be after the ballot opened and not in the future."
        )
    if uploaded.size > MAX_FILE_BYTES:
        raise PaperBallotError(f"Files must be {MAX_FILE_BYTES // (1024 * 1024)} MB or smaller.")
    uploaded = _ready(uploaded)
    from core.locks import lock

    with transaction.atomic():
        ballot = _hold_ballot(ballot.pk)
        _require_teller(actor, ballot)
        if amendments.certified(ballot):
            raise PaperBallotError("The count is already certified.")
        lock(HOME_LOCK, ref.lot_id)
        with system_access("amendment paper mailed"):
            scan = AmendmentPaperScan.objects.create(
                ballot=ballot,
                reference=ref,
                lot_id=ref.lot_id,
                source=PaperSource.MAIL,
                added_by=actor,
                received_at=arrived or now,
                added_at=now,
            )
        _attach(scan, uploaded, actor=actor, request=request)
    record_event(
        "amendment.paper_received",
        actor=actor,
        request=request,
        target=ballot,
        metadata={
            "scan_id": scan.pk,
            "source": scan.source,
            "found_in": "typed",
            "dated_by_teller": arrived is not None,
            # The stated day is audited beside the time it was added, so a
            # ballot dated into the voting period after it closed stands out
            # (catch-up #295 BUG-007).
            "stated_arrival": arrived.isoformat() if arrived is not None else None,
            "added_at": now.isoformat(),
            "added_after_close": _after_close(ballot, now),
        },
    )
    return scan


def _after_close(ballot: AmendmentBallot, when) -> bool:
    from governance import amendments

    deadline = amendments.closes_at(ballot)
    return bool(deadline and when >= deadline)


def dated_in_time(scan: AmendmentPaperScan) -> bool:
    """Whether a paper ballot counts only because of the arrival day the
    teller gave: added after voting closed, dated before it."""
    from governance import amendments

    if scan.source != PaperSource.MAIL:  # only a mailed ballot is dated by the teller
        return False
    deadline = amendments.closes_at(scan.ballot)
    return bool(
        deadline and scan.added_at and scan.added_at >= deadline and scan.received_at < deadline
    )


# --- Reading -------------------------------------------------------------------------------


def scans(ballot: AmendmentBallot) -> list[AmendmentPaperScan]:
    """Every paper ballot received, oldest first, each with ``check_record``
    (or None while waiting). Callers show these to the teller only."""
    with system_access("amendment paper scans"):
        rows = list(
            AmendmentPaperScan.objects.filter(ballot=ballot)
            .select_related("lot", "reference")
            .order_by("received_at", "pk")
        )
        checks = {c.scan_id: c for c in AmendmentPaperCheck.objects.filter(scan__in=rows)}
    for row in rows:
        row.check_record = checks.get(row.pk)
    return rows


def counts(ballot: AmendmentBallot) -> dict:
    """How many paper ballots came back and how many wait (counts only)."""
    from governance import amendments

    with system_access("amendment paper counts"):
        received = AmendmentPaperScan.objects.filter(ballot=ballot).count()
        checked = AmendmentPaperCheck.objects.filter(scan__ballot=ballot).count()
        deadline = amendments.closes_at(ballot)
        dated = (
            AmendmentPaperScan.objects.filter(
                ballot=ballot,
                source=PaperSource.MAIL,
                added_at__gte=deadline,
                received_at__lt=deadline,
            ).count()
            if deadline
            else 0
        )
    return {
        "received": received,
        "checked": checked,
        "waiting": received - checked,
        # Added after voting closed but dated by the teller before it: the
        # board sees how many (counts only; catch-up #295 BUG-007).
        "dated_in_time": dated,
    }


def waiting_lot_ids(ballot: AmendmentBallot) -> set[int]:
    """Homes with a paper ballot waiting for the teller."""
    with system_access("amendment paper waiting homes"):
        return set(
            AmendmentPaperScan.objects.filter(ballot=ballot)
            .exclude(pk__in=AmendmentPaperCheck.objects.values("scan_id"))
            .values_list("lot_id", flat=True)
        )


def files(scan: AmendmentPaperScan) -> list:
    """The scan's files kept with it (a photo, the teller's scan, or the
    emailed files copied in), that the safety scan still allows."""
    from documents.attachments import attachments_for, current_scan
    from documents.services import scan_allows_download

    with system_access("amendment paper files"):
        return [a for a in attachments_for(scan) if scan_allows_download(current_scan(a))]


def scan_for(ballot: AmendmentBallot, scan_id: int) -> AmendmentPaperScan | None:
    with system_access("amendment paper scan"):
        return (
            AmendmentPaperScan.objects.filter(ballot=ballot, pk=scan_id)
            .select_related("lot", "reference", "email")
            .first()
        )


def owners_at(scan: AmendmentPaperScan) -> list:
    """The owners on the deed of the scan's home when it was received: the
    teller picks which of them signed."""
    from community.models import Ownership, Person

    day = timezone.localtime(scan.received_at).date()
    with system_access("amendment paper signers"):
        ids = list(
            Ownership.objects.filter(lot_id=scan.lot_id)
            .active(day)
            .values_list("person_id", flat=True)
        )
        return list(Person.objects.filter(pk__in=ids).order_by("pk"))


# --- The teller ----------------------------------------------------------------------------


def _person(user):
    from governance import elections

    return elections._person(user)


def is_teller(user, ballot: AmendmentBallot) -> bool:
    from core.preview import current_for

    if not getattr(user, "is_authenticated", False) or current_for(user) is not None:
        return False
    me = _person(user)
    return me is not None and ballot.teller_id is not None and me.pk == ballot.teller_id


def _require_teller(actor, ballot: AmendmentBallot) -> None:
    from governance import statute_rules

    if not is_teller(actor, ballot):
        raise PermissionDenied("teller only")
    why = statute_rules._not_independent(_person(actor))
    if why:
        raise PaperBallotError(why.replace("reviewer", "teller"))


def _sent_it(actor, scan: AmendmentPaperScan) -> bool:
    from comms import inbox

    if scan.source != PaperSource.EMAIL or scan.email is None:
        return False
    person = _person(actor)
    sender = inbox.normalize_address(scan.email.sender_address)
    return bool(person and sender and sender in inbox.known_addresses(person))


def waits_for_another(ballot: AmendmentBallot, person) -> bool:
    """Whether a paper ballot waits that this person can't check as the teller: their own
    home's, one they emailed (``_checkable``), or any while they have no portal login."""
    from comms import inbox
    from community.models import Ownership

    with system_access("amendment paper: the teller's own home"):
        homes = set(
            Ownership.objects.filter(person=person).active().values_list("lot_id", flat=True)
        )
        waiting = list(
            AmendmentPaperScan.objects.filter(ballot=ballot)
            .exclude(pk__in=AmendmentPaperCheck.objects.values("scan_id"))
            .select_related("email")
        )
        if waiting and not (person.user is not None and person.user.is_active):
            return True
        return any(
            scan.lot_id in homes
            or person.pk in {p.pk for p in owners_at(scan)}
            or (
                scan.source == PaperSource.EMAIL
                and scan.email is not None
                and (sender := inbox.normalize_address(scan.email.sender_address))
                and sender in inbox.known_addresses(person)
            )
            for scan in waiting
        )


def _checkable(scan: AmendmentPaperScan, actor, request=None) -> AmendmentBallot:
    from core.policy import roles_for

    with system_access("amendment paper ballot"):
        ballot = AmendmentBallot.objects.get(pk=scan.ballot_id)
    _require_teller(actor, ballot)
    me = _person(actor)
    owners_then = {p.pk for p in owners_at(scan)}
    if scan.lot_id in roles_for(actor).owned_lot_ids or (me is not None and me.pk in owners_then):
        record_event(
            "amendment.paper_check_refused",
            actor=actor,
            request=request,
            target=ballot,
            metadata={"scan_id": scan.pk, "reason": "own_home"},
        )
        raise PaperBallotError(
            "This is your own home's ballot: you can't check it. Vote online for your home "
            "instead, or ask the board to name another teller for the count."
        )
    if _sent_it(actor, scan):
        record_event(
            "amendment.paper_check_refused",
            actor=actor,
            request=request,
            target=ballot,
            metadata={"scan_id": scan.pk, "reason": "own_email"},
        )
        raise PaperBallotError("You emailed this ballot yourself, so you can't check it.")
    from governance import amendments

    if amendments.certified(ballot):
        raise PaperBallotError("The count is already certified.")
    return ballot


def _lock_unchecked(scan: AmendmentPaperScan) -> None:
    from core.locks import lock

    lock(AmendmentPaperScan, scan.pk)
    with system_access("amendment paper check lock"):
        if AmendmentPaperCheck.objects.filter(scan=scan).exists():
            raise PaperBallotError("This paper ballot has already been checked.")
        earlier = (
            AmendmentPaperScan.objects.filter(ballot_id=scan.ballot_id, lot_id=scan.lot_id)
            # The order ``scans()`` shows: two mailed the same day go by their number.
            .filter(
                Q(received_at__lt=scan.received_at)
                | Q(received_at=scan.received_at, pk__lt=scan.pk)
            )
            .exclude(pk__in=AmendmentPaperCheck.objects.values("scan_id"))
            .exists()
        )
    if earlier:
        raise PaperBallotError(
            "This home has an earlier paper ballot waiting: check that one first (the first "
            "received counts)."
        )


def _still_open(scan: AmendmentPaperScan, actor) -> None:
    """Under the ballot's lock: refuse once the count is certified, or once the board has
    named another teller."""
    from governance import amendments

    ballot = _hold_ballot(scan.ballot_id)
    _require_teller(actor, ballot)
    if amendments.certified(ballot):
        raise PaperBallotError("The count is already certified.")


def check(
    scan: AmendmentPaperScan,
    *,
    actor,
    signer_id: int | None,
    signer_name: str,
    marks: dict,
    request=None,
) -> AmendmentPaperCheck:
    """The teller records what the paper ballot shows: which owner signed,
    the name as written and each mark. Every question the home has not
    answered yet is counted, at the time the ballot was received; the rest
    is kept, not counted (first received counts). A ballot received after
    voting closed is kept, nothing counted."""
    from governance import amendments
    from governance import services as gov

    ballot = _checkable(scan, actor, request)
    _refuse_if_locked(actor, "vote")
    signer_name = single_line(signer_name or "")[:MAX_NAME]
    owners = {p.pk: p for p in owners_at(scan)}
    signer = owners.get(int(signer_id)) if str(signer_id or "").isdigit() else None
    if signer is None:
        raise PaperBallotError("Choose which owner of the home signed the ballot.")
    if not signer_name:
        raise PaperBallotError("Type the name as it is signed or printed on the ballot.")
    rows = amendments.amendments(ballot)
    read: dict[str, str] = {}
    for a in rows:
        mark = (marks.get(a.pk) or marks.get(str(a.pk)) or "").strip().lower()
        if mark not in MARKS:
            raise PaperBallotError(
                f"Say what is marked on amendment {a.position}: For, Against or blank."
            )
        read[str(a.pk)] = mark
    deadline = amendments.closes_at(ballot)
    late = deadline is None or scan.received_at >= deadline
    written, kept = [], []
    from core.locks import lock

    with transaction.atomic():
        _still_open(scan, actor)
        lock(HOME_LOCK, scan.lot_id)
        _lock_unchecked(scan)
        if not late:
            for a in rows:
                mark = read[str(a.pk)]
                if mark == BLANK:
                    continue
                vote = Vote.objects.select_for_update().get(pk=a.vote_id)
                if (
                    Ballot.objects.unscoped("paper ballot: has the home voted")
                    .filter(vote=vote, lot_id=scan.lot_id)
                    .exists()
                ):
                    kept.append(a.pk)
                    continue
                option = vote.options.get(
                    label=amendments.FOR if mark == FOR else amendments.AGAINST
                )
                ballot_row = Ballot.objects.create(
                    vote=vote,
                    option=None if vote.secret else option,
                    person=signer,
                    lot_id=scan.lot_id,
                    cast_by=actor,
                    cast_at=scan.received_at,
                )
                if vote.secret:
                    from governance import mixing

                    mixing.pool_vote_choice(vote, option.pk)
                written.append(ballot_row.pk)
        if late:
            outcome = PaperOutcome.LATE
        elif written:
            outcome = PaperOutcome.COUNTED
        else:
            outcome = PaperOutcome.KEPT
        with system_access("amendment paper check"):
            row = AmendmentPaperCheck.objects.create(
                scan=scan,
                outcome=outcome,
                checked_by=actor,
                signer=signer,
                signer_name=signer_name,
                marks=read,
                ballot_ids=written,
                not_counted=kept,
            )
    record_event(
        "amendment.paper_checked",
        actor=actor,
        request=request,
        target=ballot,
        metadata={
            "scan_id": scan.pk,
            "outcome": outcome,
            "counted": len(written),
            "not_counted": len(kept),
            "dated_by_teller_in_time": dated_in_time(scan),
        },
    )
    if written:
        gov.tell_co_owners(
            ballot, lot_id=scan.lot_id, actor=actor, paper_signer=signer, cast_at=scan.received_at
        )
    return row


def reject(scan: AmendmentPaperScan, *, actor, note: str, request=None) -> AmendmentPaperCheck:
    """Not a valid ballot (unsigned, signed by someone not on the deed,
    unreadable, not this ballot): kept, nothing counted; the home may vote
    again."""
    ballot = _checkable(scan, actor, request)
    _refuse_if_locked(actor, "vote")
    note = single_line(note or "")[:MAX_NOTE]
    if not note:
        raise PaperBallotError("Say why the ballot is not valid.")
    with transaction.atomic():
        _still_open(scan, actor)
        _lock_unchecked(scan)
        with system_access("amendment paper check"):
            row = AmendmentPaperCheck.objects.create(
                scan=scan, outcome=PaperOutcome.INVALID, checked_by=actor, note=note
            )
    record_event(
        "amendment.paper_checked",
        actor=actor,
        request=request,
        target=ballot,
        metadata={"scan_id": scan.pk, "outcome": row.outcome, "counted": 0, "not_counted": 0},
    )
    return row


def return_to_inbox(
    scan: AmendmentPaperScan, *, actor, note: str, request=None
) -> AmendmentPaperCheck:
    """An emailed scan that is not a ballot at all: back to the Inbox."""
    from comms import inbox

    ballot = _checkable(scan, actor, request)
    _refuse_if_locked(actor, "vote")
    if scan.source != PaperSource.EMAIL:
        raise PaperBallotError("Only an emailed scan goes back to the Inbox.")
    note = single_line(note or "")[:MAX_NOTE]
    if not note:
        raise PaperBallotError("Say why it goes back to the Inbox.")
    with transaction.atomic():
        _still_open(scan, actor)
        _lock_unchecked(scan)
        with system_access("amendment paper check"):
            row = AmendmentPaperCheck.objects.create(
                scan=scan, outcome=PaperOutcome.RETURNED, checked_by=actor, note=note
            )
        inbox.return_amendment_paper(scan.email, actor, ballot.pk)
    record_event(
        "amendment.paper_checked",
        actor=actor,
        request=request,
        target=ballot,
        metadata={"scan_id": scan.pk, "outcome": row.outcome, "counted": 0, "not_counted": 0},
    )
    return row


def received_day(scan: AmendmentPaperScan) -> datetime.date:
    return timezone.localtime(scan.received_at).date()
