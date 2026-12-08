"""The leaf mark in every color scheme (D182): every scheme has every icon
file, the files are in the scheme's accent, and the favicon, header logo and
manifest links resolve."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from django.conf import settings
from django.contrib.staticfiles import finders
from django.urls import reverse
from PIL import Image

from community.tests.factories import LotFactory, make_member
from core import appearance, palettes, scheme_icons

pytestmark = pytest.mark.django_db
ROOT = Path(settings.BASE_DIR) / "static"


@pytest.mark.parametrize("palette", palettes.PALETTES, ids=lambda p: p.key)
def test_every_scheme_has_every_icon_file_in_its_accent(palette):
    folder = ROOT / scheme_icons.STATIC_DIR / palette.key
    for name, (size, _kind) in scheme_icons.FILES.items():
        assert (folder / name).is_file(), (palette.key, name)
        if size:
            with Image.open(folder / name) as im:
                assert im.size == (size, size), (palette.key, name)
    assert palette.swatch in (folder / "logo.svg").read_text()
    assert palette.swatch in (folder / "favicon.svg").read_text()
    with Image.open(folder / "icon-512.png") as im:
        r, g, b, _ = im.convert("RGBA").getpixel((256, 40))
        assert f"#{r:02x}{g:02x}{b:02x}" == palette.swatch


def test_the_icon_files_are_the_scripts_output_for_the_current_palettes():
    """New palette, new icons: run scripts/make_scheme_icons.py."""
    for p in palettes.PALETTES:
        assert (ROOT / "img/schemes" / p.key / "logo.svg").read_text() == scheme_icons.logo_svg(
            p.swatch
        )


def _logged_in(client, **kwargs):
    user = make_member(lots=[LotFactory()], **kwargs)
    client.force_login(user)
    return user


def test_the_header_logo_and_tab_icon_follow_the_persons_scheme(client):
    me = _logged_in(client)
    appearance.set_personal(me, mode="system", scheme="rose")
    page = client.get(reverse("my_profile")).content.decode()
    assert "img/schemes/rose/logo.svg" in page
    assert reverse("scheme_favicon") + "?s=rose" in page
    icon = client.get(reverse("scheme_favicon"), {"s": "rose"})
    assert icon.status_code == 200 and palettes.BY_KEY["rose"].swatch in icon.content.decode()
    assert client.get(reverse("scheme_favicon"), {"s": "nope"}).status_code == 404
    assert client.get(reverse("scheme_favicon")).status_code == 404


def test_every_linked_icon_resolves(client):
    _logged_in(client)
    page = client.get(reverse("my_profile")).content.decode()
    import re

    for path in re.findall(r'(?:src|href)="(/static/img/schemes/[^"]+)"', page):
        assert finders.find(path.removeprefix("/static/")), path


def test_the_manifest_and_home_screen_icon_follow_the_site_default_not_the_person(client):
    me = _logged_in(client)
    appearance.set_personal(me, mode="system", scheme="rose")
    manifest = json.loads(client.get(reverse("pwa_manifest")).content)
    sources = [i["src"] for i in manifest["icons"]]
    assert sources and all("/schemes/oak/" in s for s in sources)  # production: Oak Green
    for src in sources:
        assert finders.find(src.removeprefix("/static/")), src
    assert manifest["theme_color"] == palettes.BY_KEY["oak"].swatch
    page = client.get(reverse("my_profile")).content.decode()
    assert 'rel="apple-touch-icon" href="/static/img/schemes/oak/apple-touch-icon.png"' in page


def test_the_test_boxs_installed_app_is_blue(client, settings):
    settings.ENVIRONMENT = "test"
    _logged_in(client)
    manifest = json.loads(client.get(reverse("pwa_manifest")).content)
    assert all("/schemes/creek/" in i["src"] for i in manifest["icons"])


def test_letters_and_pdfs_keep_the_oak_green_letterhead():
    from community import branding

    assert branding.DEFAULT_SVG == "logo-default.svg"
    assert "#1f5a43" in (ROOT / "img" / branding.DEFAULT_SVG).read_text()
