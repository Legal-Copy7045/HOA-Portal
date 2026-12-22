"""The test box keeps its own Keys and connections across a refresh (D132).

Every refresh replaces the test box's database with the masked production
copy, and the masker removes every credential from that copy. So that the
test box's own keys (its email relay, Stripe test key, SimpleFIN demo
bridge, ...) are set once in the browser and survive:

1. ``export_sealed()`` runs BEFORE the database is emptied: it reads what is
   in effect now (``credentials.state()``), and re-seals it for transfer
   inside the box, under a key derived from this box's own CREDENTIALS_KEK
   (a different derivation from the stored values, with its own context). The
   blob goes to a root-only folder on the same server, is shredded after the
   refresh and is never printed, logged or sent anywhere.
2. The copy is loaded. It holds no credentials at all.
3. ``restore_sealed()`` runs after the load and migration: it refuses unless
   the credential tables are empty (so production's credentials are
   never present), then writes one active change per service, sealed again
   under the test box's CREDENTIALS_KEK exactly like a browser save.

Test box only. Audit and logs carry service names and counts, never a value
or a service's key material.
"""

from __future__ import annotations

import contextlib
import json
import os
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from core import credentials, environment

TRANSFER_FORMAT = b"TC1\x00"
_SALT = b"oak-creek-portal test box credential transfer"
_INFO = b"oak-creek-portal test box credential transfer aes-256-gcm v1"
_AAD = b"test-box-credential-transfer"


class TransferError(Exception):
    """Safe to show: never contains a value."""


@dataclass
class Result:
    services: int = 0
    values: int = 0
    unreadable: int = 0


def _require_test_box() -> None:
    if not environment.is_test():
        raise TransferError("Refusing: only the test box (ENVIRONMENT=test) keeps keys this way.")
    if not credentials.kek_configured():
        raise TransferError("CREDENTIALS_KEK is not set on this server: nothing can be kept.")


def _transfer_key() -> bytes:
    kek = settings.CREDENTIALS_KEK
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=_SALT, info=_INFO).derive(kek.encode())


def _gather() -> tuple[list[dict], Result]:
    """What is in effect now, grouped by the service that saved it."""
    # Read straight from the database (CodeRabbit sweep): state() turns a
    # failed read into "nothing saved", which would wipe the box's keys.
    from django.db import DatabaseError

    credentials.forget()
    try:
        st = credentials._load()
    except (DatabaseError, RuntimeError) as exc:
        raise TransferError(
            "The saved keys could not be read: nothing was kept. Try the refresh again."
        ) from exc
    result = Result()
    by_service: dict[str, dict] = {}
    for name, cur in st.values.items():
        if cur.unreadable:
            result.unreadable += 1
            continue
        service = cur.change.service
        entry = by_service.setdefault(
            service,
            {
                "service": service,
                "account_ref": cur.change.account_ref or "",
                "test_ok": cur.change.test_ok,
                "test_code": cur.change.test_code or "",
                "saved_anyway": bool(cur.change.saved_anyway),
                "values": [],
            },
        )
        entry["values"].append(
            {"name": name, "value": cur.value, "last4": cur.last4, "shown": cur.shown}
        )
        result.values += 1
    # A pinned account with no value in effect still stays pinned.
    for service, ref in st.pins.items():
        entry = by_service.setdefault(
            service,
            {
                "service": service,
                "account_ref": ref,
                "test_ok": None,
                "test_code": "",
                "saved_anyway": False,
                "values": [],
            },
        )
        entry["account_ref"] = ref
    result.services = len(by_service)
    return [by_service[k] for k in sorted(by_service)], result


