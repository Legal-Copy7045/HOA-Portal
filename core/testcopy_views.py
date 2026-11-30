"""Server tasks -> Test box (D132), and running a paused job by hand.

Production: a sysadmin asks for a masked copy to be sent (SEND typed); a
board member who did not ask approves or refuses it on the request's own
page (``host_task_detail``, the D136 approvals); the requester may cancel
there. The test box: a sysadmin refreshes it from the newest copy (REFRESH
typed). Every step that changes anything needs a fresh passkey or
authenticator check. The board and the sysadmins see the page
(``system.view_tasks``)."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse

from core import browser_ops, environment, fresh_mfa, host_tasks, policy, testcopy, testcopy_tasks
from core.models import HostTask, TestCopyState
from core.server_task_views import HistoryRow

Kind = HostTask.Kind


@login_required
def test_copy(request):
    policy.require(request.user, "system.view_tasks")
    if request.method == "POST":
        return _post(request)
    state = TestCopyState.objects.filter(pk=1).first()
    test = environment.is_test()
    kind = Kind.REFRESH_TEST_COPY if test else Kind.SEND_TEST_COPY
    waiting = list(browser_ops.pending(Kind.SEND_TEST_COPY)) if not test else []
    return render(
        request,
        "core/test_copy.html",
        {
            "test": test,
            "state": state,
            "can_run": policy.can(request.user, "system.run_task"),
            "spec": browser_ops.GUARDED[kind],
            "waiting": [
                {"row": HistoryRow(t), "can_decide": browser_ops.can_decide(request.user, t)}
                for t in waiting
            ],
            "runs": [HistoryRow(t) for t in testcopy_tasks.recent()],
            "problem": (testcopy_tasks.refresh_ready() if test else testcopy_tasks.send_ready()),
            "box_key_set": bool(testcopy.configured_box_key()),
            "production_key_set": bool(testcopy.configured_production_key()),
            "fresh": fresh_mfa.is_fresh(request),
            "current": host_tasks.current(),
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
    confirmation = request.POST.get("confirm", "").strip()
    try:
        if action == "request":
            task = testcopy_tasks.request_send(
                request.user, request=request, confirmation=confirmation
            )
            messages.success(
                request,
                "Requested. A board member other than you approves it; the board was emailed."
                if task.state == HostTask.State.APPROVAL
                else "Requested without a second board member (nobody else could approve it "
                "yet, or setup mode); the board was told. The server starts within a minute.",
            )
        elif action == "refresh":
            testcopy_tasks.request_refresh(request.user, request=request, confirmation=confirmation)
            messages.success(
                request,
                "Refresh requested. The server starts within a minute; the portal is then "
                "unavailable for a few minutes. Your sign-in link arrives in the test inbox.",
            )
        else:
            messages.error(request, "Unknown action.")
    except host_tasks.HostTaskRefused as exc:
        messages.error(request, str(exc))
    return redirect("test_copy")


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
