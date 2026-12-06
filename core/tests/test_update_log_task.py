"""Server tasks -> Show the last update log (0.80.0).

The owner's install said "Not installed ... look at the update log", which
only the server could read. The agent now fetches the latest update run,
cleaned on the server (infra/poc/update_log.py), for a page that the board
reads and sysadmins ask for. Covered: the cleaning, the agent's task entry,
who may fetch and read it, the audit (kind only, never the text), expiry,
and the link from System status after a failed install."""

from __future__ import annotations

import datetime
import importlib.util
import re
import shutil
import subprocess  # nosec B404 - runs the repository's own scripts
from pathlib import Path

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import host_tasks
from core.models import HostTask, UpdateStatus

POC = Path("infra/poc")
BASH = shutil.which("bash")
TASKS = (POC / "host-tasks.sh").read_text()

_spec = importlib.util.spec_from_file_location("update_log", POC / "update_log.py")
update_log = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(update_log)

FAKE_LOG = """=== 2026-12-05T10:00:00Z update requested from System status (now or scheduled)
==> Fetching main and the release tags (now at 1111111 on main)
Already at release v0.76.0 (1111111).
=== 2026-12-06T09:14:02Z update requested from System status (now or scheduled)
==> Fetching main and the release tags (now at 189dae11 on main)
==> Updated 189dae11 -> f6d9490c (release v0.78.0):
    f6d9490c 0.78.0: Settings and Server menus
Only documentation changed; the running portal is unaffected.
REASON: docs-only
Mail from pat.example@example.com to the board
remote: https://deploy:hunter2secret@github.example.test/org/repo.git
HOA_OWNER_DB_PASSWORD=supersecret DJANGO_SECRET_KEY: abcdefABCDEF0123456789xyzXYZ0987
token=abcdef0123456789abcdef0123456789 api_key: sk_test_51FictionalOnlyKey000
Authorization: Bearer eyJhbGciOiJIUzI1NiJ9fictional0payload
#5 sha256:4f2e8c1d9a7b6e5f4f2e8c1d9a7b6e5f4f2e8c1d9a7b6e5f4f2e8c1d9a7b6e5f done
Enter the passphrase hunter2 for the kit
colour \x1b[31mred\x1b[0m bell \x07 tab\there
app/migrations/0035_background_run.py
=== 2026-12-06T09:14:06Z update not installed (exit 0, docs-only): running v0.77.0 (189dae11)
"""


# --- The cleaning on the server -----------------------------------------------------------


def _render(tmp_path, text: str) -> str:
    log = tmp_path / "update.log"
    log.write_text(text)
    return update_log.render(log)


def test_only_the_latest_run_is_kept(tmp_path):
    out = _render(tmp_path, FAKE_LOG)
    assert out.startswith("=== 2026-12-06T09:14:02Z update requested")
    assert "v0.76.0" not in out
    assert "REASON: docs-only" in out
    assert out.rstrip().endswith("running v0.77.0 (189dae11)")


def test_without_a_run_marker_the_last_lines_are_kept(tmp_path):
    out = _render(tmp_path, "line one\nline two\n")
    assert out == "line one\nline two"


def test_at_most_200_lines_of_300_characters(tmp_path):
    lines = [f"step {i} " + "x" * 400 for i in range(500)]
    out = _render(tmp_path, "\n".join(lines) + "\n")
    rows = out.splitlines()
    assert len(rows) == 200
    assert rows[0].startswith("step 300 ")  # the last 200 lines of the file
    assert max(len(r) for r in rows) <= 300


def test_secrets_and_personal_data_never_leave_the_server(tmp_path):
    out = _render(tmp_path, FAKE_LOG)
    for secret in (
        "pat.example@example.com",
        "hunter2",
        "deploy:",
        "supersecret",
        "abcdefABCDEF0123456789xyzXYZ0987",
        "abcdef0123456789abcdef0123456789",
        "sk_test_51FictionalOnlyKey000",
        "eyJhbGciOiJIUzI1NiJ9fictional0payload",
        "4f2e8c1d9a7b6e5f4f2e8c1d9a7b6e5f",
    ):
        assert secret not in out, secret
    assert "[hidden]" in out
    # What explains the update stays readable.
    assert "189dae11 -> f6d9490c (release v0.78.0)" in out
    assert "app/migrations/0035_background_run.py" in out
    assert "https://[hidden]@github.example.test/org/repo.git" in out


