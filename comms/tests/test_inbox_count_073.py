"""0.73.0 (owner 2026-12-04): the Inbox menu entry shows how many emails wait
to be sorted, as a yellow count chip like My items: hidden at 0, "99+" past
99, "N waiting" for screen readers (D179: questions and email), only for those who read the Inbox,
and never part of My items' own total."""

from __future__ import annotations

import itertools
import re

import pytest
from django.urls import reverse
from django.utils import timezone

from comms.models import (
    InboundEmail,
    InboxAction,
    InboxActionKind,
    InboxAuth,
    InboxHold,
    InboxState,
)
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import my_items
from core.scoping import system_access
from core.templatetags.portal import cap99

pytestmark = pytest.mark.django_db
_n = itertools.count(1)


@pytest.fixture(autouse=True)
def inbox_on():
    from core.models import FeatureSetting

    FeatureSetting.objects.update_or_create(key="inbox", defaults={"enabled": True})


def mail(state=InboxState.INBOX):
    n = next(_n)
    with system_access("test"):
        return InboundEmail.objects.create(
            dedupe=f"c{n}",
            message_id=f"<c{n}@x>",
            sender_address="someone@else.example",
            sender_hash=f"ch{n}",
            to_address="board@oakcreek.example",
            subject="Hello",
            text="Hi",
            received_at=timezone.now(),
            auth=InboxAuth.CHECKED,
            state=state,
            hold=InboxHold.OTHER,
        )


def _chip(client, user):
    client.force_login(user)
    html = client.get(reverse("inbox")).content.decode()
    m = re.search(r'data-testid="inbox-count">([^<]+)<span class="sr-only">([^<]+)</span>', html)
    return (m.group(1), m.group(2).strip()) if m else None


def test_count_matches_waiting_emails_and_skips_sorted_ones(client):
    board = make_member(board=True)
    mail(), mail()
    filed = mail()
    with system_access("t"):
        InboxAction.objects.create(
            email=filed, kind=InboxActionKind.FILE, actor=board, state=InboxState.FILED
        )
    assert _chip(client, board) == ("2", "waiting")  # D179: questions and email
    assert my_items.inbox_waiting(board) == 2


def test_hidden_at_zero(client):
    board = make_member(board=True)
    assert _chip(client, board) is None


def test_caps_at_99():
    assert cap99(100) == "99+" and cap99(99) == "99" and cap99(1) == "1"


def test_manager_sees_it_owner_does_not():
    mail()
    manager = make_member(roles=[Role.MANAGER])
    owner = make_member(lots=[LotFactory()])
    assert my_items.inbox_waiting(manager) == 1
    assert my_items.inbox_waiting(owner) == 0
    # Review F7: the auditor reads the Inbox but sorts nothing: no chip.
    auditor = make_member(roles=[Role.AUDITOR])
    assert my_items.inbox_waiting(auditor) == 0


def test_not_counted_in_my_items_total():
    board = make_member(board=True)
    mail()
    counts = my_items.nav_counts(board)
    assert counts.get("inbox") == 1
    assert counts["my_items"] == len(my_items.items_for(board))


def test_one_query_and_cached_on_the_request(rf, django_assert_max_num_queries):
    board = make_member(board=True)
    mail()
    request = rf.get("/")
    request.user = board
    my_items.inbox_waiting(board, request)
    with django_assert_max_num_queries(0):
        assert my_items.inbox_waiting(board, request) == 1
