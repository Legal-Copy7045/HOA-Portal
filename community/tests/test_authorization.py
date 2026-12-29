"""Who sees and does what (CLAUDE.md "Authorization (critical)").

Cross-owner isolation, immediate revocation on ownership end, role scopes,
and the permission check on every community service.
"""

import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied

from community import services
from community.models import (
    AppointedBy,
    BoardSeat,
    Lot,
    Office,
    OfficeHolding,
    Ownership,
    Person,
    Role,
    RoleAssignment,
    SeatEndReason,
    SeatType,
)
from community.services import CommunityError
from community.tests.factories import LotFactory, PersonFactory, days_ago, make_member
from core import policy
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db

SCOPED_MODELS = [Lot, Person, Ownership, BoardSeat, OfficeHolding, RoleAssignment]


@pytest.fixture
def world():
    """Two owners on two lots, a co-owner, a former owner, and role holders."""
    lot_a, lot_b, lot_c = LotFactory(), LotFactory(), LotFactory()
    owner_a = make_member(lots=[lot_a])
    co_owner_a = make_member(lots=[lot_a])
    owner_b = make_member(lots=[lot_b])
    former = make_member(lots=[lot_a])
    with system_access("test setup"):
        services.end_ownership(
            Ownership.objects.get(person__user=former), end_date=days_ago(1), actor=SYSTEM
        )
    return {
        "lot_a": lot_a,
        "lot_b": lot_b,
        "lot_c": lot_c,
        "owner_a": owner_a,
        "co_owner_a": co_owner_a,
        "owner_b": owner_b,
        "former": former,
        "board": make_member(board=True),
        "auditor": make_member(roles=[Role.AUDITOR]),
        "arc": make_member(roles=[Role.ARC_REVIEWER]),
        "sysadmin": make_member(roles=[Role.SYSADMIN]),
    }


def visible(model, user):
    return set(model.objects.for_user(user).values_list("pk", flat=True))


# --- Cross-owner isolation ----------------------------------------------------


def test_owner_sees_only_their_own_lot(world):
    assert visible(Lot, world["owner_a"]) == {world["lot_a"].pk}
    assert visible(Lot, world["owner_b"]) == {world["lot_b"].pk}


def test_owner_a_cannot_reach_owner_b_records_by_primary_key(world):
    owner_a = world["owner_a"]
    b_person = Person.objects.unscoped("test").get(user=world["owner_b"])
    b_ownership = Ownership.objects.unscoped("test").get(person=b_person)
    for model, pk in [(Lot, world["lot_b"].pk), (Person, b_person.pk), (Ownership, b_ownership.pk)]:
        with pytest.raises(model.DoesNotExist):
            model.objects.for_user(owner_a).get(pk=pk)


def test_owner_sees_current_co_owners_but_not_past_owners(world):
    people = Person.objects.for_user(world["owner_a"])
    users = set(people.values_list("user", flat=True))
    assert users == {world["owner_a"].pk, world["co_owner_a"].pk}
    ownerships = Ownership.objects.for_user(world["owner_a"])
    assert all(o.end_date is None for o in ownerships)
    assert ownerships.count() == 2


def test_owner_sees_no_board_or_role_records_of_others(world):
    for model in (BoardSeat, OfficeHolding, RoleAssignment):
        assert visible(model, world["owner_a"]) == set()


# --- Revocation ----------------------------------------------------------------


def test_ending_ownership_removes_access_on_the_next_query(world):
    owner_a = world["owner_a"]
    assert visible(Lot, owner_a) == {world["lot_a"].pk}
    ownership = Ownership.objects.unscoped("test").get(person__user=owner_a)
    services.end_ownership(ownership, actor=world["board"])
    own_person = {ownership.person_id}
    for model in SCOPED_MODELS:
        # A former owner keeps read-only sight of their own person record
        # (Milestone 3) and nothing about the lot.
        expected = own_person if model is Person else set()
        assert visible(model, owner_a) == expected, model.__name__
    assert not policy.can(owner_a, "lot.view_own")
    assert policy.can(owner_a, "history.view_own")


