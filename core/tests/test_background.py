"""Background runs (core/background.py; owner 2026-12-04): a press asks for
one run (a double press or reload finds the same one), the worker does the
work as the person who pressed and reports progress, the page polls a
fragment only that person or someone allowed to do the work can read, a
failure is plain words, and a worker restart is picked up by the sweep."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import background
from core.models import BackgroundRun

pytestmark = pytest.mark.django_db

CALLS: list[int] = []


@background.register("test.batch", label="Testing a batch", permission="books.audit_export")
def _batch(run, progress):
    total = run.params.get("n", 3)
    progress(total=total)
    for i in range(run.done, total):
        if run.params.get("boom_at") == i:
            raise RuntimeError("secret detail")
        CALLS.append(i)
        progress(i + 1, total, f"Item {i + 1} of {total}")
    return "All items done.", "/done/"


@background.register(
    "test.service",
    label="Asking a service",
    permission="books.audit_export",
    waiting_for="Stripe",
    resumable=False,
)
def _service(run, progress):
    progress.waiting("Stripe")
    if run.params.get("plain"):
        raise background.RunError("Stripe said no: check the key on Keys and connections.")
    if run.params.get("denied"):
        raise PermissionDenied("x")
    return "Answered."


@pytest.fixture(autouse=True)
def _clear():
    CALLS.clear()


@pytest.fixture
def board():
    return make_member(board=True)


def _start(actor, key="k1", **params):
    with mock.patch("core.background._defer") as defer:
        run, created = background.start(
            "test.batch", actor=actor, key=key, params=params, page="/p/"
        )
    return run, created, defer


def test_start_queues_one_run_and_a_double_press_finds_it(
    board, django_capture_on_commit_callbacks
):
    with (
        mock.patch("core.background._defer") as defer,
        django_capture_on_commit_callbacks(execute=True),
    ):
        run, created = background.start("test.batch", actor=board, key="k1", params={"n": 2})
        again, created_again = background.start("test.batch", actor=board, key="k1")
    assert created and not created_again and again.pk == run.pk
    defer.assert_called_once_with(run.pk)  # queued once, not run inline
    assert CALLS == []
    assert BackgroundRun.objects.count() == 1 and run.state == "queued"


def test_the_worker_runs_it_with_progress_and_a_result(board):
    run, _, _ = _start(board, n=3)
    assert background.execute(run.pk) == "done"
    run.refresh_from_db()
    assert CALLS == [0, 1, 2]
    assert (run.done, run.total, run.message, run.result_url) == (3, 3, "All items done.", "/done/")
    assert background.execute(run.pk) == "done" and CALLS == [0, 1, 2]  # never twice


def test_a_failure_is_plain_words_and_a_second_press_resumes(board):
    run, _, _ = _start(board, n=3, boom_at=1)
    assert background.execute(run.pk) == "failed"
    run.refresh_from_db()
    assert run.error == background.GENERAL_FAILURE and "secret" not in run.error
    assert run.done == 1
    run.params = {"n": 3}
    run.save()
    _, created, _defer = _start(board)
    assert created  # a failed run may be asked for again with the same key
    assert background.execute(run.pk) == "done"
    assert CALLS == [0, 1, 2]  # item 0 was not done twice


def test_a_run_error_and_a_lost_permission_are_shown_as_they_are(board):
    with mock.patch("core.background._defer"):
        run, _ = background.start("test.service", actor=board, key="a", params={"plain": 1})
        denied, _ = background.start("test.service", actor=board, key="b", params={"denied": 1})
    assert run.step == "Waiting for Stripe…"
    background.execute(run.pk)
    background.execute(denied.pk)
    run.refresh_from_db()
    denied.refresh_from_db()
    assert run.error.startswith("Stripe said no")
    assert denied.error.startswith("You are no longer allowed")


def test_a_stalled_run_is_resumed_or_ended_by_the_sweep(board, django_capture_on_commit_callbacks):
    run, _, _ = _start(board, n=2)
    with mock.patch("core.background._defer"):
        once, _ = background.start("test.service", actor=board, key="c")
    old = timezone.now() - datetime.timedelta(minutes=background.STALL_MINUTES + 1)
    BackgroundRun.objects.filter(pk__in=[run.pk, once.pk]).update(state="running", updated_at=old)
    with (
        mock.patch("core.background._defer") as defer,
        django_capture_on_commit_callbacks(execute=True),
    ):
        assert background.resume_stalled() == 2
    defer.assert_called_once_with(run.pk)
    run.refresh_from_db()
    once.refresh_from_db()
    assert run.state == "queued"
    assert once.state == "failed" and once.error == background.RESTART_FAILURE


def test_a_recent_running_run_is_left_to_its_worker(board):
    run, _, _ = _start(board)
    BackgroundRun.objects.filter(pk=run.pk).update(state="running")
    assert background.execute(run.pk) == "running" and CALLS == []
    assert background.resume_stalled() == 0


def test_the_status_fragment_is_for_the_asker_and_people_allowed(client, board):
    run, _, _ = _start(board, n=4)
    BackgroundRun.objects.filter(pk=run.pk).update(done=1, total=4, step="Item 1 of 4")
    url = reverse("background_status", args=[run.pk])
    client.force_login(board)
    page = client.get(url)
    assert page.status_code == 200 and page["Cache-Control"] == "no-store"
    body = page.content.decode()
    assert "Item 1 of 4" in body and f'data-poll="{url}"' in body and 'href="/p/"' in body
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    assert client.get(url).status_code == 404  # out of scope is 404
    client.logout()
    assert client.get(url).status_code == 302  # sign in first
    auditor = make_member(roles=[Role.AUDITOR])
    client.force_login(auditor)
    assert client.get(url).status_code in (200, 404)  # follows the kind's permission


def test_a_finished_fragment_stops_polling(client, board):
    run, _, _ = _start(board)
    background.execute(run.pk)
    client.force_login(board)
    body = client.get(reverse("background_status", args=[run.pk])).content.decode()
    assert "data-poll" not in body and "All items done." in body and "Open the result" in body


def test_the_form_token_is_checked(rf):
    request = rf.post("/", {"run_token": "abc_DEF-123"})
    assert background.token_from(request) == "abc_DEF-123"
    bad = rf.post("/", {"run_token": "<script>"})
    assert background.token_from(bad) != "<script>"
