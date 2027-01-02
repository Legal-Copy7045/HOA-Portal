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

from comms import testmail, testphone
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
            elif action == "phone":
                has_one = testmail.set_phone(
                    actor=request.user,
                    request=request,
                    tester_id=request.POST.get("tester", ""),
                    phone=request.POST.get("phone", ""),
                )
                messages.success(
                    request, "Tester's phone saved." if has_one else "Tester's phone removed."
                )
            elif action == "test_phone":
                last4 = testphone.save(
                    actor=request.user, request=request, raw=request.POST.get("number", "")
                )
                messages.success(request, f"Test phone saved (ends {last4}).")
                return redirect(reverse("testers") + "#test-phone")
            elif action == "test_phone_clear":
                testphone.clear(actor=request.user, request=request)
                messages.success(request, "Test phone removed.")
                return redirect(reverse("testers") + "#test-phone")
            elif action == "remove":
                testmail.remove(
                    actor=request.user, request=request, tester_id=request.POST.get("tester", "")
                )
                messages.success(request, "Tester removed.")
            else:
                messages.error(request, "Unknown action.")
        except testphone.TestPhoneError as exc:
            messages.error(request, str(exc))
            return redirect(reverse("testers") + "#test-phone")
        except (testmail.TesterError, ValueError) as exc:
            messages.error(
                request, str(exc) if isinstance(exc, testmail.TesterError) else "Unknown tester."
            )
        return redirect("testers")
    return render(
        request,
        "comms/testers.html",
        {
            "testers": list(Tester.objects.unscoped("page: testers").all()),
            "fallback": testmail.fallback(),
            "max_testers": testmail.MAX_TESTERS,
            # The test phone (owner 2026-12-08): set or not, its last four
            # digits and which one is in effect; never the number.
            "test_phone": testphone.status(),
            "server_fallback": bool(testphone.server_number()),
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
        messages.success(
            request,
            f"Added to the Testers list. Texts go to their phone ending {row.phone[-4:]}.",
        )
    else:
        messages.success(
            request,
            "Added to the Testers list, without a phone: no cell number is on their record.",
        )
    return redirect(back)
