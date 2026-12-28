import contextlib

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from comms import drafts, event_types, owner_comms, services
from comms.models import Announcement, AnnouncementRead, Audience, Event, SavedDraft
from core import policy
from documents.mail_attachment_forms import AttachmentFormMixin, received


class AnnouncementForm(AttachmentFormMixin):
    title = forms.CharField(max_length=200)
    body = forms.CharField(widget=forms.Textarea(attrs={"rows": 6}))
    audience = forms.ChoiceField(choices=Audience.choices[:2])
    urgent = forms.BooleanField(required=False)
    # Optional (owner, 2026-12-02): after this day it leaves the dashboard
    # and stays here, marked expired. Set only when publishing.
    expires_at = forms.DateField(
        label="Take it off the dashboard after (optional)",
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
        help_text="It stays on Announcements, marked expired. Leave blank to keep it until "
        "newer news replaces it.",
    )
    # Owner 2026-12-07: ticked, the announcement becomes an owner notice. Who
    # sends it is its approval rule's (D-SIMPLER: one board member, the writer
    # too, after seeing the cost); then it is published and the same text is
    # mailed to the homes that get paper.
    also_mail = forms.BooleanField(
        label="Also mail this to paper homes",
        required=False,
        help_text="The next page shows how many letters go out and what they cost. Once it is "
        "sent from there, it is published and owners who get paper letters are mailed the same "
        "text.",
    )
    # D-PRELAUNCH (owner 2026-12-18): while the pre-launch message hold is
    # on, the board may send this one announcement past it, with a fresh check
    # (D-ASK: its writer may; the Approval rules can ask for another).
    prelaunch = forms.BooleanField(
        label="Send now, before launch (pre-launch send)",
        required=False,
        help_text="The pre-launch message hold is on. Checked, this goes past it: by email to "
        "every owner with an email address on file, by paper letter to the rest. You see who "
        "gets it and confirm on the next page. Everything else stays held.",
    )
    # Urgent texts (streamlining): only when the "sms" feature is on and the
    # person may send them (sms.send_urgent); otherwise the fields are removed.
    send_text = forms.BooleanField(required=False)
    text_message = forms.CharField(
        label="Text message (optional)",
        required=False,
        max_length=300,
        widget=forms.Textarea(attrs={"rows": 2, "maxlength": 300}),
        help_text="Up to 300 characters; the title is used if left blank. No names, "
        "addresses, amounts or anything about one home. The text links to this announcement.",
    )

    # D-VOLUNTEER: link to an open volunteer activity (feature "volunteering" on).
    volunteer_activity = forms.ChoiceField(
        label="Link to a volunteer activity (optional)",
        required=False,
        help_text="The announcement shows a Pick a turn button, and its email says that "
        "volunteering needs a login. Mailed on paper too, or sent before launch, it says in "
        "words how to volunteer instead of showing the button.",
    )

    def __init__(
        self,
        *args,
        can_text: bool = False,
        opted_in: int = 0,
        can_mail: bool = False,
        can_prelaunch: bool = False,
        activities=(),
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self.activities = list(activities)
        if self.activities:
            self.fields["volunteer_activity"].choices = [("", "None")] + [
                (str(a.pk), a.title) for a in self.activities
            ]
        else:
            del self.fields["volunteer_activity"]
        if not can_mail:
            del self.fields["also_mail"]
        if not (can_mail and can_prelaunch):
            del self.fields["prelaunch"]
        self.can_text = can_text
        self.opted_in = opted_in
        self.fields["audience"].widget.attrs["data-send-who"] = "1"  # named in the question
        if can_text:
            self.fields["send_text"].label = f"Also send as an urgent text ({opted_in} opted in)"
            # Said in the question before it goes (D-ASK).
            self.fields["send_text"].widget.attrs["data-send-how"] = f"by text to {opted_in}"
        else:
            del self.fields["send_text"]
            del self.fields["text_message"]

    def clean(self):
        from comms import sms

        data = super().clean()
        pk = data.get("volunteer_activity") or ""
        data["volunteer_activity"] = next(
            (a for a in getattr(self, "activities", []) if str(a.pk) == pk), None
        )
        if data.get("also_mail"):
            if data.get("audience") != Audience.MEMBERS:
                self.add_error("also_mail", "Only an announcement to members is mailed.")
            if data.get("send_text"):
                self.add_error(
                    "send_text", "Send the urgent text with an announcement that is not mailed."
                )
        if not (self.can_text and data.get("send_text")):
            return data
        # Checked before publishing, so a text that cannot go out never
        # leaves a published announcement behind.
        if not sms.can_send():
            self.add_error("send_text", "Text messages are not set up yet (no provider).")
            return data
        if not self.opted_in:
            self.add_error("send_text", "Nobody has opted in to text messages yet.")
            return data
        if data.get("audience") != Audience.MEMBERS:
            self.add_error(
                "send_text", "Texts go to everyone who opted in: choose all owners as the audience."
            )
            return data
        try:
            data["text_message"] = sms.check_message(
                data.get("text_message") or data.get("title") or ""
            )
        except sms.SmsError as exc:
            self.add_error("text_message", str(exc))
        return data


class EventForm(forms.Form):
    title = forms.CharField(max_length=200)
    starts_at = forms.DateTimeField(widget=forms.DateTimeInput(attrs={"type": "datetime-local"}))
    ends_at = forms.DateTimeField(
        required=False, widget=forms.DateTimeInput(attrs={"type": "datetime-local"})
    )
    location = forms.CharField(max_length=200, required=False, label="Place")
    join_url = forms.CharField(
        label="Link to join online",
        max_length=500,
        required=False,
        widget=forms.URLInput(attrs={"placeholder": "https://"}),
        help_text="Optional. Shown only to people who can see the event, never in emails.",
    )
    description = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 3}))
    audience = forms.ChoiceField(choices=Audience.choices[:2])
    acorn_look = forms.ChoiceField(
        label="Acorn's look on the day",
        required=False,
        help_text="Optional. Acorn, the help assistant, dresses for the event on its day.",
    )

    def __init__(self, *args, **kwargs):
        from community.acorn_looks import EVENT_LOOKS

        kwargs.setdefault("auto_id", "event_%s")
        super().__init__(*args, **kwargs)
        self.fields["acorn_look"].choices = [("", "None"), *EVENT_LOOKS.items()]

    def clean_join_url(self):
        from comms.calendar_links import clean_join_url

        return clean_join_url(self.cleaned_data.get("join_url"))

    def clean(self):
        data = super().clean()
        if data.get("ends_at") and data.get("starts_at") and data["ends_at"] < data["starts_at"]:
            self.add_error("ends_at", "An event cannot end before it starts.")
        return data


