"""What a pull request's test run leaves for the weekly run (D-CI-HALF, owner 2026-12-21;
core/tests/ci_select.py): deselected, never skipped; nothing without the variables (the
weekly, manual and readiness runs); never an access, money or audit test."""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from core.tests import ci_select

ROOT = Path(__file__).resolve().parents[2]


class _Item:
    def __init__(self, nodeid, marker=None, case="", **kwargs):
        self.nodeid = nodeid
        self._marker = marker
        self._kwargs = kwargs
        self.callspec = SimpleNamespace(id=case) if case else None

    def get_closest_marker(self, name):
        return SimpleNamespace(kwargs=self._kwargs) if name == self._marker else None


def _config():
    seen = []
    return SimpleNamespace(
        hook=SimpleNamespace(pytest_deselected=lambda items: seen.extend(items))
    ), seen


def _items():
    items = [_Item(f"a/tests/test_a.py::test_{i}") for i in range(20)]
    items += [_Item("community/tests/test_demo_datasets.py::test_seed", "demo_rebuild")]
    items += [_Item("core/tests/test_x_sweep.py::test_the_sweep_has_its_pages", "page_sweep")]
    items += [
        _Item(f"core/tests/test_x_sweep.py::test_page[p{i}]", "page_sweep", f"p{i}", by_page=True)
        for i in range(400)
    ]
    items += [
        _Item(f"core/tests/test_w_sweep.py::test_persona[p{i}-home]", "page_sweep", f"p{i}-home")
        for i in range(40)
    ]
    return items


@pytest.fixture
def no_env(monkeypatch):
    for name in (
        ci_select.DEMO_ENV,
        ci_select.SAMPLE_ENV,
        ci_select.APPS_ENV,
        "HOA_TEST_FAILFAST_FILE",
    ):
        monkeypatch.delenv(name, raising=False)


def test_without_the_variables_every_test_runs(no_env):
    """The weekly Sunday run, a manual run and the readiness run set nothing."""
    config, seen = _config()
    items = _items()
    before = list(items)
    assert ci_select.select(config, items) == []
    assert items == before and seen == []
    assert ci_select.summary_lines(config) == []


def test_the_demo_rebuild_tests_are_deselected_when_demo_code_is_unchanged(no_env, monkeypatch):
    monkeypatch.setenv(ci_select.DEMO_ENV, "1")
    config, seen = _config()
    items = _items()
    lines = ci_select.select(config, items)
    assert [i.nodeid for i in seen] == ["community/tests/test_demo_datasets.py::test_seed"]
    assert all(i.nodeid != seen[0].nodeid for i in items)
    assert len(items) == len(_items()) - 1
    assert "1 tests that re-run the whole demo seed" in lines[0]


def test_a_sample_keeps_a_quarter_of_the_cases_and_every_guard(no_env, monkeypatch):
    monkeypatch.setenv(ci_select.SAMPLE_ENV, "abc123")
    config, seen = _config()
    items = _items()
    ci_select.select(config, items)
    kept = [i for i in items if i.callspec is not None]
    assert 70 < len(kept) < 150  # about a quarter of 440
    ids = {i.nodeid for i in items}
    assert "core/tests/test_x_sweep.py::test_the_sweep_has_its_pages" in ids  # its guard
    assert all(f"a/tests/test_a.py::test_{i}" in ids for i in range(20))  # unmarked: all
    assert "community/tests/test_demo_datasets.py::test_seed" in ids  # only DEMO_ENV drops it
    assert len(seen) + len(kept) == 440
    # The same salt picks the same cases; another salt picks others.
    again = _items()
    ci_select.select(_config()[0], again)
    assert {i.nodeid for i in again} == ids
    monkeypatch.setenv(ci_select.SAMPLE_ENV, "def456")
    other = _items()
    ci_select.select(_config()[0], other)
    assert {i.nodeid for i in other} != ids
    assert "page-sweep cases run on this pull request" in ci_select.summary_lines(config)[0]


def test_a_sweep_case_that_failed_last_time_is_never_sampled_away(no_env, monkeypatch, tmp_path):
    """0.156.0 review SIR-504: else the next push turns green without its failure."""
    from core.tests import failfast

    monkeypatch.setenv(ci_select.SAMPLE_ENV, "abc123")
    monkeypatch.setenv("GITHUB_REPOSITORY", "example/portal")
    items = _items()
    config, seen = _config()
    ci_select.select(config, items)
    dropped = seen[0].nodeid
    store = tmp_path / "pr-7.json"
    monkeypatch.setenv("HOA_TEST_FAILFAST_FILE", str(store))
    failfast.write(store, [dropped])
    items = _items()
    ci_select.select(_config()[0], items)
    assert dropped in {i.nodeid for i in items}


def test_a_demo_rebuild_test_that_failed_last_time_still_runs(no_env, monkeypatch, tmp_path):
    """PR 453 review: a fix that removes the last demo change must not hide the failure."""
    from core.tests import failfast

    monkeypatch.setenv(ci_select.DEMO_ENV, "1")
    monkeypatch.setenv("GITHUB_REPOSITORY", "example/portal")
    store = tmp_path / "pr-7.json"
    monkeypatch.setenv("HOA_TEST_FAILFAST_FILE", str(store))
    failed = "community/tests/test_demo_datasets.py::test_seed"
    failfast.write(store, [failed])
    items = [*_items(), _Item("community/tests/test_commands.py::test_other", "demo_rebuild")]
    config, seen = _config()
    ci_select.select(config, items)
    assert failed in {i.nodeid for i in items}
    assert [i.nodeid for i in seen] == ["community/tests/test_commands.py::test_other"]


