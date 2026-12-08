"""ARC area scenarios (B084): neighbor acknowledgements of affected homes and
the 'signing as' snapshot (D142), several kinds and places in one request,
paper forms through the association inbox, and decisions by two matching
votes (referral, send back, appeals), each walked as every persona it
concerns, with the refusals and the side effects (emails, PDFs, audit)."""

import datetime

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db

CITE = "Decl. 9.3 (persona)"


def _a_refused(response) -> bool:
    return response.status_code in (403, 404)


def _a_signoffs(req):
    from arc.models import SignoffRequest
    from core.scoping import system_access

    with system_access("persona signoffs"):
        return {s.lot_id: s for s in SignoffRequest.objects.filter(arc_request=req)}


def _a_request(world, who="sole_owner", **kw):
    from arc import services as arc

    kw.setdefault("title", "Rear deck (persona)")
    kw.setdefault("description", "A 12 by 16 foot cedar deck.")
    return arc.create_request(lot=world[who].lot, actor=world.user(who), **kw)


def _a_in_review(world, who="sole_owner", **kw):
    """Filed, submitted (no neighbor plan on the persona street) and marked
    received complete by the manager: the review clock runs."""
    from arc import services as arc

    req = _a_request(world, who, **kw)
    arc.ARC.apply(req, "submit", actor=world.user(who))
    return arc.ARC.apply(req, "accept", actor=world.user("manager"))


def _a_affect(world, req, lot_names, who="manager", effects=None):
    from arc import services as arc

    lots = [world.lots[n] for n in lot_names]
    asked = arc.set_affected_lots(req, lots, actor=world.user(who))
    if effects is not None:
        effects.flush()
    return asked


# --- 1. Affected homes are asked to acknowledge (0.62.0) and 'signing as' (D142) -----------


@pytest.mark.scenario("arc.acknowledgements")
@pytest.mark.parametrize("who", ["manager", "arc_reviewer", "president", "secretary"])
def test_a_adding_affected_homes_asks_their_owners_at_once(world, effects, who):
    from arc.models import ArcState, SignoffState

    req = _a_in_review(world)
    effects.mark()
    asked = _a_affect(world, req, ["joint", "paper_no_login"], who=who, effects=effects)
    assert asked == 2
    rows = _a_signoffs(req)
    joint, paper = rows[world.lots["joint"].pk], rows[world.lots["paper_no_login"].pk]
    assert joint.state == paper.state == SignoffState.PENDING
    assert joint.sent_at and paper.sent_at  # the paper home is asked on the printed form
    link = reverse("signoff_detail", args=[joint.pk])
    for owner in ("joint_a", "joint_b"):
        (message,) = effects.emailed(owner)
        assert link in message.body
        assert "12 by 16" not in message.body  # a link, never the plans
    assert not effects.emailed("paper_no_login")
    assert not effects.emailed("sole_owner")
    req.refresh_from_db()
    assert req.state == ArcState.IN_REVIEW  # never back to awaiting acknowledgements
    (event,) = effects.audit("arc.affected_lots_set")
    assert event.actor_id == world.user(who).pk and event.metadata["asked"] == 2
    # A re-save asks nobody twice.
    effects.mark()
    assert _a_affect(world, req, ["joint", "paper_no_login"], who=who, effects=effects) == 0
    assert effects.emails == []


@pytest.mark.scenario("arc.acknowledgements")
@pytest.mark.parametrize(
    "who", ["sole_owner", "joint_a", "tenant", "auditor", "sysadmin", "committee_chair"]
)
def test_a_people_who_do_not_review_cannot_change_affected_homes(world, who):
    req = _a_in_review(world)
    with pytest.raises(PermissionDenied):
        _a_affect(world, req, ["joint"], who=who)
    assert world.lots["joint"].pk not in _a_signoffs(req)


@pytest.mark.scenario("arc.acknowledgements", persona="arc_reviewer")
def test_a_reviewer_adding_their_own_home_is_refused_and_nothing_changes(world, effects):
    """BUG-002 / D65: adding a home the reviewer owns would recuse them."""
    from arc import services as arc

    req = _a_in_review(world)
    effects.mark()
    with pytest.raises(arc.ArcError):
        _a_affect(world, req, ["joint", "arc_reviewer"], who="arc_reviewer")
    assert _a_signoffs(req) == {}
    assert effects.emails == [] and effects.audit("arc.affected_lots_set") == []
    assert not arc.is_recused(world.user("arc_reviewer"), req)


