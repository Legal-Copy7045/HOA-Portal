"""Held messages kept for the board's review, and opening mail with them
(D178, owner 2026-12-08: "it should show what's waiting to be sent, and
give options to not send any/all/some items waiting to be sent").

Keeping (``keep_*``, called by ``comms.mailhold`` where it holds):

* one ``HeldPayload`` per held message (one recipient, one ``HeldMessage``
  count row): email (the message as the caller built it: subject, text,
  HTML, attachments, kind and the record it is about), a text, a push, or
  live paper mail (the mailing and its options, to queue the same send again
  through the print service);
* the content sealed to the background worker (``credentials.seal_for_worker``,
  "SP1": web seals but cannot open it) and a short summary (subject or first
  words) sealed under web's key (``credentials.seal_web``) for the review
  page: the portal's own sealing for stored sensitive values (D93, D-KEYS),
  bound to the held row's id. Without those keys nothing is kept ("keys"):
  never stored in the clear;
* sign-in mail (``core.email.signin_mail``: codes, links, recovery,
  invitations) and phone sign-in codes are counted but never kept ("signin"):
  they expire. The review says "invite again from People if needed".

Deciding (``decide``, the review page; a board member, a fresh passkey or
authenticator check): Send none, Send all or Send selected. Mail opens (the
hold goes off); what was not chosen, and what was never kept, gets an
append-only ``HeldOutcome`` "discarded" at once and its payload is cleared;
the chosen ones are queued for the worker (``run``). Audited by count only;
the board is emailed.

Sending (``run``, the worker): each chosen message goes out through its
normal channel after its recipient is checked again now (still an owner,
contact, board member or staff; the address or number still theirs and not
bouncing; consent for official notices, statements and texts); otherwise it
is skipped with a counted reason. Each gets its ``HeldOutcome`` and its
payload is cleared. An email the mail service did not take for now has no
outcome yet: its kept copy stays and ``resume_stalled`` tries it again, up
to ``GIVE_UP``. An owner notice that is skipped goes on paper instead. When
all are done the board is emailed a summary by count. The page follows the
job (``progress``). If the hold is switched on again meanwhile, the rest are
skipped ("hold_on"): the hold still holds.
"""

from __future__ import annotations

import base64
import contextlib
import datetime
import json
import logging
from dataclasses import dataclass, field

from django.db import transaction
from django.utils import timezone

from comms.mailhold import MailHoldError
from core import policy
from core.email import EmailUnavailable
from core.scoping import system_access

logger = logging.getLogger(__name__)

BODY_NAME = "HELD_MESSAGE"  # the sealed content's binding name (with the row id)
SUMMARY_NAME = "HELD_MESSAGE_SUMMARY"
MAX_BYTES = 8 * 1024 * 1024  # larger content is not kept ("large")
OLD_DAYS = 14  # older than this: a warning on the review page
# Held longer than this: discarded by the maintenance job, an append-only
# HeldOutcome "expired" (owner 2026-12-08, review 0.85.0 L3: a hold left on
# for months must not keep personal data in the database and its backups).
EXPIRE_DAYS = 60
EXPIRED_REASON = "age"
# An email the mail service does not take is kept and tried again, every 10
# minutes for a day and then every hour, until this long after the decision
# (within the 7 days ``resume_stalled`` and ``_busy_ids`` allow).
GIVE_UP = datetime.timedelta(days=6)
STOP_AFTER = 3  # failures in a row: mail is down, so this pass sends no more email
SIGNIN, KEYS, LARGE, UNKNOWN = "signin", "keys", "large", "unknown"

# Why a chosen message was skipped (counted; never an address).
REASONS = {
    "not_on_register": "not on the register now",
    "not_needed": "a reminder of something already done or decided",
    "not_current": "no longer an owner, contact, board member or staff",
    "address_changed": "the address is no longer theirs",
    "bouncing": "the address is bouncing",
    "no_consent": "they did not agree to this by email or text",
    "number_changed": "the number is no longer theirs",
    "no_device": "no device signed up for notifications now",
    "paper_refused": "the paper mailing could not be sent again",
    "owner_changed": (
        "a home was sold while it was held and the letter is not a notice to re-address: "
        "prepare it again if it is still needed"
    ),
    "not_sent": "the channel did not send it",
    "needs_price": (
        "DocuPost's price must be confirmed first: open the mailing on Paper mail, get the "
        "price and send it"
    ),
    "unreadable": "the kept copy could not be opened",
    "hold_on": "the message hold was switched on again",
    "gone": "nothing was kept",
}
# Why a message was not sent at all (discarded).
DISCARD_REASONS = {
    "not_chosen": "not chosen",
    SIGNIN: "sign-in message (expires)",
    KEYS: "not kept (the server's keys were missing)",
    LARGE: "not kept (too large)",
    UNKNOWN: "not kept",
    "before": "held before kept copies existed",
    EXPIRED_REASON: f"held over {EXPIRE_DAYS} days (discarded automatically)",
}
CHANNEL_WORDS = {
    "email": "Email",
    "text": "Text",
    "push": "Phone notification",
    "paper": "Paper letter",
    "code": "Sign-in code by phone",
}


RESUME_AFTER = datetime.timedelta(minutes=10)  # how often ``resume_stalled`` runs
OFTEN = datetime.timedelta(days=1)  # tried every time for this long, then once an hour
HOURLY = datetime.timedelta(hours=1)


class ReleaseError(MailHoldError):
    """Shown to the person as is."""


# --- Sealing --------------------------------------------------------------------------------


def _seal(row_id: int, content: dict, summary: dict) -> tuple[bytes, bytes]:
    from core import credentials

    body = json.dumps(content, separators=(",", ":"))
    if len(body) > MAX_BYTES:
        raise ValueError(LARGE)
    try:
        sealed = credentials.seal_for_worker(body, BODY_NAME, row_id)
        shown = credentials.seal_web(json.dumps(summary), SUMMARY_NAME, row_id)
    except credentials.CredentialError as exc:
        raise ValueError(KEYS) from exc
    return bytes(sealed), bytes(shown)


def open_body(payload) -> dict:
    """The kept content (the worker: only its root key opens it)."""
    from core import credentials

    text = credentials.unseal(bytes(payload.body), BODY_NAME, payload.held_id, use_web=False)
    return json.loads(text)


def open_summary(payload) -> dict:
    from core import credentials

    try:
        return json.loads(credentials.unseal(bytes(payload.summary), SUMMARY_NAME, payload.held_id))
    except Exception:  # shown as "(not readable here)"
        return {}


def _store(row, *, content: dict, summary: dict, person=None, user_id=None, source: str = ""):
    from comms.models import HeldPayload

    try:
        body, shown = _seal(row.pk, content, summary)
    except ValueError as exc:
        reason = str(exc) if str(exc) in (KEYS, LARGE) else UNKNOWN
        HeldPayload.objects.unscoped("store: held mail").create(
            held=row, kept=False, reason=reason, source=source[:40]
        )
        return
    HeldPayload.objects.unscoped("store: held mail").create(
        held=row,
        person_id=getattr(person, "pk", person),
        user_id=user_id,
        source=source[:40],
        summary=shown,
        body=body,
    )


# --- Keeping (called by comms.mailhold) ----------------------------------------------------


def keep_none(rows, *, reason: str = SIGNIN) -> None:
    from comms.models import HeldPayload

    for row in rows:
        HeldPayload.objects.unscoped("keep none: held mail").create(
            held=row, kept=False, reason=reason
        )


