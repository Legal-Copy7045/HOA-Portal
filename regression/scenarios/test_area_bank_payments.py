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
import json
import re
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import decisions_bank_payments as D
from regression.scenarios import personas as P
from regression.scenarios import variants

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
        # Owner 2026-12-15: the amount changes only by a board resolution.
        "resolution_ref": "Resolution P-1",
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
    assert dues.amount_with_citation(nxt.year, nxt.month) == (
        26_000,
        "Resolution P-1; Board minutes (persona)",
    )
    rate = _rates().objects.latest("id")
    assert (rate.source, rate.amount_cents, rate.effective_month) == (RateSource.RULE, 26_000, nxt)
    [event] = effects.audit("ledger.assessment_scheduled")
    assert event.actor_id == world.user(who).pk
    assert event.metadata["amount_cents"] == 26_000 and event.metadata["source"] == "rule"
    page = client.get(reverse("community_settings")).content.decode()
    scheduled = page.split('data-testid="dues-scheduled"', 1)[1][:1500]
    assert "$260.00" in scheduled and f"{nxt:%B %Y}" in scheduled


@pytest.mark.scenario("dues.schedule_typed", persona="president")
def test_no_new_monthly_amount_without_a_board_resolution(world, signed, effects):
    # Owner 2026-12-15: the homeowners' amount changes only when the board
    # adopts a resolution to change it.
    from community.models import GoverningRule

    client = signed("president")
    data = {
        "key": "dues.monthly_cents",
        "value": "260.00",
        "citation": "Board minutes (persona)",
        "confirm": "yes",
    }
    with nothing_happens(effects, _rates(), GoverningRule):
        assert client.post(reverse("community_rule_save"), data).status_code == 302


@pytest.mark.scenario("dues.schedule_cancel", persona="president")
def test_no_cancellation_without_a_board_resolution(world, signed, effects, scheduled_rate):
    from ledger.models import AssessmentRateCancel

    client = signed("president")
    url = reverse("dues_schedule_cancel", args=[scheduled_rate.pk])
    with nothing_happens(effects, AssessmentRateCancel):
        assert client.post(url, {"reason": "No resolution (persona)"}).status_code == 302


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
            amount_cents=27_000,
            citation="x",
            effective_month=gone,
            resolution_ref="Resolution 2026-11",
            actor=world.user("treasurer"),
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
        amount_cents=26_000,
        citation="Board minutes (persona)",
        resolution_ref="Resolution 2026-11",
        actor=world.user("president"),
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
    assert (
        client.post(
            url, {"reason": "Restating the budget (persona)", "resolution_ref": "Resolution P-1"}
        ).status_code
        == 302
    )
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
    client.post(url, {"reason": "First (persona)", "resolution_ref": "Resolution P-1"})
    client.post(url, {"reason": "Second (persona)", "resolution_ref": "Resolution P-2"})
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
        resolution_ref="Resolution 2026-11",
        actor=world.user("treasurer"),
    )
    client = signed("president")
    with nothing_happens(effects, AssessmentRateCancel):
        response = client.post(
            reverse("dues_schedule_cancel", args=[started.pk]),
            {"reason": "too late", "resolution_ref": "Resolution P-3"},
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
    # Owner 2026-12-12: a draft needing less than today's amount keeps it
    # unless the board unticks the box; this scene is about a new amount.
    bv.set_keep_current(budget, False, actor=world.user("president"))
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
def test_people_without_an_account_of_their_own_have_no_my_account(
    world, effects, signed, pond_levy, who
):
    client = signed(who)
    with nothing_happens(effects):
        refused(client.get(reverse("my_account")), 403, who)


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
    # Fixed in 0.85.0 (found by this walk): recorded with no person, as its ledger lines.
    from core.scoping import system_access
    from ledger.models_capital import CapitalContribution

    with system_access("persona: the recorded sale"):
        assert CapitalContribution.objects.get(lot=lot).recorded_by is None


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
def test_nobody_else_opens_the_sold_homes_page(world, effects, signed, sold_with_credit, who):
    lot, _old = sold_with_credit
    client = signed(who)
    with nothing_happens(effects):
        refused(client.get(reverse("lot_detail", args=[lot.pk])), 404, who)


# ==========================================================================================
# Finance overview (finance_overview), its bank tiles (bank_position_053) and the one money
# source (one_money_055, D147)
# ==========================================================================================

EXTERNAL_ID = "SF-ACT-PERSONA-0101"  # a fictional SimpleFIN account id


@pytest.fixture
def banks(world):
    """``banks(feed_cents=None)``: the association's two accounts in the books
    (operating checking on a SimpleFIN feed, reserve savings by statement
    files; fictional, last four only). Scene setting: accounts are set up on
    Accounting setup, the books area's walk."""
    from core import features
    from core.policy import SYSTEM
    from ledger.bankfeeds.models import FeedConnection, SimpleFINAccount
    from ledger.books import funds
    from ledger.books.models import Fund
    from ledger.models import AccountingSetup, BankConnection

    def go(feed_cents=None):
        board = world.user("president")
        funds.ensure_default_categories()
        setup = AccountingSetup.get()
        setup.opening_cash_on = today() - datetime.timedelta(days=120)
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
            provider="file",
            display_name="Reserve savings",
            account_last_four="0202",
            created_by=board,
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
                balance_on=today() - datetime.timedelta(days=1),
            )
        return {"op": op, "rs": rs, "feed": source}

    return go


def _overview(client):
    response = client.get(reverse("finance_overview"))
    assert response.status_code == 200
    return response


@pytest.mark.scenario("finance.overview")
@pytest.mark.parametrize("who", personas("finance.overview", D.ALLOWED))
def test_finance_readers_see_the_cards_their_permissions_open(world, as_, who):
    from core import policy
    from ledger import finance_overview

    response = _overview(as_(who))
    labels = {c["label"] for g in response.context["groups"] for c in g["cards"]}
    groups = policy.roles_for(world.user(who)).groups
    for card in finance_overview.CARDS:
        if card.label in labels:
            assert policy.PERMISSIONS[card.permission] & groups, f"{who}: {card.label}"
    if who in P.BOARD:
        assert "Resale certificates" in labels
    html = response.content.decode()
    # Association totals only: no home's address on the page.
    for lot in world.lots.values():
        assert lot.street_address not in html


@pytest.mark.scenario("finance.overview")
@pytest.mark.parametrize("who", personas("finance.overview", "403"))
def test_nobody_else_opens_the_finance_overview(world, effects, signed, who):
    client = signed(who)
    with nothing_happens(effects):
        refused(client.get(reverse("finance_overview")), 403, who)


@pytest.mark.scenario("finance.bank_tiles")
@pytest.mark.parametrize("who", personas("finance.bank_tiles", D.ALLOWED))
def test_bank_tiles_show_the_banks_figure_last_four_only_and_links_by_role(world, as_, banks, who):
    from ledger import bank_position

    banks(feed_cents=100_000)
    response = _overview(as_(who))
    rows = {r["name"]: r for r in response.context["bank"]["accounts"]}
    op, rs = rows["Operating checking"], rows["Reserve savings"]
    assert (op["bank"].cents, op["bank"].source) == (100_000, bank_position.FEED)
    assert rs["bank"] is None
    html = response.content.decode()
    assert "Operating checking ··0101" in html and "Reserve savings ··0202" in html
    assert EXTERNAL_ID not in html and "No balance from the bank yet" in html
    head = html.split("<h1>")[1]
    assert (reverse("bank_connect") in head) is (who in P.BOARD)  # connecting is the board's
    imports = reverse("bank_feed") + "#import-statement" in head
    assert imports is (who != "auditor")  # the auditor reads only


@pytest.mark.scenario("finance.bank_tiles")
@pytest.mark.parametrize("who", personas("finance.bank_tiles", "403"))
def test_nobody_else_sees_the_bank_tiles(world, effects, signed, banks, who):
    banks(feed_cents=100_000)
    client = signed(who)
    with nothing_happens(effects):
        response = client.get(reverse("finance_overview"))
        refused(response, 403, who)
    assert b"0101" not in response.content


def _typed_reserve(world, cents=4_200_000):
    """The reserve as typed on the reserve plan before the books start. Scene
    setting: the reserve plan's settings are the reserves area's walk."""
    from core import features
    from core.policy import SYSTEM
    from ledger import reserve_plan

    features.set_feature("books", False, actor=SYSTEM)
    features.set_feature("reserves", True, actor=SYSTEM)
    features.set_feature("owner_finance_dashboard", True, actor=SYSTEM)
    reserve_plan.save_settings(
        starting_balance_cents=cents,
        balance_as_of=today().replace(month=1, day=1),
        annual_contribution_cents=1_500_000,
        inflation_bp=0,
        interest_bp=150,
        horizon_years=10,
        actor=world.user("treasurer"),
    )


TYPED = "Typed, before the books started"


@pytest.mark.scenario("finance.one_money")
@pytest.mark.parametrize("who", personas("finance.one_money", D.ALLOWED))
def test_before_the_books_the_overview_reads_the_typed_reserve_so_labelled(world, as_, who):
    from ledger import money

    _typed_reserve(world)
    position = money.position(today())  # read only: the one source the pages read
    assert (position.source, position.reserve) == (money.TYPED, 4_200_000)
    html = _overview(as_(who)).content.decode()
    source = html.split('data-testid="money-source"', 1)[1][:600]
    assert TYPED in source
    assert "$42,000.00" in html


