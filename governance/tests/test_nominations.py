"""Board nominations reach the nominee (0.60.0): an email and a My item when
someone else nominates them, Decline for a nominee who has not accepted, the
nominator told of the answer, and the board's count and reminders before
voting opens."""

import datetime
from unittest import mock

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Person
from community.tests.factories import LotFactory, make_member
from core import conflicts, my_items
from core.scoping import system_access
from governance import elections
from governance import services as gov
from governance.models import Candidate
from governance.tests.helpers import window_kw

pytestmark = pytest.mark.django_db

ITEM = "Accept or decline your board nomination"


def _person(user):
    with system_access("t"):
        return Person.objects.get(user=user)


@pytest.fixture
def w():
    board = make_member(board=True)
    owners = [make_member(lots=[LotFactory()]) for _ in range(3)]
    meeting = gov.create_meeting(
        title="Annual meeting",
        kind="annual",
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=20),
        actor=board,
    )
    election = elections.create_election(
        title="2027 election", seats=2, meeting=meeting, actor=board
    )
    return {"board": board, "owners": owners, "e": election}


@pytest.fixture
def run(django_capture_on_commit_callbacks):
    """Run a step and send what it queued after the commit."""

    def go(fn):
        with django_capture_on_commit_callbacks(execute=True):
            return fn()

    return go


def _titles(user):
    return [i.title for i in my_items.items_for(user)]


def _to(user):
    return [m for m in mail.outbox if m.to == [user.email]]


# --- The nominee is told -------------------------------------------------------------------


def test_nomination_by_someone_else_emails_the_nominee(w, run):
    a, b, _ = w["owners"]
    cand = run(
        lambda: elections.nominate(w["e"], person=_person(b), statement="Knows budgets", actor=a)
    )
    [msg] = _to(b)
    assert "nominated for the board" in msg.subject
    assert _person(a).display_name in msg.body
    assert "2027 election" in msg.body and "Seats: 2" in msg.body and "Term: 2 years" in msg.body
    assert "Annual meeting" in msg.body and "Knows budgets" in msg.body
    assert reverse("election_detail", args=[w["e"].pk]) in msg.body
    assert not _to(a)  # the nominator is not told of their own step
    event = AuditEvent.objects.get(action="election.nominated")
    assert event.metadata == {"person_id": _person(b).pk, "candidate_id": cand.pk, "emailed": True}
    assert b.email not in str(event.metadata)


def test_self_nomination_sends_nothing(w, run):
    a = w["owners"][0]
    run(lambda: elections.nominate(w["e"], person=_person(a), actor=a))
    assert mail.outbox == []
    assert ITEM not in _titles(a)


# --- My items --------------------------------------------------------------------------------


def test_my_item_until_the_nominee_accepts(w, run):
    a, b, c = w["owners"]
    cand = run(lambda: elections.nominate(w["e"], person=_person(b), actor=a))
    items = [i for i in my_items.items_for(b) if i.title == ITEM]
    assert len(items) == 1
    item = items[0]
    assert item.url.startswith(reverse("election_detail", args=[w["e"].pk]))
    assert item.side == my_items.HOME and item.nav == "voting"
    assert ITEM not in _titles(a) and ITEM not in _titles(c)
    # The badge counts the same list (badge = list).
    counts = my_items.nav_counts(b)
    assert counts["my_items"] == len(my_items.items_for(b))
    assert counts["voting"] == sum(1 for i in my_items.items_for(b) if i.nav == "voting")
    elections.accept_nomination(cand, actor=b)
    assert ITEM not in _titles(b)


def test_my_item_gone_on_decline_and_when_nominations_close(w, run):
    a, b, c = w["owners"]
    cand_b = run(lambda: elections.nominate(w["e"], person=_person(b), actor=a))
    elections.nominate(w["e"], person=_person(c), actor=a)
    elections.withdraw_candidate(cand_b, actor=b)
    assert ITEM not in _titles(b)
    assert ITEM in _titles(c)
    elections.nominate(w["e"], person=_person(a), actor=a)  # accepted: on the ballot
    elections.open_voting(w["e"], actor=w["board"], **window_kw())
    assert ITEM not in _titles(c)


# --- Decline ---------------------------------------------------------------------------------


