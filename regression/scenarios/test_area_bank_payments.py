"""Area scenarios (B084): the bank and payment areas of baseline_b083, walked as
every persona they matter to.

The monthly assessment schedule (D149), the capital contribution on a sale,
the Finance overview and its bank tiles, the one money source (D147), the
finance quick fixes, the bank feed (statement import, reversal, matching,
SimpleFIN, connections D148, the check auto-match), owners' bank payments, the
payment panel, processing costs, the saved bank and Stripe differences, and the
settings that change what owners are told (checks accepted, online payments,
autopay, fees, delivery by email or paper, a bank connection or none).

Who may do what is decided for every persona in ``decisions_bank_payments.py``
(the matrix reads it); the scenarios here are parametrized from it, so a
persona moved from refused to allowed there changes the tests that run.

House rules of this file:

* Every step goes through the page a person uses, signed in through the real
  sign-in pages (password, then the authenticator code). A service is called
  directly only to set the scene, or where no page exists; each such call says
  so in a comment.
* An allowed step asserts its outcome: the records, ledger lines in integer
  cents, states, the audit row (name, actor, no personal data), emails
  (recipients by persona, subject facts, links) and PDFs (content markers).
  Email checks name facts (amounts, links, status words), not tone, so the
  0.85.0 wording pass does not break them.
* A refused step asserts the exact status (403 from ``policy.require``, 404 for
  a home or record outside the persona's scope) and that nothing happened: no
  record, line, email or audit row (``nothing_happens``), except the audited
  own-matter refusal where D65 records one.
* No wall clock: every date is taken from the world's today and chosen so the
  assertion holds on any day of the year (a budget starts next month, a
  statement is last month's), never a fixed calendar date.
"""

from __future__ import annotations

import contextlib
import datetime
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import decisions_bank_payments as D
from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db

M = P.MONTHLY_CENTS
ARREARS = 3 * M + 2_500  # the arrears owner: three months and a $25.00 late fee


def today() -> datetime.date:
    return timezone.localdate()


def next_month() -> datetime.date:
    first = today().replace(day=1)
    return (first + datetime.timedelta(days=32)).replace(day=1)


def last_month_end() -> datetime.date:
    return today().replace(day=1) - datetime.timedelta(days=1)


def dollars(cents: int) -> str:
    return f"${cents / 100:,.2f}"


def _sys(reason="persona area bank and payments"):
    from core.scoping import system_access

    return system_access(reason)


def personas(function: str, outcome: str) -> list[str]:
    """The personas the decision table gives ``outcome`` for ``function``."""
    found = D.with_outcome(function, outcome)
    assert found, f"{function}: nobody is {outcome}"
    return found


def _counts(models) -> list[int]:
    with _sys():
        return [m._default_manager.count() for m in models]


@contextlib.contextmanager
def nothing_happens(effects, *models, audit: tuple[str, ...] = ()):
    """Inside the block, a refused step: no row of ``models`` is added or removed,
    no email is sent, and the only audit rows are the refusals the rule records
    (``audit``). Sign the persona in before entering (signing in is audited).
    Every request a sysadmin makes is itself audited (``sysadmin.request``,
    core/sysadmin_audit.py); those rows are the access log, not an action."""
    effects.mark()
    before = _counts(models)
    yield
    assert _counts(models) == before, "a refused step changed records"
    assert [m.subject for m in effects.emails] == [], "a refused step sent email"
    actions = [e.action for e in effects.audit() if e.action != "sysadmin.request"]
    assert actions == list(audit)


def refused(response, code: int, who: str) -> None:
    assert response.status_code == code, f"{who}: {response.status_code}, expected {code}"


@pytest.fixture
def signed(as_, effects):
    """``signed(who)``: the persona's client, signed in, with the effects marked
    after the sign-in."""

    def go(who):
        client = as_(who)
        effects.mark()
        return client

    return go


# ==========================================================================================
# Monthly assessment schedule (dues_schedule_055, D149)
# ==========================================================================================


def _type_monthly(client, dollars_text: str, starts: str = ""):
    data = {
        "key": "dues.monthly_cents",
        "value": dollars_text,
        "citation": "Board minutes (persona)",
        "confirm": "yes",  # the page asks first when the amount changes by more than a quarter
    }
    if starts:
        data["starts"] = starts
    return client.post(reverse("community_rule_save"), data)


