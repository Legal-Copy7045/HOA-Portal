"""The help assistant's board answers (D-ASSISTANT-LOOKUPS, owner 2026-12-29: "Both").

Asked in the board's view only (``assistant_mine.board_side``). Each mirrors one board page:
the page's own permission, feature switch, scoping and recusal decide what is read, nothing is
copied for the AI, and the words name a home by its address as that page does. Each answer is
marked ``board``: its lines never go into a request the member sends from the conversation,
which others of their home may read.
"""

from __future__ import annotations

import datetime
import itertools
import re

from django.utils import timezone

from community.assistant_lookups import more, on
from community.assistant_mine import MAX_LINES, Line, Mine, _day, _link, _money, _url
from core import conflicts, policy

WHICH_HOME = (
    "Which home? Ask me with its lot number or its address, like \u201cWhat does lot 12 have "
    "open?\u201d"
)
SOON_DAYS = 60  # a certificate that ends within this many days is worth asking about


def past_due(user, request, question: str = "") -> Mine | None:
    """Collections' own list: with a collection policy every home past due, else the homes
    over 30 days; then the former owners still owing."""
    from ledger import collection_policy as cp
    from ledger import former_owners, services

    if not policy.can(user, "finance.view") or not on("collections", request):
        return None
    policy_on = cp.active()
    lines = cp.timelines() if policy_on else {}
    rows = services.delinquent_lots(min_age_days=1 if policy_on else 30)
    if policy_on:
        rows = [r for r in rows if r[0].pk in lines and lines[r[0].pk].past_due_cents > 0]
    out = Mine("past_due", "Homes past due", board=True)
    if rows:
        homes = f"{len(rows)} home{'s' if len(rows) != 1 else ''}"
        homes += "" if policy_on else " with something open over 30 days"
        total = _money(sum(owed for _lot, owed, _a in rows))
        out.lines.append(Line(f"{homes}, {total} open in all."))
    for lot, owed, _aging in rows[:MAX_LINES]:
        # Nobody reads the board's next step about their own home (D65), nor why it is on
        # hold, the sole board member included.
        t = None if conflicts.is_own(user, lot) else lines.get(lot.pk)
        words = f"{lot.label}: {_money(owed)}"
        out.lines.append(
            Line(
                f"{words} ({t.status})" if t is not None and t.status else words,
                _url("lot_ledger", lot.pk, request=request),
            )
        )
    if not rows:
        what = "is past due" if policy_on else "has anything open over 30 days"
        out.lines.append(Line(f"No home {what}."))
    more(out, len(rows), MAX_LINES, "on Collections")
    former = former_owners.standings()
    if former:
        owed = _money(sum(row.balance_cents for row in former))
        who = "former owner still owes" if len(former) == 1 else "former owners still owe"
        out.lines.append(Line(f"{len(former)} {who} {owed} from before a sale."))
    out.link = _link("Open Collections", "collections", request)
    return out


def unpaid_bills(user, request, question: str = "") -> Mine | None:
    from ledger import payables

    if not policy.can(user, "finance.view") or not on("payables_aging", request):
        return None
    out = Mine("unpaid_bills", "Unpaid vendor bills", board=True)
    for group in payables.aging(timezone.localdate())["groups"]:
        if not group.total:
            continue
        out.lines.append(Line(f"{group.label}: {_money(group.total)} in all."))
        bills = sorted(
            ((row.vendor, line) for row in group.vendors for line in row.lines),
            key=lambda b: (b[1].due_on, b[1].invoice.pk),
        )
        for vendor, line in bills[:MAX_LINES]:
            late = line.days_past_due > 0
            when = f"{'was due' if late else 'due'} {_day(line.due_on)}"
            if not line.due_entered:
                when = f"dated {_day(line.due_on)}, no due date"
            out.lines.append(
                Line(
                    f"{vendor.name}: {_money(line.open_cents)}, {when}",
                    _url("invoice_detail", line.invoice.pk, request=request),
                )
            )
        more(out, len(bills), MAX_LINES, "in this group")
    if not out.lines:
        out.lines.append(Line("No vendor bill is waiting to be paid."))
    out.link = _link("Open Payables aging", "payables_aging", request)
    return out


def violations(user, request, question: str = "") -> Mine | None:
    from accounts.connector_reads import violation_rows

    if not policy.can(user, "violation.view_all") or not on("violations", request):
        return None
    rows = violation_rows(user)
    total = rows.count()
    out = Mine("violations", "Open violations", board=True)
    for v in rows[:MAX_LINES]:
        out.lines.append(Line(f"{v.lot.label}: {_violation(v)}", _violation_url(v, request)))
    if not total:
        out.lines.append(Line("No violation is open."))
    more(out, total, MAX_LINES, "on the Violations page")
    out.link = _link("Open Violations", "violations", request)
    return out


