"""Illustrated user guides in Help (owner 2026-12-12: "Portal Help, by role, printable").

One guide per audience, written as plain text files in ``community/guide_files/<slug>.txt``
(the one source: the repository and the portal show the same words), with pictures the
persona walkthrough takes on the fictional demo community before every release
(``python3 regression/run.py guide-pictures``; spec ``regression/guide_shots.yaml``).
Each guide has its own permission in ``core/policy.py`` (``guide.<slug>``): a person
sees only the guides of the roles they hold. The board reads every guide, so it can help
owners and staff.

File format (a small, escaped-first subset; never raw HTML)::

    title: Owners and residents
    summary: One line for the Help tile.
    order: 1
    ---
    ## Chapter
    A paragraph with a [[Button or menu label]], **bold** and [a link](/path/).

    ### A task
    1. A numbered step.
    - A bullet.
    > Tip: a highlighted note.
    ![Caption of the picture](picture-name)

``[[Label]]`` names something on the screen; the walkthrough checks that every label of a
task is still on that task's pictured pages (``regression/guide_shots.js``), so the words
are flagged when the portal's change.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

from django.utils.html import escape
from django.utils.safestring import mark_safe
from django.utils.text import slugify

from community import help as helpdocs
from core import policy

HERE = Path(__file__).resolve().parent / "guide_files"
PICTURES = HERE / "pictures"
MANIFEST = PICTURES / "manifest.json"
# Slugs are fixed: each is a policy action ``guide.<slug>``.
SLUGS = ("owners", "board", "manager", "arc", "auditor", "sysadmin")
_LABEL = re.compile(r"\[\[([^\[\]\n]{1,80})\]\]")
_PICTURE = re.compile(r"^!\[([^\]\n]{1,200})\]\(([a-z0-9][a-z0-9-]{0,80})\)$")
_NUMBERED = re.compile(r"^(\d{1,2})\. (.+)$")
NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,80}$")


@dataclass(frozen=True)
class Task:
    """A ``###`` block: its labels and pictures (the walkthrough's unit of checking)."""

    title: str
    anchor: str
    labels: tuple[str, ...]
    pictures: tuple[str, ...]


@dataclass(frozen=True)
class Chapter:
    title: str
    anchor: str
    tasks: tuple[Task, ...] = ()


@dataclass(frozen=True)
class Guide:
    slug: str
    title: str
    summary: str
    order: int
    body: str
    chapters: tuple[Chapter, ...] = field(default=())

    @property
    def action(self) -> str:
        return f"guide.{self.slug}"

    @property
    def labels(self) -> tuple[str, ...]:
        return tuple(
            dict.fromkeys(label for c in self.chapters for t in c.tasks for label in t.labels)
        )

    @property
    def pictures(self) -> tuple[str, ...]:
        return tuple(p for c in self.chapters for t in c.tasks for p in t.pictures)


def _parse(slug: str, text: str) -> Guide:
    head, sep, body = text.partition("\n---\n")
    if not sep:
        raise ValueError(f"guide {slug}: no '---' after the header")
    meta = {}
    for line in head.splitlines():
        key, _, value = line.partition(":")
        if value:
            meta[key.strip()] = value.strip()
    chapters: list[Chapter] = []
    tasks: list[Task] = []
    chapter = None
    task: dict | None = None
    seen: set[str] = set()

    def anchor(title: str) -> str:
        base = slugify(title)[:60] or "part"
        name, n = base, 2
        while name in seen:
            name, n = f"{base}-{n}", n + 1
        seen.add(name)
        return name

    def close_task():
        nonlocal task
        if task is not None:
            tasks.append(
                Task(
                    task["title"],
                    task["anchor"],
                    tuple(dict.fromkeys(task["labels"])),
                    tuple(task["pictures"]),
                )
            )
            task = None

    def close_chapter():
        nonlocal chapter
        close_task()
        if chapter is not None:
            chapters.append(Chapter(chapter[0], chapter[1], tuple(tasks)))
            tasks.clear()
            chapter = None

    for raw in body.splitlines():
        line = raw.strip()
        if line.startswith("### "):
            close_task()
            if chapter is None:
                raise ValueError(f"guide {slug}: a task before the first chapter")
            title = line[4:].strip()
            task = {"title": title, "anchor": anchor(title), "labels": [], "pictures": []}
            continue
        if line.startswith("## "):
            close_chapter()
            title = line[3:].strip()
            chapter = (title, anchor(title))
            continue
        target = task
        if target is None and chapter is not None:
            # Words between a chapter heading and its first task belong to an untitled
            # task, so their labels are checked too.
            task = target = {"title": "", "anchor": "", "labels": [], "pictures": []}
        pic = _PICTURE.match(line)
        if pic and target is not None:
            target["pictures"].append(pic.group(2))
        elif target is not None:
            target["labels"].extend(m.strip() for m in _LABEL.findall(line))
    close_chapter()
    return Guide(
        slug=slug,
        title=meta.get("title", slug),
        summary=meta.get("summary", ""),
        order=int(meta.get("order", "99")),
        body=body,
        chapters=tuple(chapters),
    )


