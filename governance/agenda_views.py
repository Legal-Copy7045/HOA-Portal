"""Board agenda pages (D124): the agenda inbox, an item, a meeting's agenda
(order, add on the fly, record votes, minutes notes, publish), the owners'
meeting archive and owners' topic requests.

Board pages answer 404 to everyone without ``agenda.view`` (owners,
committee members, auditors, sysadmins). Every step goes through
``governance.agenda`` with the signed-in user as the actor.
"""

from __future__ import annotations

import datetime

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from community.rules import BOARD_ITEM_KINDS
from core import conflicts, fresh_mfa, policy
from governance import agenda, agenda_sources
from governance.models import (
    AgendaItem,
    AgendaReply,
    BoardDecision,
    DecisionPath,
    Meeting,
    MeetingKind,
    MeetingStatus,
    TopicRequest,
    VoteChoice,
)
from governance.models_agenda import OPEN_STATES, TOPIC_TAGS


def confirm_with(user) -> str:
    """The one method fresh_mfa will ask for: a passkey when the person has
    one, else their authenticator app."""
    return "passkey" if fresh_mfa.has_passkey(user) else "authenticator app"


def _ask_to_confirm(request, back: str):
    if fresh_mfa._switched(request):
        from django.core.exceptions import PermissionDenied

        from core import demo_mode

        raise PermissionDenied(demo_mode.SWITCHED_MESSAGE)
    messages.info(
        request,
        f"Confirm it's you with your {confirm_with(request.user)}: nothing was recorded yet. "
        "The check lasts 5 minutes, for every decision you take in that time.",
    )
    return redirect(fresh_mfa.prompt_url(request, back))


def _board(user) -> None:
    if not policy.can(user, "agenda.view"):
        raise Http404


def _ok(request, fn, done: str):
    try:
        result = fn()
    except agenda.AgendaError as exc:
        messages.error(request, str(exc))
        return None
    messages.success(request, done)
    return result if result is not None else True


def _ids(values) -> list[int]:
    return [int(v) for v in values if str(v).isascii() and str(v).isdigit() and len(str(v)) <= 9]