def _violation(v) -> str:
    words = f"{v.get_category_display()}, {v.get_state_display()}"
    return f"{words}, to fix by {_day(v.cure_by)}" if v.cure_by else words


def _violation_url(v, request) -> str:
    return _url("violation_detail", v.pk, request=request)


def requests(user, request, question: str = "") -> Mine | None:
    from accounts.connector_reads import request_rows

    if not policy.can(user, "request.manage") or not on("requests", request):
        return None
    rows = request_rows(user)
    total = rows.count()
    out = Mine("owner_requests", "Open owner requests", board=True)
    for r in rows[:MAX_LINES]:
        home = f"{r.lot.label}: " if r.lot_id else ""
        out.lines.append(Line(f"{home}{_request(r)}", _request_url(r, request)))
    if not total:
        out.lines.append(Line("No owner request is open."))
    more(out, total, MAX_LINES, "on Requests")
    out.link = _link("Open Requests", "requests", request)
    return out


def _request(r) -> str:
    words = f"{r.subject} ({r.get_state_display()})"
    if r.first_response_at is None and r.respond_by:
        words += f", answer by {_day(r.respond_by)}"
    return words


def _request_url(r, request) -> str:
    return _url("request_detail", r.pk, request=request)


def vendor_insurance(user, request, question: str = "") -> Mine | None:
    """Active vendors whose certificate of insurance has ended, ends soon or was asked for and
    never came."""
    from operations import vendor_onboarding as vo
    from operations.models import Vendor

    if not policy.can(user, "finance.view") or not on("vendors", request):
        return None
    today = timezone.localdate()
    found = []
    for v in Vendor.objects.filter(active=True).order_by("name"):
        ends = vo.coi_expires_on(v)
        if ends is None:
            if {"coi_gl", "coi_auto", "workers_comp"} & set(vo.required_documents(v)):
                found.append((datetime.date.max, v, "none on file"))
        elif ends < today:
            found.append((ends, v, f"ended {_day(ends)}"))
        elif (ends - today).days <= SOON_DAYS:
            found.append((ends, v, f"ends {_day(ends)}"))
    found.sort(key=lambda f: (f[0], f[1].name))
    out = Mine("vendor_insurance", "Vendors' insurance", board=True)
    for _ends, v, words in found[: MAX_LINES * 2]:
        out.lines.append(Line(f"{v.name}: {words}", _url("vendor_detail", v.pk, request=request)))
    if not found:
        out.lines.append(
            Line(f"No active vendor's insurance has ended or ends in the next {SOON_DAYS} days.")
        )
    more(out, len(found), MAX_LINES * 2, "on Vendors")
    out.link = _link("Open Vendors", "vendors", request)
    return out


def inspections(user, request, question: str = "") -> Mine | None:
    from operations import inspections as svc
    from operations.inspection_models import Reason

    if not policy.can(user, "inspection.view") or not on("inspections", request):
        return None
    today = timezone.localdate()
    plans = list(svc.plans_for(user).filter(active=True).order_by("title"))
    storm = {
        d.plan.pk for d in svc.due_list(plans, today, window=False) if d.reason == Reason.STORM
    }
    # What is due first, whatever its title.
    rounds = [(plan, svc.next_round(plan, today)) for plan in plans]
    rounds.sort(key=lambda r: (r[0].pk not in storm, r[1] or datetime.date.max))
    out = Mine("inspections", "Inspections", board=True)
    for plan, upcoming in rounds[:MAX_LINES]:
        last = svc.last_filed(plan)
        if upcoming is None:
            words = "none scheduled"
        elif upcoming < today:
            words = f"overdue since {_day(upcoming)}"
        else:
            words = "due today" if upcoming == today else f"next {_day(upcoming)}"
        words += f", last filed {_day(last.filed_at)}" if last is not None else ", none filed yet"
        if plan.pk in storm:
            words = f"due now after heavy rain, {words}"
        out.lines.append(
            Line(f"{plan.title}: {words}", _url("inspection_plan", plan.pk, request=request))
        )
    if not plans:
        out.lines.append(Line("No inspection plan is set up."))
    more(out, len(plans), MAX_LINES, "on Inspections")
    out.link = _link("Open Inspections", "inspections", request)
    return out


