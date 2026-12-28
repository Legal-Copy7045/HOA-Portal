"""Bank lines that pay approved bills (D-BILL-SETTLE, owner 2026-12-24).

A person pays a bill at the bank; the bank line then records the payment here.

* ``settle``: one bank line pays one vendor's approved invoices, exactly. It
  records a payment for each and matches them to the line, in one transaction,
  or refuses with a reason. The one way a bank line pays bills: a service with
  its own rules (PostGrid's mailings) picks the invoices and calls it too.
* ``settle_waiting``: with the automation ``bills_pay`` on (Automations), the portal
  settles by itself a line that names one vendor and fits one of its bills, or
  all of its open bills together. It runs with every import, sync and daily
  close, before the coding rules.
* ``waiting``: the rest, for a person: another amount, more than one bill or
  line that fits, a line that does not name the vendor, a payment with no bill.
* ``undo``: takes the whole settlement back. The invoices wait for payment
  again and the portal never settles that line by itself again.

No money moves here, and only the account the association pays bills from is
read. Audit metadata carries ids, counts and amounts, never a bank description.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

from django.db import transaction
from django.utils import timezone
from django.utils.module_loading import import_string

from audit.services import record_event
from core import conflicts, features
from core.money import format_cents
from core.needs import Need
from core.policy import SYSTEM, can, require
from ledger import check_numbers
from ledger.bankfeeds import matching
from ledger.models import (
    AccountingSetup,
    BankMatch,
    BankSettlement,
    BankSettlementItem,
    BankTransaction,
)

KIND = "bills_pay"  # operations.standing
DAYS_BEFORE = 5  # a line may post this long before the bill's date
DAYS_AFTER = 120  # and this long after it
UNSURE = "The bank line has only part of this vendor's name."
OTHERS = "The bank line has more words than this vendor's name: check who was paid."
RECORDED_DAYS = 180  # a payment recorded this long before a line may still be that line's
RECENT = 5  # shown on Automations
LEARN_FROM = 500  # confirmed matches read for the words of a vendor's bank lines
# Vendors that settle their own bank lines: functions taking bank lines and
# returning the ids to leave to them. Named here so nothing settles a line twice.
OWN_MATCHERS = (
    "operations.service_topups.held_line_ids",
    "operations.use_charges.held_line_ids",
)
# Functions returning the ``Waiting`` rows of such a vendor's lines, so people have
# one list. A row may add ``expected`` and its own ``accept_url``, a POST address
# that gets ``line`` and one ``invoice`` for each bill in ``together``.
MORE_ROWS: tuple[str, ...] = ("operations.use_charges.waiting",)
# Called with a settlement somebody took back, to undo what such a matcher added.
AFTER_UNDO: tuple[str, ...] = ("operations.use_charges.undone",)

# Words that say nothing about who was paid.
_BANK_WORDS = frozenset(
    [
        "ach",
        "auto",
        "bank",
        "banking",
        "bill",
        "billpay",
        "card",
        "ccd",
        "check",
        "checking",
        "chk",
        "conf",
        "confirmation",
        "credit",
        "debit",
        "deposit",
        "direct",
        "draft",
        "electronic",
        "external",
        "mobile",
        "online",
        "outgoing",
        "paid",
        "payment",
        "payments",
        "payee",
        "pmt",
        "pos",
        "ppd",
        "purchase",
        "recurring",
        "ref",
        "sent",
        "share",
        "transaction",
        "transfer",
        "trn",
        "vendor",
        "web",
        "wire",
        "withdrawal",
        "zelle",
    ]
)
_COMMON_WORDS = frozenset(
    [
        "american",
        "association",
        "associates",
        "brothers",
        "center",
        "city",
        "commercial",
        "community",
        "construction",
        "contracting",
        "contractors",
        "county",
        "customer",
        "department",
        "development",
        "east",
        "electric",
        "electrical",
        "energy",
        "enterprises",
        "first",
        "general",
        "group",
        "home",
        "homes",
        "insurance",
        "landscape",
        "landscaping",
        "lawn",
        "maintenance",
        "management",
        "national",
        "north",
        "office",
        "park",
        "paving",
        "penn",
        "pennsylvania",
        "plumbing",
        "power",
        "professional",
        "property",
        "quality",
        "security",
        "service",
        "services",
        "snow",
        "solutions",
        "south",
        "state",
        "supply",
        "systems",
        "township",
        "united",
        "utilities",
        "water",
        "west",
    ]
)


# Words around a name in a bank line that name nobody.
_FILLER = frozenset(
    [
        "account",
        "acct",
        "and",
        "at",
        "by",
        "co",
        "com",
        "date",
        "des",
        "descr",
        "entry",
        "for",
        "from",
        "id",
        "in",
        "indn",
        "inv",
        "invoice",
        "invoices",
        "memo",
        "no",
        "number",
        "of",
        "on",
        "pa",
        "the",
        "to",
        "us",
        "usa",
    ]
)


class SettleError(ValueError):
    """A refusal with a message safe to show."""


def enabled() -> bool:
    from operations import standing

    return _features_on() and standing.in_force(KIND) is not None


def _features_on() -> bool:
    # The bank's lines are read into the books: without them nothing runs.
    return features.enabled("bank_feeds") and features.enabled("books")


def not_ready() -> str:
    """Why the automation can't be turned on yet, or ""."""

    if not features.enabled("books"):
        return Need(
            "Turn on Books and month-end close first, on Features.",
            "features",
            action="Open Features",
        )
    if not features.enabled("bank_feeds"):
        return Need("Turn on Bank feeds first, on Features.", "features", action="Open Features")
    if not matching.paying_connection_ids():
        return "Choose the primary operating account on Bank feeds first."
    return ""


