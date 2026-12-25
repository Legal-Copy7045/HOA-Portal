"""The chart of accounts (0.54.0, owner-approved): one list of accounts, each
with a number, a name, a type, a fund where it matters and an optional
parent, edited on one page (Accounting → Chart of accounts).

Before 0.54.0 account numbers lived in several places: the accounts owners'
charges post to (``AccountingSetup``), the books' categories
(``GLCategory.account``), the expense lines invoices and budgets use
(``operations.ExpenseCategory``), the bank accounts (``BankAccountSetup``),
the books' own accounts (``ledger.books.funds``) and the historic mapping
(``HistoricCategoryMap``). They still hold the account as text, so nothing
that reads them changes; this module is the one source of truth over them:

* ``sync()`` adds every account those places name to the chart (a number
  another account already has is never taken twice: the newcomer is kept
  without a number and listed under "Needs a number" until the board gives it
  one).
* ``update()`` renames or renumbers an account: the row is its identity, so
  every place holding its label is rewritten in the same transaction, and
  every record written before (coded bank lines, accruals, historic mappings)
  finds it through its past labels (``renames()``, applied to the journal by
  ``ledger.accounting.journal_lines``).
* ``retire()`` hides an account from new choices; nothing is ever deleted.
* ``claim()`` is how the other write paths (books categories, expense lines,
  accounting setup, bank accounts) name an account: it returns the existing
  one or adds it, and refuses a number already used by another name, so no
  code path can create a duplicate number (also a database constraint).
* ``choices(kind=None, fund=None)`` returns the active accounts, for any form
  that picks an account (the journal-entry form among them).

Audit events carry the account's id, number and name (no personal data).
"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from audit.services import record_event
from core import locks
from core.policy import SYSTEM, require
from ledger import chart_audit  # noqa: F401  (registers the audit actions)
from ledger.books import funds
from ledger.books.models import CategoryKind, Fund
from ledger.models_chart import AccountKind, ChartAccount

KINDS = dict(AccountKind.choices)
KIND_ORDER = [
    AccountKind.ASSET,
    AccountKind.LIABILITY,
    AccountKind.EQUITY,
    AccountKind.INCOME,
    AccountKind.EXPENSE,
]
FUND_LABELS = dict(Fund.choices)
# The books' own accounts: the statements and the close read them by their
# exact label, so their number and name are fixed (a parent may be set).
FIXED = (
    (funds.OPENING_EQUITY, AccountKind.EQUITY, ""),
    (funds.TRANSFER_ACCOUNT, AccountKind.EQUITY, ""),
    (funds.INTERFUND_ACCOUNT, AccountKind.EQUITY, ""),
    (funds.PAYABLE_ACCOUNT, AccountKind.LIABILITY, ""),
    (funds.DUE_TO_MEMBERS_ACCOUNT, AccountKind.LIABILITY, ""),
    (funds.PREPAID_ACCOUNT, AccountKind.ASSET, ""),
    # The budget's reserve contribution held in operating until the money
    # moves (D-RESERVE-DUE): operating owes it, the reserve is owed it. Part
    # of the standard chart (owner 2026-12-16), never an expense.
    (funds.DUE_TO_RESERVE_ACCOUNT, AccountKind.LIABILITY, Fund.OPERATING),
    (funds.DUE_FROM_OPERATING_ACCOUNT, AccountKind.ASSET, Fund.RESERVE),
    # What the reserve owes operating (finance review F1/F16).
    (funds.DUE_TO_OPERATING_ACCOUNT, AccountKind.LIABILITY, Fund.RESERVE),
    (funds.DUE_FROM_RESERVE_ACCOUNT, AccountKind.ASSET, Fund.OPERATING),
)
# The expense line that carried the budget's reserve contribution before
# 0.121 (switched off by migration ledger 0078); its account is 3900's.
LEGACY_RESERVE_LABEL = "RESERVE Reserve contribution"
NUMBER_RE = re.compile(r"^[1-9][0-9]{0,9}(?:[.-][0-9]{1,6})?$")
NAME_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z .&()/,'-]{0,79}$")
_NUMBER_START = re.compile(r"^[0-9]")
KIND_DIGITS = {
    AccountKind.ASSET: "1",
    AccountKind.LIABILITY: "2",
    AccountKind.EQUITY: "3",
    AccountKind.INCOME: "4",
    AccountKind.EXPENSE: "5 to 9",
}


class ChartError(ValueError):
    """A refusal with a message safe to show."""


def _user(actor):
    return None if actor is SYSTEM else actor


def norm(label: str) -> str:
    return " ".join((label or "").replace("=", " ").split())[:160]


def parse(label: str) -> tuple[str | None, str]:
    """(number, name) of a label: "5300 Insurance" -> ("5300", "Insurance");
    a label that does not start with a number has none."""
    label = norm(label)
    first, _sp, rest = label.partition(" ")
    if _NUMBER_START.match(first) and rest:
        return first, rest
    return None, label


def kind_of_number(number: str) -> str:
    """The type the books give a number (1 assets, 2 liabilities, 3 fund
    balance, 4 income, 5-9 expenses: ``funds.account_kind``)."""
    return funds.account_kind(number)


def _source_kind(kind: str) -> str:
    if kind == CategoryKind.TRANSFER:
        return AccountKind.EQUITY
    return kind if kind in KINDS else AccountKind.EXPENSE


# --- Where accounts are named -------------------------------------------------------------


def _sources() -> list[tuple[str, str, str, tuple]]:
    """(label, kind, fund, use) for every account the books name, in the order
    a contested number is given: owner-account lines first, then the books'
    own accounts, bank accounts, expense lines, categories, the historic
    mapping. ``use`` is (place, id)."""
    from ledger.books.models import BankAccountSetup, GLCategory
    from ledger.historic.models import HistoricCategoryMap, MapSide
    from ledger.models import AccountingSetup
    from operations.models import ExpenseCategory

    out: list[tuple[str, str, str, tuple]] = []
    for key, label in AccountingSetup.get().accounts().items():
        out.append((label, funds.account_kind(label), "", ("setup", key)))
    for label, kind, fund in FIXED:
        out.append((label, kind, fund, ("fixed", label)))
    for s in BankAccountSetup.objects.order_by("-is_primary", "id"):
        out.append((s.gl_account, AccountKind.ASSET, s.fund, ("bank", s.pk)))
    for c in ExpenseCategory.objects.order_by("-active", "code", "id"):
        place = "expense" if c.active else "expense_off"
        out.append((f"{c.code} {c.name}", AccountKind.EXPENSE, "", (place, c.pk)))
    for c in GLCategory.objects.order_by("-active", "id"):
        place = "category" if c.active else "category_off"
        out.append((c.account, _source_kind(c.kind), c.fund, (place, c.pk)))
    for m in HistoricCategoryMap.objects.order_by("mapped_at", "id"):
        kind = AccountKind.INCOME if m.side == MapSide.INCOME else AccountKind.EXPENSE
        out.append((m.account, kind, "", ("historic", m.category_code)))
    return [(norm(label), kind, fund, use) for label, kind, fund, use in out if norm(label)]


def _labels_of(number, name, found_as) -> list[str]:
    out = [f"{number} {name}" if number else (found_as or name)]
    if found_as:
        out.append(found_as)
    return out


def _index() -> dict[str, ChartAccount]:
    """Every label an account has had -> the account. Past labels in the
    order they were made (a later one wins), then each account's own current
    label, which always wins."""
    accounts = {a.pk: a for a in ChartAccount.objects.all()}
    by_label: dict[str, int] = {}
    for h in ChartAccount.history.order_by("history_date", "history_id").values(
        "id", "number", "name", "found_as"
    ):
        for label in _labels_of(h["number"], h["name"], h["found_as"]):
            by_label[label] = h["id"]
    for a in accounts.values():
        if a.found_as:
            by_label[a.found_as] = a.pk
    for a in accounts.values():
        by_label[a.label] = a.pk
    # A merged account's labels find the account it was merged into.
    final: dict[int, int] = {}
    for pk in accounts:
        seen, at = {pk}, pk
        while accounts[at].merged_into_id in accounts and accounts[at].merged_into_id not in seen:
            at = accounts[at].merged_into_id
            seen.add(at)
        final[pk] = at
    return {label: accounts[final[pk]] for label, pk in by_label.items() if pk in accounts}


def _read_index() -> dict[str, ChartAccount]:
    """``_index()``, read once per page (core.request_cache; any write drops it).
    For looking up only: a caller that adds to the index takes ``_index()``."""
    from core import request_cache

    return request_cache.remember("ledger.chart_index", _index)


def renames() -> dict[str, str]:
    """A past label -> the account's label now, for every account renamed or
    renumbered (empty until one is). The journal reads records written
    before through this, so history follows the account."""
    return {label: a.label for label, a in _read_index().items() if label != a.label}


def canonical(label: str) -> str:
    """The current label of the account ``label`` names (itself if none)."""
    found = _read_index().get(norm(label))
    return found.label if found else label


def resolve(label: str) -> ChartAccount | None:
    return _read_index().get(norm(label))


def sync() -> None:
    """Add every account named anywhere in the books to the chart. Idempotent;
    serialised with an advisory lock so two requests never add one twice."""
    sources = _sources()
    with transaction.atomic():
        locks.lock(ChartAccount, 0)
        index = _index()
        if all(label in index for label, _k, _f, _u in sources):
            return
        # A new install's chart is grouped under the standard headings; an
        # existing chart only when the board asks (``group``).
        fresh = not ChartAccount.objects.exists()
        taken = set(
            ChartAccount.objects.exclude(number__isnull=True).values_list("number", flat=True)
        )
        # Named only by switched-off categories or expense lines: in the
        # chart, retired.
        live = {label for label, _k, _f, use in sources if not use[0].endswith("_off")}
        for label, kind, fund, use in sources:
            if label in index:
                continue
            number, name = parse(label)
            kind = funds.account_kind(label, kind) if number else kind
            fixed = use[0] == "fixed"
            if number and number not in taken and len(name) <= 80:
                account = ChartAccount.objects.create(
                    number=number,
                    name=name,
                    kind=kind,
                    fund=fund,
                    fixed=fixed,
                    active=label in live,
                )
                taken.add(number)
            else:
                # The same name and type already in the chart under its own
                # number (the books' "5300 Insurance" when the board's chart
                # has 5400 Insurance): matched to it, never a second account
                # needing a number (D152).
                match = None if fixed else _name_match(name, kind, fund)
                if label == LEGACY_RESERVE_LABEL:
                    # The reserve contribution's old expense line (before
                    # 0.121): a transfer between the funds, never an expense
                    # needing a number (owner 2026-12-16).
                    match = ChartAccount.objects.filter(
                        number=parse(funds.TRANSFER_ACCOUNT)[0]
                    ).first()
                account = ChartAccount.objects.create(
                    number=None,
                    name=name[:80],
                    kind=kind,
                    fund=fund,
                    found_as=label,
                    fixed=fixed,
                    active=label in live and match is None,
                    merged_into=match,
                )
                account = match or account
            index[label] = account
        if fresh:
            _group()


# --- Reading ------------------------------------------------------------------------------


def _sort_key(a: ChartAccount):
    return (a.number is None, a.number or "", a.name.lower(), a.pk)


def choices(kind: str | Iterable[str] | None = None, fund: str | None = None) -> list:
    """The active accounts a form may offer, by number (unnumbered last).

    ``kind``: one type ("expense") or several; ``fund``: "operating" or
    "reserve" keeps accounts of that fund and those of any fund. Each item is
    a ``ChartAccount`` (``pk``, ``number``, ``name``, ``label`` the text the
    journal writes, ``kind``, ``fund``, ``parent_id``).

    Read once per page and question (0.56.0: the chart page asked once per
    account for its merge choices, about 500 queries); the chart is synced
    once per page. A write in the page drops both (core.request_cache)."""
    from core import request_cache

    request_cache.remember("chart.synced", _sync_marker)
    kinds = (kind,) if isinstance(kind, str) else tuple(sorted(kind or ()))

    def read() -> list:
        qs = ChartAccount.objects.filter(active=True)
        if kinds:
            qs = qs.filter(kind__in=list(kinds))
        if fund:
            qs = qs.filter(Q(fund="") | Q(fund=fund))
        return sorted(qs, key=_sort_key)

    return list(request_cache.remember(f"chart.choices:{','.join(kinds)}:{fund or ''}", read))


def _sync_marker() -> bool:
    sync()
    return True


def get(pk) -> ChartAccount | None:
    return ChartAccount.objects.filter(pk=pk).first()


def label_choices(kind=None, fund=None) -> list[tuple[str, str]]:
    """(label, label) pairs for a select whose value is the journal's text."""
    return [(a.label, a.label) for a in choices(kind, fund)]