@pytest.mark.scenario("finance.one_money")
@pytest.mark.parametrize("who", personas("finance.one_money", D.ALLOWED))
def test_reconcile_before_the_books_says_so_and_records_nothing(world, signed, effects, who):
    from core import features
    from core.policy import SYSTEM
    from ledger.models import AccountingSetup, BankReconciliation

    features.set_feature("books", True, actor=SYSTEM)
    AccountingSetup.objects.update(opening_cash_on=None)
    client = signed(who)
    page = client.get(reverse("reconcile")).content.decode()
    assert 'data-testid="books-not-started"' in page
    # 0.89.0 (walk findings): the setup link only for those who may start the books;
    # the auditor, who reads the page, gets the plain words, not a link that refuses.
    assert ("?tab=setup" in page) == (who != "auditor"), who
    with nothing_happens(effects, BankReconciliation):
        response = client.post(reverse("reconcile"), {"statement_date": today().isoformat()})
        # The auditor reads it but posts nothing (accounting.manage).
        assert response.status_code == (403 if who == "auditor" else 302), who


@pytest.mark.scenario("finance.one_money")
@pytest.mark.parametrize("who", personas("finance.one_money", "403"))
def test_nobody_else_opens_reconcile(world, effects, signed, who):
    client = signed(who)
    with nothing_happens(effects):
        refused(client.get(reverse("reconcile")), 403, who)


@pytest.mark.scenario("finance.one_money_owners")
@pytest.mark.parametrize("who", personas("finance.one_money_owners", D.ALLOWED))
def test_budget_and_money_reads_the_same_typed_reserve_with_totals_only(world, as_, who):
    _typed_reserve(world)
    response = as_(who).get(reverse("owner_budget"))
    assert response.status_code == 200
    html = response.content.decode()
    assert "$42,000.00" in html and TYPED in html
    for lot in world.lots.values():
        assert lot.street_address not in html  # association totals, never a home


@pytest.mark.scenario("finance.one_money_owners")
@pytest.mark.parametrize("who", personas("finance.one_money_owners", "403"))
def test_budget_and_money_is_not_for_people_without_an_account(world, effects, signed, who):
    _typed_reserve(world)
    client = signed(who)
    with nothing_happens(effects):
        refused(client.get(reverse("owner_budget")), 403, who)


@pytest.mark.scenario("finance.one_money_owners", persona="sole_owner")
def test_the_resale_certificate_the_owner_asks_for_states_the_same_labelled_reserve(
    world, effects, as_
):
    """The owner asks for a resale certificate on Resale; the manager opens the
    draft certificate (PDF); it reads the typed reserve, labelled, and every
    68 Pa.C.S. 5407(a) item; another owner never reaches it."""
    from core.tests.pdftext import pdf_text
    from ledger.models import ResaleRequest

    _typed_reserve(world)
    lot = world.lots["sole_owner"]
    response = as_("sole_owner").post(
        reverse("resales"), {"lot": lot.pk, "requester_name": "Seller (persona)"}
    )
    assert response.status_code == 302
    req = ResaleRequest.objects.unscoped("persona").latest("id")
    assert req.lot_id == lot.pk
    pdf = as_("manager").get(reverse("resale_pdf", args=[req.pk]))
    assert pdf.status_code == 200 and pdf["Content-Type"].startswith("application/pdf")
    text = " ".join(pdf_text(pdf.content).split())
    assert "42,000.00" in text and TYPED.lower() in text.lower()
    # 0.89.0 (D192): the reserve's source is one plain clause in item 5.
    assert "typed figures, before the books started" in text
    for n in range(1, 18):
        assert f"{n}. " in text, n
    assert world.lots["arrears_owner"].street_address not in text
    other = as_("joint_a")
    with nothing_happens(effects):
        refused(other.get(reverse("resale_pdf", args=[req.pk])), 404, "joint_a")


# ==========================================================================================
# Finance quick fixes (finance_quickfix_055)
# ==========================================================================================


BREAKDOWN = f"{dollars(ARREARS)} = {dollars(3 * M)} assessments + $25.00"


@pytest.mark.scenario("finance.quickfix_owner_words", persona="arrears_owner")
def test_the_arrears_owner_sees_charge_numbers_and_what_the_amount_due_is_made_of(world, as_):
    html = as_("arrears_owner").get(reverse("my_account")).content.decode()
    assert re.search(r"Charge \d{4}-\d{2}", html)
    made_of = html.split('data-testid="due-made-of"', 1)[1][:300]
    assert BREAKDOWN in made_of


@pytest.mark.scenario("finance.quickfix_owner_words")
@pytest.mark.parametrize("who", personas("finance.quickfix_owner_words", D.ALLOWED))
def test_my_account_never_calls_an_owner_charge_an_invoice_nor_shows_anothers_arrears(
    world, as_, who
):
    response = as_(who).get(reverse("my_account"))
    assert response.status_code == 200
    html = response.content.decode()
    assert all(lot.street_address in html for lot in world[who].lots)  # one's own homes
    assert 'data-testid="statement-recent"' in html
    assert not re.search(r"Invoice \d{4}-\d{2}", html)
    if who != "arrears_owner":
        assert BREAKDOWN not in html and 'data-testid="due-made-of"' not in html


@pytest.mark.scenario("finance.quickfix_owner_words")
@pytest.mark.parametrize("who", personas("finance.quickfix_owner_words", "403"))
def test_people_without_an_account_get_no_charges_page(world, effects, signed, who):
    client = signed(who)
    with nothing_happens(effects):
        refused(client.get(reverse("my_account")), 403, who)


@pytest.mark.scenario("finance.quickfix_home_account")
@pytest.mark.parametrize("who", personas("finance.quickfix_home_account", D.ALLOWED))
def test_the_home_account_shows_the_balance_after_each_entry_and_one_payment_control(
    world, as_, who
):
    response = as_(who).get(reverse("lot_ledger", args=[world.lots["arrears_owner"].pk]))
    assert response.status_code == 200
    html = response.content.decode()
    assert '<th class="num">Balance</th>' in html
    assert f'data-label="Balance">{dollars(ARREARS)}</td>' in html
    if who == "auditor":
        assert "Record payments</a>" not in html  # read only
    else:
        assert html.count("Record payments</a>") == 1 and 'data-testid="several-homes"' in html


@pytest.mark.scenario("finance.quickfix_home_account")
@pytest.mark.parametrize("who", personas("finance.quickfix_home_account", "403"))
def test_nobody_else_opens_a_home_account(world, effects, signed, who):
    client = signed(who)
    with nothing_happens(effects):
        response = client.get(reverse("lot_ledger", args=[world.lots["arrears_owner"].pk]))
        refused(response, 403, who)
    assert world.lots["arrears_owner"].street_address not in response.content.decode()


@pytest.fixture
def check_to_deposit(world):
    """A $123.45 check received today on the arrears owner's home. Scene
    setting: Record payments is the payments-received area's walk."""
    from ledger import services as ledger

    return ledger.record_payment(
        lot=world.lots["arrears_owner"],
        amount_cents=12_345,
        received_on=today(),
        reference="PERSONA-DEP",
        actor=world.user("manager"),
    )


@pytest.mark.scenario("finance.quickfix_deposits")
@pytest.mark.parametrize("who", personas("finance.quickfix_deposits", D.ALLOWED))
def test_payments_to_deposit_start_unticked_and_nothing_ticked_records_nothing(
    world, signed, effects, check_to_deposit, who
):
    from ledger.models import DepositBatch

    client = signed(who)
    html = client.get(reverse("accounting")).content.decode()
    section = html.split("<h2>Payments to deposit</h2>")[1].split("</section>")[0]
    assert 'data-cents="12345"' in section and " checked" not in section
    assert "data-tick-all" in section and "data-tick-total" in section
    with nothing_happens(effects, DepositBatch):
        client.post(
            reverse("accounting"), {"section": "deposit", "deposited_on": today().isoformat()}
        )


@pytest.mark.scenario("finance.quickfix_deposits", persona="treasurer")
def test_a_ticked_check_is_deposited_once_with_its_amount(world, signed, check_to_deposit):
    from ledger.models import DepositBatch

    signed("treasurer").post(
        reverse("accounting"),
        {
            "section": "deposit",
            "deposited_on": today().isoformat(),
            "entries": [check_to_deposit.pk],
        },
    )
    batch = DepositBatch.objects.latest("id")
    assert batch.total_cents == 12_345 and isinstance(batch.total_cents, int)


@pytest.mark.scenario("finance.quickfix_deposits")
@pytest.mark.parametrize("who", personas("finance.quickfix_deposits", "403"))
def test_nobody_else_records_a_deposit(world, signed, effects, check_to_deposit, who):
    from ledger.models import DepositBatch

    client = signed(who)
    with nothing_happens(effects, DepositBatch):
        response = client.post(
            reverse("accounting"),
            {
                "section": "deposit",
                "deposited_on": today().isoformat(),
                "entries": [check_to_deposit.pk],
            },
        )
        refused(response, 403, who)


@pytest.mark.scenario("finance.quickfix_tax_card")
@pytest.mark.parametrize("who", personas("finance.quickfix_tax_card", D.ALLOWED))
def test_the_tax_card_says_a_passed_filing_was_not_marked_filed(world, as_, who):
    from ledger.books import tax
    from operations.models import ComplianceItem

    due = today() - datetime.timedelta(days=30)
    ComplianceItem.objects.create(
        title=tax.DEADLINES[0][0], category="tax", due_on=due, recurrence="annual"
    )
    html = _overview(as_(who)).content.decode()
    assert f"Form 1120-H was due {due:%b} {due.day}, {due.year}: not marked filed." in html


@pytest.mark.scenario("finance.quickfix_tax_card", persona="manager")
def test_the_managers_overview_has_no_tax_card(world, as_):
    html = _overview(as_("manager")).content.decode()
    assert "Form 1120-H" not in html


@pytest.mark.scenario("finance.quickfix_tax_card")
@pytest.mark.parametrize("who", personas("finance.quickfix_tax_card", "403"))
def test_nobody_else_sees_the_tax_card(world, effects, signed, who):
    client = signed(who)
    with nothing_happens(effects):
        refused(client.get(reverse("finance_overview")), 403, who)


