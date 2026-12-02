"""D-KEYS, owner decision 2026-12-02: the saved Ubuntu Pro token is opened
by the background worker alone. "Turn on Livepatch" and Re-apply host
security create the server task as "sealing" (the agent never claims it so)
and queue a worker job with the task's id only; the worker seals the token
for the agent's key and requests the task. Fictional token only."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from core import browser_ops, credentials, host_tasks
from core.models import CredentialReseal, CredentialValue, HostTask
from core.tests.test_keys_split import as_web
from core.tests.test_livepatch_reboot import CHECK, PRO_TOKEN, _mfa, ss
from core.tests.test_livepatch_reboot import admin as _admin
from core.tests.test_livepatch_reboot import agent_key as _agent_key

pytestmark = pytest.mark.django_db

admin = _admin
agent_key = _agent_key


def _save_token(admin):
    credentials.save(admin, "livepatch", {"UBUNTU_PRO_TOKEN": PRO_TOKEN})
    credentials.forget()


def test_web_cannot_open_the_saved_token(admin, settings):
    _save_token(admin)
    value = CredentialValue.objects.get(name="UBUNTU_PRO_TOKEN")
    assert not CredentialReseal.objects.filter(value=value).exists()  # no web copy
    with as_web(settings):
        assert credentials.get("UBUNTU_PRO_TOKEN") == ""
        assert credentials.is_set("UBUNTU_PRO_TOKEN") and host_tasks.pro_token_saved()
        with pytest.raises(credentials.Unreadable):
            credentials.open_value(value)
    assert credentials.get("UBUNTU_PRO_TOKEN") == PRO_TOKEN  # the worker


def test_turn_on_livepatch_from_web_queues_the_worker_with_the_task_id_only(
    client, admin, agent_key, settings, django_capture_on_commit_callbacks
):
    _save_token(admin)
    _mfa(client, admin)
    with (
        as_web(settings),
        mock.patch("core.tasks.seal_pro_token.defer") as defer,
        django_capture_on_commit_callbacks(execute=True),
    ):
        client.post(
            reverse("keys_service", args=["livepatch"]),
            {**CHECK, "action": "livepatch_on", "confirm": "on"},
        )
        task = HostTask.objects.get(kind="livepatch_on")
        page = client.get(reverse("host_task_detail", args=[task.pk])).content.decode()
        assert "background worker is handing the saved token" in page
    assert task.state == "sealing" and task.sealed_input == ""
    assert defer.call_args.kwargs == {"task_id": task.pk}
    # A second ask while it is handed over is refused.
    with as_web(settings), mock.patch("core.tasks.seal_pro_token.defer") as again:
        page = client.post(
            reverse("keys_service", args=["livepatch"]),
            {**CHECK, "action": "livepatch_on", "confirm": "on"},
            follow=True,
        ).content.decode()
    assert "already being handed to the server" in page and not again.called
    assert HostTask.objects.filter(kind="livepatch_on").count() == 1
    assert host_tasks.seal_pro_token(task.pk)
    task.refresh_from_db()
    assert task.state == "requested"
    assert ss.open_sealed(str(agent_key), task.sealed_input).decode() == PRO_TOKEN
    assert not host_tasks.seal_pro_token(task.pk)  # once only


def test_web_refuses_livepatch_without_the_agents_key(client, admin, settings):
    _save_token(admin)
    _mfa(client, admin)
    with as_web(settings), mock.patch("core.tasks.seal_pro_token.defer") as defer:
        page = client.post(
            reverse("keys_service", args=["livepatch"]),
            {**CHECK, "action": "livepatch_on", "confirm": "on"},
            follow=True,
        ).content.decode()
    assert "has not published its key" in page
    assert not HostTask.objects.exists() and not defer.called


def test_the_worker_fails_livepatch_closed_without_a_token(admin, agent_key):
    task = HostTask.objects.create(kind="livepatch_on", requested_by=admin, state="sealing")
    assert not host_tasks.seal_pro_token(task.pk)
    task.refresh_from_db()
    assert task.state == "failed" and "No Ubuntu Pro token" in task.summary
    assert task.sealed_input == ""


def test_reapply_host_security_without_a_token_needs_no_worker(admin, agent_key):
    task = host_tasks.request_task(admin, "harden_host")
    assert task.state == "requested" and task.sealed_input == ""


def test_host_security_waits_for_the_worker_and_nothing_else_starts_meanwhile(
    admin, agent_key, settings
):
    _save_token(admin)
    with as_web(settings):
        task = host_tasks.request_task(admin, "harden_host")
        assert task.state == "sealing"
        with pytest.raises(host_tasks.HostTaskRefused, match="already waiting or running"):
            host_tasks.request_task(admin, "harden_host")
    assert host_tasks.seal_pro_token(task.pk)
    task.refresh_from_db()
    assert ss.open_sealed(str(agent_key), task.sealed_input).decode() == PRO_TOKEN


def test_a_task_the_worker_never_handed_over_lapses(admin):
    task = HostTask.objects.create(kind="livepatch_on", requested_by=admin, state="sealing")
    HostTask.objects.filter(pk=task.pk).update(
        requested_at=timezone.now() - datetime.timedelta(minutes=host_tasks.SEALING_MINUTES + 1)
    )
    assert browser_ops.expire_stale() == 1
    task.refresh_from_db()
    assert task.state == "failed" and "background worker" in task.summary
