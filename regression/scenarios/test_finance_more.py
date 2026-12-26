"""More finance scenarios (B083): invoice approval, payments to a board
member's account (D66), payment plans (D76), sending a home's statement,
collection letters and their paper copy, the budget notice and its paper
step, and changing the security level (D111), each walked as the personas it
concerns, with the refusals, records and side effects asserted."""

import datetime
from importlib import import_module

import pytest
from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _rules_before_0870(monkeypatch):
    """These scenarios walk the two-person path of "security.lower"; the owner's
    starting values (D181 addendum) are walked in
    core/tests/test_approval_rules_start.py."""
    from core.tests.approval_before import before_0870

    before_0870(monkeypatch, "security.lower")


M = P.MONTHLY_CENTS
NOT_BOARD = ("manager", "auditor", "sysadmin", "sole_owner", "tenant", "committee_chair")


def _sys(reason="persona finance"):
    from core.scoping import system_access

    return system_access(reason)


def _account(world, lot_name):
    from community.models import Account

    with _sys():
        return Account.objects.get(lot=world.lots[lot_name], closed_on__isnull=True)


def _fresh_request(as_, world, who):
    """A request carrying the session the persona signed in with: allauth
    recorded the authenticator code's use there, which is what
    ``core.fresh_mfa.is_fresh`` reads (never a shortcut)."""
    from django.test import RequestFactory

    client = as_(who)
    request = RequestFactory().post("/")
    request.session = import_module(settings.SESSION_ENGINE).SessionStore(
        client.session.session_key
    )
    request.user = world.user(who)
    return request


# --- Invoice approval ------------------------------------------------------------------------


@pytest.fixture
def invoice_world(world):
    from operations.models import ExpenseCategory, Vendor

    with _sys():
        vendor = Vendor.objects.create(name="Pond Pros (persona)", active=True)
        cat = ExpenseCategory.objects.create(code="5190", name="Pond (persona)")
    return {"vendor": vendor, "cat": cat}


def _invoice(world, iw, cents, by="manager", number="P-1"):
    from operations import services
    from operations.demo_files import attach_sample_invoice

    inv = services.create_invoice(
        vendor=iw["vendor"],
        number=number,
        invoice_date=timezone.localdate(),
        amount_cents=cents,
        category=iw["cat"],
        actor=world.user(by),
    )
    attach_sample_invoice(inv, world.user(by))
    return services.INVOICE.apply(inv, "submit", actor=world.user(by))


@pytest.mark.scenario("invoice.approve")
@pytest.mark.parametrize("who", P.BOARD)
def test_the_manager_enters_and_board_members_approve_up_to_the_rule(
    world, invoice_world, effects, who
):
    from operations import services

    inv = _invoice(world, invoice_world, 80_000)
    assert effects.audit("invoice.entered")[-1].actor_id == world.user("manager").pk
    need = services.approvals_required(inv)
    assert need >= 1
    inv = services.approve(inv, note="Persona approval", actor=world.user(who))
    if need == 1:
        assert inv.state == "approved"
        return
    assert inv.state == "pending_approval", "one approval is not enough above the threshold"
    with pytest.raises(services.OperationsError):
        services.approve(inv, note="again", actor=world.user(who))  # never twice
    other = next(b for b in P.BOARD if b != who)
    inv = services.approve(inv, note="Persona second", actor=world.user(other))
    assert inv.state == "approved"


# --- Uploaded bills (D-BILL-READ) ---------------------------------------------------------------


def _bill(world, by):
    """An uploaded bill the AI (a stand-in) has read, with a new address on it."""
    from operations import bills
    from operations.bill_reader import BillRead
    from operations.demo_files import text_pdf

    def reader(data, name):
        return BillRead(
            vendor_name="Pond Pros (persona)",
            invoice_number="P-77",
            invoice_date=timezone.localdate(),
            total_cents=10_000,
            pay_to_address="PO Box 7781, Elsewhere, PA 19999",
        )

    file = text_pdf("bill.pdf", ["Pond Pros (persona)", "Invoice P-77", "Total due $100.00"])
    return bills.upload(file, actor=world.user(by), reader=reader)


