"""What every automation that mails through PostGrid shares (D-STATEMENT-AUTO,
D-COLLECT-AUTO, D-NOTICE-AUTO): whether the service can be used, who may not turn it
on, and what a mailing may cost."""

from __future__ import annotations

from comms import mailhold, print_mail
from core.money import format_cents
from core.scoping import system_access
from operations import standing

# The automations whose mailings the worker sends under a standing approval, with the
# words for the page and who hears that one stopped: (words, dotted name).
HANDLERS = {
    "statements": ("mailing of statements", "comms.statement_autosend.failed"),
    "collection_notices": ("collection notices", "ledger.collection_auto.failed"),
    "notices": ("budget and meeting notices", "comms.notice_auto.failed"),
}


class Refused(Exception):
    """This mailing waits for a person; the message says why (no names, no homes)."""


def live_wanted() -> bool:
    """A test key counts only where nothing real is mailed (the test site)."""
    from core import environment

    return environment.is_production()


def test_key() -> bool:
    """PostGrid holds a key that mails nothing where real letters are due."""
    return bool(print_mail.configured()[0] and print_mail.test_mode() and live_wanted())


def service_problem() -> str:
    """Why nothing can be mailed through PostGrid now, or ""."""
    if not print_mail.feature_on():
        return "the print and mail service is switched off"
    if print_mail.provider() != print_mail.POSTGRID:
        return "the board chose another print and mail service than PostGrid"
    if mailhold.paper_refused(not print_mail.test_mode()):
        return "outgoing mail is on hold"
    ok, _why = print_mail.configured()
    if not ok:
        return "PostGrid isn't connected"
    if test_key():
        return "PostGrid has a test key, which mails nothing"
    return ""


def not_ready() -> str:
    problem = service_problem()
    return f"{problem[:1].upper()}{problem[1:]}." if problem else ""


def refuse_own(actor, action: str, request) -> None:
    """D65: a board member with a disclosed interest in PostGrid takes no step on
    what it may be paid."""
    from operations import service_topups

    try:
        service_topups._refuse_own(actor, "postgrid", action, request)
    except service_topups.TopUpError as exc:
        raise standing.StandingError(str(exc)) from exc


def own_interest(user) -> bool:
    """Whether ``refuse_own`` would refuse ``user``, for what a page offers."""
    from core import conflicts
    from operations import service_topups
    from operations.models import Invoice

    return any(
        conflicts.bars_decision(user, Invoice(vendor=vendor))
        for vendor in service_topups.vendors("postgrid")
    )


def interested(state) -> bool:
    """D65: somebody whose approval it is was named in PostGrid's disclosure since."""
    from operations import service_topups
    from operations.vendor_onboarding import person_conflicted

    return any(
        person_conflicted(user, vendor.pk)
        for vendor in service_topups.vendors("postgrid")
        for user in state.people
    )


def problem(state) -> str:
    """Why nothing is prepared under this approval now, or "": asked before anything is
    drafted, so that the email never goes without its letter."""
    if why := service_problem():
        return why
    if interested(state):
        return (
            "a board member who approved the automatic mailing has a conflict of interest "
            "with PostGrid now, so others need to approve it"
        )
    return ""


def cost(mailing, most: int) -> int:
    """What the whole mailing costs with every letter made, or ``Refused``: for one
    that goes to every home in it or not at all."""
    plan = print_mail.plan(mailing, render=True)
    if plan.problems:
        raise Refused("the association's return address can't be used")
    if plan.skipped:
        raise Refused("a mailing address can't be used")
    cents = sum(p.cost_cents for p in plan.pieces)
    if cents > most:
        raise Refused(f"it would cost {format_cents(cents)}, over the {format_cents(most)} limit")
    return cents


def words(send) -> str:
    return HANDLERS[send.standing.kind][0]


def failed(send) -> None:
    """The worker could not send it: whoever looks after it hears so once."""
    from django.utils.module_loading import import_string

    with system_access("automatic mailings"):
        handler = import_string(HANDLERS[send.standing.kind][1])
    handler(send)
