"""Fictional demo data for 0.49.0 (D105, D106, D115), added to the oak_creek
dataset after the books and finance options: a few things the anomaly
checks flag (an invoice entered twice under a re-typed number, a round
amount just under the approval limit, a vendor's remit-to address changed,
a large goodwill credit), the checks run once so the walkthrough shows the
findings, and a board minimum for the reserve. All names and figures are
made up."""

from __future__ import annotations

import datetime

from django.utils import timezone

from core.scoping import system_access

DEMO = "DEMO - replace"


def seed() -> str:
    from community import demo
    from community.models import BoardSeat, Lot
    from community.rules import rule
    from core import conflicts
    from ledger import anomalies, reserve_minimum
    from ledger import services as ledger
    from operations import services as ops
    from operations.models import ExpenseCategory, Vendor

    with system_access("demo anomalies"):
        board = [s.person.user for s in BoardSeat.objects.active().select_related("person__user")]
        board = [u for u in board if u is not None]
        lots = list(Lot.objects.order_by("number"))
    if len(board) < 2 or not lots:
        return "Anomaly demo skipped (needs two board logins)."
    demo.default_feature(anomalies.FEATURE)  # the board's choice wins (D-RESEED)
    vendor = Vendor.objects.filter(active=True).order_by("id").first()
    category = ExpenseCategory.objects.filter(active=True).order_by("id").first()
    today = timezone.localdate()
    if vendor and category:
        ops.save_vendor(
            vendor=vendor,
            name=vendor.name,
            address=(vendor.address or "") + "\nSuite 200 (demo: changed remit-to)",
            actor=board[0],
        )
        for number, days in (("DEMO-4471", 6), ("DEMO 04471", 2)):
            ops.create_invoice(
                vendor=vendor,
                number=number,
                invoice_date=today - datetime.timedelta(days=days),
                amount_cents=86250,
                category=category,
                description="Fictional demo invoice entered twice",
                actor=board[1],
            )
        limit = rule("invoice.dual_approval_cents") or 50000
        ops.create_invoice(
            vendor=vendor,
            number="DEMO-4490",
            invoice_date=today - datetime.timedelta(days=1),
            amount_cents=limit - 100,
            category=category,
            description="Fictional demo invoice just under the approval limit",
            actor=board[1],
        )
    lot = next((x for x in lots[10:] if not conflicts.own_matter(board[1], x)), None)
    if lot is not None:
        ledger.post_credit(
            lot=lot, amount_cents=40000, description="Goodwill credit (demo)", actor=board[1]
        )
    anomalies.run()
    if reserve_minimum.current() is None:
        reserve_minimum.adopt(
            amount_cents=15000000,
            resolution_ref="Resolution 2026-11 (demo)",
            effective_on=today.replace(month=1, day=1),
            actor=board[0],
        )
    return "Anomaly checks demo data created (findings to review, a reserve minimum)."
