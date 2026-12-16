"""Merge duplicate people (D-MERGE, owner 2026-12-02): "if there's no login
or history, merge immediately ... If it's got history, then second board
member." What moves and what stays, the undo, the refusals (both logins,
one's own record, the proposer approving), setup mode, the pages and the
audit (ids only). Fictional data only."""

from __future__ import annotations

import time

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from audit.models import AuditEvent
from community import merges, name_changes, services
from community.models import (
    BoardSeat,
    ContactMethod,
    ContactMethodKind,
    MergeHow,
    Ownership,
    Person,
    PersonMergeProposal,
    PersonNameChange,
    SeatEndReason,
)
from community.tests.factories import LotFactory, days_ago, make_member
from core.append_only import AppendOnlyError
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _rules_before_0870(monkeypatch):
    """These tests walk the two-person path; the owner's starting values
    (D181 addendum) are tested in core/tests/test_approval_rules_start.py."""
    from core.tests.approval_before import before_0870

    before_0870(monkeypatch, "community.person_merge")


FRESH = {"method": "mfa", "type": "totp"}


def _req(rf, user, *, fresh=True):
    request = rf.post("/")
    request.user = user
    at = time.time() if fresh else time.time() - 3600
    request.session = {"account_authentication_methods": [{**FRESH, "at": at}]}
    return request


def _fresh_client(client, user):
    client.force_login(user)
    session = client.session
    session["account_authentication_methods"] = [{**FRESH, "at": time.time()}]
    session.save()


def _person(user):
    with system_access("t"):
        return Person.objects.get(user=user)


def _get(pk):
    with system_access("t"):
        return Person.objects.get(pk=pk)


@pytest.fixture
def w():
    lot, other = LotFactory(), LotFactory()
    keeper_user = make_member(lots=[lot])
    return {
        "lot": lot,
        "other_lot": other,
        "keeper_user": keeper_user,
        "keeper": _person(keeper_user),
        "board": make_member(board=True),
        "board2": make_member(board=True),
        "owner": make_member(lots=[other]),
    }


def _twin(name="Robin Twin", email=""):
    return services.record_person(display_name=name, email=email, actor=SYSTEM)


def _twin_with_history(w):
    dup = _twin()
    services.record_ownership(
        person=dup, lot=w["other_lot"], start_date=days_ago(100), actor=SYSTEM
    )
    return _get(dup.pk)


# --- What history means ------------------------------------------------------------------


def test_a_new_record_has_no_history_and_contact_details_are_not_history(w):
    dup = _twin(email="robin.twin@example.org")
    with system_access("t"):
        ContactMethod.objects.create(person=dup, kind=ContactMethodKind.PHONE, value="+12155550101")
    assert merges.history(dup) == []
    assert not merges.needs_second(dup)


def test_ownerships_name_changes_and_audit_events_are_history(w):
    dup = _twin()
    name_changes.apply(
        dup, display_name="Robin Twine", legal_name="", reason="typo", how="board", actor=SYSTEM
    )
    found = dict(merges.history(dup))
    assert found  # the name change row and its audit event
    assert any("name change" in k for k in found) and "audit events" in found
    assert merges.needs_second(dup)
    assert merges.needs_second(_twin_with_history(w))


def test_a_record_with_a_login_always_needs_a_second_board_member(w):
    assert merges.needs_second(w["keeper"])


# --- At once -------------------------------------------------------------------------------


def test_no_login_and_no_history_merges_at_once_and_only_contacts_move(rf, w):
    dup = _twin(email="robin.twin@example.org")
    with system_access("t"):
        ContactMethod.objects.create(person=dup, kind=ContactMethodKind.PHONE, value="+12155550101")
        ContactMethod.objects.create(
            person=dup, kind=ContactMethodKind.EMAIL, value="robin.extra@example.org"
        )
    row = merges.merge_now(dup, w["keeper"], actor=w["board"], request=_req(rf, w["board"]))
    assert row.how == MergeHow.AT_ONCE and not row.needs_second
    assert _get(dup.pk).merged_into_id == w["keeper"].pk
    with system_access("t"):
        kinds = set(ContactMethod.objects.filter(person=w["keeper"]).values_list("kind", "value"))
    # The phone moved; an email never goes onto a record with a sign-in.
    assert (ContactMethodKind.PHONE, "+12155550101") in kinds
    assert not any(v == "robin.extra@example.org" for _, v in kinds)
    assert _get(w["keeper"].pk).email != "robin.twin@example.org"
    event = AuditEvent.objects.get(action="person.merged")
    assert event.metadata == {
        "merge_id": row.pk,
        "duplicate_id": dup.pk,
        "keeper_id": w["keeper"].pk,
        "how": "at_once",
        "moved": 1,
    }
    assert "Robin" not in str(event.metadata) and "example" not in str(event.metadata)


