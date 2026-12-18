"""System status -> Use preview (D198, core/release_preview.py) on the portal
side: offered only off the production stage (hidden and refused there by the
page, the service and the server-task list), sysadmins only with a fresh
check, the tag and commit copied from the agent's own check (never typed),
the approval rule server.release_preview (one sysadmin to start; a second
person when tightened), the board emailed, audited with ids and labels only,
and the running preview with Back to the release on System status and Server
tasks. The agent and the update script: test_release_preview_agent.py."""

from __future__ import annotations

import dataclasses
import time
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import make_member
from core import approval_rules, browser_ops, host_tasks, release_preview
from core.host_tasks import HostTaskRefused
from core.models import HostTask, HostTaskDecision, UpdateStatus
from core.tests.ops_pages import ops_page

pytestmark = pytest.mark.django_db

Kind = HostTask.Kind
State = HostTask.State
COMMIT = "0123456789abcdef0123456789abcdef01234567"
OTHER_COMMIT = "fedcba9876543210fedcba9876543210fedcba98"
NOTES = "- New: Use preview.\n- Action needed: take a backup before trying it."


def _offer(tag="preview/0.90.0-2", commit=COMMIT, running_tag="", running_commit="abc1234"):
    UpdateStatus.objects.update_or_create(
        pk=1,
        defaults={
            "agent_seen_at": timezone.now(),
            "running_commit": running_commit,
            "behind": 1 if running_tag else 0,
            "latest_version": "0.89.0",
            "preview": {
                "tag": tag,
                "version": tag.split("/")[1].split("-")[0] if tag else "",
                "number": 2,
                "commit": commit,
                "notes": NOTES,
                "seen_at": "2026-12-10T15:04:00+00:00",
                "running_tag": running_tag,
            },
        },
    )


@pytest.fixture
def poc(settings):
    settings.DEPLOYMENT_STAGE = "poc"
    _offer()
    return settings


@pytest.fixture
def admin():
    return make_member(roles=[Role.SYSADMIN], email="sys.admin@example.org")


@pytest.fixture
def admin2():
    return make_member(roles=[Role.SYSADMIN], email="sys.two@example.org")


def fresh_request(user):
    from django.test import RequestFactory

    request = RequestFactory().post("/")
    request.user = user
    request.session = {
        "account_authentication_methods": [{"method": "mfa", "type": "totp", "at": time.time()}]
    }
    return request


def stale_request(user):
    request = fresh_request(user)
    request.session = {}
    return request


def _fresh_client(client, user):
    client.force_login(user)
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time()}
    ]
    session.save()


def _second_person(monkeypatch):
    """The rule tightened to "one sysadmin who did not start it"."""
    e = approval_rules.REGISTRY[release_preview.RULE]
    defaults = {
        lvl: {**v, approval_rules.APPROVERS: approval_rules.OTHER} for lvl, v in e.defaults.items()
    }
    monkeypatch.setitem(approval_rules.REGISTRY, e.key, dataclasses.replace(e, defaults=defaults))
    approval_rules.forget()


def _ask(admin, **kw):
    kw.setdefault("commit", COMMIT)
    kw.setdefault("confirmation", "on")
    with mock.patch("comms.notify.mail_board") as told:
        task = release_preview.request_install(admin, request=fresh_request(admin), **kw)
    return task, told


# --- Never on the production stage, at every layer -------------------------------------------


@pytest.mark.parametrize("stage,offered", [("poc", True), ("local", False), ("production", False)])
def test_offered_only_on_a_poc_install(settings, stage, offered):
    """Security review E-5: exactly "poc", as the server scripts require."""
    settings.DEPLOYMENT_STAGE = stage
    _offer()
    assert release_preview.offered() is offered
    assert (release_preview.available() is not None) is offered
    assert (Kind.INSTALL_PREVIEW in {s.kind for s in host_tasks.offered()}) is offered


def test_the_production_stage_hides_and_refuses_it(client, poc, admin):
    poc.DEPLOYMENT_STAGE = "production"
    _fresh_client(client, admin)
    assert client.get(reverse("system_preview")).status_code == 404
    assert (
        client.post(reverse("system_preview"), {"confirm": "on", "commit": COMMIT}).status_code
        == 404
    )
    with pytest.raises(HostTaskRefused, match="never the production site"):
        _ask(admin)
    for page in ("system_status", "server_tasks"):
        html = ops_page(client, page).content.decode()
        assert 'data-testid="use-preview"' not in html and 'data-testid="preview-box"' not in html
    assert release_preview.summary(admin) is None
    assert not HostTask.objects.exists()


