"""The Claude connector's reads of the books, vendors, a meeting, votes, a home and the
governing rules (D-CONNECTOR): what each page shows a board member, nothing about how an
owner voted, no contact, bank or tax details. All data is fictional."""

from __future__ import annotations

import datetime
import json

import pytest
from django.utils import timezone

from accounts import connector_records, connector_tools
from accounts.tests.test_connector_names import _call, _named
from accounts.tests.test_connector_reads import _meeting, _owner_request, _violation
from community.models import GoverningRule
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access

pytestmark = pytest.mark.django_db

BASE = "https://portal.example.test"
NEW = (
    "home",
    "meeting",
    "votes",
    "financial_statements",
    "budget",
    "reserves",
    "vendors",
    "governing_rules",
)


@pytest.fixture(autouse=True)
def site(settings):
    settings.PORTAL_BASE_URL = BASE


@pytest.fixture
def board():
    return _named(make_member(board=True), "Avery Quillfeather")


@pytest.mark.parametrize("name", NEW)
def test_only_a_board_member_reads_it(name):
    given = {"home": {"lot": 1}, "meeting": {"number": 1}}.get(name, {})
    for person in (
        make_member(lots=[LotFactory(number=1)]),
        make_member(roles=["auditor"]),
        make_member(roles=["sysadmin"]),
    ):
        with pytest.raises(connector_tools.ToolError):
            _call(person, name, **given)


def test_one_home_shows_only_its_own_matters(board):
    lot, other = LotFactory(number=117), LotFactory(number=118)
    owner = make_member(lots=[lot])
    _violation(lot)
    _violation(other)
    _owner_request(lot, owner)
    out = _call(board, "home", lot=117)
    assert out["home"] == "Lot 117" and out["owners_on_record"] == 1
    assert out["open_violations_count"] == 1 and out["open_requests_count"] == 1
    assert out["architectural_requests"] == []
    assert out["account"]["balance"] == "$0.00"
    for bad in (999, 0, "117", True):
        with pytest.raises(connector_tools.ToolError):
            _call(board, "home", lot=bad)


def test_a_meeting_gives_its_agenda_and_the_boards_votes_by_name(board):
    from governance import agenda
    from governance.models import Meeting

    second, third = make_member(board=True), make_member(board=True)
    _named(second, "Tamsin Okonkwo")
    _named(third, "Dariusz Vexley")
    meeting = _meeting(board, title="January board meeting")
    item = agenda.add_item(
        title="Pond repair",
        meeting=meeting,
        needs_decision=True,
        motion_text="Repair the pond.",
        actor=board,
    )
    Meeting.objects.filter(pk=meeting.pk).update(
        starts_at=timezone.now() - datetime.timedelta(minutes=5)
    )
    item.refresh_from_db()
    everyone = {u.person.pk: "approve" for u in (board, second)}
    agenda.record_meeting_votes(item, votes={**everyone, third.person.pk: "object"}, actor=board)
    out = _call(board, "meeting", number=meeting.pk)
    line = out["agenda"][0]
    assert line["title"] == "Pond repair" and line["n"]
    assert line["decision"]["motion"].startswith("Repair the pond")
    assert (line["decision"]["approvals"], line["decision"]["objections"]) == (2, 1)
    named = {v["name"]: v["vote"] for v in line["decision"]["votes"]}
    assert set(named) == {"Avery Quillfeather", "Tamsin Okonkwo", "Dariusz Vexley"}
    assert named["Avery Quillfeather"] != named["Dariusz Vexley"]
    assert out["link"].startswith(BASE)
    with pytest.raises(connector_tools.ToolError):
        _call(board, "meeting", number=meeting.pk + 1000)


def test_nobody_is_named_when_one_sat_out_their_own_matter():
    decision = {
        "motion": "Fine the home.",
        "how": "At a meeting",
        "outcome": "Adopted",
        "approvals": 1,
        "objections": 0,
        "abstentions": 0,
        "votes": [
            {"name": "Avery Quillfeather", "choice": "Approve"},
            {"name": "Tamsin Okonkwo", "choice": "Abstained (own matter)"},
        ],
        "resolution": None,
    }
    votes = connector_records._decision(decision)["votes"]
    assert [v["name"] for v in votes] == ["a board member", "a board member"]


def test_a_private_item_that_is_the_members_own_matter_gives_its_title_only(board):
    from governance.models import AgendaItem

    lot = LotFactory(number=12)
    me = make_member(board=True, lots=[lot])
    meeting = _meeting(board)
    with system_access("test"):
        AgendaItem.objects.create(
            kind="other",
            title="A hearing",
            meeting=meeting,
            motion_text="Fine the home.",
            private=True,
            subject_lot=lot,
        )
    mine = _call(me, "meeting", number=meeting.pk)["agenda"][0]
    assert mine["your_own_matter"] is True
    assert "proposed_motion" not in mine and "decision" not in mine and "link" not in mine
    others = _call(board, "meeting", number=meeting.pk)["agenda"][0]
    assert others["private"] is True and others["proposed_motion"] == "Fine the home."


