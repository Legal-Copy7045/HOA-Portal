"""Rotating CREDENTIALS_KEK (decision D136).

Run by the server agent through ``manage.py rotate_credentials_kek``
(infra/poc/server-secrets.sh rotate-kek): the agent makes the new key on the
server and passes it to the command through the container's environment
(``NEW_CREDENTIALS_KEK``), never a command line; the browser never sees it.

1. ``check``: every value a change in use (or still waiting) holds opens
   under the current key; otherwise nothing is done (a value nobody can
   open would be lost for good).
2. ``reseal``: in ONE transaction, every saved value that opens is sealed
   again under the new key as a ``CredentialReseal`` row (the value rows are
   append-only and stay as they were), and each new copy is opened again
   with the new key and compared. Any failure rolls the whole transaction
   back: the old key and every value stay exactly as before.
3. The agent puts the new key in ``.env`` and restarts web and worker;
   ``verify`` (with the new key now in the settings) opens every value in
   use again. If that fails the agent puts the old key back.

Since D-KEYS the root key is in the worker only, so the agent runs these in
the worker, and a rotation also makes a new web key (``CREDENTIALS_WEB_KEK``,
passed as ``NEW_CREDENTIALS_WEB_KEK``): each web-readable value gets a copy
under it in the same transaction, and the new root key's public key goes to
``.env`` for web (``credentials_public_key --new``).

``rewrap`` (the server's one-shot ``keys-rewrap`` before web starts, and the
worker every 10 minutes) gives every web-readable value a copy under the web
key in use: the migration of values saved before D-KEYS (sealed under the
root key alone), and what restores, the test box's kept keys or a new web key
need. Worker-only values never get one.

Counts only are printed; never a name's value.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from django.conf import settings
from django.db import transaction
from django.views.decorators.debug import sensitive_variables

from core import credentials


class RotationError(Exception):
    pass


@dataclass
class Report:
    total: int = 0
    opened: int = 0
    resealed: int = 0
    unreadable_needed: list = field(default_factory=list)  # value ids
    unreadable_old: int = 0

    def line(self) -> str:
        return (
            f"{self.total} saved values: {self.opened} open, {self.resealed} sealed again, "
            f"{len(self.unreadable_needed)} needed ones unreadable, "
            f"{self.unreadable_old} old ones unreadable (already lost, left as they are)."
        )


def _needed_change_ids() -> set[int]:
    """The changes whose values are in use or still waiting: never one a later change
    replaced, so entering an unreadable key again is enough (CodeRabbit sweep
    signin-security F022)."""
    credentials.forget()
    st = credentials.state()
    in_use = {cur.change.pk for cur in st.values.values() if cur.change is not None}
    waiting = {cs.change.pk for cs in st.changes if cs.state in credentials.OPEN_STATES}
    return in_use | waiting


HELD_WORDS = (
    "{n} message(s) kept by the message hold are sealed with the current key and could not be "
    "sent or shown after it is replaced. Release or discard them on the message hold page first."
)


def held_messages() -> int:
    """Kept messages of the message hold still waiting for the board (F023): sealed with
    the same keys, in rows this command does not seal again."""
    from comms.models import HeldPayload

    return HeldPayload.objects.unscoped("key rotation: messages kept").filter(kept=True).count()


def _unopenable_held() -> int:
    """Messages held between the count above and the restart, sealed with the
    key being retired. Worker only: web can't open them."""
    from comms.mailhold_release import open_body
    from comms.models import HeldPayload

    if not credentials.kek_configured():
        return 0
    lost = 0
    for payload in HeldPayload.objects.unscoped("key rotation: messages kept").filter(kept=True):
        try:
            open_body(payload)
        except Exception:  # sealed with another key, or damaged: either way unreadable
            lost += 1
    return lost


def _values():
    from core.models import CredentialValue

    return list(CredentialValue.objects.filter(cleared=False).order_by("id"))


@sensitive_variables("kek")
def check(kek: str | None = None) -> Report:
    """Every value opens under the root key (``kek``, else the one in use):
    the web copies do not count, they do not survive a lost root key."""
    needed = _needed_change_ids()
    reseals = credentials._reseals()
    report = Report()
    for v in _values():
        report.total += 1
        try:
            credentials.open_value(v, reseals.get(v.pk, []), kek=kek, web=False)
        except credentials.Unreadable:
            if v.change_id in needed:
                report.unreadable_needed.append(v.pk)
            else:
                report.unreadable_old += 1
            continue
        report.opened += 1
    return report


@sensitive_variables("new_kek", "new_web_kek", "plain", "blob")
def reseal(new_kek: str, *, new_web_kek: str = "", fail_after: int | None = None) -> Report:
    """Seal every value again under ``new_kek`` in one transaction (see the
    module docstring), and each web-readable one under ``new_web_kek`` too
    when given. ``fail_after``: tests only, raise after that many."""
    if len(new_kek or "") < credentials.MIN_KEK_LENGTH:
        raise RotationError("The new key is too short.")
    if new_kek == (settings.CREDENTIALS_KEK or ""):
        raise RotationError("The new key is the key in use.")
    if new_web_kek and len(new_web_kek) < credentials.MIN_WEB_KEK_LENGTH:
        raise RotationError("The new web key is too short.")
    if new_web_kek and new_web_kek in (new_kek, settings.CREDENTIALS_WEB_KEK or ""):
        raise RotationError("The new web key must be a key of its own.")
    held = held_messages()
    if held:
        raise RotationError(HELD_WORDS.format(n=held))
    credentials.mark_rotating(True)  # no key is saved until ``verify`` (or 15 minutes)
    try:
        return _reseal(new_kek, new_web_kek=new_web_kek, fail_after=fail_after)
    except BaseException:
        credentials.mark_rotating(False)
        raise


