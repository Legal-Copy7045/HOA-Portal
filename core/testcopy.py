"""The masked production copy on its way to the test box (D132).

Keys. Each box holds one server-only seed (32 random bytes in its ``.env``,
made by start-portal.sh, like CREDENTIALS_KEK): the test box's
``TEST_COPY_SEED``, production's ``MASKCOPY_SIGNING_SEED``. Key pairs are
derived from it with HKDF, so nothing else is stored:

* the test box: an X25519 pair (copies are encrypted to it) and an Ed25519
  pair (it signs its heartbeat). Its public half, ``hoatest1:<x>:<ed>``, is
  pasted on production's Keys and connections (a non-secret);
* production: an Ed25519 pair that signs every copy. Its public half,
  ``hoaprod1:<ed>``, is pasted on the test box (or put in its ``.env``), and
  the test box refuses a copy not signed by it.

The private keys never leave their box: the copy is encrypted on production
to the test box's public key, and only the test box can open it.

Format of a copy (``.hoacopy``): ``MAGIC``, a JSON header (stamp, release,
when), the ephemeral X25519 public key and a nonce prefix; then chunks of at
most ``CHUNK`` bytes sealed with AES-256-GCM under a key from X25519 + HKDF,
each nonce counting up and the last chunk flagged (so a cut-off or reordered
file fails); then an Ed25519 signature over the SHA-256 of everything
before it. The test box checks the signature over the whole file before it
decrypts a single byte.

The heartbeat (``test-copies/heartbeat.json``): the test box's running
release, since when it has run it, and when it wrote this, signed with its
Ed25519 key. Production's Install update reads it for the soak rule
(``releases.require_test_soak_hours``, ``soak_refusal``).
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import io
import json
import logging
import os
import re
import struct

from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from django.conf import settings
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

logger = logging.getLogger(__name__)

MAGIC = b"HOACOPY1"
CHUNK = 1024 * 1024
NONCE_PREFIX = 7
SIG_BYTES = 64
BOX_PREFIX = "hoatest1"
PROD_PREFIX = "hoaprod1"
BUCKET_PREFIX = "test-copies/"
HEARTBEAT_NAME = "heartbeat.json"
HEARTBEAT_MAX_AGE = datetime.timedelta(hours=2)
COPIES_KEPT = 3
STAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{4}Z$")
COPY_NAME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{4}Z)\.hoacopy$")
_SIG_LABEL = b"oak-creek-portal test copy signature v1"
_HB_LABEL = b"oak-creek-portal test box heartbeat v1"


class CopyError(Exception):
    """A copy or key that cannot be used; the message is safe to show."""


# --- Keys ---------------------------------------------------------------------------------


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


@sensitive_variables("seed", "raw")
def _seed_bytes(seed: str) -> bytes:
    raw = (seed or "").strip()
    if not re.fullmatch(r"[0-9a-fA-F]{64,}", raw):
        raise CopyError("The server's key seed is missing or not hex (made at start-up).")
    return bytes.fromhex(raw)


@sensitive_variables("seed")
def _derive(seed: str, label: bytes) -> bytes:
    return HKDF(
        algorithm=hashes.SHA256(), length=32, salt=b"oak-creek-portal test copy keys", info=label
    ).derive(_seed_bytes(seed))


def _raw_public(key) -> bytes:
    return key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


@sensitive_variables("seed")
def box_keys(seed: str) -> tuple[X25519PrivateKey, Ed25519PrivateKey]:
    return (
        X25519PrivateKey.from_private_bytes(_derive(seed, b"x25519 decrypt")),
        Ed25519PrivateKey.from_private_bytes(_derive(seed, b"ed25519 heartbeat")),
    )


@sensitive_variables("seed")
def box_public(seed: str) -> str:
    x, ed = box_keys(seed)
    return f"{BOX_PREFIX}:{_b64(_raw_public(x.public_key()))}:{_b64(_raw_public(ed.public_key()))}"


@sensitive_variables("seed")
def signing_key(seed: str) -> Ed25519PrivateKey:
    return Ed25519PrivateKey.from_private_bytes(_derive(seed, b"ed25519 production copy"))


@sensitive_variables("seed")
def production_public(seed: str) -> str:
    return f"{PROD_PREFIX}:{_b64(_raw_public(signing_key(seed).public_key()))}"


def parse_box_public(text: str) -> tuple[X25519PublicKey, Ed25519PublicKey]:
    parts = (text or "").strip().split(":")
    try:
        if len(parts) != 3 or parts[0] != BOX_PREFIX:
            raise ValueError
        x, ed = _unb64(parts[1]), _unb64(parts[2])
        if len(x) != 32 or len(ed) != 32:
            raise ValueError
        return X25519PublicKey.from_public_bytes(x), Ed25519PublicKey.from_public_bytes(ed)
    except (ValueError, TypeError) as exc:
        raise CopyError(
            f"That is not a test box key (it starts with {BOX_PREFIX}: and has two parts)."
        ) from exc


def parse_production_public(text: str) -> Ed25519PublicKey:
    parts = (text or "").strip().split(":")
    try:
        if len(parts) != 2 or parts[0] != PROD_PREFIX:
            raise ValueError
        raw = _unb64(parts[1])
        if len(raw) != 32:
            raise ValueError
        return Ed25519PublicKey.from_public_bytes(raw)
    except (ValueError, TypeError) as exc:
        raise CopyError(
            f"That is not production's copy-signing key (it starts with {PROD_PREFIX}:)."
        ) from exc


def configured_box_key() -> str:
    """The test box's public key as production knows it (Keys and connections
    or .env), or ""."""
    from core import credentials

    return (credentials.get("TEST_BOX_PUBLIC_KEY") or "").strip()


def configured_production_key() -> str:
    from core import credentials

    return (credentials.get("PRODUCTION_COPY_PUBLIC_KEY") or "").strip()


# --- Sealing a copy -----------------------------------------------------------------------


def _stream_key(shared: bytes, eph_pub: bytes, box_pub: bytes) -> bytes:
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=eph_pub + box_pub,
        info=b"oak-creek-portal test copy aes-256-gcm v1",
    ).derive(shared)


def _nonce(prefix: bytes, counter: int, last: bool) -> bytes:
    return prefix + struct.pack(">I", counter) + (b"\x01" if last else b"\x00")


# What send-test-copy.sh writes after a pg_dump that finished.
END_MARK = b"HOA-MASKED-DUMP-WHOLE"


class WholeDump:
    """The dump on stdin without its end mark. One that ends without the mark was
    cut short (pg_dump failed): refused before anything is uploaded."""

    def __init__(self, raw):
        self.raw, self.buf, self.ended, self.given = raw, b"", False, False

    def read(self, size: int) -> bytes:
        keep = len(END_MARK)
        while not self.ended and len(self.buf) < size + keep:
            more = self.raw.read(size + keep - len(self.buf))
            if more:
                self.buf += more
                continue
            self.ended = True
            if not self.buf.endswith(END_MARK) or (len(self.buf) == keep and not self.given):
                raise CopyError("The masked dump is not whole; nothing was uploaded.")
            self.buf = self.buf[:-keep]
        cut = size if self.ended else min(size, len(self.buf) - keep)
        out, self.buf = self.buf[:cut], self.buf[cut:]
        self.given = self.given or bool(out)
        return out


@sensitive_variables("signing_seed", "key", "shared")
def seal(source, out, *, box_key: str, signing_seed: str, stamp: str, release: str) -> int:
    """Encrypt the plaintext stream ``source`` to the test box's public key
    into ``out``, signed with production's key. Returns the bytes written."""
    if not STAMP_RE.fullmatch(stamp):
        raise CopyError("Bad copy stamp.")
    box_x, _ = parse_box_public(box_key)
    signer = signing_key(signing_seed)
    eph = X25519PrivateKey.generate()
    eph_pub, box_pub = _raw_public(eph.public_key()), _raw_public(box_x)
    key = _stream_key(eph.exchange(box_x), eph_pub, box_pub)
    prefix = os.urandom(NONCE_PREFIX)
    header = json.dumps(
        {"stamp": stamp, "release": re.sub(r"[^0-9a-z.-]", "", release)[:40], "v": 1},
        sort_keys=True,
    ).encode()
    head = MAGIC + struct.pack(">I", len(header)) + header + eph_pub + prefix
    digest = hashlib.sha256()
    written = 0

    def emit(data: bytes):
        nonlocal written
        digest.update(data)
        out.write(data)
        written += len(data)

    emit(head)
    aead = AESGCM(key)
    counter = 0
    chunk = source.read(CHUNK)
    while True:
        following = source.read(CHUNK) if chunk else b""
        last = not following
        ct = aead.encrypt(_nonce(prefix, counter, last), chunk, head)
        emit(struct.pack(">I", len(ct)) + ct)
        if last:
            break
        chunk, counter = following, counter + 1
    signature = signer.sign(_SIG_LABEL + digest.digest())
    out.write(signature)
    return written + len(signature)


