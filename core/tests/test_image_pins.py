"""Infrastructure images are pinned only together with a way to test and
upgrade them (external review 2026-11-26, D57): each compose image carries a
version tag and a digest, Dependabot's docker-compose ecosystem proposes the
updates, and CI validates, builds and scans every proposal. Also the CI
security gates (secret scan, image scan, CodeQL, page crawl)."""

import re
import tomllib
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
COMPOSE_FILES = ("docker-compose.yml", "docker-compose.tunnel.yml")
WORKFLOWS = ROOT / ".github" / "workflows"
PINNED = re.compile(r"^[a-z0-9./-]+:[A-Za-z0-9._-]+@sha256:[0-9a-f]{64}$")


class _ComposeLoader(yaml.SafeLoader):
    """Compose's own tags (!reset, !override) read as plain values."""


for _tag in ("!reset", "!override"):
    _ComposeLoader.add_constructor(
        _tag,
        lambda loader, node: (
            loader.construct_sequence(node)
            if isinstance(node, yaml.SequenceNode)
            else loader.construct_mapping(node)
            if isinstance(node, yaml.MappingNode)
            else loader.construct_scalar(node)
        ),
    )


def load_compose(name: str) -> dict:
    with open(ROOT / name, encoding="utf-8") as fh:
        return yaml.load(fh, Loader=_ComposeLoader)  # noqa: S506  # nosec B506 - SafeLoader subclass


def _images():
    for name in COMPOSE_FILES:
        for service, spec in (load_compose(name).get("services") or {}).items():
            if "image" in spec and spec["image"] != "oak-creek-portal:local":
                yield name, service, spec["image"]


def test_every_infrastructure_image_has_a_version_and_a_digest():
    seen = {}
    for name, service, image in _images():
        seen[service] = image
        assert PINNED.match(image), f"{name} {service}: {image} needs tag@sha256:digest"
        tag = image.split("@")[0].split(":")[1]
        assert tag not in ("latest", "stable", "edge"), f"{service} follows a moving tag"
    assert {"postgres", "seaweedfs", "mailpit", "clamav", "cloudflared"} <= set(seen)
    # The portal's own image is built locally and never pulled.
    assert load_compose("docker-compose.yml")["x-app"]["image"] == "oak-creek-portal:local"


def test_the_app_image_base_is_pinned_by_digest():
    """SEC-002 (0.52.0 full check): the Dockerfile's base is tag@sha256 too,
    so a build cannot change base between runs; Dependabot's docker
    ecosystem bumps both."""
    froms = [
        line.split()[1]
        for line in (ROOT / "Dockerfile").read_text().splitlines()
        if line.startswith("FROM ")
    ]
    assert froms, "no FROM line"
    for image in froms:
        assert PINNED.match(image), f"Dockerfile: {image} needs tag@sha256:digest"
        assert image.startswith("python:3.13-slim-bookworm@sha256:")


def test_the_dockerfile_frontend_is_pinned_by_digest():
    """0.137.0 review SEC-001: the ``# syntax=`` frontend image runs the build, so it is
    tag@sha256 like the base."""
    first = (ROOT / "Dockerfile").read_text().splitlines()[0]
    match = re.match(r"^#\s*syntax=(\S+)$", first)
    assert match, "the Dockerfile starts with its # syntax= line"
    assert PINNED.match(match.group(1)), f"Dockerfile: {match.group(1)} needs tag@sha256:digest"
    assert match.group(1).startswith("docker/dockerfile:1")


def test_dependabot_proposes_every_pinned_image():
    config = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text())
    ecosystems = {u["package-ecosystem"]: u for u in config["updates"]}
    compose = ecosystems["docker-compose"]
    assert compose["directory"] == "/"
    # Dependabot's docker-compose file pattern (dependabot-core
    # docker/lib/dependabot/docker_compose/file_fetcher.rb) must find both files.
    pattern = re.compile(r"(docker-)?compose(-[\w]+)?(?>\.[\w-]+)?\.ya?ml", re.I)
    for name in COMPOSE_FILES:
        assert pattern.fullmatch(name), name
    # A Postgres major version is a planned dump and restore, not a weekly PR.
    assert {"dependency-name": "postgres", "update-types": ["version-update:semver-major"]} in (
        compose["ignore"]
    )
    for kept in ("pip", "github-actions", "docker"):
        assert kept in ecosystems


