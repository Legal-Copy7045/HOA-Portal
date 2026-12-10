"""Progress in the walkthrough stage (0.89.0): short lines while it runs, nothing private in them."""

import json
import sys
from pathlib import Path

import pytest

from regression import run, walk_progress

HERE = Path(__file__).resolve().parents[1]
PREFIX = walk_progress.PREFIX


def raw(**fields):
    return PREFIX + json.dumps(fields)


def test_the_three_events_read_like_the_example():
    assert walk_progress.format_progress(raw(event="start", role="board", n=3, of=11, s=5)) == (
        "[role 3/11 board] started, 00:05 elapsed"
    )
    assert walk_progress.format_progress(
        raw(event="page", role="board", n=3, of=11, s=754, page=40, pages=160)
    ) == ("[role 3/11 board] page 40/160, 12:34 elapsed")
    assert walk_progress.format_progress(
        raw(event="done", role="owner", n=1, of=11, s=3723, page=88, pages=88)
    ) == ("[role 1/11 owner] done, 88 pages, 1:02:03 elapsed")


HOSTILE = [
    "sessionid=abc123def456",
    "Cookie: sessionid=abc; csrftoken=zzz",
    "https://portal.example.org/owner/?token=secret&code=123456",
    "http://127.0.0.1:8000/ops/status/keys/?next=/x",
    "person@example.org",
    "password=hunter2",
    "board; rm -rf /",
    "board\nsecret line",
    "BOARD",
    "../../etc/passwd",
    "a" * 200,
]


@pytest.mark.parametrize("bad", HOSTILE)
def test_a_hostile_role_name_is_dropped(bad):
    for event in walk_progress.EVENTS:
        line = raw(event=event, role=bad, n=1, of=2, s=1, page=1, pages=2)
        assert walk_progress.format_progress(line) is None


@pytest.mark.parametrize("bad", HOSTILE)
def test_extra_fields_never_reach_the_console(bad):
    line = raw(
        event="page",
        role="board",
        n=1,
        of=2,
        s=1,
        page=1,
        pages=2,
        url=bad,
        path=bad,
        cookie=bad,
        email=bad,
        host=bad,
        detail=bad,
    )
    shown = walk_progress.format_progress(line)
    # An oversized line is dropped whole; any other is rebuilt from its checked parts only.
    assert shown in (None, "[role 1/2 board] page 1/2, 00:01 elapsed")
    if shown is None:
        assert len(line) > walk_progress.MAX_LINE
        return
    for part in ("secret", "example", "127.0.0.1", "@", "=", "?", "/ops", "hunter2", "abc"):
        assert part not in shown


@pytest.mark.parametrize(
    "fields",
    [
        {"event": "page", "role": "board", "n": "3", "of": 11, "s": 1, "page": 1, "pages": 2},
        {"event": "page", "role": "board", "n": 3, "of": 11, "s": "12", "page": 1, "pages": 2},
        {"event": "page", "role": "board", "n": True, "of": 11, "s": 1, "page": 1, "pages": 2},
        {"event": "page", "role": "board", "n": 12, "of": 11, "s": 1, "page": 1, "pages": 2},
        {"event": "page", "role": "board", "n": 1, "of": 2, "s": -1, "page": 1, "pages": 2},
        {"event": "page", "role": "board", "n": 1, "of": 2, "s": 1, "page": 5, "pages": 2},
        {"event": "page", "role": "board", "n": 1, "of": 2, "s": 1, "page": "x=1", "pages": 2},
        {"event": "page", "role": "board", "n": 1, "of": 2, "s": 1.5, "page": 1, "pages": 2},
        {"event": "end", "role": "board", "n": 1, "of": 2, "s": 1},
        {"event": ["page"], "role": "board", "n": 1, "of": 2, "s": 1},
    ],
)
def test_bad_numbers_and_events_are_dropped(fields):
    assert walk_progress.format_progress(raw(**fields)) is None


@pytest.mark.parametrize(
    "line",
    [
        "",
        "plain output sessionid=abc",
        PREFIX + "not json",
        PREFIX + "[1, 2]",
        PREFIX + '"board"',
        " " + raw(event="start", role="board", n=1, of=2, s=1),
        raw(event="start", role="board", n=1, of=2, s=1) + "x" * 700,
        None,
        42,
    ],
)
def test_lines_that_are_not_progress_are_dropped(line):
    assert walk_progress.format_progress(line) is None


def test_the_console_only_ever_shows_a_fixed_shape():
    import re

    shape = re.compile(
        r"\[role \d+/\d+ [a-z][a-z0-9_]*\] (started|page \d+/\d+|done, \d+ pages), [\d:]+ elapsed"
    )
    for bad in HOSTILE:
        line = raw(event="page", role="board", n=1, of=2, s=1, page=1, pages=2, extra=bad)
        assert shape.fullmatch(walk_progress.format_progress(line))


