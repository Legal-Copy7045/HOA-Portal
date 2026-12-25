"""Reserve and operating investments (0.54.0, owner-approved): holdings with
an append-only history, postings through the journal that balance, two
people for reserve money, maturity reminders, the reserve balance counting
investments at principal, owners seeing totals only, and never more than
the last four digits of an account."""

from __future__ import annotations

import datetime
from collections import defaultdict
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import features
from core.append_only import AppendOnlyError
from core.policy import SYSTEM
from ledger import investments as inv
from ledger import owner_finance, reserve_minimum, reserve_plan
from ledger.books import funds, journal
from ledger.books.models import Fund
from ledger.models import AccountingSetup, BankConnection, BankTransaction
from ledger.models_investments import InvestmentEvent, InvestmentEventKind

pytestmark = pytest.mark.django_db

TODAY = timezone.localdate()
START = TODAY - datetime.timedelta(days=120)
BOUGHT = TODAY - datetime.timedelta(days=60)
RESERVE_RATE = 425  # 4.25%


@pytest.fixture
def w():
    funds.ensure_default_categories()
    board = make_member(board=True)
    board2 = make_member(board=True)
    setup = AccountingSetup.get()
    setup.opening_cash_on = START
    setup.opening_cash_cents = 0
    setup.save()
    op = BankConnection.objects.create(
        provider="file",
        display_name="Operating checking",
        account_last_four="0101",
        created_by=board,
    )
    rs = BankConnection.objects.create(
        provider="file", display_name="Reserve savings", account_last_four="0202", created_by=board
    )
    funds.save_account(
        op, fund=Fund.OPERATING, is_primary=True, opening_balance_cents=1_000_000, actor=SYSTEM
    )
    funds.save_account(rs, fund=Fund.RESERVE, opening_balance_cents=8_000_000, actor=SYSTEM)
    return {"board": board, "board2": board2, "op": op, "rs": rs}


def _line(conn, cents, day, bank_id):
    return BankTransaction.objects.create(
        connection=conn, bank_id=bank_id, posted_on=day, amount_cents=cents, source="csv"
    )


def _buy(w, *, cents=5_000_000, fund=Fund.RESERVE, conn=None, matures=None, line=None, **kw):
    return inv.record_purchase(
        kind=kw.pop("kind", "cd"),
        institution=kw.pop("institution", "Example Bank"),
        last_four=kw.pop("last_four", "1234"),
        fund=fund,
        purchased_on=kw.pop("purchased_on", BOUGHT),
        principal_cents=cents,
        rate_bp=RESERVE_RATE,
        matures_on=matures or TODAY + datetime.timedelta(days=300),
        interest_paid=kw.pop("interest_paid", "maturity"),
        connection=conn or w["rs"],
        line=line,
        actor=kw.pop("actor", w["board"]),
        **kw,
    )


def _net(start=START, end=TODAY):
    """Net debit by (fund, account), and the journal's total debits/credits."""
    lines = journal.with_interfund(journal.journal(start + datetime.timedelta(days=1), end))
    net = defaultdict(int)
    for x in lines:
        net[(x.fund, x.account)] += x.debit - x.credit
    return net, sum(x.debit for x in lines), sum(x.credit for x in lines), lines


def _assert_each_fund_balances(lines):
    by_fund = defaultdict(int)
    for x in lines:
        by_fund[x.fund] += x.debit - x.credit
    assert all(v == 0 for v in by_fund.values()), dict(by_fund)


# --- Two people for reserve money ---------------------------------------------------------


def test_reserve_purchase_waits_for_a_second_board_member(w):
    holding = _buy(w)
    assert inv.status(holding) == inv.AWAITING
    assert not InvestmentEvent.objects.exists()  # nothing posted yet
    assert inv.totals()[Fund.RESERVE] == 0
    with pytest.raises(inv.InvestmentError, match="Another board member"):
        inv.decide_purchase(holding, approve=True, actor=w["board"])
    inv.decide_purchase(holding, approve=True, actor=w["board2"])
    assert inv.status(holding) == inv.ACTIVE
    assert inv.totals()[Fund.RESERVE] == 5_000_000
    with pytest.raises(inv.InvestmentError, match="already decided"):
        inv.decide_purchase(holding, approve=False, note="late", actor=w["board2"])
    assert AuditEvent.objects.filter(action="investments.purchase_approved").exists()


