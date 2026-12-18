"""D-EMAIL-THEME (owner 2026-12-17): the modern theme of every HTML email.
The plain text stays as written; only the HTML part sets facts, codes, link
rows and headings apart. Names come from the community settings."""

from __future__ import annotations

import re

import pytest
from django.core import mail

from community.models import CommunityProfile
from core import email as portal_email
from core import email_html

pytestmark = pytest.mark.django_db
BASE = "https://portal.example.test"


def _kinds(body: str, subject: str = "S") -> list[str]:
    return [b.kind for b in email_html.theme_blocks(email_html.blocks_from_text(body), subject)]


def test_label_value_lines_become_a_fact_panel_and_amounts_are_large():
    body = "Your statement.\n\nAmount due now: $45.00\nDue by: January 1, 2027\nPlease pay soon."
    blocks = email_html.theme_blocks(email_html.blocks_from_text(body))
    assert [b.kind for b in blocks] == ["p", "facts", "p"]
    rows = blocks[1].rows
    assert [(r.label, r.value, r.strong) for r in rows] == [
        ("Amount due now", "$45.00", True),
        ("Due by", "January 1, 2027", False),
    ]
    html = email_html.render_html("S", body, "statement")
    assert ">$45.00</td>" in html and "font-size:21px" in html


def test_a_line_with_a_link_a_sentence_or_a_warning_stays_text():
    long = "What to do: " + "read the decision letter and follow every condition in it " * 2
    assert _kinds(long) == ["p"]
    assert _kinds(f"Agenda: {BASE}/meetings/1/") == ["p"]
    assert _kinds("Note: the pool opens later than usual this year.") == ["p"]
    assert _kinds("TEST SYSTEM: this email was not sent.") == ["p"]
    assert _kinds("Outcome: Approved with conditions.") == ["facts"]


def test_facts_are_escaped():
    html = email_html.render_html("S", "Name given: <script>x</script>")
    assert "<script>x" not in html and "&lt;script&gt;x&lt;/script&gt;" in html


@pytest.mark.parametrize("code", ["ABCD-EFGH", "123-456-789", "K7Q-4MX"])
def test_a_code_alone_on_its_line_is_set_large(code):
    body = f"Your sign-in code is listed below.\n\n{code}\n\nIgnore this if it was not you."
    assert _kinds(body) == ["p", "code", "p"]
    assert f">{code}</td>" in email_html.render_html("S", body, "account")


@pytest.mark.parametrize("word", ["RECEIPT", "HELLO", "NOTE"])
def test_a_shouted_word_is_not_a_code(word):
    assert _kinds(f"Intro.\n\n{word}\n\nEnd.") == ["p", "p", "p"]


def test_the_board_digest_gets_headings_and_tappable_rows():
    body = (
        "Here are 3 updates.\n\nFinance (1)\n\n- Bank reconciliation ready\n"
        f"  {BASE}/my-items/?t=a\n\nVendors (2)\n\n- Contract renews\n  {BASE}/my-items/?t=b\n"
        f"- New insurance papers\n  {BASE}/my-items/?t=c\n\nYou chose this digest."
    )
    blocks = email_html.theme_blocks(email_html.blocks_from_text(body))
    assert [b.kind for b in blocks] == ["p", "heading", "links", "heading", "links", "p"]
    assert blocks[4].links == (
        ("Contract renews", f"{BASE}/my-items/?t=b"),
        ("New insurance papers", f"{BASE}/my-items/?t=c"),
    )
    html = email_html.render_html("[Board] Your daily board digest", body, "board")
    assert f'href="{BASE}/my-items/?t=c"' in html and "Open the link" not in html


def test_a_plain_list_stays_a_list_and_a_named_button_after_it_stays_a_button():
    body = f"Steps:\n- one\n- two\n{BASE}/go/"
    blocks = email_html.theme_blocks(
        [
            *email_html.blocks_from_text(body)[:-1],
            email_html.Block("button", url=f"{BASE}/go/", label="Go"),
        ]
    )
    assert [b.kind for b in blocks] == ["p", "list", "button"]


def test_only_the_first_button_is_the_main_one():
    body = f"Pay online:\n{BASE}/pay/\n\nSee your account:\n{BASE}/account/"
    blocks = email_html.theme_blocks(email_html.blocks_from_text(body))
    buttons = [b for b in blocks if b.kind == "button"]
    assert [b.secondary for b in buttons] == [False, True]
    html = email_html.render_html("S", body)
    assert html.count('class="btn-table"') == 1  # full width on a phone: the main one only
    assert html.count(f'href="{BASE}/pay/"') == 1  # one link per button (D117)