def tree(accounts: list[ChartAccount] | None = None) -> list[tuple[ChartAccount, int]]:
    """(account, depth) in chart order: each parent before its children."""
    accounts = list(ChartAccount.objects.all()) if accounts is None else accounts
    ids = {a.pk for a in accounts}
    children: dict = defaultdict(list)
    for a in accounts:
        children[a.parent_id if a.parent_id in ids else None].append(a)
    out: list[tuple[ChartAccount, int]] = []

    def walk(parent_id, depth, seen):
        for a in sorted(children.get(parent_id, []), key=_sort_key):
            if a.pk in seen:
                continue
            out.append((a, depth))
            walk(a.pk, depth + 1, seen | {a.pk})

    walk(None, 0, frozenset())
    return out


def descendant_ids(account: ChartAccount) -> set[int]:
    """The account and every account under it."""
    children: dict = defaultdict(list)
    for pk, parent in ChartAccount.objects.values_list("pk", "parent_id"):
        children[parent].append(pk)
    out, todo = set(), [account.pk]
    while todo:
        pk = todo.pop()
        if pk in out:
            continue
        out.add(pk)
        todo.extend(children.get(pk, []))
    return out


def uses() -> dict[int, list[str]]:
    """Account id -> where it is used, in plain words."""
    from community.terms import term_text
    from ledger.accounting import GL_LABELS

    index = _index()
    out: dict[int, list[str]] = defaultdict(list)
    historic: dict[int, int] = defaultdict(int)
    names = _source_names()
    for label, _kind, _fund, (place, ident) in _sources():
        account = index.get(label)
        if account is None:
            continue
        if place == "historic":
            historic[account.pk] += 1
            continue
        if place == "setup":
            words = f"Owner accounts: {term_text(GL_LABELS.get(ident, ident))}"
        elif place == "fixed":
            words = "The books' own account"
        elif place == "bank":
            words = "Bank account in the books"
        elif place == "expense":
            words = "Expense line for invoices and budgets"
        elif place == "expense_off":
            words = "Expense line (not in use)"
        elif place == "category_off":
            words = f"Bank category (switched off): {names.get(('category', ident), '')}"
        else:
            words = f"Bank category: {names.get(('category', ident), '')}".rstrip(": ")
        if words not in out[account.pk]:
            out[account.pk].append(words)
    for pk, n in historic.items():
        out[pk].append(f"Historic mapping ({n} code{'s' if n != 1 else ''})")
    return dict(out)


