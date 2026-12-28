"""Automated provider health tests (D107): synthetic checks, on a schedule,
of every outside service the portal is set up to use.

Each provider is checked only when it is configured. The checks reuse the
harmless tests behind Keys and connections (``core.credential_checks``: a
key or sign-in check, nothing sent, charged or read) on the values in use
now, plus a few of their own:

* outgoing mail: the SMTP2Go or Amazon SES API key, or the SMTP relay's sign-in; and,
  only when ``PROVIDER_CANARY_EMAIL`` is set on the server, one short email
  a day to that address (never to a person's address on file); with Amazon SES,
  the backup's SMTP2Go key too;
* delivery and bounce reports: the SMTP2Go or Amazon SES report pull's last success, and
  the bounce mailbox's IMAP sign-in;
* Stripe: the key (account and balance read) and the age of the last daily
  reconciliation; the portal is pull-only (D74), it has no webhook endpoint;
* the bank feed: every bank connection (D148), a Stripe financial account's
  key tried with GET requests only, a SimpleFIN login by its syncs, and each
  linked account's last sync and reconnect state;
* the file store: write, read back and delete a probe object under
  ``PROBE_PREFIX``;
* ClamAV: PING and a scan of a harmless probe that must come back clean;
* Gemini: the model lookup (no data), the busy fallback models too when the
  model in use is busy, as often and in the hours the board's Help assistant
  settings say (D-AI-CHECKS: every 15 minutes around the clock, every 2 minutes
  while it is down), skipped when a real AI request worked meanwhile (a real AI
  request that worked counts as the test, ``core.ai_usage.record``); USPS: the
  sign-in;
* the off-site backup bucket: a listing of one name (nothing written: the
  bucket is locked).

Results are kept in ``ProviderCheck`` (90 days), shown on System status with
their history, and fed to ``core.health`` as one check per provider, so a
change of state reaches the sysadmins through the existing alert email and
the incident timeline. A result holds a provider key, a short code and plain
words only: never a key, a token, an address, a host's reply or a person.
Every connection goes to a public HTTPS, mail or IMAP port (D101) or to the
portal's own ClamAV and file store.
"""

from __future__ import annotations

import datetime
import io
import logging
import time
import uuid
from dataclasses import dataclass

from django.conf import settings
from django.utils import timezone

from audit import actions as audit_actions
from core.site_name import short_name

logger = logging.getLogger(__name__)

audit_actions.register(
    audit_actions.ActionSpec(
        "system.provider_checks_requested",
        "Provider tests requested from System administration",
        frozenset({"queued"}),
    )
)

PROBE_PREFIX = "probe/"
KEEP_DAYS = 90
# A provider whose newest result is older than this reads "not checked".
STALE_HOURS = 3
STRIPE_SYNC_STALE_HOURS = 36
CANARY_EVERY_HOURS = 24
HISTORY_SHOWN = 24
HISTORY_SHOWN_PHONE = 12  # the older ones are hidden under 480px (site.css .hs-old)
HEALTH_PREFIX = "provider_"


@dataclass(frozen=True)
class Outcome:
    ok: bool
    code: str
    words: str


def ok(words: str) -> Outcome:
    return Outcome(True, "ok", words)


def bad(code: str, words: str) -> Outcome:
    return Outcome(False, code, words)


# --- Which providers are set up ---------------------------------------------------------


def _email_api_on() -> bool:
    """SMTP2Go or Amazon SES is the chosen email provider."""
    from comms import email_api

    return email_api.selected() is not None


def _smtp_on() -> bool:
    """Plain SMTP to a public relay. A relay named only in the server's .env
    by an internal name (Mailpit in development) is not tested: the tests
    connect to public hosts only (D93)."""
    from core.credential_checks import host_problem
    from core.email import smtp_options

    if _email_api_on():
        return False
    host = smtp_options()["host"] or ""
    return bool(host) and not host_problem(host)


def _bounce_on() -> bool:
    from comms import bounces

    return bounces.config().configured


def _stripe_on() -> bool:
    from payments import providers

    return providers.config().available


def _bank_feed_on() -> bool:
    """Any bank connection set up (D148), or an account fed by one."""
    from ledger.bankfeeds import feed
    from ledger.bankfeeds.services import connections, feature_on
    from ledger.models import BankProvider

    if not feature_on():
        return False
    if feed.configured():
        return True
    return connections().exclude(provider=BankProvider.FILE).exists()


