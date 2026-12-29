"""Online payments through Stripe hosted Checkout (decision D32-payments).

The portal never sees card or bank numbers. It learns that money arrived
only by asking Stripe (pull, never push: no webhook), and records a payment
only when what Stripe reports matches the checkout this portal started.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import AppendOnlyModel, ScopedAppendOnlyModel
from core.scoping import ScopedModel, ScopedQuerySet, system_access


class Method(models.TextChoices):
    BANK = "bank", "Bank account (no fee)"
    DEBIT = "debit", "Debit card (no fee)"
    CREDIT = "credit", "Credit card"


class CheckoutState(models.TextChoices):
    OPEN = "open", "Waiting for payment"
    PROCESSING = "processing", "Bank payment processing"
    PAID = "paid", "Paid"
    FAILED = "failed", "Failed"
    EXPIRED = "expired", "Expired"
    MISMATCH = "mismatch", "Not recorded: did not match"
    # Stripe says it has no such checkout (e.g. after the key changed), and
    # the board was told: no longer asked about (fixres BUG-005).
    UNREACHABLE = "unreachable", "Not found at Stripe"


class StatementPayCode(ScopedModel):
    """A pay code on a mailed or emailed statement (D-PAY-CODE, owner 2026-12-19):
    16 characters from the letters' alphabet (about 79 bits), only its SHA-256
    kept. It lets anyone holding the statement pay that home's amount due
    online without signing in, nothing else: no history, no autopay, no saved
    bank ("Activate my account" names the home's owners without a login only by
    first name and last initial). A new code for every statement; each works
    until ``expires_at`` (``statements.pay_code_days``) or ``revoked_at``."""

    scope_lot_path = "lot"
    objects = ScopedQuerySet.as_manager()

    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    account = models.ForeignKey(
        "community.Account", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    token_hash = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"Statement pay code #{self.pk}"


class PendingCheckout(ScopedModel):
    """A checkout started by a signed-in person, created before the
    redirect to Stripe. Everything Stripe later reports is compared with
    this row; it is consumed once."""

    scope_lot_path = "lot"
    objects = ScopedQuerySet.as_manager()

    nonce = models.CharField(max_length=64, unique=True)
    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    account = models.ForeignKey(
        "community.Account", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # Empty only for a payment made with a statement's pay code, without
    # signing in (D-PAY-CODE, owner 2026-12-19): ``pay_code`` says which.
    person = models.ForeignKey(
        "community.Person", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    pay_code = models.ForeignKey(
        "payments.StatementPayCode",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="checkouts",
    )
    method = models.CharField(max_length=8, choices=Method.choices)
    charge_ids = models.JSONField(default=list, blank=True)
    base_cents = models.BigIntegerField()
    surcharge_cents = models.BigIntegerField(default=0)
    surcharge_bp = models.PositiveIntegerField(default=0)
    total_cents = models.BigIntegerField()
    livemode = models.BooleanField(default=False)
    session_id = models.CharField(max_length=255, unique=True, null=True, blank=True)
    payment_intent_id = models.CharField(max_length=255, unique=True, null=True, blank=True)
    state = models.CharField(
        max_length=12, choices=CheckoutState.choices, default=CheckoutState.OPEN
    )
    state_changed_at = models.DateTimeField(default=timezone.now)
    last_checked_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    # Saved bank (D-SAVED-BANK). ``save_bank``: the payer ticked "Save this
    # bank for future payments" before going to Stripe, so the session was
    # made for the account's Stripe Customer (``customer_id``) with
    # setup_future_usage. ``saved_bank``: this payment is a debit from that
    # saved bank, started in the portal (no Stripe page).
    save_bank = models.BooleanField(default=False)
    customer_id = models.CharField(max_length=255, blank=True)
    saved_bank = models.ForeignKey(
        "payments.SavedBankEvent",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(base_cents__gt=0)
                & models.Q(surcharge_cents__gte=0)
                & models.Q(total_cents=models.F("base_cents") + models.F("surcharge_cents")),
                name="checkout_amounts_add_up",
            ),
            # Every checkout is a signed-in payer's, or a statement pay code's
            # (never both, never neither); a pay-code payment saves no bank.
            models.CheckConstraint(
                condition=(
                    models.Q(user__isnull=False, person__isnull=False, pay_code__isnull=True)
                    | models.Q(
                        user__isnull=True,
                        person__isnull=True,
                        pay_code__isnull=False,
                        save_bank=False,
                        saved_bank__isnull=True,
                    )
                ),
                name="checkout_payer_or_pay_code",
            ),
        ]

    def __str__(self) -> str:
        return f"Online payment #{self.pk}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Checkouts are kept.")

    @property
    def client_reference(self) -> str:
        return f"pc{self.pk}"


class StripePayment(ScopedAppendOnlyModel):
    """A payment Stripe confirmed, with the ledger payment it became. The
    unique PaymentIntent id makes recording idempotent."""

    scope_lot_path = "lot"
    conflict_user_fields = ("checkout__user",)  # whoever paid it: an own matter (D65)
    conflict_noun = "payment"

    checkout = models.OneToOneField(
        PendingCheckout, on_delete=models.PROTECT, related_name="payment"
    )
    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    entry = models.OneToOneField("ledger.LedgerEntry", on_delete=models.PROTECT, related_name="+")
    payment_intent_id = models.CharField(max_length=255, unique=True)
    charge_id = models.CharField(max_length=255, unique=True)
    balance_transaction_id = models.CharField(max_length=255, blank=True)
    method = models.CharField(max_length=8, choices=Method.choices)
    funding = models.CharField(max_length=16, blank=True)  # credit/debit/prepaid/unknown/bank
    base_cents = models.BigIntegerField()
    surcharge_cents = models.BigIntegerField(default=0)
    fee_cents = models.BigIntegerField(null=True, blank=True)  # Stripe's processing fee
    livemode = models.BooleanField(default=False)
    recorded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-recorded_at"]

    def __str__(self) -> str:
        return f"Online payment {self.payment_intent_id}"

    @property
    def total_cents(self) -> int:
        return self.base_cents + self.surcharge_cents

    @property
    def receipt_number(self) -> str:
        """The short number owners see on a receipt ("OP-00012"), in place
        of Stripe's long PaymentIntent id (which stays on board pages)."""
        return f"OP-{self.pk:05d}"

    def every_account_id(self) -> set[int]:
        """Every ownership account the payment is or was on: the one it was paid on, and
        each one it moved to (release 0.166 review SEC-003)."""
        from ledger.models import LedgerEntry
        from ledger.services import with_moved_copies

        with system_access("payment: the accounts it is or was on"):
            found = LedgerEntry.objects.filter(pk__in=with_moved_copies({self.entry_id}))
            return set(found.values_list("account_id", flat=True)) - {None}


