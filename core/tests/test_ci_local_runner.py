"""The suite runs on the owner's PC (D160): a self-hosted runner labelled
hoa-local takes the test job for this repository's own branches and the
weekly and manual runs, as one job over every core; a fork's pull request,
Dependabot's, or LOCAL_RUNNER=off goes to GitHub's runners in four shards
(two before 0.91.1).
The where-step is run here with bash for each case. No database needed."""

from __future__ import annotations

import json
import re
import shutil
import subprocess  # nosec B404 - runs the workflow's own step with bash
from pathlib import Path

import pytest
import yaml

from core.child_env import child_env

CI = Path(".github/workflows/ci.yml")
BASH = shutil.which("bash")
LOCAL = ["self-hosted", "hoa-local"]
FOUR = ["0/4", "1/4", "2/4", "3/4"]  # GitHub's runners (0.91.1, owner 2026-12-10; was two)
WALK_PC = ["self-hosted", "hoa-walk"]  # the PR walk beside the tests (0.110.0, owner 2026-12-15)
GITHUB = {"test_runner": "ubuntu-24.04", "test_shards": FOUR, "walk_runner": "ubuntu-24.04"}


def _ci() -> dict:
    return yaml.safe_load(CI.read_text())


def _where_step() -> dict:
    return next(s for s in _ci()["jobs"]["changes"]["steps"] if s.get("id") == "where")


def where(
    *,
    own_branch: bool,
    local_runner: str,
    author: str = "a-maintainer",
    event: str = "pull_request",
    pins: bool = False,
    ref: str = "refs/heads/main",
) -> dict:
    """The where-step's outputs for one case, as the later jobs read them."""
    if BASH is None:
        pytest.skip("bash not installed")
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "out"
        out.write_text("")
        subprocess.run(  # noqa: S603  # nosec B603
            [BASH, "-e", "-c", _where_step()["run"]],
            env={
                "PATH": "/usr/bin:/bin",
                "GITHUB_OUTPUT": str(out),
                "OWN_BRANCH": "true" if own_branch else "false",
                "AUTHOR": author,
                "LOCAL_RUNNER": local_runner,
                "EVENT": event,
                "PINS": "true" if pins else "false",
                "REF": ref,
            },
            check=True,
            capture_output=True,
            text=True,
            timeout=3 * 3600,
        )
        lines = dict(line.split("=", 1) for line in out.read_text().splitlines() if line)
    return {key: json.loads(value) for key, value in lines.items()}


def test_own_branches_and_scheduled_runs_use_the_pc_as_one_job():
    for setting in ("", "on", "anything"):
        got = where(own_branch=True, local_runner=setting)
        assert got == {"test_runner": LOCAL, "test_shards": ["0/1"], "walk_runner": WALK_PC}


@pytest.mark.parametrize(
    ("own_branch", "local_runner", "author"),
    [
        (False, "", "someone-else"),  # a fork's pull request: never the PC
        (False, "on", "someone-else"),
        (True, "off", "a-maintainer"),  # the owner's off-switch
        (True, "OFF", "a-maintainer"),
        (True, "", "dependabot[bot]"),  # new package versions never run on the PC
    ],
)
def test_forks_dependabot_and_the_off_switch_use_github_in_two_shards(
    own_branch, local_runner, author
):
    got = where(own_branch=own_branch, local_runner=local_runner, author=author)
    assert got == GITHUB


def test_the_step_reads_the_event_not_the_branch_name():
    env = _where_step()["env"]
    assert env["OWN_BRANCH"] == (
        "${{ github.event_name != 'pull_request' || "
        "github.event.pull_request.head.repo.full_name == github.repository }}"
    )
    assert env["AUTHOR"] == "${{ github.event.pull_request.user.login }}"
    assert env["LOCAL_RUNNER"] == "${{ vars.LOCAL_RUNNER }}"
    assert env["EVENT"] == "${{ github.event_name }}"
    assert env["PINS"] == "${{ steps.c.outputs.pins }}"
    # Values reach the script only through the environment, never pasted into it.
    assert "${{" not in _where_step()["run"]


