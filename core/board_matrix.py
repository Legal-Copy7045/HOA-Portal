"""Board permissions (D170, owner 2026-12-02): which board offices may take
each board action.

The matrix lists the board's own actions only (the actions in
``core.policy.PERMISSIONS`` that only the board holds) by five columns:
President, Vice President, Treasurer, Secretary and Director (a board member
holding no office). Every box is ticked by default, which is the portal's
behaviour before this decision, except the few actions in :data:`DEFAULTS`.
The board may only **narrow** an action to
certain offices; it can never give a power to anyone outside the board, and
nothing here shows or changes the owners', the manager's, ARC reviewers',
auditors' or the sysadmin's permissions.

Enforcement is in ``core.policy.can`` / ``require`` for a permission the actor
holds through the board alone (:func:`decide`). A board member none of whose
columns is ticked is refused, except the fallback, used when the action is
narrowed and

(a) every ticked office is vacant (no serving board member with a login holds
    it), or
(b) every holder of a ticked office is a party to the matter (their own
    matter, recused: ``core.conflicts.own_matter``), when the caller names the
    matter, or
(c) the item has waited longer than the governing rule
    ``board.permission_fallback_days`` (default 3, 1 to 14), when the caller
    passes the time it started waiting.

Then any board member may act; ``require`` audits it as
``board.permission_fallback`` (action, reason, ids only).

Two-person approvals keep two different people: the second approval of an
action whose first approval is narrowed may come from any board member (the
service passes ``second=True``), and the separate second-person actions are
locked open (:data:`LOCKED`). Saving refuses a matrix that would leave any
action to fewer than two serving board members with two-step sign-in
(:func:`problems`), unless every ticked office is vacant, where the fallback
gives the action to the whole board.

Changes: one board member proposes (fresh second-factor check), a second
board member agrees (fresh check; ``core.delayed``), then it takes effect at
once. The board is told at each step; every version is a new append-only
``core.BoardPermissionMatrix`` row, and going back is a new change.
"""

from __future__ import annotations

import contextlib
import datetime

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone

from core import policy

PRESIDENT, VICE_PRESIDENT, TREASURER, SECRETARY, DIRECTOR = (
    "president",
    "vice_president",
    "treasurer",
    "secretary",
    "director",
)
COLUMNS: tuple[tuple[str, str], ...] = (
    (PRESIDENT, "President"),
    (VICE_PRESIDENT, "Vice President"),
    (TREASURER, "Treasurer"),
    (SECRETARY, "Secretary"),
    (DIRECTOR, "Director"),
)
COLUMN_KEYS = tuple(k for k, _ in COLUMNS)
COLUMN_LABELS = dict(COLUMNS)
# Where an action starts when it isn't every board member's. The board changes it
# like any other box, to more offices or fewer.
DEFAULTS: dict[str, frozenset[str]] = {
    # Owner 2026-12-24: tolerances within the board's maximum (D-AUTOMATIONS).
    "automation.set_tolerances": frozenset({PRESIDENT, TREASURER}),
}
KIND = "board.permissions"
FALLBACK_RULE = "board.permission_fallback_days"
FALLBACK_DEFAULT_DAYS = 3
VACANT, RECUSED, WAITED = "vacant", "recused", "waited"
FALLBACK_WORDS = {
    VACANT: "every chosen office is vacant",
    RECUSED: "every holder of a chosen office is a party to this matter",
    WAITED: "the item waited longer than the fallback wait",
}

