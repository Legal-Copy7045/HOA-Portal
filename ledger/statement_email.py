"""The monthly statement email (D42).

When the month's charge (the board's word for it: "Assessment" by default,
community/terms.py) is posted, each active account's people who may see its
balance get one email: the home's address, the amount due now, a status
line, links to My account (and to Pay online when it works), how to stop
these emails, and the account statement PDF attached.

* Who: owners on the deed and authorized or view-only contacts of the
  account who chose email for notices, statements and letters (0.88.0),
  at their email on file, login or not (D-NOLOGIN, owner 2026-12-17: a
  login is the owner's choice; without one the email says how to sign up
  instead of linking signed-in pages). Never tenants, former owners
  or another home's people (a former owner who still owes on their dormant
  account gets its own statement: ledger/former_owners.py).
* Once per account per month: a ``StatementEmail`` row is written first
  (unique per account and month), so a re-run or a second posting sends
  nothing more. Only what the mail service refused is tried again, and what
  bounced goes on paper (``ledger/statement_again.py``).
* The owner accepted that the email carries financial details (the amount
  and the PDF); it carries no sign-in tokens, only links to signed-in pages.
* Fail-soft per recipient; logs counts only, never addresses.
"""

from __future__ import annotations

import datetime
import logging
from dataclasses import dataclass

from django.conf import settings
from django.core.mail import EmailMessage, get_connection
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from community.models import Account, AccountContact, ContactKind, ContactProfile, Ownership
from community.rules import rule
from community.terms import Term, charge_term
from core.email import KIND_HEADER, STATEMENT, mail_about
from core.money import format_cents
from core.scoping import system_access
from core.site_name import short_name
from ledger.models import EntryKind, LedgerEntry, StatementEmail

logger = logging.getLogger(__name__)


def autopay_line(account) -> str | None:
    """What the email says when autopay is set up for ``account``; None
    when it is not. The autopay work provides
    ``payments.autopay.describe_for_statement(account)``; until then there
    is no autopay, so nothing is said."""
    try:
        from payments.autopay import describe_for_statement
    except ImportError:
        return None
    return describe_for_statement(account)


@dataclass(frozen=True)
class Recipient:
    email: str
    may_pay: bool  # owners and household members; view-only contacts may not
    # D-NOLOGIN: False for someone emailed at the email on file without a
    # login (no signed-in links; how to sign up instead).
    has_login: bool = True
    on_deed: bool = False
    people: frozenset = frozenset()  # who reads this address (person ids)


def recipients(account: Account, on: datetime.date | None = None) -> list[Recipient]:
    """People who may see this account's balance and chose email (0.88.0,
    owner 2026-12-08: without email consent, everything comes by mail)."""
    on = on or timezone.localdate()
    with system_access("statement email recipients"):
        people: dict[int, bool] = {}
        on_deed: set[int] = set()
        if account.closed_on is None or account.closed_on > on:
            for person_id in (
                Ownership.objects.active(on)
                .filter(lot_id=account.lot_id)
                .values_list("person_id", flat=True)
            ):
                people[person_id] = True
            on_deed = set(people)
            for person_id, kind in (
                AccountContact.objects.active(on)
                .filter(account=account, kind__in=[ContactKind.AUTHORIZED, ContactKind.VIEW_ONLY])
                .values_list("person_id", "kind")
            ):
                people[person_id] = people.get(person_id, False) or kind == ContactKind.AUTHORIZED
        # Their one delivery choice (0.86.0): only those who chose email get
        # the statement email (0.88.0, owner 2026-12-08); an owner who chose
        # mail or never answered gets it on paper (comms.paper_statements),
        # household members and contacts on My account.
        chose_email = set(
            ContactProfile.objects.filter(
                person_id__in=list(people), electronic_notice_consent=True
            ).values_list("person_id", flat=True)
        )
        from comms.bounces import Blocked
        from community.models import Person
        from community.services import email_on_file

        # D-NOLOGIN (owner 2026-12-17): the email on file, login or not; the
        # sign-in email while they have an active login.
        out: dict[str, Recipient] = {}
        from payments.pay_codes import signed_up

        # A login with no way in yet gets the wording (and the pay code) of someone
        # without one, as on the mailed statement (#411 SIR-503).
        signs_in = signed_up(
            Person.objects.filter(
                pk__in=list(people), user__isnull=False, user__is_active=True
            ).values_list("user_id", flat=True)
        )
        blocked = Blocked()
        for person in Person.objects.filter(
            pk__in=[p for p in people if p in chose_email]
        ).select_related("user"):
            email = email_on_file(person)
            if not email or (person.pk in on_deed and blocked(person.pk, email)):
                continue  # an owner whose email bounces gets it on paper (D-REACH)
            has_login = person.user_id in signs_in
            prior = out.get(email)
            out[email] = Recipient(
                email,
                people[person.pk] or bool(prior and prior.may_pay),
                has_login or bool(prior and prior.has_login),
                person.pk in on_deed or bool(prior and prior.on_deed),
                (prior.people if prior else frozenset()) | {person.pk},
            )
    return [out[e] for e in sorted(out)]


