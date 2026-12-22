"""Where owners stop on the way to a finished account (owner 2026-12-22,
D-SETUP-FUNNEL: "I'm mostly interested if people abandon the setup, comms
preference and payment registration").

Totals only, for the board's Site use page, worked out when the page is opened
from what the portal already keeps: invitations, the owner setup steps
(``OwnerSetupProgress``, times only), whether a delivery choice is on record, and
automatic payment set-ups. Nothing new is stored about anyone, and nothing here
returns a name, an id or a home.

The page's date and role filters do not apply. The board sees on Roll-out, by name,
which steps each owner has passed but "never what they chose": totals for a chosen
day would tell it what the one owner who started that day did. For the same
reason the outcomes of a step (finished, went on without) hide each other when
one is small (``_outcomes``). Who stopped where is on Roll-out already, so those
numbers are only rounded to "fewer than 3".

Visits by phone or computer are the anonymous daily counts of
``analytics.recorder`` (``setup_opened``, ``setup_passed``) and do follow the dates.
"""

from __future__ import annotations

import datetime
from collections import defaultdict
from dataclasses import dataclass

from django.db.models import Sum
from django.utils import timezone

from analytics.models import DailyCount
from analytics.recorder import DEVICES
from analytics.services import (
    HIDDEN,
    PERMISSION,
    _masked,
    _rows,
    _share,
    _totals,
    shown,
    shown_parts,
    shown_split,
)
from core import policy
from core.scoping import system_access

# An owner who stopped partway counts as having left after a day without a step.
LEFT_AFTER = datetime.timedelta(days=1)
STEP_LABELS = {
    "home": "Your home",
    "reach": "How should we reach you?",
    "pay": "Automatic payments",
    "helper": "Pick your helper",
}


@dataclass(frozen=True)
class _Owner:
    """One owner's place in the setup steps (never leaves this module)."""

    person_id: int
    user_id: int | None
    opened: frozenset
    passed: frozenset
    at: str  # the step they are on, "" once finished
    finished: bool
    active: bool  # took a step within the last day


def report(*, actor, filters, request=None) -> dict:
    policy.require(actor, PERMISSION)
    from community import owner_setup

    steps = owner_setup.steps(request)
    owners = _owners(steps)
    return {
        "any": bool(owners),
        "setup": _setup(owners),
        "steps": [_step_row(owners, s) for s in steps],
        "reach": _reach(owners),
        "pay": _pay(owners),
        "autopay_on": _autopay_on(request),
        "reminder": _reminder(),
        "problems": _problems(),
        "visits": _visits(filters, steps),
        **_signups(),
    }


# --- Small numbers ---------------------------------------------------------------------------


def _outcomes(group: list[int], rest: list[int]) -> tuple[list[str], list[str]]:
    """``group``: outcomes nobody else can see by name; ``rest``: who left or is
    still on the step (on Roll-out by name). One small outcome hides the next
    smallest; outcomes that are few altogether hide the rest too, so none can be
    worked out from the step's total."""
    total = sum(group)
    outs = [x or "0" for x in shown_parts(total, group)]
    if _masked(total):
        return outs, [HIDDEN if n else "0" for n in rest]
    return outs, [shown(n) for n in rest]


# --- The setup steps -------------------------------------------------------------------------


def _owners(steps: list[str]) -> list[_Owner]:
    from community.models import OwnerSetupProgress
    from community.owner_setup import FIELDS

    recent = timezone.now() - LEFT_AFTER
    with system_access("site use: setup totals"):
        rows = list(OwnerSetupProgress.objects.select_related("person"))
    out = []
    for row in rows:
        finished = row.finished_at is not None
        passed = {s for s in steps if finished or getattr(row, FIELDS[s]) is not None}
        at = next((s for s in steps if s not in passed), "")
        out.append(
            _Owner(
                person_id=row.person_id,
                user_id=row.person.user_id,
                opened=frozenset(passed | ({at} if at else set())),
                passed=frozenset(passed),
                at=at,
                # Every step passed is finished, though All set was never opened.
                finished=finished or not at,
                active=row.last_step_at > recent,
            )
        )
    return out


def _setup(owners) -> dict:
    left = sum(not o.finished and not o.active for o in owners)
    return {
        "started": shown(len(owners)),
        "finished": shown(sum(o.finished for o in owners)),
        "left": shown(left),
        "left_share": _share(left, len(owners)),
        "now": shown(sum(not o.finished and o.active for o in owners)),
    }


