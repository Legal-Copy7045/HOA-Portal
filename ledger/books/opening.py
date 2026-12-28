"""Opening balances of the association's bank accounts, with evidence and a
lock (D123; owner, 2026-11-29: "once a bank feed is created, or a bank
statement uploaded, this should be locked").

* Every association bank account in the books (operating and reserve) has
  an opening balance on the books' start date (Accounting setup's opening
  date; an account opened later has 0 then, and its first deposit is a
  transfer line). It is recorded with the statement that shows it (an
  uploaded file, checked and scanned) as an append-only ``OpeningBalance``;
  the newest is in force and ``BankAccountSetup.opening_balance_cents``
  carries it for the books.
* It locks once the account has any bank line (from SimpleFIN or a
  statement file; its FIRST opening balance may still be recorded after
  lines are in, D-START-AFTER-LINES) or any month of the books is closed: the figure every
  reconciliation starts from no longer moves.
* After the lock a difference is corrected only by a journal entry in an
  open month between the bank account and the fund balance at the start
  (``OpeningCorrection``), with a reason; it counts once a different board
  member agrees, and is undone by a reversing correction. Nothing is edited.

The books' start date itself locks the same way (``accounting.save_setup``).
"""

from __future__ import annotations

import datetime

from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from core.locks import lock
from core.policy import SYSTEM, require
from ledger.books import funds, periods
from ledger.books.funds import BooksError
from ledger.books.models import (
    BankAccountSetup,
    OpeningBalance,
    OpeningCorrection,
    OpeningCorrectionAgreement,
)

EVIDENCE_TYPES = {"pdf", "png", "jpg", "jpeg", "csv", "xlsx"}
EVIDENCE_LABEL = "Opening balance evidence"
REASON_MIN = 10

OPENING_RULE = "books.opening_correction"  # its approval rule (D181)


def _user(actor):
    return None if actor is SYSTEM else actor


def lock_reason(connection) -> str:
    """Why the account's opening balance can no longer change ("" if it can)."""
    from ledger.models import BankTransaction

    start = funds.books_start()
    if BankTransaction.objects.filter(connection=connection).exists() and (
        start is not None and _has_opening(connection)
    ):
        return (
            "The account has bank lines (from the feed or an imported statement), so its "
            "opening balance is locked."
        )
    if start is not None and periods.any_closed_after(start):
        return "A month of the books is closed, so opening balances are locked."
    return ""


def _has_opening(connection) -> bool:
    """The account has an opening balance on record. Until its first one it is
    not locked by its bank lines (D-START-AFTER-LINES): a feed or a statement
    loaded before the opening balance was typed must not shut the account out.
    Lines on or before the start stay outside the books; a closed month still
    locks."""
    if OpeningBalance.objects.filter(connection=connection).exists():
        return True
    setup = BankAccountSetup.objects.filter(connection=connection).first()
    return setup is not None and setup.opening_balance_cents is not None


def books_start_lock_reason() -> str:
    """Why the books' start date (and Accounting setup's opening balance) can
    no longer change."""
    from ledger.models import BankTransaction

    # The lock protects a start that exists (D-START-AFTER-LINES): a bank feed
    # or a statement loaded before the books' start was set must not shut the
    # books out for good. Lines on or before the start stay outside the books.
    if funds.books_start() is None:
        return ""
    if BankTransaction.objects.exists():
        return "Bank lines are in the books (feed or statements), so the start is locked."
    start = funds.books_start()
    if start is not None and periods.any_closed_after(start):
        return "A month of the books is closed, so the start is locked."
    return ""


def in_force(connection) -> OpeningBalance | None:
    return OpeningBalance.objects.filter(connection=connection).first()


def history(connection) -> list[OpeningBalance]:
    return list(OpeningBalance.objects.filter(connection=connection))


def evidence_of(opening: OpeningBalance):
    from documents.attachments import attachments_for

    return attachments_for(opening).filter(label=EVIDENCE_LABEL).first()


