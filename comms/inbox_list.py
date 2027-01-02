"""The Inbox page's views, toolbar and counts (D200, owner 2026-12-10).

The owner approved one row of views over one toolbar ("build it"): Needs
reply, Mine, Owners, Vendors, Unknown senders and Records requests, with
Held replies, Not yet sorted, Filed, Junk and Everything under "More"; then
search, Sort and Show as GET parameters that keep the view. A layout and
navigation change only: every row still comes through its kind's scoped
queryset (``comms.inbox_one`` and ``comms.inbox_ui``), and every action stays
on the item's own page with its own permission.

Each view maps to a filter that existed before (``VIEW_SOURCES``); the old
addresses (``?f=`` and ``?tab=``) redirect here (``new_address``). Counts
show what is waiting, never totals, in a fixed number of queries however many
rows there are, and only what the viewer may see.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass
from types import SimpleNamespace
from urllib.parse import urlencode

from django.db.models import Count, Min, Q
from django.urls import reverse
from django.utils import timezone

from accounts.services import set_inbox_sort
from comms import inbox_one
from core import policy
from core.scoping import system_access

INTRO = (
    "Mail sent to the association. Reply, assign it to someone, or file it with a home or vendor."
)
FOOTNOTE = (
    "Counts show what is waiting, not the total. A conversation leaves “Needs reply” when "
    "someone answers it or files it."
)

MAIN = ("needs", "mine", "owners", "vendors", "unknown", "records")
MORE = ("held", "unsorted", "filed", "junk", "all")
# view -> ("one", inbox_one filter) or ("folder", inbox_ui tab key)
VIEW_SOURCES = {
    "needs": ("one", "needs"),
    "mine": ("one", "mine"),
    "owners": ("one", "owners"),
    "vendors": ("one", "vendors"),
    "unknown": ("one", "unmatched"),
    "records": ("one", "records"),
    "held": ("folder", "held"),
    "unsorted": ("folder", "other"),
    "filed": ("folder", "filed"),
    "junk": ("folder", "filed"),  # narrowed to mail filed automatically
    "all": ("folder", "all"),
    "snoozed": ("folder", "snoozed"),
}
LABELS = {
    "needs": (
        "Needs reply",
        "Owners' questions waiting on the board, and email waiting to be sorted",
    ),
    "mine": ("Mine", "Questions assigned to you and email you are handling"),
    "owners": ("Owners", "Owners' questions and email from people on a deed today"),
    "vendors": (
        "Vendors",
        "Email from vendors and from known people who are not owners (tenants, former owners)",
    ),
    "unknown": (
        "Unknown senders",
        "Email from addresses the portal does not know: never treated as an owner until "
        "matched to a person or home",
    ),
    "records": (
        "Records requests",
        "Owners' requests to inspect the association's records, with the deadline "
        f"({inbox_one.RECORDS_CITATION})",
    ),
    "held": (
        "Held replies",
        "Replies that wait: not confirmed by the mail server, from someone who cannot post "
        "there, or a staff member's reply to confirm",
    ),
    "unsorted": (
        "Not yet sorted",
        "Email not to a topic address and not from a known person: spam, typos and new "
        "senders. Block a sender or delete junk here; anything else is filed",
    ),
    "filed": ("Filed", "Sorted and kept"),
    "junk": (
        "Junk",
        "Bulk and marketing mail, automatic replies and bounces, filed automatically: open "
        "one to delete it or block the sender",
    ),
    "all": ("Everything", "Every email you can see, waiting, filed or part of an item"),
    "snoozed": ("Snoozed", "Back in the Inbox on its date"),
}
# Views whose rows wait (a count and the Waiting column); the rest show dates.
NOT_WAITING = ("filed", "junk", "all", "snoozed")
SORTS = (
    ("oldest", "Oldest waiting first"),
    ("newest", "Newest first"),
    ("due", "Reply due soonest"),
)
SHOWS = (
    ("", "Everyone's"),
    ("unassigned", "Not assigned"),
    ("assigned", "Assigned to someone"),
    ("files", "With attachments"),
)
LATE_DAYS = 3  # with no reply-time setting, a row is late after this many days
OLD_TABS = {"held": "held", "other": "unsorted", "filed": "filed", "snoozed": "snoozed"}
OLD_FILTERS = {"unmatched": "unknown"}
KEPT = ("q", "sort", "show", "tag", "closed", "group", "page")


# --- Views ------------------------------------------------------------------------------------


@dataclass
class View:
    key: str
    label: str
    help: str
    count: int | None = None  # None: no count (not a waiting view)
    badge: str = ""  # the count's words when more than a number ("1 due Fri")
    tone: str = ""
    more: bool = False

    @property
    def option(self) -> str:
        """The phone's View select: "Needs reply (12)"."""
        if self.badge:
            return f"{self.label} ({self.badge})"
        return f"{self.label} ({self.count})" if self.count else self.label


