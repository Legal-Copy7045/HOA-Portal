"""Pack: a special assessment adopted by the owners' vote, billed, with some
owners on payment plans, one of which defaults.

A special owners' meeting and a formal secret vote whose question names the
assessment and its amount; owners vote; once the vote has closed the board
levies it under a resolution, linked to the vote (the governing rule's
citation is recorded with it), in three installments, and sends the notice.
Three homes stop paying; at the first installment the board opens their
collection cases and prepares a payment plan for each (approved by another
board member, agreed by the owner). Two keep their plans, and keep up with
the new charges, until the plans end; the third pays the first installment
only and its plan defaults (the daily plan check).

Checks: the levy has its closed, approving vote, a resolution and the rule's
citation; every installment due is billed once to every home with a share;
plans are prepared and approved by two people, on the home's current
account; no late fee while a plan is current; at the end two plans
completed and one defaulted.
"""

from __future__ import annotations

import datetime

from django.utils import timezone

from core.scoping import system_access
from regression.simulation.scenario.money import SKIP, _lot, due_now
from regression.simulation.scenario.packs import day_of

NAME = "special_assessment_plans"
TITLE = "Special assessment with payment plans"
PREFERRED = 11
SPAN = 5
D = datetime.timedelta
TITLE_SA = "Pond dredging (sim)"
SHARE = 30_000  # per home


def plan(sc, st, day, rng):
    ev = sc.ev
    out = []
    if day_of(st, sc, day, 0, 1):
        out.append(ev("vote_called", day, 19, _vote(sc, st), area="governance"))
    for d, share in ((3, 0.45), (6, 0.25)):
        if day_of(st, sc, day, 0, d):
            out.append(ev("votes_cast", day, 20, _cast(sc, st, rng, share), area="governance"))
    if day_of(st, sc, day, 0, 13):
        out.append(ev("levied", day, 18, _levy(sc, st), area="money"))
    if day_of(st, sc, day, 0, 14):
        out.append(ev("homes_stop_paying", day, 9, _stop(sc, st), audit=False))
    if day_of(st, sc, day, 1, 20):
        out.append(ev("plans_agreed", day, 13, _plans(sc, st), area="money"))
    if st.month(sc, day) in (1, 2, 3, 4) and day.day == 25:
        out.append(ev("plan_payments", day, 10, _pay(sc, st), area="money"))
    return out


def _vote(sc, st):
    def run():
        from core.money import format_cents
        from governance import services as gov

        total = SHARE * len(sc.world.homes)
        b = sc.world.board
        mtg = gov.create_meeting(
            title="Special owners' meeting: pond dredging (sim)",
            kind="special",
            starts_at=timezone.now() + D(days=14),
            location="Community room (fictional)",
            agenda="1. Special assessment for pond dredging",
            actor=b[-1],
        )
        gov.send_notice(mtg, actor=b[-1], approver=list(b))
        vote = gov.create_vote(
            title=f"Approve the special assessment {TITLE_SA} of {format_cents(total)}",
            kind="formal",
            options=["Approve", "Reject"],
            secret=True,
            meeting=mtg,
            opens_at=timezone.now() + D(hours=1),
            closes_at=timezone.now() + D(days=10),
            actor=b[0],
        )
        gov.open_vote(vote, actor=b[0])
        st.notes.update(vote=vote.pk, total=total)
        return f"vote {vote.pk}"

    return run


def _cast(sc, st, rng, share):
    homes = [h for h in sc.world.owner_homes() if h.owners]
    voters = [h for h in homes if rng.random() < share]
    picks = [rng.random() < 0.8 for _ in voters]

    def run():
        from governance import services as gov
        from governance.models import Vote

        with system_access("simulation lookup"):
            vote = Vote.objects.get(pk=st.notes["vote"])
        options = list(vote.options.all())
        n = 0
        for h, yes in zip(voters, picks, strict=True):
            user = h.owners[0]
            choices = gov.ballot_choices_for(vote, user)
            if h.lot_id not in {lot.pk for lot in choices["lots"]}:
                continue
            gov.cast_ballot(
                vote, option_id=(options[0] if yes else options[1]).pk, lot_id=h.lot_id, actor=user
            )
            n += 1
        return f"{n} ballot(s)" if n else SKIP

    return run


