"""An expense claim credited to the claimant's homeowner account (D-CLAIM-CREDIT,
owner 2026-12-24): 2150 to the home's account, no cash, undone on both sides."""

from __future__ import annotations

import datetime
from types import SimpleNamespace

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community
from community.models import BoardSeat, Person, Role
from community.tests.factories import LotFactory, make_member
from core import setup_mode, sole_board
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.test_sole_board import fresh
from documents.tests.helpers import pdf
from governance import services as governance
from ledger import accounting, accounts, allocation
from ledger import services as ledger
from ledger.books import basis, funds, journal, statements
from ledger.models import AccountingSetup, LedgerEntry
from operations import claim_credit as cc
from operations import register
from operations import reimbursements as rb
from operations import services as ops
from operations import vendor_checks as vc
from operations.models import (
    ClaimCredit,
    ClaimCreditChoice,
    ExpenseCategory,
    InvoicePayment,
)

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate()
START = TODAY - datetime.timedelta(days=60)
CENTS = 12500
DUE = funds.DUE_TO_MEMBERS_ACCOUNT


@pytest.fixture
def w():
    funds.ensure_default_categories()
    setup = AccountingSetup.get()
    setup.opening_cash_on, setup.opening_cash_cents = START, 0
    setup.save()
    home = LotFactory(street_address="1 Alpha Way")
    joint = LotFactory(street_address="2 Alpha Way")
    out = SimpleNamespace(
        home=home,
        joint=joint,
        steve=make_member(board=True, lots=[home]),
        board2=make_member(board=True, lots=[LotFactory(street_address="3 Alpha Way")]),
        spouse=make_member(board=True, lots=[joint]),
        member=make_member(lots=[joint]),
        renter=make_member(board=True),  # on the board, owns no home
        manager=make_member(roles=[Role.MANAGER]),
        category=ExpenseCategory.objects.create(code="5500", name="Legal and filing fees"),
    )
    committee = governance.create_committee(name="Grounds", actor=out.steve)
    with system_access("t"):
        person = Person.objects.get(user=out.member)
    governance.appoint_committee_member(committee, person=person, actor=out.steve)
    return out


def _claim(w, who="steve", cents=CENTS, approve=True, startup=True):
    claim = rb.submit(
        amount_cents=cents,
        spent_on=TODAY - datetime.timedelta(days=3),
        payee="Department of State",
        category=w.category,
        description="Filing fee",
        files=[pdf("receipt.pdf")],
        actor=getattr(w, who),
        startup=startup,
    )
    if approve:
        rb.approve(claim, actor=w.board2)
    return claim


def _account(lot):
    with system_access("t"):
        return accounts.current_account_id(lot.pk)


def _words(claim, account_id):
    left = claim.amount_cents - rb.state(claim)["paid_cents"]
    return next((cc.agreement(h, left) for h in cc.homes(claim) if h.account_id == account_id), "")


def _ask(w, claim, who="steve", lot=None, agreed=True):
    account_id = _account(lot or w.home)
    return cc.ask(
        claim,
        account_id=account_id,
        agreed=_words(claim, account_id) if agreed else "",
        actor=getattr(w, who),
    )


def _credit(w, claim, who="board2", cents=CENTS):
    choice = cc.asked(claim)
    return cc.credit(
        claim, choice_id=choice.pk if choice else 0, cents=cents, actor=getattr(w, who)
    )


def _credited(w):
    claim = _claim(w)
    _ask(w, claim)
    return claim, _credit(w, claim)


def _balance(lot):
    with system_access("t"):
        return ledger.balance(lot.pk)


def _liabilities():
    fund = statements.balance_sheet(TODAY, basis.ACCRUAL)["funds"]["operating"]
    return dict(fund["liabilities_rows"])


def _balanced():
    for b in basis.BASES:
        for f in statements.balance_sheet(TODAY, b)["funds"].values():
            assert f["assets"] - f["liabilities"] == f["fund_balance"], (b, f["label"])


def _lines(account, b=basis.ACCRUAL):
    return [
        (line.debit, line.credit)
        for line in accounting.journal_lines(TODAY, TODAY, b)
        if line.account == account
    ]


# --- The books and the cash ----------------------------------------------------------------


