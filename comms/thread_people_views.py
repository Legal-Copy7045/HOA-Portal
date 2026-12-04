"""Pages for replies to several people on a thread and Anonymous mode
(0.73.0, D-MULTI-REPLY). Every item is fetched through its own scoping first
(out of scope: 404); the services check the permission, the board side of
that thread and own matters again."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from comms import thread_anonymity, thread_people, threads


def _item(kind: str, pk, user):
    if kind not in thread_people.RECIPIENT_KINDS:
        raise Http404
    return threads.subject_for(kind, int(pk), user)


def _back(kind: str, obj):
    return redirect(reverse(threads.DETAIL_URLS[kind], args=[obj.pk]) + "#thread")


@login_required
@require_POST
def thread_reply_many(request, kind, pk):
    obj = _item(kind, pk, request.user)
    try:
        thread_people.reply(
            kind,
            obj,
            body=request.POST.get("body", ""),
            person_ids=request.POST.getlist("people"),
            outside_text=request.POST.get("outside", ""),
            outside_name=request.POST.get("outside_name", ""),
            confirm_outside=request.POST.get("confirm_outside") == "on",
            actor=request.user,
            request=request,
        )
    except threads.ThreadError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Reply sent.")
    return _back(kind, obj)


@login_required
@require_POST
def thread_participant_end(request, kind, pk, participant_id):
    obj = _item(kind, pk, request.user)
    try:
        thread_people.end_participant(
            kind, obj, int(participant_id), actor=request.user, request=request
        )
    except threads.ThreadError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Taken off the conversation.")
    return _back(kind, obj)


@login_required
@require_POST
def thread_outside_revoke(request, kind, pk, code_id):
    obj = _item(kind, pk, request.user)
    try:
        thread_people.revoke_code(kind, obj, int(code_id), actor=request.user, request=request)
    except threads.ThreadError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Taken off the conversation. Their reply code no longer works.")
    return _back(kind, obj)


@login_required
@require_POST
def thread_discard(request, kind, pk, message_id):
    """Discard an outside or added person's message as spam or phishing
    (owner 2026-12-04): hidden off the board side, never deleted."""
    obj = _item(kind, pk, request.user)
    try:
        _row, block_error = thread_people.discard(
            kind,
            obj,
            int(message_id),
            why=request.POST.get("why", ""),
            block=request.POST.get("block") == "on",
            actor=request.user,
            request=request,
        )
    except threads.ThreadError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Discarded. Only the board side sees it now.")
        if block_error:
            messages.error(request, f"The sender was not blocked: {block_error}")
    return _back(kind, obj)


@login_required
@require_POST
def thread_anonymous(request, kind, pk):
    obj = _item(kind, pk, request.user)
    try:
        if request.POST.get("action") == "on":
            thread_anonymity.turn_on(kind, obj, actor=request.user, request=request)
            messages.success(request, "Anonymous mode is on.")
        else:
            done = thread_anonymity.turn_off(kind, obj, actor=request.user, request=request)
            if getattr(done, "on", None) is False:
                messages.success(request, "Anonymous mode is off.")
            else:
                messages.success(
                    request, "A second board member needs to agree before it turns off."
                )
    except threads.ThreadError as exc:
        messages.error(request, str(exc))
    return _back(kind, obj)


@login_required
def thread_conversation(request, kind, pk):
    """The conversation page of someone the board added to a thread: the
    thread's public messages and a reply box, nothing else about the item.
    Anyone who may open the item itself goes there instead; anyone else who
    is not a current participant gets 404."""
    if kind not in thread_people.RECIPIENT_KINDS:
        raise Http404
    pk = int(pk)
    try:
        obj = threads.subject_for(kind, pk, request.user)
    except Http404:
        obj = None
    if obj is not None:
        return _back(kind, obj)
    obj = thread_people.conversation_for(kind, pk, request.user)
    if request.method == "POST":
        try:
            threads.post(
                kind, obj, body=request.POST.get("body", ""), actor=request.user, request=request
            )
        except threads.ThreadError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Message posted.")
        return redirect(reverse("thread_conversation", args=[kind, obj.pk]) + "#thread")
    acc = threads.access(kind, obj, request.user)
    rows = thread_anonymity.rows_for(kind, obj.pk)
    entries = [
        (m, threads.byline(m, request.user, acc, rows))
        for m in threads.messages_for(kind, obj, request.user)
        if not m.internal
    ]
    return render(
        request,
        "comms/thread_conversation.html",
        {
            "kind": kind,
            "obj": obj,
            "title": f"Conversation about {thread_people._number(kind, obj)}",
            "entries": entries,
            "acc": acc,
            "outside_count": len(thread_people.outside_codes(kind, obj.pk)),
            "added": thread_people.added_notes(kind, obj, request.user, rows=rows),
        },
    )
