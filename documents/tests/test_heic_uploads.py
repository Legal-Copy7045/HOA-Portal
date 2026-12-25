"""HEIC photos in every photo upload (D-HEIC): scanned, converted to an upright
JPEG before anything keeps or reads them, refused in plain words. Pictures are
drawn here; nothing comes from a real phone."""

from __future__ import annotations

import hashlib
import io

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from audit.models import AuditEvent
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access
from documents import heic, validation
from documents import services as documents
from documents.models import Attachment, Category, ScanResult, Visibility
from documents.scanning import ScanOutcome

pytestmark = pytest.mark.django_db


def heic_bytes(size=(64, 32), *, orientation=None, place=False) -> bytes:
    """Left half blue, right half red."""
    import pillow_heif
    from PIL import Image

    pillow_heif.register_heif_opener()
    img = Image.new("RGB", size, "red")
    img.paste("blue", (0, 0, size[0] // 2, size[1]))
    exif = Image.Exif()
    exif[0x0132] = "2026:12:01 09:30:00"
    if orientation:
        exif[0x0112] = orientation
    if place:
        exif.get_ifd(0x8825)[1] = "N"
        exif.get_ifd(0x8825)[2] = (10.0, 20.0, 30.0)
    out = io.BytesIO()
    img.save(out, "HEIF", exif=exif.tobytes())
    return out.getvalue()


def photo(name="IMG_0042.HEIC", data=None, **options) -> SimpleUploadedFile:
    return SimpleUploadedFile(name, data or heic_bytes(**options), content_type="image/heic")


def opened(data: bytes):
    from PIL import Image

    img = Image.open(io.BytesIO(data))
    img.load()
    return img


@pytest.fixture
def w():
    from arc import services as arc

    lot = LotFactory()
    owner = make_member(lots=[lot])
    return {
        "lot": lot,
        "owner": owner,
        "other": make_member(lots=[LotFactory()]),
        "board": make_member(board=True),
        "req": arc.create_request(lot=lot, title="Deck", description="Cedar", actor=owner),
    }


def _scan(monkeypatch, result):
    monkeypatch.setattr("documents.scanning.scan", lambda f: ScanOutcome(result, "test"))


# --- What is kept ---------------------------------------------------------------------------


def test_an_arc_photo_is_kept_as_a_jpeg_and_opens_on_the_page(client, w):
    client.force_login(w["owner"])
    response = client.post(
        reverse("arc_attach", args=[w["req"].pk]), {"file": [photo()]}, follow=True
    )
    assert "File added." in response.content.decode()
    kept = Attachment.objects.get(owner_type="arc.arcrequest", owner_id=str(w["req"].pk))
    with kept.file.open("rb") as handle:
        data = handle.read()
    assert (kept.content_type, kept.original_filename) == ("image/jpeg", "IMG_0042.jpg")
    assert opened(data).format == "JPEG" and opened(data).size == (64, 32)
    # The hash and the size are the stored file's, not the original's.
    assert (kept.sha256, kept.size) == (hashlib.sha256(data).hexdigest(), len(data))


def test_the_jpeg_is_upright_and_keeps_its_date_and_place():
    upload, kind = validation.take_upload(photo(orientation=6, place=True))
    img = opened(upload.read())
    assert kind.ext == "jpg" and img.size == (32, 64)
    assert img.getpixel((5, 5))[2] > 200 and img.getpixel((5, 58))[0] > 200  # blue on top
    exif = img.getexif()
    assert exif.get(0x0112, 1) == 1  # never turned twice
    assert exif[0x0132] == "2026:12:01 09:30:00"
    assert exif.get_ifd(0x8825)[2] == (10.0, 20.0, 30.0)


@pytest.mark.parametrize("name", ["scan.jpg", "scan.JPEG", "scan.heif", "scan.heic"])
def test_the_content_decides_not_the_name(name):
    upload, kind = validation.take_upload(photo(name))
    assert (upload.name, kind.content_type) == ("scan.jpg", "image/jpeg")
    assert upload.read(3) == b"\xff\xd8\xff"


@pytest.mark.parametrize(("form", "ext"), [("JPEG", "jpg"), ("PNG", "png")])
def test_an_ordinary_picture_named_heic_is_kept_as_it_is(form, ext):
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (8, 8)).save(out, form)
    upload, kind = validation.take_upload(photo("a.heic", out.getvalue()))
    assert (upload.name, kind.ext) == (f"a.{ext}", ext) and upload.read() == out.getvalue()


def test_the_library_takes_one(w):
    document = documents.create_document(
        title="Entrance sign",
        category=Category.OTHER,
        visibility=Visibility.BOARD,
        file=photo("sign.heic"),
        actor=w["board"],
    )
    version = document.current_version
    assert (version.content_type, version.original_filename) == ("image/jpeg", "sign.jpg")


def test_add_a_document_takes_one(w):
    from documents import add_document

    added = add_document.upload(photo("bill.heic"), actor=w["board"], by_hand=True)
    assert (added.ext, added.content_type) == ("jpg", "image/jpeg")
    assert added.original_filename == "bill.jpg"


def test_a_profile_photo_takes_one_and_keeps_no_place(w):
    from community import profile_photo

    profile = profile_photo.set_photo(photo(size=(900, 600), place=True), actor=w["owner"])
    with profile.photo.open("rb") as handle:
        img = opened(handle.read())
    assert img.format == "JPEG" and img.size[0] == img.size[1] and not dict(img.getexif())


def test_a_violation_photo_is_taken_with_its_date(client, w):
    from compliance import services as compliance

    violation = compliance.report(
        lot=w["lot"], category="trash", description="Bins at curb", actor=w["board"]
    )
    client.force_login(w["board"])
    client.post(reverse("violation_photo", args=[violation.pk]), {"file": [photo()]})
    kept = Attachment.objects.get(owner_type="compliance.violation", owner_id=str(violation.pk))
    with kept.file.open("rb") as handle:
        assert opened(handle.read()).getexif()[0x0132] == "2026:12:01 09:30:00"


# --- What is refused ------------------------------------------------------------------------


@pytest.mark.parametrize("allowed", [{"pdf"}, {"csv", "xlsx"}, {"txt"}])
def test_places_without_photos_still_refuse_one(allowed):
    with pytest.raises(validation.UploadRejected, match="Only these file types"):
        validation.take_upload(photo(), allowed=allowed)


def test_the_logo_still_refuses_one(w):
    from community import branding

    with pytest.raises(branding.BrandingError):
        branding.set_logo(photo(), actor=w["board"])


def test_a_refused_type_names_heic_among_the_ones_taken():
    with pytest.raises(validation.UploadRejected, match="heic, heif, jpeg, jpg, pdf, png"):
        validation.take_upload(
            SimpleUploadedFile("a.exe", b"MZ"), allowed={"pdf", "png", "jpg", "jpeg"}
        )


@pytest.mark.parametrize(
    "data",
    [b"not a photo", b"\x00\x00\x00\x18ftypheic" + b"x" * 200, "half"],
    ids=["words", "header", "half"],
)
def test_a_damaged_photo_says_what_to_do(client, w, data):
    if data == "half":
        whole = heic_bytes((640, 480))
        data = whole[: len(whole) // 2]
    client.force_login(w["owner"])
    page = client.post(
        reverse("arc_attach", args=[w["req"].pk]), {"file": [photo(data=data)]}, follow=True
    ).content.decode()
    assert "This photo could not be read. Save it as a JPEG" in page
    assert not Attachment.objects.filter(owner_type="arc.arcrequest").exists()


def test_too_many_pixels_are_refused_before_decoding():
    data = bytearray(heic_bytes((64, 64)))  # stored whole, with no crop
    at = data.index(b"ispe") + 8
    data[at : at + 8] = (20_000).to_bytes(4) + (20_000).to_bytes(4)
    with pytest.raises(heic.HeicError, match="over 50 megapixels"):
        heic.to_jpeg(bytes(data))


def test_details_too_big_for_a_jpeg_still_leave_the_date_and_place():
    from PIL import Image

    img = Image.new("RGB", (64, 32))
    exif = Image.Exif()
    exif[0x0132] = "2026:12:01 09:30:00"
    exif.get_ifd(0x8769)[0x927C] = b"m" * 70_000  # a camera maker's own notes
    exif.get_ifd(0x8769)[0x9003] = "2026:12:01 09:30:00"
    exif.get_ifd(0x8825)[2] = (10.0, 20.0, 30.0)
    heic_bytes()  # registers the format
    out = io.BytesIO()
    img.save(out, "HEIF", exif=exif.tobytes())
    kept = opened(heic.to_jpeg(out.getvalue())).getexif()
    assert kept[0x0132] == "2026:12:01 09:30:00"
    assert kept.get_ifd(0x8769)[0x9003] == "2026:12:01 09:30:00"
    assert 0x927C not in kept.get_ifd(0x8769)
    assert kept.get_ifd(0x8825)[2] == (10.0, 20.0, 30.0)


def test_one_photo_at_a_time_in_every_process(monkeypatch, tmp_path):
    monkeypatch.setattr(heic.tempfile, "tempdir", str(tmp_path))  # not the other test workers'
    monkeypatch.setattr(heic, "WAIT", 0)
    with heic._one_at_a_time(), pytest.raises(heic.HeicError, match="Try again in a minute"):
        heic.to_jpeg(heic_bytes())
    assert heic.to_jpeg(heic_bytes()).startswith(b"\xff\xd8\xff")  # free again


def test_photos_never_hold_every_place_of_the_site(monkeypatch):
    monkeypatch.setattr(heic, "PLACE_WAIT", 0.01)
    with heic.PLACES, heic.PLACES, pytest.raises(heic.HeicError, match="Try again in a minute"):
        heic.to_jpeg(heic_bytes())
    assert heic.to_jpeg(heic_bytes()).startswith(b"\xff\xd8\xff")  # both free again


def test_a_program_it_starts_can_not_read_the_portals_settings():
    """In a process of its own: the mark stays for good."""
    import subprocess  # nosec B404
    import sys

    code = (
        "import ctypes\n"
        "from documents import heic\n"
        "try:\n    heic.to_jpeg(b'nothing')\n"
        "except heic.HeicError:\n    pass\n"
        "print(ctypes.CDLL(None).prctl(3, 0, 0, 0, 0))\n"
    )
    done = subprocess.run(  # noqa: S603  # nosec B603
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert done.stdout.strip() == "0"


def test_a_ballot_photo_is_converted_before_the_ballot_is_locked(monkeypatch):
    from types import SimpleNamespace

    from governance import amendment_paper as paper

    def locked(pk):
        raise RuntimeError("locked")

    order = []
    monkeypatch.setattr(paper, "_ready", lambda uploaded: order.append("converted"))
    monkeypatch.setattr(paper, "_hold_ballot", locked)
    monkeypatch.setattr(paper, "receiving", lambda ballot: True)
    monkeypatch.setattr(paper.AmendmentBallot.objects, "get", lambda pk: SimpleNamespace(pk=pk))
    with pytest.raises(RuntimeError, match="locked"):
        paper.add_photo(SimpleNamespace(ballot_id=1), photo())
    assert order == ["converted"]


def test_an_infected_photo_is_never_opened(w, monkeypatch):
    _scan(monkeypatch, ScanResult.INFECTED)
    monkeypatch.setattr(heic, "to_jpeg", lambda *a, **k: pytest.fail("opened"))
    with pytest.raises(documents.InfectedUpload):
        documents.create_document(
            title="Sign",
            category=Category.OTHER,
            visibility=Visibility.BOARD,
            file=photo(),
            actor=w["board"],
        )
    assert AuditEvent.objects.filter(action="document.upload_blocked").count() == 1


def test_no_answer_from_the_scanner_is_not_opened_either(monkeypatch):
    _scan(monkeypatch, ScanResult.ERROR)
    monkeypatch.setattr(heic, "to_jpeg", lambda *a, **k: pytest.fail("opened"))
    with pytest.raises(validation.UploadNotScanned, match="Try again in a few minutes"):
        validation.take_upload(photo())


def test_the_converter_stopped_part_way_asks_to_try_again(monkeypatch):
    done = heic.subprocess.CompletedProcess([], -9, stdout=b"")
    monkeypatch.setattr(heic.subprocess, "run", lambda *a, **k: done)
    with pytest.raises(heic.HeicError, match="Try again in a minute"):
        heic.to_jpeg(b"x")


def test_the_converter_gets_no_settings_or_keys(monkeypatch):
    seen = {}

    def run(args, **options):
        seen.update(options, args=args)
        return heic.subprocess.CompletedProcess(args, 0, stdout=b"\xff\xd8\xff")

    monkeypatch.setattr(heic.subprocess, "run", run)
    # Only where this Python's own library is, which some builds need to start.
    monkeypatch.setattr("core.child_env.python_libdirs", list)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/pretend/lib")
    monkeypatch.setenv("DJANGO_SECRET_KEY", "pretend")
    heic.to_jpeg(b"x")
    assert seen["env"] == {"LD_LIBRARY_PATH": "/pretend/lib"}
    assert "-I" in seen["args"] and seen["timeout"] <= 30
    monkeypatch.delenv("LD_LIBRARY_PATH")
    heic.to_jpeg(b"x")
    assert seen["env"] == {}


# --- By email -------------------------------------------------------------------------------


def _received(*files):
    from comms import inbox_receive
    from comms.models import InboundAttachment
    from comms.tests.test_inbox_ui import mail

    email = mail()
    for name, data, options in files:
        item = type("Item", (), {"filename": name, "data": data, "content_type": "image/heic"})
        inbox_receive._scan_attachment(email, item, **options)
    with system_access("test"):
        return email, list(InboundAttachment.objects.filter(email=email).order_by("pk"))


def test_an_emailed_photo_is_kept_as_a_jpeg(w):
    data = heic_bytes()
    _email, [kept] = _received(("form.heic", data, {}))
    with kept.file.open("rb") as handle:
        stored = handle.read()
    assert not kept.quarantined and kept.content_type == "image/jpeg"
    assert kept.original_filename == "form.jpg" and opened(stored).format == "JPEG"
    assert (kept.sha256, kept.size) == (hashlib.sha256(stored).hexdigest(), len(stored))


def test_the_same_emailed_photo_twice_is_the_same_file(w):
    data = heic_bytes()
    _email, [one, two] = _received(("a.heic", data, {}), ("b.heic", data, {}))
    assert one.sha256 == two.sha256


@pytest.mark.parametrize(
    ("result", "reason", "words"),
    [
        (ScanResult.INFECTED, "infected", "Blocked: failed the safety scan"),
        (ScanResult.ERROR, "not_scanned", "Ask the sender to send it again"),
        (None, "unreadable", "Ask the sender for a JPEG"),
    ],
    ids=["infected", "no_answer", "unreadable"],
)
def test_an_email_with_a_refused_photo_says_why(client, w, monkeypatch, result, reason, words):
    from django.template.loader import render_to_string

    if result:
        _scan(monkeypatch, result)
    _email, [kept] = _received(("a.heic", heic_bytes() if result else b"nothing", {}))
    assert kept.quarantined and kept.quarantine_reason == reason and not kept.file
    template = render_to_string("comms/_file_blocked.html", {"f": kept})
    assert words in template


def test_an_email_with_slow_photos_stops_converting(w, monkeypatch):
    monkeypatch.setattr(heic, "to_jpeg", lambda *a, **k: pytest.fail("opened"))
    _email, [kept] = _received(("a.heic", heic_bytes(), {"convert": False}))
    assert kept.quarantined and not kept.file and kept.quarantine_reason == "not_converted"


def test_an_emailed_photo_has_the_smaller_limit_of_the_worker(w, monkeypatch):
    seen = {}

    def convert(data, *, max_pixels):
        seen["pixels"] = max_pixels
        raise heic.HeicError("too large", "too_large")

    monkeypatch.setattr(heic, "to_jpeg", convert)
    _email, [kept] = _received(("a.heic", heic_bytes(), {}))
    assert seen["pixels"] == heic.WORKER_MAX_PIXELS < heic.MAX_PIXELS
    assert kept.quarantine_reason == "too_large" and not kept.file


# --- WebP pictures, and what to do with a file no place takes ---------------------------------


def webp_bytes(size=(64, 32), *, orientation=None, frames=1) -> bytes:
    """Left half blue, right half red; later frames are green."""
    from PIL import Image

    img = Image.new("RGB", size, "red")
    img.paste("blue", (0, 0, size[0] // 2, size[1]))
    exif = Image.Exif()
    exif[0x0132] = "2026:12:01 09:30:00"
    if orientation:
        exif[0x0112] = orientation
    out = io.BytesIO()
    more = [Image.new("RGB", size, "green") for _ in range(frames - 1)]
    options = {"save_all": True, "append_images": more} if more else {}
    img.save(out, "WEBP", quality=95, exif=exif.tobytes(), **options)
    return out.getvalue()


def test_a_webp_becomes_an_upright_jpeg_of_its_first_picture():
    for name in ("page.webp", "saved.jpg", "saved.png"):  # browsers name them anyhow
        kept, kind = validation.take_upload(photo(name, webp_bytes(frames=3)))
        assert kind.content_type == "image/jpeg" and kept.name.endswith(".jpg")
        img = opened(kept.read())
        assert img.format == "JPEG" and img.size == (64, 32)
        red, green, blue = img.convert("RGB").getpixel((8, 16))
        assert blue > 200 and red < 60 and green < 60
    for way in (None, 1, 6):  # its date stays, whichever way it was held
        dated = opened(heic.to_jpeg(webp_bytes(orientation=way)))
        assert dated.getexif()[0x0132] == "2026:12:01 09:30:00"
    turned = opened(heic.to_jpeg(webp_bytes(orientation=6)))
    assert turned.size == (32, 64)
    assert turned.getexif().get(0x0112, 1) == 1  # never turned twice
    assert turned.getexif()[0x0132] == "2026:12:01 09:30:00"
    # Half the pixels of a HEIC: its decoder needs twice the memory.
    with pytest.raises(heic.HeicError, match="too large to convert"):
        heic.to_jpeg(webp_bytes(), max_pixels=64 * 32 + 1000)
    assert heic.to_jpeg(webp_bytes(), max_pixels=64 * 32 * 2)
    with pytest.raises(heic.HeicError, match="could not be read"):
        heic.to_jpeg(webp_bytes()[:60])


def test_a_webp_by_email_and_in_a_vendor_review_but_not_as_the_logo(w):
    from community import vendor_review_photos

    _email, [kept] = _received(("a.webp", webp_bytes(), {}))
    assert kept.file and kept.content_type == "image/jpeg" and not kept.quarantined
    made = vendor_review_photos.reencode(webp_bytes(orientation=6))
    assert (made["width"], made["height"]) == (32, 64)
    assert not opened(made["full"]).getexif()
    with pytest.raises(vendor_review_photos.PhotoError, match="could not be read"):
        vendor_review_photos.reencode(webp_bytes()[:60])
    with pytest.raises(validation.UploadRejected):
        validation.check_upload(photo("logo.webp", webp_bytes()), allowed={"png", "jpg", "jpeg"})


def test_a_refused_file_type_says_what_to_upload_instead():
    def said(name, allowed=None):
        with pytest.raises(validation.UploadRejected) as refused:
            validation.take_upload(photo(name, b"anything"), allowed=allowed)
        return str(refused.value)

    pictures = {"jpg", "jpeg", "png", "pdf"}
    assert "upload a few photos instead" in said("clip.MOV", pictures)
    assert "Save the drawing as a PDF and upload that." in said("deck.dwg", pictures)
    assert "Save the picture as a PDF or a JPEG and upload" in said("scan.tiff", pictures)
    assert "Save the document as a PDF and upload that." in said("letter.doc", pictures)
    assert "Save the document as a Word .docx file or a PDF" in said("letter.doc")
    assert "Save the spreadsheet as an Excel .xlsx file" in said("budget.xls")
    # Only what the place takes is named; anything else gets the list alone.
    assert "PDF" not in said("scan.tiff", {"jpg", "png"})
    assert said("x.exe", {"pdf"}) == "Only these file types are accepted: pdf."
