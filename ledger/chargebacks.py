"""Charge-backs (0.54.0): charge an association cost to one home's account.

A damage repair, a returned-check fee, a legal cost... A board member
proposes, with the governing rule that allows it (a Declaration section, a
bylaw or a board policy or resolution: the citation is required and kept, as
every rule from the governing documents is data with a citation), a
description, the amount, optionally the invoice it recovers and a
supporting document (checked, scanned, private). A **different** board
member approves (two people at every security level; in initial setup mode
one board member with a fresh second factor completes it alone, recorded as
approved alone, D112). Never on a board member's own home: the proposer and
the approver are both refused there (``core.conflicts``: the lot, the
ownership account, and the proposer for the approval); another board member
handles it. The manager prepares nothing here: it is a board decision.

On approval an other charge posts to the account (``ledger.services.
post_charge``, the journal's ``other_charge`` account, 4910 Other owner
charges by default) with the citation in its description, so it reads the
same on My account, the statement and its PDF; the owners are emailed a
notice with the citation and how to dispute it (a Billing question in
Requests). Its date is the one proposed, or today when that month has
closed meanwhile (the D70 open-date rule). A refused or withdrawn proposal
is kept with its reason. The correction of an approved charge-back is a
reversal of its entry by a board member (``reverse``; never the manager).
"""

from __future__ import annotations

import datetime

from django.conf import settings
from django.db import transaction
from django.urls import reverse as url
from django.utils import timezone

from audit.services import record_event
from core import conflicts
from core.locks import lock
from core.money import format_cents
from core.policy import can, require
from core.scoping import system_access
from core.site_name import short_name
from ledger.models import EntryKind
from ledger.models_adjustments import ChargeBack, ChargeBackDecision, CitationKind, Outcome

ACTION = "chargeback.approve"
FILE_LABEL = "Charge-back"

RULE = "ledger.chargeback"  # its approval rule (D181, core.approval_rules)


class ChargeBackError(ValueError):
    """A refusal with a message safe to show."""


def _refuse_own(actor, obj, action, request):
    conflicts.refuse(
        actor, obj, area="ledger", action=action, request=request, error=ChargeBackError
    )


def _home(cb) -> list:
    """The home and the ownership account a charge-back posts to: what makes it
    somebody's own matter, leaving out who proposed it."""
    from community.models import Account
    from ledger import accounts

    with system_access("own matter: charge-back account"):
        account = Account.objects.filter(
            pk=cb.account_id or accounts.account_on(cb.lot_id, cb.charge_on)
        ).first()
    return [cb.lot, account] if account else [cb.lot]


def own_home(user, cb) -> bool:
    return any(conflicts.own_matter(user, x) for x in _home(cb))


def _has_decision(cb) -> bool:
    try:
        cb.decision  # noqa: B018
    except ChargeBackDecision.DoesNotExist:
        return False
    return True


def small(cb: ChargeBack) -> bool:
    """Small enough for one board member (D-ONE-APPROVER)."""
    from operations import one_approver

    return one_approver.chargeback(cb.amount_cents, cb.lot_id)


def status(cb: ChargeBack) -> str:
    return cb.decision.outcome if _has_decision(cb) else "waiting"


ENTRY_MAX = 200  # LedgerEntry.description
DESCRIPTION_ROOM = 20  # what a long rule must leave for the cost


def _room(citation_text: str) -> int:
    """How much of the cost's description fits beside the rule."""
    return ENTRY_MAX - len(f"Charge-back:  ({citation_text})")


def entry_text(cb: ChargeBack) -> str:
    """The ledger entry's description: what owners read on My account and
    the statement. A long one is shortened in the cost, never in the rule."""
    room = _room(cb.citation_text)
    text = cb.description
    if room < 1:
        return f"Charge-back ({cb.citation_text})"[:ENTRY_MAX]
    if len(text) > room:
        text = text[: room - 1].rstrip() + "…"
    return f"Charge-back: {text} ({cb.citation_text})"


# The same charge-back again within this time is the same press, sent twice.
REPEATED = datetime.timedelta(minutes=5)

# --- Proposing ----------------------------------------------------------------------------------


def _still_stands(cb: ChargeBack) -> bool:
    """Waiting for the board, or on an account now: one refused, withdrawn or
    reversed since is not the same press again."""
    from ledger.services import live_copy

    state = status(cb)
    if state != "waiting" and state != Outcome.APPROVED:
        return False
    if state == "waiting":
        return True
    with system_access("charge-back entry"):
        return live_copy(cb.decision.entry) is not None


def _attach_missing(cb: ChargeBack, document, actor, request) -> None:
    """The supporting document, unless this charge-back has one already."""
    from documents.attachments import attach, attachments_for
    from documents.services import DocumentError

    if attachments_for(cb).filter(label=FILE_LABEL).exists():
        return
    try:
        attach(cb, document, actor=actor, label=FILE_LABEL, request=request)
    except DocumentError as exc:
        raise ChargeBackError(str(exc)) from exc


