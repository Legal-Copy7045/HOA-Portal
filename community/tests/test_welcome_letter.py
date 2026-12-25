"""The formal welcome letter (owner 2026-12-01, D157): wording kept as
versions in Letters and certificates, placeholders filled per owner, a PDF
sample, the body of every printed invitation (code box below it) and the
opening of the emailed invitation; optionally emailed after a sale."""

from unittest import mock

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from accounts import rollout
from accounts import services as accounts
from audit.models import AuditEvent
from community import services as community
from community import welcome_letter
from community.models import CommunityProfile, GoverningRule, WelcomeLetterVersion
from community.tests.factories import LotFactory, days_ago, make_member
from core import features
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.pdftext import pdf_text

pytestmark = pytest.mark.django_db


@pytest.fixture
def board():
    return make_member(board=True)


def _owner(name, email, lot=None, days=30):
    person = community.record_person(display_name=name, email=email, actor=SYSTEM)
    lot = lot or LotFactory()
    community.record_ownership(person=person, lot=lot, start_date=days_ago(days), actor=SYSTEM)
    return person, lot


def _set_rule(key, value):
    with system_access("test"):
        GoverningRule.objects.update_or_create(
            key=key, defaults={"value": str(value), "citation": "Board resolution (test)"}
        )


# --- Wording and versions ------------------------------------------------------


def test_the_default_wording_is_used_until_the_board_saves_one():
    subject, body, row = welcome_letter.current()
    assert row is None and subject == "Welcome to the neighborhood!"
    assert "{association}" in body and "{dues}" in body and "{salutation}" in body


def test_each_save_is_a_new_version_and_audited(board):
    welcome_letter.save(subject="Hello {owner_names}", body="First {home}.", actor=board)
    second = welcome_letter.save(subject="Welcome", body="Second {portal_address}.", actor=board)
    with system_access("test"):
        assert WelcomeLetterVersion.objects.count() == 2
    assert welcome_letter.current()[2] == second
    bodies = [v.body for v in welcome_letter.history()]
    assert bodies == ["Second {portal_address}.", "First {home}."]
    events = AuditEvent.objects.filter(action="welcome.letter_saved", actor=board)
    assert events.count() == 2
    assert "Second" not in str(list(events.values_list("metadata", flat=True)))


def test_versions_are_append_only(board):
    row = welcome_letter.save(subject="A", body="B", actor=board)
    with pytest.raises(Exception):  # noqa: B017 - model and trigger both refuse
        row.body = "changed"
        row.save()


@pytest.mark.parametrize(
    "body, message",
    [("", "Write the letter"), ("Hi {nonsense}", "{nonsense}"), ("x" * 6001, "6,000")],
)
def test_bad_wording_is_refused(board, body, message):
    with pytest.raises(welcome_letter.WelcomeLetterError, match=message):
        welcome_letter.save(subject="", body=body, actor=board)


def test_only_letter_managers_may_save_or_preview():
    owner = make_member(lots=[LotFactory()])
    with pytest.raises(PermissionDenied):
        welcome_letter.save(subject="", body="x", actor=owner)
    with pytest.raises(PermissionDenied):
        welcome_letter.preview_pdf(owner)


def test_placeholders_are_filled_for_one_owner(board):
    profile = CommunityProfile.get()
    profile.letter_contact = "the board at board@example.org"
    profile.save()
    welcome_letter.save(
        subject="Welcome, {salutation}",
        body="{owner_names} of {home}: {term} {dues} due day {due_day}; "
        "see {portal_address}; read {documents}; ask {contact}.",
        actor=board,
    )
    person, lot = _owner("Robin Fictional", "robin@example.org")
    subject, paras = welcome_letter.rendered(person, lot)
    assert subject == "Welcome, Robin Fictional"
    text = paras[0]
    assert "Robin Fictional of " + lot.street_address in text
    assert "the board at board@example.org" in text
    assert "{" not in text


# --- PDF preview and the board page --------------------------------------------


