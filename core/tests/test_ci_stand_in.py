"""Stand-in review in Aikido's place (D-STAND-IN, owner 2026-12-19): our own reviewer posts
nothing on GitHub; its findings and each one's outcome are committed in
regression/reviews/stand-in/<branch>.json, and ci-result's "Stand-in review outcomes recorded" step
holds the merge while a critical, high or medium finding has none. GitHub conversations stay for the
outside reviewers only (Aikido, CodeRabbit), and the merge waits while CodeRabbit's review runs."""

import importlib.util
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
OWNER = "Legal-Copy7045"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _check():
    return _load("stand_in_check", ROOT / ".github" / "scripts" / "stand_in_check.py")


def _sir():
    sys.path.insert(0, str(ROOT / ".github" / "scripts"))
    return _load("stand_in_review", ROOT / "regression" / "stand_in_review.py")


def _ci():
    return _load("aikido_threads", ROOT / ".github" / "scripts" / "aikido_threads.py")


FINDING = {
    "id": "SIR-001",
    "severity": "medium",
    "title": "Board page shows another lot's balance",
    "file": "finance/views.py",
    "line": 12,
    "description": "The queryset is not scoped.",
    "scenario": "An owner opens the page for lot 7.",
    "recommendation": "Use the scoped queryset.",
    "verified": True,
}


def test_a_pull_request_that_changes_code_needs_the_review_and_docs_or_dependabot_do_not():
    c = _check()
    assert c.needs_review(["finance/views.py"], OWNER)
    assert c.needs_review([".github/workflows/ci.yml"], OWNER)
    assert c.needs_review(["templates/x.html", "docs/a.md"], OWNER)
    assert not c.needs_review(["docs/claude/roadmap.md", "CHANGELOG.md", "VERSION"], OWNER)
    assert not c.needs_review(["requirements/base.txt", "web/app.py"], "dependabot[bot]")
    for path in ("requirements/base.txt", "pyproject.toml", "docker/clamd.conf", ".env.example"):
        assert c.needs_review([path], OWNER), path  # SIR-008
    for path in (  # release 0.142 review EXP-002
        "docker-compose.yml",
        "docker-compose.override.yaml",
        ".dockerignore",
        "docker/postgres/init-roles.sql",
        "core/scoping_allowlist.yaml",
        "core/safe_html_allowlist.yaml",
    ):
        assert c.needs_review([path], OWNER), path
    assert c.slug("claude/project-thread-wa7n5a") == "claude-project-thread-wa7n5a"
    assert "/" not in c.slug("../../etc/x")


def test_every_medium_and_up_needs_an_outcome_and_lows_never_block():
    c = _check()
    rec = {"status": "done", "findings": [dict(FINDING, outcome="open")]}
    assert c.problems(rec) and "no outcome" in c.problems(rec)[0]
    rec["findings"][0].update(outcome="fixed")
    assert c.problems(rec) == []
    rec["findings"][0].update(outcome="not-real")
    assert "reason" in c.problems(rec)[0]
    rec["findings"][0].update(note="the view already filters by the actor's lots")
    assert c.problems(rec) == []
    rec["findings"][0].update(outcome="catch-up", note="")
    assert "issue" in c.problems(rec, "pre-production")[0]
    rec["findings"][0].update(issue="#312")
    assert "edge case" in c.problems(rec, "pre-production")[0]
    rec["findings"][0].update(note="insider-only: needs a board login and a second tab")
    assert c.problems(rec, "pre-production") == []
    low = {"status": "done", "findings": [dict(FINDING, severity="low", outcome="open")]}
    assert c.problems(low) == []
    assert c.problems({"status": "failed", "findings": []})


def test_a_critical_or_high_finding_is_never_queued_for_catch_up():
    c = _check()
    for sev in ("critical", "high"):
        rec = {
            "status": "done",
            "findings": [dict(FINDING, severity=sev, outcome="catch-up", issue="#9")],
        }
        assert "never queued" in c.problems(rec)[0]


