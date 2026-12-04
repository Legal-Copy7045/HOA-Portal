"""The meeting notice goes out on the worker (owner 2026-12-04: one email
per owner never runs inside the page): the press queues one run per
meeting, the page shows its progress, a double press or reload finds the
same run, a failure is plain words, a restart resumes without emailing
anyone twice, and only the board (meeting.manage) can send or watch it."""

from __future__ import annotations

from unittest import mock

import pytest
from django.core import mail
from django.urls import reverse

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
    meeting = gov.create_meeting(
        title="Annual owners' meeting",
        kind="annual",
        starts_at=soon(),
        location="Clubhouse",
        actor=board,
    )
    return {"board": board, "owners": owners, "meeting": meeting}


def _url(meeting):
    return reverse("meeting_action", args=[meeting.pk, "notice"])


def _notices():
    return [m for m in mail.outbox if "Meeting notice" in m.subject]


def test_the_press_queues_the_notice_and_sends_nothing_inline(
    client, w, django_capture_on_commit_callbacks
):
    client.force_login(w["board"])
    with (
        mock.patch("core.background._defer") as defer,
        django_capture_on_commit_callbacks(execute=True),
    ):
        response = client.post(_url(w["meeting"]))
    assert response.status_code == 302 and response["Location"].endswith("#notice-run")
    run = BackgroundRun.objects.get(kind=gov.NOTICE_RUN)
    defer.assert_called_once_with(run.pk)
    assert _notices() == []  # nothing sent in the request
    w["meeting"].refresh_from_db()
    assert w["meeting"].notice_sent_at is None
    page = client.get(reverse("meeting_detail", args=[w["meeting"].pk])).content.decode()
    assert 'data-testid="background-run"' in page and "data-poll=" in page
    assert "Waiting for the background worker" in page
    assert 'data-testid="step-notice"' not in page  # no second button while it runs


def test_a_double_press_makes_one_run_and_one_set_of_emails(client, w, background_worker):
    client.force_login(w["board"])
    with mock.patch("core.background._defer"):
        client.post(_url(w["meeting"]))
        client.post(_url(w["meeting"]))
    assert BackgroundRun.objects.filter(kind=gov.NOTICE_RUN).count() == 1
    run = BackgroundRun.objects.get(kind=gov.NOTICE_RUN)
    background.execute(run.pk)
    background.execute(run.pk)
    assert len(_notices()) == 3
    run.refresh_from_db()
    assert run.state == "done" and run.done == run.total and "3 owner(s)" in run.message
    w["meeting"].refresh_from_db()
    assert w["meeting"].notice_sent_at is not None
    with background_worker():
        client.post(_url(w["meeting"]))  # after it went out: refused, not sent again
    assert len(_notices()) == 3


def test_the_worker_reports_progress_and_the_page_shows_it(client, w):
    client.force_login(w["board"])
    with mock.patch("core.background._defer"):
        client.post(_url(w["meeting"]))
    run = BackgroundRun.objects.get(kind=gov.NOTICE_RUN)
    seen = []
    real = background.Progress.__call__

    def spy(self, done=None, total=None, step=""):
        seen.append((done, total, step))
        return real(self, done, total, step)

    with mock.patch.object(background.Progress, "__call__", spy):
        background.execute(run.pk)
    assert any(step.startswith("Sending to owner 2 of") for _, _, step in seen)
    fragment = client.get(reverse("background_status", args=[run.pk])).content.decode()
    assert "Finished" in fragment and "Notice emailed to 3 owner(s)." in fragment


def test_a_restart_resumes_without_emailing_anyone_twice(client, w):
    client.force_login(w["board"])
    with mock.patch("core.background._defer"):
        client.post(_url(w["meeting"]))
    run = BackgroundRun.objects.get(kind=gov.NOTICE_RUN)
    calls = {"n": 0}
    from django.core.mail import send_mail as real_send

    def flaky(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise ConnectionError("smtp down")
        return real_send(*args, **kwargs)

    with mock.patch("governance.services.send_mail", side_effect=flaky):
        assert background.execute(run.pk) == "failed"
    run.refresh_from_db()
    assert run.error == background.GENERAL_FAILURE and "smtp" not in run.error
    assert len(_notices()) == 1 and run.done == 1
    w["meeting"].refresh_from_db()
    assert w["meeting"].notice_sent_at is None
    page = client.get(reverse("meeting_detail", args=[w["meeting"].pk])).content.decode()
    assert "Did not finish" in page and 'data-testid="step-notice"' in page  # press again
    with mock.patch("core.background._defer"):
        client.post(_url(w["meeting"]))  # the same run, queued again
    background.execute(run.pk)
    assert len(_notices()) == 3  # the first owner was not emailed twice
    recipients = sorted(m.to[0] for m in _notices())
    assert len(set(recipients)) == 3


@pytest.mark.parametrize("who", ["owner", "manager_without_rights", "anonymous"])
def test_only_the_board_sends_or_watches_the_notice(client, w, who):
    with mock.patch("core.background._defer"):
        run, _ = gov.queue_notice(w["meeting"], actor=w["board"])
    if who == "owner":
        client.force_login(w["owners"][0])
    elif who == "manager_without_rights":
        client.force_login(make_member(roles=[Role.AUDITOR]))
    assert client.post(_url(w["meeting"])).status_code in (302, 403, 404)
    assert BackgroundRun.objects.filter(kind=gov.NOTICE_RUN).count() == 1
    status = client.get(reverse("background_status", args=[run.pk])).status_code
    assert status == (302 if who == "anonymous" else 404)


def test_an_executive_session_is_refused_before_queueing(w):
    executive = gov.create_meeting(
        title="Exec", kind="executive", starts_at=soon(), location="Room", actor=w["board"]
    )
    with pytest.raises(gov.GovernanceError):
        gov.queue_notice(executive, actor=w["board"])
    assert not BackgroundRun.objects.exists()
