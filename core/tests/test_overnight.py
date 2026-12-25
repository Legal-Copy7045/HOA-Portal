"""Releases that install by themselves at night on the live site (D-AUTO-RELEASE,
core.overnight): what the portal plans, who can hold it, and the server agent's last check."""

from __future__ import annotations

import datetime
import json
import shutil
import subprocess  # nosec B404 - runs the repository's own script
from io import StringIO
from pathlib import Path

import pytest
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.db import connection
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import overnight, testcopy
from core.models import Heartbeat, HostTask, OpsEvent, PortalPresence, UpdateStatus
from core.tests.script_env import script_env
from operations import standing
from operations.standing import StandingError

pytestmark = pytest.mark.django_db

ROOT = Path(__file__).resolve().parents[2]
AGENT = (ROOT / "infra" / "poc" / "portal-agent.sh").read_text()
BASH = shutil.which("bash") or "/bin/bash"
BOX_SEED = "ab" * 32
COMMIT = "b" * 40


@pytest.fixture
def evening():
    """9 PM, community time: seven hours before the night's installs."""
    return timezone.localtime().replace(hour=21, minute=0, second=0, microsecond=0)


@pytest.fixture
def night(evening):
    return (evening + datetime.timedelta(days=1)).replace(hour=4, minute=1)


def beat(at, *, version="1.2.0", clean_days=4, says=True):
    return testcopy.make_heartbeat(
        BOX_SEED,
        version=version,
        since=at - datetime.timedelta(days=9),
        at=at,
        clean_since=at - datetime.timedelta(days=clean_days) if says else None,
    )


@pytest.fixture
def site(settings, monkeypatch, evening):
    """The live site: everything in order for 1.2.0 to install tonight."""
    settings.DEPLOYMENT_STAGE = "production"
    settings.ENVIRONMENT = "production"
    settings.APP_RELEASE = "1.1.0"
    settings.UPDATE_NIGHTLY_HOUR = 4
    settings.PRESENCE_RECORDING = True
    settings.PORTAL_BASE_URL = "https://portal.example.org"
    box = {"beat": beat(evening)}
    monkeypatch.setattr(testcopy, "connected", lambda: True)
    monkeypatch.setattr(testcopy, "configured_box_key", lambda: testcopy.box_public(BOX_SEED))
    monkeypatch.setattr(testcopy, "kept_heartbeat", lambda: box["beat"])
    monkeypatch.setattr("core.offsite.configured", lambda: False)
    status(evening)
    return box


@pytest.fixture
def board():
    return [make_member(board=True, email=f"board.{n}@example.org") for n in ("one", "two")]


@pytest.fixture
def on(site, board):
    row = standing.propose(overnight.KIND, limits={"test_days": 3}, actor=board[0])
    standing.approve(row.pk, actor=board[1])
    return row


def status(now, **kw) -> UpdateStatus:
    values = {
        "agent_seen_at": now,
        "checked_at": now,
        "check_error": "",
        "branch": "main",
        "running_commit": "aaaaaaa",
        "latest_commit": COMMIT[:7],
        "latest_version": "1.2.0",
        "behind": 3,
        "state": "idle",
        "release_notes": [
            {"version": "1.2.0", "date": "2026-12-20", "notes": "### Changed\n\n- Words"}
        ],
        **kw,
    }
    return UpdateStatus.objects.update_or_create(pk=1, defaults=values)[0]


def now_is() -> UpdateStatus:
    return UpdateStatus.objects.get(pk=1)


def backed_up(at):
    Heartbeat.objects.update_or_create(name="backup_local", defaults={"at": at})


# --- Turning it on -------------------------------------------------------------------------


def test_it_is_off_until_a_second_board_member_approves(site, board, evening):
    assert overnight.plan(evening) == ""
    row = standing.propose(overnight.KIND, limits={"test_days": 3}, actor=board[0])
    assert overnight.plan(evening) == "" and overnight.approval() is None
    standing.approve(row.pk, actor=board[1])
    assert overnight.plan(evening) == "planned"


