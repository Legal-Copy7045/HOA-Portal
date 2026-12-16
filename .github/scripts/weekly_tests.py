#!/usr/bin/env python3
"""The weekly whole-suite run's list (ci.yml's Sunday run on main, D-WALK-LOWS, owner 2026-12-16:
"if we're scanning each release, let's just do it weekly").

    python3 .github/scripts/weekly_tests.py pytest-output.txt affected-output.txt

Reads pytest's short summary and prints one notice on the run ("Weekly tests: N failing", or
"all passed" with the final counts) naming the failing tests by id only: never a message, which
can carry page text. The same list goes in the run's summary. The weekday release check reads
the notice on Monday and the failures are fixed in the next release. Standard library only.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

LIMIT = 60


def failing(text: str) -> list[str]:
    """'FAILED <id>' / 'ERROR <id>' lines of the short summary, ids only, in order, once each."""
    seen: list[str] = []
    if "short test summary info" not in text:
        return seen
    for line in text.split("short test summary info", 1)[1].splitlines():
        parts = line.split(" ", 2)
        if len(parts) >= 2 and parts[0] in ("FAILED", "ERROR"):
            item = f"{parts[0]} {parts[1]}"
            if item not in seen:
                seen.append(item)
    return seen


def last_line(text: str) -> str:
    lines = [line for line in text.splitlines() if line.strip()]
    return lines[-1].strip("= ") if lines else "no pytest output"


def _clean(s: str) -> str:
    return s.replace("%", "%25").replace("\r", "").replace("\n", " ")


def report(text: str) -> tuple[str, list[str]]:
    """(the notice line, the summary's markdown lines)."""
    bad = failing(text)
    if not text.strip():
        title, body = "Weekly tests: no result", "the suite did not run; see the log"
        return f"::notice title={title}::{body}", [f"### {title}", body]
    if not bad:
        end = last_line(text)
        return f"::notice title=Weekly tests: all passed::{_clean(end)}", [
            "### Weekly tests: all passed",
            end,
        ]
    title = f"Weekly tests: {len(bad)} failing"
    shown = bad[:LIMIT] + ([f"... and {len(bad) - LIMIT} more"] if len(bad) > LIMIT else [])
    body = "%0A".join(_clean(b) for b in shown)
    return f"::notice title={title}::{body}", [f"### {title}", *[f"- {b}" for b in shown]]


def main(argv: list[str]) -> int:
    # The first output that exists: the full run's, else the affected tests' (a failure there
    # ends the job before the full run).
    paths = [Path(a) for a in argv] or [Path("pytest-output.txt")]
    path = next((p for p in paths if p.is_file()), None)
    text = path.read_text(encoding="utf-8", errors="replace") if path else ""
    notice, summary = report(text)
    print(notice)
    out = os.environ.get("GITHUB_STEP_SUMMARY")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write("\n".join(summary) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
