"""Area scenarios (B084): bank and payments, the money areas of baseline_b083.

The monthly assessment schedule (D149), the capital contribution on a sale,
the Finance overview and its bank tiles (one money source, D147), the bank
feed (SimpleFIN, statement import, reversal, matching, connections, D148),
owners' bank payments, the payment panel, processing costs, the saved bank,
Stripe differences and the 0.55 finance quick fixes, walked as every persona
they matter to: who may act succeeds with the records, ledger lines (integer
cents), notices and audit rows the feature promises; everyone else is
refused, and another home's data is 404.
"""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db

M = P.MONTHLY_CENTS
TODAY = timezone.localdate
_NOT_BOARD_LOGINS = [k for k in P.LOGINS if k not in P.BOARD and k != "unenrolled"]
_OWNER_SIDE = ["sole_owner", "joint_a", "tenant", "authorized", "view_only", "former_owner"]


def _sys(reason="persona area bank"):
    from core.scoping import system_access

    return system_access(reason)


def _refused(status: int) -> bool:
    return status in (403, 404)


def _next_month(day: datetime.date | None = None) -> datetime.date:
    day = (day or TODAY()).replace(day=1)
    return (day + datetime.timedelta(days=32)).replace(day=1)


# ==========================================================================================
# Monthly assessment schedule (dues_schedule_055, D149)
# ==========================================================================================


def _type_dues(client, dollars: str, starts: str = ""):
    data = {
        "key": "dues.monthly_cents",
        "value": dollars,
        "citation": "Board minutes (persona)",
        "confirm": "yes",
    }
    if starts:
        data["starts"] = starts
    return client.post(reverse("community_rule_save"), data)


@pytest.mark.scenario("dues.schedule_typed")
@pytest.mark.parametrize("who", P.BOARD)
def test_a_board_member_types_a_new_monthly_amount_and_it_starts_next_month(
    world, as_, effects, who
):
    from ledger import dues
    from ledger.models import AssessmentRate, RateSource

    today = TODAY()
    response = _type_dues(as_(who), "260.00")
    assert response.status_code == 302, response.content[:800]
    nxt = _next_month()
    assert dues.amount_for(today.year, today.month) == M
    assert dues.amount_with_citation(nxt.year, nxt.month) == (26_000, "Board minutes (persona)")
    rate = AssessmentRate.objects.order_by("-id").first()
    assert rate.source == RateSource.RULE and rate.amount_cents == 26_000
    [event] = effects.audit("ledger.assessment_scheduled")
    assert event.actor_id == world.user(who).pk and event.metadata["amount_cents"] == 26_000
    page = as_(who).get(reverse("community_settings")).content.decode()
    assert 'data-testid="dues-scheduled"' in page and f"{nxt:%B %Y}" in page


@pytest.mark.scenario("dues.schedule_typed", persona="treasurer")
def test_the_board_may_pick_this_month_but_never_a_month_gone_by(world, as_):
    from ledger import dues

    today = TODAY()
    _type_dues(as_("treasurer"), "255.00", starts="this")
    assert dues.amount_for(today.year, today.month) == 25_500
    gone = (today.replace(day=1) - datetime.timedelta(days=1)).replace(day=1)
    with pytest.raises(dues.DuesError):
        dues.schedule_from_rule(
            amount_cents=27_000,
            citation="x",
            effective_month=gone,
            actor=world.user("treasurer"),
        )


@pytest.mark.scenario("dues.schedule_typed")
@pytest.mark.parametrize("who", _NOT_BOARD_LOGINS)
def test_nobody_off_the_board_changes_the_monthly_amount(world, as_, who):
    from ledger.models import AssessmentRate

    before = AssessmentRate.objects.count()
    status = _type_dues(as_(who), "1.00").status_code
    assert _refused(status), f"{who}: {status}"
    assert AssessmentRate.objects.count() == before


def _scheduled_rate(world, cents=26_000):
    from ledger import dues

    return dues.schedule_from_rule(
        amount_cents=cents, citation="Board minutes (persona)", actor=world.user("president")
    )


@pytest.mark.scenario("dues.schedule_cancel")
@pytest.mark.parametrize("who", ["treasurer", "secretary", "director", "president"])
def test_a_board_member_cancels_a_scheduled_change_before_it_starts(world, as_, effects, who):
    from core.append_only import AppendOnlyError
    from ledger import dues
    from ledger.models import AssessmentRateCancel

    rate = _scheduled_rate(world)
    effects.mark()
    response = as_(who).post(
        reverse("dues_schedule_cancel", args=[rate.pk]), {"reason": "Restating (persona)"}
    )
    assert response.status_code == 302
    cancel = AssessmentRateCancel.objects.get(rate=rate)
    assert cancel.cancelled_by_id == world.user(who).pk
    nxt = _next_month()
    assert dues.amount_for(nxt.year, nxt.month) == M
    assert effects.audit("ledger.assessment_schedule_cancelled")
    # Append-only: the cancellation is a new record; neither row changes.
    with pytest.raises(AppendOnlyError):
        rate.save()
    with pytest.raises(AppendOnlyError):
        cancel.delete()
    # Twice is refused.
    with pytest.raises(dues.DuesError):
        dues.cancel(rate, reason="again", actor=world.user(who))


@pytest.mark.scenario("dues.schedule_cancel")
@pytest.mark.parametrize(
    "who", ["manager", "auditor", "sysadmin", "sole_owner", "arc_reviewer", "tenant"]
)
def test_nobody_off_the_board_cancels_a_scheduled_change(world, as_, who):
    from ledger.models import AssessmentRateCancel

    rate = _scheduled_rate(world)
    status = (
        as_(who).post(reverse("dues_schedule_cancel", args=[rate.pk]), {"reason": "x"}).status_code
    )
    assert _refused(status), f"{who}: {status}"
    assert not AssessmentRateCancel.objects.filter(rate=rate).exists()


@pytest.mark.scenario("dues.schedule_cancel", persona="president")
def test_an_unknown_scheduled_change_is_404_and_a_started_one_stays(world, as_):
    from ledger import dues

    rate = _scheduled_rate(world)
    url = reverse("dues_schedule_cancel", args=[rate.pk + 9999])
    assert as_("president").post(url, {"reason": "x"}).status_code == 404
    today = TODAY()
    started = dues.schedule_from_rule(
        amount_cents=25_100,
        citation="x",
        effective_month=today.replace(day=1),
        actor=world.user("treasurer"),
    )
    with pytest.raises(dues.DuesError):
        dues.cancel(started, reason="too late", actor=world.user("president"))


def _budget(world, year):
    from community.models import CommunityProfile
    from ledger import budget_versions as bv
    from ledger import services as ledger
    from operations.models import ExpenseCategory

    profile = CommunityProfile.get()
    profile.fiscal_year_start_month = 1
    profile.save()
    cat = ExpenseCategory.objects.get_or_create(code="5100", defaults={"name": "Grounds"})[0]
    manager = world.user("manager")
    budget = ledger.create_budget(fiscal_year=year, actor=manager)
    ledger.add_line(
        budget,
        kind="income",
        name="Assessments",
        annual_cents=8_400_000,
        income_source="assessments",
        actor=manager,
    )
    ledger.add_line(
        budget, kind="expense", name="Grounds", annual_cents=4_200_000, category=cat, actor=manager
    )
    bv.ensure_balanced(budget, actor=manager)
    return budget


@pytest.mark.scenario("dues.schedule_budget")
@pytest.mark.parametrize("who", ["treasurer", "president"])
def test_adopting_next_years_budget_schedules_its_amount_and_owners_see_it(world, as_, who):
    from ledger import budget_prep, dues
    from ledger import services as ledger
    from ledger.models import AssessmentRate, RateSource

    year = TODAY().year + 1
    budget = _budget(world, year)
    expected = budget_prep.per_home(budget)["monthly_cents"]
    assert expected != M
    page = as_(who).get(reverse("budget_detail", args=[budget.pk])).content.decode()
    assert 'data-testid="dues-preview-budget"' in page and f"January {year}" in page
    ledger.adopt_budget(budget, actor=world.user(who))
    rate = AssessmentRate.objects.get(budget=budget)
    assert rate.source == RateSource.BUDGET
    assert rate.effective_month == datetime.date(year, 1, 1)
    assert dues.amount_for(year, 1) == expected
    values = ledger.budget_notice_values(budget, "adopted")["values"]
    assert values["monthly_amount"].startswith(
        f"${expected // 100:,}.{expected % 100:02d} from January {year}"
    )
    # Each owner's Upcoming charges use each month's amount (own home only).
    rows = ledger.upcoming_charges(0, lot_id=world.lots["sole_owner"].pk)
    assert (datetime.date(year, 1, 1), expected) in [(r.due_on, r.amount_cents) for r in rows]


@pytest.mark.scenario("dues.schedule_budget")
@pytest.mark.parametrize("who", ["manager", "auditor", "sole_owner"])
def test_only_the_board_adopts_the_budget_that_schedules_dues(world, who):
    from django.core.exceptions import PermissionDenied

    from ledger import services as ledger
    from ledger.models import AssessmentRate

    budget = _budget(world, TODAY().year + 1)
    with pytest.raises((PermissionDenied, Exception)):
        ledger.adopt_budget(budget, actor=world.user(who))
    assert not AssessmentRate.objects.filter(budget=budget).exists()


