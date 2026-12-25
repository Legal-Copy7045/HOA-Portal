"""Catch-up 0.173, meetings, elections and the base calendar: the outcome a motion
decides stays fixed once its vote opens, a decided item never moves with the tabled
ones, minutes reach every owner even when one email fails, and what voters were shown
or an election was opened on can't change behind it."""

from __future__ import annotations

import datetime
import re

import pytest
from django.core import mail
from django.db import transaction
from django.utils import timezone

from accounts.models import User
from audit.models import AuditEvent
from comms.models import AfterCommitSend, Mailing
from community import services as community
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access
from documents import services as documents
from documents.tests.helpers import pdf
from governance import (
    elections,
    letter_draft,
    live_chair,
    live_meeting,
    live_minutes,
    opcal,
    presidents_letter,
    resolution_summary,
    statute_rules,
    vote_documents,
)
from governance import services as gov
from governance.models import (
    AgendaItem,
    AgendaState,
    DailySummaryPaper,
    LiveItemWork,
    LiveMinutes,
    LiveOutcome,
    MinutesApproval,
)
from governance.models_letter import PresidentsLetter
from governance.tests import test_base_calendar as cal
from governance.tests import test_live_meeting_090 as live
from governance.tests import test_presidents_letter as letters
from governance.tests import test_resolution_summary as summaries
from governance.tests import test_statute_rules as statute
from governance.tests import test_vote_documents as docs
from governance.tests.helpers import window_kw

FIXED_DAY = datetime.date(2026, 10, 5)  # the base calendar plans FY2027 then
pytestmark = pytest.mark.django_db

# Their worlds, by names that say which.
meeting_world, election_world, documents_world = live.w, statute.w, docs.w
letter_world, letter_w, summary_world = letters.letter_world, letters.w, summaries.w
configured = cal.configured


# --- The live meeting ----------------------------------------------------------------------


@pytest.mark.parametrize("state", ["voting", "adopted", "recorded", "failed"])
def test_the_outcome_a_motion_decides_is_fixed_once_its_vote_opens(
    meeting_world, monkeypatch, state
):
    w = meeting_world
    m, c = live._running(w)
    item = live._item(m, w["board"][0])
    monkeypatch.setattr(live_chair, "outcome_choices", lambda _i: [("yes", "Yes"), ("no", "No")])
    live._post(c[0], m, "item", item=item.pk)
    live_chair.save_item(m, item.pk, record_outcome="yes", actor=w["board"][0])
    AgendaItem.objects.unscoped("t").filter(pk=item.pk).update(state=state)
    with pytest.raises(live_meeting.LiveMeetingError, match="vote on this item has opened"):
        live_chair.save_item(m, item.pk, record_outcome="no", actor=w["board"][0])
    assert LiveItemWork.objects.get(item=item).record_outcome == "yes"
    # Notes are still kept while the vote is open.
    live_chair.save_item(m, item.pk, notes="Counted twice.", actor=w["board"][0])
    assert LiveItemWork.objects.get(item=item).notes == "Counted twice."


@pytest.mark.parametrize("state", ["voting", "adopted", "failed"])
def test_a_motion_is_never_reworded_after_its_vote(meeting_world, state):
    w = meeting_world
    m, c = live._running(w)
    item = live._item(m, w["board"][0])
    live._post(c[0], m, "item", item=item.pk)
    live_meeting.amend_motion(m, "To mow twice a month.", actor=w["board"][0])
    AgendaItem.objects.unscoped("t").filter(pk=item.pk).update(state=state)
    with pytest.raises(live_meeting.LiveMeetingError, match="its motion can't change now"):
        live_meeting.amend_motion(m, "To mow weekly.", actor=w["board"][0])
    item.refresh_from_db()
    assert item.motion_text == "To mow twice a month."


