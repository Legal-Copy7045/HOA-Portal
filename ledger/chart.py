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
    (funds.OPENING_EQUITY, AccountKind.EQUITY),
    (funds.TRANSFER_ACCOUNT, AccountKind.EQUITY),
    (funds.INTERFUND_ACCOUNT, AccountKind.EQUITY),
    (funds.PAYABLE_ACCOUNT, AccountKind.LIABILITY),
    (funds.PREPAID_ACCOUNT, AccountKind.ASSET),
)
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
    for label, kind in FIXED:
        out.append((label, kind, "", ("fixed", label)))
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
    return {label: accounts[pk] for label, pk in by_label.items() if pk in accounts}


def renames() -> dict[str, str]:
    """A past label -> the account's label now, for every account renamed or
    renumbered (empty until one is). The journal reads records written
    before through this, so history follows the account."""
    return {label: a.label for label, a in _index().items() if label != a.label}


def canonical(label: str) -> str:
    """The current label of the account ``label`` names (itself if none)."""
    found = _index().get(norm(label))
    return found.label if found else label


def resolve(label: str) -> ChartAccount | None:
    return _index().get(norm(label))


def sync() -> None:
    """Add every account named anywhere in the books to the chart. Idempotent;
    serialised with an advisory lock so two requests never add one twice."""
    sources = _sources()
    with transaction.atomic():
        locks.lock(ChartAccount, 0)
        index = _index()
        if all(label in index for label, _k, _f, _u in sources):
            return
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
                account = ChartAccount.objects.create(
                    number=None,
                    name=name[:80],
                    kind=kind,
                    fund=fund,
                    found_as=label,
                    fixed=fixed,
                    active=label in live,
                )
            index[label] = account


# --- Reading ------------------------------------------------------------------------------


def _sort_key(a: ChartAccount):
    return (a.number is None, a.number or "", a.name.lower(), a.pk)


def choices(kind: str | Iterable[str] | None = None, fund: str | None = None) -> list:
    """The active accounts a form may offer, by number (unnumbered last).

    ``kind``: one type ("expense") or several; ``fund``: "operating" or
    "reserve" keeps accounts of that fund and those of any fund. Each item is
    a ``ChartAccount`` (``pk``, ``number``, ``name``, ``label`` the text the
    journal writes, ``kind``, ``fund``, ``parent_id``)."""
    sync()
    qs = ChartAccount.objects.filter(active=True)
    if kind:
        qs = qs.filter(kind__in=[kind] if isinstance(kind, str) else list(kind))
    if fund:
        qs = qs.filter(Q(fund="") | Q(fund=fund))
    return sorted(qs, key=_sort_key)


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


def needs_number() -> list[dict]:
    """Accounts without a number, each with the account holding the number
    it was found with (the owner's case: two different accounts both "5300")."""
    numbered = {a.number: a for a in ChartAccount.objects.exclude(number__isnull=True)}
    out = []
    for a in ChartAccount.objects.filter(number__isnull=True).order_by("found_as", "id"):
        wanted, _name = parse(a.found_as or a.name)
        out.append({"account": a, "wanted": wanted, "holder": numbered.get(wanted)})
    return out


# --- Checks ---------------------------------------------------------------------------------


def _clean_number(number: str) -> str:
    number = (number or "").strip()
    if not NUMBER_RE.match(number):
        raise ChartError("Give the account a number, e.g. 5300 (digits, not starting with 0).")
    return number


def _clean_name(name: str, number: str) -> str:
    name = " ".join((name or "").replace("=", " ").split())
    if not name:
        raise ChartError("Name the account.")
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
    actor,
    request=None,
) -> ChartAccount:
    """A new account. ``for_expenses`` (an expense account) also makes it an
    expense line invoices and budget lines can choose."""
    require(actor, "books.manage")
    sync()
    number = _clean_number(number)
    name = _clean_name(name, number)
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
    actor,
    request=None,
) -> ChartAccount:
    """Rename, renumber, retype or move an account. Every place that names it
    is changed with it; records written before keep finding it."""
    require(actor, "books.manage")
    with transaction.atomic():
        locks.lock(ChartAccount, 0)
        account = ChartAccount.objects.select_for_update().get(pk=account.pk)
        kind = kind or account.kind
        fund = account.fund if fund is None else _check_fund(fund)
        number = _clean_number(number)
        name = _clean_name(name, number)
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


def _write_through(old: str, new: str, *, actor, request=None) -> None:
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


def reactivate(account: ChartAccount, *, actor, request=None) -> ChartAccount:
    require(actor, "books.manage")
    from ledger.books.models import GLCategory

    with transaction.atomic():
        account = ChartAccount.objects.select_for_update().get(pk=account.pk)
        if account.active:
            return account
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
    sync()
    with transaction.atomic():
        locks.lock(ChartAccount, 0)
        index = _index()
        found = index.get(label)
        if found is not None:
            return found
        number, name = parse(label)
        prev = index.get(norm(previous)) if previous else None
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
                    name=name[:80],
                    kind=kind,
                    fund=fund if fund in FUND_LABELS else "",
                    found_as="" if number else label,
                    updated_by=_user(actor),
                )
        except IntegrityError as exc:
            raise ChartError(f"Account {number} is already in the chart.") from exc
        _audit("chart.account_added", account, actor, request, kind=kind)
        return account
