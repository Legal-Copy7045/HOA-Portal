"""The outside watcher (0.65.0): .github/workflows/watcher.yml and
.github/scripts/watcher.py. Every 10 minutes from GitHub's own runners, never
on pull requests, least permissions (contents read, issues write), pinned
like CI; one issue per host after 25 minutes of failures, closed when the
host answers again."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "watcher.yml"


def _load():
    spec = importlib.util.spec_from_file_location(
        "watcher_script", ROOT / ".github" / "scripts" / "watcher.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


watcher = _load()


def _wf():
    return yaml.safe_load(WORKFLOW.read_text())


def test_runs_every_ten_minutes_and_by_hand_never_on_pull_requests():
    wf = _wf()
    on = wf.get("on") or wf.get(True)  # YAML 1.1 reads "on" as True
    assert set(on) == {"schedule", "workflow_dispatch"}
    assert on["schedule"] == [{"cron": "*/10 * * * *"}]
    text = WORKFLOW.read_text()
    assert "pull_request" not in text and "push:" not in text
    assert wf["concurrency"] == {"group": "watcher", "cancel-in-progress": False}


def test_githubs_runner_least_permissions_and_a_timeout():
    wf = _wf()
    assert wf["permissions"] == {"contents": "read"}
    (job,) = wf["jobs"].values()
    assert job["runs-on"] == "ubuntu-latest"
    assert "self-hosted" not in WORKFLOW.read_text() and "LOCAL_RUNNER" not in WORKFLOW.read_text()
    assert job["permissions"] == {"contents": "read", "issues": "write"}
    # Long enough for the 25-minute wait; owner 2026-12-04: never under 3 hours.
    assert max(watcher.ALERT_MINUTES + 5, 180) <= job["timeout-minutes"] <= 360


def test_actions_are_pinned_by_commit_like_ci():
    text = WORKFLOW.read_text()
    uses = [line.strip() for line in text.splitlines() if re.match(r"\s*(- )?uses:", line)]
    assert uses
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    for line in uses:
        assert re.search(r"@[0-9a-f]{40}\s+# v\d", line), line
        assert line.split("uses: ")[1] in ci  # the same pin CI uses
    (job,) = _wf()["jobs"].values()
    checkout = job["steps"][0]
    assert checkout["with"]["persist-credentials"] is False


def test_watcher_is_not_part_of_ci_result():
    ci = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())
    assert "watcher" not in str(ci["jobs"]["ci-result"])
    assert "watcher" not in (ROOT / ".github" / "workflows" / "ci.yml").read_text()


@pytest.mark.parametrize(
    ("value", "hosts"),
    [
        (None, ["portal-dev.oakcreekhoa.com"]),
        ("", ["portal-dev.oakcreekhoa.com"]),
        ("oakcreekhoa.com, www.oakcreekhoa.com", ["oakcreekhoa.com", "www.oakcreekhoa.com"]),
        ("A.example.org a.example.org", ["a.example.org"]),
        ("https://x.example.org/healthz evil;rm 10.0.0.1 ok.example.org", ["ok.example.org"]),
    ],
)
def test_hosts_come_from_the_variable_as_plain_names_only(value, hosts):
    assert watcher.parse_hosts(value) == hosts


class FakeGitHub:
    def __init__(self, open_issues=None):
        self.issues = dict(open_issues or {})
        self.opened: list[str] = []
        self.closed: list[tuple[int, str]] = []

    def open_issues(self):
        return dict(self.issues)

    def open_issue(self, title, body):
        self.opened.append(title)
        assert "healthz" in body

    def close_issue(self, number, comment):
        self.closed.append((number, comment))


def _never_wait(*_):
    raise AssertionError("must not wait")


def test_a_healthy_host_needs_nothing():
    gh = FakeGitHub()
    assert watcher.run(["a.example.org"], gh, check=lambda h: True, wait=_never_wait) == {
        "a.example.org": "up"
    }
    assert not gh.opened and not gh.closed


def test_a_failure_that_lasts_the_whole_window_opens_one_issue():
    gh = FakeGitHub()
    out = watcher.run(["a.example.org"], gh, check=lambda h: False, wait=lambda h, c: set(h))
    assert out == {"a.example.org": "alerted"}
    assert gh.opened == ["Site down: a.example.org"]


def test_a_brief_failure_opens_nothing():
    gh = FakeGitHub()
    out = watcher.run(["a.example.org"], gh, check=lambda h: False, wait=lambda h, c: set())
    assert out == {"a.example.org": "brief failure"} and not gh.opened


def test_an_already_reported_host_is_not_reported_again_or_waited_on():
    gh = FakeGitHub({"Site down: a.example.org": 7})
    out = watcher.run(["a.example.org"], gh, check=lambda h: False, wait=_never_wait)
    assert out == {"a.example.org": "still down"} and not gh.opened


def test_a_host_back_up_closes_its_issue_with_a_comment():
    gh = FakeGitHub({"Site down: a.example.org": 7, "Site down: b.example.org": 8})
    out = watcher.run(["a.example.org"], gh, check=lambda h: True, wait=_never_wait)
    assert out == {"a.example.org": "recovered"}
    assert gh.closed and gh.closed[0][0] == 7 and gh.closed[0][1].startswith("Back up")


def test_the_wait_stops_as_soon_as_the_host_answers_and_alerts_only_after_the_window():
    clock = {"t": 0.0}

    def sleep(seconds):
        clock["t"] += seconds

    answers = iter([False, False, True])
    assert (
        watcher.down_for_whole_window(
            ["a.example.org"], lambda h: next(answers), sleep=sleep, now=lambda: clock["t"]
        )
        == set()
    )
    assert clock["t"] == 3 * watcher.INTERVAL_SECONDS
    clock["t"] = 0.0
    calls = []
    assert watcher.down_for_whole_window(
        ["a.example.org"],
        lambda h: calls.append(h) or False,
        sleep=sleep,
        now=lambda: clock["t"],
    ) == {"a.example.org"}
    assert clock["t"] >= watcher.ALERT_MINUTES * 60
    assert len(calls) == watcher.ALERT_MINUTES * 60 // watcher.INTERVAL_SECONDS


def test_two_hosts_down_share_one_window_and_both_are_reported():
    """BUG-005: failing hosts are rechecked together, so two hosts down at
    once take one 25-minute window (well inside the job's timeout), not two,
    and both get an issue in the same run."""
    clock = {"t": 0.0}

    def sleep(seconds):
        clock["t"] += seconds

    def wait(hosts, check):
        return watcher.down_for_whole_window(hosts, check, sleep=sleep, now=lambda: clock["t"])

    gh = FakeGitHub()
    hosts = ["a.example.org", "b.example.org", "c.example.org"]
    out = watcher.run(hosts, gh, check=lambda h: h == "c.example.org", wait=wait)
    assert out == {"a.example.org": "alerted", "b.example.org": "alerted", "c.example.org": "up"}
    assert gh.opened == ["Site down: a.example.org", "Site down: b.example.org"]
    # One window for both, inside the job's timeout.
    (job,) = _wf()["jobs"].values()
    assert watcher.ALERT_MINUTES * 60 <= clock["t"] < (watcher.ALERT_MINUTES + 1) * 60
    assert clock["t"] < job["timeout-minutes"] * 60


def test_one_host_back_during_the_window_drops_out_and_the_other_is_reported():
    clock = {"t": 0.0}
    rounds = {"n": 0}

    def sleep(seconds):
        clock["t"] += seconds
        rounds["n"] += 1

    def check(host):
        # b answers from the third round of rechecks on; a never does.
        return host == "b.example.org" and rounds["n"] >= 3

    down = watcher.down_for_whole_window(
        ["a.example.org", "b.example.org"], check, sleep=sleep, now=lambda: clock["t"]
    )
    assert down == {"a.example.org"}


def test_a_redirect_is_not_healthy(monkeypatch):
    """A redirect (Cloudflare Access's sign-in page) must count as down."""
    import urllib.error

    class Opener:
        def open(self, *a, **k):
            raise urllib.error.HTTPError("u", 302, "Found", {}, None)

    monkeypatch.setattr(watcher.urllib.request, "build_opener", lambda *a: Opener())
    assert watcher.healthy("a.example.org") is False
