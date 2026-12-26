"""Catch-up 0.179.5 (#568, #571, #574, #576): nobody reads a private item of their own
matter, corrections stay their authors', and a certified copy says whether it is ready.
Fictional data only."""

from __future__ import annotations

import pytest
from django.urls import reverse

from core.scoping import system_access
from documents.models import Document
from governance import (
    agenda,
    agenda_sources,
    live_meeting,
    live_minutes,
    vote_record,
    vote_types,
)
from governance import certified_minutes as copies
from governance.models import AgendaItem, LiveMinutes
from governance.tests.test_certified_minutes import _answers, _approve_all, _page, _published
from governance.tests.test_certified_minutes import officers as officers
from governance.tests.test_live_meeting_090 import _arc_world, _client, _item, _post, _running
from governance.tests.test_live_meeting_090 import w as w
from governance.tests.test_live_recusal_0118 import _whole_executive
from governance.tests.test_vote_record import _consent, _rules_before_0870  # noqa: F401
from governance.tests.test_vote_record import board as board

pytestmark = pytest.mark.django_db

PRIVATE_WORDS = "Fictional words about a collection case."


def _private_own(board):
    """A private decision that became the third member's own matter."""
    item, decision = _consent(board, private=True, title="Fictional collections matter")
    with system_access("t"):
        AgendaItem.objects.filter(pk=item.pk).update(
            description=PRIVATE_WORDS, subject_lot=board[2].test_lot
        )
    item.refresh_from_db()
    return item, decision


@pytest.fixture
def seats(board):
    from community.models import Ownership

    with system_access("t"):
        for user in board:
            user.test_lot = Ownership.objects.active().get(person__user=user).lot
    return board


def test_a_private_item_of_ones_own_matter_is_withheld_on_its_page(seats, monkeypatch):
    item, _decision = _private_own(seats)
    url = reverse("agenda_item", args=[item.pk])
    other = _client(seats[0]).get(url).content.decode()
    assert PRIVATE_WORDS in other and "own-withheld" not in other
    own = _client(seats[2])
    page = own.get(url)
    text = page.content.decode()
    assert page.status_code == 200 and "own-withheld" in text and item.title in text
    assert PRIVATE_WORDS not in text and "Vote record" not in text
    assert own.post(url, {"action": "comment", "body": "x"}).status_code == 403
    # Nor how it stands, there or on the Board agenda.
    lists = reverse("board_agenda")
    with system_access("t"):
        AgendaItem.objects.filter(pk=item.pk).update(
            state="sent", outcome_note="Fictional: not adopted"
        )
    counted = []
    monkeypatch.setattr(
        agenda, "open_consent_counts", lambda items: counted.append([i.pk for i in items]) or {}
    )
    assert "Fictional: not adopted" in _client(seats[0]).get(lists).content.decode()
    for shown in (own.get(url), own.get(lists), own.get(lists + "?show=done")):
        said = shown.content.decode()
        assert "Fictional: not adopted" not in said
    assert item.pk in counted[0] and item.pk not in counted[1]
    assert own.get(lists).content.decode().count('data-testid="own-stage"') == 1


def test_how_it_stands_is_withheld_on_the_meeting_and_in_the_archive(w):
    m, c, _b = _whole_executive(w)
    with system_access("t"):
        AgendaItem.objects.filter(meeting=m, private=True).update(
            subject_lot=w["lots"][1], motion_text="Fictional wording", state="adopted"
        )
        item = AgendaItem.objects.filter(meeting=m, private=True).first()
    page, archive = reverse("meeting_detail", args=[m.pk]), reverse("meetings_archive")
    own, other = (c[n].get(page).content.decode() for n in (1, 2))
    assert 'data-testid="own-stage"' in own and 'data-testid="own-stage"' not in other
    title = {"q": item.title}
    assert "Withheld: your own matter" in c[1].get(archive, title).content.decode()
    assert "Withheld: your own matter" not in c[2].get(archive, title).content.decode()
    hits = [c[n].get(archive, {"q": "Fictional wording"}).content.decode() for n in (1, 2)]
    assert ["board-hits" in h for h in hits] == [False, True]


