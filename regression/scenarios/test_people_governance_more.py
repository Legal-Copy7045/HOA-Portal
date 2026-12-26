"""More persona scenarios (B083): violations, records requests, document
visibility, common-area bookings, login suspension, sysadmin nominations and
the sale of a home, each walked as every persona it concerns, with the
refusals and side effects (emails, Paper mail, My items, audit)."""

import datetime

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from compliance.services import ComplianceError
from core.workflow import WorkflowError
from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db

DECIDE_ERRORS = (PermissionDenied, WorkflowError, ComplianceError)

OUTSIDERS = ["joint_a", "tenant", "view_only", "former_owner", "committee_chair", "sysadmin"]


def _refused(response) -> bool:
    return response.status_code in (403, 404)


# --- 1. Violations ----------------------------------------------------------------------------


def _violation(world, lot_name="sole_owner", who="secretary"):
    from compliance import services as compliance

    return compliance.report(
        lot=world.lots[lot_name],
        category="parking",
        description="Boat in the driveway (persona)",
        actor=world.user(who),
    )


def _notice(world, v, who="secretary"):
    from compliance import services as compliance

    return compliance.VIOLATION.apply(v, "send_notice", actor=world.user(who))


@pytest.mark.scenario("violation.report")
@pytest.mark.parametrize("who", [*P.BOARD, "manager"])
def test_the_board_and_manager_report_and_notice_a_violation(world, as_, effects, who):
    v = _violation(world, who=who)
    assert effects.audit("violation.reported")[-1].actor_id == world.user(who).pk
    v = _notice(world, v, who=who)
    assert v.state == "noticed"
    assert effects.audit("violation.send_notice")
    # The owner now sees it (the Reported stage is the board's alone).
    page = as_("sole_owner").get(reverse("violation_detail", args=[v.pk]))
    assert page.status_code == 200
    assert "Boat in the driveway (persona)" in page.content.decode()


@pytest.mark.scenario("violation.report")
@pytest.mark.parametrize("who", ["sole_owner", "tenant", "arc_reviewer", "auditor", "sysadmin"])
def test_people_who_do_not_manage_violations_cannot_report_one(world, effects, who):
    with pytest.raises((PermissionDenied, ComplianceError)):
        _violation(world, lot_name="two_lots_1", who=who)
    assert _violations(world, "two_lots_1") == 0
    assert effects.nothing_changed(), effects.changes()


def _violations(world, lot_name) -> int:
    from compliance.models import Violation
    from core.scoping import system_access

    with system_access("persona violations"):
        return Violation.objects.filter(lot=world.lots[lot_name]).count()


@pytest.mark.scenario("violation.report")
@pytest.mark.parametrize("who", OUTSIDERS)
def test_another_homes_violation_is_404(world, as_, effects, who):
    v = _notice(world, _violation(world))
    effects.mark()
    response = as_(who).get(reverse("violation_detail", args=[v.pk]))
    assert response.status_code in (403, 404), f"{who}: {response.status_code}"
    assert "Boat in the driveway (persona)" not in response.content.decode()
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("violation.report")
@pytest.mark.parametrize("who", ["manager", "arc_reviewer", "sole_owner", "auditor"])
def test_nobody_off_the_board_decides_a_violation(world, effects, who):
    """The manager never decides; nor anyone else off the board."""
    from compliance import services as compliance

    v = _notice(world, _violation(world, lot_name="two_lots_1"))
    effects.mark()
    for action, note in (("mark_cured", ""), ("dismiss", "Persona")):
        with pytest.raises(DECIDE_ERRORS):
            compliance.VIOLATION.apply(v, action, actor=world.user(who), note=note)
    v.refresh_from_db()
    assert v.state == "noticed", f"{who} changed the violation to {v.state}"
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("violation.report")
@pytest.mark.parametrize("who", ["president", "secretary"])
def test_a_board_member_dismisses_a_violation(world, effects, who):
    from compliance import services as compliance

    v = _notice(world, _violation(world, lot_name="two_lots_1"))
    effects.mark()
    v = compliance.VIOLATION.apply(v, "dismiss", actor=world.user(who), note="Persona")
    assert v.state == "dismissed"
    assert effects.audit()[-1].actor_id == world.user(who).pk


