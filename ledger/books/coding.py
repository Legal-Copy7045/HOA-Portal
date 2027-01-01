"""Coding bank lines (D69): money that does not pass through an owner account
or an invoice enters the books by coding its bank line to a category.

- A person codes a line (``code_line``), or a board rule codes it by itself
  (``apply_rules``, run after every import or sync and before each close
  check). The GL entry records which: the rule's id, or the person.
- Owner payments in deposits, Stripe payouts, vendor payments, returned
  payments and owner checks keep using the bank feed's matching; the
  automatic close confirms a match by itself only when exactly one item fits
  a line and that item fits no other line (``auto_match``).
- Anything neither matched nor coded is an exception on the Close page.
- Repeated codings by hand of the same words suggest a rule
  (``rule_suggestions``).

Audit metadata carries ids, counts and kinds only, never a bank description.
"""

from __future__ import annotations

import datetime
import re
from collections import Counter

from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from community.rules import rule
from core.policy import SYSTEM, require
from core.scoping import system_access
from ledger.books import funds, periods
from ledger.books.funds import BooksError
from ledger.books.models import CategoryKind, CodingRule, GLCategory, GLEntry, LineSign


def _user(actor):
    return None if actor is SYSTEM else actor


# --- Which lines are handled -----------------------------------------------------------------


def coded_entries():
    """GL entries that stand (not reversed, not reversals)."""
    return GLEntry.objects.filter(reverses__isnull=True, reversed_by__isnull=True)


def coded_line_ids() -> set[int]:
    return set(coded_entries().values_list("transaction_id", flat=True))


def matched_line_ids() -> set[int]:
    from ledger.bankfeeds.matching import active_matches

    return set(active_matches().values_list("transaction_id", flat=True))


def reconciled_check_lines() -> dict[tuple[str, int], int]:
    """The line that cleared each check of the books which is ticked on a finished statement,
    by the cash book's kind and id: the check has its money, and nothing is left to match it
    to (#751). A check from before the books began isn't in them: its line needs a category."""
    from ledger.models import DisbursementCheckEvent, ReconciledItem
    from operations.models import VendorCheckEvent

    ticked = ReconciledItem.objects.order_by().values("object_id")
    start = funds.books_start() or datetime.date.min
    with system_access("bank lines that cleared a check"):
        owners = DisbursementCheckEvent.objects.filter(
            bank_transaction__isnull=False,
            check_record__issued_on__gt=start,
            check_record_id__in=ticked.filter(kind="check"),
        ).values_list("check_record_id", "bank_transaction_id")
        vendors = VendorCheckEvent.objects.filter(
            bank_transaction__isnull=False,
            check_record__payment__paid_on__gt=start,
            check_record__payment_id__in=ticked.filter(kind="payment"),
        ).values_list("check_record__payment_id", "bank_transaction_id")
        return {("check", pk): line for pk, line in owners} | {
            ("payment", pk): line for pk, line in vendors
        }


def handled_line_ids() -> set[int]:
    """Matched, coded, linked to an investment entry (0.54.0), or the line of a check that
    a statement already has."""
    from ledger.investments import linked_line_ids

    checks = set(reconciled_check_lines().values())
    return coded_line_ids() | matched_line_ids() | linked_line_ids() | checks


def books_connection_ids() -> set[int]:
    from ledger.books.models import BankAccountSetup

    return set(BankAccountSetup.objects.values_list("connection_id", flat=True))


def unhandled_lines(*, through=None, since=None, connection_ids=None):
    """Lines on the association's accounts in the books neither matched nor
    coded (from the books' start)."""
    from ledger.models import BankTransaction

    ids = books_connection_ids() if connection_ids is None else set(connection_ids)
    qs = BankTransaction.objects.filter(connection_id__in=list(ids), void__isnull=True).exclude(
        pk__in=list(handled_line_ids())
    )
    start = funds.books_start()
    if start is not None:
        qs = qs.filter(posted_on__gt=start)
    if through is not None:
        qs = qs.filter(posted_on__lte=through)
    if since is not None:
        qs = qs.filter(posted_on__gte=since)
    return list(qs.select_related("connection").order_by("posted_on", "id"))


# --- Coding one line --------------------------------------------------------------------------


# Finance review F10 (2026-12-16): a vendor refund reduces the expense it
# refunds (income would inflate both sides and count as non-exempt income on
# Form 1120-H); the catch-all adjustment needs a note.
REFUND_CATEGORY = "refunds_received"
ADJUSTMENT_CATEGORY = "adjustments"


