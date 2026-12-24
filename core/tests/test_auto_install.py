"""Install new releases automatically, test systems only (D-AUTOINSTALL,
owner 2026-12-11: "install as soon as it sees a new main release as being
available. Test only").

* The portal: the switch is offered only on a POC install (the test box is
  one), sysadmins only, audited; on the production stage it is hidden,
  refused (audited) and a value left in the database counts as off.
* The agent (infra/poc/portal-agent.sh): asks for the install only where the
  server's own .env says DEPLOYMENT_STAGE=poc and the checkout is on main
  itself; turns the switch off every run anywhere else; never asks twice for
  the same release commit, so a failed release stays failed and visible; the
  install it asks for is the ordinary Install now path (result, email,
  timeline). The SQL runs here against the real table."""

from __future__ import annotations

import os
import re
import shutil
import subprocess  # nosec B404 - runs the repository's own scripts
import time
from pathlib import Path
from unittest import mock

import pytest
from django.db import connection
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import auto_install, task_mail
from core.models import UpdateStatus
from core.tests.ops_pages import ops_page
from core.tests.script_env import script_env

ROOT = Path(__file__).resolve().parents[2]
AGENT = (ROOT / "infra" / "poc" / "portal-agent.sh").read_text()
BASH = shutil.which("bash") or "/bin/bash"


def _status(**kw) -> UpdateStatus:
    defaults = {
        "agent_seen_at": timezone.now(),
        "checked_at": timezone.now(),
        "branch": "main",
        "running_commit": "aaaaaaa",
        "latest_commit": "bbbbbbb",
        "latest_version": "0.97.0",
        "behind": 3,
        "state": "idle",
    }
    defaults.update(kw)
    obj, _ = UpdateStatus.objects.update_or_create(pk=1, defaults=defaults)
    return obj


@pytest.fixture
def poc(settings):
    settings.DEPLOYMENT_STAGE = "poc"
    return settings


@pytest.fixture
def production(settings):
    settings.DEPLOYMENT_STAGE = "production"
    return settings


@pytest.fixture
def admin():
    return make_member(roles=[Role.SYSADMIN], email="auto.admin@example.org")


# --- The portal: offered only on a test system -------------------------------------------------


@pytest.mark.parametrize("stage,offered", [("poc", True), ("local", False), ("production", False)])
def test_offered_only_on_a_poc_install(settings, stage, offered):
    settings.DEPLOYMENT_STAGE = stage
    assert auto_install.offered() is offered


@pytest.mark.django_db
def test_a_sysadmin_turns_it_on_and_off_audited(poc, admin):
    _status()
    assert auto_install.set_auto_install(admin, True) is True
    assert UpdateStatus.objects.get(pk=1).auto_install is True
    assert auto_install.is_on()
    auto_install.set_auto_install(admin, False)
    assert UpdateStatus.objects.get(pk=1).auto_install is False
    events = list(
        AuditEvent.objects.filter(action="system.auto_install")
        .order_by("id")
        .values_list("metadata", flat=True)
    )
    assert events == [{"on": True}, {"on": False}]


@pytest.mark.django_db
def test_switching_off_cancels_an_automatic_install_still_waiting(poc, admin):
    """0.97.0 review BUG-002: off means no install a minute later; a person's
    own request is left alone."""
    _status()
    auto_install.set_auto_install(admin, True)
    UpdateStatus.objects.filter(pk=1).update(state="requested", auto_requested=True)
    auto_install.set_auto_install(admin, False)
    row = UpdateStatus.objects.get(pk=1)
    assert (row.state, row.auto_requested) == ("idle", False)
    assert "canceled" in row.message
    auto_install.set_auto_install(admin, True)
    UpdateStatus.objects.filter(pk=1).update(state="requested", auto_requested=False)
    auto_install.set_auto_install(admin, False)
    assert UpdateStatus.objects.get(pk=1).state == "requested"


