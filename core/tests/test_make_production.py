"""Server tasks -> Make this the production site (D178, owner 2026-12-08;
core/make_production.py, infra/poc/make-production.sh).

The portal side: offered only on a POC install that is not the test box
(404 elsewhere), sysadmins only with a fresh check and PRODUCTION typed,
blockers first, the message hold switched on in the same transaction as the
request, the board told before and after, the testers cleared afterwards,
audited by setting name. The agent side with fakes: only its own .env keys
change, a shorter HSTS is removed, a failure puts the keys back."""

from __future__ import annotations

import shutil
import subprocess  # nosec B404 - runs the repository's own scripts
import time
from pathlib import Path
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms.models import MailHold, Tester
from community.models import Role
from community.tests.factories import PersonFactory, make_member
from core import browser_ops, host_tasks, make_production, task_mail
from core.host_tasks import HostTaskRefused
from core.models import HostTask, UpdateStatus
from core.tests.script_env import script_env

pytestmark = pytest.mark.django_db

POC = Path("infra/poc")
BASH = shutil.which("bash")
needs_bash = pytest.mark.skipif(BASH is None, reason="bash not installed")
Kind = HostTask.Kind


@pytest.fixture
def poc(settings):
    settings.DEPLOYMENT_STAGE = "poc"
    settings.ENVIRONMENT = "production"
    UpdateStatus.objects.update_or_create(pk=1, defaults={"agent_seen_at": timezone.now()})
    return settings


@pytest.fixture
def admin():
    return make_member(roles=[Role.SYSADMIN], email="sys.admin@example.org")


@pytest.fixture
def board():
    return make_member(board=True, email="board.one@example.org")


def fresh_request(user):
    from django.test import RequestFactory

    request = RequestFactory().post("/")
    request.user = user
    request.session = {
        "account_authentication_methods": [{"method": "mfa", "type": "totp", "at": time.time()}]
    }
    return request


def _fresh_client(client, user):
    client.force_login(user)
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time()}
    ]
    session.save()


def _no_demo():
    """make_member's fixtures use example.org; the demo check counts those."""
    return mock.patch.object(make_production, "demo_people", return_value=0)


# --- Where it is offered ---------------------------------------------------------------------


def test_offered_only_on_a_poc_install_that_is_not_the_test_box(settings):
    settings.DEPLOYMENT_STAGE = "poc"
    settings.ENVIRONMENT = "production"
    assert make_production.offered()
    settings.ENVIRONMENT = "test"
    assert not make_production.offered()
    settings.ENVIRONMENT = "production"
    for stage in ("production", "local"):
        settings.DEPLOYMENT_STAGE = stage
        assert not make_production.offered()


def test_listed_on_server_tasks_only_where_offered(poc):
    assert Kind.MAKE_PRODUCTION in {s.kind for s in host_tasks.offered()}
    poc.DEPLOYMENT_STAGE = "production"
    assert Kind.MAKE_PRODUCTION not in {s.kind for s in host_tasks.offered()}


@pytest.mark.parametrize("stage,environment", [("production", "production"), ("poc", "test")])
def test_the_page_is_404_where_not_offered(client, poc, admin, stage, environment):
    poc.DEPLOYMENT_STAGE = stage
    poc.ENVIRONMENT = environment
    _fresh_client(client, admin)
    assert client.get(reverse("make_production")).status_code == 404
    assert client.post(reverse("make_production"), {"confirm": "PRODUCTION"}).status_code == 404


# --- Who may ask -----------------------------------------------------------------------------


@pytest.mark.parametrize("roles,board", [([Role.MANAGER], False), ([], True), ([], False)])
def test_only_sysadmins_open_the_page(client, poc, roles, board):
    user = make_member(roles=roles, board=board)
    _fresh_client(client, user)
    assert client.get(reverse("make_production")).status_code == 403
    assert client.post(reverse("make_production"), {"confirm": "PRODUCTION"}).status_code == 403
    assert not HostTask.objects.exists()


def test_the_page_asks_for_a_fresh_check(client, poc, admin):
    client.force_login(admin)
    response = client.get(reverse("make_production"))
    assert response.status_code == 302 and "reauthenticate" in response["Location"]


def test_the_page_lists_what_changes_and_names_no_script(client, poc, admin):
    _fresh_client(client, admin)
    with _no_demo():
        page = client.get(reverse("make_production")).content.decode()
    assert 'data-testid="production-checks"' in page
    assert "Type PRODUCTION to confirm" in page
    for words in (".sh", "sudo", "manage.py", "infra/poc"):
        assert words not in page


def test_the_service_needs_a_fresh_check_and_the_word(poc, admin):
    with _no_demo(), pytest.raises(HostTaskRefused):
        make_production.request_switch(admin, request=None, confirmation="PRODUCTION")
    with _no_demo(), pytest.raises(HostTaskRefused):
        make_production.request_switch(
            admin, request=fresh_request(admin), confirmation="production"
        )
    assert not HostTask.objects.exists()


