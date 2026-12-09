"""The last run's failures first (0.87.0, owner 2026-12-08).

CI runs the whole suite every time; this only changes the order, so a test
that failed in the previous run of the same pull request (or branch) runs in
the first minutes and its result is reported as soon as it is known, while
everything else still runs in the same job. Nothing is skipped or deselected.

* Where the list lives: ``HOA_TEST_FAILFAST_FILE`` (unset: this does nothing).
  On the owner's PC .github/scripts/test_database.sh sets it for CI's test job
  to a file under the runner's work directory, one per repository and per pull
  request or branch (``pr-<N>``, ``branch-<name>``). A run of one shard of
  several (``--shard K/N``, N > 1; ``SHARD`` for regression/tools/affected_tests.py)
  uses its own file beside it, ``<name>.shard-K-of-N.json``, so the shards of
  one job never replace each other's lists (0.87.0 review, B6).
* Reading (every process, at collection): a missing, unreadable, corrupt or
  foreign file (another format or repository) gives an empty list, so the
  order is the normal one. At most ``LIMIT`` ids are read or written.
* Ordering (``order``): after ``--shard`` has picked this shard's tests (so a
  test still runs in its own shard), the tests that failed last time are put
  first. Under pytest-xdist's worksteal each worker starts with a contiguous
  slice of the collection order, so they are spread over the starts of the
  workers' slices: they all start at once, and every other test keeps its
  relative order (module fixtures stay together).
* Reporting (the controlling process): once every one of them has finished, one
  line says how many failed again and which, on the terminal and in the job
  summary (``GITHUB_STEP_SUMMARY``), long before the run ends.
* Recording (the controlling process, at the end): the ids that failed in this
  run (a failed setup, call or teardown) replace the file, also when none
  failed; an interrupted run or one stopped by a collection error leaves it.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

ENV = "HOA_TEST_FAILFAST_FILE"
FORMAT = "hoa-failfast/1"
LIMIT = 500


def file_from_environment(shard: str | None = None) -> Path | None:
    """The list's file; for shard K of N (N > 1) its own file beside it."""
    value = os.environ.get(ENV, "").strip()
    if not value:
        return None
    path = Path(value)
    match = re.fullmatch(r"\s*(\d+)\s*/\s*(\d+)\s*", shard or "")
    if match and int(match.group(2)) > 1:
        k, n = int(match.group(1)), int(match.group(2))
        path = path.with_name(f"{path.stem}.shard-{k}-of-{n}{path.suffix}")
    return path


def _shard(config) -> str | None:
    try:
        return config.getoption("--shard")
    except (ValueError, AttributeError):  # the option is the root conftest's
        return None


def _repository() -> str:
    return os.environ.get("GITHUB_REPOSITORY", "")


def read(path: Path | None) -> list[str]:
    """The ids recorded at ``path``; [] when there is nothing usable."""
    if path is None:
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return []
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        return []
    if data.get("repository", "") != _repository():
        return []
    failed = data.get("failed")
    if not isinstance(failed, list):
        return []
    out: list[str] = []
    for nodeid in failed:
        if isinstance(nodeid, str) and "::" in nodeid and nodeid not in out:
            out.append(nodeid)
        if len(out) >= LIMIT:
            break
    return out


def write(path: Path, nodeids) -> None:
    """Replace the file with these ids (the first ``LIMIT``), atomically."""
    unique: list[str] = []
    for nodeid in nodeids:
        if nodeid not in unique:
            unique.append(nodeid)
    data = {"format": FORMAT, "repository": _repository(), "failed": unique[:LIMIT]}
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f".{path.name}.{os.getpid()}.part")
    try:
        partial.write_text(json.dumps(data, indent=1), encoding="utf-8")
        partial.replace(path)
    finally:
        partial.unlink(missing_ok=True)


def chunk_sizes(total: int, workers: int) -> list[int]:
    """The contiguous slices pytest-xdist's worksteal hands out first: each
    worker in turn gets the remaining tests divided by the workers left."""
    sizes, left = [], total
    for i in range(workers):
        size = left // (workers - i)
        sizes.append(size)
        left -= size
    return sizes


