"""The paper statements go in the mail by themselves (D-STATEMENT-AUTO, owner 2026-12-24).

Off until a board member proposed it with its limits and another approved it
(``operations.standing``). One batch must have gone through the service by hand
first. From then on, the portal hands each batch the monthly statement run prepares
(``comms.services.mail_paper_statements``) to PostGrid under that approval. Former
owners' own statement letters are still a person's to mail.

Paper can't be called back and nobody looks first (owner 2026-12-23), so anything
unusual stops and shows on My items instead of being mailed:

* the whole batch: over the limit, many more letters than last time, most homes out
  of the ordinary, the service switched off, not connected or on a test key, the
  message hold, or a send that failed (``run``);
* one home's statement: held back like one whose PDF failed its check
  (``unusual``, asked again in the worker just before the letters go).

Once a period (``StatementRun``): after a stop a person sends the batch as before.
A batch a person prepared, sent, combined or marked not sent is left alone, and so is
one prepared before the board turned this on.
"""

from __future__ import annotations

import datetime

from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from comms import mailhold, paper_statements, papermail, print_mail, service_send
from comms.models import (
    HeldStatement,
    Mailing,
    MailingKind,
    ProviderMailing,
    ServiceSendStep,
    StatementRun,
)
from core.money import format_cents
from core.policy import SYSTEM
from core.scoping import system_access
from operations import standing
from operations.standing_specs import STATEMENTS

JOB = "mail_statements"
MORE_LETTERS = 5  # a batch may grow by this many letters, or by half
WITHIN = datetime.timedelta(days=2)  # then people are asked to mail the batch, as before


class Stopped(Exception):
    """The batch waits for a person; the message says why (no names, no homes)."""


# --- When it may run --------------------------------------------------------------------


def _live_wanted() -> bool:
    """A test key counts only where nothing real is mailed (the test site)."""
    from core import environment

    return environment.is_production()


def test_key() -> bool:
    """PostGrid holds a key that mails nothing where real letters are due."""
    return bool(print_mail.configured()[0] and print_mail.test_mode() and _live_wanted())


def _service_problem() -> str:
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


def _batches():
    """A period's statement batches PostGrid took, newest first."""
    with system_access("paper statement batches"):
        rows = (
            ProviderMailing.objects.filter(
                mailing__kind=MailingKind.STATEMENT,
                provider=print_mail.POSTGRID,
                pieces_count__gt=0,
            )
            .exclude(mailing__statement_period=paper_statements.OPENING)
            .select_related("mailing")
        )
        return list((rows.filter(live=True) if _live_wanted() else rows).order_by("-sent_at"))


def not_ready() -> str:
    """Why the board can't approve it yet, or ""."""
    problem = _service_problem()
    if problem:
        return f"{problem[:1].upper()}{problem[1:]}."
    if not any(b.sent_by_id for b in _batches()):
        return (
            "Send one batch of statements through PostGrid yourselves first and look at what "
            "arrives. Then the portal can take over."
        )
    return ""


def refuse_own(actor, action: str, request) -> None:
    """D65: a board member with a disclosed interest in PostGrid takes no step on
    what it may be paid."""
    from operations import service_topups

    try:
        service_topups._refuse_own(actor, "postgrid", action, request)
    except service_topups.TopUpError as exc:
        raise standing.StandingError(str(exc)) from exc


def interested(state) -> bool:
    """D65: somebody whose approval it is was named in PostGrid's disclosure since."""
    from operations import service_topups
    from operations.vendor_onboarding import person_conflicted

    return any(
        person_conflicted(user, vendor.pk)
        for vendor in service_topups.vendors("postgrid")
        for user in state.people
    )


def failed(send) -> None:
    """The worker could not send the batch: the board hears it once."""
    with system_access("automatic statements"):
        row = StatementRun.objects.filter(send=send).first()
    if row is not None:
        period = paper_statements.current(paper_statements.start_of(row.period))
        _tell_board(period, _send_stopped(row))


def _send_stopped(row: StatementRun) -> str:
    """Why a send that failed waits, and what to look at before printing."""
    words = "the send to PostGrid stopped"
    if service_send.to_check(row.mailing) is None:
        return words
    return (
        f"{words}, and PostGrid may still mail some of the letters. Look at its dashboard "
        "and cancel what is there before you print or send any"
    )


def _run_of(key: str) -> StatementRun | None:
    with system_access("automatic statements"):
        return StatementRun.objects.filter(period=key).select_related("send", "mailing").first()


