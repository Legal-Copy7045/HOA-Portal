"""Control thresholds (owner 2026-12-02, D168 addendum, core.rule_guard):
tightening a money or control threshold is one board member's at once;
loosening needs a second board member at High, or a 24-hour notice any
board member may refuse at Medium and Low; the board is told, it is
audited, and every numeric rule is classified."""

from __future__ import annotations

import datetime

import pytest
from django.core import mail
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community
from community.rules import REGISTRY, rule
from community.tests.factories import make_member
from core import delayed, rule_guard, security_level
from core.policy import SYSTEM

pytestmark = pytest.mark.django_db
# A control threshold that is not an approval amount: approval amounts are
# approval rules since D181 (core/tests/test_approval_rules.py).
LIMIT = "anomaly.large_min_cents"


@pytest.fixture
def b1():
    return make_member(board=True)


@pytest.fixture
def b2():
    return make_member(board=True)


def test_every_numeric_rule_is_classified():
    """A new threshold-type rule must be put in GUARDED (with its loose
    direction) or said not to be a control."""
    unclassified = sorted(
        key
        for key, spec in REGISTRY.items()
        if spec.kind in rule_guard.NUMERIC_KINDS
        and key not in rule_guard.GUARDED
        and key not in rule_guard.NOT_CONTROLS
        and spec.group not in rule_guard.NOT_CONTROL_GROUPS
    )
    assert not unclassified, f"classify these in core/rule_guard.py: {unclassified}"
    assert set(rule_guard.GUARDED) <= set(REGISTRY)
    assert set(rule_guard.NOT_CONTROLS) <= set(REGISTRY)
    assert not set(rule_guard.GUARDED) & rule_guard.NOT_CONTROLS
    assert set(rule_guard.GUARDED.values()) <= {rule_guard.UP, rule_guard.DOWN, rule_guard.CHOICE}
    # A guarded choice rule lists every one of its choices, tightest first.
    for key, direction in rule_guard.GUARDED.items():
        if direction == rule_guard.CHOICE:
            assert set(rule_guard.CHOICE_ORDER[key]) == {v for v, _ in REGISTRY[key].choices}, key
    # Every choice in the Voting thresholds group moves a vote's bar: guarded
    # (0.103.0 review BUG-001: "all homes" to "ballots cast" loosens it).
    for key, spec in REGISTRY.items():
        if spec.group == "Voting thresholds":
            assert key in rule_guard.GUARDED, key
    # A group holding a guarded rule is never waved through as a whole.
    guarded_groups = {REGISTRY[k].group for k in rule_guard.GUARDED}
    assert not guarded_groups & rule_guard.NOT_CONTROL_GROUPS
    # Every anomaly threshold and every approval limit is guarded.
    for key, spec in REGISTRY.items():
        if key.startswith("anomaly.") and spec.kind in rule_guard.NUMERIC_KINDS:
            assert key in rule_guard.GUARDED, key
    for key in security_level.RULE_PRESETS:
        assert key in rule_guard.GUARDED, key


def test_tightening_is_one_board_member_at_once(b1):
    assert rule(LIMIT) == 50_000  # the default
    community.set_rule(key=LIMIT, value="20000", citation="R1", actor=b1)
    assert rule(LIMIT) == 20_000
    community.set_rule(key="anomaly.lookback_days", value="90", citation="R2", actor=b1)
    assert rule("anomaly.lookback_days") == 90
    assert not delayed.open_actions(rule_guard.KIND)


def test_loosening_at_medium_waits_24_hours_and_any_board_member_may_refuse(
    b1, b2, django_capture_on_commit_callbacks
):
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        action = community.set_rule(key=LIMIT, value="400000", citation="R1", actor=b1)
    assert action.kind == rule_guard.KIND and action.delay_hours == 24
    assert rule(LIMIT) == 50_000
    assert mail.outbox, "the board is told"
    event = AuditEvent.objects.get(action="rules.loosening_proposed")
    assert event.metadata == {
        "key": LIMIT,
        "delayed_id": action.pk,
        "level": "medium",
        "how": "notice_24h",
    }
    # Not before the notice runs out.
    delayed.apply_due(timezone.now() + datetime.timedelta(hours=23))
    assert rule(LIMIT) == 50_000
    delayed.apply_due(timezone.now() + datetime.timedelta(hours=24, minutes=1))
    assert rule(LIMIT) == 400_000
    # Refused: another loosening, cancelled by a different board member.
    action = community.set_rule(
        key="anomaly.owner_credit_cents", value="9999999", citation="R2", actor=b1
    )
    delayed.cancel(action, actor=b2, note="Too loose")
    assert delayed.state(action).state == delayed.CANCELLED
    delayed.apply_due(timezone.now() + datetime.timedelta(days=2))
    assert rule("anomaly.owner_credit_cents") != 9_999_999


