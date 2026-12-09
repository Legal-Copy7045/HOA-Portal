"""Settings variants: the states of a setting, rule or feature that change
what a function does, set through the portal's own services.

A function declares the settings that change its behavior in
``matrix.VARIANTS`` (axes crossed within a group). A scenario walks them with

    @pytest.mark.scenario("statements.send", persona="paper_no_login")
    @variants.cases("statements.send")
    def test_x(world, effects, variant): ...

``cases`` parametrizes the ``variant`` fixture (conftest) over every
combination, or the ones ``where`` keeps, and registers what it covers; the
guard (test_variants_guard.py) fails when a declared combination has no
scenario. The fixture applies each state through the real service, as a
board member would (audited), checks the state took, and the savepoint
rollback plus a cache clear resets it after the test.

Setting names:

- ``rule:<key>``: a governing rule (``community.services.set_rule``);
  values are the rule's choices, or the ones the axis lists.
- ``feature:<key>``: a feature switch (``core.features.set_feature``), off/on; a
  security feature (``features.SECURITY_FEATURES``) is switched with the president's
  own signed-in session, whose second factor is fresh, as its page asks.
  ``feature:online_payments`` on also configures a test Stripe provider in
  the server's settings (a fake restricted test key), so online payments are
  really usable (``payments.services.online_payments_enabled``).
- ``delivery``: the persona's one delivery choice (D183), email/paper
  (``community.services.record_notice_choice``).
- ``mail_hold``: not_production / held / open (D173: production stage; open
  is the president's Open mail review, D178: a fresh check, Send none and
  confirm, on the pages, see :func:`open_mail`).
- ``security_level``: high/medium/low (``core.security_level.set_initial``,
  the trusted seeding service; audited).
- ``setup_mode``: off/on (``core.setup_mode.start``).
- ``approval:<row key>.<setting>``: one setting of an approval rule (D181,
  ``core.approval_rules``; e.g. ``approval:accounts.recovery_shorten.approvers``
  one/other/two, ``...wait_hours`` a number of hours, ``...fresh`` off/on),
  recorded through the registry as trusted set-up (``approval_rules._record``,
  audited ``approval_rules.changed``) so a loosening needs no waiting
  proposal; read back with ``approval_rules.value``.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field

# --- Settings ----------------------------------------------------------------------------------

SPECIAL = {
    "delivery": ("email", "paper"),
    "mail_hold": ("not_production", "held", "open"),
    "security_level": ("high", "medium", "low"),
    "setup_mode": ("off", "on"),
}
ON_OFF = ("off", "on")
# A fake restricted Stripe test key: the provider is "set up" for the server
# without a real key (built so no scanner mistakes it for one).
FAKE_TEST_KEY = "rk_" + "test_" + "PERSONA" + "0" * 17  # nosec B105 - not a key


def kind(name: str) -> str:
    if name.startswith("rule:"):
        return "rule"
    if name.startswith("approval:"):
        return "approval"
    if name.startswith("feature:"):
        return "feature"
    if name in SPECIAL:
        return name
    raise KeyError(f"unknown setting {name!r}")


def short(name: str) -> str:
    """The name in a test id: ``payments.accept_checks``, ``online_payments``."""
    return name.split(":", 1)[-1]


def approval_parts(name: str) -> tuple[str, str]:
    """``approval:books.reopen.wait_hours`` -> ("books.reopen", "wait_hours")."""
    key, _, setting = short(name).rpartition(".")
    return key, setting


def approval_value(name: str, value: str):
    """A variant's text value as the registry stores it."""
    from core import approval_rules as ar

    key, setting = approval_parts(name)
    if setting in (ar.FALLBACK_SETUP, ar.FALLBACK_SOLE, ar.FRESH):
        return value == "on"
    return ar.clean(key, setting, value)


def values_of(name: str) -> tuple[str, ...]:
    """Every value a setting has (needs Django for rules)."""
    k = kind(name)
    if k == "feature":
        return ON_OFF
    if k == "approval":
        from core import approval_rules as ar

        key, setting = approval_parts(name)
        if setting in (ar.APPROVERS, ar.APPROVERS_OVER):
            return tuple(ar.REGISTRY[key].allowed)
        if setting in (ar.FALLBACK_SETUP, ar.FALLBACK_SOLE, ar.FRESH):
            return ON_OFF
        raise ValueError(f"{name}: list the values to walk (hours or days)")
    if k in SPECIAL:
        return SPECIAL[k]
    from community.rules import BOOL, REGISTRY

    spec = REGISTRY[short(name)]
    if getattr(spec, "choices", None):
        return tuple(str(c[0]) for c in spec.choices)
    if spec.kind == BOOL:
        return ("false", "true")
    raise ValueError(f"{name}: list the values to walk (a number or text rule)")


