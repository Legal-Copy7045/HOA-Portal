"""Which payment provider is set up, and whether its key may be used here
(decision D32-payments).

Mode safety:

* Test keys (``sk_test_``/``rk_test_``) are refused when
  ``DEPLOYMENT_STAGE=production``: otherwise anyone could "pay" a real
  account with Stripe's test cards.
* Live keys (``sk_live_``/``rk_live_``) are refused unless
  ``DEPLOYMENT_STAGE=production`` and ``PAYMENTS_LIVE_ALLOWED=true``.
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

    @property
    def mode_label(self) -> str:
        return "Live" if self.livemode else "Test mode"


FULL_KEY_REFUSED = (
    "STRIPE_SECRET_KEY is a full secret key (sk_...), which is refused. Only a restricted "
    'key (rk_...) with the rights in docs/runbook.md "Online payments (Stripe)" is '
    "accepted: create one in Stripe and enter it on System status -> Keys and connections."
)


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
        if stage != "production" or not live_allowed():
            return Config(
                False,
                "stripe",
                True,
                restricted,
                "Live keys need the production portal and live payments allowed (Keys and "
                "connections, Allow live payments: one sysadmin switches it on and the board "
                "is told).",
            )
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


def live_allowed() -> bool:
    """Whether live Stripe keys may be used (D136). PAYMENTS_LIVE_ALLOWED in
    the server's .env, when it is set there at all, is a hard override (a
    brake that whoever controls the server keeps); otherwise the setting on
    Keys and connections, which one sysadmin switches on with a fresh second
    factor, the board told (D135). A later change of the Stripe keys in use
    needs one other board member to confirm it in person (D135). Never in
    setup mode, whatever is set, except one two board members reopened."""
    from core import browser_ops, credentials, setup_mode

    if browser_ops.setup_mode() and not setup_mode.reopened():
        # Owner 2026-12-13: a setup mode two board members reopened keeps
        # live payments (owners pay, the sync records it); new live keys
        # stay refused (setup_mode.refuse_live_keys).
        return False
    raw = str(getattr(settings, "PAYMENTS_LIVE_ALLOWED_ENV", "") or "").strip().lower()
    if raw:
        return raw in ("1", "true", "yes", "on")
    if credentials.source("PAYMENTS_LIVE_ALLOWED") == "portal":
        return str(credentials.get("PAYMENTS_LIVE_ALLOWED")).lower() == "true"
    return bool(settings.PAYMENTS_LIVE_ALLOWED)
