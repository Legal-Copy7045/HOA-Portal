"""Owner 2026-12-08 (review 0.85.0 M2): existing acknowledgement rows are
marked as the committee's or the board's from what was recorded, so after the
upgrade only those recuse; the applicant's own additions recuse nobody."""

import importlib

import pytest
from django.apps import apps

from arc import services as arc
from arc import signoffs
from arc.models import SignoffRequest
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access

pytestmark = pytest.mark.django_db


def test_existing_rows_are_marked_from_who_put_them_on_the_list():
    lot, plan_lot, applicant_lot, staff_lot, affected_lot = (LotFactory() for _ in range(5))
    board = make_member(board=True)
    owner = make_member(lots=[lot])
    reviewer = make_member(roles=[Role.ARC_REVIEWER])
    plan_owner, applicant_pick, staff_pick, affected_owner = (
        make_member(lots=[x]) for x in (plan_lot, applicant_lot, staff_lot, affected_lot)
    )
    signoffs.set_neighbors(lot, left=plan_lot, actor=board)
    req = arc.create_request(lot=lot, title="Shed", description="8 by 10 ft", actor=owner)
    signoffs.add_signoff_lot(req, applicant_lot, actor=owner)
    signoffs.add_signoff_lot(req, staff_lot, actor=reviewer)
    signoffs.add_signoff_lot(req, affected_lot, actor=owner)
    with system_access("t"):
        # As the earlier release stored them: no mark at all, and one the
        # applicant created that the card later asked (asked_as_affected).
        SignoffRequest.objects.filter(arc_request=req).update(committee_added=False)
        SignoffRequest.objects.filter(arc_request=req, lot=affected_lot).update(
            asked_as_affected=True
        )
        migration = importlib.import_module("arc.migrations.0023_signoff_committee_added")
        migration.fill(apps, None)
        marked = dict(
            SignoffRequest.objects.filter(arc_request=req).values_list("lot_id", "committee_added")
        )
    assert marked == {
        plan_lot.pk: True,  # locked: the board's plan list
        applicant_lot.pk: False,  # the applicant's own addition
        staff_lot.pk: True,  # created by an ARC reviewer
        affected_lot.pk: True,  # asked because of the Affected homes card
    }
    assert arc.is_recused(plan_owner, req)
    assert not arc.is_recused(applicant_pick, req)
    assert arc.is_recused(staff_pick, req)
    assert arc.is_recused(affected_owner, req)
