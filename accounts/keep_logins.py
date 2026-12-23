"""Keep the real logins across a demo reseed (decision D53).

``infra/poc/reseed-demo.sh`` replaces the whole database with a demo dataset.
Before it empties the database it runs ``keep_logins export`` (with the
owner role) into a root-only temporary file; after migrating, and before
seeding, ``keep_logins import`` puts them back; the file is shredded.

Kept: every login that no seed created, i.e. not linked to a demo person
(whose names end in "(demo)"), with

* the login itself, under the same id: a passkey names its login by id, so a
  new id would make the passkey useless (allauth's WebAuthn user handle);
  password hash, active flag and dates;
* its MFA authenticators (passkeys, authenticator app, recovery codes) and
  its email addresses as allauth stores them;
* its person (name and email) and an active sysadmin role, if any;
* the server-task history its owner started (same ids, so the reseed task
  that is running can report back), and the backup heartbeats.

* every security hold and cool-down on those logins (D-RESEED: a reseed
  never lifts one): passkey and app holds after a phone-code sign-in,
  phone sign-in's wait and send counters, the lock after a recovery, and the
  sign-in lockouts and rate limits in the database cache.
* a suspended or removed login's state (D-SUSPEND): its status rows are
  community data and reset, so the import writes one new append-only
  ``LoginStatusEvent`` by the portal ("carried over from before the demo
  reset") that restores it: a suspension with its reason category and, for
  an emergency one nobody confirmed, its original automatic-lift time (the
  24-hour rule still runs, Lift is offered); a removal stays a removal.
  Never lifted silently. The suspender is kept when that login is kept
  (so they still can't confirm or lift their own emergency suspension);
  otherwise the row is marked "suspender unknown" and two board members
  confirm it (BUG-004).

Not kept: homes, board seats, offices, other roles, pending recoveries and
assisted resets (they start again), and everything else; the dataset brings
its own. Demo logins are never exported.
"""

from __future__ import annotations

import datetime
import json

from django.conf import settings
from django.core.management.color import no_style
from django.db import connection, transaction
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime

from community import demo
from core import offsite

FORMAT = 1
HEARTBEATS = ("backup_local", "backup_offsite")


def _kept_beat(name) -> bool:
    """The backups' own beats, with every one of the off-site lock's (which
    bucket the proof is of, whether the last check could tell)."""
    return name in HEARTBEATS or str(name or "").startswith(offsite.LOCK_BEAT)


TASK_FIELDS = (
    "id",
    "kind",
    "dataset",
    "attach_requester",
    "requested_by_id",
    "requested_at",
    "state",
    "started_at",
    "finished_at",
    "summary",
    "output_tail",
    "audited_at",
    "backup",
    "notified_at",
)


class KeepLoginsError(Exception):
    pass


def _require_demo_allowed() -> None:
    if not settings.SEED_DEMO_ALLOWED:
        raise KeepLoginsError("Refusing: only on a demo deployment (SEED_DEMO_ALLOWED=true).")


def _iso(value) -> str | None:
    return value.isoformat() if value is not None else None


def _dt(value):
    return parse_datetime(value) if value else None


def kept_users():
    """Logins no seed created (not linked to a demo person)."""
    from accounts.models import User
    from community.models import Person
    from core import keep_config
    from core.scoping import system_access

    with system_access("keep_logins: find demo people"):
        demo_user_ids = set(
            Person.objects.filter(
                user__isnull=False, display_name__endswith=demo.DEMO_SUFFIX
            ).values_list("user_id", flat=True)
        )
    # A "former login" keep_config made for a kept record is never a login.
    former = f"@{keep_config.FORMER_DOMAIN}"
    return (
        User.objects.exclude(pk__in=demo_user_ids).exclude(email__iendswith=former).order_by("pk")
    )


