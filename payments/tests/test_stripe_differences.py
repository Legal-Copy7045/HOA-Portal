"""Explain and close a Stripe reconciliation difference (owner 2026-12-04,
D-STRIPE-CLOSE): one person proposes closing one difference with a reason, a
different board member confirms (the manager proposes but never confirms;
owners, auditors and sysadmins do neither); in initial setup mode one board
member with a fresh second factor completes it alone; never on one's own
home; the health count and the board email drop only once confirmed; a new
difference, the same id under another code or with other amounts alerts as
before; records are append-only and every step is audited."""

from __future__ import annotations

import datetime
import time
from types import SimpleNamespace

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.db.utils import DatabaseError
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import make_member
from core import fresh_mfa, security_level, setup_mode
from core.append_only import AppendOnlyError
from core.models import SoloApproval
from core.scoping import system_access
from payments import differences, sync
from payments.differences import DifferenceError
from payments.models import (
    AlertKind,
    ClosureOutcome,
    PaymentAlert,
    StripeDifferenceClosure,
    StripeDifferenceClosureDecision,
    StripePayment,
    StripeReconciliation,
    StripeTestReset,
)
from payments.tests.test_stripe import _paid

pytestmark = pytest.mark.django_db

REASON = "Test card payment left in Stripe after the test database was emptied."
ORPHAN = "ch_test_orphan1"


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


def _orphan(w, sid=ORPHAN, amount=999, line=1, days_ago=3):
    w["fake"].balance.append(
        {
            "id": f"txn_{sid}_{line}",
            "type": "charge",
            "source": sid,
            "amount": amount,
            "fee": 59,
            "net": amount - 59,
            "created": int(timezone.now().timestamp() - days_ago * 86400),
            "livemode": False,
        }
    )
    sync.sync_balance()


@pytest.fixture
def d(w):
    _orphan(w)
    run = sync.reconcile(now=timezone.now() - datetime.timedelta(days=1))  # yesterday's check
    assert {"code": "stripe_without_ledger", "id": ORPHAN} in run.problems
    return {
        **w,
        "board2": make_member(board=True),
        "manager": make_member(roles=[Role.MANAGER]),
        "auditor": make_member(roles=[Role.AUDITOR]),
        "sysadmin": make_member(roles=[Role.SYSADMIN]),
    }


def _propose(d, actor=None, code="stripe_without_ledger", sid=ORPHAN, **kw):
    return differences.propose(
        code=code, stripe_id=sid, reason=REASON, actor=actor or d["board"], **kw
    )


def _health():
    from core.health import run_checks

    (row,) = [r for r in run_checks() if r.key == "payments"]
    return row


# --- Who may propose and confirm -------------------------------------------------------------


@pytest.mark.parametrize("level", security_level.LEVELS)
def test_a_second_board_member_confirms_at_every_level(d, level):
    if security_level.current() != level:
        security_level.set_initial(level)
    closure = _propose(d)
    with pytest.raises(DifferenceError, match="different board member"):
        differences.confirm(closure, actor=d["board"])
    decision = differences.confirm(closure, actor=d["board2"])
    assert decision.outcome == ClosureOutcome.CONFIRMED and not decision.alone
    assert not differences.open_problems()
    with pytest.raises(DifferenceError, match="already decided"):
        differences.confirm(closure, actor=d["board2"])
    assert (
        __import__("core.approval_rules")
        .approval_rules.REGISTRY["stripe.difference_close"]
        .was_always_two
    )


def test_the_manager_proposes_but_never_confirms(d):
    closure = _propose(d, actor=d["manager"])
    with pytest.raises(PermissionDenied):
        differences.confirm(closure, actor=d["manager"])
    differences.confirm(closure, actor=d["board"])
    assert not differences.open_problems()


@pytest.mark.parametrize("who", ["owner", "auditor", "sysadmin"])
def test_owners_auditors_and_sysadmins_can_do_neither(d, who):
    with pytest.raises(PermissionDenied):
        _propose(d, actor=d[who])
    closure = _propose(d)
    with pytest.raises(PermissionDenied):
        differences.confirm(closure, actor=d[who])
    with pytest.raises(PermissionDenied):
        differences.refuse(closure, note="no thanks", actor=d[who])
    assert not StripeDifferenceClosureDecision.objects.exists()


