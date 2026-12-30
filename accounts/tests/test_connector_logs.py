"""Claude reads the portal's logs (D-CONNECTOR, owner 2026-12-30): Failed work with its error,
job runs, server tasks, server events, health checks and error reports, with secrets, names
and addresses out; it can run nothing. All data is fictional."""

from __future__ import annotations

import datetime
import json

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts import connector_logs, connector_tools
from accounts.tests.test_connector_names import _call, _named
from audit.models import AuditEvent, WorkerDay, WorkerJob
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import background, browser_ops, failed_work, job_times, policy
from core.models import BackgroundRun, FailedWork, HostTask, IssueRecord, JobRun, UpdateStatus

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
        ("connect from ::ffff:203.0.113.9 failed", "113.9"),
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
        "ipv4-in-ipv6",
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
    text = (
        "02:15:07 started\n2026-12-30T02:15:07.123 looked\nERROR:02:15:08 no answer\n"
        "prune.sh: line 12: no answer\nprune.py:12: stopped\ntests::one done"
    )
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
    _server(
        output="Step 1 done.\nERROR: it stopped.", summary="Failed (exit 1): ERROR: it stopped."
    )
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


def test_work_started_from_a_page_gives_its_reason(board, monkeypatch):
    run = BackgroundRun.objects.create(
        kind="statements",
        key="k1",
        requested_by=board,
        state=BackgroundRun.State.FAILED,
        error=background.GENERAL_FAILURE,
        finished_at=timezone.now(),
    )
    _row(
        source=Source.RUN,
        name=run.kind,
        key=str(run.pk),
        ref=run.pk,
        last_at=run.finished_at,
    )
    assert _only(board)["error"] == background.GENERAL_FAILURE
    # Somebody without that work's permission is told only that there is a reason.
    monkeypatch.setattr(background, "may_watch", lambda user, run: False)
    item = _only(board)
    assert item["error"] == "" and "may do that work" in item["no_error_because"]
    monkeypatch.undo()
    # Started again since, it failed another way: not this failure's reason.
    BackgroundRun.objects.filter(pk=run.pk).update(finished_at=timezone.now(), error="Later.")
    assert _only(board)["error"] == ""


def test_the_error_that_ended_this_run_wins_over_another_in_the_same_hour():
    row = _row(source=Source.JOB, name="poll_bounces")
    far = datetime.timedelta(minutes=9)
    _job_problem(
        row, exc_type="ValueError", first_seen=row.last_at - far, last_seen=row.last_at + far
    )
    _job_problem(row, fingerprint="b" * 40)
    both = make_member(board=True, roles=[Role.SYSADMIN])
    assert _only(both)["error"] == "ConnectionError at comms/bounces.py:41 in read"
    _job_problem(row, fingerprint="c" * 40, exc_type="KeyError")
    error = _only(both)["error"]
    assert (
        error.startswith("Logged for this job around then")
        and "KeyError" in error
        and "ConnectionError" in error
    )


def test_every_jobs_error_is_found_under_its_stored_name():
    """Stored names pass the cleaner: sweep_secret_choices is kept as "sweep_secret [hidden]"."""
    from core.failed_work_kinds import JOBS
    from core.log_clean import clean_line

    now = timezone.now()
    stored = [clean_line(name)[:120] for name in JOBS]
    assert len(set(stored)) == len(stored)
    row = _row(source=Source.JOB, name="sweep_secret_choices")
    _job_problem(row, source=clean_line(row.name))
    assert connector_logs.job_error(row.name, row.last_at).startswith("ConnectionError")
    assert connector_logs.job_error("poll_bounces", now) == ""


def test_a_late_run_and_a_jobs_report_are_no_failures(board):
    now = timezone.now()
    _row(source=Source.JOB, name="late_fees", state=State.DONE, how="late", ended_at=now)
    late = _only(board)
    assert (
        "failed_times" not in late and late["since"] and "started late" in late["no_error_because"]
    )
    FailedWork.objects.all().delete()
    from core.failed_work import REPORTS

    name = next(iter(REPORTS))
    _row(source=Source.CHECK, name=name, count=7)
    item = _only(board)
    assert "failed_times" not in item and "itself finished" in item["no_error_because"]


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
    assert [i["state"] for i in out["items"]] == list(connector_logs.STATES.values())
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


