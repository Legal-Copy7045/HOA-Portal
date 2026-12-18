"""Server > Error reports (0.82.0, owner 2026-12-07): the last week of
problems, grouped, exported for support, with no personal data."""

from __future__ import annotations

import datetime
import json
import logging
from unittest import mock

import pytest
from django.db import connection
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import errors, issue_log, schedule
from core.models import ErrorSignature, HostTask, IssueRecord

pytestmark = pytest.mark.django_db

# Fictional personal data and a low-entropy stand-in for a token: none of it
# may reach the store, the page or the export.
EMAIL = "pat.owner@example.org"
IP = "192.0.2.44"
# Split so scanners never see a key-shaped literal (D143): fictional, not a secret.
_HEX_HALF = "01234567" + "89abcdef"
TOKEN = _HEX_HALF * 2
PHONE = "+15555550123"
MESSAGE_WORDS = "zebra-words-7731"


def _ago(**kw):
    return timezone.now() - datetime.timedelta(**kw)


@pytest.fixture
def capture(settings):
    """Switch capture on and write in the test's own transaction."""
    settings.ISSUE_LOG_CAPTURE = True
    with mock.patch.object(issue_log, "_must_use_own_connection", return_value=False):
        yield


@pytest.fixture
def sysadmin():
    return make_member(roles=[Role.SYSADMIN])


def _raise_with_personal_data():
    secret_local = f"{EMAIL} {TOKEN}"  # a local variable that must never be kept
    raise ValueError(f"{MESSAGE_WORDS} {secret_local} {IP}")


def _all_text(*models) -> str:
    out = []
    for model in models:
        for row in model.objects.values():
            out.append(json.dumps(row, default=str))
    return "\n".join(out)


def _assert_clean(text: str) -> None:
    for value in (EMAIL, IP, TOKEN, PHONE, MESSAGE_WORDS, "secret_local"):
        assert value not in text, value


# --- Who may see and export ---------------------------------------------------------------


@pytest.mark.parametrize("url_name", ["error_reports", "error_reports_export"])
def test_owner_and_board_are_refused(client, url_name):
    lot = LotFactory()
    for user in (make_member(lots=[lot]), make_member(board=True, lots=[LotFactory()])):
        client.force_login(user)
        url = reverse(url_name)
        response = client.post(url) if url_name.endswith("export") else client.get(url)
        assert response.status_code == 403
    assert not AuditEvent.objects.filter(action="system.error_report_exported").exists()


def test_anonymous_is_sent_to_sign_in(client):
    response = client.get(reverse("error_reports"))
    assert response.status_code == 302
    assert "login" in response["Location"]
    response = client.post(reverse("error_reports_export"))
    assert response.status_code == 302


def test_sysadmin_sees_the_page_and_the_menu_entry(client, sysadmin):
    client.force_login(sysadmin)
    page = client.get(reverse("error_reports"))
    assert page.status_code == 200
    html = page.content.decode()
    assert "<h1>Error reports</h1>" in html
    assert reverse("error_reports_export") in html
    from core import navigation

    # D-SYSADMIN (owner 2026-12-18): an area of System administration, found
    # by page search, no menu entry of its own.
    labels = [label for _t, items in navigation.SECTIONS for label, name, *_ in items]
    assert "System administration" in labels and "Error reports" not in labels
    assert "error_reports" in navigation.SUBPAGES["sysadmin_home"]


def test_export_is_a_get_free_post(client, sysadmin):
    client.force_login(sysadmin)
    assert client.get(reverse("error_reports_export")).status_code == 405


# --- Capture strips personal data ---------------------------------------------------------


def test_a_logged_warning_keeps_codes_but_no_personal_data(capture):
    log = logging.getLogger("comms.delivery")
    log.warning(
        f"delivery.pull_failed for {EMAIL} from {IP} token={TOKEN}",
        extra={"code": "E42", "email": EMAIL, "phone": PHONE, "reason": f"{EMAIL} bounced"},
    )
    row = IssueRecord.objects.get()
    assert row.kind == "mail"
    assert row.source == "comms.delivery"
    assert row.event.startswith("delivery.pull_failed")
    assert "code=E42" in row.details
    assert "reason" not in row.details  # free text in an extra is not a code
    _assert_clean(_all_text(IssueRecord))