def test_a_reason_is_required_and_length_limited(d):
    for reason in ("", "   ", "too short"):
        with pytest.raises(DifferenceError, match="Explain why"):
            differences.propose(
                code="stripe_without_ledger", stripe_id=ORPHAN, reason=reason, actor=d["board"]
            )
    with pytest.raises(DifferenceError, match="500 characters"):
        differences.propose(
            code="stripe_without_ledger", stripe_id=ORPHAN, reason="x" * 501, actor=d["board"]
        )
    assert not StripeDifferenceClosure.objects.exists()


def test_only_an_open_difference_of_the_latest_check_can_be_closed(d):
    with pytest.raises(DifferenceError, match="not open"):
        _propose(d, sid="ch_test_never_seen")
    with pytest.raises(DifferenceError, match="not open"):
        _propose(d, code="ledger_without_stripe")  # the same id under another code
    _propose(d)
    with pytest.raises(DifferenceError, match="already waiting"):
        _propose(d, actor=d["board2"])


def test_refused_and_withdrawn_proposals_close_nothing(d):
    closure = _propose(d)
    with pytest.raises(DifferenceError, match="Say why"):
        differences.refuse(closure, note="", actor=d["board2"])
    assert differences.refuse(closure, note="Ask Stripe first", actor=d["board2"]).outcome == (
        ClosureOutcome.REFUSED
    )
    assert differences.open_problems()
    again = _propose(d, actor=d["board2"])
    assert differences.refuse(again, note="", actor=d["board2"]).outcome == (
        ClosureOutcome.WITHDRAWN
    )
    assert differences.open_problems()
    assert not differences.closed_list()


# --- Own matters ------------------------------------------------------------------------------


def test_nobody_closes_a_difference_about_their_own_home(client, w):
    _paid(client, w)
    w["fake"].balance.clear()  # the payment never reached Stripe's balance
    sync.sync_balance()
    sync.reconcile(now=timezone.now() + datetime.timedelta(days=2))
    with system_access("t"):
        pi = StripePayment.objects.get().payment_intent_id
    co_owner = make_member(board=True, lots=[w["lot"]])
    other = make_member(board=True)
    with pytest.raises(DifferenceError, match="your own home"):
        differences.propose(
            code="ledger_without_stripe", stripe_id=pi, reason=REASON, actor=co_owner
        )
    assert AuditEvent.objects.filter(action="policy.own_matter_refused").exists()
    closure = differences.propose(
        code="ledger_without_stripe", stripe_id=pi, reason=REASON, actor=w["board"]
    )
    for step in (
        lambda: differences.confirm(closure, actor=co_owner),
        lambda: differences.refuse(closure, note="not mine", actor=co_owner),
    ):
        with pytest.raises(DifferenceError, match="own home"):
            step()
    assert not differences.board_items(co_owner)
    assert differences.board_items(other)
    # Setup mode changes nothing here.
    setup_mode.start(reason="fresh install")
    with pytest.raises(DifferenceError, match="your own home"):
        differences.propose(
            code="ledger_without_stripe",
            stripe_id=pi,
            reason=REASON,
            actor=co_owner,
            request=fresh(co_owner),
        )
    differences.confirm(closure, actor=other)
    assert not differences.open_problems()


def test_a_charge_the_ledger_never_recorded_is_tied_to_its_checkouts_home(w):
    """Aikido #44: ``stripe_without_ledger`` names the charge (ch_), which no
    payment row has; the charge's payment intent, kept from the balance line,
    leads to the checkout that started it, so its home's board member can't
    close it."""
    from community.models import Person
    from payments.models import PendingCheckout

    co_owner = make_member(board=True, lots=[w["lot"]])
    with system_access("t"):
        PendingCheckout.objects.create(
            nonce="n-44",
            lot=w["lot"],
            person=Person.objects.get(user=co_owner),
            user=co_owner,
            method="debit",
            base_cents=999,
            total_cents=999,
            payment_intent_id="pi_test_mine44",
            expires_at=timezone.now() + datetime.timedelta(hours=1),
        )
    w["fake"].balance.append(
        {
            "id": "txn_44",
            "type": "charge",
            "source": {"id": "ch_test_mine44", "payment_intent": "pi_test_mine44"},
            "amount": 999,
            "fee": 59,
            "net": 940,
            "created": int(timezone.now().timestamp() - 3 * 86400),
            "livemode": False,
        }
    )
    sync.sync_balance()
    run = sync.reconcile()
    assert {"code": "stripe_without_ledger", "id": "ch_test_mine44"} in run.problems
    assert differences.tied_to_user(co_owner, "ch_test_mine44")
    assert not differences.tied_to_user(w["board"], "ch_test_mine44")
    with pytest.raises(DifferenceError, match="your own home"):
        _propose(w, actor=co_owner, sid="ch_test_mine44")