def _people_by_address() -> dict:
    from comms import bounces

    return bounces._known_addresses()


def _attachments(message) -> list[dict]:
    from email.mime.base import MIMEBase

    out = []
    for item in getattr(message, "attachments", None) or []:
        if isinstance(item, MIMEBase):
            name = item.get_filename() or "attachment"
            content = item.get_payload(decode=True) or b""
            mimetype = item.get_content_type()
        else:
            name, content, mimetype = [*list(item), None, None, None][:3]
            if isinstance(content, str):
                content = content.encode()
        out.append(
            {
                "name": str(name or "attachment")[:200],
                "data": base64.b64encode(content or b"").decode(),
                "mimetype": mimetype or "application/octet-stream",
            }
        )
    return out


def _email_content(message) -> dict:
    from core.email import KIND_HEADER, REF_HEADER

    original = getattr(message, "portal_original", message)
    skip = {"message-id", REF_HEADER.lower(), KIND_HEADER.lower(), "from"}
    headers = {
        str(k): str(v)
        for k, v in (getattr(original, "extra_headers", None) or {}).items()
        if str(k).lower() not in skip
    }
    alternatives = [
        [content, mimetype]
        for content, mimetype in getattr(original, "alternatives", None) or []
        if isinstance(content, str)
    ]
    from_email = getattr(original, "from_email", "") or ""
    return {
        "v": 1,
        "subject": str(original.subject or ""),
        "body": str(original.body or ""),
        "subtype": getattr(original, "content_subtype", "plain"),
        "from": from_email,
        "reply_to": list(getattr(original, "reply_to", None) or []),
        "headers": headers,
        "alternatives": alternatives,
        "attachments": _attachments(original),
        "kind": getattr(message, "portal_kind", "") or "other",
        "about": getattr(message, "portal_about", "") or "",
        # D-SENT-LIST: what the list of sent email may show once it is sent.
        "private": bool(getattr(message, "portal_private", True)),
        "audience": list(getattr(message, "portal_audience", ()) or ()),
    }


def _left_already(found) -> bool:
    """Whether the person a held email is kept under is on the register but
    no owner, contact, board member or staff at this moment."""
    from community.models import Person

    if not found:
        return False
    try:
        with system_access("held mail: recipient"):
            person = Person.objects.filter(pk=getattr(found[0], "pk", found[0])).first()
        return person is not None and not person.merged_into_id and not _current(person)
    except Exception as exc:  # the hold stands; it is then judged as an owner's
        logger.warning("mailhold.left_unknown", extra={"exc_type": type(exc).__name__})
        return False


def keep_email(message, removed, rows, *, signin: bool = False) -> None:
    """One payload per held recipient (``rows`` from ``note_held``)."""
    if signin:
        keep_none(rows, reason=SIGNIN)
        return
    from comms import bounces

    content = _email_content(message)
    known = _people_by_address()
    for row, address in zip(rows, removed, strict=False):
        found = known.get(bounces.address_hash(address))
        _store(
            row,
            # "left": written to someone who had already left (a previous
            # owner told of the sale, a former owner's statement): the release
            # then never drops it for "no longer an owner" (S5).
            content={**content, "to": address, "left": _left_already(found)},
            summary={"subject": content["subject"][:200], "address": address},
            person=found[0] if found else None,
            source=content["about"],
        )


def _person_for_number(number: str):
    from comms.sms import normalize_number
    from community.models import ContactProfile

    with system_access("held text: whose number"):
        for person_id, raw in ContactProfile.objects.exclude(sms_number="").values_list(
            "person_id", "sms_number"
        ):
            if _normalized(normalize_number, raw) == number:
                return person_id
    return None


def _normalized(normalize, raw: str) -> str:
    try:
        return normalize(raw)
    except Exception:  # a malformed number matches nothing
        return ""


def keep_text(to: str, body: str, rows, *, signin: bool = False, about: str = "") -> None:
    if signin:
        keep_none(rows, reason=SIGNIN)
        return
    from comms import sms

    # Told now: the site's name, which starts an urgent text, may change while it waits.
    urgent = sms.is_urgent(body)
    for row in rows:
        _store(
            row,
            content={"v": 1, "to": to, "body": body, "urgent": urgent},
            summary={"subject": body[:160], "address": f"…{to[-4:]}" if to else ""},
            person=_person_for_number(to),
            source=about,
        )


def keep_push(user_ids, rows, *, title: str, path: str, reminder: str = "") -> None:
    from community.models import Person

    with system_access("held push: whose login"):
        people = dict(
            Person.objects.filter(user_id__in=list(user_ids)).values_list("user_id", "pk")
        )
    for row, user_id in zip(rows, user_ids, strict=False):
        _store(
            row,
            content={
                "v": 1,
                "user_id": int(user_id),
                "title": title,
                "path": path,
                "reminder": reminder,
            },
            summary={"subject": title[:200]},
            person=people.get(int(user_id)),
            user_id=int(user_id),
        )


def keep_paper(rows, context: dict | None) -> None:
    if not context:  # a letter sent outside a mailing: nothing to send again
        keep_none(rows, reason=UNKNOWN)
        return
    for row in rows:
        _store(
            row,
            content={"v": 1, **context},
            summary={"subject": f"Paper mailing #{context['mailing_id']}"},
            source=f"mailing:{context['mailing_id']}",
        )


# --- The review ---------------------------------------------------------------------------


def _pending_qs():
    from comms import mailhold
    from comms.models import HeldMessage

    return (
        HeldMessage.objects.filter(held_at__gte=mailhold.state().since, outcome__isnull=True)
        .select_related("payload", "payload__person")
        .order_by("held_at", "id")
    )


def _role_words(person_ids: set[int]) -> dict[int, str]:
    from community.models import (
        AccountContact,
        BoardSeat,
        Ownership,
        RoleAssignment,
    )

    words: dict[int, list[str]] = {pk: [] for pk in person_ids}
    with system_access("held mail review: roles"):
        for pk in (
            BoardSeat.objects.active()
            .filter(person_id__in=person_ids)
            .values_list("person_id", flat=True)
        ):
            words[pk].append("board member")
        for pk in (
            Ownership.objects.active()
            .filter(person_id__in=person_ids)
            .values_list("person_id", flat=True)
        ):
            if "owner" not in words[pk]:
                words[pk].append("owner")
        for pk in (
            AccountContact.objects.active()
            .filter(person_id__in=person_ids)
            .values_list("person_id", flat=True)
        ):
            if "contact" not in words[pk]:
                words[pk].append("contact")
        for pk, role in (
            RoleAssignment.objects.active()
            .filter(person_id__in=person_ids)
            .values_list("person_id", "role")
        ):
            label = str(role).replace("_", " ")
            if label not in words[pk]:
                words[pk].append(label)
    return {pk: ", ".join(w) if w else "not current" for pk, w in words.items()}


@dataclass
class Item:
    id: int
    held_at: datetime.datetime
    channel: str
    channel_words: str
    kind: str
    area: str
    kept: bool
    reason: str = ""
    name: str = ""
    role: str = ""
    subject: str = ""
    warnings: list[str] = field(default_factory=list)

    @property
    def age_days(self) -> int:
        return max(0, (timezone.now() - self.held_at).days)