# ==========================================================================================
# Bank feed (bankfeeds): pages by role, statement import, reversal, matching, SimpleFIN
# ==========================================================================================

ACCOUNT_NUMBER = "999900000303"  # fictional, in the OFX file only


def _ofx(last_four="0303", day=None) -> bytes:
    """A fictional OFX statement for last month: a $450.00 deposit and check 1001
    for $2,500.00, closing at $12,000.00."""
    d = (day or last_month_end() - datetime.timedelta(days=5)).strftime("%Y%m%d")
    number = ACCOUNT_NUMBER[:-4] + last_four
    return f"""OFXHEADER:100
DATA:OFXSGML
VERSION:102
CHARSET:1252

<OFX>
<BANKMSGSRSV1><STMTTRNRS><TRNUID>1<STMTRS><CURDEF>USD
<BANKACCTFROM><BANKID>000000000<ACCTID>{number}<ACCTTYPE>CHECKING</BANKACCTFROM>
<BANKTRANLIST><DTSTART>{d}<DTEND>{d}
<STMTTRN><TRNTYPE>CREDIT<DTPOSTED>{d}<TRNAMT>450.00<FITID>P1<NAME>PERSONA DEPOSIT</STMTTRN>
<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>{d}<TRNAMT>-2,500.00<FITID>P2<NAME>CHECK 1001</STMTTRN>
</BANKTRANLIST>
<LEDGERBAL><BALAMT>12000.00<DTASOF>{d}</LEDGERBAL>
</STMTRS></STMTTRNRS></BANKMSGSRSV1>
</OFX>
""".encode()


@pytest.fixture
def file_account(world):
    """``file_account(last_four)``: an association account fed by statement
    files. Scene setting: adding an account is a one-line form walked below."""
    from core import features
    from core.policy import SYSTEM
    from ledger.bankfeeds import services

    def go(last_four="0303"):
        features.set_feature("bank_feeds", True, actor=SYSTEM)
        return services.add_file_account(
            display_name="Operating (persona)",
            last_four_digits=last_four,
            actor=world.user("president"),
        )

    return go


def _upload(client, conn, data, name="statement.ofx"):
    from django.core.files.uploadedfile import SimpleUploadedFile

    return client.post(
        reverse("bank_import"), {"account": conn.pk, "file": SimpleUploadedFile(name, data)}
    )


def _commit(client, imp):
    lines = [x.pk for x in imp.lines.filter(include=True)]
    return client.post(
        reverse("bank_import_review", args=[imp.pk]),
        {"action": "commit", "line": lines, "confirm_warnings": "1"},
    )


def _imports():
    from ledger.bankfeeds.models import StatementImport

    return StatementImport


def _bank_models():
    from ledger.bankfeeds.models import StatementImport
    from ledger.models import BankConnection, BankMatch, BankTransaction

    return (StatementImport, BankTransaction, BankMatch, BankConnection)


@pytest.mark.scenario("bank_feed.pages")
@pytest.mark.parametrize("who", personas("bank_feed.pages", D.ALLOWED))
def test_finance_readers_open_the_bank_feed_with_the_actions_their_role_has(
    world, as_, file_account, who
):
    file_account()
    response = as_(who).get(reverse("bank_feed"))
    assert response.status_code == 200
    html = response.content.decode()
    assert "Operating (persona)" in html
    assert ("Import a statement" in html) is (who != "auditor")  # the auditor reads only
    assert ("Disconnect" in html) is (who in P.BOARD)  # connecting is the board's


@pytest.mark.scenario("bank_feed.pages")
@pytest.mark.parametrize("who", personas("bank_feed.pages", "403"))
def test_nobody_else_opens_or_changes_the_bank_feed(world, signed, effects, file_account, who):
    conn = file_account()
    client = signed(who)
    refused(client.get(reverse("bank_feed")), 403, who)
    with nothing_happens(effects, *_bank_models()):
        for name in ("bank_sync", "bank_disconnect"):
            refused(client.post(reverse(name, args=[conn.pk])), 403, f"{who} {name}")
        refused(_upload(client, conn, _ofx()), 403, who)
        refused(client.post(reverse("bank_account_add"), {"display_name": "X"}), 403, who)


@pytest.mark.scenario("bank_feed.statement_import")
@pytest.mark.parametrize("who", personas("bank_feed.statement_import", D.ALLOWED))
def test_a_statement_is_previewed_committed_once_and_audited_without_descriptions(
    world, signed, effects, file_account, who
):
    from ledger.models import BankTransaction

    conn = file_account()
    client = signed(who)
    assert _upload(client, conn, _ofx()).status_code == 302
    imp = _imports().objects.latest("id")
    assert imp.status == "preview"
    assert not BankTransaction.objects.filter(connection=conn).exists()  # nothing until confirmed
    _commit(client, imp)
    imp.refresh_from_db()
    assert imp.status == "committed" and imp.closing_cents == 1_200_000
    lines = BankTransaction.objects.filter(connection=conn).order_by("amount_cents")
    assert [(x.amount_cents, x.source) for x in lines] == [(-250_000, "ofx"), (45_000, "ofx")]
    # The same file again adds nothing.
    _upload(client, conn, _ofx())
    _commit(client, _imports().objects.latest("id"))
    assert BankTransaction.objects.filter(connection=conn).count() == 2
    events = effects.audit("bank_feed.imported")
    assert [e.metadata["new"] for e in events] == [2, 0]
    assert {e.actor_id for e in events} == {world.user(who).pk}
    dumped = json.dumps([e.metadata for e in effects.audit()])
    for secret in ("PERSONA DEPOSIT", "CHECK 1001", ACCOUNT_NUMBER):
        assert secret not in dumped
    assert ACCOUNT_NUMBER not in client.get(reverse("bank_feed")).content.decode()


@pytest.mark.scenario("bank_feed.statement_import", persona="treasurer")
def test_a_statement_for_another_account_is_refused_and_stores_nothing(world, signed, file_account):
    from ledger.models import BankTransaction

    conn = file_account(last_four="0000")
    _upload(signed("treasurer"), conn, _ofx(last_four="0303"))
    assert not BankTransaction.objects.filter(connection=conn).exists()
    assert not _imports().objects.filter(connection=conn, status="committed").exists()


@pytest.mark.scenario("bank_feed.statement_import")
@pytest.mark.parametrize("who", personas("bank_feed.statement_import", "403"))
def test_nobody_else_imports_a_statement(world, signed, effects, file_account, who):
    conn = file_account()
    client = signed(who)
    with nothing_happens(effects, *_bank_models()):
        refused(_upload(client, conn, _ofx()), 403, who)


@pytest.fixture
def committed_import(world, as_, file_account):
    """Last month's statement imported and committed by the manager on the pages."""

    def go():
        conn = file_account()
        _upload(as_("manager"), conn, _ofx())
        imp = _imports().objects.latest("id")
        _commit(as_("manager"), imp)
        imp.refresh_from_db()
        assert imp.status == "committed"
        return conn, imp

    return go


REVERSE_REASON = "Wrong month's statement (persona)"


def _reversal(client, imp, action):
    return client.post(
        reverse("bank_import_review", args=[imp.pk]), {"action": action, "reason": REVERSE_REASON}
    )


@pytest.mark.scenario("bank_feed.reversal")
@pytest.mark.parametrize("who", personas("bank_feed.reversal", D.ALLOWED))
def test_the_manager_asks_and_a_board_member_reverses_an_import(
    world, as_, effects, committed_import, who
):
    from django.db import DatabaseError, connection, transaction

    from ledger.bankfeeds import reversal, services
    from ledger.bankfeeds.models import ImportBatch
    from ledger.models import BankTransaction

    conn, imp = committed_import()
    batch = ImportBatch.objects.get(statement=imp)
    effects.mark()
    reverser = who if who in P.BOARD else "treasurer"
    assert _reversal(as_("manager"), imp, "request_reversal").status_code == 302
    assert [r.reason for r in reversal.open_requests()] == [REVERSE_REASON]
    if who == "manager":
        # The manager may only ask.
        refused(_reversal(as_("manager"), imp, "reverse"), 403, who)
        assert not reversal.is_reversed(batch)
    _reversal(as_(reverser), imp, "reverse")
    assert reversal.is_reversed(batch)
    assert not services.live_lines().filter(connection=conn).exists()  # voided: count nowhere
    assert BankTransaction.objects.filter(connection=conn).count() == 2  # kept as evidence
    [event] = effects.audit("bank_feed.import_reversed")
    assert event.actor_id == world.user(reverser).pk and event.metadata["lines"] == 2
    assert REVERSE_REASON not in json.dumps([e.metadata for e in effects.audit()])
    # A second reversal is refused; the records are append-only in the database.
    _reversal(as_("director"), imp, "reverse")
    assert effects.audit("bank_feed.import_reversed") == [event]
    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("DELETE FROM ledger_importreversal")


@pytest.mark.scenario("bank_feed.reversal")
@pytest.mark.parametrize("who", personas("bank_feed.reversal", "403"))
def test_nobody_else_asks_for_or_makes_a_reversal(world, signed, effects, committed_import, who):
    from ledger.bankfeeds.models import ImportBatch, ImportReversal

    _conn, imp = committed_import()
    client = signed(who)
    with nothing_happens(effects, ImportBatch, ImportReversal, *_bank_models()):
        refused(_reversal(client, imp, "request_reversal"), 403, who)
        refused(_reversal(client, imp, "reverse"), 403, who)


