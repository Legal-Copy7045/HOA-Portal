"""Site use: reading the daily counts and deleting old ones (owner 2026-12-05).

Every number shown or exported goes through ``shown()``: a count under 3
reads "fewer than 3" (owner: "so a single person's habits cannot be read
off"). The board reads this (``analytics.view``)."""

from __future__ import annotations

import csv
import datetime
import io
from collections import defaultdict
from dataclasses import dataclass

from dateutil.relativedelta import relativedelta
from django.db.models import Sum
from django.utils import timezone

from analytics.models import DailyCount
from analytics.recorder import DEVICES, ROLE_LABELS, ROLES, SIGNED_OUT
from core import policy

PERMISSION = "analytics.view"
KEEP_MONTHS = 13
SMALL = 3
FEWER = "fewer than 3"
DEFAULT_DAYS = 30
TOP = 25


def shown(n: int) -> str:
    """A count as the page and the export show it."""
    return FEWER if 0 < n < SMALL else str(n)


@dataclass(frozen=True)
class Filters:
    start: datetime.date
    end: datetime.date
    role: str = ""  # "" = every role
    device: str = ""  # "" = both

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1


def parse_filters(params) -> Filters:
    today = timezone.localdate()
    oldest = today - relativedelta(months=KEEP_MONTHS)

    def day(key, default):
        try:
            value = datetime.date.fromisoformat((params.get(key) or "").strip())
        except ValueError:
            return default
        return min(max(value, oldest), today)

    end = day("to", today)
    start = day("from", end - datetime.timedelta(days=DEFAULT_DAYS - 1))
    if start > end:
        start, end = end, start
    role = params.get("role", "")
    device = params.get("device", "")
    return Filters(
        start=start,
        end=end,
        role=role if role in ROLES else "",
        device=device if device in DEVICES else "",
    )


def _rows(f: Filters, *kinds: str):
    qs = DailyCount.objects.filter(day__gte=f.start, day__lte=f.end, kind__in=kinds)
    if f.role:
        qs = qs.filter(role=f.role)
    if f.device:
        qs = qs.filter(device=f.device)
    return qs


def _totals(qs, *fields) -> list[tuple]:
    return [
        (*(r[k] for k in fields), r["n"])
        for r in qs.values(*fields).annotate(n=Sum("count")).order_by("-n", *fields)
    ]


def report(*, actor, filters: Filters, from_page: str = "") -> dict:
    policy.require(actor, PERMISSION)
    f = filters
    views = _totals(_rows(f, "view"), "name")
    total_views = sum(n for _, n in views)

    # Top pages, overall or for the chosen role, with each role's share.
    top = views[:TOP]
    by_role: dict[str, dict[str, int]] = defaultdict(dict)
    for name, role, n in _totals(_rows(f, "view"), "name", "role"):
        by_role[name][role] = n
    roles_seen = [r for r in ROLES if any(r in d for d in by_role.values())]
    top_pages = [
        {
            "name": name,
            "n": shown(n),
            "roles": [
                shown(by_role[name].get(r, 0)) if by_role[name].get(r) else "" for r in roles_seen
            ],
        }
        for name, n in top
    ]

    # Phone and desktop.
    devices = dict(_totals(_rows(f, "view"), "device"))
    device_rows = [
        {
            "device": d,
            "label": "Phone" if d == "phone" else "Computer or tablet",
            "n": shown(devices.get(d, 0)),
        }
        for d in DEVICES
    ]

    # Entry pages and quick exits (signed-in visits only: a signed-out
    # visitor's next page is not followed).
    entries = dict(_totals(_rows(f, "entry").exclude(role=SIGNED_OUT), "name"))
    continued = dict(_totals(_rows(f, "continued"), "name"))
    entry_rows = [
        {
            "name": name,
            "n": shown(n),
            "quick": shown(max(n - continued.get(name, 0), 0)),
        }
        for name, n in sorted(entries.items(), key=lambda kv: (-kv[1], kv[0]))[:TOP]
    ]

    # Steps: next pages from a chosen page.
    steps = _totals(_rows(f, "step"), "name", "to_name")
    out_of: dict[str, int] = defaultdict(int)
    for name, _to, n in steps:
        out_of[name] += n
    pages = sorted({name for name, _ in views} | set(out_of))
    next_steps = []
    if from_page:
        next_steps = [{"to": to, "n": shown(n)} for name, to, n in steps if name == from_page][:TOP]

    # Dead ends: pages opened at least SMALL times with the fewest steps on
    # inside the portal (people left, or went back).
    dead = []
    for name, n in views:
        if n < SMALL:
            continue
        onward = out_of.get(name, 0)
        dead.append((onward / n, -n, name, n, onward))
    dead.sort()
    dead_ends = [
        {"name": name, "n": shown(n), "onward": shown(onward), "share": f"{round(100 * ratio)}%"}
        for ratio, _neg, name, n, onward in dead[:15]
    ]

    problems = {
        kind: [{"name": name, "n": shown(n)} for name, n in _totals(_rows(f, kind), "name")[:TOP]]
        for kind in ("not_found", "refused", "form_error")
    }
    return {
        "total_views": shown(total_views),
        "top_pages": top_pages,
        "roles_seen": [ROLE_LABELS[r] for r in roles_seen],
        "devices": device_rows,
        "entries": entry_rows,
        "pages": pages,
        "from_page": from_page if from_page in pages else "",
        "next_steps": next_steps if from_page in pages else [],
        "dead_ends": dead_ends,
        "problems": problems,
    }


def export_csv(*, actor, filters: Filters, request=None) -> str:
    """Every count in the range, summed over the days, small numbers masked."""
    from audit.services import record_event

    policy.require(actor, PERMISSION)
    qs = _rows(filters, *[k for k, _ in DailyCount._meta.get_field("kind").choices])
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["from", "to", "kind", "page", "next page", "role", "device", "count"])
    for kind, name, to_name, role, device, n in _totals(
        qs, "kind", "name", "to_name", "role", "device"
    ):
        writer.writerow([filters.start, filters.end, kind, name, to_name, role, device, shown(n)])
    record_event(
        "analytics.exported", actor=actor, request=request, metadata={"days": filters.days}
    )
    return out.getvalue()


def prune(*, today: datetime.date | None = None) -> int:
    """Delete daily counts older than the keeping period (13 months). These
    are counts, not financial, legal or audit records."""
    from audit.services import record_event

    today = today or timezone.localdate()
    cutoff = today - relativedelta(months=KEEP_MONTHS)
    deleted, _ = DailyCount.objects.filter(day__lt=cutoff).delete()
    if deleted:
        from audit.models import Channel

        record_event(
            "analytics.pruned",
            metadata={"rows": deleted, "keep_months": KEEP_MONTHS},
            channel=Channel.WORKER,
        )
    return deleted
