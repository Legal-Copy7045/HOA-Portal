"""After a restore from a backup: which payments were made since it?

A restore puts the portal back to the backup's moment (``core.restored``).
The payment service still holds every payment made after it, and the
restored portal has no record of them. Until that is settled, automatic
payments charge nothing new and nobody is chased.

Every 15 minutes while the hold is on, ``run`` asks the payment service for
the payments made since the backup and compares them with what the portal
has:

* none missing (the usual case: a restore within a few hours, or no online
  payment in between): the jobs resume by themselves and the board is told
  in one line;
* some missing: the board is told once, with the home, the amount and the
  day of each. What each payment was for (the charges chosen, a card
  surcharge, who paid) was recorded only in the portal and went with the
  restore, so the portal does not guess: a board member records each one on
  the home's account, then a sysadmin presses "Resume automatic jobs" on
  Restore from a backup;
* the payment service cannot be asked (no connection, or its saved key
  cannot be read in the restored data): nothing resumes, and it is asked
  again at the next run.

Nothing here charges, refunds or posts anything.
"""

from __future__ import annotations

import datetime
import logging
from dataclasses import dataclass
from typing import NamedTuple

from django.db import transaction
from django.utils import timezone

from core import restored
from core.money import format_cents
from core.scoping import internal

# How long the check may go unanswered before the board hears about it.
WAIT_TOLD_AFTER = datetime.timedelta(hours=3)
RECORDING_TOLD_AFTER = datetime.timedelta(hours=13)

logger = logging.getLogger("payments")

# A payment started just before the backup was taken may have been written a
# moment after it: look a little further back. A payment the portal already
# has is never counted, so looking back costs nothing.
MARGIN = datetime.timedelta(hours=2)
TAKEN = ("succeeded", "processing")  # money taken, or on its way from a bank
RESTORE_PAGE = "backup_restore"

# Every "running again" email: what the portal can't know after a restore.
LETTERS_WORDS = (
    "The portal doesn't know which statements, letters and notices went out after that backup, "
    "so look at the ones waiting on Collections and Paper mail before they go out a second time. "
    "A month's statements that may have gone already wait on Failed work until somebody there "
    "says whether to send them."
)


@dataclass(frozen=True)
class Missing:
    payment_id: str
    lot_id: int | None
    amount_cents: int
    made_on: datetime.date
    status: str


class NotAnswered(Exception):
    """The payment service could not be asked; try again later."""


class Resumed(NamedTuple):
    """What was open when a person resumed the automatic jobs."""

    missing: int | None  # payments not in the portal; None: the service could not be asked
    recording: bool = False  # the portal still records one by itself


RECORDING_WORDS = (
    " An online payment is still being recorded. The portal records it by itself: don't record it "
    "by hand, or the home is credited twice."
)


class StillRecording(NotAnswered):
    """A payment started before the backup was taken: the portal records it by
    itself (an automatic bank payment is looked at every 6 hours)."""


def _online_payments_used() -> bool:
    """Whether there is anything to ask the payment service about: a working
    key, payments switched on, or one ever started. A key counts by itself:
    the backup can be from before the first online payment."""
    from core import features
    from payments.models import PendingCheckout
    from payments.providers import config

    return (
        config().available
        or features.enabled("online_payments")
        or PendingCheckout.objects.unscoped("restore catch-up").exists()
    )


def missing_since(since: datetime.datetime) -> list[Missing]:
    """Payments the payment service took (or is taking) since ``since`` that
    the portal has no record of."""
    found, recording = _since(since)
    if recording and not found:
        raise StillRecording("a payment is still being recorded")
    return found


