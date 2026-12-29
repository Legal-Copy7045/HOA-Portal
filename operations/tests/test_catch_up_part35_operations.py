"""Catch-up 0.179.3 (part 35), operations: open points of the CodeRabbit sweep
(#392). A capital project approved again after its budget changed, deadlines
edited from an old page, who a task may go to, and what the declarations page
fills in. Fictional data only."""

from __future__ import annotations

import datetime

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from community.models import Role
from community.tests.factories import LotFactory, make_member
from documents.tests.test_insurance_simplified import board  # noqa: F401
from operations import capital_projects as cp
from operations import declarations, services
from operations.declarations_models import DeclarationsReading
from operations.models import ComplianceItem
from operations.models_options import CapitalProjectApproval
from operations.tests.test_finance_options import w  # noqa: F401
from operations.views import TaskForm

pytestmark = pytest.mark.django_db
TODAY = datetime.date(2026, 7, 1)


def test_the_same_member_approves_a_changed_budget_again(w):  # noqa: F811
    project = cp.create(
        title="Entrance sign", budget_cents=600_000, funding="reserve", actor=w["manager"]
    )
    cp.ask_approval(project, resolution_ref="R-1", actor=w["manager"])
    cp.approve(project, actor=w["board"])
    project.refresh_from_db()
    type(project).objects.filter(pk=project.pk).update(budget_cents=700_000)
    project.refresh_from_db()
    assert not cp.current_approvals(project).exists()
    cp.approve(project, actor=w["board"])
    assert cp.current_approvals(project).count() == 1
    assert CapitalProjectApproval.objects.filter(project=project).count() == 2
    with pytest.raises(cp.ProjectError, match="already approved"):
        cp.approve(project, actor=w["board"])


# --- Tasks, deadlines and requests -----------------------------------------------------------


def _item(actor, **kw):
    fields = {
        "title": "Insurance renewal",
        "category": "insurance",
        "due_on": datetime.date(2027, 1, 15),
        "recurrence": "monthly",
        "remind_days": 30,
    }
    return services.save_compliance_item(actor=actor, **{**fields, **kw})


def test_an_old_edit_form_does_not_move_a_finished_deadline_back(client, board):  # noqa: F811
    item = _item(board)
    seen = item.due_on
    services.complete_compliance_item(item, actor=board, seen_due_on=seen)
    client.force_login(board)
    page = reverse("tasks") + "?tab=deadlines"
    post = {
        "item": item.pk,
        "title": item.title,
        "category": item.category,
        "recurrence": item.recurrence,
        "due_on": seen.isoformat(),
        "remind_days": "30",
        "notes": "Ask the agent",
    }
    answer = client.post(page, {**post, "seen_due_on": seen.isoformat()}, follow=True)
    assert "This deadline changed since you opened it" in answer.content.decode()
    now = ComplianceItem.objects.unscoped("test").get(pk=item.pk)
    assert now.due_on == datetime.date(2027, 2, 15) and now.notes == ""
    once = _item(board, recurrence="once")
    services.complete_compliance_item(once, actor=board, seen_due_on=once.due_on)
    old = {**post, "item": once.pk, "recurrence": "once", "seen_due_on": once.due_on.isoformat()}
    answer = client.post(page, {**old, "due_on": "2027-03-01"}, follow=True)
    assert "This deadline changed since you opened it" in answer.content.decode()
    # Opened again, the same change is saved, and the date may be moved on purpose.
    client.post(page, {**post, "seen_due_on": "2027-02-15", "due_on": "2027-03-01"})
    now.refresh_from_db()
    assert now.due_on == datetime.date(2027, 3, 1) and now.notes == "Ask the agent"


def test_a_task_goes_only_to_someone_who_can_open_it(board):  # noqa: F811
    owner = make_member(lots=[LotFactory()])
    manager = make_member(roles=[Role.MANAGER])
    gone = make_member(roles=[Role.MANAGER])
    gone.is_active = False
    gone.save()
    offered = set(TaskForm(user=board).fields["assignee"].queryset)
    assert {board.person, manager.person} <= offered
    assert owner.person not in offered and gone.person not in offered
    form = TaskForm({"title": "Call the roofer", "assignee": owner.person.pk}, user=board)
    assert not form.is_valid() and "assignee" in form.errors


