"""Whether email reached people: the outgoing record and the API provider's
delivery reports (SMTP2Go 0.43.0, Amazon SES 0.87.0). Pull only, like every
integration (D24, D74): the worker asks the provider's API every five
minutes; the provider never calls the portal. After a switch of provider the
previous one's reports are still read for a week (``providers_to_read``).

* ``record_sent`` (called by core.email after the relay accepted a message)
  writes an append-only ``OutgoingEmail``: the bounce token, the relay and
  its message id, the kind, what it was about and the recipient's keyed
  hash. No address, subject or text.
* ``pull`` reads delivered, bounced (hard/soft), spam-complaint and
  unsubscribe events since the cursor (with a few minutes' overlap: reports
  can arrive late), stores each once (``EmailDelivery``, deduplicated, so a
  report read twice changes nothing) and feeds bounces, complaints and
  unsubscribes into the bounce handling of comms/bounces.py: the address is
  marked as bouncing for the board and the person, and a bounced official
  notice asks for a paper copy, as with the bounce mailbox. Recipient
  addresses in the reports are hashed at once and never stored or logged.
* ``status_for`` / ``summary_for`` give "Delivered / Bounced / Pending" for
  the emails about one record (ARC decisions, meeting and budget notices).
  The caller checks that the viewer may see that record.
"""

from __future__ import annotations

import datetime
import hashlib
import logging

from django.db import IntegrityError, transaction
from django.utils import timezone

from comms.email_api import EmailApiError
from core.scoping import system_access

logger = logging.getLogger(__name__)

PULL_MINUTES = 5
OVERLAP_MINUTES = 15  # re-read this much before the cursor (late reports; deduplicated)
FIRST_PULL_HOURS = 24
WINDOW_HOURS = 6  # at most this much activity per read
MAX_PAGES = 20
STALE_MINUTES = 60  # no successful read for this long after a failure: health fails
BURST = 5

DELIVERED, BOUNCED, PENDING = "delivered", "bounced", "pending"
# D173: an email the pre-launch message hold kept back (never sent).
HELD = "held"
STATUS_LABELS = {
    DELIVERED: "Delivered",
    BOUNCED: "Bounced",
    PENDING: "Pending",
    HELD: "Held (pre-launch)",
}
STATUS_TONES = {DELIVERED: "success", BOUNCED: "danger", PENDING: "neutral", HELD: "warning"}


# --- Sending ------------------------------------------------------------------------------


def _current_sender():
    """The signed-in person whose page is sending (None in the worker)."""
    from core.sole_board import current_request

    request = current_request()
    user = getattr(request, "user", None) if request is not None else None
    return user if user is not None and getattr(user, "is_authenticated", False) else None


def record_sent(messages, *, all_sent: bool, provider: str, now=None) -> int:
    """One OutgoingEmail per message the relay accepted. A message carries
    ``portal_ref`` etc. from core.email.tag; SMTP2Go's backend adds
    ``provider_message_id``. Returns how many were recorded."""
    from comms import bounces, email_api, sent_detail
    from comms.models import EmailProviderState, OutgoingEmail

    now = now or timezone.now()
    recorded, known = 0, None
    sender = _current_sender()
    for message in messages:
        ref = getattr(message, "portal_ref", "")
        if not ref:
            continue
        accepted = hasattr(message, "provider_message_id") or (
            all_sent and not email_api.is_api(provider)
        )
        if not accepted:
            continue
        intended = getattr(message, "portal_intended", None) or message.recipients()
        hashes = [bounces.address_hash(a) for a in intended[:50] if a]
        address_hash = hashes[0] if len(intended) == 1 and hashes else ""
        # Where it really went (the POC redirect inbox, EMAIL_REDIRECT_ALL_TO),
        # so its delivery reports match too.
        for actual in message.recipients()[:50]:
            h = bounces.address_hash(actual)
            if h not in hashes:
                hashes.append(h)
        person_id = None
        if address_hash:
            if known is None:
                known = bounces._known_addresses()
            found = known.get(address_hash)
            person_id = found[0] if found else None
        try:
            with transaction.atomic():
                OutgoingEmail.objects.create(
                    ref=ref[:64],
                    provider=provider[:10],
                    provider_message_id=(getattr(message, "provider_message_id", "") or "")[:100],
                    mail_kind=getattr(message, "portal_kind", "") or "other",
                    about=getattr(message, "portal_about", "") or "",
                    person_id=person_id,
                    address_hash=address_hash,
                    address_hashes=" ".join(hashes),
                    recipients=min(len(intended), 32767),
                    sent_at=now,
                    sent_by=sender,
                )
        except IntegrityError:  # the same message recorded already
            continue
        sent_detail.record(message, intended, now=now, known=known)
        recorded += 1
    if recorded:
        with transaction.atomic():
            state = EmailProviderState.get()
            state.last_send_at = now
            state.last_send_provider = provider[:10]
            state.save(update_fields=["last_send_at", "last_send_provider"])
    return recorded