def _source_names() -> dict:
    from ledger.books.models import GLCategory

    return {("category", c.pk): c.name for c in GLCategory.objects.all()}


def expense_category_of(account: ChartAccount):
    """The expense line (``operations.ExpenseCategory``) that is this account,
    if any: invoices and budget lines use it."""
    from operations.models import ExpenseCategory

    labels = {a for a, acc in _index().items() if acc.pk == account.pk}
    for c in ExpenseCategory.objects.order_by("-active", "id"):
        if norm(f"{c.code} {c.name}") in labels:
            return c
    return None


# --- Budget lines pick from the chart (owner 2026-12-16) -------------------------------------
#
# "The budget gives me these categories, but they don't align with the
# categories and sub categories in the CoA - I'd expect them to be the same."
# A budget line's expense category is a chart account: the operating expense
# accounts, by number, under the heading they sit under. Picking one that is
# not yet an expense line makes it one (``expense_line_for``), so invoices and
# budget lines keep their link (``operations.ExpenseCategory``). Reserve
# expenditures (the reserve fund, 7000-7999) are not in the operating budget,
# and the reserve contribution is a transfer between the funds (3900), never
# an expense.

RESERVE_RANGE = (7000, 7999)


def _expense_lines_by_account() -> dict[int, object]:
    """Chart account id -> its expense line, in one read."""
    from operations.models import ExpenseCategory

    index = _index()
    out: dict[int, object] = {}
    for c in ExpenseCategory.objects.order_by("-active", "id"):
        account = index.get(norm(f"{c.code} {c.name}"))
        if account is not None:
            out.setdefault(account.pk, c)
    return out


