"""The scan reader's own container (D-SCAN-READER, #558 item 1): people's PDF
files are opened by outside programs only where there is no key and no
network, and nothing it answers is trusted."""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess  # nosec B404 - fixed commands
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from community import scantext
from core import pdf_reader
from core.tests.script_env import loader_env
from core.tests.test_image_pins import load_compose

ROOT = Path(__file__).resolve().parents[2]
SCAN = b"%PDF-1.4 fictional scan"


@pytest.fixture
def place():
    """A short folder: a Unix socket's path may have about 100 letters."""
    with tempfile.TemporaryDirectory(prefix="sr-") as folder:
        yield folder


@pytest.fixture
def server(place):
    return pdf_reader._Server(os.path.join(place, "r.sock"))


@pytest.fixture
def reader(server):
    address = server.server_address
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
    thread.start()
    yield address
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.fixture
def programs(monkeypatch):
    """OCRmyPDF and Ghostscript, replaced: what they were given, and files."""
    seen = []

    def run(args, *, cwd, timeout, gone=lambda: False):
        data = Path(cwd, "in.pdf").read_bytes()
        seen.append((args, data))
        if data == b"junk":
            return 7
        if args[0] == "ocrmypdf":
            Path(cwd, "text.txt").write_bytes(b"Page one\fPage two\f")
            Path(cwd, "out.pdf").write_bytes(b"%PDF-1.7 with text")
        else:
            Path(cwd, "page.png").write_bytes(b"\x89PNG" + data)
        return 0

    monkeypatch.setattr(pdf_reader, "run", run)
    return seen


def test_a_scan_is_read_and_drawn_over_the_socket(reader, programs):
    assert pdf_reader.ping(reader)
    big = b"%PDF" + b"x" * (3 * pdf_reader.CHUNK)  # more than one piece
    text, copy = pdf_reader.read_text(big, limit=1000, address=reader)
    assert text == b"Page one\fPage two\f" and copy == b"%PDF-1.7 with text"
    assert programs[0][1] == big
    assert pdf_reader.read_text(SCAN, limit=5, address=reader)[1] is None  # too large to keep
    assert pdf_reader.draw_page(SCAN, 3, as_seen=True, address=reader) == b"\x89PNG" + SCAN
    args = programs[-1][0]
    assert "-dFirstPage=3" in args and "-dUseCropBox" in args and "-dSAFER" in args


def test_a_file_the_program_gave_up_on_is_told_from_no_answer(reader, programs, place):
    with pytest.raises(pdf_reader.Unreadable) as refused:
        pdf_reader.read_text(b"junk", limit=1000, address=reader)
    assert refused.value.code == 7
    with pytest.raises(pdf_reader.ReaderAway):
        pdf_reader.read_text(SCAN, limit=1000, address=os.path.join(place, "none.sock"))
    assert not pdf_reader.ping(os.path.join(place, "none.sock"))


def test_too_many_at_once_are_refused_and_the_places_come_back(
    reader, server, programs, monkeypatch
):
    waiting, go = threading.Semaphore(0), threading.Event()
    real = pdf_reader.run

    def slow(*args, **kw):
        waiting.release()
        go.wait(20)
        return real(*args, **kw)

    monkeypatch.setattr(pdf_reader, "run", slow)
    got = []
    askers = [
        threading.Thread(target=lambda: got.append(pdf_reader.draw_page(SCAN, 1, address=reader)))
        for _ in range(pdf_reader.MAX_AT_ONCE)
    ]
    for asker in askers:
        asker.start()
    for _ in askers:
        assert waiting.acquire(timeout=20)
    with pytest.raises(pdf_reader.ReaderAway, match="busy"):
        pdf_reader.draw_page(SCAN, 1, address=reader)
    assert pdf_reader.ping(reader)  # the health check still answers
    go.set()
    for asker in askers:
        asker.join()
    assert len(got) == pdf_reader.MAX_AT_ONCE
    # The answer reaches the asker a moment before its place is given back (#814): every
    # place comes back by itself, then the next page is drawn.
    for _ in range(pdf_reader.MAX_AT_ONCE):
        assert server.places.acquire(timeout=20)
    server.places.release(pdf_reader.MAX_AT_ONCE)
    assert pdf_reader.draw_page(SCAN, 1, address=reader)


