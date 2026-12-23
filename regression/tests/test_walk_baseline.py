"""The walk's stored baseline (0.98.0, regression/walk_baseline.py): what a save keeps, what a
comparison reports, and the walkthrough stage's warning check."""

from __future__ import annotations

import datetime
import json
import re
from pathlib import Path

import pytest

from comms import paper_statements, papermail, service_send
from comms.tests.test_print_mail import w  # noqa: F401  (fixture)
from community import services as community
from community.tests.factories import make_member
from core.policy import SYSTEM
from governance import opcal
from regression import run, walk_baseline
from regression import run as run_py
from regression.flows import scene_base_calendar, scene_statements_mail


def _results(*rows):
    return [
        {"id": f"WALK-{n:04d}", "check": c, "status": s, "detail": d}
        for n, (c, s, d) in enumerate(rows, 1)
    ]


def _write(tmp_path, rows):
    path = tmp_path / "walkthrough-checks.json"
    path.write_text(json.dumps({"stage": "walkthrough", "results": rows}), encoding="utf-8")
    return path


def test_a_save_keeps_counts_and_only_what_did_not_pass_without_details(tmp_path):
    rows = _results(
        ("flow: Lot map", "pass", ""),
        ("dark phone: owner /directory/ color contrast", "warn", "Page text for a person"),
        ("flow: Autopay", "fail", "step 2 (owner2): page text"),
        ("old check", "skip", walk_baseline.NOT_RUN),
        ("baseline: no new failures", "skip", "no stored baseline"),
    )
    baseline = tmp_path / "walk.json"
    data = walk_baseline.save(_write(tmp_path, rows), baseline)
    assert sorted(data["counts"].items()) == [("fail", 1), ("pass", 1), ("warn", 1)]
    assert [r["check"] for r in data["not_passing"]] == [
        "dark phone: owner /directory/ color contrast",
        "flow: Autopay",
    ]
    stored = baseline.read_text(encoding="utf-8")
    assert "page text" not in stored.lower() and "detail" not in stored
    assert json.loads(stored)["version"]


def test_compare_names_new_and_fixed_checks_only_among_those_run(tmp_path):
    baseline = tmp_path / "walk.json"
    walk_baseline.save(
        _write(tmp_path, _results(("a", "fail", ""), ("b", "pass", ""), ("c", "warn", ""))),
        baseline,
    )
    now = _results(("a", "pass", ""), ("b", "fail", ""))  # "c" not walked this time
    diff = walk_baseline.compare_results(now, baseline)
    assert diff["new"] == ["b"] and diff["fixed"] == ["a"]


def test_a_stored_warning_that_now_fails_is_new(tmp_path):
    """0.98.0 review BUG-004: a check that got worse counts as new; one that stayed
    a warning, or got better, does not."""
    baseline = tmp_path / "walk.json"
    walk_baseline.save(
        _write(tmp_path, _results(("c", "warn", ""), ("d", "warn", ""), ("e", "fail", ""))),
        baseline,
    )
    now = _results(("c", "fail", ""), ("d", "warn", ""), ("e", "warn", ""))
    diff = walk_baseline.compare_results(now, baseline)
    assert diff["new"] == ["c"] and diff["fixed"] == []


def test_no_baseline_means_no_comparison(tmp_path):
    assert walk_baseline.compare_results(_results(("a", "fail", "")), tmp_path / "none") == {}


def test_the_stage_warns_never_fails_on_new_failures(tmp_path, monkeypatch):
    baseline = tmp_path / "walk.json"
    walk_baseline.save(_write(tmp_path, _results(("a", "pass", ""))), baseline)
    monkeypatch.setattr(run.walk_baseline, "BASELINE", baseline)  # run.py imports it bare
    st = run.Stage.__new__(run.Stage)
    st.results = _results(("a", "fail", ""))
    added = []
    st.add = lambda check, status, detail="", evidence="": added.append((check, status))
    run.baseline_check(st)
    assert added == [("baseline: no new failures", "warn")]


