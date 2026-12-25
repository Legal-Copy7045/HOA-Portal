"""Catch-up 0.174: a choice is recorded on what the person saw (vendor reviews, the
batch page, the register import, a home sale), and merging people keeps the endings
their seats, roles and homes already had."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from community import merges, retention, services, transfer_flow
from community import register_import as ri
from community import vendor_reviews as reviews
from community.models import (
    BoardSeat,
    OfficeHolding,
    Ownership,
    PersonMerge,
    ReviewDecision,
    Role,
    RoleAssignment,
    SeatEndReason,
)
from community.tests import test_person_merge as merging
from community.tests import test_retention as kept
from community.tests import test_transfer_flow as sale
from community.tests import test_vendor_reviews as vendors
from community.tests.factories import LotFactory, days_ago
from community.tests.test_person_merge import _get, _person, _twin
from core import batch_decisions
from core.decisions_views import LIST_FIELD
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db

DAY = datetime.timedelta(days=1)

# Their worlds, by names that say which.
people, home, review_world = merging.w, sale.w, vendors.w


# --- Merging people ------------------------------------------------------------------------


def _merge(dup, keeper, w):
    with system_access("t"), transaction.atomic():
        moved = merges._move_items(dup, keeper, w["board"])
        return PersonMerge.objects.create(
            action="merge",
            how="at_once",
            duplicate=dup,
            keeper=keeper,
            moved=moved,
            done_by=w["board"],
        )


def test_endings_already_recorded_survive_a_merge_and_its_undo(people):
    w, today = people, timezone.localdate()
    dup, keeper = _get(_twin().pk), w["keeper"]
    later, sooner = today + 40 * DAY, today + 10 * DAY
    with system_access("t"):
        BoardSeat.objects.create(
            person=dup,
            seat_type="owner_elected",
            term_start=today - 30 * DAY,
            ended_on=later,
            end_reason=SeatEndReason.RESIGNED,
        )
        OfficeHolding.objects.create(
            person=dup, office="secretary", start_date=today + 5 * DAY, end_date=later
        )
        RoleAssignment.objects.create(
            person=dup, role=Role.AUDITOR, start_date=today + 5 * DAY, end_date=later
        )
        # The keeper's own share of this home ends sooner than the duplicate's.
        for person, end in ((dup, None), (keeper, sooner)):
            Ownership.objects.create(
                person=person,
                lot=w["other_lot"],
                account=w["other_lot"].accounts.first(),
                start_date=today - 60 * DAY,
                end_date=end,
            )
    merge = _merge(dup, keeper, w)
    with system_access("t"):
        seat = BoardSeat.objects.get(person=keeper)
        assert (seat.ended_on, seat.end_reason) == (later, SeatEndReason.RESIGNED)
        homes = Ownership.objects.filter(person=keeper, lot=w["other_lot"]).order_by("start_date")
        # No gap once the keeper's own share ends, and no overlap before.
        assert [(o.start_date, o.end_date) for o in homes] == [
            (today - 60 * DAY, sooner),
            (sooner, None),
        ]
        merges._move_back(merge, w["board"])
        seat = BoardSeat.objects.filter(person=dup).latest("pk")
        assert (seat.term_start, seat.ended_on, seat.end_reason) == (
            today,
            later,
            SeatEndReason.RESIGNED,
        )
        office = OfficeHolding.objects.filter(person=dup).latest("pk")
        assert (office.start_date, office.end_date) == (today + 5 * DAY, later)
        role = RoleAssignment.objects.filter(person=dup).latest("pk")
        assert (role.start_date, role.end_date) == (today + 5 * DAY, later)


def test_an_undo_restores_an_ending_the_keeper_never_took_over(people):
    """The keeper already had the role, so none was made for them: its end is in the
    merge's own record."""
    w, today = people, timezone.localdate()
    dup, keeper, until = _get(_twin().pk), w["keeper"], today + 20 * DAY
    with system_access("t"):
        RoleAssignment.objects.create(person=keeper, role=Role.AUDITOR, start_date=days_ago(9))
        RoleAssignment.objects.create(
            person=dup, role=Role.AUDITOR, start_date=days_ago(9), end_date=until
        )
    merge = _merge(dup, keeper, w)
    with system_access("t"):
        merges._move_back(merge, w["board"])
        role = RoleAssignment.objects.filter(person=dup).latest("pk")
        assert (role.start_date, role.end_date) == (today, until)
        assert RoleAssignment.objects.filter(person=keeper).get().end_date is None