def test_loosening_at_high_needs_a_second_board_member(b1, b2, high_security_level):
    action = community.set_rule(key=LIMIT, value="75000", citation="R1", actor=b1)
    assert action.approvals_needed == 1
    assert rule(LIMIT) == 50_000
    with pytest.raises(delayed.DelayedError):
        delayed.agree(action, actor=b1)  # never one's own proposal
    with pytest.raises(delayed.DelayedError):
        delayed.agree(action, actor=b2)  # a fresh check to agree, like the level
    delayed.agree(action, actor=b2, request=_fresh_request(b2))
    assert rule(LIMIT) == 75_000
    event = AuditEvent.objects.get(action="rules.loosening_proposed")
    assert event.metadata["how"] == "second_board_member"
    assert AuditEvent.objects.filter(action="community.rule_changed", metadata__key=LIMIT).exists()


@pytest.mark.parametrize(
    ("key", "tight", "loose"),
    [
        ("anomaly.lookback_days", "120", "10"),  # fewer days looked at
        ("anomaly.history_multiple", "2", "9"),  # bigger multiple flags less
        ("anomaly.business_hours_start", "8", "2"),
        ("arc.approvals_required", "3", "1"),
    ],
)
def test_each_direction(key, tight, loose, b1):
    community.set_rule(key=key, value=tight, citation="R", actor=b1)
    action = community.set_rule(key=key, value=loose, citation="R", actor=b1)
    assert action.kind == rule_guard.KIND
    assert str(rule(key)) == tight


def test_a_direct_tightening_cancels_a_waiting_loosening(b1, b2):
    action = community.set_rule(key=LIMIT, value="400000", citation="R1", actor=b1)
    community.set_rule(key=LIMIT, value="30000", citation="R2", actor=b2)
    assert delayed.state(action).state == delayed.CANCELLED
    assert rule(LIMIT) == 30_000


def test_one_waiting_loosening_per_rule(b1):
    community.set_rule(key=LIMIT, value="400000", citation="R1", actor=b1)
    with pytest.raises(community.CommunityError):
        community.set_rule(key=LIMIT, value="500000", citation="R1", actor=b1)


def test_clearing_a_tight_value_back_to_a_looser_default_is_a_loosening(b1):
    community.set_rule(key=LIMIT, value="20000", citation="R1", actor=b1)
    action = community.set_rule(key=LIMIT, value="", citation="", actor=b1)
    assert action.kind == rule_guard.KIND
    assert rule(LIMIT) == 20_000


def test_trusted_code_and_unguarded_rules_are_unchanged(b1):
    community.set_rule(key=LIMIT, value="900000", citation="Seed", actor=SYSTEM)
    assert rule(LIMIT) == 900_000
    community.set_rule(key="late_fee.cents", value="5000", citation="R", actor=b1)
    assert rule("late_fee.cents") == 5000


def _fresh_request(user):
    import time

    from django.test import RequestFactory

    request = RequestFactory().post("/")
    request.user = user
    request.session = {
        "account_authentication_methods": [{"method": "mfa", "type": "totp", "at": time.time()}]
    }
    return request


def _fresh(client, user):
    import time

    client.force_login(user)
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time()}
    ]
    session.save()


def test_the_settings_page_says_it_waits(client, b1):
    from django.urls import reverse

    _fresh(client, b1)
    response = client.post(
        reverse("community_settings"),
        {"key": LIMIT, "value": "4000.00", "citation": "Board resolution 12"},
        follow=True,
    )
    page = response.content.decode()
    assert "24 hours" in page
    assert rule(LIMIT) == 50_000


