"""Written exceptions to the dependency audit (owner 2026-12-22: "Ignore it for now").

Each ignored advisory is named everywhere the audit runs (CI's pip-audit step, `run.py
--stage ci` CI-005 and regression/profile.yaml, which briefs the reviewers), with its reason
beside it, and only until its end date: after that this test fails, so the exception is
reviewed (a fixed version installed, or the owner asked again) rather than forgotten."""

import datetime
from pathlib import Path

from django.utils import timezone

ROOT = Path(__file__).resolve().parents[2]

# advisory -> (end date, reason)
IGNORED = {
    "CVE-2026-137940": (
        datetime.date(2027, 1, 15),
        "Pillow 13.0.0, no fixed version: crashes only an ImageMath divide or modulo on a "
        "crafted 32-bit TIFF; the portal never uses ImageMath and accepts no TIFF uploads",
    ),
}


def test_each_ignored_advisory_is_in_both_audits_with_its_reason():
    ci = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    run = (ROOT / "regression/run.py").read_text(encoding="utf-8")
    profile = (ROOT / "regression/profile.yaml").read_text(encoding="utf-8")
    for cve in IGNORED:
        assert f"--ignore-vuln {cve}" in ci, cve
        assert f'"{cve}",' in run, cve
        # The reviewers' briefs and the ci stage's command list (release stand-in SIR-1151).
        assert profile.count(f"--ignore-vuln {cve}") == 2, cve
    assert ci.count("--ignore-vuln") == len(IGNORED)
    assert run.count('"--ignore-vuln",') == len(IGNORED)


def test_no_exception_outlives_its_end_date():
    today = timezone.localdate()
    late = {cve: str(end) for cve, (end, _why) in IGNORED.items() if today > end}
    assert not late, f"review these audit exceptions (fixed version, or ask the owner): {late}"
