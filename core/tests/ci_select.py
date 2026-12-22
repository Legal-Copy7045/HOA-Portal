"""What a pull request's test run leaves for the weekly run (D-CI-HALF, owner 2026-12-21).

The weekly Sunday run, a manual run and the release readiness run set none of the
variables below, so they run every test. On a pull request, CI's job "changes"
decides, and the tests left out are **deselected** (pytest reports them as
deselected, with a line saying why), never skipped: a skipped test is not a passed
test (the owner's standing rule).

* ``HOA_TEST_DEMO_UNCHANGED=1``: the change touches no demo or seed code (group
  ``demo`` of .github/changes.yaml), so the tests marked ``demo_rebuild`` (each
  re-runs the whole demo seed to test the demo tooling itself, 100 to 220 s each)
  are left for the weekly run, except one that failed on the last run. Every other
  test that reads the demo keeps reading the run's one shared seed (core/tests/seeded_copy.py).
* ``HOA_TEST_SAMPLE=<salt>``: a builder's pull request (never a release pull
  request: those run every page) that touches none of the sweeps' own code (group
  ``sweeps``) runs about a quarter of the cases of each test marked ``page_sweep``
  (how pages read and count: the mode switch, lot-number wording, the waiting
  strip), picked by a hash of the salt and the test id, so each push samples
  other pages, plus, for a sweep whose cases are pages (``page_sweep(by_page=True)``:
  the mode switch and lot-number wording), every case whose page's view belongs to
  an app the change touches (``HOA_TEST_SAMPLE_APPS``, comma-separated app folders);
  the waiting strip's cases are personas, sampled by the hash alone. A case that failed
  on the last run is always kept (on the owner's PC by the failure list; GitHub's runners
  keep none, so there the salt is the pull request's number and the sample never changes).
  A sweep's own guard
  (an unparametrized test, e.g. ``test_the_sweep_has_its_pages``) always runs.

Access, money, append-only and audit tests are never marked: they always run.
"""

from __future__ import annotations

import os
import zlib

import pytest

DEMO_ENV = "HOA_TEST_DEMO_UNCHANGED"
SAMPLE_ENV = "HOA_TEST_SAMPLE"
APPS_ENV = "HOA_TEST_SAMPLE_APPS"
# One case in SAMPLE_EVERY is kept.
SAMPLE_EVERY = 4

MARKERS = (
    "demo_rebuild: re-runs the whole demo seed to test the demo tooling; on a pull "
    "request only when demo or seed code changes (core/tests/ci_select.py)",
    "page_sweep: one case per page or persona of a presentation sweep; sampled on a "
    "builder's pull request, every case weekly and on release pull requests "
    "(core/tests/ci_select.py)",
)


class _Relay:
    """Under pytest-xdist the workers collect: the first worker's lines go to the
    controlling process (``workeroutput``), which prints them in its summary."""

    def __init__(self, config):
        self.config = config

    def pytest_sessionfinish(self, session):
        workeroutput = getattr(self.config, "workeroutput", None)
        if workeroutput is not None:
            workeroutput["hoa_ci_select"] = summary_lines(self.config)

    @pytest.hookimpl(optionalhook=True)
    def pytest_testnodedown(self, node, error):
        lines = (getattr(node, "workeroutput", None) or {}).get("hoa_ci_select") or []
        if lines and not summary_lines(self.config):
            self.config._hoa_ci_select_lines = list(lines)


def configure(config) -> None:
    for line in MARKERS:
        config.addinivalue_line("markers", line)
    config.pluginmanager.register(_Relay(config), "hoa_ci_select_relay")


def _flag(name: str) -> bool:
    return os.environ.get(name, "").strip() in ("1", "true", "yes")


def sample_salt() -> str:
    return os.environ.get(SAMPLE_ENV, "").strip()


def sample_apps() -> set[str]:
    return {a.strip() for a in os.environ.get(APPS_ENV, "").split(",") if a.strip()}