@pytest.fixture
def deposit_and_lines(world, file_account):
    """A $40.00 check deposited with bank reference D0077, and two bank lines of
    $40.00 on that day: one carrying the reference, one without. Scene setting:
    recording and depositing payments are walked above and in the payments
    area; the bank lines come as a feed would store them."""
    from ledger import accounting as acc
    from ledger import services as ledger
    from ledger.bankfeeds import services
    from ledger.bankfeeds.base import TransactionInfo
    from ledger.models import BankTransaction

    conn = file_account()
    day = today() - datetime.timedelta(days=3)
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
    lines = {x.bank_id: x for x in BankTransaction.objects.filter(connection=conn)}
    return deposit, lines["csv:pa"], lines["csv:pb"], day


def _match(client, line, deposit):
    return client.post(
        reverse("bank_match"),
        {"action": "confirm", "line": line.pk, "kind": "deposit", "object_id": deposit.pk},
    )


@pytest.mark.scenario("bank_feed.matching")
@pytest.mark.parametrize("who", personas("bank_feed.matching", D.ALLOWED))
def test_a_deposit_is_matched_only_by_its_reference_and_keeps_its_date(
    world, signed, effects, deposit_and_lines, who
):
    from ledger.bankfeeds import matching
    from ledger.models import BankMatch

    deposit, plain, referenced, day = deposit_and_lines
    rows = {r["line"].bank_id: r["candidates"] for r in matching.suggestions()}  # the page's list
    assert rows["csv:pa"] == []
    assert [(c.kind, c.object_id) for c in rows["csv:pb"]] == [("deposit", deposit.pk)]
    client = signed(who)
    with nothing_happens(effects, BankMatch):
        _match(client, plain, deposit)  # the amount alone: refused with the reason
    assert _match(client, referenced, deposit).status_code == 302
    match = matching.active_matches().get()
    assert (match.transaction_id, match.object_id) == (referenced.pk, deposit.pk)
    deposit.refresh_from_db()
    assert deposit.deposited_on == day  # a match never moves a date


@pytest.mark.scenario("bank_feed.matching")
@pytest.mark.parametrize("who", personas("bank_feed.matching", "403"))
def test_nobody_else_matches_a_bank_line(world, signed, effects, deposit_and_lines, who):
    from ledger.models import BankMatch

    deposit, _plain, referenced, _day = deposit_and_lines
    client = signed(who)
    with nothing_happens(effects, BankMatch):
        refused(_match(client, referenced, deposit), 403, who)


@pytest.fixture
def bridge(world, monkeypatch, settings):
    """SimpleFIN Bridge faked (the unit tests' FakeBridge: no network), its
    fictional Access URL as the server fallback, so no key is typed on a page."""
    from core import credentials, features
    from core.policy import SYSTEM
    from ledger.bankfeeds import simplefin
    from ledger.tests.test_simplefin import ACCESS, FakeBridge

    fake = FakeBridge()
    monkeypatch.setattr(simplefin, "transport", fake)
    settings.SIMPLEFIN_ACCESS_URL = ACCESS
    credentials.forget()
    features.set_feature("bank_feeds", True, actor=SYSTEM)
    yield fake
    credentials.forget()


def _worker(django_capture_on_commit_callbacks, client, url, data):
    """Post, then run the bank feed job the page queued, as the worker would."""
    from ledger.bankfeeds import jobs

    with (
        mock.patch("ledger.tasks.bank_feed_run.defer") as defer,
        django_capture_on_commit_callbacks(execute=True),
    ):
        response = client.post(url, data)
    for call in defer.call_args_list:
        jobs.run(**call.kwargs)
    return response


@pytest.mark.scenario("bank_feed.simplefin")
@pytest.mark.parametrize("who", personas("bank_feed.simplefin", D.ALLOWED))
def test_the_board_links_a_simplefin_account_and_the_manager_syncs_it_once(
    world, as_, effects, bridge, django_capture_on_commit_callbacks, who
):
    from ledger.bankfeeds.models import SimpleFINAccount
    from ledger.models import BankBalance, BankConnection, BankTransaction
    from ledger.tests.test_simplefin import HOST, PASSWORD, USER

    linker = who if who in P.BOARD else "treasurer"
    if who == "manager":
        refused(as_(who).get(reverse("bank_connect")), 403, who)  # linking is the board's
    connect = reverse("bank_connect")
    _worker(django_capture_on_commit_callbacks, as_(linker), connect, {"action": "refresh"})
    sf = SimpleFINAccount.objects.get(external_id="ACT-operating")
    as_(linker).post(connect, {"action": "map", "sf": sf.pk, "target": "new"})
    conn = BankConnection.objects.get(provider="simplefin", external_account_id="ACT-operating")
    assert conn.account_last_four == "0101"
    page = as_(linker).get(connect).content.decode()
    assert "Example Checking" in page
    effects.mark()
    syncer = "manager" if who == "manager" else who
    _worker(
        django_capture_on_commit_callbacks, as_(syncer), reverse("bank_sync", args=[conn.pk]), {}
    )
    lines = BankTransaction.objects.filter(connection=conn).order_by("id")
    assert [(x.amount_cents, x.source) for x in lines] == [
        (45_000, "simplefin"),
        (-1_234, "simplefin"),
    ]  # exact cents; the pending line is not stored
    assert BankBalance.objects.get(connection=conn).balance_cents == 2_500_000
    _worker(
        django_capture_on_commit_callbacks, as_(syncer), reverse("bank_sync", args=[conn.pk]), {}
    )
    assert BankTransaction.objects.filter(connection=conn).count() == 2  # stored once
    feed_page = as_(syncer).get(reverse("bank_feed")).content.decode()
    dumped = json.dumps([e.metadata for e in effects.audit()])
    for secret in (PASSWORD, USER, HOST):
        assert secret not in page and secret not in feed_page and secret not in dumped
    assert "SERVICE CHARGE" not in dumped


@pytest.mark.scenario("bank_feed.simplefin")
@pytest.mark.parametrize("who", personas("bank_feed.simplefin", "403"))
def test_nobody_else_links_or_syncs_a_bank_account(world, signed, effects, bridge, who):
    from ledger.bankfeeds import feed
    from ledger.bankfeeds.models import BankFeedFetch, SimpleFINAccount

    # Scene: the president has linked the operating account (walked above).
    feed.refresh_accounts(actor=world.user("president"))
    sf = SimpleFINAccount.objects.get(external_id="ACT-operating")
    conn = feed.map_account(sf, actor=world.user("president"))
    asked = len(bridge.calls)
    client = signed(who)
    with nothing_happens(effects, SimpleFINAccount, BankFeedFetch, *_bank_models()):
        refused(client.get(reverse("bank_connect")), 403, who)
        refused(client.post(reverse("bank_connect"), {"action": "refresh"}), 403, who)
        with mock.patch("ledger.tasks.bank_feed_run.defer") as defer:
            refused(client.post(reverse("bank_sync", args=[conn.pk])), 403, who)
        assert not defer.called  # no sync queued
    assert len(bridge.calls) == asked  # the bridge was never asked


# --- Several bank connections (bank_connections_055, D148) ----------------------------------


def _keys(client, action, **data):
    return client.post(
        reverse("keys_bank_connections"), {"check": "keys-confirmed", "action": action, **data}
    )


@pytest.mark.scenario("bank_feed.connections")
@pytest.mark.parametrize("who", personas("bank_feed.connections", D.ALLOWED))
def test_the_sysadmin_adds_and_removes_a_bank_connection_and_the_board_is_told(
    world, signed, effects, who
):
    from core import features
    from core.policy import SYSTEM
    from ledger.bankfeeds import connections
    from ledger.bankfeeds.models import FeedConnection

    features.set_feature("bank_feeds", True, actor=SYSTEM)
    client = signed(who)
    response = _keys(client, "add", name="Stripe treasury (persona)", provider="stripe_fa")
    assert response.status_code == 302
    made = FeedConnection.objects.get(name="Stripe treasury (persona)")
    assert response["Location"] == reverse("keys_service", args=[made.credential])
    [event] = effects.audit("bank_feed.connection_added")
    assert event.actor_id == world.user(who).pk
    assert event.metadata["credential"] == made.credential
    told = [m for m in effects.emails if "Stripe treasury (persona)" in m.subject]
    assert told, [m.subject for m in effects.emails]
    to = {a for m in told for a in (*m.to, *m.cc, *m.bcc)}
    assert {world[k].email for k in P.BOARD} <= to
    assert world["sole_owner"].email not in to
    _keys(client, "remove", connection=str(made.pk), confirm="on")
    assert not connections.live().filter(pk=made.pk).exists()


@pytest.mark.scenario("bank_feed.connections")
@pytest.mark.parametrize("who", personas("bank_feed.connections", "403"))
def test_nobody_but_the_sysadmin_adds_or_removes_a_bank_connection(world, signed, effects, who):
    from core import features
    from core.policy import SYSTEM
    from ledger.bankfeeds import connections
    from ledger.bankfeeds.models import FeedConnection

    features.set_feature("bank_feeds", True, actor=SYSTEM)
    # Scene: a spare connection the sysadmin added.
    spare = connections.add(
        name="Spare (persona)", provider="simplefin", actor=world.user("sysadmin")
    )
    client = signed(who)
    with nothing_happens(effects, FeedConnection):
        refused(_keys(client, "add", name="Nope", provider="stripe_fa"), 403, who)
        refused(_keys(client, "remove", connection=str(spare.pk), confirm="on"), 403, who)
    assert connections.live().filter(pk=spare.pk).exists()


# --- The automatic match takes a vendor check only by its number (auto_match_checks_062) ----


def _vendor_check(world, cents, reference, on):
    """A paid vendor invoice by check (scene setting: invoices are the payables area)."""
    from operations.models import ExpenseCategory, Invoice, InvoicePayment, Vendor

    vendor = Vendor.objects.create(name="Pond Pros (persona)", address="1 Persona Rd")
    category = ExpenseCategory.objects.get_or_create(code="5800", defaults={"name": "Repairs"})[0]
    invoice = Invoice.objects.create(
        vendor=vendor,
        number=f"I-{reference}",
        invoice_date=on,
        amount_cents=cents,
        category=category,
        state="paid",
        entered_by=world.user("manager"),
    )
    return InvoicePayment.objects.create(
        invoice=invoice,
        paid_on=on,
        method="check",
        reference=reference,
        amount_cents=cents,
        recorded_by=world.user("treasurer"),
    )


