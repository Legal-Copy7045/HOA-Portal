"""Co-owner invitations and "Tell the board" in the owner setup wizard: every
try counts, an address with a login isn't told apart, the board hears of a
typed address at once (catch-up #294 SIR-001..003, #295 BUG-004/SEC-003).
Fictional data only."""

from __future__ import annotations

from unittest import mock

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from accounts import home_signup
from accounts.tests.test_home_signup import _signed_up
from accounts.tests.test_rollout import _owner
from community.models import Role
from community.tests.factories import LotFactory, UserFactory, make_member

pytestmark = pytest.mark.django_db


@pytest.fixture
def couple():
    home = LotFactory()
    return _owner("Morgan Lee (demo)", "", home), _owner("Casey Lee (demo)", "", home)


def test_an_address_with_a_login_looks_sent_but_makes_nothing(
    couple, django_capture_on_commit_callbacks
):
    """Catch-up #310: the page answers as if sent; no invitation is made and
    the address's holder is told someone tried it (no link or code)."""
    from django.core import mail

    from accounts.models import Invitation
    from core.scoping import system_access

    morgan, casey = couple
    user = _signed_up(morgan, "morgan@example.com")
    UserFactory(email="taken@example.com")
    mail.outbox = []
    with django_capture_on_commit_callbacks(execute=True):
        assert home_signup.invite_co_owner(user, casey.pk, email="taken@example.com") is None
    with system_access("t"):
        assert not Invitation.objects.filter(person=casey).exists()
    (notice,) = mail.outbox
    assert notice.to == ["taken@example.com"] and "/invite/" not in notice.body
    # Their own address is plainly refused (it tells them nothing new).
    with pytest.raises(home_signup.HomeSignupError) as refused:
        home_signup.invite_co_owner(user, casey.pk, email="morgan@example.com")
    assert str(refused.value) == home_signup.NOT_THAT_ADDRESS


def test_refused_tries_count_towards_the_daily_limit(couple):
    morgan, casey = couple
    user = _signed_up(morgan, "morgan@example.com")
    for _ in range(home_signup.COOWNER_TRIES_PER_DAY):
        with pytest.raises(home_signup.HomeSignupError, match="that address"):
            home_signup.invite_co_owner(user, casey.pk, email="morgan@example.com")
    with (
        mock.patch("accounts.tasks.send_invitation.defer"),
        pytest.raises(home_signup.HomeSignupError, match="several invitations today"),
    ):
        home_signup.invite_co_owner(user, casey.pk, email="casey@example.com")


def test_the_board_is_told_at_once_of_a_typed_address_masked(couple):
    morgan, casey = couple
    user = _signed_up(morgan, "morgan@example.com")
    with (
        mock.patch("accounts.tasks.send_invitation.defer"),
        mock.patch("core.delayed.tell_board") as told,
    ):
        home_signup.invite_co_owner(user, casey.pk, email="casey@example.com")
    (call,) = told.call_args_list
    subject, body, link = call.args
    assert "typed" in subject
    assert "c\u2022\u2022\u2022@example.com" in body and "casey@example.com" not in body
    assert link == reverse("person_detail", args=[casey.pk])


def test_an_address_on_record_tells_the_board_nothing_new():
    home = LotFactory()
    morgan = _owner("Morgan Lee (demo)", "", home)
    casey = _owner("Casey Lee (demo)", "casey.record@example.com", home)
    user = _signed_up(morgan, "morgan@example.com")
    with (
        mock.patch("accounts.tasks.send_invitation.defer"),
        mock.patch("core.delayed.tell_board") as told,
    ):
        home_signup.invite_co_owner(user, casey.pk)
    assert told.call_args_list == []


