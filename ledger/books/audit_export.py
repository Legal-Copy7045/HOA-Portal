"""The financial audit export (D105): everything an accountant or auditor
asks for, for any fiscal year or date range, in one signed .zip.

Built by the worker (``ledger.tasks.build_audit_export``) after a board
member or the auditor asks (``books.audit_export``); stored privately under a
random key; streamed only through the app after the permission check; every
request, build and download audited with counts only. It reuses the
year-end package (D71, ``ledger.books.package``): its files for the journal,
reconciliations, bank lines, owner subledger, disbursements, invoices with
their approvals and the approval trail, its manifest format and its
HMAC-SHA256 signature (``BOOKS_PACKAGE_KEY``), so ``manage.py
verify_books_package`` and ``package.verify`` check an audit export too.

Added for the auditor: the general ledger detail by account with running
balances, the trial balance per fund, the AR subledger aging per ownership
account, Stripe payouts and the bank lines they were matched to, the reserve
fund's activity, journal adjustments and reversals with their reasons, the
audit-log extract for financial events, and an index of supporting
documents (invoices, contracts, receipts, financial documents) with their
SHA-256. Owners appear only by address, lot number and account number; board
members, managers and other staff by name; any other login by number.
"""

from __future__ import annotations

import datetime
import hashlib
import io
import json
import zipfile
from collections import defaultdict

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from core import pdf
from core.money import format_cents
from core.policy import SYSTEM, require
from core.scoping import internal, system_access
from ledger.books import funds, journal, package, periods, statements
from ledger.books.package import _c, _csv, _d
from ledger.models import AuditExport, AuditExportResult

FORMAT = "hoa-audit-export-v1"
MAX_DAYS = 3 * 366
# Payment methods that moved no money, taken back.
NO_CASH_UNDONE = {
    "credit": "Credit undone (no cash)",
    "less": "Rest of a bill owed again (no cash)",
}
FINANCIAL_PREFIXES = (
    "ledger.",
    "books.",
    "invoice.",
    "payments.",
    "disbursement.",
    "vendor.",
    "vendor_check",
    "reimbursement.",
    "special_assessment",
    "payment_plan",
    "interest.",
    "legal.",
    "budget.",
    "reserves.",
    "contract.",
    "anomaly.",
    "bank_feed.",
)


class AuditExportError(ValueError):
    pass


class _StaffWho:
    """Names for people who act for the association (anyone who ever held a
    board seat or a staff role); any other login is a number only."""

    def __init__(self):
        from community.models import BoardSeat, Person, RoleAssignment

        with system_access("audit export: staff names"):
            staff = set(BoardSeat.objects.values_list("person_id", flat=True))
            staff |= set(RoleAssignment.objects.values_list("person_id", flat=True))
            self._names = dict(
                Person.objects.filter(pk__in=staff, user__isnull=False).values_list(
                    "user_id", "display_name"
                )
            )

    def __call__(self, user_id) -> str:
        if user_id is None:
            return "Automatic (portal)"
        return self._names.get(user_id, f"Login #{user_id}")


# --- Requesting -----------------------------------------------------------------------------


def period_label(start: datetime.date, end: datetime.date) -> str:
    for fy in range(start.year - 1, start.year + 2):
        if periods.year_bounds(fy) == (start, end):
            return f"FY{fy}"
    return f"{start.isoformat()} to {end.isoformat()}"


def check_period(start: datetime.date, end: datetime.date) -> None:
    if end < start:
        raise AuditExportError("The end date is before the start date.")
    if end > timezone.localdate():
        raise AuditExportError("The period cannot end in the future.")
    if (end - start).days > MAX_DAYS:
        raise AuditExportError("Choose at most three years.")