def test_a_credit_clears_what_is_owed_and_no_cash_moves(w):
    claim = _claim(w)
    assert _liabilities()[DUE] == CENTS
    cash = accounting.book_balance(TODAY)
    _ask(w, claim)
    row = _credit(w, claim)

    assert rb.state(claim)["status"] == "paid"
    assert rb.label(rb.state(claim)) == rb.CREDITED_LABEL
    assert _balance(w.home) == -CENTS
    assert row.entry.account_id == _account(w.home)
    assert DUE not in _liabilities() or _liabilities()[DUE] == 0
    assert _lines(DUE) == [(CENTS, 0)]
    # Modified cash books never had the debt: the credit is the expense.
    assert _lines("5500 Legal and filing fees", basis.MODIFIED_CASH) == [(CENTS, 0)]
    _balanced()

    # No cash: not in the bank's balance, nor anywhere a bank line is matched.
    assert accounting.book_balance(TODAY) == cash
    assert accounting.uncleared(TODAY)["payments"] == []
    assert [i for i in journal.cash_items(TODAY) if i.kind == "payment"] == []
    assert not InvoicePayment.cash.exists() and InvoicePayment.objects.count() == 1


def test_the_whole_cost_is_one_expense_on_both_bases(w):
    _credited(w)
    for b in basis.BASES:
        months = statements.income_statement(START, TODAY, basis=b)
        assert months["expense_total"] == CENTS, b


def test_the_credit_pays_what_is_open_and_then_later_charges(w):
    ledger.post_charge(
        lot=w.home,
        kind="other_charge",
        amount_cents=5000,
        description="Key",
        posted_on=TODAY,
        actor=SYSTEM,
    )
    _credited(w)
    with system_access("t"):
        assert allocation.open_charges(w.home.pk) == []
    ledger.post_charge(
        lot=w.home,
        kind="other_charge",
        amount_cents=7500,
        description="Later",
        posted_on=TODAY,
        actor=SYSTEM,
    )
    with system_access("t"):
        assert allocation.open_charges(w.home.pk) == []
    assert _balance(w.home) == 0


def test_undoing_reverses_both_sides_and_the_claim_is_owed_again(w):
    claim, row = _credited(w)
    with pytest.raises(rb.ReimbursementError, match="reason"):
        cc.undo(claim, credit_id=row.pk, reason=" ", actor=w.board2)
    cc.undo(claim, credit_id=row.pk, reason="Wrong home", actor=w.board2)
    st = rb.state(claim)
    assert st["status"] == "approved" and st["paid_cents"] == 0
    assert st["invoice"].state == "approved"
    assert _balance(w.home) == 0
    assert _liabilities()[DUE] == CENTS
    _balanced()
    assert accounting.book_balance(TODAY) == 0
    # The claimant is asked afresh, and the claim can be paid out instead.
    assert cc.asked(claim) is None
    with pytest.raises(rb.ReimbursementError, match="already undone"):
        cc.undo(claim, credit_id=row.pk, reason="Twice", actor=w.board2)
    rb.pay_by_transfer(claim, paid_on=TODAY, reference="TRF-1", actor=w.board2)
    assert rb.label(rb.state(claim)) == "Paid"
    assert accounting.book_balance(TODAY) == -CENTS


def test_the_accounts_side_is_never_reversed_alone(w):
    claim, row = _credited(w)
    with pytest.raises(ledger.LedgerError, match="undo it from the claim"):
        ledger.reverse_entry(row.entry, reason="Oops", actor=w.board2)
    # An ordinary credit still is.
    plain = ledger.post_credit(lot=w.home, amount_cents=100, description="Goodwill", actor=w.board2)
    ledger.reverse_entry(plain, reason="Oops", actor=w.board2)
    assert rb.state(claim)["status"] == "paid"


def test_a_partly_paid_claim_credits_what_is_left(w):
    claim = _claim(w)
    ops.record_payment(
        rb.state(claim)["invoice"],
        paid_on=TODAY,
        method="ach",
        amount_cents=2500,
        actor=w.board2,
        from_claim=True,
    )
    _ask(w, claim)
    with pytest.raises(rb.ReimbursementError, match="left to pay changed"):
        _credit(w, claim, cents=CENTS)
    _credit(w, claim, cents=10000)
    assert _balance(w.home) == -10000
    assert accounting.book_balance(TODAY) == -2500
    assert rb.label(rb.state(claim)) == "Paid"


