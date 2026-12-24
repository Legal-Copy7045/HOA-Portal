"""Catch-up 0.179.5 (#568, #583): urgent texts let go after the hold are counted, a document
inside a combined mailing has that mailing's news. Fictional data only."""

from __future__ import annotations

import datetime
from types import SimpleNamespace

import pytest
from django.utils import timezone

from comms import combine, document_send, mailhold, papermail
from comms import texts as text_messages
from comms.models import HeldMessage, HeldOutcome, HeldRelease, Mailing
from comms.tests.test_combine import _pair
from comms.tests.test_combine import w as mail_w  # noqa: F401
from community.tests.factories import make_member

pytestmark = pytest.mark.django_db


def _let_go(board, *, reason, at, outcome=HeldOutcome.Outcome.RELEASED):
    held = HeldMessage.objects.create(
        channel="text", kind="text", area="text", held_at=at - datetime.timedelta(days=50)
    )
    release = HeldRelease.objects.create(choice="all", chosen=1, decided_by=board)
    HeldOutcome.objects.create(held=held, release=release, outcome=outcome, reason=reason, at=at)


def test_urgent_texts_let_go_after_the_hold_count_in_the_month_they_went():
    board, now = make_member(board=True), timezone.now()
    before = text_messages.sent_this_month(now)["urgent"]
    _let_go(board, reason="urgent", at=now)
    _let_go(board, reason="urgent", at=now - datetime.timedelta(days=40))
    _let_go(board, reason="urgent", at=now, outcome=HeldOutcome.Outcome.SKIPPED)
    _let_go(board, reason="", at=now)  # any other text, as a changed address's warning
    counts = text_messages.sent_this_month(now)
    assert counts["urgent"] == before + 1 and counts["total"] >= 1


def test_a_document_in_a_combined_mailing_has_that_mailings_news(mail_w, monkeypatch):  # noqa: F811
    w = mail_w
    doc = SimpleNamespace(kind="violation_notice", key="4711")
    made = Mailing.save

    def save(self, *args, **kwargs):
        if self.subject == "Pool opening":
            self.shared_values["document"] = {"kind": doc.kind, "key": doc.key}
        return made(self, *args, **kwargs)

    monkeypatch.setattr(Mailing, "save", save)
    one, two = _pair(w)
    # What it prints is not the matter here.
    monkeypatch.setattr(papermail, "document_spec", lambda mailing: None)
    assert document_send._mailed_before(doc) == "waiting"
    combined = combine.create([one, two], actor=w["board"])
    combined = getattr(combined, "mailing", combined)
    assert document_send._mailed_before(doc) == "waiting"
    papermail.record_mailed(combined, actor=w["board"], mailed_on=timezone.localdate())
    assert document_send._mailed_before(doc) == "sent"


def test_whether_the_hold_kept_a_message_is_told_by_the_copy_it_kept():
    before = mailhold.last_held()
    assert mailhold.held_since(before) is False
    mailhold.note_held(mailhold.TEXT, kind="text")
    assert mailhold.held_since(before) is False  # not an email
    mailhold.note_held(mailhold.EMAIL, kind="notice")
    assert mailhold.held_since(before) is True
    assert mailhold.held_since(mailhold.last_held()) is False
