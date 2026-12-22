"""Reopening initial setup mode by two board members (D-SETUPREOPEN, owner
2026-12-13: "Setup mode reopened by 2 board members (one of which can
request, another approves)"), on any portal, the live one included. One
board member asks with a reason and a fresh check; a DIFFERENT board member
agrees with a fresh check; nobody agrees to their own request, whatever the
fallbacks (setup mode is off; a sole board member; no escalation). Both are
audited by name, the board is emailed, the request lapses after 7 days, a
new Setup guide run starts, and the host agent still refuses a recovery-kit
restore (the record kind is ``reopened``). Fictional data only."""

from __future__ import annotations

import datetime
import time
from types import SimpleNamespace

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import setup
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import approval_rules, delayed, fresh_mfa, setup_mode
from core.models import DelayedAction, SetupModeEvent

pytestmark = pytest.mark.django_db


def fresh(user):
    return SimpleNamespace(
        user=user,
        session={
            fresh_mfa.SESSION_KEY: [
                {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
            ]
        },
        META={},
        path="/",
    )


def stale(user):
    return SimpleNamespace(user=user, session={}, META={}, path="/")


def _mfa(client, user):
    client.force_login(user)
    session = client.session
    session[fresh_mfa.SESSION_KEY] = [
        {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
    ]
    session.save()


@pytest.fixture(autouse=True)
def ended():
    """A portal whose setup is done: setup mode is off for good."""
    setup_mode.mark_complete_for_demo()
    assert not setup_mode.on()


@pytest.fixture
def b1():
    return make_member(board=True)


@pytest.fixture
def b2():
    return make_member(board=True)


def _ask(user, reason="re-checking every setting"):
    return setup_mode.request_reopen(actor=user, request=fresh(user), reason=reason)


def test_one_board_member_asks_and_nothing_changes_yet(b1, b2, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        action = _ask(b1)
    assert not setup_mode.on()
    assert delayed.state(action).state == delayed.WAITING_AGREEMENT
    assert setup_mode.pending_reopen() == action
    event = AuditEvent.objects.get(action="setup_mode.reopen_requested")
    assert event.actor_id == b1.pk and event.metadata == {"delayed_id": action.pk}
    assert any("Reopen initial setup mode" in m.subject for m in mail.outbox)


def test_a_different_board_member_agrees_and_it_reopens(
    b1, b2, settings, django_capture_on_commit_callbacks
):
    """The live portal included: production settings, not only the POC."""
    settings.DEPLOYMENT_STAGE = "production"
    settings.SEED_DEMO_ALLOWED = False
    action = _ask(b1)
    with django_capture_on_commit_callbacks(execute=True):
        delayed.agree(action, actor=b2, request=fresh(b2))
    assert setup_mode.on()
    row = setup_mode.latest()
    assert row.kind == SetupModeEvent.Kind.REOPENED and row.by_id == b1.pk
    assert row.reason == "re-checking every setting"
    # Both people in the audit trail, by name (the actor), ids only otherwise.
    assert AuditEvent.objects.get(action="setup_mode.reopen_requested").actor_id == b1.pk
    reopened = AuditEvent.objects.get(action="setup_mode.reopened")
    assert reopened.actor_id == b2.pk and reopened.metadata == {"delayed_id": action.pk}
    assert any(m.subject.endswith("Initial setup mode was reopened") for m in mail.outbox)
    assert delayed.state(action).state == delayed.APPLIED


def test_nobody_agrees_to_their_own_request(b1, b2):
    action = _ask(b1)
    with pytest.raises(delayed.DelayedError, match="different board member"):
        delayed.agree(action, actor=b1, request=fresh(b1))
    assert not setup_mode.on()


def test_a_sole_board_member_cannot_reopen_it_alone(b1):
    """No fallback: the sole board member rule (D177) does not stand in."""
    action = _ask(b1)
    with pytest.raises(delayed.DelayedError):
        delayed.agree(action, actor=b1, request=fresh(b1))
    assert not setup_mode.on()
    assert delayed.state(action).state == delayed.WAITING_AGREEMENT


def test_the_rule_has_no_fallbacks_and_only_other_approvers():
    e = approval_rules.REGISTRY[setup_mode.REOPEN_RULE]
    assert e.allowed == (approval_rules.OTHER,)
    for setting in (
        approval_rules.FALLBACK_SETUP,
        approval_rules.FALLBACK_SOLE,
        approval_rules.ESCALATE,
        approval_rules.WAIT,
    ):
        assert setting not in e.settings
    with pytest.raises(approval_rules.ApprovalRuleError):
        approval_rules.clean(setup_mode.REOPEN_RULE, approval_rules.APPROVERS, approval_rules.ONE)


def test_agreeing_needs_a_fresh_check(b1, b2):
    action = _ask(b1)
    with pytest.raises(delayed.DelayedError):
        delayed.agree(action, actor=b2, request=stale(b2))
    assert not setup_mode.on()


def test_asking_needs_a_fresh_check_and_a_reason(b1):
    with pytest.raises(setup_mode.SetupModeError):
        setup_mode.request_reopen(actor=b1, request=stale(b1), reason="why")
    with pytest.raises(setup_mode.SetupModeError, match="Say why"):
        setup_mode.request_reopen(actor=b1, request=fresh(b1), reason="  ")
    assert not DelayedAction.objects.exists()


def test_the_fresh_check_follows_its_rule(b1, b2):
    """A non-default value: with the row's fresh check off, asking no longer
    needs one; a different board member must still agree."""
    approval_rules._record(
        setup_mode.REOPEN_RULE, approval_rules.FRESH, False, actor=None, how="test"
    )
    action = setup_mode.request_reopen(actor=b1, request=stale(b1), reason="testing")
    with pytest.raises(delayed.DelayedError):
        delayed.agree(action, actor=b1, request=stale(b1))
    delayed.agree(action, actor=b2, request=stale(b2))
    assert setup_mode.on()


@pytest.mark.parametrize(
    "roles", [[Role.MANAGER], [Role.SYSADMIN], [Role.AUDITOR], [Role.ARC_REVIEWER]]
)
def test_only_board_members_ask(roles):
    user = make_member(roles=roles)
    with pytest.raises(PermissionDenied):
        setup_mode.request_reopen(actor=user, request=fresh(user), reason="testing")


def test_a_sysadmin_cannot_agree(b1):
    admin = make_member(roles=[Role.SYSADMIN])
    action = _ask(b1)
    with pytest.raises(PermissionDenied):
        delayed.agree(action, actor=admin, request=fresh(admin))
    assert not setup_mode.on()


def test_one_request_at_a_time_and_not_while_on(b1, b2):
    action = _ask(b1)
    with pytest.raises(setup_mode.SetupModeError, match="already waiting"):
        _ask(b2)
    delayed.agree(action, actor=b2, request=fresh(b2))
    with pytest.raises(setup_mode.SetupModeError, match="already on"):
        _ask(b2)


def test_any_board_member_cancels_it(b1, b2):
    action = _ask(b1)
    delayed.cancel(action, actor=b2, request=fresh(b2), note="not now")
    assert not setup_mode.on() and setup_mode.pending_reopen() is None


def test_a_request_lapses_after_seven_days(b1, b2):
    action = _ask(b1)
    delayed.expire_due(timezone.now() + datetime.timedelta(days=6))
    assert setup_mode.pending_reopen() == action
    delayed.expire_due(timezone.now() + datetime.timedelta(days=7, minutes=1))
    assert setup_mode.pending_reopen() is None and not setup_mode.on()
    assert AuditEvent.objects.filter(action="delayed.expired").exists()


def test_a_new_setup_run_starts_so_it_stays_on_until_that_run_is_done(b1, b2):
    action = _ask(b1)
    before = setup.current_run()
    delayed.agree(action, actor=b2, request=fresh(b2))
    run = setup.current_run()
    assert run is not None and run != before and setup.every_step_left(run) > 0
    setup.record_step(setup.WORK_STEPS[0], actor=b2)
    assert setup_mode.on()
    # Ending early still works as before.
    setup_mode.end_early(actor=b1)
    assert not setup_mode.on()


def test_reopened_mode_lets_one_board_member_act_alone(b1, b2):
    action = _ask(b1)
    delayed.agree(action, actor=b2, request=fresh(b2))
    assert setup_mode.may_act_alone(b1, fresh(b1))


def test_the_host_agent_still_refuses_a_recovery_kit_restore():
    """The new-server check reads ``started`` or ``reentered`` only."""
    from core.tests.test_host_tasks_agent import TASKS

    check = TASKS.split("host_task_server_is_new() {", 1)[1].split("\n}\n", 1)[0]
    assert "reopened" not in check


# --- The page ----------------------------------------------------------------------------


def test_the_page_asks_and_another_board_member_agrees(client, b1, b2):
    _mfa(client, b1)
    page = client.get(reverse("setup_mode")).content.decode()
    assert 'data-testid="setup-mode-reopen"' in page
    response = client.post(reverse("setup_mode"), {"action": "reopen", "reason": "testing"})
    assert response.status_code == 302 and not setup_mode.on()
    page = client.get(reverse("setup_mode")).content.decode()
    assert 'data-testid="setup-mode-reopen-pending"' in page
    assert "setup-mode-reopen-agree" not in page  # never their own request
    action = setup_mode.pending_reopen()
    _mfa(client, b2)
    page = client.get(reverse("setup_mode")).content.decode()
    assert "setup-mode-reopen-agree" in page
    response = client.post(reverse("delayed_action", args=[action.pk, "agree"]))
    assert response.status_code == 302 and response.url == reverse("setup_mode")
    assert setup_mode.on()


def test_the_page_never_offers_it_to_staff_or_owners(client):
    for user in (make_member(roles=[Role.MANAGER]), make_member(roles=[Role.SYSADMIN])):
        client.force_login(user)
        assert (
            'data-testid="setup-mode-reopen"'
            not in client.get(reverse("setup_mode")).content.decode()
        )
        assert (
            client.post(reverse("setup_mode"), {"action": "reopen", "reason": "x"}).status_code
            == 403
        )
    client.force_login(make_member(lots=[LotFactory()]))
    assert (
        client.post(reverse("setup_mode"), {"action": "reopen", "reason": "x"}).status_code == 403
    )
    assert not DelayedAction.objects.exists()


def test_it_is_in_my_items_for_the_other_board_member(b1, b2):
    _ask(b1)
    assert [i for i in delayed.board_items(b2) if "Reopen initial setup mode" in i.title]
    assert not [i for i in delayed.board_items(b1) if "Reopen initial setup mode" in i.title]


def test_the_portal_does_not_offer_a_recovery_kit_restore_either(b1, b2):
    from core import recovery_kit

    delayed.agree(_ask(b1), actor=b2, request=fresh(b2))
    assert setup_mode.on() and not recovery_kit.server_is_new()
    assert recovery_kit.restore_problem()


# --- 0.105.0 review fixes and the owner's choice on payments -------------------------------


def test_a_lapsed_request_cannot_be_agreed_before_the_worker_runs(b1, b2, monkeypatch):
    action = _ask(b1)
    later = timezone.now() + datetime.timedelta(days=7, minutes=1)
    monkeypatch.setattr(delayed.timezone, "now", lambda: later)
    with pytest.raises(delayed.DelayedError, match="lapsed"):
        delayed.agree(action, actor=b2, request=fresh(b2))
    assert not setup_mode.on()


def test_a_request_from_someone_who_left_the_board_does_not_reopen(b1, b2):
    action = _ask(b1)
    b1.is_active = False
    b1.save(update_fields=["is_active"])
    delayed.agree(action, actor=b2, request=fresh(b2))
    assert not setup_mode.on()
    assert delayed.state(action).state == delayed.FAILED


def test_agreeing_while_viewing_as_someone_else_is_refused(b1, b2, monkeypatch):
    from core import demo_mode

    action = _ask(b1)
    monkeypatch.setattr(demo_mode, "switched", lambda request: True)
    with pytest.raises(delayed.DelayedError, match="viewing as someone else"):
        delayed.agree(action, actor=b2, request=fresh(b2))
    assert not setup_mode.on()


def test_it_is_decided_on_its_own_page_never_in_a_batch(b1, b2):
    from core import batch_decisions

    _ask(b1)
    items = [i for i in delayed.board_items(b2) if "Reopen initial setup mode" in i.title]
    assert items and items[0].decision[0] == "setup_reopen"
    import core.decision_kinds  # noqa: F401  (registers the kinds)

    assert batch_decisions.KINDS["setup_reopen"].batch is False


def test_owner_payments_keep_working_when_reopened(b1, b2, settings):
    """Owner 2026-12-13: Pay online, saved-bank and automatic payments keep
    working; disbursement checks stay refused, and new live keys while live
    payments are on."""
    settings.DEPLOYMENT_STAGE = "production"
    settings.SEED_DEMO_ALLOWED = False
    delayed.agree(_ask(b1), actor=b2, request=fresh(b2))
    assert setup_mode.on() and setup_mode.reopened()
    setup_mode.refuse_real_money("one_time_checkout", livemode=True)
    setup_mode.refuse_real_money("autopay_charge", livemode=True)
    assert not setup_mode.holds_owner_payments()
    with pytest.raises(setup_mode.SetupModeError):
        setup_mode.refuse_real_money("disbursement_check")
    from core.credentials import CredentialError

    # Live payments are on: a new live key would redirect owners' payments at once.
    live = {"STRIPE_SECRET_KEY": "rk_" + "live_TESTONLY000"}
    settings.PAYMENTS_LIVE_ALLOWED_ENV = "true"
    with pytest.raises(CredentialError, match="live payments are on"):
        setup_mode.refuse_live_keys("stripe", live)
    # Off: it can be saved, and takes no payment (D-LIVE-KEY-EARLY).
    settings.PAYMENTS_LIVE_ALLOWED_ENV = "false"
    setup_mode.refuse_live_keys("stripe", live)


def test_a_fresh_install_still_holds_owner_payments(settings):
    SetupModeEvent.objects.create(kind=SetupModeEvent.Kind.STARTED, reason="fresh install")
    settings.DEPLOYMENT_STAGE = "production"
    assert setup_mode.holds_owner_payments() and not setup_mode.reopened()
    with pytest.raises(setup_mode.SetupModeError):
        setup_mode.refuse_real_money("one_time_checkout", livemode=True)


# --- Owner 2026-12-13: only the two who reopened it, for at most 72 hours ------------------


def test_only_the_two_who_reopened_it_act_alone(b1, b2):
    b3 = make_member(board=True)
    delayed.agree(_ask(b1), actor=b2, request=fresh(b2))
    assert setup_mode.may_act_alone(b1, fresh(b1))
    assert setup_mode.may_act_alone(b2, fresh(b2))
    assert not setup_mode.may_act_alone(b3, fresh(b3))
    assert approval_rules.fallback("security.lower", b3, fresh(b3)) == ""
    assert approval_rules.fallback("security.lower", b2, fresh(b2)) == approval_rules.BASIS_SETUP


def test_a_reopening_ends_after_72_hours(b1, b2, monkeypatch, django_capture_on_commit_callbacks):
    delayed.agree(_ask(b1), actor=b2, request=fresh(b2))
    assert setup_mode.on()
    later = timezone.now() + datetime.timedelta(hours=setup_mode.REOPEN_HOURS, minutes=1)
    monkeypatch.setattr(setup_mode.timezone, "now", lambda: later)
    assert not setup_mode.on() and not setup_mode.may_act_alone(b1, fresh(b1))
    with django_capture_on_commit_callbacks(execute=True):
        delayed.apply_due(later)
    assert setup_mode.latest().kind == SetupModeEvent.Kind.TIME_UP
    assert AuditEvent.objects.filter(action="setup_mode.ended", metadata__how="time_up").exists()
    assert any("Initial setup mode has ended" in m.subject for m in mail.outbox)
    assert setup_mode.end_lapsed_reopen(later) is None  # once


def test_a_fresh_install_has_no_time_limit_and_any_board_member_acts_alone(b1, monkeypatch):
    SetupModeEvent.objects.create(kind=SetupModeEvent.Kind.STARTED, reason="fresh install")
    later = timezone.now() + datetime.timedelta(days=30)
    monkeypatch.setattr(setup_mode.timezone, "now", lambda: later)
    assert setup_mode.on() and setup_mode.may_act_alone(b1, fresh(b1))
    assert setup_mode.end_lapsed_reopen(later) is None
