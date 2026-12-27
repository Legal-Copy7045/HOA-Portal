"""Refund requests for online payments (owner 2026-12-17, D-REFUND-REQUEST):
a board member asks to refund part of an online payment (an owner who paid
$400 instead of $40), a different board member approves by the approval
rule ``payments.refund_request``, the refund is made in the Stripe
Dashboard (the portal's key cannot refund) and the poller records it on the
account when it shows up; a refund of another amount is flagged; an
approved refund not made is reminded and may be cancelled; never on one's
own home; owners are emailed without naming the payment supplier; records
are append-only."""

from __future__ import annotations

import datetime
import time
from types import SimpleNamespace
from unittest import mock

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.db.utils import DatabaseError
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import ContactProfile, Role
from community.tests.factories import make_member
from core import approval_rules, fresh_mfa
from core.append_only import AppendOnlyError
from core.models import ApprovalRuleUse
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import services as ledger
from ledger.models import LedgerEntry
from payments import refund_requests, sync
from payments.models import (
    AlertKind,
    PaymentAlert,
    RefundRequest,
    RefundStep,
    RefundStepKind,
    StripePayment,
)
from payments.refund_requests import RefundRequestError
from payments.tests.test_stripe import _paid

pytestmark = pytest.mark.django_db

REASON = "Paid $400 instead of $40"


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


def _payment():
    with system_access("t"):
        return StripePayment.objects.select_related("lot", "entry", "checkout").get()


@pytest.fixture
def r(client, w):
    """An owner paid the $100 pond fee by debit card (no surcharge); the fee
    was then taken back, so the account holds a $100 credit."""
    _paid(client, w, "debit", funding="debit")
    ledger.reverse_entry(w["c1"], reason="Charged in error", actor=w["board"])
    payment = _payment()
    assert ledger.balance(w["lot"].pk) == 5_000 - 10_000
    return {
        **w,
        "payment": payment,
        "board2": make_member(board=True),
        "board3": make_member(board=True),
        "manager": make_member(roles=[Role.MANAGER]),
        "auditor": make_member(roles=[Role.AUDITOR]),
    }


def _ask(r, cents=5_000, actor=None, **kw):
    return refund_requests.propose(
        r["payment"], account_cents=cents, reason=REASON, actor=actor or r["board"], **kw
    )


def _refund_at_stripe(r, amount, rid="re_test_refund1"):
    r["fake"].refunds[r["payment"].charge_id] = [
        *r["fake"].refunds.get(r["payment"].charge_id, []),
        {"id": rid, "amount": amount, "status": "succeeded"},
    ]


def test_the_refund_email_waits_for_the_recording_to_commit(r, django_capture_on_commit_callbacks):
    """0.137.0 review, catch-up #249: the owners' email is sent after the
    refund is recorded, never from inside the transaction."""
    req = _ask(r)
    refund_requests.approve(req, actor=r["board2"])
    _refund_at_stripe(r, 5_000)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=False) as later:
        assert sync.poll_recent_refunds() == 1
    assert not [m for m in mail.outbox if "Your refund" in m.subject]
    with django_capture_on_commit_callbacks(execute=True):
        for callback in later:
            callback()
    assert [m for m in mail.outbox if "Your refund" in m.subject]


# --- Asking and approving -----------------------------------------------------------------


def test_a_second_board_member_approves_and_the_poller_records_it(
    r, django_capture_on_commit_callbacks
):
    req = _ask(r)
    assert refund_requests.status(req) == "waiting"
    assert req.stripe_cents == req.account_cents == 5_000  # debit: no surcharge
    with pytest.raises(RefundRequestError, match="different board member"):
        refund_requests.approve(req, actor=r["board"])
    refund_requests.approve(req, actor=r["board2"])
    assert refund_requests.status(req) == "approved"
    steps = refund_requests.describe(req, r["board2"])["stripe_steps"]
    assert any(r["payment"].payment_intent_id in s for s in steps)
    assert any("$50.00" in s for s in steps)
    # Nothing is refunded by the portal: the key cannot.
    assert not [c for c in r["fake"].posts() if "refund" in c["path"]]
    _refund_at_stripe(r, 5_000)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        assert sync.poll_recent_refunds() == 1
    assert refund_requests.status(req) == "recorded"
    assert ledger.balance(r["lot"].pk) == -5_000 + 5_000
    with system_access("t"):
        alert = PaymentAlert.objects.get(kind=AlertKind.REFUND)
    assert alert.resolved_at is not None and "Recorded automatically" in alert.resolution
    # The owners are told, without naming the payment supplier.
    (sent,) = [m for m in mail.outbox if "Your refund" in m.subject]
    assert r["owner"].email in sent.to
    assert "$50.00" in sent.body and "Stripe" not in sent.body + sent.subject
    assert AuditEvent.objects.filter(action="payments.refund_request_recorded").exists()
    # Seen again by the daily check: nothing twice.
    sync.poll_recorded()
    assert ledger.balance(r["lot"].pk) == 0


def test_the_amount_is_at_most_the_payment_left_and_the_credit(r):
    with pytest.raises(RefundRequestError, match="more than is left of the payment"):
        _ask(r, cents=10_001)
    ledger.post_charge(
        lot=r["lot"], kind="other_charge", amount_cents=3_000, description="Fee", actor=SYSTEM
    )
    with pytest.raises(RefundRequestError, match="more than the account's credit"):
        _ask(r, cents=3_000)
    with pytest.raises(RefundRequestError, match="amount"):
        _ask(r, cents=0)
    with pytest.raises(RefundRequestError, match="reason"):
        refund_requests.propose(r["payment"], account_cents=100, reason="", actor=r["board"])
    _ask(r, cents=2_000)
    with pytest.raises(RefundRequestError, match="already open"):
        _ask(r, cents=100)


