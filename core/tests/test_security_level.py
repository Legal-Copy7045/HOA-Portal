"""The security level (D111): presets taking effect, board overrides, the
always-two floors at every level, raising and lowering (second board member,
fresh second factor, 7-day notice, cancel), and the delayed-with-notice
mechanism."""

from __future__ import annotations

import datetime
import time
from types import SimpleNamespace

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community
from community.models import Role
from community.rules import preset_note, rule
from community.tests.factories import PersonFactory, make_member
from core import delayed, fresh_mfa, security_level
from core.models import DelayedActionEvent, SecurityLevelChange
from core.policy import SYSTEM
from core.tests.ops_pages import ops_page
from operations.demo_files import attach_sample_invoice

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _rules_before_0870(monkeypatch):
    """These tests walk the two-person path; the owner's starting values
    (D181 addendum) are tested in core/tests/test_approval_rules_start.py."""
    from core.tests.approval_before import before_0870

    before_0870(
        monkeypatch,
        "accounts.mfa_reset",
        "security.lower",
        "security.window_longer",
        "keys.service_change",
        "keys.pin_move",
        "keys.stripe_change",
        "keys.bank_connection",
    )


LEVELS = security_level.LEVELS


def fresh(user, age=0):
    """A request-like object whose session carries a second factor used
    ``age`` seconds ago (what allauth records)."""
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


@pytest.fixture
def b1():
    return make_member(board=True)


@pytest.fixture
def b2():
    return make_member(board=True)


@pytest.fixture
def b3():
    return make_member(board=True)


def at(level):
    if security_level.current() != level:
        security_level.set_initial(level)


# --- Presets -----------------------------------------------------------------------------


def test_the_default_is_medium():
    assert security_level.current() == security_level.MEDIUM
    assert SecurityLevelChange.objects.count() == 0


@pytest.mark.parametrize("level", LEVELS)
@pytest.mark.parametrize("key", sorted(security_level.RULE_PRESETS))
def test_every_threshold_preset_takes_effect(level, key):
    at(level)
    assert rule(key) == security_level.RULE_PRESETS[key][level]


@pytest.mark.parametrize(
    ("level", "invoice", "disbursement", "capital"),
    [
        ("high", 50_000, 50_000, 500_000),
        ("medium", 250_000, 100_000, 1_000_000),
        ("low", 500_000, 250_000, 2_500_000),
    ],
)
def test_the_owner_approved_table(level, invoice, disbursement, capital):
    at(level)
    assert rule("invoice.dual_approval_cents") == invoice
    assert rule("disbursement.second_approval_cents") == disbursement
    assert rule("reimbursement.second_approval_cents") == disbursement
    assert rule("payments.autopay_review_cents") == disbursement
    assert rule("capital.second_approval_cents") == capital
    assert rule("insurance.second_approval_cents") == capital


@pytest.mark.parametrize(
    ("level", "vendor", "two_disposal", "close", "cred", "mfa"),
    [
        ("high", 2, True, True, True, 300),
        ("medium", 1, False, False, False, 1800),
        ("low", 1, False, False, False, 1800),
    ],
)
def test_the_other_presets(level, vendor, two_disposal, close, cred, mfa):
    """Since D181 the approval rules' defaults at each level."""
    from core import approval_rules
    from operations import vendor_onboarding

    at(level)
    assert vendor_onboarding.approvals_needed() == vendor
    assert approval_rules.needs_second("records.dispose") is two_disposal
    assert approval_rules.needs_second("books.close_note") is close
    assert approval_rules.needs_second("keys.service_change") is cred
    assert fresh_mfa.window_seconds() == mfa


def _entry(user, kind, method="mfa"):
    return SimpleNamespace(
        user=user,
        session={
            fresh_mfa.SESSION_KEY: [
                {"method": method, "type": kind, "at": time.time(), "reauthenticated": True}
            ]
        },
        META={},
        path="/",
    )


