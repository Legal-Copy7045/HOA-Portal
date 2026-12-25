"""The quarterly disaster recovery test (decision D137).

Once a quarter (the first Sunday of January, April, July and October, from
05:00 community time, after the nightly backup and the update window) the
worker asks the server agent for a ``dr_test`` server task; a sysadmin can
also start one on demand from Server tasks, with a fresh second factor. The
agent (``infra/poc/dr-test.sh``) refuses while a backup, a restore or
another test runs, or when the disk has too little room, then fetches the
newest off-site backup with the bucket's **read-only** key, checks its keyed
checksum, restores it into a throwaway database and file area on this
server (its own compose project, never the live one), and runs
``manage.py dr_verify`` inside that copy:

* migrations apply (and none is left),
* the row count of each key table lies within what the backup's manifest
  recorded just before and just after the dump (``manifest_counts``),
* a sample of stored files matches the SHA-256 the database holds,
* every append-only table still has its triggers and the runtime role still
  lacks UPDATE, DELETE and TRUNCATE on it.

It times the restore against the 2-hour target and tears the copy down
whatever happens. The result is an append-only ``DrTest`` row, recorded
through ``manage.py record_dr_test``, shown on Server tasks (next to the
restore drill) and on System status; the sysadmins and the board are told,
a failure at once and marked urgent (never held for a weekly digest).

Logs, the record and the audit carry operations words, counts and table
names only: never a name, an address, a key or a path.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import logging
import random
import re

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from core.models import DrTest, HostTask
from core.site_name import short_name

logger = logging.getLogger(__name__)

Kind = HostTask.Kind
RULE = "monitoring.quarterly_dr_test"
TARGET_SECONDS = 2 * 60 * 60
QUARTER_MONTHS = (1, 4, 7, 10)
START_HOUR = 5  # community time: after the 02:30 backup and the 04:00 update window
LAST_HOUR = 21  # no new scheduled start after 21:59
RETRY_HOURS = 20  # after a scheduled attempt, wait this long before another
STALE_DAYS = 100  # a quarter and a little: System status warns after this
SAMPLE_FILES = 20
SCHEDULE_WORDS = (
    "Once a quarter: the first Sunday of January, April, July and October, from 5:00 a.m. "
    "community time"
)
MANIFEST_FORMAT = "hoa-backup-manifest-v1"
CONFIRM_WORD = "TEST"

# The checks a test reports, in order, with the words people see.
CHECKS = {
    "preflight": "Nothing else running, read-only key saved",
    "disk_space": "Free disk space",
    "download": "Newest off-site backup fetched with the read-only key",
    "signature": "Keyed checksum and manifest",
    "database": "Database restored into a throwaway copy",
    "migrations": "Migrations apply",
    "files": "Files restored and a sample hash-checked",
    "row_counts": "Row counts match the backup's manifest",
    "append_only": "Append-only protections in place",
    "restore_time": "Restore within the 2-hour target",
    "teardown": "Throwaway copy removed",
}
_STAMP = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{4}Z$")
_EMAIL = re.compile(r"[^\s@]+@[^\s@]+")
_TOKEN = re.compile(r"[A-Za-z0-9_+/=-]{32,}")
_PATHISH = re.compile(r"(/[\w.-]+){2,}")


def clean_words(text, limit: int = 300) -> str:
    """Printable words only: no address, token or path survives."""
    from core.host_tasks import clean

    text = clean(str(text or ""), limit * 2).replace("\n", " ")
    text = _EMAIL.sub("[address]", text)
    text = _TOKEN.sub("[hidden]", text)
    text = _PATHISH.sub("[path]", text)
    return text[:limit]


# --- The schedule --------------------------------------------------------------------


def enabled() -> bool:
    from community.rules import rule

    return rule(RULE) is not False


def _first_sunday(year: int, month: int) -> datetime.date:
    day = datetime.date(year, month, 1)
    return day + datetime.timedelta(days=(6 - day.weekday()) % 7)


def _slot(year: int, month: int) -> datetime.datetime:
    tz = timezone.get_default_timezone()
    return datetime.datetime.combine(
        _first_sunday(year, month), datetime.time(START_HOUR), tzinfo=tz
    )


def quarter_slot(now=None) -> datetime.datetime:
    """This quarter's scheduled start (community time)."""
    local = timezone.localtime(now or timezone.now())
    month = max(m for m in QUARTER_MONTHS if m <= local.month)
    return _slot(local.year, month)


