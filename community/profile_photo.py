"""Profile photo (owner 2026-12-08, 0.88.0: "this can be used in the community
directory").

Each person sets only their own photo (``set_photo`` / ``remove_photo``, the
actor's own ``ContactProfile``). The upload goes through the portal's checks:
type and size (``documents.validation.take_upload``, JPEG, PNG, HEIC or WebP, at most
5 MB), the malware scan before anything decodes it (the same gate as the
sign-in background, D87), then Pillow re-encodes it as a square JPEG of at
most 512 px, so no EXIF, GPS or trailing data survives. It is stored
privately (``photos/<random>``); replacing or removing it deletes the stored
file (a photo is personal data, not a record the portal must keep).

Who sees it (``can_view``): the person themselves; and, while the person is a
current owner listed in the owner directory with "Also show my photo" ticked
(``directory_show_photo``, off by default for everyone), whoever may see the
directory (``directory.view``), while the Owner directory feature is on.
Anyone else gets 404. Never in emails, the
data export (only whether one is set) or the test box (maskcopy CLEAR).
Audit: ``profile.photo_set`` / ``profile.photo_removed`` with the person's id
only."""

from __future__ import annotations

import io
import logging

from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone

from community.models import ContactProfile, Ownership, Person
from core import policy
from core.scoping import system_access

logger = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_PIXELS = 25_000_000  # decompression-bomb guard, checked before decoding (0.88.0 review)
SIDE = 512


class PhotoError(ValueError):
    pass


def _person_of(user) -> Person:
    with system_access("profile photo: the actor's own person"):
        person = Person.objects.filter(user=user, merged_into__isnull=True).first()
    if person is None:
        raise PhotoError("Your login isn't linked to a person record yet. Ask a board member.")
    return person


def scan(fileobj):  # a seam for tests, like community.branding.scan
    from documents.scanning import scan as run

    return run(fileobj)


def _scan_gate(uploaded) -> None:
    from documents.models import ScanResult
    from documents.services import scan_allows_download

    uploaded.seek(0)
    result, _scanner = scan(uploaded)
    uploaded.seek(0)
    if result == ScanResult.INFECTED:
        raise PhotoError("The picture was flagged by the malware scanner and was not used.")
    if not scan_allows_download(result):
        raise PhotoError(
            "The picture could not be checked for malware just now. Try again in a few minutes."
        )


def _square_jpeg(uploaded) -> bytes:
    """Re-encode as a square JPEG. 0.88.0 review: the pixel cap is checked
    on the header, right after opening and before anything is decoded
    (C-F1; Pillow's global limit is left alone), a JPEG is decoded already
    scaled down (``draft``), and a phone's multi-picture JPEG (Pillow's
    "MPO", Android and Samsung cameras) is a JPEG (B7)."""
    from PIL import Image, ImageOps

    try:
        uploaded.seek(0)
        with Image.open(uploaded) as img:
            if img.format not in ("JPEG", "MPO", "PNG"):
                raise PhotoError("Use a JPEG or PNG picture.")
            width, height = img.size
            if width * height > MAX_PIXELS:
                raise PhotoError(
                    "That picture is too large (more than 25 megapixels). Use a smaller copy of it."
                )
            if img.format in ("JPEG", "MPO"):
                img.draft("RGB", (SIDE, SIDE))
            img.load()
            img = ImageOps.exif_transpose(img)
            img = ImageOps.fit(img.convert("RGB"), (min(SIDE, min(img.size)),) * 2)
            out = io.BytesIO()
            img.save(out, "JPEG", quality=85, optimize=True)
            return out.getvalue()
    except PhotoError:
        raise
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise PhotoError(
            "That picture could not be read. Try a JPEG, PNG, HEIC or WebP photo."
        ) from exc


def _delete_file(name: str) -> None:
    if not name:
        return
    from django.core.files.storage import default_storage

    try:
        default_storage.delete(name)
    except FileNotFoundError:
        return  # gone already: nothing to keep
    except Exception as exc:  # the file store didn't answer: the worker tries again (#481)
        from community.tasks import delete_photo_file

        logger.warning("profile_photo.not_deleted", extra={"exc_type": type(exc).__name__})
        delete_photo_file.defer(name=name)