@pytest.mark.parametrize(
    ("answer", "kind"),
    [
        (b"", pdf_reader.ReaderError),
        (b"not json\n", pdf_reader.ReaderError),
        (b"[1]\n", pdf_reader.ReaderError),
        (b"[" * 4000 + b"\n", pdf_reader.ReaderError),
        (b"x" * 9000, pdf_reader.ReaderError),
        (b'{"sizes": [1, 1]}\nab', pdf_reader.ReaderError),
        (b'{"sizes": [99999999999]}\n', pdf_reader.ReaderError),
        (b'{"sizes": [-1]}\n', pdf_reader.ReaderError),
        (b'{"sizes": [true]}\nx', pdf_reader.ReaderError),
        (b'{"sizes": [50]}\n\x89PNG', pdf_reader.ReaderError),
        (b'{"code": "x"}\n', pdf_reader.ReaderError),
        (b'{"sizes": [4]}\nGIF8', pdf_reader.Unreadable),
    ],
    ids=[
        "nothing",
        "not json",
        "a list",
        "nested",
        "too long a line",
        "a part too many",
        "too large",
        "below nothing",
        "not a number",
        "cut off",
        "a code that is none",
        "not a picture",
    ],
)
def test_nothing_the_reader_answers_is_trusted(place, answer, kind):
    address = os.path.join(place, "bad.sock")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listening:
        listening.bind(address)
        listening.listen(1)

        def once():
            conn, _ = listening.accept()
            with conn:
                conn.recv(65536)
                conn.sendall(answer)

        thread = threading.Thread(target=once)
        thread.start()
        with pytest.raises(kind):
            pdf_reader.draw_page(SCAN, 1, address=address)
        thread.join()


@pytest.mark.parametrize(
    "request_line",
    [
        {"do": "shell", "size": 0},
        {"do": "picture", "size": 0, "number": "1; rm"},
        {"do": "text", "size": 0},
        {"do": "text", "size": 10**12, "limit": 1},
        {"do": "ping"},
    ],
    ids=["another job", "a page that is no number", "no limit", "too large", "no size"],
)
def test_the_container_does_only_its_jobs(reader, programs, request_line):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(20)
        conn.connect(reader)
        conn.sendall(json.dumps(request_line).encode() + b"\n")
        assert "error" in json.loads(conn.makefile("rb").readline())
    assert programs == []


def test_an_answer_that_trickles_in_never_holds_the_worker(place, monkeypatch):
    """One byte now and then keeps every single wait short; the whole has an end too."""
    monkeypatch.setattr(pdf_reader, "IMAGE_TIMEOUT", 0.5)
    monkeypatch.setattr(pdf_reader, "ANSWER_GRACE", 0.5)
    monkeypatch.setitem(pdf_reader._ask.__kwdefaults__, "grace", 0.5)
    address = os.path.join(place, "slow.sock")
    done = threading.Event()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listening:
        listening.bind(address)
        listening.listen(1)

        def drip():
            conn, _ = listening.accept()
            with conn:
                conn.recv(65536)
                while not done.wait(0.05):
                    try:
                        conn.sendall(b" ")
                    except OSError:
                        return

        thread = threading.Thread(target=drip)
        thread.start()
        began = time.monotonic()
        with pytest.raises(pdf_reader.ReaderError):
            pdf_reader.draw_page(SCAN, 1, address=address)
        assert time.monotonic() - began < 10
        done.set()
        thread.join()


def test_a_program_is_stopped_with_all_it_started(tmp_path):
    marker = tmp_path / "pid"
    args = ["sh", "-c", f"sleep 300 & echo $! > {marker}; wait"]

    def ended():
        try:
            state = Path(f"/proc/{int(marker.read_text())}/stat").read_text()
        except (FileNotFoundError, ProcessLookupError):  # the second: it ended while being read
            return True
        return state.rsplit(")", 1)[1].split()[0] == "Z"

    for kw in ({"timeout": 0.5}, {"timeout": 60, "gone": marker.exists}):
        marker.unlink(missing_ok=True)
        with pytest.raises(pdf_reader.ReaderError):
            pdf_reader.run(args, cwd=str(tmp_path), **kw)
        for _ in range(100):
            if ended():
                break
            time.sleep(0.05)
        assert ended()


def test_a_worker_that_hung_up_ends_its_reading(reader, monkeypatch):
    told = threading.Event()

    def run(args, *, cwd, timeout, gone):
        assert not gone()
        until = time.monotonic() + 20
        started.set()
        while time.monotonic() < until and not gone():
            time.sleep(0.02)
        if gone():
            told.set()
        return 1

    started = threading.Event()
    monkeypatch.setattr(pdf_reader, "run", run)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.connect(reader)
        conn.sendall(b'{"do": "text", "size": 4, "limit": 9}\n%PDF')
        assert started.wait(20)
    assert told.wait(20)