# Board actions that stay every board member's, with why (shown on the page).
SECOND_PERSON = "A second approval may come from any board member."
LOCKED: dict[str, str] = {
    "board_permissions.view": "Every board member sees the board permissions.",
    "board_permissions.change": "Every board member may propose or agree to a change.",
    "delayed.cancel": "Any board member may cancel a notice or agree to a waiting change.",
    "automation.stop": "Any board member may turn an automation off, at once.",
    "setup_mode.end": "Any board member may end initial setup mode early.",
    "security.change_level": "Any board member may raise the security level.",
    "account_recovery.cancel": "Any board member may stop a recovery that looks wrong.",
    # Second-person steps: never stranded by a narrowing.
    "role.sysadmin.approve": SECOND_PERSON,
    "mfa_reset.approve": SECOND_PERSON,
    "new_method.confirm": SECOND_PERSON,
    "account_recovery.shorten_approve": SECOND_PERSON,
    "books.reopen_approve": SECOND_PERSON,
    "books.journal_approve": SECOND_PERSON,
    "books.difference_agree": SECOND_PERSON,
    "chargeback.approve": SECOND_PERSON,
    "payments.difference_confirm": SECOND_PERSON,
    "payments.refund_approve": SECOND_PERSON,
    "interfund.approve": SECOND_PERSON,
    "investments.approve": SECOND_PERSON,
    "system.approve_keys": SECOND_PERSON,
    "payment_plan.approve": SECOND_PERSON,
    "writeoff.approve": SECOND_PERSON,
    "letter.approve": SECOND_PERSON,
    "capital_contribution.decide": SECOND_PERSON,
    # D-SUSPEND: a second board member confirms an emergency suspension or
    # approves a removal; lifting and declining stay every board member's,
    # so a narrowing never strands a suspended login.
    "login.suspend_confirm": SECOND_PERSON,
    "login.remove_approve": SECOND_PERSON,
    "login.lift": "Any board member may lift a suspension (never their own household's).",
    "login.suspend": "Any board member may suspend a login in an emergency.",
    # 0.103 review SEC-003 (0.104.0): the register's office rule is shown and
    # counted here (OFFICERS_ONLY), not narrowed again by the matrix.
    "register.sign": (
        "Set by the governing documents: the Treasurer signs; another officer signs as "
        "acting Treasurer while the office is vacant, when the register pays the Treasurer, "
        "or once the month's register has waited the fallback days."
    ),
}
# Board actions an office rule of their own leaves to the officers (SEC-003):
# coverage counts the officers (each can step in as acting), never the
# directors holding no office.
OFFICERS_ONLY = frozenset({"register.sign"})
# Approvals where the first and the second approval share one permission: a
# narrowing applies to the first; the second may come from any board member
# (each service passes ``second``). Without that context (a page drawing a
# button) the narrowing is not applied, and the service decides.
SHARED_SECOND = frozenset(
    {
        "invoice.approve",
        "disbursement.approve",
        "reimbursement.approve",
        "capital_project.approve",
        "insurance.decide",
        "vendor.onboarding_approve",
        "person.merge",
    }
)


RULE = "core.board_matrix"  # its approval rule (D181, core.approval_rules)


class MatrixError(Exception):
    """A refusal; the message is safe to show."""


class NarrowedError(PermissionDenied):
    """Refused: the action is narrowed to offices the actor does not hold."""

    def __str__(self) -> str:
        return self.args[0] if self.args else "Another board office takes this step."


def board_actions() -> list[str]:
    """Every action only the board holds, in the permission table's order."""
    return [a for a, g in policy.PERMISSIONS.items() if g == frozenset({policy.BOARD})]


_NARROWABLE: list = []


def narrowable() -> frozenset[str]:
    """The board actions the matrix can narrow (read once: the table is code)."""
    if not _NARROWABLE:
        _NARROWABLE.append(frozenset(a for a in board_actions() if a not in LOCKED))
    return _NARROWABLE[0]


# --- Reading the matrix ---------------------------------------------------------------------


def starting(action: str) -> frozenset[str]:
    """The columns ticked until the board changes them."""
    return DEFAULTS.get(action, frozenset(COLUMN_KEYS))


def current_version():
    from core.models import BoardPermissionMatrix

    return BoardPermissionMatrix.objects.order_by("-at", "-id").first()


def _read_current() -> dict[str, frozenset[str]]:
    row = current_version()
    return clean(row.narrowed) if row is not None else {}


def current(user=None) -> dict[str, frozenset[str]]:
    """action -> ticked columns, for the actions the board changed only (none:
    every box as it started, :func:`starting`). Read once per page
    (``core.request_cache``) and remembered on the login like its roles (a new
    version clears both)."""
    from core import request_cache

    if user is not None and user is not policy.SYSTEM:
        key = policy._ROLES_GENERATION[0]
        cached = getattr(user, "_board_matrix_cache", None)
        if cached is not None and cached[0] == key:
            return cached[1]
    found = request_cache.remember("board_matrix", _read_current)
    if user is not None and user is not policy.SYSTEM:
        with contextlib.suppress(AttributeError):
            user._board_matrix_cache = (policy._ROLES_GENERATION[0], found)
    return found


