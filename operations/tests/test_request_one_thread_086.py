"""Owner 2026-12-08: one place for messages on an owner request. "The moment
a reply is sent from a board member, it should move to 'In Progress'." The
side card keeps only "Mark as resolved" (no note); "Ask the owner for more"
is gone; requests left "waiting" read as In progress."""

from __future__ import annotations

import pytest
from django.core import mail
from django.urls import reverse

from audit.models import AuditEvent
from comms import threads
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access
from core.workflow import WorkflowError
from operations import services
from operations.models import OwnerRequest, RequestState

pytestmark = pytest.mark.django_db


@pytest.fixture
def w():
    lot = LotFactory()
    return {
        "lot": lot,
        "owner": make_member(lots=[lot]),
        "board": make_member(board=True),
        "manager": make_member(roles=[Role.MANAGER]),
        "board_at_home": make_member(board=True, lots=[lot]),
    }


def _ask(w):
    return services.submit_request(
        lot=w["lot"], request_type="general", subject="Gate", description="?", actor=w["owner"]
    )


def _state(req) -> str:
    return OwnerRequest.objects.unscoped("t").get(pk=req.pk).state


@pytest.mark.parametrize("who", ["board", "manager"])
def test_a_staff_reply_moves_it_to_in_progress_with_history_and_audit(w, who):
    req = _ask(w)
    threads.post("request", req, body="We will look", actor=w[who])
    assert _state(req) == RequestState.IN_PROGRESS
    (event,) = AuditEvent.objects.filter(action="request.start", target_id=str(req.pk))
    assert event.actor_id == w[who].pk and event.metadata["to"] == "in_progress"
    history = services.OWNER_REQUEST.history(OwnerRequest.objects.unscoped("t").get(pk=req.pk))
    assert [e.action for e in history] == ["start"]
    assert OwnerRequest.objects.unscoped("t").get(pk=req.pk).first_response_at is not None


def test_an_internal_note_changes_nothing(w):
    req = _ask(w)
    threads.post("request", req, body="Note", internal=True, actor=w["board"])
    assert _state(req) == RequestState.SUBMITTED
    assert OwnerRequest.objects.unscoped("t").get(pk=req.pk).first_response_at is None


def test_an_owner_reply_changes_nothing(w):
    req = _ask(w)
    threads.post("request", req, body="More detail", actor=w["owner"])
    assert _state(req) == RequestState.SUBMITTED


def test_in_progress_stays_and_resolved_is_not_reopened_by_a_reply(w):
    req = _ask(w)
    threads.post("request", req, body="One", actor=w["board"])
    threads.post("request", req, body="Two", actor=w["board"])
    assert _state(req) == RequestState.IN_PROGRESS
    assert AuditEvent.objects.filter(action="request.start", target_id=str(req.pk)).count() == 1
    services.OWNER_REQUEST.apply(req, "resolve", actor=w["board"])
    threads.post("request", req, body="Three", actor=w["board"])
    assert _state(req) == RequestState.RESOLVED


def test_an_emailed_staff_reply_moves_it_too(w):
    """D181: a staff reply posted from email does what a typed one does."""
    req = _ask(w)
    threads.post_from_email("request", req, author=w["board"], body="By email", inbound_email=None)
    assert _state(req) == RequestState.IN_PROGRESS


def test_resolve_needs_no_note_and_emails_the_owner_a_link(
    w, client, django_capture_on_commit_callbacks
):
    req = _ask(w)
    client.force_login(w["manager"])
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(reverse("request_action", args=[req.pk, "resolve"]))
    assert response.status_code == 302
    assert _state(req) == RequestState.RESOLVED
    (msg,) = [m for m in mail.outbox if w["owner"].email in m.to]
    assert "marked" in msg.subject and "resolved" in msg.subject
    assert reverse("request_detail", args=[req.pk]) in msg.body
    assert "more information" not in msg.body
    # The owner reopens it (a note, as before).
    services.OWNER_REQUEST.apply(
        OwnerRequest.objects.unscoped("t").get(pk=req.pk),
        "reopen",
        actor=w["owner"],
        note="Still broken",
    )
    assert _state(req) == RequestState.IN_PROGRESS


def test_ask_the_owner_for_more_is_gone(w):
    req = _ask(w)
    assert "ask_owner" not in services.OWNER_REQUEST.transitions
    with pytest.raises(WorkflowError):
        services.OWNER_REQUEST.apply(req, "ask_owner", actor=w["board"], note="x")


def test_a_recused_board_member_neither_moves_nor_resolves_it(w, client):
    """D65: on their own home's request the board member is the owner side."""
    req = _ask(w)
    member = w["board_at_home"]
    acc = threads.access("request", req, member)
    assert not acc.post_internal
    with pytest.raises(WorkflowError):
        services.OWNER_REQUEST.apply(req, "resolve", actor=member)
    client.force_login(member)
    page = client.get(reverse("request_detail", args=[req.pk])).content.decode()
    # Shown disabled with the own-matter note (D65), never offered.
    assert reverse("request_action", args=[req.pk, "resolve"]) not in page
    client.post(reverse("request_action", args=[req.pk, "resolve"]))
    assert _state(req) == RequestState.SUBMITTED


def test_old_waiting_requests_read_as_in_progress(w, client):
    req = _ask(w)
    with system_access("t"):
        OwnerRequest.objects.filter(pk=req.pk).update(state=RequestState.WAITING)
    for user in (w["owner"], w["board"]):
        client.force_login(user)
        page = client.get(reverse("request_detail", args=[req.pk])).content.decode()
        assert "Waiting on you" not in page and "Waiting on the owner" not in page
        assert "In progress" in page
    # A staff reply moves it to In progress for real; resolve still works.
    threads.post("request", req, body="Reply", actor=w["board"])
    assert _state(req) == RequestState.IN_PROGRESS


def test_the_owner_page_has_no_waiting_for_you(w, client):
    req = _ask(w)
    threads.post("request", req, body="Can you add a photo?", actor=w["board"])
    client.force_login(w["owner"])
    page = client.get(reverse("request_detail", args=[req.pk])).content.decode()
    assert "Can you add a photo?" in page
    assert "asked you for more" not in page