@pytest.mark.django_db
def test_the_production_stage_refuses_it_and_audits_the_refusal(production, admin):
    _status()
    with pytest.raises(auto_install.AutoInstallRefused, match="test systems only"):
        auto_install.set_auto_install(admin, True)
    assert UpdateStatus.objects.get(pk=1).auto_install is False
    refused = AuditEvent.objects.get(action="system.auto_install_refused")
    assert refused.outcome == "denied" and refused.metadata == {"stage": "production"}
    # Turning it off is always allowed (a value carried over can be cleared).
    assert auto_install.set_auto_install(admin, False) is False


@pytest.mark.django_db
def test_a_value_left_on_the_production_stage_counts_as_off(production, admin):
    _status(auto_install=True)
    assert auto_install.is_on() is False
    assert auto_install.summary(admin) is None


@pytest.mark.django_db
@pytest.mark.parametrize("roles,board", [([Role.MANAGER], False), ([], True), ([], False)])
def test_only_sysadmins_may_switch_it(client, poc, roles, board):
    from django.core.exceptions import PermissionDenied

    user = make_member(roles=roles, board=board, lots=[LotFactory()])
    _status()
    with pytest.raises(PermissionDenied):
        auto_install.set_auto_install(user, True)
    client.force_login(user)
    response = client.post(reverse("system_status"), {"action": "auto_install", "on": "yes"})
    assert response.status_code in (403, 404)
    assert UpdateStatus.objects.get(pk=1).auto_install is False


@pytest.mark.django_db
def test_system_status_and_server_tasks_show_the_switch_on_a_test_system(client, poc, admin):
    _status()
    client.force_login(admin)
    for page in ("system_status", "server_tasks"):
        html = ops_page(client, page).content.decode()
        assert 'data-testid="auto-install-box"' in html, page
        assert "Automatic installs: off" in html
        assert 'data-testid="auto-install-toggle"' in html
        assert "Never on the production site." in html
    _make_fresh(client)
    response = client.post(
        reverse("system_status"), {"action": "auto_install", "on": "yes", "next": "server_tasks"}
    )
    assert response.status_code == 302 and response.url == reverse("server_tasks")
    assert UpdateStatus.objects.get(pk=1).auto_install is True
    html = ops_page(client, "system_status").content.decode()
    assert "Automatic installs: on" in html and "Turn off automatic installs" in html


