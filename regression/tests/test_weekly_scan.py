"""The weekly outside scan (0.124.0, owner 2026-12-16: free tools, ZAP and Nuclei weekly, nothing on
any release): the workflow (.github/workflows/weekly-scan.yml), its Sunday hook in the nightly walk,
the demo site's settings and the results (regression/weekly_scan.py). Fictional data only."""

import json
import os
import re
import subprocess  # nosec B404 - the workflow's own steps
from pathlib import Path

import pytest
import yaml

from core.child_env import child_env
from regression import weekly_scan

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
DIGEST = re.compile(r"@sha256:[0-9a-f]{64}")


def _wf(name="weekly-scan.yml"):
    return yaml.safe_load((WORKFLOWS / name).read_text())


def _on(wf):
    return wf.get("on") or wf.get(True)  # YAML 1.1 reads "on" as True


def _scan():
    return _wf()["jobs"]["scan"]


def _step(name):
    steps = _scan()["steps"]
    exact = [s for s in steps if s.get("name") == name]
    return exact[0] if exact else next(s for s in steps if s.get("name", "").startswith(name))


# --- the workflow ------------------------------------------------------------------------------


def test_never_on_pull_requests_pushes_or_a_schedule_of_its_own():
    # Nothing on any release (owner 2026-12-16): only the nightly walk's Sunday hook and by hand.
    assert set(_on(_wf())) == {"workflow_call", "workflow_dispatch"}
    assert _wf()["permissions"] == {"contents": "read"}
    for job in _wf()["jobs"].values():
        assert "permissions" not in job or job["permissions"] == {"contents": "read"}


def test_not_part_of_ci_result():
    ci = (WORKFLOWS / "ci.yml").read_text()
    assert "weekly-scan" not in ci and "weekly_scan" not in ci


def test_scanners_run_pinned_by_digest_and_listed_for_the_monday_maintenance():
    uses = [s["uses"] for s in _scan()["steps"] if s.get("uses", "").startswith("docker://")]
    assert {u.split("@")[0] for u in uses} == {
        "docker://zaproxy/zap-stable",
        "docker://projectdiscovery/nuclei",
    }
    assert all(DIGEST.search(u) for u in uses)
    upstreams = (ROOT / ".github" / "upstreams.yaml").read_text()
    assert 'source: "docker:zaproxy/zap-stable"' in upstreams
    assert 'source: "docker:projectdiscovery/nuclei"' in upstreams


def test_same_image_and_database_pins_as_the_nightly_walk():
    walk = _wf("nightly-walkthrough.yml")["jobs"]["walkthrough"]
    assert _scan()["container"]["image"] == walk["container"]["image"]
    assert _scan()["services"]["postgres"]["image"] == walk["services"]["postgres"]["image"]


def test_scanner_steps_take_their_values_from_the_environment_not_the_template():
    for step in _scan()["steps"]:
        if step.get("uses", "").startswith("docker://"):
            assert "${{" not in step["with"]["args"]
            assert step.get("continue-on-error") is True  # the report decides the colour


def _command(name: str) -> str:
    """The scanner step's command: its script in regression/scanners/ (args stay plain words)."""
    args = _step(name)["with"]["args"]
    script, *_ = args.split()
    return (ROOT / script).read_text() + "\n" + args


def test_scanner_args_are_plain_words_naming_a_script():
    # The first by-hand run (2026-12-17) ran no scanner: the runner splits a Docker step's args on spaces and
    # does not keep single-quoted text together, so an inline "sh -c '...'" broke.
    for step in _scan()["steps"]:
        if step.get("uses", "").startswith("docker://"):
            args = step["with"]["args"]
            assert re.fullmatch(r"regression/scanners/[a-z]+\.sh( [a-z]+)?", args), args
            assert (ROOT / args.split()[0]).is_file()


def test_nuclei_leaves_out_denial_of_service_and_fuzzing_and_is_rate_limited():
    args = _command("Nuclei")
    assert "-etags dos,fuzz,fuzzing" in args and "-rl 50" in args
    # Aikido (PR 184): HTTP templates only, no out-of-band server, never a template update.
    assert "-pt http" in args and "-ni" in args and "-duc" in args and "-ut" not in args
    assert "scan-templates/http" in args
    # Code, headless and file templates need flags this run never gives.
    assert "-code" not in args and "-headless" not in args


def test_nuclei_templates_come_from_one_pinned_commit():
    step = _step("Nuclei templates (pinned commit)")
    commit = step["env"]["TEMPLATES_COMMIT"]
    assert re.fullmatch(r"[0-9a-f]{40}", commit)
    assert 'test "$(git -C "$dir" rev-parse HEAD)" = "$TEMPLATES_COMMIT"' in step["run"]
    upstreams = (ROOT / ".github" / "upstreams.yaml").read_text()
    assert 'source: "github:projectdiscovery/nuclei-templates"' in upstreams
    text = (WORKFLOWS / "weekly-scan.yml").read_text()
    assert f"TEMPLATES_COMMIT: {commit}  # v" in text


