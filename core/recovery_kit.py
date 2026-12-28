"""The recovery kit (decision D136): what a new server needs to open the
backups, kept by the association in its password manager.

The kit holds the backup encryption key, its signing key, CREDENTIALS_KEK and
the two keys existing records are read with (AUDIT_HASH_KEY and
BOOKS_PACKAGE_KEY), with plain recovery steps (``infra/poc/server_secrets.py kit_note``). The
server agent assembles it on the server and encrypts it with a passphrase
the sysadmin typed (sealed to the agent, ``core.agent_seal``); web only ever
holds the encrypted file, which it serves once, within 24 hours, to the
sysadmin who asked, and then forgets. A key rotation afterwards makes the
kit out of date (System status says so until a new one is downloaded).

The setup wizard (D136, owner 2026-11-29) ends with "Save your recovery
kit": the wizard finishes only once a kit was downloaded or someone ticks
"I'll do this later" (``RecoveryKitDeferral``), which leaves a warning on
System status and a My items entry until a kit is downloaded.
``setup_may_end`` is the hook for the setup mode's completion (b-seclevel's
core/setup_mode.py, once merged): setup mode should end only when it says so.
"""

from __future__ import annotations

import datetime
import re

from django.db import transaction
from django.utils import timezone

from core.host_tasks import HostTaskRefused
from core.models import HostTask, RecoveryKitDeferral

Kind = HostTask.Kind
DOWNLOAD_HOURS = 24
QR_CHUNK = 900
MIN_PASSPHRASE = 16
MIN_WORDS = 5


def passphrase_problem(passphrase: str, again: str) -> str:
    """Words for a passphrase that will not do ("" when it will). The same
    rule is checked again on the server (server_secrets.passphrase_ok)."""
    if passphrase != again:
        return "The two passphrases are not the same."
    words = [w for w in re.split(r"\s+", passphrase.strip()) if w]
    if len(passphrase) < MIN_PASSPHRASE and len(words) < MIN_WORDS:
        return (
            f"Use at least {MIN_PASSPHRASE} characters or {MIN_WORDS} words, e.g. five "
            "unrelated words from the password manager's generator."
        )
    if len(passphrase) > 300:
        return "That passphrase is too long."
    return ""


def last_downloaded():
    return (
        HostTask.objects.filter(kind=Kind.RECOVERY_KIT, downloaded_at__isnull=False)
        .select_related("requested_by")
        .order_by("-downloaded_at")
        .first()
    )


def ready_for(user):
    """A kit made for ``user`` that can still be downloaded."""
    since = timezone.now() - datetime.timedelta(hours=DOWNLOAD_HOURS)
    return (
        HostTask.objects.filter(
            kind=Kind.RECOVERY_KIT,
            requested_by=user,
            state=HostTask.State.SUCCEEDED,
            downloaded_at__isnull=True,
            finished_at__gte=since,
        )
        .exclude(payload="")
        .order_by("-finished_at")
        .first()
    )


def stale_kinds() -> set[str]:
    from core.browser_ops import GUARDED

    return {k for k, g in GUARDED.items() if g.stales_kit}


# Keys and connections services the kit carries (D137): the off-site bucket
# (its name and endpoint) and its read-only key. A change that took effect
# after the kit was downloaded makes it out of date.
KIT_SERVICES = ("offsite_readonly", "offsite_backup")


def key_changed_since(at):
    """The label of a kit service whose saved keys changed after ``at``
    (newest first), or "" (D137)."""
    from core import credentials

    newest = None
    for cs in credentials.state().changes:
        if (
            cs.change.service in KIT_SERVICES
            and cs.state == credentials.ACTIVE
            and cs.active_at is not None
            and cs.active_at > at
            and (newest is None or cs.active_at > newest.active_at)
        ):
            newest = cs
    return credentials.BY_KEY[newest.change.service].label if newest else ""


def status() -> dict:
    """ "none" (never, no deferral), "deferred", "stale" or "current"."""
    kit = last_downloaded()
    deferral = RecoveryKitDeferral.objects.order_by("-at").first()
    changed = None
    key_changed = ""
    if kit is not None:
        # Measured from when the agent made the kit (it read the keys then),
        # not from the download up to a day later (CodeRabbit sweep).
        made = kit.finished_at or kit.downloaded_at
        changed = (
            HostTask.objects.filter(
                kind__in=stale_kinds(),
                state=HostTask.State.SUCCEEDED,
                finished_at__gt=made,
            )
            .order_by("-finished_at")
            .first()
        )
        key_changed = key_changed_since(made)
    if kit is None:
        state = "deferred" if deferral else "none"
    elif changed is not None or key_changed:
        state = "stale"
    else:
        state = "current"
    return {
        "state": state,
        "kit": kit,
        "deferral": deferral,
        "changed": changed,
        "key_changed": key_changed,
    }