def test_former_owner_sees_nothing_of_the_lot(world):
    former = Person.objects.unscoped("test").get(user=world["former"])
    for model in SCOPED_MODELS:
        expected = {former.pk} if model is Person else set()
        assert visible(model, world["former"]) == expected, model.__name__


def test_transfer_moves_access_to_buyer_immediately(world):
    buyer = make_member()
    buyer_person = Person.objects.unscoped("test").get(user=buyer)
    services.transfer_lot(world["lot_b"], new_owners=[buyer_person], actor=world["board"])
    assert visible(Lot, buyer) == {world["lot_b"].pk}
    assert visible(Lot, world["owner_b"]) == set()


# --- Role scopes ---------------------------------------------------------------


@pytest.mark.parametrize("who", ["board", "auditor"])
def test_board_and_auditor_see_every_lot(world, who):
    assert visible(Lot, world[who]) == set(
        Lot.objects.unscoped("test").values_list("pk", flat=True)
    )


@pytest.mark.parametrize("who", ["arc", "sysadmin"])
def test_arc_and_sysadmin_get_no_owner_data_from_their_role(world, who):
    assert visible(Lot, world[who]) == set()
    assert visible(Ownership, world[who]) == set()
    me = Person.objects.unscoped("test").get(user=world[who])
    assert visible(Person, world[who]) == {me.pk}  # only themselves


@pytest.mark.parametrize("user", [None, AnonymousUser()])
def test_anonymous_sees_nothing(user):
    LotFactory()
    assert visible(Lot, user) == set()


def test_deactivated_login_sees_nothing(world):
    owner_a = world["owner_a"]
    owner_a.is_active = False
    owner_a.save()
    assert visible(Lot, owner_a) == set()


def test_user_without_person_sees_nothing():
    from community.tests.factories import UserFactory

    LotFactory()
    assert visible(Lot, UserFactory()) == set()


# --- Permission checks in the services -----------------------------------------


def _attempts(world):
    target = PersonFactory()
    lot = world["lot_c"]
    with system_access("test setup"):
        own_b = Ownership.objects.get(person__user=world["owner_b"])
    seat = services.record_board_seat(
        person=PersonFactory(),
        seat_type=SeatType.OWNER_ELECTED,
        term_start=days_ago(5),
        actor=SYSTEM,
    )
    return {
        "record_person": lambda a: services.record_person(display_name="X", actor=a),
        "record_ownership": lambda a: services.record_ownership(
            person=target, lot=lot, start_date=days_ago(1), actor=a
        ),
        "end_ownership": lambda a: services.end_ownership(own_b, actor=a),
        "transfer_lot": lambda a: services.transfer_lot(lot, new_owners=[target], actor=a),
        "record_board_seat": lambda a: services.propose_board_seat(
            person=target, seat_type=SeatType.OWNER_ELECTED, term_start=days_ago(1), actor=a
        ),
        "end_board_seat": lambda a: services.end_board_seat(
            seat, reason=SeatEndReason.REMOVED, actor=a
        ),
        "record_office": lambda a: services.record_office(
            person=seat.person, office=Office.TREASURER, start_date=days_ago(1), actor=a
        ),
        "grant_arc": lambda a: services.grant_role(
            person=target, role=Role.ARC_REVIEWER, appointed_by=AppointedBy.BOARD, actor=a
        ),
        "grant_auditor": lambda a: services.grant_role(person=target, role=Role.AUDITOR, actor=a),
    }


SERVICE_NAMES = [
    "record_person",
    "record_ownership",
    "end_ownership",
    "transfer_lot",
    "record_board_seat",
    "end_board_seat",
    "record_office",
    "grant_arc",
    "grant_auditor",
]


@pytest.mark.parametrize("who", ["owner_a", "auditor", "arc", "sysadmin", "former"])
@pytest.mark.parametrize("service", SERVICE_NAMES)
def test_non_board_members_cannot_change_the_register(world, who, service):
    with pytest.raises(PermissionDenied):
        _attempts(world)[service](world[who])


@pytest.mark.parametrize("service", SERVICE_NAMES)
def test_board_member_can_change_the_register(world, service):
    _attempts(world)[service](world["board"])


