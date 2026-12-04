"""D172: a township permit the board requires (owner 2026-12-04).

The board's per-kind rule is the source: "Always needed", or "Needed above a
size" with the size strictly over the limit (a missing size counts until the
size is given). The owner reads the requirement on the form and the request
page and may upload permits, kept apart from the plans and photos, in any
open state. The committee gives a full approval only with the permit on file;
approving pending the permit, sending back and denying stay open. A deemed
approval with no permit on file stands pending the permit."""

from datetime import timedelta
from decimal import Decimal
from unittest import mock

import pytest
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from arc import services
from arc.models import ArcProjectType, ArcRequest, ArcState, Decision
from arc.tests import test_arc
from community.models import Ownership
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access
from documents.tests.helpers import pdf

pytestmark = pytest.mark.django_db

w = test_arc.w

REQUIRED = (
    "The board requires a township permit for Fence before it can give full approval. "
    "Upload it here when you have it; until then the committee can only approve pending "
    "the permit."
)
OPEN_STATES = [
    ArcState.DRAFT,
    ArcState.NEIGHBORS,
    ArcState.SUBMITTED,
    ArcState.IN_REVIEW,
    ArcState.CHANGES_REQUESTED,
    ArcState.APPROVED_PENDING_PERMIT,
    ArcState.PERMIT_REVIEW,
]
CLOSED_STATES = [
    ArcState.APPROVED,
    ArcState.APPROVED_WITH_CONDITIONS,
    ArcState.DENIED,
    ArcState.APPEAL_DECIDED,
    ArcState.COMPLETED,
    ArcState.WITHDRAWN,
]


@pytest.fixture
def kinds(w):
    def make(name, **fields):
        return ArcProjectType.objects.update_or_create(
            name=name, defaults={"active": True, **fields}
        )[0]

    return {
        "fence": make("Fence", permit_rule="always"),
        "shed": make(
            "Shed", permit_rule="above_size", permit_threshold=Decimal("144"), permit_unit="sq ft"
        ),
        "play": make("Play equipment", permit_rule="none"),
        "paint": make("Paint"),
    }


def _req(w, types, sizes=None, state=ArcState.IN_REVIEW):
    req = services.create_request(
        lot=w["lot"],
        title="Project",
        description="Details",
        project_types=types,
        project_sizes=sizes,
        actor=w["owner"],
    )
    return _state(req, state)


def _state(req, state):
    with system_access("test"):
        ArcRequest.objects.filter(pk=req.pk).update(
            state=state, review_due_on=timezone.localdate() + timedelta(days=30)
        )
    req.refresh_from_db()
    return req


def _upload(req, owner, name="permit.pdf", kind=""):
    request = RequestFactory().post("/")
    request.user = owner
    with mock.patch("django.contrib.messages.api.add_message"):
        return services.add_permit_files(req, [pdf(name)], actor=owner, request=request, kind=kind)


def _page(client, user, req):
    client.force_login(user)
    return client.get(reverse("arc_detail", args=[req.pk])).content.decode()


# --- The requirement in plain words ---------------------------------------------------------


def test_the_requirement_is_stated_on_the_form_and_the_request_page(client, w, kinds):
    req = _req(w, ["Fence"], state=ArcState.DRAFT)
    assert REQUIRED in _page(client, w["owner"], req)
    client.force_login(w["owner"])
    form = client.get(reverse("arc_edit", args=[req.pk])).content.decode()
    assert REQUIRED in form
    new = client.get(reverse("arc_list"), {"mine": "1"}).content.decode()
    # Nothing is ticked yet on the new form: no requirement until a kind is.
    assert "The board requires a township permit for" not in new


def test_a_size_rule_requires_a_permit_only_over_the_limit_and_until_the_size_is_given(w, kinds):
    over = _req(w, ["Shed"], {"Shed": "150"})
    exactly = _req(w, ["Shed"], {"Shed": "144"})
    unsized = _req(w, ["Shed"])
    assert services.permit_required_kinds(over) == ["Shed"]
    assert services.permit_required_kinds(exactly) == []
    assert services.permit_required_kinds(unsized) == ["Shed"]  # until the size is given
    assert services.permit_required_kinds(_req(w, ["Play equipment", "Paint"])) == []