def budget_expense_accounts() -> list[tuple[ChartAccount, object]]:
    """(account, its expense line or None) for every chart account a budget
    line may use: active, numbered, operating (or any fund) expense accounts
    with no active account under them, outside the reserve expenditures, and
    not switched off as an expense line; by number."""
    accounts = [
        a
        for a in choices(AccountKind.EXPENSE)
        if a.number
        and a.merged_into_id is None
        and a.fund != Fund.RESERVE
        and not (RESERVE_RANGE[0] <= (_whole(a.number) or 0) <= RESERVE_RANGE[1])
    ]
    parents = {a.parent_id for a in accounts if a.parent_id}
    lines = _expense_lines_by_account()
    return [
        (a, lines.get(a.pk))
        for a in accounts
        if a.pk not in parents and (lines.get(a.pk) is None or lines[a.pk].active)
    ]


def budget_expense_groups() -> list[tuple[str, list[tuple[ChartAccount, object]]]]:
    """``budget_expense_accounts`` under the heading each sits under (its
    parent's label), headings by number; accounts with no parent last."""
    by_parent: dict[int | None, list] = defaultdict(list)
    for a, line in budget_expense_accounts():
        by_parent[a.parent_id].append((a, line))
    parents = {a.pk: a for a in ChartAccount.objects.filter(pk__in=[p for p in by_parent if p])}
    out = [
        (parents[pk].label, by_parent[pk])
        for pk in sorted((p for p in by_parent if p), key=lambda p: _sort_key(parents[p]))
    ]
    if by_parent.get(None):
        out.append(("Other expense accounts", by_parent[None]))
    return out


def expense_line_for(account: ChartAccount, *, actor, request=None):
    """The expense line of a chart account a budget line picked: the one it
    has, else a new one (the account's number and name), audited. Only an
    account ``budget_expense_accounts`` offers."""
    from operations.models import ExpenseCategory

    require(actor, "budget.draft")
    offered = {a.pk: line for a, line in budget_expense_accounts()}
    if account.pk not in offered:
        raise ChartError("Choose an expense account from the chart of accounts.")
    if offered[account.pk] is not None:
        return offered[account.pk]
    try:
        with transaction.atomic():
            line = ExpenseCategory.objects.create(code=account.number[:20], name=account.name[:120])
            record_event("category.created", actor=_user(actor), request=request, target=line)
            _audit("chart.account_changed", account, actor, request, what="expense_line")
    except IntegrityError as exc:
        raise ChartError(
            f"Another expense line already has the code {account.number}: "
            "check the chart of accounts."
        ) from exc
    return line


def _name_match(name: str, kind: str, fund: str) -> ChartAccount | None:
    """An active numbered account with this name and type (and a fund that
    fits), if exactly one."""
    found = [
        a
        for a in ChartAccount.objects.filter(
            name__iexact=name.strip(), kind=kind, active=True, number__isnull=False
        )
        if a.merged_into_id is None and (not a.fund or not fund or a.fund == fund)
    ]
    return found[0] if len(found) == 1 else None


def needs_number() -> list[dict]:
    """Accounts without a number, each with the account holding the number
    it was found with (the owner's case: two different accounts both "5300")."""
    numbered = {a.number: a for a in ChartAccount.objects.exclude(number__isnull=True)}
    out = []
    for a in ChartAccount.objects.filter(number__isnull=True, merged_into__isnull=True).order_by(
        "found_as", "id"
    ):
        wanted, _name = parse(a.found_as or a.name)
        out.append({"account": a, "wanted": wanted, "holder": numbered.get(wanted)})
    return out


# --- Checks ---------------------------------------------------------------------------------


def _clean_number(number: str) -> str:
    number = (number or "").strip()
    if not NUMBER_RE.match(number):
        raise ChartError("Give the account a number, e.g. 5300 (digits, not starting with 0).")
    return number


def stored_name_ok(name) -> bool:
    """Whether ``name`` is one this portal itself can give an account: the
    chart page's rule (:data:`NAME_RE`) is stricter than the names other
    pages make through :func:`claim` (an expense line or an Accounting setup
    line may carry a colon, '#' or a longer name). Any such name, already
    tidied the way :func:`norm` tidies it, of at most 80 characters (the
    column) and with no control or invisible format characters. Names are
    always shown escaped. A configuration file's names are checked with
    this (BUG-001: what one portal exports, another imports)."""
    return (
        isinstance(name, str)
        and 0 < len(name) <= 80
        and name == " ".join(name.replace("=", " ").split())
        and not any(unicodedata.category(ch).startswith("C") for ch in name)
    )


def _clean_name(name: str, number: str, *, stored: bool = False) -> str:
    """The chart page's rule; ``stored`` accepts any name the portal itself
    can give an account (:func:`stored_name_ok`): a configuration import,
    or an account keeping the name it already has."""
    name = " ".join((name or "").replace("=", " ").split())
    if not name:
        raise ChartError("Name the account.")
    if stored:
        if not stored_name_ok(name):
            raise ChartError(
                "Name the account in at most 80 characters, without control characters."
            )
        return name
    if not NAME_RE.match(name):
        raise ChartError("Use letters, digits, spaces and . & ( ) / , ' - in the name.")
    if len(f"{number} {name}") > 80:
        raise ChartError("The number and name together are at most 80 characters.")
    return name


