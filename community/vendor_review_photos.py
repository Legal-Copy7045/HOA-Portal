"""Photos on community vendor reviews (D140, added at the owner's request).

Every photo follows the upload rules (docs/claude/security.md): the type is
read from the file's content (never its name), the size is limited before
anything is buffered (the 10 MB cap), the original passes the malware scan
before it is decoded, it is **re-encoded here** (orientation applied, every
byte of metadata dropped: EXIF GPS, camera, date, device), resized and kept
only as two private JPEGs (the optimised full size and a thumbnail), scanned
again as stored, and streamed through the app after the same permission check
as the review. The original is never stored.

A photo waits for a board member's decision on its own (``decide_photo``);
a declined photo is kept for the record and never shown; a review that is
withdrawn, declined or hidden shows no photos.
"""

from __future__ import annotations

import io

from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.urls import reverse

from audit.services import record_event
from community import rules
from community.models import PhotoDecision, ReviewPhoto, VendorReview
from community.models_vendor_reviews import (
    DECISION_REASON_MAX,
    MAX_PHOTOS,
    MAX_PHOTOS_EVER,
    PHOTO_MAX_BYTES,
    PHOTO_MAX_PIXELS,
    THUMB_SIDE,
)
from community.vendor_reviews import ReviewError, _one_line, notify_writer
from core import conflicts, policy
from core.scoping import internal, system_access
from documents import attachments
from documents.models import ScanResult
from documents.services import DocumentError, scan_allows_download