def record(
    connection,
    *,
    as_of: datetime.date | None,
    balance_cents: int,
    evidence=None,
    note: str = "",
    actor,
    request=None,
    evidence_required: bool = True,
) -> OpeningBalance:
    """Record an account's opening balance on the books' start date with
    the statement that shows it. Sets the books' start date when none is
    set yet. Refused once the account is locked."""
    from documents.services import DocumentError
    from documents.validation import convert_ahead

    require(actor, "books.setup")
    if balance_cents is None:
        raise BooksError("Enter the opening balance.")
    convert_ahead(evidence)  # a slow photo never holds the books' lock
    with transaction.atomic():
        # Read under the books' lock: a start set, a bank import or a close
        # meanwhile is seen here.
        accounting = periods.lock_books()
        reason = lock_reason(connection)
        if reason:
            raise BooksError(
                f"{reason} Post a correction instead (a journal entry with a reason that another "
                "board member agrees to)."
            )
        start = funds.books_start()
        if start is None:
            if as_of is None:
                raise BooksError("Enter the date of the opening balance (the books' start date).")
            if books_start_lock_reason():
                raise BooksError(books_start_lock_reason())
        elif as_of is not None and as_of != start:
            raise BooksError(
                f"Opening balances are on the books' start date ({start:%B %-d, %Y}). For an "
                "account opened later, enter 0 and code its first deposit as a transfer."
            )
        if evidence_required and evidence is None:
            raise BooksError(
                "Attach the statement (or a letter from the bank) showing the balance."
            )
        setup = BankAccountSetup.objects.filter(connection=connection).first()
        if setup is None:
            raise BooksError("Put the account in the books first (choose its fund).")
        if start is None:
            accounting.opening_cash_on = as_of
            accounting.updated_by = _user(actor)
            accounting.updated_at = timezone.now()
            accounting.save()
            start = as_of
        opening = OpeningBalance.objects.create(
            connection=connection,
            as_of=start,
            balance_cents=int(balance_cents),
            note=" ".join((note or "").split())[:300],
            recorded_by=_user(actor),
        )
        if evidence is not None:
            from documents.attachments import attach

            try:
                attach(
                    opening,
                    evidence,
                    actor=actor,
                    label=EVIDENCE_LABEL,
                    allowed=EVIDENCE_TYPES,
                    request=request,
                )
            except DocumentError as exc:
                raise BooksError(str(exc)) from exc
        setup = BankAccountSetup.objects.select_for_update().get(pk=setup.pk)
        setup.opening_balance_cents = int(balance_cents)
        setup.updated_by = _user(actor)
        setup.updated_at = timezone.now()
        setup.save()
        record_event(
            "books.opening_recorded",
            actor=_user(actor),
            request=request,
            target=opening,
            metadata={
                "connection_id": connection.pk,
                "opening_id": opening.pk,
                "evidence": evidence is not None,
            },
        )
    return opening


# --- Corrections after the lock -------------------------------------------------------------


def _reason(text: str) -> str:
    text = " ".join((text or "").split())[:300]
    if len(text) < REASON_MIN:
        raise BooksError("Give the reason for the correction (what the statement shows).")
    return text


def propose_correction(
    connection,
    *,
    amount_cents: int,
    reason: str,
    posted_on: datetime.date | None = None,
    actor,
    request=None,
    reverses: OpeningCorrection | None = None,
) -> OpeningCorrection:
    """A journal entry correcting a locked opening balance: positive raises
    the account's book balance. Dated in an open month (today by default);
    counts once a different board member agrees."""
    require(actor, "books.setup")
    if funds.setup_for(connection.pk) is None:
        raise BooksError("The account is not in the books.")
    if not lock_reason(connection):
        raise BooksError("The opening balance is not locked yet: change it directly.")
    if not amount_cents:
        raise BooksError("Enter the amount of the correction (not zero).")
    text = _reason(reason)
    day = posted_on or timezone.localdate()
    periods.refuse_closed(day, error=BooksError, what="The correction's date")
    start = funds.books_start()
    if start is not None and day <= start:
        raise BooksError("A correction is dated after the books' start date.")
    with transaction.atomic():
        correction = OpeningCorrection.objects.create(
            connection=connection,
            posted_on=day,
            amount_cents=int(amount_cents),
            reason=text,
            reverses=reverses,
            recorded_by=actor,
        )
        record_event(
            "books.opening_correction_proposed",
            actor=_user(actor),
            request=request,
            target=correction,
            metadata={
                "connection_id": connection.pk,
                "correction_id": correction.pk,
                "reverses_id": reverses.pk if reverses else None,
            },
        )
    from core import approval_rules

    approval_rules.announce_notice(
        OPENING_RULE,
        _user(actor),
        what="correct an opening balance",
        started_at=correction.recorded_at,
    )
    return correction