def test_a_pull_requests_jobs_run_where_the_step_said():
    ci = _ci()
    jobs = ci["jobs"]
    outputs = jobs["changes"]["outputs"]
    assert outputs["test_runner"] == "${{ steps.where.outputs.test_runner }}"
    assert outputs["test_shards"] == "${{ steps.where.outputs.test_shards }}"
    job = jobs["test-shard"]
    assert job["runs-on"] == "${{ fromJSON(needs.changes.outputs.test_runner) }}"
    shards = "${{ fromJSON(needs.changes.outputs.test_shards) }}"
    assert job["strategy"]["matrix"]["shard"] == shards
    assert job["strategy"]["fail-fast"] is False
    # D-CI-BRUCE: every job of an ordinary pull request goes where the tests go (the walk on its own
    # runner, 0.110.0), so a release uses none of the account's GitHub minutes.
    assert outputs["walk_runner"] == "${{ steps.where.outputs.walk_runner }}"
    assert jobs["walk"]["runs-on"] == "${{ fromJSON(needs.changes.outputs.walk_runner) }}"
    assert "permissions" not in jobs["walk"]
    for name in ("checks", "pages", "flaky-record"):
        assert jobs[name]["runs-on"] == job["runs-on"], name
    # Only these stay on GitHub's: changed pins and the weekly run start them, never ordinary code.
    hosted = {n for n, j in jobs.items() if j.get("runs-on") == "ubuntu-24.04"}
    assert hosted == {"audit", "image-scan"}
    # The release and the private terms (a secret, a token that writes) run from the standard's.
    assert {n for n, j in jobs.items() if "uses" in j} == {"privacy-denylist", "release"}
    for name in ("changes", "ci-result"):
        text = " ".join(jobs[name]["runs-on"].split())
        # Never a fork's, never Dependabot's, never with the off-switch; GitHub's otherwise.
        for part in (
            "github.event_name == 'pull_request' && vars.LOCAL_RUNNER != 'off'",
            "&& github.event.pull_request.head.repo.full_name == github.repository",
            "&& github.event.pull_request.user.login != 'dependabot[bot]')"
            """ && '["self-hosted","hoa-local"]' ||""",
        ):
            assert part in text, (name, part)
    # Changed pins: the gate goes where the tests went. A push to main never waits behind tests.
    gate = " ".join(jobs["ci-result"]["runs-on"].split())
    assert gate.startswith(
        """${{ fromJSON(github.event_name == 'push' && '"ubuntu-24.04"' """
        "|| needs.changes.outputs.test_runner ||"
    )
    # No job widens permissions for this (the release job alone writes).
    assert ci["permissions"] == {"contents": "read"}
    assert "permissions" not in job


def test_the_walk_goes_to_the_pc_exactly_when_the_tests_do():
    """0.110.0 (owner 2026-12-15): the walk gate runs on the PC's walk runner beside the tests,
    never for a fork, Dependabot, changed pins or LOCAL_RUNNER=off."""
    cases = [
        {"own_branch": True, "local_runner": ""},
        {"own_branch": False, "local_runner": ""},
        {"own_branch": True, "local_runner": "off"},
        {"own_branch": True, "local_runner": "", "author": "dependabot[bot]"},
        {"own_branch": True, "local_runner": "", "pins": True},
    ]
    for case in cases:
        got = where(**case)
        on_pc = got["test_runner"] == LOCAL
        assert got["walk_runner"] == (WALK_PC if on_pc else "ubuntu-24.04"), case


def test_the_pc_job_keeps_postgres_on_loopback_and_off_the_usual_port():
    job = _ci()["jobs"]["test-shard"]
    # 0.85.0: a plain container started by the job (its data in memory), not a service.
    assert "services" not in job
    db = next(s for s in job["steps"] if s.get("name") == "Throwaway database in memory")
    assert db["run"] == "bash .github/scripts/test_database.sh"
    script = Path(".github/scripts/test_database.sh").read_text()
    # Run by hand: the PGPORT given. In a workflow (owner 2026-12-21, two hoa-local
    # runners): Docker picks a free loopback port, handed on with DATABASE_URL.
    assert 'publish="127.0.0.1:${PGPORT}:5432"' in script
    assert 'publish="127.0.0.1::5432"' in script
    assert '-p "$publish"' in script
    publishes = re.findall(r'publish="([^"]*)"', script)
    assert publishes and all(p.startswith("127.0.0.1:") for p in publishes), publishes
    assert ":5432:5432" not in script
    assert 'echo "PGPORT=$PGPORT"' in script
    assert 'echo "DATABASE_URL=postgres://' in script
    assert job["env"]["PGPORT"] == "55432"  # the hand-run default; never 5432
    assert job["env"]["DATABASE_URL"].endswith("@localhost:55432/hoa")
    migrations = next(s for s in job["steps"] if s.get("name") == "Missing migrations")
    assert migrations["if"] == "startsWith(matrix.shard, '0/')"  # once per run, either runner


def test_each_run_gets_a_docker_network_of_its_own():
    """2026-12-22: two Docker engines on the PC (one per WSL distribution, one shared
    network) both gave their database 172.17.0.2, and one run reached the other's server."""
    script = Path(".github/scripts/test_database.sh").read_text()
    assert 'docker network create --label hoa-test-database --subnet "$subnet" "$PG_NAME"' in script
    assert 'docker run -d --name "$PG_NAME" --network "$PG_NAME"' in script
    assert "ip -4 route" in script  # another engine's networks show only there
    for workflow in ("ci.yml", "mutation.yml", "test-template.yml"):
        text = (Path(".github/workflows") / workflow).read_text()
        removed = re.findall(
            r"docker (rm -fv|network rm) (hoa-\S+-postgres-\$\{\{ github.run_id \}\})", text
        )
        assert [r[0] for r in removed] == ["rm -fv", "network rm"], workflow  # in this order
        assert len({r[1] for r in removed}) == 1, workflow


