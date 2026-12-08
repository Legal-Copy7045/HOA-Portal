"""Owner 2026-12-02: a home added as affected on an ARC request is also put
on the neighbor acknowledgement list and asked; the acknowledgement shows on
the neighbor's My items and dashboard, and in "View as a person" (read-only),
never to an unrelated owner. Homes whose owners have no login are asked on
the printed form and still count as asked."""

import datetime

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from arc import services as arc
from arc import signoffs
from arc.models import ArcState, SignoffRequest, SignoffState
from audit.models import AuditEvent
from community import services as community
from community.models import Person, Role
from community.tests.factories import LotFactory, days_ago, make_member
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db


@pytest.fixture
def w(settings):
    settings.PORTAL_BASE_URL = "https://portal.example.com"
    settings.SEED_DEMO_ALLOWED = True  # View as a person: test systems only
    settings.DEPLOYMENT_STAGE = "poc"
    lot, side_lot, far_lot, paper_lot, empty_lot, unrelated_lot = (LotFactory() for _ in range(6))
    paper_person = community.record_person(display_name="Pat Paper", actor=SYSTEM)
    community.record_ownership(
        person=paper_person, lot=paper_lot, start_date=days_ago(400), actor=SYSTEM
    )
    return {
        "lot": lot,
        "far_lot": far_lot,
        "paper_lot": paper_lot,
        "empty_lot": empty_lot,
        "owner": make_member(lots=[lot]),
        "side_neighbor": make_member(lots=[side_lot]),
        "far_owner": make_member(lots=[far_lot]),
        "paper_person": paper_person,
        "unrelated": make_member(lots=[unrelated_lot]),
        "board": make_member(board=True),
        "manager": make_member(roles=[Role.MANAGER]),
        "side_lot": side_lot,
    }


def _in_review(w):
    signoffs.set_neighbors(w["lot"], left=w["side_lot"], actor=w["board"])
    req = arc.create_request(
        lot=w["lot"], title="Rear deck", description="12 by 16 ft", actor=w["owner"]
    )
    with system_access("t"):
        SignoffRequest.objects.filter(arc_request=req).update(state=SignoffState.APPROVED)
    arc.ARC.apply(req, "submit", actor=w["owner"])
    return arc.ARC.apply(req, "accept", actor=w["manager"])


def _rows(req):
    with system_access("t"):
        return {s.lot_id: s for s in SignoffRequest.objects.filter(arc_request=req)}


def _add(w, req, lots, actor=None, capture=None):
    with capture(execute=True):
        return arc.set_affected_lots(req, [w["side_lot"], *lots], actor=actor or w["manager"])


def test_adding_an_affected_home_asks_it_and_keeps_the_review_going(
    w, django_capture_on_commit_callbacks
):
    req = _in_review(w)
    mail.outbox.clear()
    asked = _add(
        w,
        req,
        [w["far_lot"], w["paper_lot"], w["empty_lot"]],
        capture=django_capture_on_commit_callbacks,
    )
    rows = _rows(req)
    # Homes with owners are on the list; a home with nobody on the deed is not.
    assert asked == 2 and w["empty_lot"].pk not in rows
    far, paper = rows[w["far_lot"].pk], rows[w["paper_lot"].pk]
    assert far.state == paper.state == SignoffState.PENDING
    # Asked at once: an email with the signed-in link; the paper home is asked
    # on the printed form but counts as asked (deadline, My items once signed in).
    assert far.sent_at is not None and paper.sent_at is not None
    (message,) = mail.outbox
    assert message.to == [w["far_owner"].email]
    assert reverse("signoff_detail", args=[far.pk]) in message.body
    assert "12 by 16" not in message.body
    req.refresh_from_db()
    assert req.state == ArcState.IN_REVIEW  # never back to awaiting acknowledgements
    event = AuditEvent.objects.filter(action="arc.affected_lots_set").latest("pk")
    assert event.metadata["asked"] == 2
    assert AuditEvent.objects.filter(action="arc.signoffs_sent").exists()
    assert AuditEvent.objects.filter(action="arc.signoff_added").count() == 2


def test_no_duplicates_when_saved_again(w, django_capture_on_commit_callbacks):
    req = _in_review(w)
    _add(w, req, [w["far_lot"]], capture=django_capture_on_commit_callbacks)
    mail.outbox.clear()
    again = _add(w, req, [w["far_lot"]], capture=django_capture_on_commit_callbacks)
    assert again == 0 and not mail.outbox
    with system_access("t"):
        assert SignoffRequest.objects.filter(arc_request=req, lot=w["far_lot"]).count() == 1


