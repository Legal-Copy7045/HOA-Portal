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

The tests a change affects come next (D-CI-HALF, owner 2026-12-21; until then a
separate "Affected tests first" step ran them before the full run, collecting
the suite twice): ``HOA_TEST_AFFECTED_FILE`` names a file of pytest arguments,
one per line, as regression/tools/affected_tests.py prints them (a node id, a
test file or a directory ending in ``/``). After the shard is picked, the tests
they name go right after the last run's failures, whole modules kept together
on one worker's slice (so a module's fixtures are built once), and the
controlling process says how many of them failed as soon as they have all run.
Every test still runs exactly once, in the same job; nothing is left out. A
missing or unreadable file gives the normal order.

The longest tests come next (D-CI-HALF): ``HOA_TEST_SLOW_FILE`` names a list of
the tests that take 30 s or more (core/tests/slow_tests.txt), spread one by one
over the starts of the workers' slices, so none of them starts in the run's last
minutes and keeps every other worker waiting for it. Order only, as above.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
from pathlib import Path

import pytest

ENV = "HOA_TEST_FAILFAST_FILE"
AFFECTED_ENV = "HOA_TEST_AFFECTED_FILE"
SLOW_ENV = "HOA_TEST_SLOW_FILE"
FORMAT = "hoa-failfast/1"
LIMIT = 500
AFFECTED_LIMIT = 20000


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


def _run() -> str:
    """The workflow run and attempt; "" by hand."""
    run = os.environ.get("GITHUB_RUN_ID", "")
    return f"{run}.{os.environ.get('GITHUB_RUN_ATTEMPT', '')}" if run else ""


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


def collected_whole(path: Path | None) -> bool:
    """Whether the run that wrote ``path`` collected every module: a module that did not
    collect ran nothing and is on no list, though pytest may still end with exit 1."""
    if path is None:
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return False
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        return False
    if data.get("run", "") != _run():
        return False  # left by another run: this one never got as far as writing it (#448)
    return data.get("repository", "") == _repository() and data.get("collection_errors") == 0


def write(path: Path, nodeids, collection_errors: int = 0) -> None:
    """Replace the file with these ids (the first ``LIMIT``), atomically, and the number
    of modules that did not collect."""
    unique: list[str] = []
    for nodeid in nodeids:
        if nodeid not in unique:
            unique.append(nodeid)
    data = {
        "format": FORMAT,
        "repository": _repository(),
        "run": _run(),
        "failed": unique[:LIMIT],
        "collection_errors": collection_errors,
    }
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


def read_affected(path: Path | None) -> list[str]:
    """The pytest arguments listed at ``path`` (one per line); [] when there is
    nothing usable."""
    if path is None:
        return []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return []
    out: list[str] = []
    for line in lines:
        arg = line.strip()
        if arg and not arg.startswith(("-", "@", "#")) and arg not in out:
            out.append(arg)
        if len(out) >= AFFECTED_LIMIT:
            break
    return out


def matcher(args):
    """A test-id predicate for pytest arguments: a node id, a file, a directory."""
    ids, files, dirs = set(), set(), []
    for arg in args:
        if "::" in arg:
            ids.add(arg)
        elif arg.endswith("/"):
            dirs.append(arg)
        else:
            files.add(arg)
    dirs_t = tuple(dirs)

    def match(nodeid: str) -> bool:
        if nodeid in ids or nodeid.partition("::")[0] in files:
            return True
        return bool(dirs_t) and nodeid.startswith(dirs_t)

    return match


def _module(item) -> str:
    return item.nodeid.partition("::")[0]


def order(items: list, failed, workers: int = 1, affected=(), slow=()) -> list:
    """``items`` with those whose node id is in ``failed`` first, then those the
    ``affected`` arguments name, then those ``slow`` names: at the start of each
    worker's slice when ``workers`` > 1 (the failures and the slow tests one by
    one, the affected tests a whole module at a time, to the slice with the
    fewest so far; a module larger than a slice's room goes on in the next one, so
    the slices after it still start where a worker starts). Others keep their
    order."""
    wanted = set(failed)
    hit = matcher(affected) if affected else None
    first = [item for item in items if item.nodeid in wanted]
    chosen = {id(item) for item in first}
    near = []
    if hit is not None:
        near = [item for item in items if id(item) not in chosen and hit(item.nodeid)]
        chosen |= {id(item) for item in near}
    long_ = []
    if slow:
        slow_hit = matcher(slow)
        long_ = [item for item in items if id(item) not in chosen and slow_hit(item.nodeid)]
        chosen |= {id(item) for item in long_}
    if not chosen:
        return list(items)
    rest = [item for item in items if id(item) not in chosen]
    if workers <= 1:
        return first + near + long_ + rest
    sizes = chunk_sizes(len(items), workers)
    slices: list[list] = [[] for _ in range(workers)]

    def emptiest() -> int:
        """The slice with the fewest so far, of those with room."""
        return min(range(workers), key=lambda k: (len(slices[k]) >= sizes[k], len(slices[k])))

    for i, item in enumerate(first):
        slices[i % workers].append(item)
    modules: dict[str, list] = {}
    for item in near:
        modules.setdefault(_module(item), []).append(item)
    for group in sorted(modules.values(), key=len, reverse=True):
        while group:
            k = emptiest()
            room = max(1, sizes[k] - len(slices[k]))
            slices[k].extend(group[:room])
            group = group[room:]
    for item in long_:
        slices[emptiest()].append(item)
    out, position = [], 0
    for size, front in zip(sizes, slices, strict=True):
        take = max(0, size - len(front))
        out += front + rest[position : position + take]
        position += take
    return out + rest[position:]