def test_the_title_drops_the_prefix_and_a_first_line_that_repeats_it():
    subject = "[Oak Creek] Voting is open: 2027 board election"
    assert email_html.email_title(subject) == "Voting is open: 2027 board election"
    body = "Voting is open: 2027 board election.\n\nUse your link."
    assert _kinds(body, email_html.email_title(subject)) == ["p"]
    html = email_html.render_html(subject, body, "notice")
    assert ">Voting is open: 2027 board election</h1>" in html
    assert html.count("Voting is open: 2027 board election") >= 2  # <title> keeps the subject


def test_names_come_from_the_community_settings_not_the_code():
    CommunityProfile.objects.filter(pk=CommunityProfile.get().pk).update(
        legal_name="Lakeview Commons Owners Association", short_name="Lakeview"
    )
    html = email_html.render_html("S", "Body.", "notice")
    assert "Lakeview Commons Owners Association" in html
    assert re.search(r'class="name-short"[^>]*>Lakeview</span>', html)
    assert "Oak Creek" not in html


def test_the_short_name_is_left_out_when_it_is_the_legal_name():
    CommunityProfile.objects.filter(pk=CommunityProfile.get().pk).update(
        legal_name="Hillcrest", short_name="Hillcrest"
    )
    assert "name-short" not in email_html.render_html("S", "Body.").split("</style>")[1]


@pytest.mark.parametrize(
    ("kind", "label"),
    [
        ("notice", "Official notice"),
        ("statement", "Your account"),
        ("board", "Board"),
        ("account", "Account &amp; sign-in"),
    ],
)
def test_each_kind_is_labelled_over_the_title(kind, label):
    assert f">{label}</div>" in email_html.render_html("S", "Body.", kind)


def test_a_sender_may_name_its_own_label(settings):
    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
    settings.EMAIL_TRANSPORT_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.EMAIL_REDIRECT_ALL_TO = ""
    mail.outbox = []
    message = mail.EmailMessage("S", "Body.", None, ["a@example.com"])
    message.portal_eyebrow = "Please sign"
    with portal_email.mail_kind("other"):
        message.send()
    html = next(c for c, m in mail.outbox[0].alternatives if m == "text/html")
    assert ">Please sign</div>" in html


def test_the_layout_works_in_mail_programs():
    """Tables, inline styles, 600 px, phone and dark-mode rules in one style
    block, system fonts, no scripts, web fonts, remote pictures or forms."""
    html = email_html.render_html("S", f"Hi.\n\n{BASE}/x/", "notice")
    assert 'role="presentation"' in html and "max-width:600px" in html
    assert "@media only screen and (max-width:620px)" in html
    assert "prefers-color-scheme:dark" in html and 'content="light dark"' in html
    assert "<!--[if mso]>" in html  # Outlook gets a fixed width
    for banned in ("<script", "@import", "@font-face", "fonts.googleapis", "<link", "<form"):
        assert banned not in html
    assert "src=" not in html  # no logo set: the name alone, no remote picture


def test_payment_emails_never_name_the_payment_supplier():
    html = email_html.render_html(
        "[Oak Creek] Payment received: $245.00",
        "Thank you.\n\nTotal charged: $245.00\nReceipt number: R-1",
        "statement",
    )
    assert "stripe" not in html.lower()


def test_the_logo_and_the_name_sit_in_their_own_middle_cells_with_a_gap():
    # Owner 2026-12-17: the name touched the logo and sat low beside it, in
    # mail programs that drop an image's margin and vertical-align. Two cells,
    # both valign="middle", centre the name on the logo; the gap is the logo
    # cell's padding, so it holds in Gmail, Outlook (Word engine) and phones.
    html = email_html.render_html("S", "Body.", "notice", logo_src="cid:logo")
    bar = html[
        html.index('class="brandbar"') : html.index("</table>", html.index('class="brandbar"'))
    ]
    logo_cell = re.search(r'<td class="brand-logo"([^>]*)><img[^>]*></td>', bar)
    name_cell = re.search(r'<td class="brand-name"([^>]*)><span class="name-full">', bar)
    assert logo_cell and name_cell
    assert 'valign="middle"' in logo_cell.group(1) and 'valign="middle"' in name_cell.group(1)
    assert re.search(r"padding:0 1[0-9]px 0 0", logo_cell.group(1))  # the gap
    img = re.search(r"<img[^>]*>", bar).group(0)
    assert "margin" not in img and "vertical-align" not in img and "display:block" in img
    assert "vertical-align" not in bar  # alignment never rests on CSS a client may drop


def test_without_a_logo_the_name_stands_alone_with_no_empty_cell():
    html = email_html.render_html("S", "Body.", "notice")
    assert 'class="brandbar"' in html and 'class="brand-logo"' not in html