def set_photo(uploaded, *, actor, request=None) -> ContactProfile:
    """The actor's own photo, replacing any earlier one (its file deleted)."""
    from community.services import _audit, _refuse_read_only
    from documents.validation import UploadRejected, take_upload

    _refuse_read_only(actor)
    person = _person_of(actor)
    if uploaded is None:
        raise PhotoError("Choose a picture.")
    if uploaded.size > MAX_UPLOAD_BYTES:
        raise PhotoError(f"Pictures must be {MAX_UPLOAD_BYTES // (1024 * 1024)} MB or smaller.")
    try:
        uploaded, _kind = take_upload(uploaded, allowed={"jpg", "jpeg", "png"})
    except UploadRejected as exc:
        raise PhotoError(str(exc)) from exc
    _scan_gate(uploaded)
    data = _square_jpeg(uploaded)
    with transaction.atomic(), system_access("profile photo: own profile"):
        profile, _ = ContactProfile.objects.select_for_update().get_or_create(person=person)
        old = profile.photo.name
        profile.photo.save("photo.jpg", ContentFile(data), save=False)
        profile.photo_updated_at = timezone.now()
        profile.save(update_fields=["photo", "photo_updated_at"])
        _audit(
            "profile.photo_set",
            actor=actor,
            request=request,
            target=profile,
            metadata={"person_id": person.pk},
        )
        transaction.on_commit(lambda: _delete_file(old))
    return profile


def remove_photo(*, actor, request=None) -> None:
    """The actor's own photo removed; the stored file is deleted."""
    from community.services import _audit, _refuse_read_only

    _refuse_read_only(actor)
    person = _person_of(actor)
    with transaction.atomic(), system_access("profile photo: own profile"):
        profile = ContactProfile.objects.select_for_update().filter(person=person).first()
        if profile is None or not profile.photo:
            raise PhotoError("There is no photo to remove.")
        old = profile.photo.name
        profile.photo = ""
        profile.photo_updated_at = timezone.now()
        profile.save(update_fields=["photo", "photo_updated_at"])
        _audit(
            "profile.photo_removed",
            actor=actor,
            request=request,
            target=profile,
            metadata={"person_id": person.pk},
        )
        transaction.on_commit(lambda: _delete_file(old))


def delete_after_commit(name: str) -> None:
    """The stored file of a photo already taken off its profile."""
    transaction.on_commit(lambda: _delete_file(name))


def _profile(person_id: int) -> ContactProfile | None:
    with system_access("profile photo: whose photo"):
        return ContactProfile.objects.filter(person_id=person_id).first()


def in_directory_with_photo(person_id: int) -> bool:
    """Listed in the owner directory (a current owner who opted in) with
    "Also show my photo" ticked."""
    profile = _profile(person_id)
    if profile is None or not profile.photo or not profile.directory_show_photo:
        return False
    with system_access("profile photo: a current owner"):
        if profile.in_directory and Ownership.objects.active().filter(person_id=person_id).exists():
            return True
        # A resident not on the deed who chose to show on their home's card
        # (owner 2026-12-14).
        if not profile.resident_in_directory:
            return False
        from community.models import AccountContact, ContactKind, open_account_q

        return (
            AccountContact.objects.active()
            .filter(
                open_account_q(),
                person_id=person_id,
                kind__in=(ContactKind.AUTHORIZED, ContactKind.TENANT),
            )
            .exists()
        )


def can_view(viewer, person_id: int) -> bool:
    """The person themselves, or a directory viewer while the person shows
    their photo in the directory."""
    if viewer is None or not getattr(viewer, "is_authenticated", False):
        return False
    if policy.roles_for(viewer).person_id == person_id:
        return True
    # 0.88.0 review (C-F2): only while the owner directory is switched on.
    # The address itself is not one of the feature's pages: the person's own
    # photo (My profile) is served from it whether or not the directory is on.
    from core import features

    if not features.enabled("directory"):
        return False
    return policy.can(viewer, "directory.view") and in_directory_with_photo(person_id)


def photo_of(person_id: int) -> ContactProfile | None:
    """The profile holding a photo, or None (the caller checked can_view)."""
    profile = _profile(person_id)
    return profile if profile is not None and profile.photo else None


def initials(name: str) -> str:
    """Up to two initials for the circle when there is no photo."""
    words = [w for w in (name or "").replace("[", " ").split() if w[:1].isalpha()]
    if not words:
        return "?"
    letters = words[0][0] + (words[-1][0] if len(words) > 1 else "")
    return letters.upper()
