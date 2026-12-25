"""Budgets in 0.48.0 (D115, D124): only a budget that balances to zero is
adopted (the agenda refuses to send one that does not and offers Balance to
Zero); the budget page's button goes through the board agenda; the board
adopts exactly the figures it was sent (the draft is frozen meanwhile,
BUG-003); and the bugs review's budget fixes (BUG-001, -002, -009)."""

from __future__ import annotations

import datetime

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


def test_the_draft_is_frozen_while_with_the_board_and_exactly_it_is_adopted(client, w):
    bv.balance_to_zero(w["budget"], actor=w["manager"])
    item = _item()
    decision = agenda.send(item, path="consent", actor=w["board"][0])
    item.refresh_from_db()
    assert item.source_fingerprint == bv.fingerprint(w["budget"])
    with pytest.raises(bv.BudgetError, match="asked to adopt"):
        bv.save_line(w["grounds"], annual_cents=1, actor=w["manager"])
    with pytest.raises(bv.BudgetError, match="asked to adopt"):
        bv.remove_line(w["grounds"], actor=w["manager"])
    with pytest.raises(bv.BudgetError, match="asked to adopt"):  # #512
        _new_figures(w, 1_100)
    client.force_login(w["manager"])
    page = client.get(reverse("budget_detail", args=[w["budget"].pk])).content.decode()
    assert "with-the-board" in page and 'data-testid="add-line"' not in page
    assert 'data-testid="edit-line"' not in page and "balance-to-zero" not in page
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


def test_a_motion_never_goes_out_with_figures_the_budget_no_longer_has(w):
    """CodeRabbit governance F006: the item kept its first motion while its budget changed;
    the board would have approved those figures and adopted the new ones."""
    chair = w["board"][0]
    bv.balance_to_zero(w["budget"], actor=w["manager"])
    item = _item()
    old = item.motion_text
    _new_figures(w, 123_400)
    new = agenda.agenda_sources.source_for(item).motion(agenda.agenda_sources.source_object(item))
    assert new != old
    with pytest.raises(agenda.AgendaError, match="changed after its motion was written"):
        agenda.send(item, path="consent", motion_text=old, actor=chair)
    item.refresh_from_db()
    assert item.motion_text == new and item.state == "proposed"
    # A page opened before still posts the old words: no rewording (0.168.0 SIR-501).
    with pytest.raises(agenda.AgendaError, match="after this page was opened"):
        agenda.send(item, path="consent", motion_text=old, actor=w["board"][1])
    with pytest.raises(agenda.AgendaError, match="after this page was opened"):
        _reword(item, old, chair)
    item.refresh_from_db()
    assert item.motion_text == new and not item.motion_reworded
    decision = agenda.send(item, path="consent", motion_text=new, actor=chair)
    assert decision.text == new


def test_a_motion_the_board_reworded_is_sent_as_written(w):
    bv.balance_to_zero(w["budget"], actor=w["manager"])
    item = _item()
    item = agenda.update_item(
        item,
        title=item.title,
        description=item.description,
        motion_text="Resolved: the budget as presented.",
        needs_decision=True,
        private=False,
        actor=w["board"][0],
    )
    _new_figures(w, 123_400)
    # Told once that the figures changed; the words are never replaced.
    with pytest.raises(agenda.AgendaError, match="in the board's own words"):
        agenda.send(item, path="consent", motion_text=item.motion_text, actor=w["board"][0])
    item.refresh_from_db()
    assert item.motion_text == "Resolved: the budget as presented."
    decision = agenda.send(item, path="consent", motion_text=item.motion_text, actor=w["board"][0])
    assert decision.text == "Resolved: the budget as presented."


def test_a_refused_send_keeps_neither_the_words_nor_the_figures(w):
    bv.balance_to_zero(w["budget"], actor=w["manager"])
    item = _item()
    motion, figures = item.motion_text, item.source_fingerprint
    _new_figures(w, 123_400)
    with pytest.raises(agenda.AgendaError, match="no board meeting scheduled"):
        agenda.send(item, path="meeting", motion_text="Our own words.", actor=w["board"][0])
    item.refresh_from_db()
    assert (item.motion_text, item.source_fingerprint) == (motion, figures)
    assert not item.motion_reworded