def _batch(key: str) -> Mailing | None:
    """The batch the monthly statement run prepared for this period, still to be
    mailed; None when a person prepared, combined, sent or closed it."""
    from comms import combine

    batch = paper_statements.batch_for(key)
    if (
        batch is None
        or batch.created_by_id is not None
        or papermail.closing_event(batch) is not None
        or service_send.latest(batch) is not None
        or print_mail.provider_mailing(batch) is not None
        or combine.holders([batch])
    ):
        return None
    return batch


def _takes(period: dict) -> Mailing | None:
    """The batch the portal is about to mail by itself: prepared since the board turned
    this on, and lately. An older one My items asked people to mail: they may have."""
    approval = standing.in_force(STATEMENTS)
    if approval is None or _run_of(period["key"]) is not None:
        return None
    batch = _batch(period["key"])
    if batch is None or batch.created_at < standing.on_since(STATEMENTS):
        return None
    return batch if timezone.now() - batch.created_at <= WITHIN else None


def spoken_for(on: datetime.date | None = None) -> int | None:
    """The mailing nobody is asked to mail by hand meanwhile: the portal is about
    to, or My items already says why it did not."""
    period = paper_statements.current(on)
    stopped = _open_run(period)
    if stopped is not None:
        return stopped[0].mailing_id
    batch = _takes(period)
    return batch.pk if batch is not None else None


# --- One home out of the ordinary -------------------------------------------------------


def _since(period: dict) -> tuple[datetime.date, list[datetime.date]]:
    """(the first day of the period before, whose statement showed the balance then,
    the months charged since)."""
    before = paper_statements.current(period["start"] - datetime.timedelta(days=1))["start"]
    months, month = [], before
    while month < period["start"]:
        month = (month + datetime.timedelta(days=32)).replace(day=1)
        months.append(month)
    return before, months


def unusual(mailing: Mailing, rise_cents: int) -> dict[int, str]:
    """{letter index: why} of the batch's statements a person looks at first."""
    from ledger import statement_checks

    start = paper_statements.start_of(mailing.statement_period)
    if start is None:
        return {}
    since, months = _since(paper_statements.current(start))
    rows = [
        (x["index"], x["lot"].pk, paper_statements.letter_account(mailing, x))
        for x in papermail.letters(mailing)
    ]
    before = paper_statements.batch_for(paper_statements.current(since)["key"])
    return statement_checks.concerns(
        rows,
        since=since,
        seen_at=before.created_at if before is not None else None,
        months=months,
        rise_cents=rise_cents,
    )


# --- The run ------------------------------------------------------------------------------