# --- The "Township permits" section ----------------------------------------------------------


def test_the_section_shows_only_when_a_permit_is_required(client, w, kinds):
    needed = _req(w, ["Fence"])
    not_needed = _req(w, ["Shed"], {"Shed": "100"})
    assert 'data-testid="arc-permit-section"' in _page(client, w["owner"], needed)
    assert 'data-testid="arc-permit-section"' not in _page(client, w["owner"], not_needed)
    assert 'data-testid="arc-permit-section"' not in _page(client, w["reviewer"], not_needed)
    # The size changes: the requirement and the section follow.
    with system_access("test"):
        ArcRequest.objects.filter(pk=not_needed.pk).update(project_sizes={"Shed": "200"})
    assert 'data-testid="arc-permit-section"' in _page(client, w["owner"], not_needed)


def test_uploaded_permits_stay_listed_for_the_board_when_the_rule_changes(client, w, kinds):
    req = _req(w, ["Fence"])
    _upload(req, w["owner"])
    kinds["fence"].permit_rule = "none"
    kinds["fence"].save()
    assert 'data-testid="arc-permit-section"' not in _page(client, w["owner"], req)
    page = _page(client, w["reviewer"], req)
    assert 'data-testid="arc-permit-section"' in page and "permit.pdf" in page


@pytest.mark.parametrize("state", OPEN_STATES)
def test_the_owner_can_upload_a_permit_in_every_open_state(client, w, kinds, state):
    req = _req(w, ["Fence"], state=state)
    client.force_login(w["owner"])
    assert f'action="{reverse("arc_permit", args=[req.pk])}"' in _page(client, w["owner"], req)
    response = client.post(reverse("arc_permit", args=[req.pk]), {"file": pdf()})
    assert response.status_code == 302
    assert len(services.all_permit_files(req)) == 1


@pytest.mark.parametrize("state", CLOSED_STATES)
def test_no_upload_on_a_closed_or_final_request(client, w, kinds, state):
    req = _req(w, ["Fence"], state=state)
    with pytest.raises(services.ArcError, match="closed"):
        _upload(req, w["owner"])
    client.force_login(w["owner"])
    assert 'name="kind"' not in client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    client.post(reverse("arc_permit", args=[req.pk]), {"file": pdf()})
    assert services.all_permit_files(req) == []


def test_an_upload_outside_the_asked_states_needs_a_required_permit(w, kinds):
    req = _req(w, ["Paint"])
    with pytest.raises(services.ArcError, match="does not require"):
        _upload(req, w["owner"])


def test_only_the_owner_of_the_home_can_upload_everyone_else_gets_404(client, w, kinds):
    req = _req(w, ["Fence"])
    tenant = make_member()  # lives there, owns nothing
    former = make_member(lots=[w["lot"]])
    with system_access("test"):
        ownership = Ownership.objects.get(person__user=former)
    from community import services as community
    from core.policy import SYSTEM

    community.end_ownership(
        ownership, end_date=timezone.localdate() - timedelta(days=1), actor=SYSTEM
    )
    other_home = make_member(lots=[LotFactory()])
    for who in (w["stranger"], tenant, former, other_home, w["neighbor_reviewer"]):
        client.force_login(who)
        response = client.post(reverse("arc_permit", args=[req.pk]), {"file": pdf()})
        assert response.status_code == 404, who
    assert services.all_permit_files(req) == []
    # Staff who do not own the home may not upload for the owner either.
    client.force_login(w["reviewer"])
    assert client.post(reverse("arc_permit", args=[req.pk]), {"file": pdf()}).status_code == 404