@sensitive_variables("new_kek", "new_web_kek", "plain", "blob")
def _reseal(new_kek: str, *, new_web_kek: str, fail_after: int | None) -> Report:
    from core import emergency_answers
    from core.models import CredentialReseal

    before = check()
    if before.unreadable_needed:
        raise RotationError(
            f"{len(before.unreadable_needed)} saved value(s) in use cannot be opened with the "
            "current key, so nothing was changed. Enter those keys again on Keys and "
            "connections first."
        )
    new_id = credentials.key_id(new_kek)
    new_web_id = credentials.web_key_id(new_web_kek) if new_web_kek else ""
    report = Report(total=before.total, unreadable_old=before.unreadable_old)
    with transaction.atomic():
        reseals = credentials._reseals()
        for v in _values():
            try:
                plain = credentials.open_value(v, reseals.get(v.pk, []))
            except credentials.Unreadable:
                continue
            report.opened += 1
            held = {r.key_id for r in reseals.get(v.pk, [])}
            if new_web_id and credentials.web_readable(v.name) and new_web_id not in held:
                web_blob = credentials.seal_web(plain, v.name, v.change_id, web_kek=new_web_kek)
                if credentials.unseal(web_blob, v.name, v.change_id, web_kek=new_web_kek) != plain:
                    raise RotationError("A value did not open again under the new web key.")
                CredentialReseal.objects.create(value=v, key_id=new_web_id, ciphertext=web_blob)
            if new_id in held:
                continue
            blob = credentials.seal(plain, v.name, v.change_id, kek=new_kek)
            if credentials.unseal(blob, v.name, v.change_id, kek=new_kek) != plain:
                raise RotationError("A value did not open again under the new key.")
            CredentialReseal.objects.create(value=v, key_id=new_id, ciphertext=blob)
            report.resealed += 1
            if fail_after is not None and report.resealed >= fail_after:
                raise RotationError("Stopped half-way (test).")
        emergency_answers.reseal(new_kek, new_web_kek)
        after = check(kek=new_kek)
        if after.unreadable_needed or after.opened < report.opened:
            raise RotationError("Not every value opens under the new key; nothing was changed.")
    credentials.forget()
    return report


def verify() -> Report:
    """With the new key in the settings: every value in use opens, and
    each web-readable one has its copy under the web key in use."""
    report = check()
    if report.unreadable_needed:
        raise RotationError(
            f"{len(report.unreadable_needed)} saved value(s) in use do not open with this key."
        )
    lost = _unopenable_held()
    if lost:
        raise RotationError(
            f"{lost} message(s) held while the key was being replaced do not open with this key. "
            "Decide what waits on the message hold, then replace the key again."
        )
    from core import emergency_answers

    left = emergency_answers.left_behind()
    if left:
        raise RotationError(
            f"{left} line(s) typed into the emergency sheet while the key was being replaced do "
            "not open with this key. Replace the key again."
        )
    wrapped = rewrap()
    if wrapped.unreadable_needed:
        raise RotationError(
            f"{wrapped.unreadable_needed} saved value(s) could not get their web copy."
        )
    credentials.mark_rotating(False)
    return report


# --- The web copies (D-KEYS) -------------------------------------------------------------


@dataclass
class WrapReport:
    total: int = 0
    wrapped: int = 0
    already: int = 0
    worker_only: int = 0
    unreadable: int = 0
    unreadable_needed: int = 0  # of those, the ones in use or waiting
    public_key_ok: bool | None = None

    def line(self) -> str:
        key = {
            True: "web's public key matches",
            False: "WARNING: CREDENTIALS_PUBLIC_KEY is not this root key's (Restart the "
            "portal writes it again); keys saved in web for the worker cannot be opened",
            None: "web's public key not checked",
        }[self.public_key_ok]
        return (
            f"{self.total} saved values: {self.wrapped} given a web copy, {self.already} had "
            f"one, {self.worker_only} worker only, {self.unreadable} unreadable; {key}."
        )


@sensitive_variables("plain", "blob")
def rewrap() -> WrapReport:
    """Give each web-readable saved value a copy under the web key in use
    (idempotent; each copy opened again and compared before it is kept).
    Worker only: it needs the root key to open values sealed for it."""
    from django.db import IntegrityError

    from core import emergency_answers
    from core.models import CredentialReseal

    if not credentials.kek_configured():
        raise RotationError("Only the background worker (CREDENTIALS_KEK) can do this.")
    if not credentials.web_kek_configured():
        raise RotationError("CREDENTIALS_WEB_KEK is not set on this server.")
    web_id = credentials.web_key_id()
    needed = _needed_change_ids()
    report = WrapReport(public_key_ok=credentials.public_key_matches())
    reseals = credentials._reseals()
    for v in _values():
        report.total += 1
        if not credentials.web_readable(v.name):
            report.worker_only += 1
            continue
        copies = reseals.get(v.pk, [])
        if any(r.key_id == web_id for r in copies):
            report.already += 1
            continue
        try:
            plain = credentials.open_value(v, copies, web=False)
        except credentials.Unreadable:
            report.unreadable += 1
            report.unreadable_needed += v.change_id in needed
            continue
        blob = credentials.seal_web(plain, v.name, v.change_id)
        if credentials.unseal(blob, v.name, v.change_id) != plain:
            report.unreadable += 1
            report.unreadable_needed += v.change_id in needed
            continue
        try:
            with transaction.atomic():
                CredentialReseal.objects.create(value=v, key_id=web_id, ciphertext=blob)
        except IntegrityError:  # made by the other runner just now
            report.already += 1
            continue
        report.wrapped += 1
    emergency_answers.rewrap()  # the emergency sheet's typed lines
    if report.wrapped:
        credentials.forget()
    return report