def test_an_outcome_left_blank_can_still_be_said_once_after_the_vote_opened(
    meeting_world, monkeypatch
):
    w = meeting_world
    m, c = live._running(w)
    item = live._item(m, w["board"][0])
    monkeypatch.setattr(live_chair, "outcome_choices", lambda _i: [("yes", "Yes"), ("no", "No")])
    live._post(c[0], m, "item", item=item.pk)
    AgendaItem.objects.unscoped("t").filter(pk=item.pk).update(state="voting")
    live_chair.save_item(m, item.pk, record_outcome="yes", actor=w["board"][0])
    assert LiveItemWork.objects.get(item=item).record_outcome == "yes"
    with pytest.raises(live_meeting.LiveMeetingError, match="vote on this item has opened"):
        live_chair.save_item(m, item.pk, record_outcome="no", actor=w["board"][0])


@pytest.mark.parametrize(
    ("state", "shown"),
    [("failed", "Tabled"), ("adopted", "Approved"), ("recorded", "Approved")],
)
def test_an_item_not_approved_then_tabled_reads_tabled(meeting_world, state, shown):
    w = meeting_world
    m, _c = live._running(w)
    item = live._item(m, w["board"][0])
    item.state = state
    work = LiveItemWork(meeting=m, item=item, outcome=LiveOutcome.TABLED)
    assert live_chair.item_state(item, work, None)[0].startswith(shown)


def test_an_item_tabled_then_decided_stays_at_its_meeting(meeting_world):
    w = meeting_world
    b = w["board"]
    m, c = live._running(w)
    decided = live._item(m, b[0], title="Decided after all")
    tabled = live._item(m, b[0], title="Really tabled")
    for item in (decided, tabled):
        live._post(c[0], m, "item", item=item.pk)
        live._post(c[0], m, "table")
        assert LiveItemWork.objects.get(item=item).outcome == LiveOutcome.TABLED
    live._vote_through(m, c, decided)
    assert LiveItemWork.objects.get(item=decided).outcome != LiveOutcome.TABLED
    live._post(c[0], m, "end_review")
    decided.refresh_from_db()
    tabled.refresh_from_db()
    assert decided.meeting_id == m.pk
    assert decided.state in (AgendaState.ADOPTED, AgendaState.RECORDED)
    assert tabled.meeting_id != m.pk and tabled.state != AgendaState.ADOPTED
    text = LiveMinutes.objects.get(meeting=m).text
    assert "Approved 3-0" in text


def test_a_decided_item_still_marked_tabled_never_moves(meeting_world):
    """One tabled and decided before this release: the mark alone does not reopen it."""
    w = meeting_world
    m, c = live._running(w)
    item = live._item(m, w["board"][0])
    live._vote_through(m, c, item)
    LiveItemWork.objects.update_or_create(
        meeting=m, item=item, defaults={"outcome": LiveOutcome.TABLED}
    )
    item.refresh_from_db()
    before = item.state
    assert live_chair.move_tabled(m, actor=w["board"][0]) == 0
    item.refresh_from_db()
    assert (item.meeting_id, item.state) == (m.pk, before)


def test_the_board_vote_never_opens_without_its_owner_vote_note(meeting_world, monkeypatch):
    w = meeting_world
    m, c = live._running(w)
    live._owner_rules()
    item = live._item(m, w["board"][0], title="Repaint the entrance sign")
    live._post(c[0], m, "item", item=item.pk)

    def broken(*args, **kwargs):
        raise RuntimeError("lost the database")

    monkeypatch.setattr(live_chair, "_work_locked", broken)
    monkeypatch.setattr(live_meeting, "require_fresh_unless_live", lambda *a, **k: "")
    with pytest.raises(RuntimeError), transaction.atomic():
        live_chair.ask_owner_vote(m, actor=w["board"][0])
    assert live_meeting.open_decision(m) is None
    item.refresh_from_db()
    assert item.state != AgendaState.VOTING


# --- Minutes -------------------------------------------------------------------------------


def _sent_for_approval(w):
    m, c = live._running(w)
    live._post(c[0], m, "end_review")
    minutes = LiveMinutes.objects.get(meeting=m)
    live_minutes.send_for_approval(m, mode="now", actor=w["board"][0])
    minutes.refresh_from_db()
    return m, c, minutes


