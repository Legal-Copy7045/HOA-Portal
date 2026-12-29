"""The opening statement run (owner's go-live plan, 2026-12-01; D169).

One board action, "Send opening statements" (Finance overview → Opening
statements; Paper mail's Paper statements card links to it), sends every
current owners' account its opening statement as of day 0 (the books' start
date, or a day the board chooses):

- by email, the statement PDF attached, to the owners on the deed who
  accepted official notices by email (D44; ``notice_email.recipients``);
- on paper to the owners who did not (``community.services.paper_mail_groups``,
  one letter per home and postal address): one statement batch on Paper mail
  in the house style with the address at the window (printed from there).

The statement is the account statement (amount due, paid ahead, the next
charge, How to pay with a check paragraph only while checks are accepted,
the go-live grace line while one holds) with an opening block on top: the
balance carried over on day 0 or the credit paid ahead, and the next charge.

Previews first (counts and a sample PDF). Idempotent: an account sent once
is never sent again by the run (``OpeningStatementSend``, unique per account);
a re-send for one account is its own explicit action. Accounts "with the
attorney" (carried stage, ledger/carried_stage.py) are left out of the run.
Board only (``statements.opening_send``); audited with counts only; mail goes
through the normal backend, so the test system's routing (D163) applies.
"""

from __future__ import annotations

import datetime
import logging
from dataclasses import dataclass, field

from django.conf import settings
from django.core.mail import EmailMessage, get_connection
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import salted_hmac

from audit.services import record_event
from community.models import Account
from core import pdf
from core.email import KIND_HEADER, STATEMENT
from core.locks import lock
from core.money import format_cents
from core.policy import require
from core.scoping import system_access
from core.site_name import short_name
from ledger.models import OpeningStatementEmailFailure, OpeningStatementSend

logger = logging.getLogger(__name__)


class OpeningStatementError(ValueError):
    """A refusal the page shows."""


def default_day() -> datetime.date:
    from ledger.books.funds import books_start

    return books_start() or timezone.localdate()


def _long(d: datetime.date) -> str:
    return f"{d:%B} {d.day}, {d.year}"


# --- What the statement says ------------------------------------------------------------


def figures(lot, day: datetime.date) -> dict:
    """The opening block's figures for today's owners' account."""
    from ledger import services
    from ledger.accounts import CURRENT

    carried = services.balance(lot.pk, as_of=day, account=CURRENT)
    nxt = services.upcoming_charges(0, lot_id=lot.pk, months=1, on=timezone.localdate())
    return {
        "carried_cents": carried,
        "next": nxt[0] if nxt else None,
    }


def _none(lot) -> str:
    from payments import opening_hold

    return "not loaded yet" if opening_hold.balance_unknown(lot.pk) else "none"


def intro_paragraphs(lot, day: datetime.date) -> list:
    """The opening block under the address: what was carried over on day 0,
    the credit paid ahead and the next charge."""
    f = figures(lot, day)
    carried = f["carried_cents"]
    paras: list = [
        ("gap", ""),
        (
            "normal",
            f"Welcome to the association's website at {pdf.portal_address()}. "
            "Your account here starts from "
            f"**{_long(day)}**: this first statement shows what was carried over from the "
            "previous records.",
        ),
    ]
    if carried > 0:
        paras.append(
            ("normal", f"Balance carried over on {_long(day)}: **{format_cents(carried)}**")
        )
    elif carried < 0:
        paras.append(
            (
                "normal",
                f"Paid ahead on {_long(day)}: **{format_cents(-carried)}** credit, "
                "used for your next charges.",
            )
        )
    else:
        paras.append(("normal", f"Balance carried over on {_long(day)}: {_none(lot)}."))
    nxt = f["next"]
    if nxt is not None:
        paras.append(
            (
                "normal",
                f"Next charge: **{format_cents(nxt.amount_cents)}** due {_long(nxt.due_on)}.",
            )
        )
    return paras


def statement_pdf(lot, day: datetime.date, *, recipient=None) -> bytes:
    from ledger import letters

    paras, _amount = letters.statement_paragraphs(
        lot, recipient=recipient, opening=intro_paragraphs(lot, day)
    )
    return pdf.render(
        paras, title=f"Opening statement {lot.legal_label}", margin=letters.STATEMENT_MARGIN
    )


def _autopay_line(lot) -> str | None:
    """How the first charge is paid when automatic payments are already set up (#822)."""
    from community.models import Account
    from ledger.statement_email import autopay_line

    with system_access("opening statement: automatic payments"):
        account = Account.objects.active().filter(lot=lot).first()
        return autopay_line(account) if account is not None else None


