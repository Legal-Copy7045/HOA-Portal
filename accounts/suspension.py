"""Suspend and remove a login (D-SUSPEND, owner 2026-12-03).

Logins are never deleted (``accounts.models.User``): "remove" switches a
login off for good, while the Person, their homes and every record stay.
``User.is_active`` is the one switch the sign-in and every session check
(Django refuses an inactive login's session, and ``policy.roles_for`` gives
it nothing); the append-only ``LoginStatusEvent`` rows say why, and the
state shown on the pages is read from them (:func:`state_of`).

The rules (owner's decisions, D-SUSPEND):

* **Suspend a homeowner-side login**: one board member, with a fresh
  passkey or app check. It signs the login out everywhere at once and blocks
  sign-in until lifted. No automatic lift.
* **Suspend a board or staff login** (a board seat or office, the manager,
  an ARC reviewer, the auditor, the sysadmin): one board member or the
  sysadmin, at once, with a fresh check, as an *emergency suspension*. It
  lifts by itself after 24 hours unless a second board member (not the one
  who suspended it, not the suspended person) confirms it, which makes it a
  normal suspension. Every board member and sysadmin is emailed at once
  (who, whom, when it lifts; never the reason), and the person too. In
  initial setup mode the suspender may confirm alone (D112).
* The sysadmin suspends only board and staff logins: the role has no owner
  data (``docs/claude/authorization.md``).
* **Lift**: a board member with a fresh check, never the suspended person or
  their household. For a board or staff login at the High security level,
  never the board member who suspended or confirmed it (alone in setup mode).
* **Remove**: one board member proposes with a reason, a different board
  member approves, both with a fresh check, at every security level
  (its approval rule, ``core.approval_rules``, D181; by default); alone only in initial setup mode
  (D112). A proposal lapses after 7 days.
* Never one's own login, never someone in one's own household (own matters,
  D65); the manager never decides.
* **The last approvers**: nothing but an emergency suspension (which lifts
  by itself) may leave fewer than two board members with an active login and
  a passkey or app; confirming such a suspension and removing such a login
  are refused. An emergency suspension itself is refused if, after it, no
  board member other than the suspender would be left with an active login
  and a passkey or app, so a second person can always confirm or lift it
  (BUG-002, SEC-002; a sysadmin can never leave the board with nobody able
  to lift). Alone only in initial setup mode, by a board member.
* **Cool-down**: for 7 days after an emergency suspension of a login ends
  (lifted or lifted by itself), the person who made it may not emergency-
  suspend that login again; another board member takes that step (BUG-002).
* **Switched off by other means** (the server's break-glass lock): such a
  login can't be suspended, and a lift switches on only a login its own
  suspension switched off (``switched_off``; BUG-001).
* **A suspension carried over a demo reseed** keeps its suspender when that
  login is kept; when it is not, nobody counts as "not the suspender": two
  board members confirm it, and at the High level two lift it (BUG-004).

Votes and ballots already cast are untouched. Audited with ids only.
"""

from __future__ import annotations

import contextlib
import logging
from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Exists, OuterRef
from django.urls import reverse
from django.utils import timezone

from accounts.models import LoginEventKind, LoginReason, LoginStatusEvent, User
from core import conflicts, policy
from core.policy import SYSTEM, invalidate_roles, require, roles_for
from core.scoping import system_access

logger = logging.getLogger(__name__)

SUSPEND = "login.suspend"
CONFIRM = "login.suspend_confirm"
LIFT = "login.lift"
PROPOSE = "login.remove_propose"
APPROVE = "login.remove_approve"
VIEW = "login.suspensions_view"

EMERGENCY_HOURS = 24
PROPOSAL_DAYS = 7
COOL_DOWN_DAYS = 7
MIN_APPROVERS = 2
AREA = "login_suspension"

# Kinds that end a suspension or a proposal.
_ENDS_SUSPENSION = (LoginEventKind.LIFTED, LoginEventKind.AUTO_LIFTED)
_ENDS_PROPOSAL = (
    LoginEventKind.REMOVAL_APPROVED,
    LoginEventKind.REMOVAL_DECLINED,
    LoginEventKind.REMOVAL_LAPSED,
)


class SuspensionError(ValueError):
    """A refusal; the message is safe to show."""


class SuspensionFreshCheckNeeded(SuspensionError):
    """A fresh passkey or authenticator check is needed first."""


# --- State -------------------------------------------------------------------------------


@dataclass
class State:
    removed: LoginStatusEvent | None = None
    suspension: LoginStatusEvent | None = None
    confirmation: LoginStatusEvent | None = None
    proposal: LoginStatusEvent | None = None
    # Every confirmation and agreement to lift of the open suspension (a
    # carried-over one with an unknown suspender needs two of each).
    confirmations: tuple = ()
    lift_agreements: tuple = ()

    @property
    def suspended(self) -> bool:
        return self.suspension is not None

    @property
    def waiting_confirmation(self) -> bool:
        """An emergency suspension nobody has confirmed yet."""
        return bool(self.suspension and self.suspension.emergency and not self.confirmation)

    @property
    def lifts_at(self):
        return self.suspension.expires_at if self.waiting_confirmation else None

    @property
    def needs_two(self) -> bool:
        """A carried-over suspension whose suspender is not known."""
        return bool(self.suspension and self.suspension.suspender_unknown)


def _completing(rows, needs_two: bool):
    """The row that completes a step: the first one, or for a carried-over
    suspension with an unknown suspender the second by a different board
    member (or one completed alone in initial setup mode)."""
    if not needs_two:
        return rows[0] if rows else None
    first = None
    for r in rows:
        if r.alone:
            return r
        if first is None:
            first = r
        elif r.by_id != first.by_id:
            return r
    return None


