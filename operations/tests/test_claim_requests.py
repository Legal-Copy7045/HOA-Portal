"""Several items on one reimbursement request (D-CLAIM-ITEMS) and the approver
changing a claim's expense line (D-EXPENSE-LINE), owner 2026-12-24."""

from __future__ import annotations

import datetime

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from audit.models import AuditEvent
from community import services as community
from core import policy
from core.policy import SYSTEM
from core.scoping import system_access
from documents.tests.helpers import pdf
from ledger import services as ledger
from ledger.bankfeeds import matching
from ledger.models import BankMatch, ReconciledItem
from operations import claim_credit as cc
from operations import claim_requests as cr
from operations import reimbursements as rb
from operations import vendor_checks as vc
from operations.models import ExpenseCategory, InvoicePayment, ReimbursementClaim
from operations.tests.test_claim_credit import (
    TODAY,
    _account,
    _balance,
    _balanced,
    _liabilities,
    _words,
    w,  # noqa: F401
)

pytestmark = pytest.mark.django_db
A, B, C = 12500, 4000, 2500
TOTAL = A + B + C


@pytest.fixture
def tools(w):  # noqa: F811
    return ExpenseCategory.objects.create(code="5600", name="Tools and supplies")


def _row(category, cents, payee, days=3):
    return {
        "amount_cents": cents,
        "spent_on": TODAY - datetime.timedelta(days=days),
        "payee": payee,
        "category": category,
        "description": "For the association",
        "files": [pdf(f"{payee}.pdf")],
    }


def _request(w, tools, who="steve", cents=(A, B, C)):  # noqa: F811
    lines = [w.category, tools, tools]
    shops = ["Department of State", "Hardware store", "Post office"]
    rows = [_row(line, c, shop) for line, c, shop in zip(lines, cents, shops, strict=False)]
    return cr.submit(rows, startup=True, actor=getattr(w, who))


def _decide(w, req, who="board2", declined=(), **kw):  # noqa: F811
    choices = {
        c.pk: {"approve": n not in declined, "reason": "Not ours" if n in declined else ""}
        for n, c in enumerate(cr.items(req))
        if rb.state(c)["status"] == "awaiting"
    }
    return cr.decide(req, choices, actor=getattr(w, who), **kw)


def _ask(w, req, who="steve", lot=None):  # noqa: F811
    account_id = _account(lot or w.home)
    claims = cr.items(req)
    [home] = [h for h in cc.homes(claims[0]) if h.account_id == account_id]
    words = cc.agreement(home, cr.state(req)["owed_cents"])
    cr.ask_credit(req, account_id=account_id, agreed=words, actor=getattr(w, who))
    return next(row for c in claims if (row := cc.asked(c)))


def _line(w, cents, *, text="TRANSFER OUT", check_number=""):  # noqa: F811
    from ledger.models import BankConnection, BankTransaction

    conn = BankConnection.objects.first() or BankConnection.objects.create(
        provider="file", display_name="Operating", created_by=w.board2
    )
    return BankTransaction.objects.create(
        connection=conn,
        bank_id=f"t{BankTransaction.objects.count()}",
        posted_on=TODAY,
        amount_cents=-cents,
        description=text,
        check_number=check_number,
        source="csv",
    )


# --- Submitting and approving ----------------------------------------------------------------


def test_each_item_keeps_its_own_line_amount_and_receipt(w, tools):  # noqa: F811
    req = _request(w, tools)
    claims = cr.items(req)
    assert [(c.amount_cents, c.category_id) for c in claims] == [
        (A, w.category.pk),
        (B, tools.pk),
        (C, tools.pk),
    ]
    assert all(rb.receipts(c).count() == 1 for c in claims) and req.total_cents == TOTAL
    assert cr.state(req)["status"] == "awaiting"


def test_one_approval_makes_every_item_an_expense_on_its_line(w, tools):  # noqa: F811
    req = _request(w, tools)
    mail.outbox.clear()
    st = _decide(w, req)
    assert (st["status"], st["approved_cents"], st["owed_cents"]) == ("approved", TOTAL, TOTAL)
    invoices = [rb.invoice_for(c) for c in cr.items(req)]
    assert [(i.category_id, i.amount_cents) for i in invoices] == [
        (w.category.pk, A),
        (tools.pk, B),
        (tools.pk, C),
    ]
    _balanced()


def test_one_item_is_declined_and_the_rest_approved(
    w,  # noqa: F811
    tools,
    django_capture_on_commit_callbacks,
):
    req = _request(w, tools)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        st = _decide(w, req, declined=(1,))
    assert (st["status"], st["owed_cents"]) == ("approved", A + C)
    assert [rb.state(c)["status"] for c in cr.items(req)] == ["approved", "declined", "approved"]
    [message] = mail.outbox  # one email for the request
    assert "Hardware store, $40.00: declined. The reason: Not ours" in message.body
    assert "$150.00 was approved" in message.body


def test_a_declined_item_needs_its_reason_and_nothing_is_half_decided(w, tools):  # noqa: F811
    req = _request(w, tools)
    ids = [c.pk for c in cr.items(req)]
    choices = {pk: {"approve": pk != ids[2], "reason": " "} for pk in ids}
    with pytest.raises(rb.ReimbursementError, match="Item 3: Say why"):
        cr.decide(req, choices, actor=w.board2)
    choices.pop(ids[2])
    with pytest.raises(rb.ReimbursementError, match="changed since"):
        cr.decide(req, choices, actor=w.board2)
    assert {rb.state(c)["status"] for c in cr.items(req)} == {"awaiting"}


