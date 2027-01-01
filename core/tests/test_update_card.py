"""0.72.1: the Portal update card on Server tasks (owner report 2026-12-04:
"This box could do with some work"). It said "Up to date (3d3724ec)" with a
bare commit while a newer release existed. Now it shows what runs (the
release, the build small), the newest release, how fresh the check is, the
last update and one OK / Update available / Needs attention pill; a check
older than a day, or an agent that is not answering, is never "Up to date".
Check now goes back to the page it was pressed on (D-SYSADMIN); the release
notes review goes back to Updates and restarts (next=updates)."""

from __future__ import annotations

import datetime

import pytest
from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.models import UpdateStatus
from core.server_task_views import _update_summary
from core.tests.ops_pages import ops_page

pytestmark = pytest.mark.django_db

NEWER = "99.0.0"


def _status(**kw):
    now = timezone.now()
    values = {
        "behind": 0,
        "latest_version": settings.APP_RELEASE,
        "agent_seen_at": now,
        "checked_at": now - datetime.timedelta(minutes=3),
        "state": "idle",
        **kw,
    }
    return UpdateStatus.objects.update_or_create(pk=1, defaults=values)[0]


@pytest.fixture
def admin(client):
    user = make_member(roles=[Role.SYSADMIN])
    client.force_login(user)
    return user


def s_nightly():
    return _update_summary()["nightly"]


def _card(client):
    r = ops_page(client, "server_tasks")
    assert r.status_code == 200
    html = r.content.decode()
    start = html.index('id="portal-update"')
    return html[start : html.index("</section>", start)]


def _facts(card):
    import re

    return {
        k: re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", v)).strip()
        for k, v in re.findall(
            r'data-testid="update-(\w+)"[^>]*>(.*?)</(?:li|span)>\s*(?=<)', card, re.S
        )
    }


def test_no_status_row_yet(client, admin):
    card = _card(client)
    assert "Update checks start once the server's agent is installed" in card
    assert "update-pill" not in card and "Check now" not in card


def test_up_to_date_shows_the_release_and_the_build_small(client, admin):
    _status()
    card = _card(client)
    assert f"Version {settings.APP_RELEASE}" in card
    assert f"(build {settings.APP_VERSION})" in card
    s = _update_summary()
    assert (s["pill"], s["tone"], s["newest"], s["checked"]) == (
        "OK",
        "success",
        "Same as running",
        "3 minutes ago",
    )
    assert s["detail"] == "Up to date." and not s["out_of_date"]
    assert 'data-testid="update-pill"' in card and "Install now" not in card


def test_a_check_older_than_a_day_is_out_of_date_not_up_to_date(client, admin):
    _status(checked_at=timezone.now() - datetime.timedelta(days=3))
    s = _update_summary()
    assert (s["pill"], s["tone"], s["out_of_date"]) == ("Needs attention", "warning", True)
    assert "Up to date" not in s["detail"] and "out of date" in s["detail"]
    assert s["checked"] == "3 days ago"
    card = _card(client)
    assert "3 days ago, out of date" in " ".join(card.split())


def test_a_check_just_under_a_day_old_is_still_fine(client, admin):
    _status(checked_at=timezone.now() - datetime.timedelta(hours=23))
    assert _update_summary()["pill"] == "OK"


def test_never_checked_is_out_of_date(client, admin):
    _status(checked_at=None)
    s = _update_summary()
    assert (s["checked"], s["newest"], s["pill"]) == ("Never", "Not known yet", "Needs attention")


def test_an_agent_that_is_not_answering_is_never_up_to_date(client, admin):
    _status(agent_seen_at=timezone.now() - datetime.timedelta(minutes=30))
    s = _update_summary()
    assert (s["pill"], s["tone"], s["agent_ok"]) == ("Needs attention", "warning", False)
    assert "not answering" in s["detail"] and "Up to date" not in s["detail"]
    assert "Needs attention" in _card(client)


def test_behind_shows_the_newest_release_and_offers_review(client, admin):
    _status(behind=3, latest_version=NEWER)
    s = _update_summary()
    assert (s["pill"], s["tone"], s["newest"]) == (
        "Update available",
        "warning",
        f"Version {NEWER}",
    )
    card = _card(client)
    assert "Version 99.0.0 is available." in card
    assert 'data-testid="update-install-now"' in card
    assert f"Install tonight at {s_nightly()}" in card
    assert "Cancel tonight" not in card
    assert f'href="{reverse("system_update_review")}?next=updates"' in card  # D-SYSADMIN


def test_behind_on_the_same_release_says_so(client, admin):
    _status(behind=2)
    assert _update_summary()["newest"] == "Same release, 2 newer changes"


def test_failed_update_shows_its_message(client, admin):
    _status(
        state="failed", message="The new version did not start", state_changed_at=timezone.now()
    )
    s = _update_summary()
    assert (s["pill"], s["tone"]) == ("Needs attention", "danger")
    assert s["last"].startswith("Failed") and s["last"].endswith("did not start.")
    assert "The new version did not start" in _card(client)


