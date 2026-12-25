"""The portal's scripts never lose what someone typed (catch-up 0.174), in a real browser
(Playwright, when the machine has it): js/forms_browser.js."""

from __future__ import annotations

import subprocess  # nosec B404 - runs node on the repository's own test script

import pytest

from governance.tests.test_live_poll_js import LIMIT, NODE, ROOT, _node_has_playwright


@pytest.mark.skipif(not _node_has_playwright(), reason="Playwright is not installed for node")
def test_autosave_lists_replaced_in_place_and_budget_lines_keep_what_was_typed():
    run = subprocess.run(  # noqa: S603  # nosec B603
        [NODE, str(ROOT / "core/tests/js/forms_browser.js")],
        capture_output=True,
        text=True,
        timeout=LIMIT,
        check=False,
        cwd=ROOT,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert run.stdout.strip() == "ok"