# --- Initial setup mode ----------------------------------------------------------------------


def test_in_setup_mode_one_board_member_completes_it_alone(d):
    setup_mode.start(reason="fresh install")
    closure = _propose(d, request=fresh(d["board"]))
    assert closure.decision.outcome == ClosureOutcome.CONFIRMED and closure.decision.alone
    assert SoloApproval.objects.filter(
        action=differences.CONFIRM, target_id=str(closure.pk)
    ).exists()
    assert AuditEvent.objects.filter(action="setup_mode.approved_alone").exists()
    assert not differences.open_problems()


def test_in_setup_mode_without_a_fresh_check_or_as_manager_it_waits(d):
    setup_mode.start(reason="fresh install")
    stale = _propose(d)  # no request: no fresh second factor
    assert not StripeDifferenceClosureDecision.objects.filter(closure=stale).exists()
    differences.refuse(stale, note="", actor=d["board"])
    by_manager = _propose(d, actor=d["manager"], request=fresh(d["manager"]))
    assert not StripeDifferenceClosureDecision.objects.filter(closure=by_manager).exists()


# --- The count, the email and new differences ------------------------------------------------


def _monday():
    now = timezone.localtime()
    return now + datetime.timedelta(days=7 - now.weekday())


def test_health_and_the_email_drop_only_after_confirmation(d, django_capture_on_commit_callbacks):
    assert "1 difference(s) with Stripe" in _health().detail
    closure = _propose(d)
    assert not _health().ok and "1 difference(s)" in _health().detail  # proposed: still counts
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        sync.reconcile(now=_monday())  # said again only on Mondays while nothing is new
    assert any("do not match Stripe" in m.subject for m in mail.outbox)
    differences.confirm(closure, actor=d["board2"])
    assert _health().ok, _health().detail  # at once, before the next run
    with system_access("t"):
        assert not PaymentAlert.objects.filter(
            kind=AlertKind.RECONCILIATION, resolved_at__isnull=True
        ).exists()
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        run = sync.reconcile()
    assert run.ok and run.problems == []
    assert run.closed_problems == [{"code": "stripe_without_ledger", "id": ORPHAN}]
    assert not any("do not match Stripe" in m.subject for m in mail.outbox)
    assert _health().ok


def test_a_new_difference_still_alerts(d, django_capture_on_commit_callbacks):
    differences.confirm(_propose(d), actor=d["board2"])
    _orphan(d, sid="ch_test_orphan2", amount=1500)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        run = sync.reconcile()
    assert not run.ok
    assert run.problems == [{"code": "stripe_without_ledger", "id": "ch_test_orphan2"}]
    assert any("do not match Stripe" in m.subject for m in mail.outbox)
    assert "1 difference(s)" in _health().detail


def test_a_closed_difference_whose_amounts_change_counts_again(d):
    differences.confirm(_propose(d), actor=d["board2"])
    assert sync.reconcile().ok
    _orphan(d, sid=ORPHAN, amount=250, line=2)  # another balance line for the same charge
    run = sync.reconcile()
    assert {"code": "stripe_without_ledger", "id": ORPHAN} in run.problems
    assert not _health().ok


def test_the_same_id_under_another_code_is_not_covered(d):
    differences.confirm(_propose(d), actor=d["board2"])
    still, closed = differences.split(
        [
            {"code": "stripe_without_ledger", "id": ORPHAN},
            {"code": "ledger_without_stripe", "id": ORPHAN},
        ],
        livemode=False,
    )
    assert still == [{"code": "ledger_without_stripe", "id": ORPHAN}]
    assert closed == [{"code": "stripe_without_ledger", "id": ORPHAN}]
    # A closure in test mode covers nothing in live mode.
    assert differences.split(closed, livemode=True)[1] == []