def _read_head(f) -> tuple[bytes, dict, bytes, bytes]:
    magic = f.read(len(MAGIC))
    if magic != MAGIC:
        raise CopyError("This is not a test copy.")
    (hlen,) = struct.unpack(">I", f.read(4))
    if hlen > 4096:
        raise CopyError("The copy's header is too long.")
    header = f.read(hlen)
    eph_pub = f.read(32)
    prefix = f.read(NONCE_PREFIX)
    if len(eph_pub) != 32 or len(prefix) != NONCE_PREFIX:
        raise CopyError("The copy is cut off.")
    try:
        info = json.loads(header)
    except ValueError as exc:
        raise CopyError("The copy's header is unreadable.") from exc
    if not isinstance(info, dict) or not STAMP_RE.fullmatch(str(info.get("stamp", ""))):
        raise CopyError("The copy's header is unreadable.")
    head = magic + struct.pack(">I", hlen) + header + eph_pub + prefix
    return head, info, eph_pub, prefix


def verify_signature(path: str, production_key: str) -> dict:
    """Check the whole file's signature (before anything is decrypted).
    Returns the header."""
    public = parse_production_public(production_key)
    size = os.path.getsize(path)
    if size < len(MAGIC) + 4 + 32 + NONCE_PREFIX + SIG_BYTES:
        raise CopyError("The copy is cut off.")
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        _, info, _, _ = _read_head(f)
        f.seek(0)
        left = size - SIG_BYTES
        while left:
            block = f.read(min(CHUNK, left))
            if not block:
                raise CopyError("The copy is cut off.")
            digest.update(block)
            left -= len(block)
        signature = f.read(SIG_BYTES)
    try:
        public.verify(signature, _SIG_LABEL + digest.digest())
    except InvalidSignature as exc:
        raise CopyError("The copy is not signed by production's key: refused.") from exc
    return info


