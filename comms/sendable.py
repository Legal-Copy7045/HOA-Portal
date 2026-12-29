"""The documents that can be sent by email or mail (comms/document_send.py).

Each loader takes ``(key, user, final=False)`` and returns a ``Document``,
or None when it does not exist. With a ``user`` the object comes through
that person's scoped queryset, exactly as the page that offers the PDF
fetches it (out of scope: None, so 404); with no user it is being printed
from a prepared Paper mail mailing (Paper mail checked ``mail.print``).
Reads only: each document is made by its own app's generator.
"""

from __future__ import annotations

import datetime

from django.urls import reverse
from django.utils import timezone

from comms.document_send import CERTIFIED_RECEIPT, EMAIL, FIRST_CLASS, Document
from core.scoping import system_access


def _int(key: str) -> int | None:
    try:
        value = int(key)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _day(when) -> datetime.date:
    return timezone.localdate(when) if isinstance(when, datetime.datetime) else when


def _scoped(model, user, pk):
    """``model`` row ``pk`` through ``user``'s scoped queryset, or with
    system access when printing (no user)."""
    if pk is None:
        return None
    if user is None:
        with system_access("document send: printing a prepared mailing"):
            return model.objects.filter(pk=pk).first()
    return model.objects.for_user(user).filter(pk=pk).first()


def owners_on(lot_id: int, on: datetime.date | None = None) -> list[int]:
    """The owners on the deed of a home on ``on`` (today by default), oldest
    ownership first."""
    from community.models import Ownership

    with system_access("document send: owners"):
        return list(
            dict.fromkeys(
                Ownership.objects.active(on)
                .filter(lot_id=lot_id)
                .order_by("start_date", "pk")
                .values_list("person_id", flat=True)
            )
        )


def _lot(lot_id):
    from community.models import Lot

    with system_access("document send: home"):
        return Lot.objects.filter(pk=lot_id).first()


def _current_account(lot_id: int) -> int | None:
    from ledger.accounts import current_account_id

    with system_access("document send: current account"):
        return current_account_id(lot_id)


def _sold_since(case) -> bool:
    """A collection case opened before the home was sold: its arrears stay
    with the former owners' account (BUG-004), so its notices are never sent
    to the buyers, who are today's owners (review 0.71.0)."""
    from comms import papermail

    with system_access("document send: case account"):
        return papermail.case_account_closed(case)


# --- Violation notice (compliance) ----------------------------------------------------------


def violation_notice(key: str, user, *, final: bool = False) -> Document | None:
    from compliance import services
    from compliance.models import Violation, ViolationState

    # "12": the notice; "12-hearing" and "12-decision": those steps' letters.
    pk, _, part = (key or "").partition("-")
    part = part or "notice"
    v = _scoped(Violation, user, _int(pk))
    moment = services.letter_moment(v, part) if v is not None else None
    if moment is None:
        return None
    if user is not None and part == "notice" and v.state == ViolationState.OPEN:
        return None  # set aside at a sale: the new owner is sent a notice of their own (#746)
    from community.services import letter_owner_ids

    def went_out(channel):
        # A letter in Paper mail counts once it is mailed (``after_mailed``).
        if channel == EMAIL:
            services.notice_went_out(v.pk, actor=user)

    def mailed(_lots, when, by):
        services.notice_went_out(v.pk, _day(when), actor=by, prepared_at=doc.prepared_at)

    doc = Document(
        kind="violation_notice",
        key=str(v.pk) if part == "notice" else f"{v.pk}-{part}",
        title=services.LETTERS[part],
        filename=f"violation-{part}.pdf",
        lot=_lot(v.lot_id),
        # The owners of record when it happened (SEC-001), the same people the
        # letter names, also on the day of a sale.
        people=letter_owner_ids(v.lot, moment),
        matter=v,
        area="violation",
        permission="violation.manage",
        page_url=reverse("violation_detail", args=[v.pk]),
        source_url="violation_letter",
        render=lambda final=False: services.notice_letter(v, part, going_out=True),
        after_send=went_out if part == "notice" else None,
        after_mailed=mailed if part == "notice" else None,
    )
    return doc


# --- Collection letters (ledger) -------------------------------------------------------------

