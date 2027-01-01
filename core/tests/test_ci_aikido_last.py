"""Aikido never has the last word (owner 2026-12-18, D-AIKIDO-LAST): ci-result fails while a
conversation Aikido started ends with Aikido and is not resolved, and aikido-recheck.yml re-runs
ci-result when a review comment or conversation changes."""

import importlib.util
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".github" / "scripts" / "aikido_threads.py"
BOT = {"login": "aikido-pr-checks"}
US = {"login": "Legal-Copy7045"}


def _mod():
    spec = importlib.util.spec_from_file_location("aikido_threads", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _thread(first, last, resolved=False, path="core/x.py"):
    return {
        "isResolved": resolved,
        "path": path,
        "line": 7,
        "opener": {"nodes": [{"author": first[0], "body": first[1], "url": "u1"}]},
        "latest": {"nodes": [{"author": last[0], "body": last[1], "url": "u2"}]},
    }


FINDING = ":yellow_circle: **Medium** - **Something leaks**\n\nDetails"


def test_a_finding_nobody_answered_waits():
    open_ = _mod().waiting([_thread((BOT, FINDING), (BOT, FINDING))])
    assert [t["title"] for t in open_] == [":yellow_circle: Medium - Something leaks"]


def test_a_follow_up_after_our_reply_waits():
    later = "Partially fixed in commit abc.\n\nThis issue remains because ..."
    open_ = _mod().waiting([_thread((BOT, FINDING), (BOT, later))])
    assert open_ and open_[0]["said"].startswith("Partially fixed")


def test_answered_closed_or_resolved_conversations_pass():
    m = _mod()
    closing = ":white_check_mark: Based on your feedback, we ignored this issue because ..."
    assert not m.waiting(
        [
            _thread((BOT, FINDING), (US, "Fixed in 1234567.")),
            _thread((BOT, FINDING), (BOT, closing)),
            _thread((BOT, FINDING), (BOT, "\u2705 Fixed")),
            _thread((BOT, FINDING), (BOT, FINDING), resolved=True),
            # A person's own review conversation is not Aikido's.
            _thread((US, "nit"), (US, "nit")),
        ]
    )


def test_comment_text_never_becomes_a_workflow_command():
    assert "::" not in _mod()._safe("::set-output name=x::y\n::error::z")


def test_ci_result_reads_the_conversations_on_pull_requests_only():
    ci = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())
    job = ci["jobs"]["ci-result"]
    assert job["permissions"] == {
        "contents": "read",
        "pull-requests": "read",
        "checks": "read",
        "issues": "read",
    }
    step = next(s for s in job["steps"] if s.get("name") == "Review conversations answered")
    assert step["if"] == "github.event_name == 'pull_request'"
    assert "aikido_threads.py" in step["run"]
    assert step["env"]["GITHUB_TOKEN"] == "${{ github.token }}"


def test_the_recheck_reruns_only_ci_result_for_ready_same_repository_pull_requests():
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "aikido-recheck.yml").read_text())
    on = wf[True]  # YAML reads the key "on" as True
    assert set(on) == {
        "pull_request_review_comment",
        "pull_request_review",
        "check_run",  # D-STAND-IN: CodeRabbit's review finishing
    }  # 0.140.0: pull_request_review_thread is no workflow trigger (GitHub refuses the file)
    assert on["check_run"] == {"types": ["completed"]}
    assert wf["permissions"] == {"contents": "read"}  # every workflow (test_image_pins)
    job = wf["jobs"]["recheck"]
    assert job["permissions"] == {
        "actions": "write",
        "contents": "read",
        "pull-requests": "read",
    }
    assert "!github.event.pull_request.draft" in job["if"]
    assert "github.event.check_run.app.slug == 'coderabbitai'" in job["if"]
    assert "head.repo.full_name == github.repository" in job["if"]
    checkout, run = job["steps"]
    # Main's one script, never the branch's code: the job's token may re-run jobs.
    assert checkout["with"]["ref"] == "${{ github.event.repository.default_branch }}"
    assert checkout["with"]["sparse-checkout"] == ".github/scripts/recheck.py"
    assert checkout["with"]["persist-credentials"] is False
    assert run["run"] == "python3 recheck/.github/scripts/recheck.py"


