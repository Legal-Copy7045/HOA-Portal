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
from core.tests.page_parts import without_waiting_strip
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
        (ArcState.DENIED, {"reasons": "Too tall", "citation": "Declaration § 9.3"}),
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
    with pytest.raises(services.ArcError, match="one of the types"):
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
    services.decide(
        req,
        outcome=ArcState.DENIED,
        reasons="Too tall",
        actor=w["reviewer"],
        citation="Declaration § 9.3",
    )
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


def test_deemed_approval_is_full_when_no_permit_is_required(w, kinds):
    req = _req(w, ["Paint"])
    assert services.apply_deemed_approvals(timezone.localdate() + timedelta(days=60)) == 1
    req.refresh_from_db()
    assert req.state == ArcState.APPROVED


def _deemed_with_a_permit(w):
    req = _req(w, ["Fence"])
    _upload(req, w["owner"])
    assert services.apply_deemed_approvals(timezone.localdate() + timedelta(days=60)) == 1
    req.refresh_from_db()
    return req, Decision.objects.get(request=req)


def test_a_permit_nobody_looked_at_waits_when_the_review_time_runs_out(client, w, kinds):
    """Owner 2026-12-25: a person looks at every uploaded document (D-ARC-LOOK)."""
    req, decision = _deemed_with_a_permit(w)
    assert req.state == ArcState.PERMIT_REVIEW
    assert decision.deemed and decision.outcome == ArcState.APPROVED_PENDING_PERMIT
    assert "Check the permit" in _page(client, w["reviewer"], req)
    # Asked once more, nothing changes: only a person goes on from here.
    assert services.apply_deemed_approvals(timezone.localdate() + timedelta(days=90)) == 0
    # One member, one press, no second approval.
    final = services.decide_permit(req, outcome=ArcState.APPROVED, actor=w["reviewer"])
    req.refresh_from_db()
    assert final.outcome == req.state == ArcState.APPROVED and not final.deemed


@pytest.mark.parametrize("on_file", [True, False])
def test_the_deadline_email_says_who_the_permit_waits_for(w, kinds, on_file):
    """A permit on file waits for the committee's check, a missing one for the owner."""
    from django.core import mail

    from arc import review_emails

    if on_file:
        decision = _deemed_with_a_permit(w)[1]
    else:
        req = _req(w, ["Fence"])
        services.apply_deemed_approvals(timezone.localdate() + timedelta(days=60))
        decision = Decision.objects.get(request=req)
    mail.outbox = []
    assert review_emails.send_deemed(decision.pk)
    body = mail.outbox[0].body
    assert ("committee member has checked the uploaded township permit" in body) == on_file
    assert ("once the owner uploads the township permit" in body) == (not on_file)


def test_a_permit_that_does_not_match_goes_back_after_the_time_ran_out(client, w, kinds):
    req, _decision = _deemed_with_a_permit(w)
    services.decide_permit(
        req, outcome="returned", reasons="It is for another home.", actor=w["reviewer"]
    )
    req.refresh_from_db()
    assert req.state == ArcState.APPROVED_PENDING_PERMIT
    assert services.permit_gap(req) == ["Fence"]
    page = _page(client, w["owner"], req)
    ask = page.split('data-testid="arc-permit-ask"')[1].split("</p>")[0]
    assert "before it can decide." in ask and services.PERMIT_TO_CHECK not in ask
    assert "Do not start the work yet" in page and "you may start the work" not in page
    # Sent back, so the owner is asked for the permit, not told to wait for a check (SIR-504).
    from arc import approval_notice, notify

    with system_access("test"):
        decision = Decision.objects.get(request=req, outcome=ArcState.APPROVED_PENDING_PERMIT)
        notice = approval_notice.notice_for(decision)
        _s, reminder = approval_notice._reminder_email(req, decision, notice, attached=True)
        _subject, late_email = notify.decision_email(decision, req)
    assert "press Submit all Permits" in reminder and "press Submit all Permits" in page
    assert "You don't need to upload it again" not in late_email