def email_body(lot, day: datetime.date) -> str:
    from ledger import go_live

    f = figures(lot, day)
    carried = f["carried_cents"]
    base = settings.PORTAL_BASE_URL
    lines = [f"Your opening statement for {lot.street_address}.", ""]
    if carried > 0:
        lines.append(f"Balance carried over on {_long(day)}: {format_cents(carried)}")
    elif carried < 0:
        lines.append(
            f"Paid ahead on {_long(day)}: {format_cents(-carried)} credit, used for your "
            "next charges."
        )
    else:
        lines.append(f"Balance carried over on {_long(day)}: {_none(lot)}.")
    if f["next"] is not None:
        lines.append(
            f"Next charge: {format_cents(f['next'].amount_cents)} due {_long(f['next'].due_on)}."
        )
    grace = go_live.owner_line(lot.pk)
    if grace:
        lines.append(grace)
    from payments.services import email_pay_lines

    automatic = _autopay_line(lot)
    pay = email_pay_lines(
        pay_link=base + reverse("my_account"),
        check_where="The attached statement says who to make it out to and where to send it.",
        has_autopay=automatic is not None,
    )
    if automatic:
        lines += ["", automatic]
    lines += ["", *(pay or ["See your account online:", base + reverse("my_account")])]
    lines += [
        "",
        "Your statement is attached (PDF).",
        "",
        "You are getting this email because you chose official notices by email. "
        "To change that, see My profile:",
        base + reverse("my_profile"),
        "",
        f"-- \n{settings.SITE_NAME}",
    ]
    return "\n".join(lines)


# --- Who gets it --------------------------------------------------------------------------


@dataclass
class Plan:
    day: datetime.date
    rows: list = field(default_factory=list)  # one dict per account to send
    already: int = 0
    attorney: int = 0
    nobody: int = 0

    @property
    def accounts(self) -> int:
        return len(self.rows)

    @property
    def emails(self) -> int:
        return sum(len(r["to"]) for r in self.rows)

    @property
    def letters(self) -> int:
        return sum(len(r["paper"]) for r in self.rows)

    def counts(self) -> dict:
        return {
            "accounts": self.accounts,
            "emails": self.emails,
            "letters": self.letters,
            "already_sent": self.already,
            "with_attorney": self.attorney,
            "nobody_to_send_to": self.nobody,
        }


def _sent_accounts() -> set[int]:
    with system_access("opening statements sent"):
        return set(
            OpeningStatementSend.objects.filter(resend=False).values_list("account_id", flat=True)
        )


def plan(day: datetime.date | None = None) -> Plan:
    """What the run would send now (read-only)."""
    from community.services import paper_mail_groups
    from ledger import carried_stage, notice_email

    day = day or default_day()
    out = Plan(day)
    sent = _sent_accounts()
    paper_by_lot: dict[int, list] = {}
    for g in paper_mail_groups():
        paper_by_lot.setdefault(g["lot"].pk, []).append(g)
    with system_access("opening statements"):
        accounts = list(Account.objects.active().select_related("lot").order_by("lot__number"))
    carried = carried_stage.in_force_map()
    emails = notice_email.recipients_by_lot()
    for account in accounts:
        if account.pk in sent:
            out.already += 1
            continue
        rec = carried.get(account.lot_id)
        if (
            rec is not None
            and rec.stage == "attorney"
            and carried_stage.applying(account.lot_id, record=rec) is not None
        ):
            out.attorney += 1
            continue
        to, paper = emails.get(account.lot_id, []), paper_by_lot.get(account.lot_id, [])
        if not to and not paper:
            out.nobody += 1
            continue
        out.rows.append({"account": account, "lot": account.lot, "to": to, "paper": paper})
    return out


def sample_pdf(day: datetime.date | None = None) -> bytes | None:
    """The first account's statement in the run, for the preview."""
    p = plan(day)
    if not p.rows:
        return None
    return statement_pdf(p.rows[0]["lot"], p.day)


# --- Sending ------------------------------------------------------------------------------


def _email(lot, day: datetime.date, to: list[str], record: OpeningStatementSend) -> None:
    """Queue the emails for after the commit. Emails the mail server refuses
    are recorded against ``record`` (``OpeningStatementEmailFailure``, a
    count, never addresses) and audited, so the page shows the home as not
    reached and the board sends it again (BUG-004)."""
    if not to:
        return
    data = statement_pdf(lot, day)
    subject = f"[{short_name()}] Your opening statement"
    text = email_body(lot, day)
    send_id, account_id = record.pk, record.account_id
    transaction.on_commit(lambda: _deliver(subject, text, data, to, send_id, account_id))