def due_date(year: int, month: int) -> datetime.date:
    return datetime.date(year, month, min(rule("dues.due_day") or 1, 28))


@dataclass(frozen=True)
class MonthLine:
    """What to do about the amount due, for a statement email."""

    text: str
    due_cents: int = 0  # due now: never a payment plan's later installments
    to_pay_cents: int = 0  # what the owner still has to pay themselves
    on_the_way: bool = False  # bank payments started already cover what is due


def status_line(account: Account, *, year: int, month: int, term: Term | None = None) -> str:
    """One line on what to do this month (D30/D33: this account's money only)."""
    return month_line(account, year=year, month=month, term=term).text


def month_line(account: Account, *, year: int, month: int, term: Term | None = None) -> MonthLine:
    """``status_line`` with the amounts behind it. A bank payment on its way, an
    automatic payment and an agreed payment plan are never asked for again (#653)."""
    from ledger.services import balance

    term = term or charge_term()
    owed = balance(account.lot_id, account=account.pk)
    if owed <= 0:
        from ledger import prepaid_gap

        text = _nothing_to_pay(account, owed, period=f"{year:04d}-{month:02d}")
        gap = prepaid_gap.line(account)  # #674: a rise uses up the money paid ahead sooner
        return MonthLine(f"{text} {gap}".rstrip())
    from ledger import payment_plans
    from payments import bank_status

    plan = payment_plans.kept_plan(account.lot_id, account.pk)
    coming = max(bank_status.all_processing_cents(account.lot_id), 0)
    later, nxt, to_plan = 0, None, 0
    if plan is not None:
        later, nxt = payment_plans.not_due_yet(plan)
        to_plan = payment_plans.on_the_way(plan) if coming else 0
    due = max(owed - later, 0)
    if to_plan:
        # What pays the plan's later installments early leaves the rest as due as before.
        later, nxt = payment_plans.not_due_yet(plan, coming=to_plan)
    plan_text = ""
    if nxt is not None:
        day = nxt["installment"].due_on
        plan_text = (
            f" Your next payment plan installment of "
            f"{format_cents(nxt['installment'].amount_cents)} is due {day:%B %-d, %Y}."
        )
    if due == 0:
        return MonthLine("Nothing is due now." + plan_text)
    rest = max(owed - coming - later, 0)
    if coming and not rest:
        return MonthLine(
            f"Your payment of {format_cents(coming)} is on its way. Nothing to do." + plan_text,
            due,
            0,
            on_the_way=True,
        )
    line = _autopay_parts(account)
    if line is not None:
        text, left = line
        if left < 0:
            return MonthLine(text + plan_text, due, rest)
        if left and later:
            later = _later_after_autopay(account, plan, to_plan)
        left = min(max(left - later, 0), rest)
        if left:
            text += (
                f" It doesn't include the other {format_cents(left)} you owe: please pay that "
                "yourself."
            )
        return MonthLine(text + plan_text, due, left)
    # Sent by hand after the due day: no date that is already past.
    last = due_date(year, month)
    by = f"by {last:%B %-d, %Y}" if last >= timezone.localdate() else "now"
    if coming > 0:
        text = (
            f"A payment of {format_cents(coming)} is on its way. Please pay the other "
            f"{format_cents(rest)} {by}."
        )
    else:
        text = f"Please pay {format_cents(rest)} {by}."
    return MonthLine(text + plan_text, due, rest)


def _later_after_autopay(account, plan, coming: int) -> int:
    """What of the plan is still not due once the next automatic payment, which may pay one
    of the plan's charges, and ``coming`` are in."""
    from ledger import payment_plans
    from payments.autopay import shortfall

    pays = (shortfall(account.lot_id) or {}).get("pays", {})
    ours = {int(pk) for pk in plan.charge_ids}
    coming += sum(cents for pk, cents in pays.items() if pk in ours)
    return payment_plans.not_due_yet(plan, coming=coming)[0]


