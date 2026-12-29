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
from django.http import Http404, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html
from django.views.decorators.http import require_POST

from audit.services import record_event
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
        f"Confirm it's you with your {confirm_with(request.user)} to finish recording it. "
        f"The check lasts {fresh_mfa.window_words(request)}, for every decision you take in "
        "that time.",
    )
    return fresh_mfa.resume_prompt(request, back)


def _board(user) -> None:
    if not policy.can(user, "agenda.view"):
        raise Http404


def _ok(request, fn, done: str):
    try:
        result = fn()
    except agenda.AgendaError as exc:
        messages.error(request, str(exc))
        # Its motion has new figures now, and the message says so.
        request.motion_replaced = isinstance(exc, agenda.CheckMotion) or str(exc) == agenda.OLD_PAGE
        return None
    messages.success(request, done)
    return result if result is not None else True


def _ids(values) -> list[int]:
    return [int(v) for v in values if str(v).isascii() and str(v).isdigit() and len(str(v)) <= 9]


class ItemForm(forms.Form):
    title = forms.CharField(max_length=200)
    description = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 3}))
    kind = forms.ChoiceField(choices=BOARD_ITEM_KINDS, initial="other", label="Item type")
    needs_decision = forms.BooleanField(
        required=False, label="Needs a decision (the board votes on a motion)"
    )
    motion_text = forms.CharField(
        required=False,
        label="Motion (the resolution the board is asked to approve)",
        widget=forms.Textarea(attrs={"rows": 10}),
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


def _schedule_form_class():
    from governance.views import MeetingForm

    class ScheduleForm(MeetingForm):
        """Schedule a board meeting from the Board agenda (owner 2026-11-30):
        the Calendar's meeting form, board meetings and executive sessions
        only, and the owners' notice as a tick."""

        send_notice = forms.BooleanField(
            required=False,
            label="Draft the owners' notice now, to check and send from its page (board "
            "meetings; executive sessions are never noticed)",
        )

        def __init__(self, *args, **kwargs):
            kwargs["auto_id"] = "sched_%s"
            super().__init__(*args, **kwargs)
            self.fields["kind"].choices = [
                (MeetingKind.BOARD, MeetingKind.BOARD.label),
                (MeetingKind.EXECUTIVE, MeetingKind.EXECUTIVE.label),
            ]
            self.fields["title"].initial = "Board meeting"
            del self.fields["agenda"]
            del self.fields["committee"]  # board meetings and executive sessions only

    return ScheduleForm


def _schedule(request):
    """POST from the Board agenda: the meeting and the ticked items, in one go."""
    policy.require(request.user, "agenda.send")
    policy.require(request.user, "meeting.manage")
    form = _schedule_form_class()(request.POST)
    if not form.is_valid():
        return form, None
    data = dict(form.cleaned_data)
    notice = data.pop("send_notice", False)
    try:
        meeting, items, sent = agenda.schedule_with_items(
            meeting_data=data,
            item_ids=_ids(request.POST.getlist("items")),
            send_notice=notice,
            actor=request.user,
            request=request,
        )
    except agenda.AgendaError as exc:
        form.add_error(None, str(exc))
        return form, None
    n = len(items)
    words = f"Meeting scheduled with {n} item{'s' if n != 1 else ''} on its agenda."
    if meeting.kind == MeetingKind.EXECUTIVE:
        words += " Executive sessions are not noticed to owners."
    elif sent is not None:
        from comms import owner_comms

        words = format_html(
            '{} The owners\' notice is drafted. {} on <a href="{}">its page</a>, then email and '
            "paper go out together.",
            words,
            owner_comms.approvers_line(),
            reverse("owner_communication", args=[sent.pk]),
        )
    else:
        from governance import services as gov

        short = gov.notice_shortfall_days(meeting)
        words += " Draft the owners' notice from the meeting page."
        if short:
            days = "1 day" if short == 1 else f"{short} days"
            first = f"{gov.notice_fits_on(meeting):%B %-d, %Y}"
            words += (
                f" Today is already {days} short of the notice the rules require. The first day "
                f"that still leaves enough time is {first}."
            )
    messages.success(request, words)
    return form, meeting


def _documents_choices(user):
    from documents.models import Document

    # Newest first (D-PICKER): the searchable picker lists them in this order.
    return (
        Document.objects.for_user(user)
        .filter(archived=False)
        .select_related("folder")
        .order_by("-created_at", "-pk")[:300]
    )


@login_required
def board_agenda(request):
    """The agenda inbox: items awaiting the board, newest sources first fed
    in. POST adds an item (board or manager)."""
    _board(request.user)
    schedule_form = None
    if request.method == "POST" and request.POST.get("action") == "schedule":
        schedule_form, meeting = _schedule(request)
        if meeting is not None:
            return redirect(workspace_url(meeting, "agenda"))
    form = ItemForm(request.POST if request.method == "POST" and schedule_form is None else None)
    if request.method == "POST" and schedule_form is None:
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
                    return redirect(workspace_url(meeting, "agenda"))
                return redirect("agenda_item", pk=item.pk)
    else:
        agenda.sync_sources()
    show = "done" if request.GET.get("show") == "done" else "open"
    items = agenda.inbox(request.user, show=show)
    can_schedule = policy.can(request.user, "agenda.send") and policy.can(
        request.user, "meeting.manage"
    )
    if can_schedule and schedule_form is None:
        schedule_form = _schedule_form_class()()
    ticked = set(_ids(request.POST.getlist("items"))) if schedule_form is not None else set()
    counted = [i for i in agenda.mark_withheld(request.user, items) if not i.withheld_here]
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
            "consent_counts": agenda.open_consent_counts(counted) if show == "open" else {},
            "kind_labels": {i.pk: agenda.kind_label(i.kind) for i in items},
            "waiting": len(agenda.awaiting_signature(request.user)),
            "can_schedule": can_schedule,
            "schedule_form": schedule_form if can_schedule else None,
            "schedule_items": _waiting_rows(request.user, ticked) if can_schedule else [],
        },
        status=400 if schedule_form is not None and schedule_form.errors else 200,
    )


