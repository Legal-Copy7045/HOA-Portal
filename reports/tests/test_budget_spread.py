"""Budget vs actual by month (CodeRabbit sweep, scoping area): each line's
own kind decides the summary (an income and an expense line may share a
name), and actual activity with no budget line is listed with budget 0."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from reports import registry

MONTHS = [(2026, 1), (2026, 2)]


def _line(name, kind):
    return SimpleNamespace(name=name, kind=kind)


def _data():
    return {
        "months": MONTHS,
        "rows": [
            {"line": _line("Landscaping", "income"), "planned": [100, 100], "actual": [90, 110]},
            {"line": _line("Landscaping", "expense"), "planned": [500, 500], "actual": [400, 700]},
        ],
        "unbudgeted": [
            {"name": "Snow removal", "kind": "expense", "months": [0, 250], "actual_total": 250}
        ],
    }


def _patch(monkeypatch):
    from ledger import services

    monkeypatch.setattr(services, "budget_vs_actual", lambda budget: _data())
    monkeypatch.setattr(registry, "_budget", lambda fy: object())


def test_lines_sharing_a_name_keep_their_own_kind(monkeypatch):
    _patch(monkeypatch)
    summary = dict(registry._spread_summary([], [], {"fiscal_year": 2026}))
    assert summary["Budgeted income"] == registry.money(200)
    assert summary["Actual income"] == registry.money(200)
    assert summary["Budgeted expenses"] == registry.money(1000)
    assert summary["Actual expenses"] == registry.money(1350)
    assert summary["Expense variance (actual less budget)"] == registry.money(350)
    assert summary["Lines"] == "3"


def test_unbudgeted_activity_is_listed_with_a_zero_budget(monkeypatch):
    _patch(monkeypatch)
    head, rows = registry.budget_spread(2026)
    snow = [r for r in rows if r[0] == "Snow removal (not in the budget)"]
    assert [r[1] for r in snow] == ["Budget", "Actual", "Variance"]
    assert snow[0][2:] == [registry.money(0)] * 3
    assert snow[1][-1] == registry.money(250)
    assert len(head) == 2 + len(MONTHS) + 1


def test_lines_sharing_a_name_say_which_is_which_in_the_rows(monkeypatch):
    """Stand-in SIR-506: the PDF groups rows by name, so an income and an
    expense line of one name are told apart; a name used once stays plain."""
    _patch(monkeypatch)
    _head, rows = registry.budget_spread(2026)
    names = [r[0] for r in rows]
    assert names.count("Landscaping (Income)") == names.count("Landscaping (Expense)") == 3
    assert "Landscaping" not in names and "Snow removal (not in the budget)" in names


def test_two_lines_of_one_name_and_kind_are_numbered(monkeypatch):
    from ledger import services

    data = _data()
    data["rows"].append(
        {"line": _line("Landscaping", "expense"), "planned": [1, 1], "actual": [1, 1]}
    )
    monkeypatch.setattr(services, "budget_vs_actual", lambda budget: data)
    monkeypatch.setattr(registry, "_budget", lambda fy: object())
    _head, rows = registry.budget_spread(2026)
    names = [r[0] for r in rows]
    assert names.count("Landscaping (Expense)") == names.count("Landscaping (Expense) 2") == 3


def test_a_generated_name_never_takes_another_lines_own_name(monkeypatch):
    """CodeRabbit on PR 463: the PDF groups by name, so the generated one stays unique."""
    from ledger import services

    data = _data()
    data["rows"].append(
        {"line": _line("Landscaping (Expense)", "expense"), "planned": [1, 1], "actual": [1, 1]}
    )
    monkeypatch.setattr(services, "budget_vs_actual", lambda budget: data)
    monkeypatch.setattr(registry, "_budget", lambda fy: object())
    names = [r[0] for r in registry.budget_spread(2026)[1]]
    assert names.count("Landscaping (Expense)") == names.count("Landscaping (Expense) 2") == 3


def test_the_summary_comes_from_the_rows_it_heads(monkeypatch):
    """Catch-up #464: a line added after the table was read is in neither."""
    _patch(monkeypatch)
    head, rows = registry.budget_spread(2026)
    monkeypatch.setattr(registry, "_spread_rows", lambda budget: pytest.fail("read twice"))
    summary = dict(registry._spread_summary(head, rows, {"fiscal_year": 2026}))
    assert summary["Lines"] == "3"
    assert summary["Budgeted expenses"] == registry.money(1000)