def test_the_second_approval_counts_the_total(w, tools):  # noqa: F811
    """No item reaches the amount alone; together they do."""
    community.set_rule(
        key=rb.SECOND_APPROVAL_RULE, value=str(A + B), citation="Res. (t)", actor=SYSTEM
    )
    req = _request(w, tools)
    assert {c.required_approvals for c in cr.items(req)} == {2}
    assert _decide(w, req)["status"] == "awaiting"
    assert cr.state(req)["have"] == 1
    with pytest.raises(rb.ReimbursementError):
        _decide(w, req)
    # The second approver may still decline one of them.
    st = _decide(w, req, who="spouse", declined=(0,))
    assert (st["status"], st["owed_cents"]) == ("approved", B + C)


@pytest.mark.parametrize("who", ["steve", "manager", "member"])
def test_nobody_but_another_board_member_decides(w, tools, who):  # noqa: F811
    req = _request(w, tools)
    with pytest.raises((PermissionDenied, rb.ReimbursementError)):
        _decide(w, req, who=who)
    assert cr.state(req)["status"] == "awaiting"
    if who == "steve":
        assert AuditEvent.objects.filter(action="policy.own_matter_refused").exists()


def test_one_item_takes_no_step_alone(w, tools):  # noqa: F811
    """Else the total's second approval, or the one payout, could be passed by."""
    req = _request(w, tools)
    item = cr.items(req)[0]
    with pytest.raises(rb.ReimbursementError, match="one item of a request"):
        rb.approve(item, actor=w.board2)
    with pytest.raises(rb.ReimbursementError, match="one item of a request"):
        rb.decline(item, note="No", actor=w.board2)
    with pytest.raises(rb.ReimbursementError, match="one item of a request"):
        rb.withdraw(item, actor=w.steve)
    _decide(w, req)
    with pytest.raises(rb.ReimbursementError, match="one item of a request"):
        rb.pay_by_transfer(item, paid_on=TODAY, reference="X", actor=w.board2)
    account_id = _account(w.home)
    with pytest.raises(rb.ReimbursementError, match="one item of a request"):
        cc.ask(item, account_id=account_id, agreed=_words(item, account_id), actor=w.steve)


def test_the_claimant_withdraws_the_whole_request(w, tools):  # noqa: F811
    req = _request(w, tools)
    with pytest.raises(rb.ReimbursementError, match="Only the person"):
        cr.withdraw(req, actor=w.board2)
    cr.withdraw(req, actor=w.steve)
    assert cr.state(req)["status"] == "withdrawn"


# --- One payout -------------------------------------------------------------------------------


def test_one_transfer_pays_everything_approved(w, tools):  # noqa: F811
    req = _request(w, tools)
    _decide(w, req, declined=(1,))
    with pytest.raises(rb.ReimbursementError, match="changed since"):
        cr.pay_by_transfer(req, paid_on=TODAY, reference="ACH 7", cents=TOTAL, actor=w.board2)
    cr.pay_by_transfer(req, paid_on=TODAY, reference="ACH 7", cents=A + C, actor=w.board2)
    st = cr.state(req)
    assert (st["status"], st["paid_cents"], st["owed_cents"]) == ("paid", A + C, 0)
    assert InvoicePayment.objects.count() == 2
    _balanced()


def test_a_bank_line_matches_the_whole_transfer_and_is_undone_whole(w, tools):  # noqa: F811
    req = _request(w, tools)
    _decide(w, req)
    cr.pay_by_transfer(req, paid_on=TODAY, reference="ACH 7", cents=TOTAL, actor=w.board2)
    line = _line(w, TOTAL)
    [row] = matching.suggestions([line])
    [found] = row["candidates"]
    assert found.amount_cents == -TOTAL and "3 items" in found.label
    match = matching.confirm(line, kind="payment", object_id=found.object_id, actor=w.board2)
    assert matching.active_matches().count() == 3
    assert matching.suggestions([_line(w, TOTAL)])[0]["candidates"] == []
    last = matching.active_matches().order_by("-pk").first()
    assert last != match
    matching.undo(last, actor=w.board2)
    assert matching.active_matches().count() == 0 and BankMatch.objects.count() == 6
    assert len(matching.suggestions([line])[0]["candidates"]) == 1


def test_a_reconciled_item_keeps_the_whole_match(w, tools):  # noqa: F811
    from ledger.bankfeeds.base import BankFeedError
    from ledger.models import BankReconciliation

    req = _request(w, tools)
    _decide(w, req)
    cr.pay_by_transfer(req, paid_on=TODAY, reference="ACH 7", cents=TOTAL, actor=w.board2)
    line = _line(w, TOTAL)
    [found] = matching.suggestions([line])[0]["candidates"]
    match = matching.confirm(line, kind="payment", object_id=found.object_id, actor=w.board2)
    other = matching.active_matches().exclude(pk=match.pk).first()
    rec = BankReconciliation.objects.create(
        statement_date=TODAY,
        statement_balance_cents=0,
        book_balance_cents=0,
        outstanding_deposits_cents=0,
        outstanding_payments_cents=0,
        difference_cents=0,
        reconciled_by=w.board2,
    )
    ReconciledItem.objects.create(
        reconciliation=rec, kind="payment", object_id=other.object_id, amount_cents=1
    )
    with pytest.raises(BankFeedError, match="reconciled"):
        matching.undo(match, actor=w.board2)