def _rates():
    from ledger.models import AssessmentRate

    return AssessmentRate


@pytest.mark.scenario("dues.schedule_typed")
@pytest.mark.parametrize("who", personas("dues.schedule_typed", D.ALLOWED))
def test_a_board_member_types_a_new_monthly_amount_and_it_starts_next_month(
    world, signed, effects, who
):
    from ledger import dues
    from ledger.models import RateSource

    client = signed(who)
    response = _type_monthly(client, "260.00")
    assert response.status_code == 302
    nxt, now = next_month(), today()
    assert dues.amount_for(now.year, now.month) == M  # this month keeps its amount
    assert dues.amount_with_citation(nxt.year, nxt.month) == (26_000, "Board minutes (persona)")
    rate = _rates().objects.latest("id")
    assert (rate.source, rate.amount_cents, rate.effective_month) == (RateSource.RULE, 26_000, nxt)
    [event] = effects.audit("ledger.assessment_scheduled")
    assert event.actor_id == world.user(who).pk
    assert event.metadata["amount_cents"] == 26_000 and event.metadata["source"] == "rule"
    page = client.get(reverse("community_settings")).content.decode()
    scheduled = page.split('data-testid="dues-scheduled"', 1)[1][:1500]
    assert "$260.00" in scheduled and f"{nxt:%B %Y}" in scheduled


@pytest.mark.scenario("dues.schedule_typed", persona="treasurer")
def test_the_treasurer_starts_a_new_monthly_amount_this_month_when_chosen(world, signed):
    from ledger import dues

    _type_monthly(signed("treasurer"), "255.00", starts="this")
    now = today()
    assert dues.amount_for(now.year, now.month) == 25_500
    assert _rates().objects.latest("id").effective_month == now.replace(day=1)


@pytest.mark.scenario("dues.schedule_typed", persona="treasurer")
def test_a_monthly_amount_is_never_scheduled_for_a_month_gone_by(world):
    from ledger import dues

    # No page offers a past month (the form has this month and next): the
    # service's own guard is checked directly.
    gone = (today().replace(day=1) - datetime.timedelta(days=1)).replace(day=1)
    before = _rates().objects.count()
    with pytest.raises(dues.DuesError):
        dues.schedule_from_rule(
            amount_cents=27_000, citation="x", effective_month=gone, actor=world.user("treasurer")
        )
    assert _rates().objects.count() == before


@pytest.mark.scenario("dues.schedule_typed")
@pytest.mark.parametrize("who", personas("dues.schedule_typed", "403"))
def test_nobody_off_the_board_changes_the_monthly_amount(world, signed, effects, who):
    from community.models import GoverningRule

    client = signed(who)
    with nothing_happens(effects, _rates(), GoverningRule):
        refused(_type_monthly(client, "1.00"), 403, who)


@pytest.fixture
def scheduled_rate(world):
    """Next month's $260.00, typed by the president (scene setting: the typing
    itself is walked above)."""
    from ledger import dues

    return dues.schedule_from_rule(
        amount_cents=26_000, citation="Board minutes (persona)", actor=world.user("president")
    )


@pytest.mark.scenario("dues.schedule_cancel")
@pytest.mark.parametrize("who", personas("dues.schedule_cancel", D.ALLOWED))
def test_a_board_member_cancels_a_scheduled_amount_before_it_starts(
    world, signed, effects, scheduled_rate, who
):
    from ledger import dues
    from ledger.models import AssessmentRateCancel

    client = signed(who)
    url = reverse("dues_schedule_cancel", args=[scheduled_rate.pk])
    assert client.post(url, {"reason": "Restating the budget (persona)"}).status_code == 302
    cancel = AssessmentRateCancel.objects.get(rate=scheduled_rate)
    assert cancel.cancelled_by_id == world.user(who).pk
    assert cancel.reason == "Restating the budget (persona)"
    nxt = next_month()
    assert dues.amount_for(nxt.year, nxt.month) == M
    [event] = effects.audit("ledger.assessment_schedule_cancelled")
    assert event.actor_id == world.user(who).pk
    assert event.metadata == {
        "rate_id": scheduled_rate.pk,
        "amount_cents": 26_000,
        "effective_month": nxt.isoformat(),
    }
    page = client.get(reverse("community_settings")).content.decode()
    assert 'data-testid="dues-scheduled"' not in page