@login_required
def announcements(request):
    policy.require(request.user, "announcement.view")
    can_text = _can_text(request)
    opted_in = 0
    if can_text:
        from community.services import sms_recipients

        opted_in = len(sms_recipients())
    can_mail = policy.can(request.user, "owner_comms.draft")
    from comms import mailhold

    activities = _volunteer_activities(request)
    initial = {}
    chosen = request.GET.get("volunteer", "")
    if request.method == "GET" and chosen:
        activity = next((a for a in activities if str(a.pk) == chosen), None)
        if activity is not None:
            initial = {
                "volunteer_activity": str(activity.pk),
                "title": f"Volunteers wanted: {activity.title}"[:200],
                "body": (activity.subtitle + "\n\n" if activity.subtitle else "")
                + activity.sign_up_words,
            }
    draft = drafts.find(
        request.user, drafts.ANNOUNCEMENT, (request.POST or request.GET).get("draft")
    )
    if request.method == "GET" and draft is not None:
        initial = draft.data
    data, problem = None, ""
    if request.method == "POST":
        policy.require(request.user, "announcement.publish")
        data, problem = received(request)
    form = AnnouncementForm(
        data,
        user=request.user,
        problem=problem,
        can_text=can_text,
        opted_in=opted_in,
        can_mail=can_mail,
        can_prelaunch=mailhold.active(),
        activities=activities,
        initial=initial,
    )
    if request.method == "GET" and draft is not None:
        _say_what_is_gone(request, form, draft)
    if request.method == "POST":
        if drafts.asked(request):
            if problem:  # the words are kept all the same
                messages.error(request, problem)
            return _save_draft(request, drafts.ANNOUNCEMENT, "announcements", post=data) or (
                _announcements_page(request, form, draft, unsaved=True)
            )
        previewing = request.POST.get("step") == "preview_pdf"
        if form.is_valid():
            data = dict(form.cleaned_data)
            send_text = data.pop("send_text", False)
            text = data.pop("text_message", "")
            prelaunch = data.pop("prelaunch", False)
            volunteer_activity = data.pop("volunteer_activity", None)
            if volunteer_activity is not None and (data.get("also_mail") or prelaunch):
                # On paper there is no button: say where to go (owner 2026-12-18:
                # volunteering needs a login; ask the board for one).
                data["body"] = (
                    data["body"].rstrip() + "\n\nTo volunteer, sign in to the portal and choose "
                    "Volunteer. If you don't have a login yet, contact the board to ask for one."
                )
            elif volunteer_activity is not None:
                data["volunteer_activity"] = volunteer_activity
            mailed = data.pop("also_mail", False) or prelaunch
            if previewing:
                return _announcement_letter_preview(request, form, data, mailed, prelaunch, draft)
            if mailed:
                try:
                    comm = services.draft_mailed_announcement(
                        actor=request.user, request=request, prelaunch=prelaunch, **data
                    )
                except services.CommsError as exc:
                    form.add_error(None, str(exc))
                else:
                    from comms import owner_comms

                    rule = owner_comms.rule_of(comm)
                    drafts.done(request.user, drafts.ANNOUNCEMENT, named=request.POST.get("draft"))
                    # D-SIMPLER: the writer who may send it reads it and its price next.
                    mine = not owner_comms.approval_refusal(comm, request.user, request, shown=True)
                    messages.success(
                        request,
                        "Ready to send. Check the letters and the cost, then press Send it."
                        if mine
                        else "Drafted as a pre-launch send. "
                        f"{owner_comms.approvers_line(owner_comms.PRELAUNCH_RULE)}, with a fresh "
                        "check; nothing goes out before that."
                        if prelaunch
                        else f"Drafted. {owner_comms.approvers_line(rule)}; then it is "
                        "published and mailed to the homes that get paper.",
                    )
                    return redirect("owner_communication", pk=comm.pk)
                return _announcements_page(request, form, draft)
            try:
                announcement = services.publish_announcement(
                    actor=request.user, request=request, **data
                )
            except services.CommsError as exc:
                form.add_error(None, str(exc))
            else:
                drafts.done(request.user, drafts.ANNOUNCEMENT, named=request.POST.get("draft"))
                messages.success(request, "Published. Members are being emailed a link.")
                if send_text:
                    _send_text(request, announcement, text)
                return redirect("announcements")
    return _announcements_page(request, form, draft)