def refund_accounts() -> list[str]:
    """The expense accounts a refund can go back to (the chart's active
    expense accounts, as an adjusting entry offers them)."""
    from ledger.books import adjustments

    return [c.account for c in adjustments.account_choices() if c.kind == "expense"]


def _refund_account(account: str) -> str:
    account = " ".join((account or "").split())
    if not account:
        raise BooksError(
            "Choose the expense this refund is for: it goes back to that expense, not to income."
        )
    if account not in refund_accounts():
        raise BooksError("Choose the expense from the list.")
    return account


def _correction_reference(day) -> str:
    return f"Correction for {day:%B %Y} (bank line of {day:%Y-%m-%d})"


def code_line(
    line,
    category: GLCategory,
    *,
    actor,
    rule_obj: CodingRule | None = None,
    memo="",
    request=None,
    automatic: str = "",
    fund: str = "",
    reserved_ok: bool = False,
    refund_of: str = "",
) -> GLEntry:
    """Code ``line`` to ``category``: a GL entry dated like the line, or
    today with a reference when the line's month is closed. ``automatic``:
    why SYSTEM codes it without a rule (a year-end sweep's expected transfer
    line, 0.48.0). A vendor refund names the expense it refunds
    (``refund_of``, finance review F10): it is credited back to that expense,
    never booked as income. An adjustment needs a note saying what it is."""
    if actor is SYSTEM:
        if rule_obj is None and not automatic:
            raise BooksError("Automatic coding needs a rule.")
    else:
        require(actor, "books.code")
    if not category.active:
        raise BooksError("That category is switched off.")
    if category.key in funds.RESERVED_CATEGORIES and not reserved_ok:
        raise BooksError("Record a loan between funds on its own page (Loans between funds).")
    if fund and fund not in funds.FUNDS:
        raise BooksError("Choose the fund.")
    setup = funds.setup_for(line.connection_id)
    if setup is None:
        raise BooksError(
            "Put this bank account in the books first (Bank accounts and funds): choose its fund."
        )
    start = funds.books_start()
    if start is None or line.posted_on <= start:
        raise BooksError("This line is from before the books' start date.")
    category_account = category.account
    if category.key == REFUND_CATEGORY:
        category_account = _refund_account(refund_of)
    elif (
        category.key == ADJUSTMENT_CATEGORY
        and rule_obj is None
        and not automatic
        and len((memo or "").strip()) < 3
    ):
        raise BooksError(
            "Say what the adjustment is for in the note: it is kept with the line "
            "(or record an adjusting entry instead)."
        )
    with transaction.atomic():
        from ledger.models import AccountingSetup

        # One lock for matching, coding and closing.
        AccountingSetup.objects.select_for_update().get(pk=AccountingSetup.get().pk)
        from ledger import check_numbers
        from ledger.bankfeeds import matching
        from ledger.bankfeeds import services as bank_services

        if bank_services.is_voided(line.pk):
            raise BooksError(bank_services.VOIDED_LINE)  # BUG-004: voided lines count nowhere
        if line.pk in handled_line_ids():
            raise BooksError("This bank line is already matched or coded.")
        if check_numbers.bank_line_used(line) and any(
            row["candidates"] for row in matching.suggestions([line])
        ):
            # The check has its money (#751); one written before the books begin has not.
            raise BooksError(matching.CLEARED_LINE)
        posted_on = periods.open_date(line.posted_on)
        reference = "" if posted_on == line.posted_on else _correction_reference(line.posted_on)
        entry = GLEntry.objects.create(
            transaction=line,
            posted_on=posted_on,
            category=category,
            fund=fund or category.fund or setup.fund,
            cash_fund=setup.fund,
            cash_account=setup.gl_account,
            category_account=category_account,
            amount_cents=line.amount_cents,
            memo=(memo or "").strip()[:200],
            reference=reference,
            rule=rule_obj,
            coded_by=_user(actor),
        )
        record_event(
            "books.line_coded",
            actor=_user(actor),
            request=request,
            target=entry,
            metadata={
                "line_id": line.pk,
                "category_id": category.pk,
                "rule_id": rule_obj.pk if rule_obj else None,
                "correction": bool(reference),
            },
        )
    return entry