def test_only_the_live_site_with_the_test_sites_report_can_turn_it_on(
    site, board, settings, monkeypatch
):
    monkeypatch.setattr(testcopy, "connected", lambda: False)
    with pytest.raises(StandingError, match="Test box"):
        standing.propose(overnight.KIND, limits={"test_days": 3}, actor=board[0])
    settings.DEPLOYMENT_STAGE = "poc"
    with pytest.raises(StandingError, match="live site"):
        standing.propose(overnight.KIND, limits={"test_days": 3}, actor=board[0])


def test_an_approval_copied_to_a_test_system_installs_nothing(on, settings, evening):
    settings.DEPLOYMENT_STAGE = "poc"
    assert overnight.approval() is None and overnight.plan(evening) == ""


def test_fewer_days_need_approval_and_more_days_dont(on, board):
    with pytest.raises(StandingError):
        standing.propose(overnight.KIND, limits={"test_days": 61}, actor=board[0])
    fewer = standing.propose(overnight.KIND, limits={"test_days": 1}, actor=board[0])
    assert standing.in_force(overnight.KIND).approval == on
    standing.approve(fewer.pk, actor=board[1])
    more = standing.propose(overnight.KIND, limits={"test_days": 7}, actor=board[0])
    assert standing.in_force(overnight.KIND).approval == more


# --- What is planned -----------------------------------------------------------------------


def test_a_release_that_proved_itself_is_planned_and_people_are_told(on, evening, mailoutbox):
    make_member(roles=[Role.SYSADMIN], email="admin@example.org")
    mailoutbox.clear()
    assert overnight.plan(evening) == "planned"
    row = now_is()
    assert row.state == "scheduled" and row.overnight_commit == COMMIT[:7]
    assert timezone.localtime(row.scheduled_for).hour == 4 and row.requested_by is None
    told = {a for m in mailoutbox for a in m.recipients()}
    assert told == {"board.one@example.org", "board.two@example.org", "admin@example.org"}
    assert "Version 1.2.0 installs tonight" in mailoutbox[0].subject
    assert "Hold updates" in mailoutbox[0].body
    assert overnight.plan(evening) == "" and AuditEvent.objects.filter(
        action="system.overnight_planned"
    )


def test_nobody_told_means_nothing_installs(on, evening, monkeypatch):
    monkeypatch.setattr("core.task_mail._send", lambda *a, **kw: 0)
    assert overnight.plan(evening) == ""
    assert now_is().state == "idle" and "nobody could be told" in now_is().overnight_note
    assert not AuditEvent.objects.filter(action__startswith="system.overnight").exists()


def test_a_release_changed_while_people_were_told_is_not_planned(on, evening, monkeypatch):
    def tell(*a, **kw):
        UpdateStatus.objects.update(latest_commit="ccccccc", latest_version="1.2.1")
        return 1

    monkeypatch.setattr("core.task_mail._send", tell)
    assert overnight.plan(evening) == "" and now_is().state == "idle"


def test_less_than_six_hours_before_it_waits_for_the_next_night(on, evening, site):
    late = evening + datetime.timedelta(hours=2)  # 11 PM
    site["beat"] = beat(late)
    status(late)
    assert overnight.plan(late) == "" and now_is().state == "idle"


NOTES = {"version": "1.2.0", "date": "2026-12-20", "notes": "- Action needed: change the key"}


