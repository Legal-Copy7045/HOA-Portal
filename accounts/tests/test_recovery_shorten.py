"""Two board members shorten an account recovery's wait (D104)."""

import datetime
import time

import pytest
from django.contrib.sessions.backends.db import SessionStore
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from accounts import recovery
from accounts import recovery_shorten as shorten
from accounts.models import (
    AccountRecovery,
    IdentityCheck,
    RecoveryCancelledBy,
    RecoveryShortening,
    RecoveryShorteningDecision,
)
from audit.actions import ACTIONS
from audit.models import AuditEvent
from community import services as community
from community.models import Account, ContactKind, GoverningRule, Person, Role
from community.tests.factories import LotFactory, make_member
from core import my_items
from core.append_only import AppendOnlyError
from core.policy import SYSTEM, roles_for
from core.scoping import system_access
from core.workflow import strip

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _rules_before_0870(monkeypatch):
    """These tests walk the two-person path; the owner's starting values
    (D181 addendum) are tested in core/tests/test_approval_rules_start.py."""
    from core.tests.approval_before import before_0870

    before_0870(monkeypatch, "accounts.recovery_shorten")


@pytest.fixture(autouse=True)
def _at_high_security_level(high_security_level):
    """These tests describe the High security level's rules (D111): built
    before the level existed, they keep its two-person and 5-minute rules."""


NOTE = "Met at the clubhouse; photo on the license matched"
REASON = "Locked out before the annual meeting vote"


def _owner(email="owner@example.com"):
    return make_member(lots=[LotFactory()], email=email)


def _recovery(user, hours_left=47) -> AccountRecovery:
    now = timezone.now()
    return AccountRecovery.objects.create(
        subject=user,
        started_at=now - datetime.timedelta(hours=48 - hours_left),
        wait_hours=48,
        lock_hours=48,
        ready_at=now + datetime.timedelta(hours=hours_left),
        expires_at=now + datetime.timedelta(hours=hours_left) + recovery.FINISH_WITHIN,
    )


def _methods(fresh=True):
    at = time.time() - (0 if fresh else 600)
    return [{"method": "mfa", "type": "totp", "at": at}]


def _req(user, fresh=True):
    request = RequestFactory().post("/")
    request.user = user
    request.session = SessionStore()
    request.session["account_authentication_methods"] = _methods(fresh)
    return request


def _fresh_client(client, user, fresh=True):
    client.force_login(user)
    session = client.session
    session["account_authentication_methods_user"] = str(user.pk)
    session["account_authentication_methods"] = _methods(fresh)
    session.save()
    return client


def _propose(row, actor, **kwargs):
    args = {
        "reason": REASON,
        "identity_check": IdentityCheck.IN_PERSON,
        "identity_note": NOTE,
    }
    args.update(kwargs)
    return shorten.propose(row, actor=actor, request=_req(actor), **args)


@pytest.fixture
def world():
    owner = _owner()
    return {
        "owner": owner,
        "row": _recovery(owner),
        "a": make_member(board=True, email="board-a@example.com"),
        "b": make_member(board=True, email="board-b@example.com"),
        "c": make_member(board=True, email="board-c@example.com"),
    }


# --- The path ---------------------------------------------------------------------------


def test_two_board_members_shorten_the_wait_to_the_minimum(world):
    row = world["row"]
    proposal = _propose(row, world["a"])
    row.refresh_from_db()
    assert row.status == "waiting" and not row.shortened  # nothing changes yet
    before = timezone.now()
    shorten.decide(proposal, actor=world["b"], decision="approve", request=_req(world["b"]))
    row.refresh_from_db()
    assert row.shortened and row.status == "waiting"
    delta = row.effective_ready_at - before
    assert datetime.timedelta(hours=2) <= delta < datetime.timedelta(hours=2, minutes=1)
    # The original wait stays on the row; the decision is the record.
    assert row.ready_at > row.effective_ready_at
    decision = RecoveryShorteningDecision.objects.unscoped("t").get(shortening=proposal)
    assert decision.decision == "approved" and decision.min_hours == 2
    assert decision.ready_at == row.shortened_ready_at


