"""The nightly walk's multi-person flows and dark-mode phone pass (D201, owner 2026-12-10):
regression/flows/ (lib.js, run.js, dark.js, scene.py, the *.flow.js flows), their place in the
walkthrough stage (run.py walk_flows) and in the report (nightly_report.py)."""

from __future__ import annotations

import base64
import json
import re
import shutil
import subprocess  # nosec B404 - node with fixed arguments
from pathlib import Path

import pytest
import yaml

from regression import nightly_report
from regression import run as run_py
from regression.flows import scene
from regression.tests.test_nightly_walkthrough import (  # noqa: F401 - the shared fixture
    WORKFLOW,
    _png,
    nightly_walk,
    walked,
)

ROOT = Path(__file__).resolve().parents[2]
FLOWS = ROOT / "regression" / "flows"
# The owner's list (2026-12-10): every one of these is walked each night.
ASKED = {
    "arc",
    "board_vote",
    "live_meeting",
    "owner_vote",
    "upload_retry",
    "home_transfer",
    "statements_mail",
    "records_request",
    "resale_cert",
    "reimbursement",
    "vendor_onboarding",
    "approval_rule",
    "inbox",
    "insurance_ai",
    # 0.98.0 (owner 2026-12-11, "yes" to the coverage audit): the features of 0.92 to 0.95, and
    # the board doing the manager's part when no manager serves.
    "statute",
    "base_calendar",
    "autopay",
    "lot_map",
    "no_manager",
}


def _flow_files() -> dict[str, dict]:
    found = {}
    for path in sorted(FLOWS.glob("*.flow.js")):
        text = path.read_text(encoding="utf-8")
        key = re.search(r"\bkey:\s*'([a-z_]+)'", text)
        order = re.search(r"\border:\s*(\d+)", text)
        found[path.name] = {
            "key": key and key.group(1),
            "order": order and int(order.group(1)),
            "text": text,
        }
    return found


# --- the flows -------------------------------------------------------------------------------


def test_every_flow_the_owner_asked_for_is_walked():
    keys = {f["key"] for f in _flow_files().values()}
    assert keys >= ASKED, sorted(ASKED - keys)


def test_each_flow_file_names_its_key_and_a_distinct_order():
    files = _flow_files()
    for name, flow in files.items():
        assert flow["key"] and name == f"{flow['key']}.flow.js", name
        assert flow["order"] is not None, name
    orders = [f["order"] for f in files.values()]
    assert len(orders) == len(set(orders))


def test_each_flow_has_several_people_and_asserts_what_someone_must_not_see():
    for name, flow in _flow_files().items():
        text = flow["text"]
        people = set(re.findall(r"\.as\('([a-z0-9_]+)'", text)) | set(
            re.findall(r"\.stranger\('([a-z0-9_]+)'", text)
        )
        assert len(people) >= 2, f"{name}: one person is not a multi-person flow"
        assert ".step(" in text, name
        assert re.search(r"\.(notSee|refused)\(", text), f"{name}: nothing anyone must NOT see"


def test_steps_go_through_the_pages_never_a_direct_request():
    """Real POSTs through the pages: no hand-made posts (a download is fetched with the person's
    own sign-in, GET only, since a browser saves it instead of opening a page)."""
    for name, flow in _flow_files().items():
        text = flow["text"]
        assert not re.search(r"\.request\.(post|put|patch|delete|fetch)\b", text), name
        assert "fetch(" not in text, name
        assert "sessionid" not in text, f"{name}: people sign in through the sign-in pages"


def test_scene_modules_belong_to_flows():
    keys = {f["key"] for f in _flow_files().values()}
    assert set(scene.flow_modules()) <= keys


def test_flows_are_fictional_and_us_english():
    for name, flow in _flow_files().items():
        text = flow["text"]
        assert "@" not in re.sub(r"@example\.com", "", text), (
            f"{name}: an email outside example.com"
        )
        for word in ("colour", "organisation", "cheque", "authorise", "licence"):
            assert word not in text.lower(), f"{name}: {word}"


# --- lib.js: the authenticator code and the person ----------------------------------------------


@pytest.fixture
def node():
    exe = shutil.which("node")
    if exe is None:
        pytest.skip("node is not installed")
    return exe


def _node(node, script: str) -> str:
    return subprocess.run(  # nosec B603
        [node, "-e", script], cwd=FLOWS, capture_output=True, text=True, check=True, timeout=60
    ).stdout.strip()


def test_the_authenticator_code_matches_rfc_6238(node):
    # RFC 6238 appendix B, SHA-1, 6 digits: T=59 s -> 287082; T=1111111109 -> 081804.
    # The appendix's shared key is the ASCII digits 1234567890 twice, given to TOTP in base32.
    key = base64.b32encode(
        bytes(range(0x31, 0x3A)) + b"0" + bytes(range(0x31, 0x3A)) + b"0"
    ).decode()
    out = _node(
        node,
        "const {totpAt}=require('./lib.js');"
        f"console.log(totpAt('{key}',1), totpAt('{key}',Math.floor(1111111109/30)))",
    )
    assert out == "287082 081804"


