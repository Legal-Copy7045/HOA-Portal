"""An owner's first day (catch-up #657 to #673) and the letters of a rented or sold home
(#676): what a used, replaced or expired invitation says, a new setup link by email, the
second sign-in step on another phone, and printed letters a tenant would open."""

from __future__ import annotations

import datetime
import re
from unittest import mock

import pytest
from django.contrib.auth.models import AnonymousUser
from django.contrib.messages import get_messages
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from accounts import enrollment, invite_email, invite_reasons, rollout, services, setup_requests
from accounts.mfa_adapter import device_name
from accounts.models import Invitation, User
from accounts.tests.test_passwordless import _accept_passwordless, _invited_owner
from accounts.tests.test_rollout import _owner, _pdf_code
from audit.models import AuditEvent
from community import services as community
from community.models import Account, Ownership, Person
from community.tests.factories import LotFactory, days_ago, enroll_totp, make_member
from community.tests.test_register_emails import _fresh_request
from core import features
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db


@pytest.fixture
def board():
    return make_member(board=True)


@pytest.fixture
def paper_on(board):
    features.set_feature("paper_invitations", True, actor=board)


def _add_tenant(lot):
    tenant = community.record_person(display_name="Casey Park (demo)", email="", actor=SYSTEM)
    with system_access("test"):
        account = Account.objects.filter(lot=lot).first()
    community.add_account_contact(account=account, person=tenant, kind="tenant", actor=SYSTEM)
    return tenant


@pytest.fixture
def rented(paper_on):
    lot = LotFactory(street_address="7 Rented Lane")
    owner = _owner("Morgan Lee (demo)", "", lot)
    _add_tenant(lot)
    return owner, lot


def _own_address(person, address):
    from community.models import ContactProfile

    with system_access("test"):
        ContactProfile.objects.update_or_create(
            person=person, defaults={"mailing_address": address}
        )
    person.refresh_from_db()


def _invs(person):
    with system_access("test"):
        return list(Invitation.objects.filter(person=person).order_by("-created_at", "-id"))


def _letter_signup(client, code, email, capture):
    """Whoever holds the letter: its code, an address of their own, the emailed code.
    Returns the last response and the titles of the emails to the board."""
    c = client.__class__()
    first = c.post(reverse("invite_code"), {"code": code})
    if first.status_code != 302:
        return first, []
    mail.outbox.clear()
    c.post(reverse("invite_accept"), {"step": "email", "email": email})
    six = re.search(r"\b(\d{6})\b", mail.outbox[-1].body).group(1)
    told = []
    with (
        mock.patch("core.delayed.tell_board", side_effect=lambda *a, **k: told.append(a[0])),
        capture(execute=True),
    ):
        last = c.post(reverse("invite_accept"), {"step": "code", "code": six})
    return last, told


_DAYS_31 = datetime.timedelta(days=31)


# --- Letters a tenant would open (#676 point 1, D-LETTER-TENANT) ----------------------


def test_a_letter_that_would_reach_a_tenant_waits_for_a_person(client, board, rented):
    owner, _lot = rented
    client.force_login(board)
    response = client.post(reverse("rollout_letters"), {"person": [owner.pk]})
    page = response.content.decode()
    assert response["Content-Type"].startswith("text/html")
    assert 'data-testid="letters-held"' in page and "7 Rented Lane" in page
    assert f"{reverse('person_detail', args=[owner.pk])}#contact" in page
    assert _invs(owner) == []  # no code exists
    assert "A tenant lives" in client.get(reverse("rollout")).content.decode()


def test_the_letter_goes_to_the_rented_home_only_when_a_person_says_so(client, board, rented):
    owner, _lot = rented
    client.force_login(board)
    form = {"person": [owner.pk], "seen": [owner.pk], "to_home": [owner.pk]}
    response = client.post(reverse("rollout_letters"), form)
    assert response["Content-Type"] == "application/pdf"
    event = AuditEvent.objects.get(action="invite.letters_printed")
    assert event.metadata["to_tenant_home"] == str(owner.pk)


