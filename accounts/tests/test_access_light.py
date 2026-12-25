"""The lighter access review (D-ACCESS-LIGHT): only the logins that look wrong in between
yearly full reviews."""

from __future__ import annotations

import datetime
import re

import pytest
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from accounts import access_review
from accounts.models import AccessFlagKept, AccessReview, User
from audit.models import AuditEvent
from community import services
from community.models import BoardSeat, Office, OfficeHolding, Role, RoleAssignment
from community.tests.factories import LotFactory, days_ago, make_member
from core import my_items
from core.append_only import AppendOnlyError
from core.policy import SYSTEM
from core.scoping import system_access
from operations import standing
from operations.standing import StandingError

pytestmark = pytest.mark.django_db

URL = "access_review"


def member(**kw) -> User:
    user = make_member(**kw)
    User.objects.filter(pk=user.pk).update(last_login=timezone.now())
    user.refresh_from_db()
    return user


@pytest.fixture
def board():
    cache.delete(access_review.OPEN_CACHE)
    return [member(board=True), member(board=True)]


def reviewed(by, days=0):
    return AccessReview.objects.create(
        reviewed_by=by,
        reviewed_at=timezone.now() - datetime.timedelta(days=days),
        **access_review.summary(access_review.rows()),
    )


@pytest.fixture
def light(board):
    reviewed(board[1])  # each has read the other's access
    reviewed(board[0])
    row = standing.propose("access_review", limits={"full_days": 365}, actor=board[0])
    standing.approve(row.pk, actor=board[1])
    return row


def wrong() -> dict:
    found = access_review.looks_wrong(access_review.rows(), access_review.light())
    return {r.user.pk: [p["flag"] for p in r.wrong] for r in found}


def titles(user) -> list[str]:
    return [i.title for i in my_items.items_for(user)]


def test_it_needs_a_recent_full_review_and_a_second_board_member(board):
    with pytest.raises(StandingError, match="full access review first"):
        standing.propose("access_review", limits={"full_days": 365}, actor=board[0])
    reviewed(board[0])
    for days in (30, 400):
        with pytest.raises(StandingError):
            standing.propose("access_review", limits={"full_days": days}, actor=board[0])
    row = standing.propose("access_review", limits={"full_days": 365}, actor=board[0])
    assert access_review.light() is None
    standing.approve(row.pk, actor=board[1])
    assert access_review.light() == 365


def test_the_full_review_is_due_once_a_year_and_after_90_days_again_when_off(light, board):
    later = timezone.now() + datetime.timedelta(days=100)
    assert access_review.is_due(later) and not access_review.is_due(later, days=365)
    assert access_review.is_due(timezone.now() + datetime.timedelta(days=366), days=365)
    assert not any("access review" in t for t in titles(board[0]))


@pytest.mark.parametrize("on", [True, False])
def test_the_reminder_follows_the_switch(board, on):
    reviewed(board[0], days=80)
    if on:
        row = standing.propose("access_review", limits={"full_days": 365}, actor=board[0])
        standing.approve(row.pk, actor=board[1])
    from unittest import mock

    real = timezone.now()
    with mock.patch(
        "accounts.access_review.timezone.now",
        return_value=real + datetime.timedelta(days=20),
    ):
        states = standing.states()
        found = [i.title for i in access_review.my_items(board[0], states)]
    assert ("Quarterly access review" in found) is not on


def test_what_looks_wrong(light, board):
    ok = member(lots=[LotFactory()])
    seller = member(lots=[LotFactory()])
    with system_access("test"):
        from community.models import Ownership

        services.end_ownership(
            Ownership.objects.get(person=seller.person), end_date=days_ago(1), actor=SYSTEM
        )
    newly = member(roles=[Role.MANAGER])
    unsafe = member(roles=[Role.AUDITOR], mfa=False)
    left = member(lots=[LotFactory()])
    with system_access("test"):
        OfficeHolding.objects.create(
            person=left.person, office=Office.SECRETARY, start_date=days_ago(9)
        )
    found = wrong()
    assert ok.pk not in found and board[0].pk not in found
    assert found[seller.pk] == ["former_owner"]
    assert found[newly.pk] == ["new_access"]
    phone = member(roles=[Role.AUDITOR])
    from allauth.mfa.models import Authenticator

    Authenticator.objects.filter(user=phone).delete()
    assert "no_second_step" in wrong()[phone.pk]
    assert set(found[unsafe.pk]) == {"no_second_step", "new_access"}
    assert set(found[left.pk]) == {"office_no_seat", "new_access"}
    assert "5 logins look wrong" in titles(board[0])


