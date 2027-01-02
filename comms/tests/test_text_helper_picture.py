"""The texting number's contact card shows the helper a person picked (owner
2027-01-02: "can the vCard / text message logo update with whatever helper's
picture they pick, rather than the logo?"). Fictional data only."""

# ruff: noqa: F811 - pytest fixtures imported by name

import io
import json
from unittest import mock

import pytest
from django.urls import reverse
from PIL import Image

from comms import helper_pictures, text_info
from comms.tests.test_sms import _opt_in, fake, sms_on, w  # noqa: F401 - fixtures
from comms.tests.test_text_info import _photo, no_logo, number  # noqa: F401 - fixtures
from community import assistant, branding, helpers
from community.tests.factories import LotFactory, make_member
from community.tests.test_logo import png_upload
from core import features, palettes
from core.policy import SYSTEM

pytestmark = pytest.mark.django_db
NOTE = 'data-testid="helper-card-note"'


@pytest.fixture
def assistant_on():
    with mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"):
        features.set_feature(assistant.FEATURE, True, actor=SYSTEM)
        yield


def _pick(user, key, scheme=None):
    user.helper = key
    if scheme is not None:
        user.color_scheme = scheme
    user.save(update_fields=["helper", "color_scheme"])


def test_every_helper_has_a_picture_of_its_drawing_today():
    """A new or changed drawing: run scripts/make_helper_pictures.py."""
    sources = json.loads((helper_pictures.OUT / "sources.json").read_text())
    assert sources == {key: helper_pictures.source_hash(key) for key in helpers.HELPERS}
    seen = set()
    for key in helpers.HELPERS:
        data = helper_pictures.picture(key, "#dcebe2")
        with Image.open(io.BytesIO(data)) as img:
            assert img.format == "PNG" and img.mode == "RGB"  # nothing see-through
            assert img.size == (helper_pictures.SIZE,) * 2
            assert img.getpixel((2, 2)) == (0xDC, 0xEB, 0xE2)
        assert len(data) < 120_000  # a phone opens the card at once
        seen.add(data)
    assert len(seen) == len(helpers.HELPERS)


def test_duncan_and_lilly_are_both_in_the_one_picture():
    art = helpers._art()["art"]
    source = helper_pictures.source("duncan_lilly")
    for dog in ("duncan", "lilly"):
        assert art[dog].split("</g>", 1)[1] in source


def test_the_card_has_the_helper_each_person_picked(
    client, w, sms_on, fake, number, no_logo, assistant_on
):
    owner, other = w["owner"], make_member(lots=[LotFactory()])
    for key in helpers.HELPERS:
        _pick(owner, key, "rose")
        tint = palettes.BY_KEY["rose"].tokens("light")["--green-100"]
        assert _photo(client, owner) == helper_pictures.picture(key, tint)
        assert _photo(client, other) == branding.icon_png(192)  # never someone else's pick
    _pick(owner, "rusty", "")
    green = palettes.BY_KEY[palettes.DEFAULT_SCHEME].tokens("light")["--green-100"]
    assert _photo(client, owner) == helper_pictures.picture("rusty", green)


def test_the_picked_helper_wins_over_the_boards_logo(
    client, w, sms_on, fake, number, no_logo, assistant_on, settings
):
    settings.STORAGES = {
        **settings.STORAGES,
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    }
    branding.set_logo(png_upload(), actor=make_member(board=True, lots=[LotFactory()]))
    logo = _photo(client, w["owner"])
    _pick(w["owner"], "benny")
    assert _photo(client, w["owner"]) != logo
    _pick(w["owner"], "")
    assert _photo(client, w["owner"]) == logo


def test_no_pick_an_old_pick_or_no_assistant_keeps_the_leaf(
    client, w, sms_on, fake, number, no_logo, assistant_on
):
    leaf = (branding.STATIC_DIR / "schemes" / "rose" / "icon-192.png").read_bytes()
    for key in ("", "gone"):  # the community's default is nobody's own pick
        _pick(w["owner"], key, "rose")
        assert _photo(client, w["owner"]) == leaf
    _pick(w["owner"], "rusty", "rose")
    features.set_feature(assistant.FEATURE, False, actor=SYSTEM)
    assert _photo(client, w["owner"]) == leaf


def test_my_profile_offers_the_card_again_beside_the_helper(
    client, w, sms_on, fake, number, assistant_on
):
    client.force_login(w["owner"])
    page = client.get(reverse("my_profile")).content.decode()
    assert 'data-testid="helper-card"' in page and NOTE not in page  # gets no texts
    _opt_in(w["owner"], "215-555-0123", fake)
    page = client.get(reverse("my_profile")).content.decode()
    assert "Pick a helper by name" in page and "helper-card-add" in page
    assert "add it again to get the usual picture back" in page
    page = client.post(reverse("helper_save"), {"helper": "rusty"}, follow=True).content.decode()
    note = page[page.index(NOTE) :][:600]
    assert "shows Rusty. If you added it before, add it again" in note
    assert reverse("text_contact") in note


def test_someone_who_only_texts_the_helper_gets_the_note(w, monkeypatch, number, sms_on, fake, rf):
    """Every text switch off, and the helper still answers their texts (SIR-701)."""
    request = rf.get("/")
    request.user = w["owner"]
    monkeypatch.setattr("community.services.text_choices", lambda _u: {"urgent": False})
    monkeypatch.setattr("community.services.confirmed_number", lambda _pk: "+12155550123")
    monkeypatch.setattr("comms.sms_helper.available", lambda _r: False)
    assert text_info.card_note(request) is None
    monkeypatch.setattr("comms.sms_helper.available", lambda _r: True)
    assert text_info.card_note(request) == {"shows": ""}


def test_a_changed_color_marks_the_pictures_old(monkeypatch):
    before = helper_pictures.source_hash("rusty")
    monkeypatch.setattr(helper_pictures, "defs", lambda: "<other/>")
    assert helper_pictures.source_hash("rusty") != before


def test_the_note_is_silent_without_a_sending_number(w, sms_on, fake, number, settings, rf):
    _opt_in(w["owner"], "215-555-0123", fake)
    request = rf.get("/")
    request.user = w["owner"]
    assert text_info.card_note(request) == {"shows": ""}
    settings.SMS_FROM = ""
    assert text_info.card_note(request) is None


def test_the_last_setup_page_offers_the_card_after_a_pick(
    client, w, sms_on, fake, number, assistant_on
):
    _opt_in(w["owner"], "215-555-0123", fake)
    client.force_login(w["owner"])
    url = reverse("owner_setup_step", args=["done"])
    assert NOTE not in client.get(url).content.decode()
    _pick(w["owner"], "plain")
    assert "shows the help bubble" in client.get(url).content.decode()