def is_topic(key: str) -> bool:
    return key.startswith("t-") and len(key) > 2


def source(key: str) -> tuple[str, str] | None:
    if is_topic(key):
        return ("folder", key)
    return VIEW_SOURCES.get(key)


def view_keys(user, request=None) -> tuple[list[str], list[str]]:
    """``(main, more)``: the views this person has. An ARC reviewer who is
    nothing else keeps the ARC topic views only (as before D179)."""
    from comms import inbox_ui

    email = inbox_one.email_on(user, request)
    main: list[str] = []
    more: list[str] = []
    topics = [f"t-{t.local_part}" for t in inbox_ui.topics_for(user)] if email else []
    if inbox_one.unified(user, request):
        main = ["needs", "mine", "owners"]
        if email:
            main += ["vendors", "unknown"]
        if inbox_one.records_on(user, request):
            main.append("records")
        if email and inbox_ui.sees_all(user):
            more = list(MORE)
        more += topics
    else:
        main = topics
    if email and main + more and _snoozed_any(user, request):
        more.append("snoozed")
    return main, more


def views(user, request=None) -> list[View]:
    """Every view this person has, with what waits in each."""
    from comms import inbox_ui

    main, more = view_keys(user, request)
    n = counts(user, request)
    topics = {f"t-{t.local_part}": t for t in inbox_ui.topics_for(user)}
    out = []
    for key in main + more:
        if key in topics:
            t = topics[key]
            label, help_text = f"{t.local_part}@", (t.label or t.get_kind_display())
        else:
            label, help_text = LABELS[key]
        v = View(key, label, help_text, n.get(key), more=key in more)
        if key == "records" and v.count:
            v.badge, v.tone = records_badge(v.count, n.get("records_due"))
        out.append(v)
    return out


def records_badge(count: int, due_on, today=None) -> tuple[str, str]:
    """The Records requests count with its nearest deadline: "1 due Fri"."""
    if due_on is None:
        return str(count), "warning"
    today = today or timezone.localdate()
    left = (due_on - today).days
    if left < 0:
        return f"{count}, past due", "danger"
    if left == 0:
        return f"{count} due today", "danger"
    when = f"{due_on:%a}" if left <= 6 else f"{due_on:%b} {due_on.day}"
    return f"{count} due {when}", "warning" if left <= 3 else "neutral"


# --- Counts -----------------------------------------------------------------------------------


def counts(user, request=None) -> dict:
    """What waits in each view this person has (kept on the request):
    open owner questions and waiting email conversations, each once; open
    records requests and their nearest deadline (``records_due``). Filed,
    Junk, Everything and Snoozed have no count. A fixed number of queries
    however many rows (``test_inbox_views_090``)."""
    cached = getattr(request, "_inbox_view_counts", None) if request is not None else None
    if cached is not None:
        return cached
    from comms import inbox_speed, inbox_ui

    out: dict = dict.fromkeys(MAIN, 0)
    open_q, mine_q = _question_counts(user)
    out["needs"] += open_q
    out["owners"] += open_q
    out["mine"] += mine_q
    if inbox_one.email_on(user, request):
        waiting = inbox_ui._waiting(user)
        most = inbox_speed.GROUP_ROWS_MAX
        light = list(waiting.values(*inbox_speed.LIGHT, "sender_address")[:most])
        groups = inbox_speed.group(light)
        sorts = inbox_one.sort_conversations(groups, light)
        claims = inbox_speed.claims_for([r["pk"] for r in light]) if light else {}
        for g in groups:
            out["needs"] += 1
            kind = sorts[g.newest].group
            out["unknown" if kind == "unmatched" else kind] += 1
            holder = next((claims[i] for i in g.ids if i in claims), None)
            if holder is not None and holder.actor_id == user.pk:
                out["mine"] += 1
        main, more = view_keys(user, request)
        for key in more + main:
            src = source(key)
            if src and src[0] == "folder" and key not in NOT_WAITING:
                rows = inbox_ui.tab_rows(user, src[1])
                if rows is not None:
                    light = list(rows.values(*inbox_speed.LIGHT)[:most])
                    out[key] = len(inbox_speed.group(light))
    if inbox_one.records_on(user, request):
        from governance.models import RecordsRequest

        agg = (
            RecordsRequest.objects.for_user(user)
            .filter(state__in=inbox_one.OPEN_RECORDS_STATES)
            .aggregate(n=Count("id"), due=Min("due_on"))
        )
        out["records"], out["records_due"] = agg["n"], agg["due"]
    if request is not None:
        request._inbox_view_counts = out
    return out