def test_the_notice_of_a_resolved_request_carries_the_new_status(client, board, monkeypatch):  # noqa: F811
    from operations import request_views

    lot = LotFactory()
    owner = make_member(lots=[lot])
    req = services.submit_request(
        lot=lot,
        request_type="general",
        subject="Street light",
        description="It is out.",
        actor=owner,
    )
    told = []
    monkeypatch.setattr(
        request_views.threads, "notify_owner_side", lambda kind, r, **kw: told.append(r.state)
    )
    client.force_login(board)
    client.post(reverse("request_action", args=[req.pk, "resolve"]), {"note": "Fixed today"})
    assert told == ["resolved"]


def test_my_requests_names_a_pending_permit_as_the_other_pages_do():
    from arc import shown
    from arc.models import ArcRequest, ArcState

    row = ArcRequest(state=ArcState.APPROVED_PENDING_PERMIT)
    assert row.state_label != row.get_state_display()
    from pathlib import Path

    text = (Path(__file__).resolve().parents[1] / "my_requests.py").read_text()
    # The owner's words for a step, which keep the pending permit's own label (#722).
    assert '"state_label": shown.label(r)' in text
    assert shown.label(row) == row.state_label


# --- The declarations page -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "plain", "zero"), [("0.00", None, 0), ("$1,000", 100_000, 100_000), ("-1", None, None)]
)
def test_a_printed_zero_counts_where_zero_makes_sense(text, plain, zero):
    assert declarations.parse_cents(text) == plain
    assert declarations.parse_cents(text, zero=True) == zero


def _package(actor, **kw):
    return DeclarationsReading.objects.create(
        state="read",
        created_by=actor,
        proposal={
            "carrier": "Example Mutual (fictional)",
            "policy_type": "package",
            "premium_cents": 380_000,
            "coverages": [
                {"kind": "fidelity", "coverage_cents": 5_000_000, "premium_cents": 20_000}
            ],
            "lines": [{"kind": "gl_occurrence", "name": "", "limit_cents": 100_000_000}],
            "unclear": [],
        },
        **kw,
    )


def test_a_fidelity_form_keeps_the_fidelity_figures_of_a_package(board):  # noqa: F811
    reading = _package(board)
    fixed = declarations.prefill(reading, kind="fidelity")["initial"]
    assert (fixed["coverage_cents"], fixed["premium_cents"]) == (5_000_000, 20_000)
    assert declarations.prefill(reading, kind="fidelity")["coverage_rows"] is None
    assert declarations.prefill(reading, kind="package")["coverage_rows"]
    # No figure of the page is the total of one coverage it does not name.
    other = declarations.prefill(reading, kind="d_and_o")["initial"]
    assert "coverage_cents" not in other and "premium_cents" not in other
    package = declarations.prefill(reading, kind="package")["initial"]
    assert (package["coverage_cents"], package["premium_cents"]) == (100_000_000, 380_000)


def test_another_file_on_the_form_is_not_filed_as_the_page_read(client, board):  # noqa: F811
    reading = _package(board)
    client.force_login(board)
    today = timezone.localdate()
    pdf = b"%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF"
    page = reverse("renewal_policy_new")
    form = client.get(f"{page}?reading={reading.pk}")
    data = {}
    for key in ("part_set", "line_set"):
        fs = form.context.get(key)
        if fs is not None:
            data.update({f"{fs.prefix}-{k}": v for k, v in fs.management_form.initial.items()})
    client.post(
        f"{page}?reading={reading.pk}",
        {
            **data,
            "reading": reading.pk,
            "kind": "fidelity",
            "carrier": "Example Mutual (fictional)",
            "coverage_cents": "50000.00",
            "starts_on": today.isoformat(),
            "ends_on": (today + datetime.timedelta(days=365)).isoformat(),
            "file": SimpleUploadedFile("other.pdf", pdf, content_type="application/pdf"),
        },
    )
    from documents.models import InsurancePolicy

    policy = InsurancePolicy.objects.get()
    assert policy.document_id is not None
    reading.refresh_from_db()
    assert reading.document_id is None
