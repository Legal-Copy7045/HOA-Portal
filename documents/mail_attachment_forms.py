"""The attachment on the forms that write a mailing (D-MAIL-ATTACH), and the page that
opens it.

A file chosen in a browser is lost when the page is shown again (a preview, a mistake
elsewhere on the form, Save as draft). So the view stores it first (``received``) and
the form carries its number in a hidden field from then on."""

from __future__ import annotations

from django import forms
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.urls import reverse
from django.utils.html import format_html
from django.utils.http import content_disposition_header

from audit.services import record_event
from documents import mail_attachments
from documents.attachments import pdf_response

FIELDS = ("attachment", "attachment_id", "attachment_was", "attachment_remove")


def received(request):
    """(the form's data, what was wrong with the file): an upload is stored and named in
    ``attachment_id``. Only after the view checked that the person may write here."""
    data, problem = request.POST.copy(), ""
    upload = request.FILES.get("attachment")
    if upload:
        try:
            made = mail_attachments.add(upload, actor=request.user, request=request)
        except mail_attachments.AttachmentError as exc:
            problem = str(exc)
        else:
            data["attachment_id"] = str(made.pk)
    elif data.get("attachment_remove"):
        data["attachment_id"] = ""
    data.pop("attachment_remove", None)
    return data, problem


class AttachmentFormMixin(forms.Form):
    """``cleaned_data["attachment"]`` is the ``MailAttachment``, or None. ``kept``: the id
    of the one already on what is being changed, whoever uploaded it."""

    attachment = forms.FileField(
        label="Attachment (PDF, optional)",
        required=False,
        widget=forms.FileInput(attrs={"accept": "application/pdf,.pdf"}),
        help_text=mail_attachments.HELP,
    )
    attachment_id = forms.CharField(required=False, widget=forms.HiddenInput)
    # The one the page was opened with: a draft saved from two pages keeps the last choice.
    attachment_was = forms.CharField(required=False, widget=forms.HiddenInput)
    attachment_remove = forms.BooleanField(required=False, label="Take this attachment off")

    def __init__(self, *args, user=None, kept=None, problem: str = "", takes=True, **kwargs):
        super().__init__(*args, **kwargs)
        self._problem = problem
        self._user, self._kept = user, kept
        if not takes:
            for name in FIELDS:
                del self.fields[name]
            return
        named = (self.data if self.is_bound else self.initial).get("attachment_id")
        self.fields["attachment_was"].initial = self.initial.get("attachment_id", "")
        self.attached = mail_attachments.chosen(user, named, kept=kept) if user else None
        if self.attached is None:
            del self.fields["attachment_remove"]
        else:
            self.fields["attachment"].label = "Attachment (PDF)"
            self.fields["attachment"].help_text = format_html(
                'Attached now: <a href="{}" target="_blank" rel="noopener" '
                'data-testid="attached-now">{}</a>. Choose another file to replace it.',
                reverse("mail_attachment", args=[self.attached.pk]),
                self.attached.words,
            )
        first = [n for n in self.fields if n not in FIELDS]
        if "body" in first:
            at = first.index("body") + 1
            self.order_fields([*first[:at], *FIELDS, *first[at:]])

    def clean(self):
        cleaned = super().clean()
        if "attachment" not in self.fields:
            return cleaned
        named = cleaned.pop("attachment_id", "")
        cleaned.pop("attachment_remove", None)
        cleaned.pop("attachment_was", None)
        cleaned["attachment"] = self.attached
        if self._problem:
            self.add_error("attachment", self._problem)
        elif named and self.attached is None:
            self.add_error("attachment", "Choose the attachment again.")
        return cleaned


@login_required
def mail_attachment(request, pk):
    """The attachment as owners get it; 404 for anyone who may not read what it goes with."""
    found = mail_attachments.open_to(request.user, pk)
    if found is None:
        raise Http404
    try:
        name, data, _type = mail_attachments.email_file(found)
    except mail_attachments.AttachmentError as exc:
        raise Http404 from exc
    record_event(
        "mail_attachment.opened",
        actor=request.user,
        request=request,
        target=found,
        metadata={"attachment_id": found.pk},
    )
    response = pdf_response(data, "attachment.pdf")
    response["Content-Disposition"] = content_disposition_header(True, name)
    response["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return response