@pytest.mark.parametrize(
    "change,code",
    [
        ({"release_notes": [NOTES]}, "steps"),
        ({"release_notes": []}, "notes"),
        ({"latest_version": "2.0.0"}, "major"),
        ({"latest_version": "1.0.9"}, "older"),
        ({"auto_install_commit": COMMIT[:8]}, "tried"),
        ({"branch": "next"}, "branch"),
        ({"check_error": "no network"}, "check"),
        ({"checked_at": None}, "check"),
        ({"agent_seen_at": None}, "agent"),
    ],
)
def test_what_comes_to_a_person_instead(on, evening, change, code):
    row = status(evening, **change)
    assert overnight.why_not(row, 3, evening)[0] == code
    assert overnight.plan(evening) == "" and now_is().state == "idle"


@pytest.mark.parametrize(
    "report,words",
    [
        ({"clean_days": 2}, "for 2 of 3 days"),
        ({"version": "1.1.9"}, "runs 1.1.9"),
        ({"says": False}, "doesn't report yet"),
    ],
)
def test_the_test_site_has_to_have_run_it_without_a_problem(on, evening, site, report, words):
    site["beat"] = beat(evening, **report)
    code, why = overnight.why_not(now_is(), 3, evening)
    assert code == "test" and words in why
    assert overnight.plan(evening) == ""


@pytest.mark.parametrize("raw", ["empty", "no fields", "changed"])
def test_a_report_that_cant_be_trusted_refuses(on, evening, site, raw):
    longer = json.loads(beat(evening, clean_days=9))["clean_since"]
    changed = json.dumps(
        {**json.loads(beat(evening, clean_days=1)), "clean_since": longer}
    ).encode()
    site["beat"] = {"empty": b"", "no fields": b"{}", "changed": changed}[raw]
    assert overnight.why_not(now_is(), 3, evening)[0] == "report"
    assert overnight.plan(evening) == "" and now_is().state == "idle"


def test_the_boards_rule_for_every_install_counts_too(on, evening, monkeypatch):
    """The server refuses such an install later, and would call it failed."""
    monkeypatch.setattr(testcopy, "soak_refusal", lambda *a, **kw: "Not installed yet: ...")
    code, words = overnight.why_not(now_is(), 3, evening)
    assert code == "test" and "Server warnings" in words


@pytest.mark.parametrize("what", ["busy", "check", "report"])
def test_what_passes_by_itself_leaves_the_plan(on, evening, site, mailoutbox, what):
    """A long backup keeps the server from answering for a while."""
    overnight.plan(evening)
    told = len(mailoutbox)
    if what == "busy":
        UpdateStatus.objects.update(agent_seen_at=evening - datetime.timedelta(minutes=20))
    elif what == "check":
        UpdateStatus.objects.update(check_error="no network")
    else:
        site["beat"] = b""
    assert overnight.plan(evening) == "" and now_is().state == "scheduled"
    assert len(mailoutbox) == told


def test_a_persons_own_install_is_left_alone(on, evening, board):
    status(evening, state="scheduled", scheduled_for=evening, requested_by=board[0])
    assert overnight.plan(evening) == "" and now_is().requested_by == board[0]


@pytest.mark.parametrize("what", ["off", "newer", "steps"])
def test_it_is_taken_back_when_something_changes(on, evening, board, what):
    overnight.plan(evening)
    if what == "off":
        standing.stop(on.pk, actor=board[1])
    elif what == "newer":
        UpdateStatus.objects.update(latest_commit="ccccccc", latest_version="1.2.1")
    else:
        UpdateStatus.objects.update(release_notes=[NOTES])
    assert overnight.plan(evening) == "stopped"
    row = now_is()
    assert (row.state, row.scheduled_for, row.overnight_commit) == ("idle", None, "")
    event = AuditEvent.objects.get(action="system.overnight_stopped")
    assert event.metadata["reason"] == what
    # The one that was planned, never the newer one.
    assert ("1.2.1" in row.overnight_note) is False


# --- Holding updates ------------------------------------------------------------------------


