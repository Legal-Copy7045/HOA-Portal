"""A fictional invoice file for demo data, the simulation and tests (0.55:
an invoice is approved only with its file attached). Never real data."""

from __future__ import annotations

import datetime

from django.core.files.uploadedfile import SimpleUploadedFile

SAMPLE_PDF = b"%PDF-1.4\n% SAMPLE invoice for demo and tests, fictional\n%%EOF\n"


def sample_pdf(name: str = "invoice.pdf") -> SimpleUploadedFile:
    return SimpleUploadedFile(name, SAMPLE_PDF, content_type="application/pdf")


def attach_sample_invoice(invoice, actor, name: str = "invoice.pdf"):
    """Attach the fictional PDF to ``invoice`` through the normal upload
    path (type check, scan, private storage, audit)."""
    from documents.attachments import attach

    attach(invoice, sample_pdf(name), actor=actor)
    return invoice


def text_pdf(name: str, lines) -> SimpleUploadedFile:
    """A made-up one-page PDF whose text can be read (a bill's words)."""
    shown = [x.replace("(", "\\(").replace(")", "\\)") for x in lines]
    text = "BT /F1 10 Tf 40 760 Td 14 TL " + " ".join(f"({x}) '" for x in shown) + " ET"
    font = "/Resources << /Font << /F1 5 0 R >> >>"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R {font} >>",
        f"<< /Length {len(text)} >>\nstream\n{text}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    body, offsets = b"%PDF-1.4\n", []
    for i, obj in enumerate(objects, start=1):
        offsets.append(len(body))
        body += f"{i} 0 obj\n{obj}\nendobj\n".encode()
    xref = len(body)
    body += b"xref\n0 6\n0000000000 65535 f \n"
    body += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    body += f"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return SimpleUploadedFile(name, body, content_type="application/pdf")


def sample_bill(vendor, *, number: str, day: datetime.date, actor):
    """An uploaded bill waiting to be checked (D-BILL-READ), as if it had
    been read: the demo never sends a file to the AI. It asks for payment
    to a new address, so the page shows its warning."""
    from documents.attachments import attach
    from operations import bills
    from operations.bill_reader import BillRead
    from operations.models import BillReading, BillState

    address = "PO Box 7781, Elsewhere, PA 19999"
    cents = 64_000
    bill = BillRead(
        vendor_name=vendor.name,
        invoice_number=number,
        invoice_date=day,
        due_date=day + datetime.timedelta(days=30),
        total_cents=cents,
        amount_due_cents=cents,
        summary="Leaf removal and fall clean-up (demo)",
        pay_to_name=vendor.name,
        pay_to_address=address,
        payment_change=True,
        model_name="demo",
    )
    proposal = bill.as_json()
    reading = BillReading.objects.create(
        state=BillState.READ,
        proposal=proposal,
        fields_found=",".join(bills.found_fields(proposal)),
        model_name="demo",
        created_by=actor,
    )
    lines = (
        vendor.name, f"Invoice {number}", f"Dated {day:%B} {day.day}, {day.year}",
        "Leaf removal and fall clean-up", "Total due $640.00",
        f"Our payment details have changed. Pay to: {address}",
        "Made-up bill for a demonstration",
    )  # fmt: skip
    file = text_pdf("greenway-bill.pdf", lines)
    attach(reading, file, actor=actor, label=bills.LABEL, allowed=bills.ALLOWED)
    return reading
