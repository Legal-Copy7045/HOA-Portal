"""Finance words in plain English (owner, 2026-12-02; D-TERMS).

The one registry of the finance words the portal explains on hover, focus or
tap: ``{% explain "payables" %}`` (``core/templatetags/portal.py``) draws the
word with a dotted underline and a popover holding the plain definition (and,
optionally, a "Here:" line about the page). Each person turns explanations on
or off with "Explain finance words" at the bottom of a finance page or on My
profile (``User.explain_finance_terms``, on by default).

Rules for an entry (``ledger/tests/test_finance_words.py``):

- a short definition (at most 30 words) in everyday words, with no other word
  of this registry inside it (a definition never needs a second definition);
- the monthly charge is never "dues": write ``{term}`` / ``{terms}`` and the
  board's word is filled in (D42, ``community.terms``);
- the wording agrees with ``docs/glossary.md``.

Templates explain a word where it first appears on the page; a template may
leave one unexplained with a ``{# no-explain <key>: <reason> #}`` comment
(``ledger/tests/test_finance_words.py`` lists the finance templates).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Word:
    key: str
    term: str  # the bold heading of the popover
    definition: str  # plain English; {term}/{terms} for the monthly charge
    synonyms: tuple[str, ...] = field(default=())

    @property
    def forms(self) -> tuple[str, ...]:
        """Every spelling of the word that counts as the word in a page's text."""
        return (self.term, *self.synonyms)


WORDS: tuple[Word, ...] = (
    Word(
        "reconciled",
        "Reconciled",
        "We checked every payment in our records against the bank statement, and the two agree.",
        ("reconcile", "reconciles", "reconciliation", "reconciliations", "reconciling"),
    ),
    Word(
        "receivables",
        "Receivables",
        "Money owed to the association that has not been paid yet, mostly the monthly {terms}.",
        ("receivable", "accounts receivable"),
    ),
    Word(
        "payables",
        "Payables",
        "Bills from vendors that the association has received but not paid yet.",
        ("accounts payable",),
    ),
    Word(
        "operating_fund",
        "Operating fund",
        "The everyday money: mowing, snow, insurance, the manager. It is spent within the year.",
    ),
    Word(
        "reserve_fund",
        "Reserve fund",
        "Savings for big, rare repairs like repaving the roads. It is kept apart and only "
        "spent on those.",
    ),
    Word(
        "fund",
        "Fund",
        "A separate pot of the association's money, kept for one purpose with its own "
        "balance. We have two: everyday money and savings for big repairs.",
        ("funds",),
    ),
    Word(
        "accrual",
        "Accrual basis",
        "We count a bill when we get it and the monthly {term} when it is due, not when the "
        "money actually moves.",
        ("accrual",),
    ),
    Word(
        "modified_cash",
        "Modified cash basis",
        "Another way of counting: owners' charges when they are charged, bills only when we "
        "pay them. Shown as an extra view only.",
        ("modified cash",),
    ),
    Word(
        "prepaid",
        "Prepaid",
        "Money paid before it is due. It is set aside and used up when the charge falls due.",
        ("prepayment", "prepayments", "paid in advance"),
    ),
    Word(
        "journal_entry",
        "Journal entry",
        "A record that moves an amount from one account in the books to another, with a "
        "reason. A mistake is put right by a new one, never by editing.",
        ("journal entries",),
    ),
    Word(
        "adjusting_entry",
        "Adjusting entry",
        "An entry the treasurer adds by hand to correct or tidy the books, for example at the "
        "end of the year. Older records are never changed.",
        ("adjusting entries", "adjusting journal entry", "adjusting journal entries"),
    ),
    Word(
        "general_ledger",
        "General ledger",
        "Every amount recorded in the books, listed by account and date, with each account's "
        "running balance.",
    ),
    Word(
        "trial_balance",
        "Trial balance",
        "Every account's balance in one list, proving that both sides of the books add up to "
        "the same total.",
    ),
    Word(
        "aging",
        "Aging",
        "Unpaid amounts sorted by how long they have been waiting: current, 1 to 30, 31 to 60, "
        "61 to 90 and over 90 days.",
        ("aged", "ageing"),
    ),
    Word(
        "disbursement",
        "Disbursement",
        "Money the association pays back to owners, such as a refund or a share of a surplus, "
        "approved by board members.",
        ("disbursements",),
    ),
    Word(
        "close",
        "Month and year close",
        "Making a month's or a year's books final once everything is matched. After that "
        "nothing can be added to it or changed in it.",
        ("month close", "year close", "year-end close", "closed month", "closed months"),
    ),
    Word(
        "fiscal_year",
        "Fiscal year",
        "The association's twelve-month accounting year. It may start in a month other than "
        "January.",
        ("fiscal years",),
    ),
    Word(
        "budget_variance",
        "Variance",
        "The difference between what we planned to spend or receive and what actually happened.",
        ("variances", "budget variance"),
    ),
    Word(
        "special_assessment",
        "Special assessment",
        "A one-off charge to every home for a set purpose, such as a big project, on top of "
        "the monthly {term}.",
        ("special assessments",),
    ),
    Word(
        "write_off",
        "Write-off",
        "An owner charge the board decided cannot be collected. It stays on the record, "
        "marked as not expected to be paid.",
        ("write-offs", "written off", "write off"),
    ),
    Word(
        "credit_balance",
        "Credit balance",
        "More was paid on an account than it owes. The extra pays the next charges or can be "
        "paid back.",
        ("in credit",),
    ),
    Word(
        "deposit_in_transit",
        "Deposit in transit",
        "Money we deposited that the bank had not yet shown by the statement date. It appears "
        "on the next statement.",
        ("deposits in transit",),
    ),
    Word(
        "outstanding_check",
        "Outstanding check",
        "A check we wrote that the bank had not yet paid out by the statement date.",
        ("outstanding checks",),
    ),
    Word(
        "form_1099",
        "1099",
        "The tax form that reports how much we paid a vendor or contractor in a year. It goes "
        "to them and to the IRS.",
        ("1099s", "1099-NEC"),
    ),
)

REGISTRY: dict[str, Word] = {w.key: w for w in WORDS}


def get(key: str) -> Word | None:
    return REGISTRY.get(key)


def definition(word: Word) -> str:
    """The definition with the board's word for the monthly charge (D42)."""
    from community.terms import term_text

    return term_text(word.definition)


def _pattern(form: str) -> re.Pattern[str]:
    return re.compile(r"(?<![\w-])" + re.escape(form) + r"(?![\w-])", re.IGNORECASE)


def find_forms(text: str, word: Word) -> list[tuple[int, str]]:
    """(position, form) of every whole-word use of ``word`` in ``text``,
    a longer word containing it (``Reserve fund`` inside ``fund``'s search) not
    counted: other entries' longer forms are blanked out first."""
    masked = text
    longer = sorted(
        (
            f
            for other in WORDS
            if other is not word
            for f in other.forms
            if any(_pattern(mine).search(f) for mine in word.forms)
        ),
        key=len,
        reverse=True,
    )
    for f in longer:
        masked = _pattern(f).sub(lambda m: " " * len(m.group(0)), masked)
    found: list[tuple[int, str]] = []
    for form in word.forms:
        for m in _pattern(form).finditer(masked):
            found.append((m.start(), m.group(0)))
    return sorted(found)
