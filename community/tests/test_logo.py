"""The logo (D126): upload checks (script-bearing SVG refused), the default
leaf logo when none is uploaded, and the logo in the menu, on the sign-in page,
as the tab and app icon, in HTML emails and at the top of PDFs."""

import io

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.mail import EmailMultiAlternatives
from django.template import Context, Template
from django.urls import reverse
from PIL import Image

from audit.models import AuditEvent
from community import branding
from community.models import BrandLogo, Role
from community.tests.factories import LotFactory, make_member
from core import pdf
from core.policy import SYSTEM

pytestmark = pytest.mark.django_db

GOOD_SVG = (
    b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg" '
    b'xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape" viewBox="0 0 40 20">'
    b'<metadata>editor junk</metadata><g inkscape:label="x" style="fill:#123456;filter:url(#f)">'
    b'<rect width="40" height="20" fill="#336699"/></g></svg>'
)


def png_upload(name="logo.png", size=(300, 150), color=(200, 30, 30, 255)):
    out = io.BytesIO()
    Image.new("RGBA", size, color).save(out, "PNG")
    return SimpleUploadedFile(name, out.getvalue(), content_type="image/png")


def jpeg_upload(name="logo.jpg", size=(400, 400)):
    out = io.BytesIO()
    Image.new("RGB", size, (10, 90, 60)).save(out, "JPEG")
    return SimpleUploadedFile(name, out.getvalue(), content_type="image/jpeg")


def svg_upload(data=GOOD_SVG, name="logo.svg"):
    return SimpleUploadedFile(name, data, content_type="image/svg+xml")


@pytest.fixture
def board(settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    }
    return make_member(board=True, lots=[LotFactory(street_address="1 Alpha Way")])


# --- Upload validation ------------------------------------------------------------------


OPEN = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1 1"'


@pytest.mark.parametrize(
    "svg",
    [
        OPEN + b"><script>alert(1)</script></svg>",
        OPEN + b' onload="alert(1)"/>',
        OPEN + b'><rect onclick="x()"/></svg>',
        OPEN + b"><foreignObject><body/></foreignObject></svg>",
        b'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
        b'viewBox="0 0 1 1"><use xlink:href="http://evil.example/x.svg#a"/></svg>',
        OPEN + b'><a href="javascript:x()"><rect/></a></svg>',
        OPEN + b'><image href="x.png"/></svg>',
        OPEN + b'><rect fill="javascript:x()"/></svg>',
        OPEN + b'><rect style="fill:url(http://evil.example/a)"/></svg>',
        OPEN + b'><animate attributeName="x"/></svg>',
        OPEN + b"><style>*{}</style></svg>",
        b'<!DOCTYPE svg [<!ENTITY x "boom">]><svg xmlns="http://www.w3.org/2000/svg" '
        b'viewBox="0 0 1 1"><title>&x;</title></svg>',
        b"<html><script>alert(1)</script></html>",
        b"not xml at all",
    ],
    ids=[
        "script",
        "onload",
        "onclick",
        "foreignobject",
        "use-link",
        "anchor-javascript",
        "image",
        "fill-javascript",
        "style-url",
        "animate",
        "style-element",
        "entity",
        "html",
        "garbage",
    ],
)
def test_script_bearing_or_broken_svg_is_refused(board, svg):
    with pytest.raises(branding.BrandingError):
        branding.set_logo(svg_upload(svg), actor=board)
    assert not BrandLogo.objects.exists()


def test_a_clean_svg_is_kept_and_editor_leftovers_are_dropped(board):
    row = branding.set_logo(svg_upload(), actor=board)
    stored = branding.logo_bytes().decode()
    assert row.content_type == "image/svg+xml" and (row.width, row.height) == (40, 20)
    assert "<rect" in stored and "editor junk" not in stored and "inkscape" not in stored
    assert "url(" not in stored and "fill:#123456" in stored  # the unsafe filter went, not the fill


