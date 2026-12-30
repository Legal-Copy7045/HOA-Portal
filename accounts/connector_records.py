"""The Claude connector's reads of the books, vendors, one meeting, one home, votes and the
governing rules (D-CONNECTOR, owner 2026-12-29).

The same rules as ``connector_reads``: each mirrors a page, reads through that page's own
service or scoping, and only for a board member. Left out: owners' contact details, bank
names and account numbers, tax numbers, sign-in data, file contents, and how anyone voted on
an owners' vote (a count only, and only once it has closed).
"""

from __future__ import annotations

from django.db.models import F
from django.urls import reverse
from django.utils import timezone

from accounts import connector_names as names
from accounts.connector_reads import (
    _bool,
    _clean,
    _ct,
    _dollars,
    _page,
    _whole,
    arc_row,
    request_row,
    request_rows,
    violation_row,
    violation_rows,
)


def _year(arguments: dict) -> int:
    from ledger.books import periods

    year = _whole(arguments, "year", 2000, 2100)
    return periods.fiscal_year_of(timezone.localdate()) if year is None else year


def _money_rows(rows) -> list[dict]:
    return [{"account": _clean(label), "amount": _dollars(cents)} for label, cents in rows]


# --- The books ----------------------------------------------------------------------------------


def financial_statements(user, arguments: dict) -> dict:
    """One month's or fiscal year's statements on the official basis, totals only."""
    from ledger.books import funds, periods, statements

    ct = _ct()
    month = arguments.get("month")
    if month is not None:
        if not isinstance(month, str) or arguments.get("year") is not None:
            raise ct.ToolError("Give a month such as 2026-11, or a year, not both.")
        try:
            first, _last = periods.month_bounds(month)
        except periods.PeriodError as exc:
            raise ct.ToolError("Give the month as year and month, such as 2026-11.") from exc
        if not 2000 <= first.year <= 2100:
            raise ct.ToolError("Give a month from 2000 to 2100.")
        period = statements.period_for(month=periods.month_key(first))
    else:
        period = statements.period_for(year=_year(arguments))
    out = {
        "period": period["label"],
        "closed": period["closed"],
        "page": ct._link(reverse("financial_statements") + _period_query(period)),
        "note": ct.UNTRUSTED_NOTE,
    }
    if funds.books_start() is None:
        return {**out, "shown": 0, "books": "The books are not in use yet, so there are none."}
    s = statements.statement_set(period, month_end=False)
    sheet, income, flow = s["balance_sheet"], s["income"], s["by_fund"]
    aging = s["aging"]
    return {
        **out,
        "shown": 1,
        "basis": s["basis_label"],
        "balance_sheet": {
            "as_of": ct._when(sheet["as_of"]),
            "funds": [
                {
                    "fund": f["label"],
                    "assets": _money_rows(f["assets_rows"]),
                    "liabilities": _money_rows(f["liabilities_rows"]),
                    "total_assets": _dollars(f["assets"]),
                    "total_liabilities": _dollars(f["liabilities"]),
                    "fund_balance": _dollars(f["fund_balance"]),
                }
                for f in sheet["funds"].values()
            ],
            "total_assets": _dollars(sheet["total_assets"]),
            "total_liabilities": _dollars(sheet["total_liabilities"]),
            "total_fund_balance": _dollars(sheet["total_fund_balance"]),
            # Counted in the funds, left out of the totals, as the page says.
            "owed_between_the_funds": _dollars(sheet["between_funds_liabilities"]),
        },
        "income_and_expenses": {
            "income": _money_rows((r["account"], r["total"]) for r in income["income_rows"]),
            "expenses": _money_rows((r["account"], r["total"]) for r in income["expense_rows"]),
            "total_income": _dollars(income["income_total"]),
            "total_expenses": _dollars(income["expense_total"]),
            "net": _dollars(income["net_total"]),
        },
        "changes_in_fund_balances": [
            {
                "fund": label,
                "opening": _dollars(flow["opening"]["funds"][i]),
                "income_less_expenses": _dollars(flow["excess"]["funds"][i]),
                "transfers": _dollars(flow["transfers"]["funds"][i]),
                "other_changes": _money_rows(
                    (r["account"], r["funds"][i]) for r in flow["other_rows"]
                ),
                "closing": _dollars(flow["closing"]["funds"][i]),
            }
            for i, label in enumerate(flow["funds"])
        ],
        "fund_balances_add_up": flow["adds_up"],
        "loans_between_funds": [_clean(line) for line in s["loans"]],
        "owed_by_homes": {
            "homes": aging["homes"],
            "total": _dollars(aging["total"]),
            "by_age": {label: _dollars(cents) for label, cents in aging["rows"]},
        },
    }