def _save_draft(request, kind, page, *args, key="", post=None, own_file=None):
    """Keep the form as a draft and go back to its page; None when there is nothing to keep."""
    try:
        draft = drafts.save(request.user, kind, post or request.POST, key=key, own_file=own_file)
    except drafts.DraftError as exc:
        messages.error(request, str(exc))
        return None
    words = "Saved as a draft. Nothing was sent; only you see it."
    if draft.below:
        words += " You had saved another one here since, so these words are below it."
    if draft.two_files:
        words += " It has the attachment you chose just now, not the earlier one."
    messages.success(request, words)
    return redirect(page, *args)


def _say_what_is_gone(request, form, draft):
    """A choice kept in the draft that can't be made any more: say so, never change it quietly."""
    if lost := drafts.no_longer_offered(form, draft):
        messages.warning(
            request, f"Check this draft: what you chose for {', '.join(lost)} isn't offered now."
        )


@login_required
@require_POST
def draft_delete(request, kind, pk):
    """Delete one's own draft (anyone else's is 404)."""
    from comms import threads

    draft = get_object_or_404(SavedDraft, pk=pk, user=request.user, kind=kind)
    if request.POST.get("draft", drafts.ref(draft)) != drafts.ref(draft):
        messages.error(
            request,
            "Not deleted: this draft was saved again since you opened that page. Look at it "
            "first, then delete it.",
        )
    else:
        draft.delete()
        messages.success(request, "Draft deleted.")
    if kind == drafts.CORRECTION:
        return redirect("announcement_detail", draft.key)
    if kind == drafts.REPLY:
        thread_kind, _, of = draft.key.rpartition("-")
        return redirect(threads.DETAIL_URLS[thread_kind], of)
    return redirect("announcements" if kind == drafts.ANNOUNCEMENT else "urgent_notice")