@dataclass
class Group:
    key: str
    label: str
    items: list[Item] = field(default_factory=list)

    @property
    def sendable(self) -> int:
        return sum(1 for i in self.items if i.kept)


def _label(area: str, kind: str) -> str:
    area_words = (area or "general").replace("_", " ").strip().capitalize()
    return f"{area_words} · {kind.replace('_', ' ')}" if kind else area_words


def _notice_ended(pk: int, held_at) -> bool:
    from comms.models import CommunicationDecision, CommunicationDecisionKind

    with system_access("held mail review: source"):
        return CommunicationDecision.objects.filter(
            communication_id=pk,
            kind__in=[CommunicationDecisionKind.WITHDRAW, CommunicationDecisionKind.CANCEL],
            decided_at__gt=held_at,
        ).exists()


def _mailing(pk: int):
    from comms.models import Mailing

    with system_access("held mail review: source"):
        return Mailing.objects.filter(pk=pk).first()


def _notice_over(comm_id: int) -> str:
    from comms import owner_comms
    from comms.models import OwnerCommunication
    from core.scoping import system_access

    with system_access("held mail review: notice"):
        comm = OwnerCommunication.objects.filter(pk=comm_id).first()
        why = owner_comms.over(comm) if comm is not None else ""
    return f"{why} since." if why else ""


def _source_changed(source: str, held_at, person=None) -> str:
    """Words when the record a message is about changed after it was held
    (a notice withdrawn or canceled, a record gone or edited, what a reminder
    asks for done), else ""."""
    from core import reminders

    if reminders.about_done(source, getattr(person, "user", None)):
        return "It is a reminder of something already done or decided: it would be skipped."
    area, _, pk = (source or "").partition(":")
    pk = pk.partition(".")[0]  # "12.2.10": request 12, round 2 (arc.review_emails)
    if not pk.isdigit():
        return ""
    pk = int(pk)
    try:
        if area == "owner_comm":
            if _notice_ended(pk, held_at):
                return "The notice it carries was withdrawn or canceled since."
            return _notice_over(pk)
        if area == "mailing":
            from comms import papermail

            mailing = _mailing(pk)
            if mailing is None:
                return "Its mailing is gone."
            if papermail.closing_event(mailing) is not None:
                return "Its mailing was marked as mailed or not sent since."
            from comms import owner_comms

            notice = owner_comms.for_mailing(mailing)
            return _notice_over(notice.pk) if notice is not None else ""
        if area == "announcement":
            from comms.models import Announcement

            if Announcement.objects.current().filter(pk=pk).exists():
                return ""
            return "The announcement was taken down or corrected since."
        from django.apps import apps

        from comms.testmail import ABOUT_ITEMS

        if area not in ABOUT_ITEMS:
            return ""
        model = apps.get_model(ABOUT_ITEMS[area][0])
        manager = getattr(model, "objects", None)
        if hasattr(manager, "unscoped"):
            manager = manager.unscoped("held mail review: source")
        row = manager.filter(pk=pk).first()
        if row is None:
            return "What it is about no longer exists."
        for name in (
            "updated_at",
            "changed_at",
            "state_changed_at",
            "modified_at",
            "withdrawn_at",
            "canceled_at",
        ):
            when = getattr(row, name, None)
            if isinstance(when, datetime.datetime) and when > held_at:
                return "What it is about changed after it was held."
    except Exception:  # a warning, never a failure of the page
        return ""
    return ""


def review() -> dict:
    """What waits, grouped by area and kind, for the board's review page
    (board only: it names recipients)."""
    rows = list(_pending_qs())
    person_ids = {
        r.payload.person_id
        for r in rows
        if hasattr(r, "payload") and r.payload is not None and r.payload.person_id
    }
    roles = _role_words(person_ids) if person_ids else {}
    groups: dict[str, Group] = {}
    signin = 0
    latest: dict[tuple, datetime.datetime] = {}
    for r in rows:
        payload = getattr(r, "payload", None)
        if payload is not None and payload.person_id:
            key = (payload.person_id, r.channel, r.kind, r.area)
            latest[key] = max(latest.get(key, r.held_at), r.held_at)
    now = timezone.now()
    for r in rows:
        payload = getattr(r, "payload", None)
        if r.channel == "code" or (payload is not None and payload.reason == SIGNIN):
            signin += 1
            continue
        item = Item(
            id=r.pk,
            held_at=r.held_at,
            channel=r.channel,
            channel_words=CHANNEL_WORDS.get(r.channel, r.channel),
            kind=r.kind,
            area=r.area,
            kept=bool(payload is not None and payload.kept),
            reason=(payload.reason if payload is not None else "before") or "",
        )
        if payload is not None and payload.kept:
            summary = open_summary(payload)
            item.subject = summary.get("subject", "") or "(not readable here)"
            if payload.person_id and payload.person is not None:
                item.name = payload.person.display_name
                item.role = roles.get(payload.person_id, "")
            else:
                item.name = summary.get("address", "") or "Not on the register"
                item.role = "not on the register"
            if now - r.held_at > datetime.timedelta(days=OLD_DAYS):
                item.warnings.append(f"Held {item.age_days} days ago: it may be out of date.")
            changed = _source_changed(payload.source, r.held_at, _person(payload))
            if changed:
                item.warnings.append(changed)
            key = (payload.person_id, r.channel, r.kind, r.area)
            if payload.person_id and latest.get(key, r.held_at) > r.held_at:
                item.warnings.append("A later message like this one to them is waiting too.")
            if item.role == "not current":
                item.warnings.append("No longer an owner or contact: it would be skipped.")
        key = f"{r.area}|{r.kind}"
        group = groups.setdefault(key, Group(key=key, label=_label(r.area, r.kind)))
        group.items.append(item)
    ordered = sorted(groups.values(), key=lambda g: g.label)
    sendable = sum(g.sendable for g in ordered)
    ids = sorted(r.pk for r in rows)
    oldest = min((r.held_at for r in rows), default=None)
    return {
        "groups": ordered,
        "signin": signin,
        "sendable": sendable,
        "total": len(rows),
        # Every waiting message the page shows (sign-in ones included): the
        # page posts them back, so the decision is about exactly these
        # (review 0.85.0 finding 4).
        "ids": ids,
        "shown": shown_value(ids),
        "not_kept": sum(1 for g in ordered for i in g.items if not i.kept),
        # The oldest waiting message's age, and the automatic discard (L3).
        "oldest_days": max(0, (now - oldest).days) if oldest is not None else None,
        "expire_days": EXPIRE_DAYS,
    }


# --- Deciding -----------------------------------------------------------------------------

CHANGED = "More messages arrived: review again."


def shown_value(ids) -> str:
    """The waiting messages a review showed, as the page posts them back."""
    return ",".join(str(i) for i in sorted(ids))


def parse_shown(value) -> set[int]:
    """The ids a review page posted back (``shown_value``); anything else
    is ignored, so a tampered list reads as a changed one."""
    out = set()
    for part in str(value or "").split(","):
        part = part.strip()
        if part.isdigit():
            out.add(int(part))
    return out


def _check_person(actor, request) -> None:
    from comms import mailhold
    from core import demo_mode, fresh_mfa

    demo_mode.refuse_switched(request, error=ReleaseError)
    policy.require(actor, mailhold.OPEN)
    if not policy.roles_for(actor).has(policy.BOARD):  # never the sysadmin alone
        raise ReleaseError("Only a board member can open mail to the community.")
    if mailhold.fresh_needed(actor, request):
        raise ReleaseError(fresh_mfa.refusal(request))


