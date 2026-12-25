"""The last run's failures first (0.87.0, core/tests/failfast.py): the list is
read and written safely, the order keeps every test and puts the earlier
failures at the start of each xdist worker's slice after the shard is picked,
and the controlling process reports them as soon as they have run."""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404 - runs pytest on a small suite of its own
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

import conftest as root_conftest
from core.child_env import child_env
from core.tests import failfast

ROOT = Path(__file__).resolve().parents[2]


def _item(nodeid):
    return SimpleNamespace(nodeid=nodeid, get_closest_marker=lambda name: None)


def _ids(items):
    return [i.nodeid for i in items]


@pytest.fixture
def repo(monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", "example/portal")


# --- Reading and writing ------------------------------------------------------------------


def test_what_is_written_is_read_back_without_repeats(tmp_path, repo):
    path = tmp_path / "deep" / "pr-7.json"
    failfast.write(path, ["a.py::t1", "b.py::t2", "a.py::t1"])
    assert failfast.read(path) == ["a.py::t1", "b.py::t2"]
    assert not list(path.parent.glob(".*.part"))
    data = json.loads(path.read_text())
    assert data["format"] == failfast.FORMAT and data["repository"] == "example/portal"
    failfast.write(path, [])  # a green run empties it
    assert failfast.read(path) == []


@pytest.mark.parametrize(
    "content",
    [
        None,  # missing
        "not json",
        "[1, 2]",
        '{"format": "something-else", "repository": "example/portal", "failed": ["a::b"]}',
        '{"format": "hoa-failfast/1", "repository": "other/repo", "failed": ["a::b"]}',
        '{"format": "hoa-failfast/1", "repository": "example/portal", "failed": "a::b"}',
    ],
)
def test_a_missing_corrupt_or_foreign_file_gives_the_normal_order(tmp_path, repo, content):
    path = tmp_path / "f.json"
    if content is not None:
        path.write_text(content)
    assert failfast.read(path) == []
    items = [_item("a::1"), _item("a::b"), _item("c::2")]
    assert _ids(failfast.order(items, failfast.read(path), 4)) == ["a::1", "a::b", "c::2"]


def test_no_file_named_means_nothing_happens(monkeypatch):
    monkeypatch.delenv(failfast.ENV, raising=False)
    assert failfast.file_from_environment() is None
    assert failfast.read(None) == []
    items = [_item("a::1"), _item("a::2")]
    failfast.reorder(SimpleNamespace(), items)
    assert _ids(items) == ["a::1", "a::2"]


def test_never_more_than_the_limit_and_only_test_ids(tmp_path, repo):
    path = tmp_path / "f.json"
    many = [f"m.py::t{i}" for i in range(failfast.LIMIT + 200)]
    failfast.write(path, many)
    assert len(json.loads(path.read_text())["failed"]) == failfast.LIMIT
    path.write_text(
        json.dumps(
            {
                "format": failfast.FORMAT,
                "repository": "example/portal",
                "failed": [*many, 5, "no-colons"],
            }
        )
    )
    read = failfast.read(path)
    assert len(read) == failfast.LIMIT and read == many[: failfast.LIMIT]


# --- Ordering -----------------------------------------------------------------------------


def _worksteal_slices(total, workers):
    """What pytest-xdist 3's worksteal sends first: pending[:len // nodes_left]."""
    pending, slices = list(range(total)), []
    for left in range(workers, 0, -1):
        num = len(pending) // left
        slices.append(pending[:num])
        del pending[:num]
    return slices


def test_the_slices_are_the_ones_worksteal_hands_out():
    for total, workers in ((10, 3), (21103, 14), (5, 7), (100, 4)):
        sizes = [len(s) for s in _worksteal_slices(total, workers)]
        assert failfast.chunk_sizes(total, workers) == sizes


def test_failures_go_first_and_nothing_is_lost_or_repeated():
    items = [_item(f"m{i // 10}.py::t{i}") for i in range(40)]
    failed = ["m3.py::t35", "m0.py::t2", "gone.py::t9"]
    one = failfast.order(items, failed, 1)
    assert _ids(one)[:2] == ["m0.py::t2", "m3.py::t35"]  # in collection order
    assert sorted(_ids(one)) == sorted(_ids(items))
    rest = [n for n in _ids(one) if n not in failed]
    assert rest == [n for n in _ids(items) if n not in failed]  # others keep their order


def test_with_workers_each_slice_starts_with_a_failure():
    items = [_item(f"m.py::t{i}") for i in range(100)]
    failed = [f"m.py::t{i}" for i in (90, 70, 50, 30)]
    out = _ids(failfast.order(items, failed, 4))
    assert sorted(out) == sorted(_ids(items)) and len(out) == len(items)
    starts = [out[s[0]] for s in _worksteal_slices(len(out), 4)]
    assert sorted(starts) == sorted(failed)
    more = [f"m.py::t{i}" for i in range(0, 100, 10)]  # more failures than workers
    out = _ids(failfast.order(items, more, 4))
    heads = set()
    for indices in _worksteal_slices(len(out), 4):
        assert out[indices[0]] in more
        heads |= {out[i] for i in indices[:3]} & set(more)  # 10 over 4 workers: 3 at most each
    assert heads == set(more)


# --- The tests a change affects, next (D-CI-HALF) -------------------------------------------


def test_the_affected_list_is_read_safely(tmp_path):
    path = tmp_path / "affected.txt"
    assert failfast.read_affected(None) == [] and failfast.read_affected(path) == []
    path.write_text("a/tests/test_x.py\n\n--evil\n@other\n# note\nb/tests/\na/tests/test_x.py\n")
    assert failfast.read_affected(path) == ["a/tests/test_x.py", "b/tests/"]


def test_an_argument_names_a_test_a_file_or_a_folder():
    hit = failfast.matcher(["a/tests/test_x.py", "c/tests/test_z.py::test_one", "d/tests/"])
    assert hit("a/tests/test_x.py::test_any[1]")
    assert hit("c/tests/test_z.py::test_one") and not hit("c/tests/test_z.py::test_two")
    assert hit("d/tests/sub/test_q.py::test_q")
    assert not hit("a/tests/test_xy.py::test_any") and not hit("e/test_d.py::t")


def test_affected_tests_come_after_the_failures_and_nothing_is_lost():
    items = [_item(f"m{i // 10}.py::t{i}") for i in range(60)]
    out = _ids(failfast.order(items, ["m5.py::t55"], 1, ["m2.py", "m0.py::t3"]))
    assert out[0] == "m5.py::t55"
    assert out[1:12] == ["m0.py::t3"] + [f"m2.py::t{i}" for i in range(20, 30)]
    assert sorted(out) == sorted(_ids(items)) and len(out) == len(items)
    assert out[12:] == [n for n in _ids(items) if n not in out[:12]]  # others keep their order


def test_with_workers_an_affected_module_stays_on_one_slice():
    items = [_item(f"m{i // 25}.py::t{i}") for i in range(200)]
    affected = ["m1.py", "m4.py", "m6.py"]
    out = _ids(failfast.order(items, ["m7.py::t199"], 4, affected))
    assert sorted(out) == sorted(_ids(items)) and len(out) == len(items)
    slices = [[out[i] for i in s] for s in _worksteal_slices(len(out), 4)]
    for module in affected:
        holding = [k for k, s in enumerate(slices) if any(n.startswith(module) for n in s[:60])]
        assert len(holding) == 1, module  # built once: one worker's slice
    starts = [s[0] for s in slices]
    assert "m7.py::t199" in starts  # the failure still starts a slice
    for s in slices:  # a slice's affected tests come first (after its failure, if any)
        lead = 1 if s[0] == "m7.py::t199" else 0
        front = [n for n in s if n.split("::")[0] in affected]
        assert s[lead : lead + len(front)] == front


def test_the_longest_tests_start_their_slices_after_the_affected_ones():
    items = [_item(f"m{i // 25}.py::t{i}") for i in range(200)]
    slow = ["m7.py::t190", "m7.py::t191", "m7.py::t192", "m7.py::t193", "gone.py::t1"]
    out = _ids(failfast.order(items, [], 4, ["m1.py"], slow))
    assert sorted(out) == sorted(_ids(items)) and len(out) == len(items)
    slices = [[out[i] for i in s] for s in _worksteal_slices(len(out), 4)]
    holding_m1 = [k for k, s in enumerate(slices) if s[0].startswith("m1.py")]
    assert len(holding_m1) == 1
    for k, s in enumerate(slices):
        if k not in holding_m1:
            assert s[0] in slow  # the other workers start a long test right away
    fronts = [n for s in slices for n in s[:27] if n in slow]
    assert sorted(fronts) == sorted(slow[:4])  # every long test near a slice's start
    one = _ids(failfast.order(items, [], 1, [], slow))
    assert one[:4] == slow[:4]


def test_a_module_larger_than_a_slice_leaves_the_other_slices_where_they_start():
    """Catch-up #448 SIR-505."""
    items = [_item(f"{'big' if i < 90 else 'm'}.py::t{i}") for i in range(200)]
    slow = ["m.py::t190", "m.py::t191"]
    out = _ids(failfast.order(items, [], 4, ["big.py"], slow))
    assert sorted(out) == sorted(_ids(items)) and len(out) == len(items)
    starts = [out[s[0]] for s in _worksteal_slices(len(out), 4)]
    assert set(slow) <= set(starts)


def test_every_listed_slow_test_file_exists():
    lines = failfast.read_affected(ROOT / "core/tests/slow_tests.txt")
    assert 20 <= len(lines) <= 200
    for nodeid in lines:
        assert "::" in nodeid and (ROOT / nodeid.partition("::")[0]).is_file(), nodeid


def test_the_affected_tests_are_reported_once_they_have_run(tmp_path, repo, monkeypatch):
    terminal = _Terminal()
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    config = SimpleNamespace(pluginmanager=SimpleNamespace(get_plugin=lambda name: terminal))
    rec = failfast.Recorder(config, None, ["a.py"])
    rec.pytest_xdist_node_collection_finished(None, ["a.py::t1", "a.py::t2", "b.py::t3"])
    rec.pytest_runtest_logreport(_report("a.py::t1", "call", failed=True))
    rec.pytest_runtest_logreport(_report("a.py::t1", "teardown"))
    assert terminal.lines == []
    rec.pytest_runtest_logreport(_report("a.py::t2", "teardown"))
    text = "\n".join(terminal.lines)
    assert "the 2 tests this change affects ran next: 1 failed, 1 passed" in text
    assert "failed: a.py::t1" in text
    rec.pytest_runtest_logreport(_report("b.py::t3", "teardown"))
    assert len([line for line in terminal.lines if "ran next" in line]) == 1
    rec.pytest_sessionfinish(None, 1)  # no failfast file here: nothing written
    assert not list(tmp_path.glob("*.json"))


def test_the_recorder_runs_for_the_affected_list_alone(tmp_path, monkeypatch):
    monkeypatch.delenv(failfast.ENV, raising=False)
    path = tmp_path / "affected.txt"
    path.write_text("a.py\n")
    monkeypatch.setenv(failfast.AFFECTED_ENV, str(path))
    registered = []
    manager = SimpleNamespace(register=lambda plugin, name: registered.append(name))
    failfast.configure(SimpleNamespace(pluginmanager=manager, getoption=lambda name: ""))
    assert registered == ["hoa_failfast_recorder"]


def test_the_shard_is_picked_before_the_order(tmp_path, repo, monkeypatch):
    """A failed test runs in its own shard (round robin over the collected
    order), first there; the other shard is unchanged."""
    path = tmp_path / "f.json"
    # Each shard keeps its own list (B6); each holds both ids, as after a
    # rebalance, and still only its own shard's test goes first.
    for shard_file in ("f.shard-0-of-2.json", "f.shard-1-of-2.json"):
        failfast.write(tmp_path / shard_file, ["m.py::t7", "m.py::t4"])
    monkeypatch.setenv(failfast.ENV, str(path))
    collected = [_item(f"m.py::t{i}") for i in range(10)]
    for shard, first in (("0/2", ["m.py::t4"]), ("1/2", ["m.py::t7"])):
        items = list(collected)
        config = SimpleNamespace(
            getoption=lambda name, s=shard: s,
            hook=SimpleNamespace(pytest_deselected=lambda items: None),
        )
        root_conftest.pytest_collection_modifyitems(config, items)
        k = int(shard[0])
        assert sorted(_ids(items)) == sorted(_ids(collected[k::2]))
        assert _ids(items)[: len(first)] == first


def test_each_shard_of_several_has_its_own_file(monkeypatch, tmp_path):
    """0.87.0 review, B6: CI's shards of one job record and read separate
    lists, so one shard's green run never empties the other's failures; a
    run that is not split (no shard, or 0/1) uses the file as named."""
    path = tmp_path / "pr-7.json"
    monkeypatch.setenv(failfast.ENV, str(path))
    assert failfast.file_from_environment() == path
    assert failfast.file_from_environment("0/1") == path
    assert failfast.file_from_environment("") == path
    assert failfast.file_from_environment("0/2") == tmp_path / "pr-7.shard-0-of-2.json"
    assert failfast.file_from_environment("1/2") == tmp_path / "pr-7.shard-1-of-2.json"
    assert failfast.file_from_environment(" 3/4 ") == tmp_path / "pr-7.shard-3-of-4.json"
    assert failfast.file_from_environment("../x") == path  # not a shard: never a new path


def test_two_shards_never_replace_each_others_list(tmp_path, repo, monkeypatch):
    """Shard 0/2 fails a test and records it; shard 1/2 then finishes green:
    shard 0's next run still puts its failure first."""
    monkeypatch.setenv(failfast.ENV, str(tmp_path / "f.json"))

    def run(shard, failed):
        config = SimpleNamespace(getoption=lambda name: shard, pluginmanager=None)
        path = failfast.file_from_environment(failfast._shard(config))
        failfast.write(path, failed)
        return path

    first = run("0/2", ["m.py::t4"])
    second = run("1/2", [])
    assert first != second
    assert failfast.read(first) == ["m.py::t4"]
    items = [_item(f"m.py::t{i}") for i in (0, 2, 4, 6, 8)]
    config = SimpleNamespace(getoption=lambda name: "0/2")
    failfast.reorder(config, items)
    assert _ids(items)[0] == "m.py::t4"


def test_the_affected_tests_tool_reads_its_shards_list(tmp_path, repo, monkeypatch):
    sys.path.insert(0, str(ROOT / "regression" / "tools"))
    import affected_tests

    monkeypatch.setenv(failfast.ENV, str(tmp_path / "f.json"))
    failfast.write(tmp_path / "f.shard-1-of-2.json", ["m.py::t1"])
    monkeypatch.setenv("SHARD", "1/2")
    assert affected_tests.last_failed() == ["m.py::t1"]
    monkeypatch.setenv("SHARD", "0/2")
    assert affected_tests.last_failed() == []


# --- Reporting and recording (the controlling process) -------------------------------------


class _Terminal:
    def __init__(self):
        self.lines = []

    def write_line(self, text, **_markup):
        self.lines.append(text)


def _recorder(tmp_path, earlier, monkeypatch):
    path = tmp_path / "f.json"
    failfast.write(path, earlier)
    terminal = _Terminal()
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    config = SimpleNamespace(pluginmanager=SimpleNamespace(get_plugin=lambda name: terminal))
    return failfast.Recorder(config, path), terminal, summary, path


def _report(nodeid, when, failed=False):
    return SimpleNamespace(nodeid=nodeid, when=when, failed=failed)


def test_the_earlier_failures_are_reported_as_soon_as_they_have_run(tmp_path, repo, monkeypatch):
    rec, terminal, summary, _path = _recorder(
        tmp_path, ["a.py::t1", "a.py::t2", "gone.py::t3"], monkeypatch
    )
    rec.pytest_xdist_node_collection_finished(None, ["a.py::t1", "a.py::t2", "b.py::t4"])
    rec.pytest_runtest_logreport(_report("a.py::t1", "call", failed=True))
    rec.pytest_runtest_logreport(_report("a.py::t1", "teardown"))
    assert terminal.lines == []  # a.py::t2 has not run yet
    rec.pytest_runtest_logreport(_report("a.py::t2", "setup", failed=True))  # an error
    rec.pytest_runtest_logreport(_report("a.py::t2", "teardown"))
    text = "\n".join(terminal.lines)
    assert "the 2 tests that failed last time ran first: 2 failed again, 0 passed" in text
    assert "failed again: a.py::t1" in text and "failed again: a.py::t2" in text
    assert "2 failed again" in summary.read_text()
    rec.pytest_runtest_logreport(_report("b.py::t4", "teardown"))
    assert len([line for line in terminal.lines if "ran first" in line]) == 1  # once


def test_this_runs_failures_replace_the_list_unless_the_run_was_interrupted(
    tmp_path, repo, monkeypatch
):
    rec, _t, _s, path = _recorder(tmp_path, ["a.py::old"], monkeypatch)
    rec.pytest_runtest_logreport(_report("a.py::new", "call", failed=True))
    rec.pytest_sessionfinish(None, pytest.ExitCode.INTERRUPTED)
    assert failfast.read(path) == ["a.py::old"]
    rec.pytest_sessionfinish(None, pytest.ExitCode.TESTS_FAILED)
    assert failfast.read(path) == ["a.py::new"]
    green, _t, _s, path = _recorder(tmp_path, ["a.py::new"], monkeypatch)
    green.pytest_sessionfinish(None, pytest.ExitCode.OK)
    assert failfast.read(path) == []


def test_a_skipped_test_is_not_counted_as_passed(tmp_path, repo, monkeypatch):
    rec, terminal, _s, _path = _recorder(tmp_path, ["a.py::t1", "a.py::t2"], monkeypatch)
    rec.pytest_xdist_node_collection_finished(None, ["a.py::t1", "a.py::t2"])
    skipped = _report("a.py::t1", "setup")
    skipped.skipped = True
    rec.pytest_runtest_logreport(skipped)
    rec.pytest_runtest_logreport(_report("a.py::t1", "teardown"))
    rec.pytest_runtest_logreport(_report("a.py::t2", "teardown"))
    assert "0 failed again, 1 passed, 1 skipped" in "\n".join(terminal.lines)


def test_a_module_that_does_not_collect_is_remembered(tmp_path, repo):
    """PR 453 review: pytest-xdist can end with exit 1, as after a failed test; the run
    was not whole and must not count as a release's full run."""
    (tmp_path / "test_ok.py").write_text("def test_a():\n    pass\n")
    env = {**os.environ, "PYTHONPATH": f"{tmp_path}{os.pathsep}{ROOT}"}
    env.pop("DJANGO_SETTINGS_MODULE", None)
    path = tmp_path / "f.json"
    env.update({failfast.ENV: str(path), "GITHUB_REPOSITORY": "example/portal"})
    (tmp_path / "conftest.py").write_text(
        "from core.tests import failfast\n\ndef pytest_configure(config):\n"
        "    failfast.configure(config)\n"
    )
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no:django",
               "-c", os.devnull, "--rootdir", str(tmp_path), "-n", "2", "--dist", "worksteal",
               str(tmp_path)]  # fmt: skip
    subprocess.run(  # noqa: S603  # nosec B603 - this interpreter, a fixed command
        command, env=env, cwd=tmp_path, capture_output=True, check=False
    )
    assert failfast.collected_whole(path)
    (tmp_path / "test_bad.py").write_text("raise RuntimeError('no')\n")
    out = subprocess.run(  # noqa: S603  # nosec B603 - this interpreter, a fixed command
        command, env=env, cwd=tmp_path, capture_output=True, text=True, check=False
    )
    assert out.returncode == 1, out.stdout  # an end release_rerun.py's record accepts
    assert not failfast.collected_whole(path)