def test_a_declined_purchase_posts_nothing(w):
    holding = _buy(w)
    with pytest.raises(inv.InvestmentError, match="why"):
        inv.decide_purchase(holding, approve=False, actor=w["board2"])
    inv.decide_purchase(holding, approve=False, note="Rate too low", actor=w["board2"])
    assert inv.status(holding) == inv.DECLINED
    assert not InvestmentEvent.objects.exists()


def test_the_recorder_may_withdraw_their_own_purchase(w):
    """The page has always offered it; only an approval needs somebody else."""
    holding = _buy(w)
    inv.decide_purchase(holding, approve=False, note="Wrong amount", actor=w["board"])
    assert inv.status(holding) == inv.DECLINED
    assert not InvestmentEvent.objects.exists()


def test_reserve_purchases_are_an_always_two_floor():

    assert (
        __import__("core.approval_rules")
        .approval_rules.REGISTRY["ledger.investment"]
        .was_always_two
    )
    assert inv.needs_second(Fund.RESERVE, 1)


def test_setup_mode_lets_the_recorder_approve_alone_with_a_fresh_check(w, rf, monkeypatch):
    from core.models import SoloApproval

    holding = _buy(w)
    from core import approval_rules

    monkeypatch.setattr(approval_rules, "_setup_alone", lambda actor, request, **k: True)
    inv.decide_purchase(holding, approve=True, actor=w["board"], request=rf.get("/"))
    assert inv.status(holding) == inv.ACTIVE
    assert SoloApproval.objects.filter(action="investments.approve").exists()


def test_small_operating_purchase_posts_at_once_and_large_waits(w):
    small = _buy(w, cents=50_000, fund=Fund.OPERATING, conn=w["op"], kind="money_market")
    assert inv.status(small) == inv.ACTIVE
    large = _buy(w, cents=5_000_000, fund=Fund.OPERATING, conn=w["op"])
    assert inv.status(large) == inv.AWAITING


def test_only_the_board_records_and_approves(w):
    manager = make_member(roles=[Role.MANAGER])
    owner = make_member(lots=[LotFactory()])
    from django.core.exceptions import PermissionDenied

    for who in (manager, owner):
        with pytest.raises(PermissionDenied):
            _buy(w, actor=who)
    holding = _buy(w)
    with pytest.raises(PermissionDenied):
        inv.decide_purchase(holding, approve=True, actor=manager)


# --- Postings balance -----------------------------------------------------------------------


def test_purchase_interest_redemption_and_rollover_postings_balance(w):
    holding = _buy(w)
    inv.decide_purchase(holding, approve=True, actor=w["board2"])
    reserve_cash = funds.cash_account_of(w["rs"].pk)[0]
    asset = inv.ASSET_ACCOUNTS[Fund.RESERVE]
    net, dr, cr, lines = _net()
    assert dr == cr
    assert net[(Fund.RESERVE, asset)] == 5_000_000
    assert net[(Fund.RESERVE, reserve_cash)] == -5_000_000  # the journal after the opening

    day = BOUGHT + datetime.timedelta(days=30)
    inv.record_interest(holding, on=day, cents=17_500, reinvested=False, actor=w["board"])
    inv.record_interest(holding, on=day, cents=2_500, reinvested=True, actor=w["board"])
    assert inv.principal_now(holding) == 5_002_500
    net, dr, cr, lines = _net()
    assert dr == cr
    _assert_each_fund_balances(lines)
    assert net[(Fund.RESERVE, "4500 Interest income")] == -20_000
    assert net[(Fund.RESERVE, asset)] == 5_002_500

    day2 = BOUGHT + datetime.timedelta(days=40)
    inv.record_redemption(
        holding, on=day2, principal_cents=1_000_000, interest_cents=3_000, actor=w["board"]
    )
    assert inv.principal_now(holding) == 4_002_500
    new = inv.record_rollover(
        holding,
        on=day2 + datetime.timedelta(days=1),
        interest_cents=10_000,
        rate_bp=400,
        matures_on=TODAY + datetime.timedelta(days=400),
        actor=w["board"],
    )
    assert new.rolled_from_id == holding.pk
    assert inv.status(holding) == inv.ROLLED
    assert inv.principal_now(holding) == 0
    assert inv.principal_now(new) == 4_012_500
    assert inv.status(new) == inv.ACTIVE
    net, dr, cr, lines = _net()
    assert dr == cr
    _assert_each_fund_balances(lines)
    assert net[(Fund.RESERVE, asset)] == 4_012_500 == inv.totals()[Fund.RESERVE]
    assert net[(Fund.RESERVE, "4500 Interest income")] == -(20_000 + 3_000 + 10_000)
    assert net[(Fund.RESERVE, reserve_cash)] == -5_000_000 + 17_500 + 1_003_000


