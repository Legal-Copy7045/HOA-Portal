"""What happened (owner, 2026-12-02): the board-wide activity page
(``core.activity``). Board, manager and auditor; everyone else 404."""

from __future__ import annotations

import datetime

from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import render
from django.utils import timezone

from core import activity


@login_required
def board_activity(request):
    user = request.user
    if not activity.may_open(user):
        raise Http404
    from core import dashboard_zones as zones
    from core.lists import paginate

    previous = zones.previous_sign_in(user)
    span = request.GET.get("range") or "since"
    if span not in activity.RANGES:
        span = "since"
    since = None
    if span == "since":
        since = previous or timezone.now() - datetime.timedelta(days=30)
    elif span == "30":
        since = timezone.now() - datetime.timedelta(days=30)
    kind = request.GET.get("kind") or ""
    if kind not in activity.KINDS:
        kind = ""
    q = (request.GET.get("q") or "").strip()[:100]
    rows = activity.feed(user, since=since, kind=kind, q=q)
    page = paginate(request, rows, per_page=activity.PAGE_SIZE)
    activity.mark_recused(user, page.object_list)
    return render(
        request,
        "core/board_activity.html",
        {
            "page": page,
            "rows": page.object_list,
            "total": len(rows),
            "kinds": activity.KINDS,
            "kind": kind,
            "ranges": activity.RANGES,
            "span": span,
            "since": since,
            "since_words": zones.since_words(previous) if previous else "",
            "q": q,
        },
    )
