"""The plans and photos printed behind the paper form (D-ARC-PAPER-FILES)."""

import io
from unittest import mock

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    FloatObject,
    NameObject,
    NumberObject,
    RectangleObject,
    TextStringObject,
)

from arc import form_files, paper, paper_qr, services, signoffs
from arc.signoff_views import SIGNED_FORM
from arc.tests import test_signoffs
from audit.models import AuditEvent
from comms import sendable
from core import pdf as portal_pdf
from documents import pdf_sheets
from documents.attachments import attach, attachments_for
from documents.models import ScanResult
from documents.tests.helpers import docx

pytestmark = pytest.mark.django_db

w = test_signoffs.w  # the shared fixture; its plans.pdf is a damaged PDF


# --- Files to upload ----------------------------------------------------------------------


def _pdf(*texts, edit=None) -> bytes:
    pages = [[portal_pdf.Text(72, 700, t, size=20)] for t in texts]
    writer = PdfWriter(clone_from=io.BytesIO(portal_pdf.render_placed(pages, title="Plan")))
    if edit:
        edit(writer)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _photo(size=(80, 40), color="red", fmt="JPEG", **kw) -> bytes:
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, fmt, **kw)
    return out.getvalue()


def _add(w, name, data, **kw):
    kinds = {"pdf": "application/pdf", "jpg": "image/jpeg", "png": "image/png"}
    kind = kinds.get(name.rsplit(".", 1)[1], "")
    upload = SimpleUploadedFile(name, data, content_type=kind)
    return attach(w["req"], upload, actor=w["applicant"], **kw)


@pytest.fixture
def bare(w):
    """The request without the fixture's own damaged file."""
    services.remove_file(w["req"], attachments_for(w["req"]).get().pk, actor=w["applicant"])
    return w


def _print(w, **kw) -> list[str]:
    data = signoffs.signoff_form_pdf(w["req"], actor=w["applicant"], with_files=True, **kw)
    return [" ".join(p.extract_text().split()) for p in PdfReader(io.BytesIO(data)).pages]


def _split(pages):
    """(the form's words, the attachment sheets' words)"""
    sheets = [p for p in pages if " · Attachment " in p]
    form = pages[: len(pages) - len(sheets)]
    assert not any(" · Attachment " in p for p in form)  # the form comes first, whole
    return " ".join(form), sheets


# --- What is printed ----------------------------------------------------------------------


def test_plans_page_by_page_and_photos_follow_the_form_each_with_its_label(bare):
    _add(bare, "site plan.pdf", _pdf("Fence line", "Gate detail"))
    _add(bare, "before.jpg", _photo())
    form, sheets = _split(_print(bare))
    ref = paper.reference_for_request(bare["req"]).text
    assert len(sheets) == 3
    assert f"{ref} · Attachment 1 of 2, page 1 of 2" in sheets[0]
    assert "site plan.pdf" in sheets[0] and "Fence line" in sheets[0]
    assert "Attachment 1 of 2, page 2 of 2" in sheets[1] and "Gate detail" in sheets[1]
    assert f"{ref} · Attachment 2 of 2 before.jpg" in sheets[2]
    assert "Attachment 1: site plan.pdf (2 pages)" in form
    assert "Attachment 2: before.jpg (1 page)" in form
    assert "not printed here" not in form
    assert "form's own pages (not the attachments)" in form
    assert "Please attach a drawing" not in form and "please attach a drawing" in form


def test_the_same_photo_uploaded_twice_is_printed_once(bare):
    for n in (1, 2):
        _add(bare, f"front {n}.jpg", _photo(color="red"))
        _add(bare, f"side {n}.jpg", _photo(color="blue"))
    form, sheets = _split(_print(bare))
    assert len(sheets) == 2
    assert "front 1.jpg" in form and "side 1.jpg" in form
    assert "front 2.jpg" not in form and "side 2.jpg" not in form