def test_reserve_bought_from_the_operating_account_gets_interfund_lines(w):
    holding = _buy(w, conn=w["op"])
    inv.decide_purchase(holding, approve=True, actor=w["board2"])
    net, dr, cr, lines = _net()
    assert dr == cr
    _assert_each_fund_balances(lines)
    # The reserve owes operating for the cash it used (finance review F1).
    assert net[(Fund.RESERVE, funds.DUE_TO_OPERATING_ACCOUNT)] == -5_000_000
    assert net[(Fund.OPERATING, funds.DUE_FROM_RESERVE_ACCOUNT)] == 5_000_000


def test_investment_accounts_are_in_the_chart(w):
    from ledger import chart

    holding = _buy(w)
    inv.decide_purchase(holding, approve=True, actor=w["board2"])
    account = chart.resolve("1500 Reserve investments")
    assert account is not None and account.kind == "asset" and account.fund == Fund.RESERVE


def test_records_are_append_only_and_reversals_balance(w):
    holding = _buy(w)
    inv.decide_purchase(holding, approve=True, actor=w["board2"])
    event = InvestmentEvent.objects.get()
    with pytest.raises(AppendOnlyError):
        event.save()
    with pytest.raises(AppendOnlyError):
        holding.delete()
    day = BOUGHT + datetime.timedelta(days=5)
    interest = inv.record_interest(holding, on=day, cents=1_000, reinvested=False, actor=w["board"])
    assert not inv.reversible(event)  # a purchase with something recorded after it
    inv.reverse_event(interest, reason="Typed twice", actor=w["board"])
    inv.reverse_event(event, reason="Bought by mistake", actor=w["board"])
    assert inv.status(holding) == inv.REVERSED
    net, dr, cr, _lines = _net()
    assert dr == cr
    assert net[(Fund.RESERVE, inv.ASSET_ACCOUNTS[Fund.RESERVE])] == 0
    assert inv.totals()[Fund.RESERVE] == 0


def test_a_redemption_cannot_exceed_the_principal(w):
    holding = _buy(w)
    inv.decide_purchase(holding, approve=True, actor=w["board2"])
    with pytest.raises(inv.InvestmentError, match="Only"):
        inv.record_redemption(holding, on=TODAY, principal_cents=6_000_000, actor=w["board"])


# --- Bank lines and the reconciliation --------------------------------------------------------


def test_linked_bank_lines_are_handled_and_the_account_reconciles(w):
    from ledger.books.coding import unhandled_lines

    out = _line(w["rs"], -5_000_000, BOUGHT, "cd-out")
    holding = _buy(w, line=out)
    assert out in unhandled_lines()  # not handled until approved
    inv.decide_purchase(holding, approve=True, actor=w["board2"])
    assert out not in unhandled_lines()
    day = BOUGHT + datetime.timedelta(days=30)
    interest = inv.record_interest(
        holding, on=day, cents=17_500, reinvested=False, actor=w["board"]
    )
    paid = _line(w["rs"], 17_500, day, "cd-int")
    with pytest.raises(inv.InvestmentError, match="not"):
        inv.link_line(interest, _line(w["rs"], 17_400, day, "other"), actor=w["board"])
    inv.link_line(interest, paid, actor=w["board"])
    with pytest.raises(inv.InvestmentError, match="already"):
        inv.link_line(interest, paid, actor=w["board"])
    from ledger.models import BankBalance

    BankBalance.objects.create(
        connection=w["rs"], as_of=TODAY, balance_cents=8_000_000 - 5_000_000 + 17_500, source="ofx"
    )
    setup = funds.setup_for(w["rs"].pk)
    rec = journal.reconcile_account(setup, TODAY)
    assert rec.book_cents == 8_000_000 - 5_000_000 + 17_500
    assert rec.outstanding == []
    assert rec.difference == 0
    # Reversing the interest frees its bank line again.
    inv.reverse_event(interest, reason="Wrong holding", actor=w["board"])
    assert paid in unhandled_lines()


