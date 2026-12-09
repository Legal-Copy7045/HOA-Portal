"""For tests written for the two-person path: put approval rules back to what
applied before the owner's starting values (owner 2026-12-08, D181 addendum).

The starting values themselves ("one board member" on many rows) are tested
in ``core/tests/test_approval_rules_start.py`` and the persona scenarios; a
module that checks the second person, the old notice or the old wait pins the
rows it walks to their earlier defaults with ``before_0870(monkeypatch, ...)``
(no database record: the level presets stay level-dependent as before).
"""

from __future__ import annotations

import dataclasses


def before_0870(monkeypatch, *keys: str) -> None:
    from core import approval_rules as ar

    for key in keys or [k for k, e in ar.REGISTRY.items() if e.started]:
        e = ar.REGISTRY[key]
        monkeypatch.setitem(
            ar.REGISTRY,
            key,
            dataclasses.replace(e, defaults=e.before, started=(), notice_from_start=False),
        )
    ar.forget()
