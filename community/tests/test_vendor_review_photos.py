"""Photos on community vendor reviews (D140, the owner's request of 2026-11-29):
re-encoded on the way in (no metadata, bounded size, JPEG only), private,
scanned, moderated one by one, shown only with an approved review."""

from __future__ import annotations

import io

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from community import services
from community import vendor_review_photos as photos
from community import vendor_reviews as svc
from community.models import (
    PhotoDecision,
    ReviewPhoto,
    Role,
    VendorTrade,
)
from community.tests.factories import LotFactory, make_member
from core.models import FeatureSetting
from core.policy import SYSTEM
from core.scoping import system_access
from documents import attachments
from documents.models import Attachment, AttachmentScan, ScanResult
from documents.scanning import ScanOutcome

pytestmark = pytest.mark.django_db

TODAY = timezone.localdate()  # the clock stays on this day (conftest)
WORK = {
    "rating": 5,
    "work_kind": "Replaced a water heater",
    "worked_on": TODAY.replace(day=1),
    "cost_band": "",
    "text": "They came on time, explained everything and cleaned up afterwards.",
    "hire_again": True,
}


# --- Fictional pictures (generated, no real places) ---


def _image(size=(800, 600), mode="RGB", color=(40, 120, 200)):
    from PIL import Image

    return Image.new(mode, size, color)


def _bytes(img, fmt="JPEG", **kwargs) -> bytes:
    out = io.BytesIO()
    img.save(out, fmt, **kwargs)
    return out.getvalue()


def _gps_jpeg(size=(1200, 800), orientation=None) -> bytes:
    from PIL import Image

    exif = Image.Exif()
    exif[0x010F] = "FictionalCam"
    exif[0x0110] = "Model Zero"
    exif[0x0132] = "2026:01:01 10:00:00"
    if orientation:
        exif[0x0112] = orientation
    exif[0x8825] = {1: "N", 2: (40.0, 45.0, 0.0), 3: "W", 4: (75.0, 10.0, 0.0)}
    return _bytes(_image(size), "JPEG", exif=exif)


def _smooth_photo(size=(3000, 2000)) -> bytes:
    """A photo-like picture: smooth shading plus a little noise."""
    from PIL import Image, ImageFilter

    img = Image.effect_noise(size, 12).convert("RGB")
    img = Image.blend(img, Image.linear_gradient("L").resize(size).convert("RGB"), 0.8)
    return _bytes(img.filter(ImageFilter.GaussianBlur(1)), "JPEG", quality=92)


def _upload(data: bytes, name="photo.jpg") -> SimpleUploadedFile:
    return SimpleUploadedFile(name, data, content_type="image/jpeg")


def _metadata_free(data: bytes) -> bool:
    from PIL import Image

    with Image.open(io.BytesIO(data)) as img:
        return (
            not dict(img.getexif())
            and not img.getexif().get_ifd(0x8825)
            and not img.info.get("icc_profile")
            and b"Exif" not in data
            and b"FictionalCam" not in data
        )


# --- The world ---


@pytest.fixture
def w():
    FeatureSetting.objects.create(key="vendor_reviews", enabled=True)
    svc.ensure_default_trades()  # a flushed test database loses the migration's rows
    lot_a, lot_b, lot_board = LotFactory(), LotFactory(), LotFactory()
    return {
        "lot_a": lot_a,
        "owner_a": make_member(lots=[lot_a]),
        "owner_b": make_member(lots=[lot_b]),
        "board": make_member(board=True, lots=[lot_board]),
        "board2": make_member(board=True),
        "manager": make_member(roles=[Role.MANAGER]),
        "plumbing": VendorTrade.objects.get(name="Plumbing"),
    }


def _review(w, user=None, **over):
    user = user or w["owner_a"]
    return svc.submit_review(
        actor=user,
        vendor=None,
        new_vendor={"name": "Acme Plumbing", "trade": w["plumbing"]},
        lot=svc.writer_lots(user)[0],
        **{**WORK, **over},
    )


