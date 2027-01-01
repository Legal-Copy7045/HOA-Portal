"""Timing failures never block a release (D-TIMING, owner 2026-12-19, regression/flaky.py):
failed tests are retried once alone, and timing failures are kept across runs as flaky issues;
a second failure goes on the catch-up list."""

from __future__ import annotations

import json
import shutil
import subprocess  # nosec B404 - runs the workflow's own step with bash
from pathlib import Path

import yaml

from core.child_env import child_env
from regression import flaky, walk_baseline

ROOT = Path(__file__).resolve().parents[2]

SUMMARY = """
....F..
=========================== short test summary info ============================
FAILED core/tests/test_a.py::test_one - AssertionError: page text
ERROR comms/tests/test_b.py::test_two[x] - TimeoutError
FAILED core/tests/test_a.py::test_one - AssertionError: page text
==== 2 failed, 100 passed in 9.00s ====
"""


def test_failed_tests_are_read_from_the_short_summary_ids_only():
    assert flaky.failing(SUMMARY) == [
        "core/tests/test_a.py::test_one",
        "comms/tests/test_b.py::test_two[x]",
    ]
    assert flaky.failing("no summary here\nFAILED x::y") == []


def test_only_a_few_collected_failures_are_retried():
    assert flaky.retryable(["a.py::t"]) == ""
    assert "no failed test" in flaky.retryable([])
    many = [f"a.py::t{n}" for n in range(flaky.MAX_TESTS + 1)]
    assert "not a flake" in flaky.retryable(many)
    assert "did not collect" in flaky.retryable(["a.py::t", "broken_module.py"])


def test_a_retry_that_passes_passes_the_step_and_one_that_fails_does_not(
    tmp_path, monkeypatch, capsys
):
    out = tmp_path / "pytest-output.txt"
    out.write_text(SUMMARY, encoding="utf-8")
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("HOA_TEST_PASSED_OUT", str(tmp_path / "affected-passed.json"))
    calls = []

    def fake(cmd, env):
        calls.append((cmd, env))
        return 0

    monkeypatch.setattr(flaky.subprocess, "call", fake)
    assert flaky.retry_tests(out) == 0
    cmd, env = calls[0]
    assert cmd[-2:] == ["core/tests/test_a.py::test_one", "comms/tests/test_b.py::test_two[x]"]
    assert "-n" in cmd and cmd[cmd.index("-n") + 1] == "0"
    # The retry never rewrites the affected step's record of passed tests.
    assert "HOA_TEST_PASSED_OUT" not in env and "HOA_TEST_PASSED_IN" not in env
    printed = capsys.readouterr().out
    assert (
        "::warning title=Timing failure (not blocking) (2)::test: core/tests/test_a.py::" in printed
    )
    assert "page text" not in printed and "page text" not in summary.read_text(encoding="utf-8")

    monkeypatch.setattr(flaky.subprocess, "call", lambda cmd, env: 1)
    assert flaky.retry_tests(out) == 1
    assert "blocks the release" in capsys.readouterr().out


def test_too_many_failures_are_not_retried(tmp_path, monkeypatch):
    rows = "\n".join(f"FAILED a.py::t{n} - x" for n in range(flaky.MAX_TESTS + 1))
    out = tmp_path / "o.txt"
    out.write_text(f"== short test summary info ==\n{rows}\n", encoding="utf-8")
    monkeypatch.setattr(
        flaky.subprocess, "call", lambda *a, **k: (_ for _ in ()).throw(AssertionError)
    )
    assert flaky.retry_tests(out) == 1


def test_a_first_failure_opens_an_issue_and_a_second_puts_it_on_the_catch_up_list():
    issues = [
        {"number": 7, "title": "Timing failure: flow: Live meeting", "labels": [{"name": "flaky"}]},
        {
            "number": 8,
            "title": "Timing failure: test: a.py::t",
            "labels": [{"name": "flaky"}, {"name": "catch-up"}],
        },
    ]
    todo = flaky.plan(
        ["flow: Live meeting", "test: a.py::t", "flow: Autopay", "flow: Autopay"], issues
    )
    assert todo == [
        ("second", "flow: Live meeting", 7),
        ("again", "test: a.py::t", 8),
        ("open", "flow: Autopay", None),
    ]