def recent() -> list[tuple]:
    """(when, words, url) of what it recorded lately, newest first."""
    from django.urls import reverse

    rows = (
        standing()
        .filter(settled_by__isnull=True)
        .prefetch_related("items__payment__invoice__vendor")
    )
    out = []
    for done in rows.order_by("-pk")[:RECENT]:
        invoices = [i.payment.invoice for i in done.items.all()]
        out.append(
            (
                done.settled_at,
                f"{invoices[0].vendor.name}: {format_cents(-done.transaction.amount_cents)} "
                f"recorded for invoice {', '.join(i.number for i in invoices)}",
                reverse("invoice_detail", args=[invoices[0].pk]),
            )
        )
    return out


# --- Whose payment a line is --------------------------------------------------------


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", re.sub(r"['\u2019.]", "", (text or "").casefold()))


def _telling(word: str) -> bool:
    """Whether a word says who was paid."""
    return (
        len(word) >= 4
        and not word.isdigit()
        and not {word, word.removesuffix("s")} & (_COMMON_WORDS | _BANK_WORDS)
    )


def _signature(line) -> tuple[str, ...]:
    """The words of a line that stay the same from one payment to the next."""
    return tuple(w for w in _words(line.description) if w.isalpha() and w not in _BANK_WORDS)


def _score(line_words: list[str], name: str) -> int:
    """How many words of a vendor's name the line carries; 0 when they could be
    anyone's. The bank cuts long descriptions, so its last word may be cut short."""
    from operations.bills import _NOISE

    mine = [w for w in _words(name) if w not in _NOISE]
    seen = set(line_words)
    last = line_words[-1] if line_words else ""
    found = [w for w in mine if w in seen or (len(last) >= 5 and w.startswith(last))]
    if not any(map(_telling, found)) and (len(mine) < 2 or len(found) < len(mine)):
        return 0
    return len(found)


def _whole(line_words: list[str], name: str) -> bool:
    """The line carries every telling word of the name, and two words where the
    name has two: one shared word ("Smith") may be somebody else's."""
    from operations.bills import _NOISE

    name = re.sub(r"\([^)]*\)", " ", name)  # a note of ours, never in the bank's words
    mine = {w for w in _words(name) if w not in _NOISE}
    last = line_words[-1] if line_words else ""
    found = {w for w in mine if w in line_words or (len(last) >= 5 and w.startswith(last))}
    telling = {w for w in mine if not {w, w.removesuffix("s")} & _COMMON_WORDS}
    return telling <= found and len(found) >= min(2, len(mine))


def _others(line_words: list[str], names: list[str]) -> bool:
    """Whether the line has words besides the vendor's names. They may be who was
    really paid ("Zelle to Morgan Reed, memo Lakeview Lawns"), so a person looks once."""
    from operations.bills import _NOISE

    known = {w for n in names for w in _words(n)} | _BANK_WORDS | _FILLER | _NOISE
    last = line_words[-1] if line_words else ""
    return any(
        w.isalpha()
        and len(w) >= 2  # "Li Wu"
        and w not in known
        and not (w == last and any(k.startswith(w) for k in known))
        for w in line_words
    )


class _Names:
    """Which vendor a bank line names, and whether surely: every telling word of its
    name, or the same words as a line a person matched to that vendor before."""

    def __init__(self):
        from operations.models import InvoicePayment, Vendor
        from operations.onboarding_models import VendorProfile

        self.vendors = {v.pk: v for v in Vendor.objects.all()}
        self.names = {pk: [v.name] for pk, v in self.vendors.items()}
        for pk, legal, dba in VendorProfile.objects.values_list("vendor_id", "legal_name", "dba"):
            self.names[pk] += [n for n in (legal, dba) if n]
        self.learned: dict[tuple, set[int]] = {}
        confirmed = list(
            matching.active_matches()
            .filter(kind="payment", confirmed_by__isnull=False)
            .select_related("transaction")
            .order_by("-pk")[:LEARN_FROM]
        )
        paid = dict(
            InvoicePayment.objects.filter(pk__in=[m.object_id for m in confirmed]).values_list(
                "pk", "invoice__vendor_id"
            )
        )
        for m in confirmed:
            words = _signature(m.transaction)
            if m.object_id in paid and any(map(_telling, words)):
                self.learned.setdefault(words, set()).add(paid[m.object_id])

    def doubt(self, line, vendor) -> str:
        """Why a line that names ``vendor`` still needs a person."""
        words = _words(line.description)
        return OTHERS if any(_whole(words, n) for n in self.names[vendor.pk]) else UNSURE

    def vendor(self, line) -> tuple[object, str]:
        """The vendor and how surely: "name", "learned" or "" (a person looks)."""
        known = self.learned.get(_signature(line), set())
        learned = next(iter(known)) if len(known) == 1 else None
        words = _words(line.description)
        scores = {pk: max(_score(words, n) for n in names) for pk, names in self.names.items()}
        best = max(scores.values(), default=0)
        if best:
            top = [pk for pk, score in scores.items() if score == best]
            if len(top) == 1 and learned in (None, top[0]):
                whole = any(_whole(words, n) for n in self.names[top[0]])
                clear = whole and not _others(words, self.names[top[0]])
                sure = "name" if clear else "learned" if learned else ""
                return self.vendors[top[0]], sure
            if learned is not None:
                # The words name somebody else as well as before, or better.
                return self.vendors[learned], "learned" if learned in top else ""
        return (self.vendors[learned], "learned") if learned is not None else (None, "")


def booked_lines(names, cents: int, day, *, days: int) -> list[BankTransaction]:
    """Payments of ``cents`` near ``day`` that name one of ``names`` and were booked as an
    expense, not as a bill's payment. A service's top-ups have their own check."""
    from datetime import timedelta

    from ledger.books import coding

    try:
        near = (day - timedelta(days=days), day + timedelta(days=days))
        ids = coding.coded_entries().filter(
            transaction__amount_cents=-cents,
            transaction__posted_on__range=near,
            service_topup__isnull=True,
        )
        lines = BankTransaction.objects.filter(
            pk__in=ids.values("transaction_id"), void__isnull=True
        )
        found = list(lines.order_by("posted_on", "pk"))
    except OverflowError:
        return []
    return [x for x in found if any(n and _score(_words(x.description), n) for n in names)]


# --- The lines and the bills ----------------------------------------------------------


@dataclass
class Bill:
    """An approved invoice and what is still to pay on it."""

    invoice: object
    remaining: int


def open_bills() -> list[Bill]:
    """Approved invoices not paid in full. Never one that pays a member's
    expense claim: that is paid from the claim (D66, D77)."""
    from django.db.models import Sum

    from operations.models import Invoice, ReimbursementInvoice

    claims = ReimbursementInvoice.objects.values("invoice_id")
    rows = (
        Invoice.objects.filter(state="approved")
        .exclude(pk__in=claims)
        .select_related("vendor")
        .annotate(paid_cents=Sum("payments__amount_cents"))
        .order_by("invoice_date", "pk")
    )
    bills = [Bill(i, i.amount_cents - (i.paid_cents or 0)) for i in rows]
    return [b for b in bills if b.remaining > 0]


def _near(bill: Bill, line) -> bool:
    gap = (line.posted_on - bill.invoice.invoice_date).days
    return -DAYS_BEFORE <= gap <= DAYS_AFTER


def elsewhere(lines) -> set[int]:
    """Lines a vendor's own matcher deals with."""
    out: set[int] = set()
    for path in OWN_MATCHERS:
        out |= import_string(path)(lines)
    return out


def _lines() -> list[BankTransaction]:
    """Money out of the paying account that nothing else explains."""
    lines = _unhandled()
    held = elsewhere(lines) if lines else set()
    return _unexplained([x for x in lines if x.pk not in held])


def lines_of(matcher) -> list[BankTransaction]:
    """The lines one of ``OWN_MATCHERS`` holds, money back too, that nothing else explains."""
    lines = _unhandled(money_in=True)
    held = matcher(lines) if lines else set()
    return _unexplained([x for x in lines if x.pk in held])


def _unhandled(*, money_in: bool = False) -> list[BankTransaction]:
    from ledger.books import coding

    paying = matching.paying_connection_ids()
    if not paying:
        return []
    lines = coding.unhandled_lines(connection_ids=paying)
    return [x for x in lines if x.amount_cents < 0 or money_in]


def _unexplained(lines: list[BankTransaction]) -> list[BankTransaction]:
    if not lines:
        return []
    held = check_numbers.bank_lines_used(x.pk for x in lines)
    lines = [x for x in lines if x.pk not in held]
    # A payment or check already recorded: the bank feed's own match.
    rows = matching.suggestions(lines, limit=None)
    theirs = _anothers_payment([r for r in rows if r["candidates"]])
    return [r["line"] for r in rows if not r["candidates"] or r["line"].pk in theirs]


def pays_named_vendor(rows: list[dict]):
    """A test of (line, candidate): the candidate is a payment to the vendor the line names."""
    names, paid = _Names(), _paid_to(rows)

    def test(line, candidate) -> bool:
        vendor, _sure = names.vendor(line)
        return (
            vendor is not None
            and candidate.kind == "payment"
            and paid.get(candidate.object_id) == vendor.pk
        )

    return test


def _paid_to(rows: list[dict]) -> dict[int, int]:
    """payment id -> its vendor, for the payments among the rows' candidates."""
    from operations.models import InvoicePayment

    ids = {c.object_id for r in rows for c in r["candidates"] if c.kind == "payment"}
    return dict(InvoicePayment.objects.filter(pk__in=ids).values_list("pk", "invoice__vendor_id"))


def _anothers_payment(rows: list[dict]) -> set[int]:
    """Lines that surely name one vendor while every recorded payment of that amount
    went to another: the amount and the date alone don't make it theirs."""
    if not rows:
        return set()
    names, paid = _Names(), _paid_to(rows)
    out = set()
    for r in rows:
        vendor, sure = names.vendor(r["line"])
        if sure and all(
            c.kind == "payment"
            and paid.get(c.object_id) != vendor.pk
            and not matching.reference_in(r["line"], c.refs)
            for c in r["candidates"]
        ):
            out.add(r["line"].pk)
    return out


def _recorded(rows: list[Waiting]) -> dict[int, str]:
    """line id -> why its payment may be recorded already, though not near the line's
    date: the vendor's payment of that amount the bank hasn't shown, or its check number."""
    from operations.models import InvoicePayment

    if not rows:
        return {}
    open_payments = [c for c in matching._open_items(timezone.localdate()) if c.kind == "payment"]
    paid_to = dict(
        InvoicePayment.objects.filter(pk__in=[c.object_id for c in open_payments]).values_list(
            "pk", "invoice__vendor_id"
        )
    )
    numbers = {r.line.pk: _number(r.line) for r in rows}
    wanted = {n for n in numbers.values() if n}
    checks = check_numbers.taken(wanted) if wanted else set()
    used = InvoicePayment.objects.filter(
        method="check", amount_cents__gt=0, reference__in=wanted, taken_back__isnull=True
    )
    checks |= set(used.values_list("reference", flat=True)) if wanted else set()
    out = {}
    for r in rows:
        # A payment and its reversal together are nothing.
        left = sum(
            1 if c.amount_cents < 0 else -1
            for c in open_payments
            if abs(c.amount_cents) == r.cents
            and paid_to.get(c.object_id) == r.vendor.pk
            and (r.line.posted_on - c.on).days <= RECORDED_DAYS
        )
        if left > 0:
            out[r.line.pk] = (
                f"A payment of this amount to {r.vendor.name} is already recorded, and the bank "
                "hasn't shown it yet: this may be it."
            )
        elif numbers[r.line.pk] in checks:
            out[r.line.pk] = f"Check {numbers[r.line.pk]} is already recorded."
    return out


@dataclass
class Waiting:
    """A bank line that may pay a bill. ``ready``: nobody needs to look."""

    line: BankTransaction
    why: str = ""
    vendor: object = None
    choices: list[Bill] = field(default_factory=list)  # each pays the line exactly
    part: list[Bill] = field(default_factory=list)  # bills larger than the line
    together: list[Bill] = field(default_factory=list)  # all of them, paid by the line
    expected: int | None = None  # cents, where a vendor's own matcher expected another amount
    blocked: str = ""  # why no payment can be recorded from this line now
    open_bill: bool = False  # the vendor it names has a bill to pay, of whatever amount
    accept_url: str = ""  # and where its button to accept the difference posts
    others: list[Bill] = field(default_factory=list)  # the bills to pick other ones from
    not_these: str = ""  # why ``together``, only a guess, can't be accepted; ``others`` can

    @property
    def cents(self) -> int:
        return -self.line.amount_cents

    @property
    def ready(self) -> bool:
        return not self.why

    @property
    def bills(self) -> list[Bill]:
        return self.together or self.choices

    def named_open_bill(self) -> bool:
        return self.vendor is not None and bool(
            self.open_bill or self.choices or self.part or self.together
        )


def _look(line, bills: list[Bill], names: _Names, undone: set[int]) -> Waiting | None:
    """What ``line`` pays; None when it has nothing to do with a bill."""
    vendor, sure = names.vendor(line)
    row = Waiting(line, vendor=vendor)
    near = [b for b in bills if _near(b, line)]
    exact = [b for b in near if b.remaining == row.cents]
    mine = [b for b in near if row.vendor and b.invoice.vendor_id == row.vendor.pk]
    named = [b for b in exact if b in mine]
    owed_any = [b for b in bills if row.vendor and b.invoice.vendor_id == row.vendor.pk]
    row.open_bill = bool(owed_any)
    doubt = "" if sure or not row.vendor else names.doubt(line, row.vendor)
    if sure == "learned" and len(exact) > len(named):
        sure, doubt = "", UNSURE  # another vendor's bill has this amount too
    if named:
        row.choices = named
        if len(named) > 1:
            row.why = "More than one of this vendor's bills has this amount."
        elif not sure:
            row.why = doubt
    elif len(mine) > 1 and sum(b.remaining for b in mine) == row.cents:
        row.together = mine
        if not sure:
            row.why = doubt
    elif exact:
        row.choices = exact
        row.why = (
            f"The amount fits, but the bank line names {row.vendor.name}."
            if row.vendor
            else "The amount fits, but the bank line doesn't clearly name the vendor."
        )
    elif mine:
        row.part = [b for b in mine if b.remaining > row.cents]
        owed = " and ".join(format_cents(b.remaining) for b in mine[:3])
        row.why = f"The amount differs: {owed} is open on {row.vendor.name}'s bills."
    elif owed_any:
        row.choices = [b for b in owed_any if b.remaining == row.cents]
        row.part = [b for b in owed_any if b.remaining > row.cents]
        row.why = f"{row.vendor.name}'s open bill is dated long before or after this payment."
    elif row.vendor:
        row.why = f"No approved bill from {row.vendor.name} is waiting for a payment."
    else:
        return None
    if line.pk in undone:
        row.why = "It was recorded as a payment before and undone."
    return row


def _blocked(row: Waiting) -> str:
    """Why no payment can be recorded from this line now, or "". Bills of a vendor
    that can't be paid now are left out while others are left."""
    from ledger.books import periods
    from operations.services import payment_block_reason

    if periods.is_closed(row.line.posted_on):
        return "The bank line is in a closed month."
    why = {b.invoice.pk: payment_block_reason(b.invoice) for b in row.bills + row.part}
    stopped = [reason for reason in why.values() if reason]
    if not stopped:
        return ""
    if row.together or len(stopped) == len(why):
        return stopped[0]
    row.choices = [b for b in row.choices if not why[b.invoice.pk]]
    row.part = [b for b in row.part if not why[b.invoice.pk]]
    return ""


def undone_line_ids() -> set[int]:
    """Lines whose payment somebody took back: never settled by themselves again."""
    return set(
        BankSettlement.objects.filter(undoes__isnull=False).values_list("transaction_id", flat=True)
    )


def _all_rows() -> list[Waiting]:
    lines = _lines()
    if not lines:
        return []
    names, bills = _Names(), open_bills()
    undone = undone_line_ids()
    rows = [r for r in (_look(x, bills, names, undone) for x in lines) if r is not None]
    recorded = _recorded([r for r in rows if r.ready])
    for r in rows:
        r.why = r.why or recorded.get(r.line.pk, "")
    wanted = Counter(b.invoice.pk for r in rows if r.ready for b in r.bills)
    for r in rows:
        if r.ready and any(wanted[b.invoice.pk] > 1 for b in r.bills):
            r.why = "More than one bank line fits this bill: it may have been paid twice."
        r.blocked = _blocked(r)
        if r.ready:
            r.why = r.blocked
    return rows


def waiting() -> list[Waiting]:
    """The bank lines a person looks at: this automation's while it is on, and
    those of the vendors with their own matcher."""
    rows = [r for r in _all_rows() if not r.ready] if enabled() else []
    for path in MORE_ROWS:
        rows += import_string(path)()
    return rows


def held_for_person() -> set[int]:
    """Lines naming a vendor with an open bill: a coding rule would book the
    cost a second time, so it leaves them."""
    return {r.line.pk for r in waiting() if r.named_open_bill()}


# --- Recording -------------------------------------------------------------------------


def _number(line) -> str:
    """The line's check number, digits only."""
    return "".join(re.findall(r"[0-9]", line.check_number or ""))


def _method(line) -> str:
    words = _words(line.description)
    if (line.check_number or "").strip():
        return "check"
    if {"card", "pos"} & set(words):  # its processor reports it, not our Form 1099
        return "card"
    return "check" if "check" in words[:1] else "ach"


def settle(
    line: BankTransaction, invoices, *, actor, note: str = "", part: bool = False, request=None
) -> BankSettlement:
    """Record ``line`` as the payment of ``invoices`` (one vendor's, approved)
    and match it, or refuse with ``SettleError``. What is still to pay on them
    must add up to the line, unless ``part``: then the line is a part payment
    of one larger invoice, which needs a note."""
    from operations import services as operations

    require(actor, "invoice.record_payment")
    require(actor, "bank_feed.match")
    by_itself = actor is SYSTEM
    note = " ".join((note or "").split())[:200]
    ids = sorted({i.pk for i in invoices})
    if not ids:
        raise SettleError("Choose the invoice this bank line pays.")
    for invoice in invoices:  # D65: before the transaction, so the audit record stays
        conflicts.refuse(
            actor, invoice, area="invoice", action="settle", request=request, error=SettleError
        )
    cents = -line.amount_cents
    if cents <= 0:
        raise SettleError("Only money paid out can pay a bill.")
    with transaction.atomic():
        # One lock for matching, coding, closing and reconciling.
        AccountingSetup.objects.select_for_update().get(pk=AccountingSetup.get().pk)
        check_numbers.lock()  # and one for a line that clears a check
        _line_free(line)
        bills = [b for b in open_bills() if b.invoice.pk in ids]
        if len(bills) != len(ids):
            raise SettleError("Only approved invoices that are not paid yet can be paid.")
        if len({b.invoice.vendor_id for b in bills}) != 1:
            raise SettleError("One bank line pays the bills of one vendor.")
        if part:
            if len(bills) != 1 or bills[0].remaining <= cents:
                raise SettleError("A part payment is for one invoice larger than the bank line.")
            if len(note) < 3:
                raise SettleError("Add a note saying why only part of the invoice was paid.")
        elif sum(b.remaining for b in bills) != cents:
            raise SettleError("The invoices don't add up to the bank line's amount.")
        done = BankSettlement.objects.create(
            transaction=line, settled_by=None if by_itself else actor, note=note
        )
        number = _number(line)
        for b in bills:
            try:
                payment = operations.record_payment(
                    b.invoice,
                    paid_on=line.posted_on,
                    method=_method(line),
                    amount_cents=cents if part else b.remaining,
                    reference=number if len(number) <= 8 else "",
                    note=note or "Recorded from the bank statement",
                    actor=actor,
                    request=request,
                )
            except operations.OperationsError as exc:
                raise SettleError(str(exc)) from exc
            match = BankMatch.objects.create(
                transaction=line,
                kind="payment",
                object_id=payment.pk,
                confirmed_by=None if by_itself else actor,
            )
            BankSettlementItem.objects.create(settlement=done, payment=payment, match=match)
        record_event(
            "bank_feed.bill_paid",
            actor=None if by_itself else actor,
            request=request,
            target=done,
            metadata={
                "line_id": line.pk,
                "invoices": len(bills),
                "amount_cents": cents,
                "part": part,
                "automatic": by_itself,
            },
        )
    return done


def _line_free(line) -> None:
    """The line still counts, is not used, and its month is open."""
    from ledger.bankfeeds import services as bank_services
    from ledger.books import coding
    from ledger.books.close import refuse_match_into_closed

    if bank_services.is_voided(line.pk):
        raise SettleError(bank_services.VOIDED_LINE)  # BUG-004
    if check_numbers.bank_line_used(line):
        raise SettleError("This bank line already cleared a check.")
    if line.pk in coding.handled_line_ids():
        raise SettleError("This bank line is already matched or coded.")
    if line.connection_id not in matching.paying_connection_ids():
        raise SettleError("Bills are paid from the primary operating account only.")
    refuse_match_into_closed(line, line.posted_on, error=SettleError)  # D70


def settle_waiting() -> int:
    """Settle, with the automation on, every line nobody needs to look at."""
    from operations import standing as approvals

    st = approvals.in_force(KIND) if _features_on() else None
    if st is None:
        return 0
    done = 0
    for row in _all_rows():
        if not row.ready:
            continue
        try:
            with transaction.atomic():
                if not approvals.hold(st):
                    break  # turned off meanwhile
                AccountingSetup.objects.select_for_update().get(pk=AccountingSetup.get().pk)
                if _recorded([row]):
                    continue  # recorded by a person since the lines were read
                settle(row.line, [b.invoice for b in row.bills], actor=SYSTEM)
        except SettleError:
            continue
        done += 1
    return done


# --- Undoing ---------------------------------------------------------


def standing():
    return BankSettlement.objects.filter(undoes__isnull=True, undone_by__isnull=True)


def of_match(match: BankMatch) -> BankSettlement | None:
    """The standing settlement a match is part of."""
    return standing().filter(items__match=match).first()


PAYS_BILL = "That bank line is already recorded as a bill's payment."


def pays_bills(line) -> bool:
    """Whether a bank line is the payment of a bill, so it clears no check as well."""
    return standing().filter(transaction=line).exists()


def undone_payment_ids() -> set[int]:
    """Payments taken back and their reversals: together nothing, so neither
    waits for the bank or can be matched."""
    from operations.models import InvoicePayment

    items = BankSettlementItem.objects.all()
    # One typed by mistake and undone on its invoice (D-PAYMENT-UNDO).
    typed = InvoicePayment.objects.filter(takes_back__isnull=False).values_list(
        "pk", "takes_back_id"
    )
    return (
        set(items.filter(settlement__undone_by__isnull=False).values_list("payment_id", flat=True))
        | set(items.filter(settlement__undoes__isnull=False).values_list("payment_id", flat=True))
        | {pk for pair in typed for pk in pair}
    )


def undo(done: BankSettlement, *, actor, request=None) -> BankSettlement:
    """Take a settlement back: its matches, its payments, in one step."""
    require(actor, "invoice.record_payment")
    require(actor, "bank_feed.match")
    for item in done.items.select_related("payment__invoice"):
        conflicts.refuse(
            actor,
            item.payment.invoice,
            area="invoice",
            action="settle_undo",
            request=request,
            error=SettleError,
        )
    return take_back(done, actor=actor, request=request)


def take_back(done: BankSettlement, *, actor, request=None) -> BankSettlement:
    """``undo`` without the person's own checks: reversing a wrong statement
    import takes back every payment its lines recorded (board only there)."""
    from ledger.books.periods import is_closed
    from ledger.models import ReconciledItem
    from operations import services as operations

    with transaction.atomic():
        AccountingSetup.objects.select_for_update().get(pk=AccountingSetup.get().pk)
        if not standing().filter(pk=done.pk).exists():
            raise SettleError("This payment is already undone.")
        items = list(done.items.select_related("payment", "match"))
        paid = [i.payment_id for i in items]
        if ReconciledItem.objects.filter(kind="payment", object_id__in=paid).exists():
            raise SettleError("This payment is on a reconciled statement, so it stays.")
        if is_closed(done.transaction.posted_on):
            raise SettleError("This bank line is in a closed month, so its payment stays.")
        back = BankSettlement.objects.create(
            transaction_id=done.transaction_id, undoes=done, settled_by=actor
        )
        for item in items:
            try:
                reversal = operations.reverse_payment(
                    item.payment,
                    note="Not this invoice's payment: undone",
                    actor=actor,
                    request=request,
                )
            except operations.OperationsError as exc:
                raise SettleError(str(exc)) from exc
            match = BankMatch.objects.create(
                transaction_id=done.transaction_id,
                kind="payment",
                object_id=item.payment_id,
                undoes=item.match,
                confirmed_by=actor,
            )
            BankSettlementItem.objects.create(settlement=back, payment=reversal, match=match)
        record_event(
            "bank_feed.bill_payment_undone",
            actor=actor,
            request=request,
            target=done,
            metadata={"line_id": done.transaction_id, "invoices": len(items)},
        )
        for path in AFTER_UNDO:
            import_string(path)(done)
    return back


# --- Shown on Invoices and in My items ------------------------------------------------


def may_settle(user) -> bool:
    return can(user, "invoice.record_payment") and can(user, "bank_feed.match")


def page(user) -> list[Waiting]:
    """The lines to look at, without another person's to decide (D65)."""
    if not may_settle(user):
        return []
    rows = waiting()
    for r in rows:
        r.choices = [b for b in r.choices if not conflicts.bars_decision(user, b.invoice)]
        r.part = [b for b in r.part if not conflicts.bars_decision(user, b.invoice)]
        if any(conflicts.bars_decision(user, b.invoice) for b in r.together + r.others):
            r.together, r.others, r.accept_url = [], [], ""
        if r.accept_url and not can(user, "invoice.approve", second=False):
            r.accept_url, r.others = "", []  # accepting a difference approves a cost
    return rows


def line_for(line_id) -> BankTransaction | None:
    from ledger.bankfeeds import services as bank_services

    return bank_services.live_lines().filter(pk=line_id or 0).first()


def settled_payments(invoice) -> dict[int, BankMatch]:
    """payment id -> its match, for payments a bank line recorded and nobody undid."""
    return {
        i.payment_id: i.match
        for i in BankSettlementItem.objects.filter(
            payment__invoice=invoice, settlement__in=standing()
        ).select_related("match", "settlement")
    }


def my_items(user) -> list:
    from django.urls import reverse

    from core.my_items import Item

    if not may_settle(user):
        return []
    count = len(waiting())
    if not count:
        return []
    return [
        Item(
            "Invoices",
            f"{count} bank payment{'' if count == 1 else 's'} to check",
            "Another amount, more than one bill that fits, or no bill.",
            f"{reverse('invoices')}#bank-payments",
            "warning",
            nav="invoices",
            icon="receipt",
        )
    ]