def order(items: list, failed, workers: int = 1) -> list:
    """``items`` with those whose node id is in ``failed`` first: at the start
    of each worker's slice when ``workers`` > 1. Others keep their order."""
    wanted = set(failed)
    if not wanted:
        return list(items)
    first = [item for item in items if item.nodeid in wanted]
    if not first:
        return list(items)
    rest = [item for item in items if item.nodeid not in wanted]
    if workers <= 1:
        return first + rest
    slices: list[list] = [[] for _ in range(workers)]
    for i, item in enumerate(first):
        slices[i % workers].append(item)
    out, position = [], 0
    for size, front in zip(chunk_sizes(len(items), workers), slices, strict=True):
        take = max(0, size - len(front))
        out += front + rest[position : position + take]
        position += take
    return out + rest[position:]


def workers(config) -> int:
    workerinput = getattr(config, "workerinput", None)
    if workerinput is None:
        return 1
    return int(workerinput.get("workercount") or 1)


def reorder(config, items: list) -> None:
    """Put the last run's failures first (after the shard was picked)."""
    failed = read(file_from_environment(_shard(config)))
    if failed:
        items[:] = order(items, failed, workers(config))


class Recorder:
    """The controlling process's plugin: report the earlier failures as soon as
    they have run, and record this run's failures at the end."""

    def __init__(self, config, path: Path):
        self.config = config
        self.path = path
        self.earlier = read(path)
        self.expected: set[str] | None = None  # the earlier failures collected here
        self.finished: set[str] = set()
        self.failed: list[str] = []
        self.reported = False

    # What will run: the collection itself, or each xdist worker's.
    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, items):
        if getattr(self.config, "workerinput", None) is None:
            self._collected(item.nodeid for item in items)

    @pytest.hookimpl(optionalhook=True)
    def pytest_xdist_node_collection_finished(self, node, ids):
        self._collected(ids)

    def _collected(self, ids) -> None:
        if self.expected is None:
            self.expected = set(self.earlier) & set(ids)

    def pytest_runtest_logreport(self, report):
        if report.failed and report.nodeid not in self.failed:
            self.failed.append(report.nodeid)
        if report.when == "teardown":  # sent after a failed setup too
            self.finished.add(report.nodeid)
            self._maybe_report()

    def _maybe_report(self) -> None:
        if self.reported or not self.expected or not self.expected <= self.finished:
            return
        self.reported = True
        again = [n for n in self.failed if n in self.expected]
        line = (
            f"failfast: the {len(self.expected)} tests that failed last time ran first: "
            f"{len(again)} failed again, {len(self.expected) - len(again)} passed"
        )
        reporter = self.config.pluginmanager.get_plugin("terminalreporter")
        if reporter is not None:
            reporter.write_line("")
            reporter.write_line(line, bold=True, red=bool(again), green=not again)
            for nodeid in again[:50]:
                reporter.write_line(f"  failed again: {nodeid}", red=True)
        summary = os.environ.get("GITHUB_STEP_SUMMARY", "")
        if summary:
            try:
                with open(summary, "a", encoding="utf-8") as fh:
                    fh.write(f"**{line}**\n\n")
                    fh.writelines(f"- `{_markdown_safe(n)}`\n" for n in again[:50])
                    fh.write("\n")
            except OSError:
                pass

    def pytest_sessionfinish(self, session, exitstatus):
        if exitstatus not in (pytest.ExitCode.OK, pytest.ExitCode.TESTS_FAILED):
            return  # interrupted, or no tests ran: keep the earlier list
        try:
            write(self.path, self.failed)
        except OSError as exc:
            print(f"failfast: not recorded ({type(exc).__name__})")


def _markdown_safe(text: str) -> str:
    return re.sub(r"[`\r\n]", "?", text)


def configure(config) -> None:
    """Register the recorder in the controlling process when asked."""
    path = file_from_environment(_shard(config))
    if path is None or getattr(config, "workerinput", None) is not None:
        return
    config.pluginmanager.register(Recorder(config, path), "hoa_failfast_recorder")
