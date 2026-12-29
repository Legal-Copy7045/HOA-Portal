"""Send an owner-addressed PDF by email or by mail (owner 2026-12-04, 0.71.0).

Next to the existing download of a document addressed to an owner, the
board side gets **Send by email** and **Send by paper mail** (``partials`` tag
``{% send_document kind key %}``, POST ``document_send``):

* the people the document is addressed to are listed with their chosen way
  ("<name>'s chosen way is email": an active login with an email and
  official notices by email, D44; otherwise mail), but either button works;
* **email**: the PDF attached, to each of those people with an active login
  and an email (never anyone else);
* **mail**: the mail class is asked (First-Class; Certified + First-Class;
  Certified with return receipt + First-Class). One Paper mail letter per
  postal address of those people (``postal_address``: never a home a
  former owner left), the document itself printed as the letter with that
  letter's address at the window (``core.pdf.window_recipient``); the
  mailing keeps ids only (``shared_values["document"]``) and the PDF is made
  again whenever it prints. Sent at once through the chosen print-and-mail
  service when it is ready (``comms.services.send_if_service_ready``),
  otherwise it waits in Paper mail to print. Certified uses
  ``shared_values[papermail.CERTIFIED]``, the return receipt
  ``shared_values[RECEIPT]``.

Who: exactly who may act on the page that offers the PDF (each kind's
``permission``, through ``core.policy.require``; the object is fetched
through its scoped queryset, out of scope is 404), plus ``mail.print`` for
letters; never on one's own matter (``core.conflicts``). Audit
``document.sent``: kind, ids, channel, class and counts, no personal data.
The Mailing is append-only like every Paper mail mailing.

The kinds and how each is found, who it is addressed to and how it is made
are in ``comms/sendable.py``.
"""

from __future__ import annotations

import base64
import logging
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field

from django.core.exceptions import PermissionDenied
from django.core.mail import EmailMessage, get_connection
from django.http import Http404

from audit.services import record_event
from core.policy import can, require
from core.scoping import system_access

logger = logging.getLogger(__name__)

EMAIL, MAIL = "email", "mail"
FIRST_CLASS, CERTIFIED, CERTIFIED_RECEIPT = "first_class", "certified", "certified_receipt"
CLASSES = (
    (FIRST_CLASS, "First-Class"),
    (CERTIFIED, "Certified + First-Class"),
    (CERTIFIED_RECEIPT, "Certified with return receipt + First-Class"),
)
CLASS_LABELS = dict(CLASSES)


ABOUT_PREFIX = "document."  # core.email.mail_about areas of these emails


class SendError(ValueError):
    """A refusal the page shows."""


@dataclass
class Document:
    """One sendable document, as its page offers it."""

    kind: str
    key: str  # the object's id as the page names it ("12", "12-first")
    title: str  # "Violation notice"
    filename: str  # no names or numbers of people
    lot: object | None
    people: list[int]  # whom it is addressed to (Person ids)
    matter: object  # for core.conflicts (own matter)
    area: str  # conflicts' area word
    permission: str  # the page's own action (core/policy.py)
    page_url: str
    source_url: str  # the download's URL name (its feature decides, core.features)
    render: Callable[..., bytes] = field(repr=False, default=None)  # (final=False) -> PDF
    # False: a form or certificate that never says who it is mailed to. A print-and-mail
    # service gets it behind a page with the name and address (D-RIGHT-HOME).
    names_recipient: bool = True
    email_ok: bool = True
    classes: tuple = (FIRST_CLASS, CERTIFIED, CERTIFIED_RECEIPT)
    default_class: str = FIRST_CLASS
    extra_check: Callable[[object], bool] | None = field(repr=False, default=None)
    # 0.88.0: people addressed at their own homes (Person id -> Lot): a
    # document sent to several homes (the ARC neighbor form goes to each
    # waiting neighbor). Without it everyone is addressed at ``lot``.
    people_lots: dict | None = field(repr=False, default=None)
    # Called after a send succeeded, with the channel (the neighbor form
    # marks the neighbors it went to as asked).
    after_send: Callable[[str], None] | None = field(repr=False, default=None)
    # Called when a Paper mail mailing of it is recorded as actually mailed
    # (by hand or by the print-and-mail service), with the homes its letters
    # went to and when (0.88.0 review, C-N1: the neighbor form counts as
    # asked, and its deadline starts, only then; a held or unsent mailing
    # starts nothing).
    after_mailed: Callable[[set, object, object], None] | None = field(repr=False, default=None)
    # When the mailing being recorded was prepared: what was added since is not in it.
    prepared_at: object = field(repr=False, default=None)
    # Its own record says which person mailed it, through the service too (#499).
    names_sender: bool = False
    # Owner 2026-12-12: who may Send by paper mail. ``mail.print`` (board and
    # manager, through Paper mail) unless the kind names a narrower right of
    # its own (ARC decision letters: ``arc.letter_mail``, ARC reviewers too).
    # Someone who holds only that right never opens Paper mail: the letter
    # goes straight to the print-and-mail service (``_mail_direct``).
    mail_permission: str = "mail.print"
    # Extra ids for the audit event of a send (the resale certificate's
    # number, D-RESALE-HISTORY); ids only, never names or addresses.
    audit: dict = field(default_factory=dict)

    @property
    def spec(self) -> dict:
        """What a Paper mail mailing keeps: ids only (with ``audit``'s ids,
        so the mailing prints and records the copy it was made for, e.g. the
        resale certificate's number; 0.107.0 review SEC-003)."""
        return {"kind": self.kind, "key": self.key, **self.audit}

    def pin(self, spec: dict) -> Document:
        """The copy a prepared mailing was made for (``spec``'s ids)."""
        self.audit = {**self.audit, **{k: spec[k] for k in self.audit if k in spec}}
        return self


