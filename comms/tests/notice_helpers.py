"""Test helpers for owner notices (0.83.0): a notice goes out only when a
board member other than the one who drafted it approves it, so these name a
fresh second board member as the approver and send the emails at once."""

from __future__ import annotations

from unittest import mock

from community.tests.factories import make_member


def send_meeting_notice(meeting, *, actor):
    from governance import agenda
    from governance import services as gov
    from governance.models import OWNER_MEETING_KINDS

    # An owner meeting's notice lists its items (68 Pa.C.S. § 5308(a)).
    if meeting.kind in OWNER_MEETING_KINDS and not gov.notice_agenda(meeting):
        agenda.add_item(title="Treasurer's report", meeting=meeting, actor=actor)
    with mock.patch("core.background._defer"):
        return gov.send_notice(meeting, actor=actor, approver=make_member(board=True))


def send_sa_notice(sa, *, actor):
    from ledger import special_assessments as sa_service

    with mock.patch("core.background._defer"):
        return sa_service.send_notice(sa, actor=actor, approver=make_member(board=True))


def send_budget_notice(budget, *, stage, actor):
    from ledger import services as ledger

    with mock.patch("core.background._defer"):
        return ledger.send_budget_notice(
            budget, stage=stage, actor=actor, approver=make_member(board=True)
        )