def test_one_check_pays_the_request_and_voiding_it_opens_every_item(w, tools):  # noqa: F811
    req = _request(w, tools)
    _decide(w, req)
    [payable] = vc.payables(w.board2)
    assert (payable.remaining_cents, len(payable.parts)) == (TOTAL, 3)
    assert payable.memo == f"Reimbursement request #{req.pk}"
    ids = [payable.invoice.pk]
    assert vc.checks_pdf(ids, on=TODAY, actor=w.board2)[:4] == b"%PDF"
    [check] = vc.issue(ids, first_number="8001", issued_on=TODAY, actor=w.board2)
    assert (check.amount_cents, cr.state(req)["status"]) == (TOTAL, "paid")
    [found] = matching.suggestions([_line(w, TOTAL, check_number="8001")])[0]["candidates"]
    assert found.amount_cents == -TOTAL
    vc.void_check(check, reason="Lost", actor=w.board2)
    st = cr.state(req)
    assert (st["status"], st["owed_cents"]) == ("approved", TOTAL)
    [again] = vc.payables(w.board2)
    assert again.remaining_cents == TOTAL
    _balanced()


def test_the_claimant_never_pays_their_request(w, tools):  # noqa: F811
    req = _request(w, tools)
    _decide(w, req)
    with pytest.raises(rb.ReimbursementError, match="own claim"):
        cr.pay_by_transfer(req, paid_on=TODAY, reference="X", cents=TOTAL, actor=w.steve)
    [payable] = vc.payables(w.steve)
    with pytest.raises(vc.VendorCheckError, match="own claim"):
        vc.issue([payable.invoice.pk], first_number="1", issued_on=TODAY, actor=w.steve)


# --- One credit --------------------------------------------------------------------------------


def test_everything_approved_becomes_one_credit_and_is_undone_whole(w, tools):  # noqa: F811
    req = _request(w, tools)
    _decide(w, req, declined=(1,))
    choice = _ask(w, req)
    assert vc.payables(w.board2)[0].refusal
    with pytest.raises(rb.ReimbursementError, match="own claim"):
        cr.credit(req, choice_id=choice.pk, cents=A + C, actor=w.steve)
    with pytest.raises(rb.ReimbursementError, match="changed since"):
        cr.credit(req, choice_id=choice.pk, cents=TOTAL, actor=w.board2)
    cr.credit(req, choice_id=choice.pk, cents=A + C, actor=w.board2)
    st = cr.state(req)
    assert rb.label(st) == rb.CREDITED_LABEL and _balance(w.home) == -(A + C)
    assert not _liabilities().get("2150 Due to board and committee members", 0)
    _balanced()
    [first, _second] = cr.standing_credits(req)
    cr.undo_credit(req, credit_id=first.pk, reason="Pay it", actor=w.board2)
    assert _balance(w.home) == 0 and cr.state(req)["owed_cents"] == A + C
    _balanced()


def test_the_words_agreed_to_name_the_whole_amount(w, tools):  # noqa: F811
    req = _request(w, tools)
    _decide(w, req)
    assert "$190.00" in _ask(w, req).agreed_words
    cr.ask_payout(req, actor=w.steve)
    assert not any(cc.asked(c) for c in cr.items(req))


def test_no_credit_while_the_requests_printed_check_may_be_on_its_way(w, tools):  # noqa: F811
    req = _request(w, tools)
    _decide(w, req)
    [payable] = vc.payables(w.board2)
    vc.checks_pdf([payable.invoice.pk], on=TODAY, actor=w.board2)
    with pytest.raises(rb.ReimbursementError, match="check was printed"):
        _ask(w, req)
    assert not any(cc.asked(c) for c in cr.items(req))


# --- The approver changes the expense line -----------------------------------------------------


def _claim(w):  # noqa: F811
    return rb.submit(**_row(w.category, A, "Department of State"), actor=w.steve)


def _budget(lines):
    from ledger.models import Budget, BudgetLine, BudgetStatus

    # The year of the day the items were bought (_row), which is last year in the first days of January.
    spent = TODAY - datetime.timedelta(days=3)
    year = ledger.budget_position(next(iter(lines)).pk, spent)["fiscal_year"]
    budget = Budget.objects.create(fiscal_year=year)
    for category, cents in lines.items():
        BudgetLine.objects.create(
            budget=budget,
            kind="expense",
            name=category.name,
            category=category,
            annual_cents=cents,
        )
    Budget.objects.filter(pk=budget.pk).update(status=BudgetStatus.ADOPTED)


def test_the_approver_puts_a_claim_on_another_line(
    w,  # noqa: F811
    tools,
    django_capture_on_commit_callbacks,
):
    claim = _claim(w)
    row = rb.change_line(claim, tools.pk, actor=w.board2)
    assert (row.was, row.now, row.changed_by) == (w.category, tools, w.board2)
    assert rb.line_of(claim) == tools
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        rb.approve(claim, category_id=tools.pk, actor=w.board2)
    assert rb.invoice_for(claim).category == tools
    assert "from Legal and filing fees to Tools and supplies" in mail.outbox[0].body
    assert AuditEvent.objects.filter(action="expense_line.changed", actor=w.board2).exists()


