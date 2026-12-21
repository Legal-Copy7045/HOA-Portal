"""Core work that runs on the worker with a progress panel (core/background.py)."""

from __future__ import annotations

from core import background, bulk


@background.register(
    bulk.BACKGROUND_KIND,
    label="Sending the reminders",
    # Who may watch the progress panel; the result page is the requester's only.
    permission="collections.manage",
    waiting_for="the email service",
    # Not resumed after a restart: pressing again is safe, since each service
    # refuses a second reminder (the item is then listed as skipped).
    resumable=False,
    queue="email",
    lock=bulk.EMAIL_LOCK,
)
def bulk_email(run, progress):
    """D203: a bulk action that sends email, item by item through its own
    service as the person who pressed; the outcome (ids and reasons) is kept
    on the run for the result page."""
    from django.urls import reverse

    from core.models import BackgroundRun

    action = bulk.get(run.params.get("action", ""))
    if action is None or not action.sends_email:
        raise background.RunError("That cannot be done in bulk.")
    ids = [int(i) for i in run.params.get("ids", [])]
    try:
        result = bulk.run(action, run.requested_by, ids, batch=f"run-{run.pk}", progress=progress)
    except bulk.BulkError as exc:
        raise background.RunError(str(exc)) from exc
    url = reverse("bulk_result", args=[run.pk])
    # The result is the page the card is on, so the card reloads it once.
    run.params = {**run.params, "outcome": result.as_params(), "page": url}
    BackgroundRun.objects.filter(pk=run.pk).update(params=run.params)
    words = f"{action.phrase(len(result.done)).replace(action.verb, 'Done:', 1)}"
    if result.skipped:
        words += f"; {len(result.skipped)} skipped"
    return words + ".", url
