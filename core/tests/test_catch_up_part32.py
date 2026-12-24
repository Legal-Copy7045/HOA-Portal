"""Catch-up part 32 (#553, #556): the sign-in check of one-person steps, steps already
decided, the sole board member's own matters, and settings read at one moment.
Fictional data only."""

from __future__ import annotations

import datetime
from types import SimpleNamespace

import pytest
from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from community.models import BoardSeat
from community.tests.factories import LotFactory, days_ago, make_member
from core import approval_rules, fresh_resume, setup_mode, sole_board
from core.scoping import system_access
from core.tests import test_check_asked as asked
from core.tests.test_check_asked import (  # noqa: F401 - shared fixtures
    chargeback_world,
    contribution_world,
    difference_world,
    fake,
    journal_world,
    loan_world,
    plan_world,
    project_world,
    reversal_world,
    two_people,
    w,
)
from core.tests.test_fresh_resume import _sign_in
from core.tests.test_sole_board import fresh, stale

pytestmark = pytest.mark.django_db

ALREADY = "already"
CHECK = "confirm it's you"


def _one(key):
    approval_rules._record(key, approval_rules.APPROVERS, "one", actor=None, how="test")
    if approval_rules.FRESH in approval_rules.REGISTRY[key].settings:
        approval_rules._record(key, approval_rules.FRESH, False, actor=None, how="test")
    approval_rules.forget()
    assert not approval_rules.fresh_on(key)


# --- One board member is enough: the check is asked at once too (security) --------------------


def _propose_chargeback(get, **kw):
    from ledger import chargebacks
    from ledger.tests.test_chargebacks import _propose

    return chargebacks.status(_propose(get("chargeback_world"), **kw))


def _propose_journal(get, **kw):
    from ledger.books import adjustments
    from ledger.tests.test_journal_entries import _enter

    return adjustments.status(_enter(get("journal_world").board, **kw))


def _propose_difference(get, **kw):
    from payments.models import StripeDifferenceClosureDecision
    from payments.tests.test_stripe_differences import _propose

    closure = _propose(get("difference_world"), **kw)
    decided = StripeDifferenceClosureDecision.objects.filter(closure=closure).exists()
    return "approved" if decided else "waiting"


PROPOSALS = {
    "ledger.chargeback": (_propose_chargeback, lambda g: g("chargeback_world").board),
    "books.adjustment": (_propose_journal, lambda g: g("journal_world").board),
    "stripe.difference_close": (_propose_difference, lambda g: g("difference_world")["board"]),
}


@pytest.mark.parametrize("key", PROPOSALS)
def test_proposing_never_finishes_alone_without_the_check(request, two_people, key):  # noqa: F811
    """#556 SEC-001: with the rule at one board member and its own check off."""
    propose, who = PROPOSALS[key]
    _one(key)
    assert propose(request.getfixturevalue, request=stale(who(request.getfixturevalue))) == (
        "waiting"
    )


@pytest.mark.parametrize("key", PROPOSALS)
def test_proposing_with_the_check_still_finishes_at_once(request, two_people, key):  # noqa: F811
    propose, who = PROPOSALS[key]
    _one(key)
    assert propose(request.getfixturevalue, request=fresh(who(request.getfixturevalue))) == (
        "approved"
    )


def test_a_loan_between_funds_waits_without_the_check(request, two_people):  # noqa: F811
    board = request.getfixturevalue("loan_world")["board"]
    _one("ledger.interfund")
    assert approval_rules.alone("ledger.interfund", board, stale(board)) == ""
    assert approval_rules.alone("ledger.interfund", board, None) == approval_rules.BASIS_RULE


def test_a_charge_reversal_asks_for_the_check(request, two_people):  # noqa: F811
    """#556: ``approve`` finished it with the starter's old check."""
    starter, page, words, done = asked._reversal(request.getfixturevalue)
    _one("ledger.charge_reversal")
    client = Client()
    _sign_in(client, starter, age=3600)
    asked._press(client, page, words, done)


