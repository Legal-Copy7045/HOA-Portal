"""0.90.0: the upload script in a real browser (regression/upload_progress_check.js).

A refused upload shows its error in place and a retry works (the swapped-in
form is handled again); app.js sets up the controls in the swapped-in content
(a gated button, a panel opener, a confirm, select-all), once each; a saved
upload navigates to the redirected page with its message. Runs where Node
and Playwright are installed (the Playwright image, the walkthrough machine);
skipped elsewhere, with the reason.
"""

from __future__ import annotations

import re
import shutil
import subprocess  # nosec B404 - a fixed node command on this checkout
from pathlib import Path

import pytest
from django.conf import settings

ROOT = Path(settings.BASE_DIR)
CHECK = ROOT / "regression" / "upload_progress_check.js"
SCRIPT = (ROOT / "static/js/upload-progress.js").read_text()


def _playwright() -> str | None:
    node = shutil.which("node")
    if not node:
        return None
    probe = subprocess.run(  # noqa: S603  # nosec B603
        [node, "-e", "require('playwright')"], cwd=ROOT, capture_output=True, check=False
    )
    return node if probe.returncode == 0 else None


def test_no_document_write_and_the_redirect_and_swap_are_there():
    assert not re.search(r"document\.(write|open|close)\s*\(", SCRIPT)
    assert "window.location.assign(xhr.responseURL)" in SCRIPT
    assert "new DOMParser()" in SCRIPT and 'getElementById("main")' in SCRIPT
    # The swapped-in content's upload forms are set up again (a retry works).
    assert "init(node)" in SCRIPT


def test_app_js_sets_up_swapped_in_content_once_per_element():
    app = (ROOT / "static/js/app.js").read_text()
    assert 'addEventListener("hoa:content-replaced"' in app
    assert "el[mark] = true" in app  # each element set up once
    # Every per-element initializer goes through the registry, none at load only.
    for selector in ("[data-max-choices]", "input[data-gate]", "[data-opens]", "[data-tick-sum]"):
        assert f'portalContent.each(root, "{selector}"' in app, selector


def test_a_failed_upload_shows_its_error_in_place_and_a_retry_works_in_a_browser():
    node = _playwright()
    if node is None:
        pytest.skip("Node with Playwright is not installed here")
    run = subprocess.run(  # noqa: S603  # nosec B603
        [node, str(CHECK)], cwd=ROOT, capture_output=True, text=True, timeout=180, check=False
    )
    assert run.returncode == 0 and run.stdout.strip().endswith("ok"), run.stdout + run.stderr