def test_a_waiting_request_cannot_be_approved_on_the_production_stage(
    poc, admin, admin2, monkeypatch
):
    _second_person(monkeypatch)
    task, _ = _ask(admin)
    poc.DEPLOYMENT_STAGE = "production"
    with pytest.raises(HostTaskRefused, match="never the production site"):
        browser_ops.decide(admin2, task, "approve", request=fresh_request(admin2))
    task.refresh_from_db()
    assert task.state == State.APPROVAL


def test_never_through_the_plain_start_or_the_guarded_request(poc, admin):
    with pytest.raises(HostTaskRefused):
        host_tasks.request_task(admin, Kind.INSTALL_PREVIEW)
    with pytest.raises(HostTaskRefused, match="its own page"):
        browser_ops.request(
            admin, Kind.INSTALL_PREVIEW, request=fresh_request(admin), confirmation="on"
        )
    assert not HostTask.objects.exists()


# --- Who may ask, and the page ---------------------------------------------------------------


@pytest.mark.parametrize(
    "roles,board", [([Role.MANAGER], False), ([], True), ([], False), ([Role.AUDITOR], False)]
)
def test_only_sysadmins_open_the_page(client, poc, roles, board):
    user = make_member(roles=roles, board=board)
    _fresh_client(client, user)
    assert client.get(reverse("system_preview")).status_code == 403
    assert (
        client.post(reverse("system_preview"), {"confirm": "on", "commit": COMMIT}).status_code
        == 403
    )
    assert not HostTask.objects.exists()


def test_the_page_asks_for_a_fresh_check(client, poc, admin):
    client.force_login(admin)
    response = client.get(reverse("system_preview"))
    assert response.status_code == 302 and "reauthenticate" in response["Location"]


def test_the_page_shows_the_preview_the_warning_and_names_no_script(client, poc, admin):
    _fresh_client(client, admin)
    page = client.get(reverse("system_preview")).content.decode()
    assert "0.90.0" in page and "(preview 2)" in page
    assert COMMIT[:7] in page and COMMIT not in page.replace(f'value="{COMMIT}"', "")
    assert 'data-testid="preview-published"' in page and "Dec 10" in page
    assert "New: Use preview." in page
    assert "A preview may change before release. Take a backup first." in page
    assert reverse("backup_now") in page
    assert 'data-testid="preview-use"' in page
    for words in (".sh", "sudo", "manage.py", "infra/poc", "git ", "--preview-tag"):
        assert words not in page


def test_the_page_says_when_there_is_no_preview(client, poc, admin):
    _offer(tag="", commit="")
    _fresh_client(client, admin)
    page = client.get(reverse("system_preview")).content.decode()
    assert 'data-testid="preview-none"' in page
    assert 'data-testid="preview-problem"' in page


@pytest.mark.parametrize(
    "preview",
    [
        {"tag": "claude/integ-0900", "commit": COMMIT},
        {"tag": "preview/0.90.0-2", "commit": "HEAD"},
        {"tag": "preview/0.90.0-2;id", "commit": COMMIT},
        "not a dict",
    ],
)
def test_only_a_well_formed_offer_is_shown(poc, preview):
    UpdateStatus.objects.filter(pk=1).update(preview=preview)
    assert release_preview.available() is None


# --- Asking ----------------------------------------------------------------------------------


def test_one_sysadmin_asks_the_board_is_told_and_it_is_audited(poc, admin):
    task, told = _ask(admin)
    assert task.kind == Kind.INSTALL_PREVIEW and task.state == State.REQUESTED
    assert (task.preview_tag, task.preview_commit) == ("preview/0.90.0-2", COMMIT)
    assert HostTaskDecision.objects.get(task=task).alone is True
    # Completed alone by the approval rule's own value: recorded like every
    # other one-person completion (core.approval_rules.record_alone).
    from core.models import ApprovalRuleUse

    use = ApprovalRuleUse.objects.get(key="server.release_preview")
    assert (use.basis, use.action, use.target_id, use.by) == (
        "rule",
        "install_preview",
        str(task.pk),
        admin,
    )
    assert AuditEvent.objects.filter(action="approval_rules.completed_alone").exists()
    assert "preview of 0.90.0" in told.call_args.kwargs["subject"]
    assert "0123456" in told.call_args.kwargs["body"]
    event = AuditEvent.objects.get(action="system.preview_requested")
    assert event.metadata == {
        "tag": "preview/0.90.0-2",
        "version": "0.90.0",
        "commit": COMMIT,
        "waits_for_approval": False,
    }