def clean(narrowed) -> dict[str, frozenset[str]]:
    """Keep only narrowable actions and known columns; an action whose boxes
    are as they started is left out."""
    out: dict[str, frozenset[str]] = {}
    if not isinstance(narrowed, dict):
        return out
    allowed = narrowable()
    for action, cols in narrowed.items():
        if action not in allowed or not isinstance(cols, list | tuple | set | frozenset):
            continue
        ticked = frozenset(c for c in cols if c in COLUMN_KEYS)
        if ticked != starting(action):
            out[action] = ticked
    return out


def to_json(narrowed: dict[str, frozenset[str]]) -> dict[str, list[str]]:
    return {a: [c for c in COLUMN_KEYS if c in cols] for a, cols in sorted(narrowed.items())}


def columns_of(roles) -> frozenset[str]:
    """The columns a board member sits in: their offices, else Director."""
    offices = frozenset(o for o in roles.offices if o in COLUMN_KEYS)
    return offices or frozenset({DIRECTOR})


def _read_holders() -> dict[str, list[tuple[int, int | None]]]:
    """column -> [(person id, active login id or None)] of serving board
    members (an active seat) today."""
    from community.models import BoardSeat, OfficeHolding, Person
    from core.scoping import system_access

    with system_access("board permissions: who holds each office"):
        seated = set(BoardSeat.objects.active().values_list("person_id", flat=True))
        logins = dict(
            Person.objects.filter(pk__in=seated, user__is_active=True).values_list("pk", "user_id")
        )
        offices: dict[int, set[str]] = {}
        for person_id, office in OfficeHolding.objects.active().values_list("person_id", "office"):
            if person_id in seated:
                offices.setdefault(person_id, set()).add(office)
    out: dict[str, list[tuple[int, int | None]]] = {c: [] for c in COLUMN_KEYS}
    for person_id in sorted(seated):
        for col in offices.get(person_id) or {DIRECTOR}:
            if col in out:
                out[col].append((person_id, logins.get(person_id)))
    return out


def holders() -> dict[str, list[tuple[int, int | None]]]:
    from core import request_cache

    return request_cache.remember("board_matrix.holders", _read_holders)


def eligible(cols, found=None) -> dict[int, int]:
    """person id -> login id of the serving board members with a login who
    sit in any of ``cols``."""
    found = found if found is not None else holders()
    out: dict[int, int] = {}
    for col in cols:
        for person_id, user_id in found.get(col, ()):
            if user_id:
                out[person_id] = user_id
    return out


def fallback_days() -> int:
    from community.rules import rule

    try:
        value = rule(FALLBACK_RULE)
    except Exception:  # a missing rule never blocks the board: the default
        value = None
    days = FALLBACK_DEFAULT_DAYS if value in (None, "") else int(value)
    return max(1, min(14, days))


def _waited(since, now=None) -> bool:
    if since is None:
        return False
    now = now or timezone.now()
    if isinstance(since, datetime.datetime):
        start = since if timezone.is_aware(since) else timezone.make_aware(since)
    else:
        start = timezone.make_aware(datetime.datetime.combine(since, datetime.time.min))
    return now - start >= datetime.timedelta(days=fallback_days())


def _all_recused(people: dict[int, int], matter) -> bool:
    if matter is None or not people:
        return False
    from django.contrib.auth import get_user_model

    from core import conflicts

    users = get_user_model().objects.filter(pk__in=list(people.values()))
    found = list(users)
    if len(found) != len(people):
        return False
    return all(conflicts.own_matter(u, matter) for u in found)


def decide(user, roles, action: str, *, matter=None, since=None, second=None):
    """(allowed, fallback reason or "") for a board member taking ``action``
    through the board. Not narrowed, a ticked column or a second approval:
    (True, ""). The fallback: (True, VACANT | RECUSED | WAITED). Else
    (False, "")."""
    if action not in narrowable():
        return True, ""
    if action in SHARED_SECOND and second is not False:
        return True, ""  # a second approval, or no context to judge (a page)
    ticked = current(user).get(action, starting(action))
    if ticked == frozenset(COLUMN_KEYS):
        return True, ""
    if columns_of(roles) & ticked:
        return True, ""
    people = eligible(ticked)
    if not people:
        return True, VACANT
    if _all_recused(people, matter):
        return True, RECUSED
    if _waited(since):
        return True, WAITED
    return False, ""


def refusal(action: str, user=None) -> str:
    ticked = current(user).get(action, starting(action))
    names = [COLUMN_LABELS[c] for c in COLUMN_KEYS if c in ticked]
    who = " or ".join(names) if names else "another board office"
    return (
        f"The board has given this step to the {who} (Board permissions). Any board member may "
        f"take it when those offices are vacant, have a conflict on this matter, or it has "
        f"waited {fallback_days()} days."
    )