def _announcement_letter_preview(request, form, data, mailed: bool, prelaunch: bool, draft):
    """Preview the letter (PDF), owner 2026-12-22: the letters this would
    mail, opened in a new tab before anything is submitted. It publishes,
    drafts and records nothing, whatever else is on the form."""
    from documents.attachments import pdf_response

    if not mailed:
        form.add_error(None, "Check the box to mail this announcement, then preview the letter.")
        return _announcements_page(request, form, draft)
    try:
        pdf = services.preview_mailed_announcement(
            title=data["title"],
            body=data["body"],
            audience=data["audience"],
            expires_at=data.get("expires_at"),
            prelaunch=prelaunch,
            attachment=data.get("attachment"),
            actor=request.user,
        )
    except services.CommsError as exc:
        form.add_error(None, str(exc))
        return _announcements_page(request, form, draft)
    response = pdf_response(pdf, "announcement-letter-preview.pdf")
    response["Content-Disposition"] = 'inline; filename="announcement-letter-preview.pdf"'
    return response


def _volunteer_activities(request):
    """Open volunteer activities an announcement may link to (feature on)."""
    from core import features

    if not features.enabled("volunteering", request):
        return []
    from operations.volunteering import linkable_activities

    return linkable_activities()


def _announcements_page(request, form, draft=None, *, unsaved=False):
    items = Announcement.objects.for_user(request.user)[:100]
    read = set(
        AnnouncementRead.objects.filter(user=request.user).values_list("announcement_id", flat=True)
    )
    hidden = services.hidden_ids(request.user)
    now = timezone.now()
    return render(
        request,
        "comms/announcements.html",
        {
            "items": [(a, a.pk in read) for a in items],
            "hidden": hidden,
            "now": now,
            "form": form,
            "can_publish": policy.can(request.user, "announcement.publish"),
            "can_preview_letter": "also_mail" in form.fields
            and policy.can(request.user, "mail.print"),
            "open_form": bool(form.errors)
            or bool(request.GET.get("volunteer"))
            or bool(draft)
            or unsaved,
            # Its words are only on this page: leaving asks.
            "unsaved": unsaved or request.method == "POST",
            "draft": draft,
            "drafts": drafts.mine(request.user, drafts.ANNOUNCEMENT),
        },
    )


def _can_text(request) -> bool:
    """The urgent-text box: the "sms" feature on and sms.send_urgent."""
    from comms import sms

    return sms.available(request) and policy.can(request.user, "sms.send_urgent")


def _send_text(request, announcement, text: str) -> None:
    """Queue the urgent text linking to the new announcement. The service
    checks sms.send_urgent again; a refusal leaves the announcement published."""
    from comms import sms

    try:
        notice = sms.send_urgent_notice(
            actor=request.user,
            message=text,
            link=f"announcement:{announcement.pk}",
            request=request,
        )
    except sms.SmsError as exc:
        kept = f" You wrote: {text}"  # they have the most drafts one may keep (#810)
        with contextlib.suppress(drafts.DraftError):  # the words are not lost (#789)
            link = f"announcement:{announcement.pk}"
            drafts.save(request.user, drafts.URGENT_TEXT, {"message": text, "link": link})
            kept = " Its words are kept as a draft under Urgent texts."
        messages.error(request, f"The announcement is published, but no text was sent: {exc}{kept}")
    else:
        n = notice.recipients
        messages.success(request, f"Urgent text sending to {n} {'people' if n != 1 else 'person'}.")


@login_required
def announcement_detail(request, pk):
    announcement = get_object_or_404(Announcement.objects.for_user(request.user), pk=pk)
    services.mark_read(announcement, request.user)
    return _announcement_page(request, announcement)


class CorrectionForm(AttachmentFormMixin):
    title = forms.CharField(max_length=200)
    body = forms.CharField(label="Message", widget=forms.Textarea(attrs={"rows": 8}))


