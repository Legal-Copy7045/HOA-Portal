"""Full review 12-28 (S7): the co-owner who filed an ARC request leaves the deed; the
other owner stays and the request stays open. Fictional data only."""

import pytest
from django.core import mail

from arc import notify, services
from arc.models import ArcRequest, ArcState
from arc.tests import test_arc
from community import services as community
from community.models import Person
from community.tests.factories import PersonFactory, days_ago, make_member
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db
w = test_arc.w
EXEMPT = {"method": "exempt", "exemption": "other", "exemption_reason": "test"}


def _co_owner(w):
    stays = make_member(email="robin.stays@example.org")
    with system_access("t"):
        sp = Person.objects.get(user=stays)
    community.record_ownership(
        person=sp, lot=w["lot"], start_date=days_ago(300), ownership_type="joint", actor=SYSTEM
    )
    return sp


def _send_both(req):
    with system_access("t"):
        ArcRequest.objects.filter(pk=req.pk).update(state=ArcState.CHANGES_REQUESTED)
    mail.outbox.clear()
    return notify.send_changes_requested_email(req.pk) + notify.send_permit_requested_email(req.pk)


def test_changes_requested_reaches_the_owner_who_stays(w):
    sp = _co_owner(w)
    req = test_arc.submitted(w)  # filed by the other owner while both own the home
    community.transfer_lot(w["lot"], new_owners=[sp], actor=w["board"])  # the applicant leaves
    with system_access("t"):
        req = ArcRequest.objects.get(pk=req.pk)
    assert req.state == ArcState.IN_REVIEW and not services.applicant_left(req)
    assert _send_both(req) == 2
    # The owner who stays can act on it (resubmit, withdraw), so they hear of it;
    # the applicant, who left, does not.
    assert [m.to for m in mail.outbox] == [["robin.stays@example.org"]] * 2
    assert {m.subject.split("] ")[1].split(":")[0] for m in mail.outbox} == {
        "Changes requested",
        "Township permit needed",
    }


def test_while_the_applicant_owns_the_home_only_they_are_written_to(w):
    _co_owner(w)
    req = test_arc.submitted(w)
    assert _send_both(req) >= 2
    assert all("robin.stays@example.org" not in m.to for m in mail.outbox)


def test_a_buyer_is_never_written_to_about_the_sellers_request(w):
    req = test_arc.submitted(w)
    buyer = PersonFactory(email="bo.buyer@example.org")
    community.transfer_lot(w["lot"], new_owners=[buyer], actor=w["board"], contribution=EXEMPT)
    assert _send_both(req) == 0
    assert mail.outbox == []