def next_slot(now=None) -> datetime.datetime:
    """The next scheduled start after ``now`` (for the pages)."""
    now = now or timezone.now()
    slot = quarter_slot(now)
    if slot > now:
        return slot
    local = timezone.localtime(now)
    later = [m for m in QUARTER_MONTHS if m > local.month]
    return _slot(local.year, later[0]) if later else _slot(local.year + 1, 1)


def done_this_quarter(now=None) -> bool:
    """A scheduled test passed or failed since this quarter's slot."""
    return DrTest.objects.filter(
        trigger=DrTest.Trigger.SCHEDULED,
        outcome__in=[DrTest.Outcome.PASSED, DrTest.Outcome.FAILED],
        recorded_at__gte=quarter_slot(now),
    ).exists()


def _tried_recently(now) -> bool:
    since = now - datetime.timedelta(hours=RETRY_HOURS)
    return (
        HostTask.objects.filter(
            kind=Kind.DR_TEST, requested_by__isnull=True, requested_at__gte=since
        ).exists()
        or DrTest.objects.filter(trigger=DrTest.Trigger.SCHEDULED, recorded_at__gte=since).exists()
    )


def preflight_problem() -> str:
    """Why a test cannot be asked for now ("" when it can), in plain words."""
    from core import host_tasks, offsite

    if not offsite.configured():
        return (
            "Off-site backups are not set up, so there is nothing to test yet "
            "(Keys and connections, Off-site backups)."
        )
    if not offsite.read_only_configured():
        return (
            "The off-site bucket's read-only key is not saved: the test restores with it "
            "(Keys and connections, Off-site backups: read-only key)."
        )
    busy = host_tasks.current()
    if busy is not None:
        return (
            f"“{busy.get_kind_display()}” is waiting or running: a disaster recovery test "
            "never runs alongside a backup or a restore. Try again once it has finished."
        )
    return ""


def schedule_due(now=None) -> HostTask | DrTest | None:
    """The worker's hourly look (``core.tasks.dr_test_schedule``): ask the
    agent for this quarter's test once it is due. A test that could not
    start (busy, nothing set up) is tried again after RETRY_HOURS."""
    from audit.models import Channel
    from audit.services import record_event
    from core import host_tasks

    now = now or timezone.now()
    if not enabled():
        return None
    local = timezone.localtime(now)
    if now < quarter_slot(now) or not (START_HOUR <= local.hour <= LAST_HOUR):
        return None
    if done_this_quarter(now) or _tried_recently(now):
        return None
    if host_tasks.current() is not None:
        return None  # a backup or another task: the next hour
    problem = preflight_problem()
    if problem:
        # Recorded and told, so a missing key never passes unnoticed.
        dr = DrTest.objects.create(
            trigger=DrTest.Trigger.SCHEDULED,
            recorded_at=now,
            outcome=DrTest.Outcome.REFUSED,
            failed_step="preflight",
            reason=clean_words(problem),
            checks={"preflight": {"ok": False, "detail": clean_words(problem, 160)}},
        )
        _audit_recorded(dr)
        transaction.on_commit(lambda: notify(dr))
        return dr
    try:
        with transaction.atomic():
            task = HostTask.objects.create(kind=Kind.DR_TEST, requested_by=None, requested_at=now)
    except IntegrityError:
        return None  # another task got in first: the next hour
    record_event(
        "system.task_requested",
        actor=None,
        channel=Channel.CLI,
        metadata={"kind": Kind.DR_TEST, "waits_for_board": False},
    )
    return task


def request_now(actor, *, request=None, confirmation: str = "") -> HostTask:
    """A sysadmin starts a test from Server tasks: a fresh passkey or
    authenticator check and TEST typed (``browser_ops.request`` checks both,
    and the preflight through ``offered_problem``)."""
    from core import browser_ops

    return browser_ops.request(actor, Kind.DR_TEST, request=request, confirmation=confirmation)


# --- What the agent reports ------------------------------------------------------------


def _checks(raw) -> dict:
    out = {}
    if not isinstance(raw, dict):
        return out
    for name in CHECKS:
        item = raw.get(name)
        if isinstance(item, dict) and isinstance(item.get("ok"), bool):
            out[name] = {"ok": item["ok"], "detail": clean_words(item.get("detail"), 160)}
    return out