def _state_from(events, now=None) -> State:
    """The state from one login's events (any order)."""
    now = now or timezone.now()
    rows = sorted(events, key=lambda e: (e.at, e.pk))
    referred: dict[int, list[LoginStatusEvent]] = {}
    for e in rows:
        if e.refers_to_id:
            referred.setdefault(e.refers_to_id, []).append(e)
    state = State()
    for e in rows:
        follow = referred.get(e.pk, [])
        if e.kind == LoginEventKind.REMOVAL_APPROVED and state.removed is None:
            state.removed = e
        elif e.kind == LoginEventKind.SUSPENDED:
            if not any(f.kind in _ENDS_SUSPENSION for f in follow):
                state.suspension = e
                state.confirmations = tuple(f for f in follow if f.kind == LoginEventKind.CONFIRMED)
                state.lift_agreements = tuple(
                    f for f in follow if f.kind == LoginEventKind.LIFT_AGREED
                )
                state.confirmation = _completing(state.confirmations, e.suspender_unknown)
        elif e.kind == LoginEventKind.REMOVAL_PROPOSED:
            open_ = not any(f.kind in _ENDS_PROPOSAL for f in follow)
            if open_ and e.at > now - lapse_after():
                state.proposal = e
    if state.removed is not None:
        state.proposal = None
    return state


def _events(user_ids) -> list[LoginStatusEvent]:
    with system_access("login state"):
        return list(
            LoginStatusEvent.objects.filter(subject_id__in=list(user_ids)).select_related(
                "by__person"
            )
        )


def state_of(user) -> State:
    if user is None or getattr(user, "pk", None) is None:
        return State()
    return _state_from(_events([user.pk]))


def states_for(user_ids) -> dict[int, State]:
    """Each login's state, in one query (lists)."""
    by_user: dict[int, list] = {}
    for e in _events(set(user_ids)):
        by_user.setdefault(e.subject_id, []).append(e)
    return {uid: _state_from(by_user.get(uid, [])) for uid in set(user_ids)}


def is_staff_login(user) -> bool:
    """A login with a board seat or office, or the manager, ARC reviewer,
    auditor or sysadmin role (what the records give it, suspended or not)."""
    roles = policy.held_roles(user)
    return bool(roles.groups & policy.PRIVILEGED_GROUPS or roles.offices)


def _person(user):
    from community.models import Person

    with system_access("login suspension: the person"):
        return Person.objects.filter(user_id=user.pk).first()


def _by(actor):
    return None if actor is SYSTEM else actor


def name_of(user) -> str:
    if user is None or user is SYSTEM:
        return "the portal"
    person = _person(user)
    return person.display_name if person else "a login"


# --- Refusals ----------------------------------------------------------------------------


def party_refusal(actor, subject) -> str:
    """Why ``actor`` may take no step on ``subject``'s login (their own, or
    someone in their own household: own matters, D65), or ""."""
    if actor is SYSTEM or actor is None:
        return ""
    if actor.pk == subject.pk:
        return "This is your own login: another board member handles it."
    person = _person(subject)
    if person is not None:
        if roles_for(actor).person_id == person.pk:
            return "This is your own login: another board member handles it."
        if conflicts.shares_a_home(actor, person):
            return (
                "This login belongs to someone in your own household, so another board "
                "member handles it."
            )
    return ""


def _refuse_party(actor, request, subject) -> None:
    words = party_refusal(actor, subject)
    if words:
        conflicts.audit_refusal(actor, _person(subject) or subject, area=AREA, request=request)
        raise SuspensionError(words)
    person = _person(subject)
    if person is not None:  # the sole board member's own household (D177)
        conflicts.record_own_step(
            actor, person, area=AREA, action="party", request=request, household=True
        )


def approvers_left(subject) -> int:
    """Board members (a current seat) other than ``subject`` whose login is
    active, not suspended or removed, and has a passkey or app."""
    return _approvers({subject.pk})


def _approvers(exclude_user_ids) -> int:
    """Board members (a current seat) whose login is active and has a
    passkey or app, leaving out ``exclude_user_ids``."""
    from accounts import new_methods
    from community.models import BoardSeat

    with system_access("login suspension: approvers left"):
        user_ids = set(
            BoardSeat.objects.active()
            .filter(person__user__is_active=True)
            .exclude(person__user_id__in=list(exclude_user_ids))
            .values_list("person__user_id", flat=True)
        )
        users = list(User.objects.filter(pk__in=user_ids))
    # Only a passkey or app that lifts the elevation guard counts (CodeRabbit
    # sweep): one still in its 24-hour wait or unconfirmed can't confirm or
    # lift a suspension, so it never keeps the floor.
    count = 0
    for user in users:
        left_out = new_methods.guard_excluded_ids(user)
        if any(pk not in left_out for pk, *_rest in new_methods.strong_rows(user)):
            count += 1
    return count


