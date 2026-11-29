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
    credentials.forget()
    st = credentials.state()
    return {
        cs.change.pk
        for cs in st.changes
        if cs.state in (credentials.ACTIVE, *credentials.OPEN_STATES)
    }


def _values():
    from core.models import CredentialValue

    return list(CredentialValue.objects.filter(cleared=False).order_by("id"))


@sensitive_variables("kek")
def check(kek: str | None = None) -> Report:
    needed = _needed_change_ids()
    reseals = credentials._reseals()
    report = Report()
    for v in _values():
        report.total += 1
        try:
            credentials.open_value(v, reseals.get(v.pk, []), kek=kek)
        except credentials.Unreadable:
            if v.change_id in needed:
                report.unreadable_needed.append(v.pk)
            else:
                report.unreadable_old += 1
            continue
        report.opened += 1
    return report


@sensitive_variables("new_kek", "plain", "blob")
def reseal(new_kek: str, *, fail_after: int | None = None) -> Report:
    """Seal every value again under ``new_kek`` in one transaction (see the
    module docstring). ``fail_after``: tests only, raise after that many."""
    from core.models import CredentialReseal

    if len(new_kek or "") < credentials.MIN_KEK_LENGTH:
        raise RotationError("The new key is too short.")
    if new_kek == (settings.CREDENTIALS_KEK or ""):
        raise RotationError("The new key is the key in use.")
    before = check()
    if before.unreadable_needed:
        raise RotationError(
            f"{len(before.unreadable_needed)} saved value(s) in use cannot be opened with the "
            "current key, so nothing was changed. Enter those keys again on Keys and "
            "connections first."
        )
    new_id = credentials.key_id(new_kek)
    report = Report(total=before.total, unreadable_old=before.unreadable_old)
    with transaction.atomic():
        reseals = credentials._reseals()
        for v in _values():
            try:
                plain = credentials.open_value(v, reseals.get(v.pk, []))
            except credentials.Unreadable:
                continue
            report.opened += 1
            if any(r.key_id == new_id for r in reseals.get(v.pk, [])):
                continue
            blob = credentials.seal(plain, v.name, v.change_id, kek=new_kek)
            if credentials.unseal(blob, v.name, v.change_id, kek=new_kek) != plain:
                raise RotationError("A value did not open again under the new key.")
            CredentialReseal.objects.create(value=v, key_id=new_id, ciphertext=blob)
            report.resealed += 1
            if fail_after is not None and report.resealed >= fail_after:
                raise RotationError("Stopped half-way (test).")
        after = check(kek=new_kek)
        if after.unreadable_needed or after.opened < report.opened:
            raise RotationError("Not every value opens under the new key; nothing was changed.")
    credentials.forget()
    return report


def verify() -> Report:
    """With the new key in the settings: every value in use opens."""
    report = check()
    if report.unreadable_needed:
        raise RotationError(
            f"{len(report.unreadable_needed)} saved value(s) in use do not open with this key."
        )
    return report