# --- Finding a document -------------------------------------------------------------------


def load(kind: str, key: str, user=None, *, final: bool = False) -> Document:
    """The document of ``kind`` with ``key``: for ``user`` through the page's
    scoped queryset (out of scope or unknown: Http404); with no user, for
    printing a prepared mailing (Paper mail checked ``mail.print``).
    ``final``: the copy that is printed or sent (an invitation letter then
    gets its one-time code; a preview never does)."""
    from comms import sendable

    loader = sendable.KINDS.get(kind)
    if loader is None:
        raise Http404
    doc = loader(str(key), user, final=final)
    if doc is None:
        raise Http404
    return doc


def may_send(user, doc: Document) -> bool:
    """Whether ``user`` may send it: the page's own action, no recusal, not
    their own matter. Mail also needs ``mail.print`` (``may_mail``)."""
    from core import conflicts, features

    if not features.url_name_enabled(doc.source_url):
        return False
    if not can(user, doc.permission):
        return False
    if doc.extra_check is not None and not doc.extra_check(user):
        return False
    return not conflicts.own_matter(user, doc.matter)


def may_mail(user, doc: Document | None = None) -> bool:
    """Whether ``user`` may Send by paper mail (``doc``: its own mail right)."""
    if can(user, "mail.print"):
        return True
    return doc is not None and doc.mail_permission != "mail.print" and _direct_ok(user, doc)


def _direct_ok(user, doc: Document) -> bool:
    """A narrower mail right (not ``mail.print``): the kind's right, and the
    print-and-mail service ready (without Paper mail, nothing else could
    print it)."""
    from comms import print_mail

    if not can(user, doc.mail_permission):
        return False
    # The mailing carries the document as an enclosure, so the service must take
    # one (DocuPost does not): the same check the send makes (0.101.0 review BUG-002).
    ready, _why = print_mail.service_ready(enclosure=True)
    return ready


def _already_mailed(doc: Document) -> bool:
    """A mailing of this document that was not closed as not sent."""
    return mailed_since(doc.kind, doc.key)


def _mailed_before(doc: Document) -> str:
    """ "sent" once a mailing of this document went out, "sending" while the mail service
    has it or may have it, "waiting" while one waits in Paper mail, else ""."""
    from comms.models import Mailing

    with system_access("document send: mailed before"):
        return mailings_state(
            Mailing.objects.filter(
                shared_values__document__kind=doc.kind, shared_values__document__key=str(doc.key)
            )
        )