def uncode(entry: GLEntry, *, reason: str, actor, request=None) -> GLEntry:
    """Undo a coding: a reversing GL entry, in the open month."""
    require(actor, "books.code")
    reason = (reason or "").strip()
    if len(reason) < 3:
        raise BooksError("Say why the coding is undone.")
    with transaction.atomic():
        from ledger.models import AccountingSetup

        AccountingSetup.objects.select_for_update().get(pk=AccountingSetup.get().pk)
        entry = GLEntry.objects.get(pk=entry.pk)
        if entry.reverses_id or GLEntry.objects.filter(reverses=entry).exists():
            raise BooksError("This coding is already undone.")
        posted_on = periods.open_date(entry.posted_on)
        reversal = GLEntry.objects.create(
            transaction_id=entry.transaction_id,
            posted_on=posted_on,
            category_id=entry.category_id,
            fund=entry.fund,
            cash_fund=entry.cash_fund,
            cash_account=entry.cash_account,
            category_account=entry.category_account,
            amount_cents=-entry.amount_cents,
            memo=f"Undone: {reason}"[:200],
            reference=(
                "" if posted_on == entry.posted_on else _correction_reference(entry.posted_on)
            ),
            coded_by=_user(actor),
            reverses=entry,
        )
        record_event(
            "books.line_uncoded",
            actor=_user(actor),
            request=request,
            target=reversal,
            metadata={"line_id": entry.transaction_id, "entry_id": entry.pk},
        )
    return reversal


# --- Rules ------------------------------------------------------------------------------------


def _text(value: str) -> str:
    return " ".join((value or "").upper().split())


def rule_matches(r: CodingRule, line) -> bool:
    if not r.active or not r.category.active:
        return False
    if r.connection_id and r.connection_id != line.connection_id:
        return False
    if r.sign == LineSign.IN and line.amount_cents <= 0:
        return False
    if r.sign == LineSign.OUT and line.amount_cents >= 0:
        return False
    size = abs(line.amount_cents)
    if r.min_cents is not None and size < r.min_cents:
        return False
    if r.max_cents is not None and size > r.max_cents:
        return False
    return _text(r.contains) in _text(line.description)


def active_rules():
    return list(CodingRule.objects.filter(active=True).select_related("category"))


def first_rule_for(line, rules=None) -> CodingRule | None:
    for r in rules if rules is not None else active_rules():
        if rule_matches(r, line):
            return r
    return None


def _vendor_bill_open(lines) -> set[int]:
    """Money out that names a vendor with a bill nobody has decided or paid yet: a
    draft, one waiting for approval, an approved one of any amount, or an upload not
    entered yet. The line may pay it, so a person books it: a rule would put the
    cost in the books now, and the bill again when it is approved."""
    from ledger.bankfeeds import settle
    from operations import bills
    from operations.models import Invoice

    lines = [x for x in lines if x.amount_cents < 0]
    if not lines:
        return set()
    waiting = Invoice.objects.filter(state__in=("draft", "pending_approval"))
    vendors = set(waiting.values_list("vendor_id", flat=True))
    vendors |= {b.invoice.vendor_id for b in settle.open_bills()}
    uploads = [bills.bill_of(r).vendor_name for r in bills.open_bills()]
    known = settle._Names()
    names = [n for pk in vendors for n in known.names.get(pk, [])] + [n for n in uploads if n]
    out = set()
    for line in lines:
        words = settle._words(line.description)
        if (
            any(settle._score(words, n) for n in names)
            or known.learned.get(settle._signature(line), set()) & vendors
        ):
            out.add(line.pk)
    return out


def _named_item_waits(lines) -> set[int]:
    """Lines that carry the number of a recorded check or the reference of a recorded
    deposit, or that are a payout the portal expects (its amount and days): the match
    takes them, so a rule never codes them (D-RULE-NOT-A-MATCH; full review 2026-12-28,
    B8: a "CHECK" rule booked every recorded check's bank line as a second cost)."""
    from ledger.bankfeeds import matching

    out = set()
    for row in matching.suggestions(lines, limit=None) if lines else []:
        line = row["line"]
        for c in row["candidates"]:
            if c.kind == "payout" or (
                matching.named_by_reference(c) and matching.carries_reference(line, c)
            ):
                out.add(line.pk)
                break
    return out


def names_somebody(text: str) -> bool:
    """Whether a rule's words say who was paid or who paid (a name), not only how
    (CHECK, DEPOSIT, ACH DEBIT): only such words are offered as a rule."""
    from ledger.books.learned_rules import _names_somebody

    return _names_somebody(text)


