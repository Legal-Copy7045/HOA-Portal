"""D186 (0.86.0, owner 2026-12-08): topic-address mail from an unknown sender
stays in Other email; a reviewer moves it to the topic address it was sent to
with one click: audited, only to an active topic address in its To or Cc,
only once. Fictional data only."""

from __future__ import annotations

import pytest
from django.urls import reverse

from audit.models import AuditEvent
from comms import inbox_topic_move, inbox_ui
from comms.models import InboxAction, InboxActionKind, InboxHold, InboxTopicAddress, InboxTopicKind
from comms.tests.test_inbox_receiving import (  # noqa: F401 - the fixture
    DOMAIN,
    raw_email,
    receive,
    setup,
)
from community.models import Role
from community.tests.factories import make_member
from core.scoping import system_access

pytestmark = pytest.mark.django_db

STRANGER = "promo@shop.example"


@pytest.fixture
def w(setup):  # noqa: F811 - the receiving tests' set-up
    return setup


def _ids(user, tab):
    return {e.pk for e in inbox_ui.tab_rows(user, tab)}


def _finance():
    with system_access("test"):
        return InboxTopicAddress.objects.get(local_part="finance")


def test_unknown_sender_to_a_topic_stays_in_other_email_only(w):
    email = receive(raw_email(to=f"finance@{DOMAIN}", sender=STRANGER))
    assert email.hold == InboxHold.OTHER
    assert email.pk in _ids(w["board"], "other")
    assert email.pk not in _ids(w["board"], "t-finance")


def test_one_click_moves_it_to_the_topic_it_was_sent_to(w, client):
    email = receive(raw_email(to=f"finance@{DOMAIN}", sender=STRANGER))
    client.force_login(w["board"])
    page = client.get(reverse("inbox_email", args=[email.pk])).content.decode()
    assert 'data-testid="move-topic-finance"' in page
    assert 'data-testid="move-topic-arc"' not in page  # not in its To or Cc
    response = client.post(reverse("inbox_move_topic", args=[email.pk]), {"topic": _finance().pk})
    assert response.status_code == 302
    assert email.pk in _ids(w["board"], "t-finance")
    assert email.pk not in _ids(w["board"], "other")
    (event,) = AuditEvent.objects.filter(action="inbox.moved_to_topic")
    assert event.metadata == {"email_id": email.pk, "topic_id": _finance().pk}
    assert event.actor_id == w["board"].pk
    # Nothing else changes: still waiting, no person matched, no item.
    assert inbox_ui.email_for(w["board"], email.pk).hold == InboxHold.OTHER
    page = client.get(reverse("inbox_email", args=[email.pk])).content.decode()
    assert "Moved to finance@ from Not yet sorted." in page
    assert 'data-testid="move-topic-finance"' not in page


def test_a_cc_counts_and_any_topic_in_to_or_cc_is_offered(w):
    raw = raw_email(to=f"board@{DOMAIN}", sender=STRANGER).replace(
        f"To: board@{DOMAIN}".encode(), f"To: board@{DOMAIN}\r\nCc: finance@{DOMAIN}".encode()
    )
    email = receive(raw)
    assert email.hold == InboxHold.OTHER
    assert [t.local_part for t in inbox_topic_move.choices(email)] == ["finance"]
    inbox_topic_move.move(email, w["board"], _finance().pk)
    assert email.pk in _ids(w["board"], "t-finance")


def test_never_to_an_address_not_in_its_to_or_cc(w):
    # Delivered-To names finance@ but To and Cc do not: no proof it was sent there.
    raw = raw_email(to=f"board@{DOMAIN}", sender=STRANGER).replace(
        f"Delivered-To: board@{DOMAIN}".encode(), f"Delivered-To: finance@{DOMAIN}".encode()
    )
    email = receive(raw)
    assert inbox_topic_move.choices(email) == []
    with pytest.raises(inbox_topic_move.TopicMoveError):
        inbox_topic_move.move(email, w["board"], _finance().pk)
    with system_access("test"):
        arc = InboxTopicAddress.objects.get(local_part="arc")
    other = receive(
        raw_email(to=f"finance@{DOMAIN}", sender=STRANGER, message_id="<m2@mail.example>")
    )
    with pytest.raises(inbox_topic_move.TopicMoveError):
        inbox_topic_move.move(other, w["board"], arc.pk)
    with pytest.raises(inbox_topic_move.TopicMoveError):
        inbox_topic_move.move(other, w["board"], "not-a-number")
    assert not AuditEvent.objects.filter(action="inbox.moved_to_topic").exists()