def test_main_refreshes_the_test_template_after_each_merge():
    """Owner 2026-12-22: one small job of its own workflow, never the suite, never holding a
    release back (review SIR-515/520: in ci.yml it kept main's push run open)."""
    text = Path(".github/workflows/test-template.yml").read_text()
    workflow = yaml.safe_load(text)
    assert workflow[True] == {"push": {"branches": ["main"]}, "workflow_dispatch": None}
    assert workflow["concurrency"]["cancel-in-progress"] is True
    assert workflow["permissions"] == {"contents": "read"}
    (job,) = workflow["jobs"].values()
    assert job["runs-on"] == ["self-hosted", "hoa-local"]
    assert job["if"] == "github.ref == 'refs/heads/main' && vars.LOCAL_RUNNER != 'off'"
    shard = _ci()["jobs"]["test-shard"]
    runs = [s["run"] for s in job["steps"] if "pytest" in s.get("run", "")]
    assert len(runs) == 1 and runs[0].count("::") == 1  # one test, which makes the template
    folder = "regression/out/test-template"

    def caches(steps):
        found = [s for s in steps if s.get("with", {}).get("path") == folder]
        assert all(s["continue-on-error"] is True for s in found)
        return [(s["uses"].split("@")[0].rsplit("/", 1)[1], s["with"]) for s in found]

    # Main keeps main's; a pull request reads main's, then its own, and keeps only its own.
    main_reads, main_keeps = caches(job["steps"])
    assert main_reads[1]["restore-keys"] == "test-template-main2-"
    assert main_keeps[0] == "save" and main_keeps[1]["key"].startswith("test-template-main2-")
    reads, own, keeps = caches(shard["steps"])
    # A pull request's own is kept apart by the kind of runner (0.160.0 review EXP-001).
    where = "contains(needs.changes.outputs.test_runner, 'hoa-local') && 'pc' || 'github'"
    pull = "test-template-pr-${{ github.event.pull_request.number }}-${{ " + where + " }}-"
    assert reads[1]["restore-keys"] == "test-template-main2-" and own[1]["restore-keys"] == pull
    assert keeps[0] == "save" and keeps[1]["key"].startswith(pull)
    # Nothing a pull request's job can write on the PC goes into main's (EXP-002).
    (build,) = [s for s in job["steps"] if s.get("name") == "Build the template"]
    assert build["env"] == {
        "HOA_TEST_TEMPLATE_STORE": "${{ runner.temp }}/template-store",
        "HOA_TEST_TEMPLATE_STORE_WRITE": "1",
    }
    assert "cache: pip" not in text and "--no-cache-dir --require-hashes" in text
    assert 'python -m venv "$RUNNER_TEMP/template-venv"' in text
    # The same database, roles and image, or the fingerprints would never match.
    assert job["env"].items() <= shard["env"].items()
    images = [
        next(s for s in steps if s.get("name") == "Throwaway database in memory")["env"]["PG_IMAGE"]
        for steps in (job["steps"], shard["steps"])
    ]
    assert images[0] == images[1]


def test_the_owner_and_developer_docs_explain_the_runner():
    manual = Path("docs/manual/sysadmin-setup.md").read_text()
    for words in ("LOCAL_RUNNER", "hoa-local", "Require approval for all external contributors"):
        assert words in manual, words
    dev = Path("docs/claude/development.md").read_text()
    assert "LOCAL_RUNNER" in dev and "hoa-local" in dev and "template" in dev
    decision = Path("docs/decisions.md").read_text().split("## D160.", 1)[1]
    assert "LOCAL_RUNNER" in decision and "fork" in decision


@pytest.mark.parametrize("local_runner", ["", "on"])
def test_a_pull_request_changing_pinned_dependencies_never_runs_on_the_pc(local_runner):
    """EXP-001 (0.57.0 review): new package versions, base images or workflow
    changes from this repository's own branches run on GitHub's disposable
    runners, as Dependabot's do."""
    got = where(own_branch=True, local_runner=local_runner, pins=True)
    assert got == GITHUB
    # Without such a change the own branch keeps the PC.
    assert where(own_branch=True, local_runner=local_runner)["test_runner"] == LOCAL


def test_weekly_and_manual_runs_keep_the_pc_although_every_group_is_on():
    for event in ("schedule", "workflow_dispatch"):
        got = where(own_branch=True, local_runner="", event=event, pins=True)
        assert got["test_runner"] == LOCAL, event


def test_a_manual_run_on_a_branch_with_changed_pins_goes_to_github():
    """0.61.0 review EXP-003: a branch started by hand may carry changed pins."""
    got = where(
        own_branch=True,
        local_runner="",
        event="workflow_dispatch",
        ref="refs/heads/feature",
        pins=True,
    )
    assert got == GITHUB


def test_a_manual_run_on_a_branch_without_changed_pins_uses_the_pc():
    """0.91.1 (owner 2026-12-10, release speed-up C): a release branch that
    changes no pinned file runs its manual CI on the PC like its pull request."""
    got = where(
        own_branch=True, local_runner="", event="workflow_dispatch", ref="refs/heads/feature"
    )
    assert got == {"test_runner": LOCAL, "test_shards": ["0/1"], "walk_runner": WALK_PC}
    off = where(
        own_branch=True, local_runner="off", event="workflow_dispatch", ref="refs/heads/feature"
    )
    assert off == GITHUB


def test_a_manual_run_with_unknown_pins_goes_to_github():
    """Anything but a clear "false" from changes.py keeps GitHub's runners."""
    step = _where_step()["run"]
    assert '[ "$PINS" != false ]' in step