def test_a_home_left_unconfirmed_gets_no_letter_and_the_others_do(client, board, rented):
    owner, _lot = rented
    other = _owner("Riley Shaw (demo)", "")
    client.force_login(board)
    form = {"person": [owner.pk, other.pk], "seen": [owner.pk]}
    response = client.post(reverse("rollout_letters"), form)
    assert response["Content-Type"] == "application/pdf"
    assert _invs(owner) == [] and len(_invs(other)) == 1
    # A home nobody was shown yet stops the whole batch, whatever else was confirmed.
    with pytest.raises(rollout.HeldLetters):
        rollout.print_letters([owner.pk, other.pk], actor=board, to_home=[other.pk])


def test_an_owner_with_a_mailing_address_of_their_own_is_not_held(board, rented):
    owner, lot = rented
    _own_address(owner, "PO Box 9\nHillcrest, PA 17000")
    assert not rollout.reaches_tenant(owner, lot)
    _data, n = rollout.print_letters([owner.pk], actor=board)
    assert n == 1
    # The home's own address typed as the mailing address still reaches the tenant.
    _own_address(owner, "7 Rented  Lane.\nHillcrest, PA 17000")
    assert rollout.reaches_tenant(owner, lot)


def test_the_co_owner_with_their_own_address_gets_the_homes_letter(board, rented):
    owner, lot = rented
    away = _owner("Avery Lee (demo)", "", lot)
    _own_address(away, "PO Box 9\nHillcrest, PA 17000")
    with mock.patch("accounts.rollout.letters_pdf", return_value=b"%PDF") as made:
        _data, n = rollout.print_letters([owner.pk, away.pk], actor=board)
    assert n == 1 and made.call_args.args[0][0]["invitation"].person_id == away.pk


@pytest.mark.parametrize(
    ("home", "typed", "held"),
    [
        ("7 Rented Lane", "7 Rented Ln\nHillcrest, PA 17000", True),
        ("7 Rented Lane, Hillcrest, PA 17000", "", True),
        ("7 Rented Lane", "7 Rented Ln, Hillcrest, PA 17000", True),
        ("7 Rented Lane", "Morgan Lee\n7 Rented Lane\nHillcrest, PA 17000", True),
        ("7 Rented Lane", "17 Rented Lane\nHillcrest, PA 17000", False),
        ("7 Rented Lane", "7 Rented Ln, Hillcrest", True),
        ("7 Rented Lane", "7 Rented Lane Hillcrest PA 17000", True),
        ("7 Rented Lane", "7 Rented Lane, Unit 2\nHillcrest, PA 17000", True),
        ("7 Rented Lane, Hillcrest", "7 Rented Ln\nHillcrest, PA 17000", True),
        ("7 Rented Lane Hillcrest PA 17000", "7 Rented Ln\nHillcrest, PA 17000", True),
        ("7 Rented Square", "7 Rented Sq\nHillcrest, PA 17000", True),
        ("Unit 2, 7 Rented Lane", "7 Rented Lane\nHillcrest, PA 17000", True),
        ("Unit 2, 7 Rented Lane", "90 Far Road, Unit 2\nHillcrest, PA 17000", False),
    ],
)
def test_a_rented_home_is_recognized_however_its_address_is_typed(paper_on, home, typed, held):
    lot = LotFactory(street_address=home)
    owner = _owner("Morgan Lee (demo)", "", lot)
    _add_tenant(lot)
    if typed:
        _own_address(owner, typed)
    assert rollout.reaches_tenant(owner, lot) is held


def test_a_letter_sent_to_another_home_of_theirs_with_a_tenant_waits_too(board, rented):
    owner, rented_lot = rented
    lives_in = LotFactory(street_address="9 Quiet Court")
    community.record_ownership(lot=lives_in, person=owner, start_date=days_ago(30), actor=SYSTEM)
    assert not rollout.reaches_tenant(owner, lives_in)
    _own_address(owner, rented_lot.street_address + "\nHillcrest, PA 17000")
    assert rollout.reaches_tenant(owner, lives_in)