class EventKind(models.TextChoices):
    REFUND_SEEN = "refund", "Refund seen at Stripe"
    DISPUTE_SEEN = "dispute", "Dispute opened at Stripe"
    RETURNED = "returned", "Bank payment returned"
    FEE_SEEN = "fee", "Stripe fee recorded"


class StripeEvent(ScopedAppendOnlyModel):
    """Something the poller saw at Stripe after a payment was recorded."""

    scope_lot_path = "payment__lot"

    payment = models.ForeignKey(StripePayment, on_delete=models.PROTECT, related_name="events")
    kind = models.CharField(max_length=10, choices=EventKind.choices)
    stripe_id = models.CharField(max_length=255)  # re_..., dp_..., ch_...
    amount_cents = models.BigIntegerField(default=0)
    seen_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["seen_at", "id"]
        constraints = [
            models.UniqueConstraint(fields=["kind", "stripe_id"], name="stripe_event_once")
        ]

    def __str__(self) -> str:
        return f"{self.kind} {self.stripe_id}"

    @property
    def receipt_number(self) -> str:
        """A refund's short number on its receipt ("RF-00012"), never
        Stripe's id (D-REFUND-RECEIPT)."""
        return f"RF-{self.pk:05d}"


class RefundState(models.TextChoices):
    """Where a refund is, as Stripe last reported it (D-REFUND-RECEIPT)."""

    PENDING = "pending", "Pending"
    SUCCEEDED = "succeeded", "Completed"
    FAILED = "failed", "Did not go through"
    CANCELED = "canceled", "Canceled"


class StripeRefundStatus(ScopedAppendOnlyModel):
    """A refund's status each time Stripe reports a new one (pending, then
    succeeded, or failed), for the owner's refund receipt
    (D-REFUND-RECEIPT). Append-only: the refund's status is its latest row.
    Only the display details Stripe returns for where the money went (card
    or bank account, last four digits), never a number."""

    scope_lot_path = "event__payment__lot"

    event = models.ForeignKey(StripeEvent, on_delete=models.PROTECT, related_name="statuses")
    status = models.CharField(max_length=10, choices=RefundState.choices)
    last4 = models.CharField(max_length=4, blank=True)
    seen_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["seen_at", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(last4__regex=r"^([0-9]{4})?$"),
                name="stripe_refund_status_last4_digits",
            )
        ]

    def __str__(self) -> str:
        return f"refund {self.status}"