def _check_kind(number: str, kind: str) -> None:
    if kind not in KINDS:
        raise ChartError("Choose the account's type.")
    if kind_of_number(number) != kind:
        raise ChartError(
            f"{KINDS[kind]} account numbers start with {KIND_DIGITS[kind]}, so the books "
            "and the statements read the type from the number."
        )


def _check_free(number: str, *, account: ChartAccount | None = None) -> None:
    other = ChartAccount.objects.filter(number=number)
    if account is not None:
        other = other.exclude(pk=account.pk)
    other = other.first()
    if other is not None:
        raise ChartError(
            f"Account {number} is already {other.name}. Choose another number, or renumber "
            f"{other.name} first."
        )


def _check_label_free(label: str, *, account: ChartAccount | None = None) -> None:
    """A label another account had before stays that account's, so the
    records written with it keep finding it."""
    found = _index().get(label)
    if found is not None and (account is None or found.pk != account.pk):
        raise ChartError(
            f'"{label}" was the label of the account now numbered {found.label}: its old '
            "records use it. Choose another number or name."
        )


def _check_parent(parent: ChartAccount | None, kind: str, account: ChartAccount | None = None):
    if parent is None:
        return
    if parent.kind != kind:
        raise ChartError("A parent account is of the same type as the accounts under it.")
    if account is not None and parent.pk in descendant_ids(account):
        raise ChartError("An account cannot sit under itself or under one of its own accounts.")


def _check_fund(fund: str) -> str:
    fund = fund or ""
    if fund and fund not in FUND_LABELS:
        raise ChartError("Choose a fund, or leave it for any fund.")
    return fund


def _audit(action, account, actor, request, **extra):
    record_event(
        action,
        actor=_user(actor),
        request=request,
        target=account,
        metadata={
            "account_id": account.pk,
            "number": account.number or "",
            "name": account.name[:80],
            **extra,
        },
    )


# --- Changing the chart ---------------------------------------------------------------------


def add(
    *,
    number: str,
    name: str,
    kind: str,
    fund: str = "",
    parent: ChartAccount | None = None,
    for_expenses: bool = False,
    stored_name: bool = False,
    actor,
    request=None,
) -> ChartAccount:
    """A new account. ``for_expenses`` (an expense account) also makes it an
    expense line invoices and budget lines can choose. ``stored_name``: a
    configuration import, whose names were made by another portal's own
    pages (:func:`stored_name_ok`)."""
    require(actor, "books.manage")
    sync()
    number = _clean_number(number)
    name = _clean_name(name, number, stored=stored_name)
    _check_kind(number, kind)
    fund = _check_fund(fund)
    _check_parent(parent, kind)
    label = f"{number} {name}"
    with transaction.atomic():
        locks.lock(ChartAccount, 0)
        _check_free(number)
        _check_label_free(label)
        try:
            with transaction.atomic():
                account = ChartAccount.objects.create(
                    number=number,
                    name=name,
                    kind=kind,
                    fund=fund,
                    parent=parent,
                    updated_by=_user(actor),
                )
        except IntegrityError as exc:
            raise ChartError(f"Account {number} is already in the chart.") from exc
        if for_expenses and kind == AccountKind.EXPENSE:
            _make_expense_line(account, actor=actor, request=request)
        _audit("chart.account_added", account, actor, request, kind=kind)
    return account


def _make_expense_line(account: ChartAccount, *, actor, request=None):
    from operations import services as ops

    existing = expense_category_of(account)
    if existing is not None:
        return ops.apply_chart_change(
            existing, code=None, name=None, active=True, actor=actor, request=request
        )
    try:
        return ops.save_category(
            code=account.number, name=account.name, actor=actor, request=request
        )
    except ops.OperationsError as exc:
        raise ChartError(str(exc)) from exc


def use_for_expenses(account: ChartAccount, *, actor, request=None):
    """Make an expense account an expense line (invoices, budget lines)."""
    require(actor, "books.manage")
    if account.kind != AccountKind.EXPENSE or not account.number:
        raise ChartError("Only a numbered expense account can be an expense line.")
    if not account.active:
        raise ChartError("Bring the account back first.")
    existing = expense_category_of(account)
    if existing is not None and existing.active:
        return existing
    with transaction.atomic():
        line = _make_expense_line(account, actor=actor, request=request)
        _audit("chart.account_changed", account, actor, request, what="expense_line")
    return line


def update(
    account: ChartAccount,
    *,
    number: str,
    name: str,
    kind: str | None = None,
    fund: str | None = None,
    parent: ChartAccount | None = None,
    stored_name: bool = False,
    actor,
    request=None,
) -> ChartAccount:
    """Rename, renumber, retype or move an account. Every place that names it
    is changed with it; records written before keep finding it. An account
    keeping its current name is never refused for it (a name another page
    gave it); ``stored_name`` as for :func:`add`."""
    require(actor, "books.manage")
    from ledger.books import periods

    with transaction.atomic():
        periods.lock_books()  # before the chart's lock, as every path takes them
        locks.lock(ChartAccount, 0)
        account = ChartAccount.objects.select_for_update().get(pk=account.pk)
        kind = kind or account.kind
        fund = account.fund if fund is None else _check_fund(fund)
        number = _clean_number(number)
        keeps = " ".join((name or "").replace("=", " ").split()) == account.name
        name = _clean_name(name, number, stored=stored_name or keeps)
        if account.fixed and (
            number != account.number or name != account.name or kind != account.kind
        ):
            raise ChartError(
                "This is one of the books' own accounts: the statements read it by its number "
                "and name, so only its parent can change."
            )
        _check_kind(number, kind)
        _check_parent(parent, kind, account)
        _check_free(number, account=account)
        old_label, new_label = account.label, f"{number} {name}"
        _check_label_free(new_label, account=account)
        if kind != account.kind and _used_elsewhere(account):
            raise ChartError(
                "The books already use this account; its type cannot change. Add a new account "
                "instead."
            )
        before = {"number": account.number or "", "name": account.name}
        account.number, account.name, account.kind, account.fund = number, name, kind, fund
        account.parent = parent
        account.found_as = ""
        account.updated_by = _user(actor)
        account.updated_at = timezone.now()
        try:
            with transaction.atomic():
                account.save()
        except IntegrityError as exc:
            raise ChartError(f"Account {number} is already in the chart.") from exc
        if old_label != new_label:
            _write_through(old_label, new_label, actor=actor, request=request)
        _audit(
            "chart.account_changed",
            account,
            actor,
            request,
            old_number=before["number"],
            old_name=before["name"][:80],
            what="renumbered"
            if before["number"] != number
            else ("renamed" if before["name"] != name else "details"),
        )
    return account


