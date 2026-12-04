"""Run the background worker's print-and-mail sends in a test: the request
only queues them (owner 2026-12-04), and the test transaction never commits,
so the queued job is run here by hand."""

from __future__ import annotations

from comms import service_send


def run_sends(mailing) -> dict | None:
    """Run the mailing's unfinished send as the worker would; its result."""
    send = service_send.pending(mailing)
    if send is None:
        return None
    return service_send.run(send.pk)
