"""Fictional historic data packages for the tests (D129, D130)."""

from __future__ import annotations

from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile

from ledger.historic import package as pk
from ledger.historic import services


def line(month, fund, kind, code, amount, n=1, name=None, description="", ref=None):
    return [
        f"lines:{month}:{fund}:{kind}:{code}:{n}",
        month,
        fund,
        kind,
        code,
        name if name is not None else code.replace("-", " ").title(),
        amount,
        description,
        ref if ref is not None else f"Management company monthly report {month} p.1",
    ]


def balance(month, account, amount, as_of=""):
    return [f"balances:{month}:{account}", month, account, as_of, amount]


def budget_row(fy, month, fund, kind, code, amount, name=None):
    m = "" if month is None else str(month)
    return [
        f"budgets:{fy}:{m or 'annual'}:{fund}:{kind}:{code}",
        str(fy),
        m,
        fund,
        kind,
        code,
        name or code.replace("-", " ").title(),
        amount,
    ]


def collection(month, total, billed, paid, assessment, prepaid, prepaid_homes, owed):
    return [
        f"collections:{month}",
        month,
        total,
        billed,
        paid,
        assessment,
        prepaid,
        prepaid_homes,
        owed,
    ]


def recon(month, fund, item, amount, n=1, description="", ref=None):
    """A reconciling item (format v2, D139); ``amount`` signed."""
    return [
        f"reconciling:{month}:{fund}:{item}:{n}",
        month,
        fund,
        item,
        amount,
        description,
        ref if ref is not None else f"Management company monthly report {month} p.2",
    ]


def quarter(months=("2026-07", "2026-08", "2026-09"), lawn="1000.00"):
    """Three consistent months: assessments in, lawn care out, a transfer to
    the reserve, month-end balances that carry on."""
    lines, balances = [], []
    op, rs = 1000000, 2000000  # cents: $10,000 and $20,000 before the first month
    for m in months:
        lines += [
            line(m, "operating", "income", "assessments", "6600.00"),
            line(m, "operating", "expense", "lawn-care", lawn),
            line(m, "operating", "transfer_out", "reserve-transfer", "500.00", ref=f"T{m}"),
            line(m, "reserve", "transfer_in", "reserve-transfer", "500.00", ref=f"T{m}"),
        ]
        op += 660000 - pk.parse_cents(lawn) - 50000
        rs += 50000
        balances += [
            balance(m, "operating", pk.cents_text(op)),
            balance(m, "reserve", pk.cents_text(rs)),
        ]
    return {"lines": lines, "balances": balances}


def zip_file(tables, start, end, name="historic.zip"):
    data = services.build_zip(tables, start=start, end=end)
    return SimpleUploadedFile(name, data, content_type="application/zip")


def clean_scan():
    return mock.patch("ledger.historic.services.scan", return_value=("clean", "test"))


def upload(tables, start, end, actor):
    with clean_scan():
        return services.upload(zip_file(tables, start, end), actor=actor)


def map_all(record, actor):
    view = services.preview(record)
    for c in view.categories:
        if not c["account"]:
            account = c["suggested"] or c["choices"][0]
            services.save_mapping(side=c["side"], code=c["code"], account=account, actor=actor)


def import_package(tables, start, end, actor):
    record = upload(tables, start, end, actor)
    map_all(record, actor)
    view = services.preview(record)
    return services.commit(record, expect=view.fingerprint(), actor=actor)
