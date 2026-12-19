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


def test_an_address_with_a_login_gets_the_same_words_as_any_refused_one(couple):
    morgan, casey = couple
    user = _signed_up(morgan, "morgan@example.com")
    UserFactory(email="taken@example.com")
    for typed in ("taken@example.com", "morgan@example.com"):
        with pytest.raises(home_signup.HomeSignupError) as refused:
            home_signup.invite_co_owner(user, casey.pk, email=typed)
        assert str(refused.value) == home_signup.NOT_THAT_ADDRESS
        assert "account" not in str(refused.value)


def test_refused_tries_count_towards_the_daily_limit(couple):
    morgan, casey = couple
    user = _signed_up(morgan, "morgan@example.com")
    UserFactory(email="taken@example.com")
    for _ in range(home_signup.COOWNER_TRIES_PER_DAY):
        with pytest.raises(home_signup.HomeSignupError, match="that address"):
            home_signup.invite_co_owner(user, casey.pk, email="taken@example.com")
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