# --- Who asks, who credits -----------------------------------------------------------------


def test_the_claimant_agrees_first_and_the_words_are_kept(w):
    claim = _claim(w, who="member")
    with pytest.raises(rb.ReimbursementError, match="agree"):
        _ask(w, claim, who="member", lot=w.joint, agreed=False)
    row = _ask(w, claim, who="member", lot=w.joint)
    assert "every owner on it, not to me alone" in row.agreed_words
    assert "$125.00" in row.agreed_words and "2 Alpha Way" in row.agreed_words
    # The other owner of the home is a board member: not their credit to make.
    with pytest.raises(rb.ReimbursementError, match="own a home together"):
        _credit(w, claim, who="spouse")
    _credit(w, claim)
    assert _balance(w.joint) == -CENTS


def test_nobody_credits_or_undoes_their_own_claim_and_the_manager_never_does(w):
    claim = _claim(w)
    _ask(w, claim)
    for who in ("steve", "manager"):
        with pytest.raises((rb.ReimbursementError, PermissionDenied)):
            _credit(w, claim, who=who)
    with pytest.raises(PermissionDenied):
        _credit(w, claim, who="member")
    assert not ClaimCredit.objects.exists() and _balance(w.home) == 0
    row = _credit(w, claim)
    for who in ("steve", "manager", "member"):
        with pytest.raises((rb.ReimbursementError, PermissionDenied)):
            cc.undo(claim, credit_id=row.pk, reason="x", actor=getattr(w, who))
    assert _balance(w.home) == -CENTS


def test_the_manager_never_credits_a_committee_members_claim_either(w):
    claim = _claim(w, who="member")
    _ask(w, claim, who="member", lot=w.joint)
    with pytest.raises((rb.ReimbursementError, PermissionDenied)):
        _credit(w, claim, who="manager")
    assert not ClaimCredit.objects.exists() and not InvoicePayment.objects.exists()


def test_only_a_homeowners_approved_claim_and_only_their_own_home(w):
    claim = _claim(w, approve=False)
    with pytest.raises(rb.ReimbursementError, match="approved"):
        _ask(w, claim)
    rb.approve(claim, actor=w.board2)
    with pytest.raises(rb.ReimbursementError, match="owns a home"):
        _ask(w, claim, lot=w.joint)
    with pytest.raises(rb.ReimbursementError, match="person who made the claim"):
        _ask(w, claim, who="board2")
    renter = _claim(w, who="renter")
    assert cc.homes(renter) == []
    with pytest.raises(rb.ReimbursementError, match="owns a home"):
        _ask(w, renter, who="renter")


def test_nobody_credits_what_was_not_asked_for(w):
    claim = _claim(w)
    with pytest.raises(rb.ReimbursementError, match="not asked"):
        _credit(w, claim)
    choice = _ask(w, claim)
    cc.ask_payout(claim, actor=w.steve)
    with pytest.raises(rb.ReimbursementError, match="not asked"):
        cc.credit(claim, choice_id=choice.pk, cents=CENTS, actor=w.board2)
    # Asked again: the page drawn before is out of date.
    _ask(w, claim)
    with pytest.raises(rb.ReimbursementError, match="changed their mind"):
        cc.credit(claim, choice_id=choice.pk, cents=CENTS, actor=w.board2)


def test_a_claim_asked_for_as_a_credit_is_not_paid_out(w):
    claim = _claim(w)
    _ask(w, claim)
    with pytest.raises(rb.ReimbursementError, match="asked for this claim as a credit"):
        rb.pay_by_transfer(claim, paid_on=TODAY, reference="TRF-1", actor=w.board2)
    [row] = vc.payables(w.board2)
    assert "as a credit" in row.refusal
    cc.ask_payout(claim, actor=w.steve)
    rb.pay_by_transfer(claim, paid_on=TODAY, reference="TRF-1", actor=w.board2)
    assert rb.state(claim)["status"] == "paid"


