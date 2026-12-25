"""The meeting notice (owner 2026-12-07: one notice, one approval): the
manager or a board member drafts it from the meeting; nothing goes out
until a board member other than the drafter approves it; then its emails go
from the worker (one run per notice, ``comms.owner_communication``: a page
reload finds the same run, a failure is plain words, a restart resumes
without emailing anyone twice) and its paper letters are queued at once.
Owners and other roles can neither draft, approve nor watch it.

(Before 0.83.0 the board, or the manager, pressed Send and the worker
emailed at once: that path is gone; these tests replace it.)"""

from __future__ import annotations

from unittest import mock

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from comms import owner_comms
from community.models import ContactProfile, Role
from community.tests.factories import LotFactory, make_member
from core import background
from core.models import BackgroundRun
from core.scoping import system_access
from governance import services as gov
from governance.tests.test_governance import soon

pytestmark = pytest.mark.django_db


@pytest.fixture
def w():
    owners = [make_member(lots=[LotFactory()]) for _ in range(3)]
    with system_access("test setup"):
        for owner in owners:
            ContactProfile.objects.update_or_create(
                person=owner.person, defaults={"electronic_notice_consent": True}
            )
    board = make_member(board=True)
    board2 = make_member(board=True)
    manager = make_member(roles=[Role.MANAGER])
    meeting = gov.create_meeting(
        title="Annual owners' meeting",
        kind="annual",
        starts_at=soon(),
        location="Clubhouse",
        agenda="1. Budget for next year",
        actor=board,
    )
    return {
        "board": board,
        "board2": board2,
        "manager": manager,
        "owners": owners,
        "meeting": meeting,
    }


def _url(meeting):
    return reverse("meeting_action", args=[meeting.pk, "notice"])


def _notices(comm):
    return [m for m in mail.outbox if m.subject.endswith(comm.subject)]


def _approved(w):
    comm = gov.draft_notice(w["meeting"], actor=w["manager"])
    with mock.patch("core.background._defer"):
        owner_comms.approve(comm, actor=w["board"])
    return comm, BackgroundRun.objects.get(kind=owner_comms.RUN)


@pytest.mark.parametrize("drafter", ["board", "manager"])
def test_drafting_sends_nothing(client, w, drafter):
    client.force_login(w[drafter])
    response = client.post(_url(w["meeting"]))
    comm = gov.notice_status(w["meeting"])["communication"]
    assert response["Location"] == reverse("owner_communication", args=[comm.pk])
    assert not mail.outbox and not BackgroundRun.objects.exists()
    w["meeting"].refresh_from_db()
    assert w["meeting"].notice_sent_at is None
    page = client.get(
        reverse("meeting_detail", args=[w["meeting"].pk]) + "?step=notice"
    ).content.decode()
    assert 'data-testid="notice-communication"' in page
    assert 'data-testid="step-notice"' not in page  # no second draft while one waits


def test_approval_queues_one_run_and_one_set_of_emails(client, w, background_worker):
    comm, run = _approved(w)
    background.execute(run.pk)
    background.execute(run.pk)  # a second execution sends nothing more
    assert len(_notices(comm)) == 3
    run.refresh_from_db()
    assert run.state == "done" and run.done == run.total and "Emailed 3 owner(s)" in run.message
    w["meeting"].refresh_from_db()
    assert w["meeting"].notice_sent_at is not None
    client.force_login(w["board"])
    with background_worker():
        client.post(_url(w["meeting"]))  # after it went out: refused, not sent again
    assert len(_notices(comm)) == 3


def test_the_worker_reports_progress_and_the_page_shows_it(client, w):
    comm, run = _approved(w)
    seen = []
    real = background.Progress.__call__

    def spy(self, done=None, total=None, step=""):
        seen.append((done, total, step))
        return real(self, done, total, step)

    with mock.patch.object(background.Progress, "__call__", spy):
        background.execute(run.pk)
    assert any(step.startswith("Emailing owner 2 of") for _, _, step in seen)
    client.force_login(w["manager"])
    fragment = client.get(reverse("background_status", args=[run.pk])).content.decode()
    assert "Finished" in fragment and "Emailed 3 owner(s)." in fragment
    page = client.get(reverse("owner_communication", args=[comm.pk])).content.decode()
    assert 'data-testid="notice-sent"' in page


def test_a_restart_resumes_without_emailing_anyone_twice(w):
    comm, run = _approved(w)
    calls = {"n": 0}
    from django.core.mail import send_mail as real_send

    def flaky(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise ConnectionError("smtp down")
        return real_send(*args, **kwargs)

    with mock.patch("django.core.mail.send_mail", side_effect=flaky):
        assert background.execute(run.pk) == "failed"
    run.refresh_from_db()
    assert run.error == background.GENERAL_FAILURE and "smtp" not in run.error
    assert len(_notices(comm)) == 1 and run.done == 1
    with mock.patch("core.background._defer"):
        background.start(
            owner_comms.RUN,
            actor=w["board"],
            key=str(comm.pk),
            params={"communication_id": comm.pk},
        )  # the same run, queued again
    background.execute(run.pk)
    recipients = sorted(m.to[0] for m in _notices(comm))
    assert len(recipients) == 3 and len(set(recipients)) == 3


@pytest.mark.parametrize("who", ["owner", "auditor", "anonymous"])
def test_others_neither_draft_approve_nor_watch(client, w, who):
    comm, run = _approved(w) if who != "anonymous" else (None, None)
    if who == "anonymous":
        comm = gov.draft_notice(w["meeting"], actor=w["manager"])
        with mock.patch("core.background._defer"):
            owner_comms.approve(comm, actor=w["board"])
        run = BackgroundRun.objects.get(kind=owner_comms.RUN)
    user = None
    if who == "owner":
        user = w["owners"][0]
    elif who == "auditor":
        user = make_member(roles=[Role.AUDITOR])
    if user is not None:
        client.force_login(user)
        with pytest.raises(PermissionDenied):
            owner_comms.approve(comm, actor=user)
    assert client.post(_url(w["meeting"])).status_code in (302, 403, 404)
    status = client.get(reverse("background_status", args=[run.pk])).status_code
    assert status == (302 if who == "anonymous" else 404)
    assert client.get(reverse("owner_communication", args=[comm.pk])).status_code in (
        302,
        403,
        404,
    )


def test_an_executive_session_is_refused_before_drafting(w):
    executive = gov.create_meeting(
        title="Exec", kind="executive", starts_at=soon(), location="Room", actor=w["board"]
    )
    with pytest.raises(gov.GovernanceError):
        gov.draft_notice(executive, actor=w["board"])
    assert gov.notice_status(executive) is None
