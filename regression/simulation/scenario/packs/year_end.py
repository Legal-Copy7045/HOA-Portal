"""Pack: the year end.

In December the board adopts next year's budget at an open board meeting
(the draft balanced, sent from the board's agenda to the meeting, the votes
recorded there; owners were sent the proposed budget first). In January the
books close December and the fiscal year by themselves, the portal proposes
the year-end reserve sweep, owners read the year's finance summary and the
treasurer produces the tax worksheet.

Checks: next year's budget is adopted, before the year starts, by a decision
at an open (not executive) board meeting on a public item; the fiscal year
closes in January; a sweep is proposed once the year closed (or the portal
says why not) and its working ends with its amount; the owners' finance
summary of the year opens for an owner and names no home's account; the
1120-H worksheet is produced and the association passes the 60% test.
"""

from __future__ import annotations

import datetime

from django.utils import timezone

from core.scoping import system_access
from regression.simulation.scenario.money import SKIP
from regression.simulation.scenario.packs import day_of

NAME = "year_end"
TITLE = "Year end"
PREFERRED = 7  # replaced by preferred(): the run's first December
SPAN = 2
D = datetime.timedelta


def preferred(o) -> int | None:
    """The run month of the first December with January after it in the run
    (never the set-up month)."""
    for m in range(1, o.months - 1):
        if (o.start.month - 1 + m) % 12 == 11:
            return m
    return None


def plan(sc, st, day, rng):
    ev = sc.ev
    out = []
    steps = [
        (0, 1, "budget_to_open_meeting", _send_budget, 18, {}),
        (0, 8, "budget_adopted_at_meeting", _adopt, 20, {}),
        (1, 21, "tax_worksheet", _tax, 18, {}),
    ]
    for m, d, kind, fn, hour, kw in steps:
        if day_of(st, sc, day, m, d):
            out.append(ev(kind, day, hour, fn(sc, st), area="money", **kw))
    return out


def _fy(st, sc, day=None) -> int:
    """The fiscal year that ends with the pack's December."""
    return st.notes.setdefault("fy", (day or timezone.localdate()).year)


def _send_budget(sc, st):
    def run():
        from governance import agenda
        from governance import services as gov
        from governance.models_agenda import AgendaItem
        from ledger import budget_prep, budget_versions
        from ledger import services as ledger
        from ledger.models import Budget

        fy = _fy(st, sc)
        board = sc.world.board
        with system_access("simulation lookup"):
            nxt = Budget.objects.filter(fiscal_year=fy + 1).first()
            source = Budget.objects.filter(fiscal_year=fy).first()
        if nxt is None:
            nxt = budget_prep.prepare_next(
                source, basis="higher", increase_bp=300, actor=board[1 % len(board)]
            )
            ledger.send_budget_notice(nxt, stage="proposed", actor=board[0], approver=list(board))
        if nxt.status == "adopted":
            return SKIP
        budget_versions.ensure_balanced(nxt, actor=board[0])
        mtg = gov.create_meeting(
            title=f"Board meeting: FY{fy + 1} budget (sim)",
            kind="board",
            starts_at=timezone.now() + D(days=7),
            location="Community room (fictional)",
            agenda=f"1. Adopt the FY{fy + 1} budget\n2. Owners' comments",
            actor=board[-1],
        )
        gov.send_notice(mtg, actor=board[-1], approver=list(board))
        agenda.sync_sources(actor=board[0])
        with system_access("simulation lookup"):
            item = (
                AgendaItem.objects.filter(source_key="budget", source_id=nxt.pk)
                .order_by("-pk")
                .first()
            )
        if item is None:
            raise RuntimeError("the draft budget is not on the board's agenda")
        agenda.send(item, path="meeting", meeting=mtg, actor=board[0])
        st.notes.update(budget=nxt.pk, item=item.pk, meeting=mtg.pk)
        return f"FY{fy + 1} budget on meeting {mtg.pk}"

    return run


def _adopt(sc, st):
    def run():
        from governance import agenda
        from governance.models_agenda import AgendaItem

        if "item" not in st.notes:
            return SKIP
        with system_access("simulation lookup"):
            item = AgendaItem.objects.get(pk=st.notes["item"])
        eligible, _excluded = agenda.voters(item)
        votes = {p.pk: "approve" for p in eligible}
        if len(eligible) > 2:
            votes[eligible[-1].pk] = "object"  # not unanimous
        item = agenda.record_meeting_votes(item, votes=votes, actor=sc.world.board[0])
        return f"item {item.pk} {item.state}"

    return run


def _tax(sc, st):
    def run():
        from ledger.books import tax

        fy = _fy(st, sc)
        actor = sc.world.board[1 % len(sc.world.board)]
        data = tax.worksheet_csv(fy, actor=actor)
        st.notes["worksheet_bytes"] = len(data)
        st.notes["worksheet_has_year"] = str(fy) in data.decode(errors="replace")
        return f"FY{fy} worksheet"

    return run


