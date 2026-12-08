"""Meeting packets (M5): built in the Packet step of the meeting workspace
(decision 3), downloaded as a .zip from the meeting page."""

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect

from core import policy
from documents.models import Document
from governance import packets
from governance.models import Meeting, MeetingKind, MeetingPacket, PacketVariant


class PacketForm(forms.Form):
    minutes = forms.ModelChoiceField(
        queryset=Document.objects.none(),
        required=False,
        label="Draft minutes for approval",
        help_text="From Documents, category Minutes. Listed first in the attachment index.",
    )
    attachments = forms.ModelMultipleChoiceField(
        queryset=Document.objects.none(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
        label="Attachments",
    )

    def __init__(self, *args, user, meeting, variant, **kwargs):
        super().__init__(*args, prefix=variant, **kwargs)
        self.variant = variant
        choices = packets.attachment_choices(user, variant)
        self.fields["attachments"].queryset = choices
        # The agenda's own documents start ticked (b068, WD-BOARD-023), only
        # those this packet may hold.
        agenda_ids = packets.agenda_document_ids(meeting, owners=variant == PacketVariant.OWNER)
        self.fields["attachments"].initial = list(
            choices.filter(pk__in=agenda_ids).values_list("pk", flat=True)
        )
        if variant == PacketVariant.BOARD:
            self.fields["minutes"].queryset = packets.minutes_choices(user)
            self.fields["minutes"].initial = packets.default_draft_minutes(user, meeting)
        else:
            del self.fields["minutes"]
            self.fields["attachments"].help_text = "Only documents every owner can already see."

    def clean_attachments(self):
        chosen = self.cleaned_data["attachments"]
        if len(chosen) > packets.MAX_ATTACHMENTS:
            raise forms.ValidationError(f"Attach at most {packets.MAX_ATTACHMENTS} documents.")
        return chosen


def packet_forms(user, meeting, data=None, posted=None) -> dict:
    """One builder form per variant this meeting has (executive sessions: the
    board packet only); ``posted`` is the variant ``data`` was sent for."""
    variants = [PacketVariant.BOARD]
    if meeting.kind != MeetingKind.EXECUTIVE:
        variants.append(PacketVariant.OWNER)
    return {
        v: PacketForm(data if posted == v else None, user=user, meeting=meeting, variant=v)
        for v in variants
    }


def packet_context(user, meeting, *, forms_by_variant=None, posted=None) -> dict:
    """The Packet step of the meeting workspace (was the packet page)."""
    if not policy.can(user, "meeting.packet_build"):
        return {}
    forms_by_variant = forms_by_variant or packet_forms(user, meeting)
    return {
        "packet_forms": [(v, PacketVariant(v).label, f) for v, f in forms_by_variant.items()],
        "open_variant": posted,
        "packet_history": MeetingPacket.objects.filter(meeting=meeting)
        .exclude(variant=PacketVariant.AUDITOR)
        .select_related("version", "built_by")
        .prefetch_related("items"),
    }


@login_required
def meeting_packet(request, pk):
    """Build a packet: the Packet step of the meeting workspace (decision 3).
    A GET redirects there; the POST builds here as before and returns to the
    workspace, or draws it again with the form's errors."""
    from governance.agenda_views import workspace_url

    policy.require(request.user, "meeting.packet_build")
    meeting = get_object_or_404(Meeting.objects.for_user(request.user), pk=pk)
    if request.method != "POST":
        return redirect(workspace_url(meeting, "packet"))
    posted = request.POST.get("variant")
    forms_by_variant = packet_forms(request.user, meeting, request.POST, posted)
    if posted not in forms_by_variant:
        raise Http404
    form = forms_by_variant[posted]
    if form.is_valid():
        minutes = form.cleaned_data.get("minutes")
        try:
            packets.build_packet(
                meeting,
                variant=posted,
                attachment_ids=[d.pk for d in form.cleaned_data["attachments"]],
                minutes_id=minutes.pk if minutes else None,
                actor=request.user,
                request=request,
            )
        except packets.PacketError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(
                request,
                "Board packet saved in Documents (board only)."
                if posted == PacketVariant.BOARD
                else "Owner packet published: owners can open it from the meeting page.",
            )
            return redirect(workspace_url(meeting, "packet"))
    from governance.views import render_meeting

    return render_meeting(
        request,
        meeting,
        step="packet",
        packet=packet_context(
            request.user, meeting, forms_by_variant=forms_by_variant, posted=posted
        ),
    )


@login_required
def meeting_packet_zip(request, pk, packet_id):
    meeting = get_object_or_404(Meeting.objects.for_user(request.user), pk=pk)
    packet = packets.packet_for(request.user, meeting, packet_id)
    if packet is None:
        raise Http404
    try:
        stream, filename = packets.packet_zip(packet, user=request.user, request=request)
    except packets.PacketError as exc:  # includes PacketBusy (rate limit)
        messages.error(request, str(exc))
        return redirect("meeting_detail", pk=meeting.pk)
    # Streamed chunk by chunk (SEC-002): the archive is never held in memory.
    response = StreamingHttpResponse(stream, content_type="application/zip")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return response