def test_an_email_that_failed_is_sent_again_and_only_that_one(
    meeting_world, monkeypatch, django_capture_on_commit_callbacks
):
    from django.core.mail import EmailMessage
    from django.urls import reverse

    from comms import after_commit, bounces

    w = meeting_world
    for owner in (w["owner"], w["owner2"]):
        community.update_my_profile(user=owner, electronic_notice_consent=True)
    m, c, minutes = _sent_for_approval(w)
    review = reverse("live_minutes", args=[m.pk])
    down = {w["owner"].email}
    real = EmailMessage.send

    def send(self, fail_silently=False):
        if "Minutes of the" in self.subject and set(self.to) & down:
            if fail_silently:
                return 0
            raise OSError("mail server away")
        return real(self, fail_silently=fail_silently)

    monkeypatch.setattr(EmailMessage, "send", send)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        for client in c[1:]:
            client.post(review, {"action": "approve", "sha": minutes.sha256})
    record = AfterCommitSend.objects.get(kind=AfterCommitSend.MINUTES, target_id=minutes.pk)
    assert list(record.attempts.values_list("done", flat=True)) == [False]

    def told():
        return sorted(e.to[0] for e in mail.outbox if "Minutes of the" in e.subject)

    first = told()
    assert w["owner2"].email in first and w["owner"].email not in first
    # The next try: only the one that is missing.
    down.clear()
    # The mail service's records of those that went (comms.delivery): inside a test's
    # transaction the attempt takes its own back.
    from comms.models import OutgoingEmail

    with system_access("t"):
        for number, address in enumerate(first):
            OutgoingEmail.objects.create(
                ref=f"t-{number}",
                provider="smtp",
                about=f"live_minutes:{minutes.pk}",
                address_hash=bounces.address_hash(address),
                sent_at=timezone.now(),
            )
    assert after_commit.run(record.pk)
    assert told() == sorted([*first, w["owner"].email])


def test_minutes_wait_for_someone_who_may_send_the_paper_copies(meeting_world, monkeypatch):
    """The member who published has left the board before the letters were made."""
    from comms.models import Mailing

    w = meeting_world
    owner = make_member(lots=[LotFactory()])
    m, c, minutes = _sent_for_approval(w)
    for client in c[1:]:
        client.post(_minutes_url(m), {"action": "approve", "sha": minutes.sha256})
    send = AfterCommitSend.objects.get(kind=AfterCommitSend.MINUTES, target_id=minutes.pk)
    before = Mailing.objects.unscoped("t").count()
    monkeypatch.setattr(live_minutes, "can", lambda user, action: False)
    with pytest.raises(live_minutes.MinutesError, match="paper copies wait"):
        live_minutes.deliver_minutes(send)
    minutes.refresh_from_db()
    assert minutes.delivered_at is None and Mailing.objects.unscoped("t").count() == before
    monkeypatch.undo()
    live_minutes.deliver_minutes(send)
    minutes.refresh_from_db()
    assert minutes.delivered_at and Mailing.objects.unscoped("t").count() == before + 1, owner
    live_minutes.deliver_minutes(send)
    assert Mailing.objects.unscoped("t").count() == before + 1  # once


def test_another_member_sends_the_paper_copies_when_no_approver_may(meeting_world, monkeypatch):
    """The members who approved may no longer send letters; one now serving may (#558)."""
    w = meeting_world
    make_member(lots=[LotFactory()])
    m, c, minutes = _sent_for_approval(w)
    for client in c[1:]:
        client.post(_minutes_url(m), {"action": "approve", "sha": minutes.sha256})
    send = AfterCommitSend.objects.get(kind=AfterCommitSend.MINUTES, target_id=minutes.pk)
    approvers = set(
        MinutesApproval.objects.filter(meeting=m).values_list("recorded_by_id", flat=True)
    )
    others = {u.pk for u in w["board"]} - approvers
    assert approvers and others
    real = live_minutes.can
    monkeypatch.setattr(
        live_minutes, "can", lambda user, action: user.pk not in approvers and real(user, action)
    )
    before = Mailing.objects.unscoped("t").count()
    live_minutes.deliver_minutes(send)
    made = Mailing.objects.unscoped("t").order_by("-pk")
    assert made.count() == before + 1 and made[0].created_by_id in others
    # The portal's own act, with the member in whose name (#590).
    for action in ("mailing.created", "meeting.minutes_sent_to_owners"):
        event = AuditEvent.objects.filter(action=action).latest("pk")
        assert event.actor_id is None and event.metadata["in_name_of"] == made[0].created_by_id


