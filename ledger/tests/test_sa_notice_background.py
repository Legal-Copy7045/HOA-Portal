"""The special assessment notice (owner 2026-12-07: one notice, one
approval): drafted from the assessment's page by the manager or a board
member; recorded once (append-only) only when a board member other than the
drafter approves it; then its emails go from the worker and its paper
letters are queued together. Owners and other roles reach nothing.

(Before 0.83.0 the board pressed Send and the worker emailed at once; these
tests replace that path's.)"""

from __future__ import annotations

from unittest import mock

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from comms import owner_comms
from community.models import ContactProfile, Person, Role
from community.tests.factories import make_member
from core import background
from core.models import BackgroundRun
from core.scoping import system_access
from ledger import special_assessments as sa_service
from ledger.models_finance_gaps import SpecialAssessmentNotice
from ledger.tests.test_finance_gaps import _levy, w  # noqa: F401

pytestmark = pytest.mark.django_db


def _consent(w):  # noqa: F811
    with system_access("t"):
        for owner in w["owners"]:
            ContactProfile.objects.update_or_create(
                person=Person.objects.get(user=owner), defaults={"electronic_notice_consent": True}
            )


def _sent():
    return [m for m in mail.outbox if "Pond dredging" in m.subject]


def _url(sa):
    return reverse("special_assessment_action", args=[sa.pk, "notice"])


@pytest.mark.parametrize("drafter", ["board", "manager"])
def test_the_press_drafts_and_the_approval_sends_once(client, w, drafter):  # noqa: F811
    _consent(w)
    sa = _levy(w)
    client.force_login(w[drafter])
    page = client.get(reverse("special_assessment_detail", args=[sa.pk])).content.decode()
    assert 'data-testid="sa-draft-notice"' in page
    response = client.post(_url(sa))
    comm = sa_service.notice_status(sa)["communication"]
    assert response["Location"] == reverse("owner_communication", args=[comm.pk])
    assert not _sent() and not SpecialAssessmentNotice.objects.exists()
    page = client.get(reverse("special_assessment_detail", args=[sa.pk])).content.decode()
    assert 'data-testid="sa-notice-drafted"' in page and 'data-testid="sa-draft-notice"' not in page
    approver = w["board2"]
    with mock.patch("core.background._defer"):
        owner_comms.approve(comm, actor=approver)
    run = BackgroundRun.objects.get(kind=owner_comms.RUN)
    background.execute(run.pk)
    assert len(_sent()) == 3
    notice = SpecialAssessmentNotice.objects.get(assessment=sa)
    assert notice.sent_by_id == approver.pk
    client.post(_url(sa))  # pressed again: refused, nothing more
    assert len(_sent()) == 3 and SpecialAssessmentNotice.objects.count() == 1


def test_a_failure_part_way_resumes_without_a_second_record_or_email(w):  # noqa: F811
    _consent(w)
    sa = _levy(w)
    comm = sa_service.draft_notice(sa, actor=w["board"])
    with mock.patch("core.background._defer"):
        owner_comms.approve(comm, actor=w["board2"])
    run = BackgroundRun.objects.get(kind=owner_comms.RUN)
    with mock.patch("django.core.mail.send_mail", side_effect=ConnectionError("relay")):
        assert background.execute(run.pk) == "failed"
    with mock.patch("core.background._defer"):
        background.start(
            owner_comms.RUN,
            actor=w["board2"],
            key=str(comm.pk),
            params={"communication_id": comm.pk},
        )
    assert background.execute(run.pk) == "done"
    assert len(_sent()) == 3 and len({m.to[0] for m in _sent()}) == 3
    assert SpecialAssessmentNotice.objects.count() == 1


@pytest.mark.parametrize("who", ["owner", "auditor"])
def test_others_neither_draft_approve_nor_watch(client, w, who):  # noqa: F811
    sa = _levy(w)
    comm = sa_service.draft_notice(sa, actor=w["manager"])
    user = w["owners"][0] if who == "owner" else make_member(roles=[Role.AUDITOR])
    client.force_login(user)
    assert client.post(_url(sa)).status_code in (403, 404)
    with pytest.raises(PermissionDenied):
        owner_comms.approve(comm, actor=user)
    with pytest.raises(PermissionDenied):
        sa_service.draft_notice(sa, actor=user)
    assert client.get(reverse("owner_communication", args=[comm.pk])).status_code in (403, 404)