@pytest.mark.parametrize("then", ["linked today", "linked that day", "coded today"])
def test_a_month_keeps_its_cleared_entry_when_the_bank_line_goes_to_another(w, then):
    """#527: the wrong entry was reversed and its bank line used again in a
    later month; the month before still reconciles, seen from its own end."""
    from ledger.books import coding, workbench

    holding = _buy(w)
    inv.decide_purchase(holding, approve=True, actor=w["board2"])
    month_end = TODAY.replace(day=1) - datetime.timedelta(days=1)
    day = month_end - datetime.timedelta(days=5)
    line = _line(w["rs"], 17_500, day, "cd-int")
    wrong = inv.record_interest(
        holding, on=day, cents=17_500, reinvested=False, line=line, actor=w["board"]
    )
    from ledger.models import BankBalance

    BankBalance.objects.create(
        connection=w["rs"], as_of=month_end, balance_cents=8_000_000 + 17_500, source="ofx"
    )
    setup = funds.setup_for(w["rs"].pk)
    key = f"{month_end:%Y-%m}"
    before = workbench.build(setup, key)
    # The month is closed: the reversal is dated today.
    with mock.patch("ledger.books.periods.open_date", side_effect=lambda on: TODAY):
        inv.reverse_event(wrong, reason="Wrong holding", actor=w["board"])
        if then == "coded today":
            coding.code_line(line, funds.active_categories()[0], actor=w["board"])
    if then != "coded today":
        inv.record_interest(
            holding,
            on=day if then == "linked that day" else TODAY,
            cents=17_500,
            reinvested=False,
            line=line,
            actor=w["board"],
        )
    after = workbench.build(setup, key)
    assert after.unexplained == before.unexplained
    if then != "linked that day":
        assert [i.object_id for i in after.rec.outstanding] == [
            i.object_id for i in before.rec.outstanding
        ]
    # Seen from today, with every later entry, it is the same difference.
    assert journal.reconcile_account(setup, month_end).difference == before.rec.difference


def test_a_bank_line_already_coded_cannot_be_linked(w):
    from ledger.books import coding

    out = _line(w["rs"], -5_000_000, BOUGHT, "cd-out")
    coding.code_line(out, funds.active_categories()[0], actor=w["board"])
    with pytest.raises(inv.InvestmentError, match="already"):
        _buy(w, line=out)


# --- Reminders and the calendar ---------------------------------------------------------------


def test_maturity_reminders_on_my_items_and_the_board_agenda(w):
    from core.my_items import items_for
    from governance import govcal

    soon = _buy(w, matures=TODAY + datetime.timedelta(days=30))
    later = _buy(w, matures=TODAY + datetime.timedelta(days=200), institution="Other Bank")
    for h in (soon, later):
        inv.decide_purchase(h, approve=True, actor=w["board2"])
    titles = [i.title for i in items_for(w["board"])]
    assert "CD at Example Bank ··1234 matures in 30 days" in titles
    assert not any("Other Bank" in t for t in titles)
    due = govcal.TOPICS["investment_maturities"].due(TODAY)
    assert {d.due_on for d in due} == {soon.matures_on, later.matures_on}
    assert govcal.lead_days("investment_maturities") == 30


def test_a_waiting_purchase_is_on_the_other_board_members_items(w):
    from core.my_items import items_for

    _buy(w)
    assert any("Approve or decline buying" in i.title for i in items_for(w["board2"]))
    assert not any("Approve or decline buying" in i.title for i in items_for(w["board"]))


# --- The reserve balance includes investments ---------------------------------------------------


def test_reserve_balance_counts_investments_at_principal(w):
    before = reserve_plan.plan_balance()
    assert before.source == "books" and before.cents == 8_000_000
    holding = _buy(w)
    inv.decide_purchase(holding, approve=True, actor=w["board2"])
    after = reserve_plan.plan_balance()
    assert after.cents == 8_000_000 and after.investments_cents == 5_000_000
    assert reserve_minimum.balance()[0] == 8_000_000
    f = owner_finance.fund_balances()
    assert f.reserve == 8_000_000 and f.reserve_investments == 5_000_000


