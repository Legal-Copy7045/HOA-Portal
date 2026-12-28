"""An amendment ballot always reaches an honest count: another teller when the first can't
finish (D-AMEND-TELLER), and no result without the owners' meeting (D-AMEND-MEETING-HELD).
Fictional data only."""

import datetime

import pytest
import time_machine
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.tests.factories import make_member
from core import my_items
from governance import amendment_paper as paper
from governance import amendment_record as rec
from governance import amendments, statute_rules
from governance import services as gov
from governance.models import Meeting
from governance.models_live import LiveMeeting
from governance.tests.test_amendment_paper import _marks, _png, pw  # noqa: F401
from governance.tests.test_amendments import (  # noqa: F401
    _after_close,
    _ballot,
    _change,
    _home,
    _open,
    _person,
    w,
)
from governance.tests.test_amendments import w as amendment_world  # noqa: F401

pytestmark = pytest.mark.django_db


def _own_scan(pw):  # noqa: F811
    (lot,) = amendments.ballot_page(pw["ballot"], pw["teller"])["lots"]
    return paper.add_photo(paper.reference_for(pw["ballot"], lot), _png())


def test_another_teller_finishes_when_the_first_has_their_own_home_to_check(pw, client):  # noqa: F811
    new = pw["owners"][0]
    # While the teller can finish, they stay: never replaced for another count.
    assert amendments.teller_problem(pw["ballot"]) == ""
    with pytest.raises(amendments.AmendmentError, match="the teller stays"):
        amendments.name_teller(pw["ballot"], person=_person(new), actor=pw["board"])
    scan = _own_scan(pw)
    with _after_close(pw):
        with pytest.raises(amendments.AmendmentError, match="still wait"):
            amendments.certify(pw["ballot"], actor=pw["teller"])
        client.force_login(pw["board"])
        url = reverse("amendment_ballot", args=[pw["ballot"].pk])
        assert "Name another teller" in client.get(url).content.decode()
        titles = [i.title for i in my_items.items_for(pw["board"])]
        assert f"Name another teller: {pw['ballot'].title}" in titles
        client.force_login(new)
        assert "Name another teller" not in client.get(url).content.decode()
        with pytest.raises(PermissionDenied):
            amendments.name_teller(pw["ballot"], person=_person(new), actor=new)
        with pytest.raises(amendments.AmendmentError, match="board member"):
            amendments.name_teller(pw["ballot"], person=_person(pw["board"]), actor=pw["board"])
        ballot = amendments.name_teller(pw["ballot"], person=_person(new), actor=pw["board"])
        assert AuditEvent.objects.filter(action="amendment.teller_replaced").count() == 1
        with pytest.raises(PermissionDenied):
            paper.reject(scan, actor=pw["teller"], note="own")
        paper.check(
            scan,
            actor=new,
            signer_id=paper.owners_at(scan)[0].pk,
            signer_name="As signed",
            marks=_marks(ballot, "for", "for"),
        )
        # The first teller can't certify any more; the new one does.
        with pytest.raises(PermissionDenied):
            amendments.certify(ballot, actor=pw["teller"])
        assert amendments.certify(ballot, actor=new) == 2
        with pytest.raises(amendments.AmendmentError, match="already certified"):
            amendments.name_teller(ballot, person=_person(pw["owners"][1]), actor=pw["board"])


def test_a_teller_who_joined_the_board_is_replaced(w):  # noqa: F811
    from community.models import BoardSeat

    ballot = _open(w, _ballot(w, _change()))
    seat = BoardSeat.objects.unscoped("t").first()
    BoardSeat.objects.create(
        person=_person(w["owners"][3]), seat_type=seat.seat_type, term_start=timezone.localdate()
    )
    assert "can no longer be the teller" in amendments.teller_problem(ballot)
    ballot = amendments.name_teller(ballot, person=_person(w["owners"][0]), actor=w["board"])
    (vote,) = amendments.votes(ballot)
    assert statute_rules.reviewer(vote).person_id == _person(w["owners"][0]).pk