def test_the_owner_is_told_to_wait_for_the_check_not_to_upload_again(w, kinds):
    from arc import approval_notice, notify
    from core.tests.pdftext import pdf_text

    req, decision = _deemed_with_a_permit(w)
    with system_access("test"):
        letter = " ".join(pdf_text(services.decision_letter(req, decision)).split())
        _subject, body = notify.decision_email(decision, req)
        notice = approval_notice.notice_for(decision)
        _s, reminder = approval_notice._reminder_email(req, decision, notice, attached=True)
    assert "Do not start the work yet" in reminder and "may start" not in reminder
    assert "Do not start any work yet: a committee member checks" in letter
    assert "upload the township permit(s) named above" not in letter
    assert "You don't need to upload it again" in body and "get the township permit" not in body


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


# --- Review fixes (ARCP-01..11, owner answers 2026-12-04) -----------------------------------


def _scan(attachment, result):
    from documents.models import AttachmentScan

    with system_access("test"):
        AttachmentScan.objects.create(attachment=attachment, result=result, scanner="test")


def test_a_returned_permit_does_not_count_for_an_appeal_approval(w, kinds):  # ARCP-01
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
    assert services.permit_gap(req) == ["Fence"]
    assert services.permit_status(req)["on_file"] is False
    # The request is later denied and appealed: the returned permit cannot carry the approval.
    req = _state(req, ArcState.APPEAL)
    with pytest.raises(services.ArcError, match="appeal cannot be approved"):
        services.decide_appeal(req, outcome=ArcState.APPROVED, reasons="Fine", actor=w["board"])
    _upload(req, w["owner"], "new.pdf")
    assert services.permit_gap(req) == []


@pytest.mark.parametrize("result", ["error", "infected"])
def test_a_permit_whose_scan_did_not_pass_is_not_on_file(w, kinds, result):  # ARCP-02
    req = _req(w, ["Fence"])
    _upload(req, w["owner"])
    _scan(services.all_permit_files(req)[0], result)
    assert services.permit_gap(req) == ["Fence"]
    with pytest.raises(services.ArcError, match="township permit for Fence"):
        services.decide(req, outcome=ArcState.APPROVED, actor=w["reviewer"])
    status = services.permit_status(req)
    assert status["on_file"] is False and status["files"][0].counts is False


def test_an_unscanned_permit_is_not_on_file_when_clean_scans_are_required(w, kinds, settings):
    settings.DOCUMENT_REQUIRE_CLEAN_SCAN = True
    req = _req(w, ["Fence"])
    _upload(req, w["owner"])
    _scan(services.all_permit_files(req)[0], "unscanned")
    assert services.permit_gap(req) == ["Fence"]
    _scan(services.all_permit_files(req)[0], "clean")
    assert services.permit_gap(req) == []


def test_the_permit_check_needs_every_required_kind(w, kinds):  # ARCP-03
    req = _req(w, ["Fence", "Shed"], {"Shed": "150"})
    services.decide(
        req, outcome=ArcState.APPROVED_PENDING_PERMIT, conditions="Permits", actor=w["reviewer"]
    )
    req.refresh_from_db()
    _upload(req, w["owner"], kind="Fence")
    with pytest.raises(Exception, match="township permit for Shed"):
        services.ARC.apply(req, "submit_permit", actor=w["owner"])
    _upload(req, w["owner"], "shed.pdf", kind="Shed")
    req = services.ARC.apply(req, "submit_permit", actor=w["owner"])
    # A reviewer cannot confirm if the permit for a kind went missing (a rule added since).
    kinds["play"].permit_rule = "always"
    kinds["play"].save()
    with system_access("test"):
        ArcRequest.objects.filter(pk=req.pk).update(
            project_types=["Fence", "Shed", "Play equipment"]
        )
    req.refresh_from_db()
    with pytest.raises(services.ArcError, match="cannot be confirmed"):
        services.decide_permit(req, outcome=ArcState.APPROVED, actor=w["reviewer"])
    # Return and deny stay open.
    services.decide_permit(
        req, outcome="returned", reasons="Play permit missing", actor=w["reviewer"]
    )