def test_what_can_not_be_printed_is_named_on_the_form_with_the_reason(bare):
    def lock(writer):
        writer.encrypt("secret")

    def hide_a_layer(writer):
        layer = writer._add_object(DictionaryObject({NameObject("/Type"): NameObject("/OCG")}))
        shown = DictionaryObject({NameObject("/OFF"): ArrayObject([layer])})
        writer.root_object[NameObject("/OCProperties")] = DictionaryObject(
            {NameObject("/OCGs"): ArrayObject([layer]), NameObject("/D"): shown}
        )

    attach(bare["req"], docx("quote.docx"), actor=bare["applicant"], allowed={"docx"})
    _add(bare, "locked.pdf", _pdf("x", edit=lock))
    _add(bare, "layers.pdf", _pdf("y", edit=hide_a_layer))
    _add(bare, "damaged.pdf", b"%PDF-1.7\n1 0 obj\n%%EOF\n")
    _add(bare, "broken.jpg", _photo()[:200])
    _add(bare, "good.jpg", _photo())
    form, sheets = _split(_print(bare))
    assert len(sheets) == 1 and "Attachment 1 of 1 good.jpg" in sheets[0]
    assert "Uploaded with this request, but not printed here:" in form
    assert "quote.docx: files of this type can't be printed here" in form
    assert "locked.pdf: it is locked with a password" in form
    assert "layers.pdf: this PDF could not be printed here" in form
    assert "damaged.pdf: this PDF could not be printed here" in form
    assert "broken.jpg: this photo could not be printed here" in form


def test_only_what_a_neighbor_sees_online_is_printed(bare):
    gone = _add(bare, "taken off.jpg", _photo(color="green"))
    services.remove_file(bare["req"], gone.pk, actor=bare["applicant"])
    _add(bare, "permit.jpg", _photo(color="blue"), label=services.PERMIT_LABEL)
    _add(bare, "signed.jpg", _photo(color="black"), label=SIGNED_FORM)
    with mock.patch("documents.attachments.scan", return_value=(ScanResult.ERROR, "")):
        _add(bare, "unscanned.jpg", _photo(color="white"))
    pages = _print(bare)
    form, sheets = _split(pages)
    assert not sheets
    for name in ("taken off", "permit.jpg", "signed.jpg"):
        assert name not in form
    assert not any(form_files.prints(f) for f in signoffs.neighbor_files(bare["req"]))
    assert "unscanned.jpg: it has not passed the safety scan" in form
    assert "every page" in form  # nothing is attached: the whole form comes back


def test_a_request_without_files_asks_for_them(bare):
    form, sheets = _split(_print(bare))
    assert not sheets and "Please attach a drawing" in form and "already on file" not in form


def test_an_unscanned_copy_does_not_hide_the_same_file_scanned(bare):
    with mock.patch("documents.attachments.scan", return_value=(ScanResult.ERROR, "")):
        _add(bare, "first.jpg", _photo())
    _add(bare, "second.jpg", _photo())
    form, sheets = _split(_print(bare))
    assert len(sheets) == 1 and "second.jpg" in sheets[0] and "first.jpg" not in form


# --- Limits -------------------------------------------------------------------------------


def test_long_files_stop_at_the_limits_and_say_so(bare, monkeypatch):
    monkeypatch.setattr(form_files, "MAX_FILE_PAGES", 2)
    monkeypatch.setattr(form_files, "MAX_SHEETS", 3)
    _add(bare, "long.pdf", _pdf("a", "b", "c"))
    _add(bare, "one.jpg", _photo())
    _add(bare, "two.jpg", _photo(color="blue"))
    form, sheets = _split(_print(bare))
    assert len(sheets) == 3 and "page 2 of 3" in sheets[1]
    assert "long.pdf (first 2 of 3 pages; see the rest in the portal)" in form
    assert "two.jpg: over the limit of 3 pages, see it in the portal" in form


def test_no_time_left_names_the_files_and_the_form_is_still_made(bare, monkeypatch):
    monkeypatch.setattr(form_files, "SECONDS", -1)
    _add(bare, "one.jpg", _photo())
    form, sheets = _split(_print(bare))
    assert not sheets and "one.jpg: there was no time to print it" in form
    assert not form_files._one.locked()


def test_sheets_that_can_not_be_put_together_still_leave_the_form(bare, monkeypatch):
    monkeypatch.setattr(pdf_sheets, "join", lambda *a, **k: b"")
    _add(bare, "one.jpg", _photo())
    form, sheets = _split(_print(bare))
    assert not sheets and "one.jpg: it could not be printed just now" in form
    assert "Attachment 1" not in form and "every page" in form
    assert not AuditEvent.objects.filter(action="attachment.downloaded").exists()


