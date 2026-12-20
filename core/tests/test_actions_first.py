"""Actions come first (owner 2026-12-18: "actions shouldn't be buried half
way down any page"). A section where someone must act (approve, decide,
record) is a page's first section, ahead of setup, history and reference
lists. Presentation only: who may see or do anything is unchanged.

Static check over every template: a section heading that says something is
waiting for the reader (``ACTION``) is the first ``<h2>`` of its template,
or comes only after other such sections or the one-line "Now" (the task
running at this moment, Server tasks).
A page where it rightly sits lower is listed in ``ALLOWED`` with the reason;
a new one fails until it is moved or listed."""

from __future__ import annotations

import re
from pathlib import Path

from django.conf import settings

TEMPLATES = Path(settings.BASE_DIR) / "templates"
H2 = re.compile(r"<h2[^>]*>(.*?)</h2>", re.S)
TAGS = re.compile(r"<[^>]+>|\{[%{#].*?[%}#]\}", re.S)
ACTION = re.compile(
    r"^(needs the board|needs you|do these first|to decide|corrections to decide"
    r"|waiting for (the board|a second board member|a decision|review|you)"
    r"|automatic payments waiting for review|reversals and credits waiting"
    r"|refunds of online payments|entries moved between accounts|past the retention period"
    r"|proposals waiting|takes effect after the notice period)",
    re.I,
)

LEADS = {"Now"}  # a short status line that may stand above the actions

# template -> why its action section is not first.
ALLOWED = {
    "ledger/historic/import.html": (
        "numbered steps: 'Corrections to decide' is step 3, after the upload it comes from"
    ),
}


def _headings(text: str) -> list[str]:
    return [" ".join(TAGS.sub("", m.group(1)).split()) for m in H2.finditer(text)]


def _buried() -> dict[str, str]:
    out = {}
    for path in sorted(TEMPLATES.rglob("*.html")):
        name = path.relative_to(TEMPLATES).as_posix()
        heads = _headings(path.read_text(encoding="utf-8"))
        for i, head in enumerate(heads):
            if ACTION.search(head) and not all(ACTION.search(h) or h in LEADS for h in heads[:i]):
                out[name] = head
                break
    return out


def test_action_sections_come_first():
    buried = {k: v for k, v in _buried().items() if k not in ALLOWED}
    assert not buried, (
        "An action section sits below information. Move it to the top of the page, "
        f"or list the template in ALLOWED with the reason: {buried}"
    )


def test_every_allowed_page_still_has_its_exception():
    stale = set(ALLOWED) - set(_buried())
    assert not stale, f"No longer needed in ALLOWED: {sorted(stale)}"


def test_the_pages_moved_on_2026_12_18_lead_with_their_actions():
    """The pages swept for the owner's rule: their action section is first."""
    first = {
        "payments/board.html": "Needs the board",
        "ledger/lot.html": "Reversals and credits waiting for the board",
        "ledger/books/basis.html": "Waiting for a second board member",
        "ledger/books/close_history.html": "Waiting for a second board member",
        "ledger/books/start_from_history.html": "Waiting for a second board member",
        "ledger/writeoffs.html": "Waiting for the board",
        "documents/records_retention.html": "Takes effect after the notice period",
        "community/setup/_documents.html": "Proposals waiting",
    }
    for name, head in first.items():
        heads = _headings((TEMPLATES / name).read_text(encoding="utf-8"))
        assert heads and heads[0].startswith(head), (name, heads[:2])
    # Server tasks moved into System administration's area pages (D-SYSADMIN):
    # "Do these first" (backups) is included before the area's own sections,
    # and waiting decisions come before the running task.
    area = (TEMPLATES / "core/ops/area.html").read_text(encoding="utf-8")
    assert area.index("_tasks_do_first.html") < area.index('id="waiting"')
    assert _headings(area)[:2] == ["Waiting for a decision", "Running now"], _headings(area)[:2]
