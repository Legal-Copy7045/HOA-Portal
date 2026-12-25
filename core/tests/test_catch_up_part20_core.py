"""Catch-up 0.174, the server side: a job that finished is never put back in the queue,
backups made since a legal hold are kept whatever the time zone, a demo reseed never
carries an approval over to another record, and a seeded login someone set up is theirs."""

from __future__ import annotations

import datetime
from types import SimpleNamespace
from unittest import mock

import pytest
from allauth.mfa.models import Authenticator
from django.utils import timezone

from community.models import Role
from community.tests.factories import make_member
from core import background, backup_schedule, demo_mode, keep_config
from core.models import ApprovalRuleUse, BackgroundRun, DemoPersona
from core.tests import test_background as jobs

pytestmark = pytest.mark.django_db

board = jobs.board
_clear = jobs._clear


@pytest.mark.parametrize("key", ["resumable", "once"])
def test_a_job_that_finished_during_the_sweep_stays_finished(board, monkeypatch, key):
    if key == "resumable":
        run, _, _ = jobs._start(board, n=2)
    else:
        with mock.patch("core.background._defer"):
            run, _ = background.start("test.service", actor=board, key="c")
    old = timezone.now() - datetime.timedelta(minutes=background.STALL_MINUTES + 1)
    BackgroundRun.objects.filter(pk=run.pk).update(state="running", updated_at=old)
    real = background._load

    class Kinds(dict):
        def get(self, name, default=None):
            # The worker finishes just after the sweep has read the run.
            BackgroundRun.objects.filter(pk=run.pk).update(
                state="done", message="All done", updated_at=timezone.now()
            )
            return dict.get(self, name, default)

    real()
    monkeypatch.setattr(background, "_load", lambda: None)
    monkeypatch.setattr(background, "KINDS", Kinds(background.KINDS))
    with mock.patch("core.background._defer") as defer:
        assert background.resume_stalled() == 0
    defer.assert_not_called()
    run.refresh_from_db()
    assert (run.state, run.message) == ("done", "All done")


@pytest.mark.parametrize(
    ("zone", "placed", "first_kept"),
    [
        # Midnight in Sydney on December 1 is still November 30 in the backups' UTC stamps.
        ("Australia/Sydney", "2026-11-30T13:05:00+00:00", datetime.date(2026, 11, 30)),
        # Late evening at home is already the next day in UTC: the earlier day counts.
        ("America/New_York", "2026-12-01T03:30:00+00:00", datetime.date(2026, 11, 30)),
    ],
)
def test_a_legal_hold_keeps_every_backup_made_since(monkeypatch, zone, placed, first_kept):
    from documents import retention

    hold = SimpleNamespace(placed_at=datetime.datetime.fromisoformat(placed))
    monkeypatch.setattr(retention, "active_holds", lambda: [hold])
    with timezone.override(zone):
        assert backup_schedule.hold_since() == first_kept


def test_a_reseed_keeps_no_approval_about_a_record_it_replaces():
    user = make_member(board=True)
    invoice = ApprovalRuleUse.objects.create(
        key="invoice.approve",
        basis="rule",
        action="invoice.approve",
        target_type="operations.invoice",
        target_id="7",
        by=user,
    )
    action = ApprovalRuleUse.objects.create(
        key="delayed.agree",
        basis="rule",
        action="delayed.agree",
        target_type="core.delayedaction",
        target_id="3",
        by=user,
    )
    rows = keep_config._rows(ApprovalRuleUse, set(), {"core.DelayedAction": {3}}, {})
    assert action in rows and invoice not in rows


def test_a_seeded_login_someone_set_up_is_no_longer_a_persona_to_change(monkeypatch):
    seeded, real = make_member(board=True), make_member(board=True)
    seeded.set_unusable_password()
    seeded.save()
    Authenticator.objects.filter(user=seeded).delete()  # as the seed leaves a persona
    DemoPersona.objects.create(user=seeded, key="t", label="Test persona")
    monkeypatch.setattr(demo_mode, "current", lambda: SimpleNamespace(real_user_id=real.pk))
    demo_mode.refuse_real_target(user_id=seeded.pk)  # allowed: only the demo uses it
    seeded.set_password("a-long-test-password")
    seeded.save()
    with pytest.raises(Exception, match=demo_mode.REAL_TARGET_MESSAGE[:30]):
        demo_mode.refuse_real_target(user_id=seeded.pk)


# --- A server task's result nobody was told ------------------------------------------------


def _finished_task(hours_ago=0):
    from core.models import HostTask

    return HostTask.objects.create(
        kind=HostTask.Kind.BACKUP,
        state="succeeded",
        requested_by=make_member(roles=[Role.SYSADMIN]),
        finished_at=timezone.now() - datetime.timedelta(hours=hours_ago),
    )


def test_a_result_the_mail_service_refused_is_sent_on_the_next_run(mailoutbox):
    from core import host_tasks

    task = _finished_task()
    with mock.patch(
        "django.core.mail.EmailMessage.send", side_effect=OSError("the mail service is away")
    ):
        assert host_tasks.notify_finished() == 0
    task.refresh_from_db()
    assert task.notified_at is None
    assert host_tasks.notify_finished() >= 1
    task.refresh_from_db()
    assert task.notified_at is not None and mailoutbox
    told = len(mailoutbox)
    assert host_tasks.notify_finished() == 0 and len(mailoutbox) == told  # once


def test_a_result_is_not_tried_for_ever():
    from core import host_tasks

    task = _finished_task(hours_ago=30)
    with mock.patch("django.core.mail.EmailMessage.send", side_effect=OSError("away")):
        host_tasks.notify_finished()
    task.refresh_from_db()
    assert task.notified_at is not None


def test_the_worker_tries_the_result_again_without_another_task(mailoutbox):
    from core import tasks

    task = _finished_task()
    assert tasks.host_task_results(0) >= 1
    task.refresh_from_db()
    assert task.notified_at is not None and mailoutbox


def test_an_approval_about_a_kept_record_of_any_table_is_kept():
    labels = [label for label, _ in keep_config.CONFIG_MODELS]
    assert labels[-2:] == ["core.ApprovalRuleUse", "core.SoloApproval"]


def test_the_off_site_list_says_which_backups_are_kept():
    from core import backup_points

    stamp = "2026-11-01T0230Z"
    backup_points.save_offsite([{"stamp": stamp, "size_kb": 5, "version": "0.174.0", "kept": True}])
    assert [(p.stamp, p.kept) for p in backup_points.inventory()["offsite"]] == [(stamp, True)]


def test_a_budget_changed_since_the_page_opened_is_not_approved():
    from operations import capital_projects as projects
    from operations.models_options import CapitalProject, Funding

    member = make_member(board=True)
    project = CapitalProject.objects.create(
        title="Basin repair",
        funding=Funding.RESERVE,
        budget_cents=2_000_000,
        resolution_ref="2026-04",
        required_approvals=2,
        created_by=make_member(board=True),
    )
    from operations import batch_approvals

    seen = batch_approvals._project_version(project.pk)
    CapitalProject.objects.filter(pk=project.pk).update(budget_cents=6_000_000)
    with pytest.raises(projects.ProjectError, match="changed after this page opened"):
        batch_approvals._capital_project(project.pk, "approve", "", member, None, seen=seen)
    assert not project.approvals.exists()
    seen = batch_approvals._project_version(project.pk)
    batch_approvals._capital_project(project.pk, "approve", "", member, None, seen=seen)
    assert project.approvals.get().budget_cents == 6_000_000
