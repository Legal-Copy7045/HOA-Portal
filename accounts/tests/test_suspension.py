"""Suspend and remove a login (D-SUSPEND, owner 2026-12-03): who may, the
emergency suspension of a board or staff login (24 hours unless confirmed),
the two-person removal, own login and household refusals, the last
approvers, setup mode, the security level, sign-in and sessions, the pages,
My items, audit (ids only) and append-only records. Fictional data only."""

from __future__ import annotations

import time
from datetime import timedelta

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.db.utils import DatabaseError
from django.urls import reverse
from django.utils import timezone

from accounts import suspension
from accounts.models import LoginEventKind, LoginStatusEvent, User
from accounts.tests.helpers import PASSWORD
from audit.models import AuditEvent
from community import services
from community.models import Account, Ownership, Person, Role
from community.tests.factories import LotFactory, days_ago, make_member
from core import policy, security_level, setup_mode
from core.append_only import AppendOnlyError
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _rules_before_0870(monkeypatch):
    """These tests walk the two-person path; the owner's starting values
    (D181 addendum) are tested in core/tests/test_approval_rules_start.py."""
    from core.tests.approval_before import before_0870

    before_0870(monkeypatch, "accounts.login_remove")


FRESH = {"method": "mfa", "type": "totp"}


def _req(rf, user, *, fresh=True):
    request = rf.post("/")
    request.user = user
    at = time.time() if fresh else time.time() - 3600
    request.session = {"account_authentication_methods": [{**FRESH, "at": at}]}
    return request


def _fresh_client(client, user):
    client.force_login(user)
    session = client.session
    session["account_authentication_methods"] = [{**FRESH, "at": time.time()}]
    session.save()


def _reload(user):
    return User.objects.get(pk=user.pk)


def _person(user):
    with system_access("t"):
        return Person.objects.get(user=user)


@pytest.fixture
def w():
    return {
        "a": make_member(board=True),
        "b": make_member(board=True),
        "c": make_member(board=True),
        "owner": make_member(lots=[LotFactory()]),
        "auditor": make_member(roles=[Role.AUDITOR]),
        "sysadmin": make_member(roles=[Role.SYSADMIN]),
        "manager": make_member(roles=[Role.MANAGER]),
    }


def _suspend(rf, actor, subject, reason="compromised"):
    return suspension.suspend(subject, actor=actor, reason=reason, request=_req(rf, actor))


# --- Suspending a homeowner's login ---------------------------------------------------------


def test_board_suspends_a_homeowner_login_signs_it_out_and_tells_them(
    rf, w, django_capture_on_commit_callbacks
):
    owner = w["owner"]
    before = owner.session_generation
    with django_capture_on_commit_callbacks(execute=True):
        event = _suspend(rf, w["a"], owner, reason="misuse")
    owner = _reload(owner)
    assert not owner.is_active and owner.session_generation == before + 1
    assert event.kind == LoginEventKind.SUSPENDED and not event.emergency and not event.expires_at
    assert policy.roles_for(owner) is policy.NO_ROLES
    state = suspension.state_of(owner)
    assert state.suspended and not state.waiting_confirmation
    audit = AuditEvent.objects.get(action="login.suspended")
    assert audit.metadata == {
        "event_id": event.pk,
        "subject_id": owner.pk,
        "emergency": False,
        "reason": "misuse",
    }
    to_owner = [m for m in mail.outbox if m.to == [owner.email]]
    assert to_owner and "suspended" in to_owner[0].subject.lower()
    assert "misuse" not in to_owner[0].body.lower()


def test_a_homeowner_suspension_never_lifts_by_itself(rf, w):
    _suspend(rf, w["a"], w["owner"])
    assert suspension.auto_lift_expired(now=timezone.now() + timedelta(days=30)) == 0
    assert not _reload(w["owner"]).is_active


def test_every_step_needs_a_fresh_check(rf, w):
    with pytest.raises(suspension.SuspensionFreshCheckNeeded):
        suspension.suspend(
            w["owner"], actor=w["a"], reason="misuse", request=_req(rf, w["a"], fresh=False)
        )
    assert _reload(w["owner"]).is_active
    with pytest.raises(suspension.SuspensionFreshCheckNeeded):
        suspension.propose_removal(
            w["owner"], actor=w["a"], reason="left", request=_req(rf, w["a"], fresh=False)
        )


def test_a_reason_category_is_required(rf, w):
    with pytest.raises(suspension.SuspensionError):
        _suspend(rf, w["a"], w["owner"], reason="because")


def test_suspending_twice_is_refused(rf, w):
    _suspend(rf, w["a"], w["owner"])
    with pytest.raises(suspension.SuspensionError, match="already suspended"):
        _suspend(rf, w["b"], w["owner"])


# --- Who may ----------------------------------------------------------------------------


def _roles_world():
    lot = LotFactory()
    owner = make_member(lots=[lot])
    with system_access("t"):
        account = Account.objects.get(lot=lot, closed_on__isnull=True)
    out = {"owner": owner}
    for kind in ("authorized", "tenant"):
        user = make_member()
        services.add_account_contact(account, person=_person(user), kind=kind, actor=SYSTEM)
        out[kind] = user
    former = make_member(lots=[LotFactory()])
    with system_access("t"):
        ownership = Ownership.objects.get(person__user=former)
    services.end_ownership(ownership, end_date=days_ago(1), actor=SYSTEM)
    out["former"] = former
    out["manager"] = make_member(roles=[Role.MANAGER])
    out["arc"] = make_member(roles=[Role.ARC_REVIEWER])
    out["auditor"] = make_member(roles=[Role.AUDITOR])
    return out


