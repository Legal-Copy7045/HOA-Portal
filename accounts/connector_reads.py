"""The Claude connector's release B reads (D-CONNECTOR): the board's queues and
the portal's own search, each the same as its page.

Every function here is a tool's ``run``: it gets the signed-in board member and
the checked arguments, after ``connector_tools.call`` has required the tool's
page permission. Each reads through the page's own scoping (``for_user``, the
page's service, or the search providers, which check their own permissions),
stops at ``MAX_ROWS`` and returns no email address, phone number, sign-in
detail, key, file content or audit row. Text owners or others wrote is cut to
``MAX_TEXT`` and the answer carries ``UNTRUSTED_NOTE``.
"""

from __future__ import annotations

import dataclasses
import re
from collections import Counter
from itertools import zip_longest

from django.db.models import F
from django.urls import reverse
from django.utils import timezone

from accounts import connector_names as names

# Contact details never leave through a search snippet (D-CONNECTOR).
# Each run of address characters is read once, and the whole run is hidden when it holds an
# address: a very long text without spaces takes no longer than any other.
_RUN = re.compile(r"[\w.+@-]+")
_ADDRESS = re.compile(r"@[\w-]+\.[\w-]")
# Between a number's groups: a space, a dot, a slash or any dash, with or without spaces around it.
_SEP = r"(?:\s?[./\u2010-\u2015-]\s?|\s)"
_PHONE = re.compile(
    # International (+44 20 7946 0958), US with optional 1- and extension (a bare run of
    # 10 digits, or 11 starting with 1, reads as a US number and is masked: privacy first),
    # then a local 555-0142; shorter bare runs (invoice, check, permit numbers) stay.
    rf"\+\d{{1,3}}{_SEP}?\d{{1,4}}(?:{_SEP}?\d{{2,4}}){{2,4}}"
    rf"|(?<!\d)(?:\+?1{_SEP}?)?\(?\d{{3}}\)?{_SEP}?\d{{3}}{_SEP}?\d{{4}}"
    r"(?:\s*(?:x|ext\.?)\s*\d{1,5})?(?!\d)"
    rf"|(?<![\d-])\d{{3}}{_SEP}\d{{4}}(?![\d-])",
    re.IGNORECASE,
)
# Search areas left out: they are about people (Homes matches owners' names).
SEARCH_LEFT_OUT = frozenset({"people", "directory", "lots"})
# The portal's own pages and help, found by hidden words too; nobody types in them.
NOT_RECORDS = frozenset({"pages", "help", "howtos"})


def _ct():
    from accounts import connector_tools

    return connector_tools


def _hide_address(run: re.Match) -> str:
    text = run[0]
    if "@" not in text or not _ADDRESS.search(text):
        return text
    return "[email]" + ("." if text.endswith(".") else "")


def _hide_contacts(text: str) -> str:
    return _PHONE.sub("[phone]", _RUN.sub(_hide_address, text))


def _clean(value) -> str:
    # Masked before it is cut, or a number or a name at the cut end would leave only partly
    # hidden. Addresses first: a name inside an email address goes with it.
    text = names.mask(_hide_contacts("" if value is None else str(value)))
    return names.Shown(_cut(text, _ct().MAX_TEXT))


def _cut(text: str, size: int) -> str:
    """Cut between two words: half of "Lot 12" is another home."""
    if len(text) <= size:
        return text
    whole = text[: size - 1].rsplit(None, 1)[0] if " " in text[: size - 1] else ""
    whole = re.sub(r"\bLot$", "", whole)
    return whole.rstrip() + "…"


def _whole_words(text: str) -> str:
    """A search snippet is cut to length before it gets here, so an address, a number or a
    name at a cut end may be only a part, which the masks miss: that end is left out."""
    known = names.current()
    if text.startswith("…"):
        text = "…" + re.sub(r"^[\d\s()./+\u2010-\u2015-]*", "", text[1:])
        text = "…" + known.trim_cut_start(text[1:])
    if text.endswith("…"):
        text = re.sub(r"[\d\s()./+\u2010-\u2015-]*$", "", re.sub(r"\S*$", "", text[:-1]))
        text = known.trim_cut_end(text) + "…"
    return text


def _clean_snippet(text: str) -> str:
    return _clean(_whole_words(text))