@pytest.mark.parametrize("who", ["steve", "manager", "member"])
def test_nobody_else_changes_the_line(w, tools, who):  # noqa: F811
    claim = _claim(w)
    with pytest.raises((PermissionDenied, rb.ReimbursementError)):
        rb.change_line(claim, tools.pk, actor=getattr(w, who))
    assert rb.line_of(claim) == w.category


def test_the_line_stays_once_someone_approved_it(w, tools):  # noqa: F811
    claim = _claim(w)
    rb.approve(claim, actor=w.board2)
    with pytest.raises(rb.ReimbursementError, match="waiting for approval"):
        rb.change_line(claim, tools.pk, actor=w.spouse)


def test_an_approval_is_for_the_line_the_page_showed(w, tools):  # noqa: F811
    claim = _claim(w)
    rb.change_line(claim, tools.pk, actor=w.spouse)
    with pytest.raises(rb.ReimbursementError, match="changed meanwhile"):
        rb.approve(claim, category_id=w.category.pk, actor=w.board2)


def test_the_budget_is_judged_on_the_new_line(w, tools):  # noqa: F811
    _budget({w.category: A * 2, tools: A - 1})
    claim = _claim(w)
    assert rb.budget_of(claim)["warning"] == ""
    rb.change_line(claim, tools.pk, actor=w.board2)
    assert "Over budget" in rb.budget_of(claim)["warning"]
    with pytest.raises(rb.ReimbursementError, match="Add a note"):
        rb.approve(claim, actor=w.board2)
    rb.approve(claim, note="Urgent", actor=w.board2)


# --- Pages, My items and who sees it --------------------------------------------------------------


def test_a_person_sees_only_their_own_request(client, w, tools):  # noqa: F811
    req = _request(w, tools)
    url = reverse("reimbursement_request", args=[req.pk])
    act = reverse("reimbursement_request_action", args=[req.pk, "withdraw"])
    client.force_login(w.member)
    assert client.get(url).status_code == client.post(act).status_code == 404
    for who in (w.steve, w.board2, w.manager):
        client.force_login(who)
        assert client.get(url).status_code == 200
    # An item's own address leads to its request.
    item = reverse("reimbursement_detail", args=[cr.items(req)[1].pk])
    assert client.get(item)["Location"] == url


def test_the_form_sends_several_items(client, w, tools):  # noqa: F811
    client.force_login(w.steve)
    url = reverse("reimbursement_new")
    base = {"spent_on": TODAY.isoformat(), "description": "Supplies"}
    data = {**base, "amount_cents": "10.00", "payee": "Store", "category": tools.pk}
    data |= {f"i2-{k}": v for k, v in {**data, "amount_cents": "5.50"}.items()}
    page = client.post(url, {**data, "receipts": pdf("a.pdf")})
    assert page.status_code == 400 and not ReimbursementClaim.objects.unscoped("t").exists()
    assert "Item 2: Attach the receipt" in page.content.decode()
    client.post(url, {**data, "receipts": pdf("a.pdf"), "i2-receipts": pdf("b.pdf")})
    with system_access("t"):
        claims = list(ReimbursementClaim.objects.order_by("pk"))
    assert [c.amount_cents for c in claims] == [1000, 550]
    assert claims[0].request_id == claims[1].request_id is not None
    only_a_file = {**{k: v for k, v in data.items() if k[:3] != "i2-"}, "receipts": pdf("a.pdf")}
    page = client.post(url, {**only_a_file, "i2-receipts": pdf("b.pdf")})
    assert "Fill in item 2" in page.content.decode()


def test_the_page_decides_changes_a_line_and_pays(client, w, tools):  # noqa: F811
    req = _request(w, tools)
    first, second, third = cr.items(req)
    url = reverse("reimbursement_request", args=[req.pk])

    def act(action, **data):
        return client.post(
            reverse("reimbursement_request_action", args=[req.pk, action]), data, follow=True
        ).content.decode()

    client.force_login(w.board2)
    page = client.get(url).content.decode()
    assert "request-decision" in page and "claim-line" in page
    assert "Expense line changed" in act("line", item=first.pk, category=tools.pk)
    choices = {f"line-{c.pk}": tools.pk for c in (first, second, third)}
    act(
        "decide",
        item=[first.pk, second.pk, third.pk],
        approve=[first.pk, third.pk],
        **{f"reason-{second.pk}": "Not ours"},
        **choices,
    )
    page = client.get(url).content.decode()
    assert f'name="cents" value="{A + C}"' in page and "request-decision" not in page
    act("transfer", paid_on=TODAY.isoformat(), reference="ACH 9", cents=A + C)
    assert cr.state(req)["status"] == "paid"


