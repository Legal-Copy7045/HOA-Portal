"""Opt-in text messages for urgent notices (Milestone 4).

Owners opt in on My profile with a mobile number, proved by a 6-digit code
texted to it (only a keyed hash is stored; ten minutes; a few tries; a few
codes an hour). The board sends an urgent notice - a short text and a link to
a signed-in page - to everyone who opted in. Texts never carry names,
addresses, balances or anything about one lot. Every message ends with the
STOP note; a carrier-level STOP reported by the provider turns the number off.

Providers follow the payments.providers pattern: ``none`` (default, nothing
is sent) and a Twilio-compatible HTTP client built on the standard library.
Tests replace ``provider()`` with a fake; no test touches the network.
"""

from __future__ import annotations

import base64
import contextlib
import datetime
import http.client
import json
import logging
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, replace
from datetime import timedelta
from email.utils import parsedate_to_datetime

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from comms.models import SmsVerification, UrgentNotice
from core.locks import lock
from core.outbound import http_request
from core.scoping import system_access

logger = logging.getLogger(__name__)

CODE_TTL = timedelta(minutes=10)
MAX_ATTEMPTS = 5
MAX_CODES_PER_HOUR = 3
MESSAGE_MAX = 300
STOP_NOTE = "Reply STOP to stop these texts."
# After a code is handed over, how often and how long to ask whether the
# phone company refused it (Twilio accepts first and refuses a moment later).
DELIVERY_CHECKS = 3
DELIVERY_WAIT_SECONDS = 1.0

# Why a code did not go out, in words for the person who asked for it.
REFUSED_WORDS = {
    "": "We couldn't text that number, so no code was sent. Check it and try again.",
    "no_answer": (
        "The text service did not answer in time, so we can't tell whether a code is on its "
        "way. If a text arrives, ignore its code and ask for a new one."
    ),
    "held": (
        "The portal is not open to the community yet, so no code was sent. You can turn "
        "on text alerts after it opens."
    ),
    "no_test_phone": (
        "This is a test system, and no tester's phone is set for you, so no code was sent."
    ),
    "unregistered": (
        "The phone companies blocked the text, because the association's texting number is "
        "not registered with them yet. No code is on its way. Please tell the board."
    ),
    "opted_out": (
        "That phone replied STOP to our texts, so no code was sent. Text START to our number "
        "from that phone, then ask for a new code."
    ),
    "undelivered": (
        "The phone company refused the text, so no code is on its way. Check the number, "
        "or try another one."
    ),
}


class SmsError(ValueError):
    pass


class SmsNotConfigured(SmsError):
    pass


class RecipientOptedOut(SmsError):
    """The carrier or provider says this number replied STOP."""


# --- Providers ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SendResult:
    ok: bool
    opted_out: bool = False
    ref: str = ""  # the provider's id for the message, to ask what became of it
    reason: str = ""  # why it was not sent: a key of REFUSED_WORDS
    redirected: bool = False  # it went to a test phone, not the number given


@dataclass(frozen=True)
class Incoming:
    """A text someone sent to the portal's number."""

    ref: str
    sender: str  # +1XXXXXXXXXX
    body: str
    at: datetime.datetime


class SmsProvider:
    name = "none"
    available = False

    def send(self, to: str, body: str) -> SendResult:
        raise SmsNotConfigured("Text messages are not set up.")

    def refusal(self, ref: str) -> str | None:
        """What became of a message already accepted: a key of
        ``REFUSED_WORDS`` when it was refused, "" while nothing says so,
        None when that is settled or cannot be known (stop asking)."""
        return None


MAX_PAGES = 10  # of 100 texts each, read at one look


def _sent_at(row) -> datetime.datetime:
    return parsedate_to_datetime(row.get("date_sent") or row.get("date_created"))


def _older(row, since: datetime.datetime) -> bool:
    """Whether Twilio's entry was sent before then; False for one that doesn't say when."""
    with contextlib.suppress(AttributeError, TypeError, ValueError):
        return _sent_at(row) < since
    return False