def check_value(name: str, value: str) -> str | None:
    """Why ``value`` is not a value of ``name``, or None."""
    k = kind(name)
    if k == "rule":
        from community.rules import REGISTRY, validate_value

        if short(name) not in REGISTRY:
            return f"{name}: no such rule"
        try:
            validate_value(short(name), value)
        except ValueError as exc:
            return f"{name}={value}: {exc}"
        return None
    if k == "feature":
        from core import features

        if short(name) not in features.BY_KEY:
            return f"{name}: no such feature"
    if k == "approval":
        from core import approval_rules as ar

        key, setting = approval_parts(name)
        if key not in ar.REGISTRY or setting not in ar.REGISTRY[key].settings:
            return f"{name}: no such approval rule setting"
        try:
            approval_value(name, value)
        except ar.ApprovalRuleError as exc:
            return f"{name}={value}: {exc}"
        return None
    allowed = values_of(name)
    return None if value in allowed else f"{name}={value}: not one of {allowed}"


# --- Combinations --------------------------------------------------------------------------------


def ident(state: dict[str, str]) -> str:
    return "+".join(f"{short(k)}={v}" for k, v in state.items())


def combinations(function: str, group: int | None = None) -> list[dict[str, str]]:
    """Every declared combination of ``function`` (one group, or all)."""
    from regression.scenarios.matrix import VARIANTS

    groups = VARIANTS.get(function, ())
    if group is not None:
        groups = (groups[group],)
    out: list[dict[str, str]] = []
    for axes in groups:
        names = [a.setting for a in axes]
        pools = [a.values or values_of(a.setting) for a in axes]
        for combo in itertools.product(*pools):
            state = dict(zip(names, combo, strict=True))
            if state not in out:
                out.append(state)
    return out


@dataclass
class Variant:
    """One state of a function's settings; ``variant["feature:autopay"]`` or
    ``variant.on("feature:autopay")``."""

    function: str
    state: dict[str, str]
    target: str | None = None  # the persona whose delivery choice is set
    applied: list[str] = field(default_factory=list)

    def __getitem__(self, name: str) -> str:
        return self.state[name]

    def get(self, name: str, default: str | None = None) -> str | None:
        return self.state.get(name, default)

    def on(self, name: str) -> bool:
        return self.state.get(name) in ("on", "true", "yes")

    def __str__(self) -> str:
        return ident(self.state)


# What scenarios cover: (function, ident, "module::test").
REGISTERED: list[tuple[str, str, str]] = []


def cases(function: str, *, group: int | None = None, where: dict | None = None, target=None):
    """Parametrize ``variant`` over ``function``'s declared combinations.
    ``where`` keeps only combinations whose setting is one of the values given
    (e.g. ``{"feature:online_payments": ("on",)}``); ``target`` is the persona
    whose own delivery choice ``delivery`` sets (else the scenario's)."""
    import pytest

    states = combinations(function, group)
    if where:
        states = [
            s for s in states if all(s.get(k) in tuple(v) for k, v in where.items() if k in s)
        ]
    if not states:
        raise ValueError(f"{function}: no declared combination matches {where}")

    def deco(fn):
        for s in states:
            REGISTERED.append((function, ident(s), f"{fn.__module__}::{fn.__name__}"))
        params = [pytest.param(Variant(function, dict(s), target), id=ident(s)) for s in states]
        return pytest.mark.parametrize("variant", params, indirect=True)(fn)

    return deco


# --- Applying a state ---------------------------------------------------------------------------


def _forget():
    from django.core.cache import cache

    from core import request_cache

    cache.clear()
    request_cache.forget("")


def open_mail(client, choice: str = "none", selected=()):
    """Open mail to the community as a board member does (D178): the review
    page (which asks for a fresh check; the persona's sign-in is one), the
    choice, then the confirmation, posting back the messages the review
    showed. Returns the confirmation's response."""
    import re

    from django.urls import reverse

    page = client.get(reverse("mail_hold_open"))
    assert page.status_code == 200, f"the review page answered {page.status_code}"
    found = re.search(r'name="shown" value="([0-9,]*)"', page.content.decode())
    assert found, "the review page posts back what it showed"
    data = {"choice": choice, "shown": found.group(1), "held": [str(i) for i in selected]}
    confirm = client.post(reverse("mail_hold_open"), data)
    assert confirm.status_code == 200, f"the confirmation answered {confirm.status_code}"
    done = client.post(reverse("mail_hold_open"), {**data, "step": "confirm"})
    assert done.status_code == 302 and done["Location"] == reverse("mail_hold"), done
    return done