def _announcement_page(request, announcement, form=None, *, unsaved=False):
    from core import features

    readable = Announcement.objects.for_user(request.user)
    can_change = policy.can(request.user, "announcement.publish")
    # Read past a correction that was itself taken down and corrected.
    corrected = (
        Announcement.objects.all()._noted().standing_correction(announcement.corrected_by)
        if announcement.corrected_by
        else None
    )
    can_correct = can_change and corrected is None and announcement.from_committee_id is None
    draft = None
    if can_change:
        draft = drafts.mine(request.user, drafts.CORRECTION, str(announcement.pk)).first()
    if can_correct and form is None:
        title = announcement.title
        if not title.startswith("Correction: "):
            title = f"Correction: {title}"[:200]
        form = CorrectionForm(
            user=request.user,
            kept=announcement.attachment_id,
            initial=draft.data
            if draft
            else {
                "title": title,
                "body": announcement.body,
                "attachment_id": str(announcement.attachment_id or ""),
            },
        )
    refused = ""
    if unsaved and not can_correct:  # somebody else's went first: no box to give the words back in
        refused = request.POST.get("body", "")
        if corrected is not None and refused.split() == corrected.body.split():
            refused = ""  # their own, pressed twice: it was posted
        for error in form.non_field_errors():
            messages.error(request, error)
    return render(
        request,
        "comms/announcement_detail.html",
        {
            "a": announcement,
            "volunteer_on": features.enabled("volunteering", request),
            "can_change": can_change,
            "form": form if can_correct else None,
            "correction": corrected,
            "draft": draft,
            "unsaved": unsaved,
            "refused": refused,
            "corrects": readable.filter(corrected_by=announcement.pk).first(),
        },
    )


# An announcement also mailed goes out as an owner notice, which has its own emails and letters.
STILL_GOING = (
    "Its emails not sent yet are stopped. Its letters waiting on Paper mail still go out unless "
    "you cancel them there."
)


@login_required
@require_POST
def announcement_correct(request, pk):
    """Post a correction to a published announcement (issue 698)."""
    announcement = get_object_or_404(Announcement.objects.for_user(request.user), pk=pk)
    policy.require(request.user, "announcement.publish")
    posted, problem = received(request)
    form = CorrectionForm(
        posted, user=request.user, kept=announcement.attachment_id, problem=problem
    )
    key = str(announcement.pk)
    if drafts.asked(request):
        if problem:
            messages.error(request, problem)
        # Corrected meanwhile: kept all the same, and shown with the announcement to copy from.
        return _save_draft(
            request,
            drafts.CORRECTION,
            "announcement_detail",
            announcement.pk,
            key=key,
            post=posted,
            own_file=announcement.attachment_id,
        ) or _announcement_page(request, announcement, form, unsaved=True)
    if form.is_valid():
        try:
            correction = services.correct_announcement(
                announcement, actor=request.user, request=request, **form.cleaned_data
            )
        except services.CommsError as exc:
            form.add_error(None, str(exc))
        else:
            drafts.done(request.user, drafts.CORRECTION, key, request.POST.get("draft"))
            words = "Correction posted. Members are being emailed a link; the old one says so."
            if announcement.communication_id:
                words += f" {STILL_GOING}"
            messages.success(request, words)
            return redirect("announcement_detail", pk=correction.pk)
    return _announcement_page(request, announcement, form, unsaved=True)


@login_required
@require_POST
def announcement_take_down(request, pk):
    """Take an announcement down, or put it back (issue 698)."""
    announcement = get_object_or_404(Announcement.objects.for_user(request.user), pk=pk)
    policy.require(request.user, "announcement.publish")
    down = request.POST.get("action") != "put_back"
    try:
        services.set_taken_down(announcement, down=down, actor=request.user, request=request)
    except services.CommsError as exc:
        messages.error(request, str(exc))
        return redirect("announcement_detail", pk=announcement.pk)
    if down:
        words = "Taken down. Owners no longer see it; the board still does."
        words += " Emails already sent can't be taken back."
        if announcement.communication_id:
            words += f" {STILL_GOING}"
        if services.shown_again(announcement):
            words += " The announcement it corrected is shown again: take that one down too if it "
            words += "is wrong."
    else:
        words = "Put back. Owners see it again."
        left = (
            owner_comms.emails_left(announcement.communication)
            if (announcement.communication_id)
            else ""
        )
        if left == "waiting":
            words += " Its emails that had not gone out yet are sent after all."
        elif left == "stopped":
            words += " Some of its emails were stopped while it was down and are not sent by "
            words += "themselves: to send them, post it again as a new announcement."
    messages.success(request, words)
    return redirect("announcement_detail", pk=announcement.pk)


@login_required
def announcement_pdf(request, pk):
    """An announcement that was also mailed (0.83.0, owner 2026-12-07): the
    same letter content as a PDF, for anyone who may read the announcement
    (others: 404). Announcements that were not mailed have no letter."""
    from django.http import Http404

    from comms import owner_comms
    from documents.attachments import pdf_response
    from documents.mail_attachments import AttachmentError

    announcement = get_object_or_404(Announcement.objects.for_user(request.user), pk=pk)
    if announcement.communication_id is None:
        raise Http404
    try:
        data = owner_comms.letter_pdf(announcement.communication)
    except AttachmentError as exc:
        messages.error(request, str(exc))
        return redirect("announcement_detail", pk=announcement.pk)
    return pdf_response(data, f"announcement-{announcement.pk}.pdf")


