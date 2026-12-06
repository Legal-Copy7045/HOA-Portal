"""Site use: reading the daily counts and deleting old ones (owner 2026-12-05).

Every number shown or exported goes through ``shown()``: a count under 3
reads "fewer than 3" (owner: "so a single person's habits cannot be read
off"). The board reads this (``analytics.view``)."""

from __future__ import annotations

import csv
import datetime
import io
import re
from collections import defaultdict
from dataclasses import dataclass

from dateutil.relativedelta import relativedelta
from django.db.models import Count, Sum
from django.utils import timezone

from analytics.models import DailyCount, SearchWord
from analytics.recorder import DEVICES, ROLE_LABELS, ROLES, SEARCH_NOTE, SIGNED_OUT
from core import policy

PERMISSION = "analytics.view"
KEEP_MONTHS = 13
WORD_KEEP_DAYS = 90
SMALL = 3
FEWER = "fewer than 3"
DEFAULT_DAYS = 30
TOP = 25


def shown(n: int) -> str:
    """A count as the page and the export show it."""
    return FEWER if 0 < n < SMALL else str(n)


HIDDEN = "\u2013"  # an en dash, shown so a masked number cannot be worked out from the rest (R-4)


def _masked(n: int) -> bool:
    return 0 < n < SMALL


def shown_split(total: int, part: int) -> str:
    """One part of a total shown next to it: hidden when it or the rest is
    a small number, so neither can be worked out by subtraction."""
    rest = total - part
    if _masked(part) or _masked(rest):
        return FEWER if _masked(part) and not _masked(rest) else HIDDEN
    return str(part)