def test_lists_and_my_items_show_the_request_once(client, w, tools):  # noqa: F811
    req = _request(w, tools)
    url = reverse("reimbursement_request", args=[req.pk])
    [item] = [i for i in rb.board_items(w.board2) if i.url == url]
    assert "$190.00" in item.title and "3 items" in item.detail and item.decision == ()
    [mine] = rb.claimant_items(w.steve)
    assert mine.url == url
    _decide(w, req)
    [pay] = [i for i in rb.board_items(w.board2) if i.url == url]
    assert pay.title == "Pay an approved reimbursement of $190.00"
    _ask(w, req)
    [credit] = [i for i in rb.board_items(w.board2) if i.url == url]
    assert credit.title == "Credit an approved reimbursement of $190.00"
    client.force_login(w.board2)
    page = client.get(reverse("reimbursements")).content.decode()
    assert page.count(url) == 1 and "$190.00" in page and rb.TO_CREDIT_LABEL in page


def test_a_new_owner_never_sees_the_sellers_request(client, w, tools):  # noqa: F811
    """Ownership transfer: the request follows the person, not the home."""
    req = _request(w, tools)
    with system_access("t"):
        buyer = w.member.person
    community.transfer_lot(w.home, new_owners=[buyer], transfer_date=TODAY, actor=SYSTEM)
    policy.invalidate_roles()
    client.force_login(w.member)
    assert client.get(reverse("reimbursement_request", args=[req.pk])).status_code == 404
    _decide(w, req)
    assert cc.homes(cr.items(req)[0]) == []  # and no credit to a home they sold


# --- From the independent review ----------------------------------------------------------------


def test_a_co_owners_refused_step_on_a_request_is_on_record(client, w, tools):  # noqa: F811
    """The request's own transaction would take the record back."""
    req = _request(w, tools, who="member")
    _decide(w, req)
    choice = _ask(w, req, who="member", lot=w.joint)
    refused = AuditEvent.objects.filter(action="policy.own_matter_refused", actor=w.spouse)
    with pytest.raises(rb.ReimbursementError, match="own a home together"):
        cr.credit(req, choice_id=choice.pk, cents=TOTAL, actor=w.spouse)
    assert refused.count() == 1
    cr.credit(req, choice_id=choice.pk, cents=TOTAL, actor=w.board2)
    row = cr.standing_credits(req)[0]
    with pytest.raises(rb.ReimbursementError, match="own a home together"):
        cr.undo_credit(req, credit_id=row.pk, reason="No", actor=w.spouse)
    assert refused.count() == 2
    cr.undo_credit(req, credit_id=row.pk, reason="Pay it instead", actor=w.board2)
    client.force_login(w.board2)
    page = client.get(reverse("reimbursement_request", args=[req.pk])).content.decode()
    assert "Credit of $190.00 undone by" in page and "Pay it instead" in page


def test_a_refused_decision_comes_back_as_it_was_filled_in(client, w, tools):  # noqa: F811
    """Together the two items on one line go over its budget, neither alone."""
    _budget({w.category: A, tools: B + C - 1})
    req = _request(w, tools)
    first, second, third = cr.items(req)
    data = {
        "item": [first.pk, second.pk, third.pk],
        "approve": [second.pk, third.pk],
        f"reason-{first.pk}": "Not for the association",
        f"line-{first.pk}": w.category.pk,
        f"line-{second.pk}": tools.pk,
        f"line-{third.pk}": tools.pk,
    }
    client.force_login(w.board2)
    page = client.get(reverse("reimbursement_request", args=[req.pk])).content.decode()
    assert page.count("these items together take") == 4  # by the check mark and on each item
    act = reverse("reimbursement_request_action", args=[req.pk, "decide"])
    answer = client.post(act, data)
    page = answer.content.decode()
    assert answer.status_code == 400 and "Add a note saying why" in page
    assert f'value="{first.pk}">' in page and f'value="{first.pk}" checked' not in page
    assert f'value="{second.pk}" checked' in page and "Not for the association" in page
    assert cr.state(req)["status"] == "awaiting"
    client.post(act, {**data, "note": "Agreed at the meeting"})
    assert cr.state(req)["approved_cents"] == B + C


def test_a_withdrawn_request_says_so_and_why_an_item_was_declined(
    w,  # noqa: F811
    tools,
    django_capture_on_commit_callbacks,
):
    req = _request(w, tools, cents=(200000, B, C))
    _decide(w, req, declined=(1,))
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        cr.withdraw(req, actor=w.steve)
    assert cr.state(req)["status"] == "withdrawn"
    assert "Hardware store" in mail.outbox[0].body and "Not ours" in mail.outbox[0].body


def test_my_items_never_shows_part_of_a_request(w, tools):  # noqa: F811
    _request(w, tools)
    claims = ReimbursementClaim.objects.unscoped("t")
    assert len(rb._whole(claims.all(), 1)) == len(rb._whole(claims.all(), 2)) == 3


def test_a_line_moved_back_is_no_move(w, tools):  # noqa: F811
    claim = _claim(w)
    rb.change_line(claim, tools.pk, actor=w.board2)
    assert "moved it" in rb.line_words(claim)
    rb.change_line(claim, w.category.pk, actor=w.board2)
    assert rb.line_words(claim) == ""


