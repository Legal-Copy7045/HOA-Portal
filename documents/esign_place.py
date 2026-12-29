"""Click where each signature goes on a PDF (D-ESIGN-PLACE, owner 2026-12-22).

Send for signature → "Where I click on the pages" keeps the form as a
``SigningDraft`` and opens a page showing the PDF. The sender clicks a place
for each signer, and sending turns the places into the signer slots' spots
(``documents.esign.send``), stamped like the presets' when they sign.

The pages are drawn by Ghostscript in the worker, never in a web request (the
rule of D-SCAN-TEXT): the page asks for one picture at a time and waits for
it. What the browser sends back is numbers only: a signer, a page, and where
on it as a share of its width and height. The server works out the points and
checks them against the PDF itself.

A draft is the sender's alone, and only while they may send."""

from __future__ import annotations

import datetime
import hashlib
import io
import json
import logging
import math

from django.db import IntegrityError, transaction
from django.utils import timezone

from audit.services import record_event
from core import policy
from documents import esign, esign_pdf
from documents.esign import SPOT_H, SPOT_W, EsignError
from documents.models import (
    Category,
    Document,
    EnvelopeKind,
    ScanResult,
    SigningDraft,
    SigningDraftPage,
    SigningOrder,
    Visibility,
)

logger = logging.getLogger(__name__)

PLACE = "place"  # the send form's choice, beside esign.SPOT_PRESETS
KEEP_DAYS = 7
# A picture not drawn after this long is asked for again (the worker restarted).
ASK_AGAIN = datetime.timedelta(minutes=2)
TRY_LATER = datetime.timedelta(seconds=10)  # after a drawing that failed in passing
FOOT = 28.0  # a signature stays above the footer stamped on every page
# Two signatures closer than this could print over each other: the largest
# picture covers about 104 of its box's 150 points, and is 20 high.
NEAR_X, NEAR_Y = 104.0, 20.0
MAX_JSON = 20_000

PROBLEMS = {
    "size": "This page is too small or too large to put a signature on.",
    "infected": "The malware scan refused this file: put this away and send a clean copy.",
    "unreadable": "This page can't be shown. Choose another page, or send the document with the "
    "signatures on the Signing Details sheet.",
}


# --- The draft ----------------------------------------------------------------------------


def start(
    *,
    actor,
    title: str,
    kind: str,
    lines: list[str],
    document: Document | None = None,
    file=None,
    category: str = Category.OTHER,
    order: str = SigningOrder.ANY,
    due_on: datetime.date | None = None,
    message: str = "",
    share_with_owners: bool = False,
    letter_version=None,
    request=None,
) -> SigningDraft:
    """Keep what the send form says and go on to the pages. An upload is
    filed in the library now, board only, exactly as sending would. ``letter_version``:
    the uploaded board letter this is the signing of (D-ONE-PATH)."""
    from documents import services

    policy.require(actor, "esign.send")
    title = " ".join((title or "").split())[:200]
    if kind not in EnvelopeKind.values or order not in SigningOrder.values:
        raise EsignError("Choose what type of document this is and the signing order.")
    if due_on is not None and due_on < timezone.localdate():
        raise EsignError("The due date is in the past.")
    if (document is None) == (file is None):
        raise EsignError("Choose a document from the library or upload a PDF.")
    lines = [line for line in lines if line]
    signers, warnings = esign.resolve(esign.parse_lines(lines))
    if not signers:
        raise EsignError(
            "Nobody would be asked to sign: " + (" ".join(warnings) or "add a signer.")
        )
    pages = 0
    if file is not None:
        pages = esign.check_file(file)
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
    elif not Document.objects.for_user(actor).filter(pk=document.pk).exists():
        raise EsignError("That document is not in the library.")
    document.refresh_from_db()
    version = document.current_version
    if version is None:
        raise EsignError("That document has no file yet.")
    if letter_version is not None and version.pk != letter_version.uploaded_id:
        raise EsignError(
            "The library has a newer version of this letter's PDF than the one the board agreed: "
            "upload the changed PDF on the letter, so the board agrees it."
        )
    if not pages:
        # A new upload may still wait for its malware scan: its pages are drawn
        # once it passed, and ``send`` refuses it until then.
        _data, pages = esign._sendable(version)
    with transaction.atomic():
        draft = SigningDraft.objects.create(
            document=document,
            version=version,
            pages=pages,
            title=title or document.title,
            kind=kind,
            order=order,
            due_on=due_on,
            message=(message or "").strip()[:2000],
            share_with_owners=bool(share_with_owners),
            lines=lines,
            letter_version=letter_version,
            created_by=actor,
        )
        record_event(
            "esign.placing_started",
            actor=actor,
            request=request,
            target=document,
            metadata={"draft_id": draft.pk, "document_id": document.pk},
        )
        # Signatures are nearly always on the last page: the page opens there.
        ask_page(draft, pages)
    return draft