@pytest.mark.scenario("arc.acknowledgements")
@pytest.mark.parametrize("who", ["joint_a", "joint_b"])
def test_a_each_owner_of_the_neighbor_home_sees_it_and_signs_as_owner_of_that_home(
    world, as_, effects, who
):
    from arc.models import SignoffResponse
    from core.scoping import system_access

    req = _a_in_review(world)
    _a_affect(world, req, ["joint"], effects=effects)
    signoff = _a_signoffs(req)[world.lots["joint"].pk]
    address = world.lots["joint"].label
    link = reverse("signoff_detail", args=[signoff.pk])
    client = as_(who)
    assert link.encode() in client.get(reverse("home")).content  # My items
    assert link.encode() in client.get(reverse("signoffs_mine")).content
    page = client.get(link).content.decode()
    assert f"You are acknowledging as: <strong>Owner of {address}</strong>" in page
    name = world[who].person.display_name
    effects.mark()
    response = client.post(link, {"position": "approved", "signer_name": name, "comment": ""})
    assert response.status_code == 302
    with system_access("persona"):
        answer = SignoffResponse.objects.get(signoff=signoff)
    assert answer.signing_as == f"Owner of {address}" and answer.signing_address == address
    (event,) = effects.audit("arc.signoff_answered")
    assert address not in str(event.metadata) and name not in str(event.metadata)
    # The applicant and a reviewer read the neighbor's name with that home.
    for viewer in ("sole_owner", "arc_reviewer"):
        page = as_(viewer).get(reverse("arc_detail", args=[req.pk])).content.decode()
        assert f"{name}, Owner of {address}" in page, viewer


@pytest.mark.scenario("arc.acknowledgements", persona="two_lots")
def test_a_an_owner_of_two_homes_signs_for_the_home_it_was_asked_of(world, as_, effects):
    from arc.models import SignoffResponse
    from core.scoping import system_access

    req = _a_in_review(world)
    _a_affect(world, req, ["two_lots_2"], effects=effects)
    signoff = _a_signoffs(req)[world.lots["two_lots_2"].pk]
    as_("two_lots").post(
        reverse("signoff_detail", args=[signoff.pk]),
        {"position": "approved", "signer_name": world["two_lots"].person.display_name},
    )
    with system_access("persona"):
        answer = SignoffResponse.objects.get(signoff=signoff)
    assert answer.signing_address == world.lots["two_lots_2"].label
    assert world.lots["two_lots_1"].label not in answer.signing_as


@pytest.mark.scenario("arc.acknowledgements")
@pytest.mark.parametrize(
    "who",
    [
        "sole_owner",
        "two_lots",
        "mixed_sole",
        "tenant",
        "former_owner",
        "committee_chair",
        "sysadmin",
        "auditor",
    ],
)
def test_a_an_unrelated_person_never_opens_or_answers_the_acknowledgement(
    world, as_, effects, who
):
    from arc.models import SignoffState

    req = _a_in_review(world)
    _a_affect(world, req, ["joint"], effects=effects)
    signoff = _a_signoffs(req)[world.lots["joint"].pk]
    link = reverse("signoff_detail", args=[signoff.pk])
    client = as_(who)
    assert _a_refused(client.get(link)), who
    assert _a_refused(client.post(link, {"position": "objected", "signer_name": "X"})), who
    assert link.encode() not in client.get(reverse("signoffs_mine")).content
    signoff.refresh_from_db()
    assert signoff.state == SignoffState.PENDING


@pytest.mark.scenario("arc.acknowledgements", persona="paper_no_login")
def test_a_a_paper_form_is_acknowledged_on_paper_and_is_append_only(world, effects):
    from arc import signoffs
    from arc.models import SignoffResponse, SignoffState
    from core.append_only import AppendOnlyError
    from core.scoping import system_access

    req = _a_in_review(world)
    _a_affect(world, req, ["paper_no_login"], effects=effects)
    signoff = _a_signoffs(req)[world.lots["paper_no_login"].pk]
    name = world["paper_no_login"].person.display_name
    # Staff never record 'no objection' from paper.
    with pytest.raises(signoffs.SignoffError):
        signoffs.respond(
            signoff,
            position=SignoffState.APPROVED,
            signer_name=name,
            channel="paper",
            actor=world.user("manager"),
        )
    answer = signoffs.respond(
        signoff,
        position=SignoffState.ACKNOWLEDGED,
        signer_name=name,
        channel="paper",
        actor=world.user("manager"),
    )
    assert answer.get_position_display() == "Acknowledged on paper (signed form)"
    address = world.lots["paper_no_login"].label
    assert answer.signing_as == f"Neighbor at {address} (signed paper form)"
    counts = signoffs.summary(req)["counts"]
    assert counts[SignoffState.ACKNOWLEDGED] == 1 and counts[SignoffState.APPROVED] == 0
    answer.signing_as = "Somebody else"
    with pytest.raises(AppendOnlyError):
        answer.save()
    with pytest.raises(AppendOnlyError), system_access("persona"):
        SignoffResponse.objects.filter(pk=answer.pk).update(signer_name="X")