def export_sealed() -> tuple[bytes, Result]:
    """The test box's own credentials, sealed for transfer within this box."""
    _require_test_box()
    items, result = _gather()
    if result.unreadable:
        # A wrong key would lose these for good once the refresh replaces the
        # database (CodeRabbit sweep): stop instead.
        raise TransferError(
            f"{result.unreadable} saved key(s) can't be opened with this server's "
            "CREDENTIALS_KEK: nothing was kept, and the refresh should not go ahead."
        )
    from comms import testphone

    # The test phone saved on Testers (b085) comes along too.
    payload = json.dumps(
        {"v": 1, "services": items, "test_phone": testphone.for_transfer()},
        separators=(",", ":"),
    ).encode()
    nonce = os.urandom(12)
    blob = TRANSFER_FORMAT + nonce + AESGCM(_transfer_key()).encrypt(nonce, payload, _AAD)
    return blob, result


def _open(blob: bytes) -> dict:
    blob = bytes(blob)
    if not blob.startswith(TRANSFER_FORMAT) or len(blob) < len(TRANSFER_FORMAT) + 12 + 16:
        raise TransferError("The saved keys file is not readable here; nothing was restored.")
    nonce = blob[len(TRANSFER_FORMAT) : len(TRANSFER_FORMAT) + 12]
    try:
        raw = AESGCM(_transfer_key()).decrypt(nonce, blob[len(TRANSFER_FORMAT) + 12 :], _AAD)
        data = json.loads(raw)
    except (InvalidTag, ValueError) as exc:
        raise TransferError(
            "The saved keys file is not readable here (CREDENTIALS_KEK changed?); "
            "nothing was restored."
        ) from exc
    if not isinstance(data, dict) or data.get("v") != 1:
        raise TransferError("The saved keys file has an unknown format; nothing was restored.")
    return data


def restore_sealed(blob: bytes) -> Result:
    """Write the saved keys back, sealed under this box's CREDENTIALS_KEK.
    Refuses unless no credential is in the database (production's were
    removed by the masker and must never be here)."""
    from audit.models import Channel
    from audit.services import record_event
    from core.models import CredentialChange, CredentialValue

    _require_test_box()
    if CredentialChange.objects.exists() or CredentialValue.objects.exists() or _any_decision():
        raise TransferError(
            "Refusing: the loaded copy still holds Keys and connections rows; "
            "the masker should have removed them."
        )
    data = _open(blob)
    items = data["services"]
    result = Result()
    now = timezone.now()
    with transaction.atomic():
        for item in items:
            service = item["service"]
            service_def = credentials.BY_KEY.get(service)
            if service_def is None:
                continue
            kind = CredentialChange.Kind.SET if item["values"] else CredentialChange.Kind.PIN_CHANGE
            change = CredentialChange.objects.create(
                service=service,
                kind=kind,
                requested_by=None,
                requested_at=now,
                approvals_needed=0,
                wait_hours=0,
                account_ref=(item.get("account_ref") or "")[:64],
                test_ok=item.get("test_ok"),
                test_code=(item.get("test_code") or "")[:40],
                saved_anyway=bool(item.get("saved_anyway")),
            )
            result.services += 1
            for v in item["values"]:
                name = v["name"]
                if name not in credentials.NAMES:
                    continue
                CredentialValue.objects.create(
                    change=change,
                    name=name,
                    ciphertext=credentials.seal(v["value"], name, change.pk),
                    last4=(v.get("last4") or "")[:4],
                    shown=(v.get("shown") or "")[:200],
                    key_id=credentials.key_id(),
                )
                result.values += 1
        from comms import testphone

        phone_kept = testphone.restore(data.get("test_phone") or "")
        record_event(
            "testcopy.credentials_kept",
            channel=Channel.CLI,
            metadata={
                "services": result.services,
                "values": result.values,
                "test_phone": phone_kept,
            },
        )
    credentials.forget()
    # D-KEYS: the web copies of what web needs, at once (the worker would
    # also make them within 10 minutes).
    from core import kek_rotation

    with contextlib.suppress(kek_rotation.RotationError):
        kek_rotation.rewrap()
    return result


def _any_decision() -> bool:
    from core.models import CredentialDecision, CredentialReseal

    return CredentialDecision.objects.exists() or CredentialReseal.objects.exists()
