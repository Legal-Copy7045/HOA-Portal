"""Persona walks for 0.90.0 (D198): System status -> Use preview of the next
release, on a test system only. The sysadmin sees the preview the server
would install with the warning and a Backup now link, asks for it (the task
copies the tag and commit the server's check found; the board is emailed;
audited with ids and labels only), sees "Preview of <version>" while it runs
with Back to the release; nobody else asks; the production stage hides and
refuses it.

Every scenario runs in the shared persona world's savepoint (no committed
test) and asserts what changed, and that a refusal changed nothing. All data
is fictional."""

from __future__ import annotations

import pytest
from django.urls import reverse
from django.utils import timezone

from core.tests.ops_pages import ops_page
from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db

COMMIT = "0123456789abcdef0123456789abcdef01234567"


@pytest.fixture
def test_system(settings, world):
    from core.models import UpdateStatus
    from core.scoping import system_access

    settings.DEPLOYMENT_STAGE = "poc"
    with system_access("persona: a test system with a preview"):
        UpdateStatus.objects.update_or_create(
            pk=1,
            defaults={
                "agent_seen_at": timezone.now(),
                "running_commit": "abc1234",
                "preview": {
                    "tag": "preview/0.90.0-1",
                    "version": "0.90.0",
                    "number": 1,
                    "commit": COMMIT,
                    "notes": "- New: Use preview.",
                    "seen_at": "2026-12-10T15:04:00+00:00",
                    "running_tag": "",
                },
            },
        )
    return settings


def _preview_tasks():
    from core.models import HostTask
    from core.scoping import system_access

    with system_access("persona: server tasks"):
        return list(HostTask.objects.filter(kind=HostTask.Kind.INSTALL_PREVIEW))


@pytest.mark.scenario("server.release_preview", persona="sysadmin")
def test_the_sysadmin_uses_the_preview_and_the_board_is_told(world, as_, effects, test_system):
    client = as_("sysadmin")
    status = ops_page(client, "system_status").content.decode()
    assert 'data-testid="use-preview"' in status
    page = client.get(reverse("system_preview"))
    assert page.status_code == 200  # the sign-in's check is fresh
    text = page.content.decode()
    assert "0.90.0" in text and COMMIT[:7] in text and "New: Use preview." in text
    assert "A preview may change before release. Take a backup first." in text
    assert reverse("backup_now") in text
    for words in (".sh", "sudo", "manage.py", "infra/poc", "--preview-tag"):
        assert words not in text
    effects.mark()
    response = client.post(reverse("system_preview"), {"confirm": "on", "commit": COMMIT})
    (task,) = _preview_tasks()
    assert response["Location"] == reverse("host_task_detail", args=[task.pk])
    assert (task.preview_tag, task.preview_commit) == ("preview/0.90.0-1", COMMIT)
    assert task.requested_by_id == world.user("sysadmin").pk
    (event,) = effects.audit("system.preview_requested")
    assert event.metadata == {
        "tag": "preview/0.90.0-1",
        "version": "0.90.0",
        "commit": COMMIT,
        "waits_for_approval": False,
    }
    for key in P.BOARD:
        (_mail,) = [m for m in effects.emailed(key) if "preview of 0.90.0" in m.subject]
    assert not effects.emailed("sole_owner") and not effects.emailed("manager")


@pytest.mark.scenario("server.release_preview", persona="sysadmin")
def test_while_a_preview_runs_status_names_it_with_back_to_the_release(
    world, as_, effects, test_system
):
    from core.models import UpdateStatus
    from core.scoping import system_access

    with system_access("persona: a preview runs"):
        status = UpdateStatus.objects.get(pk=1)
        status.preview = {**status.preview, "running_tag": "preview/0.90.0-1"}
        status.running_commit = COMMIT[:7]
        status.behind = 1
        status.save()
    client = as_("sysadmin")
    effects.mark()
    html = ops_page(client, "system_status").content.decode()
    assert "Preview of 0.90.0 (0123456)" in html
    assert 'data-testid="preview-back-to-release"' in html
    assert reverse("system_update_review") in html
    assert _preview_tasks() == [] and effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("server.release_preview", persona="sysadmin")
def test_without_the_tick_or_with_a_changed_preview_nothing_starts(
    world, as_, effects, test_system
):
    client = as_("sysadmin")
    effects.mark()
    for data in ({"commit": COMMIT}, {"confirm": "on", "commit": "f" * 40}):
        response = client.post(reverse("system_preview"), data)
        assert response.status_code == 302 and response["Location"] == reverse("system_preview")
    assert _preview_tasks() == []
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("server.release_preview")
@pytest.mark.parametrize("who", ["president", "treasurer", "manager", "auditor", "sole_owner"])
def test_nobody_but_a_sysadmin_uses_a_preview(world, as_, effects, test_system, who):
    client = as_(who)
    effects.mark()
    assert client.get(reverse("system_preview")).status_code == 403
    assert (
        client.post(reverse("system_preview"), {"confirm": "on", "commit": COMMIT}).status_code
        == 403
    )
    assert _preview_tasks() == []
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("server.release_preview", persona="anonymous")
def test_a_visitor_never_reaches_a_preview(world, as_, effects, test_system):
    effects.mark()
    response = as_("anonymous").post(reverse("system_preview"), {"confirm": "on", "commit": COMMIT})
    assert response.status_code == 302 and "login" in response["Location"]
    assert _preview_tasks() == [] and effects.nothing_changed()


@pytest.mark.scenario("server.release_preview", persona="sysadmin")
def test_on_the_production_stage_it_is_gone(world, as_, effects, test_system):
    test_system.DEPLOYMENT_STAGE = "production"
    client = as_("sysadmin")
    effects.mark()
    assert client.get(reverse("system_preview")).status_code == 404
    assert (
        client.post(reverse("system_preview"), {"confirm": "on", "commit": COMMIT}).status_code
        == 404
    )
    html = ops_page(client, "system_status").content.decode()
    assert 'data-testid="use-preview"' not in html
    assert _preview_tasks() == [] and effects.nothing_changed(), effects.changes()
