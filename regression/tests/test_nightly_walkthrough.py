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
    (job,) = _wf()["jobs"].values()
    return job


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
    assert on["schedule"] == [{"cron": "31 7 * * *"}]  # 2:31 AM Eastern
    inputs = on["workflow_dispatch"]["inputs"]
    assert inputs["ref"]["default"] == "main"
    assert inputs["runner"]["default"] == "pc" and inputs["runner"]["options"] == ["pc", "github"]
    assert inputs["force"]["default"] is False
    assert wf["concurrency"] == {"group": "nightly-walkthrough", "cancel-in-progress": False}
    text = WORKFLOW.read_text()
    assert "pull_request" not in text and "${{ secrets." not in text


def test_one_job_on_the_walk_runner_for_this_repository_only_least_permissions():
    wf = _wf()
    assert wf["permissions"] == {"contents": "read"}
    assert len(wf["jobs"]) == 1
    job = _job()
    assert "permissions" not in job
    assert job["timeout-minutes"] >= 180  # owner 2026-12-04: nothing under 3 hours
    assert "github.repository == 'legal-copy7045/hoa-portal'" in job["if"]
    # Its own runner (owner 2026-12-09), never CI's: a pull request's tests never wait behind it.
    assert '["self-hosted","hoa-walk"]' in job["runs-on"]
    assert "hoa-local" not in job["runs-on"]
    assert "inputs.runner == 'github' && 'ubuntu-24.04'" in job["runs-on"]


def test_the_schedule_waits_for_the_owner_to_switch_it_on_by_hand_always_works():
    job = _job()
    assert "(github.event_name != 'schedule' || vars.NIGHTLY_WALK == 'on')" in job["if"]


def test_runs_in_the_playwright_image_pinned_by_digest_matching_the_repo_version():
    job = _job()
    image = job["container"]["image"]
    version = job["env"]["PLAYWRIGHT_VERSION"]
    assert re.fullmatch(
        rf"mcr\.microsoft\.com/playwright:v{re.escape(version)}-noble@sha256:[0-9a-f]{{64}}", image
    )
    ci = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())
    assert ci["jobs"]["pages"]["env"]["PLAYWRIGHT_VERSION"] == version
    assert job["env"]["PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD"] == "1"
    runs = " ".join(s.get("run", "") for s in job["steps"])
    assert "playwright install" not in runs and "sudo" not in runs  # nothing installed on the PC


def test_actions_reuse_the_repositorys_own_pins():
    text = WORKFLOW.read_text()
    uses = [line.split("uses: ")[1] for line in text.splitlines() if "uses: " in line]
    assert len(uses) == 3
    others = "".join(
        p.read_text() for p in (ROOT / ".github" / "workflows").glob("*.yml") if p != WORKFLOW
    )
    for pin in uses:
        assert re.search(r"@[0-9a-f]{40}\s+# v\d", pin), pin
        assert pin in others, pin  # no action new to the repository
    checkout = _step("actions/checkout@")
    assert checkout["with"]["persist-credentials"] is False


def test_the_ref_is_a_branch_name_checked_before_checkout_and_reaches_shell_by_env():
    job = _job()
    first = job["steps"][0]
    assert "WALK_REF" in first["run"] and "refs/*" in first["run"] and "pull/*" in first["run"]
    assert job["env"]["WALK_REF"] == "${{ inputs.ref || 'main' }}"
    assert "${{ inputs" not in "".join(s.get("run", "") for s in job["steps"])
    assert _step("actions/checkout@")["with"]["ref"] == "${{ env.WALK_REF }}"
    pins = _step("nightly_walk.py pins")
    assert pins["if"] == "env.WALK_RUNNER == 'pc' && env.WALK_REF != 'main'"
    setup = _step("actions/setup-python@")
    assert job["steps"].index(pins) < job["steps"].index(setup)  # before anything is installed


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
    assert service["image"] == ci["jobs"]["pages"]["services"]["postgres"]["image"]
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
    assert upload["with"]["retention-days"] == 7
    assert "steps.artifact.outcome == 'success'" in upload["if"]
    assert mark["if"] == "steps.upload.outcome == 'success'"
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


def test_pins_read_with_or_without_pyyaml_match_changes_yaml(monkeypatch):
    text = (ROOT / ".github" / "changes.yaml").read_text()
    with_yaml = nightly_walk.pin_patterns(text)
    assert with_yaml == yaml.safe_load(text)["groups"]["pins"]
    import builtins

    real = builtins.__import__

    def no_yaml(name, *args, **kwargs):
        if name == "yaml":
            raise ImportError(name)
        return real(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_yaml)
    assert nightly_walk.pin_patterns(text) == with_yaml
    monkeypatch.undo()
    changed = nightly_walk.pinned_changes(
        ["requirements/base.txt", "templates/base.html", ".github/workflows/ci.yml"]
    )
    assert changed == ["requirements/base.txt", ".github/workflows/ci.yml"]


# --- the report builder ------------------------------------------------------------------------


def _png(path: Path, size=(40, 60)) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, (200, 210, 220)).save(path, "PNG")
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
