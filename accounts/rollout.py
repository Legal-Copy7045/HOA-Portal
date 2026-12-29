"""Roll-out (0.55): inviting every home's owners in batches and getting them
signed up.

Builds on the invitations of D4/D50/D59: an invitation grants nothing, goes
only to the email on the person's record (or, with the optional feature
``paper_invitations``, as a printed letter to the postal address on the
record), its link or code is single use, expires and is never a second
factor. This module adds what a go-live needs:

- one status per owner, derived from their login, authenticators,
  invitations and bounces (``owner_status``), with the last action and date;
- batches of invitation emails and one-click gentle reminders under a daily
  cap (governing rule ``invitations.daily_cap``) that protects the
  association's sending reputation; the cap is counted from the audit log
  (append-only) and taken under an advisory lock, so two board members
  sending at once cannot pass it;
- printed letters with a one-time activation code and a QR code, made on demand
  and never stored, recorded as printed and then as mailed on the
  invitation itself (not in Paper mail: a mailing keeps its letter text and
  reprints from it, which would keep or reprint the codes);
- a My items line and a weekly board email (digest-aware) with the count of
  owners who haven't signed up some days after their invitation.

Board only (``invite.send``): the roll-out lists the register of owners,
which the sysadmin never sees (D9). Audit carries ids and counts only, never
a name, address or code, and nothing here logs.
"""

from __future__ import annotations

import datetime
import re
import secrets
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from django.conf import settings
from django.db import connection, transaction
from django.db.models import Min, Q
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import salted_hmac

from accounts import services
from accounts.models import Invitation, InvitationChannel, normalize_email_address
from audit.services import record_event
from core import locks
from core.policy import SYSTEM, require
from core.scoping import system_access

STATUS_LABELS = {
    "not_invited": "Not invited",
    "invited": "Invited",
    "opened": "Opened the invitation",
    "expired": "Invitation expired",
    "no_authenticator": "Signed in, no passkey or app yet",
    "signed_up": "Signed up",
    "backup_set": "Signed up, with a backup way in",
    "bounced": "Email does not arrive",
    "no_email": "No email on record",
    "letter_ready": "Letter not mailed yet",
    "login_off": "Sign-in switched off",
}
STATUS_TONES = {
    "not_invited": "warning",
    "invited": "info",
    "opened": "info",
    "expired": "warning",
    "no_authenticator": "warning",
    "signed_up": "success",
    "backup_set": "success",
    "bounced": "danger",
    "no_email": "warning",
    "letter_ready": "warning",
    "login_off": "neutral",
}
SIGNED_UP = frozenset({"signed_up", "backup_set"})
# Who a batch email may go to, who a reminder may go to, who gets a letter.
SENDABLE = frozenset({"not_invited", "expired"})
WAITING = frozenset({"invited", "opened", "expired"})
FILTERS = (
    ("needs", "Not invited yet", frozenset({"not_invited", "expired"})),
    ("waiting", "Invited, waiting", frozenset({"invited", "opened"})),
    ("letters", "Letter not mailed yet", frozenset({"letter_ready"})),
    ("paper", "No email or bouncing", frozenset({"no_email", "bounced"})),
    ("started", "No passkey or app yet", frozenset({"no_authenticator"})),
    ("signed", "Signed up", SIGNED_UP),
)
NEXT_SIZES = (10, 20)
MAX_BATCH = 200
# An owner whose letter went to Paper mail in the last days gets no second one.
LETTER_REMAIL_DAYS = 30

# The printed letter's code: 16 characters of an alphabet without 0/O and
# 1/I/L look-alikes (31 symbols, about 79 bits), typed in groups of four.
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # nosec B105 - an alphabet, not a secret
CODE_LENGTH = 16


NO_LETTER_FOR = (
    "Choose owners with no login whose email is missing, bounces or already signs in to "
    "another account."
)


class RolloutError(ValueError):
    """Safe to show to the board."""


# --- Status -------------------------------------------------------------------


def owner_status(
    *,
    has_login: bool,
    login_active: bool = True,
    strong: int = 0,
    by_phone: bool = False,
    has_email: bool,
    bouncing: bool,
    invitation=None,
    now=None,
) -> str:
    """One owner's roll-out status (pure: everything is passed in).

    A login decides first (switched off, no passkey or app yet, signed up
    (a passkey or app, or working codes by phone), or signed up with a second
    strong way in). Without one: a live printed
    letter is "letter_ready" until it is mailed, then "invited"/"opened"; an
    emailed invitation to a bouncing address is "bounced" (it never arrived);
    otherwise no email, a bouncing address, a live invitation (opened or not),
    an expired one, or none."""
    now = now or timezone.now()
    if has_login:
        if not login_active:
            return "login_off"
        if strong >= 2:
            return "backup_set"
        # D164: codes by phone that work for this homeowner-side login are
        # its way in, so it is signed up (never "no passkey or app yet").
        return "signed_up" if strong == 1 or by_phone else "no_authenticator"
    inv = invitation if invitation is not None and not invitation.revoked_at else None
    live = inv is not None and not inv.accepted_at and inv.expires_at > now
    paper = inv is not None and inv.channel == InvitationChannel.PAPER
    if live and paper and not inv.opened_at and not inv.mailed_at:
        # Printed, waiting in Paper mail, or refused by the mail service: nobody has
        # been invited until it is mailed (D-GOLIVE-FIXES).
        return "letter_ready"
    if live and (paper or not bouncing) and (paper or has_email):
        return "opened" if inv.opened_at else "invited"
    if not has_email:
        return "no_email"
    if bouncing:
        return "bounced"
    if inv is not None and not inv.accepted_at and inv.expires_at <= now:
        return "expired"
    return "not_invited"


def last_action(invitation, *, joined_at=None, bounce_at=None) -> tuple[str, object]:
    """(what happened last, when) for the roll-out's "Last action" column."""
    events: list[tuple[object, str]] = []
    inv = invitation
    if inv is not None:
        paper = inv.channel == InvitationChannel.PAPER
        events.append((inv.created_at, "Letter prepared" if paper else "Invitation queued"))
        if inv.sent_at:
            if paper:
                label = "Letter printed"
            elif inv.reminded_at and inv.sent_at >= inv.reminded_at:
                label = "Reminder emailed"
            else:
                label = "Invitation emailed"
            events.append((inv.sent_at, label))
        if inv.reminded_at:
            events.append((inv.reminded_at, "Reminder queued"))
        if inv.mailed_at:
            events.append((inv.mailed_at, "Letter mailed"))
        if inv.opened_at:
            events.append((inv.opened_at, "Typed the code" if paper else "Opened the link"))
        if inv.accepted_at:
            events.append((inv.accepted_at, "Created a login"))
        if inv.revoked_at:
            events.append((inv.revoked_at, "Invitation canceled"))
    if joined_at and (inv is None or not inv.accepted_at):
        events.append((joined_at, "Created a login"))
    if bounce_at:
        events.append((bounce_at, "Email bounced"))
    if not events:
        return ("", None)
    at, label = max(events, key=lambda e: e[0])
    return (label, at)


