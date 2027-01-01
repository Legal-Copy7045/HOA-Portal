"""The nightly walkthrough on the owner's PC (owner 2026-12-08): the workflow
(.github/workflows/nightly-walkthrough.yml), the report builder (regression/nightly_report.py)
and the artifact check (.github/scripts/nightly_walk.py). Fictional pages only."""

import importlib.util
import json
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml
from PIL import Image

from regression import nightly_report

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "nightly-walkthrough.yml"
AXE_VERSION = "4.10.3"


def _script():
    spec = importlib.util.spec_from_file_location(
        "nightly_walk_script", ROOT / ".github" / "scripts" / "nightly_walk.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


nightly_walk = _script()


def _wf():
    return yaml.safe_load(WORKFLOW.read_text())


def _job():
    return _wf()["jobs"]["walkthrough"]


def _where():
    return _wf()["jobs"]["where"]


def _step(needle):
    return next(
        s
        for s in _job()["steps"]
        if needle in s.get("run", "") or needle in s.get("uses", "") or needle == s.get("id")
    )


# --- the workflow ------------------------------------------------------------------------------


def test_nightly_at_0731_utc_and_by_hand_never_on_pull_requests_or_pushes():
    wf = _wf()
    on = wf.get("on") or wf.get(True)  # YAML 1.1 reads "on" as True
    assert set(on) == {"schedule", "workflow_dispatch"}
    # D-WALK-NIGHTLY (owner 2026-12-15): 06:30 UTC = 1:30 AM Eastern standard time.
    assert on["schedule"] == [{"cron": "30 6 * * *"}]
    inputs = on["workflow_dispatch"]["inputs"]
    assert inputs["ref"]["default"] == "main"
    assert inputs["runner"]["default"] == "pc" and inputs["runner"]["options"] == ["pc", "github"]
    assert inputs["force"]["default"] is False
    assert wf["concurrency"] == {"group": "nightly-walkthrough", "cancel-in-progress": False}
    text = WORKFLOW.read_text()
    assert "pull_request" not in text


def test_where_is_decided_on_githubs_runner_before_checkout_least_permissions():
    """0.88.0 review E1: job "where" runs on GitHub's runner, checks nothing
    out and reads no branch file; the walk job runs where it says."""
    wf = _wf()
    assert wf["permissions"] == {"contents": "read"}
    # 0.124.0: the weekly outside scan follows on Sundays (regression/tests/test_weekly_scan.py).
    assert set(wf["jobs"]) == {"where", "walkthrough", "weekly-scan"}
    where, job = _where(), _job()
    assert "permissions" not in job and "permissions" not in where
    assert job["timeout-minutes"] >= 180  # owner 2026-12-04: nothing under 3 hours
    assert where["runs-on"] == "ubuntu-24.04"
    assert "github.repository == 'suspicious-goose/hoa-portal'" in where["if"]
    assert all("uses" not in s for s in where["steps"])  # no checkout: no branch file read
    assert job["needs"] == ["where"]
    # Its own runner (owner 2026-12-09), never CI's: a pull request's tests never wait behind it.
    assert job["runs-on"] == (
        "${{ needs.where.outputs.pc == 'true' && fromJSON('[\"self-hosted\",\"hoa-walk\"]') "
        "|| 'ubuntu-24.04' }}"
    )
    assert "hoa-local" not in job["runs-on"]


def _decide(tmp_path, *, ref="main", runner="pc", event="schedule", workflow_ref="refs/heads/main",
            local_runner="", branch_exists=True, hour="06"):  # fmt: skip
    """Run the "where" step's script with a stand-in git (ls-remote)."""
    import os
    import subprocess  # nosec B404 - the workflow step, run with a fake git

    fake = tmp_path / "bin"
    fake.mkdir(exist_ok=True)
    (fake / "git").write_text(f"#!/bin/sh\nexit {0 if branch_exists else 2}\n")
    (fake / "git").chmod(0o755)
    out = tmp_path / "out.txt"
    out.write_text("")
    env = {
        "PATH": f"{fake}:{os.environ['PATH']}",
        "WALK_REF": ref,
        "WALK_RUNNER": runner,
        "EVENT": event,
        "WORKFLOW_REF": workflow_ref,
        "LOCAL_RUNNER": local_runner,
        "TOKEN": "not-a-token",  # nosec B105 - a stand-in, never sent
        "GITHUB_OUTPUT": str(out),
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_REPOSITORY": "suspicious-goose/hoa-portal",
        "NOW_UTC_HOUR": hour,
    }
    step = next(s for s in _where()["steps"] if s.get("id") == "where")
    done = subprocess.run(  # nosec B603 B607 - the workflow's own step
        ["bash", "-c", step["run"]], env=env, capture_output=True, text=True
    )
    values = dict(line.split("=", 1) for line in out.read_text().splitlines() if "=" in line)
    return done.returncode, values


@pytest.mark.parametrize(
    "kw, pc",
    [
        ({}, "true"),  # the schedule, main
        ({"event": "workflow_dispatch"}, "true"),  # by hand, main, runner pc
        ({"event": "workflow_dispatch", "runner": "github"}, "false"),
        ({"local_runner": "off"}, "false"),  # E4
        ({"local_runner": "OFF"}, "false"),
        ({"event": "workflow_dispatch", "ref": "feature/x"}, "false"),  # E1: never another branch
        ({"event": "workflow_dispatch", "workflow_ref": "refs/heads/feature/x"}, "false"),
    ],
)
def test_only_main_from_main_runs_on_the_pc(tmp_path, kw, pc):
    code, values = _decide(tmp_path, **kw)
    assert code == 0 and values["pc"] == pc


@pytest.mark.parametrize(
    "ref",
    [
        "refs/heads/main",
        "pull/1/head",
        "a..b",
        "0123abc",
        "0123456789abcdef0123456789abcdef01234567",
    ],
)
def test_the_ref_must_be_a_branch_name_never_a_raw_commit(tmp_path, ref):
    code, values = _decide(tmp_path, ref=ref, event="workflow_dispatch")
    assert code != 0 and "pc" not in values


def test_the_ref_must_be_an_existing_branch(tmp_path):
    """E6: git ls-remote --exit-code on refs/heads/<ref>, before any checkout."""
    code, values = _decide(tmp_path, ref="no-such-branch", event="workflow_dispatch",
                           branch_exists=False)  # fmt: skip
    assert code != 0 and "pc" not in values
    step = next(s for s in _where()["steps"] if s.get("id") == "where")
    assert "ls-remote --exit-code" in step["run"] and "refs/heads/$WALK_REF" in step["run"]


def test_the_schedule_waits_for_the_owner_to_switch_it_on_by_hand_always_works():
    where = _where()
    assert "(github.event_name != 'schedule' || vars.NIGHTLY_WALK == 'on')" in where["if"]


def test_runs_in_the_playwright_image_pinned_by_digest_matching_the_repo_version():
    job = _job()
    image = job["container"]["image"]
    version = job["env"]["PLAYWRIGHT_VERSION"]
    assert re.fullmatch(
        rf"mcr\.microsoft\.com/playwright:v{re.escape(version)}-noble@sha256:[0-9a-f]{{64}}", image
    )
    ci = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())
    (crawl,) = [s for s in ci["jobs"]["pages"]["steps"] if s.get("name") == "Page crawl"]
    assert crawl["env"]["PLAYWRIGHT_IMAGE"] == image
    assert job["env"]["PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD"] == "1"
    runs = " ".join(s.get("run", "") for s in job["steps"])
    assert "playwright install" not in runs and "sudo" not in runs  # nothing installed on the PC
    # E7: the browser package from the committed lock file, the same version.
    package = json.loads((ROOT / "regression" / "package.json").read_text())
    lock = json.loads((ROOT / "regression" / "package-lock.json").read_text())
    # D201: axe-core for the dark-mode phone pass, pinned exactly like Playwright.
    assert package["dependencies"] == {"playwright": version, "axe-core": AXE_VERSION}
    assert lock["packages"]["node_modules/playwright"]["version"] == version
    assert lock["packages"]["node_modules/playwright"]["integrity"].startswith("sha512-")
    assert lock["packages"]["node_modules/axe-core"]["version"] == AXE_VERSION
    assert lock["packages"]["node_modules/axe-core"]["integrity"].startswith("sha512-")
    upstreams = (ROOT / ".github" / "upstreams.yaml").read_text()
    assert f'current: "{AXE_VERSION}", source: "npm:axe-core"' in upstreams
    npm = _step("npm ci")
    assert "--prefix regression" in npm["run"] and "--ignore-scripts" in npm["run"]
    assert "npm install" not in runs