def _make_fresh(client):
    import time

    from core import fresh_mfa

    session = client.session
    session[fresh_mfa.SESSION_KEY] = [
        {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
    ]
    session.save()


@pytest.mark.django_db
def test_turning_it_on_asks_for_a_fresh_check_and_tells_the_board(client, poc, admin, mailoutbox):
    """Its approval rule (owner 2026-12-11): a fresh passkey or authenticator
    check to turn it on, the board emailed; turning it off never asks."""
    from community.tests.factories import make_member as member
    from core import approval_rules
    from core.models import ApprovalRuleUse

    member(board=True, email="board.one@example.org")
    _status()
    client.force_login(admin)
    response = client.post(reverse("system_status"), {"action": "auto_install", "on": "yes"})
    assert response.status_code == 302 and "/accounts/2fa/reauthenticate/" in response.url
    assert UpdateStatus.objects.get(pk=1).auto_install is False
    _make_fresh(client)
    client.post(reverse("system_status"), {"action": "auto_install", "on": "yes"})
    assert UpdateStatus.objects.get(pk=1).auto_install is True
    assert ApprovalRuleUse.objects.filter(key=auto_install.RULE).count() == 1
    told = [m for m in mailoutbox if "Automatic installs turned on" in m.subject]
    assert told and "board.one@example.org" in told[0].recipients()
    # Off never asks, even with the check gone stale.
    session = client.session
    session.pop("account_authentication_methods", None)
    session.save()
    client.post(reverse("system_status"), {"action": "auto_install", "on": "no"})
    assert UpdateStatus.objects.get(pk=1).auto_install is False
    assert approval_rules.fresh_on(auto_install.RULE)


@pytest.mark.django_db
def test_a_stale_check_is_refused_by_the_service_too(rf, poc, admin):
    from django.contrib.sessions.backends.db import SessionStore

    _status()
    request = rf.post("/")
    request.user = admin
    request.session = SessionStore()
    with pytest.raises(auto_install.AutoInstallRefused):
        auto_install.set_auto_install(admin, True, request=request)
    assert UpdateStatus.objects.get(pk=1).auto_install is False


@pytest.mark.django_db
def test_the_production_stage_shows_no_switch_and_the_post_is_refused(client, production, admin):
    _status()
    client.force_login(admin)
    for page in ("system_status", "server_tasks"):
        html = ops_page(client, page).content.decode()
        assert 'data-testid="auto-install-box"' not in html, page
        assert "auto_install" not in html
    response = client.post(reverse("system_status"), {"action": "auto_install", "on": "yes"})
    assert response.status_code == 302
    assert UpdateStatus.objects.get(pk=1).auto_install is False
    assert AuditEvent.objects.filter(action="system.auto_install_refused").exists()


@pytest.mark.django_db
def test_a_failed_automatic_install_is_shown_and_not_retried(client, poc, admin):
    _status(
        auto_install=True,
        auto_requested=True,
        state="failed",
        message="The rebuild stopped",
        auto_install_commit="bbbbbbb",
    )
    client.force_login(admin)
    html = ops_page(client, "system_status").content.decode()
    assert "Last update failed: The rebuild stopped" in html
    assert 'data-testid="auto-install-waiting"' in html
    tasks = ops_page(client, "server_tasks").content.decode()
    assert "(automatic install, test system)." in tasks and "Needs attention" in tasks


@pytest.mark.django_db
def test_installing_by_hand_marks_the_request_as_a_persons(client, poc, admin):
    from core import update_notes

    status = _status(auto_requested=True, state="succeeded")
    client.force_login(admin)
    review = update_notes.review(status)
    with mock.patch("core.testcopy.soak_refusal", return_value=""):
        response = client.post(
            reverse("system_update_review"),
            {
                "action": "install_update",
                "confirm_notes": "yes",
                "latest_version": review.latest,
            },
        )
    assert response.status_code == 302
    status.refresh_from_db()
    assert status.state == "requested" and status.auto_requested is False
    assert status.requested_by_id == admin.pk


@pytest.mark.django_db
@pytest.mark.parametrize("ok", [True, False])
def test_the_result_email_says_it_was_automatic(poc, admin, ok):
    status = _status(
        auto_requested=True,
        state="succeeded" if ok else "failed",
        state_changed_at=timezone.now(),
        run_started_at=timezone.now(),
        message="Running v0.97.0 (bbbbbbb)" if ok else "The rebuild stopped",
    )
    with mock.patch("core.task_mail._send", return_value=1) as send:
        task_mail.update_finished(status)
    recipients, _subject, body = send.call_args.args
    assert "auto.admin@example.org" in recipients
    assert "automatic installs on this test system" in body
    assert ("not tried again by itself" in body) is (not ok)


# --- The agent ---------------------------------------------------------------------------------


def _function(text: str, name: str) -> str:
    start = text.index(f"{name}() {{")
    return text[start : text.index("\n}\n", start) + 3]


def _heredoc_after(text: str, marker: str) -> str:
    """The first SQL heredoc after ``marker`` in the agent."""
    start = text.index(marker)
    body = text[text.index("<<'SQL'", start) :]
    body = body[body.index("\n") + 1 :]
    return body[: body.index("\nSQL\n")]


REQUEST_SQL = _heredoc_after(_function(AGENT, "auto_install_request"), "asked=")
OFF_SQL = _heredoc_after(AGENT, 'if [ "$AUTO_ALLOWED" -eq 0 ]; then')
COMMIT_SQL = _heredoc_after(AGENT, "# D-AUTOINSTALL: the release commit this install goes for")


def _run_sql(sql: str):
    with connection.cursor() as cursor:
        cursor.execute(sql)
        return cursor.fetchall() if cursor.description else None


@pytest.mark.django_db
def test_a_new_release_becomes_an_automatic_request():
    _status(auto_install=True, requested_by=None, message="old", state="succeeded")
    assert _run_sql(REQUEST_SQL) == [("0.97.0",)]
    s = UpdateStatus.objects.get(pk=1)
    assert s.state == "requested" and s.auto_requested is True
    assert s.requested_by_id is None and s.message == "" and s.scheduled_for is None


@pytest.mark.django_db
@pytest.mark.parametrize(
    "change",
    [
        {"auto_install": False},  # switched off
        {"behind": 0},  # up to date
        {"latest_commit": ""},  # never checked
        {"latest_version": ""},  # no release on main yet
        {"auto_install_commit": "bbbbbbb"},  # this release was tried already
        {"state": "requested"},
        {"state": "running"},
    ],
)
def test_no_automatic_request(change):
    _status(**{"auto_install": True, **change})
    before = UpdateStatus.objects.get(pk=1).state
    assert _run_sql(REQUEST_SQL) == []
    s = UpdateStatus.objects.get(pk=1)
    assert s.state == before and s.auto_requested is False


@pytest.mark.django_db
def test_a_tonights_install_is_brought_forward_and_a_newer_release_after_a_failure_tried():
    _status(auto_install=True, state="scheduled", scheduled_for=timezone.now())
    assert _run_sql(REQUEST_SQL) == [("0.97.0",)]
    _status(
        auto_install=True,
        state="failed",
        auto_install_commit="bbbbbbb",
        latest_commit="ccccccc",
        latest_version="0.97.1",
    )
    assert _run_sql(REQUEST_SQL) == [("0.97.1",)]


@pytest.mark.django_db
def test_every_install_records_its_release_so_it_is_never_asked_for_twice():
    _status(auto_install=True, state="requested")
    _run_sql(COMMIT_SQL)
    s = UpdateStatus.objects.get(pk=1)
    assert s.auto_install_commit == "bbbbbbb"
    # Failed (or refused by the soak or branch rules): the next check asks nothing.
    UpdateStatus.objects.filter(pk=1).update(state="failed")
    assert _run_sql(REQUEST_SQL) == []


@pytest.mark.django_db
def test_the_off_statement_clears_the_switch():
    _status(auto_install=True)
    _run_sql(OFF_SQL)
    assert UpdateStatus.objects.get(pk=1).auto_install is False


@pytest.mark.django_db
def test_off_a_test_system_a_waiting_automatic_request_is_cancelled_never_installed():
    """Review F1: asked for just before Make this the production site."""
    _status(auto_install=True, auto_requested=True, state="requested")
    _run_sql(OFF_SQL)
    s = UpdateStatus.objects.get(pk=1)
    assert s.state == "idle" and s.auto_requested is False and s.auto_install is False
    assert "not a test system" in s.message


@pytest.mark.django_db
def test_off_a_test_system_a_persons_request_is_left_alone(admin):
    _status(auto_install=True, auto_requested=False, state="requested", requested_by=admin)
    _run_sql(OFF_SQL)
    assert UpdateStatus.objects.get(pk=1).state == "requested"


@pytest.mark.django_db
@pytest.mark.parametrize("tried", ["bbbbbbb", "bbbbbb", "bbbbbbb1"])
def test_a_tried_release_is_recognized_when_its_short_hash_grows(tried):
    """Review F3: the agent records short hashes, which can gain a character."""
    _status(auto_install=True, state="failed", auto_install_commit=tried)
    assert _run_sql(REQUEST_SQL) == []


@pytest.mark.django_db
def test_bringing_a_scheduled_install_forward_keeps_who_scheduled_it(admin):
    """Review F4: they still get the result email."""
    _status(auto_install=True, state="scheduled", scheduled_for=timezone.now(), requested_by=admin)
    assert _run_sql(REQUEST_SQL) == [("0.97.0",)]
    assert UpdateStatus.objects.get(pk=1).requested_by_id == admin.pk


@pytest.mark.django_db
def test_the_masked_copy_resets_the_switch_on_the_test_box():
    """Review F2: production's attempts never block the test box's install."""
    from core import maskcopy

    _status(auto_install=True, auto_install_commit="bbbbbbb", auto_requested=True)
    masker = maskcopy._Masker.__new__(maskcopy._Masker)
    with connection.cursor() as cursor:
        masker.cursor = cursor
        masker.alias = "default"
        masker.unguarded = lambda table: __import__("contextlib").nullcontext()
        masker.after()
    s = UpdateStatus.objects.get(pk=1)
    assert (s.auto_install, s.auto_install_commit, s.auto_requested) == (False, "", False)


def test_the_agent_wiring():
    """Off every run off a test system, before anything is installed; the
    commit recorded before the refusal branches; the request only right
    after a check; the install path is the ordinary one."""
    off = AGENT.index('if [ "$AUTO_ALLOWED" -eq 0 ]; then')
    assert off < AGENT.index('if [ "$STATE" = "running" ]; then')
    assert off < AGENT.index("UPDATED=0")
    commit = AGENT.index("SET auto_install_commit = latest_commit")
    assert commit < AGENT.index('elif [ "$STATE" = "requested" ] && ! branch_allowed')
    assert commit < AGENT.index('elif [ "$STATE" = "requested" ] && [ "$TRACK" = "main" ]')
    assert "  check\n  auto_install_request\n  publish_offsite_points\nfi" in AGENT
    assert AGENT.count("auto_install_request() {") == 1
    assert AGENT.count("  auto_install_request\n") == 1  # called once, after a check
    fn = _function(AGENT, "auto_install_request")
    assert 'auto_install_allowed "$(env_stage "$APP_DIR/.env")" || return 0' in fn
    assert '[ "$BRANCH" = main ] && [ "$TRACK" = main ] || return 0' in fn


def _lib(snippet: str) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603  # nosec B603
        [BASH, "-c", f"set -euo pipefail\nsource infra/poc/lib.sh\n{snippet}\n"],
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
        cwd=ROOT,
        env=script_env({"PATH": "/usr/bin:/bin"}),
    )