def test_an_undo_restores_a_home_ending_only_the_duplicate_had(people):
    w, today = people, timezone.localdate()
    dup, keeper, until = _get(_twin().pk), w["keeper"], today + 30 * DAY
    with system_access("t"):
        for person, end in ((dup, until), (keeper, None)):
            Ownership.objects.create(
                person=person,
                lot=w["other_lot"],
                account=w["other_lot"].accounts.first(),
                start_date=today - 60 * DAY,
                end_date=end,
            )
    merge = _merge(dup, keeper, w)
    with system_access("t"):
        assert Ownership.objects.filter(person=keeper, lot=w["other_lot"]).count() == 1
        merges._move_back(merge, w["board"])
        back = Ownership.objects.filter(person=dup, lot=w["other_lot"]).latest("pk")
        assert back.end_date == until  # was open: they stayed an owner


def test_an_undo_after_the_recorded_ending_keeps_that_day(people, monkeypatch):
    w, today = people, timezone.localdate()
    dup, keeper, until = _get(_twin().pk), w["keeper"], today + 10 * DAY
    with system_access("t"):
        for person, end in ((dup, until), (keeper, None)):
            Ownership.objects.create(
                person=person,
                lot=w["other_lot"],
                account=w["other_lot"].accounts.first(),
                start_date=today - 60 * DAY,
                end_date=end,
            )
    merge = _merge(dup, keeper, w)
    monkeypatch.setattr(merges, "today", lambda: today + 20 * DAY)
    with system_access("t"):
        merges._move_back(merge, w["board"])
        back = Ownership.objects.filter(person=dup, lot=w["other_lot"]).latest("pk")
    assert (back.start_date, back.end_date) == (today, until)


def test_a_role_that_lasts_longer_on_the_duplicate_goes_on_after_the_keepers(people):
    w, today = people, timezone.localdate()
    dup, keeper, sooner = _get(_twin().pk), w["keeper"], today + 10 * DAY
    with system_access("t"):
        for person, end in ((dup, None), (keeper, sooner)):
            RoleAssignment.objects.create(
                person=person, role=Role.AUDITOR, start_date=days_ago(9), end_date=end
            )
            BoardSeat.objects.create(
                person=person,
                seat_type="owner_elected",
                term_start=days_ago(9),
                ended_on=end,
                end_reason=SeatEndReason.RESIGNED if end else "",
            )
    merge = _merge(dup, keeper, w)
    with system_access("t"):
        roles = RoleAssignment.objects.filter(person=keeper).order_by("start_date")
        assert [(r.start_date, r.end_date) for r in roles] == [
            (days_ago(9), sooner),
            (sooner, None),
        ]
        seats = BoardSeat.objects.filter(person=keeper).order_by("term_start")
        assert [(s.term_start, s.ended_on) for s in seats] == [
            (days_ago(9), sooner),
            (sooner, None),
        ]
        merges._move_back(merge, w["board"])
        role = RoleAssignment.objects.filter(person=dup).latest("pk")
        assert (role.start_date, role.end_date) == (today, None)


# --- Vendor reviews ------------------------------------------------------------------------


def _edit(w, review, text):
    return reviews.edit_review(actor=w["owner_a"], review=review, **{**vendors.WORK, "text": text})


def test_a_review_changed_since_the_page_opened_is_not_approved(client, review_world):
    w = review_world
    review = vendors._review(w)
    client.force_login(w["board2"])
    page = client.get(reverse("vendor_review_moderation"))
    version = page.context["cards"][0]["rev"].pk
    assert f'name="version" value="{version}"' in page.content.decode()
    _edit(w, review, "Different words, sent after the board opened the page.")
    url = reverse("vendor_review_decide", args=[review.pk, "approve"])
    answer = client.post(url, {"version": version}, follow=True)
    assert "changed this review since you opened the page" in answer.content.decode()
    assert not ReviewDecision.objects.unscoped("t").exists()
    review.refresh_from_db()
    client.post(url, {"version": review.latest_revision_id})
    review.refresh_from_db()
    assert review.shown_revision_id == review.latest_revision_id