def test_actions_reuse_the_repositorys_own_pins():
    text = WORKFLOW.read_text()
    uses = [
        line.split("uses: ")[1]
        for line in text.splitlines()
        if "uses: " in line and "./.github/workflows/" not in line  # the weekly scan (0.124.0)
    ]
    assert len(uses) == 3
    others = "".join(
        p.read_text() for p in (ROOT / ".github" / "workflows").glob("*.yml") if p != WORKFLOW
    )
    for pin in uses:
        assert re.search(r"@[0-9a-f]{40}\s+# v\d", pin), pin
        assert pin in others, pin  # no action new to the repository
    checkout = _step("actions/checkout@")
    assert checkout["with"]["persist-credentials"] is False


def test_the_ref_reaches_shell_by_env_and_is_checked_out_as_a_branch():
    job = _job()
    step = next(s for s in _where()["steps"] if s.get("id") == "where")
    assert step["env"]["WALK_REF"] == "${{ inputs.ref || 'main' }}"
    assert step["env"]["LOCAL_RUNNER"] == "${{ vars.LOCAL_RUNNER }}"
    for j in (job, _where()):
        assert "${{ inputs" not in "".join(s.get("run", "") for s in j["steps"])
    assert job["env"]["WALK_REF"] == "${{ needs.where.outputs.ref }}"
    assert _step("actions/checkout@")["with"]["ref"] == "refs/heads/${{ env.WALK_REF }}"
    assert "nightly_walk.py pins" not in WORKFLOW.read_text()  # E1 decides before checkout