def request_export(start, end, *, actor, request=None) -> AuditExport:
    """Ask for an export; the worker builds it."""
    require(actor, "books.audit_export")
    if actor is SYSTEM:
        raise AuditExportError("A board member or the auditor asks for an audit export.")
    check_period(start, end)
    export = AuditExport.objects.create(
        starts_on=start, ends_on=end, label=period_label(start, end), requested_by=actor
    )
    record_event(
        "books.audit_export_requested",
        actor=actor,
        request=request,
        target=export,
        metadata={"starts_on": start.isoformat(), "ends_on": end.isoformat()},
    )

    def queue():
        from ledger.tasks import build_audit_export

        build_audit_export.defer(export_id=export.pk)

    transaction.on_commit(queue)
    return export


def status(export: AuditExport) -> str:
    result = getattr(export, "result", None)
    if result is None:
        return "building"
    return "ready" if result.ok else "failed"


# --- The files ------------------------------------------------------------------------------


def _gl_files(start, end, basis: str = "modified_cash") -> dict[str, bytes]:
    """General ledger detail by account (running balance) and the trial
    balance per fund, on ``basis`` (D138)."""
    opening = journal.balances_as_of(start - datetime.timedelta(days=1), basis)
    lines = journal.with_interfund(journal.journal(max(start, _first() or start), end, basis))
    started = funds.books_start()
    if started is not None and start <= started <= end:
        # The books start inside the range: their opening balances are in it.
        lines = [*journal.opening_lines(), *lines]
    by_account: dict = defaultdict(list)
    for line in lines:
        by_account[(line.fund, line.account)].append(line)
    keys = sorted(set(by_account) | set(opening.net))
    detail, trial = [], []
    for fund, account in keys:
        running = opening.net.get((fund, account), 0)
        label = funds.FUND_LABELS.get(fund, fund)
        detail.append(
            [label, account, start.isoformat(), "", "Opening balance", "", "", "", _c(running)]
        )
        debits = credits = 0
        for line in sorted(by_account.get((fund, account), []), key=lambda x: (x.date, x.pair)):
            running += line.debit - line.credit
            debits += line.debit
            credits += line.credit
            detail.append(
                [
                    label,
                    account,
                    line.date.isoformat(),
                    f"{line.journal} {line.ref}",
                    line.memo,
                    line.lot_number,
                    _c(line.debit) if line.debit else "",
                    _c(line.credit) if line.credit else "",
                    _c(running),
                ]
            )
        kind = opening.kinds.get(account) or (
            by_account[(fund, account)][0].account_kind if by_account.get((fund, account)) else ""
        )
        trial.append(
            [
                label,
                account,
                kind,
                _c(opening.net.get((fund, account), 0)),
                _c(debits),
                _c(credits),
                _c(running),
                _c(running) if running > 0 else "",
                _c(-running) if running < 0 else "",
            ]
        )
    totals = defaultdict(int)
    for row_key in keys:
        totals[row_key[0]] += opening.net.get(row_key, 0) + sum(
            x.debit - x.credit for x in by_account.get(row_key, [])
        )
    for fund, total in sorted(totals.items()):
        trial.append(
            [
                funds.FUND_LABELS.get(fund, fund),
                "TOTAL (must be 0.00)",
                "",
                "",
                "",
                "",
                _c(total),
                "",
                "",
            ]
        )
    return {
        "ledger/general-ledger-detail.csv": _csv(
            [
                "Fund",
                "Account",
                "Date",
                "Journal and reference",
                "Memo",
                "Lot",
                "Debit",
                "Credit",
                "Balance",
            ],
            detail,
        ),
        "ledger/trial-balance-by-fund.csv": _csv(
            [
                "Fund",
                "Account",
                "Type",
                "Opening",
                "Debits",
                "Credits",
                "Closing",
                "Debit balance",
                "Credit balance",
            ],
            trial,
        ),
    }


def _first():
    start = funds.books_start()
    return start + datetime.timedelta(days=1) if start else None