def test_reviewers_and_the_letter_see_the_size_given(client, w, kinds):  # ARCP-04
    req = _req(w, ["Shed"], {"Shed": "140"})  # an understated size: no permit required
    assert services.permit_required_kinds(req) == []
    for who in ("reviewer", "owner"):
        page = _page(client, w[who], req)
        assert "Shed: 140 sq ft (a permit is needed above 144 sq ft)" in page, who
    client.force_login(w["reviewer"])
    csv = client.get(reverse("arc_list"), {"show": "open", "export": "csv"}).content.decode()
    assert "Size given" in csv and "Shed: 140 sq ft" in csv
    decision = services.decide(req, outcome=ArcState.APPROVED, actor=w["reviewer"])
    req.refresh_from_db()
    from core.tests.pdftext import pdf_text

    assert "Size given: Shed: 140 sq ft" in pdf_text(services.decision_letter(req, decision))


def test_the_required_filter_includes_requests_with_no_size_given(client, w, kinds):  # ARCP-05
    unsized = _req(w, ["Shed"])
    small = _req(w, ["Shed"], {"Shed": "10"})
    client.force_login(w["reviewer"])
    for value in ("required", "likely"):
        page = without_waiting_strip(
            client.get(reverse("arc_list"), {"show": "open", "permit": value}).content.decode()
        )
        assert f"/arc/{unsized.pk}/" in page and f"/arc/{small.pk}/" not in page
    csv = client.get(
        reverse("arc_list"), {"show": "open", "permit": "required", "export": "csv"}
    ).content.decode()
    assert f"ARC-{unsized.pk}" in csv and f"ARC-{small.pk}" not in csv


def test_a_tiny_or_over_precise_limit_is_refused(w):  # ARCP-06
    for bad in ("0.001", "0.004", "144.123", "0", "-5", "abc", "1e-100000"):
        with pytest.raises(services.ArcError, match=r"at least 0\.01"):
            services.save_project_type(
                name="Gazebo",
                permit_rule="above_size",
                permit_threshold=bad,
                permit_unit="sq ft",
                actor=w["board"],
            )
    ok = services.save_project_type(
        name="Gazebo",
        permit_rule="above_size",
        permit_threshold="0.01",
        permit_unit="sq ft",
        actor=w["board"],
    )
    assert ok.permit_threshold == Decimal("0.01")


def test_changing_a_rule_records_the_old_and_new_values(w, kinds):  # ARCP-07 (kept as built)
    from audit.models import AuditEvent

    services.save_project_type(
        name="Shed",
        permit_rule="above_size",
        permit_threshold="200",
        permit_unit="sq ft",
        project_type=kinds["shed"],
        actor=w["board"],
    )
    event = AuditEvent.objects.filter(action="arc.project_type_saved").latest("pk")
    meta = event.metadata
    assert meta["was_permit_threshold"] in ("144", "144.00")
    assert meta["permit_threshold"] == "200.00"
    assert meta["was_permit_rule"] == "above_size" and meta["permit_rule"] == "above_size"
    assert meta["was_permit_unit"] == "sq ft" == meta["permit_unit"]


def test_the_settings_help_matches_the_requirement(client, w, kinds):  # ARCP-08
    client.force_login(w["board"])
    page = client.get(reverse("arc_project_types")).content.decode()
    assert "nobody is bound" not in page
    assert "full approval only with the permit on file" in page


@pytest.mark.parametrize("state", [ArcState.NEIGHBORS, ArcState.SUBMITTED, ArcState.IN_REVIEW])
def test_the_owner_can_give_or_correct_a_size_until_decided(client, w, kinds, state):  # ARCP-09
    req = _req(w, ["Shed"], {"Shed": "100"}, state=state)
    assert services.permit_required_kinds(req) == []
    client.force_login(w["owner"])
    page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert 'data-testid="arc-size-section"' in page
    response = client.post(reverse("arc_size", args=[req.pk]), {f"size_{kinds['shed'].pk}": "200"})
    assert response.status_code == 302
    req.refresh_from_db()
    assert req.project_sizes == {"Shed": "200"}
    assert services.permit_required_kinds(req) == ["Shed"]  # the requirement follows
    revision = req.revisions.get()  # the earlier value is kept, append-only
    assert revision.project_sizes == {"Shed": "100"} and revision.was_submitted is not None
    page = _page(client, w["reviewer"], req)
    assert "Shed: 200 sq ft" in page and "Size then: Shed 100" in page
    with pytest.raises(services.ArcError, match="number above zero"):
        services.set_project_sizes(req, {"Shed": "-3"}, actor=w["owner"])
    with pytest.raises(services.ArcError, match="does not ask"):
        services.set_project_sizes(req, {"Fence": "5"}, actor=w["owner"])