def test_python_packages_in_a_workspace_venv_and_the_tool_cache_left_as_found():
    """E3: never pip into the shared tool cache; the venv, the browser package
    and anything added under the tool cache are removed at the end."""
    job = _job()
    steps = job["steps"]
    venv = _step("python -m venv .venv")
    assert ".venv/bin/pip install --require-hashes" in venv["run"]
    runs = "\n".join(s.get("run", "") for s in steps)
    assert "\n pip install" not in runs and not re.search(r"(^|\s)pip install", runs, re.M)
    start = steps[0]
    assert "RUNNER_TOOL_CACHE" in start["run"] and "tool-cache-before" in start["run"]
    cleanup = steps[-1]
    assert "rm -rf .venv regression/node_modules" in cleanup["run"]
    assert "tool-cache-before" in cleanup["run"] and "comm -13" in cleanup["run"]


def test_the_private_terms_only_for_main_on_the_pc():
    """E5: environment "privacy" (main only) for a run on the PC, which only
    main reaches (E1); the secret only in the artifact check."""
    job = _job()
    assert job["environment"] == "${{ needs.where.outputs.pc == 'true' && 'privacy' || '' }}"
    text = WORKFLOW.read_text()
    assert text.count("${{ secrets.") == 1
    check = _step("nightly_walk.py artifact")
    assert check["env"]["PRIVACY_DENYLIST"] == "${{ secrets.PRIVACY_DENYLIST }}"


def test_skips_when_walked_then_database_browser_walk_report_check_upload_mark():
    job = _job()
    steps = job["steps"]
    due = _step("nightly_walk.py due")
    assert due["id"] == "due" and "inputs.force" in due["env"]["FORCE"]
    for step in steps[steps.index(due) + 1 :]:
        assert "steps." in step.get("if", "") or step.get("name") == "Clean up", step
    db = _step("bash docker/postgres/init-roles.sh")
    # The database is a job service on the job's own network: no port on the PC.
    service = job["services"]["postgres"]
    assert "ports" not in service and "--tmpfs /var/lib/postgresql/data" in service["options"]
    ci = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())
    (pages_db,) = [s for s in ci["jobs"]["pages"]["steps"] if s.get("name") == "Database"]
    assert service["image"] == pages_db["env"]["PG_IMAGE"]
    assert job["env"]["PGHOST"] == job["env"]["REGRESSION_PG_HOST"] == "postgres"
    walk = _step("regression/run.py --stage walkthrough")
    assert walk["continue-on-error"] is True
    build = _step("regression/nightly_report.py")
    check = _step("nightly_walk.py artifact")
    upload = _step("actions/upload-artifact@")
    mark = _step("nightly_walk.py mark")
    order = [steps.index(s) for s in (db, walk, build, check, upload, mark)]
    assert order == sorted(order)
    assert upload["with"]["name"] == "${{ steps.due.outputs.name }}"
    assert upload["with"]["retention-days"] == "${{ steps.verdict.outputs.retention }}"
    assert "steps.artifact.outcome == 'success'" in upload["if"]
    assert mark["if"] == "steps.upload.outcome == 'success'"
    verdict_step = _step("verdict")
    assert steps.index(check) < steps.index(verdict_step) < steps.index(upload)
    cleanup = steps[-1]
    assert cleanup["if"] == "always()"
    for name in ("walk-sessions.json", "walk-secrets.json", "passkey-user.json"):
        assert name in cleanup["run"]