@pytest.mark.parametrize(
    "who", ["owner", "authorized", "tenant", "former", "manager", "arc", "auditor"]
)
def test_nobody_but_the_board_and_the_sysadmin_suspends(rf, who):
    people = _roles_world()
    target = make_member(lots=[LotFactory()])
    actor = people[who]
    with pytest.raises(PermissionDenied):
        _suspend(rf, actor, target)
    with pytest.raises(PermissionDenied):
        suspension.propose_removal(target, actor=actor, reason="left", request=_req(rf, actor))
    assert _reload(target).is_active


@pytest.mark.parametrize(
    "who", ["owner", "authorized", "tenant", "former", "manager", "arc", "auditor", "sysadmin"]
)
def test_only_the_board_confirms_lifts_and_removes(rf, w, who):
    people = {**_roles_world(), "sysadmin": w["sysadmin"]}
    actor = people[who]
    event = _suspend(rf, w["a"], w["auditor"])
    proposal = suspension.propose_removal(
        w["owner"], actor=w["a"], reason="left", request=_req(rf, w["a"])
    )
    for step in (
        lambda: suspension.confirm(event, actor=actor, request=_req(rf, actor)),
        lambda: suspension.lift(event, actor=actor, request=_req(rf, actor)),
        lambda: suspension.decide_removal(
            proposal, decision="approve", actor=actor, request=_req(rf, actor)
        ),
    ):
        with pytest.raises(PermissionDenied):
            step()
    assert not _reload(w["auditor"]).is_active and _reload(w["owner"]).is_active


def test_the_sysadmin_suspends_staff_logins_only(rf, w):
    event = _suspend(rf, w["sysadmin"], w["manager"])
    assert event.emergency and not _reload(w["manager"]).is_active
    with pytest.raises(suspension.SuspensionError, match="only board and staff"):
        _suspend(rf, w["sysadmin"], w["owner"])
    assert _reload(w["owner"]).is_active


def test_nobody_suspends_or_removes_their_own_login(rf, w):
    with pytest.raises(suspension.SuspensionError, match="your own login"):
        _suspend(rf, w["a"], w["a"])
    with pytest.raises(suspension.SuspensionError, match="your own login"):
        suspension.propose_removal(w["a"], actor=w["a"], reason="left", request=_req(rf, w["a"]))
    assert AuditEvent.objects.filter(
        action="policy.own_matter_refused", metadata__area="login_suspension"
    ).exists()


def test_nobody_acts_on_their_own_household(rf, w):
    lot = LotFactory()
    board_owner = make_member(board=True, lots=[lot])
    spouse = make_member()
    services.record_ownership(
        person=_person(spouse), lot=lot, start_date=days_ago(300), actor=SYSTEM
    )
    with pytest.raises(suspension.SuspensionError, match="household"):
        _suspend(rf, board_owner, spouse)
    event = _suspend(rf, w["a"], spouse)
    with pytest.raises(suspension.SuspensionError, match="household"):
        suspension.lift(event, actor=board_owner, request=_req(rf, board_owner))
    proposal = suspension.propose_removal(
        spouse, actor=w["a"], reason="left", request=_req(rf, w["a"])
    )
    with pytest.raises(suspension.SuspensionError, match="household"):
        suspension.decide_removal(
            proposal, decision="approve", actor=board_owner, request=_req(rf, board_owner)
        )
    assert spouse.pk not in {e.subject_id for _s, e, _n in suspension.waiting_for(board_owner)}


# --- Emergency suspension of a board or staff login -------------------------------------


