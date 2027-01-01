"""The weekly full check computed on GitHub (.github/workflows/full-check.yml, owner 2026-12-01):
Sundays 04:17 UTC and by hand, GitHub's own runner, least permissions, pinned actions, the same
database and browser set-up as CI's page crawl, the simulation, the walkthrough and the quick checks
(the tests and the page crawl run in CI's weekly run, never twice), the reviewer briefs, one
artifact full-check-<sha> kept three days after a privacy check, and a
quiet skip when main has not changed since the newest logged full check."""

import importlib.util
import re
import subprocess  # nosec B404 - runs git in a temporary repository
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "full-check.yml"


def _load_script():
    spec = importlib.util.spec_from_file_location(
        "full_check_script", ROOT / ".github" / "scripts" / "full_check.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


full_check = _load_script()
release_logs = full_check.release_logs


def _wf():
    return yaml.safe_load(WORKFLOW.read_text())


def _job():
    (job,) = _wf()["jobs"].values()
    return job


def _step(job, needle):
    return next(
        s for s in job["steps"] if needle in s.get("run", "") or needle in s.get("uses", "")
    )


def test_runs_weekly_after_ci_and_by_hand_never_on_pull_requests_or_pushes():
    wf = _wf()
    on = wf.get("on") or wf.get(True)  # YAML 1.1 reads "on" as True
    assert set(on) == {"schedule", "workflow_dispatch"}
    assert on["schedule"] == [{"cron": "17 4 * * 0"}]  # Sunday 04:17 UTC
    ci = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())
    ci_on = ci.get("on") or ci.get(True)
    assert ci_on["schedule"] == [{"cron": "17 3 * * 0"}]  # an hour before
    assert on["workflow_dispatch"]["inputs"]["force"]["default"] is False
    assert wf["concurrency"]["cancel-in-progress"] is False


def test_one_job_least_permissions_on_the_pc_with_a_generous_timeout():
    wf = _wf()
    assert wf["permissions"] == {"contents": "read"}
    assert len(wf["jobs"]) == 1
    job = _job()
    assert "permissions" not in job
    # The PC's second test runner (D-CI-BRUCE), main only.
    assert job["runs-on"] == (
        "${{ vars.LOCAL_RUNNER != 'off' && fromJSON('[\"self-hosted\",\"hoa-local\"]') "
        "|| 'ubuntu-24.04' }}"
    )
    assert job["if"] == "github.ref == 'refs/heads/main'"
    # The simulation alone takes 1 to 3 hours; GitHub stops a hosted job at 360 minutes.
    assert 180 <= job["timeout-minutes"] < 360
    # The simulation may use the job's time, leaving 20 minutes or more for briefs and upload.
    sim_minutes = int(job["env"]["REGRESSION_SIM_TIMEOUT"]) / 60
    assert 240 <= sim_minutes <= job["timeout-minutes"] - 20


def test_actions_are_pinned_by_commit_like_ci():
    text = WORKFLOW.read_text()
    uses = [line.strip() for line in text.splitlines() if re.match(r"\s*(- )?uses:", line)]
    assert len(uses) == 3
    for line in uses:
        assert re.search(r"@[0-9a-f]{40}\s+# v\d", line), line
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    for action in ("actions/checkout@", "actions/setup-python@"):
        pin = next(line.split("uses: ")[1] for line in uses if action in line)
        assert pin in ci, action
    sim = (ROOT / ".github" / "workflows" / "simulation.yml").read_text()
    upload = next(line.split("uses: ")[1] for line in uses if "upload-artifact@" in line)
    assert upload in sim
    assert "pull_request_target" not in text and "secrets." not in text
    checkout = _step(_job(), "actions/checkout@")
    assert checkout["with"] == {"fetch-depth": 0, "persist-credentials": False}


def test_same_database_and_browser_set_up_as_the_page_crawl():
    job = _job()
    pages = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())["jobs"]["pages"]
    (db,) = [s for s in pages["steps"] if s.get("name") == "Database"]
    (own,) = [s for s in job["steps"] if s.get("name") == "Database"]
    assert own["env"] == db["env"] and own["run"] == db["run"]
    for key, value in pages["env"].items():
        if key not in ("PGPORT", "PG_NAME"):  # each its own, so they never meet
            assert job["env"][key] == value, key
    assert job["env"]["PGPORT"] != pages["env"]["PGPORT"]
    runs = " ".join(s.get("run", "") for s in job["steps"])
    # From the committed lock file, no install scripts (zizmor adhoc-packages, 0.124.0).
    assert "npm ci --prefix regression --ignore-scripts" in runs
    assert "npm install" not in runs
    # The walk's browser image (browser_run.sh): nothing is installed on the PC.
    crawl = _step(pages, "regression/run.py --stage page")
    stages = _step(job, "regression/run.py --with-walkthrough")
    assert stages["env"]["PLAYWRIGHT_IMAGE"] == crawl["env"]["PLAYWRIGHT_IMAGE"]
    assert "browser_run.sh" in stages["run"] and "browser_run.sh" in crawl["run"]
    # In that container localhost has no database: both addresses name the server's own.
    for name in ("DATABASE_URL", "SIM_DATABASE_BASE"):
        assert re.search(rf'export {name}="postgres://\S+@\$PGHOST:5432', stages["run"]), name
    page_runs = " ".join(s.get("run", "") for s in pages["steps"])
    assert "npm ci --prefix regression --ignore-scripts" in page_runs
    assert "npm install" not in page_runs


