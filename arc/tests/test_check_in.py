"""The portal starts the review of a complete home change request (D-ARC-CHECK-IN).
Fictional data only."""

from __future__ import annotations

import datetime

import pytest
from django.utils import timezone

from arc import check_in, services
from arc.models import (
    ArcFileRemoval,
    ArcProjectType,
    ArcRequest,
    ArcState,
    LotNeighbor,
    ScanReading,
    SignoffProposal,
    SignoffRequest,
)
from arc.tests import test_arc
from community.tests.factories import make_member
from core.models import WorkflowEvent
from core.my_items import items_for
from core.scoping import system_access
from documents.attachments import attach
from documents.tests.helpers import pdf
from operations import standing
from operations.standing_specs import ARC_CHECK_IN
from operations.tests.standing_helpers import turn_on

pytestmark = pytest.mark.django_db
w = test_arc.w


@pytest.fixture(autouse=True)
def _set_up(w):
    ArcProjectType.objects.update_or_create(name="Fence", defaults={"active": True})
    with system_access("test"):
        LotNeighbor.objects.create(lot=w["lot"], neighbor=w["neighbor_lot"], side="left")


def allow(w):
    return turn_on(ARC_CHECK_IN, by=w["board"], second=make_member(board=True))


def submitted(w, *, plan=True, types=("Fence",), **over):
    fields = {
        "title": "Rear fence",
        "description": "4 ft black aluminum",
        "project_types": list(types),
        "locations": ["rear"],
        "materials": "Aluminum",
        "planned_start": timezone.localdate() + datetime.timedelta(days=60),
        **over,
    }
    req = services.create_request(lot=w["lot"], actor=w["owner"], **fields)
    if plan:
        attach(req, pdf("plan.pdf"), actor=w["owner"], label="Plan")
    with system_access("test"):
        ArcRequest.objects.filter(pk=req.pk).update(state=ArcState.SUBMITTED)
        services._add_neighbors_as_affected(req)
        SignoffRequest.objects.filter(arc_request=req).update(state="approved")
    return again(req)


def again(req):
    with system_access("test"):
        return ArcRequest.objects.get(pk=req.pk)


def test_a_complete_request_goes_to_review_once_the_board_turned_it_on(w):
    req = submitted(w)
    assert check_in.missing(req) == []
    assert check_in.run() == 0 and again(req).state == ArcState.SUBMITTED
    allow(w)
    assert check_in.run() == 1 and check_in.run() == 0
    req = again(req)
    assert req.state == ArcState.IN_REVIEW and req.review_due_on
    event = WorkflowEvent.objects.get(workflow="arc", object_id=str(req.pk), action="accept")
    assert event.actor is None
    assert services.is_recused(w["neighbor_reviewer"], req)  # as with a person's check
    assert f"#{req.pk}" in check_in.recent()[0][1]


@pytest.mark.parametrize(
    "change,words",
    [
        ({"plan": False}, "no plan"),
        ({"materials": ""}, "materials"),
        ({"planned_start": None}, "planned start"),
        ({"types": ()}, "type of project"),
        ({"types": ("Other",)}, "its type is Other"),
    ],
)
def test_a_request_with_something_missing_waits_and_says_what(w, change, words):
    allow(w)
    req = submitted(w, **change)
    assert check_in.run() == 0 and again(req).state == ArcState.SUBMITTED
    assert any(words in m for m in check_in.missing(req))
    items = [i for i in items_for(w["reviewer"]) if f"#{req.pk}" in i.title]
    assert not items or words in items[0].detail


def test_turned_off_part_way_the_rest_wait_for_a_person(w, monkeypatch):
    first, second = submitted(w), submitted(w)
    row = allow(w)
    accept = services.ARC.apply

    def then_off(*args, **kwargs):
        accept(*args, **kwargs)
        standing.stop(row.pk, actor=w["board"])

    monkeypatch.setattr(services.ARC, "apply", then_off)
    assert check_in.run() == 1
    assert again(first).state == ArcState.IN_REVIEW
    assert again(second).state == ArcState.SUBMITTED


def test_one_a_person_returned_waits_for_a_person(w):
    allow(w)
    req = submitted(w)
    check_in.run()
    WorkflowEvent.objects.create(
        workflow="arc", object_id=str(req.pk), action="return_incomplete", from_state="submitted"
    )
    with system_access("test"):
        ArcRequest.objects.filter(pk=req.pk).update(state=ArcState.SUBMITTED)
    assert check_in.run() == 0 and "sent back" in check_in.missing(again(req))[0]


def test_a_home_with_no_neighbor_recorded_waits(w):
    allow(w)
    with system_access("test"):
        LotNeighbor.objects.all().delete()
    req = submitted(w)
    assert check_in.run() == 0 and "no neighboring home" in "; ".join(check_in.missing(req))


def test_a_reading_that_failed_holds_nothing_back_once_the_neighbors_answered(w):
    req = submitted(w)
    row = ScanReading.objects.create(
        arc_request=req, attachment_id=1, state="queued", requested_by=w["owner"]
    )
    assert any("scanned form" in x for x in check_in.missing(req))
    ScanReading.objects.filter(pk=row.pk).update(state="failed")
    assert check_in.missing(req) == []


def test_an_answer_on_a_form_the_owner_took_off_holds_nothing_back(w):
    req = submitted(w)
    form = attach(req, pdf("form.pdf"), actor=w["owner"], label="Plan")
    with system_access("test"):
        reading = ScanReading.objects.create(
            arc_request=req, attachment_id=form.pk, state="done", requested_by=w["owner"]
        )
        SignoffProposal.objects.create(
            reading=reading, signoff=SignoffRequest.objects.filter(arc_request=req).first()
        )
    assert any("scanned form" in x for x in check_in.missing(req))
    with system_access("test"):
        ArcFileRemoval.objects.create(request=req, attachment_id=form.pk, removed_by=w["owner"])
    assert check_in.missing(req) == []