def test_decline_on_the_page_leaves_the_ballot_and_tells_the_nominator(client, w, run):
    a, b, _ = w["owners"]
    cand = run(lambda: elections.nominate(w["e"], person=_person(b), actor=a))
    mail.outbox.clear()
    client.force_login(b)
    page = client.get(reverse("election_detail", args=[w["e"].pk])).content.decode()
    assert ">Decline</button>" in page and ">Withdraw</button>" not in page
    run(
        lambda: client.post(
            reverse("election_action", args=[w["e"].pk, "withdraw"]), {"candidate": cand.pk}
        )
    )
    cand.refresh_from_db()
    assert cand.withdrawn and not elections.ballot_candidates(w["e"]).exists()
    assert AuditEvent.objects.filter(
        action="election.candidate_declined", metadata__candidate_id=cand.pk
    ).exists()
    [msg] = _to(a)
    assert "declined your nomination" in msg.subject
    assert _to(b) == []
    page = client.get(reverse("election_detail", args=[w["e"].pk])).content.decode()
    assert "Declined</span>" in page


def test_withdraw_after_accepting_keeps_its_name(client, w, run):
    a, b, _ = w["owners"]
    cand = run(lambda: elections.nominate(w["e"], person=_person(b), actor=a))
    elections.accept_nomination(cand, actor=b)
    client.force_login(b)
    page = client.get(reverse("election_detail", args=[w["e"].pk])).content.decode()
    assert ">Withdraw</button>" in page and ">Decline</button>" not in page
    mail.outbox.clear()
    run(lambda: elections.withdraw_candidate(cand, actor=b))
    assert AuditEvent.objects.filter(action="election.candidate_withdrawn").exists()
    assert "withdrew" in _to(a)[0].subject


def test_nominator_told_when_the_nominee_accepts(w, run):
    a, b, _ = w["owners"]
    cand = run(lambda: elections.nominate(w["e"], person=_person(b), actor=a))
    mail.outbox.clear()
    run(lambda: elections.accept_nomination(cand, actor=b, statement="Glad to serve"))
    [msg] = mail.outbox
    assert msg.to == [a.email] and "accepted your nomination" in msg.subject
    mail.outbox.clear()
    run(lambda: elections.accept_nomination(cand, actor=b, statement="Edited"))
    assert mail.outbox == []  # told once


def test_board_recorded_acceptance_tells_the_nominator_so(w, run):
    a, b, _ = w["owners"]
    cand = run(lambda: elections.nominate(w["e"], person=_person(b), actor=a))
    mail.outbox.clear()
    run(lambda: elections.accept_nomination(cand, actor=w["board"]))
    [msg] = mail.outbox
    assert msg.to == [a.email] and "written acceptance" in msg.body


# --- Permissions -----------------------------------------------------------------------------


def test_another_owner_cannot_accept_or_decline_for_the_nominee(client, w, run):
    a, b, c = w["owners"]
    cand = run(lambda: elections.nominate(w["e"], person=_person(b), actor=a))
    for who in (a, c):  # the nominator and an unrelated owner
        client.force_login(who)
        for action in ("accept", "withdraw", "remind"):
            response = client.post(
                reverse("election_action", args=[w["e"].pk, action]), {"candidate": cand.pk}
            )
            assert response.status_code in (403, 404)
    cand.refresh_from_db()
    assert not cand.accepted and not cand.withdrawn and cand.reminded_at is None


def test_a_candidate_from_another_election_is_404(client, w, run):
    a, b, _ = w["owners"]
    other = elections.create_election(title="Special", seats=1, actor=w["board"])
    cand = run(lambda: elections.nominate(other, person=_person(b), actor=a))
    client.force_login(b)
    response = client.post(
        reverse("election_action", args=[w["e"].pk, "accept"]), {"candidate": cand.pk}
    )
    assert response.status_code == 404