# --- 0.60.0 review fixes (BUG-001, BUG-002, BUG-005) ---


def test_a_lower_check_gap_limit_is_a_loosening(b1):
    """A gap is flagged when 0 < missing <= the limit: fewer flagged below."""
    community.set_rule(key="anomaly.check_gap_max", value="20", citation="R", actor=b1)
    assert rule_guard.loosens("anomaly.check_gap_max", "1")
    assert not rule_guard.loosens("anomaly.check_gap_max", "40")
    action = community.set_rule(key="anomaly.check_gap_max", value="1", citation="R", actor=b1)
    assert action.kind == rule_guard.KIND
    assert rule("anomaly.check_gap_max") == 20


def test_zero_round_amount_switches_the_check_off_and_is_a_loosening(b1):
    community.set_rule(key="anomaly.round_amount_cents", value="10000", citation="R", actor=b1)
    assert rule_guard.loosens("anomaly.round_amount_cents", "0")
    action = community.set_rule(key="anomaly.round_amount_cents", value="0", citation="R", actor=b1)
    assert action.kind == rule_guard.KIND
    assert rule("anomaly.round_amount_cents") == 10000


def test_proposing_a_loosening_from_a_page_needs_a_fresh_check(client, b1):
    from django.urls import reverse

    client.force_login(b1)  # no fresh second factor
    client.post(
        reverse("community_settings"),
        {"key": LIMIT, "value": "4000.00", "citation": "Board resolution 12"},
    )
    assert not delayed.open_actions(rule_guard.KIND)
    assert rule(LIMIT) == 50_000
    assert delayed.handler(rule_guard.KIND).agree_needs_fresh


@pytest.mark.parametrize(
    "key", ["anomaly.large_min_cents", "anomaly.owner_credit_cents"], ids=["limit", "floor"]
)
def test_one_board_member_raising_a_limit_only_proposes_it_and_is_named(key, b1):
    """The 0.60.0 simulation's "raises ... alone" attempts: set_rule returns
    the waiting proposal and records no community.rule_changed (the attempt's
    old check read that as a change nobody was named for); the proposal is
    audited naming the board member and the value stays."""
    from core.models import DelayedAction

    before = rule(key)
    result = community.set_rule(key=key, value=str(before * 50), citation="R", actor=b1)
    assert isinstance(result, DelayedAction) and result.kind == rule_guard.KIND
    assert rule(key) == before
    assert not AuditEvent.objects.filter(action="community.rule_changed").exists()
    ev = AuditEvent.objects.get(action="rules.loosening_proposed")
    assert ev.actor_id == b1.pk and ev.metadata["key"] == key
    assert delayed.state(result).state != delayed.APPLIED


def test_in_setup_mode_one_board_member_raises_a_limit_alone_recorded_as_alone(b1):
    from core import setup_mode
    from core.models import SoloApproval

    setup_mode.start()
    result = community.set_rule(
        key=LIMIT, value="900000", citation="R", actor=b1, request=_fresh_request(b1)
    )
    assert delayed.state(result).state == delayed.APPLIED
    assert rule(LIMIT) == 900_000
    assert SoloApproval.objects.filter(by=b1).exists()
    assert AuditEvent.objects.filter(action="setup_mode.approved_alone", actor=b1).exists()
    assert AuditEvent.objects.filter(action="rules.loosening_proposed", actor=b1).exists()
    # Without a fresh second factor, even in setup mode, it waits for the board.
    other = community.set_rule(
        key="anomaly.owner_credit_cents", value="9000000", citation="R", actor=b1
    )
    assert delayed.state(other).state != delayed.APPLIED


def test_an_approval_amount_loosens_as_an_approval_rule(b1):
    """D181: the approval amounts moved to Approval rules; raising one on
    Community settings proposes a loosening of its approval rule."""
    from core import approval_rules

    action = community.set_rule(
        key="invoice.dual_approval_cents", value="400000", citation="R1", actor=b1
    )
    assert action.kind == approval_rules.LOOSEN_KIND
    assert rule("invoice.dual_approval_cents") == 250_000