def test_the_batch_page_records_only_the_version_it_listed(review_world):
    w = review_world
    review = vendors._review(w)
    row = next(r for r in batch_decisions.waiting(w["board2"]) if r["kind"] == "vendor_review")
    review.refresh_from_db()
    assert row["seen"] == str(review.latest_revision_id)
    _edit(w, review, "Different words, sent after the board made its choice.")
    chosen = batch_decisions.Decision("vendor_review", review.pk, "approve", "", row["seen"])
    (outcome,) = batch_decisions.record_all([chosen], actor=w["board2"])
    assert not outcome.ok and "Read the new version" in outcome.message
    assert not ReviewDecision.objects.unscoped("t").exists()


def test_a_list_checked_in_another_tab_is_not_the_one_recorded(client, review_world):
    w = review_world
    review = vendors._review(w)
    client.force_login(w["board2"])
    here, key = reverse("decisions"), f"vendor_review_{review.pk}"
    review.refresh_from_db()
    seen = {f"seen_{key}": review.latest_revision_id}  # as the page carries it
    client.post(here, {"action": "review", f"choice_{key}": "approve", **seen})
    first = client.get(here + "?review=1").context["list_id"]
    client.post(
        here,
        {"action": "review", f"choice_{key}": "object", f"note_{key}": "Names a neighbor", **seen},
    )
    answer = client.post(here, {"action": "confirm", LIST_FIELD: first}, follow=True)
    assert "chosen other decisions since then" in answer.content.decode()
    assert not ReviewDecision.objects.unscoped("t").exists()
    second = answer.context["list_id"]
    assert second != first
    client.post(here, {"action": "confirm", LIST_FIELD: second})
    assert ReviewDecision.objects.unscoped("t").get().outcome == ReviewDecision.Outcome.DECLINED


# --- The register import -------------------------------------------------------------------


def _check(portal):
    conflict = ri.Conflict(4, "address", "Different", portal=portal, file="4 File Way", choice=True)
    return ri.Check(rows=1, lots={}, problems=[], conflicts=[conflict])


def test_a_portal_value_changed_since_the_check_needs_a_new_check():
    first = _check("4 Portal Way").fingerprint()
    assert first == _check("4 Portal Way").fingerprint()
    assert first != _check("4 Corrected Way").fingerprint()
    assert "Way" not in first
    a = ri.Check(rows=1, lots={}, problems=[], emails=[{"lot": 1, "person_id": 5, "email": "a@x"}])
    b = ri.Check(rows=1, lots={}, problems=[], emails=[{"lot": 1, "person_id": 6, "email": "a@x"}])
    assert a.fingerprint() != b.fingerprint()


# --- Clearing former owners' details -------------------------------------------------------


def test_someone_who_came_back_while_it_ran_keeps_their_details(monkeypatch):
    person = kept._former_owner(800)
    real, looks = retention.candidates, []

    def candidates(on=None, days=None):
        found = real(on, days)
        if not looks:
            looks.append(found)
            services.record_ownership(
                person=person, lot=LotFactory(), start_date=days_ago(1), actor=SYSTEM
            )
        return found

    monkeypatch.setattr(retention, "candidates", candidates)
    retention.run(actor=SYSTEM)
    assert [c.person.pk for c in looks[0]] == [person.pk]
    assert kept._profile(person).phone == "555-0101"


# --- A home sale ---------------------------------------------------------------------------


def _draft(client, w):
    sale._fresh_client(client, w["board"])
    client.post(
        reverse("lot_transfer_sale", args=[w["lot"].pk]),
        {
            "transfer_date": sale.TODAY.isoformat(),
            "kind": "sale",
            "contribution_method": "charge",
        },
    )
    owners = reverse("lot_transfer_owners", args=[w["lot"].pk])
    client.post(owners, {"action": "add_new", **sale.BUYER_EMAIL})
    review = client.get(reverse("lot_transfer_review", args=[w["lot"].pk]))
    return review.context["confirm_token"]


@pytest.mark.parametrize("change", ["sale", "add", "remove"])
def test_a_review_opened_before_the_sale_changed_confirms_nothing(client, home, change):
    w = home
    token = _draft(client, w)
    owners = reverse("lot_transfer_owners", args=[w["lot"].pk])
    if change == "sale":
        client.post(
            reverse("lot_transfer_sale", args=[w["lot"].pk]),
            {
                "transfer_date": (sale.TODAY - DAY).isoformat(),
                "kind": "sale",
                "contribution_method": "charge",
            },
        )
    elif change == "add":
        client.post(owners, {"action": "add_new", **sale.BUYER_PAPER})
    else:
        client.post(owners, {"action": "add_new", **sale.BUYER_PAPER})
        token = client.get(reverse("lot_transfer_review", args=[w["lot"].pk])).context[
            "confirm_token"
        ]
        client.post(owners, {"action": "remove:n0"})
    url = reverse("lot_transfer_review", args=[w["lot"].pk])
    answer = client.post(url, {"action": "confirm", "confirm_token": token}, follow=True)
    assert "This review is out of date" in answer.content.decode()
    with system_access("t"):
        assert Ownership.objects.filter(lot=w["lot"], end_date__isnull=True).count() == 1


