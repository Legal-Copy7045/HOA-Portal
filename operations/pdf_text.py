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
import subprocess  # nosec B404 - one fixed command, no shell
import sys
import threading

SECONDS = 6
MEMORY = 256 * 1024 * 1024  # the web container has 768 MB for everything
PAGES = 20
MAX_TEXT = 200_000
PAGE_END = "\f"  # the child puts it after each page; a page's own are taken out
CUT_SHORT = 3  # the child's exit code when it stopped before the end
_one = threading.Lock()


def pdf_text(data: bytes) -> tuple[str, bool]:
    """(the file's own text, a form feed after each page, whether all of it was
    read). No words at all and True: a scan or a photo."""
    pages, whole = pdf_pages(data)
    return "".join(page + PAGE_END for page in pages), whole


def pdf_pages(data: bytes) -> tuple[list[str], bool]:
    """(each page's own text, whether all of it was read). A scanned page's is ""."""
    from core.child_env import loader_env
    from core.pdf_reader import shut_out_children

    log = logging.getLogger(__name__)
    if not _one.acquire(timeout=SECONDS):
        return [], False
    shut_out_children()  # it runs as this user: nothing of the portal's to read in /proc
    try:
        done = subprocess.run(  # noqa: S603  # nosec B603
            [sys.executable, "-I", __file__],
            input=data,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=SECONDS,
            check=False,
            env=loader_env(),  # none of the portal's settings or keys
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
    pages = text[:MAX_TEXT].split(PAGE_END)
    if not pages[-1]:  # nothing follows the last page's end
        pages.pop()
    return pages, whole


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
            text = (page.extract_text() or "").replace(PAGE_END, " ")
            size += len(text) + 1
            # Page by page, so what was read before a failure is kept.
            sys.stdout.buffer.write((text + PAGE_END).encode("utf-8", "replace"))
            sys.stdout.buffer.flush()
        if size > MAX_TEXT:  # the last page went past what is kept
            return CUT_SHORT
    except Exception:  # whatever an odd file raises: not read to its end
        return CUT_SHORT
    return 0


if __name__ == "__main__":
    sys.exit(_child())