def last_motions(user, request, span=None) -> list[Line]:
    """The public motions of the newest board meeting (within ``span``) with how each came out.
    Private business is only counted: its own page decides who reads what (D65)."""
    from governance import agenda
    from governance.models import Meeting, MeetingKind, MeetingStatus

    if not policy.can(user, "agenda.view") or not on("meetings", request):
        return []
    rows = Meeting.objects.for_user(user).filter(
        kind=MeetingKind.BOARD, starts_at__lt=timezone.now()
    )
    rows = rows.exclude(status=MeetingStatus.CANCELLED).order_by("-starts_at")
    if span:
        rows = rows.filter(starts_at__date__gte=span[0], starts_at__date__lte=span[1])
    meeting = rows.first()
    if meeting is None:
        return []
    draft = agenda.minutes_draft(meeting, viewer=user)
    decided = [r for r in (*draft["public"], *draft["without_meeting"]) if r["decision"]]
    when = _day(meeting.starts_at)
    consents = {r["item"].pk for r in draft["without_meeting"]}
    out = []
    for r in decided[:MAX_LINES]:
        item, on_day = r["item"], when
        if item.pk in consents:  # agreed in writing before the meeting: its own day
            result = agenda.latest_decision(item).result
            on_day = f"by written consent, {_day(result.decided_at)}"
        out.append(
            Line(
                f"{item.title}: {r['decision']['outcome']} ({on_day})",
                _url("agenda_item", item.pk, request=request),
            )
        )
    left = len(decided) - len(out) + len(draft["private"])
    if left:
        out.append(
            Line(
                f"More from {meeting.title} ({when}): {left} item{'s' if left != 1 else ''}",
                _url("meeting_detail", meeting.pk, request=request),
            )
        )
    return out


# --- One home -----------------------------------------------------------------------------------

_LOT = re.compile(r"\blots?\s*(?:#|no\.?|number)?\s*(\d{1,5})\b", re.I)
_HOUSE = re.compile(r"\b(?:home|house|property|unit)\s*(?:#|no\.?|number)?\s*(\d{1,5})\b", re.I)
_WORD = re.compile(r"[a-z0-9]+")


def says_lot(question: str) -> bool:
    return bool(_LOT.search(question))


# The short forms of a street's kind, so "12 Oak Ct" is "12 Oak Court".
_KINDS = {
    **{"st": "street", "ave": "avenue", "rd": "road", "dr": "drive", "ln": "lane"},
    **{"ct": "court", "pl": "place", "cir": "circle", "blvd": "boulevard"},
    **{"ter": "terrace", "trl": "trail"},
}
_KIND_WORDS = {*_KINDS.values(), "way", "run", "pike", "hollow", "ridge", "view"}


def _words(text: str) -> list[str]:
    return [_KINDS.get(w, w) for w in _WORD.findall(text.lower())]


def _says(said: list[str], address: list[str]) -> bool:
    """Whether the words typed name this address: all of it, or its number and the first word
    of its street with no other street spelled out ("165 Orchard Court" is not 165 Orchard
    Way)."""
    if len(address) < 2 or not address[0].isdigit():
        return False
    for i, pair in enumerate(itertools.pairwise(said)):
        if pair == (address[0], address[1]) and (
            said[i : i + len(address)] == address or not _KIND_WORDS & {*said[i + 2 : i + 4]}
        ):
            return True
    return False


def homes_named(user, question: str) -> list:
    """The homes a question names: "lot 12", or an address by its house number and the first
    word of its street. "House 12" alone may be either, so both are found."""
    from community.models import Lot, sorted_homes

    lots = list(Lot.objects.for_user(user))
    numbers = {int(n) for n in _LOT.findall(question)}
    if numbers:
        return sorted_homes([lot for lot in lots if lot.number in numbers])
    said = [w for w in _words(question) if w not in ("on", "at", "in")]  # "house 165 on Orchard"
    # The street line alone: an address on record may name the town too.
    lines = {lot.pk: re.split(r"[,\n]", lot.street_address.strip())[0] for lot in lots}
    found = [lot for lot in lots if _says(said, _words(lines[lot.pk]))]
    if found:
        return sorted_homes(found)
    # "House 165" may be either number, never "house 165 Orchard Court" with another street.
    spelled = {n for i, n in enumerate(said) if _KIND_WORDS & {*said[i + 1 : i + 4]}}
    either = {int(n) for n in _HOUSE.findall(question) if n not in spelled}
    return sorted_homes(
        [
            lot
            for lot in lots
            if lot.number in either
            or ((w := _WORD.findall(lot.street_address)) and w[0].isdigit() and int(w[0]) in either)
        ]
    )