def test_only_printable_ascii(tmp_path):
    out = _render(tmp_path, FAKE_LOG)
    assert re.fullmatch(r"[\x20-\x7e\n]*", out)
    assert "colour red bell  tab here" in out


def test_a_missing_or_empty_log_says_so(tmp_path):
    assert "no update has run" in update_log.render(tmp_path / "missing.log")
    assert "no update has run" in _render(tmp_path, "\n\n")


def test_the_cleaner_takes_no_input_but_the_path():
    text = (POC / "update_log.py").read_text()
    assert "import subprocess" not in text and "urllib" not in text and "socket" not in text
    assert "argv[1]" in text


# --- The agent's task entry -----------------------------------------------------------------


def test_the_case_entry_is_a_fixed_read_only_command():
    body = TASKS.split("host_task_command() {", 1)[1].split("\n}\n", 1)[0]
    entry = body.split("    update_log)\n", 1)[1].split(";;", 1)[0]
    assert 'TASK_CMD=("$HOST_PYTHON" -I "$APP_DIR/infra/poc/update_log.py" "$HOST_UPDATE_LOG")' in (
        entry
    )
    assert "TASK_FULL_OUTPUT=1" in entry
    for flag in ("TASK_NEEDS_APPROVAL=1", "TASK_SEALED", "TASK_PASS_ID=1", "TASK_PAYLOAD=1"):
        assert flag not in entry
    # The log's path is fixed in the agent, never read from the database.
    assert 'HOST_UPDATE_LOG="${HOA_UPDATE_LOG:-/var/log/hoa-portal-update.log}"' in TASKS
    agent = (POC / "portal-agent.sh").read_text()
    assert "LOG=/var/log/hoa-portal-update.log" in agent


HARNESS = r"""
set -euo pipefail
APP_DIR="$1"
COMPOSE=(docker compose -f docker-compose.yml)
HOST_TASK_LOG="$APP_DIR/tasks.log"
source "$2"
psql_run() {
  local sql
  sql="$(cat)"
  { printf 'ARGS:'; printf ' [%s]' "$@"; printf '\nSQL: %s\n' "$sql"; } >>"$APP_DIR/psql.log"
  case "$sql" in
    *"RETURNING id, kind"*) printf '%s\n' "$CLAIM" ;;
  esac
  return 0
}
process_host_task
"""


@pytest.mark.skipif(BASH is None, reason="bash not installed")
def test_the_agent_stores_the_cleaned_log_whole(tmp_path):
    app = tmp_path / "app"
    (app / "infra" / "poc").mkdir(parents=True)
    shutil.copy(POC / "update_log.py", app / "infra" / "poc" / "update_log.py")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text("#!/usr/bin/env bash\nexit 0\n")
    docker.chmod(0o755)
    log = tmp_path / "hoa-portal-update.log"
    lines = ["=== 2026-12-06T09:14:02Z update requested from System status"]
    lines += [f"step {i}: " + "y" * 250 for i in range(120)]
    lines += ["owner@example.com wrote HOA_OWNER_DB_PASSWORD=supersecret"]
    log.write_text("\n".join(lines) + "\n")
    done = subprocess.run(  # noqa: S603  # nosec B603
        [BASH, "-c", HARNESS, "agent", str(app), str(POC / "host-tasks.sh")],
        capture_output=True,
        text=True,
        timeout=3 * 3600,
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "CLAIM": "7|update_log",
            "HOA_UPDATE_LOG": str(log),
            "HOA_TASK_WORK_ROOT": str(tmp_path / "task-work"),
            "HOA_REBOOT_MARKER": str(tmp_path / "reboot-pending"),
            "HOA_AGENT_KEY": str(tmp_path / "agent-key.pem"),
            "HOA_HOST_PYTHON": shutil.which("python3") or "python3",
        },
    )
    assert done.returncode == 0, done.stderr
    psql = (app / "psql.log").read_text()
    finish = next(line for line in psql.splitlines() if "[state=" in line)
    assert "[state=succeeded]" in finish
    assert "[summary=The last update's log: 122 lines" in finish
    # The whole run, not the usual last 40 lines, each line up to 300 characters.
    assert "step 0: " in psql and "step 119: " in psql
    assert "y" * 250 in psql
    assert "owner@example.com" not in psql and "supersecret" not in psql