@pytest.mark.parametrize(
    "stage,allowed",
    [("poc", True), ("production", False), ("local", False), ("", False), ("POC", False)],
)
def test_auto_install_allowed_only_on_a_poc_install(stage, allowed):
    assert (_lib(f'auto_install_allowed "{stage}"').returncode == 0) is allowed


def _request(
    tmp_path: Path, env_text: str | None, branch: str, track: str, age: int | None = 3600
) -> bool:
    """Run the agent's auto_install_request with a fake psql; True when it
    sent its UPDATE."""
    app = tmp_path / "app"
    app.mkdir(exist_ok=True)
    if env_text is None:
        (app / ".env").unlink(missing_ok=True)
    else:
        (app / ".env").write_text(env_text)
    sent = tmp_path / "sent"
    sent.write_text("")
    # When the agent first saw the release (0.98.0 review, info: never the
    # commit's own time): the seen file, written that long ago. No commit
    # that can be read: nothing is asked for.
    commit = "0" * 7 + "abc1234def"
    seen = tmp_path / "seen"
    seen.unlink(missing_ok=True)
    if age is not None and age > 0:
        # The script reads the machine's clock, which core/tests/clock.py does
        # not put back in the day's last half hour: read the same one here.
        clock = subprocess.run(  # noqa: S603  # nosec B603
            [BASH, "-c", "date +%s"], capture_output=True, text=True, timeout=600, check=True
        )
        seen.write_text(f"{commit} {int(clock.stdout) - age}\n")
    made = "return 1" if age is None else f"echo {commit}"
    script = f"""
set -euo pipefail
source "{ROOT}/infra/poc/lib.sh"
APP_DIR="{app}"
LOG="{tmp_path}/log"
AUTO_SEEN_FILE="{seen}"
BRANCH="{branch}"; TRACK="{track}"
psql_run() {{ cat >>"{sent}"; echo 0.97.0; }}
update_target() {{ echo v0.97.0; }}
g() {{ {made}; }}
{_function(AGENT, "auto_install_request")}
auto_install_request
"""
    done = subprocess.run(  # noqa: S603  # nosec B603
        [BASH, "-c", script],
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
        env=script_env({"PATH": "/usr/bin:/bin"}),
    )
    assert done.returncode == 0, done.stderr
    return "auto_requested = true" in sent.read_text()


