"""A home sold while an architectural request is open (review 12-25, #706).

The seller can no longer withdraw it, the buyer never sees it, and an expired
review clock would have approved it for someone who has left. The portal closes
it as withdrawn itself, at the sale and in the daily pass, and tells the committee.
"""

from datetime import timedelta

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.utils import timezone

from arc import services
from arc.models import ArcRequest, ArcState
from arc.tests import test_arc
from audit.models import AuditEvent
from community import services as community
from community.models import Ownership, Person
from community.tests.factories import PersonFactory, make_member
from core.models import WorkflowEvent
from core.policy import SYSTEM
from core.scoping import system_access
from core.workflow import WorkflowError

pytestmark = pytest.mark.django_db
w = test_arc.w
EXEMPT = {"method": "exempt", "exemption": "other", "exemption_reason": "test"}


def _sell(w, buyer=None, **kwargs):
    return community.transfer_lot(
        w["lot"],
        new_owners=[buyer or PersonFactory()],
        actor=w["board"],
        contribution=EXEMPT,
        **kwargs,
    )


def _fresh(req):
    with system_access("test"):
        return ArcRequest.objects.get(pk=req.pk)


def _draft(w, title="Rear fence"):
    return services.create_request(
        lot=w["lot"], title=title, description="4 ft black", actor=w["owner"]
    )


def test_a_request_in_review_closes_as_withdrawn_when_the_home_is_sold(
    w, django_capture_on_commit_callbacks
):
    req = test_arc.submitted(w)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        _sell(w)
    req = _fresh(req)
    assert req.state == ArcState.WITHDRAWN
    step = WorkflowEvent.objects.filter(workflow="arc", object_id=str(req.pk)).last()
    assert (step.action, step.actor) == ("sold", None)
    assert "The home was sold on" in step.note
    # Audited with ids only, by the portal itself.
    event = AuditEvent.objects.filter(action="arc.sold").get()
    assert event.actor is None
    assert set(event.metadata) == {"object_id", "from", "to"}
    # The committee is told in one line; nobody has anything to do.
    told = [m for m in mail.outbox if "home sold" in m.subject]
    assert told and all("closed as withdrawn" in m.body for m in told)
    assert w["reviewer"].email in {a for m in told for a in m.to}


def test_drafts_and_requests_waiting_on_the_owner_close_too(w):
    """Nothing stale is left that nobody could end."""
    draft = _draft(w)
    sent_back = test_arc.submitted(w)
    with system_access("test"):
        ArcRequest.objects.filter(pk=sent_back.pk).update(state=ArcState.CHANGES_REQUESTED)
    _sell(w)
    assert _fresh(draft).state == ArcState.WITHDRAWN
    assert _fresh(sent_back).state == ArcState.WITHDRAWN


def test_a_decided_request_stays_decided(w):
    req = test_arc.submitted(w)
    services.decide(req, outcome=ArcState.APPROVED, actor=w["reviewer"])
    _sell(w)
    assert _fresh(req).state == ArcState.APPROVED


def test_adding_a_co_owner_closes_nothing(w):
    """The household carries on: the applicant still owns the home."""
    req = test_arc.submitted(w)
    community.transfer_lot(
        w["lot"], new_owners=[w["owner"].person, PersonFactory()], actor=w["board"]
    )
    assert _fresh(req).state == ArcState.IN_REVIEW


def test_another_homes_request_is_untouched(w):
    other = services.create_request(
        lot=w["neighbor_lot"], title="Shed", description="8 x 10", actor=w["neighbor_reviewer"]
    )
    _sell(w)
    assert _fresh(other).state == ArcState.DRAFT


def test_the_clock_never_approves_for_someone_who_left(w):
    """A sale entered step by step (no Transfer): the daily job closes the
    request instead of approving it."""
    req = test_arc.submitted(w)
    with system_access("test"):
        Ownership.objects.filter(lot=w["lot"], person=w["owner"].person).update(
            end_date=timezone.localdate()
        )
    assert services.applicant_left(req)
    assert services.apply_deemed_approvals(timezone.localdate() + timedelta(days=60)) == 0
    req = _fresh(req)
    assert req.state == ArcState.WITHDRAWN
    assert not req.decisions.exists()