@pytest.mark.parametrize("status", ["cancelled", "scheduled"])
def test_no_result_is_certified_without_the_owners_meeting(w, client, status):  # noqa: F811
    ballot = _open(w, _ballot(w, _change()))
    (a,) = amendments.amendments(ballot)
    for user in [w["board"], *w["owners"][:3]]:
        amendments.cast(ballot, lot_id=_home(user), choices={a.pk: "for"}, actor=user)
    from governance import window

    with time_machine.travel(w["meeting"].starts_at + datetime.timedelta(hours=1), tick=False):
        window.close_due()
        meeting = Meeting.objects.get(pk=w["meeting"].pk)
        if status == "cancelled":
            gov.set_meeting_status(meeting, "cancelled", actor=w["board"])
        words = "was canceled" if status == "cancelled" else "once the owners' meeting has started"
        with pytest.raises(amendments.AmendmentError, match=words):
            amendments.certify(ballot, actor=w["owners"][3])
        assert not amendments.certified(ballot) and not rec.in_effect()
        client.force_login(w["owners"][3])
        page = client.get(reverse("amendment_ballot", args=[ballot.pk])).content.decode()
        assert words.replace("'", "&#x27;") in page and 'id="certify"' not in page
        if status == "scheduled":  # counted during the meeting, or once it is marked held
            chair = make_member(board=True)
            LiveMeeting.objects.create(meeting=meeting, started_by=chair, chair=chair)
            assert amendments.certify(ballot, actor=w["owners"][3]) == 1


def test_a_teller_without_a_login_is_replaced_once_a_paper_ballot_waits(pw):  # noqa: F811
    teller = pw["teller"]
    type(teller).objects.filter(pk=teller.pk).update(is_active=False)
    assert amendments.teller_problem(pw["ballot"]) == ""  # their signed certificate will do
    paper.add_photo(pw["ref"], _png())
    assert "no portal login" in amendments.teller_problem(pw["ballot"])
    ballot = amendments.name_teller(
        pw["ballot"], person=_person(pw["owners"][0]), actor=pw["board"]
    )
    assert amendments.teller_problem(ballot) == ""


def test_the_database_keeps_everything_else_of_an_open_ballot(w):  # noqa: F811
    from django.db import DatabaseError, transaction

    from governance.models_amendments import AmendmentBallot

    ballot = _open(w, _ballot(w, _change()))
    rows = AmendmentBallot.objects.filter(pk=ballot.pk)
    other = _person(w["owners"][0])
    for values in ({"teller": None}, {"title": "Other"}, {"teller": other, "purpose": "Other"}):
        with pytest.raises(DatabaseError), transaction.atomic():
            rows.update(**values)
    with _after_close(w):
        amendments.certify(ballot, actor=w["owners"][3])
    with pytest.raises(DatabaseError), transaction.atomic():
        rows.update(teller=other)


def test_a_board_member_without_a_home_is_asked_for_another_teller(pw):  # noqa: F811
    _own_scan(pw)
    member = make_member(board=True, mfa=True)
    titles = [i.title for i in my_items.items_for(member)]
    assert f"Name another teller: {pw['ballot'].title}" in titles


def test_a_step_begun_before_the_teller_changed_is_refused(pw, monkeypatch):  # noqa: F811
    """Both the old teller's check and an old "draft" page meet the ballot as it is now."""
    scan = _own_scan(pw)
    other = paper.add_photo(pw["ref"], _png())
    stale = type(pw["ballot"]).objects.get(pk=pw["ballot"].pk)
    stale.status = "draft"
    ballot = amendments.name_teller(stale, person=_person(pw["owners"][0]), actor=pw["board"])
    assert AuditEvent.objects.filter(action="amendment.teller_replaced").count() == 1
    monkeypatch.setattr(paper, "_checkable", lambda *a, **k: ballot)
    for row in (scan, other):
        with pytest.raises(PermissionDenied):
            paper.reject(row, actor=pw["teller"], note="late")
