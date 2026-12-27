"""Records as agenda sources (0.91.0, D204): violations, vendor invoices,
disbursements, approval-rule notices, resale certificates and bad-debt
write-offs (owner report 2026-12-12).

Each one is put on the board agenda from its own page ("Put on the board
agenda", ``governance.agenda_views.put_source_on_agenda``), suggested in the
suggested agenda while it waits on the board (``waiting``), carries its own
packet section (``governance/record_sections.py``) and, when the board
adopts the motion, updates its record through that area's own service where
a board decision exists:

* a violation: the decision the chair set for the motion (uphold, mark
  cured, withdraw) through ``compliance.services.record_board_decision``;
  always private (executive session, topic "violations");
* an invoice or a disbursement: the board's adoption records the outcome
  only (owner decision Q1, 0.91.0 review B-5); only where a single approval
  completes the row (the rule at one person, setup mode, the sole board
  member) is that approval recorded, in the name of the person applying it,
  through the record's own approval service, never by one who objected or
  entered it; otherwise the approvals stay on the record's page;
* an approval-rule notice (a ``core.DelayedAction``) and a resale
  certificate: no board decision exists in their own service (a second
  board member agrees on the notice's page, the certificate's signatory
  issues it), so the outcome is recorded only.

Reads go through each area's records the way its board pages read them;
writes only through that area's services. Never ``sync_sources``: these
come onto the agenda only when someone puts them there or picks a
suggestion (``synced=False``).
"""

from __future__ import annotations

from django.urls import reverse

from core.money import format_cents
from core.policy import can
from core.scoping import system_access
from governance.agenda_sources import ApprovalSource, register

# --- Common ------------------------------------------------------------------------------


def _item_for(key: str, pk: int):
    """The item being applied (the newest not yet recorded or withdrawn)."""
    from governance.models import AgendaItem, AgendaState

    return (
        AgendaItem.objects.unscoped("record source: the item being applied")
        .filter(source_key=key, source_id=pk)
        .exclude(state__in=(AgendaState.WITHDRAWN, AgendaState.RECORDED, AgendaState.NOTED))
        .order_by("-pk")
        .first()
    )


def _board_words(key: str, pk: int, resolution) -> str:
    """'Board meeting June 22, 2026, Resolution 2026-04' (or the written
    consent and its number) for the record's own note."""
    from django.utils import timezone

    from governance.agenda import latest_decision
    from governance.live_meeting import held_at

    item = _item_for(key, pk)
    decision = latest_decision(item) if item is not None else None
    number = resolution.number if resolution is not None else ""
    if decision is not None and not number:
        result = getattr(decision, "result", None)
        number = getattr(result, "executive_number", "") or ""
    if decision is not None and decision.meeting_id:
        when = timezone.localtime(held_at(decision.meeting))
        words = f"Board meeting {when:%B} {when.day}, {when.year}"
    else:
        words = "Board decision"
    return words + (f", {number}" if number else "")


def _adopted_words(key: str, pk: int, have: int, need: int, page: str) -> str:
    """Owner decision Q1 (0.91.0 review B-5): for a two-person row the
    meeting records the outcome only, never an approval in anyone's name."""
    from django.utils import timezone

    from governance.agenda import latest_decision
    from governance.live_meeting import held_at

    item = _item_for(key, pk)
    decision = latest_decision(item) if item is not None else None
    if decision is not None and decision.meeting_id:
        when = timezone.localtime(held_at(decision.meeting))
        at = f"at the {when:%B} {when.day}, {when.year} meeting"
    else:
        at = "by board decision"
    return f"The board adopted this {at}; approvals: {have} of {need}, approve on the {page} page."


def _voted_against(key: str, pk: int, actor) -> bool:
    """Whether the person applying the adoption objected to the motion."""
    from governance.agenda import _person, latest_decision
    from governance.models_agenda import BoardVote, VoteChoice

    item = _item_for(key, pk)
    decision = latest_decision(item) if item is not None else None
    person = _person(actor)
    if decision is None or person is None:
        return False
    return (
        BoardVote.objects.unscoped("voted against: board votes")
        .filter(decision=decision, person=person, choice=VoteChoice.OBJECT)
        .exists()
    )


def _one_approval_completes(rule: str, need: int, have: int, actor, request, started_at) -> bool:
    """A single approval completes the row only when the row needs one (the
    rule at one person), or one board member may complete it alone (setup
    mode, the sole board member). Never the second of two (Q1)."""
    from core import approval_rules

    if need - have <= 0:
        return False
    if need <= 1:
        return True
    basis = approval_rules.fallback(rule, actor, request, started_at=started_at)
    return basis in (approval_rules.BASIS_SETUP, approval_rules.BASIS_SOLE)