def emergency_refusal(actor, subject, request=None) -> str:
    """Why ``actor`` may not emergency-suspend ``subject``'s board or staff
    login now, or "" (BUG-002, SEC-002; besides the permission and own
    matters):

    * after it, at least one board member other than the suspender (and the
      suspended) must be left with an active login and a passkey or app, so
      a second person can always confirm or lift it; a sysadmin is never a
      board member, so a sysadmin can never leave the board with nobody able
      to lift. Alone only in initial setup mode, by a board member (who then
      confirms and lifts alone);
    * for 7 days after an emergency suspension of this login by ``actor``
      ended, ``actor`` does not suspend it again: another board member takes
      that step."""
    if actor is SYSTEM or actor is None:
        return ""
    if _cool_down_until(actor, subject) is not None:
        return (
            f"Your emergency suspension of this login ended less than {COOL_DOWN_DAYS} days ago. "
            "For now another board member suspends it (and a second board member confirms it), "
            "so one person can't keep a login switched off by suspending it again and again."
        )
    if _approvers({actor.pk, subject.pk}) >= 1:
        return ""
    if _alone_ok(actor, request):
        return ""
    return (
        "This would leave no board member other than you with an active login and a passkey or "
        "app, so nobody could confirm or lift the suspension. Another board member must be able "
        "to sign in first."
    )


def _cool_down_until(actor, subject):
    """When ``actor``'s cool-down on ``subject`` ends, or None."""
    since = timezone.now() - timedelta(days=COOL_DOWN_DAYS)
    with system_access("login suspension: cool-down"):
        ended = (
            LoginStatusEvent.objects.filter(
                subject_id=subject.pk,
                kind__in=_ENDS_SUSPENSION,
                at__gt=since,
                refers_to__kind=LoginEventKind.SUSPENDED,
                refers_to__emergency=True,
                refers_to__by_id=actor.pk,
            )
            .order_by("-at")
            .values_list("at", flat=True)
            .first()
        )
    return ended + timedelta(days=COOL_DOWN_DAYS) if ended else None


def switched_off_otherwise(user, state: State | None = None) -> bool:
    """Switched off with no open suspension and not removed: the server's
    break-glass lock (BUG-001). Shown as "Switched off"; never suspended."""
    if user is None or user.is_active:
        return False
    state = state or state_of(user)
    return not state.suspended and state.removed is None


def last_approver_refusal(subject) -> str:
    """Refuse a lasting suspension or a removal of a board member's login
    that would leave fewer than two board members able to approve things."""
    if policy.BOARD not in policy.held_roles(subject).groups:
        return ""
    if approvers_left(subject) >= MIN_APPROVERS:
        return ""
    return (
        "This would leave fewer than two board members with an active login and a passkey "
        "or app, and second approvals would stop. Only an emergency suspension (it lifts by "
        "itself after 24 hours) is possible until another board member can sign in."
    )


# Their approval rules (D181, core.approval_rules).
CONFIRM_RULE = "accounts.suspension_confirm"
LIFT_RULE = "accounts.suspension_lift"
REMOVE_RULE = "accounts.login_remove"


def _require_fresh(actor, request, rule: str = CONFIRM_RULE) -> None:
    """Every step but declining a removal asks a fresh passkey or app check
    (D168: a sign-in power taken or given back), as its approval rule says."""
    if actor is SYSTEM:
        return
    from core import approval_rules, fresh_mfa

    if approval_rules.fresh_on(rule):
        fresh_mfa.require(
            request, error=SuspensionFreshCheckNeeded, seconds=approval_rules.fresh_seconds(rule)
        )


def _reason(value: str) -> str:
    if value not in LoginReason.values:
        raise SuspensionError("Choose a reason.")
    return value


def _is_board(actor) -> bool:
    return actor is SYSTEM or roles_for(actor).has(policy.BOARD)


def _alone_ok(actor, request, rule: str = CONFIRM_RULE, started_at=None) -> str:
    """The step's approval rule lets ``actor`` complete it alone (its value,
    setup mode or the sole board member): the basis, or ""."""
    from core import approval_rules

    return approval_rules.alone(rule, actor, request, started_at=started_at)


def _alone_refusal(words: str, rule: str = CONFIRM_RULE) -> str:
    from core import approval_rules

    return approval_rules.refusal(rule, words)


def approval_rules_fallback(rule, actor, request, started_at=None) -> str:
    """Only the fallbacks (setup mode, the sole board member, the wait):
    lifting's refusal already reflects the rule's value."""
    from core import approval_rules

    return approval_rules.fallback(rule, actor, request, started_at=started_at)


def _record_alone(rule, actor, request, action, row, basis) -> None:
    from core import approval_rules

    approval_rules.record_alone(rule, actor, request, action, row, basis=basis)


# --- The switch ----------------------------------------------------------------------------


def _locked(subject_pk) -> User:
    """The login row, locked for this transaction (the events are append-only
    and never row-locked, ``core.locks``)."""
    return User.objects.select_for_update().get(pk=subject_pk)


def _floor_lock() -> None:
    """One change at a time to how many board members can sign in: taken before the
    login's row, then the count is made again (CodeRabbit sweep signin-security F017:
    two steps at once each counted the other's login as still there)."""
    from core.locks import lock

    lock(LoginStatusEvent, 0)


def _locked_on_the_server(user: User, since) -> bool:
    """The break-glass command locked this login after ``since``: ending a suspension
    never undoes that lock (CodeRabbit sweep signin-security F016)."""
    from audit.models import AuditEvent

    return AuditEvent.objects.filter(
        action="sysadmin.breakglass",
        metadata__command="breakglass_lock_user",
        metadata__target_id=str(user.pk),
        occurred_at__gte=since,
    ).exists()


def _switches_on(user: User, suspension: LoginStatusEvent) -> bool:
    """Whether ending ``suspension`` turns the login on again: only when this
    suspension switched it off (BUG-001) and nothing else has since."""
    return (
        not user.is_active
        and suspension.switched_off
        and not _locked_on_the_server(user, suspension.at)
    )


