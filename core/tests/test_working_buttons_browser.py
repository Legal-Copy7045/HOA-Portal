"""D-WORKING (owner 2026-12-17): every form that sends shows that it is working.

"Slow should be considered anything that would make the user think they
didn't do something - we might want to grey out buttons and disable repeat
clicks." static/js/app.js greys out a sending form's buttons, shows a spinner
(and the data-busy text) on the pressed one, ignores a second press or Enter,
and adds a "still working" note after a few seconds. The browser part runs
regression/working_check.js where Node and Playwright are installed.
"""

from __future__ import annotations

import re
import shutil
import subprocess  # nosec B404 - a fixed node command on this checkout
from pathlib import Path

import pytest
from django.conf import settings

ROOT = Path(settings.BASE_DIR)
CHECK = ROOT / "regression" / "working_check.js"
APP = (ROOT / "static/js/app.js").read_text()
CSS = (ROOT / "static/css/site.css").read_text()
TEMPLATES = ROOT / "templates"
FORM = re.compile(r"<form\b[^>]*>.*?</form>", re.S)


def _playwright() -> str | None:
    node = shutil.which("node")
    if not node:
        return None
    probe = subprocess.run(  # noqa: S603  # nosec B603
        [node, "-e", "require('playwright')"], cwd=ROOT, capture_output=True, text=True, check=False
    )
    return node if probe.returncode == 0 else None


def test_every_posting_form_is_covered_not_only_data_busy_ones():
    # The handler keys on the method, so a new form needs nothing to opt in.
    assert 'form.getAttribute("method")' in APP and 'method !== "post"' in APP
    # A second submit is stopped in the capture phase, before other handlers.
    assert "e.stopImmediatePropagation(); }\n  }, true);" in APP
    # The pressed button's label comes back as nodes, never through innerHTML.
    assert "innerHTML" not in APP.split("D-WORKING", 1)[1].split("pageshow", 1)[0]


def test_the_spinner_honours_reduced_motion():
    assert "button.is-working::after" in CSS
    reduced = r"prefers-reduced-motion: reduce\) \{ button\.is-working::after \{ animation: none"
    assert re.search(reduced, CSS)


@pytest.mark.parametrize(
    "template,marker",
    [
        ("community/transfer_done.html", "url 'rollout_letters'"),
        ("accounts/rollout/page.html", "url 'rollout_letters'"),
        ("ledger/collection_detail.html", "url 'collection_letter'"),
        ("core/error_reports.html", "url 'error_reports_export'"),
        ("core/recovery_kit.html", "url 'recovery_kit_download'"),
    ],
)
def test_forms_that_download_a_file_say_so(template, marker):
    # A download leaves the page where it is, so its buttons must come back.
    text = (TEMPLATES / template).read_text()
    tags = [m.group(0) for m in re.finditer(r"<(form|button)\b[^>]*>", text)]
    tags = [t for t in tags if marker in t]
    assert tags and all("data-download" in t for t in tags), tags


def test_posting_forms_whose_button_says_download_are_marked():
    missing = []
    for path in TEMPLATES.rglob("*.html"):
        for form in FORM.findall(path.read_text()):
            head = form[: form.find(">") + 1]
            if 'method="post"' not in head or "data-download" in form:
                continue
            for button in re.findall(r"<button\b[^>]*>(.*?)</button>", form, re.S):
                if re.search(r"(?i)\bdownload\b", re.sub(r"<[^>]+>|\{%.*?%\}", " ", button)):
                    missing.append(f"{path.relative_to(TEMPLATES)}: {button.strip()[:60]}")
    assert not missing, missing


def test_a_sending_form_greys_out_and_ignores_a_second_press_in_a_browser():
    node = _playwright()
    if node is None:
        pytest.skip("Node with Playwright is not installed here")
    run = subprocess.run(  # noqa: S603  # nosec B603
        [node, str(CHECK)], cwd=ROOT, capture_output=True, text=True, timeout=180, check=False
    )
    assert run.returncode == 0 and run.stdout.strip().endswith("ok"), run.stdout + run.stderr