def test_a_list_that_cannot_be_saved_leaves_no_older_one(tmp_path, repo, monkeypatch):
    """PR 453 review: a stale clean list must not vouch for a run that did not collect."""
    rec, _t, _s, path = _recorder(tmp_path, [], monkeypatch)
    assert failfast.collected_whole(path)

    def full_disk(*args, **kwargs):
        raise OSError("no space")

    monkeypatch.setattr(failfast, "write", full_disk)
    rec.pytest_collectreport(SimpleNamespace(nodeid="m.py", failed=True))
    rec.pytest_sessionfinish(None, pytest.ExitCode.TESTS_FAILED)
    assert not failfast.collected_whole(path) and not path.exists()


def test_workers_never_record(tmp_path, monkeypatch):
    monkeypatch.setenv(failfast.ENV, str(tmp_path / "f.json"))
    registered = []
    manager = SimpleNamespace(register=lambda plugin, name: registered.append(name))
    failfast.configure(SimpleNamespace(workerinput={"workerid": "gw0"}, pluginmanager=manager))
    assert registered == []
    failfast.configure(SimpleNamespace(pluginmanager=manager))
    assert registered == ["hoa_failfast_recorder"]


# --- With pytest-xdist itself ---------------------------------------------------------------

SUITE = """
import os, time

def _log(name):
    with open(os.environ["ORDER_LOG"], "a") as fh:
        fh.write(f"{os.environ.get('PYTEST_XDIST_WORKER', 'main')} {name}\\n")

{tests}
"""