def test_a_plan_neighbor_the_board_removed_is_not_asked_again_on_a_resave(
    w, django_capture_on_commit_callbacks
):
    req = _in_review(w)
    with system_access("t"):
        SignoffRequest.objects.filter(arc_request=req, lot=w["side_lot"]).update(
            state=SignoffState.WITHDRAWN
        )
    assert _add(w, req, [], capture=django_capture_on_commit_callbacks) == 0
    assert _rows(req)[w["side_lot"].pk].state == SignoffState.WITHDRAWN


def _submitted(w):
    signoffs.set_neighbors(w["lot"], left=w["side_lot"], actor=w["board"])
    req = arc.create_request(lot=w["lot"], title="Shed", description="8 by 10", actor=w["owner"])
    with system_access("t"):
        SignoffRequest.objects.filter(arc_request=req).update(state=SignoffState.APPROVED)
    arc.ARC.apply(req, "submit", actor=w["owner"])  # submitted: removing is allowed
    return req


def test_removing_an_affected_home_withdraws_its_waiting_acknowledgement(
    client, w, django_capture_on_commit_callbacks
):
    """BUG-004: no longer reminded, and the neighbor can no longer open it."""
    req = _submitted(w)
    _add(w, req, [w["far_lot"], w["paper_lot"]], capture=django_capture_on_commit_callbacks)
    rows = _rows(req)
    far, paper = rows[w["far_lot"].pk], rows[w["paper_lot"].pk]
    # The paper home answered on the printed form before it was removed.
    signoffs.respond(
        paper, position="acknowledged", signer_name="Pat Paper", channel="paper", actor=w["manager"]
    )
    with django_capture_on_commit_callbacks(execute=True):
        arc.set_affected_lots(req, [w["side_lot"]], actor=w["manager"])
    rows = _rows(req)
    assert rows[w["far_lot"].pk].state == SignoffState.WITHDRAWN  # kept, marked, never deleted
    assert rows[w["paper_lot"].pk].state == SignoffState.ACKNOWLEDGED  # answered: on record
    assert rows[w["side_lot"].pk].state == SignoffState.APPROVED  # plan neighbor untouched
    event = AuditEvent.objects.filter(action="arc.affected_lots_set").latest("pk")
    assert event.metadata["withdrawn"] == 1
    assert (
        AuditEvent.objects.filter(
            action="arc.signoff_withdrawn", metadata__reason="affected_home_removed"
        ).count()
        == 1
    )
    # Not reminded, not on the neighbor's list, and the page and plans are gone.
    with system_access("t"):
        SignoffRequest.objects.filter(pk=far.pk).update(
            sent_at=timezone.now() - datetime.timedelta(days=13)
        )
    assert signoffs.run_deadlines()["email"] == 0
    client.force_login(w["far_owner"])
    link = reverse("signoff_detail", args=[far.pk])
    assert link.encode() not in client.get(reverse("signoffs_mine")).content
    assert link.encode() not in client.get(reverse("home")).content
    assert client.get(link).status_code == 404


def test_removing_an_affected_home_asked_by_hand_keeps_it(w, django_capture_on_commit_callbacks):
    """Only an acknowledgement asked because of the Affected homes card goes."""
    req = _submitted(w)
    signoffs.add_signoff_lot(req, w["far_lot"], actor=w["manager"])
    _add(w, req, [w["far_lot"]], capture=django_capture_on_commit_callbacks)
    with django_capture_on_commit_callbacks(execute=True):
        arc.set_affected_lots(req, [w["side_lot"]], actor=w["manager"])
    assert _rows(req)[w["far_lot"].pk].state == SignoffState.PENDING


def test_adding_a_home_that_would_recuse_you_is_refused_and_changes_nothing(
    w, django_capture_on_commit_callbacks
):
    """BUG-002: checked against the wanted homes before anything is saved."""
    req = _in_review(w)
    own_lot = LotFactory()
    reviewer = make_member(roles=[Role.ARC_REVIEWER], lots=[own_lot])
    with system_access("t"):
        before = set(req.affected_lots.values_list("pk", flat=True))
    events = AuditEvent.objects.filter(action="arc.affected_lots_set").count()
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True), pytest.raises(arc.ArcError):
        arc.set_affected_lots(req, [w["side_lot"], w["far_lot"], own_lot], actor=reviewer)
    with system_access("t"):
        assert set(req.affected_lots.values_list("pk", flat=True)) == before
    rows = _rows(req)
    assert w["far_lot"].pk not in rows and own_lot.pk not in rows  # nobody asked
    assert not mail.outbox
    assert AuditEvent.objects.filter(action="arc.affected_lots_set").count() == events
    assert not arc.is_recused(reviewer, req)


