"""Paper ARC forms through the association inbox (0.71.0 part D; owner
2026-12-04, docs/claude/roadmap.md).

* **The reference.** The printed alteration request form carries a short
  reference in large type and as a QR code: ``ARC-<request>-<code>``. A blank
  paper application printed for a home that has no request yet carries
  ``ARC-A<n>-<code>``. The code is 8 random characters (no 0/O, 1/I/L), so a
  reference cannot be guessed onto someone else's request: a reference whose
  code does not match is ignored, and the email stays in the Inbox for a
  person. One reference per request; a reprint carries the same one.
* **Matching** (``from_inbox``, called by the Inbox reader for every new
  email that did not land on a thread): the reference in the subject, the
  text, or a readable QR code in a released attachment (``arc.paper_qr``).
  Exactly one valid reference and at least one file that passed the upload
  checks and the safety scan: a request's form is filed on that request as
  "Paper form received, check it" (the email leaves the Inbox); a blank
  application is marked on the email for "Make it a new item". Anything else
  (no reference, a wrong code, two different references, no clean file, a
  closed request) is normal Inbox triage. Every problem is caught per email
  and per attachment: the Inbox never stops.
* **Nothing counts from an unread scan.** An ARC reviewer or board member
  (``arc.paper_confirm``; never the manager, never the requesting owner or
  anyone recused, never the person who emailed the scan) confirms what the
  form shows: which neighbors signed, the name and date as written, an
  objection or comments written on it. Each becomes the neutral "Acknowledged
  on paper" record (owner 2026-12-02, BUG-001: a paper form never records
  "no objection"; an objection written on it is flagged for the committee,
  and the neighbor objects in the portal or to the board). Records are
  append-only and audited; the scan is kept on the request as the evidence.
* **Dates** come from the portal's clock and from what the reviewer reads on
  the form, never from the email's Date header.

The owner sees only the status: "Paper form received, being checked".
"""

from __future__ import annotations

import datetime
import hmac
import re
import secrets
from dataclasses import dataclass

from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.utils import timezone

from arc.models import (
    ArcPaperCheck,
    ArcPaperReference,
    ArcPaperScan,
    ArcRequest,
    ArcState,
    PaperFormKind,
    PaperScanState,
    SignoffChannel,
    SignoffRequest,
    SignoffState,
)
from audit.services import record_event
from core import policy
from core.policy import SYSTEM, can
from core.scoping import system_access
from core.text import single_line

CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
CODE_LENGTH = 8
MAX_CANDIDATES = 10  # references read from one email
MAX_SCAN_TEXT = 20000  # characters of the email's text searched
MAX_FILES = 5  # released files listed on one scan
MAX_NAME = 200
MAX_COMMENT = 1000
MAX_NOTE = 500
MAX_ROWS = 40  # neighbors confirmed from one form
# Requests a paper form is no longer filed on (the email goes to the Inbox).
CLOSED = {ArcState.WITHDRAWN, ArcState.COMPLETED}

# "ARC-12-K7M2QXRT", "ARC 12 K7M2QXRT", "arc-a3-k7m2qxrt": the number, then
# the code. A word after "ARC-12" that is not all code characters is not a
# reference at all (no false "wrong code").
_REF_RE = re.compile(
    r"(?<![A-Z0-9])ARC[ \-_]?(A?)[ \-_]?(\d{1,9})[ \-_]{1,2}([A-Z0-9]{8})(?![A-Z0-9])"
)


class PaperError(ValueError):
    pass


# --- References -------------------------------------------------------------------------


def new_code() -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))


def reference_for_request(req: ArcRequest, actor=None) -> ArcPaperReference:
    """The request's reference (made the first time its form is printed)."""
    with system_access("arc paper reference"):
        found = ArcPaperReference.objects.filter(
            kind=PaperFormKind.REQUEST, arc_request=req
        ).first()
        if found is not None:
            return found
        try:
            with transaction.atomic():
                return ArcPaperReference.objects.create(
                    kind=PaperFormKind.REQUEST,
                    arc_request=req,
                    lot_id=req.lot_id,
                    code=new_code(),
                    created_by=None if actor in (None, SYSTEM) else actor,
                )
        except IntegrityError:  # printed twice at the same moment
            return ArcPaperReference.objects.get(kind=PaperFormKind.REQUEST, arc_request=req)