def test_a_tenant_who_moved_out_holds_nothing(board, rented):
    from community.models import AccountContact

    owner, _lot = rented
    with system_access("test"):
        AccountContact.objects.update(end_date=timezone.localdate())
    assert rollout.print_letters([owner.pk], actor=board)[1] == 1


def test_letters_by_mail_are_held_the_same_way(client, board, rented):
    owner, _lot = rented
    with pytest.raises(rollout.HeldLetters):
        rollout.mail_letters([owner.pk], actor=board)
    assert _invs(owner) == []


# --- A sale ends the letter (#676 point 1b) --------------------------------------------


def test_a_letter_stops_working_when_the_ownership_ends(
    client, board, paper_on, django_capture_on_commit_callbacks
):
    lot = LotFactory()
    seller = _owner("Morgan Lee (demo)", "", lot)
    code = _pdf_code(rollout.print_letters([seller.pk], actor=board)[0])
    with system_access("test"):
        row = Ownership.objects.get(person=seller)
    community.end_ownership(ownership=row, end_date=days_ago(0), actor=SYSTEM)
    assert _invs(seller)[0].revoked_at is not None
    event = AuditEvent.objects.get(action="invite.revoked")
    assert event.metadata["reason"] == "ownership_ended"
    response, _told = _letter_signup(
        client, code, "later@example.com", django_capture_on_commit_callbacks
    )
    assert response.status_code != 302
    assert not User.objects.filter(email="later@example.com").exists()


def test_a_letter_stops_on_the_day_a_planned_sale_takes_effect(client, board, paper_on):
    seller = _owner("Morgan Lee (demo)", "", LotFactory())
    code = _pdf_code(rollout.print_letters([seller.pk], actor=board)[0])
    with system_access("test"):  # recorded weeks ahead, in effect since yesterday
        Ownership.objects.filter(person=seller).update(end_date=days_ago(1))
    assert client.post(reverse("invite_code"), {"code": code}).status_code != 302


def test_the_owner_who_stays_can_still_use_the_homes_letter(client, board, paper_on):
    lot = LotFactory()
    stays = _owner("Morgan Lee (demo)", "", lot)
    leaves = _owner("Avery Lee (demo)", "", lot)
    code = _pdf_code(rollout.print_letters([stays.pk, leaves.pk], actor=board)[0])
    with system_access("test"):
        Ownership.objects.filter(person=leaves).update(end_date=days_ago(1))
        found = services.find_open_invitation(rollout.normalize_code(code))
    assert found.person_id == stays.pk
    assert client.post(reverse("invite_code"), {"code": code}).status_code == 302


@pytest.mark.parametrize("planned", [False, True], ids=["ended_today", "planned_day_passed"])
def test_a_shared_letter_never_signs_up_a_board_member_after_the_other_owner_left(
    client, board, paper_on, planned
):
    lot = LotFactory()
    stays = _owner("Morgan Lee (demo)", "", lot)
    leaves = _owner("Avery Lee (demo)", "", lot)
    code = _pdf_code(rollout.print_letters([stays.pk, leaves.pk], actor=board)[0])
    community.record_ownership(lot=LotFactory(), person=stays, start_date=days_ago(9), actor=SYSTEM)
    with system_access("test"):
        row = Ownership.objects.get(person=leaves)
        if planned:
            Ownership.objects.filter(pk=row.pk).update(end_date=days_ago(1))
    if not planned:
        community.end_ownership(ownership=row, end_date=days_ago(0), actor=SYSTEM)
    # The one who left may hold the letter: it opens nothing of the owner with another home.
    assert client.post(reverse("invite_code"), {"code": code}).status_code != 302
    with system_access("test"), pytest.raises(services.InvitationError):
        services.accept_invitation(_invs(stays)[0], email="avery@example.com")


