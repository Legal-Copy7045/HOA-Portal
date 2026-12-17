"""A pull request's walk covers only what it changes; the whole walk runs nightly (D-WALK-NIGHTLY,
owner 2026-12-15: "Do full walks overnight"; "Only the areas it changes"). The plan
(regression/walk_scope.py), the scoped gate (walk_baseline.gate), the morning list and the
night's kept results (.github/scripts/nightly_walk.py), and the CI and nightly workflows."""

from __future__ import annotations

import json
import re
import shutil
import subprocess  # nosec B404 - node --check and the workflow step only
from pathlib import Path

import pytest
import yaml

from regression import walk_baseline, walk_scope
from regression.tests.test_nightly_walkthrough import _decide, nightly_walk

ROOT = Path(__file__).resolve().parents[2]
VIEWS = {"arc/views.py", "ledger/views.py", "governance/agenda_views.py"}


def _plan(*files):
    return walk_scope.plan(list(files), view_files=VIEWS)


# --- the plan -----------------------------------------------------------------------------------


def test_a_changed_view_module_walks_its_own_pages_and_nothing_else():
    plan = _plan("arc/views.py")
    assert plan["modules"] == ["arc/views.py"] and plan["flow_modules"] == ["arc/views.py"]
    assert plan["apps"] == [] and not plan["home"] and not plan["guides"]


@pytest.mark.parametrize(
    "path",
    [
        "arc/tests/test_x.py",
        "docs/claude/development.md",
        "CHANGELOG.md",
        "VERSION",
        "regression/ids/unit.yaml",
        "regression/catalogue/arc.yaml",
        "templates/email/arc_decided.txt",
        "core/scoping_allowlist.yaml",
        ".github/workflows/ci.yml",
    ],
)
def test_tests_docs_ids_and_emails_walk_nothing(path):
    plan = walk_scope.full_scope(_plan(path))
    assert plan["pages"] == [] and plan["flows"] == [] and not plan["guides"]


@pytest.mark.parametrize(
    "path",
    [
        "static/css/site.css",
        "static/js/multi-picker.js",
        "templates/base.html",
        "templates/partials/_nav.html",
        "core/navigation.py",
        "ledger/templatetags/money.py",
        "requirements/base.txt",
        "community/demo_people.py",
    ],
)
def test_shared_files_walk_every_roles_home_page_only_the_nightly_walk_does_the_rest(path):
    # Owner 2026-12-15 (card): "Only the areas it changes", not every page for site-wide styles.
    plan = walk_scope.full_scope(_plan(path))
    assert plan["home"] and plan["pages"] == ["^$"] and plan["flows"] == []


def test_the_walks_own_tools_walk_the_home_pages_and_the_flows_tools_every_flow():
    assert _plan("regression/layout_rules.js")["home"]
    every = _plan("regression/flows/lib.js")["flows"]
    assert set(every) == set(walk_scope.flow_keys()) and len(every) >= 10


@pytest.mark.parametrize(
    "path",
    [
        "regression/run.py",
        "regression/walk_baseline.py",
        "regression/walkthrough.js",
        "regression/walk_rules.js",
        "regression/layout_rules.js",
        "regression/package-lock.json",
    ],
)
def test_the_walks_own_tools_run_every_flow(path):
    """Owner 2026-12-16 ("yes"): the flow runner (run.py) and the walk's checks
    live in the walk's tools, so a change to them runs every flow."""
    plan = _plan(path)
    assert plan["home"] and set(plan["flows"]) == set(walk_scope.flow_keys())


def test_a_flows_own_files_run_that_flow():
    assert _plan("regression/flows/arc.flow.js")["flows"] == ["arc"]
    assert _plan("regression/flows/scene_live_meeting.py")["flows"] == ["live_meeting"]


def test_the_guides_files_turn_on_the_guide_checks_only():
    plan = _plan("regression/guide_shots.yaml")
    assert plan["guides"] and plan["modules"] == [] and not plan["home"]
    assert _plan("community/guide_files/owners.txt")["guides"]


def test_a_template_walks_the_views_that_use_it_through_includes():
    sources = {
        "templates/arc/_box.html": "<p>box</p>",
        "templates/arc/detail.html": '{% include "arc/_box.html" %}',
        "arc/views.py": 'render(request, "arc/detail.html", {})',
        "core/views.py": "nothing here",
    }
    assert walk_scope.users_of_template("arc/_box.html", sources) == {"arc/views.py"}
    assert walk_scope.users_of_template("arc/missing.html", sources) == set()