def test_the_simulation_uses_the_pc_for_main_only():
    sim = yaml.safe_load(Path(".github/workflows/simulation.yml").read_text())
    runs_on = sim["jobs"]["simulate"]["runs-on"]
    assert "github.ref == 'refs/heads/main'" in runs_on and "vars.LOCAL_RUNNER != 'off'" in runs_on


@pytest.mark.parametrize(
    "path",
    [
        "requirements/base.txt",
        "requirements/dev.in",
        "Dockerfile",
        "docker/web/Dockerfile.worker",
        "package.json",
        "frontend/package-lock.json",
        ".github/workflows/ci.yml",
        # 0.85.0 review (finding 7): the test database script picks the image.
        ".github/scripts/test_database.sh",
        ".github/scripts/changes.py",
        # 0.88.0 review (E1): the file that defines the pins group.
        ".github/changes.yaml",
    ],
)
def test_the_pins_group_covers_every_pinned_dependency_file(path):
    import re

    cfg = yaml.safe_load(Path(".github/changes.yaml").read_text())
    assert any(re.search(p, path) for p in cfg["groups"]["pins"]), path
    assert _ci()["jobs"]["changes"]["outputs"]["pins"] == "${{ steps.c.outputs.pins }}"


def test_ordinary_code_changes_are_not_pins():
    import re

    cfg = yaml.safe_load(Path(".github/changes.yaml").read_text())
    for path in ("accounts/phone_signin.py", "templates/base.html", "docs/claude/security.md"):
        assert not any(re.search(p, path) for p in cfg["groups"]["pins"]), path


def test_the_runner_guide_keeps_windows_out_of_reach():
    """EXP-002 (0.57.0 review): a distribution of its own with no Windows
    drives and no Windows programs, and why."""
    manual = Path("docs/manual/sysadmin-setup.md").read_text()
    section = manual.split("## CI on your PC", 1)[1].split("\n## ", 1)[0]
    for words in (
        "/etc/wsl.conf",
        "[automount]",
        "[interop]",
        "appendWindowsPath = false",
        "/mnt/c",
        "powershell.exe",
        "as good as root",
        "wsl --shutdown",
    ):
        assert words in section, words
    assert section.count("enabled = false") >= 2