def test_documented_for_the_owner_and_in_the_development_rules():
    manual = (ROOT / "docs" / "manual" / "sysadmin-setup.md").read_text()
    assert "## Nightly walkthrough" in manual
    section = manual.split("## Nightly walkthrough", 1)[1]
    for words in ("Actions", "nightly walkthrough", "Artifacts", "report.html"):
        assert words in section, words
    runner = manual.split("## A second runner for the nightly walkthrough", 1)[1].split("\n## ", 1)[
        0
    ]
    for words in (
        "free -g",
        "nproc",
        ".wslconfig",
        "hoa-walk",
        "actions-runner-walk",
        "NIGHTLY_WALK",
    ):
        assert words in runner, words
    assert "install-deps" not in manual.split("## Nightly walkthrough", 1)[1]
    dev = (ROOT / "docs" / "claude" / "development.md").read_text()
    assert "nightly-walkthrough.yml" in dev
    assert "does not replace the weekly full check" in dev


# --- the decision ------------------------------------------------------------------------------


def test_due_skips_a_walked_commit_and_force_always_runs(tmp_path):
    sha = "a" * 40
    assert nightly_walk.due(sha, markers=None)[0] is True  # GitHub's runner: always
    assert nightly_walk.due(sha, markers=tmp_path)[0] is True
    nightly_walk.mark(sha, tmp_path)
    run, why = nightly_walk.due(sha, markers=tmp_path)
    assert run is False and "already walked" in why
    assert nightly_walk.due(sha, force=True, markers=tmp_path)[0] is True
    assert nightly_walk.due("b" * 40, markers=tmp_path)[0] is True


def test_marker_folder_only_on_the_self_hosted_runner(monkeypatch, tmp_path):
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "github-hosted")
    monkeypatch.setenv("RUNNER_WORKSPACE", str(tmp_path / "work" / "HOA-Portal"))
    assert nightly_walk.marker_dir() is None
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "self-hosted")
    monkeypatch.setenv("GITHUB_REPOSITORY", "Owner/Repo")
    assert nightly_walk.marker_dir() == tmp_path / "work" / "_hoa_nightly_walk" / "Owner_Repo"


def test_artifact_name_carries_date_and_short_sha():
    when = datetime(2026, 12, 9, 7, 31, tzinfo=UTC)
    assert nightly_walk.artifact_name("0123456789abcdef", when) == "walkthrough-2026-12-09-0123456"


# --- the report builder ------------------------------------------------------------------------


def _png(path: Path, size=(40, 60)) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    # A colour of its own per file: identical pictures are stored once (0.89.0).
    tint = sum(map(ord, str(path))) % 200
    Image.new("RGB", size, (tint, 210, 220)).save(path, "PNG")
    return str(path)


def _page(out, role, width, key, path, h1, status=200, final=None, mode=""):
    slug = key.strip("/").replace("/", "-").replace("{id}", "id") or "home"
    folder = role + ("-homeowner" if mode else "")
    shot = _png(out / "walkthrough" / folder / width / f"{slug}.png")
    return {
        "key": key,
        "path": path,
        "final": final or path,
        "status": status,
        "h1": h1,
        "title": f"{h1} · Oak Creek Farms",
        "via": "menu",
        "from": "(top)",
        "screenshot": shot,
    }


@pytest.fixture
def walked(tmp_path):
    """A fictional two-role walk: the owner (one page with failing checks, one that errors, one
    reached with a token in its address) and the board member (with Homeowner Mode)."""
    out = tmp_path / "out"
    inv = {"generated": "2026-12-09T07:40:00Z", "seconds": 300, "widths": {}, "roles": {}}
    for role, name in (("owner", "Pat Example"), ("board", "Sam Sample")):
        inv["roles"][role] = {}
        for width in ("desktop", "phone"):
            _png(out / "walkthrough" / role / width / "menu.png")
            pages = [
                _page(out, role, width, "/", "/", "Good evening"),
                _page(out, role, width, "/lots/{id}/", "/lots/7/", "Lot 7"),
            ]
            if role == "owner":
                pages.append(_page(out, role, width, "/docs/", "/docs/", "Documents", status=500))
                pages.append(
                    _page(
                        out,
                        role,
                        width,
                        "/invite/abc123def456ghi789jkl012/",
                        "/invite/abc123def456ghi789jkl012/?token=s3cr3tValue&mine=1",
                        "Invitation",
                        final="http://127.0.0.1:8012/invite/abc123def456ghi789jkl012/"
                        "?token=s3cr3tValue&mine=1#top",
                    )
                )
            inv["roles"][role][width] = {
                "menu": {"name": name, "sections": [], "foot": []},
                "pages": pages,
            }
        if role == "board":
            for width in ("desktop", "phone"):
                inv["roles"][role][width]["homeowner_mode"] = {
                    "menu": {"name": name},
                    "pages": [_page(out, role, width, "/", "/", "Welcome home", mode="home")],
                }
    checks = [
        {
            "id": "WALK-00001",
            "check": "owner desktop: /lots/{id}/ has no sideways scroll",
            "status": "pass",
            "detail": "",
        },
        {
            "id": "WALK-00002",
            "check": "owner phone: /lots/{id}/ has no sideways scroll",
            "status": "fail",
            "detail": "34px wider than the screen",
        },
        {
            "id": "WALK-00003",
            "check": "owner phone: /lots/{id}/ chips stay on one line",
            "status": "fail",
            "detail": "chip wraps",
        },
        {
            "id": "WALK-00004",
            "check": "owner: /docs/ opens a page (HTTP 200, not only a redirect)",
            "status": "fail",
            "detail": "HTTP 500",
        },
        {
            "id": "WALK-00005",
            "check": "owner desktop: /docs/ has no console or CSP errors",
            "status": "fail",
            "detail": "Failed to load http://127.0.0.1:8012/static/x.js",
        },
        {
            "id": "WALK-00006",
            "check": "owner desktop: menu entry Lots matches its page heading",
            "status": "pass",
            "detail": "",
        },
        {
            "id": "WALK-00007",
            "check": "board desktop: Homeowner Mode / has no sideways scroll",
            "status": "fail",
            "detail": "5px",
        },
        {
            "id": "WALK-00008",
            "check": "board effort: approve an invoice (desktop) is done within its target",
            "status": "pass",
            "detail": "",
        },
    ]
    # run.py lists every known ID; one this run did not produce is not a result.
    checks.append(
        {
            "id": "WALK-09999",
            "check": "owner desktop: /gone/ has no sideways scroll",
            "status": "skip",
            "detail": "not produced by this run",
        }
    )
    out.mkdir(parents=True, exist_ok=True)
    (out / "walkthrough.json").write_text(json.dumps(inv))
    (out / "walkthrough-checks.json").write_text(json.dumps({"results": checks}))
    return out