@pytest.mark.scenario("dues.schedule_cancel", persona="secretary")
def test_a_canceled_amount_stays_on_record_and_cannot_be_canceled_twice(
    world, signed, scheduled_rate
):
    from core.append_only import AppendOnlyError
    from ledger.models import AssessmentRateCancel

    client = signed("secretary")
    url = reverse("dues_schedule_cancel", args=[scheduled_rate.pk])
    client.post(url, {"reason": "First (persona)"})
    client.post(url, {"reason": "Second (persona)"})
    assert AssessmentRateCancel.objects.filter(rate=scheduled_rate).count() == 1
    with pytest.raises(AppendOnlyError):
        scheduled_rate.save()
    with pytest.raises(AppendOnlyError):
        AssessmentRateCancel.objects.get(rate=scheduled_rate).delete()


@pytest.mark.scenario("dues.schedule_cancel", persona="president")
def test_an_amount_that_has_started_cannot_be_canceled(world, signed, effects):
    from ledger import dues
    from ledger.models import AssessmentRateCancel

    # Scene: this month's amount, already in effect.
    started = dues.schedule_from_rule(
        amount_cents=25_100,
        citation="x",
        effective_month=today().replace(day=1),
        actor=world.user("treasurer"),
    )
    client = signed("president")
    with nothing_happens(effects, AssessmentRateCancel):
        response = client.post(
            reverse("dues_schedule_cancel", args=[started.pk]), {"reason": "too late"}
        )
        assert response.status_code == 302  # back to the page with the reason it can't


@pytest.mark.scenario("dues.schedule_cancel", persona="president")
def test_an_unknown_scheduled_amount_is_404(world, signed, effects, scheduled_rate):
    from ledger.models import AssessmentRateCancel

    client = signed("president")
    with nothing_happens(effects, AssessmentRateCancel):
        response = client.post(
            reverse("dues_schedule_cancel", args=[scheduled_rate.pk + 9_999]), {"reason": "x"}
        )
        refused(response, 404, "president")


@pytest.mark.scenario("dues.schedule_cancel")
@pytest.mark.parametrize("who", personas("dues.schedule_cancel", "403"))
def test_nobody_off_the_board_cancels_a_scheduled_amount(
    world, signed, effects, scheduled_rate, who
):
    from ledger.models import AssessmentRateCancel

    client = signed(who)
    with nothing_happens(effects, AssessmentRateCancel):
        response = client.post(
            reverse("dues_schedule_cancel", args=[scheduled_rate.pk]), {"reason": "x"}
        )
        refused(response, 403, who)


@pytest.fixture
def draft_budget(world):
    """A balanced draft budget whose first month is next month, whatever today is
    (the fiscal year starts next month). Scene setting: the manager drafts it
    with the budget services; drafting through Budget prepare is the budgets
    area's walk."""
    from community.models import CommunityProfile
    from ledger import budget_versions as bv
    from ledger import services as ledger
    from operations.models import ExpenseCategory

    nxt = next_month()
    profile = CommunityProfile.get()
    profile.fiscal_year_start_month = nxt.month
    profile.save()
    category = ExpenseCategory.objects.get_or_create(code="5100", defaults={"name": "Grounds"})[0]
    manager = world.user("manager")
    budget = ledger.create_budget(fiscal_year=nxt.year, actor=manager)
    ledger.add_line(
        budget,
        kind="income",
        name="Assessments",
        annual_cents=8_400_000,
        income_source="assessments",
        actor=manager,
    )
    ledger.add_line(
        budget,
        kind="expense",
        name="Grounds",
        annual_cents=4_200_000,
        category=category,
        actor=manager,
    )
    bv.ensure_balanced(budget, actor=manager)
    return budget