def _strong_counts(user_ids) -> dict[int, int]:
    from allauth.mfa.models import Authenticator

    out: dict[int, int] = {}
    totp: set[int] = set()
    for user_id, kind in Authenticator.objects.filter(
        user_id__in=list(user_ids),
        type__in=[Authenticator.Type.TOTP, Authenticator.Type.WEBAUTHN],
    ).values_list("user_id", "type"):
        if kind == Authenticator.Type.WEBAUTHN:
            out[user_id] = out.get(user_id, 0) + 1
        elif user_id not in totp:
            totp.add(user_id)
            out[user_id] = out.get(user_id, 0) + 1
    return out


def signed_up_user_ids(user_ids) -> set[int]:
    """Of these logins, those with a way to sign in set up: a passkey or app,
    or working codes by phone (as ``owner_status`` reads it)."""
    from accounts import phone_signin

    ids = set(user_ids)
    strong = set(_strong_counts(ids))
    return strong | phone_signin.working_user_ids(ids - strong)


def _taken_emails(emails) -> set[str]:
    """Of these addresses, those a login already signs in with."""
    from accounts.models import User

    wanted = {normalize_email_address(e) for e in emails}
    return set(User.objects.filter(email__in=wanted).values_list("email", flat=True))


def _bounce_last(person):
    from comms import bounces

    found = bounces.bouncing(person)
    return max((b["last"] for b in found), default=None) if found else None


@dataclass
class Overview:
    homes: list  # [{"lot", "owners": [entry, ...]}]
    owners: list  # every owner entry once (a person owning two homes: once)
    counts: dict
    total: int
    signed: int


def overview(now=None) -> Overview:
    """Every home with its current owners and each owner's status, last
    action and what the roll-out can do for them. Board only: the caller
    checks ``invite.send``."""
    from accounts import home_signup
    from community.models import Lot, Ownership

    now = now or timezone.now()
    with system_access("roll-out"):
        lots = list(Lot.objects.order_by("number"))
        owned = list(
            Ownership.objects.active()
            .select_related("person", "person__user", "lot")
            .order_by("lot__number", "person__display_name", "person_id")
        )
        people = {o.person_id: o.person for o in owned}
        latest: dict[int, Invitation] = {}
        for inv in Invitation.objects.filter(person_id__in=list(people)).order_by(
            "created_at", "id"
        ):
            latest[inv.person_id] = inv
        strong = _strong_counts(p.user_id for p in people.values() if p.user_id)
        from accounts import phone_signin

        by_phone = phone_signin.working_user_ids(
            p.user_id for p in people.values() if p.user_id and not strong.get(p.user_id)
        )
        # An address that already signs in to someone else's account (two owners sharing one
        # inbox): an emailed invitation to it can't be used (D-SHARED-INBOX).
        taken = _taken_emails(p.email for p in people.values() if p.user_id is None and p.email)
        entries: dict[int, dict] = {}
        for pid, person in people.items():
            inv = latest.get(pid)
            has_login = person.user_id is not None
            bounce_at = None
            if not has_login and person.email:
                bounce_at = _bounce_last(person)
            status = owner_status(
                has_login=has_login,
                login_active=bool(has_login and person.user.is_active),
                strong=strong.get(person.user_id, 0),
                by_phone=person.user_id in by_phone,
                has_email=bool(person.email),
                bouncing=bounce_at is not None,
                invitation=inv,
                now=now,
            )
            label, at = last_action(
                inv,
                joined_at=person.user.date_joined if has_login else None,
                bounce_at=bounce_at,
            )
            live_paper = (
                inv is not None
                and inv.channel == InvitationChannel.PAPER
                and inv.status == "pending"
            )
            email_taken = not has_login and normalize_email_address(person.email or "") in taken
            entries[pid] = {
                "person": person,
                "email_taken": email_taken,
                "status": status,
                "label": STATUS_LABELS[status],
                "tone": STATUS_TONES[status],
                "last_label": label,
                "last_at": at,
                "invitation": inv,
                # A letter that was never mailed to someone who has a working email now:
                # an emailed invitation takes its place (the letter's code stops), but
                # not while that letter is in Paper mail already.
                "can_email": not email_taken
                and (
                    status in SENDABLE
                    or (
                        status == "letter_ready"
                        and bool(person.email)
                        and bounce_at is None
                        and not _letter_under_way({"invitation": inv})
                    )
                ),
                "can_letter": not has_login
                and (not person.email or bounce_at is not None or email_taken),
                "letter_to_mail": live_paper and inv.mailed_at is None,
                "homes": [],
            }
    # A letter names the owner's first home: with other owners there, the code of somebody who
    # also holds a role, a seat or a second home would be refused (#822). They need their
    # own email instead.
    owners_at = Counter(o.lot_id for o in owned)
    for o in owned:
        entry = entries[o.person_id]
        if "first_lot" in entry:
            continue
        entry["first_lot"] = o.lot_id
        if entry["can_letter"] and owners_at[o.lot_id] > 1:
            entry["own_email"] = home_signup.holds_more_than_the_home(o.person_id, {o.lot_id})
            entry["can_letter"] = not entry["own_email"]
    # D-LETTER-TENANT (#676): the letter would reach the tenant, said on the row.
    letter_lots = {
        e["person"].pk: next((o.lot for o in owned if o.person_id == e["person"].pk), None)
        for e in entries.values()
        if e["can_letter"]
    }
    tenants = tenant_lot_ids()
    for pid, lot in letter_lots.items():
        entries[pid]["tenant_home"] = reaches_tenant(entries[pid]["person"], lot, tenants)
    homes = []
    by_lot: dict[int, list] = {}
    for o in owned:
        entry = entries[o.person_id]
        entry["homes"].append(o.lot)
        by_lot.setdefault(o.lot_id, []).append(entry)
    for lot in lots:
        homes.append({"lot": lot, "owners": by_lot.get(lot.pk, [])})
    counts = dict.fromkeys(STATUS_LABELS, 0)
    for entry in entries.values():
        counts[entry["status"]] += 1
    signed = sum(counts[s] for s in SIGNED_UP)
    return Overview(homes, list(entries.values()), counts, len(entries), signed)


def others_waiting(ov: Overview) -> int:
    """How many people who are not owners on record (a board member invited before the
    homes are loaded, a household member) have an invitation waiting: ``ov`` counts
    homeowners only (owner 2026-12-22: the page said 0 waiting above four pending
    invitations). Board only: the caller checks ``invite.send``."""
    owners = {e["person"].pk for e in ov.owners}
    with system_access("roll-out"):
        waiting = list(Invitation.objects.pending())
    return len(
        {inv.person_id or f"invitation {inv.pk}" for inv in waiting if inv.person_id not in owners}
    )