@pytest.mark.scenario("dues.upcoming_installments")
@pytest.mark.parametrize("who", ["sole_owner", "tenant", "joint_a", "two_lots"])
def test_upcoming_charges_list_special_installments_on_ones_own_home(world, as_, who):
    from ledger import special_assessments as sa

    today = TODAY()
    sa.levy(
        title="Pond dredging (persona)",
        purpose="Dredge the pond",
        total_cents=21 * 4_000,
        due_dates=[today + datetime.timedelta(days=40)],
        resolution_ref="Resolution (persona)",
        actor=world.user("president"),
    )
    page = as_(who).get(reverse("my_account")).content.decode()
    if who == "tenant":
        # A tenant sees no account at all.
        assert "Pond dredging" not in page
    else:
        assert "Pond dredging (persona)" in page, who


# ==========================================================================================
# Capital contribution on a sale (capital_contribution_055)
# ==========================================================================================


def _cc_rule(cents="50000"):
    from community import services as community
    from core.policy import SYSTEM

    community.set_rule(
        key="resale.capital_contribution_cents",
        value=cents,
        citation="Declaration 8.12 (persona)",
        actor=SYSTEM,
    )


def _active_account(lot):
    from community.models import Account

    with _sys():
        return Account.objects.active().get(lot=lot)


def _sell(world, lot_name, *, actor=None, buyer_key=None, **contribution):
    from community import services as community
    from community.models import Person

    lot = world.lots[lot_name]
    old = _active_account(lot)
    buyer = (
        world[buyer_key].person
        if buyer_key
        else Person.objects.create(
            display_name="Buyer (persona, fictional)", email="buyer.new@persona.example.com"
        )
    )
    with mock.patch("community.tasks.notify_board.defer"):
        community.transfer_lot(
            lot,
            new_owners=[buyer],
            transfer_date=TODAY() - datetime.timedelta(days=1),
            contribution=contribution or None,
            actor=actor or world.user("president"),
        )
    return old, _active_account(lot)


def _contribution(account):
    from ledger.models import CapitalContribution

    with _sys():
        return CapitalContribution.objects.get(account=account)


def _entries(account):
    from ledger.models import LedgerEntry

    with _sys():
        return list(LedgerEntry.objects.filter(account=account).order_by("id"))


@pytest.mark.scenario("capital_contribution.charge", persona="president")
def test_the_buyer_is_charged_the_contribution_and_the_seller_is_not(world, as_, effects):
    from ledger import capital_contribution as cc
    from ledger.models import EntryKind

    _cc_rule()
    old, new = _sell(world, "sole_owner", actor=world.user("president"))
    [charge] = _entries(new)
    assert charge.kind == EntryKind.CAPITAL_CONTRIBUTION and charge.amount_cents == 50_000
    assert isinstance(charge.amount_cents, int)
    assert "reserve fund" in charge.description and "8.12" in charge.description
    assert not [e for e in _entries(old) if e.kind == EntryKind.CAPITAL_CONTRIBUTION]
    assert cc.status(_contribution(new)) == "charged"
    [event] = effects.audit("capital_contribution.recorded")
    assert event.metadata == {
        "lot_id": world.lots["sole_owner"].pk,
        "method": "charge",
        "amount_cents": 50_000,
        "fund": "reserve",
    }
    # The seller (sold yesterday) never sees it.
    page = as_("sole_owner").get(reverse("my_history")).content.decode()
    assert "Capital contribution" not in page


@pytest.mark.scenario("capital_contribution.charge", persona="treasurer")
def test_collected_at_closing_needs_a_check_number_never_a_bank_account_number(world):
    from community.services import CommunityError
    from ledger import capital_contribution as cc
    from ledger import services as ledger
    from ledger.models import CapitalContribution

    _cc_rule()
    with pytest.raises(CommunityError):
        _sell(world, "paper_owner", method="closing", check_reference="021000021123456789")
    with _sys():
        assert not CapitalContribution.objects.exists()
    _old, new = _sell(world, "paper_owner", method="closing", check_reference="40211")
    _charge, payment = _entries(new)
    assert payment.amount_cents == -50_000 and payment.reference == "40211"
    with _sys():
        assert ledger.balance(world.lots["paper_owner"].pk, account=new.pk) == 0
    assert cc.status(_contribution(new)) == "paid_at_closing"


def _exempt(world, lot_name="sole_owner", **kw):
    _cc_rule()
    return _sell(
        world,
        lot_name,
        method="exempt",
        exemption="spouse",
        exemption_reason="Deed to the owner's spouse (persona)",
        **kw,
    )


@pytest.mark.scenario("capital_contribution.exemption")
@pytest.mark.parametrize("who", ["treasurer", "secretary", "director"])
def test_a_second_board_member_approves_an_exemption(world, as_, effects, who):
    from core.my_items import items_for
    from ledger import capital_contribution as cc

    _old, new = _exempt(world, actor=world.user("president"))
    c = _contribution(new)
    assert _entries(new) == [] and cc.status(c) == "awaiting"
    assert any("Capital contribution exemption" in i.title for i in items_for(world.user(who)))
    assert not any(
        "Capital contribution exemption" in i.title for i in items_for(world.user("president"))
    )
    # The board member who recorded the transfer cannot decide.
    with pytest.raises(cc.ContributionError):
        cc.decide(c, approve=True, actor=world.user("president"))
    url = reverse("capital_contribution_detail", args=[c.pk])
    assert "Approve exemption" in as_(who).get(url).content.decode()
    response = as_(who).post(
        reverse("capital_contribution_decide", args=[c.pk]),
        {"decision": "approve", "note": "Spouse per deed"},
    )
    assert response.status_code == 302
    assert cc.status(c) == "exempt" and _entries(new) == []
    [event] = effects.audit("capital_contribution.exemption_decided")
    assert event.metadata["approved"] is True and event.actor_id == world.user(who).pk


@pytest.mark.scenario("capital_contribution.exemption", persona="secretary")
def test_a_declined_exemption_charges_the_buyer_and_the_records_stay(world):
    from core.append_only import AppendOnlyError
    from ledger import capital_contribution as cc
    from ledger.models import CapitalContributionDecision

    _old, new = _exempt(world)
    c = _contribution(new)
    with pytest.raises(cc.ContributionError):
        cc.decide(c, approve=False, actor=world.user("secretary"))  # a reason is needed
    cc.decide(c, approve=False, note="Not a spouse", actor=world.user("secretary"))
    assert cc.status(c) == "charged_after_decline"
    [charge] = _entries(new)
    assert charge.amount_cents == 50_000
    with pytest.raises(AppendOnlyError):
        c.save()
    with _sys(), pytest.raises(AppendOnlyError):
        CapitalContributionDecision.objects.get(contribution=c).delete()


@pytest.mark.scenario("capital_contribution.exemption", persona="director")
def test_nobody_decides_on_their_own_sale(world, effects):
    from ledger import capital_contribution as cc

    # The director sells their own home; the buyer is a new person.
    _old, new = _exempt(world, "director")
    c = _contribution(new)
    with pytest.raises(cc.ContributionError):
        cc.decide(c, approve=True, actor=world.user("director"))
    assert cc.status(c) == "awaiting"


@pytest.mark.scenario("capital_contribution.exemption")
@pytest.mark.parametrize("who", ["manager", "auditor", "sysadmin", "sole_owner", "buyer", "tenant"])
def test_off_the_board_nobody_decides_and_owners_reach_no_contribution_page(world, as_, who):
    from ledger import capital_contribution as cc

    _old, new = _exempt(world, "two_lots_1")
    c = _contribution(new)
    detail = as_(who).get(reverse("capital_contribution_detail", args=[c.pk]))
    decide = as_(who).post(
        reverse("capital_contribution_decide", args=[c.pk]), {"decision": "approve"}
    )
    if who in ("manager", "auditor"):
        # Staff read it without the decision buttons; the post is refused.
        assert detail.status_code == 200
        assert "Approve exemption" not in detail.content.decode()
    else:
        assert _refused(detail.status_code), f"{who}: {detail.status_code}"
    assert _refused(decide.status_code), f"{who}: {decide.status_code}"
    assert cc.status(c) == "awaiting"


@pytest.mark.scenario("capital_contribution.seller_credit")
@pytest.mark.parametrize("who", ["president", "treasurer", "manager", "credit_owner", "sole_owner"])
def test_the_home_page_names_the_sellers_credit_for_the_board_only(world, as_, who):
    from core import features
    from core.policy import SYSTEM

    features.set_feature("disbursements", True, actor=SYSTEM)
    _cc_rule()
    old, _new = _sell(world, "credit_owner")
    response = as_(who).get(reverse("lot_detail", args=[world.lots["credit_owner"].pk]))
    if who in ("credit_owner", "sole_owner"):
        assert _refused(response.status_code) or "Seller has" not in response.content.decode()
        return
    page = response.content.decode()
    assert response.status_code == 200
    assert 'data-testid="capital-contributions"' in page
    assert f"Seller has ${M / 100:,.2f} credit" in page
    assert f"?kind=refund&amp;account={old.pk}" in page