def test_a_mailed_letter_is_still_known_for_the_owner_who_stays(board, paper_on):
    lot = LotFactory()
    leaves = _owner("Avery Lee (demo)", "", lot)
    stays = _owner("Morgan Lee (demo)", "", lot)
    rollout.mail_letters([leaves.pk, stays.pk], actor=board)
    letter = _invs(leaves)[0]
    rollout.invitation_letter_pdf(letter, final=True)  # printed
    with system_access("test"):
        row = Ownership.objects.get(person=leaves)
    community.end_ownership(ownership=row, end_date=days_ago(0), actor=SYSTEM)
    with pytest.raises(rollout.RolloutError, match="already have an invitation letter"):
        rollout.mail_letters([stays.pk], actor=board)
    letter.refresh_from_db()
    assert letter.revoked_at is not None
    assert rollout.letter_went_out(letter, timezone.now(), by=board) == 1
    assert _invs(stays)[0].mailed_at is not None


def test_a_waiting_letter_of_an_owner_who_left_does_not_block_a_new_one(board, paper_on):
    lot = LotFactory()
    leaves = _owner("Avery Lee (demo)", "", lot)
    stays = _owner("Morgan Lee (demo)", "", lot)
    rollout.mail_letters([leaves.pk, stays.pk], actor=board)
    with pytest.raises(rollout.RolloutError, match="already have an invitation letter"):
        rollout.mail_letters([stays.pk], actor=board)
    with system_access("test"):
        row = Ownership.objects.get(person=leaves)
    community.end_ownership(ownership=row, end_date=days_ago(0), actor=SYSTEM)
    assert len(rollout.mail_letters([stays.pk], actor=board)["mailings"]) == 1


def test_a_waiting_letter_is_not_printed_for_an_owner_who_left(board, paper_on):
    lot = LotFactory()
    first = _owner("Avery Lee (demo)", "", lot)
    second = _owner("Morgan Lee (demo)", "", lot)
    rollout.mail_letters([first.pk, second.pk], actor=board)
    letter = _invs(first)[0]
    with system_access("test"):
        Ownership.objects.filter(person=second).update(end_date=days_ago(1))
    with mock.patch("accounts.rollout.letters_pdf", return_value=b"%PDF") as made:
        rollout.invitation_letter_pdf(letter, final=True)
    assert "Morgan" not in str(made.call_args.args[0][0]["names"])
    with system_access("test"):
        Ownership.objects.filter(person=first).update(end_date=days_ago(1))
    letter.refresh_from_db()
    with pytest.raises(rollout.RolloutError, match="no longer be used"):
        rollout.invitation_letter_pdf(letter, final=True)


def test_a_letter_mailed_to_a_rented_home_is_recorded_once_it_is_made(board, rented):
    from comms import document_send

    owner, _lot = rented
    said = {"to_home": [owner.pk], "seen": [owner.pk]}
    made = AuditEvent.objects.filter(action="invite.letters_to_tenant_home")
    with (
        mock.patch("comms.document_send.send", side_effect=document_send.SendError("no")),
        pytest.raises(rollout.RolloutError),
    ):
        rollout.mail_letters([owner.pk], actor=board, **said)
    assert not made.exists()
    rollout.mail_letters([owner.pk], actor=board, **said)
    assert made.get().metadata["person_ids"] == str(owner.pk)


# --- One board member records a first email (#676 point 2) ------------------------------


def _activate(client, person, actor, capture):
    person.refresh_from_db()
    invitation = services.create_invitation(person=person, actor=actor, send_email=False)
    token = services.issue_invitation_link(invitation).rstrip("/").rsplit("/", 1)[-1]
    client.get(reverse("invite_landing", args=[token]))
    told = []
    with (
        mock.patch("core.delayed.tell_board", side_effect=lambda *a, **k: told.append(a)),
        capture(execute=True),
    ):
        r = client.post(reverse("invite_accept"), {"step": "passwordless"})
    assert r.status_code == 302
    return told