def drafts(user):
    """The user's own documents still being prepared."""
    if not policy.can(user, "esign.send"):
        return SigningDraft.objects.none()
    return SigningDraft.objects.filter(
        created_by=user, document__in=Document.objects.for_user(user)
    ).select_related("document", "version")


def discard(draft: SigningDraft, *, actor, request=None) -> bool:
    """Put the draft away; False when it was already sent or put away."""
    policy.require(actor, "esign.send")
    with transaction.atomic():
        # The draft before its pages, as ``send`` locks them.
        mine = SigningDraft.objects.select_for_update().filter(pk=draft.pk, created_by=actor)
        gone = mine.first()
        if gone is not None:
            gone.delete()
            record_event(
                "esign.placing_dropped",
                actor=actor,
                request=request,
                target=draft.document,
                metadata={"draft_id": draft.pk},
            )
    return gone is not None


def purge(now=None) -> int:
    """Delete drafts nobody came back to, with their page pictures."""
    old = (now or timezone.now()) - datetime.timedelta(days=KEEP_DAYS)
    with transaction.atomic():
        # One being sent this moment is left alone.
        rows = SigningDraft.objects.select_for_update(skip_locked=True).filter(created_at__lt=old)
        ids = [row.pk for row in rows]
        SigningDraft.objects.filter(pk__in=ids).delete()
    return len(ids)


# --- The pages' pictures ------------------------------------------------------------------


def ask_page(draft: SigningDraft, number: int) -> SigningDraftPage:
    """The picture of one page, asked from the worker the first time (and
    again when it never came, or a while after a drawing that failed: the
    worker may only have been short of memory)."""
    from documents.tasks import draw_signing_page

    if not 1 <= number <= draft.pages:
        raise EsignError("The document does not have that page.")
    now = timezone.now()
    try:
        page, new = SigningDraftPage.objects.get_or_create(
            draft=draft, number=number, defaults={"asked_at": now}
        )
    except IntegrityError as exc:  # sent or put away this moment
        raise EsignError("This was already sent or put away.") from exc
    failed = page.problem not in ("", "unreadable")
    if not new and not page.png and not failed and page.asked_at < now - ASK_AGAIN:
        # Only one of several requests at once asks again.
        new = bool(
            SigningDraftPage.objects.filter(pk=page.pk, asked_at=page.asked_at).update(
                asked_at=now, problem=""
            )
        )
        if new:
            page.problem = ""
    if new:
        transaction.on_commit(lambda: draw_signing_page.defer(page_id=page.pk))
    return page