def test_the_record_keeps_no_details_and_never_lists_a_finding_twice():
    m = _sir()
    same = dict(FINDING, line=40, title=" board page shows ANOTHER lot's balance")
    rec = m.merge({}, [FINDING, same])
    assert len(rec["findings"]) == 1
    kept = rec["findings"][0]
    assert kept["outcome"] == "open"
    assert set(kept) == {"id", "severity", "title", "file", "line", "outcome"}  # public repository
    m.set_outcome(rec, "SIR-001", "fixed", note="scoped in abc1234")
    rec = m.merge(rec, [dict(FINDING, title="Second", id="SIR-001")])
    assert [(f["id"], f["outcome"]) for f in rec["findings"]] == [
        ("SIR-001", "fixed"),
        ("SIR-002", "open"),
    ]


def test_a_running_coderabbit_review_holds_the_merge_until_done_or_30_minutes():
    ci = _ci()

    def run(status, app="coderabbitai"):
        return {
            "name": "CodeRabbit",
            "app": {"slug": app},
            "status": status,
            "started_at": "2026-12-19T05:00:00Z",
        }

    now = datetime(2026, 12, 19, 5, 10, tzinfo=UTC)
    assert ci.coderabbit_running([run("in_progress")], now)[0] is True
    assert ci.coderabbit_running([run("completed")], now)[0] is False
    skipped = dict(run("completed"), conclusion="skipped")  # its free review limit (PR 289)
    assert "skipped" in ci.coderabbit_running([skipped], now)[1]
    assert ci.coderabbit_running([], now)[0] is False  # never asked for: nothing to wait for
    late = datetime(2026, 12, 19, 5, 31, tzinfo=UTC)
    held, note = ci.coderabbit_running([run("in_progress")], late)
    assert held is False and "not waited for" in note
    assert ci.coderabbit_running([run("in_progress", app="someone")], now)[0] is False


def _thread(first, last, everyone=None, resolved=False):
    return {
        "isResolved": resolved,
        "path": "core/x.py",
        "line": 7,
        "opener": {"nodes": [{"author": {"login": first[0]}, "body": first[1], "url": "u1"}]},
        "latest": {"nodes": [{"author": {"login": last[0]}, "body": last[1], "url": "u2"}]},
        "everyone": {
            "nodes": [{"author": {"login": who}} for who in (everyone or [first[0], last[0]])]
        },
    }


def test_coderabbit_conversations_wait_only_until_someone_answers():
    ci = _ci()
    bot = "coderabbitai"
    waiting = ci.waiting([_thread((bot, "Issue"), (bot, "Issue"))], OWNER)
    assert [t["who"] for t in waiting] == ["CodeRabbit"]
    acked = _thread((bot, "Issue"), (bot, "Thanks, noted."), everyone=[bot, OWNER, bot])
    assert not ci.waiting([acked], OWNER)
    # Our own comments are never a reviewer's conversation (the stand-in posts nothing).
    assert not ci.waiting([_thread((OWNER, "note"), (OWNER, "note"))], OWNER)


def test_status_lists_coderabbit_conversations_nobody_answered():
    m = _sir()
    bot = "coderabbitai[bot]"

    def c(cid, login, reply_to=None):
        out = {"id": cid, "user": {"login": login}, "created_at": f"2026-12-19T00:00:{cid:02d}Z"}
        if reply_to:
            out["in_reply_to_id"] = reply_to
        return out

    found = m.coderabbit_open(
        [c(1, bot), c(2, bot), c(3, OWNER, reply_to=2), c(4, bot), c(5, "other[bot]", reply_to=4)],
        OWNER,
    )
    assert [x["id"] for x in found] == [1, 4]  # SIR-011: only our reply answers, as in CI


