"""A release pull request's fix push reruns what it needs (D-CI-HALF, owner 2026-12-21;
regression/tools/release_rerun.py): only after a recorded full run of the same pull
request, on the same base, for a small push touching no shared test set-up; anything
else, or any doubt, is the full run."""

from __future__ import annotations

import json
import shutil
import subprocess  # nosec B404 - git on a throwaway repository
from pathlib import Path

import pytest
import yaml

from regression.tools import release_rerun as rr

ROOT = Path(__file__).resolve().parents[2]
GIT = shutil.which("git")


class Repo:
    """A throwaway repository shaped like CI's checkout: a merge commit of the pull
    request's head into its base, HEAD^1 the base and HEAD^2 the head."""

    def __init__(self, path: Path):
        self.path = path
        path.mkdir()
        self.git("init", "-q", "-b", "main")
        self.write(
            {
                "VERSION": "0.1.0\n",
                ".gitignore": "regression/out/\n",
                "CHANGELOG.md": "# Changelog\n",
                "conftest.py": "",
                "shop/__init__.py": "",
                "shop/apps.py": "",
                "shop/views.py": "def page():\n    return 'Welcome to the shop counter'\n",
                "shop/tests/__init__.py": "",
                "shop/tests/test_views.py": "from shop import views\n\ndef test_page():\n    pass\n",
                "shop/tests/test_more.py": "def test_more():\n    pass\n",
                "core/tests/test_url_matrix.py": "def test_matrix():\n    pass\n",
                "core/tests/test_changelog_format.py": "# reads CHANGELOG.md\ndef test_f():\n    pass\n",
                "core/tests/test_privacy_guard.py": "def test_g():\n    pass\n",
                "docs/notes.txt": "not named by any test\n",
                "templates/shop/page.html": "<p>Shop</p>\n",
                "core/money.py": "def cents(n):\n    return n\n",
                "shop/templatetags/__init__.py": "",
                "shop/templatetags/shop_tags.py": "x = 1\n",
                "other/__init__.py": "",
                "other/apps.py": "",
                "other/tests/__init__.py": "",
                "other/tests/test_uses_helper.py": "from shop.tests.test_views import test_page\n",
            }
        )
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "base")
        self.base = self.rev("HEAD")
        self.git("checkout", "-q", "-b", "release")
        self.write({"VERSION": "0.2.0\n", "CHANGELOG.md": "# Changelog\n## 0.2.0\n"})
        self.commit("release")

    def git(self, *args: str) -> str:
        return subprocess.run(  # nosec B603
            [GIT, "-C", str(self.path), "-c", "user.name=t", "-c", "user.email=t@example.test",
             *args],
            capture_output=True, text=True, check=True,
        ).stdout.strip()  # fmt: skip

    def rev(self, ref: str) -> str:
        return self.git("rev-parse", ref)

    def write(self, files: dict[str, str]) -> None:
        for rel, text in files.items():
            path = self.path / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

    def commit(self, message: str, files: dict[str, str] | None = None) -> None:
        self.git("checkout", "-q", "release")
        if files:
            self.write(files)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        self.head = self.rev("HEAD")
        # CI's checkout: the merge of the head into the base.
        self.git("checkout", "-q", "--detach", self.base)
        self.git("merge", "-q", "--no-ff", "--no-edit", self.head)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    r = Repo(tmp_path / "r")
    monkeypatch.setattr(rr, "ROOT", r.path)
    store = tmp_path / "store" / "pr-7.json"
    monkeypatch.setenv("HOA_TEST_FAILFAST_FILE", str(store))
    monkeypatch.setenv("GITHUB_REPOSITORY", "example/portal")
    monkeypatch.setenv("EVENT", "pull_request")
    monkeypatch.setenv("RELEASE_PR", "true")
    monkeypatch.setenv("READINESS", "false")
    monkeypatch.setenv("PR_NUMBER", "7")
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    monkeypatch.delenv("SHARD", raising=False)
    from core.tests import failfast

    failfast.write(store, [])  # what the full run leaves
    return r


def _plan(tmp_path):
    out = tmp_path / "rerun.txt"
    mode, reason = rr.plan(out)
    return mode, reason, (out.read_text().split() if out.exists() else [])