def propose(
    *,
    lot,
    amount_cents: int,
    description: str,
    citation_kind: str,
    citation: str,
    charge_on: datetime.date | None = None,
    invoice=None,
    document=None,
    form_key: str = "",
    actor,
    request=None,
) -> ChargeBack:
    from core import approval_rules
    from ledger import accounts
    from ledger.books import periods

    require(actor, "chargeback.propose")
    _refuse_own(actor, lot, "chargeback_propose", request)
    description = " ".join((description or "").split())[:160]
    citation = " ".join((citation or "").split())[:160]
    if not amount_cents or amount_cents <= 0:
        raise ChargeBackError("Give the amount to charge (more than zero).")
    if len(description) < 3:
        raise ChargeBackError("Describe the cost being charged back.")
    if citation_kind not in CitationKind.values:
        raise ChargeBackError("Choose what the rule is: Declaration, bylaws or board policy.")
    if len(citation) < 2:
        raise ChargeBackError(
            "Give the rule that allows the charge: the section, bylaw or policy and its number."
        )
    words = ChargeBack(citation_kind=citation_kind, citation=citation).citation_text
    if _room(words) < DESCRIPTION_ROOM:
        raise ChargeBackError(
            "Shorten the rule: give its section, bylaw or policy number, so the whole "
            "reference fits on the owner's statement."
        )
    form_key = "".join(c for c in form_key or "" if c.isalnum())[:32]
    charge_on = charge_on or timezone.localdate()
    if charge_on > timezone.localdate():
        raise ChargeBackError("A charge-back cannot be dated in the future.")
    periods.refuse_closed(charge_on, error=ChargeBackError, what="The charge date")
    with system_access("charge-back: the home's account"):
        account_id = accounts.account_on(lot.pk, charge_on)
    if account_id is None:
        raise ChargeBackError("This home has no ownership account for that date.")
    from community.models import Account

    with system_access("own matter: charge-back account"):
        account = Account.objects.get(pk=account_id)
    _refuse_own(actor, account, "chargeback_propose", request)
    alone = can(actor, ACTION) and approval_rules.alone(
        RULE,
        actor,
        request,
        within_limit=small(ChargeBack(lot_id=lot.pk, amount_cents=int(amount_cents))),
    )
    with transaction.atomic():
        # A repeated press (the answer was lost) shows the first one (#399).
        lock(ChargeBack, f"propose:{lot.pk}:{actor.pk}")
        same = (
            ChargeBack.objects.unscoped("charge-back sent twice")
            .filter(
                lot=lot,
                account_id=account_id,
                amount_cents=int(amount_cents),
                description=description,
                citation_kind=citation_kind,
                citation=citation,
                charge_on=charge_on,
                invoice=invoice,
                proposed_by=actor,
                form_key=form_key,
                proposed_at__gte=timezone.now() - REPEATED,
            )
            .order_by("pk")
            .last()
        )
        if same is not None and _still_stands(same):
            lock(ChargeBack, same.pk)  # not while the board decides it
            if document and not ChargeBackDecision.objects.filter(chargeback=same).exists():
                _attach_missing(same, document, actor, request)
            return same
        cb = ChargeBack.objects.create(
            lot=lot,
            account_id=account_id,
            amount_cents=int(amount_cents),
            description=description,
            citation_kind=citation_kind,
            citation=citation,
            charge_on=charge_on,
            invoice=invoice,
            proposed_by=actor,
            form_key=form_key,
        )
        if document:
            _attach_missing(cb, document, actor, request)
        record_event(
            "chargeback.proposed",
            actor=actor,
            request=request,
            target=cb,
            metadata={
                "chargeback_id": cb.pk,
                "lot_id": lot.pk,
                "amount_cents": cb.amount_cents,
                **({"invoice_id": invoice.pk} if invoice is not None else {}),
            },
        )
        if alone:
            _approve(cb, "", actor, request, alone=alone)
    return cb


# --- Deciding -----------------------------------------------------------------------------------


def _audit_decision(cb, outcome, how, actor, request, entry_id=None):
    record_event(
        "chargeback.decided",
        actor=actor,
        request=request,
        target=cb,
        metadata={
            "chargeback_id": cb.pk,
            "lot_id": cb.lot_id,
            "outcome": outcome,
            "how": how,
            **({"entry_id": entry_id} if entry_id else {}),
        },
    )


def _refuse_decided(cb) -> None:
    if ChargeBackDecision.objects.filter(chargeback_id=cb.pk).exists():
        raise ChargeBackError("This charge-back is already decided.")