def test_the_keeper_without_a_login_takes_the_email_only_where_it_has_none(rf, w):
    keeper = _twin(name="Robin Keeper")
    dup = _twin(email="robin.twin@example.org")
    merges.merge_now(dup, keeper, actor=w["board"], request=_req(rf, w["board"]))
    assert _get(keeper.pk).email == "robin.twin@example.org"
    other = _twin(name="Robin Third", email="third@example.org")
    merges.merge_now(other, keeper, actor=w["board"], request=_req(rf, w["board"]))
    assert _get(keeper.pk).email == "robin.twin@example.org"  # the keeper wins


def test_a_merge_needs_a_fresh_check(rf, w):
    with pytest.raises(merges.MergeFreshCheckNeeded):
        merges.merge_now(
            _twin(), w["keeper"], actor=w["board"], request=_req(rf, w["board"], fresh=False)
        )


def test_history_refuses_the_at_once_path(rf, w):
    dup = _twin_with_history(w)
    with pytest.raises(merges.MergeError, match="second board member"):
        merges.merge_now(dup, w["keeper"], actor=w["board"], request=_req(rf, w["board"]))
    assert _get(dup.pk).merged_into_id is None


# --- Second board member -----------------------------------------------------------------


def test_history_needs_a_second_board_member_and_ownership_moves(rf, w):
    dup = _twin_with_history(w)
    with system_access("t"):
        old = Ownership.objects.get(person=dup)
    done, proposal = merges.start(dup, w["keeper"], actor=w["board"], request=_req(rf, w["board"]))
    assert done == "proposed" and isinstance(proposal, PersonMergeProposal)
    # The proposer cannot approve (not in setup mode).
    with pytest.raises(merges.MergeError, match="different board member"):
        merges.decide(proposal, decision="approve", actor=w["board"], request=_req(rf, w["board"]))
    # Nor can a second one without a fresh check.
    with pytest.raises(merges.MergeFreshCheckNeeded):
        merges.decide(
            proposal,
            decision="approve",
            actor=w["board2"],
            request=_req(rf, w["board2"], fresh=False),
        )
    row = merges.decide(
        proposal, decision="approve", actor=w["board2"], request=_req(rf, w["board2"])
    )
    assert row.how == MergeHow.SECOND and row.needs_second
    with system_access("t"):
        old.refresh_from_db()
        new = Ownership.objects.active().get(person=w["keeper"], lot=w["other_lot"])
        proposal.refresh_from_db()
    assert old.end_date is not None  # ended, never deleted or reassigned
    assert old.person_id == dup.pk
    assert (new.start_date, new.account_id) == (old.start_date, old.account_id)
    assert proposal.outcome == "approved" and proposal.decided_by == w["board2"]
    assert _get(dup.pk).merged_into_id == w["keeper"].pk


def test_an_ended_overlapping_row_never_costs_the_keeper_the_current_home(rf, w):
    """Aikido #21: the keeper held the home once, ending after the
    duplicate's (still open) ownership began. The merge used to skip the new
    row and end the duplicate's, leaving the home with no current owner."""
    dup = _twin_with_history(w)  # owns other_lot from 100 days ago, open
    earlier = services.record_ownership(
        person=w["keeper"], lot=w["other_lot"], start_date=days_ago(300), actor=SYSTEM
    )
    with system_access("t"):
        Ownership.objects.filter(pk=earlier.pk).update(end_date=days_ago(50))
    _done, proposal = merges.start(
        dup, w["keeper"], actor=w["board"], request=_req(rf, w["board"])
    )
    merges.decide(proposal, decision="approve", actor=w["board2"], request=_req(rf, w["board2"]))
    with system_access("t"):
        current = Ownership.objects.active().get(person=w["keeper"], lot=w["other_lot"])
        assert not Ownership.objects.active().filter(person=dup).exists()
    assert current.start_date == days_ago(50)


