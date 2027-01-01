"""Assisted reset after losing every authenticator (decision D5)."""

import re
from datetime import timedelta
from unittest import mock

import pytest
from allauth.mfa.models import Authenticator
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from accounts import mfa_reset
from accounts.models import MfaReset, VerificationMethod
from accounts.tests.helpers import PASSWORD
from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _rules_before_0870(monkeypatch):
    """These tests walk the two-person path; the owner's starting values
    (D181 addendum) are tested in core/tests/test_approval_rules_start.py."""
    from core.tests.approval_before import before_0870

    before_0870(monkeypatch, "accounts.mfa_reset")


PHONE = VerificationMethod.PHONE_KNOWN_NUMBER


@pytest.fixture
def board_a():
    return make_member(board=True)


@pytest.fixture
def board_b():
    return make_member(board=True)


@pytest.fixture
def owner():
    user = make_member(lots=[LotFactory()])
    user.set_password(PASSWORD)
    user.save()
    return user


@pytest.fixture(autouse=True)
def _no_notices():
    with mock.patch("community.tasks.notify_board.defer"):
        yield


def approved_reset(owner, board_a, board_b):
    reset = mfa_reset.start_reset(subject=owner, verification_method=PHONE, actor=board_a)
    return reset, mfa_reset.approve_reset(reset, actor=board_b)


def test_two_board_members_reset_and_the_code_is_never_stored(owner, board_a, board_b):
    reset, code = approved_reset(owner, board_a, board_b)
    assert re.fullmatch(r"[A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4}", code)
    reset.refresh_from_db()
    assert code.replace("-", "") not in reset.code_hash
    assert not Authenticator.objects.filter(user=owner).exists()
    started = AuditEvent.objects.get(action="mfa_reset.started")
    assert started.metadata == {"user_id": owner.pk, "verification_method": PHONE}
    assert AuditEvent.objects.filter(action="mfa_reset.approved", actor=board_b).exists()


def test_the_starter_cannot_approve(owner, board_a):
    reset = mfa_reset.start_reset(subject=owner, verification_method=PHONE, actor=board_a)
    with pytest.raises(mfa_reset.MfaResetError, match="different board member"):
        mfa_reset.approve_reset(reset, actor=board_a)


def test_board_member_cannot_reset_or_approve_their_own_account(board_a, board_b):
    with pytest.raises(mfa_reset.MfaResetError):
        mfa_reset.start_reset(subject=board_a, verification_method=PHONE, actor=board_a)
    reset = mfa_reset.start_reset(subject=board_b, verification_method=PHONE, actor=board_a)
    with pytest.raises(mfa_reset.MfaResetError, match="own account"):
        mfa_reset.approve_reset(reset, actor=board_b)


@pytest.mark.parametrize("roles", [[Role.SYSADMIN], [Role.AUDITOR]])
def test_only_board_members_take_part(owner, board_a, roles):
    outsider = make_member(roles=roles)
    with pytest.raises(PermissionDenied):
        mfa_reset.start_reset(subject=owner, verification_method=PHONE, actor=outsider)
    reset = mfa_reset.start_reset(subject=owner, verification_method=PHONE, actor=board_a)
    with pytest.raises(PermissionDenied):
        mfa_reset.approve_reset(reset, actor=outsider)


def test_approval_signs_the_user_out_everywhere(client, owner, board_a, board_b):
    client.force_login(owner)
    assert client.get(reverse("home")).status_code == 200
    approved_reset(owner, board_a, board_b)
    response = client.get(reverse("home"))
    assert "_auth_user_id" not in client.session
    assert response.status_code == 200 and b"Sign in" in response.content


def test_after_reset_only_the_code_page_works_until_the_code_is_entered(
    client, owner, board_a, board_b
):
    _, code = approved_reset(owner, board_a, board_b)
    # Password alone now signs in (no authenticators left)...
    client.post(reverse("account_login"), {"login": owner.email, "password": PASSWORD})
    # ...but every page, including MFA enrollment, sends them to the code page.
    for name in ("home", "mfa_index", "mfa_activate_totp"):
        assert client.get(reverse(name))["Location"] == reverse("enroll_with_code")
    response = client.post(reverse("enroll_with_code"), {"code": code.lower()})
    assert response["Location"] == reverse("mfa_index")
    assert client.get(reverse("mfa_index")).status_code == 200
    assert client.get(reverse("home"))["Location"] == reverse("mfa_index")  # enroll next
    assert AuditEvent.objects.filter(action="mfa_reset.code_redeemed", actor=owner).exists()