def test_the_board_hears_who_recorded_a_first_email_when_it_makes_a_login(
    rf, client, board, django_capture_on_commit_callbacks
):
    person = _owner("Morgan Lee (demo)", "", LotFactory())
    community.set_email_by_board(
        person, "new-address@example.com", actor=board, request=_fresh_request(rf, board)
    )
    told = _activate(client, person, board, django_capture_on_commit_callbacks)
    assert [t[0] for t in told] == ["A login was set up at an email address the board recorded"]
    with system_access("test"):
        name = Person.objects.get(user=board).display_name
    assert name in told[0][1] and "new-address@example.com" not in told[0][1]


def test_the_board_hears_the_name_of_whoever_recorded_the_address_used(
    rf, client, board, django_capture_on_commit_callbacks
):
    other = make_member(board=True)
    person = _owner("Morgan Lee (demo)", "", LotFactory())
    for actor, email in ((board, "first@example.com"), (other, "second@example.com")):
        community.set_email_by_board(person, email, actor=actor, request=_fresh_request(rf, actor))
        person.refresh_from_db()
    assert services._first_email_set_by(person.pk) == other


def test_an_older_or_imported_email_tells_nobody(
    rf, client, board, django_capture_on_commit_callbacks
):
    person = _owner("Morgan Lee (demo)", "", LotFactory())
    with mock.patch("django.utils.timezone.now", return_value=timezone.now() - _DAYS_31):
        community.set_email_by_board(
            person, "older@example.com", actor=board, request=_fresh_request(rf, board)
        )
    assert _activate(client, person, board, django_capture_on_commit_callbacks) == []


# --- What happened to this invitation (#659, D-INVITE-WHY) -------------------------------


def test_a_used_invitation_says_to_sign_in(client):
    _person, token = _invited_owner()
    _accept_passwordless(client, token)
    page = client.__class__().get(reverse("invite_landing", args=[token]))
    assert page.status_code == 404
    text = page.content.decode()
    assert "You already activated this account" in text and reverse("account_login") in text
    assert "morgan.lee@example.com" not in text


def test_a_replaced_and_an_expired_link_say_so(client):
    person, token = _invited_owner()
    with system_access("test"):
        inv = Invitation.objects.get(person=person)
        Invitation.objects.filter(pk=inv.pk).update(
            expires_at=timezone.now() - datetime.timedelta(hours=1)
        )
    page = client.get(reverse("invite_landing", args=[token])).content.decode()
    assert "This invitation expired" in page and "expired on" in page
    services.create_invitation(person=person, actor=SYSTEM, send_email=False)
    with system_access("test"):
        newest = Invitation.objects.filter(person=person).order_by("-id").first()
    services.issue_invitation_link(newest)
    page = client.get(reverse("invite_landing", args=[token])).content.decode()
    # The same invitation is renewed or a new one is made: either way there is a newer link.
    assert "There&#x27;s a newer invitation" in page or "There's a newer invitation" in page


def test_an_old_link_of_an_account_with_no_way_to_sign_in_never_says_just_sign_in(client):
    person, first = _invited_owner()
    _accept_passwordless(client, first)
    person.refresh_from_db()
    again = services.create_invitation(person=person, actor=SYSTEM, send_email=False)
    token = services.issue_invitation_link(again).rstrip("/").rsplit("/", 1)[-1]
    with system_access("test"):
        Invitation.objects.filter(pk=again.pk).update(
            expires_at=timezone.now() - datetime.timedelta(hours=1)
        )
    page = client.__class__().get(reverse("invite_landing", args=[token])).content.decode()
    assert "This invitation expired" in page and reverse("signin_help_setup") in page
    assert "Ask the board" not in page
    enroll_totp(person.user)  # once they can sign in, that is the answer
    assert invite_reasons.why_token(token)["why"] == invite_reasons.USED


def test_a_used_link_of_an_unfinished_account_offers_a_new_setup_link(client):
    person, token = _invited_owner()
    _accept_passwordless(client, token)
    page = client.__class__().get(reverse("invite_landing", args=[token])).content.decode()
    assert "You already activated this account" in page and "ust sign in" not in page
    assert 'class="btn block" href="' + reverse("signin_help_setup") in page
    person.refresh_from_db()
    enroll_totp(person.user)
    page = client.__class__().get(reverse("invite_landing", args=[token])).content.decode()
    assert "Just sign in" in page


