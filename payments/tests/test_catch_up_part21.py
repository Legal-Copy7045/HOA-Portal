"""Catch-up part 21, payments: what ends a payment works with live payments off, and a page
offers only what can be set up (#475, #480, #482, #411). Fake Stripe; fictional data only."""

import datetime

import pytest
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from community import services as community
from community.models import Person, Role
from community.tests.factories import make_member
from core import credentials, setup_mode
from core.models import CredentialChange, FeatureSetting
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.test_keys_connections import _mfa
from payments import autopay, autopay_review, pay_codes, providers, stripe_api, sync
from payments.models import (
    AlertKind,
    AutopayEventKind,
    PaymentAlert,
    StripeReconciliation,
)
from payments.tests import test_autopay, test_live_key_early, test_pay_codes, test_saved_bank

pytestmark = pytest.mark.django_db

LIVE = test_live_key_early.LIVE
calls, held = test_live_key_early.calls, test_live_key_early.held
_hold = test_live_key_early._hold


# --- With live payments off, ending something still works -------------------------------------


def test_a_held_key_ends_things_and_starts_nothing(held):
    stripe_api.closing_post("/v1/payment_methods/pm_1/detach", idempotency_key="x", what="detach")
    stripe_api.closing_post("/v1/checkout/sessions/cs_1/expire", idempotency_key="y", what="e")
    assert [(m, p) for m, p, _ in held] == [
        ("POST", "/v1/payment_methods/pm_1/detach"),
        ("POST", "/v1/checkout/sessions/cs_1/expire"),
    ]
    for path in (
        "/v1/payment_intents",
        "/v1/checkout/sessions",
        "/v1/payment_methods/pm_1/attach",
        "/v1/checkout/sessions/cs_1/expire/../../../payment_intents",
        "/v1/payment_methods/pm_1/detach?x=/v1/payment_intents",
    ):
        with pytest.raises(ValueError, match="end something"):
            stripe_api.closing_post(path, idempotency_key="z", what="x")
    assert len(held) == 2


def test_automatic_payments_are_canceled_and_the_card_let_go_while_payments_are_off(
    client, aw, settings, django_capture_on_commit_callbacks
):
    test_autopay._enrol(client, aw, "card")
    pm = test_autopay._events()[0].payment_method_id
    _hold(settings)
    url = reverse("autopay_cancel", args=[aw["lot"].pk])
    client.force_login(aw["owner_b"])
    assert client.post(url).status_code == 404  # never another home's
    test_autopay._fresh(client, aw["owner"])
    page = client.get(reverse("my_account")).content.decode()
    assert 'data-testid="payments-ending"' in page and f'action="{url}"' in page
    assert "Set up" not in page.split('data-testid="payments-ending"', 1)[1][:1500]
    with django_capture_on_commit_callbacks(execute=True):
        assert client.post(url).status_code == 302
    (canceled,) = test_autopay._events(AutopayEventKind.CANCELLED)
    assert autopay.state(canceled.account_id).status == autopay.OFF
    assert any(c["path"] == f"/v1/payment_methods/{pm}/detach" for c in aw["fake"].posts())


def test_ending_with_no_usable_key_promises_nothing_and_is_recorded(
    client, aw, settings, django_capture_on_commit_callbacks
):
    from audit.models import AuditEvent

    test_autopay._enrol(client, aw, "card")
    settings.STRIPE_SECRET_KEY = ""  # nosec B105 - no key on the server
    test_autopay._fresh(client, aw["owner"])
    page = client.get(reverse("my_account")).content.decode()
    assert 'data-testid="payments-ending"' in page
    assert "payment provider is asked" not in page
    with django_capture_on_commit_callbacks(execute=True):
        client.post(reverse("autopay_cancel", args=[aw["lot"].pk]))
    failed = AuditEvent.objects.get(action="payments.autopay_detach_failed")
    assert failed.metadata["code"] == "no_key"


def test_automatic_payments_can_be_ended_with_only_that_feature_off(client, aw):
    test_autopay._enrol(client, aw, "card")
    FeatureSetting.objects.filter(key="autopay").update(enabled=False)
    page = client.get(reverse("my_account")).content.decode()
    assert "Automatic payments are off for every home" in page
    client.force_login(aw["owner_b"])
    assert "payments-ending" not in client.get(reverse("my_account")).content.decode()
    test_autopay._fresh(client, aw["owner"])
    client.post(reverse("autopay_cancel", args=[aw["lot"].pk]))
    assert test_autopay._events(AutopayEventKind.CANCELLED)
    assert "payments-ending" not in client.get(reverse("my_account")).content.decode()


