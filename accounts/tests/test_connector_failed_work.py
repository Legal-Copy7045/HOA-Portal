"""Claude reads the Failed work list (D-CONNECTOR, owner 2026-12-30): what failed, when, how
often and the error, with secrets, names and addresses out; it can run nothing. All data is
fictional."""

from __future__ import annotations

import datetime
import json

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from accounts import connector_failed_work, connector_tools
from accounts.tests.test_connector_names import _call, _named
from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import background, policy
from core.models import BackgroundRun, FailedWork, HostTask, IssueRecord, UpdateStatus

pytestmark = pytest.mark.django_db

BASE = "https://portal.example.test"
State, Source = FailedWork.State, FailedWork.Source
# What the owner saw on the live portal (2026-12-30).
OUTPUT = (
    "Server: removed 1 old backup(s).\n"
    "Off-site: 9 backups, 0 removed, 0 kept by the bucket's lock.\n"
    "ERROR: the old off-site backups could not be checked: the off-site storage or the portal "
    "did not answer. None is lost; the clean-up runs again after the next backup."
)


@pytest.fixture(autouse=True)
def site(settings):
    settings.PORTAL_BASE_URL = BASE


@pytest.fixture
def board():
    return _named(make_member(board=True), "Avery Quillfeather")


def _row(source=Source.SERVER, name="prune_backups", state=State.OPEN, ago=1, **kw):
    at = timezone.now() - datetime.timedelta(hours=ago)
    given = {"key": name, "first_at": at, "last_at": at, **kw}
    return FailedWork.objects.create(source=source, name=name, state=state, **given)


def _server(output=OUTPUT, summary="", **kw):
    row = _row(**kw)
    task = HostTask.objects.create(
        kind=row.name,
        state=HostTask.State.FAILED,
        finished_at=row.last_at,
        summary=summary,
        output_tail=output,
    )
    FailedWork.objects.filter(pk=row.pk).update(ref=task.pk)
    return row


def _only(user) -> dict:
    items = _call(user, "failed_work")["items"]
    assert len(items) == 1
    return items[0]


def test_the_backup_clean_up_comes_with_its_whole_error(board):
    row = _server(count=3)
    out = _call(board, "failed_work")
    item = out["items"][0]
    assert item["error"] == OUTPUT
    assert item["what"] == "Remove old backups: did not finish"
    assert item["state"] == "Needs someone" and item["failed_times"] == 3
    assert item["last_failed"] == connector_tools._when(row.last_at)
    assert item["means"] and item["what_to_do"]
    assert "no_error_because" not in item
    assert (out["total"], out["shown"], out["needs_someone"]) == (1, 1, 1)
    assert out["page"].startswith(BASE)
    assert out["note"] == connector_tools.UNTRUSTED_NOTE


def test_only_a_board_member_who_may_open_the_page_reads_it(monkeypatch):
    _server()
    for person in (
        make_member(lots=[LotFactory(number=1)]),
        make_member(roles=["auditor"]),
        make_member(roles=["manager"]),
        make_member(roles=["sysadmin"]),
    ):
        with pytest.raises(connector_tools.ToolError):
            _call(person, "failed_work")
    member = make_member(board=True)
    assert _only(member)
    monkeypatch.setitem(policy.PERMISSIONS, "failed_work.handle", frozenset({policy.SYSADMIN}))
    with pytest.raises(connector_tools.ToolError):
        _call(member, "failed_work")


@pytest.mark.parametrize(
    "line, gone",
    [
        ("AWS_SECRET_ACCESS_KEY=" + "abc1" * 3, "abc1"),
        ("password: hunter2-example", "hunter2"),
        ("https://someone:pa55@storage.example.test/x", "pa55"),
        ("Authorization: Bearer abcdef123456", "abcdef123456"),
        ("mail to morgan@example.com refused", "morgan@example.com"),
        ("call 412-555-0142 about it", "555-0142"),
        ("no answer from 203.0.113.9:443", "203.0.113.9"),
        ("no answer from [2001:db8::17]:443", "2001:db8"),
        ("connect fe80::1%eth0 failed", "fe80"),
        ("statement for Morgan Reyes failed", "Reyes"),
        ("letter to 165 Imaginary Orchard Way failed", "Imaginary"),
    ],
    ids=[
        "named-key",
        "password",
        "web-address-password",
        "header",
        "email",
        "phone",
        "ipv4",
        "ipv6",
        "ipv6-zone",
        "name",
        "home-address",
    ],
)
def test_secrets_names_and_addresses_are_taken_out(board, line, gone):
    lot = LotFactory(number=117, street_address="165 Imaginary Orchard Way")
    _named(make_member(lots=[lot]), "Morgan Reyes")
    _server(output=f"Step 1 done.\n{line}\nERROR: it stopped.")
    out = _call(board, "failed_work")
    assert gone not in json.dumps(out)
    error = out["items"][0]["error"]
    assert error.startswith("Step 1 done.") and error.endswith("ERROR: it stopped.")


def test_times_and_line_numbers_stay(board):
    text = "02:15:07 started\nprune.sh: line 12: no answer\nprune.py:12: stopped"
    _server(output=text)
    assert _only(board)["error"] == text


def test_a_long_output_keeps_its_end(board):
    lines = [f"Part {n} of the copy was looked at." for n in range(200)]
    _server(output="\n".join([*lines, "ERROR: the last part did not answer."]))
    error = _only(board)["error"]
    assert error.endswith("ERROR: the last part did not answer.")
    assert len(error) <= connector_tools.MAX_TEXT + 2
    first = error.splitlines()[1]
    assert error.startswith("…\n") and first in lines


