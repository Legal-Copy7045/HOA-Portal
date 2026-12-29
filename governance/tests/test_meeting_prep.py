"""The portal prepares each board meeting (D-MEETING-PREP): agenda, draft notice and
packet, with what is missing; nothing is sent, voted or approved. Fictional data only."""

from __future__ import annotations

import datetime

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.my_items import items_for
from core.scoping import system_access
from documents import services as documents
from documents.tests.helpers import pdf as pdf_upload
from governance import agenda, meeting_prep, packets, services
from governance.models import AgendaItem, LiveMinutes, MeetingPacket
from operations import standing
from operations.standing_specs import MEETINGS
from operations.tests.standing_helpers import turn_on

pytestmark = pytest.mark.django_db


@pytest.fixture
def w():
    return {
        "b1": make_member(board=True),
        "b2": make_member(board=True),
        "manager": make_member(roles=[Role.MANAGER]),
        "owner": make_member(lots=[LotFactory()]),
    }


def meeting(w, days=7, kind="board", **over):
    fields = {
        "title": "January board meeting",
        "kind": kind,
        "location": "Community room",
        "starts_at": timezone.now() + datetime.timedelta(days=days),
        **over,
    }
    return services.create_meeting(actor=w["b1"], **fields)


def item(w, title="Replace the entrance light", **over):
    return agenda.add_item(title=title, needs_decision=True, actor=w["b1"], **over)


def allow(w, days=14):
    return turn_on(MEETINGS, by=w["b1"], second=w["b2"], limits={"days_ahead": days})


def again(row):
    with system_access("t"):
        return AgendaItem.objects.get(pk=row.pk)


def built(m):
    return MeetingPacket.objects.filter(meeting=m)


def test_nothing_happens_until_the_board_turned_it_on(w):
    m = meeting(w)
    row = item(w)
    assert not any(meeting_prep.run().values())
    assert again(row).meeting_id is None and not built(m).exists()
    assert meeting_prep.panel(m) is None and not meeting_prep.my_items(w["b1"])


def test_it_fills_the_agenda_drafts_the_notice_and_builds_the_packet(w):
    allow(w)
    m = meeting(w)
    row = item(w)
    mail.outbox.clear()
    done = meeting_prep.run()  # what the year's calendar has due may come along
    assert done["items"] >= 1 and done["notices"] == done["packets"] == 1
    row = again(row)
    assert row.meeting_id == m.pk and row.state == "sent"  # the vote stays with the board
    m.refresh_from_db()
    assert services.notice_status(m) and not m.notice_sent_at
    assert not [x for x in mail.outbox if w["owner"].email in x.to]
    assert built(m).get().built_by is None
    assert not any(meeting_prep.run().values())  # once
    words = " ".join(x[1] for x in meeting_prep.recent())
    assert "agenda" in words and "notice" in words and "packet" in words


def test_a_person_has_the_last_word(w):
    allow(w)
    m = meeting(w)
    row = item(w)
    meeting_prep.run()
    agenda.remove_from_meeting(again(row), actor=w["b1"])
    meeting_prep.run()
    assert again(row).meeting_id is None  # taken off once, never put back
    packets.build_packet(m, variant="board", attachment_ids=[], actor=w["b1"])
    item(w, "Mow the basin")
    done = meeting_prep.run()
    assert done["items"] == 1 and done["packets"] == 0  # a person's packet stays


def test_an_item_of_a_canceled_meeting_goes_on_the_next(w):
    allow(w)
    m = meeting(w)
    row = item(w)
    meeting_prep.run()
    services.set_meeting_status(m, "cancelled", actor=w["b1"])
    following = meeting(w, days=9)
    assert any("canceled meeting" in x for x in meeting_prep.missing(following))
    with system_access("t"):
        left = list(AgendaItem.objects.filter(meeting=m, state__in=("sent", "proposed")))
    for one in left:  # one to discuss stays "proposed" on its meeting
        agenda.remove_from_meeting(one, actor=w["b1"])
    meeting_prep.run()
    assert again(row).meeting_id == following.pk
    assert not any("canceled meeting" in x for x in meeting_prep.missing(following))


def test_an_item_that_lapsed_goes_on_the_next_meeting(w):
    allow(w)
    row = item(w)
    AgendaItem.objects.unscoped("t").filter(pk=row.pk).update(state="lapsed")
    m = meeting(w)
    meeting_prep.run()
    assert again(row).meeting_id == m.pk


def test_a_motion_whose_figures_moved_waits_for_a_person(w, monkeypatch):
    """Sending it stops the morning's work for nothing else."""
    allow(w)
    m = meeting(w)
    row, other = item(w), item(w, "Mow the basin")
    real = agenda.send

    def send(it, **kw):
        if it.pk == row.pk:
            agenda._ask_about_own_words(it, "mark", "new words", kw["actor"])
        return real(it, **kw)

    monkeypatch.setattr(agenda, "send", send)
    assert meeting_prep.run()["packets"] == 1
    assert again(row).meeting_id is None and again(other).meeting_id == m.pk
    monkeypatch.setattr(agenda, "words_to_check", lambda it: it.pk == row.pk)
    assert any("figures changed" in x for x in meeting_prep.missing(m))