def test_after_the_short_wait_the_person_finishes_as_usual(world):
    row = world["row"]
    proposal = _propose(row, world["a"])
    shorten.decide(proposal, actor=world["b"], decision="approve", request=_req(world["b"]))
    now = timezone.now()
    AccountRecovery.objects.unscoped("t").filter(pk=row.pk).update(
        started_at=now - datetime.timedelta(hours=3),
        shortened_ready_at=now - datetime.timedelta(minutes=1),
    )
    row.refresh_from_db()
    assert row.status == "ready"
    mail.outbox = []
    assert recovery.send_link(world["owner"].pk) == "sent_finish"


def test_the_person_can_still_cancel_after_approval(world):
    row = world["row"]
    proposal = _propose(row, world["a"])
    shorten.decide(proposal, actor=world["b"], decision="approve", request=_req(world["b"]))
    row.refresh_from_db()
    recovery.cancel(row, actor=world["owner"], by=RecoveryCancelledBy.PERSON)
    row.refresh_from_db()
    assert row.status == "cancelled"


def test_signing_in_with_the_old_passkey_still_cancels(world):
    row = world["row"]
    proposal = _propose(row, world["a"])
    shorten.decide(proposal, actor=world["b"], decision="approve", request=_req(world["b"]))
    recovery.cancel_on_sign_in(world["owner"])
    row.refresh_from_db()
    assert row.status == "cancelled"


def test_decline_and_withdraw_keep_the_full_wait(world):
    row = world["row"]
    first = _propose(row, world["a"])
    shorten.decide(first, actor=world["b"], decision="decline", request=_req(world["b"]))
    second = _propose(row, world["c"])
    shorten.decide(second, actor=world["c"], decision="withdraw", request=_req(world["c"]))
    row.refresh_from_db()
    assert not row.shortened
    assert [shorten.status_of(p) for p in shorten.proposals(row)] == ["withdrawn", "declined"]
    with pytest.raises(shorten.ShortenError):
        shorten.decide(first, actor=world["c"], decision="approve", request=_req(world["c"]))


def test_one_open_proposal_and_one_shortening(world):
    row = world["row"]
    proposal = _propose(row, world["a"])
    with pytest.raises(shorten.ShortenError, match="already waiting"):
        _propose(row, world["c"])
    shorten.decide(proposal, actor=world["b"], decision="approve", request=_req(world["b"]))
    with pytest.raises(shorten.ShortenError, match="already shortened"):
        _propose(row, world["c"])


def test_no_shortening_when_less_than_the_minimum_is_left(world):
    row = _recovery(_owner("late@example.com"), hours_left=1)
    with pytest.raises(shorten.ShortenError, match="let it run"):
        _propose(row, world["a"])


def test_proposal_lapses_after_a_day(world):
    row = world["row"]
    proposal = _propose(row, world["a"])
    later = timezone.now() + datetime.timedelta(hours=25)
    from unittest import mock

    with mock.patch("django.utils.timezone.now", return_value=later):
        assert shorten.status_of(proposal) == "lapsed"


def test_not_while_ready_cancelled_or_completed(world):
    row = world["row"]
    recovery.cancel(row, actor=world["owner"], by=RecoveryCancelledBy.PERSON)
    row.refresh_from_db()
    with pytest.raises(shorten.ShortenError, match="not waiting"):
        _propose(row, world["a"])


# --- Who may --------------------------------------------------------------------------


def test_a_single_board_member_cannot_complete_it(world):
    row = world["row"]
    proposal = _propose(row, world["a"])
    with pytest.raises(shorten.ShortenError, match="different board member"):
        shorten.decide(proposal, actor=world["a"], decision="approve", request=_req(world["a"]))
    row.refresh_from_db()
    assert not row.shortened