@sensitive_variables("seed", "key", "box_x")
def open_copy(path: str, out, *, seed: str, production_key: str) -> dict:
    """Verify, then decrypt the copy at ``path`` into ``out``. Returns its
    header (stamp, release)."""
    info = verify_signature(path, production_key)
    box_x, _ = box_keys(seed)
    box_pub = _raw_public(box_x.public_key())
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        head, _, eph_pub, prefix = _read_head(f)
        try:
            shared = box_x.exchange(X25519PublicKey.from_public_bytes(eph_pub))
        except ValueError as exc:
            raise CopyError("The copy's key is unreadable.") from exc
        aead = AESGCM(_stream_key(shared, eph_pub, box_pub))
        end = size - SIG_BYTES
        counter = 0
        while True:
            if f.tell() + 4 > end:
                raise CopyError("The copy is cut off.")
            (clen,) = struct.unpack(">I", f.read(4))
            if clen > CHUNK + 16 or f.tell() + clen > end:
                raise CopyError("The copy is damaged.")
            ct = f.read(clen)
            last = f.tell() == end
            try:
                out.write(aead.decrypt(_nonce(prefix, counter, last), ct, head))
            except InvalidTag as exc:
                raise CopyError(
                    "The copy cannot be opened with this test box's key (it was made for "
                    "another key, or it is damaged)."
                ) from exc
            if last:
                break
            counter += 1
    return info


# --- The bucket ---------------------------------------------------------------------------


def _bucket() -> str:
    from core import offsite

    return offsite.bucket()


def _client():
    from core import offsite

    return offsite.test_copy_client()


