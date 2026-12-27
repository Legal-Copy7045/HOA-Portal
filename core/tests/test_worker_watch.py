"""D-JOB-FREED (owner 2026-12-27, a health alert about a hung weather job): a background job
that hangs is freed by the portal itself, and a service that trickles its answer hangs none."""

from __future__ import annotations

import http.client
import http.server
import io
import signal
import threading
import time
from unittest import mock

import pytest

from core import outbound, restart_window, worker_watch
from core.models import Heartbeat


class Calls(list):
    timer = None


@pytest.fixture
def ended():
    """What the watch does to the process, in order; nothing really ends."""
    calls = Calls()
    with (
        mock.patch.object(worker_watch.os, "kill", lambda _pid, sig: calls.append(sig)),
        mock.patch.object(worker_watch.os, "_exit", lambda code: calls.append(code)),
        mock.patch.object(worker_watch.time, "sleep", lambda _s: calls.append("wait")),
        mock.patch.object(worker_watch, "_up_minutes", return_value=1000),
        # Never a real one: it would end the tests' own process.
        mock.patch.object(worker_watch.threading, "Timer") as calls_timer,
    ):
        calls.timer = calls_timer
        yield calls


def _runs(*looks):
    return mock.patch("core.job_health.running", side_effect=list(looks))


@pytest.mark.django_db
def test_jobs_within_their_limit_are_left_alone(ended):
    with _runs([("helper_weather", 45), ("read_scanned_document", 200)]):
        assert worker_watch.look() is False
    assert ended == []


@pytest.mark.django_db
def test_a_hung_job_ends_the_worker_once_the_others_are_done(ended, caplog):
    hung = ("helper_weather", 46)
    with _runs([hung, ("late_fees", 1)], [hung, ("late_fees", 1)], [hung]):
        assert worker_watch.look() is True
    assert [r.action for r in caplog.records if r.message == "worker_watch.hung"] == [hung[0]]
    # Asked to stop first, so that no new job starts; then two waits, then the end.
    assert ended == [signal.SIGTERM, "wait", "wait", 1]
    # The worker's health check says it at the usual time if the worker does not come back.
    assert not Heartbeat.objects.filter(name=restart_window.DRAIN_BEAT).exists()


def test_a_database_that_never_answers_does_not_keep_the_worker(ended):
    """The end is set before the wait asks the database anything."""

    def asked():
        if ended:  # the wait's own question
            seconds, end, args = ended.timer.call_args.args
            assert seconds == restart_window.DRAIN_HUNG
            assert ended.timer.return_value.start.called
            end(*args)
        return ["a"], []

    with mock.patch.object(worker_watch, "hung_and_running", asked):
        worker_watch.look()
    assert ended == [signal.SIGTERM, "wait", 1, 1]


@pytest.mark.django_db
def test_the_wait_for_the_others_ends_too(ended):
    clock = iter([0, 0, restart_window.DRAIN_HUNG + 1])
    with (
        mock.patch("core.job_health.running", return_value=[("a", 90), ("late_fees", 1)]),
        mock.patch.object(worker_watch.time, "monotonic", lambda: next(clock)),
    ):
        assert worker_watch.look() is True
    assert ended == [signal.SIGTERM, "wait", 1]


@pytest.mark.django_db
def test_the_ended_workers_job_does_not_end_the_new_one(ended):
    """The ended worker's heartbeat stays fresh for minutes after Docker started the next."""
    with (
        mock.patch.object(worker_watch, "_up_minutes", return_value=0),
        mock.patch("core.job_health.running", return_value=[("helper_weather", 46)]),
    ):
        assert worker_watch.look() is False
    assert ended == []


def test_the_worker_starts_with_the_watch():
    from django.core.management import call_command

    with (
        mock.patch("core.worker_watch.start") as start,
        mock.patch("core.schedule.apply"),
        mock.patch("core.management.commands.run_worker.call_command") as worker,
    ):
        call_command("run_worker")
    assert start.called and worker.call_args.args[:2] == ("procrastinate", "worker")


def test_an_answer_is_read_whole_or_given_up_on():
    late = time.monotonic() + 60
    assert outbound.read_within(io.BytesIO(b"x" * 200_000), 1_000_000, late) == b"x" * 200_000
    assert outbound.read_within(io.BytesIO(b"abcdef"), 4, late) == b"abcd"

    class Trickle:
        def read1(self, _n):
            return b"."

    with pytest.raises(TimeoutError):
        outbound.read_within(Trickle(), 1_000_000_000, time.monotonic() + 0.05)


def test_an_answer_that_cannot_be_timed_is_not_read():
    answer = mock.Mock(**{"fileno.return_value": 5})
    with (
        mock.patch.object(outbound.os, "dup", side_effect=OSError("too many open files")),
        pytest.raises(OSError, match="too many"),
    ):
        outbound.read_within(answer, 10, time.monotonic() + 60)
    assert not answer.read1.called


@pytest.mark.parametrize("drip", [b"0", b"x"])
def test_a_chunked_answer_that_trickles_is_ended(drip):
    """One read of it waits for a whole chunk size, or trailer, however slowly it comes."""
    stop = threading.Event()

    class Slow(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            self.send_response(200)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            self.wfile.write(b"3\r\nabc\r\n" + (b"0\r\n" if drip == b"x" else b""))
            try:
                while not stop.wait(0.05):
                    self.wfile.write(drip)
            except OSError:
                pass

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Slow)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    began = time.monotonic()
    try:
        line = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        line.request("GET", "/")
        with line.getresponse() as answer, pytest.raises(TimeoutError):
            outbound.read_within(answer, 1000, time.monotonic() + 0.6)
        line.close()
        assert time.monotonic() - began < 4
    finally:
        stop.set()
        server.shutdown()
        server.server_close()