CONFTEST = """
from core.tests import failfast

def pytest_configure(config):
    failfast.configure(config)

def pytest_collection_modifyitems(config, items):
    failfast.reorder(config, items)
"""


def _run(tmp_path, env):
    return subprocess.run(  # noqa: S603  # nosec B603 - this interpreter, a fixed command
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-n", "2",
         "--dist", "worksteal", "-o", "addopts=", "--rootdir", str(tmp_path), str(tmp_path)],
        cwd=tmp_path, env=child_env(env), capture_output=True, text=True, timeout=3 * 3600,
    )  # fmt: skip


def test_under_xdist_worksteal_the_failures_run_first_and_are_reported_then(tmp_path, repo):
    """A real run with two workers: the second run starts each worker with one
    of the tests that failed in the first, reports them before the rest, and
    still runs every test."""
    failing = {"test_m3_17", "test_m8_4"}
    tests = []
    for m in range(10):
        for t in range(20):
            name = f"test_m{m}_{t}"
            body = "assert os.environ.get('STILL_FAILING') != '1'" if name in failing else "pass"
            tests.append(f"def {name}():\n    _log('{name}')\n    time.sleep(0.002)\n    {body}\n")
    (tmp_path / "test_suite.py").write_text(SUITE.replace("{tests}", "\n".join(tests)))
    (tmp_path / "conftest.py").write_text(textwrap.dedent(CONFTEST))
    log = tmp_path / "order.log"
    env = {
        **os.environ,
        "PYTHONPATH": str(ROOT),
        failfast.ENV: str(tmp_path / "store" / "pr-1.json"),
        "ORDER_LOG": str(log),
        "GITHUB_REPOSITORY": "example/portal",
        "STILL_FAILING": "1",
    }
    env.pop("GITHUB_STEP_SUMMARY", None)
    first = _run(tmp_path, env)
    assert first.returncode == 1, first.stdout[-2000:]
    recorded = failfast.read(tmp_path / "store" / "pr-1.json")
    assert sorted(n.split("::")[1] for n in recorded) == sorted(failing)

    log.unlink()
    second = _run(tmp_path, env)
    assert second.returncode == 1
    lines = log.read_text().splitlines()
    assert len(lines) == 200  # nothing skipped
    by_worker: dict[str, list[str]] = {}
    for line in lines:
        worker, name = line.split()
        by_worker.setdefault(worker, []).append(name)
    assert sorted(names[0] for names in by_worker.values()) == sorted(failing)
    out = second.stdout
    assert "the 2 tests that failed last time ran first: 2 failed again, 0 passed" in out

    env["STILL_FAILING"] = "0"
    third = _run(tmp_path, env)
    assert third.returncode == 0, third.stdout[-2000:]
    assert "2 failed again" not in third.stdout and "0 failed again, 2 passed" in third.stdout
    assert failfast.read(tmp_path / "store" / "pr-1.json") == []


def test_a_list_another_run_left_says_nothing_about_this_one(tmp_path, repo, monkeypatch):
    """Catch-up #448: a run that died before writing found the last run's clean result."""
    path = tmp_path / "pr-7.json"
    monkeypatch.setenv("GITHUB_RUN_ID", "101")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    failfast.write(path, ["a.py::t1"])
    assert failfast.collected_whole(path)
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    assert not failfast.collected_whole(path)
    monkeypatch.setenv("GITHUB_RUN_ID", "102")
    assert not failfast.collected_whole(path)
    assert failfast.read(path) == ["a.py::t1"]  # its failures still run first