def _seconds(value) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < 10**7:
        return None
    return value


def record(task: HostTask | None, data: dict) -> DrTest:
    """The agent's result for ``task`` as a DrTest row (once per task).
    Every value is checked: fixed check names, an outcome from the list,
    numbers, a stamp, words cleaned of anything personal or secret."""
    if task is not None and task.kind != Kind.DR_TEST:
        raise ValueError("Not a disaster recovery test.")
    existing = DrTest.objects.filter(task=task).first() if task is not None else None
    if existing is not None:
        return existing
    data = data if isinstance(data, dict) else {}
    checks = _checks(data.get("checks"))
    outcome = data.get("outcome")
    if outcome not in DrTest.Outcome.values:
        outcome = DrTest.Outcome.FAILED
    if outcome == DrTest.Outcome.PASSED and not (
        set(checks) == set(CHECKS) and all(c["ok"] for c in checks.values())
    ):
        # A pass needs every check reported and passed: all of CHECKS, not
        # just the ones a report happens to name (CodeRabbit sweep).
        outcome = DrTest.Outcome.FAILED
    failed_step = str(data.get("failed_step") or "")
    if failed_step not in CHECKS:
        failed_step = next((n for n, c in checks.items() if not c["ok"]), "")
    stamp = str(data.get("stamp") or "")
    torn = data.get("torn_down")
    dr = DrTest.objects.create(
        task=task,
        trigger=DrTest.Trigger.SCHEDULED
        if task is None or task.requested_by_user_id is None
        else DrTest.Trigger.ON_DEMAND,
        requested_by_user_id=task.requested_by_user_id if task is not None else None,
        started_at=task.started_at if task is not None else None,
        finished_at=timezone.now(),
        outcome=outcome,
        backup_stamp=stamp if _STAMP.match(stamp) else "",
        restore_seconds=_seconds(data.get("restore_seconds")),
        target_seconds=TARGET_SECONDS,
        checks=checks,
        failed_step=failed_step if outcome != DrTest.Outcome.PASSED else "",
        reason=clean_words(data.get("reason")) if outcome != DrTest.Outcome.PASSED else "",
        torn_down=torn if isinstance(torn, bool) else None,
    )
    _audit_recorded(dr)
    return dr


def record_missing(task: HostTask) -> DrTest | None:
    """A finished test task with no result (the agent was stopped or the
    test was cut off): recorded as failed, teardown unknown."""
    if task.kind != Kind.DR_TEST or DrTest.objects.filter(task=task).exists():
        return None
    words = clean_words(task.summary) or "The server stopped before the test reported its result."
    outcome = DrTest.Outcome.REFUSED if task.state == HostTask.State.REFUSED else "failed"
    return record(task, {"outcome": outcome, "reason": words, "failed_step": "preflight"})


def _audit_recorded(dr: DrTest) -> None:
    from audit.models import Channel
    from audit.services import record_event

    record_event(
        "system.dr_test_recorded",
        actor=None,
        channel=Channel.CLI,
        target=dr,
        metadata={
            "outcome": dr.outcome,
            "trigger": dr.trigger,
            "restore_seconds": dr.restore_seconds,
            "within_target": dr.within_target,
            "failed_step": dr.failed_step,
            "torn_down": dr.torn_down,
        },
    )


# --- Telling people ------------------------------------------------------------------


def minutes_text(seconds: int | None) -> str:
    if seconds is None:
        return "not measured"
    minutes, secs = divmod(int(seconds), 60)
    return f"{minutes} min {secs:02d} s"


def result_lines(dr: DrTest) -> list[str]:
    lines = [
        f"Disaster recovery test: {dr.get_outcome_display().lower()}"
        f" ({dr.get_trigger_display().lower()}).",
        "",
    ]
    if dr.backup_stamp:
        lines.append(f"Backup restored: {dr.backup_stamp}")
    lines.append(
        f"Restore time: {minutes_text(dr.restore_seconds)} (target {TARGET_SECONDS // 3600} hours"
        + (
            ", within it)"
            if dr.within_target
            else ", OVER it)"
            if dr.within_target is False
            else ")"
        )
    )
    for name, label in CHECKS.items():
        item = dr.checks.get(name)
        if item:
            lines.append(f"  {'OK  ' if item['ok'] else 'FAIL'} {label}: {item['detail']}")
    if dr.reason:
        lines += ["", f"What went wrong: {dr.reason}"]
    if dr.torn_down is False:
        lines += ["", "The throwaway copy could not be removed: run the test again or Repair."]
    return lines