@pytest.mark.scenario("capital_contribution.charge", persona="president")
@pytest.mark.xfail(
    strict=True,
    reason=(
        "FOUND: a transfer recorded by the system (SYSTEM actor: demo seeding, the persona "
        "world) with a capital contribution rule set crashes: CapitalContribution.recorded_by "
        "is a non-null user, so record_on_transfer raises ValueError; needs a migration "
        "(recorded_by nullable) or a rule that only people record sales"
    ),
)
def test_a_transfer_recorded_by_the_system_records_the_contribution(world):
    from core.policy import SYSTEM

    _cc_rule()
    _old, new = _sell(world, "sole_owner", actor=SYSTEM)
    assert _entries(new)[0].amount_cents == 50_000


# ==========================================================================================
# Finance overview (finance_overview), its bank tiles (bank_position_053) and the one money
# source (one_money_055, D147)
# ==========================================================================================

EXTERNAL_ID = "SF-ACT-PERSONA-0101"  # fictional SimpleFIN account id


def _banks(world, *, feed_cents=None):
    """The association's two bank accounts in the books: operating checking on a
    SimpleFIN feed, reserve savings by statement files (fictional, last four only)."""
    from core import features
    from core.policy import SYSTEM
    from ledger.bankfeeds.models import FeedConnection, SimpleFINAccount
    from ledger.books import funds
    from ledger.books.models import Fund
    from ledger.models import AccountingSetup, BankConnection

    board = world.user("president")
    funds.ensure_default_categories()
    setup = AccountingSetup.get()
    setup.opening_cash_on = TODAY() - datetime.timedelta(days=120)
    setup.opening_cash_cents = 600_000
    setup.save()
    source = FeedConnection.objects.create(
        name="SimpleFIN (persona)", provider="simplefin", credential="simplefin"
    )
    op = BankConnection.objects.create(
        provider="simplefin",
        feed=source,
        display_name="Operating checking",
        account_last_four="0101",
        external_account_id=EXTERNAL_ID,
        created_by=board,
    )
    rs = BankConnection.objects.create(
        provider="file", display_name="Reserve savings", account_last_four="0202", created_by=board
    )
    funds.save_account(
        op, fund=Fund.OPERATING, is_primary=True, opening_balance_cents=100_000, actor=SYSTEM
    )
    funds.save_account(rs, fund=Fund.RESERVE, opening_balance_cents=500_000, actor=SYSTEM)
    features.set_feature("bank_feeds", True, actor=SYSTEM)
    if feed_cents is not None:
        SimpleFINAccount.objects.create(
            feed=source,
            external_id=EXTERNAL_ID,
            name="Checking",
            last_four="0101",
            balance_cents=feed_cents,
            balance_on=TODAY() - datetime.timedelta(days=1),
        )
    return {"op": op, "rs": rs, "feed": source}


_FINANCE_READERS = (*P.BOARD, "manager", "auditor")


@pytest.mark.scenario("finance.overview")
@pytest.mark.parametrize("who", list(dict.fromkeys([*_FINANCE_READERS, *_NOT_BOARD_LOGINS])))
def test_the_finance_overview_is_for_the_board_and_finance_staff_only(world, as_, who):
    response = as_(who).get(reverse("finance_overview"))
    if who not in _FINANCE_READERS:
        assert response.status_code in (302, 403, 404), f"{who}: {response.status_code}"
        return
    assert response.status_code == 200
    labels = {c["label"] for g in response.context["groups"] for c in g["cards"]}
    html = response.content.decode()
    if who in P.BOARD:
        assert "Resale certificates" in labels
    else:
        # Online payments (payments.manage) is the board's.
        assert "Online payments" not in labels
        assert reverse("online_payments") not in html.split("<h1>")[1]
    # No home's address on the overview (association totals only).
    assert world.lots["arrears_owner"].street_address not in html


@pytest.mark.scenario("finance.bank_tiles")
@pytest.mark.parametrize("who", [*_FINANCE_READERS, "sole_owner", "arc_reviewer", "sysadmin"])
def test_bank_tiles_show_the_banks_balance_last_four_only_and_links_by_permission(world, as_, who):
    from ledger import bank_position

    _banks(world, feed_cents=100_000)
    response = as_(who).get(reverse("finance_overview"))
    if who not in _FINANCE_READERS:
        assert response.status_code in (302, 403, 404), f"{who}: {response.status_code}"
        return
    assert response.status_code == 200
    rows = {r["name"]: r for r in response.context["bank"]["accounts"]}
    op, rs = rows["Operating checking"], rows["Reserve savings"]
    assert op["bank"].cents == 100_000 and op["bank"].source == bank_position.FEED
    assert rs["bank"] is None
    html = response.content.decode()
    assert "Operating checking ··0101" in html and "Reserve savings ··0202" in html
    assert EXTERNAL_ID not in html
    assert "No balance from the bank yet" in html
    head = html.split("<h1>")[1]
    if who in P.BOARD:
        assert reverse("bank_connect") in head
    else:
        assert reverse("bank_connect") not in head  # connecting is the board's
    if who == "auditor":
        assert "#import-statement" not in head  # read only
    else:
        assert reverse("bank_feed") + "#import-statement" in head


@pytest.mark.scenario("finance.bank_tiles", persona="treasurer")
def test_a_committed_statement_is_the_reserve_tiles_figure_and_the_page_writes_nothing(world, as_):
    from ledger import bank_position
    from ledger.bankfeeds.models import StatementImport
    from ledger.models import BankBalance

    banks = _banks(world)
    day = TODAY().replace(day=1) - datetime.timedelta(days=1)
    imp = StatementImport.objects.create(
        connection=banks["rs"],
        kind="ofx",
        status="committed",
        period_start=day.replace(day=1),
        period_end=day,
        closing_cents=500_000,
        uploaded_by=world.user("treasurer"),
    )
    BankBalance.objects.create(
        connection=banks["rs"], as_of=day, balance_cents=500_000, source="ofx", statement_import=imp
    )
    before = BankBalance.objects.count()
    response = as_("treasurer").get(reverse("finance_overview"))
    rs = {r["name"]: r for r in response.context["bank"]["accounts"]}["Reserve savings"]
    assert rs["bank"].source == bank_position.STATEMENT and rs["bank"].cents == 500_000
    assert "Statement to" in response.content.decode()
    assert BankBalance.objects.count() == before


def _typed_reserve(world, cents=4_200_000):
    from core import features
    from core.policy import SYSTEM
    from ledger import reserve_plan

    features.set_feature("reserves", True, actor=SYSTEM)
    reserve_plan.save_settings(
        starting_balance_cents=cents,
        balance_as_of=TODAY().replace(month=1, day=1),
        annual_contribution_cents=1_500_000,
        inflation_bp=0,
        interest_bp=150,
        horizon_years=10,
        actor=world.user("treasurer"),
    )


@pytest.mark.scenario("finance.one_money")
@pytest.mark.parametrize("who", [*P.BOARD, "sole_owner", "joint_a", "tenant"])
def test_before_the_books_every_page_reads_the_typed_reserve_so_labelled(world, as_, who):
    from core import features
    from core.policy import SYSTEM
    from ledger import money, owner_finance, reserve_plan

    features.set_feature("books", False, actor=SYSTEM)
    features.set_feature("owner_finance_dashboard", True, actor=SYSTEM)
    _typed_reserve(world)
    pos = money.position(TODAY())
    assert pos.source == money.TYPED and pos.reserve == 4_200_000
    assert pos.label.startswith("Typed, before the books started")
    assert owner_finance.fund_balances(TODAY()).reserve == 4_200_000
    assert reserve_plan.plan_balance().cents == 4_200_000
    if who in P.BOARD:
        html = as_(who).get(reverse("finance_overview")).content.decode()
        assert 'data-testid="money-source"' in html
        assert "$42,000.00" in html and "Typed, before the books started" in html
        return
    response = as_(who).get(reverse("owner_budget"))
    if who == "tenant":
        # Budget and money is for those who see an account; a tenant may be refused.
        assert response.status_code in (200, 302, 403, 404)
        if response.status_code != 200:
            return
    html = response.content.decode()
    assert "$42,000.00" in html and "Typed, before the books started" in html
    # Totals only: never a home.
    assert world.lots["arrears_owner"].street_address not in html
    assert world.lots["sole_owner"].street_address not in html


@pytest.mark.scenario("finance.one_money")
@pytest.mark.parametrize("who", [*_FINANCE_READERS, "sole_owner", "tenant", "sysadmin"])
def test_reconcile_is_the_books_engine_read_by_finance_and_changed_by_no_auditor(world, as_, who):
    from core import features
    from core.policy import SYSTEM
    from ledger.models import AccountingSetup, BankReconciliation

    features.set_feature("books", True, actor=SYSTEM)
    AccountingSetup.objects.update(opening_cash_on=None)
    response = as_(who).get(reverse("reconcile"))
    if who not in _FINANCE_READERS:
        assert _refused(response.status_code), f"{who}: {response.status_code}"
        return
    assert response.status_code == 200
    assert 'data-testid="books-not-started"' in response.content.decode()
    post = as_(who).post(reverse("reconcile"), {"statement_date": TODAY().isoformat()})
    assert post.status_code == (403 if who == "auditor" else 302), f"{who}: {post.status_code}"
    # Nothing is recorded from this page any more.
    assert not BankReconciliation.objects.exists()