def record_failed(messages, *, provider: str, reason: str, now=None) -> int:
    """One EmailSendFailure per message the relay did not take (0.109.0,
    D-SENDS). Never the address, subject or text. Never fails the caller."""
    from comms import bounces, sent_detail
    from comms.models import EmailSendFailure

    now = now or timezone.now()
    sender = _current_sender()
    known, written = None, 0
    for message in messages:
        ref = getattr(message, "portal_ref", "")
        if not ref or getattr(message, "provider_message_id", ""):
            continue
        intended = getattr(message, "portal_intended", None) or message.recipients()
        hashes = [bounces.address_hash(a) for a in intended[:50] if a]
        person_id = None
        if len(hashes) == 1:
            if known is None:
                known = bounces._known_addresses()
            found = known.get(hashes[0])
            person_id = found[0] if found else None
        EmailSendFailure.objects.create(
            ref=ref[:64],
            provider=provider[:10],
            mail_kind=getattr(message, "portal_kind", "") or "other",
            about=getattr(message, "portal_about", "") or "",
            person_id=person_id,
            address_hashes=" ".join(hashes),
            recipients=min(len(intended), 32767),
            reason=(reason or "")[:40],
            sent_by=sender,
            failed_at=now,
        )
        sent_detail.record(message, intended, now=now, known=known)
        written += 1
    return written


def note_send_failure(code: str, now=None) -> None:
    from comms.models import EmailProviderState

    with transaction.atomic():
        state = EmailProviderState.get()
        state.last_send_failure_at = now or timezone.now()
        state.last_send_failure = (code or "")[:20]
        state.save(update_fields=["last_send_failure_at", "last_send_failure"])


# --- Reading the API provider's reports (SMTP2Go, Amazon SES) ----------------------------


def active() -> bool:
    """Whether there are reports to read: the chosen API provider has a key,
    or a previous one is still in its tail after a switch."""
    return bool(providers_to_read())


def _sent_recently(provider: str, now) -> bool:
    from comms import email_api
    from comms.models import OutgoingEmail

    since = now - datetime.timedelta(days=email_api.TAIL_DAYS)
    with system_access("delivery reports"):
        return OutgoingEmail.objects.filter(provider=provider, sent_at__gte=since).exists()


def tail_until(provider: str, now=None):
    """Until when a provider the portal no longer sends with still has its
    reports read (7 days after its last message), or None when it is the
    chosen provider or has none waiting. Keys and connections warns before
    its keys are removed in that time (0.87.0)."""
    from comms import email_api
    from comms.models import OutgoingEmail

    now = now or timezone.now()
    if not email_api.is_api(provider) or email_api.chosen_name() == provider:
        return None
    with system_access("delivery reports"):
        last = (
            OutgoingEmail.objects.filter(provider=provider)
            .order_by("-sent_at")
            .values_list("sent_at", flat=True)
            .first()
        )
    if last is None:
        return None
    until = last + datetime.timedelta(days=email_api.TAIL_DAYS)
    return until if until > now else None


def providers_to_read(now=None) -> list[str]:
    """The API providers whose reports the worker reads, the chosen one
    first. A provider the portal switched away from is still read for
    ``email_api.TAIL_DAYS`` after the last message sent through it (its
    reports keep arriving), as long as its key is still saved."""
    from comms import email_api

    now = now or timezone.now()
    chosen = email_api.selected()
    out = []
    if chosen is not None and chosen.config().configured:
        out.append(chosen.PROVIDER)
    for name in email_api.PROVIDERS:
        if name in out or (chosen is not None and name == chosen.PROVIDER):
            continue
        mod = email_api.module(name)
        if mod.config().configured and _sent_recently(name, now):
            out.append(name)
    return out