def issue_application_reference(lot, person, actor, *, request=None) -> ArcPaperReference:
    """A new reference for a blank paper application printed for ``lot``
    (and, when chosen, one of its owners). Staff only (``arc.intake``)."""
    policy.require(actor, "arc.intake")
    if person is not None:
        # Naming an owner reads the register: the board and the manager only
        # (owner 2026-12-08); an ARC reviewer's form is truly blank.
        policy.require(actor, "lot.view_all")
        from arc.services import roles_for_person

        if lot.pk not in roles_for_person(person).owned_lot_ids:
            raise PaperError("That person is not an owner of this home.")
    with system_access("arc paper application reference"):
        ref = ArcPaperReference.objects.create(
            kind=PaperFormKind.APPLICATION,
            lot=lot,
            person=person,
            code=new_code(),
            created_by=actor,
        )
    record_event(
        "arc.paper_application_printed",
        actor=actor,
        request=request,
        target=lot,
        metadata={"reference_id": ref.pk, "person_named": person is not None},
    )
    return ref


@dataclass(frozen=True)
class Candidate:
    application: bool
    number: int
    code: str
    where: str  # subject | text | qr


def candidates_in(text: str, where: str) -> list[Candidate]:
    """References written in ``text`` (bounded; outside input)."""
    found = []
    for m in _REF_RE.finditer((text or "")[:MAX_SCAN_TEXT].upper()):
        code = m.group(3)
        if any(ch not in CODE_ALPHABET for ch in code):
            continue  # a word, not a code
        found.append(Candidate(m.group(1) == "A", int(m.group(2)), code, where))
        if len(found) >= MAX_CANDIDATES:
            break
    return found


def resolve(candidate: Candidate) -> ArcPaperReference | None:
    """The reference a candidate names, only when its code matches exactly
    (compared in constant time)."""
    with system_access("arc paper reference lookup"):
        if candidate.application:
            ref = ArcPaperReference.objects.filter(
                kind=PaperFormKind.APPLICATION, pk=candidate.number
            ).first()
        else:
            ref = ArcPaperReference.objects.filter(
                kind=PaperFormKind.REQUEST, arc_request_id=candidate.number
            ).first()
    if ref is None or not hmac.compare_digest(ref.code, candidate.code):
        return None
    return ref


# --- Matching an inbound email -------------------------------------------------------------


def _qr_candidates(files) -> list[Candidate]:
    from arc import paper_qr

    found: list[Candidate] = []
    for att in files[:MAX_FILES]:
        try:
            if att.size > paper_qr.MAX_BYTES:
                continue
            with att.file.open("rb") as handle:
                data = handle.read(paper_qr.MAX_BYTES + 1)
            for text in paper_qr.qr_texts(data, att.content_type):
                found += candidates_in(text, "qr")
        except Exception as exc:  # one unreadable file: try the next
            import logging

            logging.getLogger(__name__).info(
                "arc.paper_file_unreadable", extra={"exc_type": type(exc).__name__}
            )
        if found:
            break
    return found[:MAX_CANDIDATES]


def _audit_unmatched(email, reason: str, count: int) -> None:
    record_event(
        "arc.paper_unmatched",
        actor=None,
        metadata={"email_id": email.pk, "reason": reason, "references": count},
    )


