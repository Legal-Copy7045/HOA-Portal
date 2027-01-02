"""D-TEXT-CHOICES (owner 2026-12-22): the number our texts come from, its
contact card, and the texting terms and privacy page that opens without
signing in. Fictional data only."""

# ruff: noqa: F811 - pytest fixtures imported by name

import base64
import io
import re

import pytest
from django.urls import reverse
from PIL import Image

from comms import sms, text_info, texts
from comms.tests.test_sms import (  # noqa: F401 - fixtures
    _opt_in,
    _profile,
    fake,
    sms_on,
    w,
)
from community import branding
from community import services as community
from community.models import CommunityProfile, ContactProfile, Role
from community.tests.factories import LotFactory, make_member
from community.tests.test_logo import png_upload
from core import palettes
from core.models import FeatureSetting
from core.scoping import system_access

pytestmark = pytest.mark.django_db
FROM, SHOWN = "+12155550100", "(215) 555-0100"


@pytest.fixture
def number(settings):
    settings.SMS_FROM = FROM


def _unfold(body: str) -> list[str]:
    return body.replace("\r\n ", "").split("\r\n")


def _contact(**fields):
    profile = CommunityProfile.get()
    for name, value in fields.items():
        setattr(profile, name, value)
    profile.save()


def test_my_profile_names_the_number_and_offers_the_contact_card(client, w, sms_on, fake, number):
    _opt_in(w["owner"], "215-555-0123", fake)
    client.force_login(w["owner"])
    page = client.get(reverse("my_profile")).content.decode()
    assert SHOWN in page and reverse("text_contact") in page
    card = page[page.index('data-testid="text-choices"') :]
    assert card.index('data-testid="text-sender"') < card.index('data-testid="text-choices-form"')


def test_without_a_sending_number_nothing_is_offered(client, w, sms_on, fake, settings):
    settings.SMS_FROM = ""
    _opt_in(w["owner"], "215-555-0123", fake)
    client.force_login(w["owner"])
    page = client.get(reverse("my_profile")).content.decode()
    assert "Our texts come from" not in page and reverse("text_contact") not in page
    assert client.get(reverse("text_contact")).status_code == 404


def test_the_contact_card_opens_on_a_phone(client, w, sms_on, fake, number, settings):
    _contact(signin_help_contact="Board: board@example.org or (555) 010-0142")
    client.force_login(w["owner"])
    response = client.get(reverse("text_contact"))
    assert response["Content-Type"].startswith("text/vcard")
    assert response["Cache-Control"] == "private, no-store"
    body = response.content.decode()
    assert all(len(line.encode()) <= 75 for line in body.split("\r\n"))
    lines = _unfold(body)
    assert lines[:2] == ["BEGIN:VCARD", "VERSION:3.0"] and lines[-2:] == ["END:VCARD", ""]
    assert f"FN:{settings.SITE_NAME}" in lines and f"TEL;TYPE=CELL:{FROM}" in lines
    # The name is the first name, and no company line repeats it (owner 2027-01-02).
    assert f"N:;{settings.SITE_NAME};;;" in lines
    assert not [line for line in lines if line.startswith(("ORG", "X-ABSHOWAS"))]
    assert "EMAIL;TYPE=INTERNET:board@example.org" in lines
    assert f"URL:{settings.PORTAL_BASE_URL}" in lines
    photo = next(line for line in lines if line.startswith("PHOTO"))
    assert base64.b64decode(photo.split(":", 1)[1]).startswith(b"\x89PNG")
    # Nothing about the person who downloads it.
    assert w["owner"].email not in body


@pytest.mark.parametrize(
    ("signin", "letters", "expected"),
    [
        ("", "", ""),
        ("Call (555) 010-0142", "", ""),
        ("Call (555) 010-0142", "accounts@example.org, (555) 010-0100", "accounts@example.org"),
        ("board@example.org.", "accounts@example.org", "board@example.org"),
    ],
)
def test_the_cards_email_is_the_boards_contact(signin, letters, expected):
    _contact(signin_help_contact=signin, letter_contact=letters)
    assert text_info.board_email() == expected


def test_a_name_cannot_add_a_line_to_the_card(w, settings, number):
    settings.SITE_NAME = "Lakeview, East; HOA\r\nTEL:+19995550000 \\ " + "\u00e9" * 60
    body = text_info.vcard(w["owner"])
    assert all(len(line.encode()) <= 75 for line in body.split("\r\n"))
    lines = _unfold(body)
    assert [line for line in lines if line.startswith("TEL")] == [f"TEL;TYPE=CELL:{FROM}"]
    assert any(line.startswith("FN:Lakeview\\, East\\; HOA TEL:+1999") for line in lines)