# approval-rule: mail_hold.open — one board member (never the manager or a
# sysadmin alone), a fresh passkey or authenticator check, a confirmation by
# count; no second person; the board is emailed when mail opens and with the
# summary (D178).
def decide(*, actor, request=None, choice: str = "none", selected=(), shown=None):
    """Open mail to the community with none, all or the selected held
    messages sent (D178). Returns the ``HeldRelease``.

    ``shown``: the ids of the waiting messages the board member reviewed
    (the review page posts them back). When the waiting set is not exactly
    those (a message was held after the review loaded), nothing changes and
    it refuses: "More messages arrived: review again." Send all sends only
    messages that were shown (review 0.85.0 finding 4)."""
    from audit.services import record_event
    from comms import mailhold
    from comms.models import HeldOutcome, HeldPayload, HeldRelease, MailHold
    from core import request_cache, setup_mode

    _check_person(actor, request)
    if choice not in HeldRelease.Choice.values:
        raise ReleaseError("Choose Send none, Send all or Send selected.")
    wanted = set()
    for value in selected or ():
        try:
            wanted.add(int(value))
        except (TypeError, ValueError):
            continue
    alone = setup_mode.on()
    with transaction.atomic():
        row = MailHold.objects.select_for_update().get(pk=MailHold.get().pk)
        if not row.on:
            raise ReleaseError("Mail to the community is already open.")
        pending = list(_pending_qs())
        if shown is not None and {r.pk for r in pending} != {int(i) for i in shown}:
            raise ReleaseError(CHANGED)
        kept = {
            r.pk
            for r in pending
            if getattr(r, "payload", None) is not None and r.payload.kept and r.channel != "code"
        }
        if choice == HeldRelease.Choice.ALL:
            chosen = sorted(kept if shown is None else kept & {int(i) for i in shown})
        elif choice == HeldRelease.Choice.SELECTED:
            chosen = sorted(kept & wanted)
            if not chosen:
                raise ReleaseError("Check at least one message to send, or choose Send none.")
        else:
            chosen = []
        now = timezone.now()
        row.on = False
        row.changed_at = now
        row.changed_by = actor
        row.save(update_fields=["on", "changed_at", "changed_by"])
        release = HeldRelease.objects.create(
            choice=choice,
            chosen=len(chosen),
            chosen_ids=chosen,
            discarded=len(pending) - len(chosen),
            decided_by=actor,
            decided_at=now,
        )
        chosen_set = set(chosen)
        outcomes = []
        for r in pending:
            if r.pk in chosen_set:
                continue
            payload = getattr(r, "payload", None)
            if payload is None:
                reason = "before"
            elif not payload.kept:
                reason = payload.reason or UNKNOWN
            else:
                reason = "not_chosen"
            outcomes.append(
                HeldOutcome(
                    held=r,
                    release=release,
                    outcome=HeldOutcome.Outcome.DISCARDED,
                    reason=reason,
                    decided_by=actor,
                    at=now,
                )
            )
        HeldOutcome.objects.bulk_create(outcomes)
        dropped = HeldPayload.objects.unscoped("decide: held mail").filter(
            held_id__in=[o.held_id for o in outcomes]
        )
        _never_emailed(list(dropped.filter(held__channel="email")), paper=True)
        dropped.delete()
        request_cache.forget("mailhold.")
        mailhold._audit(actor, request, on=False, held=len(pending), alone=alone)
        record_event(
            "comms.held_mail_decided",
            actor=actor,
            request=request,
            target=release,
            metadata={
                "choice": choice,
                "chosen": len(chosen),
                "discarded": len(pending) - len(chosen),
            },
        )
        mailhold._tell_board("mail_hold_off")
        release_id = release.pk
        if chosen:
            transaction.on_commit(lambda: _queue(release_id))
        else:
            transaction.on_commit(lambda: _tell_board_done(release_id))
    return release


def _queue(release_id: int) -> None:
    from procrastinate.exceptions import AlreadyEnqueued

    from comms.tasks import release_held_mail

    # Each release waits in the queue once, whatever other release waits there.
    job = release_held_mail.configure(queueing_lock=f"release_held_mail:{release_id}")
    with contextlib.suppress(AlreadyEnqueued), transaction.atomic():
        job.defer(release_id=release_id)


# --- Sending (the worker) -------------------------------------------------------------------


def _current(person) -> bool:
    from community.models import AccountContact, BoardSeat, Ownership, RoleAssignment

    if person is None or person.merged_into_id:
        return False
    with system_access("held mail: still current"):
        return (
            Ownership.objects.active().filter(person=person).exists()
            or AccountContact.objects.active().filter(person=person).exists()
            or BoardSeat.objects.active().filter(person=person).exists()
            or RoleAssignment.objects.active().filter(person=person).exists()
        )


# Mail written on purpose to people who have left a home: never dropped
# because they are "no longer an owner" (review 2026-12-28, S5).
FORMER_OWNER_AREAS = frozenset({"transfer_notice", "sale_change"})


def _left_since(person, about: str = "", left: bool = False) -> bool:
    """Whether this person stopped being an owner, contact, board member or
    staff after the message was written to them. Someone who had already left
    when it was held (``left``: a previous owner told of the sale, a former
    owner's statement or refund notice) was written to as one: it still goes."""
    if _current(person):
        return False
    if person.merged_into_id:
        return True
    return not (left or (about or "").partition(":")[0] in FORMER_OWNER_AREAS)


def _person(payload):
    from community.models import Person

    if not payload.person_id:
        return None
    with system_access("held mail: recipient"):
        return Person.objects.filter(pk=payload.person_id).select_related("user").first()


def _sharing(person, address: str) -> list:
    """``person``, then anyone else with this address: two people may share
    one, and a held message is kept under only one of them."""
    from django.db.models import Q

    from community.models import ContactMethodKind, Person

    with system_access("held mail: who shares the address"):
        others = (
            Person.objects.filter(
                Q(email__iexact=address)
                | Q(user__email__iexact=address)
                | Q(
                    contact_methods__kind=ContactMethodKind.EMAIL,
                    contact_methods__value__iexact=address,
                )
            )
            .exclude(pk=person.pk)
            .select_related("user")
            .distinct()
            .order_by("pk")
        )
        return [person, *others]


def _recipient_problem(person, content: dict) -> str:
    """Why it can't go to its address now ("" when it can): judged for the
    people it was for. An owner notice was for those it was emailed to; other
    personal mail only for the person it was kept under, never for whoever has
    the address now."""
    from comms import owner_comms
    from core.email import ACCOUNT, NOTICE, STATEMENT

    address, kind = content["to"], content.get("kind", "")
    about, left = content.get("about") or "", bool(content.get("left"))
    first = _email_problem(person, address, kind, about=about, left=left)
    if not first or person is None:
        return first
    emailed = owner_comms.emailed(about)
    personal = kind in (NOTICE, STATEMENT, ACCOUNT) or content.get("private", True)
    if personal and not emailed:
        return first
    people = _sharing(person, address)
    if emailed:
        people = [p for p in people if p.pk in emailed]
        if people and person not in people:
            first = _email_problem(people[0], address, kind, about=about)
    return (
        ""
        if any(
            not _email_problem(p, address, kind, about=about, left=left and p == person)
            for p in people
        )
        else first
    )


