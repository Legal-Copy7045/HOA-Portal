"""The books' structure in the configuration file (D-CONFIG, amended by the
owner's decision of 2026-12-03: "the configuration file must also include
the chart of accounts and the bank accounts").

What travels (the D-RESEED "kept config" classification of the finance
models, narrowed to what a new install can use without its history):

* the chart of accounts (``ChartAccount``): every numbered account that was
  not merged into another, with its number, name, type, fund, parent,
  whether it is in use (retired or not) and whether it is an expense line
  for invoices and budgets (``operations.ExpenseCategory``);
* the funds an account, category or bank account may name (``Fund``: a
  fixed list in code, not rows);
* the account mapping of the owner accounts (``AccountingSetup.gl_accounts``,
  the known lines only);
* the books categories (``GLCategory``) and the coding rules in use
  (``CodingRule``, active ones on an active category);
* the bank and cash accounts in the books (``BankAccountSetup`` with its
  ``BankConnection``, not disconnected): name, bank name, the last four
  digits the portal keeps for display, fund, chart account and whether it is
  the primary account. The portal never stores a full account or routing
  number, so none can travel.

Never: balances and opening balances, the books' start date (it is the date
the opening balances are as of, D123, and locks with them, so it belongs to
the old books' history), entries, bank lines, statements, reconciliations,
closes, budgets, the reporting basis (a board decision), the historic
mapping (tied to imported history), statement file layouts, and every bank
connection (``FeedConnection``, ``SimpleFINAccount``, a ``BankConnection``'s
provider, provider account id and sync state) or its key (D148): an imported
bank account always arrives as a statement-file account with no connection,
and a bank connection is set up again by hand with its two-person rule.

Import (into a blank install only) lays the file's chart over the standard
one a new install makes for itself (:func:`problems` says when it may):
an account with the same number is changed to the file's, a new one is
added, and an account of the standard chart the file doesn't have is
retired, never deleted. Everything goes through the owning services
(``ledger.chart``, ``ledger.accounting.save_setup``, ``ledger.books.funds``,
``ledger.books.coding``, ``ledger.bankfeeds.services``) with their own checks
and audit events, inside the import's one transaction.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from core.policy import require


class BooksConfigError(ValueError):
    """A refusal; the message is safe to show (validation: where it is)."""


SECTION_KEYS = (
    "funds",
    "accounts",
    "account_mapping",
    "categories",
    "bank_accounts",
    "coding_rules",
)
ACCOUNT_KEYS = ("number", "name", "kind", "fund", "parent", "active", "expense_line")
CATEGORY_KEYS = ("key", "name", "account", "kind", "fund", "exempt_function", "active")
BANK_KEYS = ("name", "institution", "last_four", "fund", "account", "primary")
RULE_KEYS = (
    "name",
    "contains",
    "sign",
    "bank_account",
    "min_cents",
    "max_cents",
    "category",
    "priority",
)
MAX_ACCOUNTS = 2000
MAX_CATEGORIES = 500
MAX_BANK_ACCOUNTS = 50
MAX_RULES = 500
MAX_CENTS = 10**12
_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
_LAST_FOUR_RE = re.compile(r"^[0-9]{4}$")


def _export_last_four(value) -> str:
    value = (value or "").strip()
    return value if _LAST_FOUR_RE.match(value) else ""


def mapping_keys() -> frozenset[str]:
    """The owner-account lines of the account mapping this version knows."""
    from ledger.models import DEFAULT_GL, AccountingSetup

    return frozenset(AccountingSetup(gl_accounts=DEFAULT_GL).accounts())


# --- When the import may lay its chart over this one ---------------------------------------


def problems() -> list[str]:
    """Why the import may not replace this install's chart of accounts and
    books set-up ([] when it may).

    A new install makes the standard chart and categories for itself (the
    categories by migration, the chart on the first finance page). That
    standard set-up may be replaced only while nothing references it and
    nobody changed it: no ledger or books entries, bank lines, statements,
    budgets, closed months, accruals, opening balances or corrections, books
    start requests or historic mappings; no bank account, bank connection,
    coding rule or expense line; no account, category or account mapping
    changed by a person (each change records who), and no books start date
    or opening cash set. Checked on the page, again by the service on every
    POST and once more inside the import's transaction."""
    from audit.models import AuditEvent
    from core.scoping import system_access
    from ledger.bankfeeds.models import FeedConnection, StatementImport
    from ledger.books.models import (
        BankAccountSetup,
        BooksStartRequest,
        CodingRule,
        GLCategory,
        GLEntry,
        InvoiceAccrual,
        OpeningBalance,
        OpeningCorrection,
        PeriodClose,
    )
    from ledger.historic.models import HistoricCategoryMap
    from ledger.models import (
        AccountingSetup,
        BankConnection,
        BankTransaction,
        Budget,
        LedgerEntry,
    )
    from ledger.models_adjustments import JournalEntry
    from ledger.models_chart import ChartAccount
    from operations.models import ExpenseCategory

    out = []
    with system_access("config import: may the books' set-up be replaced"):
        used = (
            LedgerEntry,
            GLEntry,
            JournalEntry,
            BankTransaction,
            StatementImport,
            Budget,
            PeriodClose,
            InvoiceAccrual,
            OpeningBalance,
            OpeningCorrection,
            BooksStartRequest,
            HistoricCategoryMap,
            FeedConnection,
            BankConnection,
            BankAccountSetup,
            CodingRule,
            ExpenseCategory,
        )
        if any(model.objects.exists() for model in used):
            out.append(
                "The books here are already in use (bank accounts, coding rules, expense lines, "
                "entries, budgets or closed months)."
            )
        setup = AccountingSetup.objects.filter(pk=1).first()
        changed = (
            ChartAccount.objects.exclude(updated_by=None).exists()
            or ChartAccount.objects.exclude(merged_into=None).exists()
            or GLCategory.objects.exclude(updated_by=None).exists()
            or (
                setup is not None
                and (
                    setup.updated_by_id is not None
                    or setup.opening_cash_on is not None
                    or setup.opening_cash_cents
                )
            )
            or AuditEvent.objects.filter(action__startswith="chart.").exclude(actor=None).exists()
            or AuditEvent.objects.filter(
                action__in=("books.category_saved", "accounting.setup_saved")
            ).exists()
        )
        if changed:
            out.append(
                "The chart of accounts, the books categories or Accounting setup have already "
                "been changed here."
            )
    return out


