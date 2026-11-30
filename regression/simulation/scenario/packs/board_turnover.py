"""Pack: a board member's term ends mid-year.

The board seats an owner for a short term ending on the 20th of the month
(proposed by one member, approved by another) and records them as vice
president. While serving they give the first of the two approvals an
invoice needs, and try a staff step on their own home (refused). The day
after the term ends another member records the end of the seat; the office
ends with it. The next day the former member tries to approve an invoice
(refused), and a serving member gives the invoice they had approved its
second approval.

Checks: the seat ends the day after the term's last day and the office with
it; from then the former member has no board permission and no office; the
approval they gave while serving still counts and the invoice is approved
with it; no step of theirs as staff touched their own home.
"""

from __future__ import annotations

import datetime

from django.utils import timezone

from core.scoping import system_access
from operations.demo_files import attach_sample_invoice
from regression.simulation.scenario.money import SKIP, _lot, _vendor
from regression.simulation.scenario.packs import day_of

NAME = "board_turnover"
TITLE = "Board turnover mid-year"
PREFERRED = 8
SPAN = 1
D = datetime.timedelta
TERM_LAST_DAY = 20
INVOICE_CENTS = 960_000


def plan(sc, st, day, rng):
    ev = sc.ev
    out = []
    steps = [
        (1, "member_seated", _seat, 19, {}),
        (7, "invoice_entered", _invoice("first"), 11, {}),
        (8, "member_first_approval", _first_approval, 18, {}),
        (9, "probe_member_charges_own_home", _probe_own, 11, {"probe": True}),
        (TERM_LAST_DAY + 1, "second_invoice_entered", _invoice("second"), 8, {}),
        (TERM_LAST_DAY + 1, "seat_ended_on_time", _end, 9, {}),
        (TERM_LAST_DAY + 1, "probe_former_member_approves", _probe_former, 10, {"probe": True}),
        (TERM_LAST_DAY + 2, "second_approval", _second_approval, 18, {}),
    ]
    for d, kind, fn, hour, kw in steps:
        if day_of(st, sc, day, 0, d):
            out.append(ev(kind, day, hour, fn(sc, st), area="governance", **kw))
    return out


def _user(pk):
    from django.contrib.auth import get_user_model

    return get_user_model().objects.get(pk=pk)


def _seat(sc, st):
    def run():
        from community import services
        from community.models import BoardSeatNomination, OfficeHolding

        home = sc.packs.claim_home(("on_time", "online"), offset=9)
        if home is None or len(sc.world.board) < 2:
            raise RuntimeError("no home or board for the pack")
        person = home.people[0]
        today = timezone.localdate()
        term_end = today.replace(day=TERM_LAST_DAY)
        b0, b1 = sc.world.board[0], sc.world.board[1]
        kind, obj = services.propose_board_seat(
            person=person,
            seat_type="owner_elected",
            term_start=today,
            term_end=term_end,
            citation="Appointed for the rest of a term (Bylaws, simulation)",
            actor=b0,
        )
        if kind == "proposed":
            with system_access("simulation lookup"):
                nom = BoardSeatNomination.objects.get(pk=obj.pk)
            services.decide_seat_nomination(nom, approve=True, actor=b1)
        with system_access("simulation lookup"):
            held = set(OfficeHolding.objects.active().values_list("office", flat=True))
        if "vice_president" not in held:
            services.record_office(
                person=person, office="vice_president", start_date=today, actor=b1
            )
        sc.world.refresh()
        st.notes.update(
            member_user=home.owners[0].pk,
            member_person=person.pk,
            lot=home.number,
            term_end=term_end.isoformat(),
        )
        return f"lot {home.number}'s owner seated to {term_end}"

    return run


def _invoice(which):
    def make(sc, st):
        def run():
            from operations import services as ops
            from regression.simulation.scenario import setup

            today = timezone.localdate()
            inv = ops.create_invoice(
                vendor=_vendor("Pond Pros (sim)"),
                number=f"TURN-{which[:1].upper()}-{today:%y%m%d}",
                invoice_date=today,
                amount_cents=INVOICE_CENTS + (0 if which == "first" else 4_000),
                category=setup._cats()["5100"],
                description=f"Pond aerator ({which}, simulation)",
                actor=sc.world.manager,
            )
            attach_sample_invoice(inv, sc.world.manager)
            ops.INVOICE.apply(inv, "submit", actor=sc.world.manager)
            # The base scenario's approval rounds leave these to the pack.
            sc.notes.setdefault("held_invoices", set()).add(inv.pk)
            st.notes[f"invoice_{which}"] = inv.pk
            st.notes[f"invoice_{which}_needs"] = ops.approvals_required(inv)
            return f"invoice {inv.pk}"

        return run

    return make