def test_the_page_starts_it(client, poc, admin):
    _fresh_client(client, admin)
    with mock.patch("comms.notify.mail_board"):
        response = client.post(reverse("system_preview"), {"confirm": "on", "commit": COMMIT})
    task = HostTask.objects.get(kind=Kind.INSTALL_PREVIEW)
    assert response["Location"] == reverse("host_task_detail", args=[task.pk])


def test_the_tag_comes_from_the_check_never_from_the_form(client, poc, admin):
    _fresh_client(client, admin)
    with mock.patch("comms.notify.mail_board"):
        client.post(
            reverse("system_preview"),
            {"confirm": "on", "commit": COMMIT, "tag": "claude/integ-0900", "branch": "main"},
        )
    assert HostTask.objects.get().preview_tag == "preview/0.90.0-2"


def test_a_fresh_check_and_the_tick_are_needed(poc, admin):
    with pytest.raises(HostTaskRefused):
        release_preview.request_install(
            admin, request=stale_request(admin), commit=COMMIT, confirmation="on"
        )
    with pytest.raises(HostTaskRefused, match="Check the box"):
        _ask(admin, confirmation="")
    assert not HostTask.objects.exists()


def test_a_preview_that_changed_while_reading_is_refused(poc, admin):
    with pytest.raises(HostTaskRefused, match="newer preview"):
        _ask(admin, commit=OTHER_COMMIT)
    assert not HostTask.objects.exists()


@pytest.mark.parametrize("why", ["none", "running", "busy", "updating", "agent"])
def test_blockers(poc, admin, why):
    if why == "none":
        _offer(tag="", commit="")
    elif why == "running":
        _offer(running_tag="preview/0.90.0-2", running_commit=COMMIT[:7])
    elif why == "busy":
        HostTask.objects.create(kind=Kind.BACKUP, requested_by=admin, state=State.RUNNING)
    elif why == "updating":
        UpdateStatus.objects.filter(pk=1).update(state="running")
    else:
        UpdateStatus.objects.filter(pk=1).update(
            agent_seen_at=timezone.now() - timezone.timedelta(hours=1)
        )
    with pytest.raises(HostTaskRefused):
        _ask(admin)
    assert not HostTask.objects.filter(kind=Kind.INSTALL_PREVIEW).exists()


def test_only_sysadmins_may_ask(poc):
    board = make_member(board=True)
    with pytest.raises(Exception):  # noqa: B017 - policy's PermissionDenied
        release_preview.request_install(
            board, request=fresh_request(board), commit=COMMIT, confirmation="on"
        )


# --- The approval rule -----------------------------------------------------------------------


def test_the_rule_starts_at_one_sysadmin_with_a_fresh_check():
    e = approval_rules.REGISTRY["server.release_preview"]
    assert e.role == "sysadmin" and e.decision == "D198"
    for level in approval_rules.LEVELS:
        assert e.defaults[level][approval_rules.APPROVERS] == approval_rules.ONE
        assert e.defaults[level][approval_rules.FRESH] is True
    assert (
        approval_rules.show_value(e, approval_rules.APPROVERS, approval_rules.ONE) == "one sysadmin"
    )


def test_tightened_it_waits_for_another_sysadmin(poc, admin, admin2, monkeypatch):
    _second_person(monkeypatch)
    task, told = _ask(admin)
    assert task.state == State.APPROVAL and task.approved_at is None
    assert "approves it" in told.call_args.kwargs["body"]
    assert (
        AuditEvent.objects.get(action="system.preview_requested").metadata["waits_for_approval"]
        is True
    )
    assert not browser_ops.can_decide(admin, task)
    with pytest.raises(HostTaskRefused):
        browser_ops.decide(admin, task, "approve", request=fresh_request(admin))
    assert browser_ops.can_decide(admin2, task)
    with mock.patch("comms.notify.mail_board"):
        browser_ops.decide(admin2, task, "approve", request=fresh_request(admin2))
    task.refresh_from_db()
    assert task.state == State.REQUESTED


def test_a_second_request_while_one_waits_is_refused(poc, admin, monkeypatch):
    """Aikido #60: one waiting request; no pile of approvals and board emails."""
    _second_person(monkeypatch)
    task, _told = _ask(admin)
    assert task.state == State.APPROVAL
    assert "already waiting" in release_preview.preflight_problem()


def test_a_request_racing_a_waiting_one_is_refused_under_the_lock(poc, admin, admin2, monkeypatch):
    """0.118 Aikido PR comment: the one-request check is made again under the
    lock, so a request that passed it before the other was saved is refused."""
    _second_person(monkeypatch)
    _ask(admin)
    real = release_preview.preflight_problem
    calls = []

    def first_passes(offer=None):
        calls.append(1)
        return "" if len(calls) == 1 else real(offer)

    monkeypatch.setattr(release_preview, "preflight_problem", first_passes)
    with pytest.raises(HostTaskRefused, match="already waiting"):
        _ask(admin2)
    assert HostTask.objects.filter(kind=Kind.INSTALL_PREVIEW).count() == 1