# --- Reading the books' structure ----------------------------------------------------------


def collect() -> dict:
    """The books' structure as the file holds it (see the module doc).
    Refused while an account still needs a number: the file names accounts
    by number."""
    from ledger import chart
    from ledger.books.models import BankAccountSetup, CodingRule, Fund, GLCategory
    from ledger.models import AccountingSetup, BankConnectionStatus
    from operations.models import ExpenseCategory

    chart.sync()
    if chart.needs_number():
        raise BooksConfigError(
            "Some accounts in the chart of accounts still need a number. Give each one a number "
            "(Chart of accounts, Needs a number), then export again."
        )
    index = chart._index()
    accounts = [a for a, _depth in chart.tree() if a.number and a.merged_into_id is None]
    exported = {a.pk: a for a in accounts}
    lines = set()
    for c in ExpenseCategory.objects.filter(active=True):
        found = index.get(chart.norm(f"{c.code} {c.name}"))
        if found is not None:
            lines.add(found.pk)

    def number_of(label: str) -> str:
        found = index.get(chart.norm(label))
        if found is None or found.pk not in exported:
            raise BooksConfigError(
                f'"{label}" is not an account of the chart of accounts. Choose an account of the '
                "chart for it, then export again."
            )
        return found.number

    out_accounts = []
    for a in accounts:
        parent = exported.get(a.parent_id)
        out_accounts.append(
            {
                "number": a.number,
                "name": a.name,
                "kind": a.kind,
                "fund": a.fund or "",
                "parent": parent.number if parent is not None else None,
                "active": bool(a.active),
                "expense_line": a.pk in lines,
            }
        )
    known = mapping_keys()
    mapping = {
        key: number_of(label)
        for key, label in sorted(AccountingSetup.get().accounts().items())
        if key in known
    }
    categories = [
        {
            "key": c.key,
            "name": c.name,
            "account": number_of(c.account),
            "kind": c.kind,
            "fund": c.fund or "",
            "exempt_function": bool(c.exempt_function),
            "active": bool(c.active),
        }
        for c in GLCategory.objects.order_by("key")
    ]
    banks = list(
        BankAccountSetup.objects.select_related("connection").exclude(
            connection__status=BankConnectionStatus.DISCONNECTED
        )
    )
    position = {s.connection_id: i for i, s in enumerate(banks)}
    bank_accounts = [
        {
            "name": s.connection.display_name,
            "institution": s.connection.institution_name or "",
            # Display only: carried when it is exactly four digits, else left
            # blank (a connected bank can report another shape).
            "last_four": _export_last_four(s.connection.account_last_four),
            "fund": s.fund,
            "account": number_of(s.gl_account),
            "primary": bool(s.is_primary),
        }
        for s in banks
    ]
    rules = []
    for r in CodingRule.objects.filter(active=True).select_related("category"):
        if not r.category.active:
            continue  # it codes nothing while its category is off
        if r.connection_id is not None and r.connection_id not in position:
            continue  # tied to an account that is no longer in the books
        rules.append(
            {
                "name": r.name,
                "contains": r.contains,
                "sign": r.sign,
                "bank_account": position.get(r.connection_id),
                "min_cents": r.min_cents,
                "max_cents": r.max_cents,
                "category": r.category.key,
                "priority": int(r.priority),
            }
        )
    for a in out_accounts:
        if not chart.stored_name_ok(a["name"]):
            raise BooksConfigError(
                f"Account {a['number']} has a name the file can't carry (over 80 characters or "
                "with a control character). Rename it on Chart of accounts, then export again."
            )
    section = {
        "funds": list(Fund.values),
        "accounts": out_accounts,
        "account_mapping": mapping,
        "categories": categories,
        "bank_accounts": bank_accounts,
        "coding_rules": rules,
    }
    # What one portal exports, another imports (BUG-001): the import's own
    # check, run here, so a file the import would refuse is never made.
    try:
        validate(section)
    except BooksConfigError as exc:
        raise BooksConfigError(
            f"The books' structure can't go in the file as it is ({exc}). Change that on the "
            "books pages (Chart of accounts, Books categories, Bank accounts and funds or "
            "Coding rules), then export again."
        ) from exc
    return section