def filter_homes(ov: Overview, key: str) -> list:
    """Homes with only the owners matching a filter (``FILTERS`` key, a
    single status, or "stale"); no filter: every home."""
    statuses = {k: s for k, _label, s in FILTERS}.get(key)
    if statuses is None and key in STATUS_LABELS:
        statuses = frozenset({key})
    if key == "stale":
        ids = set(stale_person_ids())
        out = []
        for home in ov.homes:
            owners = [e for e in home["owners"] if e["person"].pk in ids]
            if owners:
                out.append({"lot": home["lot"], "owners": owners})
        return out
    if statuses is None:
        return ov.homes
    out = []
    for home in ov.homes:
        owners = [e for e in home["owners"] if e["status"] in statuses]
        if owners:
            out.append({"lot": home["lot"], "owners": owners})
    return out


def next_not_invited(ov: Overview, n: int) -> list[int]:
    """The next ``n`` owners (by home number) an invitation email can go to."""
    out: list[int] = []
    for home in ov.homes:
        for entry in home["owners"]:
            pid = entry["person"].pk
            if entry["can_email"] and pid not in out:
                out.append(pid)
                if len(out) >= n:
                    return out
    return out


# --- The daily cap -------------------------------------------------------------


def daily_cap() -> int:
    from community.rules import rule

    return int(rule("invitations.daily_cap") or 40)


def _day_start(now=None) -> datetime.datetime:
    now = now or timezone.now()
    day = timezone.localdate(now)
    return timezone.make_aware(datetime.datetime.combine(day, datetime.time.min))


def sent_today(now=None) -> int:
    """Invitation and reminder emails queued since midnight (community time),
    counted from the audit log: every new email invitation (batches, Invite
    everyone, a person's page, an approved account change) and every
    re-send or reminder. Printed letters are not email, and a setup link an owner
    sent themselves is not the board's."""
    from accounts.setup_requests import SELF_SENT
    from audit.models import AuditEvent

    events = AuditEvent.objects.filter(
        action__in=("invite.created", "invite.resent"), occurred_at__gte=_day_start(now)
    )
    not_ours = events.filter(metadata__channel=InvitationChannel.PAPER).count()
    not_ours += AuditEvent.objects.filter(
        action=SELF_SENT, occurred_at__gte=_day_start(now)
    ).count()
    return events.count() - not_ours


def signups_closed() -> bool:
    """Invitations to owners are held here until the board opens sign-ups."""
    from comms import mailhold

    return mailhold.active() and not mailhold.signups_open()


def remaining_today(now=None) -> int:
    return max(0, daily_cap() - sent_today(now))


@dataclass
class BatchResult:
    sent: int = 0
    skipped: int = 0
    capped: int = 0
    # Not sent because sign-ups are closed (the pre-launch message hold).
    closed: int = 0
    # Who was sent, skipped or held back for another day (person ids), for
    # callers that report per person (Transfer to new owner).
    sent_ids: list = field(default_factory=list)
    skipped_ids: list = field(default_factory=list)
    capped_ids: list = field(default_factory=list)
    closed_ids: list = field(default_factory=list)


def send_capped(items, *, actor, request=None, reminder: bool = False) -> BatchResult:
    """Send invitations (``items`` are Person records) or gentle reminders
    (``items`` are Invitations) until today's cap is reached; the rest are
    counted as ``capped`` and wait for another day. One advisory lock per
    day serialises batches, so two board members cannot pass the cap."""
    from core.locks import lock

    require(actor, "invite.resend" if reminder else "invite.send")
    result = BatchResult()
    items = list(items)[:MAX_BATCH]
    if not items:
        return result
    with transaction.atomic():
        lock("accounts_invitation_daily_cap", timezone.localdate().toordinal())
        left = remaining_today()
        for item in items:
            pid = item.person_id if reminder else item.pk
            if result.sent >= left:
                result.capped += 1
                result.capped_ids.append(pid)
                continue
            try:
                if reminder:
                    services.resend_invitation(item, actor=actor, request=request, reminder=True)
                else:
                    services.create_invitation(person=item, actor=actor, request=request)
            except services.SignupsClosed:
                result.closed += 1
                result.closed_ids.append(pid)
                continue
            except services.InvitationError:
                result.skipped += 1
                result.skipped_ids.append(pid)
                continue
            result.sent += 1
            result.sent_ids.append(pid)
        record_event(
            "invite.batch_sent",
            actor=None if actor is SYSTEM else actor,
            request=request,
            metadata={
                "count": result.sent,
                "skipped": result.skipped,
                "capped": result.capped,
                "reminder": reminder,
            },
        )
    return result


def send_batch(person_ids, *, actor, request=None) -> BatchResult:
    """The roll-out's "Send": invitation emails to the chosen owners who can
    get one (not invited yet, or expired); anyone else is skipped."""
    require(actor, "invite.send")
    wanted = _ids(person_ids)
    ov = overview()
    chosen = [e["person"] for e in ov.owners if e["person"].pk in wanted and e["can_email"]]
    result = send_capped(chosen, actor=actor, request=request)
    result.skipped += len(wanted) - len(chosen)
    return result


def reminders_due(ov: Overview, days: int | None = None, now=None) -> list[Invitation]:
    """Emailed invitations a reminder would go to: the owner hasn't signed up,
    the address doesn't bounce, and the last email or reminder is at least
    ``invitations.reminder_days`` old."""
    from community.rules import rule

    now = now or timezone.now()
    days = int(days if days is not None else (rule("invitations.reminder_days") or 7))
    cutoff = now - datetime.timedelta(days=days)
    out = []
    for e in ov.owners:
        inv = e["invitation"]
        if e["status"] not in WAITING or inv is None or inv.channel != InvitationChannel.EMAIL:
            continue
        if e["email_taken"]:  # its link could never be used (D-SHARED-INBOX)
            continue
        last = inv.reminded_at or inv.sent_at or inv.created_at
        if last <= cutoff:
            out.append(inv)
    return out


def send_reminders(*, actor, request=None) -> BatchResult:
    require(actor, "invite.resend")
    require(actor, "invite.send")
    return send_capped(reminders_due(overview()), actor=actor, request=request, reminder=True)