def test_its_vote_record_is_withheld_everywhere(seats):
    from documents import esign

    item, _decision = _private_own(seats)
    url = reverse("agenda_vote_record", args=[item.pk])
    assert _client(seats[2]).post(url).status_code == 404
    response = _client(seats[0]).post(url)
    data = b"".join(response.streaming_content)
    record = vote_record.record_for(agenda.latest_decision(item).result)
    assert Document.objects.for_user(seats[0]).filter(pk=record.document_id).exists()
    assert not Document.objects.for_user(seats[2]).filter(pk=record.document_id).exists()
    assert esign.verify_copy(data, actor=seats[0]).record == record
    assert esign.verify_copy(data, actor=seats[2]).record is None


def test_a_record_made_before_leaves_the_library_the_next_night(seats):
    item, _decision = _consent(seats, private=True, title="Fictional collections matter")
    _client(seats[0]).post(reverse("agenda_vote_record", args=[item.pk]))
    record = vote_record.record_for(agenda.latest_decision(item).result)
    assert Document.objects.for_user(seats[2]).filter(pk=record.document_id).exists()
    with system_access("t"):
        AgendaItem.objects.filter(pk=item.pk).update(subject_lot=seats[2].test_lot)
    vote_record.withhold_private()
    vote_record.withhold_private()  # once each
    assert not Document.objects.for_user(seats[2]).filter(pk=record.document_id).exists()
    assert Document.objects.for_user(seats[0]).filter(pk=record.document_id).exists()


def test_the_closing_email_of_ones_own_private_matter_stays_away(seats, monkeypatch):
    item, decision = _private_own(seats)
    told = []
    monkeypatch.setattr(agenda, "_board_mail", lambda to, item, **mail: told.extend(to))
    agenda._tell_closed(decision, item, decision.result.outcome, "votes", None, "")
    assert seats[2].email not in told and seats[0].email in told
    # Nor word of its offline discussion.
    told.clear()
    for what in ("offline", "comment", "reply"):
        agenda._tell_board(item, seats[0], what)
    assert seats[1].email in told and not {seats[0].email, seats[2].email} & set(told)


def test_each_correction_is_read_back_by_its_own_author(w, monkeypatch):
    """#576 SIR-554: also once another member has added one."""
    from governance.models_live import LiveMeeting
    from governance.tests.test_live_meeting_090 import _post

    m, c, b = _whole_executive(w)
    LiveMeeting.objects.filter(meeting=m).update(chair=b[1])
    _post(c[1], m, "end_review")
    monkeypatch.setattr(live_minutes, "_nobody_free", lambda meeting: True)
    AgendaItem.objects.unscoped("t").filter(meeting=m).update(subject_lot=w["lots"][1])
    live_minutes.edit(m, text="The vote was two to one.", private=None, actor=b[1])
    AgendaItem.objects.unscoped("t").filter(meeting=m).update(subject_lot=w["lots"][2])
    LiveMeeting.objects.filter(meeting=m).update(chair=b[2])
    live_minutes.edit(m, text="It was three to none.", private=None, actor=b[2])
    row = LiveMinutes.objects.get(meeting=m)
    assert row.correction_by == [b[1].pk, b[2].pk]
    two = live_minutes.text_for(m, b[2], row.text)
    assert "three to none" in two and "two to one" not in two
    AgendaItem.objects.unscoped("t").filter(meeting=m).update(subject_lot=w["lots"][1])
    one = live_minutes.text_for(m, b[1], row.text)
    assert "two to one" in one and "three to none" not in one


def test_a_certified_copy_still_being_checked_is_not_called_ready(officers, monkeypatch):
    m, clients = _published(officers)
    _approve_all(m, clients)
    monkeypatch.setattr(copies, "ready", lambda copy: False)
    page = clients[1].post(_page(m), _answers(officers, m), follow=True).content.decode()
    assert "is ready" not in page
    assert 'data-testid="certified-download"' not in page
    assert 'data-testid="certified-not-ready"' in page


def test_a_corrected_copy_disposed_of_since_is_not_called_unready(officers, monkeypatch):
    from documents import services as documents
    from governance.models import CertifiedMinutes

    m, clients = _published(officers)
    _approve_all(m, clients)
    clients[1].post(_page(m), _answers(officers, m))
    copy = CertifiedMinutes.objects.get()
    same = {f.attname: getattr(copy, f.attname) for f in copy._meta.concrete_fields}
    CertifiedMinutes.objects.create(
        **{**same, "id": None, "ref": "M-LATERCOPY2", "sha256": "f" * 64}
    )
    monkeypatch.setattr(copies, "ready", lambda c: False)
    assert "is not ready yet" in copies.status_words(copy)
    monkeypatch.setattr(documents, "disposed", lambda version: True)
    said = copies.status_words(copy)
    assert "Replaced since by a corrected copy" in said and "not ready" not in said


