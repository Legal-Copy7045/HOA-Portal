"""Catch-up 0.179.4 (part 36), server scripts and Cloudflare: the points of the CodeRabbit
sweep still open (#391, #392). Scripts run with stand-ins for the system commands; nothing
here touches the machine. Fictional data only."""

from __future__ import annotations

import datetime
import io
import json
import re
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest
from django.core.management import CommandError, call_command
from django.db import connection
from django.utils import timezone

from community.tests.factories import make_member
from core import testcopy
from core.models import HostTask
from core.tests.test_cloudflare_cutover import FakeZone, _rollback, cf_apply, cutover

ROOT = Path(__file__).resolve().parents[2]
POC = ROOT / "infra" / "poc"
BASH = shutil.which("bash")


def _bash(script: str, *args, **env):
    return subprocess.run(  # noqa: S603  # nosec B603
        [BASH, "-c", script, "bash", *map(str, args)],
        env={"PATH": "/usr/bin:/bin", **env},
        capture_output=True,
        text=True,
        timeout=60,
    )


def _function(script: str, name: str) -> str:
    text = (POC / script).read_text()
    found = re.search(rf"^{name}\(\) \{{\n.*?^\}}$", text, re.M | re.S)
    assert found, name
    return found.group(0) + "\n"


# --- .env: two scripts at once ---------------------------------------------------------------


def test_two_scripts_changing_env_at_once_keep_each_others_keys(tmp_path):
    env = tmp_path / ".env"
    env.write_text("KEPT=1\n")
    done = _bash(
        """source "$1"
one() { for i in 1 2 3 4 5 6 7 8; do env_update "$2" "$1$i" "v$i" || return 1; done; }
one A "$2" & a=$!; one B "$2" & b=$!; wait $a && wait $b""",
        POC / "lib.sh",
        env,
    )
    assert done.returncode == 0, done.stderr
    lines = env.read_text().splitlines()
    assert sorted(lines) == sorted(["KEPT=1", *[f"{k}{i}=v{i}" for k in "AB" for i in range(1, 9)]])


def test_two_scripts_never_make_two_secrets(tmp_path):
    """What the first one sealed with its value could not be opened with a second."""
    env = tmp_path / ".env"
    env.write_text("KEPT=1\n")
    done = _bash(
        """source "$1"
openssl() { sleep 0.5; command openssl "$@"; }
make() { env_ensure_secret "$1" CREDENTIALS_KEK >/dev/null && env_get "$1" CREDENTIALS_KEK; }
make "$2" & a=$!; make "$2" & b=$!; wait $a && wait $b""",
        POC / "lib.sh",
        env,
    )
    assert done.returncode == 0, done.stderr
    assert len(done.stdout.split()) == 2 and len(set(done.stdout.split())) == 1


def test_a_settings_file_another_script_holds_is_left_alone(tmp_path):
    env = tmp_path / ".env"
    env.write_text("KEPT=1\n")
    done = _bash(
        """source "$1"; f="$(root_lock_file settings "$(dirname "$2")")"; exec 9<"$f"; flock -n 9
env_update "$2" NEW 1 9<&-""",
        POC / "lib.sh",
        env,
        ENV_LOCK_SECONDS="1",
    )
    assert done.returncode == 1 and "Nothing was changed" in done.stderr
    assert env.read_text() == "KEPT=1\n"


# --- Containers made again keep their version; keys never on a command line -------------------


@pytest.mark.parametrize("says,want", [("abc1234", "abc1234"), ("", ""), ("dev", "")])
def test_a_recreated_portal_keeps_the_version_it_ran(tmp_path, says, want):
    done = _bash(
        """source "$1"; APP_DIR="$2"; COMPOSE=(stand_in)
stand_in() { echo "$SAYS"; }
keep_running_version; echo "[${APP_VERSION:-}]\"""",
        POC / "lib.sh",
        tmp_path,
        SAYS=says,
    )
    assert done.stdout.strip() == f"[{want}]", done.stderr
    for script in ("server-secrets.sh", "make-production.sh", "set-portal-address.sh"):
        text = (POC / script).read_text()
        assert text.index("keep_running_version") < text.index("--force-recreate")
    for script in ("set-ses.sh", "set-smtp2go.sh"):
        assert "restart() {\n  keep_running_version\n" in (POC / script).read_text()