def test_after_a_sale_the_waiting_credit_is_paid_out_instead(w):
    claim = _claim(w, who="member")
    choice = _ask(w, claim, who="member", lot=w.joint)
    with system_access("t"):
        buyer = Person.objects.get(user=w.renter)
    community.transfer_lot(w.joint, new_owners=[buyer], transfer_date=TODAY, actor=SYSTEM)
    assert cc.homes(claim) == [] and cc.asked(claim) is None
    with pytest.raises(rb.ReimbursementError, match="not asked"):
        cc.credit(claim, choice_id=choice.pk, cents=CENTS, actor=w.board2)
    assert _balance(w.joint) == 0
    rb.pay_by_transfer(claim, paid_on=TODAY, reference="TRF-1", actor=w.board2)


def test_a_moved_credit_keeps_its_books_and_is_undone_where_it_is(w):
    claim, row = _credited(w)
    first = _account(w.home)
    with system_access("t"):
        buyer = Person.objects.get(user=w.renter)
    community.transfer_lot(w.home, new_owners=[buyer], transfer_date=TODAY, actor=SYSTEM)
    second = _account(w.home)
    assert second != first
    # A sale recorded late leaves it with the claimant, as they agreed.
    live = ledger.live_copy(row.entry)
    assert live == row.entry and live.account_id == first
    ledger.reassign_entry(live, account_id=second, reason="Asked by both", actor=w.board2)
    _balanced()
    assert _liabilities().get(DUE, 0) == 0
    cc.undo(claim, credit_id=row.pk, reason="Pay it out", actor=w.board2)
    assert _balance(w.home) == 0
    assert _liabilities()[DUE] == CENTS
    _balanced()


def test_a_credit_is_not_a_way_to_pay_a_vendor(w):
    from operations.finance_views import PaymentForm

    claim = _claim(w)
    assert "credit" not in dict(PaymentForm().fields["method"].choices)
    with pytest.raises(ops.OperationsError):
        ops.record_payment(
            rb.state(claim)["invoice"],
            paid_on=TODAY,
            method="credit",
            amount_cents=CENTS,
            actor=w.board2,
        )


# --- The register, the record and My items ---------------------------------------------------


def test_the_register_names_it_credited_no_cash(client, w):
    claim, row = _credited(w)
    month = f"{TODAY:%Y-%m}"
    data = register.register(month, actor=w.board2)
    assert data["total_cents"] == data["credited_cents"] == CENTS
    client.force_login(w.board2)
    page = client.get(reverse("treasurer_register") + f"?month={month}").content.decode()
    assert "Credited, no cash" in page
    assert "Credited to homeowner accounts, no cash" in page
    digest = data["digest"]
    cc.undo(claim, credit_id=row.pk, reason="Wrong", actor=w.board2)
    after = register.register(month, actor=w.board2)
    assert after["total_cents"] == after["credited_cents"] == 0
    assert after["has_credits"] and after["digest"] != digest