@pytest.mark.parametrize("who", ["board", "sysadmin"])
def test_the_board_or_a_sysadmin_holds_updates_at_once(on, evening, client, board, who):
    overnight.plan(evening)
    user = board[0] if who == "board" else make_member(roles=[Role.SYSADMIN])
    client.force_login(user)
    client.post(reverse("update_hold"), {"on": "yes", "reason": "Meeting week"})
    row = now_is()
    assert row.hold_at and row.hold_by == user and row.state == "idle"
    assert overnight.plan(evening) == ""
    page = reverse("automations") if who == "board" else reverse("sysadmin_area", args=["updates"])
    html = client.get(page).content.decode()
    assert "Updates on hold" in html and "Meeting week" in html
    client.post(reverse("update_hold"), {"on": "no"})
    assert now_is().hold_at is None and overnight.plan(evening) == "planned"
    assert AuditEvent.objects.filter(action="system.updates_held", actor=user).count() == 2


@pytest.mark.parametrize("role", ["owner", "manager", "auditor"])
def test_nobody_else_holds_them(on, client, role):
    who = make_member(lots=[LotFactory()]) if role == "owner" else make_member(roles=[Role(role)])
    client.force_login(who)
    assert client.post(reverse("update_hold"), {"on": "yes"}).status_code == 403
    with pytest.raises(PermissionDenied):
        overnight.set_hold(who, True)
    assert now_is().hold_at is None
    assert client.get(reverse("update_hold")).status_code in (403, 405)


def test_a_person_still_installs_while_updates_are_on_hold(on, client, board, monkeypatch):
    overnight.set_hold(board[0], True)
    UpdateStatus.objects.update(overnight_note="Version 1.1.9 was not installed: updates on hold.")
    admin = make_member(roles=[Role.SYSADMIN])
    client.force_login(admin)
    client.post(
        reverse("system_update_review"),
        {"action": "schedule_update", "confirm_notes": "yes", "latest_version": "1.2.0"},
    )
    assert now_is().state == "scheduled" and now_is().requested_by == admin
    assert now_is().overnight_note == "" and now_is().overnight_commit == ""


@pytest.mark.parametrize("whose", ["portal", "person"])
def test_a_release_somebody_canceled_is_left_to_people(on, evening, client, whose):
    if whose == "portal":
        overnight.plan(evening)
    else:
        status(evening, state="scheduled", scheduled_for=evening)
    client.force_login(make_member(roles=[Role.SYSADMIN]))
    client.post(reverse("system_status"), {"action": "cancel_schedule"})
    row = now_is()
    assert row.state == "idle" and overnight.why_not(row, 3, evening)[0] == "tried"


# --- The last check, when the server asks ---------------------------------------------------


@pytest.fixture
def asked(on, site, evening, night):
    """Planned in the evening; it is 4:01 and the agent asks."""
    assert overnight.plan(evening) == "planned"
    UpdateStatus.objects.update(state="requested", agent_seen_at=night, checked_at=night)
    site["beat"] = beat(night)
    backed_up(night - datetime.timedelta(hours=1))
    return night


def test_everything_in_order_installs(asked):
    assert overnight.decide(COMMIT, "1.2.0", asked) is True
    assert now_is().state == "requested"


def test_without_a_fresh_backup_it_asks_for_one_and_waits(asked):
    backed_up(asked - datetime.timedelta(hours=7))
    assert overnight.decide(COMMIT, "1.2.0", asked) is False
    row = now_is()
    assert row.state == "scheduled" and row.scheduled_for == asked + overnight.AGAIN
    UpdateStatus.objects.update(state="requested")
    later = asked + overnight.AGAIN
    overnight.decide(COMMIT, "1.2.0", later)
    assert HostTask.objects.filter(kind=HostTask.Kind.BACKUP).count() == 1
    UpdateStatus.objects.update(state="requested")
    backed_up(later)
    assert overnight.decide(COMMIT, "1.2.0", later) is True