def preview(*, reminder: bool = False, version: str = "owner") -> dict:
    """The email as people will get it, with made-up details and the personal
    link shown as a placeholder (the link is made only when the email is
    sent). ``version``: "owner", "household" or "no_home" (B084)."""
    from accounts import invite_email

    ttl = datetime.timedelta(hours=settings.INVITE_TTL_HOURS)
    link = settings.PORTAL_BASE_URL + "/invite/[a personal link, made when it is sent]/"
    if version not in (invite_email.OWNER, invite_email.HOUSEHOLD, invite_email.NO_HOME):
        version = invite_email.OWNER
    parts = invite_email.compose(
        person=None,
        link=link,
        expires_at=timezone.now() + ttl,
        sample=version,
        reminder=reminder,
    )
    return {"subject": parts["subject"], "body": parts["text"]}


def _ids(values) -> set[int]:
    out = set()
    for v in values or ():
        text = str(v).strip()
        if text.isascii() and text.isdigit() and len(text) < 10:
            out.add(int(text))
    return out


# --- Who hasn't signed up (My items, the weekly board email) -------------------


def nudge_days() -> int:
    from community.rules import rule

    return int(rule("invitations.board_nudge_days") or 14)


def stale_person_ids(days: int | None = None, now=None) -> list[int]:
    """Current owners first invited at least ``days`` ago (an invitation not
    cancelled) who still have no login with a passkey or app (or working
    codes by phone, D164). A few queries,
    no bounce lookups: cheap enough for My items."""
    from allauth.mfa.models import Authenticator

    from community.models import Ownership, Person

    now = now or timezone.now()
    cutoff = now - datetime.timedelta(days=days if days is not None else nudge_days())
    with system_access("roll-out stale count"):
        # One query (0.56.0): the owners and the signed-up people as subqueries.
        owners = Ownership.objects.active().values("person_id")
        enrolled = Authenticator.objects.filter(
            type__in=[Authenticator.Type.TOTP, Authenticator.Type.WEBAUTHN]
        ).values("user_id")
        signed = Person.objects.filter(user__isnull=False, user_id__in=enrolled).values("pk")
        first = (
            Invitation.objects.filter(person_id__in=owners, revoked_at__isnull=True)
            # A letter nobody mailed or opened invited nobody yet.
            .exclude(
                channel=InvitationChannel.PAPER, mailed_at__isnull=True, opened_at__isnull=True
            )
            .exclude(person_id__in=signed)
            .values("person_id")
            .annotate(first=Min("created_at"))
            .filter(first__lte=cutoff)
            .values_list("person_id", flat=True)
        )
        found = set(first)
        if not found:
            return []
        # D164: a homeowner-side login whose codes by phone work signed up
        # too (asked only when someone is left, so My items stays cheap).
        logins = dict(
            Person.objects.filter(pk__in=found, user__isnull=False).values_list("pk", "user_id")
        )
    if logins:
        from accounts import phone_signin

        by_phone = phone_signin.working_user_ids(logins.values())
        found -= {pk for pk, uid in logins.items() if uid in by_phone}
    return sorted(found)


def stale_title(n: int, days: int) -> str:
    verb = "hasn't" if n == 1 else "haven't"
    return f"Invitations: {n} owner{'' if n == 1 else 's'} {verb} signed up after {days} days"


def board_items(user) -> list:
    """My items for the board (``invite.send``): one line with the count."""
    from core.my_items import Item
    from core.policy import can

    if not can(user, "invite.send"):
        return []
    days = nudge_days()
    n = len(stale_person_ids(days))
    if not n:
        return []
    return [
        Item(
            "Invitations",
            stale_title(n, days),
            "Send a gentle reminder, or print a letter for those with no working email",
            reverse("rollout") + "?status=stale",
            "info",
            nav="rollout",
        )
    ]


# The board email stops this many weeks after its first one (#655): a login is optional.
NUDGE_WEEKS = 4


def _invited_since(person_ids, since) -> bool:
    """Whether any of them was invited, reminded or sent a new link after ``since``."""
    with system_access("roll-out: invited lately"):
        return (
            Invitation.objects.filter(person_id__in=person_ids, revoked_at__isnull=True)
            .filter(Q(created_at__gt=since) | Q(reminded_at__gt=since) | Q(sent_at__gt=since))
            .exists()
        )


def nudge_needed(args, user=None) -> bool:
    """Whether an invited owner still has not signed up (``core.reminders``)."""
    return bool(stale_person_ids())


def weekly_board_nudge(now=None) -> int:
    """The Monday board email (held for a digest by members who chose one):
    the count only, and a link to Invitations. Returns the count. It stops after
    ``NUDGE_WEEKS`` weeks without a new invitation or reminder to any of them; the
    line on My items stays."""
    from comms.notify import mail_board
    from community.services import board_emails
    from core import reminders

    days = nudge_days()
    waiting = stale_person_ids(days, now=now)
    n = len(waiting)
    if not n:
        return 0
    since = (now or timezone.now()) - datetime.timedelta(days=days, weeks=NUDGE_WEEKS)
    if not _invited_since(waiting, since):
        return 0
    body = (
        f"{stale_title(n, days)[len('Invitations: ') :]}.\n\n"
        "From Invitations you can send them a gentle reminder (a new link; the old one "
        "stops working) or print a letter with an activation code for owners whose email is "
        "missing or bouncing. A login is optional: this email stops a few weeks after the "
        "last invitation or reminder.\n\n"
        f"{settings.PORTAL_BASE_URL}{reverse('rollout')}?status=stale\n\n"
        f"-- \n{settings.SITE_NAME}"
    )
    mail_board(
        board_emails(),
        subject=stale_title(n, days),
        body=body,
        area="People",
        reminder=reminders.ref("invitation_board"),
    )
    record_event("invite.rollout_nudge", metadata={"count": n, "days": days})
    return n


# --- Printed letters (feature paper_invitations) --------------------------------


_same_code: ContextVar[str] = ContextVar("rollout_same_code", default="")


@contextmanager
def code_for(key: str):
    """Inside the block a printed letter's code follows from ``key`` (the
    print-and-mail service's own key for that letter) and the server's secret:
    a send that stopped after the service took the letter makes the same code
    again, so the letter already printing still works."""
    token = _same_code.set(key)
    try:
        yield
    finally:
        _same_code.reset(token)


def _letter_code() -> str:
    key = _same_code.get()
    if not key:
        return new_code()
    digest = salted_hmac("accounts.rollout.letter_code", key, algorithm="sha256").digest()
    # 31 letters and digits: 32 bytes for 16 places keeps the bias negligible.
    number = int.from_bytes(digest, "big")
    out = []
    for _ in range(CODE_LENGTH):
        number, place = divmod(number, len(CODE_ALPHABET))
        out.append(CODE_ALPHABET[place])
    return "".join(out)


def new_code() -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))


def format_code(code: str) -> str:
    return "-".join(code[i : i + 4] for i in range(0, len(code), 4))


def normalize_code(text: str) -> str:
    """A typed code without spaces or dashes, upper case; "" if it cannot be
    one (wrong length or a character outside the alphabet)."""
    raw = "".join(ch for ch in (text or "")[:64] if ch not in " -\t").upper()
    if len(raw) != CODE_LENGTH or any(ch not in CODE_ALPHABET for ch in raw):
        return ""
    return raw