def test_everything_that_is_over_is_counted(board):
    now = timezone.now()
    for n in range(53):
        _row(name="backup", key=f"backup:{n}", state=State.DONE, how="again", ended_at=now)
    out = _call(board, "failed_work")
    assert (out["shown"], out["total"]) == (50, 53)


# --- Text the server or the database cut or changed ------------------------------------------


@pytest.fixture
def owners():
    lot = LotFactory(number=117, street_address="165 Imaginary Orchard Way")
    _named(make_member(lots=[lot]), "Thaddeus Quillfeather")
    _named(make_member(lots=[LotFactory(number=118)]), "Jos\u00e9 N\u00fa\u00f1ez")


@pytest.mark.parametrize(
    "line, gone",
    [
        ("Letter for Jos\u00e9 N\u00fa\u00f1ez could not be made.", "Nunez"),
        ("Letter for Jos Nez could not be made.", "Nez"),
        ("the row for Thaddeus Quillfea...", "Quillfea"),
        ("the letter to 165 Imaginary Orch...", "Imaginary"),
        ("the call to 412-555-01...", "412"),
        ("the email to thaddeus.quill@exam...", "quill"),
        ("DETAIL:  Failing row contains (3, Someone Unknown, 412-555-0142).", "Someone"),
        ('CONTEXT:  COPY community_person, line 3: "3 Someone Unknown"', "Someone"),
        ("LINE 1: INSERT INTO x VALUES ('Someone Unknown')", "Someone"),
        ("DETAIL:  Failing row contains (3, Dear board,\nSomeone Unknown\nis ill, null).", "ill"),
        ("STATEMENT:  INSERT INTO x\n  VALUES ('Someone Unknown')", "Someone"),
        ("DataError('no such column\\nDETAIL: (Someone Unknown)')", "Someone"),
        ("[31mDETAIL:  Key (name)=(Someone Unknown) exists.", "Someone"),
        ('ERROR:  invalid input syntax for type date: "Someone Unknown"', "Someone"),
        ("DETAIL:  Failing row contains (3, 1) call\nSomeone Unknown\n2) wait, null).", "Someone"),
        ("y " * 93 + "165 Imaginary", "Imaginary"),  # cut at a space
        ("x" * 10 + " y" * 87 + " Thaddeus Quillf", "Quillf"),  # the server's 200 characters
    ],
    ids=[
        "accents",
        "accents-dropped",
        "cut-name",
        "cut-address",
        "cut-phone",
        "cut-email",
        "row-detail",
        "row-copy",
        "row-statement",
        "row-line-breaks",
        "statement-line-breaks",
        "row-in-a-printed-message",
        "row-after-a-color",
        "value-on-the-error-line",
        "row-with-a-numbered-list",
        "cut-at-a-space",
        "cut-at-the-servers-width",
    ],
)
def test_half_names_and_the_databases_rows_are_left_out(board, owners, line, gone):
    _server(output=f"Step 1 done.\n{line}\nERROR: it stopped.")
    error = _only(board)["error"]
    assert gone not in error, error
    assert error.startswith("Step 1 done.") and error.endswith("ERROR: it stopped.")


def test_ordinary_lines_keep_their_words(board):
    text = "The clean-up did not finish...\nFreed 1234567890 bytes.\nDETAIL:  (a, b)\nNext step."
    _server(output=text)
    assert _only(board)["error"] == (
        "The clean-up did not finish...\nFreed 1,234,567,890 bytes.\n"
        "DETAIL: [the record itself is left out]\nNext step."
    )


def test_a_cut_row_hides_nothing_that_the_script_says_next(board):
    row = 'CONTEXT:  COPY community_person, line 3: "3 Someone Unkn..."'
    wide = "DETAIL:  Failing row contains (3, " + "x " * 83
    assert len(wide) == 200
    for line in (row, wide):
        text = connector_logs.clean_log(f"{line}\nNOT put back: restore the safety backup.")
        assert "Someone" not in text and "x x" not in text
        assert text.endswith("\nNOT put back: restore the safety backup.")


def test_a_row_goes_on_past_a_bracket_and_a_cut_address_goes(board):
    for inside in ("[Someone Unknown]", "(1, called (no answer)\nSomeone Unknown"):
        said = (
            f"DETAIL:  Failing row contains (3, note\n{inside}\nis ill, null).\nERROR: it stopped."
        )
        text = connector_logs.clean_log(said)
        assert "Someone" not in text and "ill" not in text and text.endswith("ERROR: it stopped.")
    cut = ("Fetching the copy " * 11)[:-30].ljust(168, "a") + " https://user:orchidflowerexamp"
    assert len(cut) == 199
    assert "orchid" not in connector_logs.clean_log(cut)