@pytest.mark.scenario("arc.acknowledgements", persona="joint_a")
def test_a_removing_an_affected_home_withdraws_its_waiting_acknowledgement(
    world, as_, effects
):
    from arc import services as arc
    from arc.models import SignoffState

    req = _a_request(world)
    arc.ARC.apply(req, "submit", actor=world.user("sole_owner"))  # submitted: removable
    _a_affect(world, req, ["joint", "paper_no_login"], effects=effects)
    rows = _a_signoffs(req)
    effects.mark()
    _a_affect(world, req, ["paper_no_login"], effects=effects)
    rows = _a_signoffs(req)
    assert rows[world.lots["joint"].pk].state == SignoffState.WITHDRAWN  # kept, marked
    assert rows[world.lots["paper_no_login"].pk].state == SignoffState.PENDING
    assert effects.audit("arc.affected_lots_set")[-1].metadata["withdrawn"] == 1
    link = reverse("signoff_detail", args=[rows[world.lots["joint"].pk].pk])
    assert as_("joint_a").get(link).status_code == 404
    assert link.encode() not in as_("joint_a").get(reverse("signoffs_mine")).content


@pytest.mark.scenario("arc.acknowledgements", persona="president")
def test_a_view_as_the_neighbor_shows_it_read_only_and_sends_nothing(
    world, as_, effects, settings
):
    from arc.models import SignoffState

    settings.SEED_DEMO_ALLOWED = True  # View as a person: test systems only
    settings.DEPLOYMENT_STAGE = "poc"
    req = _a_in_review(world)
    _a_affect(world, req, ["joint"], effects=effects)
    signoff = _a_signoffs(req)[world.lots["joint"].pk]
    link = reverse("signoff_detail", args=[signoff.pk])
    client = as_("president")
    client.post(reverse("person_preview_start", args=[world["joint_a"].person.pk]))
    assert link.encode() in client.get(reverse("signoffs_mine")).content
    page = client.get(link)
    assert page.status_code == 200
    assert b"Send my acknowledgment" not in page.content
    response = client.post(link, {"position": "approved", "signer_name": "Someone"})
    assert response.status_code == 403
    signoff.refresh_from_db()
    assert signoff.state == SignoffState.PENDING
    client.post(reverse("owner_preview_stop"))


# --- 2. Several kinds and places in one request (0.71.0) ------------------------------------


@pytest.fixture
def a_types(world):
    from arc.models import ArcProjectType
    from core.scoping import system_access

    with system_access("persona project types"):
        for name in ("Patio", "Hot tub", "Fence"):
            ArcProjectType.objects.update_or_create(name=name, defaults={"active": True})


def _a_new_request(client, lot, **extra):
    data = {
        "lot": lot.pk,
        "project_types": ["Patio", "Hot tub"],
        "locations": ["side", "rear"],
        "title": "Patio and hot tub (persona)",
        "description": "Paver patio with a spa",
        "planned_start": timezone.localdate().isoformat(),
        **extra,
    }
    return client.post(reverse("arc_list") + "?mine=1", data)


@pytest.mark.scenario("arc.multiple_choices")
@pytest.mark.parametrize(
    "who", ["sole_owner", "joint_b", "mixed_sole", "two_lots", "phone_only", "arc_reviewer"]
)
def test_a_an_owner_files_one_request_with_several_kinds_and_places(world, as_, a_types, who):
    from arc.models import ArcRequest, ArcRequestRevision
    from core.scoping import system_access

    client = as_(who)
    assert _a_new_request(client, world[who].lot).status_code == 302
    req = ArcRequest.objects.for_user(world.user(who)).get(title="Patio and hot tub (persona)")
    assert req.project_types == ["Patio", "Hot tub"] and req.locations == ["side", "rear"]
    page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert "Patio, hot tub" in page and "Side and back" in page
    changed = client.post(
        reverse("arc_edit", args=[req.pk]),
        {
            "project_types": ["Patio"],
            "locations": ["rear"],
            "title": "Patio and hot tub (persona)",
            "description": "Paver patio with a spa",
            "planned_start": timezone.localdate().isoformat(),
        },
    )
    assert changed.status_code == 302
    req.refresh_from_db()
    assert (req.project_types, req.locations) == (["Patio"], ["rear"])
    with system_access("persona"):
        rev = ArcRequestRevision.objects.get(request=req)  # the earlier wording, append-only
    assert rev.types_display == "Patio, hot tub" and rev.locations_display == "Side and back"


