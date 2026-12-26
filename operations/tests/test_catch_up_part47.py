"""Catch-up part 47 (#696, #698 and § 5303(b)): what owners are told about a budget or a
capital project the board approved, "Add" at the top of a page, and one press never marks a
bill paid. Fictional data only."""

from __future__ import annotations

import datetime
from types import SimpleNamespace

import pytest
from django.urls import reverse
from django.utils import timezone

from community import services as community
from core.policy import SYSTEM
from governance import meeting_workspace
from ledger import services as ledger
from ledger.models import Budget
from operations import capital_projects as cp
from operations.models_options import CapitalProjectApproval, ProjectState
from operations.tests.test_finance_options import _on, _paid_invoice, w  # noqa: F401

pytestmark = pytest.mark.django_db


def test_the_adopted_budgets_notice_names_the_right_to_reject_it():
    today = timezone.localdate()
    budget = Budget.objects.create(fiscal_year=today.year, status="adopted", adopted_on=today)
    until = today + datetime.timedelta(days=30)
    _subject, body, _facts = ledger.budget_notice_wording(budget, "adopted")
    assert f"Owners may reject this budget until {until:%B} {until.day}, {until.year}" in body
    assert "51% of all homes that can vote (68 Pa.C.S. § 5303(b))" in body
    community.set_rule(key="vote.budget_rejection_basis", value="cast", citation="t", actor=SYSTEM)
    assert "of the ballots cast" in ledger.budget_notice_wording(budget, "adopted")[1]
    budget.adopted_on = today - datetime.timedelta(days=31)  # sent again after the window
    assert "reject" not in ledger.budget_notice_wording(budget, "adopted")[1]


def test_an_approved_project_reminds_the_board_to_tell_owners(client, w):  # noqa: F811
    _on("capital_projects")
    project = cp.create(
        title="Basin outlet", budget_cents=100_000, funding="reserve", actor=w["manager"]
    )
    client.force_login(w["board"])
    url = reverse("capital_project_detail", args=[project.pk])
    assert "Tell every owner" not in client.get(url).content.decode()
    cp.ask_approval(project, resolution_ref="R-1", actor=w["manager"])
    cp.approve(project, actor=w["board"])
    project.refresh_from_db()
    until = timezone.localdate() + datetime.timedelta(days=30)
    assert project.state == ProjectState.APPROVED and cp.owners_may_reject_until(project) == until
    with pytest.MonkeyPatch.context() as m:  # the vote before it was approved is not the start
        m.setattr(cp, "current_approvals", lambda p: CapitalProjectApproval.objects.none())
        assert cp.owners_may_reject_until(project) == until
    page = client.get(url).content.decode()
    assert "Tell every owner about it" in page and reverse("announcements") in page
    later = timezone.now() + datetime.timedelta(days=32)
    with pytest.MonkeyPatch.context() as m:
        m.setattr(cp.timezone, "localdate", lambda at=None: (at or later).date())
        assert cp.owners_may_reject_until(project) is None
    assert CapitalProjectApproval.objects.filter(project=project).count() == 1


@pytest.mark.parametrize(
    ("page", "links"),
    [
        ("board_agenda", ["schedule", "add"]),
        ("invoices", ["by-hand"]),
        ("people", ["add-person"]),
        ("reserve_plan", ["add-component"]),
        ("vendors", ["new"]),
        ("tasks", ["new"]),
    ],
)
def test_add_is_a_button_at_the_top_that_opens_the_form(client, w, page, links):  # noqa: F811
    client.force_login(w["board"])
    html = client.get(reverse(page)).content.decode()
    for name in links:
        assert f'href="#{name}"' in html and f'id="{name}"' in html
        assert html.index(f'href="#{name}"') < html.index(f'id="{name}"')


def test_the_recurring_deadlines_tab_has_its_own(client, w):  # noqa: F811
    client.force_login(w["board"])
    html = client.get(reverse("tasks") + "?tab=deadlines").content.decode()
    assert 'href="#new-deadline"' in html and 'id="new-deadline"' in html


def test_a_payment_needs_how_it_was_paid_and_says_it_is_recorded(client, w):  # noqa: F811
    invoice = _paid_invoice(w, "P-1", 10_000, paid=False)
    client.force_login(w["board"])
    url = reverse("invoice_action", args=[invoice.pk, "pay"])
    data = {"paid_on": timezone.localdate().isoformat(), "amount_cents": "100.00"}
    page = client.post(url, {**data, "method": ""}, follow=True).content.decode()
    assert "Nothing was recorded" in page and not invoice.payments.exists()
    page = client.post(url, {**data, "method": "check"}, follow=True).content.decode()
    assert "Payment of $100.00 recorded." in page and invoice.payments.count() == 1


def test_a_meeting_too_late_for_its_notice_says_what_to_do():
    step = meeting_workspace.Step("notice", "Notice", "current", "")
    meeting = SimpleNamespace(starts_at=timezone.now() + datetime.timedelta(days=1))
    today = timezone.localdate()

    def line(on):
        return meeting_workspace.next_line(
            meeting, step, approval=None, publication=None, notice_by=on
        )

    assert line(today).startswith("Send the notice to owners by")
    assert "move the meeting to a later date" in line(today - datetime.timedelta(days=9))
    meeting.starts_at = timezone.now() - datetime.timedelta(hours=1)
    assert line(today - datetime.timedelta(days=9)).startswith("Mark the meeting held")