def _bank_line(conn, day, cents, text, bank_id):
    """A bank line as the feed stores it (scene setting)."""
    from ledger.models import BankTransaction

    return BankTransaction.objects.create(
        connection=conn,
        bank_id=bank_id,
        posted_on=day,
        amount_cents=cents,
        description=text,
        source="csv",
    )


TRANSFER = 1_640_000


@pytest.fixture
def reserve_transfer(world, banks):
    """$16,400.00 moved from reserve savings to checking 20 days ago, and a vendor
    check for the same amount two days later (the seed-47 simulation's case)."""
    accounts = banks()
    day = today() - datetime.timedelta(days=20)
    out = _bank_line(accounts["rs"], day, -TRANSFER, "ONLINE TRANSFER TO CHECKING", "p-out")
    into = _bank_line(accounts["op"], day, TRANSFER, "TRANSFER FROM SAVINGS", "p-in")
    payment = _vendor_check(world, TRANSFER, "5012", day + datetime.timedelta(days=2))
    return accounts, out, into, payment, day


def _code(client, line, category, memo="Reserve funds (persona)"):
    return client.post(
        reverse("books_action"),
        {"action": "code", "line": line.pk, "category": category.pk, "memo": memo},
    )


@pytest.mark.scenario("bank_feed.auto_match_checks")
@pytest.mark.parametrize("who", personas("bank_feed.auto_match_checks", D.ALLOWED))
def test_a_transfer_is_never_auto_matched_to_a_check_and_a_person_codes_both_sides(
    world, signed, effects, reserve_transfer, who
):
    from ledger.bankfeeds.matching import active_matches
    from ledger.books import coding
    from ledger.books.models import GLCategory, GLEntry

    accounts, out, into, payment, day = reserve_transfer
    # The daily books run (no page: a periodic task) matches nothing on the amount alone.
    assert coding.auto_match() == 0 and not active_matches().exists()
    assert {out.pk, into.pk} <= {x.pk for x in coding.unhandled_lines()}
    transfer = GLCategory.objects.get(key="transfer")
    client = signed(who)
    for line in (out, into):
        assert _code(client, line, transfer).status_code == 302
    assert {out.pk, into.pk} <= coding.handled_line_ids()
    entries = GLEntry.objects.filter(transaction__in=[out, into]).order_by("amount_cents")
    assert [(e.amount_cents, e.posted_on) for e in entries] == [(-TRANSFER, day), (TRANSFER, day)]
    assert len(effects.audit()) >= 2
    # The check itself is matched by the run once a bank line carries its number.
    cashed = _bank_line(
        accounts["op"], day + datetime.timedelta(days=7), -TRANSFER, "CHECK 0005012", "p-chk"
    )
    assert coding.auto_match() == 1
    match = active_matches().get()
    assert (match.transaction_id, match.object_id) == (cashed.pk, payment.pk)


@pytest.mark.scenario("bank_feed.auto_match_checks")
@pytest.mark.parametrize("who", personas("bank_feed.auto_match_checks", "403"))
def test_nobody_else_codes_a_bank_line(world, signed, effects, reserve_transfer, who):
    from ledger.books import coding
    from ledger.books.models import GLCategory, GLEntry

    _accounts, out, _into, _payment, _day = reserve_transfer
    client = signed(who)
    with nothing_happens(effects, GLEntry):
        refused(_code(client, out, GLCategory.objects.get(key="transfer")), 403, who)
    assert out.pk not in coding.handled_line_ids()


# ==========================================================================================
# Paying online: bank payments owners follow (bank_payments_owner_053), the payment panel
# (pay_panel_077), processing costs (processing_costs_b076), the saved bank (saved_bank_076)
# and Stripe differences (stripe_difference_close_070). A fake stands in for api.stripe.com
# (payments/tests/fake_stripe.py); the key is the unit tests' fictional test-mode placeholder.
# ==========================================================================================

PROCESSING = 'data-testid="bank-processing"'
PAY_NOTE = 'data-testid="pay-processing-note"'


@pytest.fixture
def stripe(world, settings, monkeypatch):
    """Online payments on, with Stripe faked (no network, no real key)."""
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


@pytest.fixture
def joint_charges(world):
    """Two open charges on the joint home: a $100.00 pond fee and a $50.00 gate
    key. Scene setting: free-form charges are posted by the system (D146)."""
    from core.policy import SYSTEM
    from ledger import services as ledger

    lot = world.lots["joint"]
    pond = ledger.post_charge(
        lot=lot, kind="other_charge", amount_cents=10_000, description="Pond fee", actor=SYSTEM
    )
    key = ledger.post_charge(
        lot=lot, kind="other_charge", amount_cents=5_000, description="Gate key", actor=SYSTEM
    )
    return pond, key


def _checkout(client, lot, method, charges, *, save=False):
    """Pay online: the hand-over page to Stripe's hosted page."""
    from payments.models import PendingCheckout

    data = {"method": method, "charge": [str(c.pk) for c in charges]}
    if save:
        data["save_bank"] = "1"
    response = client.post(reverse("pay_checkout", args=[lot.pk]), data)
    assert response.status_code == 200
    assert 'href="https://checkout.stripe.com/' in response.content.decode()
    with _sys():
        return PendingCheckout.objects.latest("id")


def _back_from_stripe(client, checkout):
    return client.get(
        reverse("pay_return", args=[checkout.pk]), {"session_id": checkout.session_id}
    )


def _state(checkout):
    from payments.models import PendingCheckout

    with _sys():
        return PendingCheckout.objects.get(pk=checkout.pk).state


def _balance(lot) -> int:
    from ledger import services as ledger

    with _sys():
        return ledger.balance(lot.pk)


@pytest.fixture
def processing_payment(world, as_, stripe, joint_charges):
    """joint_a pays the $100.00 pond fee from a bank account; Stripe says the
    debit is processing."""
    from payments.models import CheckoutState

    checkout = _checkout(as_("joint_a"), world.lots["joint"], "bank", [joint_charges[0]])
    pi_id, _charge = stripe.pay(checkout.session_id, bank=True, status="processing")
    _back_from_stripe(as_("joint_a"), checkout)
    assert _state(checkout) == CheckoutState.PROCESSING
    return checkout, pi_id


@pytest.mark.scenario("payments.bank_processing")
@pytest.mark.parametrize("who", personas("payments.bank_processing", D.ALLOWED))
def test_the_homes_people_see_its_bank_payment_still_processing(
    world, as_, processing_payment, who
):
    page = as_(who).get(reverse("my_account")).content.decode()
    note = page.split(PROCESSING, 1)[1][:700]
    assert "Bank payment of <strong>$100.00</strong> processing" in note
    assert "3\u20135 business days" in note
    form = as_(who).get(reverse("my_account"), {"option": "pay", "home": world.lots["joint"].pk})
    html = form.content.decode()
    if who == "view_only":
        assert PAY_NOTE not in html  # sees the account, cannot pay
    else:
        # The form says a payment is on its way, without blocking another.
        assert PAY_NOTE in html and "already on its way" in html


@pytest.mark.scenario("payments.bank_processing")
@pytest.mark.parametrize("who", personas("payments.bank_processing", D.HIDDEN))
def test_owners_of_other_homes_never_see_the_payment(world, as_, processing_payment, who):
    response = as_(who).get(reverse("my_account"))
    assert response.status_code == 200
    html = response.content.decode()
    assert PROCESSING not in html and "<strong>$100.00</strong> processing" not in html
    assert world.lots["joint"].street_address not in html


@pytest.mark.scenario("payments.bank_processing")
@pytest.mark.parametrize("who", personas("payments.bank_processing", "403"))
def test_people_without_an_account_of_their_own_see_no_payments(
    world, effects, signed, processing_payment, who
):
    client = signed(who)
    with nothing_happens(effects):
        refused(client.get(reverse("my_account")), 403, who)


@pytest.mark.scenario("payments.bank_processing", persona="joint_a")
def test_a_bank_payment_that_fails_before_clearing_emails_the_payer_once(
    world, effects, stripe, processing_payment
):
    from payments import sync
    from payments.models import CheckoutState

    checkout, pi_id = processing_payment
    effects.mark()
    stripe.settle_ach(pi_id, ok=False)
    sync.poll_processing()  # the 15-minute check (a periodic task, no page)
    sync.poll_processing()
    assert _state(checkout) == CheckoutState.FAILED
    failed = [m for m in effects.emails if "didn't go through" in m.subject]
    assert len(failed) == 1, [m.subject for m in effects.emails]
    assert failed[0].to == [world["joint_a"].email]
    assert "$100.00" in failed[0].body and "nothing was taken" in failed[0].body
    home = world.lots["joint"].pk
    assert f"https://portal.example.com/my-account/?option=pay&home={home}" in failed[0].body
    for other in ("joint_b", "authorized", "view_only"):
        assert not [m for m in effects.emailed(other) if "didn't go through" in m.subject]
    assert _balance(world.lots["joint"]) == 15_000  # nothing was recorded as paid
    [event] = effects.audit("payments.failed")
    assert set(event.metadata) == {"checkout_id", "code"}


