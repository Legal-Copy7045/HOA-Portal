"""A month's statement that did not arrive (D-REACH).

* The mail service refused the email: it is sent again five times a day, only
  to the people it was refused for (at their new address once it is corrected),
  for ``GIVE_UP``. Then, or at once when the address itself was refused, the board
  is told of each home nobody was reached in (``failed_work.report``). An owner
  without a sign-in is not tried again: their letter was prepared the first time.
* The email went and bounced: the owner's statement for that month goes on
  paper (``statement_email.deliver_mail_fallback``), sign-in or not, once.

What was refused and what went is read from the records of the send itself
(``EmailSendFailure``, ``OutgoingEmail``), so a month whose records don't say
is never sent twice.
"""

from __future__ import annotations

import datetime
import logging
import re

from django.utils import timezone

from core.scoping import system_access
from ledger.models import StatementEmail
from ledger.models_statement_send import StatementSend
from ledger.statement_send import summary_year

logger = logging.getLogger(__name__)
_MONTH = re.compile(r"\d{4}-\d{2}")

GIVE_UP = datetime.timedelta(days=6)  # as held mail (comms.mailhold_release)
TOLD_WITHIN = datetime.timedelta(days=3)  # a worker that was off still tells the board
UNCLEAR_WAIT = datetime.timedelta(hours=20)
GIVEN_UP = "ledger.statement_email_given_up"
STOP_AFTER = 3  # homes refused in a row: the mail service is down, the next run tries


def _about(marker) -> str:
    from ledger.statement_email import ABOUT

    return f"{ABOUT}:{marker.pk}"


def _refused(marker) -> tuple[set[str], set[str], int]:
    """(address hashes refused and never sent, those of them to try again now or later,
    how many refusals there were)."""
    from comms.email_backup import MESSAGE_FAULTS
    from comms.models import EmailSendFailure, OutgoingEmail
    from core.email import ADDRESS_REFUSED

    about = _about(marker)
    with system_access("statement emails refused"):
        went = set(OutgoingEmail.objects.filter(about=about).values_list("address_hash", flat=True))
        rows = list(
            EmailSendFailure.objects.filter(about=about).values_list("address_hashes", "reason")
        )
    out, for_good = set(), set()
    for hashes, reason in rows:
        out |= set(hashes.split())
        if reason in MESSAGE_FAULTS or reason == ADDRESS_REFUSED:
            for_good |= set(hashes.split())
    return out - went, out - went - for_good, len(rows)


def _unclear_lately(marker, now) -> set[str]:
    """The addresses whose last try had no clear answer within a day: the mail service may
    have taken that email, so they are tried once a day at most."""
    from comms.email_api import EmailApiError
    from comms.models import EmailSendFailure

    reasons = {*EmailApiError.UNCLEAR, "smtp_stopped", "TimeoutError", "SMTPServerDisconnected"}
    with system_access("statement emails refused"):
        rows = EmailSendFailure.objects.filter(
            about=_about(marker), reason__in=reasons, failed_at__gt=now - UNCLEAR_WAIT
        ).values_list("address_hashes", flat=True)
        return {h for hashes in rows for h in hashes.split()}


def _corrected(marker, people: list) -> list:
    """Those whose refused address was put right since: their new one was never tried, while
    a refused one is nobody's any more (#766)."""
    from comms.bounces import address_hash
    from comms.models import OutgoingEmail

    refused, _open, _n = _refused(marker)
    now = {address_hash(p.email) for p in people}
    gone = refused - now
    if not gone:
        return []
    with system_access("statement emails refused"):
        went = set(
            OutgoingEmail.objects.filter(about=_about(marker)).values_list(
                "address_hash", flat=True
            )
        )
    new = [p for p in people if address_hash(p.email) not in refused | went]
    # Each correction once: those tried or sent beyond the month's own recipients are used up.
    used = max(0, len(refused | went) - marker.recipients)
    return new[: max(0, len(gone) - used)]


def _sent_by_hand(marker) -> bool:
    """Whether the board has emailed this home's statement since: not one of an earlier
    month, which doesn't show this one (#766)."""
    with system_access("statement emails refused"):
        return any(
            summary_year(period) is None
            and not (_MONTH.fullmatch(period) and period < marker.period)
            for period in StatementSend.objects.filter(
                account_id=marker.account_id, emailed__gt=0, sent_at__gte=marker.sent_at
            ).values_list("period", flat=True)
        )


def to_try(marker, people: list, now: datetime.datetime | None = None) -> list:
    """Of the month's recipients, those to email again now."""
    from comms.bounces import address_hash

    _all, open_, _n = _refused(marker)
    corrected = {address_hash(p.email) for p in _corrected(marker, people)}
    if not (open_ or corrected) or _sent_by_hand(marker):
        return []
    open_ = (open_ - _unclear_lately(marker, now or timezone.now())) | corrected
    have_it = on_paper_already(marker)
    return [
        p
        for p in people
        if address_hash(p.email) in open_
        and (p.has_login or not p.on_deed)
        and not p.people <= have_it
    ]


def _unreached(marker) -> bool:
    """Whether every email of this home's statement was refused, and nothing else went."""
    from comms import after_commit
    from comms.bounces import address_hash
    from comms.models import AfterCommitSend, OutgoingEmail
    from ledger.statement_email import recipients

    refused, _open, _n = _refused(marker)
    if not refused or _sent_by_hand(marker) or on_paper_already(marker):
        return False
    with system_access("statement emails refused"):
        if OutgoingEmail.objects.filter(about=_about(marker)).exists():
            return False
        if (
            after_commit.still_trying()
            .filter(
                kind=AfterCommitSend.STATEMENT_MAIL,
                target_id=marker.account_id,
                period=marker.period,
            )
            .exists()
        ):
            return False  # a letter may still be made; the next run looks again
    # Nobody to reach any more: the home was sold, or they went over to paper.
    people = recipients(marker.account)
    return any(address_hash(p.email) in refused for p in people) or bool(_corrected(marker, people))


