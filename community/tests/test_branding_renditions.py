"""Sign-in background speed (0.90.x): smaller AVIF and WebP copies at a few
widths, served with srcset, a one-year immutable cache and an ETag; the JPEG
stays the fallback; only the current picture's copies are served."""

import io

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from PIL import Image

from community import branding
from community.models import LoginBackground
from community.tests.factories import make_member

pytestmark = pytest.mark.django_db


def _jpeg(size=(3000, 2000)) -> SimpleUploadedFile:
    out = io.BytesIO()
    Image.new("RGB", size, (40, 120, 70)).save(out, "JPEG")
    return SimpleUploadedFile("pond.jpg", out.getvalue(), content_type="image/jpeg")


@pytest.fixture
def board(settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    }
    return make_member(board=True)


def test_upload_makes_copies_at_each_width_never_larger(board):
    image = branding.set_login_background(_jpeg(), actor=board)
    assert image.renditions == [720, 1280, 1920, 2560]
    for width in image.renditions:
        for fmt, (pil_format, _type, _opts) in branding.RENDITION_FORMATS.items():
            name = branding.rendition_name(image, fmt, width)
            with image.file.storage.open(name) as fh, Image.open(fh) as copy:
                assert copy.format == pil_format and copy.width == width
                assert not copy.getexif()  # made from the cleaned JPEG


def test_small_picture_is_never_enlarged(board):
    image = branding.set_login_background(_jpeg((1000, 600)), actor=board)
    assert image.renditions == [720, 1000]


def test_sign_in_page_offers_avif_webp_then_jpeg(client, board):
    desktop = branding.set_login_background(_jpeg((2560, 1440)), actor=board)
    phone = branding.set_login_background(_jpeg((1080, 1920)), variant="phone", actor=board)
    page = client.get(reverse("account_login")).content.decode()
    avif_phone = reverse("login_background_rendition", args=[phone.pk, 1080, "avif"])
    avif_desktop = reverse("login_background_rendition", args=[desktop.pk, 2560, "avif"])
    webp_desktop = reverse("login_background_rendition", args=[desktop.pk, 1280, "webp"])
    assert f"{avif_phone} 1080w" in page and f"{avif_desktop} 2560w" in page
    assert f"{webp_desktop} 1280w" in page
    # Phone sources before the desktop ones, AVIF before WebP, the JPEG last.
    assert page.index('type="image/avif"') < page.index('type="image/webp"')
    assert page.index(avif_phone) < page.index(avif_desktop)
    assert 'sizes="max(100vw, 178vh)"' in page  # 16:9 covers a tall screen
    assert 'sizes="max(100vw, 56vh)"' in page  # the phone picture, 9:16
    assert 'fetchpriority="high"' in page


def test_copies_are_served_publicly_with_a_long_cache_and_etag(client, board):
    image = branding.set_login_background(_jpeg(), actor=board)
    url = reverse("login_background_rendition", args=[image.pk, 1280, "avif"])
    response = client.get(url)
    assert response.status_code == 200 and response["Content-Type"] == "image/avif"
    assert response["Cache-Control"] == "public, max-age=31536000, s-maxage=86400, immutable"
    assert response["X-Content-Type-Options"] == "nosniff"
    assert "sandbox" in response["Content-Security-Policy"]
    etag = response["ETag"]
    again = client.get(url, HTTP_IF_NONE_MATCH=etag)
    assert again.status_code == 304 and not again.content
    jpeg = client.get(reverse("login_background_image", args=[image.pk]))
    assert jpeg["Cache-Control"] == "public, max-age=31536000, s-maxage=86400, immutable"
    assert jpeg["ETag"]
    assert (
        client.get(
            reverse("login_background_image", args=[image.pk]), HTTP_IF_NONE_MATCH=jpeg["ETag"]
        ).status_code
        == 304
    )


def test_only_the_current_pictures_copies_are_served(client, board):
    old = branding.set_login_background(_jpeg(), actor=board)
    url = reverse("login_background_rendition", args=[old.pk, 1280, "webp"])
    assert client.get(url).status_code == 200
    branding.set_login_background(_jpeg(), actor=board)
    assert client.get(url).status_code == 404
    current = branding.current_login_background()
    for width, fmt in ((1000, "avif"), (1280, "png"), (1280, "jpg")):
        bad = reverse("login_background_rendition", args=[current.pk, width, fmt])
        assert client.get(bad).status_code == 404


def test_a_lost_copy_sends_the_browser_to_the_jpeg(client, board):
    image = branding.set_login_background(_jpeg(), actor=board)
    image.file.storage.delete(branding.rendition_name(image, "avif", 720))
    response = client.get(reverse("login_background_rendition", args=[image.pk, 720, "avif"]))
    assert response.status_code == 302
    assert response["Location"] == reverse("login_background_image", args=[image.pk])


def test_failed_copies_leave_the_jpeg_alone_and_the_hourly_job_retries(client, board, monkeypatch):
    real = branding.RENDITION_FORMATS
    monkeypatch.setattr(branding, "RENDITION_FORMATS", {"avif": ("NOPE", "x/x", {})})
    image = branding.set_login_background(_jpeg(), actor=board)
    assert image.renditions == []
    page = client.get(reverse("account_login")).content.decode()
    assert 'type="image/avif"' not in page
    assert reverse("login_background_image", args=[image.pk]) in page
    monkeypatch.setattr(branding, "RENDITION_FORMATS", real)
    from community.tasks import login_background_renditions

    assert login_background_renditions(timestamp=0) == 1
    image.refresh_from_db()
    assert image.renditions == [720, 1280, 1920, 2560]
    assert login_background_renditions(timestamp=0) == 0  # nothing left to do
    assert 'type="image/avif"' in client.get(reverse("account_login")).content.decode()


def test_an_older_picture_gets_copies_from_the_hourly_job(board):
    image = branding.set_login_background(_jpeg((1600, 900)), actor=board)
    LoginBackground.objects.filter(pk=image.pk).update(renditions=[])
    assert branding.make_missing_renditions() == 1
    image.refresh_from_db()
    assert image.renditions == [720, 1280, 1600]


def test_copies_count_as_referenced_files(board):
    """The demo reseed's clean-up deletes files no record points at; the
    copies are kept with their picture."""
    from core.backups import referenced_files

    image = branding.set_login_background(_jpeg((800, 600)), actor=board)
    keys = referenced_files()
    assert image.file.name in keys
    for fmt in branding.RENDITION_FORMATS:
        assert branding.rendition_name(image, fmt, 720) in keys
        assert branding.rendition_name(image, fmt, 800) in keys


def test_test_box_copy_clears_the_copies_list():
    from core.maskcopy_fields import CLEAR, FIELDS

    assert FIELDS["community.LoginBackground"]["renditions"] == CLEAR
