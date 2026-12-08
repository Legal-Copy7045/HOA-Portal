"""ARC area scenarios (B084): neighbor acknowledgements of affected homes and
the 'signing as' snapshot (D142), several kinds and places in one request,
paper forms through the association inbox, and decisions by two matching
votes (referral to the board meeting, send back, appeals).

Each function is walked through the pages as every persona: who may act
succeeds with the outcome asserted (records, state, emails, PDFs, audit);
everyone else gets the exact refusal the policy or the scoping gives (403 for
a page the persona may reach but an action they may not take, 404 for a
request outside their scope) and nothing is recorded, emailed or audited.
Personas without a login are anonymous to the portal: every page sends them
to sign-in. The settings that change a function's behavior are walked as
variants (``test_a_variant_*``). Services are called directly only to set a
scenario up, or where no page exists (the worker's jobs), and say so."""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import personas as P
from regression.scenarios import variants

pytestmark = pytest.mark.django_db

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
    # Refused before anything changed, so the reviewer is not recused (and
    # nothing they did is an own-matter step to audit).
    assert not arc.is_recused(world.user("arc_reviewer"), a_review)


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
    (the mail hold applies on the production stage only)."""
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
def test_a_an_arc_reviewer_prints_a_blank_application_for_a_home_but_names_no_owner(
    world, as_, a_paper
):
    """An ARC reviewer does not read the owner register (no lot.view_all):
    the application is printed for the home; naming an owner is refused."""
    from arc.models import ArcPaperReference
    from core.scoping import system_access

    client = as_("arc_reviewer")
    lot = world.lots["two_lots_1"]
    response = client.post(reverse("arc_paper_application"), {"lot": lot.label})
    assert response["Content-Type"] == "application/pdf"
    with system_access("persona"):
        ref = ArcPaperReference.objects.filter(kind="application").latest("pk")
    assert ref.lot_id == lot.pk and ref.person_id is None
    named = client.post(
        reverse("arc_paper_application"),
        {"lot": lot.label, "person": str(world["two_lots"].person.pk)},
    )
    assert named["Content-Type"].startswith("text/html")
    with system_access("persona"):
        assert ArcPaperReference.objects.filter(kind="application").count() == 1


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
    # The letter names who agreed; the applicant downloads it.
    letter = owner.get(reverse("arc_letter", args=[a_review.pk, decision.pk]))
    assert letter.status_code == 200 and letter["Content-Type"] == "application/pdf"
    assert "Decided by:" in pdf_text(letter.content)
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
    """The persona ARC has one reviewer (default arc.approvals_required 2):
    the request goes on the board agenda once; board members not recused
    vote with the minutes reference; the lone reviewer no longer votes."""
    from arc import services as arc
    from core.scoping import system_access
    from governance.models_agenda import AgendaItem

    reviewer, board = as_("arc_reviewer"), as_(who)
    other = next(b for b in BOARD if b != who)
    second = as_(other)
    effects.mark()
    response = _a_vote(reviewer, a_review)
    assert "committee member who is not recused" in _a_messages(response)
    a_review.refresh_from_db()
    assert a_review.referred_stage == arc.VoteStage.REVIEW
    assert len(effects.audit("arc.referred_to_meeting")) == 1
    assert _a_votes(a_review) == []
    with system_access("persona"):
        items = AgendaItem.objects.filter(title__startswith=f"ARC request #{a_review.pk}")
        assert items.count() == 1
    # arc.view_all: the board member finds the referred request on the review
    # list and in its export.
    assert b"Rear deck (persona)" in board.get(reverse("arc_list"), {"show": "all"}).content
    export = board.get(reverse("arc_list"), {"show": "all", "export": "csv"})
    assert export["Content-Type"].startswith("text/csv")
    assert world.lots["sole_owner"].label in export.content.decode()
    response = _a_vote(board, a_review)  # the minutes reference is required
    assert "minutes" in _a_messages(response).lower() and _a_votes(a_review) == []
    _a_vote(board, a_review, at_meeting=MINUTES)
    _a_vote(second, a_review, at_meeting=MINUTES)
    a_review.refresh_from_db()
    assert a_review.state == "approved"
    decision = a_review.decisions.get()
    assert decision.at_board_meeting == MINUTES
    assert sorted(decision.agreed_by) == sorted([world.user(who).pk, world.user(other).pk])


@pytest.mark.scenario("arc.two_votes", persona="sole_owner")
def test_a_send_back_for_changes_emails_the_owner_who_resubmits_the_same_request(
    world, as_, effects, a_review, a_second_reviewer
):
    reviewer, chair, owner = as_("arc_reviewer"), as_("committee_chair"), as_("sole_owner")
    _a_vote(reviewer, a_review, outcome="send_back", reasons="")
    assert _a_votes(a_review) == []  # comments are required
    _a_vote(reviewer, a_review, outcome="send_back", reasons="Show the gate on the plan.")
    effects.mark()
    _a_vote(chair, a_review, outcome="send_back", reasons="Show the gate on the plan.")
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
    _a_vote(reviewer, a_review)
    a_review.refresh_from_db()
    if need == 3:
        assert a_review.referred_stage == arc.VoteStage.REVIEW and a_review.state == "in_review"
        assert len(effects.audit("arc.referred_to_meeting")) == 1
        assert _a_votes(a_review) == []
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