@pytest.mark.parametrize("who", ["owner", "other_owner", "manager", "sysadmin", "auditor"])
def test_only_board_members_propose_or_approve(world, who):
    actor = {
        "owner": lambda: world["owner"],
        "other_owner": lambda: _owner("other@example.com"),
        "manager": lambda: make_member(roles=[Role.MANAGER], email="mgr@example.com"),
        "sysadmin": lambda: make_member(roles=[Role.SYSADMIN], email="sys@example.com"),
        "auditor": lambda: make_member(roles=[Role.AUDITOR], email="aud@example.com"),
    }[who]()
    with pytest.raises(PermissionDenied):
        _propose(world["row"], actor)
    proposal = _propose(world["row"], world["a"])
    with pytest.raises(PermissionDenied):
        shorten.decide(proposal, actor=actor, decision="approve", request=_req(actor))


def _household_board_member(owner, kind):
    lot_id = next(iter(roles_for(owner).owned_lot_ids))
    with system_access("t"):
        lot = Account.objects.filter(lot_id=lot_id).first().lot
    if kind == "co_owner":
        return make_member(board=True, lots=[lot], email="coowner@example.com")
    member = make_member(board=True, email=f"{kind}@example.com")
    with system_access("t"):
        account = Account.objects.filter(lot_id=lot_id).first()
        person = Person.objects.get(user=member)
    community.add_account_contact(account, person=person, kind=kind, actor=SYSTEM)
    return member


@pytest.mark.parametrize("kind", ["co_owner", ContactKind.AUTHORIZED, ContactKind.TENANT])
def test_nobody_acts_on_a_recovery_in_their_own_household(world, kind):
    member = _household_board_member(world["owner"], kind)
    with pytest.raises(shorten.ShortenError, match="own household"):
        _propose(world["row"], member)
    proposal = _propose(world["row"], world["a"])
    with pytest.raises(shorten.ShortenError, match="own household"):
        shorten.decide(proposal, actor=member, decision="approve", request=_req(member))
    assert AuditEvent.objects.filter(action="policy.own_matter_refused").count() == 2
    assert shorten.decide_refusal(member, proposal)


def test_a_fresh_second_factor_is_required(world):
    row = world["row"]
    a, b = world["a"], world["b"]
    for request in (None, _req(a, fresh=False)):
        with pytest.raises(shorten.ShortenError, match="Confirm it's you"):
            shorten.propose(
                row,
                actor=a,
                request=request,
                reason=REASON,
                identity_check=IdentityCheck.VIDEO_CALL,
                identity_note=NOTE,
            )
    proposal = _propose(row, a)
    with pytest.raises(shorten.ShortenError, match="Confirm it's you"):
        shorten.decide(proposal, actor=b, decision="approve", request=_req(b, fresh=False))
    # A password re-check is not a second factor.
    request = _req(b)
    request.session["account_authentication_methods"] = [
        {"method": "password", "at": time.time(), "reauthenticated": True}
    ]
    with pytest.raises(shorten.ShortenError, match="Confirm it's you"):
        shorten.decide(proposal, actor=b, decision="approve", request=request)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("identity_check", "other"),
        ("identity_note", ""),
        ("reason", ""),
        ("identity_note", "Licence 12345678 matched"),  # us-english: keep (stable test ID)
        ("reason", "Call her at 215-555-0123"),
        ("reason", "x" * 301),
    ],
)
def test_the_check_and_reason_are_required_and_carry_no_numbers(world, field, value):
    with pytest.raises(shorten.ShortenError):
        _propose(world["row"], world["a"], **{field: value})
    assert not RecoveryShortening.objects.unscoped("t").exists()


# --- Notices and audit -------------------------------------------------------------------