def _deliver(subject, text, data, to, send_id: int, account_id: int) -> None:
    failed = 0
    try:
        connection = get_connection(fail_silently=False)
    except Exception:
        connection, failed = None, len(to)
    for address in to if connection is not None else []:
        message = EmailMessage(
            subject,
            text,
            None,
            [address],
            connection=connection,
            headers={KIND_HEADER: STATEMENT},
        )
        message.attach("opening-statement.pdf", data, "application/pdf")
        try:
            message.send()
        except Exception:
            failed += 1
    if failed:
        _record_failure(send_id, account_id, failed)


def email_sends(send_ids: list[int], day: datetime.date, *, progress, skip: int = 0) -> int:
    """The worker's second half of ``send(on_worker=True)``: each home's
    statement made and emailed, one home at a time with progress; ``skip``
    passes over the homes a run stopped part way already did. Returns how
    many homes were done in all."""
    from ledger import notice_email

    emails = notice_email.recipients_by_lot()
    with system_access("opening statements"):
        records = list(
            OpeningStatementSend.objects.filter(pk__in=send_ids)
            .select_related("account__lot")
            .order_by("pk")
        )
    total = len(records)
    progress(skip, total, f"Making and emailing {total} statement(s)…")
    for index, rec in enumerate(records):
        if index < skip:
            continue
        progress(index, total, f"Statement {index + 1} of {total}")
        to = emails.get(rec.account.lot_id, [])
        if to:
            lot = rec.account.lot
            _deliver(
                f"[{short_name()}] Your opening statement",
                email_body(lot, day),
                statement_pdf(lot, day),
                to,
                rec.pk,
                rec.account_id,
            )
    progress(total, total)
    return total


def _record_failure(send_id: int, account_id: int, failed: int) -> None:
    logger.warning("ledger.opening_statement_email_failed", extra={"failed": failed})
    OpeningStatementEmailFailure.objects.create(send_id=send_id, failed=failed)
    record_event(
        "ledger.opening_statement_email_failed",
        metadata={"account_id": account_id, "send_id": send_id, "failed": failed},
    )


RUN = "ledger.opening_statements"


def queue_send(*, day: datetime.date, expect: str, actor, page: str = ""):
    """Ask the worker to send the opening statements (owner 2026-12-04: a
    statement made and emailed per home never runs inside the page). One run
    at a time; the preview's fingerprint is the key, so a double press or a
    reload finds the same run. ``(run, created)``."""
    from core import background

    require(actor, "statements.opening_send")
    if day > timezone.localdate():
        raise OpeningStatementError("Day 0 cannot be after today.")
    running = background.active(RUN)
    if running is not None:
        return running, False
    return background.start(
        RUN,
        actor=actor,
        key=f"{day.isoformat()}:{expect or 'any'}",
        params={"day": day.isoformat(), "expect": expect},
        page=page,
    )


def send_run():
    from core import background

    return background.latest(RUN)


def send(
    *,
    day: datetime.date | None = None,
    expect: str = "",
    actor,
    request=None,
    on_worker: bool = False,
) -> dict[str, int]:
    """Send every account's opening statement that has not been sent. With
    ``expect`` (the preview's fingerprint), refuses when the run changed
    since the preview. Returns the counts. ``on_worker`` (the worker's run,
    ``queue_send``) saves the records all or nothing and leaves the
    statements and emails to ``email_sends`` (their ids are in "send_ids")."""
    from comms import services as comms

    require(actor, "statements.opening_send")
    day = day or default_day()
    if day > timezone.localdate():
        raise OpeningStatementError("Day 0 cannot be after today.")
    with transaction.atomic():
        lock("ledger_opening_statements", "run")
        p = plan(day)
        if expect and fingerprint(p) != expect:
            raise OpeningStatementError(
                "Who gets the opening statement changed since the preview; check it again."
            )
        if not p.rows:
            raise OpeningStatementError(
                "Every account already has its opening statement; re-send one from its row."
            )
        papers = [g for r in p.rows for g in r["paper"]]
        mailing = (
            comms.prepare_opening_statements(papers, opening_on=day, actor=actor, request=request)
            if papers
            else None
        )
        send_ids: list[int] = []
        for r in p.rows:
            rec = OpeningStatementSend.objects.create(
                account=r["account"],
                day_zero=day,
                emailed=len(r["to"]),
                paper_letters=len(r["paper"]),
                mailing=mailing if r["paper"] else None,
                sent_by=actor,
            )
            if on_worker:
                send_ids.append(rec.pk)
            else:
                _email(r["lot"], day, r["to"], rec)
        counts = p.counts()
        record_event(
            "ledger.opening_statements_sent",
            actor=actor,
            request=request,
            metadata={**counts, "mailing_id": mailing.pk if mailing else None},
        )
    return {**counts, "mailing_id": mailing.pk if mailing else None, "send_ids": send_ids}