def test_no_size_change_after_a_decision_or_by_anyone_else(client, w, kinds):
    decided = _req(w, ["Shed"], {"Shed": "100"}, state=ArcState.APPROVED)
    with pytest.raises(services.ArcError, match="can no longer"):
        services.set_project_sizes(decided, {"Shed": "10"}, actor=w["owner"])
    client.force_login(w["owner"])
    assert (
        'data-testid="arc-size-section"'
        not in client.get(reverse("arc_detail", args=[decided.pk])).content.decode()
    )
    open_req = _req(w, ["Shed"], {"Shed": "100"})
    for who in (w["stranger"], w["reviewer"], w["manager"]):
        client.force_login(who)
        response = client.post(
            reverse("arc_size", args=[open_req.pk]), {f"size_{kinds['shed'].pk}": "1"}
        )
        assert response.status_code == 404, who
    open_req.refresh_from_db()
    assert open_req.project_sizes == {"Shed": "100"}


def test_sizes_are_rounded_to_cents_and_never_tiny(w, kinds):  # ARCP-10
    from arc import permits

    assert permits.parse_size("1e-100000") is None
    assert permits.parse_size("0.004") is None
    assert permits.parse_size("142.567") == Decimal("142.57")
    assert permits.parse_size("144.00") == Decimal("144.00")
    assert permits.parse_size("144.123", exact=True) is None
    with pytest.raises(services.ArcError):
        _req(w, ["Shed"], {"Shed": "1e-100000"})


def test_a_permit_upload_is_audited_with_ids_only(w, kinds):  # ARCP-11
    from audit.models import AuditEvent

    req = _req(w, ["Fence", "Shed"], {"Shed": "150"})
    _upload(req, w["owner"], kind="Fence")
    event = AuditEvent.objects.filter(action="arc.permit_uploaded").get()
    assert event.target_id == str(req.pk)
    assert event.metadata == {"files": 1, "kind_tagged": True}


def test_a_board_meeting_full_approval_also_needs_the_permit(w, kinds):
    """CodeRabbit sweep (uploads-pdf): the motion adopted at a board meeting
    on a referred request is refused the same way (D172)."""
    req = _req(w, ["Fence"])
    stage = services.vote_stage(req)
    with system_access("test"):
        ArcRequest.objects.filter(pk=req.pk).update(referred_stage=stage)
    req.refresh_from_db()
    with pytest.raises(services.ArcError, match="township permit for Fence"):
        services.record_board_meeting_votes(
            req,
            outcome=ArcState.APPROVED,
            reasons="Meets the guidelines",
            at_meeting="Minutes 2026-12 item 4",
            voter_ids=[],
            actor=w["reviewer"],
        )
    req.refresh_from_db()
    assert req.state == ArcState.IN_REVIEW


def test_a_board_meeting_is_offered_no_approval_it_could_not_record(w, kinds, monkeypatch):
    """#411 SIR-508: a full approval with the permit missing is refused only when the vote
    is recorded, so the motion never offers it; pending the permit stays."""
    from governance import agenda_sources

    req = _req(w, ["Fence"])
    req.referred_stage = services.vote_stage(req)  # it waits for the board's meeting
    offered = {k for k, _label in agenda_sources._arc_outcomes(req)}
    assert not offered & set(services.FULL_APPROVALS)
    assert {ArcState.APPROVED_PENDING_PERMIT, ArcState.DENIED} <= offered
    req.state = ArcState.APPEAL  # an appeal has no "pending permit" or "send back"
    req.referred_stage = services.vote_stage(req)
    assert [k for k, _label in agenda_sources._arc_outcomes(req)] == [ArcState.DENIED]
    monkeypatch.setattr(services, "permit_gap", lambda r: [])
    offered = {k for k, _label in agenda_sources._arc_outcomes(req)}
    assert offered == set(services.APPEAL_OUTCOMES)
    req.state = ArcState.IN_REVIEW
    req.referred_stage = services.vote_stage(req)
    offered = {k for k, _label in agenda_sources._arc_outcomes(req)}
    assert set(services.FULL_APPROVALS) <= offered
    assert ArcState.APPROVED_PENDING_PERMIT not in offered  # nothing left to upload