NOTICE_TITLES = {
    "statement": "Statement of account",
    "first": "First notice and statement",
    "second": "Second notice and statement",
    "final": "Final notice and statement",
}


def collection_notice(key: str, user, *, final: bool = False) -> Document | None:
    from ledger import collection_holds, letters
    from ledger.models import CollectionCase

    case_id, _, which = (key or "").partition("-")
    if which not in NOTICE_TITLES:
        return None
    case = _scoped(CollectionCase, user, _int(case_id))
    if case is None or _sold_since(case):
        return None
    if (
        user is not None
        and which != "statement"
        and collection_holds.in_force(case.lot_id) is not None
    ):
        # On hold: nobody is offered a notice to send (D-COLLECT-AUTO). One made before
        # still prints from its mailing; ``print_mail.on_hold`` refuses its sending.
        return None
    lot = _lot(case.lot_id)

    def render(final=False):
        with system_access("collection letter reprint"):
            if which == "statement":
                return letters.statement_pdf(lot, mailed=True)
            return letters.notice_pdf(lot, which)

    certified = which in ("second", "final")
    return Document(
        kind="collection_notice",
        key=f"{case.pk}-{which}",
        title=NOTICE_TITLES[which],
        filename=f"{which}-notice.pdf" if which != "statement" else "statement.pdf",
        lot=lot,
        people=owners_on(case.lot_id),
        matter=case,
        area="collection",
        permission="collections.manage",
        page_url=reverse("collection_detail", args=[case.pk]),
        source_url="collection_notice_pdf",
        render=render,
        # The second and final notices' wording says certified and regular mail.
        default_class=CERTIFIED_RECEIPT if certified else FIRST_CLASS,
    )


# --- ARC decision letter and the neighbors' sign-off form (arc) -------------------------------


def _not_recused(req):
    def check(user) -> bool:
        from arc.services import is_recused

        return not is_recused(user, req)

    return check


def arc_decision(key: str, user, *, final: bool = False) -> Document | None:
    from arc import services
    from arc.models import ArcRequest, Decision

    with system_access("document send: decision"):
        decision = Decision.objects.filter(pk=_int(key) or 0).first()
    if decision is None:
        return None
    req = _scoped(ArcRequest, user, decision.request_id)
    if req is None:
        return None
    return Document(
        kind="arc_decision",
        key=str(decision.pk),
        title="ARC decision letter",
        filename="arc-decision.pdf",
        lot=_lot(req.lot_id),
        people=[req.applicant_id] if req.applicant_id else [],
        matter=req,
        area="arc",
        permission="arc.intake",
        page_url=reverse("arc_detail", args=[req.pk]),
        source_url="arc_letter",
        # To the applicant: their own mailing address (SEC-002 allows it for them).
        render=lambda final=False: services.decision_letter(req, decision, private_address=True),
        extra_check=_not_recused(req),
        # Owner 2026-12-12: ARC reviewers mail it too (through the service only).
        mail_permission="arc.letter_mail",
    )


def _has_address(person_id: int, lot) -> bool:
    from community.models import Person
    from community.services import postal_address

    with system_access("document send: postal address"):
        person = Person.objects.filter(pk=person_id).first()
        return person is not None and bool((postal_address(person, lot)[0] or "").strip())