def bare_rules() -> list[CodingRule]:
    """The rules in force whose words only say how money moved (CHECK, DEPOSIT, ACH
    DEBIT and the like) and that book it as income or a cost: such a rule takes
    every check or deposit, whoever it is for. Shown at the top of Bank categories
    and rules with one button to end it."""
    from ledger.bankfeeds.settle import _BANK_WORDS, _words

    out = []
    for r in active_rules():
        words = [w for w in _words(r.contains) if not w.isdigit()]
        if (
            words
            and r.category.kind != CategoryKind.TRANSFER
            and all({w, w.removesuffix("s")} & _BANK_WORDS for w in words)
        ):
            out.append(r)
    return out


def _recorded_already(lines) -> set[int]:
    """Money out that names someone the portal already recorded paying, for the amount of
    those payments or of several together (one transfer for three bills), and money out of
    an approved expense claim's amount that names its claimant. A rule would put the cost in
    the books a second time (D-RULE-ONCE): the match takes the line, or a person books it."""
    from ledger.bankfeeds import matching

    lines = [x for x in lines if x.amount_cents < 0]
    if not lines:
        return set()
    owed, payments = _paid_people()
    before = datetime.timedelta(days=matching.PAYMENT_DAYS_BEFORE)
    after = datetime.timedelta(days=matching.PAYMENT_DAYS_AFTER)
    out = set()
    for line in lines:
        words, cents = set(_WORD.findall(_text(line.description))), -line.amount_cents
        for name in owed.keys() | payments.keys():
            if not _names_payee(name, words):
                continue
            near = [
                amount
                for day, amount in payments.get(name, [])
                if line.posted_on - before <= day <= line.posted_on + after
            ]
            if _adds_up(cents, [*owed.get(name, []), *near]):
                out.add(line.pk)
                break
    return out


_WORD = re.compile(r"[A-Z0-9]+")


def _names_payee(name: str, words: set[str]) -> bool:
    from operations.service_topups import _named

    return _named(name, words)


def _paid_people() -> tuple[dict[str, list[int]], dict[str, list[tuple[datetime.date, int]]]]:
    """(name -> what approved expense claims still owe, name -> the payments recorded that no
    bank line is matched to, as (day, cents)): vendors, and the claimants of expense claims."""
    from ledger.bankfeeds import matching
    from operations import reimbursements
    from operations.models import InvoicePayment, ReimbursementClaim, ReimbursementInvoice

    items = [c for c in matching._open_items(timezone.localdate()) if c.kind == "payment"]
    ids = [pk for c in items for pk in (c.object_id, *c.others)]
    found = InvoicePayment.objects.filter(pk__in=ids).select_related("invoice__vendor")
    owed: dict[str, list[int]] = {}
    payments: dict[str, list[tuple[datetime.date, int]]] = {}
    with system_access("bank rules: who was paid"):
        found = list(found)
        claimant = {
            link.invoice_id: link.claim.claimant.display_name
            for link in ReimbursementInvoice.objects.filter(
                invoice_id__in=[p.invoice_id for p in found]
            ).select_related("claim__claimant")
        }
        for p in found:
            name = claimant.get(p.invoice_id) or p.invoice.vendor.name
            payments.setdefault(name, []).append((p.paid_on, p.amount_cents))
        approved = ReimbursementClaim.objects.filter(
            pk__in=ReimbursementInvoice.objects.values("claim_id")
        ).select_related("claimant")
        states = reimbursements.states(approved)
        for claim in approved:
            left = claim.amount_cents - states[claim.pk]["paid_cents"]
            if states[claim.pk]["status"] == "approved" and left > 0:
                owed.setdefault(claim.claimant.display_name, []).append(left)
    return owed, payments


def _adds_up(cents: int, amounts: list[int]) -> bool:
    """Whether one or more of ``amounts`` make ``cents`` exactly. With too many to try, yes:
    a person books that line."""
    sums = {0}
    for amount in amounts:
        sums |= {s + amount for s in sums if s + amount <= cents}
        if cents in sums or len(sums) > _MOST_SUMS:
            return True
    return False


_MOST_SUMS = 20_000  # about 14 different amounts; a day's lines never fill the worker's memory