def _question_counts(user) -> tuple[int, int]:
    """Open owner questions the person may see, and those assigned to them
    (one query)."""
    if not inbox_one.portal_on(user):
        return 0, 0
    from operations.models import OPEN_REQUEST_STATES, OwnerRequest

    me = policy.roles_for(user).person_id
    rows = OwnerRequest.objects.for_user(user).filter(state__in=OPEN_REQUEST_STATES)
    if not me:
        return rows.count(), 0
    agg = rows.aggregate(n=Count("id"), mine=Count("id", filter=Q(assignee_id=me)))
    return agg["n"] or 0, agg["mine"] or 0


def _snoozed_any(user, request=None) -> bool:
    cached = getattr(request, "_inbox_snoozed_any", None) if request is not None else None
    if cached is not None:
        return cached
    from comms import inbox_ui

    found = inbox_ui._snoozed(user).exists()
    if request is not None:
        request._inbox_snoozed_any = found
    return found


def sidebar_count(user, request=None) -> int:
    """The Inbox menu entry's count (D200): the same as "Needs reply" (open
    owner questions and waiting email conversations), for those who answer
    them (``request.manage`` or ``inbox.act``). The auditor reads the Inbox
    but answers nothing (0); Homeowner Mode has no Inbox (0)."""
    from core import my_items

    side = hasattr(request, "session") and my_items.view_side(request)
    if side == my_items.HOME:
        return 0
    if not inbox_one.portal_on(user):
        questions = 0
    else:
        # Read by My items' owner-request query on the same page (no extra query).
        questions = getattr(user, "_open_question_count", None)
        if questions is None:
            questions = _question_counts(user)[0]
    return questions + my_items.inbox_waiting(user, request)


# --- Old addresses ----------------------------------------------------------------------------


def new_address(params) -> str | None:
    """The new address for an old Inbox link (``?f=`` filters and ``?tab=``
    email folders, 0.70.0-0.89.0), or None when it is already new."""
    if "f" not in params and "tab" not in params:
        return None
    if "tab" in params:
        tab = params.get("tab", "")
        bulk = tab == "filed" and params.get("show") == "bulk"
        view = "junk" if bulk else OLD_TABS.get(tab, tab)
    else:
        f = params.get("f", "")
        view = OLD_FILTERS.get(f, f)
    query = {"view": view} if view else {}
    for k in KEPT:
        value = params.get(k)
        if value and not (k == "show" and value == "bulk"):
            query[k] = value
    return reverse("inbox") + ("?" + urlencode(query) if query else "")


def address(view: str, **params) -> str:
    query = {"view": view, **{k: v for k, v in params.items() if v}}
    return reverse("inbox") + "?" + urlencode(query)


# --- Rows: sort, show, waiting ----------------------------------------------------------------


def default_sort(view: str, *, closed: bool = False) -> str:
    if view == "records":
        return "due"
    if view in ("filed", "junk", "all") or closed:
        return "newest"
    return "oldest"


def own_sort(user, view: str, *, closed: bool = False) -> str:
    """The order a view opens in for this login (D-INBOX-SORT): the sort they chose last, in any
    view, else the view's own. Nothing is due in Filed, Junk, Everything, Snoozed and closed
    questions, so "Reply due soonest" leaves those as they were."""
    chosen = getattr(user, "inbox_sort", "")
    if chosen not in dict(SORTS) or (chosen == "due" and (view in NOT_WAITING or closed)):
        return default_sort(view, closed=closed)
    return chosen


def clean_sort(value, user, view: str, *, closed: bool = False) -> str:
    return value if value in dict(SORTS) else own_sort(user, view, closed=closed)


def take_sort(user, params) -> tuple[dict, bool]:
    """The toolbar's GET without its sort fields, and whether its sort was a new choice, now
    saved for this login (D-INBOX-SORT).

    The toolbar always sends Sort, also when someone only searched or changed the view, so it
    says with ``sort_was`` which order the page was showing: only another one is a choice. A
    link with ``?sort=`` shows that order without saving it, and ``sort_once`` carries it
    through the next search or change of the View select."""
    if "sort_was" not in params:
        return params, False
    params = params.copy()
    was = params.pop("sort_was")[-1]
    once = params.pop("sort_once", None)
    sort = params.get("sort", "")
    if sort not in dict(SORTS) or sort == was:
        if not once:
            params.pop("sort", None)
        return params, False
    params.pop("sort")
    set_inbox_sort(user, sort)
    if sort != own_sort(user, params.get("view", ""), closed=params.get("closed") == "1"):
        params["sort"] = sort  # "due" where nothing is due: shown this once
    return params, True


def clean_show(value) -> str:
    return value if value in dict(SHOWS) else ""


def sort_rows(rows: list, sort: str) -> list:
    if sort == "newest":
        return sorted(rows, key=lambda r: r.since, reverse=True)
    if sort == "due":
        far = datetime.date.max
        return sorted(rows, key=lambda r: (r.reply_by or far, r.since))
    return sorted(rows, key=lambda r: r.since)


