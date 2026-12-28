"""What PostGrid charges for a letter, kept up to date by itself (D-MAIL-PRICES, owner
2026-12-24: "Can the estimates be automatically updated, or pricing refreshed to account
for cost increases on things like mailing letters?").

PostGrid reports no prices, so a mailing is estimated from four of them (``KEYS``). They
start as the price rules in Community settings. When a bank charge settles PostGrid's
mailings (``operations.use_charges``) and comes to another amount, ``learn`` works out
which price moved, in tenths of a cent:

* only when a single price can explain it: the charge holds that kind alone, or an earlier
  charge confirmed every other price in it (``FRESH_DAYS``);
* only as far from the price a person last approved as the vendor's tolerance allows, and
  never more than a tenth, so small steps can't add up unseen (``_room``).

Anything else is a question for the board (``question``), answered with the prices on one
PostGrid invoice (``approve``). A price a person sets later, here or in Community settings,
always wins. Mailings already sent keep their cost, an owner's collection charge too.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.db import transaction
from django.db.models import F, Value
from django.utils import timezone

from audit.services import record_event
from comms.models import MailPrice, ProviderMailing, ProviderPiece
from core.policy import require

LETTER, EXTRA, CERTIFIED, RECEIPT = "letter", "extra_page", "certified", "certified_receipt"
KEYS = {
    LETTER: "A First-Class letter, first page",
    EXTRA: "Each further page",
    CERTIFIED: "Added for Certified Mail",
    RECEIPT: "Added for Certified Mail with a return receipt",
}
LOOK_BACK_DAYS = 90
FRESH_DAYS = 14  # how long a charge that agreed with a price confirms it
MOST_TENTHS = 100_000  # $100: a typing mistake


class MailPriceError(ValueError):
    """A refusal with a message safe to show."""


def dollars(tenths: int) -> str:
    """$1.059, or $1.06 when there is nothing after the cent."""
    whole = f"${tenths // 1000:,}.{tenths % 1000:03d}"
    return whole[:-1] if whole.endswith("0") else whole


def to_cents(tenths: int) -> int:
    return (tenths + 5) // 10


# --- The prices in force -------------------------------------------------------------------


def _rule_key(key: str) -> str:
    return f"print_mail.{key}_cents"


def _learns() -> bool:
    """Only PostGrid's prices are learned; another service uses the rules as they are."""
    from comms import print_mail

    return print_mail.provider() == print_mail.POSTGRID


def _rules_set_at() -> dict[str, datetime.datetime]:
    """When each price's own value last changed: saving it unchanged, or only its note,
    keeps what the charges taught (#786)."""
    from community.models import GoverningRule

    names = {_rule_key(k): k for k in KEYS}
    kept = GoverningRule.history.filter(key__in=names).annotate(last=Value(0), at=F("history_date"))
    # The rule itself last: one kept without its history (a reseeded server) counts too.
    now = GoverningRule.objects.filter(key__in=names).annotate(last=Value(1), at=F("updated_at"))
    fields = ("last", "at", "key", "value")
    out, value = {}, {}
    for _last, at, key, said in sorted(
        kept.order_by().values_list(*fields).union(now.values_list(*fields), all=True)
    ):
        if value.get(key) != said:
            out[names[key]], value[key] = at, said
    return out


def _rows() -> list[MailPrice]:
    """What a person set or a charge taught, unless that charge was undone since."""
    stands = MailPrice.objects.filter(charge__settlement__undone_by__isnull=True)
    return list(stands.order_by("at", "pk"))


def _in_force(rows, set_at, *, before=None) -> dict[str, int]:
    """Each price, in tenths of a cent, now or just ``before`` a moment."""
    from community.rules import rule, rule_at

    out = {}
    for key in KEYS:
        mine = [r for r in rows if r.key == key and (before is None or r.at < before)]
        changed = set_at.get(key)
        if mine and (changed is None or changed <= mine[-1].at or (before and changed >= before)):
            out[key] = mine[-1].tenths
        else:
            cents = rule(_rule_key(key)) if before is None else rule_at(_rule_key(key), before)
            out[key] = int(cents or 0) * 10
    return out