def test_an_error_about_a_password_keeps_its_reason_but_never_a_password(board):
    said = "ERROR: the owner role's password could not be changed; nothing changed."
    assert connector_logs.clean_log(said) == said
    for text in (
        "password: hunter",
        "password hunter",
        "the password is hunter",
        "password=hunter",
        "the password was not hunter",
        "the password could not be hunter",
        "the password was not changed hunter",
        "password authentication failed for user hoahunter",
    ):
        assert "hunter" not in connector_logs.clean_log(text)
    assert "h4nter" not in connector_logs.clean_log("the password was not h4nter")


def test_a_name_with_an_accent_hides_no_ordinary_word(board):
    _named(make_member(lots=[LotFactory(number=12)]), "Mar\u00eda Pe\u00f1a")
    text = "The pea gravel patio of Mara Pea was asked for."
    assert connector_logs.clean_log(text) == "The pea gravel patio of Lot 12 was asked for."
    assert connector_logs.clean_log("Letter for Mr. Pea failed.") == "Letter for Lot 12 failed."
    assert connector_logs.clean_log("Request: pea gravel patio") == "Request: pea gravel patio"


def test_a_name_across_the_cleaners_width_is_masked_and_the_end_stays(board, owners):
    text = "The restore stopped " + "a b " * 68 + "at Thaddeus Quillfeather and was put back."
    assert len(text) > 300 and text.index("Quill") > 290
    _server(output=text)
    error = _only(board)["error"]
    assert "Quill" not in error and error.endswith("Lot 117 and was put back.")


# --- The other logs --------------------------------------------------------------------------

LOGS = ("server_tasks", "job_runs", "server_events", "server_health", "error_reports")
FOR_SYSADMINS = LOGS[2:]


@pytest.fixture
def both():
    return _named(make_member(board=True, roles=[Role.SYSADMIN]), "Tamsin Okonkwo")


@pytest.mark.parametrize("name", LOGS)
def test_each_log_follows_its_own_page(board, both, name):
    for person in (
        make_member(lots=[LotFactory(number=1)]),
        make_member(roles=["auditor"]),
        make_member(roles=["manager"]),
        make_member(roles=["sysadmin"]),
    ):
        with pytest.raises(connector_tools.ToolError):
            _call(person, name)
    assert _call(both, name)["page"].startswith(BASE)
    if name in FOR_SYSADMINS:
        with pytest.raises(connector_tools.ToolError):
            _call(board, name)
    else:
        assert _call(board, name)["page"].startswith(BASE)


def _task(kind="prune_backups", state=HostTask.State.SUCCEEDED, **kw):
    return HostTask.objects.create(kind=kind, state=state, finished_at=timezone.now(), **kw)


def test_a_server_task_that_worked_gives_its_output_by_number(board):
    good = _task(output_tail="Server: removed 0 old backup(s).\nOff-site: 10 backups, 0 removed.")
    bad = _task(state=HostTask.State.FAILED, output_tail=OUTPUT, summary="Failed (exit 1): no.")
    _task(kind="restart_app")
    out = _call(board, "server_tasks")
    assert out["total"] == 3 and all("output" not in r for r in out["items"])
    assert out["next_start"] is None and out["page"].endswith("/history/")
    assert _call(board, "server_tasks", about="old backups")["total"] == 2
    only = _call(board, "server_tasks", failed_only=True)["items"]
    assert [r["number"] for r in only] == [bad.pk] and only[0]["result"] == "Failed (exit 1): no."
    one = _call(board, "server_tasks", number=good.pk)["items"][0]
    assert one["output"] == good.output_tail and one["state"] == "Done"
    with pytest.raises(connector_tools.ToolError):
        _call(board, "server_tasks", number=bad.pk + 1000)


def test_server_tasks_go_on_after_fifty(board):
    for _n in range(52):
        _task()
    first = _call(board, "server_tasks")
    assert (first["shown"], first["next_start"], first["total"]) == (50, 50, 52)
    rest = _call(board, "server_tasks", start=50)
    assert (rest["shown"], rest["next_start"]) == (2, None)