def _first_approval(sc, st):
    def run():
        from operations import services as ops
        from operations.models import Invoice

        with system_access("simulation lookup"):
            inv = Invoice.objects.get(pk=st.notes["invoice_first"])
        ops.approve(inv, note="First approval (simulation)", actor=_user(st.notes["member_user"]))

    return run


def _probe_own(sc, st):
    def run():
        from ledger import services as ledger

        home = sc.world.homes[st.notes["lot"]]
        ledger.post_charge(
            lot=_lot(home),
            kind="resale_fee",
            amount_cents=100,
            description="Own home (probe)",
            actor=_user(st.notes["member_user"]),
        )

    return run


def _end(sc, st):
    def run():
        from community import services
        from community.models import BoardSeat

        with system_access("simulation lookup"):
            seat = BoardSeat.objects.active().get(person_id=st.notes["member_person"])
        actor = next(u for u in sc.world.board if u.pk != st.notes["member_user"])
        last = datetime.date.fromisoformat(st.notes["term_end"])
        services.end_board_seat(seat, reason="term_expired", ended_on=last + D(days=1), actor=actor)
        sc.world.refresh()
        st.notes["ended"] = True
        return "seat ended"

    return run


def _probe_former(sc, st):
    def run():
        from operations import services as ops
        from operations.models import Invoice

        with system_access("simulation lookup"):
            inv = Invoice.objects.get(pk=st.notes["invoice_second"])
        ops.approve(
            inv, note="After the term (must be refused)", actor=_user(st.notes["member_user"])
        )

    return run


def _second_approval(sc, st):
    def run():
        from operations import services as ops
        from operations.models import Invoice

        with system_access("simulation lookup"):
            inv = Invoice.objects.get(pk=st.notes["invoice_first"])
        sc.notes.get("held_invoices", set()).difference_update(
            {st.notes["invoice_first"], st.notes.get("invoice_second")}
        )
        if inv.state != "pending_approval":
            return SKIP
        actor = sc.world.staff_for(inv, not_users={_user(st.notes["member_user"])})
        ops.approve(inv, note="Second approval (simulation)", actor=actor)
        return "approved"

    return run


# --- checks --------------------------------------------------------------------------------


def checks(sc, st, today, final):
    n = st.notes
    out = {}
    if "member_person" not in n:
        return {"member_seated": ["the member was never seated"]} if final else {}
    last = datetime.date.fromisoformat(n["term_end"])
    if today > last:
        out["seat_and_office_end_on_time"] = _ended(n, last)
        out["former_member_has_no_board_powers"] = _powers(n)
    if "invoice_first" in n and today > last + D(days=1):
        out["approval_made_while_serving_stays_valid"] = _approval(n)
    return out


def _ended(n, last) -> list[str]:
    from community.models import BoardSeat, OfficeHolding

    out = []
    seats = list(BoardSeat.objects.filter(person_id=n["member_person"]))
    if not seats:
        return ["no seat recorded"]
    for s in seats:
        if s.ended_on is None:
            out.append(f"seat #{s.pk} still open after the term ended on {last}")
        elif s.ended_on > last + D(days=1):
            out.append(f"seat #{s.pk} ended on {s.ended_on}, the term's last day was {last}")
    for h in OfficeHolding.objects.filter(person_id=n["member_person"]):
        seat_end = max((s.ended_on for s in seats if s.ended_on), default=None)
        if h.end_date is None or (seat_end and h.end_date > seat_end):
            out.append(f"office #{h.pk} outlived the seat")
    return out


def _powers(n) -> list[str]:
    from core import policy

    user = _user(n["member_user"])
    out = []
    for perm in ("invoice.approve", "seat.manage", "agenda.decide", "ledger.manage"):
        if policy.can(user, perm):
            out.append(f"the former member still has {perm}")
    return out


def _approval(n) -> list[str]:
    from operations import services as ops
    from operations.models import Invoice

    inv = Invoice.objects.get(pk=n["invoice_first"])
    out = []
    who = ops.approvers(inv)
    if n["member_user"] not in who:
        out.append(f"invoice #{inv.pk}: the approval given while serving is gone")
    if n.get("invoice_first_needs", 0) < 2:
        out.append(f"invoice #{inv.pk} needed {n.get('invoice_first_needs')} approval(s), not 2")
    if inv.state == "pending_approval":
        out.append(f"invoice #{inv.pk} still pending after its second approval")
    elif len(who) < 2:
        out.append(f"invoice #{inv.pk} is {inv.state} with {len(who)} approver(s)")
    return out
