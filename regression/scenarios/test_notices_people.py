"""Notices, mail, events, people and anonymous access, for every persona.

Official notices (D44, D55): an owner who agreed to notices by email is
emailed; every other current owner on a deed gets paper; tenants, contacts
and former owners get neither. Announcements reach everyone who can read the
audience. A meeting notice is emailed by the worker, then the board prepares
the paper notices (the meeting's Notice panel, "Prepare paper notices").
"""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db

EMAIL_OWNERS = list(P.EMAIL_OWNERS)
PAPER_OWNERS = list(P.PAPER_OWNERS)
NOT_ON_A_DEED = ["tenant", "authorized", "view_only", "household_no_login", "former_owner"]


# --- Who gets official notices ---------------------------------------------------------------


@pytest.mark.scenario("notice.recipients")
@pytest.mark.parametrize("who", [*EMAIL_OWNERS, *PAPER_OWNERS, *NOT_ON_A_DEED, *P.STAFF])
def test_official_notice_recipients_follow_each_personas_choice(world, who):
    from community.services import owner_notice_recipients, paper_mail_groups
    from core.scoping import system_access

    with system_access("persona recipients"):
        emails, paper = owner_notice_recipients()
        letters = paper_mail_groups()
    p = world[who]
    on_paper = any(p.person.pk in g["people"] for g in letters)
    emailed = p.email in emails
    if who in EMAIL_OWNERS:
        assert emailed and not on_paper, who
    elif who in PAPER_OWNERS:
        assert not emailed and on_paper and p.person in paper, who
    else:
        assert not emailed and not on_paper, who


# --- Meeting notice (worker run, then the paper step) -----------------------------------------


@pytest.fixture
def meeting(world):
    from governance import services as governance

    return governance.create_meeting(
        title="Annual meeting (persona)",
        kind="annual",
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=40),
        agenda="1. Budget for next year",
        actor=world.user("secretary"),
    )


def _draft(as_, meeting, who="secretary"):
    response = as_(who).post(reverse("meeting_action", args=[meeting.pk, "notice"]))
    assert response.status_code == 302, response.status_code
    return _latest_comm()


def _latest_comm():
    from comms.models import OwnerCommunication
    from core.scoping import system_access

    with system_access("persona communication"):
        return OwnerCommunication.objects.latest("id")


@pytest.mark.scenario("notice.meeting")
@pytest.mark.parametrize("who", [*EMAIL_OWNERS, *PAPER_OWNERS, *NOT_ON_A_DEED])
def test_the_meeting_notice_reaches_each_owner_once_by_email_or_paper(
    world, as_, effects, meeting, approve_communication, who
):
    """0.83.0: the secretary drafts, the president approves; email and paper go
    out together from the one record (no separate paper step)."""
    comm = _draft(as_, meeting)
    assert not effects.emailed(who), "nothing goes out before the approval"
    effects.mark()
    approve_communication("president", comm)
    got = [m for m in effects.emailed(who) if comm.subject[:40] in m.subject]
    letters = effects.letters_for(who) if world[who].person else []
    if who in EMAIL_OWNERS:
        assert len(got) == 1 and not letters, f"{who}: {len(got)} emails, {len(letters)} letters"
    elif who in PAPER_OWNERS:
        assert not got and len(letters) == 1, f"{who}: {len(got)} emails, {len(letters)} letters"
    else:
        assert not got and not letters, who


@pytest.mark.scenario("notice.meeting")
@pytest.mark.parametrize("who", ["manager", "sole_owner", "tenant", "committee_chair", "sysadmin"])
def test_the_manager_drafts_a_meeting_notice_but_never_approves_it(
    world, as_, effects, meeting, who
):
    """The manager drafts; only a board member (never the writer) approves;
    nobody else drafts."""
    from comms import owner_comms
    from governance import services as governance

    if who == "manager":
        comm = governance.draft_notice(meeting, actor=world.user(who))
        as_(who).post(reverse("owner_communication_approve", args=[comm.pk]))
        assert owner_comms.status(comm).state == owner_comms.WAITING
        assert not effects.mailings
    else:
        with pytest.raises(Exception):  # noqa: B017 - PermissionDenied or GovernanceError
            governance.draft_notice(meeting, actor=world.user(who))


@pytest.mark.scenario("notice.meeting", persona="secretary")
def test_the_writer_never_approves_their_own_meeting_notice(world, as_, effects, meeting):
    from comms import owner_comms
    from core import approval_rules as ar

    # Where the board asks for another member (at first the writer may: D-ASK).
    ar._record(owner_comms.RULE, ar.APPROVERS, ar.OTHER, actor=None, how="persona")
    ar.forget()
    comm = _draft(as_, meeting)
    effects.mark()
    as_("secretary").post(reverse("owner_communication_approve", args=[comm.pk]))
    assert owner_comms.status(comm).state == owner_comms.WAITING
    assert not effects.mailings and not effects.emails


# --- Announcements ---------------------------------------------------------------------------