def notify(dr: DrTest, *, retry: bool = False) -> int:
    """The sysadmins and the board. A pass is a routine update (honours the
    weekly digest); a failure or a test that did not start is urgent and
    sent at once to everyone, and with ``retry`` again when no message went."""
    from django.urls import reverse

    from comms.notify import send_update
    from core import task_mail

    link = settings.PORTAL_BASE_URL + reverse("dr_test")
    body = "\n".join([*result_lines(dr), "", f"Details: {link}", "", "-- ", settings.SITE_NAME])
    recipients = {*task_mail._sysadmins(), *task_mail._board()}
    if dr.outcome == DrTest.Outcome.PASSED:
        subject = f"[{short_name()}] Disaster recovery test passed"
        try:
            send_update(recipients, subject=subject, body=body, link=link, board=True)
        except Exception as exc:  # the record stands; only the notice failed
            logger.warning("dr_test.notify_failed", extra={"error": type(exc).__name__})
            return 0
        return len(recipients)
    subject = f"[{short_name()}] URGENT: disaster recovery test " + (
        "failed" if dr.outcome == DrTest.Outcome.FAILED else "could not start"
    )
    return task_mail._send(recipients, subject, body, retry=retry)


# --- What the pages show ----------------------------------------------------------------


def last() -> DrTest | None:
    return DrTest.objects.first()


def last_passed() -> DrTest | None:
    return DrTest.objects.filter(outcome=DrTest.Outcome.PASSED).first()


def not_a_drill_yet() -> str:
    """Why the quarterly test can't stand in for the restore drill yet, or ""
    (the automation "restore_test", D-TEST-IS-DRILL)."""
    from core import offsite

    if not offsite.configured():
        return "Off-site backups are not set up."
    if not offsite.read_only_configured():
        return "The off-site backups' read-only key is not saved."
    if not enabled():
        return "The quarterly recovery test is switched off."
    if last_passed() is None:
        return "No recovery test has passed yet."
    return ""


def as_drill() -> DrTest | None:
    """The last recovery test that passed, once the board lets it count as the
    restore drill."""
    from operations import standing
    from operations.standing_specs import RESTORE_TEST

    return last_passed() if standing.in_force(RESTORE_TEST) is not None else None


def recent() -> list[tuple]:
    """For the page of automations; only a sysadmin opens the test's own page."""
    return [
        (dr.recorded_at, f"Recovery test: {dr.get_outcome_display().lower()}", "")
        for dr in DrTest.objects.all()[:6]
    ]


def overview(now=None) -> dict:
    now = now or timezone.now()
    return {
        "enabled": enabled(),
        "schedule": SCHEDULE_WORDS,
        "next": next_slot(now) if enabled() else None,
        "last": last(),
        "last_passed": last_passed(),
        "target_hours": TARGET_SECONDS // 3600,
        "problem": preflight_problem(),
        "problem_link": _problem_link(),
    }


def _problem_link() -> dict | None:
    """Where the preflight problem is fixed (WP-BOARD-010): the off-site
    backup keys on Keys and connections, or nothing (a task is busy)."""
    from django.urls import reverse

    from core import offsite

    if not offsite.configured():
        return {
            "label": "Set up off-site backups",
            "url": reverse("keys_service", args=["offsite_backup"]),
        }
    if not offsite.read_only_configured():
        return {
            "label": "Save the read-only key",
            "url": reverse("keys_service", args=["offsite_readonly"]),
        }
    return None