def arc_signoff_form(key: str, user, *, final: bool = False) -> Document | None:
    """The neighbor acknowledgment form, mailed to the neighbors still asked
    (owner 2026-12-09, 0.88.0; it went to the applicant before, so the
    neighbors were never asked). Only while the request waits for its
    neighbors; one letter to each waiting home's owners, at that home; by
    email the neighbors get their review link instead (the card's "Send by
    email"), so this kind is mail only. A home it is mailed to counts as
    asked, like a printed form, once the mailing is recorded as mailed
    (0.88.0 review, C-N1)."""
    from arc import signoffs
    from arc.models import ArcRequest, ArcState, SignoffRequest, SignoffState

    req = _scoped(ArcRequest, user, _int(key))
    if req is None:
        return None
    people, people_lots, waiting = [], {}, []
    homes: dict[int, list] = {}  # an owner of two of the homes gets one letter for both
    if req.state == ArcState.NEIGHBORS:
        with system_access("document send: waiting neighbors"):
            waiting = list(
                SignoffRequest.objects.filter(
                    arc_request=req, state=SignoffState.PENDING, lot__isnull=False
                ).select_related("lot")
            )
        for row in waiting:
            for person_id in owners_on(row.lot_id):
                homes.setdefault(person_id, []).append(row.lot)
                if person_id not in people_lots:
                    people.append(person_id)
                    people_lots[person_id] = row.lot

    def mark_asked(lot_ids, when, by=None):
        # 0.88.0 review (C-N1, decided): the homes a mailing went to count as
        # asked, and their deadline starts, when it is actually mailed, not
        # when it is queued; a held or unsent mailing starts nothing. An owner
        # of two of the homes was asked for both by their one letter (#689).
        lot_ids = set(lot_ids)
        lot_ids |= {
            lot.pk
            for person_id, first in people_lots.items()
            if first.pk in lot_ids and _has_address(person_id, first)
            for lot in homes[person_id]
        }
        with system_access("document send: neighbors asked on paper"):
            asked = SignoffRequest.objects.filter(
                arc_request=req,
                state=SignoffState.PENDING,
                sent_at__isnull=True,
                lot_id__in=list(lot_ids),
            )
            if doc.prepared_at:  # a home added since was not asked by these letters
                asked = asked.filter(created_at__lte=doc.prepared_at)
            asked.update(sent_at=when)

    doc = Document(
        kind="arc_signoff_form",
        key=str(req.pk),
        title="Neighbor acknowledgment form",
        filename="arc-acknowledgment-form.pdf",
        lot=_lot(req.lot_id),
        people=people,
        matter=req,
        area="arc",
        permission="arc.intake",
        page_url=reverse("arc_detail", args=[req.pk]),
        source_url="arc_signoff_form",
        render=lambda final=False: signoffs.signoff_form_pdf(req),
        names_recipient=False,
        email_ok=False,
        extra_check=_not_recused(req),
        people_lots=people_lots,
        after_mailed=mark_asked,
    )
    return doc


# --- Resale certificate (ledger) -------------------------------------------------------------


def resale_certificate(key: str, user, *, final: bool = False) -> Document | None:
    from ledger import services
    from ledger.models import ResaleRequest

    obj = _scoped(ResaleRequest, user, _int(key))
    if obj is None or obj.state != "issued":
        return None
    with system_access("document send: issued certificate"):
        stored = services.issued_certificate(obj)
        revisions = services.certificate_revisions(obj)
    if stored is None:
        return None
    number = revisions[-1].number if revisions else 1
    by_number = {r.number: r for r in revisions}
    if not obj.for_sale and obj.account_id != _current_account(obj.lot_id):
        # What the former owner owed, for a refinance: never sent to the buyers.
        return None

    def render(final=False):
        # The certificate as issued (stored, sealed): never made again. A
        # prepared mailing prints the certificate it was made for (``pin``).
        wanted = by_number.get(doc.audit.get("revision"))
        attachment = wanted.attachment if wanted is not None else stored
        with system_access("document send: issued certificate"), attachment.file.open("rb") as fh:
            return fh.read()

    def mailed(lots, when, by=None):
        # D-RESALE-HISTORY (owner 2026-12-13): the certificate's own history
        # shows each time it was actually mailed, which certificate (the one
        # the mailing was made for) and the day it was mailed.
        import datetime

        from audit.services import record_event

        # 0.107.0 review BUG-002: who marked it mailed (None: the service).
        record_event(
            "resale.certificate_mailed",
            actor=by,
            target=obj,
            metadata={"revision": doc.audit.get("revision", number), "homes": len(lots)},
            occurred_at=when if isinstance(when, datetime.datetime) else None,
        )

    doc = Document(
        kind="resale_certificate",
        key=str(obj.pk),
        title=obj.doc_name if number == 1 else "Corrected resale certificate",
        filename="payoff-page.pdf" if obj.payoff_only else "resale-certificate.pdf",
        lot=_lot(obj.lot_id),
        people=owners_on(obj.lot_id),
        matter=obj,
        area="resale",
        permission="resale.manage",
        page_url=reverse("resale_detail", args=[obj.pk]),
        source_url="resale_pdf",
        render=render,
        names_recipient=False,
        after_mailed=mailed,
        audit={"revision": number},
    )
    return doc