def _used_elsewhere(account: ChartAccount) -> bool:
    return bool(uses().get(account.pk))


def _write_through(old: str, new: str, *, actor, request=None, expense: bool = True) -> None:
    """Every place holding ``old`` as an account now holds ``new``."""
    from ledger.books.models import BankAccountSetup, GLCategory
    from ledger.models import AccountingSetup
    from operations import services as ops
    from operations.models import ExpenseCategory

    now = timezone.now()
    setup = AccountingSetup.get()
    held = [k for k, v in setup.accounts().items() if norm(v) == old]
    if held:
        lines, done = [], set()
        for line in (setup.gl_accounts or "").splitlines():
            key, sep, _value = line.partition("=")
            if sep and key.strip() in held:
                lines.append(f"{key.strip()} = {new}")
                done.add(key.strip())
            else:
                lines.append(line)
        lines += [f"{k} = {new}" for k in held if k not in done]
        setup.gl_accounts = "\n".join(lines)
        setup.updated_by, setup.updated_at = _user(actor), now
        setup.save()
    for c in GLCategory.objects.filter(account=old):
        c.account, c.updated_by, c.updated_at = new, _user(actor), now
        c.save()
    for s in BankAccountSetup.objects.filter(gl_account=old):
        s.gl_account, s.updated_by, s.updated_at = new, _user(actor), now
        s.save()
    if not expense:
        return
    number, name = parse(new)
    for c in ExpenseCategory.objects.all():
        if norm(f"{c.code} {c.name}") == old:
            ops.apply_chart_change(
                c, code=number or c.code, name=name, active=None, actor=actor, request=request
            )


def retire(account: ChartAccount, *, actor, request=None) -> ChartAccount:
    """Hide an account from new choices (and its category and expense line
    from theirs). Its records stay; it can be brought back."""
    require(actor, "books.manage")
    from ledger.books.models import GLCategory
    from operations import services as ops
    from operations.models import ExpenseCategory

    with transaction.atomic():
        locks.lock(ChartAccount, 0)
        account = ChartAccount.objects.select_for_update().get(pk=account.pk)
        if not account.active:
            return account
        if account.fixed:
            raise ChartError("The books' own accounts cannot be retired.")
        words = uses().get(account.pk, [])
        blocking = [w for w in words if w.startswith(("Owner accounts", "Bank account in"))]
        if blocking:
            raise ChartError(
                f"Still used by {blocking[0].lower()}: point that to another account first."
            )
        if ChartAccount.objects.filter(parent=account, active=True).exists():
            raise ChartError("Retire or move the accounts under it first.")
        labels = {a for a, acc in _index().items() if acc.pk == account.pk}
        categories = list(GLCategory.objects.filter(account__in=labels, active=True))
        if any(c.rules.filter(active=True).exists() for c in categories):
            raise ChartError("A coding rule codes bank lines to it: end the rule first.")
        for c in categories:
            c.active, c.updated_by, c.updated_at = False, _user(actor), timezone.now()
            c.save()
        for c in ExpenseCategory.objects.filter(active=True):
            if norm(f"{c.code} {c.name}") in labels:
                ops.apply_chart_change(
                    c, code=None, name=None, active=False, actor=actor, request=request
                )
        account.active = False
        account.updated_by, account.updated_at = _user(actor), timezone.now()
        account.save()
        _audit("chart.account_retired", account, actor, request)
    return account


