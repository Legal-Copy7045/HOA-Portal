from django.conf import settings
from django.db import models
from django.utils import timezone

from core.scoping import ScopedModel, ScopedQuerySet


class TaskStatus(models.TextChoices):
    OPEN = "open", "Open"
    DONE = "done", "Done"
    DROPPED = "dropped", "Dropped"


class BoardTask(ScopedModel):
    """Follow-ups for the board and manager (not visible to owners)."""

    scope_person_path = "assignee"
    objects = ScopedQuerySet.as_manager()

    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    assignee = models.ForeignKey(
        "community.Person", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # A committee's own task (shown in its space); None = a board task.
    committee = models.ForeignKey(
        "governance.Committee", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    due_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=16, choices=TaskStatus.choices, default=TaskStatus.OPEN)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["status", "due_date", "id"]

    def __str__(self) -> str:
        return self.title

    def delete(self, *args, **kwargs):
        raise PermissionError("Tasks are closed or dropped, not deleted.")


# --- Vendors, work orders, invoices ---------------------------------------------------

from core.append_only import AppendOnlyModel, AppendOnlyQuerySet  # noqa: E402


class ExpenseCategory(models.Model):
    """Chart of expense categories, shared by invoices and budget lines."""

    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=120)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["code"]

    def __str__(self) -> str:
        return f"{self.code} {self.name}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Categories are deactivated, not deleted.")


class Vendor(models.Model):
    name = models.CharField(max_length=200)
    contact_name = models.CharField(max_length=120, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=40, blank=True)
    address = models.TextField(blank=True)
    services = models.CharField(max_length=200, blank=True)
    insurance_expires_on = models.DateField(null=True, blank=True)
    w9_on_file = models.BooleanField(default=False)
    active = models.BooleanField(default=True)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name

    def delete(self, *args, **kwargs):
        raise PermissionError("Vendors are deactivated, not deleted.")


class Priority(models.TextChoices):
    LOW = "low", "Low"
    NORMAL = "normal", "Normal"
    URGENT = "urgent", "Urgent"


class WorkOrder(models.Model):
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    common_area = models.ForeignKey(
        "community.CommonArea", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    vendor = models.ForeignKey(
        Vendor, null=True, blank=True, on_delete=models.PROTECT, related_name="work_orders"
    )
    priority = models.CharField(max_length=8, choices=Priority.choices, default=Priority.NORMAL)
    state = models.CharField(max_length=16, default="open")
    state_changed_at = models.DateTimeField(default=timezone.now)
    due_on = models.DateField(null=True, blank=True)
    follow_up_on = models.DateField(null=True, blank=True)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"Work order #{self.pk} · {self.title}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Work orders are canceled, not deleted.")


class Schedule(models.TextChoices):
    MONTHLY = "monthly", "Monthly"
    QUARTERLY = "quarterly", "Quarterly"
    ANNUAL = "annual", "Annually"


class Contract(models.Model):
    """A board-approved recurring service contract (landscaping, pond care,
    trash...). Each invoice under it within the cap, one per period, is
    pre-approved; anything over the cap needs the normal approvals. Once
    approved, its terms are fixed (database trigger); a change is a new
    contract."""

    vendor = models.ForeignKey(Vendor, on_delete=models.PROTECT, related_name="contracts")
    title = models.CharField(max_length=200)
    category = models.ForeignKey("ExpenseCategory", on_delete=models.PROTECT, related_name="+")
    schedule = models.CharField(max_length=10, choices=Schedule.choices)
    amount_cap_cents = models.PositiveBigIntegerField(
        help_text="Most that one invoice may be and still be pre-approved."
    )
    # The contract's total value for its whole term, not to exceed (0.55,
    # invoice UX): spend is tracked against it (80% and 100% warnings) and an
    # invoice that would take the contract past it is never pre-approved.
    # Blank on contracts entered before it, or with no stated total.
    total_cap_cents = models.PositiveBigIntegerField(null=True, blank=True)
    starts_on = models.DateField()
    ends_on = models.DateField(null=True, blank=True)
    # The board resolution or minutes that approved it.
    citation = models.CharField(max_length=200)
    state = models.CharField(max_length=12, default="draft")
    state_changed_at = models.DateTimeField(default=timezone.now)
    # Board approvals it needs before it pre-approves anything: the invoice
    # rule applied to its cap (two at or above invoice.dual_approval_cents),
    # fixed when it is entered (review SEC-002). Null on contracts entered
    # before the rule; worked out from the rule when they are approved.
    required_approvals = models.PositiveSmallIntegerField(null=True, blank=True)
    entered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["vendor__name", "title"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount_cap_cents__gt=0), name="contract_cap_positive"
            ),
            models.CheckConstraint(
                condition=models.Q(ends_on__isnull=True)
                | models.Q(ends_on__gte=models.F("starts_on")),
                name="contract_ends_after_start",
            ),
            models.CheckConstraint(
                condition=models.Q(total_cap_cents__isnull=True)
                | models.Q(total_cap_cents__gte=models.F("amount_cap_cents")),
                name="contract_total_covers_one_invoice",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.vendor}: {self.title}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Contracts are ended, not deleted.")

    def period_for(self, day) -> str:
        if self.schedule == Schedule.MONTHLY:
            return f"{day.year:04d}-{day.month:02d}"
        if self.schedule == Schedule.QUARTERLY:
            return f"{day.year:04d}-Q{(day.month - 1) // 3 + 1}"
        return f"{day.year:04d}"

    def covers(self, day) -> bool:
        return self.starts_on <= day and (self.ends_on is None or day <= self.ends_on)