def test_a_non_view_module_walks_the_view_modules_that_import_it_directly():
    sources = {
        "arc/services.py": "x = 1",
        "arc/views.py": "from . import services\n",
        "ledger/views.py": "from arc.services import x\n",
        "governance/agenda_views.py": "import arc.servicesx\n",
        "core/navigation.py": "from arc import services\n",
    }
    views, shared = walk_scope.importers("arc/services.py", sources, VIEWS)
    assert views == {"arc/views.py", "ledger/views.py"} and shared


def test_a_module_no_view_imports_walks_nothing_now(monkeypatch):
    monkeypatch.setattr(
        walk_scope, "_sources", lambda: {"ledger/tasks.py": "", "ledger/views.py": ""}
    )
    plan = _plan("ledger/tasks.py")
    assert plan["modules"] == [] and plan["apps"] == []
    assert "nightly walk covers it" in plan["why"][0]


def test_django_routes_become_javascript_patterns():
    assert (
        walk_scope.to_js(r"^arc/(?P<pk>[0-9]+)/(?P<pk>[0-9]+)/\Z")
        == r"^arc/(?:[0-9]+)/(?:[0-9]+)/$"
    )


def test_every_route_is_found_and_is_a_valid_javascript_pattern(tmp_path):
    routes = walk_scope.routes()
    assert len(routes) > 500
    assert {r["app"] for r in routes} >= {"arc", "ledger", "governance", "core", "community"}
    arc = [r for r in routes if r["file"] == "arc/views.py"]
    assert arc and any(re.match(r["regex"], "arc/12/") for r in arc)
    if shutil.which("node") is None:
        pytest.skip("node not installed")
    script = tmp_path / "check.js"
    script.write_text(
        "const ps = JSON.parse(require('fs').readFileSync(process.argv[2], 'utf8'));"
        "for (const p of ps) new RegExp(p);",
        encoding="utf-8",
    )
    data = tmp_path / "patterns.json"
    data.write_text(json.dumps([r["regex"] for r in routes]), encoding="utf-8")
    done = subprocess.run(["node", str(script), str(data)], capture_output=True, text=True)  # nosec B603 B607
    assert done.returncode == 0, done.stderr


def test_the_full_scope_adds_the_home_page_and_the_flows_that_open_a_changed_page():
    scope = walk_scope.full_scope(walk_scope.plan(["arc/views.py"]))
    assert "^$" in scope["pages"] and len(scope["pages"]) > 5
    assert "arc" in scope["flows"]
    assert "live_meeting" not in scope["flows"]


def test_walkthrough_js_reads_the_scope_and_opens_only_pages_in_it():
    js = (ROOT / "regression" / "walkthrough.js").read_text(encoding="utf-8")
    assert "process.env.WALK_SCOPE" in js
    assert "if (!inScope(p))" in js and "linksOf(" in js
    assert "!ONLY.length && !SCOPE" in js  # no board effort pass in a scoped walk
    if shutil.which("node"):
        done = subprocess.run(  # nosec B603 B607 - node --check on the repository's own file
            ["node", "--check", "regression/walkthrough.js"], cwd=ROOT
        )
        assert done.returncode == 0


# --- the scoped gate ----------------------------------------------------------------------------


def _write(tmp_path, rows):
    path = tmp_path / "walkthrough-checks.json"
    results = [
        {"id": f"WALK-{n:04d}", "check": c, "status": s, "detail": ""}
        for n, (c, s) in enumerate(rows, 1)
    ]
    path.write_text(json.dumps({"results": results}), encoding="utf-8")
    return path


def _night(tmp_path, failing):
    path = tmp_path / "latest.json"
    path.write_text(
        json.dumps({"not_passing": [{"check": c, "status": "fail"} for c in failing]}),
        encoding="utf-8",
    )
    return path


OLD = "board desktop: /finance/bank-feed/ buttons keep a gap above the next section"
NEW = "board phone: /arc/{id}/ buttons keep a gap above the next section"


def test_a_scoped_walk_stops_only_on_what_the_change_brings(tmp_path):
    results = _write(tmp_path, [(OLD, "fail"), (NEW, "fail"), ("flow: ARC request", "pass")])
    night = _night(tmp_path, [OLD])
    stops = walk_baseline.gate(results, night, scoped=True)
    assert stops == []  # a layout finding is low (D-WALK-LOWS): listed, not a stop
    assert walk_baseline.lows(results, night) == [NEW]
    assert walk_baseline.already(results, night) == [OLD]
    # The whole walk's gate stops on no layout failure (D-WALK-LOWS): it lists the new one.
    assert walk_baseline.gate(results, night, scoped=False) == []
    assert walk_baseline.lows(results, night) == [NEW]