def export_data() -> dict:
    from allauth.account.models import EmailAddress
    from allauth.mfa.models import Authenticator

    from community.models import Person, Role, RoleAssignment
    from core.models import Heartbeat, HostTask
    from core.scoping import system_access

    _require_demo_allowed()
    users = []
    kept_ids = set()
    with system_access("keep_logins export"):
        kept_ids_all = set(kept_users().values_list("pk", flat=True))
        for user in kept_users():
            kept_ids.add(user.pk)
            person = Person.objects.filter(user=user).first()
            roles = []
            if person is not None:
                active = RoleAssignment.objects.filter(person=person, role=Role.SYSADMIN).active()
                roles = [
                    {
                        "role": r.role,
                        "start_date": r.start_date.isoformat(),
                        # A scheduled end is kept, or the restored role would never
                        # end (CodeRabbit sweep signin-security F005).
                        "end_date": r.end_date.isoformat() if r.end_date else None,
                        "citation": r.citation,
                    }
                    for r in active
                ]
            users.append(
                {
                    "id": user.pk,
                    "email": user.email,
                    "password": user.password,
                    "is_active": user.is_active,
                    "is_staff": user.is_staff,
                    "is_superuser": user.is_superuser,
                    "date_joined": _iso(user.date_joined),
                    "last_login": _iso(user.last_login),
                    "session_generation": user.session_generation,
                    "person": (
                        {"display_name": person.display_name, "email": person.email}
                        if person is not None
                        else None
                    ),
                    "roles": roles,
                    "authenticators": [
                        {
                            "type": a.type,
                            "data": a.data,
                            "created_at": _iso(a.created_at),
                            "last_used_at": _iso(a.last_used_at),
                            "hold": _hold(a, kept_ids_all),
                        }
                        for a in Authenticator.objects.filter(user=user).order_by("pk")
                    ],
                    **_security_holds(user),
                    "login_status": _login_status(user),
                    "email_addresses": [
                        {"email": e.email, "verified": e.verified, "primary": e.primary}
                        for e in EmailAddress.objects.filter(user=user).order_by("pk")
                    ],
                }
            )
    tasks = [
        {f: (_iso(v) if isinstance(v, datetime.datetime) else v) for f, v in row.items()}
        for row in HostTask.objects.filter(requested_by_id__in=kept_ids)
        .order_by("pk")
        .values(*TASK_FIELDS)
    ]
    heartbeats = [
        {"name": h.name, "at": _iso(h.at)} for h in Heartbeat.objects.all() if _kept_beat(h.name)
    ]
    return {
        "format": FORMAT,
        "users": users,
        "tasks": tasks,
        "heartbeats": heartbeats,
        "cache": _cache_rows(),
    }