def test_services_refuse_a_missing_actor(world):
    with pytest.raises(CommunityError):
        services.record_person(display_name="X", actor=None)


def test_sysadmin_cannot_be_granted_directly(world):
    with pytest.raises(CommunityError, match="second board member"):
        services.grant_role(person=PersonFactory(), role=Role.SYSADMIN, actor=world["board"])


def test_one_board_member_can_revoke_sysadmin(world):
    with system_access("test"):
        assignment = RoleAssignment.objects.get(person__user=world["sysadmin"])
    services.end_role(assignment, actor=world["board"])
    assert not policy.is_sysadmin(world["sysadmin"])
    assert not policy.can(world["sysadmin"], "system.view_status")


def test_an_arc_appointment_is_recorded_as_the_boards_without_asking(world):
    # 0.88.0 (owner 2026-12-08): "the declarant isn't a factor anymore".
    from community.models import AppointedBy

    row = services.grant_role(person=PersonFactory(), role=Role.ARC_REVIEWER, actor=world["board"])
    assert row.appointed_by == AppointedBy.BOARD
    with pytest.raises(CommunityError, match="appointing"):
        services.grant_role(
            person=PersonFactory(), role=Role.ARC_REVIEWER, appointed_by="x", actor=world["board"]
        )


def test_no_self_granted_roles(world):
    me = Person.objects.unscoped("test").get(user=world["board"])
    with pytest.raises(CommunityError):
        services.grant_role(person=me, role=Role.AUDITOR, actor=world["board"])


# --- Policy table and coverage ---------------------------------------------------


MEMBER_READS = {
    "announcement.view",
    "calendar.view",
    "document.view_owner",
    # Verify a signed document (D121): any signed-in role.
    "esign.verify",
    "meeting.view",
    "resolution.view",
    "vote.view",
    "reservation.view",
    "survey.view",  # Surveys (M5); each survey's audience narrows it further
    "board_committees.view",  # Board and committees: names and offices only
    "community.overview",  # Our community (0.81.0): each card checks its own page
    "inspection.status",  # D-INSPECT: the common areas' short upkeep status there
    "help.view",  # Owner help pages (D73)
    "rolemap.view_simple",  # Who can do what, simplified (D113)
    "meetings.archive",  # Published agendas and minutes (D124)
    "meeting.arrive",  # QR check-in at a meeting (0.90.0, D196)
    "vendor_review.view",  # Community vendor reviews (D140): read and report
    "vendor_review.report",
    "community_guide.view",  # D-COMMUNITY-GUIDE: Help, Community guide (everyday facts)
    "volunteer.view",  # D-VOLUNTEER: the activities (optional feature)
}