@pytest.mark.scenario("finance.one_money", persona="sole_owner")
def test_the_resale_certificate_reads_the_same_money_with_its_label(world):
    from core import features
    from core.policy import SYSTEM
    from core.tests.pdftext import pdf_text
    from ledger import services as ledger

    features.set_feature("books", False, actor=SYSTEM)
    _typed_reserve(world)
    req = ledger.request_resale(
        lot=world.lots["sole_owner"],
        requester_name="Seller (persona)",
        actor=world.user("sole_owner"),
    )
    text = " ".join(pdf_text(ledger.resale_certificate(req)).split())
    assert "42,000.00" in text and "typed, before the books started" in text
    assert "The books have not started in the portal" in text
    for n in range(1, 14):
        assert f"{n}. " in text, n
    # Only this home's figures; never another home's address.
    assert world.lots["arrears_owner"].street_address not in text


# ==========================================================================================
# Finance quick fixes (finance_quickfix_055)
# ==========================================================================================


@pytest.mark.scenario("finance.quickfix_owner_words")
@pytest.mark.parametrize("who", ["arrears_owner", "sole_owner", "authorized", "view_only"])
def test_my_account_calls_owner_charges_charge_and_says_what_is_due(world, as_, who):
    html = as_(who).get(reverse("my_account")).content.decode()
    year = TODAY().year
    assert "Invoice " + str(year) not in html and "Invoice " + str(year - 1) not in html
    if who == "arrears_owner":
        assert "Charge " in html
        # Three months' assessments and a late fee: the amount due names each kind.
        assert f"${(3 * M + 2_500) / 100:,.2f} = ${3 * M / 100:,.2f} assessments + $25.00" in html
    else:
        # Another home's arrears never show here.
        assert f"${(3 * M + 2_500) / 100:,.2f} =" not in html
        assert world.lots["arrears_owner"].street_address not in html


@pytest.mark.scenario("finance.quickfix_home_account")
@pytest.mark.parametrize("who", [*P.BOARD, "manager", "auditor", "arrears_owner", "sole_owner"])
def test_the_home_account_has_one_payment_control_and_the_balance_after_each_entry(world, as_, who):
    response = as_(who).get(reverse("lot_ledger", args=[world.lots["arrears_owner"].pk]))
    if who in ("arrears_owner", "sole_owner"):
        # The board's Home account page: owners use My account.
        assert _refused(response.status_code) or response.status_code == 302, (
            f"{who}: {response.status_code}"
        )
        return
    assert response.status_code == 200
    html = response.content.decode()
    assert '<th class="num">Balance</th>' in html
    assert f'data-label="Balance">${(3 * M + 2_500) / 100:,.2f}</td>' in html
    if who == "auditor":
        assert "Record payments</a>" not in html
    else:
        assert html.count("Record payments</a>") == 1 and 'data-testid="several-homes"' in html


@pytest.mark.scenario("finance.quickfix_deposits")
@pytest.mark.parametrize("who", ["treasurer", "manager", "president"])
def test_payments_to_deposit_start_unticked_and_nothing_ticked_records_nothing(world, as_, who):
    from ledger import services as ledger
    from ledger.models import DepositBatch

    ledger.record_payment(
        lot=world.lots["arrears_owner"],
        amount_cents=12_345,
        received_on=TODAY(),
        reference="PERSONA-DEP",
        actor=world.user("manager"),
    )
    html = as_(who).get(reverse("accounting")).content.decode()
    section = html.split("<h2>Payments to deposit</h2>")[1].split("</section>")[0]
    assert 'data-cents="12345"' in section and " checked" not in section
    assert "data-tick-all" in section and "data-tick-total" in section
    before = DepositBatch.objects.count()
    as_(who).post(
        reverse("accounting"), {"section": "deposit", "deposited_on": TODAY().isoformat()}
    )
    assert DepositBatch.objects.count() == before


@pytest.mark.scenario("finance.quickfix_deposits")
@pytest.mark.parametrize("who", ["sole_owner", "tenant", "sysadmin", "arc_reviewer"])
def test_accounting_is_refused_off_the_finance_side(world, as_, who):
    status = as_(who).get(reverse("accounting")).status_code
    assert status in (302, 403, 404), f"{who}: {status}"


@pytest.mark.scenario("finance.quickfix_tax_card", persona="treasurer")
def test_the_tax_card_never_shows_a_passed_due_date(world, as_):
    from types import SimpleNamespace

    from ledger import finance_overview as fo

    text = fo._tax(SimpleNamespace(today=TODAY()))
    assert "1120-H" in text
    if " due " in text and "was due" not in text:
        due = datetime.datetime.strptime(text.split(" due ")[1].rstrip("."), "%b %d, %Y").date()
        assert due >= TODAY()


# ==========================================================================================
# Bank feed (bankfeeds): pages by role, statement import, reversal, matching, SimpleFIN
# ==========================================================================================


def _ofx(last_four="0303", day=None, closing="12000.00"):
    """A fictional OFX statement: a $450.00 deposit and check 1001 for $2,500.00."""
    day = day or (TODAY().replace(day=1) - datetime.timedelta(days=10))
    d = day.strftime("%Y%m%d")
    return f"""OFXHEADER:100
DATA:OFXSGML
VERSION:102
CHARSET:1252

<OFX>
<BANKMSGSRSV1><STMTTRNRS><TRNUID>1<STMTRS><CURDEF>USD
<BANKACCTFROM><BANKID>000000000<ACCTID>99990000{last_four}<ACCTTYPE>CHECKING</BANKACCTFROM>
<BANKTRANLIST><DTSTART>{d}<DTEND>{d}
<STMTTRN><TRNTYPE>CREDIT<DTPOSTED>{d}<TRNAMT>450.00<FITID>P1<NAME>PERSONA DEPOSIT</STMTTRN>
<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>{d}<TRNAMT>-2,500.00<FITID>P2<NAME>CHECK 1001</STMTTRN>
</BANKTRANLIST>
<LEDGERBAL><BALAMT>{closing}<DTASOF>{d}</LEDGERBAL>
</STMTRS></STMTTRNRS></BANKMSGSRSV1>
</OFX>
""".encode()


def _file_account(world, last_four="0303"):
    from core import features
    from core.policy import SYSTEM
    from ledger.bankfeeds import services

    features.set_feature("bank_feeds", True, actor=SYSTEM)
    return services.add_file_account(
        display_name="Operating (persona)",
        last_four_digits=last_four,
        actor=world.user("president"),
    )


def _upload_and_commit(client, conn, data, name="statement.ofx"):
    from django.core.files.uploadedfile import SimpleUploadedFile

    from ledger.bankfeeds.models import StatementImport

    response = client.post(
        reverse("bank_import"), {"account": conn.pk, "file": SimpleUploadedFile(name, data)}
    )
    if response.status_code != 302:
        return response, None
    imp = StatementImport.objects.order_by("-id").first()
    lines = [x.pk for x in imp.lines.filter(include=True)]
    response = client.post(
        reverse("bank_import_review", args=[imp.pk]),
        {"action": "commit", "line": lines, "confirm_warnings": "1"},
    )
    return response, imp


@pytest.mark.scenario("bank_feed.pages")
@pytest.mark.parametrize(
    "who", [*_FINANCE_READERS, "sysadmin", "sole_owner", "tenant", "arc_reviewer", "view_only"]
)
def test_the_bank_feed_page_is_for_finance_only_with_actions_by_role(world, as_, who):
    conn = _file_account(world)
    response = as_(who).get(reverse("bank_feed"))
    if who not in _FINANCE_READERS:
        assert _refused(response.status_code), f"{who}: {response.status_code}"
        for name in ("bank_sync", "bank_disconnect"):
            status = as_(who).post(reverse(name, args=[conn.pk])).status_code
            assert _refused(status), f"{who} {name}: {status}"
        status = as_(who).post(reverse("bank_import"), {"account": conn.pk}).status_code
        assert _refused(status), f"{who}: {status}"
        return
    assert response.status_code == 200
    html = response.content.decode()
    if who == "auditor":
        assert "Import a statement" not in html
        assert as_(who).post(reverse("bank_import"), {"account": conn.pk}).status_code == 403
        assert as_(who).post(reverse("bank_match"), {"action": "confirm"}).status_code == 403
    else:
        assert "Import a statement" in html
    if who == "manager":
        # The manager imports and matches but never connects or disconnects.
        assert "Disconnect" not in html
        assert as_(who).get(reverse("bank_connect")).status_code == 403
        assert as_(who).post(reverse("bank_disconnect", args=[conn.pk])).status_code == 403