class TwilioProvider(SmsProvider):
    """Twilio's Messages API (or a compatible service at SMS_API_BASE)."""

    name = "twilio"
    OPTED_OUT_CODES = {21610}  # "Attempt to send to unsubscribed recipient"
    # The sending number is not registered (or still pending) for US texts:
    # https://www.twilio.com/docs/api/errors/30034, 30035 and 30032 (toll-free).
    UNREGISTERED_CODES = {30032, 30034, 30035}

    def __init__(self):
        # Keys and connections (D136), else the server's .env.
        from core import credentials

        self.sid = credentials.get("SMS_ACCOUNT_SID") or ""
        self.token = credentials.get("SMS_AUTH_TOKEN") or ""
        self.sender = credentials.get("SMS_FROM") or ""
        self.base = settings.SMS_API_BASE.rstrip("/")
        self.available = bool(
            self.sid and self.token and self.sender and self.base.startswith("https://")
        )

    def send(self, to: str, body: str) -> SendResult:
        if not self.available:
            raise SmsNotConfigured("Text messages are not set up.")
        url = (
            f"{self.base}/2010-04-01/Accounts/{urllib.parse.quote(self.sid, safe='')}/Messages.json"
        )
        data = urllib.parse.urlencode({"To": to, "From": self.sender, "Body": body}).encode()
        credentials = base64.b64encode(f"{self.sid}:{self.token}".encode()).decode()
        request = http_request(
            url,
            data=data,
            method="POST",
            headers={
                "Authorization": f"Basic {credentials}",
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        # Never follow a redirect: urllib would carry the Basic credentials to
        # the new host (D87), as every other outbound client refuses.
        opener = urllib.request.build_opener(_NoRedirect)
        try:
            with opener.open(request, timeout=10) as response:  # nosec B310
                ref = ""
                with contextlib.suppress(ValueError, AttributeError):
                    ref = str(json.loads(response.read(65536) or b"{}").get("sid") or "")
                return SendResult(ok=200 <= response.status < 300, ref=ref)
        except urllib.error.HTTPError as exc:
            code = None
            # Refused, whatever becomes of the reason: a body cut off is no error here.
            with contextlib.suppress(
                ValueError, AttributeError, OSError, http.client.HTTPException
            ):
                code = json.loads(exc.read(4096) or b"{}").get("code")
            logger.warning("sms.send_failed", extra={"status": exc.code, "code": code})
            return SendResult(ok=False, opted_out=code in self.OPTED_OUT_CODES)
        except urllib.error.URLError:  # never connected, or the request never went out whole
            logger.warning("sms.send_failed", extra={"status": 0})
            return SendResult(ok=False)
        except (OSError, http.client.HTTPException):
            # The request went out and its answer stalled or was cut off: the text may
            # still arrive (#466 BUG-007).
            logger.warning("sms.no_answer")
            return SendResult(ok=False, reason="no_answer")

    def refusal(self, ref: str) -> str | None:
        if not self.available or not ref:
            return None
        url = (
            f"{self.base}/2010-04-01/Accounts/{urllib.parse.quote(self.sid, safe='')}"
            f"/Messages/{urllib.parse.quote(ref, safe='')}.json"
        )
        credentials = base64.b64encode(f"{self.sid}:{self.token}".encode()).decode()
        request = http_request(url, method="GET", headers={"Authorization": f"Basic {credentials}"})
        opener = urllib.request.build_opener(_NoRedirect)
        try:
            with opener.open(request, timeout=3) as response:  # nosec B310
                data = json.loads(response.read(65536) or b"{}")
            status, code = data.get("status"), data.get("error_code")
        except (OSError, http.client.HTTPException, ValueError, AttributeError):
            return None
        if status in ("failed", "undelivered"):
            logger.warning("sms.not_delivered", extra={"status": status, "code": code})
            return "unregistered" if code in self.UNREGISTERED_CODES else "undelivered"
        return None if status == "delivered" else ""

    def _json(self, path: str, data: dict | None = None) -> dict:
        """One answer of the account's API. Raises OSError or ValueError."""
        account = urllib.parse.quote(self.sid, safe="")
        credentials = base64.b64encode(f"{self.sid}:{self.token}".encode()).decode()
        request = http_request(
            f"{self.base}/2010-04-01/Accounts/{account}/{path}",
            data=urllib.parse.urlencode(data).encode() if data else None,
            method="POST" if data else "GET",
            headers={"Authorization": f"Basic {credentials}"},
        )
        opener = urllib.request.build_opener(_NoRedirect)
        with opener.open(request, timeout=10) as response:  # nosec B310
            found = json.loads(response.read(2_000_000) or b"{}")
        if not isinstance(found, dict):
            raise ValueError("not an object")
        return found

    def incoming(self, since: datetime.datetime) -> list[Incoming]:
        """The newest texts sent to the sending number since then (D-SMS-HELPER). Twilio
        filters by day; the rest is done here. One odd entry never hides the others."""
        day = since.astimezone(datetime.UTC).date()
        query = urllib.parse.urlencode({"To": self.sender, "DateSent>": day, "PageSize": 100})
        rows: list = []
        try:
            for _ in range(MAX_PAGES):
                page = self._json(f"Messages.json?{query}")
                texts = page.get("messages") or []
                rows += texts
                # Only the query of the next page's address is used, never a host it names.
                query = urllib.parse.urlsplit(str(page.get("next_page_uri") or "")).query
                if not query or not texts or _older(texts[-1], since):
                    break
        except (OSError, http.client.HTTPException, ValueError) as exc:
            logger.warning("sms.not_read", extra={"exc_type": type(exc).__name__})
            raise SmsError("Twilio did not hand over the texts sent to the portal.") from exc
        found = []
        for row in rows:
            with contextlib.suppress(AttributeError, TypeError, ValueError):
                if row.get("direction") != "inbound" or row.get("to") != self.sender:
                    continue
                at = _sent_at(row)
                ref, sender = str(row.get("sid") or ""), str(row.get("from") or "")
                if at >= since and ref and len(ref) <= 64 and sender.startswith("+"):
                    found.append(Incoming(ref, sender, str(row.get("body") or "")[:1600], at))
        return found

    def drop_sample_reply(self) -> None:
        """A new Twilio number answers every text with Twilio's own sample ("Thanks for the
        message. Configure your number's SMS URL ..."): take that one off. Anything
        else set on the number stays."""
        try:
            query = urllib.parse.urlencode({"PhoneNumber": self.sender})
            found = self._json(f"IncomingPhoneNumbers.json?{query}")
            for row in found.get("incoming_phone_numbers") or []:
                if str(row.get("sms_url") or "").startswith("https://demo.twilio.com/"):
                    number = urllib.parse.quote(str(row["sid"]), safe="")
                    self._json(f"IncomingPhoneNumbers/{number}.json", {"SmsUrl": ""})
        except (OSError, http.client.HTTPException, ValueError, AttributeError, KeyError) as exc:
            logger.warning("sms.sample_reply_kept", extra={"exc_type": type(exc).__name__})

    def check_account(self) -> bool:
        """Whether Twilio accepts the SID and token (the Keys and connections
        test when no number is given; nothing is sent)."""
        if not self.available:
            return False
        url = f"{self.base}/2010-04-01/Accounts/{urllib.parse.quote(self.sid, safe='')}.json"
        credentials = base64.b64encode(f"{self.sid}:{self.token}".encode()).decode()
        request = http_request(url, method="GET", headers={"Authorization": f"Basic {credentials}"})
        opener = urllib.request.build_opener(_NoRedirect)
        try:
            with opener.open(request, timeout=10) as response:  # nosec B310
                return 200 <= response.status < 300
        except (OSError, http.client.HTTPException):
            return False


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A 3xx answer is returned as an error, never followed."""

    def redirect_request(self, *args, **kwargs):
        return None


class TestBoxProvider(SmsProvider):
    """The test box (D132): every text goes to TEST_SMS_NUMBER instead."""

    def __init__(self, inner: SmsProvider, number: str):
        self.inner = inner
        self.number = number
        self.name = inner.name
        self.available = inner.available

    def send(self, to: str, body: str) -> SendResult:
        # Asked for by the test phone itself: it did go to the number given (#466 SIR-507).
        return replace(self.inner.send(self.number, body), redirected=to != self.number)

    def refusal(self, ref: str) -> str | None:
        return self.inner.refusal(ref)


def provider() -> SmsProvider:
    from core import credentials, environment

    if (credentials.get("SMS_PROVIDER") or settings.SMS_PROVIDER) == "twilio":
        inner = TwilioProvider()
    else:
        inner = SmsProvider()
    from comms import mailhold, testmail

    if testmail.active():
        # Test systems (D163): a tester's phone only, else none (the
        # test box's TEST_SMS_NUMBER is the fallback there).
        return testmail.wrap_sms(inner)
    target = environment.sms_target()
    if target is None:
        # The pre-launch message hold (D173): the board's and sysadmins' numbers
        # only; it checks at each send, so a hold switched on later counts.
        return mailhold.wrap_sms(inner) if mailhold.applies() else inner
    if not target:  # the test box without a test number sends no text
        return SmsProvider()
    return TestBoxProvider(inner, target)


def available(request=None) -> bool:
    """The board switched the feature on (the provider may still be unset)."""
    from core import features

    return features.enabled("sms", request)


def can_send() -> bool:
    return provider().available


def read_incoming(since: datetime.datetime) -> list[Incoming]:
    """Texts sent to the portal's number, read from Twilio itself (pull only)."""
    from core import credentials

    if (credentials.get("SMS_PROVIDER") or settings.SMS_PROVIDER) != "twilio":
        return []
    service = TwilioProvider()
    return service.incoming(since) if service.available else []


def answers(number: str) -> bool:
    """Whether this system answers texts from ``number``: a test system only its test phone."""
    from comms import testmail
    from core import environment

    if testmail.active():
        return testmail.sms_target(number) == number
    target = environment.sms_target()
    return target is None or target == number


def drop_sample_reply() -> None:
    """Take Twilio's sample auto-reply off the portal's number, when Twilio is in use."""
    from core import credentials

    if (credentials.get("SMS_PROVIDER") or settings.SMS_PROVIDER) == "twilio":
        TwilioProvider().drop_sample_reply()


def setup_need():
    """What the board or a sysadmin still sets before texts can go out, with
    its link (core.needs), or None when the Twilio details are all there (a
    test system without a test phone sends nothing either)."""
    from core import credentials
    from core.needs import Need

    chosen = (credentials.get("SMS_PROVIDER") or settings.SMS_PROVIDER) == "twilio"
    if chosen and TwilioProvider().available:
        return None
    return Need(
        "Texts can go out once the Twilio account, token and sending number are saved and in use.",
        "keys_service",
        args=("sms",),
    )


# --- Numbers -------------------------------------------------------------------------


def normalize_number(raw: str) -> str:
    """US/Canada mobile numbers to +1XXXXXXXXXX; other countries in +E.164
    (core/phones.py, the same rules as every phone field)."""
    from core import phones

    try:
        number = phones.normalize(raw, what="cell number")
    except phones.PhoneError as exc:
        raise ValidationError(str(exc)) from exc
    if not number:
        raise ValidationError(f"Enter a cell number, for example {phones.EXAMPLE}.")
    return number


def masked(number: str) -> str:
    return f"ending in {number[-4:]}" if number else ""


def _hash(user_id: int, number: str, code: str) -> str:
    return salted_hmac("comms.sms.verify", f"{user_id}:{number}:{code}").hexdigest()


def _audit(action, *, actor, request=None, metadata=None):
    from audit.services import record_event

    record_event(action, actor=actor, request=request, metadata=metadata or {})


# --- Opt-in --------------------------------------------------------------------------


def _require_may_choose(user) -> None:
    from community.services import _refuse_read_only
    from core import demo_mode, policy

    _refuse_read_only(user)
    policy.require(user, "sms.opt_in")
    # The setup steps call this from their own address, which demo mode's list
    # of refused pages doesn't cover (0.238.0 security review, EXP-001).
    demo_mode.refuse_switched(error=SmsError)
    _refuse_if_locked(user)


def _refuse_if_locked(user) -> None:
    """D58: text alerts stay as they were for a while after a recovery."""
    from accounts.recovery import refuse_if_locked

    refuse_if_locked(user, "text alerts", SmsError)


def _refusal_after_send(out: SmsProvider, result: SendResult) -> str:
    """Twilio accepts a text first and the phone company may refuse it a
    moment later: ask a few times, so the page never says a code is coming
    when it isn't. "" when nothing says it was refused."""
    if not result.ref:
        return ""
    for _ in range(DELIVERY_CHECKS):
        time.sleep(DELIVERY_WAIT_SECONDS)
        reason = out.refusal(result.ref)
        if reason is None:
            return ""
        if reason:
            return reason
    return ""


def start_verification(*, user, number: str, request=None) -> SmsVerification:
    """Text a 6-digit code to ``number`` for this login. Raises SmsError, and
    leaves no code waiting, when the text did not go out. The result's
    ``redirected`` says it went to a test phone instead (test systems)."""
    _require_may_choose(user)
    if not available(request):
        raise SmsError("Text messages are not switched on.")
    number = normalize_number(number)
    out = provider()
    if not out.available:
        raise SmsNotConfigured("Text messages are not set up yet. Please try again later.")
    code = f"{secrets.randbelow(10**6):06d}"
    now = timezone.now()
    hour_ago = now - timedelta(hours=1)
    recent = SmsVerification.objects.unscoped("sms: rate limit")
    with transaction.atomic():
        # Counted and noted one request at a time per login and per number, so
        # requests at once can't all pass the limit. Released before the send.
        lock("comms_sms_code_user", str(user.pk))
        lock("comms_sms_code_number", number)
        if (
            recent.filter(user=user, created_at__gte=hour_ago).count() >= MAX_CODES_PER_HOUR
            or recent.filter(number=number, created_at__gte=hour_ago).count() >= MAX_CODES_PER_HOUR
        ):
            raise SmsError("Too many codes were sent in the last hour. Please try again later.")
        # Any earlier code for this login stops working.
        SmsVerification.objects.unscoped("sms: supersede").filter(
            user=user, used_at__isnull=True
        ).update(used_at=now)
        verification = SmsVerification.objects.create(
            user=user,
            number=number,
            code_hash=_hash(user.pk, number, code),
            created_at=now,
            expires_at=now + CODE_TTL,
        )
    from comms import mailhold

    with mailhold.for_login(user):  # D173: judged by the login, its number not on file yet
        result = out.send(
            number,
            f"{settings.SITE_NAME}: your code is {code}. It expires in 10 minutes. Never share it. "
            f"If you didn't ask for it, ignore this text. {STOP_NOTE}",
        )
    reason = _refusal_after_send(out, result) if result.ok else result.reason
    if not result.ok or reason:
        # No code is on its way, so the page must not ask for one. The row
        # stays: it still counts toward the hourly limit.
        SmsVerification.objects.unscoped("sms: not sent").filter(pk=verification.pk).update(
            used_at=timezone.now()
        )
        if result.opted_out:
            reason = "opted_out"
        raise SmsError(REFUSED_WORDS.get(reason, REFUSED_WORDS[""]))
    _audit("sms.code_sent", actor=user, request=request)
    verification.redirected = result.redirected
    return verification


NOTE_KEY = "text_alerts_note"  # the answer shown in Text alerts on My profile


def sent_words(verification: SmsVerification) -> str:
    if getattr(verification, "redirected", False):
        return (
            "This is a test system, so the 6-digit code went to the test phone, not to the "
            "number you entered. Enter it below."
        )
    return "We sent a 6-digit code by text. Enter it below when it arrives."


def pending(user) -> SmsVerification | None:
    return (
        SmsVerification.objects.for_user(user)
        .filter(used_at__isnull=True, expires_at__gt=timezone.now(), attempts__lt=MAX_ATTEMPTS)
        .first()
    )


def forget_old_codes(now=None) -> int:
    """Codes are only for the hourly limit once used or expired: the rows,
    which hold the number typed, go after a day."""
    old = (now or timezone.now()) - timedelta(days=1)
    return SmsVerification.objects.unscoped("sms: old codes").filter(created_at__lt=old).delete()[0]


def confirm(*, user, code: str, request=None, urgent: bool = False) -> str:
    """Check the code; on success the number is saved. Urgent texts are on for
    a first number, or when the person asked for them here (``urgent``); a
    changed number keeps its switches (D-TEXT-CHOICES)."""
    from community import services as community

    _require_may_choose(user)
    code = re.sub(r"\D", "", code or "")
    with transaction.atomic():
        verification = (
            SmsVerification.objects.for_user(user)
            .select_for_update()
            .filter(used_at__isnull=True, expires_at__gt=timezone.now())
            .first()
        )
        if verification is None or verification.attempts >= MAX_ATTEMPTS:
            raise SmsError("That code has expired. Ask for a new one.")
        SmsVerification.objects.unscoped("sms: attempt").filter(pk=verification.pk).update(
            attempts=verification.attempts + 1
        )
        if len(code) != 6 or not constant_time_compare(
            verification.code_hash, _hash(user.pk, verification.number, code)
        ):
            ok = False
        else:
            ok = True
            SmsVerification.objects.unscoped("sms: used").filter(pk=verification.pk).update(
                used_at=timezone.now()
            )
            turned_on = community.set_sms_number(
                user=user, number=verification.number, urgent=urgent
            )
            _audit(
                "sms.opted_in" if turned_on else "sms.number_changed", actor=user, request=request
            )
    if not ok:
        raise SmsError("That code doesn't match. Check the text and try again.")
    return verification.number


# How long after a code to the sign-in phone was accepted the same number counts as
# confirmed for texts too (#667).
SIGNIN_NUMBER_FRESH = timedelta(hours=1)


def turn_on_with_signin_number(*, user, number: str, request=None) -> str:
    """Urgent texts to the number this login confirmed by text for its sign-in codes within the
    last hour: the box they checked is the consent, and no second code is asked. Returns
    the number, or "" when it is another number or was confirmed longer ago (then
    ``start_verification`` texts a code)."""
    from accounts import phone_signin
    from community import services as community

    _require_may_choose(user)
    if not available(request):
        raise SmsError("Text messages are not switched on.")
    number = normalize_number(number)
    with system_access("text alerts: the sign-in phone"):
        row = phone_signin.method_of(user)
        by_text = row is not None and phone_signin.last_code_was_a_text(row)
    since = timezone.now() - SIGNIN_NUMBER_FRESH
    if (
        row is None
        or row.number != number
        or row.last_verified_at is None
        or row.last_verified_at < since
        or not by_text  # a call proves the number rings, not that it gets texts
    ):
        return ""
    with transaction.atomic():
        # A code still waiting for a number typed before must not move the texts later.
        lock("comms_sms_code_user", str(user.pk))
        if _stopped_since(user, row.last_verified_at):
            return ""  # stopped in another tab: only a new code turns them on again (#756)
        SmsVerification.objects.unscoped("sms: no code needed").filter(
            user=user, used_at__isnull=True
        ).update(used_at=timezone.now())
        turned_on = community.set_sms_number(user=user, number=number, urgent=True)
        _audit(
            "sms.opted_in" if turned_on else "sms.number_changed",
            actor=user,
            request=request,
        )
    return number


def _stopped_since(user, when) -> bool:
    from audit.models import AuditEvent

    return AuditEvent.objects.filter(
        action="sms.opted_out", actor=user, occurred_at__gte=when
    ).exists()


def stop(*, user, request=None) -> None:
    from community import services as community

    _refuse_if_locked(user)
    with transaction.atomic():
        # In turn with a code being made (``start_verification``), so one asked for
        # before the stop never outlives it (#470).
        lock("comms_sms_code_user", str(user.pk))
        # A code still waiting (a changed number) must not turn texts back on.
        SmsVerification.objects.unscoped("sms: stopped").filter(
            user=user, used_at__isnull=True
        ).update(used_at=timezone.now())
        stopped = community.stop_sms(user=user)
        if stopped:
            _audit("sms.opted_out", actor=user, request=request, metadata={"by": "owner"})


# --- Urgent notices ------------------------------------------------------------------

LINK_CHOICES = {
    "home": ("Home page", "home"),
    "announcements": ("Announcements", "announcements"),
    "calendar": ("Calendar", "calendar"),
}


def link_path(choice: str) -> str:
    if choice.startswith("announcement:"):
        from comms.models import Announcement, Audience

        pk = choice.split(":", 1)[1]
        if (
            not (pk.isascii() and pk.isdigit())
            or not Announcement.objects.current()
            .filter(pk=int(pk), audience=Audience.MEMBERS)
            .exists()
        ):
            raise SmsError("Choose a page to link to.")
        return reverse("announcement_detail", args=[int(pk)])
    if choice not in LINK_CHOICES:
        raise SmsError("Choose a page to link to.")
    return reverse(LINK_CHOICES[choice][1])


def compose(message: str, path: str, invitation: str = "") -> str:
    """``invitation``: the reader's own "Reply for help from ..." (comms.sms_helper)."""
    return (
        f"{settings.SITE_NAME} urgent: {message} "
        f"Sign in to read more: {settings.PORTAL_BASE_URL}{path} {invitation}{STOP_NOTE}"
    )


def is_urgent(body: str) -> bool:
    """A text of an urgent notice (``notice_text``'s first words)."""
    return body.startswith(f"{settings.SITE_NAME} urgent:")


def check_message(message: str) -> str:
    message = " ".join((message or "").split())
    if not message:
        raise SmsError("Write the message.")
    if len(message) > MESSAGE_MAX:
        raise SmsError(f"Keep the message to {MESSAGE_MAX} characters.")
    # Guard against pasting personal details: no email addresses or amounts.
    if "@" in message or "$" in message:
        raise SmsError(
            "Texts can't include email addresses or amounts. Put details on the website."
        )
    return message


class SmsAlreadySent(SmsError):
    """The same urgent text went out a short while ago: ask before repeating it."""


SAME_TEXT_WITHIN = timedelta(hours=24)


def _refuse_repeat(message: str, path: str) -> None:
    """The same words and link again within a day: a resend, a second tab, or
    two board members at once (#687). In turn, so of two at once the second
    is asked."""
    lock("comms_sms_urgent", "send")
    last = (
        UrgentNotice.objects.filter(
            message__iexact=message,
            link_path=path,
            created_at__gte=timezone.now() - SAME_TEXT_WITHIN,
        )
        .exclude(finished_at__isnull=False, sent_count=0)  # it reached nobody: try again
        .order_by("-created_at")
        .first()
    )
    if last is not None:
        when = timezone.localtime(last.created_at)
        raise SmsAlreadySent(
            f"This same text was already sent on {when:%B} {when.day} at "
            f"{when.strftime('%I:%M %p').lstrip('0')}. To text everyone again, check "
            '"Send it again" and send.'
        )


def send_urgent_notice(
    *, actor, message: str, link: str, again: bool = False, request=None
) -> UrgentNotice:
    """Queue an urgent text to everyone who opted in (board only). ``again``:
    the person was told the same text went out already and wants it repeated."""
    from community.services import sms_recipients
    from core import policy

    policy.require(actor, "sms.send_urgent")
    if not available(request):
        raise SmsError("Text messages are not switched on.")
    if not can_send():
        raise SmsNotConfigured("Text messages are not set up yet (no provider).")
    message = check_message(message)
    path = link_path(link)
    recipients = len(sms_recipients())
    if not recipients:
        raise SmsError("Nobody has opted in to text messages yet.")
    with transaction.atomic():
        if not again:
            _refuse_repeat(message, path)
        notice = UrgentNotice.objects.create(
            message=message, link_path=path, sent_by=actor, recipients=recipients
        )
        _audit(
            "sms.urgent_queued",
            actor=actor,
            request=request,
            metadata={"notice_id": notice.pk, "recipients": recipients},
        )
        from comms.tasks import send_urgent_sms

        notice_id = notice.pk
        transaction.on_commit(lambda: send_urgent_sms.defer(notice_id=notice_id))
    return notice


def link_withdrawn(path: str) -> bool:
    """Whether the text links to an announcement taken down since. One that was only corrected
    still opens and names its correction, so an urgent text about it goes."""
    from django.urls import Resolver404, resolve

    from comms.models import Announcement

    try:
        match = resolve(path)
    except Resolver404:
        return False
    return (
        match.url_name == "announcement_detail"
        and not Announcement.objects.not_taken_down().filter(pk=match.kwargs["pk"]).exists()
    )


def invitation_for(number: str) -> str:
    from comms import sms_helper

    try:
        return sms_helper.invitation(number)
    except Exception as exc:  # the notice goes without it
        logger.warning("sms.no_invitation", extra={"exc_type": type(exc).__name__})
        return ""


def deliver_urgent_notice(notice_id: int) -> dict[str, int]:
    """Worker: text the notice to everyone opted in now. Counts only."""
    from community.services import sms_recipients, stop_sms

    notice = UrgentNotice.objects.get(pk=notice_id)
    counts = {"sent": 0, "failed": 0, "opted_out": 0}
    if notice.finished_at is not None:
        return counts
    out = provider()
    # Its announcement was taken down before the texts went out: nobody gets it.
    numbers = [] if link_withdrawn(notice.link_path) else sms_recipients()
    for number in numbers:
        body = compose(notice.message, notice.link_path, invitation_for(number))
        try:
            result = out.send(number, body)
        except SmsNotConfigured:
            result = SendResult(ok=False)
        if result.ok:
            counts["sent"] += 1
        else:
            counts["failed"] += 1
            if result.opted_out:
                counts["opted_out"] += stop_sms(number=number)
    UrgentNotice.objects.filter(pk=notice.pk).update(
        sent_count=counts["sent"], failed_count=counts["failed"], finished_at=timezone.now()
    )
    _audit(
        "sms.urgent_delivered",
        actor=None,
        metadata={"notice_id": notice.pk, **counts},
    )
    return counts
