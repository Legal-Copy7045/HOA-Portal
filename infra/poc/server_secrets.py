#!/usr/bin/env python3
"""Server secrets the browser asks for but never sees (decision D136).

Run by the VM agent as root with the VM's own python3 (``python3 -I``) and
python3-cryptography (installed by harden-host.sh). Secrets come on stdin or
from root-only files and go to stdout only when the caller sends stdout to a
root-only file; never on a command line, never logged.

    keygen <key file>        new RSA-4096 key for sealed input; public PEM on stdout
    pubkey <key file>        the public PEM on stdout
    open <key file>          stdin "v1:<base64>" (sealed in web) -> plaintext on stdout
    scram                    stdin password -> a SCRAM-SHA-256 verifier (Postgres)
    kit-make <facts json> <backup key file> <env file> <out> [<read key json>]
                             stdin passphrase; writes the encrypted recovery kit
                             (with the off-site read-only key when given, D137)
    kit-open <kit file>      stdin passphrase; KEY=value lines on stdout
    passphrase-ok            stdin passphrase; exit 0 when strong enough

Sealed input (web -> agent): RSA-OAEP with SHA-256 to the agent's public key,
published in the database each minute; only root here holds the private key,
which is replaced after each use.

Recovery kit: a text "secure note" (1Password friendly) encrypted with
AES-256-GCM under a key from scrypt (n=2^17, r=8, p=1, 16-byte salt) of a
passphrase the sysadmin typed (16+ characters or 5+ words); the header lines
are the associated data. The same format is opened by ``kit-open`` and by
``core.recovery_kit`` tests.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import sys
from pathlib import Path

KIT_MAGIC = "OAK-CREEK-RECOVERY-KIT v1"
KIT_KDF = "kdf: scrypt n=131072 r=8 p=1"
KIT_BEGIN = "-----BEGIN ENCRYPTED KIT-----"
KIT_END = "-----END ENCRYPTED KIT-----"
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**17, 8, 1
MIN_PASSPHRASE = 16
MIN_WORDS = 5
MAX_SEALED = 8192
# backup_mac.py: the MAC key is derived from the backup key with this label.
_MAC_LABEL = b"oak-creek-portal backup MAC key v2"
SECRET_KEYS = ("BACKUP_ENCRYPTION_KEY", "CREDENTIALS_KEK")
# D137: the off-site bucket's read-only access (all or none). Never the
# write key the server backs up with. kit-open prints them under these .env
# names, which restore-kit writes on a new server.
READ_KEYS = {
    "Off-site bucket": "BACKUP_S3_READ_BUCKET",
    "Off-site endpoint": "BACKUP_S3_READ_ENDPOINT_URL",
    "Off-site region": "BACKUP_S3_READ_REGION",
    "BACKUP_S3_READ_ACCESS_KEY_ID": "BACKUP_S3_READ_ACCESS_KEY_ID",
    "BACKUP_S3_READ_SECRET_ACCESS_KEY": "BACKUP_S3_READ_SECRET_ACCESS_KEY",  # nosec B105 - a name
}
READ_SHAPES = {
    "BACKUP_S3_READ_BUCKET": r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]",
    "BACKUP_S3_READ_ENDPOINT_URL": r"https://[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?",
    "BACKUP_S3_READ_REGION": r"[a-z0-9-]{1,30}",
    "BACKUP_S3_READ_ACCESS_KEY_ID": r"[A-Za-z0-9+/=_-]{8,128}",
    "BACKUP_S3_READ_SECRET_ACCESS_KEY": r"[A-Za-z0-9+/=_-]{16,128}",  # nosec B105 - a pattern
}


class Refused(Exception):
    pass


def passphrase_ok(passphrase: str) -> bool:
    words = [w for w in re.split(r"\s+", passphrase.strip()) if w]
    return len(passphrase) >= MIN_PASSPHRASE or len(words) >= MIN_WORDS


def _write_private(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".new")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def keygen(key_file: str) -> str:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=4096)
    _write_private(
        Path(key_file),
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )
    return pubkey(key_file)


def _private(key_file: str):
    from cryptography.hazmat.primitives import serialization

    return serialization.load_pem_private_key(Path(key_file).read_bytes(), password=None)


def pubkey(key_file: str) -> str:
    from cryptography.hazmat.primitives import serialization

    return (
        _private(key_file)
        .public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode("ascii")
    )


def open_sealed(key_file: str, sealed: str) -> bytes:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding

    sealed = sealed.strip()
    if not sealed.startswith("v1:") or len(sealed) > MAX_SEALED:
        raise Refused("not a sealed value")
    blob = base64.b64decode(sealed[3:], validate=True)
    return _private(key_file).decrypt(
        blob,
        padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None),
    )


def scram(password: str, salt: bytes | None = None, iterations: int = 4096) -> str:
    """Postgres's SCRAM-SHA-256 verifier: the plaintext never reaches the server."""
    salt = salt or os.urandom(16)
    salted = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    client_key = hmac.new(salted, b"Client Key", hashlib.sha256).digest()
    stored_key = hashlib.sha256(client_key).digest()
    server_key = hmac.new(salted, b"Server Key", hashlib.sha256).digest()
    b64 = base64.b64encode
    return (
        f"SCRAM-SHA-256${iterations}:{b64(salt).decode()}"
        f"${b64(stored_key).decode()}:{b64(server_key).decode()}"
    )