def _autopay_parts(account) -> tuple[str, int] | None:
    from payments.autopay import statement_line

    return statement_line(account)


def _nothing_to_pay(account: Account, owed: int, *, period: str) -> str:
    from ledger.services import balance
    from payments import opening_hold

    nothing = opening_hold.nothing_to_pay(account.lot_id)

    with system_access("statement email charge"):
        charge = (
            LedgerEntry.objects.filter(
                lot_id=account.lot_id,
                account_id=account.pk,
                kind=EntryKind.ASSESSMENT,
                period=period,
                reversed_by__isnull=True,
            )
            .order_by("pk")
            .first()
        )
    if charge is not None:
        before = balance(
            account.lot_id,
            as_of=charge.posted_on - datetime.timedelta(days=1),
            account=account.pk,
        )
        if before <= -charge.amount_cents:
            return (
                f"{nothing}: this month is covered by your prepaid credit "
                f"(credit left after this month: {format_cents(-owed)})."
            )
    return f"{nothing}."


def _body(
    account, *, year, month, term, line: MonthLine, may_pay, pay_url, has_login=True, code_lines=()
) -> str:
    v = term.variants()
    base = settings.PORTAL_BASE_URL
    month_name = datetime.date(year, month, 1).strftime("%B %Y")
    from ledger import go_live
    from payments import opening_hold

    grace = go_live.owner_line(account.lot_id)
    lines = [
        f"Your {month_name} {v['term']} statement for {account.lot.street_address}.",
        "",
        f"Amount due now: {format_cents(line.due_cents)}"
        + (" (payment on its way)" if line.on_the_way else ""),
        line.text,
        *([opening_hold.STATEMENT_NOTE] if opening_hold.balance_unknown(account.lot_id) else []),
        *([grace] if grace else []),
        "",
    ]
    # Online first (owner 2026-12-04): the pay link and autopay, a check last
    # and only while checks are accepted.
    from payments.services import email_pay_lines

    if line.to_pay_cents > 0:  # never "pay online" when nothing is left to do (#653)
        pay = email_pay_lines(
            pay_link=base + pay_url,
            online=bool(has_login and may_pay and pay_url),
            has_autopay=autopay_line(account) is not None,
        )
        if pay:
            lines += ["", *pay]
        if code_lines and may_pay and not has_login:
            lines += ["", *code_lines]  # #419 BUG-003: a home with no sign-in
    if has_login:
        lines += [
            "",
            "See your account online:",
            base + reverse("my_account"),
        ]
    else:
        # D-NOLOGIN (owner 2026-12-17): a login is the owner's choice.
        # The code's lines already say how to sign up.
        lines += ["", *no_login_lines(with_code=bool(code_lines and may_pay))]
    lines += [
        "",
        "Your statement is attached (PDF).",
        "",
        *(_WHY_LINES if has_login else WHY_LINES_NO_LOGIN),
        *([base + reverse("my_profile") + "#notices"] if has_login else []),
        "",
        f"-- \n{settings.SITE_NAME}",
    ]
    return "\n".join(lines)


# D-NOLOGIN: an owner emailed without a login (owner 2026-12-17).
# It encourages signing up (owner 2026-12-22), never requires it.
NO_LOGIN_LINE = (
    "Activate your portal account: see your statements and payments at any time{pay} and send "
    "requests to the board. It takes about two minutes. Ask the association for your "
    "invitation, or start here if you have one:"
)
NO_LOGIN_OPTIONAL = "Activating it is your choice: you get these emails either way."


def no_login_lines(*, with_code: bool = False) -> list[str]:
    """The sign-up lines of an email to someone without a login. ``with_code``:
    the email carries a pay code, whose lines (``pay_codes.email_lines``) have
    their own link to sign up (#419 BUG-003)."""
    if with_code:
        return [NO_LOGIN_OPTIONAL]
    from ledger import go_live
    from payments.services import online_payments_enabled

    # Paying online only once the portal takes money (0.161 review SIR-3502).
    pays = online_payments_enabled() and go_live.before_first_charge() is None
    line = NO_LOGIN_LINE.format(pay=", pay online" if pays else "")
    return [line, settings.PORTAL_BASE_URL + "/", NO_LOGIN_OPTIONAL]


WHY_LINES_NO_LOGIN = [
    "You are getting this email because you asked for notices, statements and letters by "
    "email. To get them by mail again, contact the association.",
]