@pytest.mark.scenario("bank_feed.statement_import")
@pytest.mark.parametrize("who", ["treasurer", "manager", "director"])
def test_a_statement_is_imported_once_with_a_preview_and_audited_without_descriptions(
    world, as_, effects, who
):
    import json

    from ledger.models import BankTransaction

    conn = _file_account(world)
    response, imp = _upload_and_commit(as_(who), conn, _ofx())
    assert imp is not None, response.content[:600]
    imp.refresh_from_db()
    assert imp.status == "committed"
    lines = list(BankTransaction.objects.filter(connection=conn).order_by("amount_cents"))
    assert [(x.amount_cents, x.source) for x in lines] == [(-250_000, "ofx"), (45_000, "ofx")]
    # The same file again adds nothing.
    _upload_and_commit(as_(who), conn, _ofx())
    assert BankTransaction.objects.filter(connection=conn).count() == 2
    events = effects.audit("bank_feed.imported")
    assert [e.metadata["new"] for e in events] == [2, 0]
    assert all(e.actor_id == world.user(who).pk for e in events)
    dumped = json.dumps([e.metadata for e in effects.audit()])
    assert "PERSONA DEPOSIT" not in dumped and "CHECK 1001" not in dumped
    assert "999900000303" not in dumped
    # The page shows last four only, never the whole account number.
    html = as_(who).get(reverse("bank_feed")).content.decode()
    assert "999900000303" not in html


@pytest.mark.scenario("bank_feed.statement_import", persona="treasurer")
def test_a_file_for_another_account_is_refused(world, as_):
    from ledger.models import BankTransaction

    conn = _file_account(world, last_four="0000")
    _upload_and_commit(as_("treasurer"), conn, _ofx(last_four="0303"))
    assert not BankTransaction.objects.filter(connection=conn).exists()


def _committed_batch(world):
    from ledger.bankfeeds import imports
    from ledger.bankfeeds.models import ImportBatch

    conn = _file_account(world)
    from django.core.files.uploadedfile import SimpleUploadedFile

    imp = imports.start(conn, SimpleUploadedFile("s.ofx", _ofx()), actor=world.user("manager"))
    imports.commit(imp, actor=world.user("manager"), confirm_warnings=True)
    return conn, ImportBatch.objects.get(statement=imp)


@pytest.mark.scenario("bank_feed.reversal")
@pytest.mark.parametrize("who", ["treasurer", "secretary", "president"])
def test_the_manager_asks_and_a_board_member_reverses_an_import(world, effects, who):
    import json

    from django.db import DatabaseError, connection, transaction

    from ledger.bankfeeds import reversal, services
    from ledger.bankfeeds.base import BankFeedError
    from ledger.models import BankTransaction

    conn, batch = _committed_batch(world)
    reason = "Wrong month's statement (persona)"
    with pytest.raises(Exception, match=r"bank_feed\.reverse_import"):
        reversal.reverse(batch, reason=reason, actor=world.user("manager"))
    req = reversal.request_reversal(batch, reason=reason, actor=world.user("manager"))
    done = reversal.reverse(batch, reason=reason, actor=world.user(who), from_request=req)
    assert done.lines_voided == 2
    assert not services.live_lines().filter(connection=conn).exists()  # count nowhere
    assert BankTransaction.objects.filter(connection=conn).count() == 2  # kept
    with pytest.raises(BankFeedError, match="already reversed"):
        reversal.reverse(batch, reason=reason, actor=world.user("director"))
    [event] = effects.audit("bank_feed.import_reversed")
    assert event.actor_id == world.user(who).pk and event.metadata["lines"] == 2
    assert reason not in json.dumps([e.metadata for e in effects.audit()])
    # Append-only in the database.
    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("DELETE FROM ledger_importreversal")


@pytest.mark.scenario("bank_feed.reversal")
@pytest.mark.parametrize("who", ["sole_owner", "auditor", "sysadmin", "tenant"])
def test_owners_and_read_only_staff_never_ask_for_or_make_a_reversal(world, who):
    from ledger.bankfeeds import reversal

    _conn, batch = _committed_batch(world)
    with pytest.raises(Exception, match=r"bank_feed\.(request_reversal|reverse_import)"):
        reversal.request_reversal(batch, reason="Persona reason here", actor=world.user(who))
    with pytest.raises(Exception, match=r"bank_feed\.reverse_import"):
        reversal.reverse(batch, reason="Persona reason here", actor=world.user(who))
    assert not reversal.is_reversed(batch)


@pytest.mark.scenario("bank_feed.matching", persona="manager")
def test_owner_money_is_matched_only_by_its_reference_and_keeps_its_date(world):
    from ledger import accounting as acc
    from ledger import services as ledger
    from ledger.bankfeeds import matching, services
    from ledger.bankfeeds.base import BankFeedError, TransactionInfo
    from ledger.models import BankTransaction

    conn = _file_account(world)
    day = TODAY() - datetime.timedelta(days=3)
    payment = ledger.record_payment(
        lot=world.lots["arrears_owner"],
        amount_cents=4_000,
        received_on=day,
        reference="PERSONA-M1",
        actor=world.user("manager"),
    )
    deposit = acc.create_deposit(
        entry_ids=[payment.pk],
        deposited_on=day,
        bank_reference="D0077",
        actor=world.user("treasurer"),
    )
    services.store_lines(
        conn,
        [
            TransactionInfo("csv:pa", day, 4_000, "MOBILE DEPOSIT HOA"),
            TransactionInfo("csv:pb", day, 4_000, "DEPOSIT D0077"),
        ],
        source="csv",
        actor=world.user("manager"),
    )
    rows = {r["line"].bank_id: r["candidates"] for r in matching.suggestions()}
    assert rows["csv:pa"] == []
    assert [(c.kind, c.object_id) for c in rows["csv:pb"]] == [("deposit", deposit.pk)]
    with pytest.raises(BankFeedError):
        matching.confirm(
            BankTransaction.objects.get(bank_id="csv:pa"),
            kind="deposit",
            object_id=deposit.pk,
            actor=world.user("manager"),
        )
    matching.confirm(
        BankTransaction.objects.get(bank_id="csv:pb"),
        kind="deposit",
        object_id=deposit.pk,
        actor=world.user("manager"),
    )
    deposit.refresh_from_db()
    assert deposit.deposited_on == day


@pytest.fixture
def bridge(monkeypatch, settings):
    from core import credentials
    from ledger.bankfeeds import simplefin
    from ledger.tests.test_simplefin import ACCESS, FakeBridge

    fake = FakeBridge()
    monkeypatch.setattr(simplefin, "transport", fake)
    settings.SIMPLEFIN_ACCESS_URL = ACCESS  # the server fallback (no key typed in a page)
    credentials.forget()
    yield fake
    credentials.forget()


@pytest.mark.scenario("bank_feed.simplefin")
@pytest.mark.parametrize("who", ["president", "treasurer"])
def test_a_board_member_links_a_simplefin_account_and_the_manager_syncs_it(
    world, as_, effects, bridge, who
):
    from core import features
    from core.policy import SYSTEM
    from ledger.bankfeeds import feed, services
    from ledger.bankfeeds.models import SimpleFINAccount
    from ledger.models import BankBalance, BankConnection, BankTransaction
    from ledger.tests.test_simplefin import HOST, PASSWORD, USER

    features.set_feature("bank_feeds", True, actor=SYSTEM)
    assert as_(who).get(reverse("bank_connect")).status_code == 200
    feed.refresh_accounts(actor=world.user(who))
    sf = SimpleFINAccount.objects.get(external_id="ACT-operating")
    response = as_(who).post(
        reverse("bank_connect"), {"action": "map", "sf": sf.pk, "target": "new"}
    )
    assert response.status_code == 302
    conn = BankConnection.objects.get(provider="simplefin", external_account_id="ACT-operating")
    assert conn.account_last_four == "0101"
    page = as_(who).get(reverse("bank_connect")).content.decode()
    assert "Example Checking" in page
    for secret in (PASSWORD, USER, HOST):
        assert secret not in page
    result = services.sync(actor=world.user("manager"))
    assert result["new"] == 2 and result["pending"] == 1
    assert [
        x.amount_cents for x in BankTransaction.objects.filter(connection=conn).order_by("id")
    ] == [
        45_000,
        -1_234,
    ]
    assert BankBalance.objects.get(connection=conn).balance_cents == 2_500_000
    assert services.sync(actor=SYSTEM)["new"] == 0  # stored once
    import json

    dumped = json.dumps([e.metadata for e in effects.audit()])
    assert PASSWORD not in dumped and USER not in dumped and "SERVICE CHARGE" not in dumped


@pytest.mark.scenario("bank_feed.simplefin")
@pytest.mark.parametrize("who", ["manager", "auditor", "sysadmin", "sole_owner", "tenant"])
def test_only_the_board_links_bank_accounts(world, as_, bridge, who):
    from core import features
    from core.policy import SYSTEM
    from ledger.bankfeeds import feed

    features.set_feature("bank_feeds", True, actor=SYSTEM)
    assert _refused(as_(who).get(reverse("bank_connect")).status_code)
    status = as_(who).post(reverse("bank_connect"), {"action": "refresh"}).status_code
    assert _refused(status), f"{who}: {status}"
    with pytest.raises(Exception, match=r"bank_feed\.connect"):
        feed.refresh_accounts(actor=world.user(who))


# --- Several bank connections (bank_connections_055, D148) ----------------------------------