def test_the_gate_stops_on_new_failures_and_lists_low_findings(tmp_path):
    """D-WALK-LOWS (owner 2026-12-16): a check about how a page looks never stops the release,
    old or new; it is listed for the next one. Any other check stops it when it passed in the
    baseline and fails now."""
    before = _results(
        ("desktop: board /arc/ buttons keep a gap above the next section", "fail", ""),
        ("flow: Autopay", "fail", ""),
        ("flow: Lot map", "pass", ""),
    )
    baseline = tmp_path / "walk.json"
    walk_baseline.save(_write(tmp_path, before), baseline)
    now = _results(
        ("desktop: board /arc/ buttons keep a gap above the next section", "fail", ""),
        ("phone: owner /account/ every icon draws", "fail", ""),
        (
            "phone: board /finance/accounting/chart/ no text is cut off inside a narrow box",
            "fail",
            "",
        ),
        ("phone: owner /account/ has no console or CSP errors", "fail", ""),
        ("flow: Autopay", "fail", ""),
        ("flow: Lot map", "fail", ""),
        ("flow layout: Lot map", "fail", ""),
        ("flow: Statute", "pass", ""),
    )
    path = _write(tmp_path, now)
    assert sorted(walk_baseline.gate(path, baseline, scoped=False)) == [
        "new: flow: Lot map",
        "new: phone: owner /account/ has no console or CSP errors",
    ]
    assert walk_baseline.lows(path, baseline) == [
        "flow layout: Lot map",
        "phone: board /finance/accounting/chart/ no text is cut off inside a narrow box",
        "phone: owner /account/ every icon draws",
    ]


def test_every_layout_rule_is_a_low_finding_and_what_pages_do_is_not():
    """D-WALK-LOWS: every rule in regression/layout_rules.js RULE_CHECKS is low, so a new rule
    cannot stop a release by being left off the list; errors, downloads, access and flows stop."""
    source = (Path(run.__file__).parent / "layout_rules.js").read_text(encoding="utf-8")
    block = source[
        source.index("const RULE_CHECKS") : source.index("];", source.index("const RULE_CHECKS"))
    ]
    words = re.findall(r"\['\w+', '([^']+)'\]", block)
    assert len(words) >= 16
    for word in words:
        assert walk_baseline.low(f"board phone: /arc/ {word}"), word
    for check in (
        "board desktop: /arc/ has no console or CSP errors",
        "owner desktop: Homeowner Mode shows no board section",
        "board: statement downloads a file (HTTP 200, application/pdf)",
        "owner phone: the menu opens from the Menu button",
        "flow: Live meeting",
        "flows: live_meeting ran",
        'owner task "pay" is reached in at most 3 clicks',
        "guide pictures: the capture ran",
    ):
        assert not walk_baseline.low(check), check


def test_a_new_layout_rule_is_low_without_being_listed_anywhere():
    """Catch-up #336: a rule added to RULE_CHECKS is low from that moment (0.146's
    "overdraw" rule failed release CI by being left off a hand-kept list)."""
    source = (Path(run.__file__).parent / "layout_rules.js").read_text(encoding="utf-8")
    added = source.replace(
        "const RULE_CHECKS = [",
        "const RULE_CHECKS = [\n  ['brandnew', 'every made-up box is tidy'],",
    )
    words = walk_baseline.rule_words(added)
    assert "every made-up box is tidy" in words
    assert set(walk_baseline.rule_words()) < set(words)
    assert not any(word in walk_baseline.LOW_WORDS for word in walk_baseline.rule_words())
    assert walk_baseline.rule_words("no rules here") == ()


def test_a_flow_that_passed_when_retried_is_listed_never_a_stop(tmp_path):
    rows = _results(
        ("flow: Live meeting", "pass", ""),
        ("flow retried: Live meeting", "warn", "first try: step 10 timed out"),
    )
    baseline = tmp_path / "walk.json"
    walk_baseline.save(_write(tmp_path, _results(("flow: Live meeting", "pass", ""))), baseline)
    path = _write(tmp_path, rows)
    assert walk_baseline.gate(path, baseline, scoped=False) == []
    assert walk_baseline.flaky(path) == ["flow retried: Live meeting"]