def merge(source: ChartAccount, target: ChartAccount, *, actor, request=None) -> ChartAccount:
    """Fold ``source`` into ``target`` (D152): every place that names
    ``source`` (owner-account lines, bank categories, bank accounts, its
    expense line) names ``target`` instead, the accounts under it move under
    ``target``, and every label ``source`` ever had finds ``target``, so its
    earlier records (journal lines, historic mappings) report under
    ``target``. No record is edited; ``source`` is retired, never deleted."""
    require(actor, "books.manage")
    from ledger.books import periods
    from ledger.books.models import BankAccountSetup
    from operations import services as ops
    from operations.models import ExpenseCategory

    with transaction.atomic():
        periods.lock_books()  # before the chart's lock, as every path takes them
        locks.lock(ChartAccount, 0)
        source = ChartAccount.objects.select_for_update().get(pk=source.pk)
        target = ChartAccount.objects.select_for_update().get(pk=target.pk)
        if source.pk == target.pk:
            raise ChartError("Choose another account to merge it into.")
        if source.merged_into_id:
            raise ChartError(f"{source.label} is already merged into another account.")
        if source.fixed:
            raise ChartError(
                "This is one of the books' own accounts: the statements read it by its number "
                "and name, so it cannot be merged into another."
            )
        why = role_of(source)
        if why:
            raise ChartError(
                f"{source.label} is {why}: merge another account into it instead, never it "
                "into another."
            )
        if target.fixed:
            raise ChartError(
                f"{target.label} is one of the books' own accounts: nothing is merged into it."
            )
        if not target.active or target.merged_into_id:
            raise ChartError("Merge into an account in use: bring it back first.")
        if source.kind != target.kind:
            raise ChartError(
                f"{source.label} is {source.get_kind_display().lower()} and {target.label} is "
                f"{target.get_kind_display().lower()}: an account merges only into one of the "
                "same type."
            )
        if source.fund and target.fund and source.fund != target.fund:
            raise ChartError(
                f"{source.label} is kept in the {FUND_LABELS[source.fund].lower()} fund and "
                f"{target.label} in the {FUND_LABELS[target.fund].lower()} fund: they cannot "
                "be merged."
            )
        index = _index()
        source_labels = sorted(a for a, acc in index.items() if acc.pk == source.pk)
        target_labels = {a for a, acc in index.items() if acc.pk == target.pk}
        banks = BankAccountSetup.objects.all()
        if any(b.gl_account in source_labels for b in banks) and any(
            b.gl_account in target_labels for b in banks
        ):
            raise ChartError(
                "Both accounts are bank accounts in the books; each bank account keeps its own."
            )
        target_line = expense_category_of(target)
        source_lines = [
            c
            for c in ExpenseCategory.objects.order_by("-active", "id")
            if norm(f"{c.code} {c.name}") in source_labels
        ]
        for c in source_lines:
            if target_line is None and c.active:
                # The source's expense line becomes the target's: its
                # invoices and budget lines come with it.
                number, name = parse(target.label)
                try:
                    target_line = ops.apply_chart_change(
                        c, code=number, name=name, active=None, actor=actor, request=request
                    )
                except ops.OperationsError as exc:
                    raise ChartError(str(exc)) from exc
            elif c.active:
                # Both have one: the source's is switched off; its invoices keep
                # it and report under the target through its label.
                ops.apply_chart_change(
                    c, code=None, name=None, active=False, actor=actor, request=request
                )
        for label in source_labels:
            _write_through(label, target.label, actor=actor, request=request, expense=False)
        if _is_under(target, source):
            # Out of the source's branch first, however deep: the source's
            # children move under it, and one of them may hold it.
            target.parent = source.parent if source.parent_id != target.pk else None
            target.updated_by, target.updated_at = _user(actor), timezone.now()
            target.save()
        for child in ChartAccount.objects.filter(parent=source).exclude(pk=target.pk):
            child.parent = target
            child.updated_by, child.updated_at = _user(actor), timezone.now()
            child.save()
        source.merged_into = target
        source.active = False
        source.updated_by, source.updated_at = _user(actor), timezone.now()
        source.save()
        _audit(
            "chart.account_merged",
            source,
            actor,
            request,
            into_id=target.pk,
            into_number=target.number or "",
            into_name=target.name[:80],
        )
    return target


def _is_under(account: ChartAccount, above: ChartAccount) -> bool:
    """Is ``account`` anywhere below ``above`` in the chart?"""
    parents = dict(ChartAccount.objects.values_list("pk", "parent_id"))
    seen: set[int] = set()
    at = parents.get(account.pk)
    while at is not None and at not in seen:
        if at == above.pk:
            return True
        seen.add(at)
        at = parents.get(at)
    return False


def role_of(account: ChartAccount) -> str:
    """Why an account has a job of its own in the books (finance review F17,
    owner 2026-12-16), else "": one of the books' own accounts (transfers and
    amounts between funds, the opening fund balance...), an account the owner
    ledger posts to (Accounting setup: assessments, owner credits, the
    surplus credited to owners...), or a loan between funds. Such an account
    is never merged into another (an ordinary account may be merged into it)."""
    if account.fixed:
        return "one of the books' own accounts"
    return _roles().get(account.pk, "")


def _roles() -> dict[int, str]:
    """{account id: why it has a job of its own}, read once per page."""
    from core import request_cache

    def read() -> dict[int, str]:
        from ledger.books.models import GLCategory
        from ledger.models import AccountingSetup

        index = _index()
        out: dict[int, str] = {}
        reserved = GLCategory.objects.filter(key__in=funds.RESERVED_CATEGORIES)
        for label in (c.account for c in reserved):
            if (acc := index.get(norm(label))) is not None:
                out[acc.pk] = "a loan between funds"
        for label in AccountingSetup.get().accounts().values():
            if (acc := index.get(norm(label))) is not None:
                out[acc.pk] = "an account the owner ledger posts to (Accounting setup)"
        return out

    return request_cache.remember("chart.roles", read)


def merge_choices(account: ChartAccount) -> list[ChartAccount]:
    """The accounts ``account`` may be merged into: active, same type, a fund
    that fits, never one of the books' own accounts; none for an account
    with a job of its own (``role_of``, F17)."""
    if role_of(account):
        return []
    return [
        a
        for a in choices(account.kind)
        if a.pk != account.pk
        and a.merged_into_id is None
        and not a.fixed
        and (not a.fund or not account.fund or a.fund == account.fund)
    ]


# --- The standard headings -----------------------------------------------------------------