def mailings_state(mailings) -> str:
    """``_mailed_before`` for these mailings of one letter."""
    from comms import combine, papermail, print_mail, service_send
    from comms.models import ProviderMailing

    found = ""
    with system_access("document send: mailed before"):
        for mailing in mailings:
            event = papermail.closing_event(mailing)
            if event is not None and event.kind == "discarded":
                continue
            # In a combined mailing, that one has the news (#583).
            held = combine.holder(mailing) or mailing
            if print_mail.all_canceled(held, mailing):  # nobody got it: to be sent again (#689)
                continue
            if event is not None:
                return "sent"
            mailing = held
            event = papermail.closing_event(mailing)
            if event is not None and event.kind != "discarded":
                return "sent"
            if (
                service_send.pending(mailing)
                or service_send.to_check(mailing)
                or print_mail.uncertain_letters(mailing)  # it may have been mailed (#499)
            ):
                found = "sending"
            elif print_mail.none_sent(mailing):  # refused by the service: still to mail
                found = found or "waiting"
            elif ProviderMailing.objects.filter(mailing=mailing).exists():
                return "sent"
            else:
                found = found or "waiting"
    return found


def mailed_since(kind: str, key: str, since=None) -> bool:
    """A mailing of document ``kind``/``key`` (made at or after ``since``, when
    given) that was not closed as not sent."""
    from comms import combine, papermail, print_mail
    from comms.models import Mailing

    with system_access("document send: mailed before"):
        rows = Mailing.objects.filter(
            shared_values__document__kind=kind, shared_values__document__key=str(key)
        )
        if since is not None:
            rows = rows.filter(created_at__gte=since)
        for mailing in rows:
            event = papermail.closing_event(mailing)
            if event is not None and event.kind == "discarded":
                continue
            if not print_mail.all_canceled(combine.holder(mailing) or mailing, mailing):
                return True
    return False


# --- Who and how --------------------------------------------------------------------------


def _people(doc: Document) -> list:
    from community.models import Person

    with system_access("document send: people"):
        found = {p.pk: p for p in Person.objects.filter(pk__in=doc.people).select_related("user")}
    return [found[i] for i in doc.people if i in found]


def chosen_way(person) -> str:
    """EMAIL when the person chose official notices by email (D44) and has an
    email on file, login or not (D-NOLOGIN, owner 2026-12-17: "these should
    only be sent by mail if the HO hasn't opted for email"); MAIL otherwise."""
    from community.models import ContactProfile
    from community.services import email_on_file

    if not email_on_file(person):
        return MAIL
    with system_access("document send: notice choice"):
        consent = ContactProfile.objects.filter(
            person_id=person.pk, electronic_notice_consent=True
        ).exists()
    return EMAIL if consent else MAIL


def preference_lines(doc: Document) -> list[dict]:
    """One line per addressed person: "<name>'s chosen way is email"."""
    out = []
    for person in _people(doc):
        way = chosen_way(person)
        out.append(
            {
                "name": person.display_name,
                "way": way,
                "text": f"{person.display_name}'s chosen way is {way}",
            }
        )
    return out


def email_targets(doc: Document) -> list[dict]:
    """The addressed people with an email on file: everyone with a login's
    sign-in email, as before; without a login only someone who chose email
    (D-NOLOGIN; release review BUG-003: an email on record nobody confirmed
    by choosing email is never written to)."""
    from community.services import email_on_file

    out = []
    for person in _people(doc):
        email = email_on_file(person)
        if email and not person.user_id and chosen_way(person) != EMAIL:
            continue
        if email:
            out.append({"person_id": person.pk, "name": person.display_name, "email": email})
    return out


def mail_groups(doc: Document) -> list[dict]:
    """One letter per postal address of the addressed people (Paper mail's
    groups: lot, people, names, address); people with no address are left
    out (``left_out``)."""
    from community.services import postal_address

    groups: dict[str, dict] = {}
    for person in _people(doc):
        lot = (doc.people_lots or {}).get(person.pk, doc.lot)
        with system_access("document send: postal address"):
            address, _source = postal_address(person, lot)
        address = (address or "").strip()
        if not address or lot is None:
            continue
        key = " ".join(address.lower().split())
        group = groups.setdefault(
            key,
            {"lot": lot, "people": [], "names": [], "address": address, "fixed": True},
        )
        group["people"].append(person.pk)
        group["names"].append(person.display_name)
    return list(groups.values())