# Why this email came and where to change it: the one choice for notices,
# statements and letters (D183, 0.86.0; the separate statement box is gone).
_WHY_LINES = [
    "You are getting this email because you chose email for notices, statements and "
    'letters. To change that, see "Notices, statements and letters" on My profile:',
]


ABOUT = "monthly_statement"  # core.email.mail_about, with the StatementEmail's id


def send_for_account(
    account: Account,
    *,
    year: int,
    month: int,
    term: Term | None = None,
    again: bool = False,
) -> int:
    """Email this month's statement to the account's people, once. Returns
    how many emails were sent (0 when it was sent before or nobody wants it).
    ``again``: only to the people the month's email was refused for, while they
    have it no other way (``ledger.statement_again``)."""
    from core.locks import lock
    from ledger import collection_holds, services, statement_again
    from ledger.accounts import current_account_id, no_sale_meanwhile
    from ledger.models_auto import CollectionHold, HoldReason
    from payments import pay_codes

    term = term or charge_term()
    period = f"{year:04d}-{month:02d}"

    def bankruptcy() -> bool:
        hold = collection_holds.in_force(account.lot_id)
        return hold is not None and hold.reason == HoldReason.BANKRUPTCY

    # One moment for who gets it and what it says: a sale recorded between the
    # two would send one owner's balance to the other (CodeRabbit sweep).
    with no_sale_meanwhile(account.lot_id):
        with system_access("statement email account"):
            account = Account.objects.select_related("lot").get(pk=account.pk)
        if account.pk != current_account_id(account.lot_id):
            return 0  # sold since the run began: former owners get their own statement
        lock(CollectionHold, account.lot_id)  # a hold placed since the run began counts
        if bankruptcy():
            return 0
        people = recipients(account)
        if not people:
            return 0
        with system_access("statement email marker"):
            marker = StatementEmail.objects.filter(account=account, period=period).first()
            if again:
                people = statement_again.to_try(marker, people) if marker else []
                if not people:
                    return 0
            elif marker is not None:
                return 0
            else:
                try:
                    with transaction.atomic():
                        marker = StatementEmail.objects.create(
                            account=account, period=period, recipients=len(people)
                        )
                except IntegrityError:
                    return 0  # another run got here first
        line = month_line(account, year=year, month=month, term=term)
        pay_url = _pay_url(account, line.to_pay_cents) if line.to_pay_cents > 0 else ""
        pdf = services.statement_pdf(account.lot)
        # Never to someone who may only view the account.
        gets_code = any(p.may_pay and not p.has_login for p in people)
        code_lines = _code_lines(account) if line.to_pay_cents > 0 and gets_code else []
    v = term.variants()
    subject = f"[{short_name()}] Your {datetime.date(year, month, 1):%B} {v['term']} statement"
    sent = failed = no_login_failed = 0
    connection = get_connection(fail_silently=False)
    for person in people:
        message = EmailMessage(
            subject,
            _body(
                account,
                year=year,
                month=month,
                term=term,
                line=line,
                may_pay=person.may_pay,
                pay_url=pay_url,
                has_login=person.has_login,
                code_lines=code_lines,
            ),
            None,
            [person.email],
            connection=connection,
            headers={KIND_HEADER: STATEMENT},  # what a bounce was (D74)
        )
        if code_lines and person.may_pay and not person.has_login:
            message.portal_buttons = pay_codes.email_buttons(code_lines)
        # No names or numbers in the file name.
        message.attach(f"statement-{period}.pdf", pdf, "application/pdf")
        if bankruptcy():  # placed while the statement was made, or since the last email
            no_login_failed = 0  # nor by mail in its place
            break
        try:
            with mail_about(ABOUT, marker.pk):
                message.send()
            sent += 1
        except Exception:
            failed += 1
            no_login_failed += 0 if person.has_login else 1
    if sent or not again:
        record_event(
            "ledger.statement_emailed",
            actor=None,
            target=account,
            metadata={"account_id": account.pk, "period": period, "recipients": sent},
        )
    if failed:
        logger.warning("ledger.statement_email_failed", extra={"failed": failed})
    if no_login_failed and not again:  # nobody without a login on the deed is tried again
        mail_instead(account, period)
    return sent


def _code_lines(account) -> list[str]:
    """The send's one pay code, when the home has no sign-in (#419 BUG-003)."""
    from payments import pay_codes

    return pay_codes.email_lines(account.lot, account.pk)