def _levy(sc, st):
    def run():
        from governance.models import Vote
        from ledger import special_assessments as sa

        with system_access("simulation lookup"):
            vote = Vote.objects.get(pk=st.notes["vote"])
        today = timezone.localdate()
        first = (today.replace(day=1) + D(days=32)).replace(day=1)
        dues = [first]
        for _ in range(2):
            dues.append((dues[-1] + D(days=32)).replace(day=1))
        levy = sa.levy(
            title=TITLE_SA,
            purpose="Dredge the stormwater pond (simulation).",
            total_cents=st.notes["total"],
            due_dates=dues,
            fund="reserve",
            resolution_ref="Resolution SA-2 (simulation)",
            vote=vote,
            actor=sc.world.board[0],
        )
        sa.send_notice(levy, actor=sc.world.board[0], approver=list(sc.world.board))
        st.notes["levy"] = levy.pk
        return f"levied {levy.total_cents} in 3 installments"

    return run


def _stop(sc, st):
    def run():
        homes = [sc.packs.claim_home(("on_time", "online"), offset=6) for _ in range(3)]
        homes = [h for h in homes if h is not None]
        for h in homes:
            h.profile = "pack"
        st.notes["homes"] = [h.number for h in homes]
        return f"{len(homes)} homes stop paying"

    return run


def _plans(sc, st):
    def run():
        from ledger import payment_plans
        from ledger import services as ledger

        today = timezone.localdate()
        w = sc.world
        st.notes["plans"] = {}
        for number in st.notes.get("homes", []):
            home = w.homes[number]
            lot = _lot(home)
            staff = w.staff_for(lot)
            case = ledger.open_case(
                lot=lot, notes="Special assessment unpaid (simulation)", actor=staff
            )
            _c, total, _acct = payment_plans.covered_charges(case)
            preparer = w.manager or staff
            p = payment_plans.prepare(
                case,
                installments=payment_plans.even_installments(total, 3, today + D(days=5)),
                start_on=today,
                note="Agreed by phone (simulation).",
                actor=preparer,
            )
            approver = w.staff_for(lot, not_users={preparer})
            payment_plans.approve(p, note="Approved (simulation)", actor=approver)
            payment_plans.acknowledge(p, actor=home.owners[0])
            st.notes["plans"][str(number)] = p.pk
        return f"{len(st.notes['plans'])} plans"

    return run


def _pay(sc, st):
    def run():
        from ledger import payment_plans
        from ledger import services as ledger
        from ledger.models import PaymentPlan

        today = timezone.localdate()
        paid = 0
        for i, (number, pk) in enumerate(sorted(st.notes.get("plans", {}).items())):
            home = sc.world.homes[int(number)]
            with system_access("simulation lookup"):
                p = PaymentPlan.objects.get(pk=pk)
            if payment_plans.status(p) != "active":
                continue
            defaulter = i == 2
            if defaulter and payment_plans.toward_plan(p, today) > 0:
                continue  # paid the first installment only
            rows = [
                r
                for r in payment_plans.schedule(p, today)
                if r["installment"].due_on <= today + D(days=5)
            ]
            due_plan = (rows[-1]["cumulative_cents"] if rows else 0) - payment_plans.toward_plan(
                p, today
            )
            left = p.total_cents - payment_plans.toward_plan(p, today)
            new = 0 if defaulter else max(0, due_now(home, today) - left)
            amount = max(0, due_plan) + new
            if amount <= 0:
                continue
            ledger.record_payment(
                lot=_lot(home),
                amount_cents=amount,
                received_on=today,
                reference=f"SAPLAN{pk}-{today:%m%d}",
                actor=sc.world.manager,
            )
            paid += 1
        return f"{paid} payment(s)" if paid else SKIP

    return run


# --- checks --------------------------------------------------------------------------------


def checks(sc, st, today, final):
    out = {}
    if "levy" in st.notes:
        out["levy_has_vote_and_citation"] = _levy_ok(st)
        out["installments_billed_once"] = _billed(st, today)
    if st.notes.get("plans"):
        out["plans_two_person_current_account"] = _plans_ok(st)
        out["no_late_fee_while_plan_kept"] = _late_fees(st)
    if final:
        out["plans_ended"] = _ended(st)
    return out


