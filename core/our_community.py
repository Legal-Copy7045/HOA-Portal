"""Our community (0.81.0, owner request 2026-12-06): one page of what is
going on, for owners and tenants (and the board and staff in Owner mode).

Each card is drawn only where the viewer's role may open the page it links
to (``core.policy.can``) and that page's feature is on (``core.features``):
Coming up, Have your say, Board and committees, Neighbor directory, Places
to book, Community projects and Latest announcements. Every row comes from the same scoped
reads and services as the page it links to; nothing here writes.

Neighbor directory is a count only: names stay on the directory with its
opt-in (owner decision 2026-12-06).

0.89.0 (owner 2026-12-09): this page and the About the community hub are one
page. The hub's two tiles are cards here: Board and committees (the
committees card, renamed, with the board first) and the owner directory (the
Neighbor directory card); ``/community-info/`` redirects here.
"""

from __future__ import annotations

import datetime

from django.urls import reverse
from django.utils import timezone

from core import features, policy

AHEAD_DAYS = 21  # "the next few weeks"
COMING_LIMIT = 6
SAY_LIMIT = 5
SHORT_LIMIT = 3  # Community projects and Latest announcements


def build(user, request=None, *, today: datetime.date | None = None) -> dict:
    """The page's cards; a card the viewer may not open, or whose feature
    is off, is ``None`` (not drawn)."""
    today = today or timezone.localdate()

    def on(url_name: str) -> bool:
        return features.url_name_enabled(url_name, request)

    return {
        "coming": _coming(user, today, on),
        "say": _say(user, request, on),
        "committees": _board_and_committees(user, request, on),
        "neighbors": _neighbors(user, on),
        "places": _places(user, on),
        "projects": _projects(user, on),
        "upkeep": _upkeep(user, on),
        "news": _news(user, on),
    }


def _day_chip(day: datetime.date) -> str:
    return f"{day:%b} {day.day}".upper()


def _coming(user, today, on) -> dict | None:
    """Meetings and events the viewer may see (the Calendar's own rows) in
    the next three weeks, with RSVP and What to bring where they exist."""
    if not policy.can(user, "calendar.view") or not on("calendar"):
        return None
    from core.dashboard_zones import _time_words, calendar_rows

    end = today + datetime.timedelta(days=AHEAD_DAYS)
    rows = []
    for r in calendar_rows(user):
        day = timezone.localtime(r["starts_at"]).date()
        if r["cancelled"] or not today <= day <= end:
            continue
        kind = "Meeting" if r["kind"] == "meeting" else "Event"
        row = {
            "chip": _day_chip(day),
            "title": r["title"],
            "url": r["url"],
            "detail": " · ".join(x for x in (kind, _time_words(r["starts_at"])) if x),
            "rsvp_url": "",
            "bring_url": "",
        }
        event = r.get("event")
        if r["kind"] == "event" and event is not None:
            if event.rsvp_enabled and policy.can(user, "event.rsvp"):
                row["rsvp_url"] = r["url"] + "#rsvp"
            if event.hosted_by_id and policy.can(user, "event.bring"):
                row["bring_url"] = r["url"] + "#bring"
        rows.append(row)
        if len(rows) >= COMING_LIMIT:
            break
    return {"rows": rows, "all_url": reverse("calendar")}


def _say(user, request, on) -> dict | None:
    """Votes, elections and surveys open now that the viewer can see (the
    same reads as Votes and surveys)."""
    can_votes = policy.can(user, "vote.view")
    shown = {
        "votes": can_votes and features.enabled("votes", request) and on("vote_detail"),
        "elections": can_votes and features.enabled("elections", request) and on("election_detail"),
        "surveys": policy.can(user, "survey.view")
        and features.enabled("surveys", request)
        and on("survey_detail"),
    }
    if not any(shown.values()) or not on("voting"):
        return None
    from core.dates import short_date

    now = timezone.now()
    rows = []
    if shown["votes"]:
        from django.db.models import Q

        from governance.models import Vote, VoteKind, VoteStatus

        # Open now only, filtered before the cut (0.81.0 review R-3).
        for v in (
            Vote.objects.filter(status=VoteStatus.OPEN, kind=VoteKind.FORMAL)
            .filter(Q(opens_at__isnull=True) | Q(opens_at__lte=now))
            .order_by("closes_at", "id")[:SAY_LIMIT]
        ):
            rows.append(
                {
                    "kind": "Vote",
                    "title": v.title,
                    "url": reverse("vote_detail", args=[v.pk]),
                    "when": f"Closes {short_date(timezone.localtime(v.closes_at).date())}"
                    if v.closes_at
                    else "",
                }
            )
    if shown["elections"]:
        from django.db.models import Q

        from governance.models import Election, ElectionState

        for e in (
            Election.objects.filter(state__in=[ElectionState.NOMINATIONS, ElectionState.VOTING])
            .exclude(
                Q(state=ElectionState.VOTING)
                & Q(voting_opens_at__isnull=False)
                & Q(voting_opens_at__gt=now)
            )
            .order_by("id")[:SAY_LIMIT]
        ):
            closes = e.voting_closes_at if e.state == ElectionState.VOTING else None
            rows.append(
                {
                    "kind": "Election",
                    "title": e.title,
                    "url": reverse("election_detail", args=[e.pk]),
                    "when": f"Closes {short_date(timezone.localtime(closes).date())}"
                    if closes
                    else e.get_state_display(),
                }
            )
    if shown["surveys"]:
        from governance import surveys

        for s in surveys.visible_surveys(user):
            if s.phase != "open":
                continue
            rows.append(
                {
                    "kind": "Survey",
                    "title": s.title,
                    "url": reverse("survey_detail", args=[s.pk]),
                    "when": f"Closes {short_date(s.closes_on)}",
                }
            )
    return {"rows": rows[:SAY_LIMIT], "more": len(rows) > SAY_LIMIT, "all_url": reverse("voting")}