def workers(config) -> int:
    workerinput = getattr(config, "workerinput", None)
    if workerinput is None:
        return 1
    return int(workerinput.get("workercount") or 1)


def affected_from_environment() -> Path | None:
    value = os.environ.get(AFFECTED_ENV, "").strip()
    return Path(value) if value else None


def slow_from_environment() -> Path | None:
    value = os.environ.get(SLOW_ENV, "").strip()
    return Path(value) if value else None


def reorder(config, items: list) -> None:
    """Put the last run's failures first, then the tests the change affects,
    then the longest tests (after the shard was picked)."""
    failed = read(file_from_environment(_shard(config)))
    affected = read_affected(affected_from_environment())
    slow = read_affected(slow_from_environment())
    if failed or affected or slow:
        items[:] = order(items, failed, workers(config), affected, slow)


class Recorder:
    """The controlling process's plugin: report the earlier failures as soon as
    they have run, and record this run's failures at the end."""

    def __init__(self, config, path: Path | None, affected=()):
        self.config = config
        self.path = path
        self.earlier = read(path)
        self.expected: set[str] | None = None  # the earlier failures collected here
        self.finished: set[str] = set()
        self.failed: list[str] = []
        self.skipped: set[str] = set()
        self.collection_errors: set[str] = set()
        self.reported = False
        self.affected_hit = matcher(affected) if affected else None
        self.affected: set[str] | None = None  # the affected tests collected here
        self.affected_reported = False

    # What will run: the collection itself, or each xdist worker's.
    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, items):
        if getattr(self.config, "workerinput", None) is None:
            self._collected(item.nodeid for item in items)

    @pytest.hookimpl(optionalhook=True)
    def pytest_xdist_node_collection_finished(self, node, ids):
        self._collected(ids)

    def _collected(self, ids) -> None:
        ids = list(ids)
        if self.expected is None:
            self.expected = set(self.earlier) & set(ids)
        if self.affected is None and self.affected_hit is not None:
            self.affected = {n for n in ids if n not in self.expected and self.affected_hit(n)}

    def pytest_collectreport(self, report):
        if report.failed:  # under pytest-xdist each worker's collection error comes here
            self.collection_errors.add(report.nodeid)

    def _counts(self, ids: set[str], failed: list[str]) -> str:
        skipped = len((ids & self.skipped) - set(failed))
        passed = len(ids) - len(failed) - skipped
        return f"{passed} passed" + (f", {skipped} skipped" if skipped else "")

    def pytest_runtest_logreport(self, report):
        if getattr(report, "skipped", False):
            self.skipped.add(report.nodeid)
        if report.failed and report.nodeid not in self.failed:
            self.failed.append(report.nodeid)
        if report.when == "teardown":  # sent after a failed setup too
            self.finished.add(report.nodeid)
            self._maybe_report()
            self._maybe_report_affected()

    def _maybe_report(self) -> None:
        if self.reported or not self.expected or not self.expected <= self.finished:
            return
        self.reported = True
        again = [n for n in self.failed if n in self.expected]
        line = (
            f"failfast: the {len(self.expected)} tests that failed last time ran first: "
            f"{len(again)} failed again, {self._counts(self.expected, again)}"
        )
        self._say(line, again, "failed again")

    def _maybe_report_affected(self) -> None:
        if self.affected_reported or not self.affected or not self.affected <= self.finished:
            return
        self.affected_reported = True
        failed = [n for n in self.failed if n in self.affected]
        line = (
            f"affected: the {len(self.affected)} tests this change affects ran next: "
            f"{len(failed)} failed, {self._counts(self.affected, failed)}"
        )
        self._say(line, failed, "failed")

    def _say(self, line: str, again: list[str], label: str) -> None:
        reporter = self.config.pluginmanager.get_plugin("terminalreporter")
        if reporter is not None:
            reporter.write_line("")
            reporter.write_line(line, bold=True, red=bool(again), green=not again)
            for nodeid in again[:50]:
                reporter.write_line(f"  {label}: {nodeid}", red=True)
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
        if self.path is None:
            return
        if exitstatus not in (pytest.ExitCode.OK, pytest.ExitCode.TESTS_FAILED):
            return  # interrupted, or no tests ran: keep the earlier list
        try:
            write(self.path, self.failed, len(self.collection_errors))
        except OSError as exc:
            print(f"failfast: not recorded ({type(exc).__name__})")
            with contextlib.suppress(OSError):  # an older list must not pass for this run's
                self.path.unlink(missing_ok=True)


def _markdown_safe(text: str) -> str:
    return re.sub(r"[`\r\n]", "?", text)


def configure(config) -> None:
    """Register the recorder in the controlling process when asked."""
    path = file_from_environment(_shard(config))
    affected = read_affected(affected_from_environment())
    if (path is None and not affected) or getattr(config, "workerinput", None) is not None:
        return
    config.pluginmanager.register(Recorder(config, path, affected), "hoa_failfast_recorder")