def from_inbox(email) -> ArcPaperScan | None:
    """Match one new Inbox email to a paper ARC form (module docstring).
    Returns the scan filed, or None (the email stays in the Inbox)."""
    from comms import inbox

    found = candidates_in(email.subject, "subject") + candidates_in(email.text, "text")
    files = inbox.released_files(email)
    if not found and files:
        found = _qr_candidates(files)
    if not found:
        return None
    refs = {}
    for cand in found[:MAX_CANDIDATES]:
        ref = resolve(cand)
        if ref is not None:
            refs.setdefault(ref.pk, (ref, cand.where))
    if not refs:
        _audit_unmatched(email, "wrong_code", len(found))
        return None
    if len(refs) > 1:
        _audit_unmatched(email, "ambiguous", len(refs))
        return None
    ref, where = next(iter(refs.values()))
    if not files:
        # Quarantined, not an allowed type, or not scanned clean: never filed.
        _audit_unmatched(email, "no_clean_file", 1)
        return None
    if inbox.lost_photo(email):
        # A page nobody can see may hold a signature: a person looks, as for a ballot.
        _audit_unmatched(email, "unread_file", 1)
        return None
    req = None
    if ref.kind == PaperFormKind.REQUEST:
        with system_access("arc paper request"):
            req = ArcRequest.objects.unscoped("paper form match").get(pk=ref.arc_request_id)
        if req.state in CLOSED:
            _audit_unmatched(email, "closed", 1)
            return None
    try:
        with transaction.atomic(), system_access("arc paper scan"):
            scan = ArcPaperScan.objects.create(
                reference=ref,
                arc_request=req,
                lot_id=ref.lot_id,
                email=email,
                attachment_ids=[a.pk for a in files[:MAX_FILES]],
                found_in=where,
            )
            if req is not None:
                inbox.file_on_arc_request(email, req.pk)
    except IntegrityError:  # the same email matched twice
        return None
    record_event(
        "arc.paper_received",
        actor=None,
        target=req if req is not None else None,
        metadata={
            "scan_id": scan.pk,
            "email_id": email.pk,
            "kind": ref.kind,
            "found_in": where,
            "files": len(scan.attachment_ids),
        },
    )
    return scan


# --- Reading the state ---------------------------------------------------------------------


def scans_for(req: ArcRequest) -> list[ArcPaperScan]:
    with system_access("arc paper scans"):
        rows = list(
            ArcPaperScan.objects.filter(arc_request=req).select_related("email").order_by("pk")
        )
        checks = {c.scan_id: c for c in ArcPaperCheck.objects.filter(scan__in=rows)}
    for row in rows:
        row.check_record = checks.get(row.pk)
        row.state = row.check_record.outcome if row.check_record else PaperScanState.RECEIVED
    return rows


def waiting(scan: ArcPaperScan) -> bool:
    """The scan has not been checked yet (confirmed, kept or returned)."""
    with system_access("arc paper waiting scan"):
        return not ArcPaperCheck.objects.filter(scan=scan).exists()


def waiting_count(req: ArcRequest) -> int:
    """Paper forms received on the request that nobody has checked yet."""
    with system_access("arc paper waiting"):
        return (
            ArcPaperScan.objects.filter(arc_request=req)
            .exclude(pk__in=ArcPaperCheck.objects.values("scan_id"))
            .count()
        )


def waiting_requests() -> list[int]:
    """Request ids with a paper form waiting to be checked (My items)."""
    with system_access("arc paper waiting requests"):
        return list(
            ArcPaperScan.objects.filter(arc_request__isnull=False)
            .exclude(pk__in=ArcPaperCheck.objects.values("scan_id"))
            .values_list("arc_request_id", flat=True)
            .distinct()
        )


def application_for_email(email) -> ArcPaperScan | None:
    """The blank paper application this Inbox email was matched to, if any."""
    with system_access("arc paper application"):
        return (
            ArcPaperScan.objects.filter(email=email, reference__kind=PaperFormKind.APPLICATION)
            .select_related("reference", "reference__person", "lot")
            .first()
        )


def email_files(scan: ArcPaperScan) -> list:
    """The scan's files that are still released (clean, not quarantined)."""
    from comms import inbox

    ids = set(scan.attachment_ids or [])
    return [a for a in inbox.released_files(scan.email) if a.pk in ids]


# --- Who may check -------------------------------------------------------------------------