class AlertKind(models.TextChoices):
    MISMATCH = "mismatch", "Payment did not match its checkout"
    RETURNED = "returned", "Bank payment returned"
    REFUND = "refund", "Refund to record"
    DISPUTE = "dispute", "Dispute to answer"
    SURCHARGE_REFUND = "surcharge", "Refund a surcharge"
    # A refund recorded on an account that Stripe later reports failed or
    # canceled (D-REFUND-RECEIPT): the money never went back.
    REFUND_FAILED = "refundfail", "Refund did not go through"
    RECONCILIATION = "reconcile", "Stripe records do not match"
    FORMER_OWNER = "former", "Payment from a former owner"
    # Autopay held back (payments.autopay): before D47 an amount over the
    # ceiling; since D47 an approved amount that grew before it was charged.
    AUTOPAY = "autopay", "Automatic payment held back"


class PaymentAlert(ScopedModel):
    """A to-do for the board on My items. Closed with a note, never deleted."""

    scope_lot_path = "lot"
    objects = ScopedQuerySet.as_manager()

    kind = models.CharField(max_length=10, choices=AlertKind.choices)
    key = models.CharField(max_length=255)  # Stripe id or check code: one alert each
    lot = models.ForeignKey(
        "community.Lot", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    amount_cents = models.BigIntegerField(default=0)
    stripe_ref = models.CharField(max_length=255, blank=True)
    detail = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    resolution = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["kind", "key"], name="payment_alert_once")]

    def __str__(self) -> str:
        return self.get_kind_display()

    def delete(self, *args, **kwargs):
        raise PermissionError("Payment alerts are closed, not deleted.")

    def account_ids(self) -> set[int]:
        """The ownership accounts of the payment this alert concerns (its
        Stripe reference: the payment, refund or checkout), the account a moved
        payment lives on now included (release 0.159 review BUG-004)."""
        from ledger.models import LedgerEntry
        from ledger.services import with_moved_copies

        ids: set[int] = set()
        refs = {r for r in (self.stripe_ref, self.key) if r}
        if not refs:
            return ids
        entries = set(
            StripePayment.objects.unscoped("alert: payment's account")
            .filter(payment_intent_id__in=refs)
            .values_list("entry_id", flat=True)
        )
        entries.update(
            StripeEvent.objects.unscoped("alert: refund's account")
            .filter(stripe_id__in=refs)
            .values_list("payment__entry_id", flat=True)
        )
        entries.discard(None)
        if entries:
            ids.update(
                LedgerEntry.objects.unscoped("alert: the payment's accounts, moves included")
                .filter(pk__in=with_moved_copies(entries))
                .values_list("account_id", flat=True)
            )
        ids.update(
            PendingCheckout.objects.unscoped("alert: checkout's account")
            .filter(models.Q(session_id__in=refs) | models.Q(payment_intent_id__in=refs))
            .values_list("account_id", flat=True)
        )
        ids.discard(None)
        return ids

    def conflict_of_interest(self, user) -> bool:
        """Own matters (D65, D87, SEC-001): the payment was on an account the
        user is or ever was on the deed of, such as a seller's dormant one."""
        from core.conflicts import deed_account_ids

        return bool(self.account_ids() & deed_account_ids(user))


class StripeBalanceTransaction(AppendOnlyModel):
    """A line of the HOA's Stripe balance (charge, refund, fee, payout...),
    copied from Stripe for the three-way reconciliation."""

    bt_id = models.CharField(max_length=255, unique=True)
    type = models.CharField(max_length=40)
    source_id = models.CharField(max_length=255, blank=True)  # ch_/py_/re_/po_...
    # The charge's payment intent (pi_...), when Stripe gave it: ties a charge
    # the ledger never recorded to the checkout that started it, for the
    # own-matter check on closing a difference (Aikido #44).
    payment_intent_id = models.CharField(max_length=255, blank=True, default="")
    amount_cents = models.BigIntegerField()
    fee_cents = models.BigIntegerField(default=0)
    net_cents = models.BigIntegerField()
    created = models.DateTimeField()
    livemode = models.BooleanField(default=False)
    fetched_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created"]

    def __str__(self) -> str:
        return self.bt_id


