"""Budgets in 0.48.0 (D115, D124): only a budget that balances to zero is
adopted (the agenda refuses to send one that does not and offers Balance to
Zero); the budget page's button goes through the board agenda; the board
adopts exactly the figures it was sent (the draft is frozen meanwhile,
BUG-003); and the bugs review's budget fixes (BUG-001, -002, -009)."""

from __future__ import annotations

import pytest
from django.urls import reverse

from community import services as community
from community.models import CommunityProfile, Role
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from governance import agenda
from governance.models import AgendaItem
from ledger import budget_prep
from ledger import budget_versions as bv
from ledger import services as ledger
from ledger.models import BudgetLine, LineRole
from ledger.tests.budget_helpers import propose_collecting
from operations.models import ExpenseCategory

pytestmark = pytest.mark.django_db
FY = 2027


@pytest.fixture
def w():
    profile = CommunityProfile.get()
    profile.fiscal_year_start_month = 1
    profile.save()
    community.set_rule(key="board.open_meeting_items", value="none", citation="t", actor=SYSTEM)
    board = [make_member(board=True) for _ in range(3)]
    manager = make_member(roles=[Role.MANAGER])
    owner = make_member(lots=[LotFactory(street_address="2 Bravo Way")])
    cat = ExpenseCategory.objects.create(code="5100", name="Grounds")
    budget = ledger.create_budget(fiscal_year=FY, actor=manager)
    ledger.add_line(
        budget,
        kind="income",
        name="Assessments",
        annual_cents=1_200_000,
        income_source="assessments",
        actor=manager,
    )
    grounds = ledger.add_line(
        budget, kind="expense", name="Grounds", annual_cents=900_000, category=cat, actor=manager
    )
    propose_collecting(budget, 1_200_000, actor=manager)
    return {
        "board": board,
        "manager": manager,
        "owner": owner,
        "budget": budget,
        "grounds": grounds,
        "cat": cat,
    }


def _item():
    agenda.sync_sources()
    return AgendaItem.objects.unscoped("t").get(source_key="budget", state="proposed")


def test_an_unbalanced_budget_is_not_adopted_or_sent(w):
    with pytest.raises(ledger.LedgerError, match="Balance to Zero"):
        ledger.adopt_budget(w["budget"], actor=w["board"][0])
    item = _item()
    assert "does not balance" in agenda.agenda_sources.blocked_reason(item)
    with pytest.raises(agenda.AgendaError, match="Balance to Zero"):
        agenda.send(item, path="consent", actor=w["board"][0])
    bv.balance_to_zero(w["budget"], actor=w["manager"])
    assert agenda.agenda_sources.blocked_reason(item) == ""
    agenda.send(item, path="consent", actor=w["board"][0])


def test_the_draft_is_frozen_while_with_the_board_and_exactly_it_is_adopted(w):
    bv.balance_to_zero(w["budget"], actor=w["manager"])
    item = _item()
    decision = agenda.send(item, path="consent", actor=w["board"][0])
    item.refresh_from_db()
    assert item.source_fingerprint == bv.fingerprint(w["budget"])
    with pytest.raises(bv.BudgetError, match="asked to adopt"):
        bv.save_line(w["grounds"], annual_cents=1, actor=w["manager"])
    with pytest.raises(bv.BudgetError, match="asked to adopt"):
        bv.remove_line(w["grounds"], actor=w["manager"])
    for member in w["board"]:
        agenda.sign(decision, approve=True, fresh=True, actor=member)
    w["budget"].refresh_from_db()
    assert w["budget"].status == "adopted"


def test_a_changed_draft_is_not_adopted_from_the_agenda(w):
    """Should the figures change anyway (BUG-003), adoption refuses and the
    item says so, rather than adopting figures the board never saw."""
    bv.balance_to_zero(w["budget"], actor=w["manager"])
    expected = bv.fingerprint(w["budget"])
    BudgetLine.objects.filter(pk=w["grounds"].pk).update(name="Grounds and mowing")
    with pytest.raises(ledger.LedgerError, match="changed after"):
        ledger.adopt_budget(w["budget"], actor=w["board"][0], expected_fingerprint=expected)


def test_the_budget_page_sends_it_to_the_board_agenda(client, w):
    url = reverse("budget_detail", args=[w["budget"].pk])
    client.force_login(w["manager"])
    assert client.post(url, {"adopt": "1"}).status_code == 403
    client.force_login(w["board"][0])
    r = client.post(url, {"adopt": "1"}, follow=True)
    assert "does not balance" in r.content.decode()
    assert not AgendaItem.objects.unscoped("t").filter(source_key="budget").exists()
    bv.balance_to_zero(w["budget"], actor=w["manager"])
    r = client.post(url, {"adopt": "1"})
    item = AgendaItem.objects.unscoped("t").get(source_key="budget")
    assert r["Location"] == reverse("agenda_item", args=[item.pk])
    w["budget"].refresh_from_db()
    assert w["budget"].status == "draft"  # adopted only by the board's decision
    client.force_login(w["owner"])
    assert client.post(url, {"adopt": "1"}).status_code in (403, 404)


def test_the_open_meeting_rule_still_applies(w):
    community.set_rule(
        key="board.open_meeting_items", value="budget", citation="Bylaws", actor=SYSTEM
    )
    bv.balance_to_zero(w["budget"], actor=w["manager"])
    item = _item()
    with pytest.raises(agenda.AgendaError, match="meeting owners may attend"):
        agenda.send(item, path="consent", actor=w["board"][0])


def test_bug_001_budget_vs_actual_with_a_special_assessment_line(w):
    ledger.add_line(
        w["budget"],
        kind="expense",
        name="Pond",
        annual_cents=600_000,
        category=w["cat"],
        actor=w["manager"],
    )
    bv.balance_to_zero(w["budget"], shortfall="special", actor=w["manager"])
    ledger.adopt_budget(w["budget"], actor=w["board"][0])
    report = ledger.budget_vs_actual(w["budget"])
    special = next(r for r in report["rows"] if r["line"].income_source == "special")
    assert special["actual_total"] == 0


def test_bug_002_prepare_next_year_from_a_balanced_budget(w):
    bv.balance_to_zero(w["budget"], actor=w["manager"])
    ledger.adopt_budget(w["budget"], actor=w["board"][0])
    draft = budget_prep.prepare_next(w["budget"], include_reserve=False, actor=w["board"][0])
    reserve = draft.lines.get(role=LineRole.RESERVE_CONTRIBUTION)
    assert reserve.category_id is None and reserve.annual_cents == 300_000


def test_bug_009_books_budget_vs_actual_maps_reserve_and_special(w, monkeypatch):
    from ledger.books import statements
    from ledger.models import AccountingSetup

    bv.balance_to_zero(w["budget"], actor=w["manager"])
    ledger.adopt_budget(w["budget"], actor=w["board"][0])
    gl = AccountingSetup.get().accounts()
    special = BudgetLine(kind="income", income_source="special", name="Special")
    assert statements._budget_account(special, gl) == gl["special_assess"]
    real = statements.income_statement

    def fake(start, end, fund=None, basis=None):  # D138: statements take a basis
        out = real(start, end, fund, basis)
        if fund == "reserve":
            out["transfers"] = [25000] * len(out["transfers"])
        return out

    monkeypatch.setattr(statements, "income_statement", fake)
    report = statements.budget_vs_actual(FY)
    row = next(r for r in report["rows"] if r["name"] == bv.RESERVE_NAME)
    assert row["actual_total"] == 25000 * len(report["months"])