def test_every_step_tells_every_address_and_the_other_board_members(
    world, django_capture_on_commit_callbacks
):
    owner = world["owner"]
    with system_access("t"):
        person = Person.objects.get(user=owner)
    person.email = "register@example.com"
    person.save()
    mail.outbox = []
    with django_capture_on_commit_callbacks(execute=True):
        proposal = _propose(world["row"], world["a"])
    to = sorted(m.to[0] for m in mail.outbox)
    assert to == sorted(
        ["owner@example.com", "register@example.com", "board-b@example.com", "board-c@example.com"]
    )
    person_mail = [m for m in mail.outbox if m.to[0] in ("owner@example.com",)]
    assert "If this wasn't you, cancel" in person_mail[0].body
    assert reverse("account_recovery_status") in person_mail[0].body
    assert NOTE not in "".join(m.body for m in mail.outbox)  # the note stays on the page
    mail.outbox = []
    with django_capture_on_commit_callbacks(execute=True):
        shorten.decide(proposal, actor=world["b"], decision="approve", request=_req(world["b"]))
    to = sorted(m.to[0] for m in mail.outbox)
    assert to == sorted(
        ["owner@example.com", "register@example.com", "board-a@example.com", "board-c@example.com"]
    )
    assert any("shortened" in m.subject for m in mail.outbox)
    assert all(m.subject.startswith("[Board]") for m in mail.outbox if "board-" in m.to[0])


def test_audit_has_ids_and_kinds_only(world):
    proposal = _propose(world["row"], world["a"])
    shorten.decide(proposal, actor=world["b"], decision="approve", request=_req(world["b"]))
    events = AuditEvent.objects.filter(action__startswith="account_recovery.short")
    assert {e.action for e in events} == {
        "account_recovery.shorten_proposed",
        "account_recovery.shortened",
    }
    for event in events:
        assert set(event.metadata) <= ACTIONS[event.action].metadata_fields
        text = str(event.metadata)
        assert "@" not in text and REASON not in text and "clubhouse" not in text
    proposed = events.get(action="account_recovery.shorten_proposed")
    assert proposed.metadata["identity_check"] == IdentityCheck.IN_PERSON


def test_decline_and_withdraw_are_audited(world):
    first = _propose(world["row"], world["a"])
    shorten.decide(first, actor=world["b"], decision="decline", request=_req(world["b"]))
    second = _propose(world["row"], world["a"])
    shorten.decide(second, actor=world["a"], decision="withdraw", request=_req(world["a"]))
    actions = set(AuditEvent.objects.values_list("action", flat=True))
    assert {"account_recovery.shorten_declined", "account_recovery.shorten_withdrawn"} <= actions


# --- Append-only and the floor ------------------------------------------------------------


def test_proposals_and_decisions_are_append_only(world):
    proposal = _propose(world["row"], world["a"])
    decision = shorten.decide(
        proposal, actor=world["b"], decision="approve", request=_req(world["b"])
    )
    for obj in (proposal, decision):
        with pytest.raises(AppendOnlyError):
            obj.save()
        with pytest.raises(AppendOnlyError):
            obj.delete()
    from django.db import connection

    with pytest.raises(Exception), transaction.atomic(), connection.cursor() as cursor:  # noqa: B017
        cursor.execute(
            "UPDATE accounts_recoveryshortening SET reason = 'x' WHERE id = %s", [proposal.pk]
        )
    with pytest.raises(Exception), transaction.atomic(), connection.cursor() as cursor:  # noqa: B017
        cursor.execute("DELETE FROM accounts_recoveryshorteningdecision")


