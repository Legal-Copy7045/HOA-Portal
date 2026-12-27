"""Records as agenda sources (0.91.0, D204): violations, vendor invoices,
disbursements, approval-rule notices and resale certificates. Each one goes
on the board agenda from its own page, has its own packet section, is
suggested while it waits on the board and, adopted at the live meeting,
updates its record through its own service where a board decision exists
(within the Approval rules' two-person steps). Fictional data only."""

from __future__ import annotations

import datetime
import re

import pytest
from django.urls import reverse
from django.utils import timezone

from community.models import Account, Role
from community.tests.factories import LotFactory, make_member
from compliance import services as compliance
from compliance.models import ViolationState
from core import approval_rules, delayed
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from governance import agenda, agenda_sources, agenda_suggest, packets, record_sources
from governance import services as gov
from governance.models import AgendaItem, AgendaState, Meeting, MeetingPacket, PacketVariant
from governance.tests.test_live_meeting_090 import _client, _post, _vote_through
from ledger import disbursements as disb
from operations import services as ops
from operations.demo_files import attach_sample_invoice
from operations.models import ExpenseCategory, Vendor

# Added to every new board meeting (Call to order, the previous minutes; D-ONE-AGENDA).
STANDARD = ("procedural", "minutes")

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]

RESPONSE = "Fictional reply: the trailer leaves on Friday."


@pytest.fixture
def w(settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    }
    lots = [LotFactory(street_address=f"{n} Maple Run") for n in (1, 2, 3)]
    board = [make_member(board=True, lots=[lot]) for lot in lots]
    owner_lot = LotFactory(street_address="9 Willow Bend")
    owner = make_member(lots=[owner_lot])
    meeting = gov.create_meeting(
        title="July board meeting",
        kind="board",
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=7),
        actor=board[0],
    )
    return {
        "board": board,
        "lots": lots,
        "owner": owner,
        "owner_lot": owner_lot,
        "manager": make_member(roles=[Role.MANAGER]),
        "auditor": make_member(roles=[Role.AUDITOR]),
        "meeting": meeting,
        "vendor": Vendor.objects.create(name="Fictional Lawn Care"),
        "cat": ExpenseCategory.objects.create(code="5215", name="Mowing (test)"),
    }


def _violation(w, lot=None, *, respond=True):
    """A violation the owner answered: waiting on the board's decision."""
    lot = lot or w["owner_lot"]
    v = compliance.report(
        lot=lot, category="parking", description="Boat trailer", actor=w["manager"]
    )
    compliance.VIOLATION.apply(v, "send_notice", actor=w["manager"])
    if respond:
        who = w["owner"] if lot == w["owner_lot"] else w["board"][w["lots"].index(lot)]
        compliance.respond(v, text=RESPONSE, actor=who)
    v.refresh_from_db()
    return v


def _invoice(w, cents, number="A-100"):
    inv = ops.create_invoice(
        vendor=w["vendor"],
        number=number,
        invoice_date=timezone.localdate(),
        amount_cents=cents,
        category=w["cat"],
        actor=w["manager"],
    )
    attach_sample_invoice(inv, w["manager"])
    inv = ops.INVOICE.apply(inv, "submit", actor=w["manager"])
    inv.refresh_from_db()
    return inv


def _refund(w, cents=4000):
    """A refund of the owner's credit (an overpayment)."""
    from ledger import services as ledger

    with system_access("t"):
        account = Account.objects.active().get(lot=w["owner_lot"])
    ledger.record_payment(
        lot=w["owner_lot"],
        amount_cents=cents,
        received_on=timezone.localdate(),
        reference=f"T{cents}",
        actor=w["manager"],
    )
    return disb.propose_refund(account=account, amount_cents=cents, actor=w["manager"])


def _notice(w):
    return delayed.propose(
        approval_rules.LOOSEN_KIND,
        actor=w["board"][0],
        payload={"changes": []},
        summary="Loosen approval rules: a fictional test change",
        delay_hours=168,
        approvals_needed=1,
    )


def _resale(w):
    from ledger import services as ledger

    return ledger.request_resale(
        lot=w["owner_lot"], requester_name="Fictional Buyer Agent", actor=w["manager"]
    )


