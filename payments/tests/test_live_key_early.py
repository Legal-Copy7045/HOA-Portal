"""A live Stripe key saved before live payments are allowed (D-LIVE-KEY-EARLY,
owner 2026-12-22): it can be tested and saved on the production portal, in
initial setup mode too, and nothing can be charged with it until Allow live
payments is on. The key is fictional and built from parts; no network."""

import pytest
from django.core import mail
from django.urls import reverse

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import credential_checks, credentials, setup_mode
from core.models import CredentialChange, FeatureSetting
from core.policy import SYSTEM
from core.tests.test_keys_connections import CHECK, _mfa
from ledger import services as ledger
from payments import checkout, providers, stripe_api
from payments.models import PendingCheckout
from payments.services import online_payments_enabled

pytestmark = pytest.mark.django_db

LIVE = "rk_" + "live_TESTONLYearlykey000111"
ACCT = "acct_TESTONLYlive5555"


@pytest.fixture
def calls(settings, monkeypatch):
    """The production portal, no key yet; what reaches Stripe is recorded."""
    settings.DEPLOYMENT_STAGE = "production"
    settings.PAYMENTS_PROVIDER = "none"
    settings.STRIPE_SECRET_KEY = ""  # nosec B105 - nothing on the server
    settings.PAYMENTS_LIVE_ALLOWED = False
    settings.PAYMENTS_LIVE_ALLOWED_ENV = ""
    credentials.forget()
    seen = []

    def fake(method, url, data, headers):
        path = url.split("api.stripe.com", 1)[1].split("?")[0]
        seen.append((method, path, headers["Authorization"]))
        if path == "/v1/account":
            return 200, b'{"id": "' + ACCT.encode() + b'"}'
        return 200, b'{"livemode": true}'

    monkeypatch.setattr(stripe_api, "transport", fake)
    return seen


@pytest.fixture
def held(calls):
    credentials.save(
        make_member(roles=[Role.SYSADMIN]),
        "stripe",
        {"STRIPE_SECRET_KEY": LIVE},
        test=credential_checks.TestResult(True, "ok", "ok", ACCT),
    )
    assert providers.config().held
    return calls


@pytest.mark.parametrize("in_setup_mode", [True, False], ids=["setup-mode", "after-setup"])
def test_the_page_tests_and_saves_a_live_key_with_live_payments_off(
    client, calls, in_setup_mode, django_capture_on_commit_callbacks
):
    if in_setup_mode:
        setup_mode.start()
    make_member(board=True)
    _mfa(client, make_member(roles=[Role.SYSADMIN]))
    data = {**CHECK, "action": "save", "STRIPE_SECRET_KEY": LIVE, "confirm": "on"}
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(reverse("keys_service", args=["stripe"]), data, follow=True)
    assert CredentialChange.objects.filter(service="stripe").exists(), response.content[:3000]
    assert credentials.get("STRIPE_SECRET_KEY") == LIVE
    assert credentials.pin("stripe") == ACCT
    assert LIVE not in response.content.decode()
    # Only the key's own two reads went out.
    assert {(m, p) for m, p, _ in calls} == {("GET", "/v1/account"), ("GET", "/v1/balance")}
    subjects = [m.subject for m in mail.outbox]
    assert any("Live key saved, not in use yet" in s for s in subjects), subjects
    assert not any("Live payments switched on" in s for s in subjects)


def test_no_request_but_the_keys_own_test_can_use_a_held_key(held):
    with pytest.raises(providers.PaymentsNotConfigured):
        stripe_api.post("/v1/payment_intents", {"amount": 1}, idempotency_key="x")
    with pytest.raises(providers.PaymentsNotConfigured):
        stripe_api.create_checkout_session({"mode": "payment"}, idempotency_key="x")
    with pytest.raises(providers.PaymentsNotConfigured):
        stripe_api.create_payment_intent({"amount": 1}, idempotency_key="x")
    with pytest.raises(providers.PaymentsNotConfigured):
        stripe_api.get("/v1/payouts")
    with pytest.raises(ValueError, match="own reads"):
        stripe_api.key_test_get("/v1/customers", what="x")
    assert held == []


def test_an_owner_cannot_pay_with_a_held_key(client, held):
    FeatureSetting.objects.create(key="online_payments", enabled=True)
    lot = LotFactory()
    owner = make_member(lots=[lot])
    charge = ledger.post_charge(
        lot=lot, kind="other_charge", amount_cents=5_000, description="Fee", actor=SYSTEM
    )
    assert online_payments_enabled() is False
    client.force_login(owner)
    response = client.post(
        reverse("pay_checkout", args=[lot.pk]), {"method": "bank", "charge": [str(charge.pk)]}
    )
    assert b"checkout.stripe.com" not in response.content
    with pytest.raises(checkout.PaymentError, match="not available"):
        checkout.start(owner, lot, method="bank", charge_ids=[charge.pk])
    assert not PendingCheckout.objects.unscoped("test").exists()
    assert held == []


def test_switching_live_payments_on_puts_the_saved_key_in_use(held):
    credentials.save(
        make_member(roles=[Role.SYSADMIN]), "payments_live", {"PAYMENTS_LIVE_ALLOWED": "true"}
    )
    cfg = providers.config()
    assert cfg.available and cfg.livemode and not cfg.held
    assert providers.secret_key() == LIVE
    # And off again: held at once.
    credentials.save(
        make_member(roles=[Role.SYSADMIN]), "payments_live", {"PAYMENTS_LIVE_ALLOWED": "false"}
    )
    assert providers.config().held
    with pytest.raises(providers.PaymentsNotConfigured):
        providers.secret_key()


@pytest.mark.parametrize(("stage", "box"), [("poc", False), ("production", True)])
def test_a_live_key_is_still_refused_off_the_production_portal(calls, settings, stage, box):
    settings.DEPLOYMENT_STAGE = stage
    settings.ENVIRONMENT = "test" if box else "production"
    problems = credential_checks.validate("stripe", {"STRIPE_SECRET_KEY": LIVE}, merged={})
    assert problems
    settings.PAYMENTS_PROVIDER = "stripe"
    settings.STRIPE_SECRET_KEY = LIVE
    credentials.forget()
    assert not providers.config().held and not providers.config().available
    with pytest.raises(providers.PaymentsNotConfigured):
        providers.key_for_test()
