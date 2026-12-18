"""D-FAB-CLEAR (owner 2026-12-18, two phone screenshots): the floating "Ask Acorn"
button covered the button next to Back on a Community setup step. It is now lifted
above a sticky bar of buttons, every page ends with room for it, and on a phone it
sits above the tab bar. The browser part runs regression/fab_check.js where Node and
Playwright are installed (like test_working_buttons_browser.py).
"""

from __future__ import annotations

import json
import shutil
import subprocess  # nosec B404 - a fixed node command on this checkout
from pathlib import Path

import pytest
from django.conf import settings

ROOT = Path(settings.BASE_DIR)
CSS = (ROOT / "static/css/site.css").read_text()
JS = (ROOT / "static/js/assistant.js").read_text()
CHECK = ROOT / "regression" / "fab_check.js"


def test_the_button_can_be_lifted_and_pages_end_with_room():
    assert "bottom: calc(24px + var(--fab-lift, 0px))" in CSS
    assert ".shell:has(> .assistant-fab) .content { padding-bottom: 6.5rem; }" in CSS
    assert ".shell:has(> .tabbar) > button.assistant-fab { bottom: calc(var(--tabbar-h)" in CSS


def test_the_script_watches_every_sticky_bar():
    assert 'var BARS = ".save-bar, .setup-actions, [data-sticky-bottom]";' in JS
    for hook in ('addEventListener("scroll", soon', '"htmx:afterSettle", soon', "ResizeObserver"):
        assert hook in JS
    assert 'setProperty("--fab-lift", need + "px")' in JS


def _playwright() -> str | None:
    node = shutil.which("node")
    if not node:
        return None
    probe = subprocess.run(  # noqa: S603  # nosec B603
        [node, "-e", "require('playwright')"],
        cwd=CHECK.parent,
        capture_output=True,
        text=True,
        check=False,
    )
    return node if probe.returncode == 0 else None


def test_no_button_under_ask_acorn_on_a_phone_or_desktop():
    node = _playwright()
    if node is None:
        pytest.skip("Node with Playwright is not installed here")
    found = subprocess.run(  # noqa: S603  # nosec B603
        [node, str(CHECK)],
        cwd=CHECK.parent,
        capture_output=True,
        text=True,
        check=False,
        timeout=180,
    )
    assert found.returncode == 0, found.stderr
    assert json.loads(found.stdout.strip().splitlines()[-1]) == {"covered": []}