def _chosen_outcome(key: str, pk: int) -> str:
    """The outcome the chair set for the motion at the live meeting."""
    from governance.models import LiveItemWork

    item = _item_for(key, pk)
    if item is None:
        return ""
    work = LiveItemWork.objects.filter(item=item).order_by("-updated_at", "-pk").first()
    return work.record_outcome if work is not None else ""


def _motion_text(key: str, pk: int) -> str:
    from governance.agenda import latest_decision

    item = _item_for(key, pk)
    decision = latest_decision(item) if item is not None else None
    return (decision.text if decision is not None else "") or (item.motion_text if item else "")


# --- Violations (always private: a named owner's matter) -----------------------------------


def _violation_get(pk):
    from compliance.models import Violation

    return (
        Violation.objects.unscoped("agenda: violation source")
        .filter(pk=pk)
        .select_related("lot")
        .first()
    )


def _violation_visible(user, pk):
    from compliance.models import Violation

    if not can(user, "violation.view_all"):
        return None
    return Violation.objects.for_user(user).filter(pk=pk).first()


def _violation_waiting():
    from compliance import services as compliance

    return compliance.waiting_on_board()


def _violation_outcomes(v) -> list:
    from compliance import services as compliance

    return compliance.board_outcomes(v)


def _violation_adopted(v, resolution, actor, request) -> str:
    from compliance import services as compliance
    from core.workflow import WorkflowError

    at = _board_words("violation", v.pk, resolution)
    outcome = _chosen_outcome("violation", v.pk)
    if not outcome:
        return f"{at}: the board's decision is recorded; take its step on the violation's page"
    note = f"{_motion_text('violation', v.pk)} ({at})".strip()
    try:
        compliance.record_board_decision(
            v, outcome=outcome, note=note[:2000], actor=actor, request=request
        )
    except (compliance.ComplianceError, WorkflowError) as exc:
        raise ValueError(str(exc)) from exc
    label = dict(compliance.BOARD_OUTCOMES).get(outcome, outcome)
    return f"{label}: recorded on violation #{v.pk} ({at})"


def _violation_title(v) -> str:
    # Never the address in the title: the item is private, and a title must
    # not name the home to someone reading over a shoulder.
    return f"Violation #{v.pk}: {v.get_category_display()}"


register(
    ApprovalSource(
        key="violation",
        kind="other",
        label="Violation",
        pending=lambda: [],
        get=_violation_get,
        title=_violation_title,
        motion=lambda v: (
            f"Resolved, that the board decides violation #{v.pk} "
            f"({v.get_category_display().lower()}) as recorded at the meeting."
        ),
        url=lambda v: reverse("violation_detail", args=[v.pk]),
        on_adopted=_violation_adopted,
        subject=lambda v: v,
        private_topic="violations",
        synced=False,
        outcomes=_violation_outcomes,
        waiting=_violation_waiting,
        status=lambda v: f"Violation: {v.get_state_display()}",
        visible=_violation_visible,
    )
)


# --- Vendor invoices (Approval rules: invoice.approve) -------------------------------------


def _invoice_get(pk):
    from operations.models import Invoice

    return Invoice.objects.filter(pk=pk).select_related("vendor", "category").first()


def _invoice_visible(user, pk):
    if not (can(user, "finance.view") or can(user, "vendor.manage")):
        return None
    return _invoice_get(pk)


def _invoice_waiting():
    from operations.models import Invoice

    return list(
        Invoice.objects.filter(state="pending_approval")
        .select_related("vendor")
        .order_by("due_date", "pk")[:100]
    )


def invoice_status(inv) -> str:
    from operations import services as ops

    if inv.state != "pending_approval":
        return f"Invoice: {inv.state.replace('_', ' ')}"
    have, need = len(ops.approvers(inv)), ops.approvals_required(inv)
    words = f"Approvals: {have} of {need}"
    if need > 1:
        words += (
            " (board members approve it on the invoice page; a meeting records the outcome only)"
        )
    return words


