"""The chair's live meeting, QR check-in and minutes (0.90.0, owner-approved
mockup; D195, D196).

Chair: autosaved notes and motion, "Ask the board to approve", "Put to an
owner vote", "Table to next meeting", "No action needed", "Add an item from
the floor", the general minutes, the executive session's times, "End meeting
and review minutes". Members: the vote card on desktop and phone, the count
but never the choices while open, "You're recused" with no buttons. QR
check-in: a signed code that changes every minute, tied to the meeting,
refused after the end; once per person; walk-ins by the chair; committee
meetings only when their chair turns it on; owners' quorum. Minutes:
assembled, edited by the chair, approved on each member's device (bound to
the text), published at a majority, filed for owners and sent by their
chosen way; the executive part board only. Action items. Records the
adoption updates. Append-only records, audit by ids, cross-owner refusals.
"""

from __future__ import annotations

import datetime
import json
import time

import pytest
from django.core import mail
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import fresh_mfa
from core.append_only import AppendOnlyError
from governance import agenda, checkin, live_chair, live_meeting, live_minutes
from governance import services as governance
from governance.models import (
    ActionItem,
    AgendaItem,
    AgendaState,
    LiveItemWork,
    LiveMinutes,
    LiveMinutesApproval,
    LivePhase,
    Meeting,
    MeetingArrival,
    MinutesApproval,
    Vote,
    VoteStatus,
)

pytestmark = pytest.mark.django_db

PRIVATE_NOTE = "Zebra settlement figure discussed"


@pytest.fixture
def w():
    lots = [LotFactory(street_address=f"{n} Alpha Way") for n in (1, 2, 3)]
    board = [make_member(board=True, lots=[lot]) for lot in lots]
    owner_lot = LotFactory(street_address="7 Owner Lane")
    return {
        "board": board,
        "lots": lots,
        "manager": make_member(roles=[Role.MANAGER]),
        "owner": make_member(lots=[owner_lot]),
        "owner2": make_member(lots=[LotFactory(street_address="8 Owner Lane")]),
        "owner_lot": owner_lot,
    }


def _meeting(by, *, kind="board", title="Board meeting", ago=5):
    m = governance.create_meeting(
        title=title,
        kind=kind,
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=5),
        actor=by,
    )
    Meeting.objects.filter(pk=m.pk).update(
        starts_at=timezone.now() - datetime.timedelta(minutes=ago)
    )
    m.refresh_from_db()
    return m


def _item(meeting, by, *, title="Repave the pool deck", private=False, lot=None):
    item = agenda.add_item(
        title=title,
        kind="other",
        meeting=meeting,
        needs_decision=True,
        motion_text=f"Moved: {title}.",
        private=private,
        private_topic="collections" if private else "",
        actor=by,
    )
    if lot is not None:
        AgendaItem.objects.unscoped("t").filter(pk=item.pk).update(subject_lot=lot)
    return item


def _client(user) -> Client:
    c = Client()
    c.force_login(user)
    session = c.session
    session[fresh_mfa.SESSION_KEY] = [{"method": "mfa", "type": "totp", "at": time.time()}]
    session.save()
    return c


def _post(c, m, action, xhr=False, **data):
    extra = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"} if xhr else {}
    return c.post(reverse("meeting_live_action", args=[m.pk, action]), data, **extra)


def _running(w, *, present=3):
    b = w["board"]
    m = _meeting(b[0])
    clients = [_client(u) for u in b]
    assert _post(clients[0], m, "start").status_code == 302
    for c in clients[:present]:
        _post(c, m, "check_in")
    return m, clients


def _vote_through(m, clients, item, choices=("approve", "approve", "approve")):
    _post(clients[0], m, "item", item=item.pk)
    _post(clients[0], m, "open_vote")
    decision = live_meeting.open_decision(m)
    for c, choice in zip(clients, choices, strict=False):
        if choice:
            _post(c, m, "cast", choice=choice, decision=decision.pk)
    _post(clients[0], m, "close_vote")
    return decision


# --- The chair's screen ----------------------------------------------------------------------


def test_the_chair_autosaves_notes_and_motion_and_others_cannot(w):
    m, c = _running(w)
    item = _item(m, w["board"][0])
    _post(c[0], m, "item", item=item.pk)
    r = _post(c[0], m, "save_item", xhr=True, item=item.pk, notes="Weekday vs. Saturday.")
    assert r.status_code == 200 and json.loads(r.content)["ok"] is True
    assert json.loads(r.content)["saved"].startswith("Saved ")
    r = _post(c[0], m, "save_item", xhr=True, item=item.pk, motion="Moved: repave in May.")
    assert json.loads(r.content)["ok"]
    item.refresh_from_db()
    assert item.motion_text == "Moved: repave in May."
    assert LiveItemWork.objects.get(meeting=m, item=item).notes == "Weekday vs. Saturday."
    # Another board member is not the chair: refused, in JSON for the script.
    r = _post(c[1], m, "save_item", xhr=True, item=item.pk, notes="Mine")
    assert r.status_code == 400 and "chair" in json.loads(r.content)["error"]
    assert LiveItemWork.objects.get(meeting=m, item=item).notes == "Weekday vs. Saturday."
    # The manager and owners never reach it.
    assert _post(_client(w["manager"]), m, "save_item", item=item.pk).status_code == 403
    assert LiveItemWork.objects.get(meeting=m, item=item).notes == "Weekday vs. Saturday."
    assert _post(_client(w["owner"]), m, "save_item", item=item.pk).status_code == 404
    # The general minutes box.
    r = _post(c[0], m, "save_general", xhr=True, general="Two owners asked about snow.")
    assert json.loads(r.content)["ok"]
    assert live_meeting.live_of(m).general_notes == "Two owners asked about snow."
    audits = AuditEvent.objects.filter(action="meeting.item_notes_saved")
    assert audits.exists()
    assert all("Weekday" not in json.dumps(e.metadata) for e in audits)