@pytest.mark.parametrize("setup_on", [False, True])
@pytest.mark.parametrize("level", LEVELS)
def test_the_confirmation_method_never_varies_with_the_level(level, setup_on, b1):
    """Owner's rule: the most secure method the person has, at every level and
    in setup mode (only the window changes): a passkey when they have one,
    else an authenticator-app code; never a password, an emailed code or a
    recovery code."""
    from allauth.mfa.models import Authenticator

    from core import setup_mode

    make_member(board=True)  # two board members: not the sole board member (D177)
    at(level)
    if setup_on:
        setup_mode.start()
    # No passkey yet: the app code counts, nothing weaker does.
    assert fresh_mfa.accepted_types(b1) == frozenset({fresh_mfa.PASSKEY, fresh_mfa.APP})
    assert fresh_mfa.is_fresh(_entry(b1, "totp"))
    assert setup_mode.may_act_alone(b1, _entry(b1, "totp")) is setup_on
    for kind, method in (
        ("recovery_codes", "mfa"),
        ("", "password"),
        ("", "code"),
        ("totp", "password"),
    ):
        request = _entry(b1, kind, method)
        assert not fresh_mfa.is_fresh(request), (kind, method)
        assert not setup_mode.may_act_alone(b1, request), (kind, method)
    # With a passkey, only the passkey counts.
    Authenticator.objects.create(user=b1, type=Authenticator.Type.WEBAUTHN, data={})
    assert fresh_mfa.accepted_types(b1) == frozenset({fresh_mfa.PASSKEY})
    assert not fresh_mfa.is_fresh(_entry(b1, "totp"))
    assert not setup_mode.may_act_alone(b1, _entry(b1, "totp"))
    assert fresh_mfa.is_fresh(_entry(b1, "webauthn"))
    assert setup_mode.may_act_alone(b1, _entry(b1, "webauthn")) is setup_on


@pytest.mark.parametrize("level", LEVELS)
def test_the_fresh_window_follows_the_level(level, b1):
    at(level)
    window = fresh_mfa.window_seconds()
    assert fresh_mfa.is_fresh(fresh(b1, age=window - 10))
    assert not fresh_mfa.is_fresh(fresh(b1, age=window + 5))


def test_invoice_approvals_follow_the_preset():
    from operations import services as ops
    from operations.models import ExpenseCategory, Vendor

    manager = make_member(roles=[Role.MANAGER])
    b1, b2 = make_member(board=True), make_member(board=True)
    vendor = Vendor.objects.create(name="Pond Pros (demo)")
    cat = ExpenseCategory.objects.create(code="5100", name="Pond")

    def invoice(cents, number):
        inv = ops.create_invoice(
            vendor=vendor,
            number=number,
            invoice_date=timezone.localdate(),
            amount_cents=cents,
            category=cat,
            actor=manager,
        )
        attach_sample_invoice(inv, manager)
        return ops.INVOICE.apply(inv, "submit", actor=manager)

    # Medium: $1,000 needs one approval; $2,500 needs two.
    assert ops.approve(invoice(100_000, "1"), actor=b1).state == "approved"
    inv = ops.approve(invoice(250_000, "2"), actor=b1)
    assert inv.state == "pending_approval"
    assert ops.approve(inv, actor=b2).state == "approved"
    # High: $1,000 needs two again.
    at("high")
    inv = ops.approve(invoice(100_000, "3"), actor=b1)
    assert inv.state == "pending_approval"


def test_a_board_override_wins_and_says_it_differs(b1):
    community.set_rule(
        key="invoice.dual_approval_cents", value="75000", citation="Resolution 7", actor=b1
    )
    assert rule("invoice.dual_approval_cents") == 75_000
    assert preset_note("invoice.dual_approval_cents", "75000") == ("differs from the Medium preset")
    assert preset_note("invoice.dual_approval_cents", "250000") == ""
    at("low")
    assert rule("invoice.dual_approval_cents") == 75_000  # the board's value stays
    assert preset_note("invoice.dual_approval_cents", "75000") == "differs from the Low preset"


def test_community_settings_show_the_level_and_the_difference(client, b1):
    community.set_rule(key="invoice.dual_approval_cents", value="75000", citation="R7", actor=b1)
    client.force_login(b1)
    page = client.get(reverse("community_settings")).content.decode()
    assert 'data-testid="security-level-note"' in page and "Medium" in page
    assert "differs from the Medium preset" in page


# --- Raising and lowering ----------------------------------------------------------------


def test_raising_is_one_board_member_at_once(b1):
    outcome, row = security_level.change(level="high", actor=b1, request=stale(b1))
    assert outcome == "raised" and security_level.current() == "high"
    assert row.by == b1 and row.previous == "medium"
    assert AuditEvent.objects.filter(
        action="security.level_changed", metadata__how="raised"
    ).exists()


