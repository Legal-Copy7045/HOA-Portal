"""Save as draft for what a person writes and sends (D-DRAFTS, owner 2026-12-25):
announcements, corrections, urgent texts and message replies. A draft is seen and
opened only by the one who wrote it, whatever their role; saving one sends nothing
and asks nothing. It goes when it is sent, deleted or left alone for 60 days."""

from __future__ import annotations

import datetime

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from comms.models import SavedDraft

ANNOUNCEMENT = "announcement"
CORRECTION = "correction"
URGENT_TEXT = "urgent_text"
REPLY = "reply"
# The fields each kind keeps, in the names of its own form.
KINDS = {
    ANNOUNCEMENT: (
        "title",
        "body",
        "audience",
        "urgent",
        "expires_at",
        "also_mail",
        "prelaunch",
        "send_text",
        "text_message",
        "volunteer_activity",
    ),
    CORRECTION: ("title", "body"),
    URGENT_TEXT: ("message", "link"),
    REPLY: ("body", "internal"),
}
# What somebody typed; the rest are choices, which alone are nothing to keep.
WRITTEN = ("title", "body", "message", "text_message")
ONE_EACH = {CORRECTION, REPLY}  # one draft per announcement or thread
MOST = 20
MAX_CHARS = 20_000
KEEP_DAYS = 60  # since it was last saved; as held messages (mailhold_release.EXPIRE_DAYS)
STEP = "save_draft"  # the button: name="step" value="save_draft"


class DraftError(Exception):
    pass


def asked(request) -> bool:
    return request.method == "POST" and request.POST.get("step") == STEP


def mine(user, kind: str, key: str = ""):
    return SavedDraft.objects.filter(user=user, kind=kind, key=key)


def find(user, kind: str, pk, key: str = "") -> SavedDraft | None:
    pk = str(pk or "")
    if not pk.isdecimal() or len(pk) > 18:
        return None
    return mine(user, kind, key).filter(pk=int(pk)).first()


def save(user, kind: str, post, *, key: str = "", draft=None) -> SavedDraft:
    """Keep what is in the form now; ``draft`` is the one being finished."""
    data = {name: post.get(name, "").replace("\0", "") for name in KINDS[kind] if post.get(name)}
    if any(len(value) > MAX_CHARS for value in data.values()):
        raise DraftError(
            f"This is too long to keep as a draft: at most {MAX_CHARS:,} characters. "
            "Nothing was cut."
        )
    if not any(data.get(name, "").strip() for name in WRITTEN):
        raise DraftError("Write something first, then save it as a draft.")
    with transaction.atomic():
        # One save at a time for each person: the limits hold for a double press too.
        get_user_model().objects.select_for_update().filter(pk=user.pk).first()
        if draft is not None:  # sent or deleted in another tab meanwhile: a new one
            draft = mine(user, kind, key).filter(pk=draft.pk).first()
        if draft is None and kind in ONE_EACH:
            draft = mine(user, kind, key).first()
        if draft is None and mine(user, kind, key).count() >= MOST:
            raise DraftError(f"You have {MOST} drafts here. Delete one first.")
        draft = draft or SavedDraft(user=user, kind=kind, key=key)
        draft.data, draft.saved_at = data, timezone.now()
        draft.save()
    return draft


def done(user, kind: str, key: str = "", pk=None) -> None:
    """It was sent: the draft its form was filled from goes, never another one."""
    if (draft := find(user, kind, pk, key)) is not None:
        draft.delete()


def purge() -> int:
    """Remove drafts nobody saved for ``KEEP_DAYS`` days: their writer may have lost the
    page they were on. Run daily (``comms.tasks.reconcile_sends``)."""
    before = timezone.now() - datetime.timedelta(days=KEEP_DAYS)
    return SavedDraft.objects.filter(saved_at__lt=before).delete()[0]


def no_longer_offered(form, draft) -> list[str]:
    """What is kept in ``draft`` that ``form`` doesn't offer any more: a choice by name,
    written words in full. Opened without a word, the send would quietly be another one."""
    from django import forms

    lost = []
    for name, value in draft.data.items():
        field = form.fields.get(name)
        if field is None:
            label = name.replace("_", " ")
            lost.append(f"{label} (\u201c{value}\u201d)" if name in WRITTEN else label)
        elif isinstance(field, forms.ChoiceField) and not field.valid_value(value):
            lost.append(str(field.label or name.replace("_", " ")).lower())
    return lost