def _code(exc) -> str:
    from core import offsite

    return offsite._code(exc)


def copy_name(stamp: str) -> str:
    if not STAMP_RE.fullmatch(stamp):
        raise CopyError("Bad copy stamp.")
    return f"{stamp}.hoacopy"


def push_copy(stamp: str, stream) -> None:
    """Upload a sealed copy under test-copies/, then keep only the newest
    COPIES_KEPT (a copy holds nothing readable without the test box's key)."""
    client = _client()
    try:
        client.upload_fileobj(stream, _bucket(), BUCKET_PREFIX + copy_name(stamp))
    except Exception as exc:
        raise CopyError(f"Upload failed: {_code(exc)}") from exc
    for old in list_copies()[:-COPIES_KEPT]:
        try:
            client.delete_object(Bucket=_bucket(), Key=BUCKET_PREFIX + old)
        except Exception as exc:  # an old copy left behind is harmless (sealed)
            logger.info("testcopy.old_copy_kept", extra={"code": _code(exc)})


def list_copies() -> list[str]:
    """Copy names in the bucket, oldest first."""
    client = _client()
    names = []
    try:
        for page in client.get_paginator("list_objects_v2").paginate(
            Bucket=_bucket(), Prefix=BUCKET_PREFIX
        ):
            for obj in page.get("Contents", []):
                name = obj["Key"][len(BUCKET_PREFIX) :]
                if COPY_NAME_RE.fullmatch(name):
                    names.append(name)
    except Exception as exc:
        raise CopyError(f"Listing failed: {_code(exc)}") from exc
    return sorted(names)


def fetch_copy(name: str, out) -> None:
    if not COPY_NAME_RE.fullmatch(name):
        raise CopyError("Bad copy name.")
    try:
        _client().download_fileobj(_bucket(), BUCKET_PREFIX + name, out)
    except Exception as exc:
        raise CopyError(f"Download failed: {_code(exc)}") from exc


# --- The heartbeat and the soak rule ------------------------------------------------------


def _canonical(data: dict) -> bytes:
    body = {k: data[k] for k in ("version", "since", "at")}
    return _HB_LABEL + json.dumps(body, sort_keys=True, separators=(",", ":")).encode()


def _canonical_clean(data: dict) -> bytes:
    body = {k: data[k] for k in ("version", "since", "at", "clean_since")}
    return _HB_LABEL + b"clean:" + json.dumps(body, sort_keys=True, separators=(",", ":")).encode()


@sensitive_variables("seed")
def make_heartbeat(seed: str, *, version: str, since, at, clean_since=None) -> bytes:
    _, ed = box_keys(seed)
    data = {"version": version, "since": since.isoformat(), "at": at.isoformat()}
    data["sig"] = _b64(ed.sign(_canonical(data)))
    if clean_since is not None:
        # Apart from the first signature, which an earlier production checks too.
        data["clean_since"] = clean_since.isoformat()
        data["clean_sig"] = _b64(ed.sign(_canonical_clean(data)))
    return json.dumps(data, sort_keys=True).encode()


def read_heartbeat(raw: bytes, box_key: str, *, now=None) -> dict:
    """The heartbeat's version, since and at, and since when its own checks passed
    (None from a test box that doesn't say), if signed by the test box and fresh;
    CopyError otherwise."""
    _, ed_pub = parse_box_public(box_key)
    try:
        data = json.loads(raw[:4096])
        sig = _unb64(str(data["sig"]))
        ed_pub.verify(sig, _canonical(data))
        version = str(data["version"])
        since = datetime.datetime.fromisoformat(data["since"])
        at = datetime.datetime.fromisoformat(data["at"])
        clean_since = None
        if "clean_since" in data:
            ed_pub.verify(_unb64(str(data["clean_sig"])), _canonical_clean(data))
            clean_since = datetime.datetime.fromisoformat(data["clean_since"])
    except InvalidSignature as exc:
        raise CopyError("The test box's heartbeat is not signed by its key.") from exc
    except (ValueError, KeyError, TypeError) as exc:
        raise CopyError("The test box's heartbeat is unreadable.") from exc
    now = now or timezone.now()
    if at > now + datetime.timedelta(minutes=10) or now - at > HEARTBEAT_MAX_AGE:
        raise CopyError("The test box has not reported for over two hours.")
    if since > at or (clean_since is not None and not since <= clean_since <= at):
        raise CopyError("The test box's heartbeat is unreadable.")
    return {"version": version, "since": since, "at": at, "clean_since": clean_since}