# --- Who sees what ------------------------------------------------------------------------------


def test_owners_see_totals_only(client, w):
    holding = _buy(w)
    inv.decide_purchase(holding, approve=True, actor=w["board2"])
    features.set_feature("owner_finance_dashboard", True, actor=SYSTEM)
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    page = client.get(reverse("owner_budget")).content.decode()
    assert "Includes $50,000.00 invested" in page
    assert "Example Bank" not in page and "1234" not in page
    for url in (reverse("investments"), reverse("investment_detail", args=[holding.pk])):
        assert client.get(url).status_code == 403
        assert client.post(url, {"action": "approve"}).status_code == 403


def test_board_pages_and_manager_reads_only(client, w):
    holding = _buy(w)
    client.force_login(w["board2"])
    page = client.get(reverse("investments")).content.decode()
    assert "Waiting for approval" in page and "··1234" in page
    r = client.post(reverse("investment_detail", args=[holding.pk]), {"action": "approve"})
    assert r.status_code == 302 and inv.status(holding) == inv.ACTIVE
    detail = client.get(reverse("investment_detail", args=[holding.pk])).content.decode()
    assert "<h1>CD at Example Bank ··1234</h1>" in detail
    overview = client.get(reverse("finance_overview")).content.decode()
    assert 'data-testid="investment-tile"' in overview and "$50,000.00" in overview
    manager = make_member(roles=[Role.MANAGER])
    client.force_login(manager)
    assert client.get(reverse("investments")).status_code == 200
    assert client.post(reverse("investments"), {"kind": "cd"}).status_code == 403
    r = client.post(
        reverse("investment_detail", args=[holding.pk]), {"action": "interest", "amount": "1"}
    )
    assert r.status_code == 403


def test_the_purchase_form_records_through_the_page(client, w):
    client.force_login(w["board"])
    r = client.post(
        reverse("investments"),
        {
            "kind": "treasury",
            "institution": "Example Treasury Direct",
            "last_four": "9876",
            "fund": "reserve",
            "principal": "25,000.00",
            "rate": "4.5",
            "purchased_on": BOUGHT.isoformat(),
            "matures_on": (TODAY + datetime.timedelta(days=180)).isoformat(),
            "interest_paid": "maturity",
            "connection": str(w["rs"].pk),
        },
    )
    assert r.status_code == 302
    from ledger.models_investments import Investment

    h = Investment.objects.get()
    assert h.principal_cents == 2_500_000 and h.rate_bp == 450 and h.last_four == "9876"


@pytest.mark.parametrize(
    "field,value",
    [
        ("last_four", "12345"),
        ("last_four", "12ab"),
        ("institution", "Example Bank 123456789"),
    ],
)
def test_no_account_numbers_beyond_the_last_four(w, field, value):
    with pytest.raises(inv.InvestmentError):
        _buy(w, **{field: value})


def test_the_database_refuses_more_than_four_digits(w):
    from django.db import IntegrityError, transaction

    from ledger.models_investments import Investment

    with pytest.raises(IntegrityError), transaction.atomic():
        Investment.objects.create(
            kind="cd",
            institution="Example Bank",
            last_four="12a4",
            fund="reserve",
            purchased_on=BOUGHT,
            principal_cents=1,
            rate_bp=1,
            interest_paid="maturity",
        )


def test_events_that_do_not_balance_are_refused_by_the_database(w):
    from django.db import IntegrityError, transaction

    holding = _buy(w)
    with pytest.raises(IntegrityError), transaction.atomic():
        InvestmentEvent.objects.create(
            investment=holding,
            kind=InvestmentEventKind.INTEREST,
            posted_on=TODAY,
            principal_cents=0,
            interest_cents=100,
            cash_cents=0,
            fund="reserve",
            asset_account="1500 Reserve investments",
        )


def test_audit_carries_no_institution_or_digits(w):
    holding = _buy(w)
    inv.decide_purchase(holding, approve=True, actor=w["board2"])
    for e in AuditEvent.objects.filter(action__startswith="investments."):
        text = str(e.metadata)
        assert "Example" not in text and "1234" not in text