# --- The recovery kit ---------------------------------------------------------------


def _kdf(passphrase: str, salt: bytes) -> bytes:
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

    return Scrypt(salt=salt, length=32, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P).derive(
        passphrase.encode("utf-8")
    )


def _header(made: str) -> str:
    return f"{KIT_MAGIC}\n{KIT_KDF}\nmade: {made}\n"


def encrypt_kit(note: str, passphrase: str, made: str) -> str:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if not passphrase_ok(passphrase):
        raise Refused("passphrase too short")
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}Z", made):
        raise Refused("bad date")
    salt, nonce = os.urandom(16), os.urandom(12)
    header = _header(made)
    blob = (
        salt
        + nonce
        + AESGCM(_kdf(passphrase, salt)).encrypt(
            nonce, note.encode("utf-8"), header.encode("ascii")
        )
    )
    body = base64.b64encode(blob).decode("ascii")
    lines = [body[i : i + 64] for i in range(0, len(body), 64)]
    return header + KIT_BEGIN + "\n" + "\n".join(lines) + "\n" + KIT_END + "\n"


def decrypt_kit(armored: str, passphrase: str) -> str:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    text = armored.replace("\r\n", "\n").strip() + "\n"
    match = re.fullmatch(
        re.escape(KIT_MAGIC)
        + r"\n"
        + re.escape(KIT_KDF)
        + r"\nmade: ([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}Z)\n"
        + re.escape(KIT_BEGIN)
        + r"\n([A-Za-z0-9+/=\n]{40,20000})"
        + re.escape(KIT_END)
        + r"\n",
        text,
    )
    if not match:
        raise Refused("This is not a recovery kit file.")
    blob = base64.b64decode(match.group(2).replace("\n", ""), validate=True)
    if len(blob) < 16 + 12 + 16:
        raise Refused("This is not a recovery kit file.")
    salt, nonce, ct = blob[:16], blob[16:28], blob[28:]
    try:
        plain = AESGCM(_kdf(passphrase, salt)).decrypt(
            nonce, ct, _header(match.group(1)).encode("ascii")
        )
    except InvalidTag as exc:
        raise Refused("Wrong passphrase, or the file was changed.") from exc
    return plain.decode("utf-8")


def _env_value(env_file: str, key: str) -> str:
    for line in Path(env_file).read_text().splitlines():
        if line.startswith(key + "="):
            return line.split("=", 1)[1].strip().strip("\"'")
    return ""