@pytest.fixture
def board_meeting(world):
    """A board meeting owners may attend, five days ahead. Scene setting: the
    secretary schedules it with the governance service (scheduling meetings is
    the governance area's walk); its notices are not this scenario's."""
    from governance import services as governance

    return governance.create_meeting(
        title="Board meeting (persona)",
        kind="board",
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=5),
        actor=world.user("secretary"),
    )


def _meeting_started(meeting) -> None:
    """Scene: the meeting's start time has come (no clock is moved)."""
    from governance.models import Meeting

    Meeting.objects.filter(pk=meeting.pk).update(
        starts_at=timezone.now() - datetime.timedelta(minutes=5)
    )


@pytest.mark.scenario("dues.schedule_budget")
@pytest.mark.parametrize("who", personas("dues.schedule_budget", D.ALLOWED))
def test_a_board_member_takes_the_budget_to_a_meeting_and_adoption_schedules_its_amount(
    world, as_, effects, draft_budget, board_meeting, who
):
    """A budget is decided only at a meeting owners may attend (rule
    board.open_meeting_items): the board member puts the draft on the agenda,
    sends it to the meeting, and records the board's votes there; the budget is
    adopted and its monthly amount scheduled from its first month."""
    from governance import agenda
    from governance.models import AgendaItem
    from ledger import budget_prep, dues
    from ledger.models import BudgetStatus, RateSource

    expected = budget_prep.per_home(draft_budget)["monthly_cents"]
    assert expected != M
    nxt = next_month()
    page = as_(who).get(reverse("budget_detail", args=[draft_budget.pk])).content.decode()
    preview = page.split('data-testid="dues-preview-budget"', 1)[1][:800]
    assert f"{nxt:%B %Y}" in preview
    effects.mark()
    response = as_(who).post(reverse("budget_detail", args=[draft_budget.pk]), {"adopt": "1"})
    assert response.status_code == 302
    item = AgendaItem.objects.unscoped("persona").latest("id")
    assert response["Location"] == reverse("agenda_item", args=[item.pk])
    assert not _rates().objects.filter(budget=draft_budget).exists()  # never by a button alone
    item_url = reverse("agenda_item", args=[item.pk])
    as_(who).post(item_url, {"action": "send", "path": "meeting", "meeting": board_meeting.pk})
    _meeting_started(board_meeting)
    item.refresh_from_db()
    eligible, _excluded = agenda.voters(item)  # read only: who the form lists
    votes = {"action": "record_votes", "people": [p.pk for p in eligible]}
    votes.update({f"vote_{p.pk}": "approve" for p in eligible})
    as_(who).post(item_url, votes)
    draft_budget.refresh_from_db()
    assert draft_budget.status == BudgetStatus.ADOPTED
    rate = _rates().objects.get(budget=draft_budget)
    assert (rate.source, rate.amount_cents, rate.effective_month) == (
        RateSource.BUDGET,
        expected,
        nxt,
    )
    assert rate.citation.startswith(f"Budget FY{draft_budget.fiscal_year}, resolution ")
    assert dues.amount_for(nxt.year, nxt.month) == expected
    [event] = effects.audit("ledger.assessment_scheduled")
    assert event.metadata["source"] == "budget" and event.metadata["amount_cents"] == expected
    page = as_(who).get(reverse("budget_detail", args=[draft_budget.pk])).content.decode()
    assert 'data-testid="dues-scheduled-budget"' in page
    # Every owner's Upcoming charges show next month at the new amount.
    owner_page = as_("sole_owner").get(reverse("my_account")).content.decode()
    assert dollars(expected) in owner_page


@pytest.mark.scenario("dues.schedule_budget", persona="treasurer")
def test_a_budget_is_never_sent_for_written_consent(world, signed, effects, draft_budget):
    from governance.models import AgendaItem
    from governance.models_agenda import BoardDecision

    client = signed("treasurer")
    client.post(reverse("budget_detail", args=[draft_budget.pk]), {"adopt": "1"})
    item = AgendaItem.objects.unscoped("persona").latest("id")
    with nothing_happens(effects, BoardDecision, _rates()):
        client.post(reverse("agenda_item", args=[item.pk]), {"action": "send", "path": "consent"})
    item.refresh_from_db()
    assert item.state == "proposed"