def _aging(end) -> bytes:
    from community.models import Account, home_sort_key
    from ledger.services import BUCKETS, aging, balance

    rows = []
    with system_access("audit export: aging"):
        accounts = sorted(
            Account.objects.select_related("lot"), key=lambda a: (home_sort_key(a.lot), a.number)
        )
        for a in accounts:
            b = balance(a.lot_id, end, account=a.pk)
            if not b and a.closed_on and a.closed_on < end:
                continue
            ages = aging(a.lot_id, end, account=a.pk)
            rows.append(
                [a.lot.label, a.lot.number, a.number, "open" if a.closed_on is None else "closed"]
                + [_c(ages[k]) for k in BUCKETS]
                + [_c(b)]
            )
    return _csv(
        [
            "Address",
            "Lot number",
            "Account",
            "Account status",
            "Current",
            "1-30 days",
            "31-60 days",
            "61-90 days",
            "Over 90 days",
            "Balance",
        ],
        rows,
    )


def _payouts(start, end, who) -> bytes:
    from ledger.bankfeeds.matching import active_matches
    from ledger.models import BankTransaction
    from payments.models import StripePayout

    matches = {m.object_id: m for m in active_matches().filter(kind="payout")}
    rows = []
    for p in StripePayout.objects.filter(arrival_date__range=(start, end)).order_by(
        "arrival_date", "id"
    ):
        m = matches.get(p.pk)
        line = (
            BankTransaction.objects.filter(pk=m.transaction_id).select_related("connection").first()
            if m
            else None
        )
        rows.append(
            [
                p.payout_id,
                p.arrival_date.isoformat(),
                p.status,
                _c(p.gross_cents),
                _c(p.refunds_cents),
                _c(p.fees_cents),
                _c(p.other_cents),
                _c(p.amount_cents),
                "yes" if p.adds_up else "NO",
                line.posted_on.isoformat() if line else "",
                line.connection.label if line else "",
                _c(line.amount_cents) if line else "",
                ("matched" if line.amount_cents == p.amount_cents else "AMOUNT DIFFERS")
                if line
                else "NOT MATCHED",
                who(m.confirmed_by_id) if m else "",
            ]
        )
    return _csv(
        [
            "Payout",
            "Arrival",
            "Status",
            "Gross",
            "Refunds",
            "Fees",
            "Other",
            "Net",
            "Adds up",
            "Bank date",
            "Bank account",
            "Bank amount",
            "Match",
            "Matched by",
        ],
        rows,
    )


def _unexplained(start, end) -> bytes:
    from ledger.bankfeeds.matching import active_matches
    from ledger.bankfeeds.services import live_lines
    from ledger.books import coding
    from ledger.books.models import GLEntry

    matched = set(active_matches().values_list("transaction_id", flat=True))
    coded = set(
        GLEntry.objects.filter(reversed_by__isnull=True, reverses__isnull=True).values_list(
            "transaction_id", flat=True
        )
    )
    # Only lines that could be coded (BUG-005): not voided by a reversed
    # import, on an account in the books, after the books' start.
    lines = live_lines().filter(
        posted_on__range=(start, end), connection_id__in=list(coding.books_connection_ids())
    )
    books_start = funds.books_start()
    if books_start is not None:
        lines = lines.filter(posted_on__gt=books_start)
    rows = [
        [t.posted_on.isoformat(), t.connection.label, _c(t.amount_cents), t.description]
        for t in lines.select_related("connection").order_by("posted_on", "id")
        if t.pk not in matched and t.pk not in coded
    ]
    return _csv(["Date", "Bank account", "Amount", "Description"], rows)


def _bank_recs(start, end, who) -> bytes:
    from ledger.models import BankReconciliation

    rows = [
        [
            r.statement_date.isoformat(),
            _c(r.statement_balance_cents),
            _c(r.book_balance_cents),
            _c(r.outstanding_deposits_cents),
            _c(r.outstanding_payments_cents),
            _c(r.difference_cents),
            r.note,
            who(r.reconciled_by_id),
            _d(r.created_at),
        ]
        for r in BankReconciliation.objects.filter(statement_date__range=(start, end)).order_by(
            "statement_date", "id"
        )
    ]
    return _csv(
        [
            "Statement date",
            "Statement balance",
            "Books",
            "Deposits in transit",
            "Payments outstanding",
            "Difference",
            "Note",
            "Reconciled by",
            "When",
        ],
        rows,
    )