def test_the_first_run_of_a_release_pull_request_is_full(repo, tmp_path):
    mode, reason, _ = _plan(tmp_path)
    assert mode == "full" and "first run is full" in reason


def test_a_fix_push_after_a_full_run_reruns_the_failures_the_affected_tests_and_guards(
    repo, tmp_path
):
    from core.tests import failfast

    assert "recorded" in rr.record(1)
    failfast.write(rr.record_path().with_name("pr-7.json"), ["shop/tests/test_more.py::test_more"])
    repo.commit("fix", {"shop/views.py": "def page():\n    return 'Welcome to the shop door'\n"})
    mode, reason, args = _plan(tmp_path)
    assert mode == "rerun", reason
    assert args[0] == "shop/tests/test_more.py::test_more"  # the last failure first
    assert "shop/tests/test_views.py" in args  # imports the changed module
    assert "shop/tests/" in args  # the changed app's own tests
    assert "core/tests/test_url_matrix.py" in args and "core/tests/test_privacy_guard.py" in args
    assert "1 files changed since the full run" in reason


@pytest.mark.parametrize(
    ("files", "why"),
    [
        ({"conftest.py": "# changed\n"}, "shared test set-up"),
        ({"shop/migrations/0002_x.py": "x = 1\n"}, "shared test set-up"),
        ({".github/workflows/ci.yml": "on: push\n"}, "shared test set-up"),
        ({"core/money.py": "def cents(n):\n    return n + 0\n"}, "shared test set-up"),
        ({"shop/templatetags/shop_tags.py": "x = 2\n"}, "shared test set-up"),
        ({"docs/notes.txt": "changed, and no test names it\n"}, "no test names docs/notes.txt"),
        ({f"shop/extra_{i}.py": "" for i in range(rr.MAX_FILES + 1)}, "files changed"),
        ({"templates/partials/pager.html": "<p>2</p>\n"}, "shared test set-up"),
        ({"templates/django/forms/field.html": "<p>2</p>\n"}, "belongs to no one app"),
        ({"templates/account/login.html": "<p>2</p>\n"}, "belongs to no one app"),
        ({"templates/core/x.html": "<p>2</p>\n"}, "belongs to no one app"),
        ({"core/management/commands/rotate.py": "x = 2\n"}, "belongs to no one app"),
        ({"regression/catalogue_tool.py": "x = 2\n"}, "belongs to no one app"),
    ],
)
def test_anything_shared_or_unknown_runs_the_whole_suite(repo, tmp_path, files, why):
    rr.record(1)
    repo.commit("fix", files)
    mode, reason, args = _plan(tmp_path)
    assert mode == "full" and why in reason and args == []


def test_a_file_a_test_names_is_rerun_through_that_test(repo, tmp_path):
    rr.record(0)
    repo.commit("notes", {"CHANGELOG.md": "# Changelog\n## 0.2.0\n- fixed\n"})
    mode, reason, args = _plan(tmp_path)
    assert mode == "rerun", reason
    assert "core/tests/test_changelog_format.py" in args


def test_main_moving_or_a_force_push_runs_the_whole_suite(repo, tmp_path):
    rr.record(1)
    # main moved: the new merge commit has another base.
    repo.git("checkout", "-q", "main")
    repo.write({"shop/other.py": ""})
    repo.git("add", "-A")
    repo.git("commit", "-q", "-m", "main moved")
    repo.base = repo.rev("main")
    repo.commit("fix", {"shop/views.py": "x = 2\n"})
    assert "main moved" in _plan(tmp_path)[1]
    # A force-push: the recorded head is no ancestor of the new one.
    rr.record(1)
    repo.git("checkout", "-q", "release")
    repo.git("reset", "-q", "--hard", "HEAD~1")
    repo.commit("rewritten", {"shop/views.py": "x = 3\n"})
    mode, reason, _ = _plan(tmp_path)
    assert mode == "full" and "not an ancestor" in reason