@pytest.mark.scenario("arc.multiple_choices", persona="sole_owner")
def test_a_the_form_needs_a_kind_and_a_place_and_known_values_only(world, as_, a_types):
    from arc import services as arc
    from arc.models import ArcRequest

    client = as_("sole_owner")
    lot = world["sole_owner"].lot
    for bad in ({"project_types": []}, {"locations": []}, {"locations": ["roof"]}):
        assert _a_new_request(client, lot, **bad).status_code == 200  # shown again with errors
    assert not ArcRequest.objects.for_user(world.user("sole_owner")).exists()
    for kw in (
        {"project_types": ["Fence", "Moat"], "locations": ["rear"]},
        {"project_types": ["Fence"], "locations": ["roof"]},
    ):
        with pytest.raises(arc.ArcError):
            _a_request(world, **kw)


@pytest.mark.scenario("arc.multiple_choices")
@pytest.mark.parametrize(
    "who", ["joint_a", "two_lots", "tenant", "view_only", "former_owner", "committee_chair"]
)
def test_a_another_owners_request_and_its_edit_page_are_404(world, as_, a_types, who):
    req = _a_request(world, project_types=["Fence"], locations=["rear"])
    client = as_(who)
    assert _a_refused(client.get(reverse("arc_detail", args=[req.pk])))
    assert _a_refused(client.get(reverse("arc_edit", args=[req.pk])))
    assert _a_refused(client.post(reverse("arc_edit", args=[req.pk]), {"title": "Mine now"}))
    req.refresh_from_db()
    assert req.title == "Rear deck (persona)"


@pytest.mark.scenario("arc.multiple_choices")
@pytest.mark.parametrize("who", ["arc_reviewer", "president", "manager"])
def test_a_reviewers_read_the_choices_but_never_edit_the_owners_request(
    world, as_, a_types, who
):
    req = _a_request(
        world, who="two_lots", project_types=["Patio", "Hot tub"], locations=["side", "rear"]
    )
    client = as_(who)
    page = client.get(reverse("arc_detail", args=[req.pk]))
    assert page.status_code == 200 and b"Side and back" in page.content
    assert client.get(reverse("arc_edit", args=[req.pk])).status_code == 403


# --- 3. Paper forms through the association inbox (0.71.0 part D) ---------------------------

DOMAIN = "oakcreek.example"
REPLY = f"board@{DOMAIN}"
ARC_ADDR = f"arc@{DOMAIN}"


@pytest.fixture
def a_paper(world, settings, monkeypatch):
    """The inbox on, an ARC topic address, and the sole owner's request with
    two neighbors asked: the joint owners' home (left) and the paper owner
    without a login (right)."""
    from arc import signoffs
    from arc import services as arc
    from arc.models import ArcRequest, SignoffRequest
    from comms import inbox
    from comms.models import InboxTopicAddress, InboxTopicKind
    from core import credential_checks, features
    from core.policy import SYSTEM
    from core.scoping import system_access

    monkeypatch.setattr(credential_checks, "resolve", lambda host: ["93.184.215.14"])
    settings.PORTAL_BASE_URL = "https://portal.example.com"
    settings.INBOX_IMAP_HOST = "imap.mailhost.example"
    settings.INBOX_IMAP_PORT = 993
    settings.INBOX_IMAP_USER = REPLY
    settings.INBOX_IMAP_PASSWORD = "fictional-password"  # nosec B105 (test only)
    settings.INBOX_IMAP_FOLDER = "INBOX"
    settings.INBOX_REPLY_ADDRESS = REPLY
    settings.INBOX_AUTHSERV_ID = "mx.mailhost.example"
    features.set_feature(inbox.FEATURE, True, actor=SYSTEM)
    with system_access("persona inbox"):
        InboxTopicAddress.objects.create(
            local_part="arc", kind=InboxTopicKind.ARC, arc_reviewers_see=True
        )
    lot = world["sole_owner"].lot
    signoffs.set_neighbors(
        lot,
        left=world.lots["joint"],
        right=world.lots["paper_no_login"],
        actor=world.user("president"),
    )
    req = _a_request(world, title="Rear fence (persona)", description="4 ft aluminum")
    signoffs.prepare_signoffs(req, actor=world.user("sole_owner"))
    ArcRequest.objects.unscoped("persona").filter(pk=req.pk).update(state="neighbors")
    req.refresh_from_db()
    with system_access("persona"):
        SignoffRequest.objects.filter(arc_request=req).update(sent_at=timezone.now())
    rows = _a_signoffs(req)
    assert arc  # imported for the request's services
    return {"req": req, "right": rows[world.lots["paper_no_login"].pk]}