def test_the_floor_holds_on_the_setting_on_reading_and_in_the_database(world):
    board = world["a"]
    for value in ("0", "25"):
        with pytest.raises(community.CommunityError):
            community.set_rule(key="recovery.shortened_wait_hours", value=value, actor=board)
    # Shorter is a loosening (D168 addendum): trusted set-up here.
    community.set_rule(key="recovery.shortened_wait_hours", value="6", citation="R-3", actor=SYSTEM)
    assert shorten.shortened_wait_hours() == 6
    GoverningRule.objects.filter(key="recovery.shortened_wait_hours").update(value="0")
    assert shorten.shortened_wait_hours() == 1
    row = world["row"]
    with pytest.raises(IntegrityError), transaction.atomic():
        AccountRecovery.objects.unscoped("t").filter(pk=row.pk).update(
            shortened_ready_at=row.started_at + datetime.timedelta(minutes=30)
        )
    with pytest.raises(IntegrityError), transaction.atomic():
        AccountRecovery.objects.unscoped("t").filter(pk=row.pk).update(
            shortened_ready_at=row.ready_at + datetime.timedelta(minutes=1)
        )


def test_the_setting_is_in_the_account_recovery_group():
    from community.rules import REGISTRY

    spec = REGISTRY["recovery.shortened_wait_hours"]
    assert spec.group == "Account recovery" and spec.minimum == 1 and spec.default == "2"


# --- Pages ------------------------------------------------------------------------------


def test_board_pages_propose_and_approve_with_fresh_checks(client, world):
    row = world["row"]
    board_page = reverse("recovery_board", args=[row.pk])
    _fresh_client(client, world["a"])
    assert b"Propose a shorter wait" in client.get(board_page).content
    url = reverse("recovery_shorten", args=[row.pk])
    assert client.get(url).status_code == 200
    response = client.post(
        url,
        {"identity_check": IdentityCheck.PHONE_ON_FILE, "identity_note": NOTE, "reason": REASON},
    )
    assert response["Location"] == board_page
    proposal = RecoveryShortening.objects.unscoped("t").get()
    decide = reverse("recovery_shorten_decide", args=[row.pk, proposal.pk])
    # The proposer sees Withdraw only.
    assert b"Approve the shorter wait" not in client.get(decide).content
    _fresh_client(client, world["b"])
    titles = [i.title for i in my_items.items_for(world["b"])]
    assert any(t.startswith("Approve or decline a shorter recovery wait") for t in titles)
    assert not any(
        t.startswith("Approve or decline a shorter")
        for t in [i.title for i in my_items.items_for(world["a"])]
    )
    assert b"Approve the shorter wait" in client.get(decide).content
    client.post(decide, {"decision": "approve"})
    row.refresh_from_db()
    assert row.shortened
    page = client.get(board_page).content.decode()
    assert "shortened by two board members" in page


def test_pages_ask_for_a_fresh_check_first(client, world):
    row = world["row"]
    _fresh_client(client, world["a"], fresh=False)
    url = reverse("recovery_shorten", args=[row.pk])
    response = client.get(url)
    assert response.status_code == 302 and "reauthenticate" in response["Location"]
    response = client.post(
        url, {"identity_check": IdentityCheck.IN_PERSON, "identity_note": NOTE, "reason": REASON}
    )
    assert response.status_code == 302 and not RecoveryShortening.objects.unscoped("t").exists()


@pytest.mark.parametrize("who", ["owner", "manager", "sysadmin"])
def test_pages_refuse_non_board(client, world, who):
    actor = {
        "owner": world["owner"],
        "manager": make_member(roles=[Role.MANAGER], email="mgr@example.com"),
        "sysadmin": make_member(roles=[Role.SYSADMIN], email="sys@example.com"),
    }[who]
    proposal = _propose(world["row"], world["a"])
    _fresh_client(client, actor)
    for url in (
        reverse("recovery_shorten", args=[world["row"].pk]),
        reverse("recovery_shorten_decide", args=[world["row"].pk, proposal.pk]),
    ):
        assert client.get(url).status_code == 403
        assert client.post(url, {"decision": "approve"}).status_code == 403
    world["row"].refresh_from_db()
    assert not world["row"].shortened