def test_the_checks_and_the_procedure_are_wired():
    ci = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())
    steps = {s.get("name"): s for s in ci["jobs"]["ci-result"]["steps"]}
    conv = steps["Review conversations answered"]
    assert conv["env"]["HEAD_SHA"] == "${{ github.event.pull_request.head.sha }}"
    mine = steps["Stand-in review outcomes recorded"]
    assert mine["if"] == "github.event_name == 'pull_request'"
    assert "stand_in_check.py" in mine["run"]
    assert mine["env"]["HEAD_REF"] == "${{ github.event.pull_request.head.ref }}"
    assert "${{" not in mine["run"]  # untrusted values reach the script only through env
    rabbit = yaml.safe_load((ROOT / ".coderabbit.yaml").read_text())
    assert rabbit["reviews"]["auto_review"]["drafts"] is True
    dev = (ROOT / "docs" / "claude" / "development.md").read_text()
    assert "Stand-in review" in dev and "stand_in_review.py" in dev
    assert "@coderabbitai review" in dev


def test_a_finding_reported_again_opens_again():
    # Stand-in review of PR 289, SIR-001: a repeat means the fix is incomplete.
    m = _sir()
    rec = m.merge({}, [FINDING])
    m.set_outcome(rec, "SIR-001", "fixed", note="scoped in abc1234")
    rec = m.merge(rec, [dict(FINDING, severity="high", line=20)])
    kept = rec["findings"][0]
    assert (kept["outcome"], kept["severity"], kept["line"]) == ("open", "high", 20)
    assert kept["history"] == ["fixed: scoped in abc1234"] and "note" not in kept


def test_the_review_must_be_of_this_branch_and_see_every_later_code_change():
    # SIR-002: a record left by an older branch of the same name, or code added after the review.
    c = _check()
    rec = {"findings": [dict(FINDING, outcome="fixed")]}
    assert "history" in c.after_review({"status": "diverged", "files": []}, rec)[0]
    fix = {
        "status": "ahead",
        "files": [{"filename": "finance/views.py"}, {"filename": "finance/tests/test_views.py"}],
    }
    assert c.after_review(fix, rec) == []
    late = {"status": "ahead", "files": [{"filename": "votes/new.py"}, {"filename": "docs/x.md"}]}
    assert c.after_review(late, rec) == [
        "votes/new.py changed after the review: review again (brief, record)"
    ]


def test_a_coderabbit_run_without_a_start_time_never_holds_and_only_we_answer():
    # SIR-004 and SIR-005.
    ci = _ci()
    now = datetime(2026, 12, 19, 5, 10, tzinfo=UTC)
    run = {"name": "CodeRabbit", "app": {"slug": "coderabbitai"}, "status": "queued"}
    assert ci.coderabbit_running([run], now)[0] is False
    bot = "coderabbitai"
    other = _thread((bot, "Issue"), (bot, "ok"), everyone=[bot, "someone-else", bot])
    assert ci.waiting([other], OWNER)


def test_pre_production_lets_edge_case_mediums_wait_and_go_live_clears_them():
    # Owner 2026-12-19: pre-production, edge-case security findings may be caught up after.
    c = _check()
    edge = dict(FINDING, outcome="catch-up", issue="#312", note="insider-only, unlikely race")
    rec = {"status": "done", "findings": [edge]}
    assert c.problems(rec, "pre-production") == []
    assert "in production every medium is fixed" in c.problems(rec, "production")[0]
    assert c.phase_problems("pre-production", "0.142.0\n", []) == []
    assert "go-live release" in c.phase_problems("pre-production", "1.0.0\n", [])[0]
    assert c.phase_problems("production", "1.0.0\n", []) == []
    assert "#40, #41" in c.phase_problems("production", "1.0.0\n", ["#40", "#41"])[0]
    assert c.phase_problems("whatever", "0.1.0", [])
    assert (ROOT / "regression/reviews/stand-in/PHASE").read_text().strip() in c.PHASES