def current() -> dict[str, int]:
    """The four prices, in tenths of a cent."""
    from community.rules import rule

    if not _learns():
        return {k: int(rule(_rule_key(k)) or 0) * 10 for k in KEYS}
    return _in_force(_rows(), _rules_set_at())


def _approved(rows, set_at) -> dict[str, int]:
    """Each price as a person last approved it."""
    return _in_force([r for r in rows if r.person_id], set_at)


# --- What a letter holds -------------------------------------------------------------------


def parts(pages: int, copy: str, *, receipt: bool, address_page: bool = True) -> dict[str, int]:
    """How many of each price one piece costs."""
    out = {LETTER: 1, EXTRA: max(pages, 1) - (0 if address_page else 1)}
    if copy == ProviderPiece.CERTIFIED:
        out[RECEIPT if receipt else CERTIFIED] = 1
    return {k: n for k, n in out.items() if n}


def add(counts) -> dict[str, int]:
    out: dict[str, int] = {}
    for one in counts:
        for key, n in one.items():
            out[key] = out.get(key, 0) + n
    return out


def cost(counts: dict[str, int], prices: dict[str, int]) -> int:
    """In tenths of a cent."""
    return sum(n * prices[k] for k, n in counts.items())


# --- Learning ------------------------------------------------------------------------------


@dataclass
class _Charge:
    charge: object
    counts: dict[str, int]
    invoices: int
    sent: datetime.datetime  # its first letters

    @property
    def at(self):
        return self.charge.at

    @property
    def tenths(self) -> int:
        return self.charge.charged_cents * 10

    @property
    def slack(self) -> int:
        """Each invoice may be rounded to the cent."""
        return 5 * self.invoices


@dataclass
class Question:
    """What the board is asked: a price that moved too far, or a charge that several
    prices could explain."""

    charge: object
    key: str = ""  # the price that moved, when it is known
    was: int = 0
    now: int = 0
    kinds: set = field(default_factory=set)

    @property
    def label(self) -> str:
        return KEYS.get(self.key, "")

    @property
    def was_words(self) -> str:
        return dollars(self.was)

    @property
    def now_words(self) -> str:
        return dollars(self.now)


def _charges() -> list[_Charge]:
    """The settled bank charges that cover only PostGrid mailings, oldest first."""
    from core.scoping import system_access
    from documents import board_letters
    from operations.models import VendorCharge

    since = timezone.now() - datetime.timedelta(days=LOOK_BACK_DAYS)
    charges = list(
        VendorCharge.objects.filter(at__gte=since, settlement__undone_by__isnull=True)
        .order_by("at", "pk")
        .prefetch_related("bills__invoice")
    )
    ids = {b.invoice_id for c in charges for b in c.bills.all()}
    if not ids:
        return []
    with system_access("mailing prices"):
        held = {
            row.invoice_id: (row.priced, row.sent_at)
            for row in ProviderMailing.objects.filter(
                provider="postgrid", live=True, invoice_id__in=ids
            )
        }
        held |= {
            e.invoice_id: (board_letters.priced(e), e.at)
            for e in board_letters.live_service_events()
            if e.invoice_id in ids
        }
    out = []
    for c in charges:
        bills = list(c.bills.all())
        if any(b.estimated_cents != b.invoice.amount_cents for b in bills):
            continue  # part of it was paid before: the charge isn't the whole price
        found = [held.get(b.invoice_id) for b in bills]
        if all(x and x[0] for x in found):
            out.append(_Charge(c, add(x[0] for x in found), len(bills), min(x[1] for x in found)))
    return out


