"""Send through the print-and-mail service on the background worker (owner
2026-12-04: "can't tell if it's doing something or not"). Pressing Send
queues the letters for the worker and the page follows them ("Sending letter
3 of 5"); exactly once: a second press, a reload, a stopped worker or a
failure part way through never mails a letter twice. Fake PostGrid; fictional
data only."""

from __future__ import annotations

import datetime
import json

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import papermail, print_mail, service_send
from comms.models import (
    MailingEvent,
    ProviderMailing,
    ProviderPiece,
    ServiceSend,
    ServiceSendStep,
)
from comms.tests.test_print_mail import _case_copy, w  # noqa: F401  (fixture)
from comms.tests.worker import run_sends
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import features
from core.append_only import AppendOnlyError
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db
LETTERS = 5


def _everyone(w, n=LETTERS - 2):  # noqa: F811
    """A letter to every home: the fixture's two homes and ``n`` more."""
    for i in range(n):
        lot = LotFactory(street_address=f"{10 + i} Delta Way\nAnytown, PA 19380")
        make_member(lots=[lot], email=f"owner-d{i}@example.test")
    return papermail.create_mailing(
        actor=w["board"],
        defaults=papermail.source_defaults(),
        subject="Pool opening",
        body="The pool opens Saturday.",
        everyone=True,
        lot_id=None,
    )


def _press(client, w, mailing, **extra):  # noqa: F811
    return client.post(
        reverse("paper_mail_send", args=[mailing.pk]), {"category": w["postage"].pk, **extra}
    )


def _sends(mailing):
    with system_access("t"):
        return list(ServiceSend.objects.filter(mailing=mailing))


def _steps(send, kind=None):
    with system_access("t"):
        rows = ServiceSendStep.objects.filter(send=send)
        return list(rows.filter(kind=kind) if kind else rows)


def test_send_is_queued_not_sent_in_the_request(w, client):  # noqa: F811
    mailing = _everyone(w)
    client.force_login(w["board"])
    response = _press(client, w, mailing)
    assert response.status_code == 302 and response["Location"].endswith("#service")
    assert w["fake"].letters() == []  # nothing went to PostGrid in the request
    assert print_mail.provider_mailing(mailing) is None
    (send,) = _sends(mailing)
    assert (send.letters_total, send.pieces_total, send.provider) == (LETTERS, LETTERS, "postgrid")
    page = client.get(reverse("paper_mail_detail", args=[mailing.pk])).content.decode()
    assert 'data-state="queued"' in page and "Waiting for the background worker" in page
    assert reverse("paper_mail_send_status", args=[mailing.pk]) in page  # polled
    assert '<meta http-equiv="refresh" content="5">' in page  # without JavaScript
    assert "Send through PostGrid" not in page  # the button is gone while it runs
    assert run_sends(mailing)["state"] == "finished"
    assert len(w["fake"].letters()) == LETTERS
    page = client.get(reverse("paper_mail_detail", args=[mailing.pk])).content.decode()
    assert 'data-state="finished"' in page and "accepted 5 piece(s)" in page
    assert "data-poll" not in page and 'http-equiv="refresh"' not in page


def test_the_panel_counts_the_letters_as_they_go(w, client):  # noqa: F811
    mailing = _everyone(w)
    client.force_login(w["board"])
    _press(client, w, mailing)
    (send,) = _sends(mailing)
    url = reverse("paper_mail_send_status", args=[mailing.pk])
    seen = []
    real = w["fake"].__call__

    def watching(method, url_, data, headers, timeout):
        if method == "POST" and url_.endswith("/letters"):
            seen.append(service_send.status(send)["words"])
            panel = client.get(url).content.decode()
            assert 'data-state="sending"' in panel and "data-poll" in panel
        return real(method, url_, data, headers, timeout)

    from comms import postgrid

    postgrid.transport = watching
    service_send.run(send.pk)
    assert seen == [f"Sending letter {i} of {LETTERS} to PostGrid…" for i in range(1, 6)]
    after = client.get(url).content.decode()
    assert 'data-state="finished"' in after and "data-poll" not in after


def test_a_second_press_or_a_reload_never_sends_twice(w, client):  # noqa: F811
    mailing = _everyone(w)
    client.force_login(w["board"])
    _press(client, w, mailing)
    again = _press(client, w, mailing)  # double press / reloaded POST
    assert again.status_code == 302 and len(_sends(mailing)) == 1
    client.force_login(w["board2"])
    _press(client, w, mailing)  # another board member at the same time
    assert len(_sends(mailing)) == 1
    (send,) = _sends(mailing)
    service_send.run(send.pk)
    service_send.run(send.pk)  # the job run twice
    assert len(w["fake"].letters()) == LETTERS
    reply = _press(client, w, mailing)  # pressed again after it was sent
    assert len(_sends(mailing)) == 1 and len(w["fake"].letters()) == LETTERS
    assert reply.status_code == 302
    with system_access("t"):
        assert ProviderMailing.objects.filter(mailing=mailing).count() == 1
        assert MailingEvent.objects.filter(mailing=mailing).count() == 1