def code_problem(text: str) -> str:
    """What is visibly wrong with a typed code before it is looked up (its length, or
    a character no code has), in words; "" when it has the shape of a code."""
    raw = "".join(ch for ch in (text or "")[:64] if ch not in " -\t").upper()
    if not raw:
        return "Type the code from your letter."
    if len(raw) != CODE_LENGTH:
        many = "character" if len(raw) == 1 else "characters"
        return f"The code has {CODE_LENGTH} letters and numbers. You typed {len(raw)} {many}."
    if any(ch not in CODE_ALPHABET for ch in raw):
        return (
            "One of those characters is never in a code: codes have no letters I, L or O and "
            "no 0 or 1. Check it against your letter."
        )
    return ""


def code_url(code: str) -> str:
    return settings.PORTAL_BASE_URL + reverse("invite_landing", args=[code])


def entry_url() -> str:
    return settings.PORTAL_BASE_URL + reverse("invite_code")


def _require_letters(actor) -> None:
    from core import features

    require(actor, "invite.send")
    if not features.enabled("paper_invitations"):
        raise RolloutError("Printed invitation letters are switched off (Features).")


def names_words(names: list[str]) -> str:
    """ "Morgan Lee", "Morgan Lee and Casey Lee", "A, B and C"."""
    names = [n for n in names if n]
    if len(names) <= 1:
        return names[0] if names else ""
    return ", ".join(names[:-1]) + " and " + names[-1]


def home_groups(entries) -> list[tuple]:
    """One printed letter per home (D-OWNER-SETUP, owner 2026-12-19): the
    chosen owners grouped by their first home, in the order chosen. An owner
    with no home on record gets a letter of their own."""
    groups: dict = {}
    for entry in entries:
        homes = entry.get("homes") or homes_of(entry["person"])
        key = ("lot", homes[0].pk) if homes else ("person", entry["person"].pk)
        groups.setdefault(key, (homes[0] if homes else None, []))[1].append(entry)
    return list(groups.values())


# --- A letter that would reach a tenant (D-LETTER-TENANT, issue #676) -----------


class HeldLetters(RolloutError):
    """Some chosen letters would go to a home a tenant lives in. Nothing was made:
    a board member adds the owner's own mailing address, or says to send them there."""

    def __init__(self, held, others: int = 0):
        self.held = held  # [{"lot", "owners": [person, ...]}]
        self.others = others  # owners of other homes whose letters are made either way
        self.person_ids = [p.pk for h in held for p in h["owners"]]
        super().__init__(
            "A tenant lives at one of these homes and the owner has no mailing address of "
            "their own. Add the owner's mailing address first."
        )


def tenant_lot_ids() -> set[int]:
    """The homes with a tenant on record today."""
    from community.models import AccountContact, ContactKind

    today = timezone.localdate()
    with system_access("printed invitation: homes with a tenant"):
        return set(
            AccountContact.objects.filter(
                Q(end_date__isnull=True) | Q(end_date__gt=today),
                kind=ContactKind.TENANT,
                start_date__lte=today,
                account__lot_id__isnull=False,
            ).values_list("account__lot_id", flat=True)
        )


_UNIT = re.compile(r" (?:unit|apt|apartment|suite|ste) \w+$")


def _names_street(address: str, home) -> bool:
    """Whether a line of ``address`` names the home's street, however it is spelled
    ("12 Example Ln." and "12 Example Lane"), with its town on the same line or not."""
    from community.transfer_flow import _street_key

    first = (home.street_address or "").strip().split("\n")[0]
    parts = [_street_key(part) for part in first.split(",")]
    # "Unit 2, 7 Example Lane": the street is the part that starts with its number.
    street = next((p for p in parts if p[:1].isdigit()), parts[0])
    if not street:
        return False
    whole = f" {_street_key(first)} "
    for line in address.splitlines():
        if f" {street} " in f" {_street_key(line)} ":
            return True
        # The home typed with its town and no comma: "7 Example Lane Hillcrest PA".
        for part in (_street_key(p) for p in line.split(",")):
            part = _UNIT.sub("", part)  # "7 Example Ln Unit 2" (#753)
            if part[:1].isdigit() and " " in part and f" {part} " in whole:
                return True
    return False


def reaches_tenant(person, lot, tenants=None) -> bool:
    """Whether a letter to ``person`` about ``lot`` would be delivered to a home a
    tenant lives in: that home, or another of the person's own homes their mail goes
    to. True too when a rented home has no address of the owner's to send it to."""
    from community.services import current_homes, postal_address

    tenants = tenant_lot_ids() if tenants is None else tenants
    if lot is None or not tenants:
        return False
    homes = {h.pk: h for h in [lot, *current_homes(person)]}
    rented = [h for pk, h in homes.items() if pk in tenants]
    if not rented:
        return False
    address, _source = postal_address(person, lot)
    if not address.strip():
        return lot.pk in tenants
    return any(_names_street(address, h) for h in rented)


def _own_address_first(groups) -> tuple[list, list]:
    """``(groups, held)``: each home's letter is addressed to its first owner, so
    where that would reach a tenant an owner with an address of their own comes first;
    a home where no chosen owner has one is held."""
    tenants = tenant_lot_ids()
    out, held = [], []
    for lot, group in groups:
        if lot is not None and tenants:
            group = sorted(group, key=lambda e: reaches_tenant(e["person"], lot, tenants))
            if reaches_tenant(group[0]["person"], lot, tenants):
                held.append({"lot": lot, "owners": [e["person"] for e in group]})
        out.append((lot, group))
    return out, held


def _confirmed_groups(entries, *, to_home, seen) -> tuple[list[tuple], list[int]]:
    """The letters to make, and the person ids whose letter goes to a home with a
    tenant because the board member said so (``to_home``). A held home the board
    member was shown (``seen``) and did not confirm is left out; one they were not
    shown stops everything (``HeldLetters``)."""
    groups, held = _own_address_first(home_groups(entries))
    to_home, seen = _ids(to_home), _ids(seen)
    new = [h for h in held if not {p.pk for p in h["owners"]} & (to_home | seen)]
    if new:
        waiting = sum(len(h["owners"]) for h in held)
        raise HeldLetters(held, others=sum(len(g) for _lot, g in groups) - waiting)
    out_of, sent_home = set(), []
    for h in held:
        ids = {p.pk for p in h["owners"]}
        if ids & to_home:
            sent_home += sorted(ids)
        else:
            out_of.add(h["lot"].pk)
    groups = [g for g in groups if g[0] is None or g[0].pk not in out_of]
    if not groups:
        raise RolloutError(
            "No letter was made. Add the owner's own mailing address on their page, then "
            "choose them here again."
        )
    return groups, sent_home