def _waiting_rows(user, ticked=frozenset()) -> list[dict]:
    """The items that can go on a meeting now, for the tick list: whether
    an executive session may take each, and why not."""
    rows = []
    for item in agenda.waiting_for_a_meeting(user):
        exec_ok = agenda.executive_allowed(item)
        why = ""
        if not exec_ok:
            why = (
                "Decided only at a meeting owners may attend"
                if item.kind in agenda.open_meeting_kinds()
                else "Public item: not for an executive session"
            )
        rows.append(
            {
                "item": item,
                "kind": agenda.kind_label(item.kind),
                "executive_ok": exec_ok,
                "why_not_executive": why,
                "ticked": item.pk in ticked,
            }
        )
    return rows


def _item_or_404(user, pk) -> AgendaItem:
    _board(user)
    return get_object_or_404(
        AgendaItem.objects.for_user(user).select_related("meeting", "resolution"), pk=pk
    )


def _source_status(item) -> str:
    source = agenda_sources.source_for(item)
    obj = agenda_sources.source_object(item) if source is not None else None
    return source.status(obj) if obj is not None else ""


@login_required
@require_POST
def put_source_on_agenda(request, key, pk):
    """0.91.0 (D204): "Put on the board agenda" from a violation, invoice,
    disbursement, approval-rule notice or resale certificate page, with an
    optional board meeting to decide it at."""
    from governance import record_sources

    policy.require(request.user, "agenda.prepare")
    raw = request.POST.get("meeting", "")
    meeting_id = _ids([raw])[0] if raw and _ids([raw]) else None
    try:
        item = record_sources.put_on_agenda(
            key, pk, meeting_id=meeting_id, actor=request.user, request=request
        )
    except LookupError:
        raise Http404 from None
    except (agenda.AgendaError, conflicts.OwnMatterError) as exc:
        messages.error(request, str(exc))
        source = agenda_sources.SOURCES.get(key)
        obj = source.visible(request.user, pk) if source is not None else None
        return redirect(source.url(obj) if obj is not None else "board_agenda")
    if item.meeting_id:
        messages.success(request, "On the board meeting's agenda: the board decides it there.")
    else:
        messages.success(request, "On the board agenda: put it on a meeting from there.")
    return redirect("agenda_item", pk=item.pk)