def _approved(w, **over):
    review = _review(w, **over)
    svc.decide(actor=w["board2"], review=review, approve=True)
    review.refresh_from_db()
    return review


def _photo(w, review, data=None, user=None, caption=""):
    return photos.add_photo(
        actor=user or w["owner_a"],
        review=review,
        uploaded=_upload(data or _gps_jpeg()),
        caption=caption,
    )


def _show(w, review, **kw):
    """An approved review with one approved photo."""
    photo = _photo(w, review, **kw)
    photos.decide_photo(actor=w["board2"], photo=photo, approve=True)
    photo.refresh_from_db()
    return photo


def _get(client, user, url):
    client.force_login(user)
    return client.get(url)


# --- Re-encoding, size and metadata ---


def test_a_6000_by_4000_photo_is_stored_at_1600_by_1067_with_a_400_thumbnail():
    from PIL import Image

    made = photos.reencode(_bytes(_image((6000, 4000)), "JPEG", quality=70))
    full, thumb = Image.open(io.BytesIO(made["full"])), Image.open(io.BytesIO(made["thumb"]))
    assert full.size == (1600, 1067) and full.format == "JPEG"
    assert thumb.size == (400, 267) and thumb.format == "JPEG"
    assert (made["width"], made["height"]) == (1600, 1067)


def test_stored_files_are_progressive_jpeg_at_the_set_quality():
    from PIL import Image

    made = photos.reencode(_bytes(_image((2000, 1500)), "JPEG"))
    assert Image.open(io.BytesIO(made["full"])).info.get("progressive")
    # Quality 80: the first quantisation table of a q80 JPEG.
    table = Image.open(io.BytesIO(made["full"])).quantization[0]
    assert table[0] == 6  # libjpeg's luminance DC value at quality 80 is 6


def test_a_small_image_is_not_enlarged():
    from PIL import Image

    made = photos.reencode(_bytes(_image((800, 600)), "JPEG"))
    assert Image.open(io.BytesIO(made["full"])).size == (800, 600)
    assert Image.open(io.BytesIO(made["thumb"])).size == (400, 300)
    tiny = photos.reencode(_bytes(_image((200, 100)), "PNG"))
    assert Image.open(io.BytesIO(tiny["full"])).size == (200, 100)
    assert Image.open(io.BytesIO(tiny["thumb"])).size == (200, 100)


def test_a_png_becomes_a_jpeg_and_transparency_goes_onto_white():
    from PIL import Image

    img = Image.new("RGBA", (300, 200), (255, 0, 0, 0))  # fully transparent red
    made = photos.reencode(_bytes(img, "PNG"))
    out = Image.open(io.BytesIO(made["full"]))
    assert out.format == "JPEG" and out.mode == "RGB"
    assert min(out.getpixel((150, 100))) >= 250  # white, not red or black


def test_a_heic_becomes_a_jpeg():
    heif = pytest.importorskip("pillow_heif")
    from PIL import Image

    heif.register_heif_opener()
    out = io.BytesIO()
    _image((900, 600)).save(out, "HEIF")
    made = photos.reencode(out.getvalue())
    assert Image.open(io.BytesIO(made["full"])).format == "JPEG"


def test_metadata_is_stripped_gps_camera_date_and_orientation_is_applied():
    from PIL import Image

    original = _gps_jpeg(orientation=6)  # rotated by the camera: tag says 90 degrees
    with Image.open(io.BytesIO(original)) as src:
        assert src.getexif().get_ifd(0x8825)  # the fixture really carries GPS
    made = photos.reencode(original)
    for key in ("full", "thumb"):
        assert _metadata_free(made[key]), key
    assert Image.open(io.BytesIO(made["full"])).size == (800, 1200)  # orientation applied


def test_a_bomb_sized_image_is_refused_before_decoding():
    from PIL import Image

    big = Image.new("L", (9000, 6000))  # 54 megapixels, a few hundred KB as PNG
    data = _bytes(big, "PNG", compress_level=9)
    assert len(data) < 10 * 1024 * 1024
    with pytest.raises(photos.PhotoError) as err:
        photos.reencode(data)
    assert "too large" in str(err.value)