def _period_query(period: dict) -> str:
    if period["kind"] == "month":
        return f"?month={period['key']}"
    return f"?year={period['fiscal_year']}"


def budget(user, arguments: dict) -> dict:
    """A fiscal year's budget against what came in and went out, months ended, as Budget
    and money and the Finance overview show it."""
    from ledger import insights
    from ledger.models import Budget

    ct = _ct()
    year = _year(arguments)
    row = Budget.objects.filter(fiscal_year=year).first()
    out = {
        "fiscal_year": year,
        "status": row.get_status_display() if row is not None else "None in the portal",
        "page": ct._link(reverse("budget_detail", args=[row.pk]) if row else reverse("budgets")),
        "note": ct.UNTRUSTED_NOTE,
    }
    progress = insights.budget_progress(year)
    if progress["source"] is None:
        words = "No budget is adopted for this year, so there is nothing to compare with."
        return {**out, "shown": 0, "compared": words}
    groups = [
        {
            "group": g["title"],
            "lines": [
                {
                    "line": _clean(r["label"]),
                    "budget_for_the_year": _dollars(r["annual"]),
                    "budget_so_far": _dollars(r["budget_ytd"]),
                    "actual_so_far": _dollars(r["actual"]),
                    "in_budget": r["in_budget"],
                }
                for r in g["rows"]
            ],
            "budget_for_the_year": _dollars(sum(r["annual"] for r in g["rows"])),
            "budget_so_far": _dollars(sum(r["budget_ytd"] for r in g["rows"])),
            "actual_so_far": _dollars(sum(r["actual"] for r in g["rows"])),
        }
        for g in progress["groups"]
    ]
    return {
        **out,
        "shown": sum(len(g["lines"]) for g in groups),
        "months_ended": progress["months_done"],
        "through": ct._when(progress["through"]),
        "budget_from": "the adopted budget"
        if progress["source"] == insights.LIVE
        else "the imported history",
        "figures_from": progress["basis_line"],
        "imported_figures": progress["unaudited"] if progress["sources"]["historic"] else "",
        # Months read from the owners' accounts, before the books started.
        "months_before_the_books": [f"{d:%Y-%m}" for d in progress["ledger_months"]],
        # In the first year the comparison begins with the portal's own figures.
        "compared_from": [
            {"what": c["what"], "month": f"{c['day']:%Y-%m}" if c["day"] else "not begun yet"}
            for c in progress["counted_from"]
        ],
        "groups": groups,
    }


def reserves(user, arguments: dict) -> dict:
    """The reserve plan: the balance, how funded it is, what is due next and each part."""
    from ledger import reserve_minimum, reserve_plan
    from ledger.models import ReservePlanSettings

    ct = _ct()
    plan = ReservePlanSettings.get()
    result, balance = reserve_plan.current_projection()
    target = reserve_minimum.status()
    parts = list(reserve_plan.listed_components())
    items = [
        {
            "part": _clean(c.name),
            "category": c.get_category_display(),
            "cost_today": _dollars(c.replacement_cost_cents),
            "useful_life_years": c.useful_life_years,
            "years_left": c.years_left_now,
            "in_plan": c.active,
        }
        for c in parts[: ct.MAX_ROWS]
    ]
    return _page(
        items,
        len(parts),
        "reserve_plan",
        balance=_dollars(balance.cents),
        balance_as_of=ct._when(balance.as_of),
        balance_from={
            "books": "the books",
            "typed": "typed by the board",
            "letters": "the figure on resale certificates",
        }.get(balance.source, "none recorded"),
        target=None
        if target is None
        else {
            "amount": _dollars(target["minimum"].amount_cents),
            "under_by": _dollars(target["under_cents"]),
        },
        percent_funded=result.percent_funded,
        fully_funded_amount=_dollars(result.fully_funded_cents),
        contribution_a_year=_dollars(plan.annual_contribution_cents),
        contribution_needed_a_year=_dollars(result.needed_contribution_cents),
        first_year_below_zero=result.first_negative_year,
        next_replacements=[
            {"year": y, "part": _clean(name), "cost": _dollars(cents)}
            for y, name, cents in result.next_items
        ],
    )