def _clean_fact(value) -> str:
    return re.sub(r"[^A-Za-z0-9 .:,_()/+-]", "", str(value))[:120]


def read_access(raw: dict | None) -> dict:
    """The read-only access from ``recovery_read_key`` as .env names, every
    value checked; {} when none was saved (or anything is malformed)."""
    raw = raw or {}
    values = {
        "BACKUP_S3_READ_BUCKET": str(raw.get("bucket") or ""),
        "BACKUP_S3_READ_ENDPOINT_URL": str(raw.get("endpoint") or "").rstrip("/"),
        "BACKUP_S3_READ_REGION": str(raw.get("region") or "auto"),
        "BACKUP_S3_READ_ACCESS_KEY_ID": str(raw.get("access_key_id") or ""),
        "BACKUP_S3_READ_SECRET_ACCESS_KEY": str(raw.get("secret_access_key") or ""),
    }
    if not all(re.fullmatch(READ_SHAPES[k], v) for k, v in values.items()):
        return {}
    return values


def _read_section(read: dict) -> list[str]:
    if not read:
        return [
            "== Off-site backups: read-only access ==",
            "Not in this kit: no read-only key was saved on Keys and connections when it was",
            "made. Save one there (Off-site backups: read-only key), then make a new kit.",
        ]
    return [
        "== Off-site backups: read-only access ==",
        f"Off-site bucket: {read['BACKUP_S3_READ_BUCKET']}",
        f"Off-site endpoint: {read['BACKUP_S3_READ_ENDPOINT_URL']}",
        f"Off-site region: {read['BACKUP_S3_READ_REGION']}",
        f"BACKUP_S3_READ_ACCESS_KEY_ID: {read['BACKUP_S3_READ_ACCESS_KEY_ID']}",
        f"BACKUP_S3_READ_SECRET_ACCESS_KEY: {read['BACKUP_S3_READ_SECRET_ACCESS_KEY']}",
        "  (this key can only list and read the bucket; the key the server writes",
        "  backups with is not in this kit, on purpose)",
    ]


def kit_note(facts: dict, backup_key: str, kek: str, read: dict | None = None) -> str:
    mac = hmac.new(backup_key.encode(), _MAC_LABEL, hashlib.sha256).hexdigest()
    f = {k: _clean_fact(v) for k, v in facts.items()}
    read = read or {}
    return "\n".join(
        [
            f"{f.get('site', 'HOA portal')} - recovery kit",
            f"Made: {f.get('made', '')}",
            f"Portal version: {f.get('version', '')}",
            f"Backups kept on the server in: {f.get('backup_dir', '')}",
            f"Off-site backup bucket: {f.get('offsite', 'not set up')}",
            f"Newest backup these keys open: {f.get('newest_backup', 'none yet')}",
            "",
            "== Keys (keep this note secret) ==",
            f"BACKUP_ENCRYPTION_KEY: {backup_key}",
            f"BACKUP_SIGNING_KEY: {mac}",
            "  (derived from the backup encryption key; listed for checking only)",
            f"CREDENTIALS_KEK: {kek}",
            "",
            *_read_section(read),
            "",
            "== What these keys open ==",
            "The backup encryption key opens every backup made since it was created, on the",
            "server and off-site; the signing key proves a backup was not changed. The",
            "key-encryption key opens the service keys saved on Keys and connections that",
            "are inside those backups, and the vendor documents with them.",
            "",
            "== Not in this kit, on purpose ==",
            "The Django secret key, the database passwords and the Cloudflare tunnel token.",
            "A new server makes new ones at install. Everyone signs in again; a secret vote",
            "that was open when the backup was taken cannot be counted on the new server.",
            "",
            "== Recovering on a new server ==",
            "1. Run the one-time install command for the newest release on the new server",
            "   (the portal's install guide) with a tunnel token for the new server.",
            "2. Sign in, open Server tasks, then Restore from a recovery kit. Upload this kit",
            "   file and type its passphrase: the server puts these keys in place.",
            "   It puts the off-site read-only key above in place too, so the server can",
            "   list and fetch the off-site backups.",
            "3. Server tasks, then Restore from a backup: pick the newest off-site backup.",
            "4. Check that Keys and connections shows the off-site keys again (they come",
            "   back with the backup) and test them.",
            "",
            "Store this file (or the encrypted text) in the association's password manager",
            "as a secure note, with the passphrase kept separately.",
            "",
        ]
    )