# --- The portal ----------------------------------------------------------------------------


@pytest.fixture
def sysadmin():
    return make_member(roles=[Role.SYSADMIN])


@pytest.fixture
def board_member():
    return make_member(board=True, lots=[LotFactory(street_address="9 Log Lane")])


def _agent_alive():
    UpdateStatus.objects.update_or_create(pk=1, defaults={"agent_seen_at": timezone.now()})


def _finished(text="=== run\nREASON: docs-only", *, days_ago=0, state=HostTask.State.SUCCEEDED):
    when = timezone.now() - datetime.timedelta(days=days_ago)
    return HostTask.objects.create(
        kind=HostTask.Kind.UPDATE_LOG,
        state=state,
        requested_at=when,
        started_at=when,
        finished_at=when,
        summary="The last update's log: 2 lines (shown on Show the last update log).",
        output_tail=text,
    )


@pytest.mark.django_db
def test_a_sysadmin_fetches_it_and_the_audit_names_only_the_kind(client, sysadmin):
    _agent_alive()
    client.force_login(sysadmin)
    response = client.post(reverse("server_update_log"))
    assert response.status_code == 302
    task = HostTask.objects.get(kind=HostTask.Kind.UPDATE_LOG)
    assert task.state == HostTask.State.REQUESTED and task.requested_by == sysadmin
    event = AuditEvent.objects.get(action="system.task_requested")
    assert event.metadata == {"kind": "update_log"}


@pytest.mark.django_db
def test_finishing_is_audited_by_kind_never_with_the_text(sysadmin):
    task = _finished("=== run\nsecret words here")
    task.requested_by = sysadmin
    task.save()
    host_tasks.record_finished()
    event = AuditEvent.objects.get(action="system.task_finished")
    assert event.metadata == {"kind": "update_log", "state": "succeeded"}
    assert "secret words" not in str(event.metadata)


@pytest.mark.django_db
def test_the_board_reads_it_but_cannot_fetch_it(client, board_member):
    _finished("=== run\nREASON: docs-only")
    client.force_login(board_member)
    page = client.get(reverse("server_update_log"))
    assert page.status_code == 200
    html = page.content.decode()
    assert "REASON: docs-only" in html and 'data-testid="update-log-copy"' in html
    assert 'data-testid="update-log-fetch"' not in html
    assert client.post(reverse("server_update_log")).status_code == 403
    assert not HostTask.objects.filter(state=HostTask.State.REQUESTED).exists()


@pytest.mark.django_db
@pytest.mark.parametrize("who", ["owner", "arc", "auditor"])
def test_others_cannot_read_or_fetch_it(client, who):
    _finished("=== run\nREASON: docs-only")
    user = {
        "owner": lambda: make_member(lots=[LotFactory(street_address="3 Owner Way")]),
        "arc": lambda: make_member(roles=[Role.ARC_REVIEWER]),
        "auditor": lambda: make_member(roles=[Role.AUDITOR]),
    }[who]()
    client.force_login(user)
    get = client.get(reverse("server_update_log"))
    assert get.status_code in (403, 404)
    assert b"REASON: docs-only" not in get.content
    assert client.post(reverse("server_update_log")).status_code in (403, 404)
    assert HostTask.objects.count() == 1


@pytest.mark.django_db
def test_anonymous_is_sent_to_sign_in(client):
    response = client.get(reverse("server_update_log"))
    assert response.status_code == 302 and "login" in response["Location"]


