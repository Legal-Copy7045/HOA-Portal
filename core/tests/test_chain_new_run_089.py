"""0.89.0 (owner on the dev site): after Start a new records integrity run (or
a restore) the new run is verified at once, so System status and the health
check stop showing the old mismatch; the board and the sysadmins are still
told of the new run; a real mismatch in the new run still shows. A result
from before the current run started is never shown as current. The old
mismatch is dated explicitly in the past (no dependence on today's date)."""

from __future__ import annotations

import datetime
import logging
from io import StringIO
from unittest import mock

import pytest
from django.core import mail
from django.core.management import call_command
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import make_member
from core import record_chain
from core.models import ChainEpoch, ChainVerification
from core.tests.ops_pages import ops_page
from core.tests.test_record_chain import AUDIT, _events, _owner_sql

pytestmark = pytest.mark.django_db


@pytest.fixture
def people():
    return {
        "sysadmin": make_member(roles=[Role.SYSADMIN], email="sys089@example.org"),
        "board": make_member(board=True, email="board089@example.org"),
        "owner": make_member(),
    }


def _old_mismatch():
    """The 3:47 AM failed check of the previous run."""
    epoch = record_chain.current_epoch() or ChainEpoch.objects.create(
        epoch="0" * 31 + "1", reason="first", started_at=timezone.now() - datetime.timedelta(days=2)
    )
    assert epoch.started_at < timezone.now() - datetime.timedelta(hours=6)
    return ChainVerification.objects.create(
        ran_at=timezone.now() - datetime.timedelta(hours=6),
        epoch=epoch.epoch,
        ok=False,
        problems=["community_historicalcontactprofile: 2 sealed column(s) no longer exist"],
        chains=1,
        rows=1,
        trigger="nightly",
    )


def _card(client, user) -> str:
    client.force_login(user)
    return ops_page(client, "system_status").content.decode()


def test_the_restart_clears_the_old_mismatch_at_once(
    client, people, django_capture_on_commit_callbacks, caplog
):
    _old_mismatch()
    assert record_chain.health()[0] is False
    _events(2)
    mail.outbox.clear()
    with caplog.at_level(logging.INFO), django_capture_on_commit_callbacks(execute=True):
        out = StringIO()
        call_command("start_record_chain", "--reason", "restart", stdout=out)
    assert "checked: all records match" in out.getvalue()
    last = ChainVerification.objects.order_by("-ran_at", "-id").first()
    assert last.ok and last.trigger == "restart"
    assert last.epoch == record_chain.current_epoch().epoch
    ok, detail = record_chain.health()
    assert ok and detail.startswith("Verified")
    page = _card(client, people["sysadmin"])
    assert "All records match" in page and "Mismatch found" not in page
    # The board and the sysadmins are told of the new run, as the nightly check would.
    told = [m for m in mail.outbox if "started again" in m.subject]
    assert told
    recipients = {a for m in told for a in m.to}
    assert {"sys089@example.org", "board089@example.org"} <= recipients
    # The audit and logs carry no personal data; the nightly check does not tell them again.
    for event in AuditEvent.objects.filter(action__startswith="system.record_chain"):
        assert "@" not in str(event.metadata)
    assert "sys089" not in caplog.text and "board089" not in caplog.text
    assert record_chain.notice_new_epoch() is False


def test_a_real_mismatch_in_the_new_run_still_shows(
    client, people, django_capture_on_commit_callbacks
):
    _old_mismatch()
    events = _events(2)
    record_chain.start_epoch("restart")
    record_chain.seal_all(settle=record_chain.NO_WAIT, tables=[AUDIT])
    _owner_sql(
        AUDIT, "UPDATE audit_auditevent SET outcome = 'failure' WHERE id = %s", [events[0].pk]
    )
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        result = record_chain.check_new_run("restart")
    assert result is not None and result.ok is False
    ok, detail = record_chain.health()
    assert not ok and "Mismatch found" in detail
    assert "Mismatch found" in _card(client, people["sysadmin"])
    assert any("mismatch" in m.subject for m in mail.outbox)
    audit = AuditEvent.objects.filter(action="system.record_chain_mismatch").latest("id")
    assert "@" not in str(audit.metadata)


def test_without_a_check_the_card_says_the_new_run_started(client, people):
    _old_mismatch()
    with mock.patch.object(record_chain, "verify", side_effect=RuntimeError("busy")):
        assert record_chain.check_new_run("restart") is None
    record_chain.start_epoch("restart")
    ok, detail = record_chain.health()
    assert ok and "A new records integrity run started" in detail
    assert "the next check confirms it" in detail
    page = _card(client, people["sysadmin"])
    assert 'data-testid="chain-new-run"' in page and "Mismatch found" not in page
    overview = record_chain.overview()
    assert overview["last"] is None and overview["new_run"] is not None


def test_system_status_stays_closed_to_owners(client, people):
    _old_mismatch()
    client.force_login(people["owner"])
    assert ops_page(client, "system_status").status_code in (403, 404)


def test_a_new_run_never_checked_fails_the_health_check_after_the_stale_window(client, people):
    """Security review C-4: with no verification since the new run started,
    the alarm comes back after STALE_HOURS; the card says so and keeps the
    mismatch from before the new run."""
    _old_mismatch()
    record_chain.start_epoch("restart")
    assert record_chain.health()[0] is True
    later = timezone.now() + datetime.timedelta(hours=record_chain.STALE_HOURS + 1)
    with mock.patch("django.utils.timezone.now", return_value=later):
        ok, detail = record_chain.health()
        assert not ok and "has not been checked since" in detail
        page = _card(client, people["sysadmin"])
    assert 'data-testid="chain-before-run"' in page
    assert "Last result before the new run: mismatch on" in page
    assert "check the background worker" in page


def test_the_card_names_the_mismatch_before_the_new_run(client, people):
    _old_mismatch()
    record_chain.start_epoch("restart")
    overview = record_chain.overview()
    assert overview["before_run"] is not None and overview["stale"] is False
    page = _card(client, people["sysadmin"])
    assert 'data-testid="chain-before-run"' in page and "the next check confirms it" in page


def test_the_restart_task_is_a_row_of_the_approval_rules_page():
    from core import approval_rules as ar

    assert "a new records integrity run" in ar.REGISTRY["server.guarded_task"].name