def test_a_failure_while_asking_leaves_nothing_saved(w, django_capture_on_commit_callbacks):
    """BUG-002: the change, the asking and the audit event are one transaction."""
    from unittest import mock

    req = _in_review(w)
    mail.outbox.clear()
    with (
        mock.patch("arc.signoffs.send_signoffs", side_effect=RuntimeError("down")),
        django_capture_on_commit_callbacks(execute=True),
        pytest.raises(RuntimeError),
    ):
        arc.set_affected_lots(req, [w["side_lot"], w["far_lot"]], actor=w["manager"])
    with system_access("t"):
        assert w["far_lot"] not in set(req.affected_lots.all())
    assert w["far_lot"].pk not in _rows(req) and not mail.outbox
    assert not AuditEvent.objects.filter(action="arc.affected_lots_set").exists()


def test_a_change_is_audited_once(w, django_capture_on_commit_callbacks):
    req = _in_review(w)
    _add(w, req, [w["far_lot"]], capture=django_capture_on_commit_callbacks)
    events = AuditEvent.objects.filter(action="arc.affected_lots_set")
    assert events.count() == 1
    assert events.get().actor_id == w["manager"].pk


def test_only_reviewers_who_may_change_affected_homes(w, django_capture_on_commit_callbacks):
    from django.core.exceptions import PermissionDenied

    req = _in_review(w)
    with pytest.raises(PermissionDenied):
        arc.set_affected_lots(req, [w["far_lot"]], actor=w["unrelated"])
    assert w["far_lot"].pk not in _rows(req)


def test_the_view_says_the_home_was_asked(client, w, django_capture_on_commit_callbacks):
    req = _in_review(w)
    client.force_login(w["manager"])
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(
            reverse("arc_affected", args=[req.pk]),
            {"lots": f"{w['side_lot'].label}; {w['far_lot'].label}"},
            follow=True,
        )
    assert b"asked to acknowledge" in response.content
    assert w["far_lot"].pk in _rows(req)


# --- Who sees it ---------------------------------------------------------------------------


def _ask_far(w, capture):
    req = _in_review(w)
    _add(w, req, [w["far_lot"], w["paper_lot"]], capture=capture)
    return req, _rows(req)


def test_the_neighbor_sees_it_on_my_items_and_the_dashboard(
    client, w, django_capture_on_commit_callbacks
):
    _req, rows = _ask_far(w, django_capture_on_commit_callbacks)
    link = reverse("signoff_detail", args=[rows[w["far_lot"].pk].pk])
    client.force_login(w["far_owner"])
    # An owner's My items are on the dashboard; the ARC page's "Asked of me" tab.
    assert link.encode() in client.get(reverse("home")).content
    assert link.encode() in client.get(reverse("signoffs_mine")).content
    page = client.get(link)
    assert page.status_code == 200 and b"Send my acknowledgment" in page.content


def test_an_unrelated_owner_never_sees_it(client, w, django_capture_on_commit_callbacks):
    _req, rows = _ask_far(w, django_capture_on_commit_callbacks)
    signoff = rows[w["far_lot"].pk]
    client.force_login(w["unrelated"])
    assert b"Rear deck" not in client.get(reverse("home")).content
    assert b"Rear deck" not in client.get(reverse("signoffs_mine")).content
    assert client.get(reverse("signoff_detail", args=[signoff.pk])).status_code == 404


def test_a_paper_neighbor_who_later_signs_in_sees_it(client, w, django_capture_on_commit_callbacks):
    from community.tests.factories import UserFactory, enroll_totp

    _req, rows = _ask_far(w, django_capture_on_commit_callbacks)
    user = UserFactory()
    enroll_totp(user)
    community.link_login(w["paper_person"], user, actor=SYSTEM)
    link = reverse("signoff_detail", args=[rows[w["paper_lot"].pk].pk])
    client.force_login(user)
    assert link.encode() in client.get(reverse("home")).content


def _view_as(client, viewer, person):
    client.force_login(viewer)
    client.post(reverse("person_preview_start", args=[person.pk]))