def import_data(data: dict) -> tuple[int, int]:
    """Re-create the exported logins in a freshly migrated database. Returns
    (logins, tasks). Refuses if any of the ids or emails is already taken."""
    from allauth.account.models import EmailAddress
    from allauth.mfa.models import Authenticator

    from accounts.models import User
    from audit.models import Channel
    from audit.services import record_event
    from community import services as community
    from community.models import RoleAssignment
    from core.models import Heartbeat, HostTask
    from core.policy import SYSTEM
    from core.scoping import system_access

    _require_demo_allowed()
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise KeepLoginsError("Not a keep_logins file this version can read.")
    users = data.get("users") or []
    ids = [u["id"] for u in users]
    emails = [u["email"].lower() for u in users]
    if User.objects.filter(pk__in=ids).exists() or any(
        User.objects.filter(email__iexact=e).exists() for e in emails
    ):
        raise KeepLoginsError("Refusing: a login with one of those ids or emails already exists.")
    carried = 0
    with transaction.atomic():
        for row in users:
            user = User(
                pk=row["id"],
                email=row["email"],
                password=row["password"],
                is_active=row["is_active"],
                is_staff=row.get("is_staff", False),
                is_superuser=row.get("is_superuser", False),
                date_joined=_dt(row["date_joined"]) or timezone.now(),
                last_login=_dt(row.get("last_login")),
                session_generation=row.get("session_generation", 0),
            )
            user.save(force_insert=True)
            for a in row.get("authenticators", []):
                authenticator = Authenticator.objects.create(
                    user=user,
                    type=a["type"],
                    data=a["data"],
                    created_at=_dt(a["created_at"]) or timezone.now(),
                    last_used_at=_dt(a.get("last_used_at")),
                )
                _restore_hold(user, authenticator, a.get("hold"), set(ids))
            _restore_security_holds(user, row)
            for e in row.get("email_addresses", []):
                EmailAddress.objects.create(
                    user=user, email=e["email"], verified=e["verified"], primary=e["primary"]
                )
            person_row = row.get("person")
            if person_row:
                person = community.record_person(
                    display_name=person_row["display_name"],
                    email=person_row.get("email", ""),
                    actor=SYSTEM,
                )
                community.link_login(person, user, actor=SYSTEM)
                for r in row.get("roles", []):
                    assignment = community._record_role(
                        person=person,
                        role=r["role"],
                        start_date=parse_date(r["start_date"]),
                        appointed_by="",
                        citation=r.get("citation") or "kept across a demo reseed",
                        actor=SYSTEM,
                        request=None,
                    )
                    if r.get("end_date"):
                        with system_access("keep_logins: a kept role's end"):
                            RoleAssignment.objects.filter(pk=assignment.pk).update(
                                end_date=parse_date(r["end_date"])
                            )
        kept = set(ids)
        # After every kept login exists, so a suspender who is kept can be
        # named on the carried row (BUG-004).
        by_pk = {u.pk: u for u in User.objects.filter(pk__in=kept)}
        for row in users:
            carried += _restore_login_status(by_pk[row["id"]], row.get("login_status"), by_pk)
        tasks = 0
        for t in data.get("tasks") or []:
            if t.get("requested_by_id") not in kept:
                continue
            values = {f: t.get(f) for f in TASK_FIELDS}
            for f in ("requested_at", "started_at", "finished_at", "audited_at", "notified_at"):
                values[f] = _dt(values[f])
            values["dataset"] = values["dataset"] or ""
            values["backup"] = values["backup"] or ""
            values["attach_requester"] = values["attach_requester"] is True
            values["summary"] = values["summary"] or ""
            values["output_tail"] = values["output_tail"] or ""
            HostTask(**values).save(force_insert=True)
            tasks += 1
        for h in data.get("heartbeats") or []:
            if _kept_beat(h.get("name")) and h.get("at"):
                Heartbeat.objects.update_or_create(name=h["name"], defaults={"at": _dt(h["at"])})
        _restore_cache(data.get("cache") or [])
        # New rows (demo logins, later tasks) continue after the kept ids.
        with connection.cursor() as cursor:
            for statement in connection.ops.sequence_reset_sql(no_style(), [User, HostTask]):
                cursor.execute(statement)
        record_event(
            "system.logins_kept",
            actor=None,
            channel=Channel.CLI,
            metadata={"count": len(users), "tasks": tasks, "status_carried": carried},
        )
    return len(users), tasks


# --- Security holds and cool-downs (a reseed must never lift one) ------------------------
# A passkey or app added after a phone-code sign-in stays held for 24 hours
# (AuthenticatorHold); a new phone number waits before it signs in
# (PhoneSignIn.usable_from) and the send limits count (PhoneCodeEvent); the
# lock after a completed self-service recovery lasts (AccountRecovery);
# sign-in lockouts and rate limits (django-axes, allauth, the recovery and
# setup-link forms) live in the database cache table, whose live entries are
# copied as stored. Pending requests (a recovery still waiting, an assisted
# reset) are not kept: they start again, which is never weaker.


