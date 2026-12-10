"""C-7 (0.89.0 security review, D193 addendum): a board member who approved a
person's sign-in reset may not change that person's email, phone or mailing
address while the reset code is still usable (not redeemed, canceled, locked
or expired). Another board member may; the approver may again once the code is
used or has expired. Refused with the reason, audited with ids only.
Fictional data only."""

from __future__ import annotations

import datetime

import pytest
import time_machine
from django.utils import timezone

from accounts import mfa_reset
from accounts.models import MfaReset, VerificationMethod
from accounts.tests.test_mfa_reset_contact_089 import _level, fresh
from audit.models import AuditEvent
from community import services as community
from community.models import ContactMethod, ContactMethodKind
from community.tests.factories import make_member
from core import approval_rules as ar
from core.scoping import system_access

pytestmark = pytest.mark.django_db


@pytest.fixture
def w():
    _level(ar.MEDIUM)  # the reset's own row lets its starter approve (one board member)
    return {
        "b1": make_member(board=True),
        "b2": make_member(board=True),
        "owner": make_member(email="owner090@example.com"),
        "other": make_member(email="other090@example.com"),
    }


def _approved_by(w, who="b1", subject="owner"):
    reset = mfa_reset.start_reset(
        subject=w[subject],
        verification_method=VerificationMethod.IN_PERSON,
        actor=w[who],
        request=fresh(w[who]),
    )
    assert mfa_reset.approve_reset(reset, actor=w[who], request=fresh(w[who]))
    reset.refresh_from_db()
    return reset


def _add_email(w, by, subject="owner", value="new090@example.com"):
    return community.add_contact_method(
        w[subject].person,
        kind=ContactMethodKind.EMAIL,
        value=value,
        actor=w[by],
        request=fresh(w[by]),
    )


def _address(w, by):
    return community.record_mailing_address(
        w["owner"].person,
        street="1 Elsewhere Road",
        city="Media",
        state="PA",
        zip_code="19063",
        actor=w[by],
        request=fresh(w[by]),
    )


def _refusals():
    return AuditEvent.objects.filter(
        action="contact.staff_change_refused", metadata__reason="own_reset_pending"
    )


def test_the_approver_is_refused_every_contact_change_with_the_reason(w):
    with system_access("test"):
        phone = ContactMethod.objects.create(
            person=w["owner"].person, kind=ContactMethodKind.PHONE, value="610-555-0190"
        )
    _approved_by(w)
    with pytest.raises(community.CommunityError, match="You approved a sign-in reset"):
        _add_email(w, "b1")
    with pytest.raises(community.CommunityError, match="You approved a sign-in reset"):
        community.remove_contact_method(phone, actor=w["b1"], request=fresh(w["b1"]))
    with pytest.raises(community.CommunityError, match="Another board member makes this change"):
        _address(w, "b1")
    assert _refusals().count() == 3
    for event in _refusals():
        assert event.actor_id == w["b1"].pk
        assert event.metadata == {"person_id": w["owner"].person.pk, "reason": "own_reset_pending"}
    with system_access("test"):
        assert ContactMethod.objects.filter(person=w["owner"].person).count() == 1


def test_another_board_member_may_change_them(w):
    _approved_by(w)
    _add_email(w, "b2")
    _address(w, "b2")
    assert not _refusals().exists()


def test_the_approver_may_change_someone_else_and_their_own_details(w):
    _approved_by(w)
    _add_email(w, "b1", subject="other", value="second090@example.com")
    # Their own record is not a staff change at all.
    _add_email(w, "b1", subject="b1", value="mine090@example.com")
    assert not _refusals().exists()


def test_once_the_code_is_used_canceled_or_locked_the_approver_may_again(w):
    reset = _approved_by(w)
    for field, value in (
        ("code_used_at", timezone.now()),
        ("failed_attempts", MfaReset.MAX_CODE_ATTEMPTS),
        ("cancelled_at", timezone.now()),
    ):
        with system_access("test"):
            MfaReset.objects.filter(pk=reset.pk).update(**{field: value})
        assert not mfa_reset.approved_reset_pending(w["b1"], w["owner"].pk), field
        with system_access("test"):
            MfaReset.objects.filter(pk=reset.pk).update(
                code_used_at=None, failed_attempts=0, cancelled_at=None
            )
    assert mfa_reset.approved_reset_pending(w["b1"], w["owner"].pk)
    _add_email(w, "b2")  # unaffected throughout


def test_after_the_code_expires_the_approver_may_change_them(w):
    reset = _approved_by(w)
    later = reset.code_expires_at + datetime.timedelta(minutes=1)
    with time_machine.travel(later, tick=False):
        assert not mfa_reset.approved_reset_pending(w["b1"], w["owner"].pk)
        _add_email(w, "b1")
    assert not _refusals().exists()


def test_a_reset_waiting_for_approval_does_not_block_its_starter(w):
    mfa_reset.start_reset(
        subject=w["owner"],
        verification_method=VerificationMethod.IN_PERSON,
        actor=w["b1"],
        request=fresh(w["b1"]),
    )
    assert not mfa_reset.approved_reset_pending(w["b1"], w["owner"].pk)
    _add_email(w, "b1")