def _reserve(start, end) -> bytes:
    r = statements.reserve_activity(start, end)
    rows = [
        ["Opening balance", _c(r["opening"])],
        *([["Balance when the books started", _c(r["brought_in"])]] if r["brought_in"] else []),
        ["Transfers in", _c(r["transfers_in"])],
        ["Income (interest)", _c(r["income"])],
        ["Expenses (replacements)", _c(-r["expenses"])],
        ["Between funds", _c(r["interfund"])],
        ["Other", _c(r["other"])],
        ["Closing balance", _c(r["closing"])],
        ["Adds up", "yes" if r["adds_up"] else "NO"],
    ]
    return _csv(["Reserve fund", "Amount"], rows)


def _adjustments(start, end, who) -> bytes:
    """Credits, reversals, moves and undone codings with their reasons, and
    voided checks."""
    from ledger.books.models import GLEntry
    from ledger.models import DisbursementCheckEvent, EntryKind, LedgerEntry
    from operations.models import InvoicePayment

    rows = []
    with system_access("audit export: adjustments"):
        for e in (
            LedgerEntry.objects.filter(posted_on__range=(start, end))
            .filter(kind__in=[EntryKind.CREDIT, EntryKind.REVERSAL, EntryKind.REFUND])
            .select_related("lot")
            .order_by("posted_on", "id")
        ):
            rows.append(
                [
                    e.posted_on.isoformat(),
                    "Owner ledger",
                    f"L{e.pk}",
                    e.get_kind_display(),
                    _c(e.amount_cents),
                    f"{e.lot.label} (lot {e.lot.number})",
                    f"L{e.reverses_id}"
                    if e.reverses_id
                    else (f"moved from L{e.moved_from_id}" if e.moved_from_id else ""),
                    e.description,
                    who(e.posted_by_id),
                ]
            )
        for e in LedgerEntry.objects.filter(
            posted_on__range=(start, end), moved_from__isnull=False
        ).select_related("lot"):
            rows.append(
                [
                    e.posted_on.isoformat(),
                    "Owner ledger",
                    f"L{e.pk}",
                    "Moved to another account",
                    _c(e.amount_cents),
                    f"{e.lot.label} (lot {e.lot.number})",
                    f"moved from L{e.moved_from_id}",
                    e.description,
                    who(e.posted_by_id),
                ]
            )
    for g in GLEntry.objects.filter(
        posted_on__range=(start, end), reverses__isnull=False
    ).select_related("category"):
        rows.append(
            [
                g.posted_on.isoformat(),
                "Bank coding",
                f"G{g.pk}",
                "Coding undone",
                _c(g.amount_cents),
                g.category.name,
                f"G{g.reverses_id}",
                g.memo,
                who(g.coded_by_id),
            ]
        )
    for p in InvoicePayment.objects.filter(
        paid_on__range=(start, end), amount_cents__lt=0
    ).select_related("invoice"):
        rows.append(
            [
                p.paid_on.isoformat(),
                "Vendor payment",
                f"P{p.pk}",
                NO_CASH_UNDONE.get(p.method, "Payment voided"),
                _c(-p.amount_cents),
                f"Invoice {p.invoice.number}",
                "",
                p.note,
                who(p.recorded_by_id),
            ]
        )
    with system_access("audit export: voided checks"):
        for ev in DisbursementCheckEvent.objects.filter(
            kind="voided", on__range=(start, end)
        ).select_related("check_record"):
            rows.append(
                [
                    ev.on.isoformat(),
                    "Owner check",
                    f"C{ev.check_record_id}",
                    "Check voided",
                    _c(ev.check_record.amount_cents),
                    f"Check {ev.check_record.number}",
                    "",
                    ev.reason,
                    who(ev.recorded_by_id),
                ]
            )
    rows.sort(key=lambda r: (r[0], r[2]))
    return _csv(
        [
            "Date",
            "Book",
            "Reference",
            "What",
            "Amount",
            "Concerning",
            "Corrects",
            "Reason or description",
            "By",
        ],
        rows,
    )