def _approve(cb, note, actor, request, *, alone="") -> ChargeBackDecision:
    from core import approval_rules
    from ledger import services as ledger_services
    from ledger.books import periods

    with transaction.atomic():
        # Append-only: an advisory lock, never a row lock (core.locks).
        lock(ChargeBack, cb.pk)
        _refuse_decided(cb)
        if alone == approval_rules.BASIS_STANDING:
            from operations import one_approver

            one_approver.still_within(
                one_approver.ONE_CHARGEBACK, lambda: small(cb), ChargeBackError
            )
        try:
            entry = ledger_services.post_charge(
                lot=cb.lot,
                kind=EntryKind.OTHER_CHARGE,
                amount_cents=cb.amount_cents,
                description=entry_text(cb),
                posted_on=periods.open_date(cb.charge_on),
                account_id=cb.account_id,
                actor=actor,
                request=request,
                chargeback=cb,
            )
        except ledger_services.LedgerError as exc:
            raise ChargeBackError(str(exc)) from exc
        decision = ChargeBackDecision.objects.create(
            chargeback=cb,
            outcome=Outcome.APPROVED,
            note=(note or "").strip()[:500],
            alone=bool(alone),
            entry=entry,
            decided_by=actor,
        )
        if alone:
            approval_rules.record_alone(RULE, actor, request, ACTION, cb, basis=alone)
        _audit_decision(
            cb, Outcome.APPROVED, "alone" if alone else "second", actor, request, entry.pk
        )
        _email_owners(cb, entry, actor=actor, request=request)
    return decision


def approve(cb: ChargeBack, *, note: str = "", actor, request=None) -> ChargeBackDecision:
    """A board member other than the proposer, never on their own home."""
    require(actor, ACTION)
    from core import approval_rules

    _refuse_decided(cb)  # before any check that couldn't help (#556)
    alone = ""
    if cb.proposed_by_id == getattr(actor, "pk", None):
        # As when it was entered: its approval rule may let one person finish it.
        alone = approval_rules.finish_alone(
            RULE,
            actor,
            request,
            words="A different board member must approve a charge-back you proposed.",
            error=ChargeBackError,
            started_at=cb.proposed_at,
            within_limit=small(cb),
        )
    # Whoever proposed it was checked above; their own home never.
    for matter in _home(cb) if alone else [cb]:
        _refuse_own(actor, matter, "chargeback_approve", request)
    # The row's fresh check, when the board switched it on (CodeRabbit sweep).
    approval_rules.require_fresh(RULE, request, error=ChargeBackError)
    return _approve(cb, note, actor, request, alone=alone)


def refuse(cb: ChargeBack, *, note: str, actor, request=None) -> ChargeBackDecision:
    """A board member refuses with a reason; the proposer withdraws it."""
    note = (note or "").strip()[:500]
    if cb.proposed_by_id == getattr(actor, "pk", None):
        require(actor, "chargeback.propose")
        outcome = Outcome.WITHDRAWN
    else:
        require(actor, ACTION)
        if len(note) < 3:
            raise ChargeBackError("Say why the charge-back is refused.")
        _refuse_decided(cb)  # before any check that couldn't help (#556)
        _refuse_own(actor, cb, "chargeback_refuse", request)
        outcome = Outcome.REFUSED
    with transaction.atomic():
        lock(ChargeBack, cb.pk)
        _refuse_decided(cb)
        decision = ChargeBackDecision.objects.create(
            chargeback=cb, outcome=outcome, note=note, decided_by=actor
        )
        _audit_decision(cb, outcome, "", actor, request)
    return decision


def reverse(cb: ChargeBack, *, reason: str, actor, request=None):
    """Take an approved charge-back off the account: a reversal of its entry
    (a board member, never on their own home; ``ledger.services``)."""
    from ledger import services as ledger_services

    require(actor, ACTION)
    if status(cb) != Outcome.APPROVED:
        raise ChargeBackError("Only a charge-back on the account can be reversed.")
    with system_access("charge-back entry"):
        entry = cb.decision.entry
    # The copy still on an account, after a sale recorded with an earlier date.
    entry = ledger_services.live_copy(entry) or entry
    try:
        return ledger_services.reverse_entry(entry, reason=reason, actor=actor, request=request)
    except ledger_services.LedgerError as exc:
        raise ChargeBackError(str(exc)) from exc


def is_chargeback_entry(entry) -> bool:
    """Also for the copy moved to another account after a sale."""
    from ledger.services import first_of

    return ChargeBackDecision.objects.filter(entry_id=first_of(entry).pk).exists()


# --- The owner's notice -------------------------------------------------------------------------