def _usps_on() -> bool:
    from comms import usps_iv

    return usps_iv.config().configured


def _docupost_on() -> bool:
    from comms import docupost

    return docupost.config().configured


def _click2mail_on() -> bool:
    from comms import click2mail

    return click2mail.config().configured


def _postgrid_on() -> bool:
    from comms import postgrid

    return postgrid.config().configured


def _ai_on() -> bool:
    from core import ai

    return bool(ai.api_key())


def _clamav_on() -> bool:
    return settings.DOCUMENT_SCANNER == "clamd"


def _offsite_on() -> bool:
    from core import offsite

    return offsite.configured()


def _always() -> bool:
    return True


# --- The checks --------------------------------------------------------------------------


def _from_test(key: str) -> Outcome:
    """A Keys-and-connections test on the values in use now."""
    from core import credential_checks

    result = credential_checks.TESTERS[key]()
    return Outcome(result.ok, result.code, result.words)


def _mail() -> Outcome:
    from comms import email_api

    api = email_api.selected()
    key = api.PROVIDER if api is not None else "smtp"
    result = _from_test(key)
    if not result.ok:
        return result
    canary = _canary()
    if canary is None:
        return result
    return canary if not canary.ok else ok(f"{result.words} {canary.words}")


def _canary() -> Outcome | None:
    """One short email a day to the server's canary address, if set."""
    from django.core.mail import send_mail

    from comms import email_backup
    from core.models import Heartbeat

    address = (settings.PROVIDER_CANARY_EMAIL or "").strip()
    if not address:
        return None
    beat = Heartbeat.objects.filter(name="provider_canary").first()
    now = timezone.now()
    if beat and now - beat.at < datetime.timedelta(hours=CANARY_EVERY_HOURS):
        return ok("Canary email sent in the last day.")
    # The pre-launch hold would keep it back on purpose: that is no mail fault, and
    # nothing is sent to pile up among the held messages (D-CANARY-HOLD).
    from comms import mailhold

    if mailhold.active() and not mailhold.address_allowed(address):
        return ok("The canary email waits until mail to the community is opened.")
    try:
        with email_backup.chosen_only():
            sent = send_mail(
                f"[{short_name()}] Mail check",
                "This is the portal's daily mail check. It needs no answer.\n",
                None,
                [address],
                fail_silently=False,
            )
    except Exception as exc:  # the type only: never the message
        return bad("canary", f"The canary email could not be sent ({type(exc).__name__}).")
    if not sent:
        return bad("canary", "The canary email was not accepted for sending.")
    Heartbeat.objects.update_or_create(name="provider_canary", defaults={"at": now})
    return ok("Canary email sent.")


def _backup_on() -> bool:
    """Amazon SES sends and SMTP2Go is its backup (D-EMAIL-BACKUP)."""
    from comms import email_backup

    return email_backup.ready()


def _delivery_reports() -> Outcome:
    """SMTP2Go's or Amazon SES's delivery and bounce report pull (comms.delivery)."""
    from comms import delivery

    result = delivery.health()
    if result is None:
        return ok("Not used.")
    passed, detail = result
    return Outcome(passed, "ok" if passed else "pull", detail[:200])