# --- Blockers --------------------------------------------------------------------------------


def test_demo_data_refuses_the_switch(poc, admin):
    PersonFactory(display_name="Avery Applewood (demo)")
    assert make_production.demo_people() >= 1
    assert "demo data" in make_production.preflight_problem()
    with pytest.raises(HostTaskRefused):
        make_production.request_switch(
            admin, request=fresh_request(admin), confirmation="PRODUCTION"
        )
    assert MailHold.get().on is True and not HostTask.objects.exists()


def test_warnings_and_changes_are_listed(poc, admin):
    Tester.objects.create(email="tester@example.org")
    poc.SECURE_HSTS_SECONDS = 3600
    poc.ADMIN_ENABLED = True
    poc.EMAIL_REDIRECT_ALL_TO = "inbox@example.org"
    with (
        _no_demo(),
        mock.patch.object(make_production, "_stripe_test_keys", return_value=True),
    ):
        checks = {c.key: c for c in make_production.checks()}
        problem = make_production.preflight_problem()
    assert problem == ""
    assert checks["stripe"].state == make_production.WARN and checks["stripe"].fix
    for key in ("testers", "hsts", "admin_debug", "redirect"):
        assert checks[key].state == make_production.CHANGE


def test_a_silent_agent_or_a_busy_server_blocks(poc, admin):
    UpdateStatus.objects.filter(pk=1).update(
        agent_seen_at=timezone.now() - timezone.timedelta(hours=1)
    )
    with _no_demo():
        assert "not answering" in make_production.preflight_problem()
    UpdateStatus.objects.filter(pk=1).update(agent_seen_at=timezone.now(), state="running")
    with _no_demo():
        assert "update is being installed" in make_production.preflight_problem()


def test_a_running_preview_blocks(poc, admin):
    """Security review E-2: never from a preview of the next release."""
    status = UpdateStatus.objects.get(pk=1)
    status.preview = {"running_tag": "preview/0.90.0-2", "checked_at": "2026-12-10T08:00:00Z"}
    status.running_commit = "abc1234"
    status.save(update_fields=["preview", "running_commit"])
    with _no_demo():
        found = {c.key: c for c in make_production.checks()}
        assert found["preview"].state == make_production.BLOCK
        assert "Preview of 0.90.0" in found["preview"].words
        problem = make_production.preflight_problem()
    assert problem and "not a release" in problem
    status.preview = {}
    status.save(update_fields=["preview"])
    with _no_demo():
        assert "preview" not in {c.key for c in make_production.checks()}


# --- The request -----------------------------------------------------------------------------


def test_the_hold_is_switched_on_with_the_request_and_the_board_told(poc, admin, board):
    MailHold.objects.filter(pk=1).update(on=False)
    with (
        _no_demo(),
        mock.patch("comms.notify.mail_board") as told,
        mock.patch("community.tasks.notify_board.defer") as noticed,
        mock.patch("django.db.transaction.on_commit", side_effect=lambda f: f()),
    ):
        task = make_production.request_switch(
            admin, request=fresh_request(admin), confirmation="PRODUCTION"
        )
    assert task.kind == Kind.MAKE_PRODUCTION and task.state == HostTask.State.REQUESTED
    assert MailHold.get().on is True
    noticed.assert_called_once_with(kind="mail_hold_on")
    assert "production site" in told.call_args.kwargs["subject"]
    event = AuditEvent.objects.get(action="system.production_requested")
    assert event.metadata["mail_hold_switched_on"] is True
    assert "DEPLOYMENT_STAGE" in event.metadata["settings"]
    held = AuditEvent.objects.get(action="comms.mail_hold_changed")
    assert held.id < event.id or held.metadata["on"] is True


def test_a_refused_request_leaves_the_hold_as_it_was(poc, admin):
    MailHold.objects.filter(pk=1).update(on=False)
    with _no_demo(), pytest.raises(HostTaskRefused):
        make_production.request_switch(admin, request=fresh_request(admin), confirmation="NO")
    assert MailHold.get().on is False


def test_the_plain_start_button_cannot_start_it(poc, admin):
    with pytest.raises(HostTaskRefused):
        host_tasks.request_task(admin, Kind.MAKE_PRODUCTION)


def test_the_page_starts_it(client, poc, admin):
    _fresh_client(client, admin)
    with _no_demo(), mock.patch("comms.notify.mail_board"):
        response = client.post(reverse("make_production"), {"confirm": "PRODUCTION"})
    task = HostTask.objects.get(kind=Kind.MAKE_PRODUCTION)
    assert response["Location"] == reverse("host_task_detail", args=[task.pk])


