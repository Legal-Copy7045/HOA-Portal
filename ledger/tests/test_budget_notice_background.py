"""The budget notices (owner 2026-12-07: one notice, one approval): the
manager or a board member drafts the proposed or adopted notice from the
budget page; a board member other than the drafter approves it; then the
emails go from the worker and the paper letters are queued together. A
revised budget may be noticed again. Owners and other roles reach nothing.

(Before 0.83.0 the board pressed Send and the worker emailed at once; these
tests replace that path's.)"""

from __future__ import annotations

from unittest import mock

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from comms import owner_comms
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import background
from core.models import BackgroundRun
from ledger import services as ledger
from operations.tests.test_compliance import _consenting_owner, board, budget  # noqa: F401

pytestmark = pytest.mark.django_db


def _post(client, budget, stage="proposed"):  # noqa: F811
    return client.post(reverse("budget_detail", args=[budget.pk]), {"notice": stage})


def _sent():
    return [m for m in mail.outbox if "Proposed budget" in m.subject]


@pytest.mark.parametrize("drafter", ["board", "manager"])
def test_the_press_drafts_and_the_approval_sends(client, board, budget, drafter):  # noqa: F811
    _consenting_owner()
    _consenting_owner()
    user = board if drafter == "board" else make_member(roles=[Role.MANAGER])
    client.force_login(user)
    response = _post(client, budget)
    comm = ledger.budget_notice_status(budget, "proposed")["communication"]
    assert response["Location"] == reverse("owner_communication", args=[comm.pk])
    assert not _sent() and not BackgroundRun.objects.exists()
    budget.refresh_from_db()
    assert budget.proposed_notice_sent_at is None
    approver = make_member(board=True)
    with mock.patch("core.background._defer"):
        owner_comms.approve(comm, actor=approver)
    background.execute(BackgroundRun.objects.get(kind=owner_comms.RUN).pk)
    assert len(_sent()) == 2
    budget.refresh_from_db()
    assert budget.proposed_notice_sent_at is not None
    page = client.get(reverse("budget_detail", args=[budget.pk])).content.decode()
    assert 'data-testid="budget-notice-proposed"' in page


@pytest.mark.parametrize("role", [Role.AUDITOR, None])
def test_others_neither_draft_approve_nor_watch(client, board, budget, role):  # noqa: F811
    comm = ledger.draft_budget_notice(budget, stage="proposed", actor=board)
    user = make_member(roles=[role]) if role else make_member(lots=[LotFactory()])
    client.force_login(user)
    assert _post(client, budget).status_code in (403, 404)
    with pytest.raises(PermissionDenied):
        owner_comms.approve(comm, actor=user)
    assert client.get(reverse("owner_communication", args=[comm.pk])).status_code in (403, 404)


def test_the_adopted_notice_is_refused_for_a_draft(board, budget):  # noqa: F811
    with pytest.raises(ledger.LedgerError):
        ledger.draft_budget_notice(budget, stage="adopted", actor=board)
    assert ledger.budget_notice_status(budget, "adopted") is None