def home(user, request, question: str = "") -> Mine | None:
    """One home: its owners, its account and what is open on it, each part as its own page
    shows it (``connector_records.home``)."""
    from accounts.connector_reads import request_rows, violation_rows
    from arc import services as arc
    from arc import shown
    from arc.models import ArcRequest
    from community.models import Ownership

    if not policy.can(user, "lot.view_all"):
        return None
    lots = homes_named(user, question)
    out = Mine("home", "One home", board=True)
    out.link = _link("Open Homes", "lot_list", request)
    if len(lots) != 1:
        out.lines.append(Line(WHICH_HOME))
        for lot in lots[:MAX_LINES]:
            out.lines.append(Line(lot.legal_label, _url("lot_detail", lot.pk, request=request)))
        return out
    lot = lots[0]
    out.heading = lot.legal_label
    url = _url("lot_detail", lot.pk, request=request)
    out.link = ("Open this home", url) if url else None
    owners = Ownership.objects.for_user(user).active().filter(lot=lot).select_related("person")
    names = sorted({o.person.display_name for o in owners})
    out.lines.append(Line(f"Owners: {', '.join(names)}." if names else "No owner is on record."))
    if policy.can(user, "finance.view") and on("lot_ledger", request):
        ledger = _url("lot_ledger", lot.pk, request=request)
        out.lines += [Line(words, ledger) for words in _account(lot)]

    def part(page: str, permission: str, rows, one, many: str, nothing: str) -> None:
        if not policy.can(user, permission) or not on(page, request):
            return
        rows = rows()
        total = rows.count()
        for r in rows[:3]:
            out.lines.append(one(r))
        if not total:
            out.lines.append(Line(nothing))
        more(out, total, 3, many)

    part(
        "violations",
        "violation.view_all",
        lambda: violation_rows(user).filter(lot=lot),
        lambda v: Line(f"Violation: {_violation(v)}", _violation_url(v, request)),
        "on the Violations page",
        "No open violation.",
    )
    part(
        "requests",
        "request.manage",
        lambda: request_rows(user).filter(lot=lot),
        lambda r: Line(f"Request: {_request(r)}", _request_url(r, request)),
        "on Requests",
        "No open request.",
    )

    def one_arc(r) -> Line:
        # Recused (D65): the number and status only, as the queue shows.
        what = f"ARC-{r.pk}" if arc.is_recused(user, r) else r.title
        return Line(
            f"Architectural request: {what}, {shown.label(r)}",
            _url("arc_detail", r.pk, request=request),
        )

    part(
        "arc_list",
        "arc.view_all",
        lambda: (
            ArcRequest.objects.for_user(user)
            .select_related("lot")
            .filter(lot=lot, state__in=arc.NEEDS_ACTION)
            .order_by("created_at")
        ),
        one_arc,
        "in the architectural queue",
        "No architectural request in progress.",
    )
    return out


def _account(lot) -> list[str]:
    """What the home's current owners owe, and what an earlier account of it still does: the
    home's own page shows the two together."""
    from ledger import accounts, services
    from payments import opening_hold

    current = accounts.resolve(lot.pk, services.CURRENT)
    balance = services.balance(lot.pk, account=current) if current else 0
    if current is None:
        out = ["No owner's account is open for this home."]
    elif balance > 0:
        due = services.amount_due(lot.pk)
        words = f"The current owners owe {_money(balance)}"
        if due.due_on and due.amount_cents:
            words += f", {'overdue since' if due.past_due else 'due by'} {_day(due.due_on)}"
        out = [f"{words}."]
    elif balance < 0:
        out = [f"The current owners are {_money(-balance)} in credit."]
    elif opening_hold.balance_unknown(lot.pk):
        out = [
            "The current owners owe nothing through the portal; older balances aren't loaded yet."
        ]
    else:
        out = ["The current owners owe nothing."]
    ids = [pk for pk, _opened, _closed in accounts.periods(lot.pk)]
    for pk in [*ids, None]:
        left = 0 if pk and pk == current else services.balance(lot.pk, account=pk)
        if left:
            what = "still owed" if left > 0 else "in credit"
            where = "an earlier account of this home" if pk else "this home, on no owner's account"
            out.append(f"{_money(abs(left))} is {what} on {where}.")
    return out


ANSWERS = {
    "past_due": past_due,
    "unpaid_bills": unpaid_bills,
    "home": home,
    "violations": violations,
    "owner_requests": requests,
    "vendor_insurance": vendor_insurance,
    "inspections": inspections,
}
