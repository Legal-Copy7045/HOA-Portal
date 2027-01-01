"""Governance area scenarios (B084): every role-facing governance and ARC feature
that was still in ``baseline_b083``, walked end to end as every persona it
concerns.

Who may act does it through the real pages, signed in through the real
sign-in pages (password, then the authenticator code; fresh checks come from
that session, never from switching MFA off), and the outcome is asserted: the
records and their fields, the state, the audit row, the emails (recipients and
facts, not tone wording), Paper mail letters and PDFs. Everyone else gets the
exact refusal the policy or the scoping gives (403 for an action the persona
may not take on a page they reach, 404 outside their scope, the sign-in page
without a session) and nothing is recorded, sent or audited; where the rule
audits a refusal (own matters, D65/D87), that row is asserted too. Services
are called directly only to set a scenario up, or where no page exists (the
worker's jobs), and each such place says so.

The settings that change a function (``matrix.VARIANTS``) are walked with
``@variants.cases``; the few states that mechanism cannot express stay local,
with a comment. The four parts keep their own prefixes (``a_``, ``b_``,
``c_``, ``d_``) for helpers, fixtures and tests:

* Part A: ARC (neighbor acknowledgements and D142 'signing as', several kinds and places, paper forms through the inbox, two matching votes)
* Part B: board agenda, guided meeting, meeting workspace, the Voting page, board actions
* Part C: e-signatures and the seal, signing capacity (D142), the Annual Board Letter workflow, governing documents
* Part D: nominations and paper voting notices, resolution reads and the daily summary, staff contact changes, the seller's notice, expense claims
"""

from __future__ import annotations

import datetime
import hashlib
import io
import json
from unittest import mock

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import personas as P
from regression.scenarios import variants

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _rules_before_0870(monkeypatch):
    """These scenarios walk the two-person path of "keys.service_change", "agenda.reply"; the owner's
    starting values (D181 addendum) are walked in
    core/tests/test_approval_rules_start.py."""
    from core.tests.approval_before import before_0870

    before_0870(monkeypatch, "keys.service_change", "agenda.reply")


# ==============================================================================================
# Part A: ARC (neighbor acknowledgements and D142 'signing as', several kinds and places, paper forms through the inbox, two matching votes)
# ==============================================================================================


CITE = "Decl. 9.3 (persona)"
MINUTES = "Minutes 2026-12, item 4 (persona)"
# Every persona with a working login (the unenrolled login can only enroll: it
# is walked with the personas who have no login).
SIGNED_IN = [k for k in P.LOGINS if k != "unenrolled"]
NO_LOGIN = [s.key for s in P.PERSONAS if not s.login]  # anonymous to the portal
BOARD = list(P.BOARD)
INTAKE = [*BOARD, "manager", "arc_reviewer"]  # arc.intake
# Who reads every ARC request (arc.view_all) and the applicant: everyone else
# is outside the sole owner's request (404).
SEES_REQUEST = {*BOARD, "manager", "auditor", "arc_reviewer", "sole_owner"}


def _a_scope_code(who: str, inside: int) -> int:
    """The refusal a persona gets: ``inside`` when the request is in their
    scope, 404 when it is not (core.scoping: out of scope is 404)."""
    return inside if who in SEES_REQUEST else 404


def _a_signoffs(req):
    from arc.models import SignoffRequest
    from core.scoping import system_access

    with system_access("persona signoffs"):
        return {s.lot_id: s for s in SignoffRequest.objects.filter(arc_request=req)}


def _a_responses(req):
    from arc.models import SignoffResponse
    from core.scoping import system_access

    with system_access("persona responses"):
        return list(SignoffResponse.objects.filter(signoff__arc_request=req).order_by("pk"))


def _a_votes(req):
    from arc.models import DecisionVote
    from core.scoping import system_access

    with system_access("persona votes"):
        return list(DecisionVote.objects.filter(request=req).order_by("pk"))


def _a_request(world, who="sole_owner", **kw):
    """Setup: the owner's request as the New request page files it."""
    from arc import services as arc

    kw.setdefault("title", "Rear deck (persona)")
    kw.setdefault("description", "A 12 by 16 foot cedar deck.")
    return arc.create_request(lot=world[who].lot, actor=world.user(who), **kw)


def _a_in_review(world, who="sole_owner", **kw):
    """Setup: filed, submitted by the owner (no neighbor plan on the persona
    street) and marked received complete by the manager: the clock runs."""
    from arc import services as arc

    req = _a_request(world, who, **kw)
    arc.ARC.apply(req, "submit", actor=world.user(who))
    return arc.ARC.apply(req, "accept", actor=world.user("manager"))


def _a_post_affected(client, req, world, lot_names):
    labels = "; ".join(world.lots[n].label for n in lot_names)
    return client.post(reverse("arc_affected", args=[req.pk]), {"lots": labels})


def _a_messages(response) -> str:
    return " ".join(str(m) for m in response.wsgi_request._messages)


def _a_is_sign_in(response) -> bool:
    return response.status_code == 302 and response["Location"].startswith(reverse("account_login"))


def _a_is_enroll(response) -> bool:
    """The unenrolled login is sent to finish setting up its sign-in."""
    return response.status_code == 302 and response["Location"].startswith("/account")


# =============================================================================================
# 1. arc.acknowledgements: affected homes are asked (0.62.0); 'signing as' (D142)
# =============================================================================================


@pytest.fixture
def a_review(world):
    return _a_in_review(world)


@pytest.mark.scenario("arc.acknowledgements")
@pytest.mark.parametrize("who", INTAKE)
def test_a_intake_staff_add_affected_homes_and_their_owners_are_emailed_a_link(
    world, as_, effects, a_review, who
):
    client = as_(who)
    effects.mark()
    response = _a_post_affected(client, a_review, world, ["joint", "paper_no_login"])
    assert response.status_code == 302
    rows = _a_signoffs(a_review)
    assert set(rows) == {world.lots["joint"].pk, world.lots["paper_no_login"].pk}
    joint, paper = rows[world.lots["joint"].pk], rows[world.lots["paper_no_login"].pk]
    assert joint.state == paper.state == "pending"
    # Asked at once: the paper home on the printed form, still counted as asked.
    assert joint.sent_at is not None and paper.sent_at is not None
    link = reverse("signoff_detail", args=[joint.pk])
    for owner in ("joint_a", "joint_b"):
        (message,) = effects.emailed(owner)
        assert message.to == [world[owner].email]
        assert link in message.body
        assert "12 by 16" not in message.body  # a link only, never the plans
    assert {a for m in effects.emails for a in m.to} == {
        world["joint_a"].email,
        world["joint_b"].email,
    }
    a_review.refresh_from_db()
    assert a_review.state == "in_review"  # the review continues
    (event,) = effects.audit("arc.affected_lots_set")
    assert event.actor_id == world.user(who).pk and event.metadata["asked"] == 2
    for value in (world["joint_a"].email, world.lots["joint"].label):
        assert value not in str(event.metadata)


@pytest.mark.scenario("arc.acknowledgements", persona="manager")
def test_a_saving_the_same_affected_homes_again_asks_nobody_twice(world, as_, effects, a_review):
    client = as_("manager")
    _a_post_affected(client, a_review, world, ["joint"])
    effects.mark()
    assert _a_post_affected(client, a_review, world, ["joint"]).status_code == 302
    assert effects.emails == []
    assert len(_a_signoffs(a_review)) == 1


@pytest.mark.scenario("arc.acknowledgements")
@pytest.mark.parametrize("who", [k for k in SIGNED_IN if k not in INTAKE])
def test_a_people_outside_intake_are_refused_changing_affected_homes(
    world, as_, effects, a_review, who
):
    """The applicant and the auditor read the request (403); everyone else
    is outside its scope (404). Nothing is asked, emailed or audited."""
    client = as_(who)
    effects.mark()
    response = _a_post_affected(client, a_review, world, ["joint"])
    assert response.status_code == _a_scope_code(who, 403), who
    assert _a_signoffs(a_review) == {}
    assert effects.emails == [] and effects.audit("arc.affected_lots_set") == []


@pytest.mark.scenario("arc.acknowledgements")
@pytest.mark.parametrize("who", [*NO_LOGIN, "unenrolled"])
def test_a_people_without_a_working_login_reach_no_arc_page(world, as_, a_review, who):
    """No login (paper owners, household members, the vendor, anonymous):
    sent to sign in. A login without a second factor: sent to enroll."""
    client = as_("anonymous" if who in NO_LOGIN else who)
    check = _a_is_sign_in if who in NO_LOGIN else _a_is_enroll
    assert check(client.get(reverse("arc_detail", args=[a_review.pk])))
    assert check(_a_post_affected(client, a_review, world, ["joint"]))
    assert _a_signoffs(a_review) == {}


@pytest.mark.scenario("arc.acknowledgements", persona="arc_reviewer")
def test_a_reviewer_adding_their_own_home_is_refused_and_nothing_changes(
    world, as_, effects, a_review
):
    """BUG-002 / D65: adding a home the reviewer owns would recuse them."""
    from arc import services as arc

    client = as_("arc_reviewer")
    effects.mark()
    response = _a_post_affected(client, a_review, world, ["joint", "arc_reviewer"])
    assert response.status_code == 302
    assert "would recuse you" in _a_messages(response)
    assert _a_signoffs(a_review) == {}
    assert effects.emails == [] and effects.audit("arc.affected_lots_set") == []
    # Refused before anything changed, so the reviewer is not recused; the
    # attempt is audited as an own-matter refusal (owner 2026-12-08), ids only.
    [refusal] = effects.audit("policy.own_matter_refused")
    assert refusal.actor_id == world.user("arc_reviewer").pk and refusal.outcome == "denied"
    assert refusal.metadata == {
        "area": "ARC",
        "object_id": str(a_review.pk),
        "action": "affected_lots",
    }
    assert not arc.is_recused(world.user("arc_reviewer"), a_review)


def _a_with_photo(world, req):
    import io

    from django.core.files.uploadedfile import SimpleUploadedFile
    from PIL import Image

    from documents.attachments import attach

    raw = io.BytesIO()
    Image.new("RGB", (60, 40), "green").save(raw, "JPEG")
    photo = SimpleUploadedFile("back yard.jpg", raw.getvalue(), content_type="image/jpeg")
    attach(req, photo, actor=world.user("sole_owner"))


@pytest.mark.scenario("arc.acknowledgements")
@pytest.mark.parametrize("who", ["sole_owner", "manager", "president"])
def test_a_the_printed_form_brings_the_plans_and_photos(world, as_, effects, a_review, who):
    """D-ARC-PAPER-FILES: for a neighbor who signs on paper."""
    import io

    from pypdf import PdfReader

    _a_with_photo(world, a_review)
    effects.mark()
    response = as_(who).get(reverse("arc_signoff_form", args=[a_review.pk]))
    assert response.status_code == 200
    pages = [p.extract_text() for p in PdfReader(io.BytesIO(response.content)).pages]
    assert "Attachment 1 of 1" in pages[-1] and "back yard.jpg" in pages[-1]
    (event,) = effects.audit("attachment.downloaded")
    assert event.actor_id == world.user(who).pk and event.metadata["view"] == "paper form"
    assert effects.emails == []


@pytest.mark.scenario("arc.acknowledgements")
@pytest.mark.parametrize("who", ["joint_a", "paper_owner"])
def test_a_other_owners_never_print_the_form_with_its_plans(world, as_, effects, a_review, who):
    _a_with_photo(world, a_review)
    effects.mark()
    response = as_(who).get(reverse("arc_signoff_form", args=[a_review.pk]))
    assert response.status_code == _a_scope_code(who, 403)
    assert effects.audit("attachment.downloaded") == []


def _a_add_by_hand(client, req, lot):
    return client.post(reverse("arc_signoff_action", args=[req.pk, "add_lot"]), {"lot": lot.label})


@pytest.mark.scenario("arc.acknowledgements", persona="president")
def test_a_a_home_the_board_adds_by_hand_to_the_list_recuses_its_owner_from_the_review(
    world, as_, effects, a_review
):
    """Owner 2026-12-08 (D87 addendum): a home the committee or the board put on
    the list and still asked, added by hand included, recuses its people like an
    affected home: the ARC reviewer who owns it can no longer decide the
    request, and the refusal is audited."""
    from arc import services as arc
    from arc.models import DecisionVote
    from core.scoping import system_access

    reviewer = world.user("arc_reviewer")
    assert not arc.is_recused(reviewer, a_review)
    effects.mark()
    response = _a_add_by_hand(as_("president"), a_review, world.lots["arc_reviewer"])
    assert response.status_code == 302 and "Neighbor added" in _a_messages(response)
    assert world.lots["arc_reviewer"].pk in _a_signoffs(a_review)
    assert [e.metadata for e in effects.audit("arc.signoff_added")] == [
        {"kind": "lot", "by": "committee"}
    ]
    assert _a_signoffs(a_review)[world.lots["arc_reviewer"].pk].committee_added
    assert arc.is_recused(reviewer, a_review)
    effects.mark()
    vote = _a_vote(as_("arc_reviewer"), a_review)
    assert vote.status_code == 302 and "recused" in _a_messages(vote)
    with system_access("persona votes"):
        assert not DecisionVote.objects.filter(request=a_review).exists()
    [refusal] = effects.audit("policy.own_matter_refused")
    assert refusal.actor_id == reviewer.pk and refusal.metadata["area"] == "arc"


@pytest.mark.scenario("arc.acknowledgements", persona="arc_reviewer")
def test_a_reviewer_adding_their_own_home_to_the_list_by_hand_is_refused_and_audited(
    world, as_, effects, a_review
):
    from arc import services as arc

    effects.mark()
    response = _a_add_by_hand(as_("arc_reviewer"), a_review, world.lots["arc_reviewer"])
    assert response.status_code == 302 and "would recuse you" in _a_messages(response)
    assert world.lots["arc_reviewer"].pk not in _a_signoffs(a_review)
    assert effects.audit("arc.signoff_added") == [] and effects.emails == []
    [refusal] = effects.audit("policy.own_matter_refused")
    assert refusal.actor_id == world.user("arc_reviewer").pk
    assert refusal.metadata == {
        "area": "ARC",
        "object_id": str(a_review.pk),
        "action": "signoff_add",
    }
    assert not arc.is_recused(world.user("arc_reviewer"), a_review)


@pytest.mark.scenario("arc.acknowledgements", persona="sole_owner")
def test_a_homes_the_applicant_adds_are_asked_but_take_no_reviewer_off_the_request(
    world, as_, effects, a_review, a_second_reviewer
):
    """Owner 2026-12-08 (review 0.85.0 M2): "only homes the committee or board
    adds takes off a reviewer". The applicant puts the ARC reviewer's and the
    president's homes on the list: both are asked, neither is recused, and the
    reviewer's decision vote counts."""
    from arc import services as arc
    from arc import signoffs

    applicant = as_("sole_owner")
    effects.mark()
    for name in ("arc_reviewer", "president"):
        response = _a_add_by_hand(applicant, a_review, world.lots[name])
        assert response.status_code == 302 and "Neighbor added" in _a_messages(response)
    rows = _a_signoffs(a_review)
    for name in ("arc_reviewer", "president"):
        row = rows[world.lots[name].pk]
        assert row.state == "pending" and not row.committee_added and not row.locked
    assert [e.metadata for e in effects.audit("arc.signoff_added")] == [
        {"kind": "lot", "by": "applicant"},
        {"kind": "lot", "by": "applicant"},
    ]
    assert not arc.is_recused(world.user("arc_reviewer"), a_review)
    assert not arc.is_recused(world.user("president"), a_review)
    assert signoffs.is_board_side(world.user("president"), a_review)
    effects.mark()
    vote = _a_vote(as_("arc_reviewer"), a_review)
    assert vote.status_code == 302 and "Your vote is recorded (1 of 2)" in _a_messages(vote)
    assert [v.voter_id for v in _a_votes(a_review)] == [world.user("arc_reviewer").pk]
    assert effects.audit("policy.own_matter_refused") == []


@pytest.mark.scenario("arc.acknowledgements", persona="sole_owner")
def test_a_the_applicant_cannot_add_more_than_the_limit_and_nothing_changes(
    world, as_, effects, a_review
):
    from django.db.models import Max

    from arc import signoffs
    from community.models import Lot
    from community.tests.factories import LotFactory

    # Numbers above the world's homes: the factory's sequence counts per worker process, so in
    # some test orders it reached a world home's number (unique) and the test failed.
    top = Lot.objects.unscoped("test: free lot numbers").aggregate(top=Max("number"))["top"] or 0
    for n in range(signoffs.MAX_EXTRA):
        lot = LotFactory(number=top + 1 + n)
        signoffs.add_signoff_lot(a_review, lot, actor=world.user("sole_owner"))
    before = set(_a_signoffs(a_review))
    effects.mark()
    response = _a_add_by_hand(as_("sole_owner"), a_review, world.lots["arc_reviewer"])
    assert response.status_code == 302
    assert f"You can add up to {signoffs.MAX_EXTRA} homes yourself" in _a_messages(response)
    assert set(_a_signoffs(a_review)) == before
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("arc.acknowledgements", persona="sole_owner")
def test_a_the_applicant_cannot_remove_a_home_the_committee_added(world, as_, effects, a_review):
    from arc import services as arc

    _a_add_by_hand(as_("arc_reviewer"), a_review, world.lots["joint"])
    row = _a_signoffs(a_review)[world.lots["joint"].pk]
    assert row.committee_added and arc.is_recused(world.user("joint_a"), a_review)
    effects.mark()
    response = as_("sole_owner").post(
        reverse("arc_signoff_action", args=[a_review.pk, "withdraw"]), {"signoff": row.pk}
    )
    assert response.status_code == 302 and "only they can remove it" in _a_messages(response)
    assert _a_signoffs(a_review)[world.lots["joint"].pk].state == "pending"
    assert effects.nothing_changed(), effects.changes()
    assert arc.is_recused(world.user("joint_a"), a_review)


@pytest.mark.scenario("arc.acknowledgements")
@pytest.mark.parametrize("who", ["joint_a", "joint_b"])
def test_a_each_neighbor_owner_answers_and_signs_as_owner_of_the_home_asked(
    world, as_, effects, a_review, who
):
    _a_post_affected(as_("manager"), a_review, world, ["joint"])
    signoff = _a_signoffs(a_review)[world.lots["joint"].pk]
    address = world.lots["joint"].label
    link = reverse("signoff_detail", args=[signoff.pk])
    client = as_(who)
    assert link.encode() in client.get(reverse("home")).content  # My items on the dashboard
    assert link.encode() in client.get(reverse("signoffs_mine")).content
    page = client.get(link).content.decode()
    assert f"Owner of {address}" in page  # shown before sending
    name = world[who].person.display_name
    effects.mark()
    response = client.post(link, {"position": "approved", "signer_name": name, "comment": ""})
    assert response.status_code == 302
    (answer,) = _a_responses(a_review)
    assert answer.signer_name == name and answer.position == "approved"
    assert answer.signing_kind == "owner"
    assert answer.signing_as == f"Owner of {address}" and answer.signing_address == address
    (event,) = effects.audit("arc.signoff_answered")
    assert event.actor_id == world.user(who).pk
    assert address not in str(event.metadata) and name not in str(event.metadata)
    for viewer in ("sole_owner", "arc_reviewer"):  # the applicant and a reviewer
        page = as_(viewer).get(reverse("arc_detail", args=[a_review.pk])).content.decode()
        assert f"{name}, Owner of {address}" in page, viewer


@pytest.mark.scenario("arc.acknowledgements", persona="joint_b")
def test_a_once_one_joint_owner_answered_the_other_owners_answer_records_nothing(
    world, as_, effects, a_review
):
    """One acknowledgement per home: the co-owner's later portal answer is
    refused on the page and the first answer stands."""
    _a_post_affected(as_("manager"), a_review, world, ["joint"])
    signoff = _a_signoffs(a_review)[world.lots["joint"].pk]
    link = reverse("signoff_detail", args=[signoff.pk])
    first = as_("joint_a").post(
        link, {"position": "approved", "signer_name": world["joint_a"].person.display_name}
    )
    assert first.status_code == 302
    effects.mark()
    second = as_("joint_b").post(
        link,
        {
            "position": "objected",
            "signer_name": world["joint_b"].person.display_name,
            "comment": "Too close to the line.",
        },
    )
    assert second.status_code == 403  # no longer answerable in the portal
    (answer,) = _a_responses(a_review)
    assert answer.signer_name == world["joint_a"].person.display_name
    assert answer.position == "approved"
    assert effects.audit("arc.signoff_answered") == []


@pytest.mark.scenario("arc.acknowledgements", persona="two_lots")
def test_a_an_owner_of_two_homes_signs_for_the_home_it_was_asked_of(world, as_, a_review):
    _a_post_affected(as_("manager"), a_review, world, ["two_lots_2"])
    signoff = _a_signoffs(a_review)[world.lots["two_lots_2"].pk]
    response = as_("two_lots").post(
        reverse("signoff_detail", args=[signoff.pk]),
        {"position": "approved", "signer_name": world["two_lots"].person.display_name},
    )
    assert response.status_code == 302
    (answer,) = _a_responses(a_review)
    assert answer.signing_address == world.lots["two_lots_2"].label
    assert answer.signing_as == f"Owner of {world.lots['two_lots_2'].label}"


@pytest.mark.scenario("arc.acknowledgements")
@pytest.mark.parametrize("who", [k for k in SIGNED_IN if k not in ("joint_a", "joint_b")])
def test_a_nobody_but_the_neighbor_homes_owners_opens_or_answers_it(
    world, as_, effects, a_review, who
):
    """The applicant, the board, the manager, the home's contacts and every
    other owner: 404 on the page and the answer, nothing recorded."""
    _a_post_affected(as_("manager"), a_review, world, ["joint"])
    signoff = _a_signoffs(a_review)[world.lots["joint"].pk]
    link = reverse("signoff_detail", args=[signoff.pk])
    client = as_(who)
    effects.mark()
    assert client.get(link).status_code == 404, who
    assert client.post(link, {"position": "objected", "signer_name": "X"}).status_code == 404
    assert link.encode() not in client.get(reverse("signoffs_mine")).content
    assert _a_responses(a_review) == [] and effects.audit("arc.signoff_answered") == []
    signoff.refresh_from_db()
    assert signoff.state == "pending"


@pytest.mark.scenario("arc.acknowledgements")
@pytest.mark.parametrize("who", ["manager", "arc_reviewer", "secretary"])
def test_a_staff_record_a_signed_paper_form_as_acknowledged_on_paper(
    world, as_, effects, a_review, who
):
    """The paper owner without a login answers on the printed form."""
    from core.append_only import AppendOnlyError
    from core.scoping import system_access

    _a_post_affected(as_("manager"), a_review, world, ["paper_no_login"])
    signoff = _a_signoffs(a_review)[world.lots["paper_no_login"].pk]
    name = world["paper_no_login"].person.display_name
    client = as_(who)
    effects.mark()
    response = client.post(
        reverse("arc_signoff_action", args=[a_review.pk, "paper"]),
        {
            "signoff": signoff.pk,
            "signer_name": name,
            "signed_on": timezone.localdate().isoformat(),
        },
    )
    assert response.status_code == 302
    (answer,) = _a_responses(a_review)
    assert answer.position == "acknowledged" and answer.channel == "paper"
    assert answer.get_position_display() == "Acknowledged on paper (signed form)"
    address = world.lots["paper_no_login"].label
    assert answer.signing_as == f"Neighbor at {address} (signed paper form)"
    assert answer.recorded_by_id == world.user(who).pk
    (event,) = effects.audit("arc.signoff_answered")
    assert name not in str(event.metadata)
    # Append-only: a correction is a new answer, never an edit.
    answer.signing_as = "Somebody else"
    with pytest.raises(AppendOnlyError):
        answer.save()
    with pytest.raises(AppendOnlyError), system_access("persona"):
        type(answer).objects.filter(pk=answer.pk).update(signer_name="X")


@pytest.mark.scenario("arc.acknowledgements")
@pytest.mark.parametrize("who", ["auditor", "sole_owner"])
def test_a_the_auditor_and_applicant_cannot_record_a_paper_answer(
    world, as_, effects, a_review, who
):
    _a_post_affected(as_("manager"), a_review, world, ["paper_no_login"])
    signoff = _a_signoffs(a_review)[world.lots["paper_no_login"].pk]
    client = as_(who)
    effects.mark()
    response = client.post(
        reverse("arc_signoff_action", args=[a_review.pk, "paper"]),
        {"signoff": signoff.pk, "signer_name": "Forged"},
    )
    assert response.status_code == 403
    assert _a_responses(a_review) == [] and effects.audit("arc.signoff_answered") == []


@pytest.mark.scenario("arc.acknowledgements", persona="joint_a")
def test_a_removing_an_affected_home_withdraws_its_waiting_acknowledgement(world, as_, effects):
    """BUG-004: while submitted the list may shrink; the neighbor can no
    longer open it, an answered home stays on record."""
    from arc import services as arc

    req = _a_request(world)
    arc.ARC.apply(req, "submit", actor=world.user("sole_owner"))  # setup: submitted
    manager = as_("manager")
    joint = as_("joint_a")
    _a_post_affected(manager, req, world, ["joint", "paper_no_login"])
    effects.mark()
    assert _a_post_affected(manager, req, world, ["paper_no_login"]).status_code == 302
    rows = _a_signoffs(req)
    assert rows[world.lots["joint"].pk].state == "withdrawn"  # kept, marked, never deleted
    assert rows[world.lots["paper_no_login"].pk].state == "pending"
    assert effects.audit("arc.affected_lots_set")[-1].metadata["withdrawn"] == 1
    assert effects.emails == []  # not reminded
    link = reverse("signoff_detail", args=[rows[world.lots["joint"].pk].pk])
    assert joint.get(link).status_code == 404
    assert link.encode() not in joint.get(reverse("signoffs_mine")).content


@pytest.mark.scenario("arc.acknowledgements", persona="president")
def test_a_board_view_as_the_neighbor_is_read_only_and_sends_nothing(
    world, as_, effects, a_review, settings
):
    settings.SEED_DEMO_ALLOWED = True  # View as a person: test systems only
    settings.DEPLOYMENT_STAGE = "poc"
    _a_post_affected(as_("manager"), a_review, world, ["joint"])
    signoff = _a_signoffs(a_review)[world.lots["joint"].pk]
    link = reverse("signoff_detail", args=[signoff.pk])
    client = as_("president")
    client.post(reverse("person_preview_start", args=[world["joint_a"].person.pk]))
    assert link.encode() in client.get(reverse("signoffs_mine")).content
    page = client.get(link)
    assert page.status_code == 200 and b'data-testid="preview-answer"' in page.content
    effects.mark()
    assert client.post(link, {"position": "approved", "signer_name": "X"}).status_code == 403
    assert _a_responses(a_review) == [] and effects.audit("arc.signoff_answered") == []
    client.post(reverse("owner_preview_stop"))


# --- Variants (matrix.VARIANTS["arc.acknowledgements"]) -------------------------------------


@pytest.fixture
def a_manager(as_):
    """The manager's client, signed in before a variant switches the stage
    (the message hold applies on the production stage only)."""
    return as_("manager")


@pytest.mark.scenario("arc.acknowledgements", persona="paper_owner")
@variants.cases("arc.acknowledgements", group=2)
def test_a_variant_a_neighbor_is_asked_by_email_link_whatever_their_notice_choice(
    world, effects, a_review, a_manager, variant
):
    """Delivery choice (D44) governs official notices; an acknowledgement is
    asked through the portal whenever the owner has a login, so the paper
    owner gets the link by email with either choice and no letter is queued."""
    effects.mark()
    _a_post_affected(a_manager, a_review, world, ["paper_owner"])
    (message,) = effects.emailed("paper_owner")
    signoff = _a_signoffs(a_review)[world.lots["paper_owner"].pk]
    assert reverse("signoff_detail", args=[signoff.pk]) in message.body
    assert effects.letters_for("paper_owner") == [] and effects.mailings == []


@pytest.mark.scenario("arc.acknowledgements", persona="paper_no_login")
def test_a_a_neighbor_without_a_login_is_asked_on_the_printed_form(world, as_, effects, a_review):
    from core.tests.pdftext import pdf_text

    manager = as_("manager")
    effects.mark()
    _a_post_affected(manager, a_review, world, ["paper_no_login"])
    assert effects.emails == []
    signoff = _a_signoffs(a_review)[world.lots["paper_no_login"].pk]
    assert signoff.sent_at is not None  # counts as asked
    form = manager.get(reverse("arc_signoff_form", args=[a_review.pk]))
    assert form.status_code == 200 and form["Content-Type"] == "application/pdf"
    text = pdf_text(form.content)
    assert world.lots["paper_no_login"].label in text


@pytest.mark.scenario("arc.acknowledgements", persona="joint_a")
@variants.cases("arc.acknowledgements", group=0)
def test_a_variant_the_answer_by_rule_sets_the_date_and_the_reminder(
    world, as_, effects, a_review, variant
):
    """arc.signoff_respond_days (14 by default, at least 1; walked at 7 and
    21) sets the answer-by date; the daily job (no page: called directly)
    reminds the neighbor once the date is within the reminder window (set
    here to 3 days, last reminder 1 day). A week after asking, the 7-day
    home is reminded and the 21-day home is not."""
    from arc import signoffs
    from arc.models import ArcRequest

    days = int(variant["rule:arc.signoff_respond_days"])
    _a_rule("arc.signoff_first_reminder_days", 3)  # setup: the reminder window
    _a_rule("arc.signoff_last_reminder_days", 1)
    _a_post_affected(as_("manager"), a_review, world, ["joint"])
    signoff = _a_signoffs(a_review)[world.lots["joint"].pk]
    sent_on = timezone.localtime(signoff.sent_at).date()
    assert signoffs.respond_by(signoff) == sent_on + datetime.timedelta(days=days)
    # The deadline job reads requests waiting on their neighbors (setup).
    ArcRequest.objects.unscoped("persona").filter(pk=a_review.pk).update(state="neighbors")
    effects.mark()
    result = signoffs.run_deadlines(today=sent_on + datetime.timedelta(days=7))
    if days == 7:
        assert result["email"] == 1
        assert effects.emailed("joint_a") and effects.emailed("joint_b")
    else:
        assert result["email"] == 0 and effects.emails == []


@pytest.mark.scenario("arc.acknowledgements", persona="sole_owner")
@variants.cases("arc.acknowledgements", group=1)
def test_a_variant_at_the_deadline_the_request_goes_on_or_waits_for_every_answer(
    world, as_, effects, a_review, variant
):
    """arc.signoff_on_no_response: 'proceed' records the silent neighbor as
    no response and sends the request on; 'wait' keeps it waiting. The daily
    job (no page) is called directly the day after the answer-by date."""
    from arc import signoffs
    from arc.models import ArcRequest

    _a_post_affected(as_("manager"), a_review, world, ["joint"])
    signoff = _a_signoffs(a_review)[world.lots["joint"].pk]
    by = signoffs.respond_by(signoff)
    ArcRequest.objects.unscoped("persona").filter(pk=a_review.pk).update(state="neighbors")
    result = signoffs.run_deadlines(today=by + datetime.timedelta(days=1))
    signoff.refresh_from_db()
    a_review.refresh_from_db()
    if variant["rule:arc.signoff_on_no_response"] == "proceed":
        assert result["lapsed"] == 1 and signoff.state == "no_response"
        assert a_review.state != "neighbors"
    else:
        assert result["lapsed"] == 0 and signoff.state == "pending"
        assert a_review.state == "neighbors"


@pytest.mark.scenario("arc.acknowledgements", persona="joint_a")
@variants.cases("arc.acknowledgements", group=3)
def test_a_variant_the_mail_hold_holds_the_neighbors_link_but_the_home_is_still_asked(
    world, effects, a_review, a_manager, variant
):
    """D173: on the production stage with the hold on, nothing reaches owners
    (counted as held); not production, or the hold opened: the link goes."""
    from comms.models import HeldMessage
    from core.scoping import system_access

    with system_access("persona"):
        held_before = HeldMessage.objects.count()
    assert _a_post_affected(a_manager, a_review, world, ["joint"]).status_code == 302
    held = variant["mail_hold"] == "held"
    for owner in ("joint_a", "joint_b"):
        assert bool(effects.emailed(owner)) is (not held), (owner, str(variant))
    with system_access("persona"):
        assert (HeldMessage.objects.count() > held_before) is held
    assert _a_signoffs(a_review)[world.lots["joint"].pk].sent_at is not None


# =============================================================================================
# 2. arc.multiple_choices: several kinds and places in one request (0.71.0)
# =============================================================================================


@pytest.fixture
def a_types(world):
    """The board's project types (setup)."""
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


def _a_filed(title="Patio and hot tub (persona)"):
    from arc.models import ArcRequest
    from core.scoping import system_access

    with system_access("persona"):
        return list(ArcRequest.objects.filter(title=title))


@pytest.mark.scenario("arc.multiple_choices")
@pytest.mark.parametrize("who", P.OWNER_LOGINS)
def test_a_an_owner_files_one_request_with_several_kinds_and_places(
    world, as_, effects, a_types, who
):
    client = as_(who)
    effects.mark()
    assert _a_new_request(client, world[who].lot).status_code == 302
    (req,) = _a_filed()
    assert req.lot_id == world[who].lot.pk and req.state == "draft"
    assert req.applicant_id == world[who].person.pk
    assert req.project_types == ["Patio", "Hot tub"] and req.locations == ["side", "rear"]
    (event,) = effects.audit("arc.created")
    assert event.actor_id == world.user(who).pk
    page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert "Patio, hot tub" in page and "Side and back" in page


@pytest.mark.scenario("arc.multiple_choices", persona="joint_b")
def test_a_editing_the_choices_keeps_the_earlier_wording_on_an_append_only_revision(
    world, as_, a_types
):
    from arc.models import ArcRequestRevision
    from core.append_only import AppendOnlyError
    from core.scoping import system_access

    client = as_("joint_b")
    _a_new_request(client, world["joint_b"].lot)
    (req,) = _a_filed()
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
        rev = ArcRequestRevision.objects.get(request=req)
    assert rev.types_display == "Patio, hot tub" and rev.locations_display == "Side and back"
    with pytest.raises(AppendOnlyError):
        rev.save()


@pytest.mark.scenario("arc.multiple_choices", persona="sole_owner")
@pytest.mark.parametrize(
    "bad",
    [
        {"project_types": []},
        {"locations": []},
        {"locations": ["roof"]},
        {"project_types": ["Fence", "Moat"]},
    ],
    ids=["no_kind", "no_place", "unknown_place", "unknown_kind"],
)
def test_a_the_form_needs_a_known_kind_and_place_and_saves_nothing_otherwise(
    world, as_, a_types, bad
):
    response = _a_new_request(as_("sole_owner"), world["sole_owner"].lot, **bad)
    assert response.status_code == 200  # shown again with the errors
    assert response.context["form"].errors
    assert _a_filed() == []


@pytest.mark.scenario("arc.multiple_choices")
@pytest.mark.parametrize("who", [k for k in SIGNED_IN if k not in P.OWNER_LOGINS])
def test_a_people_without_a_home_of_their_own_cannot_file_a_request(world, as_, a_types, who):
    """Staff, the sysadmin, tenants, contacts and the former owner: 403 (no
    arc.submit), whichever home they name."""
    lot = world.lots["sole_owner"] if who != "view_only" else world.lots["joint"]
    response = _a_new_request(as_(who), lot)
    assert response.status_code == 403, who
    assert _a_filed() == []


@pytest.mark.scenario("arc.multiple_choices", persona="joint_a")
def test_a_an_owner_cannot_file_for_another_owners_home(world, as_, a_types):
    response = _a_new_request(as_("joint_a"), world.lots["sole_owner"])
    assert response.status_code == 200 and response.context["form"].errors
    assert _a_filed() == []


@pytest.mark.scenario("arc.multiple_choices")
@pytest.mark.parametrize("who", [k for k in SIGNED_IN if k != "two_lots"])
def test_a_another_owners_request_and_its_edit_page_follow_the_scope(
    world, as_, effects, a_types, who
):
    """Staff who read every request open it (200) but never edit it (403);
    everyone else gets 404 on both, and nothing changes."""
    req = _a_request(
        world, who="two_lots", project_types=["Patio", "Hot tub"], locations=["side", "rear"]
    )
    reads_all = who in SEES_REQUEST - {"sole_owner"}
    client = as_(who)
    effects.mark()
    detail = client.get(reverse("arc_detail", args=[req.pk]))
    if reads_all:
        assert detail.status_code == 200 and b"Side and back" in detail.content
    else:
        assert detail.status_code == 404, who
    edit_code = 403 if reads_all else 404
    assert client.get(reverse("arc_edit", args=[req.pk])).status_code == edit_code, who
    posted = client.post(reverse("arc_edit", args=[req.pk]), {"title": "Mine now"})
    assert posted.status_code == edit_code, who
    req.refresh_from_db()
    assert req.title == "Rear deck (persona)" and req.locations == ["side", "rear"]
    assert effects.audit("arc.edited") == []
    assert effects.nothing_changed(), effects.changes()
    if reads_all:
        # arc.view_all: the review list and its export show every home's request
        # (after the refusals: the export is itself audited).
        listed = client.get(reverse("arc_list"), {"show": "all"})
        assert b"Rear deck (persona)" in listed.content, who
        export = client.get(reverse("arc_list"), {"show": "all", "export": "csv"})
        assert export["Content-Type"].startswith("text/csv"), who
        assert "Patio, hot tub" in export.content.decode(), who


@pytest.mark.scenario("arc.multiple_choices")
@pytest.mark.parametrize("who", [*NO_LOGIN, "unenrolled"])
def test_a_people_without_a_working_login_cannot_file_a_request(world, as_, a_types, who):
    client = as_("anonymous" if who in NO_LOGIN else who)
    check = _a_is_sign_in if who in NO_LOGIN else _a_is_enroll
    assert check(_a_new_request(client, world.lots["paper_no_login"]))
    assert _a_filed() == []


@pytest.mark.scenario("arc.multiple_choices", persona="sole_owner")
def test_a_variant_a_project_type_the_board_switched_off_is_not_offered_or_accepted(
    world, as_, a_types
):
    """A local variant: the board's list of project types is data (rows on
    the ARC project types page), not a rule or feature switch, so the
    variants mechanism cannot express it."""
    from arc.models import ArcProjectType
    from core.scoping import system_access

    with system_access("persona"):
        ArcProjectType.objects.filter(name="Hot tub").update(active=False)
    client = as_("sole_owner")
    page = client.get(reverse("arc_list"), {"mine": "1"}).content.decode()
    assert 'value="Patio"' in page and 'value="Hot tub"' not in page
    response = _a_new_request(client, world["sole_owner"].lot)
    assert response.status_code == 200 and response.context["form"].errors
    assert _a_filed() == []


# =============================================================================================
# 3. arc.paper_inbox: paper forms through the association inbox (0.71.0 part D)
# =============================================================================================

DOMAIN = "oakcreek.example"
REPLY = f"board@{DOMAIN}"
ARC_ADDR = f"arc@{DOMAIN}"
CHECKERS = [*BOARD, "arc_reviewer"]  # arc.paper_confirm, not recused


@pytest.fixture
def a_paper(world, settings, monkeypatch):
    """The inbox on with an ARC topic address; the sole owner's request with
    two neighbors asked: the joint owners' home (left) and the paper owner
    without a login (right). Setup through the services."""
    from arc import signoffs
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
    signoffs.set_neighbors(
        world["sole_owner"].lot,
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
    return {"req": req, "right": _a_signoffs(req)[world.lots["paper_no_login"].pk]}


def _a_received(a_paper, sender="pat.paper@mail.example"):
    """The signed form arrives by email and the inbox poll (a worker job, no
    page) files it on the request."""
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


def _a_confirm(client, world, a_paper, scan, **extra):
    sid = a_paper["right"].pk
    data = {
        "signoff": [str(sid)],
        f"name_{sid}": world["paper_no_login"].person.display_name,
        f"signed_on_{sid}": timezone.localdate().isoformat(),
        **extra,
    }
    return client.post(
        reverse("arc_paper_check", args=[a_paper["req"].pk, scan.pk, "confirm"]), data
    )


@pytest.mark.scenario("arc.paper_inbox", persona="sole_owner")
def test_a_the_applicant_prints_the_form_with_its_reference_and_the_inbox_address(
    world, as_, a_paper
):
    from arc import paper
    from core.tests.pdftext import pdf_text

    req = a_paper["req"]
    client = as_("sole_owner")
    first = client.get(reverse("arc_signoff_form", args=[req.pk]))
    assert first.status_code == 200 and first["Content-Type"] == "application/pdf"
    text = pdf_text(first.content)
    ref = paper.reference_for_request(req).text
    assert ref.startswith(f"ARC-{req.pk}-") and len(ref.rsplit("-", 1)[1]) == 8
    assert ref in text and ARC_ADDR in text and "/signoffs/" in text
    client.get(reverse("arc_signoff_form", args=[req.pk]))  # a reprint
    assert paper.reference_for_request(req).text == ref


@pytest.mark.scenario("arc.paper_inbox")
@pytest.mark.parametrize("who", CHECKERS)
def test_a_a_reviewer_or_board_member_confirms_the_scan_and_only_then_it_counts(
    world, as_, effects, a_paper, who
):
    from comms import inbox

    scan = _a_received(a_paper)
    req = a_paper["req"]
    assert scan.arc_request_id == req.pk and scan.found_in == "subject"
    assert inbox.current_state(scan.email) == "filed"
    assert _a_responses(req) == []  # nothing counts from an unread scan
    client = as_(who)
    page = client.get(reverse("arc_detail", args=[req.pk])).content
    assert b'data-testid="paper-confirm-form"' in page
    got = client.get(reverse("arc_paper_file", args=[req.pk, scan.pk, scan.attachment_ids[0]]))
    assert got.status_code == 200 and got["Cache-Control"] == "private, no-store"
    effects.mark()
    sid = a_paper["right"].pk
    response = _a_confirm(client, world, a_paper, scan, **{f"objection_{sid}": "1"})
    assert response.status_code == 302
    (answer,) = _a_responses(req)
    assert answer.position == "acknowledged" and answer.channel == "paper"
    assert answer.recorded_by_id == world.user(who).pk
    assert answer.signer_name == world["paper_no_login"].person.display_name
    (event,) = effects.audit("arc.paper_confirmed")
    assert event.actor_id == world.user(who).pk and event.metadata["acknowledged"] == 1
    assert effects.audit("arc.signoff_objection_marked")  # flagged for the committee
    # Checked once: a second confirmation records nothing more.
    second = as_("president" if who != "president" else "secretary")
    _a_confirm(second, world, a_paper, scan)
    assert len(_a_responses(req)) == 1


@pytest.mark.scenario("arc.paper_inbox", persona="sole_owner")
def test_a_the_applicant_sees_the_form_is_being_checked_and_gets_no_check_form(world, as_, a_paper):
    _a_received(a_paper)
    page = as_("sole_owner").get(reverse("arc_detail", args=[a_paper["req"].pk])).content
    assert b"Paper form received, being checked" in page
    assert b'data-testid="paper-confirm-form"' not in page


@pytest.mark.scenario("arc.paper_inbox")
@pytest.mark.parametrize("who", [k for k in SIGNED_IN if k not in CHECKERS])
def test_a_nobody_else_checks_the_scan_or_opens_its_file(world, as_, effects, a_paper, who):
    """The paper scans are scoped to those who may check (arc.paper_confirm):
    for everyone else, the manager, the auditor and the applicant included,
    the check and the file are 404."""
    scan = _a_received(a_paper)
    client = as_(who)
    effects.mark()
    assert _a_confirm(client, world, a_paper, scan).status_code == 404, who
    file_url = reverse("arc_paper_file", args=[a_paper["req"].pk, scan.pk, scan.attachment_ids[0]])
    assert client.get(file_url).status_code == 404, who
    assert _a_responses(a_paper["req"]) == []
    assert effects.audit("arc.paper_confirmed") == []


@pytest.mark.scenario("arc.paper_inbox", persona="director")
def test_a_a_board_member_whose_home_is_a_recorded_neighbor_is_recused_from_the_check(
    world, as_, effects, a_paper
):
    """D65/D87: the director's home is recorded as a neighbor of the home."""
    from arc import signoffs

    signoffs.set_neighbors(  # setup: the board's neighbor list
        world["sole_owner"].lot,
        left=world.lots["joint"],
        right=world.lots["paper_no_login"],
        others=[world.lots["director"]],
        actor=world.user("president"),
    )
    scan = _a_received(a_paper)
    client = as_("director")
    page = client.get(reverse("arc_detail", args=[a_paper["req"].pk])).content
    assert b'data-testid="paper-confirm-form"' not in page
    effects.mark()
    assert _a_confirm(client, world, a_paper, scan).status_code == 403
    assert _a_responses(a_paper["req"]) == []


@pytest.mark.scenario("arc.paper_inbox", persona="arc_reviewer")
def test_a_a_reviewer_never_confirms_a_scan_they_emailed_themselves(world, as_, effects, a_paper):
    scan = _a_received(a_paper, sender=world["arc_reviewer"].email)
    client = as_("arc_reviewer")
    effects.mark()
    assert _a_confirm(client, world, a_paper, scan).status_code == 302
    assert _a_responses(a_paper["req"]) == []
    (refusal,) = effects.audit("arc.paper_check_refused")
    assert refusal.metadata["reason"] == "own_email"
    _a_confirm(as_("president"), world, a_paper, scan)  # another checker
    assert len(_a_responses(a_paper["req"])) == 1


@pytest.mark.scenario("arc.paper_inbox", persona="arc_reviewer")
def test_a_the_checker_sees_the_requester_sent_the_form_in_and_can_still_confirm_it(
    world, as_, effects, a_paper
):
    """D-ARC-SENDER: a note on what to look at, never a block."""
    scan = _a_received(a_paper, sender=world["sole_owner"].email)
    client = as_("arc_reviewer")
    page = client.get(reverse("arc_detail", args=[a_paper["req"].pk])).content.decode()
    assert "Sent in by the requester." in page
    assert _a_confirm(client, world, a_paper, scan).status_code == 302
    assert len(_a_responses(a_paper["req"])) == 1


@pytest.mark.scenario("arc.paper_inbox", persona="sole_owner")
def test_a_the_applicant_is_never_shown_who_sent_the_form_in(world, as_, effects, a_paper):
    _a_received(a_paper, sender="someone.else@mail.example")
    page = as_("sole_owner").get(reverse("arc_detail", args=[a_paper["req"].pk])).content.decode()
    assert "being checked" in page
    assert "Sent in" not in page and "someone.else@mail.example" not in page


@pytest.mark.scenario("arc.paper_inbox")
@pytest.mark.parametrize("who", ["manager", *BOARD])
def test_a_staff_print_a_blank_application_naming_an_owner_of_that_home(
    world, as_, effects, a_paper, who
):
    from arc.models import ArcPaperReference
    from core.scoping import system_access
    from core.tests.pdftext import pdf_text

    lot = world.lots["two_lots_1"]
    client = as_(who)
    effects.mark()
    response = client.post(
        reverse("arc_paper_application"),
        {"lot": lot.label, "person": str(world["two_lots"].person.pk)},
    )
    assert response.status_code == 200 and response["Content-Type"] == "application/pdf"
    with system_access("persona"):
        ref = ArcPaperReference.objects.filter(kind="application").latest("pk")
    assert ref.lot_id == lot.pk and ref.person_id == world["two_lots"].person.pk
    assert ref.text.startswith("ARC-A")
    text = pdf_text(response.content)
    assert ref.text in text and ARC_ADDR in text
    assert world["two_lots"].person.display_name in text
    (event,) = effects.audit("arc.paper_application_printed")
    assert event.actor_id == world.user(who).pk


@pytest.mark.scenario("arc.paper_inbox", persona="manager")
def test_a_a_blank_application_never_names_someone_who_does_not_own_the_home(
    world, as_, effects, a_paper
):
    from arc.models import ArcPaperReference
    from core.scoping import system_access

    client = as_("manager")
    effects.mark()
    response = client.post(
        reverse("arc_paper_application"),
        {"lot": world.lots["two_lots_1"].label, "person": str(world["sole_owner"].person.pk)},
    )
    assert response["Content-Type"].startswith("text/html")
    with system_access("persona"):
        assert not ArcPaperReference.objects.filter(kind="application").exists()
    assert effects.audit("arc.paper_application_printed") == []


@pytest.mark.scenario("arc.paper_inbox", persona="arc_reviewer")
def test_a_an_arc_reviewer_prints_a_truly_blank_application_for_a_home(world, as_, a_paper):
    """An ARC reviewer does not read the owner register (no lot.view_all): the
    page offers no owner picker and no register data (owner 2026-12-08); the
    form is printed for the home (addresses are public, D96) with no owner named,
    even when a person is posted."""
    from arc.models import ArcPaperReference
    from core.scoping import system_access
    from core.tests.pdftext import pdf_text

    client = as_("arc_reviewer")
    page = client.get(reverse("arc_paper_application")).content.decode()
    assert 'name="person"' not in page
    assert 'data-testid="paper-application-blank-owner"' in page
    assert world["two_lots"].person.display_name not in page
    lot = world.lots["two_lots_1"]
    for data in (
        {"lot": lot.label},
        {"lot": lot.label, "person": str(world["two_lots"].person.pk)},
    ):
        response = client.post(reverse("arc_paper_application"), data)
        assert response["Content-Type"] == "application/pdf"
        assert world["two_lots"].person.display_name not in pdf_text(response.content)
    with system_access("persona"):
        refs = list(ArcPaperReference.objects.filter(kind="application").order_by("pk"))
    assert [(r.lot_id, r.person_id) for r in refs] == [(lot.pk, None), (lot.pk, None)]


@pytest.mark.scenario("arc.paper_inbox")
@pytest.mark.parametrize("who", [k for k in SIGNED_IN if k not in INTAKE])
def test_a_owners_and_other_staff_cannot_print_a_blank_application(
    world, as_, effects, a_paper, who
):
    client = as_(who)
    effects.mark()
    assert client.get(reverse("arc_paper_application")).status_code == 403, who
    posted = client.post(reverse("arc_paper_application"), {"lot": world.lots["two_lots_1"].label})
    assert posted.status_code == 403
    assert effects.audit("arc.paper_application_printed") == []
    from arc.models import ArcPaperReference
    from core.scoping import system_access

    with system_access("persona"):
        assert not ArcPaperReference.objects.filter(kind="application").exists()


@pytest.mark.scenario("arc.paper_inbox")
@pytest.mark.parametrize("who", [*NO_LOGIN, "unenrolled"])
def test_a_people_without_a_working_login_reach_no_paper_form_page(world, as_, a_paper, who):
    from arc.models import ArcPaperReference
    from core.scoping import system_access

    scan = _a_received(a_paper)
    client = as_("anonymous" if who in NO_LOGIN else who)
    check = _a_is_sign_in if who in NO_LOGIN else _a_is_enroll
    assert check(client.get(reverse("arc_signoff_form", args=[a_paper["req"].pk])))
    assert check(_a_confirm(client, world, a_paper, scan))
    assert check(client.post(reverse("arc_paper_application"), {"lot": "101"}))
    assert _a_responses(a_paper["req"]) == []
    with system_access("persona"):
        assert not ArcPaperReference.objects.filter(kind="application").exists()


@pytest.mark.scenario("arc.paper_inbox", persona="sole_owner")
@variants.cases("arc.paper_inbox")
def test_a_variant_the_printed_form_gives_the_inbox_address_only_while_the_inbox_is_on(
    world, as_, a_paper, variant
):
    from arc import paper
    from core.tests.pdftext import pdf_text

    form = as_("sole_owner").get(reverse("arc_signoff_form", args=[a_paper["req"].pk]))
    assert form["Content-Type"] == "application/pdf"
    text = pdf_text(form.content)
    assert paper.reference_for_request(a_paper["req"]).text in text  # always
    assert (ARC_ADDR in text) is variant.on("feature:inbox"), str(variant)
    if not variant.on("feature:inbox"):
        assert "@" + DOMAIN not in text


# =============================================================================================
# 4. arc.two_votes: two matching votes, referral, send back, appeals (0.56.0)
# =============================================================================================


@pytest.fixture
def a_second_reviewer(world):
    """The committee chair is appointed to the ARC as well (setup): the
    persona world has one ARC reviewer, and arc.approvals_required (2 by
    default) needs two not recused for the committee to decide alone."""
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


def _a_rule(key, value, cite="Decl. 9 (persona)"):
    """Setup: a governing rule as the board records it in Community settings."""
    from community import services as community
    from core.policy import SYSTEM

    community.set_rule(key=key, value=str(value), citation=cite, actor=SYSTEM)


def _a_near_deadline(req, days_left=2):
    """Setup: the review started ten days ago and is due in ``days_left`` days,
    so a request still short of reviewers is due for the board meeting (owner
    2026-12-08, 0.88.0: the board is asked for another reviewer first)."""
    from arc.models import ArcRequest

    ArcRequest.objects.unscoped("persona").filter(pk=req.pk).update(
        complete_at=timezone.now() - datetime.timedelta(days=10),
        review_due_on=timezone.localdate() + datetime.timedelta(days=days_left),
    )
    req.refresh_from_db()
    return req


def _a_vote(client, req, kind="decision", **data):
    data.setdefault("outcome", "approved")
    data.setdefault("citation", CITE)
    return client.post(reverse("arc_decide", args=[req.pk, kind]), data)


@pytest.mark.scenario("arc.two_votes", persona="arc_reviewer")
def test_a_one_reviewer_vote_waits_and_a_second_matching_vote_decides(
    world, as_, effects, a_review, a_second_reviewer
):
    from arc import notify
    from core.tests.pdftext import pdf_text

    reviewer, chair, owner = as_("arc_reviewer"), as_("committee_chair"), as_("sole_owner")
    effects.mark()
    assert _a_vote(reviewer, a_review).status_code == 302
    assert _a_vote(reviewer, a_review).status_code == 302  # a repeat counts once
    a_review.refresh_from_db()
    assert a_review.state == "in_review" and not a_review.decisions.exists()
    assert _a_vote(chair, a_review, reasons="Fits the street.").status_code == 302
    a_review.refresh_from_db()
    assert a_review.state == "approved"
    (decision,) = a_review.decisions.all()
    assert decision.outcome == "approved" and decision.citation == CITE
    assert sorted(decision.agreed_by) == sorted(
        [world.user("arc_reviewer").pk, world.user("committee_chair").pk]
    )
    assert [e.actor_id for e in effects.audit("arc.decision_vote")] == [
        world.user("arc_reviewer").pk,
        world.user("arc_reviewer").pk,
        world.user("committee_chair").pk,
    ]
    # The letter never names who decided (owner 2026-12-12); the applicant downloads it.
    letter = owner.get(reverse("arc_letter", args=[a_review.pk, decision.pk]))
    assert letter.status_code == 200 and letter["Content-Type"] == "application/pdf"
    assert "Decided by" not in pdf_text(letter.content)
    # The worker's email to the applicant (a job, no page: called directly).
    effects.mark()
    assert notify.send_decision_email(decision.pk) == 1
    (message,) = effects.emails
    assert message.to == [world["sole_owner"].email]
    assert "Rear deck (persona)" in message.subject and "approved" in message.subject.lower()
    assert reverse("arc_detail", args=[a_review.pk]) in message.body


@pytest.mark.scenario("arc.two_votes", persona="sole_owner")
def test_a_the_applicant_reads_the_decision_but_never_the_votes(
    world, as_, a_review, a_second_reviewer
):
    _a_vote(as_("arc_reviewer"), a_review)
    page = as_("sole_owner").get(reverse("arc_detail", args=[a_review.pk])).content.decode()
    assert 'data-testid="arc-decision-panel"' not in page
    reviewer_page = as_("committee_chair").get(reverse("arc_detail", args=[a_review.pk]))
    assert b'data-testid="arc-decision-panel"' in reviewer_page.content


@pytest.mark.scenario("arc.two_votes", persona="committee_chair")
def test_a_votes_with_different_conditions_wait_and_matching_ones_decide(
    world, as_, a_review, a_second_reviewer
):
    reviewer, chair = as_("arc_reviewer"), as_("committee_chair")
    _a_vote(reviewer, a_review, outcome="approved_with_conditions", conditions="Stain it")
    response = _a_vote(chair, a_review, outcome="approved_with_conditions", conditions="Paint")
    assert "different conditions" in _a_messages(response)
    a_review.refresh_from_db()
    assert a_review.state == "in_review"
    _a_vote(chair, a_review, outcome="approved_with_conditions", conditions="  stain   IT ")
    a_review.refresh_from_db()
    assert a_review.state == "approved_with_conditions"
    assert a_review.decisions.get().conditions == "Stain it"


@pytest.mark.scenario("arc.two_votes", persona="arc_reviewer")
def test_a_decision_votes_are_append_only(world, as_, a_review, a_second_reviewer):
    from core.append_only import AppendOnlyError
    from core.scoping import system_access

    _a_vote(as_("arc_reviewer"), a_review)
    (vote,) = _a_votes(a_review)
    vote.outcome = "denied"
    with pytest.raises(AppendOnlyError):
        vote.save()
    with pytest.raises(AppendOnlyError), system_access("persona"):
        type(vote).objects.filter(pk=vote.pk).update(outcome="denied")
    (stored,) = _a_votes(a_review)  # the vote as recorded, unchanged
    assert stored.outcome == "approved" and stored.voter_id == world.user("arc_reviewer").pk


@pytest.mark.scenario("arc.two_votes")
@pytest.mark.parametrize(
    "who", [k for k in SIGNED_IN if k not in ("arc_reviewer", "committee_chair")]
)
def test_a_only_committee_members_vote_on_a_request_in_review(world, as_, effects, a_review, who):
    """The board (not referred), the manager, the auditor and the applicant
    read the request but may not vote (403); everyone else 404. (The
    committee chair votes once appointed to the ARC: walked above.)"""
    client = as_(who)
    effects.mark()
    assert _a_vote(client, a_review).status_code == _a_scope_code(who, 403), who
    assert _a_votes(a_review) == [] and effects.audit("arc.decision_vote") == []
    a_review.refresh_from_db()
    assert a_review.state == "in_review" and not a_review.referred_stage


@pytest.mark.scenario("arc.two_votes", persona="committee_chair")
def test_a_a_committee_chair_not_on_the_arc_gets_no_vote(world, as_, effects, a_review):
    """The landscaping chair is outside the ARC request's scope (404)."""
    effects.mark()
    assert _a_vote(as_("committee_chair"), a_review).status_code == 404
    assert _a_votes(a_review) == []


@pytest.mark.scenario("arc.two_votes", persona="arc_reviewer")
def test_a_a_recused_reviewer_is_refused_audited_and_never_counted(
    world, as_, effects, a_review, a_second_reviewer
):
    """D65: the reviewer's own home is made affected by the manager."""
    from arc import services as arc

    _a_post_affected(as_("manager"), a_review, world, ["arc_reviewer"])
    reviewer = as_("arc_reviewer")
    effects.mark()
    response = _a_vote(reviewer, a_review)
    assert response.status_code == 302 and "recused" in _a_messages(response)
    assert _a_votes(a_review) == [] and effects.audit("arc.decision_vote") == []
    (refusal,) = effects.audit("policy.own_matter_refused")
    assert refusal.actor_id == world.user("arc_reviewer").pk
    assert world.user("arc_reviewer").pk not in arc.eligible_ids(a_review, arc.VoteStage.REVIEW)


@pytest.mark.scenario("arc.two_votes")
@pytest.mark.parametrize("who", BOARD)
def test_a_with_too_few_reviewers_the_board_decides_at_its_meeting(
    world, as_, effects, a_review, who
):
    """The persona ARC has one reviewer (default arc.approvals_required 2).
    Owner 2026-12-09 (0.88.0, the serious bug): the lone reviewer's vote is
    recorded, with no citation and no minutes reference, and the request goes
    on the board agenda once; board members not recused vote there with the
    minutes reference; a refused board vote leaves nothing behind."""
    from arc import services as arc
    from core.scoping import system_access
    from governance.models_agenda import AgendaItem

    reviewer, board = as_("arc_reviewer"), as_(who)
    _a_near_deadline(a_review)  # still short near the deadline (0.88.0)
    effects.mark()
    # The reviewer's panel asks for no minutes reference; the vote counts.
    page = reviewer.get(reverse("arc_detail", args=[a_review.pk])).content.decode()
    assert 'name="at_meeting"' not in page
    response = _a_vote(reviewer, a_review, citation="")
    assert "Your vote is recorded" in _a_messages(response)
    a_review.refresh_from_db()
    assert a_review.referred_stage == arc.VoteStage.REVIEW
    assert len(effects.audit("arc.referred_to_meeting")) == 1
    votes = _a_votes(a_review)
    assert [v.voter_id for v in votes] == [world.user("arc_reviewer").pk]
    assert votes[0].at_board_meeting == ""
    with system_access("persona"):
        items = AgendaItem.objects.filter(title__startswith=f"ARC request #{a_review.pk}")
        assert items.count() == 1
    # arc.view_all: the board member finds the referred request on the review
    # list and in its export.
    assert b"Rear deck (persona)" in board.get(reverse("arc_list"), {"show": "all"}).content
    export = board.get(reverse("arc_list"), {"show": "all", "export": "csv"})
    assert export["Content-Type"].startswith("text/csv")
    assert world.lots["sole_owner"].label in export.content.decode()
    page = board.get(reverse("arc_detail", args=[a_review.pk])).content.decode()
    assert 'name="at_meeting"' in page  # the board member votes at the meeting
    assert 'data-testid="who-votes"' in page
    response = _a_vote(board, a_review)  # the minutes reference is required
    assert "minutes" in _a_messages(response).lower() and len(_a_votes(a_review)) == 1
    _a_vote(board, a_review, at_meeting=MINUTES)
    a_review.refresh_from_db()
    assert a_review.state == "approved"
    decision = a_review.decisions.get()
    assert decision.at_board_meeting == MINUTES
    assert sorted(decision.agreed_by) == sorted([world.user(who).pk, world.user("arc_reviewer").pk])


@pytest.mark.scenario("arc.two_votes")
@pytest.mark.parametrize("who", BOARD)
def test_a_too_few_reviewers_asks_the_board_for_another_reviewer_first(
    world, as_, effects, a_review, who
):
    """Owner 2026-12-08 (0.88.0): with one reviewer and two needed, the
    board is asked to appoint another; the lone reviewer's vote waits and
    nothing goes to the board meeting until the deadline is near. Appointing
    the chair cancels the pending referral."""
    from arc import services as arc
    from community import services as community
    from community.models import AppointedBy, Role
    from core.my_items import items_for
    from core.policy import SYSTEM

    effects.mark()
    response = _a_vote(as_("arc_reviewer"), a_review, citation="")
    assert "Your vote is recorded (1 of 2)" in _a_messages(response)
    a_review.refresh_from_db()
    assert not a_review.referred_stage and effects.audit("arc.referred_to_meeting") == []
    assert len(effects.audit("arc.reviewer_shortfall")) == 1
    assert any(
        i.title == f"ARC request #{a_review.pk} needs another reviewer (1 of 2 eligible)"
        for i in items_for(world.user(who))
    )
    response = _a_vote(as_(who), a_review, at_meeting=MINUTES)
    assert response.status_code == 403 and len(_a_votes(a_review)) == 1
    community.grant_role(  # setup: the board appoints the chair (People)
        person=world["committee_chair"].person,
        role=Role.ARC_REVIEWER,
        start_date=timezone.localdate(),
        appointed_by=AppointedBy.BOARD,
        actor=SYSTEM,
    )
    _a_near_deadline(a_review)
    assert arc.refer_short_requests() == 0
    assert len(effects.audit("arc.referral_cancelled")) == 1
    _a_vote(as_("committee_chair"), a_review)
    a_review.refresh_from_db()
    assert a_review.state == "approved" and not a_review.referred_stage


@pytest.mark.scenario("arc.two_votes")
@pytest.mark.parametrize("who", BOARD)
def test_a_board_member_sees_who_can_vote_and_reminds_the_reviewer_once(
    world, as_, effects, a_review, who
):
    """Owner 2026-12-09 (0.88.0): "Who does the decision so far go to?" The
    panel lists who may vote and whether they have; Remind emails one of
    them, at most once a day, audited; the reviewer has the vote in My items."""
    from arc.models import VoteReminder
    from core.my_items import items_for
    from core.scoping import system_access

    reviewer = world.user("arc_reviewer")
    assert any(
        f"#{a_review.pk} " in i.title and "vote is needed" in (i.detail or "")
        for i in items_for(reviewer)
    )
    board = as_(who)
    page = board.get(reverse("arc_detail", args=[a_review.pk])).content.decode()
    who_votes = page.split('data-testid="who-votes"')[1].split("</ul>")[0]
    assert 'data-testid="voter-waiting"' in who_votes and 'data-testid="voter-remind"' in who_votes
    effects.mark()
    url = reverse("arc_remind", args=[a_review.pk])
    board.post(url, {"voter": reviewer.pk})
    assert [m.to for m in effects.emails] == [[reviewer.email]]
    assert len(effects.audit("arc.vote_reminded")) == 1
    response = board.post(url, {"voter": reviewer.pk})  # the same day
    assert "last day" in _a_messages(response) and len(effects.emails) == 1
    with system_access("persona"):
        assert VoteReminder.objects.filter(request=a_review).count() == 1


@pytest.mark.scenario("arc.two_votes", persona="sole_owner")
def test_a_the_owner_cannot_remind_and_the_auditor_gets_no_button(world, as_, effects, a_review):
    effects.mark()
    owner = as_("sole_owner")
    owner.post(reverse("arc_remind", args=[a_review.pk]), {"voter": world.user("arc_reviewer").pk})
    assert effects.emails == [] and effects.audit("arc.vote_reminded") == []
    page = as_("auditor").get(reverse("arc_detail", args=[a_review.pk])).content.decode()
    assert 'data-testid="voter-remind"' not in page


@pytest.mark.scenario("arc.acknowledgements", persona="sole_owner")
def test_a_the_owner_removes_a_wrong_file_from_the_draft_only(world, as_, effects):
    """Owner 2026-12-09: remove an incorrectly uploaded plan, only in draft;
    the file is kept on record and the removal audited."""
    from arc import services as arc
    from documents.attachments import attach
    from documents.tests.helpers import pdf

    req = _a_request(world)
    wrong = attach(req, pdf("wrong.pdf"), actor=world.user("sole_owner"))
    effects.mark()
    for other in ("manager", "arc_reviewer", BOARD[0]):
        as_(other).post(reverse("arc_file_remove", args=[req.pk, wrong.pk]))
    assert effects.audit("arc.file_removed") == []
    owner = as_("sole_owner")
    owner.post(reverse("arc_file_remove", args=[req.pk, wrong.pk]))
    assert len(effects.audit("arc.file_removed")) == 1
    page = owner.get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert 'data-testid="arc-removed-files"' in page
    second = attach(req, pdf("plans.pdf"), actor=world.user("sole_owner"))
    arc.ARC.apply(req, "submit", actor=world.user("sole_owner"))
    owner.post(reverse("arc_file_remove", args=[req.pk, second.pk]))
    assert len(effects.audit("arc.file_removed")) == 1  # not after the draft


@pytest.mark.scenario("arc.two_votes", persona="sole_owner")
def test_a_send_back_for_changes_emails_the_owner_who_resubmits_the_same_request(
    world, as_, effects, a_review, a_second_reviewer
):
    reviewer, owner = as_("arc_reviewer"), as_("sole_owner")
    _a_vote(reviewer, a_review, outcome="send_back", reasons="")
    assert _a_votes(a_review) == []  # comments are required
    effects.mark()
    # Owner 2026-12-14 (0.108.0): one member's send-back returns it at once.
    _a_vote(reviewer, a_review, outcome="send_back", reasons="Show the gate on the plan.")
    a_review.refresh_from_db()
    assert a_review.state == "changes_requested" and not a_review.decisions.exists()
    (message,) = effects.emails
    assert message.to == [world["sole_owner"].email]
    assert "Changes requested" in message.subject and "Rear deck (persona)" in message.subject
    assert reverse("arc_detail", args=[a_review.pk]) in message.body
    assert "Show the gate" not in message.body  # a link only; comments on the page
    page = owner.get(reverse("arc_detail", args=[a_review.pk])).content.decode()
    assert "Show the gate on the plan." in page
    assert owner.post(reverse("arc_action", args=[a_review.pk, "resubmit"])).status_code == 302
    a_review.refresh_from_db()
    assert a_review.state == "in_review" and a_review.review_round == 2


@pytest.mark.scenario("arc.two_votes")
@pytest.mark.parametrize("who", [k for k in SIGNED_IN if k != "sole_owner"])
def test_a_only_an_owner_of_the_home_resubmits_a_request_sent_back(
    world, as_, a_review, a_second_reviewer, who
):
    """The board and the ARC reviewers get the page back with the refusal
    (302); the manager and the auditor are refused (403); everyone else is
    outside the request (404). Nothing changes."""
    for r in ("arc_reviewer", "committee_chair"):
        _a_vote(as_(r), a_review, outcome="send_back", reasons="Show the gate.")
    a_review.refresh_from_db()
    assert a_review.state == "changes_requested"
    response = as_(who).post(reverse("arc_action", args=[a_review.pk, "resubmit"]))
    if who in (*BOARD, "arc_reviewer", "committee_chair"):  # the chair: an ARC reviewer here
        expected = 302
    elif who in ("manager", "auditor"):
        expected = 403
    else:
        expected = 404
    assert response.status_code == expected, who
    a_review.refresh_from_db()
    assert a_review.state == "changes_requested" and a_review.review_round == 1


@pytest.mark.scenario("arc.two_votes")
@pytest.mark.parametrize("who", BOARD)
def test_a_an_appeal_is_decided_by_two_board_members_who_took_no_part(
    world, as_, effects, a_review, a_second_reviewer, who
):
    for r in ("arc_reviewer", "committee_chair"):
        _a_vote(as_(r), a_review, outcome="denied", reasons="Too tall")
    a_review.refresh_from_db()
    assert a_review.state == "denied"
    as_("sole_owner").post(reverse("arc_action", args=[a_review.pk, "appeal"]), {"note": "Lower"})
    a_review.refresh_from_db()
    assert a_review.state == "appeal"
    # A reviewer who decided the original is not on the board: 403.
    assert _a_vote(as_("arc_reviewer"), a_review, "appeal", reasons="ok").status_code == 403
    other = next(b for b in BOARD if b != who)
    first, second = as_(who), as_(other)
    _a_vote(first, a_review, "appeal", reasons="Lower now")
    a_review.refresh_from_db()
    assert a_review.state == "appeal"
    effects.mark()
    _a_vote(second, a_review, "appeal", reasons="Lower now")
    a_review.refresh_from_db()
    assert a_review.state == "appeal_decided"
    decision = a_review.decisions.get(is_appeal=True)
    assert decision.outcome == "approved"
    assert sorted(decision.agreed_by) == sorted([world.user(who).pk, world.user(other).pk])
    assert effects.audit("arc.decision_vote")[-1].metadata["stage"] == "appeal"


@pytest.mark.scenario("arc.two_votes", persona="sole_owner")
@pytest.mark.parametrize("outcome", ["approved", "approved_with_conditions"])
def test_a_the_owner_acknowledges_first_and_appeals_only_conditions(
    world, as_, a_review, a_second_reviewer, outcome
):
    """D-ARC-APPEAL (owner 2026-12-12): the acknowledgment is at the top of
    the owner's page; Appeal to the board only for an approval with
    conditions (or a denial), never a plain approval."""
    extra = {"conditions": "Black only"} if outcome == "approved_with_conditions" else {}
    for r in ("arc_reviewer", "committee_chair"):
        _a_vote(as_(r), a_review, outcome=outcome, **extra)
    a_review.refresh_from_db()
    assert a_review.state == outcome
    owner = as_("sole_owner")
    page = owner.get(reverse("arc_detail", args=[a_review.pk])).content.decode()
    main = page.index('data-testid="item-main"')
    assert main < page.index('data-testid="approval-ack-form"') < page.index("<h2>Decisions</h2>")
    if outcome == "approved":
        assert "Appeal to the board" not in page and "Appeal by" not in page
        owner.post(reverse("arc_action", args=[a_review.pk, "appeal"]), {"note": "No"})
        a_review.refresh_from_db()
        assert a_review.state == "approved"
    else:
        assert page.index('data-testid="approval-ack-form"') < page.index(
            'data-testid="wf-step-appeal"'
        )
    # Another owner never reaches it.
    assert as_("credit_owner").get(reverse("arc_detail", args=[a_review.pk])).status_code == 404


@pytest.mark.scenario("arc.two_votes", persona="director")
def test_a_the_applicant_on_the_board_never_decides_their_own_appeal(
    world, as_, effects, a_second_reviewer
):
    """D65: the director's own request (their own home), denied and appealed."""
    req = _a_in_review(world, who="director")
    for r in ("arc_reviewer", "committee_chair"):
        _a_vote(as_(r), req, outcome="denied", reasons="Too tall")
    director = as_("director")
    director.post(reverse("arc_action", args=[req.pk, "appeal"]), {"note": "Please"})
    req.refresh_from_db()
    assert req.state == "appeal"
    effects.mark()
    response = _a_vote(director, req, "appeal", reasons="Mine")
    assert response.status_code == 302 and "recused" in _a_messages(response)
    assert [v for v in _a_votes(req) if v.stage == "appeal"] == []
    assert effects.audit("policy.own_matter_refused")[-1].actor_id == world.user("director").pk


@pytest.mark.scenario("arc.two_votes", persona="joint_a")
@pytest.mark.parametrize("final", ["denied", "approved_with_conditions"])
def test_a_a_denial_is_appealed_once_and_the_boards_decision_is_final(
    world, as_, effects, a_second_reviewer, final
):
    """D-APPEAL-CLEAR (owner 2026-12-24), the whole way: denied by two
    reviewers, both owners of the home told not to start and how to appeal, one
    reminder, the appeal with its reason, the board emailed and asked, its
    decision, and no second appeal. The worker's jobs are called directly."""
    from arc import appeals, notify
    from arc import services as arc
    from core.my_items import items_for
    from core.tests.pdftext import pdf_text

    def letter(client, decision):
        response = client.get(reverse("arc_letter", args=[req.pk, decision.pk]))
        assert response.status_code == 200
        body = b"".join(response.streaming_content) if response.streaming else response.content
        return " ".join(pdf_text(body).split())

    def asked(who):
        return any(i.detail.startswith("An owner appealed") for i in items_for(world.user(who)))

    _a_rule("arc.appeal_days", 30)
    req = _a_in_review(world, who="joint_a")
    for r in ("arc_reviewer", "committee_chair"):
        _a_vote(as_(r), req, outcome="denied", reasons="Too tall")
    req.refresh_from_db()
    denial = req.decisions.get()
    due = arc.long_date(timezone.localdate() + datetime.timedelta(days=30))
    owner, other = as_("joint_a"), as_("joint_b")

    # The letter and the email.
    text = letter(owner, denial)
    assert arc.NO_WORK in text and f"If you disagree: appeal by {due}" in text
    effects.mark()
    notify.send_decision_email(denial.pk)
    for who in ("joint_a", "joint_b"):
        (message,) = effects.emailed(who)
        assert arc.NO_WORK in message.body and f"Appeal by: {due}" in message.body
    assert len(effects.emails) == 2

    # One reminder, a week before.
    effects.mark()
    assert appeals.run_reminders(req.appeal_due_on - datetime.timedelta(days=7)) == 2
    assert appeals.run_reminders(req.appeal_due_on - datetime.timedelta(days=6)) == 0

    # The other owner of the home appeals, from the section on the page.
    page = other.get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert "Why are you appealing?" in page and arc.NO_WORK in page
    act = reverse("arc_action", args=[req.pk, "appeal"])
    assert as_("credit_owner").post(act, {"note": "Mine"}).status_code == 404
    other.post(act, {"note": "We will lower it to four feet"})
    req.refresh_from_db()
    assert req.state == "appeal"
    effects.mark()
    appeals.send_board_email(req.pk)
    for who in BOARD:
        assert len(effects.emailed(who)) == 1 and asked(who)
    assert not asked("arc_reviewer") and not asked("joint_a")
    page = as_("president").get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert "We will lower it to four feet" in page.split('data-testid="appeal-reason"')[1][:200]

    # Two board members decide; that is final.
    for who in ("president", "secretary"):
        _a_vote(as_(who), req, "appeal", outcome=final, reasons="Our view", conditions="4 ft")
    req.refresh_from_db()
    decision = req.decisions.get(is_appeal=True)
    assert (req.state, decision.outcome) == ("appeal_decided", final)
    assert not any(asked(who) for who in BOARD)
    text = letter(owner, decision)
    assert arc.APPEAL_FINAL in text and "If you disagree" not in text
    assert (arc.NO_WORK in text) is (final == "denied")
    effects.mark()
    notify.send_decision_email(decision.pk)
    assert len(effects.emailed("joint_a")) == 1 and len(effects.emailed("joint_b")) == 1
    for client in (owner, other):
        page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
        assert 'data-testid="wf-step-appeal"' not in page
        client.post(act, {"note": "Again"})
        req.refresh_from_db()
        assert req.state == "appeal_decided" and req.decisions.count() == 2


@pytest.mark.scenario("arc.two_votes")
@pytest.mark.parametrize("who", [*NO_LOGIN, "unenrolled"])
def test_a_people_without_a_working_login_cast_no_vote(world, as_, a_review, who):
    client = as_("anonymous" if who in NO_LOGIN else who)
    check = _a_is_sign_in if who in NO_LOGIN else _a_is_enroll
    assert check(_a_vote(client, a_review))
    assert check(client.post(reverse("arc_action", args=[a_review.pk, "resubmit"])))
    assert _a_votes(a_review) == []


# --- Variants (matrix.VARIANTS["arc.two_votes"]) ---------------------------------------------


@pytest.mark.scenario("arc.two_votes", persona="arc_reviewer")
@variants.cases("arc.two_votes", group=0)
def test_a_variant_the_approvals_required_decide_when_the_committee_decides_alone(
    world, as_, effects, a_review, a_second_reviewer, variant
):
    """arc.approvals_required with two ARC reviewers: 2 (the default), the
    second matching vote decides; 3, more than the committee has, so the
    request goes to the board meeting after the first vote."""
    from arc import services as arc

    need = int(variant["rule:arc.approvals_required"])
    reviewer, chair = as_("arc_reviewer"), as_("committee_chair")
    _a_near_deadline(a_review)
    _a_vote(reviewer, a_review)
    a_review.refresh_from_db()
    if need == 3:
        assert a_review.referred_stage == arc.VoteStage.REVIEW and a_review.state == "in_review"
        assert len(effects.audit("arc.referred_to_meeting")) == 1
        # 0.88.0: the reviewer's vote is kept, not refused.
        assert [v.voter_id for v in _a_votes(a_review)] == [world.user("arc_reviewer").pk]
        return
    assert a_review.state == "in_review" and not a_review.decisions.exists()
    _a_vote(chair, a_review)
    a_review.refresh_from_db()
    assert a_review.state == "approved" and len(a_review.decisions.get().agreed_by) == 2


@pytest.mark.scenario("arc.two_votes", persona="president")
def test_a_lowering_the_approvals_required_to_one_waits_for_the_board(
    world, as_, effects, a_review
):
    """Lowering arc.approvals_required loosens a control (core.rule_guard):
    one board member's change is a waiting proposal and the rule stays at 2,
    so the lone reviewer's vote still sends the request to the board."""
    from arc import services as arc
    from community import services as community
    from community.rules import rule

    effects.mark()
    waiting = community.set_rule(  # the Community settings page wraps this service
        key="arc.approvals_required", value="1", citation=CITE, actor=world.user("president")
    )
    assert waiting is not None and not hasattr(waiting, "key")  # a proposal, not the rule
    assert effects.audit("rules.loosening_proposed")
    assert effects.audit("community.rule_changed") == []
    assert int(rule("arc.approvals_required") or 2) == 2
    _a_near_deadline(a_review)
    _a_vote(as_("arc_reviewer"), a_review)
    a_review.refresh_from_db()
    assert a_review.referred_stage == arc.VoteStage.REVIEW and a_review.state == "in_review"


@pytest.mark.scenario("arc.two_votes", persona="arc_reviewer")
def test_a_once_one_approval_is_agreed_the_lone_reviewer_decides(world, as_, a_review):
    """A local variant: arc.approvals_required = 1 is reachable only after the
    board agreed the loosening (walked above and under the rule guard), so
    the agreed state is set directly here."""
    _a_rule("arc.approvals_required", 1)  # setup: as SYSTEM, the state after agreement
    _a_vote(as_("arc_reviewer"), a_review)
    a_review.refresh_from_db()
    assert a_review.state == "approved" and not a_review.referred_stage
    assert a_review.decisions.get().agreed_by == [world.user("arc_reviewer").pk]


@pytest.mark.scenario("arc.two_votes", persona="treasurer")
@variants.cases("arc.two_votes", group=1)
def test_a_variant_the_appeal_needs_as_many_board_members_as_the_rule_says(
    world, as_, a_review, a_second_reviewer, variant
):
    need = int(variant["rule:arc.appeal_approvals_required"])
    for r in ("arc_reviewer", "committee_chair"):
        _a_vote(as_(r), a_review, outcome="denied", reasons="Too tall")
    as_("sole_owner").post(reverse("arc_action", args=[a_review.pk, "appeal"]), {"note": "x"})
    for b in ("president", "treasurer"):
        _a_vote(as_(b), a_review, "appeal", reasons="Lower now")
    a_review.refresh_from_db()
    if need == 2:
        assert a_review.state == "appeal_decided"
        assert len(a_review.decisions.get(is_appeal=True).agreed_by) == 2
        return
    assert a_review.state == "appeal" and not a_review.decisions.filter(is_appeal=True).exists()
    _a_vote(as_("secretary"), a_review, "appeal", reasons="Lower now")
    a_review.refresh_from_db()
    assert a_review.state == "appeal_decided"
    assert len(a_review.decisions.get(is_appeal=True).agreed_by) == 3


@pytest.mark.scenario("arc.two_votes", persona="sole_owner")
@variants.cases("arc.two_votes", group=2)
def test_a_variant_the_review_clock_restarts_or_continues_on_resubmission(
    world, as_, a_second_reviewer, variant
):
    from arc.models import ArcRequest

    _a_rule("arc.review_days", 45)  # setup: a 45-day clock
    req = _a_in_review(world)
    for r in ("arc_reviewer", "committee_chair"):
        _a_vote(as_(r), req, outcome="send_back", reasons="Show the gate.")
    req.refresh_from_db()
    assert req.state == "changes_requested" and req.paused_days_left == 45
    # Setup: ten days of the clock were used before it was sent back.
    ArcRequest.objects.unscoped("persona").filter(pk=req.pk).update(paused_days_left=35)
    as_("sole_owner").post(reverse("arc_action", args=[req.pk, "resubmit"]))
    req.refresh_from_db()
    days = 45 if variant["rule:arc.clock_on_resubmission"] == "restart" else 35
    assert req.state == "in_review"
    assert req.review_due_on == timezone.localdate() + datetime.timedelta(days=days)


@pytest.mark.scenario("arc.two_votes", persona="sole_owner")
@variants.cases("arc.two_votes", group=3)
def test_a_variant_a_request_not_resubmitted_in_time_closes_as_withdrawn(
    world, as_, a_review, a_second_reviewer, variant
):
    """arc.resubmit_days (90 by default): the daily job (no page: called
    directly) closes a request sent back and not resubmitted; at 0 it waits."""
    from arc import services as arc

    days = int(variant["rule:arc.resubmit_days"])
    for r in ("arc_reviewer", "committee_chair"):
        _a_vote(as_(r), a_review, outcome="send_back", reasons="Show the gate.")
    closed = arc.lapse_unresubmitted(today=timezone.localdate() + datetime.timedelta(days=91))
    a_review.refresh_from_db()
    if days:
        assert closed == 1 and a_review.state == "withdrawn"
    else:
        assert closed == 0 and a_review.state == "changes_requested"


# ==============================================================================================
# Part B: board agenda, guided meeting, meeting workspace, the Voting page, board actions
# ==============================================================================================


B_PRIVATE = "Zebra collections matter (persona)"
B_PUBLIC = "Repave the pool deck (persona)"
B_POLICY = "Adopt a parking policy (persona)"

# Logins with a home of their own and no board or staff rights: the same answer on
# every board page. Household contacts are listed apart (some owner pages differ).
B_HOUSEHOLD = ["tenant", "authorized", "view_only"]
B_HOMEOWNERS = [
    k for k in P.LOGINS if k not in (*P.BOARD, *P.STAFF, *B_HOUSEHOLD, "former_owner", "unenrolled")
]
B_NOT_SIGNED_IN = ["unenrolled", "anonymous"]


def _b_signed_out(response) -> bool:
    """A login without a second factor, or nobody, is sent to the sign-in pages."""
    return response.status_code == 302 and response["Location"].startswith(
        ("/accounts/", "/account/")
    )


# Audit rows every request makes on its own: a sign-in (the scenario signs each persona in
# through the real pages) and the sysadmin's audited page views. Not the step under test.
_B_BACKGROUND_AUDIT = ("auth.", "phone_signin.", "sysadmin.request")


def _b_audited(effects) -> list[str]:
    """The audit actions a step recorded, without sign-ins and sysadmin page views."""
    return [e.action for e in effects.audit() if not e.action.startswith(_B_BACKGROUND_AUDIT)]


def _b_count(model, **filters) -> int:
    from core.scoping import system_access

    with system_access("persona: count"):
        return model.objects.filter(**filters).count()


def _b_rule(key, value, citation="Bylaws (persona)"):
    """A governing rule as the board's settings page records it (variant state)."""
    from community import services as community
    from core.policy import SYSTEM

    community.set_rule(key=key, value=value, citation=citation, actor=SYSTEM)


# --- Scene setters (services: the board's own setup, not the step under test) ---------------


def _b_meeting(world, *, kind="board", days=5, title="Board meeting (persona)", started=False):
    """A scheduled meeting (scene). ``started``: its start time has passed."""
    from core.scoping import system_access
    from governance import services as governance
    from governance.models import Meeting

    m = governance.create_meeting(
        title=title,
        kind=kind,
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=days),
        actor=world.user("president"),
    )
    if started:
        with system_access("persona: the meeting has started"):
            Meeting.objects.filter(pk=m.pk).update(
                starts_at=timezone.now() - datetime.timedelta(minutes=5)
            )
        m.refresh_from_db()
    return m


def _b_item(world, *, title=B_POLICY, meeting=None, private=False, lot=None, who="president"):
    """An agenda item (scene; the add-item page is walked by the manager's test)."""
    from core.scoping import system_access
    from governance import agenda
    from governance.models import AgendaItem

    item = agenda.add_item(
        title=title,
        kind="policy" if meeting is None else "other",
        meeting=meeting,
        needs_decision=True,
        motion_text=f"Moved: {title}.",
        private=private,
        private_topic="collections" if private else "",
        actor=world.user(who),
    )
    if lot is not None:
        with system_access("persona: the item is about a home"):
            AgendaItem.objects.filter(pk=item.pk).update(subject_lot=lot)
        item.refresh_from_db()
    return item


def _b_send_for_consent(as_, who, item):
    return as_(who).post(
        reverse("agenda_item", args=[item.pk]), {"action": "send", "path": "consent"}
    )


def _b_sign(as_, who, item, choice="approve"):
    return as_(who).post(reverse("agenda_sign", args=[item.pk]), {"choice": choice})


@pytest.fixture
def b_consent(world, as_):
    """A policy the president sent for written consent through the item page."""
    item = _b_item(world)
    assert _b_send_for_consent(as_, "president", item).status_code == 302
    item.refresh_from_db()
    return item


# --- board.agenda: Send for board approval (D124) ---------------------------------------------


@pytest.mark.scenario("board.agenda")
@pytest.mark.parametrize("who", P.BOARD)
def test_b_board_member_sends_an_item_for_written_consent_and_every_board_member_is_asked(
    world, as_, effects, who
):
    from governance import agenda
    from governance.models import BoardDecision

    item = _b_item(world)
    response = _b_send_for_consent(as_, who, item)
    assert response.status_code == 302
    assert response["Location"] == reverse("agenda_item", args=[item.pk])
    decision = agenda._open_consent(item)
    assert decision is not None and decision.path == "consent"
    assert _b_count(BoardDecision, item=item) == 1
    [sent] = effects.audit("agenda.sent")
    assert sent.actor_id == world.user(who).pk
    # Every serving board member is asked by email, naming the item; nobody else.
    for member in P.BOARD:
        [mail] = effects.emailed(member)
        assert B_POLICY in mail.subject and "Board agenda" in mail.subject
    asked = {a for m in effects.emails for a in m.to}
    assert asked == {world[k].email for k in P.BOARD}


@pytest.mark.scenario("board.agenda")
@pytest.mark.parametrize("who", P.BOARD)
def test_b_board_member_signs_a_written_consent_on_the_sign_page(
    world, as_, effects, b_consent, who
):
    from core.scoping import system_access
    from governance.models import BoardVote

    effects.mark()
    response = _b_sign(as_, who, b_consent)
    assert response.status_code == 302
    with system_access("persona: votes"):
        vote = BoardVote.objects.unscoped("test").get(person=world[who].person)
    assert (vote.choice, vote.how) == ("approve", "signed")
    [signed] = effects.audit("agenda.vote_signed")
    assert signed.actor_id == world.user(who).pk
    # Signing again is refused; the vote stays one.
    _b_sign(as_, who, b_consent, "object")
    assert _b_count(BoardVote, person=world[who].person) == 1


@pytest.mark.scenario("board.agenda", persona="president")
def test_b_president_sees_the_consent_adopted_with_a_resolution_once_all_four_sign(
    world, as_, effects, b_consent
):
    from core.scoping import system_access
    from governance.models import BoardDecisionResult

    effects.mark()
    for member in P.BOARD:
        _b_sign(as_, member, b_consent)
    b_consent.refresh_from_db()
    assert b_consent.state == "recorded"
    with system_access("persona: result"):
        result = BoardDecisionResult.objects.get(decision__item=b_consent)
    assert (result.outcome, result.approvals, result.objections) == ("adopted", 4, 0)
    assert result.resolution is not None
    assert result.resolution.number.startswith(f"{timezone.localdate().year}-")
    assert len(effects.audit("agenda.decided")) == 1
    # The board is told the outcome, naming the item.
    for member in P.BOARD:
        assert any(B_POLICY in m.subject for m in effects.emailed(member)), member


@pytest.mark.scenario("board.agenda")
@pytest.mark.parametrize(
    "who", [*P.BOARD, "manager", *B_HOMEOWNERS, *B_HOUSEHOLD, "former_owner", "auditor", "sysadmin"]
)
def test_b_only_the_board_and_manager_download_a_vote_record(world, as_, effects, b_consent, who):
    """D-VOTE-RECORD: made on the first download and kept, audited by ids."""
    from governance.models import BoardDecisionRecord

    for member in P.BOARD:
        _b_sign(as_, member, b_consent)
    effects.mark()
    url = reverse("agenda_vote_record", args=[b_consent.pk])
    response = as_(who).post(url)
    if who in (*P.BOARD, "manager"):
        assert response.status_code == 200
        first = b"".join(response.streaming_content)
        assert first.startswith(b"%PDF-")
        assert b"".join(as_(who).post(url).streaming_content) == first
        assert _b_count(BoardDecisionRecord) == 1
        [made] = effects.audit("agenda.vote_record_made")
        assert set(made.metadata) == {"decision_id", "record_id"}
        assert len(effects.audit("agenda.vote_record_opened")) == 2
    else:
        assert response.status_code == 404
        assert _b_count(BoardDecisionRecord) == 0
        assert _b_audited(effects) == []
    assert effects.emails == []


@pytest.mark.scenario("board.agenda")
@pytest.mark.parametrize(
    "who",
    [
        *P.BOARD,
        "manager",
        "auditor",
        "sysadmin",
        "arc_reviewer",
        "sole_owner",
        "tenant",
        "authorized",
        "former_owner",
    ],
)
def test_b_only_the_secretary_signs_certified_minutes(world, as_, effects, who):
    """D-MINUTES-COPY: the Secretary certifies approved minutes; the board and
    the manager download them; everyone else gets 404; nobody is emailed."""
    from core import pdf
    from governance import certified_minutes as copies
    from governance import services
    from governance.models import CertifiedMinutes, Meeting

    m = _b_meeting(world, started=True)
    Meeting.objects.filter(pk=m.pk).update(status="held")
    m.refresh_from_db()
    data = pdf.render([("normal", "Typed minutes (persona)")])
    president = world.user("president")
    services.upload_minutes(
        m,
        file=SimpleUploadedFile("minutes.pdf", data, content_type="application/pdf"),
        actor=president,
    )
    m.refresh_from_db()
    services.approve_minutes(m, actor=president)
    effects.mark()
    page = reverse("certified_minutes", args=[m.pk])
    answers = {f"there_{r.person_id}": "present" for r in copies.rows_for(m)}
    answers["approval"] = copies.approval_of(m).pk
    answers["listed"] = copies.shown(copies.rows_for(m))
    signed = as_(who).post(page, answers)
    assert signed.status_code == (302 if who == "secretary" else 404)
    assert _b_count(CertifiedMinutes) == (1 if who == "secretary" else 0)
    if who != "secretary":
        assert _b_audited(effects) == []
        as_("secretary").post(page, answers)
    allowed = who in (*P.BOARD, "manager")
    assert as_(who).get(page).status_code == (200 if allowed else 404)
    response = as_(who).get(reverse("certified_minutes_file", args=[m.pk]))
    assert response.status_code == (200 if allowed else 404)
    if allowed:
        assert b"".join(response.streaming_content).startswith(b"%PDF-")
    [made] = effects.audit("meeting.minutes_certified")
    assert set(made.metadata) == {"meeting_id", "copy_id"}
    assert effects.emails == []


@pytest.mark.scenario("board.agenda")
@pytest.mark.parametrize(
    "who", [*P.BOARD, "manager", *B_HOMEOWNERS, *B_HOUSEHOLD, "former_owner", "auditor", "sysadmin"]
)
def test_b_only_the_board_and_manager_draft_a_motion_with_the_ai(world, as_, effects, who):
    """D-MOTION-DRAFT: a draft for the box, from the item's words; nothing is saved."""

    item = _b_item(world)
    effects.mark()
    clauses = {"background": [], "decisions": ["the Board of Directors adopts the policy"]}
    with (
        mock.patch("core.ai_usage.usable", return_value=True),
        mock.patch("core.ai.draft_resolution", return_value=clauses) as ai,
    ):
        response = as_(who).post(
            reverse("agenda_draft_motion"), {"style": "motion", "item": item.pk}
        )
    if who in (*P.BOARD, "manager"):
        assert response.status_code == 200
        assert response.json()["motion"] == "The Board of Directors adopts the policy."
        assert len(effects.audit("agenda.motion_drafted")) == 1
    else:
        assert response.status_code == 403
        ai.assert_not_called()
        assert effects.audit("agenda.motion_drafted") == []
    item.refresh_from_db()
    assert item.motion_text == f"Moved: {B_POLICY}." and item.state == "proposed"
    assert effects.emails == []


@pytest.mark.scenario("board.agenda", persona="director")
def test_b_director_objects_and_a_unanimous_consent_lapses_to_the_next_meeting(
    world, as_, b_consent
):
    from governance.models import BoardDecisionResult

    meeting = _b_meeting(world)
    _b_sign(as_, "president", b_consent)
    _b_sign(as_, "director", b_consent, "object")
    b_consent.refresh_from_db()
    assert b_consent.state == "sent" and b_consent.meeting_id == meeting.pk
    assert "Lapsed" in b_consent.outcome_note
    assert _b_count(BoardDecisionResult, decision__item=b_consent, outcome="lapsed") == 1
    assert b_consent.resolution_id is None


@pytest.mark.scenario("board.agenda", persona="manager")
def test_b_manager_adds_an_item_on_the_board_agenda_page(world, as_, effects):
    from core.scoping import system_access
    from governance.models import AgendaItem

    response = as_("manager").post(
        reverse("board_agenda"),
        {"title": "Gutter contract (persona)", "kind": "other", "needs_decision": "on"},
    )
    assert response.status_code == 302
    with system_access("persona: item"):
        item = AgendaItem.objects.get(title="Gutter contract (persona)")
    assert response["Location"] == reverse("agenda_item", args=[item.pk])
    assert item.state == "proposed" and item.needs_decision
    [added] = effects.audit("agenda.item_added")
    assert added.actor_id == world.user("manager").pk


@pytest.mark.scenario("board.agenda", persona="manager")
def test_b_manager_gets_403_sending_an_item_for_board_approval(world, as_, effects):
    from governance.models import BoardDecision

    item = _b_item(world, who="manager")
    effects.mark()
    assert _b_send_for_consent(as_, "manager", item).status_code == 403
    item.refresh_from_db()
    assert item.state == "proposed" and _b_count(BoardDecision, item=item) == 0
    assert _b_audited(effects) == [] and effects.emails == []


@pytest.mark.scenario("board.agenda", persona="manager")
def test_b_manager_gets_403_signing_a_written_consent(world, as_, effects, b_consent):
    from governance.models import BoardVote

    effects.mark()
    assert _b_sign(as_, "manager", b_consent).status_code == 403
    assert _b_count(BoardVote, decision__item=b_consent) == 0
    assert _b_audited(effects) == []


@pytest.mark.scenario("board.agenda")
@pytest.mark.parametrize(
    "who", [*B_HOMEOWNERS, *B_HOUSEHOLD, "former_owner", "auditor", "sysadmin"]
)
def test_b_everyone_but_the_board_and_manager_gets_404_on_the_board_agenda(
    world, as_, effects, b_consent, who
):
    from governance.models import BoardDecision, BoardVote

    other = _b_item(world, title="Second policy (persona)")
    effects.mark()
    c = as_(who)
    assert c.get(reverse("board_agenda")).status_code == 404
    assert c.get(reverse("agenda_item", args=[b_consent.pk])).status_code == 404
    assert _b_sign(as_, who, b_consent).status_code == 404
    assert _b_send_for_consent(as_, who, other).status_code == 404
    assert _b_count(BoardVote, decision__item=b_consent) == 0
    assert _b_count(BoardDecision, item=other) == 0
    assert _b_audited(effects) == [] and effects.emails == []


@pytest.mark.scenario("board.agenda")
@pytest.mark.parametrize("who", B_NOT_SIGNED_IN)
def test_b_nobody_signed_in_reaches_the_board_agenda(world, as_, b_consent, who):
    from governance.models import BoardVote

    assert _b_signed_out(as_(who).get(reverse("board_agenda")))
    assert _b_signed_out(_b_sign(as_, who, b_consent))
    assert _b_count(BoardVote, decision__item=b_consent) == 0


@pytest.mark.scenario("board.agenda", persona="treasurer")
def test_b_treasurer_cannot_send_an_item_about_their_own_home_and_the_refusal_is_audited(
    world, as_, effects
):
    from governance.models import BoardDecision

    item = _b_item(world, lot=world["treasurer"].lot)
    effects.mark()
    response = _b_send_for_consent(as_, "treasurer", item)
    assert response.status_code == 400  # the item again, with the reason and what was typed
    assert _b_count(BoardDecision, item=item) == 0 and effects.emails == []
    [refused] = effects.audit("policy.own_matter_refused")
    assert refused.actor_id == world.user("treasurer").pk
    assert (refused.metadata["area"], refused.metadata["action"]) == ("agenda", "send")
    assert effects.audit("agenda.sent") == []


@pytest.mark.scenario("board.agenda", persona="treasurer")
def test_b_treasurer_cannot_sign_on_their_own_home_and_the_others_decide_without_them(
    world, as_, effects
):
    from core.scoping import system_access
    from governance import agenda
    from governance.models import BoardDecisionResult, BoardVote

    item = _b_item(world, lot=world["treasurer"].lot)
    _b_send_for_consent(as_, "president", item)
    decision = agenda._open_consent(item)
    me = world["treasurer"].person
    assert me.pk in decision.excluded and me.pk not in decision.eligible
    effects.mark()
    _b_sign(as_, "treasurer", item)
    assert _b_count(BoardVote, person=me) == 0
    # Excluded when the consent was sent (recorded on the decision); the refused signature
    # records no vote and is audited as an own-matter refusal (owner 2026-12-08, D65).
    assert effects.audit("agenda.vote_signed") == []
    [refusal] = effects.audit("policy.own_matter_refused")
    assert refusal.actor_id == world.user("treasurer").pk and refusal.outcome == "denied"
    assert (refusal.metadata["area"], refusal.metadata["action"]) == ("agenda", "sign")
    for k in ("president", "secretary", "director"):
        _b_sign(as_, k, item)
    with system_access("persona: result"):
        result = BoardDecisionResult.objects.get(decision=decision)
    assert (result.outcome, result.approvals, result.excluded) == ("adopted", 3, 1)


@pytest.mark.scenario("board.agenda", persona="secretary")
def test_b_board_votes_and_results_cannot_be_changed_or_deleted(world, as_, b_consent):
    """No page edits a vote; the model and the database refuse it (ORM check)."""
    from core.append_only import AppendOnlyError
    from core.scoping import system_access
    from governance.models import BoardDecisionResult, BoardVote

    for k in P.BOARD:
        _b_sign(as_, k, b_consent)
    with system_access("persona: append-only"):
        vote = BoardVote.objects.unscoped("test").filter(decision__item=b_consent).first()
        with pytest.raises(AppendOnlyError):
            vote.save()
        with pytest.raises(AppendOnlyError):
            BoardVote.objects.unscoped("test").filter(decision__item=b_consent).delete()
        with pytest.raises(AppendOnlyError):
            BoardDecisionResult.objects.filter(decision__item=b_consent).update(approvals=0)
    assert _b_count(BoardVote, decision__item=b_consent) == 4


@pytest.fixture
def b_published(world, as_):
    """A started board meeting with a public and a private item: the president
    records the votes, marks it held and publishes it, all on the pages."""
    from governance import agenda

    meeting = _b_meeting(world, started=True)
    president = as_("president")
    for item in (
        _b_item(world, title=B_PUBLIC, meeting=meeting),
        _b_item(world, title=B_PRIVATE, meeting=meeting, private=True),
    ):
        eligible, _excluded = agenda.voters(item)
        data = {"action": "record_votes", "people": [p.pk for p in eligible]}
        data.update({f"vote_{p.pk}": "approve" for p in eligible})
        assert president.post(reverse("agenda_item", args=[item.pk]), data).status_code == 302
        item.refresh_from_db()
        assert item.state == "recorded", item.title
    assert president.post(reverse("meeting_action", args=[meeting.pk, "held"])).status_code == 302
    response = president.post(reverse("meeting_agenda", args=[meeting.pk]), {"action": "publish"})
    assert response["Location"] == reverse("meetings_archive_meeting", args=[meeting.pk])
    meeting.refresh_from_db()
    return meeting


@pytest.mark.scenario("board.agenda", persona="manager")
def test_b_manager_gets_403_publishing_a_held_meeting(world, as_, effects):
    from governance import services as governance
    from governance.models import MeetingPublication

    meeting = _b_meeting(world, started=True)
    _b_item(world, title=B_PUBLIC, meeting=meeting)
    governance.set_meeting_status(meeting, "held", actor=world.user("president"))  # scene
    effects.mark()
    response = as_("manager").post(
        reverse("meeting_agenda", args=[meeting.pk]), {"action": "publish"}
    )
    assert response.status_code == 403
    assert _b_count(MeetingPublication, meeting=meeting) == 0
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("board.agenda", persona="president")
def test_b_president_publishes_a_held_meeting_with_a_generic_executive_line(
    world, effects, b_published
):
    from core.scoping import system_access
    from governance.models import MeetingPublication

    with system_access("persona: publication"):
        pub = MeetingPublication.objects.get(meeting=b_published)
        owner_pdf = pub.version.file.open("rb").read()
        board_pdf = pub.private_document.current_version.file.open("rb").read()
    assert pub.content["executive_session"] is True and len(pub.sha256) == 64
    assert owner_pdf.startswith(b"%PDF") and b"Zebra" not in owner_pdf
    assert b"Executive session: confidential matters" in owner_pdf
    assert b"Zebra" in board_pdf
    from audit.models import AuditEvent

    with system_access("persona: audit"):
        published = AuditEvent.objects.filter(action="agenda.published").last()
    assert published.actor_id == world.user("president").pk
    assert "Zebra" not in str(published.metadata)


@pytest.mark.scenario("board.agenda")
@pytest.mark.parametrize(
    "who", ["sole_owner", "joint_b", "tenant", "committee_chair", "phone_only"]
)
def test_b_owner_reads_the_published_meeting_without_the_private_item(world, as_, b_published, who):
    c = as_(who)
    for url in (
        reverse("meeting_detail", args=[b_published.pk]),
        reverse("meetings_archive_meeting", args=[b_published.pk]),
        reverse("archive_resolutions"),
        reverse("search") + "?q=collections+matter",
    ):
        response = c.get(url)
        assert response.status_code == 200, url
        assert "Zebra" not in response.content.decode(), url
    page = c.get(reverse("meetings_archive_meeting", args=[b_published.pk])).content.decode()
    assert "Executive session: confidential matters" in page and B_PUBLIC in page
    # Searching the archive for the private title finds nothing (the box echoes the query).
    page = c.get(reverse("meetings_archive") + "?q=Zebra").content.decode()
    assert "Nothing published matches" in page and 'data-testid="board-hits"' not in page


@pytest.mark.scenario("board.agenda", persona="auditor")
def test_b_auditor_gets_404_on_an_open_meetings_executive_session_minutes(
    world, as_, effects, b_published
):
    """Review 0.85.0 M1: publishing a regular board meeting with a private item
    files "Executive session minutes" in the board folder; the auditor never
    reads it (library, search, download), the secretary still does."""
    from core.scoping import system_access
    from governance.models import MeetingPublication

    with system_access("persona: publication"):
        doc_id = MeetingPublication.objects.get(meeting=b_published).private_document_id
    c = as_("auditor")
    effects.mark()
    for name in ("document_detail", "document_download"):
        assert c.get(reverse(name, args=[doc_id])).status_code == 404, name
    for url in (reverse("documents") + "?q=Executive", reverse("search") + "?q=Executive"):
        page = c.get(url).content.decode()
        assert "Zebra" not in page and "Executive session minutes:" not in page, url
    assert effects.nothing_changed()
    assert as_("secretary").get(reverse("document_detail", args=[doc_id])).status_code == 200


@pytest.mark.scenario("board.agenda", persona="secretary")
def test_b_secretary_finds_the_private_item_in_the_archive(world, as_, b_published):
    page = as_("secretary").get(reverse("meetings_archive") + "?q=Zebra").content.decode()
    assert 'data-testid="board-hits"' in page and "Zebra" in page


# Owners' topic requests ----------------------------------------------------------------------

B_TOPIC_ASKERS = [
    *P.BOARD,
    "sole_owner",
    "joint_b",
    "mixed_sole",
    "two_lots",
    "buyer",
    "phone_only",
    "authorized",
]
B_TOPIC_REFUSED = ["manager", "auditor", "sysadmin", "former_owner", "tenant", "view_only"]


def _b_ask_topic(as_, world, who, title="Speed bumps (persona)"):
    from governance import agenda

    lot = agenda.topic_lots(world.user(who))[0]
    return as_(who).post(
        reverse("my_topic_requests"),
        {"lot": str(lot.pk), "title": title, "description": "On the loop.", "wants_to_speak": "on"},
    )


def _b_topic(title):
    from core.scoping import system_access
    from governance.models_agenda import TopicRequest

    with system_access("persona: topic"):
        return TopicRequest.objects.get(title=title)


@pytest.mark.scenario("board.agenda")
@pytest.mark.parametrize("who", B_TOPIC_ASKERS)
def test_b_owner_asks_for_a_topic_and_is_emailed_when_it_is_put_on_a_meeting(
    world, as_, effects, who
):
    response = _b_ask_topic(as_, world, who)
    assert response.status_code == 302 and response["Location"] == reverse("my_topic_requests")
    req = _b_topic("Speed bumps (persona)")
    assert req.requested_by_id == world.user(who).pk and req.state == "submitted"
    assert req.agenda_item.state == "proposed" and not req.agenda_item.private
    meeting = _b_meeting(world, days=9)
    acceptor = "secretary" if who != "secretary" else "president"
    effects.mark()
    response = as_(acceptor).post(
        reverse("agenda_item", args=[req.agenda_item.pk]),
        {"action": "accept_topic", "meeting": meeting.pk},
    )
    assert response.status_code == 302
    req.refresh_from_db()
    assert req.state == "accepted" and req.agenda_item.meeting_id == meeting.pk
    [told] = effects.emailed(who)
    assert "Speed bumps (persona)" in told.subject and "agenda" in told.subject
    page = as_(who).get(reverse("my_topic_requests")).content.decode()
    assert "Speed bumps (persona)" in page and "On the agenda of the board meeting" in page


@pytest.mark.scenario("board.agenda")
@pytest.mark.parametrize("who", B_TOPIC_REFUSED)
def test_b_people_without_a_home_of_their_own_get_404_on_topic_requests(world, as_, effects, who):
    from governance.models_agenda import TopicRequest

    c = as_(who)
    assert c.get(reverse("my_topic_requests")).status_code == 404
    lot = world.lots["sole_owner"]
    response = c.post(reverse("my_topic_requests"), {"lot": lot.pk, "title": "Not mine (persona)"})
    assert response.status_code == 404
    assert _b_count(TopicRequest, title="Not mine (persona)") == 0
    assert effects.emails == [] and _b_audited(effects) == []


@pytest.mark.scenario("board.agenda")
@pytest.mark.parametrize("who", [k for k in P.LOGINS if k not in ("sole_owner", "unenrolled")])
def test_b_only_the_asker_withdraws_their_topic_request(world, as_, who):
    _b_ask_topic(as_, world, "sole_owner", "Mine (persona)")
    req = _b_topic("Mine (persona)")
    assert as_(who).post(reverse("topic_request_withdraw", args=[req.pk])).status_code == 404
    page = as_(who).get(reverse("my_topic_requests"))
    assert "Mine (persona)" not in page.content.decode()
    req.refresh_from_db()
    assert req.state == "submitted"


@pytest.mark.scenario("board.agenda", persona="sole_owner")
def test_b_sole_owner_withdraws_their_own_topic_request(world, as_):
    _b_ask_topic(as_, world, "sole_owner", "Mine (persona)")
    req = _b_topic("Mine (persona)")
    response = as_("sole_owner").post(reverse("topic_request_withdraw", args=[req.pk]))
    assert response.status_code == 302
    req.refresh_from_db()
    assert req.state == "withdrawn"


@pytest.mark.scenario("board.agenda", persona="director")
def test_b_director_agrees_the_offline_reply_and_the_owner_gets_it_without_board_comments(
    world, as_, effects
):
    from core.scoping import system_access
    from governance.models_agenda import AgendaReply

    _b_ask_topic(as_, world, "sole_owner", "Dog park (persona)")
    req = _b_topic("Dog park (persona)")
    url = reverse("agenda_item", args=[req.agenda_item.pk])
    as_("president").post(url, {"action": "offline"})
    as_("director").post(url, {"action": "comment", "body": "Board-only thought about cost"})
    as_("president").post(url, {"action": "reply", "text": "We will price it in spring."})
    with system_access("persona: reply"):
        reply = AgendaReply.objects.get(item=req.agenda_item)
    effects.mark()
    as_("president").post(url, {"action": "agree", "reply": reply.pk})  # the proposer: refused
    req.refresh_from_db()
    assert req.state == "considering" and effects.emailed("sole_owner") == []
    as_("director").post(url, {"action": "agree", "reply": reply.pk})
    req.refresh_from_db()
    assert req.state == "answered"
    [told] = effects.emailed("sole_owner")
    assert "Dog park (persona)" in told.subject and "price it in spring" in told.body
    assert "Board-only" not in told.body
    page = as_("sole_owner").get(reverse("my_topic_requests")).content.decode()
    assert "Board-only thought" not in page


# --- board.guided_meeting (0.71.0, D-LIVE) -----------------------------------------------------


def _b_live(client, m, action, **data):
    return client.post(reverse("meeting_live_action", args=[m.pk, action]), data)


def _b_started_live(world, as_, chair="president", present=P.BOARD, kind="board"):
    m = _b_meeting(world, started=True, kind=kind)
    assert _b_live(as_(chair), m, "start").status_code == 302
    for k in present:
        _b_live(as_(k), m, "check_in")
    return m


@pytest.mark.scenario("board.guided_meeting")
@pytest.mark.parametrize("who", P.BOARD)
def test_b_board_member_chairs_a_guided_meeting_to_an_adopted_resolution(world, as_, effects, who):
    from core.scoping import system_access
    from governance import agenda, live_meeting
    from governance.models import BoardDecisionResult, BoardVote, MeetingCheckIn

    m = _b_started_live(world, as_, chair=who)
    item = _b_item(world, title=B_PUBLIC, meeting=m)
    assert _b_count(MeetingCheckIn, meeting=m, how="device") == 4
    assert live_meeting.quorum(m) == {"present": 4, "of": 4, "needed": 3, "met": True}
    chair = as_(who)
    _b_live(chair, m, "item", item=item.pk)
    _b_live(chair, m, "amend", motion="Moved: repave for up to $9,000.")
    _b_live(chair, m, "open_vote")
    decision = live_meeting.open_decision(m)
    assert decision.text == "Moved: repave for up to $9,000."
    for k in P.BOARD:
        _b_live(as_(k), m, "cast", choice="approve", decision=decision.pk)
    changer = next(k for k in P.BOARD if k != who)
    _b_live(as_(changer), m, "cast", choice="object", decision=decision.pk)  # until the close
    _b_live(chair, m, "close_vote")
    with system_access("persona: result"):
        result = BoardDecisionResult.objects.get(decision=decision)
        votes = dict(
            BoardVote.objects.unscoped("test")
            .filter(decision=decision)
            .values_list("person", "choice")
        )
        hows = set(
            BoardVote.objects.unscoped("test")
            .filter(decision=decision)
            .values_list("how", flat=True)
        )
    assert (result.outcome, result.approvals, result.objections) == ("adopted", 3, 1)
    assert result.resolution_id and hows == {"own"}
    assert votes[world[changer].person.pk] == "object"
    cast = effects.audit("meeting.vote_cast")
    assert len(cast) == 5 and all(e.metadata["under_checkin"] is True for e in cast)
    _b_live(chair, m, "end")
    m.refresh_from_db()
    assert m.status == "held"
    draft = agenda.minutes_draft(m)
    assert [a["present"] for a in draft["attendance"]] == [True] * 4
    voted = [r for r in draft["public"] if r.get("decision")]  # 1 is Call to order
    assert voted[0]["decision"]["approvals"] == 3


@pytest.mark.scenario("board.guided_meeting", persona="secretary")
def test_b_secretary_without_a_recent_second_factor_is_sent_to_confirm_before_check_in(world, as_):
    from core import fresh_mfa
    from governance.models import MeetingCheckIn

    m = _b_started_live(world, as_, present=())
    client = as_("secretary")
    session = client.session
    session[fresh_mfa.SESSION_KEY] = []  # the sign-in's check is no longer within the window
    session.save()
    response = _b_live(client, m, "check_in")
    assert response.status_code == 302 and "reauthenticate" in response["Location"]
    assert _b_count(MeetingCheckIn, person=world["secretary"].person) == 0


@pytest.mark.scenario("board.guided_meeting", persona="director")
def test_b_director_is_recused_on_their_own_home_and_cannot_open_its_vote_or_vote(
    world, as_, effects
):
    from governance import live_meeting
    from governance.models import LiveBallot

    m = _b_started_live(world, as_, chair="director")
    item = _b_item(world, title=B_PUBLIC, meeting=m, lot=world["director"].lot)
    _b_live(as_("director"), m, "item", item=item.pk)
    _b_live(as_("director"), m, "open_vote")
    assert live_meeting.open_decision(m) is None
    _b_live(as_("president"), m, "take_chair")
    _b_live(as_("president"), m, "open_vote")
    decision = live_meeting.open_decision(m)
    assert decision.excluded == [world["director"].person.pk]
    page = as_("director").get(reverse("meeting_live", args=[m.pk]) + "?part=1").content.decode()
    assert "You&#x27;re recused" in page or "You're recused" in page
    _b_live(as_("director"), m, "cast", choice="approve", decision=decision.pk)
    assert _b_count(LiveBallot, person=world["director"].person) == 0
    assert effects.audit("meeting.live_chair_taken")[-1].actor_id == world.user("president").pk


@pytest.mark.scenario("board.guided_meeting", persona="manager")
def test_b_manager_reads_the_live_meeting_and_gets_403_on_every_board_step(world, as_):
    from governance import live_meeting
    from governance.models import LiveBallot, MeetingCheckIn

    m = _b_started_live(world, as_)
    item = _b_item(world, title=B_PUBLIC, meeting=m)
    _b_live(as_("president"), m, "item", item=item.pk)
    _b_live(as_("president"), m, "open_vote")
    decision = live_meeting.open_decision(m)
    mgr = as_("manager")
    assert mgr.get(reverse("meeting_live", args=[m.pk])).status_code == 200
    assert mgr.get(reverse("meeting_present", args=[m.pk])).status_code == 200
    for action, data in (
        ("check_in", {}),
        ("cast", {"choice": "approve", "decision": decision.pk}),
        ("close_vote", {}),
        ("end", {}),
    ):
        assert _b_live(mgr, m, action, **data).status_code == 403, action
    assert _b_count(MeetingCheckIn, person__user=world.user("manager")) == 0
    assert _b_count(LiveBallot, person__user=world.user("manager")) == 0
    assert live_meeting.open_decision(m) == decision and live_meeting.live_of(m).ended_at is None


# Owners and household watch (200); the auditor reads board records and watches too.
B_WATCHERS = [*B_HOMEOWNERS, *B_HOUSEHOLD, "auditor"]


@pytest.mark.scenario("board.guided_meeting")
@pytest.mark.parametrize("who", B_WATCHERS)
def test_b_owner_watches_now_discussing_and_gets_404_on_the_board_pages(world, as_, who):
    from governance import live_meeting
    from governance.models import MeetingCheckIn

    m = _b_started_live(world, as_)
    _b_item(world, title=B_PRIVATE, meeting=m, private=True)
    public = _b_item(world, title=B_PUBLIC, meeting=m)
    _b_live(as_("president"), m, "item", item=public.pk)
    c = as_(who)
    watch = c.get(reverse("meeting_live_status", args=[m.pk]))
    assert watch.status_code == 200
    text = watch.content.decode()
    assert (
        f"Now discussing: item 2: {B_PUBLIC}" in text and "Zebra" not in text
    )  # 1 is Call to order
    assert c.get(reverse("meeting_live", args=[m.pk])).status_code == 404
    assert c.get(reverse("meeting_present", args=[m.pk])).status_code == 404
    assert _b_live(c, m, "check_in").status_code == 404
    assert _b_live(c, m, "end").status_code == 404
    assert _b_count(MeetingCheckIn, meeting=m) == 4
    assert live_meeting.live_of(m).ended_at is None


@pytest.mark.scenario("board.guided_meeting")
@pytest.mark.parametrize("who", ["sysadmin", "former_owner"])
def test_b_sysadmin_and_former_owner_get_403_watching_and_404_on_the_live_meeting(world, as_, who):
    from governance.models import MeetingCheckIn

    m = _b_started_live(world, as_)
    c = as_(who)
    assert c.get(reverse("meeting_live_status", args=[m.pk])).status_code == 403
    assert c.get(reverse("meeting_live", args=[m.pk])).status_code == 404
    assert _b_live(c, m, "check_in").status_code == 404
    assert _b_count(MeetingCheckIn, meeting=m) == 4


@pytest.mark.scenario("board.guided_meeting")
@pytest.mark.parametrize("who", B_NOT_SIGNED_IN)
def test_b_nobody_signed_in_reaches_the_live_meeting(world, as_, who):
    from governance import live_meeting

    m = _b_started_live(world, as_)
    assert _b_signed_out(as_(who).get(reverse("meeting_live_status", args=[m.pk])))
    assert _b_signed_out(_b_live(as_(who), m, "end"))
    assert live_meeting.live_of(m).ended_at is None


@pytest.mark.scenario("board.guided_meeting", persona="treasurer")
def test_b_treasurer_confirms_the_phone_vote_the_chair_recorded_and_nobody_else_can(world, as_):
    from core.append_only import AppendOnlyError
    from core.scoping import system_access
    from governance import live_meeting
    from governance.models import BoardVote, PhoneVoteAnswer

    m = _b_started_live(world, as_, present=("president", "secretary", "director"))
    item = _b_item(world, title=B_PUBLIC, meeting=m)
    president = as_("president")
    treasurer = world["treasurer"].person.pk
    _b_live(president, m, "phone_present", person=treasurer)
    _b_live(president, m, "item", item=item.pk)
    _b_live(president, m, "open_vote")
    decision = live_meeting.open_decision(m)
    _b_live(president, m, "cast", choice="approve", decision=decision.pk)
    _b_live(president, m, "phone_vote", person=treasurer, choice="approve", decision=decision.pk)
    _b_live(president, m, "close_vote")
    with system_access("persona: phone vote"):
        vote = BoardVote.objects.unscoped("test").get(decision=decision, person_id=treasurer)
    assert (vote.how, vote.recorded_by_id, vote.choice) == (
        "recorded",
        world.user("president").pk,
        "approve",
    )
    # Another board member's answer for the treasurer records nothing.
    as_("secretary").post(reverse("phone_votes"), {"action": "confirm", "vote": vote.pk})
    assert _b_count(PhoneVoteAnswer, vote=vote) == 0
    page = as_("treasurer").get(reverse("phone_votes")).content.decode()
    assert "Confirm the votes the chair recorded for you" in page
    as_("treasurer").post(reverse("phone_votes"), {"action": "confirm", "vote": vote.pk})
    with system_access("persona: answer"):
        answer = PhoneVoteAnswer.objects.unscoped("test").get(vote=vote)
        assert answer.confirmed
        with pytest.raises(AppendOnlyError):
            answer.save()


# Quorum: a majority of the serving members, counted from check-ins (code, not a setting:
# a local case, not a matrix variant) ----------------------------------------------------------


@pytest.mark.scenario("board.guided_meeting", persona="president")
@pytest.mark.parametrize(("present", "opens"), [(2, False), (3, True)])
def test_b_variant_the_chair_opens_a_vote_only_with_a_quorum_checked_in(world, as_, present, opens):
    from governance import live_meeting

    m = _b_started_live(world, as_, present=P.BOARD[:present])
    item = _b_item(world, title=B_PUBLIC, meeting=m)
    _b_live(as_("president"), m, "item", item=item.pk)
    _b_live(as_("president"), m, "open_vote")
    assert live_meeting.quorum(m)["met"] is opens
    assert (live_meeting.open_decision(m) is not None) is opens


# --- board.meeting_workspace (0.69.0; the notice approval of 0.83.0) ------------------------


def _b_draft_notice(as_, who, m):
    from governance import services as governance

    response = as_(who).post(reverse("meeting_action", args=[m.pk, "notice"]))
    comm = governance.notice_status(m)["communication"]
    assert response.status_code == 302
    assert response["Location"] == reverse("owner_communication", args=[comm.pk])
    return comm


def _b_approve(as_, who, comm):
    return as_(who).post(reverse("owner_communication_approve", args=[comm.pk]))


@pytest.mark.scenario("board.meeting_workspace")
@pytest.mark.parametrize("who", [*P.BOARD, "manager"])
def test_b_board_member_or_manager_opens_the_workspace_with_its_five_steps(world, as_, who):
    m = _b_meeting(world, days=20)
    response = as_(who).get(reverse("meeting_detail", args=[m.pk]))
    assert response.status_code == 200
    html = response.content.decode()
    assert 'data-testid="meeting-steps"' in html
    for key in ("notice", "agenda", "packet", "meeting", "minutes"):
        assert f'id="ws-{key}"' in html, key
    assert 'id="ws-notice" open' in html  # the first step not done is open


@pytest.mark.scenario("board.meeting_workspace")
@pytest.mark.parametrize("who", [*P.BOARD, "manager"])
def test_b_notice_drafted_in_the_workspace_goes_out_once_another_board_member_approves(
    world, as_, effects, who
):
    from comms import owner_comms

    m = _b_meeting(world, days=20)
    comm = _b_draft_notice(as_, who, m)
    m.refresh_from_db()
    assert m.notice_sent_at is None and effects.emails == [] and effects.mailings == []
    approver = "secretary" if who != "secretary" else "treasurer"
    assert _b_approve(as_, approver, comm).status_code == 302
    assert owner_comms.status(comm).state == owner_comms.SENT
    owner_comms.deliver_now(comm)  # the worker's email run, done here at once
    m.refresh_from_db()
    assert m.notice_sent_at is not None and "Clubhouse" in comm.body
    for key in P.EMAIL_OWNERS:
        mails = effects.emailed(key)
        assert len(mails) == 1, key
        assert mails[0].body.startswith(comm.body), key
    for key in P.PAPER_OWNERS:
        assert effects.emailed(key) == [], key
        assert effects.letters_for(key), f"{key} gets the notice by post"
    # Notices go to owners: never household contacts (with or without a login) or staff.
    for key in ("tenant", "authorized", "view_only", "household_no_login", "manager"):
        assert effects.emailed(key) == [] and effects.letters_for(key) == [], key
    assert effects.audit("meeting.noticed")


@pytest.mark.scenario("board.meeting_workspace")
@pytest.mark.parametrize("who", ["sole_no_login", "paper_no_login", "household_no_login"])
def test_b_people_without_a_login_get_the_approved_meeting_notice_by_post_if_on_a_deed(
    world, as_, effects, who
):
    """The no-login personas as recipients: an owner on a deed without a login
    gets the approved notice as a Paper mail letter (never an email); a household
    member without a login is not an owner and gets nothing."""
    from comms import owner_comms

    m = _b_meeting(world, days=20)
    comm = _b_draft_notice(as_, "president", m)
    assert effects.letters_for(who) == []  # nothing before the second board member approves
    assert _b_approve(as_, "secretary", comm).status_code == 302
    owner_comms.deliver_now(comm)  # the worker's email run, done here at once
    assert effects.emailed(who) == []
    if who == "household_no_login":
        assert effects.letters_for(who) == [], "a household member is not sent owners' notices"
    else:
        letters = effects.letters_for(who)
        assert len(letters) == 1, f"{who} gets one letter"
        assert letters[0].meeting_id == m.pk, "the letter is this meeting's notice"
        assert "Clubhouse" in letters[0].body


@pytest.mark.scenario("board.meeting_workspace")
@pytest.mark.parametrize("who", P.BOARD)
def test_b_board_member_cannot_approve_the_notice_they_drafted(world, as_, effects, who):
    from comms import owner_comms
    from core import approval_rules as ar

    # Where the board asks for another member (at first the writer may: D-ASK).
    ar._record(owner_comms.RULE, ar.APPROVERS, ar.OTHER, actor=None, how="persona")
    ar.forget()
    m = _b_meeting(world, days=20)
    comm = _b_draft_notice(as_, who, m)
    effects.mark()
    assert _b_approve(as_, who, comm).status_code == 302  # back with the reason
    assert owner_comms.status(comm).state == owner_comms.WAITING
    m.refresh_from_db()
    assert m.notice_sent_at is None and effects.emails == [] and effects.mailings == []


@pytest.mark.scenario("board.meeting_workspace", persona="manager")
def test_b_manager_gets_403_approving_a_meeting_notice(world, as_, effects):
    from comms import owner_comms

    m = _b_meeting(world, days=20)
    comm = _b_draft_notice(as_, "president", m)
    effects.mark()
    assert _b_approve(as_, "manager", comm).status_code == 403
    assert owner_comms.status(comm).state == owner_comms.WAITING
    assert effects.emails == [] and effects.mailings == [] and _b_audited(effects) == []


@pytest.mark.scenario("board.meeting_workspace")
@pytest.mark.parametrize("who", [*B_HOMEOWNERS, *B_HOUSEHOLD])
def test_b_owner_keeps_the_public_meeting_page_and_gets_403_on_every_step(world, as_, effects, who):
    from governance import agenda

    m = _b_meeting(world, days=20)
    _b_item(world, title="Pond repairs (persona)", meeting=m)
    _b_item(world, title=B_PRIVATE, meeting=m, private=True)
    c = as_(who)
    for query in ("", "?step=agenda", "?step=minutes"):
        response = c.get(reverse("meeting_detail", args=[m.pk]) + query)
        assert response.status_code == 200, query
        html = response.content.decode()
        assert 'data-testid="meeting-steps"' not in html
        assert "Pond repairs (persona)" in html and agenda.EXECUTIVE_LINE in html
        assert "Zebra" not in html and "Build packet" not in html
    effects.mark()
    assert c.post(reverse("meeting_action", args=[m.pk, "notice"])).status_code == 403
    assert c.post(reverse("meeting_action", args=[m.pk, "held"])).status_code == 403
    assert c.post(reverse("meeting_packet", args=[m.pk]), {"variant": "owner"}).status_code == 403
    assert c.get(reverse("meeting_agenda", args=[m.pk])).status_code == 404
    m.refresh_from_db()
    assert m.status != "held" and m.notice_sent_at is None
    assert _b_audited(effects) == [] and effects.emails == []


# --- 0.90.0 (D197): the packet with each item's details, the ready notice, a suggestion ------


def _b_packet_pdf_text(packet) -> str:
    from core.tests.pdftext import pdf_text

    with packet.version.file.open("rb") as f:
        return " ".join(pdf_text(f.read()).split())


def _b_build_board_packet(as_, m, *, owner_copy=True):
    from governance.models import MeetingPacket

    data = {"variant": "board"}
    if owner_copy:
        data["board-owner_copy"] = "on"
    response = as_("president").post(reverse("meeting_packet", args=[m.pk]), data)
    assert response.status_code == 302
    return MeetingPacket.objects.filter(meeting=m, variant="board").first()


@pytest.mark.scenario("board.meeting_workspace")
@pytest.mark.parametrize("who", [*B_HOMEOWNERS, *B_HOUSEHOLD])
def test_b_board_packet_carries_each_items_details_and_owners_get_only_the_owner_copy(
    world, as_, who
):
    from governance.models import MeetingPacket

    m = _b_meeting(world, days=5)
    _b_item(world, title="Pond repairs (persona)", meeting=m)
    _b_item(world, title=B_PRIVATE, meeting=m, private=True)
    board = _b_build_board_packet(as_, m)
    text = _b_packet_pdf_text(board)
    assert "Contents" in text and "Moved: Pond repairs (persona)." in text
    assert "Executive session (sealed)" in text and B_PRIVATE in text
    owner = MeetingPacket.objects.get(meeting=m, variant="owner")
    owner_text = _b_packet_pdf_text(owner)
    assert "Pond repairs (persona)" in owner_text and B_PRIVATE not in owner_text
    c = as_(who)
    page = c.get(reverse("meeting_detail", args=[m.pk])).content.decode()
    assert "Zebra" not in page
    assert c.get(reverse("document_download", args=[board.document_id])).status_code == 404
    assert c.get(reverse("meeting_packet_zip", args=[m.pk, board.pk])).status_code == 404


@pytest.mark.scenario("board.meeting_workspace")
def test_b_the_board_is_told_the_packet_is_ready_and_owners_are_not(world, as_, effects):
    from community import services as community
    from core.policy import SYSTEM
    from governance import packet_notice

    community.set_rule(
        key="meeting.packet_notice_days", value="7", citation="Bylaws (persona)", actor=SYSTEM
    )
    m = _b_meeting(world, days=5)
    _b_item(world, title=B_PRIVATE, meeting=m, private=True)
    _b_build_board_packet(as_, m, owner_copy=False)
    effects.mark()
    assert packet_notice.send_due() == 1
    for key in P.BOARD:
        mails = [x for x in effects.emailed(key) if "Board packet ready" in x.subject]
        assert len(mails) == 1, key
        assert B_PRIVATE not in mails[0].subject + mails[0].body
    for key in (*B_HOMEOWNERS, *B_HOUSEHOLD, "manager"):
        assert not [x for x in effects.emailed(key) if "Board packet ready" in x.subject], key
    assert effects.audit("meeting.packet_ready_sent")
    assert packet_notice.send_due() == 0  # once


@pytest.mark.scenario("board.meeting_workspace")
def test_b_an_owners_topic_is_suggested_and_the_board_adds_it(world, as_, effects):
    from governance import agenda
    from governance.models_agenda import TopicRequest

    owner = B_HOMEOWNERS[0]
    req = agenda.request_topic(
        lot=world[owner].lot, title="Speed bumps (persona)", actor=world.user(owner)
    )
    m = _b_meeting(world, days=5)
    page = as_("president").get(reverse("meeting_detail", args=[m.pk]) + "?step=agenda")
    html = page.content.decode()
    assert 'data-testid="suggested-agenda"' in html and "Speed bumps (persona)" in html
    effects.mark()
    response = as_("president").post(
        reverse("meeting_agenda", args=[m.pk]),
        {"action": "add_suggested", "suggested": [f"topic:{req.pk}"]},
    )
    assert response.status_code == 302
    assert TopicRequest.objects.unscoped("persona").get(pk=req.pk).state == "accepted"
    assert "Speed bumps (persona)" in {i.title for i in agenda.meeting_items(m)}
    assert effects.emailed(owner), "the owner is told the date"
    # The manager reads suggestions but cannot add them (board only).
    response = as_("manager").post(
        reverse("meeting_agenda", args=[m.pk]),
        {"action": "add_suggested", "suggested": ["topic:0"]},
    )
    assert response.status_code in (302, 403, 404)
    # Only the board's addition beside the standard Call to order (D-ONE-AGENDA).
    chosen = [i for i in agenda.meeting_items(m) if i.kind not in ("procedural", "minutes")]
    assert len(chosen) == 1


@pytest.mark.scenario("board.meeting_workspace")
@pytest.mark.parametrize("who", [*B_HOMEOWNERS, *B_HOUSEHOLD])
def test_b_owner_gets_404_on_an_executive_session(world, as_, who):
    m = _b_meeting(world, kind="executive", days=20)
    _b_item(world, title=B_PRIVATE, meeting=m, private=True)
    for query in ("", "?step=agenda"):
        response = as_(who).get(reverse("meeting_detail", args=[m.pk]) + query)
        assert response.status_code == 404
        assert "Zebra" not in response.content.decode()
    m.refresh_from_db()
    assert m.status == "scheduled" and m.notice_sent_at is None


@pytest.mark.scenario("board.meeting_workspace", persona="president")
def test_b_president_sees_that_an_executive_session_is_not_noticed(world, as_):
    m = _b_meeting(world, kind="executive", days=20)
    html = as_("president").get(reverse("meeting_detail", args=[m.pk])).content.decode()
    assert "Not for executive sessions" in html and 'data-testid="step-notice"' not in html


@pytest.mark.scenario("board.meeting_workspace", persona="auditor")
def test_b_auditor_gets_404_on_an_executive_session_and_403_on_every_step(world, as_, effects):
    """The auditor keeps board records (document.view_board) but never sees an
    executive session (owner 2026-12-08: meeting.view_executive is the board's and
    the manager's), and runs no step."""
    m = _b_meeting(world, kind="executive", days=20)
    _b_item(world, title=B_PRIVATE, meeting=m, private=True)
    for query in ("", "?step=agenda"):
        response = as_("auditor").get(reverse("meeting_detail", args=[m.pk]) + query)
        assert response.status_code == 404
        assert "Zebra" not in response.content.decode()
    effects.mark()
    for action in ("notice", "held", "minutes"):
        response = as_("auditor").post(reverse("meeting_action", args=[m.pk, action]))
        assert response.status_code == 403, action
    m.refresh_from_db()
    assert m.status != "held" and _b_audited(effects) == []


@pytest.mark.scenario("board.meeting_workspace")
@pytest.mark.parametrize("who", ["sysadmin", "former_owner"])
def test_b_sysadmin_and_former_owner_get_404_on_the_meeting_and_403_on_its_steps(
    world, as_, effects, who
):
    m = _b_meeting(world, days=20)
    assert as_(who).get(reverse("meeting_detail", args=[m.pk])).status_code == 404
    effects.mark()
    assert as_(who).post(reverse("meeting_action", args=[m.pk, "notice"])).status_code == 403
    m.refresh_from_db()
    assert m.notice_sent_at is None and effects.emails == [] and _b_audited(effects) == []


@pytest.mark.scenario("board.meeting_workspace", persona="secretary")
def test_b_secretary_sees_the_owners_page_on_request_with_a_way_back(world, as_):
    m = _b_meeting(world, days=20)
    _b_item(world, title=B_PRIVATE, meeting=m, private=True)
    html = as_("secretary").get(reverse("meeting_detail", args=[m.pk]) + "?view=owner")
    text = html.content.decode()
    assert 'data-testid="meeting-steps"' not in text and "Zebra" not in text
    assert 'data-testid="workspace-link"' in text


# --- governance.voting_page --------------------------------------------------------------------


def _b_annual(world):
    return _b_meeting(world, kind="annual", days=20, title="Annual owners' meeting (persona)")


def _b_vote_form(title, meeting):
    now = timezone.localtime()
    return {
        "title": title,
        "options": "Yes\nNo",
        "kind": "formal",
        "vote_type": "general",
        "meeting": meeting.pk,
        "opens_at": now.strftime("%Y-%m-%dT%H:%M"),
        "closes_at": (now + datetime.timedelta(days=8)).strftime("%Y-%m-%dT%H:%M"),
    }


@pytest.mark.scenario("governance.voting_page")
@pytest.mark.parametrize("who", P.BOARD)
def test_b_board_member_creates_a_formal_vote_for_the_owners_meeting_on_voting(
    world, as_, effects, who
):
    from core.scoping import system_access
    from governance.models import Vote

    annual = _b_annual(world)
    assert "New vote" in as_(who).get(reverse("voting_manage")).content.decode()
    response = as_(who).post(reverse("votes"), _b_vote_form(f"Repave the loop ({who})", annual))
    assert response.status_code == 302
    with system_access("persona: vote"):
        vote = Vote.objects.get(title=f"Repave the loop ({who})")
        labels = list(vote.options.order_by("position").values_list("label", flat=True))
    assert (vote.kind, vote.meeting_id, labels) == ("formal", annual.pk, ["Yes", "No"])
    assert vote.created_by_id == world.user(who).pk
    assert effects.audit("vote.created")[-1].actor_id == world.user(who).pk


B_VOTING_REFUSED = [*B_HOMEOWNERS, *B_HOUSEHOLD, "manager", "auditor", "sysadmin", "former_owner"]


@pytest.mark.scenario("governance.voting_page")
@pytest.mark.parametrize("who", B_VOTING_REFUSED)
def test_b_everyone_but_the_board_gets_403_creating_votes_elections_and_surveys(
    world, as_, effects, who
):
    from governance.models import Election, Survey, Vote

    annual = _b_annual(world)
    c = as_(who)
    effects.mark()
    assert c.get(reverse("voting_manage")).status_code == 403
    assert c.post(reverse("votes"), _b_vote_form("X (persona)", annual)).status_code == 403
    assert c.post(reverse("elections"), {"title": "X (persona)", "seats": 1}).status_code == 403
    assert c.post(reverse("surveys"), {"title": "X (persona)"}).status_code == 403
    assert _b_count(Vote, title="X (persona)") == 0
    assert _b_count(Election, title="X (persona)") == 0
    assert _b_count(Survey, title="X (persona)") == 0
    assert _b_audited(effects) == []
    # Former owners and the sysadmin (no owner data) do not read the Voting page either.
    expected = 403 if who in ("sysadmin", "former_owner") else 200
    assert c.get(reverse("voting")).status_code == expected


B_PROXY_GIVERS = [
    "president",
    "sole_owner",
    "joint_b",
    "mixed_joint",
    "two_lots",
    "paper_owner",
    "phone_only",
]


@pytest.mark.scenario("governance.voting_page")
@pytest.mark.parametrize("who", B_PROXY_GIVERS)
def test_b_owner_gives_a_proxy_from_voting_for_the_coming_owners_meeting(world, as_, who):
    from core.scoping import system_access
    from governance.models import Proxy

    annual = _b_annual(world)
    _b_meeting(world, title="Board meeting (persona)")
    html = as_(who).get(reverse("voting")).content.decode()
    assert f"{reverse('meeting_detail', args=[annual.pk])}#proxy" in html
    lot = world[who].lot
    response = as_(who).post(
        reverse("proxy_grant", args=[annual.pk]),
        {"lot": lot.pk, "holder": world["secretary"].person.pk},
    )
    assert response.status_code == 302
    with system_access("persona: proxy"):
        proxy = Proxy.objects.get(meeting=annual, lot=lot)
    assert (proxy.grantor_id, proxy.holder_id, proxy.revoked_at) == (
        world[who].person.pk,
        world["secretary"].person.pk,
        None,
    )
    assert "Change your proxy for Annual owners" in as_(who).get(reverse("voting")).content.decode()


@pytest.mark.scenario("governance.voting_page")
@pytest.mark.parametrize("who", ["sole_owner", "paper_owner"])
def test_b_a_proxy_holder_votes_for_the_home_on_the_meetings_vote(world, as_, effects, who):
    """The page says a proxy "vote[s] for your home at this meeting": on its formal
    votes too, not only its elections (governance check, #679)."""
    from core.scoping import system_access
    from governance import services as governance
    from governance.models import Ballot
    from governance.tests.helpers import window_kw

    annual = _b_annual(world)
    lot = world[who].lot
    proxy = {"lot": lot.pk, "holder": world["secretary"].person.pk}
    assert as_(who).post(reverse("proxy_grant", args=[annual.pk]), proxy).status_code == 302
    board = world.user("president")
    vote = governance.create_vote(
        title="Paint the entrance sign (persona)",
        kind="formal",
        options=["For", "Against"],
        meeting=annual,
        actor=board,
    )
    vote = governance.open_vote(vote, actor=board, **window_kw())
    form = {"lot": lot.pk, "option": vote.options.get(label="For").pk}
    url = reverse("vote_action", args=[vote.pk, "cast"])
    # Another owner, with no proxy for the home, can't.
    as_("two_lots").post(url, form)
    with system_access("persona: ballots"):
        assert not Ballot.objects.filter(vote=vote).exists()
    page = as_("secretary").get(reverse("vote_detail", args=[vote.pk])).content.decode()
    assert f"{lot.label} (by proxy)" in page
    as_("secretary").post(url, form)
    with system_access("persona: ballots"):
        ballot = Ballot.objects.get(vote=vote)
    assert (ballot.lot_id, ballot.by_proxy) == (lot.pk, True)
    assert effects.audit("vote.ballot_cast")[-1].metadata["by_proxy"] is True


@pytest.mark.scenario("governance.voting_page")
@pytest.mark.parametrize("who", ["tenant", "authorized", "view_only", "manager", "auditor"])
def test_b_people_without_a_home_vote_see_no_proxy_and_get_403_giving_one(world, as_, who):
    from governance.models import Proxy

    annual = _b_annual(world)
    lot = world["joint_a"].lot if who in ("authorized", "view_only") else world["sole_owner"].lot
    assert b"#proxy" not in as_(who).get(reverse("voting")).content
    response = as_(who).post(
        reverse("proxy_grant", args=[annual.pk]),
        {"lot": lot.pk, "holder": world["secretary"].person.pk},
    )
    assert response.status_code == 403
    assert _b_count(Proxy, meeting=annual) == 0


@pytest.mark.scenario("governance.voting_page")
@pytest.mark.parametrize("who", [*B_HOMEOWNERS, *B_HOUSEHOLD, "manager", "auditor"])
def test_b_written_consents_are_403_for_everyone_but_the_board(world, as_, who):
    from governance.models import AgendaItem

    c = as_(who)
    assert c.get(reverse("consents")).status_code == 403
    # The old form posted to it would put a resolution on the board agenda: refused.
    response = c.post(reverse("consents"), {"title": "Consent (persona)", "text": "Resolved."})
    assert response.status_code == 403
    assert _b_count(AgendaItem, title="Consent (persona)") == 0
    html = c.get(reverse("resolutions")).content.decode()
    assert "Written consents" not in html


@pytest.mark.scenario("governance.voting_page")
@pytest.mark.parametrize("who", ["secretary", "manager"])
def test_b_secretary_or_manager_uploads_the_minutes_from_the_meeting_page(world, as_, who):
    from core.scoping import system_access
    from documents.models import Document
    from documents.tests.helpers import pdf
    from governance import services as governance

    m = _b_meeting(world, title="Board meeting (persona)")
    governance.set_meeting_status(m, "held", actor=world.user("president"))  # scene
    url = reverse("meeting_action", args=[m.pk, "minutes"])
    assert as_(who).post(url, {"how": "upload", "file": pdf()}).status_code == 302
    m.refresh_from_db()
    with system_access("persona: minutes"):
        doc = Document.objects.get(pk=m.minutes_document_id)
    assert (doc.category, doc.visibility) == ("minutes", "owners")
    assert doc.title.startswith("Minutes: Board meeting")
    assert doc.title in as_("sole_owner").get(reverse("documents")).content.decode()
    again = as_(who).post(url, {"how": "upload", "file": pdf()})
    assert again.status_code == 200 and b"already attached" in again.content


@pytest.mark.scenario("governance.voting_page")
@pytest.mark.parametrize("who", ["sole_owner", "tenant", "arc_reviewer", "auditor"])
def test_b_others_get_403_uploading_minutes(world, as_, who):
    from documents.tests.helpers import pdf
    from governance import services as governance

    m = _b_meeting(world, title="Board meeting (persona)")
    governance.set_meeting_status(m, "held", actor=world.user("president"))  # scene
    url = reverse("meeting_action", args=[m.pk, "minutes"])
    assert as_(who).post(url, {"how": "upload", "file": pdf()}).status_code == 403
    m.refresh_from_db()
    assert m.minutes_document_id is None


# The vote rules' citation: not a value of the rule, so not a matrix variant (local cases) ----


@pytest.mark.scenario("governance.voting_page", persona="president")
@pytest.mark.parametrize("citation", ["Bylaws 2.6 (persona)", "DEMO - replace"])
def test_b_variant_a_vote_rule_citing_demo_data_warns_the_board_and_never_owners(
    world, as_, citation
):
    from governance import services as governance

    _b_rule("vote.quorum_percent", "20", citation)
    vote = governance.create_vote(  # scene: the board's draft (the page is walked above)
        title="Repave the loop (persona)",
        kind="formal",
        options=["Yes", "No"],
        actor=world.user("president"),
    )
    url = reverse("vote_detail", args=[vote.pk])
    board = as_("president").get(url).content.decode()
    warned = citation.startswith("DEMO")
    assert ('data-testid="open-rule-warning"' in board) is warned
    assert ("rule-vote.quorum_percent" in board) is warned


# --- board.actions (0.68.0) ---------------------------------------------------------------------


@pytest.fixture
def b_renewals(world):
    """An insurance policy and a contract overdue for renewal by 200 days (scene)."""
    from documents import renewals
    from operations.models import Contract, ExpenseCategory, Vendor

    ends = timezone.localdate() - datetime.timedelta(days=200)
    board = world.user("treasurer")
    policy = renewals.record_policy(
        actor=board,
        kind="general_liability",
        carrier="Example Mutual (persona)",
        policy_number="GL-P1",
        coverage_cents=100_000_000,
        starts_on=ends - datetime.timedelta(days=365),
        ends_on=ends,
    )
    contract = Contract.objects.create(
        vendor=Vendor.objects.create(name="Green Lawn (persona)"),
        title="Mowing (persona)",
        category=ExpenseCategory.objects.get_or_create(code="5100", name="Landscaping")[0],
        schedule="annual",
        amount_cap_cents=50_000,
        starts_on=ends - datetime.timedelta(days=365),
        ends_on=ends,
        citation="Minutes 2026-01",
        state="active",
        entered_by=board,
    )
    return policy, contract


def _b_set_aside(as_, who, kind, object_id, deadline, action, **extra):
    data = {"kind": kind, "object_id": object_id, "deadline": deadline.isoformat()}
    data.update({"action": action, **extra})
    return as_(who).post(reverse("renewal_set_aside"), data)


@pytest.mark.scenario("board.actions")
@pytest.mark.parametrize("who", [*P.BOARD, "manager"])
def test_b_board_member_or_manager_marks_a_stale_policy_handled_and_it_leaves_my_items(
    world, as_, effects, b_renewals, who
):
    from core.my_items import items_for
    from core.scoping import system_access
    from documents.renewal_models import RenewalSetAside

    policy, _contract = b_renewals
    url = reverse("renewal_policy", args=[policy.pk])
    assert any(i.url == url for i in items_for(world.user("president")))
    effects.mark()
    response = _b_set_aside(
        as_, who, "policy", policy.pk, policy.ends_on, "handled", note="Renewed by phone"
    )
    assert response.status_code == 302
    with system_access("persona: set aside"):
        row = RenewalSetAside.objects.get(kind="policy", object_id=policy.pk)
    assert (row.by_id, row.note, row.until, row.action) == (
        world.user(who).pk,
        "Renewed by phone",
        None,
        "handled",
    )
    assert not any(i.url == url for i in items_for(world.user("president")))
    [event] = effects.audit("renewals.set_aside")
    assert event.actor_id == world.user(who).pk
    assert (event.metadata["action"], event.metadata["kind"]) == ("handled", "policy")
    assert "phone" not in str(event.metadata)


@pytest.mark.scenario("board.actions")
@pytest.mark.parametrize("who", P.BOARD)
def test_b_board_member_snoozes_a_stale_policy_for_90_days(world, as_, b_renewals, who):
    from core.scoping import system_access
    from documents import renewals
    from documents.renewal_models import RenewalSetAside

    policy, _contract = b_renewals
    response = _b_set_aside(as_, who, "policy", policy.pk, policy.ends_on, "snooze", days="90")
    assert response.status_code == 302
    with system_access("persona: snooze"):
        row = RenewalSetAside.objects.get(kind="policy", object_id=policy.pk)
    assert row.until == timezone.localdate() + datetime.timedelta(days=90)
    assert all(r.kind != "policy" for r in renewals.due())
    later = timezone.localdate() + datetime.timedelta(days=91)
    assert any(r.kind == "policy" for r in renewals.due(later))


@pytest.mark.scenario("board.actions", persona="manager")
def test_b_manager_gets_403_setting_a_contract_term_aside(world, as_, effects, b_renewals):
    from documents import renewals
    from documents.renewal_models import RenewalSetAside

    _policy, contract = b_renewals
    term = renewals.current_contract_term(contract)
    effects.mark()
    for action, extra in (("handled", {"note": "Ended"}), ("snooze", {"days": "60"})):
        response = _b_set_aside(
            as_, "manager", "contract", contract.pk, term.deadline, action, **extra
        )
        assert response.status_code == 403, action
    assert _b_count(RenewalSetAside, kind="contract", object_id=contract.pk) == 0
    assert effects.audit("renewals.set_aside") == []


@pytest.mark.scenario("board.actions", persona="director")
def test_b_director_snoozes_a_contract_term_and_the_row_cannot_be_changed(world, as_, b_renewals):
    from core.append_only import AppendOnlyError
    from core.scoping import system_access
    from documents import renewals
    from documents.renewal_models import RenewalSetAside

    _policy, contract = b_renewals
    term = renewals.current_contract_term(contract)
    response = _b_set_aside(
        as_, "director", "contract", contract.pk, term.deadline, "snooze", days="60"
    )
    assert response.status_code == 302
    with system_access("persona: append-only"):
        row = RenewalSetAside.objects.get(kind="contract", object_id=contract.pk)
        assert row.until == timezone.localdate() + datetime.timedelta(days=60)
        with pytest.raises(AppendOnlyError):
            RenewalSetAside.objects.filter(pk=row.pk).update(note="changed")
        with pytest.raises(AppendOnlyError):
            row.delete()
    row.refresh_from_db()
    assert (row.note, row.action) == ("", "snooze")
    assert _b_count(RenewalSetAside, kind="contract", object_id=contract.pk) == 1


B_ACTIONS_REFUSED = [*B_HOMEOWNERS, *B_HOUSEHOLD, "auditor", "sysadmin", "former_owner"]


@pytest.mark.scenario("board.actions")
@pytest.mark.parametrize("who", B_ACTIONS_REFUSED)
def test_b_everyone_else_gets_403_setting_a_renewal_aside_and_on_decisions_waiting(
    world, as_, effects, b_renewals, who
):
    from documents.renewal_models import RenewalSetAside

    policy, _contract = b_renewals
    effects.mark()
    response = _b_set_aside(as_, who, "policy", policy.pk, policy.ends_on, "snooze", days="30")
    assert response.status_code == 403
    assert as_(who).get(reverse("decisions")).status_code == 403
    assert _b_count(RenewalSetAside, kind="policy", object_id=policy.pk) == 0
    assert _b_audited(effects) == []


@pytest.mark.scenario("board.actions")
@pytest.mark.parametrize("who", P.BOARD)
def test_b_board_member_finds_a_written_consent_on_decisions_waiting(world, as_, who):
    sender = "president" if who != "president" else "secretary"
    item = _b_item(world, title="Adopt a pool policy (persona)", who=sender)
    _b_send_for_consent(as_, sender, item)
    response = as_(who).get(reverse("agenda_decisions"))
    assert response.status_code == 302 and response["Location"] == reverse("decisions")
    response = as_(who).get(reverse("decisions"))
    assert response.status_code == 200
    assert "Adopt a pool policy (persona)" in response.content.decode()


@pytest.mark.scenario("board.actions", persona="manager")
def test_b_manager_gets_403_on_decisions_waiting(world, as_, b_consent):
    from governance.models import BoardVote

    response = as_("manager").get(reverse("decisions"))
    assert response.status_code == 403
    assert "Adopt a parking policy" not in response.content.decode()
    assert _b_count(BoardVote, decision__item=b_consent) == 0


def _b_arc_in_review(world):
    """An ARC request in review (scene: the owner files, the manager accepts)."""
    from arc import services as arc

    owner = world.user("sole_owner")
    req = arc.create_request(
        lot=world["sole_owner"].lot,
        title="Rear fence (persona)",
        description="Four foot black aluminum.",
        actor=owner,
    )
    arc.ARC.apply(req, "submit", actor=owner)
    arc.set_affected_lots(req, [world.lots["two_lots_1"]], actor=world.user("manager"))
    return arc.ARC.apply(req, "accept", actor=world.user("manager"))


@pytest.mark.scenario("board.actions", persona="arc_reviewer")
def test_b_arc_reviewer_gets_one_decision_panel_with_the_votes_so_far(world, as_):
    req = _b_arc_in_review(world)
    page = as_("arc_reviewer").get(reverse("arc_detail", args=[req.pk])).content.decode()
    panel = page.split('data-testid="arc-decision-panel"')[1].split("</section>")[0]
    assert 'data-testid="votes-so-far"' in panel and "you have not voted" in panel
    vote = page.split('data-testid="arc-vote-form"')[1].split("</section>")[0]
    assert reverse("arc_decide", args=[req.pk, "decision"]) in vote


@pytest.mark.scenario("board.actions", persona="sole_owner")
def test_b_applicant_sees_no_decision_panel_or_votes(world, as_):
    req = _b_arc_in_review(world)
    page = as_("sole_owner").get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert 'data-testid="arc-decision-panel"' not in page
    assert 'data-testid="vote-tally"' not in page
    req.refresh_from_db()
    assert req.state == "in_review" and not req.decisions.exists()


# --- Nobody signed in: the workspace, Voting and the board actions ------------------------------


@pytest.mark.scenario("board.meeting_workspace")
@pytest.mark.parametrize("who", B_NOT_SIGNED_IN)
def test_b_nobody_signed_in_reaches_the_meeting_workspace(world, as_, who):
    m = _b_meeting(world, days=20)
    assert _b_signed_out(as_(who).get(reverse("meeting_detail", args=[m.pk])))
    assert _b_signed_out(as_(who).post(reverse("meeting_action", args=[m.pk, "notice"])))
    m.refresh_from_db()
    assert m.notice_sent_at is None


@pytest.mark.scenario("governance.voting_page")
@pytest.mark.parametrize("who", B_NOT_SIGNED_IN)
def test_b_nobody_signed_in_reaches_voting_or_creates_a_vote(world, as_, who):
    from governance.models import Vote

    annual = _b_annual(world)
    assert _b_signed_out(as_(who).get(reverse("voting")))
    assert _b_signed_out(as_(who).post(reverse("votes"), _b_vote_form("X (persona)", annual)))
    assert _b_count(Vote, title="X (persona)") == 0


@pytest.mark.scenario("board.actions")
@pytest.mark.parametrize("who", B_NOT_SIGNED_IN)
def test_b_nobody_signed_in_sets_a_renewal_aside_or_sees_decisions(world, as_, b_renewals, who):
    from documents.renewal_models import RenewalSetAside

    policy, _contract = b_renewals
    response = _b_set_aside(as_, who, "policy", policy.pk, policy.ends_on, "snooze", days="30")
    assert _b_signed_out(response)
    assert _b_signed_out(as_(who).get(reverse("decisions")))
    assert _b_count(RenewalSetAside, kind="policy", object_id=policy.pk) == 0


# --- board.agenda: one confirmation for several decisions (core/batch_decisions.py) ------------
# Since D168 (owner, 2026-12-01) the batch asks for no fresh check: it records whether one was
# there on each vote. The catalogue's "one fresh check ... the window expiring and asking again"
# predates D168; the scenarios walk today's rule (see the notes).


@pytest.fixture
def b_three_consents(world, as_):
    """Three policies the president sent for written consent through their pages."""
    from governance import agenda

    out = []
    for n in range(3):
        item = _b_item(world, title=f"Adopt policy {n} (persona)")
        assert _b_send_for_consent(as_, "president", item).status_code == 302
        out.append(agenda._open_consent(item))
    return out


def _b_batch_choices(decisions):
    return {
        f"choice_{decisions[0].pk}": "approve",
        f"choice_{decisions[1].pk}": "object",
        f"note_{decisions[1].pk}": "Too costly (persona)",
        f"choice_{decisions[2].pk}": "skip",
    }


@pytest.mark.scenario("board.agenda")
@pytest.mark.parametrize("who", ["treasurer", "secretary", "director"])
def test_b_board_member_approves_one_objects_to_one_and_skips_one_in_one_confirmation(
    world, as_, effects, b_three_consents, who
):
    from core.scoping import system_access
    from governance import agenda
    from governance.models import BoardVote

    d = b_three_consents
    c = as_(who)
    page = c.get(reverse("decisions")).content.decode()
    assert page.count('value="skip" checked') == 3  # nothing chosen by default
    response = c.post(reverse("decisions"), {"action": "review", **_b_batch_choices(d)})
    assert response.status_code == 302
    summary = c.get(response["Location"]).content.decode()
    assert "You are approving 1 and objecting to 1." in summary
    assert _b_count(BoardVote, person=world[who].person) == 0  # nothing until confirmed
    effects.mark()
    confirm = {"action": "confirm", "reviewed_list": c.session["decisions_batch"]["id"]}
    assert c.post(reverse("decisions"), confirm).status_code == 302
    with system_access("persona: votes"):
        votes = {
            v.decision_id: v
            for v in BoardVote.objects.unscoped("test").filter(person=world[who].person)
        }
    assert set(votes) == {d[0].pk, d[1].pk}
    assert (votes[d[0].pk].choice, votes[d[1].pk].choice) == ("approve", "object")
    assert votes[d[1].pk].note == "Too costly (persona)"
    signed = effects.audit("agenda.vote_signed")
    assert len(signed) == 2 and {e.actor_id for e in signed} == {world.user(who).pk}
    assert len(effects.audit("decisions.batch_submitted")) == 1
    assert "Too costly" not in str([e.metadata for e in effects.audit()])
    assert [x.pk for x in agenda.awaiting_signature(world.user(who))] == [d[2].pk]


@pytest.mark.scenario("board.agenda", persona="secretary")
def test_b_secretary_submitting_no_choice_records_nothing(world, as_, effects, b_three_consents):
    from governance.models import BoardVote

    c = as_("secretary")
    effects.mark()
    assert c.post(reverse("decisions"), {"action": "review"}).status_code == 200
    all_skip = {f"choice_{x.pk}": "skip" for x in b_three_consents}
    response = c.post(reverse("decisions"), {"action": "review", **all_skip})
    assert "nothing is approved by default" in response.content.decode()
    assert _b_count(BoardVote, person=world["secretary"].person) == 0
    assert effects.audit("agenda.vote_signed") == []


@pytest.mark.scenario("board.agenda")
@pytest.mark.parametrize("who", ["manager", "auditor", "sole_owner", "committee_chair"])
def test_b_others_get_403_submitting_decisions(world, as_, effects, b_three_consents, who):
    from governance.models import BoardVote

    c = as_(who)
    effects.mark()
    choices = {f"choice_{x.pk}": "approve" for x in b_three_consents}
    assert c.post(reverse("decisions"), {"action": "review", **choices}).status_code == 403
    assert c.post(reverse("decisions"), {"action": "confirm"}).status_code == 403
    assert _b_count(BoardVote, decision__in=b_three_consents) == 0
    assert _b_audited(effects) == []


# The fresh check's age is a session state, not a setting: a local case.
@pytest.mark.scenario("board.agenda", persona="director")
@pytest.mark.parametrize("fresh", [True, False])
def test_b_variant_a_batch_records_whether_a_fresh_check_was_there(
    world, as_, b_three_consents, fresh
):
    from core import fresh_mfa
    from core.scoping import system_access
    from governance.models import BoardVote

    c = as_("director")
    if not fresh:
        session = c.session
        session[fresh_mfa.SESSION_KEY] = []  # the sign-in's check is long past
        session.save()
    choices = {f"choice_{x.pk}": "approve" for x in b_three_consents}
    c.post(reverse("decisions"), {"action": "review", **choices})
    response = c.post(
        reverse("decisions"),
        {"action": "confirm", "reviewed_list": c.session["decisions_batch"]["id"]},
    )
    assert "reauthenticate" not in response["Location"]  # D168: never asked again
    with system_access("persona: votes"):
        flags = set(
            BoardVote.objects.unscoped("test")
            .filter(person=world["director"].person)
            .values_list("fresh_check", flat=True)
        )
    assert _b_count(BoardVote, person=world["director"].person) == 3
    assert flags == {fresh}


# --- board.agenda: the budget and the reserve plan through Send for board approval ---------------

B_FY = 2031  # a fiscal year no other scene uses


def _b_budget(world):
    """A balanced budget the treasurer prepared (scene: the finance area walks the budget pages)."""
    from ledger import budget_versions
    from ledger import services as ledger

    treasurer = world.user("treasurer")
    budget = ledger.create_budget(fiscal_year=B_FY, actor=treasurer)
    ledger.add_line(
        budget,
        kind="income",
        name="Assessments",
        annual_cents=1_000_000,
        income_source="assessments",
        actor=treasurer,
    )
    # Owner 2026-12-15: the draft is modeled on a proposed monthly amount,
    # here the one that collects the typed $10,000 a year.
    from ledger.tests.budget_helpers import propose_collecting

    propose_collecting(budget, 1_000_000, actor=treasurer)
    budget_versions.ensure_balanced(budget, actor=treasurer)
    return budget


def _b_source_item(source_key):
    """The item an area put on the board agenda (it appears when the board opens the agenda)."""
    from core.scoping import system_access
    from governance import agenda
    from governance.models import AgendaItem

    agenda.sync_sources()
    with system_access("persona: source item"):
        return AgendaItem.objects.get(source_key=source_key, state="proposed")


def _b_sign_with_the_worker(as_, effects, item, members=P.BOARD):
    """Each member signs on the page; what the adoption queues for the worker runs as the
    worker would once the request commits (as the unit suite's background_worker)."""

    from core import background

    with mock.patch("core.background._defer", side_effect=background.execute):
        for k in members:
            _b_sign(as_, k, item)
        effects.flush()


@pytest.mark.scenario("board.agenda", persona="secretary")
def test_b_secretary_records_the_budget_adopted_at_the_meeting_with_one_objection(world, as_):
    from governance import agenda

    budget = _b_budget(world)
    meeting = _b_meeting(world, started=True)
    item = _b_source_item("budget")
    response = as_("secretary").post(
        reverse("agenda_item", args=[item.pk]),
        {"action": "send", "path": "meeting", "meeting": meeting.pk},
    )
    assert response.status_code == 302
    eligible, _excluded = agenda.voters(item)
    data = {"action": "record_votes", "people": [p.pk for p in eligible]}
    data.update({f"vote_{p.pk}": "approve" for p in eligible})
    data[f"vote_{world['director'].person.pk}"] = "object"
    as_("secretary").post(reverse("agenda_item", args=[item.pk]), data)
    item.refresh_from_db()
    budget.refresh_from_db()
    assert item.state == "recorded" and budget.status == "adopted"
    assert (item.resolution.votes_for, item.resolution.votes_against) == (3, 1)
    assert item.resolution.meeting_id == meeting.pk
    row = next(r for r in agenda.minutes_draft(meeting)["public"] if r["item"].pk == item.pk)
    assert row["decision"]["resolution"]["number"] == item.resolution.number


@pytest.mark.scenario("board.agenda", persona="president")
def test_b_board_applies_the_reserve_plan_by_written_consent(world, as_, effects):
    from core import features
    from core.policy import SYSTEM
    from ledger import reserve_plan

    features.set_feature("reserves", True, actor=SYSTEM)
    reserve_plan.save_component(  # scene: the treasurer's reserve study
        name="Pond liner (persona)",
        category="stormwater",
        replacement_cost_cents=4_500_000,
        useful_life_years=20,
        remaining_life_years=3,
        actor=world.user("treasurer"),
    )
    before = reserve_plan.latest_snapshot()
    item = _b_source_item("reserve_plan")
    _b_send_for_consent(as_, "president", item)
    _b_sign_with_the_worker(as_, effects, item)
    item.refresh_from_db()
    assert item.state == "recorded" and item.resolution is not None
    after = reserve_plan.latest_snapshot()
    assert after is not None and after != before
    from core.scoping import system_access
    from governance import agenda
    from governance.models import AgendaItem

    agenda.sync_sources()
    with system_access("persona: no new item"):
        assert not AgendaItem.objects.filter(source_key="reserve_plan", state="proposed").exists()


# --- board.agenda: the governance calendar and the consent reminder (dates passed in) -----------

B_TODAY = datetime.date(2026, 11, 29)  # FY2027 starts Jan 1: adoption due Dec 2


@pytest.mark.scenario("board.agenda", persona="president")
def test_b_governance_calendar_adds_the_budget_adoption_once_per_cycle(world, as_):
    from core.append_only import AppendOnlyError
    from core.scoping import system_access
    from governance import govcal
    from governance.models import AgendaItem, GovernanceTopicCycle

    assert govcal.sync(B_TODAY) >= 1  # the daily job, run for a given day
    with system_access("persona: govcal"):
        item = AgendaItem.objects.get(source_key="govcal:budget_adoption")
    assert item.due_on == datetime.date(2026, 12, 2) and "FY2027" in item.title
    assert "5302" in item.description  # the statute the topic cites
    assert govcal.sync(B_TODAY) == 0
    assert _b_count(GovernanceTopicCycle, topic="budget_adoption") == 1
    with (
        system_access("persona: append-only"),
        pytest.raises((AppendOnlyError, PermissionError)),
    ):
        GovernanceTopicCycle.objects.first().delete()
    page = as_("president").get(reverse("agenda_item", args=[item.pk])).content.decode()
    assert "FY2027" in page
    assert as_("sole_owner").get(reverse("agenda_item", args=[item.pk])).status_code == 404


@pytest.mark.scenario("board.agenda", persona="president")
def test_b_members_who_have_not_signed_are_reminded_two_days_before_the_deadline_once(
    world, as_, effects
):
    from core.my_items import items_for
    from governance import agenda

    item = _b_item(world, title="Adopt a sign-in policy (persona)")
    _b_send_for_consent(as_, "president", item)
    decision = agenda._open_consent(item)
    _b_sign(as_, "president", item)
    effects.mark()
    assert agenda.send_reminders(decision.closes_at - datetime.timedelta(days=6)) == 0
    assert agenda.send_reminders(decision.closes_at - datetime.timedelta(days=1)) == 1
    reminded = sorted(a for m in effects.emails for a in m.to)
    assert reminded == sorted(world[k].email for k in ("treasurer", "secretary", "director"))
    for m in effects.emails:
        assert "Adopt a sign-in policy (persona)" in m.subject
        assert "1 approved and 0 objected" in m.body
        assert f"/board/agenda/{item.pk}/" in m.body
    assert agenda.send_reminders(decision.closes_at - datetime.timedelta(hours=12)) == 0
    titles = lambda k: [(i.area, i.title) for i in items_for(world.user(k))]  # noqa: E731
    assert ("Board agenda", "Adopt a sign-in policy (persona)") in titles("secretary")
    assert ("Board agenda", "Adopt a sign-in policy (persona)") not in titles("president")


# --- board.agenda: setup-mode written consents on a test system (D112 addendum) ----------------


@pytest.fixture
def b_seat_without_login(world):
    """A fifth board member seated today with no portal login (the owner without a login:
    an invited member who has not signed up). Scene, as the board's own page records it."""
    from community import services as community
    from community.models import SeatType
    from core.policy import SYSTEM

    community.record_board_seat(
        person=world["sole_no_login"].person,
        seat_type=SeatType.OWNER_ELECTED,
        term_start=timezone.localdate(),
        actor=SYSTEM,
    )
    return world["sole_no_login"].person


# --- Settings variants (matrix.VARIANTS, set by the `variant` fixture as the president) ---------
# Local cases elsewhere in this file walk what the mechanism cannot express, each with a comment:
# quorum by check-ins, the age of the fresh check, a vote rule's citation, the deployment stage.


@pytest.mark.scenario("board.agenda", persona="director")
@variants.cases("board.agenda", group=0)
def test_b_variant_one_objection_lapses_a_unanimous_consent_and_passes_a_majority_one(
    world, as_, effects, variant
):
    from core.scoping import system_access
    from governance.models import BoardDecisionResult

    majority = variant["rule:board.action_without_meeting"] == "majority"
    _b_meeting(world)  # where a lapsed consent goes
    item = _b_item(world)
    _b_send_for_consent(as_, "president", item)
    _b_sign(as_, "director", item, "object")
    for k in ("president", "treasurer", "secretary"):
        _b_sign(as_, k, item)
    item.refresh_from_db()
    with system_access("persona: result"):
        result = BoardDecisionResult.objects.get(decision__item=item)
    if majority:
        assert (result.outcome, result.approvals, result.objections) == ("adopted", 3, 1)
        assert item.state == "recorded" and "Majority written consent" in item.resolution.citation
    else:
        assert result.outcome == "lapsed"
        assert item.state == "sent" and item.resolution_id is None


@pytest.mark.scenario("board.agenda", persona="president")
@variants.cases("board.agenda", group=1)
def test_b_variant_a_written_consent_stays_open_for_the_consent_days_rule(world, as_, variant):
    from governance import agenda

    days = int(variant["rule:board.consent_days"])
    item = _b_item(world)
    before = timezone.now()
    _b_send_for_consent(as_, "president", item)
    decision = agenda._open_consent(item)
    open_for = decision.closes_at - before
    low, high = datetime.timedelta(days=days - 1), datetime.timedelta(days=days + 1)
    assert low < open_for <= high


@pytest.mark.scenario("board.agenda", persona="president")
@variants.cases("board.agenda", group=2)
def test_b_variant_open_meeting_items_are_never_sent_for_written_consent(
    world, as_, effects, variant
):
    from governance.models import BoardDecision

    kinds = set(variant["rule:board.open_meeting_items"].split(","))
    policy = _b_item(world)
    _b_budget(world)
    budget = _b_source_item("budget")
    page = as_("president").get(reverse("agenda_item", args=[budget.pk])).content.decode()
    assert ('data-testid="open-meeting-only"' in page) is ("budget" in kinds)
    for item, kind in ((policy, "policy"), (budget, "budget")):
        _b_send_for_consent(as_, "president", item)
        sent = _b_count(BoardDecision, item=item, path="consent")
        assert sent == (0 if kind in kinds else 1), kind
    if "policy" in kinds:  # refused: a meeting is still offered
        meeting = _b_meeting(world)
        as_("president").post(
            reverse("agenda_item", args=[policy.pk]),
            {"action": "send", "path": "meeting", "meeting": meeting.pk},
        )
        policy.refresh_from_db()
        assert policy.meeting_id == meeting.pk


@pytest.mark.scenario("board.agenda", persona="treasurer")
@variants.cases("board.agenda", group=2, where={"rule:board.open_meeting_items": ("none",)})
def test_b_board_adopts_the_budget_by_written_consent_and_the_owners_notice_waits_for_approval(
    world, as_, effects, variant
):
    from comms import owner_comms
    from ledger import services as ledger

    budget = _b_budget(world)
    item = _b_source_item("budget")
    assert f"Adopt the FY{B_FY} budget" in item.title and "income $10,00" in item.motion_text
    assert "monthly assessment at" in item.motion_text  # proposed with the budget (2026-12-15)
    _b_send_for_consent(as_, "treasurer", item)
    effects.mark()
    _b_sign_with_the_worker(as_, effects, item)
    item.refresh_from_db()
    budget.refresh_from_db()
    assert item.state == "recorded" and budget.status == "adopted"
    assert item.resolution.votes_for == 4
    assert "Unanimous written consent" in item.resolution.citation
    # 0.83.0: the adopted-budget notice is drafted; nothing reaches owners until approved.
    status = ledger.budget_notice_status(budget, "adopted")
    assert status["state"] == "waiting"
    assert [m for k in P.EMAIL_OWNERS if k not in P.BOARD for m in effects.emailed(k)] == []
    comm = status["communication"]
    # The manager reads the notice but never approves it.
    assert _b_approve(as_, "manager", comm).status_code == 403
    assert owner_comms.status(comm).state == owner_comms.WAITING
    approver = next(k for k in ("secretary", "treasurer") if world.user(k).pk != comm.drafted_by_id)
    assert _b_approve(as_, approver, comm).status_code == 302
    assert owner_comms.status(comm).state == owner_comms.SENT
    owner_comms.deliver_now(comm)
    for key in P.EMAIL_OWNERS:
        [mail] = [m for m in effects.emailed(key) if m.body.startswith(comm.body)]
        assert str(B_FY) in mail.subject, key
    for key in P.PAPER_OWNERS:
        assert effects.letters_for(key), key


@pytest.mark.scenario("board.agenda", persona="president")
@variants.cases("board.agenda", group=3)
def test_b_variant_a_lead_time_of_0_switches_a_governance_topic_off(world, variant):
    from governance import govcal
    from governance.models import AgendaItem

    on = variant["rule:govcal.budget_adoption_days"] != "0"
    govcal.sync(B_TODAY)  # the daily job, run for a given day
    assert _b_count(AgendaItem, source_key="govcal:budget_adoption") == (1 if on else 0)


@pytest.mark.scenario("board.agenda", persona="president")
@variants.cases("board.agenda", group=4)
def test_b_variant_setup_mode_consent_is_signed_by_the_members_with_a_login(
    world, as_, effects, settings, b_seat_without_login, variant
):
    from governance import agenda

    on = variant["setup_mode"] == "on"
    settings.SEED_DEMO_ALLOWED = True  # a test system (local stage)
    settings.DEPLOYMENT_STAGE = "local"
    item = _b_item(world, title="Adopt a pond policy (persona)")
    effects.mark()
    _b_send_for_consent(as_, "president", item)
    decision = agenda._open_consent(item)
    [sent] = effects.audit("agenda.sent")
    if on:
        assert decision.setup_seated == 5 and len(decision.eligible) == 4
        assert b_seat_without_login.pk not in decision.eligible
        assert sent.metadata["setup_mode"] is True and sent.metadata["seated"] == 5
    else:
        assert decision.setup_seated == 0 and b_seat_without_login.pk in decision.eligible
    for k in P.BOARD:
        _b_sign(as_, k, item)
    item.refresh_from_db()
    if on:
        assert item.state == "recorded"
        assert "in initial setup mode on a test system" in item.resolution.citation
        assert "(4 of 5 seated)" in item.resolution.citation
    else:  # every seated member signs: the one without a login has not
        assert item.state == "voting" and item.resolution_id is None


@pytest.mark.scenario("board.agenda", persona="president")
def test_b_production_setup_mode_still_needs_every_seated_member(
    world, as_, settings, b_seat_without_login
):
    """The deployment stage is not a matrix setting (local case): on production, setup mode
    changes nothing for written consents."""
    from core import setup_mode
    from governance import agenda

    for k in P.BOARD:
        as_(k)  # signed in before the stage changes
    settings.SEED_DEMO_ALLOWED = False
    settings.DEPLOYMENT_STAGE = "production"
    setup_mode.start(reason="fresh install (persona)")
    item = _b_item(world, title="Adopt a pond policy (persona)")
    _b_send_for_consent(as_, "president", item)
    decision = agenda._open_consent(item)
    assert decision.setup_seated == 0 and b_seat_without_login.pk in decision.eligible
    for k in P.BOARD:
        _b_sign(as_, k, item)
    item.refresh_from_db()
    assert item.state == "voting" and item.resolution_id is None


@pytest.mark.scenario("board.meeting_workspace", persona="secretary")
@variants.cases("board.meeting_workspace", group=0)
def test_b_variant_the_security_level_sets_how_many_board_members_approve_a_notice(
    world, as_, effects, variant
):
    from comms import owner_comms

    approvals = 2 if variant["security_level"] == "high" else 1
    m = _b_meeting(world, days=20)
    comm = _b_draft_notice(as_, "manager", m)
    effects.mark()
    _b_approve(as_, "secretary", comm)
    st = owner_comms.status(comm)
    assert st.need == approvals
    if approvals == 2:
        assert st.state == owner_comms.WAITING and effects.mailings == []
        _b_approve(as_, "secretary", comm)  # the same member twice counts once
        assert owner_comms.status(comm).state == owner_comms.WAITING
        _b_approve(as_, "director", comm)
    assert owner_comms.status(comm).state == owner_comms.SENT
    complete = [e.metadata["complete"] for e in effects.audit("owner_comm.approved")]
    assert complete == [False] * (approvals - 1) + [True]


@pytest.mark.scenario("board.meeting_workspace", persona="president")
@variants.cases("board.meeting_workspace", group=1)
def test_b_variant_the_notice_step_shows_the_notice_days_rule_and_its_citation(world, as_, variant):
    days = variant["rule:meeting.owner_notice_days"]
    m = _b_meeting(world, days=30)
    html = as_("president").get(reverse("meeting_detail", args=[m.pk])).content.decode()
    assert f"Owners must get notice at least {days} days before the meeting" in html
    assert "Persona suite variant (fictional)" in html  # the rule's citation


@pytest.mark.scenario("board.meeting_workspace", persona="sole_owner")
@variants.cases("board.meeting_workspace", group=2, target="sole_owner")
def test_b_variant_the_notice_follows_the_owners_email_or_paper_choice(
    world, as_, effects, variant
):
    from comms import owner_comms

    by_email = variant["delivery"] == "email"
    m = _b_meeting(world, days=20)
    comm = _b_draft_notice(as_, "president", m)
    _b_approve(as_, "secretary", comm)
    owner_comms.deliver_now(comm)
    assert len(effects.emailed("sole_owner")) == (1 if by_email else 0)
    assert bool(effects.letters_for("sole_owner")) is not by_email


@pytest.mark.scenario("board.meeting_workspace", persona="secretary")
@variants.cases("board.meeting_workspace", group=3)
def test_b_variant_the_pre_launch_mail_hold_keeps_the_notice_from_owners(
    world, as_, effects, variant
):
    from comms import owner_comms
    from comms.models import HeldMessage

    held = variant["mail_hold"] == "held"
    m = _b_meeting(world, days=20)
    comm = _b_draft_notice(as_, "president", m)
    _b_approve(as_, "secretary", comm)
    held_before = _b_count(HeldMessage)
    owner_comms.deliver_now(comm)  # the worker's run, where the hold applies
    owners = [k for k in P.EMAIL_OWNERS if k not in P.BOARD]
    owner_mail = [m for k in owners for m in effects.emailed(k)]
    for k in P.BOARD:  # board members are never held
        assert len(effects.emailed(k)) == 1, k
    if held:
        assert owner_mail == [] and _b_count(HeldMessage) > held_before
    else:
        assert len(owner_mail) == len(owners) and _b_count(HeldMessage) == held_before


@pytest.mark.scenario("governance.voting_page", persona="president")
@variants.cases("governance.voting_page")
def test_b_variant_a_switched_off_voting_feature_takes_its_address_away(
    world, as_, effects, variant
):
    from governance.models import AgendaItem, Election, Survey, Vote

    [(name, value)] = variant.state.items()
    feature, on = name.split(":", 1)[1], value == "on"
    annual = _b_annual(world)
    today = timezone.localdate()
    c = as_("president")
    effects.mark()
    if feature == "consents":
        data = {"title": "Consent (persona)", "text": "Resolved, a fence policy."}
        response = c.post(reverse("consents"), data)
        assert response.status_code == (302 if on else 404)
        assert _b_count(AgendaItem, title="Consent (persona)") == (1 if on else 0)
        return
    data, model = {
        "votes": (_b_vote_form("Feature (persona)", annual), Vote),
        "elections": (
            {
                "title": "Feature (persona)",
                "seats": 2,
                "term_years": 2,
                "meeting": annual.pk,
                "nominations_close_at": (
                    timezone.localtime() + datetime.timedelta(days=3)
                ).strftime("%Y-%m-%dT%H:%M"),
            },
            Election,
        ),
        "surveys": (
            {
                "title": "Feature (persona)",
                "audience": "owners",
                "opens_on": today.isoformat(),
                "closes_on": (today + datetime.timedelta(days=14)).isoformat(),
            },
            Survey,
        ),
    }[feature]
    response = c.post(reverse(feature), data)
    assert response.status_code == (302 if on else 404)
    assert _b_count(model, title="Feature (persona)") == (1 if on else 0)
    if not on:
        assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("board.actions", persona="president")
@variants.cases("board.actions")
def test_b_variant_renewals_switched_off_take_the_set_aside_address_away(
    world, as_, b_renewals, variant
):
    from documents.renewal_models import RenewalSetAside

    on = variant.on("feature:renewals")
    policy, _contract = b_renewals
    response = _b_set_aside(
        as_, "president", "policy", policy.pk, policy.ends_on, "snooze", days="30"
    )
    assert response.status_code == (302 if on else 404)
    assert _b_count(RenewalSetAside, kind="policy", object_id=policy.pk) == (1 if on else 0)


# ==============================================================================================
# Part C: e-signatures and the seal, signing capacity (D142), the Annual Board Letter workflow, governing documents
# ==============================================================================================


# People who reach no page signed in: no login at all, or the signed-out visitor.
C_NO_SESSION = tuple(k for k in P.KEYS if k not in P.LOGINS)
# Logins with a second factor that hold no board seat.
C_SIGNED_NOT_BOARD = tuple(k for k in P.LOGINS if k not in P.BOARD and k != "unenrolled")
# Refused before any page: no session, or a login that never enrolled a second factor.
C_SENT_AWAY = (*C_NO_SESSION, "unenrolled")
C_SIGN_IN = "/accounts/login/"
C_SETUP_EXPIRED = "/account/setup-expired/"


def _c_name(world, key) -> str:
    return world[key].person.display_name


def _c_pdf(name="policy.pdf", text="Board policy (persona)", pages=2):
    from core import pdf as portal_pdf

    paragraphs = []
    for n in range(pages):
        if n:
            paragraphs.append(("pagebreak", ""))
        paragraphs.append(("heading", f"{text} page {n + 1}"))
        paragraphs.append(("normal", "Fictional text for the persona suite."))
    return SimpleUploadedFile(
        name, portal_pdf.render(paragraphs, title=text), content_type="application/pdf"
    )


def _c_texts(data: bytes) -> list[str]:
    from pypdf import PdfReader

    return [p.extract_text() for p in PdfReader(io.BytesIO(data)).pages]


def _c_flat(text: str) -> str:
    return " ".join(text.split())


def _c_rows(model, **filters) -> list:
    """Rows of ``model`` read outside any persona's scope (assertions only)."""
    from core.scoping import system_access

    with system_access("persona scenario"):
        return list(model._default_manager.filter(**filters).order_by("pk"))


def _c_sent_away(world, client_factory, key, method, url, data=None):
    """A persona without a signed-in session asks for ``url`` once: they are
    sent to sign in (the unenrolled login to its expired invitation)."""
    client = client_factory()
    if key == "unenrolled":
        P.sign_in(client, world[key])
    response = getattr(client, method)(url, data or {})
    assert response.status_code == 302, (key, response.status_code)
    expected = C_SETUP_EXPIRED if key == "unenrolled" else C_SIGN_IN
    assert response["Location"].startswith(expected), (key, response["Location"])


# =============================================================================================
# Electronic signatures (esign.yaml)
# =============================================================================================


@pytest.fixture
def c_esign_on(world):
    """The e-signature switch on (the community's setting, as SYSTEM)."""
    from core import features
    from core.policy import SYSTEM

    features.set_feature("esign", True, actor=SYSTEM)


@pytest.fixture
def c_library_doc(world, c_esign_on):
    """Set-up: a board-only PDF in the library (through the documents service)."""
    from documents import services as documents

    return documents.create_document(
        title="Code of conduct (persona)",
        category="policies",
        visibility="board",
        file=_c_pdf(),
        actor=world.user("president"),
    )


def _c_send(world, sender, doc, signers=(), **kw):
    """Set-up: an envelope sent through the e-signature service."""
    from documents import esign

    return esign.send(
        actor=world.user(sender),
        title=kw.pop("title", "Code of conduct 2027 (persona)"),
        kind=kw.pop("kind", "conduct"),
        lines=kw.pop("lines", None) or [("person", world[k].person.pk) for k in signers],
        document=doc,
        **kw,
    )


@pytest.fixture
def c_to_treasurer(world, c_library_doc):
    """An envelope the president sent to the treasurer alone."""
    return _c_send(world, "president", c_library_doc, ["treasurer"])


@pytest.fixture
def c_committee_envelope(world, c_library_doc):
    """A charter sent to the landscaping committee (both members have logins)."""
    return _c_send(
        world,
        "president",
        c_library_doc,
        title="Committee charter (persona)",
        kind="policy",
        lines=[("committee", world.committees["landscaping"].pk)],
    )


def _c_slot(envelope, user):
    from documents.models import SignerSlot

    [slot] = _c_rows(SignerSlot, envelope=envelope, user=user, replaced_by__isnull=True)
    return slot


def _c_sign_data(world, key, envelope, **override):
    return {
        "action": "sign",
        "consent": "on",
        "typed_name": _c_name(world, key),
        "fingerprint": envelope.original_sha256,
        **override,
    }


def _c_sign(client, world, key, envelope, **override):
    slot = _c_slot(envelope, world.user(key))
    return client.post(
        reverse("signature_sign", args=[slot.pk]), _c_sign_data(world, key, envelope, **override)
    )


def _c_signed(envelope):
    """The signed document's record and its bytes."""
    from core.scoping import system_access
    from documents.models import SignedDocument

    with system_access("persona signed"):
        signed = SignedDocument.objects.get(envelope=envelope)
        with signed.version.file.open("rb") as fh:
            return signed, fh.read()


def _c_events(envelope, kind):
    from documents.models import SignatureEvent

    return _c_rows(SignatureEvent, envelope=envelope, kind=kind)


def _c_status(envelope):
    from documents import esign

    return esign.state(envelope).status


def _c_send_form(world, doc, signer="treasurer"):
    return {
        "title": "Code of conduct 2027 (persona)",
        "kind": "conduct",
        "document": doc.pk,
        "category": "minutes",
        "order": "any",
        "signer_1": f"person:{world[signer].person.pk}",
    }


# --- Sending ----------------------------------------------------------------------------------


@pytest.mark.scenario("esign.envelope")
@pytest.mark.parametrize("who", P.BOARD)
def test_c_a_board_member_sends_a_library_pdf_and_only_the_signers_are_emailed(
    world, as_, effects, c_library_doc, who
):
    from documents.models import SignatureEnvelope

    signers = [k for k in P.BOARD if k != who][:2]
    form = _c_send_form(world, c_library_doc, signers[0])
    form["signer_2"] = f"person:{world[signers[1]].person.pk}"
    effects.mark()
    response = as_(who).post(reverse("signature_new"), form)
    [envelope] = _c_rows(SignatureEnvelope)
    assert response.status_code == 302
    assert response["Location"] == reverse("signature_detail", args=[envelope.pk])
    assert (envelope.title, envelope.kind) == ("Code of conduct 2027 (persona)", "conduct")
    assert envelope.original_sha256 == c_library_doc.current_version.sha256
    assert envelope.original_pages == 2
    for key in signers:
        [message] = effects.emailed(key)
        assert message.subject.startswith("[Board] ")
        assert envelope.title in message.subject and envelope.ref in message.subject
        assert reverse("signature_sign", args=[_c_slot(envelope, world.user(key)).pk]) in (
            message.body
        )
    assert len(effects.emails) == 2, "only the two signers are emailed"
    [sent] = effects.audit("esign.sent")
    assert sent.actor_id == world.user(who).pk
    assert envelope.title not in json.dumps(sent.metadata)


@pytest.mark.scenario("esign.envelope")
@pytest.mark.parametrize("who", C_SIGNED_NOT_BOARD)
def test_c_a_login_off_the_board_gets_404_on_every_board_signature_page_and_sends_nothing(
    world, as_, effects, c_to_treasurer, c_library_doc, who
):
    from documents.models import SignatureEnvelope

    client = as_(who)
    effects.mark()
    for url in (
        reverse("signatures"),
        reverse("signature_new"),
        reverse("signature_detail", args=[c_to_treasurer.pk]),
        reverse("signature_original", args=[c_to_treasurer.pk]),
    ):
        assert client.get(url).status_code == 404, (who, url)
    response = client.post(reverse("signature_new"), _c_send_form(world, c_library_doc))
    assert response.status_code == 404
    placed = _c_send_form(world, c_library_doc) | {"spot_preset": "place"}
    assert client.post(reverse("signature_new"), placed).status_code == 404
    response = client.post(
        reverse("signature_action", args=[c_to_treasurer.pk]),
        {"action": "cancel", "reason": "Persona"},
    )
    assert response.status_code == 404
    assert [e.pk for e in _c_rows(SignatureEnvelope)] == [c_to_treasurer.pk]
    assert _c_status(c_to_treasurer) == "open"
    assert effects.emails == [] and effects.audit("esign.sent") == []
    assert effects.audit("esign.cancelled") == []


@pytest.mark.scenario("esign.envelope")
@pytest.mark.parametrize("who", P.BOARD)
def test_c_a_board_member_places_a_signature_on_the_page_before_anyone_is_asked(
    world, as_, effects, c_library_doc, who
):
    """D-ESIGN-PLACE: nobody is emailed until Send; the slot has the place clicked."""
    from documents.models import SignatureEnvelope, SigningDraft

    signer = next(k for k in P.BOARD if k != who)
    client = as_(who)
    effects.mark()
    response = client.post(
        reverse("signature_new"),
        _c_send_form(world, c_library_doc, signer) | {"spot_preset": "place"},
    )
    draft = SigningDraft.objects.get(created_by=world.user(who))
    url = reverse("signature_place", args=[draft.pk])
    assert response["Location"] == url
    assert _c_rows(SignatureEnvelope) == [] and effects.emails == []
    assert as_(signer).get(url).status_code == 404, "a draft is its sender's alone"
    client = as_(who)
    where = [{"person": world[signer].person.pk, "page": 2, "x": 0.5, "y": 0.5}]
    response = client.post(
        url,
        {"action": "send", "places": json.dumps(where), "seen": client.get(url).context["seen"]},
    )
    [envelope] = _c_rows(SignatureEnvelope)
    assert response["Location"] == reverse("signature_detail", args=[envelope.pk])
    assert _c_slot(envelope, world.user(signer)).spot[:3] == (2, 306.0, 396.0)
    [message] = effects.emailed(signer)
    assert envelope.title in message.subject
    assert len(effects.emails) == 1
    [sent] = effects.audit("esign.sent")
    assert sent.metadata["spots"] == 1
    assert not SigningDraft.objects.filter(pk=draft.pk).exists()


@pytest.mark.scenario("esign.envelope")
@pytest.mark.parametrize("who", C_SENT_AWAY)
def test_c_a_visitor_without_a_signed_in_session_is_sent_away_from_the_send_page(
    world, client_factory, effects, c_library_doc, who
):
    from documents.models import SignatureEnvelope

    effects.mark()
    _c_sent_away(
        world,
        client_factory,
        who,
        "post",
        reverse("signature_new"),
        _c_send_form(world, c_library_doc),
    )
    assert _c_rows(SignatureEnvelope) == [] and effects.emails == []


# --- Signing ----------------------------------------------------------------------------------


@pytest.mark.scenario("esign.envelope")
@pytest.mark.parametrize("who", P.BOARD)
def test_c_a_board_member_signs_their_own_slot_and_the_signature_is_recorded(
    world, as_, effects, c_library_doc, who
):
    from core.my_items import items_for
    from documents.models import EventKind

    sender = "secretary" if who != "secretary" else "president"
    other = "director" if who != "director" else "treasurer"
    envelope = _c_send(world, sender, c_library_doc, [who, other])
    assert f"Sign: {envelope.title}" in [i.title for i in items_for(world.user(who))]
    effects.mark()
    slot = _c_slot(envelope, world.user(who))
    response = _c_sign(as_(who), world, who, envelope)
    assert response.status_code == 302
    assert response["Location"] == reverse("signature_sign", args=[slot.pk])
    [event] = _c_events(envelope, EventKind.SIGNED)
    assert (event.slot_id, event.typed_name) == (slot.pk, _c_name(world, who))
    assert event.method == "authenticator"  # the persona's sign-in app code is fresh
    assert event.original_sha256 == envelope.original_sha256
    [audited] = effects.audit("esign.signed")
    assert audited.actor_id == world.user(who).pk
    assert set(audited.metadata) <= {"envelope_id", "slot_id", "method", "picture"}
    assert _c_status(envelope) == "open", "the other signer has not signed yet"
    assert f"Sign: {envelope.title}" not in [i.title for i in items_for(world.user(who))]


@pytest.mark.scenario("esign.envelope")
@pytest.mark.parametrize("who", ["committee_chair", "committee_member"])
def test_c_a_committee_member_signs_their_own_slot_of_a_committee_envelope(
    world, as_, effects, c_committee_envelope, who
):
    from documents.models import EventKind

    assert (
        as_(who).get(reverse("signature_detail", args=[c_committee_envelope.pk])).status_code == 404
    )
    effects.mark()
    assert _c_sign(as_(who), world, who, c_committee_envelope).status_code == 302
    [event] = _c_events(c_committee_envelope, EventKind.SIGNED)
    assert event.typed_name == _c_name(world, who)
    assert effects.audit("esign.signed")[0].actor_id == world.user(who).pk
    assert _c_status(c_committee_envelope) == "open", "the other member has not signed"


@pytest.mark.scenario("esign.envelope", persona="secretary")
def test_c_the_last_signature_completes_a_certified_pdf_filed_for_the_board(
    world, as_, effects, c_library_doc
):
    from documents import esign_pdf
    from documents.models import Visibility

    envelope = _c_send(world, "president", c_library_doc, ["treasurer", "secretary"])
    _c_sign(as_("treasurer"), world, "treasurer", envelope)
    effects.mark()
    _c_sign(as_("secretary"), world, "secretary", envelope)
    assert _c_status(envelope) == "completed"
    signed, data = _c_signed(envelope)
    assert hashlib.sha256(data).hexdigest() == signed.sha256
    assert signed.document.title == "Code of conduct 2027 (persona) (signed)"
    assert signed.document.visibility == Visibility.BOARD
    assert signed.sealed is False  # no seal certificate in this community
    texts = _c_texts(data)
    assert len(texts) == signed.pages == 3  # two original pages and the certificate
    for n, text in enumerate(texts, start=1):
        assert esign_pdf.footer_text(envelope.ref, n, 3, envelope.original_sha256) in text
    certificate = _c_flat(texts[2])
    assert "Signing Details" in certificate
    assert envelope.ref in certificate and envelope.original_sha256 in certificate
    for key in ("treasurer", "secretary"):
        assert _c_flat(_c_name(world, key)) in certificate
    # The sender and every signer are told it is complete.
    told = {k for k in ("president", "treasurer", "secretary") if effects.emailed(k)}
    assert told == {"president", "treasurer", "secretary"}
    assert all(envelope.ref in m.subject for m in effects.emails)
    [completed] = effects.audit("esign.completed")
    assert (
        completed.metadata["envelope_id"] == envelope.pk and completed.metadata["sealed"] is False
    )


@pytest.mark.scenario("esign.envelope")
@pytest.mark.parametrize("who", [k for k in P.LOGINS if k not in ("treasurer", "unenrolled")])
def test_c_nobody_signs_the_treasurers_slot_for_them_the_sender_included(
    world, as_, effects, c_to_treasurer, who
):
    from documents.models import EventKind

    slot = _c_slot(c_to_treasurer, world.user("treasurer"))
    url = reverse("signature_sign", args=[slot.pk])
    client = as_(who)
    page = client.get(url)
    assert page.status_code == 404
    assert c_to_treasurer.title not in page.content.decode()
    effects.mark()
    response = client.post(url, _c_sign_data(world, "treasurer", c_to_treasurer))
    assert response.status_code == 404
    assert _c_events(c_to_treasurer, EventKind.SIGNED) == []
    assert effects.audit("esign.signed") == [] and _c_status(c_to_treasurer) == "open"


@pytest.mark.scenario("esign.envelope")
@pytest.mark.parametrize("who", ["other_committee", "president"])
def test_c_a_committee_slot_is_not_signed_by_someone_outside_that_committee(
    world, as_, effects, c_committee_envelope, who
):
    from documents.models import EventKind

    slot = _c_slot(c_committee_envelope, world.user("committee_chair"))
    client = as_(who)
    effects.mark()
    response = client.post(
        reverse("signature_sign", args=[slot.pk]),
        _c_sign_data(world, "committee_chair", c_committee_envelope),
    )
    assert response.status_code == 404
    assert _c_events(c_committee_envelope, EventKind.SIGNED) == []
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("esign.envelope", persona="treasurer")
@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        ("typed_name", "Somebody Else (persona)", "full name"),
        ("consent", "", "Check"),
        ("fingerprint", "0" * 64, "changed"),
    ],
    ids=["wrong-name", "no-consent", "changed-fingerprint"],
)
def test_c_the_signer_is_refused_without_their_name_consent_or_the_matching_fingerprint(
    world, as_, effects, c_to_treasurer, field, value, error
):
    from documents.models import EventKind

    effects.mark()
    response = _c_sign(as_("treasurer"), world, "treasurer", c_to_treasurer, **{field: value})
    assert response.status_code == 302
    page = as_("treasurer").get(response["Location"]).content.decode()
    assert error in page
    assert _c_events(c_to_treasurer, EventKind.SIGNED) == []
    assert effects.audit("esign.signed") == [] and _c_status(c_to_treasurer) == "open"


# --- The board's steps: decline, replace, cancel, remind ----------------------------------


@pytest.mark.scenario("esign.envelope", persona="secretary")
def test_c_a_signer_declines_with_a_reason_and_the_sender_is_told(
    world, as_, effects, c_library_doc
):
    from core.my_items import items_for
    from documents.models import EventKind

    envelope = _c_send(world, "president", c_library_doc, ["treasurer", "secretary"])
    slot = _c_slot(envelope, world.user("secretary"))
    effects.mark()
    response = as_("secretary").post(
        reverse("signature_sign", args=[slot.pk]),
        {"action": "decline", "reason": "I was not at that meeting"},
    )
    assert response.status_code == 302
    assert _c_status(envelope) == "declined"
    [declined] = _c_events(envelope, EventKind.DECLINED)
    assert declined.slot_id == slot.pk and declined.reason == "I was not at that meeting"
    [message] = effects.emailed("president")
    assert envelope.ref in message.subject and envelope.title in message.subject
    assert reverse("signature_detail", args=[envelope.pk]) in message.body  # the reason is there
    assert not effects.emailed("treasurer")
    titles = [i.title for i in items_for(world.user("president"))]
    assert any(t.startswith("Declined:") and envelope.title in t for t in titles)
    assert [e.actor_id for e in effects.audit("esign.declined")] == [world.user("secretary").pk]


@pytest.fixture
def c_declined(world, as_, c_library_doc):
    """The treasurer signed; the secretary declined (through the signing pages)."""
    envelope = _c_send(world, "president", c_library_doc, ["treasurer", "secretary"])
    _c_sign(as_("treasurer"), world, "treasurer", envelope)
    as_("secretary").post(
        reverse("signature_sign", args=[_c_slot(envelope, world.user("secretary")).pk]),
        {"action": "decline", "reason": "I was not at that meeting"},
    )
    return envelope


@pytest.mark.scenario("esign.envelope", persona="president")
def test_c_the_board_replaces_a_declined_signer_and_the_earlier_signature_stands(
    world, as_, effects, c_declined
):
    from documents.models import EventKind

    old = _c_slot(c_declined, world.user("secretary"))
    effects.mark()
    response = as_("president").post(
        reverse("signature_action", args=[c_declined.pk]),
        {
            "action": "replace",
            "slot": old.pk,
            "signer": f"person:{world['director'].person.pk}",
            "reason": "Director signs instead (persona)",
        },
    )
    assert response.status_code == 302
    new = _c_slot(c_declined, world.user("director"))
    assert (new.replaces_id, new.position) == (old.pk, old.position)
    assert _c_status(c_declined) == "open"
    assert len(_c_events(c_declined, EventKind.SIGNED)) == 1, "the treasurer's signature stays"
    [asked] = effects.emailed("director")
    assert c_declined.ref in asked.subject
    assert reverse("signature_sign", args=[new.pk]) in asked.body
    _c_sign(as_("director"), world, "director", c_declined)
    assert _c_status(c_declined) == "completed"
    _signed, data = _c_signed(c_declined)
    certificate = " ".join(_c_texts(data))
    assert "declined: I was not at that meeting" in certificate
    assert "was replaced by" in certificate


@pytest.mark.scenario("esign.envelope", persona="president")
def test_c_a_replacement_without_a_reason_changes_nothing(world, as_, effects, c_declined):
    old = _c_slot(c_declined, world.user("secretary"))
    effects.mark()
    as_("president").post(
        reverse("signature_action", args=[c_declined.pk]),
        {"action": "replace", "slot": old.pk, "signer": f"person:{world['director'].person.pk}"},
    )
    assert _c_slot(c_declined, world.user("secretary")).pk == old.pk
    assert _c_status(c_declined) == "declined" and effects.emails == []


@pytest.mark.scenario("esign.envelope", persona="director")
def test_c_a_board_member_cancels_with_a_reason_and_the_waiting_signer_is_told(
    world, as_, effects, c_to_treasurer
):
    from documents.models import EventKind

    url = reverse("signature_action", args=[c_to_treasurer.pk])
    effects.mark()
    as_("director").post(url, {"action": "cancel", "reason": ""})
    assert _c_status(c_to_treasurer) == "open" and effects.emails == []
    as_("director").post(url, {"action": "cancel", "reason": "Wrong document (persona)"})
    assert _c_status(c_to_treasurer) == "cancelled"
    [message] = effects.emailed("treasurer")
    assert "canceled" in message.subject.lower() and c_to_treasurer.ref in message.subject
    assert [e.actor_id for e in effects.audit("esign.cancelled")] == [world.user("director").pk]
    # A canceled envelope records no signature.
    _c_sign(as_("treasurer"), world, "treasurer", c_to_treasurer)
    assert _c_events(c_to_treasurer, EventKind.SIGNED) == []


@pytest.mark.scenario("esign.envelope", persona="secretary")
def test_c_a_board_member_reminds_the_signer_at_most_once_an_hour(
    world, as_, effects, c_to_treasurer
):
    from documents.models import EventKind

    url = reverse("signature_action", args=[c_to_treasurer.pk])
    effects.mark()
    as_("secretary").post(url, {"action": "remind"})
    [message] = effects.emailed("treasurer")
    assert c_to_treasurer.ref in message.subject
    assert len(_c_events(c_to_treasurer, EventKind.REMINDED)) == 1
    as_("secretary").post(url, {"action": "remind"})  # again at once: refused
    assert len(effects.emailed("treasurer")) == 1
    assert len(_c_events(c_to_treasurer, EventKind.REMINDED)) == 1


@pytest.mark.scenario("esign.envelope", persona="treasurer")
def test_c_signature_records_cannot_be_changed_or_deleted(world, as_, effects, c_to_treasurer):
    from core.append_only import AppendOnlyError
    from documents.models import EventKind, SignatureEvent, SignerSlot

    _c_sign(as_("treasurer"), world, "treasurer", c_to_treasurer)
    [event] = _c_events(c_to_treasurer, EventKind.SIGNED)
    slot = _c_slot(c_to_treasurer, world.user("treasurer"))
    effects.mark()
    for model, row in ((SignatureEvent, event), (SignerSlot, slot)):
        with pytest.raises(AppendOnlyError):
            model.objects.filter(pk=row.pk).update(pk=row.pk)
        with pytest.raises(AppendOnlyError):
            row.delete()
    [again] = _c_events(c_to_treasurer, EventKind.SIGNED)
    assert again.typed_name == _c_name(world, "treasurer")
    assert _c_slot(c_to_treasurer, world.user("treasurer")).pk == slot.pk
    assert effects.nothing_changed(), effects.changes()


# --- Variant: the e-signature switch ---------------------------------------------------------


@pytest.mark.scenario("esign.envelope")
@variants.cases("esign.envelope")
@pytest.mark.parametrize("who", ["president", "treasurer", "sole_owner"])
def test_c_with_the_switch_off_every_signature_page_is_404_and_on_they_open(
    world, as_, effects, c_to_treasurer, variant, who
):
    # c_to_treasurer (which switches e-signatures on) is set up before the variant applies.
    from core import features
    from documents.models import EventKind

    on = variant.on("feature:esign")
    assert features.enabled("esign") is on
    client = as_(who)
    slot = _c_slot(c_to_treasurer, world.user("treasurer"))
    expected = {
        "signatures": 200 if who in P.BOARD else 404,
        "signature_verify": 200,
        "signature_sign": 200 if who == "treasurer" else 404,
    }
    for name, on_status in expected.items():
        args = [slot.pk] if name == "signature_sign" else []
        status = client.get(reverse(name, args=args)).status_code
        assert status == (on_status if on else 404), (who, name, str(variant), status)
    if not on:  # the signer's link is closed: nothing can be signed
        as_("treasurer").post(
            reverse("signature_sign", args=[slot.pk]),
            _c_sign_data(world, "treasurer", c_to_treasurer),
        )
        assert _c_events(c_to_treasurer, EventKind.SIGNED) == []
        assert _c_status(c_to_treasurer) == "open"
        assert effects.nothing_changed(), effects.changes()


# =============================================================================================
# Verify a signed document (esign.yaml): any signed-in role
# =============================================================================================


@pytest.fixture
def c_completed(world, as_, c_to_treasurer):
    _c_sign(as_("treasurer"), world, "treasurer", c_to_treasurer)
    return c_to_treasurer


@pytest.mark.scenario("esign.verify")
@pytest.mark.parametrize("who", [k for k in P.LOGINS if k != "unenrolled"])
def test_c_every_signed_in_persona_verifies_a_signed_copy_and_nothing_is_stored(
    world, as_, c_completed, who
):
    from documents.models import Document

    _signed, data = _c_signed(c_completed)
    documents_before = len(_c_rows(Document))
    response = as_(who).post(
        reverse("signature_verify"),
        {"copy": SimpleUploadedFile("copy.pdf", data, content_type="application/pdf")},
    )
    page = response.content.decode()
    assert response.status_code == 200
    assert 'data-testid="verify-genuine"' in page and c_completed.ref in page
    assert len(_c_rows(Document)) == documents_before, "the copy is never stored"


@pytest.mark.scenario("esign.verify")
@pytest.mark.parametrize("who", [*P.BOARD, "manager", "sole_owner", "tenant", "committee_member"])
def test_c_looking_up_a_signing_id_shows_its_signers_to_everyone_who_may_verify(
    world, as_, c_completed, who
):
    # D-VERIFY-PUBLIC (owner 2026-12-21): the code printed on a completed signing
    # shows its title, signers and date to anyone holding it, the public page
    # included, so the signed-in page shows the same to everyone who may verify.
    page = as_(who).get(reverse("signature_verify"), {"ref": c_completed.ref}).content.decode()
    assert 'data-testid="verify-signers"' in page, who
    assert _c_name(world, "treasurer") in page, who


@pytest.mark.scenario("esign.verify", persona="sole_owner")
def test_c_a_changed_copy_is_not_genuine(world, as_, c_completed):
    _signed, data = _c_signed(c_completed)
    page = (
        as_("sole_owner")
        .post(
            reverse("signature_verify"),
            {
                "copy": SimpleUploadedFile(
                    "copy.pdf", data + b"\n%extra", content_type="application/pdf"
                )
            },
        )
        .content.decode()
    )
    assert 'data-testid="verify-genuine"' not in page
    assert 'data-testid="verify-tampered"' in page and c_completed.ref in page


@pytest.mark.scenario("esign.verify")
@pytest.mark.parametrize("who", C_SENT_AWAY)
def test_c_verify_sends_a_visitor_without_a_session_to_sign_in(
    world, client_factory, c_esign_on, who
):
    from audit.models import AuditEvent
    from documents.models import Document

    documents = len(_c_rows(Document))
    esign_audit = len(_c_rows(AuditEvent, action__startswith="esign."))
    _c_sent_away(world, client_factory, who, "get", reverse("signature_verify"))
    assert len(_c_rows(Document)) == documents  # (signing in writes its own audit rows)
    assert len(_c_rows(AuditEvent, action__startswith="esign.")) == esign_audit


# =============================================================================================
# The digital seal (esign.yaml): the certificate on Keys and connections, by security level
# =============================================================================================


def _c_make_seal(client):
    return client.post(
        reverse("keys_service", args=["esign_seal"]),
        {"check": "keys-confirmed", "action": "make", "confirm": "on"},
    )


def _c_seal_changes():
    from core.models import CredentialChange

    return _c_rows(CredentialChange, service="esign_seal")


@pytest.mark.scenario("esign.seal", persona="sysadmin")
@variants.cases("esign.seal", group=0)
def test_c_the_sysadmin_makes_the_seal_certificate_and_the_level_decides_what_follows(
    world, as_, effects, c_esign_on, variant
):
    from core import credentials

    c_level = variant["security_level"]
    effects.mark()
    response = _c_make_seal(as_("sysadmin"))
    assert response.status_code == 302
    [change] = _c_seal_changes()
    assert change.requested_by_id == world.user("sysadmin").pk and change.test_ok is True
    if c_level == "high":  # another board member approves within 48 hours
        assert (change.approvals_needed, change.wait_hours) == (1, 0)
        assert credentials.change_state(change).state == credentials.PENDING
    else:  # a 24-hour notice any board member may refuse
        assert (change.approvals_needed, change.wait_hours) == (0, 24)
        assert credentials.change_state(change).state == credentials.WAITING
    saved = effects.audit("system.credential_saved")
    assert saved and saved[-1].metadata["service"] == "esign_seal"
    assert "BEGIN" not in json.dumps([e.metadata for e in effects.audit()])
    page = as_("sysadmin").get(reverse("keys_service", args=["esign_seal"])).content.decode()
    assert "PRIVATE KEY" not in page


@pytest.mark.scenario("esign.seal", persona="treasurer")
@variants.cases("esign.seal", group=0, where={"security_level": ("high",)})
def test_c_at_high_another_board_member_approves_and_signed_pdfs_are_sealed(
    world, as_, effects, c_library_doc, variant
):
    from core import credentials
    from documents import esign_seal

    _c_make_seal(as_("sysadmin"))
    [change] = _c_seal_changes()
    effects.mark()
    response = as_("treasurer").post(
        reverse("keys_change", args=[change.pk]), {"check": "keys-confirmed", "decision": "approve"}
    )
    assert response.status_code == 302
    assert credentials.change_state(change).state == credentials.ACTIVE
    assert esign_seal.configured() is not None
    envelope = _c_send(world, "president", c_library_doc, ["secretary"])
    _c_sign(as_("secretary"), world, "secretary", envelope)
    signed, _data = _c_signed(envelope)
    assert signed.sealed is True
    assert effects.audit("esign.completed")[-1].metadata["sealed"] is True


@pytest.mark.scenario("esign.seal")
@variants.cases("esign.seal", group=0, where={"security_level": ("high",)})
@pytest.mark.parametrize("who", [k for k in P.LOGINS if k not in (*P.BOARD, "unenrolled")])
def test_c_nobody_off_the_board_approves_the_seal_certificate(
    world, as_, effects, c_esign_on, variant, who
):
    from core import credentials
    from core.models import CredentialDecision
    from documents import esign_seal

    _c_make_seal(as_("sysadmin"))
    [change] = _c_seal_changes()
    effects.mark()
    response = as_(who).post(
        reverse("keys_change", args=[change.pk]), {"check": "keys-confirmed", "decision": "approve"}
    )
    assert response.status_code == 403, (who, response.status_code)
    assert credentials.change_state(change).state == credentials.PENDING
    assert _c_rows(CredentialDecision, change=change) == []
    assert esign_seal.configured() is None
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("esign.seal", persona="director")
@variants.cases("esign.seal", group=0, where={"security_level": ("medium", "low")})
def test_c_at_medium_and_low_a_board_member_refuses_the_certificate_in_its_notice(
    world, as_, effects, c_esign_on, variant
):
    from core import credentials
    from documents import esign_seal

    _c_make_seal(as_("sysadmin"))
    [change] = _c_seal_changes()
    effects.mark()
    as_("director").post(
        reverse("keys_change", args=[change.pk]), {"check": "keys-confirmed", "decision": "reject"}
    )
    assert credentials.change_state(change).state == credentials.REFUSED
    assert esign_seal.configured() is None
    [decided] = effects.audit("system.credential_decided")
    assert decided.actor_id == world.user("director").pk
    assert decided.metadata["decision"] == "reject"


@pytest.mark.scenario("esign.seal", persona="sysadmin")
@variants.cases("esign.seal", group=1)
def test_c_setup_mode_never_lets_the_sysadmin_complete_the_seal_certificate_alone(
    world, as_, effects, c_esign_on, variant
):
    """D112: in setup mode one board member completes a keys change alone; the
    sysadmin who makes the seal certificate holds no seat, so the level's rule
    applies in both states."""
    from core import approval_rules, credentials

    effects.mark()
    _c_make_seal(as_("sysadmin"))
    [change] = _c_seal_changes()
    # Its approval rule (D181; the owner's starting value: one board member
    # and a 24-hour notice any board member may refuse).
    if approval_rules.needs_second("keys.service_change"):
        assert (change.approvals_needed, change.wait_hours) == (
            1,
            approval_rules.wait_hours("keys.service_change"),
        )
        assert credentials.change_state(change).state == credentials.PENDING
    else:
        assert (change.approvals_needed, change.wait_hours) == (0, 24)
        assert credentials.change_state(change).state == credentials.WAITING
    assert effects.audit("setup_mode.approved_alone") == []


@pytest.mark.scenario("esign.seal")
@pytest.mark.parametrize("who", [k for k in P.LOGINS if k not in ("sysadmin", "unenrolled")])
def test_c_nobody_but_the_sysadmin_makes_a_seal_certificate(world, as_, effects, c_esign_on, who):
    from documents import esign_seal

    client = as_(who)
    effects.mark()
    response = _c_make_seal(client)
    assert response.status_code == 403, (who, response.status_code)
    assert _c_seal_changes() == [] and esign_seal.configured() is None
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("esign.seal", persona="president")
def test_c_without_a_certificate_the_signatures_page_says_the_seal_is_off(world, as_, c_esign_on):
    from documents import esign_seal

    assert esign_seal.configured() is None
    page = as_("president").get(reverse("signatures")).content.decode()
    assert 'data-testid="seal-off"' in page or "seal is off" in page.lower()


# =============================================================================================
# Signing capacity (signing_capacity_142.yaml): e-signatures, written consents, plans
# =============================================================================================

C_OFFICE = {
    "president": "President",
    "treasurer": "Treasurer",
    "secretary": "Secretary",
    "director": "Director",
}


@pytest.mark.scenario("esign.signing_capacity")
@pytest.mark.parametrize("who", P.BOARD)
def test_c_each_board_member_signs_as_their_office_or_as_director(world, as_, c_library_doc, who):
    from core.capacity import association_name
    from documents.models import EventKind

    expected = f"{C_OFFICE[who]}, {association_name()}"
    sender = "secretary" if who != "secretary" else "president"
    envelope = _c_send(world, sender, c_library_doc, [who])
    slot = _c_slot(envelope, world.user(who))
    page = as_(who).get(reverse("signature_sign", args=[slot.pk])).content.decode()
    assert f"You are signing as: <strong>{expected}</strong>" in page
    _c_sign(as_(who), world, who, envelope)
    [event] = _c_events(envelope, EventKind.SIGNED)
    assert event.signing_as == expected
    _signed, data = _c_signed(envelope)
    # The Signing Details sheet: the office below the name, and who it was signed for.
    sheet = _c_flat(" ".join(_c_texts(data)[2:]))
    assert C_OFFICE[who] in sheet and f"igned for {association_name()}." in sheet, sheet


@pytest.mark.scenario("esign.signing_capacity")
@pytest.mark.parametrize("who", ["committee_chair", "committee_member"])
def test_c_a_committee_member_signs_as_a_member_of_the_committee_never_with_a_home(
    world, as_, c_committee_envelope, who
):
    from documents.models import EventKind

    committee = world.committees["landscaping"]
    _c_sign(as_(who), world, who, c_committee_envelope)
    [event] = _c_events(c_committee_envelope, EventKind.SIGNED)
    assert event.signing_as == f"Member, {committee.name}"
    assert "Persona Lane" not in event.signing_as


@pytest.mark.scenario("esign.signing_capacity", persona="treasurer")
def test_c_leaving_office_later_changes_nothing_recorded_on_a_signature(world, as_, c_library_doc):
    from django.utils import timezone

    from community import services as community
    from community.models import OfficeHolding
    from core.capacity import association_name
    from core.policy import SYSTEM
    from documents.models import EventKind

    envelope = _c_send(world, "president", c_library_doc, ["treasurer"])
    _c_sign(as_("treasurer"), world, "treasurer", envelope)
    [holding] = _c_rows(OfficeHolding, person=world["treasurer"].person, end_date__isnull=True)
    community.end_office(holding=holding, end_date=timezone.localdate(), actor=SYSTEM)
    [event] = _c_events(envelope, EventKind.SIGNED)
    assert event.signing_as == f"Treasurer, {association_name()}"


@pytest.fixture
def c_consent(world):
    """Set-up: an open written consent. Since 0.48.0 new consents start on the
    board agenda; this older consent record is still signed on its page."""
    from governance import elections

    return elections.propose_consent(
        title="Buy road salt (persona)", text="Buy 2 tons.", actor=world.user("president")
    )


@pytest.mark.scenario("esign.signing_capacity")
@pytest.mark.parametrize("who", P.BOARD)
def test_c_a_board_member_signs_a_written_consent_as_their_office_on_its_page(
    world, as_, effects, c_consent, who
):
    from core.capacity import association_name
    from governance.models import ConsentSignature

    url = reverse("consent_detail", args=[c_consent.pk])
    effects.mark()
    response = as_(who).post(url, {"action": "approve"})
    assert response.status_code == 302 and response["Location"] == url
    [signature] = _c_rows(ConsentSignature, consent=c_consent)
    assert signature.person_id == world[who].person.pk
    expected = f"{C_OFFICE[who]}, {association_name()}"
    assert signature.signing_as == expected
    assert expected in as_("secretary").get(url).content.decode()


@pytest.mark.scenario("esign.signing_capacity")
@pytest.mark.parametrize("who", C_SIGNED_NOT_BOARD)
def test_c_a_login_off_the_board_gets_403_on_a_written_consent_and_signs_nothing(
    world, as_, effects, c_consent, who
):
    from governance.models import ConsentSignature

    url = reverse("consent_detail", args=[c_consent.pk])
    client = as_(who)
    effects.mark()
    assert client.get(url).status_code == 403
    assert client.post(url, {"action": "approve"}).status_code == 403
    assert _c_rows(ConsentSignature, consent=c_consent) == []
    c_consent.refresh_from_db()
    assert c_consent.state == "open"
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("esign.signing_capacity")
@pytest.mark.parametrize("who", C_SENT_AWAY)
def test_c_a_visitor_without_a_session_is_sent_away_from_a_written_consent(
    world, client_factory, c_consent, who
):
    from governance.models import ConsentSignature

    _c_sent_away(
        world, client_factory, who, "post", reverse("consent_detail", args=[c_consent.pk]),
        {"action": "approve"},
    )  # fmt: skip
    assert _c_rows(ConsentSignature, consent=c_consent) == []


@pytest.fixture
def c_plan(world):
    """Set-up: a payment plan for the arrears owner's open case, prepared by
    the manager and approved by the president (the payment-plan services the
    finance pages use)."""
    import datetime

    from django.utils import timezone

    from ledger import payment_plans
    from ledger.models import CollectionCase

    [case] = _c_rows(CollectionCase, lot=world["arrears_owner"].lot)
    _charges, total, _account = payment_plans.covered_charges(case)
    first = timezone.localdate() + datetime.timedelta(days=5)
    plan = payment_plans.prepare(case, installments=[(first, total)], actor=world.user("manager"))
    payment_plans.approve(plan, actor=world.user("president"))
    return plan


def _c_plan_events(plan, kind="acknowledged"):
    from ledger.models import PaymentPlanEvent

    return _c_rows(PaymentPlanEvent, plan=plan, kind=kind)


@pytest.mark.scenario("esign.signing_capacity", persona="arrears_owner")
def test_c_the_owner_agrees_to_their_payment_plan_as_owner_of_their_home(
    world, as_, effects, c_plan
):
    lot = world["arrears_owner"].lot
    effects.mark()
    response = as_("arrears_owner").post(reverse("payment_plan_acknowledge", args=[c_plan.pk]))
    assert response.status_code == 302 and response["Location"] == "/my-account/#payment-plan"
    [event] = _c_plan_events(c_plan)
    assert event.signing_kind == "owner"
    assert event.signing_as == f"Owner of {lot.label}"
    assert event.signing_address == lot.label
    page = as_("arrears_owner").get(reverse("my_account")).content.decode()
    assert f'as <span data-testid="signed-as">Owner of {lot.label}</span>' in page
    [audited] = effects.audit("payment_plan.acknowledged")
    assert audited.actor_id == world.user("arrears_owner").pk
    assert audited.metadata == {"plan_id": c_plan.pk, "lot_id": lot.pk}
    # The board's approval is not a signature: nothing stored for it.
    [approved] = _c_plan_events(c_plan, "approved")
    assert approved.signing_as == ""


# Who reads a plan on the finance side is told it is the owner's to agree (no record);
# everyone else does not see the plan at all (404).
C_FINANCE_READERS = (*P.BOARD, "manager", "auditor")


@pytest.mark.scenario("esign.signing_capacity")
@pytest.mark.parametrize(
    "who", [k for k in C_SIGNED_NOT_BOARD if k != "arrears_owner"] + list(P.BOARD)
)
def test_c_nobody_but_an_owner_on_the_deed_agrees_to_the_plan(world, as_, effects, c_plan, who):
    effects.mark()
    response = as_(who).post(reverse("payment_plan_acknowledge", args=[c_plan.pk]))
    if who in C_FINANCE_READERS:
        assert response.status_code == 302 and response["Location"] == "/my-account/#payment-plan"
    else:
        assert response.status_code == 404
    assert _c_plan_events(c_plan) == []
    assert effects.audit("payment_plan.acknowledged") == []


@pytest.mark.scenario("esign.signing_capacity")
@pytest.mark.parametrize("who", C_SENT_AWAY)
def test_c_a_visitor_without_a_session_is_sent_away_from_the_plan_agreement(
    world, client_factory, c_plan, who
):
    _c_sent_away(
        world, client_factory, who, "post", reverse("payment_plan_acknowledge", args=[c_plan.pk])
    )
    assert _c_plan_events(c_plan) == []


# =============================================================================================
# The Annual Board Letter's workflow (presidents_letter.yaml)
# =============================================================================================


def _c_fy() -> int:
    from governance import letter_facts

    return letter_facts.year_choices()[0]


def _c_letter_url(letter, action=None):
    if action:
        return reverse("presidents_letter_action", args=[letter.pk, action])
    return reverse("presidents_letter", args=[letter.pk])


@pytest.fixture
def c_letter(world):
    """Set-up: the letter for the last fiscal year, facts approved (the
    letter service the board pages use)."""
    from governance import presidents_letter as service

    letter = service.start(_c_fy(), actor=world.user("president"))
    service.approve_facts(letter, actor=world.user("president"))
    return letter


@pytest.fixture
def c_for_approval(world, c_letter):
    """Set-up: drafted from the facts (no AI) and sent to the board for approval."""
    from governance import presidents_letter as service

    service.draft(
        c_letter,
        tone="warm",
        length_words=600,
        notes="",
        use_ai=False,
        actor=world.user("president"),
    )
    service.send_for_approval(c_letter, actor=world.user("president"))
    c_letter.refresh_from_db()
    return c_letter


@pytest.fixture
def c_approved(world, c_for_approval):
    """Set-up: approved by the treasurer."""
    from governance import presidents_letter as service

    service.decide(c_for_approval, decision="approve", actor=world.user("treasurer"))
    c_for_approval.refresh_from_db()
    return c_for_approval


def _c_approvals(letter):
    from governance.models_letter import PresidentsLetterApproval

    return _c_rows(PresidentsLetterApproval, letter=letter)


@pytest.mark.scenario("board.annual_letter_flow")
@pytest.mark.parametrize("who", P.BOARD)
def test_c_a_board_member_starts_the_years_letter_from_its_facts_sheet(world, as_, effects, who):
    from governance.models_letter import LetterState, PresidentsLetter

    # (My items' "Write the Annual Board Letter" waits for a closed fiscal year; the
    # persona community's books are not closed: governance/tests covers that item.)
    fy = _c_fy()
    effects.mark()
    response = as_(who).post(reverse("presidents_letters"), {"fiscal_year": fy})
    [letter] = _c_rows(PresidentsLetter)
    assert response.status_code == 302 and response["Location"] == _c_letter_url(letter)
    assert (letter.fiscal_year, letter.state) == (fy, LetterState.FACTS)
    assert letter.title == f"Annual Board Letter: {fy} in review"
    assert letter.created_by_id == world.user(who).pk
    assert letter.facts["sections"] and letter.facts == letter.computed_facts
    [started] = effects.audit("letter.started")
    assert started.actor_id == world.user(who).pk and started.metadata["fiscal_year"] == fy


@pytest.mark.scenario("board.annual_letter_flow")
@pytest.mark.parametrize("who", ["treasurer", "secretary", "director"])
def test_c_another_board_member_approves_the_letter_and_the_president_is_asked_to_sign(
    world, as_, effects, c_for_approval, who
):
    from core.my_items import items_for
    from governance.models_letter import LetterState

    effects.mark()
    response = as_(who).post(_c_letter_url(c_for_approval, "decide"), {"decision": "approve"})
    assert response.status_code == 302
    c_for_approval.refresh_from_db()
    assert c_for_approval.state == LetterState.APPROVED
    [approval] = _c_approvals(c_for_approval)
    assert (approval.decision, approval.decided_by_id) == ("approve", world.user(who).pk)
    [decided] = effects.audit("letter.decided")
    assert decided.actor_id == world.user(who).pk and decided.metadata["decision"] == "approve"
    fy = c_for_approval.fiscal_year
    assert f"Sign the Annual Board Letter for {fy}" in [
        i.title for i in items_for(world.user("president"))
    ]


@pytest.mark.scenario("board.annual_letter_flow", persona="president")
def test_c_the_president_who_sent_the_letter_cannot_approve_it(world, as_, effects, c_for_approval):
    from core import approval_rules as ar
    from governance.models_letter import LetterState

    # Where the board asks for another member (at first the writer may: D-ASK).
    ar._record("board_letter.approve", ar.APPROVERS, ar.OTHER, actor=None, how="persona")
    ar.forget()
    effects.mark()
    response = as_("president").post(
        _c_letter_url(c_for_approval, "decide"), {"decision": "approve"}
    )
    assert response.status_code == 200
    assert "Another board member" in response.content.decode()
    c_for_approval.refresh_from_db()
    assert c_for_approval.state == LetterState.BOARD_REVIEW
    assert _c_approvals(c_for_approval) == [] and effects.audit("letter.decided") == []


@pytest.mark.scenario("board.annual_letter_flow")
@pytest.mark.parametrize("who", ["treasurer", "secretary", "director"])
def test_c_only_the_signer_opens_the_sign_page(world, as_, c_approved, who):
    from governance.models_letter import LetterState

    url = reverse("presidents_letter_sign", args=[c_approved.pk])
    assert as_(who).get(url).status_code == 404
    assert as_(who).post(url).status_code == 404
    c_approved.refresh_from_db()
    assert c_approved.state == LetterState.APPROVED


@pytest.fixture
def c_published(world, as_, effects, c_approved):
    """The president signs on the sign page; the letter's email job (the
    worker's, deferred after commit) is run here as the worker would."""
    from governance import presidents_letter as service
    from governance import tasks
    from governance.models_letter import PublishedLetter

    effects.mark()
    with mock.patch.object(
        tasks.email_presidents_letter,
        "defer",
        side_effect=lambda published_id: service.send_emails(published_id),
    ):
        response = as_("president").post(reverse("presidents_letter_sign", args=[c_approved.pk]))
        effects.flush()
    assert response.status_code == 302 and response["Location"] == _c_letter_url(c_approved)
    [published] = _c_rows(PublishedLetter, letter=c_approved)
    return published


@pytest.mark.scenario("board.annual_letter_flow", persona="president")
def test_c_the_president_signs_and_the_letter_is_published_as_a_pdf_for_owners(
    world, effects, c_approved, c_published
):
    from documents.models import Visibility
    from governance import presidents_letter as service
    from governance.models_letter import LetterState

    c_approved.refresh_from_db()
    assert c_approved.state == LetterState.PUBLISHED
    assert service.verify(c_published)
    assert c_published.signature.startswith(_c_name(world, "president") + ", President")
    doc = c_published.document
    assert doc.visibility == Visibility.OWNERS and doc.folder.name == "Annual letters"
    from core.scoping import system_access

    with system_access("persona letter pdf"):
        data = b"".join(c_published.version.file.open("rb").chunks())
    assert data.startswith(b"%PDF")
    assert hashlib.sha256(data).hexdigest() == c_published.pdf_sha256
    text = _c_flat(" ".join(_c_texts(data)))
    assert c_published.title in text and _c_name(world, "president") in text
    [published] = effects.audit("letter.published")
    assert published.actor_id == world.user("president").pk
    assert published.metadata["published_id"] == c_published.pk


@pytest.mark.scenario("board.annual_letter_flow", persona="president")
def test_c_owners_on_email_get_one_multipart_email_and_paper_owners_get_a_letter(
    world, effects, c_published
):
    from governance import presidents_letter as service

    recipients = {a for m in effects.emails for a in m.to}
    expected = {world[k].email for k in P.EMAIL_OWNERS}
    assert recipients == expected
    for key in P.EMAIL_OWNERS:
        [message] = effects.emailed(key)
        assert message.subject.endswith(c_published.title)
        assert c_published.signature in message.body
        html, mime = message.alternatives[0]
        assert mime == "text/html" and "<script" not in html
    for key in P.PAPER_OWNERS:
        assert effects.letters_for(key), f"{key} has no paper letter"
        assert not effects.emailed(key)
    for key in ("tenant", "authorized", "former_owner", "manager", "sysadmin"):
        assert not effects.emailed(key) and not effects.letters_for(key)
    assert c_published.paper_letters == len(
        {lot.pk for k in P.PAPER_OWNERS for lot in world[k].lots}
    )
    # Sent once: the job run again sends nothing.
    effects.mark()
    assert service.send_emails(c_published.pk)["skipped"] is True
    assert effects.emails == []


@pytest.mark.scenario("board.annual_letter_flow")
@pytest.mark.parametrize("who", ["sole_owner", "joint_b", "paper_owner", "buyer", "phone_only"])
def test_c_an_owner_sees_the_published_letter_on_their_dashboard_and_downloads_it(
    world, as_, c_published, who
):
    client = as_(who)
    page = client.get(reverse("home")).content.decode()
    assert page.count('data-testid="dash-letter"') == 1
    response = client.get(reverse("document_download", args=[c_published.document_id]))
    assert response.status_code == 200
    data = b"".join(response.streaming_content) if response.streaming else response.content
    assert hashlib.sha256(data).hexdigest() == c_published.pdf_sha256


@pytest.mark.scenario("board.annual_letter_flow", persona="secretary")
def test_c_editing_the_approved_text_needs_a_new_approval(world, as_, effects, c_approved):
    from governance import presidents_letter as service
    from governance.models_letter import LetterState

    effects.mark()
    response = as_("secretary").post(
        _c_letter_url(c_approved, "save"),
        {"title": c_approved.title, "body": c_approved.body + "\n\nP.S. Thank you."},
    )
    assert response.status_code == 302
    c_approved.refresh_from_db()
    assert c_approved.state == LetterState.DRAFTING
    assert service.current_approval(c_approved) is None
    assert c_approved.body.endswith("P.S. Thank you.")
    assert len(_c_approvals(c_approved)) == 1, "the earlier approval stays on record"
    assert effects.audit("letter.text_saved")[0].actor_id == world.user("secretary").pk


@pytest.mark.scenario("board.annual_letter_flow", persona="president")
def test_c_a_published_letter_cannot_be_changed(world, as_, effects, c_approved, c_published):
    from core.append_only import AppendOnlyError
    from governance.models_letter import LetterState, PublishedLetter

    effects.mark()
    with pytest.raises(AppendOnlyError):
        PublishedLetter.objects.unscoped("test").filter(pk=c_published.pk).update(title="Changed")
    response = as_("president").post(
        _c_letter_url(c_approved, "save"), {"title": "Changed", "body": "Changed"}
    )
    assert response.status_code == 200 and "published" in response.content.decode()
    [again] = _c_rows(PublishedLetter, pk=c_published.pk)
    assert again.title == c_published.title
    c_approved.refresh_from_db()
    assert c_approved.state == LetterState.PUBLISHED and c_approved.title != "Changed"
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("board.annual_letter_flow", persona="treasurer")
def test_c_a_fact_naming_an_owner_is_refused_and_the_facts_stay_as_they_were(world, as_, effects):

    from governance import presidents_letter as service

    letter = service.start(_c_fy(), actor=world.user("president"))  # set-up: in its facts step
    before = json.dumps(letter.facts, sort_keys=True)
    effects.mark()
    response = as_("treasurer").post(
        _c_letter_url(letter, "facts"), {"v-homes": f"thanks {_c_name(world, 'sole_owner')}"}
    )
    assert response.status_code == 200
    assert "a person&#x27;s name" in response.content.decode() or "a person's name" in (
        response.content.decode()
    )
    letter.refresh_from_db()
    assert json.dumps(letter.facts, sort_keys=True) == before
    assert effects.audit("letter.facts_edited") == []


@pytest.mark.scenario("board.annual_letter_flow")
@pytest.mark.parametrize("who", C_SIGNED_NOT_BOARD)
def test_c_a_login_off_the_board_gets_403_on_every_letter_page_and_starts_nothing(
    world, as_, effects, c_for_approval, who
):
    from governance.models_letter import LetterState, PresidentsLetter

    client = as_(who)
    effects.mark()
    for method, url, data in (
        ("get", reverse("presidents_letters"), {}),
        ("post", reverse("presidents_letters"), {"fiscal_year": _c_fy() - 1}),
        ("get", _c_letter_url(c_for_approval), {}),
        ("post", _c_letter_url(c_for_approval, "decide"), {"decision": "approve"}),
        ("post", _c_letter_url(c_for_approval, "skip"), {"reason": "Not this year"}),
        ("get", reverse("presidents_letter_sign", args=[c_for_approval.pk]), {}),
        ("get", reverse("presidents_letter_pdf", args=[c_for_approval.pk]), {}),
    ):
        assert getattr(client, method)(url, data).status_code == 403, (who, url)
    assert [x.pk for x in _c_rows(PresidentsLetter)] == [c_for_approval.pk]
    c_for_approval.refresh_from_db()
    assert c_for_approval.state == LetterState.BOARD_REVIEW
    assert _c_approvals(c_for_approval) == [] and effects.audit("letter.decided") == []
    assert effects.audit("letter.skipped") == []


@pytest.mark.scenario("board.annual_letter_flow")
@pytest.mark.parametrize("who", ["treasurer", "secretary", "director"])
def test_c_a_board_member_marks_the_letter_as_not_sent_and_nobody_is_asked_to_approve_it(
    world, as_, effects, c_for_approval, who
):
    """D-LETTER-SKIP (owner 2026-12-15): the letter is the board's choice."""
    from core.my_items import items_for
    from governance.models_letter import LetterSkip, LetterState

    fy = c_for_approval.fiscal_year
    approve = f"Approve the Annual Board Letter for {fy}"
    assert approve in [i.title for i in items_for(world.user(who))]
    effects.mark()
    response = as_(who).post(
        _c_letter_url(c_for_approval, "skip"), {"reason": "Covered at the annual meeting"}
    )
    assert response.status_code == 302
    [row] = _c_rows(LetterSkip)
    assert (row.fiscal_year, row.skipped, row.decided_by_id) == (fy, True, world.user(who).pk)
    [skipped] = effects.audit("letter.skipped")
    assert skipped.metadata == {
        "skip_id": row.pk,
        "fiscal_year": fy,
        "letter_id": c_for_approval.pk,
    }
    for key in ("treasurer", "secretary", "director"):
        assert approve not in [i.title for i in items_for(world.user(key))]
    response = as_(who).post(_c_letter_url(c_for_approval, "decide"), {"decision": "approve"})
    assert "chose not to send" in response.content.decode()
    c_for_approval.refresh_from_db()
    assert c_for_approval.state == LetterState.BOARD_REVIEW
    assert _c_approvals(c_for_approval) == []


@pytest.mark.scenario("board.annual_letter_flow")
@pytest.mark.parametrize("who", C_SENT_AWAY)
def test_c_a_visitor_without_a_session_is_sent_away_from_the_letter(world, client_factory, who):
    from governance.models_letter import PresidentsLetter

    _c_sent_away(
        world, client_factory, who, "post", reverse("presidents_letters"), {"fiscal_year": _c_fy()}
    )
    assert _c_rows(PresidentsLetter) == []


# --- Variant: the Gemini key for the draft ---------------------------------------------------
# The Gemini key is a server credential, not a rule, feature or other variants.py setting:
# it is set here with a local parametrize (core.ai.api_key and settings faked; no network).


class _CFakeGemini:
    """Answers generateContent like Gemini (no network); records what was sent."""

    def __init__(self, text):
        self.text, self.sent = text, []

    def __call__(self, req, timeout=None):
        self.sent.append(json.loads(req.data))
        body = json.dumps({"candidates": [{"content": {"parts": [{"text": self.text}]}}]})
        return _CResponse(body.encode())


class _CResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


_C_AI_TEXT = (
    "## The year in review\nA calm year.\n\n## Our finances\nWe spent $9,999.00 on paving.\n\n"
    "## Looking ahead\nMore of the same.\n\n## Thank you\nThanks!"
)


@pytest.mark.scenario("board.annual_letter_flow", persona="president")
@pytest.mark.parametrize("key", ["absent", "present"])
def test_c_the_draft_is_written_from_the_facts_without_the_key_and_by_gemini_on_the_worker_with_it(
    world, as_, effects, settings, background_worker, c_letter, key
):
    settings.GEMINI_API_KEY = "test-key-not-real" if key == "present" else ""  # nosec B105
    fake = _CFakeGemini(_C_AI_TEXT)
    effects.mark()
    with (
        mock.patch("core.ai.urllib.request.urlopen", fake),
        mock.patch("core.ai.api_key", return_value=settings.GEMINI_API_KEY or None),
        background_worker(),
    ):
        response = as_("president").post(
            _c_letter_url(c_letter, "draft"),
            {"tone": "warm", "length_words": "600", "notes": "", "use_ai": "1", "run_key": "c1"},
        )
    assert response.status_code == 302
    c_letter.refresh_from_db()
    [drafted] = effects.audit("letter.drafted")
    assert drafted.actor_id == world.user("president").pk
    if key == "absent":
        assert fake.sent == [] and c_letter.draft_source == "template"
        assert drafted.metadata["source"] == "template"
    else:
        assert len(fake.sent) == 1 and c_letter.draft_source == "ai"
        sent = json.dumps(fake.sent[0])
        for k in P.OWNERS:
            assert world[k].person.display_name not in sent
        assert drafted.metadata["unverified"] == 1  # $9,999.00 is not in the facts
        page = as_("president").get(_c_letter_url(c_letter)).content.decode()
        assert '<mark class="unverified"' in page


# --- Variants: the pre-launch message hold and the owner's own notice choice ------------------


@pytest.fixture
def c_signers_in(world, as_):
    """The president signs in before a variant moves the server to production."""
    as_("president")


@pytest.mark.scenario("board.annual_letter_flow", persona="president")
@variants.cases("board.annual_letter_flow", group=0)
def test_c_while_the_mail_hold_is_on_only_board_owners_get_the_letter_by_email(
    world, effects, c_signers_in, c_approved, variant, c_published
):
    from comms.models import HeldMessage

    held = variant["mail_hold"] == "held"
    got = {k for k in P.EMAIL_OWNERS if effects.emailed(k)}
    expected = set(P.BOARD) if held else set(P.EMAIL_OWNERS)
    assert got == expected, (str(variant), sorted(got ^ expected))
    held_rows = _c_rows(HeldMessage)
    assert len(held_rows) == (len([k for k in P.EMAIL_OWNERS if k not in P.BOARD]) if held else 0)


@pytest.mark.scenario("board.annual_letter_flow", persona="sole_owner")
@variants.cases("board.annual_letter_flow", group=1, target="sole_owner")
def test_c_the_owners_own_choice_decides_email_or_a_paper_letter(
    world, effects, c_approved, variant, c_published
):
    by_email = variant["delivery"] == "email"
    assert len(effects.emailed("sole_owner")) == (1 if by_email else 0), str(variant)
    assert bool(effects.letters_for("sole_owner")) is (not by_email), str(variant)


# =============================================================================================
# Governing documents in the setup wizard (governing_docs_048.yaml)
# =============================================================================================

_C_QUOTE = "A late fee of $25.00 is charged when an assessment is more than 15 days late"


def _c_declaration():
    from core import pdf

    paras = [
        ("heading", "Declaration of Covenants (FICTIONAL PERSONA)"),
        ("normal", "Article VI, Section 3. " + _C_QUOTE + "."),
    ]
    return SimpleUploadedFile("declaration.pdf", pdf.render(paras), content_type="application/pdf")


def _c_step(key="documents"):
    return reverse("setup_step", args=[key])


def _c_item(**kw):
    return {
        "key": "late_fee.cents",
        "value": "25.00",
        "document": "D1",
        "section": "Art. VI, Sec. 3",
        "page": 1,
        "quote": _C_QUOTE,
        "confidence": 92,
        **kw,
    }


@pytest.fixture
def c_declaration(world):
    """Set-up: the Declaration listed by the president (the wizard step's service)."""
    from community import docread

    return docread.upload("declaration", _c_declaration(), actor=world.user("president"))


def _c_run_reading(reading, items):
    """The worker's job (community.tasks.read_governing_documents), with
    Gemini's answer faked: nothing leaves the machine."""
    from community import docread

    with (
        mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"),
        mock.patch("core.ai.paid_key", return_value=True),
        mock.patch("core.ai.read_governing_documents", return_value=items),
    ):
        docread.run_reading(reading.pk)


@pytest.fixture
def c_proposal(world, c_declaration):
    """Set-up: a reading requested and run; one proposal for the late fee, which this
    community has not recorded yet (the persona world has it, for the fee it charged)."""
    from community import docread
    from community.models import GoverningRule, RuleProposal

    GoverningRule.objects.filter(key="late_fee.cents").delete()
    with (
        mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"),
        mock.patch("core.ai.paid_key", return_value=True),
    ):
        reading = docread.request_reading(actor=world.user("president"))
    _c_run_reading(reading, [_c_item()])
    [proposal] = _c_rows(RuleProposal, reading=reading)
    return proposal


def _c_rule(key="late_fee.cents"):
    from community.models import GoverningRule

    rows = _c_rows(GoverningRule, key=key)
    return rows[-1] if rows else None


@pytest.mark.scenario("setup.governing_docs")
@pytest.mark.parametrize("who", P.BOARD)
def test_c_a_board_member_lists_the_declaration_for_every_owner(world, as_, effects, who):
    from community import docread
    from documents.models import Category, Document, Visibility

    effects.mark()
    response = as_(who).post(
        _c_step(),
        {"docs_action": "upload", "kind": "declaration", "title": "", "file": _c_declaration()},
    )
    assert response.status_code == 302
    document = docread.sources().single["declaration"]
    assert (document.title, document.category) == ("Declaration", Category.GOVERNING)
    assert document.visibility == Visibility.OWNERS
    assert document.folder.name == "Governing documents"
    [added] = effects.audit("setup.governing_document_added")
    assert added.actor_id == world.user(who).pk and added.metadata == {"kind": "declaration"}
    from core.scoping import system_access

    with system_access("persona owner documents"):
        assert Document.objects.for_user(world.user("sole_owner")).filter(pk=document.pk).exists()


@pytest.mark.scenario("setup.governing_docs", persona="secretary")
def test_c_the_same_kind_listed_again_is_a_new_version_of_the_same_document(
    world, as_, c_declaration
):
    from community import docread
    from documents.models import Category, Document

    as_("secretary").post(
        _c_step(), {"docs_action": "upload", "kind": "declaration", "file": _c_declaration()}
    )
    document = docread.sources().single["declaration"]
    assert document.pk == c_declaration.pk and document.versions.count() == 2
    assert len(_c_rows(Document, category=Category.GOVERNING)) == 1
    assert "version 2" in as_("secretary").get(_c_step()).content.decode()


@pytest.mark.scenario("setup.governing_docs")
@pytest.mark.parametrize("who", C_SIGNED_NOT_BOARD)
def test_c_a_login_off_the_board_gets_403_on_the_step_and_nothing_is_listed_read_or_decided(
    world, as_, effects, c_proposal, who
):
    from community.models import DocumentReading, GoverningSource, RuleProposalDecision

    client = as_(who)
    readings = len(_c_rows(DocumentReading))
    effects.mark()
    assert client.get(_c_step()).status_code == 403
    for url, data in (
        (_c_step(), {"docs_action": "upload", "kind": "bylaws", "file": _c_declaration()}),
        (_c_step(), {"docs_action": "read"}),
        (
            _c_step("late_fees"),
            {
                "proposal_action": f"confirm:{c_proposal.pk}",
                f"proposal-{c_proposal.pk}-value": "25.00",
            },
        ),
        (_c_step("late_fees"), {"proposal_action": f"reject:{c_proposal.pk}"}),
    ):
        with (
            mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"),
            mock.patch("core.ai.paid_key", return_value=True),
        ):
            assert client.post(url, data).status_code == 403, (who, data)
    assert _c_rows(GoverningSource, kind="bylaws") == []
    assert len(_c_rows(DocumentReading)) == readings
    assert _c_rows(RuleProposalDecision, proposal=c_proposal) == []
    assert _c_rule() is None
    assert [e for e in effects.audit() if e.action.startswith("setup.")] == []


@pytest.mark.scenario("setup.governing_docs")
@pytest.mark.parametrize("who", C_SENT_AWAY)
def test_c_a_visitor_without_a_session_is_sent_away_from_the_documents_step(
    world, client_factory, who
):
    from community.models import GoverningSource

    _c_sent_away(
        world, client_factory, who, "post", _c_step(),
        {"docs_action": "upload", "kind": "declaration", "file": _c_declaration()},
    )  # fmt: skip
    assert _c_rows(GoverningSource) == []


@pytest.mark.scenario("setup.governing_docs", persona="president")
# The Gemini key is a server credential, not a variants.py setting: a local parametrize.
@pytest.mark.parametrize("key", ["absent", "present"])
def test_c_reading_needs_the_gemini_key_and_with_it_is_queued_for_the_worker(
    world, as_, effects, c_declaration, key
):
    from community.models import DocumentReading

    api_key = "TESTONLY-gemini" if key == "present" else None
    effects.mark()
    with (
        mock.patch("core.ai.api_key", return_value=api_key),
        mock.patch("core.ai.paid_key", return_value=True),
        mock.patch("community.tasks.read_governing_documents.defer") as defer,
    ):
        page = as_("president").get(_c_step()).content.decode()
        response = as_("president").post(_c_step(), {"docs_action": "read"})
        effects.flush()
    if key == "absent":
        assert 'data-testid="setup-documents-no-key"' in page
        assert "needs the Gemini key" in page
        assert _c_rows(DocumentReading) == [] and not defer.called
        assert effects.audit("setup.document_reading_requested") == []
    else:
        assert "Read the documents and propose settings" in page
        assert response.status_code == 302
        [reading] = _c_rows(DocumentReading)
        assert reading.state == DocumentReading.State.QUEUED
        assert reading.requested_by_id == world.user("president").pk
        defer.assert_called_once_with(reading_id=reading.pk)
        [requested] = effects.audit("setup.document_reading_requested")
        assert requested.metadata == {"documents": 1}
    assert "Google Gemini" in page


@pytest.mark.scenario("setup.governing_docs", persona="president")
def test_c_the_reading_keeps_only_known_rules_and_checks_each_quote_against_the_document(
    world, effects, c_declaration
):
    from community import docread
    from community.models import DocumentReading, RuleProposal

    with (
        mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"),
        mock.patch("core.ai.paid_key", return_value=True),
    ):
        reading = docread.request_reading(actor=world.user("president"))
    effects.mark()
    _c_run_reading(
        reading,
        [
            _c_item(),
            _c_item(key="no.such.rule"),
            _c_item(key="arc.decision_days", value="45", quote="Not in the document at all"),
        ],
    )
    reading.refresh_from_db()
    assert reading.state == DocumentReading.State.DONE
    proposals = {p.key: p for p in _c_rows(RuleProposal, reading=reading)}
    assert "no.such.rule" not in proposals and reading.dropped >= 1
    late = proposals["late_fee.cents"]
    assert (late.value, late.quote_check) == ("2500", RuleProposal.QuoteCheck.FOUND)
    if "arc.decision_days" in proposals:
        assert proposals["arc.decision_days"].quote_check == RuleProposal.QuoteCheck.NOT_FOUND
    [done] = effects.audit("setup.document_reading_done")
    assert done.metadata["outcome"] == "done"
    assert _C_QUOTE not in json.dumps(done.metadata)


@pytest.mark.scenario("setup.governing_docs")
@pytest.mark.parametrize("who", P.BOARD)
def test_c_a_board_member_confirms_the_proposal_and_the_rule_is_saved_with_its_citation(
    world, as_, effects, c_proposal, who
):
    from community import docread
    from community.models import RuleProposalDecision

    page = as_(who).get(_c_step("late_fees")).content.decode()
    assert 'data-proposal-key="late_fee.cents"' in page and "From the governing documents" in page
    effects.mark()
    response = as_(who).post(
        _c_step("late_fees"),
        {
            "proposal_action": f"confirm:{c_proposal.pk}",
            f"proposal-{c_proposal.pk}-value": "25.00",
            f"proposal-{c_proposal.pk}-citation": c_proposal.citation,
        },
    )
    assert response.status_code == 302 and response["Location"].endswith("#rule-late_fee.cents")
    rule = _c_rule()
    assert (rule.value, rule.citation) == ("2500", c_proposal.citation)
    assert rule.updated_by_id == world.user(who).pk
    [decision] = _c_rows(RuleProposalDecision, proposal=c_proposal)
    assert (decision.action, decision.by_id) == ("confirmed", world.user(who).pk)
    [confirmed] = effects.audit("setup.rule_proposal_confirmed")
    assert confirmed.actor_id == world.user(who).pk
    assert confirmed.metadata["key"] == "late_fee.cents" and confirmed.metadata["edited"] is False
    assert _C_QUOTE not in json.dumps([e.metadata for e in effects.audit()])
    with pytest.raises(docread.DocReadError, match="already"):
        docread.confirm(c_proposal, actor=world.user("president"))  # once only (service)


@pytest.mark.scenario("setup.governing_docs", persona="director")
def test_c_a_board_member_edits_the_value_then_confirms_and_the_edit_is_recorded(
    world, as_, effects, c_proposal
):
    from community.models import RuleProposalDecision

    effects.mark()
    as_("director").post(
        _c_step("late_fees"),
        {
            "proposal_action": f"confirm:{c_proposal.pk}",
            f"proposal-{c_proposal.pk}-value": "30.00",
            f"proposal-{c_proposal.pk}-citation": "Declaration §6.3 as amended",
        },
    )
    rule = _c_rule()
    assert (rule.value, rule.citation) == ("3000", "Declaration §6.3 as amended")
    [decision] = _c_rows(RuleProposalDecision, proposal=c_proposal)
    assert (decision.action, decision.value) == ("edited", "3000")
    assert effects.audit("setup.rule_proposal_confirmed")[0].metadata["edited"] is True


@pytest.mark.scenario("setup.governing_docs", persona="treasurer")
def test_c_a_bad_value_shows_the_error_beside_the_proposal_and_saves_nothing(
    world, as_, effects, c_proposal
):
    from community.models import RuleProposalDecision

    effects.mark()
    response = as_("treasurer").post(
        _c_step("late_fees"),
        {
            "proposal_action": f"confirm:{c_proposal.pk}",
            f"proposal-{c_proposal.pk}-value": "twelve",
        },
    )
    assert response.status_code == 200
    assert "Enter the amount in dollars" in response.content.decode()
    assert _c_rule() is None
    assert _c_rows(RuleProposalDecision, proposal=c_proposal) == []
    assert effects.audit("setup.rule_proposal_confirmed") == []


@pytest.mark.scenario("setup.governing_docs", persona="treasurer")
def test_c_a_board_member_rejects_the_proposal_and_no_rule_changes(world, as_, effects, c_proposal):
    from community.models import RuleProposalDecision

    effects.mark()
    as_("treasurer").post(_c_step("late_fees"), {"proposal_action": f"reject:{c_proposal.pk}"})
    [decision] = _c_rows(RuleProposalDecision, proposal=c_proposal)
    assert (decision.action, decision.by_id) == ("rejected", world.user("treasurer").pk)
    assert _c_rule() is None
    [rejected] = effects.audit("setup.rule_proposal_rejected")
    assert rejected.metadata == {"key": "late_fee.cents"}


@pytest.fixture
def c_dual_rule(world):
    """Set-up: the board's two-approval threshold for invoices at $2,000 (the
    community settings service), before any setup-mode variant applies."""
    from community import services

    services.set_rule(
        key="invoice.dual_approval_cents",
        value="200000",
        citation="Board resolution (persona)",
        actor=world.user("president"),
    )


@pytest.mark.scenario("setup.governing_docs", persona="president")
@variants.cases("setup.governing_docs")
def test_c_a_proposal_that_loosens_a_control_is_saved_alone_only_in_setup_mode(
    world, as_, effects, c_dual_rule, c_declaration, variant
):
    from community import docread
    from community.models import RuleProposal, RuleProposalDecision

    with (
        mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"),
        mock.patch("core.ai.paid_key", return_value=True),
    ):
        reading = docread.request_reading(actor=world.user("president"))  # set-up
    _c_run_reading(
        reading, [_c_item(key="invoice.dual_approval_cents", value="9000.00", confidence=95)]
    )
    [proposal] = _c_rows(RuleProposal, reading=reading)
    effects.mark()
    response = as_("president").post(
        _c_step("books"),
        {
            "proposal_action": f"confirm:{proposal.pk}",
            f"proposal-{proposal.pk}-value": "9000.00",
            f"proposal-{proposal.pk}-citation": proposal.citation,
        },
    )
    decisions = _c_rows(RuleProposalDecision, proposal=proposal)
    if variant["setup_mode"] == "on":  # D112: the president's fresh check stands in
        assert response.status_code == 302
        assert _c_rule("invoice.dual_approval_cents").value == "900000"
        assert [d.action for d in decisions] == ["confirmed"]
        assert effects.audit("setup_mode.approved_alone")
    else:  # a loosening waits for a second board member in Community settings
        assert response.status_code == 200
        assert "loosens a control" in response.content.decode()
        assert _c_rule("invoice.dual_approval_cents").value == "200000"
        assert decisions == []
        assert effects.audit("setup.rule_proposal_confirmed") == []


@pytest.mark.scenario("setup.governing_docs", persona="president")
def test_c_proposals_and_decisions_cannot_be_changed_or_deleted(world, as_, effects, c_proposal):
    from community.models import RuleProposal, RuleProposalDecision
    from core.append_only import AppendOnlyError

    as_("president").post(_c_step("late_fees"), {"proposal_action": f"reject:{c_proposal.pk}"})
    [decision] = _c_rows(RuleProposalDecision, proposal=c_proposal)
    effects.mark()
    with pytest.raises(AppendOnlyError):
        RuleProposal.objects.filter(pk=c_proposal.pk).update(value="1")
    with pytest.raises(AppendOnlyError):
        RuleProposalDecision.objects.filter(pk=decision.pk).update(action="confirmed")
    with pytest.raises(AppendOnlyError):
        decision.delete()
    [again] = _c_rows(RuleProposalDecision, proposal=c_proposal)
    assert again.action == "rejected"
    [proposal] = _c_rows(RuleProposal, pk=c_proposal.pk)
    assert proposal.value == c_proposal.value
    assert effects.nothing_changed(), effects.changes()


# ==============================================================================================
# Part D: nominations and paper voting notices, resolution reads and the daily summary, staff contact changes, the seller's notice, expense claims
# ==============================================================================================


# Probed per persona on 0.83.0 (notes_d.md has the decision table).
D_NOT_OWNERS_403 = ["manager", "auditor", "sysadmin", "former_owner", "tenant", "authorized"]
D_NOT_BOARD_403 = [
    "manager",
    "auditor",
    "sysadmin",
    "arc_reviewer",
    "committee_chair",
    "two_lots",
    "joint_a",
    "paper_owner",
    "phone_only",
    "buyer",
    "former_owner",
    "tenant",
    "authorized",
    "view_only",
]
D_CLAIMANTS = ["committee_chair", "committee_member", "other_committee", *P.BOARD]
D_NOT_CLAIMANTS_403 = [
    "manager",
    "auditor",
    "sysadmin",
    "arc_reviewer",
    "sole_owner",
    "joint_a",
    "two_lots",
    "phone_only",
    "paper_owner",
    "buyer",
    "joint_b",
    "mixed_sole",
    "mixed_joint",
    "autopay_owner",
    "credit_owner",
    "arrears_owner",
    "former_owner",
    "tenant",
    "authorized",
    "view_only",
]


# --- Shared helpers and fixtures ---------------------------------------------------------------


@pytest.fixture(autouse=True)
def d_clock(request, world):
    """Part D's scenarios (``test_d_*``): freeze the clock at the moment the test
    starts (after the world is built): what the test reads as now and today
    cannot move under it. The other parts pass their own dates."""
    if not request.node.name.startswith("test_d_"):
        yield None
        return
    import time_machine

    with time_machine.travel(timezone.now(), tick=False) as traveller:
        yield traveller


def _d_sys(reason="persona area d"):
    from core.scoping import system_access

    return system_access(reason)


def _d_to_sign_in(response) -> bool:
    return response.status_code == 302 and response["Location"].startswith(reverse("account_login"))


def _d_titles(world, who):
    from core import my_items

    return [i.title for i in my_items.items_for(world.user(who))]


def _d_feature(key, on):
    from core import features
    from core.policy import SYSTEM

    features.set_feature(key, on, actor=SYSTEM)


def _d_when(dt):
    return timezone.localtime(dt).strftime("%Y-%m-%dT%H:%M")


def _d_held():
    from comms.models import HeldMessage

    with _d_sys():
        return HeldMessage.objects.count()


# --- 1. Board nominations (nominations_060) ----------------------------------------------------


@pytest.fixture
def d_election(world, d_clock):
    """Set-up (the Voting page's New election is governance_streamline's):
    an election at the annual meeting, nominations closing in five days."""
    from governance import elections
    from governance import services as gov

    president = world.user("president")
    meeting = gov.create_meeting(
        title="Annual meeting (persona)",
        kind="annual",
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=20),
        actor=president,
    )
    return elections.create_election(
        title="2027 board election (persona)",
        seats=2,
        meeting=meeting,
        nominations_close_at=timezone.now() + datetime.timedelta(days=5),
        actor=president,
    )


def _d_candidates(election):
    from governance.models import Candidate

    with _d_sys():
        return list(Candidate.objects.unscoped("test").filter(election=election).order_by("id"))


def _d_candidate(election, world, who):
    from governance.models import Candidate

    with _d_sys():
        return Candidate.objects.unscoped("test").get(election=election, person=world[who].person)


def _d_nominated(world, election, nominee, by):
    """Set-up: a nomination already made (the page is walked in its own test)."""
    from governance import elections

    return elections.nominate(election, person=world[nominee].person, actor=world.user(by))


def _d_post(as_, who, election, action, data=None):
    return as_(who).post(reverse("election_action", args=[election.pk, action]), data or {})


D_NOMINATORS = [k for k in P.OWNER_LOGINS if k != "credit_owner"]


@pytest.mark.scenario("election.nominations")
@pytest.mark.parametrize("who", D_NOMINATORS)
def test_d_an_owner_nominates_another_owner_who_is_emailed_and_asked_on_my_items(
    world, as_, effects, d_election, who
):
    from governance import elections

    response = _d_post(
        as_,
        who,
        d_election,
        "nominate",
        {"person": world["credit_owner"].person.pk, "statement": "Knows the budget"},
    )
    assert response.status_code == 302
    assert response["Location"] == reverse("election_detail", args=[d_election.pk])
    [cand] = _d_candidates(d_election)
    assert cand.person_id == world["credit_owner"].person.pk
    assert cand.nominated_by_id == world.user(who).pk
    assert (cand.accepted, cand.withdrawn, cand.statement) == (False, False, "Knows the budget")
    # One email, to the nominee only, with the facts of the nomination.
    [msg] = effects.emails
    assert msg.to == [world["credit_owner"].email]
    assert "nominat" in msg.subject.lower()
    for fact in (
        world[who].person.display_name,
        "2027 board election (persona)",
        "Annual meeting (persona)",
        "Knows the budget",
        elections._when(d_election.nominations_close_at),
        reverse("election_detail", args=[d_election.pk]),
    ):
        assert fact in msg.body, fact
    [event] = effects.audit("election.nominated")
    assert event.actor_id == world.user(who).pk
    assert event.metadata == {
        "person_id": world["credit_owner"].person.pk,
        "candidate_id": cand.pk,
        "emailed": True,
    }
    # The nominee is asked on My items, due when nominations close.
    from core import my_items

    [item] = [
        i
        for i in my_items.items_for(world.user("credit_owner"))
        if i.url.startswith(reverse("election_detail", args=[d_election.pk]))
    ]
    assert item.due == timezone.localdate(d_election.nominations_close_at)
    assert item.title not in _d_titles(world, who)


@pytest.mark.scenario("election.nominations")
@pytest.mark.parametrize("who", ["sole_owner", "arc_reviewer", "buyer", "director"])
def test_d_an_owner_who_nominates_themselves_is_accepted_and_nobody_is_emailed(
    world, as_, effects, d_election, who
):
    assert _d_post(as_, who, d_election, "nominate").status_code == 302
    [cand] = _d_candidates(d_election)
    assert cand.person_id == world[who].person.pk and cand.accepted is True
    assert effects.emails == []
    [event] = effects.audit("election.nominated")
    assert event.metadata["emailed"] is False


@pytest.mark.scenario("election.nominations")
@pytest.mark.parametrize("who", [*D_NOT_OWNERS_403, "view_only"])
def test_d_staff_tenants_contacts_and_former_owners_cannot_nominate_403(
    world, as_, effects, d_election, who
):
    response = _d_post(as_, who, d_election, "nominate", {"person": world["sole_owner"].person.pk})
    assert response.status_code == 403
    assert _d_candidates(d_election) == []
    assert effects.emails == [] and effects.audit("election.nominated") == []


@pytest.mark.scenario("election.nominations", persona="anonymous")
def test_d_a_visitor_who_is_not_signed_in_is_sent_to_sign_in_and_nominates_nobody(
    world, as_, d_election
):
    response = _d_post(
        as_, "anonymous", d_election, "nominate", {"person": world["sole_owner"].person.pk}
    )
    assert _d_to_sign_in(response)
    assert _d_candidates(d_election) == []


@pytest.mark.scenario("election.nominations")
@pytest.mark.parametrize(
    "who", ["sole_owner", "joint_b", "mixed_sole", "paper_owner", "phone_only", "credit_owner"]
)
def test_d_the_nominee_accepts_and_the_nominator_is_emailed(world, as_, effects, d_election, who):
    cand = _d_nominated(world, d_election, who, "two_lots")
    effects.mark()
    response = _d_post(as_, who, d_election, "accept", {"candidate": cand.pk})
    assert response.status_code == 302
    cand.refresh_from_db()
    assert (cand.accepted, cand.withdrawn) == (True, False)
    [msg] = effects.emails
    assert msg.to == [world["two_lots"].email]
    assert "accept" in msg.subject.lower()
    assert world[who].person.display_name in msg.body + msg.subject
    [event] = effects.audit("election.candidate_accepted")
    assert event.actor_id == world.user(who).pk and event.metadata == {"candidate_id": cand.pk}
    assert not [t for t in _d_titles(world, who) if "nomination" in t.lower()]


@pytest.mark.scenario("election.nominations")
@pytest.mark.parametrize("who", ["joint_b", "mixed_joint", "paper_owner"])
def test_d_the_nominee_declines_leaves_the_ballot_and_the_nominator_is_emailed(
    world, as_, effects, d_election, who
):
    from governance import elections

    cand = _d_nominated(world, d_election, who, "two_lots")
    effects.mark()
    assert _d_post(as_, who, d_election, "withdraw", {"candidate": cand.pk}).status_code == 302
    cand.refresh_from_db()
    assert (cand.accepted, cand.withdrawn) == (False, True)
    assert not elections.ballot_candidates(d_election).filter(pk=cand.pk).exists()
    [msg] = effects.emails
    assert msg.to == [world["two_lots"].email] and "declin" in msg.subject.lower()
    [event] = effects.audit("election.candidate_declined")
    assert event.actor_id == world.user(who).pk and event.metadata["candidate_id"] == cand.pk


D_ANSWER_ACTIONS = ("accept", "withdraw", "remind")


@pytest.mark.scenario("election.nominations")
@pytest.mark.parametrize("who", D_NOT_BOARD_403)
@pytest.mark.parametrize("action", D_ANSWER_ACTIONS)
def test_d_nobody_but_the_nominee_or_the_board_answers_or_reminds_403(
    world, as_, effects, d_election, who, action
):
    """The nominator (two_lots), other owners, household contacts, a former
    owner and staff: 403, the nomination unchanged, nobody emailed."""
    cand = _d_nominated(world, d_election, "sole_owner", "two_lots")
    as_(who)  # signed in before the mark: only the step's own effects count
    effects.mark()
    response = _d_post(as_, who, d_election, action, {"candidate": cand.pk})
    assert response.status_code == 403
    cand.refresh_from_db()
    assert (cand.accepted, cand.withdrawn, cand.reminded_at) == (False, False, None)
    assert effects.emails == []
    # Nothing recorded about the election (a sysadmin's request is audited as such).
    assert [e.action for e in effects.audit() if e.action.startswith("election.")] == []


@pytest.mark.scenario("election.nominations")
@pytest.mark.parametrize("who", P.BOARD)
def test_d_a_board_member_records_a_nominees_written_acceptance(
    world, as_, effects, d_election, who
):
    cand = _d_nominated(world, d_election, "sole_owner", "two_lots")
    effects.mark()
    assert _d_post(as_, who, d_election, "accept", {"candidate": cand.pk}).status_code == 302
    cand.refresh_from_db()
    assert cand.accepted is True
    [msg] = effects.emails
    assert msg.to == [world["two_lots"].email]
    [event] = effects.audit("election.candidate_accepted")
    assert event.actor_id == world.user(who).pk


@pytest.mark.scenario("election.nominations")
@pytest.mark.parametrize(
    ("who", "other"),
    [
        ("president", "treasurer"),
        ("treasurer", "secretary"),
        ("secretary", "director"),
        ("director", "president"),
    ],
)
def test_d_another_board_member_reminds_a_nominee_once_a_day(
    world, as_, effects, d_election, d_clock, who, other
):
    cand = _d_nominated(world, d_election, "sole_owner", "two_lots")
    effects.mark()
    assert _d_post(as_, who, d_election, "remind", {"candidate": cand.pk}).status_code == 302
    cand.refresh_from_db()
    assert cand.reminded_at == timezone.now()
    [msg] = effects.emails
    assert msg.to == [world["sole_owner"].email]
    assert "2027 board election (persona)" in msg.body
    [event] = effects.audit("election.nominee_reminded")
    assert event.actor_id == world.user(who).pk and event.metadata == {"candidate_id": cand.pk}
    # Within the day: refused, nobody emailed again (another board member too).
    d_clock.shift(datetime.timedelta(hours=23))
    effects.mark()
    _d_post(as_, other, d_election, "remind", {"candidate": cand.pk})
    assert effects.emails == [] and effects.audit("election.nominee_reminded") == []
    # A day later: allowed again.
    d_clock.shift(datetime.timedelta(hours=2))
    _d_post(as_, other, d_election, "remind", {"candidate": cand.pk})
    assert [m.to for m in effects.emails] == [[world["sole_owner"].email]]


@pytest.mark.scenario("election.nominations")
@pytest.mark.parametrize("who", P.BOARD)
@pytest.mark.parametrize("action", D_ANSWER_ACTIONS)
def test_d_a_board_member_who_stands_takes_no_step_for_another_nominee_and_is_audited(
    world, as_, effects, d_election, who, action
):
    """D65/D87: a live nomination keeps a board member from acting for the
    other nominees; the refusal is audited and nothing changes."""
    from core import conflicts

    _d_nominated(world, d_election, who, who)
    cand = _d_nominated(world, d_election, "sole_owner", "two_lots")
    effects.mark()
    response = _d_post(as_, who, d_election, action, {"candidate": cand.pk})
    assert response.status_code == 302  # back to the page with the reason
    cand.refresh_from_db()
    assert (cand.accepted, cand.withdrawn, cand.reminded_at) == (False, False, None)
    assert effects.emails == []
    [refusal] = effects.audit(conflicts.AUDIT_ACTION)
    assert refusal.actor_id == world.user(who).pk
    assert refusal.metadata["area"] == "election" and refusal.metadata["action"] == action


@pytest.mark.scenario("election.nominations")
@pytest.mark.parametrize("who", ["president", "director"])
def test_d_a_board_member_who_stands_cannot_open_voting_and_another_can(world, as_, effects, who):
    """Local variant (a field of the election, not a setting the variant fixture
    sets): no nominations close date, so voting may open at once."""
    from core import conflicts
    from governance import elections
    from governance.models import Election

    e = elections.create_election(  # set-up
        title="Special election (persona)", seats=1, actor=world.user("president")
    )
    _d_nominated(world, e, who, who)
    window = {
        "opens_at": _d_when(timezone.now() + datetime.timedelta(minutes=1)),
        "closes_at": _d_when(timezone.now() + datetime.timedelta(days=8)),
    }
    effects.mark()
    response = _d_post(as_, who, e, "open", window)
    assert response.status_code == 200  # the form again, with the reason
    with _d_sys():
        assert Election.objects.get(pk=e.pk).state == "nominations"
    [refusal] = effects.audit(conflicts.AUDIT_ACTION)
    assert refusal.metadata["action"] == "open" and refusal.actor_id == world.user(who).pk
    other = "treasurer"
    assert _d_post(as_, other, e, "open", window).status_code == 302
    with _d_sys():
        assert Election.objects.get(pk=e.pk).state == "voting"


@pytest.mark.scenario("election.nominations", persona="president")
def test_d_when_the_whole_board_stands_one_of_them_opens_voting(world, as_, effects):
    """D-ALL-STAND: nobody else could, so a candidate may."""
    from governance import elections
    from governance.models import Election

    e = elections.create_election(  # set-up
        title="Whole board election (persona)", seats=3, actor=world.user("president")
    )
    for who in P.BOARD:
        _d_nominated(world, e, who, who)
    assert elections.whole_board_stands(e)
    window = {
        "opens_at": _d_when(timezone.now() + datetime.timedelta(minutes=1)),
        "closes_at": _d_when(timezone.now() + datetime.timedelta(days=8)),
    }
    effects.mark()
    assert _d_post(as_, "president", e, "open", window).status_code == 302
    with _d_sys():
        assert Election.objects.get(pk=e.pk).state == "voting"
    [opened] = effects.audit("election.voting_opened")
    assert opened.metadata["all_candidates"] is True


@pytest.mark.scenario("election.nominations", persona="treasurer")
def test_d_voting_cannot_open_before_the_nominations_close_date(world, as_, effects, d_election):
    """Local variant (a field of the election, not a setting): a nominations
    close date set five days ahead."""
    from governance.models import Election

    _d_nominated(world, d_election, "sole_owner", "sole_owner")
    response = _d_post(
        as_,
        "treasurer",
        d_election,
        "open",
        {
            "opens_at": _d_when(timezone.now() + datetime.timedelta(minutes=1)),
            "closes_at": _d_when(timezone.now() + datetime.timedelta(days=8)),
        },
    )
    assert response.status_code == 200
    with _d_sys():
        assert Election.objects.get(pk=d_election.pk).state == "nominations"
    assert effects.audit("election.voting_opened") == []


@pytest.mark.scenario("election.nominations")
@pytest.mark.parametrize("who", P.BOARD)
def test_d_a_board_member_moves_the_nominations_close_later_and_live_nominees_are_emailed(
    world, as_, effects, d_election, who
):
    from governance.models import Election

    _d_nominated(world, d_election, "joint_a", "two_lots")
    declined = _d_nominated(world, d_election, "credit_owner", "two_lots")
    from governance import elections

    elections.withdraw_candidate(declined, actor=world.user("credit_owner"))  # set-up
    effects.mark()
    later = timezone.now() + datetime.timedelta(days=9)
    response = _d_post(
        as_, who, d_election, "nominations", {"nominations_close_at": _d_when(later)}
    )
    assert response.status_code == 302
    with _d_sys():
        e = Election.objects.get(pk=d_election.pk)
    assert _d_when(e.nominations_close_at) == _d_when(later)
    assert e.nominations_extended_at == timezone.now()
    assert [m.to for m in effects.emails] == [[world["joint_a"].email]]
    assert elections._when(e.nominations_close_at) in effects.emails[0].body
    [event] = effects.audit("election.nominations_extended")
    assert event.actor_id == world.user(who).pk and event.metadata == {"nominees_told": 1}


@pytest.mark.scenario("election.nominations", persona="secretary")
def test_d_the_nominations_close_is_never_moved_earlier(world, as_, effects, d_election):
    from governance.models import Election

    before = d_election.nominations_close_at
    earlier = timezone.now() + datetime.timedelta(days=2)
    response = _d_post(
        as_, "secretary", d_election, "nominations", {"nominations_close_at": _d_when(earlier)}
    )
    assert response.status_code == 200
    with _d_sys():
        e = Election.objects.get(pk=d_election.pk)
    assert e.nominations_close_at == before and e.nominations_extended_at is None
    assert effects.emails == [] and effects.audit("election.nominations_extended") == []


@pytest.mark.scenario("election.nominations")
@pytest.mark.parametrize("who", D_NOT_BOARD_403)
def test_d_nobody_but_the_board_moves_the_nominations_close_403(
    world, as_, effects, d_election, who
):
    from governance.models import Election

    later = timezone.now() + datetime.timedelta(days=9)
    response = _d_post(
        as_, who, d_election, "nominations", {"nominations_close_at": _d_when(later)}
    )
    assert response.status_code == 403
    with _d_sys():
        assert Election.objects.get(pk=d_election.pk).nominations_extended_at is None
    assert effects.emails == []


@pytest.mark.scenario("election.nominations")
@pytest.mark.parametrize("who", ["president", "sole_owner"])
@variants.cases("election.nominations", group=0)
def test_d_the_election_pages_answer_only_while_elections_are_switched_on(
    world, as_, effects, d_election, who, variant
):
    """Variant: feature elections on (the nomination is recorded and the
    nominee emailed) and off (every election page is 404, nothing recorded)."""
    on = variant.on("feature:elections")
    client = as_(who)
    effects.mark()
    page = client.get(reverse("election_detail", args=[d_election.pk]))
    assert page.status_code == (200 if on else 404)
    response = _d_post(as_, who, d_election, "nominate", {"person": world["joint_a"].person.pk})
    assert response.status_code == (302 if on else 404)
    persons = [c.person_id for c in _d_candidates(d_election)]
    assert persons == ([world["joint_a"].person.pk] if on else [])
    assert [m.to for m in effects.emails] == ([[world["joint_a"].email]] if on else [])


@pytest.mark.scenario("election.nominations", persona="two_lots")
@pytest.mark.parametrize("nominee", ["sole_owner", "director"])
@variants.cases("election.nominations", group=1)
def test_d_a_nominee_email_is_held_during_the_mail_hold_unless_the_nominee_is_on_the_board(
    world, as_, effects, d_election, nominee, variant
):
    """Variant: the pre-launch message hold (D173). The nomination is recorded in
    every state; while the hold is on (production stage) an owner's email is
    held and counted and a board member's goes out; off production, or once
    the board opens mail, both go out."""
    delivered = variant["mail_hold"] != "held" or nominee in P.BOARD
    before = _d_held()
    response = _d_post(
        as_, "two_lots", d_election, "nominate", {"person": world[nominee].person.pk}
    )
    assert response.status_code == 302
    assert [c.person_id for c in _d_candidates(d_election)] == [world[nominee].person.pk]
    assert bool(effects.emailed(nominee)) is delivered
    assert _d_held() == before + (0 if delivered else 1)


# --- 2. Paper voting notices (nominations_060) -------------------------------------------------


def _d_voting_batches():
    from comms.models import Mailing, MailingKind

    with _d_sys():
        return list(Mailing.objects.filter(kind=MailingKind.VOTING).order_by("id"))


def _d_window():
    return {
        "opens_at": _d_when(timezone.now() + datetime.timedelta(minutes=1)),
        "closes_at": _d_when(timezone.now() + datetime.timedelta(days=8)),
    }


@pytest.fixture
def d_vote(world):
    """Set-up: a formal vote drafted by the president (opening is walked)."""
    from governance import services as gov
    from governance.models import VoteKind

    return gov.create_vote(
        title="Repave the pond path (persona)",
        kind=VoteKind.FORMAL,
        options=["Yes", "No"],
        actor=world.user("president"),
    )


@pytest.fixture
def d_open_election(world, d_clock):
    """Set-up: an election with one accepted candidate, voting open."""
    from governance import elections

    president = world.user("president")
    e = elections.create_election(title="Special election (persona)", seats=1, actor=president)
    elections.nominate(e, person=world["credit_owner"].person, actor=world.user("credit_owner"))
    return elections.open_voting(
        e,
        opens_at=timezone.now(),
        closes_at=timezone.now() + datetime.timedelta(days=8),
        actor=president,
    )


@pytest.mark.scenario("vote.paper_notices")
@pytest.mark.parametrize("who", P.BOARD)
def test_d_opening_a_formal_vote_prepares_one_letter_for_each_home_no_ballot_email_reaches(
    world, as_, effects, d_vote, who
):
    """The home of the long-time owner without a login is reached through the
    board member on its deed, so only the paper owner without a login gets a
    letter."""
    response = as_(who).post(reverse("vote_action", args=[d_vote.pk, "open"]), _d_window())
    assert response.status_code == 302
    [mailing] = _d_voting_batches()
    assert mailing.shared_values == {"vote_id": d_vote.pk}
    assert [g["lot"] for g in mailing.groups] == [world.lots["paper_no_login"].pk]
    assert [g["people"] for g in mailing.groups] == [[world["paper_no_login"].person.pk]]
    assert (mailing.homes_count, mailing.letters_count) == (1, 1)
    assert "Repave the pond path (persona)" in mailing.body
    [event] = effects.audit("vote.paper_notices_prepared")
    assert event.actor_id == world.user(who).pk
    assert event.metadata == {"kind": "vote", "homes": 1}


@pytest.mark.scenario("vote.paper_notices")
@pytest.mark.parametrize("who", [*P.OWNERS, "household_no_login"])
def test_d_only_a_home_without_an_owner_login_gets_a_voting_notice_letter(world, as_, d_vote, who):
    """Per persona: the letter goes to a home no ballot email reaches (no
    current owner with a login and an email); every other home, and anyone
    not on a deed, gets none."""
    as_("president").post(reverse("vote_action", args=[d_vote.pk, "open"]), _d_window())
    [mailing] = _d_voting_batches()
    people = {pid for g in mailing.groups for pid in g["people"]}
    assert (world[who].person.pk in people) is (who == "paper_no_login")


@pytest.mark.scenario("vote.paper_notices", persona="paper_owner")
@variants.cases("vote.paper_notices", target="paper_owner")
def test_d_the_paper_owners_notice_choice_does_not_give_them_a_voting_letter(
    world, as_, d_vote, variant
):
    """Variant: the paper owner's own notice choice, email or paper. A voting
    letter goes only to a home no ballot email reaches; the paper owner has a
    login, so their home gets the ballot email and no letter either way."""
    response = as_("president").post(reverse("vote_action", args=[d_vote.pk, "open"]), _d_window())
    assert response.status_code == 302
    [mailing] = _d_voting_batches()
    assert world.lots["paper_owner"].pk not in [g["lot"] for g in mailing.groups]
    assert [g["lot"] for g in mailing.groups] == [world.lots["paper_no_login"].pk]


@pytest.mark.scenario("vote.paper_notices", persona="president")
def test_d_the_printed_voting_notice_names_the_owner_the_home_and_the_vote(world, as_, d_vote):
    from core.tests.pdftext import pdf_text

    as_("president").post(reverse("vote_action", args=[d_vote.pk, "open"]), _d_window())
    [mailing] = _d_voting_batches()
    response = as_("president").get(reverse("paper_mail_letters", args=[mailing.pk]))
    assert response.status_code == 200 and response["Content-Type"] == "application/pdf"
    data = b"".join(response.streaming_content) if response.streaming else response.content
    text = pdf_text(data)
    assert world["paper_no_login"].person.display_name in text
    assert world.lots["paper_no_login"].street_address in text
    assert "Repave the pond path (persona)" in text


@pytest.mark.scenario("vote.paper_notices")
@pytest.mark.parametrize("who", D_NOT_BOARD_403)
def test_d_nobody_but_the_board_opens_a_vote_and_no_batch_is_made_403(
    world, as_, effects, d_vote, who
):
    from governance.models import Vote

    response = as_(who).post(reverse("vote_action", args=[d_vote.pk, "open"]), _d_window())
    assert response.status_code == 403
    with _d_sys():
        assert Vote.objects.get(pk=d_vote.pk).status == "draft"
    assert _d_voting_batches() == [] and effects.audit("vote.paper_notices_prepared") == []


@pytest.mark.scenario("vote.paper_notices", persona="secretary")
def test_d_opening_an_election_prepares_its_own_batch(world, as_, effects):
    from governance import elections
    from governance.models import Election

    e = elections.create_election(  # set-up
        title="Special election (persona)", seats=1, actor=world.user("president")
    )
    elections.nominate(e, person=world["credit_owner"].person, actor=world.user("credit_owner"))
    assert (
        as_("secretary")
        .post(reverse("election_action", args=[e.pk, "open"]), _d_window())
        .status_code
        == 302
    )
    with _d_sys():
        assert Election.objects.get(pk=e.pk).state == "voting"
    [mailing] = _d_voting_batches()
    assert mailing.shared_values == {"election_id": e.pk}
    assert [g["lot"] for g in mailing.groups] == [world.lots["paper_no_login"].pk]
    assert "Special election (persona)" in mailing.body
    assert effects.audit("vote.paper_notices_prepared")[0].metadata == {
        "kind": "election",
        "homes": 1,
    }


D_SEND_ITEM = "Send the paper voting notices for “Special election (persona)” (1 home)"


@pytest.mark.scenario("vote.paper_notices")
@pytest.mark.parametrize(
    ("who", "asked"),
    [
        *((k, True) for k in P.BOARD),
        ("manager", True),  # the manager prints and mails Paper mail
        ("auditor", False),
        ("arc_reviewer", False),
        ("sysadmin", False),
        ("sole_owner", False),
        ("paper_owner", False),
        ("tenant", False),
    ],
)
def test_d_the_board_and_the_manager_are_asked_on_my_items_to_send_the_voting_notices(
    world, d_open_election, who, asked
):
    assert (D_SEND_ITEM in _d_titles(world, who)) is asked


@pytest.mark.scenario("vote.paper_notices")
@pytest.mark.parametrize("who", ["president", "manager"])
def test_d_marking_the_voting_notices_mailed_records_it_and_clears_my_items(
    world, as_, effects, d_open_election, who
):
    from comms.models import MailingEvent

    [mailing] = _d_voting_batches()
    response = as_(who).post(
        reverse("paper_mail_mark", args=[mailing.pk]),
        {"mailed_on": timezone.localdate().isoformat()},
    )
    assert response.status_code == 302
    with _d_sys():
        [event] = MailingEvent.objects.filter(mailing=mailing)
    assert event.recorded_by_id == world.user(who).pk
    assert event.mailed_on == timezone.localdate()
    for key in ("president", "manager"):
        assert D_SEND_ITEM not in _d_titles(world, key)


@pytest.mark.scenario("vote.paper_notices")
@pytest.mark.parametrize("who", ["auditor", "arc_reviewer", "sole_owner", "tenant"])
def test_d_people_who_do_not_send_paper_mail_cannot_mark_it_mailed_403(
    world, as_, d_open_election, who
):
    from comms.models import MailingEvent

    [mailing] = _d_voting_batches()
    response = as_(who).post(
        reverse("paper_mail_mark", args=[mailing.pk]),
        {"mailed_on": timezone.localdate().isoformat()},
    )
    assert response.status_code == 403
    with _d_sys():
        assert not MailingEvent.objects.filter(mailing=mailing).exists()
    assert D_SEND_ITEM in _d_titles(world, "president")


@pytest.mark.scenario("vote.paper_notices")
@pytest.mark.parametrize(("who", "other"), [("joint_a", "joint_b"), ("mixed_joint", "mixed_sole")])
def test_d_a_co_owners_election_ballot_emails_the_other_owner_without_the_choice(
    world, as_, effects, d_open_election, who, other
):
    cand = _d_candidate(d_open_election, world, "credit_owner")
    page = as_(who).get(reverse("election_detail", args=[d_open_election.pk])).content.decode()
    assert "data-confirm-extra=" in page  # the shared-home warning on the ballot
    effects.mark()
    response = _d_post(
        as_, who, d_open_election, "ballot", {"lot": world[who].lot.pk, "candidates": [cand.pk]}
    )
    assert response.status_code == 302
    assert effects.audit("election.ballot_cast")
    [msg] = effects.emails
    assert msg.to == [world[other].email]
    assert world[who].person.display_name in msg.body
    assert world["credit_owner"].person.display_name not in msg.body + msg.subject


@pytest.mark.scenario("vote.paper_notices", persona="sole_owner")
def test_d_a_sole_owners_election_ballot_emails_nobody(world, as_, effects, d_open_election):
    cand = _d_candidate(d_open_election, world, "credit_owner")
    effects.mark()
    _d_post(
        as_,
        "sole_owner",
        d_open_election,
        "ballot",
        {"lot": world["sole_owner"].lot.pk, "candidates": [cand.pk]},
    )
    assert effects.audit("election.ballot_cast")
    assert effects.emails == []


# --- 3. Unread resolutions (resolutions_read_060) ----------------------------------------------


@pytest.fixture
def d_resolution(world):
    """Set-up: a policy the secretary recorded today."""
    from governance import services as gov

    return gov.record_resolution(
        kind="policy",
        title="Quiet hours (persona)",
        text="Quiet hours (persona) text.",
        adopted_on=timezone.localdate(),
        actor=world.user("secretary"),
    )


def _d_reads(resolution):
    from governance.models import ResolutionRead

    with _d_sys():
        return sorted(
            ResolutionRead.objects.filter(resolution=resolution).values_list("user_id", flat=True)
        )


# Each login and the login whose badge must stay (a co-owner, a household
# member of the same account, a fellow board member or staff member).
D_READ_PARTNER = {
    "joint_a": "joint_b",
    "joint_b": "joint_a",
    "mixed_sole": "mixed_joint",
    "mixed_joint": "mixed_sole",
    "sole_owner": "tenant",
    "tenant": "sole_owner",
    "authorized": "view_only",
    "view_only": "authorized",
    "president": "treasurer",
    "treasurer": "president",
    "secretary": "director",
    "director": "secretary",
    "manager": "auditor",
    "auditor": "manager",
    "arc_reviewer": "sole_owner",
    "committee_chair": "committee_member",
    "committee_member": "committee_chair",
    "other_committee": "committee_chair",
    "two_lots": "sole_owner",
    "phone_only": "buyer",
    "buyer": "phone_only",
    "paper_owner": "sole_owner",
    "autopay_owner": "sole_owner",
    "credit_owner": "sole_owner",
    "arrears_owner": "sole_owner",
}


@pytest.mark.scenario("resolution.reads")
@pytest.mark.parametrize("who", sorted(D_READ_PARTNER))
def test_d_a_login_clears_its_own_new_badge_and_never_anyone_elses(world, as_, d_resolution, who):
    partner = D_READ_PARTNER[who]
    url = reverse("resolution_read", args=[d_resolution.pk])
    page = as_(who).get(reverse("resolutions")).content.decode()
    assert f'action="{url}"' in page and 'data-testid="resolution-unread"' in page
    response = as_(who).post(url, {"user": world.user(partner).pk})
    assert response["Location"] == f"{reverse('resolutions')}#res-{d_resolution.pk}"
    assert _d_reads(d_resolution) == [world.user(who).pk]
    assert f'action="{url}"' not in as_(who).get(reverse("resolutions")).content.decode()
    assert f'action="{url}"' in as_(partner).get(reverse("resolutions")).content.decode()


@pytest.mark.scenario("resolution.reads")
@pytest.mark.parametrize("who", ["sole_owner", "authorized"])
def test_d_clear_all_marks_every_new_resolution_for_that_login_only(world, as_, d_resolution, who):
    from governance import services as gov

    second = gov.record_resolution(  # set-up
        kind="policy",
        title="Fence height (persona)",
        text="Fence height (persona) text.",
        adopted_on=timezone.localdate(),
        actor=world.user("secretary"),
    )
    response = as_(who).post(reverse("resolutions_read_all"), {"all": "1"})
    assert response.status_code == 302
    assert _d_reads(d_resolution) == [world.user(who).pk] == _d_reads(second)


@pytest.mark.scenario("resolution.reads", persona="sole_owner")
def test_d_a_read_mark_is_never_changed_or_deleted(world, as_, d_resolution):
    """Append-only (model and trigger); no page edits a mark, so the model
    is tried directly."""
    from core.append_only import AppendOnlyError
    from governance.models import ResolutionRead

    as_("sole_owner").post(reverse("resolution_read", args=[d_resolution.pk]))
    with _d_sys():
        mark = ResolutionRead.objects.get(resolution=d_resolution)
    with pytest.raises(AppendOnlyError):
        mark.delete()
    with pytest.raises(AppendOnlyError):
        mark.save()
    assert _d_reads(d_resolution) == [world.user("sole_owner").pk]


@pytest.mark.scenario("resolution.reads")
@pytest.mark.parametrize("who", ["sysadmin", "former_owner"])
def test_d_a_login_without_community_pages_marks_nothing_404(world, as_, d_resolution, who):
    response = as_(who).post(reverse("resolution_read", args=[d_resolution.pk]))
    assert response.status_code == 404
    assert as_(who).get(reverse("resolutions")).status_code == 403
    assert _d_reads(d_resolution) == []


@pytest.mark.scenario("resolution.reads", persona="anonymous")
def test_d_a_visitor_not_signed_in_is_sent_to_sign_in_and_marks_nothing(as_, d_resolution):
    assert _d_to_sign_in(as_("anonymous").post(reverse("resolution_read", args=[d_resolution.pk])))
    assert _d_reads(d_resolution) == []


# --- 4. The owners' daily summary (resolutions_read_060) ---------------------------------------
# The summary is the worker's daily job (governance.tasks.resolution_summary): no page sends
# it, so the scenarios run ``resolution_summary.send_summaries`` as the worker does.


@pytest.fixture
def d_summary(world, d_clock):
    """The recorded start a day back, and two resolutions recorded today."""
    from governance import services as gov
    from governance.models import DailySummaryRun

    DailySummaryRun.objects.create(start=True, ran_at=timezone.now() - datetime.timedelta(days=1))
    return [
        gov.record_resolution(
            kind="resolution",
            title=title,
            text=f"{title} text.",
            adopted_on=timezone.localdate(),
            actor=world.user("secretary"),
        )
        for title in ("Pool hours (persona)", "Holiday lights (persona)")
    ]


def _d_run_summary():
    from governance import resolution_summary as summary

    return summary.send_summaries()


# Logins with an owner or account-contact role who may open Resolutions.
D_SUMMARY_EMAILED = [
    *(k for k in P.OWNER_LOGINS),
    "authorized",
    "view_only",
]
# A tenant is a household contact, not an account viewer: no summary (the
# notice of decisions goes to the owners and their account contacts).
D_SUMMARY_NOT = ["tenant", "manager", "auditor", "sysadmin", "former_owner", "unenrolled"]


@pytest.mark.scenario("resolution.daily_summary")
@pytest.mark.parametrize("who", D_SUMMARY_EMAILED)
def test_d_each_homeowner_login_gets_one_email_with_every_resolutions_link(
    world, effects, d_summary, who
):
    _d_run_summary()
    [msg] = effects.emailed(who)
    assert msg.to == [world[who].email]
    day = timezone.localdate()
    assert f"{day:%b} {day.day}, {day.year}" in msg.subject
    for r in d_summary:
        assert r.number in msg.body and r.title in msg.body
        assert reverse("resolution_open", args=[r.pk]) in msg.body
    assert "text." not in msg.body  # links only, never the resolution's text


@pytest.mark.scenario("resolution.daily_summary")
@pytest.mark.parametrize("who", D_SUMMARY_NOT)
def test_d_staff_former_owners_and_logins_without_a_second_factor_get_no_summary(
    world, effects, d_summary, who
):
    _d_run_summary()
    assert effects.emailed(who) == []


@pytest.mark.scenario("resolution.daily_summary", persona="sole_owner")
def test_d_a_second_run_the_same_day_emails_nobody_again(world, effects, d_summary):
    first = _d_run_summary()
    assert first["email"] == len(D_SUMMARY_EMAILED)
    effects.mark()
    assert _d_run_summary()["email"] == 0
    assert effects.emails == []


@pytest.mark.scenario("resolution.daily_summary", persona="paper_no_login")
@variants.cases("resolution.daily_summary", group=0)
def test_d_owners_without_email_get_the_days_resolutions_on_paper_only_with_summary_paper_on(
    world, effects, d_summary, variant
):
    """Variant: feature summary_paper on (the default) and off. The emails
    are the same either way."""
    from comms.models import Mailing
    from governance.models import DailySummaryPaper

    on = variant.on("feature:summary_paper")
    out = _d_run_summary()
    assert out["email"] == len(D_SUMMARY_EMAILED)
    with _d_sys():
        papers = list(DailySummaryPaper.objects.filter(object_id__in=[r.pk for r in d_summary]))
        mailings = list(Mailing.objects.filter(pk__in={p.mailing_id for p in papers}))
    if not on:
        assert out["paper"] == 0 and papers == [] and mailings == []
        return
    [mailing] = mailings
    people = sorted(pid for g in mailing.groups for pid in g["people"])
    assert people == sorted(world[k].person.pk for k in ("sole_no_login", "paper_no_login"))
    for r in d_summary:
        assert r.number in mailing.body
    assert out["paper"] == mailing.letters_count
    assert _d_run_summary()["paper"] == 0  # once per item


@pytest.mark.scenario("resolution.daily_summary")
@pytest.mark.parametrize(
    ("who", "letter"),
    [
        ("sole_no_login", True),
        ("paper_no_login", True),
        ("household_no_login", False),
        ("paper_owner", False),
        ("sole_owner", False),
    ],
)
def test_d_only_owners_the_summary_email_cannot_reach_are_in_the_paper_batch(
    world, d_summary, who, letter
):
    """Per persona: owners without a login get the day's items on paper; the
    paper owner with a login was emailed the summary (the summary is not an
    official notice), so no letter; a household member is not an owner."""
    from comms.models import Mailing
    from governance.models import DailySummaryPaper

    _d_run_summary()
    with _d_sys():
        paper = DailySummaryPaper.objects.get(object_id=d_summary[0].pk)
        mailing = Mailing.objects.get(pk=paper.mailing_id)
    people = {pid for g in mailing.groups for pid in g["people"]}
    assert (world[who].person.pk in people) is letter


@pytest.mark.scenario("resolution.daily_summary", persona="sole_owner")
def test_d_a_weekly_digest_reader_gets_the_resolutions_in_the_digest_not_an_email(
    world, effects, d_summary
):
    """Local variant (a person's own preference, not a setting the variant
    fixture sets): the owner reads routine updates in the weekly digest."""
    from comms.models import DigestItem
    from community.models import ContactProfile

    with _d_sys():
        ContactProfile.objects.update_or_create(
            person=world["sole_owner"].person, defaults={"weekly_digest": True}
        )
    out = _d_run_summary()
    assert out["digest"] == 1
    assert effects.emailed("sole_owner") == []
    with _d_sys():
        links = sorted(
            DigestItem.objects.filter(user=world.user("sole_owner")).values_list("link", flat=True)
        )
    assert all(any(reverse("resolution_open", args=[r.pk]) in x for x in links) for r in d_summary)
    assert len(effects.emailed("joint_a")) == 1  # others still by email


@pytest.mark.scenario("resolution.daily_summary")
@pytest.mark.parametrize("who", ["president", "sole_owner"])
@variants.cases("resolution.daily_summary", group=1)
def test_d_the_summary_is_held_for_owners_only_while_the_mail_hold_is_on(
    world, effects, d_summary, who, variant
):
    """Variant: the pre-launch message hold (D173): held, board members still
    get the summary and every owner's is held and counted; off production or
    opened, everyone gets it."""
    held = variant["mail_hold"] == "held"
    before = _d_held()
    _d_run_summary()
    delivered = not held or who in P.BOARD
    assert len(effects.emailed(who)) == (1 if delivered else 0)
    assert (_d_held() > before) is held


@pytest.mark.scenario("resolution.daily_summary")
@pytest.mark.parametrize(
    ("who", "sees"),
    [*((k, True) for k in P.BOARD), ("sole_owner", False), ("tenant", False)],
)
def test_d_only_the_board_sees_when_owners_were_told(world, as_, d_summary, who, sees):
    from comms.models import Mailing  # noqa: F401 - the told line counts paper too

    _d_run_summary()
    page = as_(who).get(reverse("resolutions")).content.decode()
    assert d_summary[0].title in page
    assert ('data-testid="owners-told"' in page) is sees
    if sees:
        assert f"summary email to {len(D_SUMMARY_EMAILED)} logins" in page


@pytest.mark.scenario("resolution.daily_summary")
@pytest.mark.parametrize(("who", "status"), [("sole_owner", 302), ("sysadmin", 404)])
def test_d_the_summary_link_marks_the_resolution_read_for_that_login_only(
    world, as_, d_summary, who, status
):
    r = d_summary[0]
    response = as_(who).get(reverse("resolution_open", args=[r.pk]))
    assert response.status_code == status
    if status == 302:
        assert response["Location"] == f"{reverse('resolutions')}#res-{r.pk}"
        assert _d_reads(r) == [world.user(who).pk]
    else:
        assert _d_reads(r) == []


# --- 5. Staff changes to someone else's contact details (followups_059) ------------------------

D_EXTRA = "extra.address@persona.example.com"


@pytest.fixture
def d_extra_email(world):
    """Set-up: an extra email on the sole owner's record (as the register
    import adds one)."""
    from community import services
    from core.policy import SYSTEM

    return services.add_contact_method(
        world["sole_owner"].person, kind="email", value=D_EXTRA, actor=SYSTEM
    )


def _d_methods(world, who):
    from community.models import ContactMethod

    with _d_sys():
        return sorted(
            ContactMethod.objects.filter(person=world[who].person).values_list("value", flat=True)
        )


@pytest.mark.scenario("contact.staff_change")
@pytest.mark.parametrize("who", P.BOARD)
def test_d_a_board_member_just_signed_in_removes_an_owners_email_and_both_addresses_are_told(
    world, as_, effects, d_extra_email, who
):
    response = as_(who).post(reverse("contact_method_remove", args=[d_extra_email.pk]))
    assert response.status_code == 302
    assert response["Location"] == reverse("person_detail", args=[world["sole_owner"].person.pk])
    assert _d_methods(world, "sole_owner") == []
    assert sorted(m.to[0] for m in effects.emails) == sorted([world["sole_owner"].email, D_EXTRA])
    assert all(len(m.to) == 1 for m in effects.emails)
    assert all(D_EXTRA not in m.body for m in effects.emailed("sole_owner"))
    [notice] = effects.audit("contact.staff_change_notice")
    assert notice.actor_id == world.user(who).pk
    assert notice.metadata == {
        "person_id": world["sole_owner"].person.pk,
        "kind": "email",
        "change": "removed",
        "emails": 2,
        "texts": 0,
    }
    [removed] = effects.audit("contact.method_removed")
    assert "persona.example" not in str(removed.metadata) + str(notice.metadata)


@pytest.mark.scenario("contact.staff_change", persona="secretary")
@variants.cases("contact.staff_change")
def test_d_a_board_members_ten_minute_old_check_is_fresh_enough_only_below_high(
    world, as_, effects, d_clock, d_extra_email, variant
):
    """Variant: the security level. The check lasts 5 minutes at High and 15
    at Medium and Low (D111, D168); a stale check is refused and audited,
    the board member is sent to confirm it's them, nothing changes."""
    fresh = variant["security_level"] != "high"
    client = as_("secretary")
    d_clock.shift(datetime.timedelta(minutes=10))
    effects.mark()
    response = client.post(reverse("contact_method_remove", args=[d_extra_email.pk]))
    assert response.status_code == 302
    if fresh:
        assert _d_methods(world, "sole_owner") == []
        assert effects.audit("contact.staff_change_refused") == []
        return
    assert response["Location"].startswith(reverse("mfa_reauthenticate"))
    assert _d_methods(world, "sole_owner") == [D_EXTRA]
    assert effects.emails == []
    [refusal] = effects.audit("contact.staff_change_refused")
    assert refusal.actor_id == world.user("secretary").pk and refusal.outcome == "denied"
    assert refusal.metadata == {"person_id": world["sole_owner"].person.pk, "reason": "not_fresh"}


D_CONTACT_404 = [
    "sysadmin",
    "arc_reviewer",
    "committee_chair",
    "committee_member",
    "other_committee",
    "joint_a",
    "joint_b",
    "mixed_sole",
    "mixed_joint",
    "two_lots",
    "phone_only",
    "paper_owner",
    "autopay_owner",
    "credit_owner",
    "arrears_owner",
    "buyer",
    "former_owner",
    "tenant",
    "authorized",
    "view_only",
]


@pytest.mark.scenario("contact.staff_change")
@pytest.mark.parametrize(
    ("who", "status"), [("manager", 403), ("auditor", 403), *((k, 404) for k in D_CONTACT_404)]
)
def test_d_nobody_but_the_board_removes_someone_elses_email(
    world, as_, effects, d_extra_email, who, status
):
    """Staff who read people's records are refused (403); everyone else
    cannot see the record (404). Their sessions are fresh: it changes
    nothing."""
    response = as_(who).post(reverse("contact_method_remove", args=[d_extra_email.pk]))
    assert response.status_code == status
    assert _d_methods(world, "sole_owner") == [D_EXTRA]
    assert effects.emails == [] and effects.audit("contact.staff_change_notice") == []


@pytest.mark.scenario("contact.staff_change", persona="anonymous")
def test_d_a_visitor_not_signed_in_is_sent_to_sign_in_and_removes_nothing(
    world, as_, d_extra_email
):
    response = as_("anonymous").post(reverse("contact_method_remove", args=[d_extra_email.pk]))
    assert _d_to_sign_in(response)
    assert _d_methods(world, "sole_owner") == [D_EXTRA]


@pytest.mark.scenario("contact.staff_change", persona="president")
def test_d_a_board_member_adding_an_email_to_someones_record_tells_both_addresses(
    world, as_, effects
):
    """No page adds an email to someone else's record (the board's register
    import and person merge do it through this service), so the service is
    called with the board member's real signed-in request."""
    from importlib import import_module

    from django.conf import settings
    from django.test import RequestFactory

    from community import services

    client = as_("president")
    request = RequestFactory().post("/")
    request.session = import_module(settings.SESSION_ENGINE).SessionStore(
        client.session.session_key
    )
    request.user = world.user("president")
    services.add_contact_method(
        world["joint_a"].person,
        kind="email",
        value="new.joint@persona.example.com",
        actor=world.user("president"),
        request=request,
    )
    assert _d_methods(world, "joint_a") == ["new.joint@persona.example.com"]
    assert sorted(m.to[0] for m in effects.emails) == sorted(
        [world["joint_a"].email, "new.joint@persona.example.com"]
    )
    [notice] = effects.audit("contact.staff_change_notice")
    assert notice.metadata["change"] == "added" and notice.metadata["emails"] == 2


@pytest.mark.scenario("contact.staff_change")
@pytest.mark.parametrize("who", ["sole_owner", "joint_a"])
def test_d_an_owner_adds_their_own_email_on_my_profile_without_a_staff_notice(
    world, as_, effects, who
):
    response = as_(who).post(
        reverse("my_profile"),
        {"section": "email_add", "email": "mine@persona.example.com", "label": "Work"},
    )
    assert response.status_code == 302
    assert _d_methods(world, who) == ["mine@persona.example.com"]
    [added] = effects.audit("contact.method_added")
    assert added.actor_id == world.user(who).pk and added.metadata == {"kind": "email"}
    assert effects.audit("contact.staff_change_notice") == []
    assert effects.emailed(world[who].email) == []


@pytest.mark.scenario("transfer.sellers_notice", persona="sole_owner")
def test_d_the_sellers_transfer_notice_goes_as_an_official_notice_one_address_per_message(
    world, as_, effects, settings
):
    """The board's Transfer to new owner pages (sale, owners, review and
    Confirm) as the treasurer; the leaving owner is told by email at both
    notice addresses."""
    from comms import bounces
    from community import services
    from core.policy import SYSTEM

    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
    settings.EMAIL_TRANSPORT_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.EMAIL_REDIRECT_ALL_TO = ""
    _d_feature(bounces.FEATURE, True)
    services.add_contact_method(  # set-up: a second notice address
        world["sole_owner"].person, kind="email", value=D_EXTRA, notices=True, actor=SYSTEM
    )
    lot = world.lots["sole_owner"]
    client = as_("treasurer")
    sale = {
        "transfer_date": timezone.localdate().isoformat(),
        "kind": "sale",
        "contribution_method": "exempt",
        "exemption": "other",
        "exemption_reason": "Persona",
    }
    assert client.post(reverse("lot_transfer_sale", args=[lot.pk]), sale).status_code == 302
    client.post(
        reverse("lot_transfer_owners", args=[lot.pk]),
        {"action": "add_new", "display_name": "Fictional Buyer", "email": "fb@example.org"},
    )
    review = client.get(reverse("lot_transfer_review", args=[lot.pk]))
    assert review.status_code == 200
    from community import transfer_flow

    token = client.session[transfer_flow.SESSION_PREFIX + str(lot.pk)]["token"]
    pid = world["sole_owner"].person.pk
    effects.mark()
    response = client.post(
        reverse("lot_transfer_review", args=[lot.pk]),
        {"action": "confirm", "confirm_token": token, "tell": "1", f"email_{pid}": "1"},
    )
    assert response.status_code == 302
    assert response["Location"] == reverse("lot_transfer_done", args=[lot.pk])
    notices = [
        m
        for m in effects.emails
        if bounces.read_ref(m.extra_headers["X-Portal-Ref"]).kind == "notice"
    ]
    assert sorted(m.to[0] for m in notices) == sorted([world["sole_owner"].email, D_EXTRA])
    assert all(len(m.to) == 1 and lot.street_address in m.body for m in notices)
    assert effects.audit("transfer_flow.sellers_told")


# --- 6. Expense claims (claims_044) ------------------------------------------------------------


@pytest.fixture
def d_category(world):
    from operations.models import ExpenseCategory

    with _d_sys():
        return ExpenseCategory.objects.create(code="5410", name="Supplies (persona)")


def _d_claim_form(category, dollars="12.00"):
    from documents.tests.helpers import pdf

    return {
        "amount_cents": dollars,
        "spent_on": (timezone.localdate() - datetime.timedelta(days=1)).isoformat(),
        "payee": "Garden center (persona)",
        "category": category.pk,
        "description": "Mulch for the entrance beds",
        "receipts": pdf("receipt.pdf"),
    }


def _d_claims():
    from operations.models import ReimbursementClaim

    with _d_sys():
        return list(ReimbursementClaim.objects.order_by("id"))


def _d_decisions(claim):
    from operations.models import ReimbursementDecision

    with _d_sys():
        return list(
            ReimbursementDecision.objects.filter(claim=claim).values_list("decision", "by_id")
        )


def _d_claimed(world, who, category, cents=4250):
    """Set-up: a claim already submitted (the page is walked in its own test)."""
    from documents.tests.helpers import pdf
    from operations import reimbursements as rb

    return rb.submit(
        amount_cents=cents,
        spent_on=timezone.localdate() - datetime.timedelta(days=3),
        payee="Hardware store (persona)",
        category=category,
        description="Paint for the pavilion",
        files=[pdf("receipt.pdf")],
        actor=world.user(who),
    )


def _d_act(as_, who, claim, action, data=None):
    return as_(who).post(reverse("reimbursement_action", args=[claim.pk, action]), data or {})


@pytest.mark.scenario("reimbursement.claim")
@pytest.mark.parametrize("who", D_CLAIMANTS)
def test_d_a_board_or_committee_member_claims_an_expense_with_the_receipt(
    world, as_, effects, d_category, who
):
    response = as_(who).post(reverse("reimbursement_new"), _d_claim_form(d_category))
    [claim] = _d_claims()
    assert response.status_code == 302
    assert response["Location"] == reverse("reimbursement_detail", args=[claim.pk])
    assert claim.amount_cents == 1200
    assert claim.claimant_id == world[who].person.pk and claim.submitted_by_id == world.user(who).pk
    assert (claim.payee, claim.category_id) == ("Garden center (persona)", d_category.pk)
    assert claim.required_approvals == 1  # $12 is under the Medium preset of $1,000
    [event] = effects.audit("reimbursement.submitted")
    assert event.actor_id == world.user(who).pk
    assert event.metadata == {
        "claim_id": claim.pk,
        "amount_cents": 1200,
        "need": 1,
        "startup": False,
    }
    listing = as_(who).get(reverse("reimbursements")).content.decode()
    assert "Garden center (persona)" in listing


@pytest.mark.scenario("reimbursement.claim")
@pytest.mark.parametrize("who", D_NOT_CLAIMANTS_403)
def test_d_people_on_no_committee_and_not_on_the_board_cannot_claim_403(
    world, as_, effects, d_category, who
):
    from operations import reimbursements as rb

    client = as_(who)
    assert client.get(reverse("reimbursement_new")).status_code == 403
    assert client.post(reverse("reimbursement_new"), _d_claim_form(d_category)).status_code == 403
    assert _d_claims() == [] and effects.audit("reimbursement.submitted") == []
    assert rb.claimant_items(world.user(who)) == []


@pytest.mark.scenario("reimbursement.claim", persona="anonymous")
def test_d_a_visitor_not_signed_in_is_sent_to_sign_in_and_claims_nothing(as_, d_category):
    response = as_("anonymous").post(reverse("reimbursement_new"), _d_claim_form(d_category))
    assert _d_to_sign_in(response) and _d_claims() == []


@pytest.mark.scenario("reimbursement.claim")
@pytest.mark.parametrize("who", P.BOARD)
def test_d_a_board_member_cannot_approve_their_own_claim_and_the_refusal_is_audited(
    world, as_, effects, d_category, who
):
    claim = _d_claimed(world, who, d_category)
    effects.mark()
    response = _d_act(as_, who, claim, "approve")
    assert response.status_code == 302  # back to the claim with the reason
    assert _d_decisions(claim) == []
    [refusal] = effects.audit("policy.own_matter_refused")
    assert refusal.actor_id == world.user(who).pk
    assert effects.audit("reimbursement.approval_given") == []


@pytest.mark.scenario("reimbursement.claim")
@pytest.mark.parametrize(
    ("who", "claimant"),
    [
        ("president", "committee_member"),
        ("treasurer", "director"),
        ("secretary", "committee_chair"),
        ("director", "president"),
    ],
)
def test_d_another_board_member_approves_a_claim_and_it_becomes_an_approved_invoice(
    world, as_, effects, d_category, who, claimant
):
    from operations import reimbursements as rb

    claim = _d_claimed(world, claimant, d_category)
    effects.mark()
    assert _d_act(as_, who, claim, "approve").status_code == 302
    assert _d_decisions(claim) == [("approve", world.user(who).pk)]
    invoice = rb.state(claim)["invoice"]
    assert (invoice.number, invoice.amount_cents, invoice.state) == (
        f"Reimbursement claim #{claim.pk}",
        4250,
        "approved",
    )
    assert invoice.category_id == d_category.pk
    [event] = effects.audit("reimbursement.approved")
    assert event.actor_id == world.user(who).pk
    assert event.metadata == {"claim_id": claim.pk, "invoice_id": invoice.pk}


@pytest.mark.scenario("reimbursement.claim")
@pytest.mark.parametrize(
    ("who", "status"),
    [("manager", 403), ("auditor", 403), ("committee_member", 403), ("committee_chair", 404)],
)
def test_d_nobody_but_another_board_member_approves_a_claim(
    world, as_, effects, d_category, who, status
):
    """The manager and auditor read claims but never approve (403); the
    claimant may not approve their own (403); another committee's member
    cannot see it (404)."""
    claim = _d_claimed(world, "committee_member", d_category)
    effects.mark()
    assert _d_act(as_, who, claim, "approve").status_code == status
    assert _d_decisions(claim) == []
    assert effects.audit("reimbursement.approval_given") == []


@pytest.mark.scenario("reimbursement.claim")
@pytest.mark.parametrize(
    ("who", "status"),
    [
        ("committee_member", 200),
        *((k, 200) for k in (*P.BOARD, "manager", "auditor")),
        *(
            (k, 404)
            for k in (
                "committee_chair",
                "other_committee",
                "arc_reviewer",
                "joint_a",
                "former_owner",
                "tenant",
                "sysadmin",
            )
        ),
    ],
)
def test_d_a_claim_opens_for_its_claimant_the_board_the_manager_and_the_auditor_only(
    world, as_, d_category, who, status
):
    from operations import reimbursements as rb

    claim = _d_claimed(world, "committee_member", d_category)
    response = as_(who).get(reverse("reimbursement_detail", args=[claim.pk]))
    assert response.status_code == status
    assert rb.state(claim)["status"] == "awaiting" and _d_decisions(claim) == []
    if status == 200:
        page = response.content.decode()
        approve = reverse("reimbursement_action", args=[claim.pk, "approve"])
        assert (approve in page) is (who in P.BOARD)


@pytest.mark.scenario("reimbursement.claim", persona="manager")
def test_d_the_manager_pays_a_committee_members_claim_but_never_a_board_members(
    world, as_, effects, d_category
):
    """D66: a payment that benefits a board member is made by another board
    member, never the manager or the claimant."""
    from operations import reimbursements as rb

    member_claim = _d_claimed(world, "committee_member", d_category)
    board_claim = _d_claimed(world, "president", d_category)
    rb.approve(member_claim, actor=world.user("treasurer"))  # set-up: approved
    rb.approve(board_claim, actor=world.user("treasurer"))
    pay = {"paid_on": timezone.localdate().isoformat(), "reference": "TRF-1"}
    effects.mark()
    _d_act(as_, "manager", board_claim, "transfer", pay)
    _d_act(as_, "president", board_claim, "transfer", pay)
    assert rb.state(board_claim)["status"] == "approved"
    assert effects.audit("reimbursement.paid_by_transfer") == []
    _d_act(as_, "manager", member_claim, "transfer", pay)
    assert rb.state(member_claim)["status"] == "paid"
    _d_act(as_, "treasurer", board_claim, "transfer", pay)
    assert rb.state(board_claim)["status"] == "paid"
    paid = effects.audit("reimbursement.paid_by_transfer")
    assert [e.actor_id for e in paid] == [world.user("manager").pk, world.user("treasurer").pk]


@pytest.mark.scenario("reimbursement.claim")
@pytest.mark.parametrize(
    ("who", "sees_others"),
    [
        *((k, True) for k in (*P.BOARD, "manager", "auditor")),
        ("committee_chair", False),
        ("other_committee", False),
    ],
)
def test_d_the_claims_list_shows_every_claim_to_the_board_and_staff_and_only_their_own_to_members(
    world, as_, d_category, who, sees_others
):
    """reimbursement.view_all: the board, the manager and the auditor list
    every claim; a committee member lists only their own."""
    from operations import reimbursements as rb

    other = _d_claimed(world, "committee_member", d_category)
    response = as_(who).get(reverse("reimbursements"))
    assert response.status_code == 200
    page = response.content.decode()
    assert (reverse("reimbursement_detail", args=[other.pk]) in page) is sees_others
    assert rb.state(other)["status"] == "awaiting"


@pytest.mark.scenario("reimbursement.claim")
@pytest.mark.parametrize("who", ["arc_reviewer", "sole_owner", "tenant", "sysadmin"])
def test_d_people_who_neither_claim_nor_oversee_claims_cannot_list_them_403(
    world, as_, d_category, who
):
    from operations import reimbursements as rb

    claim = _d_claimed(world, "committee_member", d_category)
    response = as_(who).get(reverse("reimbursements"))
    assert response.status_code == 403
    assert "Hardware store (persona)" not in response.content.decode()
    assert rb.state(claim)["status"] == "awaiting"


@pytest.mark.scenario("reimbursement.claim", persona="auditor")
def test_d_the_auditor_reads_an_approved_claim_but_cannot_record_it_paid_403(
    world, as_, effects, d_category
):
    from operations import reimbursements as rb

    claim = _d_claimed(world, "committee_member", d_category)
    rb.approve(claim, actor=world.user("treasurer"))  # set-up: approved
    as_("auditor")
    effects.mark()
    pay = {"paid_on": timezone.localdate().isoformat(), "reference": "TRF-2"}
    assert _d_act(as_, "auditor", claim, "transfer", pay).status_code == 403
    assert rb.state(claim)["status"] == "approved"
    assert effects.audit("reimbursement.paid_by_transfer") == []


def _d_asked_for_a_credit(world, who, category):
    """Set-up: an approved claim its claimant asked for on their own home."""
    from operations import claim_credit
    from operations import reimbursements as rb

    claim = _d_claimed(world, who, category)
    rb.approve(claim, actor=world.user("treasurer"))
    [home] = claim_credit.homes(claim)
    words = claim_credit.agreement(home, claim.amount_cents)
    return claim, claim_credit.ask(
        claim, account_id=home.account_id, agreed=words, actor=world.user(who)
    )


@pytest.mark.scenario("reimbursement.claim", persona="president")
def test_d_an_approved_claim_becomes_a_credit_on_the_claimants_home_with_no_cash(
    world, as_, effects, d_category
):
    """D-CLAIM-CREDIT: the claimant asks and another board member credits it."""
    from operations import reimbursements as rb

    claim = _d_claimed(world, "president", d_category)
    rb.approve(claim, actor=world.user("treasurer"))  # set-up: approved
    from operations import claim_credit

    [home] = claim_credit.homes(claim)
    effects.mark()
    _d_act(as_, "president", claim, "askcredit", {"account": home.account_id})
    assert claim_credit.asked(claim) is None  # the words were not agreed to
    agree = claim_credit.agreement(home, claim.amount_cents)
    _d_act(as_, "president", claim, "askcredit", {"account": home.account_id, "agree": agree})
    choice = claim_credit.asked(claim)
    assert choice.account_id == home.account_id
    _d_act(as_, "treasurer", claim, "credit", {"choice": choice.pk, "cents": 4250})
    assert rb.state(claim)["status"] == "paid"
    row = claim_credit.standing(claim)
    assert (row.entry.account_id, row.entry.amount_cents) == (home.account_id, -4250)
    assert row.payment.method == "credit"
    [event] = effects.audit("reimbursement.credited")
    assert event.actor_id == world.user("treasurer").pk


@pytest.mark.scenario("reimbursement.claim")
@pytest.mark.parametrize(
    ("who", "status"),
    [("president", 302), ("manager", 403), ("auditor", 403), ("sole_owner", 404)],
)
def test_d_nobody_but_another_board_member_credits_a_claim(
    world, as_, effects, d_category, who, status
):
    from operations import claim_credit

    claim, choice = _d_asked_for_a_credit(world, "president", d_category)
    effects.mark()
    data = {"choice": choice.pk, "cents": 4250}
    assert _d_act(as_, who, claim, "credit", data).status_code == status
    assert claim_credit.standing(claim) is None
    assert effects.audit("reimbursement.credited") == []


def _d_requested(world, who, category):
    """Set-up: one request with two items, $42.50 and $7.50."""
    from documents.tests.helpers import pdf
    from operations import claim_requests

    row = {
        "spent_on": timezone.localdate() - datetime.timedelta(days=3),
        "category": category,
        "description": "For the pavilion",
    }
    return claim_requests.submit(
        [
            {**row, "amount_cents": 4250, "payee": "Hardware store", "files": [pdf("a.pdf")]},
            {**row, "amount_cents": 750, "payee": "Post office", "files": [pdf("b.pdf")]},
        ],
        actor=world.user(who),
    )


def _d_request_act(as_, who, req, action, data=None):
    url = reverse("reimbursement_request_action", args=[req.pk, action])
    return as_(who).post(url, data or {})


def _d_decision(req, *approve):
    from operations import claim_requests

    pks = [c.pk for c in claim_requests.items(req)]
    out = {"item": pks, "approve": [pks[n] for n in approve]}
    return out | {f"reason-{pk}": "Not ours" for pk in pks if pk not in out["approve"]}


@pytest.mark.scenario("reimbursement.claim", persona="committee_member")
def test_d_a_request_with_two_items_is_decided_once_and_paid_once(world, as_, effects, d_category):
    """D-CLAIM-ITEMS and D-EXPENSE-LINE: one item is declined, the other goes on
    another expense line, and one transfer pays what was approved."""
    from operations import claim_requests
    from operations import reimbursements as rb
    from operations.models import ExpenseCategory

    other = ExpenseCategory.objects.create(code="5999", name="Persona supplies")
    req = _d_requested(world, "committee_member", d_category)
    first, second = claim_requests.items(req)
    effects.mark()
    _d_request_act(as_, "president", req, "line", {"item": first.pk, "category": other.pk})
    _d_request_act(as_, "president", req, "decide", _d_decision(req, 0))
    assert rb.invoice_for(first).category == other
    assert [rb.state(c)["status"] for c in (first, second)] == ["approved", "declined"]
    pay = {"paid_on": timezone.localdate().isoformat(), "reference": "ACH 1", "cents": 4250}
    _d_request_act(as_, "treasurer", req, "transfer", pay)
    assert claim_requests.state(req)["status"] == "paid"
    [event] = effects.audit("expense_line.changed")
    assert event.actor_id == world.user("president").pk


@pytest.mark.scenario("reimbursement.claim")
@pytest.mark.parametrize(
    ("who", "status"),
    [("president", 302), ("manager", 403), ("auditor", 403), ("sole_owner", 404)],
)
def test_d_nobody_but_another_board_member_decides_a_request(
    world, as_, effects, d_category, who, status
):
    from operations import claim_requests

    req = _d_requested(world, "president", d_category)
    effects.mark()
    decision = _d_request_act(as_, who, req, "decide", _d_decision(req, 0, 1))
    # Their own: refused on the page, which keeps what they filled in.
    assert decision.status_code == (400 if status == 302 else status)
    item = claim_requests.items(req)[0]
    line = _d_request_act(as_, who, req, "line", {"item": item.pk, "category": d_category.pk})
    assert line.status_code == status
    assert claim_requests.state(req)["status"] == "awaiting"
    assert effects.audit("reimbursement.approval_given") == []
    assert effects.audit("expense_line.changed") == []


D_PRESET_CENTS = {"high": 50_000, "medium": 100_000, "low": 250_000}


@pytest.mark.scenario("reimbursement.claim", persona="committee_member")
@pytest.mark.parametrize("cents", [80_000, 200_000])
@variants.cases("reimbursement.claim", group=0)
def test_d_the_security_level_sets_how_many_board_members_approve_a_claim(
    world, as_, effects, d_category, cents, variant
):
    """Variant: the security level's preset for reimbursement.second_approval_cents
    ($500 High, $1,000 Medium, $2,500 Low), at $800 and $2,000."""
    from operations import reimbursements as rb

    need = 2 if cents >= D_PRESET_CENTS[variant["security_level"]] else 1
    response = as_("committee_member").post(
        reverse("reimbursement_new"), _d_claim_form(d_category, f"{cents / 100:.2f}")
    )
    assert response.status_code == 302
    [claim] = _d_claims()
    assert (claim.amount_cents, claim.required_approvals) == (cents, need)
    _d_act(as_, "president", claim, "approve")
    assert rb.state(claim)["status"] == ("approved" if need == 1 else "awaiting")
    if need == 2:
        _d_act(as_, "treasurer", claim, "approve")
        assert rb.state(claim)["status"] == "approved"
        assert _d_decisions(claim) == [
            ("approve", world.user("president").pk),
            ("approve", world.user("treasurer").pk),
        ]


@pytest.mark.scenario("reimbursement.claim", persona="committee_chair")
@variants.cases("reimbursement.claim", group=1)
def test_d_the_boards_recorded_threshold_overrides_the_security_levels_preset(
    world, as_, effects, d_category, variant
):
    """Variant: the governing rule reimbursement.second_approval_cents recorded
    by the board below the Medium preset of $1,000: at $50 a $60 claim needs
    two approvals, at $500 it needs one; a $600 claim needs two either way
    (under the preset alone it would need one). Raising the threshold above
    the preset is a waiting proposal (its own two-person flow), not walked here."""
    threshold = int(variant["rule:reimbursement.second_approval_cents"])
    client = as_("committee_chair")
    for dollars in ("60.00", "600.00"):
        assert (
            client.post(
                reverse("reimbursement_new"), _d_claim_form(d_category, dollars)
            ).status_code
            == 302
        )
    small, large = _d_claims()
    small_needs = 1 + int(threshold <= 6_000)
    assert (small.amount_cents, small.required_approvals) == (6_000, small_needs)
    assert (large.amount_cents, large.required_approvals) == (60_000, 2)
    needs = [e.metadata["need"] for e in effects.audit("reimbursement.submitted")]
    assert needs == [small.required_approvals, 2]


@pytest.mark.scenario("reimbursement.claim")
@pytest.mark.parametrize("who", ["committee_member", "president"])
@variants.cases("reimbursement.claim", group=2)
def test_d_the_claim_pages_answer_only_while_reimbursements_are_switched_on(
    world, as_, effects, d_category, who, variant
):
    """Variant: feature reimbursements on (the claim is recorded) and off
    (every claim page is 404, nothing recorded)."""
    on = variant.on("feature:reimbursements")
    client = as_(who)
    assert client.get(reverse("reimbursements")).status_code == (200 if on else 404)
    response = client.post(reverse("reimbursement_new"), _d_claim_form(d_category))
    assert response.status_code == (302 if on else 404)
    assert [c.claimant_id for c in _d_claims()] == ([world[who].person.pk] if on else [])
    assert len(effects.audit("reimbursement.submitted")) == (1 if on else 0)


@pytest.mark.scenario("reimbursement.claim", persona="president")
@variants.cases("reimbursement.claim", group=3)
def test_d_in_setup_mode_one_board_member_completes_a_two_approval_claim_alone(
    world, as_, effects, d_category, variant
):
    """Variant: initial setup mode (D112). A $2,000 claim needs two approvals
    at Medium; with setup mode on one board member with a fresh check
    completes it alone, recorded as approved alone; off, it waits."""
    from operations import reimbursements as rb

    claim = _d_claimed(world, "committee_member", d_category, cents=200_000)
    assert claim.required_approvals == 2
    as_("president")
    effects.mark()
    assert _d_act(as_, "president", claim, "approve").status_code == 302
    assert _d_decisions(claim) == [("approve", world.user("president").pk)]
    alone = variant.on("setup_mode")
    assert rb.state(claim)["status"] == ("approved" if alone else "awaiting")
    assert bool(effects.audit("reimbursement.approved")) is alone


# --- How a signed board letter is sent (D-LETTER-WAYS, 0.222.0) -------------------------------


@pytest.fixture
def c_letter_to(world, as_):
    """A signed letter to an owner, written by the president, agreed and signed by the
    secretary."""
    from community.models import Ownership
    from core.scoping import system_access
    from documents import board_letters as bl

    def make(key, **fields):
        person = world[key].person
        with system_access("persona letter"):
            home = Ownership.objects.active().filter(person=person).order_by("pk").first()
        letter = bl.create(
            actor=world.user("president"),
            owner=f"{person.pk}:{home.lot_id}",
            recipient_name="",
            recipient_address="",
            subject="The drainage easement",
            salutation="",
            body="The board writes about the easement.",
            closing="",
            certified_note=False,
            signers=[f"person:{world['secretary'].person.pk}"],
            **fields,
        )
        bl.agree(letter, actor=world.user("secretary"), version_number=1)
        envelope = bl.send_for_signing(letter, actor=world.user("president"))
        assert _c_sign(as_("secretary"), world, "secretary", envelope).status_code == 302
        assert bl.state(letter).status == bl.SIGNED
        return letter

    return make


def _c_send_letter(client, letter, action):
    from core import send_confirm

    return client.post(
        reverse("board_letter_action", args=[letter.pk]),
        {"action": action, send_confirm.FIELD: send_confirm.YES},
    )


@pytest.mark.scenario("esign.envelope")
@pytest.mark.parametrize("who", P.BOARD)
def test_c_a_signed_letter_is_emailed_to_the_owner_who_chose_email(
    world, as_, effects, c_letter_to, who
):
    from documents import board_letters as bl

    letter = c_letter_to("sole_owner")
    effects.mark()
    assert _c_send_letter(as_(who), letter, "email_owner").status_code == 302
    [message] = effects.emailed("sole_owner")
    assert len(effects.emails) == 1, "only that owner is emailed"
    assert letter.ref in message.subject and "easement" not in message.subject
    [(_name, data, kind)] = message.attachments
    assert kind == "application/pdf" and data.startswith(b"%PDF")
    assert bl.state(letter).status == bl.EMAILED
    [closed] = effects.audit("board_letter.closed")
    assert closed.actor_id == world.user(who).pk
    assert "easement" not in json.dumps(closed.metadata)


@pytest.mark.scenario("esign.envelope", persona="president")
def test_c_a_signed_letter_to_an_owner_on_paper_is_not_emailed_by_the_portal(
    world, as_, effects, c_letter_to
):
    from documents import board_letters as bl

    letter = c_letter_to("paper_owner")
    effects.mark()
    _c_send_letter(as_("president"), letter, "email_owner")
    assert effects.emails == [] and bl.state(letter).status == bl.SIGNED
    _c_send_letter(as_("president"), letter, "emailed_hand")
    assert effects.emails == [] and bl.state(letter).status == bl.EMAILED


@pytest.mark.scenario("esign.envelope", persona="president")
def test_c_a_signed_letter_that_has_to_go_by_mail_is_never_emailed(
    world, as_, effects, c_letter_to
):
    from documents import board_letters as bl

    letter = c_letter_to("sole_owner", mail_only=True)
    effects.mark()
    for action in ("email_owner", "emailed_hand"):
        _c_send_letter(as_("president"), letter, action)
    assert effects.emails == [] and bl.state(letter).status == bl.SIGNED


@pytest.mark.scenario("esign.envelope")
@pytest.mark.parametrize("who", C_SIGNED_NOT_BOARD)
def test_c_a_signed_letter_is_sent_by_nobody_off_the_board(world, as_, effects, c_letter_to, who):
    from documents import board_letters as bl

    letter = c_letter_to("sole_owner")
    effects.mark()
    for action in ("email_owner", "emailed_hand"):
        assert _c_send_letter(as_(who), letter, action).status_code == 404
    assert effects.emails == [] and bl.state(letter).status == bl.SIGNED


# --- A PDF that goes with a mailing (D-MAIL-ATTACH, 0.224.0) ----------------------------------


@pytest.fixture
def c_attachment(world):
    from django.core.files.uploadedfile import SimpleUploadedFile

    from core import pdf
    from documents import mail_attachments

    data = pdf.render([("normal", "Keys and gate codes")], title="Checklist")
    file = SimpleUploadedFile("Checklist.pdf", data, "application/pdf")
    return mail_attachments.add(file, actor=world.user("president"))


@pytest.mark.scenario("esign.envelope")
@pytest.mark.parametrize("who", P.LOGINS)
def test_c_an_attachment_is_opened_only_by_who_reads_what_it_goes_with(
    world, as_, effects, c_attachment, who
):
    from comms import services

    client, url = as_(who), reverse("mail_attachment", args=[c_attachment.pk])
    reads = client.get(url).status_code == 200
    assert reads is (who in P.BOARD), "before it goes with anything: the board only"
    services.publish_announcement(
        title="Pool rules",
        body="The new rules are attached.",
        actor=world.user("president"),
        attachment=c_attachment,
    )
    listed = "Pool rules" in client.get(reverse("announcements")).content.decode()
    effects.mark()
    assert (client.get(url).status_code == 200) is (listed or who in P.BOARD)
    assert len(effects.audit("mail_attachment.opened")) == int(listed or who in P.BOARD)


@pytest.mark.scenario("esign.envelope", persona="sole_owner")
def test_c_an_attachment_reaches_the_owner_with_the_signed_letter(
    world, as_, effects, c_letter_to, c_attachment
):
    import io

    from pypdf import PdfReader

    letter = c_letter_to("sole_owner", attachment=c_attachment)
    effects.mark()
    _c_send_letter(as_("president"), letter, "email_owner")
    [message] = effects.emailed("sole_owner")
    [(_name, data, _kind)] = message.attachments
    pages = PdfReader(io.BytesIO(data)).pages
    assert "Attached: Checklist (1 page)." in pages[0].extract_text()
    assert "Keys and gate codes" in pages[-1].extract_text() and len(pages) == 2


# --- An uploaded PDF signed on its own pages (D-ONE-SHEET-UPLOADS, 0.225.0) --------------------


@pytest.mark.scenario("esign.envelope")
@pytest.mark.parametrize("who", P.LOGINS)
def test_c_a_copy_without_the_signing_details_sheet_is_made_by_the_portal_alone(
    world, as_, effects, monkeypatch, c_library_doc, who
):
    from documents import esign, letter_sheet
    from documents.models import SignedCopy

    envelope = _c_send(world, "president", c_library_doc, ["treasurer"], spot_preset="last_left")
    with monkeypatch.context() as m:  # completed before 0.225.0
        m.setattr(letter_sheet, "pages_only", lambda *a: False)
        _c_sign(as_("treasurer"), world, "treasurer", envelope)
    signed, first = _c_signed(envelope)
    client = as_(who)
    effects.mark()
    answer = client.post(reverse("signature_action", args=[envelope.pk]), {"action": "short_copy"})
    # Someone who hasn't set up a second factor is sent to do that first.
    assert answer.status_code == (302 if who == "unenrolled" else 404)
    assert not SignedCopy.objects.exists()
    assert esign.leave_out_sheets() == 1
    assert len(effects.audit("esign.short_copy_made")) == 1
    assert effects.emails == []
    assert _c_signed(envelope)[1] == first, "the first signed file never changes"
    copy = esign.short_copy(signed)
    assert copy.pages == envelope.original_pages < signed.pages


# --- One path for letters (D-ONE-PATH, D-RIGHT-HOME, 0.226.0) ----------------------------------


@pytest.fixture
def c_signed_envelope(world, as_, c_library_doc):
    """A library PDF everybody signed under Signatures."""
    envelope = _c_send(world, "president", c_library_doc, ["treasurer"], spot_preset="last_left")
    _c_sign(as_("treasurer"), world, "treasurer", envelope)
    return envelope


@pytest.mark.scenario("esign.envelope")
@pytest.mark.parametrize("who", P.LOGINS)
def test_c_a_document_signed_is_sent_on_as_a_letter_by_the_board_alone(
    world, as_, effects, c_signed_envelope, who
):
    from documents import board_letters as bl
    from documents.models import BoardLetter

    client, url = as_(who), reverse("signature_letter", args=[c_signed_envelope.pk])
    allowed = who in P.BOARD
    effects.mark()
    refused = 302 if who == "unenrolled" else 404
    assert client.get(url).status_code == (200 if allowed else refused)
    answer = client.post(
        url,
        {
            "recipient_name": "Example Lawn Company",
            "recipient_address": "20 Example Road\nAnytown, PA 19380",
            "subject": "Snow removal",
        },
    )
    assert answer.status_code == (302 if allowed else refused)
    assert BoardLetter.objects.count() == int(allowed)
    assert len(effects.audit("board_letter.from_signing")) == int(allowed)
    assert effects.emails == [], "nobody is asked to sign again, nothing is sent"
    if allowed:
        assert bl.state(BoardLetter.objects.get()).status == bl.SIGNED


@pytest.mark.scenario("esign.envelope")
@pytest.mark.parametrize("who", P.LOGINS)
def test_c_a_document_signed_elsewhere_is_filed_by_the_board_alone(
    world, as_, effects, c_esign_on, who
):
    client, url = as_(who), reverse("signature_file")
    allowed = who in P.BOARD
    effects.mark()
    refused = 302 if who == "unenrolled" else 404
    assert client.get(url).status_code == (200 if allowed else refused)
    answer = client.post(
        url,
        {
            "title": "Snow contract (persona)",
            "signed_by": "Two people on paper",
            "signed_on": str(timezone.localdate()),
            "category": "other",
            "file": _c_pdf(),
        },
    )
    assert answer.status_code == (302 if allowed else refused)
    assert effects.emails == []


@pytest.mark.scenario("esign.envelope", persona="president")
def test_c_an_uploaded_letter_to_somebody_else_is_not_saved(world, effects, c_esign_on):
    from core import pdf
    from documents import board_letters as bl
    from documents.models import BoardLetter

    lines = ["Jamie Example", "2 Beta Way", "Anytown, PA 19380"]
    data = pdf.render([("normal", line) for line in lines], title="Letter")
    fields = {
        "actor": world.user("president"),
        "recipient_name": "Example Lawn Company",
        "recipient_address": "20 Example Road\nAnytown, PA 19380",
        "subject": "Snow removal",
        "salutation": "",
        "body": "",
        "closing": "",
        "certified_note": False,
        "signers": [f"person:{world['secretary'].person.pk}"],
    }
    effects.mark()
    with pytest.raises(bl.LetterError, match="2 Beta Way"):
        bl.create(file=SimpleUploadedFile("letter.pdf", data, "application/pdf"), **fields)
    assert not BoardLetter.objects.exists() and effects.emails == []


@pytest.mark.scenario("esign.envelope")
@pytest.mark.parametrize("who", P.LOGINS)
def test_c_a_returned_board_letter_is_dealt_with_by_the_board_alone(
    world, as_, effects, c_esign_on, who
):
    from documents import board_letters as bl
    from documents import letter_tracking as lt
    from documents.models import BoardLetterEvent

    letter = bl.create(
        actor=world.user("president"),
        recipient_name="Example Lawn Company",
        recipient_address="20 Example Road\nAnytown, PA 19380",
        subject="Snow removal",
        salutation="",
        body="Please send the certificate of insurance.",
        closing="Sincerely,",
        certified_note=False,
        signers=[f"person:{world['secretary'].person.pk}"],
    )
    event = BoardLetterEvent.objects.create(
        letter=letter,
        version=letter.versions.get(),
        kind="mailed_service",
        actor=world.user("president"),
        mail_class=bl.FIRST_CLASS,
        provider_orders="letter_persona1",
        live=True,
    )
    lt._keep(event, "letter_persona1", lt.IMB, "returned_to_sender")
    allowed = who in P.BOARD
    seen = lt.of_letter(bl.state(letter)).seen
    client = as_(who)
    effects.mark()
    answer = client.post(
        reverse("board_letter_action", args=[letter.pk]),
        {"action": "returned_checked", "seen": seen},
    )
    assert answer.status_code == (302 if allowed or who == "unenrolled" else 404)
    assert bool(lt.of_letter(bl.state(letter)).waiting) is not allowed
    assert effects.emails == []