# What says that a release does not run well (core.health): a failing one starts the
# clean days again. Not the checks about how this box is set up.
TROUBLE_CHECKS = frozenset({"database", "worker", "storage", "errors", "jobs"})


HEARTBEAT_SILENCE = datetime.timedelta(hours=1)  # it reports every 15 minutes


def _in_trouble() -> bool:
    from core import health

    for key, _label, check in health.CHECKS:
        if key not in TROUBLE_CHECKS:
            continue
        try:
            result = check()
        except Exception:  # a broken check is itself a failure
            return True
        if result is not None and not result[0]:
            return True
    return False


def write_heartbeat(now=None) -> bool:
    """The test box's worker, every 15 minutes: the running release and since
    when, signed, in the bucket. False when this is not a set-up test box."""
    from core import environment
    from core.models import TestCopyState

    if not environment.is_test() or not settings.TEST_COPY_SEED or not _bucket():
        return False
    now = now or timezone.now()
    state = TestCopyState.get()
    if state.heartbeat_version != settings.APP_RELEASE or state.heartbeat_since is None:
        state.heartbeat_version = settings.APP_RELEASE
        state.heartbeat_since = now
    # A silence is trouble too: the worker, which reports, or the whole box was down.
    silent = state.heartbeat_at is not None and now - state.heartbeat_at > HEARTBEAT_SILENCE
    if silent or _in_trouble():
        state.heartbeat_trouble_at = now
        # Kept before the upload, which can fail for the same reason.
        state.save(update_fields=["heartbeat_version", "heartbeat_since", "heartbeat_trouble_at"])
    body = make_heartbeat(
        settings.TEST_COPY_SEED,
        version=state.heartbeat_version,
        since=state.heartbeat_since,
        at=now,
        clean_since=max(state.heartbeat_since, state.heartbeat_trouble_at or state.heartbeat_since),
    )
    try:
        _client().put_object(Bucket=_bucket(), Key=BUCKET_PREFIX + HEARTBEAT_NAME, Body=body)
    except Exception as exc:
        raise CopyError(f"Heartbeat upload failed: {_code(exc)}") from exc
    state.heartbeat_at = now
    state.save(
        update_fields=[
            "heartbeat_version",
            "heartbeat_since",
            "heartbeat_trouble_at",
            "heartbeat_at",
        ]
    )
    return True


HEARTBEAT_MAX_BYTES = 4096


class _Small(io.BytesIO):
    """Refuses more than a heartbeat holds: the test box writes the object."""

    def write(self, data):
        if self.tell() + len(data) > HEARTBEAT_MAX_BYTES:
            raise ValueError("too large for a heartbeat")
        return super().write(data)


def fetch_heartbeat() -> bytes:
    buf = _Small()
    try:
        _client().download_fileobj(_bucket(), BUCKET_PREFIX + HEARTBEAT_NAME, buf)
    except Exception as exc:
        raise CopyError(f"The test box's heartbeat could not be read ({_code(exc)}).") from exc
    return buf.getvalue()


def keep_heartbeat() -> bool:
    """Production's worker, every 15 minutes while the soak rule is on: the
    test box's heartbeat (or releases may install at night, D-AUTO-RELEASE), kept in
    the database for the web server (which holds
    no key to the bucket). It is checked where it is used: the signature and
    the time are inside it. A failed read keeps the last one, which then ages."""
    from core import environment, overnight
    from core.models import TestCopyState

    if (
        environment.is_test()
        or not (soak_hours() or overnight.approval())
        or not _bucket()
        or not configured_box_key()
    ):
        return False
    raw = fetch_heartbeat()
    TestCopyState.objects.filter(pk=1).update(box_heartbeat=raw.decode("ascii", "ignore"))
    return True


def kept_heartbeat() -> bytes:
    from core.models import TestCopyState

    kept = TestCopyState.objects.filter(pk=1).values_list("box_heartbeat", flat=True).first()
    if not kept:
        raise CopyError(
            "The test box's report has not been read yet: the server reads it every 15 minutes."
        )
    return kept.encode()