def test_members_see_the_count_never_the_choices_until_the_close(w):
    m, c = _running(w)
    item = _item(m, w["board"][0])
    _post(c[0], m, "item", item=item.pk)
    _post(c[0], m, "open_vote")
    decision = live_meeting.open_decision(m)
    _post(c[1], m, "cast", choice="object", decision=decision.pk)
    _post(c[2], m, "cast", choice="approve", decision=decision.pk)
    page = c[1].get(reverse("meeting_live", args=[m.pk]) + "?part=1").content.decode()
    assert "The chair asks for your vote" in page
    assert "2 of 3 voted" in page and "results show when the chair closes the vote" in page
    assert "Against" not in page.split('data-testid="live-tally"')[1].split("</table>")[0]
    present = c[0].get(reverse("meeting_present", args=[m.pk]) + "?part=1").content.decode()
    assert "Voting: 2 of 3 voted" in present and "Against" not in present
    _post(c[0], m, "close_vote")
    page = c[1].get(reverse("meeting_live", args=[m.pk]) + "?part=1").content.decode()
    assert "Against" in page  # by name once closed


def test_while_a_vote_is_open_the_members_vote_card_comes_first_in_the_page(w):
    b = w["board"]
    m, c = _running(w)
    item = _item(m, b[0])
    _post(c[0], m, "item", item=item.pk)
    page = c[1].get(reverse("meeting_live", args=[m.pk]) + "?part=1").content.decode()
    # What is happening now comes before the agenda, so a phone shows it first (0.207.0); a
    # computer keeps the agenda in its own column.
    assert page.index('data-testid="live-current"') < page.index('data-testid="live-agenda"')
    _post(c[0], m, "open_vote")
    page = c[1].get(reverse("meeting_live", args=[m.pk]) + "?part=1").content.decode()
    # The one thing the member must act on comes first in the HTML.
    assert page.index('data-testid="live-vote-card"') < page.index('data-testid="live-agenda"')
    assert page.count('data-testid="live-vote-card"') == 1
    chair = c[0].get(reverse("meeting_live", args=[m.pk]) + "?part=1").content.decode()
    assert chair.index('data-testid="live-vote-card"') < chair.index('data-testid="live-agenda"')


def test_a_recused_member_sees_youre_recused_and_no_buttons(w):
    b = w["board"]
    m, c = _running(w)
    item = _item(m, b[0], title="Fence at 2 Alpha Way", private=True, lot=w["lots"][1])
    _post(c[0], m, "phase", executive="1")
    _post(c[0], m, "item", item=item.pk)
    _post(c[0], m, "open_vote")
    page = c[1].get(reverse("meeting_live", args=[m.pk]) + "?part=1").content.decode()
    assert "You're recused" in page
    assert 'data-testid="live-vote"' not in page
    r = _post(c[1], m, "cast", choice="approve", decision=live_meeting.open_decision(m).pk)
    assert r.status_code == 302
    assert not live_meeting.latest_ballots(live_meeting.open_decision(m)).get(b[1].person.pk)


def test_table_no_action_and_an_item_from_the_floor(w):
    b = w["board"]
    m, c = _running(w)
    nxt = governance.create_meeting(
        title="January meeting",
        kind="board",
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=30),
        actor=b[0],
    )
    tabled = _item(m, b[0], title="Records past retention")
    quiet = _item(m, b[0], title="Reserve plan and minimum")
    _post(c[0], m, "item", item=tabled.pk)
    _post(c[0], m, "table")
    _post(c[0], m, "item", item=quiet.pk)
    _post(c[0], m, "no_action")
    quiet.refresh_from_db()
    assert quiet.state == AgendaState.NOTED
    page = c[1].get(reverse("meeting_live", args=[m.pk]) + "?part=1").content.decode()
    assert "Tabled" in page and "No action" in page
    _post(c[0], m, "floor", title="Snow removal on the common drive", motion="")
    floor = AgendaItem.objects.unscoped("t").get(title="Snow removal on the common drive")
    assert floor.meeting_id == m.pk and floor.added_at_meeting and not floor.private
    # In the executive session a floor item is private.
    _post(c[0], m, "phase", executive="1")
    _post(c[0], m, "floor", title="Counsel's letter", motion="Moved: reply.")
    assert AgendaItem.objects.unscoped("t").get(title="Counsel's letter").private
    _post(c[0], m, "phase", executive="0")
    # Only the chair.
    _post(c[1], m, "item", item=floor.pk)
    _post(c[1], m, "table")
    assert not LiveItemWork.objects.filter(item=floor, outcome="tabled").exists()
    # At the end the tabled item moves to the next meeting.
    r = _post(c[0], m, "end_review")
    assert r.status_code == 302 and r.url == reverse("live_minutes", args=[m.pk])
    tabled.refresh_from_db()
    assert tabled.meeting_id == nxt.pk and "Tabled" in tabled.outcome_note