def test_the_clock():
    assert walk_progress.clock(0) == "00:00"
    assert walk_progress.clock(754) == "12:34"
    assert walk_progress.clock(3600) == "1:00:00"


def test_run_streaming_hands_over_lines_as_they_arrive_and_logs_everything(tmp_path, monkeypatch):
    monkeypatch.setattr(run, "LOGS", tmp_path)
    seen = []
    script = "import sys; print('out one'); sys.stderr.write('err two\\n'); print('out three')"
    code, text = run.run_streaming([sys.executable, "-c", script], log="x.log", on_line=seen.append)
    assert code == 0
    assert [s for s in seen if s] == ["out one", "err two", "out three"] or set(seen) == {
        "out one",
        "err two",
        "out three",
    }
    assert (tmp_path / "x.log").read_text() == text
    assert "err two" in text


def test_run_streaming_reports_a_timeout_and_a_missing_program(tmp_path, monkeypatch):
    monkeypatch.setattr(run, "LOGS", tmp_path)
    code, text = run.run_streaming(
        [sys.executable, "-c", "import time; time.sleep(30)"], log="t.log", timeout=1
    )
    assert code == 124 and "timed out" in text
    code, text = run.run_streaming(["/no/such/program"], log="m.log")
    assert code == 127 and "not installed" in text


def test_the_walkthrough_script_and_the_stage_use_it():
    js = (HERE / "walkthrough.js").read_text(encoding="utf-8")
    assert "WALK-PROGRESS" in js and PREFIX.strip() in js
    for event in walk_progress.EVENTS:
        assert f"progress('{event}'" in js
    stage = (HERE / "run.py").read_text(encoding="utf-8")
    assert "run_streaming(" in stage and "format_progress" in stage
    assert "walkthrough stage took" in stage
    # The walk's whole log is still written for the report.
    assert 'log="walk-crawl.log"' in stage


def test_the_nightly_report_header_shows_the_time_taken():
    source = (HERE / "nightly_report.py").read_text(encoding="utf-8")
    assert "Took <b>" in source and "the walk itself" in source


def _node(expr):
    import shutil
    import subprocess  # nosec B404 - fixed command list

    if shutil.which("node") is None:
        pytest.skip("node not installed")
    out = subprocess.run(  # nosec B603 B607 - fixed command list
        ["node", "-e", f"const r=require('./walk_rules.js');console.log(JSON.stringify({expr}))"],
        cwd=HERE,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(out.stdout)


def test_any_page_may_land_on_the_fresh_check_prompt():
    assert _node("r.isReauthLanding('/accounts/2fa/reauthenticate/?next=/mail-hold/')") is True
    assert _node("r.isReauthLanding('/accounts/2fa/reauthenticate/webauthn/')") is True
    assert _node("r.isReauthLanding('/mail-hold/')") is False
    assert _node("r.isReauthLanding('')") is False
    assert _node("r.isReauthLanding(undefined)") is False


def test_a_download_is_a_pass_when_it_is_the_expected_file_type():
    assert _node("r.isDownloadError('page.goto: Download is starting\\nCall log')") is True
    assert _node("r.isDownloadError('net::ERR_CONNECTION_REFUSED')") is False
    for ok in ("application/pdf", "application/pdf; charset=binary", "application/zip", "text/csv"):
        assert _node(f"r.isDownloadOk(200, '{ok}')") is True, ok
    for bad in ("text/html", "text/html; charset=utf-8", "", "application/xhtml+xml"):
        assert _node(f"r.isDownloadOk(200, '{bad}')") is False, bad
    assert _node("r.isDownloadOk(404, 'application/pdf')") is False
    assert _node("r.isDownloadOk(0, '')") is False


def test_the_walk_uses_both_rules():
    js = (HERE / "walkthrough.js").read_text(encoding="utf-8")
    assert "isReauthLanding(d.final)" in js and "asks for a fresh check" in js
    assert "isDownloadError(e)" in js and "isDownloadOk(d.status" in js


def test_expected_pages_must_ask_and_a_surprise_landing_is_a_warning():
    js = (HERE / "walkthrough.js").read_text(encoding="utf-8")
    assert "const REAUTH_EXPECTED = [" in js
    # A page on the list that opens without asking is a failure; off the list, a warning.
    assert "should ask for a fresh check but opened without one" in js
    assert "asked for a fresh check unexpectedly" in js and "status: 'warn'" in js
    assert "&& !reauth;" in js


def test_errors_are_recorded_by_name_never_by_text():
    js = (HERE / "walkthrough.js").read_text(encoding="utf-8")
    assert "const errName = (e) =>" in js
    # Only the page's own error event (the app's text, not a host or path) keeps its message.
    kept = [ln for ln in js.splitlines() if "String(e)" in ln or "String(err)" in ln]
    assert all("pageerror" in ln or ln.lstrip().startswith("//") for ln in kept), kept
    assert "type = errName(err)" in js and "errors.push(errName(e))" in js
