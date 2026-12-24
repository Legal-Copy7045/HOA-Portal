"""Pack: a storm, an insurance claim and a capital project paid from reserves.

A storm brings down the trees in the common area behind a board member's
home. The manager records the claim; two contractors bid; the board decides
on the bids at a board meeting, the member whose home it touches recused
(left out of the vote by the portal, and refused when trying to record the
votes); the insurer's offer is accepted by the approvals the amount needs;
the board approves the capital project (reserve funding) and starts it; the
treasurer moves the money from the reserve account to checking, before the
bill counts against the operating fund; the contractor's invoice is approved
by two different board members (the same one twice, and the manager, are
refused); the insurer pays; the project and the claim close.

Checks: the decision left the recused member out, nobody voted for them and
another member recorded it; the invoice has two different approvers, neither
the person who entered it; both sides of the reserve transfer are coded as a
transfer; the insurer's payment equals the accepted offer and is in the
books; at the end the project is complete and the claim closed.
"""

from __future__ import annotations

import datetime

from django.utils import timezone

from core.scoping import system_access
from operations.demo_files import attach_sample_invoice
from regression.simulation.scenario.money import SKIP, _vendor
from regression.simulation.scenario.packs import day_of, ensure_owner_on_board

NAME = "claim_and_project"
TITLE = "Insurance claim and capital project"
PREFERRED = 12
SPAN = 2
D = datetime.timedelta
BID_WIN = ("Pond Pros (sim)", 1_640_000)
BID_LOSE = ("Greenway Lawn (sim)", 1_790_000)
OFFER = 1_450_000


def plan(sc, st, day, rng):
    ev = sc.ev
    out = []
    steps = [
        (0, 2, "claim_recorded", _claim, 10, {}),
        (0, 3, "bids_on_the_agenda", _bids, 11, {}),
        (0, 6, "probe_recused_records_votes", _probe_recused, 19, {"probe": True}),
        (0, 6, "bid_decided", _decide, 20, {}),
        (0, 8, "offer_accepted", _offer, 10, {}),
        (0, 9, "project_approved", _project, 19, {}),
        (0, 10, "reserve_transfer", _transfer, 12, {"audit": False}),
        (0, 12, "transfer_coded", _code_transfer, 16, {}),
        (0, 12, "invoice_entered", _invoice, 11, {}),
        (0, 12, "invoice_first_approval", _approve_first, 18, {}),
        (0, 13, "probe_same_approver_twice", _probe_twice, 18, {"probe": True}),
        (0, 14, "invoice_second_approval", _approve_second, 18, {}),
        (0, 20, "insurer_pays", _insurer_pays, 10, {}),
        (0, 23, "insurer_payment_coded", _code_insurer, 16, {}),
        (1, 5, "project_and_claim_closed", _close, 19, {}),
    ]
    for m, d, kind, fn, hour, kw in steps:
        if day_of(st, sc, day, m, d):
            out.append(ev(kind, day, hour, fn(sc, st), area="projects", **kw))
    return out


def _get(path, pk):
    from django.apps import apps

    model = apps.get_model(path)
    with system_access("simulation lookup"):
        mgr = model.objects
        qs = mgr.unscoped("simulation") if hasattr(mgr, "unscoped") else mgr.all()
        return qs.get(pk=pk)


def _member(sc, st):
    return next((u for u in sc.world.board if u.pk == st.notes["member"]), None)


def _others(sc, st):
    return [u for u in sc.world.board if u.pk != st.notes.get("member")]


def _claim(sc, st):
    def run():
        from operations import insurance_claims as ic

        member, home = ensure_owner_on_board(sc, st)
        if member is None:
            raise RuntimeError("no board member who owns a home")
        st.notes.update(member=member.pk, member_person=member.person.pk, lot_id=home.lot_id)
        today = timezone.localdate()
        claim = ic.create(
            actor=sc.world.manager,
            carrier="Example Mutual Insurance (sim)",
            policy_number="SIM-0001",
            incident_on=today - D(days=1),
            discovered_on=today - D(days=1),
            description=f"Storm: trees down in the common area behind lot {home.number} (simulation).",
            location="Common area (fictional)",
            estimate_cents=1_800_000,
            deductible_cents=250_000,
        )
        ic.change_state(claim, "review", actor=sc.world.manager)
        st.notes["claim"] = claim.pk
        return f"claim {claim.pk}"

    return run


