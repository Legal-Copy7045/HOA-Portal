"""The budget notice goes out on the worker (owner 2026-12-04): the press
queues a run (the form's token makes a double press or reload the same
run), the budget page shows its progress, a failure is plain words and a
second press resumes without emailing an address twice; only the board
(budget.manage) sends it or watches it."""

from __future__ import annotations

from unittest import mock

import pytest
from django.core import mail
from django.urls import reverse

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import background
from core.models import BackgroundRun
from ledger import services as ledger
from operations.tests.test_compliance import _consenting_owner, board, budget  # noqa: F401

pytestmark = pytest.mark.django_db


def _post(client, budget, press="tok-1"):  # noqa: F811
    return client.post(
        reverse("budget_detail", args=[budget.pk]), {"notice": "proposed", "run_token": press}
    )


def _sent():
    return [m for m in mail.outbox if "Proposed budget" in m.subject]


def test_the_press_queues_the_notice_and_the_page_shows_progress(
    client,
    board,  # noqa: F811
    budget,  # noqa: F811
    django_capture_on_commit_callbacks,
):
    _consenting_owner()
    client.force_login(board)
    page = client.get(reverse("budget_detail", args=[budget.pk])).content.decode()
    assert 'name="run_token"' in page and 'data-busy="Sending…"' in page
    with (
        mock.patch("core.background._defer") as defer,
        django_capture_on_commit_callbacks(execute=True),
    ):
        response = _post(client, budget)
    assert response.status_code == 302 and response["Location"].endswith("#notice-run")
    run = BackgroundRun.objects.get(kind=ledger.BUDGET_NOTICE_RUN)
    defer.assert_called_once_with(run.pk)
    assert _sent() == []  # nothing inline
    page = client.get(reverse("budget_detail", args=[budget.pk])).content.decode()
    assert "data-poll=" in page and "Waiting for the background worker" in page
    assert "disabled" in page  # the send buttons wait while it runs


def test_a_double_press_is_one_run_and_one_email_each(client, board, budget):  # noqa: F811
    _consenting_owner()
    _consenting_owner()
    client.force_login(board)
    with mock.patch("core.background._defer"):
        _post(client, budget)
        _post(client, budget)  # the same token: a reload
        _post(client, budget, press="tok-2")  # a new press while the first runs
    assert BackgroundRun.objects.filter(kind=ledger.BUDGET_NOTICE_RUN).count() == 1
    run = BackgroundRun.objects.get()
    assert background.execute(run.pk) == "done"
    assert len(_sent()) == 2
    run.refresh_from_db()
    assert run.done == run.total == 2 and "2 address" in run.message
    budget.refresh_from_db()
    assert budget.proposed_notice_sent_at is not None


def test_a_failure_is_plain_and_a_second_press_resumes(client, board, budget):  # noqa: F811
    _consenting_owner()
    _consenting_owner()
    client.force_login(board)
    with mock.patch("core.background._defer"):
        _post(client, budget)
    run = BackgroundRun.objects.get()
    from django.core.mail import send_mail as real

    calls = {"n": 0}

    def flaky(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise TimeoutError("relay")
        return real(*args, **kwargs)

    with mock.patch("django.core.mail.send_mail", side_effect=flaky):
        assert background.execute(run.pk) == "failed"
    run.refresh_from_db()
    assert run.error == background.GENERAL_FAILURE and len(_sent()) == 1
    page = client.get(reverse("budget_detail", args=[budget.pk])).content.decode()
    assert "Did not finish" in page
    with mock.patch("core.background._defer"):
        _post(client, budget)  # the same form again: the same run, queued again
    background.execute(run.pk)
    assert len(_sent()) == 2 and len({m.to[0] for m in _sent()}) == 2


@pytest.mark.parametrize("role", [Role.MANAGER, Role.AUDITOR, None])
def test_only_the_board_sends_or_watches_it(client, board, budget, role):  # noqa: F811
    with mock.patch("core.background._defer"):
        run, _ = ledger.queue_budget_notice(budget, stage="proposed", actor=board, token="t")
    user = make_member(roles=[role]) if role else make_member(lots=[LotFactory()])
    client.force_login(user)
    assert _post(client, budget, press="x").status_code in (403, 404)
    assert BackgroundRun.objects.count() == 1
    assert client.get(reverse("background_status", args=[run.pk])).status_code == 404


def test_the_adopted_notice_is_refused_for_a_draft_before_queueing(board, budget):  # noqa: F811
    with pytest.raises(ledger.LedgerError):
        ledger.queue_budget_notice(budget, stage="adopted", actor=board, token="t")
    assert not BackgroundRun.objects.exists()