def test_view_as_the_neighbor_shows_it_read_only(client, w, django_capture_on_commit_callbacks):
    _req, rows = _ask_far(w, django_capture_on_commit_callbacks)
    for person, lot in (
        (Person.objects.unscoped("t").get(user=w["far_owner"]), w["far_lot"]),
        (w["paper_person"], w["paper_lot"]),  # no login: what they would see
    ):
        signoff = rows[lot.pk]
        link = reverse("signoff_detail", args=[signoff.pk])
        _view_as(client, w["board"], person)
        assert link.encode() in client.get(reverse("home")).content
        assert link.encode() in client.get(reverse("signoffs_mine")).content
        page = client.get(link)
        assert page.status_code == 200
        assert b"Send my acknowledgment" not in page.content
        assert b'data-testid="preview-answer"' in page.content
        # Nothing can be sent as them.
        response = client.post(link, {"position": "approved", "signer_name": "Someone"})
        assert response.status_code == 403
        signoff.refresh_from_db()
        assert signoff.state == SignoffState.PENDING
        client.post(reverse("owner_preview_stop"))


def test_view_as_an_unrelated_owner_does_not_show_it(client, w, django_capture_on_commit_callbacks):
    _req, rows = _ask_far(w, django_capture_on_commit_callbacks)
    _view_as(client, w["board"], Person.objects.unscoped("t").get(user=w["unrelated"]))
    assert b"Rear deck" not in client.get(reverse("home")).content
    link = reverse("signoff_detail", args=[rows[w["far_lot"].pk].pk])
    assert client.get(link).status_code == 404


# --- Owner 2026-12-08 (D87 addendum): the acknowledgement list recuses; own homes audited ---


def _own_matter_refusals():
    return AuditEvent.objects.filter(action="policy.own_matter_refused").order_by("id")


def test_adding_your_own_home_to_the_affected_homes_is_audited_as_an_own_matter_refusal(w):
    req = _in_review(w)
    own_lot = LotFactory()
    reviewer = make_member(roles=[Role.ARC_REVIEWER], lots=[own_lot])
    before = _own_matter_refusals().count()
    with pytest.raises(arc.ArcError, match="recuse you"):
        arc.set_affected_lots(req, [w["side_lot"], own_lot], actor=reviewer)
    rows = list(_own_matter_refusals())
    assert len(rows) == before + 1
    row = rows[-1]
    assert row.actor_id == reviewer.pk and row.outcome == "denied"
    assert row.metadata == {"area": "ARC", "object_id": str(req.pk), "action": "affected_lots"}
    with system_access("t"):
        assert own_lot not in set(req.affected_lots.all())


def test_a_home_the_board_adds_by_hand_to_the_acknowledgement_list_recuses_its_owners(w):
    req = _in_review(w)
    hand_lot = LotFactory()
    reviewer = make_member(roles=[Role.ARC_REVIEWER], lots=[hand_lot])
    assert not arc.is_recused(reviewer, req)
    signoffs.add_signoff_lot(req, hand_lot, actor=w["board"])
    assert arc.is_recused(reviewer, req)
    # The recused reviewer's decision vote is refused, audited and never counted.
    before = _own_matter_refusals().count()
    from core.workflow import WorkflowError

    with pytest.raises(WorkflowError, match="recused"):
        arc.decide(req, outcome=ArcState.APPROVED, citation="Decl §9.3", actor=reviewer)
    assert _own_matter_refusals().count() == before + 1
    with system_access("t"):
        assert not arc.DecisionVote.objects.filter(request=req).exists()


def test_a_home_taken_off_the_acknowledgement_list_no_longer_recuses(w):
    req = _in_review(w)
    signoff = signoffs.add_signoff_lot(req, w["far_lot"], actor=w["board"])
    assert arc.is_recused(w["far_owner"], req)
    signoffs.withdraw_signoff(signoff, actor=w["board"])
    assert not arc.is_recused(w["far_owner"], req)


def test_staff_adding_their_own_home_to_the_acknowledgement_list_is_refused_and_audited(w):
    req = _in_review(w)
    own_lot = LotFactory()
    reviewer = make_member(roles=[Role.ARC_REVIEWER], lots=[own_lot])
    before = _own_matter_refusals().count()
    with pytest.raises(signoffs.SignoffError, match="recuse you"):
        signoffs.add_signoff_lot(req, own_lot, actor=reviewer)
    assert own_lot.pk not in _rows(req)
    rows = list(_own_matter_refusals())
    assert len(rows) == before + 1
    assert rows[-1].metadata == {
        "area": "ARC",
        "object_id": str(req.pk),
        "action": "signoff_add",
    }
    assert not arc.is_recused(reviewer, req)