def test_a_paused_automatic_payment_is_not_said_to_work_again(client, aw, monkeypatch):
    from payments import autopay

    test_autopay._enrol(client, aw, "card")
    FeatureSetting.objects.filter(key="online_payments").update(enabled=False)
    test_autopay._fresh(client, aw["owner"])
    assert "works again unless you end it" in client.get(reverse("my_account")).content.decode()
    paused = autopay.state(test_autopay._account(aw["lot"]).pk)
    paused.status = autopay.PAUSED
    monkeypatch.setattr(autopay, "state", lambda pk: paused)
    page = client.get(reverse("my_account")).content.decode()
    assert "they stay paused until you set up the payment method again" in page
    assert "works again unless you end it" not in page


def test_a_saved_bank_is_removed_while_payments_are_off(
    client, w, settings, django_capture_on_commit_callbacks
):
    from payments import saved_bank

    test_saved_bank._save(client, w)
    _hold(settings)
    url = reverse("saved_bank_remove", args=[w["lot"].pk])
    assert f'action="{url}"' in client.get(reverse("my_account")).content.decode()
    with django_capture_on_commit_callbacks(execute=True):
        assert client.post(url).status_code == 302
    assert saved_bank.current(test_saved_bank._account(w["lot"]).pk) is None
    assert any(c["path"].endswith("/detach") for c in w["fake"].posts())


def test_an_open_page_is_closed_before_the_first_charge_with_payments_off(client, aw, settings):
    from payments import checkout as flow
    from payments.models import CheckoutState, PendingCheckout
    from payments.tests.test_go_live_autopay import _first_charge

    dues = test_autopay._post_dues(aw)
    assert flow.start(aw["owner"], aw["lot"], method="bank", charge_ids=[dues.pk])
    with system_access("t"):
        PendingCheckout.objects.update(livemode=True)
        _hold(settings)
        _first_charge(aw, timezone.localdate() + datetime.timedelta(days=40))
        assert sync.close_before_first_charge() == 1
        assert PendingCheckout.objects.get().state == CheckoutState.EXPIRED


def test_a_pay_code_page_that_may_be_paid_stays_uncertain_with_payments_off(
    client, w, settings, monkeypatch
):
    """With the live key held nothing is read back from Stripe, so a page it would not
    close is never called closed."""
    from payments.models import PendingCheckout

    FeatureSetting.objects.create(key=pay_codes.FEATURE, enabled=True)
    test_pay_codes._no_login(w)
    row = pay_codes.find(pay_codes.issue(w["lot"]))
    pay_codes.start(row, "bank")
    with system_access("t"):
        page = PendingCheckout.objects.get()

    def refuse(*args, **kwargs):
        raise stripe_api.StripeError(400, "invalid_request_error")

    monkeypatch.setattr(stripe_api, "expire_checkout_session", refuse)
    _hold(settings)
    assert pay_codes._expire_at_stripe(page) == "unknown"


def test_the_daily_check_goes_back_to_where_it_last_ran(w, monkeypatch):
    now = timezone.now()
    seen = []

    def listed(params):
        seen.append(params["created"]["gte"])
        return {"data": [], "has_more": False}

    monkeypatch.setattr(stripe_api, "list_balance_transactions", listed)
    monkeypatch.setattr(stripe_api, "list_payouts", listed)

    def since(days):
        return int((now - datetime.timedelta(days=days)).timestamp())

    sync.sync_balance(now)
    assert seen == [since(7)] * 2
    StripeReconciliation.objects.create(ran_at=now - datetime.timedelta(days=60), ok=True)
    seen.clear()
    sync.sync_balance(now)
    assert seen == [since(67)] * 2


# --- What the board and the sysadmin read -----------------------------------------------------


def _switch(value: str):
    return credentials.save(
        make_member(roles=[Role.SYSADMIN]), "payments_live", {"PAYMENTS_LIVE_ALLOWED": value}
    )


def test_switching_off_what_was_off_already_says_nothing_changes(
    held, mailoutbox, django_capture_on_commit_callbacks
):
    make_member(board=True)
    with django_capture_on_commit_callbacks(execute=True):
        _switch("false")
    (told,) = {m.subject for m in mailoutbox}
    assert "Live payments stay off" in told
    assert "nothing changes for owners" in mailoutbox[0].body


@pytest.mark.parametrize("was_on", [True, False])
def test_removing_the_saved_switch_tells_the_board_payments_are_off(
    held, mailoutbox, django_capture_on_commit_callbacks, was_on
):
    make_member(board=True)
    _switch("true" if was_on else "false")
    mailoutbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        credentials.clear(make_member(roles=[Role.SYSADMIN]), "payments_live")
    assert not providers.live_allowed()
    subject = f"Live payments {'switched' if was_on else 'stay'} off"
    assert any(subject in m.subject for m in mailoutbox), [m.subject for m in mailoutbox]


def test_a_saved_key_that_takes_no_payment_is_never_called_in_use(held):
    change = CredentialChange.objects.filter(service="stripe").latest("pk")
    words = credentials.change_state(change).words
    assert "no payment is taken" in words and "In use" not in words
    # Only the change the waiting key came from says so, never an older one or a removal.
    older = CredentialChange(pk=change.pk + 1000, service="stripe", kind="clear")
    state = credentials.ChangeState(older, credentials.ACTIVE, None)
    assert state.words == credentials.STATE_WORDS[credentials.ACTIVE]


