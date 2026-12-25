"""A live Stripe key saved before live payments are allowed (D-LIVE-KEY-EARLY,
owner 2026-12-22): it can be tested and saved on the production portal, in
initial setup mode too, and nothing can be charged with it until Allow live
payments is on. The key is fictional and built from parts; no network."""

import contextlib
import datetime
from pathlib import Path

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import credential_checks, credentials, setup_mode
from core.models import CredentialChange, FeatureSetting
from core.policy import SYSTEM
from core.tests.test_keys_connections import CHECK, _mfa
from ledger import services as ledger
from payments import autopay, checkout, pay_codes, providers, saved_bank, stripe_api
from payments.models import PendingCheckout
from payments.services import online_payments_enabled
from payments.tests import test_autopay, test_pay_codes, test_saved_bank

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


# --- Every way a payment can start (stand-in review, 2026-12-22) ---------------------------


def _hold(settings):
    """The same portal, now production with a live key and live payments off."""
    settings.DEPLOYMENT_STAGE = "production"
    settings.STRIPE_SECRET_KEY = LIVE
    settings.PAYMENTS_LIVE_ALLOWED = False
    settings.PAYMENTS_LIVE_ALLOWED_ENV = ""
    credentials.forget()
    assert providers.config().held


def test_no_automatic_payment_or_retry_uses_a_held_key(client, aw, settings):
    """A due month, a declined charge ready for its retry and a charge Stripe
    never answered: nothing is sent, by the hourly task or by its parts."""
    test_autopay._enrol(client, aw, "card")
    test_autopay._post_dues(aw)
    pm = test_autopay._events()[0].payment_method_id
    aw["fake"].outcomes[pm] = ["decline:insufficient_funds"]
    autopay.run()
    test_autopay._enrol(client, aw, "card", user=aw["owner_b"], lot=aw["other_lot"])
    aw["fake"].refuse_posts = 3
    autopay.run()
    later = timezone.now() + datetime.timedelta(days=4)
    _hold(settings)
    before = len(aw["fake"].calls)
    assert autopay.run(later) == 0
    for part in (autopay.retry_due, autopay.charge_approved, autopay.poll_attempts):
        with contextlib.suppress(providers.PaymentsNotConfigured):
            part(later)
    with contextlib.suppress(providers.PaymentsNotConfigured):
        autopay.charge_due(aw["due"])
    assert len(aw["fake"].calls) == before


def test_no_saved_bank_payment_uses_a_held_key(client, w, settings):
    test_saved_bank._save(client, w)
    _hold(settings)
    before = len(w["fake"].calls)
    test_saved_bank._pay_from_saved(client, w, w["c2"])
    with pytest.raises(checkout.PaymentError, match="not available"):
        saved_bank.start(w["owner"], w["lot"], charge_ids=[w["c2"].pk])
    saved_bank.poll()
    assert len(w["fake"].calls) == before


def test_no_pay_code_payment_uses_a_held_key(client, w, settings):
    """The public pay page: closed, and its service refuses too."""
    FeatureSetting.objects.create(key=pay_codes.FEATURE, enabled=True)
    # A code only works while nobody at the home has a login (0.161).
    test_pay_codes._no_login(w)
    raw = pay_codes.issue(w["lot"])
    row = pay_codes.find(raw)
    assert client.get(reverse("pay_code_open", args=[raw])).status_code == 302
    _hold(settings)
    before = len(w["fake"].calls)
    assert client.post(reverse("pay_guest"), {"method": "bank"}).status_code == 404
    with pytest.raises(pay_codes.PayCodeError, match="not available"):
        pay_codes.start(row, "bank")
    assert len(w["fake"].calls) == before


def test_only_the_key_test_asks_for_a_held_key():
    """One door to Stripe: nothing else opens a held key or its own connection."""
    root = Path(__file__).resolve().parents[2]
    users, senders = set(), set()
    for app in sorted(p.parent for p in root.glob("*/apps.py")):
        for path in app.rglob("*.py"):
            if "tests" in path.parts:
                continue
            text, name = path.read_text(), str(path.relative_to(root))
            if "key_for_test(" in text or "key_test_get(" in text:
                users.add(name)
            if "https://api.stripe.com" in text and "import" in text:
                senders.add(name)
    assert users == {
        "payments/providers.py",
        "payments/stripe_api.py",
        "core/credential_checks.py",
        "core/management/commands/check_stripe.py",
    }
    assert senders <= {"payments/stripe_api.py", "ledger/bankfeeds/stripe_fa.py"}