def _bids(sc, st):
    def run():
        from community.models import Lot
        from core.money import format_cents
        from governance import agenda
        from governance import services as gov

        mtg = gov.create_meeting(
            title="Board meeting: storm repairs (sim)",
            kind="board",
            starts_at=timezone.now() + D(days=3),
            location="Community room (fictional)",
            agenda="1. Storm repair bids",
            actor=sc.world.manager or _others(sc, st)[0],
        )
        with system_access("simulation lookup"):
            lot = Lot.objects.get(pk=st.notes["lot_id"])
        item = agenda.add_item(
            title="Storm repair bids (sim)",
            description=(
                f"Bids: {BID_WIN[0]} {format_cents(BID_WIN[1])}; "
                f"{BID_LOSE[0]} {format_cents(BID_LOSE[1])}. The work touches the fence "
                "of a board member's home."
            ),
            kind="other",
            meeting=mtg,
            needs_decision=True,
            motion_text=(
                f"Resolved, that the board accepts the bid of {BID_WIN[0]} for "
                f"{format_cents(BID_WIN[1])} to repair the storm damage."
            ),
            subject_lot=lot,
            actor=sc.world.manager or _others(sc, st)[0],
        )
        st.notes.update(item=item.pk, meeting=mtg.pk)
        return f"agenda item {item.pk}"

    return run


def _votes(item):
    from governance import agenda

    eligible, _excluded = agenda.voters(item)
    return {p.pk: "approve" for p in eligible}


def _probe_recused(sc, st):
    def run():
        from governance import agenda

        item = _get("governance.AgendaItem", st.notes["item"])
        member = _member(sc, st)
        if member is None:
            raise PermissionError("no longer on the board")
        agenda.record_meeting_votes(item, votes=_votes(item), actor=member)

    return run


def _decide(sc, st):
    def run():
        from governance import agenda

        item = _get("governance.AgendaItem", st.notes["item"])
        recorder = _others(sc, st)[0]
        item = agenda.record_meeting_votes(item, votes=_votes(item), actor=recorder)
        st.notes["recorder"] = recorder.pk
        return f"item {item.pk} {item.state}"

    return run


def _offer(sc, st):
    def run():
        from operations import insurance_claims as ic

        claim = _get("operations.InsuranceClaim", st.notes["claim"])
        offer = ic.record_offer(
            claim, amount_cents=OFFER, note="Adjuster's offer (simulation)", actor=sc.world.manager
        )
        others = _others(sc, st)
        for actor in others[: ic.approvals_needed(OFFER)]:
            ic.approve_offer(offer, actor=actor)
        ic.record_money(
            claim,
            kind="expected",
            amount_cents=OFFER,
            on=timezone.localdate() + D(days=12),
            reference="SIM-CLM-2",
            actor=sc.world.manager,
        )
        return f"offer {OFFER} accepted"

    return run


def _project(sc, st):
    def run():
        from operations import capital_projects as cp

        p = cp.create(
            title="Storm repairs, common area (sim)",
            budget_cents=BID_WIN[1],
            funding="reserve",
            description="Tree removal and fence repair after the storm (simulation).",
            actor=sc.world.manager,
        )
        cp.ask_approval(
            p, resolution_ref="Board decision on the bids (simulation)", actor=sc.world.manager
        )
        for actor in _others(sc, st)[: cp.approvals_needed(p.budget_cents)]:
            cp.approve(p, actor=actor)
        p.refresh_from_db()
        cp.change_state(p, "start", actor=_others(sc, st)[0])
        st.notes["project"] = p.pk
        return f"project {p.pk}"

    return run