def _levy_ok(st) -> list[str]:
    from community.rules import rule
    from ledger import special_assessments as sa
    from ledger.models_finance_gaps import SpecialAssessment

    s = SpecialAssessment.objects.get(pk=st.notes["levy"])
    out = []
    if s.vote_id is None or s.vote.status != "closed":
        out.append(f"special assessment #{s.pk} has no closed vote")
    else:
        problem = sa.vote_approval_problem(
            s.vote,
            title=s.title,
            total_cents=s.total_cents,
            percent=rule("special_assessment.vote_percent"),
        )
        if problem:
            out.append(f"special assessment #{s.pk}: {problem}")
    if not s.resolution_ref and s.resolution_id is None:
        out.append(f"special assessment #{s.pk} has no resolution")
    if not s.rule_citation:
        out.append(f"special assessment #{s.pk} records no rule citation")
    return out


def _billed(st, today) -> list[str]:
    from ledger.models_finance_gaps import (
        SpecialAssessment,
        SpecialAssessmentCharge,
        SpecialAssessmentInstallment,
        SpecialAssessmentShare,
    )

    s = SpecialAssessment.objects.get(pk=st.notes["levy"])
    shares = {x.lot_id: x.amount_cents for x in SpecialAssessmentShare.objects.filter(assessment=s)}
    out = []
    if sum(shares.values()) != s.total_cents:
        out.append(f"shares add up to {sum(shares.values())}, not {s.total_cents}")
    for inst in SpecialAssessmentInstallment.objects.filter(assessment=s, due_on__lte=today):
        rows = list(
            SpecialAssessmentCharge.objects.unscoped("simulation")
            .filter(installment=inst)
            .select_related("entry")
        )
        lots = [r.lot_id for r in rows]
        if len(lots) != len(set(lots)):
            out.append(f"installment {inst.number} billed twice to a home")
        missing = set(shares) - set(lots)
        if missing:
            out.append(f"installment {inst.number} not billed to {len(missing)} home(s)")
        if any(r.entry.kind != "special_assess" for r in rows):
            out.append(f"installment {inst.number} billed as another kind")
    return out


def _plan_rows(st):
    from ledger.models import PaymentPlan

    return [(int(n), PaymentPlan.objects.get(pk=pk)) for n, pk in sorted(st.notes["plans"].items())]


def _plans_ok(st) -> list[str]:
    from ledger.models_finance_gaps import PaymentPlanEvent

    out = []
    for number, p in _plan_rows(st):
        approved = PaymentPlanEvent.objects.filter(plan=p, kind="approved").first()
        if approved is None:
            out.append(f"plan #{p.pk} (lot {number}) never approved")
        elif approved.by_id == p.prepared_by_id:
            out.append(f"plan #{p.pk} approved by the person who prepared it")
        from ledger import accounts

        if p.account_id != accounts.account_on(p.lot_id, p.start_on):
            out.append(f"plan #{p.pk} is not on the home's account of its start")
    return out


def _late_fees(st) -> list[str]:
    from ledger import payment_plans
    from ledger.models import LedgerEntry
    from ledger.models_finance_gaps import PaymentPlanEvent

    out = []
    for number, p in _plan_rows(st):
        if not p.suspend_late_fees:
            continue
        approved = PaymentPlanEvent.objects.filter(plan=p, kind="approved").first()
        if approved is None:
            continue
        ended = (
            PaymentPlanEvent.objects.filter(
                plan=p, kind__in=["defaulted", "completed", "cancelled"]
            )
            .order_by("created_at")
            .first()
        )
        start = timezone.localtime(approved.created_at).date()
        end = timezone.localtime(ended.created_at).date() if ended else timezone.localdate()
        fees = LedgerEntry.objects.unscoped("simulation").filter(
            lot_id=p.lot_id,
            account_id=p.account_id,
            kind="late_fee",
            posted_on__gt=start,
            posted_on__lt=end,
            reverses__isnull=True,
        )
        for fee in fees:
            # A fee is fine once an installment was missed (the plan is not kept then).
            rows = payment_plans.schedule(p, fee.posted_on)
            if not any(r["status"] == "missed" for r in rows):
                out.append(f"lot {number}: late fee #{fee.pk} while its plan #{p.pk} was kept")
                break
    return out


def _ended(st) -> list[str]:
    from ledger import payment_plans

    if not st.notes.get("plans"):
        return ["no payment plan was agreed"]
    got = [payment_plans.status(p) for _n, p in _plan_rows(st)]
    want = ["completed", "completed", "defaulted"][: len(got)]
    if sorted(got) != sorted(want):
        return [f"plans ended {got}, expected {want}"]
    return []