def _home_invitations(lot, group, *, actor, request, sent_home=()) -> list[Invitation]:
    """A paper invitation for each owner of ``group`` (one home's letter),
    each naming the home; owners who can't get one are left out. None at all when
    the owner left first, whom the letter is addressed to, would get it at a home a
    tenant lives in and no board member said so (``sent_home``)."""
    out = []
    with transaction.atomic():
        for entry in group:
            try:
                inv = services.create_invitation(
                    person=entry["person"],
                    actor=actor,
                    request=request,
                    send_email=False,
                    channel=InvitationChannel.PAPER,
                )
            except services.InvitationError:
                continue
            if lot is not None:
                with system_access("printed invitation: home"):
                    Invitation.objects.filter(pk=inv.pk).update(letter_lot=lot)
                    inv.letter_lot = lot
            out.append(inv)
        if out and out[0].person_id not in sent_home and reaches_tenant(out[0].person, lot):
            transaction.set_rollback(True)
            return []
    return out


def _share_code(invitations, code: str, *, mailed: bool = False) -> None:
    """Give the letter's code to every owner it covers (only its hash is kept)."""
    now = timezone.now()
    with system_access("printed invitation"):
        for inv in invitations:
            locked = Invitation.objects.select_for_update().get(pk=inv.pk)
            locked.set_token_hash(services.token_hash(code))
            locked.sent_at = now
            locked.send_count = (locked.send_count or 0) + 1
            locked.save(update_fields=["token_hash", "past_hashes", "sent_at", "send_count"])
            inv.token_hash, inv.sent_at, inv.send_count = (
                locked.token_hash,
                locked.sent_at,
                locked.send_count,
            )


def _bind_letter(invitations) -> None:
    """Tie the invitations of one mailed letter together before its code is
    made: they share a hash nobody holds (the code is made at the final
    render), so a later letter for one of the home's owners is never
    rotated by this one."""
    placeholder = services.token_hash(new_code())
    with system_access("printed invitation: one letter"):
        Invitation.objects.filter(pk__in=[i.pk for i in invitations]).update(token_hash=placeholder)
    for inv in invitations:
        inv.token_hash = placeholder


def letter_siblings(inv: Invitation) -> list[Invitation]:
    """The open printed invitations one home's letter covers (``inv`` first):
    those of the same home that share this letter's current code."""
    if not inv.letter_lot_id or not inv.token_hash:
        return [inv]
    with system_access("printed invitation: the home's owners"):
        others = list(
            Invitation.objects.pending()
            .filter(
                channel=InvitationChannel.PAPER,
                letter_lot_id=inv.letter_lot_id,
                token_hash=inv.token_hash,
            )
            .exclude(pk=inv.pk)
            .select_related("person")
            .order_by("created_at", "pk")
        )
    return [inv, *others]


def print_letters(person_ids, *, actor, request=None, to_home=(), seen=()) -> tuple[bytes, int]:
    """Make a printed invitation for the chosen owners with no login whose
    email is missing or bouncing, ONE LETTER PER HOME (D-OWNER-SETUP, owner
    2026-12-19), and return (PDF, letters). Each letter has a new one-time
    code (only its hash is kept), shared by every owner it covers and valid
    for ``invitations.letter_days``; printing again replaces the earlier
    code. The PDF is made inside the transaction and never stored: if it
    cannot be made, no code is issued. A letter that would reach a tenant waits
    for a board member's word (``HeldLetters``, D-LETTER-TENANT)."""
    _require_letters(actor)
    wanted = _ids(person_ids)
    ov = overview()
    chosen = [e for e in ov.owners if e["person"].pk in wanted and e["can_letter"]]
    if not chosen:
        raise RolloutError(NO_LETTER_FOR)
    groups, sent_home = _confirmed_groups(chosen[:MAX_BATCH], to_home=to_home, seen=seen)
    letters = []
    with transaction.atomic():
        for lot, group in groups:
            invs = _home_invitations(lot, group, actor=actor, request=request, sent_home=sent_home)
            if not invs:
                continue
            code = new_code()
            _share_code(invs, code)
            entry = next(e for e in group if e["person"].pk == invs[0].person_id)
            letters.append(
                {
                    "entry": entry,
                    "invitation": invs[0],
                    "code": code,
                    "names": names_words([i.person.display_name for i in invs]),
                    "invitations": invs,
                }
            )
        if not letters:
            raise RolloutError("None of these owners can get a letter now.")
        data = letters_pdf(letters)
        people = [i.person_id for x in letters for i in x["invitations"]]
        record_event(
            "invite.letters_printed",
            actor=actor,
            request=request,
            # Which owners got a code (ids only, BUG-004): a sign-up from a
            # letter can be traced to the letter and who printed it.
            metadata={
                "count": len(letters),
                "skipped": len(wanted) - len(people),
                "person_ids": ",".join(str(x) for x in people),
                "to_tenant_home": ",".join(str(x) for x in sent_home),
            },
        )
    return data, len(letters)


def homes_of(person) -> list:
    """The homes ``person`` is on the deed of today (oldest first)."""
    from community.models import Ownership

    with system_access("printed invitation: homes"):
        return [
            o.lot
            for o in Ownership.objects.active()
            .filter(person=person)
            .select_related("lot")
            .order_by("start_date", "pk")
        ]


def invitation_letter_pdf(inv: Invitation, *, final: bool = False) -> bytes:
    """One printed invitation (the same two pages as Print letters) for a
    letter sent by mail (0.71.0, comms/document_send.py), covering every owner
    of the home it was made for (D-OWNER-SETUP). ``final`` (it is being
    printed or handed to the print-and-mail service) gives it a new one-time
    code, replacing any earlier one; otherwise a sample code is shown and
    nothing changes."""
    with system_access("printed invitation"):
        person = inv.person
        letter_home = inv.letter_lot
    homes = homes_of(person)
    if letter_home is not None:
        # The home the letter was made for comes first (an owner of two homes).
        homes = [letter_home, *(h for h in homes if h.pk != letter_home.pk)]
    # Not an owner who left the deed since (a sale planned for a later day).
    siblings = [inv, *(s for s in letter_siblings(inv)[1:] if services.matches_record(s))]
    code = "X" * CODE_LENGTH
    if final:
        if inv.status in ("accepted", "revoked", "expired") or not services.matches_record(inv):
            raise RolloutError("This invitation can no longer be used.")
        code = _letter_code()
        with transaction.atomic():
            _share_code(siblings, code)
    with system_access("printed invitation: names"):
        names = names_words([i.person.display_name for i in siblings])
    entry = {"person": person, "homes": homes}
    return letters_pdf([{"entry": entry, "invitation": inv, "code": code, "names": names}])