# --- A decided step says so, before any check -------------------------------------------------


@pytest.mark.parametrize("fallback", ["one", "setup", "sole", "after"])
def test_the_refusal_of_a_decided_step_offers_no_check(two_people, monkeypatch, fallback):  # noqa: F811
    """#556 SIR-1005: each way to finish alone offered the check all the same."""
    key, words = "invoice.approve", "This is already decided."
    actor = make_member(board=True)
    if fallback != "sole":
        make_member(board=True)
    request, started = stale(actor), timezone.now() - datetime.timedelta(days=30)
    if fallback == "one":
        approval_rules._record(key, approval_rules.APPROVERS, "one", actor=None, how="test")
    elif fallback == "setup":
        setup_mode.start(reason="fresh install")
    elif fallback == "after":
        approval_rules._record(key, approval_rules.ESCALATE, 3, actor=None, how="test")
    approval_rules.forget()
    args = {"request": request, "started_at": started}
    assert not approval_rules.fallback(key, actor, request, started_at=started)
    assert approval_rules.refusal(key, words, actor=actor, **args) != words
    approval_rules.fallback(key, actor, request, started_at=started)
    assert approval_rules.refusal(key, words, actor=None, **args) == words


DECIDED = [
    asked._chargeback, asked._journal, asked._difference, asked._loan, asked._plan,
    asked._merge, asked._contribution,
]  # fmt: skip


@pytest.mark.parametrize("case", DECIDED, ids=lambda c: c.__name__.strip("_"))
def test_a_decided_step_is_said_before_the_check(request, two_people, monkeypatch, case):  # noqa: F811
    """#556 SIR-1006: a page left open asked for the check, only to say it was decided."""
    starter, page, words, done = case(request.getfixturevalue)
    client = Client()
    setup_mode.start(reason="fresh install")
    _sign_in(client, starter, age=0)
    action, fields = asked._form(client.get(page).content.decode(), words)
    client.post(action or page, fields, HTTP_REFERER=f"http://testserver{page}")
    assert done()
    _sign_in(client, starter, age=3600)
    offered = []
    monkeypatch.setattr(fresh_resume, "offer", lambda words, **kw: offered.append(words) or words)
    client.post(action or page, fields, HTTP_REFERER=f"http://testserver{page}")
    assert offered == []


def test_a_decided_claim_write_off_reversal_and_purchase_say_so(monkeypatch):
    from ledger import charge_reversals, investments, writeoffs
    from operations import reimbursements

    actor = make_member(board=True)
    mine = SimpleNamespace(
        pk=1, proposed_by_id=actor.pk, submitted_by_id=actor.pk, recorded_by_id=actor.pk,
        proposed_at=None, created_at=None, recorded_at=None, is_credit=False,
    )  # fmt: skip
    asked_for = []
    monkeypatch.setattr(approval_rules, "alone", lambda *a, **k: asked_for.append(a) or "")
    monkeypatch.setattr(approval_rules, "fallback", lambda *a, **k: asked_for.append(a) or "")
    for module in (charge_reversals, investments, writeoffs, reimbursements):
        monkeypatch.setattr(module, "require", lambda *a, **k: None)
    monkeypatch.setattr(writeoffs, "_fresh", lambda wo: SimpleNamespace(**vars(wo), account_id=1))
    monkeypatch.setattr(writeoffs, "_refuse_own", lambda *a: None)
    monkeypatch.setattr(writeoffs, "_refuse_own_account", lambda *a: None)
    monkeypatch.setattr(writeoffs, "status", lambda wo: writeoffs.APPROVED)
    monkeypatch.setattr(reimbursements, "_refuse_own", lambda *a: None)
    monkeypatch.setattr(reimbursements, "state", lambda c: {"approvers": [], "status": "approved"})
    monkeypatch.setattr(charge_reversals, "_refuse_own_matter", lambda *a: None)
    monkeypatch.setattr(charge_reversals, "_matter", lambda r: None)
    monkeypatch.setattr(charge_reversals.ChargeReversalDecision.objects, "filter", _exists)
    monkeypatch.setattr(investments, "needs_decision", lambda inv: False)
    for approve, error in (
        (writeoffs.approve, writeoffs.WriteOffError),
        (reimbursements.approve, reimbursements.ReimbursementError),
        (charge_reversals.approve, charge_reversals.ReversalError),
        (lambda inv, **k: investments.decide_purchase(inv, approve=True, **k),
         investments.InvestmentError),
    ):  # fmt: skip
        with pytest.raises(error):
            approve(mine, actor=actor, request=stale(actor))
    assert asked_for == []