class StripePayout(AppendOnlyModel):
    """A payout from Stripe to the HOA's bank account, with the balance lines
    it settles. The bank deposit should equal ``amount_cents``."""

    payout_id = models.CharField(max_length=255, unique=True)
    amount_cents = models.BigIntegerField()  # net, as it reaches the bank
    gross_cents = models.BigIntegerField(default=0)  # payments
    refunds_cents = models.BigIntegerField(default=0)
    fees_cents = models.BigIntegerField(default=0)
    other_cents = models.BigIntegerField(default=0)
    arrival_date = models.DateField()
    status = models.CharField(max_length=20)
    livemode = models.BooleanField(default=False)
    # When Stripe created it (D-STRIPE-CLOSE: a test data reset closes what
    # was made before it); empty for payouts copied before 0.70.
    created = models.DateTimeField(null=True, blank=True)
    fetched_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-arrival_date", "-id"]

    def __str__(self) -> str:
        return self.payout_id

    @property
    def adds_up(self) -> bool:
        return (
            self.gross_cents - self.refunds_cents - self.fees_cents + self.other_cents
            == self.amount_cents
        )


class StripePayoutItem(AppendOnlyModel):
    payout = models.ForeignKey(StripePayout, on_delete=models.PROTECT, related_name="items")
    bt_id = models.CharField(max_length=255)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["payout", "bt_id"], name="payout_item_once")]

    def __str__(self) -> str:
        return self.bt_id


class StripeReconciliation(AppendOnlyModel):
    """One run of the daily ledger-versus-Stripe comparison."""

    ran_at = models.DateTimeField(default=timezone.now)
    ok = models.BooleanField()
    problems = models.JSONField(default=list, blank=True)  # codes and Stripe ids only
    # Differences the board explained and closed (payments.differences,
    # D-STRIPE-CLOSE): seen again, left out of the count and the email.
    closed_problems = models.JSONField(default=list, blank=True)
    checked_payments = models.PositiveIntegerField(default=0)
    checked_payouts = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-ran_at", "-id"]

    def __str__(self) -> str:
        return f"Stripe reconciliation {self.ran_at:%Y-%m-%d}"


# --- Explained and closed differences (payments.differences, D-STRIPE-CLOSE) ---------------


class StripeDifferenceClosure(AppendOnlyModel):
    """A board member's (or the manager's) proposal to close one difference
    the reconciliation found, with the reason it is understood. It covers
    exactly its (code, Stripe id) at the amounts seen (``amounts``); once a
    different board member confirms it (``StripeDifferenceClosureDecision``)
    the daily check leaves it out of the count. Never edited or deleted."""

    code = models.CharField(max_length=40)
    stripe_id = models.CharField(max_length=255)
    livemode = models.BooleanField(default=False)
    amounts = models.CharField(max_length=120, blank=True)  # the amounts' fingerprint
    amount_cents = models.BigIntegerField(null=True, blank=True)
    seen_on = models.DateField(null=True, blank=True)
    reason = models.CharField(max_length=500)
    # Empty only for a closure the system made after a test data reset.
    proposed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    automatic = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)

    conflict_noun = "payment"  # own matters (D65)

    def conflict_message(self, actor) -> str:
        from payments.differences import OWN_WORDS

        return OWN_WORDS

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"Closing {self.code} {self.stripe_id}"

    def conflict_of_interest(self, user) -> bool:
        """Own matters (D65): the difference concerns a payment for a home the
        user is a party to, or an account they are or were on the deed of."""
        from payments.differences import tied_to_user

        return tied_to_user(user, self.stripe_id)


class ClosureOutcome(models.TextChoices):
    CONFIRMED = "confirmed", "Confirmed"
    REFUSED = "refused", "Refused"
    WITHDRAWN = "withdrawn", "Withdrawn"


class StripeDifferenceClosureDecision(AppendOnlyModel):
    """The answer to a ``StripeDifferenceClosure``, once: confirmed by a
    different board member (or alone in initial setup mode, ``alone``),
    refused with a note, or withdrawn by the proposer."""

    closure = models.OneToOneField(
        StripeDifferenceClosure, on_delete=models.PROTECT, related_name="decision"
    )
    outcome = models.CharField(max_length=10, choices=ClosureOutcome.choices)
    note = models.CharField(max_length=500, blank=True)
    alone = models.BooleanField(default=False)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"{self.outcome} closing #{self.closure_id}"