def mail_letters(
    person_ids, *, mail_class: str = "first_class", actor, request=None, to_home=(), seen=()
) -> dict:
    """Send printed invitations by mail (owner 2026-12-04): for each chosen
    owner with no login whose email is missing or bouncing, a paper
    invitation (as Print letters) in a Paper mail letter of its own, sent at
    once through the print-and-mail service when it is ready (its code is
    made only then, so the letter the service prints is the one that
    works), otherwise waiting in Paper mail, where printing it makes the
    code. Nothing needs to come back: the owner signs up with the code or
    the QR link. One batch at a time, and an owner whose letter is already in
    Paper mail or on its way gets no second one, which would stop the code in
    the first (``recent``). Returns counts and the mailing ids."""
    _require_letters(actor)
    require(actor, "mail.print")
    # A session lock, not a transaction: the letters the service took stay
    # recorded whatever happens to the rest of the batch.
    keys = [locks.table_key("rollout_mail_letters"), 0]
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s, %s)", keys)
        if not cursor.fetchone()[0]:
            raise RolloutError(
                "Invitation letters are being sent right now. Paper mail shows each one; "
                "wait until they are done before sending more."
            )
    try:
        return _mail_letters(
            person_ids,
            mail_class=mail_class,
            actor=actor,
            request=request,
            to_home=to_home,
            seen=seen,
        )
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(%s, %s)", keys)


def _letter_under_way(entry) -> bool:
    """The owner's open invitation is in a Paper mail letter of the last
    ``LETTER_REMAIL_DAYS`` that was not closed as not sent."""
    from comms import document_send

    inv = entry["invitation"]
    if inv is None or inv.channel != InvitationChannel.PAPER:
        return False
    if inv.status not in ("queued", "pending"):  # queued: its code is made when it prints
        return False
    since = timezone.now() - datetime.timedelta(days=LETTER_REMAIL_DAYS)
    keys = {inv.pk}
    if inv.letter_lot_id and inv.token_hash:
        # The mailing names one of the home's owners and its letter covers them
        # all, also once that one's own invitation is replaced.
        with system_access("printed invitation: one letter"):
            others = list(
                Invitation.objects.filter(
                    channel=InvitationChannel.PAPER,
                    letter_lot_id=inv.letter_lot_id,
                    token_hash=inv.token_hash,
                ).select_related("person")
            )
            # Not a letter still waiting for someone who left: it can't be printed.
            keys |= {o.pk for o in others if o.sent_at is not None or services.matches_record(o)}
    return any(document_send.mailed_since("invitation", str(k), since) for k in sorted(keys))


def _mail_letters(person_ids, *, mail_class: str, actor, request, to_home=(), seen=()) -> dict:
    from comms import document_send, mailhold

    wanted = _ids(person_ids)
    ov = overview()
    chosen = [e for e in ov.owners if e["person"].pk in wanted and e["can_letter"]]
    if not chosen:
        raise RolloutError(NO_LETTER_FOR)
    out = {"sent": 0, "waiting": 0, "failed": 0, "test": 0, "skipped": 0, "mailings": []}
    fresh = [e for e in chosen if not _letter_under_way(e)]
    out["recent"] = len(chosen) - len(fresh)
    if not fresh:
        raise RolloutError(
            "Nothing was sent: these owners already have an invitation letter in Paper mail or "
            "on its way. If it is still waiting there, mark it as not sent to make a new one; if "
            "it was mailed and got lost, use Print letters."
        )
    groups, sent_home = _confirmed_groups(fresh[:MAX_BATCH], to_home=to_home, seen=seen)
    held_out = len(fresh[:MAX_BATCH]) - sum(len(g) for _l, g in groups)
    out["skipped"] += held_out
    for lot, group in groups:
        # One letter per home (D-OWNER-SETUP): its owners share one code.
        invs = _home_invitations(lot, group, actor=actor, request=request, sent_home=sent_home)
        out["skipped"] += len(group) - len(invs)
        if not invs:
            continue
        _bind_letter(invs)
        inv = invs[0]
        try:
            # G2: while sign-ups are open, home letters may go through the
            # print-and-mail service past the pre-launch message hold.
            with mailhold.home_letters():
                result = document_send.send(
                    "invitation",
                    str(inv.pk),
                    channel=document_send.MAIL,
                    mail_class=mail_class,
                    actor=actor,
                    request=request,
                    prepared=True,
                )
        except document_send.SendError:
            out["skipped"] += len(invs)
            continue
        out["mailings"].append(result["mailing_id"])
        if inv.person_id in sent_home:
            record_event(
                "invite.letters_to_tenant_home",
                actor=actor,
                request=request,
                metadata={"person_ids": ",".join(str(i.person_id) for i in invs)},
            )
        post = result["post"]
        if post in ("service", "service_queued"):
            out["sent"] += 1
            if post == "service":  # DocuPost's is marked once it says it was mailed
                record_mailed([i.pk for i in invs], actor=actor, request=request)
        elif post == "service_test":
            out["test"] += 1
        elif post == "service_failed":
            out["failed"] += 1
        else:
            out["waiting"] += 1
    out["skipped"] += len(wanted) - len(chosen)
    if not out["mailings"]:
        raise RolloutError("None of these owners can get a letter now.")
    return out


def _long(value) -> str:
    day = timezone.localdate(value) if isinstance(value, datetime.datetime) else value
    return f"{day:%B} {day.day}, {day.year}"


def letters_pdf(letters: list[dict]) -> bytes:
    """The printed invitations in the house style (0.58.0), two pages per
    owner, each owner starting on a new sheet. Page 1: the letterhead, the
    owner at the envelope window, the date and the board's welcome letter
    (D157) with the closing. Page 2, "Getting started with the owner portal":
    the personal activation code in a box with its QR code, the sign-up steps and
    how to pay. Both pages carry the letterhead and the footer."""
    from community import welcome_letter
    from community.services import postal_address
    from core import pdf

    paras: list = []
    for i, letter in enumerate(letters):
        entry = letter["entry"]
        person = entry["person"]
        lot = entry["homes"][0] if entry["homes"] else None
        address, _source = postal_address(person, lot)
        if i:
            paras.append(("pagebreak", ""))
        # Page 1: the board's formal welcome letter (owner 2026-12-01, D157).
        names = letter.get("names") or person.display_name
        paras += welcome_letter.letter_pdf_paragraphs(
            names=names,
            address_lines=[x for x in (address or "").splitlines() if x.strip()],
            salutation=names,
            person=person,
            lot=lot,
            signup=welcome_letter.CODE_ON_NEXT_PAGE,
            kind=welcome_letter.invitation_kind(person, lot),
        )
        # No "get these by email" box (#664): its QR code came before the one that
        # activates the account, and led to a sign-in the owner doesn't have yet.
        paras += pdf.letter_closing()
        paras.append(("pagebreak", ""))
        paras += getting_started_paragraphs(letter, lot)
    return pdf.render(paras, title="Invitation letters")