def _a_received(a_paper, sender="pat.paper@mail.example"):
    from arc import paper
    from arc.models import ArcPaperScan
    from arc.tests import test_paper_inbox as pi
    from core.scoping import system_access

    ref = paper.reference_for_request(a_paper["req"]).text
    pi.deliver(
        pi.raw_email(
            subject=f"Signed form {ref}",
            sender=sender,
            files=[("form.png", "image/png", pi.png_bytes())],
        )
    )
    with system_access("persona"):
        return ArcPaperScan.objects.order_by("pk").last()


def _a_rows(world, a_paper, **kw):
    from arc import paper

    row = {
        "signoff_id": a_paper["right"].pk,
        "signer_name": world["paper_no_login"].person.display_name,
        "signed_on": "",
    }
    row.update(kw)
    return [paper.Row(**row)]


@pytest.mark.scenario("arc.paper_inbox", persona="sole_owner")
def test_a_the_printed_form_carries_its_reference_qr_and_the_inbox_address(world, a_paper):
    from arc import paper, signoffs
    from core.tests.pdftext import pdf_text

    req = a_paper["req"]
    text = pdf_text(signoffs.signoff_form_pdf(req))
    ref = paper.reference_for_request(req).text
    assert ref.startswith(f"ARC-{req.pk}-") and ref in text
    assert ARC_ADDR in text and "scan or photograph" in text and "answer online" in text
    signoffs.signoff_form_pdf(req)  # a reprint keeps the same reference
    assert paper.reference_for_request(req).text == ref


@pytest.mark.scenario("arc.paper_inbox")
@pytest.mark.parametrize("who", ["arc_reviewer", "president", "secretary"])
def test_a_a_reviewer_or_board_member_confirms_the_emailed_scan_and_only_then_it_counts(
    world, as_, effects, a_paper, who
):
    from arc import paper
    from arc.models import PaperScanState, SignoffResponse, SignoffState
    from comms import inbox
    from comms.models import InboxState
    from core.scoping import system_access

    scan = _a_received(a_paper)
    assert scan.arc_request_id == a_paper["req"].pk and scan.found_in == "subject"
    assert inbox.current_state(scan.email) == InboxState.FILED
    with system_access("persona"):
        assert not SignoffResponse.objects.filter(signoff__arc_request=a_paper["req"]).exists()
    # The applicant sees it is being checked, with no check form.
    page = as_("sole_owner").get(reverse("arc_detail", args=[a_paper["req"].pk])).content
    assert b"Paper form received, being checked" in page
    assert b'data-testid="paper-confirm-form"' not in page
    # The checker sees the form and the scan (private, no-store).
    client = as_(who)
    page = client.get(reverse("arc_detail", args=[a_paper["req"].pk])).content
    assert b'data-testid="paper-confirm-form"' in page
    got = client.get(
        reverse("arc_paper_file", args=[a_paper["req"].pk, scan.pk, scan.attachment_ids[0]])
    )
    assert got.status_code == 200 and got["Cache-Control"] == "private, no-store"
    effects.mark()
    check = paper.confirm(scan, world.user(who), _a_rows(world, a_paper, objection=True))
    with system_access("persona"):
        answer = SignoffResponse.objects.get(signoff=a_paper["right"])
    assert answer.position == SignoffState.ACKNOWLEDGED  # an objection on paper is flagged only
    assert check.outcome == PaperScanState.CONFIRMED
    (event,) = effects.audit("arc.paper_confirmed")
    assert event.actor_id == world.user(who).pk and event.metadata["acknowledged"] == 1
    assert effects.audit("arc.signoff_objection_marked")
    with pytest.raises(paper.PaperError):  # once per scan
        paper.confirm(scan, world.user("president"), _a_rows(world, a_paper))


@pytest.mark.scenario("arc.paper_inbox")
@pytest.mark.parametrize(
    "who", ["manager", "auditor", "sole_owner", "joint_a", "tenant", "sysadmin", "two_lots"]
)
def test_a_nobody_else_checks_or_opens_the_scan(world, as_, a_paper, who):
    from arc import paper
    from arc.models import SignoffResponse
    from core.scoping import system_access

    scan = _a_received(a_paper)
    req = a_paper["req"]
    with pytest.raises(PermissionDenied):
        paper.confirm(scan, world.user(who), _a_rows(world, a_paper))
    client = as_(who)
    file_url = reverse("arc_paper_file", args=[req.pk, scan.pk, scan.attachment_ids[0]])
    assert _a_refused(client.get(file_url))
    url = reverse("arc_paper_check", args=[req.pk, scan.pk, "confirm"])
    assert _a_refused(client.post(url, {"signoff": [str(a_paper["right"].pk)]}))
    with system_access("persona"):
        assert not SignoffResponse.objects.filter(signoff__arc_request=req).exists()