@pytest.mark.scenario("payments.bank_processing", persona="authorized")
def test_a_returned_bank_payment_is_reversed_and_the_payer_emailed_once(
    world, as_, effects, stripe, joint_charges
):
    from payments import sync

    lot = world.lots["joint"]
    checkout = _checkout(as_("authorized"), lot, "bank", [joint_charges[0]])
    _pi, charge_id = stripe.pay(checkout.session_id, bank=True)
    _back_from_stripe(as_("authorized"), checkout)
    assert _balance(lot) == 5_000
    effects.mark()
    stripe.charges[charge_id]["status"] = "failed"
    sync.poll_recorded()  # the daily check (a periodic task, no page)
    sync.poll_recorded()
    returned = [m for m in effects.emails if "was returned" in m.subject]
    assert len(returned) == 1
    assert returned[0].to == [world["authorized"].email]
    assert "$100.00" in returned[0].body and "reversed on your account" in returned[0].body
    assert _balance(lot) == 15_000


# --- The payment panel and the dashboard button (pay_panel_077) -----------------------------


def _autopay_line(html: str) -> str:
    line = re.search(r'<p class="autopay-line" data-testid="autopay-line">(.*?)</p>', html, re.S)
    return line.group(1) if line else ""


@pytest.mark.scenario("payments.pay_panel")
@pytest.mark.parametrize("who", personas("payments.pay_panel", D.ALLOWED))
def test_automatic_payments_read_monthly_or_off_in_words_for_ones_own_home(world, as_, stripe, who):
    html = as_(who).get(reverse("my_account")).content.decode()
    line = _autopay_line(html)
    if who == "autopay_owner":
        assert 'tone-success" data-testid="autopay-chip">Autopay: Monthly</span>' in line
    else:
        assert 'tone-danger" data-testid="autopay-chip">Autopay: Off</span>' in line, who
        assert "Autopay: Monthly" not in html  # never another home's


@pytest.mark.scenario("payments.pay_panel")
@pytest.mark.parametrize("who", personas("payments.pay_panel", "403"))
def test_people_without_an_account_have_no_payment_panel(world, effects, signed, stripe, who):
    client = signed(who)
    with nothing_happens(effects):
        refused(client.get(reverse("my_account")), 403, who)


def _balance_card(client) -> str:
    response = client.get(reverse("home"))
    assert response.status_code == 200
    page = response.content.decode()
    assert 'data-testid="owner-balance"' in page
    return page.split('data-testid="owner-balance"', 1)[1].split("</section>", 1)[0]


@pytest.mark.scenario("payments.pay_panel", persona="arrears_owner")
def test_the_dashboard_says_pay_now_while_something_is_due(world, as_, stripe):
    card = _balance_card(as_("arrears_owner"))
    assert f"You owe {dollars(ARREARS)}." in card
    assert 'data-testid="owner-pay-now"' in card and 'data-testid="owner-see-account"' not in card


@pytest.mark.scenario("payments.pay_panel", persona="credit_owner")
def test_the_dashboard_says_my_account_when_the_credit_covers_the_next_charge(world, as_, stripe):
    card = _balance_card(as_("credit_owner"))
    assert "Your credit covers it." in card
    assert 'data-testid="owner-pay-now"' not in card and 'data-testid="owner-see-account"' in card
    assert dollars(ARREARS) not in card  # only one's own home


# --- Processing costs (processing_costs_b076) ----------------------------------------------


def _set_cost(client, value):
    return client.post(
        reverse("community_rule_save"), {"key": "payments.cost_debit_bp", "value": value}
    )


def _cost_rule():
    from community.models import GoverningRule

    return GoverningRule.objects.filter(key="payments.cost_debit_bp").order_by("-id").first()


@pytest.mark.scenario("payments.processing_costs")
@pytest.mark.parametrize("who", personas("payments.processing_costs", D.ALLOWED))
def test_a_board_member_sets_a_processing_cost_audited_by_setting_name(world, signed, effects, who):
    client = signed(who)
    assert _set_cost(client, "3.1").status_code == 302
    assert _cost_rule().value == "310"  # typed as a percent, kept in basis points
    [event] = effects.audit("community.rule_changed")
    assert event.actor_id == world.user(who).pk
    assert event.metadata == {"key": "payments.cost_debit_bp", "has_citation": False}
    _set_cost(client, "11")  # above 10%: refused, nothing changes
    assert _cost_rule().value == "310"


@pytest.mark.scenario("payments.processing_costs")
@pytest.mark.parametrize("who", personas("payments.processing_costs", "403"))
def test_nobody_off_the_board_sets_a_processing_cost(world, signed, effects, who):
    from community.models import GoverningRule

    client = signed(who)
    with nothing_happens(effects, GoverningRule):
        refused(_set_cost(client, "3"), 403, who)


def _pay_cards(html: str) -> list[str]:
    return re.findall(r'<form[^>]*class="stat pay-method".*?</form>', html, re.S)


def _show_costs(on=True):
    """The board's "Show HOA costs to payers" switch (scene setting; the board's
    page is walked in payments.processing_costs)."""
    from community import services as community
    from core.policy import SYSTEM
    from payments import costs

    community.set_rule(key=costs.SHOW_RULE, value="true" if on else "false", actor=SYSTEM)


@pytest.mark.scenario("payments.cost_cards")
@pytest.mark.parametrize("who", personas("payments.cost_cards", D.ALLOWED))
def test_payers_see_hoa_costs_under_each_pay_button_and_one_cheapest_badge(
    world, as_, stripe, joint_charges, who
):
    import html as html_lib

    _show_costs()
    response = as_(who).get(reverse("pay_online", args=[world.lots["joint"].pk]), follow=True)
    page = html_lib.unescape(response.content.decode())
    assert "Choose how to pay $150.00" in page
    cards = _pay_cards(page)
    costs = ("HOA costs: $1.20", "HOA costs: $4.65", "HOA costs: $4.78")  # bank, debit, credit
    assert len(cards) == 3
    for card, cost in zip(cards, costs, strict=True):
        assert cost in card
    cheapest = [c for c in cards if 'data-testid="cheapest"' in c]
    assert len(cheapest) == 1 and "Bank account" in cheapest[0]


@pytest.mark.scenario("payments.cost_cards")
@pytest.mark.parametrize("who", personas("payments.cost_cards", "404"))
def test_owners_of_other_homes_get_404_for_this_homes_payment_cards(
    world, effects, signed, stripe, joint_charges, who
):
    client = signed(who)
    with nothing_happens(effects):
        refused(client.get(reverse("pay_online", args=[world.lots["joint"].pk])), 404, who)


@pytest.mark.scenario("payments.cost_cards")
@pytest.mark.parametrize("who", personas("payments.cost_cards", "403"))
def test_people_who_cannot_pay_get_no_payment_cards(
    world, effects, signed, stripe, joint_charges, who
):
    client = signed(who)
    with nothing_happens(effects):
        refused(client.get(reverse("pay_online", args=[world.lots["joint"].pk])), 403, who)


# --- Pay from a saved bank (saved_bank_076) -------------------------------------------------


@pytest.fixture
def saved_bank(world, as_, effects, stripe, joint_charges):
    """joint_a pays the pond fee from a bank with "Save this bank" ticked; the
    payment clears and the bank is kept."""
    from payments.models import CheckoutState

    lot = world.lots["joint"]
    checkout = _checkout(as_("joint_a"), lot, "bank", [joint_charges[0]], save=True)
    stripe.pay(checkout.session_id, bank=True, bank_name="CHASE")
    effects.mark()
    _back_from_stripe(as_("joint_a"), checkout)
    assert _state(checkout) == CheckoutState.PAID
    return joint_charges


def _saved_events():
    from payments.models import SavedBankEvent

    with _sys():
        return list(SavedBankEvent.objects.order_by("id"))


def _intents(stripe):
    return [c for c in stripe.posts() if c["path"] == "/v1/payment_intents"]


def _hub(client, lot) -> str:
    from payments import hub

    return client.get(hub.option_url(lot.pk, hub.PAY, all=1)).content.decode()


@pytest.mark.scenario("payments.saved_bank", persona="joint_a")
def test_saving_a_bank_records_it_tells_the_payer_and_offers_it_to_them(
    world, as_, effects, saved_bank
):
    from payments.models import SavedBankKind

    [event] = _saved_events()
    assert (event.kind, event.bank_name, event.user_id) == (
        SavedBankKind.SAVED,
        "CHASE",
        world.user("joint_a").pk,
    )
    [audit] = effects.audit("payments.saved_bank_saved")
    assert set(audit.metadata) == {
        "lot_id",
        "account_id",
        "checkout_id",
        "saved_bank_id",
        "replaced",
    }
    told = effects.emailed("joint_a")
    assert any("CHASE" in (m.subject + m.body) for m in told), [m.subject for m in told]
    for other in ("joint_b", "authorized", "view_only"):
        assert not effects.emailed(other)
    page = _hub(as_("joint_a"), world.lots["joint"])
    assert 'data-testid="pay-saved-bank"' in page and "from CHASE ••6789" in page


@pytest.mark.scenario("payments.saved_bank", persona="joint_a")
def test_the_saver_pays_from_the_saved_bank_after_confirming_the_debit(
    world, as_, effects, stripe, saved_bank
):
    from payments import saved_bank as saved
    from payments import sync
    from payments.models import CheckoutState, PendingCheckout

    _pond, key = saved_bank
    lot = world.lots["joint"]
    url = reverse("pay_saved_bank", args=[lot.pk])
    [event] = _saved_events()
    confirm = as_("joint_a").post(url, {"charge": [str(key.pk)]})
    assert confirm.status_code == 200 and "debit $50.00 once" in confirm.content.decode()
    assert _intents(stripe) == []  # nothing is sent before the authorization is ticked
    stripe.outcomes[event.payment_method_id] = ["processing"]
    effects.mark()
    response = as_("joint_a").post(url, {"charge": [str(key.pk)], "confirm": "1", "authorize": "1"})
    assert response.status_code == 302
    with _sys():
        checkout = PendingCheckout.objects.latest("id")
    [post] = _intents(stripe)
    assert post["body"]["amount"] == "5000"
    assert post["body"]["payment_method"] == event.payment_method_id
    assert post["headers"]["Idempotency-Key"] == saved.idempotency_key(checkout)
    assert checkout.state == CheckoutState.PROCESSING and _balance(lot) == 5_000
    stripe.settle_ach(stripe.intents[checkout.payment_intent_id]["id"])
    sync.poll_processing()  # the 15-minute check
    assert _state(checkout) == CheckoutState.PAID and _balance(lot) == 0
    assert effects.audit("payments.saved_bank_debit_started")