def _switch_off(user: User) -> None:
    """Off, and signed out everywhere at once (as the break-glass lock)."""
    user.is_active = False
    user.session_generation += 1
    user.save(update_fields=["is_active", "session_generation"])
    invalidate_roles()


def _switch_on(user: User, suspension: LoginStatusEvent) -> None:
    """On again, only if this suspension switched it off (BUG-001): a login
    that was already off when it started (the break-glass lock) stays off."""
    if not _switches_on(user, suspension):
        return
    user.is_active = True
    user.save(update_fields=["is_active"])
    invalidate_roles()


def _audit(action, *, actor, request, event, metadata, outcome="success") -> None:
    from audit.services import record_event

    record_event(
        action,
        actor=None if actor is SYSTEM else actor,
        request=request,
        target=event,
        outcome=outcome,
        metadata={"event_id": event.pk, "subject_id": event.subject_id, **metadata},
    )


# --- Emails (never the reason or the note) ---------------------------------------------------


def _staff_emails(*, leave_out: User | None = None) -> list[str]:
    from community.services import board_emails
    from core.health import sysadmin_emails

    emails = set(board_emails()) | set(sysadmin_emails())
    if leave_out is not None:
        emails.discard(leave_out.email)
    return sorted(emails)


def _when(at) -> str:
    return timezone.localtime(at).strftime("%B %-d, %Y at %-I:%M %p")


def _link() -> str:
    return f"{settings.PORTAL_BASE_URL}{reverse('suspended_logins')}"


def _site() -> str:
    from core.site_name import short_name

    return short_name()


def _tell_staff(subject_line: str, body: str, *, subject: User, urgent: bool = False) -> None:
    from comms.notify import send_now

    send_now(
        _staff_emails(leave_out=subject),
        subject=subject_line,
        body=f"{body}\n\n{_link()}\n\n-- \n{settings.SITE_NAME}",
        board=True,
        urgent=urgent,
        area="People and roles",
    )


def _tell_person(subject: User, subject_line: str, body: str) -> None:
    from comms import mailhold
    from comms.notify import send_now

    if not subject.email:
        return
    with mailhold.security_notice():
        send_now(
            [subject.email],
            subject=f"[{_site()}] {subject_line}",
            body=f"{body}\n\n-- \n{settings.SITE_NAME}",
        )


def _notify_suspended(event: LoginStatusEvent, actor) -> None:
    subject = event.subject
    who, whom, when = name_of(actor), name_of(subject), _when(event.at)
    if event.emergency:
        _tell_staff(
            "Emergency suspension of a board or staff login",
            f"{who} suspended the login of {whom} on {when}, as an emergency. "
            f"They are signed out everywhere and can't sign in.\n\n"
            f"Unless a second board member confirms it, the suspension lifts by itself on "
            f"{_when(event.expires_at)}. Confirm or lift it on Suspended logins.",
            subject=subject,
            urgent=True,
        )
    else:
        _tell_staff(
            "A login was suspended",
            f"{who} suspended the login of {whom} on {when}. It stays suspended until a board "
            "member lifts it on Suspended logins.",
            subject=subject,
        )
    _tell_person(
        subject,
        "Your login was suspended",
        f"Your {_site()} account was suspended on {when}, and you were signed out. "
        "You can't sign in until the board lifts the suspension.\n\n"
        "If you don't know why, please contact the board.",
    )


# --- Suspend, confirm, lift ----------------------------------------------------------------


def suspend(subject: User, *, actor, reason: str, note: str = "", request=None):
    """Suspend ``subject``'s login at once. A board or staff login's
    suspension is an emergency one (lifts by itself after 24 hours unless
    confirmed)."""
    require(actor, SUSPEND, request=request)
    _refuse_party(actor, request, subject)
    staff = is_staff_login(subject)
    if not staff and not _is_board(actor):
        raise SuspensionError(
            "A sysadmin suspends only board and staff logins; the board suspends a homeowner's."
        )
    reason = _reason(reason)
    if staff:
        # Before the step's transaction, so the audit of a refusal stays.
        words = emergency_refusal(actor, subject, request)
        if words:
            _audit_refused(actor, request, subject, words)
            raise SuspensionError(words)
    _require_fresh(actor, request)
    with _refusal_audited(actor, request, subject):
        if staff:
            _floor_lock()
            words = _actor_gone(actor) or emergency_refusal(actor, subject, request)
            if words:
                raise _Refused(words)
        user = _locked(subject.pk)
        state = state_of(user)
        if state.removed:
            raise SuspensionError("This login was removed.")
        if state.suspended:
            raise SuspensionError("This login is already suspended.")
        if not user.is_active:
            raise SuspensionError(
                "This login is already switched off by other means, so there is nothing to suspend."
            )
        now = timezone.now()
        event = LoginStatusEvent.objects.create(
            subject=user,
            kind=LoginEventKind.SUSPENDED,
            reason=reason,
            note=(note or "").strip()[:300],
            emergency=staff,
            expires_at=now + timedelta(hours=EMERGENCY_HOURS) if staff else None,
            by=None if actor is SYSTEM else actor,
            at=now,
            switched_off=True,  # it was on (checked above, row locked)
        )
        _switch_off(user)
        _audit(
            "login.suspended",
            actor=actor,
            request=request,
            event=event,
            metadata={"emergency": staff, "reason": reason},
        )
        _notify_suspended(event, None if actor is SYSTEM else actor)
    return event