def test_the_executive_session_has_times_only_in_the_open_minutes(w):
    b = w["board"]
    m, c = _running(w)
    secret = _item(m, b[0], title="Collections for a named owner", private=True)
    _post(c[0], m, "phase", executive="1")
    _post(c[0], m, "item", item=secret.pk)
    _post(c[0], m, "save_item", xhr=True, item=secret.pk, notes=PRIVATE_NOTE)
    _post(c[0], m, "phase", executive="0")
    assert LivePhase.objects.filter(meeting=m).count() == 2
    _post(c[0], m, "end_review")
    minutes = LiveMinutes.objects.get(meeting=m)
    assert "Executive session:" in minutes.text
    assert PRIVATE_NOTE not in minutes.text and "Collections for a named owner" not in minutes.text
    assert PRIVATE_NOTE in minutes.private


# --- Put to an owner vote ------------------------------------------------------------------------


def _owner_rules():
    from community.models import GoverningRule

    for key, value, citation in (
        ("vote.quorum_percent", "20", "Bylaws §2.6"),
        ("vote.pass_percent", "51", "Bylaws §2.7"),
    ):
        GoverningRule.objects.update_or_create(
            key=key, defaults={"value": value, "citation": citation}
        )


def test_put_to_an_owner_vote_opens_it_after_the_board_approves_and_the_result_returns(w):
    b = w["board"]
    _owner_rules()
    m, c = _running(w)
    item = _item(m, b[0], title="Allow sheds")
    _post(c[0], m, "item", item=item.pk)
    _post(c[0], m, "owner_vote")
    decision = live_meeting.open_decision(m)
    assert decision.text.startswith("Send this question to an owner vote: ")
    for client in c:
        _post(client, m, "cast", choice="approve", decision=decision.pk)
    _post(c[0], m, "close_vote")
    work = LiveItemWork.objects.get(meeting=m, item=item)
    vote = work.owner_vote
    item.refresh_from_db()
    assert vote is not None, item.outcome_note
    assert vote.status == VoteStatus.OPEN
    assert vote.description.startswith("Moved: Allow sheds.")
    assert [o.label for o in vote.options.order_by("position")] == ["For", "Against"]
    assert (vote.closes_at - vote.opened_at).days >= 7
    item.refresh_from_db()
    assert item.outcome_note.startswith("Owner vote open until ")
    page = c[1].get(reverse("meeting_live", args=[m.pk]) + "?part=1").content.decode()
    assert "Owner vote open until" in page
    # The vote closes: the result returns to the item.
    import time_machine

    with time_machine.travel(vote.closes_at + datetime.timedelta(minutes=1), tick=False):
        governance.close_vote(vote, actor=governance.SYSTEM, at_deadline=True)
    item.refresh_from_db()
    assert item.state == AgendaState.RECORDED and item.outcome_note.startswith("Owner vote: ")
    assert AuditEvent.objects.filter(action="meeting.owner_vote_result").exists()


def test_an_owner_vote_needs_the_rules_and_a_public_item(w):
    b = w["board"]
    m, c = _running(w)
    item = _item(m, b[0])
    _post(c[0], m, "item", item=item.pk)
    _post(c[0], m, "owner_vote")
    assert live_meeting.open_decision(m) is None  # no quorum and pass rules yet
    assert not Vote.objects.exists()


# --- QR check-in ---------------------------------------------------------------------------------


def test_the_code_changes_every_minute_is_tied_to_the_meeting_and_not_guessable(w):
    b = w["board"]
    m = _meeting(b[0])
    other = _meeting(b[0], title="Other meeting")
    code = checkin.current_code(m)
    assert checkin.code_ok(m, code)
    assert not checkin.code_ok(other, code)
    minute, mac = code.split(".")
    assert len(mac) == 40
    assert not checkin.code_ok(m, f"{minute}.{'0' * 40}")
    assert not checkin.code_ok(m, f"{int(minute) + 1}.{mac}")
    later = timezone.now() + datetime.timedelta(minutes=1)
    assert checkin.current_code(m, later) != code
    stale = timezone.now() + datetime.timedelta(minutes=checkin.VALID_MINUTES + 1)
    assert not checkin.code_ok(m, code, stale)
    assert checkin.code_record(m).key != checkin.code_record(other).key