def _hold(authenticator, kept: set[int]) -> dict | None:
    from accounts.models import AuthenticatorHold

    hold = AuthenticatorHold.objects.unscoped("keep_logins").filter(authenticator=authenticator)
    hold = hold.first()
    if hold is None:
        return None
    return {
        "kind": hold.kind,
        "created_at": _iso(hold.created_at),
        "active_from": _iso(hold.active_from),
        "confirmed_by": hold.confirmed_by_id if hold.confirmed_by_id in kept else None,
        "confirmed_at": _iso(hold.confirmed_at),
    }


def _security_holds(user) -> dict:
    from accounts.models import AccountRecovery, PhoneCodeEvent, PhoneSignIn

    now = timezone.now()
    phone = PhoneSignIn.objects.unscoped("keep_logins").filter(user=user).first()
    recoveries = []
    for r in AccountRecovery.objects.unscoped("keep_logins").filter(
        subject=user, completed_at__isnull=False
    ):
        if r.lock_until and r.lock_until > now:
            recoveries.append(
                {
                    f: _iso(getattr(r, f))
                    if isinstance(getattr(r, f), datetime.datetime)
                    else getattr(r, f)
                    for f in RECOVERY_FIELDS
                }
            )
    return {
        "phone_signin": (
            {
                "number": phone.number,
                "usable_from": _iso(phone.usable_from),
                "previous_number": phone.previous_number,
                "last_verified_at": _iso(phone.last_verified_at),
                "previous_verified_at": _iso(phone.previous_verified_at),
                "created_at": _iso(phone.created_at),
                "updated_at": _iso(phone.updated_at),
            }
            if phone is not None
            else None
        ),
        "phone_code_events": [
            {"kind": e.kind, "ip_hash": e.ip_hash, "at": _iso(e.at)}
            for e in PhoneCodeEvent.objects.unscoped("keep_logins")
            .filter(user=user, at__gte=now - datetime.timedelta(days=2))
            .order_by("pk")
        ],
        "recoveries": recoveries,
    }


RECOVERY_FIELDS = (
    "started_at",
    "wait_hours",
    "lock_hours",
    "ready_at",
    "expires_at",
    "completed_at",
    "shortened_ready_at",
)


def _restore_hold(user, authenticator, hold: dict | None, kept: set[int]) -> None:
    from accounts.models import AuthenticatorHold

    if not hold:
        return
    AuthenticatorHold.objects.create(
        user=user,
        authenticator=authenticator,
        kind=hold["kind"],
        created_at=_dt(hold["created_at"]) or timezone.now(),
        active_from=_dt(hold["active_from"]),
        confirmed_by_id=hold.get("confirmed_by") if hold.get("confirmed_by") in kept else None,
        confirmed_at=_dt(hold.get("confirmed_at")),
    )


def _restore_security_holds(user, row: dict) -> None:
    from accounts.models import AccountRecovery, PhoneCodeEvent, PhoneSignIn

    phone = row.get("phone_signin")
    if phone:
        PhoneSignIn.objects.create(
            user=user,
            number=phone["number"],
            usable_from=_dt(phone["usable_from"]),
            previous_number=phone.get("previous_number", ""),
            last_verified_at=_dt(phone.get("last_verified_at")),
            previous_verified_at=_dt(phone.get("previous_verified_at")),
            created_at=_dt(phone.get("created_at")) or timezone.now(),
            updated_at=_dt(phone.get("updated_at")) or timezone.now(),
        )
    for e in row.get("phone_code_events") or []:
        PhoneCodeEvent.objects.create(
            user=user, kind=e["kind"], ip_hash=e["ip_hash"], at=_dt(e["at"])
        )
    for r in row.get("recoveries") or []:
        values = {f: r.get(f) for f in RECOVERY_FIELDS}
        for f in ("started_at", "ready_at", "expires_at", "completed_at", "shortened_ready_at"):
            values[f] = _dt(values[f])
        AccountRecovery.objects.create(subject=user, **values)


# --- Suspended and removed logins (D-SUSPEND, D-RESEED) -----------------------------------
# The status rows are reset with the data, but a kept login that was switched
# off must still say why: otherwise the page offers no Lift and an emergency
# suspension never lifts by itself. One new row restores the state.