# Said in the question before a second copy goes (#490, D-ASK).
MAILED_NOTES = {
    "sent": "It was already sent by paper mail: this sends it again.",
    "sending": "It is with the mail service, or may be: look at it in Paper mail first. "
    "This sends another copy.",
    "waiting": "It is already in Paper mail and not mailed yet: this makes another copy.",
}


def offer(user, doc: Document) -> dict | None:
    """What the page shows next to the download, or None when ``user`` may
    not send it."""
    if not may_send(user, doc):
        return None
    from comms import services as comms

    groups = mail_groups(doc)
    can_mail = may_mail(user, doc) and bool(groups)
    before = _mailed_before(doc) if can_mail else ""
    targets = email_targets(doc) if doc.email_ok else []
    again = before and not can(user, "mail.print")  # their second send is refused (_mail_direct)
    return {
        "doc": doc,
        "preference": preference_lines(doc),
        "can_email": doc.email_ok and bool(targets),
        "emails": len(targets),
        "can_mail": can_mail and not again,
        # Asked "send it again?" (#490); a second copy stays possible.
        "mailed_before": before,
        "mail_note": MAILED_NOTES.get(before, MAILED_NOTES["waiting"]) if before else "",
        # Owner 2026-12-12: every letter can go by the mail service; someone
        # who may send it but not mail is told who does.
        "mail_by_others": (again or not may_mail(user, doc)) and bool(groups),
        "letters": len(groups),
        "classes": [(k, CLASS_LABELS[k]) for k in doc.classes],
        "default_class": doc.default_class,
        "service": comms.print_mail_outlook(len(groups), 1) if groups else {},
    }


# --- Sending ------------------------------------------------------------------------------


def _email(doc: Document, targets: list[dict]) -> tuple[int, int, int]:
    """(sent, failed, held back on purpose): the PDF attached, one message per person."""
    from django.conf import settings

    from comms import mailhold
    from core import pdf
    from core.email import KIND_HEADER, NOTICE, mail_about
    from core.site_name import short_name

    # The emailed copy is never folded into an envelope: plain (D180).
    with system_access("document send: the emailed copy"), pdf.plain_layout():
        data = doc.render(final=True)
    subject = f"[{short_name()}] {doc.title}"
    body = "\n".join(
        [
            f"{settings.SITE_NAME} is sending you this document: {doc.title}.",
            "",
            "It is attached to this email as a PDF. You can also find it with your home's "
            "records online (sign in first):",
            settings.PORTAL_BASE_URL + doc.page_url,
            "",
            f"-- \n{settings.SITE_NAME}",
        ]
    )
    try:
        connection = get_connection(fail_silently=False)
    except Exception:
        return 0, len(targets), 0
    sent = failed = held = 0
    for t in targets:
        message = EmailMessage(
            subject, body, None, [t["email"]], connection=connection, headers={KIND_HEADER: NOTICE}
        )
        message.attach(doc.filename, data, "application/pdf")
        try:
            # Its matter, so the list of sent email checks recusal (D-SENT-LIST).
            with mail_about(f"{ABOUT_PREFIX}{doc.kind}", doc.key):
                taken = message.send()
            if taken:
                sent += 1
            elif mailhold.held_on_purpose(t["email"]):
                held += 1  # nobody received it: the pre-launch hold keeps it
            else:
                failed += 1
        except Exception:
            failed += 1
    if failed:
        logger.warning("comms.document_email_failed", extra={"failed": failed})
    return sent, failed, held


class Outdated(Exception):
    """A held document email whose notice has been replaced by a newer one since."""


def release_held(content: dict, held_at) -> bool:
    """Just before the email of a document that the pre-launch hold kept (``content``,
    comms.mailhold_release) goes out: records the send, and the first letter of a violation
    notice is drawn again, so that it names the days counted from today. Whether anything
    was recorded; ``mailhold_release._send_document`` says when it counts."""
    from core import pdf

    area, _, key = (content.get("about") or "").partition(":")
    if not area.startswith(ABOUT_PREFIX) or not key:
        return False
    try:
        doc = load(area.removeprefix(ABOUT_PREFIX), key)
    except Http404:
        return False  # gone since: the letter goes as it was
    if doc.after_send is None:
        return False
    if doc.kind == "violation_notice":
        # The seller's letter: put back to Reported by the sale, or the buyer has their own.
        if doc.matter.noticed_at > held_at or doc.matter.state == "open":
            raise Outdated
        with system_access("document send: a held email"), pdf.plain_layout():
            data = base64.b64encode(doc.render(final=True)).decode()
        for item in content.get("attachments") or []:
            if item["name"] == doc.filename:
                item["data"] = data
    doc.after_send(EMAIL)
    return True