def _dedupe(event, address_hash: str, provider: str = "smtp2go") -> str:
    key = f"{provider}|{event.email_id}|{event.kind}|{address_hash}|{event.at.isoformat()}"
    return hashlib.sha256(key.encode()).hexdigest()


def ingest(events, *, now=None, provider: str = "smtp2go") -> dict:
    """Store each event once and feed bounces into comms.bounces. Returns
    counts. Reading the same events again changes nothing.

    Trusted only as far as the portal's own records go (BUG-002 / EXP-001):
    the events come from the provider's API, fetched by the portal over https
    with its key, and each counts only when its message id is one the portal
    recorded for a message it sent through that same provider, and its
    recipient (when named) was one of that message's recipients. Anything
    else is skipped."""
    from comms import bounces
    from comms.models import EmailDelivery, OutgoingEmail

    now = now or timezone.now()
    stored = new_bounces = hard = skipped = unknown = 0
    by_id: dict[str, OutgoingEmail | None] = {}
    known = None
    for event in events:
        address_hash = bounces.address_hash(event.recipient) if event.recipient else ""
        if event.email_id not in by_id:
            with system_access("delivery reports"):
                by_id[event.email_id] = (
                    OutgoingEmail.objects.filter(
                        provider=provider, provider_message_id=event.email_id
                    )
                    .order_by("sent_at")
                    .first()
                )
        outgoing = by_id[event.email_id]
        if outgoing is None:
            skipped += 1  # not a message the portal sent through this provider
            unknown += 1
            continue
        if address_hash and address_hash not in (outgoing.address_hashes or "").split():
            skipped += 1  # not one of that message's recipients
            continue
        dedupe = _dedupe(event, address_hash, provider)
        # The report and what follows from it, or neither: it is read once.
        with transaction.atomic():
            try:
                with transaction.atomic():
                    EmailDelivery.objects.create(
                        outgoing=outgoing,
                        provider_message_id=event.email_id,
                        address_hash=address_hash,
                        kind=event.kind,
                        status=event.status,
                        occurred_at=event.at,
                        received_at=now,
                        dedupe=dedupe,
                    )
            except IntegrityError:  # read before
                continue
            stored += 1
            full = address_hash or outgoing.address_hash
            if event.kind in ("delivered", "rejected") or not full:
                continue
            parsed = bounces.Parsed(
                address_hash=full,
                addr16=full[:16],
                kind=event.kind,
                status=event.status,
                mail_kind=outgoing.mail_kind,
                sent_at=outgoing.sent_at,
                dedupe=dedupe,
                about=outgoing.about,
            )
            known = bounces._known_addresses() if known is None else known
            r, h = bounces.record([parsed], known=known, now=now)
            new_bounces += r
            hard += h
    return {
        "stored": stored,
        "bounces": new_bounces,
        "hard": hard,
        "skipped": skipped,
        "unknown": unknown,  # of the skipped: a message id the portal has no record of (yet)
    }


QUEUE_BATCHES = 20  # SES: at most this many receives of ten reports per read
# A report for a message id the portal has not recorded yet is kept in the
# queue this long after the message was sent (review B3, 0.87.0): the send is
# recorded after the relay accepts the batch, so an early bounce can arrive
# first. It comes back after the visibility timeout; older ones are dropped.
UNKNOWN_KEEP = datetime.timedelta(hours=1)
# A report saying its message went more than this far in the future is
# dropped unread (0.87.0 review, low): it would otherwise be kept until SQS's
# own retention removed it. Allows for small clock differences.
FUTURE_SKEW = datetime.timedelta(minutes=5)
ACCOUNT_EVERY = datetime.timedelta(hours=1)  # SES GetAccount for System status


def pull(*, now=None) -> dict:
    """Read the chosen provider's reports (the periodic task), and a
    previous provider's during its tail after a switch."""
    now = now or timezone.now()
    names = providers_to_read(now)
    if not names:
        return {"state": "not_configured"}
    from comms import email_api

    chosen = email_api.selected()
    result = None
    tails = {}
    for name in names:
        main = chosen is not None and name == chosen.PROVIDER
        outcome = _pull_one(name, main=main, now=now)
        if main:
            result = outcome
        else:
            tails[name] = outcome
    if result is None:  # only a previous provider's tail (plain SMTP chosen now)
        result = {"state": "ok", "events": 0, "pages": 0}
    if tails:
        result = {**result, "tail": tails}
    return result