def keep_sample(nodeid: str, salt: str) -> bool:
    """The salt's quarter of the cases: the same answer for the same salt and id."""
    return zlib.crc32(f"{salt}\0{nodeid}".encode()) % SAMPLE_EVERY == 0


_PAGE_APPS: dict[str, str] | None = None


def page_apps() -> dict[str, str]:
    """URL name -> the app folder its view lives in (``finance.views`` -> finance)."""
    global _PAGE_APPS
    if _PAGE_APPS is None:
        from django.urls import URLPattern, URLResolver, get_resolver

        found: dict[str, str] = {}

        def walk(patterns):
            for p in patterns:
                if isinstance(p, URLResolver):
                    walk(p.url_patterns)
                elif isinstance(p, URLPattern) and p.name:
                    callback = getattr(p.callback, "view_class", p.callback)
                    module = getattr(callback, "__module__", "") or ""
                    found.setdefault(p.name, module.partition(".")[0])

        walk(get_resolver().url_patterns)
        _PAGE_APPS = found
    return _PAGE_APPS


def _case(item) -> str:
    """A parametrized case's id (``name[...]`` -> ``...``), or ''."""
    callspec = getattr(item, "callspec", None)
    return getattr(callspec, "id", "") if callspec is not None else ""


def _by_page(item) -> bool:
    """A sweep whose case ids are URL names (``page_sweep(by_page=True)``); the
    waiting strip's are persona-mode ids and are sampled by the hash alone."""
    marker = item.get_closest_marker("page_sweep")
    return bool(marker is not None and getattr(marker, "kwargs", {}).get("by_page"))


def _touches(case: str, apps: set[str]) -> bool:
    if not apps or not case:
        return False
    for part in case.split("-"):
        name = part.partition("?")[0]
        app = page_apps().get(name)
        if app and app in apps:
            return True
    return False


def failed_last_time(config) -> set[str]:
    """The failures the last run recorded (failfast.py): never left out, or a push
    could turn a pull request green by leaving out what just failed."""
    from core.tests import failfast

    return set(failfast.read(failfast.file_from_environment(failfast._shard(config))))


def select(config, items: list) -> list[str]:
    """Deselect what this pull request leaves for the weekly run; the summary lines."""
    lines: list[str] = []
    drop: list = []
    failed = failed_last_time(config) if _flag(DEMO_ENV) or sample_salt() else set()
    if _flag(DEMO_ENV):
        demo = [
            item
            for item in items
            if item.get_closest_marker("demo_rebuild") and item.nodeid not in failed
        ]
        if demo:
            drop += demo
            lines.append(
                f"demo-rebuild: {len(demo)} tests that re-run the whole demo seed are left for "
                "the weekly run (this change touches no demo or seed code)"
            )
    salt = sample_salt()
    if salt:
        apps = sample_apps()
        cases = [
            item
            for item in items
            if item.get_closest_marker("page_sweep") and _case(item) and item not in drop
        ]
        sampled = [
            item
            for item in cases
            if item.nodeid not in failed
            and not keep_sample(item.nodeid, salt)
            and not (_by_page(item) and _touches(_case(item), apps))
        ]
        if sampled:
            drop += sampled
            lines.append(
                f"sampled: {len(cases) - len(sampled)} of {len(cases)} page-sweep cases run on "
                f"this pull request (a quarter, the last failures, plus the pages of "
                f"{', '.join(sorted(apps)) or 'no app'}); the other {len(sampled)} run weekly "
                "and on release pull requests"
            )
    if drop:
        gone = {id(item) for item in drop}
        config.hook.pytest_deselected(items=drop)
        items[:] = [item for item in items if id(item) not in gone]
    config._hoa_ci_select_lines = lines  # read in the terminal summary
    return lines


def summary_lines(config) -> list[str]:
    return list(getattr(config, "_hoa_ci_select_lines", []))