class Invoice(models.Model):
    vendor = models.ForeignKey(Vendor, on_delete=models.PROTECT, related_name="invoices")
    contract = models.ForeignKey(
        Contract, null=True, blank=True, on_delete=models.PROTECT, related_name="invoices"
    )
    # The contract period this invoice is for (e.g. 2027-03), when pre-approved.
    contract_period = models.CharField(max_length=10, blank=True)
    work_order = models.ForeignKey(
        WorkOrder, null=True, blank=True, on_delete=models.PROTECT, related_name="invoices"
    )
    number = models.CharField(max_length=60)
    invoice_date = models.DateField()
    due_date = models.DateField(null=True, blank=True)
    amount_cents = models.PositiveBigIntegerField()
    description = models.TextField(blank=True)
    category = models.ForeignKey(ExpenseCategory, on_delete=models.PROTECT, related_name="+")
    state = models.CharField(max_length=24, default="draft")
    state_changed_at = models.DateTimeField(default=timezone.now)
    # Fixed when the invoice is submitted, so changing the threshold rule
    # afterwards cannot reduce the approvals it needs (review A6).
    required_approvals = models.PositiveSmallIntegerField(null=True, blank=True)
    # Empty when the portal entered it from an email no member sent on (D-BILL-AUTO).
    entered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    # The accrual books (D138): the fund the cost belongs to, and for a cost
    # covering a period (insurance, a yearly contract) its first month and
    # how many months. Set while the invoice is a draft or awaiting approval;
    # frozen into ledger.InvoiceAccrual when it is approved.
    fund = models.CharField(
        max_length=10,
        choices=[("operating", "Operating fund"), ("reserve", "Reserve fund")],
        default="operating",
    )
    covers_from = models.DateField(null=True, blank=True)
    covers_months = models.PositiveSmallIntegerField(null=True, blank=True)
    # Typed in by hand (D-BILL-READ): the keys of the warnings the person who
    # entered it confirmed (operations.bills), shown to the board before it
    # approves. An uploaded bill keeps its own on its BillReading.
    entry_flags = models.CharField(max_length=200, blank=True, editable=False)

    class Meta:
        ordering = ["-invoice_date", "-id"]
        constraints = [
            models.UniqueConstraint(fields=["vendor", "number"], name="invoice_unique_per_vendor"),
            # One pre-approved invoice per contract period (void/rejected free it).
            models.UniqueConstraint(
                fields=["contract", "contract_period"],
                condition=~models.Q(contract_period="") & ~models.Q(state__in=["void", "rejected"]),
                name="invoice_one_per_contract_period",
            ),
            models.CheckConstraint(
                condition=models.Q(amount_cents__gt=0), name="invoice_amount_positive"
            ),
        ]

    def __str__(self) -> str:
        # An expense claim's bill is numbered "Reimbursement claim #2".
        return f"{self.vendor}{', ' if '#' in self.number else ' #'}{self.number}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Invoices are voided, not deleted.")

    conflict_noun = "vendor's invoice"

    def conflict_of_interest(self, user) -> bool:
        """D79: a board member the vendor's conflict disclosure names may not
        approve, pay or otherwise advance its invoices (core.conflicts)."""
        from operations.vendor_onboarding import person_conflicted

        return person_conflicted(user, self.vendor_id)

    def conflict_message(self, actor) -> str:
        return (
            "You are named in this vendor's conflict-of-interest disclosure: another board "
            "member handles its invoices."
        )