@internal("restore catch-up")
def _since(since: datetime.datetime) -> tuple[list[Missing], bool]:
    """Those payments, and whether the portal is still recording another by itself."""
    from ledger.models import EntryKind, LedgerEntry
    from payments import stripe_api
    from payments.models import CheckoutState, PendingCheckout, StripePayment
    from payments.providers import config
    from payments.sync import ALL_PAGES, ImportIncomplete, _paged

    cfg = config()
    if not cfg.available:
        raise NotAnswered("not set up")
    # Asked first, so a payment recorded meanwhile is known below.
    params = {"created": {"gte": int((since - MARGIN).timestamp())}}
    try:
        rows = list(_paged(stripe_api.list_payment_intents, params, ALL_PAGES, whole=True))
    except (stripe_api.StripeError, ImportIncomplete) as exc:
        raise NotAnswered(str(exc)) from exc
    # Started before the backup and still followed by the portal, which records
    # them itself: never listed, or the board would record them a second time.
    # Known by the nonce: a number can be given out again after a restore.
    # (Read before what is recorded: one recorded in between is then in both.)
    followed = set(
        PendingCheckout.objects.filter(
            state__in=(CheckoutState.OPEN, CheckoutState.PROCESSING)
        ).values_list("nonce", flat=True)
    )
    known = set(StripePayment.objects.values_list("payment_intent_id", flat=True)) | set(
        PendingCheckout.objects.filter(
            state=CheckoutState.MISMATCH, payment_intent_id__isnull=False
        ).values_list("payment_intent_id", flat=True)  # the board has its own alert
    )
    # Recorded by hand since the restore, with the reference the board was given.
    # Kept in 40 characters, so compared on those.
    # On the right home: one entered on another home's account is still missing.
    by_hand: dict[str, set[int]] = {}
    for reference, lot_id in LedgerEntry.objects.filter(
        kind=EntryKind.PAYMENT, reference__startswith="pi_", reversed_by__isnull=True
    ).values_list("reference", "lot_id"):
        by_hand.setdefault(reference, set()).add(lot_id)
    found: list[Missing] = []
    recording = False
    for pi in rows:
        pi_id = str(pi.get("id") or "")
        if not pi_id or pi_id in known:
            continue
        if pi.get("status") not in TAKEN:
            continue
        if bool(pi.get("livemode")) != cfg.livemode:
            continue
        meta = pi.get("metadata") if isinstance(pi.get("metadata"), dict) else {}
        lot = str(meta.get("lot_id") or "")
        entered = by_hand.get(pi_id[:40], set())
        if entered and (not lot.isdigit() or int(lot) in entered):
            continue
        if meta.get("nonce") in followed:
            # A bank payment on its way is followed as always; one taken is recorded
            # by the portal itself on its next look at it, and the hold waits for that.
            recording = recording or pi.get("status") == "succeeded"
            continue
        created = pi.get("created")
        made = (
            timezone.localdate(datetime.datetime.fromtimestamp(created, tz=datetime.UTC))
            if isinstance(created, int) and not isinstance(created, bool) and created > 0
            else timezone.localdate()
        )
        amount = pi.get("amount")
        found.append(
            Missing(
                payment_id=pi_id,
                lot_id=int(lot) if lot.isdigit() else None,
                amount_cents=amount if isinstance(amount, int) else 0,
                made_on=made,
                status=str(pi.get("status")),
            )
        )
    return sorted(found, key=lambda m: (m.made_on, m.payment_id)), recording


@internal("restore catch-up")
def _lines(missing: list[Missing]) -> list[str]:
    from community.models import Lot

    homes = {
        lot.pk: str(lot)
        for lot in Lot.objects.filter(pk__in={m.lot_id for m in missing if m.lot_id})
    }
    lines = []
    for m in missing:
        home = homes.get(m.lot_id, "a home the restored records do not name")
        way = "paid" if m.status == "succeeded" else "bank payment on its way"
        lines.append(
            f"- {home}: {format_cents(m.amount_cents)} on {m.made_on:%B} "
            f"{m.made_on.day}, {m.made_on.year} ({way}; reference {m.payment_id})"
        )
    return lines


def _tell_board(subject: str, body: str) -> None:
    from django.urls import reverse

    from core import delayed

    delayed.tell_board(subject, body, reverse("online_payments"))


