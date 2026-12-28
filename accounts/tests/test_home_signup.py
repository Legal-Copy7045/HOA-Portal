"""One letter and code per home, "Which owner are you?", co-owner invitations
by email and "This wasn't me" (D-OWNER-SETUP, owner 2026-12-19)."""

from __future__ import annotations

import re
from unittest import mock

import pytest
from django.core import mail
from django.test import Client
from django.urls import reverse

from accounts import home_signup, rollout, services
from accounts.models import Invitation, InvitationChannel, User
from accounts.tests.test_rollout import _owner, _pdf_code
from audit.models import AuditEvent
from community.models import Person
from community.tests.factories import LotFactory, enroll_totp, make_member
from core import features
from core.scoping import system_access

pytestmark = pytest.mark.django_db


@pytest.fixture
def board():
    return make_member(board=True)


@pytest.fixture
def paper_on(board):
    features.set_feature("paper_invitations", True, actor=board)


@pytest.fixture
def home():
    return LotFactory()


@pytest.fixture
def couple(home):
    return _owner("Morgan Lee (demo)", "", home), _owner("Casey Lee (demo)", "", home)


def _invs(person):
    with system_access("t"):
        return list(Invitation.objects.filter(person=person).order_by("-created_at"))


def _print(client, board, people):
    client.force_login(board)
    response = client.post(reverse("rollout_letters"), {"person": [p.pk for p in people]})
    assert response["Content-Type"] == "application/pdf"
    client.logout()
    return response.content


def test_one_letter_and_code_covers_every_owner_of_the_home(client, board, paper_on, couple):
    morgan, casey = couple
    data, n = rollout.print_letters([morgan.pk, casey.pk], actor=board)
    assert n == 1  # one letter for the home
    code = _pdf_code(data).replace("-", "")
    a, b = _invs(morgan)[0], _invs(casey)[0]
    assert a.token_hash == b.token_hash == services.token_hash(code)
    assert a.letter_lot_id == b.letter_lot_id is not None


def test_owners_of_different_homes_get_their_own_letters(board, paper_on):
    one, two = _owner("One (demo)", ""), _owner("Two (demo)", "")
    _data, n = rollout.print_letters([one.pk, two.pk], actor=board)
    assert n == 2
    assert _invs(one)[0].token_hash != _invs(two)[0].token_hash


def test_which_owner_are_you_lists_the_letters_names_only(client, board, paper_on, couple):
    _morgan, casey = couple
    data = _print(client, board, couple)
    code = _pdf_code(data)
    response = client.post(reverse("invite_code"), {"code": code})
    assert response["Location"] == reverse("invite_who")
    page = client.get(reverse("invite_who")).content.decode()
    assert "Which owner are you?" in page
    assert "Morgan Lee (demo)" in page and "Casey Lee (demo)" in page
    # Nothing about the home but its label; no email, phone or other owners.
    assert "@" not in page.split("<main", 1)[-1].split("</main>", 1)[0]
    casey_inv = _invs(casey)[0]
    response = client.post(reverse("invite_who"), {"owner": str(casey_inv.pk)})
    assert response["Location"] == reverse("invite_accept")
    assert "Casey Lee (demo)" in client.get(reverse("invite_accept")).content.decode()


def test_who_page_needs_the_code_in_this_session(client):
    assert client.get(reverse("invite_who")).status_code == 404


def test_a_made_up_owner_id_is_refused(client, board, paper_on, couple):
    other = _owner("Someone Else (demo)", "")
    rollout.print_letters([other.pk], actor=board)
    data = _print(client, board, couple)
    client.post(reverse("invite_code"), {"code": _pdf_code(data)})
    response = client.post(reverse("invite_who"), {"owner": str(_invs(other)[0].pk)})
    assert response.status_code == 200 and b"Pick your name" in response.content


def test_signing_up_closes_the_others_on_the_letter(client, board, paper_on, couple):
    morgan, casey = couple
    data = _print(client, board, couple)
    client.post(reverse("invite_code"), {"code": _pdf_code(data)})
    client.post(reverse("invite_who"), {"owner": str(_invs(morgan)[0].pk)})
    client.post(reverse("invite_accept"), {"step": "email", "email": "morgan@example.com"})
    number = re.search(r"\b(\d{6})\b", mail.outbox[-1].body).group(1)
    # The right code makes the login: nothing more to press (#670).
    response = client.post(reverse("invite_accept"), {"step": "code", "code": number})
    assert response["Location"] == reverse("mfa_index")
    user = User.objects.get(email="morgan@example.com")
    assert not user.has_usable_password()
    closed = _invs(casey)[0]
    assert closed.revoked_at is not None and closed.token_hash == ""  # nosec B105 - an emptied hash
    assert AuditEvent.objects.filter(
        action="invite.revoked", metadata__reason="home_code_used"
    ).exists()
    # The letter's code no longer works for anyone.
    other = Client()
    page = other.post(reverse("invite_code"), {"code": _pdf_code(data)})
    assert page.status_code == 404 and b"This code was already used" in page.content


