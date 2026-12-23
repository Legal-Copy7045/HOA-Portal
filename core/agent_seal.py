"""Hand a typed secret to the server agent without keeping it (D136).

A secret the sysadmin types in the browser for the server (a replacement
Cloudflare tunnel token, an earlier Django secret key, a recovery kit's
passphrase) is sealed here, in the web process, with RSA-OAEP (SHA-256) to
the agent's own public key, which the agent publishes in
``UpdateStatus.agent_public_key`` each minute. Only root on the server holds
the private key (``/var/lib/hoa-portal/agent-key.pem``, mode 600, made by
``infra/poc/server_secrets.py keygen``). The sealed text is the only thing
written (``HostTask.sealed_input``); the agent clears it before it opens it.
The plaintext lives in this process's memory for the request only: it is
never stored, logged, audited, emailed or put back into a page.

What this does not protect against: code running inside web while the
secret is typed could read it (as it could read anything typed), and could
swap the published public key. That is the same trust every page that takes
a password already places in web.

A secret web cannot open (the saved Ubuntu Pro token, D-KEYS) is sealed by
the worker with ``seal_pinned`` instead (0.61.0 review EXP-001, fixed in
0.63.0): the agent also writes its public key to a root-owned file on the
host (``/var/lib/hoa-portal/agent-pub/agent-key.pub``), mounted read-only
into the worker alone (``settings.AGENT_PUBLIC_KEY_FILE``), and the worker
seals only when that file and the key in the database are the same key. A
key swapped in the database by code inside web is refused, recorded and
reported to the sysadmins; the database also refuses web's role any change
to that column (``core.db_roles``). Nothing is pinned in ``.env``: the agent
replaces its key after each sealed task and rewrites the file each time.
"""

from __future__ import annotations

import base64
import logging
import time
from pathlib import Path

from django.conf import settings
from django.views.decorators.debug import sensitive_variables

MIN_BITS = 3072
PREFIX = "v1:"
# The agent writes its file a moment before the database (publish_agent_key,
# through `docker compose exec`, which can take seconds on a busy small VM);
# a mismatch is read again RECHECK_TRIES times, this pause apart (about 10 s
# in all), before it counts (BUG-003, 0.63.0 review).
RECHECK_SECONDS = 2.0
RECHECK_TRIES = 5
logger = logging.getLogger(__name__)

MISMATCH = (
    "The server's agent key does not match the one the server holds: nothing was handed "
    "over. The sysadmins have been told; check System administration and the incident timeline "
    "before asking again."
)
NO_FILE = (
    "The background worker cannot read the server agent's key from the server itself, so "
    "nothing was handed over. Re-apply host security on System administration, wait a minute and "
    "try again."
)


class SealError(Exception):
    """The secret cannot be handed over now (shown to the person as is)."""


def public_key_pem() -> str:
    from core.models import UpdateStatus

    return (
        UpdateStatus.objects.filter(pk=1).values_list("agent_public_key", flat=True).first() or ""
    )


def _public_key():
    pem = public_key_pem()
    if not pem.startswith("-----BEGIN PUBLIC KEY-----"):
        raise SealError(
            "The server's agent has not published its key yet, so nothing typed here can "
            "be handed to it. Re-apply host security (System administration, Host "
            "security), wait a minute and try again."
        )
    return _load(pem)


def _load(pem: str):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    try:
        key = serialization.load_pem_public_key(pem.strip().encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise SealError("The server's agent key could not be read.") from exc
    if not isinstance(key, rsa.RSAPublicKey) or key.key_size < MIN_BITS:
        raise SealError("The server's agent key is not one this portal accepts.")
    return key


def _der(key) -> bytes:
    from cryptography.hazmat.primitives import serialization

    return key.public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )


