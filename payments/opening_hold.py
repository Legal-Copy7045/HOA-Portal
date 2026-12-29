"""Automatic payments wait for the opening balances (#652, before April 1, 2027).

With a first portal charge on record (``golive.first_charge_on``), automatic
payments begin on that day: the yearly ones just after midnight, the monthly
ones once the month's charge is posted. The balances handed over may be loaded
only later that day, and until then an owner who paid ahead looks as if they
owed the month. So from that day nothing is charged automatically until

* the opening balances are posted (``ledger.opening_import``: two board members), or
* the board recorded that there are none to load (``golive.no_opening_balances``, cited).

A board member's own home, left out of the file they posted themselves, waits
for its own balance; every other home goes on. The board sees it on My items
from ``WARN_DAYS`` before the first charge, and on Online payments. A month's
charge held back is made within its usual window (``autopay.CHARGE_WINDOW_DAYS``).
Without a first portal charge on record nothing here applies.
"""

from __future__ import annotations

import datetime

from django.urls import reverse
from django.utils import timezone

from community.rules import rule
from core import needs
from core.scoping import internal, system_access

NONE_RULE = "golive.no_opening_balances"
WARN_DAYS = 14

OWNER_LINE = (
    "Automatic payments haven't started yet: the board is still loading the balances carried "
    "over from before the portal. A payment that comes due meanwhile is charged once they are "
    "loaded if that is within a week of its due day; if it is later, pay it here on My account."
)


def _day(day: datetime.date) -> str:
    return f"{day:%B} {day.day}, {day.year}"


def _to_load() -> datetime.date | None:
    """The first portal charge, while the opening balances are neither posted nor
    recorded as none. None: nothing to wait for."""
    from ledger import go_live, opening_import

    first = go_live.first_charge_on()
    if first is None or rule(NONE_RULE) is True or opening_import.loaded_lot_ids():
        return None
    return first


def refuse_none(actor) -> str:
    """Why "there are none to load" can't be recorded now, or "" (#744)."""
    from core.policy import SYSTEM
    from ledger import opening_import

    if actor is SYSTEM or opening_import.pending() is None:
        return ""
    return (
        "A file of opening balances is waiting for a second board member on Finance → Opening "
        "balances. Agree to it or cancel it there first."
    )


def refuse_file() -> str:
    """Why no file of opening balances can be sent now, or "": the setting says there are
    none, and then no home's balance would be waited for."""
    return (
        needs.rule(
            "Community settings say that there are no opening balances to load. Change that "
            "setting back first, then send the file.",
            NONE_RULE,
        )
        if rule(NONE_RULE) is True
        else ""
    )


def tell_none_recorded() -> None:
    """The whole board hears that one member recorded it: automatic payments go by it."""
    from core import delayed
    from ledger import opening_import

    more = "else " if opening_import.loaded_lot_ids() else ""
    delayed.tell_board(
        "Recorded: there are no opening balances to load",
        f"A board member recorded that no home {more}owes or has paid ahead anything from before "
        "the portal. Automatic payments start on the first charge day "
        "without waiting for opening balances. If a home does have a balance to carry over, "
        "change the setting back before that day.",
        reverse("ledger_opening_import"),
    )


def _all_reversed() -> str:
    """A sentence for the board when balances were loaded and every one was reversed (#744)."""
    from ledger import opening_import
    from ledger.models import LedgerEntry

    with system_access("opening balances: loaded before"):
        loaded = LedgerEntry.objects.filter(
            reference__startswith=opening_import.REF_PREFIX
        ).exists()
    if not loaded or opening_import.loaded_lot_ids():
        return ""
    return "Every opening balance loaded before was reversed, so all homes wait again. "


# On a statement made meanwhile (D-BALANCE-UNKNOWN).
STATEMENT_NOTE = (
    "The balances from before the portal aren't loaded yet. This statement shows only what was "
    "charged and paid through the portal, not everything that may be owed."
)


def balance_unknown(lot_id: int) -> bool:
    """Whether what this home owes isn't in the portal yet: the balances kept by whoever
    managed the accounts before are neither loaded nor recorded as none. Then nobody is
    told, in writing, that nothing is owed (D-BALANCE-UNKNOWN). On the live portal
    whether or not the first charge date is recorded or a month was charged."""
    from comms import mailhold
    from ledger import opening_import

    if rule(NONE_RULE) is True:
        return False
    if opening_import.loaded_lot_ids():
        # One reversed is unknown again until it is loaded again or the board says there is
        # nothing left to load; one moved to another account of the home stands.
        return lot_id in _listed_lot_ids() - opening_import.loaded_lot_ids()
    return _to_load() is not None or mailhold.applies()