def test_a_certified_copy_stays_in_a_board_only_folder(officers):
    from documents import services as documents
    from documents.models import Folder, Visibility
    from governance.models import CertifiedMinutes

    m, clients = _published(officers)
    _approve_all(m, clients)
    clients[1].post(_page(m), _answers(officers, m))
    copy = CertifiedMinutes.objects.get()
    everyone = Folder.objects.create(name="Newsletters (demo)", visibility=Visibility.OWNERS)
    with pytest.raises(documents.DocumentError):
        documents.move_document(copy.document, folder=everyone, actor=officers["board"][0])
    copy.document.refresh_from_db()
    assert copy.document.visibility == Visibility.BOARD


def test_a_request_no_longer_waiting_offers_no_outcome():
    from arc import services as arc
    from arc.models import ArcRequest
    from arc.tests.test_two_votes_send_back import in_review, near_deadline
    from community.models import RoleAssignment

    aw = _arc_world()
    with system_access("t"):
        for who in (aw["r2"], aw["r3"], aw["neighbor_reviewer"]):
            RoleAssignment.objects.filter(person__user=who).delete()
    req = near_deadline(in_review(aw))
    arc.refer_if_short(req, arc.VoteStage.REVIEW)
    source = agenda_sources.SOURCES["arc_referral"]
    req = source.get(req.pk)
    assert source.outcomes(req) and source.blocked(req) == ""
    ArcRequest.objects.unscoped("t").filter(pk=req.pk).update(referred_stage="")
    req = source.get(req.pk)
    assert source.outcomes(req) == [] and "no longer waits" in source.blocked(req)


UNDER = "Approve the pool capital improvement under the Declaration limit"


@pytest.mark.parametrize(
    "said",
    [
        ", that never goes over the annual cap",
        ", no part of it over the annual cap",
        ", none of the work is over the annual cap",
        " (projects over the limit need an owner vote)",
        ", and not over the spending limit or above the annual cap",
    ],
)
def test_other_ways_to_say_not_over_the_limit(said):
    assert vote_types.wording_refusal("general", UNDER + said) == ""


@pytest.mark.parametrize(
    "said",
    [
        "Pool capital improvement (this project is over the limit)",
        "Pool capital improvement (projects over the limit need an owner vote)",
        UNDER + " (projects over the limit need an owner vote; this one is over the limit)",
        UNDER + " (projects over the limit need an owner vote, as the pool does)",
        UNDER + ", part of it goes over the annual cap",
        UNDER + " (projects over the limit need an owner vote), but over the annual cap",
        "Pool capital improvement: each phase is within the annual cap and no phase is over the "
        "annual cap, but the total is over the spending limit",
    ],
)
def test_what_goes_over_a_limit_keeps_its_own_type(said):
    assert vote_types.wording_refusal("general", said)


def test_a_long_bracket_that_never_closes_is_read_at_once():
    """0.179.5 review BUG-001: each "vote" doubled the time, and an owner's topic can hold 200
    characters of them."""
    import time

    start = time.monotonic()
    for word in ("vote ", "voted ", "owners' ", "the ", "to the "):
        said = "Capital improvement (projects over the limit need an " + word * 400 + "x"
        assert vote_types.named_types(said, said)
    assert vote_types.named_types("Capital improvement " + "no phase is over the cap " * 80)
    assert time.monotonic() - start < 5


def _disputed(w, private=True):
    """b[2] disputes the phone vote recorded for them on an item about b[1]'s own home."""
    from governance.models import BoardVote, PhoneVoteAnswer

    b = w["board"]
    m, c = _running(w, present=2)
    item = _item(m, b[0], title="Fictional collections matter", private=private, lot=w["lots"][1])
    if private:
        _post(c[0], m, "phase", executive="1")
    _post(c[0], m, "phone_present", person=b[2].person.pk)
    _post(c[0], m, "item", item=item.pk)
    _post(c[0], m, "open_vote")
    decision = live_meeting.open_decision(m)
    _post(c[0], m, "cast", choice="approve", decision=decision.pk)
    _post(c[0], m, "phone_vote", person=b[2].person.pk, choice="approve", decision=decision.pk)
    _post(c[0], m, "close_vote")
    vote = BoardVote.objects.unscoped("test").get(decision=decision, person=b[2].person)
    c[2].post(
        reverse("phone_votes"),
        {"action": "dispute", "vote": vote.pk, "note": "Fictional: I said no."},
    )
    return c, PhoneVoteAnswer.objects.unscoped("test").get(vote=vote)