def test_one_owner_on_the_letter_goes_straight_on(client, board, paper_on):
    solo = _owner("Solo Owner (demo)", "")
    data = _print(client, board, [solo])
    response = client.post(reverse("invite_code"), {"code": _pdf_code(data)})
    assert response["Location"] == reverse("invite_accept")


def test_the_mail_queue_lists_a_homes_letter_once(board, paper_on, couple):
    morgan, casey = couple
    rollout.print_letters([morgan.pk, casey.pk], actor=board)
    rows = rollout.letters_to_mail()
    assert len(rows) == 1
    assert rollout.record_mailed([rows[0].pk], actor=board) == 2


def test_a_mailed_letter_gives_every_owner_on_it_the_new_code(board, paper_on, couple):
    morgan, casey = couple
    rollout.print_letters([morgan.pk, casey.pk], actor=board)
    first = _invs(morgan)[0]
    before = first.token_hash
    rollout.invitation_letter_pdf(first, final=True)
    a, b = _invs(morgan)[0], _invs(casey)[0]
    assert a.token_hash == b.token_hash != before


# --- Co-owner invitations --------------------------------------------------------------


def _signed_up(person, email):
    """A login for ``person`` (an owner who just signed up)."""
    from community.tests.factories import UserFactory

    user = UserFactory(email=email)
    with system_access("t"):
        Person.objects.filter(pk=person.pk).update(user=user, email=email)
    enroll_totp(user)
    return user


def test_an_owner_invites_a_co_owner_with_no_email_by_typing_one(couple, board):
    morgan, casey = couple
    user = _signed_up(morgan, "morgan@example.com")
    with mock.patch("accounts.tasks.send_invitation.defer"):
        inv = home_signup.invite_co_owner(user, casey.pk, email="casey@example.com")
    assert inv.channel == InvitationChannel.COOWNER and inv.email == "casey@example.com"
    with system_access("t"):
        assert Invitation.objects.get(pk=inv.pk).invited_by_id == user.pk
        assert Person.objects.get(pk=casey.pk).email == ""  # unchanged until used
    event = AuditEvent.objects.get(action="invite.coowner_sent")
    assert event.metadata == {"person_id": casey.pk, "on_file": False}
    assert "casey@" not in str(event.metadata)
    # The link works and the address becomes the record's when used.
    mail.outbox = []
    services.send_invitation_email(inv.pk)
    token = re.search(r"/invite/([^/\s]+)/", mail.outbox[-1].body).group(1)
    other = Client()
    other.get(reverse("invite_landing", args=[token]))
    assert other.post(reverse("invite_accept"), {"step": "passwordless"})["Location"] == reverse(
        "mfa_index"
    )
    with system_access("t"):
        assert Person.objects.get(pk=casey.pk).email == "casey@example.com"


def test_the_address_on_record_always_wins(home, board):
    morgan = _owner("Morgan Lee (demo)", "", home)
    casey = _owner("Casey Lee (demo)", "casey.record@example.com", home)
    user = _signed_up(morgan, "morgan@example.com")
    with mock.patch("accounts.tasks.send_invitation.defer"):
        inv = home_signup.invite_co_owner(user, casey.pk, email="attacker@example.net")
    assert inv.channel == InvitationChannel.EMAIL and inv.email == "casey.record@example.com"


def test_only_owners_of_the_same_home(couple):
    morgan, _casey = couple
    stranger = _owner("Stranger (demo)", "")
    user = _signed_up(morgan, "morgan@example.com")
    with pytest.raises(home_signup.HomeSignupError):
        home_signup.invite_co_owner(user, stranger.pk, email="x@example.com")