def test_a_request_nobody_answered_reads_as_over_and_stays_as_it_is(board):
    task = HostTask.objects.create(kind="restore_backup", state=HostTask.State.APPROVAL)
    old = timezone.now() - datetime.timedelta(hours=browser_ops.APPROVAL_HOURS + 1)
    HostTask.objects.filter(pk=task.pk).update(requested_at=old)
    row = _call(board, "server_tasks", failed_only=True)["items"][0]
    assert row["state"] == "Refused: nobody answered in time"
    task.refresh_from_db()
    assert task.state == HostTask.State.APPROVAL
    HostTask.objects.filter(pk=task.pk).update(state=HostTask.State.SEALING)
    assert _call(board, "server_tasks")["items"][0]["state"].startswith("Failed:")


def test_server_tasks_say_how_the_last_portal_update_went(board):
    at = timezone.now()
    given = {"state": "succeeded", "state_changed_at": at, "message": "Now on 1.2.3."}
    UpdateStatus.objects.update_or_create(pk=1, defaults=given)
    out = _call(board, "server_tasks")["last_portal_update"]
    assert (out["state"], out["result"]) == ("succeeded", "Now on 1.2.3.")


def test_a_job_cut_off_by_a_restart_says_so():
    with connection.cursor() as cur:
        cur.execute(
            "INSERT INTO procrastinate_jobs (queue_name, task_name, status, args) "
            "VALUES ('x', 'comms.tasks.poll_bounces', 'failed', '{}') RETURNING id"
        )
        job_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO procrastinate_events (job_id, type) VALUES (%s, %s)",
            [job_id, failed_work.CUT_OFF_EVENT],
        )
    # Failed work points at the run that took its place by now.
    row = _row(source=Source.JOB, name="poll_bounces", ref=job_id + 1, ago=0)
    _job_problem(row)
    item = _only(make_member(board=True, roles=[Role.SYSADMIN]))
    assert item["error"].startswith("It was cut off")


def _ran(task="poll_bounces", status="succeeded", ago=1, **kw):
    at = timezone.now() - datetime.timedelta(days=ago)
    n = WorkerJob.objects.count() + 1
    given = {"job_id": n, "attempts": 1, "finished_at": at, **kw}
    return WorkerJob.objects.create(task=task, status=status, **given)


def test_job_runs_list_what_ran_and_what_failed(board, both):
    _ran("send_statement_emails")
    failed = _ran(status="failed", attempts=3)
    _ran(status="cancelled")
    _ran(ago=20)
    day = timezone.localdate() - datetime.timedelta(days=1)
    WorkerDay.objects.create(day=day, task="late_fees", runs=1, failed=0)
    before = day - datetime.timedelta(days=1)
    for on, bad in ((day, 0), (before, 1)):
        WorkerDay.objects.create(day=on, task="autopay", runs=2, failed=bad)
    out = _call(board, "job_runs")
    assert out["total"] == 3 and out["scheduled"] and out["many_times_a_day"]
    assert "canceled" in {r["outcome"] for r in out["items"]}
    assert {r["runs"] for r in out["scheduled_runs"]} == {
        1,
        4,
    } and "scheduled_runs_by_day" not in out
    assert len(out["scheduled"]) == len(job_times.rows()) > 50
    assert _call(board, "job_runs", days=30)["total"] == 4
    mine = _call(board, "job_runs", about="late fees")
    assert mine["total"] == 0 and len(mine["scheduled_runs_by_day"]) == 1
    only = _call(board, "job_runs", failed_only=True)
    assert only["total"] == 2 and len(only["scheduled_runs"]) == 1
    twice = only["scheduled_runs"][0]
    assert (twice["days_it_ran"], twice["runs"], twice["failed"]) == (2, 4, 1)
    assert twice["failed_on"] == [before.isoformat()]
    assert all("error" not in r for r in only["items"])
    row = _row(source=Source.JOB, name="poll_bounces", last_at=failed.finished_at)
    _job_problem(row)
    theirs = _call(both, "job_runs", failed_only=True)["items"]
    assert [r.get("error") for r in theirs if r["outcome"] == "failed"] == [
        "ConnectionError at comms/bounces.py:41 in read"
    ]


def _kept_run(task="late_fees", outcome="done", ago=0, **kw):
    started = timezone.now() - datetime.timedelta(days=ago)
    return JobRun.objects.create(task=task, outcome=outcome, started_at=started, **kw)


