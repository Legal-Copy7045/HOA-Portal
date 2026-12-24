"""Catch-up 0.179.2 (#560, 0.174's leftovers): a choice is never recorded on something the
board member did not read, and merging people leaves no gap in a seat, a role or a contact."""

from __future__ import annotations

import pytest
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from community import merges
from community import vendor_reviews as reviews
from community.models import BoardSeat, Person, ReviewDecision, Role, RoleAssignment, SeatEndReason
from community.tests import test_person_merge as merging
from community.tests import test_vendor_reviews as vendors
from community.tests.factories import days_ago
from community.tests.test_catch_up_part20 import DAY, _edit, _merge
from community.tests.test_person_merge import _get, _twin
from core import batch_decisions
from core.decisions_views import LIST_FIELD
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.test_dashboard_hub import _page

pytestmark = pytest.mark.django_db

people, review_world = merging.w, vendors.w


# --- Vendor reviews ------------------------------------------------------------------------


@pytest.mark.parametrize("action", ["approve", "decline"])
def test_a_page_from_before_the_versions_decides_nothing(client, review_world, action):
    review = vendors._review(review_world)
    client.force_login(review_world["board2"])
    url = reverse("vendor_review_decide", args=[review.pk, action])
    answer = client.post(url, {"reason": "Names a neighbor"}, follow=True)
    assert reviews.OLD_PAGE in answer.content.decode()
    assert not ReviewDecision.objects.unscoped("t").exists()


def _reported(w):
    review = vendors._approved(w)
    reviews.report(actor=w["owner_b"], review=review, reason="Disagree")
    return review


@pytest.mark.parametrize("action", ["keep", "hide"])
def test_a_report_made_since_the_page_opened_is_read_first(client, review_world, action):
    w = review_world
    review = _reported(w)
    client.force_login(w["board2"])
    page = client.get(reverse("vendor_review_moderation")).content.decode()
    first = reviews.reports_for(review, w["board2"]).get().pk
    assert page.count(f'name="report" value="{first}"') == 2  # under Keep and under Hide
    reviews.report(actor=w["board"], review=review, reason="Names a child")
    url = reverse("vendor_review_decide", args=[review.pk, action])
    answer = client.post(url, {"report": first, "reason": "Names a child"}, follow=True)
    assert "reported this review since you opened the page" in answer.content.decode()
    assert reviews.open_reports(w["board2"]).exists()
    both = [r.pk for r in reviews.reports_for(review, w["board2"])]
    client.post(url, {"report": both, "reason": "Names a child"})
    assert not reviews.open_reports(w["board2"]).exists()


def test_a_batch_choice_without_a_version_is_refused(review_world):
    w = review_world
    review = vendors._review(w)
    (outcome,) = batch_decisions.record_all(
        [batch_decisions.Decision("vendor_review", review.pk, "approve")], actor=w["board2"]
    )
    assert not outcome.ok and outcome.message == batch_decisions.NO_VERSION_WORDS
    assert not ReviewDecision.objects.unscoped("t").exists()


def test_approve_checked_on_the_dashboard_sends_the_version(client, review_world):
    """It posts straight to Decisions waiting for you, without that page's own fields."""
    import re

    w = review_world
    review = vendors._review(w)
    page = _page(client, w["board2"], mode="board")
    form = page.split('id="hub-batch"', 1)[1].split("</form>", 1)[0]
    review.refresh_from_db()
    field = f'name="seen_vendor_review_{review.pk}" value="{review.latest_revision_id}"'
    assert field in form
    sent = dict(re.findall(r'name="([a-z_0-9]+)" value="([^"]*)"', form))
    assert sent[f"choice_vendor_review_{review.pk}"] == "approve"
    here = reverse("decisions")
    client.post(here, sent)
    listed = client.get(here + "?review=1").context["list_id"]
    client.post(here, {"action": "confirm", LIST_FIELD: listed})
    assert ReviewDecision.objects.unscoped("t").get().outcome == ReviewDecision.Outcome.APPROVED


def test_the_version_a_batch_row_carries_is_the_one_its_words_came_from(monkeypatch, review_world):
    """An edit between reading the words and asking for the version was taken as read."""
    from core import my_items

    w = review_world
    review = vendors._review(w)
    read = review.latest_revision_id
    items = [i for i in my_items.items_for(w["board2"]) if i.decision]
    _edit(w, review, "Different words, sent while the list was being made.")
    row = next(
        r for r in batch_decisions.waiting(w["board2"], items=items) if r["target_id"] == review.pk
    )
    assert row["seen"] == str(read)


