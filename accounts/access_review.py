"""Quarterly access review (Milestone 4): every login, what it can reach,
and flags worth a second look. Board only: sysadmins get operations pages,
never owner data (CLAUDE.md).

A board member records that they reviewed it: an append-only
``AccessReview`` with counts (no names) and an audit event. Another board
member who also reviews it records their own row and is shown as "also
reviewed". When the last review is older than ``REVIEW_EVERY_DAYS`` it shows
in the board's My items.

The lighter review (D-ACCESS-LIGHT, step 20 of the owner's automation list, 2026-12-24), once
the board approved it on Automations: a full review once a year instead, and in between only
the logins that look wrong (``looks_wrong``), at once. A board member fixes each or keeps it
with a reason (``keep``), never their own login. Turned off, the 90 days count again.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.models import AccessReview, User
from audit.services import record_event
from core import policy
from core.scoping import system_access

REVIEW_EVERY_DAYS = 90
INACTIVE_DAYS = 90
# Reviews by other board members within this many days of the latest one are
# shown as "also reviewed".
ALSO_REVIEWED_DAYS = 30

FLAG_LABELS = {
    "inactive": f"No sign-in for {INACTIVE_DAYS}+ days",
    "never": "Never signed in",
    "no_mfa": "No authenticator",
    "sysadmin": "Sysadmin",
    "manager": "Manager",
    "former_owner": "Former owner",
    "dormant_contact": "Contact on a dormant account",
    "no_access": "Login with no current access",
    "locked": "Login switched off",
}
KIND = "access_review"  # on Automations (operations.standing_specs)
OPEN_CACHE, OPEN_SECONDS = "access_review.open", 300  # the count in My items


@dataclass
class Row:
    user: User
    person: object | None
    lots: list[str] = field(default_factory=list)  # addresses (D40)
    board: bool = False
    offices: list[str] = field(default_factory=list)
    roles: list[str] = field(default_factory=list)
    contacts: list[str] = field(default_factory=list)
    mfa: bool = False
    flags: list[str] = field(default_factory=list)
    # Since when it holds the newest of its seats, offices and roles, and all in codes.
    given_at: datetime.datetime | None = None
    strong: bool = False  # a passkey or an authenticator app, not phone codes alone
    access: str = ""
    wrong: list[dict] = field(default_factory=list)  # the lighter review: still to look at

    @property
    def flag_labels(self) -> list[str]:
        return [FLAG_LABELS[f] for f in self.flags]

    # WD-BOARD-035 (0.68.0): only real problems are flagged, each with what
    # to do; the rest (an invitation not used yet, a sysadmin) are notes.
    @property
    def privileged(self) -> bool:
        return bool(self.board or self.offices or self.roles)

    @property
    def problems(self) -> list[dict]:
        if not self.user.is_active:
            return []  # switched off already: nothing left to do
        out = []
        if self.privileged and ("never" in self.flags or "inactive" in self.flags):
            out.append(
                {
                    "flag": "unused_access",
                    "text": "Board or staff access, but "
                    + (
                        "never signed in"
                        if "never" in self.flags
                        else f"no sign-in for {INACTIVE_DAYS}+ days"
                    ),
                    "action": "End the seat or role",
                    "anchor": "person-homes",
                }
            )
        for flag in ("former_owner", "dormant_contact", "no_access"):
            if flag in self.flags:
                out.append(
                    {
                        "flag": flag,
                        "text": FLAG_LABELS[flag],
                        "action": "Suspend the login",
                        "anchor": "login",
                    }
                )
        return out

    @property
    def notes(self) -> list[str]:
        """Flags that are not problems, in plain words (never two for one fact)."""
        if self.problems:
            return []
        if "never" in self.flags and "no_mfa" in self.flags:
            words = ["Invitation not used yet"]
        else:
            words = [FLAG_LABELS[f] for f in self.flags if f in ("never", "inactive", "no_mfa")]
        words += [FLAG_LABELS[f] for f in self.flags if f in ("sysadmin", "manager", "locked")]
        return words


def _counts_from(row, first_day: datetime.date) -> datetime.datetime:
    """When a seat, office or role began to give access: when it was entered, or its first
    day when it was entered ahead."""
    midnight = datetime.datetime.combine(first_day, datetime.time())
    return max(row.created_at, timezone.make_aware(midnight))


def rows(on: datetime.date | None = None) -> list[Row]:
    """Every login with its access, in a handful of queries."""
    from allauth.mfa.models import Authenticator

    from community.models import (
        AccountContact,
        BoardSeat,
        OfficeHolding,
        Ownership,
        RoleAssignment,
    )

    on = on or timezone.localdate()
    now = timezone.now()
    mfa_users = set(
        Authenticator.objects.filter(
            type__in=[Authenticator.Type.TOTP, Authenticator.Type.WEBAUTHN]
        ).values_list("user_id", flat=True)
    )
    strong_users = set(mfa_users)
    # D164: a second factor by phone counts as one here, and which method a
    # person uses is not shown (the board sees only how many use phone codes).
    from accounts.models import PhoneSignIn

    mfa_users |= set(
        PhoneSignIn.objects.unscoped("access review").values_list("user_id", flat=True)
    )
    with system_access("access review"):
        users = list(User.objects.select_related("person").order_by("email"))
        lots: dict[int, list] = {}
        for o in Ownership.objects.active(on).select_related("lot"):
            lots.setdefault(o.person_id, []).append(o.lot)
        former = set(
            Ownership.objects.filter(end_date__isnull=False, end_date__lte=on).values_list(
                "person_id", flat=True
            )
        )
        given: dict[int, list] = {}  # (since when, code)
        seats = set()
        for s in BoardSeat.objects.active(on):
            seats.add(s.person_id)
            given.setdefault(s.person_id, []).append((_counts_from(s, s.term_start), "board"))
        offices: dict[int, list[str]] = {}
        for o in OfficeHolding.objects.active(on):
            offices.setdefault(o.person_id, []).append(o.get_office_display())
            given.setdefault(o.person_id, []).append((_counts_from(o, o.start_date), o.office))
        roles: dict[int, list[str]] = {}
        role_codes: dict[int, set[str]] = {}
        for r in RoleAssignment.objects.active(on):
            roles.setdefault(r.person_id, []).append(r.get_role_display())
            role_codes.setdefault(r.person_id, set()).add(r.role)
            given.setdefault(r.person_id, []).append((_counts_from(r, r.start_date), r.role))
        contacts: dict[int, list[str]] = {}
        dormant: set[int] = set()
        for c in AccountContact.objects.active(on).select_related("account__lot"):
            closed = c.account.closed_on is not None and c.account.closed_on <= on
            if closed:
                dormant.add(c.person_id)
            else:
                contacts.setdefault(c.person_id, []).append(
                    f"{c.get_kind_display()}, {c.account.lot.label}"
                )
    out = []
    for user in users:
        person = getattr(user, "person", None)
        pid = person.pk if person is not None else None
        # It counts from when the login exists: a seat can be older than the login it is
        # used with.
        held = [(max(at, user.date_joined), code) for at, code in given.get(pid, [])]
        row = Row(
            user=user,
            person=person,
            lots=[lot.label for lot in sorted(lots.get(pid, []), key=lambda lot: lot.sort_key)],
            board=pid in seats,
            offices=offices.get(pid, []),
            roles=roles.get(pid, []),
            contacts=contacts.get(pid, []),
            mfa=user.pk in mfa_users,
            strong=user.pk in strong_users,
            given_at=max((at for at, _code in held), default=None),
            access=_access_of(held),
        )
        codes = role_codes.get(pid, set())
        if not user.is_active:
            row.flags.append("locked")
        if user.last_login is None:
            row.flags.append("never")
        elif now - user.last_login > datetime.timedelta(days=INACTIVE_DAYS):
            row.flags.append("inactive")
        if not row.mfa:
            row.flags.append("no_mfa")
        if "sysadmin" in codes:
            row.flags.append("sysadmin")
        if "manager" in codes:
            row.flags.append("manager")
        current = row.lots or row.board or row.roles or row.contacts
        if pid in former and not row.lots:
            row.flags.append("former_owner")
        if pid in dormant and not row.contacts:
            row.flags.append("dormant_contact")
        if not current and pid not in former and user.is_active:
            row.flags.append("no_access")
        out.append(row)
    out.sort(key=lambda r: (not r.problems, not r.flags, r.user.email))
    return out


def summary(all_rows: list[Row]) -> dict[str, int]:
    def count(flag):
        return sum(1 for r in all_rows if flag in r.flags)

    return {
        "logins": len(all_rows),
        "flagged": sum(1 for r in all_rows if r.flags),
        "inactive": count("inactive") + count("never"),
        "without_mfa": count("no_mfa"),
        "sysadmins": count("sysadmin"),
        "managers": count("manager"),
    }


def needs_action(all_rows: list[Row]) -> int:
    """Logins with a real problem (WD-BOARD-035); the page's count only: the
    recorded review keeps its counts as before."""
    return sum(1 for r in all_rows if r.problems)


def record_review(*, actor, request=None) -> AccessReview:
    policy.require(actor, "access_review.record")
    counts = summary(rows())
    review = AccessReview.objects.create(reviewed_by=actor, **counts)
    record_event(
        "access_review.recorded",
        actor=actor,
        request=request,
        target=review,
        metadata={k: counts[k] for k in ("logins", "flagged", "inactive", "without_mfa")},
    )
    cache.delete(OPEN_CACHE)
    return review


def latest() -> AccessReview | None:
    return AccessReview.objects.select_related("reviewed_by__person").first()


_READ = object()


def is_due(
    on: datetime.datetime | None = None, *, days: int = REVIEW_EVERY_DAYS, last=_READ
) -> bool:
    """``last``: ``latest()`` where the caller has read it."""
    if last is _READ:
        last = AccessReview.objects.order_by("-reviewed_at").first()
    on = on or timezone.now()
    return last is None or on - last.reviewed_at > datetime.timedelta(days=days)


# --- The lighter review (D-ACCESS-LIGHT) ------------------------------------------------------


def _access_of(given: list) -> str:
    """What a login holds, in codes, led by since when it holds the newest: anything new makes
    what a board member kept before count no longer."""
    if not given:
        return ""
    newest = max(at for at, _code in given)
    return f"{newest:%Y%m%d%H%M%S%f} {' '.join(sorted({code for _at, code in given}))}"[:300]


def light(states=None) -> int | None:
    """The days between full reviews while the lighter review is on, else None.
    ``states``: ``standing.states()`` where the caller has read them."""
    from operations import standing

    states = standing.states(KIND) if states is None else states
    for st in states:
        if st.approval.kind == KIND and st.status == standing.IN_FORCE:
            return st.limits["full_days"]
    return None


def not_ready() -> str:
    """Only to turn it on: while it is on, a full review that is due is a reminder."""
    if light() is None and is_due():
        return (
            "Record a full access review first (People, Access review), so that it starts from "
            "a list somebody has read."
        )
    return ""


def check_limits(limits: dict) -> None:
    from operations.standing import StandingError

    if limits["full_days"] > 366:
        raise StandingError("Days between full reviews: enter 366 or fewer, once a year.")


def given_since(all_rows: list[Row], opened: str) -> bool:
    """Whether a login got new access after the full list was opened (the page's own time),
    so that nobody records having read what the page didn't show."""
    try:
        at = datetime.datetime.fromisoformat(opened)
    except ValueError:
        return True
    if timezone.is_naive(at):
        return True
    return any(r.given_at is not None and r.given_at > at for r in all_rows)


def _problems_now(row: Row, last_full: datetime.datetime | None) -> list[dict]:
    """What looks wrong about one login: the list's own problems, and what the full
    reading every quarter would have caught."""
    if not row.user.is_active:
        return []
    out = list(row.problems)
    if row.offices and not row.board:
        out.append(
            {
                "flag": "office_no_seat",
                "text": "Holds an office without a board seat",
                "action": "End the office",
                "anchor": "person-homes",
            }
        )
    if row.privileged and not row.strong and "never" not in row.flags:
        out.append(
            {
                "flag": "no_second_step",
                "text": "Board or staff access without a passkey or authenticator app",
                "action": "Open the person",
                "anchor": "login",
            }
        )
    if row.given_at is not None and (last_full is None or row.given_at > last_full):
        since = f"{timezone.localdate(row.given_at):%b %-d, %Y}"
        out.append(
            {
                "flag": "new_access",
                "text": f"New board or staff access since {since}",
                "action": "Open the person",
                "anchor": "person-homes",
            }
        )
    return out


def looks_wrong(all_rows: list[Row], full_days: int) -> list[Row]:
    """The logins a board member still has to look at, each with ``wrong``."""
    from accounts.models import AccessFlagKept

    # Reading one's own login doesn't count: another board member's full review does.
    reviews = list(AccessReview.objects.values_list("reviewed_at", "reviewed_by_id")[:50])
    since = timezone.now() - datetime.timedelta(days=full_days)
    kept = set(
        AccessFlagKept.objects.filter(kept_at__gt=since).values_list("user_id", "flag", "access")
    )
    for r in all_rows:
        last = next((at for at, by in reviews if by != r.user.pk), None)
        r.wrong = [
            p for p in _problems_now(r, last) if (r.user.pk, p["flag"], r.access) not in kept
        ]
    return [r for r in all_rows if r.wrong]


class KeepError(ValueError):
    """A refusal with a message safe to show."""


def keep(user_id: int, flag: str, *, reason: str, actor, request=None):
    """A board member looked at it and leaves the access as it is."""
    from accounts.models import AccessFlagKept
    from core import conflicts

    policy.require(actor, "access_review.record", request=request)
    days = light()
    if days is None:
        raise KeepError("The lighter access review is off. Record a full review instead.")
    row = next((r for r in looks_wrong(rows(), days) if r.user.pk == user_id), None)
    if row is None or flag not in {p["flag"] for p in row.wrong}:
        raise KeepError("That was already dealt with.")
    if user_id == actor.pk:
        conflicts.audit_refusal(
            actor, row.person, area="access_review", action="keep", request=request
        )
        raise KeepError("Another board member looks at your own login.")
    reason = " ".join((reason or "").split())[:300]
    if len(reason) < 5:
        raise KeepError("Say in a few words why the access stays.")
    kept = AccessFlagKept.objects.create(
        user_id=user_id, flag=flag, access=row.access, reason=reason, kept_by=actor
    )
    record_event(
        "access_review.kept",
        actor=actor,
        request=request,
        target=kept,
        metadata={"user_id": user_id, "flag": flag},
    )
    cache.delete(OPEN_CACHE)
    return kept


def _open_for(user, full_days: int) -> int:
    """How many logins wait for ``user`` (never their own), read every few minutes."""
    ids = cache.get(OPEN_CACHE)
    if ids is None:
        ids = [r.user.pk for r in looks_wrong(rows(), full_days)]
        cache.set(OPEN_CACHE, ids, OPEN_SECONDS)
    return sum(1 for pk in ids if pk != user.pk)


def my_items(user, states) -> list:
    """The board's reminders: the full review when due, and under the lighter one each
    login that looks wrong."""
    from core.my_items import Item

    if not policy.can(user, "access_review.record"):
        return []
    days = light(states)
    out = []
    if is_due(days=days or REVIEW_EVERY_DAYS):
        out.append(
            Item(
                "People",
                "Yearly access review" if days else "Quarterly access review",
                f"Review every login's access (due every {days or REVIEW_EVERY_DAYS} days)",
                reverse("access_review") + ("?all=1" if days else ""),
                "warning",
                nav="access_review",
            )
        )
    waiting = _open_for(user, days) if days else 0
    if waiting:
        out.append(
            Item(
                "People",
                "1 login looks wrong" if waiting == 1 else f"{waiting} logins look wrong",
                "End its access, or keep it and say why",
                reverse("access_review"),
                "warning",
                nav="access_review",
            )
        )
    return out


def recent() -> list[tuple]:
    """For Automations: what the board did lately."""
    from accounts.models import AccessFlagKept

    done = [
        (r.reviewed_at, "Full access review recorded", "") for r in AccessReview.objects.all()[:3]
    ]
    done += [
        (k.kept_at, "A login that looked wrong was kept, with a reason", "")
        for k in AccessFlagKept.objects.all()[:5]
    ]
    return sorted(done, key=lambda d: d[0], reverse=True)[:5]


def _name(user) -> str:
    person = getattr(user, "person", None)
    return person.display_name if person is not None else user.email


@login_required
def access_review(request):
    from accounts.models import AccessFlagKept

    policy.require(request.user, "access_review.record")
    days = light()
    opened = timezone.now()
    all_rows = rows()
    counts = summary(all_rows)
    wrong = looks_wrong(all_rows, days) if days else []
    # The lighter review shows only what looks wrong; the full list is one press away.
    only_wrong = bool(days) and request.GET.get("all") != "1"
    last = latest()
    also = []
    if last is not None:
        window = last.reviewed_at - datetime.timedelta(days=ALSO_REVIEWED_DAYS)
        seen = {last.reviewed_by_id}
        for r in AccessReview.objects.filter(reviewed_at__gte=window).select_related(
            "reviewed_by__person"
        ):
            if r.reviewed_by_id not in seen:
                seen.add(r.reviewed_by_id)
                also.append((_name(r.reviewed_by), r.reviewed_at))
    record_event(
        "access_review.viewed",
        request=request,
        metadata={"logins": counts["logins"], "flagged": counts["flagged"]},
    )
    return render(
        request,
        "accounts/access_review.html",
        {
            "rows": wrong if only_wrong else all_rows,
            "light": days,
            "opened": opened.isoformat(),
            "only_wrong": only_wrong,
            "kept": AccessFlagKept.objects.select_related("user__person", "kept_by__person")[:10]
            if days
            else [],
            "counts": counts,
            "needs_action": len(wrong) if days else needs_action(all_rows),
            "last": last,
            "last_name": _name(last.reviewed_by) if last else "",
            "also": also,
            "due": is_due(days=days or REVIEW_EVERY_DAYS),
            "every_days": days or REVIEW_EVERY_DAYS,
            "history": AccessReview.objects.select_related("reviewed_by__person")[:8],
        },
    )


@login_required
@require_POST
def access_review_record(request):
    policy.require(request.user, "access_review.record")
    if light() is not None and request.POST.get("all") != "1":
        messages.error(request, "Open the full list first: a full review reads every login.")
        return redirect("access_review")
    if light() is not None and given_since(rows(), request.POST.get("opened", "")):
        messages.error(
            request,
            "A login got new access since you opened the list. Read it again, then record it.",
        )
        return redirect(reverse("access_review") + "?all=1")
    record_review(actor=request.user, request=request)
    messages.success(request, "Access review recorded. Thank you.")
    return redirect("access_review")


@login_required
@require_POST
def access_review_keep(request):
    policy.require(request.user, "access_review.record")
    raw = request.POST.get("user", "")
    try:
        keep(
            int(raw) if raw.isascii() and raw.isdigit() and len(raw) < 12 else 0,
            request.POST.get("flag", ""),
            reason=request.POST.get("reason", ""),
            actor=request.user,
            request=request,
        )
    except KeepError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Kept, with your reason.")
    return redirect("access_review")