def apply_rules(lines=None) -> int:
    """Code every unhandled line a rule matches (as SYSTEM, by that rule).
    Left alone: a prepaid service's top-ups, which have their own limits
    (D-SERVICE-TOPUPS), and a line that names a vendor with an open bill, which
    would be booked twice (``_vendor_bill_open``), or money the portal recorded
    already (``_recorded_already``), or a line carrying a recorded check's number or
    a deposit's reference (``_named_item_waits``). Lines that pay an approved bill
    are recorded as its payment first (D-BILL-SETTLE)."""
    from comms import mail_prices
    from ledger.bankfeeds import settle
    from operations import service_topups, use_charges

    service_topups.book_waiting()
    use_charges.settle_waiting()
    mail_prices.learn()  # what PostGrid charged for its letters (D-MAIL-PRICES)
    settle.settle_waiting()
    rules = active_rules()
    if not rules:
        return 0
    done = 0
    lines = unhandled_lines() if lines is None else lines
    held = settle.elsewhere(lines) | settle.held_for_person() | _vendor_bill_open(lines)
    found = [(x, first_rule_for(x, rules)) for x in lines if x.pk not in held]
    found = [(x, r) for x, r in found if r is not None]
    held = _recorded_already([x for x, _r in found])
    held |= _named_item_waits([x for x, _r in found])
    for line, r in found:
        if line.pk in held or service_topups.invoiced(line):
            continue
        try:
            code_line(line, r.category, actor=SYSTEM, rule_obj=r)
        except BooksError:
            continue
        done += 1
    if done:
        record_event("books.rules_applied", actor=None, metadata={"count": done})
    return done


def save_rule(
    *,
    name: str,
    contains: str,
    category: GLCategory,
    sign: str = LineSign.ANY,
    connection=None,
    min_cents: int | None = None,
    max_cents: int | None = None,
    priority: int = 100,
    apply_now: bool = True,
    actor,
    request=None,
) -> CodingRule:
    """A new coding rule (board only: it decides how money is booked)."""
    require(actor, "books.rules")
    contains = " ".join((contains or "").split())[:80]
    if len(contains) < 3:
        raise BooksError("Give at least three characters the bank's description contains.")
    if sign not in LineSign.values:
        raise BooksError("Choose money in, money out, or either.")
    if not category.active:
        raise BooksError("That category is switched off.")
    if category.key in funds.RESERVED_CATEGORIES:
        raise BooksError("Loans between funds are recorded on their own page, never by a rule.")
    if category.key == REFUND_CATEGORY:
        raise BooksError(
            "A refund names the expense it refunds each time, so it is never coded by a rule."
        )
    if min_cents is not None and max_cents is not None and min_cents > max_cents:
        raise BooksError("The smallest amount is above the largest.")
    if category.kind == CategoryKind.TRANSFER and sign == LineSign.ANY:
        raise BooksError("A transfer rule must say money in or money out.")
    with transaction.atomic():
        r = CodingRule.objects.create(
            name=(" ".join((name or "").split()) or contains)[:80],
            contains=contains,
            sign=sign,
            connection=connection,
            min_cents=min_cents,
            max_cents=max_cents,
            category=category,
            priority=max(0, min(int(priority or 100), 999)),
            created_by=_user(actor),
        )
        record_event(
            "books.rule_saved",
            actor=_user(actor),
            request=request,
            target=r,
            metadata={"rule_id": r.pk, "category_id": category.pk, "sign": sign},
        )
    if apply_now:
        apply_rules()
    return r


def end_rule(r: CodingRule, *, actor, request=None) -> CodingRule:
    require(actor, "books.rules")
    if not r.active:
        raise BooksError("This rule has already ended.")
    with transaction.atomic():
        r.active = False
        r.ended_by = _user(actor)
        r.ended_at = timezone.now()
        r.save()
        record_event(
            "books.rule_ended",
            actor=_user(actor),
            request=request,
            target=r,
            metadata={"rule_id": r.pk},
        )
    return r


_WORDS = re.compile(r"[A-Z][A-Z&']{2,}")


def rule_text(description: str) -> str:
    """The words of a bank description a rule would match on: letters only
    (numbers, masked digits and dates dropped), the first three words."""
    words = _WORDS.findall(_text(description))
    return " ".join(words[:3])


