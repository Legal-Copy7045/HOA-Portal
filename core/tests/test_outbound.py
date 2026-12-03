"""Outside calls name the portal, not Python (0.63.0: PostGrid's key worked
from curl and failed from the portal; bot protection turns away the default
"Python-urllib" User-Agent with 403)."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from core import outbound

ROOT = Path(__file__).resolve().parents[2]


def test_requests_carry_the_portals_user_agent():
    req = outbound.http_request("https://api.example.com/x", method="GET", headers={"A": "b"})
    assert req.get_header("User-agent") == outbound.USER_AGENT
    assert req.get_header("A") == "b"
    assert "python" not in outbound.USER_AGENT.lower()


def test_a_callers_own_user_agent_is_kept():
    req = outbound.http_request("https://api.example.com/x", headers={"User-Agent": "own"})
    assert req.get_header("User-agent") == "own"


def test_no_product_code_builds_a_bare_urllib_request():
    found = []
    for path in ROOT.rglob("*.py"):
        rel = path.relative_to(ROOT).as_posix()
        # .github/scripts run on GitHub's runners, not in the portal (0.65.0: the
        # outside watcher names itself "site-watcher" in its own requests).
        if rel.startswith(
            (".venv", "node_modules", "regression/", "docker/", "infra/", ".github/")
        ):
            continue
        if "/tests/" in rel or rel == "core/outbound.py":
            continue
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "Request"
                and ast.unparse(node.func.value) == "urllib.request"
            ):
                found.append(f"{rel}:{node.lineno}")
    assert not found, found


@pytest.mark.parametrize(
    "status,body,code",
    [
        (401, {"error": {"type": "unauthorized"}}, "auth"),
        (403, {"error": {"type": "forbidden"}}, "auth"),
        (403, None, "forbidden"),
    ],
)
def test_postgrid_tells_a_blocked_request_from_a_refused_key(
    settings, monkeypatch, status, body, code
):
    from comms import postgrid

    settings.POSTGRID_API_KEY = "test_sk_" + "a" * 24
    raw = json.dumps(body).encode() if body is not None else b"<html>blocked</html>"
    monkeypatch.setattr(postgrid, "transport", lambda *a, **k: (status, raw))
    with pytest.raises(postgrid.PostGridError) as exc:
        postgrid.check_key()
    assert exc.value.code == code


def test_github_scripts_name_themselves_in_every_request():
    """Scripts that run on GitHub's runners (the outside watcher, 0.65.0) cannot use
    core.outbound; each request they build still sets its own User-Agent."""
    unnamed = []
    for path in (ROOT / ".github").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "Request"
                and ast.unparse(node.func.value) == "urllib.request"
            ):
                headers = next((k.value for k in node.keywords if k.arg == "headers"), None)
                if not isinstance(headers, ast.Dict) or not any(
                    isinstance(k, ast.Constant) and k.value == "User-Agent" for k in headers.keys
                ):
                    unnamed.append(f"{path.relative_to(ROOT).as_posix()}:{node.lineno}")
    assert not unnamed, unnamed