def test_the_sheets_are_put_together_outside_the_web_process():
    """Its input is still somebody's file: nonsense costs the sheets, nothing else."""
    form, blank = _pdf("Form"), _pdf("label")
    good = pdf_sheets.sheets(_pdf("Plan"), 1).data
    whole = pdf_sheets.join(form, [good], upright=blank, wide=blank)
    words = [p.extract_text() for p in PdfReader(io.BytesIO(whole)).pages]
    assert words[0].strip() == "Form" and "Plan" in words[1] and "label" in words[1]
    assert pdf_sheets.join(form, [b"%PDF-1.7 nonsense"], upright=blank, wide=blank) == b""


def test_a_huge_photo_is_named_not_printed(bare):
    _add(bare, "big.png", _photo(size=(5100, 5000), fmt="PNG"))
    form, _sheets = _split(_print(bare))
    assert "big.png: it is too large to print here" in form


def test_sheets_that_would_fill_the_memory_are_left_out(bare, monkeypatch):
    monkeypatch.setattr(form_files, "MAX_BYTES", 10)
    _add(bare, "one.jpg", _photo())
    form, sheets = _split(_print(bare))
    assert not sheets and "one.jpg: the files are too large to print together" in form


def test_a_second_form_at_the_same_moment_does_not_wait_long(bare, monkeypatch):
    monkeypatch.setattr(form_files, "WAIT", 0)
    _add(bare, "one.jpg", _photo())
    with form_files._one:
        form, sheets = _split(_print(bare))
    assert not sheets and "one.jpg: the portal was busy" in form


def test_the_file_store_losing_a_file_does_not_stop_the_form(bare):
    f = _add(bare, "lost.jpg", _photo())
    f.file.storage.delete(f.file.name)
    form, _sheets = _split(_print(bare))
    assert "lost.jpg: the file could not be opened" in form


# --- How it is laid out -------------------------------------------------------------------


def test_a_photo_is_upright_and_carries_nothing_hidden():
    from PIL import Image

    exif = Image.Exif()
    exif[0x0112] = 6  # the camera was held on its side
    exif[0x010F] = "CameraMaker"
    raw = _photo(size=(80, 40), exif=exif)
    assert b"CameraMaker" in raw
    sheet = pdf_sheets.photo(raw).data
    assert b"CameraMaker" not in sheet and b"Exif" not in sheet
    (picture,) = PdfReader(io.BytesIO(sheet)).pages[0].images
    assert picture.image.size == (40, 80)


def _pixels(raw):
    (picture,) = PdfReader(io.BytesIO(pdf_sheets.photo(raw).data)).pages[0].images
    return picture.image.convert("L")


def test_pictures_of_every_kind_print_as_they_look():
    from PIL import Image, ImageDraw

    def png(img, **kw):
        out = io.BytesIO()
        img.save(out, "PNG", **kw)
        return out.getvalue()

    assert _pixels(png(Image.new("RGBA", (20, 20), (0, 0, 0, 0)))).getpixel((9, 9)) > 250
    assert 120 < _pixels(png(Image.new("I;16", (20, 20), 32768))).getpixel((9, 9)) < 136
    # A two-color scan of a plan: thin lines get lighter when it shrinks, never vanish.
    plan = Image.new("1", (3300, 400), 1)
    for x in range(50, 3300, 130):
        ImageDraw.Draw(plan).line([(x, 0), (x, 400)], fill=0)
    small = _pixels(png(plan))
    dark = [small.getpixel((x, 90)) < 200 for x in range(small.width)]
    lines = sum(a and not b for a, b in zip(dark, [False, *dark], strict=False))
    assert lines == len(range(50, 3300, 130))


def test_odd_camera_data_does_not_stop_a_photo():
    from PIL import Image

    exif = Image.Exif()
    exif[0x0112] = 6
    raw = bytearray(_photo(exif=exif))
    at = raw.index(b"\x01\x12\x00\x03")
    raw[at + 2 : at + 8] = b"\x00\x02\xff\xff\xff\xff"
    assert pdf_sheets.photo(bytes(raw)).printed == 1


