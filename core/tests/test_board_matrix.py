"""Board permissions (D170, owner 2026-12-02): the board narrows its own
actions to certain offices; the fallback (vacant, recused, waited) keeps
nothing stranded; at least two people on save; a second board member agrees
to every change (fresh checks); append-only history; the page is the
board's alone. Plus the confirm-window rule (EXP-001, D168 addendum)."""

from __future__ import annotations

import datetime
import time
from types import SimpleNamespace

import pytest
from django.core import mail
from django.db import DatabaseError, connection, transaction
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Office, OfficeHolding, Role
from community.tests.factories import LotFactory, days_ago, make_member
from core import board_matrix, delayed, fresh_mfa, policy, role_map
from core.append_only import AppendOnlyError
from core.models import BoardPermissionMatrix
from core.scoping import system_access

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _rules_before_0870(monkeypatch):
    """These tests walk the two-person path (the rows pinned below); the
    owner's starting values (D181 addendum) are tested in
    core/tests/test_approval_rules_start.py."""
    from core.tests.approval_before import before_0870

    before_0870(monkeypatch, "security.window_longer", "security.lower")


ACTION = "violation.decide"


def fresh(user, age=0):
    return SimpleNamespace(
        user=user,
        session={
            fresh_mfa.SESSION_KEY: [
                {"method": "mfa", "type": "totp", "at": time.time() - age, "reauthenticated": True}
            ]
        },
        META={},
        path="/",
    )


def stale(user):
    return SimpleNamespace(user=user, session={}, META={}, path="/")


def officer(office, **kwargs):
    user = make_member(board=True, **kwargs)
    with system_access("test: an office"):
        OfficeHolding.objects.create(person=user.person, office=office, start_date=days_ago(30))
    policy.invalidate_roles()
    return user


@pytest.fixture
def board():
    """A treasurer, a president and two directors."""
    return SimpleNamespace(
        treasurer=officer(Office.TREASURER),
        president=officer(Office.PRESIDENT),
        d1=make_member(board=True),
        d2=make_member(board=True),
    )


def narrow(**narrowed):
    """Record a matrix version directly (trusted set-up)."""
    data = {a.replace("__", "."): cols for a, cols in narrowed.items()}
    return BoardPermissionMatrix.objects.create(narrowed=data)


def _violation(lot):
    from compliance import services as compliance

    reporter = make_member(roles=[Role.MANAGER])
    return compliance.report(lot=lot, category="trash", description="Bins left out", actor=reporter)


# --- Default and enforcement ---------------------------------------------------------------


def test_every_box_is_ticked_by_default(board):
    assert board_matrix.current() == {}
    for user in (board.treasurer, board.d1):
        for action in board_matrix.board_actions():
            assert policy.can(user, action) or action in board_matrix.DEFAULTS, action


def test_an_automations_tolerance_starts_with_the_president_and_the_treasurer(board):
    """Owner 2026-12-24: "Don't make it one role, the president as well, and this
    should be in the permissions matrix"; the board gives it to others there."""
    action = "automation.set_tolerances"
    assert policy.can(board.treasurer, action) and policy.can(board.president, action)
    assert not policy.can(board.d1, action)
    narrow(automation__set_tolerances=["president", "treasurer", "director"])
    policy.invalidate_roles()
    assert policy.can(board.d1, action)
    # Every box ticked is a change here too, and is kept.
    everyone = list(board_matrix.COLUMN_KEYS)
    assert board_matrix.clean({action: everyone}) == {action: frozenset(everyone)}
    assert board_matrix.clean({action: ["treasurer", "president"]}) == {}
    row = board_matrix.changes({}, {action: frozenset(everyone)})[0]
    assert row["before"] == "President, Treasurer" and row["after"] == "Every board member"


def test_any_board_member_sets_a_tolerance_while_both_offices_are_vacant():
    director = make_member(board=True)
    assert policy.can(director, "automation.set_tolerances")
    assert not policy.can(make_member(roles=[Role.MANAGER]), "automation.set_tolerances")