def audit_fallback(user, action: str, reason: str, *, matter=None, request=None) -> None:
    """Once per request and matter: a board member used the fallback."""
    from audit.services import record_event

    key = (action, reason, str(getattr(matter, "pk", "") or ""))
    seen = getattr(user, "_board_fallback_audited", None)
    if seen is None:
        seen = set()
        with contextlib.suppress(AttributeError):
            user._board_fallback_audited = seen
    if key in seen:
        return
    seen.add(key)
    record_event(
        "board.permission_fallback",
        actor=user,
        request=request,
        metadata={
            "action": action[:60],
            "reason": reason,
            "object_type": matter._meta.label_lower if hasattr(matter, "_meta") else "",
            "object_id": key[2],
        },
    )


def audit_refused(user, action: str, *, matter=None, request=None) -> None:
    from audit.services import record_event

    record_event(
        "board.permission_narrowed_refused",
        actor=user,
        request=request,
        outcome="denied",
        metadata={
            "action": action[:60],
            "object_type": matter._meta.label_lower if hasattr(matter, "_meta") else "",
            "object_id": str(getattr(matter, "pk", "") or ""),
        },
    )


def able_people(action: str, base: set[int]) -> set[int]:
    """Of ``base`` (people holding the action through the board), those the
    matrix leaves it to (the whole board while the fallback covers it)."""
    if action in OFFICERS_ONLY:
        officers = eligible([c for c in COLUMN_KEYS if c != DIRECTOR])
        return base & set(officers)
    if action not in narrowable():
        return base
    ticked = _read_or_cached().get(action, starting(action))
    if ticked == frozenset(COLUMN_KEYS):
        return base
    people = set(eligible(ticked))
    return base & people if people else base


def _read_or_cached() -> dict[str, frozenset[str]]:
    from core import request_cache

    return request_cache.remember("board_matrix", _read_current)


# --- Saving: the two-people rule -----------------------------------------------------------


def _with_mfa(people: dict[int, int]) -> set[int]:
    from core.policy_mfa import people_with_mfa

    found = set(people)
    mfa = people_with_mfa()
    return found if mfa is None else found & mfa


def label(action: str) -> str:
    from core import role_map

    return role_map.LABELS.get(action, action)


def problems(narrowed: dict[str, frozenset[str]]) -> list[str]:
    """Why this matrix may not be saved: an action with no box ticked, or
    left to fewer than two serving board members with two-step sign-in
    (every action performable by two people with MFA). An action whose ticked
    offices are all vacant is covered by the fallback (the whole board)."""
    found = holders()
    out = []
    for action, cols in sorted(narrowed.items()):
        if not cols:
            out.append(f"{label(action)}: check at least one column.")
            continue
        people = eligible(cols, found)
        if not people:
            continue  # vacant: the fallback gives it to the whole board
        if len(_with_mfa(people)) < 2:
            names = " and ".join(COLUMN_LABELS[c] for c in COLUMN_KEYS if c in cols)
            out.append(
                f"{label(action)}: the {names} column{'s' if len(cols) > 1 else ''} hold"
                f"{'' if len(cols) > 1 else 's'} fewer than two serving board members with "
                "two-step sign-in; check another column so at least two people can do it."
            )
    return out


def parse(post) -> dict[str, frozenset[str]]:
    """The matrix a form sent: ``a__<action>`` carries the ticked columns."""
    out = {}
    for action in narrowable():
        out[action] = frozenset(c for c in post.getlist(f"a__{action}") if c in COLUMN_KEYS)
    return clean({a: list(c) for a, c in out.items()})


def describe(narrowed: dict[str, frozenset[str]]) -> str:
    if not narrowed:
        return "Every box as it started"
    n = len(narrowed)
    return f"Choose the offices for {n} board action{'s' if n != 1 else ''}"


def changes(old: dict, new: dict) -> list[dict]:
    """[{action, label, before, after}] for the rows that differ."""
    out = []
    for action in sorted(set(old) | set(new), key=label):
        before = old.get(action, starting(action))
        after = new.get(action, starting(action))
        if before != after:
            out.append(
                {
                    "action": action,
                    "label": label(action),
                    "before": _words(before),
                    "after": _words(after),
                }
            )
    return out


def _words(cols) -> str:
    if frozenset(cols) == frozenset(COLUMN_KEYS):
        return "Every board member"
    return ", ".join(COLUMN_LABELS[c] for c in COLUMN_KEYS if c in cols) or "Nobody"