def test_the_packet_is_built_again_when_the_agenda_changed(w):
    allow(w)
    m = meeting(w)
    meeting_prep.run()
    item(w)
    assert meeting_prep.run()["packets"] == 1 and built(m).count() == 2


def test_the_packet_is_built_again_when_a_requests_file_passes_its_scan(w, monkeypatch):
    allow(w)
    m = meeting(w)
    found = []
    monkeypatch.setattr(packets, "item_file_ids", lambda meeting: list(found))
    assert meeting_prep.run()["packets"] == 1 and meeting_prep.run()["packets"] == 0
    found.append(7)
    assert meeting_prep.run()["packets"] == 1 and built(m).count() == 2


def test_a_packet_is_not_kept_when_it_was_turned_off_while_it_was_built(w, monkeypatch):
    row = allow(w)
    m = meeting(w)
    build = packets.build_packet

    def then_off(*args, **kwargs):
        packet = build(*args, **kwargs)
        standing.stop(row.pk, actor=w["b1"])
        return packet

    monkeypatch.setattr(packets, "build_packet", then_off)
    assert meeting_prep.run()["packets"] == 0 and not built(m).exists()


@pytest.mark.parametrize("live", [False, True])
def test_its_packet_holds_the_draft_minutes_and_the_items_papers(w, live):
    allow(w)

    def paper(title, category):
        return documents.create_document(
            title=title,
            category=category,
            visibility="board",
            file=pdf_upload(f"{title}.pdf"),
            actor=w["b1"],
        )

    last = meeting(w, days=-20, title="December board meeting")
    services.set_meeting_status(last, "held", actor=w["b1"])
    minutes = paper("December minutes", "minutes")
    m = meeting(w)
    assert meeting_prep.run()["packets"] == 1
    with system_access("t"):  # nobody said whose minutes they are
        assert not built(m).get(variant="board").items.exists()
    if live:
        LiveMinutes.objects.create(
            meeting=last, text="Draft", mode="next", document=minutes, edited_by=w["b1"]
        )
    else:
        services.attach_minutes(last, minutes, actor=w["b1"])
    quote = paper("Light quote", "financial")
    item(w, document_ids=[quote.pk])
    assert meeting_prep.run()["packets"] == 1
    with system_access("t"):
        packet = built(m).filter(variant="board").order_by("-pk").first()
        held = set(packet.items.values_list("document_id", flat=True))
    assert {minutes.pk, quote.pk} <= held


def test_only_a_board_meeting_that_is_near(w):
    allow(w, days=5)
    far = meeting(w, days=40)
    annual = meeting(w, days=4, kind="annual")
    row = item(w)
    meeting_prep.run()
    assert again(row).meeting_id is None
    assert not built(far).exists() and not built(annual).exists()
    assert services.notice_status(far) is None and services.notice_status(annual) is None
    assert meeting_prep.panel(far)["on"] and meeting_prep.panel(annual) is None


def test_the_notice_is_left_to_the_automation_that_sends_it(w, monkeypatch):
    st = allow(w, days=5)
    m = meeting(w, days=16)

    class Notices:
        limits = {"days_ahead": 20}

    monkeypatch.setattr(meeting_prep, "_notices", lambda: Notices)
    done = meeting_prep.run()
    assert services.notice_status(m) is None and done["packets"] == 1  # ready before it goes
    assert st.limits == {"days_ahead": 5}


def test_a_meeting_the_manager_called_still_gets_its_draft(w, monkeypatch):
    from community.models import Role
    from community.tests.factories import make_member

    allow(w)
    m = meeting(w)
    m.created_by = make_member(roles=[Role.MANAGER])
    m.save(update_fields=["created_by"])

    class Notices:
        limits = {"days_ahead": 20}

    monkeypatch.setattr(meeting_prep, "_notices", lambda: Notices)
    assert any("notice to owners" in x for x in meeting_prep.missing(m))
    meeting_prep.run()
    assert services.notice_status(m) is not None


def test_missing_papers_show_to_the_board_and_not_to_owners(w, client):
    allow(w)
    m = meeting(w)
    item(w, "Hire a plow", motion_text="Resolved: pay the plow [fill in the amount].")
    meeting_prep.run()
    found = meeting_prep.missing(m)
    assert any("Hire a plow" in x for x in found)
    assert any("Something is missing" in i.title for i in items_for(w["b2"]))
    assert not any("Something is missing" in i.title for i in items_for(w["owner"]))
    client.force_login(w["b1"])
    url = reverse("meeting_detail", args=[m.pk]) + "?step=packet"
    assert "Hire a plow" in client.get(url).content.decode()
    client.force_login(w["owner"])
    page = client.get(reverse("meeting_detail", args=[m.pk]))
    assert 'data-testid="meeting-prep"' not in page.content.decode()