def test_failed_without_a_recorded_result_is_a_warning(client, admin):
    _status(state="failed", message="The agent did not record its result.")
    s = _update_summary()
    assert s["tone"] == "warning" and s["last"] == "The agent did not record its result."


def test_succeeded_shows_when(client, admin):
    _status(state="succeeded", state_changed_at=timezone.now())
    assert _update_summary()["last"].startswith("Succeeded, ")


def test_scheduled_shows_when_and_no_install_button(client, admin):
    at = timezone.now() + datetime.timedelta(hours=5)
    _status(behind=1, latest_version=NEWER, state="scheduled", scheduled_for=at)
    s = _update_summary()
    assert s["last"].startswith("Scheduled for ") and s["pill"] == "Update available"
    assert s["detail"] == "Version 99.0.0 is available."
    card = _card(client)
    assert "update-cancel-tonight" in card and "Install tonight" not in card
    # D-SYSADMIN: the card's forms post back to the page they are on.
    assert 'name="next"' not in card


def test_requested_and_running(client, admin):
    _status(behind=1, latest_version=NEWER, state="requested", state_changed_at=timezone.now())
    assert _update_summary()["last"] == "Requested; starting within a minute"
    card = _card(client)
    assert "Install now" not in card
    _status(state="running", state_changed_at=timezone.now())
    assert _update_summary()["last"].startswith("Running now")
    assert "Install now" not in _card(client)


def test_a_sysadmin_sees_the_buttons_with_next_server_tasks(client, admin):
    _status(behind=1, latest_version=NEWER)
    card = _card(client)
    assert 'name="action" value="check_updates"' in card
    # D-SYSADMIN: the card's forms post back to the page they are on.
    assert 'name="next"' not in card


def test_the_board_sees_the_facts_and_no_buttons(client):
    board = make_member(board=True, lots=[LotFactory()])
    client.force_login(board)
    _status(behind=1, latest_version=NEWER)
    card = _card(client)
    assert f"Version {NEWER}" in card and "Update available" in card
    for absent in ("Check now", "Install now", "check_updates", "<form", "System status"):
        assert absent not in card


def test_the_card_names_no_script_or_command(client, admin):
    _status(behind=1, latest_version=NEWER)
    card = _card(client).lower()
    for word in (".sh", "sudo", "docker", "manage.py", "systemctl"):
        assert word not in card


def test_check_now_returns_to_server_tasks_and_asks_for_a_check(client, admin):
    _status()
    r = client.post(reverse("system_status"), {"action": "check_updates", "next": "server_tasks"})
    assert r.status_code == 302 and r["Location"] == reverse("server_tasks")
    assert UpdateStatus.objects.get(pk=1).check_requested_at is not None


@pytest.mark.parametrize(
    "bad", ["", "system_status", "https://evil.example/", "//evil.example", "/admin/"]
)
def test_check_now_accepts_only_the_one_next_value(client, admin, bad):
    _status()
    r = client.post(reverse("system_status"), {"action": "check_updates", "next": bad})
    assert r.status_code == 302 and r["Location"] == reverse("system_status")


def test_an_owner_cannot_ask_for_a_check(client):
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    _status()
    r = client.post(reverse("system_status"), {"action": "check_updates", "next": "server_tasks"})
    assert r.status_code in (403, 404)
    assert UpdateStatus.objects.get(pk=1).check_requested_at is None


def test_the_board_gets_no_install_choices(client):
    client.force_login(make_member(board=True, lots=[LotFactory()]))
    _status(behind=1, latest_version=NEWER, state="scheduled", scheduled_for=timezone.now())
    card = _card(client)
    assert "update-install" not in card and "update-cancel" not in card


def _review(client, **post):
    return client.post(reverse("system_update_review"), post)


def test_the_review_page_from_the_card_returns_to_server_tasks(client, admin):
    _status(behind=1, latest_version=NEWER, release_notes=[], releases_url="")
    r = client.get(reverse("system_update_review") + "?next=updates")
    html = r.content.decode()
    assert r.status_code == 200 and 'name="next" value="updates"' in html
    assert f'href="{reverse("sysadmin_area", args=["updates"])}"' in html
    # Without it, the page is System status's.
    r = client.get(reverse("system_update_review"))
    assert 'name="next"' not in r.content.decode()


@pytest.mark.parametrize(
    "action,state",
    [("install_update", "requested"), ("schedule_update", "scheduled")],
)
def test_install_and_schedule_return_to_server_tasks(client, admin, action, state):
    _status(behind=1, latest_version=NEWER, release_notes=[], releases_url="")
    r = _review(
        client,
        action=action,
        confirm_notes="yes",
        latest_version=NEWER,
        next="server_tasks",
    )
    assert r.status_code == 302 and r["Location"] == reverse("server_tasks")
    assert UpdateStatus.objects.get(pk=1).state == state


def test_install_from_the_updates_area_returns_there(client, admin):
    """D-SYSADMIN: the review opened from the Updates area goes back to it."""
    _status(behind=1, latest_version=NEWER, release_notes=[], releases_url="")
    r = _review(
        client, action="install_update", confirm_notes="yes", latest_version=NEWER, next="updates"
    )
    assert r.status_code == 302
    assert r["Location"] == reverse("sysadmin_area", args=["updates"])