def test_a_login_switched_off_is_done_with(light):
    user = member(roles=[Role.MANAGER])
    assert user.pk in wrong()
    User.objects.filter(pk=user.pk).update(is_active=False)
    assert user.pk not in wrong()


def test_keeping_one_with_a_reason(light, board, client):
    user = member(roles=[Role.MANAGER])
    client.force_login(board[0])
    html = client.get(reverse(URL)).content.decode()
    assert "New board or staff access" in html and "Keep the access" in html
    post = {"user": user.pk, "flag": "new_access", "reason": "The new manager since Monday"}
    client.post(reverse("access_review_keep"), {**post, "reason": " "})
    assert not AccessFlagKept.objects.exists()
    client.post(reverse("access_review_keep"), post)
    kept = AccessFlagKept.objects.get()
    assert (kept.user, kept.kept_by, kept.flag) == (user, board[0], "new_access")
    assert user.pk not in wrong() and not any("look" in t for t in titles(board[1]))
    event = AuditEvent.objects.get(action="access_review.kept")
    assert "Monday" not in str(event.metadata)
    assert "The new manager since Monday" in client.get(reverse(URL)).content.decode()
    client.post(reverse("access_review_keep"), post)  # dealt with already
    assert AccessFlagKept.objects.count() == 1
    with pytest.raises(AppendOnlyError):
        kept.delete()


def test_what_was_kept_counts_for_that_access_only(light, board):
    user = member(roles=[Role.MANAGER])
    access_review.keep(user.pk, "new_access", reason="The new manager", actor=board[0])
    assert user.pk not in wrong()
    with system_access("test"):
        RoleAssignment.objects.create(person=user.person, role=Role.AUDITOR, start_date=days_ago(0))
    assert wrong()[user.pk] == ["new_access"]


def test_the_same_role_given_again_is_looked_at_again(light, board):
    user = member(roles=[Role.MANAGER])
    access_review.keep(user.pk, "new_access", reason="The new manager", actor=board[0])
    with system_access("test"):
        RoleAssignment.objects.filter(person=user.person).update(end_date=days_ago(0))
        assert user.pk not in wrong() or "new_access" not in wrong()[user.pk]
        RoleAssignment.objects.create(person=user.person, role=Role.MANAGER, start_date=days_ago(0))
    assert "new_access" in wrong()[user.pk]


def test_nobody_keeps_their_own_login(light, board, client):
    new = member(board=True)
    assert wrong()[new.pk] == ["new_access"]
    assert not any("login" in t and "wrong" in t for t in titles(new))
    assert "1 login looks wrong" in titles(board[0])
    client.force_login(new)
    assert "Another board member looks" in client.get(reverse(URL)).content.decode()
    client.post(
        reverse("access_review_keep"),
        {"user": new.pk, "flag": "new_access", "reason": "I am new here"},
    )
    assert not AccessFlagKept.objects.exists()
    assert AuditEvent.objects.filter(actor=new, outcome="denied").exists()


def test_the_page_shows_what_looks_wrong_and_the_full_list_records_the_review(light, board, client):
    fine, odd = member(lots=[LotFactory()]), member(roles=[Role.MANAGER])
    client.force_login(board[0])
    html = client.get(reverse(URL)).content.decode()
    assert odd.email in html and fine.email not in html
    assert "access-review-confirm" not in html
    client.post(reverse("access_review_record"))
    assert AccessReview.objects.count() == 2  # never from the short list
    html = client.get(reverse(URL) + "?all=1").content.decode()
    assert fine.email in html and "access-review-confirm" in html
    opened = re.search(r'name="opened" value="([^"]+)"', html)[1]
    late = member(roles=[Role.AUDITOR])
    for value in (opened, "", "yesterday", "2026-12-01"):
        client.post(reverse("access_review_record"), {"all": "1", "opened": value})
    assert AccessReview.objects.count() == 2  # the page never showed the last one
    html = client.get(reverse(URL) + "?all=1").content.decode()
    assert late.email in html
    opened = re.search(r'name="opened" value="([^"]+)"', html)[1]
    client.post(reverse("access_review_record"), {"all": "1", "opened": opened})
    assert AccessReview.objects.count() == 3
    assert not wrong()  # a full review has read the new access too
    assert "No login looks wrong now." in client.get(reverse(URL)).content.decode()


def test_off_the_page_is_the_full_list_as_before(board, client):
    fine = member(lots=[LotFactory()])
    client.force_login(board[0])
    html = client.get(reverse(URL)).content.decode()
    assert fine.email in html and "Keep the access" not in html
    client.post(
        reverse("access_review_keep"), {"user": fine.pk, "flag": "no_access", "reason": "Because"}
    )
    assert not AccessFlagKept.objects.exists()
    client.post(reverse("access_review_record"))
    assert AccessReview.objects.count() == 1