def _vote(board, status, secret=False):
    from governance.models import Ballot, SecretChoice, Vote, VoteOption

    lot = LotFactory()
    owner = make_member(lots=[lot])
    now = timezone.now()
    vote = Vote.objects.create(
        title="Repave the entrance",
        kind="formal",
        secret=secret,
        status=status,
        opens_at=now - datetime.timedelta(days=9),
        opened_at=now - datetime.timedelta(days=9),
        closes_at=now + datetime.timedelta(days=1 if status == "open" else -1),
        quorum_percent=10,
        pass_percent=51,
        eligible_lots=1,
        created_by=board,
    )
    yes = VoteOption.objects.create(vote=vote, label="For")
    VoteOption.objects.create(vote=vote, label="Against")
    with system_access("test"):
        Ballot.objects.create(
            vote=vote, lot=lot, person=owner.person, cast_by=owner, option=None if secret else yes
        )
    if secret:
        SecretChoice.objects.create(vote=vote, option=yes)
    return vote


def test_votes_give_counts_only_once_voting_has_closed(board):
    _vote(board, "open")
    row = _call(board, "votes")["items"][0]
    assert row["title"] == "Repave the entrance" and row["results"] is None
    assert "count" not in json.dumps(row)  # not even how many have voted


def test_a_draft_vote_shows_only_to_who_may_manage_votes(board, monkeypatch):
    from core import policy

    _vote(board, "draft")
    assert _call(board, "votes")["total"] == int(policy.can(board, "vote.manage"))
    can = policy.can
    monkeypatch.setattr(
        policy, "can", lambda u, p, *a, **k: p != "vote.manage" and can(u, p, *a, **k)
    )
    out = _call(board, "votes")
    assert out["items"] == [] and out["total"] == 0


@pytest.mark.parametrize("secret", [False, True])
def test_a_closed_vote_gives_the_count_and_never_who(board, secret):
    _vote(board, "closed", secret=secret)
    row = _call(board, "votes")["items"][0]
    assert row["results"]["choices"] == [
        {"choice": "For", "count": 1},
        {"choice": "Against", "count": 0},
    ]
    assert set(row["results"]) == {"ballots", "choices", "quorum_met", "passed"}
    assert row["secret"] is secret


def test_amendment_ballots_are_listed_with_no_count_before_they_are_certified(board):
    from governance import amendments
    from governance import services as governance

    meeting = governance.create_meeting(
        title="Annual meeting",
        kind="annual",
        location="Community room",
        starts_at=timezone.now() + datetime.timedelta(days=30),
        actor=board,
    )
    amendments.create_ballot(title="2027 amendments", purpose="x", meeting=meeting, actor=board)
    out = _call(board, "votes")
    row = out["items"][0]
    assert (out["total"], row["title"], row["kind"]) == (1, "2027 amendments", "Amendment ballot")
    assert row["results"] is None and row["opens"] is None
    assert row["link"].startswith(BASE)


def test_vendors_show_insurance_and_licenses_and_no_contact_details(board):
    from operations.models import Vendor

    today = timezone.localdate()
    Vendor.objects.create(
        name="Hillcrest Mowing",
        services="Mowing",
        contact_name="Robin Placeholder",
        email="mow@example.test",
        phone="555-867-5309",
        address="1 Depot Road",
        notes="Call first",
        insurance_expires_on=today + datetime.timedelta(days=10),
    )
    Vendor.objects.create(
        name="Old Roofing", insurance_expires_on=today - datetime.timedelta(days=1)
    )
    Vendor.objects.create(name="Gone Co", active=False)
    out = _call(board, "vendors")
    by_name = {r["vendor"]: r for r in out["items"]}
    assert set(by_name) == {"Hillcrest Mowing", "Old Roofing"}
    assert by_name["Hillcrest Mowing"]["insurance"] == "Expires within 30 days"
    assert by_name["Old Roofing"]["insurance"] == "Expired"
    answer = json.dumps(out)
    for private in ("Robin", "mow@", "867", "Depot", "Call first"):
        assert private not in answer
    assert _call(board, "vendors", active_only=False)["total"] == 3


