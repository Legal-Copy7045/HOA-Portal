"""The suite in a shuffled order, reproducible from a printed seed (0.89.0,
First-pass quality 2, owner 2026-12-09).

    pytest --shuffle-seed 4711 [-n auto --dist worksteal] [--shard K/N]
    pytest --shuffle-seed random          # a new seed, printed at the start and the end
    HOA_TEST_SHUFFLE_SEED=4711 pytest     # the same, from the environment

A test that passes in CI's order and fails in another depends on rows, caches or
settings another test left behind; this finds it. The order is shuffled at every
level the fixtures allow: the folders (packages), the modules in each, the
classes in each module and the tests in each class or module. A package's or a
module's tests stay together, so their package- and module-scoped fixtures (the
persona suite's shared world) are still set up once.

* Reproducible: the same seed and the same collected tests give the same order
  in every process, so pytest-xdist's workers (which each collect and must agree
  on the order) all shuffle alike. ``random`` is turned into a number once, in
  the controlling process, and handed to the workers.
* With ``--shard K/N`` the shard's tests are picked first, in CI's order, then
  shuffled: shard 1/2 with a seed holds the same tests as CI's shard 1/2.
* The last run's failures (core/tests/failfast.py) still go first, after this.
* Nothing is skipped, deselected or rerun; only the order changes.
"""

from __future__ import annotations

import os
import random

import pytest

ENV = "HOA_TEST_SHUFFLE_SEED"
OPTION = "--shuffle-seed"
SEED_KEY = pytest.StashKey[int | None]()


def add_option(parser) -> None:
    parser.addoption(
        OPTION,
        default=os.environ.get(ENV, ""),
        help=(
            "Run the tests in a shuffled order made from this seed (a whole number, or "
            "'random' for a new one, printed). Packages, modules and classes stay "
            f"together. Also {ENV}."
        ),
    )


def parse_seed(value: str | int | None) -> int | None:
    """None when no shuffle is asked for; a new seed for ``random``."""
    if value is None:
        return None
    text = str(value).strip().lower()
    if not text:
        return None
    if text == "random":
        return random.SystemRandom().randrange(1, 10**6)
    if not text.isdigit():
        raise pytest.UsageError(f"{OPTION} must be a whole number or 'random', not {value!r}")
    return int(text)


def configure(config) -> None:
    """Fix the seed once. On an xdist worker the controller's number arrives in
    ``workerinput`` (and in the copied options), so every worker agrees."""
    workerinput = getattr(config, "workerinput", None)
    if workerinput is not None and "hoa_shuffle_seed" in workerinput:
        seed = workerinput["hoa_shuffle_seed"]
    else:
        seed = parse_seed(config.getoption(OPTION, default=""))
    config.option.shuffle_seed = "" if seed is None else str(seed)
    config.stash[SEED_KEY] = seed


def seed_of(config) -> int | None:
    stash = getattr(config, "stash", None)
    return stash.get(SEED_KEY, None) if stash is not None else None


def configure_node(config, node) -> None:
    """xdist's hook on the controller: hand the seed to each worker."""
    seed = seed_of(config)
    if seed is not None:
        node.workerinput["hoa_shuffle_seed"] = seed


def _group(items, key):
    groups: dict = {}
    for item in items:
        groups.setdefault(key(item), []).append(item)
    return list(groups.values())


def _module_key(item):
    module = getattr(item, "module", None)
    return module.__name__ if module is not None else item.nodeid.split("::")[0]


def _package_key(item):
    path = str(getattr(item, "path", "") or item.nodeid.split("::")[0])
    return os.path.dirname(path)


def _class_key(item):
    cls = getattr(item, "cls", None)
    return cls.__qualname__ if cls is not None else ""


def shuffled(items, seed: int) -> list:
    """The items in the order the seed makes: packages, then modules in each,
    then classes in each module, then tests in each class, each level shuffled
    with one ``random.Random(seed)`` walked in the collected order."""
    rng = random.Random(seed)  # noqa: S311  # nosec B311 - a test order, not a secret
    out = []
    packages = _group(items, _package_key)
    rng.shuffle(packages)
    for package in packages:
        modules = _group(package, _module_key)
        rng.shuffle(modules)
        for module in modules:
            classes = _group(module, _class_key)
            rng.shuffle(classes)
            for tests in classes:
                tests = list(tests)
                rng.shuffle(tests)
                out.extend(tests)
    return out


def reorder(config, items) -> None:
    seed = seed_of(config)
    if seed is not None:
        items[:] = shuffled(items, seed)


def header(config) -> list[str]:
    seed = seed_of(config)
    if seed is None:
        return []
    return [f"shuffle: seed {seed} (the same order again: pytest {OPTION} {seed})"]
