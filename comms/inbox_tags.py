"""Inbox tags (0.73.0, owner 2026-12-04): categories the board files email
under ("Maintenance", "Snow removal"...).

- The board keeps the list (``inbox.configure``): create, archive, unarchive;
  never deleted. A board member may also create one while filing.
- Filing (one email or several) asks for at least one active tag; filing
  under an item may carry tags too. The tags sit on the filing action
  (``InboxActionTag``, append-only); changing them is a new ``retag`` action
  with the whole new set, so the history stays. An email's current tags are
  those of its newest tagged action.
- Audit by ids only (tag names are the board's words, not personal data, but
  the events still carry ids)."""

from __future__ import annotations

import re
import unicodedata

from django.db import IntegrityError, transaction
from django.db.models import Count, OuterRef, Subquery
from django.utils import timezone

from audit.services import record_event
from comms.models import InboundEmail, InboxAction, InboxActionKind, InboxActionTag, InboxTag
from core import policy
from core.scoping import system_access

NAME_MAX = 40
DESCRIPTION_MAX = 200
MAX_PER_FILING = 10
_BAD = re.compile(r"[<>\x00-\x1f\x7f]")


class TagError(ValueError):
    """A refused tag change; the message is safe to show."""


def _hidden_characters(text: str) -> bool:
    """Control, format (bidirectional overrides, zero-width), line or
    paragraph separators, private-use or unpaired characters (review F9)."""
    return any(unicodedata.category(c) in _HIDDEN for c in text)


_HIDDEN = {"Cc", "Cf", "Zl", "Zp", "Co", "Cs", "Cn"}


def clean_name(name: str) -> str:
    name = " ".join(unicodedata.normalize("NFKC", name or "").split())
    if not name:
        raise TagError("Give the tag a name.")
    if len(name) > NAME_MAX:
        raise TagError(f"Keep tag names to {NAME_MAX} characters.")
    if _BAD.search(name) or _hidden_characters(name):
        raise TagError("Use plain words for a tag name (no < or > and no hidden characters).")
    return name