def _bill_fields(iw) -> dict:
    return {
        "vendor": iw["vendor"],
        "number": "P-77",
        "invoice_date": timezone.localdate(),
        "amount_cents": 10_000,
        "category": iw["cat"],
    }


@pytest.fixture
def bill_ai(monkeypatch):
    from core import ai
    from documents import attachments
    from documents.models import ScanResult

    monkeypatch.setattr(ai, "api_key", lambda: "test-key-not-real")
    monkeypatch.setattr(ai, "paid_key", lambda *a: True)
    monkeypatch.setattr(attachments, "scan", lambda f: (ScanResult.CLEAN, "test"))


@pytest.mark.scenario("invoice.bill")
@pytest.mark.parametrize("who", (*P.BOARD, "manager"))
def test_a_read_bill_is_checked_into_one_draft_and_the_board_approves_it(
    world, invoice_world, effects, bill_ai, who
):
    from operations import bills, services

    reading = _bill(world, who)
    assert _invoices(invoice_world) == 0, "reading a bill enters nothing"
    fields = _bill_fields(invoice_world)
    asked = {k: fields[k] for k in ("vendor", "number", "amount_cents", "invoice_date")}
    found = bills.warnings(reading, user=world.user(who), **asked)
    assert [w.key for w in found] == ["address_unknown"]
    with pytest.raises(bills.BillError):
        bills.confirm(reading, confirmed={}, actor=world.user(who), **fields)
    assert _invoices(invoice_world) == 0
    ticked = {bills.PAYMENT: bills.token(found, bills.PAYMENT)}
    inv = bills.confirm(reading, confirmed=ticked, actor=world.user(who), **fields)
    assert inv.state == "draft"
    assert effects.audit("invoice.bill_confirmed")[-1].actor_id == world.user(who).pk
    inv = services.INVOICE.apply(inv, "submit", actor=world.user(who))
    assert inv.state == "pending_approval"
    other = next(b for b in P.BOARD if b != who)
    with pytest.raises(services.OperationsError):
        services.approve(inv, note="", actor=world.user(other))  # the warning needs a note
    services.approve(inv, note="Called the vendor", actor=world.user(other))
    assert _invoice_state(inv) == "approved"


@pytest.mark.scenario("invoice.bill")
@pytest.mark.parametrize("who", ("auditor", "sysadmin", "sole_owner", "tenant", "committee_chair"))
def test_nobody_else_uploads_checks_or_sets_aside_a_bill(
    world, invoice_world, effects, bill_ai, who
):
    from operations import bills

    reading = _bill(world, "manager")
    user = world.user(who)
    with pytest.raises(PermissionDenied):
        _bill(world, who)
    with pytest.raises(PermissionDenied):
        bills.confirm(reading, confirmed={}, actor=user, **_bill_fields(invoice_world))
    with pytest.raises(PermissionDenied):
        bills.set_aside(reading, actor=user)
    assert bills.for_user(reading.pk, user) is None
    reading.refresh_from_db()
    assert reading.invoice_id is None and reading.set_aside_at is None
    assert _invoices(invoice_world) == 0


def _invoice_state(inv) -> str:
    from operations.models import Invoice

    with _sys():
        return Invoice.objects.get(pk=inv.pk).state


def _invoices(iw) -> int:
    from operations.models import Invoice

    with _sys():
        return Invoice.objects.filter(vendor=iw["vendor"]).count()