def test_a_worker_already_on_it_is_left_alone(w):  # noqa: F811
    """Another worker's session holds the send's lock: this run sends nothing."""
    import psycopg
    from django.db import connection

    from core import locks

    mailing = _everyone(w)
    send, _ = service_send.queue(mailing, actor=w["board"], category=w["postage"])
    other = psycopg.connect(**connection.get_connection_params())
    try:
        other.execute(
            "SELECT pg_advisory_lock(%s, %s)",
            [locks.table_key(ServiceSend), locks.row_key(send.pk)],
        )
        assert service_send.run(send.pk) == {"state": "busy"}
        assert w["fake"].letters() == []
    finally:
        other.close()  # the other worker's session ends: its lock goes
    assert service_send.run(send.pk)["state"] == "finished"


def test_a_stopped_worker_resumes_without_duplicates(w):  # noqa: F811
    """The worker dies after letter 3 was handed over but before it was
    recorded: the next run asks PostGrid again with the same idempotency key
    (PostGrid answers with the first order) and skips letters 1 and 2."""
    mailing = _everyone(w)
    send, _ = service_send.queue(mailing, actor=w["board"], category=w["postage"])
    real = w["fake"].__call__
    calls = {"n": 0}

    class WorkerDied(BaseException):
        pass

    def dying(method, url, data, headers, timeout):
        answer = real(method, url, data, headers, timeout)
        if method == "POST" and url.endswith("/letters"):
            calls["n"] += 1
            if calls["n"] == 3:
                raise WorkerDied  # the order exists at PostGrid, not yet recorded here
        return answer

    from comms import postgrid

    postgrid.transport = dying
    with pytest.raises(WorkerDied):
        service_send.run(send.pk)
    service_send._unlock(send.pk)  # a dead worker's session lock goes with it
    assert len(_steps(send, ServiceSendStep.ACCEPTED)) == 2
    assert service_send.status(send)["words"] == f"Sending letter 3 of {LETTERS} to PostGrid…"
    postgrid.transport = real
    assert service_send.run(send.pk)["state"] == "finished"
    orders = {c["headers"]["Idempotency-Key"] for c in w["fake"].letters()}
    assert len(w["fake"].orders) == LETTERS and len(orders) == LETTERS  # no second letter
    # letters 1 and 2 were not asked for again; letter 3 was, with its first key
    assert len(w["fake"].letters()) == LETTERS + 1
    with system_access("t"):
        row = ProviderMailing.objects.get(mailing=mailing)
        assert ProviderPiece.objects.filter(provider_mailing=row).count() == LETTERS


def test_the_service_unreachable_mid_batch_pauses_then_resumes(w):  # noqa: F811
    mailing = _everyone(w)
    send, _ = service_send.queue(mailing, actor=w["board"], category=w["postage"])
    real = w["fake"].__call__
    down = {"on": True}

    def flaky(method, url, data, headers, timeout):
        if (
            down["on"]
            and method == "POST"
            and url.endswith("/letters")
            and len(w["fake"].orders) >= 2
        ):
            return 503, b"{}"
        return real(method, url, data, headers, timeout)

    from comms import postgrid

    postgrid.transport = flaky
    with pytest.raises(service_send.SendInterrupted):
        service_send.run(send.pk, attempt=0)
    st = service_send.status(send)
    assert st["state"] == "waiting" and "tries again" in st["words"]
    assert not any(c["method"] == "DELETE" for c in w["fake"].calls)  # the two stay
    down["on"] = False
    assert service_send.run(send.pk, attempt=1)["state"] == "finished"
    assert len(w["fake"].orders) == LETTERS


def test_still_unreachable_at_the_last_try_cancels_and_records_nothing(w):  # noqa: F811
    mailing = _everyone(w)
    send, _ = service_send.queue(mailing, actor=w["board"], category=w["postage"])
    real = w["fake"].__call__

    def flaky(method, url, data, headers, timeout):
        if method == "POST" and url.endswith("/letters") and len(w["fake"].orders) >= 2:
            return 503, b"{}"
        return real(method, url, data, headers, timeout)

    from comms import postgrid

    postgrid.transport = flaky
    out = service_send.run(send.pk, attempt=service_send.MAX_ATTEMPTS - 1)
    assert out["state"] == "failed"
    st = service_send.status(send)
    assert st["state"] == "failed" and "canceled" in st["words"]
    assert sum(c["method"] == "DELETE" for c in w["fake"].calls) == 2
    assert print_mail.provider_mailing(mailing) is None
    ev = AuditEvent.objects.get(action="mailing.service_send_failed")
    assert ev.metadata["accepted"] == 2 and ev.metadata["cancelled"] == 2
    # Nothing is left waiting: Send works again.
    assert service_send.pending(mailing) is None


def test_a_refusal_mid_batch_cancels_and_says_why(w, client):  # noqa: F811
    mailing = _everyone(w)
    client.force_login(w["board"])
    _press(client, w, mailing)
    w["fake"].fail_letter_after = 2
    run_sends(mailing)
    page = client.get(reverse("paper_mail_detail", args=[mailing.pk])).content.decode()
    assert 'data-testid="service-send-error"' in page and "canceled" in page
    assert "Send through PostGrid" in page  # the form is back to try again
    assert print_mail.provider_mailing(mailing) is None