def test_co_owner_invitations_are_limited_per_day(home):
    morgan = _owner("Morgan Lee (demo)", "", home)
    others = [_owner(f"Other {i} (demo)", "", home) for i in range(6)]
    user = _signed_up(morgan, "morgan@example.com")
    with mock.patch("accounts.tasks.send_invitation.defer"):
        for i, person in enumerate(others[:5]):
            home_signup.invite_co_owner(user, person.pk, email=f"o{i}@example.com")
        with pytest.raises(home_signup.HomeSignupError):
            home_signup.invite_co_owner(user, others[5].pk, email="o5@example.com")


def test_co_owners_list_masks_the_address_on_record(home):
    morgan = _owner("Morgan Lee (demo)", "", home)
    _owner("Casey Lee (demo)", "casey.record@example.com", home)
    user = _signed_up(morgan, "morgan@example.com")
    rows = home_signup.co_owners(user)
    assert [r["name"] for r in rows] == ["Casey Lee (demo)"]
    assert rows[0]["masked"] == "c\u2022\u2022\u2022@example.com"
    assert "casey.record" not in str(rows)


# --- "Your account was activated" and "This wasn't me" -------------------------------------


def test_a_new_login_gets_the_set_up_notice_with_a_not_me_link(
    client, django_capture_on_commit_callbacks
):
    from accounts.tasks import send_signup_notice
    from accounts.tests.test_passwordless import _accept_passwordless, _invited_owner

    _person, token = _invited_owner()
    mail.outbox = []
    with (
        mock.patch("accounts.tasks.send_signup_notice.defer") as defer,
        django_capture_on_commit_callbacks(execute=True),
    ):
        _accept_passwordless(client, token)
    # A queued, retried job carrying only the login id.
    user = User.objects.get(email="morgan.lee@example.com")
    defer.assert_called_once_with(user_id=user.pk)
    send_signup_notice(user_id=user.pk)
    notice = next(m for m in mail.outbox if "account was activated" in m.subject)
    assert notice.to == ["morgan.lee@example.com"]
    link = re.search(r"https?://\S+/sign-in-help/not-me/\S+/", notice.body).group(0)
    path = link.split("://", 1)[1].split("/", 1)[1]
    other = Client()
    page = other.get("/" + path)
    assert page.status_code == 200 and b"Lock the account" in page.content
    user = User.objects.get(email="morgan.lee@example.com")
    assert user.is_active  # a GET (a mail scanner) changes nothing
    with django_capture_on_commit_callbacks(execute=True):
        done = other.post("/" + path)
    assert b"The account is locked" in done.content
    user.refresh_from_db()
    assert not user.is_active
    event = AuditEvent.objects.get(action="login.not_me")
    assert event.metadata == {"user_id": user.pk, "locked": True, "generation": 0}


def test_a_forged_or_old_not_me_link_does_nothing(client):
    page = client.get(reverse("signup_not_me", args=["1.1:forged:sig"]))
    assert page.status_code == 404


def test_a_board_login_is_reported_not_locked():
    member = make_member(board=True)
    assert home_signup.lock_not_me(home_signup.not_me_token(member)) is False
    member.refresh_from_db()
    assert member.is_active


def test_the_not_me_link_locks_once_and_is_checked_under_the_lock():
    from community.tests.factories import UserFactory

    user = UserFactory(email="pat@example.com")
    token = home_signup.not_me_token(user)
    assert home_signup.lock_not_me(token) is True
    # The lock ended every session (a new generation): the same link is spent.
    assert home_signup.lock_not_me(token) is None
    assert AuditEvent.objects.filter(action="login.not_me").count() == 1


def test_not_me_opens_in_a_browser_half_way_through_setup(client):
    """RequireMFAMiddleware lets the link through for a login with no method yet."""
    from community.tests.factories import UserFactory

    user = UserFactory(email="pat@example.com")
    client.force_login(user)
    page = client.get(reverse("signup_not_me", args=[home_signup.not_me_token(user)]))
    assert page.status_code == 200 and b"Lock the account" in page.content


def test_the_set_up_notice_job_raises_so_it_is_retried():
    from community.tests.factories import UserFactory

    user = UserFactory(email="pat@example.com")
    with (
        mock.patch("django.core.mail.send_mail", side_effect=OSError("down")),
        pytest.raises(OSError),
    ):
        home_signup.send_set_up_notice_by_id(user.pk)


def test_a_co_owner_invite_leaves_the_boards_open_invitation_alone(couple, board, paper_on):
    morgan, casey = couple
    rollout.print_letters([casey.pk], actor=board)
    letter = _invs(casey)[0]
    user = _signed_up(morgan, "morgan@example.com")
    with (
        mock.patch("accounts.tasks.send_invitation.defer"),
        pytest.raises(home_signup.HomeSignupError, match="already sent"),
    ):
        home_signup.invite_co_owner(user, casey.pk, email="casey@example.com")
    letter.refresh_from_db()
    assert letter.status == "pending"


