"""The quarterly recovery test counts as the restore drill once the board says so
(D-TEST-IS-DRILL)."""

from __future__ import annotations

import datetime

import pytest
from django.core.management import call_command
from django.utils import timezone

from community.tests.factories import make_member
from core import dr_test, health, host_tasks
from core.models import DrTest, Heartbeat
from operations import standing
from operations.standing_specs import RESTORE_TEST
from operations.tests.standing_helpers import turn_on

pytestmark = pytest.mark.django_db


def recovery_test(days, outcome="passed"):
    when = timezone.now() - datetime.timedelta(days=days)
    return DrTest.objects.create(trigger="scheduled", outcome=outcome, recorded_at=when)


@pytest.fixture
def backups(settings):
    settings.DEPLOYMENT_STAGE = "production"
    settings.BACKUP_S3_BUCKET = "oak-creek-backups"
    for kind in ("local", "offsite"):
        call_command("backup_heartbeat", "--kind", kind)


def allow():
    return turn_on(RESTORE_TEST, by=make_member(board=True), second=make_member(board=True))


def test_a_passed_test_counts_for_a_quarter_and_a_little(backups):
    test = recovery_test(95)
    assert not health._backups()[0]  # off: only the drill counts
    allow()
    assert health._backups()[0]
    assert host_tasks.backups_overview()["drill"] == test.recorded_at
    assert "Recovery test: passed" in dr_test.recent()[0][1]


@pytest.mark.parametrize("days,outcome", [(100.01, "passed"), (3, "failed")])
def test_a_late_or_failed_test_doesnt(backups, days, outcome):
    recovery_test(days, outcome)
    allow()
    ok, detail = health._backups()
    assert not ok and "restore drill" in detail


def test_the_proof_that_counts_longest_is_used(backups):
    test = recovery_test(98)
    allow()
    drill = timezone.now() - datetime.timedelta(days=91)
    Heartbeat.objects.create(name=health.RESTORE_DRILL_BEAT, at=drill)
    assert health.last_drill() == (test.recorded_at, 100) and health._backups()[0]
    drill = timezone.now() - datetime.timedelta(days=5)
    Heartbeat.objects.filter(name=health.RESTORE_DRILL_BEAT).update(at=drill)
    assert health.last_drill() == (drill, 90)


def test_it_cant_be_turned_on_before_a_test_passed(settings, monkeypatch):
    member = make_member(board=True)
    settings.BACKUP_S3_BUCKET = ""
    with pytest.raises(standing.StandingError, match="not set up"):
        standing.propose(RESTORE_TEST, actor=member)
    for name in ("configured", "read_only_configured"):
        monkeypatch.setattr(f"core.offsite.{name}", lambda: True)
    with pytest.raises(standing.StandingError, match="No recovery test"):
        standing.propose(RESTORE_TEST, actor=member)
    recovery_test(1)
    assert standing.propose(RESTORE_TEST, actor=member)