def test_the_result_is_given_once(board):
    _server(output="Step 1 done.\nERROR: it stopped.", summary="ERROR: it stopped.")
    assert _only(board)["error"] == "Step 1 done.\nERROR: it stopped."


def test_a_later_task_of_the_same_sort_is_not_mixed_in(board):
    _server()
    HostTask.objects.create(
        kind="prune_backups",
        state=HostTask.State.SUCCEEDED,
        finished_at=timezone.now(),
        output_tail="All good.",
    )
    assert _only(board)["error"] == OUTPUT


def test_a_failed_portal_update_gives_the_updates_message(board):
    row = _row(name="install_update")
    UpdateStatus.objects.update_or_create(
        pk=1,
        defaults={
            "state": "failed",
            "state_changed_at": row.last_at,
            "message": "The new version did not start.",
        },
    )
    assert _only(board)["error"] == "The new version did not start."


def test_server_text_needs_the_server_tasks_permission(board, monkeypatch):
    _server()
    monkeypatch.setitem(policy.PERMISSIONS, "system.view_tasks", frozenset({policy.SYSADMIN}))
    item = _only(board)
    assert item["error"] == "" and "server tasks" in item["no_error_because"]


def _job_problem(row, **kw):
    given = {
        "hour": row.last_at.replace(minute=0, second=0, microsecond=0),
        "fingerprint": "a" * 40,
        "kind": "job",
        "level": "ERROR",
        "source": row.name,
        "event": f"job_error: {row.name}",
        "exc_type": "ConnectionError",
        "where": "comms/bounces.py:41 in read",
        "count": 1,
        "first_seen": row.last_at,
        "last_seen": row.last_at,
        **kw,
    }
    return IssueRecord.objects.create(**given)


def test_a_background_jobs_error_is_for_sysadmins_as_on_the_pages(board):
    _job_problem(_row(source=Source.JOB, name="poll_bounces"))
    item = _only(board)
    assert item["error"] == "" and "sysadmin" in item["no_error_because"]
    both = make_member(board=True, roles=[Role.SYSADMIN])
    item = _only(both)
    assert item["error"] == "ConnectionError at comms/bounces.py:41 in read"
    assert "no_error_because" not in item


def test_a_jobs_error_from_another_day_is_not_given():
    row = _row(source=Source.JOB, name="poll_bounces")
    old = row.first_at - datetime.timedelta(days=2)
    _job_problem(row, hour=old, first_seen=old, last_seen=old)
    item = _only(make_member(board=True, roles=[Role.SYSADMIN]))
    assert item["error"] == "" and "kept no error text" in item["no_error_because"]


def test_work_started_from_a_page_gives_its_reason(board):
    run = BackgroundRun.objects.create(
        kind="statements",
        key="k1",
        state=BackgroundRun.State.FAILED,
        error=background.GENERAL_FAILURE,
        finished_at=timezone.now(),
    )
    _row(source=Source.RUN, name=run.kind, key=str(run.pk), ref=run.pk)
    assert _only(board)["error"] == background.GENERAL_FAILURE


def test_a_health_check_says_there_is_no_error_text(board):
    _row(source=Source.CHECK, name="disk")
    item = _only(board)
    assert item["error"] == "" and "health check" in item["no_error_because"]


def test_a_colleagues_own_page_work_is_left_out(board):
    _row(source=Source.RUN, name="statements", only_for=make_member(board=True))
    out = _call(board, "failed_work")
    assert (out["items"], out["total"]) == ([], 0)


def test_what_needs_someone_comes_first_then_tried_again_then_over(board):
    now = timezone.now()
    helper = _named(make_member(board=True), "Tamsin Okonkwo")
    _row(name="dr_test", state=State.CLOSED, how="closed", ended_at=now, ended_by=helper, ago=2)
    _row(name="free_disk", state=State.DONE, ended_at=now - datetime.timedelta(days=15))
    _row(name="backup", state=State.TRYING, next_try_at=now)
    _row()
    out = _call(board, "failed_work")
    assert [i["state"] for i in out["items"]] == list(connector_failed_work.STATES.values())
    _first, second, third = out["items"]
    assert second["next_try_after"] and "what_to_do" not in second
    assert third["how_it_ended"] == "Dealt with another way" and third["ended"]
    assert "Okonkwo" not in json.dumps(out)
    assert out["needs_someone"] == 1


def test_a_long_list_stops_at_fifty(board):
    for n in range(connector_tools.MAX_ROWS + 3):
        _row(source=Source.JOB, name="poll_bounces", key=f"poll_bounces:{n}")
    out = _call(board, "failed_work")
    assert len(out["items"]) == out["shown"] == connector_tools.MAX_ROWS
    assert out["total"] == connector_tools.MAX_ROWS + 3


def test_reading_runs_nothing_and_changes_nothing(board):
    _server()
    _call(board, "failed_work")  # the community's own record is made at the first read
    before = list(FailedWork.objects.values()), HostTask.objects.count(), AuditEvent.objects.count()
    with CaptureQueriesContext(connection) as seen:
        _call(board, "failed_work")
    wrote = [q["sql"] for q in seen if q["sql"].lstrip().upper().startswith(("INS", "UPD", "DEL"))]
    assert wrote == []
    after = list(FailedWork.objects.values()), HostTask.objects.count(), AuditEvent.objects.count()
    assert after == before
    for do in ("again", "close"):
        with pytest.raises(connector_tools.ToolError):
            _call(board, "failed_work", do=do)
    assert connector_tools.BY_NAME["failed_work"].read_only