def _actor_person(actor):
    from community.models import Person

    person_id = policy.roles_for(actor).person_id
    if not person_id:
        return None
    with system_access("arc paper checker"):
        return Person.objects.filter(pk=person_id).first()


def sent_it(actor, scan: ArcPaperScan) -> bool:
    """Whether the email came from an address the portal knows for the actor:
    nobody makes a paper form count alone from their own email."""
    from comms import inbox

    person = _actor_person(actor)
    if person is None:
        return False
    sender = inbox.normalize_address(scan.email.sender_address)
    return bool(sender) and sender in inbox.known_addresses(person)


def may_check(user, req: ArcRequest) -> bool:
    """ARC reviewers and the board, not recused (never the requesting owner
    or an affected neighbor: core.conflicts, D65), not viewing as someone."""
    from arc.services import is_recused
    from core.preview import current_for

    if not can(user, "arc.paper_confirm") or current_for(user) is not None:
        return False
    return not is_recused(user, req)


def _require_check(actor, scan: ArcPaperScan, request=None) -> ArcRequest:
    from core import conflicts

    policy.require(actor, "arc.paper_confirm")
    req = scan.arc_request
    if req is None:
        raise PaperError("This is a blank application: make it a new item from the Inbox.")
    if not may_check(actor, req):
        conflicts.audit_refusal(actor, req, area="ARC", action="paper_confirm", request=request)
        raise PermissionDenied("recused")
    if sent_it(actor, scan):
        record_event(
            "arc.paper_check_refused",
            actor=actor,
            request=request,
            target=req,
            metadata={"scan_id": scan.pk, "reason": "own_email"},
        )
        raise PaperError(
            "You emailed this form yourself, so another ARC reviewer or board member checks it."
        )
    return req


def _copy_evidence(scan: ArcPaperScan, req: ArcRequest, actor, request) -> int | None:
    """Keep the scan on the request as a signed form (checked and scanned
    again on the way in). Returns the first copied file's id."""
    from django.core.files.base import File

    from arc.signoff_views import SIGNED_FORM
    from documents import attachments as doc_attachments
    from documents.services import DocumentError

    first = None
    for att in email_files(scan):
        try:
            with att.file.open("rb") as handle:
                upload = File(handle, name=att.original_filename)
                upload.size = att.size
                copied = doc_attachments.attach(
                    req,
                    upload,
                    actor=actor,
                    label=SIGNED_FORM,
                    allowed={"pdf", "png", "jpg", "jpeg"},
                    request=request,
                )
        except (DocumentError, OSError, ValueError) as exc:
            raise PaperError(f"The scan could not be kept on the request: {exc}") from exc
        first = first or copied.pk
    if first is None:
        raise PaperError("The scan is no longer available (it failed a later safety scan).")
    return first


def _date(value, req: ArcRequest):
    """A date the reviewer read on the form: not in the future, not before
    the request existed; blank means today."""
    if value in (None, ""):
        return None
    if isinstance(value, datetime.date):
        day = value
    else:
        try:
            day = datetime.date.fromisoformat(str(value)[:10])
        except ValueError as exc:
            raise PaperError("Enter the date signed as written on the form.") from exc
    if day > timezone.localdate():
        raise PaperError("The date signed cannot be in the future.")
    if day < timezone.localtime(req.created_at).date() - datetime.timedelta(days=366):
        raise PaperError("That date signed is long before this request was made.")
    return day


@dataclass
class Row:
    """One neighbor's signature as the reviewer read it on the form."""

    signoff_id: int
    signer_name: str
    signed_on: object = None
    objection: bool = False
    comment: str = ""