@pytest.mark.scenario("violation.report", persona="treasurer")
def test_a_board_member_never_decides_a_violation_on_their_own_home(world, effects):
    from compliance import services as compliance

    v = _notice(world, _violation(world, lot_name="treasurer", who="secretary"))
    with pytest.raises(DECIDE_ERRORS):
        compliance.VIOLATION.apply(v, "dismiss", actor=world.user("treasurer"), note="Mine")
    assert effects.audit("policy.own_matter_refused")
    v.refresh_from_db()
    assert v.state == "noticed"
    # Another board member may.
    v = compliance.VIOLATION.apply(v, "dismiss", actor=world.user("president"), note="Persona")
    assert v.state == "dismissed"


@pytest.mark.scenario("violation.report")
@pytest.mark.parametrize(
    ("who", "lot_name"), [("sole_owner", "sole_owner"), ("paper_owner", "paper_owner")]
)
def test_the_notice_letter_reaches_the_owner_by_their_chosen_way(world, effects, who, lot_name):
    """Noticing records the step only (docs/claude/comms.md: the violation
    notice is a PDF, "Send by email" or "Send by paper mail" beside it): the owner
    who chose email gets it attached; the paper owner gets a Paper mail letter."""
    from comms import document_send

    v = _notice(world, _violation(world, lot_name=lot_name))
    assert not effects.emailed(who), "noticing alone emails nobody (the send step does)"
    channel = "email" if who == "sole_owner" else "mail"
    document_send.send(
        "violation_notice", str(v.pk), channel=channel, actor=world.user("secretary")
    )
    if channel == "email":
        got = effects.emailed(who)
        assert got and got[-1].attachments, f"{who}: no notice emailed with its PDF"
    else:
        assert effects.letters_for(who), f"{who}: no Paper mail letter queued"
    assert effects.audit("document.sent")


@pytest.mark.scenario("violation.report")
@pytest.mark.parametrize("who", ["sole_owner", "paper_owner"])
def test_the_owners_hear_of_the_hearing_and_the_decision(world, as_, effects, who):
    """The board sets a hearing and decides: an owner with a login is emailed at
    once both times; the paper owner gets each letter by Paper mail from the page."""
    from comms import document_send

    v = _notice(world, _violation(world, lot_name=who))
    day = timezone.localdate() + datetime.timedelta(days=30)
    form = {"hearing_at": f"{day:%Y-%m-%d}T19:00", "hearing_place": "Community room (persona)"}
    url = reverse("violation_action", args=[v.pk, "schedule_hearing"])
    effects.mark()
    # Nobody off the board and management sets it, the owner included.
    for other in ("sole_owner", "auditor", "tenant"):
        as_(other).post(url, form)
    v.refresh_from_db()
    assert v.state == "noticed"
    as_("secretary").post(url, form)
    v.refresh_from_db()
    assert v.state == "hearing" and v.hearing_place == "Community room (persona)"
    if who == "sole_owner":
        assert effects.emailed(who), "the owner was not told of the hearing"
        page = as_(who).get(reverse("violation_detail", args=[v.pk])).content.decode()
        assert "Community room (persona)" in page
        r = as_(who).post(reverse("violation_respond", args=[v.pk]), {"text": "I will come."})
        assert r.status_code == 302
        v.refresh_from_db()
        assert v.state == "hearing", "an answer canceled the hearing"
    else:
        document_send.send(
            "violation_notice", f"{v.pk}-hearing", channel="mail", actor=world.user("secretary")
        )
        assert effects.letters_for(who)
    effects.mark()
    note = {"note": "Upheld by the board (persona)."}
    as_("president").post(reverse("violation_action", args=[v.pk, "uphold"]), note)
    v.refresh_from_db()
    assert v.state == "upheld"
    if who == "sole_owner":
        assert effects.emailed(who), "the owner was not told of the decision"


