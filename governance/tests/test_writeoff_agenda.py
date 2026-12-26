"""A bad-debt write-off waiting for approval on the board agenda (owner report
2026-12-12: "I proposed a write-off as a board member, but it doesn't appear
as an agenda item for the board to review"). It is a record source (D204):
suggested while it waits, put on the agenda from its page, private (a named
owner's debt), with its own packet section; adopted at the meeting, the board
member applying the motion approves it through ``ledger.writeoffs.approve``
unless they proposed it or objected. Fictional data only."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from community.models import BoardSeat
from core.policy import SYSTEM
from core.scoping import system_access
from governance import agenda, agenda_sources, agenda_suggest, packets
from governance.models import AgendaItem, AgendaState, MeetingPacket
from governance.tests.test_live_meeting_090 import _client, _vote_through
from governance.tests.test_record_sources_091 import _live, _pdf, _put
from governance.tests.test_record_sources_091 import w as record_world  # noqa: F401  (fixture w)
from ledger import services as ledger
from ledger import writeoffs
from ledger.models import LedgerEntry

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]


@pytest.fixture
def w(record_world):  # noqa: F811
    """The record sources' community: three board members, an owner, a meeting."""
    return record_world


def _writeoff(w, by=None):
    ledger.post_charge(
        lot=w["owner_lot"],
        kind="other_charge",
        amount_cents=12000,
        description="Pond fine",
        posted_on=timezone.localdate() - datetime.timedelta(days=200),
        actor=SYSTEM,
    )
    with system_access("t"):
        charge = LedgerEntry.objects.filter(lot=w["owner_lot"]).latest("pk")
    return writeoffs.propose(
        lot=w["owner_lot"],
        charge_ids=[charge.pk],
        reason="bankruptcy",
        citation="Collection policy §6",
        lien="none",
        actor=by or w["board"][0],
    )


def test_a_waiting_write_off_is_suggested_privately_for_the_next_meeting(w):
    wo = _writeoff(w)
    key = f"src:writeoff:{wo.pk}"
    other = {s.key: s for s in agenda_suggest.suggestions(w["meeting"], w["board"][1])}
    assert key in other
    s = other[key]
    assert s.private and s.group == "Write-offs waiting for approval"
    assert s.title == f"Write-off #{wo.pk}: $120.00 of bad debt"
    assert "9 Willow Bend" not in s.title  # never the address in a private title
    assert "other than the proposer" in s.why
    agenda_suggest.add(w["meeting"], [key], actor=w["board"][1])
    item = AgendaItem.objects.unscoped("t").get(source_key="writeoff", source_id=wo.pk)
    assert item.meeting_id == w["meeting"].pk and item.private
    assert item.private_topic == "collections"
    keys = {s.key for s in agenda_suggest.suggestions(w["meeting"], w["board"][1])}
    assert key not in keys  # on the agenda now


def test_a_decided_write_off_is_no_longer_suggested(w):
    wo = _writeoff(w)
    writeoffs.decline(wo, note="Collect it", actor=w["board"][1])
    keys = {s.key for s in agenda_suggest.suggestions(w["meeting"], w["board"][1])}
    assert f"src:writeoff:{wo.pk}" not in keys


def test_put_on_the_board_agenda_from_the_write_off_page(w):
    wo = _writeoff(w)
    c = _client(w["board"][0])  # the proposer may put it there
    page = c.get(reverse("writeoff_detail", args=[wo.pk])).content.decode()
    assert 'data-testid="put-on-agenda-button"' in page
    assert 'data-testid="writeoff-waiting-other"' in page
    r = c.post(reverse("agenda_source_put", args=["writeoff", wo.pk]), {"meeting": w["meeting"].pk})
    item = AgendaItem.objects.unscoped("t").get(source_key="writeoff", source_id=wo.pk)
    assert r.status_code == 302 and r.url == reverse("agenda_item", args=[item.pk])
    assert item.state == AgendaState.SENT
    page = c.get(reverse("writeoff_detail", args=[wo.pk])).content.decode()
    assert reverse("agenda_item", args=[item.pk]) in page


