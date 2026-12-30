"""Every letter the portal makes can go through the print-and-mail service
(owner 2026-12-12: "any letter that is generated must have a send by the
integration as an option").

A *letter* here is a PDF addressed to a person that the portal makes with the
house letter parts (``core.pdf``: the letterhead, the opening, the closing,
the window address or the prefer-email box). Each function that makes one is
listed in ``GENERATORS`` with how it reaches the mail service:

* ``DOCUMENT``: a **Send by paper mail** next to its download
  (``comms.document_send``; the kind is a ``comms.sendable.KINDS`` entry and
  a page or a batch action offers it). The letter becomes a Paper mail
  mailing sent at once through the chosen service when it is ready.
* ``PAPER_MAIL``: it is made only as a Paper mail mailing (the kind a
  ``comms.models.MailingKind``), which Paper mail sends through the service.
* ``MAILER``: Paper mail itself, or the code that prints a document into a
  mailing.
* ``PART``: a piece of a letter listed under another entry (the kind names
  that entry's kind).
* ``NOT_MAILED``: not a letter to an owner, with the reason (a report, a
  vendor's form, a sample with made-up details, a copy only ever emailed).

``core/tests/test_letter_routes.py`` finds every function that uses the
letter parts and fails when one is missing here, when a ``DOCUMENT`` kind is
not offered anywhere, or when a prefer-email kind (``core.pdf``) has no route.
A new letter therefore ships with its mail-service option or a stated reason.
"""

from __future__ import annotations

DOCUMENT, PAPER_MAIL, MAILER, PART, NOT_MAILED = (
    "document",
    "paper_mail",
    "mailer",
    "part",
    "not_mailed",
)

# The ``core.pdf`` calls that mark a function as making a letter or a printed page.
LETTER_PARTS = frozenset(
    {
        "letterhead",
        "letter_opening",
        "letter_top",
        "letter_closing",
        "window_recipient",
        "address_block",
        "prefer_email_box",
        "prefer_email_placed",
        "render_placed",
    }
)