class ItemForm(forms.Form):
    title = forms.CharField(max_length=200)
    description = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 3}))
    kind = forms.ChoiceField(choices=BOARD_ITEM_KINDS, initial="other", label="Kind of item")
    needs_decision = forms.BooleanField(
        required=False, label="Needs a decision (the board votes on a motion)"
    )
    motion_text = forms.CharField(
        required=False,
        label="Motion (the resolution the board is asked to approve)",
        widget=forms.Textarea(attrs={"rows": 3}),
    )
    private = forms.BooleanField(required=False, label="Private: executive session")
    private_topic = forms.ChoiceField(required=False, label="Why it is private")
    private_reason = forms.CharField(
        required=False, max_length=200, label="Short reason (for another confidential matter)"
    )
    tags = forms.MultipleChoiceField(
        required=False,
        choices=TOPIC_TAGS,
        widget=forms.CheckboxSelectMultiple,
        label="Topic tags (public items, for the owners' archive)",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["private_topic"].choices = [("", "(choose)"), *agenda.allowed_topics()]


def _documents_choices(user):
    from documents.models import Document

    return Document.objects.for_user(user).filter(archived=False).order_by("title")[:300]


@login_required
def board_agenda(request):
    """The agenda inbox: items awaiting the board, newest sources first fed
    in. POST adds an item (board or manager)."""
    _board(request.user)
    form = ItemForm(request.POST or None)
    if request.method == "POST":
        policy.require(request.user, "agenda.prepare")
        if form.is_valid():
            data = form.cleaned_data
            meeting = None
            if request.POST.get("meeting"):
                ids = _ids([request.POST["meeting"]]) or [0]
                meeting = get_object_or_404(Meeting.objects.for_user(request.user), pk=ids[0])
            item = _ok(
                request,
                lambda: agenda.add_item(
                    title=data["title"],
                    description=data["description"],
                    kind=data["kind"],
                    meeting=meeting,
                    needs_decision=data["needs_decision"],
                    motion_text=data["motion_text"],
                    private=data["private"],
                    private_topic=data["private_topic"],
                    private_reason=data["private_reason"],
                    tags=data["tags"],
                    document_ids=_ids(request.POST.getlist("documents")),
                    actor=request.user,
                    request=request,
                ),
                "Added to the agenda.",
            )
            if item:
                if meeting is not None:
                    return redirect("meeting_agenda", pk=meeting.pk)
                return redirect("agenda_item", pk=item.pk)
    else:
        agenda.sync_sources()
    show = "done" if request.GET.get("show") == "done" else "open"
    items = agenda.inbox(request.user, show=show)
    return render(
        request,
        "governance/agenda/inbox.html",
        {
            "items": items,
            "show": show,
            "form": form,
            "documents": _documents_choices(request.user),
            "can_prepare": policy.can(request.user, "agenda.prepare"),
            "next_meeting": agenda.next_board_meeting(),
            "kind_labels": {i.pk: agenda.kind_label(i.kind) for i in items},
            "waiting": len(agenda.awaiting_signature(request.user)),
        },
    )


def _item_or_404(user, pk) -> AgendaItem:
    _board(user)
    return get_object_or_404(
        AgendaItem.objects.for_user(user).select_related("meeting", "resolution"), pk=pk
    )


def _source_link(item) -> tuple[str, str]:
    from governance import agenda_sources

    source = agenda_sources.source_for(item)
    if source is not None:
        obj = agenda_sources.source_object(item)
        if obj is not None:
            return source.label, source.url(obj)
    if item.link_url:
        return "Governance calendar", item.link_url
    return "", ""


@login_required
def agenda_item(request, pk):
    item = _item_or_404(request.user, pk)
    user = request.user
    if request.method == "POST":
        return _item_action(request, item)
    decision = agenda.latest_decision(item)
    open_consent = agenda._open_consent(item)
    me = agenda._person(user)
    tally = agenda.tally(open_consent) if open_consent else None
    own = conflicts.page_context(user, agenda._subject(item)) if agenda._subject(item) else {}
    can_sign = bool(
        open_consent
        and me is not None
        and me.pk in open_consent.eligible
        and policy.can(user, "agenda.decide")
        and not any(v.person_id == me.pk for v in tally["votes"])
    )
    eligible, excluded = agenda.voters(item)
    topic = agenda.topic_request_for_item(item)
    label, url = _source_link(item)
    if url.startswith(reverse("people")) and not policy.can(user, "person.manage"):
        url = ""  # the officer-appointment reminder links to People, which only the board opens
    form = ItemForm(
        initial={
            "title": item.title,
            "description": item.description,
            "kind": item.kind,
            "needs_decision": item.needs_decision,
            "motion_text": agenda.draft_motion(item) if item.needs_decision else item.motion_text,
            "private": item.private,
            "private_topic": item.private_topic,
            "private_reason": item.private_reason,
            "tags": item.tag_list,
        }
    )
    meetings = (
        Meeting.objects.for_user(user)
        .filter(
            kind__in=[MeetingKind.BOARD, MeetingKind.EXECUTIVE],
            status=MeetingStatus.SCHEDULED,
            starts_at__gt=timezone.now(),
        )
        .order_by("starts_at")[:20]
    )
    return render(
        request,
        "governance/agenda/item.html",
        {
            "item": item,
            "kind_label": agenda.kind_label(item.kind),
            "topic_label": agenda.TOPIC_LABELS.get(item.private_topic, ""),
            "source_label": label,
            "source_url": url,
            "documents": agenda.item_documents(item, user),
            "decisions": list(BoardDecision.objects.filter(item=item).order_by("-pk")),
            "decision": decision,
            "summary": agenda._decision_summary(item, with_names=True),
            "open_consent": open_consent,
            "tally": tally,
            "can_sign": can_sign,
            "can_prepare": policy.can(user, "agenda.prepare"),
            "can_send": policy.can(user, "agenda.send") and not own.get("own_matter"),
            "can_decide": policy.can(user, "agenda.decide") and not own.get("own_matter"),
            "can_publish": policy.can(user, "agenda.publish"),
            # Asynchronous first (D124): written consent is the default for every
            # kind except those the governing rule keeps for a meeting.
            "consent_offered": item.kind not in agenda.open_meeting_kinds(),
            "open_meeting_kind": item.kind in agenda.open_meeting_kinds(),
            "consent_rule": agenda.consent_rule(),
            "consent_days": agenda.rule("board.consent_days"),
            "editable": item.state in agenda.EDITABLE and open_consent is None,
            "sendable": item.state in ("proposed", "failed", "lapsed"),
            # 0.48.0: why the record cannot be sent now (a budget that does
            # not balance, an owner credit that does not qualify).
            "blocked": agenda_sources.blocked_reason(item) if item.state in OPEN_STATES else "",
            "is_open": item.state in OPEN_STATES,
            "eligible": eligible,
            "excluded": excluded,
            "form": form,
            "meetings": meetings,
            "next_meeting": agenda.next_board_meeting(item),
            "documents_choices": _documents_choices(user),
            "topic": topic,
            "topic_files": _topic_files(topic),
            # Board-only: never the manager, never the owner who asked.
            "comments": agenda.comments(item) if policy.can(user, "agenda.decide") else [],
            "reply": agenda.pending_reply(item),
            "choices": VoteChoice.choices,
            "vote_now": bool(
                item.meeting_id
                and item.needs_decision
                and item.state in ("sent", "voting", "proposed")
                and timezone.now() >= item.meeting.starts_at
                and item.meeting.status != MeetingStatus.CANCELLED
            ),
            "today": timezone.localdate(),
            "confirm_with": confirm_with(user),
            **own,
        },
    )


def _topic_files(topic) -> list:
    if topic is None:
        return []
    from documents.attachments import attachments_for

    return list(attachments_for(topic))


def _date(value):
    try:
        return datetime.date.fromisoformat((value or "").strip())
    except ValueError:
        return None


def _item_action(request, item):
    action = request.POST.get("action", "")
    user = request.user
    back = redirect("agenda_item", pk=item.pk)
    post = request.POST
    if action == "edit":
        form = ItemForm(post)
        if not form.is_valid():
            messages.error(
                request,
                "Check the form: "
                + "; ".join(f"{k}: {' '.join(v)}" for k, v in form.errors.items()),
            )
            return back
        d = form.cleaned_data
        _ok(
            request,
            lambda: agenda.update_item(
                item,
                title=d["title"],
                description=d["description"],
                motion_text=d["motion_text"],
                needs_decision=d["needs_decision"],
                private=d["private"],
                private_topic=d["private_topic"],
                private_reason=d["private_reason"],
                tags=d["tags"],
                document_ids=_ids(post.getlist("documents")),
                actor=user,
                request=request,
            ),
            "Saved.",
        )
    elif action == "send":
        path = post.get("path", "")
        meeting = None
        if path == DecisionPath.MEETING and post.get("meeting"):
            ids = _ids([post["meeting"]])
            meeting = Meeting.objects.for_user(user).filter(pk=ids[0] if ids else 0).first()
            if meeting is None:
                messages.error(request, "Choose a scheduled board meeting.")
                return back
        _ok(
            request,
            lambda: agenda.send(
                item,
                path=path,
                motion_text=post.get("motion_text", ""),
                meeting=meeting,
                actor=user,
                request=request,
            ),
            "Sent to every serving board member for written consent."
            if path == DecisionPath.CONSENT
            else "Put on the meeting's agenda.",
        )
    elif action == "withdraw":
        _ok(request, lambda: agenda.withdraw_item(item, actor=user, request=request), "Withdrawn.")
    elif action == "remove_meeting":
        _ok(
            request,
            lambda: agenda.remove_from_meeting(item, actor=user, request=request),
            "Taken off the meeting's agenda.",
        )
    elif action == "offline":
        _ok(
            request,
            lambda: agenda.start_offline(
                item, until=_date(post.get("until")), actor=user, request=request
            ),
            "The board discusses it offline; every board member was told.",
        )
    elif action == "comment":
        _ok(
            request,
            lambda: agenda.add_comment(
                item, body=post.get("body", ""), actor=user, request=request
            ),
            "Comment added.",
        )
    elif action == "reply":
        _ok(
            request,
            lambda: agenda.propose_reply(
                item, text=post.get("text", ""), actor=user, request=request
            ),
            "Reply proposed: a second board member must agree before it goes.",
        )
    elif action == "agree":
        reply = AgendaReply.objects.filter(
            item=item, pk=(_ids([post.get("reply", "")]) or [0])[0]
        ).first()
        if reply is None:
            raise Http404
        _ok(
            request,
            lambda: agenda.agree_reply(reply, actor=user, request=request),
            "Reply agreed and sent to the owner.",
        )
    elif action == "apply":
        _ok(request, lambda: agenda.apply_again(item, actor=user, request=request), "Applied.")
    elif action == "outcome":
        _ok(
            request,
            lambda: agenda.set_public_outcome(
                item,
                publish=post.get("publish") == "on",
                text=post.get("text", ""),
                actor=user,
                request=request,
            ),
            "Saved: check it on the meeting's publish preview.",
        )
    elif action == "record_votes":
        # A confirmation step: the most secure method the person has.
        if not fresh_mfa.is_fresh(request):
            return _ask_to_confirm(request, reverse("agenda_item", args=[item.pk]))
        votes = {pk: post.get(f"vote_{pk}", "") for pk in _ids(post.getlist("people"))}
        _ok(
            request,
            lambda: agenda.record_meeting_votes(
                item,
                votes=votes,
                motion_text=post.get("motion_text", ""),
                actor=user,
                request=request,
            ),
            "Votes recorded.",
        )
    elif action in ("accept_topic", "decline_topic"):
        req = agenda.topic_request_for_item(item)
        if req is None:
            raise Http404
        if action == "accept_topic":
            ids = _ids([post.get("meeting", "")])
            meeting = Meeting.objects.for_user(user).filter(pk=ids[0] if ids else 0).first()
            _ok(
                request,
                lambda: agenda.accept_topic(
                    req,
                    meeting=meeting,
                    private=post.get("private") == "on",
                    private_topic=post.get("private_topic", ""),
                    actor=user,
                    request=request,
                ),
                "On the meeting's agenda; the owner was told the date.",
            )
        else:
            _ok(
                request,
                lambda: agenda.decline_topic(
                    req, reason=post.get("reason", ""), actor=user, request=request
                ),
                "Declined; the owner was told why.",
            )
    else:
        raise Http404
    return back


@login_required
@require_POST
def agenda_sign(request, pk):
    """Approve or object to a written consent, after a fresh check with the
    most secure method the person has (core/fresh_mfa.py: their passkey, or
    their authenticator app only when they have no passkey; never a
    password, emailed code or recovery code). The e-signature service plugs
    in at ``agenda.SIGNING_CHECK``. Who may open the item is checked first,
    so nobody else is sent to the prompt."""
    item = _item_or_404(request.user, pk)
    policy.require(request.user, "agenda.decide")
    return _sign(request, item)


@fresh_mfa.required
def _sign(request, item):
    decision = agenda._open_consent(item)
    if decision is None:
        messages.error(request, "This written consent is closed.")
        return redirect("agenda_item", pk=item.pk)
    _ok(
        request,
        lambda: agenda.sign(
            decision,
            approve=request.POST.get("choice") == "approve",
            fresh=agenda.SIGNING_CHECK(request),
            actor=request.user,
            request=request,
        ),
        "Signed.",
    )
    return redirect("agenda_item", pk=item.pk)


# --- A meeting's agenda ---------------------------------------------------------------------


@login_required
def meeting_agenda(request, pk):
    _board(request.user)
    meeting = get_object_or_404(Meeting.objects.for_user(request.user), pk=pk)
    user = request.user
    if request.method == "POST":
        action = request.POST.get("action", "")
        if action in ("up", "down"):
            ids = _ids([request.POST.get("item", "")])
            item = get_object_or_404(
                AgendaItem.objects.for_user(user), pk=ids[0] if ids else 0, meeting=meeting
            )
            _ok(
                request,
                lambda: agenda.move(item, up=action == "up", actor=user, request=request),
                "Agenda order saved.",
            )
        elif action == "notes":
            _ok(
                request,
                lambda: agenda.save_minutes_notes(
                    meeting,
                    public_notes=request.POST.get("public_notes", ""),
                    private_notes=request.POST.get("private_notes", ""),
                    actor=user,
                    request=request,
                ),
                "Minutes notes saved.",
            )
        elif action == "publish":
            if not fresh_mfa.is_fresh(request):
                return _ask_to_confirm(request, reverse("meeting_agenda", args=[meeting.pk]))
            if _ok(
                request,
                lambda: agenda.publish(meeting, actor=user, request=request),
                "Published to owners: the agenda and minutes are in Documents and the meeting "
                "archive.",
            ):
                return redirect("meetings_archive_meeting", pk=meeting.pk)
        else:
            raise Http404
        return redirect("meeting_agenda", pk=meeting.pk)
    draft = agenda.minutes_draft(meeting)
    preview = agenda.publication_content(meeting) if request.GET.get("preview") else None
    return render(
        request,
        "governance/agenda/meeting.html",
        {
            "m": meeting,
            "items": agenda.meeting_items(meeting),
            "draft": draft,
            "preview": preview,
            "publication": agenda.latest_publication(meeting),
            "can_prepare": policy.can(user, "agenda.prepare"),
            "can_publish": policy.can(user, "agenda.publish")
            and meeting.status == MeetingStatus.HELD
            and meeting.kind != MeetingKind.EXECUTIVE,
            "started": timezone.now() >= meeting.starts_at,
            "form": ItemForm(),
            "documents": _documents_choices(user),
            "topic_labels": agenda.TOPIC_LABELS,
        },
    )


# --- The owners' meeting archive ------------------------------------------------------------


@login_required
def meetings_archive(request):
    if not policy.can(request.user, "meetings.archive"):
        raise Http404
    q = request.GET.get("q", "")
    year = request.GET.get("year", "")
    year = year if year.isascii() and year.isdigit() and len(year) == 4 else ""
    tag = request.GET.get("tag", "")
    tag = tag if tag in agenda.TAG_LABELS else ""
    data = agenda.archive(request.user, q=q, year=year, tag=tag)
    return render(
        request,
        "governance/agenda/archive.html",
        {**data, "q": q, "year": year, "tag": tag, "tag_labels": agenda.TAG_LABELS},
    )


@login_required
def meetings_archive_meeting(request, pk):
    if not policy.can(request.user, "meetings.archive"):
        raise Http404
    pub = agenda.archive_meeting(request.user, pk)
    if pub is None:
        raise Http404
    return render(
        request,
        "governance/agenda/archive_meeting.html",
        {"pub": pub, "c": pub.content, "tag_labels": agenda.TAG_LABELS},
    )


@login_required
def resolutions_index(request):
    if not policy.can(request.user, "meetings.archive"):
        raise Http404
    year = request.GET.get("year", "")
    year = year if year.isascii() and year.isdigit() and len(year) == 4 else ""
    tag = request.GET.get("tag", "")
    tag = tag if tag in agenda.TAG_LABELS else ""
    return render(
        request,
        "governance/agenda/resolutions_index.html",
        {
            "rows": agenda.resolutions_index(year=year, tag=tag),
            "year": year,
            "tag": tag,
            "tags": TOPIC_TAGS,
            "tag_labels": agenda.TAG_LABELS,
        },
    )


# --- Owners ask for a topic -----------------------------------------------------------------


class TopicForm(forms.Form):
    lot = forms.ChoiceField(label="For my home")
    title = forms.CharField(max_length=200, label="Topic")
    description = forms.CharField(
        required=False,
        label="What you'd like the board to discuss",
        widget=forms.Textarea(attrs={"rows": 4}),
    )
    wants_to_speak = forms.BooleanField(
        required=False, label="I'd like to speak to this at the meeting"
    )
    about_own_home = forms.BooleanField(
        required=False,
        label="This is about my own home or account (keep it private)",
        help_text="Private topics are discussed in executive session: other owners never see "
        "them on the agenda or in the minutes.",
    )
    file = forms.FileField(required=False, label="Attachment (optional, PDF or picture)")

    def __init__(self, lots, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["lot"].choices = [(str(lot.pk), lot.label) for lot in lots]


@login_required
def my_topic_requests(request):
    user = request.user
    if not policy.can(user, "agenda.request_topic"):
        raise Http404
    lots = agenda.topic_lots(user)
    form = TopicForm(lots, request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        lot = next((x for x in lots if str(x.pk) == d["lot"]), None)
        req = _ok(
            request,
            lambda: agenda.request_topic(
                lot=lot,
                title=d["title"],
                description=d["description"],
                wants_to_speak=d["wants_to_speak"],
                about_own_home=d["about_own_home"],
                file=d.get("file"),
                actor=user,
                request=request,
            ),
            "Sent to the board. You'll get an email when it is answered.",
        )
        if req:
            return redirect("my_topic_requests")
    rows = [(r, agenda.topic_status(r)) for r in agenda.my_topic_requests(user)[:100]]
    return render(
        request,
        "governance/agenda/topics.html",
        {"form": form, "rows": rows, "limit": agenda.MAX_OPEN_TOPIC_REQUESTS},
    )


@login_required
@require_POST
def topic_request_withdraw(request, pk):
    req = get_object_or_404(agenda.my_topic_requests(request.user), pk=pk)
    _ok(
        request,
        lambda: agenda.withdraw_topic(req, actor=request.user, request=request),
        "Withdrawn.",
    )
    return redirect("my_topic_requests")


@login_required
def topic_request_file(request, pk, file_id):
    """An owner's attachment: the owner's own homes, or the board and the
    manager (agenda.view). Everyone else 404."""
    from documents import attachments

    user = request.user
    if policy.can(user, "agenda.view"):
        req = get_object_or_404(TopicRequest.objects.unscoped("board reads a topic"), pk=pk)
    else:
        req = get_object_or_404(agenda.my_topic_requests(user), pk=pk)
    return attachments.serve(request, req, file_id)


def my_topics_link(user) -> str:
    return reverse("my_topic_requests") if policy.can(user, "agenda.request_topic") else ""


# --- Decisions waiting for you: several under one confirmation ----------------------------------

SESSION_BATCH = "agenda_decisions_batch"


def _waiting(user) -> list:
    rows = []
    for d in agenda.awaiting_signature(user):
        rows.append(
            {
                "decision": d,
                "item": d.item,
                "documents": agenda.item_documents(d.item, user),
                "tally": agenda.tally(d),
            }
        )
    return rows


def _chosen(request, rows, others=()) -> list:
    from core import batch_decisions

    out = []
    for row in others:
        choice = request.POST.get(f"choice_{row['key']}", "skip")
        allowed = ("approve", "object", "skip") if row["can_object"] else ("approve", "skip")
        if choice not in allowed:
            raise batch_decisions.BatchError("Choose approve, object or skip for each item.")
        out.append(
            batch_decisions.Decision(
                row["kind"],
                row["target_id"],
                choice,
                request.POST.get(f"note_{row['key']}", "")[:500],
            )
        )
    for row in rows:
        pk = row["decision"].pk
        choice = request.POST.get(f"choice_{pk}", "")
        if choice not in ("approve", "object", "skip"):
            raise batch_decisions.BatchError("Choose approve, object or skip for each item.")
        out.append(
            batch_decisions.Decision(
                "board_consent", pk, choice, request.POST.get(f"note_{pk}", "")[:500]
            )
        )
    return batch_decisions.clean(out)


@login_required
def decisions_waiting(request):
    """Your open written consents on one page: open each to read it, choose
    approve, object (with a reason) or skip, see the summary, confirm once
    and every choice is recorded as its own decision."""
    from core import batch_decisions

    user = request.user
    _board(user)
    policy.require(user, "agenda.decide")
    rows = _waiting(user)
    # Every other approval in My items (invoices, disbursements,
    # reimbursements, payment plans, vendor activations...), 0.48.0.
    others = batch_decisions.waiting(user)
    pending = None
    if request.method == "POST":
        action = request.POST.get("action", "")
        if action == "review":
            try:
                chosen = _chosen(request, rows, others)
                if not chosen:
                    raise batch_decisions.BatchError(
                        "Choose at least one decision (nothing is approved by default)."
                    )
            except batch_decisions.BatchError as exc:
                messages.error(request, str(exc))
            else:
                request.session[SESSION_BATCH] = [
                    [d.kind, d.target_id, d.choice, d.note] for d in chosen
                ]
                return redirect(reverse("agenda_decisions") + "?review=1")
        elif action == "confirm":
            stored = request.session.get(SESSION_BATCH) or []
            if not stored:
                messages.error(request, "Choose your decisions first.")
                return redirect("agenda_decisions")
            if not fresh_mfa.is_fresh(request):
                return _ask_to_confirm(request, reverse("agenda_decisions") + "?review=1")
            decisions = [batch_decisions.Decision(*row) for row in stored]
            try:
                outcomes = batch_decisions.record_all(
                    decisions, fresh=agenda.SIGNING_CHECK(request), actor=user, request=request
                )
            except batch_decisions.BatchError as exc:
                messages.error(request, str(exc))
                return redirect("agenda_decisions")
            request.session.pop(SESSION_BATCH, None)
            done = sum(1 for o in outcomes if o.ok)
            messages.success(request, f"Recorded {done} decision{'s' if done != 1 else ''}.")
            for o in outcomes:
                if not o.ok:
                    messages.error(request, o.message)
            return redirect("agenda_decisions")
        else:
            raise Http404
    if request.GET.get("review"):
        stored = request.session.get(SESSION_BATCH) or []
        by_key = {("board_consent", row["decision"].pk): row for row in rows}
        by_key.update({(o["kind"], o["target_id"]): o for o in others})
        pending = []
        for kind, target, choice, note in stored:
            row = by_key.get((kind, target))
            if row is None:
                continue
            title = row["item"].title if kind == "board_consent" else row["title"]
            word = "Object" if kind == "board_consent" else row["object_word"]
            pending.append(
                {"row": row, "title": title, "choice": choice, "note": note, "word": word}
            )
        pending_summary = batch_decisions.summary(
            [batch_decisions.Decision(k, t, c, n) for k, t, c, n in stored]
        )
    else:
        pending_summary = None
    return render(
        request,
        "governance/agenda/decisions.html",
        {
            "rows": rows,
            "others": others,
            "pending": pending,
            "summary": pending_summary,
            "confirm_with": confirm_with(user),
            "fresh": fresh_mfa.is_fresh(request),
        },
    )
