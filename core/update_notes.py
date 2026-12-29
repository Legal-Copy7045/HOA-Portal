"""The release-notes review before an update is installed (D141).

The VM's update agent records, for every release between the running version
and the newest, that tag's CHANGELOG.md section (``UpdateStatus.release_notes``,
``infra/poc/release_notes.py``). This module only reads what it recorded: the
portal makes no outbound GitHub call. The text is untrusted, so it is never
marked safe: ``blocks`` turns the small markdown subset the CHANGELOG uses
(headings, bullet lists, plain lines) into structured data the template
escapes, and raw HTML is just text.

A line that starts ``Action needed:`` (after an optional bullet mark; the
convention is in docs/claude/development.md) is shown in a box above the notes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from django.conf import settings

ACTION_PREFIX = re.compile(r"^(?:[-*]\s+)?action needed\s*:\s*", re.I)
_VERSION = re.compile(r"^\d+\.\d+\.\d+$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# GitHub, or the association's own address that passes requests on to it (D-UPDATES-ADDRESS).
_REPO = re.compile(
    r"^https://(?:github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+|updates\.oakcreekhoa\.com/HOA-Portal)"
    r"/releases$"
)
MAX_NOTES = 20000


def _key(v: str) -> tuple[int, ...]:
    return tuple(int(p) for p in v.split("."))


@dataclass
class Block:
    kind: str  # "heading", "list" or "para"
    text: str = ""  # heading and para
    items: list[str] = field(default_factory=list)  # list
    action: list[bool] = field(default_factory=list)  # per item: an Action needed line

    @property
    def rows(self):
        return list(zip(self.items, self.action, strict=True))


def blocks(notes: str) -> list[Block]:
    """The notes as heading, bullet-list and paragraph blocks (plain text
    inside; the template escapes it). Indented lines continue the bullet
    above; a short plain line directly above a bullet is a sub-heading; other
    plain lines keep their line breaks."""
    out: list[Block] = []
    para: list[str] = []
    # A plain "Action needed:" paragraph wrapped over several lines keeps its
    # following lines (until a blank line, heading or bullet), 0.61.0.
    action_open = False

    def flush_para():
        if para:
            out.append(Block("para", text="\n".join(para)))
            para.clear()

    lines = str(notes or "")[:MAX_NOTES].replace("\r", "").split("\n")
    for i, raw in enumerate(lines):
        line = raw.rstrip()
        stripped = line.strip()
        if not stripped:
            flush_para()
            action_open = False
            continue
        h = re.match(r"^#{1,6}\s+(.*\S)\s*$", stripped)
        bullet = re.match(r"^[-*]\s+(.*)$", stripped) if not raw[:1].isspace() else None
        if h:
            action_open = False
            flush_para()
            out.append(Block("heading", text=h.group(1)))
        elif bullet:
            action_open = False
            flush_para()
            if not out or out[-1].kind != "list":
                out.append(Block("list"))
            out[-1].items.append(bullet.group(1))
            out[-1].action.append(bool(ACTION_PREFIX.match(stripped)))
        elif raw[:1].isspace() and out and out[-1].kind == "list" and not para:
            out[-1].items[-1] += " " + stripped
            if ACTION_PREFIX.match(out[-1].items[-1]) is not None:
                out[-1].action[-1] = True
        elif action_open and out and out[-1].kind == "list" and not para:
            out[-1].items[-1] += " " + stripped
        else:
            nxt = lines[i + 1] if i + 1 < len(lines) else ""
            is_label = not para and len(stripped) <= 80 and re.match(r"^[-*]\s+\S", nxt) is not None
            if is_label and not ACTION_PREFIX.match(stripped):
                out.append(Block("heading", text=stripped))
            elif ACTION_PREFIX.match(stripped):
                flush_para()
                out.append(Block("list", items=[stripped], action=[True]))
                action_open = True
            else:
                para.append(stripped)
    flush_para()
    return out


def action_items(notes: str) -> list[str]:
    """The "Action needed:" lines of one release's notes, without the label."""
    found = []
    for b in blocks(notes):
        for text, is_action in b.rows if b.kind == "list" else []:
            if is_action:
                found.append(ACTION_PREFIX.sub("", text, count=1).strip() or text)
    return found


@dataclass
class Release:
    version: str
    date: str
    notes: str
    short: bool = False  # only what has to be done, or nothing: the rest is on GitHub

    @property
    def blocks(self) -> list[Block]:
        return blocks(self.notes)

    @property
    def actions(self) -> list[str]:
        return action_items(self.notes)


@dataclass
class Review:
    installed: str
    latest: str
    releases: list[Release]
    available: bool  # the agent recorded the notes of the newest version
    releases_url: str

    @property
    def versions(self) -> list[str]:
        return [r.version for r in self.releases]

    @property
    def actions(self) -> list[tuple[str, str]]:
        return [(r.version, a) for r in self.releases for a in r.actions]


def review(status) -> Review:
    """What an install would show: every release newer than the one running,
    up to the newest the agent found, newest first. Everything read from the
    row is checked again here (it is text a server process wrote)."""
    installed = settings.APP_RELEASE
    latest = status.latest_version if _VERSION.match(status.latest_version or "") else ""
    recorded = status.release_notes if isinstance(status.release_notes, list) else []
    releases: list[Release] = []
    seen = set()
    for r in recorded:
        if not isinstance(r, dict):
            continue
        v = r.get("version")
        if not isinstance(v, str) or not _VERSION.match(v) or v in seen:
            continue
        if _key(v) <= _key(installed) or (latest and _key(v) > _key(latest)):
            continue
        seen.add(v)
        d = r.get("date") if isinstance(r.get("date"), str) else ""
        n = r.get("notes") if isinstance(r.get("notes"), str) else ""
        short = r.get("short") is True or not n.strip()
        releases.append(Release(v, d if _DATE.match(d) else "", n[:MAX_NOTES], short))
    releases.sort(key=lambda r: _key(r.version), reverse=True)
    url = status.releases_url if _REPO.match(status.releases_url or "") else ""
    return Review(installed, latest, releases, bool(latest) and latest in seen, url)
