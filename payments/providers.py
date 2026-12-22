"""Which payment provider is set up, and whether its key may be used here
(decision D32-payments).

Mode safety:

* Test keys (``sk_test_``/``rk_test_``) are refused when
  ``DEPLOYMENT_STAGE=production``: otherwise anyone could "pay" a real
  account with Stripe's test cards.
* Live keys (``rk_live_``) take payments only when
  ``DEPLOYMENT_STAGE=production`` and live payments are allowed
  (:func:`live_allowed`). On the production portal one may be saved and
  tested before that, in initial setup mode too (D-LIVE-KEY-EARLY): it is
  *held*, so :func:`secret_key` refuses it and nothing can be charged; only
  the two reads of the key's own test may use it (:func:`key_for_test`).
* Every object fetched from Stripe must carry the same ``livemode`` (checked
  in payments.checkout).

* Only a restricted key (``rk_test_``/``rk_live_``) is accepted, with the
  rights in docs/runbook.md "Online payments (Stripe)" and no refund rights
  (D87): a full secret key (``sk_``) is refused everywhere, so a
  compromised server cannot refund, transfer or change payouts.

The key itself is never logged, shown or stored anywhere but the server's
environment.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.conf import settings


class PaymentsNotConfigured(RuntimeError):
    pass


@dataclass(frozen=True)
class Config:
    available: bool
    provider: str
    livemode: bool
    restricted: bool
    problem: str  # why it is not available (no secrets)
    # A live key that belongs here but waits for Allow live payments: saved,
    # never used for a payment (D-LIVE-KEY-EARLY). Never with ``available``.
    held: bool = False

    @property
    def mode_label(self) -> str:
        return "Live" if self.livemode else "Test mode"


FULL_KEY_REFUSED = (
    "STRIPE_SECRET_KEY is a full secret key (sk_...), which is refused. Only a restricted "
    'key (rk_...) with the rights in docs/runbook.md "Online payments (Stripe)" is '
    "accepted: create one in Stripe and enter it on Keys and connections."
)


HELD_WORDS = (
    "A live key is saved but not used: no payment can be taken until a sysadmin switches on "
    "Allow live payments (Keys and connections), which needs initial setup mode to have ended."
)
SERVER_BRAKE_WORDS = (
    "The server's own settings keep live payments off (PAYMENTS_LIVE_ALLOWED), so Allow live "
    "payments can't be switched on here until whoever manages the server removes that setting."
)
_ON = ("1", "true", "yes", "on")


def _server_switch() -> str:
    """PAYMENTS_LIVE_ALLOWED as the server's .env sets it: "on", "off", or ""
    when it isn't set there."""
    raw = str(getattr(settings, "PAYMENTS_LIVE_ALLOWED_ENV", "") or "").strip().lower()
    return "" if not raw else "on" if raw in _ON else "off"


def server_brake() -> bool:
    """Whether the server's .env keeps live payments off, whatever the portal says."""
    return _server_switch() == "off"


def waits_words() -> str:
    """The short form, for the key's test, its save and the board's email."""
    if server_brake():
        return f"No payment can be taken with it. {SERVER_BRAKE_WORDS}"
    return "No payment can be taken with it until Allow live payments is on."


def held_words() -> str:
    """Why a held key takes no payment, and what would change that."""
    if server_brake():
        return f"A live key is saved but not used: no payment can be taken. {SERVER_BRAKE_WORDS}"
    return HELD_WORDS


def config() -> Config:
    from core import credentials

    if credentials.get("PAYMENTS_PROVIDER") != "stripe":
        return Config(False, "none", False, False, "Online payments are not set up.")
    key = credentials.get("STRIPE_SECRET_KEY") or ""
    stage = getattr(settings, "DEPLOYMENT_STAGE", "local")
    restricted = key.startswith("rk_")
    if key.startswith(("sk_test_", "sk_live_")):
        return Config(False, "stripe", key.startswith("sk_live_"), False, FULL_KEY_REFUSED)
    from core import environment

    if key.startswith(("sk_live_", "rk_live_")) and environment.stripe_live_refused():
        # The test box (D132): never a live key, whatever the stage says.
        return Config(False, "stripe", True, restricted, environment.LIVE_STRIPE_REFUSED)
    if key.startswith(("sk_test_", "rk_test_")):
        if stage == "production" and not environment.is_test():
            return Config(
                False, "stripe", False, restricted, "Test keys are refused in production."
            )
        return Config(True, "stripe", False, restricted, "")
    if key.startswith(("sk_live_", "rk_live_")):
        if stage != "production":
            return Config(
                False, "stripe", True, restricted, "Live keys need the production portal."
            )
        if not live_allowed():
            return Config(False, "stripe", True, restricted, held_words(), held=True)
        return Config(True, "stripe", True, restricted, "")
    if not key:
        return Config(False, "stripe", False, False, "STRIPE_SECRET_KEY is not set.")
    return Config(False, "stripe", False, False, "STRIPE_SECRET_KEY is not a Stripe secret key.")


def secret_key() -> str:
    """The key, only when this server may use it."""
    cfg = config()
    if not cfg.available:
        raise PaymentsNotConfigured(cfg.problem)
    from core import credentials

    return credentials.get("STRIPE_SECRET_KEY")


def key_for_test() -> str:
    """The key for the read-only test on Keys and connections: also a live
    key that is held, so it can be checked and its account pinned before
    live payments are allowed. Nothing else may call this: every other
    request goes through :func:`secret_key`."""
    cfg = config()
    if not (cfg.available or cfg.held):
        raise PaymentsNotConfigured(cfg.problem)
    from core import credentials

    return credentials.get("STRIPE_SECRET_KEY")


def live_allowed(*, portal_key: bool | None = None) -> bool:
    """Whether live Stripe keys may take payments (D136, D-LIVE-KEY-EARLY).
    Never in setup mode, whatever is set, except one two board members
    reopened. Otherwise either side can switch live payments off:
    PAYMENTS_LIVE_ALLOWED=false in the server's .env, or "Not allowed" on Keys
    and connections. One sysadmin switches them on there with a fresh second
    factor, the board told (D135). ``true`` in the .env stands in for that
    switch only while it was never saved in the portal, and only for a key
    that is in the .env too, so a key saved early in the portal never starts
    taking payments by itself when setup mode ends. ``portal_key``: answer
    for a key saved in the portal (True), whatever is in use now."""
    from core import browser_ops, credentials, setup_mode

    if browser_ops.setup_mode() and not setup_mode.reopened():
        # Owner 2026-12-13: a setup mode two board members reopened keeps
        # live payments (owners pay, the sync records it); new live keys are
        # refused then (setup_mode.refuse_live_keys).
        return False
    server = _server_switch()
    if server == "off":
        return False
    if credentials.source("PAYMENTS_LIVE_ALLOWED") == "portal":
        return str(credentials.get("PAYMENTS_LIVE_ALLOWED")).lower() == "true"
    if server == "on":
        if portal_key is None:
            portal_key = credentials.source("STRIPE_SECRET_KEY") == "portal"
        return not portal_key
    return bool(settings.PAYMENTS_LIVE_ALLOWED)


def portal_key_waits() -> bool:
    """Whether a live key saved on Keys and connections now would be held."""
    production = getattr(settings, "DEPLOYMENT_STAGE", "local") == "production"
    return production and not live_allowed(portal_key=True)