def mail_instead(account: Account, period: str) -> None:
    """Aikido PR 224 (D-NOLOGIN): an owner without a login has no My account
    to fall back on, so when their statement email fails their
    statement goes by mail (``deliver_mail_fallback``), and the
    once-a-month marker never leaves them with neither. The same when the
    email went and bounced (``statement_again.bounced``). Kept as a send
    record and tried until done (D-SENDREC, ``comms.after_commit``). A
    failure here is logged and audited, never raised."""
    from comms import after_commit
    from comms.models import AfterCommitSend

    try:
        with transaction.atomic():
            after_commit.record(
                AfterCommitSend.STATEMENT_MAIL,
                target=account,
                lot_ids=[account.lot_id],
                period=period,
            )
    except Exception:
        logger.exception("ledger.statement_mail_after_failed_email")
        record_event(
            "ledger.statement_mail_after_failed_email",
            actor=None,
            target=account,
            outcome="failure",
            metadata={"account_id": account.pk},
        )


def _had_email(person, at: datetime.datetime) -> bool:
    """Whether email could go to them at ``at``; with none, or with their login
    switched off, they were on paper already."""
    if person.user_id:
        return False
    was = person.history.filter(history_date__lte=at).order_by("-history_date").first()
    return bool(was and was.email)


def _owed_a_letter(account: Account, send) -> set[int]:
    """The owners whose statement email bounced, and those it failed for who have no sign-in: the
    only ones the fallback writes to (owner 2026-12-17: as little by post as
    possible). An owner whose own email went, or who takes statements on
    paper anyway (``comms.paper_statements``), gets no second one; nor does a
    household member, who is not on the deed. While one owner's email counts
    for the home (``ONE_OWNER_RULE``) and no owner's went, the owners it
    covered get the letter too."""
    from comms.bounces import Blocked, address_hash
    from comms.models import OutgoingEmail
    from comms.owner_comms import one_owner_rule
    from community.models import Person
    from community.services import EMAIL, delivery_choice, email_on_file
    from ledger import statement_again
    from ledger.accounts import current_account_id
    from ledger.statement_send import _account_owner_ids
    from payments.pay_codes import signed_up

    today = timezone.localdate()
    with system_access("statement mailed after a failed email"):
        marker = StatementEmail.objects.filter(account=account, period=send.period).first()
        went = (
            set(
                OutgoingEmail.objects.filter(about=f"{ABOUT}:{marker.pk}").values_list(
                    "address_hash", flat=True
                )
            )
            if marker is not None
            else set()
        )
        if account.pk == current_account_id(account.lot_id):
            owners = set(
                Ownership.objects.active(today)
                .filter(lot_id=account.lot_id)
                .values_list("person_id", flat=True)
            )
        else:
            owners = set(_account_owner_ids(account, today))
        people = list(Person.objects.filter(pk__in=owners).select_related("user"))
        profiles = {p.person_id: p for p in ContactProfile.objects.filter(person_id__in=owners)}
        signs_in = signed_up([p.user_id for p in people if p.user_id and p.user.is_active])
        returned = statement_again.returned(marker) & went if marker is not None else set()
        if returned and (
            account.pk != current_account_id(account.lot_id)
            or StatementEmail.objects.filter(account=account, period__gt=marker.period).exists()
        ):
            returned = set()  # sold, or a newer statement followed, while this letter waited (#766)
        have_it = statement_again.on_paper_already(marker) if marker is not None else set()
    missed = marker is None or len(went) < marker.recipients
    blocked = Blocked()
    out, dead, owner_emailed = set(), set(), False
    for person in people:
        profile = profiles.get(person.pk)
        email = email_on_file(person)
        chose = delivery_choice(profile) == EMAIL or bool(
            # They went back to mail since the email failed.
            profile and profile.consent_changed_at and profile.consent_changed_at >= send.created_at
        )
        if email and address_hash(email) in returned:  # it went, and came back
            changed = profile.consent_changed_at if profile else None
            if chose or (changed and changed > marker.sent_at):
                out.add(person.pk)
            continue
        if delivery_choice(profile) == EMAIL and email and blocked(person.pk, email):
            dead.add(person.pk)  # takes statements on paper while it bounces
            continue
        if email:
            got = address_hash(email) in went
        else:  # taken off their record since: theirs is the one that did not go
            got = not (missed and _had_email(person, send.created_at))
        owner_emailed = owner_emailed or bool(email and got)
        if chose and person.user_id not in signs_in and not got:
            out.add(person.pk)
    if out and not owner_emailed and one_owner_rule()[0]:
        out |= {
            p.pk for p in people if delivery_choice(profiles.get(p.pk)) != EMAIL or p.pk in dead
        }
    return out - have_it