def show_rows(rows: list, show: str) -> list:
    if show == "unassigned":
        return [r for r in rows if not r.holder]
    if show == "assigned":
        return [r for r in rows if r.holder]
    if show == "files":
        return [r for r in rows if r.files]
    return rows


def waiting_words(row, days_setting: int | None, now=None) -> dict:
    """The Waiting column: "5 hours", "3 days"; late (red, with words) past
    the reply-time setting when there is one, else after ``LATE_DAYS``."""
    now = now or timezone.now()
    since = row.since
    delta = now - since if since else datetime.timedelta(0)
    days = delta.days
    if delta < datetime.timedelta(hours=1):
        text = "Under an hour"
    elif days < 1:
        hours = int(delta.total_seconds() // 3600)
        text = f"{hours} hour{'s' if hours != 1 else ''}"
    else:
        text = f"{days} day{'s' if days != 1 else ''}"
    limit = days_setting or LATE_DAYS
    late = row.late if row.late is not None else days >= limit
    if not late:
        why = ""
    elif row.kind == "records":
        why = "past its deadline"
    elif row.kind == "request" and row.reply_by:
        why = "past its respond-by date"
    elif days_setting:
        why = f"past the {limit}-day reply time"
    else:
        why = f"waiting {limit} days or more"
    return {"text": text, "late": bool(late), "why": why}


def email_search(rows, q: str):
    """Search email by sender, home, subject and words (and a current tag's
    name): ``inbox_ui.search`` and the homes of the people it is matched to."""
    from comms import inbox_ui

    q = inbox_one._clean(q)
    if not q:
        return rows
    ids = _emails_from_homes(q)
    found = inbox_ui.search(rows, q).values("pk")
    return rows.filter(Q(pk__in=found) | Q(pk__in=ids))


def _emails_from_homes(q: str) -> list[int]:
    """Emails matched to someone on the deed of a home whose address has
    ``q`` (two queries; the caller's own scoping still decides what shows)."""
    from comms.models import InboundEmailPerson
    from community.models import Ownership

    with system_access("inbox search by home"):
        people = list(
            Ownership.objects.active()
            .filter(lot__street_address__icontains=q)
            .values_list("person_id", flat=True)[:500]
        )
        if not people:
            return []
        return list(
            InboundEmailPerson.objects.filter(person_id__in=people).values_list(
                "email_id", flat=True
            )[:5000]
        )


def folder_rows(user, entries, view: str, *, claims, see_claims, files, tags_of, phishing):
    """Rows for an email folder view from ``(email, group or None)`` pairs."""
    from comms import inbox_speed, inbox_ui

    groups = [g if g else SimpleNamespace(ids=[e.pk], newest=e.pk) for e, g in entries]
    light = [{"pk": e.pk, "sender_address": e.sender_address} for e, _ in entries]
    sorts = inbox_one.sort_conversations(groups, light)
    days = inbox_speed.response_days()
    waits = view not in NOT_WAITING
    out = []
    for (e, g), grp in zip(entries, groups, strict=True):
        ids = list(grp.ids)
        holder = next((claims[i] for i in ids if i in claims), None)
        sort = sorts[e.pk]
        since = g.oldest_at if g else e.imported_at
        out.append(
            inbox_one.Row(
                kind="email",
                pk=e.pk,
                title=e.subject or "(no subject)",
                url=reverse("inbox_email", args=[e.pk]),
                since=since if waits else e.received_at,
                sources=[inbox_one.SOURCE_EMAIL],
                who=sort.who or inbox_one._sender_words(e),
                holder=inbox_speed.holder_name(holder, user) if holder else "",
                count=len(ids),
                group=sort.group,
                mine=bool(holder and holder.actor_id == user.pk),
                phishing=bool(phishing.get(e.pk)),
                phishing_reasons=list(phishing.get(e.pk) or []),
                not_checked=e.auth == "not_checked" or bool(getattr(grp, "unchecked", False)),
                role=sort.role,
                place=sort.place,
                preview=inbox_ui.first_line(e),
                files=sum(files.get(i, 0) for i in ids),
                unknown=sort.group == "unmatched",
                reply_by=(
                    timezone.localtime(since).date() + datetime.timedelta(days=days)
                    if days and waits
                    else None
                ),
                ids=ids,
                tags=tags_of.get(e.pk, []),
                snoozed_until=getattr(e, "_snooze_until", None) if view == "snoozed" else None,
                claimable=bool(see_claims and not holder and view not in ("filed", "junk", "all")),
                vote_reply=e.hold == "vote_reply",
                bulk=inbox_ui.filed_automatically(e),
                waiting=waits,
            )
        )
    return out
