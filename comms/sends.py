"""Sends and deliveries (0.109.0, D-SENDS, owner 2026-12-14): every message
the portal handed to an outside service, with that service's own reference,
whether the service confirmed it, and who caused it.

The owner's words: "I sent neighbor acknowledgements on an ARC, but I've no
idea if that actually happened. if someone else does it, I would want a way
to reconcile the send on the portal with the third party."

* **Email**: each message the relay took (``OutgoingEmail``: when, the kind,
  what it was about, the person it went to when known, who caused it, the
  relay and the relay's message id, which the relay's own dashboard
  searches by) and each one it refused (``EmailSendFailure``). Confirmed
  once the relay reported it delivered or bounced (``EmailDelivery``, read
  every five minutes). An API relay (SMTP2Go, Amazon SES) that has said
  nothing a day later is flagged "Not confirmed"; plain SMTP gives no
  reports, so its messages read "Sent (no delivery reports with SMTP)".
* **Paper mail by the mail service**: each letter the service took
  (``ProviderPiece``: its order id, the service's reference) and the
  statuses it reported (``ProviderPieceEvent``). A live letter with no
  status two days later is flagged.
* **Online payments**: the daily Stripe reconciliation's last run and its
  open differences (``payments.differences``), with a link to Online
  payments, where each difference is explained and closed.

* **Subject and recipients** (D-SENT-LIST, owner 2026-12-22, ``comms.sent_detail``):
  each email's subject and who it went to, by name and shortened address, for
  two years. Never the text or a whole address.

``withhold`` decides what one viewer sees of each row: nothing but the time,
kind and state of a send about a matter they are recused from or an item they
can't open; no subject for mail about someone's own login, or for a board
notification that was not meant for them. Search and filters run after it, so
they never find what it hides. The page is the board's, the manager's and the
auditor's (``comms.view_deliveries``). Every day ``reconcile`` counts what is
still unconfirmed and records it in the audit log (``comms.sends_reconciled``).
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field

from django.utils import timezone

from core.scoping import system_access

EMAIL_CONFIRM_HOURS = 24
MAIL_CONFIRM_HOURS = 48
WINDOW_DAYS = 7

# What an email or letter was about (core.email.mail_about), in words.
ABOUT_WORDS = {
    "arc_decision": "ARC decision",
    "arc_ack": "ARC approval acknowledgment",
    "arc_appeal": "ARC appeal",
    "arc_appeal_reminder": "ARC appeal reminder",
    "arc_signoff": "Neighbor acknowledgment request",
    "arc_request": "ARC request",
    "arc_completion": "ARC request",
    "arc_return": "ARC request",
    "arc_review_started": "ARC vote needed",
    "arc_review_due": "ARC review deadline reminder",
    "arc_deemed": "ARC approval by the deadline",
    "thread.request": "Request",
    "thread.arc": "ARC request",
    "thread.violation": "Violation notice",
    "thread.work_order": "Work order",
    "thread.committee_topic": "Committee discussion",
    "thread.committee_mail": "Committee conversation",
    "vote_reminder": "Voting reminder",
    "vote_cast": "Ballot received",
    "agenda_topic": "Board meeting topic request",
    "meeting_notice": "Meeting notice",
    "work_order": "Work order",
    "owner_comm": "Owner notice",
    "action_item": "Action item",
    "live_minutes": "Meeting minutes",
    "presidents_letter": "Annual Board Letter",
    "board_letter": "Board letter",
    "autopay_lapsed": "Yearly automatic payment not made",
    "autopay_late": "Automatic payment for a month posted late",
    "arc_signoff_closed": "Neighbor acknowledgment closed",
    "announcement": "Announcement",
    "monthly_statement": "Monthly statement",
}
DOCUMENT_ABOUT = "document."  # comms.document_send.ABOUT_PREFIX: a document sent by email

# Emails that tell who has or has not voted: only for those who may see turnout.
# An owner's agenda topic can be private to the owner and the board.
ABOUT_PERMISSION = {
    "vote_reminder": "vote.turnout",
    "vote_cast": "vote.turnout",
    "agenda_topic": "agenda.view",
}
# Records some readers of this page (the auditor) can't open: they still see
# that it was sent, to whom and whether it arrived, but not its subject. An email
# to a person that names no record ("") counts as one they can't open: its subject
# may say what the auditor can't see elsewhere (who wrote an unsigned vendor review).
SUBJECT_PERMISSION = {
    "": "owner_comms.view",
    "work_order": "workorder.manage",
    "board_letter": "letters.view",
    "owner_comm": "owner_comms.view",
    "announcement": "owner_comms.view",
    "monthly_statement": "owner_comms.view",
}
NO_SUBJECT_CLOSED = "Subject not shown: you can't open this item"
NO_SUBJECT_PRIVATE = "Subject not kept: it is about someone's own login"
NO_SUBJECT_BOARD = "Subject not shown: this board notification was not sent to you"
NO_SUBJECT_OLD = "Subject not on record"
RECUSED_WORDS = "A matter you are recused from"
CLOSED_WORDS = "An item you can't open"

CONFIRMED, WAITING, UNCONFIRMED, FAILED, UNTRACKED, TEST = (
    "confirmed",
    "waiting",
    "unconfirmed",
    "failed",
    "untracked",
    "test",
)
# A plain SMTP batch that stopped part-way: which ones went is not known
# (0.109.0 review BUG-004). Never "refused", so nobody resends blindly.
SMTP_PARTIAL = "smtp_stopped"
SMTP_PARTIAL_WORDS = (
    "Not known: the SMTP server stopped part-way through the batch; check before sending again"
)

TONES = {
    CONFIRMED: "success",
    WAITING: "neutral",
    UNCONFIRMED: "warning",
    FAILED: "danger",
    UNTRACKED: "neutral",
    TEST: "neutral",
}


@dataclass
class Send:
    channel: str  # "email" or "mail"
    at: datetime.datetime
    what: str
    about: str
    to: str
    by: str
    service: str
    reference: str
    state: str
    label: str
    reported_at: datetime.datetime | None = None
    about_key: str = ""
    extra: dict = field(default_factory=dict)
    subject: str = ""
    # Why there is no subject to show, in words.
    no_subject: str = ""
    # Each recipient's name (when known) and shortened address.
    recipients: list = field(default_factory=list)
    person_ids: frozenset = frozenset()
    # A board notification: the keyed hashes of those it was meant for.
    audience: frozenset | None = None

    @property
    def tone(self) -> str:
        return TONES[self.state]

    @property
    def flagged(self) -> bool:
        return self.state in (UNCONFIRMED, FAILED)

    @property
    def chip(self) -> str:
        """The status chip's few words (chips never wrap, 0.88): the label
        up to its first colon or bracket; the rest is :attr:`detail`."""
        return self._split()[0]

    @property
    def detail(self) -> str:
        return self._split()[1]

    def _split(self) -> tuple[str, str]:
        for sep, tail in ((": ", ""), (" (", ")")):
            head, found, rest = self.label.partition(sep)
            if found:
                rest = rest[: -len(tail)] if tail and rest.endswith(tail) else rest
                return head, rest[:1].upper() + rest[1:]
        return self.label, ""


def about_words(about: str) -> str:
    area, _sep, pk = (about or "").partition(":")
    if not area:
        return ""
    if area.startswith(DOCUMENT_ABOUT):
        return area.removeprefix(DOCUMENT_ABOUT).replace("_", " ").capitalize()
    words = ABOUT_WORDS.get(area, area.replace("_", " ").capitalize())
    # "12.2.10" is request 12, round 2: its number is enough here.
    pk = pk.partition(".")[0]
    # That number is the send's, not the request's.
    return f"{words} #{pk}" if pk and area not in ("arc_return", "arc_deemed") else words


def _by(user) -> str:
    if user is None:
        return "The portal (background task)"
    from core.people import audit_name

    return audit_name(user)


def _service(provider: str) -> str:
    from comms import email_api

    if email_api.is_api(provider):
        from comms import ses, smtp2go

        return {"smtp2go": smtp2go.LABEL, "ses": ses.LABEL}.get(provider, provider)
    return {"smtp": "SMTP server", "other": "Email server"}.get(provider, provider)


def _people(ids) -> dict:
    from community.models import Person

    ids = {i for i in ids if i}
    if not ids:
        return {}
    with system_access("sends: recipient names"):
        return {p.pk: p.display_name for p in Person.objects.filter(pk__in=ids)}


def emails(
    start: datetime.datetime | None,
    end: datetime.datetime | None,
    now=None,
    *,
    about_in=None,
) -> list[Send]:
    from comms import email_api
    from comms.delivery import BOUNCED, DELIVERED, _message_status
    from comms.models import EmailDelivery, EmailSendFailure, OutgoingEmail

    now = now or timezone.now()
    sent = OutgoingEmail.objects.all()
    failed = EmailSendFailure.objects.all()
    if about_in is not None:
        sent, failed = sent.filter(about__in=about_in), failed.filter(about__in=about_in)
    else:
        sent = sent.filter(sent_at__gte=start, sent_at__lt=end)
        failed = failed.filter(failed_at__gte=start, failed_at__lt=end)
    with system_access("sends: emails"):
        rows = list(sent.select_related("sent_by"))
        reports: dict[int, list] = {}
        for d in EmailDelivery.objects.filter(outgoing__in=rows).order_by("occurred_at"):
            reports.setdefault(d.outgoing_id, []).append(d)
        failures = list(failed.select_related("sent_by"))
    from comms import sent_detail

    details = sent_detail.by_ref([r.ref for r in rows] + [f.ref for f in failures])
    names = _people(
        [r.person_id for r in rows]
        + [f.person_id for f in failures]
        + [pk for d in details.values() for pk, _address in d.recipients]
    )
    out = []
    for row in rows:
        mine = reports.get(row.pk, [])
        status = _message_status(row, mine)
        tracked = email_api.is_api(row.provider)
        kinds = {d.kind for d in mine}
        if status == DELIVERED:
            state, label = CONFIRMED, "Delivered"
        elif status == BOUNCED:
            # The service reported it did not arrive: one to look at.
            state, label = FAILED, "Not delivered: the service reported a bounce"
        elif status == "held":
            state, label = UNTRACKED, "Held (pre-launch message hold)"
        elif not tracked:
            state, label = UNTRACKED, "Sent (no delivery reports with SMTP)"
        elif now - row.sent_at > datetime.timedelta(hours=EMAIL_CONFIRM_HOURS):
            state, label = UNCONFIRMED, f"Not confirmed by {_service(row.provider)}"
        elif "soft" in kinds:
            state, label = WAITING, "Bounced for now: the service is trying again"
        else:
            state, label = WAITING, "Sent: waiting for the delivery report"
        out.append(
            Send(
                channel="email",
                at=row.sent_at,
                what=row.get_mail_kind_display(),
                about=about_words(row.about),
                about_key=row.about,
                to=_to(names.get(row.person_id), row.recipients),
                by=_by(row.sent_by),
                service=_service(row.provider),
                reference=row.provider_message_id,
                state=state,
                label=label,
                reported_at=mine[-1].occurred_at if mine else None,
                **_detail(details.get(row.ref), row, names),
            )
        )
    for f in failures:
        out.append(
            Send(
                channel="email",
                at=f.failed_at,
                what=f.get_mail_kind_display(),
                about=about_words(f.about),
                about_key=f.about,
                to=_to(names.get(f.person_id), f.recipients),
                by=_by(f.sent_by),
                service=_service(f.provider),
                reference="",
                state=FAILED,
                label=SMTP_PARTIAL_WORDS
                if f.reason == SMTP_PARTIAL
                else f"Not sent: the service refused it ({f.reason or 'no reason given'})",
                **_detail(details.get(f.ref), f, names),
            )
        )
    return out


def _detail(detail, row, names: dict) -> dict:
    """The subject and recipients of one email, as ``Send`` fields."""
    known = {row.person_id} - {None}
    if detail is None:  # sent before the subject was kept, held, or past its time
        return {"no_subject": NO_SUBJECT_OLD, "person_ids": frozenset(known)}
    recipients = [
        {"name": names.get(pk, ""), "address": address} for pk, address in detail.recipients
    ]
    return {
        "subject": detail.subject,
        "no_subject": NO_SUBJECT_PRIVATE
        if detail.private
        else ("" if detail.subject else NO_SUBJECT_OLD),
        "recipients": recipients,
        "person_ids": frozenset(known | {pk for pk, _address in detail.recipients if pk}),
        "audience": frozenset(detail.audience.split()) if detail.board else None,
    }


def _to(name: str | None, count: int) -> str:
    if name:
        return name
    return f"{count} recipients" if count and count > 1 else "One recipient"


def letters(start: datetime.datetime, end: datetime.datetime, now=None) -> list[Send]:
    from comms.models import Mailing, ProviderMailing, ProviderPiece, ProviderPieceEvent
    from community.models import Lot

    now = now or timezone.now()
    with system_access("sends: letters"):
        mailings = list(
            ProviderMailing.objects.filter(sent_at__gte=start, sent_at__lt=end).select_related(
                "sent_by"
            )
        )
        pieces = list(ProviderPiece.objects.filter(provider_mailing__in=mailings).order_by("id"))
        events: dict[int, list] = {}
        for e in ProviderPieceEvent.objects.filter(piece__in=pieces).order_by("recorded_at"):
            events.setdefault(e.piece_id, []).append(e)
        kinds = dict(
            Mailing.objects.filter(pk__in=[m.mailing_id for m in mailings]).values_list(
                "pk", "kind"
            )
        )
        homes = {lot.pk: lot.label for lot in Lot.objects.filter(pk__in={p.lot_id for p in pieces})}
    by_id = {m.pk: m for m in mailings}
    from comms.models import MailingKind

    out = []
    for piece in pieces:
        pm = by_id[piece.provider_mailing_id]
        mine = events.get(piece.pk, [])
        statuses = [e for e in mine if e.field in ("status", "imb", "carrier")]
        errors = [e for e in mine if e.field == "error"]
        if not pm.live:
            state, label = TEST, "Test letter (nothing mailed)"
        elif errors:
            state, label = FAILED, f"The service could not send it ({errors[-1].value})"
        elif statuses:
            state, label = CONFIRMED, f"Reported by the service: {statuses[-1].value}"
        elif now - pm.sent_at > datetime.timedelta(hours=MAIL_CONFIRM_HOURS):
            state, label = UNCONFIRMED, "No status from the service yet"
        else:
            state, label = WAITING, "Taken by the service, waiting for its first status"
        kind = kinds.get(pm.mailing_id, "")
        out.append(
            Send(
                channel="mail",
                at=pm.sent_at,
                what=(MailingKind(kind).label if kind in MailingKind.values else "Letter")
                + (" (certified copy)" if piece.copy == piece.CERTIFIED else ""),
                about=f"Mailing #{pm.mailing_id}",
                # An envelope of a combined mailing is judged by what it carries.
                about_key=f"mailing:{pm.mailing_id}"
                + (f"-{piece.group}" if kind == MailingKind.COMBINED else ""),
                to=homes.get(piece.lot_id) or f"Home #{piece.lot_id}",
                by=_by(pm.sent_by),
                service=pm.provider.capitalize() if pm.provider else "Mail service",
                reference=piece.order_id,
                state=state,
                label=label,
                reported_at=statuses[-1].recorded_at if statuses else None,
                extra={"mailing_id": pm.mailing_id},
            )
        )
    return out


def payments_summary() -> dict | None:
    """The daily Stripe reconciliation: its last run and the open
    differences; None when online payments were never reconciled."""
    from payments import differences
    from payments.models import StripeReconciliation

    run = StripeReconciliation.objects.order_by("-ran_at", "-id").first()
    if run is None:
        return None
    open_ = differences.open_problems(run)
    return {
        "ran_at": run.ran_at,
        "ok": not open_,
        "open": len(open_),
        "checked_payments": run.checked_payments,
        "checked_payouts": run.checked_payouts,
    }


def window(start: datetime.date, end: datetime.date):
    a = timezone.make_aware(datetime.datetime.combine(start, datetime.time.min))
    b = timezone.make_aware(
        datetime.datetime.combine(end + datetime.timedelta(days=1), datetime.time.min)
    )
    return a, b


def all_sends(start: datetime.date, end: datetime.date, now=None) -> list[Send]:
    a, b = window(start, end)
    rows = emails(a, b, now) + letters(a, b, now)
    rows.sort(key=lambda s: s.at, reverse=True)
    return rows


def for_abouts(abouts) -> dict[str, list[Send]]:
    """Every email about each of these records, oldest first, in one pass
    (the caller has checked that the viewer may see the records)."""
    abouts = [a for a in abouts if a]
    if not abouts:
        return {}
    out: dict[str, list[Send]] = {}
    for row in sorted(emails(None, None, about_in=abouts), key=lambda s: s.at):
        out.setdefault(row.about_key, []).append(row)
    return out


def for_about(about: str) -> list[Send]:
    return for_abouts([about]).get(about, [])


def reconcile(now=None) -> dict:
    """The daily check: what is still unconfirmed or failed over the last
    week, counted and audited (ids and counts only)."""
    from audit.services import record_event

    now = now or timezone.now()
    today = timezone.localdate(now)
    rows = all_sends(today - datetime.timedelta(days=WINDOW_DAYS), today, now)
    counts = {
        "emails": sum(1 for s in rows if s.channel == "email"),
        "letters": sum(1 for s in rows if s.channel == "mail"),
        "unconfirmed": sum(1 for s in rows if s.state == UNCONFIRMED),
        "failed": sum(1 for s in rows if s.state == FAILED),
    }
    record_event("comms.sends_reconciled", metadata=counts)
    return counts


def flagged_count(now=None) -> int:
    """For the board's My items: sends of the last week to look at."""
    now = now or timezone.now()
    today = timezone.localdate(now)
    return sum(
        1 for s in all_sends(today - datetime.timedelta(days=WINDOW_DAYS), today, now) if s.flagged
    )