def _tail_key(provider: str) -> str:
    return f"email:reports_failed:{provider}"


def _note_tail(provider: str, *, code: str, now) -> None:
    """How the last read of the reports of a service that is not the chosen one went, for
    the Email card's Backup line (#545 SIR-504). In the shared cache: read again every few
    minutes, so a lost note is back with the next read."""
    from django.core.cache import cache

    try:
        if not code:
            cache.delete(_tail_key(provider))
            return
        before = cache.get(_tail_key(provider))
        since = before["since"] if isinstance(before, dict) else now
        cache.set(_tail_key(provider), {"since": since, "code": code[:20]}, 24 * 3600)
    except Exception as exc:  # never the read's own failure
        logger.warning("delivery.tail_not_noted", extra={"exc_type": type(exc).__name__})


def backup_reports_problem() -> dict | None:
    """{"since", "words"} while the backup's (SMTP2Go) delivery reports can't be read."""
    from django.core.cache import cache

    from comms import smtp2go

    try:
        found = cache.get(_tail_key(smtp2go.PROVIDER))
    except Exception:
        return None
    if not isinstance(found, dict):
        return None
    words = smtp2go.FAILURE_WORDS.get(found["code"], "the request to SMTP2Go failed")
    return {"since": found["since"], "words": words}


def _pull_one(provider: str, *, main: bool, now) -> dict:
    """One provider's read. ``main``: the chosen provider, whose outcome the
    health check and System status show; a tail read's failure is logged and
    shown on the Email card's Backup line."""
    from comms import email_api
    from comms.models import EmailProviderState

    api = email_api.module(provider)
    state = EmailProviderState.get()
    if main:
        state.last_pull_attempt_at = now
        state.save(update_fields=["last_pull_attempt_at"])
    try:
        if hasattr(api, "receive"):
            if main:
                _refresh_account(api, now)
            counts, events, pages = _read_queue(api, provider, now)
        else:
            counts, events, pages = _read_window(api, provider, now)
    except email_api.EmailApiError as exc:
        if main:
            state = EmailProviderState.get()
            state.last_pull_failure_at = now
            state.last_pull_failure = exc.code[:20]
            state.save(update_fields=["last_pull_failure_at", "last_pull_failure"])
        else:
            _note_tail(provider, code=exc.code, now=now)
        logger.warning(
            "delivery.pull_failed", extra={"code": exc.code, "provider": provider, "main": main}
        )
        return {"state": "failed", "code": exc.code}
    if main:
        state = EmailProviderState.get()
        state.last_pull_success_at = now
        state.last_pull_failure = ""
        state.last_pulled = events
        state.save(update_fields=["last_pull_success_at", "last_pull_failure", "last_pulled"])
    # Also when it is the main service now: a failure noted while it was the backup is over
    # (#553).
    _note_tail(provider, code="", now=now)
    if counts["hard"] >= BURST:
        from core import ops_timeline

        ops_timeline.record(
            "email",
            f"{counts['hard']} hard bounces reported by {api.LABEL} in one read (addresses that "
            "do not accept mail): see People and My items",
            key="bounces",
            state="problem",
            count=counts["hard"],
        )
    if counts["stored"]:
        from audit.models import Channel
        from audit.services import record_event

        record_event(
            "comms.delivery_read",
            actor=None,
            channel=Channel.WORKER,
            metadata={
                "provider": provider,
                "events": events,
                "stored": counts["stored"],
                "bounces": counts["bounces"],
                "hard": counts["hard"],
                "skipped": counts["skipped"],
            },
        )
    return {"state": "ok", "events": events, "pages": pages, **counts}