def test_a_disputed_vote_on_ones_own_private_matter_is_settled_by_another(w, monkeypatch):
    """0.179.5 review SEC-001: the page showed the member how a colleague voted on it."""
    from audit.models import AuditEvent
    from core import my_items

    c, answer = _disputed(w)
    b, url = w["board"], reverse("phone_votes")
    settle = {"action": "resolve", "answer": answer.pk, "outcome": "revote", "note": ""}
    assert "Fictional: I said no." in c[0].get(url).content.decode()
    assert "Fictional: I said no." not in c[1].get(url).content.decode()
    assert [len(live_meeting.disputes_waiting(b[n])) for n in (0, 1)] == [1, 0]
    waits = [any("disputed" in str(vars(i)) for i in my_items.items_for(b[n])) for n in (0, 1)]
    assert waits == [True, False]
    c[1].post(url, settle)
    assert live_meeting.open_disputes().exists()
    assert AuditEvent.objects.filter(actor=b[1], metadata__action="live_settle_dispute").exists()
    # With nobody else to settle it, it can't hold the minutes for good.
    with monkeypatch.context() as alone:
        alone.setattr(live_meeting, "_others_can_settle", lambda answer: False)
        assert len(live_meeting.disputes_waiting(b[1])) == 1
    c[0].post(url, settle)
    assert not live_meeting.open_disputes().exists()


def test_the_activity_log_keeps_the_votes_on_ones_own_private_matter(w):
    """0.179.5 review SEC-002: who voted how, on the page and in the spreadsheet."""
    from audit.views import RECUSED_WORDS

    c, _answer = _disputed(w)
    url = reverse("activity_log")

    def rows(n, name):
        page = c[n].get(url, {"days": "all"}).content.decode()
        return [r for r in page.split('data-testid="activity-row"')[1:] if name in r]

    for name in ("meeting.vote_cast", "meeting.vote_closed", "meeting.phone_vote_disputed"):
        assert rows(0, name) and not any(RECUSED_WORDS in r for r in rows(0, name)), name
        assert rows(1, name) and all(RECUSED_WORDS in r for r in rows(1, name)), name
    # The rest of the meeting stays readable to them.
    assert not any(RECUSED_WORDS in r for r in rows(1, "meeting.live_started"))


def test_a_source_records_item_is_withheld_in_the_activity_log_too(seats, monkeypatch):
    """An item made from a record (a collection case) has no home of its own to ask about."""
    from audit.views import RECUSED_WORDS

    item, _decision = _private_own(seats)
    with system_access("t"):
        AgendaItem.objects.filter(pk=item.pk).update(subject_lot=None)
    monkeypatch.setattr(agenda, "is_own_item", lambda user, i: user.pk == seats[2].pk)
    url = reverse("activity_log")
    for n, hidden in ((0, False), (2, True)):
        page = _client(seats[n]).get(url).content.decode()
        rows = [r for r in page.split('data-testid="activity-row"')[1:] if "agenda." in r]
        assert rows and any(RECUSED_WORDS in r for r in rows) is hidden


def test_a_dispute_on_ones_own_open_matter_never_holds_the_minutes_for_good(w):
    """Second look SIR-651: the member was offered it, refused it, and counted as the other one."""
    c, answer = _disputed(w, private=False)
    b, url = w["board"], reverse("phone_votes")
    settle = {"action": "resolve", "answer": answer.pk, "outcome": "revote", "note": ""}
    assert [len(live_meeting.disputes_waiting(b[n])) for n in (0, 1)] == [1, 0]
    c[1].post(url, settle)
    assert live_meeting.open_disputes().exists()
    type(b[0]).objects.filter(pk=b[0].pk).update(is_active=False)
    left = live_meeting.open_disputes().get()
    others = [p for p in agenda.serving_people() if p.pk not in (b[1].person.pk, b[2].person.pk)]
    assert live_meeting._others_can_settle(left) is any(p.user.is_active for p in others)
    type(b[0]).objects.exclude(pk__in=[b[1].pk, b[2].pk]).update(is_active=False)
    assert len(live_meeting.disputes_waiting(b[1])) == 1
    c[1].post(url, settle)
    assert not live_meeting.open_disputes().exists()