@pytest.mark.parametrize(
    "env_text,asked",
    [
        ("DEPLOYMENT_STAGE=poc\n", True),
        ('DEPLOYMENT_STAGE="poc" # the POC\n', True),
        ("DEPLOYMENT_STAGE=production\n", False),
        # Two lines: the scripts and docker compose could read different ones.
        ("DEPLOYMENT_STAGE=poc\nDEPLOYMENT_STAGE=production\n", False),
        ("DEPLOYMENT_STAGE=\n", False),
        ("ENVIRONMENT=test\n", False),
        (None, False),
    ],
)
def test_the_agent_asks_only_where_the_servers_own_env_says_poc(tmp_path, env_text, asked):
    assert _request(tmp_path, env_text, "main", "main") is asked


@pytest.mark.parametrize(
    "branch,track",
    [
        ("preview", "main"),
        ("claude/integ-0970", "main"),
        ("claude/integ-0970", "claude/integ-0970"),
    ],
)
def test_a_preview_or_another_branch_is_left_alone(tmp_path, branch, track):
    assert _request(tmp_path, "DEPLOYMENT_STAGE=poc\n", branch, track) is False


@pytest.mark.parametrize(
    "age,asked", [(60, False), (14 * 60, False), (15 * 60, True), (None, False)]
)
def test_a_release_is_asked_for_only_after_fifteen_quiet_minutes(tmp_path, age, asked):
    """0.97.0 review BUG-003 (owner: releases under 15 minutes apart install
    as one, the newest): a release tagged less than 15 minutes ago, or whose
    time can't be read, waits for a later check."""
    assert _request(tmp_path, "DEPLOYMENT_STAGE=poc\n", "main", "main", age) is asked


