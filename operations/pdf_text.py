"""The text of an untrusted PDF, read in a process of its own (D-BILL-READ).

A small hostile PDF can keep a parser busy for minutes or fill the memory.
``pdf_text`` runs this file as a separate Python with a processor, memory and
time limit, so the page that asked waits a few seconds at most and only the
text is lost. The child imports nothing of the portal.
"""

from __future__ import annotations

import io
import logging
import subprocess  # nosec B404 - one fixed command, no shell
import sys

SECONDS = 6
MEMORY = 512 * 1024 * 1024
PAGES = 20
MAX_TEXT = 200_000


def pdf_text(data: bytes) -> str:
    """The file's own text (its first ``PAGES`` pages), or "" when it has
    none, can't be read, or takes too long."""
    log = logging.getLogger(__name__)
    try:
        done = subprocess.run(  # noqa: S603  # nosec B603
            [sys.executable, "-I", __file__],
            input=data,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=SECONDS,
            check=False,
            env={},
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning("pdf text not read", extra={"exc_type": type(exc).__name__})
        return ""
    if done.returncode:
        log.warning("pdf text not read", extra={"code": done.returncode})
        return ""
    return done.stdout.decode("utf-8", "replace")[:MAX_TEXT]


def _child() -> None:
    import resource

    resource.setrlimit(resource.RLIMIT_CPU, (SECONDS, SECONDS))
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))
    import pypdf

    reader = pypdf.PdfReader(io.BytesIO(sys.stdin.buffer.read()))
    if reader.is_encrypted and not reader.decrypt(""):
        return
    parts, size = [], 0
    for i, page in enumerate(reader.pages):
        if i >= PAGES or size >= MAX_TEXT:
            break
        parts.append(page.extract_text() or "")
        size += len(parts[-1])
    sys.stdout.buffer.write("\n".join(parts)[:MAX_TEXT].encode("utf-8", "replace"))


if __name__ == "__main__":
    _child()