def test_a_panorama_prints_and_a_broken_mark_costs_only_itself():
    from pypdf.generic import NullObject

    assert pdf_sheets.photo(_photo(size=(12000, 3000))).printed == 1

    def broken(writer):
        note = DictionaryObject({NameObject("/AP"): NullObject()})
        writer.pages[0][NameObject("/Annots")] = ArrayObject([NullObject(), note])

    assert pdf_sheets.sheets(_pdf("Plan", edit=broken), 5).printed == 1


def test_a_wide_page_gets_a_sheet_on_its_side_and_nothing_is_enlarged():
    across, up, scale, *_ = pdf_sheets.fit(1224, 792)
    assert (across, up) == (792, 612) and scale < 1
    assert pdf_sheets.fit(200, 300)[2] == 1.0

    def turn(writer):
        writer.pages[0].rotate(90)

    made = pdf_sheets.sheets(_pdf("Turned", edit=turn), 5)
    assert (made.printed, made.total) == (1, 1)
    page = PdfReader(io.BytesIO(made.data)).pages[0]
    assert (page.mediabox.width, page.mediabox.height) == (792, 612)


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_a_turned_page_lands_inside_its_sheet(turn):
    (a, b, c, d, e, f), width, height = pdf_sheets._turned((10, 20, 110, 320), turn)
    at = [(x * a + y * c + e, x * b + y * d + f) for x in (10, 110) for y in (20, 320)]
    assert (min(p[0] for p in at), min(p[1] for p in at)) == (0, 0)
    assert (max(p[0] for p in at), max(p[1] for p in at)) == (width, height)


def test_marks_on_a_plan_are_printed_and_links_and_scripts_are_not():
    def mark(writer):
        def note(kind, words, flags=4):
            look = DecodedStreamObject()
            look.set_data(f"BT /F1 9 Tf ({words}) Tj ET".encode())
            look[NameObject("/BBox")] = RectangleObject([0, 0, 50, 10])
            look[NameObject("/Resources")] = writer.pages[0]["/Resources"]
            return DictionaryObject(
                {
                    NameObject("/Subtype"): NameObject(kind),
                    NameObject("/F"): NumberObject(flags),
                    NameObject("/Rect"): ArrayObject(FloatObject(v) for v in (100, 100, 200, 120)),
                    NameObject("/AP"): DictionaryObject(
                        {NameObject("/N"): writer._add_object(look)}
                    ),
                }
            )

        notes = [note("/FreeText", "new fence"), note("/FreeText", "secret", 2)]
        notes.append(note("/Link", "clickhere"))
        writer.pages[0][NameObject("/Annots")] = ArrayObject(notes)
        script = {"/S": NameObject("/JavaScript"), "/JS": TextStringObject("app.alert('x')")}
        writer.root_object[NameObject("/OpenAction")] = DictionaryObject(
            {NameObject(k): v for k, v in script.items()}
        )

    made = pdf_sheets.sheets(_pdf("Plan", edit=mark), 5)
    reader = PdfReader(io.BytesIO(made.data))
    page = reader.pages[0]
    text = page.extract_text()
    assert "Plan" in text and "new fence" in text
    assert "secret" not in text and "clickhere" not in text
    assert "/Annots" not in page and "/OpenAction" not in reader.trailer["/Root"]
    assert b"app.alert" not in made.data


def test_files_and_details_hidden_in_a_pdf_stay_behind_and_its_fonts_do_not():
    from PIL import Image

    exif = Image.Exif()
    exif[0x010F] = "CameraMaker"

    def hide(writer):
        def stream(data, **entries):
            made = DecodedStreamObject()
            made.set_data(data)
            made.update({NameObject(f"/{k}"): v for k, v in entries.items()})
            return writer._add_object(made)

        resources = writer.pages[0]["/Resources"].get_object()
        fonts = resources["/Font"].get_object()
        (name, *_rest) = fonts
        fonts[NameObject("/JS")] = fonts.raw_get(name)  # a font may have any name
        resources[NameObject("/Attached")] = stream(b"attached-file")
        jpeg = NameObject("/DCTDecode")
        named = writer._add_object(jpeg)  # the filter may be a reference, alone or in a list
        pictures = {
            NameObject(name): stream(
                _photo(exif=exif),
                Subtype=NameObject("/Image"),
                Width=NumberObject(80),
                Height=NumberObject(40),
                ColorSpace=NameObject("/DeviceRGB"),
                BitsPerComponent=NumberObject(8),
                Filter=packed,
                Metadata=stream(b"where-it-was-taken"),
            )
            for name, packed in (("/Pic", jpeg), ("/Pic2", named), ("/Pic3", ArrayObject([named])))
        }
        resources[NameObject("/XObject")] = DictionaryObject(pictures)

    raw = _pdf("Plan", edit=hide)
    hidden = (b"attached-file", b"CameraMaker", b"where-it-was-taken")
    assert all(words in raw for words in hidden)
    made = pdf_sheets.sheets(raw, 5)
    page = PdfReader(io.BytesIO(made.data)).pages[0]
    assert not any(words in made.data for words in hidden)
    assert "Plan" in page.extract_text()
    drawing = page["/Resources"]["/XObject"]["/Page"]["/Resources"]
    assert "/JS" in drawing["/Font"]
    assert drawing["/XObject"]["/Pic"].decode_as_image().size == (80, 40)