def _audit_refused(actor, request, user, words: str) -> None:
    """A refused emergency suspension (the floor or the cool-down) is
    audited with ids only, before the step's transaction."""
    from audit.services import record_event

    why = "cool_down" if "ended less than" in words else "last_approvers"
    if "switched off meanwhile" in words:
        why = "actor_off"
    record_event(
        "login.suspend_refused",
        actor=actor,
        request=request,
        outcome="denied",
        metadata={"subject_id": user.pk, "why": why},
    )


class _Refused(SuspensionError):
    """Refused inside the step's transaction: audited once it is undone."""


@contextlib.contextmanager
def _refusal_audited(actor, request, user):
    try:
        with transaction.atomic():
            yield
    except _Refused as exc:
        _audit_refused(actor, request, user, str(exc))
        raise


def _actor_gone(actor) -> str:
    """Read after ``_floor_lock``: a step that waited for the one switching
    its own actor's login off does nothing (stand-in SIR-6157)."""
    if actor is SYSTEM or User.objects.filter(pk=actor.pk, is_active=True).exists():
        return ""
    return "Your own login was switched off meanwhile."


def _suspension(event_pk: int):
    with system_access("login suspension"):
        return LoginStatusEvent.objects.select_related("subject").get(
            pk=event_pk, kind=LoginEventKind.SUSPENDED
        )


def confirm(event: LoginStatusEvent, *, actor, request=None):
    """A second board member confirms an emergency suspension: it no longer
    lifts by itself."""
    require(actor, CONFIRM, second=True, request=request)
    event = _suspension(event.pk)
    subject = event.subject
    _refuse_party(actor, request, subject)
    alone = ""
    if actor is not SYSTEM and event.by_id == actor.pk:
        alone = _alone_ok(actor, request)
        if not alone:
            raise SuspensionError(
                _alone_refusal(
                    "A second board member, not the one who suspended it, must confirm it."
                )
            )
    elif actor is not SYSTEM and event.suspender_unknown:
        # setup mode: one board member completes it (D112), or the rule's value
        alone = _alone_ok(actor, request)
    words = last_approver_refusal(subject)
    if words:
        raise SuspensionError(words)
    _require_fresh(actor, request)
    with transaction.atomic():
        _floor_lock()
        words = _actor_gone(actor) or last_approver_refusal(subject)
        if words:
            raise SuspensionError(words)
        user = _locked(subject.pk)
        state = state_of(user)
        if state.suspension is None or state.suspension.pk != event.pk:
            raise SuspensionError("This suspension has already ended.")
        if not state.waiting_confirmation:
            raise SuspensionError("This suspension is already confirmed.")
        if event.expires_at and event.expires_at <= timezone.now():
            raise SuspensionError("This suspension has run out and is lifting by itself.")
        if actor is not SYSTEM and any(c.by_id == actor.pk for c in state.confirmations):
            raise SuspensionError(
                "You confirmed it already. Who suspended it isn't known (it was carried over "
                "from before the demo reset), so a second board member must confirm it too."
            )
        row = LoginStatusEvent.objects.create(
            subject=user,
            kind=LoginEventKind.CONFIRMED,
            refers_to=event,
            by=_by(actor),
            alone=bool(alone),
        )
        if state.needs_two and not alone and not state.confirmations:
            # The first of two (BUG-004): it still lifts by itself unless a
            # second board member confirms it too.
            _audit(
                "login.suspension_confirmed",
                actor=actor,
                request=request,
                event=row,
                metadata={"suspension_id": event.pk, "alone": False, "first_of_two": True},
            )
            return row
        if alone:
            _record_alone(CONFIRM_RULE, actor, request, CONFIRM, row, alone)
        _audit(
            "login.suspension_confirmed",
            actor=actor,
            request=request,
            event=row,
            metadata={"suspension_id": event.pk, "alone": bool(alone)},
        )
        _tell_staff(
            "An emergency suspension was confirmed",
            f"{name_of(actor)} confirmed the emergency suspension of {name_of(user)}'s login on "
            f"{_when(row.at)}. It no longer lifts by itself; a board member lifts it when it is "
            "safe.",
            subject=user,
        )
    return row


def lift_refusal(actor, event: LoginStatusEvent, state: State | None = None) -> str:
    """Why ``actor`` may not lift this suspension (besides the permission
    and own matters), or "": at the High security level a board or staff
    login's suspension is lifted by someone who neither suspended nor
    confirmed it (its approval rule, D181: "one who did not start it")."""
    from core import approval_rules

    if actor is SYSTEM or not approval_rules.needs_second(LIFT_RULE):
        return ""
    if not (event.emergency or is_staff_login(event.subject)):
        return ""
    state = state or state_of(event.subject)
    deciders = {event.by_id}
    deciders |= {c.by_id for c in state.confirmations}
    if actor.pk in deciders:
        return (
            "A board member who didn't suspend or confirm it lifts a board or staff login's "
            "suspension."
        )
    if event.suspender_unknown and any(a.by_id == actor.pk for a in state.lift_agreements):
        return (
            "You agreed to lift it already. Who suspended it isn't known (it was carried over "
            "from before the demo reset), so a second board member lifts it."
        )
    return ""


def lift_needs_a_second(actor, event: LoginStatusEvent, state: State | None = None) -> bool:
    """At the High level, a board or staff login's carried-over suspension
    whose suspender is unknown is lifted by two board members (BUG-004):
    True while ``actor``'s lift would only be the first of two."""
    from core import approval_rules

    if actor is SYSTEM or not event.suspender_unknown or not approval_rules.needs_second(LIFT_RULE):
        return False
    if not (event.emergency or is_staff_login(event.subject)):
        return False
    state = state or state_of(event.subject)
    return not any(a.by_id != actor.pk for a in state.lift_agreements)


