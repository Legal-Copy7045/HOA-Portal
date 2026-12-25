"""Send by email / Send by paper mail next to an owner-addressed PDF (owner
2026-12-04, 0.71.0; comms/document_send.py). POST only: nothing is sent by
looking. The document comes through the page's scoped queryset (out of
scope is 404); the page's own permission, recusal and own-matter rules
apply."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect
from django.urls import reverse
from django.views.decorators.http import require_POST

from comms import document_send as sending


@login_required
@require_POST
def document_send(request, kind, key):
    doc = sending.load(kind, key, request.user)  # 404 out of scope
    channel = request.POST.get("channel", "")
    try:
        result = sending.send(
            kind,
            key,
            channel=channel,
            mail_class=request.POST.get("mail_class") or sending.FIRST_CLASS,
            actor=request.user,
            request=request,
            background=True,  # owner 2026-12-04: the mailing's page follows the send
            again="again" in request.POST,  # the page asked "Send it again?" (#689)
        )
    except sending.SendError as exc:
        messages.error(request, str(exc))
        return redirect(doc.page_url)
    messages.success(request, sending.result_message(result))
    if result.get("post") == "service_sending" and result.get("mailing_id"):
        # Follow the send on the mailing's page (owner 2026-12-04).
        return redirect(reverse("paper_mail_detail", args=[result["mailing_id"]]) + "#service")
    return redirect(doc.page_url)
