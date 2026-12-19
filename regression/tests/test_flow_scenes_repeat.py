"""The walk retries a failed flow once on the same data (D-WALK-LOWS); the statements_mail and
base_calendar scenes can be set again after an earlier try (catch-up #260), so their retry is
judged like every other flow's (D-TIMING). Fictional data only."""

from __future__ import annotations

import datetime

import pytest

from comms import paper_statements, papermail, service_send
from comms.tests.test_print_mail import w  # noqa: F401  (fixture)
from community import services as community
from community.tests.factories import make_member
from core.policy import SYSTEM
from governance import opcal
from regression import run as run_py
from regression.flows import scene_base_calendar, scene_statements_mail

FIXED_DAY = datetime.date(2026, 10, 5)
pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]


def test_no_flow_is_left_that_a_retry_cannot_set_up_again():
    assert not run_py.NOT_REPEATABLE


def test_the_base_calendar_scene_picks_lines_not_confirmed_by_an_earlier_try():
    community.set_rule(
        key="opcal.board_meetings", value="monthly", citation="Bylaws §3.6", actor=SYSTEM
    )
    board = make_member(board=True)
    seen = set()
    for _try in range(3):
        facts = scene_base_calendar.setup(None)
        plan = {ln.key: ln for ln in opcal.plan(facts["year"]).lines}
        for key in (facts["meeting_key"], facts["publication_key"]):
            assert plan[key].selectable, key
            assert (facts["year"], key) not in seen
            seen.add((facts["year"], key))
        assert plan[facts["meeting_key"]].status == "new"
        opcal.confirm(
            facts["year"],
            [facts["meeting_key"], facts["publication_key"]],
            actor=board,
            location="Community room (fictional)",
        )


def test_the_base_calendar_scene_says_so_when_nothing_is_left(monkeypatch):
    monkeypatch.setattr(scene_base_calendar, "_lines", lambda plan: None)
    with pytest.raises(RuntimeError, match="no fiscal year"):
        scene_base_calendar.setup(None)


def test_the_statements_scene_finishes_a_send_an_earlier_try_left_waiting(w, monkeypatch):  # noqa: F811
    mailing = papermail.create_mailing(
        actor=w["board"],
        defaults=papermail.source_defaults(),
        subject="Statements (fictional)",
        body="Your statement.",
        everyone=True,
        lot_id=None,
    )
    service_send.queue(mailing, actor=w["board"], category=w["postage"])
    assert service_send.pending(mailing) is not None
    monkeypatch.setattr(paper_statements, "batch_for", lambda key: mailing)
    scene_statements_mail._finish_earlier_try()
    # Sent in test mode by the faked worker: closed as not sent, so the month is free again.
    assert service_send.pending(mailing) is None
    assert papermail.closing_event(mailing).kind == "discarded"


def test_the_statements_scene_leaves_a_batch_without_a_waiting_send(w, monkeypatch):  # noqa: F811
    mailing = papermail.create_mailing(
        actor=w["board"],
        defaults=papermail.source_defaults(),
        subject="Statements (fictional)",
        body="Your statement.",
        everyone=True,
        lot_id=None,
    )
    monkeypatch.setattr(paper_statements, "batch_for", lambda key: mailing)
    scene_statements_mail._finish_earlier_try()
    assert papermail.closing_event(mailing) is None