def test_earlier_secret_keys_are_kept_without_another_program_seeing_one(tmp_path):
    body = _function("server-secrets.sh", "history_add")
    assert "grep" not in body
    done = _bash(
        f"""set -euo pipefail
STATE_DIR="$1"; HISTORY="$1/history"
{body}
for k in one two three two four five six; do history_add "$k"; done; cat "$HISTORY\"""",
        tmp_path,
    )
    assert done.stdout.split() == ["three", "two", "four", "five", "six"], done.stderr
    assert re.search(r"\( umask 077; \{ while", body)  # never readable by others, not for a moment


# --- One update at a time; a canceled one is not installed -----------------------------------


def test_a_second_update_is_refused_while_one_runs(tmp_path):
    (tmp_path / ".git").mkdir()
    text = (POC / "update-portal.sh").read_text()
    part = re.search(r"^update_lock=.*?\n(?=\n)", text, re.M | re.S).group(0)
    script = f'source "{POC / "lib.sh"}"\n'
    script += 'APP_DIR="$1"; stop() { echo "$2"; exit "$1"; }\n' + part
    script += 'echo on; "${@:2}"; exit $?'
    done = _bash(script, tmp_path, BASH, "-c", script, "bash", tmp_path)
    assert done.stdout.split() == ["on", "update-running"] and done.returncode == 16
    assert _bash(script, tmp_path).stdout.split() == ["on"]
    words = _bash('source "$1"; update_reason_message 16 update-running v1 v2', POC / "lib.sh")
    assert "another update" in words.stdout, words.stderr


@pytest.mark.parametrize("answer,code", [("1", 0), ("", 1)])
def test_the_agent_installs_only_a_request_that_still_stands(answer, code):
    done = _bash(
        _function("portal-agent.sh", "claim_update")
        + 'psql_run() { cat >&2; echo "$ANSWER"; }\nclaim_update',
        ANSWER=answer,
    )
    assert done.returncode == code
    assert "WHERE id = 1 AND state = 'requested' RETURNING id" in done.stderr


def test_the_start_script_changes_env_only_under_its_lock():
    text = (POC / "start-portal.sh").read_text()
    assert not re.search(r"sed -i.*\.env", text)
    assert "env_update .env DOCUMENT_REQUIRE_CLEAN_SCAN true" in text


# --- A task's result after its database was replaced ------------------------------------------


def _finish(task_id: int, kind: str, at) -> None:
    """The script's own SQL, with its psql variables filled in."""
    body = _function("host-tasks.sh", "host_task_finish_restore")
    sql = body.split("<<'SQL'", 1)[1].split("\n", 2)[2].rsplit("\nSQL", 1)[0]
    values = {
        "id": str(task_id),
        "kind": kind,
        "state": "succeeded",
        "summary": "Done.",
        "tail": "",
        "backup": "",
        "by": "",
        "at": at.isoformat(),
        "started": at.isoformat(),
    }
    sql = re.sub(r":'([a-z]+)'", lambda m: f"'{values[m.group(1)]}'", sql)
    with connection.cursor() as cur:
        cur.execute(sql)


@pytest.mark.django_db
def test_a_refresh_whose_row_went_with_its_database_is_recorded():
    at = timezone.now() - datetime.timedelta(minutes=5)
    top = HostTask.objects.create(kind="run_backup", requested_at=at, state="succeeded").pk
    _finish(top + 5, "refresh_test_copy", at)
    row = HostTask.objects.get(pk=top + 5)
    assert (row.kind, row.state, row.requested_by) == ("refresh_test_copy", "succeeded", None)
    assert HostTask.objects.create(kind="run_backup", requested_at=at).pk > top + 5