@pytest.mark.scenario("arc.paper_inbox", persona="director")
def test_a_a_board_member_who_owns_a_neighbor_home_is_recused_from_the_check(
    world, effects, a_paper
):
    """D65/D87: the director's own home is recorded as a neighbor of the home."""
    from arc import paper, signoffs

    signoffs.set_neighbors(
        world["sole_owner"].lot,
        left=world.lots["joint"],
        right=world.lots["paper_no_login"],
        others=[world.lots["director"]],
        actor=world.user("president"),
    )
    scan = _a_received(a_paper)
    effects.mark()
    with pytest.raises(PermissionDenied):
        paper.confirm(scan, world.user("director"), _a_rows(world, a_paper))
    assert effects.audit("policy.own_matter_refused")


@pytest.mark.scenario("arc.paper_inbox", persona="arc_reviewer")
def test_a_a_reviewer_never_confirms_a_scan_they_emailed_themselves(world, effects, a_paper):
    from arc import paper

    scan = _a_received(a_paper, sender=world["arc_reviewer"].email)
    effects.mark()
    with pytest.raises(paper.PaperError):
        paper.confirm(scan, world.user("arc_reviewer"), _a_rows(world, a_paper))
    assert effects.audit("arc.paper_check_refused")[-1].metadata["reason"] == "own_email"
    paper.confirm(scan, world.user("president"), _a_rows(world, a_paper))  # another one checks


@pytest.mark.scenario("arc.paper_inbox")
@pytest.mark.parametrize("who", ["manager", "president", "secretary"])
def test_a_staff_print_a_blank_application_naming_an_owner_of_that_home(
    world, as_, effects, a_paper, who
):
    from arc import paper
    from arc.models import ArcPaperReference, PaperFormKind
    from core.scoping import system_access
    from core.tests.pdftext import pdf_text

    lot = world.lots["two_lots_1"]
    response = as_(who).post(
        reverse("arc_paper_application"),
        {"lot": lot.label, "person": str(world["two_lots"].person.pk)},
    )
    assert response.status_code == 200 and response["Content-Type"] == "application/pdf"
    with system_access("persona"):
        ref = ArcPaperReference.objects.filter(kind=PaperFormKind.APPLICATION).latest("pk")
    assert ref.lot_id == lot.pk and ref.person_id == world["two_lots"].person.pk
    text = pdf_text(response.content)
    assert ref.text in text and ARC_ADDR in text
    assert world["two_lots"].person.display_name in text
    assert effects.audit("arc.paper_application_printed")
    with pytest.raises(paper.PaperError):  # only an owner of that home is named
        paper.issue_application_reference(lot, world["sole_owner"].person, world.user(who))


@pytest.mark.scenario("arc.paper_inbox", persona="arc_reviewer")
def test_a_an_arc_reviewer_prints_a_blank_application_for_a_home_without_reading_owners(
    world, as_, effects, a_paper
):
    """An ARC reviewer does not read the owner register (no lot.view_all): the
    application is printed for the home, and naming an owner is refused."""
    from arc.models import ArcPaperReference, PaperFormKind
    from core.scoping import system_access

    client = as_("arc_reviewer")
    lot = world.lots["two_lots_1"]
    response = client.post(reverse("arc_paper_application"), {"lot": lot.label})
    assert response["Content-Type"] == "application/pdf"
    with system_access("persona"):
        ref = ArcPaperReference.objects.filter(kind=PaperFormKind.APPLICATION).latest("pk")
    assert ref.lot_id == lot.pk and ref.person_id is None
    named = client.post(
        reverse("arc_paper_application"),
        {"lot": lot.label, "person": str(world["two_lots"].person.pk)},
    )
    assert named["Content-Type"].startswith("text/html")
    assert b"Choose one of the home" in named.content


@pytest.mark.scenario("arc.paper_inbox")
@pytest.mark.parametrize("who", ["sole_owner", "tenant", "auditor", "committee_chair"])
def test_a_owners_and_others_cannot_print_a_blank_application(world, as_, a_paper, who):
    assert as_(who).get(reverse("arc_paper_application")).status_code == 403


# --- 4. Two matching votes, referral, send back and appeals (0.56.0) ------------------------