def test_a_program_gets_none_of_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("CREDENTIALS_KEK", "TESTONLY")
    out = tmp_path / "env"
    assert pdf_reader.run(["sh", "-c", f"env > {out}"], cwd=str(tmp_path), timeout=20) == 0
    assert "TESTONLY" not in out.read_text() and "OMP_THREAD_LIMIT=1" in out.read_text()


def test_the_container_starts_without_the_portal(place):
    """No Django, no settings, no key: only the standard library is loaded."""
    code = (
        "import sys; from core import pdf_reader; "
        "bad = [m for m in sys.modules if m.split('.')[0] in ('django', 'environ', 'community')]; "
        "sys.exit(len(bad))"
    )
    env = {**loader_env(), "PATH": os.environ["PATH"]}  # what this Python needs to start
    subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, check=True)  # noqa: S603  # nosec B603
    asked = subprocess.run(  # nosec B603
        [sys.executable, "-m", "core.pdf_reader", "ping"],
        cwd=ROOT,
        env={**env, "SCAN_READER_SOCKET": os.path.join(place, "none.sock")},
        check=False,
    )
    assert asked.returncode == 1  # unhealthy while nobody listens


# --- The portal's side ----------------------------------------------------------------------


def test_production_never_opens_a_scan_in_the_worker(settings, programs):
    settings.SCAN_READER_SOCKET, settings.SCAN_READER_LOCAL = "", False
    with pytest.raises(scantext.ScanTextError, match="tried again later"):
        scantext.tesseract(SCAN)
    with pytest.raises(pdf_reader.ReaderError):  # not "can't be drawn": tried again
        scantext.page_image(SCAN, 1)
    assert programs == []
    text = (ROOT / "core" / "settings" / "production.py").read_text()
    assert re.search(r"^SCAN_READER_LOCAL = False$", text, re.M)


def test_the_portal_reads_through_the_socket(settings, reader, programs):
    settings.SCAN_READER_SOCKET, settings.SCAN_READER_LOCAL = reader, False
    pages, searchable = scantext.tesseract(SCAN)
    assert pages == ["Page one", "Page two"] and searchable.startswith(b"%PDF")
    assert scantext.page_image(SCAN, 1).startswith(b"\x89PNG")
    assert scantext.page_image(b"junk", 1) is None
    with pytest.raises(scantext.ScanTextError, match="code 7"):
        scantext.tesseract(b"junk")


# --- The compose file -----------------------------------------------------------------------


@pytest.mark.parametrize("overlay", [False, True], ids=["alone", "with the server's file"])
def test_the_reader_has_no_key_no_network_and_no_other_folder(overlay):
    base = load_compose("docker-compose.yml")
    spec = {**base["x-app"], **base["services"]["scan-reader"]}
    if overlay:
        assert "scan-reader" not in load_compose("docker-compose.tunnel.yml")["services"]
    assert spec["environment"] == {"SCAN_READER_SOCKET": "/run/scan-reader/reader.sock"}
    assert spec["network_mode"] == "none"
    assert not {"ports", "networks", "env_file", "secrets", "privileged", "cap_add"} & set(spec)
    assert spec["volumes"] == ["scan-reader:/run/scan-reader"]
    assert spec["read_only"] is True and spec["cap_drop"] == ["ALL"]
    assert spec["user"] == "10001:10001" and "no-new-privileges:true" in spec["security_opt"]
    assert spec["mem_limit"] and spec["pids_limit"] and spec["init"] is True
    assert spec["command"] == ["python", "-m", "core.pdf_reader", "serve", "alone"]


def test_only_the_worker_shares_the_readers_folder():
    base = load_compose("docker-compose.yml")
    using = {
        name: [v for v in spec.get("volumes") or [] if str(v).startswith("scan-reader:")]
        for name, spec in base["services"].items()
    }
    assert {n for n, v in using.items() if v} == {"worker", "scan-reader"}
    assert using["worker"] == ["scan-reader:/run/scan-reader:ro"]
    worker = base["services"]["worker"]["environment"]
    assert worker["SCAN_READER_SOCKET"] == "/run/scan-reader/reader.sock"
    options = base["volumes"]["scan-reader"]["driver_opts"]
    assert options["type"] == "tmpfs"  # in memory: the socket, never a file kept
    assert {"mode=0700", "uid=10001", "noexec"} <= set(options["o"].split(","))