def test_im_here_after_sign_in_once_per_person_and_refused_after_the_end(w):
    b = w["board"]
    m, c = _running(w)
    code = checkin.current_code(m)
    url = reverse("meeting_here", args=[m.pk, code])
    anon = Client().get(url)
    assert anon.status_code == 302 and "/accounts/" in anon.url  # no anonymous page (D79)
    owner = _client(w["owner"])
    # Owner 2026-12-16: signing in checks in; the page sends itself.
    assert "data-submit-on-load" in owner.get(url).content.decode()
    owner.post(url, {"code": code})
    owner.post(url, {"code": code})
    arrivals = MeetingArrival.objects.unscoped("test").filter(meeting=m)
    assert arrivals.count() == 1 and arrivals.get().how == "qr"
    assert arrivals.get().person_id == w["owner"].person.pk
    # A code from another meeting is refused.
    other = _meeting(b[0], title="Other meeting")
    _client(w["owner2"]).post(url, {"code": checkin.current_code(other)})
    assert not MeetingArrival.objects.unscoped("test").filter(person=w["owner2"].person).exists()
    # The chair adds a walk-in by hand.
    _post(c[0], m, "walk_in", person=w["owner2"].person.pk)
    walk = MeetingArrival.objects.unscoped("test").get(person=w["owner2"].person)
    assert walk.how == "walk_in" and walk.added_by_id == b[0].pk
    # Not the chair: refused.
    _post(c[1], m, "walk_in", person=w["manager"].person.pk)
    assert not MeetingArrival.objects.unscoped("test").filter(person=w["manager"].person).exists()
    # After the end: refused.
    _post(c[0], m, "end")
    late = _client(w["manager"])
    late.post(url, {"code": code})
    assert not MeetingArrival.objects.unscoped("test").filter(person=w["manager"].person).exists()
    with pytest.raises(checkin.CheckInError):
        checkin.arrive(m, checkin.current_code(m), actor=w["manager"])
    audit = AuditEvent.objects.filter(action="meeting.arrived")
    assert audit.count() == 2
    assert all(set(e.metadata) == {"meeting_id", "arrival_id", "how"} for e in audit)


def test_owners_meeting_arrivals_count_for_its_quorum(w):
    from governance import elections

    b = w["board"]
    m = _meeting(b[0], kind="annual", title="Annual owners' meeting")
    before = elections.quorum_status(m)["represented"]
    checkin.arrive(m, checkin.current_code(m), actor=w["owner"])
    assert elections.quorum_status(m)["represented"] == before + 1
    # The board or the manager shows the code; an owner sees nothing of it.
    assert _client(w["manager"]).get(reverse("meeting_checkin", args=[m.pk])).status_code == 200
    assert _client(w["owner"]).get(reverse("meeting_checkin", args=[m.pk])).status_code == 404


def test_a_committee_meeting_has_a_code_only_when_its_chair_turns_it_on(w):
    from governance.models import CommitteeRole

    b = w["board"]
    committee = governance.create_committee(name="Landscape", actor=b[0])
    governance.appoint_committee_member(
        committee, person=w["owner"].person, role=CommitteeRole.CHAIR, actor=b[0]
    )
    governance.appoint_committee_member(committee, person=w["owner2"].person, actor=b[0])
    m = _meeting(b[0], kind="committee", title="Landscape committee")
    assert not checkin.applies(m)
    with pytest.raises(checkin.CheckInError):
        checkin.arrive(m, checkin.current_code(m), actor=w["owner2"])
    # A member who is not the chair cannot turn it on.
    member = _client(w["owner2"])
    member.post(
        reverse("meeting_checkin_action", args=[m.pk, "code_on"]), {"committee": committee.pk}
    )
    assert not checkin.applies(m)
    chair = _client(w["owner"])
    chair.post(
        reverse("meeting_checkin_action", args=[m.pk, "code_on"]), {"committee": committee.pk}
    )
    assert checkin.applies(m)
    checkin.arrive(m, checkin.current_code(m), actor=w["owner2"])
    page = chair.get(reverse("meeting_checkin", args=[m.pk])).content.decode()
    assert w["owner2"].person.display_name in page and 'aria-label="Check-in QR code"' in page
    # The member sees the list, never the code.
    page = member.get(reverse("meeting_checkin", args=[m.pk])).content.decode()
    assert w["owner2"].person.display_name in page
    assert 'aria-label="Check-in QR code"' not in page


def test_another_committees_chair_never_sees_who_came(w):
    """Integration 0.90.0: chairing one committee opens the check-in page of
    another committee's meeting only to turn one's own code on; the names of
    who came are never shown."""
    from governance.models import CommitteeRole

    b = w["board"]
    landscape = governance.create_committee(name="Landscape", actor=b[0])
    governance.appoint_committee_member(
        landscape, person=w["owner"].person, role=CommitteeRole.CHAIR, actor=b[0]
    )
    governance.appoint_committee_member(landscape, person=w["owner2"].person, actor=b[0])
    pool = governance.create_committee(name="Pool", actor=b[0])
    other_chair = make_member(lots=[LotFactory(street_address="9 Owner Lane")])
    governance.appoint_committee_member(
        pool, person=other_chair.person, role=CommitteeRole.CHAIR, actor=b[0]
    )
    m = _meeting(b[0], kind="committee", title="Landscape committee")
    _client(w["owner"]).post(
        reverse("meeting_checkin_action", args=[m.pk, "code_on"]), {"committee": landscape.pk}
    )
    checkin.arrive(m, checkin.current_code(m), actor=w["owner2"])
    name = w["owner2"].person.display_name
    response = _client(other_chair).get(reverse("meeting_checkin", args=[m.pk]))
    assert response.status_code == 404 or name not in response.content.decode()
    # The committee's own chair still sees the list.
    assert name in _client(w["owner"]).get(reverse("meeting_checkin", args=[m.pk])).content.decode()