class StripeTestReset(AppendOnlyModel):
    """The test data was reset (a reseed) while Stripe was in test mode: a
    difference about a Stripe object made before ``reset_at`` is closed by
    the system (``payments.differences.close_for_test_resets``). Never
    recorded in live mode."""

    reset_at = models.DateTimeField(default=timezone.now)
    dataset = models.CharField(max_length=40, blank=True)

    class Meta:
        ordering = ["-reset_at", "-id"]

    def __str__(self) -> str:
        return f"Test data reset {self.reset_at:%Y-%m-%d}"


# --- Refund requests (payments.refund_requests, D-REFUND-REQUEST) ---------------------------


class RefundRequest(ScopedAppendOnlyModel):
    """A board member asks to refund part or all of an online payment (an
    owner who paid $400 instead of $40). The portal never sends the refund
    (its Stripe key cannot): once a different board member approves, a board
    member makes it in the Stripe Dashboard and the poller records it when
    it shows up (``payments.refund_requests``). What happened since is a
    ``RefundStep``; nothing here is ever edited or deleted."""

    scope_lot_path = "lot"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        # Board work: an owner never sees a request (the refund itself shows
        # on their account once it is made).
        return queryset.none()

    payment = models.ForeignKey(StripePayment, on_delete=models.PROTECT, related_name="+")
    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    account = models.ForeignKey(
        "community.Account", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # Off the owner's account (the payment's share, never the surcharge).
    account_cents = models.BigIntegerField()
    # What to type at Stripe: the account part plus its share of the surcharge.
    stripe_cents = models.BigIntegerField()
    reason = models.CharField(max_length=300)
    proposed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    proposed_at = models.DateTimeField(default=timezone.now)

    conflict_noun = "payment"  # own matters (D65)

    class Meta:
        ordering = ["-proposed_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(account_cents__gt=0)
                & models.Q(stripe_cents__gte=models.F("account_cents")),
                name="refund_request_amounts",
            )
        ]

    def __str__(self) -> str:
        return f"Refund request #{self.pk}"

    def conflict_of_interest(self, user) -> bool:
        """Own matters (D65, D87): the payment's home, an account the user is or
        was on the deed of (the one refunded, and every one the payment was on
        before it moved: SIR-4001, SEC-003), or their own payment."""
        from core.conflicts import deed_account_ids, party_to_lots

        if party_to_lots(user, {self.lot_id}):
            return True
        with system_access("refund request: whose payment"):
            payment = StripePayment.objects.select_related("checkout").get(pk=self.payment_id)
            payer, accounts = payment.checkout.user_id, payment.every_account_id()
        if payer is not None and payer == user.pk:
            return True
        accounts = (accounts | {self.account_id}) - {None}
        return bool(accounts & set(deed_account_ids(user))) if accounts else False


class RefundStepKind(models.TextChoices):
    APPROVED = "approved", "Approved"
    REFUSED = "refused", "Refused"
    WITHDRAWN = "withdrawn", "Withdrawn"
    CANCELED = "canceled", "Canceled"
    REMINDED = "reminded", "Board reminded"
    MISMATCH = "mismatch", "A refund of another amount was seen"
    RECORDED = "recorded", "Refund made and recorded"
    # Stripe has the refund, the bank has not confirmed it yet (#744).
    ON_ITS_WAY = "sent", "Refund made, on its way"
    NOT_SENT = "not_sent", "The refund did not go through"


# Steps that end a request.
REFUND_FINAL = (
    RefundStepKind.REFUSED,
    RefundStepKind.WITHDRAWN,
    RefundStepKind.CANCELED,
    RefundStepKind.RECORDED,
)