def test_the_daily_pass_closes_what_a_step_by_step_sale_left(w):
    draft = _draft(w)
    with system_access("test"):
        Ownership.objects.filter(lot=w["lot"], person=w["owner"].person).update(
            end_date=timezone.localdate()
        )
    assert services.close_sold_requests() == 1
    assert _fresh(draft).state == ArcState.WITHDRAWN
    assert services.close_sold_requests() == 0


def test_an_owner_still_gets_a_deemed_approval(w):
    req = test_arc.submitted(w)
    assert not services.applicant_left(req)
    assert services.apply_deemed_approvals(timezone.localdate() + timedelta(days=60)) == 1
    assert _fresh(req).state == ArcState.APPROVED


@pytest.mark.parametrize("who", ["owner", "board", "manager", "reviewer", "stranger"])
def test_no_person_can_take_the_sale_step(w, who):
    """Only the portal closes a request for a sale: never a button, never a
    way to end someone's request by hand."""
    req = test_arc.submitted(w)
    assert "sold" not in [t.action for t in services.ARC.available(req, w[who])]
    with pytest.raises((WorkflowError, PermissionDenied)):
        services.ARC.apply(req, "sold", actor=w[who], note="x")
    assert _fresh(req).state == ArcState.IN_REVIEW


def test_the_seller_keeps_the_closed_request_and_the_buyer_never_sees_it(client, w):
    from django.urls import reverse

    req = test_arc.submitted(w)
    buyer = make_member()
    _sell(w, buyer=buyer.person)
    client.force_login(w["owner"])
    page = client.get(reverse("arc_detail", args=[req.pk]))
    assert page.status_code == 200
    assert "Closed: the home was sold" in page.content.decode()
    client.force_login(buyer)
    assert client.get(reverse("arc_detail", args=[req.pk])).status_code == 404
    # The buyer starts their own request: the seller's draft is not in the way.
    services.create_request(lot=w["lot"], title="New deck", description="12 x 14", actor=buyer)
    assert SYSTEM is not None


def test_a_request_stays_open_while_a_co_owner_keeps_the_home(w):
    """The applicant leaves the deed, the other owner stays: not a sale."""
    other = PersonFactory()
    with system_access("test"):
        mine = Ownership.objects.get(lot=w["lot"], person__user=w["owner"])
    community.record_ownership(person=other, lot=w["lot"], start_date=mine.start_date, actor=SYSTEM)
    req = test_arc.submitted(w)
    community.end_ownership(mine, end_date=timezone.localdate(), actor=w["board"])
    assert services.close_sold_requests() == 0
    assert _fresh(req).state == ArcState.IN_REVIEW
    # Once the other one sells too, it closes.
    _sell(w)
    assert _fresh(req).state == ArcState.WITHDRAWN


def test_merging_the_applicants_duplicate_record_is_not_a_sale(w):
    """A merge ends the duplicate's ownership and goes on under the record kept."""
    req = test_arc.submitted(w)
    keeper, today = PersonFactory(), timezone.localdate()
    with system_access("test"):
        mine = Ownership.objects.get(lot=w["lot"], person__user=w["owner"])
        Ownership.objects.filter(pk=mine.pk).update(end_date=today)
        Ownership.objects.create(
            person=keeper, lot=w["lot"], account=mine.account, start_date=today
        )
        Person.objects.filter(pk=mine.person_id).update(merged_into=keeper)
    assert services.close_sold_requests() == 0
    assert _fresh(req).state == ArcState.IN_REVIEW


def test_one_record_that_fails_never_holds_up_the_other_sold_homes(w, monkeypatch):
    first, second = test_arc.submitted(w), _draft(w)
    with system_access("test"):
        Ownership.objects.filter(lot=w["lot"]).update(
            end_date=timezone.localdate() - timedelta(days=1)
        )
    real = services._close_sold

    def close(req, sold_on):
        if req.pk == first.pk:
            raise RuntimeError("test")
        return real(req, sold_on)

    monkeypatch.setattr(services, "_close_sold", close)
    with pytest.raises(RuntimeError):
        services.close_sold_requests()
    assert _fresh(second).state == ArcState.WITHDRAWN