def test_each_step_is_on_record_and_the_claimant_hears(
    w, mailoutbox, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        claim, row = _credited(w)
        cc.undo(claim, credit_id=row.pk, reason="Wrong home", actor=w.board2)
    for action in ("credit_asked", "credited", "credit_undone"):
        event = AuditEvent.objects.get(action=f"reimbursement.{action}")
        assert event.metadata["claim_id"] == claim.pk
    bodies = [m.body for m in mailoutbox if m.to == [w.steve.email]]
    assert any("Credit my homeowner account to offset future assessments" in b for b in bodies)
    assert any("is now a credit on your homeowner account" in b for b in bodies)
    assert any("taken back" in b and "Wrong home" in b for b in bodies)


def test_my_items_point_at_the_credit_for_those_who_may_make_it(w):
    claim = _claim(w, who="member")
    _ask(w, claim, who="member", lot=w.joint)

    def titles(user):
        return [i.title for i in rb.board_items(user)]

    assert "Credit an approved reimbursement of $125.00" in titles(w.board2)
    for who in (w.manager, w.spouse):
        assert not [t for t in titles(who) if "approved reimbursement" in t]


# --- The words (owner 2026-12-24) ------------------------------------------------------------


@pytest.mark.parametrize(
    ("term", "words"),
    [
        ("Assessment", "assessments"),
        ("Dues", "dues"),
        ("Fee", "fees"),
        ("Common Facility Assessment", "common facility assessments"),
        ("HOA fee", "HOA fees"),
        ("Levy", "levies"),
        ("Maintenance charge / Maintenance charges", "maintenance charges"),
    ],
)
def test_the_option_uses_the_communitys_word_in_the_plural(client, w, term, words):
    community.set_rule(key="charge.everyday_term", value=term, citation="t", actor=SYSTEM)
    assert cc.option_words() == f"Credit my homeowner account to offset future {words}"
    claim = _claim(w)
    client.force_login(w.steve)
    page = client.get(reverse("reimbursement_detail", args=[claim.pk])).content.decode()
    assert f"Credit my homeowner account to offset future {words}" in page
    assert f"then future {words}." in page


# --- The page --------------------------------------------------------------------------------


def _act(client, claim, action, **data):
    return client.post(reverse("reimbursement_action", args=[claim.pk, action]), data, follow=True)


def test_the_claims_page_from_asking_to_undoing(client, w):
    claim = _claim(w)
    url = reverse("reimbursement_detail", args=[claim.pk])
    client.force_login(w.board2)
    assert "claim-credit-ask" not in client.get(url).content.decode()

    client.force_login(w.steve)
    assert 'data-testid="claim-credit-ask"' in client.get(url).content.decode()
    page = _act(client, claim, "askcredit", account=_account(w.home)).content.decode()
    assert "Check the box to agree" in page
    account_id = _account(w.home)
    agree = _words(claim, account_id)
    page = _act(client, claim, "askcredit", account=account_id, agree=agree).content.decode()
    assert "You asked for a credit" in page and "Pay me back instead" in page
    assert 'data-testid="claim-credit"' not in page

    client.force_login(w.board2)
    page = client.get(url).content.decode()
    assert 'data-testid="claim-credit"' in page and "Record bank transfer" not in page
    choice = ClaimCreditChoice.objects.unscoped("t").get()
    page = _act(client, claim, "credit", choice=choice.pk, cents=CENTS).content.decode()
    assert "No cash was paid" in page and rb.CREDITED_LABEL in page
    row = ClaimCredit.objects.get()

    listing = client.get(reverse("reimbursements")).content.decode()
    assert rb.CREDITED_LABEL in listing
    page = _act(client, claim, "undocredit", credit=row.pk, note="Wrong").content.decode()
    assert "The claim is owed to the member again" in page and "undone by" in page


def test_another_members_claim_is_not_found(client, w):
    claim = _claim(w)
    client.force_login(w.member)
    for action in ("askcredit", "askpayout", "credit", "undocredit"):
        assert (
            client.post(reverse("reimbursement_action", args=[claim.pk, action])).status_code == 404
        )


def test_the_credit_shows_on_the_owners_account(client, w):
    _credited(w)
    with system_access("t"):
        entry = LedgerEntry.objects.get(lot=w.home)
    assert entry.description.startswith("Expense claim #")
    client.force_login(w.steve)
    assert "credited to this account" in client.get(reverse("my_account")).content.decode()


# --- Nobody approves, credits or pays their own claim (D-CLAIM-DUTIES) ------------------------


def _alone(w, stays="steve"):
    """Everyone else on the board has left it."""
    with system_access("t"):
        BoardSeat.objects.exclude(person__user=getattr(w, stays)).update(
            ended_on=TODAY - datetime.timedelta(days=1), end_reason="term_expired"
        )


@pytest.mark.parametrize("alone", ["setup", "sole", "both"])
def test_their_own_claim_waits_for_another_board_member_at_every_setting(w, client, alone):
    """Also in setup mode, as the only board member, and with a fresh check."""
    claim = _claim(w, approve=False)
    if alone in ("sole", "both"):
        _alone(w)
        assert sole_board.applies(w.steve)
    if alone in ("setup", "both"):
        setup_mode.start(reason="fresh install")
    with pytest.raises(rb.ReimbursementError, match="own claim"):
        rb.approve(claim, actor=w.steve, request=fresh(w.steve))
    with pytest.raises(rb.ReimbursementError, match="own claim"):
        rb.decline(claim, note="No.", actor=w.steve, request=fresh(w.steve))
    assert rb.state(claim)["status"] == "awaiting"
    assert AuditEvent.objects.filter(action="policy.own_matter_refused").count() == 2
    client.force_login(w.steve)
    html = client.get(reverse("reimbursement_detail", args=[claim.pk])).content.decode()
    assert reverse("reimbursement_action", args=[claim.pk, "approve"]) not in html
    assert reverse("reimbursement_action", args=[claim.pk, "decline"]) not in html
    assert "This is your own claim: another board member approves and pays it." in html
    assert ("until the portal has a second board member" in html) is (alone != "setup")
    assert not rb.board_items(w.steve)


def test_the_only_board_member_never_pays_or_credits_their_own_claim(w):
    claim = _claim(w)
    choice = _ask(w, claim)
    _alone(w)
    steps = (
        lambda: rb.pay_by_transfer(
            claim, paid_on=TODAY, reference="T-1", actor=w.steve, request=fresh(w.steve)
        ),
        lambda: cc.credit(
            claim, choice_id=choice.pk, cents=CENTS, actor=w.steve, request=fresh(w.steve)
        ),
        lambda: vc.issue(
            [rb.state(claim)["invoice"].pk], first_number="1", issued_on=TODAY, actor=w.steve
        ),
    )
    for step in steps:
        with pytest.raises((rb.ReimbursementError, vc.VendorCheckError), match="own claim"):
            step()
    assert rb.state(claim)["paid_cents"] == 0


def test_an_owner_of_the_same_home_never_credits_it_not_even_alone_on_the_board(w):
    claim = _claim(w, who="member")
    choice = _ask(w, claim, who="member", lot=w.joint)
    _alone(w, stays="spouse")
    with pytest.raises(rb.ReimbursementError, match="own home"):
        cc.credit(claim, choice_id=choice.pk, cents=CENTS, actor=w.spouse, request=fresh(w.spouse))
    assert AuditEvent.objects.filter(action="policy.own_matter_refused").exists()


def test_the_only_board_member_still_decides_somebody_elses_claim(w):
    claim = _claim(w, who="member", approve=False)
    _alone(w)
    rb.approve(claim, actor=w.steve, request=fresh(w.steve))
    assert rb.state(claim)["status"] == "approved"


# --- Found by the review of the branch ----------------------------------------------------------


def test_a_claimant_whose_seat_ended_still_chooses(w, client):
    """Being the claimant is enough: a request they can't take back would block the payout."""
    claim = _claim(w)
    _alone(w, stays="board2")
    _ask(w, claim)
    client.force_login(w.steve)
    html = client.get(reverse("reimbursement_detail", args=[claim.pk])).content.decode()
    assert "Pay me back instead" in html
    client.post(reverse("reimbursement_action", args=[claim.pk, "askpayout"]))
    assert cc.asked(claim) is None
    rb.pay_by_transfer(claim, paid_on=TODAY, reference="TRF-1", actor=w.board2)
    assert rb.state(claim)["status"] == "paid"


def test_no_credit_while_a_printed_check_may_be_on_its_way(w, client):
    claim = _claim(w)
    invoice = rb.state(claim)["invoice"]
    vc.checks_pdf([invoice.pk], on=TODAY, actor=w.board2)
    with pytest.raises(rb.ReimbursementError, match="check was printed"):
        _ask(w, claim)
    client.force_login(w.steve)
    html = client.get(reverse("reimbursement_detail", args=[claim.pk])).content.decode()
    assert "claim-credit-printed" in html and "claim-credit-ask" not in html
    # The way out the page gives: record the check, void it, then ask.
    (check,) = vc.issue([invoice.pk], first_number="7001", issued_on=TODAY, actor=w.board2)
    vc.void_check(check, reason="Destroyed", actor=w.board2)
    _ask(w, claim)
    _credit(w, claim)
    assert rb.label(rb.state(claim)) == rb.CREDITED_LABEL
    assert _balance(w.home) == -CENTS


def test_the_homes_ledger_points_to_the_claim_instead_of_reverse(w, client):
    claim, row = _credited(w)
    assert cc.claims_on(w.home) == {row.entry_id: claim.pk} and cc.claims_on(w.joint) == {}
    client.force_login(w.board2)
    html = client.get(reverse("lot_ledger", args=[w.home.pk])).content.decode()
    assert "Undo it from the claim" in html and "Reverse this entry" not in html


def test_the_claimant_reads_that_it_will_be_credited(w, client):
    claim = _claim(w)
    assert "approved, to be paid" in rb.claimant_items(w.steve)[0].title
    _ask(w, claim)
    assert "approved, to be credited" in rb.claimant_items(w.steve)[0].title
    client.force_login(w.steve)
    for page in (reverse("reimbursements"), reverse("reimbursement_detail", args=[claim.pk])):
        assert rb.TO_CREDIT_LABEL in client.get(page).content.decode()


def test_the_only_board_members_refused_check_is_on_record(w):
    claim = _claim(w)
    _alone(w)
    with (
        sole_board.serving(fresh(w.steve)),
        pytest.raises(vc.VendorCheckError, match="own claim"),
    ):
        vc.checks_pdf([rb.state(claim)["invoice"].pk], on=TODAY, actor=w.steve)
    assert AuditEvent.objects.filter(action="policy.own_matter_refused").exists()


def _narrow_to_treasurer(user):
    from community.models import Office, OfficeHolding
    from core import policy
    from core.models import BoardPermissionMatrix

    with system_access("t"):
        OfficeHolding.objects.create(person=user.person, office=Office.TREASURER, start_date=START)
    BoardPermissionMatrix.objects.create(narrowed={cc.PERMISSION: ["treasurer"]})
    policy.invalidate_roles()


@pytest.mark.parametrize("office", ["steve", "spouse"])
def test_a_treasurers_own_credit_falls_back_to_another_board_member(w, office):
    """Credits given to the Treasurer only: on the Treasurer's own claim, or one
    for the home they share, any other board member may take the step (D170)."""
    claim = _claim(w, "steve" if office == "steve" else "member")
    _narrow_to_treasurer(getattr(w, office))
    if office == "steve":
        _ask(w, claim)
    else:
        _ask(w, claim, "member", w.joint)
    st = rb.state(claim)
    assert cc.page(claim, st, w.board2)["may_credit"]
    assert not cc.page(claim, st, getattr(w, office))["may_credit"]
    row = _credit(w, claim)
    cc.undo(claim, credit_id=row.pk, reason="Pay it out", actor=w.board2)
    assert _liabilities()[DUE] == CENTS


def test_a_narrowed_credit_opens_to_the_board_after_waiting(w):
    claim = _claim(w)
    _narrow_to_treasurer(w.renter)
    choice = _ask(w, claim)
    st = rb.state(claim)
    assert not cc.page(claim, st, w.board2)["may_credit"]
    with pytest.raises(PermissionDenied):
        _credit(w, claim)
    from core import board_matrix

    long_ago = choice.created_at - datetime.timedelta(days=board_matrix.fallback_days() + 1)
    assert cc.refusal(w.board2, claim, choice.account, long_ago) == ""


def test_the_words_agreed_to_are_the_words_read(w):
    """Another owner joins the account while the page is open."""
    claim = _claim(w)
    account_id = _account(w.home)
    read = _words(claim, account_id)
    with system_access("t"):
        from community.models import Ownership

        Ownership.objects.create(
            lot=w.home, person=w.renter.person, account_id=account_id, start_date=START
        )
    with pytest.raises(rb.ReimbursementError, match="Read it again"):
        cc.ask(claim, account_id=account_id, agreed=read, actor=w.steve)
    assert _ask(w, claim).agreed_words == _words(claim, account_id) != read


@pytest.mark.parametrize(("owed", "held"), [(CENTS + 1, False), (CENTS, True), (CENTS - 100, True)])
def test_a_credit_holds_notices_only_when_it_would_pay_all_the_home_owes(w, owed, held):
    """0.229.0 (#830, L-C1): a small claim kept a home with a large debt out of late fees and
    collection for as long as the claim waited."""
    from ledger import collection_auto

    ledger.post_charge(
        lot=w.home,
        kind="other_charge",
        amount_cents=owed,
        description="Old",
        posted_on=TODAY - datetime.timedelta(days=50),
        actor=SYSTEM,
    )
    _ask(w, _claim(w))
    with system_access("t"):
        concerns = collection_auto.payment_concerns([w.home.pk])
    assert (concerns.get(w.home.pk) == collection_auto.CREDIT) is held


def test_an_approved_claims_bill_is_numbered_in_words(w):
    """No letter prefix (glossary, WD-012): "Reimbursement claim #2", not "R-2"."""
    claim = _claim(w)
    invoice = claim.invoice_link.invoice
    assert invoice.number == f"Reimbursement claim #{claim.pk}"
    assert str(invoice) == f"{invoice.vendor}, {invoice.number}"
    from ledger import anomalies

    assert invoice.pk in anomalies._own_claims()