def _invoice_adopted(inv, resolution, actor, request) -> str:
    """Owner decision Q1 (0.91.0 review B-5): the meeting's adoption records
    the outcome only. Only where a single approval completes the row (the
    rule at one person, setup mode, the sole board member) does applying it
    record that approval, in the name of the person applying, through
    ``operations.services.approve`` (its own checks), and never by one who
    objected to the motion or entered or submitted the invoice."""
    from operations import services as ops

    inv.refresh_from_db()
    at = _board_words("invoice", inv.pk, resolution)
    if inv.state != "pending_approval":
        return f"{at}: recorded; the invoice is already {inv.state.replace('_', ' ')}"
    have, need = len(ops.approvers(inv)), ops.approvals_required(inv)
    if (
        not _one_approval_completes(ops.INVOICE_RULE, need, have, actor, request, inv.created_at)
        or actor.pk in ops.submitters(inv)
        or ops.own_interest(actor, inv)
        or _voted_against("invoice", inv.pk, actor)
    ):
        return f"{at}: recorded. " + _adopted_words("invoice", inv.pk, have, need, "invoice")
    ops.approve(inv, note=f"Approved by the board ({at})", actor=actor, request=request)
    inv.refresh_from_db()
    return f"{at}: approval recorded on the invoice ({inv.state.replace('_', ' ')})"


register(
    ApprovalSource(
        key="invoice",
        kind="other",
        label="Vendor invoice",
        pending=lambda: [],
        get=_invoice_get,
        title=lambda inv: (
            f"Approve invoice {inv.number} from {inv.vendor.name}: {format_cents(inv.amount_cents)}"
        ),
        motion=lambda inv: (
            f"Resolved, that the board approves invoice {inv.number} from {inv.vendor.name} for "
            f"{format_cents(inv.amount_cents)}."
        ),
        url=lambda inv: reverse("invoice_detail", args=[inv.pk]),
        on_adopted=_invoice_adopted,
        # A board member named in the vendor's conflict disclosure is recused
        # (Invoice.conflict_of_interest, D79).
        subject=lambda inv: inv,
        synced=False,
        waiting=_invoice_waiting,
        status=invoice_status,
        visible=_invoice_visible,
    )
)


# --- Disbursements (Approval rules: disbursement.approve) -----------------------------------


def _batch_get(pk):
    from ledger.models import DisbursementBatch

    return DisbursementBatch.objects.filter(pk=pk).select_related("proposed_by").first()


def _batch_visible(user, pk):
    return _batch_get(pk) if can(user, "disbursement.view") else None


def _batch_waiting():
    from ledger import disbursements
    from ledger.models import DisbursementBatch, DisbursementDecision

    rows = list(DisbursementBatch.objects.order_by("-created_at", "-pk")[:200])
    decided: dict[int, list] = {b.pk: [] for b in rows}
    for d in DisbursementDecision.objects.filter(batch_id__in=list(decided)).order_by(
        "created_at", "id"
    ):
        decided[d.batch_id].append(d)
    return [
        b
        for b in reversed(rows)
        if disbursements.batch_state(b, decisions=decided[b.pk]).status == "awaiting"
    ]


def _refund_line(batch):
    from ledger.models import DisbursementLine

    with system_access("agenda: the account a refund pays"):
        return DisbursementLine.objects.filter(batch=batch).select_related("account").first()


def _batch_subject(batch):
    """A refund is the refunded account's matter (its owners are recused);
    a surplus distribution pays every owner and is nobody's own."""
    if batch.kind != "refund":
        return None
    line = _refund_line(batch)
    return line.account if line is not None else None


def batch_status(batch) -> str:
    from ledger import disbursements

    st = disbursements.batch_state(batch)
    if st.status != "awaiting":
        return f"Disbursement: {st.label.lower()}"
    words = f"Approvals: {st.have} of {st.needed}"
    if st.needed > 1:
        words += (
            " (board members approve it on the disbursement page; a meeting records the "
            "outcome only)"
        )
    return words


def _batch_adopted(batch, resolution, actor, request) -> str:
    """As an invoice (Q1): the outcome only, unless a single approval
    completes the row; then one approval through
    ``ledger.disbursements.approve`` (not the proposer, not a refunded owner,
    the credit checked) in the name of the person applying, never one who
    objected to the motion."""
    from ledger import disbursements

    at = _board_words("disbursement", batch.pk, resolution)
    st = disbursements.batch_state(batch)
    if st.status != "awaiting":
        return f"{at}: recorded; the disbursement is already {st.label.lower()}"
    if (
        not _one_approval_completes(
            disbursements.RULE, st.needed, st.have, actor, request, batch.created_at
        )
        or batch.proposed_by_id == actor.pk
        or _voted_against("disbursement", batch.pk, actor)
    ):
        return f"{at}: recorded. " + _adopted_words(
            "disbursement", batch.pk, st.have, st.needed, "disbursement"
        )
    try:
        st = disbursements.approve(
            batch, note=f"Approved by the board ({at})", actor=actor, request=request
        )
    except disbursements.DisbursementError as exc:
        raise ValueError(str(exc)) from exc
    return f"{at}: approval recorded on the disbursement ({st.label.lower()})"