def test_the_applicant_may_still_put_a_neighbor_on_their_own_list(w):
    """Asked like any other neighbor, but (owner 2026-12-08, review 0.85.0 M2)
    a home the applicant adds recuses nobody."""
    req = arc.create_request(lot=w["lot"], title="Shed", description="8 by 10 ft", actor=w["owner"])
    signoffs.add_signoff_lot(req, w["far_lot"], actor=w["owner"])
    row = _rows(req)[w["far_lot"].pk]
    assert row.state == SignoffState.PENDING
    assert not row.committee_added and not row.locked
    assert not arc.is_recused(w["far_owner"], req)
    event = AuditEvent.objects.filter(action="arc.signoff_added").latest("pk")
    assert event.metadata == {"kind": "lot", "by": "applicant"}


# --- Owner 2026-12-08 (review 0.85.0 M2): only the committee's or board's homes recuse ---


def test_an_arc_reviewer_whose_home_the_applicant_adds_still_reviews_and_decides(w):
    """The applicant cannot choose who reviews their request."""
    req = _in_review(w)
    reviewer_lot = LotFactory()
    reviewer = make_member(roles=[Role.ARC_REVIEWER], lots=[reviewer_lot])
    make_member(roles=[Role.ARC_REVIEWER])  # two may decide, so it is not referred
    signoffs.add_signoff_lot(req, reviewer_lot, actor=w["owner"])
    assert reviewer_lot.pk in _rows(req)  # still asked to acknowledge
    assert not arc.is_recused(reviewer, req)
    arc.decide(req, outcome=ArcState.APPROVED, citation="Decl §9.3", actor=reviewer)
    with system_access("t"):
        assert arc.DecisionVote.objects.filter(request=req, voter=reviewer).exists()
    assert not AuditEvent.objects.filter(
        action="policy.own_matter_refused", actor_id=reviewer.pk
    ).exists()


def test_a_board_member_whose_home_the_applicant_adds_keeps_the_board_powers(w):
    req = _in_review(w)
    board_lot = LotFactory()
    member = make_member(board=True, lots=[board_lot])
    signoffs.add_signoff_lot(req, board_lot, actor=w["owner"])
    assert not arc.is_recused(member, req)
    assert signoffs.is_board_side(member, req)
    # The board may still take the applicant's addition off the list.
    signoffs.withdraw_signoff(_rows(req)[board_lot.pk], actor=member)
    assert _rows(req)[board_lot.pk].state == SignoffState.WITHDRAWN


def test_a_home_an_arc_reviewer_adds_recuses_its_owners(w):
    """The committee (an ARC reviewer, not the board) adding a home recuses
    its people, though the row is not locked."""
    req = _in_review(w)
    reviewer = make_member(roles=[Role.ARC_REVIEWER])
    signoffs.add_signoff_lot(req, w["far_lot"], actor=reviewer)
    row = _rows(req)[w["far_lot"].pk]
    assert row.committee_added and not row.locked
    assert arc.is_recused(w["far_owner"], req)
    event = AuditEvent.objects.filter(action="arc.signoff_added").latest("pk")
    assert event.metadata == {"kind": "lot", "by": "committee"}


def test_the_plan_neighbors_and_the_affected_homes_card_still_recuse(
    w, django_capture_on_commit_callbacks
):
    req = _in_review(w)
    plan_row = _rows(req)[w["side_lot"].pk]
    assert plan_row.committee_added and plan_row.locked  # put there when the owner filed it
    assert arc.is_recused(w["side_neighbor"], req)
    _add(w, req, [w["far_lot"]], capture=django_capture_on_commit_callbacks)
    assert _rows(req)[w["far_lot"].pk].committee_added
    assert arc.is_recused(w["far_owner"], req)


def test_the_committee_adding_a_home_the_applicant_added_makes_it_recuse(w):
    req = _in_review(w)
    first = signoffs.add_signoff_lot(req, w["far_lot"], actor=w["owner"])
    assert not arc.is_recused(w["far_owner"], req)
    again = signoffs.add_signoff_lot(req, w["far_lot"], actor=w["manager"])
    assert again.pk == first.pk  # the same row, never a duplicate
    assert again.committee_added and again.state == SignoffState.PENDING
    assert arc.is_recused(w["far_owner"], req)
    event = AuditEvent.objects.filter(action="arc.signoff_added").latest("pk")
    assert event.metadata == {"kind": "lot", "by": "committee", "taken_over": True}
    # Now the committee's: the applicant can neither add it again nor remove it.
    with pytest.raises(signoffs.SignoffError, match="already on the list"):
        signoffs.add_signoff_lot(req, w["far_lot"], actor=w["owner"])
    with pytest.raises(signoffs.SignoffError, match="only they can remove it"):
        signoffs.withdraw_signoff(again, actor=w["owner"])
    assert _rows(req)[w["far_lot"].pk].state == SignoffState.PENDING
    assert arc.is_recused(w["far_owner"], req)