# --- 2. Records requests ----------------------------------------------------------------------


def _records(world, who):
    from governance import services as governance

    return governance.submit_records_request(
        description="The 2025 audit (persona)", actor=world.user(who)
    )


@pytest.mark.scenario("records_request.submit")
@pytest.mark.parametrize("who", ["sole_owner", "joint_a", "two_lots", "paper_owner", "president"])
def test_owners_file_a_records_request_and_the_board_sees_it_in_my_items(world, as_, effects, who):
    from core.my_items import items_for

    r = _records(world, who)
    assert effects.audit("records_request.submitted")
    assert as_(who).get(reverse("records_request_detail", args=[r.pk])).status_code == 200
    url = reverse("records_request_detail", args=[r.pk])
    for board in P.BOARD:
        links = [
            getattr(i, "url", "") or getattr(i, "link", "") for i in items_for(world.user(board))
        ]
        if board == who:
            assert url not in links, f"{board}'s own request is in their own My items"
        else:
            assert url in links, f"{board} is not told of {who}'s records request"


@pytest.mark.scenario("records_request.submit")
@pytest.mark.parametrize(
    "who", ["tenant", "authorized", "view_only", "former_owner", "sysadmin", "manager"]
)
def test_non_owners_cannot_file_a_records_request(world, effects, who):
    from governance.models import RecordsRequest
    from governance.services import GovernanceError

    with pytest.raises((PermissionDenied, GovernanceError)):
        _records(world, who)
    from core.scoping import system_access

    with system_access("persona records requests"):
        assert not RecordsRequest.objects.filter(description="The 2025 audit (persona)").exists()
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("records_request.submit")
@pytest.mark.parametrize(
    "who", ["joint_a", "tenant", "view_only", "former_owner", "sysadmin", "committee_member"]
)
def test_another_owners_records_request_is_404(world, as_, effects, who):
    r = _records(world, "sole_owner")
    effects.mark()
    response = as_(who).get(reverse("records_request_detail", args=[r.pk]))
    assert response.status_code in (403, 404), f"{who}: {response.status_code}"
    assert "The 2025 audit (persona)" not in response.content.decode()
    assert effects.nothing_changed(), effects.changes()


# --- 3. Document visibility -------------------------------------------------------------------


def _document(world, *, visibility, lot_name=None, title="Persona document"):
    from documents import services as documents
    from documents.tests.helpers import pdf

    return documents.create_document(
        title=title,
        category="lot" if lot_name else "other",
        visibility=visibility,
        lot=world.lots[lot_name] if lot_name else None,
        file=pdf(),
        actor=world.user("secretary"),
    )


LOT_DOC_READERS = ["joint_a", "joint_b", "authorized", "view_only", *P.BOARD, "manager", "auditor"]
LOT_DOC_REFUSED = [
    "sole_owner",
    "mixed_sole",
    "tenant",
    "former_owner",
    "committee_chair",
    "sysadmin",
]


@pytest.mark.scenario("document.visibility")
@pytest.mark.parametrize("who", LOT_DOC_READERS + LOT_DOC_REFUSED)
def test_a_homes_document_opens_for_that_home_and_the_board_side_only(world, as_, effects, who):
    doc = _document(world, visibility="lot", lot_name="joint", title="Drainage survey (persona)")
    effects.mark()
    client = as_(who)
    detail = client.get(reverse("document_detail", args=[doc.pk]))
    download = client.get(reverse("document_download", args=[doc.pk]))
    if who in LOT_DOC_READERS:
        assert detail.status_code == 200, f"{who}: {detail.status_code}"
        assert "Drainage survey (persona)" in detail.content.decode()
        assert download.status_code == 200, f"{who}: download {download.status_code}"
        assert b"".join(download.streaming_content if download.streaming else [download.content])
    else:
        assert _refused(detail) and _refused(download), f"{who}: {detail.status_code}"
        assert "Drainage survey (persona)" not in detail.content.decode()
        assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("document.visibility", persona="buyer")
