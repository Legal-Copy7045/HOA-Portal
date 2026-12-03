"""0.62.0 review BUG-001: a signed paper or scanned form records the neutral
"acknowledged on paper" (never "no objection"). It counts as answered, has its
own count, and an owner of that home can still answer in the portal: a new
record that becomes the current position. A scanned form with an older "I
object" box marked is recorded as acknowledged and stays flagged."""

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from arc import signoffs
from arc.models import ArcState, SignoffRequest, SignoffResponse, SignoffState
from arc.tests import test_signoffs
from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import make_member
from core.scoping import system_access

pytestmark = pytest.mark.django_db

w = test_signoffs.w  # the shared fixture
_reading = test_signoffs._reading


def _sent(w, capture):
    test_signoffs._send(w, capture)
    with system_access("t"):
        return {s.lot_id: s for s in SignoffRequest.objects.filter(arc_request=w["req"])}


def _paper(signoff, actor, name="Nina Neighbor"):
    return signoffs.respond(
        signoff,
        position=SignoffState.ACKNOWLEDGED,
        signer_name=name,
        channel="paper",
        actor=actor,
    )


def test_a_paper_form_is_acknowledged_not_no_objection(
    client, w, django_capture_on_commit_callbacks
):
    rows = _sent(w, django_capture_on_commit_callbacks)
    manager = make_member(roles=[Role.MANAGER])
    with pytest.raises(signoffs.SignoffError, match="owners' portal or to the board"):
        signoffs.respond(
            rows[w["portal_lot"].pk],
            position=SignoffState.APPROVED,
            signer_name="Nina",
            channel="paper",
            actor=manager,
        )
    answer = _paper(rows[w["portal_lot"].pk], manager)
    assert answer.position == SignoffState.ACKNOWLEDGED
    assert answer.get_position_display() == "Acknowledged on paper (signed form)"
    assert "no objection" not in signoffs.answer_line(answer).lower()
    counts = signoffs.summary(w["req"])["counts"]
    assert counts[SignoffState.ACKNOWLEDGED] == 1 and counts[SignoffState.APPROVED] == 0
    event = AuditEvent.objects.filter(action="arc.signoff_answered").latest("pk")
    assert event.metadata["position"] == "acknowledged" and event.metadata["channel"] == "paper"
    client.force_login(w["board"])
    page = client.get(reverse("arc_detail", args=[w["req"].pk])).content.decode()
    assert 'data-testid="paper-acknowledged"' in page and "1 acknowledged on paper" in page
    # WD-HOME-027: a count of zero is not listed.
    assert "0 no objection" not in page and "0 object" not in page


def test_paper_answers_count_as_answered(w, django_capture_on_commit_callbacks):
    rows = _sent(w, django_capture_on_commit_callbacks)
    manager = make_member(roles=[Role.MANAGER])
    _paper(rows[w["portal_lot"].pk], manager)
    w["req"].refresh_from_db()
    assert w["req"].state == ArcState.NEIGHBORS  # one still waiting
    _paper(rows[w["paper_lot"].pk], manager, name="Pat Paper")
    w["req"].refresh_from_db()
    assert w["req"].state == ArcState.SUBMITTED  # nothing waiting: on to the committee
    assert signoffs.deadline(w["req"]) is None
    assert signoffs.run_deadlines()["email"] == 0


