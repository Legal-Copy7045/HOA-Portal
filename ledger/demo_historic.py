"""Fictional historic data for the demo community (D129, D130): the three years
before its books start, as a management company's monthly reports would give
them, built as an exchange-format v2 package (accrual basis) and imported through the same
services the page uses (as SYSTEM). Run by ``seed_demo`` (oak_creek) after
the demo books, so the walkthrough shows Historic data, Where our money
stands and Finance insights with both layers.

Every figure is invented: seasonal lawn care and snow removal, insurance each
January, a monthly transfer to the reserve, reserve interest, a pond repair
paid from the reserve, a few one-off initiation fees. The last month's
closing balances equal the demo books' opening balances, so the go-live
check passes.
"""

from __future__ import annotations

import datetime

from core.policy import SYSTEM

SOURCE = "Example Property Management (demo) monthly report"
DUES = {0: 4200, 1: 4350, 2: 4500}  # cents per home per month, by year of the three
HOMES = 44
MAPPING = {
    ("income", "assessments"): "4000 Assessment income",
    ("income", "initiation-fees"): "4910 Other owner charges",
    ("income", "interest"): "4500 Interest income",
    ("expense", "lawn-care"): "5200 Landscaping",
    ("expense", "snow-removal"): "5700 Snow removal",
    ("expense", "insurance"): "5300 Insurance",
    ("expense", "management"): "5500 Management",
    ("expense", "utilities"): "5600 Utilities",
    ("expense", "admin-fees"): "6100 Bank fees",
    ("expense", "pond-repair"): "5100 Pond and stormwater",
}
SNOW = {1: 60000, 2: 80000, 3: 25000, 12: 40000}
LAWN_MONTHS = range(4, 11)
INITIATION = {"2022-05", "2023-03", "2023-09", "2024-07"}
POND = {"2023-06": 850000}


def _c(cents: int) -> str:
    from ledger.historic.package import cents_text

    return cents_text(cents)