def test_the_stored_size_stays_under_a_sensible_ceiling():
    made = photos.reencode(_smooth_photo())
    assert len(made["full"]) < 400 * 1024
    assert len(made["thumb"]) < 60 * 1024


def test_the_sizes_are_governing_rules():
    from PIL import Image

    services.set_rule(
        key="vendor_reviews.photo_max_side", value="1000", citation="Board (test)", actor=SYSTEM
    )
    services.set_rule(
        key="vendor_reviews.photo_quality", value="60", citation="Board (test)", actor=SYSTEM
    )
    made = photos.reencode(_bytes(_image((4000, 3000)), "JPEG"))
    out = Image.open(io.BytesIO(made["full"]))
    assert out.size == (1000, 750)
    assert out.quantization[0][0] > 6  # lower quality, coarser table


def test_the_wizard_shows_both_rules_next_to_the_toggle(client, w):
    client.force_login(w["board"])
    page = client.get(reverse("setup_step", args=["vendor_reviews"])).content.decode()
    assert "Longest side of a review photo as stored" in page
    assert "JPEG quality of a stored review photo" in page
    assert 'name="feature__vendor_reviews"' in page


def test_type_is_read_from_the_content_not_the_name(w):
    review = _approved(w)
    for name, data in (
        ("photo.jpg", b"MZ\x90\x00 not a picture at all" * 20),  # an exe named .jpg
        ("photo.png", b"<?php echo 1; ?>" * 20),
        ("photo.jpg", b"GIF89a" + b"\x00" * 100),  # a type we do not take
        ("photo.jpg", b"%PDF-1.4 " + b"x" * 100),
    ):
        with pytest.raises(photos.PhotoError):
            photos.add_photo(actor=w["owner_a"], review=review, uploaded=_upload(data, name))
    # A real picture is accepted whatever its name says.
    photo = photos.add_photo(
        actor=w["owner_a"], review=review, uploaded=_upload(_gps_jpeg(), "IMG_0001.txt")
    )
    assert photo.state == "pending"
    assert not ReviewPhoto.objects.unscoped("t").filter(review=review).count() > 1


def test_a_truncated_or_hostile_picture_is_refused_with_a_plain_message(w):
    review = _approved(w)
    with pytest.raises(photos.PhotoError) as err:
        photos.add_photo(
            actor=w["owner_a"], review=review, uploaded=_upload(_gps_jpeg()[:200] + b"\x00" * 50)
        )
    assert "could not be read" in str(err.value)


def test_the_ten_megabyte_limit(w):
    review = _approved(w)
    big = b"\xff\xd8\xff" + b"\x00" * (10 * 1024 * 1024)
    with pytest.raises(photos.PhotoError) as err:
        photos.add_photo(actor=w["owner_a"], review=review, uploaded=_upload(big))
    assert "10 MB" in str(err.value)
    with pytest.raises(photos.PhotoError):
        photos.add_photo(actor=w["owner_a"], review=review, uploaded=_upload(b""))


# --- Storage ---


def test_only_the_optimised_files_are_stored_never_the_original(w):
    review = _approved(w)
    original = _gps_jpeg((3000, 2000))
    photo = _photo(w, review, original)
    with system_access("t"):
        files = list(Attachment.objects.filter(owner_type="community.reviewphoto"))
    assert sorted(f.label for f in files) == ["full", "thumb"]
    for f in files:
        data = f.file.open("rb").read()
        assert data != original and _metadata_free(data)
        assert f.content_type == "image/jpeg" and f.size == len(data)
        assert f.owner_id == str(photo.pk)
        assert "FictionalCam" not in f.original_filename