@pytest.mark.django_db
def test_the_page_shows_the_text_in_a_pre_with_a_copy_button(client, sysadmin):
    _agent_alive()
    _finished("=== run\n<script>alert(1)</script>\nREASON: docs-only")
    client.force_login(sysadmin)
    html = client.get(reverse("server_update_log")).content.decode()
    assert '<pre class="small task-output" id="update-log-text"' in html
    assert 'data-copy="update-log-text"' in html
    assert "&lt;script&gt;" in html and "<script>alert(1)" not in html
    # D117: no path or command on the page.
    for bad in ("/var/log", ".sh", "sudo", "update_log.py"):
        assert bad not in html, bad


@pytest.mark.django_db
def test_the_text_expires(client, sysadmin):
    old = _finished("=== old run", days_ago=host_tasks.UPDATE_LOG_KEEP_DAYS + 1)
    client.force_login(sysadmin)
    # An old one alone shows as cleared, even before the hourly job ran.
    html = client.get(reverse("server_update_log")).content.decode()
    assert "=== old run" not in html and 'data-testid="update-log-expired"' in html
    # A newer one is shown.
    _finished("=== fresh run", days_ago=1)
    assert "=== fresh run" in client.get(reverse("server_update_log")).content.decode()
    # The hourly job clears only the old text; the row stays as the history.
    assert host_tasks.expire_update_logs() == 1
    old.refresh_from_db()
    assert old.output_tail == "" and old.state == HostTask.State.SUCCEEDED
    assert host_tasks.expire_update_logs() == 0


@pytest.mark.django_db
def test_other_tasks_output_is_not_expired():
    when = timezone.now() - datetime.timedelta(days=30)
    other = HostTask.objects.create(
        kind=HostTask.Kind.HEALTH_CHECK,
        state=HostTask.State.SUCCEEDED,
        requested_at=when,
        finished_at=when,
        output_tail="OK Database",
    )
    host_tasks.expire_update_logs()
    other.refresh_from_db()
    assert other.output_tail == "OK Database"


@pytest.mark.django_db
def test_the_expiry_job_is_scheduled_and_named():
    from core import job_health
    from core.tasks import expire_update_logs

    assert expire_update_logs.name == "core.tasks.expire_update_logs"
    assert "expire_update_logs" in job_health.WORDS


@pytest.mark.django_db
def test_history_links_to_the_page_instead_of_repeating_the_text(client, sysadmin):
    _agent_alive()
    _finished("=== run\nREASON: docs-only")
    client.force_login(sysadmin)
    html = client.get(reverse("server_tasks")).content.decode()
    assert "Open the update log" in html and reverse("server_update_log") in html
    assert "REASON: docs-only" not in html
    # Listed under Checks and tests with a link to its page.
    assert "Show the last update log" in html


@pytest.mark.django_db
def test_the_plain_start_button_is_not_how_it_starts_but_still_works(client, sysadmin):
    """Its own page is the way in; a POST of the kind to Server tasks is the
    same request (sysadmin, audited)."""
    _agent_alive()
    client.force_login(sysadmin)
    client.post(reverse("server_tasks"), {"kind": "update_log"})
    assert HostTask.objects.filter(kind="update_log", state="requested").count() == 1


@pytest.mark.django_db
def test_system_status_offers_the_log_after_a_failed_install(client, sysadmin):
    _agent_alive()
    UpdateStatus.objects.filter(pk=1).update(
        state="failed",
        state_changed_at=timezone.now(),
        message=(
            "Not installed: after the update the portal is still running v0.77.0 (189dae11), "
            "not v0.78.0 (f6d9490c). The update found nothing to rebuild."
        ),
    )
    client.force_login(sysadmin)
    html = client.get(reverse("system_status")).content.decode()
    assert 'data-testid="update-log-link"' in html
    assert reverse("server_update_log") in html


@pytest.mark.django_db
def test_no_link_when_the_last_update_succeeded(client, sysadmin):
    _agent_alive()
    UpdateStatus.objects.filter(pk=1).update(state="succeeded", state_changed_at=timezone.now())
    client.force_login(sysadmin)
    html = client.get(reverse("system_status")).content.decode()
    assert 'data-testid="update-log-link"' not in html