def test_lowering_needs_a_fresh_check(b1):
    with pytest.raises(security_level.SecurityLevelError, match="fresh check"):
        security_level.change(level="low", actor=b1, request=stale(b1))
    assert security_level.current() == "medium"


def test_lowering_needs_a_second_board_member_and_seven_days(
    b1, b2, b3, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        outcome, action = security_level.change(level="low", actor=b1, request=fresh(b1))
    assert outcome == "proposed" and security_level.current() == "medium"
    assert any("Lower the security level" in m.subject for m in mail.outbox)
    st = delayed.state(action)
    assert st.state == delayed.WAITING_AGREEMENT
    # Not the proposer, and not without a fresh check.
    with pytest.raises(delayed.DelayedError, match="different board member"):
        delayed.agree(action, actor=b1, request=fresh(b1))
    with pytest.raises(delayed.DelayedError, match="fresh check"):
        delayed.agree(action, actor=b2, request=stale(b2))
    delayed.agree(action, actor=b2, request=fresh(b2))
    st = delayed.state(action)
    assert st.state == delayed.WAITING and st.effective_at > timezone.now()
    assert delayed.apply_due() == 0 and security_level.current() == "medium"
    later = timezone.now() + datetime.timedelta(days=7, minutes=1)
    assert delayed.apply_due(later) == 1
    assert security_level.current() == "low"
    row = SecurityLevelChange.objects.order_by("-id").first()
    assert row.delayed_id == action.pk and row.previous == "medium"
    for name in ("security.level_lowering_proposed", "delayed.agreed", "delayed.applied"):
        assert AuditEvent.objects.filter(action=name).exists(), name


def test_any_board_member_cancels_a_lowering(b1, b2, b3):
    _, action = security_level.change(level="low", actor=b1, request=fresh(b1))
    delayed.agree(action, actor=b2, request=fresh(b2))
    delayed.cancel(action, actor=b3, note="Not now")
    assert delayed.state(action).state == delayed.CANCELLED
    assert delayed.apply_due(timezone.now() + datetime.timedelta(days=8)) == 0
    assert security_level.current() == "medium"
    with pytest.raises(delayed.DelayedError):
        delayed.cancel(action, actor=b2)


def test_raising_cancels_a_waiting_lowering(b1, b2):
    _, action = security_level.change(level="low", actor=b1, request=fresh(b1))
    security_level.change(level="high", actor=b2, request=stale(b2))
    assert delayed.state(action).state == delayed.CANCELLED
    assert security_level.current() == "high"


def test_only_one_lowering_waits_at_a_time(b1, b2):
    security_level.change(level="low", actor=b1, request=fresh(b1))
    with pytest.raises(security_level.SecurityLevelError, match="already waiting"):
        security_level.change(level="low", actor=b2, request=fresh(b2))


@pytest.mark.parametrize("who", ["manager", "sysadmin", "auditor", "owner"])
def test_only_the_board_changes_the_level(who):
    from django.core.exceptions import PermissionDenied

    roles = {"manager": [Role.MANAGER], "sysadmin": [Role.SYSADMIN], "auditor": [Role.AUDITOR]}
    user = make_member(roles=roles.get(who, []))
    with pytest.raises(PermissionDenied):
        security_level.change(level="high", actor=user, request=fresh(user))


def test_the_records_are_append_only(b1):
    from core.append_only import AppendOnlyError

    _, row = security_level.change(level="high", actor=b1)
    with pytest.raises(AppendOnlyError):
        row.save()
    with pytest.raises(AppendOnlyError):
        DelayedActionEvent.objects.all().delete()


# --- Pages -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("who", "status"),
    [("board", 200), ("manager", 200), ("auditor", 200), ("sysadmin", 200), ("owner", 403)],
)
def test_the_page_is_for_staff(client, who, status):
    from community.tests.factories import LotFactory

    kw = {
        "board": {"board": True},
        "manager": {"roles": [Role.MANAGER]},
        "auditor": {"roles": [Role.AUDITOR]},
        "sysadmin": {"roles": [Role.SYSADMIN]},
        "owner": {"lots": [LotFactory()]},
    }[who]
    client.force_login(make_member(**kw))
    response = client.get(reverse("security_level"))
    assert response.status_code == status
    if status == 200:
        assert b"Approval rules" in response.content