@login_required
def calendar(request):
    """One calendar for events and meetings (D49): filter All / Meetings /
    Events, and Past meetings with their approved minutes. Meetings open
    their meeting page; executive sessions appear only in the board's view."""
    policy.require(request.user, "calendar.view")
    form = EventForm(request.POST or None)
    if request.method == "POST":
        policy.require(request.user, "calendar.manage")
        if form.is_valid():
            try:
                services.create_event(actor=request.user, request=request, **form.cleaned_data)
            except services.CommsError as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(request, "Event added.")
                return redirect("calendar")
        # Invalid: the page again with the form open and what was typed.
    return render_calendar(request, form=form)


CALENDAR_FILTERS = [
    ("all", "All"),
    ("meetings", "Meetings"),
    ("events", "Events"),
    ("past", "Past meetings"),
]


def render_calendar(request, *, form=None, meeting_form=None, status=200):
    """The Calendar page; also used by governance.views.meetings to show a
    refused "New meeting" form again with what was typed."""
    from django.utils import timezone

    from comms import calendar_links

    user = request.user
    shown = request.GET.get("type", "all")
    if request.GET.get("view") == "past":
        shown = "past"
    if shown not in dict(CALENDAR_FILTERS):
        shown = "all"
    can_manage = policy.can(user, "calendar.manage")
    can_meet = policy.can(user, "meeting.manage") and policy.can(user, "meeting.view")
    if form is None:
        form = EventForm()
    if meeting_form is None and can_meet:
        from governance.views import MeetingForm

        meeting_form = MeetingForm()
    opening = request.GET.get("new", "")
    open_event = bool(form.errors) or (opening == "event" and can_manage)
    open_meeting = bool(meeting_form is not None and meeting_form.errors) or (
        opening == "meeting" and can_meet
    )
    rows, past = [], []
    if shown == "past":
        past = _past_meetings(user)
    else:
        rows = _calendar_rows(user, shown)
    for row in rows:
        row["cal"] = calendar_links.menu(row["item"], row["ics_url"])
    return render(
        request,
        "comms/calendar.html",
        {
            "rows": rows,
            "past": past,
            "shown": shown,
            "filters": CALENDAR_FILTERS,
            "going": _going(user),
            "bookings": _bookings(request) if shown in ("all", "events") else [],
            "form": form,
            "meeting_form": meeting_form if can_meet else None,
            "can_manage": can_manage,
            "can_meet": can_meet,
            "open_event": open_event,
            "open_meeting": open_meeting,
            "now": timezone.now(),
        },
        status=status,
    )


def _calendar_rows(user, shown: str) -> list[dict]:
    """Coming events and meetings this person may see, soonest first. A
    meeting's event is shown as the meeting (it opens the meeting page)."""
    from django.urls import reverse
    from django.utils import timezone

    from comms import calendar_links
    from governance import services as governance

    since = timezone.now() - timezone.timedelta(hours=6)
    events = list(services.upcoming(user)[:200])
    by_event = governance.meetings_for_events([e.pk for e in events], user)
    made_by_meetings = _meeting_events()
    rows = []
    for e in events:
        meeting = by_event.get(e.pk)
        if meeting is not None:
            rows.append(_meeting_row(meeting, event=e))
        elif e.pk not in made_by_meetings:
            rows.append(
                {
                    "kind": "event",
                    "type": event_types.for_event(e),
                    "event": e,
                    "title": e.title,
                    "starts_at": e.starts_at,
                    "ends_at": e.ends_at,
                    "place": e.location,
                    "online": bool(e.join_url),
                    "cancelled": e.cancelled,
                    "url": reverse("event_detail", args=[e.pk]),
                    "item": calendar_links.item_for_event(e),
                    "ics_url": reverse("event_ics", args=[e.pk]),
                }
            )
    for m in governance.upcoming_meetings_off_calendar(user, since)[:200]:
        rows.append(_meeting_row(m))
    if shown == "meetings":
        rows = [r for r in rows if r["kind"] == "meeting"]
    elif shown == "events":
        rows = [r for r in rows if r["kind"] == "event"]
    rows.sort(key=lambda r: r["starts_at"])
    return rows[:200]