def test_a_held_key_never_goes_live_by_itself_when_setup_mode_ends(held, settings):
    """The server's own "true" doesn't stand in for the portal's switch."""
    settings.PAYMENTS_LIVE_ALLOWED = True
    settings.PAYMENTS_LIVE_ALLOWED_ENV = "true"
    setup_mode.start()
    assert providers.config().held
    setup_mode.end_early(actor=make_member(board=True))
    assert not setup_mode.on()
    assert providers.config().held and not providers.live_allowed()
    credentials.save(
        make_member(roles=[Role.SYSADMIN]), "payments_live", {"PAYMENTS_LIVE_ALLOWED": "true"}
    )
    assert providers.config().available


def test_the_servers_own_brake_is_named_and_the_switch_refused(held, settings):
    settings.PAYMENTS_LIVE_ALLOWED_ENV = "false"
    assert "server's own settings" in providers.config().problem
    problems = credential_checks.validate(
        "payments_live", {"PAYMENTS_LIVE_ALLOWED": "true"}, merged={}
    )
    assert any("server's own settings" in p for p in problems)


def test_only_the_portals_switch_allows_live_payments(calls, settings):
    """The server's "true" allows nothing, for a key in the .env either."""
    settings.PAYMENTS_PROVIDER, settings.STRIPE_SECRET_KEY = "stripe", LIVE
    settings.PAYMENTS_LIVE_ALLOWED, settings.PAYMENTS_LIVE_ALLOWED_ENV = True, "true"
    credentials.forget()
    assert providers.config().held
    admin = make_member(roles=[Role.SYSADMIN])
    credentials.save(admin, "payments_live", {"PAYMENTS_LIVE_ALLOWED": "true"})
    assert providers.config().available
    credentials.save(admin, "payments_live", {"PAYMENTS_LIVE_ALLOWED": "false"})
    assert providers.config().held
    credentials.clear(admin, "payments_live")
    assert providers.config().held


def test_the_board_is_told_what_each_switch_means(calls, django_capture_on_commit_callbacks):
    """Off: what still can be paid. A first live key saved with it on: live."""
    make_member(board=True)
    admin = make_member(roles=[Role.SYSADMIN])
    ok = credential_checks.TestResult(True, "ok", "ok", ACCT)

    def told(service, values, **kwargs):
        mail.outbox.clear()
        with django_capture_on_commit_callbacks(execute=True):
            credentials.save(admin, service, values, **kwargs)
        return " ".join(m.subject + " " + m.body for m in mail.outbox).replace("\n", " ")

    told("payments_live", {"PAYMENTS_LIVE_ALLOWED": "true"})
    first = told("stripe", {"STRIPE_SECRET_KEY": LIVE}, test=ok)
    assert "Live payments switched on: Online payments" in first
    off = told("payments_live", {"PAYMENTS_LIVE_ALLOWED": "false"})
    assert "Live payments switched off" in off and "up to 24 hours" in off


def test_a_waiting_key_change_is_never_approved_alone_in_a_reopened_setup_mode(held, monkeypatch):
    from core import approval_rules

    change = CredentialChange.objects.filter(service="stripe").latest("pk")
    monkeypatch.setattr(approval_rules, "fallback", lambda *a, **k: "setup_mode")
    monkeypatch.setattr(setup_mode, "reopened", lambda: False)
    assert credentials._alone_in_setup(change.requested_by, change, None)
    monkeypatch.setattr(setup_mode, "reopened", lambda: True)
    assert not credentials._alone_in_setup(change.requested_by, change, None)


def test_the_page_says_the_key_is_not_in_use_yet(client, calls):
    _mfa(client, make_member(roles=[Role.SYSADMIN]))
    data = {**CHECK, "action": "save", "STRIPE_SECRET_KEY": LIVE, "confirm": "on"}
    page = client.post(reverse("keys_service", args=["stripe"]), data, follow=True)
    assert "saved, not in use yet" in page.content.decode()
    assert "saved and in use now" not in page.content.decode()


def test_a_reopened_setup_mode_never_says_payments_are_off(client, held):
    """Unless they are: with the live key held it says so (0.175, #482 SIR-6104)."""
    from core.models import SetupModeEvent

    SetupModeEvent.objects.create(kind=SetupModeEvent.Kind.REOPENED, reason="test")
    _mfa(client, make_member(roles=[Role.SYSADMIN]))
    page = client.get(reverse("keys_connections")).content.decode()
    assert "Owners' payments keep working" not in page and "live payments are off" in page.lower()
    assert "no real money can move" not in page
