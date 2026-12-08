"""Mutants for the persona suite's mutation check (``mutate.py``).

A mutant is a small, deliberate fault put into the running portal for one
pytest run, from the environment variable ``PERSONA_MUTANT`` (JSON), applied
by a session fixture in ``conftest.py`` before any scenario runs. A good
scenario goes red under the mutant of the rule it checks ("killed"); one
that stays green ("survived") shows a scenario that does not really check
that rule. Never set outside ``mutate.py``: the product is unchanged on disk.

Kinds:

* ``grant``: ``{"kind": "grant", "action": A, "persona": K}``: persona K is
  allowed action A (``core.policy._check``), whatever its roles.
* ``revoke``: the same, refused.
* ``no_audit``: ``record_event`` records nothing (every module's copy).
* ``no_mail``: no email is sent (``EmailMessage.send`` returns 0).
* ``no_own_matter``: own-matter refusals (D65) never refuse
  (``core.conflicts.own_matter`` is False, ``refuse`` and ``audit_refusal``
  do nothing).
* ``no_scoping``: scoped querysets ignore scope for anyone with a role
  (``ScopedQuerySet.for_user`` returns everything).
"""

from __future__ import annotations

import json
import os
import sys

ENV = "PERSONA_MUTANT"
SIDE_EFFECTS = ("no_audit", "no_mail", "no_own_matter", "no_scoping")


def current() -> dict | None:
    value = os.environ.get(ENV, "").strip()
    return json.loads(value) if value else None


def _replace_everywhere(original, replacement) -> int:
    """Every module attribute bound to ``original`` (``from x import f``
    copies) now points to ``replacement``. Returns how many."""
    count = 0
    for module in list(sys.modules.values()):
        try:
            names = [n for n, v in vars(module).items() if v is original]
        except TypeError:
            continue
        for name in names:
            setattr(module, name, replacement)
            count += 1
    return count


def apply(spec: dict) -> str:
    """Put the mutant in; returns a one-line description."""
    kind = spec["kind"]
    if kind in ("grant", "revoke"):
        from core import policy
        from regression.scenarios.personas import email_of

        original = policy._check
        email = email_of(spec["persona"]).lower()
        action = spec["action"]
        allowed = kind == "grant"

        def mutated(user, act, on=None, **kwargs):
            if act == action and (getattr(user, "email", "") or "").lower() == email:
                return allowed, "", False
            return original(user, act, on, **kwargs)

        policy._check = mutated
        return f"{kind} {action} to {spec['persona']}"
    if kind == "no_audit":
        from audit import services

        def silent(*args, **kwargs):
            return None

        n = _replace_everywhere(services.record_event, silent)
        return f"record_event does nothing ({n} bindings)"
    if kind == "no_mail":
        from django.core.mail.message import EmailMessage

        EmailMessage.send = lambda self, fail_silently=False: 0
        return "no email is sent"
    if kind == "no_own_matter":
        from core import conflicts

        _replace_everywhere(conflicts.own_matter, lambda *a, **k: False)
        _replace_everywhere(conflicts.refuse, lambda *a, **k: None)
        _replace_everywhere(conflicts.audit_refusal, lambda *a, **k: None)
        return "own-matter refusals never refuse"
    if kind == "no_scoping":
        from core import policy
        from core.scoping import ScopedQuerySet

        original = ScopedQuerySet.for_user

        def for_user(self, user):
            roles = policy.roles_for(user)
            if roles is policy.NO_ROLES or not roles.groups:
                return original(self, user)
            clone = self._clone()
            clone._scope_ok = True
            return clone

        ScopedQuerySet.for_user = for_user
        return "scoped querysets ignore scope"
    raise ValueError(f"unknown mutant kind {kind!r}")
