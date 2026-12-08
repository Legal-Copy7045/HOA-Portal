"""Saving what the scenarios produce (owner, 2026-12-08): the emails and PDFs a
scenario makes, for a person to browse.

Off by default. With ``PERSONA_OUTPUTS=<dir>`` set, the autouse fixture in
``conftest.py`` gives each scenario a folder ``<dir>/<test slug>__<persona>/``
holding ``meta.json`` (test, persona, function, area), every email the
scenario sent (``email-NN.txt`` with the subject, recipients and text body,
``email-NN.html`` when there is an HTML part, every attachment, PDFs as
``.pdf``) and every PDF a page returned (``pdf-NN.pdf``). Recipients are
written as persona keys (``persona:sole_owner``) where the address is a
persona's, else the (fictional) address. ``outputs_index.py`` writes
``<dir>/index.html``.

The data is the fictional persona community only; nothing here runs in CI
unless the variable is set.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

ENV = "PERSONA_OUTPUTS"
_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


def root() -> Path | None:
    value = os.environ.get(ENV, "").strip()
    return Path(value) if value else None


def slug(text: str, limit: int = 120) -> str:
    return _SAFE.sub("-", text).strip("-")[:limit] or "scenario"


def folder_name(nodeid: str, persona: str) -> str:
    test = nodeid.split("::", 1)[-1].split("[", 1)[0]
    module = Path(nodeid.split("::", 1)[0]).stem.removeprefix("test_")
    return f"{slug(module, 40)}__{slug(test, 100)}__{slug(persona or 'all', 40)}"


def label(address: str, labels: dict[str, str]) -> str:
    key = labels.get((address or "").strip().lower())
    return f"persona:{key}" if key else address


def _attachment_name(index: int, name: str | None, mimetype: str | None) -> str:
    name = slug(name or "", 80)
    if not name or name == "scenario":
        name = f"attachment-{index:02d}"
    if (mimetype or "").startswith("application/pdf") and not name.lower().endswith(".pdf"):
        name += ".pdf"
    return name


def save(
    folder: Path,
    *,
    meta: dict,
    messages: list,
    pdfs: list[tuple[str, bytes]],
    labels: dict[str, str],
) -> dict:
    """Write one scenario's outputs; returns the counts written. Nothing is
    written when the scenario produced no email and no PDF."""
    counts = {"emails": 0, "attachments": 0, "pdfs": 0}
    if not messages and not pdfs:
        return counts
    folder.mkdir(parents=True, exist_ok=True)
    files: list[dict] = []
    for n, message in enumerate(messages, start=1):
        base = f"email-{n:02d}"
        to = [label(a, labels) for a in getattr(message, "to", []) or []]
        cc = [label(a, labels) for a in getattr(message, "cc", []) or []]
        bcc = [label(a, labels) for a in getattr(message, "bcc", []) or []]
        lines = [f"Subject: {message.subject}", f"To: {', '.join(to)}"]
        if cc:
            lines.append(f"Cc: {', '.join(cc)}")
        if bcc:
            lines.append(f"Bcc: {', '.join(bcc)}")
        lines += ["", message.body or ""]
        (folder / f"{base}.txt").write_text("\n".join(lines), encoding="utf-8")
        entry = {"kind": "email", "subject": message.subject, "to": to, "text": f"{base}.txt"}
        for content, mimetype in getattr(message, "alternatives", []) or []:
            if mimetype == "text/html":
                (folder / f"{base}.html").write_text(str(content), encoding="utf-8")
                entry["html"] = f"{base}.html"
        attached = []
        for i, item in enumerate(getattr(message, "attachments", []) or [], start=1):
            if isinstance(item, tuple):
                name, content, mimetype = [*item, None, None, None][:3]
            else:  # a MIMEBase part
                name, content, mimetype = (
                    item.get_filename(),
                    item.get_payload(decode=True),
                    item.get_content_type(),
                )
            fname = f"{base}-{_attachment_name(i, name, mimetype)}"
            data = content.encode("utf-8") if isinstance(content, str) else (content or b"")
            (folder / fname).write_bytes(data)
            attached.append(fname)
            counts["attachments"] += 1
        entry["attachments"] = attached
        files.append(entry)
        counts["emails"] += 1
    for n, (url, data) in enumerate(pdfs, start=1):
        fname = f"pdf-{n:02d}.pdf"
        (folder / fname).write_bytes(data)
        files.append({"kind": "pdf", "url": url, "file": fname})
        counts["pdfs"] += 1
    (folder / "meta.json").write_text(
        json.dumps({**meta, "files": files, "counts": counts}, indent=1), encoding="utf-8"
    )
    return counts