@pytest.mark.scenario("payments.saved_bank")
@pytest.mark.parametrize("who", ["joint_b", "authorized"])
def test_another_payer_sees_a_short_line_never_pays_from_it_and_may_remove_it(
    world, as_, effects, stripe, saved_bank, who
):
    from payments.models import SavedBankKind

    _pond, key = saved_bank
    lot = world.lots["joint"]
    page = _hub(as_(who), lot)
    assert "saved by another payer" in page and 'data-testid="pay-saved-bank"' not in page
    response = as_(who).post(
        reverse("pay_saved_bank", args=[lot.pk]),
        {"charge": [str(key.pk)], "confirm": "1", "authorize": "1"},
    )
    assert response.status_code == 200 and _intents(stripe) == []
    effects.mark()
    assert as_(who).post(reverse("saved_bank_remove", args=[lot.pk])).status_code == 302
    removed = _saved_events()[-1]
    assert (removed.kind, removed.user_id) == (SavedBankKind.REMOVED, world.user(who).pk)
    assert effects.audit("payments.saved_bank_removed")


@pytest.mark.scenario("payments.saved_bank")
@pytest.mark.parametrize("who", personas("payments.saved_bank", "404"))
def test_owners_of_other_homes_get_404_for_the_saved_bank(
    world, signed, effects, stripe, saved_bank, who
):
    from payments.models import SavedBankEvent

    _pond, key = saved_bank
    lot = world.lots["joint"]
    client = signed(who)
    with nothing_happens(effects, SavedBankEvent):
        data = {"charge": [str(key.pk)], "confirm": "1", "authorize": "1"}
        refused(client.post(reverse("pay_saved_bank", args=[lot.pk]), data), 404, who)
        refused(client.post(reverse("saved_bank_remove", args=[lot.pk])), 404, who)
    assert _intents(stripe) == []


@pytest.mark.scenario("payments.saved_bank")
@pytest.mark.parametrize("who", personas("payments.saved_bank", "403"))
def test_people_who_cannot_pay_never_use_or_remove_the_saved_bank(
    world, signed, effects, stripe, saved_bank, who
):
    from payments.models import SavedBankEvent

    _pond, key = saved_bank
    lot = world.lots["joint"]
    client = signed(who)
    with nothing_happens(effects, SavedBankEvent):
        data = {"charge": [str(key.pk)], "confirm": "1", "authorize": "1"}
        refused(client.post(reverse("pay_saved_bank", args=[lot.pk]), data), 403, who)
        refused(client.post(reverse("saved_bank_remove", args=[lot.pk])), 403, who)
    assert _intents(stripe) == []


@pytest.mark.scenario("payments.saved_bank", persona="buyer")
def test_a_sale_ends_the_saved_bank_and_the_buyer_is_never_offered_it(
    world, as_, stripe, saved_bank
):
    from payments import saved_bank as saved
    from payments.models import SavedBankKind

    lot = world.lots["joint"]
    old = _account(lot)
    _record_sale(as_("president"), lot, world["buyer"].person)
    ended = _saved_events()[-1]
    assert (ended.kind, ended.code, ended.account_id) == (
        SavedBankKind.REMOVED,
        "ownership_ended",
        old.pk,
    )
    assert saved.current(_account(lot).pk) is None
    page = _hub(as_("buyer"), lot)
    assert "CHASE" not in page and 'data-testid="pay-saved-bank"' not in page


# --- Stripe differences (stripe_difference_close_070) ----------------------------------------

ORPHAN = "ch_test_persona_orphan"
REASON = "Test card payment left in Stripe after the test data was reset (persona)."


@pytest.fixture
def orphan(world, stripe):
    """A test-mode Stripe charge of $9.99 with no ledger line: the daily check
    (a periodic task) reports it."""
    from payments import sync

    stripe.balance.append(
        {
            "id": f"txn_{ORPHAN}_1",
            "type": "charge",
            "source": ORPHAN,
            "amount": 999,
            "fee": 59,
            "net": 940,
            "created": int(timezone.now().timestamp() - 3 * 86_400),
            "livemode": False,
        }
    )
    sync.sync_balance()
    run = sync.reconcile()
    assert {"code": "stripe_without_ledger", "id": ORPHAN} in run.problems


def _propose(client, stripe_id=ORPHAN, code="stripe_without_ledger"):
    return client.post(
        reverse("stripe_difference_propose"),
        {"code": code, "stripe_id": stripe_id, "reason": REASON},
    )


def _closures():
    from payments.models import StripeDifferenceClosure, StripeDifferenceClosureDecision

    return (StripeDifferenceClosure, StripeDifferenceClosureDecision)


@pytest.mark.scenario("payments.stripe_differences")
@pytest.mark.parametrize("who", personas("payments.stripe_differences", D.ALLOWED))
def test_one_proposes_closing_a_difference_and_a_different_board_member_confirms(
    world, as_, effects, orphan, who
):
    from core import setup_mode
    from payments import differences
    from payments.models import StripeDifferenceClosure

    assert not setup_mode.on()  # outside initial setup mode: always two people
    page = as_(who).get(reverse("online_payments")).content.decode()
    row = page.split('data-testid="stripe-difference"', 1)[1][:1500]
    assert ORPHAN in row and "Test mode" in row and "$9.99" in row
    effects.mark()
    assert _propose(as_(who)).status_code == 302
    closure = StripeDifferenceClosure.objects.get(stripe_id=ORPHAN)
    assert differences.open_problems()  # still open until confirmed
    # The proposer never confirms their own proposal; the manager never confirms.
    as_(who).post(reverse("stripe_difference_decide", args=[closure.pk]), {"decision": "confirm"})
    assert differences.open_problems()
    confirmer = "secretary" if who == "president" else "president"
    assert differences.board_items(world.user(confirmer))
    as_(confirmer).post(
        reverse("stripe_difference_decide", args=[closure.pk]), {"decision": "confirm"}
    )
    assert not differences.open_problems()
    closure.refresh_from_db()
    assert closure.decision.outcome == "confirmed" and closure.decision.decided_by_id == (
        world.user(confirmer).pk
    )
    closed = as_(confirmer).get(reverse("online_payments")).content.decode()
    tail = closed[closed.index('data-testid="closed-differences"') :]
    assert ORPHAN in tail and REASON in tail
    assert REASON not in json.dumps([e.metadata for e in effects.audit()])


@pytest.mark.scenario("payments.stripe_differences")
@pytest.mark.parametrize("who", personas("payments.stripe_differences", "403"))
def test_nobody_else_proposes_or_confirms_closing_a_difference(world, as_, effects, orphan, who):
    from payments import differences

    # Scene: the treasurer's open proposal, for the confirm step.
    _propose(as_("treasurer"))
    closure = _closures()[0].objects.get(stripe_id=ORPHAN)
    client = as_(who)
    with nothing_happens(effects, *_closures()):
        refused(_propose(client), 403, who)
        response = client.post(
            reverse("stripe_difference_decide", args=[closure.pk]), {"decision": "confirm"}
        )
        refused(response, 403, who)
    assert differences.open_problems()


@pytest.mark.scenario("payments.stripe_differences", persona="president")
def test_nobody_closes_a_difference_about_their_own_home(world, as_, effects, stripe):
    # The president pays a charge on their own home by card; the payment never
    # reaches Stripe's balance, so the daily check reports it.
    from core.policy import SYSTEM
    from ledger import services as ledger
    from payments import differences, sync
    from payments.models import StripePayment

    lot = world.lots["president"]
    charge = ledger.post_charge(
        lot=lot, kind="other_charge", amount_cents=10_000, description="Pond fee", actor=SYSTEM
    )
    checkout = _checkout(as_("president"), lot, "credit", [charge])
    stripe.pay(checkout.session_id, funding="credit")
    _back_from_stripe(as_("president"), checkout)
    stripe.balance.clear()
    sync.sync_balance()
    sync.reconcile(now=timezone.now() + datetime.timedelta(days=2))
    with _sys():
        pi = StripePayment.objects.latest("id").payment_intent_id
    effects.mark()
    with nothing_happens(effects, *_closures(), audit=("policy.own_matter_refused",)):
        _propose(as_("president"), stripe_id=pi, code="ledger_without_stripe")
    _propose(as_("treasurer"), stripe_id=pi, code="ledger_without_stripe")
    closure = _closures()[0].objects.get(stripe_id=pi)
    assert not differences.board_items(world.user("president"))
    with nothing_happens(effects, _closures()[1], audit=("policy.own_matter_refused",)):
        as_("president").post(
            reverse("stripe_difference_decide", args=[closure.pk]), {"decision": "confirm"}
        )
    as_("secretary").post(
        reverse("stripe_difference_decide", args=[closure.pk]), {"decision": "confirm"}
    )
    assert not differences.open_problems()


# ==========================================================================================
# Settings that change what owners are told (variants). Checks accepted x online payments,
# autopay, the credit card surcharge and showing HOA costs are declared in
# matrix.VARIANTS["payments.how_to_pay_variants"] and walked with variants.cases (each state set
# through the real services as the president, read back, reset after). Two settings are not
# expressible there (they are not a rule, a feature or the notice choice): the owner's
# statement delivery and the association's bank connection; their states are declared here in
# LOCAL_VARIANTS and a guard checks each is walked.
# ==========================================================================================