@pytest.mark.scenario("dues.schedule_budget")
@pytest.mark.parametrize("who", personas("dues.schedule_budget", "403"))
def test_nobody_off_the_board_puts_a_budget_up_for_adoption(
    world, signed, effects, draft_budget, who
):
    from governance.models import AgendaItem

    client = signed(who)
    with nothing_happens(effects, AgendaItem, _rates()):
        response = client.post(reverse("budget_detail", args=[draft_budget.pk]), {"adopt": "1"})
        refused(response, 403, who)


@pytest.fixture
def pond_levy(world):
    """A special assessment of $40.00 per home, due in 40 days. Scene setting:
    levying is walked by special_assessment.levy (test_finance.py)."""
    from community.models import Lot
    from ledger import special_assessments as sa

    with _sys():
        homes = Lot.objects.count()
    sa.levy(
        title="Pond dredging (persona)",
        purpose="Dredge the pond",
        total_cents=homes * 4_000,
        due_dates=[today() + datetime.timedelta(days=40)],
        resolution_ref="Resolution (persona)",
        actor=world.user("president"),
    )


@pytest.mark.scenario("dues.upcoming_installments")
@pytest.mark.parametrize("who", personas("dues.upcoming_installments", D.ALLOWED))
def test_each_account_viewer_sees_the_installment_on_their_own_homes_only(
    world, as_, pond_levy, who
):
    page = as_(who).get(reverse("my_account")).content.decode()
    upcoming = page.split("Upcoming charges", 1)[1] if "Upcoming charges" in page else page
    assert "Pond dredging (persona)" in upcoming and "$40.00" in upcoming
    own = {lot.street_address for lot in world[who].lots}
    for name, lot in world.lots.items():
        if lot.street_address not in own:
            assert lot.street_address not in page, f"{who} sees {name}"


@pytest.mark.scenario("dues.upcoming_installments")
@pytest.mark.parametrize("who", personas("dues.upcoming_installments", "403"))
def test_people_without_an_account_of_their_own_have_no_my_account(world, signed, pond_levy, who):
    refused(signed(who).get(reverse("my_account")), 403, who)


# ==========================================================================================
# Capital contribution on a sale (capital_contribution_055)
# ==========================================================================================

CONTRIBUTION = 50_000
CITATION = "Declaration 8.12 (persona)"


@pytest.fixture
def contribution_rule(world):
    from community import services as community
    from core.policy import SYSTEM

    community.set_rule(
        key="resale.capital_contribution_cents",
        value=str(CONTRIBUTION),
        citation=CITATION,
        actor=SYSTEM,
    )


def _account(lot):
    from community.models import Account

    with _sys():
        return Account.objects.active().get(lot=lot)


def _entries(account):
    from ledger.models import LedgerEntry

    with _sys():
        return list(LedgerEntry.objects.filter(account=account).order_by("id"))


def _contribution(account):
    from ledger.models import CapitalContribution

    with _sys():
        return CapitalContribution.objects.get(account=account)


def _sale(buyer, **contribution) -> dict:
    """The Record a transfer form: one new owner, yesterday, and how the
    contribution is settled."""
    data = {
        "new_owners": [buyer.pk],
        "transfer_date": (today() - datetime.timedelta(days=1)).isoformat(),
        "contribution_method": contribution.pop("method", "charge"),
    }
    data.update(contribution)
    return data


def _record_sale(client, lot, buyer, **contribution):
    with mock.patch("community.tasks.notify_board.defer"):  # the board email task
        return client.post(reverse("lot_transfer", args=[lot.pk]), _sale(buyer, **contribution))


@pytest.fixture
def new_buyer(world):
    """A buyer recorded without a login (fictional)."""
    from community.models import Person

    return Person.objects.create(
        display_name="Buyer (persona, fictional)", email="new.buyer@persona.example.com"
    )


def _sale_models():
    from community.models import Ownership
    from ledger.models import CapitalContribution, LedgerEntry

    return (Ownership, CapitalContribution, LedgerEntry)