def test_no_daily_pull_of_latest_on_the_vm():
    start = (ROOT / "infra" / "poc" / "start-portal.sh").read_text()
    assert "cloudflared:latest" not in start
    assert "pull cloudflared" not in start
    assert "systemctl enable --now hoa-cloudflared-update.timer" not in start
    # VMs that still have the old timer lose it on the next update.
    assert "systemctl disable --now hoa-cloudflared-update.timer" in start
    for path in (ROOT / "infra").rglob("*.sh"):
        assert ":latest" not in path.read_text(), path


def _workflow(name):
    return yaml.safe_load((WORKFLOWS / name).read_text())


def _uses(workflow):
    return [
        step["uses"]
        for job in workflow["jobs"].values()
        for step in job.get("steps", [])
        if "uses" in step
    ]


def test_every_action_is_pinned_by_commit_with_a_version_comment():
    for path in WORKFLOWS.glob("*.yml"):
        text = path.read_text()
        for line in text.splitlines():
            if re.match(r"\s*(- )?uses:", line):
                ref = line.split("uses:", 1)[1].strip()
                if ref.startswith("./.github/workflows/"):
                    continue  # this repository's own reusable workflow, at the caller's commit
                if ref.startswith("docker://"):
                    # A container step (0.124.0): an image by digest, its version beside it.
                    assert re.search(r"@sha256:[0-9a-f]{64}\s+# v?\d", line), f"{path.name}: {ref}"
                    continue
                assert re.search(r"@[0-9a-f]{40}\s+# v\d", line), f"{path.name}: {line.strip()}"
        assert "pull_request_target" not in text
        assert "permissions:" in text


STANDARDS = "suspicious-goose/project-standards/.github/workflows/"


def _triggers(workflow):
    return workflow[True] if True in workflow else workflow["on"]  # YAML 1.1 reads "on" as True


def _reusable(workflow, name):
    """The job calling the standard's reusable workflow `name`, pinned by commit."""
    jobs = [
        job
        for job in workflow["jobs"].values()
        if job.get("uses", "").startswith(STANDARDS + name + "@")
    ]
    assert jobs, f"no job uses the standard's {name}"
    for job in jobs:
        assert re.fullmatch(STANDARDS + re.escape(name) + r"@[0-9a-f]{40}", job["uses"])
    return jobs


def test_ci_keeps_the_known_gates_and_ci_result_needs_them_all():
    ci = _workflow("ci.yml")
    jobs = ci["jobs"]
    assert {"checks", "audit", "test-shard", "image-scan", "pages"} <= set(jobs)
    scan = jobs["image-scan"]["steps"]
    trivy = next(s for s in scan if "aquasecurity/trivy-action" in s.get("uses", ""))
    assert trivy["with"]["severity"] == "HIGH,CRITICAL"
    assert trivy["with"]["ignore-unfixed"] is True and trivy["with"]["exit-code"] == "1"
    assert any("GITHUB_STEP_SUMMARY" in s.get("run", "") for s in scan)
    pages = jobs["pages"]
    assert pages["timeout-minutes"] >= 180  # owner 2026-12-04: never under 3 hours
    assert any("run.py --stage page" in s.get("run", "") for s in pages["steps"])
    # D90: ci-result is the one required check; it needs every other job and
    # fails when any of them failed or was cancelled.
    gate = jobs["ci-result"]
    # flaky-record (D-TIMING) is waited for, never counted (regression/tests/test_flaky.py).
    assert set(gate["needs"]) == set(jobs) - {"ci-result"}
    assert gate["if"].startswith("always()")
    assert "failure|cancelled" in gate["steps"][0]["run"]
    # The quick checks in one job (D-CI-BRUCE): each runs whatever the one before it found.
    steps = {s.get("name"): s for s in jobs["checks"]["steps"] if "run" in s}
    for name, needle in (
        ("gitleaks", "gitleaks.sh"),
        ("compose files", "docker-compose.tunnel.yml config"),
        ("versions (VERSION, CHANGELOG.md, .github/versions.yaml)", "check_versions.py"),
        ("ruff", "ruff check . && ruff format --check ."),
        ("zizmor (workflow security)", "zizmor --offline"),
        ("bandit", "bandit -q -c pyproject.toml -r ."),
    ):
        assert needle in steps[name]["run"], name
        assert "!cancelled()" in steps[name]["if"], name
    assert not any("continue-on-error" in s for s in jobs["checks"]["steps"])