def setup_may_end() -> tuple[bool, str]:
    """Whether setup may end (the wizard's last step, and the setup mode's
    completion hook): a kit was downloaded, or "I'll do this later" was
    ticked."""
    st = status()
    if st["state"] in ("current", "stale", "deferred"):
        return True, ""
    return False, (
        "Save your recovery kit first (System administration, Backups and recovery, "
        "Make a recovery kit), or check “I'll do this later”: System administration "
        "then keeps reminding until a kit is saved."
    )


def defer(actor, *, request=None):
    from audit.services import record_event

    row = RecoveryKitDeferral.objects.create(by=actor)
    record_event("system.recovery_kit_deferred", actor=actor, request=request)
    return row


def take(actor, task, *, request=None) -> str:
    """The encrypted kit, once: only its requester, a fresh second factor,
    within 24 hours of it being made. Cleared from the database at once."""
    from audit.services import record_event
    from core import browser_ops, demo_mode, fresh_mfa, policy

    demo_mode.refuse_switched(request, error=HostTaskRefused)
    policy.require(actor, "system.run_task")
    if request is None or not fresh_mfa.is_fresh(request):
        raise HostTaskRefused(fresh_mfa.refusal(request))
    if task.kind != Kind.RECOVERY_KIT or task.requested_by_id != getattr(actor, "pk", None):
        raise HostTaskRefused("Only the person who asked for this kit can download it.")
    since = timezone.now() - datetime.timedelta(hours=DOWNLOAD_HOURS)
    with transaction.atomic():
        locked = HostTask.objects.select_for_update().get(pk=task.pk)
        if (
            locked.state != HostTask.State.SUCCEEDED
            or locked.downloaded_at is not None
            or not locked.payload
            or not locked.finished_at
            or locked.finished_at < since
        ):
            raise HostTaskRefused(
                "This kit can no longer be downloaded (once, within 24 hours). Make a new one."
            )
        armored = locked.payload
        locked.payload = ""
        locked.downloaded_at = timezone.now()
        locked.save(update_fields=["payload", "downloaded_at"])
    record_event("system.recovery_kit_downloaded", actor=actor, request=request, target=locked)
    browser_ops._tell_board(
        locked,
        "Recovery kit downloaded",
        f"{browser_ops._name(actor)} downloaded a recovery kit on "
        f"{browser_ops._when(locked.downloaded_at)}. It is encrypted with a passphrase only "
        "they chose; keep it in the association's password manager.",
    )
    return armored


def expire_unclaimed() -> int:
    """Kits nobody downloaded within 24 hours are cleared."""
    since = timezone.now() - datetime.timedelta(hours=DOWNLOAD_HOURS)
    return (
        HostTask.objects.filter(
            kind=Kind.RECOVERY_KIT, downloaded_at__isnull=True, finished_at__lt=since
        )
        .exclude(payload="")
        .update(payload="")
    )


def qr_svgs(armored: str) -> list[str]:
    """The encrypted kit as printable QR codes (ciphertext only), in order."""
    import segno

    chunks = [armored[i : i + QR_CHUNK] for i in range(0, len(armored), QR_CHUNK)]
    total = len(chunks)
    return [
        segno.make(f"KIT {n}/{total}\n{chunk}", error="m", micro=False).svg_inline(scale=2)
        for n, chunk in enumerate(chunks, 1)
    ]


KIT_RE = re.compile(r"^OAK-CREEK-RECOVERY-KIT v1\n[\s\S]{40,30000}$")


def check_upload(raw: bytes) -> str:
    """An uploaded kit file as text, or refused (shape only: it is opened
    on the server)."""
    if len(raw) > 30000:
        raise HostTaskRefused("That file is too large to be a recovery kit.")
    try:
        text = raw.decode("ascii").replace("\r\n", "\n")
    except UnicodeDecodeError as exc:
        raise HostTaskRefused("That is not a recovery kit file.") from exc
    if not KIT_RE.match(text) or "-----END ENCRYPTED KIT-----" not in text:
        raise HostTaskRefused("That is not a recovery kit file.")
    return text


def board_items(user) -> list:
    """My items: save a recovery kit (after "I'll do this later", or when
    the one saved is out of date) for sysadmins."""
    from django.urls import reverse

    from core import policy
    from core.my_items import Item

    # The state first: the permission is only asked when there is something
    # to show, so ordinary pages never check an operations permission (D97).
    st = status()
    if st["state"] not in ("deferred", "stale"):
        return []
    if not policy.can(user, "system.run_task"):
        return []
    detail = (
        "Setup finished without one"
        if st["state"] == "deferred"
        else (
            f"{st['key_changed']} changed since"
            if st["key_changed"]
            else "A server key changed since"
        )
    )
    return [
        Item(
            "System administration",
            "Save a recovery kit",
            detail,
            reverse("recovery_kit"),
            "warning",
            None,
            nav="",
            icon="key",
        )
    ]


# --- Restore from a recovery kit: a new server only (0.52.1, EXP-002) ------------------