def _mail(
    doc: Document, mail_class: str, *, actor, request, background: bool = False
) -> tuple[object, str, dict]:
    from comms import papermail
    from comms import services as comms

    groups = mail_groups(doc)
    if not groups:
        raise SendError("Nobody this is addressed to has a mailing address on record.")
    street = " ".join((getattr(doc.lot, "street_address", "") or "").split())
    try:
        mailing = papermail.create_mailing(
            actor=actor,
            defaults=papermail.source_defaults(),
            subject=f"{doc.title}{f' ({street})' if street else ''}",
            body=(
                f"The {doc.title.lower()} is printed as it is, one copy for each address; "
                "there is no cover letter."
            ),
            lot_id=doc.lot.pk,
            groups=groups,
            request=request,
            certified=mail_class != FIRST_CLASS,
            document=doc.spec,
            receipt=mail_class == CERTIFIED_RECEIPT,
        )
    except papermail.PaperMailError as exc:
        raise SendError(str(exc)) from exc
    # ``background``: through the worker (owner 2026-12-04, Send by paper mail):
    # the mailing's page follows the send.
    outcome, service = comms.send_if_service_ready(
        mailing.pk,
        actor=actor,
        request=request,
        receipt=mail_class == CERTIFIED_RECEIPT,
        background=background,
    )
    return mailing, outcome, service


def _mail_direct(doc: Document, mail_class: str, *, actor, request) -> tuple[object, str, dict]:
    """Send by paper mail for someone with the kind's own mail right but not Paper
    mail (owner 2026-12-12: an ARC reviewer mails the ARC decision letter).
    Only when the print-and-mail service is ready, never twice for one
    document (unless an earlier mailing was closed as not sent), in this
    request; the Paper mail steps run under a grant of exactly what they
    check (``core.policy.granted_for``), and the reviewer is sent back to the
    request's page, never to Paper mail, so no mailing address is shown.
    The service's invoice still waits for the usual approval."""
    from comms import print_mail
    from core.policy import granted_for

    if doc.mail_permission == "mail.print":
        raise PermissionDenied("mail.print")
    ready, why = print_mail.service_ready(enclosure=True, request=request)
    if not ready:
        raise SendError(
            f"The print-and-mail service cannot take it now ({why}): the board or manager "
            "sends it from this page."
        )
    # One send at a time per document, so a double press never mails it twice
    # (0.101.0 review EXP-002). A session lock, not a transaction: the service's
    # own records must stand even if a later step fails.
    with _document_lock(doc):
        if _already_mailed(doc):
            raise SendError(
                f"The {doc.title.lower()} was already sent by mail; the board or manager can "
                "send it again."
            )
        with granted_for(actor, {"mail.print", "invoice.enter", "vendor.manage"}, because=doc.kind):
            mailing, outcome, service = _mail(
                doc, mail_class, actor=actor, request=request, background=False
            )
    if outcome not in ("service", "service_test", "service_queued", "service_sending"):
        # The service's reason can quote the owner's mailing address, which the
        # reviewer never sees (SEC-002; 0.101.0 review EXP-001): say only what
        # happens next. The full reason stays on the mailing in Paper mail.
        service["problem"] = "the service could not take this letter; the board or manager sends it"
    return mailing, outcome, service


@contextmanager
def _document_lock(doc: Document):
    """A database session lock on one document's mailing (held across the
    service call, released however it ends)."""
    from django.db import connection

    from core import locks

    keys = [locks.table_key("document_send_mail"), locks.row_key(f"{doc.kind}:{doc.key}")]
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_lock(%s, %s)", keys)
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(%s, %s)", keys)