# --- Minutes -------------------------------------------------------------------------------------


def _consent(user):
    community.update_my_profile(user=user, electronic_notice_consent=True)


def test_minutes_are_assembled_edited_approved_on_each_device_and_published(
    w, django_capture_on_commit_callbacks
):
    b = w["board"]
    _consent(w["owner"])
    m, c = _running(w)
    item = _item(m, b[0], title="Adopt the FY2027 budget")
    checkin.arrive(m, checkin.current_code(m), actor=w["owner"])
    _post(c[0], m, "item", item=item.pk)
    _post(c[0], m, "save_item", xhr=True, item=item.pk, notes="No change to the assessment.")
    _vote_through(m, c, item)
    _post(c[0], m, "save_general", xhr=True, general="Owner comment period.")
    _post(c[0], m, "end_review")
    minutes = LiveMinutes.objects.get(meeting=m)
    text = minutes.text
    for part in (
        "Called to order",
        "Present (board):",
        "Also present: " + w["owner"].person.display_name,
        "Quorum: 3 of 3",
        "2. Adopt the FY2027 budget",  # 1 is Call to order (D-ONE-AGENDA)
        "Motion: Moved: Adopt the FY2027 budget.",
        "Approved 3-0 at",
        "Notes: No change to the assessment.",
        "General: Owner comment period.",
        "Adjourned",
    ):
        assert part in text, part
    review = reverse("live_minutes", args=[m.pk])
    # Only the chair edits; the owner never sees the page.
    c[1].post(review, {"action": "edit", "text": "Mine"})
    assert LiveMinutes.objects.get(pk=minutes.pk).text == text
    assert _client(w["owner"]).get(review).status_code == 404
    assert _client(w["manager"]).get(review).status_code == 404
    c[0].post(review, {"action": "edit", "text": text + "\nCorrected."})
    c[0].post(review, {"action": "send", "mode": "now"})
    minutes.refresh_from_db()
    assert minutes.mode == "now" and minutes.sha256
    # An approval of an older text is refused.
    assert "data-send-check" not in c[1].get(review).content.decode()
    c[1].post(review, {"action": "approve", "sha": "0" * 64})
    assert not LiveMinutesApproval.objects.unscoped("test").exists()
    c[1].post(review, {"action": "approve", "sha": minutes.sha256})
    assert LiveMinutesApproval.objects.unscoped("test").count() == 1
    # The first approval sends nothing; the one that publishes asks for SEND (D-ASK).
    assert "data-send-check" in c[2].get(review).content.decode()
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        c[2].post(review, {"action": "approve", "sha": minutes.sha256})
    minutes.refresh_from_db()
    assert minutes.published_at and minutes.delivered_at
    m.refresh_from_db()
    approval = MinutesApproval.objects.get(meeting=m)
    assert approval.document_id == m.minutes_document_id == minutes.document_id
    # One path with Publish (coordinator 2026-12-10): the owners' archive lists it once.
    from governance.models import MeetingPublication

    publication = MeetingPublication.objects.get(meeting=m)
    assert publication.document_id == minutes.document_id
    assert "No change to the assessment." in publication.search_text
    owner_archive = _client(w["owner"]).get(reverse("meetings_archive")).content.decode()
    assert owner_archive.count(m.title) >= 1
    from core.scoping import system_access
    from documents.models import Document

    with system_access("t"):
        doc = Document.objects.get(pk=minutes.document_id)
    assert doc.visibility == "owners" and doc.category == "minutes"
    sent = [e for e in mail.outbox if "Minutes of the" in e.subject]
    assert sent and w["owner"].email in sent[0].to
    assert AuditEvent.objects.filter(action="meeting.minutes_sent_to_owners").exists()
    assert AuditEvent.objects.filter(action="meeting.minutes_published").exists()


def test_an_edit_after_sending_needs_new_approvals(w):
    b = w["board"]
    m, c = _running(w)
    _post(c[0], m, "end_review")
    review = reverse("live_minutes", args=[m.pk])
    c[0].post(review, {"action": "send", "mode": "now"})
    first = LiveMinutes.objects.get(meeting=m).sha256
    c[1].post(review, {"action": "approve", "sha": first})
    c[0].post(review, {"action": "edit", "text": "A different text"})
    minutes = LiveMinutes.objects.get(meeting=m)
    assert minutes.sha256 != first
    assert live_minutes._approvers(minutes) == set()
    c[2].post(review, {"action": "approve", "sha": minutes.sha256})
    assert not LiveMinutes.objects.get(meeting=m).published_at
    del b