def test_the_stage_strip_shows_the_shorter_wait(world):
    row = world["row"]
    proposal = _propose(row, world["a"])
    view = strip(row, world["b"])
    assert view.current.label == "Wait shortened by the board"
    assert "second board member" in view.current.detail
    shorten.decide(proposal, actor=world["b"], decision="approve", request=_req(world["b"]))
    row.refresh_from_db()
    view = strip(row, world["b"])
    assert view.current.detail == "Shorter wait approved"
    assert view.next_due == row.effective_ready_at
    plain = strip(_recovery(_owner("plain@example.com")), world["b"])
    assert "Wait shortened by the board" not in [i.label for i in plain.items]


def test_the_owner_status_page_says_the_wait_was_shortened(client, world):
    proposal = _propose(world["row"], world["a"])
    shorten.decide(proposal, actor=world["b"], decision="approve", request=_req(world["b"]))
    client.force_login(world["owner"])
    page = client.get(reverse("account_recovery_status")).content.decode()
    assert "shortened the wait" in page and "Cancel the recovery" in page
    assert NOTE not in page and REASON not in page


@pytest.mark.parametrize("second", [True, False])
def test_the_notice_says_who_must_agree_as_the_rules_stand(
    world, monkeypatch, second, django_capture_on_commit_callbacks
):
    """Full check 2026-12-17 SEC-004: the account holder's notice and the
    board's email say a second board member must agree only when the
    Approval rules page asks for one."""
    from core import approval_rules

    monkeypatch.setattr(approval_rules, "needs_second", lambda key, amount_cents=None: second)
    mail.outbox = []
    with django_capture_on_commit_callbacks(execute=True):
        _propose(world["row"], world["a"])
    to_owner = [m for m in mail.outbox if "owner@example.com" in m.to]
    to_board = [m for m in mail.outbox if "board-b@example.com" in m.to]
    assert to_owner and to_board
    owner_text, board_text = to_owner[0].body, to_board[0].body
    assert ("A second board member must agree" in owner_text) is second
    assert ("A different board member must approve" in board_text) is second
    if not second:
        assert "the same board member may approve it" in owner_text
        assert "A board member must approve or decline it" in board_text


def test_the_proposer_can_approve_when_the_rule_allows_one_person(client, world, monkeypatch):
    """CodeRabbit sweep (signin-security F013): with the approval rule set to one
    person, the page offers the proposer Approve beside Withdraw (never Decline)."""
    from core import approval_rules

    row = world["row"]
    _fresh_client(client, world["a"])
    client.post(
        reverse("recovery_shorten", args=[row.pk]),
        {"identity_check": IdentityCheck.PHONE_ON_FILE, "identity_note": NOTE, "reason": REASON},
    )
    proposal = RecoveryShortening.objects.unscoped("t").get()
    decide = reverse("recovery_shorten_decide", args=[row.pk, proposal.pk])
    monkeypatch.setattr(approval_rules, "starter_could_finish", lambda *a, **kw: False)
    assert "Approve the shorter wait" not in client.get(decide).content.decode()
    monkeypatch.setattr(approval_rules, "starter_could_finish", lambda *a, **kw: True)
    page = client.get(decide).content.decode()
    assert "Approve the shorter wait" in page and "Withdraw my proposal" in page
    assert 'value="decline"' not in page
    # The recovery page and the stage strip say the same (#446 SIR-543).
    from accounts import stages

    detail = reverse("recovery_board", args=[row.pk])
    assert "Approve or withdraw it" in client.get(detail).content.decode()
    assert stages._shorten_who(row, world["a"]).startswith("You:")
    assert stages._shorten_who(row, world["b"]).startswith("Another board member")
    monkeypatch.setattr(approval_rules, "starter_could_finish", lambda *a, **kw: False)
    page = client.get(detail).content.decode()
    assert ">Withdraw it</a>" in page and "Waiting for a second board member." in page
    assert stages._shorten_who(row, world["a"]).startswith("Another board member")
