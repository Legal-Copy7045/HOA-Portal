"""Several board decisions under one confirmation, with the most secure
method the person has (D123, core/batch_decisions.py, core/fresh_mfa.py)."""

from __future__ import annotations

import time

import pytest
from django.urls import reverse

from audit.models import AuditEvent
from core import fresh_mfa
from governance import agenda
from governance import services as governance
from governance.models import BoardVote, MeetingPublication
from governance.tests.test_board_agenda import _fresh, _meeting, _started, board  # noqa: F401

pytestmark = pytest.mark.django_db


def _three_consents(board):  # noqa: F811
    out = []
    for n in range(3):
        item = agenda.add_item(
            title=f"Adopt policy {n}", kind="policy", needs_decision=True, actor=board[0]
        )
        out.append(agenda.send(item, path="consent", actor=board[0]))
    return out


def test_one_confirmation_records_each_decision_separately(client, board):  # noqa: F811
    decisions = _three_consents(board)
    client.force_login(board[1])
    url = reverse("agenda_decisions")
    page = client.get(url).content.decode()
    assert page.count('value="skip" checked') == 3  # nothing chosen by default
    assert "authenticator app" in page  # the method fresh_mfa will ask for
    choices = {
        f"choice_{decisions[0].pk}": "approve",
        f"choice_{decisions[1].pk}": "object",
        f"note_{decisions[1].pk}": "Too costly",
        f"choice_{decisions[2].pk}": "skip",
    }
    response = client.post(url, {"action": "review", **choices})
    assert response.status_code == 302
    page = client.get(response["Location"]).content.decode()
    assert "You are approving 1 and objecting to 1." in page
    # Not fresh: one prompt, nothing recorded yet.
    response = client.post(url, {"action": "confirm"})
    assert "reauthenticate" in response["Location"]
    assert not BoardVote.objects.exists()
    _fresh(client)
    client.post(url, {"action": "confirm"})
    votes = {v.decision_id: v for v in BoardVote.objects.all()}
    assert set(votes) == {decisions[0].pk, decisions[1].pk}
    assert votes[decisions[0].pk].choice == "approve"
    assert votes[decisions[1].pk].choice == "object"
    assert votes[decisions[1].pk].note == "Too costly"
    assert AuditEvent.objects.filter(action="agenda.vote_signed").count() == 2
    assert AuditEvent.objects.filter(action="decisions.batch_submitted").count() == 1
    metadata = str(list(AuditEvent.objects.values_list("metadata", flat=True)))
    assert "Too costly" not in metadata
    # The skipped one is still waiting for this member.
    assert [d.pk for d in agenda.awaiting_signature(board[1])] == [decisions[2].pk]


def test_the_window_covers_the_next_decisions_then_asks_once_again(client, board):  # noqa: F811
    decisions = _three_consents(board)
    client.force_login(board[2])
    _fresh(client)
    for d in decisions[:2]:
        client.post(reverse("agenda_sign", args=[d.item_id]), {"choice": "approve"})
    assert BoardVote.objects.count() == 2  # one confirmation, two decisions
    session = client.session
    session[fresh_mfa.SESSION_KEY] = [{"method": "mfa", "type": "totp", "at": time.time() - 600}]
    session.save()
    response = client.post(
        reverse("agenda_sign", args=[decisions[2].item_id]), {"choice": "approve"}
    )
    assert "reauthenticate" in response["Location"]
    assert BoardVote.objects.count() == 2


def test_no_implicit_approvals(client, board):  # noqa: F811
    from core import batch_decisions

    decisions = _three_consents(board)
    client.force_login(board[1])
    _fresh(client)
    response = client.post(reverse("agenda_decisions"), {"action": "review"})
    assert response.status_code == 200 and not BoardVote.objects.exists()
    response = client.post(
        reverse("agenda_decisions"),
        {"action": "review", **{f"choice_{d.pk}": "skip" for d in decisions}},
    )
    assert "nothing is approved by default" in response.content.decode()
    with pytest.raises(batch_decisions.BatchError):
        batch_decisions.record_all(
            [batch_decisions.Decision("board_consent", decisions[0].pk, "approve")],
            fresh=False,
            actor=board[1],
        )
    with pytest.raises(batch_decisions.BatchError, match="reason"):
        batch_decisions.clean([batch_decisions.Decision("board_consent", 1, "object", "")])
    assert not BoardVote.objects.exists()


def test_a_member_with_only_an_authenticator_app_can_approve(client, board):  # noqa: F811
    assert not fresh_mfa.has_passkey(board[1])
    item = agenda.add_item(title="Adopt a mailbox policy", kind="policy", actor=board[0])
    agenda.send(item, path="consent", actor=board[0])
    client.force_login(board[1])
    _fresh(client)  # an authenticator-app check: the most secure method this member has
    client.post(reverse("agenda_sign", args=[item.pk]), {"choice": "approve"})
    assert BoardVote.objects.filter(person=agenda._person(board[1]), fresh_check=True).exists()


def test_recording_votes_and_publishing_ask_for_the_confirmation(client, board):  # noqa: F811
    meeting = _started(_meeting(board[0]))
    item = agenda.add_item(
        title="Fix the fence", meeting=meeting, needs_decision=True, actor=board[0]
    )
    client.force_login(board[0])
    eligible, _excluded = agenda.voters(item)
    data = {"action": "record_votes", "people": [p.pk for p in eligible]}
    data.update({f"vote_{p.pk}": "approve" for p in eligible})
    response = client.post(reverse("agenda_item", args=[item.pk]), data)
    assert "reauthenticate" in response["Location"]
    assert not BoardVote.objects.exists()
    _fresh(client)
    client.post(reverse("agenda_item", args=[item.pk]), data)
    assert BoardVote.objects.filter(how="recorded").count() == 3
    governance.set_meeting_status(meeting, "held", actor=board[0])
    client.force_login(board[1])
    response = client.post(reverse("meeting_agenda", args=[meeting.pk]), {"action": "publish"})
    assert "reauthenticate" in response["Location"]
    assert not MeetingPublication.objects.exists()
    _fresh(client)
    client.post(reverse("meeting_agenda", args=[meeting.pk]), {"action": "publish"})
    assert MeetingPublication.objects.filter(meeting=meeting).exists()