def kit_secrets(note: str) -> dict:
    """The kit's keys: both server keys (required) and, when the kit holds
    them, all five read-only access values (D137; older kits have none)."""
    out = {}
    read = {}
    for line in note.splitlines():
        for key in SECRET_KEYS:
            if line.startswith(key + ": "):
                out[key] = line.split(": ", 1)[1].strip()
        for label, name in READ_KEYS.items():
            if line.startswith(label + ": "):
                read[name] = line.split(": ", 1)[1].strip()
    if set(out) != set(SECRET_KEYS):
        raise Refused("The kit does not hold the keys it should.")
    for key, value in out.items():
        if not re.fullmatch(r"[A-Za-z0-9+/=_-]{32,200}", value):
            raise Refused(f"The kit's {key} is not in the expected form.")
    if read:
        if set(read) != set(READ_KEYS.values()):
            raise Refused("The kit's off-site read-only access is incomplete.")
        for name, value in read.items():
            if not re.fullmatch(READ_SHAPES[name], value):
                raise Refused(f"The kit's {name} is not in the expected form.")
        out.update(read)
    return out


def _stdin_secret() -> str:
    data = sys.stdin.read(4096)
    return data.rstrip("\n")


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    cmd, args = argv[1], argv[2:]
    try:
        if cmd == "keygen" and len(args) == 1:
            sys.stdout.write(keygen(args[0]))
        elif cmd == "pubkey" and len(args) == 1:
            sys.stdout.write(pubkey(args[0]))
        elif cmd == "open" and len(args) == 1:
            sys.stdout.buffer.write(open_sealed(args[0], sys.stdin.read(MAX_SEALED + 10)))
        elif cmd == "scram" and not args:
            sys.stdout.write(scram(_stdin_secret()) + "\n")
        elif cmd == "passphrase-ok" and not args:
            return 0 if passphrase_ok(_stdin_secret()) else 1
        elif cmd == "kit-make" and len(args) in (4, 5):
            facts = json.loads(Path(args[0]).read_text())
            backup_key = Path(args[1]).read_text().strip()
            kek = _env_value(args[2], "CREDENTIALS_KEK")
            if not backup_key or not kek:
                raise Refused("The backup key or CREDENTIALS_KEK is missing on this server.")
            raw = {}
            if len(args) == 5 and Path(args[4]).is_file():
                try:
                    raw = json.loads(Path(args[4]).read_text() or "{}")
                except ValueError:
                    raw = {}
            read = read_access(raw if isinstance(raw, dict) else {})
            if raw and not read:
                raise Refused("The off-site read-only key saved in the portal is malformed.")
            note = kit_note(facts, backup_key, kek, read)
            kit_secrets(note)  # the kit must hold what kit-open expects
            armored = encrypt_kit(note, _stdin_secret(), facts.get("made", ""))
            _write_private(Path(args[3]), armored.encode("ascii"))
        elif cmd == "kit-open" and len(args) == 1:
            note = decrypt_kit(Path(args[0]).read_text(), _stdin_secret())
            for key, value in kit_secrets(note).items():
                sys.stdout.write(f"{key}={value}\n")
        else:
            print(__doc__, file=sys.stderr)
            return 2
    except Refused as exc:
        print(f"Refusing: {exc}", file=sys.stderr)
        return 3
    except Exception as exc:  # never a value in the message
        print(f"ERROR: {type(exc).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