def test_the_matrix_lists_the_board_actions_only():
    actions = board_matrix.board_actions()
    assert actions and all(policy.PERMISSIONS[a] == {policy.BOARD} for a in actions)
    assert "invoice.enter" not in actions  # the manager's too: never on the matrix
    assert "arc.decide" not in actions  # ARC reviewers'
    assert not board_matrix.narrowable() & set(board_matrix.LOCKED)
    # The board can never narrow its own matrix or a second approval away.
    assert board_matrix.clean({"board_permissions.change": ["president"]}) == {}
    assert board_matrix.clean({"mfa_reset.approve": ["president"]}) == {}
    # An action shared with another role is never touched.
    assert board_matrix.clean({"announcement.publish": ["president"]}) == {}


def test_a_narrowed_action_is_refused_to_an_unticked_office_and_allowed_to_a_ticked_one(board):
    narrow(violation__decide=["treasurer", "president"])
    assert policy.can(board.treasurer, ACTION)
    assert policy.can(board.president, ACTION)
    assert not policy.can(board.d1, ACTION)
    with pytest.raises(board_matrix.NarrowedError) as exc:
        policy.require(board.d1, ACTION)
    assert "Treasurer" in str(exc.value) and "President" in str(exc.value)
    event = AuditEvent.objects.get(action="board.permission_narrowed_refused")
    assert event.metadata["action"] == ACTION
    # Other actions stay every board member's.
    assert policy.can(board.d1, "invoice.approve")


def test_a_director_column_means_members_without_an_office(board):
    narrow(violation__decide=["director"])
    assert policy.can(board.d1, ACTION) and policy.can(board.d2, ACTION)
    assert not policy.can(board.treasurer, ACTION)


def test_holding_it_through_another_role_is_untouched(board):
    narrow(request__manage=["treasurer", "president"])  # not narrowable: manager's too
    manager = make_member(roles=[Role.MANAGER])
    assert policy.can(manager, "request.manage")
    assert policy.can(board.d1, "request.manage")


def test_a_second_approval_may_come_from_any_board_member(board):
    narrow(invoice__approve=["treasurer", "president"])
    assert not policy.can(board.d1, "invoice.approve", second=False)  # the first approval
    assert policy.can(board.d1, "invoice.approve", second=True)  # the second
    assert policy.can(board.d1, "invoice.approve")  # a page with no context: the service decides
    assert policy.can(board.treasurer, "invoice.approve", second=False)


def test_people_able_to_follows_the_matrix(board):
    everyone = policy.people_able_to(ACTION)
    narrow(violation__decide=["treasurer", "president"])
    assert policy.people_able_to(ACTION) == {
        board.treasurer.person.pk,
        board.president.person.pk,
    }
    assert everyone > policy.people_able_to(ACTION)


# --- The fallback --------------------------------------------------------------------------


def test_fallback_when_every_ticked_office_is_vacant(board):
    narrow(violation__decide=["secretary"])  # nobody is secretary
    assert policy.can(board.d1, ACTION)
    policy.require(board.d1, ACTION)
    event = AuditEvent.objects.get(action="board.permission_fallback")
    assert event.metadata["action"] == ACTION and event.metadata["reason"] == "vacant"
    assert event.actor_id == board.d1.pk


def test_fallback_when_every_holder_is_recused_on_the_matter(board):
    from compliance.services import VIOLATION

    lot = LotFactory()
    from community import services as community

    community.record_ownership(
        person=board.treasurer.person, lot=lot, start_date=days_ago(100), actor=policy.SYSTEM
    )
    narrow(violation__decide=["treasurer"])  # vacant-safe: set directly for the test
    v = _violation(lot)
    other = _violation(LotFactory())
    # The treasurer's own home: any board member may decide it, recorded.
    VIOLATION.apply(v, "dismiss", actor=board.d1, note="Resolved")
    event = AuditEvent.objects.get(action="board.permission_fallback")
    assert event.metadata["reason"] == "recused"
    assert event.metadata["object_id"] == str(v.pk)
    # Someone else's home: still the treasurer's.
    with pytest.raises(board_matrix.NarrowedError):
        VIOLATION.apply(other, "dismiss", actor=board.d1, note="No")
    VIOLATION.apply(other, "dismiss", actor=board.treasurer, note="Resolved")