@pytest.mark.scenario("notice.announcement")
@pytest.mark.parametrize("who", [k for k in P.LOGINS if k != "unenrolled"])
def test_a_members_announcement_emails_everyone_who_can_read_it(
    world, effects, django_capture_on_commit_callbacks, who
):
    from unittest import mock

    from comms import services as comms
    from comms import tasks

    with (
        mock.patch.object(
            tasks.email_announcement,
            "defer",
            side_effect=lambda **kw: tasks.email_announcement(**kw),
        ),
        django_capture_on_commit_callbacks(execute=True),
    ):
        comms.publish_announcement(
            title="Pool opens Saturday (persona)",
            body="Bring a towel.",
            actor=world.user("director"),
        )
    got = [m for m in effects.emailed(who) if "Pool opens Saturday" in m.subject]
    # Written from the rule, not read from the code under test: every current
    # resident, the board side and the committees read members' news; a former
    # owner and the sysadmin do not.
    reads = who not in ("former_owner", "sysadmin")
    assert len(got) == (1 if reads else 0), f"{who}: {len(got)} emails, reads={reads}"


@pytest.mark.scenario("notice.announcement")
@pytest.mark.parametrize("who", [k for k in P.LOGINS if k != "unenrolled"])
def test_a_board_announcement_reaches_the_board_side_only(
    world, effects, django_capture_on_commit_callbacks, who
):
    from unittest import mock

    from comms import services as comms
    from comms import tasks

    with (
        mock.patch.object(
            tasks.email_announcement,
            "defer",
            side_effect=lambda **kw: tasks.email_announcement(**kw),
        ),
        django_capture_on_commit_callbacks(execute=True),
    ):
        comms.publish_announcement(
            title="Board only: counsel (persona)",
            body="Confidential.",
            audience="board",
            actor=world.user("director"),
        )
    got = [m for m in effects.emailed(who) if "counsel" in m.subject]
    # The board audience is the board side: the board, the manager and the auditor.
    staff = who in (*P.BOARD, "manager", "auditor")
    assert bool(got) == staff, f"{who}: {len(got)}"


# --- Events ----------------------------------------------------------------------------------


@pytest.mark.scenario("events.visibility")
@pytest.mark.parametrize("who", [k for k in P.LOGINS if k != "unenrolled"])
def test_board_events_stay_on_the_board_side_and_member_events_reach_residents(
    world, as_, effects, who
):
    from comms import services as comms

    board_event = comms.create_event(
        title="Executive session (persona)",
        starts_at=timezone.now() + datetime.timedelta(days=3),
        audience="board",
        actor=world.user("president"),
    )
    picnic = comms.create_event(
        title="Picnic (persona)",
        starts_at=timezone.now() + datetime.timedelta(days=4),
        actor=world.user("president"),
    )
    effects.mark()
    client = as_(who)
    board = client.get(reverse("event_detail", args=[board_event.pk]))
    picnic_page = client.get(reverse("event_detail", args=[picnic.pk]))
    # From the rules: the board side (board, manager, auditor) sees board events;
    # every current member of the community sees members' events; the
    # sysadmin and a former owner see neither.
    if who in (*P.BOARD, "manager", "auditor"):
        assert board.status_code == 200 and "Executive session" in board.content.decode()
    else:
        assert board.status_code in (403, 404), f"{who} opened the board event"
        assert "Executive session" not in board.content.decode()
    if who not in ("sysadmin", "former_owner"):
        assert picnic_page.status_code == 200, f"{who}: {picnic_page.status_code}"
        assert "Picnic (persona)" in picnic_page.content.decode()
    else:
        assert picnic_page.status_code in (403, 404), f"{who}: {picnic_page.status_code}"
        assert "Picnic (persona)" not in picnic_page.content.decode()
    assert effects.nothing_changed(), effects.changes()


# --- Account change requests (D41) -----------------------------------------------------------


def _account(world, lot_name):
    from community.models import Account
    from core.scoping import system_access

    with system_access("persona account"):
        return Account.objects.get(lot=world.lots[lot_name], closed_on__isnull=True)


@pytest.mark.scenario("account_change.request")
@pytest.mark.parametrize(
    ("who", "lot_name"),
    [
        ("sole_owner", "sole_owner"),
        ("joint_a", "joint"),
        ("mixed_sole", "mixed"),
        ("two_lots", "two_lots_2"),
    ],
)
def test_an_owner_asks_and_a_different_board_member_approves(world, effects, who, lot_name):
    from community import services
    from community.models import AccountContact

    change = services.request_account_change(
        _account(world, lot_name),
        action="add",
        kind="authorized",
        name="Fictional Helper",
        no_login=True,
        actor=world.user(who),
    )
    assert change.state == "pending"
    services.decide_account_change(change, approve=True, actor=world.user("secretary"))
    from core.scoping import system_access

    with system_access("persona contact"):
        assert AccountContact.objects.filter(
            account=_account(world, lot_name), person__display_name="Fictional Helper"
        ).exists()
    assert effects.audit()


def _changes(**filters) -> int:
    from community.models import AccountChangeRequest
    from core.scoping import system_access

    with system_access("persona account changes"):
        return AccountChangeRequest.objects.filter(**filters).count()


