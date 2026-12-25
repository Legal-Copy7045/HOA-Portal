"""Catch-up part 41: inspections know their places by themselves, a missed turn's two emails
are kept apart, a vendor is approved as its page printed it, and the email about a place
taken over is made with the change (#615, #622). Fictional data only."""

# ruff: noqa: F811 - pytest fixtures imported by name

from __future__ import annotations

import datetime
from unittest import mock

import pytest
import time_machine
from django.db import transaction
from procrastinate.contrib.django.models import ProcrastinateJob

from community.models import CommonArea
from core import email as core_email
from operations import inspections, tasks
from operations import vendor_onboarding as vo
from operations import volunteer_calls as calls
from operations import volunteering as vol
from operations.models import Vendor
from operations.tests.test_catch_up_part22_inspections import _change_plan, _filed_problem
from operations.tests.test_catch_up_part37 import _hold, _round
from operations.tests.test_inspections import w as inspections_w  # noqa: F401 - fixture
from operations.tests.test_vendor_no_form import w as vendor_w  # noqa: F401 - fixture
from operations.tests.test_volunteer_kinds import (  # noqa: F401 - fixtures
    FIXED_DAY,
    _ask,
    _feature_on,
    _on_list,
    _person,
    _ready,
    board,
    chair,
    cleanup,
    grounds,
    helpers_list,
    neighbor,
    owner,
)
from operations.tests.test_volunteering import _at, activity  # noqa: F401 - fixture
from operations.volunteering_models import VolunteerNotice

pytestmark = pytest.mark.django_db


def test_of_two_places_with_one_name_only_the_inspected_one_counts(inspections_w):
    w = inspections_w
    basin, name = w["basin"], w["basin"].name
    twin = CommonArea.objects.create(name=name, kind="stormwater")
    _filed_problem(w)
    basin.name = "North basin (demo)"
    basin.save()
    _change_plan(w["plan"], w["board"], places=[basin, twin])
    rows = {p: r for r in inspections.owner_status() for p in r["places"].split(", ")}
    assert rows["North basin (demo)"]["last"] and not rows[name]["last"]


@pytest.mark.usefixtures("fixed_day")
def test_a_missed_turns_two_emails_are_recorded_apart(activity, owner, chair, monkeypatch):
    """The backup list's email failed and the committee's went: only the first is sent again."""
    day = datetime.date(2026, 6, 30)  # ended Jun 28, two days on
    _ready(owner)
    turn = vol.turns(activity)[0]
    vol.take(turn, actor=owner)
    told = []

    def backups(_turn):
        told.append("backups")
        if len(told) == 1:
            core_email._tried.get().failed += 1

    monkeypatch.setattr(vol, "_tell_backups_missed", backups)
    monkeypatch.setattr(vol, "_send", lambda _to, subject, *_a, **_k: told.append(subject))

    def run():
        told_before = len(told)
        with time_machine.travel(_at(day, 8), tick=False):
            vol.send_reminders(day)
        return [t.split(":")[0] for t in told[told_before:]]

    with pytest.raises(tasks.MailNotSent):
        run()
    assert [t.split(":")[0] for t in told] == ["backups", "Not marked done"]
    assert run() == ["backups"]
    assert run() == []
    # One told before the update, with one record for both, is not told again.
    second = vol.turns(activity)[1]
    vol.take(second, actor=owner)
    VolunteerNotice.objects.create(activity=activity, turn=second, kind="not_done")
    day = datetime.date(2026, 7, 7)
    assert not {"backups", "Not marked done"} & set(run())


@pytest.mark.usefixtures("fixed_day")
def test_an_email_about_a_place_taken_over_is_saved_with_the_change(
    helpers_list, owner, neighbor, chair
):
    _on_list(helpers_list, owner, neighbor)
    call = _ask(helpers_list, chair)
    calls.answer(call, come=True, actor=owner)
    _hold(owner)
    jobs = ProcrastinateJob.objects.filter(task_name__endswith="send_volunteer_replaced")
    with transaction.atomic():  # nothing after the commit runs in a test: the job is there
        calls.answer(call, come=True, actor=neighbor)
    assert jobs.get().args == {
        "kind": "call",
        "record_id": call.pk,
        "person_id": _person(owner).pk,
    }


@pytest.mark.usefixtures("fixed_day")
def test_that_email_is_tried_again_when_the_mail_service_failed(helpers_list, owner, chair):
    call = _ask(helpers_list, chair)

    def lost(*_args):
        core_email._tried.get().failed += 1

    args = {"kind": "call", "record_id": call.pk, "person_id": _person(owner).pk}
    with mock.patch.object(calls, "_tell_replaced", lost), pytest.raises(tasks.MailNotSent):
        tasks.send_volunteer_replaced(None, **args)


def test_the_review_page_vouches_for_the_record_it_printed(vendor_w):
    rnd = _round(vendor_w)
    name = rnd.vendor.name  # read, as the page does
    before = vo.approved_version(rnd)
    Vendor.objects.filter(pk=rnd.vendor_id).update(name=f"{name} two")
    assert vo.approved_version(rnd, shown=True) == before != vo.approved_version(rnd)


@pytest.mark.usefixtures("fixed_day")
def test_a_late_try_never_tells_someone_who_is_coming_again(helpers_list, owner, chair):
    """SIR-4799."""
    _on_list(helpers_list, owner)
    call = _ask(helpers_list, chair)
    with mock.patch.object(calls.vol, "_send") as send:
        calls._tell_replaced(call, _person(owner).pk)
        assert send.call_count == 1
        calls.answer(call, come=True, actor=owner)
        send.reset_mock()
        calls._tell_replaced(call, _person(owner).pk)
        assert not send.called