def _invoice(sc, st):
    def run():
        from operations import capital_projects as cp
        from operations import services as ops
        from regression.simulation.scenario import setup

        today = timezone.localdate()
        inv = ops.create_invoice(
            vendor=_vendor(BID_WIN[0]),
            number=f"STORM-{today:%y%m%d}",
            invoice_date=today,
            amount_cents=BID_WIN[1],
            category=setup._cats()["5800"],
            description="Storm repairs, common area (simulation)",
            actor=sc.world.manager,
        )
        attach_sample_invoice(inv, sc.world.manager)
        ops.INVOICE.apply(inv, "submit", actor=sc.world.manager)
        p = _get("operations.CapitalProject", st.notes["project"])
        cp.link(p, kind="invoice", object_id=inv.pk, committed_cents=0, actor=sc.world.manager)
        st.notes["invoice"] = inv.pk
        # The base scenario's approval rounds leave it to the pack.
        sc.notes.setdefault("held_invoices", set()).add(inv.pk)
        return f"invoice {inv.pk}"

    return run


def _approve_first(sc, st):
    def run():
        from operations import services as ops

        inv = _get("operations.Invoice", st.notes["invoice"])
        first = _others(sc, st)[0]
        ops.approve(inv, note="First approval (simulation)", actor=first)
        st.notes["first_approver"] = first.pk

    return run


def _probe_twice(sc, st):
    def run():
        from operations import services as ops

        inv = _get("operations.Invoice", st.notes["invoice"])
        first = next(u for u in sc.world.board if u.pk == st.notes["first_approver"])
        ops.approve(inv, note="Again (must be refused)", actor=first)

    return run


def _approve_second(sc, st):
    def run():
        from operations import services as ops

        inv = _get("operations.Invoice", st.notes["invoice"])
        if inv.state != "pending_approval":
            return SKIP
        second = next(u for u in _others(sc, st) if u.pk != st.notes["first_approver"])
        ops.approve(inv, note="Second approval (simulation)", actor=second)
        sc.notes.get("held_invoices", set()).discard(inv.pk)

    return run


def _transfer(sc, st):
    def run():
        bank = sc.fakes.bank
        today = timezone.localdate()
        bank.post(bank.reserve, today, -BID_WIN[1], "ONLINE TRANSFER TO CHECKING SIM", "transfer")
        bank.post(bank.operating, today, BID_WIN[1], "TRANSFER FROM SAVINGS SIM", "transfer")
        return "reserve to checking"

    return run


def _code(sc, texts, key, memo):
    from ledger.books import coding, funds

    actor = sc.world.board[1] if len(sc.world.board) > 1 else sc.world.board[0]
    with system_access("simulation lookup"):
        lines = [
            x for x in coding.unhandled_lines() if any(t in (x.description or "") for t in texts)
        ]
    cats = {c.key: c for c in funds.active_categories()}
    for line in lines:
        coding.code_line(line, cats[key], actor=actor, memo=memo)
    return lines


def _code_transfer(sc, st):
    def run():
        lines = _code(
            sc,
            ("TRANSFER TO CHECKING SIM", "TRANSFER FROM SAVINGS SIM"),
            "transfer",
            "Reserve funds for the storm repairs (simulation)",
        )
        st.notes["transfer_lines"] = [x.pk for x in lines]
        return f"{len(lines)} line(s) coded" if lines else SKIP

    return run


def _insurer_pays(sc, st):
    def run():
        from operations import insurance_claims as ic

        claim = _get("operations.InsuranceClaim", st.notes["claim"])
        today = timezone.localdate()
        ic.record_money(
            claim,
            kind="received",
            amount_cents=OFFER,
            on=today,
            reference="SIM-CLM-2",
            actor=sc.world.manager,
        )
        bank = sc.fakes.bank
        bank.post(bank.operating, today, OFFER, "INSURANCE CLAIM PAYMENT SIM", "deposit")
        return f"received {OFFER}"

    return run


def _code_insurer(sc, st):
    def run():
        lines = _code(
            sc, ("INSURANCE CLAIM PAYMENT SIM",), "other_income", "Storm claim (simulation)"
        )
        st.notes["insurer_lines"] = [x.pk for x in lines]
        return f"{len(lines)} line(s) coded" if lines else SKIP

    return run


def _close(sc, st):
    def run():
        from operations import capital_projects as cp
        from operations import insurance_claims as ic

        p = _get("operations.CapitalProject", st.notes["project"])
        cp.change_state(p, "complete", actor=_others(sc, st)[0], note="Repairs done (simulation)")
        claim = _get("operations.InsuranceClaim", st.notes["claim"])
        ic.change_state(claim, "close", actor=_others(sc, st)[0], note="Paid in full (simulation)")

    return run