def _mailing_matters(mailing, envelope: str = "") -> list:
    """What the letters of a mailing are about: the document, the owner notice
    or the collection case it carries, and those of every part of a combined
    mailing (as ``print_mail.refuse_own`` checks before sending), or only the parts in
    one ``envelope`` of it (#523)."""
    from comms import combine, document_send, owner_comms, papermail, print_mail

    out = []
    parts = combine.parts(mailing) if combine.is_combined(mailing) else [mailing]
    if envelope:
        inside = {int(p[0]) for p in mailing.groups[int(envelope)]["parts"]}
        parts = [part for part in parts if part.pk in inside]
    for part in parts:
        spec = papermail.document_spec(part)
        letter = print_mail.case_letter(part)
        out += [
            document_send.record_of(spec) if spec else owner_comms.for_mailing(part),
            letter.case if letter else None,
        ]
    return [matter for matter in out if matter is not None]


def _send_matter(area: str, pk: str, about_items, apps):
    """The matter a send's ``area:pk`` key names (a list for a mailing), or
    None. Owner notices
    (``owner_comm``) and their paper letters (``mailing``, through the
    communication or the document the mailing carries) count too (Aikido #55)."""
    if area.startswith(DOCUMENT_ABOUT):
        from comms import document_send

        kind = area.removeprefix(DOCUMENT_ABOUT)
        matter = document_send.record_of({"kind": kind, "key": pk})
        if matter is None:
            raise LookupError("a document that can no longer be checked")
        return matter
    pk, _dash, envelope = pk.partition("-")
    pk = pk.partition(".")[0]  # "12.2.10": request 12, round 2 (arc.review_emails)
    if not pk.isdigit():
        return None
    with system_access("sends: is the viewer recused from this matter"):
        if area == "owner_comm":
            from comms.models import OwnerCommunication

            return OwnerCommunication.objects.filter(pk=int(pk)).first()
        if area == "mailing":
            from comms.models import Mailing

            mailing = Mailing.objects.filter(pk=int(pk)).first()
            return _mailing_matters(mailing, envelope) if mailing is not None else None
        item = about_items.get(area)
        if not item:
            return None
        model, path = item
        obj = apps.get_model(model)._default_manager.filter(pk=int(pk)).first()
        for part in [p for p in path.split("__") if p] if obj is not None else []:
            obj = getattr(obj, part, None)
        return obj


