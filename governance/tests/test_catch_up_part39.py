"""Catch-up after 0.179.7 (#597, #606). Fictional data only."""

from __future__ import annotations

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from core import my_items, policy
from core.scoping import system_access
from documents import services as documents
from governance import agenda, packet_sections, vote_record
from governance import certified_minutes as copies
from governance.models import AgendaItem, CertifiedMinutes
from governance.tests.test_catch_up_part37 import _private_own
from governance.tests.test_catch_up_part37 import seats as seats
from governance.tests.test_catch_up_part38 import _attached, _sees
from governance.tests.test_certified_minutes import (
    _answers,
    _file,
    _page,
    _published,
    _uploaded,
)
from governance.tests.test_certified_minutes import officers as officers
from governance.tests.test_live_meeting_090 import _client
from governance.tests.test_live_meeting_090 import w as w
from governance.tests.test_live_recusal_0118 import _ended_with_own
from governance.tests.test_vote_record import board as board

pytestmark = pytest.mark.django_db


def test_minutes_to_finish_ask_their_own_permission(w, monkeypatch):
    """#597 point 6: the line hid behind the permission to decide agenda items."""
    _ended_with_own(w)
    other = w["board"][2]
    real = policy.can
    monkeypatch.setattr(
        policy, "can", lambda user, what, *a, **k: what != "agenda.decide" and real(user, what)
    )
    titles = [i.title for i in my_items.items_for(other)]
    assert any(t.startswith("Check and send the minutes") for t in titles)


def test_minutes_to_approve_ask_their_own_permission_too(officers, monkeypatch):
    _published(officers)
    real = policy.can
    monkeypatch.setattr(
        policy, "can", lambda user, what, *a, **k: what != "agenda.decide" and real(user, what)
    )
    titles = [i.title for i in my_items.items_for(officers["board"][1])]
    assert any(t.startswith("Approve the minutes") for t in titles)


OWN = "A record about a board member's own matter"


def _listed(monkeypatch, paper, reader) -> str:
    """The packet's list of records past their retention period, holding this one."""
    from types import SimpleNamespace

    from documents import retention

    today = timezone.localdate()
    due = SimpleNamespace(
        document=paper,
        version=SimpleNamespace(number=1),
        held=False,
        pending=None,
        years=7,
        basis_phrase="it was made",
        kept_until=today,
    )
    monkeypatch.setattr(retention, "due", lambda today=None: [due])
    ctx = packet_sections.Context(
        meeting=None, actor=reader, audience=packet_sections.BOARD, as_of=today
    )
    return str(packet_sections._retention(None, ctx))


def test_a_packet_never_names_a_record_withheld_from_a_member(seats, monkeypatch):
    """0.179.6 review SIR-4723: every member reads the packet's retention list."""
    _item, paper = _attached(seats)
    said = _listed(monkeypatch, paper, seats[0])
    assert paper.title not in said and OWN in said
    with system_access("t"):
        AgendaItem.objects.all().update(subject_lot=None)
    assert paper.title in _listed(monkeypatch, paper, seats[0])


def test_nor_one_withheld_from_the_manager(seats, monkeypatch):
    """Second review SIR-4736: the manager reads the board packet too."""
    from community.models import Role
    from community.tests.factories import LotFactory, make_member

    home = LotFactory()
    manager = make_member(lots=[home], roles=[Role.MANAGER])
    item, paper = _attached(seats)
    with system_access("t"):
        AgendaItem.objects.filter(pk=item.pk).update(subject_lot=home)
    assert _sees(seats[2], paper) and not _sees(manager, paper)
    said = _listed(monkeypatch, paper, seats[0])
    assert paper.title not in said and OWN in said


def test_the_vote_record_of_ones_own_private_matter_closes_at_once(seats):
    """#606 point 2: not only the night after."""
    item, _decision = _private_own(seats)
    with system_access("t"):
        AgendaItem.objects.filter(pk=item.pk).update(subject_lot=None)
    _client(seats[0]).post(reverse("agenda_vote_record", args=[item.pk]))
    record = vote_record.record_for(agenda.latest_decision(item).result)
    assert _sees(seats[2], record.document)
    with system_access("t"):
        AgendaItem.objects.filter(pk=item.pk).update(subject_lot=seats[2].test_lot)
    assert not _sees(seats[2], record.document) and _sees(seats[0], record.document)


def test_what_was_withheld_opens_for_the_sole_board_member(seats, monkeypatch):
    from core import sole_board
    from governance import packets
    from governance.minutes_withheld import withheld_document_ids
    from governance.models import MeetingPacket
    from governance.models_live import MinutesWithheld
    from governance.tests.test_live_meeting_090 import _meeting

    item, paper = _attached(seats)
    with system_access("t"):
        MinutesWithheld.objects.create(document=paper, member=seats[2])
    assert withheld_document_ids(seats[2]).exists()
    recused = MeetingPacket.objects.filter(variant="recused", member=seats[2])
    with system_access("t"):
        AgendaItem.objects.filter(pk=item.pk).update(meeting=_meeting(seats[0]))
        item.refresh_from_db()
        full = packets.build_packet(item.meeting, variant="board", actor=seats[0])
    assert recused.exists() and not _sees(seats[2], full.document)
    monkeypatch.setattr(sole_board, "applies", lambda user, **k: user == seats[2])
    assert not withheld_document_ids(seats[2]).exists()
    assert _sees(seats[2], full.document)  # the whole packet too