@pytest.mark.scenario("invoice.approve")
@pytest.mark.parametrize("who", P.BOARD)
def test_the_board_member_who_entered_an_invoice_never_approves_it(
    world, invoice_world, effects, who
):
    from operations import services

    inv = _invoice(world, invoice_world, 10_000, by=who, number=f"P-{who}")
    state = _invoice_state(inv)
    effects.mark()
    with pytest.raises(services.OperationsError, match="entered this invoice"):
        services.approve(inv, note="Mine", actor=world.user(who))
    assert _invoice_state(inv) == state, f"{who} moved their own invoice"
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("invoice.approve")
@pytest.mark.parametrize("who", P.BOARD)
def test_a_vendors_first_bill_needs_a_second_person_under_any_rule(
    world, invoice_world, effects, who
):
    """D-SIMPLER (owner 2026-12-25): also where Approval rules lets one board member finish."""
    from core import approval_rules as ar
    from operations import services

    ar._record("invoice.approve", ar.APPROVERS, ar.ONE, actor=None, how="persona")
    inv = _invoice(world, invoice_world, 10_000, by=who, number=f"F-{who}")
    with pytest.raises(services.OperationsError, match="first bill from this vendor"):
        services.approve(inv, note="Mine", actor=world.user(who))
    other = next(b for b in P.BOARD if b != who)
    assert services.approve(inv, note="Looked", actor=world.user(other)).state == "approved"
    after = _invoice(world, invoice_world, 10_000, by=who, number=f"G-{who}")
    assert services.approve(after, note="Mine", actor=world.user(who)).state == "approved"
    assert effects.audit("invoice.approval_given")[-1].actor_id == world.user(who).pk


@pytest.mark.scenario("invoice.approve")
@pytest.mark.parametrize("who", NOT_BOARD)
def test_nobody_off_the_board_approves_an_invoice(world, invoice_world, effects, who):
    from operations import services

    inv = _invoice(world, invoice_world, 10_000)
    state = _invoice_state(inv)
    effects.mark()
    with pytest.raises(PermissionDenied):
        services.approve(inv, note="x", actor=world.user(who))
    assert _invoice_state(inv) == state == "pending_approval", f"{who} moved the invoice"
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("invoice.approve")
@pytest.mark.parametrize("who", ["sole_owner", "tenant", "auditor", "sysadmin", "committee_chair"])
def test_only_the_board_and_manager_enter_invoices(world, invoice_world, effects, who):
    before = _invoices(invoice_world)
    effects.mark()
    with pytest.raises(PermissionDenied):
        _invoice(world, invoice_world, 10_000, by=who)
    assert _invoices(invoice_world) == before, f"{who} entered an invoice"
    assert effects.nothing_changed(), effects.changes()


# --- Payment to a board member's account (D66) -------------------------------------------


@pytest.fixture
def board_refund(world):
    """The treasurer's home has a credit (the president posted it); the
    president proposes refunding it by check."""
    from ledger import disbursements
    from ledger import services as ledger

    ledger.post_credit(
        lot=world.lots["treasurer"],
        amount_cents=5_000,
        description="Overpaid (persona)",
        actor=world.user("president"),
    )
    return disbursements.propose_refund(
        account=_account(world, "treasurer"),
        amount_cents=5_000,
        actor=world.user("president"),
    )


def _line(batch):
    from ledger.models import DisbursementLine

    with _sys():
        return DisbursementLine.objects.filter(batch=batch).select_related("lot").get()


@pytest.mark.scenario("disbursement.board_member_payee")
@pytest.mark.parametrize("who", ["treasurer", "manager", "director", "secretary"])
def test_a_check_to_a_board_members_account_is_another_board_members(world, board_refund, who):
    from ledger import disbursements

    with _sys():
        reason = disbursements.payment_refusal(world.user(who), _line(board_refund))
    if who in ("treasurer", "manager"):
        assert reason, f"{who} may process a check to the treasurer's account"
    else:
        assert reason == "", f"{who}: {reason}"