def test_every_job_has_a_timeout_and_the_workflows_least_permissions():
    for path in WORKFLOWS.glob("*.yml"):
        wf = yaml.safe_load(path.read_text())
        assert wf["permissions"] == {"contents": "read"}, path.name
        for name, job in wf["jobs"].items():
            if "uses" not in job:  # reusable workflows set their own timeouts
                # Owner 2026-12-04: no job limit under 3 hours (GitHub's own cap is 6).
                assert 180 <= job.get("timeout-minutes", 0) <= 360, f"{path.name}: {name}"
    jobs = _workflow("ci.yml")["jobs"]
    widened = {n for n, j in jobs.items() if j.get("permissions")}
    assert widened == {"release", "flaky-record", "ci-result"}
    # D-AIKIDO-LAST: ci-result reads the pull request's review conversations; D-STAND-IN: and the
    # head commit's checks (is CodeRabbit's review still running), nothing more.
    assert jobs["ci-result"]["permissions"] == {
        "contents": "read",
        "pull-requests": "read",
        "checks": "read",
        "issues": "read",
    }
    assert jobs["release"]["permissions"] == {"contents": "write"}
    # D-TIMING: the record of timing failures reads the run's warnings and writes issues only.
    assert jobs["flaky-record"]["permissions"] == {
        "actions": "read",
        "checks": "read",
        "contents": "read",
        "issues": "write",
    }


def test_secret_scan_covers_the_whole_history_weekly_and_fails_on_findings():
    # D57 gitleaks, a step of ci.yml's job "checks" (D-CI-BRUCE; was the standard's gitleaks.yml):
    # a pull request's commits; the whole history on the weekly and manual runs.
    job = _workflow("ci.yml")["jobs"]["checks"]
    (step,) = [s for s in job["steps"] if s.get("name") == "gitleaks"]
    assert step["env"]["FULL"] == "${{ needs.changes.outputs.full }}"
    assert re.fullmatch(
        r"ghcr\.io/gitleaks/gitleaks:v[\d.]+@sha256:[0-9a-f]{64}", step["env"]["IMAGE"]
    )
    script = (ROOT / ".github" / "scripts" / "gitleaks.sh").read_text()
    # The allowances are the default branch's, never the pull request's.
    assert 'git show "origin/${DEFAULT_BRANCH}:.gitleaks.toml"' in script and "--redact" in script
    assert "--ignore-gitleaks-allow" in script and "-e .gitleaksignore" in script
    assert not (WORKFLOWS / "secrets.yml").exists()
    config = tomllib.loads((ROOT / ".gitleaks.toml").read_text())
    assert config["extend"]["useDefault"] is True
    # Strict scanning (D143 addendum): the pinned gitleaks 8.24 reads only the
    # singular [allowlist]; no plural tables remain, and the one table holds
    # exact published values only: no paths, no stop words, no wildcards.
    assert "allowlists" not in config
    allow = config["allowlist"]
    assert not allow.get("paths") and not allow.get("stopwords")
    assert allow["regexes"]
    for value in allow["regexes"]:
        assert not re.search(r"[.*+?|()\[\]{}^$]", value), value


def test_privacy_guard_runs_on_pull_requests_and_the_private_terms_on_main():
    ci = _workflow("ci.yml")
    checks = ci["jobs"]["checks"]
    assert checks["if"] == "github.event_name != 'push'"
    (guard,) = [s for s in checks["steps"] if s.get("name") == "privacy guard"]
    # Main's copy of the guard, so a pull request cannot weaken it.
    assert 'git show "origin/${DEFAULT_BRANCH}:.github/scripts/privacy_guard.py"' in guard["run"]
    jobs = {job.get("with", {}).get("denylist", False): job for job in _reusable(ci, "privacy.yml")}
    assert set(jobs) == {True}
    assert "github.event_name == 'push'" in jobs[True]["if"]
    # Only the one secret it reads, never every secret (zizmor secrets-inherit, 0.124.0).
    assert jobs[True]["secrets"] == {"PRIVACY_DENYLIST": "${{ secrets.PRIVACY_DENYLIST }}"}
    assert "secrets: inherit" not in "".join(p.read_text() for p in WORKFLOWS.glob("*.yml"))
    assert (ROOT / ".github" / "scripts" / "privacy_guard.py").is_file()