def _checked(mailing: Mailing, limits: dict) -> dict:
    """What the batch would cost and hold back, or ``Stopped``."""
    the_plan = print_mail.plan(mailing, render=True)
    if the_plan.problems:
        raise Stopped("the association's return address can't be used")
    last = next((b.mailing.letters_count for b in _batches()), 0)
    if mailing.letters_count > last + max(MORE_LETTERS, last // 2):
        raise Stopped(f"it has {mailing.letters_count} letters, and the last batch had {last}")
    waits = set(unusual(mailing, limits["rise_cents"])) | {x["index"] for x in the_plan.skipped}
    if len(waits) * 2 > mailing.letters_count:
        raise Stopped(f"{len(waits)} of {mailing.letters_count} statements are out of the ordinary")
    cents = sum(p.cost_cents for p in the_plan.pieces if p.group not in waits)
    most = limits["batch_cents"]
    if cents > most:
        raise Stopped(f"it would cost {format_cents(cents)}, over the {format_cents(most)} limit")
    return {"held": len(waits), "estimated_cents": cents}


def _record(mailing: Mailing, approval, outcome: str, **fields) -> None:
    row = StatementRun.objects.create(
        period=mailing.statement_period,
        mailing=mailing,
        standing=approval,
        outcome=outcome,
        letters=mailing.letters_count,
        **fields,
    )
    record_event(
        "mailing.statements_auto",
        actor=None,
        target=row,
        metadata={
            "period": row.period,
            "outcome": outcome,
            "letters": row.letters,
            "held": row.held,
            "estimated_cents": row.estimated_cents,
            "standing_id": approval.pk,
        },
    )


def run(today: datetime.date | None = None) -> str:
    """Mail this period's batch once the monthly statement run prepared it; what it did."""
    approval = standing.in_force(STATEMENTS)
    if approval is None:
        return "off"
    period = paper_statements.current(today)
    batch = _takes(period)
    if batch is None:
        return "nothing"
    row = approval.approval
    try:
        problem = _service_problem()
        if problem:
            raise Stopped(problem)
        if not row.category.active:
            raise Stopped("its expense line is no longer used")
        if interested(approval):
            raise Stopped(
                "a board member who approved the automatic mailing has a conflict of interest "
                "with PostGrid now, so others need to approve it"
            )
        with transaction.atomic():
            facts = _checked(batch, approval.limits)
            send, new = service_send.queue(batch, actor=SYSTEM, category=row.category, standing=row)
            if not new:
                return "nothing"  # a person pressed Send meanwhile
            _record(batch, row, StatementRun.QUEUED, send=send, **facts)
    except (Stopped, papermail.PaperMailError, print_mail.PrintMailError) as exc:
        if _batch(period["key"]) != batch:
            return "nothing"  # a person sent or closed it meanwhile
        why = str(exc) if isinstance(exc, Stopped) else _plain(exc)
        _record(batch, row, StatementRun.STOPPED, reason=why[:300])
        _tell_board(period, why)
        return StatementRun.STOPPED
    return StatementRun.QUEUED


def _plain(exc: Exception) -> str:
    """A refusal of the send as a reason: never one naming a home."""
    if str(exc) == mailhold.PAPER_REFUSED:
        return "outgoing mail is on hold"
    return "the portal's checks refused it; the mailing says why"


def _tell_board(period: dict, why: str) -> None:
    from django.conf import settings

    from comms.notify import send_now
    from community.services import board_emails

    send_now(
        board_emails(),
        subject=f"The paper statements for {period['label']} were not mailed",
        body=(
            f"The portal did not mail the paper statements for {period['label']}: {why}.\n\n"
            "What to do: look into it, then send or print them yourself on Paper mail:\n"
            f"{settings.PORTAL_BASE_URL}{reverse('paper_mail')}#statements\n"
        ),
        board=True,
        area="Paper mail",
    )


# --- What people see ----------------------------------------------------------------------


def _open_run(period: dict) -> tuple[StatementRun, str] | None:
    """This period's run that needs a person: (it, why), until its batch is mailed,
    marked not sent, or sent again by somebody."""
    row = _run_of(period["key"])
    if row is None or papermail.closing_event(row.mailing) is not None:
        return None
    last = service_send.latest(row.mailing)
    if last != row.send:
        return None  # a person sent it since
    if row.outcome == StatementRun.STOPPED:
        return row, row.reason
    end = service_send.end_step(last)
    if end is None or end.kind != ServiceSendStep.FAILED:
        return None
    return row, _send_stopped(row)


def trouble(on: datetime.date | None = None) -> dict | None:
    """The period, why its statements wait and the mailing."""
    period = paper_statements.current(on)
    found = _open_run(period)
    if found is None:
        return None
    row, why = found
    return {"period": period, "why": why, "url": _url(row)}


def _url(row: StatementRun) -> str:
    return reverse("paper_mail_detail", args=[row.mailing_id]) + "#service"


def recent() -> list[tuple]:
    """What it did lately, for the page of automations."""
    with system_access("automatic statements"):
        rows = list(StatementRun.objects.select_related("send", "mailing")[:6])
    out = []
    for row in rows:
        label = paper_statements.label_of(row.period)
        if row.outcome == StatementRun.STOPPED:
            words = f"{label}: not sent, {row.reason}"
        else:
            words = f"{label}: {_went(row)}"
        out.append((row.at, words, _url(row)))
    return out


def _went(row: StatementRun) -> str:
    """What became of a batch the portal handed to the mail service."""
    end = service_send.end_step(row.send)
    if end is None:
        return "being sent to PostGrid"
    if end.kind == ServiceSendStep.FAILED:
        return "the send to PostGrid stopped"
    done = print_mail.provider_mailing(row.mailing)
    if done is None:
        return "sent"
    with system_access("statements held back"):
        held = HeldStatement.objects.filter(provider_mailing=done).count()
    words = f"{done.pieces_count} sent, {format_cents(done.estimated_cents)}"
    return f"{words}; {held} held back" if held else words


def _gone(batch) -> bool:
    """This period's ``batch`` was mailed, or the portal handed it to PostGrid and the send
    hasn't failed: nobody prints it."""
    if batch is None:
        return False
    if papermail.closing_event(batch) is not None:  # one marked not sent is no batch
        return True
    row = _run_of(batch.statement_period)
    if row is None or row.outcome != StatementRun.QUEUED or row.mailing_id != batch.pk:
        return False
    end = service_send.end_step(row.send)
    return end is None or end.kind != ServiceSendStep.FAILED


def panel(waiting: bool, batch=None) -> dict:
    """For Paper mail (``waiting``: a statement batch isn't mailed yet; ``batch``: this
    period's): whether it is on, what stopped, and whether the portal is about to mail it."""
    on = standing.shown(STATEMENTS)
    return {
        "on": on,
        "trouble": trouble() if waiting else None,
        "taking": bool(waiting and on and _takes(paper_statements.current())),
        "gone": _gone(batch),
    }
