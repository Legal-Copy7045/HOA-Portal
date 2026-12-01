"""Server tasks -> Testers (D-TESTMAIL, owner 2026-12-01).

Test systems only: everywhere else the page is a 404 for everyone. A
sysadmin with a fresh passkey or authenticator check sees, adds and removes
the testers (owners, the board, the manager and the auditor are refused).
Audited by count only."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import redirect, render

from comms import testmail
from core import fresh_mfa, policy


@login_required
def testers_page(request):
    if not testmail.active():
        raise Http404
    policy.require(request.user, "testers.manage")
    return _page(request)


@fresh_mfa.required
def _page(request):
    from comms.models import Tester

    if request.method == "POST":
        action = request.POST.get("action", "")
        try:
            if action == "add":
                testmail.add(
                    actor=request.user,
                    request=request,
                    email=request.POST.get("email", ""),
                    label=request.POST.get("label", ""),
                    phone=request.POST.get("phone", ""),
                )
                messages.success(request, "Tester added.")
            elif action == "remove":
                testmail.remove(
                    actor=request.user, request=request, tester_id=request.POST.get("tester", "")
                )
                messages.success(request, "Tester removed.")
            else:
                messages.error(request, "Unknown action.")
        except (testmail.TesterError, ValueError) as exc:
            messages.error(
                request, str(exc) if isinstance(exc, testmail.TesterError) else "Unknown tester."
            )
        return redirect("testers")
    return render(
        request,
        "comms/testers.html",
        {
            "testers": list(Tester.objects.all()),
            "fallback": testmail.fallback(),
            "max_testers": testmail.MAX_TESTERS,
        },
    )