# --- The page ----------------------------------------------------------------------------------


def test_the_page_shows_mode_amount_and_the_form_then_the_closed_list(client, d):
    client.force_login(d["board"])
    page = client.get(reverse("online_payments")).content.decode()
    assert 'data-testid="stripe-difference"' in page and ORPHAN in page
    assert "Test mode" in page and "$9.99" in page and "Explain and close" in page
    response = client.post(
        reverse("stripe_difference_propose"),
        {"code": "stripe_without_ledger", "stripe_id": ORPHAN, "reason": REASON},
    )
    assert response.status_code == 302
    closure = StripeDifferenceClosure.objects.get()
    page = client.get(reverse("online_payments")).content.decode()
    assert "Waiting for a different board member" in page and "Confirm and close" not in page
    client.force_login(d["manager"])  # sees it, cannot confirm
    page = client.get(reverse("online_payments")).content.decode()
    assert "Confirm and close" not in page
    response = client.post(
        reverse("stripe_difference_decide", args=[closure.pk]), {"decision": "confirm"}
    )
    assert response.status_code == 403
    assert not StripeDifferenceClosureDecision.objects.exists()
    client.force_login(d["board2"])
    assert "Confirm and close" in client.get(reverse("online_payments")).content.decode()
    client.post(reverse("stripe_difference_decide", args=[closure.pk]), {"decision": "confirm"})
    page = client.get(reverse("online_payments")).content.decode()
    assert "No open differences." in page
    closed = page[page.index('data-testid="closed-differences"') :]
    assert ORPHAN in closed and REASON in closed and "Test mode" in closed


def test_the_forms_are_post_only_and_refuse_owners(client, d):
    closure = _propose(d)
    client.force_login(d["board2"])
    assert client.get(reverse("stripe_difference_propose")).status_code == 405
    assert client.get(reverse("stripe_difference_decide", args=[closure.pk])).status_code == 405
    client.force_login(d["owner"])
    assert client.get(reverse("online_payments")).status_code == 403
    for url, data in (
        (
            reverse("stripe_difference_propose"),
            {"code": "stripe_without_ledger", "stripe_id": ORPHAN, "reason": REASON},
        ),
        (reverse("stripe_difference_decide", args=[closure.pk]), {"decision": "confirm"}),
    ):
        assert client.post(url, data).status_code == 403
    assert not StripeDifferenceClosureDecision.objects.exists()


def test_my_items_ask_a_second_board_member(d):
    _propose(d)
    assert not differences.board_items(d["board"])
    assert not differences.board_items(d["manager"])
    (item,) = differences.board_items(d["board2"])
    assert "#stripe-differences" in item.url


# --- Audit and append-only ---------------------------------------------------------------------


def test_every_step_is_audited_with_scalars_only(d):
    closure = _propose(d)
    differences.confirm(closure, actor=d["board2"])
    (proposed,) = AuditEvent.objects.filter(action="payments.difference_close_proposed")
    (decided,) = AuditEvent.objects.filter(action="payments.difference_close_decided")
    assert proposed.actor_id == d["board"].pk and decided.actor_id == d["board2"].pk
    assert proposed.metadata == {
        "closure_id": closure.pk,
        "code": "stripe_without_ledger",
        "livemode": False,
    }
    assert decided.metadata["outcome"] == "confirmed" and decided.metadata["how"] == "second"
    for event in (proposed, decided):
        assert all(isinstance(v, str | int | bool) for v in event.metadata.values())
        assert REASON not in str(event.metadata)
    sync.reconcile()
    last = AuditEvent.objects.filter(action="payments.reconciled").latest("id")
    assert last.metadata == {"ok": True, "problems": 0, "closed": 1}