def test_a_scoped_walk_always_stops_on_a_flow_that_never_reported(tmp_path):
    results = _write(tmp_path, [("flows: arc ran", "fail")])
    assert walk_baseline.gate(results, _night(tmp_path, ["flows: arc ran"]), scoped=True) == [
        "missing: flows: arc ran"
    ]


def test_with_nothing_to_compare_every_failure_is_the_releases(tmp_path):
    results = _write(tmp_path, [(OLD, "fail")])
    assert walk_baseline.gate(results, tmp_path / "none.json", scoped=True) == []
    assert walk_baseline.lows(results, tmp_path / "none.json") == [OLD]
    errors = _write(tmp_path, [("board desktop: /arc/ has no console or CSP errors", "fail")])
    assert walk_baseline.gate(errors, tmp_path / "none.json", scoped=True) == [
        "fails: board desktop: /arc/ has no console or CSP errors"
    ]


def test_the_reference_is_last_nights_walk_when_there_is_one(tmp_path, monkeypatch):
    monkeypatch.setenv("WALK_REFERENCE", str(tmp_path / "missing.json"))
    assert walk_baseline.reference() == walk_baseline.BASELINE
    night = _night(tmp_path, [])
    monkeypatch.setenv("WALK_REFERENCE", str(night))
    assert walk_baseline.reference() == night


# --- the nightly walk: kept results and the morning list ----------------------------------------


def test_the_night_keeps_names_and_statuses_only_and_the_one_before(tmp_path):
    results = tmp_path / "walkthrough-checks.json"
    rows = [
        {"id": "WALK-1", "check": OLD, "status": "fail", "detail": "Page text for a person"},
        {"id": "WALK-2", "check": "flow: ARC request", "status": "pass", "detail": ""},
        {"id": "WALK-3", "check": "baseline: no new failures", "status": "warn", "detail": ""},
    ]
    results.write_text(json.dumps({"results": rows}), encoding="utf-8")
    store = tmp_path / "store"
    nightly_walk.keep("a" * 40, store, results)
    nightly_walk.keep("b" * 40, store, results)
    latest = json.loads((store / "latest.json").read_text(encoding="utf-8"))
    assert latest["commit"] == "b" * 9 and (store / "previous.json").is_file()
    assert latest["not_passing"] == [{"check": OLD, "status": "fail"}]
    assert "Page text" not in (store / "latest.json").read_text(encoding="utf-8")
    assert nightly_walk.keep("c" * 40, None, results) is None  # GitHub's runner keeps nothing


def test_the_results_live_beside_the_markers_not_among_them(tmp_path):
    markers = tmp_path / "_hoa_nightly_walk" / "legal-copy7045_hoa-portal"
    assert nightly_walk.results_dir(markers).parent == markers.parent
    assert nightly_walk.results_dir(None) is None


def test_the_morning_list_groups_by_page_new_first_then_still_failing_then_fixed():
    before = {
        "not_passing": [
            {"check": OLD, "status": "fail"},
            {"check": "owner phone: /my-home/ every icon draws", "status": "fail"},
        ]
    }
    now = {
        "commit": "abc1234",
        "date": "2026-12-16 07:58",
        "not_passing": [
            {"check": OLD, "status": "fail"},
            {"check": OLD.replace("desktop", "phone"), "status": "fail"},
            {"check": "flow: Live meeting", "status": "fail"},
            {"check": "dark phone: owner /voting/ color contrast", "status": "warn"},
        ],
    }
    lines = nightly_walk.morning(now, before)
    assert lines[0].startswith("Morning list: whole walk of main abc1234")
    assert lines[1] == "3 failing check(s) on 1 page(s); 2 new since the night before, 1 fixed."
    new = lines.index("New since the night before:")
    still = lines.index("Still failing:")
    fixed = lines.index("Fixed since the night before:")
    assert new < still < fixed
    assert (
        "- /finance/bank-feed/ buttons keep a gap above the next section (board phone)"
        in lines[new:still]
    )
    assert "- flow: Live meeting" in lines[new:still]
    assert "- /my-home/ every icon draws (owner phone)" in lines[fixed:]


def test_the_morning_list_without_an_earlier_night_lists_everything():
    lines = nightly_walk.morning({"not_passing": [{"check": OLD, "status": "fail"}]}, None)
    assert "no earlier night to compare with" in lines[1] and "Failing:" in lines