def test_an_exception_keeps_class_and_frames_only(capture):
    log = logging.getLogger("core.email")
    try:
        _raise_with_personal_data()
    except ValueError:
        log.warning("email.send_failed", exc_info=True)
    row = IssueRecord.objects.get()
    assert row.exc_type == "ValueError"
    assert row.kind == "mail"
    assert "core/tests/test_error_reports.py:" in row.where
    assert "in _raise_with_personal_data" in row.frames
    for line in row.frames.splitlines():
        assert ":" in line and " in " in line
    _assert_clean(_all_text(IssueRecord))


def test_a_failed_job_keeps_the_task_name_not_its_arguments(capture):
    log = logging.getLogger("procrastinate.worker")
    job = {"task_name": "comms.tasks.send_invitation", "call_string": f"send(email={EMAIL!r})"}
    try:
        _raise_with_personal_data()
    except ValueError:
        log.error(
            f"Job send_invitation[7](email={EMAIL!r}) ended with status: Error",
            exc_info=True,
            extra={"action": "job_error", "job": job},
        )
    row = IssueRecord.objects.get()
    assert row.kind == "job"
    assert row.source == "send_invitation"
    assert row.event == "job_error: send_invitation"
    assert row.exc_type == "ValueError"
    _assert_clean(_all_text(IssueRecord))


def test_libraries_requests_and_info_are_not_kept(capture):
    logging.getLogger("axes.watch_login").warning(f"AXES: login failed for {EMAIL}")
    logging.getLogger("django.request").error("Internal Server Error: /x/")
    logging.getLogger("django.security.DisallowedHost").error(f"Invalid host {IP}")
    logging.getLogger("core.health").info("health.ok")
    assert not IssueRecord.objects.exists()


def test_capture_is_off_when_switched_off(settings):
    settings.ISSUE_LOG_CAPTURE = False
    logging.getLogger("core.health").warning("health.check_failed")
    assert not IssueRecord.objects.exists()


def test_the_handler_never_raises():
    handler = issue_log.IssueLogHandler()
    record = logging.LogRecord("core.x", logging.WARNING, __file__, 1, "x.y", None, None)
    with (
        mock.patch.object(issue_log, "describe", side_effect=RuntimeError("boom")),
        mock.patch("django.conf.settings.ISSUE_LOG_CAPTURE", True),
    ):
        handler.emit(record)  # nothing raised


def test_a_server_error_keeps_a_short_traceback_without_the_message():
    request = RequestFactory().get(f"/x/?email={EMAIL}")
    try:
        _raise_with_personal_data()
    except ValueError as exc:
        errors.capture_exception(request, exc)
    errors.record(request, 500)
    row = ErrorSignature.objects.get()
    assert "in _raise_with_personal_data" in row.frames
    assert len(row.frames.splitlines()) <= errors.MAX_FRAMES
    _assert_clean(_all_text(ErrorSignature))


# --- Grouping ------------------------------------------------------------------------------


def test_the_same_problem_is_counted_once_per_hour_and_grouped_across_hours(capture):
    log = logging.getLogger("core.health")
    for _ in range(3):
        log.warning("health.check_failed", extra={"code": "db"})
    log.warning("health.other_thing")
    assert IssueRecord.objects.count() == 2
    row = IssueRecord.objects.get(event="health.check_failed")
    assert row.count == 3
    # The same signature an hour earlier joins the same group in the report.
    IssueRecord.objects.create(
        hour=row.hour - datetime.timedelta(hours=1),
        fingerprint=row.fingerprint,
        kind=row.kind,
        level=row.level,
        source=row.source,
        event=row.event,
        details=row.details,
        exc_type=row.exc_type,
        where=row.where,
        release=row.release,
        count=2,
        first_seen=_ago(hours=1),
        last_seen=_ago(hours=1),
    )
    groups = {g["event"]: g for g in issue_log.report()["logged_problems"]}
    assert groups["health.check_failed"]["count"] == 5
    assert groups["health.other_thing"]["count"] == 1