def test_codeql_scans_actions_python_and_javascript_weekly():
    # D86 (the owner: "Schedule codeQL weekly"): weekly and on demand only.
    wf = _workflow("codeql.yml")
    triggers = _triggers(wf)
    assert "schedule" in triggers and "workflow_dispatch" in triggers
    assert "pull_request" not in triggers and "push" not in triggers
    assert triggers["schedule"] == [{"cron": "17 5 * * 0"}]  # Sunday, two hours after CI
    (job,) = _reusable(wf, "codeql.yml")
    languages = set(yaml.safe_load(job["with"]["languages"]))
    assert languages == {"actions", "python", "javascript-typescript"}
    assert job["permissions"]["security-events"] == "write"
    # Its terms allow private code only with GitHub's paid Code Security: skipped once private.
    assert job["if"] == "${{ !github.event.repository.private }}"


def test_ci_is_economical():
    """D86, kept by D90: nothing on drafts, no re-test on merge to main (only
    the private-terms check and the release path), the slow groups only when a
    pull request touches what they test, a weekly full run, two test shards,
    one image build per run."""
    ci = _workflow("ci.yml")
    triggers = _triggers(ci)
    assert set(triggers) == {"pull_request", "push", "schedule", "workflow_dispatch"}
    assert triggers["push"] == {"branches": ["main"]}
    assert triggers["schedule"] == [{"cron": "17 3 * * 0"}]  # Sunday 03:17 UTC
    jobs = ci["jobs"]
    assert "draft" in jobs["changes"]["if"] and jobs["ci-result"]["if"] == "always()"
    # ci-result runs on a draft and fails there (0.56.0): a skipped required check counts as passed.
    # Every other job waits for "changes", so a draft (changes skipped) runs nothing.
    for name, job in jobs.items():
        if name not in ("changes", "ci-result"):
            needs = job["needs"] if isinstance(job["needs"], list) else [job["needs"]]
            assert "changes" in needs, name
    # On a push to main only the private-terms check and the release run.
    assert jobs["checks"]["if"] == "github.event_name != 'push'"
    assert "github.event_name != 'push'" in jobs["flaky-record"]["if"]
    # The page crawl follows the quick checks on the same runner, whatever they found.
    assert jobs["pages"]["if"] == "${{ !cancelled() && needs.changes.outputs.pages == 'true' }}"
    for name, group in (("test-shard", "tests"), ("image-scan", "image")):
        assert jobs[name]["if"] == f"needs.changes.outputs.{group} == 'true'", name
    assert "needs.changes.outputs.lockfiles" in jobs["audit"]["if"]
    assert jobs["release"]["if"] == "needs.changes.outputs.release == 'true'"
    # Few shards: four on GitHub's runners (owner 2026-12-10, D-SPEED F; was two), used only
    # for forks, Dependabot and pinned-dependency changes; one job on the owner's PC (D160).
    from core.tests.test_ci_local_runner import where

    assert len(where(own_branch=False, local_runner="")["test_shards"]) == 4
    assert len(where(own_branch=True, local_runner="")["test_shards"]) == 1
    builds = [
        n
        for n, j in jobs.items()
        for s in j.get("steps", [])
        if "docker build" in s.get("run", "") or "build_image.sh" in s.get("run", "")
    ]
    assert builds == ["image-scan"]  # built once, in image-scan
    assert ci["concurrency"]["cancel-in-progress"] == "${{ github.event_name == 'pull_request' }}"
    deps = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text())
    for update in deps["updates"]:
        assert update["schedule"] == {"interval": "weekly", "day": "sunday", "time": "00:30"}
        (group,) = update["groups"].values()
        assert group["update-types"] == ["minor", "patch"], update["package-ecosystem"]
    auto = _workflow("dependabot-automerge.yml")
    (job,) = _reusable(auto, "dependabot-automerge.yml")
    # Standard 1.3.0: runs after CI (workflow_run) and confirms ci-result on that exact commit.
    # 0.117 (Aikido scan): the repository is public, so the actor alone is not
    # enough; the run must be a pull request from Dependabot's own branch here.
    cond = " ".join(job["if"].split())
    assert "github.event.workflow_run.actor.login == 'dependabot[bot]'" in cond
    assert "github.event.workflow_run.event == 'pull_request'" in cond
    assert "github.event.workflow_run.head_repository.full_name == github.repository" in cond
    assert "startsWith(github.event.workflow_run.head_branch, 'dependabot/')" in cond
    assert "||" not in cond  # every part must hold
    trig = auto.get(True) or auto.get("on")
    assert trig["workflow_run"]["workflows"] == [ci["name"]]
    assert job["permissions"]["checks"] == "read"


