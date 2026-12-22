"""Search provider: the document library (core.search).

Same permission, queryset and matching as the library page
(documents.views.library and services.search_documents).
"""

from django.db.models import Q
from django.urls import reverse

from core import policy
from core.search import LIMIT, Result, register, snippet


@register("documents", "Documents", url_name="documents")
def documents(user, q):
    from documents import services
    from documents.models import Document

    if not policy.can(user, "document.view_owner"):
        return []
    base = Document.objects.for_user(user).select_related("folder")
    if not policy.can(user, "document.manage"):
        base = base.filter(archived=False)
    in_text = _governing_text(base, q)
    rows = (
        base.filter(
            Q(pk__in=services.search_documents(base, q).values("pk")) | Q(pk__in=list(in_text))
        )
        .distinct()
        .order_by("-created_at", "-pk")[:LIMIT]
    )
    return [
        Result(
            title=d.title,
            url=reverse("document_detail", args=[d.pk]),
            snippet=(
                snippet(q, in_text[d.pk][1])
                if d.pk in in_text
                else snippet(q, d.description, d.folder.name if d.folder_id else "")
            ),
            date=d.created_at,
            detail=d.get_category_display()
            + (f" · {in_text[d.pk][0]}" if d.pk in in_text else "")
            + (" · archived" if d.archived else ""),
        )
        for d in rows
    ]


def _governing_text(base, q: str) -> dict:
    """Document id -> (section label, text) of the first passage of a governing
    document's text that contains ``q`` (the help assistant's library: the
    owners' adopted documents, a scan's agreed and checked text only,
    D-SCAN-TEXT). Only documents in ``base`` (the person's own view)."""
    from community.models import AssistantPassage

    q = " ".join((q or "").split())[:100]
    if len(q) < 3:
        return {}
    out: dict = {}
    for document_id, label, text in (
        AssistantPassage.objects.filter(
            source=AssistantPassage.Source.DOCUMENT,
            document__in=base.values("pk"),
            text__icontains=q,
        )
        .order_by("position")
        .values_list("document_id", "label", "text")[:200]
    ):
        out.setdefault(document_id, (label, text))
    return out