def test_a_letter_nobody_used_says_it_expired(board, paper_on):
    lot = LotFactory()
    one = _owner("Morgan Lee (demo)", "", lot)
    two = _owner("Avery Lee (demo)", "", lot)
    code = _pdf_code(rollout.print_letters([one.pk, two.pk], actor=board)[0])
    login = make_member()  # with a way to sign in
    with system_access("test"):
        Person.objects.filter(user=login).update(user=None)
        Person.objects.filter(pk=one.pk).update(user=login)
        Invitation.objects.update(expires_at=timezone.now() - datetime.timedelta(hours=1))
    reason = invite_reasons.why_token(rollout.normalize_code(code))
    assert reason["why"] == invite_reasons.EXPIRED


def test_a_shared_letter_that_expired_never_says_an_account_is_there(
    client, board, paper_on, stopped
):
    lot = LotFactory()
    other = _owner("Avery Lee (demo)", "", lot)
    third = _owner("Casey Lee (demo)", "", lot)
    code = _pdf_code(rollout.print_letters([other.pk, third.pk], actor=board)[0])
    with system_access("test"):
        user_id, stopped.user_id = stopped.user_id, None
        stopped.save(update_fields=["user"])
        Person.objects.filter(pk=third.pk).update(user_id=user_id)
        Invitation.objects.update(expires_at=timezone.now() - datetime.timedelta(hours=1))
    reason = invite_reasons.why_token(rollout.normalize_code(code))
    assert reason["why"] == invite_reasons.EXPIRED and reason["setup"] is False


def test_a_password_reset_offers_a_setup_link_only_to_who_can_get_one(rf, stopped):
    from accounts.password_reset import ResetFromKeyView

    def page():
        with system_access("test"):
            user = User.objects.get(pk=stopped.user_id)
        view = ResetFromKeyView()
        view.reset_user = user
        request = rf.get("/")
        request.user, request.session = AnonymousUser(), {}
        return view._second_step(request).content.decode()

    assert "Get a new setup link" in page()
    with mock.patch("accounts.password_reset.setup_again_refusal", return_value="phone codes"):
        asked = page()
    assert "Get a new setup link" not in asked and "assisted reset" in asked


def test_picking_an_owner_after_the_code_was_used_says_so(client, board, paper_on):
    lot = LotFactory()
    one = _owner("Morgan Lee (demo)", "", lot)
    two = _owner("Avery Lee (demo)", "", lot)
    code = _pdf_code(rollout.print_letters([one.pk, two.pk], actor=board)[0])
    client.post(reverse("invite_code"), {"code": code})
    services.accept_invitation(_invs(one)[0], email="morgan@example.com")
    page = client.get(reverse("invite_who"))
    assert page.status_code == 404 and "already used" in page.content.decode()


def test_a_link_an_owner_sends_itself_leaves_the_boards_daily_limit(board):
    from audit.services import record_event

    before = rollout.sent_today()
    person, _token = _invited_owner()
    assert rollout.sent_today() == before + 1
    record_event(setup_requests.SELF_SENT, target=person, metadata={"person_id": person.pk})
    assert rollout.sent_today() == before


def test_a_made_up_link_or_code_learns_nothing(client):
    page = client.get(reverse("invite_landing", args=["x" * 43])).content.decode()
    assert "This invitation link can't be used" in page
    assert invite_reasons.why("") == {} and invite_reasons.why_token("y" * 200) == {}


def test_a_mailbox_the_board_corrected_is_told_nothing():
    person, token = _invited_owner()
    with system_access("test"):
        Person.objects.filter(pk=person.pk).update(email="corrected@example.com")
    assert invite_reasons.why_token(token) == {}