def _pdf(packet) -> str:
    with packet.version.file.open("rb") as f:
        return " ".join(pdf_text(f.read()).split())


def _put(w, key, obj, by=None, meeting=True):
    return record_sources.put_on_agenda(
        key,
        obj.pk,
        meeting_id=w["meeting"].pk if meeting else None,
        actor=by or w["board"][0],
    )


# --- The registry ------------------------------------------------------------------------------


def test_each_record_is_a_non_synced_source_with_a_section_and_status():
    from governance import packet_sections

    for key in record_sources.RECORD_KEYS:
        source = agenda_sources.SOURCES[key]
        assert not source.synced and source.visible is not None, key
        item = AgendaItem(source_key=key, kind="other", title="x")
        assert packet_sections.details_for(item) is not None, key
    assert agenda.sync_sources() >= 0  # never adds a record source's item
    assert not AgendaItem.objects.unscoped("t").filter(source_key__in=record_sources.RECORD_KEYS)


# --- Put on the board agenda from the record's page -------------------------------------------


def test_put_on_the_board_agenda_from_each_page(w):
    v = _violation(w)
    inv = _invoice(w, 10000)
    batch = _refund(w)
    action = _notice(w)
    req = _resale(w)
    c = _client(w["board"][1])
    for name, key, obj in (
        ("violation_detail", "violation", v),
        ("invoice_detail", "invoice", inv),
        ("disbursement_detail", "disbursement", batch),
        ("resale_detail", "resale", req),
    ):
        page = c.get(reverse(name, args=[obj.pk])).content.decode()
        assert 'data-testid="put-on-agenda-button"' in page, name
        assert "July board meeting" in page, name
        r = c.post(reverse("agenda_source_put", args=[key, obj.pk]), {"meeting": w["meeting"].pk})
        item = AgendaItem.objects.unscoped("t").get(source_key=key, source_id=obj.pk)
        assert r.status_code == 302 and r.url == reverse("agenda_item", args=[item.pk])
        assert item.meeting_id == w["meeting"].pk and item.state == AgendaState.SENT, key
        page = c.get(reverse(name, args=[obj.pk])).content.decode()
        assert reverse("agenda_item", args=[item.pk]) in page, name
    page = c.get(reverse("security_level")).content.decode()
    assert 'data-testid="put-on-agenda-button"' in page
    c.post(reverse("agenda_source_put", args=["approval_notice", action.pk]))
    item = AgendaItem.objects.unscoped("t").get(source_key="approval_notice")
    assert item.meeting_id is None and item.state == AgendaState.PROPOSED
    # Private where the record names an owner; an invoice is open business.
    private = dict(
        AgendaItem.objects.unscoped("t")
        .exclude(kind__in=STANDARD)
        .values_list("source_key", "private_topic")
    )
    assert private == {
        "violation": "violations",
        "invoice": "",
        "disbursement": "personnel",
        "approval_notice": "other",
        "resale": "personnel",
    }
    # Twice is the same item.
    c.post(reverse("agenda_source_put", args=["violation", v.pk]))
    assert AgendaItem.objects.unscoped("t").filter(source_key="violation").count() == 1


def test_who_may_put_it_on_the_agenda(w):
    v = _violation(w)
    url = reverse("agenda_source_put", args=["violation", v.pk])
    # Owners (the violation's own included) and the auditor: 404, nothing added.
    for who in (w["owner"], w["auditor"]):
        assert _client(who).post(url).status_code in (403, 404)
    assert (
        _client(w["board"][0])
        .post(reverse("agenda_source_put", args=["nothing", v.pk]))
        .status_code
        == 404
    )
    assert not AgendaItem.objects.unscoped("t").filter(source_key="violation").exists()
    # The manager puts it on the agenda; only the board picks a meeting.
    page = _client(w["manager"]).get(reverse("violation_detail", args=[v.pk])).content.decode()
    assert 'data-testid="put-on-agenda-button"' in page and "July board meeting" not in page
    _client(w["manager"]).post(url)
    assert AgendaItem.objects.unscoped("t").get(source_key="violation").meeting_id is None


