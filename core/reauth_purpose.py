"""What a fresh second-factor check is for (WD-017, 0.54.0).

Every server task (/ops/tasks/*) sends a sysadmin to allauth's
re-authentication page first (core.fresh_mfa, D93). That page said only
"Confirm Access", so the task that was waiting was lost. Here the page's
``next`` address is matched against a fixed table of the pages that ask:
the heading names the task ("Confirm it's you to restart the server") and
Cancel goes back to where the task was started (Server tasks).

Only our own table decides the words and the Cancel address; the ``next``
value is resolved, never echoed, so nothing from the address reaches the
page. The check itself is unchanged.
"""

from __future__ import annotations

from django.urls import Resolver404, resolve, reverse

# URL name -> (what the person is about to do, where Cancel goes).
PURPOSES: dict[str, tuple[str, str]] = {
    "server_reboot": ("restart the server", "server_tasks"),
    "dr_test": ("run a disaster recovery test", "server_tasks"),
    "backup_now": ("back up now", "server_tasks"),
    "backup_restore": ("restore from a backup", "server_tasks"),
    "file_store": ("change the file store", "server_tasks"),
    "recovery_kit": ("make a recovery kit", "server_tasks"),
    "recovery_kit_download": ("download the recovery kit", "server_tasks"),
    "recovery_kit_restore": ("restore from the recovery kit", "server_tasks"),
    "server_secret": ("change a server secret", "server_tasks"),
    "host_task_detail": ("answer a server task", "server_tasks"),
}


def for_next(next_url: str | None) -> dict | None:
    """{"task": ..., "cancel_url": ...} for a ``next`` address of a page in
    the table, else None (allauth's own page wording stays)."""
    if not next_url or not next_url.startswith("/") or next_url.startswith("//"):
        return None
    path = next_url.split("?", 1)[0].split("#", 1)[0]
    try:
        match = resolve(path)
    except Resolver404:
        return None
    found = PURPOSES.get(match.url_name or "")
    if found is None:
        return None
    task, cancel = found
    return {"task": task, "cancel_url": reverse(cancel)}