def test_fallback_after_the_wait(board):
    from compliance.models import Violation
    from compliance.services import VIOLATION

    narrow(violation__decide=["treasurer", "president"])
    v = _violation(LotFactory())
    assert not VIOLATION.available(v, board.d1) or all(
        t.permission != ACTION for t in VIOLATION.available(v, board.d1)
    )
    with pytest.raises(board_matrix.NarrowedError):
        VIOLATION.apply(v, "dismiss", actor=board.d1, note="x")
    with system_access("test: age the item"):
        Violation.objects.filter(pk=v.pk).update(
            state_changed_at=timezone.now() - datetime.timedelta(days=4)
        )
    v.refresh_from_db()
    VIOLATION.apply(v, "dismiss", actor=board.d1, note="Waited")
    event = AuditEvent.objects.filter(action="board.permission_fallback").latest("id")
    assert event.metadata["reason"] == "waited"


def test_the_fallback_wait_is_a_governing_rule(board):
    from community import services as community

    assert board_matrix.fallback_days() == 3
    community.set_rule(key="board.permission_fallback_days", value="10", actor=board.d1)
    assert board_matrix.fallback_days() == 10
    for bad in ("0", "15"):
        with pytest.raises(community.CommunityError):
            community.set_rule(key="board.permission_fallback_days", value=bad, actor=board.d1)
    since = timezone.now() - datetime.timedelta(days=4)
    narrow(violation__decide=["treasurer", "president"])
    assert not policy.can(board.d1, ACTION, since=since)
    assert policy.can(board.d1, ACTION, since=since - datetime.timedelta(days=7))


# --- Saving: two people, a second board member, fresh checks --------------------------------


def test_save_refuses_a_matrix_leaving_an_action_to_fewer_than_two(board):
    with pytest.raises(board_matrix.MatrixError) as exc:
        board_matrix.propose({ACTION: ["treasurer"]}, actor=board.d1, request=fresh(board.d1))
    assert "fewer than two" in str(exc.value)
    with pytest.raises(board_matrix.MatrixError):
        board_matrix.propose({ACTION: []}, actor=board.d1, request=fresh(board.d1))
    assert not BoardPermissionMatrix.objects.exists()
    # Two holders, or a vacant office (the fallback gives it to the whole board).
    board_matrix.propose(
        {ACTION: ["treasurer", "president"], "letter.sign": ["secretary"]},
        actor=board.d1,
        request=fresh(board.d1),
    )


def test_holders_without_two_step_sign_in_do_not_count():
    treasurer = officer(Office.TREASURER)
    president = officer(Office.PRESIDENT, mfa=False)
    make_member(board=True)
    assert president
    with pytest.raises(board_matrix.MatrixError):
        board_matrix.propose(
            {ACTION: ["treasurer", "president"]}, actor=treasurer, request=fresh(treasurer)
        )


def test_a_change_needs_a_second_board_member_and_never_the_proposer(
    board, django_capture_on_commit_callbacks
):
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        action = board_matrix.propose(
            {ACTION: ["treasurer", "president"]}, actor=board.d1, request=fresh(board.d1)
        )
    assert board_matrix.current() == {}
    assert mail.outbox, "the board is told"
    with pytest.raises(board_matrix.MatrixError):
        board_matrix.agree(action, actor=board.d1, request=fresh(board.d1))
    # Only one waiting change at a time.
    with pytest.raises(board_matrix.MatrixError):
        board_matrix.propose(
            {"letter.sign": ["secretary"]}, actor=board.d2, request=fresh(board.d2)
        )
    board_matrix.agree(action, actor=board.d2, request=fresh(board.d2))
    row = BoardPermissionMatrix.objects.get()
    assert (row.proposed_by_id, row.agreed_by_id, row.delayed_id) == (
        board.d1.pk,
        board.d2.pk,
        action.pk,
    )
    policy.invalidate_roles()
    assert not policy.can(board.d1, ACTION)
    assert delayed.state(action).state == delayed.APPLIED
    names = set(AuditEvent.objects.values_list("action", flat=True))
    assert {"board.permissions_proposed", "delayed.agreed", "board.permissions_changed"} <= names
    changed = AuditEvent.objects.get(action="board.permissions_changed")
    assert set(changed.metadata) <= {"version_id", "previous_id", "narrowed", "delayed_id"}


def test_proposing_and_agreeing_need_a_fresh_check(board):
    with pytest.raises(board_matrix.MatrixError) as exc:
        board_matrix.propose(
            {ACTION: ["treasurer", "president"]}, actor=board.d1, request=stale(board.d1)
        )
    assert "fresh check" in str(exc.value)
    action = board_matrix.propose(
        {ACTION: ["treasurer", "president"]}, actor=board.d1, request=fresh(board.d1)
    )
    with pytest.raises(board_matrix.MatrixError):
        board_matrix.agree(action, actor=board.d2, request=stale(board.d2))
    assert not BoardPermissionMatrix.objects.exists()