@pytest.mark.parametrize("why", ["no reason", "decided"])
def test_refusing_a_closure_or_canceling_a_plan_looks_first(monkeypatch, why):
    """0.179.1 review SIR-501, SIR-502: the check was asked, and a step recorded as done
    alone, for a reason too short or a step already decided."""
    from ledger import payment_plans
    from payments import differences

    actor, asked_for = make_member(board=True), []
    step = SimpleNamespace(pk=1, proposed_by_id=0)
    note = "" if why == "no reason" else "It was paid twice"
    for module in (differences, payment_plans):
        monkeypatch.setattr(module, "require", lambda *a, **k: None)
    monkeypatch.setattr(differences.conflicts, "refuse", lambda *a, **k: asked_for.append(a))
    monkeypatch.setattr(payment_plans, "_refuse_own", lambda *a: asked_for.append(a))
    monkeypatch.setattr(differences.StripeDifferenceClosureDecision.objects, "filter", _exists)
    monkeypatch.setattr(payment_plans, "status", lambda plan: "completed")
    with pytest.raises(differences.DifferenceError):
        differences.refuse(step, note=note, actor=actor, request=stale(actor))
    with pytest.raises(payment_plans.PaymentPlanError):
        payment_plans.cancel(step, note=note, actor=actor, request=stale(actor))
    assert asked_for == []


def _exists(**_kw):
    return SimpleNamespace(exists=lambda: True)


def test_the_waited_words_are_said_of_their_own_step_only(two_people):  # noqa: F811
    """#556 SIR-1007: in one batch, a step that has not waited borrowed the words."""
    key = "invoice.approve"
    actor = make_member(board=True)
    make_member(board=True)
    approval_rules._record(key, approval_rules.ESCALATE, 3, actor=None, how="test")
    approval_rules.forget()
    request, now = stale(actor), timezone.now()
    approval_rules.fallback(key, actor, request, started_at=now - datetime.timedelta(days=4))
    assert "in time" in approval_rules.refusal(key, "Another.", request=request)
    approval_rules.fallback(key, actor, request, started_at=now)
    assert approval_rules.refusal(key, "Another.", request=request) == "Another."


# --- The sole board member's own matters ------------------------------------------------------


@pytest.fixture
def alone_on_the_board():
    lot = LotFactory(street_address="3 Gamma Way")
    return SimpleNamespace(
        board=make_member(board=True, lots=[lot]),
        lot=lot,
    )


def _own_chargeback(world):
    from ledger import chargebacks
    from ledger.models import ChargeBack
    from ledger.tests.test_chargebacks import _propose

    colleague = make_member(board=True)
    cb = _propose(world, actor=colleague, lot=world.lot)
    with system_access("t"):  # whose term ended since
        BoardSeat.objects.filter(person__user=colleague).update(
            ended_on=days_ago(1), end_reason="term_expired"
        )

    def done():
        with system_access("t"):
            return chargebacks.status(ChargeBack.objects.get(pk=cb.pk)) == "approved"

    return reverse("chargeback_detail", args=[cb.pk]), "Approve", done


