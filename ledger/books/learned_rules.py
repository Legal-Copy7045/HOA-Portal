"""The portal learns how to code bank lines (D-LEARN-RULES, owner 2026-12-24). Off until
the board turns it on (``operations.standing``).

After people coded the same words the same way a set number of times, the portal starts
the rule itself instead of suggesting it (``learn``, before the daily close). The rule is
narrower than one a person makes: only the bank account it was seen on, and only amounts
near those seen, up to the board's limit. Left to a person: money in (a deposit may be an
owner's, and one booked by a rule is no longer looked at for that), words that name nobody, words
coded in more than one way or that also paid a bill, transfers, refunds and adjustments,
a service's top-ups (they have their own rule and limits), money a person put in another
fund than the rule would, and words whose rule a person ended before.

The board gets the month's new rules by email (``send_summary``); each can be ended on
Bank categories and rules.
"""

from __future__ import annotations

import datetime

from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from core import features
from core.locks import lock
from core.money import format_cents
from core.policy import SYSTEM
from ledger.books import coding, funds
from ledger.books.funds import BooksError
from ledger.books.models import CategoryKind, CodingRule, LineSign
from operations import standing, standing_acts
from operations.standing_specs import CODING

ABOVE, BELOW = 125, 75  # percent of the largest and smallest amount seen
JOB = "learned_rules"


def not_ready() -> str:
    if not features.enabled("books"):
        return "The books are switched off (Features)."
    if funds.books_start() is None:
        return "The books haven't been started yet."
    return ""


def loosens(old: dict, new: dict) -> bool:
    """Fewer times, or a larger amount, lets the portal start more rules."""
    return new["times"] < old["times"] or new["most_cents"] > old["most_cents"]


def _names_somebody(text: str) -> bool:
    from ledger.bankfeeds.settle import _telling

    return any(_telling(word) for word in text.casefold().split())


def _groups() -> dict[tuple[str, str], list]:
    """The entries that stand, by the words of their bank line and money in or out."""
    out: dict = {}
    for entry in coding.coded_entries().select_related("transaction", "category"):
        text = coding.rule_text(entry.transaction.description)
        if text:
            sign = LineSign.IN if entry.amount_cents > 0 else LineSign.OUT
            out.setdefault((text, sign), []).append(entry)
    return out


def _other_uses() -> list[str]:
    """The words of lines that were matched to a bill, a deposit or a payout."""
    from ledger.models import BankTransaction

    rows = BankTransaction.objects.filter(pk__in=coding.matched_line_ids(), void__isnull=True)
    return [coding._text(d) for d in rows.values_list("description", flat=True)]


def _top_ups() -> list[str]:
    """The words of every top-up rule, also an ended one: its lines have limits of their own."""
    from operations.service_topup_models import ServiceTopUpRule

    return [coding._text(t) for t in ServiceTopUpRule.objects.values_list("contains", flat=True)]


def _same_fund(entries, category) -> bool:
    """Whether people left the money in the fund a rule books it to (``coding.code_line``)."""
    funds_used = {(e.fund, category.fund or e.cash_fund) for e in entries}
    return all(used == by_rule for used, by_rule in funds_used)


def _learnable(category) -> bool:
    return (
        category.active
        and category.kind != CategoryKind.TRANSFER
        and category.key not in funds.RESERVED_CATEGORIES
        and category.key not in (coding.REFUND_CATEGORY, coding.ADJUSTMENT_CATEGORY)
    )