def _read_window(api, provider: str, now) -> tuple[dict, int, int]:
    """SMTP2Go: activity between the cursor (minus an overlap) and at most
    WINDOW_HOURS later, in pages; the cursor moves on."""
    from comms import email_api
    from comms.models import EmailProviderState

    state = EmailProviderState.get()
    cursor = state.cursor_at
    if cursor is not None and cursor < now - datetime.timedelta(days=email_api.TAIL_DAYS + 1):
        cursor = None  # not read for over a week (another provider was chosen): start fresh
    start = (
        cursor - datetime.timedelta(minutes=OVERLAP_MINUTES)
        if cursor
        else now - datetime.timedelta(hours=FIRST_PULL_HOURS)
    )
    end = min(now, start + datetime.timedelta(hours=WINDOW_HOURS))
    events, token, pages = [], "", 0
    while True:
        page, token = api.search_activity(start, end, continue_token=token, now=now)
        events.extend(page)
        pages += 1
        if not token or pages >= MAX_PAGES:
            break
    counts = ingest(events, now=now, provider=provider)
    last = max((e.at for e in events), default=None)
    if token and last is not None and (cursor is None or last > cursor):
        # Pages left unread (MAX_PAGES): the next pull starts at the last event
        # read, not past the rest of the window (review BUG-009, 0.44.0); the
        # overlap and the dedupe make a re-read harmless. It always moves on.
        state.cursor_at = min(end, last)
    else:
        state.cursor_at = end
    state.save(update_fields=["cursor_at"])
    return counts, len(events), pages


def _read_queue(api, provider: str, now) -> tuple[dict, int, int]:
    """Amazon SES: the reports waiting in the queue, ten at a time. Each
    message is deleted only after its events are stored (or when it is not
    an SES report at all, so it cannot block the queue); one that fails to
    store stays and comes back later, and the rest go on. A report whose
    every event names a message id the portal has not recorded yet stays
    while the message is under an hour old (review B3: the send's record can
    land after an early bounce); after that it is dropped. A report dated
    more than FUTURE_SKEW ahead is dropped unread."""
    totals = {"stored": 0, "bounces": 0, "hard": 0, "skipped": 0, "kept": 0}
    events_seen = batches = 0
    for _ in range(QUEUE_BATCHES):
        items = api.receive()
        batches += 1
        if not items:
            break
        for item in items:
            events = api.parse_report(item.body, now=now)
            sent_at = api.report_sent_at(item.body) if events is not None else None
            if events is None:
                totals["skipped"] += 1  # not an SES report: dropped, never retried
            elif sent_at is not None and sent_at - now > FUTURE_SKEW:
                totals["skipped"] += 1  # dated in the future: dropped, never stored
            else:
                events_seen += len(events)
                try:
                    counts = ingest(events, now=now, provider=provider)
                except Exception as exc:  # stays in the queue; the others go on
                    logger.warning(
                        "delivery.report_not_stored", extra={"exc_type": type(exc).__name__}
                    )
                    continue
                for key in ("stored", "bounces", "hard", "skipped"):
                    totals[key] += counts[key]
                if (
                    events
                    and counts["unknown"] == len(events)
                    and sent_at is not None
                    and now - sent_at < UNKNOWN_KEEP
                ):
                    totals["kept"] += 1  # comes back after the visibility timeout
                    continue
            try:
                api.delete(item)
            except EmailApiError as exc:  # read again later; the dedupe keeps it harmless
                logger.warning("delivery.report_not_deleted", extra={"code": exc.code})
    return totals, events_seen, batches


def _refresh_account(api, now) -> None:
    """SES's sandbox state and 24-hour quota for System status and the usage
    counter, at most once an hour. A failure here never fails the read."""
    from comms.models import EmailProviderState

    state = EmailProviderState.get()
    if state.ses_account_at and now - state.ses_account_at < ACCOUNT_EVERY:
        return
    try:
        found = api.account()
    except EmailApiError as exc:
        logger.warning("delivery.account_not_read", extra={"code": exc.code})
        return
    store_account(found, now)


def store_account(found: dict, now=None) -> None:
    from comms.models import EmailProviderState

    state = EmailProviderState.get()
    state.ses_production = found.get("production")
    state.ses_sending = found.get("sending")
    state.ses_daily_quota = found.get("daily_quota")
    state.ses_account_at = now or timezone.now()
    state.save(update_fields=["ses_production", "ses_sending", "ses_daily_quota", "ses_account_at"])


# --- Status of what was sent --------------------------------------------------------------