@cache
def all_guides() -> tuple[Guide, ...]:
    out = []
    for slug in SLUGS:
        path = HERE / f"{slug}.txt"
        if path.exists():
            out.append(_parse(slug, path.read_text(encoding="utf-8")))
    return tuple(sorted(out, key=lambda g: (g.order, g.slug)))


def get(slug: str) -> Guide | None:
    return next((g for g in all_guides() if g.slug == slug), None)


def for_user(user) -> list[Guide]:
    """The guides this person may read (their roles' guides; the board every guide)."""
    return [g for g in all_guides() if policy.can(user, g.action)]


@cache
def manifest() -> dict:
    """The pictures' record: the release they were taken on and each picture's size."""
    try:
        return json.loads(MANIFEST.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"release": "", "taken": "", "pictures": {}}


def picture(slug: str, name: str) -> Path | None:
    """The file of one of a guide's pictures, or None (never a path from the request)."""
    if not NAME.match(name or ""):
        return None
    entry = manifest().get("pictures", {}).get(name)
    if not entry or entry.get("guide") != slug:
        return None
    path = PICTURES / slug / f"{name}.png"
    return path if path.is_file() else None


# --- Rendering (escape first; the same inline rules as the board's help text) ---------------


def _inline(line: str) -> str:
    html = helpdocs._inline(line)
    # [[Label]] survives escaping unchanged (no special characters in the brackets).
    return _LABEL.sub(lambda m: f'<strong class="ui-label">{m.group(1)}</strong>', html)


def render(guide: Guide, picture_url) -> str:
    """The guide's body as safe HTML. ``picture_url(name)`` gives a picture's address."""
    sizes = manifest().get("pictures", {})
    html: list[str] = []
    items: list[str] = []
    list_tag = ""
    para: list[str] = []
    seen: set[str] = set()

    def anchor(title: str) -> str:
        # The same anchors as _parse (same order, same rule).
        base = slugify(title)[:60] or "part"
        name, n = base, 2
        while name in seen:
            name, n = f"{base}-{n}", n + 1
        seen.add(name)
        return name

    def flush():
        nonlocal list_tag
        if para:
            html.append("<p>" + " ".join(_inline(p) for p in para) + "</p>")
            para.clear()
        if items:
            html.append(
                f"<{list_tag}>" + "".join(f"<li>{i}</li>" for i in items) + f"</{list_tag}>"
            )
            items.clear()
            list_tag = ""

    for raw in guide.body.splitlines():
        line = raw.strip()
        numbered = _NUMBERED.match(line)
        pic = _PICTURE.match(line)
        if not line:
            flush()
        elif line.startswith("### "):
            flush()
            title = line[4:].strip()
            html.append(f'<h3 id="{anchor(title)}">{_inline(title)}</h3>')
        elif line.startswith("## "):
            flush()
            title = line[3:].strip()
            html.append(f'<h2 id="{anchor(title)}">{_inline(title)}</h2>')
        elif pic:
            flush()
            name, caption = pic.group(2), pic.group(1)
            size = sizes.get(name)
            if size and size.get("guide") == guide.slug:
                phone = " guide-figure-phone" if size.get("width", 0) < 600 else ""
                html.append(
                    f'<figure class="guide-figure{phone}"><img src="{escape(picture_url(name))}" '
                    f'alt="{escape(caption)}" width="{int(size["width"])}" '
                    f'height="{int(size["height"])}" loading="lazy">'
                    f"<figcaption>{escape(caption)}</figcaption></figure>"
                )
            else:
                # Not taken yet: the caption stands in, so the words still read.
                html.append(
                    f'<p class="guide-missing muted small">Picture coming: {escape(caption)}</p>'
                )
        elif line.startswith("> "):
            flush()
            html.append(f'<p class="guide-note">{_inline(line[2:].strip())}</p>')
        elif numbered or line.startswith(("- ", "* ")):
            tag = "ol" if numbered else "ul"
            if para or (items and tag != list_tag):
                flush()
            list_tag = tag
            items.append(_inline(numbered.group(2) if numbered else line[2:].strip()))
        else:
            if items:
                flush()
            para.append(line)
    flush()
    return mark_safe("".join(html))  # noqa: S308  # nosec B308 B703: built only from escaped text
