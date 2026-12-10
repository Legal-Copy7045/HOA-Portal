"""Bulk actions for low-risk items (D203, core/bulk.py): the confirm step, the
run and the result of a batch that sends email.

Only registered actions exist here: any other key is 404, so nothing outside
the allowlist can be done in bulk by posting to this address."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from core import background, bulk, policy
from core.models import BackgroundRun

SKIPPED_SHOWN = 20  # skipped items listed one by one in the messages; the rest counted


def _action(key: str) -> bulk.Action:
    action = bulk.get(key)
    if action is None:
        raise Http404
    return action


@login_required
@require_POST
def bulk_confirm(request, key: str):
    """``step=confirm`` (the bar's button): the chosen items and exactly what
    will happen ("Send 12 reminders"); ``step=go``: do it."""
    action = _action(key)
    policy.require(request.user, action.permission)
    ids = bulk.chosen_ids(action, request.POST)
    back = reverse(action.page)
    try:
        bulk.check(action, request.user, ids)
    except bulk.BulkError as exc:
        messages.error(request, str(exc))
        return redirect(back)
    if request.POST.get("step") != "go":
        rows, hidden = bulk.preview(action, request.user, ids)
        return render(
            request,
            "core/bulk_confirm.html",
            {
                "action": action,
                "rows": rows,
                "hidden": hidden,
                "ids": [pk for pk, _ in rows],
                "phrase": action.phrase(len(rows)),
                "back": back,
                "run_key": background.form_token(),
            },
        )
    if action.sends_email:
        try:
            run, _created = bulk.start_email_run(
                action,
                request.user,
                ids,
                token=background.token_from(request),
                page=back,
            )
        except bulk.BulkError as exc:
            messages.error(request, str(exc))
            return redirect(back)
        return redirect("bulk_result", pk=run.pk)
    result = bulk.run(action, request.user, ids, request=request)
    _tell(request, action, result)
    return redirect(back)


def _labels(action, user, ids) -> dict[int, str]:
    found = action.targets(user).filter(pk__in=ids)
    return {t.pk: action.label(t) for t in found}


def _tell(request, action, result: bulk.Result) -> None:
    done = action.phrase(len(result.done)).replace(action.verb, "Done:", 1)
    if result.done:
        messages.success(request, f"{done}.")
    if not result.skipped:
        return
    labels = _labels(action, request.user, [pk for pk, _ in result.skipped])
    for pk, why in result.skipped[:SKIPPED_SHOWN]:
        name = labels.get(pk, "One of those checked")
        messages.warning(request, f"Skipped: {name}. {why}")
    more = len(result.skipped) - SKIPPED_SHOWN
    if more > 0:
        messages.warning(request, f"{more} more skipped.")


@login_required
def bulk_result(request, pk: int):
    """A batch that sends email: its progress while it runs, then what was
    done and each skipped item with its reason. The requester's own only."""
    run = BackgroundRun.objects.filter(pk=pk, kind=bulk.BACKGROUND_KIND).first()
    if run is None or run.requested_by_id != request.user.pk:
        raise Http404
    action = bulk.get((run.params or {}).get("action", ""))
    if action is None:
        raise Http404
    if not policy.can(request.user, action.permission):
        raise PermissionDenied(action.permission)
    outcome = (run.params or {}).get("outcome") or {}
    skipped = [(int(i), str(why)) for i, why in outcome.get("skipped", [])]
    labels = _labels(action, request.user, [i for i, _ in skipped])
    return render(
        request,
        "core/bulk_result.html",
        {
            "action": action,
            "run": run,
            "done_count": len(outcome.get("done", [])),
            "skipped": [(labels.get(i, "One you cannot see here"), why) for i, why in skipped],
            "back": reverse(action.page),
            **background.context(run),
        },
    )
