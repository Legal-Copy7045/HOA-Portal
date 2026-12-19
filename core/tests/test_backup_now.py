"""Back up now (0.52.0): a sysadmin asks for the scheduled backup straight
away from its own page (the D136 pattern: sysadmins only, a fresh passkey or
authenticator check, BACKUP typed, audited, refused while another task runs).
It is the same ``backup`` server task the schedule asks for, so the agent runs
the nightly backup with its off-site copy (core/tests/test_host_tasks_agent.py
covers the agent side). Also the Backup schedule form's markup and the time of
day in words (owner, 0.52.0)."""

from __future__ import annotations

import datetime
import html
import re
import time

import pytest
from allauth.mfa.models import Authenticator
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from audit.models import AuditEvent
from community import site_time
from community.models import CommunityProfile, Role
from community.tests.factories import LotFactory, make_member
from core import backup_now, backup_schedule, host_tasks
from core.models import BackupSchedule, HostTask, UpdateStatus
from core.tests.ops_pages import ops_page

pytestmark = pytest.mark.django_db

Kind = HostTask.Kind
URL = "/ops/tasks/back-up-now/"


def _with_mfa(user):
    Authenticator.objects.get_or_create(
        user=user, type=Authenticator.Type.TOTP, defaults={"data": {}}
    )
    return user


def _mfa(client, user):
    client.force_login(user)
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
    ]
    session.save()


def _fresh(rf, user):
    request = rf.post("/")
    request.user = user
    request.session = {
        "account_authentication_methods": [{"method": "mfa", "type": "totp", "at": time.time()}]
    }
    return request


@pytest.fixture
def admin():
    return _with_mfa(make_member(roles=[Role.SYSADMIN], board=True))


# --- The service --------------------------------------------------------------------------


def test_the_url_is_the_page():
    assert reverse("backup_now") == URL


def test_a_sysadmin_asks_for_a_backup_with_the_word_and_no_fresh_check(rf, admin):
    with pytest.raises(host_tasks.HostTaskRefused, match="Type BACKUP"):
        backup_now.request_now(admin, request=_fresh(rf, admin), confirmation="backup")
    task = backup_now.request_now(admin, request=None, confirmation="BACKUP")  # D168
    assert task.kind == Kind.BACKUP and task.state == HostTask.State.REQUESTED
    assert task.requested_by_id == admin.pk
    event = AuditEvent.objects.get(action="system.task_requested")
    assert event.actor_id == admin.pk
    assert event.metadata == {"kind": "backup", "waits_for_board": False}


def test_the_plain_start_button_sends_it_to_its_own_page(client, admin):
    with pytest.raises(host_tasks.HostTaskRefused, match="own page"):
        host_tasks.request_task(admin, Kind.BACKUP)
    _mfa(client, admin)
    response = client.post(reverse("server_tasks"), {"kind": "backup"})
    assert response.status_code == 302 and response["Location"] == URL
    assert not HostTask.objects.exists()


@pytest.mark.parametrize(
    "kind", [Kind.BACKUP, Kind.RESTORE_BACKUP, Kind.DR_TEST, Kind.HEALTH_CHECK]
)
@pytest.mark.parametrize("state", ["requested", "running"])
def test_refused_while_another_backup_restore_or_task_runs(rf, admin, kind, state):
    HostTask.objects.create(kind=kind, requested_by=admin, state=state)
    assert "never runs alongside" in backup_now.preflight_problem()
    with pytest.raises(host_tasks.HostTaskRefused, match="never runs alongside"):
        backup_now.request_now(admin, request=_fresh(rf, admin), confirmation="BACKUP")
    assert HostTask.objects.count() == 1
    assert not AuditEvent.objects.filter(action="system.task_requested").exists()


def test_refused_while_an_update_is_installed(rf, admin):
    UpdateStatus.objects.update_or_create(pk=1, defaults={"state": "running"})
    with pytest.raises(host_tasks.HostTaskRefused, match="update is being installed"):
        backup_now.request_now(admin, request=_fresh(rf, admin), confirmation="BACKUP")


@pytest.mark.parametrize("who", ["owner", "manager", "auditor", "board"])
def test_only_sysadmins_reach_the_page_or_ask(client, rf, who):
    roles = {"manager": [Role.MANAGER], "auditor": [Role.AUDITOR]}.get(who, [])
    user = _with_mfa(
        make_member(
            roles=roles, board=who == "board", lots=[LotFactory()] if who == "owner" else []
        )
    )
    _mfa(client, user)
    assert client.get(URL).status_code == 403
    assert client.post(URL, {"confirm": "BACKUP"}).status_code == 403
    with pytest.raises(PermissionDenied):
        backup_now.request_now(user, request=_fresh(rf, user), confirmation="BACKUP")
    assert not HostTask.objects.exists()