def vendors(user, arguments: dict) -> dict:
    """The vendor list with insurance and license dates; no contact or tax details."""
    from operations import vendor_onboarding as vo
    from operations.models import Vendor
    from operations.onboarding_models import VendorProfile

    ct = _ct()
    active_only = _bool(arguments, "active_only", True)
    rows = Vendor.objects.order_by("name")
    if active_only:
        rows = rows.filter(active=True)
    total = rows.count()
    today = timezone.localdate()
    items = []
    shown = list(rows[: ct.MAX_ROWS])
    profiles = {p.vendor_id: p for p in VendorProfile.objects.filter(vendor__in=shown)}
    for v in shown:
        profile = profiles.get(v.pk)
        expires = vo.coi_expires_on(v)
        wanted = set(vo.required_documents(v))
        asked = bool(wanted & {"coi_gl", "coi_auto", "workers_comp"})
        items.append(
            {
                "vendor": _clean(v.name),
                "services": _clean(v.services),
                "active": v.active,
                "insurance_expires": ct._when(expires),
                "insurance": _insurance(expires, asked, today),
                "license": _clean(profile.licences) if profile else "",
                "home_improvement_registration": _clean(profile.hic_registration)
                if profile
                else "",
                "w9_on_file": v.w9_on_file,
                "link": ct._link(reverse("vendor_detail", args=[v.pk])),
            }
        )
    return _page(
        items,
        total,
        "vendors",
        active_only=active_only,
        license_dates="The portal keeps the license numbers a vendor gave, not an end date.",
    )


def _insurance(expires, asked: bool, today) -> str:
    if expires is None:
        return "None on file" if asked else "Not asked for this type of work"
    if expires < today:
        return "Expired"
    return "Expires within 30 days" if (expires - today).days <= 30 else "Current"


# --- One meeting --------------------------------------------------------------------------------


def meeting(user, arguments: dict) -> dict:
    """One meeting as the board's meeting page shows it: the agenda, each motion with its
    recorded votes, and who was present. A private item that is the member's own matter
    gives its title only (D65), as the page does."""
    from core import policy
    from governance import agenda
    from governance.models import Meeting

    ct = _ct()
    number = _whole(arguments, "number", 1, 2**31 - 1)
    m = Meeting.objects.for_user(user).filter(pk=number).first()
    if m is None:
        raise ct.ToolError("There is no such meeting you may open. The meetings tool lists them.")
    out = {
        "number": m.pk,
        "title": _clean(m.title),
        "kind": m.get_kind_display(),
        "starts": ct._when(m.starts_at),
        "ends": ct._when(m.ends_at),
        "place": _clean(m.location),
        "online": bool(m.join_url),
        "status": m.get_status_display(),
        "notice_sent": ct._when(m.notice_sent_at),
        "typed_agenda": _clean(m.agenda),
        "minutes_filed": m.minutes_document_id is not None,
        "shown": 1,
        "link": ct._link(reverse("meeting_detail", args=[m.pk])),
        "note": ct.UNTRUSTED_NOTE,
    }
    if not policy.can(user, "agenda.view"):
        return out
    draft = agenda.minutes_draft(m, viewer=user)
    rows = {r["item"].pk: r for r in (*draft["public"], *draft["private"])}
    items = []
    lines = agenda.numbered(m, board=True)
    at_meeting = {line["item"].pk for line in lines if line["item"] is not None}
    for line in lines:
        item = line["item"]
        row = rows.get(item.pk, {"decision": None}) if item is not None else {"decision": None}
        entry = {"n": line["n"], "title": _clean(line["title"]), "private": line["private"]}
        if item is not None and (row.get("withheld") or agenda.withheld_from(user, item)):
            entry["your_own_matter"] = True
        elif item is not None:
            entry.update(
                status=item.get_state_display(),
                proposed_motion="" if row["decision"] else _clean(item.motion_text),
                decision=_decision(row["decision"]),
                link=ct._link(reverse("agenda_item", args=[item.pk])),
            )
        items.append(entry)
    out.update(
        agenda=items[: ct.MAX_ROWS],
        agenda_items=len(items),
        # Board members in that role are named, as in the minutes.
        present=[
            {
                "name": names.role_name(a["name"]),
                "office": str(a["office"] or ""),
                "present": a["present"],
            }
            for a in draft["attendance"]
        ],
        decided_between_meetings=[
            {"title": _clean(r["item"].title), "decision": _decision(r["decision"])}
            for r in draft["without_meeting"][: ct.MAX_ROWS]
        ]
        + [
            {"title": _clean(r["item"].title), "private": True, "your_own_matter": True}
            if r.get("withheld")
            else {
                "title": _clean(r["item"].title),
                "private": True,
                "decision": _decision(r["decision"]),
            }
            for r in draft["private"]
            if r["item"].pk not in at_meeting
        ][: ct.MAX_ROWS],
    )
    return out


