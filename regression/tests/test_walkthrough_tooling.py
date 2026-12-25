"""The walkthrough tooling: stage selection, the report, and the crawl script parses.

No browser and no database: the walkthrough stage itself is run by
`python3 regression/run.py --stage walkthrough`.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess  # nosec B404 - fixed command lists only
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from regression import run, walkthrough_report

HERE = Path(__file__).resolve().parent.parent


# --- Stage selection --------------------------------------------------------------------


def test_default_run_is_the_regression_stages_only():
    chosen = run.chosen_stages([])
    # B083: the persona suite's scenarios stage runs with every regression.
    assert chosen == ["ci", "unit", "scenarios", "page", "manual"]
    assert "walkthrough" not in chosen
    assert "live" not in chosen


def test_with_walkthrough_adds_the_walkthrough_to_the_regression_stages():
    assert run.chosen_stages(["--with-walkthrough"]) == [
        "ci",
        "unit",
        "scenarios",
        "page",
        "manual",
        "walkthrough",
    ]


def test_walkthrough_stage_alone():
    assert run.chosen_stages(["--stage", "walkthrough"]) == ["walkthrough"]


def test_walkthrough_runs_in_its_own_lane_database_and_port():
    assert "walkthrough" in run.PARALLEL
    assert run.WALK_PORT != run.PAGE_PORT
    assert run.PREFIX["walkthrough"] == "WALK"
    # Its results never overwrite the inventory (out/walkthrough.json).
    assert run.RESULT_FILE["walkthrough"] != "walkthrough.json"


def test_walkthrough_ids_are_stable(tmp_path, monkeypatch):
    monkeypatch.setattr(run, "IDS", tmp_path)
    ids = run.Ids("walkthrough")
    first = ids.get("owner desktop: / has no sideways scroll")
    second = ids.get("owner phone: / has no sideways scroll")
    ids.save()
    again = run.Ids("walkthrough")
    assert (first, second) == ("WALK-001", "WALK-002")
    assert again.get("owner phone: / has no sideways scroll") == "WALK-002"
    assert again.get("a new check") == "WALK-003"


# --- The crawl script --------------------------------------------------------------------


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_walkthrough_script_parses():
    proc = subprocess.run(  # nosec B603 B607
        ["node", "--check", str(HERE / "walkthrough.js")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_a_builder_can_walk_only_the_roles_it_touched():
    """WALK_ROLES (0.91.1, release speed-up B): a subset of roles for a
    builder's walk before handback; unset walks every role; an unknown role
    stops the walk instead of passing quietly; the effort pass needs the
    whole walk."""
    text = (HERE / "walkthrough.js").read_text(encoding="utf-8")
    assert "process.env.WALK_ROLES" in text
    assert (
        "const roles = ONLY.length ? allRoles.filter((r) => ONLY.includes(r)) : allRoles;" in text
    )
    assert "process.exit(2)" in text.split("const roles = ONLY.length")[0]
    assert "process.env.WALK_EFFORT_SPEC && !ONLY.length" in text


# --- The board effort pass (D133) ----------------------------------------------------------


def _effort_spec() -> dict:
    import yaml

    return yaml.safe_load((HERE / "effort.yaml").read_text(encoding="utf-8"))


def test_effort_spec_has_a_target_per_task_and_width():
    spec = _effort_spec()
    assert spec["over_limit"] == 1.5 and spec["persona"] == "board"
    ids = [t["id"] for t in spec["tasks"]]
    assert ids == [
        "approve_invoice",
        "decide_arc",
        "batch_decisions",
        "close_month",
        "send_budget",
        "reply_request",
    ]
    for task in spec["tasks"]:
        assert task["title"]
        for width in ("desktop", "phone"):
            assert set(task[width]) == {"clicks", "loads", "seconds"}
            assert all(isinstance(v, int | float) and v > 0 for v in task[width].values())


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_effort_script_parses_and_has_a_step_for_every_task():
    proc = subprocess.run(  # nosec B603 B607
        ["node", "--check", str(HERE / "effort.js")], capture_output=True, text=True, check=False
    )
    assert proc.returncode == 0, proc.stderr
    source = (HERE / "effort.js").read_text(encoding="utf-8")
    for task in _effort_spec()["tasks"]:
        assert re.search(rf"async {task['id']}\(", source), task["id"]
    assert "WALK_EFFORT_SPEC" in (HERE / "walkthrough.js").read_text(encoding="utf-8")


def test_effort_check_names_have_ids():
    ids = run.Ids("walkthrough")
    for task in _effort_spec()["tasks"]:
        for width in ("desktop", "phone"):
            key = f"board effort: {task['title']} ({width}) is done within its target"
            assert key in ids.by_key, key


def test_effort_table_marks_over_target_and_unfinished():
    def row(task, width, measured, completed=True, problem=""):
        return {
            "id": task,
            "title": task.title(),
            "as": "board",
            "from": "Menu",
            "width": width,
            "measured": measured,
            "target": {"clicks": 4, "loads": 4, "seconds": 10},
            "completed": completed,
            "problem": problem,
        }

    rows = [
        row("a", "desktop", {"clicks": 4, "loads": 4, "seconds": 9}),
        row("a", "phone", {"clicks": 5, "loads": 4, "seconds": 10}),
        row("b", "desktop", {"clicks": 7, "loads": 4, "seconds": 9}),
        row("b", "phone", {"clicks": 4, "loads": 4, "seconds": 9}, False, "no button"),
    ]
    table = walkthrough_report.effort_table(rows)
    assert "<td class='n pass'>4 " in table
    assert "<td class='n warn'>5 " in table  # over target: informational
    assert "<td class='n fail'>7 " in table  # more than 50% over
    assert "NOT FINISHED: no button" in table
    assert "informational" in table
    assert "did not run" in walkthrough_report.effort_table([])


# --- The report --------------------------------------------------------------------------


def _png(path: Path, size=(390, 1200)) -> None:
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, (200, 220, 210)).save(path)


def _menu(items):
    return {
        "sections": [
            {"key": "", "title": "", "count": 0, "open": True, "items": items[:1]},
            {"key": "home", "title": "My home", "count": 2, "open": True, "items": items[1:]},
        ],
        "foot": [],
        "item_count": len(items),
        "tile_count": 1,
    }


@pytest.fixture
def out(tmp_path):
    items = [
        {"label": "Dashboard", "href": "/", "count": 0, "current": True},
        {"label": "Requests", "href": "/requests/?mine=1", "count": 2, "current": False},
    ]
    shot = "regression/out/walkthrough/owner/phone/requests-mine.png"
    _png(tmp_path / "walkthrough/owner/phone/requests-mine.png")
    _png(tmp_path / "walkthrough/owner/desktop/home.png", (1280, 900))
    page = {"key": "/", "path": "/", "final": "/", "status": 200, "h1": "Good morning"}
    inventory = {
        "widths": {"desktop": {"width": 1280}, "phone": {"width": 390}},
        "roles": {
            "owner": {
                "desktop": {"menu": _menu(items), "pages": [page], "hubs": {}},
                "phone": {"menu": _menu(items), "pages": [page], "hubs": {}},
            },
            "tenant": {
                "desktop": {"menu": _menu(items[:1]), "pages": [page], "hubs": {}},
                "phone": {"menu": _menu(items[:1]), "pages": [], "hubs": {}},
            },
        },
    }
    checks = {
        "stage": "walkthrough",
        "results": [
            {
                "id": "WALK-001",
                "check": "owner phone: /requests/?mine=1 tap targets at least 40x40 px",
                "status": "fail",
                "detail": "2 small: a.small 59x22px",
                "evidence": shot,
            },
            {
                "id": "WALK-002",
                "check": 'owner desktop: menu "Requests" (/requests/?mine=1) matches its page heading',
                "status": "fail",
                "detail": 'opens a page titled "My requests"',
                "evidence": "regression/out/walkthrough/owner/desktop/home.png",
            },
            {
                "id": "WALK-003",
                "check": "tenant desktop: / has no sideways scroll",
                "status": "pass",
                "detail": "",
                "evidence": "",
            },
        ],
    }
    findings = {
        "summary": "Two menus could be shorter.",
        "roles": [{"role": "owner", "desktop_items": 2, "phone_items": 2, "notes": "Tidy."}],
        "findings": [
            {
                "id": "WT-002",
                "group": "keep_separate",
                "title": "Votes stay apart from surveys",
                "now": "Separate lists.",
                "proposal": "Keep them separate.",
                "who": "owners",
                "effort": "S",
                "risk": "Binding votes must not look informal.",
                "evidence": [],
            },
            {
                "id": "WT-001",
                "group": "rename",
                "title": "Rename <Requests>",
                "now": "Menu says Requests.",
                "proposal": "Call it My requests.",
                "who": "owners",
                "effort": "S",
                "risk": "low",
                "evidence": [shot],
            },
        ],
        "proposed_menus": {
            "owner": [{"title": "My home", "items": ["Requests", "Account"]}, "Community"]
        },
    }
    (tmp_path / "walkthrough.json").write_text(json.dumps(inventory))
    (tmp_path / "walkthrough-checks.json").write_text(json.dumps(checks))
    (tmp_path / "walkthrough-findings.json").write_text(json.dumps(findings))
    return tmp_path


def test_report_renders_roles_checks_findings_and_menus(out):
    page = walkthrough_report.render(out, tz=ZoneInfo("America/New_York"))
    assert "<title>Portal walkthrough</title>" in page
    assert "Two menus could be shorter." in page
    # Roles with desktop and phone counts.
    assert "<strong>owner</strong>" in page and "<strong>tenant</strong>" in page
    # Failing checks grouped by kind, passing ones left out.
    assert "Tap targets smaller than 40x40 px on a phone" in page
    assert "Menu label differs from the page heading" in page
    assert "WALK-001" in page and "WALK-002" in page and "WALK-003" not in page
    # Screenshots linked relative to the report (which sits in out/).
    assert 'href="walkthrough/owner/phone/requests-mine.png"' in page
    assert "regression/out/" not in page
    # Failing pages embedded as small JPEG thumbnails.
    assert page.count("data:image/jpeg;base64,") == 2
    # Findings grouped in the fixed order, escaped.
    assert page.index(">Rename <") < page.index(">Keep separate")
    assert "Rename &lt;Requests&gt;" in page
    assert "Proposed menus" in page and "Requests, Account" in page
    # Theme-aware like the regression report.
    assert "prefers-color-scheme:dark" in page


def test_report_without_thumbnails_or_findings(out):
    (out / "walkthrough-findings.json").unlink()
    page = walkthrough_report.render(out, tz=ZoneInfo("UTC"), thumbs=False)
    assert "data:image/jpeg" not in page
    assert "No reviewer findings recorded for this run." in page
    assert "Proposed menus" not in page


def test_report_thumbnails_stay_within_the_budget(out):
    images = walkthrough_report.Thumbs(out, True, budget=10)
    assert images.get("regression/out/walkthrough/owner/phone/requests-mine.png") == ""
    assert images.skipped == 1


def test_report_respects_report_tz(out):
    page = walkthrough_report.render(out, tz=ZoneInfo("America/New_York"))
    assert re.search(r"\d{4}-\d\d-\d\d \d\d:\d\d E[SD]T", page)


def test_full_check_log_writes_one_walkthrough_row(monkeypatch):
    """`run.py log --full-check` adds one RUNS.md row and exactly one WALKTHROUGHS.md row."""
    rows = []
    monkeypatch.setattr(run.standard, "add_row", lambda path, *a, **k: rows.append(Path(path).name))
    monkeypatch.setattr(run.standard, "load_stages", lambda: [])
    monkeypatch.setattr(run.standard, "load_findings", lambda names: [])
    monkeypatch.setattr(run, "_walk_counts", lambda: (11, 700, 0, 0))
    assert run.log(["--full-check"]) == 0
    assert rows == ["RUNS.md", "WALKTHROUGHS.md"]


# --- Files seeded in one process, served by another (walkthrough 0.44.0) ----------------


def test_the_page_and_walkthrough_sites_keep_seeded_files_on_disk_per_database():
    """seed_demo and runserver are separate processes: in-memory files were
    gone when a page opened them (every demo receipt was a 404)."""
    import ast

    text = (HERE / "page_settings.py").read_text()
    assert "InMemoryStorage" not in text
    assert "django.core.files.storage.FileSystemStorage" in text
    tree = ast.parse(text)
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "media_dir")
    namespace: dict = {"Path": Path, "__file__": str(HERE / "page_settings.py")}
    exec(compile(ast.Module([fn], []), "page_settings", "exec"), namespace)  # noqa: S102  # nosec B102
    media_dir = namespace["media_dir"]
    walk = media_dir("postgres://u:p@localhost:5432/hoa_reg_walk")
    page = media_dir("postgres://u:p@localhost:5432/hoa_reg_pages")
    assert walk != page and walk.parent == HERE / "out" / "media"
    assert media_dir("postgres://x/../../etc").name == "etc"  # never outside out/media
    # A fresh database starts with no files of an earlier run.
    assert '"out" / "media" / name' in (HERE / "page_setup.py").read_text()


@pytest.mark.parametrize("name", ["effort.js", "passkey.js"])
def test_the_authenticator_code_command_runs_without_a_shell(name):
    # Aikido scan (0.117): the persona's secret goes to the code command as an
    # argument, never through a shell line.
    text = (HERE / name).read_text(encoding="utf-8")
    assert "execSync" not in text and "shell:" not in text
    assert "execFileSync(" in text


# --- catch-up #258: a later walk never leaves the report without the crawl's inventory --------


def test_a_crawl_sets_the_last_crawl_aside_instead_of_deleting_it(tmp_path, monkeypatch):
    monkeypatch.setattr(run, "OUT", tmp_path)
    monkeypatch.setattr(run, "EARLIER_CRAWL", tmp_path / "walkthrough-earlier")
    (tmp_path / "walkthrough.json").write_text('{"roles": {"owner": {}}}')
    shot = tmp_path / "walkthrough" / "owner" / "phone" / "home.png"
    shot.parent.mkdir(parents=True)
    shot.write_bytes(b"png")
    flow_shot = tmp_path / "walkthrough" / "flows" / "arc.png"
    flow_shot.parent.mkdir(parents=True)
    flow_shot.write_bytes(b"png")
    run.set_earlier_crawl_aside()
    earlier = tmp_path / "walkthrough-earlier"
    assert not (tmp_path / "walkthrough.json").exists() and not (tmp_path / "walkthrough").exists()
    assert (earlier / "walkthrough.json").read_text() == '{"roles": {"owner": {}}}'
    assert (earlier / "walkthrough" / "owner" / "phone" / "home.png").exists()
    assert not (earlier / "walkthrough" / "flows").exists()  # the flows' shots are the flows'
    # The next crawl replaces it; nothing to set aside leaves it as it is.
    (tmp_path / "walkthrough.json").write_text('{"roles": {"board": {}}}')
    run.set_earlier_crawl_aside()
    assert "board" in (earlier / "walkthrough.json").read_text()
    assert not (earlier / "walkthrough").exists()
    run.set_earlier_crawl_aside()
    assert "board" in (earlier / "walkthrough.json").read_text()
    # A crawl killed part way (screenshots, no walkthrough.json): its partial output goes and
    # the earlier complete crawl stays (review SIR-010).
    partial = tmp_path / "walkthrough" / "board" / "desktop" / "home.png"
    partial.parent.mkdir(parents=True)
    partial.write_bytes(b"png")
    run.set_earlier_crawl_aside()
    assert not (tmp_path / "walkthrough").exists()
    assert "board" in (earlier / "walkthrough.json").read_text()


def test_every_walk_sets_the_last_crawl_aside_and_checks_only_its_own_crawl_in_dark_mode():
    source = (Path(run.__file__)).read_text(encoding="utf-8")
    stage = source.split("def stage_walkthrough")[1].split("\ndef ")[0]
    assert "\n    set_earlier_crawl_aside()" in stage  # every walk, crawl or not
    assert "rmtree(shots" not in stage and "unlink(missing_ok=True)\n    walk_db" not in stage
    assert "crawled=crawl" in stage
    flows = source.split("def walk_flows")[1].split("\ndef ")[0]
    assert 'crawled = crawled and (OUT / "walkthrough.json").exists()' in flows


def test_the_report_draws_the_earlier_crawl_when_this_ones_did_not_finish(out):
    earlier = out / "walkthrough-earlier"
    earlier.mkdir()
    shutil.move(str(out / "walkthrough.json"), str(earlier / "walkthrough.json"))
    shutil.move(str(out / "walkthrough"), str(earlier / "walkthrough"))
    page = walkthrough_report.render(out, tz=ZoneInfo("UTC"))
    assert 'data-testid="earlier-crawl"' in page and "crawl did not finish" in page
    assert "<strong>owner</strong>" in page  # the menus come from the earlier inventory
    assert 'href="walkthrough-earlier/walkthrough/owner/phone/requests-mine.png"' in page
    assert page.count("data:image/jpeg;base64,") == 2  # thumbnails from the earlier screenshots
    # With this run's own inventory there is no note.
    shutil.copy(earlier / "walkthrough.json", out / "walkthrough.json")
    assert "earlier-crawl" not in walkthrough_report.render(out, tz=ZoneInfo("UTC"), thumbs=False)


def test_the_full_check_artifact_drops_the_earlier_crawl_only_when_this_one_finished(tmp_path):
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "full_check_258", HERE.parent / ".github" / "scripts" / "full_check.py"
    )
    full_check = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(full_check)
    earlier = tmp_path / "walkthrough-earlier"
    earlier.mkdir()
    (earlier / "walkthrough.json").write_text("{}")
    assert "walkthrough-earlier/" not in full_check.clean(tmp_path)
    assert earlier.exists()
    (tmp_path / "walkthrough.json").write_text("{}")
    assert "walkthrough-earlier/" in full_check.clean(tmp_path)
    assert not earlier.exists()


def test_this_runs_flow_evidence_links_stay_in_this_run(out):
    """Catch-up #325 (CodeRabbit on 0.145): with an earlier crawl drawn, this run's own flow
    screenshots (never kept with the earlier crawl) link to this run's folder."""
    earlier = out / "walkthrough-earlier"
    earlier.mkdir()
    shutil.move(str(out / "walkthrough.json"), str(earlier / "walkthrough.json"))
    shutil.move(str(out / "walkthrough"), str(earlier / "walkthrough"))
    _png(out / "walkthrough/flows/statements_mail/step-3.png")
    checks = json.loads((out / "walkthrough-checks.json").read_text())
    checks["results"].append(
        {
            "id": "WALK-099",
            "check": "flow statements_mail: step 3 shows the sent message",
            "status": "fail",
            "detail": "missing",
            "evidence": "regression/out/walkthrough/flows/statements_mail/step-3.png",
        }
    )
    (out / "walkthrough-checks.json").write_text(json.dumps(checks))
    page = walkthrough_report.render(out, tz=ZoneInfo("UTC"))
    assert 'href="walkthrough/flows/statements_mail/step-3.png"' in page
    assert "walkthrough-earlier/walkthrough/flows/" not in page
    assert 'href="walkthrough-earlier/walkthrough/owner/phone/requests-mine.png"' in page
    assert page.count("data:image/jpeg;base64,") == 3  # the flow's own thumbnail too


def test_a_stopped_runs_partial_crawl_never_replaces_the_earlier_crawls_screenshots(out):
    """Stand-in SIR-520: with the earlier crawl drawn, its own screenshots are linked even
    when this stopped run left one at the same path."""
    earlier = out / "walkthrough-earlier"
    earlier.mkdir()
    shutil.move(str(out / "walkthrough.json"), str(earlier / "walkthrough.json"))
    shutil.copytree(str(out / "walkthrough"), str(earlier / "walkthrough"))
    page = walkthrough_report.render(out, tz=ZoneInfo("UTC"), thumbs=False)
    assert 'href="walkthrough-earlier/walkthrough/owner/phone/requests-mine.png"' in page
    assert 'href="walkthrough/owner/phone/requests-mine.png"' not in page