def test_the_chosen_mailing_home_moves_with_the_address_and_comes_back_on_undo(rf, w):
    """Aikido #59: the duplicate's mailing choice keeps its home (mail_lot)."""
    from community.models import ContactProfile

    dup = _twin_with_history(w)
    with system_access("t"):
        ContactProfile.objects.create(
            person=dup,
            mail_street="9 Forwarding Rd",
            mail_city="Anytown",
            mail_state="PA",
            mail_zip="19380",
            mail_to_home=True,
            mail_lot=w["other_lot"],
        )
    _done, proposal = merges.start(
        dup, w["keeper"], actor=w["board"], request=_req(rf, w["board"])
    )
    merge = merges.decide(
        proposal, decision="approve", actor=w["board2"], request=_req(rf, w["board2"])
    )
    with system_access("t"):
        assert ContactProfile.objects.get(person=w["keeper"]).mail_lot_id == w["other_lot"].pk
    _done, undo = merges.start_undo(merge, actor=w["board2"], request=_req(rf, w["board2"]))
    merges.decide(undo, decision="approve", actor=w["board"], request=_req(rf, w["board"]))
    with system_access("t"):
        assert ContactProfile.objects.get(person=w["keeper"]).mail_lot_id is None


def test_seats_move_as_new_records_with_a_citation(rf, w):
    dup = _twin_with_history(w)
    services.record_board_seat(
        person=dup, seat_type="owner_elected", term_start=days_ago(30), actor=SYSTEM
    )
    _, proposal = merges.start(dup, w["keeper"], actor=w["board"], request=_req(rf, w["board"]))
    merges.decide(proposal, decision="approve", actor=w["board2"], request=_req(rf, w["board2"]))
    with system_access("t"):
        ended = BoardSeat.objects.get(person=dup)
        moved = BoardSeat.objects.active().get(person=w["keeper"])
    assert ended.end_reason == SeatEndReason.MERGED and ended.ended_on is not None
    assert moved.citation == merges.MERGED_CITATION
    # Review 0.84.0 L6 (0.85.0): audited like any seat's end, ids only.
    event = AuditEvent.objects.get(action="seat.ended", target_id=str(ended.pk))
    assert event.metadata == {
        "person_id": dup.pk,
        "kept_by": w["keeper"].pk,
        "ended_on": ended.ended_on.isoformat(),
        "reason": SeatEndReason.MERGED,
    }


def test_a_party_cannot_propose_or_approve(rf, w):
    lot = LotFactory()
    board_owner = make_member(board=True, lots=[lot])
    dup = _twin()
    services.record_ownership(person=dup, lot=lot, start_date=days_ago(10), actor=SYSTEM)
    keeper = _twin(name="Robin Keeper")
    with pytest.raises(merges.MergeError, match="share a home"):
        merges.propose("merge", dup, keeper, actor=board_owner, request=_req(rf, board_owner))
    proposal = merges.propose("merge", dup, keeper, actor=w["board"], request=_req(rf, w["board"]))
    with pytest.raises(merges.MergeError, match="share a home"):
        merges.decide(
            proposal, decision="approve", actor=board_owner, request=_req(rf, board_owner)
        )
    # Never one's own record.
    me = _person(w["board"])
    with pytest.raises(merges.MergeError, match="your own record"):
        merges.merge_now(_twin(), me, actor=w["board"], request=_req(rf, w["board"]))
    assert AuditEvent.objects.filter(
        action="policy.own_matter_refused", metadata__area="person_merge"
    ).exists()