def test_an_old_payment_is_refunded_by_check_instead(r, time_machine):
    time_machine.move_to(timezone.now() + datetime.timedelta(days=refund_requests.MAX_DAYS + 1))
    with pytest.raises(RefundRequestError, match="by check"):
        _ask(r)
    assert not refund_requests.refundable_entry_ids(r["lot"].pk)


def test_a_card_surcharge_goes_back_in_proportion(client, w):
    _paid(client, w, "credit")  # $100.00 + 3% = $103.00
    ledger.reverse_entry(w["c1"], reason="Charged in error", actor=w["board"])
    req = refund_requests.propose(_payment(), account_cents=5_000, reason=REASON, actor=w["board"])
    assert req.stripe_cents == 5_150
    from payments.services import surcharge_share

    assert 5_150 - surcharge_share(_payment(), 0, 0, 5_150) == 5_000


def test_who_may_ask_and_approve(r):
    for who in ("manager", "auditor", "owner"):
        with pytest.raises(PermissionDenied):
            _ask(r, actor=r[who])
    req = _ask(r)
    for who in ("manager", "auditor", "owner"):
        with pytest.raises(PermissionDenied):
            refund_requests.approve(req, actor=r[who])


def test_nobody_acts_on_their_own_home(r):
    member = make_member(board=True, lots=[r["lot"]])
    with pytest.raises(RefundRequestError):
        _ask(r, actor=member)
    req = _ask(r)
    with pytest.raises(RefundRequestError):
        refund_requests.approve(req, actor=member)
    assert AuditEvent.objects.filter(outcome="denied").exists()
    assert not refund_requests.board_items(member)


def test_refuse_and_withdraw(r):
    req = _ask(r)
    with pytest.raises(RefundRequestError, match="why"):
        refund_requests.refuse(req, note="", actor=r["board2"])
    step = refund_requests.refuse(req, note="Owner wants a credit", actor=r["board2"])
    assert step.kind == RefundStepKind.REFUSED
    with pytest.raises(RefundRequestError, match="already decided"):
        refund_requests.approve(req, actor=r["board3"])
    again = _ask(r)
    assert refund_requests.refuse(again, note="", actor=r["board"]).kind == "withdrawn"


# --- The approval rule (D181) ---------------------------------------------------------------


def test_set_to_one_board_member_the_asker_completes_it_alone_recorded(r):
    # Trusted set-up: the board's recorded value, at once (core/tests/test_approval_rules.py).
    approval_rules._record(
        refund_requests.RULE, approval_rules.APPROVERS, approval_rules.ONE, actor=None, how="test"
    )
    req = _ask(r, request=fresh(r["board"]))
    assert refund_requests.status(req) == "approved"
    assert ApprovalRuleUse.objects.filter(key=refund_requests.RULE).exists()


def test_in_setup_mode_one_board_member_completes_it_alone(r, monkeypatch):
    monkeypatch.setattr(approval_rules, "_setup_alone", lambda actor, request: True)
    req = _ask(r, request=fresh(r["board"]))
    assert refund_requests.status(req) == "approved"
    with system_access("t"):
        assert RefundStep.objects.get(request=req, kind="approved").alone


# --- Another amount; never made ----------------------------------------------------------------


def test_a_refund_of_another_amount_is_flagged_not_recorded(r):
    req = _ask(r)
    refund_requests.approve(req, actor=r["board2"])
    _refund_at_stripe(r, 4_000)
    sync.poll_recent_refunds()
    assert refund_requests.status(req) == "approved"
    assert refund_requests.describe(req)["mismatch"]
    with system_access("t"):
        alert = PaymentAlert.objects.get(kind=AlertKind.REFUND)
    assert alert.resolved_at is None and "record this one by hand" in alert.detail
    assert ledger.balance(r["lot"].pk) == -5_000  # nothing recorded by itself
    # The manual path still works, then the request is cancelled.
    from payments.services import record_refund

    record_refund(alert, actor=r["board3"])
    refund_requests.cancel(req, note="Refunded $40 by hand", actor=r["board3"])
    assert refund_requests.status(req) == "canceled"


def test_an_approved_refund_not_made_is_reminded_once_and_shown_to_every_board_member(
    r, django_capture_on_commit_callbacks
):
    req = _ask(r)
    refund_requests.approve(req, actor=r["board2"])
    titles = [i.title for i in refund_requests.board_items(r["board2"])]
    assert any("at Stripe" in t for t in titles)
    assert not [i for i in refund_requests.board_items(r["board3"]) if "at Stripe" in i.title]
    later = timezone.now() + datetime.timedelta(days=refund_requests.REMIND_DAYS, hours=1)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        assert refund_requests.remind(now=later) == 1
        assert refund_requests.remind(now=later) == 0
    assert any("not made" in m.subject for m in mail.outbox)


def test_cancel_needs_a_reason_and_an_approved_request(r):
    req = _ask(r)
    with pytest.raises(RefundRequestError, match="approved"):
        refund_requests.cancel(req, note="No longer needed", actor=r["board2"])
    refund_requests.approve(req, actor=r["board2"])
    with pytest.raises(RefundRequestError, match="why"):
        refund_requests.cancel(req, note="", actor=r["board3"])
    refund_requests.cancel(req, note="Paid back by check", actor=r["board3"])
    _refund_at_stripe(r, 5_000)
    sync.poll_recorded()
    with system_access("t"):
        assert PaymentAlert.objects.get(kind=AlertKind.REFUND).resolved_at is None