def draw(page_id: int, *, image=None) -> str:
    """The worker's job: one page's picture. ``image`` replaces Ghostscript
    in tests."""
    page = (
        SigningDraftPage.objects.select_related("draft__version")
        .filter(pk=page_id, problem="")
        .first()
    )
    if page is None or page.png:
        return "nothing to draw"
    from documents import services

    rows = SigningDraftPage.objects.filter(pk=page.pk, png=b"")  # never over a drawn picture
    # What may pass (a scan still waiting, the file store, a busy worker) is
    # tried again when the page asks next, a little later.
    later = timezone.now() - ASK_AGAIN + TRY_LATER
    if _infected(page.draft.version):
        rows.update(problem="infected")
        return "infected"
    if not services.downloadable(page.draft.version):
        rows.update(asked_at=later)
        return "try later"
    png, width, height, problem = b"", 0.0, 0.0, ""
    try:
        data, _pages = esign._sendable(page.draft.version)
        width, height = esign_pdf.page_size(data, page.number)
        if not _fits(width, height):
            problem = "size"
        else:
            png = _picture(data, page.number, width, height, image) or b""
            problem = "" if png else "unreadable"
    except (EsignError, esign_pdf.PdfProblem):
        problem = "unreadable"
    except Exception as exc:  # the type only, never content
        logger.warning("esign page not drawn", extra={"exc_type": type(exc).__name__})
        rows.update(asked_at=later)
        return "try later"
    rows.update(png=png, width=width, height=height, problem=problem)
    return problem or "drawn"


def _infected(version) -> bool:
    """A scan that was still waiting when the draft was made found something."""
    latest = version.scans.first()
    return latest is not None and latest.result == ScanResult.INFECTED


def _fits(width: float, height: float) -> bool:
    most = esign_pdf.MAX_SIDE
    return SPOT_W + 10 <= width <= most and FOOT + SPOT_H + 10 <= height <= most


def _picture(data: bytes, number: int, width: float, height: float, image) -> bytes | None:
    """The page's picture, only when it has the shape the portal reads for
    that page: a place clicked on any other picture would print elsewhere."""
    from PIL import Image

    from community import scantext

    png = image(data, number) if image else scantext.page_image(data, number, as_seen=True)
    if not png:
        return None
    with Image.open(io.BytesIO(png)) as opened:
        w_px, h_px = opened.size
    scale = scantext.IMAGE_DPI / 72
    if abs(w_px - width * scale) > 3 or abs(h_px - height * scale) > 3:
        return None
    return png


# --- Sending ------------------------------------------------------------------------------


def signers_now(draft: SigningDraft):
    """(signers, warnings, seen): who the draft's lines name today, and a
    code for exactly that list, sent back by the page so nobody is asked to
    sign whom the sender did not see on it."""
    signers, warnings = esign.resolve(esign.parse_lines(draft.lines))
    told = json.dumps([[s.person.pk, s.office] for s in signers] + [warnings])
    return signers, warnings, hashlib.sha256(told.encode()).hexdigest()


def read_places(raw: str) -> dict[int, tuple[int, float, float]]:
    """The page's JSON ``[{"person": 12, "page": 3, "x": 0.1, "y": 0.8}, ...]``
    as ``{person: (page, x, y)}``; x and y are the left end and the foot of
    the signature as shares of the page, from its top left corner."""
    bad = EsignError("The places could not be read: place the signatures again.")
    if not raw:
        return {}
    if len(raw) > MAX_JSON:
        raise bad
    try:
        rows = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise bad from exc
    if not isinstance(rows, list) or len(rows) > esign.MAX_SIGNERS:
        raise bad
    out: dict[int, tuple[int, float, float]] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise bad
        person, page, x, y = (row.get(k) for k in ("person", "page", "x", "y"))
        if type(person) is not int or type(page) is not int or person in out:
            raise bad
        if any(type(v) not in (int, float) or not 0 <= v <= 1 for v in (x, y)):
            raise bad
        out[person] = (page, float(x), float(y))
    return out


def _inside(page: int, left: float, foot: float, width: float, height: float) -> tuple:
    left = min(max(left, 0.0), width - SPOT_W)
    return (page, left, min(max(foot, FOOT), height - SPOT_H), SPOT_W, SPOT_H)


def _on_top(a: tuple, b: tuple) -> bool:
    return a[0] == b[0] and math.fabs(a[1] - b[1]) < NEAR_X and math.fabs(a[2] - b[2]) < NEAR_Y