@pytest.mark.parametrize(
    ("name", "value", "why"),
    [
        ("EVENT", "schedule", "not a pull request"),
        ("RELEASE_PR", "false", "not a release pull request"),
        ("READINESS", "true", "readiness"),
        ("PR_NUMBER", "8", "the record is for pull request 7"),
        ("GITHUB_REPOSITORY", "other/repo", "first run is full"),
        ("HOA_TEST_FAILFAST_FILE", "", "not the owner's PC"),
    ],
)
def test_other_runs_are_full(repo, tmp_path, monkeypatch, name, value, why):
    rr.record(1)
    repo.commit("fix", {"shop/views.py": "x = 4\n"})
    monkeypatch.setenv(name, value)
    mode, reason, _ = _plan(tmp_path)
    assert mode == "full" and why in reason


def test_an_interrupted_full_run_removes_the_record(repo, tmp_path):
    rr.record(1)
    assert rr.record_path().is_file()
    data = json.loads(rr.record_path().read_text())
    assert data["base"] == repo.base and data["head"] == repo.head and data["pr"] == "7"
    assert "record removed" in rr.record(2)
    assert not rr.record_path().exists()
    repo.commit("fix", {"shop/views.py": "x = 5\n"})
    assert _plan(tmp_path)[0] == "full"


def test_a_fix_taken_back_reruns_the_full_runs_failures(repo, tmp_path):
    """PR 453 review: the rerun that passed emptied the list; the revert leaves no change
    against the recorded head, and the known failure must still run."""
    from core.tests import failfast

    store = rr.record_path().with_name("pr-7.json")
    failed = "shop/tests/test_more.py::test_more"
    failfast.write(store, [failed])
    before = (repo.path / "shop/views.py").read_text()
    rr.record(1)
    repo.commit("fix", {"shop/views.py": "x = 7\n"})
    failfast.write(store, [])  # the rerun passed
    repo.commit("take the fix back", {"shop/views.py": before})
    mode, reason, args = _plan(tmp_path)
    assert mode == "rerun", reason
    assert failed in args


def test_a_run_whose_collection_failed_is_never_recorded(repo, tmp_path):
    """PR 453 review: exit 1 alone does not prove every module collected."""
    from core.tests import failfast

    rr.record(1)
    store = rr.record_path().with_name("pr-7.json")
    failfast.write(store, [], collection_errors=1)
    assert "did not collect" in rr.record(1) and not rr.record_path().exists()
    store.unlink()
    assert "did not collect" in rr.record(0) and not rr.record_path().exists()


def test_a_builders_pull_request_never_records(repo, monkeypatch):
    monkeypatch.setenv("RELEASE_PR", "false")
    assert "nothing recorded" in rr.record(0)
    assert not rr.record_path().exists()


def test_the_command_writes_the_mode_for_the_workflow(repo, tmp_path, monkeypatch):
    output = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    assert rr.main(["plan", "--out", str(tmp_path / "rerun.txt")]) == 0
    assert output.read_text() == "mode=full\n"
    assert not (tmp_path / "rerun.txt").exists()


def test_ci_plans_before_the_run_and_records_after_a_full_one():
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    steps = ci["jobs"]["test-shard"]["steps"]
    names = [s.get("name") for s in steps]
    plan = steps[names.index("Release fix push (rerun plan)")]
    assert "release_rerun.py plan" in plan["run"]
    assert plan["env"]["RELEASE_PR"] == "${{ needs.changes.outputs.release_pr }}"
    pytest_step = steps[names.index("pytest")]
    assert '[ "$MODE" = rerun ] && what=("@$RUNNER_TEMP/rerun.txt")' in pytest_step["run"]
    record = steps[names.index("Record the full run (release pull request)")]
    assert "release_rerun.py record" in record["run"]
    assert "steps.plan.outputs.mode != 'rerun'" in record["if"]  # a rerun never records
    assert names.index("Release fix push (rerun plan)") < names.index("pytest")
    assert names.index("pytest") < names.index("Record the full run (release pull request)")
    checkout = steps[0]["with"]["fetch-depth"]
    assert "needs.changes.outputs.release_pr == 'true' && '0' || '2'" in checkout


