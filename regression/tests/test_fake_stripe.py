"""The walk's Stripe stand-in (0.98.0, regression/fake_services.py): a made-up test key so the
portal counts online payments as set up, and never a connection to Stripe."""

from __future__ import annotations

import pytest
from django.core.signals import request_started

from regression import fake_services


def test_the_key_is_a_made_up_restricted_test_key():
    assert fake_services.FAKE_STRIPE_KEY.startswith("rk_test_")
    assert "Fake" in fake_services.FAKE_STRIPE_KEY


def test_every_stripe_call_is_refused_without_a_connection(monkeypatch):
    from payments import stripe_api

    monkeypatch.setattr(stripe_api, "transport", stripe_api.transport)

    def no_socket(*args, **kwargs):  # pragma: no cover - must never run
        raise AssertionError("the stand-in opened a connection")

    monkeypatch.setattr(stripe_api, "_get_opener", no_socket)
    fake_services._no_stripe_calls()
    try:
        # Connected for the server's first request (sending the signal itself would also run
        # Django's own receivers, which open the database).
        assert any(key[0] == "walk-no-stripe" for key, *_ in request_started.receivers)
        fake_services._swap_stripe()
        assert stripe_api.transport is fake_services._refuse_stripe
        status, body = stripe_api.transport("GET", stripe_api.API_BASE + "/v1/balance", None, {})
        assert status == 503
        with pytest.raises(stripe_api.StripeError):
            stripe_api._result(status, body, "walk")
    finally:
        request_started.disconnect(dispatch_uid="walk-no-stripe")


def test_a_command_line_walk_process_swaps_stripe_at_once(monkeypatch):
    """0.98.0 review BUG-003 / EXP-001: seeding and the flow scenes get the fake key
    too, so they get the refusing transport right after django.setup(), not only on
    a server's first request."""
    from pathlib import Path

    from payments import stripe_api

    monkeypatch.setattr(stripe_api, "transport", stripe_api.transport)
    monkeypatch.delenv("REGRESSION_FAKE_SERVICES", raising=False)
    fake_services.after_setup()
    assert stripe_api.transport is not fake_services._refuse_stripe
    monkeypatch.setenv("REGRESSION_FAKE_SERVICES", "1")
    fake_services.after_setup()
    assert stripe_api.transport is fake_services._refuse_stripe
    setup = (Path(__file__).resolve().parents[1] / "page_setup.py").read_text()
    assert setup.count("django.setup()") == setup.count("fake_services.after_setup()")