def key_of(name: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", name or "").split()).lower()


def active_tags():
    return InboxTag.objects.filter(active=True)


def may_manage(user) -> bool:
    return policy.can(user, "inbox.configure")


def create_tag(name: str, actor, *, description: str = "", request=None) -> tuple[InboxTag, bool]:
    """A new tag (board). An active tag of the same name is returned as it is
    (``created`` False); an archived one is refused (unarchive it instead)."""
    policy.require(actor, "inbox.configure")
    name = clean_name(name)
    description = " ".join(unicodedata.normalize("NFKC", description or "").split())
    if len(description) > DESCRIPTION_MAX:
        raise TagError(f"Keep the description to {DESCRIPTION_MAX} characters.")
    if _BAD.search(description) or _hidden_characters(description):
        raise TagError("Use plain words for the description (no < or >).")
    existing = InboxTag.objects.filter(name_key=key_of(name)).first()
    if existing is not None:
        if not existing.active:
            raise TagError(f"“{existing.name}” is archived: unarchive it in Community settings.")
        return existing, False
    try:
        with transaction.atomic():
            tag = InboxTag.objects.create(
                name=name, name_key=key_of(name), description=description, created_by=actor
            )
    except IntegrityError as exc:  # created at the same moment by someone else
        tag = InboxTag.objects.filter(name_key=key_of(name)).first()
        if tag is None:
            raise TagError("That tag could not be saved.") from exc
        return tag, False
    record_event("inbox.tag_created", actor=actor, request=request, metadata={"tag_id": tag.pk})
    return tag, True


def set_active(tag: InboxTag, *, active: bool, actor, request=None) -> InboxTag:
    policy.require(actor, "inbox.configure")
    if tag.active == active:
        return tag
    tag.active = active
    if active:
        tag.archived_by, tag.archived_at = None, None
    else:
        tag.archived_by, tag.archived_at = actor, timezone.now()
    tag.save(update_fields=["active", "archived_by", "archived_at"])
    record_event(
        "inbox.tag_unarchived" if active else "inbox.tag_archived",
        actor=actor,
        request=request,
        metadata={"tag_id": tag.pk},
    )
    return tag


def chosen(ids) -> list[InboxTag]:
    """The active tags among ``ids`` (form values), at most ``MAX_PER_FILING``."""
    clean = []
    for v in ids or ():
        try:
            clean.append(int(v))
        except (TypeError, ValueError):
            continue
    clean = list(dict.fromkeys(clean))
    if len(clean) > MAX_PER_FILING:
        raise TagError(f"Choose at most {MAX_PER_FILING} tags.")
    return list(active_tags().filter(pk__in=clean))


def attach(action: InboxAction, tags) -> None:
    """Put ``tags`` on ``action`` (the action was just made by the caller)."""
    with system_access("inbox tags"):
        for tag in tags:
            InboxActionTag.objects.get_or_create(action=action, tag=tag)


def retag(email: InboundEmail, tags, actor, *, request=None) -> InboxAction:
    """Change a sorted email's tags: a new ``retag`` action with the new set."""
    from comms import inbox

    policy.require(actor, "inbox.act")
    tags = list(tags)
    if not tags:
        raise TagError("Choose at least one tag.")
    with system_access("inbox retag"):
        email = InboundEmail.objects.for_user(actor).filter(pk=email.pk).first()
        if email is None:
            raise TagError("Not found.")
        if inbox.current_state(email) in ("inbox", "junk_deleted"):
            raise TagError("File the email first.")
        with transaction.atomic():
            action = InboxAction.objects.create(
                email=email, kind=InboxActionKind.RETAG, actor=actor
            )
            attach(action, tags)
    record_event(
        "inbox.retagged",
        actor=actor,
        request=request,
        metadata={
            "email_id": email.pk,
            "tag_ids": ",".join(str(t.pk) for t in sorted(tags, key=lambda t: t.pk)),
        },
    )
    return action


# --- Reading the current tags ----------------------------------------------------------------


def _latest_tagged_action():
    return Subquery(
        InboxAction.objects.unscoped("inbox current tags")
        .filter(email=OuterRef("pk"), pk__in=InboxActionTag.objects.values("action_id"))
        .order_by("-at", "-id")
        .values("pk")[:1]
    )


def with_tag_action(rows):
    """Annotate email rows with ``tag_action`` (their newest tagged action),
    once."""
    if "tag_action" in rows.query.annotations:
        return rows
    with system_access("inbox tags"):
        return rows.annotate(tag_action=_latest_tagged_action())


def current_tags(emails) -> dict[int, list[InboxTag]]:
    """email id -> its current tags (archived ones included), for a page of rows."""
    ids = [e.pk for e in emails]
    if not ids:
        return {}
    with system_access("inbox tags"):
        latest = dict(
            InboundEmail.objects.unscoped("inbox tags")
            .filter(pk__in=ids)
            .annotate(tag_action=_latest_tagged_action())
            .values_list("pk", "tag_action")
        )
        links = InboxActionTag.objects.filter(
            action_id__in=[a for a in latest.values() if a]
        ).select_related("tag")
        by_action: dict[int, list[InboxTag]] = {}
        for link in links:
            by_action.setdefault(link.action_id, []).append(link.tag)
    return {pk: sorted(by_action.get(a, []), key=lambda t: t.name_key) for pk, a in latest.items()}


def filter_by_tag(rows, tag: str):
    """Rows whose current tags include ``tag`` (an id), or with none ("none")."""
    rows = with_tag_action(rows)
    if tag == "none":
        return rows.filter(tag_action__isnull=True)
    try:
        tag_id = int(tag)
    except (TypeError, ValueError):
        return rows
    with system_access("inbox tags"):
        actions = InboxActionTag.objects.filter(tag_id=tag_id).values("action_id")
    return rows.filter(tag_action__in=actions)


def counts(rows) -> tuple[list[tuple[InboxTag, int]], int]:
    """(tag, count) for the current tags of ``rows`` (tags with mail only) and
    how many rows have no tag."""
    rows = with_tag_action(rows)
    actions = rows.exclude(tag_action__isnull=True).values("tag_action")
    with system_access("inbox tags"):
        per = dict(
            InboxActionTag.objects.filter(action_id__in=actions)
            .values_list("tag_id")
            .annotate(n=Count("id"))
        )
    tags = list(InboxTag.objects.filter(pk__in=per))
    untagged = rows.filter(tag_action__isnull=True).count()
    return [(t, per[t.pk]) for t in tags], untagged


def search(rows, q: str):
    """``rows`` annotated with their current tags and a Q matching an email
    whose current tags include one named like ``q`` (review F10: never a tag
    it no longer has)."""
    from django.db.models import Q

    rows = with_tag_action(rows)
    with system_access("inbox tags"):
        actions = InboxActionTag.objects.filter(tag__name__icontains=q).values("action_id")
    return rows, Q(tag_action__in=actions)
