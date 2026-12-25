"""Persona walks for D-AUTO-RELEASE and D-ACCESS-LIGHT (owner 2026-12-24).

The board turns each on with a second member. A release that ran well on the test site is
put down for tonight, and the president or the sysadmin holds updates. With the lighter
access review the president sees only the logins that look wrong and keeps one with a
reason. The manager, the auditor and owners are refused, and a visitor is sent to sign in.
All data is fictional."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from community.tests.factories import make_member

pytestmark = pytest.mark.django_db

NIGHT, LIGHT = "system.overnight_installs", "board.access_review_light"
OUTSIDE = ("manager", "auditor", "sole_owner", "phone_only")


def turn_on(as_, kind, **limits):
    from operations.models import StandingApproval

    url = reverse("automations")
    as_("president").post(url, {"action": "propose", "kind": kind, **limits})
    row = StandingApproval.objects.get(kind=kind)
    as_("treasurer").post(url, {"action": "approve", "approval": row.pk})
    return row


@pytest.mark.scenario(NIGHT)
@pytest.mark.parametrize("who", ["president", "sysadmin"])
def test_a_release_is_planned_for_the_night_and_held(
    world, as_, effects, settings, monkeypatch, who
):
    from core import overnight, testcopy
    from core.models import UpdateStatus

    settings.DEPLOYMENT_STAGE = "production"
    settings.APP_RELEASE = "1.1.0"
    monkeypatch.setattr(testcopy, "connected", lambda: True)
    monkeypatch.setattr(testcopy, "clean_refusal", lambda *a, **kw: ("", ""))
    now = timezone.localtime().replace(hour=20, minute=0)
    UpdateStatus.objects.update_or_create(
        pk=1,
        defaults={
            "agent_seen_at": now,
            "checked_at": now,
            "check_error": "",
            "branch": "main",
            "latest_commit": "bbbbbbb",
            "latest_version": "1.2.0",
            "behind": 1,
            "state": "idle",
            "release_notes": [{"version": "1.2.0", "date": "2026-12-20", "notes": "- Words"}],
        },
    )
    assert overnight.plan(now) == ""  # off until the board turned it on
    turn_on(as_, overnight.KIND, test_days="3")
    assert overnight.plan(now) == "planned"
    as_(who).post(reverse("update_hold"), {"on": "yes", "reason": "Annual meeting"})
    row = UpdateStatus.objects.get(pk=1)
    assert row.hold_by == world.user(who) and row.state == "idle"
    assert overnight.plan(now) == ""
    as_(who).post(reverse("update_hold"), {"on": "no"})
    assert overnight.plan(now) == "planned"


@pytest.mark.scenario(NIGHT)
@pytest.mark.parametrize("who", OUTSIDE)
def test_nobody_else_holds_the_nights_updates(world, as_, effects, who):
    effects.mark()
    assert as_(who).post(reverse("update_hold"), {"on": "yes"}).status_code == 403, who
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario(NIGHT, persona="anonymous")
def test_a_visitor_asking_for_the_nights_hold_signs_in_first(world, as_, effects):
    effects.mark()
    response = as_("anonymous").post(reverse("update_hold"), {"on": "yes"})
    assert response.status_code == 302 and "login" in response["Location"]
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario(LIGHT, persona="president")
def test_the_board_keeps_a_login_that_looks_wrong(world, as_, effects):
    from accounts.models import AccessFlagKept, User
    from community.models import Role

    page = reverse("access_review")
    as_("president").post(reverse("access_review_record"))
    turn_on(as_, "access_review", full_days="365")
    new = make_member(roles=[Role.MANAGER], email="new.manager@example.org")
    User.objects.filter(pk=new.pk).update(last_login=timezone.now() - datetime.timedelta(hours=1))
    html = as_("president").get(page).content.decode()
    assert new.email in html and world.user("sole_owner").email not in html
    keep = {"user": new.pk, "flag": "new_access", "reason": "Started this month"}
    as_("president").post(reverse("access_review_keep"), keep)
    assert AccessFlagKept.objects.get().kept_by == world.user("president")
    assert world.user("sole_owner").email in as_("president").get(page + "?all=1").content.decode()


@pytest.mark.scenario(LIGHT)
@pytest.mark.parametrize("who", ("sysadmin", *OUTSIDE))
def test_nobody_else_keeps_a_login(world, as_, effects, who):
    effects.mark()
    keep = {"user": world.user(who).pk, "flag": "new_access", "reason": "Let me stay"}
    assert as_(who).post(reverse("access_review_keep"), keep).status_code == 403, who
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario(LIGHT, persona="anonymous")
def test_a_visitor_keeping_a_login_signs_in_first(world, as_, effects):
    effects.mark()
    response = as_("anonymous").post(reverse("access_review_keep"), {"user": 1})
    assert response.status_code == 302 and "login" in response["Location"]
    assert effects.nothing_changed(), effects.changes()