def test_the_board_previews_a_sample_pdf(client, board):
    client.force_login(board)
    page = client.get(reverse("letters_settings"))
    assert b'data-testid="welcome-letter"' in page.content
    response = client.get(reverse("welcome_letter_preview"))
    assert response.status_code == 200 and response["Content-Type"] == "application/pdf"
    assert "inline" in response["Content-Disposition"]
    text = pdf_text(response.content)
    # Just the letter page (owner 2026-12-01): the activation code and payments
    # are on the printed invitation's second page.
    assert "Pat & Sam Example" in text and "Welcome to the neighborhood!" in text
    assert "activation code" not in text and "Sincerely," in text


def test_an_owner_cannot_open_the_preview(client):
    client.force_login(make_member(lots=[LotFactory()]))
    assert client.get(reverse("welcome_letter_preview")).status_code in (403, 404)


def test_saving_from_the_page(client, board):
    client.force_login(board)
    response = client.post(
        reverse("letters_settings"),
        {"section": "welcome", "subject": "Hello", "body": "Our new wording for {home}."},
    )
    assert response.status_code in (200, 302)
    assert welcome_letter.current()[1] == "Our new wording for {home}."


# --- Printed and emailed invitations -------------------------------------------


@mock.patch("accounts.tasks.send_invitation.defer")
def test_printed_invitations_carry_the_letter_and_the_code(_defer, board):
    features.set_feature("paper_invitations", True, actor=board)
    welcome_letter.save(subject="Welcome home", body="A printed welcome for {home}.", actor=board)
    person, lot = _owner("Paper Owner", "")
    data, n = rollout.print_letters([person.pk], actor=board)
    assert n == 1
    text = pdf_text(data)
    assert "Welcome home" in text and f"A printed welcome for {lot.street_address}" in text
    # The activation code box comes after the letter.
    assert text.index("A printed welcome") < text.index("Your home's activation code")


def test_the_emailed_invitation_is_the_letter_with_the_sign_up_button(board):
    # D157 amended (owner 2026-12-08, B084): the invitation email is the
    # welcome letter; a wording with no {signup} gets the sign-up paragraph
    # before its last paragraph.
    welcome_letter.save(
        subject="", body="An emailed welcome for {home}.\n\nSee you soon.", actor=board
    )
    person, lot = _owner("Mail Owner", "mail.owner@example.org")
    with mock.patch("accounts.tasks.send_invitation.defer"):
        invitation = accounts.create_invitation(person=person, actor=board)
    mail.outbox = []
    accounts.send_invitation_email(invitation.pk)
    body = mail.outbox[-1].body
    assert body.startswith("Dear Mail Owner,")
    assert f"An emailed welcome for {lot.street_address}." in body
    lead = body.index("You can now activate your Homeowner Account on our portal:")
    assert body.index("An emailed welcome") < lead < body.index("/invite/")
    assert body.index("/invite/") < body.index("See you soon.")
    assert "the Welcome page" not in body
    assert "the Welcome page" not in rollout.preview(reminder=True)["body"]


def test_signup_is_a_known_placeholder_and_is_left_out_off_the_email(board):
    assert "signup" in welcome_letter.PLACEHOLDERS
    assert "{signup}" in welcome_letter.DEFAULT_BODY
    person, lot = _owner("Plain Owner", "")
    _subject, paras = welcome_letter.rendered(person, lot)
    text = "\n".join(paras)
    assert "{signup}" not in text and "Homeowner Account" not in text
    assert paras[-1] == "We look forward to meeting you. Welcome to the neighborhood!"
    # A board's own {signup} is accepted, and left out of the printed letter.
    welcome_letter.save(subject="Hi", body="Hello.\n\nSign up here: {signup}\n\nBye.", actor=board)
    assert welcome_letter.rendered(person, lot)[1] == ["Hello.", "Bye."]


@mock.patch("accounts.tasks.send_invitation.defer")
def test_the_printed_letter_has_no_signup_text(_defer, board):
    features.set_feature("paper_invitations", True, actor=board)
    person, _lot = _owner("Paper Signup", "")
    data, n = rollout.print_letters([person.pk], actor=board)
    text = pdf_text(data)
    assert n == 1 and "{signup}" not in text
    assert "Your personal activation code is on the next page" in text
    assert "Activate your Account" not in text


def test_the_board_preview_shows_where_the_button_goes(board):
    text = pdf_text(welcome_letter.preview_pdf(board))
    assert "Activate your Account" in text and "{signup}" not in text


