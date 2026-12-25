"""The text of an untrusted PDF, read in a process of its own (D-BILL-READ).

A small hostile PDF can keep a parser busy for minutes or fill the memory.
``pdf_text`` runs this file as a separate Python with a processor, memory and
time limit, one at a time, so the page that asked waits a few seconds at most.
It says whether the whole text was read: a file that stops the parser must
never pass for one that simply has no text. The child imports nothing of the
portal.
"""

from __future__ import annotations

import io
import logging
import os
import subprocess  # nosec B404 - one fixed command, no shell
import sys
import threading

SECONDS = 6
MEMORY = 256 * 1024 * 1024  # the web container has 768 MB for everything
PAGES = 20
MAX_TEXT = 200_000
CUT_SHORT = 3  # the child's exit code when it stopped before the end
_one = threading.Lock()


def pdf_text(data: bytes) -> tuple[str, bool]:
    """(the file's own text, whether all of it was read). ("", True): a scan
    or a photo, with no text in it."""
    from core.pdf_reader import shut_out_children

    log = logging.getLogger(__name__)
    if not _one.acquire(timeout=SECONDS):
        return "", False
    shut_out_children()  # it runs as this user: nothing of the portal's to read in /proc
    try:
        done = subprocess.run(  # noqa: S603  # nosec B603
            [sys.executable, "-I", __file__],
            input=data,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=SECONDS,
            check=False,
            env=_env(),
        )
        out, whole = done.stdout, done.returncode == 0
    except subprocess.TimeoutExpired as exc:
        out, whole = exc.output or b"", False
    except OSError:
        out, whole = b"", False
    finally:
        _one.release()
    text = out.decode("utf-8", "replace")
    whole = whole and len(text) <= MAX_TEXT
    if not whole:
        log.warning("pdf text not read to its end")
    return text[:MAX_TEXT], whole


def _env() -> dict[str, str]:
    """Nothing of the portal's settings or keys; only where this Python's own
    library is, which some builds need to start at all."""
    path = os.environ.get("LD_LIBRARY_PATH")
    return {"LD_LIBRARY_PATH": path} if path else {}


def _child() -> int:
    import resource

    resource.setrlimit(resource.RLIMIT_CPU, (SECONDS, SECONDS))
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))
    import pypdf

    size = 0
    try:
        reader = pypdf.PdfReader(io.BytesIO(sys.stdin.buffer.read()))
        if reader.is_encrypted and not reader.decrypt(""):
            return CUT_SHORT
        for i, page in enumerate(reader.pages):
            if i >= PAGES or size >= MAX_TEXT:
                return CUT_SHORT
            text = page.extract_text() or ""
            size += len(text) + 1
            # Page by page, so what was read before a failure is kept.
            sys.stdout.buffer.write((text + "\n").encode("utf-8", "replace"))
            sys.stdout.buffer.flush()
        if size > MAX_TEXT:  # the last page went past what is kept
            return CUT_SHORT
    except Exception:  # whatever an odd file raises: not read to its end
        return CUT_SHORT
    return 0


if __name__ == "__main__":
    sys.exit(_child())