class FakeGitHub(flaky.GitHub):
    def __init__(self, issues):
        super().__init__("t", "o/r")
        self.issues, self.sent = issues, []

    def call(self, method, path, body=None):
        self.sent.append((method, path, body))
        return {"number": 99} if method == "POST" and path.endswith("/issues") else None

    def pages(self, path, key=None, most=5):
        if "/jobs" in path:
            return [{"check_run_url": "https://api.github.com/repos/o/r/check-runs/1"}, {}]
        if path.endswith("/annotations"):
            return [
                {"title": "Low findings for the next release (1)", "message": "phone: x"},
                {
                    "title": "Timing failure (not blocking) (2)",
                    "message": "flow: Live meeting\ntest: a.py::t",
                },
            ]
        return self.issues


def test_the_record_reads_this_runs_warnings_and_keeps_one_issue_per_check():
    gh = FakeGitHub(
        [
            {
                "number": 7,
                "title": "Timing failure: flow: Live meeting",
                "labels": [{"name": "flaky"}],
            }
        ]
    )
    env = {"GITHUB_REPOSITORY": "o/r", "GITHUB_RUN_ID": "5", "FLAKY_WHERE": "pull request 1"}
    assert flaky.record(env, gh) == 0
    sent = [(m, p) for m, p, _b in gh.sent]
    assert ("POST", "repos/o/r/issues/7/labels") in sent
    assert ("POST", "repos/o/r/issues/7/comments") in sent
    opened = next(b for m, p, b in gh.sent if p == "repos/o/r/issues")
    assert opened["title"] == "Timing failure: test: a.py::t" and opened["labels"] == ["flaky"]
    assert "actions/runs/5" in opened["body"]


def test_the_record_never_turns_a_run_red(monkeypatch, capsys):
    assert flaky.record({}) == 0  # not on GitHub Actions: nothing to record
    monkeypatch.setattr(flaky, "record", lambda: 1 / 0)
    assert flaky.main(["record"]) == 0
    assert "Timing failures not recorded" in capsys.readouterr().out


def test_the_api_client_calls_only_github():
    import pytest

    with pytest.raises(ValueError):
        flaky.GitHub("t", "o/r").call("GET", "https://example.invalid/x")


def test_the_walk_and_the_tests_name_timing_failures_the_same_way():
    assert walk_baseline.TIMING_TITLE == flaky.TITLE


def test_ci_retries_failed_tests_and_records_without_blocking():
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    steps = {s.get("name"): s for s in ci["jobs"]["test-shard"]["steps"]}
    # One pytest run since D-CI-HALF (the affected tests run first inside it).
    assert "flaky.py retry-tests pytest-output.txt" in steps["pytest"]["run"]
    job = ci["jobs"]["flaky-record"]
    assert job["needs"] == ["changes", "test-shard", "walk"]
    assert job["permissions"] == {
        "actions": "read",
        "checks": "read",
        "contents": "read",
        "issues": "write",
    }
    assert "head.repo.full_name == github.repository" in job["if"]
    assert "flaky.py record" in job["steps"][-1]["run"]
    # Waited for by the required check, never counted: a record that fails cannot hold a release.
    gate = ci["jobs"]["ci-result"]
    assert "flaky-record" in gate["needs"]
    run = gate["steps"][0]["run"]
    for record, other, code in (
        ("failure", "success", 0),
        ("cancelled", "skipped", 0),
        ("success", "failure", 1),
        ("success", "cancelled", 1),
    ):
        needs = {"flaky-record": {"result": record}, "pages": {"result": other}}
        done = subprocess.run(  # nosec B603 - the workflow's own step
            [shutil.which("bash"), "-e", "-c", run],
            env=child_env({"NEEDS": json.dumps(needs), "IS_DRAFT": "false"}),
            capture_output=True,
            text=True,
        )
        assert done.returncode == code, (record, other, done.stdout, done.stderr)


def test_documented_in_the_release_rules():
    text = (ROOT / "docs/claude/development.md").read_text(encoding="utf-8")
    assert "D-TIMING" in text and "flaky.py" in text
    assert "D-TIMING" in (ROOT / "docs/decisions.md").read_text(encoding="utf-8")