NOT_NEW_WORDS = (
    "Restore from a recovery kit is only for a new server, before its setup is complete. "
    "This server is already set up, so a kit cannot replace its backup key, its "
    "key-encryption key or its off-site endpoint."
)
KEY_ID_LABEL = b"oak-creek-portal key id v1\0"  # the same as infra/poc/server_secrets.py
IDS_RE = re.compile(
    r"^ids: backup=([0-9a-f]{16}) kek=([0-9a-f]{16}) "
    r"endpoint=(none|[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?)$",
    re.M,
)


def server_is_new() -> bool:
    """A server is new while it is in initial setup mode (D112): a fresh
    install starts it and it ends for good when setup is complete (or early).
    A server set up before setup mode existed has no record and is not new.
    The agent makes the same check (``host_task_server_is_new``). Setup mode
    reopened by two board members (D-SETUPREOPEN) is a server in use: not new."""
    from core import setup_mode
    from core.models import SetupModeEvent

    if not setup_mode.on():
        return False
    row = setup_mode.latest()
    return row is not None and row.kind != SetupModeEvent.Kind.REOPENED


def restore_problem() -> str:
    return "" if server_is_new() else NOT_NEW_WORDS


def key_id(value: str) -> str:
    """A key's public id (16 hex characters of a labelled SHA-256), the same
    as ``server_secrets.key_id``; never the key."""
    import hashlib

    return hashlib.sha256(KEY_ID_LABEL + (value or "").strip().encode("utf-8")).hexdigest()[:16]


ENDPOINT_RE = re.compile(r"https?://([A-Za-z0-9.-]{1,253})(?::[0-9]{1,5})?(?:[/?#].*)?")
HOST_RE = re.compile(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?")


def endpoint_host(url: str) -> str:
    """The off-site endpoint's host only: http or https, any port and path,
    lowercased; "none" when there is none. The same rule as the agent's
    (``server_secrets._endpoint_host``), so a kit and this server compare
    one value (0.53.0 full check)."""
    match = ENDPOINT_RE.fullmatch((url or "").strip())
    host = match.group(1).lower().rstrip(".") if match else ""
    return host if HOST_RE.fullmatch(host) else "none"


def read_endpoint() -> str:
    """The endpoint a kit made now would carry: the off-site endpoint, but
    only when the read-only key is saved (``recovery_read_key``); else ""."""
    from core import offsite

    return offsite.endpoint() if offsite.read_only_configured() else ""


def kit_ids(text: str) -> dict | None:
    """The ids a kit states in its header (kits made from 0.52.1), or None.
    The agent refuses a kit whose stated ids are not its keys'."""
    header = (text or "").split("-----BEGIN ENCRYPTED KIT-----", 1)[0]
    match = IDS_RE.search(header)
    if not match:
        return None
    return {"backup": match.group(1), "kek": match.group(2), "endpoint": match.group(3)}


def current_ids() -> dict:
    """What this server uses now: the backup key's id (published by the
    agent), CREDENTIALS_KEK's id and the off-site read endpoint's host
    ("none" when no read-only key is saved, as a kit states it)."""
    from django.conf import settings

    from core.models import UpdateStatus

    status = UpdateStatus.objects.filter(pk=1).first()
    backup = str(((status and status.host_security) or {}).get("backup_key_id") or "")
    kek = getattr(settings, "CREDENTIALS_KEK", "") or ""
    # Web holds the root key's id only (D-KEYS), written by start-portal.sh.
    kek_id = key_id(kek) if kek else str(getattr(settings, "CREDENTIALS_KEK_ID", "") or "")
    return {
        "backup": backup if re.fullmatch(r"[0-9a-f]{16}", backup) else "",
        "kek": kek_id if re.fullmatch(r"[0-9a-f]{16}", kek_id) else "",
        "endpoint": endpoint_host(read_endpoint()),
    }


NO_IDS_WORDS = (
    "This kit does not say which keys it holds (made before 0.52.1); you can't see what "
    "the restore would replace. Make a new kit on the old server if you can."
)


def no_ids_warning(task) -> str:
    """For the approver: a kit that states no key ids is still accepted
    (older kits stay usable), but the page says plainly what that means."""
    if not task.payload or kit_ids(task.payload) is not None:
        return ""
    return NO_IDS_WORDS


def replacement_rows(task) -> list[dict]:
    """For the approver of Restore from a recovery kit: each thing it would
    replace, now and from the kit (EXP-002)."""
    now = current_ids()
    new = kit_ids(task.payload) if task.payload else None
    not_stated = "not stated (a kit made before 0.52.1)" if task.payload else "not shown"
    rows = []
    for key, label in (
        ("backup", "Backup encryption key (id)"),
        ("kek", "Key-encryption key, CREDENTIALS_KEK (id)"),
        ("endpoint", "Off-site read endpoint (host)"),
    ):
        current = now[key] or "none"
        kit = (new or {}).get(key) or not_stated
        rows.append({"label": label, "now": current, "kit": kit, "changes": kit != current})
    return rows