# --- checks --------------------------------------------------------------------------------


def checks(sc, st, today, final):
    out = {}
    n = st.notes
    fy = n.get("fy")
    if fy is None:
        return {"budget_sent": ["the budget was never sent to the meeting"]} if final else {}
    if today >= datetime.date(fy, 12, 9):
        out["budget_adopted_at_open_meeting"] = _budget(n, fy)
    if today >= datetime.date(fy + 1, 1, 12):
        out["fiscal_year_closed"] = _year_closed(fy)
        out["reserve_sweep_proposed"] = _sweep(fy)
        out["owners_finance_summary"] = _summary(sc, fy)
    if "worksheet_bytes" in n or (final and today >= datetime.date(fy + 1, 1, 22)):
        out["tax_worksheet"] = _worksheet(n, fy)
    return out


def _budget(n, fy) -> list[str]:
    from governance.models_agenda import AgendaItem, BoardDecision
    from ledger.models import Budget

    b = Budget.objects.filter(pk=n.get("budget")).first()
    if b is None:
        return [f"no FY{fy + 1} budget"]
    out = []
    if b.status != "adopted":
        out.append(f"FY{fy + 1} budget is {b.status} at the end of FY{fy}")
    item = AgendaItem.objects.unscoped("simulation").get(pk=n["item"])
    if item.private:
        out.append(f"the budget's agenda item #{item.pk} is private")
    adopted = [
        d
        for d in BoardDecision.objects.filter(item=item, path="meeting").select_related(
            "meeting", "result"
        )
        if getattr(d, "result", None) and d.result.outcome == "adopted"
    ]
    if not adopted:
        out.append(f"the budget's agenda item #{item.pk} was not adopted at a meeting")
    for d in adopted:
        if d.meeting.kind not in ("board",):
            out.append(f"the budget was adopted at a {d.meeting.kind} meeting")
        if timezone.localtime(d.created_at).date() >= datetime.date(fy + 1, 1, 1):
            out.append("the budget was adopted after its year began")
    return out


def _year_closed(fy) -> list[str]:
    from ledger.books import periods

    if periods.year_key(fy) not in periods.standing_closes("year"):
        return [f"fiscal year {fy} not closed by January 12"]
    return []


def _sweep(fy) -> list[str]:
    from ledger import year_end
    from ledger.books import periods

    if periods.year_key(fy) not in periods.standing_closes("year"):
        return []  # reported by fiscal_year_closed
    # 0.109.0 (D-NOVEMBER): the sweep and owner credit are proposed in November.
    prop = year_end.latest("sweep", fy)
    if prop is None:
        w = year_end.sweep_working(fy)
        return [] if w["problem"] else [f"FY{fy}: no November sweep proposal and no reason given"]
    rows = {r[0]: r[1] for r in prop.working or []}
    if rows.get("Transfer to reserve") != prop.amount_cents:
        return [f"sweep proposal #{prop.pk}: working and amount {prop.amount_cents} differ"]
    if prop.amount_cents + prop.credit_cents <= 0:
        return [f"sweep proposal #{prop.pk} moves and credits nothing"]
    return []


def _summary(sc, fy) -> list[str]:
    from django.urls import reverse

    from community.models import Account
    from regression.simulation.scenario.money import _client
    from regression.simulation.scenario.packs import as_viewer

    home = next((h for h in sc.world.owner_homes() if h.owners), None)
    if home is None:
        return ["no owner to read the summary"]
    numbers = list(Account.objects.unscoped("simulation").values_list("number", flat=True))
    with as_viewer():
        resp = _client(home.owners[0]).get(reverse("owner_budget"), {"fy": str(fy)})
    if resp.status_code != 200:
        return [f"owners' finance summary for FY{fy} answered {resp.status_code}"]
    text = resp.content.decode(errors="replace")
    out = []
    if str(fy) not in text:
        out.append(f"the owners' finance summary does not show FY{fy}")
    if any(num and num in text for num in numbers):
        out.append("the owners' finance summary shows a home's account number")
    return out


def _worksheet(n, fy) -> list[str]:
    from ledger.books import tax

    out = []
    if not n.get("worksheet_bytes"):
        out.append(f"no FY{fy} tax worksheet")
    elif not n.get("worksheet_has_year"):
        out.append(f"the FY{fy} worksheet does not name its year")
    w = tax.form_1120h(fy)
    if not w["sixty"]["passes"]:
        out.append(f"FY{fy}: exempt-function income is {w['sixty']['percent']}%, under 60%")
    if w["exempt_function_cents"] <= 0:
        out.append(f"FY{fy}: no exempt-function income")
    return out
