"""The default chart names each account number once (owner's report,
2026-11-30: two different "5300" lines in the historic mapping). The books'
standard categories, the standard owner-account lines (AccountingSetup) and
the standard expense lines (the demo and simulation ExpenseCategory sets and
the demo history's mapping) agree: every code has one name."""

import re
from collections import defaultdict
from pathlib import Path

import pytest

from ledger.books import funds
from ledger.demo_historic import MAPPING
from ledger.models import DEFAULT_GL
from regression.simulation.scenario.setup import CATEGORIES as SIM_CATEGORIES


def _seed_categories() -> list[tuple[str, str]]:
    """The expense categories the demo seed makes (an inline list there)."""
    text = Path("community/management/commands/seed_demo_operations.py").read_text()
    block = text.split("cats = {}", 1)[1].split("):", 1)[0]
    return re.findall(r'\("(\d{4})", "([^"]+)"\)', block)


def _lines() -> list[tuple[str, str, str]]:
    """(code, name, where) for every account line in the default chart."""
    out = []
    for line in DEFAULT_GL.splitlines():
        account = line.split("=", 1)[1].strip()
        code, _sp, name = account.partition(" ")
        out.append((code, name, "AccountingSetup"))
    for _key, _name, account, _kind, _exempt in funds.DEFAULT_CATEGORIES:
        code, _sp, name = account.partition(" ")
        if code.isdigit():
            out.append((code, name, "GLCategory"))
    for code, name in _seed_categories():
        out.append((code, name, "ExpenseCategory (demo seed)"))
    for code, name in SIM_CATEGORIES:
        out.append((code, name, "ExpenseCategory (simulation)"))
    for account in MAPPING.values():
        code, _sp, name = account.partition(" ")
        out.append((code, name, "demo history mapping"))
    return out


def test_no_code_is_used_for_two_different_names():
    names = defaultdict(set)
    for code, name, where in _lines():
        names[code].add((name, where))
    clashes = {
        code: sorted(found) for code, found in names.items() if len({n for n, _w in found}) > 1
    }
    assert not clashes, clashes


def test_insurance_is_5300_everywhere():
    """The standard expense lines number Insurance 5300 (the demo seed and the
    simulation), so the books' Insurance category is 5300 Insurance too."""
    assert ("5300", "Insurance") in _seed_categories()
    assert ("5300", "Insurance") in SIM_CATEGORIES
    books = {key: account for key, _n, account, _k, _e in funds.DEFAULT_CATEGORIES}
    assert books["insurance"] == "5300 Insurance"


@pytest.mark.django_db
def test_the_historic_mapping_lists_each_number_once_on_a_new_install():
    from ledger.historic import services as historic
    from operations.models import ExpenseCategory

    funds.ensure_default_categories()
    for code, name in _seed_categories():
        ExpenseCategory.objects.get_or_create(code=code, defaults={"name": name})
    chart = historic.chart_accounts()
    for side, accounts in chart.items():
        codes = [a.split()[0] for a in accounts if a.split()[0].isdigit()]
        assert len(codes) == len(set(codes)), (side, accounts)
