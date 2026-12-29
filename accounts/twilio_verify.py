"""Twilio Verify and Lookup for owner phone sign-in codes (D164).

Only three calls, all on Twilio's own hosts, with a timeout, https only and
redirects refused (urllib would carry the Basic credentials to another host):

* ``POST /v2/Services/{sid}/Verifications`` (``To``, ``Channel`` sms or call):
  Twilio makes a one-time code and texts or reads it to the number;
* ``POST /v2/Services/{sid}/VerificationCheck`` (``To``, ``Code``): Twilio
  says whether the code is right (``status`` approved). The portal never
  sees or stores a code it did not receive from the person;
* ``GET lookups /v2/PhoneNumbers/{number}`` with ``line_type_intelligence``,
  ``sim_swap`` and ``reassigned_number``: the number is refused when Twilio
  reports it as VoIP, a SIM change in its recent period, or a number given
  to someone else since it was last verified. A check that gives no answer
  (an error code inside its field or a missing field) refuses the code: the
  checks fail closed (Aikido #1, owner 2026-12-16). One exception (D164
  addendum, owner 2026-12-22): the SIM change and reassigned number checks
  are skipped while Twilio says this account is not approved for them
  (error 60606, "Lookup Package is Not Enabled"), and used again by
  themselves once Twilio approves them. The line type check is never
  skipped. The Keys and connections test says which checks answer and which
  are off.

Keys come only from Keys and connections (``core.credentials.get``; the
service ``twilio_verify``: Account SID, auth token, Verify Service SID); there
is no ``.env`` fallback. Logs carry an HTTP status and Twilio's error code,
never a number, a code or a key.

Test mode off production (D132 and the owner's rule): unless this is the
live portal (``ENVIRONMENT=production`` and ``DEPLOYMENT_STAGE=production``),
every code goes to the test phone (``TEST_SMS_NUMBER``) instead of the
number on file, and with none set nothing is sent. Tests replace
``provider()`` with a fake; no test touches the network.
"""

from __future__ import annotations

import base64
import contextlib
import http.client
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from contextvars import ContextVar
from dataclasses import dataclass

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from core.outbound import http_request

logger = logging.getLogger(__name__)

VERIFY_BASE = "https://verify.twilio.com"
LOOKUP_BASE = "https://lookups.twilio.com"
TIMEOUT_SECONDS = 10
SMS, CALL = "sms", "call"
CHANNELS = (SMS, CALL)
VOIP_TYPES = frozenset({"nonFixedVoip", "fixedVoip"})
# The line types Lookup names (Twilio Line Type Intelligence). An answer
# without one of them is no answer (0.118, Aikido PR comment): "unknown" or
# a missing type refuses like a check that did not answer.
LINE_TYPES = frozenset(
    {
        "landline",
        "mobile",
        "fixedVoip",
        "nonFixedVoip",
        "personal",
        "tollFree",
        "premium",
        "sharedCost",
        "uan",
        "voicemail",
        "pager",
    }
)