def test_five_wrong_codes_lock_the_reset(client, owner, board_a, board_b):
    reset, code = approved_reset(owner, board_a, board_b)
    owner.refresh_from_db()  # approval bumped session_generation
    client.force_login(owner)
    for _ in range(5):
        client.post(reverse("enroll_with_code"), {"code": "AAAA-AAAA-AAAA"})
    reset.refresh_from_db()
    assert reset.status == "code_locked"
    response = client.post(reverse("enroll_with_code"), {"code": code})
    assert b"no longer be used" in response.content
    assert client.get(reverse("mfa_index"))["Location"] == reverse("enroll_with_code")


def test_expired_code_cannot_be_used(client, owner, board_a, board_b):
    reset, code = approved_reset(owner, board_a, board_b)
    MfaReset.objects.unscoped("test").filter(pk=reset.pk).update(
        code_expires_at=timezone.now() - timedelta(minutes=1)
    )
    owner.refresh_from_db()  # approval bumped session_generation
    client.force_login(owner)
    assert not mfa_reset.redeem_code(user=owner, code=code)
    assert b"no longer be used" in client.get(reverse("enroll_with_code")).content


def test_a_used_replacement_never_brings_back_an_older_locked_code(client, owner, board_a, board_b):
    """CodeRabbit sweep (signin-security F010): after a locked code, the board approves a
    new reset; once its code is used the older one never blocks the account again."""
    old, _old_code = approved_reset(owner, board_a, board_b)
    MfaReset.objects.unscoped("test").filter(pk=old.pk).update(
        code_expires_at=timezone.now() - timedelta(minutes=1)
    )
    new, code = approved_reset(owner, board_a, board_b)
    assert mfa_reset.open_reset_for(owner).pk == new.pk
    assert mfa_reset.redeem_code(user=owner, code=code)
    assert mfa_reset.open_reset_for(owner) is None


def test_pending_reset_can_be_cancelled_and_changes_nothing(owner, board_a, board_b):
    reset = mfa_reset.start_reset(subject=owner, verification_method=PHONE, actor=board_a)
    mfa_reset.cancel_reset(reset, actor=board_b)
    assert Authenticator.objects.filter(user=owner).exists()
    with pytest.raises(mfa_reset.MfaResetError):
        mfa_reset.approve_reset(reset, actor=board_b)


def test_identity_check_method_is_required(owner, board_a):
    with pytest.raises(mfa_reset.MfaResetError):
        mfa_reset.start_reset(subject=owner, verification_method="vibes", actor=board_a)


# --- D177 addendum (owner 2026-12-08, "Allow, tell the person") ----------------------------


def _told(django_capture_on_commit_callbacks, fn):
    from django.core import mail

    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        result = fn()
    return result, [m for m in mail.outbox if "sign-in was reset" in m.subject]


def test_the_person_is_told_at_once_without_the_code(
    owner, board_a, board_b, django_capture_on_commit_callbacks
):
    (_reset, code), sent = _told(
        django_capture_on_commit_callbacks, lambda: approved_reset(owner, board_a, board_b)
    )
    assert len(sent) == 1 and sent[0].to == [owner.email]  # the subject only
    message = sent[0]
    texts = [message.body] + [alt[0] for alt in getattr(message, "alternatives", [])]
    for text in texts:
        assert code not in text and code.replace("-", "") not in text
        assert "/mfa-reset" not in text and "enroll" not in text.lower()
    assert "reset by the board" in message.body and "right away" in message.body
    event = AuditEvent.objects.get(action="mfa_reset.subject_told")
    assert event.metadata == {"user_id": owner.pk}


def test_the_notice_never_names_the_approver(
    owner, board_a, board_b, django_capture_on_commit_callbacks
):
    from community.models import Person
    from core.scoping import system_access

    _, sent = _told(
        django_capture_on_commit_callbacks, lambda: approved_reset(owner, board_a, board_b)
    )
    with system_access("t"):
        names = [Person.objects.get(user=u).display_name for u in (board_a, board_b)]
    for name in names:
        assert name not in sent[0].body