LOCAL_VARIANTS: dict[str, tuple[str, ...]] = {
    "statement_delivery": ("email", "paper"),
    "bank_connection": ("feed", "statement_only", "none"),
}
_WALKED: set[tuple[str, str]] = set()


def states(setting: str) -> tuple[str, ...]:
    """The states of a local ``setting`` to parametrize over (recorded for the guard)."""
    for state in LOCAL_VARIANTS[setting]:
        _WALKED.add((setting, state))
    return LOCAL_VARIANTS[setting]


@pytest.mark.quality_exempt("a guard over this file's own parametrization, not a scenario")
def test_every_state_of_every_local_setting_is_walked():
    assert {(k, s) for k, v in LOCAL_VARIANTS.items() for s in v} == _WALKED


REMIT = ("PO Box 100", "Fictional Town, PA 19000")


@pytest.fixture
def remit(world, settings):
    """Where owners mail checks (Community setup), so How to pay can name it, and
    the site address the emails link to."""
    from community.models import CommunityProfile

    settings.PORTAL_BASE_URL = "https://portal.example.com"
    profile = CommunityProfile.get()
    profile.remit_to = "\n".join(REMIT)
    profile.save()


def _checks_ok(variant) -> bool:
    checks = variant["rule:payments.accept_checks"]
    return checks == "yes" or (checks == "auto" and not variant.on("feature:online_payments"))


@pytest.mark.scenario("payments.how_to_pay_variants", persona="arrears_owner")
@variants.cases("payments.how_to_pay_variants", group=0)
def test_my_account_says_how_to_pay_by_the_check_and_online_settings(
    world, effects, as_, remit, variant
):
    html = as_("arrears_owner").get(reverse("my_account")).content.decode()
    checks_ok, on = _checks_ok(variant), variant.on("feature:online_payments")
    shown = {
        "pay-by-check": checks_ok,
        "payment-slips-link": checks_ok,
        "pay-online-first": on,
        "online-off-note": not on and checks_ok,
        "how-to-pay-link": not on and checks_ok,
        "ask-how-to-pay": not on and not checks_ok,
    }
    for testid, expected in shown.items():
        assert (f'data-testid="{testid}"' in html) is expected, f"{testid}: {expected}"
    assert ("PO Box 100" in html) is checks_ok
    slips_url = reverse("my_payment_slips", args=[world.lots["arrears_owner"].pk])
    if checks_ok:
        slips = as_("arrears_owner").get(slips_url)
        assert slips.status_code == 200 and slips["Content-Type"].startswith("application/pdf")
    else:
        with nothing_happens(effects):
            # Checks not accepted: no slips to mail.
            refused(as_("arrears_owner").get(slips_url), 404, "arrears_owner")


def _send_statement(client, lot, channel):
    return client.post(
        reverse("lot_statement_send", args=[lot.pk]), {"channel": channel, "period": "current"}
    )


@pytest.mark.scenario("payments.how_to_pay_variants", persona="treasurer")
@variants.cases("payments.how_to_pay_variants", group=0)
def test_the_statement_email_says_how_to_pay_by_the_check_and_online_settings(
    world, signed, effects, remit, variant
):
    response = _send_statement(signed("treasurer"), world.lots["arrears_owner"], "email")
    assert response.status_code == 302
    [email] = effects.emailed("arrears_owner")
    assert email.to == [world["arrears_owner"].email]
    assert "Your account statement" in email.subject
    assert f"Amount due now: {dollars(ARREARS)}" in email.body
    assert "https://portal.example.com/my-account/" in email.body
    online_line = "The quickest way to pay is online"  # friendly wording, 0.86.0
    assert (online_line in email.body) is variant.on("feature:online_payments")
    check_line = any(x in email.body for x in ("Paying by check?", "To pay, mail a check."))
    assert check_line is _checks_ok(variant)
    [(name, data, mimetype)] = email.attachments
    assert name == "statement.pdf" and mimetype == "application/pdf" and data[:4] == b"%PDF"


@pytest.mark.scenario("payments.how_to_pay_variants", persona="arrears_owner")
@variants.cases("payments.how_to_pay_variants", group=1)
def test_autopay_is_offered_only_while_the_board_has_it_on(world, effects, as_, remit, variant):
    on = variant.on("feature:autopay")
    client = as_("arrears_owner")
    first = client.get(reverse("my_account")).content.decode()
    first = first.split('data-testid="pay-online-first"', 1)[1][:600]
    assert ("set up autopay" in first) is on
    url = reverse("autopay", args=[world.lots["arrears_owner"].pk])
    if on:
        page = client.get(url)
        assert page.status_code == 302 and "option=monthly" in page["Location"]
    else:
        with nothing_happens(effects):
            refused(client.get(url), 404, "arrears_owner")


@pytest.mark.scenario("payments.how_to_pay_variants", persona="arrears_owner")
@variants.cases("payments.how_to_pay_variants", group=2)
def test_the_credit_card_surcharge_shows_only_while_the_board_has_set_one(
    world, as_, remit, variant
):
    surcharge = variant["rule:payments.credit_card_surcharge_bp"] != "0"
    html = as_("arrears_owner").get(reverse("my_account")).content.decode()
    options = html.split('data-testid="pay-options"', 1)[1].split("</p>", 1)[0]
    assert ("surcharge = <strong>" in options) is surcharge
    assert f"<strong>{dollars(ARREARS)}</strong>" in options  # bank and debit: no fee


@pytest.mark.scenario("payments.how_to_pay_variants", persona="arrears_owner")
@variants.cases("payments.how_to_pay_variants", group=3)
def test_hoa_costs_show_only_while_switched_on_and_one_card_is_cheapest_either_way(
    world, as_, remit, variant
):
    import html as html_lib

    show = variant.on("rule:payments.show_processing_costs")
    response = as_("arrears_owner").get(
        reverse("pay_online", args=[world.lots["arrears_owner"].pk]), follow=True
    )
    page = html_lib.unescape(response.content.decode())
    cards = _pay_cards(page)
    assert len(cards) == 3
    assert all(("HOA costs:" in card) is show for card in cards)
    assert len([c for c in cards if 'data-testid="cheapest"' in c]) == 1


@pytest.mark.scenario("payments.delivery_variants")
@pytest.mark.parametrize(
    ("delivery", "who"),
    [
        *zip(states("statement_delivery"), ("arrears_owner", "paper_no_login"), strict=True),
        # One delivery choice (0.86.0): this owner chose mail, so the statement goes by
        # post whatever the paper-statements setting (0.88.0, owner 2026-12-08: "If the
        # HO hasn't opted into email, then we should mail everything, including
        # statements"; community.services.statement_by_email).
        ("post", "paper_owner"),
    ],
)
def test_a_statement_sent_as_each_owner_chose_goes_by_email_or_by_post(
    world, signed, effects, remit, stripe, delivery, who
):
    from ledger.models import StatementSend

    lot = world.lots[who]
    response = _send_statement(signed("treasurer"), lot, "chosen")
    assert response.status_code == 302
    with _sys():
        record = StatementSend.objects.latest("id")
    [event] = effects.audit("ledger.statement_sent")
    assert event.actor_id == world.user("treasurer").pk
    if delivery == "email":
        assert (record.emailed, record.letters) == (1, 0)
        [email] = effects.emailed(who)
        assert "Your account statement" in email.subject and email.attachments
        assert not effects.letters_for(who)
        assert event.metadata["emailed"] == 1 and event.metadata["letters"] == 0
    else:
        assert (record.emailed, record.letters) == (0, 1)
        assert not effects.emailed(who)  # a paper owner is never emailed the statement
        assert record.mailing_id is not None and effects.letters_for(who)
        assert event.metadata["letters"] == 1 and event.metadata["mailing_id"]


@pytest.mark.scenario("finance.bank_connection_variants", persona="treasurer")
@pytest.mark.parametrize("connection", states("bank_connection"))
def test_the_bank_tiles_follow_the_associations_bank_connection(world, as_, banks, connection):
    from ledger.bankfeeds.models import StatementImport
    from ledger.models import BankBalance

    if connection == "feed":
        banks(feed_cents=100_000)
    elif connection == "statement_only":
        accounts = banks()
        day = last_month_end()
        imp = StatementImport.objects.create(
            connection=accounts["rs"],
            kind="ofx",
            status="committed",
            period_start=day.replace(day=1),
            period_end=day,
            closing_cents=500_000,
            uploaded_by=world.user("treasurer"),
        )
        BankBalance.objects.create(
            connection=accounts["rs"],
            as_of=day,
            balance_cents=500_000,
            source="ofx",
            statement_import=imp,
        )
    response = _overview(as_("treasurer"))
    html = response.content.decode()
    if connection == "none":
        assert not (response.context["bank"] or {}).get("accounts")
        assert 'data-testid="bank-tile"' not in html
        return
    rows = {r["name"]: r for r in response.context["bank"]["accounts"]}
    assert html.count('data-testid="bank-tile"') == 2
    op, rs = rows["Operating checking"], rows["Reserve savings"]
    if connection == "feed":
        assert op["bank"].cents == 100_000 and rs["bank"] is None
        assert "Bank feed," in html
    else:
        assert op["bank"] is None and rs["bank"].cents == 500_000
        assert "Statement to" in html


# ==========================================================================================
# The decision table: every persona decided for every function this file walks
# ==========================================================================================


def test_every_persona_is_decided_for_every_function_of_the_area():
    from regression.scenarios import matrix

    for key, table in D.DECISIONS.items():
        assert set(table) == set(P.KEYS), key
        for persona, outcome in table.items():
            assert outcome in (D.ALLOWED, D.HIDDEN, "403", "404") or (
                outcome.startswith("n/a: ") and len(outcome) > 12
            ), (key, persona, outcome)
        assert matrix.BY_KEY[key].who == D.who(key), key