def getting_started_paragraphs(letter: dict, lot) -> list:
    """Page 2 of a printed invitation: the activation code box with its QR code,
    the steps to sign up, and how to pay the monthly charge."""
    from accounts import phone_signin
    from community.terms import term_text
    from core import pdf
    from core.qr import matrix
    from ledger.services import check_payment_details
    from payments.services import (
        ONLINE_METHODS,
        autopay_on,
        check_lead,
        checks_accepted,
        online_payments_enabled,
    )

    inv, code = letter["invitation"], letter["code"]
    # Only the ways that work here now, as on the sign-up page.
    ways = (
        "a passkey or an authenticator app"
        if phone_signin.community_reasons()
        else "a passkey, an authenticator app or a text code"
    )
    out: list = [
        *pdf.letterhead(continues=True),
        ("gap", ""),
        ("heading", "Getting started with the owner portal"),
        ("space", ""),
        (
            "para",
            f"Your account on the owner portal is ready for you to activate at "
            f"{pdf.portal_address()}. Your home's activation code:",
        ),
        ("box_start", ""),
        ("big", format_code(code)),
        (
            "normal",
            f"Go to {pdf.plain(entry_url())} and type the code, or scan the QR code "
            "below with your phone's camera.",
        ),
        (
            "qr",
            pdf.QrBlock(
                matrix(code_url(code)),
                caption=(
                    "**Scan to activate your account**",
                    "Opens the activation page with your code filled in.",
                    "",
                    f"**The code works once and expires on {_long(inv.expires_at)}.**",
                    "Keep this letter private: the code is for your home's owners only. It "
                    "is not a password, and nobody from the association will ask you for it.",
                    "You were sent this letter because you have been added as a member "
                    "of the association. Questions? Ask the board.",
                    # 0.88.0 review P-L4: the neutral safety line, as in the email.
                    f"To be safe, you can also open the portal by typing "
                    f"{pdf.portal_address()} into your browser.",
                ),
            ),
        ),
        ("box_end", ""),
        ("space", ""),
        ("subheading", "Activating your account"),
        # D-OWNER-SETUP (owner 2026-12-19): one code per home, no password.
        ("normal", "1.  Pick your name (one code per home; you can invite the other owners)."),
        ("normal", "2.  Confirm an email address of your own (we email you a 6-digit number)."),
        (
            "normal",
            f"3.  Choose how you sign in: {ways}. No password needed.",
        ),
        ("space", ""),
        (
            "para",
            "You need an email address to use the portal. If you would rather not, nothing "
            "changes: official notices keep coming by mail.",
        ),
        ("subheading", term_text("Paying your {term}")),
    ]
    if online_payments_enabled():
        from ledger.go_live import online_from

        out.append(
            (
                "para",
                # Online first (owner 2026-12-04).
                f"**Pay online{online_from()}, the quickest way:** in the owner portal, use "
                f"**Pay now** on My account to pay {ONLINE_METHODS}."
                + (
                    " Or set up autopay there to pay your regular charge automatically when due."
                    if autopay_on()
                    else ""
                ),
            )
        )
    else:
        out.append(("para", "In the owner portal you can see your account and statements."))
    if lot is not None:
        details = check_payment_details(lot)
        # The check paragraph only while checks are accepted (D161, rule
        # payments.accept_checks) and a remit-to address is set.
        if details["remit_lines"] and checks_accepted():
            out.append(
                (
                    "para",
                    f"{check_lead()}Make it payable to **{pdf.plain(details['payable_to'])}**, "
                    f"mail it to {pdf.plain(', '.join(details['remit_lines']))} and write your "
                    f"account number **{pdf.plain(details['account_number'])}** in the memo.",
                )
            )
        elif not online_payments_enabled():
            out.append(("para", "To pay, please contact the board to arrange payment."))
    out += [
        ("gap", ""),
        (
            "small",
            "You were sent this letter because you have been added as a member of "
            "the association. If you have any questions, please ask the board.",
        ),
    ]
    return out


def letters_to_mail() -> list[Invitation]:
    """Printed letters still open and not yet recorded as mailed."""
    with system_access("letters to mail"):
        rows = list(
            Invitation.objects.pending()
            # Printed (a code was made): a letter waiting in Paper mail only
            # holds a placeholder hash and no sent_at.
            .filter(channel=InvitationChannel.PAPER, mailed_at__isnull=True, sent_at__isnull=False)
            .exclude(token_hash="")  # nosec B106 - an empty hash, not a password
            .order_by("created_at")
        )
    # One letter per home (D-OWNER-SETUP): its owners share a code, one row.
    seen, out = set(), []
    for inv in rows:
        if inv.token_hash in seen:
            continue
        seen.add(inv.token_hash)
        out.append(inv)
    return out


def record_mailed(invitation_ids, *, actor, request=None) -> int:
    """The board posted the letters: record them as mailed (the roll-out's
    "Letter mailed"). Returns how many."""
    _require_letters(actor)
    return _mark_mailed(_ids(invitation_ids), when=timezone.now(), by=actor, request=request)


def letter_went_out(inv: Invitation, when, by=None) -> int:
    """The Paper mail letter of ``inv`` was mailed, by hand or by the
    print-and-mail service (``Document.after_mailed``)."""
    return _mark_mailed({inv.pk}, when=when, by=by, request=None)


def _mark_mailed(wanted: set[int], *, when, by, request) -> int:
    with transaction.atomic(), system_access("record letters mailed"):
        # A home's letter covers its owners (D-OWNER-SETUP): mark them all, also when
        # the one it was addressed to has left since and their own invitation is closed. A
        # letter never printed (no code sent) reached nobody, so it marks no one else (#753).
        hashes = set(
            Invitation.objects.filter(
                pk__in=wanted, channel=InvitationChannel.PAPER, sent_at__isnull=False
            )
            .exclude(token_hash="")  # nosec B106 - an empty hash, not a password
            .values_list("token_hash", flat=True)
        )
        if hashes:
            wanted |= set(
                Invitation.objects.pending()
                .filter(channel=InvitationChannel.PAPER, token_hash__in=hashes)
                .values_list("pk", flat=True)
            )
        rows = list(
            Invitation.objects.select_for_update()
            .pending()
            .filter(pk__in=wanted, channel=InvitationChannel.PAPER, mailed_at__isnull=True)
        )
        for inv in rows:
            inv.mailed_at = when
            inv.mailed_by = by
            inv.save(update_fields=["mailed_at", "mailed_by"])
        if rows:
            record_event(
                "invite.letters_mailed",
                actor=by,
                request=request,
                metadata={"count": len(rows)},
            )
    return len(rows)