def _groups(path: str) -> set[str]:
    cfg = yaml.safe_load((ROOT / ".github" / "changes.yaml").read_text())

    def hit(patterns):
        return any(re.search(p, path) for p in patterns or [])

    if hit(cfg["ignore"]):
        return set()
    found = {g for g, pats in cfg["groups"].items() if hit(pats)}
    return set(cfg["groups"]) if hit(cfg["shared"]) or not found else found


@pytest.mark.parametrize(
    ("path", "groups"),
    [
        ("docs/decisions.md", set()),
        ("regression/RUNS.md", set()),
        ("README.md", set()),
        ("docs/claude/ledger.md", {"tests"}),  # CLAUDE.md's move check reads it
        ("CLAUDE.md", {"tests"}),
        ("ledger/services.py", {"tests"}),
        ("templates/base.html", {"tests", "pages", "walk", "sweeps"}),
        ("core/navigation.py", {"tests", "pages", "walk", "sweeps"}),
        ("Dockerfile", {"tests", "image", "pins"}),
        ("docker-compose.yml", {"tests", "image"}),
        ("regression/layout_rules.js", {"tests", "walk"}),  # 0.110: the walk gate
        (
            "requirements/base.txt",
            {"tests", "image", "pages", "walk", "demo", "sweeps", "lockfiles", "pins"},
        ),
        (
            ".github/workflows/ci.yml",
            {"tests", "image", "pages", "walk", "demo", "sweeps", "lockfiles", "pins"},
        ),
        (
            "somewhere/new.unknown",
            {"tests", "image", "pages", "walk", "demo", "sweeps", "lockfiles", "pins"},
        ),
        # D-CI-HALF: the demo-seed rebuild tests and the full page sweeps on a pull request
        ("community/demo/states.py", {"tests", "demo", "sweeps"}),
        ("finance/views.py", {"tests", "pages", "walk"}),
        ("templates/partials/waiting_strip.html", {"tests", "pages", "walk", "sweeps"}),
        ("templates/partials/mode_switch.html", {"tests", "pages", "walk", "sweeps"}),
        ("core/mode_views.py", {"tests", "pages", "walk", "sweeps"}),
    ],
)
def test_changes_start_the_right_groups(path, groups):
    assert _groups(path) == groups


def test_release_path_and_versions_files():
    """STANDARD.md 2: the release notes come from CHANGELOG.md; the version
    check and the upstream list the weekly maintenance reads exist."""
    for name in ("changes.py", "check_versions.py", "release_notes.py", "privacy_guard.py"):
        assert (ROOT / ".github" / "scripts" / name).is_file(), name
    assert yaml.safe_load((ROOT / ".github" / "versions.yaml").read_text()) == []
    ups = yaml.safe_load((ROOT / ".github" / "upstreams.yaml").read_text())
    assert {"Playwright (page crawl and walkthrough browser)", "PostgreSQL major line"} <= {
        u["name"] for u in ups
    }
    std = yaml.safe_load((ROOT / ".github" / "standard.yaml").read_text())
    assert std["standard"] == STANDARD_VERSION and std["beyond"] and std["exceptions"]


# The standard this repository is pinned to (D90): standard.yaml and every call
# of a reusable workflow name the same release, by commit with its version comment.
STANDARD_VERSION = "1.7.1"
STANDARD_COMMIT = "2e0a17c5d8cfb8788c58b3aac975456c4ec2aa0c"


def test_every_reusable_workflow_is_pinned_to_the_standard_release():
    calls = []
    for path in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
        for line in path.read_text().splitlines():
            if STANDARDS in line:
                calls.append(line)
                assert line.rstrip().endswith(f"@{STANDARD_COMMIT}  # v{STANDARD_VERSION}"), line
    assert len(calls) == 4  # the private terms, release, codeql, Dependabot auto-merge


def test_pull_request_ci_never_runs_the_simulation_smoke():
    # 0.48.0: SIM_SMOKE=0 on the PR test jobs. Owner, 2026-11-29: simulations are
    # never on a release's path; only the weekly run, or a manual run asking for it.
    wf = _workflow("ci.yml")
    env = wf["jobs"]["test-shard"]["env"]
    expr = "${{ (github.event_name == 'schedule' || inputs.simulation) && '1' || '0' }}"
    assert env["SIM_SMOKE"] == expr
    on = wf.get("on") or wf.get(True)
    assert on["workflow_dispatch"]["inputs"]["simulation"]["default"] is False
    sim = (ROOT / "regression" / "tests" / "test_simulation.py").read_text()
    assert 'os.environ.get("SIM_SMOKE", "1") == "0"' in sim
