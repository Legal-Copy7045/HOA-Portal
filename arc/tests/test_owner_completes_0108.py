"""Owner 2026-12-14 (0.108.0): the owner marks their approved ARC project
complete; until then they are reminded after the planned completion date
(three months after the approval when none was given), then every three
months; 18 months after the approval the portal marks it complete."""

import datetime

import pytest
import time_machine
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from arc import completion, services
from arc.models import ArcRequest, ArcState, CompletionReminder
from arc.tests import test_arc
from core.workflow import WorkflowError

pytestmark = pytest.mark.django_db

w = test_arc.w


def _approved(w, planned=None):
    req = test_arc.submitted(w)
    if planned is not None:
        ArcRequest.objects.unscoped("t").filter(pk=req.pk).update(planned_completion=planned)
        req.refresh_from_db()
    services.decide(req, outcome=ArcState.APPROVED, actor=w["reviewer"])
    req.refresh_from_db()
    assert req.state == ArcState.APPROVED
    return req


def _at(days):
    return time_machine.travel(timezone.now() + datetime.timedelta(days=days), tick=False)


def test_the_owner_marks_their_project_complete(w, client):
    req = _approved(w)
    client.force_login(w["owner"])
    page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert "Mark my project complete" in page
    services.ARC.apply(req, "complete_owner", actor=w["owner"])
    req.refresh_from_db()
    assert req.state == ArcState.COMPLETED


def test_nobody_else_marks_it_as_the_owner_and_nobody_runs_the_automatic_step(w):
    req = _approved(w)
    with pytest.raises(WorkflowError):
        services.ARC.apply(req, "complete_owner", actor=w["stranger"])
    with pytest.raises(WorkflowError):
        services.ARC.apply(req, "auto_complete", actor=w["board"])
    req.refresh_from_db()
    assert req.state == ArcState.APPROVED


def test_reminders_after_three_months_then_every_three_months(w):
    req = _approved(w)
    mail.outbox.clear()
    with _at(80):
        assert completion.run_reminders() == 0
    with _at(95):
        assert completion.run_reminders() == 1
        assert "Is your project finished?" in mail.outbox[-1].subject
        assert completion.run_reminders() == 0  # once
    with _at(150):
        assert completion.run_reminders() == 0
    with _at(190):
        assert completion.run_reminders() == 1
    assert CompletionReminder.objects.filter(request=req).count() == 2


def test_the_planned_completion_date_starts_the_reminders(w):
    planned = timezone.localdate() + datetime.timedelta(days=20)
    _approved(w, planned=planned)
    with _at(19):
        assert completion.run_reminders() == 0
    with _at(22):
        assert completion.run_reminders() == 1


def test_eighteen_months_after_the_approval_it_is_marked_complete(w):
    req = _approved(w)
    with _at(500):
        assert completion.auto_complete() == 0
    with _at(560):
        assert completion.auto_complete() == 1
    req.refresh_from_db()
    assert req.state == ArcState.COMPLETED


def test_a_denied_project_is_never_completed(w):
    req = test_arc.submitted(w)
    services.decide(
        req, outcome=ArcState.DENIED, reasons="No", citation="Decl §9.3", actor=w["reviewer"]
    )
    with _at(600):
        assert completion.auto_complete() == 0
        assert completion.run_reminders() == 0


def test_a_project_marked_complete_is_not_reminded_about_by_a_run_under_way(w, monkeypatch):
    """D-STILL-NEEDED: marked complete after the run read its list."""
    from core import reminders

    req = _approved(w)
    assert reminders.needed(reminders.ref("arc_completion", req.pk))
    stale = completion._open_approved()
    services.ARC.apply(req, "complete_owner", actor=w["owner"])
    monkeypatch.setattr(completion, "_open_approved", lambda: stale)
    mail.outbox.clear()
    with _at(95):
        assert completion.run_reminders() == 0
    assert not mail.outbox and not CompletionReminder.objects.exists()