@pytest.mark.django_db
def test_another_tasks_record_of_the_same_number_stays():
    now = timezone.now()
    old = HostTask.objects.create(
        kind="harden_host", requested_at=now - datetime.timedelta(days=90), state="failed"
    )
    _finish(old.pk, "restore_backup", now)
    old.refresh_from_db()
    assert (old.kind, old.state) == ("harden_host", "failed")
    assert HostTask.objects.filter(kind="restore_backup", state="succeeded").count() == 1
    # The same task's own row, back in the backup as running, is brought up to date and
    # keeps who asked for it.
    who = make_member(board=True)
    HostTask.objects.filter(pk=old.pk).update(requested_by=who, requested_by_user_id=who.pk)
    _finish(old.pk, "harden_host", old.requested_at)
    old.refresh_from_db()
    assert old.state == "succeeded" and HostTask.objects.count() == 2
    assert old.requested_by == who and old.requested_by_user_id == who.pk


# --- The masked copy ---------------------------------------------------------------------------


class _Slow(io.BytesIO):
    """A pipe: hands over a few bytes at a time."""

    def read(self, size=-1):
        return super().read(min(size, 7) if size and size > 0 else size)


@pytest.mark.parametrize("size", [1, 20, 21, 1000])
def test_a_whole_dump_loses_only_its_end_mark(size):
    data = bytes(i % 251 for i in range(size))
    whole = testcopy.WholeDump(_Slow(data + testcopy.END_MARK))
    out = b""
    while part := whole.read(64):
        out += part
    assert out == data
    exact = testcopy.WholeDump(_Slow(b"x" * 128 + testcopy.END_MARK))
    assert [len(exact.read(64)) for _ in range(3)] == [64, 64, 0]


@pytest.mark.parametrize("sent", [b"", b"half a dump", testcopy.END_MARK, testcopy.END_MARK[:-1]])
def test_a_dump_that_was_cut_short_is_refused(sent):
    whole = testcopy.WholeDump(_Slow(sent))
    with pytest.raises(testcopy.CopyError, match="not whole"):
        while whole.read(8):
            pass


def test_the_script_and_the_sealer_agree_on_the_end_mark():
    assert f"printf '{testcopy.END_MARK.decode()}'" in (POC / "send-test-copy.sh").read_text()


@pytest.mark.parametrize("rc,drops,want", [(0, 1, 0), (0, 9, 1), (5, 1, 5), (5, 9, 5)])
def test_a_temporary_database_that_stays_is_never_reported_gone(tmp_path, rc, drops, want):
    done = _bash(
        _function("send-test-copy.sh", "finish")
        + """drop_copy() { echo x >>"$TRIES"; [ "$(wc -l <"$TRIES")" -gt "$DROPS" ]; }
COPY_DB=hoa_maskcopy_test
(exit "$RC"); finish""",
        TRIES=str(tmp_path / "tries"),
        RC=str(rc),
        DROPS=str(drops),
        DROP_RETRY_SECONDS="0",
    )
    assert done.returncode == want, done.stderr
    assert ("may hold real records" in done.stderr) is (drops == 9)


# --- Disaster recovery test --------------------------------------------------------------------


@pytest.mark.parametrize("docker,code", [("exit 1", 1), ("echo abc", 1), ("exit 0", 0)])
def test_a_docker_that_does_not_answer_has_not_removed_the_copy(docker, code):
    done = _bash(
        _function("dr-test.sh", "dr_teardown")
        + f"docker() {{ ( {docker} ); }}; egress_firewall_refresh() {{ :; }}\n"
        "DR_PROJECT=x; SCRATCH=(true); dr_teardown"
    )
    assert done.returncode == code


@pytest.mark.parametrize("takes,code", [("true", 0), ("false", 1)])
def test_a_passed_test_the_portal_did_not_record_is_not_passed(tmp_path, takes, code):
    (tmp_path / "checks").write_text("")
    done = _bash(
        _function("dr-test.sh", "finish")
        + """dr_teardown() { :; }; check() { :; }; result_json() { echo '{}'; }
CHECKS="$1/checks"; LIVE=("$TAKES"); LOCKED=1; OUTCOME=passed; FAILED_STEP=""; REASON=""
STAMP=2026-01-02T0304Z; T0=1; T1=2; DR_TARGET_SECONDS=9; DL=""; TASK_ID=1; TORN=""
finish""",
        tmp_path,
        TAKES=takes,
    )
    assert done.returncode == code, done.stderr
    assert ("did not take the result" in done.stderr) is (code == 1)


