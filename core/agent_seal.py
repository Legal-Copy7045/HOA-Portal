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
"""

from __future__ import annotations

import base64

from django.views.decorators.debug import sensitive_variables

MIN_BITS = 3072
PREFIX = "v1:"


class SealError(Exception):
    """The secret cannot be handed over now (shown to the person as is)."""


def public_key_pem() -> str:
    from core.models import UpdateStatus

    return (
        UpdateStatus.objects.filter(pk=1).values_list("agent_public_key", flat=True).first() or ""
    )


def _public_key():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    pem = public_key_pem()
    if not pem.startswith("-----BEGIN PUBLIC KEY-----"):
        raise SealError(
            "The server's agent has not published its key yet, so nothing typed here can "
            "be handed to it. Re-apply host security on Server tasks, wait a minute and try "
            "again."
        )
    try:
        key = serialization.load_pem_public_key(pem.encode("ascii"))
    except ValueError as exc:
        raise SealError("The server's agent key could not be read.") from exc
    if not isinstance(key, rsa.RSAPublicKey) or key.key_size < MIN_BITS:
        raise SealError("The server's agent key is not one this portal accepts.")
    return key


def check_available() -> None:
    """Raise SealError (in words) when nothing can be sealed for the agent now."""
    _public_key()


def available() -> bool:
    try:
        _public_key()
    except SealError:
        return False
    return True


@sensitive_variables("secret")
def seal(secret: str) -> str:
    """``secret`` sealed for the agent, as ``v1:<base64>``."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding

    data = (secret or "").encode("utf-8")
    if not data:
        raise SealError("Nothing was typed.")
    key = _public_key()
    limit = key.key_size // 8 - 2 * 32 - 2
    if len(data) > limit:
        raise SealError("That is too long to hand to the server.")
    blob = key.encrypt(
        data,
        padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None),
    )
    return PREFIX + base64.b64encode(blob).decode("ascii")