def test_approve_at_the_next_meeting_files_a_board_only_draft(w):
    m, c = _running(w)
    _post(c[0], m, "end_review")
    c[0].post(reverse("live_minutes", args=[m.pk]), {"action": "send", "mode": "next"})
    minutes = LiveMinutes.objects.get(meeting=m)
    assert minutes.mode == "next" and minutes.document_id and not minutes.published_at
    from core.scoping import system_access
    from documents.models import Document

    with system_access("t"):
        assert Document.objects.get(pk=minutes.document_id).visibility == "board"
    # It waits in each board member's My items.
    from core import my_items

    # A hard gate (Aikido #51, owner 2026-12-16): approved only once a later
    # meeting has started; until then nobody is asked and nobody can approve.
    titles = [i.title for i in my_items.items_for(w["board"][1])]
    assert not any(t.startswith("Approve the minutes of") for t in titles)
    review = reverse("live_minutes", args=[m.pk])
    c[1].post(review, {"action": "approve", "sha": minutes.sha256})
    assert not LiveMinutesApproval.objects.unscoped("test").exists()
    assert "approved at the next meeting" in c[1].get(review).content.decode()
    from governance import services as governance

    later = governance.create_meeting(
        title="Next board meeting",
        kind="board",
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=20),
        actor=w["board"][0],
    )
    owners_meeting = governance.create_meeting(
        title="Annual owners' meeting",
        kind="annual",
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=21),
        actor=w["board"][0],
    )
    past = timezone.now() - datetime.timedelta(minutes=5)
    with system_access("t"):
        # Review BUG-002: an owners' meeting, or a board meeting whose time
        # merely passed, does not open the gate; a held board meeting does.
        type(later).objects.filter(pk__in=[later.pk, owners_meeting.pk]).update(starts_at=past)
        type(later).objects.filter(pk=owners_meeting.pk).update(status="held")
    assert live_minutes.approval_hold(m, minutes)
    with system_access("t"):
        type(later).objects.filter(pk=later.pk).update(status="held")
    titles = [i.title for i in my_items.items_for(w["board"][1])]
    assert any(t.startswith("Approve the minutes of") for t in titles)
    c[1].post(review, {"action": "approve", "sha": minutes.sha256})
    assert LiveMinutesApproval.objects.unscoped("test").count() == 1


# --- Action items --------------------------------------------------------------------------------


def test_an_action_item_reaches_my_items_and_the_next_packet(w):
    b = w["board"]
    m, c = _running(w)
    item = _item(m, b[0])
    _post(c[0], m, "item", item=item.pk)
    due = (timezone.localdate() + datetime.timedelta(days=10)).isoformat()
    _post(
        c[0],
        m,
        "action_add",
        item=item.pk,
        text="Book a sign-in table",
        assignee=w["manager"].pk,
        due_on=due,
    )
    action = ActionItem.objects.get()
    assert action.assignee_id == w["manager"].pk
    from core import my_items

    assert "Book a sign-in table" in [i.title for i in my_items.items_for(w["manager"])]
    nxt = governance.create_meeting(
        title="January meeting",
        kind="board",
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=30),
        actor=b[0],
    )
    assert any("Book a sign-in table" in line for line in live_chair.packet_action_lines(nxt))
    # Somebody else's action item: 404; the assignee marks it done.
    url = reverse("action_item", args=[action.pk])
    assert _client(w["owner"]).get(url).status_code == 404
    assert _client(w["owner"]).post(url).status_code == 404
    _client(w["manager"]).post(url)
    action.refresh_from_db()
    assert action.done_at and action.done_by_id == w["manager"].pk
    # An owner can't be given one.
    _post(c[0], m, "action_add", text="Owner job", assignee=w["owner"].pk, due_on=due)
    assert ActionItem.objects.count() == 1


# --- Records the adoption updates ------------------------------------------------------------


def test_a_records_disposal_vote_moves_to_its_disposal_step():
    from governance import agenda_sources

    note = agenda_sources.SOURCES["records_disposal"].on_adopted(
        type("R", (), {"pk": 4})(), None, None, None
    )
    assert "confirm disposal request #4 on Records retention" in note
    assert not agenda_sources.SOURCES["records_disposal"].synced
    assert not agenda_sources.SOURCES["arc_referral"].synced


# --- Append-only ---------------------------------------------------------------------------------


def test_arrivals_approvals_and_phases_are_append_only(w):
    b = w["board"]
    m, c = _running(w)
    _post(c[0], m, "phase", executive="1")
    checkin.arrive(m, checkin.current_code(m), actor=w["owner"])
    _post(c[0], m, "end_review")
    c[0].post(reverse("live_minutes", args=[m.pk]), {"action": "send", "mode": "now"})
    c[1].post(
        reverse("live_minutes", args=[m.pk]),
        {"action": "approve", "sha": LiveMinutes.objects.get(meeting=m).sha256},
    )
    for model in (MeetingArrival, LiveMinutesApproval, LivePhase):
        row = model._base_manager.first()
        with pytest.raises(AppendOnlyError):
            row.save()
        with pytest.raises(AppendOnlyError):
            model.objects.filter(pk=row.pk).update(pk=row.pk)
        with pytest.raises(AppendOnlyError):
            row.delete()
    del b