def test_the_full_size_photo_opens_on_a_page_that_fits_the_screen(client, w):
    """WP-001: the link opens a page where the photo has max-width 100% and
    height auto; the picture itself stays at the address without ?view, and
    the page follows the same access rule (404 for others while waiting)."""
    from pathlib import Path

    review = _approved(w)
    photo = _photo(w, review, caption="New water heater")
    raw = reverse("vendor_review_photo", args=[photo.pk])
    page_url = raw + "?view=page"
    assert _get(client, w["owner_b"], page_url).status_code == 404
    photos.decide_photo(actor=w["board2"], photo=photo, approve=True)
    resp = _get(client, w["owner_b"], page_url)
    html = resp.content.decode()
    assert resp.status_code == 200 and resp["Content-Type"].startswith("text/html")
    assert f'<img src="{raw}" alt="New water heater" data-testid="photo-full">' in html
    assert 'class="card photo-full"' in html
    assert [p["url"] for p in photos.photos_of(review, w["owner_b"])] == [page_url]
    css = Path("static/css/site.css").read_text()
    assert ".photo-full img { display: block; max-width: 100%; height: auto; }" in css


# --- Who sees a photo ---


def test_a_photo_is_served_only_once_approved_and_to_signed_in_residents_only(client, w):
    review = _approved(w)
    photo = _photo(w, review)
    url = reverse("vendor_review_photo", args=[photo.pk])
    # Waiting: the writer and the board see it, other residents get 404.
    assert _get(client, w["owner_a"], url).status_code == 200
    assert _get(client, w["board2"], url).status_code == 200
    assert _get(client, w["manager"], url).status_code == 200
    assert _get(client, w["owner_b"], url).status_code == 404
    photos.decide_photo(actor=w["board2"], photo=photo, approve=True)
    resp = _get(client, w["owner_b"], url)
    assert resp.status_code == 200 and resp["Content-Type"] == "image/jpeg"
    assert (
        resp["Cache-Control"] == "private, no-store" and resp["X-Content-Type-Options"] == "nosniff"
    )
    assert "attachment" not in resp.get("Content-Disposition", "")
    # The browser's image viewer may style itself; nothing can run (as the logo, D126).
    csp = resp["Content-Security-Policy"]
    assert "default-src 'none'" in csp and "sandbox" in csp and "script-src" not in csp
    assert "style-src 'unsafe-inline'" in csp
    assert _get(client, w["owner_b"], url + "?view=thumb").status_code == 200


def test_anonymous_visitors_are_sent_to_sign_in(client, w):
    photo = _show(w, _approved(w))
    for url in (
        reverse("vendor_review_photo", args=[photo.pk]),
        reverse("vendor_review_photo_add", args=[photo.review_id]),
        reverse("vendor_review_photo_remove", args=[photo.pk]),
        reverse("vendor_review_photo_decide", args=[photo.pk, "approve"]),
    ):
        response = client.get(url) if "photo/" in url and "remove" not in url else client.post(url)
        assert response.status_code == 302 and response["Location"].startswith(
            reverse("account_login")
        ), url


def test_a_photo_stays_unavailable_until_it_scans_clean(client, w, settings, monkeypatch):
    settings.DOCUMENT_REQUIRE_CLEAN_SCAN = True
    clean = ScanOutcome(ScanResult.CLEAN, "test")
    monkeypatch.setattr("documents.scanning.scan", lambda f: clean)  # the original
    monkeypatch.setattr(
        attachments, "scan", lambda f: ScanOutcome(ScanResult.UNSCANNED, "none")
    )  # as stored: the scanner is not answering
    review = _approved(w)
    photo = _photo(w, review)
    photos.decide_photo(actor=w["board2"], photo=photo, approve=True)
    url = reverse("vendor_review_photo", args=[photo.pk])
    assert _get(client, w["owner_b"], url).status_code == 404
    assert _get(client, w["board2"], url).status_code == 404
    page = _get(client, w["owner_b"], reverse("vendor_review_vendor", args=[review.vendor_id]))
    assert url not in page.content.decode()  # not offered while it is being checked
    # The scanner answers: both files are clean, the photo is served and shown.
    with system_access("t"):
        for att in Attachment.objects.filter(owner_type="community.reviewphoto"):
            AttachmentScan.objects.create(attachment=att, result=ScanResult.CLEAN, scanner="test")
    assert _get(client, w["owner_b"], url).status_code == 200
    page = _get(client, w["owner_b"], reverse("vendor_review_vendor", args=[review.vendor_id]))
    assert url in page.content.decode()


