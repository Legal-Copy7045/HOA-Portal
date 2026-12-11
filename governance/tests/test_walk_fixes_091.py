"""Walk-flow fixes (0.91.0 nightly flows): the check-in QR code carries a
viewBox and is drawn whole on a phone and a desktop (it could not be
scanned when clipped); minutes shown as text wrap instead of running under
"Approve these minutes". Fictional data only."""

from __future__ import annotations

import json
import re
import shutil
import subprocess  # nosec B404 - runs node on the repository's own test script
from pathlib import Path

import pytest

from governance import checkin

ROOT = Path(__file__).resolve().parents[2]
CSS = ROOT / "static" / "css" / "site.css"
LIMIT = 3 * 3600  # never a short limit (development.md)


def test_the_qr_svg_has_a_viewbox_and_no_fixed_size():
    svg = checkin.qr_svg("https://portal.example/checkin/abc123")
    head = svg[: svg.index(">")]
    assert re.search(r'viewBox="0 0 (\d+) \1"', head), head
    assert "width=" not in head and "height=" not in head


def test_the_qr_keeps_the_four_module_quiet_zone():
    svg = checkin.qr_svg("https://portal.example/checkin/abc123")
    size = int(re.search(r'viewBox="0 0 (\d+)', svg).group(1)) // 8
    # The first dark module is drawn four modules in from the edge.
    assert 'd="M4 4.5' in svg and size >= 21 + 8


def test_minutes_text_wraps():
    css = CSS.read_text(encoding="utf-8")
    rule = re.search(r"pre\.minutes-text\s*\{([^}]*)\}", css)
    assert rule, "pre.minutes-text has no rule"
    assert "white-space: pre-wrap" in rule.group(1)
    assert "overflow-wrap: anywhere" in rule.group(1)


def _node_has_playwright() -> bool:
    if shutil.which("node") is None:
        return False
    probe = subprocess.run(  # nosec B603 B607
        ["node", "-e", "require('playwright')"],  # noqa: S607
        capture_output=True,
        timeout=LIMIT,
        check=False,
        cwd=ROOT,
    )
    return probe.returncode == 0


@pytest.mark.skipif(not _node_has_playwright(), reason="node with Playwright not installed")
def test_the_code_and_the_minutes_fit_on_a_phone_and_a_desktop(tmp_path):
    long_line = "Moved-by-the-treasurer-" * 40
    page = tmp_path / "fit.html"
    page.write_text(
        "<!doctype html><html><head><meta name=viewport content='width=device-width'>"
        f"<style>{CSS.read_text(encoding='utf-8')}</style></head><body><main>"
        '<div class="checkin-code">'
        + checkin.qr_svg("https://portal.example/checkin/abc123")
        + f'</div><pre class="minutes-text">{long_line}</pre></main></body></html>',
        encoding="utf-8",
    )
    run = subprocess.run(  # noqa: S603  # nosec B603 B607
        ["node", str(ROOT / "governance" / "tests" / "js" / "qr_fit.js"), str(page)],  # noqa: S607
        capture_output=True,
        text=True,
        timeout=LIMIT,
        check=False,
        cwd=ROOT,
    )
    assert run.returncode == 0, run.stderr
    sizes = json.loads(run.stdout.strip().splitlines()[-1])
    for name, s in sizes.items():
        w, h = s["svg"]
        assert w > 150 and abs(w - h) < 1, (name, s)  # square, drawn whole
        assert w <= s["box"][0] + 0.5 and h <= s["box"][1] + 0.5, (name, s)
        assert s["pageWidth"] <= s["viewport"], (name, s)  # no sideways scroll
        assert not s["preOverflows"], (name, s)


def test_the_decisions_form_leaves_room_for_its_sticky_bar():
    """0.91.0 walk fix: "Submit my decisions" never covers the card after
    the form (the Sysadmin nominations card on a desktop)."""
    css = CSS.read_text(encoding="utf-8")
    assert re.search(r"\.has-save-bar\s*\{[^}]*padding-bottom:\s*var\(--save-bar-h", css)
    assert re.search(r"\.save-bar\s*\{[^}]*min-height:\s*var\(--save-bar-h", css)
    page = (ROOT / "templates" / "core" / "decisions.html").read_text(encoding="utf-8")
    assert 'class="stack has-save-bar" data-testid="batch-form"' in page
