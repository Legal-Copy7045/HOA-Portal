"""Catch-up 0.179.2 (#560, 0.174's leftovers): off-site removals that stopped half way are
finished, results are told exactly once, and the masked test copy keeps no typed word."""

from __future__ import annotations

import datetime
import time
from unittest import mock

import psycopg
import pytest
from django.core.management import call_command
from django.db import connection
from django.utils import timezone

from core import backup_schedule, host_tasks, locks, maskcopy, offsite
from core.models import HostTask, UpdateStatus
from core.tests.test_backup_schedule import _host
from core.tests.test_catch_up_part20_core import _finished_task

pytestmark = pytest.mark.django_db

WHOLE = offsite.BACKUP_FILES


# --- Off-site copies -----------------------------------------------------------------------


class _Listing:
    def __init__(self, found):
        self.found = found

    def get_paginator(self, _name):
        return self

    def paginate(self, Bucket, Prefix):
        return [
            {
                "Contents": [
                    {
                        "Key": f"{Prefix}{stamp}-{name}",
                        "Size": 1024,
                        "LastModified": timezone.now(),
                    }
                    for stamp, names in self.found.items()
                    for name in names
                ]
            }
        ]


def _bucket(monkeypatch, found):
    client = _Listing(found)
    monkeypatch.setattr(offsite, "_reader", lambda read_only=False: client)
    monkeypatch.setattr(offsite, "_client", lambda: client)
    monkeypatch.setattr(offsite, "bucket", lambda: "backups")
    monkeypatch.setattr(offsite, "configured", lambda: True)


def _nights(count, start=datetime.date(2026, 6, 1)):
    return [f"{start + datetime.timedelta(days=n):%Y-%m-%d}T0230Z" for n in range(count)]


def test_a_removal_that_stopped_half_way_is_finished_later(monkeypatch):
    """What was left of it was never listed, so it stayed stored for good."""
    nights = _nights(200)
    old, marked, newest = "2026-06-10T0100Z", "2026-06-11T0100Z", "2026-12-20T0230Z"
    found = dict.fromkeys(nights, WHOLE) | {
        old: ("MANIFEST.json",),
        marked: ("files.tar.enc", offsite.KEEP_FILE),
        newest: ("db.dump.enc",),  # still on its way up
    }
    _bucket(monkeypatch, found)
    whole, kept, parts = offsite.listed()
    assert whole == nights and kept == frozenset() and parts == [old, newest]
    removed = []
    monkeypatch.setattr(offsite, "remove_backup", lambda s: removed.append(s) or (1, 0))
    call_command("prune_offsite_backups")
    assert old in removed and marked not in removed and newest not in removed


def test_a_hold_leaves_what_is_left_of_an_old_backup_too(monkeypatch):
    monkeypatch.setattr(backup_schedule, "plan_for", lambda *a, **k: [])
    assert backup_schedule.unfinished("offsite", _nights(3), ["2025-01-01T0230Z"]) == []


def test_a_safety_backup_is_listed_however_old(monkeypatch):
    nights = _nights(5)
    _bucket(
        monkeypatch,
        {s: (*WHOLE, offsite.KEEP_FILE) if s == nights[0] else WHOLE for s in nights},
    )
    listed = [row["stamp"] for row in offsite.inventory(limit=2)]
    assert listed == [nights[4], nights[3], nights[0]]


def test_every_version_goes_where_they_cannot_be_listed(monkeypatch):
    """Deleting the newest version shows the one before: it stayed stored, off every list."""
    from core.tests.test_offsite_prune_lock import _Refusal

    class Client:
        stored = {name: ["v1", "v2", "v3"] for name in WHOLE}

        def get_paginator(self, _name):
            raise _Refusal("AccessDenied")

        def head_object(self, Bucket, Key):
            versions = self.stored.get(Key.split("Z-", 1)[1])
            if not versions:
                raise _Refusal("404")
            return {"VersionId": versions[-1]}

        def delete_object(self, Bucket, Key, VersionId):
            self.stored[Key.split("Z-", 1)[1]].remove(VersionId)
            return {}

    client = Client()
    monkeypatch.setattr(offsite, "_client", lambda: client)
    monkeypatch.setattr(offsite, "bucket", lambda: "backups")
    assert offsite.remove_backup("2026-11-01T0230Z") == (1, 0)
    assert not any(client.stored.values())


def test_the_nightly_clean_up_asks_the_portal_whether_off_site_is_set_up(tmp_path):
    """Storage set up on Keys and connections leaves the server's file empty: the old
    off-site copies were then never removed, whatever Backup schedule said."""
    log = tmp_path / "docker.log"
    _host(tmp_path, ["2026-06-01T0230Z"], [], docker_log=log)
    calls = log.read_text()
    assert "prune_offsite_backups" in calls


def test_a_hold_on_the_server_keeps_the_off_site_copies_too(tmp_path):
    log = tmp_path / "docker.log"
    out, _left = _host(tmp_path, ["2026-06-01T0230Z"], [], docker_log=log, hold=True)
    assert "prune_offsite_backups" not in log.read_text() and "Off-site: a HOLD file" in out


def test_one_night_removes_no_more_than_the_server_does(monkeypatch, capsys):
    """The first run after storage was set up in the browser could remove hundreds at once."""
    nights = _nights(200)
    _bucket(monkeypatch, dict.fromkeys(nights, WHOLE))
    asked = []

    def remove(stamp):
        asked.append(stamp)
        return (0, 1) if len(asked) <= 5 else (1, 0)  # the lock keeps the first five

    monkeypatch.setattr(offsite, "remove_backup", remove)
    call_command("prune_offsite_backups")
    due = backup_schedule.plan_for("offsite", nights)
    assert asked == due[:36] and len(due) > 36
    assert f"{len(due) - 36} more are left" in capsys.readouterr().out