def _new_figures(w, cents):
    ledger.add_line(
        w["budget"],
        kind="income",
        name="Interest",
        annual_cents=cents,
        income_source="other",
        actor=w["manager"],
    )
    bv.balance_to_zero(w["budget"], actor=w["manager"])


def _reword(item, text, actor):
    return agenda.update_item(
        item,
        title=item.title,
        description=item.description,
        motion_text=text,
        needs_decision=True,
        private=False,
        actor=actor,
    )


def _board_meeting(w):
    from django.utils import timezone

    from governance.models import Meeting, MeetingKind

    return Meeting.objects.create(
        title="Board meeting",
        kind=MeetingKind.BOARD,
        starts_at=timezone.now() + datetime.timedelta(days=10),
        created_by=w["manager"],
    )


def test_a_reworded_motion_keeps_its_words_and_its_figures(w):
    """Rewording an item on a meeting dropped the captured figures (adoption then checked
    nothing), and one sent before lost the board's words to the portal's."""
    chair = w["board"][0]
    bv.balance_to_zero(w["budget"], actor=w["manager"])
    item = _item()
    agenda.send(item, path="meeting", meeting=_board_meeting(w), actor=chair)
    item.refresh_from_db()
    figures = item.source_fingerprint
    assert figures and not item.motion_reworded
    item = _reword(item, "Resolved: the budget, with thanks to the treasurer.", chair)
    assert item.source_fingerprint == figures and item.motion_reworded
    agenda.remove_from_meeting(item, actor=chair)
    _new_figures(w, 123_400)
    item.refresh_from_db()
    with pytest.raises(agenda.AgendaError, match="in the board's own words"):
        agenda.send(item, path="meeting", meeting=_board_meeting(w), actor=chair)
    item.refresh_from_db()
    agenda.send(item, path="meeting", meeting=_board_meeting(w), actor=chair)
    item.refresh_from_db()
    assert item.motion_text == "Resolved: the budget, with thanks to the treasurer."
    assert item.source_fingerprint not in ("", figures)


def test_an_item_brought_forward_has_the_budgets_figures_in_its_motion(w, monkeypatch):
    chair = w["board"][0]
    bv.balance_to_zero(w["budget"], actor=w["manager"])
    item = _item()
    old = item.motion_text
    _new_figures(w, 123_400)
    monkeypatch.setattr(agenda, "_check_forward_meeting", lambda meeting: None)
    monkeypatch.setattr(agenda, "_forward_refusal", lambda item, meeting: "")
    agenda.bring_forward(item, _board_meeting(w), actor=chair)
    item.refresh_from_db()
    source = agenda.agenda_sources.source_for(item)
    budget = agenda.agenda_sources.source_object(item)
    assert item.motion_text == source.motion(budget) != old
    assert item.source_fingerprint == source.fingerprint(budget)[:64]