def test_permit_files_are_kept_apart_from_plans_and_photos(client, w, kinds):
    req = _req(w, ["Fence"], state=ArcState.DRAFT)
    request = RequestFactory().post("/")
    request.user = w["owner"]
    with mock.patch("django.contrib.messages.api.add_message"):
        services.add_owner_files(req, [pdf("plans.pdf")], actor=w["owner"], request=request)
    _upload(req, w["owner"], "permit.pdf")
    page = _page(client, w["owner"], req)
    files_card = page.split('data-testid="arc-files"')[1].split("</section>")[0]
    permit_card = page.split('data-testid="arc-permit-section"')[1].split("</section>")[0]
    assert "plans.pdf" in files_card and "permit.pdf" not in files_card
    assert "permit.pdf" in permit_card and "plans.pdf" not in permit_card
    # A typed description cannot pass a plain file off as a permit.
    with (
        pytest.raises(services.ArcError, match="Township permit"),
        mock.patch("django.contrib.messages.api.add_message"),
    ):
        services.add_owner_files(
            req, [pdf("fake.pdf")], actor=w["owner"], request=request, label="township permit"
        )
    client.force_login(w["manager"])
    client.post(
        reverse("arc_attach", args=[req.pk]),
        {"file": pdf("fake.pdf"), "label": "Township permit: Fence"},
    )
    assert [f.original_filename for f in services.all_permit_files(req)] == ["permit.pdf"]
    assert services.permit_gap(req) == []


# --- Reviewers ----------------------------------------------------------------------------


def test_reviewers_see_permit_required_then_permit_on_file(client, w, kinds):
    req = _req(w, ["Fence"])
    page = _page(client, w["reviewer"], req)
    assert "Permit required" in page and "Permits are on file" not in page
    list_page = client.get(reverse("arc_list"), {"show": "open"}).content.decode()
    assert "Permit required" in list_page and "Permit on file" not in list_page
    _upload(req, w["owner"])
    page = _page(client, w["reviewer"], req)
    assert "Permit on file" in page and "Permits are on file: you can approve fully." in page
    list_page = client.get(reverse("arc_list"), {"show": "open"}).content.decode()
    assert "Permit on file" in list_page and "Permit required" not in list_page


def test_full_approval_is_refused_without_the_permit_and_allowed_with_it(w, kinds):
    req = _req(w, ["Fence"])
    for outcome, conditions in (
        (ArcState.APPROVED, ""),
        (ArcState.APPROVED_WITH_CONDITIONS, "Keep it 4 ft"),
    ):
        with pytest.raises(services.ArcError, match="township permit for Fence"):
            services.decide(req, outcome=outcome, conditions=conditions, actor=w["reviewer"])
    req.refresh_from_db()
    assert req.state == ArcState.IN_REVIEW  # nothing was recorded
    _upload(req, w["owner"])
    decision = services.decide(req, outcome=ArcState.APPROVED, actor=w["reviewer"])
    req.refresh_from_db()
    assert req.state == ArcState.APPROVED and decision.outcome == ArcState.APPROVED


def test_pending_permit_deny_and_send_back_stay_open_without_the_permit(w, kinds):
    for outcome, kw in (
        (ArcState.APPROVED_PENDING_PERMIT, {"conditions": "Fence permit"}),
        (ArcState.DENIED, {"reasons": "Too tall"}),
        (services.SEND_BACK, {"reasons": "Show the plot plan"}),
    ):
        req = _req(w, ["Fence"])
        services.decide(req, outcome=outcome, actor=w["reviewer"], **kw)
        req.refresh_from_db()
        assert req.state != ArcState.IN_REVIEW, outcome


def test_a_permit_for_one_kind_does_not_cover_another(w, kinds):
    req = _req(w, ["Fence", "Shed"], {"Shed": "150"})
    _upload(req, w["owner"], kind="Fence")
    assert services.permit_gap(req) == ["Shed"]
    with pytest.raises(services.ArcError, match="permit for Shed"):
        services.decide(req, outcome=ArcState.APPROVED, actor=w["reviewer"])
    _upload(req, w["owner"], "shed.pdf", kind="Shed")
    assert services.permit_gap(req) == []
    with pytest.raises(services.ArcError, match="one of the kinds"):
        _upload(req, w["owner"], kind="Pool")
    # One permit that names no kind covers the whole request.
    other = _req(w, ["Fence", "Shed"], {"Shed": "150"})
    _upload(other, w["owner"])
    assert services.permit_gap(other) == []


def test_matching_votes_work_as_today_with_the_permit_on_file(w, kinds):
    from community import services as community
    from core.policy import SYSTEM

    community.set_rule(
        key="arc.approvals_required", value="2", citation="Declaration §9.3", actor=SYSTEM
    )
    second = make_member(roles=["arc_reviewer"])
    req = _req(w, ["Fence"])
    _upload(req, w["owner"])
    pending = services.decide(req, outcome=ArcState.APPROVED, actor=w["reviewer"])
    assert not pending and pending.have == 1
    decision = services.decide(req, outcome=ArcState.APPROVED, actor=second)
    assert decision.outcome == ArcState.APPROVED