def test_a_refund_seen_while_the_request_waits_is_left_to_the_board(r):
    _ask(r)
    _refund_at_stripe(r, 5_000)
    sync.poll_recorded()
    with system_access("t"):
        alert = PaymentAlert.objects.get(kind=AlertKind.REFUND)
    assert alert.resolved_at is None and "waiting for approval" in alert.detail


def test_one_already_refunded_at_stripe_is_not_approved(r):
    req = _ask(r)
    _refund_at_stripe(r, 5_000)
    sync.poll_recorded()
    with pytest.raises(RefundRequestError, match="already shows a refund"):
        refund_requests.approve(req, actor=r["board2"])


# --- Pages -------------------------------------------------------------------------------------


def test_the_pages(client, r):
    client.force_login(r["board"])
    page = client.get(reverse("lot_ledger", args=[r["lot"].pk])).content.decode()
    assert reverse("refund_request_new", args=[r["payment"].pk]) in page
    url = reverse("refund_request_new", args=[r["payment"].pk])
    assert "Most you can refund" in client.get(url).content.decode()
    response = client.post(url, {"amount": "50.00", "reason": REASON})
    with system_access("t"):
        req = RefundRequest.objects.get()
    assert response.status_code == 302
    assert (
        "Refunds of online payments"
        in client.get(reverse("lot_ledger", args=[r["lot"].pk])).content.decode()
    )
    client.force_login(r["board2"])
    client.post(reverse("refund_request_decide", args=[req.pk]), {"decision": "approve"})
    body = client.get(reverse("refund_request", args=[req.pk])).content.decode()
    assert "Make the refund in the Stripe Dashboard" in body
    assert f"dashboard.stripe.com/test/payments/{r['payment'].payment_intent_id}" in body


def test_owners_and_staff_without_the_permission_never_see_a_request(client, r):
    req = _ask(r)
    for who in ("owner", "owner_b", "manager"):
        client.force_login(r[who])
        assert client.get(reverse("refund_request", args=[req.pk])).status_code in (403, 404)
        assert client.get(reverse("refund_request_new", args=[r["payment"].pk])).status_code in (
            403,
            404,
        )
    with system_access("t"):
        assert not RefundRequest.objects.for_user(r["owner"]).exists()


# --- Records -----------------------------------------------------------------------------------


def test_records_are_append_only(r):
    req = _ask(r)
    refund_requests.approve(req, actor=r["board2"])  # a step to refuse changing
    with pytest.raises(AppendOnlyError):
        req.save()
    with pytest.raises(AppendOnlyError):
        RefundRequest.objects.unscoped("t").filter(pk=req.pk).update(reason="x")
    for sql in (
        "UPDATE payments_refundrequest SET id = id",
        "DELETE FROM payments_refundrequest",
        "UPDATE payments_refundstep SET id = id",
        "DELETE FROM payments_refundstep",
    ):
        with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cur:
            cur.execute(sql)


def test_one_decision_per_request_in_the_database(r):
    req = _ask(r)
    refund_requests.approve(req, actor=r["board2"])
    with pytest.raises(DatabaseError), transaction.atomic():
        RefundStep.objects.create(request=req, kind="refused", by=r["board3"])


def test_system_recording_needs_no_person(r):
    """The poller records as the system (no actor), audited without a person."""
    req = _ask(r)
    refund_requests.approve(req, actor=r["board2"])
    _refund_at_stripe(r, 5_000)
    sync.poll_recorded()
    event = AuditEvent.objects.get(action="payments.refund_request_recorded")
    assert event.actor_id is None
    assert SYSTEM is not None


# --- Seen within the quarter hour (owner 2026-12-17) ------------------------------------------


def test_a_refund_made_at_stripe_without_a_request_shows_within_the_quarter_hour(r):
    _refund_at_stripe(r, 2_500)
    assert sync.poll_recent_refunds() == 1
    with system_access("t"):
        alert = PaymentAlert.objects.get(kind=AlertKind.REFUND)
    assert alert.resolved_at is None and alert.amount_cents == 2_500
    before = len(r["fake"].calls)
    assert sync.poll_recent_refunds() == 0  # seen: no call about the payment
    assert len(r["fake"].calls) - before == 2  # the refunds list and the disputes list
    assert not [c for c in r["fake"].posts() if "refund" in c["path"]]


def test_an_older_refund_waits_for_the_daily_check(r):
    old = int((timezone.now() - datetime.timedelta(hours=sync.RECENT_HOURS + 1)).timestamp())
    r["fake"].refunds[r["payment"].charge_id] = [
        {"id": "re_test_old1", "amount": 1_000, "status": "succeeded", "created": old}
    ]
    assert sync.poll_recent_refunds() == 0
    sync.poll_recorded()
    with system_access("t"):
        assert PaymentAlert.objects.filter(kind=AlertKind.REFUND).count() == 1


# --- Release 0.137.0 review and Aikido fixes ------------------------------------------------


def test_a_pending_refund_is_recorded_only_once_it_succeeds(r):
    """Aikido 0.137 (high): a pending refund may still fail, so it is not
    booked or told to the owners until Stripe says it succeeded."""
    req = _ask(r)
    refund_requests.approve(req, actor=r["board2"])
    charge = r["payment"].charge_id
    r["fake"].refunds[charge] = [{"id": "re_test_pend1", "amount": 5_000, "status": "pending"}]
    mail.outbox.clear()
    sync.poll_recent_refunds()
    assert refund_requests.status(req) == "approved"
    assert ledger.balance(r["lot"].pk) == -5_000
    assert not [m for m in mail.outbox if "Your refund" in m.subject]
    with system_access("t"):
        assert not PaymentAlert.objects.filter(kind=AlertKind.REFUND).exists()
    r["fake"].refunds[charge] = [{"id": "re_test_pend1", "amount": 5_000, "status": "succeeded"}]
    assert sync.poll_recent_refunds() == 1  # read again: it was never marked seen
    assert refund_requests.status(req) == "recorded"
    assert ledger.balance(r["lot"].pk) == 0


