"""Server tasks -> Test box (D132), and running a paused job by hand.

Production: a sysadmin asks for a masked copy to be sent; a board member who
did not ask approves or refuses it; the requester may cancel. The test box:
a sysadmin refreshes it from the newest copy. Every step that changes
anything needs a fresh passkey or authenticator check. The board and the
sysadmins see the page (``system.view_tasks``)."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone

from core import environment, fresh_mfa, host_tasks, policy, testcopy, testcopy_tasks
from core.models import HostTask, TestCopyRequest, TestCopyState
from core.server_task_views import HistoryRow


@login_required
def test_copy(request):
    policy.require(request.user, "system.view_tasks")
    if request.method == "POST":
        return _post(request)
    state = TestCopyState.objects.filter(pk=1).first()
    kinds = (HostTask.Kind.SEND_TEST_COPY, HostTask.Kind.REFRESH_TEST_COPY)
    runs = HostTask.objects.filter(kind__in=kinds).select_related("requested_by")[:10]
    return render(
        request,
        "core/test_copy.html",
        {
            "test": environment.is_test(),
            "state": state,
            "can_run": policy.can(request.user, "system.run_task"),
            "can_approve": policy.can(request.user, "system.approve_test_copy"),
            "open_request": testcopy_tasks.open_request(),
            "to_decide": testcopy_tasks.board_items(request.user),
            "recent": testcopy_tasks.recent(),
            "runs": [HistoryRow(t) for t in runs],
            "send_problem": testcopy_tasks.send_ready(),
            "refresh_problem": testcopy_tasks.refresh_ready(),
            "send_text": testcopy_tasks.SEND_CONFIRM_TEXT,
            "refresh_text": testcopy_tasks.REFRESH_CONFIRM_TEXT,
            "word": host_tasks.REFRESH_WORD,
            "box_key_set": bool(testcopy.configured_box_key()),
            "production_key_set": bool(testcopy.configured_production_key()),
            "fresh": fresh_mfa.is_fresh(request),
            "current": host_tasks.current(),
            "now": timezone.now(),
        },
    )


def _post(request):
    action = request.POST.get("action", "")
    if not fresh_mfa.is_fresh(request):
        messages.info(
            request,
            "Confirm it's you again with your passkey or authenticator app: nothing was "
            "done. The check lasts 5 minutes.",
        )
        return redirect(fresh_mfa.prompt_url(request, reverse("test_copy")))
    try:
        if action == "request":
            testcopy_tasks.request_send(request.user, request=request)
            messages.success(
                request,
                "Requested. A board member other than you approves it here; the board was emailed.",
            )
        elif action in ("approve", "reject", "cancel"):
            row = TestCopyRequest.objects.filter(pk=_int(request.POST.get("request"))).first()
            if row is None:
                raise Http404
            testcopy_tasks.decide(request.user, row, action, request=request)
            messages.success(
                request,
                {
                    "approve": "Approved. The server starts the masked copy within a minute.",
                    "reject": "Refused. Nothing is sent.",
                    "cancel": "Cancelled.",
                }[action],
            )
        elif action == "refresh":
            testcopy_tasks.request_refresh(
                request.user, request=request, confirmation=request.POST.get("confirm", "")
            )
            messages.success(
                request,
                "Refresh requested. The server starts within a minute; the portal is then "
                "unavailable for a few minutes. Your sign-in link arrives in the test inbox.",
            )
        else:
            messages.error(request, "Unknown action.")
    except testcopy_tasks.TestCopyRefused as exc:
        messages.error(request, str(exc))
    return redirect("test_copy")


def _int(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


@login_required
def paused_job_run(request):
    """Server tasks -> Paused jobs (test box only, sysadmins, POST)."""
    policy.require(request.user, "system.run_task")
    if not environment.is_test():
        raise Http404
    if request.method == "POST":
        name = request.POST.get("job", "")
        try:
            environment.run_by_hand(request.user, name, request=request)
        except environment.RunRefused as exc:
            messages.error(request, str(exc))
        else:
            messages.success(
                request,
                f"{environment.JOBS_BY_NAME[name].label}: queued to run once now (email to "
                "the test inbox only).",
            )
    return redirect(reverse("server_tasks") + "#paused-jobs")