def fingerprint(p: Plan) -> str:
    """The run the preview showed: its day, its counts, and a digest of which accounts
    go to whom (never the addresses themselves). Another account or another recipient
    is another run, so it is asked about and queued on its own."""
    c = p.counts()
    who = sorted(
        (
            r["account"].pk,
            sorted(map(repr, r["to"])),
            sorted((sorted(g["people"]), str(g["address"])) for g in r["paper"]),
        )
        for r in p.rows
    )
    digest = salted_hmac("ledger.opening_statements", repr(who)).hexdigest()[:16]
    return f"{p.day.isoformat()}-{c['accounts']}-{c['emails']}-{c['letters']}-{digest}"


def resend(account: Account, *, actor, request=None) -> dict[str, int]:
    """Send one account's opening statement again (explicit): the email to
    today's consenting owners and, for owners on paper, a one-home batch.
    Only for an account the run already sent, and never while it is with the
    attorney (as the run)."""
    from comms import services as comms
    from community.services import paper_mail_groups
    from core import conflicts
    from ledger import carried_stage, notice_email

    require(actor, "statements.opening_send")
    conflicts.refuse(
        actor,
        account,
        area="statement",
        action="opening_resend",
        request=request,
        error=OpeningStatementError,
    )
    with system_access("opening statement resend"):
        first = (
            OpeningStatementSend.objects.filter(account=account, resend=False)
            .order_by("id")
            .first()
        )
        lot = account.lot
    if not account.is_active:  # not while a sale is only planned (#468)
        raise OpeningStatementError("This account is closed (the home was sold).")
    if first is None:
        # "Send again" is only for an account the run already sent (BUG-003).
        raise OpeningStatementError(
            "This account has not been sent its opening statement: send it with the run."
        )
    if carried_stage.with_attorney(lot.pk):
        # As the run: nothing goes from the association while counsel has it (BUG-003).
        raise OpeningStatementError(
            "This account is with the attorney: the statement is not sent from the portal."
        )
    day = first.day_zero
    to = notice_email.recipients(lot.pk, working=True)
    paper = paper_mail_groups(lot_id=lot.pk)
    if not to and not paper:
        raise OpeningStatementError("Nobody on this home's deed can be sent a statement.")
    with transaction.atomic():
        mailing = (
            comms.prepare_opening_statements(paper, opening_on=day, actor=actor, request=request)
            if paper
            else None
        )
        rec = OpeningStatementSend.objects.create(
            account=account,
            day_zero=day,
            emailed=len(to),
            paper_letters=len(paper),
            mailing=mailing,
            resend=True,
            sent_by=actor,
        )
        _email(lot, day, to, rec)
        record_event(
            "ledger.opening_statement_resent",
            actor=actor,
            request=request,
            target=account,
            metadata={"account_id": account.pk, "emails": len(to), "letters": len(paper)},
        )
    return {"emails": len(to), "letters": len(paper), "mailing_id": mailing.pk if mailing else None}


def sent_rows() -> list[dict]:
    """Every account's opening statement record, for the page (board)."""
    with system_access("opening statements sent"):
        rows = list(
            OpeningStatementSend.objects.select_related("account__lot").order_by(
                "account__lot__number", "id"
            )
        )
        failed = _failed_by_send([r.pk for r in rows])
    by_account: dict[int, dict] = {}
    for r in rows:
        entry = by_account.setdefault(
            r.account_id, {"account": r.account, "lot": r.account.lot, "sends": []}
        )
        r.email_failed = failed.get(r.pk, 0)
        entry["sends"].append(r)
    for entry in by_account.values():
        # The newest send's emails failed: not reached by email, send it again.
        entry["email_failed"] = entry["sends"][-1].email_failed
    return list(by_account.values())


def _failed_by_send(send_ids=None) -> dict[int, int]:
    from django.db.models import Sum

    qs = OpeningStatementEmailFailure.objects.all()
    if send_ids is not None:
        qs = qs.filter(send_id__in=list(send_ids))
    return dict(qs.values_list("send_id").annotate(n=Sum("failed")).values_list("send_id", "n"))


def _accounts_not_reached() -> int:
    """Accounts whose newest send's emails failed (shown until sent again)."""
    with system_access("opening statements not reached"):
        newest: dict[int, int] = {}
        for send_id, account_id in OpeningStatementSend.objects.order_by("id").values_list(
            "id", "account_id"
        ):
            newest[account_id] = send_id
        failed = _failed_by_send(newest.values())
    return sum(1 for send_id in newest.values() if failed.get(send_id))


def status() -> dict:
    """For the Finance overview card: how many accounts have it."""
    with system_access("opening statements status"):
        total = Account.objects.active().count()
    return {"sent": len(_sent_accounts()), "total": total, "email_failed": _accounts_not_reached()}