def test_closures_decisions_and_runs_are_append_only(d):
    closure = _propose(d)
    decision = differences.confirm(closure, actor=d["board2"])
    run = StripeReconciliation.objects.first()
    for obj, field in ((closure, "reason"), (decision, "note"), (run, "ok")):
        with pytest.raises(AppendOnlyError):
            obj.save()
        with pytest.raises(AppendOnlyError):
            obj.delete()
        with pytest.raises(AppendOnlyError):
            type(obj).objects.filter(pk=obj.pk).update(**{field: getattr(obj, field)})
    for sql in (
        "UPDATE payments_stripedifferenceclosure SET id = id",
        "DELETE FROM payments_stripedifferenceclosure",
        "UPDATE payments_stripedifferenceclosuredecision SET id = id",
        "DELETE FROM payments_stripedifferenceclosuredecision",
        "TRUNCATE payments_stripetestreset",
        "TRUNCATE payments_stripedifferenceclosure CASCADE",
    ):
        with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(sql)
    assert StripeDifferenceClosure.objects.count() == 1


# --- A test data reset (owner 2026-12-04): test mode only ----------------------------------------


def test_a_reseed_notes_a_test_data_reset_in_test_mode(d):
    row = differences.record_test_reset(dataset="blank")
    assert row is not None and StripeTestReset.objects.count() == 1
    assert AuditEvent.objects.filter(
        action="payments.test_reset_recorded", metadata__reset_id=row.pk
    ).exists()


def test_older_test_objects_close_automatically_newer_ones_still_alert(
    client, d, django_capture_on_commit_callbacks
):
    StripeTestReset.objects.create(reset_at=timezone.now() - datetime.timedelta(days=2))
    _orphan(d, sid="ch_test_after_reset", amount=1200, days_ago=1.5)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        run = sync.reconcile()
    assert run.problems == [{"code": "stripe_without_ledger", "id": "ch_test_after_reset"}]
    assert run.closed_problems == [{"code": "stripe_without_ledger", "id": ORPHAN}]
    assert any("1 difference(s)" in m.body for m in mail.outbox)  # only the newer one
    (closure,) = StripeDifferenceClosure.objects.all()
    assert closure.automatic and closure.proposed_by is None
    assert closure.decision.decided_by is None and closure.decision.outcome == "confirmed"
    assert closure.reason.startswith("Test data reset on ")
    event = AuditEvent.objects.get(action="payments.difference_closed_automatically")
    assert event.actor_id is None and event.metadata["closure_id"] == closure.pk
    assert sync.reconcile().closed_problems == run.closed_problems  # closed once, stays closed
    assert StripeDifferenceClosure.objects.count() == 1
    client.force_login(d["board"])
    page = client.get(reverse("online_payments")).content.decode()
    closed = page[page.index('data-testid="closed-differences"') :]
    assert "Closed automatically: test data reset" in closed and ORPHAN in closed
    assert "ch_test_after_reset" in page[: page.index('data-testid="closed-differences"')]


def test_with_live_keys_a_reset_does_nothing_to_differences(d, settings):
    settings.STRIPE_SECRET_KEY = "rk_live_" + "L" * 24
    settings.DEPLOYMENT_STAGE = "production"
    settings.PAYMENTS_LIVE_ALLOWED = True
    from payments.providers import config

    assert config().available and config().livemode
    assert differences.record_test_reset(dataset="blank") is None
    assert not StripeTestReset.objects.exists()
    # Even with a reset on record, live differences are never closed by it.
    StripeTestReset.objects.create(reset_at=timezone.now())
    live = [{"code": "stripe_without_ledger", "id": "ch_live_x"}]
    assert differences.close_for_test_resets(live, livemode=True) == 0
    assert not StripeDifferenceClosure.objects.exists()


def test_a_payouts_lines_carry_their_payment_intent(monkeypatch, settings):
    """0.118 Aikido PR comment: the payout's own balance lines are read with
    their source expanded, so an older charge found only through a payout
    keeps its payment intent (the tie to its home)."""
    from payments import stripe_api

    asked = []

    def balance(params):
        asked.append(params)
        return {"data": [], "has_more": False}

    def payouts(params):
        return {
            "data": [{"id": "po_test_1", "status": "paid", "livemode": False, "amount": 0}],
            "has_more": False,
        }

    monkeypatch.setattr(sync, "config", lambda: SimpleNamespace(available=True, livemode=False))
    monkeypatch.setattr(stripe_api, "list_balance_transactions", balance)
    monkeypatch.setattr(stripe_api, "list_payouts", payouts)
    sync.sync_balance()
    by_payout = [p for p in asked if p.get("payout") == "po_test_1"]
    assert by_payout and all(p.get("expand") == ["data.source"] for p in by_payout)