# --- Who may open the new pages (cross-owner) ---------------------------------------------------


def test_owners_and_former_roles_never_reach_the_board_pages(w):
    b = w["board"]
    m, _c = _running(w)
    owner = _client(w["owner"])
    for name in ("meeting_live", "live_minutes"):
        assert owner.get(reverse(name, args=[m.pk])).status_code == 404, name
    assert owner.get(reverse("meeting_checkin", args=[m.pk])).status_code == 404
    for action in (
        "save_item",
        "save_general",
        "owner_vote",
        "table",
        "no_action",
        "floor",
        "action_add",
        "walk_in",
        "end_review",
    ):
        assert _post(owner, m, action).status_code == 404, action
    # The manager reads the live page and the check-in screen, never acts.
    manager = _client(w["manager"])
    assert manager.get(reverse("meeting_live", args=[m.pk])).status_code == 200
    assert _post(manager, m, "floor", title="Manager item").status_code == 403
    assert not AgendaItem.objects.unscoped("t").filter(title="Manager item").exists()
    del b


# --- An ARC request referred to the board: the adopted motion records the ARC decision ----------


def _arc_world():
    """The ARC world of arc/tests/test_two_votes_send_back.py (its fixture's
    body): one reviewer left, three board members."""
    lot, neighbor_lot = LotFactory(), LotFactory()
    board = make_member(board=True)
    for key, value, cite in (
        ("arc.review_days", "45", "Declaration §9.3"),
        ("arc.appeal_days", "30", "Declaration §9.5"),
    ):
        community.set_rule(key=key, value=value, citation=cite, actor=board)
    return {
        "lot": lot,
        "neighbor_lot": neighbor_lot,
        "owner": make_member(lots=[lot]),
        "r1": make_member(roles=[Role.ARC_REVIEWER]),
        "r2": make_member(roles=[Role.ARC_REVIEWER]),
        "r3": make_member(roles=[Role.ARC_REVIEWER]),
        "neighbor_reviewer": make_member(lots=[neighbor_lot], roles=[Role.ARC_REVIEWER]),
        "b1": board,
        "b2": make_member(board=True),
        "b3": make_member(board=True),
        "manager": make_member(roles=[Role.MANAGER]),
    }


def _arc_adopted_at_the_meeting(outcome):
    from arc import services as arc
    from arc.tests.test_two_votes_send_back import in_review, near_deadline
    from community.models import RoleAssignment
    from core.scoping import system_access

    aw = _arc_world()
    with system_access("t"):
        for who in (aw["r2"], aw["r3"], aw["neighbor_reviewer"]):
            RoleAssignment.objects.filter(person__user=who).delete()
    req = near_deadline(in_review(aw))
    arc.refer_if_short(req, arc.VoteStage.REVIEW)
    item = AgendaItem.objects.unscoped("t").get(source_key="arc_referral", source_id=req.pk)
    assert item.private and item.subject_lot_id == aw["lot"].pk
    m = _meeting(aw["b1"])
    AgendaItem.objects.unscoped("t").filter(pk=item.pk).update(meeting=m, state="sent")
    clients = [_client(u) for u in (aw["b1"], aw["b2"], aw["b3"])]
    _post(clients[0], m, "start")
    for c in clients:
        _post(c, m, "check_in")
    _post(clients[0], m, "phase", executive="1")
    _post(clients[0], m, "item", item=item.pk)
    _post(clients[0], m, "save_item", xhr=True, item=item.pk, record_outcome=outcome)
    _vote_through(m, clients, item)
    item.refresh_from_db()
    return aw, req, item


def test_a_request_the_meeting_sends_back_is_returned_to_the_owner():
    """Returned for changes is no ARC decision, but the motion was carried out."""
    from arc.models import ArcRequest, ArcState
    from arc.services import SEND_BACK

    _aw, req, item = _arc_adopted_at_the_meeting(SEND_BACK)
    assert item.state == AgendaState.RECORDED and "sent back to the owner" in item.outcome_note
    state = ArcRequest.objects.unscoped("t").values_list("state", flat=True).get(pk=req.pk)
    assert state == ArcState.CHANGES_REQUESTED


def test_an_arc_vote_at_the_meeting_records_the_arc_decision():
    from arc.models import ArcRequest, ArcState, DecisionVote
    from core.scoping import system_access

    aw, req, item = _arc_adopted_at_the_meeting(ArcState.APPROVED)
    with system_access("t"):
        cited = item.decisions.values_list("rule_citation", flat=True)
        assert list(cited) == [agenda.MEETING_RULE]  # #466 BUG-002
        req = ArcRequest.objects.unscoped("t").get(pk=req.pk)
        votes = DecisionVote.objects.filter(request=req)
        assert req.state == ArcState.APPROVED
        assert {v.voter_id for v in votes} >= {aw["b1"].pk, aw["b2"].pk, aw["b3"].pk}
        assert all(v.at_board_meeting.startswith("Board meeting") for v in votes)
    assert item.state == AgendaState.RECORDED and "ARC decision recorded" in item.outcome_note
    assert AuditEvent.objects.filter(action="arc.board_meeting_votes").exists()


