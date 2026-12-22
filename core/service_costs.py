"""What the outside services cost (D-SERVICE-COSTS, owner 2026-12-22: "Can we ingest the
billing details from all our third parties?", then "Pull in all the different outside services.
I don't need daily numbers if weekly is cheaper to get").

One page, ``/ops/costs/``, for the board and the sysadmin (``system.service_costs``): every
outside service's cost this month and by month. Each figure says where it comes from:

* ``BILLED``: the provider's own figure, read weekly by the worker (``core.service_bills``:
  Twilio, Amazon, Cloudflare) or already copied for another page (Stripe's fees, DocuPost's
  settlements);
* ``ESTIMATED``: the portal's own count times the published price (Amazon email until its bill
  can be read, Gemini, PostGrid and Click2Mail letters);
* ``TYPED``: a price a person typed in (a domain, the bank feed), or PostGrid's monthly bill.

The page only shows figures. It never enters an invoice or posts to the books: a figure whose
cost the books already hold (Stripe's fees, mailed letters) says so, so nobody enters it twice.
Amounts are micros (millionths of a dollar), because a month of email can cost under a cent.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field

from django.db import transaction
from django.db.models import Q, Sum
from django.db.models.functions import TruncMonth
from django.utils import timezone

from audit.services import record_event
from core import policy
from core.scoping import system_access

PERMISSION = "system.service_costs"
BILLED, ESTIMATED, TYPED = "billed", "estimated", "typed"
KIND_WORDS = {BILLED: "Billed", ESTIMATED: "Estimated", TYPED: "Typed in"}
KIND_TONES = {BILLED: "success", ESTIMATED: "warning", TYPED: "neutral"}
MICROS_PER_CENT = 10_000
MONTHS = 6
# Amazon SES, dollars per 1,000 emails on the plan new accounts start on, in micros per email
# (checked 2026-12-22, aws.amazon.com/ses/pricing). Used only until Amazon's bill can be read.
SES_MICROS_PER_EMAIL = 160
MAX_PRICE_CENTS = 10_000_000


class CostError(ValueError):
    """A refusal with a message safe to show."""


@dataclass(frozen=True)
class Figure:
    micros: int
    kind: str
    # The provider still counts this month, or part of it is not settled yet.
    note: str = ""


@dataclass
class Row:
    key: str
    name: str
    what: str
    figures: dict = field(default_factory=dict)  # first of the month -> Figure
    in_books: str = ""  # how the books already hold it ("" when they do not)
    read_at: datetime.datetime | None = None
    lines: tuple = ()  # this month's parts, (name, micros)
    link: str = ""  # URL name of the page that explains the figure
    note: str = ""


def dollars(micros: int) -> str:
    """ "$1.23"; under a cent but not zero, "under $0.01"."""
    cents = round(micros / MICROS_PER_CENT)
    if cents == 0 and micros > 0:
        return "under $0.01"
    return f"-${-cents / 100:,.2f}" if cents < 0 else f"${cents / 100:,.2f}"


def first_of(day: datetime.date) -> datetime.date:
    return day.replace(day=1)


def add_months(month: datetime.date, n: int) -> datetime.date:
    total = month.year * 12 + month.month - 1 + n
    return datetime.date(total // 12, total % 12 + 1, 1)


def months(count: int = MONTHS, today: datetime.date | None = None) -> list[datetime.date]:
    """The last ``count`` months, this one first."""
    now = first_of(today or timezone.localdate())
    return [add_months(now, -n) for n in range(count)]


def _bounds(listed: list[datetime.date]):
    """The first moment of the oldest month and the first one after the newest."""
    tz = timezone.get_current_timezone()

    def at(day):
        return datetime.datetime.combine(day, datetime.time.min, tzinfo=tz)

    return at(listed[-1]), at(add_months(listed[0], 1))


def _by_month(queryset, when: str, amount: str) -> dict[datetime.date, int]:
    """Sum of ``amount`` per community month."""
    rows = (
        queryset.annotate(_month=TruncMonth(when, tzinfo=timezone.get_current_timezone()))
        .order_by()
        .values("_month")
        .annotate(_total=Sum(amount))
    )
    return {r["_month"].date(): int(r["_total"] or 0) for r in rows}


# --- Each service ----------------------------------------------------------------------


def _bills(listed) -> dict[str, dict]:
    from core.models import ServiceBill

    out: dict[str, dict] = {}
    for bill in ServiceBill.objects.filter(month__in=listed):
        out.setdefault(bill.service, {})[bill.month] = bill
    return out


def _billed_row(row: Row, bills: dict, listed) -> Row:
    for month, bill in bills.items():
        row.figures[month] = Figure(bill.amount_micros, BILLED, "" if bill.final else "so far")
    now = bills.get(listed[0])
    if now is not None:
        row.lines = tuple((str(n), int(m)) for n, m in now.lines)
    return row


def _amazon(listed, bills, connected) -> Row | None:
    from comms.models import OutgoingEmail

    start, end = _bounds(listed)
    with system_access("service costs"):
        sent = _by_month(
            OutgoingEmail.objects.filter(provider="ses", sent_at__gte=start, sent_at__lt=end),
            "sent_at",
            "recipients",
        )
    if not (connected("ses") or sent or bills):
        return None
    row = Row("amazon", "Amazon (email)", "Sends the portal's email (Amazon SES).")
    for month, count in sent.items():
        row.figures[month] = Figure(
            count * SES_MICROS_PER_EMAIL, ESTIMATED, f"{count:,} emails at $0.16 per 1,000"
        )
    if bills:
        row.what += " The bill covers everything on the same Amazon account."
    return _billed_row(row, bills, listed)


def _twilio(listed, bills, connected) -> Row | None:
    if not (connected("sms") or connected("twilio_verify") or bills):
        return None
    row = Row("twilio", "Twilio (texts and phone codes)", "Text messages and sign-in codes.")
    return _billed_row(row, bills, listed)


def _cloudflare(listed, bills, connected) -> Row | None:
    if not (connected("cloudflare_billing") or bills):
        return None
    row = Row(
        "cloudflare",
        "Cloudflare (use above the free allowance)",
        "Carries the site and keeps files and backup copies. Months follow Cloudflare's own "
        "billing dates. A plan with a fixed price isn't in this figure: type it in below.",
    )
    return _billed_row(row, bills, listed)


def _gemini(listed, bills, connected) -> Row | None:
    from core.models import AIUsage

    start, end = _bounds(listed)
    spent = _by_month(AIUsage.objects.filter(at__gte=start, at__lt=end), "at", "cost_micros")
    if not (connected("ai") or spent):
        return None
    row = Row(
        "gemini",
        "Google Gemini (AI)",
        "The help assistant and the other AI features, at Google's paid prices. On Google's "
        "free tier nothing is billed.",
        link="sysadmin_area:usage",
    )
    row.figures = {m: Figure(v, ESTIMATED) for m, v in spent.items()}
    return row


def _stripe_lines(listed):
    from payments.models import StripeBalanceTransaction

    start, end = _bounds(listed)
    return StripeBalanceTransaction.objects.filter(
        livemode=True, created__gte=start, created__lt=end
    )


def _stripe(listed, bills, connected) -> Row | None:
    fees = _by_month(_stripe_lines(listed).exclude(fee_cents=0), "created", "fee_cents")
    if not fees and not connected("stripe"):
        return None
    return Row(
        "stripe",
        "Stripe (online payments)",
        "Its fees, taken from each payment before the rest is paid out.",
        figures={m: Figure(cents * MICROS_PER_CENT, BILLED) for m, cents in fees.items()},
        in_books="Posts to the books by itself",
        note="" if fees else "Test payments cost nothing and aren't counted.",
    )


def _stripe_account(listed, bills, connected) -> Row | None:
    """What Stripe charges the account itself, not one payment: balance lines
    of type stripe_fee, the amount below zero and no fee of their own. The
    books post only payment fees, so these are not in them."""
    own = _by_month(_stripe_lines(listed).filter(type="stripe_fee"), "created", "amount_cents")
    if not own:
        return None
    return Row(
        "stripe_account",
        "Stripe (charges to the account)",
        "Charges for Stripe's own services, not for one payment. These don't post to the books "
        "by themselves.",
        figures={m: Figure(-cents * MICROS_PER_CENT, BILLED) for m, cents in own.items()},
    )


MAIL_NAMES = {
    "postgrid": "PostGrid (mailed letters)",
    "docupost": "DocuPost (mailed letters)",
    "click2mail": "Click2Mail (mailed letters)",
}


MAIL_IN_BOOKS = {
    "postgrid": "Each mailing is entered as an invoice when it's sent",
    "docupost": "Entered as an invoice once DocuPost has accepted every letter",
    "click2mail": "Each mailing is entered as an invoice when it's sent",
}


def _mail_rows(listed, connected) -> list[Row]:
    """The print-and-mail services. Every live mailing becomes an invoice, so
    these figures are already in the books. DocuPost says only once it has
    accepted the letters whether they were real (Sandbox Mode mails nothing),
    so its mailings are never stored as live: its settlement tells."""
    from comms.models import PostGridTrueUp, PrintMailState, ProviderMailing, ProviderSettlement
    from documents.models import BoardLetterEvent, BoardLetterEventKind

    start, end = _bounds(listed)
    with system_access("service costs"):
        sent = list(
            ProviderMailing.objects.filter(
                Q(live=True) | Q(provider="docupost"), sent_at__gte=start, sent_at__lt=end
            ).values_list("pk", "provider", "sent_at", "estimated_cents")
        )
        settled = {
            pk: (pieces, cents)
            for pk, pieces, cents in ProviderSettlement.objects.filter(
                provider_mailing__sent_at__gte=start, provider_mailing__sent_at__lt=end
            ).values_list("provider_mailing_id", "live_pieces", "actual_cents")
        }
        letters = list(
            BoardLetterEvent.objects.filter(
                kind=BoardLetterEventKind.MAILED_SERVICE, live=True, at__gte=start, at__lt=end
            ).values_list("at", "estimated_cents")
        )
        true_ups = {
            month: (cents, at)
            for month, cents, at in PostGridTrueUp.objects.filter(
                month__in=listed, reverses__isnull=True, reversed_by__isnull=True
            ).values_list("month", "bill_cents", "entered_at")
        }
        sandbox = PrintMailState.get().docupost_sandbox is True
    figures: dict[str, dict] = {name: {} for name in MAIL_NAMES}

    def add(provider: str, at, cents: int, kind: str) -> None:
        month = first_of(timezone.localtime(at).date())
        bill = true_ups.get(month) if provider == "postgrid" else None
        if bill and at <= bill[1]:
            return  # the month's bill covers it
        had = figures[provider].get(month)
        if had is None and bill:
            had = Figure(bill[0] * MICROS_PER_CENT, ESTIMATED)
        both = ESTIMATED if had and had.kind == ESTIMATED else kind
        note = "PostGrid's bill and what was mailed since" if bill else ""
        micros = cents * MICROS_PER_CENT + (had.micros if had else 0)
        figures[provider][month] = Figure(micros, both, note)

    for pk, provider, at, estimate in sent:
        if provider not in figures:
            continue
        if pk in settled:
            pieces, cents = settled[pk]
            if pieces:
                add(provider, at, cents, BILLED)
        elif provider != "docupost" or not sandbox:
            add(provider, at, estimate, ESTIMATED)
    for at, estimate in letters:
        add("postgrid", at, estimate or 0, ESTIMATED)
    for month, (cents, _at) in true_ups.items():
        figures["postgrid"].setdefault(
            month, Figure(cents * MICROS_PER_CENT, TYPED, "from PostGrid's bill")
        )
    out = []
    for provider, name in MAIL_NAMES.items():
        if not (figures[provider] or connected(provider)):
            continue
        row = Row(
            provider,
            name,
            "Prints and mails letters.",
            figures=figures[provider],
            in_books=MAIL_IN_BOOKS[provider],
        )
        if provider == "postgrid":
            row.what += (
                " An estimate until the month's bill is entered, because PostGrid has no way for "
                "the portal to read its bill."
            )
            row.link = "postgrid_bill"
        out.append(row)
    return out


def _smtp2go(listed, bills, connected) -> Row | None:
    if not connected("smtp2go"):
        return None
    return Row(
        "smtp2go",
        "SMTP2GO (email)",
        "Its connection gives how many emails were sent but no prices. Free up to 1,000 emails a "
        "month; on a paid plan, type its price in below.",
    )


READ_ROWS = (("amazon", _amazon), ("twilio", _twilio), ("cloudflare", _cloudflare))
OWN_ROWS = (_smtp2go, _gemini, _stripe, _stripe_account)
# Connected services that charge nothing on the plan the portal needs, or whose price only their
# own site shows (service key -> what to say).
QUIET = {
    "simplefin": "Bank feed (SimpleFIN): has a price but no way to read it. Add it as a price "
    "you type in.",
    "weather": "Weather (Pirate Weather): free plan, 10,000 reads a month.",
    "usps": "Letter tracking (USPS): free.",
    "livepatch": "Server security updates (Ubuntu Pro): free for personal use, up to 5 machines.",
    "offsite_backup": "Off-site backup copies: Cloudflare's free allowance covers them. If another "
    "company keeps yours, add its price.",
    "smtp": "Email through another mail server: if it has a price, add it.",
    "heartbeat": "Outside monitoring: free plan. If yours is paid, add its price.",
}


# The other Keys and connections entries: no cost of their own, or counted in another row. A guard
# test keeps every entry in a row, in QUIET or here.
NO_COST = {
    "ses": "the Amazon row",
    "sms": "the Twilio row",
    "twilio_verify": "the Twilio row",
    "smtp2go": "its own row",
    "stripe": "its own row",
    "postgrid": "its own row",
    "docupost": "its own row",
    "click2mail": "its own row",
    "ai": "the Gemini row",
    "ai_model": "the Gemini row",
    "cloudflare_billing": "the Cloudflare row",
    "file_store_r2": "the Cloudflare row",
    "offsite_readonly": "the same storage as offsite_backup",
    "bounce": "a mailbox, typed in if it has a price",
    "inbox": "a mailbox, typed in if it has a price",
    "vendor_key": "made here",
    "esign_seal": "made here",
    "push": "made here",
    "payments_live": "a switch",
    "test_box": "made here",
}


def _connected():
    from core import credentials

    def connected(key: str) -> bool:
        """Every secret of the service is saved (web asks, never reads)."""
        service = credentials.BY_KEY.get(key)
        if service is None:
            return False
        secrets = [f.name for f in service.fields if f.secret and f.required]
        return bool(secrets) and all(credentials.is_set(n) for n in secrets)

    return connected


# --- Prices typed in -------------------------------------------------------------------


def typed_prices() -> list:
    from core.models import ServicePrice

    return list(ServicePrice.objects.filter(removed_at__isnull=True))


def _typed_rows(listed, prices) -> list[Row]:
    out = []
    for price in prices:
        figures = {
            m: Figure(price.month_micros, TYPED)
            for m in listed
            if m >= price.first_month and (price.last_month is None or m <= price.last_month)
        }
        if figures:
            note = f"${price.amount_cents / 100:,.2f} a year, spread over 12 months"
            out.append(
                Row(
                    f"typed-{price.pk}",
                    price.name,
                    note if price.per == "year" else "",
                    figures=figures,
                )
            )
    return out


@transaction.atomic
def add_price(*, name: str, amount_cents: int, per: str, first_month, actor, request=None):
    from core.models import ServicePrice

    policy.require(actor, PERMISSION)
    name = " ".join((name or "").split())
    if not name or len(name) > 80:
        raise CostError("Give the service a name of up to 80 characters.")
    if per not in ServicePrice.Per.values:
        raise CostError("Choose whether the price is per month or per year.")
    if not 0 < amount_cents <= MAX_PRICE_CENTS:
        raise CostError("Enter a price above $0 and up to $100,000.")
    first_month = first_of(first_month)
    if first_month > add_months(first_of(timezone.localdate()), 12):
        raise CostError("Choose a first month within the next year.")
    price = ServicePrice.objects.create(
        name=name, amount_cents=amount_cents, per=per, first_month=first_month, created_by=actor
    )
    record_event(
        "core.service_price_added",
        actor=actor,
        request=request,
        target=price,
        metadata={"amount_cents": amount_cents, "per": per, "first_month": f"{first_month:%Y-%m}"},
    )
    return price


@transaction.atomic
def end_price(pk: int, *, mistake: bool, actor, request=None):
    """``mistake``: take the price off every month. Otherwise this is its last month."""
    from core.models import ServicePrice

    policy.require(actor, PERMISSION)
    price = ServicePrice.objects.select_for_update().filter(pk=pk, removed_at__isnull=True).first()
    if price is None:
        raise CostError("That price is no longer on the list.")
    now = first_of(timezone.localdate())
    if mistake:
        price.removed_at = timezone.now()
        price.save(update_fields=["removed_at"])
    else:
        if price.last_month is not None:
            raise CostError(f"{price.name} already stops after {price.last_month:%B %Y}.")
        if price.first_month > now:
            raise CostError(f"{price.name} hasn't started yet: remove it instead.")
        price.last_month = now
        price.save(update_fields=["last_month"])
    record_event(
        "core.service_price_ended",
        actor=actor,
        request=request,
        target=price,
        metadata={
            "mistake": mistake,
            "last_month": f"{price.last_month:%Y-%m}" if price.last_month else None,
        },
    )
    return price


# --- The page --------------------------------------------------------------------------


def rows(listed, prices=None) -> list[Row]:
    from core.models import ServiceBillRead

    connected = _connected()
    bills = _bills(listed)
    reads = {r.service: r for r in ServiceBillRead.objects.all()}
    out: list[Row] = []
    for key, build in READ_ROWS:
        row = build(listed, bills.get(key, {}), connected)
        if row:
            read = reads.get(key)
            row.read_at = read.ok_at if read else None
            out.append(row)
    for build in OWN_ROWS:
        row = build(listed, {}, connected)
        if row:
            out.append(row)
    out += _mail_rows(listed, connected)
    return out + _typed_rows(listed, typed_prices() if prices is None else prices)


def problems() -> list[dict]:
    """The bills the portal cannot read, with the one step that fixes each."""
    from core import service_bills
    from core.models import ServiceBillRead

    connected = _connected()
    reads = {r.service: r for r in ServiceBillRead.objects.exclude(code="")}
    out = []
    for key, services in service_bills.NEEDS.items():
        read = reads.get(key)
        if read and any(connected(s) for s in services):
            out.append(
                {
                    "key": key,
                    "name": service_bills.NAMES[key],
                    "words": service_bills.words(key, read.code),
                    "at": read.attempted_at,
                }
            )
    return out


def totals(listed_rows, month) -> dict:
    """{"all", "billed", "estimated", "typed"} in micros for ``month``."""
    out = {"all": 0, BILLED: 0, ESTIMATED: 0, TYPED: 0}
    for row in listed_rows:
        figure = row.figures.get(month)
        if figure:
            out["all"] += figure.micros
            out[figure.kind] += figure.micros
    return out


def page() -> dict:
    listed = months()
    prices = typed_prices()
    all_rows = rows(listed, prices)
    connected = _connected()
    now, last = listed[0], listed[1]
    this_total, last_total = totals(all_rows, now), totals(all_rows, last)

    def cell(row, month):
        figure = row.figures.get(month)
        if figure is None:
            return None
        return {
            "amount": dollars(figure.micros),
            "kind": figure.kind,
            "word": KIND_WORDS[figure.kind],
            "tone": KIND_TONES[figure.kind],
            "note": figure.note,
        }

    current = [
        {
            "row": r,
            "now": cell(r, now),
            "last": cell(r, last),
            "lines": [(n, dollars(m)) for n, m in r.lines if m],
        }
        for r in all_rows
        if r.figures.keys() & {now, last} or not r.key.startswith("typed-")
    ]
    history = [
        {"name": r.name, "key": r.key, "cells": [(m, cell(r, m)) for m in listed]}
        for r in all_rows
        if r.figures
    ]
    return {
        "months": listed,
        "this_month": now,
        "last_month": last,
        "current": current,
        "history": history,
        "history_totals": [(m, dollars(totals(all_rows, m)["all"])) for m in listed],
        "total": dollars(this_total["all"]),
        "total_last": dollars(last_total["all"]),
        "billed": dollars(this_total[BILLED]),
        "estimated": dollars(this_total[ESTIMATED]),
        "typed": dollars(this_total[TYPED]),
        "prices": prices,
        "quiet": [words for key, words in QUIET.items() if connected(key)],
        "problems": problems(),
        "can_connect_cloudflare": not connected("cloudflare_billing"),
    }


def card_word() -> tuple[str, str]:
    """The System administration card: this month's total, or what needs doing."""
    n = len(problems())
    if n:
        return f"{n} bill{'s' if n != 1 else ''} can't be read", "warning"
    listed = months(1)
    return f"{dollars(totals(rows(listed), listed[0])['all'])} this month", "neutral"
