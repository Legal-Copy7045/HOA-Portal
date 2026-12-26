"""The scan reader: the outside programs that open people's PDF files
(D-SCAN-READER, #558 item 1).

OCRmyPDF, Tesseract and Ghostscript are large programs fed with files other
people made. In production they run in a small container of their own
(``scan-reader`` in docker-compose.yml): no network, no keys, no database, no
settings. The worker, which holds the portal's keys, hands a file over a Unix
socket and gets back only text, a PDF or a picture, each with a size limit.

The standard library only, with ``core.child_env`` the one module of ours (it
needs nothing else either): the container starts
this file with ``python -m core.pdf_reader serve alone`` and never loads Django.

One request per connection. Both ways: one line of JSON, then the bytes whose
lengths that line gives.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import select
import shutil
import signal
import socket
import socketserver
import struct
import subprocess  # nosec B404: fixed argument lists, no shell (see run)
import sys
import tempfile
import threading
import time

from core.child_env import child_env

log = logging.getLogger(__name__)

OCR_TIMEOUT = 45 * 60  # seconds for OCRmyPDF on the whole file
IMAGE_TIMEOUT = 60
IMAGE_DPI = 110
ANSWER_GRACE = 120  # the worker waits this much longer than the program may take
TRANSFER_TIMEOUT = 60  # one read or write that stands still this long is given up
MAX_LINE = 4096
MAX_FILE = 512 * 1024 * 1024  # above any upload limit; the caller sends its own, lower one
MAX_TEXT = 32 * 1024 * 1024
MAX_PICTURE = 8 * 1024 * 1024  # a Letter page is under 1 MB
SWEEPS = 20  # a program that keeps starting others is stopped in this many rounds
MAX_AT_ONCE = 4  # the worker does two jobs at once; more means abandoned ones
CHUNK = 1024 * 1024
PNG = b"\x89PNG"
BUSY = "busy"


class ReaderError(Exception):
    """The reading did not take place (no reader, no answer, out of time):
    worth trying again."""


class ReaderAway(ReaderError):
    """Nobody listens, every place is taken, or the reader stopped before it answered:
    nothing to do with the file (the programs that read it run apart from the reader)."""


class Unreadable(Exception):
    """The program looked at the file and gave up; ``code`` is its exit code."""

    def __init__(self, code: int):
        super().__init__(f"code {code}")
        self.code = code


# --- The programs ------------------------------------------------------------------------


def tools_ready() -> bool:
    return all(shutil.which(name) for name in ("ocrmypdf", "tesseract", "gs"))


PR_SET_DUMPABLE = 4  # linux/prctl.h


def shut_out_children() -> None:
    """The programs run as this process's own user, so one a crafted PDF took
    over could read its memory and environment from ``/proc``. A process
    marked not dumpable keeps both from every other process of that user; a
    program it starts gets the clean environment below (#432 EXP-001)."""
    import ctypes

    with contextlib.suppress(OSError, AttributeError):
        ctypes.CDLL(None, use_errno=True).prctl(PR_SET_DUMPABLE, 0, 0, 0, 0)


def run(args: list[str], *, cwd: str, timeout: float, gone=lambda: False) -> int:
    """Run one program to its end and return its exit code. Out of time, or
    nobody waiting any more (``gone``), stops it and all it started."""
    shut_out_children()
    # When memory runs out, the program is stopped and the reading fails, never the
    # process that asked for it (#432 EXP-002).
    choom = shutil.which("choom")
    if choom:
        args = [choom, "-n", "1000", "--", *args]
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "TMPDIR": cwd,
        "HOME": cwd,
        "OMP_THREAD_LIMIT": "1",  # Tesseract: one thread, the server is shared
        "LANG": "C.UTF-8",
    }
    until = time.monotonic() + timeout
    # A fixed program (ocrmypdf or gs found on PATH) and arguments the code builds; no shell.
    proc = subprocess.Popen(  # noqa: S603  # nosec B603
        args,
        cwd=cwd,
        env=child_env(env),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        while True:
            with contextlib.suppress(subprocess.TimeoutExpired):
                return proc.wait(timeout=1)
            if time.monotonic() > until:
                raise ReaderError("out of time")
            if gone():
                raise ReaderError("nobody is waiting")
    finally:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()


def _parents() -> dict[int, int]:
    """Every running process and the one that started it, from ``/proc``."""
    found = {}
    for name in os.listdir("/proc"):
        if name.isdigit():
            with contextlib.suppress(OSError, ValueError, IndexError):
                with open(f"/proc/{name}/stat", encoding="utf-8", errors="replace") as fh:
                    state, parent = fh.read().rpartition(")")[2].split()[:2]
                # Ended already, unless a thread of it still runs without its first one.
                if state != "Z" or len(os.listdir(f"/proc/{name}/task")) > 1:
                    found[int(name)] = int(parent)
    return found


def leftovers(parents: dict[int, int], me: int) -> set[int]:
    """The processes of this container that no request started any more: all but
    this one, the container's first one, and what was started from outside the
    container (the health check), whose first process has no parent in here."""
    keep = {1}
    while me and me not in keep:  # this process and whatever started it
        keep.add(me)
        me = parents.get(me, 0)
    out = set()
    for pid in set(parents) - keep:
        first, seen = pid, {pid}
        while parents.get(first, 0) and parents[first] not in seen:
            first = parents[first]
            seen.add(first)
        if first == 1:
            out.add(pid)
    return out


def clear_leftovers() -> int:
    """Stop what a request left running (#589 item 2): a program that a crafted PDF took
    over can move to a session of its own and outlive its request. Only in the container
    (``serve alone``), where every other process belongs to a finished request."""
    stopped = set()
    for _ in range(SWEEPS):
        left = leftovers(_parents(), os.getpid())
        if not left:
            break
        for pid in left:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGKILL)
        stopped |= left
        time.sleep(0.02)
    if stopped:
        log.warning("stopped %d programs a request left running", len(stopped))
    return len(stopped)


