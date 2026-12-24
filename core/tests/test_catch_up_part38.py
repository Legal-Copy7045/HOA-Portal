"""Catch-up 0.179.6 (#589, #590): steps one board member finishes alone always ask for the check
and are recorded, the scan reader stops what a request left running, and Backup schedule counts
every off-site copy. Fictional data only."""

from __future__ import annotations

import os
import subprocess  # nosec B404
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.core.exceptions import PermissionDenied

from comms import inbox, inbox_receive, thread_anonymity
from comms.tests.test_inbox_receiving import setup  # noqa: F401
from comms.tests.test_thread_people import two_homeowners, w  # noqa: F401
from comms.threads import ThreadError
from core import approval_rules, backup_points, backup_schedule, delayed, offsite, pdf_reader
from core.models import ApprovalRuleUse, DelayedAction
from core.tests.test_catch_up_part32 import CHECK, _one
from core.tests.test_check_asked import two_people  # noqa: F401
from core.tests.test_sole_board import fresh, stale

pytestmark = pytest.mark.django_db


def _uses(key):
    return list(ApprovalRuleUse.objects.filter(key=key).values_list("basis", flat=True))


def test_removing_originals_alone_asks_for_the_check(setup):  # noqa: F811
    board = setup["board"]
    _one(inbox_receive.PURGE_RULE)
    with pytest.raises(inbox.InboxError, match=CHECK):
        inbox_receive.purge_originals(6, board, request=stale(board))
    assert _uses(inbox_receive.PURGE_RULE) == []
    inbox_receive.purge_originals(6, board, request=fresh(board))
    assert _uses(inbox_receive.PURGE_RULE) == [approval_rules.BASIS_RULE]


def test_turning_anonymous_mode_off_alone_asks_for_the_check(two_homeowners):  # noqa: F811
    board, req = two_homeowners["board"], two_homeowners["req"]
    thread_anonymity.turn_on("request", req, actor=board)
    _one(thread_anonymity.RULE)
    with pytest.raises(ThreadError, match=CHECK):
        thread_anonymity.turn_off("request", req, actor=board, request=stale(board))
    assert thread_anonymity.is_on("request", req.pk)
    thread_anonymity.turn_off("request", req, actor=board, request=fresh(board))
    assert not thread_anonymity.is_on("request", req.pk)
    assert _uses(thread_anonymity.RULE) == [approval_rules.BASIS_RULE]


def test_a_proposal_that_takes_effect_at_once_asks_for_the_check(w, two_people):  # noqa: F811
    board, kind = w["board"], "t.at_once"
    done = []
    rule = thread_anonymity.RULE
    _one(rule)
    delayed._handlers()
    delayed.register(
        kind, delayed.Handler(apply=lambda a: done.append(a) or "", url=lambda a: "", rule_key=rule)
    )
    asked = {"actor": board, "summary": "Something", "delay_hours": 0}
    try:
        with pytest.raises(PermissionDenied, match=CHECK):
            delayed.propose(kind, request=stale(board), **asked)
        assert not done and not DelayedAction.objects.filter(kind=kind).exists()
        delayed.propose(kind, request=fresh(board), **asked)
        assert len(done) == 1 and _uses(rule) == [approval_rules.BASIS_RULE]
    finally:
        delayed.HANDLERS.pop(kind)


# --- The scan reader ------------------------------------------------------------------------


def test_only_what_a_request_left_running_is_stopped():
    #        1 the container's first process, 7 the reader; 20 and 21 left behind (21 started by
    #        20); 30 and 31 a health check started from outside, with no parent in here.
    parents = {1: 0, 7: 1, 20: 1, 21: 20, 30: 0, 31: 30, 40: 7}
    assert pdf_reader.leftovers(parents, 7) == {20, 21, 40}
    assert pdf_reader.leftovers({1: 0, 7: 1, 30: 0}, 7) == set()


def test_leftovers_are_cleared_once_nothing_runs_and_only_in_the_container(tmp_path, monkeypatch):
    cleared = []
    monkeypatch.setattr(pdf_reader, "clear_leftovers", lambda: cleared.append(True))
    for alone in (True, False):
        server = pdf_reader._Server(os.path.join(tmp_path, f"{alone}.s"), alone=alone)
        try:
            with server.one_more():
                with server.one_more():
                    pass
                assert not cleared  # the other request still runs
        finally:
            server.server_close()
        assert len(cleared) == (1 if alone else 0)
        cleared.clear()


def test_the_reader_stops_a_program_that_left_its_session(monkeypatch):
    killed, running = [], {1: 0, 7: 1, 20: 1}

    def kill(pid, sig):
        killed.append(pid)
        running.pop(pid)

    monkeypatch.setattr(pdf_reader, "_parents", lambda: dict(running))
    monkeypatch.setattr(pdf_reader, "os", SimpleNamespace(getpid=lambda: 7, kill=kill))
    assert pdf_reader.clear_leftovers() == 1 and killed == [20]


def test_the_list_of_processes_is_read(monkeypatch):
    assert pdf_reader._parents()[os.getpid()] == os.getppid()


def test_a_program_whose_first_thread_ended_is_still_seen():
    """0.179.6 review, EXP-002: it reads as ended (Z) while another thread runs on."""
    code = (
        "import ctypes, threading, time\n"
        "threading.Thread(target=time.sleep, args=(60,)).start()\n"
        "print('up', flush=True)\n"
        "ctypes.CDLL(None).pthread_exit(None)\n"
    )
    child = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE)  # noqa: S603  # nosec B603
    try:
        child.stdout.readline()
        for _ in range(100):
            stat = Path(f"/proc/{child.pid}/stat").read_text().rpartition(")")[2].split()[0]
            if stat == "Z":
                break
            time.sleep(0.05)
        assert stat == "Z" and child.pid in pdf_reader._parents()
    finally:
        child.kill()
        child.wait()
        child.stdout.close()


# --- Off-site copies ------------------------------------------------------------------------


def test_the_schedule_counts_every_off_site_copy(monkeypatch):
    stamps = [f"2025-{m:02d}-{d:02d}T0230Z" for m in range(1, 5) for d in range(1, 26)]
    files = [
        {"Key": f"{offsite.PREFIX}{s}-{name}", "Size": 1024}
        for s in stamps
        for name in offsite.BACKUP_FILES
    ]
    client = SimpleNamespace(
        get_paginator=lambda _name: SimpleNamespace(paginate=lambda **_kw: [{"Contents": files}])
    )
    monkeypatch.setattr(offsite, "_reader", lambda read_only: client)
    monkeypatch.setattr(offsite, "bucket", lambda: "b")
    older = []
    rows = offsite.inventory(older=older)
    assert len(rows) == 60 and len(older) == 40
    backup_points.save_offsite(rows, older=older)
    assert len(backup_points.inventory()["offsite"]) == 60
    planned = backup_schedule.will_keep()["offsite"]
    assert planned["have"] == 100
    assert set(planned["keep"]) | set(planned["remove"]) == set(stamps)
    backup_points.save_offsite(None, "away")  # the last good list stays whole
    assert backup_schedule.will_keep()["offsite"]["have"] == 100
