"""Save as draft for what a person writes and sends (D-DRAFTS, owner 2026-12-25):
announcements, corrections, urgent texts and message replies. A draft is seen and
opened only by the one who wrote it, whatever their role; saving one sends nothing
and asks nothing. It goes when it is sent, deleted or left alone for 60 days."""

from __future__ import annotations

import datetime

from django.db import transaction
from django.utils import timezone

from accounts.models import User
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
        "attachment_id",
    ),
    CORRECTION: ("title", "body", "attachment_id"),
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


def ref(draft) -> str:
    """What a form filled from ``draft`` carries: which one, and as it was saved when."""
    return f"{draft.pk}-{draft.saved_at:%Y%m%d%H%M%S%f}"


def find(user, kind: str, named, key: str = "") -> SavedDraft | None:
    """The draft ``named``, by id or by ``ref``, whatever was saved into it since."""
    pk = str(named or "").partition("-")[0]
    if not pk.isdecimal() or len(pk) > 18:
        return None
    return mine(user, kind, key).filter(pk=int(pk)).first()


def save(user, kind: str, post, *, key: str = "", own_file=None) -> SavedDraft:
    """Keep what is in the form now, in the draft it was filled from (``post["draft"]``).
    One saved again since from another page is never written over: these words become a
    draft of their own, or go below the newer ones where there is one draft each.
    ``own_file``: the attachment of what is being corrected, which every page starts with."""
    named = post.get("draft") or ""
    data = {name: post.get(name, "").replace("\0", "") for name in KINDS[kind] if post.get(name)}
    if any(len(value) > MAX_CHARS for value in data.values()):
        raise DraftError(
            f"This is too long to keep as a draft: at most {MAX_CHARS:,} characters. "
            "Nothing was cut."
        )
    if not any(data.get(name, "").strip() for name in WRITTEN):
        raise DraftError("Write something first, then save it as a draft.")
    below = two_files = False
    # Chosen, or taken off, by the person: not only what the page started with.
    file = data.get("attachment_id", "")
    chose_file = bool(post.get("attachment_changed")) or file not in ("", str(own_file or ""))
    with transaction.atomic():
        # One save at a time for each person: the limits hold for a double press too.
        User.objects.select_for_update().filter(pk=user.pk).first()
        draft = find(user, kind, named, key)  # None: sent or deleted meanwhile, so a new one
        if draft is not None and ref(draft) != named:
            draft = None
        if draft is None and kind in ONE_EACH:
            draft = mine(user, kind, key).first()
            if draft is not None:
                two_files = chose_file and draft.data.get("attachment_id", "") != file
                data, below = _below(draft.data, data, chose_file=chose_file), True
        if draft is None and mine(user, kind, key).count() >= MOST:
            raise DraftError(f"You have {MOST} drafts here. Delete one first.")
        draft = draft or SavedDraft(user=user, kind=kind, key=key)
        draft.data, draft.saved_at = data, timezone.now()
        draft.save()
    draft.below, draft.two_files = below, two_files  # for the page's words
    return draft


def _below(kept: dict, new: dict, *, chose_file: bool = False) -> dict:
    """``new`` below what is ``kept``. An internal note among them keeps it all internal."""
    was, now = kept.get("body", ""), new.get("body", "").strip()
    title, other = kept.get("title", ""), new.get("title", "").strip()
    # With the other title kept below it, or above it as this function writes it.
    ends = (now, f"{now}\n\n{other}", f"{other}\n{now}" if other else now)
    pressed_twice = was.strip() in ends or was.rstrip().endswith(tuple(f"\n\n{e}" for e in ends))
    if now and not pressed_twice:
        if title and other and other != title.strip():
            now = f"{other}\n{now}"  # a correction's title, which has one box
        was = f"{was}\n\n{now}" if was.strip() else now
    elif title and other and other != title.strip() and other not in was.splitlines():
        was = f"{was}\n\n{other}" if was.strip() else other  # only the title differs (#789)
    if len(was) > MAX_CHARS:
        raise DraftError("You saved a longer draft here on another page. Nothing was changed.")
    out = {**new, **kept, "body": was}
    if chose_file:  # there can only be one: the last choice, also none
        out["attachment_id"] = new.get("attachment_id", "")
    return out


def done(user, kind: str, key: str = "", named=None) -> None:
    """It was sent: the draft its form was filled from goes, never another one, and never
    words saved into it since from another page."""
    with transaction.atomic():
        User.objects.select_for_update().filter(pk=user.pk).first()  # as save
        draft = find(user, kind, named, key)
        if draft is not None and ref(draft) == named:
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