def make_text(folder: str, *, limit: int, gone=lambda: False) -> tuple[str, str | None]:
    """OCRmyPDF on ``in.pdf`` of ``folder``: the paths of the text (pages
    parted by a form feed) and of the searchable PDF, None when that one is
    larger than ``limit``. Tesseract, English, one job; pages that already
    have text keep it; the page pictures are left as they are."""
    src, out, side = (os.path.join(folder, n) for n in ("in.pdf", "out.pdf", "text.txt"))
    options = ["--quiet", "--skip-text", "--output-type", "pdf", "--jobs", "1", "-l", "eng"]
    code = run(
        ["ocrmypdf", *options, "--sidecar", side, src, out],
        cwd=folder,
        timeout=OCR_TIMEOUT,
        gone=gone,
    )
    if code != 0 or not os.path.exists(side) or os.path.getsize(side) > MAX_TEXT:
        raise Unreadable(code)
    fits = os.path.exists(out) and os.path.getsize(out) <= limit
    return side, out if fits else None


def make_picture(folder: str, *, number: int, as_seen: bool, gone=lambda: False) -> str:
    """The path of one page of ``in.pdf`` as a grayscale PNG (Ghostscript).
    ``as_seen``: only the page's crop box, at one point per PDF unit."""
    src, out = os.path.join(folder, "in.pdf"), os.path.join(folder, "page.png")
    code = run(
        [
            "gs",
            "-q",
            "-dSAFER",
            "-dBATCH",
            "-dNOPAUSE",
            "-sDEVICE=pnggray",
            f"-r{IMAGE_DPI}",
            *(("-dUseCropBox", "-dNoUserUnit") if as_seen else ()),
            f"-dFirstPage={int(number)}",
            f"-dLastPage={int(number)}",
            f"-sOutputFile={out}",
            src,
        ],
        cwd=folder,
        timeout=IMAGE_TIMEOUT,
        gone=gone,
    )
    if code != 0 or not os.path.exists(out) or os.path.getsize(out) > MAX_PICTURE:
        raise Unreadable(code)
    return out


# --- What the worker calls ---------------------------------------------------------------


def read_text(data: bytes, *, limit: int, address: str = "") -> tuple[bytes, bytes | None]:
    """(the text, the searchable PDF or None) of a scan. ``address``: the
    reader's socket; without one the programs run here."""
    if address:
        text, copy = _ask(
            address,
            {"do": "text", "limit": limit},
            data,
            most=(MAX_TEXT, limit),
            timeout=OCR_TIMEOUT,
        )
        return text, copy or None
    with _folder(data) as folder:
        text, copy = make_text(folder, limit=limit)
        return _bytes(text), _bytes(copy) if copy else None