def test_a_refused_meeting_leaves_no_orphan_item(w):
    """E-2 (0.91.0 review): agenda.send and the meeting are checked before
    anything is proposed; a refusal adds nothing to the agenda."""
    from django.core.exceptions import PermissionDenied

    v = _violation(w)
    with pytest.raises(PermissionDenied):
        _put(w, "violation", v, by=w["manager"])
    Meeting.objects.filter(pk=w["meeting"].pk).update(
        starts_at=timezone.now() - datetime.timedelta(minutes=5)
    )
    with pytest.raises(agenda.AgendaError, match="still ahead"):
        _put(w, "violation", v)
    annual = gov.create_meeting(
        title="Annual owners meeting",
        kind="annual",
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=30),
        actor=w["board"][0],
    )
    with pytest.raises(agenda.AgendaError, match="still ahead"):
        record_sources.put_on_agenda("violation", v.pk, meeting_id=annual.pk, actor=w["board"][0])
    assert not AgendaItem.objects.unscoped("t").filter(source_key="violation").exists()


def test_the_notices_proposer_is_recused(w):
    """C-5 (owner decision, 0.91.0 review): the proposer's own matter."""
    from core import conflicts

    action = _notice(w)  # proposed by board[0]
    source = agenda_sources.SOURCES["approval_notice"]
    assert conflicts.is_own(w["board"][0], source.subject(action))
    assert not conflicts.is_own(w["board"][1], source.subject(action))
    if action.pk in {a.pk for a in source.waiting()}:
        with pytest.raises(agenda.AgendaError):
            _put(w, "approval_notice", action, meeting=False)
        assert not AgendaItem.objects.unscoped("t").filter(source_key="approval_notice").exists()


def test_a_record_not_waiting_on_the_board_is_refused(w):
    v = _violation(w, respond=False)  # notice sent: the owner's turn
    page = _client(w["board"][0]).get(reverse("violation_detail", args=[v.pk])).content.decode()
    assert 'data-testid="put-on-agenda-button"' not in page
    with pytest.raises(agenda.AgendaError, match="not waiting on the board"):
        _put(w, "violation", v)


# --- Own matters (D65): recused, hidden from their copy ----------------------------------------


def test_a_violation_on_a_board_members_home_is_their_own_matter(w):
    me, other = w["board"][0], w["board"][1]
    v = _violation(w, lot=w["lots"][0])
    page = _client(me).get(reverse("violation_detail", args=[v.pk])).content.decode()
    assert 'data-testid="put-on-agenda-button"' not in page
    with pytest.raises(Exception, match="own"):
        _put(w, "violation", v, by=me)
    assert not [s for s in agenda_suggest.suggestions(w["meeting"], me) if "violation" in s.key]
    keys = [s.key for s in agenda_suggest.suggestions(w["meeting"], other)]
    assert f"src:violation:{v.pk}" in keys
    item = _put(w, "violation", v, by=other)
    assert agenda.is_own_item(me, item) and not agenda.is_own_item(other, item)
    packets.build_packet(w["meeting"], variant="board", actor=other)
    full = MeetingPacket.objects.get(meeting=w["meeting"], variant="board")
    mine = MeetingPacket.objects.get(meeting=w["meeting"], variant="recused")
    assert RESPONSE in _pdf(full)
    assert RESPONSE not in _pdf(mine) and "recused" in _pdf(mine)


# --- Packet sections and who sees them -----------------------------------------------------------


def test_each_section_carries_its_details_in_the_board_packet_only(w):
    v = _violation(w)
    inv = _invoice(w, 10000)
    _put(w, "violation", v)
    _put(w, "invoice", inv)
    _put(w, "disbursement", _refund(w))
    _put(w, "approval_notice", _notice(w), by=w["board"][1])  # not the proposer (C-5)
    _put(w, "resale", _resale(w))
    packets.build_packet(w["meeting"], variant="board", owner_copy=True, actor=w["board"][0])
    board = _pdf(MeetingPacket.objects.get(meeting=w["meeting"], variant="board"))
    for words in (
        # The violation: rule and citation, notices, history, the owner's response.
        "Rule and citation",
        "Days to cure",
        "Notice recorded",
        "Letter sent none recorded",
        RESPONSE,
        "9 Willow Bend",
        # The invoice: vendor, amount, budget line, approvals, documents.
        "Fictional Lawn Care",
        "$100.00",
        "5215 Mowing (test)",
        "Approvals: 0 of 1",
        # The disbursement and the notice: approvals; what waits and why.
        "Owner refund",
        "Loosen approval rules: a fictional test change",
        "Waiting for a second board member",
        # The resale certificate: the request, the status and what is missing.
        "Fictional Buyer Agent",
        "What is missing",
    ):
        assert words in board, words
    assert re.search(r"Executive session \(sealed\): Item E?\d+[,:] Violation #", board)
    owner = _pdf(MeetingPacket.objects.get(meeting=w["meeting"], variant="owner"))
    assert "Fictional Lawn Care" in owner and "$100.00" in owner
    for words in (RESPONSE, "Violation #", "9 Willow Bend", "Approvals: 0 of 1", "Loosen"):
        assert words not in owner, words
    auditor = _pdf(MeetingPacket.objects.get(meeting=w["meeting"], variant=PacketVariant.AUDITOR))
    assert "Fictional Lawn Care" in auditor
    for words in (RESPONSE, "Violation #", "Fictional Buyer Agent", "Loosen", "Owner refund"):
        assert words not in auditor, words