def test_the_quiet_minutes_count_from_when_the_agent_first_saw_the_release(tmp_path):
    """0.98.0 review, info: the commit's own time is set by its author, so a
    backdated release would install at once. The clock starts when the agent
    first sees the commit; a new commit starts it again."""
    seen = tmp_path / "seen"

    def run(commit, now):
        done = _lib(f'first_seen "{commit}" "{now}" "{seen}"')
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()

    assert run("abc1234", 1000) == "1000"
    assert run("abc1234", 5000) == "1000"  # the same release: its first sighting
    assert run("def5678", 6000) == "6000"  # a newer one starts again
    assert run("not-a-commit", 7000) == ""
    assert run("def5678", 100) == "100"  # a clock gone back is not trusted
    fn = _function(AGENT, "auto_install_request")
    assert "--format=%ct" not in fn and "first_seen" in fn
    # A fresh release is not asked for on its first check.
    assert _request(tmp_path, "DEPLOYMENT_STAGE=poc\n", "main", "main", 0) is False


def test_a_newer_release_tried_by_the_install_is_recorded_as_tried():
    """0.97.0 review BUG-001: the agent passes on the release it checked (the
    newest tag then); after the install's own check that release is recorded as tried."""
    block = AGENT.split('elif [ "$STATE" = "requested" ]; then\n  UPDATED=1', 1)[1]
    # Read right after update-portal.sh, before the check fetches again (0.98.0
    # review BUG-006): a tag made meanwhile is not marked tried unseen.
    install = block.index('infra/poc/update-portal.sh" "${UPDATE_ARGS[@]}"')
    tried = block.index(
        'TRIED="$(g rev-parse --short "${INSTALL_COMMIT:-$(update_target)}^{commit}"'
    )
    check = block.index("\n  check\n")
    assert install < tried < check
    after_check = block[check:].split("\nfi\n", 2)
    assert "SET auto_install_commit = :'tried'" in "\n".join(after_check[:2])


def test_switching_off_cancels_a_waiting_automatic_request():
    """0.97.0 review BUG-002: on a test system, a waiting automatic request
    whose switch is now off is cancelled by the agent before anything runs."""
    gate = AGENT.split('if [ "$AUTO_ALLOWED" -eq 0 ]; then', 1)[1].split("\nUPDATED=0", 1)[0]
    other = gate.split("\nelse\n", 1)[1]
    assert "WHERE id = 1 AND auto_requested AND NOT auto_install AND state = 'requested'" in other
    assert AGENT.index("NOT auto_install AND state = 'requested'") < AGENT.index(
        "read -r STATE DUE"
    )