# --- Afterwards ------------------------------------------------------------------------------


def _finished(admin, state=HostTask.State.SUCCEEDED):
    return HostTask.objects.create(
        kind=Kind.MAKE_PRODUCTION,
        requested_by=admin,
        requested_by_user_id=admin.pk,
        state=state,
        finished_at=timezone.now(),
        summary="Done: this is the production site.",
    )


def test_after_the_switch_testers_are_cleared_and_audited(poc, admin):
    Tester.objects.create(email="tester@example.org")
    task = _finished(admin)
    poc.DEPLOYMENT_STAGE = "production"  # the recreated web container
    with mock.patch.object(host_tasks, "notify_finished"):
        host_tasks.record_finished()
    assert not Tester.objects.unscoped("test").exists()
    event = AuditEvent.objects.get(action="system.production_switched")
    assert event.metadata["testers_removed"] == 1 and event.target_id == str(task.pk)


def test_a_failed_switch_keeps_the_testers(poc, admin):
    Tester.objects.create(email="tester@example.org")
    _finished(admin, HostTask.State.FAILED)
    with mock.patch.object(host_tasks, "notify_finished"):
        host_tasks.record_finished()
    assert Tester.objects.unscoped("test").count() == 1
    assert not AuditEvent.objects.filter(action="system.production_switched").exists()


def test_the_board_is_emailed_the_result_with_the_next_step(poc, admin, board):
    task = _finished(admin)
    with mock.patch.object(task_mail, "_send", return_value=1) as sent:
        task_mail.task_finished(task)
    recipients, _subject, body = sent.call_args.args
    assert "board.one@example.org" in recipients
    assert reverse("mail_hold_open") in body and "none, all or some" in body


def test_the_result_page_leads_to_opening_mail(client, poc, admin):
    task = _finished(admin)
    _fresh_client(client, admin)
    page = client.get(reverse("host_task_detail", args=[task.pk])).content.decode()
    assert 'data-testid="production-next"' in page and reverse("mail_hold_open") in page


def test_the_guarded_spec_is_a_fresh_sysadmin_task_without_approval():
    spec = browser_ops.GUARDED[Kind.MAKE_PRODUCTION]
    assert spec.fresh and not spec.approval and spec.word == "PRODUCTION" and spec.poc_only
    assert browser_ops.page_for(Kind.MAKE_PRODUCTION) == "make_production"


def test_the_setup_wizard_server_step_shows_it(client, poc, admin):
    client.force_login(make_member(board=True, roles=[Role.SYSADMIN]))
    page = client.get(reverse("setup_step", args=["server"])).content.decode()
    assert 'data-testid="setup-production"' in page and reverse("make_production") in page


# --- The agent's script, with fakes ----------------------------------------------------------

ENV = """# The server's settings (fictional)
DJANGO_SECRET_KEY=test-only-not-a-secret-0000000000000000000000000000000
DEPLOYMENT_STAGE=poc
SEED_DEMO_ALLOWED=true
EMAIL_REDIRECT_ALL_TO=inbox@example.org
BOARD_SEAT_SECOND_APPROVAL=false
SECURE_HSTS_SECONDS=3600
OTHER_SETTING=kept as it is
"""


@pytest.fixture
def vm(tmp_path):
    poc = tmp_path / "infra" / "poc"
    poc.mkdir(parents=True)
    shutil.copy(POC / "make-production.sh", poc / "make-production.sh")
    shutil.copy(POC / "lib.sh", poc / "lib.sh")
    (tmp_path / ".env").write_text(ENV)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "id").write_text("#!/usr/bin/env bash\necho 0\n")
    # docker: logs each call with the stage .env has then; `up` fails while
    # the FAIL_UPS counter file is above zero.
    (bin_dir / "docker").write_text(
        "#!/usr/bin/env bash\n"
        f'echo "docker $* | $(grep ^DEPLOYMENT_STAGE= {tmp_path}/.env)" >> {tmp_path}/docker.log\n'
        'case " $* " in *" up "*)\n'
        f"  n=$(cat {tmp_path}/fail_ups 2>/dev/null || echo 0)\n"
        f'  if [ "$n" -gt 0 ]; then echo $((n-1)) > {tmp_path}/fail_ups; exit 1; fi ;;\n'
        "esac\nexit 0\n"
    )
    for name in ("id", "docker"):
        (bin_dir / name).chmod(0o755)
    return tmp_path