def _tolerances() -> dict | None:
    """The board's tolerance for PostGrid's charges, or None while it is off."""
    from comms import print_mail
    from operations import use_charges
    from operations.models import Vendor

    name = print_mail.PROVIDER_NAMES[print_mail.POSTGRID]
    vendor = Vendor.objects.filter(name__iexact=name).order_by("id").first()
    st = use_charges.in_force(vendor.pk) if vendor is not None else None
    return st.limits if st is not None else None


def _room(approved: int, limits: dict) -> int:
    """How far a price may move by itself from the one a person approved, in tenths."""
    percent, cents = limits.get("tolerance_percent"), limits.get("tolerance_cents")
    if percent is None and cents is None:
        return 0
    rooms = [approved // 10]
    if percent is not None:
        rooms.append(approved * percent // 100)
    if cents is not None:
        rooms.append(cents * 10)
    return min(rooms)


def _solve(c: _Charge, key: str, prices: dict[str, int]) -> int:
    """The price of ``key`` nearest to the one in force that explains the charge."""
    n = c.counts[key]
    rest = c.tenths - cost({k: v for k, v in c.counts.items() if k != key}, prices)
    low, high = -((c.slack - rest) // n), (rest + c.slack) // n
    if low > high:  # no whole tenth fits: the nearest one
        return max((2 * rest + n) // (2 * n), 0)
    return max(min(max(prices[key], low), high), 0)


def _go_through(limits: dict, rows=None, set_at=None) -> tuple[list[MailPrice], Question | None]:
    """Every charge in order: the prices it teaches that are not kept yet, and what is
    still unanswered."""
    if rows is None:
        rows, set_at = _rows(), _rules_set_at()
    kept = {(r.charge_id, r.key) for r in rows if r.charge_id}
    new: list[MailPrice] = []
    asked: Question | None = None
    sure: dict[str, datetime.datetime] = {}
    for c in _charges():
        if _set_since(c, rows, set_at):
            continue  # its letters went before a person set the price
        known = sorted([*rows, *new], key=lambda r: r.at)
        prices = _in_force(known, set_at, before=c.at)
        if abs(cost(c.counts, prices) - c.tenths) <= c.slack:
            sure |= dict.fromkeys(c.counts, c.at)
            if asked is not None and asked.kinds <= set(c.counts):
                asked = None
            continue
        taught = {k for k in c.counts if (c.charge.pk, k) in kept}
        if taught:  # already, whatever the tolerance is now
            sure |= dict.fromkeys(c.counts, c.at)
            if asked is not None and asked.kinds <= taught:
                asked = None
            continue
        fresh = c.at - datetime.timedelta(days=FRESH_DAYS)
        open_ = [k for k in c.counts if len(c.counts) > 1 and sure.get(k, fresh) <= fresh]
        open_ = open_ or (list(c.counts) if len(c.counts) == 1 else [])
        if len(open_) != 1:
            asked = Question(c.charge, kinds=set(c.counts))
            continue
        (key,) = open_
        now = _solve(c, key, prices)
        approved = _in_force([r for r in known if r.person_id], set_at, before=c.at)[key]
        if abs(now - approved) > _room(approved, limits):
            asked = Question(c.charge, key, prices[key], now, {key})
            continue
        sure |= dict.fromkeys(c.counts, c.at)
        if asked is not None and asked.kinds <= {key}:
            asked = None
        new.append(MailPrice(key=key, tenths=now, charge=c.charge, at=c.at))
    if asked is not None and _answered(asked, rows, set_at):
        asked = None
    return new, asked


def _set_since(c: _Charge, rows, set_at) -> bool:
    said = [(r.key, r.at) for r in rows if r.person_id] + list(set_at.items())
    return any(key in c.counts and c.sent < at <= c.at for key, at in said)


def _answered(asked: Question, rows, set_at) -> bool:
    """A person set these prices after the charge."""
    said = {r.key for r in rows if r.person_id and r.at >= asked.charge.at}
    said |= {k for k, at in set_at.items() if at >= asked.charge.at}
    return asked.kinds <= said


def learn() -> int:
    """After bank charges settled: keep what they say about the prices."""
    limits = _tolerances() if _learns() else None
    if limits is None:
        return 0
    new, _asked = _go_through(limits)
    for row in new:
        with transaction.atomic():
            _made, created = MailPrice.objects.get_or_create(
                charge=row.charge, key=row.key, defaults={"tenths": row.tenths, "at": row.at}
            )
            if created:
                record_event(
                    "mailing.price_learned",
                    actor=None,
                    target=_made,
                    metadata={"key": row.key, "tenths": row.tenths, "charge_id": row.charge.pk},
                )
    return len(new)


def question() -> Question | None:
    limits = _tolerances() if _learns() else None
    return _go_through(limits)[1] if limits is not None else None


# --- A person's answer -----------------------------------------------------------------------


def read(raw: str) -> int:
    """ "1.059" or "$1.06" as tenths of a cent."""
    try:
        value = Decimal((raw or "").strip().removeprefix("$").replace(",", ""))
        tenths = int((value * 1000).to_integral_value(ROUND_HALF_UP))
        if tenths != value * 1000 or not 0 <= tenths <= MOST_TENTHS:
            raise MailPriceError("no")
    except (InvalidOperation, OverflowError, ValueError) as exc:
        raise MailPriceError(
            "Enter each price in dollars, with up to three decimals, such as 1.059."
        ) from exc
    return tenths


def approve(prices: dict[str, int], *, actor, request=None) -> None:
    """A board member sets the four prices from one of PostGrid's invoices."""
    require(actor, "community.manage_rules")
    if set(prices) != set(KEYS):
        raise MailPriceError("Enter all four prices.")
    if not prices[LETTER]:
        raise MailPriceError("A letter can't cost nothing.")
    with transaction.atomic():
        now = timezone.now()
        for key, tenths in prices.items():
            MailPrice.objects.create(key=key, tenths=tenths, person=actor, at=now)
        record_event("mailing.prices_set", actor=actor, request=request, metadata=dict(prices))


# --- Shown -----------------------------------------------------------------------------------


def page() -> dict | None:
    """The prices on Print and mail service; None when another service is chosen or the
    feature is off."""
    from comms import print_mail

    if not print_mail.feature_on() or not _learns():
        return None
    rows, set_at = _rows(), _rules_set_at()
    now, approved, limits = _in_force(rows, set_at), _approved(rows, set_at), _tolerances()
    asked = _go_through(limits, rows, set_at)[1] if limits is not None else None
    return {
        "rows": [
            {
                "key": k,
                "label": label,
                "now": dollars(now[k]),
                "approved": dollars(approved[k]) if approved[k] != now[k] else "",
                "value": f"{(asked.now if asked and asked.key == k else now[k]) / 1000:.3f}",
            }
            for k, label in KEYS.items()
        ],
        "question": asked,
        "learns": limits is not None,
    }


def recent() -> list[tuple]:
    """(when, words, url) of the prices learned lately, for the page Automations."""
    from django.urls import reverse

    return [
        (
            r.at,
            f"PostGrid's price updated: {KEYS[r.key].lower()} {dollars(r.tenths)}",
            reverse("print_mail_choice"),
        )
        for r in MailPrice.objects.filter(
            charge__isnull=False, charge__settlement__undone_by__isnull=True
        ).order_by("-at", "-pk")[:3]
    ]


def my_items() -> list:
    from django.urls import reverse

    from core.my_items import Item

    if question() is None:
        return []
    return [
        Item(
            "Paper mail",
            "Check PostGrid's prices",
            "A bank charge doesn't fit the prices the portal estimates with",
            reverse("print_mail_choice") + "#prices",
            "warning",
        )
    ]