@pytest.mark.parametrize(
    ("typed", "says"),
    [
        ("", "Type the code"),
        ("ABCD-EFGH", "You typed 8 characters"),
        ("ABCD-EFGH-JKMN-PQR0", "no 0 or 1"),
        ("ABCD-EFGH-JKMN-PQRS", ""),
    ],
)
def test_a_mistyped_letter_code_says_what_is_wrong(typed, says):
    problem = rollout.code_problem(typed)
    assert says in problem and bool(problem) == bool(says)


# --- A new setup link by email (#658, D59 as amended) -------------------------------------


@pytest.fixture
def stopped(client):
    """An owner who activated their account and closed the browser before choosing."""
    person, token = _invited_owner()
    _accept_passwordless(client, token)
    person.refresh_from_db()
    mail.outbox.clear()
    return person


def _self_sent():
    return AuditEvent.objects.filter(action=setup_requests.SELF_SENT)


def _request(user_id, capture):
    with (
        mock.patch(
            "accounts.tasks.send_invitation.defer",
            side_effect=lambda **k: services.send_invitation_email(k["invitation_id"]),
        ),
        capture(execute=True),
    ):
        return setup_requests.record_request(user_id)


def test_an_owner_who_never_chose_a_way_to_sign_in_gets_the_link_by_email(
    client, stopped, django_capture_on_commit_callbacks
):
    assert _request(stopped.user_id, django_capture_on_commit_callbacks) == "sent"
    assert _self_sent().get().metadata == {"person_id": stopped.pk, "user_id": stopped.user_id}
    (sent,) = mail.outbox
    assert sent.to == ["morgan.lee@example.com"] and "new setup link" in sent.subject
    assert not any(w in sent.body.lower() for w in invite_email.PHISHING_WORDS)
    token = re.search(r"/invite/([^/\s]+)/", sent.body).group(1)
    fresh = client.__class__()
    response = _accept_passwordless(fresh, token)
    assert response.status_code == 302
    assert fresh.get(reverse("mfa_index")).status_code == 200  # can choose now


def test_the_link_is_never_sent_to_anyone_who_ever_had_a_way_to_sign_in(
    stopped, django_capture_on_commit_callbacks
):
    with system_access("test"):
        user = User.objects.get(pk=stopped.user_id)
    enroll_totp(user)
    assert _request(user.pk, django_capture_on_commit_callbacks) == "not_eligible"
    assert mail.outbox == [] and not _self_sent().exists()


def test_after_three_links_in_a_day_the_board_is_asked(stopped, django_capture_on_commit_callbacks):
    done = [_request(stopped.user_id, django_capture_on_commit_callbacks) for _ in range(4)]
    assert done[:3] == ["sent"] * 3 and done[3] != "sent"
    assert len(mail.outbox) == 3
    assert AuditEvent.objects.filter(action=setup_requests.ACTION).count() == 1


def test_a_seat_or_staff_role_still_asks_the_board(stopped, django_capture_on_commit_callbacks):
    with mock.patch("accounts.phone_signin.elevated", return_value=True):
        assert _request(stopped.user_id, django_capture_on_commit_callbacks) != "sent"
    assert mail.outbox == [] and not _self_sent().exists()


def test_an_address_changed_on_the_record_gets_no_link(stopped, django_capture_on_commit_callbacks):
    with system_access("test"):
        Person.objects.filter(pk=stopped.pk).update(email="someone.else@example.com")
    assert _request(stopped.user_id, django_capture_on_commit_callbacks) != "sent"
    assert mail.outbox == []


def test_the_expired_page_sends_the_link_with_one_press(
    client, stopped, django_capture_on_commit_callbacks
):
    session = client.session
    session.pop(enrollment.SESSION_KEY, None)
    session.save()
    response = client.get(reverse("home"))
    assert response["Location"] == reverse("account_setup_expired")
    page = client.get(response["Location"]).content.decode()
    assert 'data-testid="email-me-setup"' in page
    with mock.patch("accounts.tasks.record_setup_link_request.defer") as defer:
        with django_capture_on_commit_callbacks(execute=True):
            client.post(reverse("signin_help_setup"), {"who": "me"})
        assert defer.call_args.kwargs == {"user_id": stopped.user_id}
        defer.reset_mock()
        # Another browser that never proved anything is asked for the email.
        other = client.__class__().post(reverse("signin_help_setup"), {"who": "me"})
        assert other["Location"] == reverse("signin_help_setup") and not defer.called