@pytest.mark.scenario("bank_feed.connections")
@pytest.mark.parametrize("who", ["sysadmin"])
def test_the_sysadmin_adds_a_bank_connection_and_the_board_is_told(world, as_, effects, who):
    from core import features
    from core.policy import SYSTEM
    from ledger.bankfeeds.models import FeedConnection

    features.set_feature("bank_feeds", True, actor=SYSTEM)
    form = {
        "check": "keys-confirmed",
        "action": "add",
        "name": "Stripe treasury (persona)",
        "provider": "stripe_fa",
    }
    response = as_(who).post(reverse("keys_bank_connections"), form)
    assert response.status_code == 302, response.content[:500]
    made = FeedConnection.objects.get(name="Stripe treasury (persona)")
    assert made.credential.startswith("stripe_fa_")
    [event] = effects.audit("bank_feed.connection_added")
    assert event.metadata["credential"] == made.credential
    told = [m for m in effects.emails if "Stripe treasury (persona)" in m.subject]
    assert told, [m.subject for m in effects.emails]
    board = {world[k].email for k in P.BOARD}
    assert board <= {a for m in told for a in (*m.to, *m.cc, *m.bcc)}


@pytest.mark.scenario("bank_feed.connections")
@pytest.mark.parametrize("who", [*P.BOARD, "manager", "auditor", "sole_owner"])
def test_nobody_but_the_sysadmin_adds_or_removes_a_bank_connection(world, as_, who):
    from django.core.exceptions import PermissionDenied

    from core import features
    from core.policy import SYSTEM
    from ledger.bankfeeds import connections
    from ledger.bankfeeds.models import FeedConnection

    features.set_feature("bank_feeds", True, actor=SYSTEM)
    form = {"check": "keys-confirmed", "action": "add", "name": "Nope", "provider": "stripe_fa"}
    status = as_(who).post(reverse("keys_bank_connections"), form).status_code
    assert _refused(status), f"{who}: {status}"
    assert not FeedConnection.objects.filter(name="Nope").exists()
    with pytest.raises(PermissionDenied):
        connections.add(name="Nope", provider="simplefin", actor=world.user(who))
    made = connections.add(
        name="Spare (persona)", provider="simplefin", actor=world.user("sysadmin")
    )
    with pytest.raises(PermissionDenied):
        connections.remove(made, actor=world.user(who))


# ==========================================================================================
# Paying online: bank payments owners follow (bank_payments_owner_053), the payment panel
# (pay_panel_077), processing costs (processing_costs_b076), the saved bank (saved_bank_076)
# and Stripe differences (stripe_difference_close_070). A fake stands in for api.stripe.com;
# the key is the unit tests' fictional test-mode placeholder.
# ==========================================================================================

NOTE = 'data-testid="bank-processing"'
PAY_NOTE = 'data-testid="pay-processing-note"'


@pytest.fixture
def stripe(world, settings, monkeypatch):
    from core import features
    from core.policy import SYSTEM
    from payments import stripe_api
    from payments.tests.fake_stripe import FakeStripe
    from payments.tests.test_stripe import KEY

    settings.PAYMENTS_PROVIDER = "stripe"
    settings.STRIPE_SECRET_KEY = KEY
    settings.DEPLOYMENT_STAGE = "poc"
    settings.PORTAL_BASE_URL = "https://portal.example.com"
    features.set_feature("online_payments", True, actor=SYSTEM)
    fake = FakeStripe()
    monkeypatch.setattr(stripe_api, "transport", fake)
    return fake


def _open_charges(world, lot_name="joint"):
    """Two open charges on a home ($100.00 pond fee, $50.00 gate key)."""
    from core.policy import SYSTEM
    from ledger import services as ledger

    lot = world.lots[lot_name]
    c1 = ledger.post_charge(
        lot=lot, kind="other_charge", amount_cents=10_000, description="Pond fee", actor=SYSTEM
    )
    c2 = ledger.post_charge(
        lot=lot, kind="other_charge", amount_cents=5_000, description="Gate key", actor=SYSTEM
    )
    return c1, c2


def _checkout(client, lot, method, charges, *, save=False):
    from payments.models import PendingCheckout

    data = {"method": method, "charge": [str(c.pk) for c in charges]}
    if save:
        data["save_bank"] = "1"
    response = client.post(reverse("pay_checkout", args=[lot.pk]), data)
    assert response.status_code == 200, response.content[:400]
    assert 'href="https://checkout.stripe.com/' in response.content.decode()
    with _sys():
        return PendingCheckout.objects.latest("id")


def _return(client, checkout):
    return client.get(
        reverse("pay_return", args=[checkout.pk]), {"session_id": checkout.session_id}
    )


def _state(checkout):
    from payments.models import PendingCheckout

    with _sys():
        return PendingCheckout.objects.get(pk=checkout.pk).state


def _processing_bank_payment(world, as_, stripe, payer="joint_a"):
    from payments.models import CheckoutState

    c1, c2 = _open_charges(world)
    checkout = _checkout(as_(payer), world.lots["joint"], "bank", [c1])
    pi_id, _ = stripe.pay(checkout.session_id, bank=True, status="processing")
    _return(as_(payer), checkout)
    assert _state(checkout) == CheckoutState.PROCESSING
    return checkout, pi_id, (c1, c2)


@pytest.mark.scenario("payments.bank_processing")
@pytest.mark.parametrize(
    "who",
    ["joint_a", "joint_b", "authorized", "view_only", "sole_owner", "tenant", "former_owner"],
)
def test_a_processing_bank_payment_shows_to_the_people_of_that_account_only(
    world, as_, stripe, who
):
    _processing_bank_payment(world, as_, stripe)
    response = as_(who).get(reverse("my_account"))
    page = response.content.decode() if response.status_code == 200 else ""
    if who in ("joint_a", "joint_b", "authorized", "view_only"):
        assert NOTE in page, who
        assert "Bank payment of <strong>$100.00</strong> processing" in page
        assert "Banks usually take 3\u20135 business days." in page
    else:
        assert NOTE not in page and "<strong>$100.00</strong> processing" not in page, who
    form = as_(who).get(reverse("my_account"), {"option": "pay", "home": world.lots["joint"].pk})
    text = form.content.decode() if form.status_code == 200 else ""
    if who in ("joint_a", "joint_b", "authorized"):
        # The form warns that a payment is on its way, without blocking another.
        assert PAY_NOTE in text and "already on its way" in text, who
    else:
        assert PAY_NOTE not in text, who


@pytest.mark.scenario("payments.bank_processing", persona="joint_a")
def test_a_bank_payment_that_fails_before_clearing_emails_the_payer_once(
    world, as_, effects, stripe
):
    from ledger import services as ledger
    from payments import sync
    from payments.models import CheckoutState

    checkout, pi_id, _charges = _processing_bank_payment(world, as_, stripe)
    effects.mark()
    stripe.settle_ach(pi_id, ok=False)
    sync.poll_processing()
    sync.poll_processing()
    assert _state(checkout) == CheckoutState.FAILED
    failed = [m for m in effects.emails if "didn't go through" in m.subject]
    assert len(failed) == 1, [m.subject for m in effects.emails]
    [email] = failed
    assert email.to == [world["joint_a"].email]
    assert "$100.00" in email.body and "nothing was taken" in email.body
    assert "https://portal.example.com/my-account/?option=pay&home=" in email.body
    # Nobody else of the home is emailed about it.
    for other in ("joint_b", "authorized", "view_only"):
        assert not [m for m in effects.emailed(other) if "didn't go through" in m.subject]
    with _sys():
        assert ledger.balance(world.lots["joint"].pk) == 15_000
    [event] = effects.audit("payments.failed")
    assert set(event.metadata) == {"checkout_id", "code"}


@pytest.mark.scenario("payments.bank_processing", persona="authorized")
def test_a_returned_bank_payment_emails_the_payer_once_and_reverses_it(world, as_, effects, stripe):
    from payments import sync

    c1, _c2 = _open_charges(world)
    checkout = _checkout(as_("authorized"), world.lots["joint"], "bank", [c1])
    _pi, ch_id = stripe.pay(checkout.session_id, bank=True)
    _return(as_("authorized"), checkout)
    effects.mark()
    stripe.charges[ch_id]["status"] = "failed"
    sync.poll_recorded()
    sync.poll_recorded()
    returned = [m for m in effects.emails if "was returned" in m.subject]
    assert len(returned) == 1
    assert returned[0].to == [world["authorized"].email]
    assert "reversed on your account" in returned[0].body and "$100.00" in returned[0].body


# --- The payment panel and the dashboard button (pay_panel_077) -----------------------------


def _autopay_line(html: str) -> str:
    import re

    line = re.search(r'<p class="autopay-line" data-testid="autopay-line">(.*?)</p>', html, re.S)
    return line.group(1) if line else ""


@pytest.mark.scenario("payments.pay_panel")
@pytest.mark.parametrize("who", ["autopay_owner", "sole_owner", "joint_a", "view_only", "tenant"])
def test_automatic_payments_read_monthly_or_off_in_words_for_ones_own_home(world, as_, stripe, who):
    html = as_(who).get(reverse("my_account")).content.decode()
    line = _autopay_line(html)
    if who == "autopay_owner":
        assert 'tone-success" data-testid="autopay-chip">Autopay: Monthly</span>' in line
    elif who == "tenant":
        assert "Autopay:" not in html
    else:
        assert 'tone-danger" data-testid="autopay-chip">Autopay: Off</span>' in line, who
        assert "Autopay: Monthly" not in html