class VerifyError(Exception):
    """A send or check could not be made; ``code`` is a short word for the
    audit and the page, never a value."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


# Twilio's error 60606, "Lookup Package is Not Enabled": the account is not
# approved for that package (https://www.twilio.com/docs/api/errors/60606).
# Any other error code (a carrier that did not answer, incomplete data, a
# passing fault) is no answer and still refuses.
NOT_ENABLED = 60606
# The checks that may be off while Twilio has not approved them (D164
# addendum, owner 2026-12-22). The line type check is never optional.
OPTIONAL_PACKAGES = ("sim_swap", "reassigned_number")


@dataclass(frozen=True)
class LineCheck:
    ok: bool
    code: str = "ok"  # ok, voip, sim_swap, reassigned, invalid, unavailable, checks_missing
    landline: bool = False  # texts cannot reach it: voice calls only
    off: tuple[str, ...] = ()  # checks skipped: not approved for this Twilio account


class Provider:
    """No phone codes (the keys are not set)."""

    name = "none"
    available = False

    def start(self, to: str, channel: str) -> None:
        raise VerifyError("not_configured")

    def check(self, to: str, code: str) -> bool:
        raise VerifyError("not_configured")

    def lookup(self, number: str, *, last_verified=None) -> LineCheck:
        return LineCheck(False, "unavailable")

    def check_service(self) -> bool:
        return False


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def live_portal() -> bool:
    from core import environment

    return environment.is_production() and settings.DEPLOYMENT_STAGE == "production"


_FOR_USER: ContextVar = ContextVar("verify_for_user", default=None)


@contextlib.contextmanager
def for_user(user):
    """The login a code is for, so a test system can send it to a tester's
    own phone (owner 2026-12-02, as D163 does for email and texts)."""
    token = _FOR_USER.set(user)
    try:
        yield
    finally:
        _FOR_USER.reset(token)


def _is_tester(user) -> bool:
    if user is None or not getattr(user, "pk", None):
        return False
    try:
        from comms import testmail

        return testmail.active() and user.pk in testmail.tester_user_ids()
    except Exception:  # a missing Testers table never sends to a real person
        return False


def target(number: str) -> str:
    """Where a code for ``number`` really goes: the number itself on the live
    portal; on a test system the number a person on the Testers list typed
    for their own login (D163); else the test phone, else "" (nothing is
    sent)."""
    if live_portal():
        return number
    if _is_tester(_FOR_USER.get()):
        return number
    from comms import testphone

    return testphone.number()


class TwilioVerify(Provider):
    name = "twilio"

    def __init__(self):
        from core import credentials

        self.account = credentials.get("TWILIO_VERIFY_ACCOUNT_SID") or ""
        self.token = credentials.get("TWILIO_VERIFY_AUTH_TOKEN") or ""
        self.service = credentials.get("TWILIO_VERIFY_SERVICE_SID") or ""
        self.available = bool(self.account and self.token and self.service)

    # -- HTTP ------------------------------------------------------------------------------

    def _request(self, url: str, data: dict | None = None) -> tuple[int, dict]:
        if not url.startswith("https://"):
            raise VerifyError("not_https")
        body = urllib.parse.urlencode(data).encode() if data is not None else None
        auth = base64.b64encode(f"{self.account}:{self.token}".encode()).decode()
        headers = {"Authorization": f"Basic {auth}"}
        if body is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        request = http_request(
            url, data=body, method="POST" if body is not None else "GET", headers=headers
        )
        opener = urllib.request.build_opener(_NoRedirect)
        try:
            with opener.open(request, timeout=TIMEOUT_SECONDS) as response:  # nosec B310
                raw = response.read(65536)
                status = response.status
        except urllib.error.HTTPError as exc:
            code = None
            with contextlib.suppress(ValueError, AttributeError, OSError):
                code = json.loads(exc.read(4096) or b"{}").get("code")
            logger.warning("phone_signin.twilio_refused", extra={"status": exc.code, "code": code})
            return exc.code, {"code": code}
        except (OSError, http.client.HTTPException) as exc:
            logger.warning(
                "phone_signin.twilio_unreachable", extra={"exc_type": type(exc).__name__}
            )
            raise VerifyError("unreachable") from None
        try:
            return status, json.loads(raw or b"{}")
        except ValueError:
            return status, {}

    def _service_url(self, path: str = "") -> str:
        sid = urllib.parse.quote(self.service, safe="")
        return f"{VERIFY_BASE}/v2/Services/{sid}{path}"

    # -- Calls -----------------------------------------------------------------------------

    def start(self, to: str, channel: str) -> None:
        if not self.available:
            raise VerifyError("not_configured")
        if channel not in CHANNELS:
            raise VerifyError("channel")
        real = target(to)
        if not real:
            raise VerifyError("test_number_missing")
        from comms import mailhold

        if live_portal() and mailhold.holds_code(_FOR_USER.get()):
            raise VerifyError(mailhold.CODE_HELD)  # D173: the pre-launch message hold
        status, _data = self._request(
            self._service_url("/Verifications"), {"To": real, "Channel": channel}
        )
        if not 200 <= status < 300:
            raise VerifyError("refused")

    def check(self, to: str, code: str) -> bool:
        if not self.available:
            raise VerifyError("not_configured")
        real = target(to)
        if not real:
            raise VerifyError("test_number_missing")
        status, data = self._request(
            self._service_url("/VerificationCheck"), {"To": real, "Code": code}
        )
        if status == 404:  # no pending verification (expired, used, or too many tries)
            return False
        if not 200 <= status < 300:
            raise VerifyError("refused")
        return data.get("status") == "approved" and data.get("valid") is not False

    def lookup(self, number: str, *, last_verified=None) -> LineCheck:
        if not self.available:
            return LineCheck(False, "unavailable")
        real = target(number)
        if not real:
            return LineCheck(False, "test_number_missing")
        fields = ["line_type_intelligence", "sim_swap"]
        params = {}
        if last_verified is not None:
            fields.append("reassigned_number")
            params["LastVerifiedDate"] = last_verified.strftime("%Y%m%d")
        status, data, off = self._lookup_each(real, fields, params)
        if status is None:  # BUG-003: unreachable is a refusal, not a 500
            return LineCheck(False, data or "unreachable")
        if 200 <= status < 300:
            check = read_lookup(data, reassigned_asked=last_verified is not None, off=off)
            if check.off:
                logger.info("phone_signin.lookup_checks_off", extra={"checks": list(check.off)})
            return check
        # Any other refusal of the whole request: no code (Aikido #1).
        return LineCheck(False, "checks_missing" if status in (400, 403) else "unavailable")

    def _lookup_each(self, number: str, fields: list[str], params: dict):
        """(HTTP status, answer, checks off) for a Lookup of ``fields``.

        Twilio may refuse the whole request with error 60606 when one package
        is not approved for the account, without saying which. Then each
        optional check is asked again on its own beside the line type, and
        only one whose own request still says 60606 is counted as off (D164
        addendum; stand-in review SIR-501: an approved check is never
        skipped because another one is not approved). Any other answer to a
        check asked alone (unreachable, another refusal) is returned as is,
        so it refuses."""
        from django.core.cache import cache

        # Twilio refused such a request a moment ago: it isn't asked again (one
        # call fewer while the person's row is locked, #444). Each check is
        # still asked on its own, so one approved since then is used at once.
        # The end is kept in the value: reading an expired row deletes it, and it would
        # stay locked for everyone during the calls below (0.167.0 review BUG-001).
        if (cache.get(WHOLE_REFUSED_KEY) or 0) <= time.time():
            status, data = self._lookup(number, fields, params)
            if not _package_refused(status, data):
                return status, data, ()
            # After the caller's transaction: the cache is a database table, and its
            # row would stay locked for everyone during the calls below (SIR-5102).
            transaction.on_commit(
                lambda key=WHOLE_REFUSED_KEY: cache.set(
                    key, time.time() + WHOLE_REFUSED_SECONDS, timeout=None
                )
            )
        optional = [key for key in fields if key in OPTIONAL_PACKAGES]
        merged: dict = {}
        off: list[str] = []
        for key in optional:
            extra = params if key == "reassigned_number" else {}
            status, data = self._lookup(number, ["line_type_intelligence", key], extra)
            if _package_refused(status, data):
                off.append(key)
                continue
            if status is None or not 200 <= status < 300:
                return status, data, tuple(off)
            # Twilio lists the packages not asked for as null: take only the
            # answers given, so one check's nulls never erase another's.
            merged.update(_given(data))
        if "line_type_intelligence" not in merged:
            status, data = self._lookup(number, ["line_type_intelligence"], {})
            if status is None or not 200 <= status < 300:
                return status, data, tuple(off)
            merged.update(_given(data))
        return 200, merged, tuple(off)

    def _lookup(self, number: str, fields: list[str], params: dict):
        """(HTTP status, answer) for one Lookup; (None, error code) when
        Twilio could not be reached."""
        query = urllib.parse.urlencode({"Fields": ",".join(fields), **params})
        url = f"{LOOKUP_BASE}/v2/PhoneNumbers/{urllib.parse.quote(number, safe='')}?{query}"
        try:
            return self._request(url)
        except VerifyError as exc:
            return None, exc.code or "unreachable"

    def lookup_checks(self) -> dict[str, str] | None:
        """The Keys and connections test: for each line check (line type,
        SIM change, reassigned number) whether it ``ANSWERS``, is ``OFF``
        (Twilio has not approved it for this account, so codes skip it) or
        gives ``NO_ANSWER`` (codes are refused). Asked about the test phone;
        None when no test phone is set (no real person's number is ever used
        for this)."""
        from comms import testphone

        number = testphone.number()
        if not self.available or not number:
            return None
        params = {"LastVerifiedDate": timezone.localdate().strftime("%Y%m%d")}
        status, data, off = self._lookup_each(number, list(PACKAGES), params)
        if status is None or not 200 <= status < 300:
            return dict.fromkeys(PACKAGES, NO_ANSWER)
        return {key: OFF if key in off else _state(data.get(key), key) for key in PACKAGES}

    def check_service(self) -> bool:
        """The Keys and connections test: Twilio accepts the keys and knows
        the Verify Service. Nothing is sent."""
        if not self.available:
            return False
        status, data = self._request(self._service_url())
        return 200 <= status < 300 and str(data.get("sid") or "").startswith("VA")


# Lookup's packages, in the words Keys and connections uses.
PACKAGES = {
    "line_type_intelligence": "Line type (internet phone numbers)",
    "sim_swap": "Recent SIM card change",
    "reassigned_number": "Number given to someone else",
}


ANSWERS, OFF, NO_ANSWER = "answers", "off", "no_answer"

# Twilio's documented answers. "no_data_available": it holds no disconnect
# data for the number, so it can never say more; the number is not refused
# for it, or its owner could never get a code.
# https://www.twilio.com/docs/lookup/v2-api/reassigned-number
REASSIGNED_ANSWERS = ("yes", "no", "no_data_available")


def _answered(field, key: str = "") -> bool:
    if not (isinstance(field, dict) and field and not field.get("error_code")):
        return False
    if key == "reassigned_number":
        # A blank or unknown answer is no answer (CodeRabbit sweep).
        return field.get("is_number_reassigned") in REASSIGNED_ANSWERS
    return key != "line_type_intelligence" or field.get("type") in LINE_TYPES


def _error_code(field) -> int | None:
    if not isinstance(field, dict):
        return None
    try:
        return int(field.get("error_code"))
    except (TypeError, ValueError):
        return None


def _not_enabled(field, key: str) -> bool:
    """Twilio says this account is not approved for an optional package
    (error 60606 in its field). Only these may be skipped."""
    return key in OPTIONAL_PACKAGES and _error_code(field) == NOT_ENABLED


def _state(field, key: str) -> str:
    if _answered(field, key):
        return ANSWERS
    return OFF if _not_enabled(field, key) else NO_ANSWER


def _given(data: dict) -> dict:
    return {name: value for name, value in data.items() if value is not None}


# Remembered for a few minutes: Twilio refuses a Lookup of every check together.
WHOLE_REFUSED_KEY = "twilio_lookup_whole_refused"
WHOLE_REFUSED_SECONDS = 300


def _package_refused(status, data) -> bool:
    """Twilio refused the whole Lookup because a package is not approved
    for this account (HTTP 400 or 403 with error 60606)."""
    if status not in (400, 403) or not isinstance(data, dict):
        return False
    try:
        return int(data.get("code")) == NOT_ENABLED  # Twilio's error body: {"code": ...}
    except (TypeError, ValueError):
        return False


def read_lookup(data: dict, *, reassigned_asked: bool = False, off=()) -> LineCheck:
    """Lookup's answer as a refusal or a pass (pure, for tests). A check
    that did not answer refuses (fail closed, Aikido #1), except a SIM change
    or reassigned number check Twilio has not approved for this account
    (error 60606), which is skipped and named in ``off`` (D164 addendum,
    owner 2026-12-22). ``off`` also names checks already known to be off
    (Twilio refused the whole request for them)."""
    skipped = [key for key in OPTIONAL_PACKAGES if key in off]
    if data.get("valid") is False:
        return LineCheck(False, "invalid")
    line = data.get("line_type_intelligence")
    if not _answered(line, "line_type_intelligence"):
        return LineCheck(False, "checks_missing")
    kind = line.get("type")
    if kind in VOIP_TYPES:
        return LineCheck(False, "voip")
    if "sim_swap" not in skipped:
        swap = data.get("sim_swap")
        if _answered(swap):
            if (swap.get("last_sim_swap") or {}).get("swapped_in_period") is True:
                return LineCheck(False, "sim_swap")
        elif _not_enabled(swap, "sim_swap"):
            skipped.append("sim_swap")
        elif kind != "landline":
            # A landline has no SIM card: nothing to change, nothing to check.
            return LineCheck(False, "checks_missing")
    if reassigned_asked and "reassigned_number" not in skipped:
        reassigned = data.get("reassigned_number")
        if _answered(reassigned, "reassigned_number"):
            if reassigned.get("is_number_reassigned") == "yes":
                return LineCheck(False, "reassigned")
        elif _not_enabled(reassigned, "reassigned_number"):
            skipped.append("reassigned_number")
        else:
            return LineCheck(False, "checks_missing")
    if not reassigned_asked and "reassigned_number" in skipped:
        skipped.remove("reassigned_number")
    order = [key for key in OPTIONAL_PACKAGES if key in skipped]
    return LineCheck(True, "ok", landline=kind == "landline", off=tuple(order))


def provider() -> Provider:
    found = TwilioVerify()
    return found if found.available else Provider()