def test_the_form_names_the_item_by_its_own_number(client, w, tools):  # noqa: F811
    client.force_login(w.steve)
    url = reverse("reimbursement_new")
    base = {
        "spent_on": TODAY.isoformat(),
        "description": "Supplies",
        "amount_cents": "10.00",
        "payee": "Store",
        "category": tools.pk,
    }
    third = {f"i3-{k}": v for k, v in base.items()}
    page = client.post(url, {**base, **third, "receipts": pdf("a.pdf")}).content.decode()
    assert "Item 3: Attach the receipt" in page and page.count('span-row" data-testid') == 9
    assert page.count('data-testid="more-item" open') == 2  # item 2 too: 3 sits inside it
    bad = {**third, "i3-amount_cents": "ten"}
    page = client.post(url, {**base, **bad, "receipts": pdf("a.pdf")}).content.decode()
    assert "Item 3: nothing has been saved yet" in page and "#id_i3-amount_cents" in page


def test_a_refused_receipt_leaves_no_file_of_an_earlier_item(w, tools, monkeypatch):  # noqa: F811
    from documents import attachments
    from documents.services import DocumentError

    stored, real = [], attachments.attach

    def attach(claim, f, **kw):
        if stored:
            raise DocumentError("The file was flagged by the malware scanner.")
        stored.append(real(claim, f, **kw).file)
        return type("Kept", (), {"file": stored[0]})

    monkeypatch.setattr(attachments, "attach", attach)
    with pytest.raises(rb.ReimbursementError, match="Item 2: the receipt was not accepted"):
        _request(w, tools)
    assert stored and not stored[0].storage.exists(stored[0].name)


def test_a_hand_made_number_is_no_server_error(client, w, tools):  # noqa: F811
    req = _request(w, tools)
    client.force_login(w.board2)
    url = reverse("reimbursement_request_action", args=[req.pk, "decide"])
    for text in ("²", "9" * 40, ""):
        assert client.post(url, {"item": [text]}).status_code == 400


def test_a_decision_from_my_items_is_for_the_line_it_named(w, tools):  # noqa: F811
    from core import batch_decisions
    from operations import batch_approvals  # noqa: F401  (registers)

    claim = _claim(w)
    [item] = [i for i in rb.board_items(w.board2) if i.decision]
    assert str(w.category) in item.detail and item.seen == str(w.category.pk)
    rb.change_line(claim, tools.pk, actor=w.spouse)
    handler = batch_decisions.HANDLERS["reimbursement"]
    with pytest.raises(rb.ReimbursementError, match="changed meanwhile"):
        handler(claim.pk, batch_decisions.APPROVE, "", w.board2, None, seen=item.seen)
    handler(claim.pk, batch_decisions.APPROVE, "", w.board2, None, seen=str(tools.pk))
    assert rb.state(claim)["status"] == "approved"


# --- 0.188.0 release review ------------------------------------------------------------------


def _narrow(action, treasurer):
    from community.models import Office, OfficeHolding
    from core.models import BoardPermissionMatrix

    with system_access("t"):
        OfficeHolding.objects.create(
            person=treasurer.person, office=Office.TREASURER, start_date=TODAY
        )
    BoardPermissionMatrix.objects.create(narrowed={action: ["treasurer"]})
    policy.invalidate_roles()


def test_the_treasurers_own_request_can_have_an_item_declined(w, tools):  # noqa: F811
    """Approving is the Treasurer's: on their own request, anybody else on the board
    decides it whole, a declined item too."""
    req = _request(w, tools)
    _narrow("reimbursement.approve", w.steve)
    st = _decide(w, req, declined=(1,))
    assert (st["status"], st["owed_cents"]) == ("approved", A + C)


def test_a_second_approver_who_may_not_decline_is_told_on_the_page(
    client,
    w,  # noqa: F811
    tools,
):
    req = _request(w, tools, who="member", cents=(200_000, 150_000))
    _narrow("reimbursement.approve", w.steve)
    _decide(w, req, "steve")
    one, two = cr.items(req)
    client.force_login(w.board2)
    page = client.post(
        reverse("reimbursement_request_action", args=[req.pk, "decide"]),
        {
            "item": [one.pk, two.pk],
            "approve": [one.pk],
            f"line-{one.pk}": rb.line_of(one).pk,
            f"line-{two.pk}": rb.line_of(two).pk,
            f"reason-{two.pk}": "Not for the association",
        },
    )
    assert page.status_code == 400
    words = page.content.decode()
    assert "decline an item here" in words and 'value="Not for the association"' in words
    assert cr.state(req)["status"] == "awaiting"
    assert AuditEvent.objects.filter(action__contains="refused").exists()
    assert _decide(w, req)["status"] == "approved"  # the second approval is theirs


def test_a_decision_opens_to_the_board_after_waiting(w, tools, monkeypatch):  # noqa: F811
    from core import board_matrix

    req = _request(w, tools)
    _narrow("reimbursement.approve", w.renter)
    with pytest.raises(PermissionDenied):
        _decide(w, req)
    monkeypatch.setattr(board_matrix, "_waited", lambda since: since is not None)
    assert _decide(w, req, declined=(1,))["status"] == "approved"


def test_lists_show_what_was_approved_not_what_was_asked(client, w, tools):  # noqa: F811
    req = _request(w, tools)
    _decide(w, req, declined=(0,))
    [item] = [i for i in rb.claimant_items(w.steve) if "reimbursement" in i.title]
    assert "$65.00" in item.title and "$190.00" not in item.title
    client.force_login(w.steve)
    words = client.get(reverse("reimbursements")).content.decode()
    assert "$65.00" in words and "of $190.00 asked for" in words


