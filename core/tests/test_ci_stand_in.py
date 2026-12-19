"""Stand-in review in Aikido's place (D-STAND-IN, owner 2026-12-19): regression/stand_in_review.py
posts a Claude reviewer's findings as inline conversations, and ci-result's "Review conversations
answered" step holds the merge while a stand-in (or CodeRabbit) conversation waits for us."""

import importlib.util
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
OWNER = "Legal-Copy7045"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _sir():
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
    "scenario": "An owner opens /finance/x/ for lot 7.",
    "recommendation": "Use scoping.lots_for(actor).",
    "verified": True,
}
PATCH = "@@ -10,3 +10,4 @@ def x():\n context\n-old\n+new\n+newer\n context2"


def _comment(cid, body, login=OWNER, reply_to=None, path="finance/views.py"):
    c = {
        "id": cid,
        "body": body,
        "user": {"login": login},
        "path": path,
        "created_at": f"2026-12-19T00:00:{cid:02d}Z",
    }
    if reply_to:
        c["in_reply_to_id"] = reply_to
    return c


def test_comments_sit_only_on_new_side_lines_of_the_diff():
    assert _sir().commentable(PATCH) == {10, 11, 12, 13}


def test_a_finding_keeps_its_fingerprint_when_its_line_moves():
    m = _sir()
    moved = dict(FINDING, line=40, title="  board page shows ANOTHER lot's balance ")
    assert m.fingerprint(FINDING) == m.fingerprint(moved)
    assert m.fingerprint(FINDING) != m.fingerprint(dict(FINDING, file="finance/other.py"))


def test_findings_are_anchored_on_their_line_else_their_file_else_the_first_file():
    m = _sir()
    files = [
        {"filename": "finance/views.py", "patch": PATCH},
        {"filename": "core/a.py", "patch": PATCH},
    ]
    out = m.plan(
        [
            FINDING,
            dict(FINDING, title="Second", line=99),
            dict(FINDING, title="Third", file="votes/x.py", line=3),
            dict(FINDING, title="Info only", severity="info"),
        ],
        files,
        [],
        "finance/views.py",
    )
    assert [("line" in c, c["path"]) for c in out] == [
        (True, "finance/views.py"),
        (False, "finance/views.py"),
        (False, "finance/views.py"),
    ]
    assert out[0]["line"] == 12 and out[0]["side"] == "RIGHT"
    assert out[1]["subject_type"] == "file" and "outside the changed lines" in out[1]["body"]
    assert "`votes/x.py:3`" in out[2]["body"]
    assert all(m.MARKER in c["body"] for c in out)


def test_a_finding_already_posted_is_never_posted_again():
    m = _sir()
    fp = m.fingerprint(FINDING)
    convos = m.threads([_comment(1, m.comment_body(FINDING, fp))], OWNER)
    files = [{"filename": "finance/views.py", "patch": PATCH}]
    assert m.plan([FINDING, dict(FINDING, line=13)], files, convos, "finance/views.py") == []


def test_a_critical_finding_keeps_the_way_in_out_of_the_public_comment():
    m = _sir()
    body = m.comment_body(dict(FINDING, severity="critical"), "a" * 12)
    assert "Critical" in body and "not scoped" not in body and "lot 7" not in body


def test_conversations_wait_until_answered_and_close_with_a_check_mark():
    m = _sir()
    fp = m.fingerprint(FINDING)
    first = _comment(1, m.comment_body(FINDING, fp))
    convos = m.threads([first], OWNER)
    assert len(m.waiting(convos)) == 1 and m.waiting(convos)[0]["severity"] == "medium"
    answered = m.threads([first, _comment(2, "Fixed in 1234567.", reply_to=1)], OWNER)
    assert not m.waiting(answered) and len(m.to_recheck(answered)) == 1
    redo = m.follow_ups(
        [{"fp": fp, "fixed": False, "note": "the export path is still open"}], answered, "abcdef1"
    )
    remains = _comment(3, redo[0]["body"], reply_to=1)
    assert redo[0]["root"] == 1
    assert len(m.waiting(m.threads([first, _comment(2, "x", reply_to=1), remains], OWNER))) == 1
    done = m.follow_ups([{"fp": fp, "fixed": True, "note": "scoped"}], answered, "abcdef1")
    closed = m.threads(
        [first, _comment(2, "x", reply_to=1), _comment(3, done[0]["body"], reply_to=1)], OWNER
    )
    assert not m.waiting(closed) and not m.to_recheck(closed)