def _built(walked, tmp_path, **kw):
    dest = tmp_path / "walkthrough-2026-12-09-0123456"
    data = nightly_report.build(walked, dest, commit="0123456789abcdef", ref="main", **kw)
    return dest, data


def test_each_page_names_role_persona_url_title_and_both_screenshots(walked, tmp_path):
    dest, data = _built(walked, tmp_path)
    assert data["schema"] == "nightly-walkthrough/1"
    roles = {r["role"]: r for r in data["roles"]}
    assert set(roles) == {"owner", "board", "board-homeowner"}
    owner = roles["owner"]
    assert owner["label"] == "Owner" and owner["persona"] == "Pat Example"
    assert roles["board-homeowner"]["label"] == "Board member (no office) (Homeowner Mode)"
    lot = next(p for p in owner["pages"] if p["key"] == "/lots/{id}/")
    assert lot["url"] == "/lots/7/" and lot["title"] == "Lot 7"
    for width in ("desktop", "phone"):
        shot = lot["screenshots"][width]
        assert shot.startswith("shots/owner/") and shot.endswith(".jpg")
        assert (dest / shot).read_bytes()[:3] == b"\xff\xd8\xff"
    assert owner["menus"]["desktop"].endswith("menu.jpg")
    html = (dest / "report.html").read_text()
    assert "Pat Example" in html and "/lots/7/" in html and "Lot 7" in html
    assert 'href="shots/owner/desktop/lots-id.jpg" target="_blank"' in html
    assert json.loads((dest / "walkthrough.json").read_text()) == data


def test_failing_checks_come_first_and_new_layout_checks_attach_to_their_page(walked, tmp_path):
    _dest, data = _built(walked, tmp_path)
    owner = next(r for r in data["roles"] if r["role"] == "owner")
    lot = next(p for p in owner["pages"] if p["key"] == "/lots/{id}/")
    statuses = [c["status"] for c in lot["checks"]]
    assert statuses == ["fail", "fail", "pass"]
    # A check added later (here "chips stay on one line") is shown under its page unchanged.
    assert {c["words"] for c in lot["checks"]} >= {"chips stay on one line"}
    assert any(c["words"] == "menu entry Lots matches its page heading" for c in owner["checks"])
    home = next(r for r in data["roles"] if r["role"] == "board-homeowner")["pages"][0]
    assert home["checks"][0]["status"] == "fail"
    assert [c["check"] for c in data["other_checks"]] == [
        "board effort: approve an invoice (desktop) is done within its target"
    ]


def test_summary_lists_failing_checks_and_errored_pages(walked, tmp_path):
    dest, data = _built(walked, tmp_path)
    counts = data["counts"]
    assert counts["roles"] == 2 and counts["pages"] == 4 + 2 + 1
    assert counts["failed"] == 5 and counts["passed"] == 3 and counts["pages_errored"] == 1
    (errored,) = data["summary"]["errored_pages"]
    assert errored["url"] == "/docs/" and "HTTP 500" in errored["why"]
    assert len(data["summary"]["failing_checks"]) == 5
    html = (dest / "report.html").read_text()
    assert (
        html.index("Pages that errored")
        < html.index("Failing checks")
        < html.index("Index by role")
    )
    assert "Nightly walkthrough" in html and "0123456789" in html