def test_a_private_item_is_never_named(w):
    allow(w)
    m = meeting(w)
    item(
        w,
        "Fine for one home",
        motion_text="Resolved: [fill in the amount].",
        private=True,
        private_topic="other",
        private_reason="one home",
    )
    found = " ".join(meeting_prep.missing(m))
    assert "one home" not in found and "1 private item" in found


def test_more_days_than_make_sense_are_refused(w):
    from operations import standing

    with pytest.raises(standing.StandingError, match="60 days"):
        standing.propose(MEETINGS, limits={"days_ahead": 61}, actor=w["b1"])


def test_a_packet_that_cant_be_built_stops_no_notice_and_says_so(w, monkeypatch):
    allow(w)
    m, other = meeting(w), meeting(w, days=10)

    def away(*a, **k):
        raise OSError("file store")

    monkeypatch.setattr(packets, "build_packet", away)
    done = meeting_prep.run()
    assert done["notices"] == 2 and done["packets"] == 0
    assert services.notice_status(m) and services.notice_status(other)
    assert any("couldn't be built" in x for x in meeting_prep.panel(m)["missing"])


def test_a_notice_without_a_draft_is_listed(w):
    allow(w)
    m = meeting(w)
    assert any("notice to owners" in x for x in meeting_prep.missing(m))
    meeting_prep.run()
    assert not any("notice to owners" in x for x in meeting_prep.missing(m))


def test_a_consent_that_wasnt_adopted_goes_on_the_next_meeting(w):
    allow(w)
    row = item(w)
    AgendaItem.objects.unscoped("t").filter(pk=row.pk).update(state="failed")
    m = meeting(w)
    meeting_prep.run()
    assert again(row).meeting_id == m.pk


def test_an_item_to_discuss_on_a_canceled_meeting_is_counted_and_can_be_taken_off(w, client):
    allow(w)
    m = meeting(w)
    row = agenda.add_item(title="Spring cleanup", needs_decision=False, actor=w["b1"], meeting=m)
    services.set_meeting_status(m, "cancelled", actor=w["b1"])
    AgendaItem.objects.unscoped("t").filter(pk=row.pk).update(meeting=m, state="proposed")
    assert any("canceled meeting" in x for x in meeting_prep.missing(meeting(w, days=9)))
    client.force_login(w["b1"])
    page = client.get(reverse("agenda_item", args=[row.pk])).content.decode()
    assert 'value="remove_meeting"' in page


def test_figures_that_moved_after_the_board_was_asked_wait_for_a_person(w, monkeypatch):
    row = item(w)
    monkeypatch.setattr(agenda, "figures_to_check", lambda it: it.pk == row.pk)
    assert "figures changed" in meeting_prep._refusal(again(row))


def test_a_packet_a_person_built_says_who_keeps_it(w, client):
    allow(w)
    m = meeting(w)
    item(w, "Hire a plow", motion_text="Resolved: pay the plow [fill in the amount].")
    meeting_prep.run()
    client.force_login(w["b1"])
    url = reverse("meeting_detail", args=[m.pk]) + "?step=packet"
    assert "again the next morning" in client.get(url).content.decode()
    packets.build_packet(m, variant="board", attachment_ids=[], actor=w["b1"])
    page = client.get(url).content.decode()
    assert "the portal leaves it alone" in page and "again the next morning" not in page


def test_a_canceled_meetings_own_lines_are_nobodys_to_move(w):
    """Its Call to order belongs to it: never counted, never put on another meeting."""
    allow(w)
    m = meeting(w)
    line = agenda.add_item(title="Call to order", needs_decision=False, actor=w["b1"], meeting=m)
    rows = AgendaItem.objects.unscoped("t")
    rows.filter(pk=line.pk).update(kind=agenda.PROCEDURAL_KIND)
    services.set_meeting_status(m, "cancelled", actor=w["b1"])
    rows.filter(pk=line.pk).update(meeting=m, state="proposed")
    following = meeting(w, days=9)
    assert not any("canceled meeting" in x for x in meeting_prep.missing(following))
    rows.filter(pk=line.pk).update(meeting=None)
    with system_access("t"):
        assert line.pk not in [i.pk for i in meeting_prep._waiting(following)]


def test_a_canceled_notice_draft_is_missing(w, monkeypatch):
    allow(w)
    m = meeting(w)
    assert "no draft yet" in meeting_prep._notice_missing(m)
    monkeypatch.setattr(services, "notice_status", lambda _m: {"state": "cancelled"})
    assert "was canceled" in meeting_prep._notice_missing(m)
    monkeypatch.setattr(services, "notice_status", lambda _m: {"state": "waiting"})
    assert meeting_prep._notice_missing(m) == ""