def test_the_letters_page_lists_the_signup_placeholder(client, board):
    client.force_login(board)
    html = client.get(reverse("letters_settings")).content.decode()
    assert "{signup}" in html
    assert "Where the button to activate the account goes in an emailed invitation" in html


def test_the_welcome_page_shows_the_owners_own_letter(client, board):
    welcome_letter.save(subject="Welcome home", body="Welcome to {home}.", actor=board)
    lot = LotFactory()
    _other_person, other_lot = _owner("Other Owner", "other.owner@example.org")
    client.force_login(make_member(lots=[lot]))
    html = client.get(reverse("getting_started")).content.decode()
    assert 'data-testid="welcome-letter"' in html and f"Welcome to {lot.street_address}" in html
    assert other_lot.street_address not in html
    # Someone with no home of record sees no letter.
    client.force_login(make_member(board=True))
    page = client.get(reverse("getting_started"))
    assert 'data-testid="welcome-letter"' not in page.content.decode()


# --- After a sale ---------------------------------------------------------------


def _sale(django_capture_on_commit_callbacks, *, with_login=True):
    _seller, lot = _owner("Seller Example", "seller@example.org", days=400)
    buyer_user = make_member()
    from community.models import Person

    with system_access("test"):
        buyer = Person.objects.get(user=buyer_user)
    if not with_login:
        buyer = community.record_person(display_name="No Login Buyer", email="", actor=SYSTEM)
    mail.outbox = []
    with django_capture_on_commit_callbacks(execute=True):
        community.record_ownership(person=buyer, lot=lot, start_date=days_ago(1), actor=SYSTEM)
    return buyer, lot


def test_after_sale_sends_nothing_once_turned_off(django_capture_on_commit_callbacks):
    _set_rule("welcome.after_sale", "false")
    _sale(django_capture_on_commit_callbacks)
    assert not [m for m in mail.outbox if m.attachments]
    assert not AuditEvent.objects.filter(action="welcome.letter_sent").exists()


def test_after_sale_sends_the_letter_with_a_pdf(django_capture_on_commit_callbacks):
    _set_rule("welcome.after_sale", "true")
    buyer, lot = _sale(django_capture_on_commit_callbacks)
    sent = [m for m in mail.outbox if m.attachments]
    assert len(sent) == 1 and sent[0].attachments[0][0] == "welcome-letter.pdf"
    event = AuditEvent.objects.get(action="welcome.letter_sent")
    assert event.metadata == {"person_id": buyer.pk, "lot_id": lot.pk, "how": "after_sale"}


def test_after_sale_skips_a_first_owner_and_someone_without_a_login(
    django_capture_on_commit_callbacks,
):
    _set_rule("welcome.after_sale", "true")
    with django_capture_on_commit_callbacks(execute=True):
        _owner("First Owner", "first@example.org")
    _sale(django_capture_on_commit_callbacks, with_login=False)
    assert not AuditEvent.objects.filter(action="welcome.letter_sent").exists()


def test_the_after_sale_setting_is_in_the_wizard():
    from community import setup
    from community.rules import REGISTRY

    spec = REGISTRY["welcome.after_sale"]
    assert spec.default == "true"
    groups = {g for step in setup.STEPS for g in getattr(step, "groups", ())}
    assert spec.group in groups


def test_the_default_wording_is_short_and_warm_with_the_assessment(board):
    person, lot = _owner("Warm Owner", "")
    subject, paras = welcome_letter.rendered(person, lot)
    assert subject == "Welcome to the neighborhood!"
    assert paras[0] == "Dear Warm Owner,"
    text = " ".join(paras)
    assert f"welcome home to {lot.street_address}!" in text and "due on the" in text
    assert "{" not in text
    # Owner 2026-12-02: a letter that mentions the owner portal states its
    # address, printed without the scheme or "www.".
    assert "the owner portal at " in text and "http" not in text
    # A board's own saved wording is kept; only the default changed.
    welcome_letter.save(subject="Ours", body="Our own words.", actor=board)
    assert welcome_letter.rendered(person, lot) == ("Ours", ["Our own words."])


# --- The household letter (owner 2026-12-08, B084) ------------------------------------