def test_a_request_credited_in_one_step_reads_as_one_credit(w, tools):  # noqa: F811
    """Its items' entries are no credit split into parts, and its invoices no
    bill split to avoid the second approval."""
    from ledger import anomalies

    req = _request(w, tools, cents=(20_000, 15_000, 10_000))
    _decide(w, req)
    choice = _ask(w, req)
    cr.credit(req, choice_id=choice.pk, cents=45_000, actor=w.board2)
    since = TODAY - datetime.timedelta(days=5)
    [found] = anomalies._owner_credits(since, {})
    assert found.key.startswith("credit:") and "$450.00" in found.title
    assert anomalies._split_invoices(since, {}) == []


def test_an_owner_of_the_credited_home_never_signs_its_register(w, tools):  # noqa: F811
    from operations import register

    req = _request(w, tools, who="member")
    _decide(w, req)
    choice = _ask(w, req, who="member", lot=w.joint)
    cr.credit(req, choice_id=choice.pk, cents=TOTAL, actor=w.board2)
    rows = list(InvoicePayment.objects.all())
    assert register._pays_signer(rows, w.spouse) and register._pays_signer(rows, w.member)
    assert not register._pays_signer(rows, w.board2)
    first = cr.standing_credits(req)[0].pk
    cr.undo_credit(req, credit_id=first, reason="Pay it out", actor=w.board2)
    back = list(InvoicePayment.objects.filter(amount_cents__lt=0))
    assert back and register._pays_signer(back, w.spouse)


def test_a_new_owner_on_the_account_asks_for_the_claimants_word_again(w, tools):  # noqa: F811
    from community.models import Ownership

    req = _request(w, tools)
    _decide(w, req)
    choice = _ask(w, req)
    with system_access("t"):
        Ownership.objects.create(
            lot=w.home, person=w.renter.person, account_id=_account(w.home), start_date=TODAY
        )
    assert cc.waiting(cr.items(req)) == {}
    with pytest.raises(rb.ReimbursementError, match="has not asked"):
        cr.credit(req, choice_id=choice.pk, cents=TOTAL, actor=w.board2)
    again = _ask(w, req)
    assert cc.SHARED in again.agreed_words
    cr.credit(req, choice_id=again.pk, cents=TOTAL, actor=w.board2)
    assert _balance(w.home) == -TOTAL


def test_with_the_feature_off_the_ledger_says_what_to_switch_on(client, w, monkeypatch):  # noqa: F811
    from core import features

    req_claim = rb.submit(**_row(w.category, A, "Department of State"), actor=w.steve)
    rb.approve(req_claim, actor=w.board2)
    account_id = _account(w.home)
    cc.ask(req_claim, account_id=account_id, agreed=_words(req_claim, account_id), actor=w.steve)
    row = cc.credit(req_claim, choice_id=cc.asked(req_claim).pk, cents=A, actor=w.board2)
    real = features.enabled
    monkeypatch.setattr(
        features, "enabled", lambda key, *a, **k: key != "reimbursements" and real(key, *a, **k)
    )
    client.force_login(w.board2)
    words = client.get(reverse("lot_ledger", args=[w.home.pk])).content.decode()
    assert "Switch on Expense reimbursements" in words and "Undo it from the claim" not in words
    with pytest.raises(ledger.LedgerError, match="Switch on Expense reimbursements first"):
        ledger.reverse_entry(row.entry, reason="No", actor=w.board2)


def test_the_form_says_how_much_can_be_sent(client, w):  # noqa: F811
    client.force_login(w.steve)
    words = client.get(reverse("reimbursement_new")).content.decode()
    assert "all items together can be up to" in words


# --- The points of the last release review ----------------------------------------------------


def test_no_bank_transfer_while_a_printed_check_may_be_on_its_way(w, tools):  # noqa: F811
    """The paper could still be cashed: the claimant would be paid twice."""
    req = _request(w, tools)
    _decide(w, req)
    [payable] = vc.payables(w.board2)
    vc.checks_pdf([payable.invoice.pk], on=TODAY, actor=w.board2)
    pay = {"paid_on": TODAY, "reference": "T-1", "actor": w.board2}
    with pytest.raises(rb.ReimbursementError, match="could pay it twice"):
        cr.pay_by_transfer(req, cents=TOTAL, **pay)
    assert not InvoicePayment.objects.exists()
    # The way out the words give: record the check, void it, then the transfer.
    [check] = vc.issue([payable.invoice.pk], first_number="7001", issued_on=TODAY, actor=w.board2)
    vc.void_check(check, reason="Destroyed", actor=w.board2)
    cr.pay_by_transfer(req, cents=TOTAL, **pay)
    assert cr.state(req)["status"] == "paid"
    one = _claim(w)
    rb.approve(one, actor=w.board2)
    vc.checks_pdf([rb.state(one)["invoice"].pk], on=TODAY, actor=w.board2)
    with pytest.raises(rb.ReimbursementError, match="could pay it twice"):
        rb.pay_by_transfer(one, **pay)