def send(
    kind: str,
    key: str,
    *,
    channel: str,
    mail_class: str = FIRST_CLASS,
    actor,
    request=None,
    prepared: bool = False,
    background: bool = False,
    again: bool = True,
) -> dict:
    """Send the document now by ``channel``. The document is fetched through
    ``actor``'s scoped queryset (404 when out of scope); ``prepared``: the
    caller made it just now for this send (a printed invitation, after its
    own checks), so it is fetched by id. The page's permission, recusal and
    own-matter rules apply either way. ``background``: a letter goes through
    the print-and-mail service from the background worker (the Send by paper mail
    button, owner 2026-12-04); otherwise in this request. ``again``: a second
    copy is meant (the page asked); False refuses one already mailed."""
    from core import conflicts

    doc = load(kind, key, None if prepared else actor)
    from core import features

    if not features.url_name_enabled(doc.source_url, request):
        raise Http404
    require(actor, doc.permission)
    if doc.extra_check is not None and not doc.extra_check(actor):
        raise SendError("You are recused from this matter: someone else sends it.")
    conflicts.refuse(
        actor,
        doc.matter,
        area=doc.area,
        action="send_document",
        request=request,
        error=SendError,
        message="This is your own matter: another board member sends it.",
    )
    emailed = failed = held = 0
    mailing, outcome, service = None, "", {}
    if channel == EMAIL:
        if not doc.email_ok:
            raise SendError("This document goes by mail only.")
        targets = email_targets(doc)
        if not targets:
            raise SendError("Nobody this is addressed to has an email on file.")
        emailed, failed, held = _email(doc, targets)
    elif channel == MAIL:
        if mail_class not in doc.classes:
            raise SendError("Choose how to mail it.")
        if doc.mail_permission == "mail.print" or can(actor, "mail.print"):
            require(actor, "mail.print")
            # In turn per document (#689): the page asked "send it again?" only
            # when it was already mailed, so a second press, an old tab or a
            # second board member is asked first.
            with _document_lock(doc):
                if not again and _mailed_before(doc):
                    raise SendError(
                        f"The {doc.title.lower()} was already sent or prepared for paper mail. "
                        "This page now shows that: send it again only if a second copy is meant."
                    )
                mailing, outcome, service = _mail(
                    doc, mail_class, actor=actor, request=request, background=background
                )
        else:
            require(actor, doc.mail_permission)
            mailing, outcome, service = _mail_direct(doc, mail_class, actor=actor, request=request)
    else:
        raise SendError("Choose email or mail.")
    if doc.after_send is not None and (emailed or mailing is not None):
        doc.after_send(channel)
    record_event(
        "document.sent",
        actor=actor,
        request=request,
        target=doc.matter if hasattr(doc.matter, "_meta") else None,
        metadata={
            "kind": doc.kind,
            "object_key": doc.key,
            "lot_id": getattr(doc.lot, "pk", None),
            "channel": channel,
            "mail_class": mail_class if channel == MAIL else "",
            "emailed": emailed,
            "email_failed": failed,
            "letters": mailing.letters_count if mailing else 0,
            "mailing_id": mailing.pk if mailing else None,
            "post": outcome,
            **doc.audit,
        },
    )
    return {
        "doc": doc,
        "channel": channel,
        "mail_class": mail_class,
        "emailed": emailed,
        "email_failed": failed,
        "email_held": held,
        "letters": mailing.letters_count if mailing else 0,
        "mailing_id": mailing.pk if mailing else None,
        "post": outcome,
        "service": service,
    }


def result_message(result: dict) -> str:
    """What the page says after a send."""
    title = result["doc"].title
    if result["channel"] == EMAIL:
        n, bad = result["emailed"], result["email_failed"]
        text = f"{title} emailed to {n} {'person' if n == 1 else 'people'}"
        if bad:
            text += f"; {bad} email(s) could not be sent"
        if waiting := result["email_held"]:
            text += f"; {waiting} email(s) held back, because the portal holds its messages for now"
        return text + "."
    letters = result["letters"]
    what = f"{letters} letter{'s' if letters != 1 else ''}"
    how = CLASS_LABELS.get(result["mail_class"], "")
    post, name = result["post"], result["service"].get("name", "")
    if post == "service":
        tail = f"sent through {name}"
    elif post == "service_test":
        tail = f"sent to {name} in test mode: nothing is mailed"
    elif post == "service_queued":
        tail = f"handed to {name}"
    elif post == "service_sending":
        tail = f"being sent through {name}: its progress shows on the mailing's page"
    elif post == "service_failed":
        tail = (
            f"could not go through {name} ({result['service'].get('problem', '')}): "
            "print it from Paper mail"
        )
    else:
        tail = "ready to print and mail by hand in Paper mail"
    return f"{title} by mail ({how}): {what} {tail}."