def test_raster_logos_are_re_saved_as_png_without_metadata(board):
    row = branding.set_logo(jpeg_upload(), actor=board)
    assert row.content_type == "image/png"
    with Image.open(io.BytesIO(branding.logo_bytes())) as stored:
        assert stored.format == "PNG" and not stored.getexif()


def test_size_limits_and_types(board):
    too_big = SimpleUploadedFile("big.svg", b"<svg " + b" " * branding.MAX_SVG_BYTES + b"/>")
    with pytest.raises(branding.BrandingError, match="KB"):
        branding.set_logo(too_big, actor=board)
    huge_png = SimpleUploadedFile("big.png", b"\x89PNG\r\n\x1a\n" + b"0" * branding.MAX_LOGO_BYTES)
    with pytest.raises(branding.BrandingError, match="MB"):
        branding.set_logo(huge_png, actor=board)
    for upload in (
        SimpleUploadedFile("x.gif", b"GIF89a..."),
        SimpleUploadedFile("x.png", b"<html><script>alert(1)</script>"),
        SimpleUploadedFile("x.png", b"\x89PNG\r\n\x1a\nnot really a png"),
        SimpleUploadedFile("noext", b"abc"),
    ):
        with pytest.raises(branding.BrandingError):
            branding.set_logo(upload, actor=board)
    with pytest.raises(branding.BrandingError, match="only for an SVG"):
        branding.set_logo(png_upload(), raster=png_upload(), actor=board)
    assert not BrandLogo.objects.exists()


def test_a_flagged_file_is_not_used(board, monkeypatch):
    from documents.models import ScanResult

    monkeypatch.setattr(branding, "scan", lambda fileobj: (ScanResult.INFECTED, "test"))
    with pytest.raises(branding.BrandingError, match="malware"):
        branding.set_logo(png_upload(), actor=board)
    with pytest.raises(branding.BrandingError, match="malware"):
        branding.set_logo(svg_upload(), actor=board)
    assert not BrandLogo.objects.exists()


def test_owners_and_managers_cannot_change_it_but_a_sysadmin_can(client, board):
    for user in (make_member(lots=[LotFactory()]), make_member(roles=[Role.MANAGER])):
        client.force_login(user)
        assert (
            client.post(
                reverse("branding_settings"), {"action": "logo_upload", "logo": png_upload()}
            ).status_code
            == 403
        )
    assert not BrandLogo.objects.exists()
    client.force_login(make_member(roles=[Role.SYSADMIN]))
    client.post(reverse("branding_settings"), {"action": "logo_upload", "logo": png_upload()})
    assert BrandLogo.objects.count() == 1


# --- The default ------------------------------------------------------------------------


def test_the_default_leaf_logo_is_used_until_one_is_uploaded(client, board):
    logo = branding.logo()
    assert logo.is_default and logo.url == reverse("branding_logo") and logo.has_raster
    svg = branding.logo_bytes().decode()
    assert "<svg" in svg and "#1f5a43" in svg and "<path" in svg  # the leaf, in the brand green
    assert branding.logo_png()[:8] == b"\x89PNG\r\n\x1a\n"
    assert branding.current_logo() is None
    # The default is square and works at 32 px.
    with Image.open(io.BytesIO(branding.icon_png(32))) as icon:
        assert icon.size == (32, 32)
    # Anonymous: the sign-in page shows it, from the portal itself.
    # Since D182 (0.86.0) the page draws the default leaf in the viewer's color
    # scheme (Oak Green on the live portal), and the tab icon follows it.
    from django.templatetags.static import static

    from core import scheme_icons

    page = client.get(reverse("account_login")).content.decode()
    leaf = static(scheme_icons.static_path("oak", "logo.svg"))
    assert f'src="{leaf}"' in page and "Oak Creek Farms HOA" in page
    assert f'rel="icon" href="{reverse("scheme_favicon")}?s=oak' in page