def _ask(world, who, lot_name):
    from community import services

    return services.request_account_change(
        _account(world, lot_name),
        action="add",
        kind="authorized",
        name="Fictional Helper",
        no_login=True,
        actor=world.user(who),
    )


@pytest.mark.scenario("account_change.request")
@pytest.mark.parametrize(
    "who", ["authorized", "view_only", "tenant", "former_owner", "sysadmin", "manager"]
)
def test_people_not_on_the_deed_cannot_ask_for_an_account_change(world, effects, who):
    from django.core.exceptions import PermissionDenied

    from community.services import CommunityError

    lot = "sole_owner" if who == "tenant" else "joint"
    before = _changes()
    with pytest.raises((PermissionDenied, CommunityError)):
        _ask(world, who, lot)
    assert _changes() == before
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("account_change.request")
@pytest.mark.parametrize("who", ["manager", "sole_owner", "auditor"])
def test_nobody_off_the_board_decides_an_account_change(world, effects, who):
    """The manager never decides (D41: a board member other than the requester)."""
    from django.core.exceptions import PermissionDenied

    from community import services
    from community.services import CommunityError

    change = _ask(world, "two_lots", "two_lots_2")
    effects.mark()
    with pytest.raises((PermissionDenied, CommunityError)):
        services.decide_account_change(change, approve=True, actor=world.user(who))
    change.refresh_from_db()
    assert change.state == "pending"
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("account_change.request")
@pytest.mark.parametrize("who", ["manager", "sole_owner", "auditor"])
def test_nobody_off_the_board_declines_an_account_change(world, effects, who):
    """Declining needs only account.approve_change (no inner service), so it
    is walked on its own."""
    from django.core.exceptions import PermissionDenied

    from community import services
    from community.services import CommunityError

    change = _ask(world, "two_lots", "two_lots_2")
    effects.mark()
    with pytest.raises((PermissionDenied, CommunityError)):
        services.decide_account_change(change, approve=False, actor=world.user(who))
    change.refresh_from_db()
    assert change.state == "pending" and change.decided_by_id is None
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("account_change.request", persona="president")
def test_a_board_member_never_approves_a_change_to_their_own_account(world, effects):
    from django.core.exceptions import PermissionDenied

    from community import services
    from community.services import CommunityError

    change = _ask(world, "president", "president")
    effects.mark()
    with pytest.raises((PermissionDenied, CommunityError)):
        services.decide_account_change(change, approve=True, actor=world.user("president"))
    change.refresh_from_db()
    assert change.state == "pending"


# --- Anonymous and the vendor form -----------------------------------------------------------

PROTECTED = ["my_account", "my_lot", "lot_list", "system_status", "my_items"]


@pytest.mark.scenario("auth.anonymous_refused", persona="anonymous")
@pytest.mark.parametrize("name", PROTECTED)
def test_nobody_signed_out_reaches_a_portal_page(world, as_, name):
    response = as_("anonymous").get(reverse(name))
    assert response.status_code == 302
    assert "/accounts/login" in response["Location"] or "login" in response["Location"]


@pytest.mark.scenario("vendor.onboarding_form", persona="vendor")
def test_the_vendor_form_without_its_link_shows_no_one_elses_data(world, as_, effects):
    client = as_("vendor")
    start = client.get(reverse("vendor_onboarding_start", args=["not-a-real-token"]))
    assert start.status_code in (200, 302, 400, 404)
    form = client.get(reverse("vendor_onboarding_form"))
    assert form.status_code in (302, 400, 403, 404), form.status_code
    assert b"Persona Lane" not in start.content + form.content
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("vendor.onboarding_form", persona="anonymous")
def test_the_vendor_review_pages_need_the_board(world, as_, effects):
    response = as_("anonymous").get(reverse("vendor_onboarding_list"))
    assert response.status_code == 302 and "login" in response["Location"]
    assert b"Persona" not in response.content
    assert effects.nothing_changed(), effects.changes()


# --- Sign-in rules beyond the happy path ------------------------------------------------------


@pytest.mark.scenario("auth.password_only_refused")
@pytest.mark.parametrize("who", [k for k in P.LOGINS if k != "unenrolled"])
def test_a_password_alone_never_signs_a_persona_in(world, client_factory, who):
    client = client_factory()
    client.post(reverse("account_login"), {"login": world[who].email, "password": P.PASSWORD})
    assert client.session.get("_auth_user_id") is None
    assert client.get(reverse("my_items")).status_code == 302


@pytest.mark.scenario("auth.unenrolled_only_enrolls", persona="unenrolled")
def test_a_login_without_a_second_factor_can_only_enroll(world, as_, effects):
    client = as_("unenrolled")
    effects.mark()
    for name in ("my_items", "my_account", "lot_list"):
        response = client.get(reverse(name))
        assert response.status_code in (302, 403, 404), name
        if response.status_code == 302:
            assert (
                "mfa" in response["Location"]
                or "setup" in response["Location"]
                or "login" in response["Location"]
            ), response["Location"]
        assert world.lots["sole_owner"].street_address not in response.content.decode()
    assert effects.nothing_changed(), effects.changes()
