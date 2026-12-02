"""Server tasks -> Testers (D163, owner 2026-12-01).

Test systems only: everywhere else the page is a 404 for everyone. A
sysadmin sees, adds and removes the testers (no fresh second-factor check,
D168) (owners, the board, the manager and the auditor are refused).
Audited by count only."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from comms import testmail
from core import policy


@login_required
def testers_page(request):
    if not testmail.active():
        raise Http404
    policy.require(request.user, "testers.manage")
    return _page(request)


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


@login_required
@require_POST
def person_add_tester(request, pk):
    """Add as tester on a person's page (D163 addendum, owner 2026-12-02):
    a board member puts someone from People on the Testers list; their
    email and mobile are read on the server. 404 off test systems and for a
    person outside the viewer's scope."""
    from community.models import Person

    if not testmail.active():
        raise Http404
    policy.require(request.user, "testers.add_person")
    person = get_object_or_404(Person.objects.for_user(request.user), pk=pk)
    back = reverse("person_detail", args=[person.pk]) + "#tester"
    try:
        row = testmail.add_person(actor=request.user, request=request, person_id=person.pk)
    except testmail.TesterError as exc:
        messages.error(request, str(exc))
        return redirect(back)
    if row.phone:
        messages.success(request, "Added to the Testers list, with their mobile number for texts.")
    else:
        messages.success(
            request, "Added to the Testers list. They have no mobile number for texts on file."
        )
    return redirect(back)