def test_the_report_never_gets_the_servers_address(node):
    out = _node(
        node,
        "const {scrub}=require('./lib.js');console.log(scrub('at http://127.0.0.1:8012/arc/ and http://localhost:9/x'))",
    )
    assert out == "at /arc/ and /x"


def test_lib_signs_in_through_the_pages_with_password_and_code():
    lib = (FLOWS / "lib.js").read_text(encoding="utf-8")
    assert "/accounts/login/" in lib and "input[name=code]" in lib
    assert "addCookies" not in lib.split("async function darkPass")[0]
    # A failed step is screenshotted at 1x (failures only), every person's page.
    assert "deviceScaleFactor: 1" in lib and "screenshots(n)" in lib


# --- run.py --------------------------------------------------------------------------------------


def test_the_walkthrough_stage_runs_the_flows_after_the_crawl_and_removes_the_sign_ins():
    source = Path(run_py.__file__).read_text(encoding="utf-8")
    stage = source.split("def stage_walkthrough")[1].split("\ndef ")[0]
    assert stage.index("walkthrough.js") < stage.index("walk_flows(")
    assert '(OUT / "flow-people.json").unlink(missing_ok=True)' in stage
    flows = source.split("def walk_flows")[1].split("\ndef ")[0]
    assert "people.unlink(missing_ok=True)" in flows


@pytest.mark.parametrize(
    "page, status",
    [
        ({"who": "owner", "key": "/", "nodes": 0}, "pass"),
        (
            {
                "who": "owner",
                "key": "/",
                "nodes": 2,
                "violations": [
                    {"nodes": [{"text": "Open", "ratio": 4.2, "fg": "#777", "bg": "#000"}]}
                ],
            },
            "warn",
        ),
        ({"who": "owner", "key": "/", "error": "TimeoutError"}, "warn"),
    ],
)
def test_dark_mode_contrast_is_a_warning_per_page(page, status):
    check, got, detail = run_py.dark_check(page)
    assert check == "dark phone: owner / color contrast" and got == status
    if page.get("nodes"):
        assert '"Open" 4.2:1 (#777 on #000)' in detail


@pytest.fixture
def walk_out(request):
    """The nightly walkthrough tests' fictional walk (test_nightly_walkthrough.walked)."""
    return request.getfixturevalue("walked")


# --- the report ----------------------------------------------------------------------------------


def _with_flows(out: Path, *, failed: bool = True) -> None:
    shot = _png(out / "walkthrough" / "flows" / "arc" / "step-03-arc1.png")
    flows = [
        {
            "key": "board_vote",
            "title": "A board vote with a recusal",
            "status": "pass",
            "seconds": 42,
            "failed_step": 0,
            "detail": "",
            "people": {"president": "Blake Hollyhock (demo)"},
            "steps": [
                {
                    "n": 1,
                    "who": "president",
                    "what": "opens the vote",
                    "status": "pass",
                    "detail": "",
                    "seconds": 2.1,
                }
            ],
            "shots": [],
        },
        {
            "key": "arc",
            "title": "ARC request to decision",
            "status": "fail" if failed else "pass",
            "seconds": 95,
            "failed_step": 3 if failed else 0,
            "detail": 'step 3 (arc1: votes): Oakley does not see "Approve" on http://127.0.0.1:8012/arc/{id}/'
            if failed
            else "",
            "people": {"owner": "Casey Cobblestone (demo)", "arc1": "Oakley Cobblestone (demo)"},
            "steps": [
                {
                    "n": 1,
                    "who": "owner",
                    "what": "files",
                    "status": "pass",
                    "detail": "",
                    "seconds": 3,
                },
                {
                    "n": 2,
                    "who": "manager",
                    "what": "accepts",
                    "status": "pass",
                    "detail": "",
                    "seconds": 3,
                },
                {
                    "n": 3,
                    "who": "arc1",
                    "what": "votes",
                    "status": "fail" if failed else "pass",
                    "detail": 'Oakley does not see "Approve"' if failed else "",
                    "seconds": 31,
                },
            ],
            "shots": [{"who": "arc1", "file": shot}] if failed else [],
        },
    ]
    dark = [
        {
            "who": "owner (arc)",
            "key": "/arc/{id}/",
            "path": "/arc/9/",
            "status": 200,
            "nodes": 0,
            "violations": [],
            "error": "",
        },
    ]
    (out / "walk-flows.json").write_text(json.dumps({"seconds": 137, "flows": flows, "dark": dark}))
    (out / "walk-dark.json").write_text(
        json.dumps(
            {
                "seconds": 60,
                "pages": [
                    {
                        "who": "owner",
                        "key": "/",
                        "path": "/",
                        "status": 200,
                        "nodes": 2,
                        "violations": [
                            {
                                "id": "color-contrast",
                                "count": 2,
                                "nodes": [
                                    {
                                        "text": "Open",
                                        "ratio": 4.25,
                                        "fg": "#697e97",
                                        "bg": "#0f1923",
                                    }
                                ],
                            }
                        ],
                        "error": "",
                    }
                ],
            }
        )
    )
    checks = json.loads((out / "walkthrough-checks.json").read_text())
    checks["results"] += [
        {
            "id": "",
            "check": "flow: ARC request to decision",
            "status": "fail" if failed else "pass",
            "detail": "",
        },
        {
            "id": "",
            "check": "dark phone: owner / color contrast",
            "status": "warn",
            "detail": "2 element(s)",
        },
    ]
    # Only the flows: the crawl's own failures are another test's business.
    checks["results"] = [
        c for c in checks["results"] if c["status"] != "fail" or c["check"].startswith("flow: ")
    ]
    (out / "walkthrough-checks.json").write_text(json.dumps(checks))


