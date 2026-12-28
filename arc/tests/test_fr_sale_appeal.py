"""Full review 12-28 (S1): a home sold while an ARC appeal is under review.
Fictional data only."""

import pytest

from arc import services
from arc.models import ArcRequest, ArcState
from arc.tests import test_arc
from community import services as community
from community.tests.factories import PersonFactory
from core.scoping import system_access
from core.workflow import WorkflowError

pytestmark = pytest.mark.django_db
w = test_arc.w
EXEMPT = {"method": "exempt", "exemption": "other", "exemption_reason": "test"}


def test_an_appeal_closes_with_the_sale(w, django_capture_on_commit_callbacks):
    req = test_arc.submitted(w)
    services.record_position(req, position="deny", comment="Too tall", actor=w["reviewer"])
    services.decide(
        req, outcome=ArcState.DENIED, reasons="Too tall", citation="9.2", actor=w["reviewer"]
    )
    with system_access("t"):
        req = ArcRequest.objects.get(pk=req.pk)
    services.ARC.apply(req, "appeal", actor=w["owner"], note="Neighbor fences are 5 ft")
    with django_capture_on_commit_callbacks(execute=True):
        community.transfer_lot(
            w["lot"], new_owners=[PersonFactory()], actor=w["board"], contribution=EXEMPT
        )
    with system_access("t"):
        req = ArcRequest.objects.get(pk=req.pk)
        decisions = req.decisions.count()
    # Closed with the sale, like a request in review; the denial stays on record.
    assert req.state == ArcState.WITHDRAWN
    assert decisions == 1
    # And nothing is granted to the seller afterwards.
    with pytest.raises((WorkflowError, PermissionError, ValueError)):
        services.decide_appeal(req, outcome=ArcState.APPROVED, reasons="Fine", actor=w["board"])
    with system_access("t"):
        assert ArcRequest.objects.get(pk=req.pk).state == ArcState.WITHDRAWN
