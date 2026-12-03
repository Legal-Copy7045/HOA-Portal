"""Demo datasets for ``manage.py seed_demo --dataset NAME`` (decision D53).

Everything here is invented. People are named "... (demo)" (the marker
``demo_make_me_owner`` and ``keep_logins`` rely on) and their addresses use
the reserved example.com domain, which can never deliver.

Adding a dataset: write a module in this package with a ``seed()`` function
returning a :class:`SeedResult`, and add a :class:`Dataset` line to
``DATASETS``. Names are lower-case letters and ``_`` only: the VM agent passes
the name to ``seed_demo`` on a command line (after checking it against this
registry) when a sysadmin reseeds the POC from Settings -> Demo data.
"""

from __future__ import annotations

import contextlib
import importlib
import re
from contextvars import ContextVar
from dataclasses import dataclass, field

DEMO_SUFFIX = "(demo)"
# Reserved for documentation (RFC 2606): never a real mailbox.
DEMO_EMAIL_DOMAINS = ("example.com", "example.org", "example.net")
NAME_PATTERN = re.compile(r"^[a-z_]{1,40}$")


class DemoError(Exception):
    """A demo-data step refused (shown to the person as is)."""


@dataclass(frozen=True)
class Dataset:
    name: str
    label: str
    description: str
    module: str  # dotted path of the module with seed()
    # False for a dataset without homes (blank): the reseed cannot make the
    # requester a board member and home owner there.
    has_homes: bool = True


@dataclass
class SeedResult:
    summary: str
    # (email, who) of the seeded logins and of the people worth inviting first.
    logins: list[tuple[str, str]] = field(default_factory=list)
    invite_first: list[tuple[str, str]] = field(default_factory=list)


DATASETS = [
    Dataset(
        "oak_creek",
        "Oak Creek Farms (full demo)",
        "Everything filled in: 44 homes with three years of history: owners, a board of "
        "five, ARC reviewers, "
        "dues and payments, ARC requests, violations, meetings, votes, surveys, vendors, "
        "invoices, documents and more.",
        "community.demo.oak_creek",
    ),
    Dataset(
        "fresh_start",
        "Fresh start (just handed over)",
        "Not empty: 44 homes with their owners, a declarant-appointed board of three, a "
        "sysadmin and a placeholder Declaration, as when the declarant has just handed "
        "over. No history, settings left at their defaults, no invitations sent yet.",
        "community.demo.fresh_start",
    ),
    Dataset(
        "blank",
        "Blank (empty portal)",
        "Nothing at all: no homes, no owners, no board, no documents, no history; only the "
        "real logins this portal keeps (yours and the other non-demo logins). Settings at "
        "their defaults, to start with the setup wizard and the register import (check the "
        "box to get a board seat for them).",
        "community.demo.blank",
        has_homes=False,
    ),
]
DEFAULT = "oak_creek"
BY_NAME = {d.name: d for d in DATASETS}


def names() -> list[str]:
    return [d.name for d in DATASETS]


def get(name: str) -> Dataset:
    """The dataset called ``name``; KeyError for anything not in the registry."""
    if not isinstance(name, str) or not NAME_PATTERN.match(name):
        raise KeyError(name)
    return BY_NAME[name]


def seed(name: str) -> SeedResult:
    return importlib.import_module(get(name).module).seed()


# --- Settings: the dataset fills only what is unset (D-RESEED) ---------------------------
# A reseed keeps the association's configuration (core.keep_config) and imports
# it before the dataset is seeded; the board's values win over the dataset's.

_kept_config: ContextVar[bool] = ContextVar("demo_kept_config", default=False)


@contextlib.contextmanager
def kept_config():
    """Within the block (seed_demo --kept-config, run by a reseed) the dataset
    leaves the security level and initial setup mode as they were kept."""
    token = _kept_config.set(True)
    try:
        yield
    finally:
        _kept_config.reset(token)


def config_kept() -> bool:
    return _kept_config.get()


def fill_rule(key: str, value: str, citation: str) -> bool:
    """Set a governing rule for the demo unless it already has a value (the
    board's configured value and citation win). True when it was set."""
    from community import services
    from community.models import GoverningRule
    from core.policy import SYSTEM

    if GoverningRule.objects.filter(key=key).exclude(value="").exists():
        return False
    services.set_rule(key=key, value=value, citation=citation, actor=SYSTEM)
    return True


