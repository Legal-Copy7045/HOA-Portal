"""Scene for the records request flow (records_request.flow.js): an owner off the board asks,
the manager acknowledges, shares a document and marks it fulfilled, the owner opens it.

Two documents in the library (the board's own records, made before the request as they would
be): one owners may see and one for the board only, which is never offered to share."""

from __future__ import annotations

from django.core.files.uploadedfile import SimpleUploadedFile


def setup(scene) -> dict:
    from documents import services as docs
    from governance.models import RecordsRequest

    n = RecordsRequest.objects.filter(description__contains="(walk").count() + 1
    tag = f"(walk {n})"
    president = scene.person("president").user
    body = b"%PDF-1.7\n1 0 obj\n%%EOF\n"
    budget = docs.create_document(
        title=f"Pond budget 2026 {tag}",
        category="financial",
        visibility="owners",
        file=SimpleUploadedFile("budget.pdf", body, content_type="application/pdf"),
        actor=president,
    )
    legal = docs.create_document(
        title=f"Counsel letter {tag}",
        category="financial",
        visibility="board",
        file=SimpleUploadedFile("letter.pdf", body, content_type="application/pdf"),
        actor=president,
    )
    return {
        "description": f"The 2026 pond budget {tag}",
        "shared": budget.title,
        "shared_id": budget.pk,
        "board_only": legal.title,
    }