# The governance calendar's pages that not everyone who reads the agenda may open
# (officer appointments link to People, tax duties to the Tax worksheet).
_CLOSED_LINKS = (("people", "person.manage"), ("tax_worksheet", "tax.view"))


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


def _vote_record_context(decision) -> dict | None:
    """Whether the decision has a vote record to download, and the kept one."""
    from governance import vote_record

    result = getattr(decision, "result", None) if decision is not None else None
    if result is None or not vote_record.eligible(result):
        return None
    record = vote_record.record_for(result)
    return {
        "record": record,
        "verify_on": vote_record.verify_on(),
        "disputed_since": record is not None and vote_record.disputed_since(record),
    }


@login_required
@require_POST
def agenda_vote_record(request, pk):
    """The adopted decision's PDF record (D-VOTE-RECORD): made the first time
    anyone asks for it, then the same kept file every time."""
    from django.http import FileResponse

    from documents import services as documents
    from governance import vote_record

    item = _item_or_404(request.user, pk)
    if agenda.withheld_from(request.user, item):
        raise Http404
    decision = agenda.latest_decision(item)
    result = getattr(decision, "result", None) if decision is not None else None
    if result is None or not vote_record.eligible(result):
        raise Http404
    try:
        record = vote_record.get_or_make(result, actor=request.user, request=request)
    except vote_record.RecordError as exc:
        messages.error(request, str(exc))
        return redirect("agenda_item", pk=item.pk)
    if not documents.downloadable(record.version):
        messages.error(
            request,
            "This file was disposed of under the records retention schedule. Its record is kept."
            if documents.disposed(record.version)
            else "The vote record can't be downloaded until it passes a malware scan. "
            "Try again in a few minutes.",
        )
        return redirect("agenda_item", pk=item.pk)
    record_event(
        "agenda.vote_record_opened",
        actor=request.user,
        request=request,
        target=item,
        metadata={"decision_id": decision.pk, "record_id": record.pk},
    )
    response = FileResponse(
        record.version.file.open("rb"),
        as_attachment=True,
        filename=f"vote-record-{record.ref}.pdf",
        content_type="application/pdf",
    )
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
    return response


@login_required
@require_POST
def agenda_draft_motion(request):
    """ "Draft a motion" and "Draft a full resolution" (D-MOTION-DRAFT): the item's words
    back as a draft for the motion box. JSON only; nothing is saved."""
    from governance import motion_draft

    policy.require(request.user, "agenda.prepare", request=request)
    post = request.POST
    item = None
    if post.get("item"):
        item = _item_or_404(request.user, (_ids([post["item"]]) or [0])[0])
    # A form without the item's title (Send for approval) drafts from the saved item.
    saved = item is not None and "title" not in post
    try:
        result = motion_draft.draft(
            post.get("style", ""),
            title=item.title if saved else post.get("title", ""),
            description=item.description if saved else post.get("description", ""),
            notes=post.get("notes", ""),
            private=bool(post.get("private")),
            item=item,
            actor=request.user,
            request=request,
        )
    except motion_draft.MotionWordsError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)
    return JsonResponse({"ok": True, **result})