@pytest.mark.scenario("capital_contribution.charge")
@pytest.mark.parametrize("who", personas("capital_contribution.charge", D.ALLOWED))
def test_a_board_member_records_a_sale_and_the_buyer_is_charged_the_contribution(
    world, signed, effects, contribution_rule, who
):
    from ledger import capital_contribution as cc
    from ledger.models import EntryKind

    lot = world.lots["sole_owner"]
    old = _account(lot)
    response = _record_sale(signed(who), lot, world["buyer"].person)
    assert response.status_code == 302
    new = _account(lot)
    assert new.pk != old.pk
    [charge] = _entries(new)
    assert charge.kind == EntryKind.CAPITAL_CONTRIBUTION
    assert charge.amount_cents == CONTRIBUTION and isinstance(charge.amount_cents, int)
    assert "reserve fund" in charge.description and "8.12" in charge.description
    assert not [e for e in _entries(old) if e.kind == EntryKind.CAPITAL_CONTRIBUTION]
    c = _contribution(new)
    assert cc.status(c) == "charged" and c.seller_account_id == old.pk
    assert c.recorded_by_id == world.user(who).pk
    [event] = effects.audit("capital_contribution.recorded")
    assert event.actor_id == world.user(who).pk
    assert event.metadata == {
        "lot_id": lot.pk,
        "method": "charge",
        "amount_cents": CONTRIBUTION,
        "fund": "reserve",
    }


@pytest.mark.scenario("capital_contribution.charge", persona="president")
def test_the_buyer_sees_the_contribution_with_its_citation_and_the_seller_never_does(
    world, as_, contribution_rule
):
    _record_sale(as_("president"), world.lots["sole_owner"], world["buyer"].person)
    buyer_page = as_("buyer").get(reverse("my_account")).content.decode()
    assert f"Capital contribution to the reserve fund ({CITATION})" in buyer_page
    assert dollars(CONTRIBUTION) in buyer_page
    seller_history = as_("sole_owner").get(reverse("my_history")).content.decode()
    assert "Capital contribution" not in seller_history


@pytest.mark.scenario("capital_contribution.charge", persona="treasurer")
def test_a_contribution_paid_at_closing_is_recorded_with_the_title_companys_check_number(
    world, signed, contribution_rule, new_buyer
):
    from ledger import capital_contribution as cc
    from ledger import services as ledger
    from ledger.models import EntryKind

    lot = world.lots["paper_owner"]
    _record_sale(signed("treasurer"), lot, new_buyer, method="closing", check_reference="40211")
    new = _account(lot)
    charge, payment = _entries(new)
    assert (charge.kind, charge.amount_cents) == (EntryKind.CAPITAL_CONTRIBUTION, CONTRIBUTION)
    assert (payment.kind, payment.amount_cents, payment.reference) == (
        EntryKind.PAYMENT,
        -CONTRIBUTION,
        "40211",
    )
    with _sys():
        assert ledger.balance(lot.pk, account=new.pk) == 0
    assert cc.status(_contribution(new)) == "paid_at_closing"


@pytest.mark.scenario("capital_contribution.charge", persona="treasurer")
def test_a_bank_account_number_is_refused_as_the_closing_check_number(
    world, signed, effects, contribution_rule, new_buyer
):
    lot = world.lots["paper_owner"]
    old = _account(lot)
    client = signed("treasurer")
    with nothing_happens(effects, *_sale_models()):
        response = _record_sale(
            client, lot, new_buyer, method="closing", check_reference="021000021123456789"
        )
        assert response.status_code == 302  # back to the home with the reason
    assert _account(lot).pk == old.pk  # the sale itself was not recorded


def _owner_ids(lot) -> set[int]:
    from community.models import Ownership

    with _sys():
        return set(
            Ownership.objects.filter(lot=lot, end_date__isnull=True).values_list(
                "person_id", flat=True
            )
        )


@pytest.mark.scenario("capital_contribution.charge", persona="treasurer")
def test_a_board_member_cannot_record_the_sale_of_their_own_home(
    world, signed, effects, contribution_rule, new_buyer
):
    lot = world.lots["treasurer"]
    client = signed("treasurer")
    with nothing_happens(effects, *_sale_models(), audit=("policy.own_matter_refused",)):
        _record_sale(client, lot, new_buyer)
    assert world["treasurer"].person.pk in _owner_ids(lot)