def _on_paper_instead(payload, reason: str) -> None:
    """A held owner notice that will not be emailed goes on paper, as one
    whose email bounced does (comms.owner_comms)."""
    from comms import bounces, owner_comms
    from comms.models import DeliveryReason, OwnerCommunication

    about = payload.source if payload is not None else ""
    people = owner_comms.emailed(about)
    if not people or reason == "hold_on":
        return
    try:
        address = open_body(payload)["to"]
    except Exception:  # nothing readable was kept: the person it was kept under
        address = ""
    who = set(bounces._emailed_people(bounces.address_hash(address), about)) if address else set()
    who = who or ({payload.person_id} & people)
    who -= _elsewhere(payload, address, who)
    why = {"bouncing": DeliveryReason.BOUNCED, "no_consent": DeliveryReason.NO_CONSENT}
    with system_access("held owner notice: paper copy"):
        comm = OwnerCommunication.objects.get(pk=int(about.partition(":")[2]))
    owner_comms.paper_instead(comm, sorted(who), reason=why.get(reason, DeliveryReason.NO_EMAIL))


def _never_emailed(payloads, *, paper: bool = False) -> None:
    """Held email that will not be sent any more (skipped, not chosen, kept too
    long): a previous owner's notice of a sale asks the board on My items, with
    the home, to mail it (S5). ``paper``: an owner notice goes on paper instead
    (the release does that itself for one it skips). Never fails the caller."""
    for payload in payloads:
        area, _, pk = (getattr(payload, "source", "") or "").partition(":")
        if paper and payload.kept:
            # An owner notice gets its letter, as one skipped at the release
            # does (C4): Paper mail and My items then list it for the board.
            try:
                with transaction.atomic():
                    _on_paper_instead(payload, "not_sent")
            except Exception as exc:
                logger.error("mailhold.no_paper_copy", extra={"exc_type": type(exc).__name__})
        # A changed sale names the person too (community.sale_change._send).
        pk, _, named = pk.partition(".")
        if area not in FORMER_OWNER_AREAS or not pk.isdigit():
            continue
        try:
            from community import sale_change, transfer_flow

            with transaction.atomic():
                if area == sale_change.CHANGE_ABOUT:
                    sale_change.not_emailed(int(pk), int(named or 0) or payload.person_id)
                else:
                    transfer_flow.notice_not_emailed(int(pk), payload.person_id)
        except Exception as exc:
            logger.error("mailhold.board_not_asked", extra={"exc_type": type(exc).__name__})


def _news_reached(held, payload) -> None:
    """A kept email about a changed sale went out: the board isn't asked to tell that
    person any more. Never fails the caller."""
    from community import sale_change

    area, _, pk = (getattr(payload, "source", "") or "").partition(":")
    lot_id, _, person_id = pk.partition(".")
    if area != sale_change.CHANGE_ABOUT or not (lot_id.isdigit() and person_id.isdigit()):
        return
    try:
        with transaction.atomic():
            sale_change.note_told(int(lot_id), int(person_id), written_at=held.held_at)
    except Exception as exc:
        logger.error("mailhold.news_not_noted", extra={"exc_type": type(exc).__name__})


def _elsewhere(payload, address: str, people) -> set[int]:
    """Of ``people``, those the same notice went to at another address of
    theirs, or still waits to go to there and may."""
    from comms.bounces import _person_addresses, address_hash
    from comms.mailhold import HELD_PROVIDER
    from comms.models import HeldPayload, OutgoingEmail
    from community.models import Person
    from core.email import NOTICE

    with system_access("held owner notice: other addresses"):
        found = {
            h
            for hashes in OutgoingEmail.objects.filter(about=payload.source)
            .exclude(provider=HELD_PROVIDER)
            .values_list("address_hashes", flat=True)
            for h in hashes.split()
        }
        others = HeldPayload.objects.filter(
            source=payload.source, held__channel="email", held__outcome__isnull=True, kept=True
        ).exclude(held_id=payload.held_id)
        for other in others:
            with contextlib.suppress(Exception):  # unreadable: it will not go either
                found.add(address_hash(open_body(other)["to"]))
        found.discard(address_hash(address))
        return {
            p.pk
            for p in Person.objects.filter(pk__in=people).select_related("user")
            if any(
                address_hash(a) in found and not _email_problem(p, a, NOTICE)
                for a in _person_addresses(p)
            )
        }


def _paper_for_the_others(payload, content: dict) -> None:
    """A held owner notice goes to an address two people share because one of
    them may still get it there. Another it was for who may not (back to mail
    since, say) gets it on paper, before the email goes: when that fails, both
    wait for the next pass."""
    from comms import bounces, owner_comms
    from comms.models import DeliveryReason, OutgoingEmail, OwnerCommunication
    from community.models import Person

    about, address = content.get("about") or "", content["to"]
    emailed = owner_comms.emailed(about)
    if not emailed:
        return
    with system_access("held owner notice: paper copy"):
        people = list(
            Person.objects.filter(
                pk__in=bounces._emailed_people(bounces.address_hash(address), about)
            ).select_related("user")
        )
        comm = OwnerCommunication.objects.get(pk=int(about.partition(":")[2]))
        # Anyone it was for whose address changed since: no copy, held or sent, names theirs.
        copies = {
            h
            for hashes in OutgoingEmail.objects.filter(about=about).values_list(
                "address_hashes", flat=True
            )
            for h in hashes.split()
        }
        moved = {
            p.pk
            for p in Person.objects.filter(pk__in=emailed).select_related("user")
            if copies
            and not any(bounces.address_hash(a) in copies for a in bounces._person_addresses(p))
        }
    who = {p.pk for p in people if _email_problem(p, address, content.get("kind", ""))}
    who = (who - _elsewhere(payload, address, who)) | moved
    if who:
        owner_comms.paper_instead(comm, sorted(who), reason=DeliveryReason.NO_CONSENT)


class NotNow(Exception):
    """The mail service did not take the email for now: tried again later."""


def _for_good(exc: Exception) -> bool:
    """Whether the mail service refused this very message or its address, so
    that sending it again would only be refused again."""
    from comms.email_backup import MESSAGE_FAULTS
    from core.email import smtp_refused_for_good

    cause = exc.__cause__
    return smtp_refused_for_good(cause) or getattr(cause, "code", "") in MESSAGE_FAULTS


def _contact(person):
    from community.models import ContactProfile

    with system_access("held mail: consent"):
        return ContactProfile.objects.filter(person=person).first()


def _email_problem(person, address: str, kind: str, *, about=None, left=False) -> str:
    """Why an email may not go to this person now, or "". ``about`` (the
    record the held email names; None: an owner notice, as ``NOTICE`` always
    was) decides which of the send's own rules apply again."""
    from comms import bounces, owner_comms
    from core.email import NOTICE, STATEMENT

    if person is None:
        return "not_on_register"
    if _left_since(person, about or "", left):
        return "not_current"
    addresses = [a.lower() for a in bounces._person_addresses(person)]
    if address.lower() not in addresses:
        return "address_changed"
    if address.lower() in [b["address"].lower() for b in bounces.bouncing(person)]:
        return "bouncing"
    contact = _contact(person)
    # The email choice is asked again only of mail that was sent because of
    # it (an owner communication). An official notice the send addresses
    # whatever the choice (an ARC decision to its applicant, the notice of a
    # sale to the previous owners) goes as it would have without the hold (C7).
    by_choice = about is None or bool(owner_comms.emailed(about))
    if kind == NOTICE and by_choice and not (contact and contact.electronic_notice_consent):
        return "no_consent"
    if kind == STATEMENT:
        from community.services import EMAIL, delivery_choice

        # 0.88.0 (owner 2026-12-08): a statement email only with the email choice.
        if delivery_choice(contact) != EMAIL:
            return "no_consent"
    return ""