def rule_suggestions() -> list[dict]:
    """Words a person has coded to the same category, the same way (in or
    out), at least ``books.rule_suggest_after`` times, with no rule yet. Only
    words that name somebody: never the way of paying alone."""
    least = int(rule("books.rule_suggest_after") or 3)
    rules = active_rules()
    counts: Counter = Counter()
    by_hand = coded_entries().filter(rule__isnull=True, service_topup__isnull=True)
    for entry in by_hand.select_related("transaction"):
        text = rule_text(entry.transaction.description)
        if not text or not names_somebody(text):
            continue  # CHECK, DEPOSIT, ACH DEBIT: how it was paid, not who (B8)
        sign = LineSign.IN if entry.amount_cents > 0 else LineSign.OUT
        if first_rule_for(entry.transaction, rules) is not None:
            continue
        counts[(text, sign, entry.category_id)] += 1
    names = dict(GLCategory.objects.values_list("pk", "name"))
    return [
        {
            "contains": text,
            "sign": sign,
            "category_id": cat,
            "category": names.get(cat, ""),
            "count": n,
        }
        for (text, sign, cat), n in counts.most_common()
        if n >= least
    ]


def mark_coded_before(lines) -> None:
    """Set ``coded_before`` on each waiting line: the category people coded the same words
    to before, the same way (in or out), or "" when they used more than one or the words
    name nobody, or the category is no longer offered. Shown beside the choice and
    never chosen for the person (WP-001)."""
    wanted = {}
    for line in lines:
        line.coded_before = ""
        text = rule_text(line.description)
        if text and names_somebody(text):
            wanted.setdefault((text, line.amount_cents > 0), []).append(line)
    if not wanted:
        return
    offered = {c.pk for c in funds.codable_categories()}
    used: dict[tuple[str, bool], dict[int, str]] = {}
    for entry in coded_entries().select_related("transaction", "category"):
        key = (rule_text(entry.transaction.description), entry.amount_cents > 0)
        if key in wanted:
            used.setdefault(key, {})[entry.category_id] = entry.category.name
    for key, names in used.items():
        if len(names) == 1 and offered & names.keys():
            for line in wanted[key]:
                line.coded_before = next(iter(names.values()))


# --- Automatic matching of unambiguous lines ---------------------------------------------------


def auto_match() -> int:
    """Confirm matches the bank feed suggests where exactly one item fits a
    line and that item fits no other line (as SYSTEM), deciding on every
    candidate (BUG-002). A vendor payment is taken only on the account it is
    paid from and a vendor check only by its number (BUG-001); a line naming
    one item by its reference takes it, and an item matched on the amount
    alone only when nothing else fits the line. Off with
    ``books.auto_match``."""
    if not rule("books.auto_match"):
        return 0
    from ledger.bankfeeds import matching, settle
    from ledger.bankfeeds.base import BankFeedError

    # Not a line that names a vendor with an open bill: another vendor's payment of
    # the same amount isn't it (D-BILL-SETTLE).
    held = settle.held_for_person()
    lines = [x for x in unhandled_lines() if x.pk not in held]
    # Nor one a service's top-up rule deals with (#725).
    held = settle.elsewhere(lines)
    lines = [x for x in lines if x.pk not in held]
    if not lines:
        return 0
    # Every candidate, not the page's top three (BUG-002): a vendor payment
    # only on the account it is paid from, a vendor check only for lines
    # carrying its number (never the amount alone: a transfer of the same
    # amount is not the payment, BUG-001).
    paying = matching.paying_connection_ids()
    found = []
    for row in matching.suggestions(lines, limit=None):
        line = row["line"]
        allowed = [c for c in row["candidates"] if matching.automatic_fit(line, c, paying)]
        found.append({"line": line, "full": row["candidates"], "candidates": allowed})
    fits: Counter = Counter()
    for row in found:
        for c in row["candidates"]:
            fits[(c.kind, c.object_id)] += 1
    # A line naming a vendor whose bill nobody approved or paid yet: on the amount alone
    # it takes only a payment to that vendor, never another's (#741).
    owed = _vendor_bill_open([row["line"] for row in found if row["candidates"]])
    theirs = settle.pays_named_vendor(found) if owed else None
    done = 0
    for row in found:
        named = [c for c in row["candidates"] if matching.named_by_reference(c)]
        if len(named) == 1:
            # The line names it (its check number or deposit reference).
            pick = named[0]
        elif not named and len(row["full"]) == 1 and row["candidates"]:
            # On the amount alone only when nothing else of that amount fits
            # the line at all (a check without its number on it may be it).
            pick = row["candidates"][0]
        else:
            continue
        if fits[(pick.kind, pick.object_id)] != 1:
            continue
        if not named and row["line"].pk in owed and not theirs(row["line"], pick):
            continue
        try:
            matching.confirm(row["line"], kind=pick.kind, object_id=pick.object_id, actor=SYSTEM)
        except BankFeedError:
            continue
        done += 1
    return done