def test_minutes_by_email_that_failed_reach_an_owner_who_moved_to_paper(meeting_world, monkeypatch):
    """The letters were made while this owner took email and the email failed; before the next
    try the owner chose paper: one letter, and nothing again to anyone else (#558)."""
    from django.core.mail import EmailMessage

    from audit.models import AuditEvent
    from comms import bounces
    from comms.models import OutgoingEmail

    w = meeting_world
    make_member(lots=[LotFactory()])  # on paper from the start
    for owner in (w["owner"], w["owner2"]):
        community.update_my_profile(user=owner, electronic_notice_consent=True)
    _m, _c, minutes = _sent_for_approval(w)
    type(minutes).objects.filter(pk=minutes.pk).update(published_at=timezone.now())
    minutes.refresh_from_db()
    monkeypatch.setattr(live_minutes, "reverse", lambda *_a, **_k: "/documents/1/")
    real = EmailMessage.send

    def send(self, fail_silently=False):
        if w["owner"].email in self.to:
            raise OSError("mail server away")
        return real(self, fail_silently=fail_silently)

    monkeypatch.setattr(EmailMessage, "send", send)

    def events(action):
        return [e.metadata for e in AuditEvent.objects.filter(action=action).order_by("pk")]

    with pytest.raises(OSError, match="mail server away"):
        live_minutes.deliver(minutes.pk, actor=w["board"][0])
    # The record says what really went, also when one failed.
    (went,) = events("meeting.minutes_emailed")
    assert went["not_sent"] == 1 and went["emailed"] >= 1
    first = Mailing.objects.unscoped("t").latest("pk")
    with system_access("t"):
        OutgoingEmail.objects.create(  # the mail service's record of the one that went
            ref="t-1",
            provider="smtp",
            about=f"live_minutes:{minutes.pk}",
            address_hash=bounces.address_hash(w["owner2"].email),
            sent_at=timezone.now(),
        )
    for owner in (w["owner"], w["owner2"]):  # both move to paper; one has the minutes
        community.update_my_profile(user=owner, electronic_notice_consent=False)
    monkeypatch.undo()
    monkeypatch.setattr(live_minutes, "_email_minutes", lambda *_a: 0)
    assert live_minutes.deliver(minutes.pk, actor=w["board"][0])["letters"] == 1
    second = Mailing.objects.unscoped("t").latest("pk")
    assert second.pk != first.pk
    assert [g["people"] for g in second.groups] == [[w["owner"].person.pk]]
    sent, later = events("meeting.minutes_sent_to_owners")
    assert sent["to_email"] >= 2 and later["to_email"] == 0  # not said twice
    # And never twice.
    assert live_minutes.deliver(minutes.pk, actor=w["board"][0])["letters"] == 0
    assert Mailing.objects.unscoped("t").latest("pk").pk == second.pk


def _minutes_url(meeting):
    from django.urls import reverse

    return reverse("live_minutes", args=[meeting.pk])


def test_minutes_of_a_live_meeting_are_approved_only_by_its_majority(meeting_world):
    w = meeting_world
    m, _c, _minutes = _sent_for_approval(w)
    with pytest.raises(gov.GovernanceError, match="a majority publishes them"):
        gov.approve_minutes(m, actor=w["board"][1])
    assert not MinutesApproval.objects.filter(meeting=m).exists()


def test_the_meeting_page_offers_no_approval_the_service_refuses(meeting_world):
    from django.urls import reverse

    w = meeting_world
    m, c, minutes = _sent_for_approval(w)
    draft = documents.create_document(
        title="Draft minutes",
        category="minutes",
        visibility="board",
        file=pdf("minutes.pdf"),
        actor=w["board"][0],
    )
    type(m).objects.filter(pk=m.pk).update(minutes_document=draft, status="held")
    url = reverse("meeting_detail", args=[m.pk])
    assert c[1].get(url).context["approve_form"] is None
    # Only while the live minutes wait: without them the page's own approval is offered.
    type(minutes).objects.filter(pk=minutes.pk).update(published_at=timezone.now())
    assert c[1].get(url).context["approve_form"] is not None