register(
    ApprovalSource(
        key="disbursement",
        kind="other",
        label="Disbursement",
        pending=lambda: [],
        get=_batch_get,
        title=lambda b: f"Approve the disbursement: {b.title} ({format_cents(b.total_cents)})",
        motion=lambda b: (
            f"Resolved, that the board approves disbursement #{b.pk}, {b.title}, "
            f"{format_cents(b.total_cents)}."
        ),
        url=lambda b: reverse("disbursement_detail", args=[b.pk]),
        on_adopted=_batch_adopted,
        subject=_batch_subject,
        synced=False,
        # A refund names one owner's account: executive session.
        topic=lambda b: "personnel" if b.kind == "refund" else "",
        waiting=_batch_waiting,
        status=batch_status,
        visible=_batch_visible,
    )
)


# --- Approval-rule notices (core.delayed, D111, D181) ---------------------------------------


def _notice_get(pk):
    from core.models import DelayedAction

    return DelayedAction.objects.filter(pk=pk).select_related("proposed_by").first()


def _notice_visible(user, pk):
    return _notice_get(pk) if can(user, "security.view") else None


def _notice_waiting():
    from core import delayed

    return delayed.open_actions()


def notice_status(action) -> str:
    from core import delayed

    st = delayed.state(action)
    if st.state == delayed.WAITING:
        return f"{st.words}: takes effect {delayed.when(st.effective_at)}"
    return st.words


def _notice_adopted(action, resolution, actor, request) -> str:
    at = _board_words("approval_notice", action.pk, resolution)
    return (
        f"{at}: the board's decision is recorded. A board member agrees to it or cancels it "
        f"on its page ({notice_status(action).lower()})"
    )


def _notice_subject(action):
    """The proposer's own matter (C-5): their person, so the recusal, the
    hidden button and the recused packet copy follow (D65, D197)."""
    from community.models import Person

    if not action.proposed_by_id:
        return None
    if hasattr(action, "_proposer_person"):  # read for a whole page (put_offers)
        return action._proposer_person
    with system_access("agenda: the person who proposed a notice"):
        return Person.objects.filter(user_id=action.proposed_by_id).first()


def _proposer_people(actions) -> None:
    """The proposers' people for many notices in one query (a fixed number of
    queries on a page)."""
    from community.models import Person

    ids = {a.proposed_by_id for a in actions if a.proposed_by_id}
    with system_access("agenda: the person who proposed a notice"):
        people = {p.user_id: p for p in Person.objects.filter(user_id__in=ids)} if ids else {}
    for a in actions:
        a._proposer_person = people.get(a.proposed_by_id)


register(
    ApprovalSource(
        key="approval_notice",
        kind="other",
        label="Approval-rule notice",
        pending=lambda: [],
        get=_notice_get,
        title=lambda a: f"Notice: {a.summary}"[:200],
        motion=lambda a: f"Resolved, that the board agrees to: {a.summary}",
        url=lambda a: reverse("security_level"),
        on_adopted=_notice_adopted,
        # Owner decision C-5 (0.91.0 review): the proposer is recused.
        subject=_notice_subject,
        synced=False,
        # Keys, server tasks and loosened controls: the board's only.
        private_topic="other",
        waiting=_notice_waiting,
        status=notice_status,
        visible=_notice_visible,
    )
)


# --- Resale certificates (68 Pa.C.S. § 5407) -------------------------------------------------


def _resale_get(pk):
    from ledger.models import ResaleRequest

    return (
        ResaleRequest.objects.unscoped("agenda: resale source")
        .filter(pk=pk)
        .select_related("lot")
        .first()
    )


def _resale_visible(user, pk):
    from ledger.models import ResaleRequest

    if not can(user, "resale.manage"):
        return None
    return ResaleRequest.objects.for_user(user).filter(pk=pk).first()


def resale_missing(req) -> list[str]:
    from ledger import resale

    return resale.issue_problems(req)