def test_owners_and_staff_cannot_propose(board):
    owner = make_member(lots=[LotFactory()])
    manager = make_member(roles=[Role.MANAGER])
    for who in (owner, manager):
        with pytest.raises(policy.PermissionDenied):
            board_matrix.propose(
                {ACTION: ["treasurer", "president"]}, actor=who, request=fresh(who)
            )


def test_a_cancelled_proposal_changes_nothing(board):
    action = board_matrix.propose(
        {ACTION: ["treasurer", "president"]}, actor=board.d1, request=fresh(board.d1)
    )
    delayed.cancel(action, actor=board.president)
    assert not BoardPermissionMatrix.objects.exists()
    assert board_matrix.pending() is None


def test_apply_refuses_when_the_board_changed_since(board):
    action = board_matrix.propose(
        {ACTION: ["treasurer", "president"]}, actor=board.d1, request=fresh(board.d1)
    )
    with system_access("test"):
        OfficeHolding.objects.filter(person=board.president.person).update(
            end_date=timezone.localdate()
        )
    policy.invalidate_roles()
    board_matrix.agree(action, actor=board.d2, request=fresh(board.d2))
    assert delayed.state(action).state == delayed.FAILED
    assert not BoardPermissionMatrix.objects.exists()


def test_setup_mode_lets_one_board_member_complete_it(board):
    from core import setup_mode

    setup_mode.start()
    board_matrix.propose(
        {ACTION: ["treasurer", "president"]}, actor=board.d1, request=fresh(board.d1)
    )
    row = BoardPermissionMatrix.objects.get()
    assert row.agreed_by_id == board.d1.pk
    assert AuditEvent.objects.filter(action="setup_mode.approved_alone").exists()


# --- History: append-only, reversible ------------------------------------------------------


def test_history_is_append_only_and_going_back_is_a_new_change(board):
    first = narrow(violation__decide=["treasurer", "president"])
    with pytest.raises(AppendOnlyError):
        first.narrowed = {}
        first.save()
    with pytest.raises(AppendOnlyError):
        BoardPermissionMatrix.objects.filter(pk=first.pk).delete()
    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cur:
        cur.execute("UPDATE core_boardpermissionmatrix SET narrowed = '{}'::jsonb")
    action = board_matrix.propose({}, actor=board.d1, request=fresh(board.d1))
    board_matrix.agree(action, actor=board.d2, request=fresh(board.d2))
    assert BoardPermissionMatrix.objects.count() == 2
    newest = board_matrix.current_version()
    assert newest.previous_id == first.pk and newest.narrowed == {}
    policy.invalidate_roles()
    assert policy.can(board.d1, ACTION)


# --- The page ------------------------------------------------------------------------------


def test_the_page_is_the_boards_alone(client, board):
    url = reverse("board_permissions")
    for who in (
        make_member(lots=[LotFactory()]),
        make_member(roles=[Role.MANAGER]),
        make_member(roles=[Role.SYSADMIN]),
        make_member(roles=[Role.AUDITOR]),
        make_member(roles=[Role.ARC_REVIEWER]),
    ):
        client.force_login(who)
        assert client.get(url).status_code == 403
        assert client.post(url, {"all": "1"}).status_code == 403
    assert not BoardPermissionMatrix.objects.exists()
    client.logout()
    assert client.get(url).status_code == 302  # sign in first