def test_zap_baseline_is_passive_signed_out_and_signed_in():
    assert _step("ZAP baseline (signed out)")["with"]["args"].endswith(" anon")
    assert _step("ZAP baseline (signed in")["with"]["args"].endswith(" board")
    script = _command("ZAP baseline (signed out)")
    assert "zap-baseline.py" in script and "zap-full-scan" not in script
    board = script[script.index("  board)") : script.index("  *)")]
    anon = script[script.index("  anon)") : script.index("  board)")]
    assert "replacer.full_list(0)" in board and "$SCAN_COOKIE" in board
    assert "SCAN_COOKIE" not in anon
    assert "SCAN_COOKIE" not in _step("ZAP baseline (signed out)").get("env", {})
    # The runner's HOME is not writable by the image's zap user (second by-hand run, 2026-12-17).
    assert "export HOME=/home/zap" in script


def test_artifact_holds_only_the_cleaned_results():
    upload = next(s for s in _scan()["steps"] if "upload-artifact" in s.get("uses", ""))
    paths = [p for p in upload["with"]["path"].splitlines() if p.strip()]
    assert paths == ["regression/out/scan/findings.json", "regression/out/scan/summary.md"]
    assert upload["with"]["retention-days"] == 14
    clean = _step("Keep only the cleaned results")
    order = [s.get("name") for s in _scan()["steps"]]
    assert order.index(clean["name"]) < order.index(upload.get("name"))


def test_three_hour_limits():
    for job in _wf()["jobs"].values():
        assert job["timeout-minutes"] >= 180