class ApprovalDecision(models.TextChoices):
    APPROVE = "approve", "Approve"
    REJECT = "reject", "Reject"


class InvoiceApproval(AppendOnlyModel):
    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name="approvals")
    approver = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    decision = models.CharField(max_length=8, choices=ApprovalDecision.choices)
    # The amount the approver saw (review D6).
    amount_cents = models.PositiveBigIntegerField(null=True, blank=True)
    note = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self) -> str:
        return f"approval #{self.pk}"


class ContractApproval(AppendOnlyModel):
    """One board member's approval of a contract (review SEC-002). Never
    edited; the approver never the person who entered it."""

    contract = models.ForeignKey(Contract, on_delete=models.PROTECT, related_name="approvals")
    approver = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    # The cap the approver saw.
    amount_cap_cents = models.PositiveBigIntegerField()
    # The total (not to exceed) the approver saw, if the contract has one.
    total_cap_cents = models.PositiveBigIntegerField(null=True, blank=True)
    note = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["contract", "approver"], name="contract_approval_once_per_person"
            ),
        ]

    def __str__(self) -> str:
        return f"contract approval #{self.pk}"


class WorkOrderEstimate(AppendOnlyModel):
    """The vendor's quoted amount for a work order, with the quote file
    attached to the work order (label "Quote"). Never edited: a revised quote
    is a new estimate, and the newest one is the work order's estimate. Once
    a board member other than the person who entered it approves it, the work
    order with its approved estimate is the association's spending
    authorization (no separate purchase orders, D150); invoices for the work
    order are compared with it."""

    work_order = models.ForeignKey(WorkOrder, on_delete=models.PROTECT, related_name="estimates")
    # Whose quote it is (null: recorded before this was kept).
    vendor = models.ForeignKey(
        Vendor, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    amount_cents = models.PositiveBigIntegerField()
    note = models.CharField(max_length=500, blank=True)
    entered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount_cents__gt=0), name="workorder_estimate_positive"
            ),
        ]

    def __str__(self) -> str:
        return f"estimate #{self.pk}"

    # D65: a board member the vendor's conflict disclosure names takes no
    # step on the estimate (operations.services.approve_estimate).
    conflict_noun = "work order estimate"

    def conflict_of_interest(self, user) -> bool:
        vendor_id = self.work_order.vendor_id
        if not vendor_id:
            return False
        from operations.vendor_onboarding import person_conflicted

        return person_conflicted(user, vendor_id)

    def conflict_message(self, actor) -> str:
        return (
            "You are named in this vendor's conflict-of-interest disclosure: another board "
            "member approves its estimate."
        )


class WorkOrderEstimateApproval(AppendOnlyModel):
    """A board member's approval of one estimate (never its entrant, never
    the manager). Never edited."""

    estimate = models.ForeignKey(
        WorkOrderEstimate, on_delete=models.PROTECT, related_name="approvals"
    )
    approver = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    # The amount the approver saw.
    amount_cents = models.PositiveBigIntegerField()
    note = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["estimate", "approver"], name="workorder_estimate_approval_once"
            ),
        ]

    def __str__(self) -> str:
        return f"estimate approval #{self.pk}"


class PaymentMethod(models.TextChoices):
    CHECK = "check", "Check"
    ACH = "ach", "ACH / bank transfer"
    CARD = "card", "Card"
    OTHER = "other", "Other"
    # A member's expense claim put on their homeowner account instead of paid
    # out (D-CLAIM-CREDIT, operations.claim_credit): no money leaves the bank.
    CREDIT = "credit", "Credited to a homeowner account, no cash"
    # The rest of a part-paid invoice the vendor will not be paid (D-BILL-LESS,
    # operations.services.close_rest): nobody received it.
    LESS = "less", "Closed for less than the invoice, not paid"


class CashPaymentManager(models.Manager.from_queryset(AppendOnlyQuerySet)):
    """The payments money left the bank for: every bank balance, deposit and
    matching figure reads these. What is still open on an invoice reads ``objects``."""

    def get_queryset(self):
        return super().get_queryset().exclude(method__in=[PaymentMethod.CREDIT, PaymentMethod.LESS])