def test_removing_a_logo_goes_back_to_the_default_and_keeps_the_history(board):
    branding.set_logo(png_upload(), actor=board)
    assert not branding.logo().is_default
    branding.clear_logo(actor=board)
    assert branding.logo().is_default
    assert BrandLogo.objects.count() == 2  # the history stays
    assert {e.action for e in AuditEvent.objects.filter(action__startswith="branding.logo")} == {
        "branding.logo_set",
        "branding.logo_removed",
    }


def test_audit_holds_kind_and_size_only(board):
    branding.set_logo(png_upload("Secret Name.png"), actor=board)
    event = AuditEvent.objects.get(action="branding.logo_set")
    assert event.metadata == {
        "kind": "png",
        "width": 300,
        "height": 150,
        "includes_name": False,
        "has_raster": False,
    }


# --- Where it shows ---------------------------------------------------------------------


def test_a_custom_logo_is_served_publicly_and_shown_in_the_menu_and_sign_in(client, board):
    client.force_login(board)
    response = client.post(
        reverse("branding_settings"),
        {"action": "logo_upload", "logo": png_upload(), "includes_name": ""},
    )
    assert response.status_code == 302
    logo = branding.logo()
    assert not logo.is_default and "?v=" in logo.url
    menu = client.get(reverse("home"), follow=True).content.decode()
    assert f'class="site-logo-img " src="{logo.url}"' in menu or logo.url in menu
    assert "Oak Creek Farms HOA" in menu
    client.logout()
    sign_in = client.get(reverse("account_login")).content.decode()
    assert logo.url in sign_in and f'<link rel="icon" href="{logo.url}"' in sign_in
    served = client.get(reverse("branding_logo"))  # anonymous
    assert served.status_code == 200 and served["Content-Type"] == "image/png"
    assert (
        served["X-Content-Type-Options"] == "nosniff"
        and "sandbox" in served["Content-Security-Policy"]
    )
    assert client.get(reverse("branding_logo") + "?png=1").status_code == 200
    assert client.get(reverse("branding_icon", args=[192])).status_code == 200
    assert client.get("/branding/icon-77.png").status_code == 404


def test_a_logo_that_includes_the_name_prints_no_name_beside_it(client, board):
    branding.set_logo(png_upload(), includes_name=True, actor=board)
    lockup = Template("{% load portal %}{% site_logo %}").render(Context())
    assert "Oak Creek Farms HOA" not in lockup.split("alt=")[0]
    assert 'class="site-logo-name"' not in lockup
    branding.set_logo(png_upload(), includes_name=False, actor=board)
    lockup = Template("{% load portal %}{% site_logo %}").render(Context())
    assert 'class="site-logo-name">Oak Creek Farms HOA<' in lockup


def test_the_site_logo_tag_draws_a_lockup_or_a_mark():
    lockup = Template("{% load portal %}{% site_logo %}").render(Context())
    mark = Template('{% load portal %}{% site_logo "mark" 32 %}').render(Context())
    assert "site-logo-lockup" in lockup and ">Oak Creek Farms HOA<" in lockup
    assert "site-logo-mark" in mark and "site-logo-name" not in mark and 'height="32"' in mark


def test_the_app_icons_follow_an_uploaded_png_logo(client, board):
    client.force_login(board)
    default = client.get(reverse("pwa_manifest")).json()["icons"]
    assert any("icon-192" in i["src"] for i in default)
    branding.set_logo(png_upload(), actor=board)
    icons = client.get(reverse("pwa_manifest")).json()["icons"]
    assert [i["sizes"] for i in icons] == ["192x192", "512x512"]
    assert all(i["src"].startswith("/branding/icon-") for i in icons)
    page = client.get(reverse("home"), follow=True).content.decode()
    assert 'rel="apple-touch-icon" href="/branding/icon-180.png' in page