def _own_claim(world):
    from operations import reimbursements
    from operations.models import ExpenseCategory
    from operations.tests.test_payouts import _claim

    category = ExpenseCategory.objects.create(code="5400", name="Supplies")
    claim = _claim({"category": category, "board": world.board}, who="board")
    return (
        reverse("reimbursement_detail", args=[claim.pk]),
        "Approve",
        lambda: reimbursements.state(claim)["status"] == "approved",
    )


@pytest.mark.parametrize("case", [_own_chargeback, _own_claim], ids=["chargeback", "claim"])
def test_the_only_board_member_is_asked_for_the_check_on_their_own_matter(alone_on_the_board, case):
    """#556 SEC-002: told to confirm it's them, with nothing to press."""
    world = alone_on_the_board
    assert sole_board.applies(world.board)
    page, words, done = case(world)
    client = Client()
    _sign_in(client, world.board, age=3600)
    from core.tests.test_fresh_resume import _pass_check, _resubmit, _resume_url

    action, fields = asked._form(client.get(page).content.decode(), words)
    url = _resume_url(client.post(action or page, fields, HTTP_REFERER=f"http://testserver{page}"))
    assert not done()
    _pass_check(client)
    _resubmit(client, client.get(url).content.decode())
    assert done()


@pytest.mark.parametrize("case", [_own_chargeback, _own_claim], ids=["chargeback", "claim"])
def test_with_a_second_board_member_their_own_matter_has_no_button(alone_on_the_board, case):
    world = alone_on_the_board
    make_member(board=True)
    page, words, done = case(world)
    client = Client()
    _sign_in(client, world.board, age=0)
    assert asked._form(client.get(page).content.decode(), words) is None
    client.post(page, {"action": "approve"}, HTTP_REFERER=f"http://testserver{page}")
    assert not done()


def test_the_only_board_member_reads_a_decided_matter_of_their_own(alone_on_the_board, monkeypatch):
    """They were asked for the check only to be told it was decided, and a decision made
    alone was recorded for a step that did nothing."""
    from core import conflicts

    world = alone_on_the_board
    page, _words, done = _own_claim(world)
    client = Client()
    _sign_in(client, world.board, age=0)
    client.post(page, {"action": "approve"}, HTTP_REFERER=f"http://testserver{page}")
    if not done():
        action, fields = asked._form(client.get(page).content.decode(), "Approve")
        client.post(action or page, fields, HTTP_REFERER=f"http://testserver{page}")
    assert done()
    used = []
    monkeypatch.setattr(conflicts, "refuse", lambda *a, **k: used.append(a))
    from operations import reimbursements
    from operations.models import ReimbursementClaim

    with system_access("t"):
        claim = ReimbursementClaim.objects.get()
    with pytest.raises(reimbursements.ReimbursementError, match="waiting for approval"):
        reimbursements.approve(claim, actor=world.board, request=stale(world.board))
    with pytest.raises(reimbursements.ReimbursementError, match="waiting for your decision"):
        reimbursements.decline(claim, note="No.", actor=world.board, request=stale(world.board))
    assert used == []


def test_the_only_board_member_can_merge_their_own_household(alone_on_the_board):
    """The merge pages left the button out while the check was old."""
    from community import merges
    from community.models import Ownership
    from community.tests.factories import PersonFactory

    world = alone_on_the_board
    dup, keeper = PersonFactory(display_name="Riley One"), PersonFactory(display_name="Riley Two")
    with system_access("t"):
        Ownership.objects.create(lot=world.lot, person=keeper, start_date=days_ago(30))
    client = Client()
    _sign_in(client, world.board, age=3600)
    page = f"{reverse('person_merge_confirm', args=[dup.pk])}?into={keeper.pk}"
    assert 'data-testid="merge-refusal"' not in client.get(page).content.decode()
    with pytest.raises(merges.MergeError, match=r"(?i)confirm it's you"):
        merges.start(dup, keeper, actor=world.board, request=stale(world.board))
    make_member(board=True)
    assert 'data-testid="merge-refusal"' in client.get(page).content.decode()