@pytest.mark.scenario("capital_contribution.charge")
@pytest.mark.parametrize("who", personas("capital_contribution.charge", "403"))
def test_nobody_off_the_board_records_a_sale(
    world, signed, effects, contribution_rule, new_buyer, who
):
    client = signed(who)
    with nothing_happens(effects, *_sale_models()):
        refused(_record_sale(client, world.lots["sole_owner"], new_buyer), 403, who)


@pytest.mark.scenario("capital_contribution.charge", persona="president")
@pytest.mark.xfail(
    strict=True,
    reason=(
        "FOUND: a transfer recorded by the system (SYSTEM: demo seeding in "
        "community/demo/oak_creek.py, the persona world) with a capital contribution rule "
        "set raises ValueError: CapitalContribution.recorded_by is a non-null user; the fix "
        "needs a migration (nullable recorded_by) or a rule that only people record sales"
    ),
)
def test_a_transfer_recorded_by_the_system_records_the_contribution(
    world, contribution_rule, new_buyer
):
    from community import services as community
    from core.policy import SYSTEM

    lot = world.lots["sole_owner"]
    # No page records a sale as the system: the demo seeding calls the service.
    with mock.patch("community.tasks.notify_board.defer"):
        community.transfer_lot(lot, new_owners=[new_buyer], transfer_date=today(), actor=SYSTEM)
    assert _entries(_account(lot))[0].amount_cents == CONTRIBUTION


EXEMPTION = {
    "method": "exempt",
    "exemption": "spouse",
    "exemption_reason": "Deed to the owner's spouse (persona)",
}


@pytest.fixture
def exempt_sale(world, as_, contribution_rule, new_buyer):
    """``exempt_sale(lot_name, recorder)``: a sale recorded on the page with an
    exemption claimed; returns the waiting contribution."""

    def go(lot_name="two_lots_1", recorder="president"):
        lot = world.lots[lot_name]
        response = _record_sale(as_(recorder), lot, new_buyer, **EXEMPTION)
        assert response.status_code == 302
        return _contribution(_account(lot))

    return go


def _decide(client, c, decision, note=""):
    return client.post(
        reverse("capital_contribution_decide", args=[c.pk]), {"decision": decision, "note": note}
    )


@pytest.mark.scenario("capital_contribution.exemption")
@pytest.mark.parametrize("who", personas("capital_contribution.exemption", D.ALLOWED))
def test_a_second_board_member_approves_an_exemption_and_nothing_is_charged(
    world, as_, effects, exempt_sale, who
):
    from core.my_items import items_for
    from ledger import capital_contribution as cc

    recorder = "treasurer" if who == "president" else "president"
    c = exempt_sale(recorder=recorder)
    assert cc.status(c) == "awaiting" and _entries(c.account) == []
    title = "Capital contribution exemption"
    assert any(title in i.title for i in items_for(world.user(who)))
    assert not any(title in i.title for i in items_for(world.user(recorder)))
    page = as_(who).get(reverse("capital_contribution_detail", args=[c.pk])).content.decode()
    assert "Approve exemption" in page and "Deed to the owner&#x27;s spouse" in page
    effects.mark()
    assert _decide(as_(who), c, "approve", "Spouse per deed").status_code == 302
    assert cc.status(c) == "exempt" and _entries(c.account) == []
    [event] = effects.audit("capital_contribution.exemption_decided")
    assert event.actor_id == world.user(who).pk
    assert event.metadata == {"lot_id": c.lot_id, "approved": True, "alone": False}


@pytest.mark.scenario("capital_contribution.exemption", persona="president")
def test_the_board_member_who_recorded_the_sale_cannot_approve_its_exemption(
    world, signed, effects, exempt_sale
):
    from ledger import capital_contribution as cc
    from ledger.models import CapitalContributionDecision

    c = exempt_sale(recorder="president")
    client = signed("president")
    with nothing_happens(effects, CapitalContributionDecision):
        assert _decide(client, c, "approve").status_code == 302  # back with the reason
    assert cc.status(c) == "awaiting"