def test_a_vanished_failing_test_or_a_long_failure_list_runs_the_whole_suite(repo, tmp_path):
    """Review SIR-001/501/003: a rerun never names a test that is gone, nor trusts a
    failure list cut at its limit."""
    from core.tests import failfast

    rr.record(1)
    store = rr.record_path().with_name("pr-7.json")
    failfast.write(store, ["shop/tests/test_gone.py::test_old"])
    repo.commit("fix", {"shop/views.py": "x = 6\n"})
    mode, reason, _ = _plan(tmp_path)
    assert mode == "full" and "gone or moved" in reason
    failfast.write(store, [f"shop/tests/test_more.py::test_{i}" for i in range(failfast.LIMIT)])
    mode, reason, _ = _plan(tmp_path)
    assert mode == "full" and "may be cut short" in reason


def test_a_template_change_reruns_its_apps_tests(repo, tmp_path):
    """Review SIR-503."""
    rr.record(0)
    repo.commit("wording", {"templates/shop/page.html": "<p>Our shop</p>\n"})
    mode, reason, args = _plan(tmp_path)
    assert mode == "rerun", reason
    assert "shop/tests/" in args


def test_a_changed_test_module_reruns_the_tests_that_import_it(repo, tmp_path):
    """Review SIR-502: shared helpers live in test modules too."""
    rr.record(0)
    content = "from shop import views\n\ndef test_page():\n    assert True\n"
    repo.commit("helper", {"shop/tests/test_views.py": content})
    mode, reason, args = _plan(tmp_path)
    assert mode == "rerun", reason
    assert "other/tests/test_uses_helper.py" in args


def test_the_size_counts_every_parametrized_case(monkeypatch):
    """Review SIR-504: the stable IDs count each case of a parametrized test."""
    cases = rr._cases_per_file()
    assert cases["core/tests/test_url_matrix.py"] > 1000


def test_a_rerun_that_cannot_run_falls_back_to_the_whole_suite():
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    run = next(s for s in ci["jobs"]["test-shard"]["steps"] if s.get("name") == "pytest")["run"]
    assert '[ "$MODE" = rerun ] && { [ "$code" = 4 ] || [ "$code" = 5 ]; }' in run
    assert run.count("pytest -p no:cacheprovider") == 2
    # That run is a full one: recorded and summarized as such.
    steps = {s.get("name"): s for s in ci["jobs"]["test-shard"]["steps"]}
    fell_back = "steps.pytest.outputs.fell_back == 'true'"
    assert 'echo "fell_back=true" >> "$GITHUB_OUTPUT"' in run
    assert fell_back in steps["Record the full run (release pull request)"]["if"]
    assert fell_back in steps["Test summary"]["env"]["MODE"]


def test_the_shared_template_folder_exists():
    """The pattern must name the real folder of shared fragments (0.156.0 review: it
    named templates/includes/, which this repository does not have)."""
    partials = [f"templates/partials/{p.name}" for p in (ROOT / "templates/partials").glob("*")]
    assert partials
    assert all(any(p.search(rel) for p in rr.FULL) for rel in partials)


def _other_runner(monkeypatch, tmp_path):
    """The PC's second runner: a state folder of its own; the shared copy came along."""
    monkeypatch.setenv("HOA_TEST_FAILFAST_FILE", str(tmp_path / "store2" / "pr-7.json"))


def test_a_fix_push_on_the_other_runner_finds_the_full_run(repo, tmp_path, monkeypatch):
    from core.tests import failfast

    failed = "shop/tests/test_more.py::test_more"
    rr.record(1)
    failfast.write(rr.record_path().with_name("pr-7.json"), [failed])
    assert "1 failures shared" in rr.share(1)
    _other_runner(monkeypatch, tmp_path)
    repo.commit("fix", {"shop/views.py": "x = 8\n"})
    mode, reason, args = _plan(tmp_path)
    assert mode == "rerun", reason
    assert args[0] == failed
    # Without the copy (a cache miss) the other runner runs everything.
    (repo.path / rr.SHARED / rr.SHARED_RECORD).unlink()
    assert _plan(tmp_path)[0] == "full"