@pytest.fixture
def a_second_reviewer(world):
    """The committee chair is appointed to the ARC too: the persona world has
    one ARC reviewer, and arc.approvals_required (2) needs two not recused."""
    from community import services as community
    from community.models import AppointedBy, Role
    from core.policy import SYSTEM

    community.grant_role(
        person=world["committee_chair"].person,
        role=Role.ARC_REVIEWER,
        start_date=timezone.localdate() - datetime.timedelta(days=10),
        appointed_by=AppointedBy.BOARD,
        actor=SYSTEM,
    )
    return world.user("committee_chair")


def _a_decide(world, req, who, outcome="approved", **kw):
    from arc import services as arc

    kw.setdefault("citation", CITE)
    return arc.decide(req, outcome=outcome, actor=world.user(who), **kw)


@pytest.mark.scenario("arc.two_votes", persona="arc_reviewer")
def test_a_two_matching_reviewer_votes_decide_and_the_applicant_is_emailed(
    world, as_, effects, a_second_reviewer
):
    from arc import notify
    from arc import services as arc
    from arc.models import ArcState, Decision, DecisionVote
    from core.append_only import AppendOnlyError
    from core.scoping import system_access
    from core.tests.pdftext import pdf_text

    req = _a_in_review(world)
    first = _a_decide(world, req, "arc_reviewer")
    assert not first and (first.have, first.need) == (1, 2)
    assert not _a_decide(world, req, "arc_reviewer")  # a repeat counts once
    req.refresh_from_db()
    assert req.state == ArcState.IN_REVIEW
    effects.mark()
    decision = _a_decide(world, req, "committee_chair")
    assert isinstance(decision, Decision) and decision.outcome == ArcState.APPROVED
    assert sorted(decision.agreed_by) == sorted(
        [world.user("arc_reviewer").pk, world.user("committee_chair").pk]
    )
    req.refresh_from_db()
    assert req.state == ArcState.APPROVED
    assert effects.audit("arc.decision_vote")
    text = pdf_text(arc.decision_letter(req, decision))
    assert "Decided by:" in text
    effects.mark()
    assert notify.send_decision_email(decision.pk) >= 1
    (message,) = effects.emailed("sole_owner")
    assert "Rear deck (persona)" in message.subject and "approved" in message.subject.lower()
    assert reverse("arc_detail", args=[req.pk]) in message.body
    with system_access("persona"):
        vote = DecisionVote.objects.filter(request=req).first()
    vote.outcome = ArcState.DENIED
    with pytest.raises(AppendOnlyError):
        vote.save()
    # The owner's page shows the outcome, never the votes.
    page = as_("sole_owner").get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert 'data-testid="arc-decision-panel"' not in page


@pytest.mark.scenario("arc.two_votes", persona="committee_chair")
def test_a_a_disagreement_waits_and_different_conditions_do_not_match(
    world, effects, a_second_reviewer
):
    from arc.models import ArcState

    req = _a_in_review(world)
    _a_decide(world, req, "arc_reviewer", outcome="approved_with_conditions", conditions="Stain")
    pending = _a_decide(
        world, req, "committee_chair", outcome="approved_with_conditions", conditions="Paint"
    )
    assert not pending and pending.conditions_differ
    req.refresh_from_db()
    assert req.state == ArcState.IN_REVIEW
    decision = _a_decide(
        world, req, "committee_chair", outcome="approved_with_conditions", conditions="  stain "
    )
    assert decision.outcome == ArcState.APPROVED_WITH_CONDITIONS


@pytest.mark.scenario("arc.two_votes")
@pytest.mark.parametrize("who", ["manager", "sole_owner", "auditor", "tenant", "sysadmin"])
def test_a_the_manager_the_applicant_and_others_never_vote(world, who):
    from arc.models import DecisionVote
    from core.scoping import system_access

    req = _a_in_review(world)
    with pytest.raises(PermissionDenied):
        _a_decide(world, req, who)
    with system_access("persona"):
        assert not DecisionVote.objects.filter(request=req).exists()


@pytest.mark.scenario("arc.two_votes", persona="arc_reviewer")
def test_a_a_recused_reviewer_is_refused_audited_and_never_counted(
    world, effects, a_second_reviewer
):
    from arc import services as arc
    from arc.models import DecisionVote
    from core.scoping import system_access
    from core.workflow import WorkflowError

    req = _a_in_review(world)
    _a_affect(world, req, ["arc_reviewer"], who="manager", effects=effects)
    effects.mark()
    with pytest.raises(WorkflowError, match="recused"):
        _a_decide(world, req, "arc_reviewer")
    assert effects.audit("policy.own_matter_refused")
    with system_access("persona"):
        assert not DecisionVote.objects.filter(request=req).exists()
    assert world.user("arc_reviewer").pk not in arc.eligible_ids(req, arc.VoteStage.REVIEW)


