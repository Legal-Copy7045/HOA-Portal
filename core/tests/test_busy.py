"""The warning before a restart while someone is using the portal (D-BUSY, core.busy)."""

from __future__ import annotations

import datetime

import pytest
from django.conf import settings
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import busy, host_tasks
from core.models import HostTask, PortalPresence, UpdateStatus

pytestmark = pytest.mark.django_db

PHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Mobile/15E148"


@pytest.fixture(autouse=True)
def recording(settings):
    settings.PRESENCE_RECORDING = True


@pytest.fixture
def admin():
    return make_member(roles=[Role.SYSADMIN])


@pytest.fixture
def owner():
    return make_member(lots=[LotFactory()])


def _uses(user, *, agent="Mozilla/5.0 (Windows NT 10.0)", ago=0, page="home") -> Client:
    """``user`` opens a page in a browser of their own, ``ago`` minutes ago."""
    client = Client(headers={"user-agent": agent})
    client.force_login(user)
    assert client.get(reverse(page), follow=True).status_code == 200
    if ago:
        PortalPresence.objects.filter(user=user).update(
            seen_at=timezone.now() - datetime.timedelta(minutes=ago)
        )
    return client


def _page(client, name) -> str:
    return client.get(reverse(name)).content.decode()


def _update_waiting():
    UpdateStatus.objects.update_or_create(
        pk=1,
        defaults={
            "agent_seen_at": timezone.now(),
            "behind": 1,
            "latest_version": "99.0.0",
            "state": "idle",
        },
    )


def _post(client, what, **extra):
    """Press the button of one of the three pages that interrupt people."""
    if what == "server":
        return client.post(
            reverse("server_reboot"), {"when": "now", "confirm": "RESTART", **extra}, follow=True
        )
    if what == "portal":
        data = {"confirm": host_tasks.RESTART_CONFIRM_VALUE, **extra}
        return client.post(reverse("system_restart"), data, follow=True)
    data = {
        "action": "install_update",
        "confirm_notes": "yes",
        "latest_version": "99.0.0",
        **extra,
    }
    return client.post(reverse("system_update_review"), data, follow=True)


def _started(what) -> bool:
    if what == "update":
        return UpdateStatus.objects.get(pk=1).state == "requested"
    return HostTask.objects.filter(
        kind={"server": "reboot_server", "portal": "restart_app"}[what]
    ).exists()


PAGES = {
    "server": "server_reboot",
    "portal": "system_restart",
    "update": "system_update_review",
}


@pytest.mark.parametrize("what", list(PAGES))
def test_it_warns_then_goes_ahead_once_ticked(client, admin, owner, what):
    _update_waiting()
    _uses(owner)
    client.force_login(admin)
    page = _page(client, PAGES[what])
    assert "1 person is using the portal now: 1 owner." in page and 'value="1-0"' in page
    refused = _post(client, what).content.decode()
    assert not _started(what)
    assert "1 person is using the portal now: 1 owner. Check the box to go ahead anyway" in refused
    _post(client, what, busy_ok="1-0")
    assert _started(what)


@pytest.mark.parametrize("what", list(PAGES))
def test_nobody_else_active_asks_nothing_more(client, admin, owner, what):
    _update_waiting()
    _uses(owner, ago=11)
    client.force_login(admin)
    page = _page(client, PAGES[what])
    assert "Only you, in this browser" in page and "busy_ok" not in page
    _post(client, what)
    assert _started(what)


def test_waiting_until_tonight_is_never_held_up(client, admin, owner):
    _update_waiting()
    _uses(owner)
    client.force_login(admin)
    client.post(reverse("server_reboot"), {"when": "tonight", "confirm": "RESTART"})
    assert HostTask.objects.get(kind="reboot_server").state == "scheduled"
    client.post(
        reverse("system_update_review"),
        {"action": "schedule_update", "confirm_notes": "yes", "latest_version": "99.0.0"},
    )
    assert UpdateStatus.objects.get(pk=1).state == "scheduled"


def test_more_people_than_the_page_showed_asks_again(client, admin, owner):
    _uses(owner)
    client.force_login(admin)
    _uses(make_member(board=True))
    again = _post(client, "portal", busy_ok="1-0").content.decode()
    assert not _started("portal")
    assert "more is going on" in again
    assert "2 people are using the portal now: 1 board member and 1 owner." in again


@pytest.mark.parametrize("value", ["yes", "-", "1", "x-0", "1-2", "99999999-0", "²-0"])
def test_a_made_up_tick_is_no_tick(client, admin, owner, value):
    _uses(owner)
    client.force_login(admin)
    _post(client, "portal", busy_ok=value)
    assert not _started("portal")


