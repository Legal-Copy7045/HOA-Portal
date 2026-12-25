"""Scheduled jobs that do several things in a row: one part or one record that
raises never holds up the others; the job still fails at its end so System
status shows it, and the log carries the error's class only."""

import pytest

from core.job_parts import Parts

pytestmark = pytest.mark.django_db


def test_every_part_runs_and_the_first_error_is_raised_at_the_end(caplog):
    ran = []

    def bad():
        raise ValueError("Pat Example, 12 Sample Lane")

    parts = Parts("test_job")
    with caplog.at_level("ERROR", logger="core.job_parts"):
        assert parts.run("one", lambda: ran.append(1) or 3) == 3
        assert parts.run("two", bad) == 0
        assert parts.run("three", lambda: ran.append(3) or 4) == 4
    assert ran == [1, 3]
    with pytest.raises(ValueError):
        parts.finish()
    said = " ".join(str(r.__dict__) for r in caplog.records)
    assert "ValueError" in said and "'part': 'two'" in said and "Pat Example" not in said


def test_nothing_raised_means_finish_is_quiet():
    parts = Parts("test_job")
    parts.run("one", lambda: 1)
    parts.finish()


def test_the_arc_morning_job_goes_on_past_a_part_that_raises(monkeypatch):
    """Returns that raise never stop deemed approvals, lapses, referrals and
    completions that day."""
    from arc import completion, services, tasks

    ran = []

    def bad():
        raise RuntimeError("unexpected")

    monkeypatch.setattr(services, "settle_returns", bad)
    monkeypatch.setattr(tasks, "apply_deemed_approvals", lambda: ran.append("deemed") or 2)
    monkeypatch.setattr(services, "lapse_unresubmitted", lambda: ran.append("lapse"))
    monkeypatch.setattr(services, "refer_short_requests", lambda: ran.append("refer"))
    monkeypatch.setattr(completion, "auto_complete", lambda: ran.append("complete"))
    with pytest.raises(RuntimeError):
        tasks.arc_deemed_approvals(0)
    assert ran == ["deemed", "lapse", "refer", "complete"]


def test_the_board_agenda_job_goes_on_past_a_part_that_raises(monkeypatch):
    from governance import agenda, packet_notice, tasks

    ran = []

    def bad():
        raise RuntimeError("unexpected")

    monkeypatch.setattr(agenda, "close_due", bad)
    monkeypatch.setattr(agenda, "send_reminders", lambda: ran.append("remind") or 1)
    monkeypatch.setattr(packet_notice, "send_due", lambda: ran.append("packet") or 1)
    monkeypatch.setattr(agenda, "sync_sources", lambda: ran.append("sync") or 1)
    with pytest.raises(RuntimeError):
        tasks.board_agenda(0)
    assert ran == ["remind", "packet", "sync"]