def carried(envelope, places: list, data: bytes, pages: int) -> list:
    """The signers' ``places`` on a changed document (``esign.new_version``):
    a preset is worked out again on the new last page, clicked ones stay on
    their own page. One whose page is gone, too small, or already has a
    signature there goes to the certificate page only."""
    if envelope.spot_choice and envelope.spot_choice != PLACE:
        try:
            places = esign.spots_for_preset(data, envelope.spot_choice, len(places))
        except EsignError:  # the new last page is too large
            return [None] * len(places)
    elif not envelope.spot_choice:
        places = [esign._carried(p, envelope.original_pages, pages) for p in places]
    out: list = []
    for place in places:
        spot = None
        if place is not None and place[0] <= pages:
            page, left, foot, _w, _h = place
            try:
                width, height = esign_pdf.page_size(data, page)
            except esign_pdf.PdfProblem as exc:
                raise EsignError(str(exc)) from exc
            if _fits(width, height):
                spot = _inside(page, left, foot, width, height)
                if any(other and _on_top(spot, other) for other in out):
                    spot = None
        out.append(spot)
    return out


def spots(data: bytes, pages: int, signers: list, places: dict) -> list:
    """One spot (or None) per signer for ``esign.send``, kept inside the page
    and above its footer; refuses two signatures printed over each other."""
    sizes: dict[int, tuple[float, float]] = {}
    out: list = []
    taken: list[tuple[str, tuple]] = []
    for s in signers:
        place = places.get(s.person.pk)
        if place is None:
            out.append(None)
            continue
        page, x, y = place
        if not 1 <= page <= pages:
            raise EsignError("A signature place is on a page the document does not have.")
        if page not in sizes:
            try:
                sizes[page] = esign_pdf.page_size(data, page)
            except esign_pdf.PdfProblem as exc:
                raise EsignError(str(exc)) from exc
        width, height = sizes[page]
        if not _fits(width, height):
            raise EsignError(f"Page {page}: {PROBLEMS['size']}")
        spot = _inside(page, x * width, (1 - y) * height, width, height)
        for name, other in taken:
            if _on_top(spot, other):
                raise EsignError(
                    f"On page {page} the signatures of {name} and {s.person.display_name} are on "
                    "top of each other: move one."
                )
        taken.append((s.person.display_name, spot))
        out.append(spot)
    return out


def send(draft: SigningDraft, *, actor, places: str, seen: str, request=None):
    """Send the draft with its signatures placed; the draft ends with it."""
    from documents import board_letters

    policy.require(actor, "esign.send")
    chosen = read_places(places)
    own = board_letters.before_placed(draft, actor=actor, request=request)
    with transaction.atomic():
        # Pressed twice, it is sent once.
        draft = (
            SigningDraft.objects.select_for_update(of=("self",))
            .select_related("document", "version")
            .filter(pk=draft.pk, created_by=actor)
            .first()
        )
        if draft is None:
            raise EsignError("This was already sent or put away.")
        if _infected(draft.version):
            raise EsignError(PROBLEMS["infected"])
        if draft.document.archived:
            raise EsignError("The document was archived since: put this away.")
        if draft.due_on is not None and draft.due_on < timezone.localdate():
            raise EsignError(
                "The due date passed before this was sent: put it away and send the document "
                "again with a new date."
            )
        signers, _warnings, now = signers_now(draft)
        if seen != now:
            raise EsignError(
                "The signers changed since this page was opened. Check the list, then send."
            )
        data, pages = esign._sendable(draft.version)
        where = spots(data, pages, signers, chosen)
        if not any(where):
            raise EsignError("Click on a page to place at least one signature.")
        envelope = esign.send(
            actor=actor,
            title=draft.title,
            kind=draft.kind,
            signers=signers,
            document=draft.document,
            order=draft.order,
            due_on=draft.due_on,
            message=draft.message,
            share_with_owners=draft.share_with_owners,
            spots=where,
            spot_preset=PLACE,
            expected_version=draft.version_id,
            request=request,
        )
        try:
            if draft.letter_version is not None:  # D-ONE-PATH
                board_letters.placed(
                    draft.letter_version, envelope, own=own, actor=actor, request=request
                )
        except board_letters.LetterError as exc:
            raise EsignError(str(exc)) from exc
        draft.delete()
    return envelope