def test_a_home_without_an_address_is_counted_and_holds_up_nobody(meeting_world, monkeypatch):
    from audit.models import AuditEvent
    from comms import papermail

    w = meeting_world
    _m, _c, minutes = _sent_for_approval(w)
    type(minutes).objects.filter(pk=minutes.pk).update(published_at=timezone.now())
    minutes.refresh_from_db()
    lot = LotFactory()
    make_member(lots=[lot])
    real = papermail.who_gets_paper()
    assert real
    nowhere = {**real[0], "address": " "}
    monkeypatch.setattr(papermail, "who_gets_paper", lambda *a, **k: [*real, nowhere])
    letters_made, left_out = live_minutes._minutes_letters(minutes, w["board"][0])
    assert (letters_made, left_out) == (len(real), 1)
    mailing_pk, count = presidents_letter._paper_mailing(
        title="Annual letter", text="Hello.", actor=w["board"][0], request=None
    )
    assert mailing_pk and count == len(real)
    monkeypatch.setattr(live_minutes, "_email_minutes", lambda *_a: 0)
    live_minutes.deliver(minutes.pk, actor=w["board"][0])
    said = AuditEvent.objects.filter(action="meeting.minutes_sent_to_owners").latest("pk").metadata
    assert said["no_address"] == 1 and "to_email" in said and "emailed" not in said


# --- Elections and votes -------------------------------------------------------------------


def test_a_session_request_from_an_old_page_is_refused_once_voting_opened(election_world):
    w = election_world
    a, b = w["owners"][:2]
    cand, _other = statute._stand(w, a, b)
    stale = type(w["e"]).objects.get(pk=w["e"].pk)
    elections.open_voting(w["e"], actor=w["board"], **window_kw())
    assert stale.state == "nominations"
    with pytest.raises(statute_rules.StatuteError, match="Voting has opened"):
        statute_rules.request_session(stale, cand, actor=a)
    assert not statute_rules.requests(w["e"])


def test_a_reviewer_who_joined_the_board_since_stops_the_vote_opening(election_world, monkeypatch):
    w = election_world
    vote = statute._amendment(w)
    statute._noticed(w["meeting"], 14)
    vote.refresh_from_db()
    statute_rules.name_reviewer(vote, person=statute._person(w["owners"][3]), actor=w["board"])
    kw = {"opens_at": timezone.now(), "closes_at": w["meeting"].starts_at, "actor": w["board"]}
    monkeypatch.setattr(
        statute_rules, "_not_independent", lambda _p: "A board member cannot be the reviewer."
    )
    with pytest.raises(gov.GovernanceError, match="make the vote again and name another"):
        gov.open_vote(vote, **kw)
    vote.refresh_from_db()
    assert vote.status == "draft"


def test_a_reviewer_who_joined_the_board_since_never_stops_a_longer_deadline(
    election_world, monkeypatch
):
    w = election_world
    vote = statute._amendment(w)
    statute._noticed(w["meeting"], 14)
    vote.refresh_from_db()
    statute_rules.name_reviewer(vote, person=statute._person(w["owners"][3]), actor=w["board"])
    monkeypatch.setattr(statute_rules, "_not_independent", lambda _p: "On the board now.")
    closes = w["meeting"].starts_at
    statute_rules.check_amendment_vote(vote, closes, opening=False)
    with pytest.raises(statute_rules.StatuteError, match="On the board now"):
        statute_rules.check_amendment_vote(vote, closes)