def _check_rows(req: ArcRequest, rows: list[Row]) -> list[tuple[SignoffRequest, Row]]:
    if not rows:
        raise PaperError("Check at least one neighbor whose signature is on the form.")
    if len(rows) > MAX_ROWS:
        raise PaperError("Too many neighbors at once.")
    with system_access("arc paper rows"):
        by_id = {
            s.pk: s
            for s in SignoffRequest.objects.filter(arc_request=req).exclude(
                state=SignoffState.WITHDRAWN
            )
        }
    out, seen = [], set()
    for row in rows:
        signoff = by_id.get(row.signoff_id)
        if signoff is None or row.signoff_id in seen:
            raise PaperError("Choose neighbors on this request's list.")
        seen.add(row.signoff_id)
        row.signer_name = single_line(row.signer_name or "")[:MAX_NAME]
        if not row.signer_name:
            raise PaperError(f"Type the name as signed for {signoff.label}.")
        row.comment = (row.comment or "").strip()[:MAX_COMMENT]
        row.signed_on = _date(row.signed_on, req)
        out.append((signoff, row))
    return out


def _lock_unchecked(scan: ArcPaperScan) -> None:
    from core.locks import lock

    lock(ArcPaperScan, scan.pk)
    with system_access("arc paper check lock"):
        if ArcPaperCheck.objects.filter(scan=scan).exists():
            raise PaperError("This form has already been checked.")


def old_form_words(check: ArcPaperCheck) -> list[str]:
    """What the reviewer is told of forms signed before the project changed (#773)."""
    from arc import signoffs
    from arc.models import SignoffResponse

    with system_access("arc paper check: the answers recorded"):
        answers = list(
            SignoffResponse.objects.filter(pk__in=check.responses)
            .select_related("signoff")
            .order_by("pk")
        )
    return signoffs.old_form_words(answers)


def confirm(scan: ArcPaperScan, actor, rows: list[Row], *, request=None) -> ArcPaperCheck:
    """A reviewer confirms what the form shows: each ticked neighbor's
    signature becomes "Acknowledged on paper" (with the name, date and any
    comment as written); an objection written on it is flagged. The scan is
    kept on the request as the evidence."""
    from arc import signoffs

    req = _require_check(actor, scan, request)
    if req.state not in signoffs.OPEN_FOR_SIGNOFF:
        raise PaperError(
            "The request is no longer open for acknowledgments: keep the scan with the "
            "request instead."
        )
    checked = _check_rows(req, rows)
    with transaction.atomic():
        signoffs.hold_answers(req)
        _lock_unchecked(scan)
        evidence = _copy_evidence(scan, req, actor, request)
        responses, flagged, recorded = [], [], []
        for signoff, row in checked:
            response = signoffs.respond(
                signoff,
                position=SignoffState.ACKNOWLEDGED,  # paper only acknowledges (BUG-001)
                signer_name=row.signer_name,
                comment=row.comment,
                channel=SignoffChannel.PAPER,
                actor=actor,
                signed_on=row.signed_on,
                evidence_attachment_id=evidence,
                request=request,
                hold=True,
            )
            recorded.append((signoff, response, row.objection))
            responses.append(response.pk)
            if row.objection:
                flagged.append(signoff.pk)
        with system_access("arc paper check"):
            check = ArcPaperCheck.objects.create(
                scan=scan,
                outcome=PaperScanState.CONFIRMED,
                checked_by=actor,
                responses=responses,
                objection_marked=flagged,
                evidence_attachment_id=evidence,
            )
        # Only now, so the emails know of an objection on the form.
        for n, (signoff, response, objects) in enumerate(recorded, start=1):
            signoffs.pass_on(signoff, response, objects=objects, more=n < len(recorded))
    for signoff_id in flagged:
        record_event(
            "arc.signoff_objection_marked",
            actor=actor,
            request=request,
            target=req,
            metadata={"signoff_id": signoff_id, "paper_scan_id": scan.pk},
        )
    record_event(
        "arc.paper_confirmed",
        actor=actor,
        request=request,
        target=req,
        metadata={
            "scan_id": scan.pk,
            "acknowledged": len(responses),
            "objection_marked": len(flagged),
        },
    )
    return check