def _send_email(content: dict) -> bool:
    from django.core.mail import EmailMultiAlternatives

    from core import email as core_email

    message = EmailMultiAlternatives(
        content.get("subject", ""),
        content.get("body", ""),
        content.get("from") or None,
        [content["to"]],
        reply_to=content.get("reply_to") or None,
        headers={**(content.get("headers") or {}), core_email.KIND_HEADER: content["kind"]},
    )
    message.content_subtype = content.get("subtype") or "plain"
    for body, mimetype in content.get("alternatives") or []:
        message.attach_alternative(body, mimetype)
    for item in content.get("attachments") or []:
        message.attach(item["name"], base64.b64decode(item["data"]), item["mimetype"])
    about = content.get("about") or ""
    area, _, pk = about.partition(":")
    with (
        core_email.mail_kind(content["kind"]),
        # One held before this was kept counts as private (D-SENT-LIST).
        core_email.private_mail(content.get("private", True)),
        core_email.mail_audience(content.get("audience") or ()),
    ):
        if area and pk:
            with core_email.mail_about(area, pk):
                return bool(message.send())
        return bool(message.send())


def _send_document(release, held, content: dict) -> bool:
    """``_send_email``; for a document's email, what its record keeps of a send is tried
    first and taken back, so that a letter never goes that couldn't be recorded, and saved
    once the email went. What the sending itself records (a refusal) always stays."""
    from comms import document_send

    if not (content.get("about") or "").startswith(document_send.ABOUT_PREFIX):
        return _send_email(content)
    try:
        with transaction.atomic():
            recorded = document_send.release_held(content, held.held_at)
            transaction.set_rollback(True)
    except document_send.Outdated:
        raise
    except Exception as exc:
        logger.error("mailhold.document_not_recorded", extra={"exc_type": type(exc).__name__})
        if timezone.now() <= release.decided_at + GIVE_UP:
            raise NotNow from exc
        raise  # given up: skipped, and the letter goes on paper where it may
    sent = _send_email(content)
    if sent and recorded:
        try:
            with transaction.atomic():
                document_send.release_held(content, held.held_at)
        except Exception as exc:  # it went all the same: never "not sent", nor on paper too
            logger.error("mailhold.document_not_recorded", extra={"exc_type": type(exc).__name__})
    return sent


def _gets_urgent(number: str) -> bool:
    from comms.sms import normalize_number
    from community.services import sms_recipients

    return any(_normalized(normalize_number, raw) == number for raw in sms_recipients())


def _text_problem(person, number: str, *, urgent: bool) -> str:
    """Why a held text may not go to its person now, or ""."""
    from comms.sms import normalize_number
    from community.services import gets_urgent_texts

    if person is None:
        return "not_on_register"
    if not _current(person):
        return "not_current"
    contact = _contact(person)
    # sms_opt_in is urgent notices alone; an account alert goes to a person
    # with any kind of text on (D-TEXT-CHOICES).
    if contact is None or not (contact.sms_opt_in if urgent else contact.wants_texts):
        return "no_consent"
    if urgent and not gets_urgent_texts(person):
        return "not_current"
    if _normalized(normalize_number, contact.sms_number) != number:
        return "number_changed"
    return ""


def _hold_came_back(release) -> bool:
    """The hold is on, or was switched on again after this decision (D178:
    the rest of the release then stops for good). Mail opened once more is a
    new decision, about what was held since; it never restarts this one."""
    from comms.models import MailHold

    row = MailHold.get()
    return row.on or row.since > release.decided_at


def _release_one(release, held, payload) -> tuple[str, str]:
    """(outcome, reason) for one chosen message: sent, or skipped."""
    from comms import mailhold

    if mailhold.applies() and _hold_came_back(release):
        return "skipped", "hold_on"
    if payload is None or not payload.kept:
        return "skipped", "gone"
    try:
        content = open_body(payload)
    except Exception:
        return "skipped", "unreadable"
    person = _person(payload)
    if held.channel == "email":
        from comms.document_send import Outdated
        from core import reminders

        problem = _recipient_problem(person, content)
        if problem:
            return "skipped", problem
        if reminders.about_done(payload.source, getattr(person, "user", None)):
            return "skipped", "not_needed"
        try:
            with transaction.atomic():
                _paper_for_the_others(payload, content)
        except Exception as exc:
            logger.error("mailhold.no_paper_copy", extra={"exc_type": type(exc).__name__})
            if timezone.now() <= release.decided_at + GIVE_UP:
                raise NotNow from exc
        try:
            sent = _send_document(release, held, content)
        except Outdated:
            return "skipped", "not_current"
        except EmailUnavailable as exc:
            if _for_good(exc) or timezone.now() > release.decided_at + GIVE_UP:
                return "skipped", "not_sent"
            raise NotNow from exc
        return ("released", "") if sent else ("skipped", "not_sent")
    if held.channel == "text":
        from comms import sms

        urgent = content.get("urgent", sms.is_urgent(content["body"]))
        # An urgent notice goes once to each number: whoever shares it and
        # still gets them is enough.
        if not (urgent and _gets_urgent(content["to"])):
            problem = _text_problem(person, content["to"], urgent=urgent)
            if problem:
                return "skipped", problem
        result = sms.provider().send(content["to"], content["body"])
        # An urgent one says so: the month's count of urgent texts goes by it.
        return ("released", "urgent" * urgent) if result.ok else ("skipped", "not_sent")
    if held.channel == "push":
        from core import reminders

        if not reminders.still(content.get("reminder", ""), getattr(person, "user", None)):
            return "skipped", "not_needed"
        from comms import push
        from comms.models import PushSubscription

        if person is not None and not _current(person):
            return "skipped", "not_current"
        user_id = content["user_id"]
        if (
            not PushSubscription.objects.unscoped("held push: devices")
            .filter(user_id=user_id, user__is_active=True)
            .exists()
        ):
            return "skipped", "no_device"
        counts = push.deliver([user_id], title=content["title"], path=content["path"])
        return ("released", "") if counts.get("sent") else ("skipped", "not_sent")
    if held.channel == "paper":
        return _release_paper(release, content)
    return "skipped", "gone"


# Notices whose delivery is a legal record: a home sold while one was held
# gets it re-addressed to its owners now (Aikido #18, owner 2026-12-16).
READDRESSED_KINDS = ("meeting", "budget", "voting")