def test_a_staff_login_suspension_is_an_emergency_that_tells_everyone(
    rf, w, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        event = _suspend(rf, w["a"], w["c"], reason="compromised")
    assert event.emergency
    assert event.expires_at - event.at == timedelta(hours=24)
    sent = {tuple(m.to) for m in mail.outbox}
    for user in (w["b"], w["sysadmin"], w["c"]):
        assert (user.email,) in sent, user
    staff = next(m for m in mail.outbox if m.to == [w["b"].email])
    a_name, c_name = _person(w["a"]).display_name, _person(w["c"]).display_name
    assert a_name in staff.body and c_name in staff.body and "lifts by itself" in staff.body
    assert "compromised" not in staff.body.lower()
    assert policy.roles_for(_reload(w["c"])) is policy.NO_ROLES


def test_an_unconfirmed_emergency_suspension_lifts_after_24_hours(rf, w):
    event = _suspend(rf, w["a"], w["auditor"])
    assert suspension.auto_lift_expired(now=timezone.now() + timedelta(hours=23)) == 0
    assert not _reload(w["auditor"]).is_active
    assert suspension.auto_lift_expired(now=timezone.now() + timedelta(hours=25)) == 1
    assert _reload(w["auditor"]).is_active
    row = LoginStatusEvent.objects.unscoped("t").get(kind=LoginEventKind.AUTO_LIFTED)
    assert row.refers_to_id == event.pk and row.by_id is None
    assert AuditEvent.objects.filter(action="login.suspension_auto_lifted").count() == 1
    assert not suspension.state_of(w["auditor"]).suspended
    # Runs again without doing anything twice.
    assert suspension.auto_lift_expired(now=timezone.now() + timedelta(hours=26)) == 0


def test_a_second_board_member_confirms_and_it_no_longer_lifts(rf, w):
    event = _suspend(rf, w["a"], w["auditor"])
    with pytest.raises(suspension.SuspensionError, match="second board member"):
        suspension.confirm(event, actor=w["a"], request=_req(rf, w["a"]))
    assert ("confirm", event.pk) in {(s, e.pk) for s, e, _n in suspension.waiting_for(w["b"])}
    assert suspension.waiting_for(w["a"]) == []
    suspension.confirm(event, actor=w["b"], request=_req(rf, w["b"]))
    assert not suspension.state_of(w["auditor"]).waiting_confirmation
    assert suspension.auto_lift_expired(now=timezone.now() + timedelta(hours=25)) == 0
    assert not _reload(w["auditor"]).is_active
    assert AuditEvent.objects.get(action="login.suspension_confirmed").metadata["alone"] is False


def test_the_worker_task_lifts_expired_suspensions(rf, w, monkeypatch):
    from accounts import tasks

    event = _suspend(rf, w["sysadmin"], w["manager"])
    with system_access("t"):
        assert LoginStatusEvent.objects.filter(pk=event.pk).exists()
    real_now = timezone.now
    monkeypatch.setattr(timezone, "now", lambda: real_now() + timedelta(hours=25))
    assert tasks.login_suspension_upkeep(timestamp=0) == 1
    assert _reload(w["manager"]).is_active


# --- The last approvers -----------------------------------------------------------------


def test_confirming_or_removing_never_leaves_fewer_than_two_approvers(rf):
    from allauth.mfa.models import Authenticator

    a, b = make_member(board=True), make_member(board=True)
    c = make_member(board=True, mfa=False)
    d = make_member(board=True)
    assert Authenticator.objects.filter(user=c).count() == 0
    # An emergency suspension is possible while another board member (d)
    # could still confirm or lift it.
    event = _suspend(rf, a, b)
    assert not _reload(b).is_active
    Authenticator.objects.filter(user=d).delete()  # d loses their passkey or app
    with pytest.raises(suspension.SuspensionError, match="fewer than two board members"):
        suspension.confirm(event, actor=c, request=_req(rf, c))
    with pytest.raises(suspension.SuspensionError, match="fewer than two board members"):
        suspension.propose_removal(b, actor=a, reason="left", request=_req(rf, a))
    # Another board member with a passkey or app makes it possible.
    e = make_member(board=True)
    suspension.confirm(event, actor=e, request=_req(rf, e))


def test_a_homeowner_login_is_never_held_back_by_the_approver_floor(rf):
    a = make_member(board=True)
    owner = make_member(lots=[LotFactory()])
    assert suspension.last_approver_refusal(owner) == ""
    _suspend(rf, a, owner)


# --- Lifting ----------------------------------------------------------------------------


def test_the_board_lifts_a_homeowner_suspension_and_the_login_works_again(
    rf, w, django_capture_on_commit_callbacks
):
    event = _suspend(rf, w["a"], w["owner"])
    with django_capture_on_commit_callbacks(execute=True):
        suspension.lift(event, actor=w["a"], request=_req(rf, w["a"]))
    assert _reload(w["owner"]).is_active
    assert not suspension.state_of(w["owner"]).suspended
    assert AuditEvent.objects.filter(action="login.suspension_lifted").exists()
    assert any(m.to == [w["owner"].email] and "works again" in m.subject for m in mail.outbox)
    with pytest.raises(suspension.SuspensionError, match="already ended"):
        suspension.lift(event, actor=w["b"], request=_req(rf, w["b"]))


def test_at_high_the_suspender_does_not_lift_a_staff_login(rf, w):
    security_level.set_initial("high")
    event = _suspend(rf, w["a"], w["auditor"])
    with pytest.raises(suspension.SuspensionError, match="didn't suspend or confirm"):
        suspension.lift(event, actor=w["a"], request=_req(rf, w["a"]))
    suspension.lift(event, actor=w["b"], request=_req(rf, w["b"]))
    assert _reload(w["auditor"]).is_active


def test_at_high_the_confirmer_does_not_lift_either(rf, w):
    security_level.set_initial("high")
    event = _suspend(rf, w["a"], w["auditor"])
    suspension.confirm(event, actor=w["b"], request=_req(rf, w["b"]))
    with pytest.raises(suspension.SuspensionError, match="didn't suspend or confirm"):
        suspension.lift(event, actor=w["b"], request=_req(rf, w["b"]))
    suspension.lift(event, actor=w["c"], request=_req(rf, w["c"]))


@pytest.mark.parametrize("level", ["medium", "low"])
def test_at_medium_and_low_the_suspender_may_lift(rf, w, level):
    security_level.set_initial(level)
    event = _suspend(rf, w["a"], w["auditor"])
    suspension.lift(event, actor=w["a"], request=_req(rf, w["a"]))
    assert _reload(w["auditor"]).is_active


def test_at_high_a_homeowner_suspension_is_lifted_by_the_suspender(rf, w):
    security_level.set_initial("high")
    event = _suspend(rf, w["a"], w["owner"])
    suspension.lift(event, actor=w["a"], request=_req(rf, w["a"]))


# --- Removing (two people) --------------------------------------------------------------


def test_removal_needs_a_second_board_member(rf, w, django_capture_on_commit_callbacks):
    proposal = suspension.propose_removal(
        w["owner"], actor=w["a"], reason="left", note="Moved away", request=_req(rf, w["a"])
    )
    assert _reload(w["owner"]).is_active
    with pytest.raises(suspension.SuspensionError, match="different board member"):
        suspension.decide_removal(
            proposal, decision="approve", actor=w["a"], request=_req(rf, w["a"])
        )
    with pytest.raises(suspension.SuspensionError, match="already waiting"):
        suspension.propose_removal(
            w["owner"], actor=w["b"], reason="left", request=_req(rf, w["b"])
        )
    assert ("approve", proposal.pk) in {(s, e.pk) for s, e, _n in suspension.waiting_for(w["b"])}
    with django_capture_on_commit_callbacks(execute=True):
        suspension.decide_removal(
            proposal, decision="approve", actor=w["b"], request=_req(rf, w["b"])
        )
    owner = _reload(w["owner"])
    assert not owner.is_active
    assert suspension.state_of(owner).removed is not None
    assert any(m.to == [owner.email] and "removed" in m.subject for m in mail.outbox)
    audit = AuditEvent.objects.get(action="login.removal_decided")
    assert audit.metadata["decision"] == "approved" and "Moved" not in str(audit.metadata)
    # Removed is for good: no suspension, lift or new proposal.
    with pytest.raises(suspension.SuspensionError, match="removed"):
        _suspend(rf, w["c"], owner)
    with pytest.raises(suspension.SuspensionError, match="removed"):
        suspension.propose_removal(owner, actor=w["c"], reason="left", request=_req(rf, w["c"]))
    # The Person and their ownership stay.
    with system_access("t"):
        assert Ownership.objects.filter(person__user=owner, end_date__isnull=True).exists()


def test_removing_a_suspended_login_keeps_it_off_and_lifting_is_refused(rf, w):
    event = _suspend(rf, w["a"], w["owner"])
    proposal = suspension.propose_removal(
        w["owner"], actor=w["a"], reason="left", request=_req(rf, w["a"])
    )
    suspension.decide_removal(proposal, decision="approve", actor=w["b"], request=_req(rf, w["b"]))
    with pytest.raises(suspension.SuspensionError, match="removed"):
        suspension.lift(event, actor=w["c"], request=_req(rf, w["c"]))
    assert not _reload(w["owner"]).is_active


def test_decline_and_lapse(rf, w):
    proposal = suspension.propose_removal(
        w["owner"], actor=w["a"], reason="left", request=_req(rf, w["a"])
    )
    # The proposer withdraws (decline), no fresh check needed.
    suspension.decide_removal(
        proposal, decision="decline", actor=w["a"], request=_req(rf, w["a"], fresh=False)
    )
    assert suspension.state_of(w["owner"]).proposal is None
    assert _reload(w["owner"]).is_active
    second = suspension.propose_removal(
        w["owner"], actor=w["a"], reason="left", request=_req(rf, w["a"])
    )
    assert suspension.lapse_proposals(now=timezone.now() + timedelta(days=6)) == 0
    assert suspension.lapse_proposals(now=timezone.now() + timedelta(days=8)) == 1
    assert AuditEvent.objects.filter(action="login.removal_lapsed").count() == 1
    with pytest.raises(suspension.SuspensionError, match="lapsed"):
        suspension.decide_removal(
            second, decision="approve", actor=w["b"], request=_req(rf, w["b"])
        )


def test_a_waiting_proposal_counts_as_lapsed_after_7_days_before_the_worker_runs(
    rf, w, monkeypatch
):
    suspension.propose_removal(w["owner"], actor=w["a"], reason="left", request=_req(rf, w["a"]))
    real_now = timezone.now
    monkeypatch.setattr(timezone, "now", lambda: real_now() + timedelta(days=8))
    assert suspension.state_of(w["owner"]).proposal is None


# --- Initial setup mode (D112) ----------------------------------------------------------


def test_setup_mode_lets_one_board_member_confirm_and_remove_alone(rf, w):
    from core.models import SoloApproval

    setup_mode.start()
    event = _suspend(rf, w["a"], w["auditor"])
    suspension.confirm(event, actor=w["a"], request=_req(rf, w["a"]))
    proposal = suspension.propose_removal(
        w["owner"], actor=w["a"], reason="left", request=_req(rf, w["a"])
    )
    suspension.decide_removal(proposal, decision="approve", actor=w["a"], request=_req(rf, w["a"]))
    assert not _reload(w["owner"]).is_active
    assert SoloApproval.objects.filter(action__startswith="login.").count() == 2
    assert LoginStatusEvent.objects.unscoped("t").filter(alone=True).count() == 2
    # Never without a fresh check, never one's own login or household.
    other = make_member(lots=[LotFactory()])
    proposal = suspension.propose_removal(
        other, actor=w["a"], reason="left", request=_req(rf, w["a"])
    )
    with pytest.raises(suspension.SuspensionError):
        suspension.decide_removal(
            proposal, decision="approve", actor=w["a"], request=_req(rf, w["a"], fresh=False)
        )
    with pytest.raises(suspension.SuspensionError, match="your own login"):
        _suspend(rf, w["a"], w["a"])


def test_outside_setup_mode_the_refusal_does_not_offer_it(rf, w):
    proposal = suspension.propose_removal(
        w["owner"], actor=w["a"], reason="left", request=_req(rf, w["a"])
    )
    with pytest.raises(suspension.SuspensionError) as exc:
        suspension.decide_removal(
            proposal, decision="approve", actor=w["a"], request=_req(rf, w["a"])
        )
    assert "setup mode" not in str(exc.value)


# --- Sign-in and sessions ---------------------------------------------------------------


def test_a_suspended_login_is_signed_out_everywhere(client, rf, w):
    client.force_login(w["owner"])
    assert client.get(reverse("home")).wsgi_request.user.is_authenticated
    _suspend(rf, w["a"], w["owner"])
    response = client.get(reverse("home"))
    assert response.wsgi_request.user.is_anonymous


def test_a_suspended_login_fails_like_a_wrong_password(client, rf, w):
    owner = w["owner"]
    owner.set_password(PASSWORD)
    owner.save()
    _suspend(rf, w["a"], owner)
    right = client.post(reverse("account_login"), {"login": owner.email, "password": PASSWORD})
    wrong = client.post(
        reverse("account_login"),
        {"login": owner.email, "password": "nope x9"},  # nosec B105 - a wrong test password
    )
    assert right.status_code == 200 and wrong.status_code == 200
    assert "inactive" not in right.content.decode().lower()
    assert reverse("account_inactive") not in right.get("Location", "")
    # The same message as a wrong password.
    assert right.context["form"].errors == wrong.context["form"].errors
    assert client.session.get("_auth_user_id") is None


def test_the_inactive_page_stays_neutral(client):
    page = client.get(reverse("account_inactive")).content.decode()
    assert "can't be used right now" in page and "suspend" not in page.lower()


def test_a_lifted_login_signs_in_again(client, rf, w):
    owner = w["owner"]
    owner.set_password(PASSWORD)
    owner.save()
    event = _suspend(rf, w["a"], owner)
    suspension.lift(event, actor=w["b"], request=_req(rf, w["b"]))
    response = client.post(reverse("account_login"), {"login": owner.email, "password": PASSWORD})
    assert response.status_code == 302 and response["Location"] == reverse("mfa_authenticate")


# --- Records ----------------------------------------------------------------------------


def test_events_are_append_only(rf, w):
    event = _suspend(rf, w["a"], w["owner"])
    with pytest.raises(AppendOnlyError):
        event.save()
    with pytest.raises(AppendOnlyError):
        event.delete()
    with pytest.raises(AppendOnlyError), system_access("t"):
        LoginStatusEvent.objects.filter(pk=event.pk).update(note="x")
    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("UPDATE accounts_loginstatusevent SET note = 'x' WHERE id = %s", [event.pk])


def test_the_audit_carries_ids_only(rf, w):
    _suspend(rf, w["a"], w["owner"])
    suspension.propose_removal(
        w["owner"], actor=w["a"], reason="left", note="Spouse asked", request=_req(rf, w["a"])
    )
    name = _person(w["owner"]).display_name
    for event in AuditEvent.objects.filter(action__startswith="login."):
        text = str(event.metadata)
        assert name not in text and w["owner"].email not in text and "Spouse" not in text


# --- Pages ------------------------------------------------------------------------------


def test_person_page_shows_the_controls_to_the_board(client, w):
    client.force_login(w["a"])
    url = reverse("person_detail", args=[_person(w["owner"]).pk])
    page = client.get(url).content.decode()
    assert 'data-testid="login-suspend"' in page and 'data-testid="login-remove"' in page
    own = client.get(reverse("person_detail", args=[_person(w["a"]).pk])).content.decode()
    assert 'data-testid="login-suspend"' not in own and "your own login" in own


def test_suspend_lift_and_remove_through_the_pages(client, w):
    owner = w["owner"]
    _fresh_client(client, w["a"])
    response = client.post(
        reverse("login_suspend", args=[owner.pk]), {"reason": "misuse", "from": "person"}
    )
    assert response.status_code == 302 and "#login" in response["Location"]
    assert not _reload(owner).is_active
    page = client.get(reverse("suspended_logins")).content.decode()
    assert _person(owner).display_name in page and "Lift suspension" in page
    event = suspension.state_of(owner).suspension
    client.post(reverse("login_suspension_lift", args=[event.pk]))
    assert _reload(owner).is_active
    client.post(reverse("login_remove_propose", args=[owner.pk]), {"reason": "left"})
    proposal = suspension.state_of(owner).proposal
    _fresh_client(client, w["b"])
    assert "Remove" in client.get(reverse("my_items")).content.decode()
    client.post(reverse("login_removal_decide", args=[proposal.pk]), {"decision": "approve"})
    assert suspension.state_of(_reload(owner)).removed is not None


def test_a_stale_check_sends_the_board_member_to_confirm_it(client, w):
    client.force_login(w["a"])
    response = client.post(reverse("login_suspend", args=[w["owner"].pk]), {"reason": "misuse"})
    assert response.status_code == 302 and "reauthenticate" in response["Location"]
    assert _reload(w["owner"]).is_active


def test_the_sysadmin_page_lists_staff_logins_only(client, w):
    _fresh_client(client, w["sysadmin"])
    page = client.get(reverse("suspended_logins")).content.decode()
    assert _person(w["manager"]).display_name in page
    assert _person(w["owner"]).display_name not in page
    # A homeowner's login is out of the sysadmin's reach: 404, nothing changes.
    assert (
        client.post(
            reverse("login_suspend", args=[w["owner"].pk]), {"reason": "misuse"}
        ).status_code
        == 404
    )
    client.post(reverse("login_suspend_staff"), {"who": w["owner"].pk, "reason": "misuse"})
    assert _reload(w["owner"]).is_active
    client.post(reverse("login_suspend_staff"), {"who": w["manager"].pk, "reason": "compromised"})
    assert not _reload(w["manager"]).is_active


@pytest.mark.parametrize("who", ["owner", "manager", "auditor"])
def test_the_pages_refuse_everyone_else(client, w, who):
    client.force_login(w[who])
    assert client.get(reverse("suspended_logins")).status_code == 403
    assert (
        client.post(reverse("login_suspend", args=[w["b"].pk]), {"reason": "misuse"}).status_code
        == 403
    )
    assert _reload(w["b"]).is_active


def test_my_items_asks_the_second_board_member_to_confirm(client, rf, w):
    _suspend(rf, w["a"], w["auditor"])
    client.force_login(w["b"])
    assert "Confirm the emergency suspension" in client.get(reverse("my_items")).content.decode()
    client.force_login(w["a"])
    assert (
        "Confirm the emergency suspension" not in client.get(reverse("my_items")).content.decode()
    )


def test_people_list_shows_a_switched_off_login(client, rf, w):
    _suspend(rf, w["a"], w["owner"])
    client.force_login(w["b"])
    assert "Switched off" in client.get(reverse("people")).content.decode()


# --- 0.65.0 security review: switched off by other means (BUG-001, EXP-001) ---------------


def _breakglass(user):
    """What the server's break-glass lock does: off, no event."""
    User.objects.filter(pk=user.pk).update(
        is_active=False, session_generation=user.session_generation + 1
    )


def test_a_login_switched_off_by_other_means_cannot_be_suspended(rf, w):
    _breakglass(w["auditor"])
    for actor in (w["a"], w["sysadmin"]):
        with pytest.raises(suspension.SuspensionError, match="already switched off by other"):
            _suspend(rf, actor, w["auditor"])
    _breakglass(w["owner"])
    with pytest.raises(suspension.SuspensionError, match="already switched off by other"):
        _suspend(rf, w["a"], w["owner"])
    with system_access("t"):
        assert not LoginStatusEvent.objects.exists()
    assert not AuditEvent.objects.filter(action="login.suspended").exists()
    assert suspension.switched_off_otherwise(_reload(w["auditor"]))


def test_a_suspension_records_that_it_switched_the_login_off(rf, w):
    event = _suspend(rf, w["a"], w["auditor"])
    assert event.switched_off is True


def _off_already_suspension(subject, *, emergency):
    """A suspension of a login that was already off when it started (as an
    older release could make, or a hand-edited carried row)."""
    _breakglass(subject)
    now = timezone.now()
    return LoginStatusEvent.objects.create(
        subject=subject,
        kind=LoginEventKind.SUSPENDED,
        reason="compromised",
        emergency=emergency,
        expires_at=now + timedelta(hours=24) if emergency else None,
        switched_off=False,
        at=now,
    )


def test_lifting_never_switches_on_a_login_that_was_already_off(
    rf, w, django_capture_on_commit_callbacks
):
    event = _off_already_suspension(w["owner"], emergency=False)
    with django_capture_on_commit_callbacks(execute=True):
        suspension.lift(event, actor=w["a"], request=_req(rf, w["a"]))
    assert not _reload(w["owner"]).is_active
    assert not suspension.state_of(w["owner"]).suspended
    audit = AuditEvent.objects.get(action="login.suspension_lifted")
    assert audit.metadata["switched_on"] is False
    # The person is not told their login works again; the board is told it stays off.
    assert not any(m.to == [w["owner"].email] for m in mail.outbox)
    assert any("stays switched off" in m.body for m in mail.outbox)


def test_the_automatic_lift_never_switches_on_a_login_that_was_already_off(rf, w):
    _off_already_suspension(w["auditor"], emergency=True)
    assert suspension.auto_lift_expired(now=timezone.now() + timedelta(hours=25)) == 1
    assert not _reload(w["auditor"]).is_active
    audit = AuditEvent.objects.get(action="login.suspension_auto_lifted")
    assert audit.metadata["switched_on"] is False


def test_the_person_page_shows_switched_off_with_no_suspend_button(client, w):
    _breakglass(w["owner"])
    client.force_login(w["a"])
    page = client.get(reverse("person_detail", args=[_person(w["owner"]).pk])).content.decode()
    assert 'data-testid="login-switched-off"' in page and "Switched off" in page
    assert 'data-testid="login-suspend"' not in page and 'data-testid="login-lift"' not in page


def test_suspended_logins_does_not_offer_a_switched_off_staff_login(client, w):
    _breakglass(w["manager"])
    _fresh_client(client, w["sysadmin"])
    page = client.get(reverse("suspended_logins")).content.decode()
    assert _person(w["manager"]).display_name not in page
    client.post(reverse("login_suspend_staff"), {"who": w["manager"].pk, "reason": "compromised"})
    with system_access("t"):
        assert not LoginStatusEvent.objects.filter(subject=w["manager"]).exists()


# --- Nobody left to lift (BUG-002, EXP-002, SEC-002) ----------------------------------------


def test_an_emergency_suspension_must_leave_someone_else_to_lift_it(rf):
    a, b = make_member(board=True), make_member(board=True)
    with pytest.raises(suspension.SuspensionError, match="no board member other than you"):
        _suspend(rf, a, b)
    assert _reload(b).is_active
    refused = AuditEvent.objects.get(action="login.suspend_refused")
    assert refused.outcome == "denied" and refused.actor_id == a.pk
    assert refused.metadata == {"subject_id": b.pk, "why": "last_approvers"}
    # A board member without a passkey or app can't lift: still refused.
    make_member(board=True, mfa=False)
    with pytest.raises(suspension.SuspensionError, match="no board member other than you"):
        _suspend(rf, a, b)
    make_member(board=True)
    _suspend(rf, a, b)
    assert not _reload(b).is_active


def test_a_board_member_whose_only_method_is_still_waiting_does_not_count(rf):
    """CodeRabbit sweep (signin-security): a passkey or app in its 24-hour
    wait can't confirm or lift a suspension, so it never keeps the floor."""
    from allauth.mfa.models import Authenticator

    from accounts.models import AuthenticatorHold

    a, b, c = (make_member(board=True) for _ in range(3))
    with system_access("t"):
        for method in Authenticator.objects.filter(user=c):
            AuthenticatorHold.objects.create(
                user=c,
                authenticator=method,
                kind=method.type,
                active_from=timezone.now() + timedelta(hours=20),
            )
    with pytest.raises(suspension.SuspensionError, match="no board member other than you"):
        _suspend(rf, a, b)
    assert _reload(b).is_active


def test_the_sysadmin_can_never_suspend_the_whole_board(rf):
    board = [make_member(board=True) for _ in range(3)]
    sysadmin = make_member(roles=[Role.SYSADMIN])
    _suspend(rf, sysadmin, board[0])
    _suspend(rf, sysadmin, board[1])
    with pytest.raises(suspension.SuspensionError, match="nobody could confirm or lift"):
        _suspend(rf, sysadmin, board[2])
    assert _reload(board[2]).is_active
    assert suspension.lift(
        suspension.state_of(board[0]).suspension, actor=board[2], request=_req(rf, board[2])
    )
    assert (
        AuditEvent.objects.filter(action="login.suspend_refused", actor_id=sysadmin.pk).count() == 1
    )


def test_a_staff_login_cannot_be_suspended_by_the_only_board_member_with_a_second_factor(rf):
    a = make_member(board=True)
    make_member(board=True, mfa=False)
    auditor = make_member(roles=[Role.AUDITOR])
    with pytest.raises(suspension.SuspensionError, match="nobody could confirm or lift"):
        _suspend(rf, a, auditor)


def test_in_setup_mode_the_one_board_member_may_suspend_alone(rf):
    a = make_member(board=True)
    auditor = make_member(roles=[Role.AUDITOR])
    setup_mode.start()
    event = _suspend(rf, a, auditor)
    suspension.lift(event, actor=a, request=_req(rf, a))
    assert _reload(auditor).is_active
    # A sysadmin never acts alone that way.
    sysadmin = make_member(roles=[Role.SYSADMIN])
    with pytest.raises(suspension.SuspensionError, match="nobody could confirm or lift"):
        _suspend(rf, sysadmin, a)


# --- Cool-down (BUG-002, EXP-002) -----------------------------------------------------------


def test_after_an_emergency_suspension_lifts_by_itself_the_same_person_waits_7_days(
    rf, w, monkeypatch
):
    _suspend(rf, w["sysadmin"], w["a"])
    assert suspension.auto_lift_expired(now=timezone.now() + timedelta(hours=25)) == 1
    assert _reload(w["a"]).is_active
    with pytest.raises(suspension.SuspensionError, match="less than 7 days ago"):
        _suspend(rf, w["sysadmin"], w["a"])
    refused = AuditEvent.objects.get(action="login.suspend_refused")
    assert refused.metadata == {"subject_id": w["a"].pk, "why": "cool_down"}
    assert _reload(w["a"]).is_active
    # Another board member may take the step at once.
    _suspend(rf, w["b"], w["a"])
    assert not _reload(w["a"]).is_active


def test_the_cool_down_follows_a_lift_too_and_ends_after_7_days(rf, w):
    event = _suspend(rf, w["a"], w["auditor"])
    suspension.lift(event, actor=w["b"], request=_req(rf, w["b"]))
    with pytest.raises(suspension.SuspensionError, match="less than 7 days ago"):
        _suspend(rf, w["a"], w["auditor"])
    # Only the same person and the same login.
    _suspend(rf, w["a"], w["manager"])
    # An emergency suspension by a that ended more than 7 days ago: no cool-down.
    long_ago = timezone.now() - timedelta(days=9)
    old = LoginStatusEvent.objects.create(
        subject=w["c"],
        kind=LoginEventKind.SUSPENDED,
        reason="compromised",
        emergency=True,
        expires_at=long_ago + timedelta(hours=24),
        by=w["a"],
        switched_off=True,
        at=long_ago,
    )
    LoginStatusEvent.objects.create(
        subject=w["c"],
        kind=LoginEventKind.AUTO_LIFTED,
        refers_to=old,
        at=long_ago + timedelta(days=1, minutes=59),
    )
    assert suspension._cool_down_until(w["a"], w["c"]) is None
    _suspend(rf, w["a"], w["c"])
    assert not _reload(w["c"]).is_active


def test_a_homeowner_suspension_has_no_cool_down(rf, w):
    event = _suspend(rf, w["a"], w["owner"])
    suspension.lift(event, actor=w["a"], request=_req(rf, w["a"]))
    _suspend(rf, w["a"], w["owner"])


def test_the_page_shows_the_cool_down_refusal(client, rf, w):
    event = _suspend(rf, w["a"], w["auditor"])
    suspension.lift(event, actor=w["b"], request=_req(rf, w["b"]))
    _fresh_client(client, w["a"])
    response = client.post(
        reverse("login_suspend_staff"),
        {"who": w["auditor"].pk, "reason": "compromised"},
        follow=True,
    )
    assert "less than 7 days ago" in response.content.decode()
    assert _reload(w["auditor"]).is_active


# --- A suspension carried over a demo reseed, suspender unknown (BUG-004) -------------------


def _carried(subject, *, emergency=True, by=None):
    User.objects.filter(pk=subject.pk).update(is_active=False)
    return LoginStatusEvent.objects.create(
        subject=subject,
        kind=LoginEventKind.SUSPENDED,
        reason="compromised",
        note="Carried over from before the demo reset.",
        emergency=emergency,
        expires_at=timezone.now() + timedelta(hours=5) if emergency else None,
        by=by,
        suspender_unknown=by is None,
        switched_off=True,
    )


def test_a_carried_suspension_with_an_unknown_suspender_needs_two_to_confirm(rf, w):
    event = _carried(w["auditor"])
    suspension.confirm(event, actor=w["b"], request=_req(rf, w["b"]))
    state = suspension.state_of(w["auditor"])
    assert state.waiting_confirmation and len(state.confirmations) == 1
    first = AuditEvent.objects.get(action="login.suspension_confirmed")
    assert first.metadata["first_of_two"] is True and first.actor_id == w["b"].pk
    with pytest.raises(suspension.SuspensionError, match="confirmed it already"):
        suspension.confirm(event, actor=w["b"], request=_req(rf, w["b"]))
    # b is no longer asked; c is.
    assert all(e.pk != event.pk for _s, e, _n in suspension.waiting_for(w["b"]))
    assert ("confirm", event.pk) in {(s, e.pk) for s, e, _n in suspension.waiting_for(w["c"])}
    # One confirmation is not enough: it still lifts by itself on time.
    assert suspension.auto_lift_expired(now=timezone.now() + timedelta(hours=4)) == 0
    suspension.confirm(event, actor=w["c"], request=_req(rf, w["c"]))
    state = suspension.state_of(w["auditor"])
    assert not state.waiting_confirmation and state.confirmation.by_id == w["c"].pk
    assert suspension.auto_lift_expired(now=timezone.now() + timedelta(hours=6)) == 0
    assert not _reload(w["auditor"]).is_active


def test_one_confirmation_of_a_carried_suspension_still_lifts_by_itself(rf, w):
    event = _carried(w["auditor"])
    suspension.confirm(event, actor=w["b"], request=_req(rf, w["b"]))
    assert suspension.auto_lift_expired(now=timezone.now() + timedelta(hours=6)) == 1
    assert _reload(w["auditor"]).is_active


def test_at_high_a_carried_suspension_with_an_unknown_suspender_needs_two_to_lift(rf, w):
    security_level.set_initial("high")
    event = _carried(w["auditor"])
    row = suspension.lift(event, actor=w["b"], request=_req(rf, w["b"]))
    assert row.kind == LoginEventKind.LIFT_AGREED
    assert suspension.state_of(w["auditor"]).suspended and not _reload(w["auditor"]).is_active
    assert AuditEvent.objects.get(action="login.suspension_lift_agreed").actor_id == w["b"].pk
    with pytest.raises(suspension.SuspensionError, match="agreed to lift it already"):
        suspension.lift(event, actor=w["b"], request=_req(rf, w["b"]))
    row = suspension.lift(event, actor=w["c"], request=_req(rf, w["c"]))
    assert row.kind == LoginEventKind.LIFTED and _reload(w["auditor"]).is_active


def test_at_medium_one_board_member_lifts_a_carried_suspension(rf, w):
    event = _carried(w["auditor"])
    row = suspension.lift(event, actor=w["b"], request=_req(rf, w["b"]))
    assert row.kind == LoginEventKind.LIFTED and _reload(w["auditor"]).is_active


def test_a_carried_suspension_by_a_kept_suspender_stays_theirs(rf, w):
    """The suspender carried over: they still can't confirm it alone."""
    event = _carried(w["auditor"], by=w["a"])
    assert not event.suspender_unknown
    with pytest.raises(suspension.SuspensionError, match="second board member"):
        suspension.confirm(event, actor=w["a"], request=_req(rf, w["a"]))
    suspension.confirm(event, actor=w["b"], request=_req(rf, w["b"]))
    assert not suspension.state_of(w["auditor"]).waiting_confirmation


def test_in_setup_mode_one_board_member_confirms_a_carried_suspension_alone(rf, w):
    from core.models import SoloApproval

    setup_mode.start()
    event = _carried(w["auditor"])
    suspension.confirm(event, actor=w["b"], request=_req(rf, w["b"]))
    assert not suspension.state_of(w["auditor"]).waiting_confirmation
    assert SoloApproval.objects.filter(action=suspension.CONFIRM).count() == 1


def test_a_break_glass_lock_during_a_suspension_outlives_it(rf, w):
    """CodeRabbit sweep (signin-security F016): lifting, by a person or by the clock,
    never turns on a login the server locked while it was suspended."""
    from django.core.management import call_command

    def lock(user):
        call_command(
            "breakglass_lock_user",
            actor=w["sysadmin"].email,
            reason="Compromised account, locked on the server",
            user=user.pk,
        )

    event = _suspend(rf, w["a"], w["owner"])
    lock(w["owner"])
    suspension.lift(event, actor=w["a"], request=_req(rf, w["a"]))
    assert not _reload(w["owner"]).is_active
    assert suspension.switched_off_otherwise(_reload(w["owner"]))
    _suspend(rf, w["a"], w["auditor"])
    lock(w["auditor"])
    assert suspension.auto_lift_expired(now=timezone.now() + timedelta(hours=25)) == 1
    assert not _reload(w["auditor"]).is_active


def test_the_approver_count_is_made_again_under_one_lock(rf, w, monkeypatch):
    """CodeRabbit sweep (signin-security F017): another board member was suspended
    between the first count and this step."""
    answers = iter(["", "Nobody would be left."])
    locked = []
    monkeypatch.setattr(suspension, "emergency_refusal", lambda *a: next(answers))
    monkeypatch.setattr(suspension, "_floor_lock", lambda: locked.append(True))
    refused = AuditEvent.objects.filter(action="login.suspend_refused")
    before = refused.count()
    with pytest.raises(suspension.SuspensionError, match="Nobody would be left"):
        _suspend(rf, w["a"], w["b"])
    assert locked and _reload(w["b"]).is_active
    assert refused.count() == before + 1  # audited though its step was undone (SIR-6157)


def test_a_step_that_waited_for_its_own_actors_suspension_does_nothing(rf, w, monkeypatch):
    """Stand-in SIR-6157."""
    monkeypatch.setattr(
        suspension,
        "_floor_lock",
        lambda: type(w["a"]).objects.filter(pk=w["a"].pk).update(is_active=False),
    )
    with pytest.raises(suspension.SuspensionError, match="switched off meanwhile"):
        _suspend(rf, w["a"], w["auditor"])
    assert _reload(w["auditor"]).is_active