def draw_page(data: bytes, number: int, *, as_seen: bool = False, address: str = "") -> bytes:
    """One page as a PNG picture."""
    if address:
        (picture,) = _ask(
            address,
            {"do": "picture", "number": int(number), "as_seen": bool(as_seen)},
            data,
            most=(MAX_PICTURE,),
            timeout=IMAGE_TIMEOUT,
        )
    else:
        with _folder(data) as folder:
            picture = _bytes(make_picture(folder, number=number, as_seen=as_seen))
    if not picture.startswith(PNG):
        raise Unreadable(0)
    return picture


def ping(address: str) -> bool:
    try:
        _ask(address, {"do": "ping"}, b"", most=(), timeout=0, grace=5)
    except (ReaderError, Unreadable):
        return False
    return True


@contextlib.contextmanager
def _folder(data: bytes):
    with tempfile.TemporaryDirectory(prefix="pdf-reader-") as folder:
        with open(os.path.join(folder, "in.pdf"), "wb") as fh:
            fh.write(data)
        yield folder


def _bytes(path: str) -> bytes:
    with open(path, "rb") as fh:
        return fh.read()


def _ask(address: str, what: dict, data: bytes, *, most, timeout, grace=ANSWER_GRACE) -> list:
    """Send one request; the parts of the answer. The answer comes from the
    process that opened a stranger's file, so nothing in it is trusted: at
    most ``most`` bytes for each part, only the parts asked for, and all of
    it by one moment: an answer that trickles in never holds the worker."""
    until = time.monotonic() + timeout + grace
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(min(grace, TRANSFER_TIMEOUT))
            try:
                conn.connect(address)
            except OSError as exc:
                raise ReaderAway("not running") from exc
            conn.sendall(json.dumps({**what, "size": len(data)}).encode() + b"\n")
            # A refusal can come while the file is still on its way: it is read below.
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                conn.sendall(data)
            answer = _Answer(conn, until)
            head = _parsed(answer.line())
            if "code" in head:
                raise Unreadable(_number(head["code"], -(2**31), 2**31))
            if head.get("error") == BUSY:
                raise ReaderAway(BUSY)
            sizes = head.get("sizes")
            if not isinstance(sizes, list) or len(sizes) != len(most):
                raise ReaderError(
                    "refused"
                )  # its words are never logged: a file may have written them
            return [
                answer.exactly(_number(size, 0, top)) for size, top in zip(sizes, most, strict=True)
            ]
    except (OSError, ValueError, RecursionError) as exc:
        raise ReaderError(type(exc).__name__) from exc


class _Answer:
    """What the reader sends, read up to one moment and never past it."""

    def __init__(self, conn: socket.socket, until: float):
        self.conn, self.until, self.kept = conn, until, bytearray()
        self.begun = False  # something of the answer came

    def _more(self) -> None:
        left = self.until - time.monotonic()
        if left <= 0:
            raise ReaderError("out of time")
        self.conn.settimeout(left)
        try:
            chunk = self.conn.recv(CHUNK)
        except ConnectionError:
            chunk = b""
        if not chunk:
            # A reader that is there always answers, if only with why not (#618).
            raise ReaderError("the answer was cut off") if self.begun else ReaderAway("stopped")
        self.begun = True
        self.kept += chunk

    def line(self) -> bytes:
        while b"\n" not in self.kept[: MAX_LINE + 1]:
            if len(self.kept) > MAX_LINE:
                raise ReaderError("no answer")
            self._more()
        return self.exactly(self.kept.index(b"\n") + 1)

    def exactly(self, size: int) -> bytes:
        while len(self.kept) < size:
            self._more()
        part = bytes(self.kept[:size])
        del self.kept[:size]
        return part


def _parsed(line: bytes) -> dict:
    if not line.endswith(b"\n"):
        raise ReaderError("no answer")
    found = json.loads(line)
    if not isinstance(found, dict):
        raise ReaderError("not an answer")
    return found