def test_main_merges_go_live_on_every_pr_and_the_fixing_pr_is_not_held():
    # Round 3 on PR 289: SIR-009 (main merged in), SIR-012 and SIR-013.
    c = _check()
    rec = {"findings": [dict(FINDING, outcome="fixed")]}
    late = {"status": "ahead", "files": [{"filename": "votes/new.py"}]}
    assert c.after_review(late, rec, pr_files=["finance/views.py"]) == []
    assert c.after_review(late, rec, pr_files=["votes/new.py"])
    assert c.closes("Closes #12, fixes #3 and Resolves #4; see #9") == {"#12", "#3", "#4"}
    src = (ROOT / ".github" / "scripts" / "stand_in_check.py").read_text()
    assert src.index("gate = phase_problems") < src.index("if not needs_review(pr_files")


def test_the_brief_has_a_line_level_logic_pass(tmp_path, monkeypatch):
    # D-STAND-IN-LOGIC (owner 2026-12-19): a second reviewer hunts what CodeRabbit found after ours.
    m = _sir()
    for item in (
        "Re-check after the lock",
        "version or state the person SAW",
        "core/keep_config.py",
        "core/maskcopy",
        "accounts/middleware.py",
        "test_catalogue_guard.py",
        "rollback",
        "SIR-501",
    ):
        assert item in m.LOGIC_TASK, item
    monkeypatch.setattr(m, "OUT", tmp_path)
    monkeypatch.setattr(m, "record_path", lambda: tmp_path / "none.json")
    real = m._git

    def fake(*args):
        if args[:1] == ("status",):
            return ""
        if args[:1] == ("diff",):
            return "operations/volunteering.py\npayments/refund_receipts.py"
        return real(*args)

    monkeypatch.setattr(m, "_git", fake)
    m.main(["brief", "--base", "HEAD"])
    design, logic = (tmp_path / "brief.md").read_text(), (tmp_path / "brief-logic.md").read_text()
    assert "LINE-LEVEL LOGIC PASS" in logic and "LINE-LEVEL" not in design
    for text in (design, logic):
        assert "- operations/volunteering.py" in text and "{base}" not in text
    m.main(["brief", "--base", "HEAD", "--pass", "design"])
    assert not (tmp_path / "brief-logic.md").exists()


def test_a_diff_over_100_files_warns():
    m = _sir()
    assert m.too_big(100) == ""
    assert "CodeRabbit" in m.too_big(101) and "under 100" in m.too_big(127)


def test_only_a_fixed_finding_explains_a_later_change_and_a_capped_compare_asks_again():
    # Catch-up #295 EXP-004.
    c = _check()
    late = {"status": "ahead", "files": [{"filename": "finance/views.py"}]}
    for outcome in ("not-real", "catch-up", "open"):
        rec = {"findings": [dict(FINDING, outcome=outcome)]}
        assert c.after_review(late, rec) == [
            "finance/views.py changed after the review: review again (brief, record)"
        ], outcome
    rec = {"findings": [dict(FINDING, outcome="fixed")]}
    assert c.after_review(late, rec) == []
    capped = {"status": "ahead", "files": [{"filename": f"docs/{i}.md"} for i in range(300)]}
    assert "300 or more files" in c.after_review(capped, rec)[0]


@pytest.mark.parametrize(
    ("path", "code"),
    [
        ("templates/account/email/login_code_message.txt", True),
        ("community/guide_files/owners.txt", True),
        ("community/helper_art.json", True),
        ("static/css/site.css", True),
        ("regression/reviews/stand-in/claude-x.json", False),
        ("community/guide_files/pictures/manifest.json", False),
        ("docs/manual/owners.md", False),
    ],
)
def test_what_the_portal_reads_is_code(path, code):
    """Catch-up #316 EXP-003."""
    assert _check().needs_review([path], OWNER) is code