def _message_status(outgoing, deliveries) -> str:
    if outgoing.provider == HELD:  # never handed to the relay
        return HELD
    kinds = {d.kind for d in deliveries}
    if kinds & {"hard", "spam", "unsub", "rejected"}:
        return BOUNCED
    if "delivered" in kinds:
        return DELIVERED
    if "soft" in kinds:
        return PENDING  # a temporary failure: the relay keeps trying
    return PENDING


def status_for(about: str) -> list[dict]:
    """Each email about one record, oldest first: when it went, its status
    and when that was reported. No addresses. The caller has checked that
    the viewer may see the record."""
    from comms import email_api
    from comms.models import EmailDelivery, OutgoingEmail

    with system_access("delivery status"):
        rows = list(OutgoingEmail.objects.filter(about=about).order_by("sent_at", "id"))
        deliveries: dict[int, list] = {}
        for d in EmailDelivery.objects.filter(outgoing__in=rows).order_by("occurred_at"):
            deliveries.setdefault(d.outgoing_id, []).append(d)
    out = []
    for row in rows:
        mine = deliveries.get(row.pk, [])
        status = _message_status(row, mine)
        out.append(
            {
                "sent_at": row.sent_at,
                "status": status,
                "label": STATUS_LABELS[status],
                "tone": STATUS_TONES[status],
                "at": mine[-1].occurred_at if mine else None,
                "soft": any(d.kind == "soft" for d in mine) and status == PENDING,
                "tracked": email_api.is_api(row.provider),
            }
        )
    return out


def summary_for(about: str) -> dict | None:
    """Counts for a notice sent to many: {"delivered", "bounced", "pending",
    "held", "total", "tracked"}; None when nothing was recorded."""
    rows = status_for(about)
    if not rows:
        return None
    out = {DELIVERED: 0, BOUNCED: 0, PENDING: 0, HELD: 0}
    for row in rows:
        out[row["status"]] += 1
    out["total"] = len(rows)
    out["tracked"] = any(r["tracked"] for r in rows)
    return out


# --- Operations status (System status, health, set-up wizard) ------------------------------


