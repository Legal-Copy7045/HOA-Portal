"""The first pages of an untrusted PDF, cut in a process of its own (D-ADD-DOC).

``first_pages`` runs this file as a separate Python with a processor, memory
and time limit, one at a time, like ``operations/pdf_text.py``. A page is
rebuilt from what draws it alone (``KEEP``): its links are left out, because
a link would bring the page it points to along. The child imports nothing of
the portal.
"""

from __future__ import annotations

import io
import logging
import subprocess  # nosec B404 - one fixed command, no shell
import sys
import threading

SECONDS = 15
MEMORY = 384 * 1024 * 1024
SHORT_ENOUGH = 10  # the child's exit code: send the file as it is
KEEP = ("/Type", "/Contents", "/Resources", "/MediaBox", "/CropBox", "/Rotate", "/UserUnit")
_one = threading.Lock()


def first_pages(data: bytes, pages: int) -> bytes | None:
    """The file itself when it has at most ``pages`` pages, else a copy of
    the first ones. None when its pages can't be counted or cut: the caller
    then doesn't send it."""
    if not _one.acquire(timeout=2 * SECONDS):
        return None
    try:
        done = subprocess.run(  # noqa: S603  # nosec B603
            [sys.executable, "-I", __file__, str(int(pages))],
            input=data,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=SECONDS,
            check=False,
            env={},
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        logging.getLogger(__name__).warning("pdf not cut", extra={"exc_type": type(exc).__name__})
        return None
    finally:
        _one.release()
    if done.returncode == SHORT_ENOUGH:
        return data
    return done.stdout if done.returncode == 0 and done.stdout else None


def _child(pages: int) -> int:
    import resource

    resource.setrlimit(resource.RLIMIT_CPU, (SECONDS, SECONDS))
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))
    import pypdf

    try:
        reader = pypdf.PdfReader(io.BytesIO(sys.stdin.buffer.read()))
        if reader.is_encrypted and not reader.decrypt(""):
            return 1
        if len(reader.pages) <= pages:
            return SHORT_ENOUGH
        writer = pypdf.PdfWriter()
        for page in reader.pages[:pages]:
            for key in [k for k in page if k not in KEEP and k != "/Parent"]:
                del page[key]
            writer.add_page(page)
        out = io.BytesIO()
        writer.write(out)
    except Exception:  # whatever an odd file raises: not cut
        return 1
    sys.stdout.buffer.write(out.getvalue())
    return 0


if __name__ == "__main__":
    sys.exit(_child(int(sys.argv[1])))