# --- Merging people ------------------------------------------------------------------------


def test_a_seat_the_keeper_takes_up_later_leaves_no_gap(people):
    """The keeper's own later-starting seat and role counted as covering today, so the
    duplicate's present ones were dropped."""
    w, today = people, timezone.localdate()
    dup, keeper, later = _get(_twin().pk), w["keeper"], today + 20 * DAY
    with system_access("t"):
        for person, start in ((dup, days_ago(9)), (keeper, later)):
            RoleAssignment.objects.create(person=person, role=Role.AUDITOR, start_date=start)
            BoardSeat.objects.create(person=person, seat_type="owner_elected", term_start=start)
    merge = _merge(dup, keeper, w)
    with system_access("t"):
        roles = RoleAssignment.objects.filter(person=keeper).order_by("start_date")
        assert [r.end_date for r in roles] == [later, None]
        assert roles[0].start_date <= today and roles[1].start_date == later
        seats = BoardSeat.objects.filter(person=keeper).order_by("term_start")
        assert [(s.ended_on, s.end_reason) for s in seats] == [
            (later, SeatEndReason.MERGED),
            (None, ""),
        ]
        merges._move_back(merge, w["board"])
        # What the duplicate had was open: the end the merge gave its copy is not carried back.
        back = BoardSeat.objects.filter(person=dup).latest("pk")
        assert (back.term_start, back.ended_on, back.end_reason) == (today, None, "")
        assert RoleAssignment.objects.filter(person=dup).latest("pk").end_date is None
        # The keeper's own later ones stand.
        assert BoardSeat.objects.filter(
            person=keeper, term_start=later, ended_on__isnull=True
        ).exists()


def _stop_gap(w, *, until=None):
    """A merge that makes the keeper two rows: before and after their own of a few days."""
    today = timezone.localdate()
    dup, keeper = _get(_twin().pk), w["keeper"]
    with system_access("t"):
        RoleAssignment.objects.create(
            person=dup, role=Role.AUDITOR, start_date=days_ago(9), end_date=until
        )
        RoleAssignment.objects.create(
            person=keeper,
            role=Role.AUDITOR,
            start_date=today + 5 * DAY,
            end_date=today + 10 * DAY,
        )
    return dup, keeper, _merge(dup, keeper, w)


def test_an_undo_after_the_first_of_two_rows_was_ended_early(people, monkeypatch):
    """It gave the duplicate a record that ended before it began, which the database refused."""
    today = timezone.localdate()
    dup, _keeper, merge = _stop_gap(people)
    (item,) = [i for i in merge.moved if i["kind"] == "role"]
    assert len(item["more"]) == 1
    with system_access("t"):
        RoleAssignment.objects.filter(pk=item["to"]).update(end_date=today + 1 * DAY)
        monkeypatch.setattr(merges, "today", lambda: today + 12 * DAY)
        merges._move_back(merge, people["board"])
        back = RoleAssignment.objects.filter(person=dup).latest("pk")
        assert (back.start_date, back.end_date) == (today + 12 * DAY, None)


def test_an_undo_between_the_two_rows_leaves_the_ended_days_ended(people, monkeypatch):
    today = timezone.localdate()
    dup, _keeper, merge = _stop_gap(people)
    (item,) = [i for i in merge.moved if i["kind"] == "role"]
    with system_access("t"):
        RoleAssignment.objects.filter(pk=item["to"]).update(end_date=today + 1 * DAY)
        monkeypatch.setattr(merges, "today", lambda: today + 2 * DAY)
        merges._move_back(merge, people["board"])
        back = RoleAssignment.objects.filter(person=dup).latest("pk")
        assert (back.start_date, back.end_date) == (today + 10 * DAY, None)


def test_an_undo_gives_both_periods_back_when_the_first_was_shortened(people):
    """Shortened to a day still ahead: the second row was closed and given back to nobody."""
    today = timezone.localdate()
    dup, keeper, merge = _stop_gap(people)
    (item,) = [i for i in merge.moved if i["kind"] == "role"]
    with system_access("t"):
        RoleAssignment.objects.filter(pk=item["to"]).update(end_date=today + 1 * DAY)
        before = set(RoleAssignment.objects.filter(person=dup).values_list("pk", flat=True))
        merges._move_back(merge, people["board"])
        back = RoleAssignment.objects.filter(person=dup).exclude(pk__in=before).order_by("pk")
        assert [(r.start_date, r.end_date) for r in back] == [
            (today, today + 1 * DAY),
            (today + 10 * DAY, None),
        ]
        left = RoleAssignment.objects.filter(person=keeper, end_date__isnull=True)
        assert not left.exists()