def test_an_infected_original_is_refused_and_nothing_is_stored(w, monkeypatch):
    monkeypatch.setattr(
        "documents.scanning.scan", lambda f: ScanOutcome(ScanResult.INFECTED, "test")
    )
    review = _approved(w)
    with pytest.raises(photos.PhotoError):
        _photo(w, review)
    assert not ReviewPhoto.objects.unscoped("t").exists()
    assert not Attachment.objects.filter(owner_type="community.reviewphoto").exists()


def test_other_residents_cannot_add_remove_or_decide_photos(client, w):
    review = _approved(w)
    photo = _show(w, review)
    client.force_login(w["owner_b"])
    data = {"photo": _upload(_gps_jpeg())}
    assert (
        client.post(reverse("vendor_review_photo_add", args=[review.pk]), data).status_code == 404
    )
    assert client.post(reverse("vendor_review_photo_remove", args=[photo.pk])).status_code == 404
    assert (
        client.post(reverse("vendor_review_photo_decide", args=[photo.pk, "decline"])).status_code
        == 403
    )
    with pytest.raises(Exception):  # noqa: B017 - PermissionDenied
        photos.add_photo(actor=w["owner_b"], review=review, uploaded=_upload(_gps_jpeg()))
    with pytest.raises(Exception):  # noqa: B017
        photos.remove_photo(actor=w["owner_b"], photo=photo)
    photo.refresh_from_db()
    assert photo.state == "approved"
    assert ReviewPhoto.objects.unscoped("t").filter(review=review).count() == 1


# --- Moderation ---


def test_the_board_declines_one_photo_and_approves_the_rest(client, w):
    review = _review(w)
    good, bad = _photo(w, review), _photo(w, review, caption="Front of the house")
    svc.decide(actor=w["board2"], review=review, approve=True)
    with pytest.raises(photos.PhotoError):
        photos.decide_photo(actor=w["board2"], photo=bad, approve=False, reason="")
    photos.decide_photo(actor=w["board2"], photo=good, approve=True)
    photos.decide_photo(actor=w["board2"], photo=bad, approve=False, reason="Shows a house number")
    review.refresh_from_db()
    assert review.state == "approved"
    good.refresh_from_db(), bad.refresh_from_db()
    assert (good.state, bad.state) == ("approved", "declined")
    # Shown: only the approved one. Declined: kept for the record, never shown.
    page = _get(client, w["owner_b"], reverse("vendor_review_vendor", args=[review.vendor_id]))
    html = page.content.decode()
    assert reverse("vendor_review_photo", args=[good.pk]) in html
    assert reverse("vendor_review_photo", args=[bad.pk]) not in html
    assert (
        _get(client, w["owner_b"], reverse("vendor_review_photo", args=[bad.pk])).status_code == 404
    )
    assert PhotoDecision.objects.unscoped("t").get(photo=bad).reason == "Shows a house number"
    # The writer sees the reason; the files of a declined photo are still stored.
    mine = _get(client, w["owner_a"], reverse("vendor_review_mine")).content.decode()
    assert "Shows a house number" in mine
    assert attachments.attachments_for(bad).count() == 2
    # A decision is final.
    with pytest.raises(photos.PhotoError):
        photos.decide_photo(actor=w["board2"], photo=bad, approve=True)