# --- Off-site settings, test email, private terms -----------------------------------------------


@pytest.mark.django_db
def test_the_portal_says_whether_its_own_page_holds_the_bucket(monkeypatch, capsys):
    from types import SimpleNamespace

    from core import credentials

    monkeypatch.setattr(credentials, "state", lambda: SimpleNamespace(values={}))
    with pytest.raises(SystemExit):
        call_command("offsite_configured", "--saved-in-portal")
    held = SimpleNamespace(values={"BACKUP_S3_BUCKET": SimpleNamespace(value="lakeview-copies")})
    monkeypatch.setattr(credentials, "state", lambda: held)
    out = io.StringIO()
    call_command("offsite_configured", "--saved-in-portal", stdout=out)
    assert out.getvalue().strip() == "lakeview-copies"


def test_keys_typed_for_a_bucket_the_portal_overrides_are_never_saved(tmp_path):
    from core.tests.test_server_scripts_fail_safe import _app, _program, _run

    poc = _app(tmp_path, "setup-offsite-backups.sh", env="S3_BUCKET=files\n")
    _program(
        tmp_path / "bin",
        "docker",
        'case " $* " in *--saved-in-portal*) echo lakeview-copies ;; esac\nexit 0',
    )
    done = _run(
        poc / "setup-offsite-backups.sh",
        stdin=f"{'a' * 32}\nnew-bucket\ntest-new-id\ntest-new-value\n",
        PATH=f"{tmp_path}/bin:/usr/bin:/bin",
    )
    assert done.returncode == 1 and "Keys and connections (lakeview-copies)" in done.stderr
    assert "BACKUP_S3" not in (tmp_path / ".env").read_text()


@pytest.mark.django_db
def test_a_held_test_email_is_not_called_sent(monkeypatch, mailoutbox):
    call_command("sendtestemail", "casey@example.com")
    assert len(mailoutbox) == 1
    monkeypatch.setattr(
        "django.core.mail.backends.locmem.EmailBackend.send_messages", lambda self, messages: 0
    )
    with pytest.raises(CommandError, match="held this email back"):
        call_command("sendtestemail", "casey@example.com")


def test_a_private_term_that_cannot_be_read_fails_the_guard(monkeypatch):
    from core.tests.test_privacy_guard import guard

    monkeypatch.setenv("PRIVACY_DENYLIST", "# note\nLakeview\n\n(unclosed\nHillcrest\n[z-a]\n")
    assert guard.broken_terms() == [2, 4]
    monkeypatch.setenv("PRIVACY_DENYLIST", "Lakeview\n")
    assert guard.broken_terms() == []
    for script in ("nightly_walk.py", "full_check.py"):
        text = (ROOT / ".github" / "scripts" / script).read_text()
        assert "privacy_guard.broken_terms()" in text
    assert (
        "problems = len(broken_terms())"
        in (ROOT / ".github" / "scripts" / "privacy_guard.py").read_text()
    )


# --- Cloudflare --------------------------------------------------------------------------------


@pytest.fixture
def token(monkeypatch):
    from core.tests.test_cloudflare_edge import TOKEN

    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", TOKEN)


def test_a_rollback_leaves_other_services_routes_as_they_are_now(token, tmp_path):
    fake, rb = FakeZone(), tmp_path / "rb.json"
    assert cutover(fake, "--apply", rollback=rb) == 0
    added = {"hostname": "notes.example.org", "service": "http://notes:80"}
    fake.config["ingress"].insert(-1, added)
    assert _rollback(fake, rb) == 0
    hosts = [r.get("hostname") for r in fake.config["ingress"]]
    assert hosts == ["dev.example.org", "notes.example.org", None]


