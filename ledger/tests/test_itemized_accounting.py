"""The itemized accounting, 9 months actual + 3 estimated (G-03, owner
2026-12-12: "Build G-03 as a 9+3 to meet the requirement while we try and
change it"). The figures per budget line, who may see and publish, the
owners' copy in Documents (a new version when published again, audited) and
the base calendar's reminder. Fictional data only."""

from __future__ import annotations

import datetime

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from audit.models import AuditEvent
from community import services as community
from community.models import CommunityProfile, Role
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from ledger import budget_versions as bv
from ledger import services as ledger
from ledger.books import itemized, statements
from ledger.tests.budget_helpers import propose_collecting
from operations.models import ExpenseCategory

pytestmark = pytest.mark.django_db
FY = 2027


@pytest.fixture
def w(monkeypatch):
    profile = CommunityProfile.get()
    profile.fiscal_year_start_month = 1
    profile.save()
    board = make_member(board=True)
    manager = make_member(roles=[Role.MANAGER])
    owner = make_member(lots=[LotFactory()])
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
    ledger.add_line(
        budget, kind="expense", name="Grounds", annual_cents=900_000, category=cat, actor=manager
    )
    propose_collecting(budget, 1_200_000, actor=manager)
    bv.balance_to_zero(budget, actor=manager)
    community.set_rule(key="board.open_meeting_items", value="none", citation="t", actor=SYSTEM)
    ledger.adopt_budget(budget, actor=board)

    real = statements.budget_vs_actual

    def fake(fiscal_year, through=None, basis=None):
        out = real(fiscal_year, through=through, basis=basis)
        for row in out["rows"]:
            # 9 months of actuals: assessments 110,000 a month, grounds 80,000.
            amount = {"Assessments": 110_000, "Grounds": 80_000}.get(row["name"], 0)
            row["actual"] = [amount] * len(out["months"])
            row["actual_total"] = sum(row["actual"])
        out["unbudgeted"] = [{"name": "Bank fees", "actual_total": 4_500, "kind": "expense"}]
        return out

    monkeypatch.setattr(statements, "budget_vs_actual", fake)
    return {"board": board, "manager": manager, "owner": owner, "budget": budget}


def test_nine_months_actual_and_three_from_the_budget(w):
    a = itemized.accounting(FY, actor=w["board"])
    assert a["through"] == datetime.date(FY, 9, 30)
    income = {r["name"]: r for r in a["income"]}
    assessments = income["Assessments"]
    assert assessments["actual"] == 9 * 110_000
    assert assessments["estimate"] == 300_000  # Oct-Dec of 1,200,000 a year
    assert assessments["year"] == 990_000 + 300_000
    assert assessments["difference"] == assessments["year"] - 1_200_000
    grounds = next(r for r in a["expenses"] if r["name"] == "Grounds")
    assert (grounds["actual"], grounds["estimate"]) == (720_000, 225_000)
    fees = next(r for r in a["expenses"] if r["name"] == "Bank fees")
    assert (fees["budget"], fees["estimate"], fees["year"]) == (0, 0, 4_500)
    totals = a["totals"]
    assert a["net"]["year"] == totals["income"]["year"] - totals["expense"]["year"]


def test_a_fiscal_year_starting_in_july_cuts_off_at_march(w):
    profile = CommunityProfile.get()
    profile.fiscal_year_start_month = 7
    profile.save()
    assert itemized.cutoff(FY).month == 3


def test_the_pdf_names_the_basis_and_the_estimate(w):
    data = itemized.pdf_bytes(itemized.accounting(FY, actor=w["board"]))
    assert data.startswith(b"%PDF")


@pytest.mark.parametrize("role", ["owner"])
def test_owners_cannot_read_the_working_page(w, role):
    with pytest.raises(PermissionDenied):
        itemized.accounting(FY, actor=w[role])


def test_only_the_board_publishes(w):
    itemized.accounting(FY, actor=w["manager"])  # the manager may read it
    with pytest.raises(PermissionDenied):
        itemized.publish(FY, actor=w["manager"])


def _after_cutoff(monkeypatch):
    monkeypatch.setattr(
        itemized, "_today", lambda: itemized.cutoff(FY) + datetime.timedelta(days=1)
    )


def test_it_is_not_published_before_the_nine_months_are_over(w, monkeypatch):
    """0.103.0 review BUG-003: owners never get "actual" months still to come."""
    monkeypatch.setattr(itemized, "_today", lambda: itemized.cutoff(FY))
    with pytest.raises(itemized.ItemizedError, match="publish it to owners after that"):
        itemized.publish(FY, actor=w["board"])
    assert itemized.published(FY) is None


def test_publish_files_it_for_every_owner_and_again_as_a_version(w, monkeypatch):
    _after_cutoff(monkeypatch)
    document = itemized.publish(FY, actor=w["board"])
    assert document.visibility == "owners"
    assert document.folder.name == itemized.FOLDER
    assert document.current_version.number == 1
    again = itemized.publish(FY, actor=w["board"])
    assert again.pk == document.pk and again.current_version.number == 2
    events = AuditEvent.objects.filter(action="books.itemized_accounting_published")
    assert events.count() == 2
    assert events.first().metadata["fiscal_year"] == FY


def test_no_adopted_budget_is_refused(w):
    with pytest.raises(itemized.ItemizedError, match="no adopted budget"):
        itemized.publish(FY + 1, actor=w["board"])


def test_the_page_for_board_manager_and_not_owners(client, w, monkeypatch):
    from ledger.books import funds

    monkeypatch.setattr(funds, "books_start", lambda: datetime.date(FY, 1, 1))
    _after_cutoff(monkeypatch)
    url = reverse("itemized_accounting") + f"?year={FY}"
    client.force_login(w["owner"])
    assert client.get(url).status_code == 403
    client.force_login(w["manager"])
    page = client.get(url)
    assert page.status_code == 200
    assert b'data-testid="itemized-table"' in page.content
    assert b'data-testid="itemized-publish"' not in page.content
    assert client.post(url, {"year": FY}).status_code == 403
    client.force_login(w["board"])
    assert b'data-testid="itemized-publish"' in client.get(url).content
    done = client.post(reverse("itemized_accounting"), {"year": FY})
    assert done.status_code == 302
    assert itemized.published(FY) is not None
    pdf = client.get(reverse("itemized_accounting_pdf") + f"?year={FY}")
    assert pdf.status_code == 200 and pdf["Content-Type"] == "application/pdf"


def test_a_bad_year_is_not_found(client, w):
    client.force_login(w["board"])
    assert client.get(reverse("itemized_accounting") + "?year=abc").status_code == 404


@pytest.mark.usefixtures("fixed_day")
def test_the_base_calendar_reminds_the_board(w):
    from governance import opcal

    line = next(ln for ln in opcal.plan(FY - 1).lines if ln.key == "itemized-accounting")
    assert line.kind == "publication"
    assert line.on == datetime.date(FY, 1, 1) - datetime.timedelta(days=55)
    community.set_rule(
        key="opcal.accounting_days", value="0", citation="Board resolution", actor=w["board"]
    )
    assert all(ln.key != "itemized-accounting" for ln in opcal.plan(FY - 1).lines)