def test_a_photo_added_later_to_an_approved_review_waits_on_its_own(client, w):
    from core import my_items

    review = _approved(w)
    photo = _photo(w, review)
    assert photo.state == "pending" and review.state == "approved"
    page = _get(client, w["owner_b"], reverse("vendor_review_vendor", args=[review.vendor_id]))
    assert reverse("vendor_review_photo", args=[photo.pk]) not in page.content.decode()
    queue = _get(client, w["board2"], reverse("vendor_review_moderation")).content.decode()
    assert "New photo" in queue and "Approve photo" in queue
    assert reverse("vendor_review_decide", args=[review.pk, "approve"]) not in queue  # text decided
    items = [i for i in my_items.items_for(w["board2"]) if i.area == "Review moderation"]
    assert len(items) == 1 and items[0].decision == () and "photo" in items[0].title.lower()
    photos.decide_photo(actor=w["board2"], photo=photo, approve=True)
    assert [i for i in my_items.items_for(w["board2"]) if i.area == "Review moderation"] == []


def test_a_board_member_cannot_decide_their_own_households_photo_and_the_manager_cannot(w):
    review = _approved(w, user=w["board"])
    photo = _photo(w, review, user=w["board"])
    with pytest.raises(Exception) as err:
        photos.decide_photo(actor=w["board"], photo=photo, approve=True)
    assert "another board member" in str(err.value)
    with pytest.raises(Exception):  # noqa: B017
        photos.decide_photo(actor=w["manager"], photo=photo, approve=True)
    photos.decide_photo(actor=w["board2"], photo=photo, approve=True)


def test_moderation_page_shows_photos_with_their_own_buttons_and_the_guidelines(client, w):
    review = _review(w)
    photo = _photo(w, review)
    html = _get(client, w["board2"], reverse("vendor_review_moderation")).content.decode()
    assert reverse("vendor_review_photo_decide", args=[photo.pk, "approve"]) in html
    assert reverse("vendor_review_photo_decide", args=[photo.pk, "decline"]) in html
    assert "Photos of the work only. No people, no house numbers, no neighbours" in html
    manager = _get(client, w["manager"], reverse("vendor_review_moderation")).content.decode()
    assert reverse("vendor_review_photo_decide", args=[photo.pk, "approve"]) not in manager


def test_the_form_shows_the_photo_guideline_and_takes_a_photo(client, w):
    review = _approved(w)
    client.force_login(w["owner_a"])
    page = client.get(
        reverse("vendor_review_write") + f"?vendor={review.vendor_id}"
    ).content.decode()
    assert "Photos of the work only. No people, no house numbers" in page
    assert 'enctype="multipart/form-data"' in page and 'accept="image/jpeg,image/png' in page
    # Sending a review with a photo in one go.
    data = {
        "vendor": review.vendor_id,
        "rating": 4,
        "work_kind": "Fixed a leak",
        "work_month": timezone.localdate().month,
        "work_year": timezone.localdate().year,
        "text": "Quick, tidy work and fair prices overall.",
        "hire_again": "yes",
        "photo": _upload(_gps_jpeg()),
        "photo_caption": "The pipe after the repair",
    }
    response = client.post(reverse("vendor_review_write"), data)
    assert response.status_code == 302
    photo = ReviewPhoto.objects.unscoped("t").get(caption="The pipe after the repair")
    assert photo.state == "pending"


# --- Limits ---


def test_at_most_four_photos_and_a_declined_one_makes_room(w):
    review = _approved(w)
    first = [_photo(w, review) for _ in range(4)]
    with pytest.raises(photos.PhotoError) as err:
        _photo(w, review)
    assert "4 photos" in str(err.value)
    photos.decide_photo(actor=w["board2"], photo=first[0], approve=False, reason="Shows a person")
    _photo(w, review)  # room again: a declined photo does not count
    with pytest.raises(photos.PhotoError):
        _photo(w, review)
    # But the total ever added is capped too, so declined ones cannot be cycled forever.
    for photo in ReviewPhoto.objects.unscoped("t").filter(review=review, state="pending")[:3]:
        photos.remove_photo(actor=w["owner_a"], photo=photo)
    for _ in range(3):
        _photo(w, review)
    for photo in ReviewPhoto.objects.unscoped("t").filter(review=review, state="pending")[:3]:
        photos.remove_photo(actor=w["owner_a"], photo=photo)
    with pytest.raises(photos.PhotoError) as err:
        _photo(w, review)
    assert "too many photos" in str(err.value)


