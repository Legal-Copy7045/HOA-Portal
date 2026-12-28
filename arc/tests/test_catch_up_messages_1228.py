"""Small points left on architectural requests (issues 756, 760 and 777;
D-SWEEP-MESSAGES-1228). Fictional data only."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest

from arc import approval_notice, notify, services
from arc.models import ArcRequest, ArcState
from arc.tests import test_arc
from arc.tests.test_approval_acknowledgement import _approve, _later
from comms.models import HeldMessage, HeldPayload, MailHold
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access

pytestmark = pytest.mark.django_db
w = test_arc.w


def test_one_approval_reminder_waits_in_the_message_hold(w):
    _req, decision = _approve(w)
    with _later(3), mock.patch("comms.mailhold.applies", return_value=True):
        assert approval_notice._waits_in_the_hold(decision.pk) is False
        MailHold.get()
        MailHold.objects.update(on=True, since=decision.decided_at)
        assert approval_notice._waits_in_the_hold(decision.pk) is False
        held = HeldMessage.objects.create(channel="email", kind="notice", area="arc_ack")
        with system_access("t"):
            HeldPayload.objects.create(held=held, source=f"arc_ack:{decision.pk}")
        assert approval_notice._waits_in_the_hold(decision.pk) is True
        with mock.patch.object(approval_notice, "send_reminder") as sent:
            assert approval_notice.run_reminders()["reminded"] == 0
        assert not sent.called
        MailHold.objects.update(on=False)
        with mock.patch.object(approval_notice, "send_reminder", return_value=1) as sent:
            assert approval_notice.run_reminders()["reminded"] == 1


def test_the_committee_is_not_told_the_owner_sent_a_permit_when_the_time_ran_out(w):
    req = mock.Mock(pk=1)
    with mock.patch("comms.threads.notify_staff") as told:
        notify.notify_permit_submitted(req)
        notify.notify_permit_submitted(req, time_ran_out=True)
    assert [c.kwargs["event"] for c in told.call_args_list] == [
        "permit_submitted",
        "permit_to_check",
    ]


def test_a_review_that_ran_out_with_a_permit_on_file_says_so(w, monkeypatch):
    req = test_arc.submitted(w)
    ArcRequest.objects.unscoped("t").filter(pk=req.pk).update(
        review_due_on=datetime.date(2026, 1, 2)
    )
    req.refresh_from_db()
    monkeypatch.setattr(services, "permit_files", lambda r: ["permit.pdf"])
    monkeypatch.setattr(services, "permit_gap", lambda r, files=None: [])
    with mock.patch("arc.notify.notify_permit_submitted") as told:
        assert services.apply_deemed_approvals() == 1
    assert told.call_args.kwargs == {"time_ran_out": True}
    req.refresh_from_db()
    assert req.state == ArcState.PERMIT_REVIEW


def test_an_agenda_item_the_board_reworded_still_gets_the_new_date():
    from core.policy import SYSTEM
    from governance import agenda

    item = agenda.add_item(
        title="ARC request #7",
        description="We look at this fence together.",
        kind="other",
        subject_lot=LotFactory(),
        source=("arc_referral", 7),
        actor=SYSTEM,
    )
    make_member(board=True)
    for day in ("May 4, 2027", "May 9, 2027"):
        new = f" Decide it by {day}: with no decision by then the request is approved."
        agenda.renew_words(item, services._DECIDE_BY, new, after=services._WITH_REFERENCE)
    assert item.description == "We look at this fence together." + new