def test_voting_never_opens_when_the_last_candidate_withdrew_meanwhile(election_world, monkeypatch):
    w = election_world
    (cand,) = statute._stand(w, w["owners"][0])
    real, looked = elections.ballot_candidates, []

    def candidates(election):
        rows = real(election)
        if not looked:  # the first look, before the lock: then the candidate withdraws
            looked.append(rows.exists())
            elections.withdraw_candidate(cand, actor=w["owners"][0])
            return type("Rows", (), {"exists": staticmethod(lambda: True)})
        return rows

    monkeypatch.setattr(elections, "ballot_candidates", candidates)
    with pytest.raises(elections.ElectionError, match="No candidate has accepted"):
        elections.open_voting(w["e"], actor=w["board"], **window_kw())
    assert w["e"].state == "nominations"  # the object the page shows, not only the database
    w["e"].refresh_from_db()
    assert looked == [True] and w["e"].state == "nominations"


def test_a_refused_upload_leaves_no_file_behind(documents_world, monkeypatch):
    from documents import attachments

    w = documents_world
    saved = []
    real = attachments.attach

    def attach(*args, **kwargs):
        saved.append(real(*args, **kwargs))
        return saved[-1]

    def opened(_target):
        raise vote_documents.VoteDocumentError("Voting has opened.")

    monkeypatch.setattr(attachments, "attach", attach)
    monkeypatch.setattr(vote_documents, "_hold_draft", opened)
    with pytest.raises(vote_documents.VoteDocumentError, match="Voting has opened"):
        vote_documents.add_upload(
            w["vote"], upload=docs._upload("late.pdf"), title="Late", actor=w["board"]
        )
    assert saved and not saved[0].file.storage.exists(saved[0].file.name)


def test_documents_never_change_from_a_page_opened_before_voting(documents_world):
    w = documents_world
    vote = w["vote"]
    row = vote_documents.add_library(vote, document=w["budget"], actor=w["board"])
    stale = type(vote).objects.get(pk=vote.pk)
    # Opened without a frozen set yet to look at: the stored state decides.
    type(vote).objects.filter(pk=vote.pk).update(status="open")
    for step in (
        lambda: vote_documents.remove(stale, row, actor=w["board"]),
        lambda: vote_documents.add_upload(
            stale, upload=docs._upload("late.pdf"), title="Late", actor=w["board"]
        ),
    ):
        with pytest.raises(vote_documents.VoteDocumentError, match="Voting has opened"):
            step()
    assert [d.pk for d in vote_documents._working(vote)] == [row.pk]


# --- The Annual Board Letter ---------------------------------------------------------------


def _written(letter, w):
    presidents_letter.approve_facts(letter, actor=w["pres"])
    presidents_letter.draft(
        letter, tone="warm", length_words=600, notes="", use_ai=False, actor=w["pres"]
    )
    letter.refresh_from_db()
    return letter


def test_a_step_from_an_older_copy_of_the_letter_is_refused(letter_w):
    w = letter_w
    letter = _written(presidents_letter.start(2025, actor=w["pres"]), w)
    mine = PresidentsLetter.objects.unscoped("t").get(pk=letter.pk)
    theirs = PresidentsLetter.objects.unscoped("t").get(pk=letter.pk)
    presidents_letter.save_text(theirs, title="Another title", body=theirs.body, actor=w["other"])
    with pytest.raises(presidents_letter.LetterError, match="Someone else changed this letter"):
        presidents_letter.save_text(mine, title="My title", body=mine.body, actor=w["pres"])
    letter.refresh_from_db()
    assert letter.title == "Another title"
    assert letter.body == letter_draft.clean(letter.body)


def test_a_board_page_opened_before_an_edit_approves_and_signs_nothing(client, letter_w):
    from django.urls import reverse

    w = letter_w
    letter = letters._approved(w)
    seen = letter.updated_at.isoformat()
    client.force_login(w["pres"])
    page = client.get(reverse("presidents_letter_sign", args=[letter.pk]))
    assert f'name="seen" value="{seen}"' in page.content.decode()
    old = (letter.updated_at - datetime.timedelta(minutes=5)).isoformat()
    sign = client.post(reverse("presidents_letter_sign", args=[letter.pk]), {"seen": old})
    action = reverse("presidents_letter_action", args=[letter.pk, "send"])
    done = client.post(action, {"seen": old, "tone": "warm"}, follow=True)
    assert "Someone else changed this letter" in done.content.decode()
    letter.refresh_from_db()
    assert letter.state == "approved" and letter.updated_at.isoformat() == seen, sign
    client.post(reverse("presidents_letter_sign", args=[letter.pk]), {"seen": seen})
    letter.refresh_from_db()
    assert letter.state == "published"


