"""Documents of a vote, election or survey (D120): the board adds or removes
them while it is a draft; anyone who may see the subject downloads the
frozen ones it may see."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_POST

from governance import vote_documents as vd
from governance.models import VoteDocument


def _target(kind: str, pk: int):
    return get_object_or_404(vd.MODELS[kind], pk=pk)


@login_required
def document_file(request, pk, item, kind):
    target = _target(kind, pk)
    vd.require_view(kind, target, request.user)
    return vd.serve(request, target, item)


@login_required
@require_POST
def documents_manage(request, pk, kind):
    from core import policy
    from documents.models import Document

    target = _target(kind, pk)
    policy.require(request.user, vd.manage_permission(kind))
    action = request.POST.get("action", "")
    try:
        if action == "library":
            raw = request.POST.get("document", "")
            if not raw.isascii() or not raw.isdigit():
                raise vd.VoteDocumentError("Choose a library document.")
            document = Document.objects.for_user(request.user).filter(pk=int(raw)).first()
            if document is None:
                raise vd.VoteDocumentError("Choose a library document.")
            vd.add_library(target, document=document, actor=request.user, request=request)
        elif action == "upload":
            vd.add_upload(
                target,
                upload=request.FILES.get("file"),
                title=request.POST.get("title", ""),
                actor=request.user,
                request=request,
            )
        elif action == "remove":
            raw = request.POST.get("item", "")
            item = VoteDocument.objects.filter(
                pk=int(raw) if raw.isascii() and raw.isdigit() else 0
            ).first()
            if item is None:
                raise vd.VoteDocumentError("That document is not listed.")
            vd.remove(target, item, actor=request.user, request=request)
        else:
            raise vd.VoteDocumentError("Unknown action.")
    except vd.VoteDocumentError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Documents updated. They are fixed when voting opens.")
    return redirect(vd.PAGES[kind], pk=target.pk)