def test_a_switched_off_topic_is_not_offered(w):
    email = receive(raw_email(to=f"finance@{DOMAIN}", sender=STRANGER))
    with system_access("test"):
        InboxTopicAddress.objects.filter(local_part="finance").update(active=False)
    assert inbox_topic_move.choices(email) == []
    with pytest.raises(inbox_topic_move.TopicMoveError):
        inbox_topic_move.move(email, w["board"], _finance().pk)


def test_moves_only_once(w):
    email = receive(raw_email(to=f"finance@{DOMAIN}", sender=STRANGER))
    inbox_topic_move.move(email, w["board"], _finance().pk)
    with pytest.raises(inbox_topic_move.TopicMoveError):
        inbox_topic_move.move(email, w["board2"], _finance().pk)
    with system_access("test"):
        assert InboxAction.objects.filter(email=email, kind=InboxActionKind.MOVE_TOPIC).count() == 1


def test_no_original_kept_means_no_move(w):
    email = receive(raw_email(to=f"finance@{DOMAIN}", sender=STRANGER))
    email.original.delete(save=False)
    assert inbox_topic_move.choices(email) == []


def test_known_sender_topic_mail_is_unchanged(w):
    email = receive(raw_email(to=f"finance@{DOMAIN}"))  # the owner's own address
    assert email.hold == InboxHold.TOPIC
    assert email.pk in _ids(w["board"], "t-finance")
    assert inbox_topic_move.choices(email) == []


def test_who_may_move(w, client):
    email = receive(raw_email(to=f"arc@{DOMAIN}", sender=STRANGER))
    with system_access("test"):
        arc = InboxTopicAddress.objects.get(local_part="arc")
    reviewer = make_member(roles=[Role.ARC_REVIEWER])
    auditor = make_member(roles=[Role.AUDITOR])
    for user, ok in ((w["owner"], (403, 404)), (reviewer, (403, 404)), (auditor, (403, 404))):
        client.force_login(user)
        response = client.post(reverse("inbox_move_topic", args=[email.pk]), {"topic": arc.pk})
        assert response.status_code in ok, user
    assert not AuditEvent.objects.filter(action="inbox.moved_to_topic").exists()
    # Before the move an ARC reviewer never sees it (unknown sender).
    assert email.pk not in _ids(reviewer, "t-arc")
    client.force_login(reviewer)
    assert client.get(reverse("inbox_email", args=[email.pk])).status_code == 404
    # The manager may move it.
    manager = make_member(roles=[Role.MANAGER])
    inbox_topic_move.move(email, manager, arc.pk)
    assert email.pk in _ids(manager, "t-arc")
    # Owner 2026-12-08: after the move it reaches whoever arc@ mail reaches,
    # ARC reviewers included, exactly as if it had arrived there.
    assert email.pk in _ids(reviewer, "t-arc")
    assert client.get(reverse("inbox_email", args=[email.pk])).status_code == 200
    # A move to another topic does not reach them.
    other = receive(
        raw_email(to=f"finance@{DOMAIN}", sender=STRANGER, message_id="<f2@mail.example>")
    )
    inbox_topic_move.move(other, manager, _finance().pk)
    assert other.pk not in _ids(reviewer, "t-arc")
    assert client.get(reverse("inbox_email", args=[other.pk])).status_code == 404


def test_topic_kind_list_untouched(w):
    assert InboxTopicKind.FINANCE == "finance"