def test_a_sysadmin_needs_no_fresh_check(client, admin):
    """D168 (owner, 2026-12-01): back up now is a routine server task."""
    client.force_login(admin)
    assert client.get(URL).status_code == 200
    client.post(URL, {"confirm": "BACKUP"})
    assert HostTask.objects.filter(kind=Kind.BACKUP).exists()


def test_the_page_asks_and_shows_progress_and_the_result(client, admin):
    _mfa(client, admin)
    page = html.unescape(client.get(URL).content.decode())
    assert "<h1>Back up now</h1>" in page and "Type BACKUP to confirm" in page
    assert "Nothing is running on the server now." in page
    response = client.post(URL, {"confirm": "BACKUP"}, follow=True)
    page = html.unescape(response.content.decode())
    assert "Backup requested" in page
    task = HostTask.objects.get(kind=Kind.BACKUP, requested_by=admin)
    assert 'data-testid="backup-now-current"' in page and "Waiting for the server" in page
    # The second request while the first waits is refused, with the reason.
    page = html.unescape(client.post(URL, {"confirm": "BACKUP"}, follow=True).content.decode())
    assert "never runs alongside" in page and HostTask.objects.count() == 1
    assert 'data-testid="backup-now-problem"' in page
    # Running, then done: the page shows each.
    HostTask.objects.filter(pk=task.pk).update(state="running", progress="Copying off-site")
    page = html.unescape(client.get(URL).content.decode())
    assert "Running" in page and "Copying off-site" in page
    HostTask.objects.filter(pk=task.pk).update(
        state="succeeded",
        finished_at=task.requested_at,
        summary="Backup 2026-11-29T1830Z, 5.3M, copied off-site",
    )
    page = html.unescape(client.get(URL).content.decode())
    assert "Backup 2026-11-29T1830Z, 5.3M, copied off-site" in page
    assert "Nothing is running on the server now." in page


def test_the_page_and_its_links_name_no_script_or_command(client, admin):
    from django.utils import timezone

    # The agent answers: Back up now is a link (while it is silent the button is off).
    UpdateStatus.objects.update_or_create(pk=1, defaults={"agent_seen_at": timezone.now()})
    _mfa(client, admin)
    for url in (URL, reverse("server_tasks"), reverse("system_status")):
        page = client.get(url).content.decode()
        assert ".sh" not in re.sub(r"<script[^>]*>.*?</script>", "", page, flags=re.S), url
        assert "sudo" not in page and "manage.py" not in page, url
    assert URL in ops_page(client, "server_tasks").content.decode()
    assert URL in ops_page(client, "system_status").content.decode()


def test_a_finished_backup_is_audited_once():
    task = HostTask.objects.create(
        kind=Kind.BACKUP, state="succeeded", finished_at=datetime.datetime.now(datetime.UTC)
    )
    assert host_tasks.record_finished() == 1
    assert host_tasks.record_finished() == 0
    event = AuditEvent.objects.get(action="system.task_finished")
    assert event.metadata == {"kind": "backup", "state": "succeeded"}
    assert event.target_id == str(task.pk)


def test_the_schedule_still_asks_for_the_same_task_without_a_person(monkeypatch):
    """The scheduled backup is the same task, asked for by the portal itself."""
    monkeypatch.setattr(host_tasks, "agent_ok", lambda now=None: True)
    BackupSchedule.objects.update_or_create(pk=1, defaults={"run_at": datetime.time(2, 30)})
    from django.utils import timezone

    now = timezone.make_aware(datetime.datetime(2027, 7, 1, 2, 35))
    assert backup_schedule.run_scheduled(now) == "backup"
    assert HostTask.objects.get().requested_by is None


# --- The Backup schedule form (owner, 0.52.0) --------------------------------------------


def _schedule_form(client, admin) -> str:
    _mfa(client, admin)
    page = client.get(reverse("backup_schedule")).content.decode()
    start = page.index('data-testid="schedule-form"')
    return page[start : page.index("</form>", start)]