def _for_owners_now(mailing, *, actor):
    """The mailing to release: as it is when every letter's people still own
    its home (and a statement's account is still the open one); otherwise a
    new mailing made from it, where a notice's letter for a sold home goes to
    its owners now, and any other letter for a sold home (a statement, a
    letter about the seller's own account) is left out. None when nothing is
    left to send (Aikido #18, owner 2026-12-16: re-address legal notices,
    block statements)."""
    from audit.services import record_event
    from community.models import Ownership
    from ledger.accounts import current_account_id

    groups = list(mailing.groups or [])
    made_on = timezone.localdate(mailing.created_at)
    with system_access("held paper: owners now"):
        lot_ids = {g.get("lot") for g in groups if isinstance(g, dict) and g.get("lot")}
        owners: dict[int, list[int]] = {}
        then: dict[int, set[int]] = {}
        for lot_id, person_id in (
            Ownership.objects.active()
            .filter(lot_id__in=lot_ids)
            .order_by("start_date", "pk")
            .values_list("lot_id", "person_id")
        ):
            owners.setdefault(lot_id, []).append(person_id)
        for lot_id, person_id in (
            Ownership.objects.active(made_on)
            .filter(lot_id__in=lot_ids)
            .values_list("lot_id", "person_id")
        ):
            then.setdefault(lot_id, set()).add(person_id)
        # A sale recorded later on the day the mailing was made: the seller
        # still owned the home when it was made (the transfer's recorded
        # moment, as EXP-002 0.109; 0.118 Aikido PR comment).
        recorded_after = set(
            Ownership.objects.filter(
                lot_id__in=lot_ids, start_date=made_on, created_at__gt=mailing.created_at
            ).values_list("lot_id", flat=True)
        )
        for lot_id, person_id in Ownership.objects.filter(
            lot_id__in=recorded_after, end_date=made_on
        ).values_list("lot_id", "person_id"):
            then.setdefault(lot_id, set()).add(person_id)
        kept, changed = [], False
        for g in groups:
            lot_id = g.get("lot") if isinstance(g, dict) else None
            if not lot_id:
                kept.append(g)
                continue
            now = owners.get(lot_id, [])
            # Sold during the hold: someone the letter names owned the home
            # when it was made and no longer does (a letter made for a former
            # owner, a contact or a forwarding address is not; 0.118 review
            # BUG-001, EXP-003). A statement's account changed likewise.
            sold = bool((set(g.get("people") or []) & then.get(lot_id, set())) - set(now))
            stale = sold or (
                g.get("account") is not None and g["account"] != current_account_id(lot_id)
            )
            if not stale:
                kept.append(g)
                continue
            changed = True
            if mailing.kind == "combined":
                # Its envelopes carry parts of other mailings: never remade
                # here; the board prepares it again (review BUG-001).
                return None
            if mailing.kind in READDRESSED_KINDS and now:
                readdressed = {k: v for k, v in g.items() if k != "address"}
                kept.append({**readdressed, "people": now})
        if not changed:
            return mailing
        if not kept:
            return None
        fields = {
            f.name: getattr(mailing, f.name)
            for f in mailing._meta.concrete_fields
            if f.name not in ("id", "groups", "homes_count", "letters_count", "created_at")
        }
        fields["created_by"] = actor
        copy = type(mailing).objects.create(
            **fields,
            groups=kept,
            homes_count=len({g.get("lot") for g in kept if isinstance(g, dict)}),
            letters_count=len(kept),
        )
    record_event(
        "mailing.owners_changed_on_release",
        actor=actor,
        target=copy,
        metadata={"mailing_id": mailing.pk, "new_mailing_id": copy.pk},
    )
    return copy


def _release_paper(release, content: dict) -> tuple[str, str]:
    """Queue the same mailing's send again through the print service (its
    own page then follows it; the service's plan reads the addresses now)."""
    from comms import papermail, print_mail
    from comms.models import Mailing

    with system_access("held paper: mailing"):
        mailing = Mailing.objects.filter(pk=content["mailing_id"]).first()
    if mailing is None:
        return "skipped", "paper_refused"
    with system_access("held paper: mailing"):
        done = papermail.closing_event(mailing) or print_mail.provider_mailing(mailing)
    if done is not None:  # mailed, called off or sent while it was held
        return "skipped", "paper_refused"
    with transaction.atomic():
        sid = transaction.savepoint()
        made = _for_owners_now(mailing, actor=release.decided_by)
        if made is None:
            return "skipped", "owner_changed"
        if print_mail.provider() == print_mail.DOCUPOST:
            # Nobody has seen today's price: a person confirms it on the
            # mailing's own page, never this job. The mailing stays open on
            # Paper mail; one made again for new owners is prepared again.
            if made.pk != mailing.pk:
                transaction.savepoint_rollback(sid)
                return "skipped", "owner_changed"
            return "skipped", "needs_price"
        outcome = _queue_paper(made, release, content)
        if outcome[0] != "released" and made.pk != mailing.pk:
            # The remade copy never lingers on Paper mail (review BUG-001).
            transaction.savepoint_rollback(sid)
        return outcome


def _queue_paper(mailing, release, content: dict) -> tuple[str, str]:
    from django.core.exceptions import PermissionDenied

    from comms import service_send
    from comms.print_mail import PrintMailError

    category = None
    if content.get("category_id"):
        from operations.models import ExpenseCategory

        category = ExpenseCategory.objects.filter(pk=content["category_id"]).first()
    try:
        service_send.queue(
            mailing,
            actor=release.decided_by,
            category=category,
            receipt=content.get("receipt", True),
            double_sided=content.get("double_sided", False),
        )
    except (PrintMailError, PermissionDenied):
        return "skipped", "paper_refused"
    return "released", ""