def test_after_a_refund_of_another_amount_nothing_more_is_recorded_by_itself(r):
    """Release 0.137.0 review BUG-005 and Aikido: once a different amount is
    seen, a later refund of the approved amount is left to the board too."""
    req = _ask(r)
    refund_requests.approve(req, actor=r["board2"])
    _refund_at_stripe(r, 1_000, rid="re_test_part1")
    sync.poll_recent_refunds()
    _refund_at_stripe(r, 5_000, rid="re_test_full1")
    sync.poll_recent_refunds()
    assert refund_requests.status(req) == "approved"
    assert ledger.balance(r["lot"].pk) == -5_000  # nothing recorded by itself
    with system_access("t"):
        assert PaymentAlert.objects.filter(kind=AlertKind.REFUND, resolved_at=None).count() == 2


def test_a_check_refund_and_a_refund_request_never_share_the_same_credit(r):
    """Release 0.137.0 review BUG-001: Disbursements and refund requests count
    each other's reservations on the account."""
    from ledger import disbursements as disb

    with system_access("t"):
        account = r["payment"].entry.account
    disb.propose_refund(
        account=account,
        amount_cents=3_000,
        forwarding_address="9 Elsewhere Road\nSomewhere, PA 17000",
        actor=r["manager"],
    )
    assert refund_requests.limits(r["payment"])["credit_cents"] == 2_000
    with pytest.raises(RefundRequestError, match="more than the account's credit"):
        _ask(r, cents=2_001)
    _ask(r, cents=2_000)
    with system_access("t"):
        assert disb.refund_defaults(account)["available_cents"] == 0
        assert disb.reserved_cents(account.pk) == 5_000


def test_approval_rechecks_the_online_window(r, time_machine):
    """Release 0.137.0 review BUG-006."""
    req = _ask(r)
    time_machine.move_to(timezone.now() + datetime.timedelta(days=refund_requests.MAX_DAYS + 1))
    with pytest.raises(RefundRequestError, match="by check"):
        refund_requests.approve(req, actor=r["board2"])
    assert refund_requests.status(req) == "waiting"


def test_a_failure_while_recording_still_leaves_the_board_an_item(r, monkeypatch):
    """Release 0.137.0 review BUG-003: the refund is already marked seen, so an
    unexpected error must not lose the board's "Refund to record" item."""
    req = _ask(r)
    refund_requests.approve(req, actor=r["board2"])

    def broken(*a, **k):
        raise RuntimeError("database went away")

    monkeypatch.setattr(refund_requests, "_record", broken)
    _refund_at_stripe(r, 5_000)
    sync.poll_recent_refunds()
    with system_access("t"):
        alert = PaymentAlert.objects.get(kind=AlertKind.REFUND)
    assert alert.resolved_at is None and "could not be recorded" in alert.detail


def test_after_a_sale_the_refund_email_goes_to_the_sellers_not_the_buyers(
    r, django_capture_on_commit_callbacks
):
    """Release 0.137.0 review BUG-002 / EXP-001 (ownership transfer): the seller's
    payment refunded from the seller's account is never told to the buyer."""
    from community import services as community
    from community.models import ContactProfile
    from community.tests.factories import PersonFactory

    req = _ask(r)
    refund_requests.approve(req, actor=r["board2"])
    buyer = PersonFactory(display_name="Casey Buyer", email="casey.buyer@example.test")
    with system_access("t"):
        ContactProfile.objects.create(person=buyer, electronic_notice_consent=True)
    community.transfer_lot(r["lot"], new_owners=[buyer], actor=SYSTEM)
    _refund_at_stripe(r, 5_000)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        sync.poll_recent_refunds()
    assert refund_requests.status(req) == "recorded"
    (sent,) = [m for m in mail.outbox if "Your refund" in m.subject]
    assert r["owner"].email in sent.to
    assert "casey.buyer@example.test" not in sent.to


def test_a_pending_refund_without_a_request_still_reaches_the_board_at_once(r):
    """Aikido 0.137 round 2: without an approved request a pending refund is
    shown to the board as before (recorded by hand), so it can't drop out of
    the two-hour window unseen."""
    r["fake"].refunds[r["payment"].charge_id] = [
        {"id": "re_test_pend2", "amount": 2_500, "status": "pending"}
    ]
    assert sync.poll_recent_refunds() == 1
    with system_access("t"):
        alert = PaymentAlert.objects.get(kind=AlertKind.REFUND)
    assert alert.resolved_at is None and alert.amount_cents == 2_500
    assert ledger.balance(r["lot"].pk) == -5_000  # nothing recorded by itself


def test_the_owners_are_told_only_once_the_refund_is_committed(
    r, django_capture_on_commit_callbacks
):
    # 0.137.0 review (queued): the email waits for the recording transaction to commit.
    req = _ask(r)
    refund_requests.approve(req, actor=r["board2"])
    _refund_at_stripe(r, 5_000)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=False) as waiting:
        sync.poll_recent_refunds()
    assert refund_requests.status(req) == "recorded"
    assert not [m for m in mail.outbox if "Your refund" in m.subject]
    with django_capture_on_commit_callbacks(execute=True):  # sending queues its own
        for callback in waiting:
            callback()
    assert [m for m in mail.outbox if "Your refund" in m.subject]