def test_a_board_member_who_stands_takes_no_step_for_other_nominees(client, w, run):
    a, b, _ = w["owners"]
    board_owner = make_member(board=True, lots=[LotFactory()])
    elections.nominate(w["e"], person=_person(board_owner), actor=board_owner)
    cand = run(lambda: elections.nominate(w["e"], person=_person(b), actor=a))
    mail.outbox.clear()
    for step in (elections.accept_nomination, elections.remind_nominee):
        with pytest.raises(elections.ElectionError, match="another board member"):
            step(cand, actor=board_owner)
    with pytest.raises(elections.ElectionError, match="another board member"):
        elections.withdraw_candidate(cand, actor=board_owner)
    cand.refresh_from_db()
    assert not cand.accepted and not cand.withdrawn and mail.outbox == []
    refused = AuditEvent.objects.filter(
        action=conflicts.AUDIT_ACTION, metadata__area="election"
    ).values_list("metadata__action", flat=True)
    assert sorted(refused) == ["accept", "remind", "withdraw"]
    client.force_login(board_owner)
    page = client.get(reverse("election_detail", args=[w["e"].pk])).content.decode()
    assert "Send a reminder" not in page and "Record acceptance" not in page
    # Their own nomination stays theirs to answer; once they withdraw, they
    # may act for the other nominees again (D87 addendum).
    own = Candidate.objects.unscoped("test").get(election=w["e"], person=_person(board_owner))
    elections.withdraw_candidate(own, actor=board_owner)
    run(lambda: elections.remind_nominee(cand, actor=board_owner))
    assert [m.to for m in mail.outbox] == [[b.email]]


# --- The board's view before voting opens ----------------------------------------------------


def test_board_sees_how_many_have_not_accepted(client, w, run):
    a, b, c = w["owners"]
    run(lambda: elections.nominate(w["e"], person=_person(b), actor=a))
    run(lambda: elections.nominate(w["e"], person=_person(c), actor=a))
    elections.nominate(w["e"], person=_person(a), actor=a)
    client.force_login(w["board"])
    page = client.get(reverse("election_detail", args=[w["e"].pk])).content.decode()
    assert 'id="unaccepted-nominees"' in page
    assert "2 nominees have not accepted yet" in page
    assert page.count(">Send a reminder</button>") == 2
    client.force_login(c)  # an owner sees no board warning
    page = client.get(reverse("election_detail", args=[w["e"].pk])).content.decode()
    assert 'id="unaccepted-nominees"' not in page


def test_reminder_at_most_once_a_day_and_audited_by_ids(client, w, run):
    a, b, _ = w["owners"]
    cand = run(lambda: elections.nominate(w["e"], person=_person(b), actor=a))
    mail.outbox.clear()
    client.force_login(w["board"])
    url = reverse("election_action", args=[w["e"].pk, "remind"])
    run(lambda: client.post(url, {"candidate": cand.pk}))
    [msg] = mail.outbox
    assert msg.to == [b.email] and "Reminder" in msg.subject
    event = AuditEvent.objects.get(action="election.nominee_reminded")
    assert event.metadata == {"candidate_id": cand.pk}
    page = client.get(reverse("election_detail", args=[w["e"].pk])).content.decode()
    assert ">Send a reminder</button>" not in page and "Reminder sent" in page
    run(lambda: client.post(url, {"candidate": cand.pk}))  # too soon: refused
    assert len(mail.outbox) == 1
    with pytest.raises(elections.ElectionError):
        elections.remind_nominee(cand, actor=w["board"])
    Candidate.objects.unscoped("test").filter(pk=cand.pk).update(
        reminded_at=timezone.now() - datetime.timedelta(hours=25)
    )
    cand.refresh_from_db()
    run(lambda: elections.remind_nominee(cand, actor=w["board"]))
    assert len(mail.outbox) == 2
    assert AuditEvent.objects.filter(action="election.nominee_reminded").count() == 2


def test_no_reminder_once_answered(w, run):
    a, b, _ = w["owners"]
    cand = run(lambda: elections.nominate(w["e"], person=_person(b), actor=a))
    elections.accept_nomination(cand, actor=b)
    with pytest.raises(elections.ElectionError):
        elections.remind_nominee(cand, actor=w["board"])


# --- When nominations close (0.60.0, owner-approved) ----------------------------------------


def _closing(w, days=3):
    return timezone.now() + datetime.timedelta(days=days)


def _with_close(w, days=3):
    return elections.create_election(
        title="2028 election", seats=1, nominations_close_at=_closing(w, days), actor=w["board"]
    )