def test_all_or_nothing_is_still_refused_before_queuing(w, client):  # noqa: F811
    lot = LotFactory(street_address="100 Makebelieve Creek Drive")  # no town line: unreadable
    make_member(lots=[lot], email="owner-u@example.test")
    mailing = papermail.create_mailing(
        actor=w["board"],
        defaults=papermail.source_defaults(),
        subject="A letter to every owner (test)",
        body="Dear {owner_names},\n\nTest.",
    )
    client.force_login(w["board"])
    reply = _press(client, w, mailing)
    assert reply.status_code == 302
    assert _sends(mailing) == [] and w["fake"].letters() == []
    page = client.get(reverse("paper_mail_detail", args=[mailing.pk])).content.decode()
    assert "all of them together" in page


def test_permissions_and_scope_are_unchanged(w, client):  # noqa: F811
    _, _, mailing = _case_copy(w)
    auditor = make_member(roles=[Role.AUDITOR])
    for user in (w["owner_a"], w["owner_b"], auditor):
        client.force_login(user)
        assert _press(client, w, mailing).status_code in (403, 404)
        status = client.get(reverse("paper_mail_send_status", args=[mailing.pk]))
        assert status.status_code in (403, 404)
    assert _sends(mailing) == []
    client.force_login(w["manager"])  # the manager sends paper mail, as before
    assert _press(client, w, mailing).status_code == 302 and len(_sends(mailing)) == 1


def test_own_matter_is_refused_before_queuing(w, settings):  # noqa: F811
    board_home = LotFactory(street_address="3 Gamma Way\nAnytown, PA 19380")
    own_board = make_member(board=True, lots=[board_home])
    _, _, mailing = _case_copy(w, lot=board_home)
    with pytest.raises(print_mail.PrintMailError):
        service_send.queue(mailing, actor=own_board, category=w["postage"])
    assert _sends(mailing) == []


def test_the_worker_checks_again(w):  # noqa: F811
    """Switched off after Send was pressed: the worker refuses and sends nothing."""
    mailing = _everyone(w)
    send, _ = service_send.queue(mailing, actor=w["board"], category=w["postage"])
    features.set_feature("print_mail_service", False, actor=SYSTEM)
    assert service_send.run(send.pk)["state"] == "failed"
    assert w["fake"].letters() == []
    assert "switched off" in service_send.status(send)["words"]


def test_the_status_page_needs_a_send_and_the_feature(w, client):  # noqa: F811
    mailing = _everyone(w)
    client.force_login(w["board"])
    url = reverse("paper_mail_send_status", args=[mailing.pk])
    assert client.get(url).status_code == 404
    _press(client, w, mailing)
    assert client.get(url).status_code == 200
    features.set_feature("print_mail_service", False, actor=SYSTEM)
    assert client.get(url).status_code == 404


def test_audit_queued_then_sent_with_counts_only(w, client):  # noqa: F811
    mailing = _everyone(w)
    client.force_login(w["board"])
    _press(client, w, mailing)
    queued = AuditEvent.objects.get(action="mailing.service_queued")
    assert queued.metadata["letters"] == LETTERS and queued.metadata["pieces"] == LETTERS
    assert queued.metadata["provider"] == "postgrid"
    run_sends(mailing)
    sent = AuditEvent.objects.get(action="mailing.service_sent")
    assert sent.metadata["pieces"] == LETTERS and sent.actor_id == w["board"].pk
    text = json.dumps([queued.metadata, sent.metadata])
    assert "Delta Way" not in text and "Anytown" not in text


def test_a_stalled_send_is_queued_again(w, monkeypatch):  # noqa: F811
    mailing = _everyone(w)
    send, _ = service_send.queue(mailing, actor=w["board"], category=w["postage"])
    deferred = []
    monkeypatch.setattr(service_send, "defer", deferred.append)
    assert service_send.resume_stalled() == 0  # just pressed
    later = timezone.now() + datetime.timedelta(minutes=service_send.STALLED_MINUTES + 1)
    monkeypatch.setattr(timezone, "now", lambda: later)
    assert service_send.resume_stalled() == 1 and deferred == [send.pk]


def test_send_records_are_append_only(w):  # noqa: F811
    mailing = _everyone(w)
    send, _ = service_send.queue(mailing, actor=w["board"], category=w["postage"])
    service_send.run(send.pk)
    step = _steps(send)[0]
    with pytest.raises(AppendOnlyError):
        step.delete()
    with pytest.raises(AppendOnlyError):
        send.delete()


def test_send_by_mail_on_a_document_queues_too(w):  # noqa: F811
    """Part A's Send by paper mail goes through the same worker."""
    from comms import services as comms

    _, _, mailing = _case_copy(w)
    outcome, info = comms.send_if_service_ready(mailing.pk, actor=w["board"], background=True)
    assert outcome == "service_sending" and info["send_id"]
    assert w["fake"].letters() == []
    run_sends(mailing)
    assert len(w["fake"].letters()) == 1