class RefundStep(ScopedAppendOnlyModel):
    """One thing that happened to a ``RefundRequest``: its decision, a
    reminder, a refund of another amount seen at Stripe, the cancellation of
    one approved but never made, or the refund made and recorded."""

    scope_lot_path = "request__lot"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()

    request = models.ForeignKey(RefundRequest, on_delete=models.PROTECT, related_name="steps")
    kind = models.CharField(max_length=10, choices=RefundStepKind.choices)
    note = models.CharField(max_length=500, blank=True)
    alone = models.BooleanField(default=False)
    # The Stripe refund (re_...) seen, for "mismatch", "recorded", "sent" and "not_sent".
    stripe_id = models.CharField(max_length=255, blank=True)
    amount_cents = models.BigIntegerField(null=True, blank=True)
    entry = models.ForeignKey(
        "ledger.LedgerEntry", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            # One decision, one ending each: a second approval or a second
            # recording is refused by the database too.
            models.UniqueConstraint(
                fields=["request"],
                condition=models.Q(kind__in=["approved", "refused", "withdrawn"]),
                name="refund_step_one_decision",
            ),
            models.UniqueConstraint(
                fields=["request"],
                condition=models.Q(kind__in=["refused", "withdrawn", "canceled", "recorded"]),
                name="refund_step_one_end",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.kind} refund request #{self.request_id}"


# --- Automatic payments (payments.autopay) ---------------------------------------------------


class AutopayType(models.TextChoices):
    """The kind of payment method Stripe saved (Stripe's own type names)."""

    CARD = "card", "Card"
    BANK = "us_bank_account", "Bank account"


class AutopaySchedule(models.TextChoices):
    """How often automatic payments charge (D47)."""

    MONTHLY = "monthly", "Monthly"
    ANNUAL = "annual", "Once a year"


class StripeCustomer(ScopedAppendOnlyModel):
    """The Stripe Customer of one ownership account (created on first use, one
    per account and mode). Stripe holds only internal ids as its metadata:
    no name, email or address is sent."""

    scope_lot_path = "account__lot"

    account = models.ForeignKey("community.Account", on_delete=models.PROTECT, related_name="+")
    customer_id = models.CharField(max_length=255, unique=True)
    livemode = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["account", "livemode"], name="stripe_customer_one_per_account"
            )
        ]

    def __str__(self) -> str:
        return self.customer_id


class SetupState(models.TextChoices):
    OPEN = "open", "Waiting for the payer on Stripe's page"
    WAITING = "waiting", "Waiting for the bank account to be verified"
    DONE = "done", "Set up"
    FAILED = "failed", "Not set up"
    EXPIRED = "expired", "Expired"
    MISMATCH = "mismatch", "Not set up: did not match"


class AutopaySetup(ScopedModel):
    """A payment-method set-up started by a signed-in payer, created before the
    redirect to Stripe's hosted page (Checkout in setup mode). Like
    PendingCheckout, everything Stripe later reports is compared with this
    row, and it is consumed once."""

    scope_lot_path = "lot"
    objects = ScopedQuerySet.as_manager()

    nonce = models.CharField(max_length=64, unique=True)
    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    account = models.ForeignKey("community.Account", on_delete=models.PROTECT, related_name="+")
    person = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    method_type = models.CharField(max_length=20, choices=AutopayType.choices)
    # The schedule the payer chose on the set-up page (D47); the month of the
    # annual charge (1-12) for "annual".
    schedule = models.CharField(
        max_length=8, choices=AutopaySchedule.choices, default=AutopaySchedule.MONTHLY
    )
    annual_month = models.PositiveSmallIntegerField(null=True, blank=True)
    customer_id = models.CharField(max_length=255)
    livemode = models.BooleanField(default=False)
    session_id = models.CharField(max_length=255, unique=True, null=True, blank=True)
    setup_intent_id = models.CharField(max_length=255, unique=True, null=True, blank=True)
    state = models.CharField(max_length=10, choices=SetupState.choices, default=SetupState.OPEN)
    state_changed_at = models.DateTimeField(default=timezone.now)
    last_checked_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"Automatic payment set-up #{self.pk}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Set-ups are kept.")

    @property
    def client_reference(self) -> str:
        return f"as{self.pk}"