def agree(correction: OpeningCorrection, *, actor, request=None) -> OpeningCorrectionAgreement:
    """A different board member agrees: the correction is in the books."""
    from core import approval_rules

    require(actor, "books.difference_agree")
    alone = ""
    if correction.recorded_by_id == getattr(actor, "pk", None):
        # Its approval rule (D181): by default a different board member.
        alone = approval_rules.alone(
            OPENING_RULE, actor, request, started_at=correction.recorded_at
        )
        if not alone:
            raise BooksError(
                approval_rules.refusal(
                    OPENING_RULE,
                    "Another board member agrees to a correction, not the one who made it.",
                    request=request,
                    started_at=correction.recorded_at,
                )
            )
    with transaction.atomic():
        # Append-only: an advisory lock, never a row lock (core.locks).
        lock(OpeningCorrection, correction.pk)
        correction = OpeningCorrection.objects.get(pk=correction.pk)
        if OpeningCorrectionAgreement.objects.filter(correction=correction).exists():
            raise BooksError("This correction is already agreed.")
        periods.refuse_closed(correction.posted_on, error=BooksError, what="The correction")
        agreement = OpeningCorrectionAgreement.objects.create(
            correction=correction, agreed_by=actor
        )
        if alone:
            approval_rules.record_alone(
                OPENING_RULE, actor, request, "books.opening_correction", correction, basis=alone
            )
        record_event(
            "books.opening_correction_agreed",
            actor=_user(actor),
            request=request,
            target=correction,
            metadata={"connection_id": correction.connection_id, "correction_id": correction.pk},
        )
    return agreement


def reverse(correction: OpeningCorrection, *, reason: str, actor, request=None):
    """Undo an agreed correction: a reversing correction (it too needs a
    different board member's agreement)."""
    if not OpeningCorrectionAgreement.objects.filter(correction=correction).exists():
        raise BooksError("Only an agreed correction is reversed.")
    if OpeningCorrection.objects.filter(reverses=correction).exists():
        raise BooksError("This correction is already reversed.")
    return propose_correction(
        correction.connection,
        amount_cents=-correction.amount_cents,
        reason=reason,
        actor=actor,
        request=request,
        reverses=correction,
    )


def agreed(start: datetime.date | None = None, end: datetime.date | None = None):
    """Agreed corrections dated ``start``..``end`` (inclusive)."""
    qs = OpeningCorrection.objects.filter(agreement__isnull=False).select_related("connection")
    if start is not None:
        qs = qs.filter(posted_on__gte=start)
    if end is not None:
        qs = qs.filter(posted_on__lte=end)
    return qs.order_by("posted_on", "id")


def corrections(connection) -> list[OpeningCorrection]:
    return list(
        OpeningCorrection.objects.filter(connection=connection)
        .select_related("recorded_by")
        .order_by("-posted_on", "-id")
    )


def waiting_for(user) -> list[OpeningCorrection]:
    """Corrections a board member may agree to (not their own)."""
    return list(
        OpeningCorrection.objects.filter(agreement__isnull=True)
        .exclude(recorded_by_id=getattr(user, "pk", None))
        .select_related("connection")
    )


def board_items(user) -> list:
    """My items (and so the dashboard): corrections waiting for this board
    member's agreement (2026-12-12 sweep: they waited unseen)."""
    from django.urls import reverse as url

    from core.money import format_cents
    from core.my_items import Item
    from core.policy import can
    from core.scoping import system_access

    if not can(user, "books.difference_agree"):
        return []
    with system_access("my items: opening corrections"):
        rows = waiting_for(user)
    link = url("books_accounts")
    return [
        Item(
            "Finance overview",
            f"Agree an opening balance correction of {format_cents(c.amount_cents)}",
            f"{c.connection.display_name}: recorded by another board member; it counts in the "
            "books once a different board member agrees.",
            link,
            "warning",
            nav="ledger_home",
            action_label="Review",
            action_url=link,
        )
        for c in rows
    ]