def test_telling_the_board_is_limited_per_day_and_owners_only(couple, client):
    morgan, _casey = couple
    user = _signed_up(morgan, "morgan@example.com")
    with mock.patch("core.delayed.tell_board") as told:
        for _ in range(home_signup.ASK_BOARD_PER_DAY):
            home_signup.ask_board_to_add_owner(user, words="Our co-owner is missing")
        with pytest.raises(home_signup.HomeSignupError, match="several times today"):
            home_signup.ask_board_to_add_owner(user, words="Again")
    assert len(told.call_args_list) == home_signup.ASK_BOARD_PER_DAY
    # The wizard page says so instead of failing.
    client.force_login(user)
    response = client.post(
        reverse("owner_setup_step", args=["home"]),
        {"action": "ask_board", "words": "Once more"},
        follow=True,
    )
    assert response.status_code == 200
    assert "several times today" in response.content.decode()
    # Staff are refused in the service itself.
    auditor = make_member(roles=[Role.AUDITOR])
    with pytest.raises(PermissionDenied):
        home_signup.ask_board_to_add_owner(auditor, words="x")


def test_a_not_me_link_that_did_not_lock_tells_the_board_once():
    """Catch-up #295 BUG-005: a board or staff login is reported, not locked;
    using the link again neither audits nor emails the board again."""
    from audit.models import AuditEvent

    member = make_member(board=True)
    token = home_signup.not_me_token(member)
    with mock.patch("core.delayed.tell_board") as told:
        assert home_signup.lock_not_me(token) is False
        assert home_signup.lock_not_me(token) is False
        assert home_signup.lock_not_me(token) is False
    assert len(told.call_args_list) == 1
    assert AuditEvent.objects.filter(action="login.not_me").count() == 1
    member.refresh_from_db()
    assert member.is_active


def test_a_later_set_up_emails_not_me_link_is_reported_again():
    """Review SIR-003: "once" is per link (the login's session generation)."""
    from accounts.models import User

    member = make_member(board=True)
    with mock.patch("core.delayed.tell_board") as told:
        home_signup.lock_not_me(home_signup.not_me_token(member))
        User.objects.filter(pk=member.pk).update(session_generation=member.session_generation + 1)
        member.refresh_from_db()
        home_signup.lock_not_me(home_signup.not_me_token(member))
    assert len(told.call_args_list) == 2


def _wizard_owners(client, user) -> str:
    import re

    client.force_login(user)
    page = client.get(reverse("owner_setup_step", args=["home"])).content.decode()
    rows = re.findall(r'<li data-testid="co-owner">.*?</li>', page, re.S)
    return re.sub(r"\s+", " ", " ".join(rows))


def test_a_taken_address_and_a_real_invitation_look_the_same_afterwards(
    client, django_capture_on_commit_callbacks
):
    """Catch-up #310 (stand-in SIR-004): after the invite, the wizard shows
    "Invited" either way and the try counts toward the day's invitations, so
    the page never tells whether a typed address has a login."""
    pages, counts = [], []
    for typed in ("taken@example.com", "fresh@example.com"):
        home = LotFactory()
        morgan = _owner("Morgan Lee (demo)", "", home)
        casey = _owner("Casey Lee (demo)", "", home)
        user = _signed_up(morgan, f"morgan.{typed}")
        if typed.startswith("taken"):
            UserFactory(email=typed)
        with (
            mock.patch("accounts.tasks.send_invitation.defer"),
            mock.patch("core.delayed.tell_board") as told,
            django_capture_on_commit_callbacks(execute=True),
        ):
            made = home_signup.invite_co_owner(user, casey.pk, email=typed)
        (call,) = told.call_args_list  # the board hears of the typed address either way
        assert "\u2022\u2022\u2022@example.com" in call.args[1] and typed not in call.args[1]
        # Release 0.145 review SIR-501: no invitation to revoke when the address was taken.
        taken = typed.startswith("taken")
        assert ("no invitation was made" in call.args[1]) is taken
        assert ("revoke the invitation" in call.args[1]) is not taken
        if made is not None:
            from accounts import services

            services.send_invitation_email(made.pk)  # the worker's send mints the link
        pages.append(_wizard_owners(client, user))
        counts.append(home_signup._sent_today(user))
        (row,) = home_signup.co_owners(user)
        assert row["invited"] is True
        # Every owner of the home sees it, as with a real invitation.
        other = _owner("Riley Lee (demo)", "", home)
        assert [
            r["invited"]
            for r in home_signup.co_owners(_signed_up(other, f"riley.{typed}"))
            if r["person_id"] == casey.pk
        ] == [True]
    assert pages[0] == pages[1] and ">Invited<" in pages[0]
    assert counts == [1, 1]