def _number(value, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ReaderError("a size or code out of range")
    return value


# --- The container's side ----------------------------------------------------------------


class _Request(socketserver.StreamRequestHandler):
    timeout = TRANSFER_TIMEOUT

    def handle(self):
        try:
            what = _parsed(self.rfile.readline(MAX_LINE + 1))
            size = _number(what.get("size"), 0, MAX_FILE)
            if what.get("do") == "ping":
                self._answer({"sizes": []})
                return
            if self.server.alone and self._from_inside():
                raise ReaderError("a request from inside the container")
            if not self.server.places.acquire(blocking=False):
                self._answer({"error": BUSY})
                return
            try:
                with self.server.one_more():
                    self._work(what, size)
            finally:
                self.server.places.release()
        except Unreadable as exc:
            self._answer({"code": exc.code})
        except ReaderError as exc:
            log.warning("request given up: %s", exc)
            self._answer({"error": str(exc)})
        except Exception as exc:  # the type only, never content
            log.warning("request failed: %s", type(exc).__name__)
            self._answer({"error": type(exc).__name__})

    def _from_inside(self) -> bool:
        """The other end runs in this container: a program a crafted PDF took over, which could
        put the clean-up off by keeping a request open (#615). Linux gives the number of a
        process outside the container as 0. The health check only asks ``ping``."""
        size = struct.calcsize("3i")
        found = self.connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, size)
        return struct.unpack("3i", found)[0] != 0

    def _work(self, what: dict, size: int) -> None:
        with tempfile.TemporaryDirectory(prefix="pdf-reader-") as folder:
            with open(os.path.join(folder, "in.pdf"), "wb") as fh:
                left = size
                while left:
                    chunk = self.rfile.read(min(left, CHUNK))
                    if not chunk:
                        raise ReaderError("the file was cut off")
                    fh.write(chunk)
                    left -= len(chunk)
            if what.get("do") == "text":
                limit = _number(what.get("limit"), 0, MAX_FILE)
                paths = make_text(folder, limit=limit, gone=self._gone)
            elif what.get("do") == "picture":
                number = _number(what.get("number"), 1, 100_000)
                seen = what.get("as_seen") is True
                paths = (make_picture(folder, number=number, as_seen=seen, gone=self._gone),)
            else:
                raise ReaderError("not a request")
            self._send(paths)

    def _send(self, paths) -> None:
        sizes = [os.path.getsize(p) if p else 0 for p in paths]
        self._answer({"sizes": sizes})
        for path in paths:
            if path:
                with open(path, "rb") as fh:
                    shutil.copyfileobj(fh, self.wfile, CHUNK)

    def _answer(self, head: dict) -> None:
        with contextlib.suppress(OSError):
            self.wfile.write(json.dumps(head).encode() + b"\n")

    def _gone(self) -> bool:
        """The worker hung up (it was restarted): nobody waits for this."""
        try:
            ready, _, _ = select.select([self.connection], [], [], 0)
            return bool(ready) and self.connection.recv(1, socket.MSG_PEEK) == b""
        except OSError:
            return True


class _Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    request_queue_size = 8

    def __init__(self, address: str, *, alone: bool = False):
        self.places = threading.BoundedSemaphore(MAX_AT_ONCE)
        self.alone = alone  # nothing else runs here: the container
        self.turn, self.working = threading.Lock(), 0
        with contextlib.suppress(FileNotFoundError):
            os.unlink(address)  # left by the container before this one
        super().__init__(address, _Request)
        os.chmod(address, 0o600)

    @contextlib.contextmanager
    def one_more(self):
        """One request at work. After the last one, before the next begins, what any of
        them left running is stopped."""
        with self.turn:
            self.working += 1
        try:
            yield
        finally:
            with self.turn:
                self.working -= 1
                if self.alone and not self.working:
                    clear_leftovers()


def main(args: list[str]) -> int:
    address = os.environ.get("SCAN_READER_SOCKET", "")
    if args not in (["serve"], ["serve", "alone"], ["ping"]) or not address:
        print("usage: SCAN_READER_SOCKET=<path> python -m core.pdf_reader serve [alone]|ping")
        return 2
    if args == ["ping"]:
        return 0 if ping(address) else 1
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if not tools_ready():
        log.error("ocrmypdf, tesseract or gs is not installed")
        return 1
    shut_out_children()
    with _Server(address, alone="alone" in args) as server:
        log.info("scan reader ready")
        server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