def _step_row(owners, step: str) -> dict:
    opened = [o for o in owners if step in o.opened]
    left = sum(o.at == step and not o.active for o in opened)
    return {
        "key": step,
        "label": STEP_LABELS[step],
        "opened": shown(len(opened)),
        "on": shown(sum(step in o.passed for o in opened)),
        "left": shown(left),
        "left_share": _share(left, len(opened)),
    }


def _card(owners, step: str, outcomes: list[tuple[str, set]]) -> dict:
    """One step's outcomes: each owner counts once, under the first that fits,
    then "went on without", "left" or "still on it"."""
    opened = [o for o in owners if step in o.opened]
    counts = [0] * len(outcomes)
    skipped = left = now = 0
    for o in opened:
        i = next((i for i, (_label, who) in enumerate(outcomes) if o.person_id in who), None)
        if i is not None:
            counts[i] += 1
        elif step in o.passed:
            skipped += 1
        elif o.active:
            now += 1
        else:
            left += 1
    group, rest = _outcomes([*counts, skipped], [left, now])
    return {
        "opened": shown(len(opened)),
        "outcomes": [
            {"label": label, "n": n} for (label, _who), n in zip(outcomes, group, strict=False)
        ],
        "skipped": group[-1],
        "left": rest[0],
        "now": rest[1],
    }


def _reach(owners) -> dict:
    from community.models import ContactProfile

    with system_access("site use: delivery choice made"):
        chose = set(
            ContactProfile.objects.filter(
                person_id__in=[o.person_id for o in owners], consent_changed_at__isnull=False
            ).values_list("person_id", flat=True)
        )
    return _card(owners, "reach", [("Chose email or mail", chose)])


def _pay(owners) -> dict:
    from payments.models import AutopaySetup, SetupState

    ids = [o.person_id for o in owners]
    states: dict[int, str] = {}  # each person's latest set-up; done once is done
    with system_access("site use: automatic payment set-ups"):
        rows = list(
            AutopaySetup.objects.filter(person_id__in=ids)
            .order_by("created_at", "pk")
            .values_list("person_id", "state")
        )
    for person_id, state in rows:
        if states.get(person_id) != SetupState.DONE:
            states[person_id] = state

    def among(*wanted) -> set:
        return {p for p, s in states.items() if s in wanted}

    done = among(SetupState.DONE)
    return _card(
        owners,
        "pay",
        [
            ("Set up automatic payments", done),
            ("Already covered by someone in the home", _covered(set(ids) - done)),
            ("Waiting for their bank to confirm", among(SetupState.WAITING)),
            ("Card or bank set-up failed", among(SetupState.FAILED, SetupState.MISMATCH)),
            (
                "Opened the payment page, didn't finish",
                among(SetupState.OPEN, SetupState.EXPIRED),
            ),
        ],
    )


def _covered(person_ids: set[int]) -> set[int]:
    """Owners whose home is paid automatically by someone else in it."""
    from community.models import Account, Ownership
    from payments import autopay
    from payments.models import AutopaySetup, SetupState

    with system_access("site use: homes paid automatically"):
        lots = defaultdict(set)
        for person_id, lot_id in (
            Ownership.objects.active()
            .filter(person_id__in=person_ids)
            .values_list("person_id", "lot_id")
        ):
            lots[lot_id].add(person_id)
        paid = set(
            AutopaySetup.objects.filter(lot_id__in=lots, state=SetupState.DONE).values_list(
                "account_id", flat=True
            )
        )
        accounts = [(a.pk, a.lot_id) for a in Account.objects.filter(pk__in=paid) if a.is_active]
    out: set[int] = set()
    for account_id, lot_id in accounts:
        if autopay.state(account_id).status == autopay.ON:
            out |= lots[lot_id]
    return out


def _autopay_on(request) -> bool:
    from payments.services import autopay_on

    try:
        return bool(autopay_on(request))
    except Exception:  # a note on the page never breaks it
        return True


def _reminder() -> dict:
    """The one reminder email a week after stopping: who finished after it."""
    from community.models import OwnerSetupProgress

    with system_access("site use: reminder totals"):
        rows = list(
            OwnerSetupProgress.objects.filter(reminded_at__isnull=False).values_list(
                "reminded_at", "finished_at"
            )
        )
    back = sum(done is not None and done > sent for sent, done in rows)
    return {"sent": shown(len(rows)), "back": shown(back), "share": _share(back, len(rows))}