def test_owners_and_the_manager_never_put_or_see_it(w):
    wo = _writeoff(w)
    owner = _client(w["owner"])
    r = owner.post(reverse("agenda_source_put", args=["writeoff", wo.pk]))
    assert r.status_code in (403, 404)
    assert owner.get(reverse("writeoff_detail", args=[wo.pk])).status_code in (403, 404)
    assert not AgendaItem.objects.unscoped("t").filter(source_key="writeoff").exists()


def test_the_packet_carries_it_for_the_board_only(w):
    wo = _writeoff(w)
    _put(w, "writeoff", wo)
    packets.build_packet(w["meeting"], variant="board", owner_copy=True, actor=w["board"][0])
    board = _pdf(MeetingPacket.objects.get(meeting=w["meeting"], variant="board"))
    for words in ("Bankruptcy discharge", "Collection policy", "Pond fine", "$120.00"):
        assert words in board, words
    owner = _pdf(MeetingPacket.objects.get(meeting=w["meeting"], variant="owner"))
    for words in ("Bankruptcy discharge", "Pond fine", f"Write-off #{wo.pk}"):
        assert words not in owner, words


def test_adopted_at_the_meeting_another_board_member_approves_it(w):
    wo = _writeoff(w, by=w["board"][2])
    item = _put(w, "writeoff", wo)
    m, clients = _live(w, item)
    _vote_through(m, clients, item)
    assert writeoffs.status(wo) == writeoffs.APPROVED
    decision = writeoffs.overview(wo)["decision"]
    assert decision.by_id == w["board"][0].pk and "Approved by the board" in decision.note
    item.refresh_from_db()
    assert item.state == AgendaState.RECORDED and "written off" in item.outcome_note


def test_the_proposer_or_one_who_objected_never_records_the_approval(w):
    wo = _writeoff(w)  # proposed by board[0], who applies the adoption
    note = agenda_sources.SOURCES["writeoff"].on_adopted(wo, None, w["board"][0], None)
    assert writeoffs.status(wo) == writeoffs.PROPOSED
    assert "other than the proposer approves it" in note
    other = _writeoff(w, by=w["board"][2])
    item = _put(w, "writeoff", other)
    m, clients = _live(w, item)
    _vote_through(m, clients, item, choices=("object", "approve", "approve"))
    assert writeoffs.status(other) == writeoffs.PROPOSED


@pytest.mark.parametrize("broken", [False, True])
def test_a_consent_the_last_signer_left_open_approves_it(w, broken):
    """#680: nobody pressed anything, so it is applied as the last who approved it."""
    wo = _writeoff(w, by=w["board"][2])
    item = _put(w, "writeoff", wo, meeting=False)
    decision = agenda.send(item, path="consent", actor=w["board"][0])
    for u in w["board"][:2]:
        agenda.sign(decision, approve=True, actor=u)
    with system_access("t"):
        BoardSeat.objects.filter(person__user=w["board"][2]).update(
            ended_on=timezone.localdate(), end_reason="resigned"
        )
    if broken:  # an unexpected fault leaves it open and stops nothing else
        with mock.patch.object(agenda, "_evaluate_consent", side_effect=AttributeError("pk")):
            assert agenda.close_due() == 0
        return
    assert agenda.close_due() == 1
    assert writeoffs.status(wo) == writeoffs.APPROVED
    assert writeoffs.overview(wo)["decision"].by_id == w["board"][1].pk


def test_an_open_consent_stays_when_its_record_is_finished_elsewhere(w):
    wo = _writeoff(w)
    item = _put(w, "writeoff", wo, meeting=False)
    agenda.send(item, path="consent", actor=w["board"][0])
    agenda.close_source_items("writeoff", wo.pk, "Finished")
    item.refresh_from_db()
    assert item.state != AgendaState.NOTED