State = ReviewPhoto.State
FULL, THUMB = "full", "thumb"
DEFAULT_MAX_SIDE = 1600
DEFAULT_QUALITY = 80
# Content brands of HEIC/HEIF files (ISO base media "ftyp" box).
_HEIF_BRANDS = {b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1"}


class PhotoError(ReviewError):
    """A refusal whose message is safe to show."""


# --- Content type, decoding, re-encoding --------------------------------------------------


def sniff(head: bytes) -> str:
    """The kind of picture by its first bytes: jpeg, png, heic or ''."""
    if head.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head[4:8] == b"ftyp" and head[8:12] in _HEIF_BRANDS:
        return "heic"
    return ""


def _heif_ready() -> bool:
    try:
        import pillow_heif

        pillow_heif.register_heif_opener()
    except ImportError:
        return False
    return True


def max_side() -> int:
    return int(rules.rule("vendor_reviews.photo_max_side") or DEFAULT_MAX_SIDE)


def quality() -> int:
    return int(rules.rule("vendor_reviews.photo_quality") or DEFAULT_QUALITY)


def _jpeg(img, side: int, q: int) -> tuple[bytes, int, int]:
    from PIL import Image

    img = img.copy()
    if max(img.size) > side:  # never upscale
        img.thumbnail((side, side), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    # A fresh file: no EXIF (GPS, camera, date), no ICC profile, no comments,
    # no trailing data from the original.
    img.save(out, "JPEG", quality=q, optimize=True, progressive=True)
    return out.getvalue(), img.width, img.height


def reencode(data: bytes, *, side: int | None = None, q: int | None = None) -> dict:
    """The optimised full-size JPEG and the thumbnail made from picture bytes:
    ``{"full": bytes, "thumb": bytes, "width", "height"}``. Raises PhotoError
    with a plain message for anything that is not a readable JPEG, PNG or HEIC
    picture or is too large to decode safely."""
    from PIL import Image, ImageOps

    side = side or max_side()
    q = q or quality()
    kind = sniff(data[:16])
    if not kind:
        raise PhotoError("Use a JPEG, PNG or HEIC photo. This file is not one.")
    if kind == "heic" and not _heif_ready():
        raise PhotoError("HEIC photos cannot be read here yet. Please use a JPEG or PNG photo.")
    Image.MAX_IMAGE_PIXELS = PHOTO_MAX_PIXELS * 2  # Pillow's own guard, a backstop
    try:
        with Image.open(io.BytesIO(data)) as img:
            if (img.format or "").upper() not in {"JPEG", "PNG", "HEIF"}:
                raise PhotoError("Use a JPEG, PNG or HEIC photo. This file is not one.")
            # The size comes from the header: refuse a bomb before decoding.
            if img.width * img.height > PHOTO_MAX_PIXELS:
                raise PhotoError(
                    "That photo is too large to process (over 40 megapixels). "
                    "Please send a smaller version."
                )
            img.load()
            img = ImageOps.exif_transpose(img)  # keep the orientation, drop the tag
            if img.mode in ("RGBA", "LA", "P") or "transparency" in img.info:
                rgba = img.convert("RGBA")
                flat = Image.new("RGB", rgba.size, (255, 255, 255))  # onto white
                flat.paste(rgba, mask=rgba.getchannel("A"))
                img = flat
            else:
                img = img.convert("RGB")
            full, width, height = _jpeg(img, side, q)
            thumb, _w, _h = _jpeg(img, THUMB_SIDE, q)
    except PhotoError:
        raise
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise PhotoError(
            "That photo could not be read. Try another JPEG, PNG or HEIC photo."
        ) from exc
    return {"full": full, "thumb": thumb, "width": width, "height": height}


def _scan_original(data: bytes) -> None:
    """The original passes the malware scan before Pillow decodes it."""
    from documents.scanning import scan

    outcome = scan(io.BytesIO(data))
    result = outcome[0]
    if result == ScanResult.INFECTED:
        raise PhotoError("The photo was flagged by the malware scanner and was not stored.")
    if not scan_allows_download(result):
        raise PhotoError(
            "The photo could not be checked for malware just now. Try again in a few minutes."
        )


# --- Who may do what ------------------------------------------------------------------------


def photo_count(review: VendorReview) -> int:
    """Photos showing or waiting (declined and removed ones do not count)."""
    return (
        ReviewPhoto.objects.unscoped("photo count")
        .filter(review=review, state__in=[State.PENDING, State.APPROVED])
        .count()
    )


def room_left(review: VendorReview) -> int:
    return max(0, MAX_PHOTOS - photo_count(review))


@internal("vendor review photos: service")
def add_photo(*, actor, review: VendorReview, uploaded, caption: str = "", request=None):
    """The writer adds one photo to their own review; it waits for the board."""
    policy.require(actor, "vendor_review.write")
    with transaction.atomic():
        review = VendorReview.objects.unscoped("add a photo").select_for_update().get(pk=review.pk)
        if review.author_id != actor.pk:
            raise PermissionDenied("not your review")
        if review.state not in (VendorReview.State.PENDING, VendorReview.State.APPROVED):
            raise PhotoError("Photos can be added to a review that is showing or waiting.")
        total = ReviewPhoto.objects.unscoped("photo count").filter(review=review).count()
        if photo_count(review) >= MAX_PHOTOS:
            raise PhotoError(f"A review can have {MAX_PHOTOS} photos at most.")
        if total >= MAX_PHOTOS_EVER:
            raise PhotoError("This review has had too many photos added already.")
        size = getattr(uploaded, "size", 0) or 0
        if size == 0:
            raise PhotoError("The photo is empty.")
        if size > PHOTO_MAX_BYTES:
            raise PhotoError(f"Photos must be {PHOTO_MAX_BYTES // (1024 * 1024)} MB or smaller.")
        uploaded.seek(0)
        data = uploaded.read(PHOTO_MAX_BYTES + 1)
        if len(data) > PHOTO_MAX_BYTES:
            raise PhotoError(f"Photos must be {PHOTO_MAX_BYTES // (1024 * 1024)} MB or smaller.")
        _scan_original(data)
        made = reencode(data)
        del data  # the original is never kept
        photo = ReviewPhoto.objects.create(
            review=review,
            caption=_one_line(caption, 120),
            width=made["width"],
            height=made["height"],
        )
        try:
            for label in (FULL, THUMB):
                file = SimpleUploadedFile(
                    f"photo-{label}.jpg", made[label], content_type="image/jpeg"
                )
                attachments.attach(photo, file, actor=actor, label=label, allowed={"jpg"})
        except DocumentError as exc:
            raise PhotoError(str(exc)) from exc
        record_event(
            "vendor_review.photo_added",
            actor=actor,
            request=request,
            target=review,
            metadata={"review_id": review.pk, "photo_id": photo.pk},
        )
    return photo


@internal("vendor review photos: service")
def remove_photo(*, actor, photo: ReviewPhoto, request=None) -> None:
    """The writer takes one of their photos off (the files are kept)."""
    policy.require(actor, "vendor_review.view")
    with transaction.atomic():
        photo = ReviewPhoto.objects.unscoped("remove a photo").select_for_update().get(pk=photo.pk)
        if photo.review.author_id != actor.pk:
            raise PermissionDenied("not your photo")
        if photo.state == State.REMOVED:
            raise PhotoError("This photo is already removed.")
        photo.state = State.REMOVED
        photo.save(update_fields=["state"])
        record_event(
            "vendor_review.photo_removed",
            actor=actor,
            request=request,
            target=photo.review,
            metadata={"review_id": photo.review_id, "photo_id": photo.pk},
        )


def decide_photo(*, actor, photo: ReviewPhoto, approve: bool, reason: str = "", request=None):
    """Approve or decline one photo (a decline needs a reason the writer sees);
    the rest of the review is decided separately. Never one's own household's."""
    policy.require(actor, "vendor_review.moderate")
    with system_access("vendor review photos: moderate"):
        review = VendorReview.objects.get(pk=photo.review_id)
    conflicts.refuse(actor, review, area="vendor_review", action="photo", request=request)
    with transaction.atomic():
        return _decide_photo(actor, photo, approve, reason, request)


@internal("vendor review photos: service")
def _decide_photo(actor, photo, approve, reason, request):
    photo = ReviewPhoto.objects.unscoped("moderate a photo").select_for_update().get(pk=photo.pk)
    if photo.state != State.PENDING:
        raise PhotoError("This photo is not waiting for a decision.")
    reason = _one_line(reason, DECISION_REASON_MAX)
    if not approve and not reason:
        raise PhotoError("Say why the photo is declined: the writer is shown the reason.")
    outcome = "approved" if approve else "declined"
    PhotoDecision.objects.create(
        photo=photo, outcome=outcome, reason="" if approve else reason, by=actor
    )
    photo.state = State.APPROVED if approve else State.DECLINED
    photo.save(update_fields=["state"])
    record_event(
        "vendor_review.photo_decided",
        actor=actor,
        request=request,
        target=photo.review,
        metadata={"review_id": photo.review_id, "photo_id": photo.pk, "outcome": outcome},
    )
    if not approve:
        notify_writer(
            photo.review,
            "A photo on your review was declined",
            f"A photo on your review of {photo.review.vendor.name} was not approved. "
            "Open My reviews to see the board's reason.",
        )
    return photo


# --- Reading ---------------------------------------------------------------------------------


def file_of(photo: ReviewPhoto, label: str):
    """The stored attachment (full or thumb) of a photo, or None."""
    return attachments.attachments_for(photo).filter(label=label).order_by("-uploaded_at").first()


def available(photo: ReviewPhoto, label: str = FULL) -> bool:
    """The file exists and passes the scan rule (nothing is shown unscanned)."""
    att = file_of(photo, label)
    return att is not None and scan_allows_download(attachments.current_scan(att))


def photos_of(review: VendorReview, user) -> list[dict]:
    """The photos of one review this person may read, with whether each file is
    ready (scanned clean) and the board's reason for a decline."""
    out = []
    for photo in (
        ReviewPhoto.objects.for_user(user).filter(review=review).exclude(state=State.REMOVED)
    ):
        decision = PhotoDecision.objects.unscoped("photo decision").filter(photo=photo).first()
        out.append(
            {
                "photo": photo,
                "ready": available(photo) and available(photo, THUMB),
                # A page that fits the photo to the screen (WP-001); the
                # picture itself is the address without ?view.
                "url": reverse("vendor_review_photo", args=[photo.pk]) + "?view=page",
                "thumb_url": reverse("vendor_review_photo", args=[photo.pk]) + "?view=thumb",
                "reason": decision.reason if decision else "",
            }
        )
    return out


def shown_photos(review: VendorReview, user) -> list[dict]:
    """What the vendor page shows: approved photos of an approved review whose
    files are ready."""
    if review.state != VendorReview.State.APPROVED:
        return []
    return [
        row
        for row in photos_of(review, user)
        if row["photo"].state == State.APPROVED and row["ready"]
    ]


def pending_photos(review: VendorReview, user) -> list[dict]:
    return [r for r in photos_of(review, user) if r["photo"].state == State.PENDING]


def readable(photo: ReviewPhoto, user) -> bool:
    """May this person be sent the file now: the photo is in their scope and
    its review still shows (approved) or it is theirs or the board's."""
    return ReviewPhoto.objects.for_user(user).filter(pk=photo.pk).exists()