def test_after_a_sale_the_buyer_sees_only_what_goes_with_the_home(world, as_, effects):
    """D194 (owner 2026-12-09, "Seller-only + goes with home"): the persona
    world's sale was 30 days ago. A home document added before it stays the
    seller's; ticked "Goes with the home" it reaches the buyer; one added
    after the sale is the buyer's. The board side reads all three."""
    import datetime

    from django.utils import timezone

    from core.scoping import system_access
    from documents import services as documents
    from documents.models import Document

    def added(title, days_ago):
        doc = _document(world, visibility="lot", lot_name="sold", title=title)
        with system_access("persona: when the document was added"):
            Document.objects.filter(pk=doc.pk).update(
                created_at=timezone.now() - datetime.timedelta(days=days_ago)
            )
        return doc

    sellers = added("Deck approval letter (persona seller)", 60)
    survey = added("Plat survey (persona)", 90)
    buyers = added("Mailbox note (persona buyer)", 5)

    def opens(who, doc):
        return as_(who).get(reverse("document_detail", args=[doc.pk])).status_code == 200

    # Signed in first (signing in is recorded); the refusals change nothing
    # (opening one's own document is logged, so it comes after).
    as_("buyer").get(reverse("documents"))
    as_("former_owner").get(reverse("documents"))
    effects.mark()
    assert not opens("buyer", sellers) and not opens("buyer", survey)
    assert "Deck approval letter" not in as_("buyer").get(reverse("documents")).content.decode()
    # The former owner has no home left: no document at all (as before).
    assert not opens("former_owner", sellers)
    assert effects.nothing_changed(), effects.changes()
    assert opens("buyer", buyers)
    documents.set_transfers_with_lot(survey, value=True, actor=world.user("secretary"))
    assert opens("buyer", survey) and not opens("buyer", sellers)
    for who in (*P.BOARD, "manager"):
        assert all(opens(who, d) for d in (sellers, survey, buyers)), who


@pytest.mark.scenario("document.visibility", persona="buyer")
def test_documents_for_this_home_follow_the_ownership_era(world, as_, effects):
    """D-HOME-DOCS (0.107.0, owner 2026-12-13): the sold home's page lists
    every document of every period for the board, manager and auditor; the
    buyer's My home lists only the buyer's own period (and what goes with the
    home), never the seller's; reading the lists changes nothing."""
    import datetime

    from django.utils import timezone

    from core.scoping import system_access
    from documents.models import Document

    def added(title, days_ago):
        doc = _document(world, visibility="lot", lot_name="sold", title=title)
        with system_access("persona: when the document was added"):
            Document.objects.filter(pk=doc.pk).update(
                created_at=timezone.now() - datetime.timedelta(days=days_ago)
            )
        return doc

    added("Fence permit (persona seller)", 60)
    added("Gate code note (persona buyer)", 5)
    home = reverse("lot_detail", args=[world.lots["sold"].pk])
    as_("buyer").get(reverse("my_lot"))
    effects.mark()
    page = as_("buyer").get(reverse("my_lot")).content.decode()
    assert 'data-testid="home-docs"' in page
    assert "Gate code note (persona buyer)" in page
    assert "Fence permit (persona seller)" not in page
    for who in (*P.BOARD, "manager", "auditor"):
        page = as_(who).get(home).content.decode()
        assert "Fence permit (persona seller)" in page, who
        assert "Gate code note (persona buyer)" in page, who
    assert effects.nothing_changed(), effects.changes()


BOARD_DOC_READERS = [*P.BOARD, "manager", "auditor"]
BOARD_DOC_REFUSED = [
    "sole_owner",
    "joint_a",
    "tenant",
    "authorized",
    "committee_chair",
    "arc_reviewer",
    "former_owner",
    "sysadmin",
]


