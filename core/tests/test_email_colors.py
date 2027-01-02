"""D-EMAIL-COLORS (owner 2027-01-02): an email is drawn in its reader's own
color scheme and mode; everyone else's stays the association's green."""

from __future__ import annotations

import pytest
from django.core import mail
from django.core.mail import EmailMessage, send_mail

from community.models import ContactMethod, ContactMethodKind
from community.tests.factories import make_member
from core import email_colors, email_html, palettes
from core.email import RedirectingBackend

pytestmark = pytest.mark.django_db
GREEN_PAGE = email_colors.OAK_LIGHT["page"]
BODY = (
    "Your statement is ready.\n\nAmount due now: $45.00\nDue by: January 1, 2027\n\n"
    "https://portal.example.test/a/\n\nABCD-EFGH\n\nhttps://portal.example.test/b/\n\nMore\n- one"
)


@pytest.fixture(autouse=True)
def relay(settings):
    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
    settings.EMAIL_TRANSPORT_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.EMAIL_REDIRECT_ALL_TO = ""
    mail.outbox = []


def _member(scheme="", mode="system"):
    user = make_member()
    user.color_scheme, user.theme_mode = scheme, mode
    user.save(update_fields=["color_scheme", "theme_mode"])
    return user


def _sent(*to, **fields) -> str:
    """The HTML of one email as it leaves."""
    RedirectingBackend().send_messages([EmailMessage("S", BODY, None, list(to), **fields)])
    return next(c for c, mime in mail.outbox[-1].alternatives if mime == "text/html")


def _page(html: str) -> str:
    return html.split('<body class="bg" style="margin:0;padding:0;background:')[1][:7]


@pytest.mark.parametrize("scheme", [p.key for p in palettes.PALETTES])
def test_an_email_has_its_readers_scheme(scheme):
    html = _sent(_member(scheme).email)
    light, dark = email_colors.scheme_colors(scheme)
    assert _page(html) == light["page"]
    assert f'bgcolor="{light["head"]}"' in html and f"color:{light['link']}" in html
    # A device in dark mode gets the same scheme's dark colors.
    assert f".bg{{background:{dark['page']}!important;}}" in html
    assert f".btn-cell{{background:{dark['button']}!important;}}" in html
    if scheme != "oak":
        assert GREEN_PAGE not in html and email_html.BRAND not in html


def test_two_people_get_the_same_email_each_in_their_own_colors():
    rose, teal = _member("rose"), _member("teal")
    for user in (rose, teal):
        send_mail("S", "Hello.", None, [user.email])
    pages = [_page(m.alternatives[0][0]) for m in mail.outbox]
    assert pages == [email_colors.scheme_colors(s)[0]["page"] for s in ("rose", "teal")]


def test_light_and_dark_are_kept_whatever_the_device_says():
    light, dark = email_colors.scheme_colors("rose")
    html = _sent(_member("rose", "light").email)
    assert _page(html) == light["page"] and "prefers-color-scheme" not in html
    assert 'name="color-scheme" content="light only"' in html
    html = _sent(_member("rose", "dark").email)
    assert _page(html) == dark["page"] and "prefers-color-scheme" not in html
    assert 'name="color-scheme" content="dark"' in html
    assert light["page"] not in html and f"color:{light['ink']}" not in html


def test_no_choice_no_login_and_a_closed_login_stay_green(monkeypatch):
    # The test box's own default scheme is for its pages, never for an email.
    monkeypatch.setattr("core.env_appearance.site_default", lambda: "creek")
    closed = _member("rose")
    closed.is_active = False
    closed.save(update_fields=["is_active"])
    for address in (_member().email, "nobody@example.test", closed.email, _member("gone").email):
        assert _page(_sent(address)) == GREEN_PAGE


def test_an_email_to_several_people_shows_nobodys_choice():
    rose, other = _member("rose"), _member("teal")
    assert _page(_sent(rose.email, other.email)) == GREEN_PAGE
    assert _page(_sent(rose.email, bcc=[other.email])) == GREEN_PAGE
    assert _page(_sent(rose.email, cc=["someone@example.test"])) == GREEN_PAGE


def _notices_at(user, address):
    ContactMethod.objects.create(
        person=user.person, kind=ContactMethodKind.EMAIL, value=address, notices=True
    )


def test_another_address_for_notices_counts_unless_two_people_share_it():
    rose, teal = _member("rose"), _member("teal")
    rose_page = email_colors.scheme_colors("rose")[0]["page"]
    _notices_at(rose, "home@example.test")
    assert _page(_sent("Home@example.test")) == rose_page
    _notices_at(teal, "home@example.test")
    assert _page(_sent("home@example.test")) == GREEN_PAGE
    # The same when one of the two signs in with it.
    _notices_at(rose, rose.email)
    assert _page(_sent(rose.email)) == rose_page
    _notices_at(teal, rose.email)
    assert _page(_sent(rose.email)) == GREEN_PAGE


def test_trouble_finding_the_choice_still_sends_a_green_email(monkeypatch):
    user = _member("rose")

    def broken(_address):
        raise RuntimeError("no")

    monkeypatch.setattr("community.services.login_at", broken)
    assert _page(_sent(user.email)) == GREEN_PAGE


def test_the_plain_text_is_the_same_for_everyone():
    _sent(_member("rose", "dark").email)
    _sent(_member().email)
    assert mail.outbox[0].body == mail.outbox[1].body == BODY


def test_the_annual_board_letter_has_the_readers_colors():
    from types import SimpleNamespace

    from governance import presidents_letter

    letter = SimpleNamespace(title="Our year", body="Hello all.", signature="The board")
    dark = email_colors.look("dark", "walnut")
    html = presidents_letter.email_html(letter, "https://portal.example.test/d/1/", look=dark)
    assert _page(html) == dark["c"]["page"] and f"color:{dark['c']['ink']}" in html
    assert email_colors.OAK_LIGHT["ink"] not in html and email_html.BRAND not in html
    assert _page(presidents_letter.email_html(letter, "https://x.test/")) == GREEN_PAGE


PAIRS = (
    ("ink", "card"),
    ("value", "panel"),
    ("value", "card"),
    ("value", "code"),
    ("muted", "panel"),
    ("muted", "foot"),
    ("small", "card"),
    ("link", "card"),
    ("link", "panel"),
    ("link", "foot"),
)


@pytest.mark.parametrize("scheme", [p.key for p in palettes.PALETTES])
def test_every_scheme_reads_well(scheme):
    low = []
    for mode, colors in zip(("light", "dark"), email_colors.scheme_colors(scheme), strict=True):
        pairs = [(colors[a], colors[b], f"{a} on {b}") for a, b in PAIRS]
        pairs += [
            ("#ffffff", colors[k], f"white on {k}")
            for k in ("button", "head", "head_deep", "head_light")
        ]
        for kind, (_label, line, words) in email_html.KIND_STYLE.items():
            words = email_colors.strip(colors, line, words)[1]
            pairs += [(words, colors[k], f"{kind} label on {k}") for k in ("head", "head_deep")]
        # The button stands off the card (an interface part: 3:1).
        assert palettes.contrast(colors["button"], colors["card"]) >= 3
        low += [
            f"{mode}: {what} {palettes.contrast(a, b):.2f}"
            for a, b, what in pairs
            if palettes.contrast(a, b) < 4.5
        ]
    assert not low
