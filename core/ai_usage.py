"""AI usage and the portal's monthly AI limit (owner 2026-12-17, D-AI-USAGE).

The owner's words: "Maybe we limit how many times the button appears for
people if usage is ridiculous - i don't want to run up a huge AI bill", and
yes to recording the usage of every AI feature.

Every call to the AI service (``core.ai``: signed forms, governing
documents, bank statements, insurance declarations, the Annual Board
Letter and the help assistant) records one ``core.AIUsage`` row: the
feature, the model, the token counts the provider reported in its answer
and the cost those tokens would have at the provider's paid prices
(:data:`PRICES`, an estimate: on Google's free tier nothing is billed).
Never the text sent or returned, never who asked.

The limit is one operational rule, ``ai.monthly_limit_cents`` (Server
warnings, no citation; $5.00 by default). At 80% and again at 100% of it the
board is emailed once for that month (``core.AIUsageNotice``, unique). At
100% every AI feature stops for the rest of the month: :func:`guard` raises
``core.ai.AIError`` before anything is sent, so each feature falls back to
its manual path (the help assistant gives only the portal's own answers). The month is the
calendar month in the community's time zone, as for email use
(``comms.usage``).
"""

from __future__ import annotations

import datetime
import json
import logging

from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.utils import timezone

log = logging.getLogger(__name__)

LIMIT_RULE = "ai.monthly_limit_cents"
THRESHOLDS = (80, 100)

# The features that call the AI service: key -> plain name (System status).
FEATURES = {
    "signed_form": "Signed ARC sign-off forms",
    "governing": "Governing documents (setup wizard)",
    "bank_statement": "Bank statements",
    "declarations": "Insurance declarations pages",
    "letter": "Annual Board Letter",
    "assistant": "Help assistant",
    "assistant_words": "Help assistant (learning words)",
    "motion": "Motion wording",
    "scan_text": "Scanned governing documents (reading the pages)",
    "sort": "Add a document (what a file is)",
    "bill": "Vendor bills",
    "certificate": "Vendors' insurance certificates",
}

# Paid prices in dollars per million tokens (input, output), checked
# 2026-12-17 on ai.google.dev/pricing. The first entry whose text is part of
# the model id applies; :data:`FALLBACK` (deliberately high) otherwise, so an
# unknown model never looks cheap. Thinking tokens count as output.
PRICES = (
    ("2.5-flash-lite", (0.10, 0.40)),
    ("3.1-flash-lite", (0.25, 1.50)),  # checked 2026-12-18, aistudio.google.com pricing
    ("2.0-flash-lite", (0.075, 0.30)),
    ("flash-lite", (0.30, 2.50)),  # the "latest" alias and later 3.x Flash-Lite
    ("flash", (0.50, 3.00)),
)
FALLBACK = (2.50, 15.00)


def price(model: str) -> tuple[float, float]:
    for part, value in PRICES:
        if part in (model or ""):
            return value
    return FALLBACK