def test_install_without_next_still_returns_to_system_status(client, admin):
    _status(behind=1, latest_version=NEWER, release_notes=[], releases_url="")
    r = _review(client, action="install_update", confirm_notes="yes", latest_version=NEWER)
    assert r.status_code == 302 and r["Location"] == reverse("system_status")


@pytest.mark.parametrize("bad", ["system_status", "https://evil.example/", "//evil.example"])
def test_install_accepts_only_the_one_next_value(client, admin, bad):
    _status(behind=1, latest_version=NEWER, release_notes=[], releases_url="")
    r = _review(
        client, action="install_update", confirm_notes="yes", latest_version=NEWER, next=bad
    )
    assert r.status_code == 302 and r["Location"] == reverse("system_status")


def test_install_still_needs_the_notes_box_when_asked_from_the_card(client, admin):
    _status(behind=1, latest_version=NEWER, release_notes=[], releases_url="")
    r = _review(client, action="install_update", latest_version=NEWER, next="server_tasks")
    assert r.status_code == 400
    assert UpdateStatus.objects.get(pk=1).state == "idle"
    assert 'name="next" value="updates"' in r.content.decode()


def test_cancel_tonights_update_returns_to_server_tasks(client, admin):
    _status(behind=1, latest_version=NEWER, state="scheduled", scheduled_for=timezone.now())
    r = client.post(reverse("system_status"), {"action": "cancel_schedule", "next": "server_tasks"})
    assert r.status_code == 302 and r["Location"] == reverse("server_tasks")
    assert UpdateStatus.objects.get(pk=1).state == "idle"


def test_a_failed_check_says_why_and_is_out_of_date(client, admin):
    """0.91.2: the agent records why its last check failed; the card says so
    instead of showing a frozen "Last checked" as fine."""
    _status(check_error="Could not fetch main from GitHub, so the newest release may be old.")
    s = _update_summary()
    assert (s["pill"], s["tone"], s["out_of_date"]) == ("Needs attention", "warning", True)
    assert s["detail"].startswith("The last check did not work: Could not fetch main")
    assert "Could not fetch main from GitHub" in _card(client)


def test_a_failed_check_shows_beside_a_failed_update(client, admin):
    _status(
        state="failed", message="Not installed.", check_error="Could not fetch main from GitHub."
    )
    card = _card(client)
    assert "The last update did not finish." in card
    assert 'data-testid="update-check-error"' in card and "Could not fetch main" in card


def test_a_working_check_shows_no_error(client, admin):
    _status(check_error="")
    assert _update_summary()["check_error"] == "" and "update-check-error" not in _card(client)


def test_a_release_older_than_the_running_code_is_offered_as_going_back(client, admin):
    """0.91.2 review BUG-002: on a branch ahead of the newest release the
    release is offered to go back to, with the migrations warning, never as
    an update."""
    _status(behind=1, latest_version="0.0.1")
    s = _update_summary()
    assert s["older"] and s["pill"] == "Newer than the release"
    assert s["newest"] == "Version 0.0.1 (older than the one running)"
    assert "goes back to 0.0.1" in s["detail"] and "take a backup first" in s["detail"]
    assert "is available" not in s["detail"]
    page = ops_page(client, "system_status").content.decode()
    assert "newer than the newest release. Installing goes back to 0.0.1" in page


@pytest.mark.parametrize(
    ("latest", "running", "older"),
    [
        ("0.91.2", "0.92.0", True),
        ("0.92.0", "0.91.2", False),
        ("0.91.2", "0.91.2", False),
        ("", "0.91.2", False),
        ("0.91", "0.92.0", False),
        ("1.0.0", "0.99.9", False),
    ],
)
def test_release_is_older_compares_numbers(latest, running, older):
    from core.server_task_views import release_is_older

    assert release_is_older(latest, running) is older


def test_system_status_never_says_up_to_date_beside_a_failed_check(client, admin):
    _status(check_error="Could not fetch main from GitHub.")
    page = " ".join(ops_page(client, "system_status").content.decode().split())
    assert "Not known: the last check did not work" in page
    assert 'data-testid="update-check-error"' in page


# --- D-CODE-KEY: this server's own key for the portal's code -----------------------------------

KEY = "ssh-ed25519 " + "A" * 68


def test_the_card_gives_the_key_to_add_until_github_knows_it(client, admin):
    _status(code_key_state="waiting", code_key_public=KEY)
    card = _card(client)
    assert 'data-testid="code-key-add"' in card and KEY in card
    assert "https://github.com/suspicious-goose/HOA-Portal/settings/keys/new" in card
    assert "Allow write access" in card
    _status(code_key_state="ok", code_key_public=KEY)
    card = _card(client)
    assert "This server&#x27;s own key" in card
    assert "code-key-add" not in card and KEY not in card


def test_only_those_who_run_updates_are_asked_to_add_the_key(client):
    _status(code_key_state="refused", code_key_public=KEY)
    client.force_login(make_member(board=True, lots=[LotFactory()]))
    card = _card(client)
    assert "GitHub no longer accepts this server" in card and KEY not in card