# --- The 7-day purge -----------------------------------------------------------------------


def _issue(hours_ago: int, event: str = "core.old"):
    at = _ago(hours=hours_ago)
    hour = at.replace(minute=0, second=0, microsecond=0)
    return IssueRecord.objects.create(
        hour=hour,
        fingerprint=f"fp-{event}-{hours_ago}",
        kind="warning",
        level="WARNING",
        source="core.x",
        event=event,
        count=1,
        first_seen=at,
        last_seen=at,
    )


def test_purge_removes_entries_older_than_seven_days():
    old = _issue(24 * 8)
    recent = _issue(24 * 6, "core.recent")
    hour = _ago(days=8).replace(minute=0, second=0, microsecond=0)
    sig = ErrorSignature.objects.create(
        hour=hour,
        fingerprint="old-sig",
        exc_type="KeyError",
        status=500,
        count=1,
        first_seen=hour,
        last_seen=hour,
        frames="core/views.py:1 in home",
    )
    assert issue_log.purge() == 1
    assert not IssueRecord.objects.filter(pk=old.pk).exists()
    assert IssueRecord.objects.filter(pk=recent.pk).exists()
    sig.refresh_from_db()
    assert sig.frames == ""  # the signature stays for System status (30 days)
    # Older than the window, it is not in the report either.
    assert [g["event"] for g in issue_log.report()["logged_problems"]] == ["core.recent"]


def test_the_purge_runs_daily_and_job_health_names_it():
    from core import job_health
    from core.tasks import purge_issue_records

    assert purge_issue_records.name == "core.tasks.purge_issue_records"
    jobs = {(j["task"], j["cron"]) for j in schedule.schedule()}
    assert ("core.tasks.purge_issue_records", "29 3 * * *") in jobs
    assert (
        job_health.what("core.tasks.purge_issue_records")
        != "A background job (purge_issue_records)"
    )


# --- Other sources and the export ----------------------------------------------------------


def _failed_job(task: str, at):
    with connection.cursor() as cur:
        cur.execute("DELETE FROM procrastinate_events")
        cur.execute("DELETE FROM procrastinate_jobs")
        cur.execute(
            "INSERT INTO procrastinate_jobs (queue_name, task_name, args, status) "
            "VALUES (%s, %s, %s::jsonb, 'failed') RETURNING id",
            ["maintenance", task, json.dumps({"email": EMAIL})],
        )
        job_id = cur.fetchone()[0]
        cur.execute("DELETE FROM procrastinate_events WHERE job_id = %s", [job_id])
        cur.execute(
            "INSERT INTO procrastinate_events (job_id, type, at) VALUES (%s, 'failed', %s)",
            [job_id, at],
        )


def test_failed_tasks_and_jobs_are_listed(sysadmin):
    HostTask.objects.create(
        kind="backup",
        requested_by=sysadmin,
        state="failed",
        finished_at=_ago(hours=2),
        summary=f"Backup failed: disk full (sent to {EMAIL} at {IP})",
    )
    HostTask.objects.create(
        kind="backup", requested_by=sysadmin, state="failed", finished_at=_ago(days=9)
    )
    _failed_job("core.tasks.growth_snapshot", _ago(hours=3))
    data = issue_log.report()
    (task,) = data["failed_server_tasks"]
    assert task["kind"] == "backup" and task["count"] == 1
    assert "disk full" in task["summary"]
    (job,) = data["failed_jobs"]
    assert job["task"] == "growth_snapshot" and job["count"] == 1
    _assert_clean(json.dumps(issue_log.export_payload(data), default=str))