# "path/to/module.py:function" -> (route, kind or reason)
GENERATORS: dict[str, tuple[str, str]] = {
    # Letters to owners: a Send by paper mail beside the download.
    "accounts/rollout.py:letters_pdf": (DOCUMENT, "invitation"),
    "accounts/rollout.py:getting_started_paragraphs": (PART, "invitation"),
    "community/welcome_letter.py:letter_pdf_paragraphs": (PART, "invitation"),
    "accounts/services.py:email_request_letters_pdf": (DOCUMENT, "email_request"),
    "arc/services.py:decision_letter": (DOCUMENT, "arc_decision"),
    "arc/form_pdf.py:draw_form": (DOCUMENT, "arc_signoff_form"),
    "arc/form_files.py:behind": (PART, "arc_signoff_form"),
    "compliance/services.py:notice_letter": (DOCUMENT, "violation_notice"),
    "ledger/letters.py:notice_pdf": (DOCUMENT, "collection_notice"),
    "ledger/letters.py:payment_plan_pdf": (DOCUMENT, "payment_plan"),
    "ledger/letters.py:resale_certificate_blocks": (DOCUMENT, "resale_certificate"),
    "ledger/resale.py:build": (DOCUMENT, "resale_certificate"),
    # The page after the certificate, or by itself: sent as the request's own document.
    "ledger/letters.py:payoff_paragraphs": (DOCUMENT, "resale_certificate"),
    "ledger/letters.py:_letterhead": (PART, "collection_notice"),
    "ledger/letters.py:_statement_letterhead": (PART, "statement"),
    "ledger/letters.py:_mailed_top": (PART, "statement"),
    "ledger/letters.py:_mailed_box": (PART, "statement"),
    # Made only as Paper mail mailings (sent through the service from there).
    "ledger/letters.py:statement_paragraphs": (PAPER_MAIL, "statement"),
    "comms/owner_comms.py:letter_pdf": (PAPER_MAIL, "letter"),
    "governance/presidents_letter.py:render_pdf": (PAPER_MAIL, "letter"),
    # Paper mail itself.
    "comms/papermail.py:_documents_pdf": (MAILER, ""),
    "comms/papermail.py:_letter_pages": (MAILER, ""),
    "comms/papermail.py:_own_page_part": (MAILER, ""),
    "comms/papermail.py:_attached": (MAILER, ""),
    "comms/papermail.py:letters_pdf": (MAILER, ""),
    "comms/papermail.py:_one_letter_pdf": (MAILER, ""),
    "comms/papermail.py:envelopes_pdf": (MAILER, ""),
    "comms/papermail.py:labels_pdf": (MAILER, ""),
    "comms/papermail.py:test_pdf": (MAILER, ""),
    "comms/document_send.py:render_letter": (MAILER, ""),
    # The page with the name and address over a document that prints none (D-RIGHT-HOME).
    "comms/document_send.py:cover_letter": (MAILER, ""),
    "comms/combine.py:letters_pdf": (MAILER, ""),
    # Not letters to owners.
    "community/welcome_letter.py:_owner_pdf": (
        NOT_MAILED,
        "emailed to a new owner who has a login; an owner without one gets the welcome "
        "letter inside the printed invitation, which has Send by paper mail",
    ),
    "community/welcome_letter.py:preview_pdf": (NOT_MAILED, "a sample with made-up details"),
    "ledger/books/tax.py:recipient_paragraphs": (NOT_MAILED, "1099 copies go to vendors"),
    "ledger/books/tax.py:recipient_pdf": (NOT_MAILED, "1099 copies go to vendors"),
    "ledger/books/tax.py:worksheet_paragraphs": (NOT_MAILED, "the board's tax worksheet"),
    "operations/work_order_send.py:work_order_pdf": (NOT_MAILED, "work orders go to vendors"),
    "operations/vendor_onboarding.py:vendor_file_pdf": (NOT_MAILED, "a vendor's file"),
    "operations/inspection_pdf.py:records_pdf": (
        NOT_MAILED,
        "the board's inspection records, handed to the township on request",
    ),
    "payments/receipts.py:receipt_pdf": (
        NOT_MAILED,
        "a payment receipt the payer downloads (emailed with the payment)",
    ),
    "payments/refund_receipts.py:receipt_pdf": (
        NOT_MAILED,
        "a refund receipt the owner downloads from My account (D-REFUND-RECEIPT)",
    ),
    "ledger/payment_slips.py:_paragraphs": (
        NOT_MAILED,
        "payment slips with no addressee, printed by the owner or the board",
    ),
    "comms/event_pdf.py:_cover": (NOT_MAILED, "a report"),
    "core/emergency_sheet.py:render": (
        NOT_MAILED,
        "the emergency access sheet: a sysadmin prints it and seals it in an envelope",
    ),
    "core/report_pdf.py:_cover": (NOT_MAILED, "a report"),
    "core/report_pdf.py:render": (NOT_MAILED, "a report"),
    "documents/signing_sheet.py:make": (NOT_MAILED, "the Signing Details sheet of a signing"),
    "documents/verify_certificate.py:make": (
        NOT_MAILED,
        "a certificate that whoever checks a signed document downloads from Verify (D-ONE-SHEET)",
    ),
    "documents/board_letters.py:_paragraphs": (
        NOT_MAILED,
        "a board letter to one person or company: after signing, its own page sends the "
        "signed copy through PostGrid or by email, or marks it sent by hand (D-LETTERS)",
    ),
    "governance/agenda.py:_render_pdf": (NOT_MAILED, "a meeting agenda"),
    "governance/amendment_copies.py:paragraphs": (
        NOT_MAILED,
        "the signed copy of an online ballot, emailed to the owner who voted online "
        "(D-AMEND-COPY); "
        "paper ballots are the home's own paper",
    ),
    "governance/live_minutes.py:_pdf": (NOT_MAILED, "meeting minutes"),
    "governance/attendance_log.py:as_pdf": (NOT_MAILED, "a meeting's attendance log, board only"),
    "governance/certified_minutes.py:render": (
        NOT_MAILED,
        "the certified copy of approved minutes, downloaded for a bank (D-MINUTES-COPY)",
    ),
    "governance/vote_record.py:render": (
        NOT_MAILED,
        "the board's record of an adopted decision, downloaded from its item",
    ),
    "ledger/books/itemized.py:paragraphs": (
        NOT_MAILED,
        "a financial report filed in Documents for every owner (G-03)",
    ),
    "governance/packets.py:render_packet": (NOT_MAILED, "a board packet"),
    "ledger/books/audit_export.py:_summary_pdf": (NOT_MAILED, "an audit export"),
    "ledger/books/package.py:handover_paragraphs": (NOT_MAILED, "the treasurer's handover"),
    "ledger/books/statements.py:pdf_paragraphs": (NOT_MAILED, "financial statements"),
    "ledger/disbursements.py:register_pdf": (NOT_MAILED, "a check register"),
}

# Every kind ``core.pdf.prefer_email_box`` knows -> its route (the same words).
PREFER_EMAIL_ROUTES: dict[str, tuple[str, str]] = {
    "invitation": (DOCUMENT, "invitation"),
    "email_request": (DOCUMENT, "email_request"),
    "statement": (PAPER_MAIL, "statement"),
    "arc_decision": (DOCUMENT, "arc_decision"),
    "meeting": (PAPER_MAIL, "meeting"),
    "budget": (PAPER_MAIL, "budget"),
    "letter": (PAPER_MAIL, "letter"),
    "voting": (PAPER_MAIL, "voting"),
    "resolution": (PAPER_MAIL, "letter"),
    "delinquency_notice": (DOCUMENT, "collection_notice"),
    "certified_letter": (PAPER_MAIL, "letter"),
    "violation_notice": (DOCUMENT, "violation_notice"),
    "payment_plan": (DOCUMENT, "payment_plan"),
    "tax_form": (NOT_MAILED, "1099 copies go to vendors"),
    "welcome_after_sale": (NOT_MAILED, "emailed only; see welcome_letter._owner_pdf"),
    "work_order": (NOT_MAILED, "work orders go to vendors"),
    "check": (NOT_MAILED, "checks on pre-printed stock"),
    "combined": (PAPER_MAIL, "combined"),
}