def _page(rows: list, total: int, page: str, **extra) -> dict:
    ct = _ct()
    return {
        **extra,
        "items": rows[: ct.MAX_ROWS],
        "total": total,
        "shown": min(total, ct.MAX_ROWS),
        "page": ct._page_url(page),
        "note": ct.UNTRUSTED_NOTE,
    }


def _bool(arguments: dict, key: str, default: bool) -> bool:
    value = arguments.get(key, default)
    if not isinstance(value, bool):
        raise _ct().ToolError(f"{key} must be true or false.")
    return value


def _whole(arguments: dict, key: str, low: int, high: int) -> int | None:
    value = arguments.get(key)
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise _ct().ToolError(f"{key} must be a whole number from {low} to {high}.")
    return value


def _dollars(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    cents = abs(int(cents))
    return f"{sign}${cents // 100:,}.{cents % 100:02d}"


# --- Search ---------------------------------------------------------------------------------


def _recused_arc(user, results) -> set[str]:
    """The addresses, among these architectural review results, of requests ``user`` is
    recused from: number, home and status only, as in ``arc_queue`` (D65)."""
    from arc import services
    from arc.models import ArcRequest

    urls = {}
    for result in results:
        if match := re.fullmatch(r"(/[^#?]*?/(\d+)/)(?:[#?].*)?", result.url):
            urls.setdefault(int(match[2]), set()).add(result.url)
    rows = ArcRequest.objects.for_user(user).filter(pk__in=urls)
    return {url for r in rows if services.is_recused(user, r) for url in urls[r.pk]}


def search(user, arguments: dict) -> dict:
    """The portal's search page: every area this person may search, as the
    page lists it, without the people and neighbor-directory areas."""
    from core import search as portal_search

    ct = _ct()
    q = portal_search.clean_query(
        arguments.get("query") if isinstance(arguments.get("query"), str) else ""
    )
    if not q:
        raise ct.ToolError("Say what to search for.")
    problem = portal_search.query_problem(q)
    if problem:
        raise ct.ToolError(
            f"Use at least {portal_search.MIN_LENGTH} letters."
            if problem == "short"
            else f"Use at most {portal_search.MAX_LENGTH} characters."
        )
    found: list[list[dict]] = []
    labels: list[str] = []
    more = []
    for group in portal_search.search(user, q):
        if group.area.key in SEARCH_LEFT_OUT:
            continue
        rows: list[dict] = []
        found.append(rows)
        labels.append(group.area.label)
        recused = _recused_arc(user, group.results) if group.area.key == "arc" else set()
        results = group.results
        if group.area.key == "vendors":
            results = _without_contacts(q, results)
        kept = [r for r in results if group.area.key in NOT_RECORDS or _shows(q, r)]
        # A full list may go on. Only what is listed counts: the page's own "more" can be a
        # result that is left out here.
        if len(kept) >= portal_search.PER_AREA:
            more.append(group.area.label)
        for result in kept:
            if result.url in recused:
                rows.append(
                    {
                        "area": group.area.label,
                        "title": result.title.split(" ", 1)[0],  # ARC-12
                        "you_are_recused": True,
                        "link": ct._link(result.url),
                    }
                )
                continue
            rows.append(
                {
                    "area": group.area.label,
                    "title": _clean(result.title),
                    "detail": _clean(getattr(result, "detail", "")),
                    "snippet": _clean_snippet(result.snippet),
                    "date": ct._when(getattr(result, "date", None)),
                    "link": ct._link(result.url),
                }
            )
    # Each area's best first, so a common word never fills the list with one area;
    # "more_in" names the areas with more on the page.
    total = sum(len(rows) for rows in found)
    mixed = [row for turn in zip_longest(*found) for row in turn if row is not None]
    shown = Counter(row["area"] for row in mixed[: ct.MAX_ROWS])
    more += [
        label
        for label, rows in zip(labels, found, strict=True)
        if len(rows) > shown[label] and label not in more
    ]
    return _page(
        mixed,
        total,
        "search",
        query=names.Shown(q),  # as Claude sent it, or the mask would answer whose name it is
        more_in=more,
        left_out=NOT_BY_NAME,
    )


NOT_BY_NAME = (
    "Owners' names and home addresses can't be searched for through Claude, so nothing is "
    "listed for one, whether or not it is on record. Search for a word or a number, or open "
    "a home by its lot number."
)


def _without_contacts(q: str, results) -> list:
    """The vendors found, each with its services alone beside its name: the search page also
    shows the contact person and the notes, where one may be named."""
    from core.search import snippet
    from operations.models import Vendor

    ids = {r.url: int(m[1]) for r in results if (m := re.search(r"/(\d+)/$", r.url))}
    services = dict(Vendor.objects.filter(pk__in=ids.values()).values_list("pk", "services"))
    return [
        dataclasses.replace(r, snippet=snippet(q, services.get(ids.get(r.url), "")))
        for r in results
    ]


def _shows(q: str, result) -> bool:
    """Only a result that shows ``q`` outside every name and address stays: "es fence" also
    finds "Reyes fence", and the lot number beside it would say whose fence that is."""
    snippet = _whole_words(result.snippet or "")
    text = "\n".join((result.title, getattr(result, "detail", "") or "", snippet))
    # An email address or a phone number that is never shown is never confirmed either.
    text = _hide_contacts(text)
    return q.casefold() in names.current().mask(text, instead="\u2026").casefold()


# --- Architectural review ---------------------------------------------------------------------


def arc_queue(user, arguments: dict) -> dict:
    """The review queue as Architectural review opens it: what needs action,
    soonest decision first."""
    from arc import services
    from arc.models import ArcRequest

    ct = _ct()
    rows = (
        ArcRequest.objects.for_user(user)
        .select_related("lot")
        .filter(state__in=services.NEEDS_ACTION)
        .order_by(F("review_due_on").asc(nulls_last=True), "created_at")
    )
    total = rows.count()
    return _page([arc_row(user, r) for r in rows[: ct.MAX_ROWS]], total, "arc_list")


def arc_row(user, r) -> dict:
    from arc import services, shown

    ct = _ct()
    recused = services.is_recused(user, r)
    item = {
        "number": f"ARC-{r.pk}",
        "home": names.home(r.lot),
        "status": shown.label(r),
        "decision_due": ct._when(shown.decision_due(r)),
        "you_are_recused": recused,
        "link": ct._link(reverse("arc_detail", args=[r.pk])),
    }
    if not recused:  # recused: number, home and status only, as arc_request
        item.update(project=_clean(r.title), types=r.types_display)
    return item


def arc_request(user, arguments: dict) -> dict:
    """One request's summary, as its page shows it to this reviewer."""
    from arc import services, shown
    from arc.models import ArcRequest

    ct = _ct()
    number = arguments.get("number")
    if isinstance(number, str):
        number = number.strip().upper().removeprefix("ARC").strip(" -#")
        number = int(number) if re.fullmatch(r"[0-9]{1,9}", number) else None
    if not isinstance(number, int) or isinstance(number, bool) or number < 1:
        raise ct.ToolError("Give the request's number, such as ARC-12.")
    r = ArcRequest.objects.for_user(user).select_related("lot").filter(pk=number).first()
    if r is None:
        raise ct.ToolError("There is no such request you may open.")
    out = {
        "number": f"ARC-{r.pk}",
        "home": names.home(r.lot),
        "status": shown.label(r),
        "link": ct._link(reverse("arc_detail", args=[r.pk])),
        "shown": 1,
        "note": ct.UNTRUSTED_NOTE,
    }
    if services.is_recused(user, r):
        # Recused (D65): the number, home and status only, as the queue shows.
        out["you_are_recused"] = True
        return out
    out.update(
        {
            "you_are_recused": False,
            "project": _clean(r.title),
            "types": r.types_display,
            "where": r.locations_display,
            "description": _clean(r.description),
            "materials": _clean(r.materials),
            "planned_start": ct._when(r.planned_start),
            "planned_completion": ct._when(r.planned_completion),
            "submitted": ct._when(r.submitted_at),
            "decision_due": ct._when(shown.decision_due(r)),
            "decided": ct._when(r.decided_at),
            "review_round": r.review_round,
        }
    )
    return out


# --- Violations, requests, inspections ---------------------------------------------------------


def violations(user, arguments: dict) -> dict:
    ct = _ct()
    open_only = _bool(arguments, "open_only", True)
    rows = violation_rows(user, open_only)
    total = rows.count()
    items = [violation_row(user, v) for v in rows[: ct.MAX_ROWS]]
    return _page(items, total, "violations", open_only=open_only)


def violation_rows(user, open_only: bool = True):
    from compliance.models import Violation, ViolationState

    rows = Violation.objects.for_user(user).select_related("lot")
    if open_only:
        rows = rows.exclude(
            state__in=(
                ViolationState.CURED,
                ViolationState.UPHELD,
                ViolationState.DISMISSED,
                ViolationState.CLOSED,
            )
        )
    return rows.order_by(F("follow_up_on").asc(nulls_last=True), "-created_at")


def violation_row(user, v) -> dict:
    from core import conflicts

    ct = _ct()
    return {
        "number": v.pk,
        "home": names.home(v.lot),
        "category": v.get_category_display(),
        "status": v.get_state_display(),
        "observed": ct._when(v.observed_on),
        "cure_by": ct._when(v.cure_by),
        # The board's own date, never shown to the member whose home it is (D65).
        "follow_up": None if conflicts.own_matter(user, v) else ct._when(v.follow_up_on),
        "description": names.Shown(_cut(_clean(v.description), 500)),
        "link": ct._link(reverse("violation_detail", args=[v.pk])),
    }


def owner_requests(user, arguments: dict) -> dict:
    ct = _ct()
    rows = request_rows(user)
    return _page([request_row(r) for r in rows[: ct.MAX_ROWS]], rows.count(), "requests")


def request_rows(user):
    from operations.models import OPEN_REQUEST_STATES, OwnerRequest

    return (
        OwnerRequest.objects.for_user(user)
        .select_related("lot")
        .filter(state__in=OPEN_REQUEST_STATES)
        # Not answered yet first; an answered one's date is past and says nothing.
        .order_by(
            F("first_response_at").asc(nulls_first=True),
            F("respond_by").asc(nulls_last=True),
            "created_at",
        )
    )


def request_row(r) -> dict:
    ct = _ct()
    return {
        "number": r.pk,
        "home": names.home(r.lot if r.lot_id else None),
        "type": r.get_request_type_display(),
        "subject": _clean(r.subject),
        "status": r.get_state_display(),
        "respond_by": ct._when(r.respond_by) if r.first_response_at is None else None,
        "assigned": r.assignee_id is not None,
        "answered": r.first_response_at is not None,
        "link": ct._link(reverse("request_detail", args=[r.pk])),
    }


def inspections(user, arguments: dict) -> dict:
    from operations import inspections as svc
    from operations.inspection_models import Reason

    ct = _ct()
    today = timezone.localdate()
    plans = list(svc.plans_for(user).filter(active=True).order_by("title"))
    storms: dict[int, list] = {}  # after a storm: due on the page beside the schedule
    for due in svc.due_list(plans, today, window=False):
        if due.reason == Reason.STORM:
            storms.setdefault(due.plan.pk, []).append(ct._when(due.when))
    items = []
    for plan in plans[: ct.MAX_ROWS]:
        last = svc.last_filed(plan)
        items.append(
            {
                "plan": _clean(plan.title),
                "kind": plan.get_kind_display(),
                "schedule": svc.schedule_words(plan),
                "next_due": ct._when(svc.next_round(plan, today)),
                "after_storm_due": storms.get(plan.pk, []),
                "last_filed": ct._when(last.filed_at) if last is not None else None,
                "link": ct._link(reverse("inspection_plan", args=[plan.pk])),
            }
        )
    return _page(items, len(plans), "inspections")


# --- Meetings and votes --------------------------------------------------------------------------


def meetings(user, arguments: dict) -> dict:
    """Meetings in the last ``past_days`` (30) and the next ``days`` (90)."""
    import datetime

    from governance.models import Meeting

    ct = _ct()
    past = _whole(arguments, "past_days", 0, 366)
    ahead = _whole(arguments, "days", 1, 366)
    now = timezone.now()
    since = now - datetime.timedelta(days=30 if past is None else past)
    until = now + datetime.timedelta(days=90 if ahead is None else ahead)
    rows = (
        Meeting.objects.for_user(user)
        .filter(starts_at__gte=since, starts_at__lte=until)
        .order_by("starts_at")
    )
    total = rows.count()
    items = [
        {
            "number": m.pk,
            "title": _clean(m.title),
            "kind": m.get_kind_display(),
            "starts": ct._when(m.starts_at),
            "status": m.get_status_display(),
            "notice_sent": m.notice_sent_at is not None,
            "minutes_filed": m.minutes_document_id is not None,
            "link": ct._link(reverse("meeting_detail", args=[m.pk])),
        }
        for m in rows[: ct.MAX_ROWS]
    ]
    return _page(items, total, "meetings")


def elections(user, arguments: dict) -> dict:
    """Elections not yet certified, then the last certified ones."""
    from governance.models import Election, ElectionState

    ct = _ct()
    now = timezone.now()
    rows = Election.objects.order_by(F("certified_at").desc(nulls_first=True), "-created_at")
    total = rows.count()
    items = [
        {
            "title": _clean(e.title),
            "status": "Voting not open yet"
            if e.state == ElectionState.VOTING and e.voting_opens_at and e.voting_opens_at > now
            else e.get_state_display(),
            "seats": e.seats,
            "nominations_close": ct._when(e.nominations_close_at),
            "voting_opens": ct._when(e.voting_opens_at),
            "voting_closes": ct._when(e.voting_closes_at),
            "certified": ct._when(e.certified_at),
            "link": ct._link(reverse("election_detail", args=[e.pk])),
        }
        for e in rows[: ct.MAX_ROWS]
    ]
    return _page(items, total, "elections")


# --- Money -------------------------------------------------------------------------------------


def delinquency(user, arguments: dict) -> dict:
    """Homes past due, as Collections lists them: what is open by age, then the
    former owners who still owe on an account closed at a sale."""
    from core import conflicts
    from ledger import collection_policy as cp
    from ledger import former_owners, services

    ct = _ct()
    on = cp.active()
    lines = cp.timelines() if on else {}
    rows = services.delinquent_lots(min_age_days=1 if on else 30)
    if on:
        rows = [r for r in rows if r[0].pk in lines and lines[r[0].pk].past_due_cents > 0]
    items = []
    totals = dict.fromkeys(services.BUCKETS, 0)
    for lot, balance, a in rows:
        for b in services.BUCKETS:
            totals[b] += a[b]
        # Nobody reads the board's next step about their own home here (D65).
        line = None if conflicts.own_matter(user, lot) else lines.get(lot.pk)
        items.append(
            {
                "home": names.home(lot),
                "balance": _dollars(balance),
                "by_age": {label: _dollars(c) for label, c in services.aging_columns(a)},
                "status": _clean(line.status) if line else "",
                "next_step": _clean(line.next_label) if line else "",
                "next_step_on": ct._when(line.due_on) if line else None,
                "link": ct._link(reverse("lot_ledger", args=[lot.pk])),
            }
        )
    former = [
        {
            "home_sold": names.home(row.lot),
            "account": row.account.number,
            "balance": _dollars(row.balance_cents),
            "past_due": _dollars(row.past_due_cents),
            "days_past_due": row.days_past_due,
            "status": _clean(former_owners.status_for(user, row)),
            "link": ct._link(reverse("lot_ledger", args=[row.lot.pk])),
        }
        for row in former_owners.standings()
    ]
    return _page(
        items,
        len(items),
        "collections",
        homes=len(items),
        lists="every home past due" if on else "homes with something open over 30 days",
        former_owners_still_owing=former[: ct.MAX_ROWS],
        former_owners_count=len(former),
        open_by_age={label: _dollars(c) for label, c in services.aging_columns(totals)},
    )


def payables(user, arguments: dict) -> dict:
    """Unpaid vendor bills by age, as Payables aging shows them today."""
    from ledger import payables as svc

    ct = _ct()
    data = svc.aging(timezone.localdate())
    groups = []
    for group in data["groups"]:
        groups.append(
            {
                "group": group.label,
                "total": _dollars(group.total),
                "by_age": {
                    label: _dollars(group.buckets[key])
                    for key, label in zip(data["bucket_keys"], data["bucket_labels"], strict=True)
                },
                "vendors": [
                    {"vendor": _clean(row.vendor.name), "owed": _dollars(row.total)}
                    for row in group.vendors[: ct.MAX_ROWS]
                ],
                "vendor_count": len(group.vendors),
            }
        )
    return {
        "as_of": ct._when(data["as_of"]),
        "shown": sum(len(g["vendors"]) for g in groups),
        "groups": groups,
        "page": ct._page_url("payables_aging"),
        "note": ct.UNTRUSTED_NOTE,
    }