def run(now=None) -> str:
    """One catch-up pass. Returns "" (nothing held), "resumed", "missing" or
    "waiting"."""
    try:
        mark = restored.pending_now()
    except Exception:  # unreadable (a migration pending): the hold stays
        return "waiting"
    if mark is None:
        return ""
    when = restored.when_text(mark)
    since = mark.backup_at or mark.restored_at - datetime.timedelta(days=1)
    if not _online_payments_used():
        if restored.resume(missing=0):
            _queue_statements(mark)
        _tell_board(
            "Restored from a backup: automatic jobs are running again",
            f"The portal was restored from the backup of {when}. Online payments were not set "
            "up at that time, so there was nothing to fetch (if they were set up after that "
            "backup, compare the payment service's own list with the homes' accounts), and "
            f"{restored.HELD_WORDS} are running again. "
            f"{LETTERS_WORDS}",
        )
        return "resumed"
    try:
        missing = missing_since(since)
    except StillRecording:
        logger.info("payments.restore_catchup_recording")
        if timezone.now() - mark.restored_at > RECORDING_TOLD_AFTER and not restored.waiting_told(
            mark
        ):
            restored.note_waiting(mark)
            _tell_board(
                "Restored from a backup: automatic jobs are still waiting",
                f"The portal was restored from the backup of {when}. An online payment started "
                "before that backup was taken since, and the portal has not recorded it yet, so "
                f"{restored.HELD_WORDS} are on hold. The portal records it by itself: don't "
                "record it by hand, or the home is credited twice.\n\n"
                "What to do: if this is still so tomorrow, a sysadmin looks at Online payments "
                "for the payment, then presses Resume automatic jobs on Restore from a backup.",
            )
        return "waiting"
    except NotAnswered:
        logger.info("payments.restore_catchup_waiting")
        if timezone.now() - mark.restored_at > WAIT_TOLD_AFTER and not restored.waiting_told(mark):
            restored.note_waiting(mark)
            _tell_board(
                "Restored from a backup: automatic jobs are still waiting",
                f"The portal was restored from the backup of {when}. The payment service has not "
                "given every answer yet, so the portal can't tell which online payments were made "
                f"since then, and {restored.HELD_WORDS} are on hold. The portal keeps asking.\n\n"
                "What to do: ask a sysadmin whether the payment service's key still passes its "
                "test. If it stays out of reach, compare its own list of payments with "
                "the homes' accounts; then a sysadmin presses Resume automatic jobs on Restore "
                "from a backup.",
            )
        return "waiting"
    if not missing:
        if restored.resume(missing=0):
            _queue_statements(mark)
        _tell_board(
            "Restored from a backup: no payment was lost",
            f"The portal was restored from the backup of {when}. It has every online payment "
            f"made since then, so {restored.HELD_WORDS} are running again. Anything else "
            "entered after that backup (votes, requests, checks recorded) has to be entered "
            f"again. {LETTERS_WORDS}",
        )
        return "resumed"
    if not restored.missing_told(mark):
        restored.note_missing(mark, len(missing))
        total = format_cents(sum(m.amount_cents for m in missing))
        _tell_board(
            f"Restored from a backup: {len(missing)} online payment(s) to record again",
            f"The portal was restored from the backup of {when}. Owners made "
            f"{len(missing)} online payment(s) after that backup ({total} in all) that the "
            "restored records do not have:\n\n"
            + "\n".join(_lines(missing)[:60])
            + f"\n\nUntil they are recorded, {restored.HELD_WORDS} are on hold, so nobody is "
            "charged twice or sent a reminder for something they paid.\n\n"
            "What to do: record each payment on its home's account (Record a payment, with "
            "the reference above). A credit card amount includes the card surcharge: record it "
            "without the surcharge, which isn't owed to the home. Then a sysadmin "
            "presses Resume automatic jobs on Restore from a backup. Letters "
            "and emails sent after that backup may also need a look before they are sent again.",
        )
    return "missing"


def _queue_statements(mark) -> None:
    """The statements of a month posted during the hold. Each account gets its
    month once, as far as the restored records know."""
    from ledger.tasks import send_statement_emails

    for year, month in restored.posted_while_held(mark):
        transaction.on_commit(
            lambda year=year, month=month: send_statement_emails.defer(year=year, month=month)
        )


def status() -> dict | None:
    """For the banner on Restore from a backup: None when nothing is held."""
    mark = restored.pending()
    if mark is None:
        return None
    return {
        "backup": mark.backup,
        "when": restored.when_text(mark),
        "missing_told": restored.missing_told(mark),
        "held": restored.HELD_WORDS,
    }


def resume_by_person(actor, request=None) -> Resumed:
    """ "Resume automatic jobs": a sysadmin, after the board recorded what was
    missing."""
    from core import policy

    policy.require(actor, "system.run_task")
    mark = restored.pending_now()
    if mark is None:
        return Resumed(0)
    since = mark.backup_at or mark.restored_at - datetime.timedelta(days=1)
    try:
        missing, recording = _since(since) if _online_payments_used() else ([], False)
        found = Resumed(len(missing), recording)
    except NotAnswered:
        found = Resumed(None)
    left = found.missing
    if not restored.resume(actor=actor, request=request, missing=left):
        return Resumed(0)  # the portal lifted the hold itself in the meantime, and told the board
    _queue_statements(mark)
    when = restored.when_text(mark)
    _tell_board(
        "Restored from a backup: automatic jobs were resumed",
        f"A sysadmin resumed {restored.HELD_WORDS} after the restore from the backup of {when}."
        + (
            f" {left} online payment(s) made since that backup are still not recorded: an "
            "automatic payment may charge those homes again, and their statements may not show "
            "what they paid."
            if left
            else ""
        )
        + (
            " The payment service could not be asked which payments were made since that "
            "backup. Check its own list of payments against the homes' accounts: an "
            "automatic payment may charge a home again, and a statement may not show what was "
            "paid."
            if left is None
            else ""
        )
        + (f"{RECORDING_WORDS} Until then a statement may not show it." if found.recording else "")
        + f" {LETTERS_WORDS}",
    )
    return found
