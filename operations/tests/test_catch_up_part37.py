"""Catch-up 0.179.5 (#580): a vendor is approved as the page showed it, and the places of
volunteers whose login is on hold end openly. Fictional data only."""

from __future__ import annotations

import datetime
from datetime import time
from unittest import mock

import pytest
from django.urls import reverse

from audit.models import AuditEvent
from community.services import set_rule
from core import batch_decisions
from core.policy import SYSTEM
from core.scoping import system_access
from operations import tasks
from operations import vendor_onboarding as vo
from operations import volunteer_calls as calls
from operations import volunteer_shifts as shifts
from operations import volunteering as vol
from operations.models import Vendor
from operations.tests.test_vendor_no_form import _add, _client
from operations.tests.test_vendor_no_form import w as vendor_w  # noqa: F401
from operations.tests.test_vendor_onboarding import fresh_request
from operations.tests.test_volunteer_kinds import (  # noqa: F401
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
    shift,
)
from operations.volunteering_models import VolunteerCallAnswer

pytestmark = pytest.mark.django_db


# --- Vendors ---------------------------------------------------------------------------------


def _round(w):
    from operations.models import OnboardingRound

    _add(w)
    with system_access("t"):
        return OnboardingRound.objects.get()


def test_a_vendor_changed_while_its_page_was_open_is_read_again(vendor_w):  # noqa: F811
    w = vendor_w
    rnd = _round(w)
    page = _client(w["b1"]).get(reverse("vendor_onboarding_review", args=[rnd.pk]))
    seen = vo.approved_version(rnd)
    assert f'name="seen" value="{seen}"' in page.content.decode()
    Vendor.objects.filter(pk=rnd.vendor_id).update(name="Another Name (demo)")
    with pytest.raises(vo.OnboardingError, match="changed after this page opened"):
        vo.approve(rnd, actor=w["b1"], request=fresh_request(w["b1"]), seen=seen)
    assert not vo.approvers(vo.latest_submission(rnd))
    vo.approve(rnd, actor=w["b1"], request=fresh_request(w["b1"]), seen=vo.approved_version(rnd))
    assert vo.approvers(vo.latest_submission(rnd)) == {w["b1"].pk}


def test_the_decisions_page_compares_it_too(vendor_w):  # noqa: F811
    w = vendor_w
    rnd = _round(w)
    (item,) = [i for i in vo.my_items(w["b2"]) if i.decision == ("vendor_activation", rnd.pk)]
    assert item.seen == vo.approved_version(rnd)
    row = batch_decisions.Decision("vendor_activation", rnd.pk, "approve", seen=item.seen)
    Vendor.objects.filter(pk=rnd.vendor_id).update(name="Another Name (demo)")
    (outcome,) = batch_decisions.record_all([row], actor=w["b2"], request=fresh_request(w["b2"]))
    assert not outcome.ok and not vo.approvers(vo.latest_submission(rnd))


def test_expired_and_low_insurance_is_said_where_a_vendor_is_approved(vendor_w):  # noqa: F811
    set_rule(
        key="vendor.min_general_liability_cents",
        value="100000000",
        citation="Board resolution",
        actor=SYSTEM,
    )
    low, expired = vo.coverage_gaps(
        {"coi_gl_amount_cents": 50000000, "coi_auto_expires": "2020-01-31"}
    )
    assert "below the board's minimum" in low[0] and "Auto liability" in expired[0]
    assert vo.coverage_gaps({}) == ([], [])


# --- Volunteers ------------------------------------------------------------------------------


@pytest.fixture
def _day(fixed_day):
    return fixed_day


def _worker():
    """The email is a job made with the change (#622): run as the worker would."""
    job = tasks.send_volunteer_replaced
    return mock.patch.object(job, "defer", side_effect=lambda **kw: job(None, **kw))


def _hold(user):
    type(user).objects.filter(pk=user.pk).update(is_active=False)