@pytest.mark.scenario("arc.two_votes")
@pytest.mark.parametrize("who", ["president", "treasurer"])
def test_a_too_few_reviewers_send_the_request_to_the_board_meeting(world, effects, who):
    """The persona ARC has one reviewer: the request goes on the board agenda
    once, and board members vote there with the minutes reference."""
    from arc import services as arc
    from arc.models import ArcState, Decision
    from core.scoping import system_access
    from governance.models_agenda import AgendaItem

    req = _a_in_review(world)
    effects.mark()
    with pytest.raises(arc.ArcError):
        _a_decide(world, req, "arc_reviewer")  # referred: the board decides now
    req.refresh_from_db()
    assert req.referred_stage == arc.VoteStage.REVIEW
    assert effects.audit("arc.referred_to_meeting")
    with system_access("persona"):
        assert AgendaItem.objects.filter(title__startswith=f"ARC request #{req.pk}").count() == 1
    with pytest.raises(arc.ArcError):  # the minutes reference is required
        _a_decide(world, req, who)
    other = "secretary"
    assert not _a_decide(world, req, who, at_meeting="Minutes 2026-12 item 4")
    decision = _a_decide(world, req, other, at_meeting="Minutes 2026-12 item 4")
    assert isinstance(decision, Decision) and decision.at_board_meeting.startswith("Minutes")
    req.refresh_from_db()
    assert req.state == ArcState.APPROVED


@pytest.mark.scenario("arc.two_votes", persona="sole_owner")
def test_a_send_back_for_changes_emails_the_owner_who_resubmits(
    world, as_, effects, a_second_reviewer
):
    from arc import services as arc
    from arc.models import ArcState

    req = _a_in_review(world)
    with pytest.raises(arc.ArcError):  # comments are required
        _a_decide(world, req, "arc_reviewer", outcome=arc.SEND_BACK, reasons="")
    _a_decide(world, req, "arc_reviewer", outcome=arc.SEND_BACK, reasons="Show the gate.")
    effects.mark()
    _a_decide(world, req, "committee_chair", outcome=arc.SEND_BACK, reasons="Show the gate.")
    req.refresh_from_db()
    assert req.state == ArcState.CHANGES_REQUESTED
    (message,) = effects.emailed("sole_owner")
    assert "Changes requested" in message.subject
    assert "Show the gate" not in message.body  # a link only; comments on the page
    page = as_("sole_owner").get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert "Show the gate." in page
    # Only an owner of the home resubmits.
    assert not arc.may_resubmit(req, world.user("joint_a"))
    with pytest.raises(Exception):  # noqa: B017 - PermissionDenied or WorkflowError
        arc.resubmit(req, actor=world.user("arc_reviewer"))
    req = arc.resubmit(req, actor=world.user("sole_owner"))
    assert req.state == ArcState.IN_REVIEW


@pytest.mark.scenario("arc.two_votes")
@pytest.mark.parametrize("who", ["president", "treasurer", "secretary", "director"])
def test_a_an_appeal_is_decided_by_board_members_who_took_no_part(
    world, effects, a_second_reviewer, who
):
    from arc import services as arc
    from arc.models import ArcState

    req = _a_in_review(world)
    for reviewer in ("arc_reviewer", "committee_chair"):
        _a_decide(world, req, reviewer, outcome=ArcState.DENIED, reasons="Too tall")
    req.refresh_from_db()
    assert req.state == ArcState.DENIED
    req = arc.ARC.apply(req, "appeal", actor=world.user("sole_owner"), note="Lowered it")
    # A reviewer who decided the original never decides the appeal.
    with pytest.raises((arc.ArcError, PermissionDenied)):
        arc.decide_appeal(
            req, outcome=ArcState.APPROVED, reasons="ok", actor=world.user("arc_reviewer")
        )
    others = [b for b in P.BOARD if b != who]
    assert not arc.decide_appeal(
        req, outcome=ArcState.APPROVED, reasons="Lower now", citation=CITE, actor=world.user(who)
    )
    decision = arc.decide_appeal(
        req,
        outcome=ArcState.APPROVED,
        reasons="Lower now",
        citation=CITE,
        actor=world.user(others[0]),
    )
    assert decision.is_appeal
    assert sorted(decision.agreed_by) == sorted([world.user(who).pk, world.user(others[0]).pk])