@pytest.mark.parametrize("kind", ["json", "text"])
def test_export_is_audited_and_carries_no_personal_data(client, sysadmin, capture, kind):
    try:
        _raise_with_personal_data()
    except ValueError:
        logging.getLogger("comms.tasks").error("comms.service_send_error", exc_info=True)
    logging.getLogger("core.health").warning(f"health.check_failed {EMAIL}")
    client.force_login(sysadmin)
    response = client.post(reverse("error_reports_export"), {"format": kind})
    assert response.status_code == 200
    assert "attachment;" in response["Content-Disposition"]
    body = response.content.decode()
    _assert_clean(body)
    assert "comms.service_send_error" in body
    assert "ValueError" in body
    if kind == "json":
        payload = json.loads(body)
        assert payload["kind"] == "error_report"
        assert payload["window_days"] == 7
        assert len(payload["logged_problems"]) == 2
    event = AuditEvent.objects.get(action="system.error_report_exported")
    assert event.metadata["kind"] == kind
    assert event.metadata["groups"] == 2
    assert set(event.metadata) <= {"kind", "groups"}


def test_the_page_shows_groups_without_personal_data(client, sysadmin, capture):
    logging.getLogger("core.email").warning(f"email.send_failed to {EMAIL}", extra={"code": "421"})
    client.force_login(sysadmin)
    html = client.get(reverse("error_reports")).content.decode()
    assert "email.send_failed" in html
    assert "Email and mail" in html
    _assert_clean(html)


def test_a_free_text_message_is_withheld_with_its_arguments(client, sysadmin, capture):
    """0.82.0 review R-1: a message that is not an event name (here "%s"
    with a fictional name and phone number) is never stored or exported:
    neither the formatted text nor its arguments."""
    name = "Quincy Fictionalperson"
    logging.getLogger("community.services").warning("%s", f"{name} {PHONE}")
    logging.getLogger("community.services").warning("owner %s called from %s", name, PHONE)
    logging.getLogger("core.email").warning("email.send_failed for %s", name)
    rows = {r.event: r for r in IssueRecord.objects.all()}
    assert set(rows) == {issue_log.WITHHELD, "email.send_failed"}
    # The two withheld calls are kept apart by their call site.
    assert IssueRecord.objects.filter(event=issue_log.WITHHELD).count() == 2
    assert "core/tests/test_error_reports.py:" in rows[issue_log.WITHHELD].where
    stored = _all_text(IssueRecord)
    client.force_login(sysadmin)
    body = client.post(reverse("error_reports_export"), {"format": "json"}).content.decode()
    for text in (stored, body):
        assert name not in text and "Quincy" not in text
        assert PHONE not in text and "5555550123" not in text
        _assert_clean(text)


def test_a_record_written_off_the_event_loop_never_waits(settings):
    """0.82.0 review R-8: inside the worker's event loop (or a transaction)
    the record goes to one writer thread through a bounded queue; the
    logging call returns at once even while the writer is stuck, and a full
    queue drops records instead of waiting."""
    import threading
    import time

    settings.ISSUE_LOG_CAPTURE = True
    release = threading.Event()
    written = []

    def slow_store(fields, now=None):
        release.wait(30)
        written.append(fields["event"])

    log = logging.getLogger("core.health")
    with (
        mock.patch.object(issue_log, "_must_use_own_connection", return_value=True),
        mock.patch.object(issue_log, "store", side_effect=slow_store),
        mock.patch.object(issue_log, "QUEUE_SIZE", 2),
        mock.patch.dict(issue_log._writer, {"pid": None, "queue": None, "thread": None}),
    ):
        started = time.monotonic()
        for _ in range(5):
            log.warning("health.check_failed")
        assert time.monotonic() - started < 1
        release.set()
        issue_log._writer["queue"].join()
    # Two queued (and perhaps one already taken by the writer); the rest dropped.
    assert 2 <= len(written) <= 3
    assert set(written) == {"health.check_failed"}
