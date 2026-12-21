"""Breached-password check against Have I Been Pwned (decision D3).

k-anonymity: only the first 5 hex characters of the password's SHA-1 leave
the server; the comparison happens here. Fail-open: if the API cannot be
reached, the password is accepted (other validators and mandatory MFA still
apply) and a warning without personal data is logged.
"""

from __future__ import annotations

import hashlib
import logging
import urllib.request

from django.conf import settings
from django.core.exceptions import ValidationError

from core.outbound import http_request

logger = logging.getLogger(__name__)
API = "https://api.pwnedpasswords.com/range/"


def breach_count(password: str) -> int | None:
    """Times the password appears in known breaches; None if unknown."""
    digest = hashlib.sha1(password.encode(), usedforsecurity=False).hexdigest().upper()
    prefix, suffix = digest[:5], digest[5:]
    request = http_request(
        API + prefix, headers={"Add-Padding": "true", "User-Agent": "hoa-portal"}
    )
    try:
        with urllib.request.urlopen(  # nosec B310  # noqa: S310
            request, timeout=settings.PASSWORD_BREACH_CHECK_TIMEOUT
        ) as response:
            body = response.read().decode("ascii", errors="replace")
    except Exception:
        logger.warning("password.breach_check_unavailable")
        return None
    for line in body.splitlines():
        candidate, _, count = line.partition(":")
        if candidate.strip() == suffix:
            try:
                return int(count.strip())
            except ValueError:
                return 0
    return 0


class BreachedPasswordValidator:
    def validate(self, password: str, user=None) -> None:
        if not settings.PASSWORD_BREACH_CHECK:
            return
        count = breach_count(password)
        if count:
            raise ValidationError(
                "This password has appeared in a data breach and could be guessed. "
                "Please choose a different one.",
                code="password_breached",
            )

    def get_help_text(self) -> str:
        return "Your password must not appear in known data breaches."


class ComplexPasswordValidator:
    """A password has upper- and lower-case letters, a number and a symbol (owner
    2026-12-20: "If they are setting a password, it needs to be complex"). Applies
    whenever a password is set or changed; with the length, common and breached
    checks above. Passwords are optional: a passkey or an emailed code needs none."""

    KINDS = (
        (str.islower, "a lower-case letter"),
        (str.isupper, "a capital letter"),
        (str.isdigit, "a number"),
        (lambda c: not c.isalnum() and not c.isspace(), "a symbol such as ! or #"),
    )

    def validate(self, password, user=None):
        missing = [words for test, words in self.KINDS if not any(test(c) for c in password)]
        if missing:
            raise ValidationError(
                "Your password needs " + _words(missing) + ".",
                code="password_not_complex",
            )

    def get_help_text(self):
        return "Use capital and lower-case letters, a number and a symbol."


def _words(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]