def _found(limits: dict) -> list[dict]:
    """The rules to start now."""
    groups = _groups()
    words = [(coding._text(e.transaction.description), e) for g in groups.values() for e in g]
    paid = _other_uses()
    top_ups = _top_ups()
    known = [coding._text(c) for c in CodingRule.objects.values_list("contains", flat=True)]
    out = []
    for (text, sign), entries in groups.items():
        by_hand = [e for e in entries if e.rule_id is None and e.coded_by_id is not None]
        # The bank's days: lines of closed months are all booked on one later day.
        days = {e.transaction.posted_on for e in by_hand}
        if sign != LineSign.OUT or len(days) < limits["times"] or not _names_somebody(text):
            continue
        category = by_hand[0].category
        same = [e for said, e in words if text in said]
        if not _learnable(category) or any(e.category_id != category.pk for e in same):
            continue  # used for more than one thing
        if not _same_fund(by_hand, category):
            continue
        # The whole description too: ``text`` is only its first words.
        full = [coding._text(e.transaction.description) for e in by_hand]
        if any(t in text or text in t or any(t in said for said in full) for t in top_ups):
            continue
        if any(text not in said for said in full):
            continue  # numbers between the words: a rule would not find the line
        if any(text in said for said in paid):
            continue
        # A rule for these words, also one a person ended or narrowed, stays the last word.
        if any(r in text or text in r or any(r in said for said in full) for r in known):
            continue
        sizes = [abs(e.amount_cents) for e in by_hand]
        if max(sizes) > limits["most_cents"]:
            continue
        accounts = {e.transaction.connection_id for e in by_hand}
        if len(accounts) != 1:
            continue
        out.append(
            {
                "name": f"Learned: {text.title()}"[:80],
                "contains": text,
                "sign": sign,
                "category": category,
                "connection": by_hand[0].transaction.connection,
                "min_cents": min(sizes) * BELOW // 100,
                "max_cents": min(max(sizes) * ABOVE // 100, limits["most_cents"]),
            }
        )
    return out


def learn() -> int:
    """Start the rules people have shown by coding; how many. The daily close applies
    them right after."""
    st = standing.in_force(CODING)
    if st is None or not_ready():
        return 0
    started = 0
    for new in _found(st.limits):
        try:
            with transaction.atomic():
                lock(CodingRule, "learn")
                if not standing.hold(st):
                    break  # turned off or changed meanwhile
                if CodingRule.objects.filter(contains=new["contains"], sign=new["sign"]).exists():
                    continue
                r = coding.save_rule(**new, apply_now=False, actor=SYSTEM)
                standing_acts.record(st, f"rule:{r.pk}")
        except BooksError:
            continue
        started += 1
    return started


# --- What people see ----------------------------------------------------------------------


def _words(r: CodingRule) -> str:
    way = "money in" if r.sign == LineSign.IN else "money out"
    ended = "" if r.active else " (ended)"
    return (
        f"\u201c{r.contains}\u201d ({way}, {format_cents(r.min_cents)} to "
        f"{format_cents(r.max_cents)}) is booked as {r.category.name}{ended}"
    )


def learned(rows) -> list[tuple]:
    """(when, words) of the rules the portal started, for the acts ``rows``."""
    ids = {int(a.key.split(":")[1]): a.at for a in rows if a.key.startswith("rule:")}
    rules = CodingRule.objects.filter(pk__in=ids).select_related("category")
    return sorted(((ids[r.pk], _words(r)) for r in rules), reverse=True)


def recent() -> list[tuple]:
    url = reverse("books_coding")
    return [(when, words, url) for when, words in learned(standing_acts.rows(CODING))]


def send_summary(today: datetime.date | None = None) -> int:
    """Tell the board the rules started last month; how many. Once a month: asked each
    morning, so that a morning the server was down loses nothing."""
    from core import delayed
    from operations.standing_models import StandingAct

    today = today or timezone.localdate()
    end = today.replace(day=1)
    start = (end - datetime.timedelta(days=1)).replace(day=1)
    key = f"summary:{start:%Y-%m}"
    rows = [
        a
        for a in StandingAct.objects.filter(kind=CODING, key__startswith="rule:")
        if start <= timezone.localdate(a.at) < end
    ]
    found = learned(rows)
    if not found:
        return 0
    lines = [f"- {words}" for _when, words in found]
    with transaction.atomic():
        _row, new = StandingAct.objects.get_or_create(
            kind=CODING, key=key, defaults={"approval_id": rows[0].approval_id}
        )
        if not new:
            return 0
        delayed.tell_board(
            f"New rules for bank lines in {start:%B %Y}",
            "The portal saw people book these lines the same way each time and now books them "
            "itself:\n\n" + "\n".join(lines) + "\n\nEnd a rule that is wrong on Bank categories "
            "and rules. A line it booked can be undone there too.",
            reverse("books_coding"),
        )
    return len(found)