def test_an_appeal_cannot_approve_while_a_required_permit_is_missing(w, kinds):
    req = _req(w, ["Fence"])
    services.decide(req, outcome=ArcState.DENIED, reasons="Too tall", actor=w["reviewer"])
    req.refresh_from_db()
    services.ARC.apply(req, "appeal", actor=w["owner"], note="Please reconsider")
    with pytest.raises(services.ArcError, match="appeal cannot be approved"):
        services.decide_appeal(req, outcome=ArcState.APPROVED, reasons="Fine", actor=w["board"])
    _upload(req, w["owner"])  # an appeal is open: the owner can still add the permit
    services.decide_appeal(req, outcome=ArcState.APPROVED, reasons="Fine", actor=w["board"])
    req.refresh_from_db()
    assert req.state == ArcState.APPEAL_DECIDED


# --- Deemed approval ----------------------------------------------------------------------


def test_deemed_approval_without_the_permit_stands_pending_the_permit(w, kinds):
    req = _req(w, ["Fence"])
    later = timezone.localdate() + timedelta(days=60)
    assert services.apply_deemed_approvals(later) == 1
    req.refresh_from_db()
    assert req.state == ArcState.APPROVED_PENDING_PERMIT
    decision = Decision.objects.get(request=req)
    assert decision.deemed and decision.outcome == ArcState.APPROVED_PENDING_PERMIT
    assert "Fence" in decision.conditions and req.appeal_due_on is None
    # A person still confirms the permit before the full approval.
    _upload(req, w["owner"])
    services.ARC.apply(req, "submit_permit", actor=w["owner"])
    final = services.decide_permit(req, outcome=ArcState.APPROVED, actor=w["reviewer"])
    assert final.outcome == ArcState.APPROVED


def test_deemed_approval_is_full_when_the_permit_is_on_file_or_not_required(w, kinds):
    with_permit = _req(w, ["Fence"])
    _upload(with_permit, w["owner"])
    without_rule = _req(w, ["Paint"])
    assert services.apply_deemed_approvals(timezone.localdate() + timedelta(days=60)) == 2
    for req in (with_permit, without_rule):
        req.refresh_from_db()
        assert req.state == ArcState.APPROVED


# --- Permits uploaded earlier count -------------------------------------------------------


def test_permits_uploaded_before_the_conditional_approval_count_at_once(w, kinds):
    req = _req(w, ["Fence"])
    _upload(req, w["owner"])
    # The committee approves pending the permit anyway (allowed); the owner's
    # earlier upload counts, so it can be sent straight away.
    services.decide(
        req,
        outcome=ArcState.APPROVED_PENDING_PERMIT,
        conditions="Fence permit",
        actor=w["reviewer"],
    )
    req.refresh_from_db()
    assert len(services.permit_files(req)) == 1
    req = services.ARC.apply(req, "submit_permit", actor=w["owner"])
    assert req.state == ArcState.PERMIT_REVIEW


def test_after_a_return_only_newer_permits_count(w, kinds):
    req = _req(w, ["Fence"])
    _upload(req, w["owner"], "old.pdf")
    services.decide(
        req,
        outcome=ArcState.APPROVED_PENDING_PERMIT,
        conditions="Fence permit",
        actor=w["reviewer"],
    )
    req.refresh_from_db()
    services.ARC.apply(req, "submit_permit", actor=w["owner"])
    services.decide_permit(req, outcome="returned", reasons="Wrong address", actor=w["reviewer"])
    req.refresh_from_db()
    assert services.permit_files(req) == []  # the returned one does not count again
    with pytest.raises(Exception, match="Upload the township permit"):
        services.ARC.apply(req, "submit_permit", actor=w["owner"])
    _upload(req, w["owner"], "new.pdf")
    assert [f.original_filename for f in services.permit_files(req)] == ["new.pdf"]
    assert len(services.all_permit_files(req)) == 2  # both stay on record