@pytest.mark.parametrize("role", ["owner", "manager", "auditor", "sysadmin"])
def test_only_the_board_keeps_one(light, client, role):
    who = member(lots=[LotFactory()]) if role == "owner" else member(roles=[Role(role)])
    client.force_login(who)
    post = {"user": who.pk, "flag": "new_access", "reason": "Let me stay"}
    assert client.post(reverse("access_review_keep"), post).status_code == 403
    with pytest.raises(PermissionDenied):
        access_review.keep(who.pk, "new_access", reason="Let me stay", actor=who)
    assert not any("look wrong" in t or "looks wrong" in t for t in titles(who))
    assert not AccessFlagKept.objects.exists()


@pytest.mark.parametrize("raw", ["", "x", "²", "9" * 30, "-1"])
def test_made_up_values_are_refused(light, board, client, raw):
    client.force_login(board[0])
    response = client.post(
        reverse("access_review_keep"), {"user": raw, "flag": "<b>", "reason": "Because"}
    )
    assert response.status_code == 302 and not AccessFlagKept.objects.exists()


def test_it_never_reads_as_not_working_once_a_quarter_has_passed(light, board, client):
    from unittest import mock

    client.force_login(board[0])
    with mock.patch.object(access_review, "is_due", return_value=True):
        assert access_review.not_ready() == ""
        assert "On, not working" not in client.get(reverse("automations")).content.decode()
        standing.stop(light.pk, actor=board[0])
        assert "full access review first" in access_review.not_ready()


def test_turning_it_off_and_the_automations_page(light, board, client):
    member(board=True)
    assert BoardSeat.objects.unscoped("test").count() == 3
    client.force_login(board[0])
    html = client.get(reverse("automations")).content.decode()
    assert "Lighter access review" in html and "Full access review recorded" in html
    standing.stop(light.pk, actor=board[0])
    assert access_review.light() is None
    assert not any("wrong" in t for t in titles(board[0]))


def test_access_entered_ahead_or_before_the_login_counts_from_when_it_works(light, board):
    ahead = member(lots=[LotFactory()])
    old = member(roles=[Role.MANAGER])
    with system_access("test"):
        RoleAssignment.objects.create(
            person=ahead.person, role=Role.AUDITOR, start_date=timezone.localdate()
        )
        RoleAssignment.objects.update(created_at=timezone.now() - datetime.timedelta(days=40))
    User.objects.filter(pk__in=[ahead.pk, old.pk]).update(
        date_joined=timezone.now() - datetime.timedelta(days=50)
    )
    found = access_review.rows()
    since = {r.user.pk: r.given_at for r in found}
    assert timezone.localtime(since[ahead.pk]).time() == datetime.time()
    assert timezone.localdate(since[ahead.pk]) == timezone.localdate()
    User.objects.filter(pk=old.pk).update(date_joined=timezone.now())
    assert "new_access" in wrong()[old.pk]


def test_ones_own_full_review_never_clears_ones_own_new_access(light, board):
    new = member(board=True)
    reviewed(new)
    assert wrong()[new.pk] == ["new_access"]
    reviewed(board[0])
    assert new.pk not in wrong()


def test_a_board_member_left_out_of_automations_is_still_reminded(light, board, monkeypatch):
    member(roles=[Role.MANAGER])
    monkeypatch.setattr(standing, "sees", lambda user: False)
    assert "1 login looks wrong" in titles(board[0])


def test_it_is_checked_again_when_it_is_approved_and_never_bars_a_shorter_time(light, board):
    from unittest import mock

    with mock.patch.object(access_review, "not_ready", return_value="Record a full review"):
        shorter = standing.propose("access_review", limits={"full_days": 100}, actor=board[0])
        assert standing.in_force("access_review").approval == shorter
        standing.stop(shorter.pk, actor=board[0])
    row = standing.propose("access_review", limits={"full_days": 365}, actor=board[0])
    with (
        mock.patch.object(access_review, "not_ready", return_value="Record a full review"),
        pytest.raises(StandingError, match="Record a full review"),
    ):
        standing.approve(row.pk, actor=board[1])
    with pytest.raises(StandingError, match="of 90 or more"):
        standing.propose("access_review", limits={"full_days": 60}, actor=board[0])


def test_the_people_page_says_when_the_next_one_is_due(light, board, client):
    client.force_login(board[0])
    assert "within 365 days" in client.get(reverse("people")).content.decode()