def test_an_svg_logo_without_a_png_prints_as_vector_and_emails_show_the_name(client, board):
    branding.set_logo(svg_upload(), actor=board)
    logo = branding.logo()
    assert logo.content_type == "image/svg+xml" and not logo.has_raster
    assert branding.logo_png() is None and branding.email_logo() is None
    kind, _svg, _includes_name = branding.pdf_logo()
    assert kind == "svg"  # 0.52.0: PDFs draw the SVG itself, as vector operators
    assert client.get(reverse("branding_logo") + "?png=1").status_code == 404
    assert not branding.has_custom_icons()
    branding.set_logo(svg_upload(), raster=png_upload(), actor=board)  # now with a PNG
    assert branding.logo_png() and branding.email_logo()["cid"] == "site-logo"
    assert branding.pdf_logo()[0] == "svg"  # still drawn from the SVG


def test_the_logo_is_inline_in_an_html_email(board):
    message = EmailMultiAlternatives("Hello", "plain", "portal@example.org", ["a@example.org"])
    src = branding.attach_email_logo(message)
    assert src == "cid:site-logo"
    message.attach_alternative(f'<img src="{src}" alt="">', "text/html")
    raw = message.message().as_string()
    assert "Content-ID: <site-logo>" in raw and "image/png" in raw and "cid:site-logo" in raw
    assert branding.email_logo()["url"].startswith("http")  # the portal's own address
    assert branding.email_logo()["url"].endswith("?png=1")


# --- Paper ------------------------------------------------------------------------------


def _images(data: bytes):
    from pypdf import PdfReader

    return [image for page in PdfReader(io.BytesIO(data)).pages for image in page.images]


def test_the_default_logo_prints_as_vector_in_the_letterhead(board):
    data = pdf.render([*pdf.letterhead("Oak Creek Farms HOA"), ("normal", "x")])
    assert data.startswith(b"%PDF") and _images(data) == []
    assert b"/ExtGState" in data  # the leaf's see-through fill
    plain = pdf.render([("heading", "No logo here")])
    assert _images(plain) == []


def test_an_uploaded_picture_prints_at_full_resolution(board):
    branding.set_logo(jpeg_upload(), actor=board)
    (_style, block), *_ = pdf.letterhead("Oak Creek Farms HOA")
    assert isinstance(block.logo, pdf.LogoBlock)
    assert (block.logo.width_px, block.logo.height_px) == (400, 400) and block.logo.alpha is None
    assert len(_images(pdf.render([("letterhead", block), ("normal", "x")]))) == 1


def test_letters_statements_and_reports_carry_the_letterhead(board):
    """The real documents, not just the writer: each starts with the shared
    letterhead, and the text paragraphs the callers build stay text only."""
    import datetime

    from django.utils import timezone

    from ledger import cashflow, letters, services
    from ledger.models import EntryKind, LetterKind

    lot = LotFactory()
    make_member(lots=[lot])
    services.post_charge(
        lot=lot,
        kind=EntryKind.OTHER_CHARGE,
        amount_cents=12345,
        description="Gate repair share",
        posted_on=timezone.localdate() - datetime.timedelta(days=40),
        actor=SYSTEM,
    )
    paras, _balance = letters.statement_paragraphs(lot)
    assert paras[0][0] == "letterhead"
    assert all(isinstance(t, str) for s_, t in paras if s_ not in ("qr", "letterhead", "address"))
    branding.set_logo(png_upload(), actor=board)
    statement = letters.statement_pdf(lot)
    notice = letters.notice_pdf(lot, LetterKind.FIRST)
    assert len(_images(statement)) == 1 and _images(notice)  # one picture, shared
    from pypdf import PdfReader

    assert len(PdfReader(io.BytesIO(statement)).pages) == 1  # still one page with the logo
    from types import SimpleNamespace

    report = cashflow.pdf(SimpleNamespace(rows=[], notes=("A note",)), title="Cash-flow forecast")
    assert len(_images(report)) == 1


