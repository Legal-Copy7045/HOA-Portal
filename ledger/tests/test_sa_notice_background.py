"""The special assessment notice goes out on the worker (owner
2026-12-04): the press queues one run per assessment, the page shows its
progress, the notice is recorded once (append-only) and a restart resumes
the emails without sending an address twice; only those who levy
(special_assessment.levy) send it or watch it."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
from django.core import mail
from django.urls import reverse

from community.models import ContactProfile, Person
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


def test_the_press_queues_once_and_the_page_shows_progress(client, w):  # noqa: F811
    _consent(w)
    sa = _levy(w)
    client.force_login(w["board"])
    with mock.patch("core.background._defer"):
        response = client.post(_url(sa))
        client.post(_url(sa))  # a double press
    assert response["Location"].endswith("#notice-run")
    assert BackgroundRun.objects.count() == 1 and _sent() == []
    assert not SpecialAssessmentNotice.objects.exists()  # nothing inside the request
    detail = reverse("special_assessment_detail", args=[sa.pk])
    page = client.get(detail).content.decode()
    assert "data-poll=" in page and _url(sa) not in page
    run = BackgroundRun.objects.get()
    assert background.execute(run.pk) == "done"
    assert len(_sent()) == len(w["owners"])
    assert SpecialAssessmentNotice.objects.count() == 1
    run.refresh_from_db()
    assert run.message.startswith(f"Notice emailed to {len(w['owners'])} address(es).")


def test_a_failure_part_way_resumes_without_a_second_record_or_email(client, w):  # noqa: F811
    _consent(w)
    sa = _levy(w)
    client.force_login(w["board"])
    with mock.patch("core.background._defer"):
        client.post(_url(sa))
    run = BackgroundRun.objects.get()
    from django.core.mail import send_mail as real

    calls = {"n": 0}

    def flaky(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise ConnectionError("relay")
        return real(*args, **kwargs)

    with mock.patch("django.core.mail.send_mail", side_effect=flaky):
        assert background.execute(run.pk) == "failed"
    run.refresh_from_db()
    assert run.error == background.GENERAL_FAILURE and len(_sent()) == 1
    page = client.get(reverse("special_assessment_detail", args=[sa.pk])).content.decode()
    assert "Did not finish" in page and _url(sa) in page  # press again to finish
    with mock.patch("core.background._defer"):
        client.post(_url(sa))
    assert background.execute(run.pk) == "done"
    assert len(_sent()) == len(w["owners"]) and len({m.to[0] for m in _sent()}) == len(_sent())
    assert SpecialAssessmentNotice.objects.count() == 1


def test_only_those_who_levy_send_or_watch(client, w):  # noqa: F811
    sa = _levy(w)
    with mock.patch("core.background._defer"):
        run, _ = sa_service.queue_notice(sa, actor=w["board"])
    client.force_login(w["owners"][0])
    assert client.post(_url(sa)).status_code in (403, 404)
    assert client.get(reverse("background_status", args=[run.pk])).status_code == 404
    assert BackgroundRun.objects.count() == 1


def test_a_worker_that_died_after_recording_the_notice_still_delivers_it(
    client,
    w,  # noqa: F811
):
    """0.82.0 review R-6: the notice was committed but the run never saved
    "recorded" (the worker died in between). The resumed run takes the
    paper count and mailing from the notice and emails everyone once."""
    _consent(w)
    sa = _levy(w)
    client.force_login(w["board"])
    with mock.patch("core.background._defer"):
        client.post(_url(sa))
    run = BackgroundRun.objects.get()
    real_send = sa_service.send_notice

    def send_then_die(*args, **kwargs):
        real_send(*args, **kwargs)
        raise RuntimeError("worker died")

    with mock.patch.object(sa_service, "send_notice", side_effect=send_then_die):
        assert background.execute(run.pk) == "failed"
    run.refresh_from_db()
    assert not run.params.get("recorded") and _sent() == []
    notice = SpecialAssessmentNotice.objects.get()
    with mock.patch("core.background._defer"):
        client.post(_url(sa))
    assert background.execute(run.pk) == "done"
    assert len(_sent()) == len(w["owners"]) and len({m.to[0] for m in _sent()}) == len(_sent())
    assert SpecialAssessmentNotice.objects.count() == 1
    run.refresh_from_db()
    assert run.params["recorded"] is True
    assert run.params["mailing_id"] == notice.mailing_id and run.params["paper"] == notice.paper


def test_a_notice_from_before_the_run_is_not_sent_again(w):  # noqa: F811
    """The resume above is only for the run's own notice: one recorded
    before the run was queued still refuses (no address emailed twice)."""
    _consent(w)
    sa = _levy(w)
    with mock.patch("core.background._defer"):
        run, _ = sa_service.queue_notice(sa, actor=w["board"])
    sa_service.send_notice(sa, actor=w["board"])
    sent = len(_sent())
    BackgroundRun.objects.filter(pk=run.pk).update(
        created_at=SpecialAssessmentNotice.objects.get().created_at + datetime.timedelta(seconds=1)
    )
    assert background.execute(run.pk) == "failed"
    run.refresh_from_db()
    assert "already sent" in run.error
    assert len(_sent()) == sent