def test_the_servers_setting_is_never_shown_as_allowing_live_payments(held, settings):
    field = next(
        f for f in credentials.BY_KEY["payments_live"].fields if f.name == "PAYMENTS_LIVE_ALLOWED"
    )
    settings.PAYMENTS_LIVE_ALLOWED_ENV = "true"
    assert "allows nothing by itself" in credentials._server_shown(field)
    settings.PAYMENTS_LIVE_ALLOWED_ENV = "false"
    assert "holds live payments off" in credentials._server_shown(field)


@pytest.mark.parametrize("allowed", [False, True])
def test_a_reopened_setup_mode_says_whether_payments_work(client, held, allowed):
    from core.models import SetupModeEvent

    if allowed:
        _switch("true")
    SetupModeEvent.objects.create(kind=SetupModeEvent.Kind.REOPENED, reason="test")
    assert setup_mode.status()["payments_off"] is not allowed
    _mfa(client, make_member(roles=[Role.SYSADMIN]))
    page = client.get(reverse("keys_service", args=["payments_live"])).content.decode()
    # Off can't be undone until setup mode ends: said before it is switched off.
    assert ('data-testid="live-off-in-setup"' in page) is allowed


def test_the_servers_key_check_accepts_a_held_key(held, capsys):
    call_command("check_stripe")
    out = capsys.readouterr().out
    assert "Stripe key OK (live mode)" in out and "not checked until" in out
    assert LIVE not in out
    assert {(m, p) for m, p, _ in held} == {("GET", "/v1/balance"), ("GET", "/v1/account")}


# --- What a page or a text says about automatic payments --------------------------------------


def test_a_charge_held_because_it_grew_is_never_said_to_be_paid(aw, monkeypatch):
    """The dues reminder stays away only when automatic payments will really pay (#475)."""

    account = test_autopay._account(aw["lot"])

    class Review:
        pk = 4711
        lot_id = aw["lot"].pk
        covers_from, covers_through = "2027-05", "2028-04"
        total_cents = 100_000

    now = {"cents": 100_001}
    monkeypatch.setattr(autopay, "annual_amount", lambda *a: ([], now["cents"]))
    monkeypatch.setattr(autopay, "review_cents", lambda: 50_000)
    monkeypatch.setattr(autopay, "_surcharge_method", lambda method: "bank")
    monkeypatch.setattr(autopay.fees, "surcharge", lambda base, method: 0)
    monkeypatch.setattr(autopay, "autopay_enabled", lambda request=None: True)
    monkeypatch.setattr(autopay, "state", lambda account_id: autopay.State(autopay.ON))
    monkeypatch.setattr(autopay, "_next_annual_due", lambda account, st: None)
    monkeypatch.setattr(autopay, "_annual_holding", lambda *a, **k: Review())
    monkeypatch.setattr(autopay_review, "may_be_charged", lambda r: True)
    assert autopay.will_pay(account.pk, "2027-05") is True
    PaymentAlert.objects.create(
        key=autopay._grown_key(Review()), kind=AlertKind.AUTOPAY, lot=aw["lot"], detail="Grew"
    )
    assert autopay.will_pay(account.pk, "2027-05") is False
    # Back at the approved amount, or under a limit raised since, it is charged (#583).
    now["cents"] = 100_000
    assert autopay.will_pay(account.pk, "2027-05") is True
    now["cents"] = 100_001
    monkeypatch.setattr(autopay, "review_cents", lambda: 200_000)
    assert autopay.will_pay(account.pk, "2027-05") is True


def test_yearly_payments_are_not_offered_once_a_sale_is_on_record(client, aw):
    lot = aw["lot"]
    test_autopay._fresh(client, aw["owner"])
    url = reverse("my_account")
    assert "Set up annual auto-pay" in client.get(url).content.decode()
    with system_access("t"):
        buyer = Person.objects.get(user=make_member())
    community.transfer_lot(
        lot,
        new_owners=[buyer],
        transfer_date=timezone.localdate() + datetime.timedelta(days=20),
        actor=SYSTEM,
    )
    page = client.get(url).content.decode()
    assert "Set up annual auto-pay" not in page and "Set up monthly auto-pay" in page
    opened = client.get(url, {"option": "annual", "home": lot.pk}).content.decode()
    assert 'data-testid="no-yearly"' in opened and 'data-testid="autopay-annual"' not in opened


def test_a_login_with_no_way_in_yet_counts_as_no_login(w):
    from allauth.mfa.models import Authenticator

    new = make_member()
    Authenticator.objects.filter(user=new).delete()
    ready = make_member()  # with an authenticator app
    assert pay_codes.signed_up([new.pk, ready.pk]) == {ready.pk}
    assert pay_codes.signed_up([]) == set()
