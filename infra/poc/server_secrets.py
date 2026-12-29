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
    kit-open <kit file>      stdin passphrase; KEY=value lines on stdout (the kit's
                             stated key ids, when it has them, must match its keys)
    key-id <file>            the id of the key in <file> (16 hex characters) on stdout
    passphrase-ok            stdin passphrase; exit 0 when strong enough

Sealed input (web -> agent): RSA-OAEP with SHA-256 to the agent's public key,
published in the database each minute; only root here holds the private key.
The agent replaces it after each task that used it, as soon as no other
request still holds input sealed to it (host-tasks.sh rotate_agent_key), so
one key protects only what was typed while it was current.

Recovery kit: a text "secure note" (1Password friendly) encrypted with
AES-256-GCM under a key from scrypt (n=2^17, r=8, p=1, 16-byte salt) of a
passphrase the sysadmin typed (16+ characters or 5+ words); the header lines
are the associated data. Kits made from 0.52.1 add an "ids:" header line:
the ids of the backup key and CREDENTIALS_KEK (``key_id``, a one-way
fingerprint) and the off-site read endpoint's host, so the approver of a
restore sees what it would replace before the kit is opened; kit-open
refuses a kit whose stated ids do not match its keys. The same format is
opened by ``kit-open`` and by ``core.recovery_kit`` tests.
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
# Review 2026-12-25: two server keys the restored records are read with, so a
# new server must have the old server's, not new ones. Neither opens anything
# by itself. AUDIT_HASH_KEY matches recorded bounced addresses (and failed
# sign-in address hashes) to their addresses; BOOKS_PACKAGE_KEY verifies the
# books packages already exported. Kits made before this have neither; a kit
# holds both or none, and restore-kit writes them on the new server.
RECORD_KEYS = ("AUDIT_HASH_KEY", "BOOKS_PACKAGE_KEY")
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
    "BACKUP_S3_READ_ENDPOINT_URL": r"https://[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?(:[0-9]{1,5})?",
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


KEY_ID_LABEL = b"oak-creek-portal key id v1\0"
IDS_RE = (
    r"backup=[0-9a-f]{16} kek=[0-9a-f]{16} "
    r"endpoint=(?:none|[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?)"
)


def key_id(value: str) -> str:
    """A key's public id: 16 hex characters of a labelled SHA-256 (never the
    key, and the same in web: ``core.recovery_kit.key_id``)."""
    return hashlib.sha256(KEY_ID_LABEL + value.strip().encode("utf-8")).hexdigest()[:16]


ENDPOINT_RE = r"https?://([A-Za-z0-9.-]{1,253})(?::[0-9]{1,5})?(?:[/?#].*)?"
HOST_RE = r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?"


def _endpoint_host(url: str) -> str:
    """The off-site endpoint's host only: http or https, any port and path,
    lowercased; "none" when there is none. The same rule in web
    (``core.recovery_kit.endpoint_host``), so both sides state one value."""
    match = re.fullmatch(ENDPOINT_RE, (url or "").strip())
    host = match.group(1).lower().rstrip(".") if match else ""
    return host if re.fullmatch(HOST_RE, host) else "none"


def kit_ids(backup_key: str, kek: str, read: dict | None = None) -> str:
    read = read or {}
    host = _endpoint_host(read.get("BACKUP_S3_READ_ENDPOINT_URL", ""))
    return f"backup={key_id(backup_key)} kek={key_id(kek)} endpoint={host}"


def _header(made: str, ids: str = "") -> str:
    return f"{KIT_MAGIC}\n{KIT_KDF}\nmade: {made}\n" + (f"ids: {ids}\n" if ids else "")


def encrypt_kit(note: str, passphrase: str, made: str, ids: str = "") -> str:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if not passphrase_ok(passphrase):
        raise Refused("passphrase too short")
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}Z", made):
        raise Refused("bad date")
    if ids and not re.fullmatch(IDS_RE, ids):
        raise Refused("bad ids")
    salt, nonce = os.urandom(16), os.urandom(12)
    header = _header(made, ids)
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
    return open_kit(armored, passphrase)[0]