def test_an_undo_while_the_kept_record_covers_today_gives_back_from_today(people, monkeypatch):
    """A later end on the second row moved the start of what goes back to that row's."""
    today = timezone.localdate()
    dup, _keeper, merge = _stop_gap(people)
    (item,) = [i for i in merge.moved if i["kind"] == "role"]
    with system_access("t"):
        RoleAssignment.objects.filter(pk=item["more"][0]).update(end_date=today + 30 * DAY)
        monkeypatch.setattr(merges, "today", lambda: today + 7 * DAY)
        merges._move_back(merge, people["board"])
        back = RoleAssignment.objects.filter(person=dup).latest("pk")
        assert (back.start_date, back.end_date) == (today + 7 * DAY, today + 30 * DAY)


def test_a_role_and_an_office_that_end_later_can_be_ended_sooner(client, people):
    from community.models import OfficeHolding

    today = timezone.localdate()
    with system_access("t"):
        role = RoleAssignment.objects.create(
            person=people["keeper"],
            role=Role.AUDITOR,
            start_date=days_ago(9),
            end_date=today + 20 * DAY,
        )
        office = OfficeHolding.objects.create(
            person=people["keeper"],
            office="secretary",
            start_date=days_ago(9),
            end_date=today + 20 * DAY,
        )
    client.force_login(people["board"])
    page = client.get(reverse("person_detail", args=[people["keeper"].pk])).content.decode()
    assert reverse("role_end", args=[role.pk]) in page
    assert reverse("office_end", args=[office.pk]) in page


def test_a_covered_role_whose_end_passed_is_not_given_back(people, monkeypatch):
    today = timezone.localdate()
    dup, keeper = _get(_twin().pk), people["keeper"]
    with system_access("t"):
        for person, end in ((dup, today + 5 * DAY), (keeper, None)):
            RoleAssignment.objects.create(
                person=person, role=Role.AUDITOR, start_date=days_ago(9), end_date=end
            )
        merge = _merge(dup, keeper, people)
        monkeypatch.setattr(merges, "today", lambda: today + 9 * DAY)
        merges._move_back(merge, people["board"])
        assert RoleAssignment.objects.filter(person=dup).count() == 1


def test_an_undo_gives_nothing_back_once_its_planned_end_passed(people, monkeypatch):
    today = timezone.localdate()
    dup, _keeper, merge = _stop_gap(people, until=today + 15 * DAY)
    before = RoleAssignment.objects.unscoped("t").filter(person=dup).count()
    monkeypatch.setattr(merges, "today", lambda: today + 20 * DAY)
    with system_access("t"):
        merges._move_back(merge, people["board"])
    assert RoleAssignment.objects.unscoped("t").filter(person=dup).count() == before


def test_a_seat_that_ends_later_may_still_end_sooner(client, people):
    from community import services

    today = timezone.localdate()
    with system_access("t"):
        seat = BoardSeat.objects.create(
            person=people["keeper"],
            seat_type="owner_elected",
            term_start=days_ago(9),
            ended_on=today + 20 * DAY,
            end_reason=SeatEndReason.MERGED,
        )
    client.force_login(people["board"])
    page = reverse("person_detail", args=[people["keeper"].pk])
    assert reverse("seat_end", args=[seat.pk]) in client.get(page).content.decode()
    end = {"seat": seat, "reason": SeatEndReason.RESIGNED, "actor": SYSTEM}
    with pytest.raises(services.CommunityError, match="already ends before"):
        services.end_board_seat(**end, ended_on=today + 30 * DAY)
    services.end_board_seat(**end, ended_on=today)
    with pytest.raises(services.CommunityError, match="already ended"):
        services.end_board_seat(**end, ended_on=today)


def test_a_merge_takes_both_people_in_one_order(people):
    dup, keeper = _get(_twin().pk), people["keeper"]
    with (
        system_access("t"),
        transaction.atomic(),
        CaptureQueriesContext(connection) as queries,
    ):
        merges._hold(max(dup.pk, keeper.pk), min(dup.pk, keeper.pk))
    (sql,) = [q["sql"] for q in queries if "FOR UPDATE" in q["sql"]]
    assert Person._meta.db_table in sql and "ORDER BY 1 ASC FOR UPDATE" in sql