def test_a_reversed_rollover_can_be_recorded_again(w):
    # BUG-007 (0.55.0 full check): after a mistaken rollover was reversed the
    # holding could never be rolled over again.
    holding = _buy(w)
    inv.decide_purchase(holding, approve=True, actor=w["board2"])
    day = BOUGHT + datetime.timedelta(days=10)
    kwargs = {
        "interest_cents": 10_000,
        "rate_bp": 400,
        "matures_on": TODAY + datetime.timedelta(days=400),
        "actor": w["board"],
    }
    inv.record_rollover(holding, on=day, **kwargs)
    event = InvestmentEvent.objects.filter(
        investment=holding, kind=InvestmentEventKind.ROLLOVER
    ).get()
    inv.reverse_event(event, reason="Wrong rate", actor=w["board"])
    second = inv.record_rollover(holding, on=day, **kwargs)
    assert second.rolled_from_id == holding.pk
    with pytest.raises(inv.InvestmentError):  # rolled over (no longer held)
        inv.record_rollover(holding, on=day, **kwargs)


def test_an_operating_purchase_over_the_amount_follows_the_setting_beside_it(w, monkeypatch):
    """CodeRabbit sweep (ledger-money-2): with "Who approves" at one board
    member and the setting over the amount at another, the recorder of an
    operating purchase above the amount cannot approve it alone."""
    from core import approval_rules as ar

    real_value = ar.value

    def value(key, setting):
        if key == inv.RULE and setting == ar.APPROVERS:
            return ar.ONE
        if key == inv.RULE and setting == ar.APPROVERS_OVER:
            return ar.OTHER
        return real_value(key, setting)

    monkeypatch.setattr(ar, "value", value)
    monkeypatch.setattr(ar, "threshold", lambda key: 10_000 if key == inv.RULE else None)
    bought = _buy(w, cents=500_000, fund=Fund.OPERATING, conn=w["op"])
    assert inv.needs_second(Fund.OPERATING, 500_000)
    asked = []
    refusal = ar.refusal

    def spy(key, words, **kwargs):
        asked.append(kwargs)
        return refusal(key, words, **kwargs)

    monkeypatch.setattr(ar, "refusal", spy)
    with pytest.raises(inv.InvestmentError, match="Another board member must approve"):
        inv.decide_purchase(bought, approve=True, actor=w["board"])
    # The refusal is worded for the amount, never "complete it alone" (stand-in SIR-957).
    assert asked[0]["amount_cents"] == 500_000
    inv.decide_purchase(bought, approve=True, actor=w["board2"])


def test_a_purchase_one_member_may_finish_waits_without_the_check(client, w):
    """0.179.1 review SEC-001: it was posted at once, unrecorded, whatever the check's age."""
    from core import approval_rules as ar
    from core.models import ApprovalRuleUse
    from core.tests.test_sole_board import fresh, stale

    ar._record(inv.RULE, ar.APPROVERS, ar.ONE, actor=None, how="test")
    ar.forget()
    waits = _buy(w, request=stale(w["board"]))
    assert inv.status(waits) == inv.AWAITING and not inv.totals()[Fund.RESERVE]
    client.force_login(w["board"])
    page = client.get(reverse("investment_detail", args=[waits.pk])).content.decode()
    assert "until you approve it here" in page  # not "another member must" (SIR-602)
    with pytest.raises(inv.InvestmentError):
        inv.decide_purchase(waits, approve=True, actor=w["board"], request=stale(w["board"]))
    inv.decide_purchase(waits, approve=True, actor=w["board"], request=fresh(w["board"]))
    done = ApprovalRuleUse.objects.filter(key=inv.RULE)
    before = done.count()
    posted = _buy(w, last_four="9876", request=fresh(w["board"]))
    assert inv.status(posted) != inv.AWAITING and done.count() == before + 1
    # Below the amount that asks for an approval nothing changes.
    small = _buy(w, cents=100, fund=Fund.OPERATING, conn=w["op"], request=stale(w["board"]))
    assert inv.status(small) != inv.AWAITING and done.count() == before + 1


# --- CodeRabbit sweep, part 7 ----------------------------------------------------------------


def _day(n):
    return BOUGHT + datetime.timedelta(days=n)


def test_two_waiting_purchases_never_use_one_bank_line(w):
    out = _line(w["rs"], -5_000_000, BOUGHT, "cd-out")
    first, second = _buy(w, line=out), _buy(w, line=out, last_four="9876")
    inv.decide_purchase(first, approve=True, actor=w["board2"])
    with pytest.raises(inv.InvestmentError, match="already"):
        inv.decide_purchase(second, approve=True, actor=w["board2"])
    assert inv.status(second) == inv.AWAITING  # nothing half done: decline it instead
    assert inv.totals()[Fund.RESERVE] == 5_000_000