def _crawl_green(out: Path) -> None:
    inv = json.loads((out / "walkthrough.json").read_text())
    for role in inv["roles"].values():
        for width in role.values():
            for page in width["pages"]:
                page["status"] = 200
    (out / "walkthrough.json").write_text(json.dumps(inv))


def test_the_report_shows_each_flow_its_failed_step_and_shots(walk_out, tmp_path):
    _crawl_green(walk_out)
    _with_flows(walk_out)
    dest = tmp_path / "walkthrough-2026-12-10-0123456"
    data = nightly_report.build(walk_out, dest, commit="0123456789abcdef", ref="main")
    assert data["counts"]["flows"] == 2 and data["counts"]["flows_failed"] == 1
    assert data["counts"]["dark_pages"] == 2 and data["counts"]["dark_pages_with_violations"] == 1
    arc = next(f for f in data["flows"] if f["key"] == "arc")
    assert arc["failed_step"] == 3 and arc["shots"][0]["src"].startswith("shots/flows/arc/")
    assert "127.0.0.1" not in arc["detail"]
    html = (dest / "report.html").read_text()
    assert "Flows (1 of 2 passed)" in html and 'id="flow-arc"' in html
    assert "Dark mode on a phone (1 of 2 pages clear)" in html and "4.25:1" in html
    # The flow's checks are in their own sections, never "Other checks".
    assert not any(c["check"].startswith(("flow: ", "dark phone: ")) for c in data["other_checks"])
    assert any(f["anchor"] == "flow-arc" for f in data["summary"]["failing_checks"])
    assert nightly_walk.problems(dest) == []
    assert nightly_report.classify(dest) == "red"


def test_a_night_with_every_flow_passing_and_only_contrast_warnings_is_green(walk_out, tmp_path):
    _crawl_green(walk_out)
    _with_flows(walk_out, failed=False)
    dest = tmp_path / "walkthrough-2026-12-10-0123456"
    data = nightly_report.build(walk_out, dest, commit="0123456789abcdef", ref="main")
    assert data["counts"]["flows_failed"] == 0 and data["counts"]["failed"] == 0
    assert nightly_report.classify(dest) == "green"


def test_a_failed_flow_alone_makes_the_verdict_red(tmp_path, capsys):
    folder = tmp_path / "report"
    folder.mkdir()
    counts = {"checks": 1, "passed": 1, "failed": 0, "pages_errored": 0, "flows_failed": 1}
    (folder / "walkthrough.json").write_text(json.dumps({"counts": counts}))
    assert nightly_report.verdict(folder) == 1
    assert "1 flow(s) failed" in capsys.readouterr().out


def test_the_summary_lists_each_flow(walk_out, tmp_path, capsys):
    _with_flows(walk_out)
    summary = tmp_path / "summary.md"
    nightly_report.main(
        ["--out", str(walk_out), "--dest", str(tmp_path / "d"), "--summary", str(summary)]
    )
    text = summary.read_text()
    assert "Flows: 1 of 2 passed" in text
    assert "- Flow ARC request to decision: FAILED" in text


# --- the workflow and the artifact ---------------------------------------------------------------


def test_the_flows_sign_ins_never_reach_the_artifact(walk_out, tmp_path):
    dest = tmp_path / "d"
    nightly_report.build(walk_out, dest)
    (dest / "flow-people.json").write_text('{"people": {}}')
    assert nightly_walk.clean(dest) == ["flow-people.json"]
    clean_up = next(
        s
        for s in yaml.safe_load(WORKFLOW.read_text())["jobs"]["walkthrough"]["steps"]
        if s.get("name") == "Clean up"
    )
    assert "regression/out/flow-people.json" in clean_up["run"]