# --- checks --------------------------------------------------------------------------------


def checks(sc, st, today, final):
    out = {}
    n = st.notes
    if "recorder" in n:
        out["recusal_on_the_decision"] = _recusal(n)
    if "invoice" in n:
        out["invoice_two_person"] = _two_person(sc, n)
    if "transfer_lines" in n:
        out["reserve_transfer_both_sides"] = _transfer_ok(n)
    if "insurer_lines" in n:
        out["insurer_payment_in_books"] = _insurer_ok(n)
    if final:
        out["project_and_claim_closed"] = _closed(n)
    return out


def _recusal(n) -> list[str]:
    from governance.models_agenda import BoardDecision, BoardVote

    out = []
    decisions = list(BoardDecision.objects.filter(item_id=n["item"]).select_related("result"))
    if not decisions:
        return [f"agenda item #{n['item']} has no decision"]
    for d in decisions:
        if n["member_person"] not in (d.excluded or []):
            out.append(f"decision #{d.pk} did not leave the recused member out")
        if n["member_person"] in (d.eligible or []):
            out.append(f"decision #{d.pk} counts the recused member as eligible")
        if (
            BoardVote.objects.unscoped("test")
            .filter(decision=d, person_id=n["member_person"])
            .exists()
        ):
            out.append(f"decision #{d.pk} records a vote for the recused member")
        if d.sent_by_id == n["member"]:
            out.append(f"decision #{d.pk} recorded by the recused member")
    if not any(getattr(d, "result", None) and d.result.outcome == "adopted" for d in decisions):
        out.append(f"agenda item #{n['item']}: the bid was not adopted")
    return out


def _two_person(sc, n) -> list[str]:
    from operations.models import Invoice, InvoiceApproval

    inv = Invoice.objects.get(pk=n["invoice"])
    approvals = list(InvoiceApproval.objects.filter(invoice=inv, decision="approve"))
    people = {a.approver_id for a in approvals}
    out = []
    if len(people) != len(approvals):
        out.append(f"invoice #{inv.pk}: one person approved twice")
    entered = getattr(inv, "entered_by_id", None)
    if entered in people:
        out.append(f"invoice #{inv.pk} approved by the person who entered it")
    if sc.world.manager is not None and sc.world.manager.pk in people:
        out.append(f"invoice #{inv.pk} approved by the manager")
    if inv.state != "pending_approval" and len(people) < 2:
        out.append(f"invoice #{inv.pk} is {inv.state} with {len(people)} approver(s)")
    return out


def _transfer_ok(n) -> list[str]:
    from ledger.books import coding
    from ledger.books.models import GLEntry

    handled = coding.handled_line_ids()
    ids = n["transfer_lines"]
    out = []
    if len(ids) != 2:
        out.append(f"{len(ids)} side(s) of the reserve transfer coded, not 2")
    for pk in ids:
        if pk not in handled:
            out.append(f"bank line #{pk} of the transfer is not handled")
    coded = set(
        GLEntry.objects.filter(transaction_id__in=ids).values_list("transaction_id", flat=True)
    )
    if coded != set(ids):
        out.append("a side of the transfer has no books entry")
    return out


def _insurer_ok(n) -> list[str]:
    from django.db.models import Sum

    from operations.models_options import InsuranceMoney

    got = (
        InsuranceMoney.objects.filter(claim_id=n["claim"], kind="received").aggregate(
            s=Sum("amount_cents")
        )["s"]
        or 0
    )
    out = [] if got == OFFER else [f"claim #{n['claim']}: received {got}, accepted {OFFER}"]
    if len(n["insurer_lines"]) != 1:
        out.append(f"{len(n['insurer_lines'])} bank line(s) of the insurer's payment coded")
    return out


def _closed(n) -> list[str]:
    from operations.models_options import CapitalProject, InsuranceClaim

    out = []
    if "project" in n and CapitalProject.objects.get(pk=n["project"]).state != "completed":
        out.append(f"capital project #{n['project']} not complete")
    if "claim" in n and InsuranceClaim.objects.get(pk=n["claim"]).state != "closed":
        out.append(f"insurance claim #{n['claim']} not closed")
    if "project" not in n:
        out.append("no capital project")
    return out