def run(now: datetime.datetime | None = None) -> int:
    """Send again what was refused; tell the board of what never went. Returns emails sent."""
    from core import failed_work
    from ledger import collection_holds, statement_email
    from ledger.accounts import current_account_id
    from ledger.models_auto import HoldReason

    now = now or timezone.now()
    if failed_work.held(now):  # just restored: what went since the backup isn't known
        return 0
    with system_access("statement emails refused"):
        markers = list(
            StatementEmail.objects.filter(sent_at__gte=now - GIVE_UP - TOLD_WITHIN)
            .select_related("account__lot")
            .order_by("sent_at", "pk")
        )
    found = [(tries, marker) for marker in markers if (tries := _refused(marker)[2])]
    if not found:
        return 0
    # Fewest tries first: an address that always fails never keeps the others waiting.
    found.sort(key=lambda pair: pair[0])
    holds = collection_holds.in_force_map()
    sent = failed_in_a_row = 0
    never: dict[str, list] = {}
    for _tries, marker in found:
        account = marker.account
        if account.pk != current_account_id(account.lot_id):
            continue
        hold = holds.get(account.lot_id)
        if hold is not None and hold.reason == HoldReason.BANKRUPTCY:
            continue
        trying = marker.sent_at >= now - GIVE_UP
        if (
            trying
            and failed_in_a_row < STOP_AFTER
            and to_try(marker, statement_email.recipients(account), now)
        ):
            year, month = (int(part) for part in marker.period.split("-"))
            try:
                n = statement_email.send_for_account(account, year=year, month=month, again=True)
            except Exception as exc:
                logger.error(
                    "ledger.statement_again_failed", extra={"exc_type": type(exc).__name__}
                )
                n = 0
            sent += n
            failed_in_a_row = 0 if n else failed_in_a_row + 1
        waits = trying and (
            _refused(marker)[1] or _corrected(marker, statement_email.recipients(account))
        )
        if not waits and _unreached(marker):
            never.setdefault(marker.period, []).append(account)
    for period, accounts in never.items():
        _tell(period, accounts)
    return sent


def _tell(period: str, accounts: list) -> None:
    """One item for the board with the homes given up on since the last one; each home
    is counted once a month (its audit record says so)."""
    from django.db import transaction

    from audit.models import AuditEvent
    from audit.services import record_event
    from core import failed_work

    with system_access("statement emails refused"):
        told = {
            (event.metadata or {}).get("account_id")
            for event in AuditEvent.objects.filter(action=GIVEN_UP, metadata__period=period)
        }
    new = [a for a in accounts if a.pk not in told]
    if not new:
        return
    with transaction.atomic():
        for account in new:
            record_event(
                GIVEN_UP,
                actor=None,
                target=account,
                outcome="failure",
                metadata={"account_id": account.pk, "period": period},
            )
        failed_work.report("statements_refused", period, len(new))


# --- Bounced ------------------------------------------------------------------------------


def returned(marker) -> set[str]:
    """The addresses (hashed) that bounced a statement since this one was sent."""
    from comms.models import EmailBounce

    with system_access("bounced statements"):
        return set(
            EmailBounce.objects.filter(
                kind="hard", mail_kind="statement", received_at__gte=marker.sent_at
            ).values_list("address_hash", flat=True)
        )


def on_paper_already(marker) -> set[int]:
    """The people a letter with the statement was prepared for since the email:
    from the home's account, or in the month's paper batch."""
    from comms.models import Mailing, MailingEvent, MailingEventKind, MailingKind

    account = marker.account
    with system_access("statement letters since the email"):
        not_sent = MailingEvent.objects.filter(kind=MailingEventKind.DISCARDED)
        own = [
            groups
            for period, groups in StatementSend.objects.filter(
                account=account, mailing__isnull=False, sent_at__gte=marker.sent_at
            )
            .exclude(mailing_id__in=not_sent.values("mailing_id"))
            .values_list("period", "mailing__groups")
            if summary_year(period) is None
        ]
        batches = list(
            Mailing.objects.filter(kind=MailingKind.STATEMENT, created_at__gte=marker.sent_at)
            .exclude(pk__in=not_sent.values("mailing_id"))
            .values_list("groups", flat=True)
        )
    return {
        person
        for groups in own + batches
        for g in groups
        if g.get("lot") == account.lot_id
        for person in g["people"]
    }


def bounced(about: str) -> None:
    """A statement email bounced: prepare the owner's letter, once. Nothing for a
    month that a newer statement has followed, or after the home was sold."""
    from ledger import collection_holds
    from ledger.accounts import current_account_id
    from ledger.models_auto import HoldReason
    from ledger.statement_email import ABOUT, mail_instead

    area, _sep, pk = about.partition(":")
    if area != ABOUT or not pk.isdigit():
        return
    with system_access("bounced statements"):
        marker = StatementEmail.objects.select_related("account__lot").filter(pk=int(pk)).first()
        if (
            marker is None
            or marker.account_id != current_account_id(marker.account.lot_id)
            or StatementEmail.objects.filter(
                account_id=marker.account_id, period__gt=marker.period
            ).exists()
        ):
            return
        hold = collection_holds.in_force(marker.account.lot_id)
        if hold is not None and hold.reason == HoldReason.BANKRUPTCY:
            return  # no bill by itself, by email or by mail
    mail_instead(marker.account, marker.period)