@pytest.mark.parametrize(
    ("who", "allowed"),
    [
        (
            "owner_a",
            MEMBER_READS
            | {
                "agenda.request_topic",  # D124: ask for a board meeting topic
                "vendor_review.write",  # D140
                "assistant.ask",  # D-ASSISTANT: Ask Acorn
                "guide.owners",  # D-GUIDES: the owners' illustrated guide
                "lot.view_own",
                "directory.view",
                "records_request.submit",
                "vote.cast",
                "arc.submit",
                "ledger.view_own",
                "resale.request",
                "request.submit",
                "request.view_own",
                "account.request_change",
                "coowner.invite",  # D-OWNER-SETUP: invite the other owner of their home
                "owner_setup.use",  # D-OWNER-SETUP: the setup steps after sign-up
                "volunteer.take_part",  # D-VOLUNTEER: take a turn, swap, sign the terms
                "budget.view_owner",
                "sms.opt_in",
                "sms.payment_texts",
                "reservation.request",
                "survey.respond",
                "event.rsvp",
                "event.bring",
                "reserves.view_summary",
                "payments.pay",
                "help.checklist",  # Getting started (D73): residents
                # Capital projects the board shares with owners (D83).
                "capital_project.view_summary",
                # D76: agree to one's payment plan. Claiming an expense back is
                # board and committee work, not an owner's (0.44.0, D95).
                "payment_plan.acknowledge",
                # Where our money stands (D130): association totals for
                # owners and account contacts.
                "insights.view_owner",
            },
        ),
        (
            "auditor",
            MEMBER_READS
            | {
                # 0.55.0 read-only finance views: investments, capital
                # contributions, bank signers, duties and controls.
                "investments.view",
                "guide.auditor",  # D-GUIDES: the auditor's guide
                # D-INSPECT: inspections and upkeep, read only.
                "inspection.menu",
                "inspection.view",
                "capital_contribution.view",
                "signers.view",
                "controls.view",
                "lot.view_all",
                "audit.view_sysadmin_activity",
                "document.view_board",
                "arc.view_all",
                "violation.view_all",
                "finance.view",
                "reports.view",
                "committee.view",
                "committee.view_all",
                "committee.spending_view",
                "roster.view",
                "budget.view_owner",
                "reserves.view",
                "reserves.view_summary",
                "bank_feed.view",
                "disbursement.view",
                # 0.49.0: the audit export (D105) and the anomaly findings (D106).
                "books.audit_export",
                "anomaly.view",
                # D72: Renewals (read only) and document access history.
                "rolemap.view",  # the role map (D113)
                "renewals.view",
                "document.access_history",
                # Books and close (D69-D71): read only, plus the package and tax.
                "books.view",
                "statements.view",
                "books.package",
                "tax.view",
                # Finance options (D83, D85): read-only.
                "capital_project.view",
                "capital_project.view_summary",
                "insurance.view",
                # D75, D77: finance readers.
                "special_assessment.view",
                "reimbursement.view_all",
                "vendor_check.view",
                # D111/D112: the security level and setup mode (read only).
                "security.view",
                # D108, D110: incident records and an election's history (read only).
                "incident.view",
                "election.history",
                # D129, D130: finance readers see historic data and both
                # insights pages; never upload, map, import, decide or note.
                "historic.view",
                "insights.view",
                "insights.view_owner",
                # 0.55: loans between funds and petty cash, read only.
                "interfund.view",
                "petty_cash.view",
                # 0.70.0: the association inbox, read only.
                "inbox.view",
                # D173: the pre-launch message hold's page (read only).
                "mail_hold.view",
                # 0.109.0: the Activity log and Sends and deliveries (read only).
                "audit.view_activity",
                "comms.view_deliveries",
                # D-VOLUNTEER: the board side of volunteering (read only).
                "volunteer.view_all",
            },
        ),
        (
            "arc",
            MEMBER_READS
            | {"arc.view_all", "arc.intake", "arc.decide"}
            # 0.70.0: the ARC topic's tab of the Inbox only (scoped querysets).
            | {"inbox.view", "inbox.act", "inbox.follow_up", "inbox.saved_reply_use"}
            # 0.71.0: confirming what an emailed paper form shows.
            | {"arc.paper_confirm"}
            # Owner 2026-12-12: mailing ARC decision letters (through the service).
            | {"arc.letter_mail"}
            # D173: the pre-launch message hold's page (read only).
            | {"mail_hold.view"}
            # D-GUIDES: the ARC reviewers' guide.
            | {"guide.arc"}
            # The reviewer's first-month list on Getting started (issue 697).
            | {"help.checklist"},
        ),
        (
            "sysadmin",
            {
                "system.view_status",
                # D-COMMUNITY-GUIDE: the guide's everyday facts (read only, no owner data).
                "community_guide.view",
                # Helper insights (D-HELPER-INSIGHTS): counts only, sysadmins only.
                "system.helper_insights",
                # D-SERVICE-COSTS: what the outside services cost (amounts only).
                "system.service_costs",
                # D-SIGNIN-EASY: failed sign-in counts, and removing passwords.
                "system.signin_insights",
                "system.password_purge",
                # Claude connections (D-CONNECTOR): who is connected, ending one.
                "system.connector_review",
                # Bank connections and their keys (D148), on Keys and connections.
                "bank_feed.manage_connections",
                "invite.resend",
                "invite.revoke",
                "branding.manage",
                # Microsoft Clarity (owner 2026-12-05)
                "clarity.manage",
                # D182: this site's default color scheme (a sysadmin of that site).
                "site_scheme.manage",
                # The email usage counter's limits (0.87.0), with the board.
                "email.usage_limits",
                # Server tasks (D35)
                "system.run_task",
                "system.view_tasks",
                # The emergency sheet is in its envelope (D-EMERGENCY-SHEET), with the board
                "system.confirm_emergency_sheet",
                # Failed work, with the board (D-FAILED-WORK)
                "failed_work.handle",
                # Keys and connections (D93)
                "system.manage_keys",
                # Configuration export, with service keys only for the sysadmin (D-CONFIG)
                "config.export",
                # Demo mode (D97, POC only)
                "demo.switch",
                # D111/D112: see the level; re-enter setup mode on the POC.
                "security.view",
                "setup_mode.reenter",
                # D181: see the approval rules, tighten them or propose a
                # looser one (a board member must agree).
                "approval_rules.view",
                "approval_rules.change",
                # Testers (D163): the test-system Testers list.
                "testers.manage",
                # D173: see the pre-launch message hold and switch it back on
                # (never open mail: board only).
                "mail_hold.view",
                "mail_hold.close",
                # Who can do what (D113)
                "rolemap.view",
                "rolemap.view_simple",
                # Verify a signed document (D121)
                "esign.verify",
                # Incident response (D108)
                "incident.view",
                "incident.manage",
                # Help (WD-010): the help pages, like every other signed-in role.
                "help.view",
                # Getting started: the sysadmin setup checklist (2026-11-30).
                "help.checklist",
                # D-GUIDES: the sysadmin's illustrated guide.
                "guide.sysadmin",
                # D-SUSPEND: an emergency suspension of a board or staff login.
                "login.suspend",
                "login.suspensions_view",
            },
        ),
        # Former owners read their old requests inside My history.
        ("former", {"history.view_own", "rolemap.view_simple", "esign.verify"}),
    ],
)
def test_permission_matrix(world, who, allowed):
    granted = {action for action in policy.PERMISSIONS if policy.can(world[who], action)}
    assert granted == allowed