def _audit_log(start, end, who) -> bytes:
    from audit.actions import ACTIONS
    from audit.models import AuditEvent

    rows = []
    q = AuditEvent.objects.filter(
        occurred_at__date__gte=start, occurred_at__date__lte=end
    ).order_by("occurred_at", "id")
    for ev in q.iterator():
        if not ev.action.startswith(FINANCIAL_PREFIXES) and not ev.action.startswith(
            "policy.own_matter"
        ):
            continue
        spec = ACTIONS.get(ev.action)
        rows.append(
            [
                _d(ev.occurred_at),
                ev.action,
                spec.description if spec else "",
                ev.outcome,
                who(ev.actor_id) if ev.actor_id else ev.get_actor_type_display(),
                ev.target_type,
                ev.target_id,
                json.dumps(ev.metadata, sort_keys=True),
            ]
        )
    return _csv(
        [
            "When",
            "Action",
            "What",
            "Outcome",
            "Who",
            "Record type",
            "Record",
            "Details (ids, counts, amounts)",
        ],
        rows,
    )


def _document_index(start, end, docs: list) -> bytes:
    """Supporting files: invoice and claim attachments, contract files and
    the association's financial, contract and insurance documents."""
    from documents.attachments import attachments_for
    from documents.models import DocumentVersion
    from operations.models import Contract, Invoice, InvoicePayment, ReimbursementClaim

    included = {name: hashlib.sha256(data).hexdigest() for name, data in docs}
    rows = []
    invoice_ids = set(
        InvoicePayment.objects.filter(paid_on__range=(start, end)).values_list(
            "invoice_id", flat=True
        )
    )
    invoice_ids |= set(
        Invoice.objects.filter(invoice_date__range=(start, end)).values_list("pk", flat=True)
    )
    for inv in Invoice.objects.filter(pk__in=invoice_ids).select_related("vendor"):
        for att in attachments_for(inv):
            rows.append(
                [
                    "Invoice",
                    f"{inv.vendor.name} {inv.number}",
                    att.original_filename,
                    att.size,
                    att.sha256,
                    _d(att.uploaded_at),
                    att.scan_result,
                    "yes" if att.sha256 in included.values() else "no",
                ]
            )
    for c in (
        Contract.objects.filter(starts_on__lte=end)
        .exclude(ends_on__lt=start)
        .select_related("vendor")
    ):
        for att in attachments_for(c):
            rows.append(
                [
                    "Contract",
                    f"{c.vendor.name}: {c.title}",
                    att.original_filename,
                    att.size,
                    att.sha256,
                    _d(att.uploaded_at),
                    att.scan_result,
                    "no",
                ]
            )
    with system_access("audit export: claims"):
        claims = list(ReimbursementClaim.objects.filter(created_at__date__range=(start, end)))
    for claim in claims:
        for att in attachments_for(claim):
            rows.append(
                [
                    "Reimbursement receipt",
                    f"Claim #{claim.pk}",
                    att.original_filename,
                    att.size,
                    att.sha256,
                    _d(att.uploaded_at),
                    att.scan_result,
                    "no",
                ]
            )
    with system_access("audit export: documents"):
        for v in DocumentVersion.objects.filter(
            document__category__in=["financial", "contracts", "insurance"],
            document__lot__isnull=True,
            uploaded_at__date__lte=end,
        ).select_related("document"):
            rows.append(
                [
                    v.document.get_category_display(),
                    f"{v.document.title} (version {v.number})",
                    v.original_filename,
                    v.size,
                    v.sha256,
                    _d(v.uploaded_at),
                    "",
                    "no",
                ]
            )
    return _csv(
        ["Type", "Record", "File", "Bytes", "SHA-256", "Uploaded", "Scan", "In this export"], rows
    )