def test_the_manager_cannot_post_a_change(client):
    client.force_login(make_member(roles=[Role.MANAGER]))
    assert client.post(reverse("security_level"), {"level": "high"}).status_code == 403
    assert security_level.current() == "medium"


def test_raising_on_the_page(client, b1):
    client.force_login(b1)
    response = client.post(reverse("security_level"), {"level": "high"})
    assert response.status_code == 302 and security_level.current() == "high"


def test_system_status_shows_the_level(client):
    client.force_login(make_member(roles=[Role.SYSADMIN]))
    page = ops_page(client, "system_status").content.decode()
    assert 'data-testid="status-security"' in page and "Medium" in page


def test_an_owner_cannot_cancel_a_notice(client, b1):
    from community.tests.factories import LotFactory

    make_member(board=True)  # two board members: not the sole board member (D177)
    _, action = security_level.change(level="low", actor=b1, request=fresh(b1))
    client.force_login(make_member(lots=[LotFactory()]))
    url = reverse("delayed_action", args=[action.pk, "cancel"])
    assert client.post(url).status_code == 403
    assert delayed.state(action).is_open


# --- Always two at every level (code floors) ---------------------------------------------


@pytest.mark.parametrize("level", LEVELS)
def test_sysadmin_grant_needs_a_second_board_member(level, b1):
    make_member(board=True)  # two board members: not the sole board member (D177)
    at(level)
    person = PersonFactory()
    nomination = community.nominate_sysadmin(person=person, actor=b1)
    with pytest.raises(community.CommunityError, match="different board member"):
        community.approve_sysadmin(nomination, actor=b1, request=fresh(b1))


@pytest.mark.parametrize("level", LEVELS)
def test_a_seat_outside_an_election_needs_a_second_board_member(level, b1, b2):
    at(level)
    outcome, nomination = community.propose_board_seat(
        person=PersonFactory(),
        seat_type="owner_elected",
        term_start=timezone.localdate(),
        citation="Bylaws 4.2",
        actor=b1,
    )
    assert outcome == "proposed"
    with pytest.raises(community.CommunityError, match="different board member"):
        community.decide_seat_nomination(nomination, approve=True, actor=b1, request=fresh(b1))


@pytest.mark.parametrize("level", LEVELS)
def test_an_mfa_reset_needs_a_second_board_member(level, b1):
    from accounts import mfa_reset
    from accounts.models import VerificationMethod

    make_member(board=True)  # two board members: not the sole board member (D177)
    at(level)
    subject = make_member()
    reset = mfa_reset.start_reset(
        subject=subject, actor=b1, verification_method=VerificationMethod.IN_PERSON
    )
    with pytest.raises(mfa_reset.MfaResetError, match="different board member"):
        mfa_reset.approve_reset(reset, actor=b1, request=fresh(b1))


@pytest.mark.parametrize("level", LEVELS)
def test_stripe_key_changes_and_pin_moves_always_wait_for_the_board(level, b1):
    """D135: the first Stripe keys are one sysadmin's; a change of existing
    keys always waits for another board member, and a pin move for two and
    72 hours, at every level."""
    from core import credentials
    from core.credential_checks import TestResult as Result

    at(level)
    admin = make_member(roles=[Role.SYSADMIN])
    stripe = credentials.BY_KEY["stripe"]
    assert credentials.board_terms(stripe, admin)[0] == 0  # nothing saved yet: first keys
    assert credentials.board_terms(stripe, admin, pin_change=True)[:2] == (2, 72)
    test = Result(True, "ok", "ok", "acct_TESTONLYaaaa1111")
    first = credentials.save(
        admin, "stripe", {"STRIPE_SECRET_KEY": "rk_" + "test_TESTONLYfictional000111222"}, test=test
    )
    assert first.approvals_needed == 0
    assert credentials.board_terms(stripe, admin)[0] == 1
    change = credentials.save(
        admin, "stripe", {"STRIPE_SECRET_KEY": "rk_" + "test_TESTONLYfictional333444555"}, test=test
    )
    assert change.approvals_needed == 1