def health():
    """System status's "Disaster recovery test" check: not applicable until
    off-site backups exist; fails when the last test failed, and in
    production when none passed within STALE_DAYS."""
    from core import offsite

    if not offsite.configured():
        return None
    latest = last()
    passed = last_passed()
    now = timezone.now()
    if latest is not None and latest.outcome != DrTest.Outcome.PASSED:
        when = timezone.localtime(latest.recorded_at)
        return False, (
            f"The last disaster recovery test {latest.get_outcome_display().lower()} on "
            f"{when:%b %-d}: {latest.reason or 'see System administration'}"
        )
    if passed is None or now - passed.recorded_at > datetime.timedelta(days=STALE_DAYS):
        detail = (
            "No disaster recovery test has passed yet"
            if passed is None
            else "The last disaster recovery test passed "
            f"{(now - passed.recorded_at).days} days ago"
        )
        if settings.DEPLOYMENT_STAGE == "production" and passed is not None:
            return False, f"{detail}: one is due every quarter (System administration)."
        return True, f"{detail}. Not production-ready until one passes (System administration)."
    over = "" if passed.within_target else ", OVER the 2-hour target"
    return True, (
        f"Passed {timezone.localtime(passed.recorded_at):%b %-d}: restored in "
        f"{minutes_text(passed.restore_seconds)}{over}"
    )


# --- The backup's manifest and the checks inside the throwaway copy -------------------


KEY_MODELS = (
    "accounts.User",
    "community.Lot",
    "community.Person",
    "community.Ownership",
    "documents.Document",
)


def key_tables() -> list[str]:
    """Every append-only table (financial, legal, decision, vote and audit
    records) and a few the portal cannot work without, sorted."""
    from django.apps import apps

    from core.append_only import AppendOnlyModel

    tables = {
        m._meta.db_table
        for m in apps.get_models()
        if issubclass(m, AppendOnlyModel) and not m._meta.proxy and m._meta.managed
    }
    for label in KEY_MODELS:
        try:
            tables.add(apps.get_model(label)._meta.db_table)
        except LookupError:
            continue
    return sorted(tables)


def manifest_counts() -> dict[str, int]:
    """Row counts of the key tables (counts only, no rows read)."""
    from django.db import connection

    out = {}
    with connection.cursor() as cursor:
        for table in key_tables():
            sql = f"SELECT count(*) FROM {connection.ops.quote_name(table)}"  # noqa: S608  # nosec B608 - model tables
            cursor.execute(sql)
            out[table] = int(cursor.fetchone()[0])
    return out


def merge_manifest(before: dict, after: dict) -> dict:
    """Counts just before and just after the dump: the dump's own count of
    each table lies between them."""
    tables = {}
    for table in sorted(set(before) | set(after)):
        values = [v for v in (before.get(table), after.get(table)) if isinstance(v, int)]
        if values:
            tables[table] = [min(values), max(values)]
    return {"format": MANIFEST_FORMAT, "tables": tables}


def _check(ok: bool, detail: str) -> dict:
    return {"ok": bool(ok), "detail": clean_words(detail, 160)}


def check_migrations() -> dict:
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor

    executor = MigrationExecutor(connection)
    plan = executor.migration_plan(executor.loader.graph.leaf_nodes())
    if plan:
        return _check(False, f"{len(plan)} migration(s) not applied")
    return _check(True, "all applied, none left")


def check_row_counts(manifest: dict) -> dict:
    if not isinstance(manifest, dict) or manifest.get("format") != MANIFEST_FORMAT:
        return _check(False, "the backup has no manifest in the expected format")
    tables = manifest.get("tables") or {}
    if not isinstance(tables, dict) or not tables:
        return _check(False, "the manifest lists no tables")
    from django.db import connection

    existing = set(connection.introspection.table_names())
    differ = []
    numbers: list[str] = []
    for table, bounds in sorted(tables.items()):
        if (
            not isinstance(bounds, list)
            or len(bounds) != 2
            or not all(isinstance(b, int) for b in bounds)
            or not re.fullmatch(r"[a-z0-9_]{1,63}", str(table))
        ):
            differ.append(str(table)[:40])
            continue
        if table not in existing:
            differ.append(table)
            continue
        with connection.cursor() as cursor:
            sql = f"SELECT count(*) FROM {connection.ops.quote_name(table)}"  # noqa: S608  # nosec B608 - checked name
            cursor.execute(sql)
            count = int(cursor.fetchone()[0])
        if not bounds[0] <= count <= bounds[1]:
            differ.append(table)
            if len(numbers) < 3:
                span = str(bounds[0]) if bounds[0] == bounds[1] else f"{bounds[0]}-{bounds[1]}"
                numbers.append(f"{table} {count} in the copy, {span} in the backup")
    if differ:
        shown = ", ".join(differ[:5]) + ("..." if len(differ) > 5 else "")
        if numbers:
            # Counts only, never a row: enough to tell a test artefact from a lost row.
            shown += " (" + "; ".join(numbers) + ")"
        return _check(False, f"{len(differ)} of {len(tables)} tables differ: {shown}")
    return _check(True, f"{len(tables)} tables match")