def _meeting_row(meeting, event=None) -> dict:
    from django.urls import reverse

    from comms import calendar_links

    return {
        "kind": "meeting",
        "type": event_types.for_meeting(meeting),
        "meeting": meeting,
        "event": event,
        "title": meeting.title,
        "kind_label": meeting.get_kind_display(),
        "executive": meeting.kind == "executive",
        "starts_at": meeting.starts_at,
        "ends_at": meeting.ends_at,
        "place": meeting.location,
        "online": bool(meeting.join_url),
        "cancelled": meeting.status == "cancelled",
        # 0.89.0 (owner): a held meeting stays on the Calendar, labeled Held, but
        # leaves Coming up and This week.
        "held": meeting.status == "held",
        "url": reverse("meeting_detail", args=[meeting.pk]),
        "item": calendar_links.item_for_meeting(meeting),
        "ics_url": reverse("meeting_ics", args=[meeting.pk]),
    }


def _past_meetings(user) -> list[dict]:
    """Past meetings with minutes: approved minutes for everyone who may see
    the meeting; the board and manager also see draft minutes (D34-fixgov)."""
    from django.utils import timezone

    from documents.models import Document
    from governance import services as governance

    staff = policy.can(user, "meeting.manage")
    out = []
    rows = governance.past_meetings(user, timezone.now())
    with_file = set(
        Document.objects.for_user(user)
        .filter(
            pk__in=[r["meeting"].minutes_document_id for r in rows],
            current_version__isnull=False,
        )
        .values_list("pk", flat=True)
    )
    for row in rows:
        m = row["meeting"]
        out.append(
            {
                "meeting": m,
                "approval": row["approval"],
                "minutes_id": m.minutes_document_id if (row["approval"] or staff) else None,
                # 0.106.0 review BUG-011: straight to the file only when it has one.
                "minutes_file": m.minutes_document_id in with_file,
            }
        )
    return out


@login_required
def event_ics(request, pk):
    """The event as an .ics file for the person's own calendar, after
    sign-in and through the event's own scoping (404 otherwise). An event a
    meeting made is the meeting's file (same UID as on the meeting page)."""
    from comms import calendar_links

    policy.require(request.user, "calendar.view")
    event = get_object_or_404(Event.objects.for_user(request.user), pk=pk)
    from governance.services import meeting_for_event

    meeting = meeting_for_event(event, request.user)
    item = (
        calendar_links.item_for_meeting(meeting)
        if meeting is not None
        else calendar_links.item_for_event(event)
    )
    return calendar_links.ics_response(item)


def _meeting_events() -> set[int]:
    """Events a meeting made: they are cancelled from the meeting page."""
    from governance.services import meeting_event_ids

    return meeting_event_ids()


def _going(user) -> set[int]:
    from comms.rsvp import going_event_ids

    return going_event_ids(user)


def _bookings(request) -> list[dict]:
    """Confirmed common-area bookings (no names) when reservations are on."""
    from core import features

    if not features.enabled("reservations", request):
        return []
    if not policy.can(request.user, "reservation.view"):
        return []
    from community.reservations import calendar_entries

    return calendar_entries(request.user)


@login_required
@require_POST
def event_cancel(request, pk):
    policy.require(request.user, "calendar.manage")
    event = get_object_or_404(Event.objects.for_user(request.user), pk=pk)
    if event.pk in _meeting_events():
        messages.error(request, "This is a meeting: cancel it from the meeting page.")
        return redirect("calendar")
    try:
        services.cancel_event(event, actor=request.user, request=request)
    except services.CommsError as exc:
        messages.error(request, str(exc))
    # The button is on the event's own page (owner 2026-12-07): back to it.
    return redirect("event_detail", pk=event.pk)