def test_the_earlier_certified_copy_stays_until_the_corrected_one_is_scanned(officers, monkeypatch):
    """#606 point 5: the bank's copy was gone while the scan ran."""
    m = _uploaded(officers)
    secretary = _client(officers["board"][1])
    secretary.post(_page(m), _answers(officers, m))
    secretary.post(
        _page(m),
        _answers(
            officers, m, absent=[officers["board"][2]], replaces=CertifiedMinutes.objects.get().pk
        ),
    )
    new, old = CertifiedMinutes.objects.order_by("-pk")
    assert copies.standing_file(new.approval) == new
    downloadable = documents.downloadable
    monkeypatch.setattr(
        documents, "downloadable", lambda v: v.pk != new.version_id and downloadable(v)
    )
    page = secretary.get(_page(m)).content.decode()
    assert 'data-testid="certified-not-ready"' in page and old.ref in page
    assert 'data-testid="certified-earlier"' in page
    assert _file(secretary, m) == old.version.file.open("rb").read()
    # Never an older one in place of a copy that was disposed of.
    monkeypatch.setattr(documents, "disposed", lambda v: v.pk == new.version_id)
    assert copies.standing_file(new.approval) is None


def test_the_consent_email_asks_only_for_a_sign_in(
    board, mailoutbox, django_capture_on_commit_callbacks
):
    """#606 point 10: signing needs no fresh check since D168."""
    with django_capture_on_commit_callbacks(execute=True):
        agenda.send(
            agenda.add_item(
                title="Fictional signs", kind="policy", needs_decision=True, actor=board[0]
            ),
            path="consent",
            actor=board[0],
        )
    said = [m.body for m in mailoutbox if "Fictional signs" in m.body]
    assert said and all("sign in, then choose there" in b for b in said)
    assert not any("authenticator app" in b for b in said)


def test_a_coming_meetings_packet_is_made_again_once_a_paper_is_withheld(seats, monkeypatch):
    """#615 point 2: the paper is of another meeting's item, so nothing in this one changed."""
    from governance import packets, tasks
    from governance.models import MeetingPacket
    from governance.tests.test_live_meeting_090 import _meeting

    item, paper = _attached(seats)
    with system_access("t"):
        AgendaItem.objects.filter(pk=item.pk).update(subject_lot=None)
        coming, past = (_meeting(seats[0], ago=minutes) for minutes in (-3 * 24 * 60, 3 * 24 * 60))
        for m in (coming, past):
            packets.build_packet(m, variant="board", attachment_ids=[paper.pk], actor=seats[0])
        assert packets.rebuild_coming() == 0
        AgendaItem.objects.filter(pk=item.pk).update(subject_lot=seats[2].test_lot)
        # Its builder has left since: another board member's name is on the new one.
        real = policy.can
        monkeypatch.setattr(
            policy,
            "can",
            lambda user, what, *a, **k: (
                (user, what) != (seats[0], "meeting.packet_build") and real(user, what, *a, **k)
            ),
        )
        tasks.withhold_vote_records.func(0)
        copies = MeetingPacket.objects.filter(variant="recused", member=seats[2])
        assert [c.meeting_id for c in copies] == [coming.pk]
        assert paper.pk not in set(copies.get().items.values_list("document_id", flat=True))
        newest = MeetingPacket.objects.filter(meeting=coming, variant="board").first()
        assert newest.built_by in seats[1:]
        said = AuditEvent.objects.get(action="meeting.packet_rebuilt", actor=None)
        assert said.metadata == {"in_the_name_of": newest.built_by_id}


def _coming_with_their_matter(seats, *, listed):
    from governance.tests.test_live_meeting_090 import _meeting

    item, _paper = _attached(seats)
    coming = _meeting(seats[0], ago=-3 * 24 * 60)
    if listed:
        AgendaItem.objects.filter(pk=item.pk).update(meeting=coming)
    return item, coming


def test_no_packet_is_made_again_for_a_sole_board_member_until_somebody_joins(seats, monkeypatch):
    """0.183.1 review BUG-001: they read all, so nothing is made again for them alone."""
    from core import sole_board
    from governance import packets
    from governance.models import MeetingPacket

    with system_access("t"):
        item, coming = _coming_with_their_matter(seats, listed=False)
        packets.build_packet(coming, variant="board", actor=seats[0])
        AgendaItem.objects.filter(pk=item.pk).update(meeting=coming)
        theirs = MeetingPacket.objects.filter(variant="recused", member=seats[2])
        with monkeypatch.context() as alone:
            alone.setattr(sole_board, "applies", lambda user, **k: user == seats[2])
            assert packets.rebuild_coming() == 0 and not theirs.exists()
        assert packets.rebuild_coming() == 1 and theirs.exists()


def test_what_is_built_for_a_sole_board_member_still_records_their_own_matter(seats, monkeypatch):
    """CodeRabbit on 0.183.1: a second member ends the exception (D177), and the packet and the
    minutes made before are closed to them only by what was recorded then."""
    from core import conflicts, sole_board
    from governance import packet_sections, packets
    from governance.models import MeetingPacket

    with system_access("t"):
        item, coming = _coming_with_their_matter(seats, listed=True)
        monkeypatch.setattr(sole_board, "applies", lambda user, **k: user == seats[2])
        # Alone, and just checked: they may act on it, and it is still their own matter.
        monkeypatch.setattr(conflicts, "own_matter", lambda *a, **k: False)
        assert item.pk in packet_sections.recused_members(coming)[seats[2]]  # the minutes ask this
        packets.build_packet(coming, variant="board", actor=seats[0])
        assert MeetingPacket.objects.filter(variant="recused", member=seats[2]).exists()
