"""Receipts for online payments: an email to the person who paid, and a PDF
they can download (core.pdf). Both list the charges paid, the surcharge if
any, and a short receipt number (OP-00012), never Stripe's code."""

from __future__ import annotations

from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from core import pdf
from core.money import format_cents
from core.scoping import internal
from core.site_name import short_name


@internal("receipt")
def lines(payment) -> list[tuple[str, int]]:
    """(what was paid, cents) for each charge the payment was applied to,
    plus any credit left on the account."""
    from ledger import allocation
    from ledger.models import LedgerEntry

    out = []
    applied = allocation.applications_of(payment.entry_id)
    entries = {e.pk: e for e in LedgerEntry.objects.filter(pk__in=[c for c, _ in applied])}
    numbers = {
        c.entry.pk: c
        for c in allocation.charges(payment.lot_id, open_only=False)
        if c.entry.pk in entries
    }
    for charge_id, cents in applied:
        view = numbers.get(charge_id)
        name = f"{view.label}: {view.title}" if view else entries[charge_id].description
        out.append((name, cents))
    left = payment.base_cents - sum(c for _, c in applied)
    if left > 0:
        out.append(("Credit on the account for future charges", left))
    return out


def _method_text(payment) -> str:
    return {"bank": "Bank account", "debit": "Debit card", "credit": "Credit card"}.get(
        payment.method, payment.method
    )


@internal("receipt")
def receipt_pdf(payment) -> bytes:
    from community.models import CommunityProfile

    profile = CommunityProfile.get()
    lot = payment.lot
    paras = [
        *pdf.letterhead(profile.legal_name),
        ("gap", ""),  # compact (D180)
        ("heading", "PAYMENT RECEIPT"),
        ("normal", lot.label),
        ("normal", f"Paid on {timezone.localtime(payment.recorded_at):%B %-d, %Y}"),
        ("normal", f"Paid by: {_method_text(payment)} (online)"),
        ("normal", f"Receipt number: {payment.receipt_number}"),
        ("gap", ""),
        ("mono", pdf.label_values("PAID", "AMOUNT")),  # the shared grid (D180)
    ]
    for name, cents in lines(payment):
        paras.append(
            ("mono", pdf.label_values(name.replace(chr(0x2013), "-"), format_cents(cents)))
        )
    if payment.surcharge_cents:
        paras.append(
            (
                "mono",
                pdf.label_values("Credit card surcharge", format_cents(payment.surcharge_cents)),
            )
        )
    paras += [
        ("mono", pdf.label_values("TOTAL CHARGED", format_cents(payment.total_cents))),
        ("gap", ""),
        (
            "small",
            "The surcharge, if any, is a fee for paying by credit card. It is not part of the "
            "account balance.",
        ),
    ]
    return pdf.render(paras, title=f"Receipt {payment.receipt_number}")


@internal("receipt")
def email_receipt(payment) -> None:
    from comms.notify import send_now

    user = payment.checkout.user
    if user is not None:
        to = [user.email]
        from comms import texts  # D-TEXT-CHOICES: only if they chose payment texts

        texts.payment_event(
            "payment_received",
            user_ids=[user.pk],
            key=f"payment:{payment.pk}:received",
            account_id=payment.checkout.account_id,
        )
    else:
        # A statement pay-code payment (D-PAY-CODE): nobody signed in, so the
        # receipt goes to the home's owners who chose email (none: the next
        # statement shows it).
        from ledger.accounts import current_account_id
        from ledger.notice_email import current_owner_recipients

        # The home's owners now are only this payment's people while its
        # account is still the home's account: after a sale, the buyers never
        # get the seller's receipt (release 0.146 CodeRabbit).
        if payment.checkout.account_id != current_account_id(payment.lot_id):
            return
        to = current_owner_recipients(payment.lot_id, payment.checkout.account_id)
        if not to:
            return
    body = [
        f"Thank you. Your online payment for {payment.lot.label} was received.",
        "",
    ]
    body += [f"  {name}: {format_cents(cents)}" for name, cents in lines(payment)]
    if payment.surcharge_cents:
        body.append(f"  Credit card surcharge: {format_cents(payment.surcharge_cents)}")
    body += [
        f"  Total charged: {format_cents(payment.total_cents)}",
        "",
        f"Receipt number: {payment.receipt_number}",
        "",
        "You do not need to do anything.",
        "",
        "Your receipt and account:",
        settings.PORTAL_BASE_URL + reverse("my_account"),
        "",
        f"-- \n{settings.SITE_NAME}",
    ]
    send_now(
        to,
        subject=(
            f"[{short_name()}] Payment received: {format_cents(payment.total_cents)} for "
            f"{payment.lot.label} (receipt {payment.receipt_number})"
        )[:200],
        body="\n".join(body),
    )