# --- Checking a file's books section --------------------------------------------------------


def _object(value, keys: tuple[str, ...], where: str) -> dict:
    if not isinstance(value, dict) or set(value) != set(keys):
        raise BooksConfigError(where)
    return value


def _list(value, where: str, limit: int) -> list:
    if not isinstance(value, list) or len(value) > limit:
        raise BooksConfigError(where)
    return value


def _text(value, where: str, max_length: int, *, required: bool = False) -> str:
    if not isinstance(value, str) or len(value) > max_length or "\x00" in value:
        raise BooksConfigError(where)
    if required and not value.strip():
        raise BooksConfigError(where)
    return value


def _flag(value, where: str) -> bool:
    if type(value) is not bool:
        raise BooksConfigError(where)
    return value


def _cents(value, where: str) -> int | None:
    if value is None:
        return None
    if type(value) is not int or abs(value) > MAX_CENTS:
        raise BooksConfigError(where)
    return value


def validate(data) -> dict:
    """Check every field of a file's books section (unknown keys refused):
    numbers unique and well formed, types from the allowed set and agreeing
    with the number, parents in the file, of the same type and never in a
    loop, every fund named in the file's funds and known here, every account
    a category, bank account or mapping line names in the file's chart,
    every coding rule's category and bank account in the file. Returns the
    section; raises :class:`BooksConfigError` naming where."""
    from ledger import chart
    from ledger.books import funds as books_funds
    from ledger.books.models import CategoryKind, Fund, LineSign
    from ledger.models_chart import AccountKind

    data = _object(data, SECTION_KEYS, "the books")
    fund_set: set[str] = set()
    for fund in _list(data["funds"], "the funds", len(Fund.values)):
        if not isinstance(fund, str) or fund not in Fund.values or fund in fund_set:
            raise BooksConfigError("a fund this portal does not know")
        fund_set.add(fund)

    def check_fund(value, where: str, *, required: bool = False) -> str:
        if not isinstance(value, str) or (value and value not in fund_set):
            raise BooksConfigError(f"the fund of {where}")
        if required and not value:
            raise BooksConfigError(f"the fund of {where}")
        return value

    accounts: dict[str, dict] = {}
    for entry in _list(data["accounts"], "the chart of accounts", MAX_ACCOUNTS):
        entry = _object(entry, ACCOUNT_KEYS, "an account")
        number = entry["number"]
        if not isinstance(number, str) or not chart.NUMBER_RE.match(number):
            raise BooksConfigError("an account number")
        if number in accounts:
            raise BooksConfigError(f"account {number} given twice")
        # Any name the portal itself can give an account (BUG-001: an
        # expense line may carry a colon or '#'), not only the chart page's.
        if not chart.stored_name_ok(entry["name"]):
            raise BooksConfigError(f"the name of account {number}")
        if entry["kind"] not in AccountKind.values or chart.kind_of_number(number) != entry["kind"]:
            raise BooksConfigError(f"the type of account {number}")
        check_fund(entry["fund"], f"account {number}")
        if entry["parent"] is not None and not isinstance(entry["parent"], str):
            raise BooksConfigError(f"the parent of account {number}")
        _flag(entry["active"], f"account {number}")
        if _flag(entry["expense_line"], f"account {number}") and (
            entry["kind"] != AccountKind.EXPENSE or not entry["active"]
        ):
            raise BooksConfigError(f"the expense line of account {number}")
        accounts[number] = entry
    for number, entry in accounts.items():
        parent = entry["parent"]
        if parent is None:
            continue
        if parent not in accounts:
            raise BooksConfigError(f"the parent of account {number}, which is not in the file")
        if accounts[parent]["kind"] != entry["kind"]:
            raise BooksConfigError(f"the parent of account {number}, of another type")
        if entry["active"] and not accounts[parent]["active"]:
            raise BooksConfigError(f"the parent of account {number}, which is retired")
    for number in accounts:
        seen, at = set(), number
        while at is not None:
            if at in seen:
                raise BooksConfigError(f"accounts that sit under each other (account {number})")
            seen.add(at)
            at = accounts[at]["parent"]

    def account_of(value, where: str, *, kinds=None) -> dict:
        if not isinstance(value, str) or value not in accounts:
            raise BooksConfigError(f"{where}: an account that is not in the file")
        account = accounts[value]
        if not account["active"] or (kinds and account["kind"] not in kinds):
            raise BooksConfigError(f"{where}: account {value}")
        return account

    mapping = data["account_mapping"]
    known = mapping_keys()
    if not isinstance(mapping, dict) or len(mapping) > len(known):
        raise BooksConfigError("the account mapping")
    for key, number in mapping.items():
        if key not in known:
            raise BooksConfigError("a line of the account mapping this portal does not know")
        account_of(number, "the account mapping")

    categories: dict[str, dict] = {}
    for entry in _list(data["categories"], "the books categories", MAX_CATEGORIES):
        entry = _object(entry, CATEGORY_KEYS, "a books category")
        key = entry["key"]
        if not isinstance(key, str) or not _KEY_RE.match(key) or key in categories:
            raise BooksConfigError("a books category's key")
        _text(entry["name"], f"the name of category {key}", 80, required=True)
        if entry["kind"] not in CategoryKind.values:
            raise BooksConfigError(f"the type of category {key}")
        check_fund(entry["fund"], f"category {key}")
        _flag(entry["exempt_function"], f"category {key}")
        _flag(entry["active"], f"category {key}")
        number = entry["account"]
        if not isinstance(number, str) or number not in accounts:
            raise BooksConfigError(f"category {key}: an account that is not in the file")
        # A category may name a retired account (the portal lets one be
        # pointed at it, BUG-001): it is kept as the file has it.
        if (
            entry["kind"] == CategoryKind.TRANSFER
            and accounts[number]["kind"] != AccountKind.EQUITY
        ):
            raise BooksConfigError(f"category {key}: a transfer needs a fund-balance account")
        categories[key] = entry

    banks = _list(data["bank_accounts"], "the bank accounts", MAX_BANK_ACCOUNTS)
    primaries = 0
    for i, entry in enumerate(banks, start=1):
        where = f"bank account {i}"
        entry = _object(entry, BANK_KEYS, where)
        _text(entry["name"], where, 80, required=True)
        _text(entry["institution"], where, 80)
        last_four = _text(entry["last_four"], where, 4)
        if last_four and not _LAST_FOUR_RE.match(last_four):
            raise BooksConfigError(f"{where}: only the last four digits of an account number")
        fund = check_fund(entry["fund"], where, required=True)
        # Its chart account may be kept in another fund: the portal allows it
        # (Bank accounts and funds), so the file carries it (BUG-001).
        account_of(entry["account"], where, kinds=(AccountKind.ASSET,))
        if _flag(entry["primary"], where):
            primaries += 1
            if fund != Fund.OPERATING:
                raise BooksConfigError(f"{where}: the primary account is an operating account")
    if primaries > 1:
        raise BooksConfigError("the bank accounts: more than one primary account")

    for i, entry in enumerate(_list(data["coding_rules"], "the coding rules", MAX_RULES), 1):
        where = f"coding rule {i}"
        entry = _object(entry, RULE_KEYS, where)
        _text(entry["name"], where, 80)
        contains = _text(entry["contains"], where, 80)
        if len(" ".join(contains.split())) < 3:
            raise BooksConfigError(where)
        if entry["sign"] not in LineSign.values:
            raise BooksConfigError(where)
        index = entry["bank_account"]
        if index is not None and (type(index) is not int or not 0 <= index < len(banks)):
            raise BooksConfigError(f"{where}: a bank account that is not in the file")
        low = _cents(entry["min_cents"], where)
        high = _cents(entry["max_cents"], where)
        if low is not None and high is not None and low > high:
            raise BooksConfigError(where)
        key = entry["category"]
        if not isinstance(key, str) or key not in categories:
            raise BooksConfigError(f"{where}: a category that is not in the file")
        category = categories[key]
        if not category["active"] or key in books_funds.RESERVED_CATEGORIES:
            raise BooksConfigError(f"{where}: category {key}")
        if category["kind"] == CategoryKind.TRANSFER and entry["sign"] == LineSign.ANY:
            raise BooksConfigError(f"{where}: a transfer rule says money in or money out")
        priority = entry["priority"]
        if type(priority) is not int or not 0 <= priority <= 999:
            raise BooksConfigError(where)
    return data


