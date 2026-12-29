"""Initial setup mode (D112): on for a fresh install and the Blank dataset,
off for the full demo; one board member with a fresh second factor completes
what needs two people ("approved alone in setup mode"); delayed actions take
effect at once; no real money; the banner; it ends by itself
when the wizard is complete, or early; re-entry only on the POC."""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community
from community import setup
from community.models import Role
from community.tests.factories import LotFactory, PersonFactory, make_member
from core import credentials, delayed, fresh_mfa, security_level, setup_mode
from core.credential_checks import TestResult as Result
from core.models import SetupModeEvent, SoloApproval
from core.scoping import system_access
from operations.demo_files import attach_sample_invoice

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _rules_before_0870(monkeypatch):
    """These tests walk the two-person path (the rows pinned below); the
    owner's starting values (D181 addendum) are tested in
    core/tests/test_approval_rules_start.py."""
    from core.tests.approval_before import before_0870

    before_0870(monkeypatch)


STRIPE_TEST = "rk_" + "test_TESTONLYfictional000111222"
STRIPE_LIVE = "rk_" + "live_TESTONLYfictional000111222"
STRIPE_LIVE_FULL = "sk_" + "live_TESTONLYfictional000111222"


def fresh(user):
    return SimpleNamespace(
        user=user,
        session={
            fresh_mfa.SESSION_KEY: [
                {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
            ]
        },
        META={},
        path="/",
    )


def stale(user):
    return SimpleNamespace(user=user, session={}, META={}, path="/")


def _mfa(client, user):
    client.force_login(user)
    session = client.session
    session[fresh_mfa.SESSION_KEY] = [
        {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
    ]
    session.save()


@pytest.fixture
def on():
    setup_mode.start(reason="fresh install")
    assert setup_mode.on()


@pytest.fixture
def b1():
    return make_member(board=True)


# --- When it is on -----------------------------------------------------------------------


def test_off_without_a_record_so_upgrades_and_tests_keep_two_people():
    assert not setup_mode.on()


def test_a_fresh_install_starts_it_once():
    assert setup_mode.start() is not None and setup_mode.on()
    assert setup_mode.start() is None  # never again by itself
    assert AuditEvent.objects.filter(action="setup_mode.started").count() == 1


def test_bootstrap_first_officer_starts_it(monkeypatch):
    from django.core.management import call_command

    call_command("bootstrap_first_officer", name="First Officer (demo)", email="first@example.org")
    assert setup_mode.on()


def test_the_blank_dataset_starts_it_and_the_full_demo_ends_it():
    from community.demo import blank

    blank.seed()
    assert setup_mode.on()
    setup_mode.mark_complete_for_demo()
    assert not setup_mode.on()


def test_it_ends_by_itself_when_every_step_is_complete(
    on, b1, django_capture_on_commit_callbacks, monkeypatch
):
    # Every step, not only the required path (B5, 0.104.0, owner 2026-12-12). A step
    # counts by its data too (0.220.0): an owned home is loaded and email can be sent.
    make_member(lots=[LotFactory()])
    monkeypatch.setattr(setup, "_email_set_up", lambda: True)
    every = [k for k in setup.step_keys() if not setup.BY_KEY[k].optional]
    for key in setup.WORK_STEPS:
        setup.record_step(key, actor=b1)
    assert setup_mode.on()  # the required path alone does not end it
    for key in every[:-1]:
        setup.record_step(key, actor=b1)
    assert setup_mode.on()
    setup.record_step(every[-1], skipped=True, actor=b1)
    assert setup_mode.on()  # a skipped step is not done
    with django_capture_on_commit_callbacks(execute=True):
        setup.record_step(every[-1], actor=b1)
    assert not setup_mode.on()
    assert setup_mode.latest().kind == SetupModeEvent.Kind.COMPLETED
    assert AuditEvent.objects.filter(action="setup_mode.ended", metadata__how="complete").exists()
    assert any("Initial setup mode has ended" in m.subject for m in mail.outbox)
    # Permanently: a new wizard run does not bring it back.
    setup.start_run(actor=b1)
    assert not setup_mode.on()


def test_a_board_member_ends_it_early(client, on, b1):
    client.force_login(b1)
    assert client.post(reverse("setup_mode")).status_code == 302
    assert not setup_mode.on()
    assert setup_mode.latest().kind == SetupModeEvent.Kind.ENDED_EARLY


@pytest.mark.parametrize("roles", [[Role.MANAGER], [Role.SYSADMIN], [Role.AUDITOR]])
def test_only_the_board_ends_it(client, on, roles):
    client.force_login(make_member(roles=roles))
    assert client.post(reverse("setup_mode")).status_code == 403
    assert setup_mode.on()


def test_an_owner_never_sees_the_pages(client, on):
    client.force_login(make_member(lots=[LotFactory()]))
    assert client.get(reverse("setup_mode")).status_code == 403
    assert client.post(reverse("setup_mode_reenter")).status_code == 403


# --- The banner --------------------------------------------------------------------------


def test_the_banner_is_on_every_staff_page(client, on, b1):
    client.force_login(b1)
    for name in ("home", "community_settings", "security_level"):
        page = client.get(reverse(name)).content.decode()
        assert "data-setup-mode-banner" in page, name
        assert setup_mode.BANNER in page


def test_no_banner_for_owners_or_when_off(client, b1):
    client.force_login(b1)
    assert b"data-setup-mode-banner" not in client.get(reverse("home")).content
    setup_mode.start()
    client.force_login(make_member(lots=[LotFactory()]))
    assert b"data-setup-mode-banner" not in client.get(reverse("home")).content


# --- One board member completes it alone --------------------------------------------------


def test_alone_needs_a_board_member_with_a_fresh_check(on, b1):
    assert setup_mode.may_act_alone(b1, fresh(b1))
    assert not setup_mode.may_act_alone(b1, stale(b1))
    manager = make_member(roles=[Role.MANAGER])
    assert not setup_mode.may_act_alone(manager, fresh(manager))


def test_not_alone_once_setup_mode_is_off(b1):
    make_member(board=True)  # not the sole board member either (D177)
    assert not setup_mode.may_act_alone(b1, fresh(b1))


def test_a_sysadmin_grant_alone_is_recorded(on, b1):
    nomination = community.nominate_sysadmin(person=PersonFactory(), actor=b1)
    with pytest.raises(community.CommunityError, match="you can complete this alone"):
        community.approve_sysadmin(nomination, actor=b1, request=stale(b1))
    community.approve_sysadmin(nomination, actor=b1, request=fresh(b1))
    nomination.refresh_from_db()
    assert nomination.outcome == "approved"
    assert setup_mode.approved_alone(nomination, "role.sysadmin_approve")
    assert AuditEvent.objects.filter(
        action="setup_mode.approved_alone", metadata__action="role.sysadmin_approve"
    ).exists()


def test_a_seat_alone(on, b1):
    from community.models import BoardSeat

    make_member(board=True)  # two seats ever: a second approval is normally needed
    _, nomination = community.propose_board_seat(
        person=PersonFactory(),
        seat_type="owner_elected",
        term_start=timezone.localdate(),
        citation="Bylaws 4.2",
        actor=b1,
    )
    community.decide_seat_nomination(nomination, approve=True, actor=b1, request=fresh(b1))
    with system_access("test"):
        assert BoardSeat.objects.active().filter(person=nomination.person).exists()
    assert setup_mode.approved_alone(nomination)


def test_an_mfa_reset_alone(on, b1):
    from accounts import mfa_reset
    from accounts.models import VerificationMethod

    subject = make_member()
    reset = mfa_reset.start_reset(
        subject=subject, actor=b1, verification_method=VerificationMethod.IN_PERSON
    )
    assert mfa_reset.approve_reset(reset, actor=b1, request=fresh(b1))
    assert setup_mode.approved_alone(reset)


def test_nobody_resets_their_own_sign_in_even_in_setup_mode(on, b1):
    from accounts import mfa_reset
    from accounts.models import VerificationMethod

    with pytest.raises(mfa_reset.MfaResetError):
        mfa_reset.start_reset(
            subject=b1, actor=b1, verification_method=VerificationMethod.IN_PERSON
        )


def test_an_invoice_alone(on, b1):
    from operations import services as ops
    from operations.models import ExpenseCategory, Vendor

    security_level.set_initial("high")
    inv = ops.create_invoice(
        vendor=Vendor.objects.create(name="Pond Pros (demo)"),
        number="1",
        invoice_date=timezone.localdate(),
        amount_cents=90_000,
        category=ExpenseCategory.objects.create(code="5100", name="Pond"),
        actor=b1,
    )
    attach_sample_invoice(inv, b1)
    inv = ops.INVOICE.apply(inv, "submit", actor=b1)
    with pytest.raises(ops.OperationsError, match="you can complete this alone"):
        ops.approve(inv, actor=b1, request=stale(b1))
    inv = ops.approve(inv, actor=b1, request=fresh(b1))
    assert inv.state == "approved"
    assert setup_mode.approved_alone(inv, "invoice.approve")


def test_two_people_again_after_setup_mode(b1):
    from operations import services as ops
    from operations.models import ExpenseCategory, Vendor

    make_member(board=True)  # not the sole board member either (D177)

    inv = ops.create_invoice(
        vendor=Vendor.objects.create(name="Pond Pros (demo)"),
        number="1",
        invoice_date=timezone.localdate(),
        amount_cents=10_000,
        category=ExpenseCategory.objects.create(code="5100", name="Pond"),
        actor=b1,
    )
    attach_sample_invoice(inv, b1)
    inv = ops.INVOICE.apply(inv, "submit", actor=b1)
    with pytest.raises(ops.OperationsError, match="other board members"):
        ops.approve(inv, actor=b1, request=fresh(b1))


def test_a_lowering_takes_effect_at_once_alone(on, b1, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        outcome, action = security_level.change(level="low", actor=b1, request=fresh(b1))
    assert outcome == "proposed"
    assert security_level.current() == "low"
    st = delayed.state(action)
    assert st.state == delayed.APPLIED and st.alone
    assert any("initial setup mode" in m.body for m in mail.outbox)


def test_an_email_key_change_takes_effect_alone():
    setup_mode.start()
    admin = make_member(board=True, roles=[Role.SYSADMIN])
    make_member(board=True)  # another board member could approve
    change = credentials.save(
        admin,
        "smtp2go",
        {
            "SMTP2GO_API_KEY": "api-TESTONLYabcdefghijklmnop1234",
            "SMTP2GO_REGION": "global",
            "DEFAULT_FROM_EMAIL": "Oak Creek Test <portal@example.org>",
        },
        test=Result(True, "ok", "ok"),
        request=fresh(admin),
    )
    assert change.approvals_needed == 0 and change.wait_hours == 0
    assert credentials.change_state(change).state == credentials.ACTIVE
    assert setup_mode.approved_alone(change)


def test_the_requester_approves_a_stripe_change_alone(b1):
    setup_mode.start()
    admin = make_member(board=True, roles=[Role.SYSADMIN])
    first = credentials.save(
        admin,
        "stripe",
        {"STRIPE_SECRET_KEY": STRIPE_TEST},
        test=Result(True, "ok", "ok", "acct_TESTONLYaaaa1111"),
    )  # the first Stripe keys: one sysadmin, in use at once (D135)
    assert first.approvals_needed == 0
    change = credentials.save(
        admin,
        "stripe",
        {"STRIPE_SECRET_KEY": "rk_" + "test_TESTONLYsetupmode0002"},
        test=Result(True, "ok", "ok", "acct_TESTONLYaaaa1111"),
    )  # a change, saved without a fresh check: it waits for a board member
    assert credentials.change_state(change).state == credentials.PENDING
    credentials.decide(admin, change, "approve", request=fresh(admin))
    assert credentials.change_state(change).state == credentials.ACTIVE


def test_a_disposal_takes_effect_at_once_alone(on, b1):
    from django.utils import timezone as tz

    from documents import retention
    from documents import services as documents
    from documents.models import DocumentDisposal
    from documents.tests.helpers import pdf

    today = tz.localdate()
    documents.create_document(
        title="2015 ledger",
        category="financial",
        visibility="board",
        file=pdf("x.pdf"),
        dated_on=today.replace(year=today.year - 11),
        actor=b1,
    )
    [item] = retention.preview()["ready"]
    retention.propose([item.version.pk], reason="Schedule", actor=b1, request=fresh(b1))
    assert DocumentDisposal.objects.count() == 1


# --- No real money ------------------------------------------------------------------------


def test_a_live_stripe_key_is_saved_but_takes_no_payment(on, settings):
    """D-LIVE-KEY-EARLY (owner 2026-12-22), replacing D112's refusal."""
    from payments import providers

    settings.DEPLOYMENT_STAGE = "production"
    settings.PAYMENTS_LIVE_ALLOWED_ENV = "true"  # not even the server's own setting
    change = credentials.save(
        make_member(roles=[Role.SYSADMIN]),
        "stripe",
        {"STRIPE_SECRET_KEY": STRIPE_LIVE},
        test=Result(True, "ok", "ok", "acct_TESTONLYaaaa1111"),
    )
    assert change.pk and credentials.get("STRIPE_SECRET_KEY") == STRIPE_LIVE
    cfg = providers.config()
    assert cfg.held and not cfg.available
    with pytest.raises(providers.PaymentsNotConfigured):
        providers.secret_key()


def test_a_full_live_secret_key_is_refused_by_the_page(on, settings):
    from core import credential_checks

    settings.DEPLOYMENT_STAGE = "production"
    problems = credential_checks.validate(
        "stripe", {"STRIPE_SECRET_KEY": STRIPE_LIVE_FULL}, merged={}
    )
    assert any("full secret key" in p for p in problems)


def test_a_test_key_is_accepted(on):
    admin = make_member(roles=[Role.SYSADMIN])
    change = credentials.save(
        admin,
        "stripe",
        {"STRIPE_SECRET_KEY": STRIPE_TEST},
        test=Result(True, "ok", "ok", "acct_TESTONLYaaaa1111"),
    )
    assert change.pk


def test_live_keys_are_accepted_once_it_ends():
    admin = make_member(roles=[Role.SYSADMIN])
    change = credentials.save(
        admin,
        "stripe",
        {"STRIPE_SECRET_KEY": STRIPE_LIVE},
        test=Result(True, "ok", "ok", "acct_TESTONLYaaaa1111"),
    )
    assert change.pk


LIVE_BRIDGE = "bridge.simplefin.org"
DEMO_BRIDGE = "beta-bridge.simplefin.org"


def _token(host):
    import base64

    return base64.b64encode(f"https://{host}/simplefin/claim/TESTONLYclaim".encode()).decode()


def test_a_live_simplefin_access_url_is_refused(on):
    admin = make_member(roles=[Role.SYSADMIN])
    with pytest.raises(credentials.CredentialError, match="demo bridge"):
        credentials.save(
            admin,
            "simplefin",
            {"SIMPLEFIN_ACCESS_URL": f"https://TESTONLYuser:TESTONLYpass@{LIVE_BRIDGE}/simplefin"},
            test=Result(True, "ok", "ok", LIVE_BRIDGE),
        )
    assert AuditEvent.objects.filter(
        action="setup_mode.refused", metadata__what="simplefin_live"
    ).exists()


def test_a_live_setup_token_is_refused_before_it_is_claimed(on, monkeypatch):
    from core import credential_checks
    from ledger.bankfeeds import simplefin

    calls = []
    monkeypatch.setattr(simplefin, "transport", lambda *a, **k: calls.append(a) or (200, b""))
    with pytest.raises(credentials.CredentialError, match="demo bridge"):
        credential_checks.prepare_save("simplefin", {"SIMPLEFIN_ACCESS_URL": _token(LIVE_BRIDGE)})
    assert calls == []  # the token was not used up


def test_the_demo_bridge_passes_the_setup_mode_check(on):
    setup_mode.refuse_live_simplefin(_token(DEMO_BRIDGE))
    setup_mode.refuse_live_simplefin(f"https://TESTONLYu:TESTONLYp@{DEMO_BRIDGE}/simplefin")


def test_a_live_bridge_is_accepted_once_it_ends():
    setup_mode.refuse_live_simplefin(_token(LIVE_BRIDGE))  # setup mode off: no refusal


def test_real_money_is_refused_in_production_or_live(on, settings):
    setup_mode.refuse_real_money("x", livemode=False)  # a test key off production: fine
    with pytest.raises(setup_mode.SetupModeError, match="real money"):
        setup_mode.refuse_real_money("x", livemode=True)
    settings.DEPLOYMENT_STAGE = "production"
    with pytest.raises(setup_mode.SetupModeError):
        setup_mode.refuse_real_money("x")


def test_the_keys_page_says_so(client, on):
    _mfa(client, make_member(roles=[Role.SYSADMIN]))
    page = client.get(reverse("keys_connections")).content.decode()
    assert 'data-testid="keys-setup-mode"' in page and "Allow live payments is on" in page


# --- Re-entering -------------------------------------------------------------------------


def _ended(b1):
    setup_mode.start()
    setup_mode.end_early(actor=b1)


def test_reentry_is_refused_in_production_settings(settings, b1):
    _ended(b1)
    admin = make_member(roles=[Role.SYSADMIN])
    settings.SEED_DEMO_ALLOWED = False
    settings.DEPLOYMENT_STAGE = "production"
    assert not setup_mode.reentry_allowed()
    with pytest.raises(setup_mode.SetupModeError, match="never in production"):
        setup_mode.reenter(actor=admin, request=fresh(admin))
    assert not setup_mode.on()
    assert AuditEvent.objects.filter(action="setup_mode.refused", metadata__what="reenter").exists()


def test_reentry_page_is_404_off_the_poc(client, settings, b1):
    _ended(b1)
    settings.SEED_DEMO_ALLOWED = False
    _mfa(client, make_member(roles=[Role.SYSADMIN]))
    assert client.post(reverse("setup_mode_reenter")).status_code == 404


def test_a_sysadmin_reenters_on_the_poc_with_a_fresh_check(settings, b1, client):
    _ended(b1)
    settings.SEED_DEMO_ALLOWED = True
    settings.DEPLOYMENT_STAGE = "poc"
    admin = make_member(roles=[Role.SYSADMIN])
    with pytest.raises(setup_mode.SetupModeError, match="Confirm it's you"):
        setup_mode.reenter(actor=admin, request=stale(admin))
    _mfa(client, admin)
    assert client.post(reverse("setup_mode_reenter"), {"reason": "testing"}).status_code == 302
    assert setup_mode.on() and setup_mode.latest().kind == SetupModeEvent.Kind.REENTERED
    assert AuditEvent.objects.filter(action="setup_mode.reentered").exists()


def test_a_board_member_cannot_reenter(settings, b1):
    _ended(b1)
    settings.SEED_DEMO_ALLOWED = True
    settings.DEPLOYMENT_STAGE = "poc"
    with pytest.raises(PermissionDenied):
        setup_mode.reenter(actor=b1, request=fresh(b1))


def test_solo_records_are_append_only(on, b1):
    from core.append_only import AppendOnlyError

    nomination = community.nominate_sysadmin(person=PersonFactory(), actor=b1)
    community.approve_sysadmin(nomination, actor=b1, request=fresh(b1))
    row = SoloApproval.objects.get()
    with pytest.raises(AppendOnlyError):
        row.delete()
    with pytest.raises(AppendOnlyError):
        SetupModeEvent.objects.all().update(kind="started")
