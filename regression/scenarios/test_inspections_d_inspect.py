"""Persona walks for D-INSPECT: inspections and upkeep.

A board member (and the manager) starts the stormwater round, answers the
checklist with one problem and its photo, files it and sends the problem on
as a work order; the record and the finding are there and audited. The
auditor reads the plan and is refused recording. A member of the facilities
committee named on the plan records it; a member of another committee and
an owner reach nothing, and owners see only the short upkeep status on Our
community. Every scenario runs in the shared persona world's savepoint and
asserts what changed, and that a refusal changed nothing. Fictional data.
"""

from __future__ import annotations

import io

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db

FUNCTION = "ops.inspections"
TITLE = "Stormwater basin inspection (persona)"


def _photo() -> SimpleUploadedFile:
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (640, 480), (40, 110, 60)).save(out, "JPEG")
    return SimpleUploadedFile("basin.jpg", out.getvalue(), content_type="image/jpeg")


@pytest.fixture
def plan(world):
    """Scene: the landscaping committee is the facilities committee, named on
    the stormwater plan the board set up from the ready-made one."""
    from community.models import CommonArea
    from core.scoping import system_access
    from governance.models import Committee, CommitteeKind, CommitteeMembership
    from operations import inspections

    member = world["committee_member"].person
    membership = CommitteeMembership.objects.unscoped("persona scene").get(
        person=member, end_date__isnull=True
    )
    with system_access("persona scene: facilities committee"):
        Committee.objects.filter(pk=membership.committee_id).update(kind=CommitteeKind.FACILITIES)
    committee = Committee.objects.get(pk=membership.committee_id)
    basin = CommonArea.objects.create(name="Basin (persona)", kind="stormwater")
    return inspections.save_plan(
        actor=world.user("president"),
        places=[basin],
        committee=committee,
        **{**inspections.TEMPLATES["stormwater"], "title": TITLE},
    )


def _record_and_file(client, plan):
    from operations.inspection_models import Inspection

    response = client.post(reverse("inspection_plan_action", args=[plan.pk, "start"]))
    assert response.status_code == 302
    inspection = Inspection.objects.get(plan=plan)
    data = {"action": "file", "rating": "fair"}
    problem = plan.checklist[1]["key"]
    for item in plan.checklist:
        data[f"r_{item['key']}"] = "ok"
    data[f"r_{problem}"] = "problem"
    data[f"n_{problem}"] = "Sediment over the outlet (persona)"
    data[f"p_{problem}"] = _photo()
    response = client.post(reverse("inspection_detail", args=[inspection.pk]), data)
    assert response.status_code == 302
    inspection.refresh_from_db()
    return inspection


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", [*P.BOARD, "manager"])
def test_board_and_manager_record_file_and_send_a_problem_on(world, as_, effects, plan, who):
    from operations.inspection_models import Finding, InspectionRecord

    client = as_(who)
    assert client.get(reverse("inspections")).status_code == 200
    effects.mark()
    inspection = _record_and_file(client, plan)
    assert inspection.state == "filed"
    assert InspectionRecord.objects.filter(inspection=inspection).exists()
    finding = Finding.objects.get(inspection=inspection)
    response = client.post(
        reverse("inspection_finding_action", args=[inspection.pk, finding.pk, "work_order"])
    )
    finding.refresh_from_db()
    assert response["Location"] == reverse("work_order_detail", args=[finding.work_order_id])
    assert finding.work_order.common_area.name == "Basin (persona)"
    assert {e.action for e in effects.audit()} >= {
        "inspection.started",
        "inspection.photo_added",
        "inspection.filed",
        "inspection.finding_work_order",
        "work_order.created",
    }


@pytest.mark.scenario(FUNCTION, persona="committee_member")
def test_the_facilities_committee_records_its_plan(world, as_, effects, plan):
    client = as_("committee_member")
    page = client.get(reverse("my_committees")).content.decode()
    assert 'data-testid="facilities-inspections"' in page
    effects.mark()
    inspection = _record_and_file(client, plan)
    assert inspection.state == "filed"
    assert {e.action for e in effects.audit()} >= {"inspection.started", "inspection.filed"}
    # Setting up plans stays with the board and the manager.
    assert client.get(reverse("inspection_plan_new")).status_code == 403


@pytest.mark.scenario(FUNCTION, persona="auditor")
def test_the_auditor_reads_and_is_refused_recording(world, as_, effects, plan):
    from operations.inspection_models import Inspection

    client = as_("auditor")
    assert client.get(reverse("inspection_plan", args=[plan.pk])).status_code == 200
    effects.mark()
    response = client.post(reverse("inspection_plan_action", args=[plan.pk, "start"]))
    assert response.status_code == 403
    assert not Inspection.objects.filter(plan=plan).exists()
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", ["other_committee", "sole_owner", "anonymous"])
def test_others_reach_no_plan(world, as_, effects, plan, who):
    from operations.inspection_models import Inspection

    client = as_(who)
    effects.mark()
    response = client.get(reverse("inspection_plan", args=[plan.pk]))
    if who == "anonymous":
        assert response.status_code == 302 and "login" in response["Location"]
    else:
        assert response.status_code in (403, 404)
    response = client.post(reverse("inspection_plan_action", args=[plan.pk, "start"]))
    assert response.status_code in (302, 403, 404)
    assert not Inspection.objects.filter(plan=plan).exists()
    assert effects.nothing_changed(), effects.changes()
    if who == "sole_owner":
        page = client.get(reverse("our_community")).content.decode()
        assert 'data-testid="oc-upkeep"' in page and "Basin (persona)" in page
