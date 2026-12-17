"""Closed months never change (finance review F7, 2026-12-16).

The journal is built from the source records each time it is read, so a
closed month's figures are only as fixed as the rules that build them. The
records themselves are locked (D70: services and a database trigger); what
could still move a closed month is a setting the journal reads, above all
Accounting setup's account for each kind of entry. Two guards:

- ``record`` keeps each closed month's trial balance (net per fund and
  account, on both bases) as it stood when the month closed, and
  ``drift_check`` compares every closed month with the books now. A month
  that moved blocks the next close until it is put right (or a second board
  member agrees a note on it, as any money difference).
- ``effective_mapping`` gives Accounting setup's accounts as they were on a
  day: an income or expense account changed while months are closed is used
  from the first open day (``GLMappingChange``); a balance sheet account
  cannot change once a month is closed (``ledger.accounting.save_setup``).

Renaming or renumbering an account, or merging two in the chart, is the same
account under a new label: the comparison reads every label through the
chart (``chart.canonical``), so it never counts as a change.
"""

from __future__ import annotations

import datetime
import hashlib
import json
from collections import defaultdict

from django.utils import timezone

from ledger.books import basis as basis_mod
from ledger.books import funds, periods
from ledger.books.models import ClosedFigures, GLMappingChange, PeriodClose

KEY_SEP = "|"


def _key(fund: str, account: str) -> str:
    return f"{fund}{KEY_SEP}{account}"


# --- Accounting setup's accounts on a day ---------------------------------------------------


def first_open_day() -> datetime.date | None:
    """The day after the last month the portal's own books closed (None
    while none is closed)."""
    last = periods.last_closed_month()
    if last is None:
        return None
    return periods.month_bounds(last)[1] + datetime.timedelta(days=1)


def changes() -> list[GLMappingChange]:
    return list(GLMappingChange.objects.order_by("-effective_from", "-id"))


def effective_mapping(current: dict[str, str], recorded: list[GLMappingChange]):
    """A function ``day -> {key: account}``: today's accounts, with each
    change made while months were closed undone for the days before it took
    effect (newest first, so the oldest account wins for the oldest days)."""
    if not recorded:
        return lambda _day: current
    cache: dict[tuple, dict[str, str]] = {}

    def on(day: datetime.date) -> dict[str, str]:
        undone = tuple(c.pk for c in recorded if day < c.effective_from)
        if undone not in cache:
            gl = dict(current)
            for c in recorded:
                if day < c.effective_from:
                    gl[c.key] = c.old_account
            cache[undone] = gl
        return cache[undone]

    return on


def accounts_of(key: str, current: dict[str, str]) -> set[str]:
    """Every account ``key`` has posted to: today's and each earlier one
    (for readers that pick lines by Accounting setup's key, such as the tax
    worksheet's exempt-function income)."""
    out = {current.get(key, "")}
    out |= {c.old_account for c in GLMappingChange.objects.filter(key=key)}
    from ledger import chart

    return {chart.canonical(a) for a in out if a}


def earlier_accounts(accounts, current: dict[str, str]) -> set[str]:
    """The accounts that Accounting setup keys now posting to ``accounts``
    used before a change made while months were closed (the closed months
    keep posting there): a reader matching lines by today's account adds
    these (the budget comparison)."""
    keys = {k for k, a in current.items() if a in set(accounts)}
    # An old account another key still posts to (the returned check and paper
    # fees moved off 4910, which charge-backs still use) is that key's, not
    # this reader's: reading it would take every other charge with it
    # (0.129.0 review BUG-001). The fee's closed months then stay in that
    # account's own line (Other income).
    in_use = {a for k, a in current.items() if k not in keys}
    return (
        set(GLMappingChange.objects.filter(key__in=keys).values_list("old_account", flat=True))
        - set(accounts)
        - in_use
    )


# --- A month's figures ------------------------------------------------------------------------


def _canonical(figures: dict[str, int]) -> dict[str, int]:
    from ledger import chart

    out: dict[str, int] = defaultdict(int)
    for key, cents in figures.items():
        fund, _sep, account = key.partition(KEY_SEP)
        out[_key(fund, chart.canonical(account))] += cents
    return {k: v for k, v in out.items() if v}


def record(close: PeriodClose, *, backfilled: bool = False) -> ClosedFigures:
    """Keep the month's figures as they are now (once per close)."""
    found = ClosedFigures.objects.filter(close=close).first()
    if found is not None:
        return found
    return ClosedFigures.objects.create(
        close=close,
        figures=_figures_by_month([close])[close.period],
        backfilled=backfilled,
        recorded_at=timezone.now(),
    )