def _photo(client, user) -> bytes:
    client.force_login(user)
    lines = _unfold(client.get(reverse("text_contact")).content.decode())
    photo = next(line for line in lines if line.startswith("PHOTO"))
    return base64.b64decode(photo.split(":", 1)[1])


@pytest.fixture
def no_logo():
    branding._forget_logo()
    yield
    branding._forget_logo()


def test_the_cards_picture_has_the_persons_own_color_scheme(
    client, w, sms_on, fake, number, no_logo
):
    """Owner 2027-01-02: the leaf in the scheme picked under Appearance, each
    person their own; no pick, or one that no longer exists, is the green."""
    owner, other = w["owner"], make_member(lots=[LotFactory()])
    green = branding.icon_png(192)
    seen = set()
    for scheme in palettes.BY_KEY:
        owner.color_scheme = scheme
        owner.save(update_fields=["color_scheme"])
        photo = _photo(client, owner)
        with Image.open(io.BytesIO(photo)) as img:
            assert img.format == "PNG" and img.size == (192, 192)
            accent = "#{:02x}{:02x}{:02x}".format(*img.convert("RGB").getpixel((96, 8)))
        assert accent == palettes.BY_KEY[scheme].swatch.lower(), scheme
        seen.add(photo)
        assert _photo(client, other) == green  # never someone else's choice
    assert len(seen) == len(palettes.BY_KEY)
    for scheme in ("", "gone"):
        owner.color_scheme = scheme
        owner.save(update_fields=["color_scheme"])
        assert _photo(client, owner) == green


def test_the_boards_own_logo_is_the_cards_picture_in_every_scheme(
    client, w, sms_on, fake, number, no_logo, settings
):
    settings.STORAGES = {
        **settings.STORAGES,
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    }
    branding.set_logo(png_upload(), actor=make_member(board=True, lots=[LotFactory()]))
    w["owner"].color_scheme = "rose"
    w["owner"].save(update_fields=["color_scheme"])
    with Image.open(io.BytesIO(_photo(client, w["owner"]))) as img:
        assert img.convert("RGB").getpixel((96, 96)) == (200, 30, 30)


def test_a_logo_without_a_picture_file_leaves_the_persons_leaf(w, number, monkeypatch):
    """An uploaded SVG alone has no picture a phone can show (SIR-101)."""
    monkeypatch.setattr(branding, "current_logo", lambda: object())
    monkeypatch.setattr(branding, "has_custom_icons", lambda: False)
    w["owner"].color_scheme = "rose"
    leaf = branding.STATIC_DIR / "schemes" / "rose" / "icon-192.png"
    assert text_info._picture(w["owner"]) == leaf.read_bytes()


def test_the_contact_card_is_for_signed_in_people_while_texts_are_on(client, w, fake, number):
    client.force_login(w["owner"])
    assert client.get(reverse("text_contact")).status_code == 404  # texts off
    client.logout()
    FeatureSetting.objects.create(key="sms", enabled=True)
    assert client.get(reverse("text_contact")).status_code == 302  # to sign-in
    client.force_login(w["owner"])
    assert client.get(reverse("text_contact")).status_code == 200


def test_the_terms_open_without_signing_in_and_before_texts_are_on(client, number):
    _contact(signin_help_contact="board@example.org", letter_contact="manager@example.org")
    response = client.get(reverse("text_terms"))
    page = " ".join(response.content.decode().split())
    assert response.status_code == 200
    # What the phone companies look for before they carry the texts.
    for words in (
        "Message and data rates may apply",
        "no more than 4 a month",
        "<strong>STOP</strong>",
        "<strong>HELP</strong>",
        "We never sell or share your cell number",
        "third parties or affiliates",
        SHOWN,
        "board@example.org",
    ):
        assert words in page, words
    assert "manager@example.org" not in page  # only the contact meant for the sign-in page


def test_the_terms_have_no_form_and_nothing_about_an_owner(client, w, sms_on, fake):
    _opt_in(w["owner"], "215-555-0123", fake)
    page = client.get(reverse("text_terms")).content.decode()
    assert "<form" not in page and "<input" not in page
    assert w["owner"].email not in page and "0123" not in page
    assert client.post(reverse("text_terms"), {"x": "1"}).status_code == 405


def test_every_place_to_agree_carries_the_terms(client, w, sms_on, fake, number):
    """The sign-up under Phone, the switches and the owner setup step: rates,
    how often, STOP, HELP and the link to the terms, before anything is on."""
    client.force_login(w["owner"])
    pages = [client.get(reverse("my_profile")).content.decode()]
    pages.append(client.get(reverse("owner_setup_step", args=["reach"])).content.decode())
    _opt_in(w["owner"], "215-555-0123", fake)
    page = client.get(reverse("my_profile")).content.decode()
    pages.append(page[page.index('data-testid="text-choices"') :])
    for page in pages:
        text = re.sub(r"\s+", " ", page)
        assert "Message and data rates may apply. Reply STOP" in text and "or HELP" in text
        assert "no more than 4 texts a month" in text and reverse("text_terms") in text


