"""Sign-in follow-up (owner 2026-12-20): a shorter invite-code page, a password
only on My profile (complex), and Units with Appearance in one box."""

from __future__ import annotations

import html

import pytest
from django.urls import reverse

from community.models import CommunityProfile
from community.tests.factories import LotFactory, make_member
from core import features
from core.scoping import system_access

pytestmark = pytest.mark.django_db


@pytest.fixture
def paper_on():
    features.set_feature("paper_invitations", True, actor=make_member(board=True))


def _contact(value):
    profile = CommunityProfile.get()
    with system_access("test"):
        CommunityProfile.objects.filter(pk=profile.pk).update(signin_help_contact=value)


# --- Invite code page ---------------------------------------------------------------


def test_the_invite_code_page_is_short(client, paper_on):
    page = client.get(reverse("invite_code")).content.decode()
    assert "Type the 16-character code from your invitation letter." in page
    assert (
        "One code per home. The first owner to activate their account invites the others." in page
    )
    main = page.split("<main", 1)[-1].split("</main>", 1)[0]
    assert main.count("<p") <= 4  # owner: "way too many words"


def test_the_board_email_stands_out_as_a_mail_link(client, paper_on):
    _contact("board@example.com")
    page = client.get(reverse("invite_code")).content.decode()
    box = page.split('data-testid="no-letter"', 1)[1].split("</div>", 1)[0]
    assert "No letter?" in box
    assert '<a href="mailto:board@example.com">board@example.com</a>' in box


@pytest.mark.parametrize(
    ("contact", "words"),
    [
        ("the board's office, 555-0100", "Contact the board&#x27;s office, 555-0100"),
        ("", "Ask a board member"),
        ("board@example.org or (555) 010-0142", "Contact board@example.org or (555) 010-0142"),
    ],
    ids=["not-an-email", "none", "email-and-phone"],
)
def test_no_email_contact_reads_plainly(client, paper_on, contact, words):
    _contact(contact)
    page = client.get(reverse("invite_code")).content.decode()
    box = page.split('data-testid="no-letter"', 1)[1].split("</div>", 1)[0]
    assert words in box and "mailto:" not in box


def test_the_sign_in_invite_line_is_short_enough_for_a_phone(client, paper_on):
    page = client.get(reverse("account_login")).content.decode()
    assert "From your board letter" in page
    assert "From the letter the board mailed you" not in page


# --- A password only on My profile ----------------------------------------------------


def test_my_profile_offers_set_a_password_to_a_passwordless_login(client):
    me = make_member(lots=[LotFactory()])
    me.set_unusable_password()
    me.save(update_fields=["password"])
    client.force_login(me)
    page = html.unescape(client.get(reverse("my_profile")).content.decode())
    link = page.split('data-testid="password-link"', 1)[0].rsplit("<a", 1)[1]
    assert reverse("account_set_password") in link
    assert "Set a password" in page and "Change password" not in page
    assert "capital and lower-case letters, a number and a symbol" in page


def test_my_profile_offers_change_password_to_a_login_with_one(client):
    me = make_member(lots=[LotFactory()])
    me.set_password("Rivers & orchards 2026")  # nosec B105 - test-only
    me.save(update_fields=["password"])
    client.force_login(me)
    page = html.unescape(client.get(reverse("my_profile")).content.decode())
    link = page.split('data-testid="password-link"', 1)[0].rsplit("<a", 1)[1]
    assert reverse("account_change_password") in link
    assert "Change password" in page and "Set a password" not in page


# --- Units and Appearance in one box -------------------------------------------------


def test_units_sit_inside_the_appearance_card(client):
    me = make_member(lots=[LotFactory()])
    client.force_login(me)
    page = client.get(reverse("my_profile")).content.decode()
    card = page.split('data-testid="appearance-card"', 1)[1].split("</section>", 1)[0]
    assert 'data-testid="units-card"' in card
    assert reverse("appearance_save") in card and reverse("units_save") in card
    assert page.count('data-testid="units-card"') == 1
