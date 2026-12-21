"""Fictional governing documents for the demo community (D103).

Three short, made-up documents (a Declaration, Bylaws and Rules and
Regulations, each marked FICTIONAL DEMO) filed in the library's Governing
documents folder and listed on the setup wizard's Governing documents step,
and one finished reading so the walkthrough shows proposals beside the
settings. The reading's answer is fixed here instead of coming from Gemini
(the demo never calls it) and goes through the same checks as a real one
(community.docread.run_reading): the quotes are checked against these
documents' own text. Nothing here is a real community's document.
"""

from __future__ import annotations

from django.core.files.uploadedfile import SimpleUploadedFile

DECLARATION = [
    ("heading", "Declaration of Covenants (FICTIONAL DEMO)"),
    ("normal", "Made-up text for the demo portal. Not a real community's document."),
    ("normal", ""),
    ("subheading", "Article VI. Assessments"),
    (
        "normal",
        "Section 6.3. An assessment not paid within 15 days after its due date is late, and "
        "a late charge of $6.00 is added for each month it remains unpaid.",
    ),
    ("subheading", "Article IX. Architectural Control"),
    (
        "normal",
        "Section 9.2. The Architectural Review Committee shall decide each complete "
        "application within 45 days after it is received. An application not decided "
        "within that time is deemed approved.",
    ),
    ("subheading", "Article XI. Resale"),
    (
        "normal",
        "Section 11.4. The Association may charge a reasonable fee for a resale certificate.",
    ),
]
BYLAWS = [
    ("heading", "Bylaws (FICTIONAL DEMO)"),
    ("normal", "Made-up text for the demo portal. Not a real community's document."),
    ("normal", ""),
    ("subheading", "Article III. Meetings of Members"),
    (
        "normal",
        "Section 3.4. Written notice of every meeting of the members shall be given at least "
        "10 days before the meeting.",
    ),
    (
        "normal",
        "Section 3.6. The presence of owners holding 25 percent of the votes constitutes a quorum.",
    ),
]
RULES = [
    ("heading", "Rules and Regulations (FICTIONAL DEMO)"),
    ("normal", "Made-up text for the demo portal. Not a real community's document."),
    ("normal", ""),
    ("subheading", "Rule 4. Enforcement"),
    (
        "normal",
        "4.2. After a written notice of a violation, the owner has 14 days to correct it "
        "before a hearing is scheduled.",
    ),
]

# What the demo's "reader" answers: refs D1-D3 are the three documents in
# the order listed (Declaration, Bylaws, Rules and Regulations).
ANSWER = [
    {
        "key": "late_fee.cents",
        "value": "6.00",
        "document": "D1",
        "section": "Art. VI, §6.3",
        "page": 1,
        "quote": "a late charge of $6.00 is added for each month it remains unpaid",
        "confidence": 95,
    },
    {
        "key": "late_fee.grace_days",
        "value": "15",
        "document": "D1",
        "section": "Art. VI, §6.3",
        "page": 1,
        "quote": "An assessment not paid within 15 days after its due date is late",
        "confidence": 90,
    },
    {
        "key": "arc.review_days",
        "value": "45",
        "document": "D1",
        "section": "Art. IX, §9.2",
        "page": 1,
        "quote": "shall decide each complete application within 45 days after it is received",
        "confidence": 93,
    },
    {
        "key": "arc.deemed_approval",
        "value": "yes",
        "document": "D1",
        "section": "Art. IX, §9.2",
        "page": 1,
        "quote": "An application not decided within that time is deemed approved",
        "confidence": 88,
    },
    {
        "key": "meeting.owner_notice_days",
        "value": "10",
        "document": "D2",
        "section": "Art. III, §3.4",
        "page": 1,
        "quote": "shall be given at least 10 days before the meeting",
        "confidence": 91,
    },
    {
        "key": "vote.quorum_percent",
        "value": "25",
        "document": "D2",
        "section": "Art. III, §3.6",
        "page": 1,
        "quote": "owners holding 25 percent of the votes constitutes a quorum",
        "confidence": 86,
    },
    {
        "key": "violation.cure_days",
        "value": "14",
        "document": "D3",
        "section": "Rule 4.2",
        "page": 1,
        "quote": "the owner has 14 days to correct it before a hearing is scheduled",
        "confidence": 84,
    },
    # A paraphrase, so the demo also shows "Quote not found" (check by hand).
    {
        "key": "resale.fee_cents",
        "value": "150.00",
        "document": "D1",
        "section": "Art. XI, §11.4",
        "page": 1,
        "quote": "The resale certificate fee is one hundred fifty dollars",
        "confidence": 40,
    },
]


def seed(actor) -> int:
    """List the three fictional documents and record one reading of them.
    Returns the number of proposals."""
    from community import docread
    from community.models import DocumentReading
    from core import pdf

    for kind, paras, name in (
        ("declaration", DECLARATION, "declaration-covenants.pdf"),
        ("bylaws", BYLAWS, "bylaws.pdf"),
        ("rules", RULES, "rules-and-regulations.pdf"),
    ):
        docread.upload(
            kind,
            SimpleUploadedFile(name, pdf.render(paras), content_type="application/pdf"),
            title=paras[0][1],
            actor=actor,
        )
    reading = DocumentReading.objects.create(requested_by=actor)
    return docread.run_reading(reading.pk, reader=lambda batch, rules: [dict(a) for a in ANSWER])