def test_every_form_on_the_letter_carries_what_the_page_showed(client, letter_w):
    from django.urls import reverse

    w = letter_w
    shown: set[str] = set()

    def look(user):
        letter.refresh_from_db()
        client.force_login(user)
        page = client.get(reverse("presidents_letter", args=[letter.pk])).content.decode()
        root = re.escape(reverse("presidents_letter", args=[letter.pk]))
        forms = rf'<form[^>]*"{root}do/(\w+)/"[^>]*>(.*?)</form>'
        for action, form in re.findall(forms, page, re.S):
            assert f'name="seen" value="{letter.updated_at.isoformat()}"' in form, action
            shown.add(action)

    letter = presidents_letter.start(2025, actor=w["pres"])
    look(w["pres"])
    _written(letter, w)
    look(w["pres"])
    presidents_letter.choose_signer(letter, person_id=w["pres"].person.pk, actor=w["pres"])
    presidents_letter.send_for_approval(letter, actor=w["pres"])
    look(w["other"])
    assert {"facts", "save", "signer", "send", "decide"} <= shown


def test_saving_again_after_a_refused_save_never_overwrites(client, letter_w):
    from django.urls import reverse

    w = letter_w
    letter = _written(presidents_letter.start(2025, actor=w["pres"]), w)
    old = letter.updated_at.isoformat()
    theirs = PresidentsLetter.objects.unscoped("t").get(pk=letter.pk)
    presidents_letter.save_text(theirs, title="Another title", body=theirs.body, actor=w["other"])
    client.force_login(w["pres"])
    save = reverse("presidents_letter_action", args=[letter.pk, "save"])
    typed = {"title": "My title", "body": letter.body, "seen": old}
    for _ in range(2):  # the second time with what the page now carries
        html = client.post(save, typed, follow=True).content.decode()
        assert "Someone else changed this letter" in html and "My title" in html
        form = html[html.index(f'action="{save}"') :]
        typed["seen"] = re.search(r'name="seen" value="([^"]*)"', form)[1]
        assert typed["seen"] == old
        # Nothing on this page sends or approves the text that is not the one shown.
        assert f"/{letter.pk}/do/send/" not in html
        assert "Your text on this page is not saved" in html
    letter.refresh_from_db()
    assert letter.title == "Another title"


# --- The daily summary on paper ------------------------------------------------------------


def test_a_long_backlog_is_mailed_in_letters_that_fit(summary_world, monkeypatch):
    from comms import papermail

    w = summary_world
    owner = make_member(lots=[LotFactory()])
    User.objects.filter(pk=owner.pk).update(email="")
    rows = [w["record"](f"Rule number {n} on the shared areas") for n in range(5)]
    monkeypatch.setattr(papermail, "MAX_BODY", 420)
    assert resolution_summary.send_summaries()["paper"] > 1
    done = DailySummaryPaper.objects.filter(object_id__in=[r.pk for r in rows])
    assert done.count() == 5
    with system_access("t"):
        bodies = list(Mailing.objects.values_list("body", flat=True))
    assert all(len(body) <= 420 for body in bodies)
    for r in rows:
        assert sum(r.number in body for body in bodies) == 1
    assert resolution_summary.send_summaries()["paper"] == 0


def test_a_home_with_no_address_does_not_hold_up_the_others(summary_world, monkeypatch):
    w = summary_world
    no_email = make_member(lots=[LotFactory()])
    User.objects.filter(pk=no_email.pk).update(email="")
    w["record"]("Pool hours")
    real = resolution_summary._paper_groups

    def groups(emailed):
        (home,) = real(emailed)
        return [{**home, "address": ""}, home]

    monkeypatch.setattr(resolution_summary, "_paper_groups", groups)
    assert resolution_summary.send_summaries()["paper"] == 1


# --- The base operational calendar ---------------------------------------------------------