def _decision(d: dict | None) -> dict | None:
    if d is None:
        return None
    own_matter = any("own matter" in str(v["choice"]) for v in d["votes"])
    return {
        "motion": _clean(d["motion"]),
        "how": d["how"],
        "outcome": d["outcome"],
        "approvals": d["approvals"],
        "objections": d["objections"],
        "abstentions": d["abstentions"],
        # Nobody is named when one sat out their own matter: the one name left out would say
        # whose home that is.
        "votes": [
            {
                "name": names.A_BOARD_MEMBER if own_matter else names.role_name(v["name"]),
                "vote": str(v["choice"]),
            }
            for v in d["votes"]
        ],
        "resolution": None
        if d["resolution"] is None
        else f"{d['resolution']['number']} {_clean(d['resolution']['title'])}",
    }


# --- Owners' votes ------------------------------------------------------------------------------


def votes(user, arguments: dict) -> dict:
    """Owners' votes and amendment ballots with dates and rules; the count per choice only
    once voting has closed (D61), and never who voted or how."""
    from core import policy
    from governance import amendments
    from governance.models import Vote

    some = _ct().MAX_ROWS
    owners = Vote.objects.filter(amendment__isnull=True).order_by("-created_at")
    if not policy.can(user, "vote.manage"):  # as on the Voting page
        owners = owners.exclude(status="draft")
    ballots = amendments.visible_ballots(user).order_by("-created_at")
    rows = [(v.created_at, _vote_row, v) for v in owners[:some]]
    rows += [(b.created_at, _ballot_row, b) for b in ballots[:some]]
    rows.sort(key=lambda r: r[0], reverse=True)
    items = [make(row) for _at, make, row in rows[:some]]
    return _page(items, owners.count() + ballots.count(), "voting")


def _vote_row(v) -> dict:
    from governance import services

    ct = _ct()
    out = {
        "title": _clean(v.title),
        "kind": v.get_kind_display(),
        "status": v.get_status_display(),
        "opens": ct._when(v.opens_at),
        "closes": ct._when(v.closes_at),
        "secret": v.secret,
        "rules": _clean(v.rules_sentence),
        "results": None,
        "link": ct._link(reverse("vote_detail", args=[v.pk])),
    }
    if v.status == "closed":
        r = services.results(v)
        outcome = r["outcome"]
        out["results"] = {
            "ballots": r["total"],
            "choices": [
                {"choice": _clean(row["option"].label), "count": row["count"]} for row in r["rows"]
            ],
            "quorum_met": outcome["quorum_met"] if outcome else None,
            "passed": outcome["meets_threshold"] and not outcome["voted_down"] if outcome else None,
        }
    return out


def _ballot_row(b) -> dict:
    from governance import amendments

    ct = _ct()
    state = amendments.state(b)
    out = {
        "title": _clean(b.title),
        "kind": "Amendment ballot",
        "status": amendments.STATE_LABELS[state],
        "opens": ct._when(b.opened_at),
        "closes": ct._when(amendments.closes_at(b)),
        "secret": any(v.secret for v in amendments.votes(b)),
        "questions": len(amendments.amendments(b)),
        "results": None,
        "link": ct._link(amendments.page_url(b)),
    }
    if state == "certified":
        out["results"] = [
            {
                "question": _question(r["amendment"]),
                "for": r["for"],
                "against": r["against"],
                "passed": r["passed"],
            }
            for r in amendments.results(b)
        ]
    return out


def _question(a) -> str:
    return _clean(f"{a.get_document_display()} {a.section}: {a.summary or a.heading}")


# --- One home -----------------------------------------------------------------------------------