def test_no_off_site_storage_means_no_off_site_clean_up(monkeypatch, capsys):
    monkeypatch.setattr(offsite, "configured", lambda: False)
    monkeypatch.setattr(offsite, "listed", lambda *a: pytest.fail("nothing to list"))
    call_command("prune_offsite_backups")
    # Task history keeps only the lines that start this way (infra/poc/host-tasks.sh).
    assert capsys.readouterr().out.startswith("Off-site: not set up, nothing to remove")


# --- A server task's result ----------------------------------------------------------------


def _elsewhere():
    d = connection.settings_dict
    return psycopg.connect(
        dbname=d["NAME"], user=d["USER"], password=d["PASSWORD"], host=d["HOST"], port=d["PORT"]
    )


def test_a_lock_held_elsewhere_is_not_waited_for():
    ids = [locks.table_key("t.lock"), locks.row_key(5)]
    with _elsewhere() as other:
        other.execute("SELECT pg_advisory_lock(%s, %s)", ids)
        with locks.held_alone("t.lock", 5) as mine:
            assert mine is False
        with locks.held_alone("t.lock", 6) as mine:
            assert mine is True
    # Gone with the connection, once Postgres has seen it close.
    deadline = time.monotonic() + 10
    while True:
        with locks.held_alone("t.lock", 5) as mine:
            if mine or time.monotonic() > deadline:
                break
        time.sleep(0.05)
    assert mine is True


def test_a_sender_that_stops_half_way_leaves_the_result_to_tell(mailoutbox):
    task = _finished_task()
    with (
        mock.patch("core.task_mail.task_finished", side_effect=SystemExit),
        pytest.raises(SystemExit),
    ):
        host_tasks.notify_finished()
    task.refresh_from_db()
    assert task.notified_at is None
    assert host_tasks.notify_finished() >= 1
    task.refresh_from_db()
    assert task.notified_at is not None


def test_a_result_another_process_is_telling_is_left_to_it():
    task = _finished_task()
    ids = [locks.table_key(host_tasks.NOTIFY_LOCK), locks.row_key(task.pk)]
    with _elsewhere() as other, mock.patch("core.task_mail.task_finished") as send:
        other.execute("SELECT pg_advisory_lock(%s, %s)", ids)
        host_tasks.notify_finished()
    send.assert_not_called()
    assert HostTask.objects.get(pk=task.pk).notified_at is None


def test_an_update_result_is_told_once_and_the_next_one_too():
    from core import task_mail

    UpdateStatus.objects.update_or_create(
        pk=1, defaults={"state": "succeeded", "state_changed_at": timezone.now()}
    )
    with mock.patch("core.task_mail.update_finished", side_effect=task_mail.NotSent):
        host_tasks.notify_finished()
    assert UpdateStatus.objects.get(pk=1).result_notified_at is None
    with mock.patch("core.task_mail.update_finished", return_value=1) as send:
        assert host_tasks.notify_finished() == 1
        assert host_tasks.notify_finished() == 0
        UpdateStatus.objects.filter(pk=1).update(state_changed_at=timezone.now())
        assert host_tasks.notify_finished() == 1
    assert send.call_count == 2


# --- The masked test copy ------------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        {"nickname": "smith"},
        {"who": ["smith", "pat.lee"]},
        {"2": {"12": "smith"}},
        {"account": "4000123412341234"},
        {"phone": "412-555-0100"},
        {"source_ref": "20417", "licence_text": "4411", "policy": "1234-56", "call": "555.0134"},
        ["smith"],
    ],
    ids=["name", "in_a_list", "by_number", "card", "phone", "licence", "alone"],
)
def test_a_lower_case_word_nobody_declared_is_masked(value):
    out = str(maskcopy._json_scrub(value))
    assert not any(
        x in out
        for x in (
            "smith",
            "pat.lee",
            "4000123412341234",
            "555-0100",
            "20417",
            "4411",
            "1234-56",
            "555.0134",
        )
    )


def test_what_the_portal_itself_reads_stays():
    kept = {
        "answers": {"a1": "yes", "a2": "no"},
        "due": "2027-01-15",
        "amount": "1250.00",
        "sha256": "a3" * 32,
        "count": 4,
        "ok": True,
        "kind": "w9",
    }
    assert maskcopy._json_scrub(kept) == kept


def test_every_code_the_portal_writes_stays_readable():
    """The names found by watching what a wide test run stores; a code under a new name is
    replaced on the test copy until it is listed."""
    kept = {
        "agenda_link": "http://localhost:8000/meetings/4/",
        "path": "bank/bank-reconciliations.csv",
        "facts": [{"key": "arc_approved", "kind": "count"}],
        "tags": ["maintenance"],
        "homes": [{"tie": "authorized"}],
        "category_code": "initiation-fees",
        "area_gov_answer": "none_known",
        "12": {"result": "problem"},
        "setting": "wait_hours",
        "entity_type": "c_corp",
        "limit_basis": "occurrence",
    }
    assert maskcopy._json_scrub(kept) == kept


def test_a_numbered_category_code_stays():
    numbered = {"category_code": "5100", "path": "invoices/invoices.csv"}
    assert maskcopy._json_scrub(numbered) == numbered


def test_an_uploaded_files_name_in_an_export_list_is_masked():
    files = [{"path": "documents/invoice-12-1001-1-pat-lee-repair.pdf", "size": 4}]
    assert "pat-lee" not in str(maskcopy._json_scrub({"files": files, "skipped": files}))