def _rows(first: datetime.date):
    """Lines, budgets and collections for 36 months from ``first`` (cents),
    and each month's net movement per fund."""
    from ledger.historic.package import month_key, next_month

    lines, budgets, collections, nets = [], [], [], []
    day = first
    for i in range(36):
        key = month_key(day)
        year = i // 12
        grow = 100 + 3 * year  # costs rise 3% a year

        def add(fund, kind, code, name, cents, n=1, desc="", key=key):
            lines.append(
                [
                    f"lines:{key}:{fund}:{kind}:{code}:{n}",
                    key,
                    fund,
                    kind,
                    code,
                    name,
                    _c(cents),
                    desc,
                    f"{SOURCE} {key} p.{2 if kind == 'expense' else 1}",
                ]
            )
            return cents

        op = rs = 0
        op += add("operating", "income", "assessments", "Assessments", DUES[year] * HOMES)
        if key in INITIATION:
            op += add("operating", "income", "initiation-fees", "Initiation fee", 50000)
        if day.month in LAWN_MONTHS:
            op -= add("operating", "expense", "lawn-care", "Lawn care", 95000 * grow // 100)
        if day.month in SNOW:
            op -= add(
                "operating",
                "expense",
                "snow-removal",
                "Snow removal",
                SNOW[day.month] * grow // 100,
            )
        if day.month == 1:
            op -= add("operating", "expense", "insurance", "Insurance", 330000 * grow // 100)
        op -= add("operating", "expense", "management", "Management fee", 30000)
        op -= add(
            "operating",
            "expense",
            "utilities",
            "Utilities",
            (9000 + (3000 if day.month in (6, 7, 8) else 0)) * grow // 100,
        )
        op -= add("operating", "expense", "admin-fees", "Bank and admin fees", 2500)
        ref = f"{SOURCE} {key} p.4 (transfer)"
        for fund, kind in (("operating", "transfer_out"), ("reserve", "transfer_in")):
            lines.append(
                [
                    f"lines:{key}:{fund}:{kind}:reserve-transfer:1",
                    key,
                    fund,
                    kind,
                    "reserve-transfer",
                    "Transfer to reserve",
                    _c(40000),
                    "",
                    ref,
                ]
            )
        op -= 40000
        rs += 40000
        rs += add("reserve", "income", "interest", "Interest", 1200 + 25 * i)
        if key in POND:
            rs -= add("reserve", "expense", "pond-repair", "Pond repair", POND[key])
        paid = HOMES - (1, 3, 2, 4, 2, 1)[i % 6]
        collections.append(
            [
                f"collections:{key}",
                key,
                str(HOMES),
                str(HOMES),
                str(paid),
                _c(DUES[year]),
                _c(DUES[year] * 2 * 3),
                "3",
                _c(DUES[year] * (HOMES - paid) * 3 // 2),
            ]
        )
        nets.append((key, op, rs))
        if day.month == first.month:
            fy = day.year
            for code, name, annual in (
                ("management", "Management fee", 360000),
                ("utilities", "Utilities", 120000 * grow // 100),
                ("admin-fees", "Bank and admin fees", 30000),
            ):
                budgets.append(
                    [
                        f"budgets:{fy}:annual:operating:expense:{code}",
                        str(fy),
                        "",
                        "operating",
                        "expense",
                        code,
                        name,
                        _c(annual),
                    ]
                )
            budgets.append(
                [
                    f"budgets:{fy}:1:operating:expense:insurance",
                    str(fy),
                    "1",
                    "operating",
                    "expense",
                    "insurance",
                    "Insurance",
                    _c(325000 * grow // 100),
                ]
            )
            budgets.append(
                [
                    f"budgets:{fy}:annual:operating:income:assessments",
                    str(fy),
                    "",
                    "operating",
                    "income",
                    "assessments",
                    "Assessments",
                    _c(DUES[year] * HOMES * 12),
                ]
            )
            for m in LAWN_MONTHS:
                budgets.append(
                    [
                        f"budgets:{fy}:{m}:operating:expense:lawn-care",
                        str(fy),
                        str(m),
                        "operating",
                        "expense",
                        "lawn-care",
                        "Lawn care",
                        _c(90000 * grow // 100),
                    ]
                )
            for m, cents in SNOW.items():
                budgets.append(
                    [
                        f"budgets:{fy}:{m}:operating:expense:snow-removal",
                        str(fy),
                        str(m),
                        "operating",
                        "expense",
                        "snow-removal",
                        "Snow removal",
                        _c(cents * grow // 100),
                    ]
                )
        day = next_month(day)
    return lines, budgets, collections, nets


def package_bytes(go_live: datetime.date, opening: dict[str, int]) -> tuple[bytes, str, str]:
    """The demo package for the 36 months before ``go_live`` whose last
    month closes at ``opening`` (cents per fund)."""
    from ledger.historic import package as pk
    from ledger.historic import services

    first = go_live.replace(year=go_live.year - 3)
    lines, budgets, collections, nets = _rows(first)
    op = opening["operating"] - sum(n[1] for n in nets)
    rs = opening["reserve"] - sum(n[2] for n in nets)
    balances = []
    for key, d_op, d_rs in nets:
        op += d_op
        rs += d_rs
        last_day = pk.next_month(pk.parse_month(key)) - datetime.timedelta(days=1)
        for account, cents in (("operating", op), ("reserve", rs)):
            balances.append(
                [f"balances:{key}:{account}", key, account, last_day.isoformat(), _c(cents)]
            )
    start, end = nets[0][0], nets[-1][0]
    data = services.build_zip(
        {"lines": lines, "balances": balances, "budgets": budgets, "collections": collections},
        start=start,
        end=end,
        association="Oak Creek Farms (demo)",
        source="Example Property Management (demo) monthly financial reports",
        generated_by="demo seed",
    )
    return data, start, end


def seed() -> dict:
    from django.core.files.uploadedfile import SimpleUploadedFile

    from ledger import insights
    from ledger.books import funds
    from ledger.historic import services
    from ledger.historic.models import HistoricBatch
    from operations.models import ExpenseCategory

    if HistoricBatch.objects.exists():
        return {"skipped": True}
    go_live = funds.first_month()
    if go_live is None:
        return {"skipped": True}
    opening = {"operating": 0, "reserve": 0}
    for setup in funds.accounts():
        opening[setup.fund] += setup.opening_balance_cents or 0
    # The demo's expense categories (seed_demo_operations makes most of them).
    for (side, _code), account in MAPPING.items():
        code, _sp, label = account.partition(" ")
        if side == "expense" and code.startswith("5"):
            ExpenseCategory.objects.get_or_create(code=code, defaults={"name": label})
    data, start, end = package_bytes(go_live, opening)
    name = f"historic-{start}-{end}.zip"
    # Checked and scanned like any upload (the POC runs ClamAV).
    record = services.upload(
        SimpleUploadedFile(name, data, content_type="application/zip"), actor=SYSTEM
    )
    if not services.scan_ok(record):
        return {"skipped": "the malware check did not pass"}
    for (side, code), account in MAPPING.items():
        services.save_mapping(side=side, code=code, account=account, actor=SYSTEM)
    view = services.preview(record)
    batch = services.commit(record, expect=view.fingerprint(), actor=SYSTEM)
    insights.set_one_off("4910 Other owner charges", True, actor=SYSTEM)
    return {"rows": batch.counts.get("new", 0), "period": f"{start} to {end}"}