def home(user, arguments: dict) -> dict:
    """One home by its lot number: what is open on it, each with its own link."""
    from arc.models import ArcRequest
    from arc.services import NEEDS_ACTION
    from community.models import Lot, Ownership
    from core import conflicts, features, policy

    ct = _ct()
    number = _whole(arguments, "lot", 1, 32767)
    lot = Lot.objects.for_user(user).filter(number=number).first()
    if lot is None:
        raise ct.ToolError("There is no home with that lot number.")
    owners = Ownership.objects.for_user(user).active().filter(lot=lot).count()
    out = {
        "home": names.home(lot),
        "owners_on_record": owners,
        "your_own_home": conflicts.is_own(user, lot),
        "shown": 1,
        "link": ct._link(reverse("lot_detail", args=[lot.pk])),
        "note": ct.UNTRUSTED_NOTE,
    }
    if policy.can(user, "finance.view"):
        from ledger import services as ledger

        aging = ledger.aging(lot.pk)
        out["account"] = {
            "balance": _dollars(ledger.balance(lot.pk)),
            "open_by_age": {k: _dollars(c) for k, c in ledger.aging_columns(aging)},
            "credit": _dollars(aging["credit"]),
            "link": ct._link(reverse("lot_ledger", args=[lot.pk])),
        }

    def part(key, page, permission, rows, make):
        if features.url_name_enabled(page) and policy.can(user, permission):
            rows = rows()
            out[key] = [make(r) for r in rows[: ct.MAX_ROWS]]
            out[f"{key}_count"] = rows.count()

    part(
        "open_violations",
        "violations",
        "violation.view_all",
        lambda: violation_rows(user).filter(lot=lot),
        lambda v: violation_row(user, v),
    )
    part(
        "open_requests",
        "requests",
        "request.manage",
        lambda: request_rows(user).filter(lot=lot),
        request_row,
    )
    part(
        "architectural_requests",
        "arc_list",
        "arc.view_all",
        lambda: (
            ArcRequest.objects.for_user(user)
            .select_related("lot")
            .filter(lot=lot, state__in=NEEDS_ACTION)
            .order_by(F("review_due_on").asc(nulls_last=True), "created_at")
        ),
        lambda r: arc_row(user, r),
    )
    return out


# --- Governing rules ----------------------------------------------------------------------------


def governing_rules(user, arguments: dict) -> dict:
    """The governing rules page: each rule's value in force, where it comes from and its
    citation, the ones that need a value or a citation first."""
    from community.models import GoverningRule
    from community.pa_law import guide
    from community.rules import (
        REGISTRY,
        default_of,
        group_title,
        rule_origin,
        rule_with_citation,
        rules_needing_attention,
        value_display,
    )
    from community.terms import charge_term, term_text

    ct = _ct()
    only_open = _bool(arguments, "needs_attention", False)
    start = _whole(arguments, "start", 0, 10_000) or 0
    about = arguments.get("about", "")
    if not isinstance(about, str) or len(about) > 100:
        raise ct.ToolError("about must be a few words, such as late fee.")
    words = about.casefold().split()
    rows = {r.key: r for r in GoverningRule.objects.all()}
    waiting = {s.key for s in rules_needing_attention()}
    term = charge_term()
    found = []
    for spec in REGISTRY.values():
        open_ = spec.key in waiting
        if only_open and not open_:
            continue
        label, group = term_text(spec.label, term), group_title(spec.group, term)
        text = f"{label} {group} {spec.key} {term_text(spec.help, term)}".casefold()
        if not all(w in text for w in words):
            continue
        row, origin = rows.get(spec.key), rule_origin(spec.key)
        raw = row.value if row and row.value != "" else (default_of(spec) or "")
        if not raw and origin == "pa_law":
            raw = guide(spec.key).fallback
        value = value_display(spec, raw)
        # A starting value can be blank on purpose: then the citation is what is missing.
        has_value = bool(value) or default_of(spec) is not None
        cited = rule_with_citation(spec.key)[1]
        found.append(
            {
                "rule": label,
                "group": group,
                "value": _clean(value),
                "citation": _clean(cited or ""),
                "from": {"pa_law": "Pennsylvania law", "recorded": "Recorded"}.get(
                    origin, "The portal's starting value" if value else ""
                ),
                "needs": ("" if not open_ else "a citation" if has_value else "a value"),
            }
        )
    found.sort(key=lambda r: not r["needs"])
    part = found[start:]
    out = _page(
        part,
        len(found),
        "community_settings",
        need_a_value_or_citation=len(waiting),
        start=start,
    )
    out["shown"] = min(len(part), ct.MAX_ROWS)
    out["next_start"] = start + ct.MAX_ROWS if len(part) > ct.MAX_ROWS else None
    return out