def _changes_for(tmp_path, files: list[str]) -> dict:
    """Run .github/scripts/changes.py on a throwaway repository whose pull
    request changes ``files``."""
    import os
    import shutil
    import subprocess  # nosec B404 - runs the repository's own script

    git = shutil.which("git")
    repo = tmp_path / "r"
    (repo / ".github/scripts").mkdir(parents=True)
    shutil.copy(".github/scripts/changes.py", repo / ".github/scripts/changes.py")
    shutil.copy(".github/changes.yaml", repo / ".github/changes.yaml")
    (repo / "VERSION").write_text("0.0.0\n")

    def run(*args):
        return subprocess.run(  # noqa: S603  # nosec B603
            [git, "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.test", *args],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    run("init", "-q", "-b", "main")
    run("add", "-A")
    run("commit", "-q", "-m", "base")
    base = run("rev-parse", "HEAD")
    for name in files:
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("changed\n")
    run("add", "-A")
    run("commit", "-q", "-m", "head")
    head = run("rev-parse", "HEAD")
    env = {**os.environ, "EVENT": "pull_request", "BASE": base, "HEAD": head}
    env.pop("GITHUB_OUTPUT", None)
    done = subprocess.run(  # noqa: S603  # nosec B603
        [shutil.which("python3"), ".github/scripts/changes.py"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return dict(line.split("=", 1) for line in done.stdout.split())


def test_a_release_review_note_keeps_the_tests_on_the_pc(tmp_path):
    """0.81.0: every release adds regression/reviews/release-*.md, which
    matched no group and so set every group, pins included: each release's
    suite ran on GitHub's runners instead of the owner's PC."""
    out = _changes_for(tmp_path, ["regression/reviews/release-0810.md", "core/x.py"])
    assert out["tests"] == "true" and out["pins"] == "false"


def test_an_unknown_file_starts_every_slow_group_but_not_pins(tmp_path):
    out = _changes_for(tmp_path, ["something/new.unknownext"])
    assert out["pins"] == "false"
    assert all(
        v == "true"
        for k, v in out.items()
        if k not in ("pins", "full", "release", "release_pr", "apps")
    )


def test_a_pinned_file_after_an_unknown_one_still_counts(tmp_path):
    out = _changes_for(tmp_path, ["aaa.unknownext", "requirements/base.txt"])
    assert out["pins"] == "true"


def test_a_change_to_the_test_database_script_runs_on_githubs_runners(tmp_path):
    """0.85.0 review (finding 7): the script picks the Postgres image and the
    docker flags, so a pull request changing only it never runs on the PC."""
    out = _changes_for(tmp_path, [".github/scripts/test_database.sh"])
    assert out["pins"] == "true" and out["tests"] == "true"


def _dispatch_pins(
    tmp_path,
    files: list[str],
    moves: dict[str, str] | None = None,
    main_after: list[str] | None = None,
) -> str:
    """changes.py for a manual run on a branch that changes ``files`` against main."""
    import os
    import shutil
    import subprocess  # nosec B404 - runs the repository's own script

    git = shutil.which("git")
    origin = tmp_path / "origin"
    repo = tmp_path / "r"
    (repo / ".github/scripts").mkdir(parents=True)
    shutil.copy(".github/scripts/changes.py", repo / ".github/scripts/changes.py")
    shutil.copy(".github/changes.yaml", repo / ".github/changes.yaml")
    (repo / "VERSION").write_text("0.0.0\n")
    for old in moves or {}:
        (repo / old).parent.mkdir(parents=True, exist_ok=True)
        (repo / old).write_text("pinned==1.0\n" * 20)

    def run(*args, cwd=repo):
        return subprocess.run(  # noqa: S603  # nosec B603
            [git, "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@example.test", *args],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    run("init", "-q", "-b", "main")
    run("add", "-A")
    run("commit", "-q", "-m", "base")
    run("clone", "-q", "--bare", str(repo), str(origin), cwd=tmp_path)
    run("remote", "add", "origin", str(origin))
    run("fetch", "-q", "origin")
    run("checkout", "-q", "-b", "feature")
    for old, new in (moves or {}).items():
        (repo / new).parent.mkdir(parents=True, exist_ok=True)
        run("mv", old, new)
    for name in files:
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("changed\n")
    run("add", "-A")
    run("commit", "-q", "-m", "head")
    if main_after:
        work = tmp_path / "main-work"
        run("clone", "-q", str(origin), str(work), cwd=tmp_path)
        for name in main_after:
            (work / name).parent.mkdir(parents=True, exist_ok=True)
            (work / name).write_text("bumped==2.0\n")
        run("add", "-A", cwd=work)
        run("commit", "-q", "-m", "bump on main", cwd=work)
        run("push", "-q", "origin", "main", cwd=work)
        run("fetch", "-q", "origin")
    env = {**os.environ, "EVENT": "workflow_dispatch", "GITHUB_REF": "refs/heads/feature"}
    env.pop("GITHUB_OUTPUT", None)
    done = subprocess.run(  # noqa: S603  # nosec B603
        [shutil.which("python3"), ".github/scripts/changes.py"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    out = dict(line.split("=", 1) for line in done.stdout.split())
    assert out["full"] == "true" and out["tests"] == "true"
    return out["pins"]


def test_a_manual_run_on_a_release_branch_without_pins_says_so(tmp_path):
    assert _dispatch_pins(tmp_path, ["core/x.py", "templates/a.html"]) == "false"


@pytest.mark.parametrize(
    "path",
    ["requirements/base.txt", ".github/workflows/ci.yml", ".github/scripts/x.sh", "Dockerfile"],
)
def test_a_manual_run_on_a_branch_changing_pins_says_so(tmp_path, path):
    assert _dispatch_pins(tmp_path, ["core/x.py", path]) == "true"


def test_a_pinned_file_with_an_unusual_name_still_counts(tmp_path):
    """0.91.1 review EXP-002: git quotes such names unless told not to."""
    assert _dispatch_pins(tmp_path, ["core/x.py", "requirements/\u00e9 x/new.txt"]) == "true"


def test_a_branch_behind_a_pin_bump_on_main_counts_as_pins(tmp_path):
    """0.91.1 review EXP-003: main bumped a pin after the branch left it; the
    branch's older pins differ from main's, so GitHub's runners."""
    assert _dispatch_pins(tmp_path, ["core/x.py"], main_after=["requirements/base.txt"]) == "true"


def test_a_pinned_file_moved_away_still_counts(tmp_path):
    """0.91.1 review: a rename is read by both paths, so moving a pinned file
    out of the group's paths still sends the run to GitHub's runners."""
    moved = {"requirements/base.txt": "notes/base.txt"}
    assert _dispatch_pins(tmp_path, ["core/x.py"], moves=moved) == "true"


def test_a_manual_run_that_cannot_compare_with_main_counts_as_pins(tmp_path, monkeypatch):
    """No origin/main to compare with: GitHub's runners (EXP-003)."""
    import os
    import shutil
    import subprocess  # nosec B404 - runs the repository's own script

    repo = tmp_path / "r"
    (repo / ".github/scripts").mkdir(parents=True)
    shutil.copy(".github/scripts/changes.py", repo / ".github/scripts/changes.py")
    shutil.copy(".github/changes.yaml", repo / ".github/changes.yaml")
    (repo / "VERSION").write_text("0.0.0\n")
    git = shutil.which("git")
    subprocess.run([git, "init", "-q", "-b", "x", str(repo)], check=True)  # noqa: S603  # nosec B603
    env = {**os.environ, "EVENT": "workflow_dispatch", "GITHUB_REF": "refs/heads/x"}
    env.pop("GITHUB_OUTPUT", None)
    done = subprocess.run(  # noqa: S603  # nosec B603
        [shutil.which("python3"), ".github/scripts/changes.py"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "pins=true" in done.stdout.split()


def test_a_manual_run_can_ask_for_release_readiness():
    """0.91.1: the readiness input shuffles with a new seed and migrates from zero."""
    ci = _ci()
    inputs = ci[True]["workflow_dispatch"]["inputs"]  # YAML reads "on" as True
    assert inputs["readiness"]["type"] == "boolean" and inputs["readiness"]["default"] is False
    env = ci["jobs"]["test-shard"]["env"]
    assert env["HOA_TEST_SHUFFLE_SEED"] == "${{ inputs.readiness && 'random' || '' }}"
    assert env["HOA_TEST_DB_TEMPLATE"] == "${{ inputs.readiness && '0' || '1' }}"


def test_the_affected_tests_run_first_inside_the_one_full_run():
    """D-CI-HALF (owner 2026-12-21): no separate "Affected tests first" step collecting the
    suite a second time; the affected list is written, then the one pytest run puts those
    tests right after the last failures (core/tests/failfast.py). Every test runs once."""
    steps = {s.get("name"): s for s in _ci()["jobs"]["test-shard"]["steps"]}
    assert "Affected tests first" not in steps
    affected = steps["Affected tests (they run first)"]
    assert "affected_tests.py --base" in affected["run"] and "pytest" not in affected["run"]
    assert affected["if"] == "steps.plan.outputs.mode != 'rerun'"
    env = steps["pytest"]["env"]
    assert env["HOA_TEST_AFFECTED_FILE"] == (
        "${{ steps.plan.outputs.mode != 'rerun' && format('{0}/affected.txt', runner.temp) || '' }}"
    )
    assert "HOA_TEST_PASSED_IN" not in env  # nothing ran before: nothing to leave out
    # One run; a second only when a release rerun could not run (exit 4 or 5).
    assert steps["pytest"]["run"].count("pytest -p no:cacheprovider") == 2


def test_the_pr_walk_keeps_its_tools_and_sign_ins_to_itself():
    """0.110 review EXP-001: a branch's walk on the PC installs Python into a folder of its own,
    never the runner's shared tool cache the nightly main walk uses, and removes it and every
    sign-in file at the end."""
    steps = _ci()["jobs"]["walk"]["steps"]
    setup = next(s for s in steps if str(s.get("uses", "")).startswith("actions/setup-python"))
    assert setup["env"]["AGENT_TOOLSDIRECTORY"] == "${{ runner.temp }}/walk-tools"
    clean = next(s for s in steps if s.get("name") == "Clean up")
    assert clean["if"] == "always()"
    for name in (
        "walk-sessions.json",
        "walk-secrets.json",
        "page-sessions.json",
        "passkey-user.json",
        "flow-people*.json",
        '"$RUNNER_TEMP/walk-tools"',
    ):
        assert name in clean["run"], name


def test_the_container_jobs_clear_what_the_actions_unpacked(tmp_path):
    """Issue #864: setup-python leaves a whole copy of Python in the runner's temporary folder,
    owned by the container's root; 296 of them had piled up on the PC."""
    seen = []
    for path in sorted(Path(".github/workflows").glob("*.yml")):
        for key, job in yaml.safe_load(path.read_text())["jobs"].items():
            if "container" in job:
                seen.append((path.name, key, job))
    assert [s[:2] for s in seen] == [
        ("ci.yml", "walk"),
        ("nightly-walkthrough.yml", "walkthrough"),
        ("weekly-scan.yml", "scan"),
    ]
    for _, _, job in seen:
        clean = next(s for s in job["steps"] if s.get("name") == "Clean up")
        assert clean["if"] == "always()"
        assert "bash .github/scripts/clear_unpacked.sh" in clean["run"]
    name = "a2b675c1-f922-4ccd-af6a-1fdfb4b49f65"
    (tmp_path / name / "bin").mkdir(parents=True)
    (tmp_path / name / "bin" / "python3").write_text("")
    (tmp_path / name.replace("a", "b")).write_text("the download")
    kept = [f"{name}.sh", "walk-tools", f"git-credentials-{name}.config", "_runner_file_commands"]
    for other in kept:
        (tmp_path / other).write_text("")
    for _ in range(2):  # nothing left to remove is no failure
        subprocess.run(  # noqa: S603  # nosec B603
            [BASH, ".github/scripts/clear_unpacked.sh"],
            check=True,
            env=child_env({"RUNNER_TEMP": str(tmp_path), "PATH": "/usr/bin:/bin"}),
        )
        assert sorted(p.name for p in tmp_path.iterdir()) == sorted(kept)


def _run_test_database(tmp_path, **extra) -> tuple[str, dict, str]:
    """Run .github/scripts/test_database.sh with stand-in docker, psql and
    pg_isready on PATH (nothing is started); return docker's arguments, the
    variables handed to later steps (GITHUB_ENV) and the script's output."""
    import os

    bash = shutil.which("bash")
    if bash is None:  # every runner (GitHub's and the PC's WSL) has bash
        pytest.fail("bash is needed to run the workflow's database script")
    stubs = tmp_path / "bin"
    stubs.mkdir()
    log = tmp_path / "docker.log"
    (stubs / "docker").write_text(
        "#!/bin/bash\n"
        f'echo "$*" >> "{log}"\n'
        'case "$1" in port) echo "127.0.0.1:49731";; run) echo cid;; esac\n'
        "exit 0\n"
    )
    (stubs / "pg_isready").write_text("#!/bin/bash\nexit 0\n")
    (stubs / "psql").write_text(
        "#!/bin/bash\n"
        'case "$*" in *max_locks_per_transaction*) echo 512;; *"SHOW fsync"*) echo off;; '
        "*) cat >/dev/null;; esac\n"
    )
    for stub in stubs.iterdir():
        stub.chmod(0o755)
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("GITHUB_", "RUNNER_", "HOA_", "PG", "DATABASE_URL"))
    }
    env.update(
        PATH=f"{stubs}:{env.get('PATH', '/usr/bin:/bin')}",
        PG_IMAGE="localhost/pg:test",
        PG_NAME="hoa-ci-postgres-1",
        PGHOST="localhost",
        PGPORT="55432",
        PGPASSWORD="ci-superuser",  # nosec B106 - CI's throwaway values (ci.yml)
        HOA_DB_NAME="hoa",
        HOA_OWNER_DB_USER="hoa_owner",
        HOA_OWNER_DB_PASSWORD="ci-owner",  # nosec B106 - CI's throwaway values (ci.yml)
        HOA_APP_DB_USER="hoa_app",
        HOA_APP_DB_PASSWORD="ci-app",  # nosec B106 - CI's throwaway values (ci.yml)
    )
    env.update(extra)
    result = subprocess.run(  # noqa: S603  # nosec B603 - the repository's own script
        [bash, ".github/scripts/test_database.sh"], env=env, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    handed = {}
    if extra.get("GITHUB_ENV"):
        for line in Path(extra["GITHUB_ENV"]).read_text().splitlines():
            key, _, value = line.partition("=")
            handed[key] = value
    return log.read_text(), handed, result.stdout


def test_two_runs_on_the_pc_each_get_their_own_database_port(tmp_path):
    """Owner 2026-12-21 (two hoa-local runners on Bruce): in a workflow run Docker
    picks a free loopback port, and the later steps get it with DATABASE_URL, so
    two runs at once never meet on 55432."""
    github_env = tmp_path / "github_env"
    github_env.write_text("")
    docker, handed, out = _run_test_database(tmp_path, GITHUB_ENV=str(github_env))
    run = next(line for line in docker.splitlines() if line.startswith("run "))
    assert "-p 127.0.0.1::5432 " in run
    assert "55432" not in run and run.count(" -p ") == 1
    assert handed["PGPORT"] == "49731"
    assert handed["DATABASE_URL"] == "postgres://hoa_owner:ci-owner@localhost:49731/hoa"
    assert "127.0.0.1:49731" in out


def test_run_by_hand_the_database_keeps_the_port_given(tmp_path):
    docker, handed, _ = _run_test_database(tmp_path)
    run = next(line for line in docker.splitlines() if line.startswith("run "))
    assert "-p 127.0.0.1:55432:5432 " in run
    assert not any(line.startswith("port ") for line in docker.splitlines())
    assert handed == {}


def test_the_pc_runners_can_share_one_state_folder(tmp_path):
    """HOA_CI_STATE_DIR (each runner's .env on the PC): the kept template and the
    last failures live in one folder the hoa-local runners share; without it,
    beside the runner's own checkouts."""
    github_env = tmp_path / "github_env"
    common = {
        "GITHUB_ENV": str(github_env),
        "RUNNER_ENVIRONMENT": "self-hosted",
        "RUNNER_WORKSPACE": str(tmp_path / "runner" / "_work" / "HOA-Portal"),
        "GITHUB_JOB": "test-shard",
        "GITHUB_REF": "refs/pull/7/merge",
        "GITHUB_REPOSITORY": "o/r",
    }
    github_env.write_text("")
    _, handed, _ = _run_test_database(tmp_path, **common, HOA_CI_STATE_DIR=str(tmp_path / "shared"))
    assert handed["HOA_TEST_TEMPLATE_STORE"] == str(tmp_path / "shared" / "_hoa_test_template")
    failfast = tmp_path / "shared" / "_hoa_test_failfast" / "o_r" / "pr-7.json"
    assert handed["HOA_TEST_FAILFAST_FILE"] == str(failfast)
    github_env.write_text("")
    (tmp_path / "docker.log").unlink()
    for stub in (tmp_path / "bin").iterdir():
        stub.unlink()
    (tmp_path / "bin").rmdir()
    _, handed, _ = _run_test_database(tmp_path, **common)
    beside = tmp_path / "runner" / "_work" / "_hoa_test_template"
    assert handed["HOA_TEST_TEMPLATE_STORE"] == str(beside)


def test_a_release_pull_request_and_the_changed_apps_are_named(tmp_path):
    """D-CI-HALF: a pull request changing VERSION is a release (every page swept, fix
    pushes rerun only what they need); the app folders it changes are listed, for the
    sampled page sweeps (an app is a folder with apps.py)."""
    out = _changes_for(
        tmp_path, ["VERSION", "shop/apps.py", "shop/views.py", "templates/shop/x.html", "x/y.py"]
    )
    assert out["release_pr"] == "true"
    assert out["apps"] == "shop"
    out = _changes_for(tmp_path / "again", ["shop/apps.py", "docs/claude/x.md"])
    assert out["release_pr"] == "false" and out["apps"] == "shop"


def test_a_killed_jobs_database_is_removed_a_day_later():
    """Catch-up #448 (SIR-513): only containers and networks this script made and labeled."""
    script = Path(".github/scripts/test_database.sh").read_text()
    assert script.count("--filter label=hoa-test-database") == 2
    assert '--network "$PG_NAME" --label hoa-test-database' in script
    assert "docker network create --label hoa-test-database" in script
    assert "24 hours ago" in script and "until=24h" in script
    assert "docker system prune" not in script and "container prune" not in script


def test_what_decides_about_changed_pins_is_the_bases_own_copy(tmp_path):
    """D-CI-BRUCE: the job "changes" runs on the PC before anyone knows whether the pull request
    changes a pinned file, so it runs the base commit's script with the base commit's rules."""
    step = next(s for s in _ci()["jobs"]["changes"]["steps"] if s.get("id") == "c")
    git = shutil.which("git")
    repo = tmp_path / "r"
    (repo / ".github/scripts").mkdir(parents=True)
    (repo / "VERSION").write_text("0.0.0\n")
    for name in (".github/scripts/changes.py", ".github/changes.yaml"):
        shutil.copy(name, repo / name)

    def run(*args):
        return subprocess.run(  # noqa: S603  # nosec B603
            [git, "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.test", *args],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    run("init", "-q", "-b", "main")
    run("add", "-A")
    run("commit", "-q", "-m", "base")
    base = run("rev-parse", "HEAD")
    # A branch that says for itself that nothing is a pin.
    (repo / ".github/scripts/changes.py").write_text("raise SystemExit('the branch ran')\n")
    (repo / ".github/changes.yaml").write_text("groups: {pins: []}\n")
    run("commit", "-qam", "head")
    import os

    done = subprocess.run(  # noqa: S603  # nosec B603
        [BASH, "-e", "-c", step["run"]],
        cwd=repo,
        env=child_env(
            {
                **{k: v for k, v in os.environ.items() if k != "GITHUB_OUTPUT"},
                "EVENT": "pull_request",
                "BASE": base,
                "HEAD": run("rev-parse", "HEAD"),
                "RUNNER_TEMP": str(tmp_path),
            }
        ),
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr
    assert {"pins=true", "tests=true"} <= set(done.stdout.split())


def test_the_browser_jobs_leave_nothing_behind_on_the_pc():
    """The page crawl and the full check share the test job's folders: no job container (its files
    are root's), the calling user, the database's own network, no port, and a clean-up always."""
    script = Path(".github/scripts/browser_run.sh").read_text()
    assert '--user "$(id -u):$(id -g)"' in script and '--network "$PG_NAME"' in script
    assert " -p " not in script and "--network host" not in script and "docker.sock" not in script
    assert "GITHUB_TOKEN" not in script
    full = yaml.safe_load(Path(".github/workflows/full-check.yml").read_text())["jobs"]
    for job in (_ci()["jobs"]["pages"], full["full-check"]):
        assert "container" not in job and "services" not in job
        assert "${{ github.run_id }}" in job["env"]["PG_NAME"]
        last = job["steps"][-1]
        assert last["if"] == "always()"
        for words in ("browser_run.sh --remove", 'docker rm -fv "$PG_NAME"', "docker network rm"):
            assert words in last["run"], words
    walk = _ci()["jobs"]["walk"]["container"]["image"]
    crawl = next(s for s in _ci()["jobs"]["pages"]["steps"] if s.get("name") == "Page crawl")
    assert crawl["env"]["PLAYWRIGHT_IMAGE"] == walk  # one image on the PC


def test_compiled_python_is_kept_for_pull_requests_only(tmp_path):
    """Sixteen workers each compiled the suite anew: over three minutes of every run. Main's own
    runs read nothing a branch's run wrote."""

    def kept(event: str, job: str) -> str | None:
        folder = tmp_path / f"{event}-{job}"
        folder.mkdir()
        github_env = folder / "env"
        github_env.write_text("")
        _, handed, _ = _run_test_database(
            folder,
            GITHUB_ENV=str(github_env),
            RUNNER_ENVIRONMENT="self-hosted",
            RUNNER_WORKSPACE=str(folder / "_work" / "HOA-Portal"),
            GITHUB_JOB=job,
            GITHUB_EVENT_NAME=event,
            GITHUB_REF="refs/pull/1/merge" if event == "pull_request" else "refs/heads/main",
        )
        return handed.get("PYTHONPYCACHEPREFIX")

    assert kept("pull_request", "test-shard").endswith("/_work/_hoa_compiled")
    assert kept("schedule", "test-shard") is None
    assert kept("push", "template") is None


def test_no_job_leaves_the_pcs_shared_checkout_without_file_contents():
    """A sparse checkout sets git's fetch without contents for good, and the PC keeps the folder:
    a later full checkout there would lack old contents, and the secret scan would miss them."""
    for name in ("ci.yml", "full-check.yml", "aikido-recheck.yml", "test-template.yml"):
        jobs = yaml.safe_load((Path(".github/workflows") / name).read_text())["jobs"]
        for job in jobs.values():
            for step in job.get("steps", []):
                given = step.get("with") or {}
                assert "filter" not in given
                assert "sparse-checkout" not in given or given.get("path"), name