# --- Signing up, before the setup steps ------------------------------------------------------


def _signups() -> dict:
    """Owners on record who were invited, by the furthest they got, and the
    homes where nobody has opened anything yet. An owner whose invitations were
    all withdrawn (the co-owner used the home's letter, say) is not counted."""
    from accounts import rollout
    from accounts.models import Invitation, InvitationChannel
    from community.models import OwnerSetupProgress, Ownership

    with system_access("site use: sign-up totals"):
        owned = list(
            Ownership.objects.active().values_list("lot_id", "person_id", "person__user_id")
        )
        login = {person_id: user_id for _lot, person_id, user_id in owned}
        invites = list(
            Invitation.objects.filter(
                person_id__in=login, sent_at__isnull=False, revoked_at__isnull=True
            )
            .order_by("created_at", "pk")
            .values_list("person_id", "channel", "opened_at", "accepted_at")
        )
        started = set(OwnerSetupProgress.objects.values_list("person_id", flat=True))
    channel: dict[int, str] = {}
    opened: set[int] = set()
    for person_id, how, opened_at, accepted_at in invites:
        channel[person_id] = how  # the latest one
        if opened_at or accepted_at:
            opened.add(person_id)
    ready_users = rollout.signed_up_user_ids(login[p] for p in channel if login[p])
    ready = {p for p in channel if p in started or (login[p] and login[p] in ready_users)}
    has_login = {p for p in channel if login[p]} | ready
    opened |= has_login

    rows, before = [], None
    for label, who in (
        ("Invited by email or letter", set(channel)),
        ("Opened the link or typed the letter's code", opened),
        ("Created their login", has_login),
        ("Set up how they sign in", ready),
    ):
        n = len(who)
        rows.append(
            {
                "label": label,
                "n": shown(n),
                "lost": "" if before is None else shown(before - n),
                "lost_share": "" if before is None else _share(before - n, before),
            }
        )
        before = n

    homes: dict[int, set[int]] = defaultdict(set)
    for lot_id, person_id, _user in owned:
        homes[lot_id].add(person_id)
    letter = email = 0
    for people in homes.values():
        invited = people & set(channel)
        if not invited or people & opened or any(login[p] for p in people):
            continue
        if any(channel[p] == InvitationChannel.PAPER for p in invited):
            letter += 1
        else:
            email += 1
    return {
        "signups": rows if channel else [],
        "never": {"letter": shown(letter), "email": shown(email)},
    }


def _problems() -> list[dict]:
    """How often something went wrong before a login existed: times, not
    people (nobody is known yet at that point)."""
    from audit.models import AuditEvent

    refused = AuditEvent.objects.filter(action="invite.code_refused")
    links = (
        DailyCount.objects.filter(kind="not_found", name="invite_landing").aggregate(
            n=Sum("count")
        )["n"]
        or 0
    )
    return [
        {
            "label": "Sign-up code from a letter was wrong or too old",
            "n": shown(refused.filter(metadata__reason="letter_code").count()),
        },
        {
            "label": "Emailed check code was wrong too many times",
            "n": shown(refused.filter(metadata__reason="email_code").count()),
        },
        {"label": "Opened an invitation link that no longer works", "n": shown(links)},
    ]


# --- Phone or computer -----------------------------------------------------------------------


def _visits(filters, steps: list[str]) -> list[dict]:
    """Visits that opened each step and went no further, by device, in the
    page's dates (each visit once per step)."""
    counts: dict[tuple, int] = defaultdict(int)
    for kind, name, device, n in _totals(
        _rows(filters, "setup_opened", "setup_passed"), "kind", "name", "device"
    ):
        counts[kind, name, device] = n
    out = []
    for step in steps:
        cells = []
        for device in DEVICES:
            opened = counts["setup_opened", step, device]
            # A visit over midnight at the edge of the dates never reads below 0.
            left = max(opened - counts["setup_passed", step, device], 0)
            cells.append(
                {
                    "opened": shown(opened),
                    "left": shown_split(opened, left),
                    "share": _share(left, opened),
                }
            )
        if any(c["opened"] != "0" for c in cells):
            out.append({"label": STEP_LABELS[step], "cells": cells})
    return out