def _figures_by_month(closes: list[PeriodClose]) -> dict[str, dict[str, dict[str, int]]]:
    """The books' figures now for each closed month, read in one journal per
    basis: {month: {basis: {"fund|account": net}}}."""
    from ledger.books import journal

    first = funds.books_start()
    start = max(closes[0].starts_on, first + datetime.timedelta(days=1))
    end = closes[-1].ends_on
    wanted = {c.period for c in closes}
    out: dict[str, dict[str, dict[str, int]]] = {k: {} for k in wanted}
    for basis in basis_mod.BASES:
        net: dict[str, dict[str, int]] = {k: defaultdict(int) for k in wanted}
        for line in journal.with_interfund(journal.journal(start, end, basis)):
            month = periods.month_key(line.date)
            if month in net:
                net[month][_key(line.fund, line.account)] += line.debit - line.credit
        for month, figures in net.items():
            out[month][basis] = {k: v for k, v in sorted(figures.items()) if v}
    return out


def backfill() -> int:
    """Keep the figures of months closed before they were kept (before
    0.122.0), as the books read them now: once, at the next month close
    (0.122.0 review BUG-004 / SEC-001: never on a page view). How many.
    Two closes at once take turns, so neither adds a month the other just
    added (0.126.0 Aikido review)."""
    from django.db import transaction

    from core.locks import lock

    closes = sorted(periods.own_closes().values(), key=lambda c: c.starts_on)
    if not closes or funds.books_start() is None:
        return 0
    with transaction.atomic():
        lock(ClosedFigures, "backfill")
        have = set(
            ClosedFigures.objects.filter(close__in=closes).values_list("close_id", flat=True)
        )
        missing = [c for c in closes if c.pk not in have]
        if not missing:
            return 0
        now = _figures_by_month(missing)
        for c in missing:
            ClosedFigures.objects.create(
                close=c, figures=now[c.period], backfilled=True, recorded_at=timezone.now()
            )
    return len(missing)


def drift() -> list[dict]:
    """Every closed month whose figures differ from the books now: the
    month, the basis, and each fund and account that moved (now less then).
    Read once per request (the close page asks for it more than once); a
    month whose figures were not kept yet is left for ``backfill`` (BUG-004)."""
    from core import request_cache

    return request_cache.remember("closed_figures.drift", _drift)


def _drift() -> list[dict]:
    closes = sorted(periods.own_closes().values(), key=lambda c: c.starts_on)
    if not closes or funds.books_start() is None:
        return []
    kept = {f.close_id: f for f in ClosedFigures.objects.filter(close__in=closes)}
    closes = [c for c in closes if c.pk in kept]
    if not closes:
        return []
    now = _figures_by_month(closes)
    out = []
    for c in closes:
        for basis in basis_mod.BASES:
            before = _canonical(kept[c.pk].figures.get(basis, {}))
            after = _canonical(now[c.period].get(basis, {}))
            moved = {
                k: after.get(k, 0) - before.get(k, 0)
                for k in set(before) | set(after)
                if after.get(k, 0) != before.get(k, 0)
            }
            if moved:
                out.append({"close": c, "basis": basis, "moved": dict(sorted(moved.items()))})
                break  # one item per month: the first basis that moved
    return out


def drift_check():
    """The month close's check (blocking): closed months are as they closed."""
    from ledger.books.close import Check, Item

    check = Check(
        "closed_unchanged",
        "Closed months are unchanged",
        True,
        "Every closed month's figures are as they were when it closed.",
        help="A setting changed after the month closed moved its figures (for example an "
        "account changed in Accounting setup). Put the setting back so the month reads "
        "as it closed; if it can't go back, explain the difference (a second board "
        "member agrees) and correct it with an adjusting entry in an open month.",
    )
    for d in drift():
        c = d["close"]
        # The key names the month and every fund and account that moved and by
        # how much, so an agreed note carries forward only to the same
        # difference (0.126.0 Aikido review): a different change of the same
        # largest amount is asked again.
        identity = json.dumps([d["basis"], sorted(d["moved"].items())], sort_keys=True)
        fingerprint = hashlib.sha256(identity.encode()).hexdigest()[:12]
        accounts = sorted({k.partition(KEY_SEP)[2] for k in d["moved"]})
        largest = max(d["moved"].values(), key=abs)
        check.items.append(
            Item(
                f"drift:{c.period}:{fingerprint}",
                f"{c.starts_on:%B %Y} changed since it closed: "
                + ", ".join(accounts[:4])
                + (f" and {len(accounts) - 4} more" if len(accounts) > 4 else ""),
                amount_cents=abs(largest),
                money=True,
            )
        )
    if not check.items and not periods.own_closes():
        check.skipped = "No month is closed yet."
    return check