def test_no_host_or_token_in_any_url(walked, tmp_path):
    dest, data = _built(walked, tmp_path)
    owner = next(r for r in data["roles"] if r["role"] == "owner")
    invite = next(p for p in owner["pages"] if p["key"].startswith("/invite/"))
    assert invite["url"] == "/invite/{token}/?mine=1"
    assert invite["requested"] == "/invite/{token}/?mine=1"
    for text in ((dest / "report.html").read_text(), (dest / "walkthrough.json").read_text()):
        assert "127.0.0.1" not in text and "s3cr3tValue" not in text
        assert "abc123def456ghi789jkl012" not in text and "http://" not in text
    for role in data["roles"]:
        for page in role["pages"]:
            assert page["url"].startswith("/") and "://" not in page["url"]


@pytest.mark.parametrize(
    ("url", "clean"),
    [
        ("http://127.0.0.1:8012/lots/7/?mine=1#x", "/lots/7/?mine=1"),
        ("/accounts/invite/?key=abcdef&tab=open", "/accounts/invite/?tab=open"),
        ("/x/?next=/admin/&code=123456", "/x/"),
        ("/files/0f8fad5b-d9cb-469f-a165-70867728950e/", "/files/{token}/"),
        ("/voting/manage/?type=surveys", "/voting/manage/?type=surveys"),
        ("", "/"),
    ],
)
def test_clean_url(url, clean):
    assert nightly_report.clean_url(url) == clean


def test_the_builder_refuses_when_the_walk_did_not_run(tmp_path, capsys):
    code = nightly_report.main(["--dest", str(tmp_path / "d"), "--out", str(tmp_path / "none")])
    assert code == 1 and "did not run" in capsys.readouterr().out


def test_the_built_folder_passes_the_artifact_check(walked, tmp_path):
    dest, _data = _built(walked, tmp_path)
    assert nightly_walk.problems(dest) == []


# --- the artifact check ------------------------------------------------------------------------


def test_sign_in_material_is_removed_and_the_rest_checked(walked, tmp_path):
    dest, _data = _built(walked, tmp_path)
    (dest / "walk-sessions.json").write_text('{"owner": "abc"}')
    (dest / "shots" / "passkey-user.json").write_text("{}")
    assert sorted(nightly_walk.clean(dest)) == ["shots/passkey-user.json", "walk-sessions.json"]
    assert nightly_walk.problems(dest) == []


def test_unexpected_files_links_credentials_addresses_and_metadata_fail(walked, tmp_path):
    dest, _data = _built(walked, tmp_path)
    (dest / "notes.txt").write_text("hello")
    (dest / "shots" / "x.gif").write_bytes(b"GIF89a")
    (dest / "shots" / "fake.jpg").write_bytes(b"not a jpeg")
    (dest / "shots" / "link.png").symlink_to(dest / "report.html")
    report = dest / "report.html"
    report.write_text(report.read_text() + "\nAKIA" + "Q" * 16 + "\nhttp://127.0.0.1:8012/\n")
    exif = Image.new("RGB", (4, 4))
    data = Image.Exif()
    data[0x010F] = "Camera maker"
    exif.save(dest / "shots" / "camera.jpg", "JPEG", exif=data.tobytes())
    found = "\n".join(nightly_walk.problems(dest))
    assert "notes.txt: not an expected file" in found
    assert "shots/x.gif: not an expected file type" in found
    assert "shots/fake.jpg: not a JPEG image" in found
    assert "shots/link.png: a link" in found
    assert "looks like a credential" in found
    assert "server address" in found
    assert "shots/camera.jpg: image metadata" in found


def test_a_missing_report_fails(tmp_path):
    (tmp_path / "shots").mkdir()
    assert nightly_walk.problems(tmp_path) == [
        "report.html: missing",
        "walkthrough.json: missing",
    ]


def test_setup_python_has_no_pip_cache_in_the_container():
    """0.88.1: in the job container the runner's home cache folder is not
    writable, so setup-python's pip cache step failed the first run on the PC."""
    step = _step("actions/setup-python@")
    assert "cache" not in (step.get("with") or {})


