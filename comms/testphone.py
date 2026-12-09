"""The catch-all test phone (owner 2026-12-08, b085: "yes, add it to the
Testers page in 85").

Off the live portal, texts and sign-in codes that no tester should get go to
one test phone (D132 test box, D163 test systems). It used to be the server's
``TEST_SMS_NUMBER`` only; a sysadmin now sets it on Server tasks -> Testers
(``testers.manage``; since the 0.86.0 release review, C2, saving it needs a
fresh passkey or authenticator check and the board is told: sign-in codes
go to it). The portal's value wins and
``TEST_SMS_NUMBER`` stays the fallback, as Keys and connections do for keys
(D93).

* Never read on the live portal (``number()`` returns "" there, whatever the
  database or ``.env`` hold), and the page is 404 there (``testmail.active``).
* Kept per environment (``comms.TestPhone.environment``), so a copy of
  another server's database never brings its number; the test box carries
  its own through a refresh (``core.testcopy_credentials``), and a backup of
  the same server brings its own row back.
* Checked to E.164; shown only as "ends 1234"; audited by setting name only,
  never the number.
"""

from __future__ import annotations

from django.conf import settings

SETTING = "test_phone"
PORTAL, SERVER = "portal", "server"


class TestPhoneError(Exception):
    """Shown to the sysadmin as is (never contains a number)."""

    __test__ = False


def _live() -> bool:
    from core import environment

    return environment.is_production() and settings.DEPLOYMENT_STAGE == "production"


def _env() -> str:
    from core import environment

    return environment.current()


def _row():
    from comms.models import TestPhone

    return TestPhone.objects.filter(environment=_env()).first()


def portal_number() -> str:
    if _live():
        return ""
    row = _row()
    return row.number if row else ""


def server_number() -> str:
    if _live():
        return ""
    return (getattr(settings, "TEST_SMS_NUMBER", "") or "").strip()


def number() -> str:
    """The test phone in effect here: the portal's, else the server's, else
    "" (no text is sent). Always "" on the live portal."""
    return portal_number() or server_number()


def source() -> str:
    """Which one is in effect: ``PORTAL``, ``SERVER`` or ""."""
    if portal_number():
        return PORTAL
    return SERVER if server_number() else ""


def ends(value: str) -> str:
    digits = "".join(ch for ch in (value or "") if ch.isdigit())
    return digits[-4:]


def status() -> dict:
    """For the Testers page and System status: never the number itself."""
    value = number()
    return {"set": bool(value), "ends": ends(value), "source": source()}


def _refuse(actor, request) -> None:
    from comms import testmail

    try:
        testmail._refuse(actor, request)
    except testmail.TesterError as exc:
        raise TestPhoneError(str(exc)) from None


def _audit(action: str, actor, request) -> None:
    from audit.services import record_event

    record_event(action, actor=actor, request=request, metadata={"setting": SETTING})


def save(*, actor, request, raw: str) -> str:
    """Set the portal's test phone (E.164). Returns the last four digits."""
    from comms.models import TestPhone
    from comms.sms import normalize_number

    _refuse(actor, request)
    # Sign-in codes go to this number off the live portal (release review C2):
    # a fresh second factor, and the board is told.
    from core import fresh_mfa

    fresh_mfa.require(request, error=TestPhoneError)
    try:
        value = normalize_number(raw or "")
    except Exception:
        value = ""
    if not value or not value.startswith("+") or not value[1:].isdigit():
        raise TestPhoneError("Enter a cell number like 610-555-0123 (or +44 for another country).")
    TestPhone.objects.update_or_create(
        environment=_env(), defaults={"number": value, "set_by": actor}
    )
    _audit("testers.test_phone_set", actor, request)
    from django.db import transaction

    from community.tasks import notify_board

    transaction.on_commit(lambda: notify_board.defer(kind="test_phone_changed"))
    return ends(value)


def clear(*, actor, request) -> None:
    """Remove the portal's test phone: the server's fallback (if any) applies."""
    from comms.models import TestPhone

    _refuse(actor, request)
    deleted, _ = TestPhone.objects.filter(environment=_env()).delete()
    if deleted:
        _audit("testers.test_phone_cleared", actor, request)


# --- Across a refresh of the test box (core.testcopy_credentials) ------------------------


def for_transfer() -> str:
    """This server's own portal value, to carry through a refresh."""
    return portal_number()


def restore(value: str) -> bool:
    """Put the carried value back after the copy is loaded (the copy has
    none: the masker drops the table)."""
    from comms.models import TestPhone

    value = (value or "").strip()
    if not value or _live():
        return False
    TestPhone.objects.update_or_create(environment=_env(), defaults={"number": value})
    return True
