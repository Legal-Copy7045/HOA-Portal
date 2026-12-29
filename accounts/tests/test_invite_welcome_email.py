"""The emailed invitation is the welcome letter (owner 2026-12-08, B084; D157
amended): the owner's name, home and dues, an "Activate your Account" button in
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
        with mock.patch("accounts.tasks.send_invitation.defer"):  # clears the old link first
            services.resend_invitation(invitation, actor=actor, reminder=True)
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
    assert "a monthly assessment of $40.00, due on the 1st of each month" in text
    assert "You can now activate your Homeowner Account on our portal:" in text
    assert "This link works once and expires on " in text
    assert "Next you choose how you sign in; no password needed." in text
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
    assert ">Activate your Account</a>" in html
    assert "Open the link" not in html
    # The button is a table-based link (it works in every mail program).
    button = html.index(">Activate your Account</a>")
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
    lead = text.index("You can now activate your Homeowner Account on our portal:")
    assert text.index(f"Welcome to {lot.street_address}.") < lead
    assert lead < text.index("/invite/") < text.index("Warm regards from the board.")
    assert len(LINK_RE.findall(text)) == 1
    assert ">Activate your Account</a>" in _html(message)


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


def _household(name, email, kind="authorized", lot=None):
    from community.models import Account
    from core.scoping import system_access

    _owner_person, lot = (None, lot) if lot else _owner(f"Deed Holder {name}", "")
    person = community.record_person(display_name=name, email=email, actor=SYSTEM)
    with system_access("test"):
        account = Account.objects.filter(lot=lot, closed_on__isnull=True).latest("opened_on")
    community.add_account_contact(
        account, person=person, kind=kind, start_date=days_ago(5), actor=SYSTEM
    )
    return person, lot


def test_a_household_member_gets_the_household_letter_without_dues(board):
    person, lot = _household("Hana Household", "hana@example.org")
    message = _send(person, board)
    text, html = message.body, _html(message)
    assert message.subject == "Welcome to the neighborhood!"
    assert text.startswith("Dear Hana Household,")
    assert f"welcome home to {lot.street_address}!" in text
    assert "shares news, events and meetings" in text
    assert "You can now activate your account on our portal:" in text
    assert "Homeowner Account" not in text
    for part in (text, html):
        assert "$" not in part and "40.00" not in part
        for word in ("assessment", "dues", "autopay", "pay "):
            assert word not in part.lower()
    assert len(LINK_RE.findall(text)) == 1
    assert ">Activate your Account</a>" in html
    assert text.index("/invite/") < text.index("We look forward to meeting you.")


def test_a_tenant_gets_the_household_letter_and_a_view_only_contact_does_not(board):
    tenant, lot = _household("Tara Tenant", "tara@example.org", kind="tenant")
    assert f"welcome home to {lot.street_address}!" in _send(tenant, board).body
    viewer, lot2 = _household("Vic Viewer", "vic@example.org", kind="view_only")
    message = _send(viewer, board)
    assert message.subject == "Welcome to Oak Creek Farms HOA: activate your portal account"
    assert lot2.street_address not in message.body


def test_someone_with_no_home_gets_the_plain_invitation(board):
    person = community.record_person(
        display_name="Nadia Nohome", email="nadia@example.org", actor=SYSTEM
    )
    message = _send(person, board)
    text, html = message.body, _html(message)
    assert message.subject == "Welcome to Oak Creek Farms HOA: activate your portal account"
    assert text.startswith("Dear Nadia Nohome,\n\n")
    assert "Welcome to Oak Creek Farms Homeowners Association!" in text
    assert "has set up an account for you" not in text
    portal = welcome_letter.pdf_portal_address()
    assert "You were sent this email because you have been added as a member of" in text
    assert f"To be safe, you can also open the portal by typing {portal} into your browser." in text
    assert "We never ask for your password by email." in text
    assert "$40.00" not in text and "Homeowner Account" not in text
    assert len(LINK_RE.findall(text)) == 1
    assert ">Activate your account</a>" in html
    assert "You were sent this email because you have been added as a member of" in html


def test_the_why_line_follows_the_button_in_every_version(board):
    owner, _ = _owner("Vera Owner", "vera@example.org")
    member, _ = _household("Hal Member", "hal@example.org")
    nobody = community.record_person(display_name="Nia", email="nia@example.org", actor=SYSTEM)
    for person in (owner, member, nobody):
        text = _send(person, board).body
        why = (
            "You were sent this email because you have been added to the portal for"
            if person is member
            else "You were sent this email because you have been added as a member of"
        )
        assert text.index("/invite/") < text.index(why)
        assert text.count(why) == 1
        assert "Not sure this email is real" not in text
        assert "ignore this email" not in text and "weren't expecting" not in text


def test_no_version_uses_phishing_words(board):
    owner, _ = _owner("Pia Owner", "pia@example.org")
    member, _ = _household("Mo Member", "mo@example.org")
    nobody = community.record_person(display_name="Ned", email="ned@example.org", actor=SYSTEM)
    messages = [_send(p, board) for p in (owner, member, nobody)]
    messages.append(_send(owner, board, reminder=True))
    previews = [rollout.preview(version=v) for v in ("owner", "household", "no_home")] + [
        rollout.preview(reminder=True)
    ]
    texts = [m.body for m in messages] + [_html(m) for m in messages]
    texts += [p["subject"] + "\n" + p["body"] for p in previews]
    texts += [m.subject for m in messages]
    for text in texts:
        low = text.lower()
        for word in invite_email.PHISHING_WORDS:
            assert word not in low, word


def test_a_former_owner_is_not_sent_the_letter(board):
    person, lot = _owner("Former Owner", "former.owner@example.org", days=400)
    from community.models import Ownership
    from core.scoping import system_access

    with system_access("test"):
        Ownership.objects.filter(person=person).update(end_date=days_ago(10))
    message = _send(person, board)
    assert lot.street_address not in message.body and "$40.00" not in message.body
    assert message.subject == "Welcome to Oak Creek Farms HOA: activate your portal account"


def test_the_reminder_is_short_and_says_how_to_check_it(board):
    person, lot = _owner("Reminder Owner", "reminder.owner@example.org")
    message = _send(person, board, reminder=True)
    text = message.body
    assert message.subject == "A reminder: your invitation to the Oak Creek Farms HOA portal"
    assert text.startswith("Dear Reminder Owner,")
    assert "friendly reminder from Oak Creek Farms Homeowners Association's board" in text
    assert "any earlier link no longer works" in text
    assert "You were sent this email because you have been added as a member of" in text
    assert "ignore this email" not in text
    assert lot.street_address not in text and "$40.00" not in text
    assert len(LINK_RE.findall(text)) == 1
    assert ">Activate your account</a>" in _html(message)
    assert len(text) < 1200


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
    assert "You can now activate your Homeowner Account" in preview["body"]
    household = rollout.preview(version="household")["body"]
    assert "You can now activate your account on our portal:" in household
    assert "$40.00" not in household
    assert (
        rollout.preview(version="no_home")["subject"]
        == "Welcome to Oak Creek Farms HOA: activate your portal account"
    )


def test_note_names_the_expiry_date():
    import datetime

    when = datetime.datetime(2026, 12, 22, 12, tzinfo=datetime.UTC)
    assert "expires on December 22, 2026" in invite_email.note(when)


# --- 0.88.0 security review, part 2 (P-L1 to P-L4) -----------------------------------------


def test_the_why_line_names_the_assigned_home_on_one_line(board):
    """P-L1: the home's one-line label, never a multi-line street field."""
    owner, _lot = _owner("Lena Label", "lena@example.org", street="12 Example Lane\nAnytown, PA")
    text = _send(owner, board).body
    assert (
        "added as a member of Oak Creek Farms Homeowners Association for 12 Example Lane." in text
    )
    assert "for 12 Example Lane\nAnytown" not in text