@pytest.mark.scenario("capital_contribution.exemption", persona="secretary")
def test_a_declined_exemption_needs_a_reason_charges_the_buyer_and_stays_on_record(
    world, signed, exempt_sale
):
    from core.append_only import AppendOnlyError
    from ledger import capital_contribution as cc
    from ledger.models import CapitalContributionDecision, EntryKind

    c = exempt_sale()
    client = signed("secretary")
    _decide(client, c, "decline")  # no reason: refused
    assert cc.status(c) == "awaiting"
    _decide(client, c, "decline", "Not a spouse (persona)")
    assert cc.status(c) == "charged_after_decline"
    [charge] = _entries(c.account)
    assert (charge.kind, charge.amount_cents) == (EntryKind.CAPITAL_CONTRIBUTION, CONTRIBUTION)
    with pytest.raises(AppendOnlyError):
        c.save()
    with _sys(), pytest.raises(AppendOnlyError):
        CapitalContributionDecision.objects.get(contribution=c).delete()


@pytest.mark.scenario("capital_contribution.exemption", persona="director")
def test_a_board_member_never_decides_the_exemption_on_their_own_sale(
    world, signed, effects, exempt_sale
):
    from ledger import capital_contribution as cc
    from ledger.models import CapitalContributionDecision

    c = exempt_sale(lot_name="director", recorder="president")
    client = signed("director")
    with nothing_happens(
        effects, CapitalContributionDecision, audit=("policy.own_matter_refused",)
    ):
        _decide(client, c, "approve", "Mine")
    assert cc.status(c) == "awaiting"


@pytest.mark.scenario("capital_contribution.exemption")
@pytest.mark.parametrize("who", personas("capital_contribution.exemption", "403"))
def test_nobody_off_the_board_decides_an_exemption(world, signed, effects, exempt_sale, who):
    from ledger import capital_contribution as cc
    from ledger.models import CapitalContributionDecision

    c = exempt_sale()
    client = signed(who)
    detail = client.get(reverse("capital_contribution_detail", args=[c.pk]))
    if who in ("manager", "auditor"):
        # Finance staff read it (capital_contribution.view) without the buttons.
        assert detail.status_code == 200
        assert "Approve exemption" not in detail.content.decode()
    else:
        refused(detail, 403, who)
    with nothing_happens(effects, CapitalContributionDecision):
        refused(_decide(client, c, "approve"), 403, who)
    assert cc.status(c) == "awaiting"


@pytest.fixture
def sold_with_credit(world, as_, contribution_rule, new_buyer):
    """The credit owner's home sold (on the page, by the president); the seller's
    old account keeps its month of credit."""
    from core import features
    from core.policy import SYSTEM

    features.set_feature("disbursements", True, actor=SYSTEM)
    lot = world.lots["credit_owner"]
    old = _account(lot)
    _record_sale(as_("president"), lot, new_buyer)
    return lot, old


@pytest.mark.scenario("capital_contribution.seller_credit")
@pytest.mark.parametrize("who", personas("capital_contribution.seller_credit", D.ALLOWED))
def test_the_sold_homes_page_names_the_sellers_credit_with_a_refund_link(
    world, as_, sold_with_credit, who
):
    lot, old = sold_with_credit
    response = as_(who).get(reverse("lot_detail", args=[lot.pk]))
    assert response.status_code == 200
    page = response.content.decode()
    assert 'data-testid="capital-contributions"' in page
    assert f"Seller has {dollars(M)} credit" in page
    assert f"?kind=refund&amp;account={old.pk}" in page


@pytest.mark.scenario("capital_contribution.seller_credit", persona="auditor")
def test_the_auditor_reads_the_contribution_but_is_offered_no_refund(world, as_, sold_with_credit):
    lot, _old = sold_with_credit
    page = as_("auditor").get(reverse("lot_detail", args=[lot.pk])).content.decode()
    assert 'data-testid="capital-contributions"' in page  # capital_contribution.view
    assert 'data-testid="seller-credit"' not in page  # no disbursement.propose


@pytest.mark.scenario("capital_contribution.seller_credit")
@pytest.mark.parametrize("who", personas("capital_contribution.seller_credit", "404"))
def test_nobody_else_opens_the_sold_homes_page(world, signed, sold_with_credit, who):
    lot, _old = sold_with_credit
    refused(signed(who).get(reverse("lot_detail", args=[lot.pk])), 404, who)