def open_kit(armored: str, passphrase: str) -> tuple[str, str]:
    """The kit's note and its stated ids ("" for a kit made before 0.52.1)."""
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    text = armored.replace("\r\n", "\n").strip() + "\n"
    match = re.fullmatch(
        re.escape(KIT_MAGIC)
        + r"\n"
        + re.escape(KIT_KDF)
        + r"\nmade: ([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}Z)\n"
        + r"(?:ids: ("
        + IDS_RE
        + r")\n)?"
        + re.escape(KIT_BEGIN)
        + r"\n([A-Za-z0-9+/=\n]{40,20000})"
        + re.escape(KIT_END)
        + r"\n",
        text,
    )
    if not match:
        raise Refused("This is not a recovery kit file.")
    ids = match.group(2) or ""
    blob = base64.b64decode(match.group(3).replace("\n", ""), validate=True)
    if len(blob) < 16 + 12 + 16:
        raise Refused("This is not a recovery kit file.")
    salt, nonce, ct = blob[:16], blob[16:28], blob[28:]
    try:
        plain = AESGCM(_kdf(passphrase, salt)).decrypt(
            nonce, ct, _header(match.group(1), ids).encode("ascii")
        )
    except InvalidTag as exc:
        raise Refused("Wrong passphrase, or the file was changed.") from exc
    return plain.decode("utf-8"), ids


def check_ids(ids: str, secrets: dict) -> None:
    """A kit's stated ids (what the approver was shown) must be its keys'."""
    if not ids:
        return
    read = {k: v for k, v in secrets.items() if k.startswith("BACKUP_S3_READ_")}
    if ids != kit_ids(secrets["BACKUP_ENCRYPTION_KEY"], secrets["CREDENTIALS_KEK"], read):
        raise Refused("The kit's stated key ids do not match the keys inside it.")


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
        "BACKUP_S3_READ_ENDPOINT_URL": str(raw.get("endpoint") or "").strip().rstrip("/").lower(),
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


def _records_section(records: dict) -> list[str]:
    if not records:
        return []
    return [
        "== Keys the restored records are read with ==",
        *[f"{name}: {records[name]}" for name in RECORD_KEYS],
        "  (they open nothing by themselves: the first matches addresses whose email",
        "  bounced to their records, the second checks books packages already exported)",
        "",
    ]


def record_keys(values: dict | None) -> dict:
    """Both record keys in the expected form, or none (an older server's .env
    may lack one: the kit then says nothing and a new server makes its own)."""
    values = values or {}
    out = {name: str(values.get(name) or "") for name in RECORD_KEYS}
    if all(re.fullmatch(r"[A-Za-z0-9+/=_-]{32,200}", v) for v in out.values()):
        return out
    return {}


def kit_note(
    facts: dict,
    backup_key: str,
    kek: str,
    read: dict | None = None,
    records: dict | None = None,
) -> str:
    mac = hmac.new(backup_key.encode(), _MAC_LABEL, hashlib.sha256).hexdigest()
    f = {k: _clean_fact(v) for k, v in facts.items()}
    read = read or {}
    records = record_keys(records)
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
            *_records_section(records),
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
            "2. Sign in, open System administration, Backups and recovery, then",
            "   Restore from a recovery kit. Upload this kit file and type its",
            "   passphrase: the server puts these keys in place.",
            "   It puts the off-site read-only key above in place too, so the server can",
            "   list and fetch the off-site backups.",
            "3. Backups and recovery, then Restore from a backup: pick the newest off-site",
            "   backup made before the server was lost.",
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
    records = {}
    for line in note.splitlines():
        for key in SECRET_KEYS:
            if line.startswith(key + ": "):
                out[key] = line.split(": ", 1)[1].strip()
        for key in RECORD_KEYS:
            if line.startswith(key + ": "):
                records[key] = line.split(": ", 1)[1].strip()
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
    if records:
        if not record_keys(records):
            raise Refused("The kit's keys for reading the restored records are incomplete.")
        out.update(records)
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
        elif cmd == "key-id" and len(args) == 1:
            value = Path(args[0]).read_text().strip()
            if not value:
                raise Refused("no key")
            sys.stdout.write(key_id(value) + "\n")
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
            records = record_keys({name: _env_value(args[2], name) for name in RECORD_KEYS})
            note = kit_note(facts, backup_key, kek, read, records)
            kit_secrets(note)  # the kit must hold what kit-open expects
            armored = encrypt_kit(
                note, _stdin_secret(), facts.get("made", ""), kit_ids(backup_key, kek, read)
            )
            _write_private(Path(args[3]), armored.encode("ascii"))
        elif cmd == "kit-open" and len(args) == 1:
            note, ids = open_kit(Path(args[0]).read_text(), _stdin_secret())
            secrets = kit_secrets(note)
            check_ids(ids, secrets)
            for key, value in secrets.items():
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