def test_the_schedule_form_wraps_every_field_in_the_standard_markup(client, admin):
    form = _schedule_form(client, admin)
    counts = [f"{w}_{p}" for w in ("local", "offsite") for p in ("daily", "weekly", "monthly")]
    names = ["mode", "run_at", *counts]
    for name in names:
        assert re.search(
            rf'<div class="field">\s*<label for="id_{name}">.*?</label>\s*<(input|select)[^>]*'
            rf'name="{name}"',
            form,
            re.S,
        ), name
    # The two fieldsets each hold their three counts, with a legend.
    local = form[form.index('data-testid="keep-local"') : form.index('data-testid="keep-offsite"')]
    offsite = form[form.index('data-testid="keep-offsite"') :]
    assert "<legend>Keep on the server</legend>" in local
    assert "<legend>Keep off-site</legend>" in offsite
    for p in ("daily", "weekly", "monthly"):
        assert f'name="local_{p}"' in local and f'name="local_{p}"' not in offsite
        assert f'name="offsite_{p}"' in offsite
    assert local.count('class="keep-counts"') == 1 and offsite.count('class="keep-counts"') == 1
    # The note spans the form; the help sits with its field; Save comes last.
    assert '<p class="small muted form-note">' in form
    assert 'id="id_run_at_helptext"' in form
    assert form.rstrip().endswith("</div>") and "Save the schedule" in form.split("form-note")[1]


def test_the_schedule_form_has_no_bare_label_in_the_grid(client, admin):
    form = _schedule_form(client, admin)
    # Every label in the grid is inside a .field wrapper (never a grid cell itself).
    for match in re.finditer(r"<label ", form):
        before = form[: match.start()]
        where = form[match.start() :][:80]
        assert before.rfind('<div class="field') > before.rfind("</div>"), where


def test_the_css_lays_the_form_out_in_columns_and_one_on_a_phone():
    from pathlib import Path

    css = Path("static/css/site.css").read_text()
    assert ".form-grid > fieldset > legend" in css
    assert ".form-grid > .form-note" in css
    assert ".keep-counts { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr))" in css
    assert ".grid-2, .form-grid { grid-template-columns: minmax(0, 1fr); }" in css


# --- The time of day: community time and the server's clock -------------------------------


@pytest.fixture
def zone():
    def set_zone(name):
        CommunityProfile.objects.update_or_create(pk=1, defaults={"time_zone": name})
        site_time.reset()

    yield set_zone
    site_time.reset()


def _winter():
    return datetime.datetime(2027, 1, 15, 12, 0, tzinfo=datetime.UTC)


def test_the_time_is_shown_in_community_time_and_on_the_server_clock(zone):
    zone("America/New_York")
    words = backup_schedule.clock_words(datetime.time(2, 30), now=_winter())
    assert words["community"] == "2:30 AM Eastern time"
    assert words["server"] == "7:30 AM UTC"
    assert words["line"] == "2:30 AM Eastern time is 7:30 AM on the server's clock (UTC)."
    # Summer time moves the server's hour, not the community's.
    summer = datetime.datetime(2027, 7, 15, 12, 0, tzinfo=datetime.UTC)
    assert backup_schedule.clock_words(datetime.time(2, 30), now=summer)["server"] == "6:30 AM UTC"


def test_an_evening_time_west_of_utc_is_the_next_day_on_the_server(zone):
    zone("America/Los_Angeles")
    words = backup_schedule.clock_words(datetime.time(21, 30), now=_winter())
    assert words["line"] == (
        "9:30 PM Pacific time is 5:30 AM the next day on the server's clock (UTC)."
    )


def test_a_community_in_utc_says_so_and_other_zones_by_name(zone):
    zone("UTC")
    assert backup_schedule.clock_words(datetime.time(2, 30), now=_winter())["line"] == (
        "2:30 AM UTC, the same as the server's clock."
    )
    zone("Europe/Berlin")
    words = backup_schedule.clock_words(datetime.time(2, 30), now=_winter())
    assert words["line"] == "2:30 AM Europe/Berlin time is 1:30 AM on the server's clock (UTC)."


def test_the_schedule_page_shows_both_times_and_stores_the_same(client, admin, zone):
    zone("America/New_York")
    BackupSchedule.objects.update_or_create(pk=1, defaults={"run_at": datetime.time(2, 30)})
    _mfa(client, admin)
    page = html.unescape(client.get(reverse("backup_schedule")).content.decode())
    server = backup_schedule.clock_words(datetime.time(2, 30))["server"]
    assert f"Every day at 2:30 AM Eastern time ({server} on the server)" in page
    assert "In the community's time zone (America/New_York): 2:30 AM Eastern time is " in page
    assert "The server's local time" not in page
    tasks = html.unescape(ops_page(client, "server_tasks").content.decode())
    assert f"Scheduled every day at 2:30 AM Eastern time ({server} on the server)" in tasks
    assert BackupSchedule.get().run_at == datetime.time(2, 30)