def _balance_card(client) -> str:
    response = client.get(reverse("home"))
    assert response.status_code == 200
    page = response.content.decode()
    if 'data-testid="owner-balance"' not in page:
        return ""
    return page.split('data-testid="owner-balance"', 1)[1].split("</section>", 1)[0]


@pytest.mark.scenario("payments.pay_panel")
@pytest.mark.parametrize("who", ["arrears_owner", "credit_owner", "sole_owner"])
def test_the_dashboard_says_pay_now_only_while_something_is_not_covered(world, as_, stripe, who):
    card = _balance_card(as_(who))
    assert card, f"{who}: no balance card"
    if who == "arrears_owner":
        assert f"You owe ${(3 * M + 2_500) / 100:,.2f}." in card
        assert 'data-testid="owner-pay-now"' in card
    elif who == "credit_owner":
        # A month's credit covers the next month's charge.
        assert "Your credit covers it." in card
        assert 'data-testid="owner-pay-now"' not in card
        assert 'data-testid="owner-see-account"' in card
    # Only one's own home: the arrears never show on another owner's card.
    if who != "arrears_owner":
        assert f"${(3 * M + 2_500) / 100:,.2f}" not in card


# --- Processing costs (processing_costs_b076) ----------------------------------------------


def _pay_page(client, lot):
    import html

    response = client.get(reverse("pay_online", args=[lot.pk]), follow=True)
    return response.status_code, html.unescape(response.content.decode())


@pytest.mark.scenario("payments.processing_costs")
@pytest.mark.parametrize("who", P.BOARD)
def test_a_board_member_sets_a_processing_cost_and_it_is_audited_by_name(world, as_, effects, who):
    from community.models import GoverningRule

    response = as_(who).post(
        reverse("community_rule_save"), {"key": "payments.cost_debit_bp", "value": "3.1"}
    )
    assert response.status_code == 302
    assert GoverningRule.objects.filter(key="payments.cost_debit_bp").latest("id").value == "310"
    event = effects.audit("community.rule_changed")[-1]
    assert event.metadata == {"key": "payments.cost_debit_bp", "has_citation": False}
    assert event.actor_id == world.user(who).pk
    # Refused input records nothing.
    as_(who).post(reverse("community_rule_save"), {"key": "payments.cost_debit_bp", "value": "11"})
    assert GoverningRule.objects.filter(key="payments.cost_debit_bp").latest("id").value == "310"


@pytest.mark.scenario("payments.processing_costs")
@pytest.mark.parametrize("who", ["manager", "auditor", "sysadmin", "sole_owner", "authorized"])
def test_nobody_off_the_board_sets_a_processing_cost(world, as_, who):
    from community.models import GoverningRule

    status = (
        as_(who)
        .post(reverse("community_rule_save"), {"key": "payments.cost_debit_bp", "value": "3"})
        .status_code
    )
    assert _refused(status), f"{who}: {status}"
    assert not GoverningRule.objects.filter(key="payments.cost_debit_bp", value="300").exists()


@pytest.mark.scenario("payments.processing_costs")
@pytest.mark.parametrize("who", ["joint_a", "authorized", "sole_owner", "president", "manager"])
def test_hoa_costs_show_under_each_pay_button_with_one_cheapest_badge_own_home_only(
    world, as_, stripe, who
):
    import re

    from community import services as community
    from core.policy import SYSTEM
    from payments import costs

    _open_charges(world)
    community.set_rule(key=costs.SHOW_RULE, value="true", actor=SYSTEM)
    _status, page = _pay_page(as_(who), world.lots["joint"])
    cards = re.findall(r'<form[^>]*class="stat pay-method".*?</form>', page, re.S)
    if who in ("joint_a", "authorized"):
        assert "Choose how to pay $150.00" in page
        assert len(cards) == 3
        for card, cost in zip(
            cards, ("HOA costs: $1.20", "HOA costs: $4.65", "HOA costs: $4.78"), strict=True
        ):
            assert cost in card
        marked = [c for c in cards if 'data-testid="cheapest"' in c]
        assert len(marked) == 1 and "Bank account" in marked[0]
    else:
        # Another owner, the board and the manager never see this home's cards.
        assert cards == [] and 'data-testid="cheapest"' not in page, who
        assert "Choose how to pay $150.00" not in page


# --- Pay from a saved bank (saved_bank_076) -------------------------------------------------


def _save_bank(world, as_, stripe, payer="joint_a"):
    from payments.models import CheckoutState

    c1, c2 = _open_charges(world)
    checkout = _checkout(as_(payer), world.lots["joint"], "bank", [c1], save=True)
    stripe.pay(checkout.session_id, bank=True, bank_name="CHASE")
    _return(as_(payer), checkout)
    assert _state(checkout) == CheckoutState.PAID
    return c1, c2


def _saved_events():
    from payments.models import SavedBankEvent

    with _sys():
        return list(SavedBankEvent.objects.order_by("id"))


def _hub_page(client, lot):
    from payments import hub

    response = client.get(hub.option_url(lot.pk, hub.PAY, all=1))
    return response.status_code, response.content.decode()


@pytest.mark.scenario("payments.saved_bank", persona="joint_a")
def test_the_payer_saves_a_bank_then_pays_from_it_after_confirming_the_debit(
    world, as_, effects, stripe
):
    from ledger import services as ledger
    from payments import saved_bank, sync
    from payments.models import CheckoutState, PendingCheckout, SavedBankKind

    _c1, c2 = _save_bank(world, as_, stripe)
    [event] = _saved_events()
    assert event.kind == SavedBankKind.SAVED and event.user_id == world.user("joint_a").pk
    [audit] = effects.audit("payments.saved_bank_saved")
    assert set(audit.metadata) == {
        "lot_id",
        "account_id",
        "checkout_id",
        "saved_bank_id",
        "replaced",
    }
    saved_mail = [m for m in effects.emailed("joint_a") if "saved" in (m.subject + m.body).lower()]
    assert saved_mail, [m.subject for m in effects.emailed("joint_a")]
    lot = world.lots["joint"]
    _status, page = _hub_page(as_("joint_a"), lot)
    assert 'data-testid="pay-saved-bank"' in page and "from CHASE ••6789" in page
    # The confirm step shows the debit authorization; nothing is sent yet.
    url = reverse("pay_saved_bank", args=[lot.pk])
    response = as_("joint_a").post(url, {"charge": [str(c2.pk)]})
    assert response.status_code == 200
    assert "debit $50.00 once" in response.content.decode()
    assert not [c for c in stripe.posts() if c["path"] == "/v1/payment_intents"]
    stripe.outcomes[event.payment_method_id] = ["processing"]
    response = as_("joint_a").post(url, {"charge": [str(c2.pk)], "confirm": "1", "authorize": "1"})
    assert response.status_code == 302
    with _sys():
        checkout = PendingCheckout.objects.latest("id")
    [post] = [c for c in stripe.posts() if c["path"] == "/v1/payment_intents"]
    assert post["body"]["amount"] == "5000"
    assert post["headers"]["Idempotency-Key"] == saved_bank.idempotency_key(checkout)
    assert checkout.state == CheckoutState.PROCESSING
    with _sys():
        assert ledger.balance(lot.pk) == 5_000
    stripe.settle_ach(stripe.intents[checkout.payment_intent_id]["id"])
    sync.poll_processing()
    assert _state(checkout) == CheckoutState.PAID
    with _sys():
        assert ledger.balance(lot.pk) == 0
    assert effects.audit("payments.saved_bank_debit_started")


@pytest.mark.scenario("payments.saved_bank")
@pytest.mark.parametrize("who", ["joint_b", "authorized", "view_only", "sole_owner", "tenant"])
def test_only_the_person_who_saved_the_bank_pays_from_it(world, as_, stripe, who):
    from payments.models import SavedBankKind

    _c1, c2 = _save_bank(world, as_, stripe)
    lot = world.lots["joint"]
    _status, page = _hub_page(as_(who), lot)
    assert 'data-testid="pay-saved-bank"' not in page, who
    response = as_(who).post(
        reverse("pay_saved_bank", args=[lot.pk]),
        {"charge": [str(c2.pk)], "confirm": "1", "authorize": "1"},
    )
    assert response.status_code in (200, 403, 404), f"{who}: {response.status_code}"
    assert not [c for c in stripe.posts() if c["path"] == "/v1/payment_intents"]
    if who in ("joint_b", "authorized"):
        # Another payer of the home sees a short line and may remove it.
        assert "saved by another payer" in page
    if who in ("sole_owner", "tenant"):
        assert "CHASE" not in page
    remove = as_(who).post(reverse("saved_bank_remove", args=[lot.pk]))
    if who in ("joint_b", "authorized"):
        assert remove.status_code == 302
        assert _saved_events()[-1].kind == SavedBankKind.REMOVED
        assert _saved_events()[-1].user_id == world.user(who).pk
    else:
        assert _refused(remove.status_code), f"{who}: {remove.status_code}"
        assert [e.kind for e in _saved_events()] == [SavedBankKind.SAVED]