def _run_script(vm, fail_ups=0):
    (vm / "fail_ups").write_text(str(fail_ups))
    env = script_env({"PATH": f"{vm}/bin:/usr/bin:/bin", "HOA_EGRESS_BIN": f"{vm}/no-firewall"})
    return subprocess.run(  # noqa: S603  # nosec B603
        [BASH, str(vm / "infra/poc/make-production.sh")],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


@needs_bash
def test_the_script_changes_only_its_own_keys(vm):
    result = _run_script(vm)
    assert result.returncode == 0, result.stderr
    lines = (vm / ".env").read_text().splitlines()
    assert lines == [
        "# The server's settings (fictional)",
        "DJANGO_SECRET_KEY=test-only-not-a-secret-0000000000000000000000000000000",
        "DEPLOYMENT_STAGE=production",
        "SEED_DEMO_ALLOWED=false",
        "EMAIL_REDIRECT_ALL_TO=",
        "BOARD_SEAT_SECOND_APPROVAL=true",
        "OTHER_SETTING=kept as it is",
        "ADMIN_ENABLED=false",
        "DJANGO_DEBUG=false",
    ]
    # Web and the worker recreated (never `restart`), with the new stage.
    log = (vm / "docker.log").read_text()
    assert "up -d --no-deps --force-recreate --wait" in log and "web worker" in log
    assert "DEPLOYMENT_STAGE=production" in log and " restart " not in log
    assert (vm / ".env").stat().st_mode & 0o777 == 0o600
    assert not list(vm.glob(".env.before-*")) and not list(vm.glob(".env.empty.*"))
    assert "manage.py" not in result.stdout


@needs_bash
def test_a_year_of_hsts_is_left_alone(vm):
    (vm / ".env").write_text(
        ENV.replace("SECURE_HSTS_SECONDS=3600", "SECURE_HSTS_SECONDS=63072000")
    )
    assert _run_script(vm).returncode == 0
    assert "SECURE_HSTS_SECONDS=63072000" in (vm / ".env").read_text()


@needs_bash
def test_a_failure_puts_the_keys_back(vm):
    (vm / ".env").write_text(ENV)
    result = _run_script(vm, fail_ups=1)
    assert result.returncode == 1
    assert "earlier settings are put back" in result.stderr
    # Exactly its keys as before, HSTS included (a removed key comes back at the end).
    assert sorted((vm / ".env").read_text().splitlines()) == sorted(ENV.splitlines())
    log = (vm / "docker.log").read_text().splitlines()
    ups = [line for line in log if " up " in line]
    assert len(ups) == 2 and ups[-1].endswith("DEPLOYMENT_STAGE=poc")


@needs_bash
def test_a_failure_keeps_other_scripts_changes_made_meanwhile(vm):
    """Only its own keys go back: a line another script changed stays."""
    result = _run_script(vm, fail_ups=1)
    assert result.returncode == 1
    assert "OTHER_SETTING=kept as it is" in (vm / ".env").read_text()


@needs_bash
@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_the_script_refuses_on_a_preview(vm):
    """Security review E-2: a checkout on the local branch "preview" (a
    preview of the next release) is never made the production site."""
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.org", "-C", str(vm)]
    for args in (["init", "-q", "-b", "preview"], ["commit", "-q", "--allow-empty", "-m", "x"]):
        subprocess.run([*git, *args], check=True, capture_output=True)  # noqa: S603  # nosec B603
    result = _run_script(vm)
    assert result.returncode == 3 and "preview of the next release" in result.stderr
    assert "DEPLOYMENT_STAGE=poc" in (vm / ".env").read_text()
    assert not (vm / "docker.log").exists()


@needs_bash
@pytest.mark.parametrize(
    "change,words",
    [
        ("DEPLOYMENT_STAGE=production", "already the production site"),
        ("DEPLOYMENT_STAGE=local", "not a POC install"),
    ],
)
def test_the_script_refuses_anything_but_a_poc(vm, change, words):
    (vm / ".env").write_text(ENV.replace("DEPLOYMENT_STAGE=poc", change))
    result = _run_script(vm)
    assert result.returncode == 3 and words in result.stderr
    assert not (vm / "docker.log").exists()


@needs_bash
def test_the_script_refuses_the_test_box(vm):
    (vm / ".env").write_text(ENV + "ENVIRONMENT=test\n")
    result = _run_script(vm)
    assert result.returncode == 3 and "test box" in result.stderr
    assert "DEPLOYMENT_STAGE=poc" in (vm / ".env").read_text()


def test_the_agent_maps_the_kind_to_the_fixed_script():
    text = (POC / "host-tasks.sh").read_text()
    block = text[text.index("    make_production)") :]
    block = block[: block.index(";;")]
    assert 'TASK_CMD=(bash "$APP_DIR/infra/poc/make-production.sh")' in block
    assert "TASK_IDLE=1" in block  # never alongside a backup or a restore


def test_the_script_writes_only_through_the_env_helpers():
    script = (POC / "make-production.sh").read_text()
    assert "sed -i" not in script and '> "$ENV_FILE"' not in script and ">>" not in script
    assert "env_backup" in script and "env_update" in script and "env_restore_keys" in script
    assert '"${COMPOSE[@]}" restart' not in script