# Expense headings by number range (D152). The numbers below them are
# the ones the books, the demo and the simulation already use (5100-5900
# operating lines, 6100-6950 the books' fees, taxes and adjustments), so no
# installed account is renumbered. Assets, liabilities, fund balance and
# income are grouped by type on the page: their round numbers (1000 Operating
# cash, 3000 the opening fund balance, 4000 Assessment income) are accounts
# already.
HEADINGS = (
    ("5000", "Operating expenses", 5000, 5999),
    ("6000", "Fees, taxes and adjustments", 6000, 6999),
    ("7000", "Reserve expenditures", 7000, 7999),
    ("8000", "Other expenses", 8000, 9999),
)


def _whole(number: str | None) -> int | None:
    head = re.split(r"[.-]", number or "")[0]
    return int(head) if head.isdigit() else None


def _group(actor=SYSTEM, request=None) -> tuple[int, int]:
    """Add each missing heading that has an account in its range and put every
    account there without a parent under it. Never renumbers, never changes
    a parent already set. Returns (headings added, accounts placed)."""
    added = placed = 0
    accounts = list(ChartAccount.objects.filter(kind=AccountKind.EXPENSE))
    by_number = {a.number: a for a in ChartAccount.objects.exclude(number__isnull=True)}
    for number, name, low, high in HEADINGS:
        members = [
            a
            for a in accounts
            if a.active
            and a.merged_into_id is None
            and a.parent_id is None
            and a.number != number
            and (n := _whole(a.number)) is not None
            and low <= n <= high
        ]
        heading = by_number.get(number)
        if heading is None:
            if not members or _index().get(f"{number} {name}") is not None:
                continue
            heading = ChartAccount.objects.create(
                number=number, name=name, kind=AccountKind.EXPENSE, updated_by=_user(actor)
            )
            by_number[number] = heading
            added += 1
        if heading.kind != AccountKind.EXPENSE or not heading.active or heading.parent_id:
            continue
        for a in members:
            a.parent = heading
            a.updated_by, a.updated_at = _user(actor), timezone.now()
            a.save()
            placed += 1
    return added, placed


def group(*, actor, request=None) -> tuple[int, int]:
    """The board's "Group under the standard headings"."""
    require(actor, "books.manage")
    sync()
    with transaction.atomic():
        locks.lock(ChartAccount, 0)
        added, placed = _group(actor, request)
        record_event(
            "chart.grouped",
            actor=_user(actor),
            request=request,
            metadata={"headings": added, "accounts": placed},
        )
    return added, placed


def reactivate(account: ChartAccount, *, actor, request=None) -> ChartAccount:
    require(actor, "books.manage")
    from ledger.books.models import GLCategory

    with transaction.atomic():
        account = ChartAccount.objects.select_for_update().get(pk=account.pk)
        if account.active:
            return account
        if account.merged_into_id:
            raise ChartError(f"{account.label} was merged into {account.merged_into.label}.")
        if account.parent_id and not account.parent.active:
            raise ChartError("Bring back the account it sits under first.")
        account.active = True
        account.updated_by, account.updated_at = _user(actor), timezone.now()
        account.save()
        for c in GLCategory.objects.filter(account=account.label, active=False):
            c.active, c.updated_by, c.updated_at = True, _user(actor), timezone.now()
            c.save()
        _audit("chart.account_reactivated", account, actor, request)
    return account


# --- The other write paths ------------------------------------------------------------------


def claim(
    label: str, *, kind: str = "", fund: str = "", previous: str = "", actor=SYSTEM, request=None
) -> ChartAccount:
    """The chart account a write path is about to name (a books category, an
    expense line, an owner-account line, a bank account): the existing one
    (by its current or a past label), else a new one. ``previous`` is the
    label the place held before: the same number with a new name renames that
    account (and every place holding it). A number used by another account
    is refused, so no path creates a duplicate. The caller has already
    checked its own permission."""
    label = norm(label)
    if not label:
        raise ChartError("Give the account its number and name.")
    from ledger.books import periods

    with transaction.atomic():
        if previous and norm(previous) != label:
            periods.lock_books()  # a rename may change the owner ledger's accounts
        sync()
        locks.lock(ChartAccount, 0)
        index = _index()
        found = index.get(label)
        number, name = parse(label)
        prev = index.get(norm(previous)) if previous else None
        if found is not None and not (
            # Renamed back to a name it had before: still a rename of this
            # account, not a reuse of its past label.
            prev is not None and found.pk == prev.pk and found.label != label
        ):
            return found
        if prev is not None and number and prev.number == number and not prev.fixed:
            if len(label) > 80:
                raise ChartError("The number and name together are at most 80 characters.")
            old, old_name = prev.label, prev.name
            prev.name = name
            prev.updated_by, prev.updated_at = _user(actor), timezone.now()
            prev.save()
            _write_through(old, label, actor=actor, request=request)
            _audit(
                "chart.account_changed",
                prev,
                actor,
                request,
                old_number=prev.number or "",
                old_name=old_name[:80],
                what="renamed",
            )
            return prev
        if number:
            holder = ChartAccount.objects.filter(number=number).first()
            if holder is not None:
                raise ChartError(
                    f"Account {number} is already {holder.name} in the chart of accounts. "
                    f"Use {holder.label}, or choose another number."
                )
        kind = funds.account_kind(label, _source_kind(kind)) if number else _source_kind(kind)
        try:
            with transaction.atomic():
                account = ChartAccount.objects.create(
                    number=number,
                    name=name[:80].rstrip(),  # tidy, as stored_name_ok expects
                    kind=kind,
                    fund=fund if fund in FUND_LABELS else "",
                    found_as="" if number else label,
                    updated_by=_user(actor),
                )
        except IntegrityError as exc:
            raise ChartError(f"Account {number} is already in the chart.") from exc
        _audit("chart.account_added", account, actor, request, kind=kind)
        return account