def _summary_pdf(export, s, files, skipped) -> bytes:
    bs = s["balance_sheet"]
    p = [
        *pdf.letterhead(),
        ("heading", "Financial audit export"),
        ("small", f"{export.label}: {export.starts_on:%B %-d, %Y} to {export.ends_on:%B %-d, %Y}"),
        ("small", s["basis"]),
        ("normal", ""),
        ("subheading", "At the end of the period"),
        # The shared table grid (D180).
        ("row", pdf.label_values("Total assets", format_cents(bs["total_assets"]))),
        ("row", pdf.label_values("Total liabilities", format_cents(bs["total_liabilities"]))),
        ("row", pdf.label_values("Fund balances", format_cents(bs["total_fund_balance"]))),
        (
            "row",
            pdf.label_values("Income in the period", format_cents(s["income"]["income_total"])),
        ),
        (
            "row",
            pdf.label_values("Expenses in the period", format_cents(s["income"]["expense_total"])),
        ),
        (
            "row",
            pdf.label_values("Owed by homes (aging total)", format_cents(s["aging"]["total"])),
        ),
        ("normal", ""),
        ("subheading", "What is in the export"),
    ]
    p += [("note", pdf.plain(name)) for name in sorted(files)]
    if skipped:
        p += [("normal", ""), ("subheading", "Left out")]
        p += [("note", pdf.plain(f"{x['path']}: {x['reason']}")) for x in skipped]
    p += [
        ("normal", ""),
        (
            "note",
            "manifest.json lists every file's SHA-256 and is signed (HMAC-SHA256); "
            "README.txt says how to check it.",
        ),
    ]
    return pdf.render(p, title=f"Audit export {export.label}")


def _readme(export) -> str:
    return (
        f"Financial audit export, {export.label} ({export.starts_on} to {export.ends_on}).\r\n\r\n"
        "summary/       a PDF summary and the financial statements (PDF and CSV)\r\n"
        "ledger/        general ledger detail by account with running balances, the trial\r\n"
        "               balance per fund (each fund's TOTAL is 0.00)\r\n"
        "journal/       the journal with funds, and in QuickBooks Online layout\r\n"
        "owners/        the owner subledger by home and the aging per ownership account\r\n"
        "               (addresses, lot and account numbers; no owner names)\r\n"
        "invoices/, approvals/, disbursements/  invoices with approvals, payments, checks and\r\n"
        "               who approved what and when\r\n"
        "bank/          every bank line and how it is in the books, the lines not explained,\r\n"
        "               bank reconciliations, Stripe payouts against bank deposits\r\n"
        "reconciliations/  month-end reconciliations, exceptions, closes and reopens\r\n"
        "reserve/       reserve fund activity\r\n"
        "adjustments/   credits, reversals, moves and voided items with their reasons\r\n"
        "audit/         the audit log of financial events (ids, counts and amounts)\r\n"
        "documents/     the supporting files' index with SHA-256, and invoice files\r\n\r\n"
        "Verifying: the same as a year-end package. manifest.json lists every file's\r\n"
        "SHA-256; its hmac_sha256 is HMAC-SHA256(key, the manifest's JSON without hmac_sha256,\r\n"
        "keys sorted, separators ',' and ':'), the key being the server's BOOKS_PACKAGE_KEY.\r\n"
        "Whoever manages the server can check it with the verify_books_package command.\r\n"
    )


@internal("books: audit export")
def build(export: AuditExport) -> AuditExportResult:
    """Build the export (the worker). Never twice for one request."""
    existing = AuditExportResult.objects.filter(export=export).first()
    if existing is not None:
        return existing
    try:
        return _build(export)
    except Exception as exc:
        result = AuditExportResult.objects.create(
            export=export, ok=False, error=type(exc).__name__[:200]
        )
        record_event(
            "books.audit_export_failed", target=export, metadata={"error": type(exc).__name__[:60]}
        )
        return result