def default_feature(key: str) -> bool:
    """Switch an optional feature on for the demo unless the board already
    chose (a FeatureSetting row exists, on or off). True when it was set."""
    from core import features
    from core.models import FeatureSetting
    from core.policy import SYSTEM

    if FeatureSetting.objects.filter(key=key).exists():
        return False
    features.set_feature(key, True, actor=SYSTEM)
    return True


def unset_fields(obj, values: dict) -> dict:
    """The part of ``values`` whose field on ``obj`` is still unset (blank,
    None or the field's default): what a dataset may fill in."""
    out = {}
    for name, value in values.items():
        current = getattr(obj, name)
        field = obj._meta.get_field(name)
        default = field.get_default() if field.has_default() else None
        if current in ("", None) or current == default:
            out[name] = value
    return out


# The standard HOA accounts a dataset without books starts from when the chart
# is empty (no chart kept by a reseed): the books' defaults plus a bank
# account for each fund and a reserve expense account (D-RESEED).
DEFAULT_FUND_ACCOUNTS = (
    ("1005 Operating bank account", "asset", "operating"),
    ("1010 Reserve bank account", "asset", "reserve"),
    ("7000 Reserve expenditures", "expense", "reserve"),
)


def default_chart() -> bool:
    """Give an empty chart of accounts the standard one (operating and
    reserve funds). A kept or existing chart is left alone. True when made."""
    from ledger import chart
    from ledger.models_chart import ChartAccount

    if ChartAccount.objects.exists():
        return False
    chart.sync()
    for label, kind, fund in DEFAULT_FUND_ACCOUNTS:
        account = chart.claim(label, kind=kind)
        if account.fund != fund:
            ChartAccount.objects.filter(pk=account.pk).update(fund=fund)
    return True


def is_demo_person(person) -> bool:
    return bool(person) and person.display_name.endswith(DEMO_SUFFIX)


def is_demo_email(email: str) -> bool:
    domain = (email or "").rpartition("@")[2].lower()
    return domain in DEMO_EMAIL_DOMAINS


# --- Fictional names and addresses, shared by every dataset ----------------------------

FIRST = [
    "Avery",
    "Blake",
    "Casey",
    "Dana",
    "Emery",
    "Finley",
    "Gray",
    "Harper",
    "Indy",
    "Jordan",
    "Kai",
    "Logan",
    "Morgan",
    "Noel",
    "Oakley",
    "Parker",
    "Quinn",
    "Reese",
    "Sage",
    "Taylor",
    "Uma",
    "Val",
    "Wren",
    "Yael",
    "Zion",
]
LAST = [
    "Applewood",
    "Birchfield",
    "Cobblestone",
    "Dovetail",
    "Elmsworth",
    "Foxglove",
    "Gristmill",
    "Hollyhock",
    "Ironwood",
    "Juniper",
    "Kestrel",
    "Larkspur",
]


def demo_name(i: int) -> str:
    return f"{FIRST[i % len(FIRST)]} {LAST[(i * 7) % len(LAST)]} {DEMO_SUFFIX}"


def address(number: int, streets: tuple[str, str]) -> str:
    """Two fictional roads of 22 homes each (lots 1-22 even, 23-44 odd)."""
    if number <= 22:
        return f"{100 + (number - 1) * 2} {streets[0]}"
    return f"{151 + (number - 23) * 2} {streets[1]}"


def set_plan_neighbors(lots: dict, *, actor) -> None:
    """Next-door homes from the (fictional) development plan: each home's left
    and right neighbors are the houses two numbers down and up on the same
    road (120 has 118 and 122), so lot n-1 and n+1 within one road (see
    ``address``); the ends of each road have only the one."""
    from arc import signoffs

    for number, lot in lots.items():
        same_road = range(1, 23) if number <= 22 else range(23, 45)
        signoffs.set_neighbors(
            lot,
            left=lots.get(number - 1) if number - 1 in same_road else None,
            right=lots.get(number + 1) if number + 1 in same_road else None,
            actor=actor,
        )