def test_the_pages_of_a_changed_app_are_always_kept(no_env, monkeypatch):
    monkeypatch.setenv(ci_select.SAMPLE_ENV, "abc123")
    monkeypatch.setenv(ci_select.APPS_ENV, "finance")
    monkeypatch.setattr(ci_select, "_PAGE_APPS", {f"p{i}": "finance" for i in range(0, 400, 2)})
    items = _items()
    ci_select.select(_config()[0], items)
    ids = {i.nodeid for i in items}
    assert all(f"core/tests/test_x_sweep.py::test_page[p{i}]" in ids for i in range(0, 400, 2))
    assert any(f"core/tests/test_x_sweep.py::test_page[p{i}]" not in ids for i in range(1, 400, 2))
    # Persona cases are sampled by the hash alone, whatever their ids look like (SIR-506).
    personas = [i for i in items if "test_w_sweep" in i.nodeid]
    assert len(personas) < 30


def test_the_page_apps_map_names_their_view_app(db):
    apps = ci_select.page_apps()
    assert apps["my_items"] == "core"
    assert len(apps) > 300


def test_nothing_is_skipped_only_deselected():
    text = (ROOT / "core/tests/ci_select.py").read_text()
    assert "pytest.skip" not in text and "add_marker(pytest.mark.skip" not in text
    assert "pytest_deselected" in text


# --- What carries the markers -----------------------------------------------------------------

DEMO_REBUILD = {
    "community/tests/test_demo_datasets.py": "test_naming_oak_creek_gives_the_same_data",
    "community/tests/test_demo_kept_config.py": "test_oak_creek_with_kept_config_does_not_clobber",
    "community/tests/test_commands.py": "test_seed_demo_after_bootstrap_fills_only_free_offices",
    "core/tests/test_seeded_copy.py": "test_a_module_copy_holds_what_its_own_seed_would",
    "operations/tests/test_vendor_onboarding_demo.py": "test_oak_creek_seeds_every_onboarding",
    "community/tests/test_demo_attach.py": '"oak_creek", marks=pytest.mark.demo_rebuild',
}
PAGE_SWEEPS = (
    "core/tests/test_waiting_strip_sweep.py",
    "core/tests/test_mode_switch_sweep.py",
    "core/tests/test_addresses_sweep.py",
)


def _marked(marker: str) -> set[str]:
    found = set()
    for path in ROOT.rglob("test_*.py"):
        rel = str(path.relative_to(ROOT))
        if rel.startswith((".venv/", "node_modules/")) or rel == "core/tests/test_ci_select.py":
            continue
        if f"pytest.mark.{marker}" in path.read_text(encoding="utf-8"):
            found.add(rel)
    return found


def test_only_the_demo_tooling_tests_are_marked_demo_rebuild():
    assert _marked("demo_rebuild") == set(DEMO_REBUILD)
    for rel, name in DEMO_REBUILD.items():
        assert name in (ROOT / rel).read_text(), rel
    # The money path's seeded rebuild keeps running on every pull request.
    assert "demo_rebuild" not in (ROOT / "ledger/tests/test_allocation.py").read_text()


def test_only_the_presentation_sweeps_are_marked_page_sweep():
    assert _marked("page_sweep") == set(PAGE_SWEEPS)
    for rel in PAGE_SWEEPS:
        text = (ROOT / rel).read_text()
        # On the parametrized sweep only: each module's own guard always runs.
        assert (
            len(re.findall(r"@pytest\.mark\.page_sweep.*\n@pytest\.mark\.parametrize", text)) >= 1
        )
        assert text.count("@pytest.mark.page_sweep") == text.count("@pytest.mark.parametrize")
        by_page = "page_sweep(by_page=True)" in text
        assert by_page == (rel != "core/tests/test_waiting_strip_sweep.py"), rel


def test_ci_samples_only_a_builders_pull_request_and_never_the_weekly_run():
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    env = ci["jobs"]["test-shard"]["env"]
    sample = env["HOA_TEST_SAMPLE"]
    assert "github.event_name == 'pull_request'" in sample
    assert "needs.changes.outputs.release_pr != 'true'" in sample  # release PRs: every page
    assert "needs.changes.outputs.sweeps != 'true'" in sample
    # No failure list on GitHub's runners: one salt a pull request, so a failing case stays in.
    assert "contains(needs.changes.outputs.test_runner, 'hoa-local') && " in sample
    assert "|| format('pr-{0}', github.event.pull_request.number)" in sample
    demo = env["HOA_TEST_DEMO_UNCHANGED"]
    assert "github.event_name == 'pull_request'" in demo
    assert "needs.changes.outputs.demo != 'true'" in demo
    outputs = ci["jobs"]["changes"]["outputs"]
    for name in ("demo", "sweeps", "release_pr", "apps"):
        assert outputs[name] == f"${{{{ steps.c.outputs.{name} }}}}"