def test_a_home_the_committee_removed_and_the_applicant_adds_back_recuses_nobody(w):
    req = _in_review(w)
    row = signoffs.add_signoff_lot(req, w["far_lot"], actor=w["manager"])
    signoffs.withdraw_signoff(row, actor=w["manager"])
    signoffs.add_signoff_lot(req, w["far_lot"], actor=w["owner"])
    row = _rows(req)[w["far_lot"].pk]
    assert row.state == SignoffState.PENDING and not row.committee_added
    assert not arc.is_recused(w["far_owner"], req)


def test_the_applicant_may_add_at_most_max_extra_homes(w):
    req = arc.create_request(lot=w["lot"], title="Shed", description="8 by 10 ft", actor=w["owner"])
    lots = [LotFactory() for _ in range(signoffs.MAX_EXTRA + 1)]
    for lot in lots[:-1]:
        signoffs.add_signoff_lot(req, lot, actor=w["owner"])
    rows_before = len(_rows(req))
    events = AuditEvent.objects.filter(action="arc.signoff_added").count()
    with pytest.raises(signoffs.SignoffError, match=f"up to {signoffs.MAX_EXTRA} homes"):
        signoffs.add_signoff_lot(req, lots[-1], actor=w["owner"])
    assert len(_rows(req)) == rows_before and lots[-1].pk not in _rows(req)
    assert AuditEvent.objects.filter(action="arc.signoff_added").count() == events
    # The committee's additions do not count against the applicant, and
    # removing one the applicant added frees a place.
    signoffs.add_signoff_lot(req, w["far_lot"], actor=w["manager"])
    signoffs.withdraw_signoff(_rows(req)[lots[0].pk], actor=w["owner"])
    signoffs.add_signoff_lot(req, lots[-1], actor=w["owner"])
    assert _rows(req)[lots[-1].pk].state == SignoffState.PENDING


def test_the_cap_refusal_shows_on_the_page_and_changes_nothing(client, w):
    req = arc.create_request(lot=w["lot"], title="Shed", description="8 by 10 ft", actor=w["owner"])
    for _ in range(signoffs.MAX_EXTRA):
        signoffs.add_signoff_lot(req, LotFactory(), actor=w["owner"])
    rows_before = len(_rows(req))
    client.force_login(w["owner"])
    url = reverse("arc_signoff_action", args=[req.pk, "add_lot"])
    response = client.post(url, {"lot": w["far_lot"].label}, follow=True)
    assert f"You can add up to {signoffs.MAX_EXTRA} homes yourself" in response.content.decode()
    assert len(_rows(req)) == rows_before and w["far_lot"].pk not in _rows(req)


def test_another_owner_cannot_add_homes_to_someone_elses_request(client, w):
    """Cross-owner: out of scope is 404, the service refuses, nothing added."""
    req = arc.create_request(lot=w["lot"], title="Shed", description="8 by 10 ft", actor=w["owner"])
    rows_before = set(_rows(req))
    from django.core.exceptions import PermissionDenied

    with pytest.raises(PermissionDenied):
        signoffs.add_signoff_lot(req, w["far_lot"], actor=w["unrelated"])
    client.force_login(w["unrelated"])
    url = reverse("arc_signoff_action", args=[req.pk, "add_lot"])
    assert client.post(url, {"lot": w["far_lot"].label}).status_code == 404
    assert set(_rows(req)) == rows_before
    assert not arc.is_recused(w["far_owner"], req)


def test_the_applicant_sees_no_remove_button_on_a_home_the_committee_added(client, w):
    req = arc.create_request(lot=w["lot"], title="Shed", description="8 by 10 ft", actor=w["owner"])
    committee = signoffs.add_signoff_lot(req, w["far_lot"], actor=w["manager"])
    own = signoffs.add_signoff_lot(req, w["paper_lot"], actor=w["owner"])
    client.force_login(w["owner"])
    page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert f'name="signoff" value="{own.pk}"' in page
    assert f'name="signoff" value="{committee.pk}"' not in page