# --- Signing in and setting up (#657, #660, #666, #668, #670, #673) -----------------------


def _second_step(client, owner, settings):
    settings.SIGNIN_MAIL_INLINE = True
    mail.outbox.clear()
    client.post(reverse("account_request_login_code"), {"email": owner.email})
    code = re.findall(r"^[A-Z0-9-]{6,12}$", mail.outbox[-1].body, flags=re.M)[0]
    client.post(reverse("account_confirm_login_code"), {"code": code})
    return client.get(reverse("mfa_authenticate")).content.decode()


def test_the_second_step_asks_only_for_what_the_owner_set_up(client, settings):
    from allauth.mfa.models import Authenticator

    passkey = make_member(lots=[LotFactory()], mfa=False)
    Authenticator.objects.create(
        user=passkey, type=Authenticator.Type.WEBAUTHN, data={"name": "iPhone"}
    )
    with mock.patch("allauth.mfa.webauthn.internal.auth.begin_authentication", return_value={}):
        page = _second_step(client, passkey, settings)
    assert "authenticator app" not in page.split("<main", 1)[-1].split("</main>", 1)[0].lower()
    app = make_member(lots=[LotFactory()], mfa=False)
    enroll_totp(app)
    assert "authenticator app" in _second_step(client.__class__(), app, settings).lower()


@pytest.mark.parametrize("name", ["pwa_service_worker", "pwa_manifest"])
def test_the_apps_own_files_queue_no_message_during_setup(client, name):
    client.force_login(make_member(lots=[LotFactory()], mfa=False))
    response = client.get(reverse(name))
    assert response.status_code == 200
    assert list(get_messages(response.wsgi_request)) == []


@pytest.mark.parametrize(
    ("agent", "name"),
    [
        ("Mozilla/5.0 (iPhone; CPU iPhone OS 19_0 like Mac OS X)", "iPhone"),
        ("Mozilla/5.0 (Linux; Android 16; Pixel)", "Android device"),
        ("Mozilla/5.0 (Windows NT 10.0; Win64; x64)", "Windows computer"),
        ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Version/19 Safari/605", "Mac or iPad"),
        ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Chrome/140.0 Safari/537", "Mac"),
        ("", "Passkey"),
    ],
)
def test_a_passkey_is_named_after_its_device(agent, name):
    assert device_name(agent) == name


def test_the_right_emailed_code_makes_the_login_at_once(
    client, board, paper_on, django_capture_on_commit_callbacks
):
    owner = _owner("Morgan Lee (demo)", "", LotFactory())
    code = _pdf_code(rollout.print_letters([owner.pk], actor=board)[0])
    response, told = _letter_signup(
        client, code, "morgan@example.com", django_capture_on_commit_callbacks
    )
    assert response.status_code == 302 and User.objects.filter(email="morgan@example.com").exists()
    assert told == ["A login was set up from a printed invitation letter"]


def test_a_co_owners_invitation_names_who_asked_for_it():
    lot = LotFactory()
    person = _owner("Casey Lee (demo)", "casey@example.com", lot)
    parts = invite_email.compose(
        person=person,
        link="https://portal.example.com/i/x/",
        expires_at=timezone.now(),
        invited_by="Morgan Lee (demo)",
    )
    assert "Morgan Lee (demo), the other owner of your home, invited you." in parts["text"]


def test_an_invitation_has_no_change_your_notices_link():
    from core.email_html import add_html

    _person, _token = _invited_owner()
    message = mail.outbox[-1]
    add_html(message)
    html = message.alternatives[0][0]
    assert "Activate" in html and "Change your notices" not in html
