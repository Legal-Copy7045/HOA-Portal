"""People added to a notice's conversation belong to the owners they were
added under (``thread_people._split_by_owners``)."""

import datetime

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from comms import thread_people, threads
from comms.models import InboxHold, ThreadOutsideCode, ThreadParticipant
from comms.tests.test_inbox_receiving import DOMAIN, raw_email, receive, setup  # noqa: F401
from community import services as community
from community.models import Account
from community.tests.factories import LotFactory, PersonFactory, days_ago, make_member
from compliance import services as compliance
from compliance.models import ViolationCategory
from compliance.services import VIOLATION
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db

CO = "lee.coowner@mail.example"
CONTRACTOR = "pat.fences@mail.example"


@pytest.fixture
def notice(setup, django_capture_on_commit_callbacks):  # noqa: F811
    """A notice to a home with two owners (one without a login); the board
    added that co-owner, a contractor and a neighbor with a login."""
    lot, board = setup["lot"], setup["board"]
    co = PersonFactory(email=CO, display_name="Lee Coowner")
    community.record_ownership(person=co, lot=lot, start_date=days_ago(300), actor=SYSTEM)
    v = compliance.report(
        lot=lot, category=ViolationCategory.values[0], description="Shed", actor=board
    )
    v = VIOLATION.apply(v, "send_notice", actor=board) or v
    v.refresh_from_db()
    neighbor = make_member(email="neighbor@mail.example")
    community.record_ownership(
        person=neighbor.person, lot=LotFactory(), start_date=days_ago(300), actor=SYSTEM
    )
    with django_capture_on_commit_callbacks(execute=True):
        _add(v, board, [co.pk, neighbor.person.pk], CONTRACTOR)
    mail.outbox.clear()
    return {**setup, "v": v, "co": co, "neighbor": neighbor}


def _add(v, board, people=(), outside=""):
    return thread_people.reply(
        "violation",
        v,
        body="Please fix the shed.",
        person_ids=people,
        outside_text=outside,
        confirm_outside=True,
        actor=board,
    )


def _sell(w, on=None):
    buyer = make_member(email="buyer@mail.example")
    community.transfer_lot(
        w["lot"],
        new_owners=[buyer.person],
        transfer_date=on or timezone.localdate(),
        actor=SYSTEM,
    )
    return type(buyer).objects.get(pk=buyer.pk)


def _codes(w):
    return {c.address for c in thread_people.outside_codes("violation", w["v"].pk)}


def _people(w):
    return {p.person_id for p in thread_people.participants("violation", w["v"].pk)}


def test_new_owners_messages_go_to_nobody_added_before_them(
    notice, django_capture_on_commit_callbacks
):
    buyer = _sell(notice)
    # After a sale the notice waits as Reported: the buyer gets one of their own (#706).
    notice["v"].refresh_from_db()
    VIOLATION.apply(notice["v"], "send_notice", actor=notice["board"])
    notice["v"].refresh_from_db()
    obj = threads.subject_for("violation", notice["v"].pk, buyer)
    with django_capture_on_commit_callbacks(execute=True):
        threads.post("violation", obj, body="Come any day.", actor=buyer)
        threads.post("violation", notice["v"], body="Thank you.", actor=notice["board"])
    told = {a for m in mail.outbox for a in m.to}
    assert not told & {CO, CONTRACTOR, "neighbor@mail.example"}
    assert "buyer@mail.example" in told


def test_an_earlier_persons_reply_waits_in_the_inbox(notice):
    with system_access("test"):
        code = ThreadOutsideCode.objects.get(address=CO)
    _sell(notice)
    e = receive(raw_email(to=f"board+{code.code}@{DOMAIN}", sender=CO, body="Not our shed now."))
    assert e.thread_message_id is None
    assert e.hold == InboxHold.NO_MATCH


def test_an_earlier_member_no_longer_opens_the_conversation(notice, client):
    url = reverse("thread_conversation", args=["violation", notice["v"].pk])
    neighbor = notice["neighbor"]
    assert thread_people.is_participant("violation", notice["v"].pk, neighbor)
    _sell(notice)
    assert not thread_people.is_participant("violation", notice["v"].pk, neighbor)
    client.force_login(neighbor)
    assert client.get(url).status_code == 404