# --- The suggested agenda ----------------------------------------------------------------------


def test_waiting_records_are_suggested_and_added_to_the_meeting(w):
    v = _violation(w)
    inv = _invoice(w, 10000)
    keys = {s.key: s for s in agenda_suggest.suggestions(w["meeting"], w["board"][1])}
    assert {f"src:violation:{v.pk}", f"src:invoice:{inv.pk}"} <= set(keys)
    assert keys[f"src:violation:{v.pk}"].private and not keys[f"src:invoice:{inv.pk}"].private
    assert "Approvals: 0 of 1" in keys[f"src:invoice:{inv.pk}"].why
    agenda_suggest.add(
        w["meeting"], [f"src:violation:{v.pk}", f"src:invoice:{inv.pk}"], actor=w["board"][1]
    )
    items = AgendaItem.objects.unscoped("t").filter(meeting=w["meeting"]).exclude(kind__in=STANDARD)
    assert {i.source_key for i in items} == {"violation", "invoice"}
    keys = {s.key for s in agenda_suggest.suggestions(w["meeting"], w["board"][1])}
    assert f"src:violation:{v.pk}" not in keys  # on the agenda now


@pytest.mark.parametrize("key", ["src:violation:12x", "src:violation", "src::5", "src:v:1:2", "x"])
def test_a_malformed_suggestion_key_is_a_bad_request(w, key):
    """E-7 (0.91.0 review): 400, never a 500."""
    client = _client(w["board"][0])
    response = client.post(
        reverse("meeting_agenda", args=[w["meeting"].pk]),
        {"action": "add_suggested", "suggested": [key]},
    )
    assert response.status_code == 400
    added = AgendaItem.objects.unscoped("t").filter(meeting=w["meeting"])
    assert not added.exclude(kind__in=STANDARD).exists()


def test_a_suggestion_gone_by_the_time_it_is_added_is_refused_not_a_crash(w, monkeypatch):
    v = _violation(w)

    def gone(*a, **k):
        raise LookupError("violation")

    monkeypatch.setattr(record_sources, "put_on_agenda", gone)
    with pytest.raises(agenda.AgendaError, match="no longer waiting"):
        agenda_suggest.add(w["meeting"], [f"src:violation:{v.pk}"], actor=w["board"][1])


# --- The live meeting: the adoption updates the record --------------------------------------------


def _live(w, item):
    """Start the meeting now, check the board in, choose the item."""
    m = w["meeting"]
    Meeting.objects.filter(pk=m.pk).update(starts_at=timezone.now() - datetime.timedelta(minutes=5))
    m.refresh_from_db()
    clients = [_client(u) for u in w["board"]]
    _post(clients[0], m, "start")
    for c in clients:
        _post(c, m, "check_in")
    if item.private:
        _post(clients[0], m, "phase", executive="1")
    _post(clients[0], m, "item", item=item.pk)
    return m, clients