def test_the_simulation_and_the_walkthrough_then_the_briefs():
    job = _job()
    stages = _step(job, "regression/run.py --with-walkthrough")
    named = re.findall(r"--stage (\w+)", stages["run"])
    assert named == ["ci", "manual", "simulation"]
    assert stages["continue-on-error"] is True  # failing checks are results for the reviewers
    briefs = _step(job, "run.py brief --full")
    assert "run.py brief --walkthrough" in briefs["run"]
    order = [s.get("id") or s.get("name") or s.get("uses") for s in job["steps"]]
    assert order.index("stages") < order.index("Reviewer briefs") < order.index("artifact")
    result = job["steps"][-2]  # before the clean-up
    assert "steps.stages.outcome" in result["env"]["STAGES"] and "exit 1" in result["run"]


def test_the_walk_reads_pages_in_a_font_as_wide_as_a_readers():
    """GitHub's runner answers the reader's own system font with DejaVu Sans, wider than any
    reader's: 49 labels wrapped there that wrap for nobody (2026-12-27)."""
    stages = _step(_job(), "regression/run.py --with-walkthrough")
    path = stages["env"]["FONTCONFIG_FILE"].removeprefix("${{ github.workspace }}/")
    text = (ROOT / path).read_text()
    assert "<include>/etc/fonts/fonts.conf</include>" in text  # every other font as it was
    for asked in ("system-ui", "sans-serif"):
        rule = text.split(f"<string>{asked}</string>", 1)[1].split("</match>", 1)[0]
        assert 'mode="prepend" binding="strong"><string>Liberation Sans</string>' in rule, asked
    # The portal really asks for the system font first.
    assert "--font: system-ui," in (ROOT / "static" / "css" / "site.css").read_text()


def test_cis_weekly_run_does_what_the_full_check_leaves_out():
    """The full check leaves out the tests and the page crawl: CI does both on main every week."""
    ci = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())
    jobs = ci["jobs"]
    for name, group, needle in (
        ("test-shard", "tests", "pytest"),
        ("pages", "pages", "--stage page"),
    ):
        assert needle in " ".join(s.get("run", "") for s in jobs[name]["steps"]), name
        # Only the changes job decides, and it answers "true" to every group on the schedule.
        assert f"needs.changes.outputs.{group} == 'true'" in jobs[name]["if"], name
        assert "schedule" not in jobs[name]["if"], name


def test_one_artifact_per_commit_kept_three_days_and_only_after_its_check():
    job = _job()
    check = _step(job, "full_check.py artifact")
    upload = _step(job, "actions/upload-artifact@")
    assert upload["with"]["name"] == "full-check-${{ github.sha }}"
    assert upload["with"]["path"] == "regression/out"
    # GitHub starts the Sunday run hours late; the review session reads it on Monday (2026-12-17).
    assert upload["with"]["retention-days"] == 3
    assert upload["with"]["if-no-files-found"] == "error"
    assert check["id"] == "artifact"
    assert "steps.artifact.outcome == 'success'" in upload["if"]
    assert job["steps"].index(check) < job["steps"].index(upload)


def test_every_step_after_the_decision_waits_for_it():
    job = _job()
    steps = job["steps"]
    due = _step(job, "full_check.py due")
    assert due["id"] == "due" and "inputs.force" in due["env"]["FORCE"]
    assert steps.index(due) == 1  # straight after the checkout, before any set-up
    assert steps[-1]["name"] == "Clean up" and steps[-1]["if"] == "always()"
    for step in steps[2:-1]:
        assert step["if"].startswith("steps.due.outputs.run == 'true'"), step


# --- the decision: skip when main has not changed since the newest full check ---------------

RUNS_ROW = (
    "| 2026-11-29 05:00 | `{commit}` | 0.55.0 | full (full check) | 1 | 0 | 0 | 0 | none "
    "| none | [regression](x) |"
)
WALKS_ROW = "| 2026-11-29 05:00 | `{commit}` | 0.55.0 | 11 | 100 | 0 | none | [walkthrough](x) |"