def test_the_question_about_reworded_words_outlives_the_step_it_stops(w, monkeypatch):
    """Stand-in SIR-6101: these steps undo everything on a refusal, the note that it was
    asked too, so the same words came back for ever. An item on another meeting keeps the
    figures it was sent with until it moves."""
    from governance import live_chair, live_meeting

    chair = w["board"][0]
    bv.balance_to_zero(w["budget"], actor=w["manager"])
    item = _reword(_item(), "Resolved: the budget, with thanks.", chair)
    _new_figures(w, 123_400)
    meeting = _board_meeting(w)
    with pytest.raises(agenda.AgendaError, match="in the board's own words"):
        agenda.send_many_to_meeting([item.pk], meeting, actor=chair)
    agenda.send_many_to_meeting([item.pk], meeting, actor=chair)
    item.refresh_from_db()
    figures = item.source_fingerprint
    assert item.meeting_id == meeting.pk and item.motion_text.endswith("with thanks.")

    # The draft is frozen while it is on a meeting (0.48.0): figures that moved all the
    # same are what this step must still catch.
    with monkeypatch.context() as unfrozen:
        unfrozen.setattr(bv, "refuse_while_with_the_board", lambda budget: None)
        _new_figures(w, 1_100)
    item.refresh_from_db()
    monkeypatch.setattr(agenda, "_check_forward_meeting", lambda meeting: None)
    monkeypatch.setattr(agenda, "_forward_refusal", lambda item, meeting: "")
    monkeypatch.setattr(live_chair, "_chair_running", lambda *a, **kw: None)
    monkeypatch.setattr(live_meeting, "_touch", lambda row: None)
    floor = _board_meeting(w)
    choices = [f"item:{item.pk}"]
    with pytest.raises(agenda.AgendaError, match="in the board's own words"):
        live_chair.bring_forward_many(floor, choices, actor=chair)
    item.refresh_from_db()
    assert item.meeting_id == meeting.pk and item.source_fingerprint == figures
    live_chair.bring_forward_many(floor, choices, actor=chair)
    item.refresh_from_db()
    assert item.meeting_id == floor.pk and item.source_fingerprint != figures


def test_a_motion_from_before_the_figures_were_kept_is_asked_about(w):
    """Stand-in SIR-6153."""
    chair = w["board"][0]
    bv.balance_to_zero(w["budget"], actor=w["manager"])
    item = _item()
    type(item).objects.unscoped("t").filter(pk=item.pk).update(source_fingerprint="")
    _new_figures(w, 123_400)
    item.refresh_from_db()
    with pytest.raises(agenda.AgendaError, match="Check it, then do this again"):
        agenda.send(item, path="consent", actor=chair)


def test_a_page_opened_before_a_list_send_never_brings_the_old_figures_back(w):
    """0.168.0 SIR-511: a send from the list replaced the motion without a mark."""
    chair = w["board"][0]
    bv.balance_to_zero(w["budget"], actor=w["manager"])
    item = _item()
    old = item.motion_text
    _new_figures(w, 123_400)
    agenda.send_many_to_meeting([item.pk], _board_meeting(w), actor=chair)
    item.refresh_from_db()
    new = item.motion_text
    assert new != old
    with pytest.raises(agenda.AgendaError, match="after this page was opened"):
        _reword(item, old, chair)
    # Words that are right again are not an old page's (SIR-512).
    assert agenda._from_an_old_page(item, old, new)
    agenda._note_replaced(item, new, old)
    assert not agenda._from_an_old_page(item, old, "other")
    assert not agenda._from_an_old_page(item, new, "other")


def test_each_person_who_sends_a_reworded_motion_is_asked_about_it(w):
    """#522: one member's answer was taken for every other's."""
    first, second = w["board"][:2]
    bv.balance_to_zero(w["budget"], actor=w["manager"])
    item = _reword(_item(), "Resolved: the budget, with thanks.", first)
    _new_figures(w, 123_400)
    for member in (first, second):
        with pytest.raises(agenda.AgendaError, match="in the board's own words"):
            agenda.send(item, path="consent", motion_text=item.motion_text, actor=member)
    decision = agenda.send(item, path="consent", motion_text=item.motion_text, actor=second)
    assert decision.text == "Resolved: the budget, with thanks."


def test_new_figures_never_replace_words_saved_meanwhile(w):
    """#522: a rewording saved after the item was read was written over."""
    chair = w["board"][0]
    bv.balance_to_zero(w["budget"], actor=w["manager"])
    item = _item()
    stale = agenda._items().get(pk=item.pk)
    _reword(item, "Resolved: our own words.", chair)
    agenda._take_new_figures(stale, stale.motion_text, "The portal's new words", "mark")
    item.refresh_from_db()
    assert item.motion_text == "Resolved: our own words." and item.source_fingerprint != "mark"