def test_a_disposal_request_goes_on_the_board_agenda_from_records_retention(w):
    from documents.models import DisposalRequest

    req = DisposalRequest.objects.create(reason="Past the schedule", proposed_by=w["board"][0])
    url = reverse("records_disposal_agenda", args=[req.pk])
    assert _client(w["owner"]).post(url).status_code in (403, 404)
    assert not AgendaItem.objects.unscoped("t").filter(source_key="records_disposal").exists()
    _client(w["board"][1]).post(url)
    item = AgendaItem.objects.unscoped("t").get(source_key="records_disposal", source_id=req.pk)
    assert item.title == f"Dispose of records past retention (request #{req.pk})"


@pytest.mark.django_db
def test_owner_vote_window_is_at_least_the_owners_notice_days():
    """The owner vote put from the chair's screen stays open at least the
    owners' notice period for a meeting when the governing rules set one
    (rule meeting.owner_notice_days; the shortest voting period otherwise)."""
    from community.rules import rule
    from governance import window

    shortest = window.min_open_days()
    notice = int(rule("meeting.owner_notice_days") or 0)
    assert live_chair.owner_vote_days() == max(shortest, notice, 1)
    longer = max(shortest, notice) + 7
    community.set_rule(
        key="meeting.owner_notice_days",
        value=str(longer),
        citation="Bylaws",
        actor=governance.SYSTEM,
    )
    assert live_chair.owner_vote_days() == longer


# --- 0.104.0 review BUG-001: the owner vote's type comes from its wording ---------------


def test_an_owner_vote_on_a_typed_matter_opens_as_that_type(w):
    b = w["board"]
    _owner_rules()
    m, c = _running(w)
    item = _item(m, b[0], title="Capital improvement: a new pavilion")
    _post(c[0], m, "item", item=item.pk)
    _post(c[0], m, "owner_vote")
    decision = live_meeting.open_decision(m)
    for client in c:
        _post(client, m, "cast", choice="approve", decision=decision.pk)
    _post(c[0], m, "close_vote")
    vote = LiveItemWork.objects.get(meeting=m, item=item).owner_vote
    assert vote is not None and vote.vote_type == "capital_improvement"


def test_a_directors_removal_is_refused_before_the_board_votes(w):
    """§ 5303(f): only owners at their own noticed meeting remove a director (#679)."""
    b = w["board"]
    _owner_rules()
    m, c = _running(w)
    item = _item(m, b[0], title="Remove director Pat Example")
    _post(c[0], m, "item", item=item.pk)
    _post(c[0], m, "owner_vote")
    assert live_meeting.open_decision(m) is None
    assert not Vote.objects.exists()


def test_a_bylaws_amendment_is_refused_before_the_board_votes(w):
    b = w["board"]
    _owner_rules()
    m, c = _running(w)
    item = _item(m, b[0], title="Amend the Bylaws, Article 3")
    _post(c[0], m, "item", item=item.pk)
    _post(c[0], m, "owner_vote")
    assert live_meeting.open_decision(m) is None
    assert not Vote.objects.exists()


def test_an_item_naming_two_typed_matters_is_refused_before_the_board_votes(w):
    """0.105.0 review BUG-002: never the first or the weaker of two types."""
    b = w["board"]
    _owner_rules()
    m, c = _running(w)
    item = _item(m, b[0], title="Reject the 2027 budget and approve the capital improvement")
    _post(c[0], m, "item", item=item.pk)
    _post(c[0], m, "owner_vote")
    assert live_meeting.open_decision(m) is None
    assert not Vote.objects.exists()


def test_a_bylaws_amendment_named_only_in_the_motion_is_refused_too(w):
    b = w["board"]
    _owner_rules()
    m, c = _running(w)
    item = _item(m, b[0], title="Article 3 change")
    item.motion_text = "Move to amend the Bylaws, Article 3."
    item.save(update_fields=["motion_text"])
    _post(c[0], m, "item", item=item.pk)
    _post(c[0], m, "owner_vote")
    assert live_meeting.open_decision(m) is None
    assert not Vote.objects.exists()


def test_the_action_item_email_is_role_mail(w, monkeypatch):
    """Aikido #10 (D164): the assignee's email is sent because of a board or
    manager role, so it goes as role mail and the elevation guard can hold it
    for a member whose role it holds."""
    import django.core.mail

    from core import email as core_email

    kinds = []
    monkeypatch.setattr(
        django.core.mail, "send_mail", lambda *a, **k: kinds.append(core_email._kind.get())
    )
    b = w["board"]
    m, c = _running(w)
    item = _item(m, b[0])
    _post(c[0], m, "item", item=item.pk)
    due = (timezone.localdate() + datetime.timedelta(days=10)).isoformat()
    _post(c[0], m, "action_add", item=item.pk, text="Call the paver", assignee=b[1].pk, due_on=due)
    assert ActionItem.objects.filter(text="Call the paver").exists()
    assert kinds == [core_email.BOARD]
