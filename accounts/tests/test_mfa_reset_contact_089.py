"""D193 (owner 2026-12-09, "Put it in the rules matrix. Start with accepting
the risk."): an assisted sign-in reset approved by a board member who changed
that person's email or contact details within the row's window (default 7
days). Starting value: one board member at every level (recorded as done
alone, the board and the person told); "a different board member" refuses.
Read from the audit trail (ids only). Fictional data; the window's edges are
set by moving the clock from a fixed point."""

from __future__ import annotations

import datetime
import time
from types import SimpleNamespace

import pytest
import time_machine
from django.core import mail
from django.urls import reverse

from accounts import mfa_reset
from accounts.models import VerificationMethod
from audit.models import AuditEvent
from community import services as community
from community.models import ContactMethodKind
from community.tests.factories import make_member
from core import approval_rules as ar
from core import fresh_mfa, security_level
from core.models import ApprovalRuleUse

pytestmark = pytest.mark.django_db
KEY = "accounts.mfa_reset_contact"
T0 = datetime.datetime(2026, 11, 18, 15, 0, tzinfo=datetime.UTC)


def fresh(user):
    return SimpleNamespace(
        user=user,
        session={
            fresh_mfa.SESSION_KEY: [
                {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
            ]
        },
        META={},
        headers={},
    )


def _level(level):
    if security_level.current() != level:
        security_level.set_initial(level)
    ar.forget()


@pytest.fixture
def w():
    _level(ar.MEDIUM)  # the reset's own row lets its starter approve (one board member)
    return {
        "b1": make_member(board=True),
        "b2": make_member(board=True),
        "owner": make_member(email="owner089@example.com"),
    }


def _add_email(w, by):
    community.add_contact_method(
        w["owner"].person,
        kind=ContactMethodKind.EMAIL,
        value="new089@example.com",
        actor=w[by],
        request=fresh(w[by]),
    )


def _reset(w, by="b1"):
    return mfa_reset.start_reset(
        subject=w["owner"],
        verification_method=VerificationMethod.IN_PERSON,
        actor=w[by],
        request=fresh(w[by]),
    )


def _uses():
    return ApprovalRuleUse.objects.filter(key=KEY)


# --- The registry row ----------------------------------------------------------------------------


@pytest.mark.parametrize("level", ar.LEVELS)
def test_the_row_starts_at_one_board_member_and_7_days_at_every_level(level):
    _level(level)
    e = ar.REGISTRY[KEY]
    assert e.area == ar.A_ACCOUNTS and e.guards.endswith(".") and e.decision == "D193"
    assert e.allowed == (ar.ONE, ar.OTHER)
    assert ar.value(KEY, ar.APPROVERS) == ar.ONE  # High included: the risk accepted
    assert ar.window_days(KEY) == 7
    assert ar.APPROVERS in e.started


def test_the_window_is_validated_and_a_shorter_one_is_a_loosening():
    assert ar.clean(KEY, ar.WINDOW, "14") == 14
    assert ar.clean(KEY, ar.WINDOW, "0") == 0
    for bad in ("-1", "91", "soon"):
        with pytest.raises(ar.ApprovalRuleError):
            ar.clean(KEY, ar.WINDOW, bad)
    assert ar.loosens(KEY, ar.WINDOW, 3) and not ar.loosens(KEY, ar.WINDOW, 30)
    assert ar.loosens(KEY, ar.APPROVERS, ar.ONE) is False
    assert not ar.loosens(KEY, ar.APPROVERS, ar.OTHER)
    assert ar.show_value(ar.REGISTRY[KEY], ar.WINDOW, 7) == "7 days"
    assert ar.show_value(ar.REGISTRY[KEY], ar.WINDOW, 0) == "off (never applies)"


def test_the_row_is_on_the_page_and_tightened_there(client, w):
    client.force_login(w["b1"])
    page = client.get(reverse("approval_rules")).content.decode()
    assert f'data-key="{KEY}"' in page and f"s__{KEY}__window_days" in page
    response = client.post(
        reverse("approval_rules"),
        {"key": KEY, f"s__{KEY}__approvers": ar.OTHER, f"s__{KEY}__window_days": "14"},
    )
    assert response.status_code == 302
    ar.forget()
    assert ar.value(KEY, ar.APPROVERS) == ar.OTHER and ar.window_days(KEY) == 14


def test_owners_cannot_open_or_change_the_rules(client, w):
    client.force_login(w["owner"])
    assert client.get(reverse("approval_rules")).status_code in (403, 404)
    client.post(reverse("approval_rules"), {"key": KEY, f"s__{KEY}__approvers": ar.ONE})
    assert ar.value(KEY, ar.APPROVERS) == ar.ONE and not ar.recorded(KEY, ar.APPROVERS)


# --- The site: mfa_reset.approve_reset ---------------------------------------------------------


def test_the_starting_value_lets_it_through_recorded_and_everyone_told(
    w, django_capture_on_commit_callbacks
):
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        _add_email(w, "b1")
    assert any("contact details were changed" in m.subject for m in mail.outbox)
    reset = _reset(w)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        assert mfa_reset.approve_reset(reset, actor=w["b1"], request=fresh(w["b1"]))
    use = _uses().get()
    assert use.basis == "rule" and use.by == w["b1"] and use.action == "mfa_reset.approve"
    # The person hears of the reset, and the board that one person did it.
    assert any(m.to == ["owner089@example.com"] and "reset" in m.subject for m in mail.outbox)
    assert any("Done by one person" in m.subject for m in mail.outbox)
    event = AuditEvent.objects.filter(action="approval_rules.completed_alone").latest("id")
    assert event.metadata["key"] == KEY and event.metadata["basis"] == "rule"
    # No personal data in the audit of either step.
    for e in AuditEvent.objects.filter(
        action__in=(
            "contact.staff_change_notice",
            "approval_rules.completed_alone",
            "mfa_reset.approved",
        )
    ):
        assert "@" not in str(e.metadata) and "089" not in str(e.metadata)


def test_a_different_board_member_setting_refuses_and_another_approves(w):
    ar._record(KEY, ar.APPROVERS, ar.OTHER, actor=None, how="test")
    _add_email(w, "b1")
    reset = _reset(w)
    with pytest.raises(mfa_reset.MfaResetError, match="a different board member must approve"):
        mfa_reset.approve_reset(reset, actor=w["b1"], request=fresh(w["b1"]))
    assert not _uses().exists()
    assert mfa_reset.approve_reset(reset, actor=w["b2"], request=fresh(w["b2"]))
    assert not _uses().exists()  # b2 changed nothing: no use of this row


def test_the_approver_who_changed_it_is_refused_even_if_someone_else_started(w):
    ar._record(KEY, ar.APPROVERS, ar.OTHER, actor=None, how="test")
    _add_email(w, "b2")
    reset = _reset(w, by="b1")
    with pytest.raises(mfa_reset.MfaResetError, match="contact details"):
        mfa_reset.approve_reset(reset, actor=w["b2"], request=fresh(w["b2"]))


def test_a_change_by_a_different_board_member_does_not_trigger_it(w):
    ar._record(KEY, ar.APPROVERS, ar.OTHER, actor=None, how="test")
    _add_email(w, "b2")
    reset = _reset(w, by="b1")
    assert not mfa_reset.changed_contact_recently(w["b1"], w["owner"])
    assert mfa_reset.approve_reset(reset, actor=w["b1"], request=fresh(w["b1"]))
    assert not _uses().exists()


@pytest.mark.parametrize(
    ("after", "applies"),
    [
        (datetime.timedelta(days=6, hours=23), True),
        (datetime.timedelta(days=7, hours=1), False),
    ],
)
def test_the_window_edges(w, after, applies):
    ar._record(KEY, ar.APPROVERS, ar.OTHER, actor=None, how="test")
    with time_machine.travel(T0, tick=False):
        _add_email(w, "b1")
    with time_machine.travel(T0 + after, tick=False):
        assert mfa_reset.changed_contact_recently(w["b1"], w["owner"]) is applies
        reset = _reset(w)
        if applies:
            with pytest.raises(mfa_reset.MfaResetError, match="last 7 days"):
                mfa_reset.approve_reset(reset, actor=w["b1"], request=fresh(w["b1"]))
        else:
            assert mfa_reset.approve_reset(reset, actor=w["b1"], request=fresh(w["b1"]))


def test_a_window_of_zero_days_never_applies(w):
    ar._record(KEY, ar.APPROVERS, ar.OTHER, actor=None, how="test")
    ar._record(KEY, ar.WINDOW, 0, actor=None, how="test")
    _add_email(w, "b1")
    assert not mfa_reset.changed_contact_recently(w["b1"], w["owner"])


def test_a_name_change_is_not_a_contact_change(w):
    ar._record(KEY, ar.APPROVERS, ar.OTHER, actor=None, how="test")
    AuditEvent.objects.create(
        action="contact.staff_change_notice",
        actor_type="user",
        actor=w["b1"],
        metadata={"person_id": w["owner"].person.pk, "kind": "name", "change": "changed"},
    )
    assert not mfa_reset.changed_contact_recently(w["b1"], w["owner"])


def test_at_high_the_resets_own_row_still_refuses_the_starter_first(w):
    _level(ar.HIGH)
    _add_email(w, "b1")
    reset = _reset(w)
    with pytest.raises(mfa_reset.MfaResetError, match="different board member"):
        mfa_reset.approve_reset(reset, actor=w["b1"], request=fresh(w["b1"]))
    assert not _uses().exists()


def test_the_sole_board_member_falls_back_alone_recorded(django_capture_on_commit_callbacks):
    """Reviewer Q4 (2026-12-10): set to "a different board member", the board's
    only member (D177) finishes alone with a fresh check, recorded as done
    alone as the sole board member, as other two-person rows do."""
    from core import sole_board
    from core.models import SoloApproval

    _level(ar.MEDIUM)
    sole = make_member(board=True)
    w = {"b1": sole, "owner": make_member(email="owner089b@example.com")}
    ar._record(KEY, ar.APPROVERS, ar.OTHER, actor=None, how="test")
    _add_email(w, "b1")
    reset = _reset(w)
    with django_capture_on_commit_callbacks(execute=True):
        assert mfa_reset.approve_reset(reset, actor=sole, request=fresh(sole))
    assert SoloApproval.objects.filter(basis=sole_board.BASIS).exists()