@pytest.mark.scenario("document.visibility")
@pytest.mark.parametrize("who", BOARD_DOC_READERS + BOARD_DOC_REFUSED)
def test_a_board_document_stays_on_the_board_side(world, as_, effects, who):
    doc = _document(world, visibility="board", title="Counsel letter (persona)")
    effects.mark()
    client = as_(who)
    detail = client.get(reverse("document_detail", args=[doc.pk]))
    download = client.get(reverse("document_download", args=[doc.pk]))
    listing = client.get(reverse("documents")).content.decode()
    if who in BOARD_DOC_READERS:
        assert detail.status_code == 200 and download.status_code == 200, who
        assert "Counsel letter (persona)" in detail.content.decode()
    else:
        assert _refused(detail) and _refused(download), f"{who}: {detail.status_code}"
        assert "Counsel letter" not in listing
        assert effects.nothing_changed(), effects.changes()


# --- 4. Common-area bookings ------------------------------------------------------------------


@pytest.fixture
def area(world):
    from community import reservations
    from community import services as community

    clubhouse = community.save_common_area(
        name="Clubhouse (persona)", kind="amenity", actor=world.user("president")
    )
    reservations.save_area_settings(
        clubhouse,
        bookable=True,
        needs_approval=True,
        allow_tenants=True,
        actor=world.user("president"),
    )
    return clubhouse


def _when(days=5):
    start = (timezone.now() + datetime.timedelta(days=days)).replace(
        hour=15, minute=0, second=0, microsecond=0
    )
    return start, start + datetime.timedelta(hours=2)


def _book(world, area, who, lot_name, days=5):
    from community import reservations

    starts, ends = _when(days)
    return reservations.request_reservation(
        area=area,
        lot_id=world.lots[lot_name].pk,
        starts_at=starts,
        ends_at=ends,
        purpose="Birthday (persona)",
        actor=world.user(who),
    )


@pytest.mark.scenario("reservation.request")
@pytest.mark.parametrize(
    ("who", "lot_name"),
    [
        ("sole_owner", "sole_owner"),
        ("tenant", "sole_owner"),
        ("two_lots", "two_lots_2"),
        ("joint_b", "joint"),
    ],
)
def test_owners_and_tenants_request_a_booking_and_a_board_member_confirms(
    world, effects, area, who, lot_name
):
    from community import reservations

    res = _book(world, area, who, lot_name)
    assert res.state == "pending"
    assert effects.audit("reservation.requested")
    assert effects.emailed(who), f"{who} got no 'received' email"
    res = reservations.approve(res, actor=world.user("director"))
    assert res.state == "confirmed"
    assert effects.audit("reservation.approved")


@pytest.mark.scenario("reservation.request")
@pytest.mark.parametrize(
    ("who", "lot_name"),
    [
        ("view_only", "joint"),
        ("authorized", "joint"),
        ("former_owner", "sold"),
        ("sysadmin", "sole_owner"),
        ("sole_owner", "joint"),
    ],
)
def test_people_who_may_not_book_for_that_home_are_refused(world, area, effects, who, lot_name):
    from community.reservations import ReservationError

    effects.mark()
    with pytest.raises((PermissionDenied, ReservationError)):
        _book(world, area, who, lot_name)
    assert _bookings(area) == 0
    assert effects.nothing_changed(), effects.changes()


def _bookings(area) -> int:
    from community.models import Reservation
    from core.scoping import system_access

    with system_access("persona bookings"):
        return Reservation.objects.filter(area=area).count()


@pytest.mark.scenario("reservation.request")
@pytest.mark.parametrize("who", ["president", "sole_owner", "tenant"])
def test_nobody_confirms_a_booking_for_their_own_home_or_without_the_boards_power(
    world, area, effects, who
):
    from community import reservations

    owner, lot = ("president", "president") if who == "president" else ("two_lots", "two_lots_1")
    res = _book(world, area, owner, lot)
    effects.mark()
    with pytest.raises((PermissionDenied, reservations.ReservationError)):
        reservations.approve(res, actor=world.user(who))
    res.refresh_from_db()
    assert res.state == "pending", f"{who} confirmed it"
    assert effects.nothing_changed(), effects.changes()


