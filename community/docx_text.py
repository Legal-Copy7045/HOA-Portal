"""The words of an untrusted Word file, read in a process of its own (#513 SEC-004).

As ``operations.pdf_text`` for a PDF: this file runs as a separate Python with a
processor, memory and time limit, one at a time, so a crafted file can never hold the
worker or fill its memory. The child imports nothing of the portal.
"""

from __future__ import annotations

import io
import logging
import subprocess  # nosec B404 - one fixed command, no shell
import sys
import threading
import zipfile
from xml.sax.handler import (  # nosec B406 - names only; defusedxml parses
    ContentHandler,
    feature_namespaces,
)

SECONDS = 20  # a long Declaration takes under one
MEMORY = 512 * 1024 * 1024
PART_LIMIT = 20 * 1024 * 1024  # the document's own part, unpacked
_one = threading.Lock()


def docx_text(data: bytes) -> str:
    """The file's words, a line for each paragraph; "" when it could not be read."""
    from core.child_env import loader_env
    from core.pdf_reader import shut_out_children

    log = logging.getLogger(__name__)
    if not _one.acquire(timeout=SECONDS):
        log.warning("word file not read: another one was being read")
        return ""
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
    except (subprocess.TimeoutExpired, OSError) as exc:
        log.warning("word file not read", extra={"exc_type": type(exc).__name__})
        return ""
    finally:
        _one.release()
    if done.returncode != 0:  # never a part of a document passed off as the whole
        log.warning("word file not read to its end")
        return ""
    return done.stdout.decode("utf-8", "replace")


class _WordText(ContentHandler):
    """The words of a Word file's paragraphs, a line for each."""

    NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"

    def __init__(self):
        super().__init__()
        self.out: list[str] = []
        self.in_text = 0
        self.started = False

    def startElementNS(self, name, qname, attrs):
        if name == (self.NS, "t"):
            self.in_text += 1
        elif name == (self.NS, "p"):
            if self.started:
                self.out.append("\n")
            self.started = True

    def endElementNS(self, name, qname):
        if name == (self.NS, "t"):
            self.in_text -= 1

    def characters(self, content):
        if self.in_text:
            self.out.append(content)


def _child() -> int:
    import resource

    resource.setrlimit(resource.RLIMIT_CPU, (SECONDS, SECONDS))
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))
    from defusedxml import sax

    handler = _WordText()
    try:
        with zipfile.ZipFile(io.BytesIO(sys.stdin.buffer.read())) as archive:
            info = archive.getinfo("word/document.xml")
            if info.file_size > PART_LIMIT:
                return 1
            # Read as a stream, each letter once: a small file can hold millions of
            # parts, or paragraphs inside paragraphs, and an emailed one is read by
            # itself (D-EMAIL-DOC).
            parser = sax.make_parser()
            parser.setFeature(feature_namespaces, True)
            parser.setContentHandler(handler)
            with archive.open(info) as part:
                parser.parse(part)
        sys.stdout.buffer.write("".join(handler.out).encode("utf-8", "replace"))
        sys.stdout.buffer.flush()
    except Exception:  # whatever an odd file raises: not read
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(_child())