def _build(export: AuditExport) -> AuditExportResult:
    start, end = export.starts_on, export.ends_on
    who = _StaffWho()
    period = {
        "kind": "range",
        "key": export.label,
        "label": export.label,
        "start": start,
        "end": end,
        "closed": False,
        "fiscal_year": periods.fiscal_year_of(end),
    }
    s = statements.statement_set(period)
    files: dict[str, bytes] = {}
    files["summary/financial-statements.pdf"] = pdf.render(
        statements.pdf_paragraphs(s), title=f"Financial statements {export.label}"
    )
    files["summary/financial-statements.csv"] = statements.csv_bytes(s)
    files.update(_gl_files(start, end, s["basis_key"]))
    for name, data in package._journal_files(start, end, s["basis_key"]).items():
        files[name] = data
    files.update(
        dict(
            package._reconciliation_files(
                None, who, months=periods.months_between(start, end)
            ).items()
        )
    )
    files["bank/bank-lines.csv"] = package._bank_lines(start, end, who)
    files["bank/unexplained-lines.csv"] = _unexplained(start, end)
    files["bank/bank-reconciliations.csv"] = _bank_recs(start, end, who)
    files["bank/stripe-payouts-and-deposits.csv"] = _payouts(start, end, who)
    files["owners/owner-subledger.csv"] = package._owner_subledger(start, end)
    files["owners/aging-by-account.csv"] = _aging(end)
    files.update(package._disbursement_files(start, end, who))
    invoice_files, docs, skipped = package._invoice_files(start, end, who)
    files.update(invoice_files)
    files["approvals/approval-trail.csv"] = package._approval_trail(start, end, who)
    files["reserve/reserve-fund-activity.csv"] = _reserve(start, end)
    files["adjustments/adjustments-and-reversals.csv"] = _adjustments(start, end, who)
    files["audit/financial-audit-log.csv"] = _audit_log(start, end, who)
    files["documents/index.csv"] = _document_index(start, end, docs)
    for name, data in docs:
        files[name] = data
    files["summary/audit-export-summary.pdf"] = _summary_pdf(export, s, files, skipped)
    files["README.txt"] = _readme(export).encode()
    built_at = timezone.now()
    manifest = {
        "format": FORMAT,
        "period": {"start": start.isoformat(), "end": end.isoformat(), "label": export.label},
        "export_id": export.pk,
        "built_at": built_at.isoformat(),
        "release": getattr(settings, "APP_RELEASE", ""),
        "files": [
            {"path": name, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
            for name, data in sorted(files.items())
        ],
        "skipped": skipped,
    }
    manifest["hmac_sha256"] = package.sign(manifest)
    buf = io.BytesIO()
    stamp = timezone.localtime(built_at).timetuple()[:6]
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in sorted(files.items()):
            archive.writestr(
                zipfile.ZipInfo(name, date_time=stamp), data, compress_type=zipfile.ZIP_DEFLATED
            )
        archive.writestr(
            zipfile.ZipInfo("manifest.json", date_time=stamp),
            json.dumps(manifest, indent=2, sort_keys=True),
            compress_type=zipfile.ZIP_DEFLATED,
        )
    data = buf.getvalue()
    stored = default_storage.save(f"books/audit-exports/{package._random_key()}", ContentFile(data))
    result = AuditExportResult.objects.create(
        export=export,
        ok=True,
        file=stored,
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        manifest=manifest,
        signature=manifest["hmac_sha256"],
        file_count=len(files),
        skipped_count=len(skipped),
        built_at=built_at,
    )
    record_event(
        "books.audit_export_built",
        target=export,
        metadata={
            "files": len(files),
            "documents": len(docs),
            "skipped": len(skipped),
            "days": (end - start).days + 1,
        },
    )
    return result


def open_for_download(export: AuditExport, *, actor, request=None):
    require(actor, "books.audit_export")
    result = getattr(export, "result", None)
    if result is None or not result.ok:
        raise AuditExportError("This export is not ready.")
    try:
        fh = result.file.open("rb")
    except (OSError, ValueError) as exc:
        raise AuditExportError("The stored export could not be read; ask for a new one.") from exc
    record_event(
        "books.audit_export_downloaded",
        actor=actor,
        request=request,
        target=export,
        metadata={"files": result.file_count, "size": result.size},
    )
    return fh