@pytest.mark.scenario("disbursement.board_member_payee", persona="treasurer")
def test_the_payee_never_proposes_approves_or_writes_their_own_refund(world, board_refund, effects):
    from ledger import disbursements

    with pytest.raises(disbursements.DisbursementError):
        disbursements.approve(board_refund, note="mine", actor=world.user("treasurer"))
    with pytest.raises(disbursements.DisbursementError):
        disbursements.propose_refund(
            account=_account(world, "treasurer"), amount_cents=100, actor=world.user("treasurer")
        )
    assert effects.audit("policy.own_matter_refused")


def _batch_status(batch) -> str:
    from ledger import disbursements

    with _sys():
        return disbursements.batch_state(batch).status


@pytest.mark.scenario("disbursement.board_member_payee", persona="manager")
def test_the_manager_never_writes_the_check_to_a_board_members_account(
    world, board_refund, effects
):
    from ledger import disbursements
    from ledger.models import DisbursementCheck

    disbursements.approve(board_refund, note="ok", actor=world.user("director"))
    status = _batch_status(board_refund)
    effects.mark()
    with pytest.raises(disbursements.DisbursementError):
        disbursements.issue_checks(
            board_refund,
            first_number="5001",
            issued_on=timezone.localdate(),
            actor=world.user("manager"),
        )
    assert _batch_status(board_refund) == status
    with _sys():
        assert not DisbursementCheck.objects.filter(number="5001").exists()
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("disbursement.board_member_payee", persona="manager")
def test_the_manager_never_approves_the_refund_to_a_board_members_account(
    world, board_refund, effects
):
    """The manager never decides (disbursement.approve is the board's)."""
    from ledger import disbursements

    effects.mark()
    with pytest.raises(PermissionDenied):
        disbursements.approve(board_refund, note="ok", actor=world.user("manager"))
    assert _batch_status(board_refund) == "awaiting"
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("disbursement.board_member_payee", persona="director")
def test_another_board_member_approves_and_writes_it_and_the_credit_is_taken_up(
    world, board_refund, effects
):
    from core.scoping import system_access
    from ledger import disbursements
    from ledger import services as ledger

    disbursements.approve(board_refund, note="ok", actor=world.user("director"))
    assert _batch_status(board_refund) != "awaiting", "the director's approval did not count"
    checks = disbursements.issue_checks(
        board_refund,
        first_number="5002",
        issued_on=timezone.localdate(),
        actor=world.user("secretary"),
    )
    assert len(checks) == 1
    with system_access("persona balance"):
        assert ledger.balance(world.lots["treasurer"].pk) == 0
    assert effects.audit()


# --- Payment plans (D76) -------------------------------------------------------------------


def _case(world, lot_name="arrears_owner"):
    from ledger.models import CollectionCase

    with _sys():
        return CollectionCase.objects.get(lot=world.lots[lot_name])


def _plan(world, who, case=None):
    from ledger import payment_plans

    today = timezone.localdate()
    return payment_plans.prepare(
        case or _case(world),
        installments=[
            (today + datetime.timedelta(days=10), 40_000),
            (today + datetime.timedelta(days=40), 37_500),
        ],
        actor=world.user(who),
    )


@pytest.mark.scenario("payment_plan")
@pytest.mark.parametrize(("who", "approver"), [("manager", "president"), ("treasurer", "director")])
def test_a_plan_is_prepared_then_approved_by_a_different_board_member(
    world, effects, who, approver
):
    from ledger import payment_plans

    plan = _plan(world, who)
    assert payment_plans.status(plan) == "proposed"
    if who in P.BOARD:
        with pytest.raises(payment_plans.PaymentPlanError):
            payment_plans.approve(plan, actor=world.user(who))  # never the preparer
    payment_plans.approve(plan, note="Agreed", actor=world.user(approver))
    assert payment_plans.status(plan) == "active"
    assert effects.audit("payment_plan.approved")[-1].actor_id == world.user(approver).pk