def test_a_rollback_keeps_the_saved_order():
    """The first rule that matches is used, so one that came first comes first again."""
    path_only = {"path": "/status", "service": "http://status:80"}
    portal = {"hostname": "example.org", "service": "http://old:80"}
    wild = {"hostname": "*.example.org", "service": "http://wild:80"}
    end = {"service": "http_status:404"}
    new = {"hostname": "notes.example.org", "service": "http://notes:80"}
    moved = [portal | {"service": "http://web:8000"}, path_only, wild | {"service": "x"}, new, end]
    got = cf_apply._rollback_ingress(
        {"ingress": [path_only, wild, portal, end]}, {"ingress": moved}, {"example.org"}
    )
    assert got["ingress"] == [path_only, wild | {"service": "x"}, new, portal, end]
    # A new route put before a wildcard is not taken over by it, nor is the portal's.
    got = cf_apply._rollback_ingress(
        {"ingress": [portal, wild, end]}, {"ingress": [new, wild, end]}, {"example.org"}
    )
    assert got["ingress"] == [new, portal, wild, end]


def test_a_rollback_file_of_another_zone_is_refused(token, tmp_path, capsys):
    fake, rb = FakeZone(), tmp_path / "rb.json"
    assert cutover(fake, "--apply", rollback=rb) == 0
    rb.write_text(json.dumps(json.loads(rb.read_text()) | {"zone": "example.net"}))
    before = fake.writes()
    assert _rollback(fake, rb) == 1
    assert fake.writes() == before and "written for example.net" in capsys.readouterr().out


def test_a_second_cutover_run_never_hides_the_first_way_back(token, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    fake = FakeZone()
    first = tmp_path / "cloudflare-rollback-example.org-20260102T030405Z.json"
    assert cutover(fake, "--apply", rollback=first) == 0
    capsys.readouterr()
    fake.records = [r for r in fake.records if r["name"] != "www.example.org"]
    assert cutover(fake, "--apply") == 0  # one name is still to do
    assert f"left {first.name}: that one, not the new file" in capsys.readouterr().out
    files = sorted(tmp_path.glob("*.json"))
    assert cutover(fake, "--apply") == 0  # nothing left to do: no file of that state
    assert sorted(tmp_path.glob("*.json")) == files and len(files) == 2


@pytest.mark.parametrize("extra", [[], ["--check"], ["--apply"]])
def test_a_zone_that_is_not_there_is_a_failure(token, extra, capsys):
    fake = FakeZone()

    def nowhere(method, url, headers, body):
        if "/zones?name=" in url:
            return 200, {"success": True, "result": []}
        return fake(method, url, headers, body)

    args = ["--zone", "example.org", "--portal-host", "example.org", *extra]
    assert cf_apply.main(args, transport=nowhere) == 1
    assert cutover(nowhere, *extra) == 1
    assert "[REFUSED   ] Zone example.org" in capsys.readouterr().out


def test_a_tunnel_that_is_down_fails_the_check(token):
    assert cutover(FakeZone(connections=0), "--check") == 1


@pytest.mark.parametrize(
    "narrowed",
    [
        {"include": [{"ip": {"ip": "192.0.2.0/24"}}]},
        {"include": [{"everyone": {}}], "exclude": [{"geo": {"country_code": "CA"}}]},
        {"include": [{"everyone": {}}], "require": [{"ip": {"ip": "192.0.2.0/24"}}]},
    ],
)
def test_a_bypass_narrowed_by_hand_is_put_back(token, narrowed):
    from core.tests.test_cloudflare_edge import DEV_APP, FakeCloudflare, run

    policy = {"name": "x", "decision": "bypass", **narrowed}
    fake = FakeCloudflare(
        apps=[dict(DEV_APP), {"id": "s1", "domain": "dev.example.org/static", "policies": [policy]}]
    )
    assert run(fake, "--static-bypass", "dev.example.org", "--apply") == 0
    [now] = next(a for a in fake.apps if a["id"] == "s1")["policies"]
    assert now["decision"] == "bypass" and now["include"] == [{"everyone": {}}]
    assert not now.get("exclude") and not now.get("require")