def test_the_card_says_when_texts_are_not_set_up(client, w, sms_on, settings):
    settings.SMS_PROVIDER = "none"
    client.force_login(w["owner"])
    page = client.get(reverse("my_profile")).content.decode()
    card = page[page.index('data-testid="text-choices"') :]
    assert "Text messages aren't set up yet" in card[:900]
    assert "text-choices-start" not in page


# --- What the Text messages card says when there is nothing to switch (owner 2026-12-24) -----


def _card(client, user):
    client.force_login(user)
    page = client.get(reverse("my_profile")).content.decode()
    if 'data-testid="text-choices"' not in page:
        return ""
    return page.split('data-testid="text-choices"', 1)[1].split("</section>", 1)[0]


def test_before_a_number_the_card_names_the_kinds_and_offers_the_contact_card(
    client, w, sms_on, fake, number
):
    card = _card(client, w["owner"])
    for row in texts.switches({}, community.TEXT_CHOICES):
        assert f"<strong>{row['label']}</strong>" in card
    assert SHOWN in card and reverse("text_contact") in card
    assert "Add my cell number" in card and "urgent notices only" in card


@pytest.mark.parametrize("roles,link", [([], None), ([Role.SYSADMIN], True), ("board", False)])
def test_missing_keys_are_named_to_those_who_set_them_up(client, sms_on, settings, roles, link):
    settings.SMS_PROVIDER = "none"
    board = roles == "board"
    user = make_member(lots=[LotFactory()], board=board, roles=[] if board else roles)
    card = _card(client, user)
    assert "Text messages aren't set up yet" in card
    assert ('data-testid="text-need"' in card) is (link is not None)  # an owner isn't asked to
    assert (reverse("keys_service", args=["sms"]) in card) is bool(link)
    assert "Add to contacts" not in card


def test_no_keys_are_asked_for_when_they_are_there(sms_on, settings):
    """A test system without a test phone sends nothing, whatever the keys."""
    settings.SMS_PROVIDER = "twilio"
    settings.SMS_ACCOUNT_SID, settings.SMS_AUTH_TOKEN = "AC" + "0" * 32, "test-token"
    settings.SMS_FROM = ""
    assert sms.setup_need() is not None
    settings.SMS_FROM = FROM
    assert sms.setup_need() is None


def test_a_sysadmin_without_a_home_is_told_why(client, sms_on, fake, number):
    card = _card(client, make_member(roles=[Role.SYSADMIN]))
    assert "Texts are for people with a home here" in card and "text-need" not in card
    assert "Add to contacts" not in card and "<form" not in card


def test_others_without_the_choice_see_no_card(client, w, sms_on, fake, number):
    assert _card(client, make_member(roles=[Role.AUDITOR])) == ""


def test_the_public_pages_say_who_can_get_texts(client):
    terms = client.get(reverse("text_terms")).content.decode()
    assert (
        "homeowners, others in their household, people an owner lets view the account, "
        "tenants, and the board and manager" in terms
    )
    assert "Only for owners and household members who can pay" in terms
    assert "end when you no longer have a home here" in terms
    policy = client.get(reverse("privacy_policy")).content.decode()
    assert "tenants and view-only contacts never do" in policy


def test_no_card_for_anyone_while_the_feature_is_off(client, w, number):
    for user in (w["owner"], w["board"], make_member(roles=[Role.SYSADMIN])):
        assert _card(client, user) == ""


def test_missing_keys_are_named_without_a_home_and_after_a_number(client, w, sms_on, fake, number):
    _opt_in(w["owner"], "215-555-0123", fake)
    fake.available = False
    card = _card(client, w["owner"])
    assert 'data-testid="texts-not-sent"' in card and 'id="text-urgent"' in card
    assert 'data-testid="text-need"' not in card
    admin = _card(client, make_member(roles=[Role.SYSADMIN]))
    assert "Texts are for people with a home here" in admin
    assert reverse("keys_service", args=["sms"]) in admin


def test_a_number_kept_by_someone_who_gets_no_texts_now_says_so(client, w, sms_on, fake, number):
    _opt_in(w["owner"], "215-555-0123", fake)
    auditor = make_member(roles=[Role.AUDITOR])
    with system_access("t"):
        ContactProfile.objects.filter(person__user=w["owner"]).update(person=auditor.person)
    client.force_login(auditor)
    page = client.get(reverse("my_profile")).content.decode()
    assert "This login can't choose texts right now" in page and "ending in 0123" in page
    assert "switched off for the community" not in page
    assert "Stop texts and remove my number" in page
