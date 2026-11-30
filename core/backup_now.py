"""Server tasks -> Back up now (0.52.0, the D136 pattern).

A sysadmin asks for a backup straight away instead of waiting for the
scheduled one, for example to make a fresh backup (with its row-count
manifest) and then test it with the disaster recovery test (D137). It is the
same ``backup`` server task the backup schedule asks for (D118), so the
agent runs the same nightly backup, off-site copy included, and the clean-up
of old backups follows it as after any backup.

Started only from its own page: sysadmins, a fresh passkey or authenticator
check, BACKUP typed (``core.browser_ops.request``); audited as
``system.task_requested`` and, when the agent is done, ``system.task_finished``;
the requester and the sysadmins are emailed the result (``core.task_mail``).
Refused while another server task, a restore or an update is waiting or
running; the agent checks the server itself again before it starts (another
backup, a restore, a drill or a disaster recovery test already running).
"""

from __future__ import annotations

from core.models import HostTask

Kind = HostTask.Kind

CONFIRM_WORD = "BACKUP"


def preflight_problem() -> str:
    """Why a backup cannot be asked for now ("" when it can), in plain words."""
    from core import host_tasks
    from core.models import UpdateStatus

    busy = host_tasks.current()
    if busy is not None:
        label = host_tasks.BY_KIND[busy.kind].label if busy.kind in host_tasks.BY_KIND else ""
        return (
            f"“{label or busy.get_kind_display()}” is waiting or running: a backup never "
            "runs alongside another backup, a restore or another server task. Try again "
            "once it has finished."
        )
    if UpdateStatus.objects.filter(pk=1, state__in=["requested", "running"]).exists():
        return "An update is being installed: back up once it has finished."
    return ""


def request_now(actor, *, request=None, confirmation: str = "") -> HostTask:
    """A sysadmin asks for a backup now (``browser_ops.request`` checks the
    role, the fresh second factor, the typed word and the preflight)."""
    from core import browser_ops

    return browser_ops.request(actor, Kind.BACKUP, request=request, confirmation=confirmation)


def last_backups(limit: int = 5):
    return list(HostTask.objects.filter(kind=Kind.BACKUP).select_related("requested_by")[:limit])