@pytest.mark.scenario("payment_plan", persona="arrears_owner")
def test_the_owner_agrees_to_their_plan_and_nobody_else_can(world, effects):
    from ledger import payment_plans

    plan = _plan(world, "manager")
    for other in ("sole_owner", "tenant", "president", "manager"):
        assert not payment_plans.may_acknowledge(world.user(other), plan), other
        with pytest.raises(payment_plans.PaymentPlanError):
            payment_plans.acknowledge(plan, actor=world.user(other))
    payment_plans.acknowledge(plan, actor=world.user("arrears_owner"))
    assert effects.audit("payment_plan.acknowledged")


def _plans(world) -> int:
    from ledger.models_finance_gaps import PaymentPlan

    with _sys():
        return PaymentPlan.objects.filter(case=_case(world)).count()


@pytest.mark.scenario("payment_plan")
@pytest.mark.parametrize("who", ["auditor", "sysadmin", "sole_owner", "arrears_owner", "tenant"])
def test_nobody_else_prepares_a_plan(world, effects, who):
    from ledger import payment_plans

    before = _plans(world)
    effects.mark()
    with pytest.raises((PermissionDenied, payment_plans.PaymentPlanError)):
        _plan(world, who)
    assert _plans(world) == before, f"{who} prepared a plan"
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("payment_plan")
@pytest.mark.parametrize("who", ["auditor", "sysadmin", "sole_owner", "manager", "tenant"])
def test_nobody_off_the_board_approves_a_prepared_plan(world, effects, who):
    """The manager prepares, only a board member approves (D76)."""
    from ledger import payment_plans

    plan = _plan(world, "manager")
    effects.mark()
    with pytest.raises((PermissionDenied, payment_plans.PaymentPlanError)):
        payment_plans.approve(plan, note="x", actor=world.user(who))
    assert payment_plans.status(plan) == "proposed", f"{who} approved the plan"
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("payment_plan", persona="president")
def test_a_board_member_never_prepares_or_approves_a_plan_for_their_own_home(world, effects):
    from ledger import payment_plans
    from ledger import services as ledger

    ledger.post_charge(
        lot=world.lots["president"],
        kind="late_fee",
        amount_cents=2_500,
        description="Late fee (persona)",
        actor=world.user("director"),
    )
    case = ledger.open_case(lot=world.lots["president"], actor=world.user("director"))
    with pytest.raises((PermissionDenied, payment_plans.PaymentPlanError)):
        payment_plans.prepare(
            case,
            installments=[(timezone.localdate() + datetime.timedelta(days=5), 2_500)],
            actor=world.user("president"),
        )
    plan = payment_plans.prepare(
        case,
        installments=[(timezone.localdate() + datetime.timedelta(days=5), 2_500)],
        actor=world.user("manager"),
    )
    with pytest.raises((PermissionDenied, payment_plans.PaymentPlanError)):
        payment_plans.approve(plan, actor=world.user("president"))
    assert effects.audit("policy.own_matter_refused")


# --- Sending a home's statement -------------------------------------------------------------


def _send(world, lot_name, who="manager"):
    from ledger import statement_send

    return statement_send.send(
        world.lots[lot_name],
        channel=statement_send.CHOSEN,
        period=statement_send.CURRENT,
        actor=world.user(who),
    )


@pytest.mark.scenario("statements.send")
@pytest.mark.parametrize(
    ("who", "lot_name"),
    [
        ("sole_owner", "sole_owner"),
        ("joint_a", "joint"),
        ("joint_b", "joint"),
        ("credit_owner", "credit_owner"),
        ("arrears_owner", "arrears_owner"),
    ],
)
def test_the_statement_is_emailed_to_owners_who_chose_email(world, effects, who, lot_name):
    result = _send(world, lot_name)
    got = effects.emailed(who)
    assert len(got) == 1, f"{who}: {len(got)} statement emails"
    assert result["emailed"] >= 1
    assert not effects.letters_for(who)
    assert effects.audit("ledger.statement_sent")
    body = got[0].body
    if who == "arrears_owner":
        assert f"{(3 * M + 2_500) / 100:,.2f}" in body, "the amount due is not stated"
    if who == "credit_owner":
        assert "Amount due now: $0.00" in body


