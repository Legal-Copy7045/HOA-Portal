"""Check numbers across every association check (D77).

The association has one check stock, so a number is used once whatever the
check pays: an owner refund or surplus share (``DisbursementCheck``, D52) or
a vendor invoice or expense reimbursement (``operations.VendorCheck``).
Each table keeps its own unique constraint; this module checks both, under
the same advisory lock the disbursement checks use, so two people recording
checks at once cannot take one number twice.
"""

from __future__ import annotations

import re

from django.db import connection

from core.scoping import system_access

CHECK_LOCK = (5_520_002, 0)  # the same as ledger.disbursements._CHECK_LOCK
_NUMBER = re.compile(r"^[0-9]{1,12}$")


def lock() -> None:
    """Take the check-number lock for this transaction."""
    with connection.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(%s, %s)", list(CHECK_LOCK))


def taken(numbers) -> set[str]:
    """The numbers among ``numbers`` already on any association check."""
    from ledger.models import DisbursementCheck
    from operations.models import VendorCheck

    numbers = [str(n) for n in numbers]
    with system_access("check numbers in use"):
        used = set(
            DisbursementCheck.objects.filter(number__in=numbers).values_list("number", flat=True)
        )
    used |= set(VendorCheck.objects.filter(number__in=numbers).values_list("number", flat=True))
    return used


def bank_line_used(line) -> bool:
    """True when this bank line already cleared an association check of
    either kind: one payment out of the bank clears one check. Read under
    ``lock``."""
    from ledger.models import DisbursementCheckEvent
    from operations.models import VendorCheckEvent

    with system_access("bank lines that cleared a check"):
        return (
            DisbursementCheckEvent.objects.filter(bank_transaction_id=line.pk).exists()
            or VendorCheckEvent.objects.filter(bank_transaction_id=line.pk).exists()
        )


def bank_lines_used(line_ids) -> set[int]:
    """``bank_line_used`` for a list, in one query for each kind of check."""
    from ledger.models import DisbursementCheckEvent
    from operations.models import VendorCheckEvent

    ids = list(line_ids)
    out: set[int] = set()
    with system_access("bank lines that cleared a check"):
        for events in (DisbursementCheckEvent, VendorCheckEvent):
            rows = events.objects.filter(bank_transaction_id__in=ids)
            out.update(rows.values_list("bank_transaction_id", flat=True))
    return out


def numbers_from(first: str, count: int) -> list[str]:
    """``count`` numbers from ``first`` up, keeping leading zeros."""
    first = (first or "").strip()
    if not _NUMBER.match(first):
        raise ValueError("A check number is digits only, e.g. 1042.")
    width = len(first)
    return [str(int(first) + i).zfill(width) for i in range(count)]


def suggest_next() -> str:
    """One more than the highest number recorded on any check ("" if none)."""
    from ledger.models import DisbursementCheck
    from operations.models import VendorCheck

    with system_access("next check number"):
        numbers = list(DisbursementCheck.objects.values_list("number", flat=True))
    numbers += list(VendorCheck.objects.values_list("number", flat=True))
    digits = [n for n in numbers if n.isdigit()]
    if not digits:
        return ""
    top = max(digits, key=int)
    return str(int(top) + 1).zfill(len(top))


def cleared_items(line_ids) -> dict[int, tuple[str, int]]:
    """Bank line -> the cash-book item of the check it cleared, as bank matching names
    it: ("check", an owner's check) or ("payment", a vendor check's payment)."""
    from ledger.models import DisbursementCheckEvent
    from operations.models import VendorCheckEvent

    ids = list(line_ids)
    with system_access("bank lines that cleared a check"):
        owners = DisbursementCheckEvent.objects.filter(bank_transaction_id__in=ids)
        out = {
            line: ("check", check)
            for line, check in owners.values_list("bank_transaction_id", "check_record_id")
        }
        vendors = VendorCheckEvent.objects.filter(bank_transaction_id__in=ids)
        for line, payment in vendors.values_list("bank_transaction_id", "check_record__payment_id"):
            out[line] = ("payment", payment)
    return out