def test_photos_only_on_a_review_that_is_showing_or_waiting(w):
    review = _approved(w)
    svc.withdraw(actor=w["owner_a"], review=review)
    with pytest.raises(photos.PhotoError):
        _photo(w, review)


# --- A hidden review hides its photos ---


@pytest.mark.parametrize("how", ["withdrawn", "hidden"])
def test_a_withdrawn_or_hidden_review_hides_its_photos(client, w, how):
    review = _approved(w)
    photo = _show(w, review)
    url = reverse("vendor_review_photo", args=[photo.pk])
    assert _get(client, w["owner_b"], url).status_code == 200
    if how == "withdrawn":
        svc.withdraw(actor=w["owner_a"], review=review)
    else:
        svc.report(actor=w["owner_b"], review=review, reason="Not right")
        svc.decide_reports(actor=w["board2"], review=review, hide=True, reason="Names a child")
    assert _get(client, w["owner_b"], url).status_code == 404
    assert _get(client, w["owner_b"], url + "?view=thumb").status_code == 404
    assert photos.shown_photos(review, w["owner_b"]) == []
    html = _get(client, w["owner_b"], reverse("vendor_reviews")).content.decode()
    assert url not in html


def test_a_writer_removes_a_photo_and_it_is_gone_from_every_view(client, w):
    review = _approved(w)
    photo = _show(w, review)
    client.force_login(w["owner_a"])
    assert client.post(reverse("vendor_review_photo_remove", args=[photo.pk])).status_code == 302
    photo.refresh_from_db()
    assert photo.state == "removed"
    assert (
        _get(client, w["owner_b"], reverse("vendor_review_photo", args=[photo.pk])).status_code
        == 404
    )
    assert (
        _get(client, w["owner_a"], reverse("vendor_review_photo", args=[photo.pk])).status_code
        == 404
    )
    assert attachments.attachments_for(photo).count() == 2  # the record is kept


# --- Display ---


def test_thumbnails_with_alt_text_and_a_link_to_the_full_size(client, w):
    review = _approved(w)
    with_caption = _show(w, review, caption="The new water heater")
    plain = _show(w, review)
    html = _get(
        client, w["owner_b"], reverse("vendor_review_vendor", args=[review.vendor_id])
    ).content.decode()
    assert f'src="{reverse("vendor_review_photo", args=[with_caption.pk])}?view=thumb"' in html
    assert 'alt="The new water heater"' in html
    assert 'alt="Photo of the work from this review"' in html
    full = reverse("vendor_review_photo", args=[plain.pk]) + "?view=page"
    assert f'href="{full}"' in html  # full size on tap, fitted to the screen (WP-001)
    assert 'loading="lazy"' in html


def test_photo_markup_is_phone_friendly():
    from pathlib import Path

    from django.conf import settings

    root = Path(settings.BASE_DIR)
    css = (root / "static/css/site.css").read_text().split("Community vendor reviews (D140)")[1]
    assert ".review-photos .photo-link" in css and "min-height: 44px" in css
    assert "max-width: 100%" in css
    for path in (root / "templates/community").glob("vendor_review*.html"):
        text = path.read_text()
        assert "<table" not in text and "style=" not in text, path.name


def test_audit_for_photos_carries_ids_only(w):
    from audit.models import AuditEvent

    review = _approved(w)
    photo = _photo(w, review, caption="Secret caption words")
    photos.decide_photo(actor=w["board2"], photo=photo, approve=False, reason="Secret reason words")
    events = AuditEvent.objects.filter(action__startswith="vendor_review.photo")
    assert {e.action for e in events} == {
        "vendor_review.photo_added",
        "vendor_review.photo_decided",
    }
    for event in events:
        text = str(event.metadata)
        assert "Secret" not in text and "FictionalCam" not in text and "photo.jpg" not in text