@pytest.mark.scenario("statements.send")
@pytest.mark.parametrize("who", ["paper_owner", "paper_no_login"])
def test_each_owner_on_paper_notices_still_gets_the_statement_once(world, effects, who):
    """statement_send (As each owner chose): a letter only for owners with no
    statement email (no login, or no notice consent and no statement email);
    an owner with a login who chose paper notices keeps the statement email
    unless they asked for paper statements. Either way exactly one way."""
    result = _send(world, who)
    emails, letters = effects.emailed(who), effects.letters_for(who)
    assert len(emails) + len(letters) == 1, f"{who}: {len(emails)} emails, {len(letters)} letters"
    if who == "paper_no_login":
        assert result["mailing_id"] and letters, (
            "no Paper mail letter for the owner without a login"
        )


@pytest.mark.scenario("statements.send")
@pytest.mark.parametrize(
    ("who", "lot_name"),
    [("tenant", "sole_owner"), ("view_only", "joint"), ("former_owner", "sold")],
)
def test_tenants_view_only_contacts_and_former_owners_get_no_statement_letter(
    world, effects, who, lot_name
):
    _send(world, lot_name)
    assert not effects.letters_for(who)
    if who in ("tenant", "former_owner"):
        assert not effects.emailed(who)


@pytest.mark.scenario("statements.send")
@pytest.mark.parametrize("who", ["auditor", "sysadmin", "sole_owner", "tenant"])
def test_only_the_board_and_manager_send_statements(world, effects, who):
    with pytest.raises(PermissionDenied):
        _send(world, "two_lots_1", who=who)
    assert not effects.emailed("two_lots") and not effects.letters_for("two_lots")
    assert not effects.audit("ledger.statement_sent")
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("statements.send", persona="treasurer")
def test_a_board_member_never_sends_their_own_homes_statement(world, effects):
    from ledger import statement_send

    with pytest.raises(statement_send.StatementSendError):
        _send(world, "treasurer", who="treasurer")
    assert effects.audit("policy.own_matter_refused")
    assert not effects.emailed("treasurer") and not effects.audit("ledger.statement_sent")


# --- Collection letters and the paper copy ---------------------------------------------------


@pytest.mark.scenario("collections.letter")
@pytest.mark.parametrize("who", ["manager", "director"])
def test_the_first_notice_is_generated_emailed_and_a_paper_copy_queued(world, as_, effects, who):
    from ledger.models import CollectionLetter

    case = _case(world)
    client = as_(who)
    response = client.post(reverse("collection_letter", args=[case.pk]))
    assert response.status_code == 200, response.status_code
    assert response["Content-Type"] == "application/pdf"
    assert effects.audit("ledger.notice_generated")
    assert effects.emailed("arrears_owner"), "the email copy (D153) did not go"
    with _sys():
        letter = CollectionLetter.objects.filter(case=case).latest("id")
    response = client.post(reverse("collection_paper_copy", args=[case.pk]), {"letter": letter.pk})
    assert response.status_code == 302
    assert effects.letters_for("arrears_owner"), "no paper copy queued for the home"