def test_a_failure_telling_the_owners_never_undoes_the_recorded_refund(
    r, django_capture_on_commit_callbacks
):
    # 0.138.0 Aikido: the email runs after the commit; if it fails the refund stays recorded
    # and the alert resolved, and the failure is audited.
    from audit.models import AuditEvent

    req = _ask(r)
    refund_requests.approve(req, actor=r["board2"])
    _refund_at_stripe(r, 5_000)
    with (
        mock.patch.object(refund_requests, "tell_owners", side_effect=RuntimeError("mail down")),
        django_capture_on_commit_callbacks(execute=True),
    ):
        assert sync.poll_recent_refunds() == 1
    assert refund_requests.status(req) == "recorded"
    with system_access("t"):
        alert = PaymentAlert.objects.get(kind=AlertKind.REFUND)
    assert alert.resolved_at is not None
    assert AuditEvent.objects.filter(action="payments.refund_owners_not_told").exists()


def test_a_payment_moved_since_the_approval_is_left_to_the_board(r, monkeypatch):
    """Stand-in SIR-515 (catch-up #326): approved on one account, the payment has since
    moved to another; it is never recorded there by itself (no credit check, the wrong
    owners told), the board gets its "Refund to record" item."""
    from types import SimpleNamespace

    req = _ask(r)
    refund_requests.approve(req, actor=r["board2"])
    monkeypatch.setattr(
        ledger, "live_copy", lambda entry: SimpleNamespace(account_id=req.account_id + 1000)
    )
    _refund_at_stripe(r, 5_000)
    sync.poll_recent_refunds()
    assert refund_requests.status(req) == "approved"
    with system_access("t"):
        alert = PaymentAlert.objects.get(kind=AlertKind.REFUND)
    assert alert.resolved_at is None and "moved to another account" in alert.detail


def test_a_payment_that_moves_while_its_refund_is_recorded_is_left_to_the_board(r):
    """CodeRabbit on PR 463: the approved account is checked again under the payment's lock."""
    req = _ask(r)
    with system_access("t"):
        payment = req.payment
        before = LedgerEntry.objects.count()
    with pytest.raises(ledger.LedgerError, match="moved to another account"):
        ledger.record_online_refund(
            payment=payment.entry,
            amount_cents=100,
            refund_id="re_test000463",
            actor=SYSTEM,
            approved_account_id=req.account_id + 1000,
        )
    with system_access("t"):
        assert LedgerEntry.objects.count() == before


# --- A payment moved to another account (catch-up #462 SIR-954) ---------------------------


def test_a_moved_payment_is_refunded_from_the_account_it_is_on_now(r):
    from payments.tests.test_refund_receipt import _moved_to_the_buyer

    _buyer, copy = _moved_to_the_buyer(r, r["payment"])
    room = refund_requests.limits(r["payment"])
    assert room["why"] == ""
    # The buyer's account holds the moved $100 and owes nothing of the seller's.
    assert room["credit_cents"] == -ledger.balance(r["lot"].pk, account=copy.account_id)
    req = _ask(r)
    assert req.account_id == copy.account_id
    refund_requests.approve(req, actor=r["board2"])
    _refund_at_stripe(r, 5_000)
    assert sync.poll_recent_refunds() == 1
    assert refund_requests.status(req) == "recorded"
    with system_access("t"):
        entry = RefundStep.objects.get(request=req, kind=RefundStepKind.RECORDED).entry
    assert entry.account_id == copy.account_id


def test_a_request_is_not_approved_once_its_payment_has_moved(r):
    from payments.tests.test_refund_receipt import _moved_to_the_buyer

    req = _ask(r)
    _moved_to_the_buyer(r, r["payment"])
    with pytest.raises(RefundRequestError, match="moved to another account"):
        refund_requests.approve(req, actor=r["board2"])
    assert refund_requests.status(req) == "waiting"


def test_nobody_asks_for_a_refund_on_the_account_their_own_home_now_holds(r):
    """The account the payment moved to is an own matter too (D65, D87)."""
    from payments.tests.test_refund_receipt import _moved_to_the_buyer

    _buyer, copy = _moved_to_the_buyer(r, r["payment"])
    with mock.patch("payments.refund_requests.conflicts.refuse") as refuse:
        refund_requests._refuse_own(r["board"], r["payment"], "refund_request", None)
    asked = {(type(c.args[1]).__name__, c.args[1].pk) for c in refuse.call_args_list}
    assert ("Account", copy.account_id) in asked
    assert ("Account", r["payment"].entry.account_id) in asked


def test_a_payment_reversed_for_good_cannot_be_refunded(r):
    ledger.reverse_entry(r["payment"].entry, reason="Entered in error", actor=r["board"])
    with pytest.raises(RefundRequestError, match="reversed on the account"):
        _ask(r)


def test_the_first_payer_never_decides_a_moved_payments_refund(r):
    """Stand-in SIR-4001: the money goes back to the seller's own card, so a seller on the
    board neither approves, refuses nor cancels it, whoever's account it is on now."""
    from community.models import SeatType
    from community.services import record_board_seat
    from payments.tests.test_refund_receipt import _moved_to_the_buyer

    _moved_to_the_buyer(r, r["payment"])
    with system_access("t"):
        seller = type(r["owner"]).objects.get(pk=r["owner"].pk)
        record_board_seat(
            person=seller.person,
            seat_type=SeatType.OWNER_ELECTED,
            term_start=timezone.localdate() - datetime.timedelta(days=30),
            actor=SYSTEM,
        )
    seller = type(seller).objects.get(pk=seller.pk)
    with pytest.raises((RefundRequestError, PermissionDenied)):
        _ask(r, actor=seller)
    req = _ask(r)
    assert refund_requests.describe(req, seller)["can_approve"] is False
    for step, words in (
        (refund_requests.approve, {}),
        (refund_requests.refuse, {"note": "No"}),
    ):
        with pytest.raises((RefundRequestError, PermissionDenied)):
            step(req, actor=seller, **words)
    assert refund_requests.status(req) == "waiting"
    refund_requests.approve(req, actor=r["board2"])
    with pytest.raises((RefundRequestError, PermissionDenied)):
        refund_requests.cancel(req, note="No", actor=seller)
    assert refund_requests.status(req) == "approved"