# --- Printing a prepared mailing (comms/papermail.py) ----------------------------------------


def cover_letter(spec: dict, letter: dict, day) -> bytes | None:
    """The page with the name and address that goes over a document that prints none
    (``Document.names_recipient``), else None."""
    from core import pdf

    try:
        doc = load(str(spec["kind"]), str(spec["key"]), None)
    except (Http404, KeyError, TypeError):
        return None
    if doc.names_recipient:
        return None
    lines = [letter["owner_names"], *[x for x in letter["address"].splitlines() if x.strip()]]
    opening = pdf.letter_opening(recipient=lines, date=day, subject=doc.title)
    words = ("normal", f"Enclosed: {doc.title}.")
    return pdf.render([*opening, words], title=doc.title)


def render_letter(spec: dict, letter: dict, *, final: bool) -> bytes | None:
    """The document of a Paper mail mailing for one of its letters, with
    that letter's names and address at the envelope window; None when the
    document is gone. Paper mail checked ``mail.print``."""
    from core import pdf

    try:
        doc = load(str(spec["kind"]), str(spec["key"]), None, final=final).pin(spec)
    except (Http404, KeyError, TypeError):
        return None
    lines = [letter["owner_names"], *[x for x in letter["address"].splitlines() if x.strip()]]
    try:
        with pdf.window_recipient(lines), system_access("paper mail: a sent document"):
            return doc.render(final=final)
    except (ValueError, OSError):
        # The document cannot be made now (an invitation since used or
        # revoked, a stored file the store lost): that letter is left out.
        logger.warning("comms.document_render_failed", extra={"kind": doc.kind})
        return None


def mailing_mailed(mailing, when, by=None, sender=None) -> None:
    """A mailing of a document was mailed (``papermail.record_mailed``):
    tell the document (``Document.after_mailed``), with the homes written
    to, and who marked it mailed (``by``: a person, or None when the
    print-and-mail service reported it; ``sender`` pressed Send then, kept by
    a document that names who mailed it, ``Document.names_sender``). A
    document that is gone, or has no such step, is left alone."""
    from comms.papermail import DOCUMENT

    spec = (mailing.shared_values or {}).get(DOCUMENT)
    if not spec:
        return
    try:
        doc = load(str(spec["kind"]), str(spec["key"]), None).pin(spec)
    except (Http404, KeyError, TypeError):
        return
    if doc.after_mailed is None:
        return
    doc.prepared_at = mailing.created_at
    lots = {int(g["lot"]) for g in (mailing.groups or []) if g.get("lot")}
    # A letter to several people, or to an owner of several homes, names one home: the
    # homes these people are written to about count too, also once that one has answered.
    people = {int(p) for g in (mailing.groups or []) for p in g.get("people") or ()}
    lots |= {lot.pk for pid, lot in (doc.people_lots or {}).items() if pid in people and lot}
    doc.after_mailed(lots, when, by or (sender if doc.names_sender else None))


def matter_of(spec: dict):
    """The own-matter object of a mailing's document (or None)."""
    try:
        return load(str(spec["kind"]), str(spec["key"]), None).matter
    except (Http404, KeyError, TypeError):
        return None


# Kinds that can no longer be sent once the home sold or the record moved on,
# while the record itself is still there to judge.
RECORDS = {
    "collection_notice": "ledger.CollectionCase",
    "payment_plan": "ledger.PaymentPlan",
    "resale_certificate": "ledger.ResaleRequest",
    "email_request": "community.Person",
}


def record_of(spec: dict):
    """The own-matter object of a document already sent (or None): also one
    that may not be sent any more, such as a notice from before a sale."""
    from django.apps import apps

    found = matter_of(spec)
    model = RECORDS.get(str(spec.get("kind")))
    pk = str(spec.get("key", "")).partition("-")[0]
    if found is not None or model is None or not pk.isdigit():
        return found
    with system_access("document sent: whose matter it is"):
        return apps.get_model(model).objects.filter(pk=int(pk)).first()