def _board_and_committees(user, request, on) -> dict | None:
    """Board and committees (0.89.0, owner 2026-12-09): the Board first, then
    every active committee, each a link to its page; one short purpose line,
    no members and no message button. A committee's own space opens for its
    members and the board (``can_open``); anyone else is taken to its part of
    the Board and committees page. The card was the About the community
    hub's Board and committees tile, so it follows that page's permission and
    switch."""
    if not policy.can(user, "board_committees.view") or not on("board_and_committees"):
        return None
    page = reverse("board_and_committees")
    rows = [
        {
            "key": "board",
            "name": "Board of directors",
            "purpose": "Who is on the board and their offices.",
            "url": page + "#board-h",
        }
    ]
    if features.enabled("committees", request):
        from governance import services as governance

        for c in governance.committees_public(actor=user):
            committee = c["committee"]
            rows.append(
                {
                    "key": f"committee-{committee.pk}",
                    "name": committee.name,
                    "purpose": committee.purpose,
                    "url": reverse("committee_detail", args=[committee.pk])
                    if c["can_open"]
                    else f"{page}#committee-{committee.pk}",
                }
            )
    return {"rows": rows, "all_url": page}


def _neighbors(user, on) -> dict | None:
    """The Neighbor directory as a count of the people who share their
    details: no names here (owner decision 2026-12-06)."""
    if not policy.can(user, "directory.view") or not on("directory"):
        return None
    from community.services import directory_count

    return {"count": directory_count(), "url": reverse("directory")}


def _places(user, on) -> dict | None:
    if not policy.can(user, "reservation.view") or not on("reservations"):
        return None
    from community import reservations

    url = reverse("reservations")
    areas = reservations.bookable_areas()
    # Book only where the bookings page would offer a form: a lot this
    # person may book for (0.81.0 review R-4).
    can_book = policy.can(user, "reservation.request") and any(
        reservations.bookable_lot_ids(user, rules) for _area, rules in areas
    )
    return {
        "rows": [{"name": area.name} for area, _rules in areas],
        "url": url,
        "can_book": can_book,
    }


def _projects(user, on) -> dict | None:
    if not policy.can(user, "capital_project.view_summary") or not on("community_projects"):
        return None
    from operations import capital_projects

    rows, total = capital_projects.owner_titles(SHORT_LIMIT)
    return {"rows": rows, "total": total, "all_url": reverse("community_projects")}


def _upkeep(user, on) -> dict | None:
    """D-INSPECT (owner 2026-12-18, "Short status"): when each common area
    was last inspected, the result, problems being fixed, the next round.
    The full records are the board's, asked for through a records request."""
    if not policy.can(user, "inspection.status") or not on("inspections"):
        return None
    from operations import inspections

    rows = inspections.owner_status()
    if not rows:
        return None
    # Only someone who may file a records request gets the link (a tenant or
    # the auditor would land on a refused page; CI page crawl, PR 236).
    may_ask = on("records_requests") and policy.can(user, "records_request.submit")
    ask = reverse("records_requests") if may_ask else ""
    return {"rows": rows, "ask_url": ask}


def _news(user, on) -> dict | None:
    """The newest announcements in the viewer's audience, not expired."""
    if not policy.can(user, "announcement.view") or not on("announcements"):
        return None
    from django.db.models import Q

    from comms.models import Announcement
    from comms.services import hidden_ids

    rows = list(
        Announcement.objects.for_user(user)
        .current()
        .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=timezone.now()))
        .exclude(pk__in=hidden_ids(user))  # what they hid on the dashboard (review R-5)
        .order_by("-published_at", "-id")[:SHORT_LIMIT]
    )
    return {"rows": rows, "all_url": reverse("announcements")}