@pytest.mark.scenario("collections.letter")
@pytest.mark.parametrize("who", ["arrears_owner", "sole_owner", "auditor", "sysadmin", "tenant"])
def test_owners_auditor_and_sysadmin_generate_no_collection_letter(world, as_, effects, who):
    from ledger.models import CollectionLetter

    case = _case(world)
    client = as_(who)
    effects.mark()
    status = client.post(reverse("collection_letter", args=[case.pk])).status_code
    assert status in (302, 403, 404), f"{who}: {status}"
    with _sys():
        assert not CollectionLetter.objects.filter(case=case).exists()
    assert not effects.emailed("arrears_owner")
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("collections.letter", persona="president")
def test_a_board_member_never_generates_a_letter_about_their_own_home(world, effects):
    from ledger import accounting
    from ledger import services as ledger

    ledger.post_charge(
        lot=world.lots["president"],
        kind="late_fee",
        amount_cents=2_500,
        description="Late fee (persona)",
        actor=world.user("director"),
    )
    case = ledger.open_case(lot=world.lots["president"], actor=world.user("director"))
    with pytest.raises(accounting.AccountingError):
        accounting.generate_case_letter(case, actor=world.user("president"))
    assert effects.audit("policy.own_matter_refused")
    from ledger.models import CollectionLetter

    with _sys():
        assert not CollectionLetter.objects.filter(case=case).exists()


# --- Budget notice and its paper step -----------------------------------------------------


@pytest.fixture
def budget(world):
    from ledger import services as ledger
    from operations.models import ExpenseCategory

    with _sys():
        cat = ExpenseCategory.objects.create(code="5191", name="Mowing (persona)")
    b = ledger.create_budget(fiscal_year=timezone.localdate().year + 1, actor=world.user("manager"))
    ledger.add_line(
        b,
        kind="income",
        name="Assessments",
        annual_cents=12_000_00,
        income_source="assessments",
        actor=world.user("manager"),
    )
    ledger.add_line(
        b,
        kind="expense",
        name="Mowing",
        annual_cents=12_000_00,
        category=cat,
        actor=world.user("manager"),
    )
    return b


@pytest.mark.scenario("budget.notice")
@pytest.mark.parametrize("who", [*P.EMAIL_OWNERS, *P.PAPER_OWNERS, "tenant", "former_owner"])
def test_the_proposed_budget_notice_reaches_every_owner_by_email_or_paper(
    world, effects, approve_communication, budget, who
):
    """0.83.0: the treasurer drafts, a different board member approves, then the
    emails and the paper letters go out from the one record."""
    from ledger import services as ledger

    comm = ledger.draft_budget_notice(budget, stage="proposed", actor=world.user("treasurer"))
    assert not effects.emailed(who) and not effects.letters_for(who), "sent before approval"
    effects.mark()
    approve_communication("secretary", comm)
    got = [m for m in effects.emailed(who) if comm.subject[:40] in m.subject]
    letters = effects.letters_for(who)
    if who in P.EMAIL_OWNERS:
        assert len(got) == 1 and not letters, f"{who}: {len(got)} emails, {len(letters)} letters"
    elif who in P.PAPER_OWNERS:
        assert not got and len(letters) == 1, f"{who}: {len(got)} emails, {len(letters)} letters"
    else:
        assert not got and not letters, who


def _communications() -> int:
    from comms.models import OwnerCommunication

    with _sys():
        return OwnerCommunication.objects.count()


@pytest.mark.scenario("budget.notice")
@pytest.mark.parametrize("who", ["auditor", "sysadmin", "sole_owner"])
def test_only_the_board_and_manager_draft_the_budget_notice(world, budget, effects, who):
    from ledger import services as ledger

    before = _communications()
    effects.mark()
    with pytest.raises((PermissionDenied, ledger.LedgerError)):
        ledger.draft_budget_notice(budget, stage="proposed", actor=world.user(who))
    assert _communications() == before, f"{who} drafted a budget notice"
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("budget.notice", persona="treasurer")
def test_a_board_member_drafts_the_budget_notice_and_it_waits_for_approval(world, budget, effects):
    from comms import owner_comms
    from ledger import services as ledger

    before = _communications()
    comm = ledger.draft_budget_notice(budget, stage="proposed", actor=world.user("treasurer"))
    assert _communications() == before + 1
    assert owner_comms.status(comm).state == owner_comms.WAITING
    assert comm.drafted_by_id == world.user("treasurer").pk
    assert not effects.mailings, "nothing goes out before the approval"