# --- 5. Login suspension (D-SUSPEND) ----------------------------------------------------------


def _suspend(client, world, subject):
    return client.post(
        reverse("login_suspend", args=[world.user(subject).pk]),
        {"reason": "compromised", "note": ""},
    )


def _state(world, key):
    from accounts import suspension

    world.user(key).refresh_from_db()
    return suspension.state_of(world.user(key))


@pytest.mark.scenario("login.suspension")
@pytest.mark.parametrize("who", ["president", "director"])
def test_a_board_member_suspends_an_owners_login_and_it_is_signed_out(world, as_, effects, who):
    _suspend(as_(who), world, "sole_owner")
    assert _state(world, "sole_owner").suspended, "the owner's login is not suspended"
    assert world.user("sole_owner").is_active is False
    assert effects.audit("login.suspended")


@pytest.mark.scenario("login.suspension")
@pytest.mark.parametrize("who", ["manager", "auditor", "sole_owner", "committee_chair", "tenant"])
def test_nobody_off_the_board_suspends_an_owners_login(world, as_, effects, who):
    client = as_(who)
    effects.mark()
    response = _suspend(client, world, "two_lots")
    assert response.status_code in (302, 403, 404)
    assert not _state(world, "two_lots").suspended, f"{who} suspended an owner"
    assert world.user("two_lots").is_active
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("login.suspension", persona="sysadmin")
def test_the_sysadmin_suspends_board_and_staff_logins_only(world, as_, effects):
    client = as_("sysadmin")
    _suspend(client, world, "sole_owner")
    assert not _state(world, "sole_owner").suspended, "the sysadmin suspended an owner"
    response = client.post(
        reverse("login_suspend_staff"),
        {"who": str(world.user("manager").pk), "reason": "compromised"},
    )
    assert response.status_code == 302
    assert _state(world, "manager").suspended, "the sysadmin could not suspend the manager"
    board_told = [m for m in effects.emails if any(world[b].email in m.to for b in P.BOARD)]
    assert board_told, "the board was not emailed of an emergency suspension"


@pytest.mark.scenario("login.suspension")
@pytest.mark.parametrize(("who", "subject"), [("president", "president"), ("director", "director")])
def test_nobody_suspends_their_own_login(world, as_, who, subject):
    _suspend(as_(who), world, subject)
    assert not _state(world, subject).suspended


@pytest.mark.scenario("login.suspension")
@pytest.mark.parametrize("who", ["president"])
def test_nobody_suspends_their_own_households_login(world, as_, who):
    """The president is added as an authorized contact on the joint home, then
    tries to suspend joint_a (their household)."""
    from community import services as community
    from community.models import Account
    from core.policy import SYSTEM
    from core.scoping import system_access

    with system_access("persona household"):
        account = Account.objects.get(lot=world.lots["joint"], closed_on__isnull=True)
    community.add_account_contact(
        account, person=world["president"].person, kind="authorized", actor=SYSTEM
    )
    _suspend(as_(who), world, "joint_a")
    assert not _state(world, "joint_a").suspended, "a board member suspended their own household"


# --- 6. Sysadmin nomination --------------------------------------------------------------------


def _nominate(client, world, person_key):
    return client.post(reverse("sysadmin_nominate", args=[world[person_key].person.pk]))


def _nomination(world, person_key):
    from community.models import SysadminNomination
    from core.scoping import system_access

    with system_access("persona nomination"):
        return (
            SysadminNomination.objects.filter(person=world[person_key].person)
            .order_by("-id")
            .first()
        )


def _is_sysadmin(world, key):
    from community.models import Role, RoleAssignment
    from core.scoping import system_access

    with system_access("persona sysadmin"):
        return (
            RoleAssignment.objects.filter(person=world[key].person, role=Role.SYSADMIN)
            .active()
            .exists()
        )


