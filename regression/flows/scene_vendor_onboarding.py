"""Scene for the vendor onboarding flow (D79, D201): the optional feature on and a W-9 PDF.

The demo site serves pages only (no background worker): the job that emails the vendor its
link runs here when the flow asks (``python -m regression.flows.scene_vendor_onboarding
worker <task,...>``), the way the worker would, and the messages it sends are printed (JSON:
to, subject, the links in the body) instead of leaving the machine. Only the named tasks run.
Fictional data only.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FILES = ROOT / "regression" / "out" / "flow-files"


def pdf(name: str, lines: list[str]) -> str:
    """A small one-page PDF with ``lines`` of text (a fictional document); its path."""
    FILES.mkdir(parents=True, exist_ok=True)
    text = " ".join(
        f"BT /F1 12 Tf 72 {720 - 18 * i} Td ({ln.replace('(', '[').replace(')', ']')}) Tj ET"
        for i, ln in enumerate(lines)
    ).encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(text) + text + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for n, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % n + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        xref,
    )
    path = FILES / name
    path.write_bytes(bytes(out))
    return str(path)


def worker_env() -> dict:
    """What the flow needs to run the worker step here: this process's settings."""
    return {
        "python": sys.executable,
        "root": str(ROOT),
        "env": {
            k: os.environ[k]
            for k in ("DJANGO_SETTINGS_MODULE", "DATABASE_URL", "PYTHONPATH")
            if k in os.environ
        },
    }


def setup(scene) -> dict:
    from core import features
    from core.policy import SYSTEM

    features.set_feature("vendor_onboarding", True, actor=SYSTEM)
    # The vendor has no login: a signed-out browser (the flow's t.stranger).
    scene.people.setdefault(
        "vendor", {"email": "", "password": "", "secret": "", "name": "Creekside Supply Co. (walk)"}
    )
    return {
        "w9": pdf(
            "w9-walk.pdf",
            [
                "Form W-9 (Rev. March 2024) - fictional test copy (walk)",
                "Name: Creekside Supply Co. (walk)",
                "Tax classification: C corporation",
                "EIN: XX-XXX4321 (fictional)",
            ],
        ),
        **worker_env(),
    }


def run_jobs(names: list[str]) -> list[dict]:
    """Run every waiting job whose task name ends with one of ``names`` (oldest first), as the
    worker would; return the emails they sent."""
    import asyncio

    from django.core import mail
    from django.db import connection
    from procrastinate.contrib.django import app

    mail.outbox = []
    tasks = app.tasks
    for _ in range(200):
        with connection.cursor() as cur:
            cur.execute(
                "UPDATE procrastinate_jobs SET status = 'doing' WHERE id = ("
                "SELECT id FROM procrastinate_jobs WHERE status = 'todo' AND ("
                + " OR ".join(["task_name LIKE %s"] * len(names))
                + ") ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING id, task_name, args",
                [f"%{n}" for n in names],
            )
            row = cur.fetchone()
        if row is None:
            break
        job_id, name, args = row
        args = json.loads(args) if isinstance(args, str) else args
        status = "succeeded"
        try:
            result = tasks[name].func(**(args or {}))
            if asyncio.iscoroutine(result):
                asyncio.run(result)
        except Exception:  # noqa: BLE001 - recorded as failed, as the worker does
            status = "failed"
        with connection.cursor() as cur:
            cur.execute(
                "SELECT procrastinate_finish_job_v1(%s, %s, %s)",
                [job_id, status, status == "succeeded"],
            )
    sent = []
    for message in getattr(mail, "outbox", []):
        body = message.body or ""
        sent.append(
            {
                "to": list(message.to),
                "subject": message.subject,
                "links": re.findall(r"https?://[^\s<>\"']+", body),
            }
        )
    return sent


if __name__ == "__main__":
    import django

    django.setup()
    if sys.argv[1:2] == ["worker"]:
        print(json.dumps(run_jobs(sys.argv[2].split(","))))
