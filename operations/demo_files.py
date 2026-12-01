"""A fictional invoice file for demo data, the simulation and tests (0.55:
an invoice is approved only with its file attached). Never real data."""

from __future__ import annotations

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
