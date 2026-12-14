"""The activity log (0.109.0, D-ACTIVITY, owner 2026-12-14: "there needs to be
a full audit log of everything the portal has done, including the background
tasks"): every audit event for the board and auditor, the portal's own work
named as such, filters, an audited CSV export, and the background jobs
copied from the worker's table before its two-week clean-up (one row per job
started from a page or failed; scheduled successes counted per day)."""

from __future__ import annotations

import datetime

import pytest
from django.db import connection
from django.urls import reverse
from django.utils import timezone

from audit import background
from audit.models import AuditEvent, BackgroundDay, BackgroundRun, Channel
from audit.services import record_event
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.append_only import AppendOnlyError

pytestmark = pytest.mark.django_db


def _job(task, status, finished, *, queued=None):
    """A finished job in the worker's own tables (as Procrastinate leaves it)."""
    queued = queued or finished - datetime.timedelta(minutes=1)
    with connection.cursor() as cur:
        cur.execute(
            "INSERT INTO procrastinate_jobs (queue_name, task_name, args, status, attempts) "
            "VALUES ('default', %s, '{}', 'todo', 1) RETURNING id",
            [task],
        )
        (job_id,) = cur.fetchone()
        cur.execute("UPDATE procrastinate_jobs SET status = %s WHERE id = %s", [status, job_id])
        cur.execute("DELETE FROM procrastinate_events WHERE job_id = %s", [job_id])
        for kind, at in (
            ("deferred", queued),
            ("started", finished - datetime.timedelta(seconds=5)),
            (status, finished),
        ):
            cur.execute(
                "INSERT INTO procrastinate_events (job_id, type, at) VALUES (%s, %s, %s)",
                [job_id, kind, at],
            )
    return job_id


def test_people_and_the_portals_own_work_are_listed(client):
    board = make_member(board=True)
    owner = make_member(lots=[LotFactory()])
    record_event("audit.ip_purged", metadata={"purged": 3, "retention_days": 90})
    client.force_login(board)
    page = client.get(reverse("activity_log")).content.decode()
    assert "Expired IP addresses removed from audit records" in page
    assert "The portal (background task)" in page
    page = client.get(reverse("activity_log") + "?who=portal").content.decode()
    assert 'data-testid="activity-row"' in page
    client.force_login(owner)
    assert client.get(reverse("activity_log")).status_code in (403, 404)


def test_the_auditor_reads_it_and_the_manager_does_not(client):
    client.force_login(make_member(roles=[Role.AUDITOR]))
    assert client.get(reverse("activity_log")).status_code == 200
    client.force_login(make_member(roles=[Role.MANAGER]))
    assert client.get(reverse("activity_log")).status_code in (403, 404)


def test_filter_by_area_and_the_csv_export_is_audited(client):
    board = make_member(board=True)
    record_event("audit.ip_purged", metadata={"purged": 1, "retention_days": 90})
    client.force_login(board)
    page = client.get(reverse("activity_log") + "?area=audit").content.decode()
    assert "Expired IP addresses removed" in page
    response = client.get(reverse("activity_log") + "?export=csv")
    assert response.status_code == 200 and b"audit.ip_purged" in response.content
    assert AuditEvent.objects.filter(action="list.exported", metadata__list="activity_log").exists()


def test_background_jobs_are_copied_once_and_scheduled_successes_counted(monkeypatch):
    now = timezone.now()
    monkeypatch.setattr(
        background, "periodic_names", lambda: frozenset({"core.tasks.worker_heartbeat"})
    )
    sent = _job("comms.tasks.email_announcement", "succeeded", now - datetime.timedelta(hours=1))
    beat = _job("core.tasks.worker_heartbeat", "succeeded", now - datetime.timedelta(hours=1))
    broke = _job("core.tasks.worker_heartbeat", "failed", now - datetime.timedelta(minutes=30))
    assert background.collect(now) == 2
    assert background.collect(now) == 0  # once
    runs = {r.job_id: r for r in BackgroundRun.objects.all()}
    assert set(runs) == {sent, broke} and beat not in runs
    assert runs[sent].task == "email_announcement" and not runs[sent].periodic
    assert runs[broke].status == "failed" and runs[broke].periodic
    with pytest.raises(AppendOnlyError):
        runs[sent].delete()


def test_a_day_of_scheduled_jobs_is_summarised_once(monkeypatch):
    monkeypatch.setattr(
        background, "periodic_names", lambda: frozenset({"core.tasks.worker_heartbeat"})
    )
    day = timezone.localdate() - datetime.timedelta(days=1)
    noon = timezone.make_aware(datetime.datetime.combine(day, datetime.time(12)))
    for minutes in (0, 5, 10):
        _job("core.tasks.worker_heartbeat", "succeeded", noon + datetime.timedelta(minutes=minutes))
    _job("core.tasks.worker_heartbeat", "failed", noon + datetime.timedelta(minutes=15))
    _job("comms.tasks.email_announcement", "succeeded", noon)  # not scheduled: a run row
    assert background.summarise(day) == 1
    assert background.summarise(day) == 0
    row = BackgroundDay.objects.get()
    assert (row.task, row.runs, row.failed) == ("worker_heartbeat", 4, 1)


def test_the_page_lists_each_days_background_jobs(client, monkeypatch):
    monkeypatch.setattr(background, "periodic_names", lambda: frozenset())
    _job("comms.tasks.email_announcement", "failed", timezone.now())
    background.collect()
    client.force_login(make_member(board=True))
    page = client.get(reverse("activity_log")).content.decode()
    assert 'data-testid="job-row"' in page and "Announcement emails" in page
    assert "Failed" in page


def test_worker_events_name_their_channel():
    event = record_event("audit.ip_purged", metadata={"purged": 0, "retention_days": 90})
    assert event.channel == Channel.WORKER and event.actor is None
