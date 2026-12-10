"""0.90.0: read paths with a real actor go through ``for_user(actor)`` instead
of a scoping bypass (core/scoping_allowlist.yaml). Vendor reviews (decisions,
reports, merged entries, photos waiting), the agenda's topic requests and
homes, offline items, and the board roster: each still shows the right rows
to the board and nothing of another home to an owner (cross-owner 404).
Fictional data only."""

from __future__ import annotations

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from community import services
from community import vendor_reviews as svc
from community.models import Role
from community.tests.factories import LotFactory, make_member
from community.tests.test_vendor_reviews import WORK, _approved, _review, _vendor
from community.tests.test_vendor_reviews import w as w  # the shared fixture
from governance import agenda

pytestmark = pytest.mark.django_db


# --- Vendor reviews ---


def test_a_decision_is_read_by_its_writer_and_the_board_never_another_owner(w):
    review = _review(w)
    svc.decide(actor=w["board2"], review=review, approve=False, reason="Please add the date.")
    review.refresh_from_db()
    rev = review.latest_revision
    assert svc.decision_of(rev, w["owner_a"]).reason == "Please add the date."
    assert svc.decision_of(rev, w["board"]) is not None
    assert svc.decision_of(rev, w["manager"]) is not None
    assert svc.decision_of(rev, w["owner_b"]) is None
    assert svc.decision_of(rev) is not None  # the services' own check
    rows = svc.revision_rows(w["owner_b"], review)
    assert rows == []  # nothing of another writer's review


def test_reports_are_read_by_the_board_and_each_reporter_their_own(w):
    review = _approved(w)
    svc.report(actor=w["owner_b"], review=review, reason="Not first-hand")
    svc.report(actor=w["tenant"], review=review, reason="Wrong business")
    assert len(svc.reports_for(review, w["board"])) == 2
    assert len(svc.reports_for(review, w["manager"])) == 2
    mine = list(svc.reports_for(review, w["owner_b"]))
    assert [r.reason for r in mine] == ["Not first-hand"]
    assert list(svc.reports_for(review, w["owner_a"])) == []  # the writer sees no reporter


def test_merged_entries_show_to_the_board_and_never_to_an_owner(client, w):
    survivor = _approved(w).vendor
    dup = _vendor(w, name="Acme Plumbing LLC", user=w["owner_b"])
    svc.merge(actor=w["board2"], survivor=survivor, entries=[dup], reason="Same business")
    assert [v.pk for v in svc.merged_entries(survivor, w["board"])] == [dup.pk]
    assert svc.merged_entries(survivor, w["owner_a"]) == []
    page = client.get(reverse("vendor_review_vendor", args=[survivor.pk]))
    assert page.status_code in (302, 403, 404)  # signed out
    client.force_login(w["owner_a"])
    assert client.get(reverse("vendor_review_vendor", args=[survivor.pk])).status_code == 200
    # Cross-owner: a vendor with only another owner's waiting review is a 404.
    other = _vendor(w, name="Quiet Roofing", user=w["owner_b"])
    _review(w, user=w["owner_b"], vendor=other)
    assert client.get(reverse("vendor_review_vendor", args=[other.pk])).status_code == 404


def test_the_queue_still_lists_reviews_waiting_on_a_photo_only(w, monkeypatch):
    from community.models import ReviewPhoto
    from core.scoping import system_access

    review = _approved(w)
    with system_access("test"):
        ReviewPhoto.objects.create(review=review, caption="Water heater")
    assert review in list(svc.awaiting_decision(w["board"]))
    assert list(svc.awaiting_decision(w["owner_a"])) == []
    # A non-board reader gets an empty list, not an unscoped-query error.
    assert list(svc.open_reports(w["owner_a"])) == []
    assert list(svc.mergeable_vendors(w["owner_a"])) == []


def test_my_reviews_page_shows_only_my_own_and_their_decision(client, w):
    review = _review(w, **{**WORK, "text": "Fast, careful and fairly priced work on our heater."})
    svc.decide(actor=w["board2"], review=review, approve=False, reason="Name the month.")
    client.force_login(w["owner_a"])
    mine = client.get(reverse("vendor_review_mine")).content.decode()
    assert "Name the month." in mine
    client.force_login(w["owner_b"])
    theirs = client.get(reverse("vendor_review_mine")).content.decode()
    assert "Name the month." not in theirs


# --- Agenda: topic requests ---


@pytest.fixture
def homes():
    lot_a, lot_b, lot_c = LotFactory(), LotFactory(), LotFactory()
    return {
        "owner_a": make_member(lots=[lot_a]),
        "owner_b": make_member(lots=[lot_b]),
        "board": make_member(board=True, lots=[lot_c]),
        "manager": make_member(roles=[Role.MANAGER]),
        "lot_a": lot_a,
        "lot_b": lot_b,
        "lot_c": lot_c,
    }


def test_topic_homes_are_ones_own_only(homes):
    assert agenda.topic_lots(homes["owner_a"]) == [homes["lot_a"]]
    assert agenda.topic_lots(homes["board"]) == [homes["lot_c"]]  # not every home
    assert agenda.topic_lots(homes["manager"]) == []


def test_topic_requests_are_ones_own_homes_even_for_a_board_member(client, homes):
    req_a = agenda.request_topic(lot=homes["lot_a"], title="Speed bumps", actor=homes["owner_a"])
    req_c = agenda.request_topic(lot=homes["lot_c"], title="Pool hours", actor=homes["board"])
    assert list(agenda.my_topic_requests(homes["owner_a"])) == [req_a]
    assert list(agenda.my_topic_requests(homes["owner_b"])) == []
    assert list(agenda.my_topic_requests(homes["board"])) == [req_c]
    assert not agenda.my_topic_requests(homes["manager"]).exists()
    with pytest.raises(agenda.AgendaError):
        agenda.request_topic(lot=homes["lot_a"], title="Not mine", actor=homes["owner_b"])
    # Cross-owner: withdrawing another home's request is a 404.
    client.force_login(homes["owner_b"])
    url = reverse("topic_request_withdraw", args=[req_a.pk])
    assert client.post(url).status_code == 404
    client.force_login(homes["board"])
    assert client.post(url).status_code == 404


def test_offline_items_list_reads_through_scoping(homes):
    board2 = make_member(board=True)
    item = agenda.add_item(title="Gate repair quotes", actor=homes["board"])
    agenda.start_offline(item, actor=homes["board"])
    assert (item, "comment") in [(i, k) for i, k in agenda.offline_waiting(board2)]
    assert agenda.offline_waiting(homes["owner_a"]) == []


# --- The board roster ---


def test_the_roster_reads_every_home_for_its_roles_and_refuses_owners(homes):
    auditor = make_member(roles=[Role.AUDITOR])
    for who in (homes["board"], homes["manager"], auditor):
        lots = {row["lot"].pk for row in services.roster_rows(actor=who)}
        assert {homes["lot_a"].pk, homes["lot_b"].pk, homes["lot_c"].pk} <= lots
        row_a = next(r for r in services.roster_rows(actor=who) if r["lot"] == homes["lot_a"])
        assert [p.user_id for p in row_a["owners"]] == [homes["owner_a"].pk]
    with pytest.raises(PermissionDenied):
        services.roster_rows(actor=homes["owner_a"])