def test_a_violation_adopted_at_the_meeting_is_upheld_on_its_record(w):
    v = _violation(w)
    item = _put(w, "violation", v)
    m, clients = _live(w, item)
    page = clients[0].get(reverse("meeting_live", args=[m.pk])).content.decode()
    assert "Outcome the motion records" in page and "Uphold the notice" in page
    r = _post(clients[0], m, "save_item", xhr=True, item=item.pk, record_outcome="close")
    assert r.status_code == 400 or "Choose the outcome" in r.content.decode()
    _post(clients[0], m, "save_item", xhr=True, item=item.pk, record_outcome="uphold")
    _vote_through(m, clients, item)
    v.refresh_from_db()
    assert v.state == ViolationState.UPHELD
    item.refresh_from_db()
    assert item.state == AgendaState.RECORDED and "Uphold the notice" in item.outcome_note
    event = compliance.VIOLATION.history(v).filter(action="uphold").get()
    assert "Board meeting" in event.note


def test_an_invoice_needing_one_approval_is_approved_by_the_meeting(w):
    inv = _invoice(w, 10000)
    item = _put(w, "invoice", inv)
    m, clients = _live(w, item)
    _vote_through(m, clients, item)
    inv.refresh_from_db()
    assert inv.state == "approved" and ops.approvers(inv) == {w["board"][0].pk}
    item.refresh_from_db()
    assert item.state == AgendaState.RECORDED and "approval recorded" in item.outcome_note


def test_an_invoice_needing_two_approvals_keeps_its_two_person_steps(w):
    from community import services as community
    from core.policy import SYSTEM

    community.set_rule(
        key="invoice.dual_approval_cents",
        value="50000",
        citation="Board resolution (test)",
        actor=SYSTEM,
    )
    inv = _invoice(w, 90000, number="A-200")  # at or over the two-approval amount
    assert ops.approvals_required(inv) == 2
    item = _put(w, "invoice", inv)
    page = _client(w["board"][1]).get(reverse("agenda_item", args=[item.pk])).content.decode()
    assert "Approvals: 0 of 2" in page and "a meeting records the outcome only" in page
    m, clients = _live(w, item)
    _vote_through(m, clients, item)
    inv.refresh_from_db()
    assert inv.state == "pending_approval" and not ops.approvers(inv)
    item.refresh_from_db()
    assert item.state == AgendaState.RECORDED and "approvals: 0 of 2" in item.outcome_note
    assert "The board adopted this at the" in item.outcome_note


def _two_person_rule():
    from community import services as community
    from core.policy import SYSTEM

    community.set_rule(
        key="invoice.dual_approval_cents",
        value="50000",
        citation="Board resolution (test)",
        actor=SYSTEM,
    )


def test_the_meeting_never_gives_the_second_of_two_approvals(w):
    """Owner decision Q1 (0.91.0 review B-5): one approval already given, the
    adoption still records the outcome only, never an approval by name."""
    _two_person_rule()
    inv = _invoice(w, 90000, number="A-300")
    ops.approve(inv, actor=w["board"][1])
    item = _put(w, "invoice", inv)
    m, clients = _live(w, item)
    _vote_through(m, clients, item)
    inv.refresh_from_db()
    assert inv.state == "pending_approval" and ops.approvers(inv) == {w["board"][1].pk}
    item.refresh_from_db()
    assert "approvals: 1 of 2, approve on the invoice page" in item.outcome_note
    assert "The board adopted this at the" in item.outcome_note


def test_one_who_objected_or_entered_it_never_records_the_approval(w):
    inv = _invoice(w, 10000, number="A-400")  # one approval completes it
    item = _put(w, "invoice", inv)
    m, clients = _live(w, item)
    # The chair (who applies it) objected; the motion still passes 2-1.
    _vote_through(m, clients, item, choices=("object", "approve", "approve"))
    inv.refresh_from_db()
    assert inv.state == "pending_approval" and not ops.approvers(inv)
    item.refresh_from_db()
    assert "approvals: 0 of 1" in item.outcome_note
    # The one who entered an invoice never records the meeting's approval.
    mine = ops.create_invoice(
        vendor=w["vendor"],
        number="A-401",
        invoice_date=timezone.localdate(),
        amount_cents=10000,
        category=w["cat"],
        actor=w["board"][2],
    )
    attach_sample_invoice(mine, w["board"][2])
    mine = ops.INVOICE.apply(mine, "submit", actor=w["board"][2])
    note = agenda_sources.SOURCES["invoice"].on_adopted(mine, None, w["board"][2], None)
    mine.refresh_from_db()
    assert mine.state == "pending_approval" and not ops.approvers(mine)
    assert "approvals: 0 of 1" in note