def _clear(row: Send, words: str) -> None:
    row.about = words
    row.to = row.by = row.reference = row.subject = row.no_subject = row.about_key = ""
    row.recipients, row.person_ids, row.audience = [], frozenset(), None


def _thread_judgement(user, kind: str, pk: str) -> str:
    """An email about a thread: whether this viewer may open the item, through
    the thread's own scoping (a request private to its household, a committee's
    conversation), and is not recused from it."""
    from django.http import Http404

    from arc.services import is_recused
    from comms import threads

    try:
        obj = threads.subject_for(kind, int(pk), user)
    except Http404:
        return CLOSED_WORDS
    if kind == "arc":
        return RECUSED_WORDS if is_recused(user, obj) else ""
    return RECUSED_WORDS if threads._recused(kind, obj, user) else ""


def withhold(user, rows: list[Send]) -> list[Send]:
    """What this viewer sees of each send. One about a matter they are recused
    from (an ARC request by its applicant, affected and neighboring homes; any
    other D65 own matter) or an item they can't open keeps its time, channel
    and state only: no recipient, subject, sender, record or reference
    (0.109.0 review EXP-005). The ARC panel hides them the same way. A board
    notification not meant for them keeps everything but its subject, unless
    its item was checked here: whoever may open the item sees the same words
    there, so being left out of the email hides nothing from them (#523)."""
    from django.apps import apps

    from arc.models import ArcRequest
    from arc.services import is_recused
    from comms.bounces import address_hash
    from comms.inbox import THREAD_ABOUT_PREFIX
    from comms.testmail import ABOUT_ITEMS
    from core import conflicts, policy

    # key -> (words when withheld else "", whether an item was found and checked)
    cache: dict[str, tuple[str, bool]] = {}

    def judge(key: str) -> tuple[str, bool]:
        if key in cache:
            return cache[key]
        area, _sep, pk = key.partition(":")
        out = ("", False)
        try:
            if area in ABOUT_PERMISSION and not policy.can(user, ABOUT_PERMISSION[area]):
                out = (CLOSED_WORDS, True)
            elif area.startswith(THREAD_ABOUT_PREFIX):
                kind = area.removeprefix(THREAD_ABOUT_PREFIX)
                out = (_thread_judgement(user, kind, pk), True)
            else:
                found = _send_matter(area, pk, ABOUT_ITEMS, apps)
                matters = found if isinstance(found, list) else [found]
                for obj in [m for m in matters if m is not None]:
                    if isinstance(obj, ArcRequest):
                        own = is_recused(user, obj)
                    else:
                        own = conflicts.own_matter(user, obj)
                    out = (RECUSED_WORDS if own else "", True)
                    if own:
                        break
        except Exception:  # fail closed (Aikido #55): a matter we can't judge is withheld
            out = (RECUSED_WORDS, True)
        cache[key] = out
        return out

    mine = address_hash(user.email) if user.email else ""
    for r in rows:
        words, checked = judge(r.about_key) if r.about_key else ("", False)
        if words:
            _clear(r, words)
            continue
        area = r.about_key.partition(":")[0]
        # A board notification without a record is judged by its audience below.
        needed = SUBJECT_PERMISSION.get(area) if area or r.audience is None else None
        if needed and r.subject and not policy.can(user, needed):
            r.subject, r.no_subject = "", NO_SUBJECT_CLOSED
        elif r.audience is not None and not checked and r.subject and mine not in r.audience:
            r.subject, r.no_subject = "", NO_SUBJECT_BOARD
    return rows


def matching(rows: list[Send], words: str) -> list[Send]:
    """The rows (already through ``withhold``) whose subject, recipient, item
    or reference holds every word of a search."""
    wanted = words.lower().split()

    def text(r: Send) -> str:
        people = " ".join(f"{p['name']} {p['address']}" for p in r.recipients)
        return " ".join([r.subject, r.what, r.about, r.to, people, r.reference]).lower()

    return [r for r in rows if all(w in text(r) for w in wanted)]