# --- Changing it: propose, agree (core.delayed), apply ------------------------------------


def pending():
    from core import delayed

    for action in delayed.open_actions(KIND):
        return action
    return None


def _audit(name, actor=None, request=None, **metadata):
    from audit.services import record_event

    record_event(
        name,
        actor=None if actor is policy.SYSTEM else actor,
        request=request,
        metadata=metadata,
    )


def propose(narrowed, *, actor, request=None):
    """One board member proposes a new matrix (fresh second-factor check);
    it takes effect when a different board member agrees (also fresh), or at
    once alone in initial setup mode (D112)."""
    from core import approval_rules, fresh_mfa
    from core.locks import lock
    from core.models import BoardPermissionMatrix

    policy.require(actor, "board_permissions.change")
    if approval_rules.fresh_on(RULE):
        fresh_mfa.require(request, error=MatrixError, seconds=approval_rules.fresh_seconds(RULE))
    narrowed = clean({a: list(c) for a, c in dict(narrowed).items()})
    found = problems(narrowed)
    if found:
        raise MatrixError(" ".join(found[:3]) + (" ..." if len(found) > 3 else ""))
    base = current_version()
    if narrowed == (clean(base.narrowed) if base is not None else {}):
        raise MatrixError("Nothing changed: this is the board permissions in force today.")
    with transaction.atomic():
        lock(BoardPermissionMatrix, 0)
        if pending() is not None:
            raise MatrixError(
                "A change of the board permissions is already waiting for a second board member."
            )
        action = approval_rules.propose(
            RULE,
            KIND,
            actor=actor,
            request=request,
            payload={"narrowed": to_json(narrowed), "base": base.pk if base else 0},
            summary=f"Board permissions: {describe(narrowed)}",
        )
        _audit(
            "board.permissions_proposed",
            actor,
            request,
            delayed_id=action.pk,
            narrowed=len(narrowed),
            base_id=base.pk if base else 0,
        )
    return action


def agree(action, *, actor, request=None):
    """A second board member agrees (fresh check, never the proposer outside
    setup mode); it takes effect at once."""
    from core import delayed

    policy.require(actor, "board_permissions.change")
    if action.kind != KIND:
        raise MatrixError("This is not a change of the board permissions.")
    try:
        return delayed.agree(action, actor=actor, request=request)
    except delayed.DelayedError as exc:
        raise MatrixError(str(exc)) from exc


def _apply(action) -> str:
    from core.models import BoardPermissionMatrix, DelayedActionEvent

    narrowed = clean(action.payload.get("narrowed"))
    base = current_version()
    if (base.pk if base else 0) != int(action.payload.get("base") or 0):
        return "The board permissions changed after this was proposed; propose it again."
    found = problems(narrowed)
    if found:
        return "It would now break the two-people rule: " + found[0]
    agreed = (
        DelayedActionEvent.objects.filter(action=action, kind=DelayedActionEvent.Kind.APPROVED)
        .values_list("by_id", flat=True)
        .first()
    )
    row = BoardPermissionMatrix.objects.create(
        narrowed=to_json(narrowed),
        previous=base,
        proposed_by=action.proposed_by,
        agreed_by_id=agreed,
        delayed=action,
    )
    _audit(
        "board.permissions_changed",
        version_id=row.pk,
        previous_id=base.pk if base else 0,
        narrowed=len(narrowed),
        delayed_id=action.pk,
    )
    return ""


def _url(action) -> str:
    from django.urls import reverse

    return reverse("board_permissions")


def register() -> None:
    from core import delayed

    delayed.register(
        KIND,
        delayed.Handler(
            apply=_apply, url=_url, area="Security", agree_needs_fresh=True, rule_key=RULE
        ),
    )


def history(limit: int = 30) -> list:
    from core.models import BoardPermissionMatrix

    rows = list(
        BoardPermissionMatrix.objects.select_related("proposed_by", "agreed_by").order_by(
            "-at", "-id"
        )[:limit]
    )
    out = []
    for row in rows:
        narrowed = clean(row.narrowed)
        out.append({"row": row, "count": len(narrowed), "summary": describe(narrowed)})
    return out


def version(pk) -> dict[str, frozenset[str]] | None:
    from core.models import BoardPermissionMatrix

    row = BoardPermissionMatrix.objects.filter(pk=pk).first()
    return None if row is None else clean(row.narrowed)