def test_a_failed_backup_is_asked_for_once_more(asked):
    Heartbeat.objects.all().delete()
    for n in (1, 2, 2):
        UpdateStatus.objects.update(state="requested")
        assert overnight.decide(COMMIT, "1.2.0", asked) is False
        assert HostTask.objects.filter(kind=HostTask.Kind.BACKUP).count() == n
        HostTask.objects.update(state=HostTask.State.FAILED, requested_at=asked)


@pytest.mark.parametrize("what", ["busy", "check", "report"])
def test_at_night_it_waits_for_what_passes_by_itself(asked, site, what):
    if what == "busy":  # the agent itself asks: it is there
        UpdateStatus.objects.update(agent_seen_at=asked - datetime.timedelta(hours=1))
    elif what == "check":
        UpdateStatus.objects.update(check_error="no network")
    else:
        site["beat"] = b""
    assert overnight.decide(COMMIT, "1.2.0", asked) is (what == "busy")
    assert now_is().state == ("requested" if what == "busy" else "scheduled")


def test_the_plan_leaves_an_install_the_server_has_taken_up(asked):
    """Its own mark on the release would read as tried before."""
    UpdateStatus.objects.update(auto_install_commit=COMMIT[:7])
    assert overnight.plan(asked) == "" and now_is().state == "requested"


@pytest.mark.parametrize("what", ["owner", "meeting", "unknown"])
def test_somebody_using_the_portal_is_never_interrupted(asked, monkeypatch, settings, client, what):
    if what == "owner":
        client.force_login(make_member(lots=[LotFactory()]))
        client.get(reverse("home"), follow=True)
        assert PortalPresence.objects.update(seen_at=asked) == 1
    elif what == "meeting":
        monkeypatch.setattr("governance.live_meeting.running_now", lambda now=None: True)
    else:
        settings.PRESENCE_RECORDING = False
    assert overnight.decide(COMMIT, "1.2.0", asked) is False
    assert now_is().state == "scheduled"
    end = asked.replace(hour=5, minute=55)
    UpdateStatus.objects.update(state="requested", agent_seen_at=end, checked_at=end)
    PortalPresence.objects.update(seen_at=end)
    assert overnight.decide(COMMIT, "1.2.0", end) is False
    assert now_is().state == "idle" and now_is().overnight_note  # never into the day


@pytest.mark.parametrize(
    "what", ["held", "off", "commit", "version", "canceled", "person", "day", "steps"]
)
def test_the_last_check_looks_at_everything_again(asked, board, on, what):
    commit, version, at = COMMIT, "1.2.0", asked
    if what == "held":
        overnight.set_hold(board[0], True)
    elif what == "off":
        standing.stop(on.pk, actor=board[1])
    elif what == "commit":
        commit = "c" * 40
    elif what == "version":
        version = "1.2.1"
    elif what == "canceled":
        UpdateStatus.objects.update(state="idle")
    elif what == "person":
        UpdateStatus.objects.update(overnight_commit="")
    elif what == "day":
        at = asked.replace(hour=9)
        UpdateStatus.objects.update(agent_seen_at=at, checked_at=at)
    else:
        UpdateStatus.objects.update(release_notes=[NOTES])
    assert overnight.decide(commit, version, at) is False
    if what != "person":
        assert now_is().state == "idle"


def test_the_command_says_go_or_no(monkeypatch):
    for answer, word in ((True, "GO"), (False, "NO")):
        monkeypatch.setattr(overnight, "decide", lambda *a, answer=answer: answer)
        out = StringIO()
        call_command("overnight_install_check", "--commit", COMMIT, "--release", "1", stdout=out)
        assert out.getvalue().strip() == word


# --- The server's agent ---------------------------------------------------------------------


def _part(start: str, end: str) -> str:
    at = AGENT.index(start)
    return AGENT[at : AGENT.index(end, at)]