def _day(n):
    return datetime.date(2027, 4, n)


@pytest.mark.usefixtures("configured", "fixed_day")
def test_an_annual_meeting_too_soon_to_notice_moves_to_a_day_that_can_be(monkeypatch):
    today = _day(8)  # the meeting falls on April 13: five days, not the ten the Act asks for
    annual = cal._lines(opcal.plan(cal.FY, today=today))["annual"]
    assert annual.on >= today + datetime.timedelta(days=opcal.notice_days())
    assert "too soon to give owners their notice" in annual.note
    # Ten days or more before: left on its day.
    early = cal._lines(opcal.plan(cal.FY, today=_day(3)))["annual"]
    assert early.on == _day(13)


@pytest.mark.usefixtures("configured", "fixed_day")
def test_a_date_typed_for_an_annual_meeting_already_scheduled_is_refused():
    board = make_member(board=True)
    gov.create_meeting(
        title="Annual meeting",
        kind="annual",
        starts_at=timezone.make_aware(datetime.datetime(2027, 4, 20, 19)),
        location="Hall",
        actor=board,
    )
    moved = {"annual": datetime.datetime(2027, 5, 11, 19)}
    with pytest.raises(opcal.PlanError, match="already on the calendar for"):
        opcal.confirm(cal.FY, ["annual", "annual-notice"], actor=board, overrides=moved)


@pytest.mark.usefixtures("configured", "fixed_day")
def test_a_date_changed_on_a_meeting_not_added_changes_no_deadline():
    from operations.models import ComplianceItem

    board = make_member(board=True)
    moved = {"annual": datetime.datetime(2027, 5, 11, 19)}
    opcal.confirm(cal.FY, ["annual-notice"], actor=board, overrides=moved)
    notice = ComplianceItem.objects.unscoped("t").get(
        title__startswith="Send every owner the notice"
    )
    assert notice.due_on == _day(3)  # ten days before April 13, the meeting still proposed
    assert cal._lines(opcal.plan(cal.FY))["annual"].on == _day(13)


def test_a_vote_or_survey_refused_halfway_never_reads_as_open(documents_world, monkeypatch):
    """The page shown with the refusal uses the same object (#558)."""
    from governance import surveys

    w = documents_world
    today = timezone.localdate()
    survey = surveys.create_survey(
        title="Pool hours",
        opens_on=today,
        closes_on=today + datetime.timedelta(days=10),
        actor=w["board"],
    )
    surveys.add_question(survey, kind="text", prompt="Your view?", actor=w["board"])

    def broken(_target):
        raise vote_documents.VoteDocumentError("A document is gone.")

    monkeypatch.setattr(vote_documents, "freeze", broken)
    with pytest.raises(surveys.SurveyError):
        surveys.open_survey(survey, actor=w["board"])
    assert survey.status == "draft"
    with pytest.raises(gov.GovernanceError):
        gov.open_vote(w["vote"], actor=w["board"], **window_kw())
    assert w["vote"].status == "draft"


def test_minutes_emails_kept_back_are_not_logged_as_all_sent(meeting_world, monkeypatch):
    """The message hold keeps an email without an error (review SIR-4102)."""
    from django.core.mail import EmailMessage

    from audit.models import AuditEvent

    _m, _c, minutes = _sent_for_approval(meeting_world)
    monkeypatch.setattr(live_minutes, "reverse", lambda *_a, **_k: "/documents/1/")
    monkeypatch.setattr(EmailMessage, "send", lambda self: 0 if "held" in self.to[0] else 1)
    assert live_minutes._email_minutes(minutes, ["a@example.test", "held@example.test"]) == 1
    event = AuditEvent.objects.filter(action="meeting.minutes_emailed").latest("pk")
    assert event.metadata["emailed"] == 1 and event.metadata["not_sent"] == 1
    # Said also when nothing went (review SIR-4122).
    assert live_minutes._email_minutes(minutes, ["held@example.test"]) == 0
    event = AuditEvent.objects.filter(action="meeting.minutes_emailed").latest("pk")
    assert event.metadata["emailed"] == 0 and event.metadata["not_sent"] == 1