def test_the_pdf_writer_takes_only_real_pixels_and_steps():
    with pytest.raises(ValueError):
        pdf.LogoBlock(2, 2, b"short")
    with pytest.raises(ValueError):
        pdf.LogoBlock(2, 2, b"0" * 12, alpha=b"1")
    with pytest.raises(TypeError):
        pdf.render([("letterhead", "(not a block)")])
    with pytest.raises(ValueError):
        pdf.VectorLogo((0, 0, 1, 1), (("Do", 1),))  # only drawing operators
    with pytest.raises(ValueError):
        pdf.VectorLogo((0, 0, 1, 1), (("m", "1) Tj (x", 0),))  # only numbers
    with pytest.raises(ValueError):
        pdf.VectorLogo((0, 0, 1, 1), (("q",),))  # balanced


def test_the_branding_page_previews_the_logo_and_offers_the_default(client, board):
    client.force_login(board)
    page = client.get(reverse("branding_settings")).content.decode()
    assert 'data-testid="logo-card"' in page and "The default logo is in use" in page
    assert "Use the default logo" not in page  # nothing to go back from yet
    client.post(
        reverse("branding_settings"),
        {"action": "logo_upload", "logo": svg_upload(), "includes_name": "on"},
    )
    page = client.get(reverse("branding_settings")).content.decode()
    assert "Your uploaded logo is in use (40 \u00d7 20, SVG" in page
    assert "show the association's name only" in page  # no PNG for letters and emails
    assert "Use the default logo" in page
    client.post(reverse("branding_settings"), {"action": "logo_default"})
    assert branding.logo().is_default
    bad = client.post(
        reverse("branding_settings"),
        {"action": "logo_upload", "logo": svg_upload(OPEN + b"><script/></svg>")},
        follow=True,
    )
    assert "was not used" in bad.content.decode()


# --- The public pictures are drawn once, then served from memory (EXP-003) -----------------


def test_icons_and_logo_are_rendered_once_per_logo_and_carry_an_etag(client, board, monkeypatch):
    branding.set_logo(png_upload(), actor=board)
    drawn, read = [], []
    real_icon, real_read = branding.icon_png, branding._read
    monkeypatch.setattr(branding, "icon_png", lambda size: drawn.append(size) or real_icon(size))
    monkeypatch.setattr(branding, "_read", lambda field: read.append(1) or real_read(field))
    url = reverse("branding_icon", args=[512])
    first = client.get(url)
    assert first.status_code == 200 and first["ETag"] and "public" in first["Cache-Control"]
    for n in range(5):  # a query string gets past an edge cache, not this one
        again = client.get(f"{url}?n={n}")
        assert again.content == first.content and again["ETag"] == first["ETag"]
    assert drawn == [512]
    before = len(read)
    for _ in range(3):
        client.get(reverse("branding_logo") + "?x=1")
    assert len(read) == before + 1  # the stored logo is read once
    not_modified = client.get(url, HTTP_IF_NONE_MATCH=first["ETag"])
    assert not_modified.status_code == 304 and not_modified.content == b""
    assert not_modified["ETag"] == first["ETag"]
    # A new logo is a new picture: drawn again, with a new ETag.
    branding.set_logo(png_upload(color=(10, 200, 30, 255)), actor=board)
    changed = client.get(url, HTTP_IF_NONE_MATCH=first["ETag"])
    assert changed.status_code == 200 and changed["ETag"] != first["ETag"]
    assert drawn == [512, 512]


def test_an_svg_logo_without_a_png_still_answers_404_for_the_png(client, board):
    branding.set_logo(svg_upload(), actor=board)
    for _ in range(2):
        assert client.get(reverse("branding_logo") + "?png=1").status_code == 404
    assert client.get(reverse("branding_logo"))["Content-Type"] == "image/svg+xml"