def recipients(cb: ChargeBack) -> list[str]:
    """The owners on the account's deed today and its household members,
    with their consented notice addresses. On a former owner's (closed)
    account nobody is on the deed today: the people who were on that
    account are told (every ownership of it; 0.54.0 BUG-006)."""
    from community.models import AccountContact, ContactKind, Ownership, Person
    from community.services import notice_emails

    with system_access("charge-back notice recipients"):
        on_account = Ownership.objects.filter(lot_id=cb.lot_id, account_id=cb.account_id)
        people = set(on_account.active().values_list("person_id", flat=True))
        if not people:
            people = set(on_account.values_list("person_id", flat=True))
        people |= set(
            AccountContact.objects.active()
            .filter(account_id=cb.account_id, kind=ContactKind.AUTHORIZED)
            .values_list("person_id", flat=True)
        )
        out: set[str] = set()
        for person in Person.objects.filter(pk__in=people).select_related("user"):
            address = person.user.email if person.user_id else person.email
            if address:
                out.add(address)
            out |= set(notice_emails(person))
    return sorted(out)


def notice_text(cb: ChargeBack, entry) -> tuple[str, str]:
    base = settings.PORTAL_BASE_URL
    lines = [
        "Hello,",
        "",
        f"The board has added a charge to the account for {cb.lot.label}:",
        "",
        f"  {cb.description}",
        f"  Amount: {format_cents(cb.amount_cents)}",
        f"  Posted on: {entry.posted_on:%B %-d, %Y}",
        f"  Under: {cb.citation_text}",
        "",
        "It appears on your account and your next statement, and can be paid like any "
        "other charge.",
        f"Your account: {base}{url('my_account')}",
        "",
        "If you disagree with it, tell the board: open a request (Billing question) and say "
        "why. The board will answer there.",
        f"Requests: {base}{url('requests')}?mine=1&about=billing",
        "",
        f"-- \n{settings.SITE_NAME}",
    ]
    return f"[{short_name()}] A charge on your account: {cb.description}"[:160], "\n".join(lines)


def _email_owners(cb, entry, *, actor=None, request=None) -> None:
    from comms import notify

    subject, body = notice_text(cb, entry)
    to = recipients(cb)
    if to:
        notify.send_now(to, subject=subject, body=body)
        return
    _tell_board_unsent(cb, actor=actor, request=request)


def _tell_board_unsent(cb, *, actor=None, request=None) -> None:
    """Nobody on the charged account has an email address: the board is
    told, so the owners are sent the notice another way (paper mail)."""
    from comms.notify import mail_board
    from community.services import board_emails

    record_event(
        "chargeback.notice_unsent",
        actor=actor,
        request=request,
        target=cb,
        metadata={"chargeback_id": cb.pk, "lot_id": cb.lot_id},
    )
    link = settings.PORTAL_BASE_URL + url("chargeback_detail", args=[cb.pk])
    body = (
        f"The charge-back of {format_cents(cb.amount_cents)} to {cb.lot.label} was approved, "
        "but nobody on the charged account has an email address, so no notice was emailed. "
        "Send the owners the notice another way (paper mail), with the rule and how to "
        f"dispute it.\n\n{link}"
    )

    def go():
        mail_board(
            board_emails(),
            subject="A charge notice could not be emailed to the owners",
            body=body,
            urgent=True,
            area="Finance",
        )

    transaction.on_commit(go)


# --- Reading ------------------------------------------------------------------------------------


def for_lot(user, lot_id: int):
    return list(
        ChargeBack.objects.for_user(user)
        .filter(lot_id=lot_id)
        .select_related("proposed_by", "decision__decided_by", "decision__entry")
    )


def on_entries(user, entry_ids) -> list[ChargeBack]:
    """The approved charge-backs behind these (already scoped) entries, for
    the owner's My account."""
    ids = [i for i in entry_ids if i]
    if not ids:
        return []
    return list(
        ChargeBack.objects.for_user(user)
        .filter(decision__outcome=Outcome.APPROVED, decision__entry_id__in=ids)
        .select_related("decision")
        .order_by("-decision__decided_at")
    )


def pending():
    with system_access("charge-backs waiting"):
        return list(
            ChargeBack.objects.filter(decision__isnull=True)
            .select_related("lot", "proposed_by")
            .order_by("proposed_at", "id")
        )


def board_items(user) -> list:
    from core.my_items import Item as MyItem

    if not can(user, ACTION):
        return []
    out = []
    for cb in pending():
        if cb.proposed_by_id == user.pk or conflicts.own_matter(user, cb):
            continue
        link = url("chargeback_detail", args=[cb.pk])
        out.append(
            MyItem(
                "Finance overview",
                f"Approve a charge-back of {format_cents(cb.amount_cents)} to {cb.lot.label}",
                f"Under {cb.citation_text}: a second board member decides.",
                link,
                "warning",
                action_label="Review",
                action_url=link,
            )
        )
    return out