def test_shots_are_small_jpegs_wide_ones_scaled_and_identical_ones_stored_once(tmp_path):
    """Artifact size (0.89.0): JPEG quality 70, at most 1280 px wide, no PNG, no EXIF, duplicates once."""
    out, dest = tmp_path / "out", tmp_path / "dest"
    folder = out / "walkthrough" / "owner"
    for width, size in (("desktop", (2000, 300)), ("phone", (390, 500))):
        (folder / width).mkdir(parents=True)
        for name in ("a", "b"):  # a and b are the same picture
            Image.new("RGB", size, (200, 210, 220)).save(folder / width / f"{name}.png", "PNG")
        Image.effect_noise(size, 40).convert("RGB").save(folder / width / "c.png", "PNG")
    seen: dict = {}
    got = {}
    for width in ("desktop", "phone"):
        for name in ("a", "b", "c"):
            src = (
                str((folder / width / f"{name}.png").relative_to(ROOT))
                if False
                else str(folder / width / f"{name}.png")
            )
            got[width, name] = nightly_report._shot(src, out, dest, False, seen)
    assert got["desktop", "a"] == got["desktop", "b"] != got["desktop", "c"]
    assert got["phone", "a"] == got["phone", "b"]
    files = [p for p in (dest / "shots").rglob("*") if p.is_file()]
    assert files and all(p.suffix == ".jpg" for p in files)  # no PNG
    assert len(files) == 4  # two kinds per width, the repeat stored once
    for p in files:
        with Image.open(p) as img:
            assert img.format == "JPEG" and img.width <= nightly_report.MAX_SHOT_WIDTH
            assert not img.getexif() and "exif" not in img.info
    with Image.open(dest / got["desktop", "a"]) as img:
        assert img.size == (1280, 192)  # scaled, same proportions
    with Image.open(dest / got["phone", "a"]) as img:
        assert img.size == (390, 500)  # phone shots keep their size


def test_the_run_is_red_when_checks_fail_after_the_report_is_up_and_the_commit_marked():
    steps = _job()["steps"]
    build = _step("nightly_report.py --dest")
    upload = _step("actions/upload-artifact@")
    mark = _step("nightly_walk.py mark")
    summary = next(s for s in steps if s.get("name") == "Summary")
    result = _step("nightly_report.py --verdict")
    cleanup = steps[-1]
    order = [steps.index(s) for s in (build, upload, mark, summary, result, cleanup)]
    assert order == sorted(order) and len(set(order)) == 6  # the final check runs after all
    assert "always()" in result["if"] and "steps.due.outputs.run == 'true'" in result["if"]
    assert result["env"]["NAME"] == "${{ steps.due.outputs.name }}"
    assert "continue-on-error" not in result  # a failure here is the point
    assert "regression/out/nightly/$NAME" in result["run"]


def test_a_commit_is_marked_walked_only_when_a_report_was_uploaded():
    """A crash leaves no report: the checks fail, nothing is uploaded, nothing is marked."""
    mark = _step("nightly_walk.py mark")
    upload = _step("actions/upload-artifact@")
    artifact = _step("nightly_walk.py artifact")
    assert mark["if"] == "steps.upload.outcome == 'success'"
    assert "steps.artifact.outcome == 'success'" in upload["if"]
    assert artifact["id"] == "artifact"
    # And the report builder itself refuses to run without the walk's data.
    assert (
        nightly_report.main(["--dest", "/nonexistent-never-written", "--out", "/nonexistent"]) == 1
    )


def _report_with(tmp_path, **counts):
    folder = tmp_path / "report"
    folder.mkdir()
    base = {"checks": 10, "passed": 10, "failed": 0, "pages_errored": 0}
    (folder / "walkthrough.json").write_text(json.dumps({"counts": {**base, **counts}}))
    return folder


def test_the_verdict_is_green_only_when_no_check_failed(tmp_path, capsys):
    assert nightly_report.verdict(_report_with(tmp_path)) == 0
    assert "All checks passed" in capsys.readouterr().out


def test_the_verdict_is_red_for_failed_checks_and_errored_pages(tmp_path, capsys):
    assert nightly_report.verdict(_report_with(tmp_path, failed=3)) == 1
    assert "3 check(s) failed" in capsys.readouterr().out
    other = tmp_path / "second"
    other.mkdir()
    assert nightly_report.verdict(_report_with(other, pages_errored=1)) == 1


def test_the_verdict_is_red_with_no_report_data(tmp_path, capsys):
    assert nightly_report.verdict(tmp_path / "missing") == 1
    assert "did not finish" in capsys.readouterr().out
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "walkthrough.json").write_text("{not json")
    assert nightly_report.verdict(broken) == 1
    assert nightly_report.main(["--verdict", str(broken)]) == 1


def test_the_manual_says_what_a_red_run_means():
    manual = (ROOT / "docs" / "manual" / "sysadmin-setup.md").read_text(encoding="utf-8")
    assert "a red nightly run means some checks failed: open report.html" in manual.lower()


# --- E-1 (0.89.0 security review): a red walk stays red on the nights that skip its commit ----