def test_whoever_paid_never_asks_for_or_approves_the_refund(r):
    """Stand-in SIR-4601: a payer no longer on the deed or the account is refused too."""
    from core import conflicts

    payer = make_member(board=True)
    payment = StripePayment.objects.unscoped("t").select_related("checkout").get()
    assert not conflicts.is_own(payer, payment)
    payment.checkout.user = payer
    assert conflicts.is_own(payer, payment)
    with pytest.raises(RefundRequestError):
        refund_requests.propose(payment, account_cents=5_000, reason=REASON, actor=payer)


def test_an_account_the_payment_only_passed_through_counts_too(r):
    """Release 0.166 review SEC-003: moved twice, the account in the middle was missed."""
    from community.models import Account
    from ledger.models import LedgerEntry
    from payments.tests.test_refund_receipt import _moved_to_the_buyer

    payment = r["payment"]
    _buyer, copy = _moved_to_the_buyer(r, payment)
    with system_access("t"):
        ledger.reverse_entry(copy, reason="Moved back", actor=r["board"])
        LedgerEntry.objects.create(
            lot_id=copy.lot_id,
            account_id=payment.entry.account_id,
            posted_on=copy.posted_on,
            kind=copy.kind,
            amount_cents=copy.amount_cents,
            description=copy.description,
            reference=copy.reference,
            moved_from=copy,
        )
        assert payment.every_account_id() == {payment.entry.account_id, copy.account_id}
        assert Account.objects.get(pk=copy.account_id) in refund_requests._matters(payment)


def test_the_page_offers_the_refund_on_the_copy_a_payment_is_now(client, r):
    """Stand-in SIR-4003: the first entry is reversed, so only the copy carries the link."""
    from payments.tests.test_refund_receipt import _moved_to_the_buyer

    _buyer, copy = _moved_to_the_buyer(r, r["payment"])
    found = refund_requests.refundable_entry_ids(r["lot"].pk)
    assert found[copy.pk] == r["payment"].pk
    client.force_login(r["board"])
    page = client.get(reverse("lot_ledger", args=[r["lot"].pk])).content.decode()
    assert reverse("refund_request_new", args=[r["payment"].pk]) in page


def test_the_page_offers_no_refund_form_to_whoever_paid(client, r):
    """Stand-in SIR-5955: the form was shown, then refused."""
    url = reverse("refund_request_new", args=[r["payment"].pk])
    client.force_login(r["board"])
    assert 'name="amount"' in client.get(url).content.decode()
    with system_access("t"):
        type(r["payment"].checkout).objects.filter(pk=r["payment"].checkout_id).update(
            user=r["board"]
        )
    assert 'name="amount"' not in client.get(url).content.decode()


def test_the_new_owners_never_read_the_sellers_payment(r, django_capture_on_commit_callbacks):
    """Stand-in SIR-4004: they hear of the refund on their account; the payer hears of
    their own payment, without a line on an account that isn't theirs."""
    from payments.tests.test_refund_receipt import _moved_to_the_buyer

    buyer, _copy = _moved_to_the_buyer(r, r["payment"])
    with system_access("t"):  # the buyer chose email for notices
        ContactProfile.objects.update_or_create(
            person=buyer.person, defaults={"electronic_notice_consent": True}
        )
    req = _ask(r)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        assert refund_requests.tell_owners(req, r["payment"], refund_cents=5_000) == 2
    sent = {m.to[0]: m.body for m in mail.outbox}
    number = r["payment"].receipt_number
    assert number in sent[r["owner"].email] and "portal shows" not in sent[r["owner"].email]
    assert number not in sent[buyer.email] and "$100.00" not in sent[buyer.email]
    assert "$50.00" in sent[buyer.email] and "portal shows" in sent[buyer.email]
    # Release 0.166 review SIR-513: never the payer's card surcharge.
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        refund_requests.tell_owners(req, r["payment"], refund_cents=5_150)
    sent = {m.to[0]: m.body for m in mail.outbox}
    assert "$51.50" in sent[r["owner"].email]
    assert "$50.00" in sent[buyer.email] and "$51.50" not in sent[buyer.email]


def test_a_refund_that_failed_can_be_made_again(r):
    """CodeRabbit sweep, payments F025: it went on counting as refunded."""
    from payments import refund_receipts
    from payments.models import EventKind, RefundState, StripeEvent
    from payments.services import refund_portions

    full = refund_requests.limits(r["payment"])["left_cents"]
    _refund_at_stripe(r, 10_000)
    sync.poll_recent_refunds()
    assert refund_requests.limits(r["payment"])["left_cents"] == 0
    with system_access("t"):
        event = StripeEvent.objects.get(kind=EventKind.REFUND_SEEN)
        refund_receipts.note_status(r["payment"], event.stripe_id, RefundState.FAILED, "6789")
        assert refund_portions(r["payment"]) == []
    assert refund_requests.limits(r["payment"])["left_cents"] == full == 10_000