def _agent(tmp_path, *, answer="GO", commit=COMMIT, branch="main", psql=0, asked=True):
    """The agent's own lines with the database and the portal played: (state, its SQL)."""
    sent = tmp_path / "sql"
    sent.write_text("")
    script = f"""
set -euo pipefail
LOG="{tmp_path}/log"; BRANCH="{branch}"; TRACK="{branch}"; STATE=requested
psql_run() {{ cat >>"{sent}"; echo "{COMMIT[:7] if asked else ""}"; return {psql}; }}
g() {{ case "$1" in rev-parse) echo "{commit}";; show) echo "1.2.0";; esac; }}
update_target() {{ echo v1.2.0; }}
timeout() {{ shift; "$@"; }}
portal() {{ echo "a warning"; echo "{answer}"; }}
COMPOSE=(portal)
{_part("overnight_go() {", "# D-AUTOINSTALL: the release commit")}
echo "$STATE:$OVERNIGHT"
"""
    done = subprocess.run(  # noqa: S603  # nosec B603
        [BASH, "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env=script_env({"PATH": "/usr/bin:/bin"}),
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip(), sent.read_text()


def test_the_agent_installs_on_a_plain_yes_only(tmp_path):
    assert _agent(tmp_path)[0] == f"requested:{COMMIT[:7]}"
    state, sql = _agent(tmp_path, answer="NO")
    assert state.startswith("later:") and "UPDATE" not in sql  # the portal wrote why itself


@pytest.mark.parametrize("change", [{"answer": ""}, {"commit": "nothing"}, {"branch": "next"}])
def test_the_agent_takes_it_back_without_an_answer(tmp_path, change):
    state, sql = _agent(tmp_path, **change)
    assert state.startswith("later:") and "SET state = 'idle'" in sql


def test_the_agent_waits_when_the_database_doesnt_answer(tmp_path):
    assert _agent(tmp_path, psql=1)[0].startswith("later:")


def test_a_persons_install_asks_the_portal_nothing(tmp_path):
    assert _agent(tmp_path, asked=False, answer="NO")[0] == "requested:"


def test_the_agents_statements_run_on_the_real_table(on, evening):
    status(evening, state="requested", overnight_commit=COMMIT[:7])
    block = _part("overnight_go() {", "# D-AUTOINSTALL: the release commit")
    update, select = (
        part.split("\nSQL\n")[0].split("\n", 1)[1] for part in block.split("<<'SQL'")[1:]
    )
    with connection.cursor() as cursor:
        cursor.execute(select)
        assert cursor.fetchone() == (COMMIT[:7],)
        cursor.execute(update)
        assert cursor.rowcount == 1
        cursor.execute(update)
        assert cursor.rowcount == 0
    assert "did not answer" in now_is().overnight_note


# --- What people see afterwards ---------------------------------------------------------------


@pytest.mark.parametrize("state", ["succeeded", "failed"])
def test_the_result_goes_to_the_board_too(on, evening, mailoutbox, state):
    from core import task_mail

    row = status(
        evening,
        state=state,
        overnight_commit=COMMIT[:7],
        state_changed_at=evening,
        run_started_at=evening,
        message="Running v1.2.0",
    )
    mailoutbox.clear()
    task_mail.update_finished(row)
    body = mailoutbox[0].body
    assert "board.one@example.org" in {a for m in mailoutbox for a in m.recipients()}
    assert "Installed by the portal itself" in body
    assert ("left to a person now" in body) is (state == "failed")


def test_the_email_links_a_page_every_board_member_can_hold_updates_on(on, evening, client, board):
    """Automations can be narrowed on Board permissions; this one shows the box too."""
    overnight.plan(evening)
    client.force_login(board[1])
    html = client.get(reverse("sysadmin_area", args=["updates"])).content.decode()
    assert 'data-testid="overnight-hold"' in html


def test_automations_shows_the_plan_and_what_it_did(on, evening, client, board, monkeypatch):
    OpsEvent.objects.create(
        at=evening, kind="updates", key="overnight", state="info", message="Update installed: 1.1.0"
    )
    overnight.plan(evening)
    client.force_login(board[0])
    html = client.get(reverse("automations")).content.decode()
    assert 'data-testid="overnight-planned"' in html and "Update installed: 1.1.0" in html


# --- The test site's report -------------------------------------------------------------------


def test_the_clean_time_starts_again_when_one_of_its_checks_fails(settings, monkeypatch):
    sent = {}

    class Client:
        def put_object(self, **kw):
            sent.update(kw)

    settings.ENVIRONMENT = "test"
    settings.TEST_COPY_SEED = BOX_SEED
    settings.BACKUP_S3_BUCKET = "test-bucket"
    monkeypatch.setattr(testcopy, "_client", lambda: Client())
    trouble = {"now": False}
    monkeypatch.setattr(testcopy, "_in_trouble", lambda: trouble["now"])
    monkeypatch.setattr(testcopy, "HEARTBEAT_SILENCE", datetime.timedelta(days=9))
    start = timezone.now() - datetime.timedelta(days=4)
    read = lambda at: testcopy.read_heartbeat(  # noqa: E731
        sent["Body"], testcopy.box_public(BOX_SEED), now=at
    )["clean_since"]
    testcopy.write_heartbeat(start)
    assert read(start) == start
    trouble["now"] = True
    bad = start + datetime.timedelta(days=2)
    testcopy.write_heartbeat(bad)
    trouble["now"] = False
    later = bad + datetime.timedelta(days=1)
    testcopy.write_heartbeat(later)
    assert read(later) == bad


def test_a_silence_or_a_failed_upload_is_trouble_too(settings, monkeypatch):
    from core.models import TestCopyState

    settings.ENVIRONMENT = "test"
    settings.TEST_COPY_SEED = BOX_SEED
    settings.BACKUP_S3_BUCKET = "test-bucket"
    fails = {"now": False}

    class Client:
        def put_object(self, **kw):
            if fails["now"]:
                raise OSError

    monkeypatch.setattr(testcopy, "_client", lambda: Client())
    trouble = {"now": False}
    monkeypatch.setattr(testcopy, "_in_trouble", lambda: trouble["now"])
    start = timezone.now() - datetime.timedelta(days=4)
    testcopy.write_heartbeat(start)
    testcopy.write_heartbeat(start + datetime.timedelta(minutes=15))
    assert TestCopyState.objects.get(pk=1).heartbeat_trouble_at is None
    fails["now"] = trouble["now"] = True
    bad = start + datetime.timedelta(minutes=30)
    with pytest.raises(testcopy.CopyError):
        testcopy.write_heartbeat(bad)
    assert TestCopyState.objects.get(pk=1).heartbeat_trouble_at == bad
    fails["now"] = trouble["now"] = False
    back = start + datetime.timedelta(days=3)  # nothing heard for days
    testcopy.write_heartbeat(back)
    assert TestCopyState.objects.get(pk=1).heartbeat_trouble_at == back


def test_the_disk_forecast_knows_the_nights_installs():
    from core import growth

    now = timezone.now()
    OpsEvent.objects.create(at=now, kind="updates", key="overnight", state="info", message="x")
    assert growth.update_times(now - datetime.timedelta(hours=1)) == [now]


@pytest.mark.parametrize(
    "result,trouble", [((True, ""), False), ((False, "x"), True), (None, False), ("raises", True)]
)
def test_what_counts_as_trouble_on_the_test_site(monkeypatch, result, trouble):
    from core import health

    def check():
        if result == "raises":
            raise RuntimeError
        return result

    monkeypatch.setattr(
        health,
        "CHECKS",
        [("worker", "Worker", check), ("backup", "Backup", lambda: (False, "not set up here"))],
    )
    assert testcopy._in_trouble() is trouble


def test_the_trouble_checks_exist():
    from core import health

    assert {key for key, _label, _check in health.CHECKS} >= testcopy.TROUBLE_CHECKS