def apply(variant: Variant, world, settings, persona: str | None = None, as_=None) -> None:
    """Set each setting of ``variant`` through its service, as the president
    (audited), and check it took. ``as_``: the scenario's signed-in clients,
    for a setting set on its page (mail_hold=open)."""
    actor = world.user("president")
    # Settings that need the server's configuration first.
    online = variant.get("feature:online_payments")
    if online == "on" or variant.get("feature:autopay") == "on":
        settings.PAYMENTS_PROVIDER = "stripe"
        settings.STRIPE_SECRET_KEY = FAKE_TEST_KEY
        settings.DEPLOYMENT_STAGE = "poc"
    for name, value in variant.state.items():
        k = kind(name)
        if k == "rule":
            from community import services

            waiting = services.set_rule(
                key=short(name),
                value=value,
                citation="Persona suite variant (fictional)",
                actor=actor,
            )
            from community.models import GoverningRule

            assert waiting is None or isinstance(waiting, GoverningRule), (
                f"{name}={value} went to a waiting proposal: walk it through its own scenario"
            )
        elif k == "feature":
            from core import features

            # A security feature (phone codes...) asks for a fresh second factor, as its
            # page does: the president's own signed-in session gives it (B087).
            request = None
            if short(name) in features.SECURITY_FEATURES:
                assert as_ is not None, f"{name} needs the president's signed-in session"
                from types import SimpleNamespace

                request = SimpleNamespace(
                    user=actor,
                    session=as_("president").session,
                    method="POST",
                    META={},
                    path="/",
                )
            features.set_feature(short(name), value == "on", actor=actor, request=request)
        elif k == "delivery":
            from community import services

            who = variant.target or persona
            assert who and who != "*", "delivery needs a persona (target= or the scenario's)"
            services.record_notice_choice(user=world.user(who), consent=value == "email")
        elif k == "mail_hold":
            if value != "not_production":
                settings.DEPLOYMENT_STAGE = "production"
                settings.ENVIRONMENT = "production"
                settings.SEED_DEMO_ALLOWED = False
                settings.EMAIL_REDIRECT_ALL_TO = ""
                settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
            if value == "open":
                assert as_ is not None, "mail_hold=open is set on its page"
                _forget()
                open_mail(as_("president"))
        elif k == "security_level":
            from core import security_level

            _forget()
            if security_level.current() != value:
                security_level.set_initial(value)
        elif k == "setup_mode":
            from core import setup_mode

            if value == "on":
                _forget()
                assert setup_mode.start(reason="persona suite variant"), "setup mode was used"
        elif k == "approval":
            from core import approval_rules as ar

            _forget()
            key, setting = approval_parts(name)
            want = approval_value(name, value)
            if not ar.same(key, setting, want):
                ar._record(key, setting, want, actor=None, how="persona")
        variant.applied.append(name)
    _forget()
    assert_took(variant, world, persona)


def assert_took(variant: Variant, world, persona: str | None = None) -> None:
    """Read each state back through the portal's own readers."""
    for name, value in variant.state.items():
        k = kind(name)
        if k == "rule":
            from community.rules import REGISTRY, rule, validate_value

            want = validate_value(short(name), value)
            got = rule(short(name))
            from community.rules import _parse

            assert got == _parse(REGISTRY[short(name)], want), f"{name}: {got!r} not {value!r}"
        elif k == "feature":
            from core import features

            assert features.enabled(short(name)) is (value == "on"), name
            if short(name) == "online_payments":
                from payments.services import online_payments_enabled

                assert online_payments_enabled() is (value == "on"), "online payments not usable"
        elif k == "delivery":
            from core.scoping import system_access

            who = variant.target or persona
            from community.models import ContactProfile

            with system_access("persona variant"):
                profile = ContactProfile.objects.get(person=world.user(who).person)
            assert bool(profile.electronic_notice_consent) is (value == "email"), f"{who}"
        elif k == "mail_hold":
            from comms import mailhold

            assert mailhold.active() is (value == "held"), f"mail hold {value}"
        elif k == "security_level":
            from core import security_level

            assert security_level.current() == value
        elif k == "setup_mode":
            from core import setup_mode

            assert setup_mode.on() is (value == "on")
        elif k == "approval":
            from core import approval_rules as ar

            key, setting = approval_parts(name)
            assert ar.value(key, setting) == approval_value(name, value), f"{name}"


def reset() -> None:
    """After the test: the savepoint rolls the rows back; the caches go."""
    _forget()