def test_the_notice_names_the_low_findings_only_on_github(monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    walk_baseline.notice(["a"])
    assert capsys.readouterr().out == ""
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    walk_baseline.notice(["phone: /x/ 100% wide", "b\nc"])
    out = capsys.readouterr().out
    assert out.startswith("::notice title=Low findings for the next release (2)::")
    assert "100%25 wide%0Ab c" in out and out.count("\n") == 1


def _flows(tmp_path, name, flows, dark=()):
    path = tmp_path / name
    flows = [{"seconds": 5, "steps": [], **f} for f in flows]
    path.write_text(json.dumps({"flows": flows, "dark": list(dark)}), encoding="utf-8")
    return path


def test_failed_and_missing_flows_are_retried_unless_too_many_failed(tmp_path):
    out = _flows(
        tmp_path,
        "f.json",
        [
            {"key": "arc", "status": "pass"},
            {"key": "live_meeting", "status": "fail"},
        ],
    )
    assert run.flows_to_retry(out, ["arc", "live_meeting", "resale_cert"]) == [
        "live_meeting",
        "resale_cert",
    ]
    many = _flows(tmp_path, "m.json", [{"key": k, "status": "fail"} for k in "abcd"])
    assert run.flows_to_retry(many, list("abcd")) == []
    assert run.flows_to_retry(tmp_path / "none.json", ["arc"]) == []


def test_a_retry_that_passes_replaces_the_failure_and_is_marked(tmp_path):
    out = _flows(
        tmp_path,
        "f.json",
        [
            {"key": "arc", "title": "ARC", "status": "pass"},
            {"key": "live", "title": "Live", "status": "fail", "detail": "step 10 timed out"},
            {"key": "vote", "title": "Vote", "status": "fail", "detail": "step 4 no form"},
        ],
        dark=[{"who": "a"}],
    )
    again = _flows(
        tmp_path,
        "r.json",
        [
            {"key": "live", "title": "Live", "status": "pass", "detail": ""},
            {"key": "vote", "title": "Vote", "status": "fail", "detail": "step 4 no form"},
            {"key": "resale", "title": "Resale", "status": "pass", "detail": ""},
        ],
        dark=[{"who": "b"}],
    )
    run.merge_retry(out, again)
    data = json.loads(out.read_text(encoding="utf-8"))
    by = {f["key"]: f for f in data["flows"]}
    assert by["live"]["status"] == "pass" and by["live"]["retried"] == "step 10 timed out"
    assert by["vote"]["status"] == "fail" and by["vote"]["retried"] == "step 4 no form"
    assert by["resale"]["retried"] == "planned but no result"
    assert "retried" not in by["arc"] and len(data["dark"]) == 2

    st = run.Stage.__new__(run.Stage)
    added = []
    st.add = lambda check, status, detail="", evidence="": added.append((check, status, detail))
    run._flow_results(st, out)
    got = {c: (s, d) for c, s, d in added}
    assert got["flow retried: Live"] == ("warn", "first try: step 10 timed out")
    assert (
        got["flow: Vote"][0] == "fail" and "failed again when retried alone" in got["flow: Vote"][1]
    )
    assert "flow retried: Vote" not in got


def test_the_gate_is_clear_on_a_clean_walk(tmp_path):
    rows = _results(
        ("flow: Lot map", "pass", ""), ("desktop: owner / every icon draws", "pass", "")
    )
    baseline = tmp_path / "walk.json"
    walk_baseline.save(_write(tmp_path, rows), baseline)
    assert walk_baseline.gate(_write(tmp_path, rows), baseline, scoped=False) == []


def test_the_gate_stops_when_a_planned_flow_never_reported(tmp_path):
    """0.110 review BUG-001: a crashed flow lane must not let the walk pass."""
    rows = _results(("flow: Lot map", "pass", ""), ("flows: owner_vote ran", "fail", "no result"))
    baseline = tmp_path / "walk.json"
    walk_baseline.save(_write(tmp_path, rows), baseline)
    assert walk_baseline.gate(_write(tmp_path, rows), baseline, scoped=False) == [
        "missing: flows: owner_vote ran"
    ]


def test_a_flow_that_failed_from_timing_never_stops_the_release(tmp_path):
    """D-TIMING (owner 2026-12-19): a flow that timed out or whose page navigation was
    interrupted is listed and recorded, not a stop; what a flow finds wrong still stops."""
    baseline = tmp_path / "walk.json"
    walk_baseline.save(
        _write(tmp_path, _results(("flow: Statements", "pass", ""), ("flow: ARC", "pass", ""))),
        baseline,
    )
    logs = tmp_path / "logs"
    logs.mkdir()
    rows = _results(
        (
            "flow: Statements",
            "fail",
            "step 6 (treasurer: sees every letter): opening /paper-mail/{id}/: Error "
            "(page.goto: Navigation to x is interrupted by another navigation to y)",
        ),
        (
            "flow: ARC",
            "fail",
            "step 3 (owner: sends): TimeoutError: locator.click: Timeout 30000ms exceeded",
        ),
        (
            "flow: Vote",
            "fail",
            'step 4 (owner: votes): owner does not see "Thank you" on /votes/{id}/',
        ),
        ("flow: Autopay", "fail", 'step 2 (owner: opens): pressing "Save": HTTP 500 timed out'),
        (
            "flow: Lot map",
            "fail",
            "step 5 (x): a (failed at a different step when retried alone: step 2)",
        ),
    )
    path = _write(tmp_path, rows)
    assert walk_baseline.timings(path, logs) == ["flow: ARC", "flow: Lot map", "flow: Statements"]
    assert walk_baseline.gate(path, baseline, scoped=False, logs=logs) == [
        "new: flow: Autopay",
        "new: flow: Vote",
    ]
    # A request error anywhere in the walk's server logs: nothing counts as timing.
    (logs / "walk-flows-server-server.log").write_text(
        '{"level": "ERROR", "logger": "django.request", "message": "Internal Server Error"}\n',
        encoding="utf-8",
    )
    assert walk_baseline.server_errors(logs) == 1
    assert walk_baseline.timings(path, logs) == []
    assert len(walk_baseline.gate(path, baseline, scoped=False, logs=logs)) == 5


def test_a_retry_that_fails_at_another_step_is_timing_unless_the_scene_cannot_repeat(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(run, "NOT_REPEATABLE", frozenset({"base_calendar"}))
    out = _flows(
        tmp_path,
        "f.json",
        [
            {
                "key": "live",
                "title": "Live",
                "status": "fail",
                "failed_step": 6,
                "detail": "step 6 x",
            },
            {
                "key": "base_calendar",
                "title": "Calendar",
                "status": "fail",
                "failed_step": 4,
                "detail": "step 4 x",
            },
            {
                "key": "vote",
                "title": "Vote",
                "status": "fail",
                "failed_step": 3,
                "detail": "step 3 x",
            },
        ],
    )
    again = _flows(
        tmp_path,
        "r.json",
        [
            {
                "key": "live",
                "title": "Live",
                "status": "fail",
                "failed_step": 2,
                "detail": "step 2 y",
            },
            {
                "key": "base_calendar",
                "title": "Calendar",
                "status": "fail",
                "failed_step": 1,
                "detail": "step 1 y",
            },
            {
                "key": "vote",
                "title": "Vote",
                "status": "fail",
                "failed_step": 3,
                "detail": "step 3 x",
            },
        ],
    )
    run.merge_retry(out, again)
    st = run.Stage.__new__(run.Stage)
    added = []
    st.add = lambda check, status, detail="", evidence="": added.append((check, status, detail))
    run._flow_results(st, out)
    got = {c: d for c, s, d in added if c.startswith("flow: ")}
    assert "different step when retried alone: step 2" in got["flow: Live"]
    assert "failed again when retried alone" in got["flow: Calendar"]
    assert "failed again when retried alone" in got["flow: Vote"]
    assert walk_baseline.timing(
        {"check": "flow: Live", "status": "fail", "detail": got["flow: Live"]}
    )
    assert not walk_baseline.timing(
        {"check": "flow: Vote", "status": "fail", "detail": got["flow: Vote"]}
    )


def test_the_timing_warning_names_flows_only_on_github(monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    walk_baseline.timing_warning(["Live"])
    assert capsys.readouterr().out == ""
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    walk_baseline.timing_warning(["Live", "ARC"])
    assert capsys.readouterr().out == (
        "::warning title=Timing failure (not blocking) (2)::flow: Live%0Aflow: ARC\n"
    )


# --- The flow scenes a retry sets up again (catch-up #260; moved here from
# test_flow_scenes_repeat.py to keep release 0.145 under 100 files) ---------------------------
# The walk retries a failed flow once on the same data (D-WALK-LOWS); the statements_mail and
# base_calendar scenes can be set again after an earlier try, so their retry is judged like
# every other flow's (D-TIMING). Fictional data only.

FIXED_DAY = datetime.date(2026, 10, 5)


@pytest.mark.django_db
def test_no_flow_is_left_that_a_retry_cannot_set_up_again(fixed_day):
    assert not run_py.NOT_REPEATABLE


@pytest.mark.django_db
def test_the_base_calendar_scene_picks_lines_not_confirmed_by_an_earlier_try(fixed_day):
    community.set_rule(
        key="opcal.board_meetings", value="monthly", citation="Bylaws §3.6", actor=SYSTEM
    )
    board = make_member(board=True)
    seen = set()
    for _try in range(3):
        facts = scene_base_calendar.setup(None)
        plan = {ln.key: ln for ln in opcal.plan(facts["year"]).lines}
        for key in (facts["meeting_key"], facts["publication_key"]):
            assert plan[key].selectable, key
            assert (facts["year"], key) not in seen
            seen.add((facts["year"], key))
        assert plan[facts["meeting_key"]].status == "new"
        opcal.confirm(
            facts["year"],
            [facts["meeting_key"], facts["publication_key"]],
            actor=board,
            location="Community room (fictional)",
        )


@pytest.mark.django_db
def test_the_base_calendar_scene_says_so_when_nothing_is_left(fixed_day, monkeypatch):
    monkeypatch.setattr(scene_base_calendar, "_lines", lambda plan: None)
    with pytest.raises(RuntimeError, match="no fiscal year"):
        scene_base_calendar.setup(None)


@pytest.mark.django_db
def test_the_statements_scene_finishes_a_send_an_earlier_try_left_waiting(
    fixed_day,
    w,  # noqa: F811
    monkeypatch,
):
    mailing = papermail.create_mailing(
        actor=w["board"],
        defaults=papermail.source_defaults(),
        subject="Statements (fictional)",
        body="Your statement.",
        everyone=True,
        lot_id=None,
    )
    service_send.queue(mailing, actor=w["board"], category=w["postage"])
    assert service_send.pending(mailing) is not None
    monkeypatch.setattr(paper_statements, "batch_for", lambda key: mailing)
    scene_statements_mail._finish_earlier_try()
    # Sent in test mode by the faked worker: closed as not sent, so the month is free again.
    assert service_send.pending(mailing) is None
    assert papermail.closing_event(mailing).kind == "discarded"


@pytest.mark.django_db
def test_the_statements_scene_leaves_a_batch_without_a_waiting_send(fixed_day, w, monkeypatch):  # noqa: F811
    mailing = papermail.create_mailing(
        actor=w["board"],
        defaults=papermail.source_defaults(),
        subject="Statements (fictional)",
        body="Your statement.",
        everyone=True,
        lot_id=None,
    )
    monkeypatch.setattr(paper_statements, "batch_for", lambda key: mailing)
    scene_statements_mail._finish_earlier_try()
    assert papermail.closing_event(mailing) is None