def test_each_type_of_member_is_named_and_each_person_counted_once(client, admin, owner):
    _uses(owner)
    _uses(owner, agent=PHONE)
    _uses(make_member(lots=[LotFactory()]))
    _uses(make_member(board=True, lots=[LotFactory()]))
    _uses(make_member(roles=[Role.MANAGER]))
    client.force_login(admin)
    page = _page(client, "system_restart")
    assert "4 people are using the portal now: 1 board member, 1 manager and 2 owners." in page


def test_no_name_or_email_is_shown(client, admin, owner):
    _uses(owner)
    client.force_login(admin)
    page = _page(client, "system_restart")
    assert owner.email not in page and owner.person.display_name not in page


def test_you_are_told_apart_and_never_warned_about(client, admin):
    client.force_login(admin)
    client.get(reverse("system_restart"))
    _uses(admin, agent=PHONE)
    page = _page(client, "system_restart")
    assert "You also used the portal in another browser (phone)" in page and "busy_ok" not in page
    assert "Only you: nobody else" in page and "Only you, in this" not in page
    _post(client, "portal")
    assert _started("portal")


def test_a_live_meeting_warns_by_itself(client, admin, monkeypatch):
    monkeypatch.setattr("governance.live_meeting.running_now", lambda now=None: True)
    client.force_login(admin)
    assert "A live meeting is in progress." in _page(client, "system_restart")
    _post(client, "portal", busy_ok="5-0")
    assert not _started("portal")
    _post(client, "portal", busy_ok="0-1")
    assert _started("portal")


def test_a_meeting_counts_until_it_ends_or_is_left_open_all_day(admin):
    from governance.live_meeting import running_now
    from governance.models import Meeting, MeetingStatus
    from governance.models_live import LiveMeeting

    now = timezone.now()
    assert not running_now()
    meeting = Meeting.objects.create(title="Board meeting", starts_at=now, created_by=admin)
    live = LiveMeeting.objects.create(
        meeting=meeting, started_by=admin, chair=admin, started_at=now
    )
    assert running_now()
    assert not running_now(now + datetime.timedelta(hours=13))
    Meeting.objects.filter(pk=meeting.pk).update(status=MeetingStatus.CANCELLED)
    assert not running_now()
    Meeting.objects.filter(pk=meeting.pk).update(status=MeetingStatus.SCHEDULED)
    LiveMeeting.objects.filter(pk=live.pk).update(ended_at=now)
    assert not running_now()


def test_a_tab_that_refreshes_itself_does_not_count(owner):
    client = Client()
    client.force_login(owner)
    for header in ("XMLHttpRequest", "fetch"):
        client.get(reverse("home"), headers={"x-requested-with": header})
    client.get(reverse("home"), headers={"sec-purpose": "prefetch"})
    client.get(reverse("branding_logo"))
    assert not PortalPresence.objects.exists()
    client.get(reverse("home"))
    assert PortalPresence.objects.get().role == "owner"


def test_one_row_that_moves_forward_and_holds_no_session(owner):
    client = _uses(owner, ago=9)
    before = PortalPresence.objects.get()
    assert client.session.session_key not in before.key
    client.get(reverse("home"))
    assert PortalPresence.objects.get().seen_at > before.seen_at


def test_a_new_session_key_is_still_the_same_browser(owner):
    """A changed password gives the session a new key."""
    client = _uses(owner)
    session = client.session
    old = session.session_key
    session.cycle_key()
    client.cookies[settings.SESSION_COOKIE_NAME] = session.session_key
    assert session.session_key != old
    client.get(reverse("home"))
    assert PortalPresence.objects.count() == 1


def test_signing_out_removes_it_and_old_rows_are_pruned(owner):
    client = _uses(owner)
    client.logout()  # the test client's own: sends no request
    client = _uses(owner)
    PortalPresence.objects.exclude(key=busy._key(client.session)).delete()
    client.post(reverse("account_logout"))
    assert not PortalPresence.objects.exists()
    _uses(owner, ago=29)
    assert busy.prune() == 0
    PortalPresence.objects.update(seen_at=timezone.now() - datetime.timedelta(minutes=31))
    assert busy.prune() == 1


def test_a_slow_page_that_ends_after_signing_out_brings_nothing_back(owner):
    client = _uses(owner)
    row = PortalPresence.objects.values("key", "user_id", "role", "device", "seen_at").get()
    session = client.session
    client.post(reverse("account_logout"))
    busy._write(row, session)
    assert not PortalPresence.objects.exists()


def test_a_signed_out_visitor_is_not_noted(client):
    client.get(reverse("account_login"))
    assert not PortalPresence.objects.exists()


def test_a_fault_never_breaks_the_page(owner, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("no")

    monkeypatch.setattr(PortalPresence.objects, "bulk_create", broken)
    _uses(owner)
    assert not PortalPresence.objects.exists()