# --- Payment plan agreement, board side (ledger) ----------------------------------------------


def payment_plan(key: str, user, *, final: bool = False) -> Document | None:
    from ledger import letters
    from ledger.models_finance_gaps import PaymentPlan

    plan = _scoped(PaymentPlan, user, _int(key))
    if plan is None or plan.account_id != _current_account(plan.lot_id):
        # A plan on the former owners' account (the home sold since): never
        # sent to the buyers (review 0.71.0).
        return None

    def render(final=False):
        with system_access("payment plan letter"):
            return letters.payment_plan_pdf(plan)

    return Document(
        kind="payment_plan",
        key=str(plan.pk),
        title="Payment plan agreement",
        filename="payment-plan.pdf",
        lot=_lot(plan.lot_id),
        people=owners_on(plan.lot_id),
        matter=plan,
        area="payment_plan",
        permission="payment_plan.prepare",
        page_url=reverse("payment_plan_detail", args=[plan.pk]),
        source_url="payment_plan_detail",
        render=render,
    )


# --- Printed invitation letter (accounts) -----------------------------------------------------


def invitation(key: str, user, *, final: bool = False) -> Document | None:
    """A printed invitation (``key`` the Invitation's id). Made only when
    printed: ``final`` gives it a new one-time code (only its hash is kept;
    printing again replaces the earlier code, as Print letters always did);
    a preview shows a sample code. Mail only, First-Class: nothing needs to
    come back, the owner signs up with the code or the QR link."""
    if user is not None:
        return None  # prepared by the rollout page only (accounts/rollout.py)
    from accounts import rollout
    from accounts.models import Invitation

    with system_access("document send: invitation"):
        inv = (
            Invitation.objects.filter(pk=_int(key) or 0)
            .select_related("person", "letter_lot")
            .first()
        )
    if inv is None or inv.person_id is None:
        return None
    person = inv.person
    # The home the letter is for (one letter per home), so the postal address
    # matches the PDF for an owner of two homes (catch-up #298).
    homes = [inv.letter_lot] if inv.letter_lot_id else rollout.homes_of(person)
    return Document(
        kind="invitation",
        key=str(inv.pk),
        title="Invitation to the owner portal",
        filename="invitation.pdf",
        lot=homes[0] if homes else None,
        people=[person.pk],
        matter=person,
        area="invitation",
        permission="invite.send",
        page_url=reverse("rollout"),
        source_url="rollout_letters",
        render=lambda final=False: rollout.invitation_letter_pdf(inv, final=final),
        after_mailed=lambda _lots, when, by: rollout.letter_went_out(inv, when, by),
        names_sender=True,
        email_ok=False,
        classes=(FIRST_CLASS,),
    )


# --- Letter asking an owner without email for one (accounts) ----------------------------------


def email_request(key: str, user, *, final: bool = False) -> Document | None:
    """The letter asking an owner with no email on record for one (``key`` the
    Person's id; owner 2026-12-12: every generated letter can go through the
    print-and-mail service). Prepared by the invitations page's Send by paper mail
    only (accounts.services.mail_email_requests), for current owners still
    without an email or a login; mail only, First-Class."""
    if user is not None:
        return None
    from accounts import services as accounts

    row = accounts.email_request_row(_int(key))
    if row is None:
        return None
    person, lot = row["person"], row["lot"]
    return Document(
        kind="email_request",
        key=str(person.pk),
        title="Letter asking for an email address",
        filename="portal-letter.pdf",
        lot=lot,
        people=[person.pk],
        matter=person,
        area="invitation",
        permission="invite.send",
        page_url=reverse("rollout"),
        source_url="invitations",
        render=lambda final=False: accounts.email_request_letters_pdf([row]),
        email_ok=False,
        classes=(FIRST_CLASS,),
    )


KINDS = {
    "violation_notice": violation_notice,
    "collection_notice": collection_notice,
    "arc_decision": arc_decision,
    "arc_signoff_form": arc_signoff_form,
    "resale_certificate": resale_certificate,
    "payment_plan": payment_plan,
    "invitation": invitation,
    "email_request": email_request,
}