def keep_only(scan: ArcPaperScan, actor, *, note: str = "", request=None) -> ArcPaperCheck:
    """The form is for this request but shows no neighbor signature to record
    (the owner's own application pages, an unsigned copy): kept on the request,
    nothing counted."""
    from arc import signoffs

    req = _require_check(actor, scan, request)
    note = single_line(note or "")[:MAX_NOTE]
    with transaction.atomic():
        signoffs.hold_answers(req)  # the request first, as in confirm
        _lock_unchecked(scan)
        evidence = _copy_evidence(scan, req, actor, request)
        with system_access("arc paper check"):
            check = ArcPaperCheck.objects.create(
                scan=scan,
                outcome=PaperScanState.FILED,
                checked_by=actor,
                note=note,
                evidence_attachment_id=evidence,
            )
    record_event(
        "arc.paper_kept",
        actor=actor,
        request=request,
        target=req,
        metadata={"scan_id": scan.pk},
    )
    return check


def return_to_inbox(scan: ArcPaperScan, actor, *, note: str, request=None) -> ArcPaperCheck:
    """Not a form for this request (or not readable): back to the Inbox for a
    person to sort; nothing is kept on the request and nothing counts."""
    from comms import inbox

    req = _require_check(actor, scan, request)
    note = single_line(note or "")[:MAX_NOTE]
    if not note:
        raise PaperError("Say why it goes back to the Inbox.")
    with transaction.atomic():
        _lock_unchecked(scan)
        with system_access("arc paper check"):
            check = ArcPaperCheck.objects.create(
                scan=scan,
                outcome=PaperScanState.RETURNED,
                checked_by=actor,
                note=note,
            )
        inbox.return_paper_form(scan.email, actor, req.pk)
    record_event(
        "arc.paper_returned",
        actor=actor,
        request=request,
        target=req,
        metadata={"scan_id": scan.pk},
    )
    return check


def objection_marked_ids(*reqs) -> dict[int, set[int]]:
    """{neighbor (sign-off id): the answers recorded from the form} for paper
    forms on these requests (or request ids) that came with an objection
    written on them (flagged for the committee; still only "acknowledged on
    paper")."""
    with system_access("arc paper objections"):
        out: dict[int, set[int]] = {}
        for ids, answers in ArcPaperCheck.objects.filter(scan__arc_request__in=reqs).values_list(
            "objection_marked", "responses"
        ):
            for signoff_id in ids or []:
                out.setdefault(int(signoff_id), set()).update(int(a) for a in answers or [])
        return out


# --- The printed form's reference block ----------------------------------------------------


def online_line() -> str:
    from django.conf import settings
    from django.urls import reverse

    return settings.PORTAL_BASE_URL + reverse("signoffs_mine")


def form_paper_block(
    ref: ArcPaperReference, *, application: bool = False, attachments: bool = False
) -> dict:
    """What the printed form says about sending it back: the reference (large
    type and QR), the inbox address, and answering online instead.
    ``attachments``: plans and photos are printed after the form, and need not
    come back (a reader looks at a scan's first pages only)."""
    from comms import inbox
    from core.qr import matrix

    address = inbox.paper_forms_address()
    text = ref.text
    if address and attachments:
        steps = (
            "Sign, then scan or photograph the form's own pages (not the attachments) and "
            f"email them to {address} with {text} in the subject."
        )
    elif address:
        steps = (
            f"Sign, then scan or photograph every page and email it to {address} "
            f"with {text} in the subject."
        )
    elif attachments:
        steps = (
            "Sign, then return the form's own pages (not the attachments) to the association "
            "as described above."
        )
    else:
        steps = "Sign, then return every page to the association as described above."
    if application:
        online = (
            "Prefer the portal? Sign in and apply under Architectural requests instead; "
            "no login yet? The board can send you an invitation."
        )
    else:
        online = (
            f"Neighbors may answer online instead: sign in at {online_line()} "
            "(no login yet? use the activation code in your invitation letter, or ask the board)."
        )
    return {
        "reference": text,
        "qr": matrix(text),
        "address": address,
        "steps": steps,
        "online": online,
    }