@pytest.mark.scenario("sysadmin.nomination")
@pytest.mark.parametrize("who", ["secretary", "director"])
def test_a_nomination_needs_a_different_board_member_to_approve(world, as_, effects, who):
    _nominate(as_("president"), world, "committee_chair")
    nomination = _nomination(world, "committee_chair")
    assert nomination is not None, "the nomination was not recorded"
    assert effects.audit("role.sysadmin_nominated")
    # The nominator cannot approve their own nomination.
    as_("president").post(reverse("nomination_decide", args=[nomination.pk, "approve"]))
    assert not _is_sysadmin(world, "committee_chair")
    as_(who).post(reverse("nomination_decide", args=[nomination.pk, "approve"]))
    assert _is_sysadmin(world, "committee_chair"), f"{who}'s approval did not grant it"


@pytest.mark.scenario("sysadmin.nomination")
@pytest.mark.parametrize("who", ["manager", "sole_owner", "sysadmin", "auditor"])
def test_only_the_board_nominates(world, as_, effects, who):
    client = as_(who)
    effects.mark()
    response = _nominate(client, world, "committee_chair")
    assert _refused(response) or response.status_code == 302
    assert _nomination(world, "committee_chair") is None, f"{who} nominated a sysadmin"
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("sysadmin.nomination")
@pytest.mark.parametrize("who", ["manager", "sole_owner", "auditor", "sysadmin"])
def test_nobody_off_the_board_approves_a_nomination(world, as_, effects, who):
    _nominate(as_("president"), world, "committee_chair")
    nomination = _nomination(world, "committee_chair")
    assert nomination is not None
    client = as_(who)
    effects.mark()
    response = client.post(reverse("nomination_decide", args=[nomination.pk, "approve"]))
    assert _refused(response) or response.status_code == 302
    assert not _is_sysadmin(world, "committee_chair"), f"{who}'s approval granted sysadmin"
    nomination.refresh_from_db()
    assert nomination.outcome in ("", None), f"{who} decided the nomination"
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("sysadmin.nomination", persona="director")
def test_nobody_nominates_themselves(world, as_):
    _nominate(as_("director"), world, "director")
    assert _nomination(world, "director") is None


# --- 7. The sale of a home -------------------------------------------------------------------

FORWARD = "77 Elsewhere Road\nExampletown, PA 19001"


def _sell(world, as_, effects, seller, lot_name, *, post: bool):
    """The board's Transfer to new owner flow (sale, owners, review) and its
    Confirm, as the treasurer, telling the leaving owner as they chose."""
    from community import transfer_flow

    lot = world.lots[lot_name]
    client = as_("treasurer")
    today = timezone.localdate().isoformat()
    r = client.post(
        reverse("lot_transfer_sale", args=[lot.pk]),
        {
            "transfer_date": today,
            "kind": "sale",
            "contribution_method": "exempt",
            "exemption": "other",
            "exemption_reason": "Persona",
        },
    )
    assert r.status_code == 302, r.content[:1500]
    r = client.post(
        reverse("lot_transfer_owners", args=[lot.pk]),
        {
            "action": "add_new",
            "display_name": "Fictional Buyer",
            "email": "fictional.buyer@example.org",
        },
    )
    assert r.status_code in (200, 302)
    client.get(reverse("lot_transfer_review", args=[lot.pk]))
    data = client.session[transfer_flow.SESSION_PREFIX + str(lot.pk)]
    pid = world[seller].person.pk
    choice = {"email": not post, "post": post, "skip": False, "address": FORWARD if post else ""}
    effects.mark()
    transfer_flow.complete(
        lot,
        dict(data),
        invite=False,
        tell=True,
        actor=world.user("treasurer"),
        token=data["token"],
        choices={pid: choice},
    )
    return lot