class MadePaymentManager(models.Manager.from_queryset(AppendOnlyQuerySet)):
    """What somebody was paid, by the bank or as a credit: the costs, the register
    and the 1099 figures read these, never the rest of an invoice closed for less."""

    def get_queryset(self):
        return super().get_queryset().exclude(method=PaymentMethod.LESS)


class InvoicePayment(AppendOnlyModel):
    """A payment (or, with a negative amount, a reversal). Never edited."""

    objects = AppendOnlyQuerySet.as_manager()
    cash = CashPaymentManager()
    made = MadePaymentManager()

    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name="payments")
    paid_on = models.DateField()
    method = models.CharField(max_length=8, choices=PaymentMethod.choices)
    reference = models.CharField(
        max_length=40,
        blank=True,
        help_text="Check number or short reference - never account numbers.",
    )
    amount_cents = models.BigIntegerField()
    note = models.CharField(max_length=200, blank=True)
    # Empty when the portal recorded it from the bank statement (D-BILL-SETTLE).
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # On a reversal: the payment it takes back, once (D-PAYMENT-UNDO).
    takes_back = models.OneToOneField(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="taken_back"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["paid_on", "id"]

    def __str__(self) -> str:
        return f"payment #{self.pk}"


# --- Owner requests (Milestone 3) ------------------------------------------------------

from core.scoping import ScopedModel, ScopedQuerySet  # noqa: E402


class RequestType(models.TextChoices):
    GENERAL = "general", "General question"
    BILLING = "billing", "Billing question"
    MAINTENANCE = "maintenance", "Maintenance report"
    COMMON_AREA = "common_area", "Common area issue"


class RequestState(models.TextChoices):
    SUBMITTED = "submitted", "Submitted"
    IN_PROGRESS = "in_progress", "In progress"
    # Owner 2026-12-08: "Ask the owner for more" is gone; requests left in
    # this state read as In progress (kept, never edited in place).
    WAITING = "waiting", "In progress"
    RESOLVED = "resolved", "Resolved"
    CLOSED = "closed", "Closed"
    WITHDRAWN = "withdrawn", "Withdrawn"


OPEN_REQUEST_STATES = (RequestState.SUBMITTED, RequestState.IN_PROGRESS, RequestState.WAITING)


# D184 follow-up (owner 2026-12-08): the community setting (a rule).
HOUSEHOLD_STAFF_SEE_PRIVATE = "requests.household_staff_see_private"


class OwnerRequest(ScopedModel):
    """A question or report from someone on an account (owner, authorized
    contact or tenant). Private to the person who raised it, "a bit like
    email" (owner 2026-12-08, D184): the home's other owners and household
    members see it only when its raiser ticked "Share with my household",
    and then only from their own time. The board side is unchanged."""

    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    request_type = models.CharField(max_length=16, choices=RequestType.choices)
    subject = models.CharField(max_length=200)
    description = models.TextField()
    common_area = models.ForeignKey(
        "community.CommonArea", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    state = models.CharField(
        max_length=16, choices=RequestState.choices, default=RequestState.SUBMITTED
    )
    state_changed_at = models.DateTimeField(default=timezone.now)
    assignee = models.ForeignKey(
        "community.Person", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # Response target from the SLA rule for its type, fixed on submission.
    respond_by = models.DateField(null=True, blank=True)
    sla_citation = models.CharField(max_length=200, blank=True)
    first_response_at = models.DateTimeField(null=True, blank=True)
    work_order = models.ForeignKey(
        WorkOrder, null=True, blank=True, on_delete=models.PROTECT, related_name="requests"
    )
    created_at = models.DateTimeField(default=timezone.now)
    # D184 (0.86.0): set by its raiser on the portal form only, never by
    # email; requests made before 0.86.0 are private (migration 0023).
    shared_with_household = models.BooleanField(default=False)

    objects = ScopedQuerySet.as_manager()
    scope_lot_path = "lot"
    # Own matters (D65)
    conflict_user_fields = ("requested_by",)
    conflict_noun = "request"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        from core.scoping import owner_era_q

        # Their own; plus, only when its raiser shared it with the household
        # (D184), their account lots' requests from their own time
        # (owner_era_q covers owners, authorized and view-only contacts and
        # former owners' periods; tenants only ever see their own).
        filer = roles.filer_user_id
        mine = models.Q(requested_by_id=filer) if filer else models.Q(pk__in=[])
        return queryset.filter(mine | (models.Q(shared_with_household=True) & owner_era_q(roles)))

    @classmethod
    def scope_for_staff(cls, queryset, roles, user=None):
        """The board side (``lot.view_all``) for one viewer. Unchanged by
        default. When the board turned off
        ``requests.household_staff_see_private`` (D184 follow-up, owner
        2026-12-08), someone who lives at a home (owner, account contact or
        tenant there today) no longer sees, on the board side, that home's
        private requests raised by someone else: 404 everywhere that reads
        through scoping (lists, pages, search, counts, My items, exports).
        Never while the board has one member (D177): the only board member
        must be able to handle every request."""
        homes = roles.owned_lot_ids | roles.account_lot_ids | roles.tenant_lot_ids
        if not homes:
            return queryset
        from community.rules import rule

        if rule(HOUSEHOLD_STAFF_SEE_PRIVATE) is not False:
            return queryset
        from core import sole_board

        if sole_board.holds():
            return queryset
        hidden = models.Q(lot_id__in=homes, shared_with_household=False) & ~models.Q(
            requested_by_id=roles.user_id
        )
        return queryset.exclude(hidden)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"Request #{self.pk}"

    @property
    def is_open(self) -> bool:
        return self.state in OPEN_REQUEST_STATES

    @property
    def is_overdue(self) -> bool:
        return bool(
            self.is_open
            and self.first_response_at is None
            and self.respond_by
            and self.respond_by < timezone.localdate()
        )

    def delete(self, *args, **kwargs):
        raise PermissionError("Requests are closed or withdrawn, not deleted.")


# --- Compliance calendar (Milestone 4) -------------------------------------------------


class Recurrence(models.TextChoices):
    ONCE = "once", "Once"
    MONTHLY = "monthly", "Every month"
    QUARTERLY = "quarterly", "Every quarter"
    ANNUAL = "annual", "Every year"


class ComplianceCategory(models.TextChoices):
    INSURANCE = "insurance", "Insurance"
    TAX = "tax", "Tax filing"
    CORPORATE = "corporate", "Corporate filing"
    RESERVE = "reserve", "Reserve study"
    CONTRACT = "contract", "Seasonal or contract work"
    GOVERNANCE = "governance", "Meetings and elections"
    OTHER = "other", "Other"


class ComplianceItem(ScopedModel):
    """A recurring obligation with a due date and a reminder window."""

    scope_person_path = "responsible"
    objects = ScopedQuerySet.as_manager()

    title = models.CharField(max_length=200)
    category = models.CharField(max_length=12, choices=ComplianceCategory.choices)
    due_on = models.DateField()
    recurrence = models.CharField(max_length=10, choices=Recurrence.choices)
    remind_days = models.PositiveSmallIntegerField(default=30)
    responsible = models.ForeignKey(
        "community.Person", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    notes = models.TextField(blank=True)
    citation = models.CharField(max_length=200, blank=True)
    active = models.BooleanField(default=True)
    last_done_on = models.DateField(null=True, blank=True)
    reminded_for = models.DateField(null=True, blank=True)  # due date last reminded
    # The day of the month a recurring item falls on, so "the 31st" stays the
    # last day of each month instead of drifting to the 28th (BUG-015).
    anchor_day = models.PositiveSmallIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["due_on", "title"]

    def __str__(self) -> str:
        return self.title

    def delete(self, *args, **kwargs):
        raise PermissionError("Compliance items are retired, not deleted.")


# --- Inspections and upkeep (D-INSPECT): models in their own module -------------------
from operations.inspection_models import (  # noqa: E402, F401
    Finding,
    Inspection,
    InspectionNote,
    InspectionPhoto,
    InspectionPlan,
    InspectionRecord,
    RainReading,
)

# Finance options (D83 capital projects, D85 insurance claims): their models
# live in their own module; imported here so Django registers them.
from operations.models_options import (  # noqa: E402, F401
    CapitalProject,
    CapitalProjectApproval,
    CapitalProjectEvent,
    CapitalProjectLink,
    ChangeOrder,
    ChangeOrderDecision,
    InsuranceClaim,
    InsuranceClaimEvent,
    InsuranceMoney,
    SettlementApproval,
    SettlementOffer,
)

# Expense reimbursements and vendor checks (D77): their own module, so the
# models merge cleanly with other operations work.
from operations.models_payouts import *  # noqa: E402, F403

# --- Vendor onboarding (D79): models in their own module -----------------------------
from operations.onboarding_models import *  # noqa: E402, F403


class WorkOrderSend(AppendOnlyModel):
    """One "Send Work Order to Vendor" (owner 2026-11-30): the work order PDF
    emailed to the vendor's address on record. Append-only: sending again is
    a new row. No address, body or owner detail is kept, only whether the
    homeowner's name and phone were included."""

    work_order = models.ForeignKey(WorkOrder, on_delete=models.PROTECT, related_name="sends")
    vendor = models.ForeignKey(Vendor, on_delete=models.PROTECT, related_name="+")
    sent_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    sent_by_role = models.CharField(max_length=24)
    included_owner_contact = models.BooleanField(default=False)
    # Sent to an address typed for this send (the vendor had none, or "Send to
    # a different address"); the address itself is not kept here (the email's
    # delivery record holds only its keyed hash).
    typed_address = models.BooleanField(default=False)
    # The keyed hash of a typed address (EXP-002, 0.55.0 full check): where a
    # work order went can be checked later without keeping the address.
    address_hash = models.CharField(max_length=64, blank=True)
    saved_to_vendor = models.BooleanField(default=False)
    # The Message-ID the email went out with (matches its delivery record).
    message_id = models.CharField(max_length=200, blank=True)
    # What was sent (0.60): "rfq" (a request for quote: no approved estimate)
    # or "authorized" (the work order with its approved estimate, D150), and
    # that estimate. Blank on sends recorded before 0.60; never changed.
    mode = models.CharField(max_length=12, blank=True, default="")
    estimate = models.ForeignKey(
        WorkOrderEstimate, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # The held message (``comms.HeldMessage``) when the hold before launch kept it
    # back: the page says what became of it. A number, as the masked copy empties those.
    held_message = models.PositiveBigIntegerField(null=True, blank=True)
    sent_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-sent_at", "-pk"]


# --- Insurance declarations pages (D199): their own module -----------------------------
# --- Bills uploaded to be entered as invoices (D-BILL-READ): their own module ----------
from operations.bill_models import BillReading, BillState  # noqa: E402, F401
from operations.charge_models import (  # noqa: E402, F401
    SpendAuthorization,
    VendorCharge,
    VendorChargeBill,
)
from operations.declarations_models import (  # noqa: E402, F401
    DeclarationsReading,
    DeclarationsState,
)
from operations.service_invoice_models import (  # noqa: E402, F401
    ServiceInvoice,
    ServiceInvoiceRule,
    ServiceInvoiceState,
)
from operations.service_topup_models import (  # noqa: E402, F401
    ServiceBilling,
    ServiceTopUp,
    ServiceTopUpRule,
    ServiceTopUpStep,
)
from operations.standing_models import (  # noqa: E402, F401
    ExpenseLineChange,
    RoutineBillApproval,
    StandingAct,
    StandingApproval,
    StandingApprovalStep,
)

# --- The Treasurer's monthly disbursement register (G-11, owner 2026-12-12) -------------


class DisbursementRegisterSignature(AppendOnlyModel):
    """The Treasurer signs a month's register of payments out (Oak Creek
    Declaration § 8.6, draft Bylaws § 5.6(a): a signed memorandum for each
    expense, or a monthly register the Treasurer signs). Never edited: a month
    whose payments change after signing is signed again (a new row; the
    ``digest`` of the payments shows which version was signed)."""

    month = models.CharField(max_length=7)  # YYYY-MM
    payments = models.PositiveIntegerField()
    total_cents = models.BigIntegerField()
    digest = models.CharField(max_length=64)
    signed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    # "treasurer", or "acting" when no Treasurer held office and another
    # officer signed.
    capacity = models.CharField(max_length=12, default="treasurer")
    note = models.CharField(max_length=300, blank=True)
    signed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-month", "-signed_at", "-id"]
        constraints = [
            models.UniqueConstraint(fields=["month", "digest"], name="register_signed_once"),
        ]

    def __str__(self) -> str:
        return f"Register {self.month} signature #{self.pk}"


# --- Volunteering (D-VOLUNTEER, owner 2026-12-18): models in their own module ----------
from operations.volunteering_models import *  # noqa: E402, F403