@pytest.mark.scenario("payments.saved_bank", persona="buyer")
def test_a_sale_ends_the_saved_bank_and_the_buyer_is_never_offered_it(world, as_, stripe):
    from payments import saved_bank
    from payments.models import SavedBankKind

    _save_bank(world, as_, stripe)
    old = _active_account(world.lots["joint"])
    _sell(world, "joint", buyer_key="buyer")
    ended = _saved_events()[-1]
    assert ended.kind == SavedBankKind.REMOVED and ended.code == "ownership_ended"
    assert ended.account_id == old.pk
    new = _active_account(world.lots["joint"])
    assert saved_bank.current(new.pk) is None
    _status, page = _hub_page(as_("buyer"), world.lots["joint"])
    assert "CHASE" not in page and 'data-testid="pay-saved-bank"' not in page


# --- Stripe differences (stripe_difference_close_070) ----------------------------------------

ORPHAN = "ch_test_persona_orphan"
REASON = "Test card payment left in Stripe after the test data was reset (persona)."


def _orphan(stripe):
    from payments import sync

    stripe.balance.append(
        {
            "id": f"txn_{ORPHAN}_1",
            "type": "charge",
            "source": ORPHAN,
            "amount": 999,
            "fee": 59,
            "net": 940,
            "created": int(timezone.now().timestamp() - 3 * 86400),
            "livemode": False,
        }
    )
    sync.sync_balance()
    run = sync.reconcile()
    assert {"code": "stripe_without_ledger", "id": ORPHAN} in run.problems


@pytest.mark.scenario("payments.stripe_differences")
@pytest.mark.parametrize("who", ["manager", "treasurer"])
def test_one_proposes_closing_a_difference_and_a_different_board_member_confirms(
    world, as_, effects, stripe, who
):
    from core import setup_mode
    from payments import differences
    from payments.models import StripeDifferenceClosure

    assert not setup_mode.on()
    _orphan(stripe)
    page = as_(who).get(reverse("online_payments"))
    if who == "treasurer":
        html = page.content.decode()
        assert 'data-testid="stripe-difference"' in html and ORPHAN in html
        assert "Test mode" in html and "$9.99" in html
    response = as_(who).post(
        reverse("stripe_difference_propose"),
        {"code": "stripe_without_ledger", "stripe_id": ORPHAN, "reason": REASON},
    )
    assert response.status_code == 302
    closure = StripeDifferenceClosure.objects.get(stripe_id=ORPHAN)
    assert not hasattr(closure, "decision") or closure.decision is None
    # The proposer never confirms their own proposal.
    from django.core.exceptions import PermissionDenied

    # The proposer never confirms their own proposal; the manager never confirms at all.
    with pytest.raises(PermissionDenied if who == "manager" else differences.DifferenceError):
        differences.confirm(closure, actor=world.user(who))
    assert differences.board_items(world.user("president"))
    as_("president").post(
        reverse("stripe_difference_decide", args=[closure.pk]), {"decision": "confirm"}
    )
    assert not differences.open_problems()
    closed = as_("president").get(reverse("online_payments")).content.decode()
    tail = closed[closed.index('data-testid="closed-differences"') :]
    assert ORPHAN in tail and REASON in tail
    assert effects.audit()
    import json

    assert REASON not in json.dumps([e.metadata for e in effects.audit()])


@pytest.mark.scenario("payments.stripe_differences")
@pytest.mark.parametrize("who", ["auditor", "sysadmin", "sole_owner", "joint_a", "manager"])
def test_owners_auditors_sysadmins_never_close_and_the_manager_never_confirms(
    world, as_, stripe, who
):
    from payments.models import StripeDifferenceClosure, StripeDifferenceClosureDecision

    _orphan(stripe)
    if who != "manager":
        status = (
            as_(who)
            .post(
                reverse("stripe_difference_propose"),
                {"code": "stripe_without_ledger", "stripe_id": ORPHAN, "reason": REASON},
            )
            .status_code
        )
        assert status == 403, f"{who}: {status}"
        assert not StripeDifferenceClosure.objects.exists()
    from payments import differences

    closure = differences.propose(
        code="stripe_without_ledger",
        stripe_id=ORPHAN,
        reason=REASON,
        actor=world.user("treasurer"),
    )
    status = (
        as_(who)
        .post(reverse("stripe_difference_decide", args=[closure.pk]), {"decision": "confirm"})
        .status_code
    )
    if who == "manager":
        assert status in (302, 403)
    else:
        assert status == 403, f"{who}: {status}"
    assert not StripeDifferenceClosureDecision.objects.filter(
        closure=closure, outcome="confirmed"
    ).exists()


@pytest.mark.scenario("payments.stripe_differences", persona="president")
def test_nobody_closes_a_difference_about_their_own_home(world, as_, effects, stripe):
    from payments import differences, sync
    from payments.models import StripePayment

    # The president pays a charge on their own home by card; the payment never reaches
    # Stripe's balance, so the daily check reports it.
    c1, _c2 = _open_charges(world, "president")
    checkout = _checkout(as_("president"), world.lots["president"], "credit", [c1])
    stripe.pay(checkout.session_id, funding="credit")
    _return(as_("president"), checkout)
    stripe.balance.clear()
    sync.sync_balance()
    sync.reconcile(now=timezone.now() + datetime.timedelta(days=2))
    with _sys():
        pi = StripePayment.objects.latest("id").payment_intent_id
    with pytest.raises(differences.DifferenceError, match="your own home"):
        differences.propose(
            code="ledger_without_stripe", stripe_id=pi, reason=REASON, actor=world.user("president")
        )
    assert effects.audit("policy.own_matter_refused")
    closure = differences.propose(
        code="ledger_without_stripe", stripe_id=pi, reason=REASON, actor=world.user("treasurer")
    )
    with pytest.raises(differences.DifferenceError, match="own home"):
        differences.confirm(closure, actor=world.user("president"))
    assert not differences.board_items(world.user("president"))
    differences.confirm(closure, actor=world.user("secretary"))
    assert not differences.open_problems()


# --- The automatic match takes a vendor check only by its number (auto_match_checks_062) ----


def _vendor_check(world, cents, reference, on):
    from operations.models import ExpenseCategory, Invoice, InvoicePayment, Vendor

    vendor = Vendor.objects.create(name="Pond Pros (persona)", address="1 Persona Rd")
    cat = ExpenseCategory.objects.get_or_create(code="5800", defaults={"name": "Repairs"})[0]
    inv = Invoice.objects.create(
        vendor=vendor,
        number=f"I-{reference}",
        invoice_date=on,
        amount_cents=cents,
        category=cat,
        state="paid",
        entered_by=world.user("manager"),
    )
    return InvoicePayment.objects.create(
        invoice=inv,
        paid_on=on,
        method="check",
        reference=reference,
        amount_cents=cents,
        recorded_by=world.user("treasurer"),
    )


def _bank_line(conn, day, cents, text, bank_id):
    from ledger.models import BankTransaction

    return BankTransaction.objects.create(
        connection=conn,
        bank_id=bank_id,
        posted_on=day,
        amount_cents=cents,
        description=text,
        source="csv",
    )


@pytest.mark.scenario("bank_feed.auto_match_checks")
@pytest.mark.parametrize("who", ["treasurer", "manager"])
def test_a_transfer_is_never_auto_matched_to_a_check_and_a_person_codes_both_sides(world, who):
    from ledger.bankfeeds.matching import active_matches
    from ledger.books import coding
    from ledger.books.models import GLCategory

    banks = _banks(world)
    day = TODAY() - datetime.timedelta(days=20)
    amount = 1_640_000
    out = _bank_line(banks["rs"], day, -amount, "ONLINE TRANSFER TO CHECKING", "p-out")
    into = _bank_line(banks["op"], day, amount, "TRANSFER FROM SAVINGS", "p-in")
    payment = _vendor_check(world, amount, "5012", day + datetime.timedelta(days=2))
    assert coding.auto_match() == 0 and not active_matches().exists()
    assert {out.pk, into.pk} <= {x.pk for x in coding.unhandled_lines()}
    cat = GLCategory.objects.get(key="transfer")
    for line in (out, into):
        coding.code_line(line, cat, actor=world.user(who), memo="Reserve funds (persona)")
    assert {out.pk, into.pk} <= coding.handled_line_ids()
    # The check itself is matched once the bank line carries its number.
    cashed = _bank_line(
        banks["op"], day + datetime.timedelta(days=7), -amount, "CHECK 0005012", "p-chk"
    )
    assert coding.auto_match() == 1
    match = active_matches().get()
    assert match.transaction_id == cashed.pk and match.object_id == payment.pk


@pytest.mark.scenario("bank_feed.auto_match_checks")
@pytest.mark.parametrize("who", ["sole_owner", "auditor", "sysadmin"])
def test_owners_and_read_only_staff_never_code_bank_lines(world, who):
    from ledger.books import coding
    from ledger.books.models import GLCategory

    banks = _banks(world)
    line = _bank_line(banks["op"], TODAY(), 4_000, "DEPOSIT", "p-dep")
    with pytest.raises(Exception):  # noqa: B017 - PermissionDenied or a books error
        coding.code_line(line, GLCategory.objects.get(key="transfer"), actor=world.user(who))
    assert line.pk not in coding.handled_line_ids()