# --- Import ---------------------------------------------------------------------------------


@dataclass
class BooksImport:
    accounts: int = 0  # accounts added or changed
    categories: int = 0  # categories added or changed
    bank_accounts: int = 0
    coding_rules: int = 0
    retired: int = 0  # standard accounts the file doesn't have (or retired there)
    left_in_use: int = 0  # could not be retired here (named on the chart page)


def apply(books: dict, *, actor, request=None) -> BooksImport:
    """Lay a checked books section over this install's standard set-up,
    through the owning services. Runs inside the caller's transaction; any
    refusal raises :class:`BooksConfigError` with the service's words."""
    from ledger import chart
    from ledger.accounting import AccountingError
    from ledger.bankfeeds.base import BankFeedError
    from ledger.books.funds import BooksError
    from operations.services import OperationsError

    require(actor, "books.manage")
    found = problems()
    if found:
        raise BooksConfigError(" ".join(found))
    try:
        return _apply(books, actor=actor, request=request)
    except (chart.ChartError, BooksError, AccountingError, BankFeedError, OperationsError) as exc:
        raise BooksConfigError(str(exc)) from exc


def _apply(books: dict, *, actor, request) -> BooksImport:
    from ledger import chart
    from ledger.accounting import save_setup
    from ledger.bankfeeds.services import add_file_account
    from ledger.books import coding, funds, periods
    from ledger.books.models import GLCategory
    from ledger.models import AccountingSetup
    from ledger.models_chart import ChartAccount

    result = BooksImport()
    periods.lock_books()  # before the chart's lock, as everywhere
    chart.sync()  # the standard chart, when no page has made it yet
    entries = books["accounts"]
    by_number: dict[str, ChartAccount] = {}
    changed: set[int] = set()
    # 1. Each account, by number: changed to the file's, or added.
    for e in entries:
        account = ChartAccount.objects.filter(number=e["number"]).first()
        if account is None:
            account = chart.add(
                number=e["number"],
                name=e["name"],
                kind=e["kind"],
                fund=e["fund"],
                stored_name=True,
                actor=actor,
                request=request,
            )
            changed.add(account.pk)
        elif (account.name, account.kind, account.fund) != (e["name"], e["kind"], e["fund"]):
            account = chart.update(
                account,
                number=e["number"],
                name=e["name"],
                kind=e["kind"],
                fund=e["fund"],
                parent=account.parent,
                stored_name=True,
                actor=actor,
                request=request,
            )
            changed.add(account.pk)
        by_number[e["number"]] = account
    # 2. Parents: first off where they differ, then the file's (no loop
    # can form on the way: the file has none, and only its edges are added).
    moving = []
    for e in entries:
        account = ChartAccount.objects.get(pk=by_number[e["number"]].pk)
        want = by_number[e["parent"]].pk if e["parent"] else None
        if account.parent_id == want:
            continue
        moving.append((account.pk, want))
        changed.add(account.pk)
        if account.parent_id is not None:
            chart.update(
                account,
                number=account.number,
                name=account.name,
                parent=None,
                actor=actor,
                request=request,
            )
    for pk, want in moving:
        if want is not None:
            account = ChartAccount.objects.get(pk=pk)
            chart.update(
                account,
                number=account.number,
                name=account.name,
                parent=ChartAccount.objects.get(pk=want),
                actor=actor,
                request=request,
            )
    result.accounts = len(changed)
    # 3. Expense lines (invoices and budget lines choose them).
    for e in entries:
        if e["expense_line"]:
            chart.use_for_expenses(
                ChartAccount.objects.get(pk=by_number[e["number"]].pk),
                actor=actor,
                request=request,
            )

    def label(number: str) -> str:
        return ChartAccount.objects.get(pk=by_number[number].pk).label

    # 4. The account mapping (the books' start and opening cash stay this
    # install's own: not in the file).
    setup = AccountingSetup.get()
    mapping = books["account_mapping"]
    current = setup.accounts()
    if any(current.get(key) != label(number) for key, number in mapping.items()):
        save_setup(
            gl_accounts="\n".join(
                f"{key} = {label(number)}" for key, number in sorted(mapping.items())
            ),
            opening_cash_cents=setup.opening_cash_cents,
            opening_cash_on=setup.opening_cash_on,
            actor=actor,
            request=request,
        )
    # 5. Retire what the file has retired, and every standard account it
    # doesn't have (never deleted), the accounts under one first. Before the
    # categories, bank accounts and rules (BUG-001): retiring an account
    # turns its categories off, and the file may keep one on (as its portal
    # allows). One the chart refuses to retire (still used) stays and is
    # counted.
    in_file = {by_number[e["number"]].pk: e for e in entries}
    todo = {
        a.pk: a
        for a in ChartAccount.objects.filter(active=True, merged_into=None, fixed=False)
        if a.pk not in in_file or not in_file[a.pk]["active"]
    }
    while todo:
        ready = [a for a in todo.values() if not any(c.parent_id == a.pk for c in todo.values())]
        if not ready:
            result.left_in_use += len(todo)
            break
        for a in ready:
            try:
                chart.retire(a, actor=actor, request=request)
                result.retired += 1
            except chart.ChartError:
                result.left_in_use += 1
            del todo[a.pk]
    # 6. Categories, by key.
    categories: dict[str, GLCategory] = {}
    for e in books["categories"]:
        existing = GLCategory.objects.filter(key=e["key"]).first()
        wanted = (
            e["name"],
            label(e["account"]),
            e["kind"],
            e["fund"],
            e["exempt_function"],
            e["active"],
        )
        if existing is None or wanted != (
            existing.name,
            existing.account,
            existing.kind,
            existing.fund,
            existing.exempt_function,
            existing.active,
        ):
            existing = funds.save_category(
                name=e["name"],
                account=label(e["account"]),
                kind=e["kind"],
                fund=e["fund"],
                exempt_function=e["exempt_function"],
                active=e["active"],
                category=existing,
                key=e["key"],
                actor=actor,
                request=request,
            )
            result.categories += 1
        categories[e["key"]] = existing
    # 7. Bank accounts: statement-file accounts, never a bank connection.
    connections = []
    for e in books["bank_accounts"]:
        conn = add_file_account(
            display_name=e["name"],
            institution_name=e["institution"],
            last_four_digits=e["last_four"],
            actor=actor,
            request=request,
        )
        funds.save_account(
            conn,
            fund=e["fund"],
            gl_account=label(e["account"]),
            is_primary=e["primary"],
            opening_balance_cents=None,
            actor=actor,
            request=request,
        )
        connections.append(conn)
        result.bank_accounts += 1
    # 8. Coding rules (nothing to apply them to yet).
    for e in books["coding_rules"]:
        index = e["bank_account"]
        coding.save_rule(
            name=e["name"],
            contains=e["contains"],
            category=categories[e["category"]],
            sign=e["sign"],
            connection=connections[index] if index is not None else None,
            min_cents=e["min_cents"],
            max_cents=e["max_cents"],
            priority=e["priority"],
            apply_now=False,
            actor=actor,
            request=request,
        )
        result.coding_rules += 1
    return result