@pytest.mark.parametrize("asker", ["co-owner", "board"])
def test_an_account_change_offers_the_only_board_member_the_check(asker):
    """On their own home, the page said to confirm it's them with nothing to press; having
    asked for it, they were told another board member must decide it."""
    from community import services
    from community.models import AccountChangeRequest
    from community.tests.test_account_change_owners import _add_owner

    lot = LotFactory()
    board = make_member(board=True, lots=[lot] if asker == "co-owner" else [])
    change = _add_owner({"lot": lot, "owner": make_member(lots=[lot])})
    with system_access("t"):
        if asker == "board":
            AccountChangeRequest.objects.filter(pk=change.pk).update(requested_by=board)
        change.refresh_from_db()
    client, page = Client(), reverse("lot_detail", args=[lot.pk])
    _sign_in(client, board, age=3600)
    action, fields = asked._form(client.get(page).content.decode(), "Decline")
    assert action == reverse("account_change_decide", args=[change.pk, "decline"])
    from core.tests.test_fresh_resume import _resume_url

    _resume_url(client.post(action, fields, HTTP_REFERER=f"http://testserver{page}"))
    with system_access("t"):
        change.refresh_from_db()
    assert change.state == "pending"
    with pytest.raises(services.CommunityError, match=r"(?i)confirm it's you"):
        services.decide_account_change(change, approve=False, actor=board, request=stale(board))
    with sole_board.serving(now := fresh(board)):  # as the middleware does
        services.decide_account_change(change, approve=False, actor=board, request=now)
    with pytest.raises(services.CommunityError, match="already been decided"):
        services.decide_account_change(change, approve=False, actor=board, request=stale(board))


# --- A closed project ---------------------------------------------------------------------------


def test_a_closed_project_offers_no_decision_on_a_change_order(request, two_people):  # noqa: F811
    """#556 SIR-1008: pressing was refused."""
    from operations.models import CapitalProject

    _starter, page, words, _done = asked._change_order(request.getfixturevalue)
    client = Client()
    other = make_member(board=True)
    _sign_in(client, other, age=0)
    assert asked._form(client.get(page).content.decode(), words) is not None
    CapitalProject.objects.update(state="closed")
    html = client.get(page).content.decode()
    assert asked._form(html, words) is None and asked._form(html, "Decline") is None


# --- Read at one moment ------------------------------------------------------------------------


def test_the_lock_check_reads_the_keys_once(monkeypatch):
    """#553: keys saved while it ran could mix two storages."""
    from core import credentials, offsite

    states = [credentials.State(), credentials.State()]
    used = []
    monkeypatch.setattr(credentials, "snapshot", lambda: states[0])
    monkeypatch.setattr(offsite, "lock_place", lambda: used.append(credentials.state()) or "p")

    def probe():
        used.append(credentials.state())
        return True

    monkeypatch.setattr(offsite, "lock_probe", probe)
    monkeypatch.setattr(offsite, "record_lock_check", lambda *a: used.append(credentials.state()))
    call_command("check_offsite_lock")
    assert len(used) == 3 and all(s is states[0] for s in used)
    assert credentials._frozen.get() is None


def test_the_first_forecast_makes_its_settings_before_its_snapshot(monkeypatch):
    """#553: two people opening the very first one together could fail."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from ledger import cashflow

    made = []
    real = cashflow._build

    def build(*args):
        with CaptureQueriesContext(connection) as seen:
            out = real(*args)
        made.extend(q["sql"] for q in seen if q["sql"].startswith("INSERT"))
        return out

    monkeypatch.setattr(cashflow, "_build", build)
    assert cashflow.build().rows
    assert made == []