def _still_to_send(release) -> list[int]:
    """The chosen messages without an outcome. A later pass starts at another
    one each time, so that a few the mail service keeps refusing never stand
    in front of the rest."""
    from comms.models import HeldOutcome

    chosen = [int(i) for i in release.chosen_ids or []]
    done = set(HeldOutcome.objects.filter(held_id__in=chosen).values_list("held_id", flat=True))
    left = [i for i in chosen if i not in done]
    now = timezone.now()
    if left and now - release.decided_at > RESUME_AFTER:
        every = RESUME_AFTER if now - release.decided_at <= OFTEN else HOURLY
        start = int(now.timestamp() // every.total_seconds()) % len(left)
        left = left[start:] + left[:start]
    return left


def _settle(release, held, payload) -> None:
    """Send or skip one message, and record which. Its transaction is the
    caller's: raising leaves the message as it was, to be tried again."""
    from comms.models import HeldOutcome, HeldPayload

    try:
        outcome, reason = _release_one(release, held, payload)
    except NotNow:
        raise
    except Exception as exc:  # one message never stops the others
        logger.warning("mailhold.release_failed", extra={"exc_type": type(exc).__name__})
        outcome, reason = "skipped", "not_sent"
    if outcome == "skipped" and held.channel == "email":
        try:
            with transaction.atomic():
                _on_paper_instead(payload, reason)
        except Exception as exc:
            logger.error("mailhold.no_paper_copy", extra={"exc_type": type(exc).__name__})
            if timezone.now() <= release.decided_at + GIVE_UP:
                raise NotNow from exc
        _never_emailed([payload] if payload is not None else [])
    elif outcome == "released" and held.channel == "email":
        _news_reached(held, payload)
    HeldOutcome.objects.create(
        held=held,
        release=release,
        outcome=outcome,
        reason=reason,
        decided_by=release.decided_by,
    )
    HeldPayload.objects.unscoped("run: held mail").filter(held_id=held.pk).delete()


def run(release_id: int) -> dict:
    """The worker: send each chosen message not yet decided. Each in its own
    transaction, its payload row locked (two workers never send the same
    one); its outcome recorded and its payload cleared after the send. One
    the mail service does not take for now keeps both for a later pass
    (``resume_stalled``)."""
    from comms.models import HeldMessage, HeldOutcome, HeldPayload, HeldRelease

    release = HeldRelease.objects.select_related("decided_by").filter(pk=release_id).first()
    if release is None:
        return {}
    in_a_row = 0
    for held_id in _still_to_send(release):
        with transaction.atomic():
            held = (
                HeldMessage.objects.select_for_update(skip_locked=True).filter(pk=held_id).first()
            )
            if held is None or HeldOutcome.objects.filter(held_id=held_id).exists():
                continue
            email = held.channel == "email"
            if email and in_a_row >= STOP_AFTER:
                continue  # mail is down: texts, notifications and paper still go
            payload = HeldPayload.objects.unscoped("run: held mail").filter(held_id=held_id).first()
            try:
                _settle(release, held, payload)
            except NotNow:  # nothing was recorded: it waits, its kept copy with it
                in_a_row += 1
                continue
            if email:
                in_a_row = 0
    state = progress(release)
    if state["finished"]:
        _finish(release, state)
    return {k: state[k] for k in ("released", "skipped", "discarded")}


def progress(release) -> dict:
    from django.db.models import Count

    from comms.models import HeldOutcome

    counts = dict.fromkeys(HeldOutcome.Outcome.values, 0)
    for row in (
        HeldOutcome.objects.filter(release=release).values("outcome").annotate(n=Count("id"))
    ):
        counts[row["outcome"]] = row["n"]
    reasons: dict[str, int] = {}
    for row in (
        HeldOutcome.objects.filter(release=release, outcome=HeldOutcome.Outcome.SKIPPED)
        .values("reason")
        .annotate(n=Count("id"))
    ):
        reasons[REASONS.get(row["reason"], row["reason"])] = row["n"]
    done = counts["released"] + counts["skipped"]
    return {
        "release": release,
        "total": release.chosen,
        "done": done,
        "released": counts["released"],
        "skipped": counts["skipped"],
        "discarded": counts["discarded"],
        "skip_reasons": sorted(reasons.items()),
        "finished": done >= release.chosen,
        # Not the first minutes: the job may still be on its first pass.
        "waiting": max(0, release.chosen - done)
        if timezone.now() - release.decided_at > RESUME_AFTER
        else 0,
    }


def latest():
    from comms.models import HeldRelease

    return HeldRelease.objects.select_related("decided_by").first()


def _finish(release, state: dict) -> None:
    """Once per release: audited by count, the board emailed by count."""
    from audit.models import AuditEvent, Channel
    from audit.services import record_event

    with transaction.atomic():
        from core import locks

        locks.lock("comms_heldrelease", release.pk)
        if AuditEvent.objects.filter(
            action="comms.held_mail_released",
            target_type=release._meta.label_lower,
            target_id=str(release.pk),
        ).exists():
            return
        record_event(
            "comms.held_mail_released",
            actor=None,
            channel=Channel.WORKER,
            target=release,
            metadata={
                "released": state["released"],
                "skipped": state["skipped"],
                "discarded": state["discarded"],
            },
        )
    _tell_board_done(release.pk)


def _tell_board_done(release_id: int) -> None:
    from django.conf import settings
    from django.urls import reverse

    from comms.models import HeldRelease
    from comms.notify import mail_board
    from community.services import board_emails

    release = HeldRelease.objects.filter(pk=release_id).first()
    if release is None:
        return
    state = progress(release)
    lines = [
        "Mail to the community is open. Of the messages held before:",
        f"- sent: {state['released']}",
        f"- skipped after checking the recipient again: {state['skipped']}",
        f"- not sent (not chosen, or sign-in messages that expire): {state['discarded']}",
    ]
    for words, n in state["skip_reasons"]:
        lines.append(f"  - {n} skipped: {words}")
    lines += ["", f"See it: {settings.PORTAL_BASE_URL}{reverse('mail_hold')}"]
    try:
        mail_board(
            board_emails(),
            subject="Held messages: what was sent",
            body="\n".join(lines),
            urgent=True,
        )
    except Exception as exc:  # the decision stands; only the notice failed
        logger.warning("mailhold.board_not_told", extra={"exc_type": type(exc).__name__})


def _busy_ids(now) -> set[int]:
    """Held messages a board member chose to send that the worker may still
    be sending (a release young enough for ``resume_stalled``): the worker
    gives them their outcome, never the expiry."""
    from comms.models import HeldRelease

    busy: set[int] = set()
    for ids in HeldRelease.objects.filter(
        decided_at__gt=now - datetime.timedelta(days=7), chosen__gt=0
    ).values_list("chosen_ids", flat=True):
        busy.update(int(i) for i in ids or [])
    return busy


def expire_old(now=None) -> int:
    """Discard held messages kept longer than ``EXPIRE_DAYS`` (owner
    2026-12-08, review 0.85.0 L3). Each gets an append-only ``HeldOutcome``
    "expired" and its payload is cleared, as ``decide`` does for what was
    not chosen; audited by count only. Under the ``MailHold`` row lock that
    ``decide`` takes, so it never races a board member's decision; the held
    rows are locked as the worker locks them (``skip_locked``), and messages
    chosen in a recent release are left to the worker. Running it again
    finds nothing new. Returns how many expired."""
    from audit.models import Channel
    from audit.services import record_event
    from comms.models import HeldMessage, HeldOutcome, HeldPayload, MailHold
    from core import request_cache

    now = now or timezone.now()
    cutoff = now - datetime.timedelta(days=EXPIRE_DAYS)
    with transaction.atomic():
        hold = MailHold.objects.select_for_update().get(pk=MailHold.get().pk)
        rows = list(
            HeldMessage.objects.select_for_update(skip_locked=True, of=("self",))
            .filter(held_at__lt=cutoff, outcome__isnull=True)
            .exclude(pk__in=_busy_ids(now))
            .order_by("id")
        )
        if not rows:
            return 0
        HeldOutcome.objects.bulk_create(
            [
                HeldOutcome(
                    held=r,
                    release=None,
                    outcome=HeldOutcome.Outcome.EXPIRED,
                    reason=EXPIRED_REASON,
                    decided_by=None,
                    at=now,
                )
                for r in rows
            ]
        )
        dropped = HeldPayload.objects.unscoped("expire old: held mail").filter(
            held_id__in=[r.pk for r in rows]
        )
        _never_emailed(list(dropped.filter(held__channel="email")), paper=True)
        dropped.delete()
        request_cache.forget("mailhold.")
        record_event(
            "comms.held_mail_expired",
            actor=None,
            channel=Channel.WORKER,
            target=hold,
            metadata={"expired": len(rows), "days": EXPIRE_DAYS},
        )
    logger.info("mailhold.expired", extra={"count": len(rows)})
    return len(rows)


def resume_stalled(now=None) -> int:
    """Queue again a release left unfinished: by a worker that stopped, or
    with emails the mail service did not take. Every 10 minutes for a day,
    then once an hour."""
    from comms.models import HeldRelease

    now = now or timezone.now()
    queued = 0
    for release in HeldRelease.objects.filter(
        decided_at__lt=now - RESUME_AFTER,
        decided_at__gt=now - datetime.timedelta(days=7),
        chosen__gt=0,
    ):
        if now - release.decided_at > OFTEN and now.minute >= 10:
            continue
        if not progress(release)["finished"]:
            _queue(release.pk)
            queued += 1
    return queued