def _resale_waiting():
    """Open requests with something only the board can answer missing
    (what stops Issue, without the signatory's own check)."""
    from ledger.models import ResaleRequest

    with system_access("board agenda: resale requests waiting"):
        rows = list(
            ResaleRequest.objects.filter(
                state__in=("submitted", "in_progress"),
                purpose=ResaleRequest.SALE,  # a payoff page asks nothing of the board
            ).order_by("due_on", "pk")[:30]
        )
    return [r for r in rows if resale_missing(r)]


def _resale_adopted(req, resolution, actor, request) -> str:
    at = _board_words("resale", req.pk, resolution)
    return (
        f"{at}: the board's decision is recorded; the certificate is completed and issued on its "
        "page by its signatory"
    )


register(
    ApprovalSource(
        key="resale",
        kind="other",
        label="Resale certificate",
        pending=lambda: [],
        get=_resale_get,
        title=lambda r: f"Resale certificate {r.number_label}: what it still needs",
        motion=lambda r: (
            f"Resolved, that the board answers what resale certificate {r.number_label} "
            "still needs, as recorded at the meeting."
        ),
        url=lambda r: reverse("resale_detail", args=[r.pk]),
        on_adopted=_resale_adopted,
        subject=lambda r: r,
        private_topic="personnel",
        synced=False,
        waiting=_resale_waiting,
        status=lambda r: f"Resale certificate: {r.state.replace('_', ' ')}",
        visible=_resale_visible,
    )
)

# --- Bad-debt write-offs (Approval rules: ledger.writeoff; owner report 2026-12-12) ----------


def _writeoff_get(pk):
    from ledger.models import WriteOff

    with system_access("agenda: write-off source"):
        return WriteOff.objects.filter(pk=pk).select_related("lot", "proposed_by").first()


def _writeoff_visible(user, pk):
    from ledger.models import WriteOff

    if not can(user, "finance.view"):
        return None
    return WriteOff.objects.for_user(user).filter(pk=pk).select_related("lot").first()


def _writeoff_waiting():
    from ledger import writeoffs

    return writeoffs.waiting()


def writeoff_status(wo) -> str:
    from ledger import writeoffs

    st = writeoffs.status(wo)
    if st != writeoffs.PROPOSED:
        return f"Write-off: {writeoffs.STATUS_LABELS[st].lower()}"
    return (
        "Waiting for a board member other than the proposer: approve it on the write-off page, "
        "or adopt it at the meeting"
    )


def _writeoff_adopted(wo, resolution, actor, request) -> str:
    """As an invoice (Q1): one approval by a board member other than the
    proposer completes a write-off, so the person applying the adoption
    records it through ``ledger.writeoffs.approve`` (its own checks), never
    the proposer, a manager or one who objected to the motion; otherwise the
    outcome only."""
    from ledger import writeoffs

    at = _board_words("writeoff", wo.pk, resolution)
    st = writeoffs.status(wo)
    if st != writeoffs.PROPOSED:
        return f"{at}: recorded; the write-off is already {writeoffs.STATUS_LABELS[st].lower()}"
    if (
        not can(actor, "writeoff.approve")
        or wo.proposed_by_id == actor.pk
        or _voted_against("writeoff", wo.pk, actor)
    ):
        return (
            f"{at}: recorded. The board adopted it; a board member other than the proposer "
            "approves it on the write-off page."
        )
    try:
        writeoffs.approve(wo, note=f"Approved by the board ({at})", actor=actor, request=request)
    except writeoffs.WriteOffError as exc:
        raise ValueError(str(exc)) from exc
    return f"{at}: approved; the charges are written off"


register(
    ApprovalSource(
        key="writeoff",
        kind="other",
        label="Write-off",
        pending=lambda: [],
        get=_writeoff_get,
        # Never the address: the item is private (a named owner's debt).
        title=lambda wo: f"Write-off #{wo.pk}: {format_cents(wo.total_cents)} of bad debt",
        motion=lambda wo: (
            f"Resolved, that the board approves write-off #{wo.pk}, "
            f"{format_cents(wo.total_cents)} of uncollectible charges "
            f"({wo.get_reason_display().lower()}; {wo.citation})."
        ),
        url=lambda wo: reverse("writeoff_detail", args=[wo.pk]),
        on_adopted=_writeoff_adopted,
        # Its home's owners and anyone on the deed of its account are recused (D65, D87).
        subject=lambda wo: wo,
        private_topic="collections",
        synced=False,
        waiting=_writeoff_waiting,
        status=writeoff_status,
        visible=_writeoff_visible,
    )
)

RECORD_KEYS = ("violation", "invoice", "disbursement", "approval_notice", "resale", "writeoff")