def test_a_failed_refunds_surcharge_is_put_back_in_the_books(client, w):
    """On the day it failed, never by changing the day it was seen."""
    from payments import refund_receipts
    from payments.models import EventKind, RefundState, StripeEvent
    from payments.services import journal_items

    _paid(client, w, "credit", funding="credit")
    payment = _payment()
    assert payment.surcharge_cents
    w["fake"].refunds[payment.charge_id] = [
        {"id": "re_test_fail1", "amount": payment.total_cents, "status": "pending"}
    ]
    sync.poll_recent_refunds()
    today = timezone.localdate()

    def refunds():
        return [x[2] for x in journal_items(today, today)["surcharge_refunds"]]

    assert refunds() == [payment.surcharge_cents]
    with system_access("t"):
        event = StripeEvent.objects.get(kind=EventKind.REFUND_SEEN)
        refund_receipts.note_status(payment, event.stripe_id, RefundState.FAILED, "4242")
    assert refunds() == [payment.surcharge_cents, -payment.surcharge_cents]


def test_a_later_failure_never_moves_an_earlier_refunds_surcharge(client, w):
    """The surcharge part of a refund already in the books was worked out again."""
    from payments import refund_receipts
    from payments.models import RefundState
    from payments.services import refund_portions

    _paid(client, w, "credit", funding="credit")
    payment = _payment()
    third = payment.total_cents // 3
    rows = [{"id": "re_test_a", "amount": third, "status": "succeeded"}]
    w["fake"].refunds[payment.charge_id] = rows
    sync.poll_recent_refunds()
    rows.append({"id": "re_test_b", "amount": payment.total_cents - third, "status": "succeeded"})
    sync.poll_recent_refunds()
    with system_access("t"):
        before = {ev.stripe_id: part for ev, part, _base in refund_portions(payment)}
        refund_receipts.note_status(payment, "re_test_a", RefundState.FAILED, "4242")
        after = {ev.stripe_id: part for ev, part, _base in refund_portions(payment)}
    assert sum(before.values()) == payment.surcharge_cents
    assert after == {"re_test_b": before["re_test_b"]}


def test_a_refund_made_again_is_split_knowing_the_first_one_failed(client, w):
    """Both arrive in one check, listed newest first, as Stripe does."""
    from payments.services import refund_portions

    _paid(client, w, "credit", funding="credit")
    payment = _payment()
    first = {"id": "re_test_a", "amount": payment.total_cents, "status": "succeeded"}
    w["fake"].refunds[payment.charge_id] = [first]
    sync.poll_recent_refunds()
    again = {"id": "re_test_b", "amount": payment.total_cents, "status": "succeeded"}
    w["fake"].refunds[payment.charge_id] = [again, {**first, "status": "failed"}]
    sync.poll_recent_refunds()
    with system_access("t"):
        [(event, part, base)] = refund_portions(payment)
    assert event.stripe_id == "re_test_b"
    assert (part, base) == (payment.surcharge_cents, payment.total_cents - payment.surcharge_cents)


def _own_once_locked(r, monkeypatch):
    """The payment moves to the actor's own account while the step waits for its locks."""
    real_lock, real_matters, moved = (
        refund_requests._lock_account_credit,
        refund_requests._matters,
        [],
    )
    monkeypatch.setattr(
        refund_requests,
        "_lock_account_credit",
        lambda lot_id: moved.append(1) or real_lock(lot_id),
    )
    with system_access("t"):
        mine = r["board"].person.ownerships.first().lot
    monkeypatch.setattr(
        refund_requests,
        "_matters",
        lambda payment: [*real_matters(payment), *([mine] if moved else [])],
    )


def _refusals():
    with system_access("t"):
        return AuditEvent.objects.filter(action__contains="own_matter").count()


def test_nobody_asks_for_a_payment_that_became_their_own_meanwhile(r, monkeypatch):
    """#511: with one approver enough, the request approved itself."""
    from community.tests.factories import LotFactory

    r["board"] = make_member(board=True, lots=[LotFactory()])
    before = _refusals()
    _own_once_locked(r, monkeypatch)
    with pytest.raises(RefundRequestError):
        _ask(r)
    with system_access("t"):
        assert not RefundRequest.objects.exists()
    assert _refusals() == before + 1  # the refusal stays on record


def test_nobody_approves_a_payment_that_became_their_own_meanwhile(r, monkeypatch):
    from community.tests.factories import LotFactory

    req = _ask(r)
    r["board"] = make_member(board=True, lots=[LotFactory()])
    _own_once_locked(r, monkeypatch)
    with pytest.raises(RefundRequestError):
        refund_requests.approve(req, actor=r["board"])
    assert refund_requests.status(req) == "waiting"
    # Nor is it asked of them (0.171.1 review SIR-533).
    assert not refund_requests.describe(req, r["board"])["can_approve"]
    assert not [i for i in refund_requests.board_items(r["board"]) if "refund for" in i.title]


def test_a_decided_request_says_so_even_to_the_owner_it_is_about(r):
    """#589: a board member whose own home it is heard "your own matter" about a request that
    was long decided."""
    req = _ask(r)
    refund_requests.refuse(req, note="Not agreed", actor=r["board2"])
    owner_board = make_member(board=True, lots=[r["lot"]])
    for step in (
        lambda: refund_requests.approve(req, actor=owner_board, request=fresh(owner_board)),
        lambda: refund_requests.refuse(req, note="No thanks", actor=owner_board),
    ):
        with pytest.raises(RefundRequestError, match="already decided"):
            step()
    with pytest.raises(RefundRequestError, match="Only an approved"):
        refund_requests.cancel(req, note="Not needed", actor=owner_board)