def test_a_refund_follows_its_approval_rule_at_the_meeting(w):
    batch = _refund(w)
    assert disb.batch_state(batch).needed == 1
    item = _put(w, "disbursement", batch)
    m, clients = _live(w, item)
    _vote_through(m, clients, item)
    st = disb.batch_state(batch)
    assert st.status == "approved" and st.approvals[0].approver_id == w["board"][0].pk
    # Two approvals by the rule: the meeting records the outcome only.
    approval_rules.change(
        changes=[("disbursement.approve", approval_rules.APPROVERS, approval_rules.TWO)],
        actor=w["board"][0],
    )
    approval_rules.forget()
    other = _refund(w, cents=2500)
    assert disb.batch_state(other).needed == 2
    note = agenda_sources.SOURCES["disbursement"].on_adopted(other, None, w["board"][0], None)
    assert "approvals: 0 of 2" in note and disb.batch_state(other).status == "awaiting"


def test_a_notice_and_a_resale_certificate_record_the_outcome_only(w):
    action = _notice(w)
    req = _resale(w)
    for key, obj in (("approval_notice", action), ("resale", req)):
        note = agenda_sources.SOURCES[key].on_adopted(obj, None, w["board"][0], None)
        assert "the board's decision is recorded" in note, key
    assert delayed.state(action).state == delayed.WAITING_AGREEMENT
    req.refresh_from_db()
    assert req.state == "submitted"


# --- Query budgets ------------------------------------------------------------------------------


def test_put_offers_reads_a_fixed_number_of_queries(w):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    actions = [_notice(w) for _ in range(4)]
    record_sources.put_offers(w["board"][1], "approval_notice", actions)  # warm the caches
    with CaptureQueriesContext(connection) as one:
        record_sources.put_offers(w["board"][1], "approval_notice", actions[:1])
    with CaptureQueriesContext(connection) as four:
        record_sources.put_offers(w["board"][1], "approval_notice", actions)
    assert len(four) == len(one)
    # The violation page reads the same number of queries with more records
    # waiting on the board.
    c = _client(w["board"][1])
    v = _violation(w)
    c.get(reverse("violation_detail", args=[v.pk]))
    with CaptureQueriesContext(connection) as alone:
        assert c.get(reverse("violation_detail", args=[v.pk])).status_code == 200
    for n in range(3):  # other homes (the page lists the same home's notices)
        lot = LotFactory(street_address=f"{20 + n} Aspen Court")
        other = compliance.report(lot=lot, category="trash", description="Bins", actor=w["manager"])
        compliance.VIOLATION.apply(other, "send_notice", actor=w["manager"])
        compliance.VIOLATION.apply(other, "schedule_hearing", actor=w["board"][0], note="Hall")
    assert len(compliance.waiting_on_board()) == 4
    with CaptureQueriesContext(connection) as more:
        assert c.get(reverse("violation_detail", args=[v.pk])).status_code == 200
    assert len(more) == len(alone)


def test_a_vote_adopting_an_invoice_is_recorded_once_when_a_fresh_check_is_wanted(w, monkeypatch):
    """#446 SIR-592: closing the vote never leads to the passkey prompt (and the
    closed vote posted again); the invoice waits for Apply again, which asks."""
    from core import fresh_mfa, fresh_resume

    inv = _invoice(w, 10000)
    item = _put(w, "invoice", inv)
    m, clients = _live(w, item)
    seen = []

    def refuse(request, *, error, **kwargs):
        seen.append(request)
        raise error(fresh_mfa.refusal(request))

    real = ops.approve

    def approve(*args, request=None, **kwargs):
        refuse(request, error=ops.OperationsError)

    monkeypatch.setattr(ops, "approve", approve)
    _vote_through(m, clients, item)
    assert seen and fresh_resume.refused(seen[0]) is None
    item.refresh_from_db()
    inv.refresh_from_db()
    assert item.state == AgendaState.ADOPTED and "Not yet applied" in item.outcome_note
    assert inv.state == "pending_approval"
    monkeypatch.setattr(ops, "approve", real)
    agenda.apply_again(item, actor=w["board"][0])
    inv.refresh_from_db()
    assert inv.state == "approved"