@pytest.mark.usefixtures("_day")
def test_taking_a_shift_place_over_is_audited_and_told(
    shift,  # noqa: F811
    owner,  # noqa: F811
    neighbor,  # noqa: F811
    chair,  # noqa: F811
    mailoutbox,
    django_capture_on_commit_callbacks,
):
    shift.people_needed = 1
    shift.save(update_fields=["people_needed"])
    _ready(owner, neighbor)
    shifts.join(shift, actor=owner)
    _hold(owner)
    mailoutbox.clear()
    with _worker(), django_capture_on_commit_callbacks(execute=True):
        shifts.join(shift, actor=neighbor)
    event = AuditEvent.objects.get(action="volunteer.shift_place_ended")
    assert event.actor_id == neighbor.pk
    (message,) = [m for m in mailoutbox if owner.email in m.to + m.bcc]
    assert "off a shift" in message.subject and "/volunteering/" not in message.body


@pytest.mark.usefixtures("_day")
def test_a_yes_taken_over_is_audited_told_and_no_answer_of_theirs(
    helpers_list,  # noqa: F811
    owner,  # noqa: F811
    neighbor,  # noqa: F811
    chair,  # noqa: F811
    mailoutbox,
    django_capture_on_commit_callbacks,
):
    _on_list(helpers_list, owner, neighbor)
    call = _ask(helpers_list, chair)
    calls.answer(call, come=True, actor=owner)
    _hold(owner)
    mailoutbox.clear()
    with _worker(), django_capture_on_commit_callbacks(execute=True):
        calls.answer(call, come=True, actor=neighbor)
    assert AuditEvent.objects.filter(action="volunteer.call_answer_ended").count() == 1
    (message,) = [m for m in mailoutbox if owner.email in m.to + m.bcc]
    assert "You don't need to come" in message.subject and "/volunteering/" not in message.body
    with system_access("t"):
        theirs = VolunteerCallAnswer.objects.get(call=call, person_id=_person(owner).pk)
    assert theirs.ended_at is not None and theirs.coming is False


@pytest.mark.usefixtures("_day")
def test_a_yes_for_today_stays_when_its_helper_leaves_the_list(
    helpers_list,  # noqa: F811
    owner,  # noqa: F811
    neighbor,  # noqa: F811
    chair,  # noqa: F811
    mailoutbox,
    django_capture_on_commit_callbacks,
):
    """A request for today with no time may have been done already."""
    _on_list(helpers_list, owner, neighbor)
    today = _ask(helpers_list, chair, needed_on=FIXED_DAY)
    later = _ask(helpers_list, chair, needed_on=FIXED_DAY + datetime.timedelta(days=3))
    evening = _ask(helpers_list, chair, needed_on=FIXED_DAY, needed_time=time(23, 30))
    for call in (today, later, evening):
        calls.answer(call, come=True, actor=owner)
    mailoutbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        calls.remove_helper(helpers_list, person_id=_person(owner).pk, actor=chair)
    with system_access("t"):
        rows = {a.call_id: a.coming for a in VolunteerCallAnswer.objects.all()}
    assert rows == {today.pk: True, later.pk: False, evening.pk: False}
    (message,) = [m for m in mailoutbox if owner.email in m.to + m.bcc]
    assert f"You are still down for {calls.when(today)}:" in message.body
    assert calls.when(evening) not in message.body


@pytest.mark.usefixtures("_day")
def test_a_yes_for_work_already_begun_is_not_taken_over(
    helpers_list,  # noqa: F811
    owner,  # noqa: F811
    neighbor,  # noqa: F811
    chair,  # noqa: F811
    mailoutbox,
):
    _on_list(helpers_list, owner, neighbor)
    call = _ask(helpers_list, chair, needed_on=FIXED_DAY)
    calls.answer(call, come=True, actor=owner)
    _hold(owner)
    calls.answer(call, come=True, actor=neighbor)
    with system_access("t"):
        assert VolunteerCallAnswer.objects.filter(call=call, coming=True).count() == 2


def test_only_the_replaced_are_reached_with_their_login_off(owner):  # noqa: F811
    person = _person(owner).pk
    _hold(owner)
    assert vol._emails_of([person]) == []
    assert vol._emails_of([person], also_off=True) == [owner.email]