def cost_micros(model: str, input_tokens: int, output_tokens: int) -> int:
    """Millionths of a dollar, rounded up ($/1M tokens = millionths per token)."""
    p_in, p_out = price(model)
    nanos = round(input_tokens * p_in * 1000) + round(output_tokens * p_out * 1000)
    return -(-nanos // 1000)


def _tokens(usage) -> tuple[int, int]:
    """(input, output) from a Gemini answer's ``usageMetadata``."""
    if not isinstance(usage, dict):
        return 0, 0

    def n(key):
        value = usage.get(key)
        return value if isinstance(value, int) and value > 0 else 0

    return n("promptTokenCount"), n("candidatesTokenCount") + n("thoughtsTokenCount")


def month_start(now=None):
    from comms import usage

    p = usage.periods(now)["month"]
    return p[0], p[1], p[2]


def spent_micros(now=None) -> int:
    from core.models import AIUsage

    _first, start, end = month_start(now)
    total = AIUsage.objects.filter(at__gte=start, at__lt=end).aggregate(n=Sum("cost_micros"))["n"]
    return int(total or 0)


def limit_cents() -> int:
    from community.rules import rule

    try:
        return max(0, int(rule(LIMIT_RULE) or 0))
    except (TypeError, ValueError):
        return 0


def _percent(spent: int, limit: int) -> int:
    if limit <= 0:
        return 100
    return (spent * 100) // (limit * 10_000)


def percent(now=None) -> int:
    return _percent(spent_micros(now), limit_cents())


def available(now=None) -> bool:
    """Whether this month's AI allowance is not used up."""
    return percent(now) < 100


# Owner 2026-12-17: "If the API is unavailable, the 'Ask a question'
# shouldn't show." (Now the Ask Acorn button, D-ACORN.) After a failed call the help
# assistant gives only the portal's own answers (catch-up #248) at most this long, then is
# offered in full again (the next question tries the service
# once more). D-AI-CHECKS (owner 2026-12-18): the board tunes it (``ai.hide_minutes``, this is
# its default), and a passing Gemini check, made every ``ai.recheck_minutes`` while the service
# is down, brings Acorn back sooner.
RETRY_MINUTES = 15
CHECK_MINUTES = 15  # ai.check_minutes' default
RECHECK_MINUTES = 2  # ai.recheck_minutes' default


def _minutes(key: str, default: int, low: int) -> int:
    from community.rules import rule

    try:
        return max(low, int(rule(key) or default))
    except Exception:  # a missing or odd setting never breaks a page
        return default


def hide_minutes() -> int:
    """The longest a failure keeps the help assistant to the portal's own answers
    (``ai.hide_minutes``)."""
    return _minutes("ai.hide_minutes", RETRY_MINUTES, 1)


def check_minutes() -> int:
    """Minutes between Gemini checks while it answers (``ai.check_minutes``)."""
    return _minutes("ai.check_minutes", CHECK_MINUTES, 5)


def recheck_minutes() -> int:
    """Minutes between Gemini checks while it is down (``ai.recheck_minutes``)."""
    return _minutes("ai.recheck_minutes", RECHECK_MINUTES, 1)


def check_hours() -> tuple[int, int]:
    """The hours (from, up to) in the community's time zone when Gemini is
    checked (``ai.check_hours``); (0, 24) is around the clock."""
    from community.rules import rule

    try:
        value = str(rule("ai.check_hours") or "all")
        start, end = (int(part) for part in value.split("-", 1)) if value != "all" else (0, 24)
    except Exception as exc:  # an odd value checks around the clock
        log.warning("ai check hours unreadable", extra={"exc_type": type(exc).__name__})
        return 0, 24
    return (start, end) if 0 <= start < end <= 24 else (0, 24)


def checked_since(when):
    """The newest Gemini check after ``when`` that passed, or None."""
    from core.models import ProviderCheck

    return (
        ProviderCheck.objects.filter(provider="gemini", ok=True, at__gt=when)
        .order_by("-at", "-id")
        .first()
    )


BLIP_MINUTES = 2
BLIPS = frozenset({"http_503", "http_429", "http_5xx", "timeout", "unreachable", "lost"})
# Failures caused by one request's own content (its question or document): they
# say nothing about the service, so they never hide the assistant from everyone
# (0.131.0 review BUG-001 / EXP-002: an owner could otherwise trip the safety
# filter to hide Ask Acorn for the whole community).
CONTENT_FAILURES = frozenset({"blocked", "too_long", "bad_reply"})


def recently_failed(now=None) -> bool:
    """Whether the newest AI call in the last :func:`hide_minutes` failed and
    no Gemini check has passed since."""
    import datetime

    from core.models import AIUsage

    now = now or timezone.now()
    newest = (
        AIUsage.objects.filter(at__gte=now - datetime.timedelta(minutes=hide_minutes()))
        .exclude(ok=False, reason__in=CONTENT_FAILURES)
        .order_by("-at", "-id")
        .first()
    )
    if newest is None or newest.ok:
        return False
    # D-AI-CHECKS: a failed call brings the next check forward (core.provider_checks), and a
    # check that finds the service answering brings Acorn straight back.
    if checked_since(newest.at) is not None:
        return False
    # A provider blip (busy, rate limit, timeout) limits the assistant for
    # BLIP_MINUTES only (owner 2026-12-18); a refused key or a missing model
    # for the full hide_minutes().
    if newest.reason in BLIPS:
        return now - newest.at < datetime.timedelta(minutes=BLIP_MINUTES)
    return True


def provider_test_failing() -> bool:
    """Whether the newest Gemini provider test failed (core.provider_checks)."""
    from core.models import ProviderCheck

    row = ProviderCheck.objects.filter(provider="gemini").order_by("-at", "-id").first()
    if row is None or row.ok:
        return False
    # Like a failed request, a failed test limits the assistant for
    # hide_minutes() at most, so a late-evening blip doesn't last all night
    # (review BUG-007): the next question, or the next recheck, is the retest.
    return timezone.now() - row.at < datetime.timedelta(minutes=hide_minutes())


def usable(now=None) -> bool:
    """The AI service can be offered now: a key, this month's allowance not
    used up, the daily provider test not failing and no call failed in the
    last few minutes."""
    from core import ai

    try:
        return (
            bool(ai.api_key())
            and available(now)
            and not provider_test_failing()
            and not recently_failed(now)
        )
    except Exception as exc:  # never breaks a page
        log.warning("ai availability unknown", extra={"exc_type": type(exc).__name__})
        return False


def only_briefly_down(now=None) -> bool:
    """Whether the AI can't be used only for a short while (a failed call or
    a failing provider test), not for the month or for want of a key, so
    "try again in a minute" is true (0.131.0 review BUG-001)."""
    from core import ai

    try:
        return bool(ai.api_key()) and available(now)
    except Exception:  # never breaks a page
        return False


def guard(feature: str) -> None:
    """Refuse an AI call once this month's limit is reached (raises
    ``core.ai.AIError``, whose words the features already show). Calls also
    :func:`reserve` their likely cost before they are sent."""
    from core.ai import AIError

    if not available():
        log.info("ai call refused: monthly limit reached", extra={"feature": feature})
        raise AIError(
            "This month's AI allowance is used up, so this is done by hand until next "
            "month. The board can raise the limit (Community setup, Server warnings)."
        )


# Aikido 2026-12-17 (PR 211): concurrent calls could each pass the limit
# check and together overshoot it. Each call now reserves its largest likely
# cost under one lock before it is sent; the reservation is the call's own
# usage row, corrected to the reported tokens when the answer comes back.
RESERVE_LOCK = 7_310_019
BYTES_PER_TOKEN = 3  # deliberately low, so the estimate is high


# A file sent inline is billed by page or image (258 tokens each), not by
# its base64 bytes (release review BUG-002). A PDF's real page count is read
# from the file, so a long document reserves its full cost (Aikido PR 213);
# a picture counts one page. A little extra per page for safety.
PAGE_TOKENS = 300


def estimate_micros(model: str, body_bytes: int, max_output_tokens: int, pages: int = 0) -> int:
    """The most a request is likely to cost: its text as tokens (generously),
    each inline page at :data:`PAGE_TOKENS`, plus the whole output allowance
    (always sent, so the provider can't exceed it). ``body_bytes`` leaves the
    files' data out."""
    tokens = -(-body_bytes // BYTES_PER_TOKEN) + pages * PAGE_TOKENS
    return cost_micros(model, tokens, max_output_tokens or 8192)


def _pages(inline: dict) -> int:
    """Pages in one inline file: a PDF's page count (a file that can't be
    read counts as many pages as its size could hold), else one picture."""
    import base64
    import io

    mime = str(inline.get("mime_type") or inline.get("mimeType") or "")
    if "pdf" not in mime:
        return 1
    try:
        data = base64.b64decode(inline.get("data") or "")
    except (ValueError, TypeError):
        return 1
    try:
        from pypdf import PdfReader

        return max(1, len(PdfReader(io.BytesIO(data)).pages))
    except Exception:
        return max(1, len(data) // 20_000)


def request_size(body: dict) -> tuple[int, int]:
    """(bytes of the request without inline file data, pages in its files)."""
    pages = 0

    def strip(node):
        nonlocal pages
        if isinstance(node, dict):
            out = {}
            for k, v in node.items():
                if k in ("inline_data", "inlineData") and isinstance(v, dict):
                    pages += _pages(v)
                    continue
                out[k] = strip(v)
            return out
        if isinstance(node, list):
            return [strip(v) for v in node]
        return node

    return len(json.dumps(strip(body)).encode()), pages


def reserve(feature: str, model: str, estimate: int):
    """Hold ``estimate`` of this month's allowance before a call is sent, or
    raise ``core.ai.AIError`` when it would pass the limit. One lock for every
    AI feature, so two calls can't both take the last of the allowance.
    Returns the usage row to pass to :func:`record`."""
    from django.db import connection

    from core.ai import AIError
    from core.models import AIUsage

    with transaction.atomic():
        with connection.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(%s)", [RESERVE_LOCK])
        limit = limit_cents() * 10_000
        if limit <= 0 or spent_micros() + estimate > limit:
            log.info("ai call refused: monthly limit reached", extra={"feature": feature})
            raise AIError(
                "This month's AI allowance is used up, so this is done by hand until next "
                "month. The board can raise the limit (Community setup, Server warnings)."
            )
        return AIUsage.objects.create(
            feature=feature if feature in FEATURES else "other",
            model=(model or "")[:64],
            cost_micros=estimate,
        )


# Why a call failed (owner 2026-12-18: "is there any logging?"): a code kept
# on the call's usage row and shown on System status, never any text.
REASONS = {
    "too_long": "the answer ran past its length limit (the model used it up thinking)",
    "blocked": "the AI service declined to answer (its safety filter)",
    "bad_reply": "the AI service's answer could not be read",
    "timeout": "the AI service took too long to answer",
    "unreachable": "the AI service could not be reached",
    "lost": "the connection broke before the answer arrived",
    "http_400": "the AI service refused the request (400)",
    "http_401": "the AI key was refused (401)",
    "http_403": "the AI key was refused (403)",
    "http_404": "the AI model was not found (404)",
    "http_429": "the AI service's rate limit or quota was reached (429), even after trying again",
    "http_503": "the AI service was busy or unavailable (503), even after trying again",
    "http_5xx": "the AI service had an error of its own (5xx)",
}


def http_reason(code: int) -> str:
    if code == 503:
        return "http_503"
    if code >= 500:
        return "http_5xx"
    key = f"http_{code}"
    return key if key in REASONS else "http_400"


def reason_words(code: str) -> str:
    return REASONS.get(code, "unknown")


def record(
    feature: str,
    model: str,
    usage=None,
    *,
    ok: bool = True,
    held=None,
    maybe_billed: bool = False,
    reason: str = "",
):
    """Record one call (counts only) and tell the board when a threshold is
    crossed. ``held`` is the call's reservation (:func:`reserve`), corrected
    in place to what the provider reported. Never raises: usage keeping must
    not break a feature."""
    from core.models import AIUsage

    try:
        inp, out = _tokens(usage)
        values = {
            "feature": feature if feature in FEATURES else "other",
            "model": (model or "")[:64],
            "input_tokens": inp,
            "output_tokens": out,
            "cost_micros": cost_micros(model, inp, out),
            "ok": ok,
            "reason": "" if ok else (reason or "unknown")[:24],
        }
        if held is not None and held.pk:
            # A refused call keeps no cost; a reply without counts, or a call
            # lost after it was sent (it may still be billed, review
            # EXP-005), keeps the estimate.
            if (ok and not (inp or out)) or (not ok and maybe_billed):
                values["cost_micros"] = held.cost_micros
            AIUsage.objects.filter(pk=held.pk).update(**values)
            row = AIUsage.objects.get(pk=held.pk)
        else:
            row = AIUsage.objects.create(**values)
        check()
        if ok and inp:
            from core import provider_checks

            provider_checks.ai_request_worked()
        return row
    except Exception as exc:  # never breaks the feature that called
        log.warning("ai usage not recorded", extra={"exc_type": type(exc).__name__})
        return None


def check(now=None) -> list:
    """Tell the board once per month and threshold. Returns the notices made."""
    from core.models import AIUsageNotice

    now = now or timezone.now()
    limit = limit_cents()
    if limit <= 0:
        return []
    spent = spent_micros(now)
    pct = _percent(spent, limit)
    reached = [t for t in THRESHOLDS if pct >= t]
    if not reached:
        return []
    first, _s, _e = month_start(now)
    made = []
    for threshold in reached:  # a jump straight to 100% also settles 80%
        try:
            with transaction.atomic():
                made.append(
                    AIUsageNotice.objects.create(
                        month=first,
                        percent=threshold,
                        cost_micros=spent,
                        limit_cents=limit,
                        told_at=now,
                    )
                )
        except IntegrityError:
            continue
    if made:
        _tell_board(max(made, key=lambda r: r.percent))
    return made


def dollars(micros: int) -> str:
    return f"${micros / 1_000_000:,.2f}"


def _tell_board(notice) -> None:
    from django.urls import reverse

    from audit.models import Channel
    from audit.services import record_event
    from core import delayed

    spent, limit = dollars(notice.cost_micros), f"${notice.limit_cents / 100:,.2f}"
    if notice.percent >= 100:
        subject = "The portal's AI allowance for this month is used up"
        what = (
            "Every AI feature has stopped until the 1st of next month: the help assistant "
            "answers only what the portal shows by itself (balances, statements, payment "
            "methods, homes), and reading scans, statements and documents is done by hand."
        )
    else:
        subject = f"AI use reached {notice.percent}% of this month's limit"
        what = "Nothing has stopped yet. At 100% every AI feature stops until next month."
    body = (
        f"The portal's estimated AI cost this month is {spent} of its {limit} limit "
        f"({notice.percent}%). {what}\n\nThe estimate uses the AI provider's paid prices; on "
        "a free key nothing is billed. The link shows the use by feature and the limit."
    )
    delayed.tell_board(subject, body, reverse("sysadmin_area", args=["usage"]) + "#ai")
    record_event(
        "core.ai_usage_warned",
        actor=None,
        channel=Channel.WORKER,
        metadata={
            "percent": notice.percent,
            "cost_micros": notice.cost_micros,
            "limit_cents": notice.limit_cents,
        },
    )


def overview(now=None) -> dict:
    """System status's AI usage card: this month by feature, counts only."""
    from core.models import AIUsage

    _first, start, end = month_start(now)
    rows = (
        AIUsage.objects.filter(at__gte=start, at__lt=end)
        .values("feature")
        .annotate(
            calls=models_count(),
            input_tokens=Sum("input_tokens"),
            output_tokens=Sum("output_tokens"),
            cost=Sum("cost_micros"),
        )
        .order_by("feature")
    )
    by_feature = [
        {
            "label": FEATURES.get(r["feature"], "Other"),
            "calls": r["calls"],
            "input_tokens": r["input_tokens"] or 0,
            "output_tokens": r["output_tokens"] or 0,
            "cost": dollars(r["cost"] or 0),
        }
        for r in rows
    ]
    spent, limit = spent_micros(now), limit_cents()
    failed = AIUsage.objects.filter(ok=False).order_by("-at", "-id").first()
    last_failure = None
    if failed is not None:
        last_failure = {
            "at": failed.at,
            "feature": FEATURES.get(failed.feature, "Other"),
            "why": reason_words(failed.reason),
            "failed_today": AIUsage.objects.filter(
                ok=False, at__gte=(now or timezone.now()) - datetime.timedelta(days=1)
            ).count(),
        }
    return {
        "last_failure": last_failure,
        "by_feature": by_feature,
        "calls": sum(r["calls"] for r in by_feature),
        "spent": dollars(spent),
        "limit": f"${limit / 100:,.2f}",
        "percent": _percent(spent, limit),
    }


def models_count():
    from django.db.models import Count

    return Count("id")


def health(now=None):
    """core.health "AI usage": hidden while nothing used AI this month;
    failing at 80% of the monthly limit or more."""
    view = overview(now)
    if not view["calls"]:
        return None
    words = f"{view['spent']} of {view['limit']} this month ({view['percent']}%)"
    if view["percent"] >= 100:
        return False, (
            f"AI use reached its monthly limit: {words}. Every AI feature has stopped until "
            "next month; the board was told and can raise the limit"
        )
    if view["percent"] >= THRESHOLDS[0]:
        return False, f"AI use is near its monthly limit: {words}. The board was told"
    return True, f"Estimated {words}, {view['calls']} calls"