@pytest.mark.parametrize("service", ["smtp2go", "ses"])
@pytest.mark.parametrize("level", LEVELS)
def test_email_keys_follow_the_level(level, service, b1, b2):
    """Amazon SES's keys (0.87.0) are on the email row, as SMTP2Go's."""
    from core import credentials

    at(level)
    admin = make_member(roles=[Role.SYSADMIN])
    terms = credentials.board_terms(credentials.BY_KEY[service], admin)
    if level == "high":
        assert terms[:2] == (1, 0)
    else:
        assert terms[:2] == (0, 24)


@pytest.mark.parametrize("level", LEVELS)
def test_lowering_always_needs_a_second_board_member(level, b1):
    at(level)
    if level == "low":
        return  # nothing lower
    target = "low"
    _, action = security_level.change(level=target, actor=b1, request=fresh(b1))
    assert action.approvals_needed == 1
    with pytest.raises(delayed.DelayedError):
        delayed.agree(action, actor=b1, request=fresh(b1))


@pytest.mark.parametrize("level", LEVELS)
def test_the_manager_never_agrees_or_cancels(level, b1):
    from django.core.exceptions import PermissionDenied

    at(level)
    if level == "low":
        return
    _, action = security_level.change(level="low", actor=b1, request=fresh(b1))
    manager = make_member(roles=[Role.MANAGER])
    with pytest.raises(PermissionDenied):
        delayed.agree(action, actor=manager, request=fresh(manager))
    with pytest.raises(PermissionDenied):
        delayed.cancel(action, actor=manager)


def test_set_initial_is_for_trusted_code_only():
    with pytest.raises(security_level.SecurityLevelError):
        security_level.set_initial("none")
    security_level.set_initial("high")
    assert security_level.current() == "high"
    assert SYSTEM  # the seed path records no actor


# --- The confirmation window setting (security.confirm_window_minutes) --------------------

WINDOW_KEY = "security.confirm_window_minutes"


@pytest.mark.parametrize(("level", "minutes"), [("high", 5), ("medium", 30), ("low", 30)])
def test_the_window_setting_is_preset_by_the_level(level, minutes, b1):
    at(level)
    assert rule(WINDOW_KEY) == minutes
    assert fresh_mfa.window_seconds() == minutes * 60


def test_a_recorded_window_changes_approvals_and_is_audited(b1, b2):
    # Above the preset (EXP-001, D168 addendum): proposed with a fresh check, a
    # second board member agrees with one, then the notice (the rules before
    # 0.87.0, pinned above). Medium's preset is the longest allowed, so from High.
    at("high")
    with pytest.raises(community.CommunityError):
        community.set_rule(
            key=WINDOW_KEY, value="25", citation="Board resolution 9", actor=b1, request=stale(b1)
        )
    action = community.set_rule(
        key=WINDOW_KEY, value="25", citation="Board resolution 9", actor=b1, request=fresh(b1)
    )
    assert rule(WINDOW_KEY) == 5
    delayed.agree(action, actor=b2, request=fresh(b2))
    delayed.apply_due(timezone.now() + datetime.timedelta(days=7, minutes=1))
    assert rule(WINDOW_KEY) == 25
    assert preset_note(WINDOW_KEY, "25") == "differs from the High preset"
    assert AuditEvent.objects.filter(
        action="community.rule_changed", metadata__key=WINDOW_KEY
    ).exists()
    assert fresh_mfa.is_fresh(fresh(b1, age=24 * 60))
    assert not fresh_mfa.is_fresh(fresh(b1, age=26 * 60))
    # An approval in setup mode follows it too.
    from core import setup_mode

    setup_mode.start()
    assert setup_mode.may_act_alone(b1, fresh(b1, age=20 * 60))
    community.set_rule(key=WINDOW_KEY, value="2", citation="Board resolution 10", actor=b1)
    assert not fresh_mfa.is_fresh(fresh(b1, age=3 * 60))


