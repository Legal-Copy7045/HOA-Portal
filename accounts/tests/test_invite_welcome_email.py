"""The emailed invitation is the welcome letter (owner 2026-12-08, B084; D157
amended): the owner's name, home and dues, a "Create your Account" button in
the HTML part and the plain link in the text part, once each; a short neutral
invitation for anyone with no home of record; the reminder unchanged."""

import re
from unittest import mock

import pytest
from django.core import mail

from accounts import invite_email, rollout, services
from audit.models import AuditEvent
from community import services as community
from community import welcome_letter
from community.tests.factories import LotFactory, days_ago, make_member
from core.policy import SYSTEM

pytestmark = pytest.mark.django_db

LINK_RE = re.compile(r"https?://[^\s\"<>]+/invite/([^/\s\"<>]+)/")


@pytest.fixture
def board():
    return make_member(board=True)


@pytest.fixture(autouse=True)
def relay(settings):
    # Through the portal's one backend, which adds the branded HTML part.
    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
    settings.EMAIL_TRANSPORT_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.EMAIL_REDIRECT_ALL_TO = ""


@pytest.fixture(autouse=True)
def dues():
    with mock.patch("ledger.dues.current_amount", return_value=4000):
        yield


def _owner(name, email, street=None, days=30):
    person = community.record_person(display_name=name, email=email, actor=SYSTEM)
    lot = LotFactory(**({"street_address": street} if street else {}))
    community.record_ownership(person=person, lot=lot, start_date=days_ago(days), actor=SYSTEM)
    return person, lot


def _send(person, actor, reminder=False):
    with mock.patch("accounts.tasks.send_invitation.defer"):
        invitation = services.create_invitation(person=person, actor=actor)
    mail.outbox = []
    services.send_invitation_email(invitation.pk)
    if reminder:
        mail.outbox = []
        services.send_invitation_email(invitation.pk, reminder=True)
    assert len(mail.outbox) == 1
    return mail.outbox[-1]


def _html(message) -> str:
    htmls = [c for c, mime in getattr(message, "alternatives", []) if mime == "text/html"]
    assert len(htmls) == 1
    return htmls[0]


def test_the_owner_gets_the_welcome_letter_with_name_home_dues_and_one_link(board):
    person, _lot = _owner(
        "Test Homeowner", "test.homeowner@example.org", "124 Makebelieve Creek Drive"
    )
    message = _send(person, board)
    assert message.subject == "Welcome to the neighborhood!"
    text = message.body
    assert text.startswith("Dear Test Homeowner,\n\n")
    assert "welcome home to 124 Makebelieve Creek Drive!" in text
    assert "a monthly assessment of $40.00, due on day 1 of each month" in text
    assert "You can now set up your Homeowner Account on our portal:" in text
    assert "This link works once and expires on " in text
    assert "a second way to prove it's you" in text
    assert text.rstrip().endswith("Oak Creek Farms HOA")
    assert "We look forward to meeting you. Welcome to the neighborhood!" in text
    # The sign-up part sits before the closing paragraph.
    assert text.index("/invite/") < text.index("We look forward to meeting you.")
    tokens = LINK_RE.findall(text)
    assert len(tokens) == 1
    token = tokens[0]
    assert text.count(token) == 1
    assert "the Welcome page" not in text and "{signup}" not in text


def test_the_html_part_has_the_button_once(board):
    person, _lot = _owner("Test Homeowner", "button.owner@example.org")
    message = _send(person, board)
    html = _html(message)
    match = LINK_RE.search(message.body)
    link, token = match.group(0), match.group(1)
    assert html.count(f'href="{link}"') == 1
    assert ">Create your Account</a>" in html
    assert "Open the link" not in html
    # The button is a table-based link (it works in every mail program).
    button = html.index(">Create your Account</a>")
    assert "<table" in html[button - 600 : button]
    assert "Dear Test Homeowner," in html
    assert "This link works once and expires on" in html
    assert "{signup}" not in html
    assert token in html


def test_a_board_wording_without_signup_still_gets_the_button(board):
    welcome_letter.save(
        subject="Hello {salutation}",
        body="Dear {salutation},\n\nWelcome to {home}.\n\nWarm regards from the board.",
        actor=board,
    )
    person, lot = _owner("Wording Owner", "wording.owner@example.org")
    message = _send(person, board)
    text = message.body
    assert message.subject == "Hello Wording Owner"
    lead = text.index("You can now set up your Homeowner Account on our portal:")
    assert text.index(f"Welcome to {lot.street_address}.") < lead
    assert lead < text.index("/invite/") < text.index("Warm regards from the board.")
    assert len(LINK_RE.findall(text)) == 1
    assert ">Create your Account</a>" in _html(message)