def _recheck(heads, runs, gate):
    """recheck.py against a stand-in GitHub: the head commits it reads in turn, the CI run's states
    in turn and ci-result's state; what it answered and what it re-ran."""
    spec = importlib.util.spec_from_file_location(
        "recheck_script", ROOT / ".github" / "scripts" / "recheck.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    heads, runs, posted = list(heads), list(runs), []

    def call(path, method="GET"):
        if method == "POST":
            posted.append(path)
            return None
        if "/pulls/" in path:
            return {"head": {"sha": heads.pop(0) if len(heads) > 1 else heads[0]}}
        if path.endswith("/jobs?per_page=100"):
            jobs = [{"id": 1, "name": "pages", "status": "completed"}]
            return {
                "jobs": jobs + ([{"id": 7, "name": "ci-result", "status": gate}] if gate else [])
            }
        state = runs.pop(0) if len(runs) > 1 else runs[0]
        found = [{"id": 5, "status": state[0], "run_attempt": state[1]}] if state else []
        return {"workflow_runs": found}

    code, text = module.recheck("o/r", "3", "abc", call=call, sleep=lambda _s: None)
    return code, text, posted


RERUN = ["repos/o/r/actions/jobs/7/rerun"]


@pytest.mark.parametrize(
    ("heads", "runs", "gate", "code", "posted"),
    [
        (["abc"], [("completed", 1)], "completed", 0, RERUN),
        # ci-result has read the conversations already and the run is ending: wait, then re-run.
        (["abc"], [("in_progress", 1), ("completed", 1)], "completed", 0, RERUN),
        (["abc"], [("in_progress", 2), ("completed", 2)], "in_progress", 0, RERUN),
        # Still to come: it reads them itself.
        (["abc"], [("in_progress", 1)], "queued", 0, []),
        (["abc"], [("in_progress", 1)], None, 0, []),
        (["abc"], [None], None, 0, []),
        # Never an older commit's: that cancels the newer commit's CI (catch-up #442).
        (["new"], [("completed", 1)], "completed", 0, []),
        (["abc", "new"], [("in_progress", 1), ("completed", 1)], "completed", 0, []),
        (["abc"], [("in_progress", 1)], "completed", 1, []),  # never ends: red, nothing re-run
        (["abc"], [("completed", 1)], None, 0, []),
        # Waiting for a runner, maybe this one: never hold it.
        (["abc"], [("in_progress", 2)], "queued", 0, []),
    ],
    ids=[
        "ended",
        "ending",
        "rerun-ending",
        "waiting",
        "not-started",
        "no-run",
        "older-commit",
        "pushed-meanwhile",
        "never-ends",
        "no-gate",
        "rerun-waiting",
    ],
)
def test_the_recheck_reruns_ci_result_alone_and_only_when_it_has_ended(
    heads, runs, gate, code, posted
):
    got = _recheck(heads, runs, gate)
    assert (got[0], got[2]) == (code, posted), got[1]


def test_only_the_aikido_app_speaks_for_aikido_and_an_empty_comment_is_no_crash():
    # 0.140.0 review EXP-001 (look-alike login) and BUG-004 (empty follow-up).
    m = _mod()
    lookalike = {"login": "notaikido123"}
    # A look-alike's finding never holds the merge, and its "closing" mark is no Aikido note.
    later = (BOT, "Partially fixed.\n\nThis issue remains because ...")
    assert m.waiting([_thread((BOT, FINDING), later)])
    assert not m.waiting([_thread((lookalike, FINDING), (lookalike, FINDING))])
    open_ = m.waiting([_thread((BOT, FINDING), (BOT, "   "))])
    assert open_ and open_[0]["said"] == ""