# --- "Put on the board agenda" from the record's own page ---------------------------------------


def _open_items(key: str, ids) -> dict:
    from governance.models import AgendaItem
    from governance.models_agenda import OPEN_STATES

    rows = (
        AgendaItem.objects.unscoped("put on the agenda: open items")
        .filter(source_key=key, source_id__in=list(ids), state__in=OPEN_STATES)
        .order_by("pk")
    )
    return {row.source_id: row for row in rows}


def _upcoming_meetings(private: bool) -> list:
    from django.utils import timezone

    from governance.models import Meeting, MeetingKind, MeetingStatus

    kinds = [MeetingKind.BOARD, MeetingKind.EXECUTIVE] if private else [MeetingKind.BOARD]
    return list(
        Meeting.objects.filter(
            kind__in=kinds, status=MeetingStatus.SCHEDULED, starts_at__gt=timezone.now()
        ).order_by("starts_at", "pk")[:6]
    )


def put_offers(user, key: str, objs) -> dict:
    """{record id: offer} for the records on a page: ``{"item": the open
    agenda item}`` once it is on the agenda, else ``{"url", "meetings"}``
    while it waits on the board and is not the user's own matter. Records
    with nothing to offer are left out. A fixed number of queries."""
    from core import conflicts
    from governance.agenda_sources import SOURCES

    objs = [o for o in objs if o is not None]
    if key not in RECORD_KEYS or not objs or not can(user, "agenda.prepare"):
        return {}
    source = SOURCES[key]
    if key == "approval_notice":
        _proposer_people(objs)
    items = _open_items(key, [o.pk for o in objs])
    waiting = {o.pk for o in source.waiting()}
    meetings: dict[bool, list] = {}
    out = {}
    for obj in objs:
        if obj.pk in items:
            out[obj.pk] = {"item": items[obj.pk]}
            continue
        subject = source.subject(obj)
        if obj.pk not in waiting or (subject is not None and conflicts.is_own(user, subject)):
            continue
        private = bool(source.topic_for(obj))
        if private not in meetings:
            meetings[private] = _upcoming_meetings(private) if can(user, "agenda.send") else []
        out[obj.pk] = {
            "url": reverse("agenda_source_put", args=[key, obj.pk]),
            "meetings": meetings[private],
            "private": private,
        }
    return out


def put_offer(user, key: str, obj) -> dict | None:
    return put_offers(user, key, [obj]).get(getattr(obj, "pk", None))


def put_on_agenda(key: str, pk: int, *, meeting_id=None, actor, request=None):
    """Put one waiting record on the board agenda (``agenda.prepare``: a
    board member or the manager) and, when a meeting is chosen, on that
    board meeting (``agenda.send``: the board), where the board decides it.
    Never one's own matter (D65). Returns the item; raises LookupError when
    the record is not the actor's to see (the page answers 404)."""
    from django.utils import timezone

    from core import conflicts
    from core.policy import require
    from governance import agenda
    from governance.agenda import AgendaError
    from governance.agenda_sources import SOURCES
    from governance.models import Meeting, MeetingKind

    require(actor, "agenda.prepare")
    source = SOURCES.get(key) if key in RECORD_KEYS else None
    obj = source.visible(actor, pk) if source is not None else None
    if obj is None:
        raise LookupError(key)
    subject = source.subject(obj)
    if subject is not None:
        conflicts.refuse(
            actor,
            subject,
            area="agenda",
            action="put_on_agenda",
            request=request,
            error=AgendaError,
        )
    meeting = None
    if meeting_id:
        # Checked before anything is proposed (E-2 of the 0.91.0 review): a
        # refusal leaves no orphan item on the agenda.
        require(actor, "agenda.send")
        meeting = Meeting.objects.filter(pk=meeting_id).first()
        if (
            meeting is None
            or meeting.kind not in (MeetingKind.BOARD, MeetingKind.EXECUTIVE)
            or timezone.now() >= meeting.starts_at
        ):
            raise AgendaError("Choose a board meeting that is still ahead.")
    existing = _open_items(key, [obj.pk]).get(obj.pk)
    if existing is None and obj.pk not in {o.pk for o in source.waiting()}:
        raise AgendaError("This is not waiting on the board now.")
    with agenda.asking():
        item = existing or agenda.propose(key, obj, actor=actor, request=request)
        if meeting is not None and item.meeting_id != meeting.pk:
            agenda.send_many_to_meeting([item.pk], meeting, actor=actor, request=request)
            item.refresh_from_db()
    return item