def deliver_mail_fallback(send) -> None:
    """Mail the statement to the owners whose email failed
    (``_owed_a_letter``; ``comms.after_commit``): the
    board's Send statement, Mail, by the system, for that account itself
    (Aikido PR 224 round 3: never the home's account of the day, which may
    be a newer owners'), the failed month when it falls in the account,
    else the account's statement as of today. Raises when it cannot be
    sent, so it is tried again; the last failure is audited
    (``comms.after_commit_send_failed``)."""
    from core.locks import lock
    from core.policy import SYSTEM
    from ledger import collection_holds, statement_send
    from ledger.accounts import current_account_id, no_sale_meanwhile
    from ledger.models_auto import HoldReason

    with system_access("statement mailed after a failed email"):
        account = Account.objects.select_related("lot").get(pk=send.target_id)
        hold = collection_holds.in_force(account.lot_id)
        # Sold since: today's owners' hold says nothing about this account, its own does (#766).
        sold = account.pk != current_account_id(account.lot_id)
    if (
        collection_holds.bankrupt(account.pk)
        if sold
        else hold is not None and hold.reason == HoldReason.BANKRUPTCY
    ):
        return  # placed while the letter waited: no bill by itself
    with no_sale_meanwhile(account.lot_id):  # the locks of ``statement_send.send``, in its order
        lock("ledger_statement_send", account.pk)  # two bounces at once: one letter each
        owed = _owed_a_letter(account, send)
        if not owed:
            return  # a household member's email failed, or everyone has it by now
        statement_send.send(
            account.lot,
            channel=statement_send.MAIL,
            period=statement_send.fallback_period(account, send.period),
            again=True,
            actor=SYSTEM,
            account=account,
            only=owed,
        )


def _pay_url(account, to_pay_cents: int) -> str:
    """The signed-in pay page, when online payments work (no tokens), for what the
    statement asks: less than the whole balance beside a payment plan, a payment on its
    way or an automatic payment (#760)."""
    try:
        from ledger import go_live, services
        from payments import hub
        from payments.services import online_payments_enabled

        # Not before the portal's first charge: the page takes nothing yet.
        if not online_payments_enabled() or go_live.before_first_charge() is not None:
            return ""
        if to_pay_cents < services.balance(account.lot_id, account=account.pk):
            amount = format_cents(to_pay_cents).lstrip("$").replace(",", "")
            return hub.option_url(account.lot_id, hub.PAY, amount=amount)
        return reverse("pay_online", args=[account.lot_id]) + "?all=1"
    except Exception:
        return ""


def send_monthly_statements(*, year: int, month: int) -> dict[str, int]:
    """Every active account's statement for the month, each at most once."""
    from ledger import collection_holds
    from ledger.models_auto import HoldReason

    term = charge_term()
    accounts = emails = failed = 0
    with system_access("statement emails"):
        rows = list(Account.objects.active().select_related("lot").order_by("lot__number"))
    # A bill is never emailed by itself to an owner in bankruptcy; My account still has
    # it (D-COLLECT-AUTO).
    holds = collection_holds.in_force_map()
    for account in rows:
        hold = holds.get(account.lot_id)
        if hold is not None and hold.reason == HoldReason.BANKRUPTCY:
            continue
        try:
            n = send_for_account(account, year=year, month=month, term=term)
        except Exception:
            logger.warning("ledger.statement_email_account_failed", extra={"count": 1})
            failed += 1
            continue
        if n:
            accounts += 1
            emails += n
    # Owner 2026-12-02: former owners who still owe on their dormant account
    # get the month's statement too (by email here when they chose email
    # notices; on paper from the Collections page otherwise).
    from ledger import former_owners

    try:
        emails += former_owners.email_statements(year=year, month=month)
    except Exception:
        logger.warning("ledger.former_statement_emails_failed", extra={"count": 1})
        failed += 1
    # Owner 2026-12-07: the homes that get statements on paper, and former
    # owners who still owe and chose paper, are mailed from the same run
    # (an owner communication, queued on Paper mail; no approval).
    from comms import services as comms_services

    try:
        comms_services.mail_paper_statements(year=year, month=month)
    except Exception:
        logger.warning("ledger.paper_statements_failed", extra={"count": 1})
        failed += 1
    logger.info("ledger.statement_emails", extra={"accounts": accounts, "emails": emails})
    return {"accounts": accounts, "emails": emails, "failed": failed}