def _stripe() -> Outcome:
    from payments.models import StripeReconciliation

    result = _from_test("stripe")
    if not result.ok:
        return result
    last = StripeReconciliation.objects.first()
    if last is None:
        return ok(f"{result.words} Not reconciled yet (pull-only: no webhook endpoint).")
    hours = int((timezone.now() - last.ran_at).total_seconds() // 3600)
    if hours > STRIPE_SYNC_STALE_HOURS:
        return bad(
            "sync_stale", f"The key works, but the daily Stripe check last ran {hours} h ago."
        )
    return ok(f"{result.words} Last daily check {hours} h ago.")


def bank_connection_outcome(conn) -> Outcome:
    """One bank connection (D148): a Stripe financial account's key is tried
    (GET requests only: the account and the financial accounts' balances);
    a SimpleFIN connection is judged by its syncs (the bridge allows only a
    few requests a day, kept for the sync). Then its accounts' sync state."""
    from core import credential_checks
    from ledger.bankfeeds import connections, feed
    from ledger.bankfeeds.models import FeedProvider

    words = ""
    if conn.provider == FeedProvider.STRIPE_FA and connections.configured(conn):
        result = credential_checks.run(conn.credential, {})
        if not result.ok:
            return bad("access", f"{conn.name}: {result.words[:150]}")
        words = "Key works. "
    passed, said = feed.connection_health(conn)
    if not passed:
        return bad("sync", f"{conn.name}: {said}")
    return ok(f"{conn.name}: {words}{said}")


def _bank_feed() -> Outcome:
    """Every bank connection (D148), each by ``bank_connection_outcome``;
    the first problem is the result, naming its connection."""
    from ledger.bankfeeds import connections
    from ledger.bankfeeds.services import connections as accounts

    connections.ensure_first_simplefin()
    conns = list(connections.live().order_by("id"))
    if not conns:
        linked = accounts().exclude(provider="file").count()
        return ok(f"{linked} account(s) linked; no bank connection set up.")
    results = [bank_connection_outcome(c) for c in conns]
    for r in results:
        if not r.ok:
            return r
    return ok(" ".join(r.words for r in results)[:240])


def _storage() -> Outcome:
    """Write, read back and delete a probe object under PROBE_PREFIX."""
    from django.core.files.base import ContentFile
    from django.core.files.storage import default_storage

    body = f"provider check {uuid.uuid4().hex}".encode()
    name = f"{PROBE_PREFIX}{uuid.uuid4().hex}.txt"
    step = "write"
    try:
        saved = default_storage.save(name, ContentFile(body))
        step = "read"
        with default_storage.open(saved, "rb") as handle:
            back = handle.read(len(body) + 1)
        if back != body:
            default_storage.delete(saved)
            return bad("read_back", "The probe file read back differently.")
        step = "delete"
        default_storage.delete(saved)
        if default_storage.exists(saved):
            return bad("delete", "The probe file was still there after it was deleted.")
    except Exception as exc:  # the store's code only
        response = getattr(exc, "response", None) or {}
        code = (response.get("Error") or {}).get("Code") or type(exc).__name__
        return bad(step, f"The probe file could not be handled at the {step} step ({code}).")
    return ok("Wrote, read back and deleted a probe file.")


def _clamav() -> Outcome:
    import socket

    from documents.models import ScanResult
    from documents.scanning import scan

    host, _, port = settings.DOCUMENT_CLAMD_ADDRESS.partition(":")
    try:
        with socket.create_connection((host, int(port or 3310)), timeout=10) as sock:
            sock.sendall(b"zPING\0")
            reply = sock.recv(64)
    except (OSError, ValueError):
        return bad("unreachable", "The malware scanner is not answering.")
    if not reply.rstrip(b"\0\n").endswith(b"PONG"):
        return bad("bad_reply", "The malware scanner gave no clear answer to PING.")
    outcome = scan(io.BytesIO(b"provider check: a harmless probe\n"))
    if outcome[0] != ScanResult.CLEAN:
        return bad("scan", "The scanner did not return a clean result for a harmless probe.")
    return ok("Answered PING and scanned a harmless probe as clean.")


def _offsite() -> Outcome:
    from core import offsite

    try:
        offsite.reachable()
    except offsite.OffsiteError as exc:
        return bad("bucket", f"The off-site backup bucket: {str(exc)[:120]}")
    return ok("Listed the off-site backup bucket (nothing written).")


# Gemini (owner 2026-12-17, its own task core.tasks.gemini_check). D-AI-CHECKS (owner
# 2026-12-18: "settings on the AI tool, so they can be tuned without a release"): the board's
# Help assistant settings say how often (ai.check_minutes, 15), when (ai.check_hours, around the
# clock) and, while it is down, how often until it answers (ai.recheck_minutes, 2). Skipped when
# a real AI request worked in the last ai.check_minutes. The task runs every minute and this says
# whether a check is due; each check reads the model's description only (nothing billed).
GEMINI_STALE_HOURS = 12  # covers a quiet night when the board checks by day only
# The task runs each minute on the minute: a check due a few seconds early still counts.
GEMINI_SLACK = datetime.timedelta(seconds=20)


def _gemini_down(newest, now) -> bool:
    """Whether the newest check failed, or a real AI call (every fallback model
    tried) failed after it, so checks come every ai.recheck_minutes."""
    from core import ai_usage
    from core.models import AIUsage

    if newest is not None and not newest.ok:
        return True
    calls = AIUsage.objects.filter(at__lte=now).exclude(
        ok=False, reason__in=ai_usage.CONTENT_FAILURES
    )
    if newest is not None:
        calls = calls.filter(at__gt=newest.at)
    last = calls.order_by("-at", "-id").first()
    return last is not None and not last.ok


def _gemini_due(newest, now) -> bool:
    from community import site_time
    from core import ai_usage
    from core.models import AIUsage

    start, end = ai_usage.check_hours()
    if not start <= now.astimezone(site_time.zone()).hour < end:
        return False
    # The test reads the model's description (no tokens, nothing billed), but
    # no request at all goes out once AI use is off or the month's allowance
    # is used up (Aikido 2026-12-17, PR 211).
    if not ai_usage.available(now):
        return False
    if _gemini_down(newest, now):
        gap = datetime.timedelta(minutes=ai_usage.recheck_minutes())
        return newest is None or now - newest.at >= gap - GEMINI_SLACK
    gap = datetime.timedelta(minutes=ai_usage.check_minutes())
    if newest is not None and now - newest.at < gap - GEMINI_SLACK:
        return False
    return not AIUsage.objects.filter(at__gte=now - gap, ok=True).exists()


def _gemini() -> Outcome:
    """The model in use answers, or, when it is busy (as a real request would
    find it), one of its fallback models does (core.ai.busy_fallbacks): Ask
    Acorn is hidden only when every one of them is down."""
    from core import ai

    model = ai.current_model()
    try:
        ai.ping(model)
    except ai.AIError as exc:
        if exc.status not in ai.RETRY_STATUSES:
            return bad("refused", str(exc))
        first = exc
    else:
        return ok("Gemini accepted the key; nothing was sent to it.")
    for fallback in ai.busy_fallbacks(model):
        try:
            ai.ping(fallback)
        except ai.AIError:
            continue
        return ok(f"{model} was busy; its fallback {fallback} answered, so Acorn stays available.")
    return bad("busy", str(first))


def ai_request_worked(now=None) -> None:
    """A real AI request worked: record it as Gemini's test when the newest
    result is older than ai.check_minutes, or failed (no extra request is made)."""
    from core.models import ProviderCheck

    now = now or timezone.now()
    from core import ai_usage

    newest = ProviderCheck.objects.filter(provider="gemini").order_by("-at", "-id").first()
    gap = datetime.timedelta(minutes=ai_usage.check_minutes())
    if newest is not None and newest.ok and now - newest.at < gap - GEMINI_SLACK:
        return
    ProviderCheck.objects.create(
        provider="gemini",
        ok=True,
        code="in_use",
        words="A real AI request worked, so no separate test was needed.",
        duration_ms=0,
        at=now,
    )


WEATHER_EVERY = datetime.timedelta(hours=6)
WEATHER_STALE_HOURS = 12


def _weather_on() -> bool:
    from core import weather

    return weather.configured() and weather.location() is not None


def _weather_due(newest, now) -> bool:
    """Every six hours (the free plan counts reads by the month), and hourly while the
    newest test failed."""
    if newest is None or not newest.ok:
        return True
    return now - newest.at >= WEATHER_EVERY - datetime.timedelta(minutes=5)


def _weather() -> Outcome:
    """The key still works and the month's reads are not used up (catch-up #333): the
    rain watch and the weather card only go quiet by themselves. A reading kept from the
    last half hour counts, so this seldom costs a read."""
    from core import weather

    try:
        found = weather.reading()
    except weather.WeatherError as exc:
        return bad("refused", str(exc))
    if found is None:
        return bad("not_read", "The weather could not be read: check the key and the location.")
    return ok("Pirate Weather answers with this key.")


@dataclass(frozen=True)
class Provider:
    key: str
    label: str
    configured: object
    run: object
    # Whether its scheduled task tests it now: (newest result, now) -> bool;
    # None: every hour. "Test providers now" tests every configured provider.
    due: object = None
    # Tested by its own task, not the hourly run (Gemini: its own settings, D-AI-CHECKS).
    own_task: bool = False
    # A result older than this shows as "not tested for N h".
    stale_hours: int = STALE_HOURS


PROVIDERS = [
    Provider("mail", "Outgoing mail", lambda: _email_api_on() or _smtp_on(), _mail),
    # A backup nobody tests is found broken on the day it is needed.
    Provider("mail_backup", "Backup email (SMTP2Go)", _backup_on, lambda: _from_test("smtp2go")),
    Provider("delivery", "Delivery reports", _email_api_on, _delivery_reports),
    Provider("bounce", "Bounce mailbox", _bounce_on, lambda: _from_test("bounce")),
    Provider("stripe", "Stripe", _stripe_on, _stripe),
    Provider("bank_feed", "Bank feed", _bank_feed_on, _bank_feed),
    Provider("storage", "File store", _always, _storage),
    Provider("clamav", "Malware scanner", _clamav_on, _clamav),
    # Owner 2026-12-17, D-AI-CHECKS 2026-12-18: its own task, as often and in the hours the
    # board's Help assistant settings say, skipped when a real AI request just worked.
    Provider(
        "gemini",
        "Gemini",
        _ai_on,
        _gemini,
        due=lambda newest, now: _gemini_due(newest, now),
        stale_hours=GEMINI_STALE_HOURS,
        own_task=True,
    ),
    Provider("usps", "USPS", _usps_on, lambda: _from_test("usps")),
    Provider("postgrid", "Print and mail (PostGrid)", _postgrid_on, lambda: _from_test("postgrid")),
    Provider("docupost", "Print and mail (DocuPost)", _docupost_on, lambda: _from_test("docupost")),
    Provider(
        "click2mail",
        "Print and mail (Click2Mail)",
        _click2mail_on,
        lambda: _from_test("click2mail"),
    ),
    Provider("offsite", "Off-site backup bucket", _offsite_on, _offsite),
    Provider(
        "weather",
        "Weather (Pirate Weather)",
        _weather_on,
        _weather,
        due=lambda newest, now: _weather_due(newest, now),
        stale_hours=WEATHER_STALE_HOURS,
    ),
]
BY_KEY = {p.key: p for p in PROVIDERS}


def _configured(provider: Provider) -> bool:
    try:
        return bool(provider.configured())
    except Exception as exc:  # a broken lookup counts as not set up
        logger.warning("provider_checks.config_error", extra={"exc_type": type(exc).__name__})
        return False


def _due(provider: Provider, newest, now) -> bool:
    return True if provider.due is None else bool(provider.due(newest, now))


def run_all(*, now=None, force: bool = False, only: str = "") -> list:
    """Check every configured provider that is due (all of them with
    ``force``: "Test providers now") and store the results. ``only``: that
    provider (its own task); otherwise providers with their own task are
    left to it unless forced."""
    from core.models import ProviderCheck

    rows = []
    newest = latest()
    when = now or timezone.now()
    for provider in PROVIDERS:
        if not _configured(provider):
            continue
        if only and provider.key != only:
            continue
        if not force and not only and provider.own_task:
            continue
        if not force and not _due(provider, newest.get(provider.key), when):
            continue
        started = time.monotonic()
        try:
            outcome = provider.run()
        except Exception as exc:  # a broken check is itself a failure
            logger.warning("provider_checks.error", extra={"exc_type": type(exc).__name__})
            outcome = bad("error", f"The check could not run ({type(exc).__name__}).")
        rows.append(
            ProviderCheck.objects.create(
                provider=provider.key,
                ok=outcome.ok,
                code=str(outcome.code)[:40],
                words=" ".join(str(outcome.words).split())[:200],
                duration_ms=int((time.monotonic() - started) * 1000),
                at=now or timezone.now(),
            )
        )
    return rows


def purge(*, now=None) -> int:
    from core.models import ProviderCheck

    cutoff = (now or timezone.now()) - datetime.timedelta(days=KEEP_DAYS)
    removed, _ = ProviderCheck.objects.filter(at__lt=cutoff).delete()
    return removed


def latest() -> dict:
    """provider key -> its newest result."""
    from core.models import ProviderCheck

    out = {}
    for row in ProviderCheck.objects.order_by("provider", "-at", "-id").distinct("provider"):
        out[row.provider] = row
    return out


def overview(*, now=None) -> list[dict]:
    """For System status: each configured provider, its newest result and the
    last few results (oldest first) for the history strip."""
    from core.models import ProviderCheck

    now = now or timezone.now()
    newest = latest()
    out = []
    for provider in PROVIDERS:
        row = newest.get(provider.key)
        if row is None and not _configured(provider):
            continue
        history = list(
            ProviderCheck.objects.filter(provider=provider.key).order_by("-at", "-id")[
                :HISTORY_SHOWN
            ]
        )[::-1]
        out.append(
            {
                "key": provider.key,
                "label": provider.label,
                "row": row,
                "stale": row is None
                or now - row.at > datetime.timedelta(hours=provider.stale_hours),
                "configured": _configured(provider),
                "history": history,
                "summary": history_summary(history),
            }
        )
    return out


def history_summary(history: list) -> dict:
    """The compact history strip's words (owner request 2026-11-30): the
    screen-reader label, the short text beside the marks and which marks
    phones hide (all but the newest ``HISTORY_SHOWN_PHONE``; ``history`` is
    oldest first)."""
    total = len(history)
    failed = [h for h in history if not h.ok]
    passed = total - len(failed)
    label = f"Last {total} test{'s' if total != 1 else ''}: {passed} passed"
    if failed:
        label += f", {len(failed)} failed"
    if not failed:
        text = f"All {total} passed" if total > 1 else "Passed"
    else:
        last = timezone.localtime(failed[-1].at)
        text = f"{len(failed)} of the last {total} failed — last failure {last:%b} {last.day}"
    return {
        "label": label,
        "text": text,
        "hide_before": max(0, total - HISTORY_SHOWN_PHONE),
    }


def health_results(*, now=None) -> list:
    """One ``core.health.Result`` per configured provider (D107), from the
    newest stored result, so a change of state is emailed and goes on the
    incident timeline like any other check."""
    from core.health import Result

    now = now or timezone.now()
    newest = latest()
    out = []
    for provider in PROVIDERS:
        if not _configured(provider):
            continue
        row = newest.get(provider.key)
        key, label = HEALTH_PREFIX + provider.key, f"{provider.label} (provider test)"
        if row is None:
            every = "every hour" if provider.due is None else "on its own schedule"
            out.append(Result(key, label, True, f"Not tested yet ({every})"))
        elif now - row.at > datetime.timedelta(hours=provider.stale_hours):
            hours = int((now - row.at).total_seconds() // 3600)
            out.append(
                Result(key, label, False, f"Not tested for {hours} h: is the worker running?")
            )
        else:
            out.append(Result(key, label, row.ok, row.words))
    return out


def history(provider: str | None = None, *, page: int = 1, per_page: int = 50):
    from core.models import ProviderCheck

    rows = ProviderCheck.objects.order_by("-at", "-id")
    if provider in BY_KEY:
        rows = rows.filter(provider=provider)
    start = (max(1, page) - 1) * per_page
    chunk = list(rows[start : start + per_page + 1])
    return chunk[:per_page], len(chunk) > per_page


REQUEST_COOLDOWN_MINUTES = 5


def request_run(*, actor, request=None) -> bool:
    """ "Test providers now" on System status (sysadmins): queue the hourly
    task at once, at most once every few minutes per portal. Audited.
    Returns whether a run was queued."""
    from audit.models import AuditEvent
    from audit.services import record_event
    from core import policy

    policy.require(actor, "system.run_task")
    since = timezone.now() - datetime.timedelta(minutes=REQUEST_COOLDOWN_MINUTES)
    recent = AuditEvent.objects.filter(
        action="system.provider_checks_requested", occurred_at__gte=since
    ).exists()
    queued = False
    if not recent:
        from procrastinate.exceptions import AlreadyEnqueued

        from core.tasks import provider_checks

        try:
            provider_checks.defer(timestamp=int(time.time()), force=True)
            queued = True
        except AlreadyEnqueued:
            queued = False
    record_event(
        "system.provider_checks_requested",
        actor=actor,
        request=request,
        metadata={"queued": queued},
    )
    return queued