def test_both_logins_are_refused_and_the_login_is_always_kept(rf, w):
    other = _person(w["owner"])
    with pytest.raises(merges.MergeError, match="Both records have a sign-in"):
        merges.start(other, w["keeper"], actor=w["board"], request=_req(rf, w["board"]))
    with pytest.raises(merges.MergeError, match="must be the one kept"):
        merges.start(w["keeper"], _twin(), actor=w["board"], request=_req(rf, w["board"]))
    assert AuditEvent.objects.filter(action="person.merge_refused").count() == 2
    assert not PersonMergeProposal.objects.unscoped("t").exists()


def test_the_manager_and_owners_have_no_merge_power(rf, w):
    with pytest.raises(PermissionDenied):
        merges.merge_now(_twin(), _twin(), actor=w["owner"], request=_req(rf, w["owner"]))


# --- Append-only and the undo ------------------------------------------------------------


def test_append_only_history_stays_on_the_duplicate(rf, w):
    dup = _twin_with_history(w)
    change = name_changes.apply(
        dup, display_name="Robin Twine", legal_name="", reason="typo", how="board", actor=SYSTEM
    )
    _, proposal = merges.start(dup, w["keeper"], actor=w["board"], request=_req(rf, w["board"]))
    row = merges.decide(
        proposal, decision="approve", actor=w["board2"], request=_req(rf, w["board2"])
    )
    with system_access("t"):
        assert PersonNameChange.objects.get(pk=change.pk).person_id == dup.pk
    with pytest.raises(AppendOnlyError):
        row.save()
    with pytest.raises(AppendOnlyError):
        row.delete()


def test_undo_is_exact_and_follows_the_merge_rule(rf, w):
    dup = _twin_with_history(w)
    services.record_board_seat(
        person=dup, seat_type="owner_elected", term_start=days_ago(30), actor=SYSTEM
    )
    _, proposal = merges.start(dup, w["keeper"], actor=w["board"], request=_req(rf, w["board"]))
    merge = merges.decide(
        proposal, decision="approve", actor=w["board2"], request=_req(rf, w["board2"])
    )
    done, undo = merges.start_undo(merge, actor=w["board2"], request=_req(rf, w["board2"]))
    assert done == "proposed"
    with pytest.raises(merges.MergeError, match="different board member"):
        merges.decide(undo, decision="approve", actor=w["board2"], request=_req(rf, w["board2"]))
    back = merges.decide(undo, decision="approve", actor=w["board"], request=_req(rf, w["board"]))
    assert back.undoes_id == merge.pk and back.action == "unmerge"
    assert _get(dup.pk).merged_into_id is None
    with system_access("t"):
        assert Ownership.objects.active().filter(person=dup, lot=w["other_lot"]).count() == 1
        assert not Ownership.objects.active().filter(person=w["keeper"], lot=w["other_lot"])
        assert BoardSeat.objects.active().filter(person=dup).count() == 1
        assert not BoardSeat.objects.active().filter(person=w["keeper"]).exists()
        # Every row the merge made is still there (ended), none deleted.
        assert Ownership.objects.filter(person=w["keeper"], lot=w["other_lot"]).count() == 1
    assert merges.undo_refusal(merge) == "This merge has already been undone."
    assert AuditEvent.objects.get(action="person.unmerged").metadata["undoes_id"] == merge.pk


def test_an_at_once_merge_is_undone_at_once_and_copies_go(rf, w):
    keeper = _twin(name="Robin Keeper")
    dup = _twin(email="robin.twin@example.org")
    with system_access("t"):
        ContactMethod.objects.create(person=dup, kind=ContactMethodKind.PHONE, value="+12155550102")
    merge = merges.merge_now(dup, keeper, actor=w["board"], request=_req(rf, w["board"]))
    done, _ = merges.start_undo(merge, actor=w["board"], request=_req(rf, w["board"]))
    assert done == "undone"
    with system_access("t"):
        assert not ContactMethod.objects.filter(person=keeper).exists()
    assert _get(keeper.pk).email == "" and _get(dup.pk).merged_into_id is None


# --- Setup mode ----------------------------------------------------------------------------