# --- Where else the form goes -------------------------------------------------------------


def test_the_mailed_form_stays_short_and_says_where_the_plans_are(bare):
    """Five sheets fit an envelope: attachments would raise its postage."""
    _add(bare, "plan.pdf", _pdf("a", "b", "c"))
    signoffs.prepare_signoffs(bare["req"], actor=bare["applicant"])
    from arc.models import ArcRequest

    ArcRequest.objects.unscoped("t").filter(pk=bare["req"].pk).update(state="neighbors")
    document = sendable.arc_signoff_form(str(bare["req"].pk), bare["board"])
    pages = [p.extract_text() for p in PdfReader(io.BytesIO(document.render())).pages]
    form, sheets = _split([" ".join(p.split()) for p in pages])
    assert not sheets and "not printed with this copy" in form and len(pages) <= 4


def test_a_scan_of_every_page_still_names_its_request(bare):
    """Someone sends the attachments back too: the code on page one is read."""
    pytest.importorskip("zxingcpp")
    import segno
    from PIL import Image

    ref = paper.reference_for_request(bare["req"]).text
    code = io.BytesIO()
    segno.make(ref, error="m", micro=False).save(code, kind="png", scale=6, border=4)
    first = Image.open(io.BytesIO(code.getvalue())).convert("RGB")
    rest = [Image.new("RGB", (300, 400), "white") for _ in range(12)]
    scan = io.BytesIO()
    first.save(scan, "PDF", save_all=True, append_images=rest)
    assert paper_qr.qr_texts(scan.getvalue(), "application/pdf") == [ref]


def test_the_download_has_the_files_unless_asked_without_and_is_recorded(bare, client):
    _add(bare, "before.jpg", _photo())
    url = reverse("arc_signoff_form", args=[bare["req"].pk])
    client.force_login(bare["applicant"])

    def text(address):
        response = client.get(address)
        assert response.status_code == 200
        return " ".join(p.extract_text() for p in PdfReader(io.BytesIO(response.content)).pages)

    assert "Attachment 1 of 1" not in text(url + "?files=0")
    downloads = AuditEvent.objects.filter(action="attachment.downloaded")
    assert not downloads.exists()
    assert "Attachment 1 of 1" in text(url)
    event = downloads.get()
    assert event.metadata["view"] == "paper form" and event.actor_id == bare["applicant"].pk
    page = client.get(reverse("arc_detail", args=[bare["req"].pk])).content.decode()
    assert 'data-testid="signoff-form-alone"' in page


@pytest.mark.parametrize("who", ["neighbor", "outsider"])
def test_nobody_elses_plans_come_with_the_form(bare, client, who):
    _add(bare, "before.jpg", _photo())
    client.force_login(bare[who])
    url = reverse("arc_signoff_form", args=[bare["req"].pk])
    assert client.get(url).status_code in (403, 404)
    assert not AuditEvent.objects.filter(action="attachment.downloaded").exists()


def test_a_blank_application_is_as_before(w):
    from core.tests.pdftext import pdf_text

    ref = paper.issue_application_reference(w["applicant_lot"], None, w["board"])
    text = " ".join(pdf_text(signoffs.application_form_pdf(ref)).split())
    assert "Please attach a drawing" in text and "every page" in text