def test_one_clock_for_every_fresh_checked_step(b1, b2):
    """D168 (owner, 2026-12-01): no separate 5-minute cap; changing the
    security level, granting sysadmin and keys follow the one window."""
    from core import setup_mode

    # Above the preset only by the lowering path (EXP-001); trusted code here.
    community.set_rule(key=WINDOW_KEY, value="30", citation="R", actor=SYSTEM)
    assert fresh_mfa.window_seconds() == 30 * 60
    assert fresh_mfa.is_fresh(fresh(b1, age=10 * 60))
    # Lowering the security level: a 10-minute-old check is fresh under 30.
    kind, _ = security_level.change(level="low", actor=b1, request=fresh(b1, age=10 * 60))
    assert kind == "proposed"
    setup_mode.start()
    nomination = community.nominate_sysadmin(person=PersonFactory(), actor=b1)
    with pytest.raises(community.CommunityError):
        community.approve_sysadmin(nomination, actor=b1, request=fresh(b1, age=31 * 60))
    community.approve_sysadmin(nomination, actor=b1, request=fresh(b1, age=10 * 60))
    # A shorter setting applies to every step.
    community.set_rule(key=WINDOW_KEY, value="2", citation="R", actor=b1)
    assert not fresh_mfa.is_fresh(fresh(b1, age=3 * 60))


def test_the_keys_page_follows_the_one_window(client, b1):
    community.set_rule(key=WINDOW_KEY, value="30", citation="R", actor=SYSTEM)  # EXP-001
    admin = make_member(roles=[Role.SYSADMIN])
    client.force_login(admin)
    session = client.session
    session[fresh_mfa.SESSION_KEY] = [
        {"method": "mfa", "type": "totp", "at": time.time() - 6 * 60, "reauthenticated": True}
    ]
    session.save()
    response = client.get(reverse("keys_service", args=["smtp2go"]))
    assert response.status_code == 200
    community.set_rule(key=WINDOW_KEY, value="5", citation="R", actor=b1)
    response = client.get(reverse("keys_service", args=["smtp2go"]))
    assert response.status_code == 302 and "reauthenticate" in response["Location"]


@pytest.mark.parametrize("value", ["0", "31", "999"])
def test_the_limits_are_enforced(value, b1):
    with pytest.raises(community.CommunityError):
        community.set_rule(key=WINDOW_KEY, value=value, citation="R", actor=b1)
    for ok in ("1", "30"):
        community.set_rule(key=WINDOW_KEY, value=ok, citation="R", actor=SYSTEM)


def test_a_stored_value_out_of_range_is_held_to_the_limits(b1):
    from community.models import GoverningRule

    GoverningRule.objects.create(key=WINDOW_KEY, value="120", citation="R")
    assert fresh_mfa.window_seconds() == 30 * 60
    GoverningRule.objects.filter(key=WINDOW_KEY).update(value="0")
    assert fresh_mfa.window_seconds() == 60


def test_the_window_is_read_once_per_request(b1, django_assert_max_num_queries):
    request = fresh(b1)
    fresh_mfa.window_seconds(request)
    with django_assert_max_num_queries(0):
        for _ in range(5):
            fresh_mfa.window_seconds(request)


def test_the_window_is_on_settings_and_the_setup_step(client, b1):
    client.force_login(b1)
    assert WINDOW_KEY in client.get(reverse("community_settings")).content.decode()
    page = client.get(reverse("setup_step", args=["security"])).content.decode()
    assert "Minutes a passkey or app check stays valid" in page


# --- Upgrading keeps the behaviour an install had (BUG-012) --------------------------------


def _upgrade_step():
    import importlib

    from django.apps import apps

    module = importlib.import_module("core.migrations.0023_security_level_existing_installs")
    module.keep_existing_installs_at_high(apps, None)


def test_a_fresh_install_starts_at_medium():
    from django.contrib.auth import get_user_model

    from community.models import Lot

    assert not get_user_model().objects.exists() and not Lot._base_manager.exists()
    _upgrade_step()
    assert not SecurityLevelChange.objects.exists()
    assert security_level.current() == security_level.MEDIUM


def test_an_existing_install_upgrading_keeps_high():
    make_member(board=True)
    assert not SecurityLevelChange.objects.exists()
    _upgrade_step()
    row = SecurityLevelChange.objects.get()
    assert (row.level, row.previous, row.by_id) == ("high", "", None)
    assert security_level.current() == security_level.HIGH
    assert rule("invoice.dual_approval_cents") == 50_000  # the pre-D111 threshold
    _upgrade_step()  # never twice
    assert SecurityLevelChange.objects.count() == 1


def test_an_install_that_already_chose_a_level_keeps_it():
    make_member(board=True)
    security_level.set_initial(security_level.LOW)
    _upgrade_step()
    assert security_level.current() == security_level.LOW
    assert SecurityLevelChange.objects.count() == 1