def _ago(at, now) -> str:
    minutes = int((now - at).total_seconds() // 60)
    if minutes < 120:
        return f"{minutes} min ago"
    if minutes < 48 * 60:
        return f"{minutes // 60} h ago"
    return f"{minutes // 1440} days ago"


def bounce_counts(now=None) -> dict:
    """Bounces in the last 7 days (counts only, no addresses)."""
    from comms.models import EmailBounce

    since = (now or timezone.now()) - datetime.timedelta(days=7)
    with system_access("bounce counts"):
        rows = EmailBounce.objects.filter(received_at__gte=since)
        return {
            "total": rows.count(),
            "hard": rows.filter(kind__in=("hard", "spam", "unsub")).count(),
        }


def overview(now=None) -> dict:
    """System status's Email card: provider, last successful send, last
    successful activity read, bounces in the last 7 days. No addresses."""
    from comms import email_api, email_backup, smtp2go
    from comms.models import EmailProviderState

    now = now or timezone.now()
    state = EmailProviderState.objects.filter(pk=1).first()
    api = email_api.selected()
    cfg = api.config() if api is not None else None
    words = api.FAILURE_WORDS if api is not None else smtp2go.FAILURE_WORDS
    send_problem = ""
    if (
        state
        and state.last_send_failure
        and (state.last_send_at is None or state.last_send_failure_at >= state.last_send_at)
    ):
        send_problem = email_api.failure_words(state.last_send_failure) or (
            words.get(state.last_send_failure)
            or f"the mail server refused or did not answer ({state.last_send_failure}): check "
            "the EMAIL_ settings"
        )
    pull_problem = ""
    if state and state.last_pull_failure:
        pull_problem = words.get(state.last_pull_failure, "reading failed")
    return {
        "provider": api.provider_label() if api is not None else "SMTP server",
        "api": api is not None,
        "api_label": api.LABEL if api is not None else "",
        "smtp2go": smtp2go.selected(),
        "configured": cfg.configured if cfg is not None else True,
        "config_problem": cfg.problem if cfg is not None and not cfg.configured else "",
        "last_send_at": state.last_send_at if state else None,
        "send_problem": send_problem,
        "send_problem_at": state.last_send_failure_at if send_problem else None,
        "last_pull_at": state.last_pull_success_at if state else None,
        "pull_problem": pull_problem,
        "bounces": bounce_counts(now),
        # Amazon SES (0.87.0): sandbox or production and SES's own 24-hour
        # quota, as GetAccount last reported them.
        "ses": _ses_account(state) if api is not None and api.PROVIDER == "ses" else None,
        # Amazon SES's backup (D-EMAIL-BACKUP): None with another method.
        "backup": email_backup.overview(now),
        # The usage counter (0.87.0, every provider): today and this month
        # against the limits. Counts only.
        "usage": _usage(now),
    }


def _ses_account(state) -> dict:
    from comms import ses

    tracking = ses.tracking_refused()
    if state is None or state.ses_account_at is None:
        return {"known": False, "tracking_refused": tracking}
    return {
        "known": True,
        "tracking_refused": tracking,
        "production": bool(state.ses_production),
        "sending": state.ses_sending is not False,
        "daily_quota": state.ses_daily_quota,
        "at": state.ses_account_at,
    }


def _usage(now):
    from comms import usage

    try:
        return usage.overview(now)
    except Exception as exc:  # the card still shows the rest
        logger.warning("delivery.usage_not_read", extra={"exc_type": type(exc).__name__})
        return None


def health():
    """core.health "Email delivery reports": hidden unless SMTP2Go or Amazon
    SES is chosen."""
    from comms import email_api
    from comms.models import EmailProviderState

    api = email_api.selected()
    if api is None:
        return None
    cfg = api.config()
    if not cfg.configured:
        return False, cfg.problem
    now = timezone.now()
    state = EmailProviderState.objects.filter(pk=1).first()
    if state is None or state.last_pull_attempt_at is None:
        return True, (
            f"Set up; the first read of {api.LABEL}'s reports runs within {PULL_MINUTES} min"
        )
    failing = state.last_pull_failure and (
        state.last_pull_success_at is None
        or state.last_pull_failure_at >= state.last_pull_success_at
    )
    stale = state.last_pull_success_at is None or (
        state.last_pull_success_at < now - datetime.timedelta(minutes=STALE_MINUTES)
    )
    if failing and stale:
        since = state.last_pull_success_at
        return False, (
            "Delivery and bounce reports are not being read: "
            f"{api.FAILURE_WORDS.get(state.last_pull_failure, 'reading failed')} "
            f"(last read {_ago(since, now) if since else 'never'}). A sysadmin can test "
            "the key on Keys and connections"
        )
    counts = bounce_counts(now)
    return True, (
        f"Last read {_ago(state.last_pull_success_at, now)}; {counts['total']} bounce"
        f"{'' if counts['total'] == 1 else 's'} in the last 7 days ({counts['hard']} that no "
        "longer accept mail)"
    )


def setup_status() -> dict:
    """For the set-up wizard's server step: never the key."""
    from comms import email_api, email_backup

    api = email_api.selected()
    if api is None:
        return {
            "state": "not_set_up",
            "provider": "smtp",
            "text": "Email goes through the SMTP server on Keys and connections. To use "
            "SMTP2Go or Amazon SES (delivery and bounce reports without a bounce mailbox), a "
            "sysadmin chooses one there.",
        }
    cfg = api.config()
    if not cfg.configured:
        return {
            "state": "failing",
            "provider": api.PROVIDER,
            "text": f"Not configured: {cfg.problem}.",
        }
    try:
        result = health()
    except Exception as exc:  # shown like a failed check
        return {
            "state": "failing",
            "provider": api.PROVIDER,
            "text": f"Check failed ({type(exc).__name__})",
        }
    ok, detail = result if result else (True, "Set up")
    if email_backup.ready():
        detail += ". SMTP2Go is the backup when Amazon SES cannot take an email"
    return {
        "state": "set_up" if ok else "failing",
        "provider": api.PROVIDER,
        "text": f"Configured: {api.LABEL} ({cfg.host}). {detail}.",
        "sandbox": api.PROVIDER == "ses" and _ses_sandbox(),
    }


def _ses_sandbox() -> bool:
    from comms.models import EmailProviderState

    state = EmailProviderState.objects.filter(pk=1).first()
    return bool(state and state.ses_account_at and state.ses_production is False)
