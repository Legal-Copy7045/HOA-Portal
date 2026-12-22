"""The shuffled order (core/tests/shuffle.py, First-pass quality 2) and the
fixed day (the root conftest's ``fixed_day``, First-pass quality 3)."""

from __future__ import annotations

import datetime
import os
import subprocess  # nosec B404 - runs pytest on a small suite of its own
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.utils import timezone

import conftest as root_conftest
from core.tests import shuffle

ROOT = Path(__file__).resolve().parents[2]


def _item(nodeid, cls=None):
    path, _, _rest = nodeid.partition("::")
    module = SimpleNamespace(__name__=path[:-3].replace("/", "."))
    return SimpleNamespace(
        nodeid=nodeid, path=path, module=module, cls=cls, get_closest_marker=lambda name: None
    )


class _A:
    pass


def _collected():
    items = []
    for package in ("a", "b", "c"):
        for module in range(3):
            for test in range(4):
                items.append(_item(f"{package}/test_{module}.py::t{test}"))
            items += [_item(f"{package}/test_{module}.py::A::m{i}", cls=_A) for i in range(3)]
    return items


def _ids(items):
    return [i.nodeid for i in items]


def test_the_same_seed_gives_the_same_order_and_another_seed_another():
    items = _collected()
    one = _ids(shuffle.shuffled(items, 4711))
    assert one == _ids(shuffle.shuffled(list(items), 4711))
    assert one != _ids(shuffle.shuffled(items, 4712))
    assert sorted(one) == sorted(_ids(items)) and one != _ids(items)


def test_packages_modules_and_classes_stay_together():
    order = _ids(shuffle.shuffled(_collected(), 99))

    def runs(key):
        keys = [key(n) for n in order]
        return [k for i, k in enumerate(keys) if i == 0 or keys[i - 1] != k]

    for key in (
        lambda n: n.split("/")[0],
        lambda n: n.split("::")[0],
        lambda n: n.rsplit("::", 1)[0],
    ):
        blocks = runs(key)
        assert len(blocks) == len(set(blocks))  # each block appears once, unbroken


def test_no_seed_no_shuffle_and_a_bad_seed_is_refused():
    assert shuffle.parse_seed("") is None and shuffle.parse_seed(None) is None
    assert shuffle.parse_seed("17") == 17
    assert 1 <= shuffle.parse_seed("random") < 10**6
    with pytest.raises(pytest.UsageError):
        shuffle.parse_seed("soon")


def test_the_shard_is_picked_in_cis_order_then_shuffled():
    """--shard K/N with a seed holds the same tests as CI's shard K/N."""
    collected = _collected()
    for shard in ("0/2", "1/2"):
        config = SimpleNamespace(
            getoption=lambda name, s=shard: s if name == "--shard" else "",
            hook=SimpleNamespace(pytest_deselected=lambda items: None),
            stash={shuffle.SEED_KEY: 5},
        )
        items = list(collected)
        root_conftest.pytest_collection_modifyitems(config, items)
        k = int(shard[0])
        assert sorted(_ids(items)) == sorted(_ids(collected[k::2]))
        assert _ids(items) == _ids(shuffle.shuffled(collected[k::2], 5))


def test_the_seed_is_printed():
    config = SimpleNamespace(stash={shuffle.SEED_KEY: 123})
    assert shuffle.header(config) == [
        "shuffle: seed 123 (the same order again: pytest --shuffle-seed 123)"
    ]
    assert shuffle.header(SimpleNamespace(stash={})) == []


SUITE = """
import os

def _log(name):
    with open(os.environ["ORDER_LOG"], "a") as fh:
        fh.write(name + "\\n")

{tests}
"""

CONFTEST = """
import pytest
from core.tests import shuffle

def pytest_addoption(parser):
    shuffle.add_option(parser)

def pytest_configure(config):
    shuffle.configure(config)

@pytest.hookimpl(optionalhook=True)
def pytest_configure_node(node):
    shuffle.configure_node(node.config, node)

def pytest_collection_modifyitems(config, items):
    shuffle.reorder(config, items)

def pytest_report_header(config):
    return shuffle.header(config)

def pytest_terminal_summary(terminalreporter, exitstatus, config):
    for line in shuffle.header(config):
        terminalreporter.write_line(line)
"""


def _run(tmp_path, *args):
    env = {**os.environ, "PYTHONPATH": str(ROOT), "ORDER_LOG": str(tmp_path / "order.log")}
    env.pop(shuffle.ENV, None)
    return subprocess.run(  # noqa: S603  # nosec B603 - this interpreter, a fixed command
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-o", "addopts=",
         "--rootdir", str(tmp_path), *args, str(tmp_path)],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=600,
    )  # fmt: skip


def test_under_xdist_a_random_seed_is_shared_by_the_workers_and_printed(tmp_path):
    """A real run: two workers, a seed made by the controller; xdist refuses a
    run whose workers collected different orders, so a pass proves they agreed."""
    for m in range(6):
        tests = [f"def test_{m}_{t}():\n    _log('test_{m}_{t}')\n" for t in range(15)]
        (tmp_path / f"test_m{m}.py").write_text(SUITE.replace("{tests}", "\n".join(tests)))
    (tmp_path / "conftest.py").write_text(textwrap.dedent(CONFTEST))
    run = _run(tmp_path, "-q", "-n", "2", "--dist", "worksteal", "--shuffle-seed", "random")
    assert run.returncode == 0, run.stdout[-2000:]
    assert len((tmp_path / "order.log").read_text().splitlines()) == 90  # every test ran
    printed = [line for line in run.stdout.splitlines() if line.startswith("shuffle: seed ")]
    assert printed, run.stdout[-1500:]
    seed = printed[-1].split()[2]

    def order(*args):
        out = _run(tmp_path, "--collect-only", "-q", *args).stdout
        return [line for line in out.splitlines() if "::" in line]

    first = order("--shuffle-seed", seed)
    assert len(first) == 90
    assert first == order("--shuffle-seed", seed) and first != order()


# --- fixed_day ------------------------------------------------------------------------------


@pytest.mark.usefixtures("fixed_day")
def test_the_fixed_day_is_an_ordinary_day_at_noon_in_the_community():
    now = timezone.localtime()
    assert now.date() == datetime.date(*root_conftest.FIXED_DAY)
    assert now.hour == 12


def test_the_fixture_gives_its_date(fixed_day):
    assert fixed_day == timezone.localdate() == datetime.date(2026, 6, 15)