def test_the_automatic_request_is_logged(tmp_path):
    assert _request(tmp_path, "DEPLOYMENT_STAGE=poc\n", "main", "main")
    log = (tmp_path / "log").read_text()
    assert re.search(r"release 0\.97\.0 found: installing it automatically \(test system\)", log)


@pytest.mark.django_db
def test_never_while_viewing_as_a_demo_persona(client, poc, admin):
    """Review F5: like Install now, refused outright while switched (D97)."""
    _status()
    client.force_login(admin)
    with mock.patch("core.demo_mode.switched", return_value=True):
        response = client.post(reverse("system_status"), {"action": "auto_install", "on": "yes"})
    assert response.status_code == 403
    assert UpdateStatus.objects.get(pk=1).auto_install is False


REFRESH = (ROOT / "infra" / "poc" / "refresh-test-copy.sh").read_text()


@pytest.mark.django_db
def test_after_a_refresh_the_test_boxs_switch_is_put_back():
    """Owner 2026-12-11: "I don't want it to turn off". The copy arrives with
    production's row (off, nothing tried); the refresh puts the box's own back."""
    sql = REFRESH[REFRESH.index("UPDATE core_updatestatus SET auto_install = true") :]
    sql = sql[: sql.index("\nSQL\n")].replace(":'commit'", "'bbbbbbb'")
    _status(auto_install=False, auto_install_commit="")
    _run_sql(sql)
    s = UpdateStatus.objects.get(pk=1)
    assert s.auto_install is True and s.auto_install_commit == "bbbbbbb"
    # Release after release: an install leaves the switch on.
    assert _run_sql(REQUEST_SQL) == []  # bbbbbbb already tried
    UpdateStatus.objects.filter(pk=1).update(
        state="succeeded", latest_commit="ccccccc", latest_version="0.97.1"
    )
    assert _run_sql(REQUEST_SQL) == [("0.97.1",)]
    _run_sql(COMMIT_SQL)
    UpdateStatus.objects.filter(pk=1).update(
        state="succeeded", latest_commit="ddddddd", latest_version="0.97.2"
    )
    assert _run_sql(REQUEST_SQL) == [("0.97.2",)]
    assert UpdateStatus.objects.get(pk=1).auto_install is True


def test_a_refresh_that_stops_keeps_the_switch_for_its_re_run():
    """0.97.0 review BUG-004: the box's own values are saved in a root-only
    file before the database is emptied, used by a re-run, and removed only
    once they are back."""
    keep = REFRESH.index('AUTO_KEEP="${AUTO_KEEP_FILE:-/root/.hoa-testcopy-auto-install}"')
    assert keep < REFRESH.index("==> Emptying the database")
    assert "(umask 077; printf" in REFRESH
    reread = REFRESH[REFRESH.index('if [ -f "$AUTO_KEEP" ]; then') :]
    assert reread.index("read -r AUTO_ON AUTO_COMMIT") < reread.index("SELECT auto_install FROM")
    put_back = REFRESH[REFRESH.index("UPDATE core_updatestatus SET auto_install = true") :]
    assert put_back.index('rm -f "$AUTO_KEEP"') < put_back.index("==> Starting the portal")


@pytest.mark.parametrize("days,kept", [(1, True), (6, True), (8, False)])
def test_a_refresh_ignores_settings_saved_more_than_a_week_ago(tmp_path, days, kept):
    """0.98.0 review, info: a saved file from a refresh long past is not
    used again; its date is shown either way."""
    keep = tmp_path / "keep"
    keep.write_text("t abc1234\n")
    old = time.time() - days * 86400
    os.utime(keep, (old, old))
    start = REFRESH.index('AUTO_KEEP="${AUTO_KEEP_FILE:-')
    block = REFRESH[start : REFRESH.index('if [ -f "$AUTO_KEEP" ]; then', start)]
    done = subprocess.run(  # noqa: S603  # nosec B603
        [BASH, "-c", f"set -euo pipefail\nAUTO_KEEP_FILE={keep}\n{block}\n"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env=script_env({"PATH": "/usr/bin:/bin"}),
    )
    assert done.returncode == 0, done.stderr
    assert keep.exists() is kept
    assert ("Ignoring automatic-install settings" in done.stdout) is not kept