def _household_member(name, lot, kind="authorized"):
    from community.models import Account

    person = community.record_person(display_name=name, email="", actor=SYSTEM)
    with system_access("test"):
        account = Account.objects.filter(lot=lot, closed_on__isnull=True).latest("opened_on")
    community.add_account_contact(
        account, person=person, kind=kind, start_date=days_ago(3), actor=SYSTEM
    )
    return person


def test_the_household_wording_is_its_own_append_only_kind_with_its_own_audit(board):
    from django.db import connection

    assert "{dues}" not in welcome_letter.HOUSEHOLD_DEFAULT_BODY
    for token in ("{term}", "{due_day}", "{how_to_pay}"):
        assert token not in welcome_letter.HOUSEHOLD_DEFAULT_BODY
    owner_row = welcome_letter.save(subject="Owners", body="For owners.", actor=board)
    row = welcome_letter.save(
        subject="Households", body="For {salutation} at {home}.", actor=board, kind="household"
    )
    assert row.kind == "household" and owner_row.kind == "owner"
    assert welcome_letter.current()[1] == "For owners."
    assert welcome_letter.current("household")[1] == "For {salutation} at {home}."
    assert [v.pk for v in welcome_letter.history(kind="household")] == [row.pk]
    event = AuditEvent.objects.get(action="welcome.household_letter_saved")
    assert event.target_id == str(row.pk) or str(event.target_id) == str(row.pk)
    assert AuditEvent.objects.filter(action="welcome.letter_saved").count() == 1
    with pytest.raises(welcome_letter.WelcomeLetterError):
        welcome_letter.save(subject="x", body="y", actor=board, kind="tenant")
    # Append-only in the database too.
    with pytest.raises(Exception), connection.cursor() as cursor:  # noqa: B017
        cursor.execute(
            "UPDATE community_welcomeletterversion SET kind = 'owner' WHERE id = %s", [row.pk]
        )


def test_the_household_wording_is_refused_to_an_owner(board):
    owner = make_member(lots=[LotFactory()])
    with pytest.raises(PermissionDenied):
        welcome_letter.save(subject="x", body="y", actor=owner, kind="household")


def test_the_letter_follows_the_relationship_to_the_home(board):
    owner, lot = _owner("Olive Owner", "")
    member = _household_member("Hugo Household", lot)
    assert welcome_letter.home_for(owner) == ("owner", lot)
    assert welcome_letter.home_for(member) == ("household", lot)
    text = " ".join(welcome_letter.rendered(member, lot)[1])
    assert "Dear Hugo Household," in text and "$" not in text and "assessment" not in text
    assert "{signup}" not in text and "set up your account" not in text
    viewer = _household_member("Vic Viewer", lot, kind="view_only")
    assert welcome_letter.home_for(viewer) == (None, None)


def test_the_welcome_page_shows_a_household_member_their_letter(client, board):
    from community.models import Person

    _owner_person, lot = _owner("Deed Owner", "")
    user = make_member()
    with system_access("test"):
        person = Person.objects.get(user=user)
    from community.models import Account

    with system_access("test"):
        account = Account.objects.filter(lot=lot, closed_on__isnull=True).latest("opened_on")
    community.add_account_contact(
        account, person=person, kind="authorized", start_date=days_ago(3), actor=SYSTEM
    )
    client.force_login(user)
    html = client.get(reverse("getting_started")).content.decode()
    assert 'data-testid="welcome-letter"' in html
    assert f"welcome home to {lot.street_address}" in html
    assert (
        "shares news, events and meetings" in html
        and "$" not in html.split("welcome-letter")[1][:3000]
    )


def test_the_letters_page_has_the_household_letter_and_saves_it(client, board):
    client.force_login(board)
    url = reverse("letters_settings")
    html = client.get(url).content.decode()
    assert 'data-testid="welcome-letter-household"' in html
    assert "Welcome letter for household members" in html
    client.post(
        url,
        {"section": "welcome_household", "subject": "Hi", "body": "Hello {salutation}."},
    )
    assert welcome_letter.current("household")[1] == "Hello {salutation}."
    assert welcome_letter.current()[2] is None  # the owner letter is untouched
    pdf = client.get(reverse("welcome_letter_preview") + "?kind=household")
    assert pdf.status_code == 200
    text = pdf_text(pdf.content)
    assert "Hello Pat Example." in text and "Activate your Account" in text
