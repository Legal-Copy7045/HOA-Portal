"""The email relays with an HTTP API (0.87.0): SMTP2Go (0.43.0) and Amazon SES.

``EMAIL_PROVIDER`` names one sending method: ``smtp`` (the SMTP server on
Keys and connections), ``smtp2go`` or ``ses``. The two API providers work
the same way for the rest of the portal, so the callers (core.email,
comms.delivery, the health checks, the set-up wizard) ask this module
which one is chosen instead of naming a provider:

* each provider module (comms/smtp2go.py, comms/ses.py) has ``PROVIDER``,
  ``LABEL``, ``FAILURE_WORDS``, ``config()``, ``selected()``,
  ``check_key()``, ``provider_label()`` and a Django backend; its errors
  subclass :class:`EmailApiError`. Reports come either from a time-window
  search (SMTP2Go: ``search_activity``) or a queue (SES: ``receive``,
  ``parse_report``, ``delete``);
* their delivery events are the same :class:`Event`.

Switching provider never loses reports already on their way: the previous
provider's reports are still read for :data:`TAIL_DAYS` after the last
message the portal sent through it, as long as its key is still saved
(comms.delivery.pull).
"""

from __future__ import annotations

import datetime
import urllib.error
from dataclasses import dataclass

PROVIDERS = ("smtp2go", "ses")
TAIL_DAYS = 7

DELIVERED, HARD, SOFT, SPAM, UNSUB = "delivered", "hard", "soft", "spam", "unsub"
# SES refused the whole message (never a bounce of anyone's address).
REJECTED = "rejected"


class EmailApiError(Exception):
    """A request to an email API that did not work: a short code and the HTTP
    status (0 = none). Never carries the key, a body or an address."""

    code: str = ""
    status: int = 0
    FAILURE_WORDS: dict = {}
    TRANSIENT: frozenset = frozenset({"rate_limited", "server", "network"})
    # The provider may have taken the message although no good answer came.
    UNCLEAR: frozenset = frozenset({"server", "network", "protocol"})
    NAME = "the email provider"

    def __init__(self, code: str, status: int = 0, *, unsent: bool = False):
        super().__init__(f"{self.NAME} request failed ({code}, HTTP {status})")
        self.code = code
        self.status = status
        self.unsent = unsent  # the request never reached the provider

    @property
    def nothing_went(self) -> bool:
        """Certain that the provider did not take the message."""
        return self.unsent or self.code not in self.UNCLEAR

    @property
    def transient(self) -> bool:
        return self.code in self.TRANSIENT

    @property
    def words(self) -> str:
        return self.FAILURE_WORDS.get(self.code, f"the request to {self.NAME} failed")


@dataclass(frozen=True)
class Event:
    email_id: str  # the provider's id of the message
    kind: str  # delivered / hard / soft / spam / unsub / rejected
    recipient: str  # hashed by the caller at once; never stored or logged
    at: datetime.datetime
    status: str  # e.g. "5.1.1" (from the SMTP answer; the answer itself is not kept)

    def __repr__(self) -> str:  # never the address
        return f"Event({self.email_id!r}, {self.kind!r}, {self.at.isoformat()})"


def never_sent(exc: BaseException) -> bool:
    """Whether a request failed before it was handed over: urllib wraps what
    goes wrong while connecting and sending in URLError, and raises what goes
    wrong while waiting for the answer as it is."""
    return isinstance(exc, urllib.error.URLError) and not isinstance(exc, urllib.error.HTTPError)


def module(name: str):
    """The provider module for ``name`` (``smtp2go`` / ``ses``), else None."""
    if name == "smtp2go":
        from comms import smtp2go

        return smtp2go
    if name == "ses":
        from comms import ses

        return ses
    return None


def chosen_name() -> str:
    """The EMAIL_PROVIDER value as saved (smtp, smtp2go, ses)."""
    from core import credentials

    return (credentials.get("EMAIL_PROVIDER") or "smtp").strip().lower()


def selected():
    """The chosen API provider's module, or None (plain SMTP)."""
    return module(chosen_name())


def failure_note(code: str, exc: Exception) -> str:
    """The code to keep for System administration: with the service's name in
    front when it was not the chosen one (the backup, comms.email_backup)."""
    by = getattr(exc, "PROVIDER", "")
    return f"{by}:{code}" if by and by != chosen_name() else code


def failure_words(noted: str) -> str:
    """What a kept code means, in the words of the service named in front of
    it, else the chosen one; "" for an SMTP server's own error."""
    by, _, code = noted.rpartition(":")
    mod = module(by) if by else selected()
    return mod.FAILURE_WORDS.get(code, "") if mod is not None else ""


def is_api(provider: str) -> bool:
    return provider in PROVIDERS


def label(provider: str) -> str:
    mod = module(provider)
    return mod.LABEL if mod is not None else "the SMTP server"