@login_required
@require_POST
def thread_post(request, kind, pk):
    """Post on a subject's thread; the subject is fetched through its own
    scoping first, so out-of-scope subjects are 404."""
    from django.urls import reverse

    from comms import threads

    if kind not in threads.KINDS:
        from django.http import Http404

        raise Http404
    obj = threads.subject_for(kind, pk, request.user)
    key = f"{kind}-{obj.pk}"
    back = reverse(threads.DETAIL_URLS[kind], args=[obj.pk]) + "#thread"
    if drafts.asked(request):
        acc = threads.access(kind, obj, request.user)  # as threads.post: no box, no draft
        if not (acc.post_internal if request.POST.get("internal") == "on" else acc.post):
            words = request.POST.get("body", "").strip()
            why = "You can read this thread but not post to it."
            messages.error(request, f"{why} You wrote: {words}" if words else why)
            return redirect(back)
        saved = _save_draft(request, drafts.REPLY, back, key=key)
        if saved is None and (words := request.POST.get("body", "").strip()):
            messages.info(request, f"You wrote: {words}")  # too long to keep (#789)
        return saved or redirect(back)
    try:
        threads.post(
            kind,
            obj,
            body=request.POST.get("body", ""),
            internal=request.POST.get("internal") == "on",
            actor=request.user,
            request=request,
        )
    except threads.ThreadError as exc:
        words = request.POST.get("body", "").strip()[: drafts.MAX_CHARS]
        # The page may have no box any more (#789): what was written is given back.
        messages.error(request, f"{exc} You wrote: {words}" if words else str(exc))
    else:
        drafts.done(request.user, drafts.REPLY, key, request.POST.get("draft"))
        messages.success(request, "Message posted.")
    return redirect(back)


@login_required
def faq(request):
    from comms.models import FaqEntry

    policy.require(request.user, "announcement.view")
    can_manage = policy.can(request.user, "faq.manage")
    if request.method == "POST":
        policy.require(request.user, "faq.manage")
        entry = None
        if request.POST.get("pk"):
            entry = get_object_or_404(FaqEntry, pk=request.POST["pk"])
        try:
            services.save_faq(
                question=request.POST.get("question", ""),
                answer=request.POST.get("answer", ""),
                category=request.POST.get("category", ""),
                sort_order=request.POST.get("sort_order") or 100,
                published=request.POST.get("published") == "on",
                entry=entry,
                actor=request.user,
                request=request,
            )
        except (services.CommsError, ValueError) as exc:
            text = str(exc) if isinstance(exc, services.CommsError) else "Check the order number."
            messages.error(request, text)
        else:
            messages.success(request, "Saved.")
        return redirect("faq")
    entries = FaqEntry.objects.all() if can_manage else FaqEntry.objects.filter(published=True)
    q = " ".join((request.GET.get("q") or "").split())[:100]
    if q:
        from django.db.models import Q

        entries = entries.filter(Q(question__icontains=q) | Q(answer__icontains=q))
    groups: dict[str, list] = {}
    for e in entries:
        groups.setdefault(e.category or "General", []).append(e)
    return render(request, "comms/faq.html", {"groups": groups, "can_manage": can_manage, "q": q})


@login_required
@require_POST
def announcement_dashboard(request, pk):
    """Hide an announcement from my own dashboard, or show it there again
    (owner, 2026-12-02): this login only; out of audience is 404."""
    announcement = get_object_or_404(Announcement.objects.for_user(request.user), pk=pk)
    hide = request.POST.get("action") != "show"
    services.set_dashboard_hidden(announcement, request.user, hidden=hide)
    messages.success(
        request,
        "Hidden from your dashboard. It stays on Announcements."
        if hide
        else "It shows on your dashboard again.",
    )
    back = request.POST.get("next", "")
    from django.utils.http import url_has_allowed_host_and_scheme

    if back and url_has_allowed_host_and_scheme(back, allowed_hosts={request.get_host()}):
        return redirect(back)
    return redirect("announcements")


@login_required
@require_POST
def thread_email_confirm(request, kind, pk, email_id):
    """ "Confirm and add to the thread" (association inbox, 0.70.0): an emailed
    reply held because the mail server could not confirm its sender is added
    to its thread by someone who works the Inbox, after reading it. The item
    is fetched through its own scoping (out of scope: 404), the email through
    the Inbox's (``inbox.act``); the board side of that thread only (never
    one's own matter)."""
    from django.http import Http404
    from django.urls import reverse

    from comms import threads

    if kind not in threads.HELD_KINDS:
        raise Http404
    obj = threads.subject_for(kind, pk, request.user)
    email = threads.held_email_for(kind, obj, email_id, request.user)
    try:
        threads.confirm_held_email(kind, obj, email, actor=request.user, request=request)
    except threads.ThreadError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Added to the thread.")
    return redirect(reverse(threads.DETAIL_URLS[kind], args=[obj.pk]) + "#thread")