def test_a_refused_confirm_shows_again_what_was_ticked(client, home):
    w = home
    token = _draft(client, w)
    url = reverse("lot_transfer_review", args=[w["lot"].pk])
    refused = mock.patch.object(
        transfer_flow, "complete", side_effect=transfer_flow.TransferFlowError("Not yet.")
    )
    with refused:
        page = client.post(url, {"action": "confirm", "confirm_token": token}, follow=True)
    assert "Not yet." in page.content.decode() and not page.context["invite_ticked"]
    assert client.session[transfer_flow.SESSION_PREFIX + str(w["lot"].pk)]["seller_choices"]
    token = page.context["confirm_token"]
    with refused:
        page = client.post(
            url, {"action": "confirm", "confirm_token": token, "invite": "1"}, follow=True
        )
    assert page.context["invite_ticked"]
    assert not page.context["tell_ticked"]  # it was not in what was sent either
    already = mock.patch.object(
        transfer_flow, "complete", side_effect=transfer_flow.AlreadyConfirmed("Done.")
    )
    draft = client.session[transfer_flow.SESSION_PREFIX + str(w["lot"].pk)]
    with already:  # a second press: the session is left to the one that recorded it
        client.post(url, {"action": "confirm", "confirm_token": token})
    assert client.session[transfer_flow.SESSION_PREFIX + str(w["lot"].pk)] == draft
    with mock.patch.object(transfer_flow, "already_confirmed", return_value=True):
        # Also when the choices no longer fit: the buyers own the home by now.
        client.post(url, {"action": "confirm", "confirm_token": token, "tell": "1"})
    assert client.session[transfer_flow.SESSION_PREFIX + str(w["lot"].pk)] == draft


@pytest.mark.parametrize(
    ("missing", "words"),
    [("invite.send", "let you send invitations"), ("person.manage", "mailing address")],
)
def test_a_follow_up_the_member_may_not_do_is_said_before_the_sale(home, missing, words):
    from core import policy

    w, real = home, policy.can
    data = {
        "sale": {"transfer_date": sale.TODAY.isoformat(), "kind": "sale", "contribution": None},
        "existing": [],
        "new": [
            {
                "name": "Avery Buyer",
                "email": "avery.buyer@example.org",
                "phone": "",
                "street": "",
                "unit": "",
                "city": "",
                "state": "",
                "zip": "",
            }
        ],
    }
    choices = {w["seller_person"].pk: {"post": True, "address": sale.FORWARD}}
    with (
        mock.patch.object(
            transfer_flow, "can", lambda u, p, *a, **k: p != missing and real(u, p, *a, **k)
        ),
        pytest.raises(transfer_flow.TransferFlowError, match=words),
    ):
        transfer_flow.complete(
            w["lot"],
            data,
            invite=True,
            tell=False,
            actor=w["board"],
            choices=choices,
        )
    with system_access("t"):
        assert Ownership.objects.get(lot=w["lot"]).end_date is None
    assert _person(w["seller"]).pk == w["seller_person"].pk


# --- The assistant ------------------------------------------------------------------------


def test_the_mark_of_what_someone_may_see_survives_a_restart():
    """A set of words prints in another order after each start of Python."""
    import os
    import subprocess  # nosec B404
    import sys

    from community.assistant_views import _stable

    code = "print(repr(frozenset({'owner', 'board', 'arc_reviewer', 'former_owner'})))"
    orders = {
        subprocess.run(  # noqa: S603  # nosec B603
            [sys.executable, "-c", code],
            env={**os.environ, "PYTHONHASHSEED": str(seed)},
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for seed in range(1, 8)
    }
    assert len(orders) > 1  # why the sets are put in order first
    words = ["owner", "board", "arc_reviewer"]
    assert _stable(frozenset(words)) == sorted(words)
    assert _stable({"a": {3, 1}, "b": (frozenset({"y", "x"}),)}) == [
        ("'a'", [1, 3]),
        ("'b'", [["x", "y"]]),
    ]