def lift(event: LoginStatusEvent, *, actor, request=None):
    """Lift a suspension: the login can sign in again."""
    require(actor, LIFT, request=request)
    event = _suspension(event.pk)
    subject = event.subject
    _refuse_party(actor, request, subject)
    alone = ""
    words = lift_refusal(actor, event)
    if words:
        alone = approval_rules_fallback(LIFT_RULE, actor, request, started_at=event.at)
        if not alone:
            raise SuspensionError(_alone_refusal(words, LIFT_RULE))
    _require_fresh(actor, request, LIFT_RULE)
    with transaction.atomic():
        user = _locked(subject.pk)
        state = state_of(user)
        if state.removed:
            raise SuspensionError("This login was removed; it can't be switched back on.")
        if state.suspension is None or state.suspension.pk != event.pk:
            raise SuspensionError("This suspension has already ended.")
        if not alone and lift_needs_a_second(actor, event, state):
            if any(a.by_id == actor.pk for a in state.lift_agreements):
                raise SuspensionError(lift_refusal(actor, event, state))
            row = LoginStatusEvent.objects.create(
                subject=user, kind=LoginEventKind.LIFT_AGREED, refers_to=event, by=_by(actor)
            )
            _audit(
                "login.suspension_lift_agreed",
                actor=actor,
                request=request,
                event=row,
                metadata={"suspension_id": event.pk},
            )
            return row
        row = LoginStatusEvent.objects.create(
            subject=user,
            kind=LoginEventKind.LIFTED,
            refers_to=event,
            by=_by(actor),
            alone=bool(alone),
        )
        if alone:
            _record_alone(LIFT_RULE, actor, request, LIFT, row, alone)
        switched_on = _switches_on(user, event)
        _switch_on(user, event)
        _audit(
            "login.suspension_lifted",
            actor=actor,
            request=request,
            event=row,
            metadata={
                "suspension_id": event.pk,
                "alone": bool(alone),
                "switched_on": switched_on,
            },
        )
        if switched_on:
            _tell_staff(
                "A login's suspension was lifted",
                f"{name_of(actor)} lifted the suspension of {name_of(user)}'s login on "
                f"{_when(row.at)}. They can sign in again.",
                subject=user,
            )
            _tell_person(
                user,
                "Your login works again",
                f"Good news: your {_site()} account is working again. The suspension was "
                f"lifted on {_when(row.at)}, and you can sign in as before.",
            )
        else:
            _tell_staff(
                "A login's suspension was lifted",
                f"{name_of(actor)} lifted the suspension of {name_of(user)}'s login on "
                f"{_when(row.at)}. The login stays switched off: it was also switched off by "
                "other means.",
                subject=user,
            )
    return row


# --- Remove (two people) ---------------------------------------------------------------------


def propose_removal(subject: User, *, actor, reason: str, note: str = "", request=None):
    """One board member proposes removing a login for good; a different
    board member approves."""
    require(actor, PROPOSE, request=request)
    _refuse_party(actor, request, subject)
    reason = _reason(reason)
    words = last_approver_refusal(subject)
    if words:
        raise SuspensionError(words)
    _require_fresh(actor, request, REMOVE_RULE)
    with transaction.atomic():
        user = _locked(subject.pk)
        state = state_of(user)
        if state.removed:
            raise SuspensionError("This login was removed already.")
        if state.proposal:
            raise SuspensionError("A removal of this login is already waiting for approval.")
        row = LoginStatusEvent.objects.create(
            subject=user,
            kind=LoginEventKind.REMOVAL_PROPOSED,
            reason=reason,
            note=(note or "").strip()[:300],
            by=_by(actor),
        )
        _audit(
            "login.removal_proposed",
            actor=actor,
            request=request,
            event=row,
            metadata={"reason": reason},
        )
        _tell_staff(
            "Removing a login was proposed",
            f"{name_of(actor)} proposed removing the login of {name_of(user)} for good. "
            + removal_terms(row.at),
            subject=user,
        )
    return row


def proposer_may_approve(proposal, proposer) -> bool:
    """The proposer may approve their own removal proposal now: the rule
    lets the starter approve and its notice has ended, or a fallback applies
    (the fresh check is asked when they press Approve)."""
    from core import approval_rules

    return approval_rules.starter_could_finish(REMOVE_RULE, proposer, started_at=proposal.at)


def suspender_may_confirm(event, suspender) -> bool:
    """Whoever made this emergency suspension may confirm it alone, once the
    fresh check asked on the click is done (D-CHECK-ASKED)."""
    from core import approval_rules

    return (
        event.by_id == suspender.pk
        and policy.can(suspender, CONFIRM, second=True)
        and approval_rules.starter_could_finish(CONFIRM_RULE, suspender)
        and not party_refusal(suspender, event.subject)
        and not last_approver_refusal(event.subject)
    )


def removal_terms(at) -> str:
    """Who may approve a removal, by its approval rule (D181)."""
    from core import approval_rules

    ends = approval_rules.notice_ends(REMOVE_RULE, at)
    if approval_rules.starter_may_approve(REMOVE_RULE) and ends is not None:
        return (
            f"The proposer may approve it from {_when(ends)} unless a board member declines it "
            "first on Suspended logins; another board member may approve it sooner."
        )
    return (
        f"A different board member approves or declines it within {PROPOSAL_DAYS} days on "
        "Suspended logins."
    )


def _proposal(event_pk: int):
    with system_access("login removal proposal"):
        return LoginStatusEvent.objects.select_related("subject").get(
            pk=event_pk, kind=LoginEventKind.REMOVAL_PROPOSED
        )