def test_a_board_wording_with_signup_mid_letter(board):
    welcome_letter.save(
        subject="Welcome",
        body="Hi {salutation}.\n\nJoin us here:\n\n{signup}\n\nMore about {home}.\n\nBye.",
        actor=board,
    )
    person, _lot = _owner("Mid Owner", "mid.owner@example.org")
    text = _send(person, board).body
    assert text.startswith("Dear Mid Owner,\n\nHi Mid Owner.")
    assert text.index("Join us here:") < text.index("/invite/") < text.index("More about")
    assert "Homeowner Account" not in text  # the board's own lead-in is used


def test_someone_with_no_home_gets_the_neutral_invitation(board):
    person = community.record_person(
        display_name="Resident Only", email="resident.only@example.org", actor=SYSTEM
    )
    message = _send(person, board)
    text = message.body
    assert message.subject == "Your invitation to the Oak Creek Farms HOA portal"
    assert "Resident Only" not in text
    assert "$40.00" not in text and "Homeowner Account" not in text
    assert "You can now set up your account on our portal:" in text
    assert len(LINK_RE.findall(text)) == 1
    assert ">Create your Account</a>" in _html(message)


def test_a_former_owner_is_not_sent_the_letter(board):
    person, lot = _owner("Former Owner", "former.owner@example.org", days=400)
    from community.models import Ownership
    from core.scoping import system_access

    with system_access("test"):
        Ownership.objects.filter(person=person).update(end_date=days_ago(10))
    text = _send(person, board).body
    assert lot.street_address not in text and "Former Owner" not in text


def test_the_reminder_is_unchanged(board):
    person, lot = _owner("Reminder Owner", "reminder.owner@example.org")
    message = _send(person, board, reminder=True)
    assert message.subject == "A reminder: your invitation to the Oak Creek Farms HOA portal"
    assert "friendly reminder" in message.body
    assert "Reminder Owner" not in message.body and lot.street_address not in message.body
    assert len(LINK_RE.findall(message.body)) == 1


def test_the_invite_for_one_owner_never_names_another_owners_home(board):
    a, _lot_a = _owner("Owner Alpha", "alpha@example.org", "1 Alpha Way")
    _owner("Owner Bravo", "bravo@example.org", "2 Bravo Way")
    message = _send(a, board)
    for part in (message.body, _html(message)):
        assert "1 Alpha Way" in part
        assert "2 Bravo Way" not in part and "Owner Bravo" not in part


def test_several_homes_use_the_first_by_start_date(board):
    person, _first = _owner("Two Homes", "two.homes@example.org", "10 First Street", days=300)
    second = LotFactory(street_address="20 Second Street")
    community.record_ownership(person=person, lot=second, start_date=days_ago(5), actor=SYSTEM)
    text = _send(person, board).body
    assert "10 First Street" in text and "20 Second Street" not in text


def test_a_name_with_markup_is_escaped_in_the_html(board):
    person, _lot = _owner("<b>Bold</b> Owner", "bold.owner@example.org")
    message = _send(person, board)
    html = _html(message)
    assert "<b>Bold</b>" not in html
    assert "&lt;b&gt;Bold&lt;/b&gt; Owner" in html
    assert "Dear <b>Bold</b> Owner," in message.body  # plain text stays as written


def test_the_audit_and_logs_carry_no_token_or_personal_data(board, caplog):
    person, lot = _owner("Private Owner", "private.owner@example.org")
    caplog.set_level("DEBUG")
    message = _send(person, board)
    token = LINK_RE.search(message.body).group(1)
    event = AuditEvent.objects.filter(action="invite.sent").latest("pk")
    assert set(event.metadata) == {"person_id", "send_count", "reminder"}
    assert token not in caplog.text
    assert "Private Owner" not in caplog.text and lot.street_address not in caplog.text


def test_the_after_sale_email_has_no_link(board):
    user = make_member()
    from community.models import Person
    from core.scoping import system_access

    with system_access("test"):
        person = Person.objects.get(user=user)
    lot = LotFactory()
    mail.outbox = []
    assert welcome_letter.send_after_sale(person, lot, always=True)
    body = mail.outbox[-1].body
    assert "/invite/" not in body and "{signup}" not in body
    assert "Homeowner Account" not in body


def test_the_rollout_preview_is_the_letter_with_sample_details():
    preview = rollout.preview()
    assert preview["subject"] == "Welcome to the neighborhood!"
    assert preview["body"].startswith("Dear Pat Example,")
    assert "[a personal link, made when it is sent]" in preview["body"]
    assert "You can now set up your Homeowner Account" in preview["body"]


def test_note_names_the_expiry_date():
    import datetime

    when = datetime.datetime(2026, 12, 22, 12, tzinfo=datetime.UTC)
    assert "expires on December 22, 2026" in invite_email.note(when)
