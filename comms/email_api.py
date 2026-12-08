"""The email relays with an HTTP API (0.87.0): SMTP2Go (0.43.0) and Brevo.

``EMAIL_PROVIDER`` names one sending method: ``smtp`` (the SMTP server on
Keys and connections), ``smtp2go`` or ``brevo``. The two API providers work
the same way for the rest of the portal, so the callers (core.email,
comms.delivery, the health checks, the set-up wizard) ask this module
which one is chosen instead of naming a provider:

* each provider module (comms/smtp2go.py, comms/brevo.py) has ``PROVIDER``,
  ``LABEL``, ``FAILURE_WORDS``, ``config()``, ``selected()``,
  ``check_key()``, ``search_activity(start, end, continue_token=, now=)``
  and a Django backend; its errors subclass :class:`EmailApiError`;
* their delivery events are the same :class:`Event`.

Switching provider never loses reports already on their way: the previous
provider's reports are still read for :data:`TAIL_DAYS` after the last
message the portal sent through it, as long as its key is still saved
(comms.delivery.pull).
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass

PROVIDERS = ("smtp2go", "brevo")
TAIL_DAYS = 7

DELIVERED, HARD, SOFT, SPAM, UNSUB = "delivered", "hard", "soft", "spam", "unsub"


class EmailApiError(Exception):
    """A request to an email API that did not work: a short code and the HTTP
    status (0 = none). Never carries the key, a body or an address."""

    code: str = ""
    status: int = 0
    FAILURE_WORDS: dict = {}
    TRANSIENT: frozenset = frozenset({"rate_limited", "server", "network"})
    NAME = "the email provider"

    def __init__(self, code: str, status: int = 0):
        super().__init__(f"{self.NAME} request failed ({code}, HTTP {status})")
        self.code = code
        self.status = status

    @property
    def transient(self) -> bool:
        return self.code in self.TRANSIENT

    @property
    def words(self) -> str:
        return self.FAILURE_WORDS.get(self.code, f"the request to {self.NAME} failed")


@dataclass(frozen=True)
class Event:
    email_id: str  # the provider's id of the message
    kind: str  # delivered / hard / soft / spam / unsub
    recipient: str  # hashed by the caller at once; never stored or logged
    at: datetime.datetime
    status: str  # e.g. "5.1.1" (from the SMTP answer; the answer itself is not kept)

    def __repr__(self) -> str:  # never the address
        return f"Event({self.email_id!r}, {self.kind!r}, {self.at.isoformat()})"


def module(name: str):
    """The provider module for ``name`` (``smtp2go`` / ``brevo``), else None."""
    if name == "smtp2go":
        from comms import smtp2go

        return smtp2go
    if name == "brevo":
        from comms import brevo

        return brevo
    return None


def chosen_name() -> str:
    """The EMAIL_PROVIDER value as saved (smtp, smtp2go, brevo)."""
    from core import credentials

    return (credentials.get("EMAIL_PROVIDER") or "smtp").strip().lower()


def selected():
    """The chosen API provider's module, or None (plain SMTP)."""
    return module(chosen_name())


def is_api(provider: str) -> bool:
    return provider in PROVIDERS


def label(provider: str) -> str:
    mod = module(provider)
    return mod.LABEL if mod is not None else "the SMTP server"