def test_setup_mode_lets_the_proposer_approve_alone_with_a_fresh_check(rf, w):
    from core import setup_mode
    from core.models import SoloApproval

    setup_mode.start(reason="fresh install")
    dup = _twin_with_history(w)
    _, proposal = merges.start(dup, w["keeper"], actor=w["board"], request=_req(rf, w["board"]))
    row = merges.decide(
        proposal, decision="approve", actor=w["board"], request=_req(rf, w["board"])
    )
    assert row.how == MergeHow.ALONE
    assert SoloApproval.objects.filter(action="person.merge").exists()
    # Own records are never waived.
    with pytest.raises(merges.MergeError, match="your own record"):
        merges.start(_twin(), _person(w["board"]), actor=w["board"], request=_req(rf, w["board"]))


# --- Pages ---------------------------------------------------------------------------------


def test_the_pages_merge_at_once_and_redirect(client, w):
    dup = _twin()
    _fresh_client(client, w["board"])
    page = client.get(reverse("person_detail", args=[dup.pk]))
    assert b"Merge with another record" in page.content
    url = reverse("person_merge_confirm", args=[dup.pk]) + f"?into={w['keeper'].pk}"
    page = client.get(url)
    assert page.status_code == 200 and b"merges at once" in page.content
    assert b"What stays on" in page.content
    response = client.post(reverse("person_merge_confirm", args=[dup.pk]), {"into": w["keeper"].pk})
    assert response.status_code == 302
    # The merged record's page opens the keeper's, which shows it.
    assert client.get(reverse("person_detail", args=[dup.pk])).url == reverse(
        "person_detail", args=[w["keeper"].pk]
    )
    keeper_page = client.get(reverse("person_detail", args=[w["keeper"].pk]))
    assert b"Also recorded as" in keeper_page.content
    assert client.get(reverse("person_merged", args=[dup.pk])).status_code == 200
    # Hidden from the people list and the picker.
    assert b"Robin Twin" not in client.get(reverse("people") + "?q=Robin").content


def test_the_confirm_page_says_a_second_board_member_is_needed(client, w):
    dup = _twin_with_history(w)
    _fresh_client(client, w["board"])
    page = client.get(reverse("person_merge_confirm", args=[dup.pk]) + f"?into={w['keeper'].pk}")
    assert b"a second board member must approve" in page.content
    client.post(reverse("person_merge_confirm", args=[dup.pk]), {"into": w["keeper"].pk})
    proposal = PersonMergeProposal.objects.unscoped("t").get(duplicate=dup)
    # The second board member sees it in My items; the proposer does not.
    from core.my_items import items_for

    assert any("Merge Robin Twin" in i.title for i in items_for(w["board2"]))
    assert not any("Merge Robin Twin" in i.title for i in items_for(w["board"]))
    _fresh_client(client, w["board2"])
    assert client.get(reverse("person_merge_proposal", args=[proposal.pk])).status_code == 200
    client.post(reverse("person_merge_decide", args=[proposal.pk]), {"decision": "approve"})
    assert _get(dup.pk).merged_into_id == w["keeper"].pk


def test_the_duplicate_warning_offers_a_merge_when_records_already_repeat(client, w):
    _twin(email="robin.twin@example.org")
    _twin(email="robin.twin@example.org")
    client.force_login(w["board"])
    page = client.post(
        reverse("people"), {"display_name": "Robin Twin", "email": "robin.twin@example.org"}
    )
    assert b"Merge into the existing record" in page.content


def test_owners_reach_none_of_it(client, w):
    dup = _twin()
    merge = merges.merge_now(dup, _twin(name="Robin Keeper"), actor=SYSTEM)
    proposal = merges.propose("merge", _twin(name="Robin Third"), _twin(), actor=w["board"])
    client.force_login(w["keeper_user"])
    for url in (
        reverse("person_merge", args=[dup.pk]),
        reverse("person_merge_confirm", args=[dup.pk]) + "?into=1",
        reverse("person_merged", args=[dup.pk]),
        reverse("person_merge_proposal", args=[proposal.pk]),
        reverse("person_unmerge", args=[merge.pk]),
    ):
        assert client.get(url).status_code in (403, 404), url
    response = client.post(
        reverse("person_merge_decide", args=[proposal.pk]), {"decision": "approve"}
    )
    assert response.status_code in (403, 404)
    proposal.refresh_from_db()
    assert proposal.outcome == ""