def test_governing_rules_give_values_citations_and_what_is_missing(board):
    from community.rules import REGISTRY, rules_needing_attention

    GoverningRule.objects.update_or_create(
        key="vote.quorum_percent", defaults={"value": "20", "citation": "Bylaws §4.3"}
    )
    out = _call(board, "governing_rules")
    assert out["total"] == len(REGISTRY) and out["shown"] == connector_tools.MAX_ROWS
    assert out["need_a_value_or_citation"] == len(rules_needing_attention())
    assert out["items"][0]["needs"] in ("a value", "a citation")
    seen, start = 0, 0
    while start is not None:
        part = _call(board, "governing_rules", start=start)
        seen += part["shown"]
        start = part["next_start"]
    assert seen == len(REGISTRY)
    only = _call(board, "governing_rules", needs_attention=True)
    assert only["total"] == len(rules_needing_attention())
    rows = _call(board, "governing_rules", about="quorum")["items"]
    assert {"20%", "Bylaws §4.3"} <= {x for r in rows for x in (r["value"], r["citation"])}


def test_the_statements_before_and_after_the_books_start(board):
    out = _call(board, "financial_statements")
    assert out["shown"] == 0 and "not in use" in out["books"]
    for bad in (
        {"month": "2026-13"},
        {"month": "1-1"},
        {"month": "9999-12"},
        {"month": "x"},
        {"month": 5},
        {"year": 1},
    ):
        with pytest.raises(connector_tools.ToolError):
            _call(board, "financial_statements", **bad)


def test_the_statements_tie_to_the_page(board, monkeypatch):
    """The figures are the page's own, with the lines that make the columns add up."""
    from ledger.books import funds, statements

    start = timezone.localdate().replace(day=1)
    monkeypatch.setattr(funds, "books_start", lambda: start)
    real = statements.statement_set

    def figures(period, *args, **kwargs):
        s = real(period, *args, **kwargs)
        s["balance_sheet"] |= {"total_assets": 123_456, "between_funds_liabilities": 700}
        s["income"]["income_rows"] = [{"account": "4000 Assessments", "total": 98_765}]
        s["by_fund"]["other_rows"] = [{"account": "Balances brought in", "funds": [500, 900]}]
        return s

    monkeypatch.setattr(statements, "statement_set", figures)
    month = f"{start:%Y-%m}"
    out = _call(board, "financial_statements", month=month)
    assert out["balance_sheet"]["total_assets"] == "$1,234.56"
    assert out["balance_sheet"]["owed_between_the_funds"] == "$7.00"
    income = out["income_and_expenses"]["income"]
    assert income == [{"account": "4000 Assessments", "amount": "$987.65"}]
    other = [f["other_changes"][0]["amount"] for f in out["changes_in_fund_balances"]]
    assert other == ["$5.00", "$9.00"] and out["fund_balances_add_up"] is True
    assert out["page"].endswith(f"?month={month}")
    assert _call(board, "financial_statements", month=f"{start.year}-{start.month}") == out


def test_the_budget_against_actual(board):
    from ledger.books.periods import fiscal_year_of
    from ledger.models import Budget, BudgetLine

    year = fiscal_year_of(timezone.localdate())
    assert _call(board, "budget")["shown"] == 0
    row = Budget.objects.create(
        fiscal_year=year,
    )
    BudgetLine.objects.create(
        budget=row,
        kind="income",
        name="Assessments",
        income_source="assessments",
        annual_cents=1_200_000,
    )
    Budget.objects.filter(pk=row.pk).update(status="adopted")
    out = _call(board, "budget")
    line = out["groups"][0]["lines"][0]
    assert line["line"] == "Assessments" and line["budget_for_the_year"] == "$12,000.00"
    assert out["groups"][0]["budget_for_the_year"] == "$12,000.00"
    assert out["budget_from"] == "the adopted budget" and "compared_from" in out
    assert out["status"] == "Adopted" and out["page"].endswith(f"/finance/budgets/{row.pk}/")


def test_the_reserves_list_each_part_of_the_plan(board):
    from ledger import reserve_plan

    reserve_plan.save_component(
        actor=board,
        name="Entrance monument",
        category="other",
        replacement_cost_cents=900_000,
        useful_life_years=25,
        remaining_life_years=5,
        active=True,
    )
    out = _call(board, "reserves")
    assert out["items"][0]["part"] == "Entrance monument"
    assert out["items"][0]["cost_today"] == "$9,000.00"
    assert out["next_replacements"][0]["part"] == "Entrance monument"


@pytest.mark.parametrize("tool", ["governing_rules", "vendors", "home"])
def test_a_question_reads_each_rule_once(board, tool, django_assert_max_num_queries):
    """Every vendor and every rule asked for the same settings again (606 reads, SIR-901)."""
    from operations.models import Vendor

    lot = LotFactory(number=117)
    make_member(lots=[lot])
    Vendor.objects.bulk_create(Vendor(name=f"Mowing {i}") for i in range(30))
    with django_assert_max_num_queries(120):
        _call(board, tool, **({"lot": 117} if tool == "home" else {}))