@login_required
def agenda_item(request, pk):
    item = _item_or_404(request.user, pk)
    user = request.user
    if agenda.withheld_from(user, item):
        return render(
            request,
            "governance/agenda/item_own.html",
            {"item": item},
            status=403 if request.method == "POST" else 200,
        )
    if request.method == "POST":
        done = _item_action(request, item)
        if done is not None:
            return done
        # Refused: the page again, with what was typed (#495 SIR-504).
        item = _item_or_404(user, pk)
    typed = request.POST.copy() if request.method == "POST" else {}
    if getattr(request, "motion_replaced", False) and agenda._from_an_old_page(
        item, typed.get("motion_text", ""), item.motion_text
    ):
        # The portal put new figures in it: those words would only be refused again.
        typed["motion_text"] = item.motion_text
    decision = agenda.latest_decision(item)
    open_consent = agenda._open_consent(item)
    me = agenda._person(user)
    tally = agenda.tally(open_consent) if open_consent else None
    own = conflicts.page_context(user, agenda._subject(item)) if agenda._subject(item) else {}
    # Signers who can no longer sign (now a party, or off the board, catch-up #304), and a
    # consent past its deadline that the job has not closed yet: neither is asked to sign.
    gone = agenda.unreachable_signers(open_consent) if open_consent else []
    past_deadline = bool(open_consent and open_consent.closes_at <= timezone.now())
    can_sign = bool(
        open_consent
        and not past_deadline
        and me is not None
        and me.pk in agenda.asked(open_consent)
        and policy.can(user, "agenda.decide")
        and me.pk not in {p.pk for p in gone}
        and me.pk not in agenda._signed(open_consent)
    )
    eligible, excluded = agenda.voters(item)
    # Setup mode on a test system (owner 2026-11-30): name who signs.
    setup_signers = []
    if open_consent is not None and open_consent.setup_seated:
        setup_signers = [
            "you" if me is not None and p.pk == me.pk else p.display_name
            for p in eligible
            if p.pk in open_consent.eligible
        ]
    topic = agenda.topic_request_for_item(item)
    label, url = _source_link(item)
    if any(url.startswith(reverse(n)) and not policy.can(user, p) for n, p in _CLOSED_LINKS):
        url = ""  # a calendar reminder's page that this person may not open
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
    # Each form gets back its own words: an unsaved motion never fills the box that is voted on.
    motions = dict.fromkeys(("edit", "send", "record_votes"), form.initial["motion_text"])
    motions[typed.get("action", "")] = typed.get("motion_text", "")
    if typed.get("action") == "edit":
        form = ItemForm(typed)
    for person in eligible:
        person.typed_vote = typed.get(f"vote_{person.pk}", "")
    # Only meetings still ahead, and of a kind this item may go on: an
    # open-meeting kind (the governing rule) never an executive session.
    now = timezone.now()
    kinds = agenda.meeting_kinds_for(item)
    meetings = (
        Meeting.objects.for_user(user)
        .filter(kind__in=kinds, status=MeetingStatus.SCHEDULED, starts_at__gt=now)
        .order_by("starts_at")[:20]
    )
    # Scheduled meetings left out, named with why (the owner's report: a
    # meeting that had started minutes before was silently not offered).
    skipped = []
    candidates = (
        Meeting.objects.for_user(user)
        .filter(kind__in=[MeetingKind.BOARD, MeetingKind.EXECUTIVE], status=MeetingStatus.SCHEDULED)
        .exclude(pk__in=[m.pk for m in meetings])
        .order_by("-starts_at")[:5]
    )
    for mt in candidates:
        if mt.starts_at <= now:
            skipped.append({"meeting": mt, "why": "it has already started"})
        elif mt.kind == MeetingKind.EXECUTIVE:
            skipped.append(
                {
                    "meeting": mt,
                    "why": "it is an executive session, and this is decided at a meeting "
                    "owners may attend"
                    if item.kind in agenda.open_meeting_kinds()
                    else "it is an executive session, for private items only",
                }
            )
    return render(
        request,
        "governance/agenda/item.html",
        {
            "item": item,
            "setup_signers": setup_signers,
            "kind_label": agenda.kind_label(item.kind),
            "topic_label": agenda.TOPIC_LABELS.get(item.private_topic, ""),
            "source_label": label,
            "source_url": url,
            "documents": agenda.item_documents(item, user),
            "decisions": list(BoardDecision.objects.filter(item=item).order_by("-pk")),
            "decision": decision,
            "summary": agenda._decision_summary(item, with_names=True),
            "vote_record": _vote_record_context(decision),
            "open_consent": open_consent,
            "tally": tally,
            "signers": agenda.consent_signers(open_consent, tally["votes"], me, gone)
            if open_consent
            else [],
            "still_needed": agenda.approvals_needed(open_consent, tally["approvals"])
            if open_consent
            else 0,
            "can_sign": can_sign,
            "past_deadline": past_deadline,
            "consent_stuck": open_consent is not None and agenda.consent_unreachable(open_consent),
            "consent_gone": gone,
            "consent_no_login": agenda.signers_without_login(open_consent)
            if open_consent is not None and not past_deadline
            else [],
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
            # 0.91.0 (D204): the record's own approval status (two-person steps).
            "source_status": _source_status(item),
            "is_open": item.state in OPEN_STATES,
            "eligible": eligible,
            "excluded": excluded,
            "form": form,
            "typed": typed,
            "motions": motions,
            # 0.222.0 (review G3): an ARC request referred to the board is decided by
            # whichever way the board decides, so each way says what is decided.
            "record_choices": agenda.outcome_asked(item) if item.state in OPEN_STATES else [],
            "typed_outcome": typed.get("record_outcome", "") if typed else "",
            "consent_outcome": agenda.outcome_label(item, open_consent.record_outcome)
            if open_consent is not None
            else "",
            "outcome_missing": agenda.outcome_missing(item),
            "typed_words": [
                typed[k]
                for k in ("title", "description", "motion_text", "private_reason")
                if typed.get(k)
            ]
            + [
                f"{person.display_name}: {VoteChoice(person.typed_vote).label}"
                for person in eligible
                if person.typed_vote in VoteChoice.values
            ],
            "typed_meeting": (_ids([typed.get("meeting", "")]) or [None])[0],
            "typed_documents": _ids(typed.getlist("documents")) if typed else [],
            "meetings": meetings,
            "skipped_meetings": skipped,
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
        status=400 if typed else 200,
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
    """The answer to a form on the item's page; None when a form with typed words was
    refused, so the page is shown again with them."""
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
            return None
        d = form.cleaned_data
        done = _ok(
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
        return back if done else None
    elif action == "send":
        path = post.get("path", "")
        meeting = None
        if path == DecisionPath.MEETING and post.get("meeting"):
            ids = _ids([post["meeting"]])
            meeting = Meeting.objects.for_user(user).filter(pk=ids[0] if ids else 0).first()
            if meeting is None:
                messages.error(request, "Choose a scheduled board meeting.")
                return None
        done = _ok(
            request,
            lambda: agenda.send(
                item,
                path=path,
                motion_text=post.get("motion_text", ""),
                meeting=meeting,
                record_outcome=post.get("record_outcome", ""),
                actor=user,
                request=request,
            ),
            "Sent to every serving board member for written consent."
            if path == DecisionPath.CONSENT
            else "Put on the meeting's agenda.",
        )
        return back if done else None
    elif action == "withdraw":
        _ok(request, lambda: agenda.withdraw_item(item, actor=user, request=request), "Withdrawn.")
    elif action == "consent_to_meeting":
        _ok(
            request,
            lambda: agenda.consent_to_meeting(item, actor=user, request=request),
            "The written consent is closed: the item shows where it goes next.",
        )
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
        _ok(
            request,
            lambda: agenda.apply_again(
                item, record_outcome=post.get("record_outcome", ""), actor=user, request=request
            ),
            "Applied.",
        )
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
        votes = {pk: post.get(f"vote_{pk}", "") for pk in _ids(post.getlist("people"))}
        done = _ok(
            request,
            lambda: agenda.record_meeting_votes(
                item,
                votes=votes,
                motion_text=post.get("motion_text", ""),
                record_outcome=post.get("record_outcome", ""),
                actor=user,
                request=request,
            ),
            "Votes recorded.",
        )
        return back if done else None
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
    """Approve or object to a written consent: the signed-in session is
    enough (D168, owner 2026-12-01; sign-in itself is always strong).
    Whether a fresh passkey or app check was recorded is kept on the vote."""
    item = _item_or_404(request.user, pk)
    policy.require(request.user, "agenda.decide")
    return _sign(request, item)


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
    """The meeting's board agenda, now the Agenda and Minutes steps of the
    meeting workspace (decision 3, WD-BOARD-022): a GET redirects there; the
    POSTs (order, notes, waiting items, publish) work here as before and
    return to the workspace."""
    _board(request.user)
    meeting = get_object_or_404(Meeting.objects.for_user(request.user), pk=pk)
    user = request.user
    if request.method != "POST":
        if request.GET.get("preview"):
            return redirect(workspace_url(meeting, "minutes", "preview=1") + "#publish")
        return redirect(workspace_url(meeting, "agenda"))
    action = request.POST.get("action", "")
    step = "agenda"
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
        step = "minutes"
        _ok(
            request,
            lambda: agenda.save_minutes_notes(
                meeting,
                public_notes=request.POST.get("public_notes", ""),
                private_notes=request.POST.get("private_notes"),
                actor=user,
                request=request,
            ),
            "Minutes notes saved.",
        )
    elif action == "add_items":
        n = len(_ids(request.POST.getlist("items")))
        _ok(
            request,
            lambda: (
                agenda.send_many_to_meeting(
                    _ids(request.POST.getlist("items")), meeting, actor=user, request=request
                )
                and None
            ),
            f"Put {n} item{'s' if n != 1 else ''} on this meeting's agenda.",
        )
    elif action == "add_suggested":
        # D197: the suggested agenda; the board picks which to add.
        from governance import agenda_suggest

        keys = [k for k in request.POST.getlist("suggested") if k][:60]
        if not all(agenda_suggest.well_formed(k) for k in keys):
            # E-7 of the 0.91.0 review: a malformed key is a bad request, never a 500.
            return HttpResponseBadRequest("A suggestion could not be read.")
        _ok(
            request,
            lambda: agenda_suggest.add(meeting, keys, actor=user, request=request) and None,
            f"Added {len(keys)} suggestion{'s' if len(keys) != 1 else ''} to this meeting's "
            "agenda.",
        )
    elif action == "publish":
        step = "minutes"
        if _ok(
            request,
            lambda: agenda.publish(meeting, actor=user, request=request),
            "Published to owners: the agenda and minutes are in Documents and the meeting archive.",
        ):
            return redirect("meetings_archive_meeting", pk=meeting.pk)
    else:
        raise Http404
    return redirect(workspace_url(meeting, step))


def _suggested(meeting, user) -> list:
    """The suggested agenda (D197), grouped: [(group, [suggestions])]."""
    from governance import agenda_suggest

    groups: dict[str, list] = {}
    for s in agenda_suggest.suggestions(meeting, user):
        groups.setdefault(s.group, []).append(s)
    return list(groups.items())


def workspace_url(meeting, step: str, extra: str = "") -> str:
    """The meeting workspace opened at one step (decision 3)."""
    from django.urls import reverse

    query = f"step={step}" + (f"&{extra}" if extra else "")
    return f"{reverse('meeting_detail', args=[meeting.pk])}?{query}"


def meeting_agenda_context(request, meeting) -> dict:
    """The Agenda and Minutes steps' context (was the meeting agenda page)."""
    user = request.user
    if not policy.can(user, "agenda.view"):
        return {"can_agenda": False}
    return {
        "items": agenda.mark_withheld(user, agenda.meeting_items(meeting)),
        # D-FORWARD: items brought forward from this meeting to an earlier one.
        "forwarded_away": agenda.mark_withheld(user, agenda.brought_forward_away(meeting, user)),
        "draft": agenda.minutes_draft(meeting, viewer=user),
        "preview": agenda.publication_content(meeting) if request.GET.get("preview") else None,
        "publication": agenda.latest_publication(meeting),
        "can_prepare": policy.can(user, "agenda.prepare"),
        "can_publish": policy.can(user, "agenda.publish")
        and meeting.status == MeetingStatus.HELD
        and meeting.kind != MeetingKind.EXECUTIVE
        and not agenda.live_minutes_waiting(meeting),
        "started": timezone.now() >= meeting.starts_at,
        # An executive session takes private items only: the form starts ticked.
        "form": ItemForm(
            initial={"private": True} if meeting.kind == MeetingKind.EXECUTIVE else None
        ),
        "documents": _documents_choices(user),
        "topic_labels": agenda.TOPIC_LABELS,
        # Add several waiting items at once (owner 2026-11-30), while the
        # meeting is still ahead; the item page adds one during it.
        "suggested": _suggested(meeting, user),
        "add_rows": _waiting_rows(user)
        if policy.can(user, "agenda.send")
        and meeting.status == MeetingStatus.SCHEDULED
        and timezone.now() < meeting.starts_at
        and meeting.kind in (MeetingKind.BOARD, MeetingKind.EXECUTIVE)
        else [],
    }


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


@login_required
def decisions_waiting(request):
    """Moved (D134): Decisions waiting for you is one page for every kind,
    ``core.decisions_views``; old bookmarks and emailed links land there."""
    from core import decisions

    if not decisions.may_open(request.user):
        _board(request.user)
        policy.require(request.user, "agenda.decide")
    url = reverse("decisions")
    if request.GET.get("review"):
        url += "?review=1"
    return redirect(url)