def test_the_board_sees_who_is_off_and_adds_again(notice, django_capture_on_commit_callbacks):
    v, board = notice["v"], notice["board"]
    assert thread_people.panel("violation", v, board)["earlier_owners"] == 0
    buyer = _sell(notice)
    panel = thread_people.panel("violation", v, board)
    assert panel["earlier_owners"] == 3
    assert not panel["participants"] and not panel["codes"]
    assert "earlier_owners" not in thread_people.panel("violation", v, buyer)
    with django_capture_on_commit_callbacks(execute=True):
        _add(v, board, [notice["neighbor"].person.pk], CONTRACTOR)
    assert _codes(notice) == {CONTRACTOR}
    assert _people(notice) == {notice["neighbor"].person.pk}
    assert thread_people.panel("violation", v, board)["earlier_owners"] == 1
    with system_access("test"):  # rows of their own: the earlier ones stay as they were
        assert ThreadOutsideCode.objects.filter(address=CONTRACTOR).count() == 2
        assert ThreadParticipant.objects.count() == 2


def test_the_notices_page_tells_the_board(notice, client):
    _sell(notice)
    client.force_login(notice["board"])
    page = client.get(reverse("violation_detail", args=[notice["v"].pk]))
    assert 'data-testid="earlier-owners"' in page.content.decode()


def test_a_change_dated_ahead_waits_for_its_day(notice):
    day = timezone.localdate() + datetime.timedelta(days=10)
    _sell(notice, on=day)
    assert _codes(notice) == {CO, CONTRACTOR}
    later = timezone.now() + datetime.timedelta(days=11)
    assert thread_people.outside_codes("violation", notice["v"].pk, now=later) == []


def test_a_change_recorded_late_counts_from_when_it_was_recorded(notice):
    _sell(notice, on=days_ago(5))
    assert _codes(notice) == set()


def test_a_household_that_carries_on_keeps_its_conversation(notice):
    spouse = PersonFactory(email="spouse@mail.example")
    community.transfer_lot(
        notice["lot"],
        new_owners=[notice["owner_person"], notice["co"], spouse],
        transfer_date=timezone.localdate(),
        actor=SYSTEM,
    )
    assert _codes(notice) == {CO, CONTRACTOR}
    assert _people(notice) == {notice["neighbor"].person.pk}


def test_a_co_owner_who_leaves_the_deed_leaves_the_conversation(notice):
    with system_access("test"):
        ThreadOutsideCode.objects.create(
            code="K7M2QX9TB4WD",
            address="lee.work@mail.example",
            address_hash="x",
            person=notice["co"],
            subject_kind="violation",
            subject_id=notice["v"].pk,
            issued_by=notice["board"],
            issued_at=timezone.now() - datetime.timedelta(days=2),
        )
    assert "lee.work@mail.example" in _codes(notice)
    community.transfer_lot(
        notice["lot"],
        new_owners=[notice["owner_person"]],
        transfer_date=timezone.localdate(),
        actor=SYSTEM,
    )
    assert "lee.work@mail.example" not in _codes(notice)
    assert CONTRACTOR in _codes(notice)


def test_someone_added_who_then_buys_the_home_stays(notice):
    person = PersonFactory(email="soon@mail.example")
    _add(notice["v"], notice["board"], [person.pk])
    community.transfer_lot(
        notice["lot"], new_owners=[person], transfer_date=timezone.localdate(), actor=SYSTEM
    )
    assert _codes(notice) == {"soon@mail.example"}


def test_a_homes_first_owners_are_no_change(notice):
    with system_access("test"):
        assert Account.objects.filter(lot=notice["lot"]).count() == 1
    assert thread_people.owners_changed_at(notice["lot"].pk) is None


@pytest.mark.parametrize("how", ["taken_off", "stop"])
def test_someone_added_again_is_on_once_and_comes_off_for_good(
    notice, django_capture_on_commit_callbacks, how
):
    """Even when they join the home later: their earlier row ends too."""
    v, board, neighbor = notice["v"], notice["board"], notice["neighbor"].person
    _sell(notice)
    with django_capture_on_commit_callbacks(execute=True):
        _add(v, board, [neighbor.pk, notice["co"].pk])
    community.record_ownership(
        person=neighbor, lot=notice["lot"], start_date=timezone.localdate(), actor=SYSTEM
    )
    community.record_ownership(
        person=notice["co"], lot=notice["lot"], start_date=timezone.localdate(), actor=SYSTEM
    )
    [member] = thread_people.participants("violation", v.pk)
    [code] = thread_people.outside_codes("violation", v.pk)
    thread_people.end_participant("violation", v, member.pk, actor=board)
    if how == "stop":
        assert thread_people.stop_code(code)
    else:
        thread_people.revoke_code("violation", v, code.pk, actor=board)
    assert _people(notice) == set() and _codes(notice) == set()