def test_the_owner_can_still_object_in_the_portal(client, w, django_capture_on_commit_callbacks):
    rows = _sent(w, django_capture_on_commit_callbacks)
    signoff = rows[w["portal_lot"].pk]
    paper = _paper(signoff, make_member(roles=[Role.MANAGER]))
    signoff.refresh_from_db()
    assert signoffs.may_answer_in_portal(w["neighbor"], signoff)
    link = reverse("signoff_detail", args=[signoff.pk])
    client.force_login(w["neighbor"])
    page = client.get(link).content.decode()
    assert 'data-testid="paper-on-record"' in page and "Send my acknowledgment" in page
    # The comment rule still applies to an objection.
    client.post(link, {"position": "objected", "signer_name": "Nina", "comment": ""})
    signoff.refresh_from_db()
    assert signoff.state == SignoffState.ACKNOWLEDGED
    client.post(link, {"position": "objected", "signer_name": "Nina", "comment": "Too tall"})
    signoff.refresh_from_db()
    assert signoff.state == SignoffState.OBJECTED  # the current position
    with system_access("t"):
        answers = list(SignoffResponse.objects.filter(signoff=signoff).order_by("pk"))
    assert [a.position for a in answers] == ["acknowledged", "objected"]
    assert answers[0].pk == paper.pk and answers[0].channel == "paper"  # unchanged
    # Answered in the portal: no second portal answer, and a paper form entered
    # later is kept on record without replacing the objection.
    assert not signoffs.may_answer_in_portal(w["neighbor"], signoff)
    _paper(signoff, make_member(roles=[Role.MANAGER]), name="Co Owner")
    signoff.refresh_from_db()
    assert signoff.state == SignoffState.OBJECTED
    summary = signoffs.summary(w["req"])
    row = next(r for r in summary["rows"] if r.pk == signoff.pk)
    assert summary["counts"][SignoffState.OBJECTED] == 1 and len(row.earlier_answers) == 2


def test_no_objection_after_paper_is_recorded_too(w, django_capture_on_commit_callbacks):
    rows = _sent(w, django_capture_on_commit_callbacks)
    signoff = rows[w["portal_lot"].pk]
    _paper(signoff, make_member(roles=[Role.MANAGER]))
    signoffs.respond(
        signoff, position="approved", signer_name="Nina", channel="portal", actor=w["neighbor"]
    )
    signoff.refresh_from_db()
    assert signoff.state == SignoffState.APPROVED


def test_another_owner_can_not_answer_after_paper(client, w, django_capture_on_commit_callbacks):
    rows = _sent(w, django_capture_on_commit_callbacks)
    signoff = rows[w["portal_lot"].pk]
    _paper(signoff, make_member(roles=[Role.MANAGER]))
    signoff.refresh_from_db()
    with pytest.raises(PermissionDenied):
        signoffs.respond(
            signoff,
            position="objected",
            comment="no",
            signer_name="X",
            channel="portal",
            actor=w["outsider"],
        )
    client.force_login(w["outsider"])
    assert client.get(reverse("signoff_detail", args=[signoff.pk])).status_code == 404
    # The portal never records the paper-only position.
    with pytest.raises(signoffs.SignoffError):
        signoffs.respond(
            signoff,
            position=SignoffState.ACKNOWLEDGED,
            signer_name="Nina",
            channel="portal",
            actor=w["neighbor"],
        )
    signoff.refresh_from_db()
    assert signoff.state == SignoffState.ACKNOWLEDGED


def test_an_objection_marked_scan_is_confirmed_as_acknowledged_and_stays_flagged(
    client, w, settings
):
    reading = _reading(
        w,
        settings,
        lambda w: [{"lot": w["paper_lot"], "signer_name": "Pat Paper", "objection_marked": True}],
    )
    proposal = reading.proposals.get()
    response = signoffs.confirm_proposal(proposal, actor=w["board"])
    assert response.position == SignoffState.ACKNOWLEDGED
    assert AuditEvent.objects.filter(action="arc.signoff_objection_marked").count() == 1
    row = next(r for r in signoffs.summary(w["req"])["rows"] if r.lot_id == w["paper_lot"].pk)
    assert row.objection_marked and row.state == SignoffState.ACKNOWLEDGED
    client.force_login(w["board"])
    page = client.get(reverse("arc_detail", args=[w["req"].pk])).content.decode()
    assert 'data-testid="objection-marked-recorded"' in page
    # The owner who applied sees the same list; an unrelated owner sees nothing.
    client.force_login(w["outsider"])
    assert client.get(reverse("arc_detail", args=[w["req"].pk])).status_code == 404
