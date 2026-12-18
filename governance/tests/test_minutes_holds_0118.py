"""0.118.0: minutes held after a "corrected" phone-vote dispute (Aikido #37)
and "approve at the next meeting" as a hard gate (Aikido #51; owner
2026-12-16, both as recommended)."""

from __future__ import annotations

import pytest
from django.urls import reverse

from governance import live_minutes
from governance.models import LiveMinutes, PhoneVoteAnswer
from governance.tests.test_guided_meeting_071 import (  # noqa: F401 (the fixture)
    _client,
    _phone_vote_flow,
    _post,
    w,
)

pytestmark = pytest.mark.django_db


def test_minutes_corrected_after_a_dispute_wait_for_the_corrected_text(w):  # noqa: F811
    b = w["board"]
    m, c, _decision, vote = _phone_vote_flow(w)
    _client(b[2]).post(
        reverse("phone_votes"), {"action": "dispute", "vote": vote.pk, "note": "I said against."}
    )
    _post(c[0], m, "end_review")
    review = reverse("live_minutes", args=[m.pk])
    c[0].post(review, {"action": "send", "mode": "now"})
    sha = LiveMinutes.objects.get(meeting=m).sha256
    for member in (b[0], b[1]):
        _client(member).post(review, {"action": "approve", "sha": sha})
    assert not LiveMinutes.objects.get(meeting=m).published_at  # the dispute holds it
    answer = PhoneVoteAnswer.objects.unscoped("test").get(vote=vote)
    _client(b[1]).post(
        reverse("phone_votes"),
        {"action": "resolve", "answer": answer.pk, "outcome": "minutes", "note": "Corrected"},
    )
    minutes = LiveMinutes.objects.get(meeting=m)
    assert not minutes.published_at  # never the uncorrected text
    assert "corrects them first" in live_minutes.approval_hold(m, minutes)
    assert not live_minutes.ready_to_publish(minutes)
    # The chair corrects the text: the board approves the corrected text.
    c[0].post(review, {"action": "edit", "text": minutes.text + "\nCorrected: against."})
    minutes = LiveMinutes.objects.get(meeting=m)
    assert live_minutes.approval_hold(m, minutes) == ""
    for member in (b[0], b[1]):
        _client(member).post(review, {"action": "approve", "sha": minutes.sha256})
    assert LiveMinutes.objects.get(meeting=m).published_at


def test_a_revote_outcome_publishes_the_minutes_as_held(w):  # noqa: F811
    b = w["board"]
    m, c, _decision, vote = _phone_vote_flow(w)
    _client(b[2]).post(
        reverse("phone_votes"), {"action": "dispute", "vote": vote.pk, "note": "I said against."}
    )
    _post(c[0], m, "end_review")
    review = reverse("live_minutes", args=[m.pk])
    c[0].post(review, {"action": "send", "mode": "now"})
    sha = LiveMinutes.objects.get(meeting=m).sha256
    for member in (b[0], b[1]):
        _client(member).post(review, {"action": "approve", "sha": sha})
    answer = PhoneVoteAnswer.objects.unscoped("test").get(vote=vote)
    _client(b[1]).post(
        reverse("phone_votes"),
        {"action": "resolve", "answer": answer.pk, "outcome": "revote", "note": "Next meeting"},
    )
    assert LiveMinutes.objects.get(meeting=m).published_at