def test_the_morning_list_line_for_retried_flows_waits_for_a_workflow_release():
    """D-WALK-LOWS: nightly_walk.py's line for flows that passed only when retried ships with the
    next release that changes workflow files (0.120.2 left .github/ alone so its CI ran on
    Bruce); until then warnings stay off the morning list as before."""
    night = {
        "not_passing": [
            {"check": "flow retried: Live meeting", "status": "warn"},
            {"check": "dark phone: owner /directory/ color contrast", "status": "warn"},
        ]
    }
    lines = nightly_walk.morning(night, None)
    assert not any("dark phone" in line for line in lines)
    roadmap = (ROOT / "docs" / "claude" / "roadmap.md").read_text()
    assert "flow retried: " in roadmap and "nightly_walk.py" in roadmap


def test_a_long_morning_list_is_cut():
    many = {
        "not_passing": [
            {"check": f"board desktop: /p{n}/ every icon draws", "status": "fail"}
            for n in range(200)
        ]
    }
    lines = nightly_walk.morning(many, None)
    assert len(lines) == nightly_walk.MORNING_LINES + 1 and "more lines in the report" in lines[-1]


# --- the workflows ------------------------------------------------------------------------------


def _ci_walk():
    return yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())["jobs"]["walk"]


def test_ci_walks_only_pull_requests_and_branch_runs_with_their_scope():
    job = _ci_walk()
    assert "github.event_name == 'pull_request'" in job["if"]
    assert "github.ref != 'refs/heads/main'" in job["if"]  # main's weekly run: the nightly walks it
    checkout = next(
        s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/checkout@")
    )
    assert checkout["with"]["fetch-depth"] == 0
    walk = next(s for s in job["steps"] if s.get("id") == "walk")
    assert (
        walk["env"]["WALK_SCOPE_BASE"]
        == "${{ github.event.pull_request.base.sha || 'origin/main' }}"
    )
    names = [s.get("name", "") for s in job["steps"]]
    ref = next(i for i, n in enumerate(names) if n.startswith("Last night's walk"))
    assert ref < names.index(walk["name"])
    assert "nightly_walk.py reference" in job["steps"][ref]["run"]


@pytest.mark.parametrize(
    "event, hour, go",
    [
        ("schedule", "06", "true"),
        ("schedule", "11", "true"),
        ("schedule", "04", "false"),
        ("schedule", "21", "false"),  # GitHub started it in the day's release hours
        ("workflow_dispatch", "21", "true"),  # by hand (or the 06:30 UTC task): always
    ],
)
def test_a_schedule_github_starts_late_is_skipped(tmp_path, event, hour, go):
    code, values = _decide(tmp_path, event=event, hour=hour)
    assert code == 0 and values["go"] == go
    if go == "false":
        assert "pc" not in values


def test_the_night_keeps_its_results_and_writes_the_morning_list_before_the_artifact_check():
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "nightly-walkthrough.yml").read_text())
    job = wf["jobs"]["walkthrough"]
    assert job["if"] == "needs.where.outputs.go == 'true'"
    step = next(s for s in job["steps"] if "nightly_walk.py artifact" in s.get("run", ""))
    lines = step["run"].strip().splitlines()
    assert lines[0].endswith("nightly_walk.py keep") and lines[1].endswith(
        "nightly_walk.py morning"
    )


def _scoped_stage(monkeypatch, scope):
    from regression import run

    monkeypatch.setattr(run.shutil, "which", lambda _name: "/usr/bin/node")
    monkeypatch.setattr(run, "walk_scope_plan", lambda st: scope)
    opened = []
    monkeypatch.setattr(run, "_demo_site", lambda st, **kw: opened.append(kw) and None)
    st = run.Stage.__new__(run.Stage)
    added = []
    st.add = lambda check, status, detail="", evidence="": added.append((check, status))
    run.stage_walkthrough(st)
    return added, opened


def test_a_pull_requests_walk_crawls_no_pages_unless_asked(monkeypatch):
    """D-WALK-LOWS (owner 2026-12-16): the page crawl is the nightly walk's only; a pull
    request's walk runs its flows and guide checks. WALK_CRAWL=on crawls the scope's pages."""
    monkeypatch.delenv("WALK_CRAWL", raising=False)
    pages_only = {"pages": ["/arc/"], "flows": [], "guides": False}
    added, opened = _scoped_stage(monkeypatch, pages_only)
    assert added == [("walk scope: something to walk", "pass")] and not opened
    _added, opened = _scoped_stage(monkeypatch, {**pages_only, "flows": ["arc"]})
    assert len(opened) == 1  # the flows still walk
    monkeypatch.setenv("WALK_CRAWL", "on")
    _added, opened = _scoped_stage(monkeypatch, pages_only)
    assert len(opened) == 1
    source = (ROOT / "regression" / "run.py").read_text(encoding="utf-8")
    assert "walk: no page crawl" in source