def test_the_later_full_run_of_the_two_runners_counts(repo, tmp_path, monkeypatch):
    first = str(rr.record_path().with_name("pr-7.json"))
    rr.record(1)
    old = repo.head
    repo.commit("more", {"shop/views.py": "x = 9\n"})
    _other_runner(monkeypatch, tmp_path)
    from core.tests import failfast

    failfast.write(rr.record_path().with_name("pr-7.json"), [])
    rr.record(0)
    rr.share(0)
    monkeypatch.setenv("HOA_TEST_FAILFAST_FILE", first)  # back on the first runner
    assert rr.newest_record("7")["head"] == repo.head != old


def test_a_full_run_cut_short_takes_the_record_back_on_both_runners(repo, tmp_path, monkeypatch):
    first = str(rr.record_path().with_name("pr-7.json"))
    rr.record(1)
    rr.share(1)
    _other_runner(monkeypatch, tmp_path)
    rr.record(2)
    assert "removed record" in rr.share(2)
    repo.commit("fix", {"shop/views.py": "x = 10\n"})
    assert _plan(tmp_path)[0] == "full"
    monkeypatch.setenv("HOA_TEST_FAILFAST_FILE", first)  # its own older record is still there
    assert rr.record_path().is_file() and _plan(tmp_path)[0] == "full"


def test_a_run_cut_short_never_drops_the_shared_failures(repo, tmp_path, monkeypatch):
    from core.tests import failfast

    failed = "shop/tests/test_more.py::test_more"
    rr.record(1)
    failfast.write(rr.record_path().with_name("pr-7.json"), [failed])
    rr.share(1)
    _other_runner(monkeypatch, tmp_path)
    failfast.write(rr.record_path().with_name("pr-7.json"), [])
    rr.share(2)
    assert failfast.read(repo.path / rr.SHARED / rr.SHARED_FAILURES) == [failed]
    rr.share(0)
    assert failfast.read(repo.path / rr.SHARED / rr.SHARED_FAILURES) == []


def test_a_later_full_run_replaces_this_runners_older_failures(repo, tmp_path, monkeypatch):
    """Review SIR-508: an old list naming a test since removed forced the full run."""
    import os

    from core.tests import failfast

    first = rr.record_path().with_name("pr-7.json")
    failfast.write(first, ["shop/tests/test_gone.py::test_old"])
    os.utime(first, (1, 1))
    _other_runner(monkeypatch, tmp_path)
    failfast.write(rr.record_path().with_name("pr-7.json"), [])
    rr.record(0)
    rr.share(0)
    monkeypatch.setenv("HOA_TEST_FAILFAST_FILE", str(first))
    repo.commit("fix", {"shop/views.py": "x = 11\n"})
    mode, reason, _ = _plan(tmp_path)
    assert mode == "rerun", reason


@pytest.mark.parametrize(("name", "value"), [("PR_NUMBER", "8"), ("GITHUB_REPOSITORY", "o/r")])
def test_another_pull_requests_copy_is_never_used(repo, tmp_path, monkeypatch, name, value):
    rr.record(1)
    rr.share(1)
    _other_runner(monkeypatch, tmp_path)
    monkeypatch.setenv(name, value)
    assert "nothing to share" in rr.share(1)
    assert _plan(tmp_path)[0] == "full"


def test_ci_carries_the_record_between_the_runners():
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    steps = ci["jobs"]["test-shard"]["steps"]
    names = [s.get("name") for s in steps]
    restore = steps[names.index("Full-run record of this pull request (from either runner)")]
    keep = steps[names.index("Keep the full-run record")]
    for step in (restore, keep):
        assert step["continue-on-error"] is True  # a cache fault is the full run, never red
        assert step["with"]["path"] == rr.SHARED  # relative: found again on either runner
        assert step["with"]["key"].startswith("full-run-${{ github.event.pull_request.number }}-")
    assert "contains(needs.changes.outputs.test_runner, 'hoa-local')" in restore["if"]
    assert restore["with"]["restore-keys"] == "full-run-${{ github.event.pull_request.number }}-"
    order = [
        "Full-run record of this pull request (from either runner)",
        "Release fix push (rerun plan)",
        "pytest",
        "Record the full run (release pull request)",
        "Share the full-run record",
        "Keep the full-run record",
    ]
    assert sorted(order, key=names.index) == order
