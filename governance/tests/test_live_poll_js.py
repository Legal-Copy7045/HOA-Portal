"""live-poll.js never loses typing (0.90.0, D195): the node unit tests of
its dirty check, and a real browser on the live meeting (Playwright, when
the machine has it): type, leave the field, wait for more than three
refreshes, the text is still there; submit, updates resume; the chair's
change still reaches the other members."""

from __future__ import annotations

import datetime
import os
import pathlib
import shutil
import subprocess
import time

import pytest
from django.conf import settings
from django.test import Client
from django.utils import timezone

HERE = pathlib.Path(__file__).resolve().parent / "js"
ROOT = HERE.parents[2]
LIMIT = 3 * 3600  # never a short limit (development.md)
NODE = shutil.which("node") or "node"


def _node_has_playwright() -> bool:
    if shutil.which("node") is None:
        return False
    probe = subprocess.run(  # noqa: S603  # nosec B603
        [NODE, "-e", "require('playwright')"],
        capture_output=True,
        timeout=LIMIT,
        check=False,
        cwd=ROOT,
    )
    return probe.returncode == 0


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_the_dirty_check_unit_tests_pass():
    run = subprocess.run(  # noqa: S603  # nosec B603
        [NODE, "--test", str(HERE / "live_poll.test.js")],
        capture_output=True,
        text=True,
        timeout=LIMIT,
        check=False,
        cwd=ROOT,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert "# fail 0" in run.stdout


def _session(user, *, fresh: bool) -> str:
    from core import fresh_mfa

    c = Client()
    c.force_login(user)
    if fresh:
        session = c.session
        session[fresh_mfa.SESSION_KEY] = [{"method": "mfa", "type": "totp", "at": time.time()}]
        session.save()
    return c.cookies[settings.SESSION_COOKIE_NAME].value


@pytest.mark.skipif(not _node_has_playwright(), reason="Playwright is not installed for node")
@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_typing_survives_the_refresh_in_a_real_browser(live_server):
    from community.tests.factories import LotFactory, make_member
    from governance import agenda, live_meeting
    from governance import services as governance
    from governance.models import Meeting

    board = [
        make_member(board=True, lots=[LotFactory(street_address=f"{n} Birch Way")])
        for n in (1, 2, 3)
    ]
    m = governance.create_meeting(
        title="Board meeting",
        kind="board",
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=5),
        actor=board[0],
    )
    Meeting.objects.filter(pk=m.pk).update(starts_at=timezone.now() - datetime.timedelta(minutes=5))
    m.refresh_from_db()
    item = agenda.add_item(
        title="Annual owners' meeting",
        kind="other",
        meeting=m,
        needs_decision=True,
        motion_text="Moved: hold it on February 16.",
        actor=board[0],
    )
    live_meeting.start(m, actor=board[0])
    live_meeting.set_current_item(m, item.pk, actor=board[0])
    env = {
        **os.environ,
        "LIVE_BASE": live_server.url,
        "LIVE_MEETING": str(m.pk),
        "LIVE_COOKIE_NAME": settings.SESSION_COOKIE_NAME,
        "LIVE_CHAIR_SESSION": _session(board[0], fresh=True),
        "LIVE_MEMBER_SESSION": _session(board[1], fresh=True),
    }
    run = subprocess.run(  # noqa: S603  # nosec B603
        [NODE, str(HERE / "live_poll_browser.js")],
        capture_output=True,
        text=True,
        timeout=LIMIT,
        check=False,
        cwd=ROOT,
        env=env,
    )
    assert run.returncode == 0 and "OK" in run.stdout, run.stdout + run.stderr