def decide_removal(proposal: LoginStatusEvent, *, decision: str, actor, request=None):
    """approve (a board member other than the proposer; alone only in
    initial setup mode) or decline (any board member, the proposer included)."""
    if decision not in ("approve", "decline"):
        raise SuspensionError("Choose approve or decline.")
    approve = decision == "approve"
    require(actor, APPROVE if approve else PROPOSE, second=approve or None, request=request)
    proposal = _proposal(proposal.pk)
    subject = proposal.subject
    _refuse_party(actor, request, subject)
    alone = ""
    if approve:
        if actor is not SYSTEM and proposal.by_id == actor.pk:
            alone = _alone_ok(actor, request, REMOVE_RULE, started_at=proposal.at)
            if not alone:
                from core import approval_rules

                raise SuspensionError(
                    approval_rules.refusal(
                        REMOVE_RULE,
                        "A different board member must approve your proposal.",
                        request=request,
                        started_at=proposal.at,
                    )
                )
        words = last_approver_refusal(subject)
        if words:
            raise SuspensionError(words)
        _require_fresh(actor, request, REMOVE_RULE)
    with transaction.atomic():
        if approve:
            _floor_lock()
            words = _actor_gone(actor) or last_approver_refusal(subject)
            if words:
                raise SuspensionError(words)
        user = _locked(subject.pk)
        state = state_of(user)
        if state.proposal is None or state.proposal.pk != proposal.pk:
            raise SuspensionError("This proposal was decided already or has lapsed.")
        kind = LoginEventKind.REMOVAL_APPROVED if approve else LoginEventKind.REMOVAL_DECLINED
        row = LoginStatusEvent.objects.create(
            subject=user, kind=kind, refers_to=proposal, by=_by(actor), alone=bool(alone)
        )
        if alone:
            _record_alone(REMOVE_RULE, actor, request, APPROVE, row, alone)
        if approve:
            _switch_off(user)
        _audit(
            "login.removal_decided",
            actor=actor,
            request=request,
            event=row,
            metadata={
                "proposal_id": proposal.pk,
                "decision": "approved" if approve else "declined",
                "alone": alone,
            },
        )
        if approve:
            _tell_staff(
                "A login was removed",
                f"{name_of(actor)} approved removing the login of {name_of(user)} on "
                f"{_when(row.at)}. It can't sign in again; their record and history stay.",
                subject=user,
            )
            _tell_person(
                user,
                "Your login was removed",
                f"Your {_site()} account was closed on {_when(row.at)}, and you can no "
                "longer sign in. Your records with the association stay as they are.\n\n"
                "If you don't know why, please contact the board.",
            )
    return row


# --- The worker ----------------------------------------------------------------------------


def _open_q(kinds):
    return ~Exists(
        LoginStatusEvent.objects.unscoped("login: ended").filter(
            refers_to=OuterRef("pk"), kind__in=kinds
        )
    )


def auto_lift_expired(now=None) -> int:
    """Lift every emergency suspension nobody confirmed within 24 hours
    (the worker, every 5 minutes). Returns how many."""
    now = now or timezone.now()
    with system_access("login: expired emergency suspensions"):
        due = list(
            LoginStatusEvent.objects.filter(
                kind=LoginEventKind.SUSPENDED, emergency=True, expires_at__lte=now
            )
            .filter(_open_q(list(_ENDS_SUSPENSION)))
            .values_list("pk", "subject_id")
        )
    done = 0
    for pk, subject_id in due:
        with transaction.atomic(), system_access("login: automatic lift"):
            user = _locked(subject_id)
            state = state_of(user)
            if (
                state.suspension is None
                or state.suspension.pk != pk
                or not (state.waiting_confirmation)
            ):
                continue
            row = LoginStatusEvent.objects.create(
                subject=user, kind=LoginEventKind.AUTO_LIFTED, refers_to_id=pk, by=None
            )
            switched_on = not state.removed and _switches_on(user, state.suspension)
            if switched_on:
                _switch_on(user, state.suspension)
            _audit(
                "login.suspension_auto_lifted",
                actor=SYSTEM,
                request=None,
                event=row,
                metadata={"suspension_id": pk, "switched_on": switched_on},
            )
            if switched_on:
                _tell_staff(
                    "An emergency suspension lifted by itself",
                    f"Nobody confirmed the emergency suspension of {name_of(user)}'s login "
                    f"within {EMERGENCY_HOURS} hours, so it lifted by itself on "
                    f"{_when(row.at)}. They can sign in again.",
                    subject=user,
                )
                _tell_person(
                    user,
                    "Your login works again",
                    f"The suspension of your login to the {_site()} portal ended on "
                    f"{_when(row.at)}. You can sign in again as before.",
                )
            else:
                _tell_staff(
                    "An emergency suspension lifted by itself",
                    f"Nobody confirmed the emergency suspension of {name_of(user)}'s login "
                    f"within {EMERGENCY_HOURS} hours, so it ended on {_when(row.at)}. The login "
                    "stays switched off: it was already switched off by other means.",
                    subject=user,
                )
            done += 1
    return done


def lapse_after() -> timedelta:
    """A removal proposal lapses 7 days after it may first be approved: at
    once by another board member, or by the proposer after the approval
    rule's notice (D181; owner 2026-12-08: one board member + 7-day notice)."""
    from core import approval_rules

    return timedelta(days=PROPOSAL_DAYS) + timedelta(
        hours=approval_rules.wait_hours(REMOVE_RULE)
        if approval_rules.starter_may_approve(REMOVE_RULE)
        else 0
    )