def _where(tmp_path, runner="pc", ref="refs/heads/main", local_runner=""):
    out = tmp_path / "out"
    out.write_text("")
    step = _wf()["jobs"]["where"]["steps"][0]
    env = {
        "PATH": os.environ["PATH"],
        "GITHUB_OUTPUT": str(out),
        "SCAN_RUNNER": runner,
        "WORKFLOW_REF": ref,
        "LOCAL_RUNNER": local_runner,
    }
    done = subprocess.run(  # nosec B603 B607 - the workflow's own step
        ["bash", "-c", step["run"]], env=child_env(env), capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
    return dict(line.split("=", 1) for line in out.read_text().splitlines())["pc"]


@pytest.mark.parametrize(
    "kw, pc",
    [
        ({}, "true"),
        ({"runner": "github"}, "false"),
        ({"local_runner": "off"}, "false"),
        ({"local_runner": "OFF"}, "false"),
        ({"ref": "refs/heads/feature/x"}, "false"),  # a branch's copy never reaches the PC
    ],
)
def test_only_main_reaches_the_pc(tmp_path, kw, pc):
    assert _where(tmp_path, **kw) == pc


def test_only_this_repository():
    assert _wf()["jobs"]["where"]["if"] == "github.repository == 'legal-copy7045/hoa-portal'"


# --- the Sunday hook in the nightly walk -------------------------------------------------------


def test_nightly_walk_runs_it_on_sundays_after_the_walk_of_main_on_the_pc():
    jobs = _wf("nightly-walkthrough.yml")["jobs"]
    hook = jobs["weekly-scan"]
    assert hook["uses"] == "./.github/workflows/weekly-scan.yml"
    assert hook["needs"] == ["where", "walkthrough"]
    cond = hook["if"]
    assert cond.startswith("always()")  # whatever the walk found
    for part in ("outputs.go == 'true'", "outputs.pc == 'true'", "outputs.sunday == 'true'"):
        assert part in cond
    assert hook["permissions"] == {"contents": "read"}
    assert "secrets" not in hook


@pytest.mark.parametrize("weekday, sunday", [("7", "true"), ("1", "false"), ("6", "false")])
def test_sunday_is_read_from_the_utc_weekday(tmp_path, weekday, sunday):
    out = tmp_path / "out"
    out.write_text("")
    where = _wf("nightly-walkthrough.yml")["jobs"]["where"]
    step = next(s for s in where["steps"] if s.get("id") == "day")
    assert where["outputs"]["sunday"] == "${{ steps.day.outputs.sunday }}"
    env = {"PATH": os.environ["PATH"], "GITHUB_OUTPUT": str(out), "NOW_UTC_WEEKDAY": weekday}
    subprocess.run(["bash", "-c", step["run"]], env=child_env(env), check=True)  # nosec B603 B607
    assert out.read_text().strip() == f"sunday={sunday}"


# --- the demo site's settings --------------------------------------------------------------------


def _settings_hosts(scan_host):
    code = "from regression import scan_settings as s; print(','.join(s.ALLOWED_HOSTS))"
    env = {**os.environ, "SCAN_HOST": scan_host, "DJANGO_SECRET_KEY": "test-only-scan"}  # nosec B105
    return subprocess.run(  # nosec B603 - a fixed command
        [os.sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True
    )


def test_demo_site_allows_only_the_job_containers_address():
    done = _settings_hosts("192.0.2.10")
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip().split(",") == ["127.0.0.1", "localhost", "192.0.2.10"]


@pytest.mark.parametrize("bad", ["*", "example.org", "0.0.0.0/0"])
def test_demo_site_refuses_a_name_or_wildcard(bad):
    assert _settings_hosts(bad).returncode != 0


# --- the results ---------------------------------------------------------------------------------


ZAP = {
    "site": [
        {
            "@name": "http://192.0.2.10:8014",
            "alerts": [
                {
                    "pluginid": "10038",
                    "name": "Content Security Policy (CSP) Header Not Set",
                    "riskcode": "2",
                    "count": "2",
                    "instances": [
                        {"uri": "http://192.0.2.10:8014/accounts/login/?next=/x", "evidence": "e"},
                        {"uri": "http://192.0.2.10:8014/static/app.js", "evidence": "e"},
                    ],
                },
                {
                    "pluginid": "10021",
                    "name": "X-Content-Type-Options Header Missing",
                    "riskcode": "1",
                    "count": "1",
                    "instances": [{"uri": "http://192.0.2.10:8014/", "evidence": "sessionid=x"}],
                },
            ],
        }
    ]
}
NUCLEI = [
    {
        "template-id": "git-config",
        "info": {"name": "Git Configuration - Detect", "severity": "medium"},
        "matched-at": "http://192.0.2.10:8014/.git/config",
    },
    {
        "template-id": "exposed-env",
        "info": {"name": "Environment file", "severity": "high"},
        "matched-at": "http://192.0.2.10:8014/.env?x=1",
    },
]


def _write(folder, zap=True, board=True, nuclei=True):
    folder.mkdir(parents=True, exist_ok=True)
    if zap:
        (folder / "zap-anon.json").write_text(json.dumps(ZAP))
    if board:
        (folder / "zap-board.json").write_text(json.dumps({"site": []}))
    if nuclei:
        (folder / "nuclei.jsonl").write_text("\n".join(json.dumps(n) for n in NUCLEI) + "\n")


def test_findings_keep_paths_only_never_a_host_query_or_evidence(tmp_path):
    folder = tmp_path / "scan"
    _write(folder)
    code = weekly_scan.report(folder)
    saved = (folder / "findings.json").read_text() + (folder / "summary.md").read_text()
    assert "192.0.2.10" not in saved and "8014" not in saved
    assert "next=" not in saved and "x=1" not in saved and "sessionid" not in saved
    findings = json.loads((folder / "findings.json").read_text())["findings"]
    assert [f["risk"] for f in findings] == ["high", "medium", "medium", "low"]
    csp = next(f for f in findings if f["rule"] == "10038")
    assert csp["paths"] == ["/accounts/login/", "/static/app.js"] and csp["count"] == 2
    assert code == 1  # a high finding turns the run red


def test_no_high_finding_is_green(tmp_path):
    folder = tmp_path / "scan"
    _write(folder, nuclei=False)
    (folder / "nuclei.jsonl").write_text("")
    assert weekly_scan.report(folder) == 0
    assert "Weekly scan: 1 medium, 1 low" in weekly_scan.notice(*weekly_scan.collect(folder))


@pytest.mark.parametrize("missing", ["zap", "board", "nuclei"])
def test_a_scanner_that_did_not_run_is_red_and_named(tmp_path, missing):
    folder = tmp_path / "scan"
    _write(folder, **{missing: False})
    _findings, gone = weekly_scan.collect(folder)
    assert len(gone) == 1
    assert weekly_scan.report(folder) == 1
    assert "Did not run" in (folder / "summary.md").read_text()


def test_clean_leaves_only_the_two_result_files(tmp_path, monkeypatch):
    folder = tmp_path / "out" / "scan"
    _write(folder)
    (folder / "zap" / "inner").mkdir(parents=True)
    (folder / "zap" / "inner" / "x.html").write_text("x")
    sessions = tmp_path / "out" / "scan-sessions.json"
    sessions.write_text("{}")
    weekly_scan.report(folder)
    weekly_scan.keep_only_clean(folder)
    assert sorted(p.name for p in folder.iterdir()) == ["findings.json", "summary.md"]
    assert not sessions.exists()


def test_paths_are_capped_and_sorted():
    urls = [f"http://192.0.2.10:8014/p{i}?q=1" for i in (9, 1, 5, 3, 7, 2, 1)]
    assert weekly_scan._paths(urls) == ["/p1", "/p2", "/p3", "/p5", "/p7"]