def test_a_sole_member_approval_tells_the_person_too(
    owner, board_a, django_capture_on_commit_callbacks
):
    import time
    from types import SimpleNamespace

    from core import fresh_mfa

    request = SimpleNamespace(
        user=board_a,
        method="POST",
        session={
            fresh_mfa.SESSION_KEY: [
                {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
            ]
        },
        META={},
        path="/",
    )
    reset = mfa_reset.start_reset(subject=owner, verification_method=PHONE, actor=board_a)
    _, sent = _told(
        django_capture_on_commit_callbacks,
        lambda: mfa_reset.approve_reset(reset, actor=board_a, request=request),
    )
    assert len(sent) == 1 and sent[0].to == [owner.email]


def test_the_notice_reads_nothing_like_phishing(owner):
    from accounts.invite_email import PHISHING_WORDS

    body = mfa_reset.subject_message(owner).body.lower()
    subject = mfa_reset.subject_message(owner).subject.lower()
    for word in PHISHING_WORDS:
        assert word not in body and word not in subject, word


# --- Someone in one's own household (own matters, D65) -------------------------------------


@pytest.fixture
def couple():
    """A board member and the joint owner of their home."""
    home = LotFactory()
    return make_member(board=True, lots=[home]), make_member(lots=[home])


def _refusals(actor):
    return AuditEvent.objects.filter(action="policy.own_matter_refused", actor_id=actor.pk).count()


def test_nobody_starts_a_reset_in_their_own_household(couple, board_a):
    member, partner = couple
    with pytest.raises(mfa_reset.MfaResetError, match="your own household"):
        mfa_reset.start_reset(subject=partner, verification_method=PHONE, actor=member)
    assert not MfaReset.objects.unscoped("t").exists() and _refusals(member) == 1
    mfa_reset.start_reset(subject=partner, verification_method=PHONE, actor=board_a)


def test_nobody_approves_a_reset_in_their_own_household(couple, board_a, board_b):
    """Whoever approves is shown the code that lets a new passkey in."""
    member, partner = couple
    reset = mfa_reset.start_reset(subject=partner, verification_method=PHONE, actor=board_a)
    with pytest.raises(mfa_reset.MfaResetError, match="your own household"):
        mfa_reset.approve_reset(reset, actor=member)
    reset.refresh_from_db()
    assert reset.status == "awaiting_approval" and _refusals(member) == 1
    assert Authenticator.objects.filter(user=partner).exists()
    assert mfa_reset.approve_reset(reset, actor=board_b)


def test_the_sole_board_member_resets_their_own_household_on_record(couple):
    """D177, with the request handed to the step (nothing bound it before)."""
    from core.models import SoloApproval
    from core.tests.test_sole_board import fresh, stale

    member, partner = couple
    how = {"subject": partner, "verification_method": PHONE, "actor": member}
    with pytest.raises(mfa_reset.MfaResetError):
        mfa_reset.start_reset(**how, request=stale(member))
    assert mfa_reset.start_reset(**how, request=fresh(member)).started_by == member
    assert SoloApproval.objects.exists()


def test_the_pages_offer_no_reset_in_ones_own_household(client, couple, board_a, board_b):
    from core import decisions
    from core.my_items import items_for

    member, partner = couple
    reset = mfa_reset.start_reset(subject=partner, verification_method=PHONE, actor=board_a)

    def offered(user):
        return [i for i in items_for(user) if i.decision == ("mfa_reset", reset.pk)]

    assert not offered(member) and offered(board_b)
    assert "in your household" in str(decisions.recused(member))
    url = reverse("person_detail", args=[partner.person.pk])
    for user, shown in ((member, False), (board_b, True)):
        client.force_login(user)
        assert ("Start a sign-in reset" in client.get(url).content.decode()) is shown


def test_ones_own_proposal_for_someone_who_moved_in_can_only_be_cancelled(
    couple, board_b, monkeypatch
):
    """Started before they shared a home: the button to finish it alone is gone too."""
    from core import approval_rules, decisions

    member, partner = couple
    reset = mfa_reset.start_reset(subject=partner, verification_method=PHONE, actor=board_b)
    MfaReset.objects.unscoped("t").filter(pk=reset.pk).update(started_by=member)
    other = mfa_reset.start_reset(
        subject=make_member(lots=[LotFactory()]), verification_method=PHONE, actor=member
    )
    monkeypatch.setattr(approval_rules, "starter_could_finish", lambda *a, **k: True)

    def row(pk):
        cancel = reverse("reset_decide", args=[pk, "cancel"])
        return next(r for r in decisions.own_proposals(member) if r["url"] == cancel)

    assert "finish_url" not in row(reset.pk) and "finish_url" in row(other.pk)


@pytest.mark.parametrize("command", ["breakglass_signin_link", "breakglass_enrollment_code"])
def test_a_household_member_on_the_board_does_not_count_as_able_to_reset(command):
    """They may not reset this login, so the board can't: the emergency command goes ahead."""
    from django.core.management import CommandError, call_command

    home = LotFactory()
    subject = make_member(board=True, roles=[Role.SYSADMIN], lots=[home])
    make_member(board=True, lots=[home])
    make_member(board=True)
    suspended = make_member(board=True)  # can't sign in, so can't reset anyone either
    suspended.is_active = False
    suspended.save(update_fields=["is_active"])
    who = {"email": subject.email}
    if command == "breakglass_enrollment_code":
        Authenticator.objects.filter(user=subject).delete()
        who = {"user": subject.pk}

    def run():
        call_command(command, **who, actor=subject.email, reason="lost the only passkey I had")

    run()
    make_member(board=True)
    with pytest.raises(CommandError, match="assisted reset"):
        run()