def test_a_later_letter_for_one_owner_is_not_rotated_by_the_homes_mailing(board, paper_on, couple):
    """The mailed letter's final render changes only the invitations sharing its code."""
    morgan, casey = couple
    with system_access("t"):
        lot = morgan.ownerships.first().lot
    first = rollout._home_invitations(
        lot, [{"person": morgan}, {"person": casey}], actor=board, request=None
    )
    rollout._bind_letter(first)
    # Later, a letter for Casey alone (Casey's first invitation is revoked).
    _later, _n = rollout.print_letters([casey.pk], actor=board)
    casey_now = _invs(casey)[0]
    kept = casey_now.token_hash
    rollout.invitation_letter_pdf(first[0], final=True)
    casey_now.refresh_from_db()
    assert casey_now.token_hash == kept


def test_accepting_rechecks_the_proved_code_on_the_locked_row(board, paper_on, couple):
    morgan, _casey = couple
    rollout.print_letters([morgan.pk], actor=board)
    inv = _invs(morgan)[0]
    with pytest.raises(services.InvitationError):
        services.accept_invitation(
            inv, email="morgan@example.com", token_hash=services.token_hash("OLDCODE")
        )


def _arc_role(person):
    from community.models import AppointedBy, Role, RoleAssignment
    from community.tests.factories import days_ago

    with system_access("t"):
        RoleAssignment.objects.create(
            person=person,
            role=Role.ARC_REVIEWER,
            start_date=days_ago(10),
            appointed_by=AppointedBy.BOARD,
            citation="Declaration (test)",
        )


def test_a_typed_address_never_makes_a_login_with_a_role_or_another_home(couple, board):
    """Release 0.142 review EXP-001: an owner's typed address can't create a
    co-owner's login that would carry a role or a home the inviter doesn't share."""
    morgan, casey = couple
    user = _signed_up(morgan, "morgan@example.com")
    _arc_role(casey)
    with (
        mock.patch("accounts.tasks.send_invitation.defer") as defer,
        pytest.raises(home_signup.HomeSignupError, match="board needs to invite"),
    ):
        home_signup.invite_co_owner(user, casey.pk, email="typed@example.com")
    assert defer.call_count == 0 and _invs(casey) == []
    home_two = LotFactory()
    other = _owner("Riley Lee (demo)", "", morgan_home := _owned_lot(morgan))
    _owner_also(other, home_two)
    with pytest.raises(home_signup.HomeSignupError, match="board needs to invite"):
        home_signup.invite_co_owner(user, other.pk, email="typed2@example.com")
    assert morgan_home is not None and _invs(other) == []


def test_a_typed_address_never_makes_a_login_that_is_another_homes_contact(couple, board):
    """CodeRabbit sweep (signin-security F003): a co-owner who is a view-only contact on
    another home's account would bring that home's statement with the new login, so the
    owner's typed address can't make it; the board invites them itself."""
    from community import services as community
    from community.models import Account
    from core.policy import SYSTEM

    morgan, casey = couple
    user = _signed_up(morgan, "morgan@example.com")
    elsewhere = LotFactory()
    _owner("Riley Park (demo)", "", elsewhere)
    with system_access("t"):
        account = Account.objects.get(lot=elsewhere, closed_on__isnull=True)
    community.add_account_contact(account, person=casey, kind="view_only", actor=SYSTEM)
    with (
        mock.patch("accounts.tasks.send_invitation.defer") as defer,
        pytest.raises(home_signup.HomeSignupError, match="board needs to invite"),
    ):
        home_signup.invite_co_owner(user, casey.pk, email="typed@example.com")
    assert defer.call_count == 0 and _invs(casey) == []


def test_which_owner_are_you_never_offers_an_owner_with_a_role(client, board, paper_on, couple):
    """Release 0.142 review EXP-001: whoever holds the home's letter can't sign
    up as a co-owner with a seat, office or role."""
    _morgan, casey = couple
    code = _pdf_code(_print(client, board, couple))
    _arc_role(casey)  # after the letter: none is offered once they have it
    response = client.post(reverse("invite_code"), {"code": code})
    assert response["Location"] == reverse("invite_who")
    page = client.get(reverse("invite_who")).content.decode()
    assert "Morgan Lee (demo)" in page and "Casey Lee (demo)" not in page
    casey_inv = _invs(casey)[0]
    response = client.post(reverse("invite_who"), {"owner": str(casey_inv.pk)})
    assert response.status_code == 200 and "Pick your name to go on." in response.content.decode()