def publish_keys_and_heartbeat(now=None) -> dict:
    """The worker's periodic step: the public halves of this box's keys into
    TestCopyState (for the Test box page), and the test box's heartbeat."""
    from core import environment
    from core.models import TestCopyState

    now = now or timezone.now()
    state = TestCopyState.get()
    fields = ["keys_seen_at"]
    state.keys_seen_at = now
    if environment.is_test() and settings.TEST_COPY_SEED:
        state.box_public_key = box_public(settings.TEST_COPY_SEED)
        fields.append("box_public_key")
    if not environment.is_test() and settings.MASKCOPY_SIGNING_SEED:
        state.production_public_key = production_public(settings.MASKCOPY_SIGNING_SEED)
        fields.append("production_public_key")
    state.save(update_fields=fields)
    try:
        beat = write_heartbeat(now)
    except CopyError:
        beat = False
    try:
        read = keep_heartbeat()
    except CopyError:
        read = False
    return {"keys": len(fields) - 1, "heartbeat": beat, "read": read}


def soak_hours() -> int:
    from community.rules import rule

    try:
        return max(0, int(rule("releases.require_test_soak_hours") or 0))
    except (TypeError, ValueError):
        return 0


def connected() -> bool:
    """Whether production reads the test box's report."""
    return bool(_bucket() and configured_box_key())


def clean_refusal(version: str, days: int, *, now=None) -> tuple[str, str]:
    """(code, words) of why ``version`` has not proved itself on the test box for
    ``days`` days yet, or ("", "") (D-AUTO-RELEASE): "report" when the report can't be read
    now, "test" for what it says. Unlike ``soak_refusal`` anything not known refuses."""
    if not connected():
        return "report", "the test site's report is not connected"
    now = now or timezone.now()
    try:
        beat = read_heartbeat(kept_heartbeat(), configured_box_key(), now=now)
    except CopyError as exc:
        return "report", f"the test site's report can't be used: {str(exc).rstrip('.')}"
    if beat["version"] != version:
        return "test", f"the test site runs {beat['version'][:20]}, not {version[:20]}"
    if beat["clean_since"] is None:
        return "test", "the test site doesn't report yet whether its own checks pass"
    ran = (now - beat["clean_since"]).days
    if ran < days:
        return (
            "test",
            f"it has run without a problem on the test site for {ran} of "
            f"{days} day{'' if days == 1 else 's'}",
        )
    # The rule for every install (D132), which the server checks too.
    if soak_refusal(version, now=now):
        return "test", "it has not run on the test site for the hours Server warnings asks"
    return "", ""


def soak_refusal(version: str, *, now=None, heartbeat: bytes | None = None) -> str:
    """Why production must not install ``version`` yet, or "" (D132): with
    ``releases.require_test_soak_hours`` above 0, the test box must have
    reported running exactly this release for that long. Off (always "")
    while the rule is 0, or no test box key or bucket is configured."""
    hours = soak_hours()
    if hours <= 0 or not _bucket():
        return ""
    box_key = configured_box_key()
    if not box_key:
        return ""
    if not version:
        return "Not installed: the release on offer is not known yet (Check now first)."
    now = now or timezone.now()
    try:
        raw = heartbeat if heartbeat is not None else kept_heartbeat()
        beat = read_heartbeat(raw, box_key, now=now)
    except CopyError as exc:
        return f"Not installed: releases go to the test box first ({hours} hours). {exc}"
    if beat["version"] != version:
        return (
            f"Not installed: the test box runs {beat['version'][:20]}, not {version[:20]}. "
            f"Install {version[:20]} on the test box first; it must run there for {hours} hours."
        )
    ran = now - beat["since"]
    if ran < datetime.timedelta(hours=hours):
        left = datetime.timedelta(hours=hours) - ran
        left_hours = max(1, -(-int(left.total_seconds()) // 3600))
        return (
            f"Not installed yet: {version[:20]} has run on the test box for "
            f"{int(ran.total_seconds() // 3600)} of the {hours} hours required "
            f"(about {left_hours} more)."
        )
    return ""