def test_the_marker_stores_the_verdict_and_the_date(tmp_path):
    sha = "a" * 40
    nightly_walk.mark(sha, tmp_path, "red")
    verdict, when = nightly_walk.read_marker(sha, tmp_path)
    assert verdict == "red" and re.fullmatch(r"\d{4}-\d{2}-\d{2}", when)
    nightly_walk.mark(sha, tmp_path, "green")
    assert nightly_walk.read_marker(sha, tmp_path)[0] == "green"
    nightly_walk.mark(sha, tmp_path, "whatever")  # anything but a clear green is red
    assert nightly_walk.read_marker(sha, tmp_path)[0] == "red"
    nightly_walk.mark(sha, tmp_path)  # no word given: green, as before
    assert nightly_walk.read_marker(sha, tmp_path)[0] == "green"
    assert nightly_walk.read_marker("b" * 40, tmp_path) == ("", "")
    assert nightly_walk.read_marker(sha, None) == ("", "")


def test_an_old_marker_counts_as_green_and_an_unreadable_one_as_red(tmp_path):
    (tmp_path / ("c" * 40)).write_text("2026-12-08T07:31:00+00:00\n")
    assert nightly_walk.read_marker("c" * 40, tmp_path) == ("green", "2026-12-08")
    (tmp_path / ("d" * 40)).write_bytes(b"\xff\xfe\x00")
    assert nightly_walk.read_marker("d" * 40, tmp_path)[0] == "red"


def test_a_skipped_night_says_what_the_earlier_walk_found(tmp_path):
    sha = "e" * 40
    nightly_walk.mark(sha, tmp_path, "red")
    run, why = nightly_walk.due(sha, markers=tmp_path)
    assert run is False and "red" in why
    assert nightly_walk.due(sha, force=True, markers=tmp_path)[0] is True  # force walks again


def test_the_skipped_command_is_red_for_a_red_walk_and_green_otherwise(
    monkeypatch, tmp_path, capsys
):
    sha = "f" * 40
    work = tmp_path / "work" / "checkout"
    work.mkdir(parents=True)
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "self-hosted")
    monkeypatch.setenv("RUNNER_WORKSPACE", str(work))
    monkeypatch.setenv("GITHUB_REPOSITORY", "Owner/Repo")
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setattr(nightly_walk, "head", lambda: sha)
    folder = nightly_walk.marker_dir()
    assert nightly_walk.main(["skipped"]) == 0  # nothing recorded
    nightly_walk.mark(sha, folder, "green")
    assert nightly_walk.main(["skipped"]) == 0
    assert not summary.exists()
    nightly_walk.mark(sha, folder, "red")
    assert nightly_walk.main(["skipped"]) == 1
    line = summary.read_text()
    assert "This commit's last walk on " in line and "failed; see that run's report" in line
    assert "or run with force" in line
    assert "::error::" in capsys.readouterr().out
    # `mark red` through the command line, as the workflow calls it.
    nightly_walk.mark(sha, folder, "green")
    assert nightly_walk.main(["mark", "red"]) == 0
    assert nightly_walk.read_marker(sha, folder)[0] == "red"


def test_a_report_is_kept_one_day_red_or_green(tmp_path, monkeypatch):
    assert nightly_report.RETENTION_DAYS == {"green": 1, "red": 1}
    out = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    assert nightly_report.main(["--classify", str(_report_with(tmp_path, failed=2))]) == 0
    assert out.read_text() == "verdict=red\nretention=1\n"
    out.write_text("")
    green = tmp_path / "ok"
    green.mkdir()
    assert nightly_report.main(["--classify", str(_report_with(green))]) == 0
    assert out.read_text() == "verdict=green\nretention=1\n"
    out.write_text("")
    assert nightly_report.main(["--classify", str(tmp_path / "nothing")]) == 0
    assert out.read_text() == "verdict=red\nretention=1\n"  # no data is red


def test_the_workflow_computes_the_verdict_before_the_upload_and_stores_it_in_the_marker():
    steps = _job()["steps"]
    verdict_step = _step("verdict")
    assert verdict_step["id"] == "verdict" and "--classify" in verdict_step["run"]
    assert "steps.artifact.outcome == 'success'" in verdict_step["if"]
    mark = _step("nightly_walk.py mark")
    assert mark["env"]["VERDICT"] == "${{ steps.verdict.outputs.verdict }}"
    assert 'nightly_walk.py mark "$VERDICT"' in mark["run"]  # no workflow text inside the command
    skipped = _step("nightly_walk.py skipped")
    assert skipped["if"] == "steps.due.outputs.run == 'false'"
    assert steps.index(_step("nightly_walk.py mark")) < steps.index(skipped)
    assert "retention-days: ${{ steps.verdict.outputs.retention }}" in WORKFLOW.read_text()