def test_job_runs_say_how_long_each_took_and_what_came_of_it(board, both):
    from core import job_log

    often = sorted(job_log.often())[0]
    _named(make_member(lots=[LotFactory(number=9)]), "Tamsin Okonkwo")
    _kept_run(seconds=4.2, said="told Tamsin Okonkwo", events="late_fees.posted count=3")
    _kept_run(outcome="failed", ago=1, seconds=1, tries=2, events="Ended with ValueError")
    _kept_run(outcome="cut_off", ago=20)
    _kept_run(task=often, seconds=0.1, said="0")
    out = _call(board, "job_runs")
    first = out["each_run"][0]
    assert out["each_run_total"] == 2 and out["each_run_next_start"] is None
    assert (first["took_seconds"], first["outcome"], first["try"]) == (4.2, "Done", 1)
    assert first["result"].startswith("told ") and "Okonkwo" not in json.dumps(out)
    assert "count=3" not in json.dumps(out) and "ValueError" not in json.dumps(out)
    logged = [r["logged"] for r in _call(both, "job_runs")["each_run"]]
    assert logged == ["late_fees.posted count=3", "Ended with ValueError"]
    assert _call(board, "job_runs", about=often)["each_run"][0]["result"] == "0"
    assert _call(board, "job_runs", about="late fees", days=30)["each_run_total"] == 3
    bad = _call(board, "job_runs", failed_only=True, days=30)["each_run"]
    assert [r["outcome"] for r in bad] == ["Failed", "Cut off"]
    assert bad[1]["took_seconds"] is None
    for _ in range(20):
        _kept_run(seconds=1)
    assert _call(board, "job_runs")["each_run_next_start"] == 20
    assert len(_call(board, "job_runs", each_run_start=20)["each_run"]) == 2


def test_single_runs_need_the_activity_logs_permission(board, monkeypatch):
    _ran()
    monkeypatch.setitem(policy.PERMISSIONS, "audit.view_activity", frozenset({policy.AUDITOR}))
    out = _call(board, "job_runs")
    assert out["items"] == [] and out["scheduled"] and "activity log" in out["runs_left_out"]
    assert "each_run" not in out


def test_server_events_come_newest_first_and_can_be_narrowed(both):
    from core import ops_timeline
    from core.models import OpsEventKind

    ops_timeline.record(OpsEventKind.BACKUPS, "Backup copied to 203.0.113.9", state="info")
    ops_timeline.record(OpsEventKind.JOBS, "The worker stopped answering", state="problem")
    out = _call(both, "server_events")
    assert [r["what"] for r in out["items"]] == [
        "The worker stopped answering",
        "Backup copied to [address]",
    ]
    assert out["next_page"] is None and "total" not in out
    assert len(_call(both, "server_events", about="backups")["items"]) == 1
    for bad in ("everything", [], {}):
        with pytest.raises(connector_tools.ToolError):
            _call(both, "server_events", about=bad)
    ops_timeline.record(OpsEventKind.JOBS, "Email to Tamsin Okonkwo failed", state="problem")
    assert _call(both, "server_events")["items"][0]["what"] == "Email to a board member failed"


def test_server_health_puts_what_fails_first(both, monkeypatch):
    from core import health

    checks = [
        health.Result("a", "Database", True, "Answers."),
        health.Result("b", "Email", False, "No answer from 203.0.113.9 for morgan@example.com."),
    ]
    monkeypatch.setattr(health, "run_checks", lambda: checks)
    out = _call(both, "server_health")
    assert [r["check"] for r in out["items"]] == ["Email", "Database"] and out["failing"] == 1
    assert "203.0" not in json.dumps(out) and "morgan" not in json.dumps(out)


def test_error_reports_give_class_and_place(both):
    row = _row(source=Source.JOB, name="poll_bounces", ago=0)
    _job_problem(row)
    out = _call(both, "error_reports")
    assert out["logged_problems"]["items"][0]["exc_type"] == "ConnectionError"
    assert out["logged_problems"]["items"][0]["where"] == "comms/bounces.py:41 in read"
    assert out["server_errors"] == {"items": [], "total": 0, "shown": 0}
    for bad in (0, 169, "24", True):
        with pytest.raises(connector_tools.ToolError):
            _call(both, "error_reports", hours=bad)


def test_the_page_says_how_often_to_the_whole_board(client, board):
    _server(count=3)
    client.force_login(board)
    page = client.get(reverse("failed_work")).content.decode()
    assert "failed 3 times" in page and "Technical:" not in page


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
