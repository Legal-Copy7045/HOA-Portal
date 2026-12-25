"""0.183.1: who is recused from a request is worked out once while a page is read, and a
reply to the notice of an appeal joins the request.
Fictional data only."""

from __future__ import annotations

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from arc import appeals, services
from arc.tests.test_two_votes_send_back import in_review, w  # noqa: F401
from comms import inbox
from community.tests.factories import LotFactory
from core import request_cache
from core.scoping import system_access

pytestmark = pytest.mark.django_db


def test_the_recused_homes_are_read_once_for_a_page(w):  # noqa: F811
    req = in_review(w)
    first = services.recusal_lots(req)
    assert req.lot_id in first
    token = request_cache._store.set({})
    try:
        services.recusal_lots(req).clear()  # a caller's own copy: the next one is whole
        with CaptureQueriesContext(connection) as reads:
            assert services.recusal_lots(req) == first
        assert not reads.captured_queries
        added = LotFactory()  # any write in the page drops what it remembered
        with system_access("t"):
            req.affected_lots.add(added)
        assert services.recusal_lots(req) == first | {added.pk}
    finally:
        request_cache._store.reset(token)
    # Outside a page being read, as when a vote is sent, it is always read again.
    with system_access("t"):
        req.affected_lots.clear()
    assert added.pk not in services.recusal_lots(req)


def test_a_reply_to_the_notice_of_an_appeal_joins_the_request(w):  # noqa: F811
    req = in_review(w)
    assert inbox.thread_of_about(f"{appeals.BOARD_ABOUT}:{req.pk}") == inbox.Thread("arc", req.pk)
    assert inbox.thread_of_about(f"{appeals.BOARD_ABOUT}:x") is None