def _pinned_key():
    """The agent's key from the host file, read only (the worker's mount)."""
    path = Path(getattr(settings, "AGENT_PUBLIC_KEY_FILE", "") or "")
    try:
        text = path.read_text(encoding="ascii") if str(path) not in ("", ".") else ""
    except (OSError, UnicodeDecodeError):
        text = ""
    if not text.strip().startswith("-----BEGIN PUBLIC KEY-----"):
        raise SealError(NO_FILE)
    return _load(text)


def _matching_key():
    """The file's key when the database holds the same key, else None."""
    pinned = _pinned_key()
    published = _public_key()
    return pinned if _der(pinned) == _der(published) else None


def _report_mismatch(purpose: str) -> None:
    """A tamper signal: audited, on the incident timeline, emailed to the
    sysadmins. Words and a purpose only; never a key or a fingerprint."""
    from django.core.mail import send_mail

    from audit.models import Channel, Outcome
    from audit.services import record_event
    from core import ops_timeline
    from core.health import sysadmin_emails
    from core.site_name import short_name

    record_event(
        "system.agent_key_mismatch",
        actor=None,
        channel=Channel.WORKER,
        outcome=Outcome.DENIED,
        metadata={"purpose": purpose[:40]},
    )
    sent = 0
    from core.email import mail_audience

    with mail_audience(sysadmin_emails()):  # D-SENT-LIST
        for address in sysadmin_emails():
            try:
                sent += send_mail(
                    f"[{short_name()}] Host security: the agent key in the database was changed",
                    "The background worker was asked to hand a saved key to the server's agent, "
                    "but the agent key in the portal's database is not the key the agent itself "
                    "wrote on the server. Nothing was handed over.\n\n"
                    "Only the server's agent writes that key; a different one may mean code "
                    "running in the web server changed it. Treat this as a possible security "
                    "incident: see the runbook's Host security section and the incident timeline "
                    f"on System administration.\n\n-- \n{settings.SITE_NAME}",
                    None,
                    [address],
                )
            except Exception:  # counted below; no address or error text in the log
                logger.warning("agent_seal.mismatch_mail_failed")
    ops_timeline.record(
        "host",
        "Agent key mismatch: the key in the database is not the one the agent wrote on the "
        "server; nothing was handed over" + ("" if sent else ". The alert email reached nobody"),
        key="agent_key",
        state="problem",
        count=sent,
    )


def check_available() -> None:
    """Raise SealError (in words) when nothing can be sealed for the agent now."""
    _public_key()


def available() -> bool:
    try:
        _public_key()
    except SealError:
        return False
    return True


@sensitive_variables("data")
def _encrypt(key, data: bytes) -> str:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding

    limit = key.key_size // 8 - 2 * 32 - 2
    if len(data) > limit:
        raise SealError("That is too long to hand to the server.")
    blob = key.encrypt(
        data,
        padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None),
    )
    return PREFIX + base64.b64encode(blob).decode("ascii")


@sensitive_variables("secret")
def seal(secret: str) -> str:
    """``secret`` sealed for the agent, as ``v1:<base64>``."""
    data = (secret or "").encode("utf-8")
    if not data:
        raise SealError("Nothing was typed.")
    key = _public_key()
    return _encrypt(key, data)


@sensitive_variables("secret")
def seal_pinned(secret: str, *, purpose: str) -> str:
    """The worker's seal for a secret web cannot open (EXP-001): ``secret``
    sealed to the agent's key only when the key the agent wrote on the host
    (``settings.AGENT_PUBLIC_KEY_FILE``) is the key in the database. A
    missing file is refused in words; a different key is refused, recorded
    and reported (``purpose`` names what was being handed over)."""
    data = (secret or "").encode("utf-8")
    if not data:
        raise SealError("Nothing was typed.")
    key = _matching_key()
    tries = RECHECK_TRIES if RECHECK_SECONDS else 0
    while key is None and tries > 0:
        tries -= 1
        time.sleep(RECHECK_SECONDS)  # the agent may be between its file and the database
        key = _matching_key()
    if key is None:
        _report_mismatch(purpose)
        raise SealError(MISMATCH)
    return _encrypt(key, data)
