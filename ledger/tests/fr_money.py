"""Full review 1228, reviewer 2: shared helpers. Fictional data only."""

import datetime
import re
from types import SimpleNamespace

from django.utils import timezone

from community import services as community
from core.money import format_cents
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import allocation, collection_policy, letters, statement_email
from ledger import services as ledger
from ledger.models import BankConnection, LedgerEntry
from payments import bank_status, checkout, pay_codes
from payments.tests.test_lr_kit import D, account, at  # noqa: F401


def rules(**kw):
    for k, v in kw.items():
        community.set_rule(
            key=k.replace("__", "."), value=str(v), citation="Resolution 1", actor=SYSTEM
        )


def entries(lot, **kw):
    with system_access("t"):
        return list(LedgerEntry.objects.filter(lot=lot, **kw).order_by("id"))


def pdf_text(data):
    from core.tests.pdftext import pdf_text as _t

    return " ".join(_t(data).split())


def surfaces(lot):
    """Every place that says what the home owes today."""
    today = timezone.localdate()
    acc = account(lot)
    bal = ledger.balance(lot.pk, account=acc.pk)
    out = {
        "balance": bal,
        "amount_due": ledger.amount_due(lot.pk).amount_cents,
        "payable": checkout.payable_cents(lot.pk),
        "pay_code": pay_codes.amount_due(SimpleNamespace(lot_id=lot.pk))[0],
        "on_way": bank_status.all_processing_cents(lot.pk),
        "past_due": ledger.past_due(lot.pk, today, account=acc.pk),
        "reminder": collection_policy.reminder_asks(lot.pk, today),
        "open": sum(c.open_cents for c in allocation.open_charges(lot.pk, account=acc.pk)),
    }
    ml = statement_email.month_line(acc, year=today.year, month=today.month)
    out["month_line"] = ml.to_pay_cents
    out["month_text"] = ml.text
    return out


def statement_text(lot, **kw):
    return pdf_text(letters.statement_pdf(lot, **kw))


def money_in(text):
    return [m for m in re.findall(r"-?\$[0-9,]+\.[0-9]{2}", text)]


def fresh_bank(board):
    BankConnection.objects.update(last_synced_at=timezone.now())
    if not BankConnection.objects.exists():
        BankConnection.objects.create(
            provider="file", display_name="Op", created_by=board, last_synced_at=timezone.now()
        )


def daily(y, m, d, *, board=None):
    """The scheduled jobs of one day, in their order."""
    from ledger import interest, late_fee_auto, payment_plans, special_assessments

    with at(y, m, d, 5, 30):
        special_assessments.post_due()
        if d == 1:
            from ledger import go_live

            if not go_live.period_before_first_charge(y, m):
                ledger.post_monthly_assessments(year=y, month=m, actor=SYSTEM)
        payment_plans.check_plans()
    with at(y, m, d, 7, 47):
        interest.run_monthly()
    with at(y, m, d, 11, 31):
        if board:
            fresh_bank(board)
        late_fee_auto.run()


def fc(c):
    return format_cents(c)


__all__ = [n for n in dir() if not n.startswith("__")]
_ = datetime