def test_manager_does_data_entry_but_never_approves_or_votes():
    manager = make_member(roles=[Role.MANAGER])
    for action in (
        "invoice.enter",
        "workorder.manage",
        "violation.manage",
        "arc.intake",
        "document.manage",
        "lot.view_all",
        "ledger.manage",
    ):
        assert policy.can(manager, action), action
    for action in (
        "invoice.approve",
        "vote.cast",
        "arc.decide",
        "violation.decide",
        "budget.manage",
        "person.manage",
        "role.sysadmin.approve",
        "reserves.manage",
    ):
        assert not policy.can(manager, action), action


def test_board_member_can_do_every_board_action(world):
    board_actions = {a for a, groups in policy.PERMISSIONS.items() if policy.BOARD in groups}
    assert all(policy.can(world["board"], a) for a in board_actions)


def test_unknown_action_is_an_error(world):
    with pytest.raises(KeyError):
        policy.can(world["board"], "lot.delete_everything")


def test_coverage_warns_when_fewer_than_two_people_can_act(world):
    thin = policy.thinly_covered_actions()
    # One board member, one auditor, one sysadmin in this world.
    assert thin["ownership.manage"] == 1
    assert thin["system.view_status"] == 1
    assert "lot.view_own" not in thin  # owner-only actions are exempt
    make_member(board=True, mfa=False)  # without MFA they do not count (D4)
    assert policy.thinly_covered_actions()["ownership.manage"] == 1
    make_member(board=True)
    assert "ownership.manage" not in policy.thinly_covered_actions()


def test_whole_board_is_told_when_a_seat_is_recorded(django_capture_on_commit_callbacks):
    """Review A3 mitigation: a single member could otherwise quietly create a
    second board login for themselves."""
    from unittest import mock

    from community.models import SeatType
    from community.tests.factories import PersonFactory, days_ago

    board = make_member(board=True)
    with (
        mock.patch("community.tasks.notify_board.defer") as defer,
        django_capture_on_commit_callbacks(execute=True),
    ):
        services.record_board_seat(
            person=PersonFactory(),
            seat_type=SeatType.OWNER_ELECTED,
            term_start=days_ago(1),
            actor=board,
        )
    defer.assert_called_once_with(kind="board_seat_recorded")