def test_a_refund_on_its_way_is_never_asked_for_again(
    client, r, django_capture_on_commit_callbacks
):
    """#744: Stripe can call a refund pending for days."""
    req = _ask(r)
    refund_requests.approve(req, actor=r["board2"])
    charge = r["payment"].charge_id
    r["fake"].refunds[charge] = [{"id": "re_test_way1", "amount": 5_000, "status": "pending"}]
    sync.poll_recent_refunds()
    sync.poll_recent_refunds()
    kinds = [s.kind for s in refund_requests.steps(req)]
    assert kinds.count("sent") == 1 and refund_requests.status(req) == "approved"
    assert not refund_requests.board_items(r["board2"])
    assert "Don't make it again" in refund_requests.stripe_steps(req)[0]
    later = timezone.now() + datetime.timedelta(days=refund_requests.REMIND_DAYS, hours=1)
    assert refund_requests.remind(now=later) == 0
    client.force_login(r["board2"])
    page = client.get(reverse("refund_request", args=[req.pk])).content.decode()
    assert "Made, waiting for the bank" in page and "Make the refund in the Stripe" not in page
    # Its credit is kept for the money going back: the request can't be canceled now.
    assert 'data-testid="refund-cancel"' not in page
    with pytest.raises(refund_requests.RefundRequestError, match="on its way"):
        refund_requests.cancel(req, note="Paid another way", actor=r["board2"])
    # It failed: it is to be made again, and the board is reminded.
    r["fake"].refunds[charge] = [{"id": "re_test_way1", "amount": 5_000, "status": "failed"}]
    sync.poll_recent_refunds()
    assert [s.kind for s in refund_requests.steps(req)][-1] == "not_sent"
    assert refund_requests.on_its_way(req) is None and refund_requests.board_items(r["board2"])
    with django_capture_on_commit_callbacks(execute=True):
        assert refund_requests.remind(now=later) == 1
    r["fake"].refunds[charge].append({"id": "re_test_way2", "amount": 5_000, "status": "succeeded"})
    sync.poll_recent_refunds()
    assert refund_requests.status(req) == "recorded"


def test_a_pending_refund_from_before_the_request_is_not_this_one(r):
    req = _ask(r)
    refund_requests.approve(req, actor=r["board2"])
    old = int((req.proposed_at - datetime.timedelta(days=1)).timestamp())
    r["fake"].refunds[r["payment"].charge_id] = [
        {"id": "re_test_old", "amount": 5_000, "status": "pending", "created": old}
    ]
    sync.poll_recent_refunds()
    assert refund_requests.on_its_way(req) is None and refund_requests.board_items(r["board2"])


def test_one_of_another_amount_can_be_canceled_once_the_bank_confirms_it(r):
    req = _ask(r)
    refund_requests.approve(req, actor=r["board2"])
    charge = r["payment"].charge_id
    r["fake"].refunds[charge] = [{"id": "re_test_other", "amount": 4_000, "status": "pending"}]
    sync.poll_recent_refunds()
    assert refund_requests.waits_for_bank(req)
    r["fake"].refunds[charge] = [{"id": "re_test_other", "amount": 4_000, "status": "succeeded"}]
    sync.poll_recent_refunds()
    assert refund_requests.on_its_way(req) is None
    refund_requests.cancel(req, note="Recorded by hand", actor=r["board2"])
    assert refund_requests.status(req) == "canceled"


def test_a_card_surcharge_that_went_through_does_not_keep_the_request_waiting(r):
    """0.204.0 second look: it isn't this refund, and Cancel stayed closed for good."""
    from payments.models import EventKind, RefundStep, RefundStepKind, StripeEvent

    req = _ask(r)
    refund_requests.approve(req, actor=r["board2"])
    RefundStep.objects.create(
        request=req, kind=RefundStepKind.ON_ITS_WAY, stripe_id="re_test_fee", amount_cents=150
    )
    assert refund_requests.waits_for_bank(req)
    StripeEvent.objects.create(
        payment=req.payment, kind=EventKind.REFUND_SEEN, stripe_id="re_test_fee", amount_cents=150
    )
    assert refund_requests.on_its_way(req) is None and not refund_requests.waits_for_bank(req)


def test_a_pending_refund_is_noted_once_also_when_it_was_recorded_by_hand(r):
    """#796 point 2: each check wrote another "on its way" until the bank confirmed it."""
    from payments.models import EventKind, StripeEvent

    req = _ask(r)
    refund_requests.approve(req, actor=r["board2"])
    r["fake"].refunds[r["payment"].charge_id] = [
        {"id": "re_test_fee2", "amount": 150, "status": "pending"}
    ]
    sync.poll_recent_refunds()
    StripeEvent.objects.create(
        payment=req.payment, kind=EventKind.REFUND_SEEN, stripe_id="re_test_fee2", amount_cents=150
    )
    before = len(refund_requests.steps(req))
    refund_requests.note_pending(req.payment, [("re_test_fee2", 150, "pending", 0)])
    assert len(refund_requests.steps(req)) == before


def test_a_refund_canceled_before_the_reminder_goes_is_not_asked_for(
    r, django_capture_on_commit_callbacks
):
    """D-STILL-NEEDED."""
    req = _ask(r)
    refund_requests.approve(req, actor=r["board2"])
    later = timezone.now() + datetime.timedelta(days=refund_requests.REMIND_DAYS, hours=1)
    with django_capture_on_commit_callbacks(execute=True):
        assert refund_requests.remind(now=later) == 1
        assert refund_requests.reminder_needed([req.pk])
        refund_requests.cancel(req, note="Not needed", actor=r["board3"])
        assert not refund_requests.reminder_needed([req.pk])
        mail.outbox.clear()
    assert not any("not made" in m.subject for m in mail.outbox)