def lapse_proposals(now=None) -> int:
    """Record the lapse of every removal proposal past ``lapse_after``."""
    now = now or timezone.now()
    with system_access("login: lapsed removal proposals"):
        due = list(
            LoginStatusEvent.objects.filter(
                kind=LoginEventKind.REMOVAL_PROPOSED,
                at__lte=now - lapse_after(),
            )
            .filter(_open_q(_ENDS_PROPOSAL))
            .values_list("pk", "subject_id")
        )
    done = 0
    for pk, subject_id in due:
        with transaction.atomic(), system_access("login: lapse"):
            _locked(subject_id)
            if LoginStatusEvent.objects.filter(refers_to_id=pk, kind__in=_ENDS_PROPOSAL).exists():
                continue
            row = LoginStatusEvent.objects.create(
                subject_id=subject_id, kind=LoginEventKind.REMOVAL_LAPSED, refers_to_id=pk
            )
            _audit(
                "login.removal_lapsed",
                actor=SYSTEM,
                request=None,
                event=row,
                metadata={"proposal_id": pk},
            )
            done += 1
    return done


# --- For pages -------------------------------------------------------------------------------


def staff_logins() -> list[tuple[User, str]]:
    """Board and staff logins (with names), for the sysadmin's form: the
    sysadmin sees no homeowner-side login."""
    from community.models import BoardSeat, OfficeHolding, Person, RoleAssignment

    with system_access("login suspension: staff logins"):
        ids = set(BoardSeat.objects.active().values_list("person_id", flat=True))
        ids |= set(OfficeHolding.objects.active().values_list("person_id", flat=True))
        ids |= set(
            RoleAssignment.objects.active()
            .filter(role__in=list(policy.PRIVILEGED_GROUPS))
            .values_list("person_id", flat=True)
        )
        people = list(
            Person.objects.filter(pk__in=ids, user__isnull=False)
            .select_related("user")
            .order_by("display_name")
        )
    return [(p.user, p.display_name) for p in people]


def staff_login(user_pk: int) -> User | None:
    for user, _name in staff_logins():
        if user.pk == user_pk:
            return user
    return None


@dataclass
class Row:
    user: User
    name: str
    person_id: int | None
    state: State
    # Filled by the page for the viewer.
    can_lift: bool = False
    lift_refusal: str = ""


def listing(viewer) -> dict:
    """Suspended logins, removals waiting and removed logins the viewer may
    see: the board everything, a sysadmin only board and staff logins."""
    from community.models import Person

    with system_access("suspended logins"):
        subject_ids = set(LoginStatusEvent.objects.values_list("subject_id", flat=True))
    if not policy.roles_for(viewer).has(policy.BOARD):
        subject_ids &= {u.pk for u, _ in staff_logins()}
    states = states_for(subject_ids)
    with system_access("suspended logins: names"):
        people = {p.user_id: p for p in Person.objects.filter(user_id__in=subject_ids)}
        users = {u.pk: u for u in User.objects.filter(pk__in=subject_ids)}
    rows = [
        Row(
            users[uid],
            getattr(people.get(uid), "display_name", "a login"),
            getattr(people.get(uid), "pk", None),
            st,
        )
        for uid, st in states.items()
        if uid in users
    ]
    rows.sort(key=lambda r: r.name.lower())
    return {
        "suspended": [r for r in rows if r.state.suspended and not r.state.removed],
        "removals": [r for r in rows if r.state.proposal is not None],
        "removed": [r for r in rows if r.state.removed is not None],
    }


def waiting_for(user) -> list[tuple[str, LoginStatusEvent, str]]:
    """Second-person steps waiting for this board member (My items):
    ("confirm", suspension, name) and ("approve", proposal, name). Never
    their own step, their own login or their household's."""
    if not getattr(user, "is_authenticated", False) or not roles_for(user).has(policy.BOARD):
        return []
    can_confirm = policy.can(user, CONFIRM, second=True)
    can_approve = policy.can(user, APPROVE, second=True)
    if not (can_confirm or can_approve):
        return []
    with system_access("login steps waiting"):
        candidates = list(
            LoginStatusEvent.objects.filter(
                kind__in=[LoginEventKind.SUSPENDED, LoginEventKind.REMOVAL_PROPOSED]
            )
            .exclude(by=user)
            .exclude(subject=user)
            .filter(_open_q([*_ENDS_SUSPENSION, *_ENDS_PROPOSAL]))
            .values_list("subject_id", flat=True)
        )
    if not candidates:
        return []
    out = []
    names = {}
    for uid, st in states_for(candidates).items():
        if st.removed:
            continue
        subject = None
        if (
            can_confirm
            and st.waiting_confirmation
            and st.suspension.by_id != user.pk
            and not any(c.by_id == user.pk for c in st.confirmations)
        ):
            subject = st.suspension.subject
            if not party_refusal(user, subject):
                names[uid] = names.get(uid) or name_of(subject)
                out.append(("confirm", st.suspension, names[uid]))
        if can_approve and st.proposal is not None and st.proposal.by_id != user.pk:
            subject = st.proposal.subject
            if not party_refusal(user, subject):
                names[uid] = names.get(uid) or name_of(subject)
                out.append(("approve", st.proposal, names[uid]))
    return out


def counts(user) -> dict:
    """For dashboards: how many logins are suspended, and how many steps
    wait for this board member."""
    if not policy.can(user, VIEW):
        return {}
    data = listing(user)
    return {"suspended": len(data["suspended"]), "waiting": len(waiting_for(user))}