def test_only_the_owner_account_speaks_for_the_stand_in():
    m = _sir()
    forged = _comment(1, m.comment_body(FINDING, m.fingerprint(FINDING)), login="someone-else")
    assert m.threads([forged], OWNER) == []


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


def test_the_merge_check_holds_for_unanswered_stand_in_conversations():
    ci = _ci()
    body = _sir().comment_body(FINDING, "b" * 12)
    assert [t["who"] for t in ci.waiting([_thread((OWNER, body), (OWNER, body))], OWNER)] == [
        "Stand-in"
    ]
    mark = "<!-- stand-in-review fp=bbbbbbbbbbbb sev=medium -->"
    remains = f"Partially fixed or not fixed at abc.\n\nThis issue remains because ...\n\n{mark}"
    assert ci.waiting([_thread((OWNER, body), (OWNER, remains))], OWNER)
    assert not ci.waiting([_thread((OWNER, body), (OWNER, "Fixed in 1234567."))], OWNER)
    closing = (
        "\u2705 Re-checked at abc: resolved.\n\n<!-- stand-in-review fp=bbbbbbbbbbbb sev=medium -->"
    )
    assert not ci.waiting([_thread((OWNER, body), (OWNER, closing))], OWNER)
    assert not ci.waiting([_thread((OWNER, body), (OWNER, body), resolved=True)], OWNER)
    # A marker from another account on this public repository holds nothing.
    assert not ci.waiting([_thread(("someone-else", body), ("someone-else", body))], OWNER)


def test_coderabbit_conversations_wait_only_until_someone_answers():
    ci = _ci()
    bot = "coderabbitai"
    assert [t["who"] for t in ci.waiting([_thread((bot, "Issue"), (bot, "Issue"))], OWNER)] == [
        "CodeRabbit"
    ]
    acked = _thread((bot, "Issue"), (bot, "Thanks, noted."), everyone=[bot, OWNER, bot])
    assert not ci.waiting([acked], OWNER)


def test_the_check_step_and_the_procedure_are_wired():
    ci = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())
    step = next(
        s
        for s in ci["jobs"]["ci-result"]["steps"]
        if s.get("name") == "Review conversations answered"
    )
    assert '"$REPO"' in step["run"]  # the owner comes from the repository name
    assert step["env"]["HEAD_SHA"] == "${{ github.event.pull_request.head.sha }}"
    rabbit = yaml.safe_load((ROOT / ".coderabbit.yaml").read_text())
    assert rabbit["reviews"]["auto_review"]["drafts"] is True
    assert ".*" in rabbit["reviews"]["auto_review"]["base_branches"]
    dev = (ROOT / "docs" / "claude" / "development.md").read_text()
    assert "Stand-in review" in dev and "stand_in_review.py" in dev


def _run(status, started="2026-12-19T05:00:00Z", app="coderabbitai", name="CodeRabbit"):
    return {"name": name, "app": {"slug": app}, "status": status, "started_at": started}


def test_a_running_coderabbit_review_holds_the_merge_until_done_or_30_minutes():
    from datetime import UTC, datetime

    ci = _ci()
    now = datetime(2026, 12, 19, 5, 10, tzinfo=UTC)
    assert ci.coderabbit_running([_run("in_progress")], now)[0] is True
    assert ci.coderabbit_running([_run("completed")], now)[0] is False
    assert ci.coderabbit_running([], now)[0] is False  # never asked for: nothing to wait for
    late = datetime(2026, 12, 19, 5, 31, tzinfo=UTC)
    held, note = ci.coderabbit_running([_run("in_progress")], late)
    assert held is False and "not waited for" in note
    # Another app's check named CodeRabbit is not CodeRabbit's.
    assert ci.coderabbit_running([_run("in_progress", app="someone")], now)[0] is False


def test_status_lists_coderabbit_conversations_nobody_answered():
    m = _sir()
    bot = "coderabbitai[bot]"
    alone = _comment(1, "Minor: x", login=bot)
    answered = [_comment(2, "Major: y", login=bot), _comment(3, "Fixed.", reply_to=2)]
    assert [c["id"] for c in m.coderabbit_open([alone, *answered])] == [1]
