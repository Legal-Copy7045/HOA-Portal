"""The owner who asked for an account change is emailed the board's decision
(0.88.0, owner 2026-12-08: end-to-end hand-offs; before, it showed only on My
home)."""

import pytest
from django.core import mail

from community import services
from community.models import Account
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access

pytestmark = pytest.mark.django_db


@pytest.fixture
def w(django_capture_on_commit_callbacks):
    lot = LotFactory()
    owner = make_member(lots=[lot], email="asker@example.com")
    board = make_member(board=True, email="board@example.com")
    with system_access("test"):
        account = Account.objects.get(lot=lot, closed_on__isnull=True)
    change = services.request_account_change(
        account,
        action="add",
        kind="authorized",
        name="Pat Helper",
        no_login=True,
        actor=owner,
    )
    return {
        "lot": lot,
        "board": board,
        "change": change,
        "capture": django_capture_on_commit_callbacks,
    }


@pytest.mark.parametrize("approve", [True, False])
def test_the_asker_is_emailed_the_decision_with_the_note(w, approve):
    mail.outbox.clear()
    with w["capture"](execute=True):
        services.decide_account_change(
            w["change"], approve=approve, note="Checked with the deed", actor=w["board"]
        )
    (message,) = [m for m in mail.outbox if "asker@example.com" in m.to]
    word = "approved" if approve else "declined"
    assert word in message.subject
    assert "Checked with the deed" in message.body and w["lot"].label in message.body
    assert "/my-home/" in message.body
    assert not [m for m in mail.outbox if "board@example.com" in m.to and word in m.subject]


def test_a_refused_decision_emails_nobody(w):
    mail.outbox.clear()
    asker = make_member(board=True)  # a board member deciding their own request is refused
    w["change"].requested_by = asker
    with system_access("test"):
        type(w["change"]).objects.filter(pk=w["change"].pk).update(requested_by=asker)
    with w["capture"](execute=True), pytest.raises(services.CommunityError):
        services.decide_account_change(w["change"], approve=True, actor=asker)
    assert mail.outbox == []