def shown_parts(total: int, parts: list[int]) -> list[str]:
    """Several parts of a shown total (e.g. by role): when exactly one part
    is masked, the next smallest is hidden too, so the masked one cannot be
    worked out as the total less the others."""
    out = [shown(v) if v else "" for v in parts]
    masked = [i for i, v in enumerate(parts) if _masked(v)]
    if len(masked) == 1 and total >= SMALL:
        others = sorted((v, i) for i, v in enumerate(parts) if v and i not in masked)
        if others:
            out[others[0][1]] = HIDDEN
    return out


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
            "roles": shown_parts(n, [by_role[name].get(r, 0) for r in roles_seen]),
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
            "quick": shown_split(n, max(n - continued.get(name, 0), 0)),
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
        {
            "name": name,
            "n": shown(n),
            "onward": shown_split(n, onward),
            "share": HIDDEN if _masked(onward) or _masked(n - onward) else f"{round(100 * ratio)}%",
        }
        for ratio, _neg, name, n, onward in dead[:15]
    ]

    problems = {
        kind: [{"name": name, "n": shown(n)} for name, n in _totals(_rows(f, kind), "name")[:TOP]]
        for kind in ("not_found", "refused", "form_error")
    }
    return {
        "search": search_report(f),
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


# --- Search (0.78.0, owner 2026-12-05) -----------------------------------------------------
#
# "I would like to understand what is being searched for and how people are
# using the search feature." The search page hands its query to
# ``note_search``; only the cleaned words and whether anything was found are
# kept on the request, and analytics.recorder writes them with the page's
# other counts once the response has been sent. Nothing is recorded while
# Site use recording is off.

WORD_MIN = 2
WORD_MAX = 30
WORDS_PER_SEARCH = 8
TOP_WORDS = 50
WORD_MIN_DAYS = 2
MAX_PATHS = 200
_EDGE = "\"'`.,;:!?()[]{}<>/\\|*+=~^%$#&_\u2018\u2019\u201c\u201d"
_WORD = re.compile(r"[^\W\d_]+(?:['\-][^\W\d_]+)*")


def search_words(query: str) -> list[str]:
    """The words of a search that may be kept: lower-cased and trimmed;
    anything with a digit (numbers, house and account numbers, phone-like
    text), anything with an @ (email addresses) and anything that is not
    plainly a word (web addresses, codes) is dropped. Each word once."""
    out: list[str] = []
    for token in (query or "").casefold().split():
        # isnumeric, not isdigit: also numerals that are not decimal digits
        # (Chinese numerals, Roman-numeral characters, fractions) (0.78.0 R-1).
        if "@" in token or "\uff20" in token or any(ch.isnumeric() for ch in token):
            continue
        word = token.strip(_EDGE)
        if not (WORD_MIN <= len(word) <= WORD_MAX) or not _WORD.fullmatch(word):
            continue
        if word not in out:
            out.append(word)
        if len(out) >= WORDS_PER_SEARCH:
            break
    return out


@dataclass(frozen=True)
class SearchNote:
    words: tuple[str, ...]
    found: bool
    # Result path -> search area key, so that opening a result can be
    # counted by its type (kept in the person's own session until their
    # next search; never stored with the counts).
    paths: dict


def note_search(request, query: str, groups) -> None:
    """Called by the search page after a search has run (never raises)."""
    from urllib.parse import urlsplit

    try:
        paths = {}
        for group in groups or ():
            for result in group.results:
                path = urlsplit(result.url).path
                if path and path not in paths and len(paths) < MAX_PATHS:
                    paths[path] = group.area.key[:100]
        setattr(
            request,
            SEARCH_NOTE,
            SearchNote(words=tuple(search_words(query)), found=bool(paths), paths=paths),
        )
    except Exception:  # the search page never fails over its counts
        return


def _share(part: int, total: int) -> str:
    if not total or _masked(part) or _masked(total - part):
        return HIDDEN
    return f"{round(100 * part / total)}%"


def search_report(f: Filters) -> dict:
    """The Search section of Site use (``report`` checks the permission)."""
    from core import search as portal_search

    per_day = _totals(_rows(f, "search"), "day", "role", "device")
    total = sum(n for *_x, n in per_day)
    days: dict = defaultdict(lambda: defaultdict(int))
    for day, role, device, n in per_day:
        days[day][role] += n
        days[day]["@" + device] += n
    roles_seen = [r for r in ROLES if any(r in d for d in days.values())]
    day_rows = []
    for day in sorted(days, reverse=True):
        d = days[day]
        n = sum(d.get(r, 0) for r in ROLES)
        day_rows.append(
            {
                "day": day,
                "n": shown(n),
                "roles": shown_parts(n, [d.get(r, 0) for r in roles_seen]),
                "devices": shown_parts(n, [d.get("@" + x, 0) for x in DEVICES]),
            }
        )
    empty = sum(n for _, n in _totals(_rows(f, "search_empty"), "name"))
    opened = sum(n for _, n in _totals(_rows(f, "search_opened"), "name"))
    labels = {key: area.label for key, area in portal_search.load_providers().items()}
    types = [
        {"label": labels.get(key, key), "n": shown(n)}
        for key, n in _totals(_rows(f, "search_result"), "name")
    ]

    # Words: kept 90 days, never by role or device; listed only when 3 or
    # more searches used them.
    oldest = timezone.localdate() - datetime.timedelta(days=WORD_KEEP_DAYS)
    words_qs = SearchWord.objects.filter(day__gte=max(f.start, oldest), day__lte=f.end)

    def listed(qs):
        # 3 or more searches on at least 2 different days, so one person
        # repeating a search on one day never lists it (0.78.0 R-2).
        rows = (
            qs.values("word")
            .annotate(n=Sum("count"), on_days=Count("day", distinct=True))
            .filter(n__gte=SMALL, on_days__gte=WORD_MIN_DAYS)
        )
        return [
            {"word": r["word"], "n": str(r["n"])} for r in rows.order_by("-n", "word")[:TOP_WORDS]
        ]

    return {
        "total": shown(total),
        "any": total > 0,
        "days": day_rows,
        "roles_seen": [ROLE_LABELS[r] for r in roles_seen],
        "device_labels": ["Phone", "Computer or tablet"],
        "empty": shown_split(total, empty),
        "empty_share": _share(empty, total),
        "opened": shown_split(total, opened),
        "opened_share": _share(opened, total),
        "types": types,
        "words": listed(words_qs),
        "empty_words": listed(words_qs.filter(found=False)),
        "word_keep_days": WORD_KEEP_DAYS,
        "words_cut": f.start < oldest,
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
    """Delete daily counts older than the keeping period (13 months) and
    search words older than 90 days. These are counts, not financial, legal
    or audit records."""
    from audit.services import record_event

    today = today or timezone.localdate()
    cutoff = today - relativedelta(months=KEEP_MONTHS)
    deleted, _ = DailyCount.objects.filter(day__lt=cutoff).delete()
    words, _ = SearchWord.objects.filter(
        day__lt=today - datetime.timedelta(days=WORD_KEEP_DAYS)
    ).delete()
    deleted += words
    if deleted:
        from audit.models import Channel

        record_event(
            "analytics.pruned",
            metadata={"rows": deleted, "keep_months": KEEP_MONTHS},
            channel=Channel.WORKER,
        )
    return deleted