def test_principal_taken_out_was_held_on_that_day(w):
    holding = _buy(w)
    inv.decide_purchase(holding, approve=True, actor=w["board2"])
    inv.record_interest(holding, on=_day(20), cents=1_000, reinvested=True, actor=w["board"])
    with pytest.raises(inv.InvestmentError, match="was held on"):
        inv.record_redemption(holding, on=_day(10), actor=w["board"])
    with pytest.raises(inv.InvestmentError, match="was held on"):
        inv.record_rollover(
            holding,
            on=_day(10),
            rate_bp=400,
            matures_on=TODAY + datetime.timedelta(days=30),
            actor=w["board"],
        )
    # A part that was there all along may be dated back, and then no more than is left.
    inv.record_redemption(holding, on=_day(10), principal_cents=4_999_000, actor=w["board"])
    with pytest.raises(inv.InvestmentError, match="was held on"):
        inv.record_redemption(holding, on=_day(10), principal_cents=1_500, actor=w["board"])
    inv.record_redemption(holding, on=_day(20), actor=w["board"])
    assert inv.principal_now(holding) == 0


def test_entries_recorded_out_of_date_order_reverse_from_the_last_recorded(w):
    holding = _buy(w)
    inv.decide_purchase(holding, approve=True, actor=w["board2"])
    later = inv.record_interest(holding, on=_day(20), cents=200, reinvested=False, actor=w["board"])
    dated_back = inv.record_interest(
        holding, on=_day(10), cents=100, reinvested=False, actor=w["board"]
    )
    assert not inv.reversible(later) and inv.reversible(dated_back)
    inv.reverse_event(dated_back, reason="Wrong day", actor=w["board"])
    inv.reverse_event(later, reason="Wrong day", actor=w["board"])
    assert inv.reversible(InvestmentEvent.objects.get(kind=InvestmentEventKind.PURCHASE))


def test_a_reversed_entrys_bank_line_goes_to_the_corrected_entry(w):
    holding = _buy(w)
    inv.decide_purchase(holding, approve=True, actor=w["board2"])
    paid = _line(w["rs"], 17_500, _day(30), "cd-int")
    wrong = inv.record_interest(
        holding, on=_day(29), cents=17_500, reinvested=False, line=paid, actor=w["board"]
    )
    inv.reverse_event(wrong, reason="Wrong date", actor=w["board"])
    right = inv.record_interest(
        holding, on=_day(30), cents=17_500, reinvested=False, line=paid, actor=w["board"]
    )
    assert right.bank_link.transaction_id == wrong.bank_link.transaction_id == paid.pk
    # Still one standing entry per line.
    with pytest.raises(inv.InvestmentError, match="already"):
        inv.record_interest(
            holding, on=_day(30), cents=17_500, reinvested=False, line=paid, actor=w["board"]
        )


def test_a_closed_month_still_reconciles_after_a_later_reversal(w):
    from ledger.books import periods

    holding = _buy(w)
    inv.decide_purchase(holding, approve=True, actor=w["board2"])
    day = BOUGHT + datetime.timedelta(days=1)
    paid = _line(w["rs"], 17_500, day, "cd-int")
    event = inv.record_interest(
        holding, on=day, cents=17_500, reinvested=False, line=paid, actor=w["board"]
    )
    month_end = periods.month_bounds(periods.month_key(day))[1]
    periods.close_period(
        kind=periods.PeriodKind.MONTH,
        key=periods.month_key(day),
        summary={},
        how="manual",
        actor=SYSTEM,
    )
    setup = funds.setup_for(w["rs"].pk)

    def outstanding(as_of):
        rec = journal.reconcile_account(setup, as_of)
        return [i.object_id for i in rec.outstanding if i.amount_cents == 17_500], rec.book_cents

    before = outstanding(month_end)
    assert before[0] == []
    reversal = inv.reverse_event(event, reason="Another holding's", actor=w["board"])
    assert reversal.posted_on == TODAY
    assert outstanding(month_end) == before
    assert outstanding(TODAY)[0] == []