def test_the_close_date_must_be_in_the_future_and_before_the_meeting(w):
    with pytest.raises(elections.ElectionError, match="future"):
        elections.create_election(
            title="X", seats=1, nominations_close_at=timezone.now(), actor=w["board"]
        )
    with pytest.raises(elections.ElectionError, match="before the meeting"):
        elections.create_election(
            title="X",
            seats=1,
            meeting=w["e"].meeting,
            nominations_close_at=w["e"].meeting.starts_at + datetime.timedelta(hours=1),
            actor=w["board"],
        )


def test_the_create_form_requires_the_close_date(client, w):
    client.force_login(w["board"])
    response = client.post(reverse("elections"), {"title": "No date", "seats": 1, "term_years": 2})
    assert response.status_code == 200
    from governance.models import Election

    assert not Election.objects.filter(title="No date").exists()


def test_close_date_in_email_page_and_my_item(client, w, run):
    a, b, _ = w["owners"]
    e = _with_close(w)
    run(lambda: elections.nominate(e, person=_person(b), actor=a))
    when = elections._when(e.nominations_close_at)
    assert f"Nominations close: {when}" in _to(b)[0].body
    [item] = [i for i in my_items.items_for(b) if i.title == ITEM]
    assert item.due == timezone.localdate(e.nominations_close_at)
    client.force_login(b)
    page = client.get(reverse("election_detail", args=[e.pk])).content.decode()
    assert "Nominations close " in page


def test_voting_cannot_open_before_nominations_close(w):
    a = w["owners"][0]
    e = _with_close(w)
    elections.nominate(e, person=_person(a), actor=a)
    with pytest.raises(elections.ElectionError, match="Nominations are open until"):
        elections.open_voting(e, actor=w["board"], **window_kw())
    later = timezone.now() + datetime.timedelta(days=4)  # after the close
    with mock.patch("django.utils.timezone.now", return_value=later):
        with pytest.raises(elections.ElectionError, match="closed on"):
            elections.nominate(e, person=_person(w["owners"][1]), actor=a)
        elections.open_voting(
            e, opens_at=later, closes_at=later + datetime.timedelta(days=8), actor=w["board"]
        )
    e.refresh_from_db()
    assert e.state == "voting"


def test_the_board_moves_the_close_later_only_and_nominees_are_told(client, w, run):
    a, b, c = w["owners"]
    e = _with_close(w)
    run(lambda: elections.nominate(e, person=_person(b), actor=a))
    declined = run(lambda: elections.nominate(e, person=_person(c), actor=a))
    elections.withdraw_candidate(declined, actor=c)
    mail.outbox.clear()
    with pytest.raises(elections.ElectionError, match="never earlier"):
        elections.extend_nominations(e, closes_at=_closing(w, 2), actor=w["board"])
    with pytest.raises(PermissionDenied):
        elections.extend_nominations(e, closes_at=_closing(w, 9), actor=a)
    client.force_login(w["board"])
    later = timezone.localtime(_closing(w, 9)).strftime("%Y-%m-%dT%H:%M")
    run(
        lambda: client.post(
            reverse("election_action", args=[e.pk, "nominations"]),
            {"nominations_close_at": later},
        )
    )
    e.refresh_from_db()
    assert e.nominations_extended_at is not None
    assert timezone.localtime(e.nominations_close_at).strftime("%Y-%m-%dT%H:%M") == later
    assert [m.to for m in mail.outbox] == [[b.email]]  # live nominees only
    assert "Nominations now close" in mail.outbox[0].subject
    event = AuditEvent.objects.get(action="election.nominations_extended")
    assert event.metadata == {"nominees_told": 1}


def test_the_database_refuses_an_earlier_close(w):
    from django.db import DatabaseError, transaction

    from governance.models import Election

    e = _with_close(w)
    with pytest.raises(DatabaseError), transaction.atomic():
        Election.objects.filter(pk=e.pk).update(nominations_close_at=_closing(w, 1))


def test_a_candidate_cannot_move_the_nominations_deadline(w):
    board_owner = make_member(board=True, lots=[LotFactory()])
    e = _with_close(w)
    elections.nominate(e, person=_person(board_owner), actor=board_owner)
    with pytest.raises(elections.ElectionError, match="nominations deadline"):
        elections.extend_nominations(e, closes_at=_closing(w, 9), actor=board_owner)