def _owned_lot(person):
    from community.models import Ownership

    with system_access("t"):
        return Ownership.objects.filter(person=person).first().lot


def _owner_also(person, lot):
    from community import services as community
    from community.tests.factories import days_ago
    from core.policy import SYSTEM

    community.record_ownership(person=person, lot=lot, start_date=days_ago(30), actor=SYSTEM)


def test_a_letter_down_to_one_owner_with_a_role_is_refused(client, board, paper_on, couple):
    """Release 0.142 stand-in SIR-001: when only the role holder's copy of a
    shared letter is still open, the letter doesn't go straight to their sign-up."""
    morgan, casey = couple
    code = _pdf_code(_print(client, board, couple))
    _arc_role(casey)
    with system_access("t"):
        Invitation.objects.filter(pk=_invs(morgan)[0].pk).update(revoked_at=timezone_now())
    response = client.post(reverse("invite_code"), {"code": code})
    assert response.status_code == 404
    assert client.get(reverse("invite_accept")).status_code != 200 or (
        "Casey Lee (demo)" not in client.get(reverse("invite_accept")).content.decode()
    )


def timezone_now():
    from django.utils import timezone

    return timezone.now()


def test_a_co_owner_link_is_checked_again_when_accepted(couple, board):
    """Release 0.142 stand-in SIR-006: a role recorded after the owner's typed
    invitation was sent stops the sign-up at acceptance."""
    morgan, casey = couple
    user = _signed_up(morgan, "morgan@example.com")
    with mock.patch("accounts.tasks.send_invitation.defer"):
        inv = home_signup.invite_co_owner(user, casey.pk, email="casey@example.com")
    _arc_role(casey)
    with pytest.raises(services.InvitationError):
        services.accept_invitation(inv, password=None)
    with system_access("t"):
        assert Person.objects.get(pk=casey.pk).user_id is None


def test_which_owner_are_you_never_offers_an_owner_of_another_home_too(
    client, board, paper_on, couple
):
    """Catch-up #295 (0.142 EXP-001 leftover): an owner of two homes is left
    off a shared letter, so its other holder can't sign up as them and see
    their other home; the board invites them itself."""
    from community.tests.factories import LotFactory

    morgan, casey = couple
    code = _pdf_code(_print(client, board, [morgan, casey]))
    _owner_also(casey, LotFactory())
    response = client.post(reverse("invite_code"), {"code": code})
    assert response["Location"] == reverse("invite_who")
    page = client.get(reverse("invite_who")).content.decode()
    assert "Morgan Lee (demo)" in page and "Casey Lee (demo)" not in page
    # Down to that owner's copy alone, the letter is refused.
    with system_access("t"):
        Invitation.objects.filter(person=morgan).update(revoked_at=timezone_now())
    other = Client()
    assert other.post(reverse("invite_code"), {"code": code}).status_code == 404


def test_a_board_email_correction_during_acceptance_refuses_the_co_owner_link(couple, board):
    """CodeRabbit sweep (signin-security): the address is checked again once
    the person's row is locked, so a correction committed in between wins."""
    morgan, casey = couple
    user = _signed_up(morgan, "morgan@example.com")
    with mock.patch("accounts.tasks.send_invitation.defer"):
        inv = home_signup.invite_co_owner(user, casey.pk, email="casey@example.com")
    with system_access("t"):
        Invitation.objects.filter(pk=inv.pk).update(sent_at=timezone_now())
        inv.refresh_from_db()
    real = services._matches_record
    calls = []

    def first_passes_then_board_corrects(invitation):
        calls.append(invitation.pk)
        if len(calls) == 1:
            ok = real(invitation)
            with system_access("t"):
                Person.objects.filter(pk=casey.pk).update(email="casey.fixed@example.com")
            return ok
        return real(invitation)

    with (
        mock.patch.object(services, "_matches_record", first_passes_then_board_corrects),
        pytest.raises(services.InvitationError),
    ):
        services.accept_invitation(inv)
    assert len(calls) == 2
    with system_access("t"):
        # The refusal rolls the whole step back (the simulated correction too).
        assert Person.objects.get(pk=casey.pk).user_id is None