CARRIED_NOTE = "Carried over from before the demo reset."


def _login_status(user) -> dict | None:
    """A switched-off login's suspension or removal, or None."""
    from accounts import suspension

    if user.is_active:
        return None
    state = suspension.state_of(user)
    if state.removed is not None:
        return {"removed": True, "reason": state.removed.reason}
    if state.suspension is not None:
        return {
            "removed": False,
            "reason": state.suspension.reason,
            # Confirmed (or a homeowner's): a lasting suspension. Waiting for
            # a confirmation: still emergency, lifting at the same time.
            "emergency": state.waiting_confirmation,
            "expires_at": _iso(state.lifts_at),
            # Who suspended it (matched to a kept login on import) and
            # whether it switched the login off (BUG-001, BUG-004).
            "by_id": None if state.suspension.suspender_unknown else state.suspension.by_id,
            "switched_off": state.suspension.switched_off,
        }
    return None  # switched off by the break-glass lock: no event, as before


def _restore_login_status(user, status, kept_users=None) -> int:
    """Write the one carried-over row (by the portal). Returns 1 or 0.

    A suspension names its suspender when that login is kept (``by``); when
    not, it is marked ``suspender_unknown``, so nobody kept counts as "not
    the suspender" by default (two board members confirm it). It switches
    the login back on when lifted only if the original switched it off."""
    from accounts.models import LoginEventKind, LoginReason, LoginStatusEvent

    if not isinstance(status, dict) or user.is_active:
        return 0
    reason = status.get("reason") or ""
    if reason not in LoginReason.values:
        reason = LoginReason.OTHER
    if status.get("removed") is True:
        LoginStatusEvent.objects.create(
            subject=user,
            kind=LoginEventKind.REMOVAL_APPROVED,
            reason=reason,
            note=CARRIED_NOTE,
            by=None,
        )
        return 1
    expires_at = _dt(status.get("expires_at"))
    emergency = status.get("emergency") is True and expires_at is not None
    by_id = status.get("by_id")
    by = (kept_users or {}).get(by_id) if isinstance(by_id, int) else None
    if by is not None and by.pk == user.pk:
        by = None  # never oneself
    LoginStatusEvent.objects.create(
        subject=user,
        kind=LoginEventKind.SUSPENDED,
        reason=reason,
        note=CARRIED_NOTE,
        emergency=emergency,
        expires_at=expires_at if emergency else None,
        by=by,
        suspender_unknown=by is None,
        # A file without the flag never switches a login on when lifted.
        switched_off=status.get("switched_off") is True,
    )
    return 1


def _cache_table() -> str:
    cache = settings.CACHES.get("default", {})
    if cache.get("BACKEND") != "django.core.cache.backends.db.DatabaseCache":
        return ""
    return cache["LOCATION"]


def _cache_rows() -> list:
    """The live entries of the database cache (lockouts and rate-limit
    counters, as stored: keys and pickled counts, no personal data)."""
    table = _cache_table()
    if not table:
        return []
    name = connection.ops.quote_name(table)
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT cache_key, value, expires FROM {name} WHERE expires > %s",  # noqa: S608  # nosec B608 - table name from settings
            [timezone.now()],
        )
        return [
            {"key": key, "value": value, "expires": _iso(expires)}
            for key, value, expires in cursor.fetchall()
        ]


def _restore_cache(rows: list) -> None:
    table = _cache_table()
    if not table or not rows:
        return
    name = connection.ops.quote_name(table)
    with connection.cursor() as cursor:
        for row in rows:
            cursor.execute(
                f"INSERT INTO {name} (cache_key, value, expires) VALUES (%s, %s, %s) "  # noqa: S608  # nosec B608
                "ON CONFLICT (cache_key) DO NOTHING",
                [row["key"], row["value"], _dt(row["expires"])],
            )


def dumps(data: dict) -> str:
    return json.dumps(data, sort_keys=True)