def nothing_to_pay(lot_id: int) -> str:
    """The words of a statement with nothing left to pay, without the period."""
    return "Nothing to pay" + (" through the portal" if balance_unknown(lot_id) else "")


def held(on: datetime.date | None = None) -> bool:
    """Whether every home's automatic payments wait on ``on`` (default today)."""
    first = _to_load()
    return first is not None and (on or timezone.localdate()) >= first


@internal("autopay: homes whose opening balance is still to load")
def waiting_lot_ids() -> set[int]:
    """Homes in a posted file whose own balance was left out, because a board
    member never posts their own home's, and that nobody loaded since."""
    from ledger import go_live

    if go_live.first_charge_on() is None or rule(NONE_RULE) is True:
        return set()
    return _left_out_lot_ids()


@internal("opening balances: homes in a posted file still without theirs")
def _left_out_lot_ids() -> set[int]:
    from ledger import opening_import
    from ledger.models import LedgerEntry

    listed = _listed_lot_ids()
    if not listed:
        return set()
    # Also one reversed since: it was there, and its correction is the board's.
    return listed - set(
        LedgerEntry.objects.filter(
            lot_id__in=listed, reference__startswith=opening_import.REF_PREFIX
        ).values_list("lot_id", flat=True)
    )


@internal("opening balances: homes with one in a posted file")
def _listed_lot_ids() -> set[int]:
    from core.models import DelayedActionEvent
    from ledger import opening_import

    listed: set[int] = set()
    for event in DelayedActionEvent.objects.filter(
        kind=DelayedActionEvent.Kind.APPLIED, action__kind=opening_import.KIND
    ).select_related("action"):
        payload = event.action.payload or {}
        listed |= {int(x) for x in payload.get("own_left_out", [])}
        listed |= {int(line[0]) for line in payload.get("lines", [])}
    return listed


def holds(lot_id: int) -> bool:
    """Whether this home's automatic payments wait today."""
    return held() or lot_id in waiting_lot_ids()


def _left_out() -> str:
    """ "1 home" whose own balance is still to load after the others', or ""."""
    count = len(waiting_lot_ids())
    return f"{count} home{'s' if count != 1 else ''}" if count else ""


def board_words() -> str:
    """For Online payments: why nothing is charged automatically, or ""."""
    if not held():
        left = _left_out()
        if not left:
            return ""
        return (
            f"Automatic payments of {left} wait: a board member never posts their own home's "
            "opening balance. Another board member loads the same file again on Finance → Opening "
            "balances."
        )
    return _all_reversed() + needs.rule(
        "Automatic payments wait: the opening balances aren't loaded yet, so an owner who paid "
        "ahead would be charged for nothing. Load them on Finance → Opening balances (a second "
        "board member agrees), or record in Community settings that there are none to load.",
        NONE_RULE,
    )


def my_items(user) -> list:
    """The board's line, from two weeks before the first portal charge."""
    from core import policy
    from core.my_items import Item
    from ledger import opening_import

    if not (
        policy.can(user, opening_import.PERMISSION) and policy.roles_for(user).has(policy.BOARD)
    ):
        return []
    first = _to_load()
    today = timezone.localdate()
    if first is None:
        left = _left_out() if opening_import.pending() is None else ""
        if not left:
            return []
        return [
            Item(
                "Finance overview",
                f"Load the opening balance of {left} more",
                "A board member never posts their own home's: another board member loads the "
                "same file again. Automatic payments of "
                f"{'these homes' if left != '1 home' else 'that home'} wait until then.",
                reverse("ledger_opening_import"),
                "warning",
                None,
                nav="online_payments",
                side="board",
            )
        ]
    if today < first - datetime.timedelta(days=WARN_DAYS):
        return []
    eve = first - datetime.timedelta(days=1)
    sent = opening_import.pending() is not None
    detail = (
        "Every automatic payment waits until then. "
        if today >= first
        else f"The portal's first charge is on {_day(first)}. Automatic payments wait until "
        "they are loaded, so nobody who paid ahead is charged. "
    )
    detail = _all_reversed() + detail
    detail += (
        "They are waiting for a second board member to agree."
        if sent
        else needs.rule(
            "Balances as of the day before the first charge can be loaded that same evening. "
            "None to load? Record that in Community settings, Go-live.",
            NONE_RULE,
        )
    )
    return [
        Item(
            "Finance overview",
            "Load the opening balances now"
            if today >= first
            else f"Load the opening balances by {_day(eve)}",
            detail,
            reverse("ledger_opening_import"),
            "danger" if today >= first else "warning",
            eve,
            nav="online_payments",
            side="board",
        )
    ]