@pytest.mark.scenario("transfer.sale")
@pytest.mark.parametrize(
    ("who", "lot_name", "post"),
    [("sole_owner", "sole_owner", False), ("paper_owner", "paper_owner", True)],
)
def test_a_sale_tells_the_leaving_owner_and_leaves_them_read_only(
    world, as_, effects, who, lot_name, post
):
    lot = _sell(world, as_, effects, who, lot_name, post=post)
    if post:
        assert effects.letters_for(who), f"{who}: no Paper mail notice to the forwarding address"
    else:
        assert effects.emailed(who), f"{who}: no email telling them of the sale"
    assert effects.audit("transfer_flow.sellers_told")
    # The seller is now a former owner: their history only, not the home.
    client = as_(who)
    assert client.get(reverse("my_history")).status_code == 200
    assert _refused(client.get(reverse("lot_detail", args=[lot.pk])))
    text = client.get(reverse("my_account")).content.decode()
    assert lot.street_address not in text or client.get(reverse("my_account")).status_code != 200


@pytest.mark.scenario("transfer.sale", persona="sole_owner")
def test_a_sale_closes_the_sellers_open_request_and_restarts_the_notice(world, as_, effects):
    """Nothing of the seller's is left running for the buyer (#706): the open
    architectural request closes as withdrawn, and an open violation notice goes
    back to Reported until the board sends the new owner one of their own."""
    from arc import services as arc
    from arc.models import ArcRequest
    from compliance.models import Violation
    from core.scoping import system_access

    request = arc.create_request(
        lot=world.lots["sole_owner"],
        title="Side fence (persona)",
        description="4 ft black",
        actor=world.user("sole_owner"),
    )
    notice = _notice(world, _violation(world))
    assert notice.state == "noticed"
    _sell(world, as_, effects, "sole_owner", "sole_owner", post=False)
    with system_access("persona sale"):
        request = ArcRequest.objects.get(pk=request.pk)
        notice = Violation.objects.get(pk=notice.pk)
    assert request.state == "withdrawn"
    assert effects.audit("arc.sold")
    assert notice.state == "open"  # shown as Reported
    assert effects.audit("violation.home_sold")
    # The board sees it waiting for a fresh notice; the seller keeps theirs as it stood.
    assert as_("secretary").get(reverse("violation_detail", args=[notice.pk])).status_code == 200
    assert as_("sole_owner").get(reverse("violation_detail", args=[notice.pk])).status_code == 200


@pytest.mark.scenario("transfer.sale")
@pytest.mark.parametrize("who", ["buyer"])
def test_the_buyer_sees_the_home_and_not_the_sellers_time(world, as_, who):
    text = as_(who).get(reverse("my_account")).content.decode()
    assert world.lots["sold"].street_address in text
    assert world["former_owner"].person.display_name not in text


@pytest.mark.scenario("transfer.sale")
@pytest.mark.parametrize("who", ["manager", "sole_owner", "sysadmin", "president"])
def test_only_another_board_member_transfers_a_home(world, as_, effects, who):
    """ownership.manage is the board's; never one's own home."""
    from community import transfer_flow

    lot = world.lots["president"] if who == "president" else world.lots["two_lots_1"]
    client = as_(who)
    before = [o.person_id for o in _owners(lot)]
    effects.mark()
    r = client.post(
        reverse("lot_transfer_sale", args=[lot.pk]),
        {
            "transfer_date": timezone.localdate().isoformat(),
            "kind": "sale",
            "contribution_method": "exempt",
        },
    )
    assert r.status_code in (403, 404) or (
        r.status_code == 302 and "owners" not in r["Location"]
    ), f"{who}: {r.status_code} {r.get('Location', '')}"
    assert transfer_flow.SESSION_PREFIX + str(lot.pk) not in client.session
    assert [o.person_id for o in _owners(lot)] == before
    assert effects.nothing_changed(), effects.changes()


def _owners(lot):
    from community.models import Ownership
    from core.scoping import system_access

    with system_access("persona owners"):
        return list(Ownership.objects.active().filter(lot=lot).order_by("pk"))