def test_the_board_sees_and_proposes_from_the_page(client, board):
    narrow(violation__decide=["treasurer", "president"])
    client.force_login(board.d1)
    page = client.get(reverse("board_permissions")).content.decode()
    assert "Board permissions" in page and "Vice President" in page
    assert 'name="a__violation.decide"' in page
    assert "1 action narrowed" in page
    # Proposing needs the fresh check first; nothing is recorded without it.
    client.post(reverse("board_permissions"), {"all": "1"})
    assert board_matrix.pending() is None
    session = client.session
    session[fresh_mfa.SESSION_KEY] = [
        {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
    ]
    session.save()
    client.post(reverse("board_permissions"), {"all": "1"})
    assert board_matrix.pending() is not None
    page = client.get(reverse("board_permissions")).content.decode()
    assert 'data-testid="matrix-waiting"' in page


def test_who_can_do_what_names_the_offices(client, board):
    narrow(violation__decide=["treasurer", "president"])
    notes = role_map.notes_for(ACTION, policy.BOARD, {})
    assert any(n.kind == "office" and "Treasurer" in n.short for n in notes)
    assert not [
        n for n in role_map.notes_for("invoice.approve", policy.BOARD, {}) if n.kind == "office"
    ]
    client.force_login(board.d1)
    page = client.get(reverse("who_can_do_what")).content.decode()
    assert reverse("board_permissions") in page


def test_the_page_is_a_settings_tile(client, board):
    client.force_login(board.d1)
    assert reverse("board_permissions") in client.get(reverse("settings_hub")).content.decode()


# --- The confirm window (EXP-001, D168 addendum) --------------------------------------------

WINDOW = "security.confirm_window_minutes"


def test_shortening_the_window_is_one_board_member_at_once(board):
    from community import services as community
    from community.rules import rule

    community.set_rule(key=WINDOW, value="5", citation="R", actor=board.d1)
    assert rule(WINDOW) == 5
    community.set_rule(key=WINDOW, value="15", citation="R", actor=board.d1)  # = the preset
    assert rule(WINDOW) == 15


@pytest.fixture
def preset_15(monkeypatch):
    """A preset below the setting's ceiling (30 minutes, which Medium starts at)."""
    from core import security_level

    monkeypatch.setitem(
        security_level.RULE_PRESETS,
        WINDOW,
        {**security_level.RULE_PRESETS[WINDOW], security_level.MEDIUM: 15},
    )


def test_a_window_above_the_preset_takes_the_lowering_path(board, preset_15):
    from community import services as community
    from community.rules import rule
    from core import security_level

    with pytest.raises(community.CommunityError):
        community.set_rule(
            key=WINDOW, value="25", citation="R", actor=board.d1, request=stale(board.d1)
        )
    action = community.set_rule(
        key=WINDOW, value="25", citation="R", actor=board.d1, request=fresh(board.d1)
    )
    assert action.kind == security_level.WINDOW_KIND and action.delay_hours == 7 * 24
    assert rule(WINDOW) == 15
    with pytest.raises(delayed.DelayedError):
        delayed.agree(action, actor=board.d1, request=fresh(board.d1))
    with pytest.raises(delayed.DelayedError):
        delayed.agree(action, actor=board.d2, request=stale(board.d2))
    delayed.agree(action, actor=board.d2, request=fresh(board.d2))
    assert rule(WINDOW) == 15  # the 7-day notice runs
    delayed.apply_due(timezone.now() + datetime.timedelta(days=7, minutes=1))
    assert rule(WINDOW) == 25
    assert AuditEvent.objects.filter(action="security.window_lengthening_proposed").exists()


def test_a_direct_shortening_cancels_a_waiting_lengthening(board, preset_15):
    from community import services as community

    action = community.set_rule(
        key=WINDOW, value="25", citation="R", actor=board.d1, request=fresh(board.d1)
    )
    community.set_rule(key=WINDOW, value="10", citation="R", actor=board.d2)
    assert delayed.state(action).state == delayed.CANCELLED


def test_a_charge_reversal_waiting_past_the_fallback_is_not_stranded(board):
    """Aikido #61: the reversal's approval passes its matter and waiting time
    to the board permissions, so a narrowed, idle office falls back after
    ``board.permission_fallback_days`` like every other board action."""
    import time_machine

    from core.policy import SYSTEM
    from ledger import charge_reversals
    from ledger import services as ledger

    lot = LotFactory()
    make_member(lots=[lot])
    manager = make_member(roles=[Role.MANAGER])
    entry = ledger.post_charge(
        lot=lot, kind="other_charge", amount_cents=2500, description="Gate fob", actor=SYSTEM
    )
    with time_machine.travel(timezone.now() - datetime.timedelta(days=5)):
        req = charge_reversals.propose(entry, reason="Charged twice", actor=manager)
    narrow(ledger__reverse_charge=["treasurer"])
    assert charge_reversals.may_approve(board.d1, req)
    charge_reversals.approve(req, actor=board.d1)
    event = AuditEvent.objects.filter(action="board.permission_fallback").latest("id")
    assert event.metadata["reason"] == "waited"
