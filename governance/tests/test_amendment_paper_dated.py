"""A mailed paper ballot the teller dates as arriving before voting closed,
but adds after it closed, still counts (0.141 review BUG-002), and the board
and the record see that it did (catch-up #295 BUG-007)."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse

from audit.models import AuditEvent
from governance import amendment_paper as paper
from governance import amendments
from governance.tests.test_amendment_paper import _marks, _png
from governance.tests.test_amendment_paper import pw as paper_world  # noqa: F401
from governance.tests.test_amendments import _after_close
from governance.tests.test_amendments import w as amendment_world  # noqa: F401

pytestmark = pytest.mark.django_db

DAY = datetime.timedelta(days=1)


def _add(pw, **kw):
    return paper.add_mailed(
        pw["ballot"], reference=pw["ref"].text, uploaded=_png(), actor=pw["teller"], **kw
    )


def _check(pw, scan):
    return paper.check(
        scan,
        actor=pw["teller"],
        signer_id=pw["paper_person"].pk,
        signer_name="P",
        marks=_marks(pw["ballot"], "for", "against"),
    )


def test_a_ballot_added_after_close_but_dated_in_time_is_kept_and_audited(paper_world):  # noqa: F811
    pw = paper_world
    arrived = pw["meeting"].starts_at - DAY
    with _after_close(pw):
        scan = _add(pw, arrived=arrived)
        assert scan.received_at == arrived
        assert scan.added_at >= amendments.closes_at(pw["ballot"])
        assert paper.dated_in_time(scan)
        assert paper.counts(pw["ballot"])["dated_in_time"] == 1
        assert _check(pw, scan).outcome == "counted"
    added = AuditEvent.objects.get(action="amendment.paper_received")
    assert added.metadata["stated_arrival"] == arrived.isoformat()
    assert added.metadata["added_after_close"] is True
    assert added.metadata["added_at"] == scan.added_at.isoformat()
    checked = AuditEvent.objects.get(action="amendment.paper_checked")
    assert checked.metadata["dated_by_teller_in_time"] is True


def test_a_ballot_added_before_close_is_not_flagged(paper_world):  # noqa: F811
    pw = paper_world
    scan = _add(pw, arrived=pw["ballot"].opened_at)
    assert not paper.dated_in_time(scan)
    assert paper.counts(pw["ballot"])["dated_in_time"] == 0
    added = AuditEvent.objects.get(action="amendment.paper_received")
    assert added.metadata["added_after_close"] is False
    undated = _add(pw)
    assert undated.received_at == undated.added_at


def test_a_ballot_added_after_close_without_a_date_is_late_not_flagged(paper_world):  # noqa: F811
    pw = paper_world
    with _after_close(pw):
        scan = _add(pw)
        assert not paper.dated_in_time(scan)
        assert _check(pw, scan).outcome != "counted"
    assert (
        AuditEvent.objects.get(action="amendment.paper_received").metadata["stated_arrival"] is None
    )


def test_the_board_sees_how_many_and_the_teller_sees_when_it_was_added(paper_world, client):  # noqa: F811
    pw = paper_world
    with _after_close(pw):
        scan = _add(pw, arrived=pw["meeting"].starts_at - DAY)
        client.force_login(pw["board"])
        page = client.get(amendments.page_url(pw["ballot"])).content.decode()
        assert 'data-testid="paper-dated-in-time"' in page
        assert "1 added after voting closed was dated by the teller as arriving in time" in page
        assert pw["ref"].text not in page
        client.force_login(pw["teller"])
        detail = client.get(reverse("amendment_paper_scan", args=[pw["ballot"].pk, scan.pk]))
        assert 'data-testid="paper-added-at"' in detail.content.decode()


def test_only_a_mailed_ballot_counts_as_dated_by_the_teller(paper_world):  # noqa: F811
    """An emailed or photo ballot keeps the time it came in, which no teller
    gave: it is never flagged (stand-in review SIR-001)."""
    pw = paper_world
    scan = paper.add_photo(pw["ref"], _png())
    scan.received_at = amendments.closes_at(pw["ballot"]) - DAY  # in memory only
    scan.added_at = amendments.closes_at(pw["ballot"]) + DAY
    assert not paper.dated_in_time(scan)
    assert paper.counts(pw["ballot"])["dated_in_time"] == 0