def _git(repo, *args):
    return subprocess.run(  # noqa: S603  # nosec B603 B607
        ["git", *args],  # noqa: S607
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _commit(repo, files, message):
    for rel, text in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    _git(repo, "add", "-A")
    _git(
        repo,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=noreply@github.com",
        "commit",
        "-q",
        "-m",
        message,
    )
    return _git(repo, "rev-parse", "--short=7", "HEAD")


def _log(commit):
    runs = f"{release_logs.RUNS_HEADER}\n|---|\n{RUNS_ROW.format(commit=commit)}\n"
    walks = f"{release_logs.WALKS_HEADER}\n|---|\n{WALKS_ROW.format(commit=commit)}\n"
    return {"regression/RUNS.md": runs, "regression/WALKTHROUGHS.md": walks}


@pytest.fixture
def repo(tmp_path):
    _git(tmp_path, "init", "-q", "-b", "main")
    return tmp_path


def test_no_logged_full_check_runs(repo):
    _commit(repo, {"app.py": "x = 1\n"}, "first")
    run, why = full_check.due(root=repo)
    assert run and "no full check" in why


def test_only_run_records_since_the_full_check_skips(repo):
    tested = _commit(repo, {"app.py": "x = 1\n"}, "tested")
    _commit(repo, _log(tested), "log the full check")
    _commit(repo, {"regression/published.yaml": "regression: x\n"}, "publish")
    run, why = full_check.due(root=repo)
    assert not run and tested in why
    # By hand with force it runs all the same.
    assert full_check.due(force=True, root=repo)[0]


def test_head_is_the_full_checks_commit_skips(repo):
    tested = _commit(repo, {"app.py": "x = 1\n"}, "tested")
    for rel, text in _log(tested).items():  # the row names HEAD itself (not committed here)
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    run, why = full_check.due(root=repo)
    assert not run and tested in why


def test_a_code_change_after_the_full_check_runs(repo):
    tested = _commit(repo, {"app.py": "x = 1\n"}, "tested")
    _commit(repo, _log(tested), "log the full check")
    _commit(repo, {"app.py": "x = 2\n"}, "change")
    run, why = full_check.due(root=repo)
    assert run and "1 file(s) changed" in why


def test_a_suite_change_counts_as_a_change(repo):
    tested = _commit(repo, {"app.py": "x = 1\n"}, "tested")
    _commit(repo, _log(tested), "log")
    _commit(repo, {"regression/catalogue/new.yaml": "- feature: x\n"}, "catalogue")
    assert full_check.due(root=repo)[0]


def test_a_full_check_on_a_squash_merged_branch_covers_main(repo):
    _commit(repo, {"app.py": "x = 1\n"}, "base")
    _git(repo, "checkout", "-q", "-b", "feature")
    tested = _commit(repo, {"app.py": "x = 2\n"}, "feature work")
    _git(repo, "checkout", "-q", "main")
    _commit(repo, {"app.py": "x = 2\n", **_log(tested)}, "squash merge with the log")
    run, why = full_check.due(root=repo)
    assert not run, why


def test_a_full_check_commit_missing_from_the_clone_runs(repo):
    _commit(repo, {"app.py": "x = 1\n", **_log("0123abc")}, "log names an unknown commit")
    run, why = full_check.due(root=repo)
    assert run and "not in this clone" in why


def test_a_regression_only_row_is_not_a_full_check(repo):
    tested = _commit(repo, {"app.py": "x = 1\n"}, "tested")
    log = _log(tested)
    log["regression/WALKTHROUGHS.md"] = f"{release_logs.WALKS_HEADER}\n|---|\n"
    _commit(repo, log, "a regression without the walkthrough")
    assert full_check.due(root=repo)[0]


def test_due_writes_the_step_output(repo, monkeypatch, capsys):
    tested = _commit(repo, {"app.py": "x = 1\n"}, "tested")
    _commit(repo, _log(tested), "log")
    output = repo / "out.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr(full_check, "ROOT", repo)
    monkeypatch.setattr(
        full_check, "due", lambda force=False: (force, "forced" if force else "unchanged")
    )
    monkeypatch.setenv("FORCE", "false")
    assert full_check.main(["due"]) == 0
    assert output.read_text() == "run=false\n"
    monkeypatch.setenv("FORCE", "true")
    full_check.main(["due"])
    assert output.read_text().splitlines()[-1] == "run=true"
    assert "full check" in capsys.readouterr().out


# --- the artifact: expected types, no sign-in material, privacy guard ------------------------

PNG = b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR" + b"\0" * 17 + b"\0\0\0\0IEND\xaeB`\x82"


def _out(tmp_path):
    out = tmp_path / "out"
    (out / "logs").mkdir(parents=True)
    (out / "briefs").mkdir()
    (out / "walkthrough" / "owner" / "phone").mkdir(parents=True)
    (out / "unit.json").write_text('{"results": []}')
    (out / "unit-lane0.xml").write_text("<testsuite/>")
    (out / "logs" / "unit-lane0.log").write_text("1 passed\n")
    (out / "briefs" / "bugs.md").write_text("# Brief\n")
    (out / "walkthrough" / "owner" / "phone" / "home.png").write_bytes(PNG)
    return out


def test_a_clean_output_passes(tmp_path):
    out = _out(tmp_path)
    assert full_check.clean(out) == []
    assert full_check.problems(out) == []


def test_sign_in_material_and_snapshots_are_removed_before_the_check(tmp_path):
    out = _out(tmp_path)
    for name in full_check.SIGN_IN_FILES:
        (out / name).write_text("{}")
    (out / "simulation").mkdir()
    (out / "simulation" / "month-06.dump").write_bytes(b"PGDMP")
    (out / "media" / "hoa_reg_pages").mkdir(parents=True)
    (out / "flow-files").mkdir()
    (out / "flow-files" / "w9-walk.pdf").write_bytes(b"%PDF-1.7")  # refused on 2026-12-13
    removed = full_check.clean(out)
    assert set(removed) == set(full_check.SIGN_IN_FILES) | {"simulation/", "media/", "flow-files/"}
    assert full_check.problems(out) == []
    assert not (out / "simulation").exists()


def test_the_pcs_folder_names_never_reach_the_public_artifact(tmp_path):
    home = "/home/morgan"
    runner = f"{home}/actions-runner/_work"
    (tmp_path / "logs").mkdir()
    log = tmp_path / "logs" / "ci.log"
    log.write_text(f"{runner}/Portal/Portal/core/x.py {runner}/_tool/python {home}/.cache\n")
    (tmp_path / "shot.png").write_bytes(home.encode())
    environ = {
        "GITHUB_WORKSPACE": f"{runner}/Portal/Portal",
        "RUNNER_WORKSPACE": f"{runner}/Portal",
        "HOME": home,
    }
    assert full_check.leave_out_folders(tmp_path, environ) == 1
    assert log.read_text() == "checkout/core/x.py runner/_tool/python home/.cache\n"
    assert full_check.leave_out_folders(tmp_path, {"HOME": "/"}) == 0


def test_unexpected_file_types_links_and_binaries_fail(tmp_path):
    out = _out(tmp_path)
    (out / "dump.sql.gz").write_bytes(b"\x1f\x8b")
    (out / "logs" / "odd.log").write_bytes(b"\0\1\2")
    (out / "fake.png").write_text("not a picture")
    (out / "link.json").symlink_to(out / "unit.json")
    (out / "walk-secrets.json").write_text("{}")  # left behind: never uploaded
    found = full_check.problems(out)
    assert any(f.startswith("dump.sql.gz:") and "file type" in f for f in found)
    assert any(f.startswith("logs/odd.log:") and "binary" in f for f in found)
    assert any(f.startswith("fake.png:") for f in found)
    assert any(f.startswith("link.json:") for f in found)
    assert any(f.startswith("walk-secrets.json:") for f in found)


def test_the_privacy_guard_reads_every_text_file(tmp_path, monkeypatch):
    out = _out(tmp_path)
    key = "-----BEGIN " + "PRIVATE KEY-----"
    (out / "logs" / "page-server.log").write_text(f"ok\n{key}\n")
    found = full_check.problems(out)
    assert found == ["logs/page-server.log:2: looks like a credential"]
    assert key not in " ".join(found)  # the matched text is never repeated
    monkeypatch.setenv("PRIVACY_DENYLIST", "made-up private term")
    (out / "logs" / "page-server.log").write_text("a Made-Up Private Term here\n")
    assert full_check.problems(out) == ["logs/page-server.log:1: matches private term #1"]


def test_image_metadata_fails(tmp_path):
    out = _out(tmp_path)
    exif = PNG[:8] + b"\0\0\0\x04eXIf" + b"MM\0*" + b"\0\0\0\0" + PNG[8:]
    (out / "walkthrough" / "owner" / "phone" / "home.png").write_bytes(exif)
    assert full_check.problems(out) == ["walkthrough/owner/phone/home.png: image metadata"]


def test_the_artifact_command_cleans_then_checks(tmp_path, monkeypatch):
    out = _out(tmp_path)
    (out / "page-sessions.json").write_text("{}")
    monkeypatch.setattr(full_check, "OUT", out)
    monkeypatch.setattr(full_check.clean, "__defaults__", (out,))
    monkeypatch.setattr(full_check.problems, "__defaults__", (out,))
    assert full_check.main(["artifact"]) == 0
    assert not (out / "page-sessions.json").exists()
    (out / "x.bin").write_bytes(b"1")
    assert full_check.main(["artifact"]) == 1