def test_a_former_owner_is_not_welcomed_to_a_new_home(board):
    """P-L2: only an ownership starting after today is a home on the way."""
    from community.models import Ownership
    from core.scoping import system_access

    person, _lot = _owner("Ola Former", "ola@example.org", days=400)
    with system_access("test"):
        Ownership.objects.filter(person=person).update(end_date=days_ago(10))
    text = _send(person, board).body
    assert "welcome to your new home" not in text
    coming, _ = _owner("Cora Coming", "cora@example.org", days=-20)
    assert "welcome to your new home" in _send(coming, board).body


def test_household_members_and_tenants_are_added_to_the_portal_for_their_home(board):
    """P-L3: not "a member of the association"."""
    for kind in ("authorized", "tenant"):
        person, lot = _household(f"Hh {kind}", f"hh.{kind}@example.org", kind=kind)
        text = _send(person, board).body
        assert f"you have been added to the portal for {lot.label}." in text
        assert "added as a member of" not in text


def test_every_invitation_has_the_neutral_safety_line(board):
    """P-L4: no "ignore it" advice, one neutral line on typing the address."""
    portal = welcome_letter.pdf_portal_address()
    line = f"To be safe, you can also open the portal by typing {portal} into your browser."
    owner, _ = _owner("Sam Safe", "sam@example.org")
    assert line in _send(owner, board).body
    assert line in _send(owner, board, reminder=True).body
    # The printed letter: test_rollout.py::test_the_printed_letter_has_the_safety_line