def test_a_former_owners_login_withdraws_nothing(w, tools, monkeypatch):  # noqa: F811
    req, one = _request(w, tools), _claim(w)
    real = policy.roles_for
    left = policy.Roles(person_id=w.steve.person.pk, groups=frozenset({policy.FORMER_OWNER}))
    assert rb.may_withdraw(w.steve, req) and rb.may_withdraw(w.steve, one)
    monkeypatch.setattr(policy, "roles_for", lambda u: left if u == w.steve else real(u))
    monkeypatch.setattr(rb, "roles_for", policy.roles_for)
    assert not rb.may_withdraw(w.steve, req) and not rb.may_withdraw(w.steve, one)
    for step in (lambda: cr.withdraw(req, actor=w.steve), lambda: rb.withdraw(one, actor=w.steve)):
        with pytest.raises(PermissionDenied):
            step()
    assert cr.state(req)["status"] == "awaiting" and rb.state(one)["status"] == "awaiting"


def test_who_credited_after_waiting_may_undo_it_and_others_read_why_not(
    client,
    w,  # noqa: F811
    tools,
    monkeypatch,
):
    from core import board_matrix

    req = _request(w, tools)
    _decide(w, req)
    _narrow(cc.PERMISSION, w.renter)
    choice = _ask(w, req)
    with monkeypatch.context() as m:
        m.setattr(board_matrix, "_waited", lambda since, now=None: since is not None)
        cr.credit(req, choice_id=choice.pk, cents=TOTAL, actor=w.board2)
        row = cr.standing_credits(req)[0]
        assert cc.undo_since(row, w.board2) and cc.undo_since(row, w.spouse) is None
        url = reverse("reimbursement_request", args=[req.pk])
        client.force_login(w.spouse)  # on the board, but did not make it
        words = client.get(url).content.decode()
        assert "claim-credit-no-undo" in words and 'data-testid="claim-credit-undo"' not in words
        with pytest.raises(PermissionDenied):
            cr.undo_credit(req, credit_id=row.pk, reason="No", actor=w.spouse)
        client.force_login(w.board2)
        assert 'data-testid="claim-credit-undo"' in client.get(url).content.decode()
        cr.undo_credit(req, credit_id=row.pk, reason="Pay it out", actor=w.board2)
    assert cr.standing_credits(req) == []
    # It had not really waited: such a credit is the chosen office's to undo.
    assert cc.undo_since(row, w.board2) is None


def test_a_masked_copy_keeps_a_credit_a_co_owner_shares(w, tools):  # noqa: F811
    """What was agreed to is a field of its own, not read from masked words."""
    req = _request(w, tools, who="member")
    _decide(w, req)
    choice = _ask(w, req, who="member", lot=w.joint)
    assert choice.shared
    choice.agreed_words = "Words 12"  # as masked, never saved
    assert cc._stands(choice, cc.homes(cr.items(req)[0]))
    own = _request(w, tools)
    _decide(w, own)
    assert not _ask(w, own).shared


def test_a_claim_with_two_approvals_split_nothing(w, tools):  # noqa: F811
    from ledger import anomalies

    for key in ("invoice.dual_approval_cents", "reimbursement.second_approval_cents"):
        community.set_rule(key=key, value="50000", citation="t", actor=SYSTEM)
    since = TODAY - datetime.timedelta(days=5)

    def under():
        return [f for f in anomalies._limit_rules(since, {}) if f.key.startswith("under:")]

    req = _request(w, tools, cents=(48_000, 48_000))  # $960.00 in all: two approvals
    _decide(w, req)
    _decide(w, req, "renter")
    assert cr.state(req)["status"] == "approved" and under() == []
    one = rb.submit(**_row(w.category, 48_000, "Hardware store"), actor=w.steve)
    rb.approve(one, actor=w.board2)  # one approval was enough, just under the limit
    assert [f.key for f in under()] == [f"under:{rb.state(one)['invoice'].pk}"]


def test_a_credited_claim_is_no_vendor_payment(w, tools, monkeypatch):  # noqa: F811
    from ledger import anomalies

    req = _request(w, tools)
    _decide(w, req)
    choice = _ask(w, req)
    cr.credit(req, choice_id=choice.pk, cents=TOTAL, actor=w.board2)
    since = TODAY - datetime.timedelta(days=5)
    monkeypatch.setattr(anomalies, "rule", lambda key: 0)  # every hour is off hours
    titles = [f.title for f in anomalies._off_hours(since, {})]
    assert any(t.startswith("Owner credit") for t in titles)
    assert not any(t.startswith("Vendor payment") for t in titles)
    assert anomalies._unusual_actor(since, {}) == []
    assert anomalies._large_payments(since, {}) == []


def test_the_annual_letter_counts_only_credits_that_were_given(w, tools):  # noqa: F811
    from governance.letter_facts import Years, credits_and_special
    from ledger.books import periods

    def given():
        with system_access("t"):  # as the letter reads its facts
            return credits_and_special(year)[0]["value"]

    ledger.post_credit(lot=w.home, amount_cents=1000, description="Goodwill", actor=w.board2)
    year = Years.of(periods.fiscal_year_of(TODAY))
    before = given()
    assert "10.00" in str(before)
    req = _request(w, tools)
    _decide(w, req)
    cr.credit(req, choice_id=_ask(w, req).pk, cents=TOTAL, actor=w.board2)
    assert given() == before
    wrong = ledger.post_credit(lot=w.home, amount_cents=700, description="X", actor=w.board2)
    ledger.reverse_entry(wrong, reason="Wrong home", actor=w.board2)
    assert given() == before