def _file_models():
    from django.apps import apps
    from django.db import models

    out = []
    for m in apps.get_models():
        names = {f.name: f for f in m._meta.get_fields() if getattr(f, "concrete", False)}
        if isinstance(names.get("file"), models.FileField) and "sha256" in names:
            out.append(m)
    return out


def check_files(sample: int = SAMPLE_FILES, rng: random.Random | None = None) -> dict:
    """A random sample of stored files read from the copy's file store and
    hashed against the SHA-256 the restored database holds."""
    rng = rng or random.SystemRandom()
    rows = []
    for model in _file_models():
        manager = model._base_manager
        for pk, name, digest in manager.exclude(file="").values_list("pk", "file", "sha256"):
            rows.append((model, pk, name, digest))
    if not rows:
        return _check(True, "no stored files to check")
    picked = rng.sample(rows, min(sample, len(rows)))
    bad = 0
    from django.core.files.storage import default_storage

    for _model, _pk, name, digest in picked:
        h = hashlib.sha256()
        try:
            with default_storage.open(name, "rb") as fh:
                for chunk in iter(lambda fh=fh: fh.read(1024 * 1024), b""):
                    h.update(chunk)
        except Exception:
            bad += 1
            continue
        if h.hexdigest() != digest:
            bad += 1
    if bad:
        return _check(False, f"{bad} of {len(picked)} sampled files missing or changed")
    return _check(True, f"{len(picked)} of {len(rows)} files sampled, all match")


def check_append_only() -> dict:
    from django.apps import apps
    from django.db import connection

    from core.append_only import AppendOnlyModel
    from core.db_roles import append_only_tables

    # Triggers on every append-only model's table; grants withheld on every
    # table core.db_roles protects (which includes the history tables).
    with_triggers = {
        m._meta.db_table
        for m in apps.get_models()
        if issubclass(m, AppendOnlyModel) and not m._meta.proxy
    }
    tables = sorted(set(append_only_tables()) | with_triggers)
    role = getattr(settings, "DB_APP_ROLE", "")
    bad = []
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [role])
        has_role = bool(role) and cursor.fetchone() is not None
        for table in tables:
            cursor.execute(
                "SELECT tgname FROM pg_trigger WHERE tgrelid = %s::regclass AND NOT tgisinternal",
                [table],
            )
            names = {r[0] for r in cursor.fetchall()}
            ok = (
                table not in with_triggers
                or {
                    f"{table}_append_only_row",
                    f"{table}_append_only_truncate",
                }
                <= names
            )
            if ok and has_role:
                for privilege in ("UPDATE", "DELETE", "TRUNCATE"):
                    cursor.execute(
                        "SELECT has_table_privilege(%s, %s, %s)", [role, table, privilege]
                    )
                    if cursor.fetchone()[0]:
                        ok = False
            if not ok:
                bad.append(table)
    if bad:
        return _check(
            False, f"{len(bad)} of {len(tables)} tables unprotected: {', '.join(bad[:5])}"
        )
    return _check(True, f"{len(tables)} tables protected" + ("" if has_role else " (triggers)"))


CHECK_NAMES = ("migrations", "row_counts", "files", "append_only")


def verify(manifest: dict, *, sample: int = SAMPLE_FILES, names=None) -> dict:
    """Run inside the throwaway copy: every check (or only ``names``), by name.
    Never raises. dr-test.sh runs row_counts on its own straight after the
    migrations, before the file import, because the import records its own
    audit event in the copy and would otherwise push the audit table one row
    past the backup's count (owner's DR test, 2026-12-03)."""
    wanted = set(CHECK_NAMES if names is None else names)
    out = {}
    for name, fn in (
        ("migrations", check_migrations),
        ("row_counts", lambda: check_row_counts(manifest)),
        ("files", lambda: check_files(sample)),
        ("append_only", check_append_only),
    ):
        if name not in wanted:
            continue
        try:
            out[name] = fn()
        except Exception as exc:  # a broken check is a failed check
            out[name] = _check(False, f"the check could not run ({type(exc).__name__})")
    return out


def dumps(data) -> str:
    return json.dumps(data, sort_keys=True)