def twelve_months_start(row):
    """The first of the twelve months an annual attempt or review buys."""
    import datetime

    if row.covers_through:
        year, month = (int(x) for x in row.covers_through.split("-"))
        index = year * 12 + month - 1 - 11
        return datetime.date(index // 12, index % 12 + 1, 1)
    year, month = (int(x) for x in (row.covers_from or f"{row.period}-01").split("-"))
    return datetime.date(year, month, 1)


class AutopayAttempt(ScopedAppendOnlyModel):
    """One automatic charge (try 1 on the due day, try 2 the one retry): of
    one month's assessment (schedule monthly, period "YYYY-MM"), or of the
    next twelve months' assessments (schedule annual, period "YYYY": one per
    account and year, D47). Bound to a PendingCheckout so the existing
    verification and recording path records the payment once Stripe says it
    succeeded; the unique (account, period, try) and the idempotency key
    make re-runs harmless."""

    scope_lot_path = "lot"

    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    account = models.ForeignKey("community.Account", on_delete=models.PROTECT, related_name="+")
    # The month's assessment (monthly); for an annual charge, the first of the
    # twelve months' assessments when it was already posted, else empty.
    charge = models.ForeignKey(
        "ledger.LedgerEntry", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    schedule = models.CharField(
        max_length=8, choices=AutopaySchedule.choices, default=AutopaySchedule.MONTHLY
    )
    period = models.CharField(max_length=7)
    # Annual (D47): the months this charge pays for, "YYYY-MM" to "YYYY-MM":
    # from the month it is charged to the end of the twelve months it buys
    # (longer than twelve when it starts after earlier prepaid months end).
    covers_from = models.CharField(max_length=7, blank=True)
    covers_through = models.CharField(max_length=7, blank=True)
    try_number = models.PositiveSmallIntegerField(default=1)
    checkout = models.OneToOneField(
        PendingCheckout, on_delete=models.PROTECT, related_name="autopay_attempt"
    )
    payment_method_id = models.CharField(max_length=255)
    idempotency_key = models.CharField(max_length=100, unique=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["account", "period", "try_number"], name="autopay_attempt_once"
            )
        ]

    def __str__(self) -> str:
        return f"Automatic payment {self.period} try {self.try_number}"

    @property
    def period_text(self) -> str:
        """ "March 2027" (monthly) or "the year from January 2027" (annual)."""
        import datetime

        if self.schedule == AutopaySchedule.ANNUAL:
            return f"twelve months from {twelve_months_start(self):%B %Y}"
        year, month = (int(x) for x in self.period.split("-"))
        return f"{datetime.date(year, month, 1):%B %Y}"


class AutopayEventKind(models.TextChoices):
    ENROLLED = "enrolled", "Set up"
    REPLACED = "replaced", "Payment method replaced"
    CANCELLED = "cancelled", "Canceled"
    FAILED = "failed", "Payment failed"
    PAUSED = "paused", "Paused"
    # D47: the payer changed the schedule (monthly / once a year, and month).
    SCHEDULE = "schedule", "Schedule changed"
    # Owner 2026-12-10: the payer chose whether monthly automatic payments
    # also pay special assessment installments (``installments`` on the row).
    SPECIAL = "special", "Special assessments setting changed"
    # D-AUTOPAY-LATE: the payers were told that a month posted late (``code``, "YYYY-MM")
    # is charged from ``charge_on``, at most ``amount_cents``.
    LATE = "late", "Told of a month posted late"


class AutopayEvent(ScopedAppendOnlyModel):
    """What happened to an account's automatic payments, append-only. The
    current state (on, paused, off) is derived from these rows."""

    scope_lot_path = "lot"

    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    account = models.ForeignKey("community.Account", on_delete=models.PROTECT, related_name="+")
    kind = models.CharField(max_length=10, choices=AutopayEventKind.choices)
    setup = models.ForeignKey(
        AutopaySetup, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    attempt = models.ForeignKey(
        AutopayAttempt, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    person = models.ForeignKey(
        "community.Person", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # Stripe ids and the display details Stripe returns (brand or bank name
    # and the last four digits): never a card or account number.
    customer_id = models.CharField(max_length=255, blank=True)
    payment_method_id = models.CharField(max_length=255, blank=True)
    method_type = models.CharField(max_length=20, choices=AutopayType.choices, blank=True)
    funding = models.CharField(max_length=16, blank=True)  # credit/debit/prepaid/unknown
    brand = models.CharField(max_length=40, blank=True)
    bank_name = models.CharField(max_length=80, blank=True)
    last4 = models.CharField(max_length=4, blank=True)
    mandate_id = models.CharField(max_length=255, blank=True)
    # The schedule set by this row (enrolled, replaced, schedule; D47). Blank
    # on other kinds and on rows from before D47 (those mean monthly).
    schedule = models.CharField(max_length=8, choices=AutopaySchedule.choices, blank=True)
    annual_month = models.PositiveSmallIntegerField(null=True, blank=True)
    # Kind "special" (owner 2026-12-10): True when the payer included special
    # assessment installments in the monthly automatic payment, False when
    # they took them out. Empty on other kinds.
    installments = models.BooleanField(null=True, blank=True)
    # Why: a Stripe decline or error code, or "owner", "ownership_ended"...
    code = models.CharField(max_length=60, blank=True)
    # Kind "late" only (D-AUTOPAY-LATE).
    charge_on = models.DateField(null=True, blank=True)
    amount_cents = models.BigIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self) -> str:
        return f"Automatic payments {self.kind}"


class AutopayReview(ScopedAppendOnlyModel):
    """An automatic charge above the review limit (rule
    ``payments.autopay_review_cents``, D47), held for the board instead of
    being charged. One per account and period; what happened to it is an
    ``AutopayReviewDecision`` (approved, declined or expired)."""

    scope_lot_path = "lot"
    conflict_noun = "automatic payment"  # own matters (D65)

    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    account = models.ForeignKey("community.Account", on_delete=models.PROTECT, related_name="+")
    schedule = models.CharField(max_length=8, choices=AutopaySchedule.choices)
    period = models.CharField(max_length=7)  # as on AutopayAttempt
    covers_from = models.CharField(max_length=7, blank=True)  # annual: as on AutopayAttempt
    covers_through = models.CharField(max_length=7, blank=True)
    method = models.CharField(max_length=8, choices=Method.choices)
    base_cents = models.BigIntegerField()
    surcharge_cents = models.BigIntegerField(default=0)
    total_cents = models.BigIntegerField()
    limit_cents = models.BigIntegerField()
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(fields=["account", "period"], name="autopay_review_once")
        ]

    def __str__(self) -> str:
        return f"Automatic payment review #{self.pk}"


class ReviewOutcome(models.TextChoices):
    APPROVED = "approved", "Approved"
    DECLINED = "declined", "Declined"
    EXPIRED = "expired", "Expired"
    CLOSED = "closed", "Closed: the payer changed the schedule"


class AutopayReviewDecision(ScopedAppendOnlyModel):
    """The board's answer to an ``AutopayReview`` (or its expiry after 14
    days), once."""

    scope_lot_path = "review__lot"

    review = models.OneToOneField(AutopayReview, on_delete=models.PROTECT, related_name="decision")
    outcome = models.CharField(max_length=8, choices=ReviewOutcome.choices)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    reason = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"Review #{self.review_id} {self.outcome}"


class SavedBankKind(models.TextChoices):
    SAVED = "saved", "Saved"
    REMOVED = "removed", "Removed"
    UNUSABLE = "unusable", "Debit failed"


class SavedBankEvent(ScopedAppendOnlyModel):
    """A bank account saved for one-time payments on an account
    (D-SAVED-BANK), append-only. The account's saved bank is its latest row
    when that row is "saved"; "removed" (by a payer, a sale or a newer save)
    and "unusable" (a debit failed or was returned) end it. Only Stripe ids
    and the display details Stripe returns (bank name, last four digits),
    never an account or routing number, exactly as automatic payments."""

    scope_lot_path = "lot"

    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    account = models.ForeignKey("community.Account", on_delete=models.PROTECT, related_name="+")
    kind = models.CharField(max_length=10, choices=SavedBankKind.choices)
    # Saved: the payment it was saved on. Unusable: the debit that failed.
    checkout = models.ForeignKey(
        PendingCheckout, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    person = models.ForeignKey(
        "community.Person", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    customer_id = models.CharField(max_length=255, blank=True)
    payment_method_id = models.CharField(max_length=255, blank=True)
    bank_name = models.CharField(max_length=80, blank=True)
    last4 = models.CharField(max_length=4, blank=True)
    mandate_id = models.CharField(max_length=255, blank=True)
    livemode = models.BooleanField(default=False)
    # Why it ended: "owner", "ownership_ended", "replaced", a Stripe code...
    code = models.CharField(max_length=60, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self) -> str:
        return f"Saved bank {self.kind}"


class AutopayPauseAll(models.Model):
    """Every automatic payment paused at once (G6, go-live plan, owner
    2026-12-21: "the April 1 rollback needs a single stop button"). One row,
    a setting (``payments/autopay_pause.py``): while ``paused``, the hourly
    run charges nothing new (payments already sent are still followed).
    Each change is audited and the board is emailed."""

    paused = models.BooleanField(default=False)
    reason = models.CharField(max_length=200, blank=True)
    changed_at = models.DateTimeField(null=True, blank=True)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )

    def __str__(self) -> str:
        return "Pause every automatic payment"

    @classmethod
    def get(cls) -> AutopayPauseAll:
        found, _ = cls.objects.get_or_create(pk=1, defaults={"paused": False})
        return found

    def delete(self, *args, **kwargs):
        raise PermissionError("The pause setting is kept.")