def test_a_board_member_may_approve_too(poc, admin, monkeypatch):
    _second_person(monkeypatch)
    task, _ = _ask(admin)
    board = make_member(board=True)
    with mock.patch("comms.notify.mail_board"):
        browser_ops.decide(board, task, "approve", request=fresh_request(board))
    task.refresh_from_db()
    assert task.state == State.REQUESTED


def test_an_approval_after_a_newer_preview_is_refused(poc, admin, admin2, monkeypatch):
    _second_person(monkeypatch)
    task, _ = _ask(admin)
    _offer(tag="preview/0.90.0-3", commit=OTHER_COMMIT)
    with pytest.raises(HostTaskRefused, match="newer preview"):
        browser_ops.decide(admin2, task, "approve", request=fresh_request(admin2))


def test_an_owner_never_approves(poc, admin, monkeypatch):
    _second_person(monkeypatch)
    task, _ = _ask(admin)
    owner = make_member()
    assert not browser_ops.can_decide(owner, task)


# --- Afterwards: audit and System status -----------------------------------------------------


def test_the_result_is_audited_with_the_tag_and_commit(poc, admin):
    task, _ = _ask(admin)
    HostTask.objects.filter(pk=task.pk).update(state=State.SUCCEEDED, finished_at=timezone.now())
    with mock.patch("core.task_mail.task_finished", return_value=0):
        host_tasks.record_finished()
    event = AuditEvent.objects.get(action="system.task_finished")
    assert event.metadata["preview_tag"] == "preview/0.90.0-2"
    assert event.metadata["preview_commit"] == COMMIT
    assert set(event.metadata) <= {"kind", "state", "preview_tag", "preview_commit"}


def test_system_status_and_server_tasks_offer_it(client, poc, admin):
    _fresh_client(client, admin)
    for page in ("system_status", "server_tasks"):
        html = ops_page(client, page).content.decode()
        assert 'data-testid="use-preview"' in html, page
        assert reverse("system_preview") in html
        assert "A preview may change before release. Take a backup first." in html


def test_while_a_preview_runs_status_names_it_and_offers_the_release(client, poc, admin):
    _offer(running_tag="preview/0.90.0-2", running_commit=COMMIT[:7])
    _fresh_client(client, admin)
    html = ops_page(client, "system_status").content.decode()
    assert "Preview of 0.90.0 (0123456)" in html
    assert 'data-testid="preview-back-to-release"' in html
    assert reverse("system_update_review") in html
    assert 'data-testid="use-preview"' not in html  # the same preview already runs
    tasks = ops_page(client, "server_tasks").content.decode()
    assert "Preview of 0.90.0 (0123456)" in tasks
    assert f"{reverse('system_update_review')}?next=updates" in tasks


def test_back_to_the_release_is_the_normal_install(client, poc, admin):
    """Install now from the review page, with the release notes confirmed."""
    _offer(running_tag="preview/0.90.0-2", running_commit=COMMIT[:7])
    _fresh_client(client, admin)
    assert client.get(reverse("system_update_review")).status_code == 200
    response = client.post(
        reverse("system_update_review"),
        {"action": "install_update", "confirm_notes": "yes", "latest_version": "0.89.0"},
    )
    assert response.status_code == 302
    assert UpdateStatus.objects.get(pk=1).state == "requested"


def test_the_board_sees_the_running_preview_but_no_buttons(client, poc):
    _offer(running_tag="preview/0.90.0-2", running_commit=COMMIT[:7])
    board = make_member(board=True)
    client.force_login(board)
    response = ops_page(client, "system_status")
    if response.status_code == 200:
        html = response.content.decode()
        assert 'data-testid="use-preview"' not in html
        assert 'data-testid="preview-back-to-release"' not in html


def test_a_waiting_preview_reaches_the_other_sysadmins_my_items(poc, admin, admin2, monkeypatch):
    """2026-12-12 sweep (owner report on write-offs): the other sysadmin may
    approve it but only board members were told in My items."""
    from core.my_items import items_for

    _second_person(monkeypatch)
    task, _told = _ask(admin)
    assert task.state == State.APPROVAL
    url = reverse("host_task_detail", args=[task.pk])
    mine = [i for i in items_for(admin2) if i.url == url]
    assert len(mine) == 1 and mine[0].area == "System administration"
    assert not [i for i in items_for(admin) if i.url == url]  # the one who asked
