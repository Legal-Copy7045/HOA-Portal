"""What a fresh second-factor check is for (WD-017, 0.54.0).

The server tasks that still ask (D168: secrets, the recovery kit,
restoring a backup, removing files) send a sysadmin to allauth's
re-authentication page first (core.fresh_mfa, D93). That page said only
"Confirm Access", so the task that was waiting was lost. Here the page's
``next`` address is matched against a fixed table of the pages that ask:
the heading names the task ("Confirm it's you to restore from a backup") and
Cancel goes back to the System administration page where the task is started.

Only our own table decides the words and the Cancel address; the ``next``
value is resolved, never echoed, so nothing from the address reaches the
page. The check itself is unchanged.
"""

from __future__ import annotations

from django.urls import Resolver404, resolve

from core import sysadmin

# URL name -> (what the person is about to do, the System administration area
# Cancel goes to, what happens next: WD-BOARD, 0.67.0 "Confirm it's you" names the change and the
# next step on its first line).
PURPOSES: dict[str, tuple[str, str, str]] = {
    "backup_restore": (
        "restore from a backup",
        "backups",
        "Next you choose the backup and type RESTORE; nothing is restored before that.",
    ),
    "file_store": (
        "remove the local copies of files",
        "files",
        "Next the page says what is removed and you confirm; nothing is removed until you "
        "confirm and any approval it needs is given.",
    ),
    "recovery_kit": (
        "make a recovery kit",
        "backups",
        "Next the page makes the kit for you to download once and keep in the password manager.",
    ),
    "recovery_kit_download": (
        "download the recovery kit",
        "backups",
        "Next the download starts; keep the file in the password manager.",
    ),
    "recovery_kit_restore": (
        "restore from the recovery kit",
        "backups",
        "Next you choose the kit file; nothing changes before you confirm.",
    ),
    "emergency_sheet_lines": (
        "see where things are kept",
        "backups",
        "Next the page shows what the emergency sheet says, for you to change.",
    ),
    "emergency_sheet_print": (
        "print the emergency sheet",
        "backups",
        "Next you press Print emergency sheet; where things are kept is on its back.",
    ),
    "server_secret": (
        "change a server secret",
        "secrets",
        "Next the page says what the change does and you type a word to confirm it. Nothing "
        "changes until you confirm there and any approval it needs is given.",
    ),
    "host_task_detail": (
        "answer a server task",
        "history",
        "Next the task opens again where you left it.",
    ),
}


def _server_secret_task(kwargs: dict) -> str:
    """The named change of a server secret's page ("rotate the database
    passwords"), from the fixed table of guarded tasks, never the address."""
    from core.guarded_tasks import GUARDED

    spec = GUARDED.get(kwargs.get("kind") or "")
    if spec is None:
        return ""
    return spec.label[:1].lower() + spec.label[1:]


def for_next(next_url: str | None) -> dict | None:
    """{"task", "title", "then", "cancel_url"} for a ``next`` address of a page
    in the table, else None (allauth's own page wording stays)."""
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
    task, cancel, then = found
    if match.url_name == "server_secret":
        task = _server_secret_task(match.kwargs) or task
    return {
        "task": task,
        "title": task[:1].upper() + task[1:],
        "then": then,
        "cancel_url": sysadmin.url(cancel),
    }
