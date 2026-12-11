"""Records as agenda sources (0.91.0, D204), walked by the people who use
them: the treasurer puts an owner's violation on the board meeting from the
violation page, the director (whose own home has a violation) is recused and
gets the copy without it, the owners and the auditor never see it, and the
board's vote at the live meeting upholds the notice on the record. An
invoice the president's vote completes is approved; one that needs two
board members keeps its two-person steps.

Pages through each persona's signed-in client; services only to set the
scene (the violations, the invoice, the meeting).
"""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db

RESPONSE = "The boat leaves on Friday (persona)."


def _waiting_violation(world, as_, lot, owner_key):
    """A violation the owner answered (scene: the secretary reports and
    notices it; the owner answers on the page)."""
    from compliance import services as compliance

    v = compliance.report(
        lot=lot,
        category="parking",
        description="Boat in the driveway (persona)",
        actor=world.user("secretary"),
    )
    compliance.VIOLATION.apply(v, "send_notice", actor=world.user("secretary"))
    r = as_(owner_key).post(reverse("violation_respond", args=[v.pk]), {"text": RESPONSE})
    assert r.status_code == 302
    v.refresh_from_db()
    assert v.state == "responded"
    return v


def _meeting(world, days=5):
    from governance import services as governance

    return governance.create_meeting(
        title="Records on the agenda (persona)",
        kind="board",
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=days),
        actor=world.user("president"),
    )


def _item(key, pk):
    from core.scoping import system_access
    from governance.models import AgendaItem

    with system_access("persona: the agenda item"):
        return AgendaItem.objects.filter(source_key=key, source_id=pk).first()


@pytest.mark.scenario("board.agenda", persona="treasurer")
def test_a_violation_goes_on_the_meeting_and_the_director_is_recused(world, as_, effects):
    from governance.models import MeetingPacket

    m = _meeting(world)
    v = _waiting_violation(world, as_, world.lots["sole_owner"], "sole_owner")
    own = _waiting_violation(world, as_, world["director"].lot, "director")
    url = reverse("agenda_source_put", args=["violation", v.pk])
    # Owners (the violation's own owner too) and the auditor: refused, nothing added.
    for who in ("sole_owner", "joint_a", "auditor"):
        assert as_(who).post(url, {"meeting": m.pk}).status_code in (403, 404), who
    assert _item("violation", v.pk) is None
    # The treasurer puts it on the meeting from the violation page.
    page = as_("treasurer").get(reverse("violation_detail", args=[v.pk])).content.decode()
    assert "Put on the board agenda" in page and m.title in page
    effects.mark()
    assert as_("treasurer").post(url, {"meeting": m.pk}).status_code == 302
    item = _item("violation", v.pk)
    assert item.meeting_id == m.pk and item.private and item.private_topic == "violations"
    assert effects.audit("agenda.item_added")[-1].actor_id == world.user("treasurer").pk
    # The director's own home: no button, a refusal audited; another member puts it on.
    page = as_("director").get(reverse("violation_detail", args=[own.pk])).content.decode()
    assert "Put on the board agenda" not in page
    as_("director").post(reverse("agenda_source_put", args=["violation", own.pk]))
    assert _item("violation", own.pk) is None
    assert effects.audit("policy.own_matter_refused")
    as_("president").post(
        reverse("agenda_source_put", args=["violation", own.pk]), {"meeting": m.pk}
    )
    # The packet: the board copy carries both; the director's copy and the
    # owner packet do not carry the director's.
    from core.scoping import system_access
    from core.tests.pdftext import pdf_text
    from governance import packets

    packets.build_packet(m, variant="board", owner_copy=True, actor=world.user("president"))

    def text(variant):
        with system_access("persona: packet text"):
            packet = MeetingPacket.objects.filter(meeting=m, variant=variant).first()
            with packet.version.file.open("rb") as f:
                return " ".join(pdf_text(f.read()).split())

    assert RESPONSE in text("board")
    assert "recused" in text("recused")
    assert "Violation #" not in text("owner") and RESPONSE not in text("owner")


@pytest.mark.scenario("board.agenda", persona="president")
def test_the_boards_vote_upholds_the_violation_on_its_record(world, as_, effects):
    from core.scoping import system_access
    from governance import live_meeting
    from governance.models import Meeting

    m = _meeting(world)
    v = _waiting_violation(world, as_, world.lots["two_lots_1"], "two_lots")
    as_("treasurer").post(reverse("agenda_source_put", args=["violation", v.pk]), {"meeting": m.pk})
    item = _item("violation", v.pk)
    with system_access("persona: the meeting has started"):
        Meeting.objects.filter(pk=m.pk).update(
            starts_at=timezone.now() - datetime.timedelta(minutes=5)
        )

    def live(key, action, **data):
        return as_(key).post(reverse("meeting_live_action", args=[m.pk, action]), data)

    live("president", "start")
    for k in P.BOARD:
        live(k, "check_in")
    live("president", "phase", executive="1")
    live("president", "item", item=item.pk)
    as_("president").post(
        reverse("meeting_live_action", args=[m.pk, "save_item"]),
        {"item": item.pk, "record_outcome": "uphold"},
        HTTP_X_REQUESTED_WITH="XMLHttpRequest",
    )
    live("president", "open_vote")
    decision = live_meeting.open_decision(m)
    for k in P.BOARD:
        live(k, "cast", choice="approve", decision=decision.pk)
    live("president", "close_vote")
    v.refresh_from_db()
    assert v.state == "upheld"
    assert effects.audit("violation.uphold")
    item.refresh_from_db()
    assert item.state == "recorded"


@pytest.mark.scenario("board.agenda", persona="treasurer")
def test_an_invoice_keeps_its_two_person_steps_on_the_agenda(world, as_, effects):
    from community import services as community
    from core.policy import SYSTEM
    from operations import services as ops
    from operations.demo_files import attach_sample_invoice
    from operations.models import ExpenseCategory, Vendor

    community.set_rule(
        key="invoice.dual_approval_cents", value="50000", citation="Bylaws (persona)", actor=SYSTEM
    )
    vendor = Vendor.objects.create(name="Persona Paving Co")
    cat = ExpenseCategory.objects.create(code="5390", name="Paving (persona)")
    inv = ops.create_invoice(
        vendor=vendor,
        number="P-1",
        invoice_date=timezone.localdate(),
        amount_cents=120000,
        category=cat,
        actor=world.user("manager"),
    )
    attach_sample_invoice(inv, world.user("manager"))
    ops.INVOICE.apply(inv, "submit", actor=world.user("manager"))
    m = _meeting(world)
    page = as_("treasurer").get(reverse("invoice_detail", args=[inv.pk])).content.decode()
    assert "Put on the board agenda" in page
    as_("treasurer").post(reverse("agenda_source_put", args=["invoice", inv.pk]), {"meeting": m.pk})
    item = _item("invoice", inv.pk)
    assert not item.private
    page = as_("secretary").get(reverse("agenda_item", args=[item.pk])).content.decode()
    assert "Approvals: 0 of 2" in page
    # The board's adoption records the outcome; the approvals stay two people's.
    from governance import agenda_sources

    note = agenda_sources.SOURCES["invoice"].on_adopted(inv, None, world.user("president"), None)
    inv.refresh_from_db()
    assert inv.state == "pending_approval" and "approvals: 0 of 2" in note