@pytest.mark.scenario("budget.notice")
@pytest.mark.parametrize("who", ["treasurer", "manager"])
def test_the_writer_and_the_manager_never_approve_the_budget_notice(
    world, as_, effects, budget, who
):
    """The writer can't approve; the manager never decides."""
    from comms import owner_comms
    from core import approval_rules as ar
    from ledger import services as ledger

    # Where the board asks for another member (at first the writer may: D-ASK).
    ar._record(owner_comms.RULE, ar.APPROVERS, ar.OTHER, actor=None, how="persona")
    ar.forget()
    comm = ledger.draft_budget_notice(budget, stage="proposed", actor=world.user("treasurer"))
    effects.mark()
    as_(who).post(reverse("owner_communication_approve", args=[comm.pk]))
    assert owner_comms.status(comm).state == owner_comms.WAITING, who
    assert not effects.mailings and not [
        m for m in effects.emails if comm.subject[:40] in m.subject
    ]


# --- Security level (D111) ------------------------------------------------------------------


@pytest.mark.scenario("security_level.change")
@pytest.mark.parametrize("who", P.BOARD)
def test_one_board_member_raises_the_level_at_once(world, effects, who):
    from core import security_level

    start = security_level.current()
    assert start != security_level.HIGH
    how, _row = security_level.change(level=security_level.HIGH, actor=world.user(who))
    assert how == "raised" and security_level.current() == security_level.HIGH
    assert effects.audit("security.level_changed")
    assert any(world[b].email in m.to for b in P.BOARD for m in effects.emails), "board not told"


@pytest.mark.scenario("security_level.change")
@pytest.mark.parametrize(("who", "second"), [("president", "treasurer"), ("secretary", "director")])
def test_lowering_takes_two_fresh_board_members_then_seven_days(world, as_, effects, who, second):
    from core import delayed, security_level

    start = security_level.current()
    lower = security_level.LOW if start != security_level.LOW else None
    assert lower, "the persona world starts above Low"
    # Not fresh (no second factor in this request): refused.
    with pytest.raises(security_level.SecurityLevelError):
        security_level.change(level=lower, actor=world.user(who))
    how, action = security_level.change(
        level=lower, actor=world.user(who), request=_fresh_request(as_, world, who)
    )
    assert how == "proposed" and security_level.current() == start
    assert effects.audit("security.level_lowering_proposed")
    with pytest.raises(delayed.DelayedError):  # the proposer never agrees alone
        delayed.agree(action, actor=world.user(who), request=_fresh_request(as_, world, who))
    with pytest.raises(delayed.DelayedError):  # the second needs a fresh factor too
        delayed.agree(action, actor=world.user(second))
    delayed.agree(action, actor=world.user(second), request=_fresh_request(as_, world, second))
    assert security_level.current() == start, "nothing changes before the notice ends"
    delayed.apply_due(now=timezone.now() + datetime.timedelta(days=6))
    assert security_level.current() == start, "applied before seven days"
    delayed.apply_due(now=timezone.now() + datetime.timedelta(days=8))
    assert security_level.current() == lower


@pytest.mark.scenario("security_level.change")
@pytest.mark.parametrize("who", ["manager", "auditor", "sysadmin", "sole_owner", "committee_chair"])
def test_nobody_off_the_board_changes_the_level(world, as_, effects, who):
    from core import security_level

    start = security_level.current()
    for level in (security_level.HIGH, security_level.LOW):
        request = _fresh_request(as_, world, who)
        effects.mark()
        with pytest.raises(PermissionDenied):
            security_level.change(level=level, actor=world.user(who), request=request)
        assert security_level.current() == start, f"{who} changed the level"
        assert effects.nothing_changed(), effects.changes()
