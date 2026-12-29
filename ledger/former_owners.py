"""Former owners who still owe on their dormant account (owner 2026-12-02).

"The forwarding address should be kept so a statement can be sent to the
address in the future if they don't pay up." A former owner's ownership
account closes at the sale; a balance still due on it is still the former
owners' debt and still collectible (finance.md, collection rules). Here:

* ``due_accounts``: dormant (closed) accounts with a balance due, and the
  owners at the sale (``payee_owners``), never the buyers.
* The monthly statement: emailed with the month's statement run
  (``email_statements``, from ``statement_email.send_monthly_statements``)
  to each former owner with an email who chose email notices (D44);
  everyone else with a mailing address of their own gets a paper statement
  that a board member or the manager sends in one click (the Collections
  page's Former owners list, My items), like the paper statement batch.
  A former owner with neither: My items "Add a mailing address for <name>
  (former owner of <home>) to send their statement" (the person page).
* The delinquency notices (first, second, final) on the collection
  policy's schedule (``collection_policy.steps``, the same rules and the
  same notice period between letters), counted from the oldest open charge
  on that account, one click each: a Paper mail letter to every former
  owner with an address (the official notice, the final one certified when
  its wording is), the account statement as the letter's following pages,
  and a copy by email to those who chose email notices.

Addresses: a former owner's own mailing address for post (the forwarding
address Transfer to new owner keeps), never the sold home
(``community.services.former_owner_address``). The posted letter goes
through the print-and-mail service when it is ready, else waits in Paper
mail to print (``comms.services.send_if_service_ready``).

Who: ``collections.manage`` (board or manager), never on a matter that is
one's own (D65: a former owner of that account, or an owner of the home
today). Records: append-only ``FormerOwnerNotice`` (once per account, kind
and period). Board and finance pages only; the buyers never see any of it.
Audit: ids, counts and kinds only.
"""

from __future__ import annotations

import datetime
import logging
from dataclasses import dataclass, field

from django.conf import settings
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from community.models import Account, ContactProfile, Ownership, Person
from community.rules import rule
from core import pdf
from core.locks import lock
from core.money import format_cents
from core.policy import SYSTEM, can, require
from core.scoping import system_access
from ledger.models import FormerOwnerNotice, LetterKind

logger = logging.getLogger(__name__)

STATEMENT = FormerOwnerNotice.STATEMENT
STATEMENT_EMAIL = FormerOwnerNotice.STATEMENT_EMAIL
STATEMENT_AGAIN = FormerOwnerNotice.STATEMENT_AGAIN
NOTICES = (LetterKind.FIRST, LetterKind.SECOND, LetterKind.FINAL)
STEP_LABELS = {
    STATEMENT: "Send this month's paper statement",
    LetterKind.FIRST: "Send the first notice",
    LetterKind.SECOND: "Send the second notice",
    LetterKind.FINAL: "Send the final notice",
}
POLICY_KEY = {LetterKind.FIRST: "first", LetterKind.SECOND: "second", LetterKind.FINAL: "final"}


class FormerOwnerError(ValueError):
    """A refusal the page shows."""


class StatementJustMade(FormerOwnerError):
    """Another click or run made a paper statement of the account in between."""


# --- Who and where ------------------------------------------------------------------------------


def due_accounts(today: datetime.date | None = None) -> list[Account]:
    """Dormant (closed) ownership accounts with a balance due today."""
    from ledger.services import account_balances

    today = today or timezone.localdate()
    with system_access("former owners: dormant accounts"):
        owed = {pk: cents for pk, cents in account_balances().items() if cents > 0}
        return list(
            Account.objects.filter(pk__in=list(owed), closed_on__isnull=False, closed_on__lte=today)
            .select_related("lot")
            .order_by("lot__number", "pk")
        )


def former_owners(account: Account) -> list[Person]:
    """The owners on the deed at the sale (the ones the account belongs to);
    never anyone on the deed today."""
    from ledger.disbursements import payee_owners

    with system_access("former owners of a dormant account"):
        people = payee_owners(account)
        now = set(
            Ownership.objects.active()
            .filter(lot_id=account.lot_id)
            .values_list("person_id", flat=True)
        )
    return [p for p in people if p.pk not in now]


def notice_emails(person: Person) -> list[str]:
    """Where an emailed statement or notice copy goes: only for someone who
    chose email for official notices (D44) and has an email."""
    from community import services

    with system_access("former owner: notices by email"):
        person = Person.objects.select_related("user").get(pk=person.pk)
        consent = ContactProfile.objects.filter(
            person=person, electronic_notice_consent=True
        ).exists()
        address = services.email_on_file(person)  # none while their login is switched off
    if not consent or not address:
        return []
    return [address, *[e for e in services.notice_emails(person) if e != address]]


def mail_address(person: Person, account: Account) -> str:
    """Their own mailing address for post; "" when they have none. Never the
    home they sold (the 0.58 rule)."""
    from community import services

    return services.former_owner_address(person, account.lot)


# --- Where each account stands ------------------------------------------------------------------


@dataclass
class Standing:
    account: Account
    people: list
    past_due_cents: int
    balance_cents: int
    since: datetime.date | None
    days_past_due: int
    asked_cents: int = 0  # past due and not held at go-live: what a notice may ask for
    asked_days: int = 0  # how long the oldest of it has been past due
    emailed: list = field(default_factory=list)  # [(person, [addresses])]
    posted: list = field(default_factory=list)  # [(person, address)]: every one with an address
    no_address: list = field(default_factory=list)  # neither an address nor email notices
    missed: frozenset = frozenset()  # person ids who get paper though they chose email
    statement_due: bool = False  # someone gets this month's statement on paper
    not_mailed: bool = False  # this month's statement reached somebody neither way
    next_key: str = ""
    next_label: str = ""
    due_on: datetime.date | None = None
    status: str = ""
    bankrupt: bool = False  # sold on hold for a bankruptcy: nobody writes until it is lifted
    with_counsel: bool = False  # their case is with the attorney: nobody writes from here
    later_cents: int = 0  # in a payment plan being kept, not due yet
    plan_words: str = ""
    coming_cents: int = 0  # bank payments on their way

    @property
    def lot(self):
        return self.account.lot

    @property
    def names(self) -> str:
        from community.services import _names

        return _names([p.display_name for p in self.people])

    @property
    def due(self) -> bool:
        return bool(self.next_key and self.due_on and self.due_on <= timezone.localdate())

    @property
    def needs_address(self) -> list:
        """Who to add a mailing address for: a notice is due, and all who hear of it
        get email only."""
        return [p for p, _emails in self.emailed] if self.due and not self.posted else []


def _period(day: datetime.date) -> str:
    return day.strftime("%Y-%m")


def _sent(account: Account) -> dict[str, FormerOwnerNotice]:
    with system_access("former owner notices"):
        rows = FormerOwnerNotice.objects.filter(account=account).order_by("created_at", "id")
        return {(r.kind, r.period): r for r in rows}


def _addressed(row: FormerOwnerNotice) -> set[int]:
    """The people the notice's letter is addressed to."""
    from comms.models import Mailing

    with system_access("former owner statement letters"):
        groups = Mailing.objects.get(pk=row.mailing_id).groups if row.mailing_id else []
    return {person for g in groups for person in g.get("people", [])}


def _letter_stands(row: FormerOwnerNotice | None) -> bool:
    """This month's paper statement was made, and its letter was not marked not sent."""
    from comms.models import MailingEvent, MailingEventKind

    if row is None:
        return False
    with system_access("former owner statement letters"):
        return not (
            row.mailing_id
            and MailingEvent.objects.filter(
                mailing_id=row.mailing_id, kind=MailingEventKind.DISCARDED
            ).exists()
        )


def _on_paper(account: Account, period: str) -> tuple[set[int], set[int]]:
    """The people this month's paper statements of the account are addressed to, in letters
    that stand and in letters marked not sent (never somebody who has one that stands)."""
    with system_access("former owner notices"):
        rows = list(
            FormerOwnerNotice.objects.filter(
                account=account,
                kind__in=(STATEMENT, STATEMENT_AGAIN),
                period=period,
                mailing_id__isnull=False,
            )
        )
    stand: set[int] = set()
    not_sent: set[int] = set()
    for row in rows:
        (stand if _letter_stands(row) else not_sent).update(_addressed(row))
    return stand, not_sent - stand


def _email_missed(account: Account, sent: dict, today: datetime.date) -> frozenset[int]:
    """The people this month's statement email did not reach, whatever paper they got since:
    named on the email's own row, or, when it reached nobody at all, on a row that says
    so (a co-owner's later letter doesn't change it), until a later run's email got to them."""
    month = _period(today)
    mails = [
        row
        for (kind, _p), row in sent.items()
        if kind == STATEMENT_EMAIL and _period(row.sent_on) == month
    ]
    missed = {person for row in mails for person in row.missed or []}
    notes = []
    if (STATEMENT_AGAIN, month) in sent:
        with system_access("former owner notices"):
            notes = list(
                FormerOwnerNotice.objects.filter(
                    account=account, kind=STATEMENT_AGAIN, period=month, mailing_id__isnull=True
                )
            )
    for kept in notes:
        later = [set(row.missed or []) for row in mails if row.created_at > kept.created_at]
        missed |= set(kept.missed or []).intersection(*later)
    return frozenset(missed)


def _with_counsel(account: Account, charges) -> bool:
    """The case about this account, opened before the sale, is with the attorney, or the
    previous manager had handed it over (D169) and some of that balance (``charges``: open
    ones, as (day, cents)) is still owed."""
    from ledger import legal
    from ledger.accounts import case_account_id
    from ledger.models import CarriedCollectionStage, CarriedStage, CollectionCase

    with system_access("former owner standing: case"):
        cases = list(CollectionCase.objects.filter(lot_id=account.lot_id).exclude(state="closed"))
        carried = (
            CarriedCollectionStage.objects.filter(lot_id=account.lot_id, account_id=account.pk)
            .order_by("-id")
            .first()
        )
        if any(case_account_id(c) == account.pk and legal.is_with_counsel(c) for c in cases):
            return True
    return (
        carried is not None
        and carried.stage == CarriedStage.ATTORNEY
        and any(cents > 0 and on <= carried.as_of for on, cents in charges)
    )


def _processing(account: Account) -> int:
    from payments import bank_status

    return max(bank_status.all_processing_cents(account.lot_id, account_id=account.pk), 0)


def _on_its_way(cents: int) -> str:
    return (
        f"A bank payment of {format_cents(cents)} is on its way and will be taken off when it "
        "arrives."
    )


def _what_to_do(s: Standing) -> list[str]:
    """On a statement: what of the balance isn't asked for now, and how to pay the rest."""
    out = [s.plan_words] if s.plan_words else []
    if s.coming_cents:
        out.append(_on_its_way(s.coming_cents))
    if s.balance_cents - s.later_cents - s.coming_cents > 0:
        out.append(_how_to_pay())
    else:
        out.append("There is nothing to pay now.")
    return out


def standing(account: Account, today: datetime.date | None = None) -> Standing:
    """The account's past-due amount, who is told how, and the next step."""
    from ledger import allocation, collection_holds, collection_policy, go_live, payment_plans
    from ledger.services import balance

    today = today or timezone.localdate()
    with system_access("former owner standing"):
        charges, _credit = allocation.open_items_as_of(account.lot_id, today, account=account.pk)
        bal = balance(account.lot_id, account=account.pk)
    late = [(on, cents) for on, cents in charges if cents > 0 and on < today]
    owed = sum(c for _on, c in late)
    since = min(on for on, _c in late) if late else None
    people = former_owners(account)
    s = Standing(account, people, owed, bal, since, (today - since).days if since else 0)
    for person in people:
        emails = notice_emails(person)
        address = mail_address(person, account)
        if emails:
            s.emailed.append((person, emails))
        if address:
            s.posted.append((person, address))
        if not emails and not address:
            s.no_address.append(person)
    sent = _sent(account)
    month = _period(today)
    written, not_sent = _on_paper(account, month)
    failed = _email_missed(account, sent, today)
    # ... and whoever this month's letter was addressed to, once it was marked not
    # sent: an email that reached nobody leaves no row of its own (SIR-3161).
    s.missed = failed | not_sent
    emailed = {p.pk for p, _x in s.emailed} - s.missed
    paper_people = {p.pk for p, _a in s.posted} - emailed - written
    # Once the month's letter is made, only those an email missed still get one (#520).
    stands = _letter_stands(sent.get((STATEMENT, month)))
    s.statement_due = bool(bal > 0 and (paper_people & s.missed if stands else paper_people))
    s.not_mailed = bool(
        bal > 0 and failed & {p.pk for p, _x in s.emailed} - {p.pk for p, _a in s.posted} - written
    )
    if collection_holds.bankrupt(account.pk):
        s.bankrupt, s.status = True, "Former owner: on hold since the sale (bankruptcy)"
        s.statement_due = s.not_mailed = False
        return s
    if _with_counsel(account, charges):
        s.with_counsel, s.status = True, "Former owner: with counsel"
        s.statement_due = s.not_mailed = False
        return s
    s.status = "Former owner: balance due"
    s.coming_cents = _processing(account)
    plan = payment_plans.kept_plan(account.lot_id, account.pk, today)
    if plan is not None:
        # Kept as agreed: no notice, and a statement asks only for what is due.
        s.later_cents, s.plan_words = payment_plans.statement_words(
            account.lot_id, account.pk, today, coming=s.coming_cents
        )
        s.status = "Former owner: payment plan in good standing"
        return s
    # Balances held at go-live get no notice here either (stand-in SIR-4505).
    asked = [(on, cents) for on, cents in late if not go_live.is_held(on, today)]
    s.asked_cents = max(sum(cents for _on, cents in asked) - s.coming_cents, 0)
    s.asked_days = (today - min(on for on, _c in asked)).days if asked else 0
    if owed > 0 and not asked:
        s.status = go_live.paused_words(
            today, go_live.soonest_held(account.lot_id, today, account=account.pk) or since
        )
        return s
    if owed <= 0 or not collection_policy.active():
        return s
    owed = s.asked_cents
    if owed <= 0:
        s.status += " · a bank payment for it is on its way"
        return s
    minimum = rule(collection_policy.MIN_RULE) or 0
    if owed < minimum:
        s.status += f" · below the policy's minimum ({format_cents(minimum)})"
        return s
    # The notices' days start when the go-live grace period ends, as for today's owners.
    since, _let_go = go_live.notices_start(asked, today, minimum)
    days = {st["key"]: st["days"] for st in collection_policy.steps()}
    notice_days = int(rule("collections.notice_days") or 10)
    previous = None
    for kind in NOTICES:
        done = sent.get((kind, ""))
        if done is not None:
            previous = done.sent_on
            s.status = f"Former owner: {LetterKind(kind).label.lower()} sent"
            continue
        step_days = days.get(POLICY_KEY[kind])
        due = since + datetime.timedelta(days=step_days) if step_days is not None else None
        after = previous + datetime.timedelta(days=notice_days) if previous else None
        s.next_key, s.next_label = kind, STEP_LABELS[kind]
        s.due_on = max(d for d in (due, after, since) if d is not None)
        return s
    s.status = "Former owner: final notice sent; the board decides on counsel"
    return s


def standings(today: datetime.date | None = None) -> list[Standing]:
    return [standing(a, today) for a in due_accounts(today)]


def own(user, account: Account) -> bool:
    from core import conflicts

    return conflicts.own_matter(user, account) or conflicts.own_matter(user, account.lot)


def is_own(user, account: Account) -> bool:
    """Whose account it is, also for the sole board member who may act on it (D177)."""
    from core import conflicts

    return conflicts.is_own(user, account) or conflicts.is_own(user, account.lot)


def status_for(user, row: Standing) -> str:
    """The row's status as ``user`` reads it: a bankruptcy isn't shown to its own person."""
    if row.bankrupt and is_own(user, row.account):
        return "Former owner: paused"
    return row.status


def may_act(user, account: Account) -> bool:
    return can(user, "collections.manage") and not own(user, account)


# --- What the letters say -----------------------------------------------------------------------


def _how_to_pay() -> str:
    from ledger.letters import balance_questions
    from payments.services import former_owner_checks

    q = balance_questions()
    if former_owner_checks():
        where = ", ".join(q["remit_lines"])
        return f"Please pay it by check payable to {q['payable_to']}" + (
            f", mailed to {where}." if where else "."
        )
    return "Please contact the board to arrange payment."


def pay_lines(due: int = 1) -> tuple:
    """How to pay, on a former owner's statement that goes by itself (#538)."""
    return (
        *([_how_to_pay()] if due > 0 else []),
        f"If you have already paid, thank you. For any question, contact {_contact()}.",
    )


def _contact() -> str:
    return pdf.letter_contact()


def statement_words(s: Standing, today: datetime.date) -> tuple[str, str]:
    """(subject, body) of the paper statement's cover letter."""
    a = s.account
    subject = f"Statement of your account for {a.lot.street_address}"
    body = "\n\n".join(
        [
            f"Our records show {format_cents(s.balance_cents)} still due on the account from "
            f"your time as owner of {a.lot.street_address} (account {a.number}), as of "
            f"{today:%B} {today.day}, {today.year}. Your statement is enclosed.",
            *_what_to_do(s),
            f"If you have already paid, thank you. For any question, contact {_contact()}.",
        ]
    )
    return subject, body


def notice_words(s: Standing, kind: str) -> tuple[str, str, bool]:
    """(subject, body, certified) of a notice from the board's letter
    templates, filled for the former owners and their dormant account."""
    from community.models import CommunityProfile
    from ledger import letters

    tpl = letters.template(kind)
    profile = CommunityProfile.get()
    days = rule("collections.notice_days") or 10
    names = [p.display_name for p in s.people]
    values = {
        "owner_names": s.names,
        "salutation": " and ".join(names) if len(names) <= 2 else s.names,
        "amount": format_cents(max(s.asked_cents, 0)),
        "days": letters._days_text(int(days)),
        "date": timezone.localdate().strftime("%B %-d, %Y"),
        "account_number": s.account.number,
        "address": s.account.lot.legal_label,
        "contact": pdf.letter_contact(profile),
        "association": profile.legal_name,
    }
    body = letters.fill(tpl.body, values)
    body += (
        f"\n\nThis concerns the account from your time as owner of "
        f"{s.account.lot.street_address}; it closed when the home was sold, and the amount "
        "is still due. Your statement of that account is enclosed."
    )
    subject = letters.fill(tpl.subject, values) if tpl.subject else LetterKind(kind).label
    return subject, body, bool(tpl.certified)


def _statement_args(account: Account, as_of: datetime.date, names: str) -> dict:
    from ledger import payment_plans
    from ledger.services import period_statement

    with system_access("former owner statement"):
        statement = period_statement(
            account.lot_id,
            account.opened_on,
            as_of + datetime.timedelta(days=1),
            account=account.pk,
        )
    coming = _processing(account)
    _later, plan_words = payment_plans.statement_words(
        account.lot_id, account.pk, as_of, coming=coming
    )
    return {
        "name": names,
        "lot": account.lot,
        "account_number": account.number,
        "start": account.opened_on,
        "end": as_of,
        "statement": statement,
        "former": True,
        "totals": True,
        "note": (
            f"The account from your time as owner of {account.lot.street_address}. It closed "
            f"on {account.closed_on:%B} {account.closed_on.day}, {account.closed_on.year}, "
            "when the home was sold; the balance is still due."
            + (f" {plan_words}" if plan_words else "")
            + (f" {_on_its_way(coming)}" if coming else "")
        ),
        "heading": f"Account statement: your former home, {account.lot.street_address}",
    }


def statement_paragraphs(account: Account, as_of: datetime.date, names: str) -> list:
    """The dormant account's statement from its opening through ``as_of``
    (entries after the sale on it included): house style, no envelope
    address (it follows the letter in the same envelope)."""
    from ledger.letters import period_statement_paragraphs

    return period_statement_paragraphs(**_statement_args(account, as_of, names))


def statement_pdf(account: Account, as_of: datetime.date, names: str) -> bytes:
    from ledger.letters import period_statement_pdf

    return period_statement_pdf(**_statement_args(account, as_of, names))


def enclosure_spec(
    account: Account, as_of: datetime.date, people, run: str = "", alone: bool = False
) -> dict:
    """``run``: the monthly run ("2026-12") that made the letter by itself.
    ``alone``: the statement is the letter, not behind a notice (#538)."""
    return {
        "kind": "former_owner_statement",
        "account": account.pk,
        "as_of": as_of.isoformat(),
        "people": [int(p.pk) for p in people],
        **({"run": run} if run else {}),
        **({"alone": True} if alone else {}),
    }


def enclosure_paragraphs(
    spec: dict,
    *,
    to: tuple[str, str] | None = None,
    side=(),
    paper_fee=(),
    certified: bool = False,
):
    """(paragraphs, margin) of the statement a Paper mail letter carries, or, with
    ``to`` (names, address), of the statement that goes by itself (#538)."""
    from community.services import _names
    from ledger import letters, payment_plans
    from ledger.letters import STATEMENT_MARGIN

    try:
        as_of = datetime.date.fromisoformat(spec["as_of"])
        ids = [int(x) for x in spec.get("people") or []]
        account_id = int(spec["account"])
    except (KeyError, TypeError, ValueError):
        return None
    with system_access("paper mail: former owner statement"):
        account = Account.objects.filter(pk=account_id).select_related("lot").first()
        found = dict(Person.objects.filter(pk__in=ids).values_list("pk", "display_name"))
    if account is None or account.closed_on is None:
        return None
    names = _names([found[i] for i in ids if i in found])
    args = _statement_args(account, as_of, names)
    coming = _processing(account)
    later, _words = payment_plans.statement_words(account.lot_id, account.pk, as_of, coming=coming)
    due = max(args["statement"].balance - later - coming, 0)
    if to:
        args |= {
            "heading": f"Statement of your account as of {as_of:%B} {as_of.day}, {as_of.year}",
            "mailed": letters.Mailed(
                *to,
                due=due,
                due_on=as_of,
                pay=pay_lines(due),
                side=tuple(side),
                paper_fee=tuple(paper_fee),
                current=False,
                account=account.number,
                certified=certified,
            ),
        }
    return letters.period_statement_paragraphs(**args), STATEMENT_MARGIN


# --- The monthly statement email ----------------------------------------------------------------


def email_statements(*, year: int, month: int) -> int:
    """With the month's statement run: each dormant account with a balance
    due, once a month, to its former owners who chose email notices.
    Returns the number of emails sent; one that failed goes on paper instead
    (:func:`statement_letters` lists those too)."""
    period = f"{year:04d}-{month:02d}"
    today = timezone.localdate()
    sent_total = 0
    for account in due_accounts(today):
        s = standing(account, today)
        if not s.emailed or s.bankrupt or s.with_counsel:
            continue
        sent, missed = _email_statement(account, s, period, today)
        # Once the emails are on record: a letter that can't be made never has
        # them sent again (#542).
        _paper_instead(account, missed & {p.pk for p, _a in s.posted}, period)
        _note_missed(account, s, missed, today)
        if sent is None:
            continue
        record_event(
            "ledger.former_owner_statement_emailed",
            actor=None,
            target=account,
            metadata={"account_id": account.pk, "period": period, "recipients": sent},
        )
        sent_total += sent
    return sent_total


def _email_statement(
    account: Account, s: Standing, period: str, today: datetime.date
) -> tuple[int | None, frozenset[int]]:
    """(emails sent, or None when none were tried now; the people whom the month's
    email did not reach)."""
    from django.core.mail import EmailMessage

    from core.email import KIND_HEADER
    from core.email import STATEMENT as STATEMENT_KIND
    from core.site_name import short_name

    nobody: frozenset[int] = frozenset()
    body = "\n\n".join(
        [
            f"Our records show {format_cents(s.balance_cents)} still due on the account "
            f"from your time as owner of {account.lot.street_address} "
            f"(account {account.number}).",
            *_what_to_do(s),
            "Your statement is attached (PDF). If you have already paid, thank you. For "
            f"any question, contact {_contact()}.",
            f"-- \n{settings.SITE_NAME}",
        ]
    )
    reached: set[str] = set()
    with transaction.atomic(), system_access("former owner statement email"):
        # One run at a time per account. The notice is written once somebody was
        # reached, so a month nobody was sent can be run again.
        lock("ledger_former_owner_statement", account.pk)
        done = FormerOwnerNotice.objects.filter(
            account=account, kind=STATEMENT_EMAIL, period=period
        ).first()
        if done is not None:
            # An earlier run may have stopped before the letter for whom it missed.
            this_month = _period(done.sent_on) == _period(today)
            return None, frozenset(done.missed) if this_month else nobody
        # Whoever's statement went on paper this month gets no email too (#527).
        on_paper = _posted_to(account, _period(today))
        emailed = [(p, emails) for p, emails in s.emailed if p.pk not in on_paper]
        addresses = sorted({e for _p, emails in emailed for e in emails})
        if not addresses:
            return None, nobody
        try:
            data = statement_pdf(account, today, s.names)
        except Exception:
            logger.warning("ledger.former_statement_pdf_failed", extra={"count": 1})
            return None, nobody
        for address in addresses:
            message = EmailMessage(
                f"[{short_name()}] Statement of your account for {account.lot.street_address}",
                body,
                None,
                [address],
                headers={KIND_HEADER: STATEMENT_KIND},
            )
            message.attach(f"statement-{period}.pdf", data, "application/pdf")
            try:
                message.send()
                reached.add(address)
            except Exception:
                logger.warning("ledger.former_statement_email_failed", extra={"count": 1})
        missed = frozenset(p.pk for p, emails in emailed if not reached & set(emails))
        if reached:
            FormerOwnerNotice.objects.create(
                account=account,
                kind=STATEMENT_EMAIL,
                period=period,
                amount_cents=s.balance_cents,
                emailed=len(reached),
                missed=sorted(missed),
            )
    return len(reached), missed


def _paper_instead(account: Account, missed: frozenset[int], run: str) -> None:
    """The month's statement on paper for the people its email did not reach,
    once, also when a co-owner's letter was already made (#520); one that can't
    be made now is made by the next run (#527). A letter the board marked not
    sent is made again only by hand."""
    for last_try in (False, True):
        written, not_sent = _on_paper(account, _period(timezone.localdate()))
        missed = frozenset(missed - written - not_sent)
        if not missed:
            return
        try:
            with transaction.atomic():
                take_step(account, STATEMENT, actor=SYSTEM, missed=missed, run=run)
        except StatementJustMade:
            # Somebody's click made one meanwhile, before the emails' result was known to
            # it: whoever it left out gets theirs now (#553).
            if not last_try:
                continue
        except Exception as exc:
            logger.warning(
                "ledger.former_statement_not_mailed", extra={"exc_type": type(exc).__name__}
            )
        return


def _note_missed(account: Account, s: Standing, missed: frozenset[int], today) -> None:
    """Keep who got this month's statement neither by email nor on paper, unless the
    month's rows say so already: My items says so (#520)."""
    month = _period(today)
    with transaction.atomic(), system_access("former owner statement not mailed"):
        lock("ledger_former_owner_statement", account.pk)
        written, not_sent = _on_paper(account, month)
        sent = _sent(account)
        left = missed - written - not_sent - _email_missed(account, sent, today)
        if not left:
            return
        last = sent.get((STATEMENT_AGAIN, month))
        FormerOwnerNotice.objects.create(
            account=account,
            kind=STATEMENT_AGAIN,
            period=month,
            attempt=last.attempt + 1 if last is not None else 0,
            amount_cents=s.balance_cents,
            missed=sorted(missed - written - not_sent),
        )


def _posted_to(account: Account, period: str) -> set[int]:
    """The people this month's paper statements of the account are addressed to:
    nobody once the letter was marked not sent."""
    return _on_paper(account, period)[0]


# --- One click: the paper statement or the next notice ------------------------------------------


@dataclass
class StepResult:
    kind: str
    mailing_id: int | None = None
    emailed: int = 0
    outcome: str = ""  # comms.services.send_if_service_ready's outcome
    service: dict = field(default_factory=dict)
    not_reached: list = field(default_factory=list)


def take_step(
    account: Account,
    step: str,
    *,
    actor,
    request=None,
    missed: frozenset[int] = frozenset(),
    run: str = "",
) -> StepResult:
    """Send the account's paper statement for this month, or its next due
    notice: the step the person clicked must still be due. ``missed``: people whose
    statement email failed this month, who get the paper statement instead. ``run``:
    the monthly run that makes it by itself."""
    from comms import papermail
    from community.services import _address_key, _names
    from core import conflicts

    require(actor, "collections.manage")
    for matter in (account, account.lot):
        conflicts.refuse(
            actor,
            matter,
            area="collection",
            action=f"former_owner_{step}",
            request=request,
            error=FormerOwnerError,
        )
    today = timezone.localdate()
    if account.closed_on is None:
        raise FormerOwnerError("This account is not a former owner's.")
    s = standing(account, today)
    if s.balance_cents <= 0:
        raise FormerOwnerError("Nothing is due on this account any more.")
    if s.bankrupt:
        raise FormerOwnerError("This account is on hold for a bankruptcy. The board lifts it.")
    kept_as = step
    if step == STATEMENT:
        written = _posted_to(account, _period(today))
        before = _sent(account).get((STATEMENT, _period(today)))
        # The month's letter to a co-owner went out before this email failed: one more
        # letter, only for whom the email missed (#520).
        if before is not None if missed else _letter_stands(before):
            kept_as = STATEMENT_AGAIN
            to = (missed or s.missed) - written
        else:
            to = {p.pk for p, _a in s.posted} - written
            to -= {p.pk for p, _e in s.emailed} - missed - s.missed
        posted = [(p, a) for p, a in s.posted if p.pk in to]
        if not posted or not (missed or s.statement_due):
            raise FormerOwnerError("This month's statement is sent, or nobody gets it on paper.")
        subject, body = statement_words(s, today)
        certified, period, email_to = False, _period(today), []
        attempt = 0  # settled under the lock below
    elif step in NOTICES:
        if step != s.next_key:
            raise FormerOwnerError("That step is no longer this account's next step; reload.")
        if not s.due:
            raise FormerOwnerError(f"That step is due on {s.due_on:%B %-d, %Y}, not yet.")
        posted = list(s.posted)
        subject, body, certified = notice_words(s, step)
        period, attempt = "", 0
        email_to = sorted({e for _p, emails in s.emailed for e in emails})
        if not posted:
            # The posted letter is the official notice and the email a copy: without an
            # address the step stays due (never counted as sent).
            raise FormerOwnerError(
                "No former owner of this account has a mailing address, and this notice must be "
                "mailed: add their mailing address on their person page first."
            )
    else:
        raise FormerOwnerError("Unknown step.")
    if posted and not can(actor, "mail.print"):
        raise FormerOwnerError("Preparing the letter needs Paper mail access.")
    groups: dict[str, dict] = {}
    for person, address in posted:
        g = groups.setdefault(
            _address_key(address),
            {"lot": account.lot, "people": [], "names": [], "address": address, "fixed": True},
        )
        g["people"].append(person.pk)
        g["names"].append(person.display_name)
    for g in groups.values():
        g["owner_names"] = _names(g["names"])
    mailing_id = None
    try:
        with transaction.atomic():
            if step == STATEMENT:
                # A double click, or a click during the monthly run: one letter.
                lock("ledger_former_owner_statement", account.pk)
                last = _sent(account).get((kept_as, period))
                if (kept_as == STATEMENT and _letter_stands(last)) or (
                    _posted_to(account, period) & {p.pk for p, _a in posted}
                ):
                    raise StatementJustMade("That was sent already.")
                attempt = last.attempt + 1 if last is not None else 0
            if groups:
                mailing = papermail.create_mailing(
                    actor=actor,
                    defaults=papermail.source_defaults(),
                    subject=subject,
                    body=body,
                    lot_id=account.lot_id,
                    groups=list(groups.values()),
                    request=request,
                    enclosure=enclosure_spec(
                        account, today, s.people, run, alone=step == STATEMENT
                    ),
                    certified=certified,
                )
                mailing_id = mailing.pk
            with system_access("former owner notice"):
                FormerOwnerNotice.objects.create(
                    account=account,
                    kind=kept_as,
                    period=period,
                    attempt=attempt,
                    amount_cents=s.balance_cents if step == STATEMENT else s.asked_cents,
                    emailed=len(email_to),
                    mailing_id=mailing_id,
                    created_by=None if actor is SYSTEM else actor,
                )
    except IntegrityError as exc:
        raise FormerOwnerError("That was sent already.") from exc
    except papermail.PaperMailError as exc:
        raise FormerOwnerError(str(exc)) from exc
    result = StepResult(step, mailing_id=mailing_id, not_reached=list(s.no_address))
    if email_to:
        result.emailed = _email_notice(account, subject, body, email_to, s)
    if mailing_id is not None and actor is not SYSTEM:
        from comms import services as comms

        result.outcome, result.service = comms.send_if_service_ready(
            mailing_id, actor=actor, request=request
        )
    record_event(
        "ledger.former_owner_notice",
        actor=None if actor is SYSTEM else actor,
        request=request,
        target=account,
        metadata={
            "account_id": account.pk,
            "kind": step,
            "mailing_id": mailing_id,
            "emailed": result.emailed,
            "letters": len(groups),
            "post": result.outcome,
        },
    )
    return result


def mail_statements(*, year: int, month: int) -> int:
    """With the month's statement run (owner 2026-12-07): each dormant
    account with a balance due whose former owners get it on paper is mailed
    its statement automatically, once a month (the same step as the
    Collections page, as the portal). Returns the number of letters made."""
    today = timezone.localdate()
    made = 0
    for account in due_accounts(today):
        s = standing(account, today)
        # A letter the board marked not sent is made again only by hand.
        if not s.statement_due or (STATEMENT, _period(today)) in _sent(account):
            continue
        try:
            result = take_step(account, STATEMENT, actor=SYSTEM, run=f"{year:04d}-{month:02d}")
        except FormerOwnerError:
            continue  # sent already this month, or nobody has an address
        made += bool(result.mailing_id)
    return made


def statement_letters(run: str = "") -> list[tuple[int, list[int], int]]:
    """(lot id, person ids, mailing id) of each paper statement the portal made this
    month by itself, also one an earlier run made and could not record (SIR-6357).
    ``run``: only those of that monthly run, and older letters that name none."""
    from comms import papermail
    from comms.models import Mailing

    def made_by(m) -> str:
        return ((m.shared_values or {}).get(papermail.ENCLOSURE) or {}).get("run", "")

    with system_access("former owner statement letters"):
        rows = dict(
            FormerOwnerNotice.objects.filter(
                kind__in=(STATEMENT, STATEMENT_AGAIN),
                period=_period(timezone.localdate()),
                mailing_id__isnull=False,
                created_by__isnull=True,
            ).values_list("mailing_id", "account__lot_id")
        )
        mailings = Mailing.objects.filter(pk__in=rows).order_by("pk")
        return [
            (rows[m.pk], [person for g in m.groups for person in g.get("people", [])], m.pk)
            for m in mailings
            if not run or made_by(m) in ("", run)
        ]


def _email_notice(account, subject, body, addresses, s: Standing) -> int:
    """The notice's copy by email (the posted letter stays the official
    notice), the statement attached; mail kind ``notice`` for bounces (D74)."""
    from django.core.mail import EmailMessage

    from core.email import NOTICE, mail_kind

    data = statement_pdf(account, timezone.localdate(), s.names)
    sent = 0
    for address in addresses:
        message = EmailMessage(
            f"{settings.SITE_NAME}: {subject}",
            f"Dear {s.names},\n\n{body}\n\n-- \n{settings.SITE_NAME}",
            to=[address],
        )
        message.attach("statement.pdf", data, "application/pdf")
        try:
            with mail_kind(NOTICE):
                message.send()
            sent += 1
        except Exception:
            logger.warning("ledger.former_notice_email_failed", extra={"count": 1})
    return sent


# --- A refund check to former owners (0.89.0) ----------------------------------------------------


def refund_words(account: Account, check, names: str) -> tuple[str, str]:
    """(subject, body) telling former owners their refund check is on its
    way: the amount, the check's number and date, the home. Never a card or
    bank number, never the address it was mailed to."""
    home = account.lot.street_address or account.lot.label
    subject = f"Your refund for your former home {home}"
    body = (
        f"The association sent you a refund of {format_cents(check.amount_cents)}: the credit "
        f"left on the account of your former home, {home}, after the sale.\n\n"
        f"It was paid by check #{check.number}, dated {check.issued_on:%B %-d, %Y}, made out "
        f"to {check.payee_name} and mailed to the address the association has for you. "
        f"If it has not arrived within two weeks, or your address has changed, please "
        f"contact {_contact()}."
    )
    return subject, body


def tell_refund(account: Account, check, *, request=None) -> dict:
    """0.89.0: a refund check to a dormant account's former owners
    (``ledger.disbursements.issue_checks``) is emailed to those who chose
    email for notices and have an address (``notice_emails``, D183). The
    others get no separate letter (owner 2026-12-09): the check itself is
    mailed to them and its memo and stub say what it is
    (``disbursements.refund_memo``). Called inside the check's transaction;
    the email goes after it commits."""
    from comms.notify import send_now
    from community.services import _names
    from core.site_name import short_name

    people = former_owners(account)
    out = {"emailed": 0, "by_check_only": 0}
    if not people:
        return out
    names = _names([p.display_name for p in people])
    subject, body = refund_words(account, check, names)
    emails: list[str] = []
    for person in people:
        addresses = notice_emails(person)
        if addresses:
            emails.extend(a for a in addresses if a not in emails)
        else:
            out["by_check_only"] += 1
    if emails:
        send_now(
            emails,
            subject=f"[{short_name()}] {subject}"[:200],
            body=f"Dear {names},\n\n{body}\n\n-- \n{settings.SITE_NAME}",
        )
        out["emailed"] = len(emails)
    record_event(
        "ledger.former_owner_refund_told",
        request=request,
        target=account,
        metadata={
            "account_id": account.pk,
            "check_id": check.pk,
            "emailed": out["emailed"],
            "by_check_only": out["by_check_only"],
        },
    )
    return out


# --- My items -----------------------------------------------------------------------------------


def my_items(user, today: datetime.date | None = None) -> list:
    """For collections.manage, never on one's own matter: a due step on a
    former owner's account, and "Add a mailing address for <name> (former
    owner of <home>) to send their statement"."""
    from core.dates import short_date
    from core.my_items import Item

    if not can(user, "collections.manage"):
        return []
    today = today or timezone.localdate()
    out = []
    for s in standings(today):
        if own(user, s.account) or s.bankrupt or s.with_counsel:
            continue
        url = reverse("collections") + f"#account-{s.account.pk}"
        home = s.lot.street_address
        # An email copy alone is no notice: one that is due waits for the address of
        # those who get theirs by email (SIR-6356).
        for person in s.needs_address:
            out.append(
                Item(
                    "Collections",
                    f"Add a mailing address for {person.display_name} (former owner of {home}) "
                    "to send their notice",
                    f"{s.next_label} is due and must be mailed; they have no mailing address. "
                    "Never the home they sold.",
                    reverse("person_detail", args=[person.pk]) + "#contact",
                    "warning",
                )
            )
        for person in s.no_address:
            out.append(
                Item(
                    "Collections",
                    f"Add a mailing address for {person.display_name} (former owner of {home}) "
                    "to send their statement",
                    f"{format_cents(s.balance_cents)} still due on their old account; they have "
                    "no mailing address and no email notices. Never the home they sold.",
                    reverse("person_detail", args=[person.pk]) + "#contact",
                    "warning",
                )
            )
        if s.not_mailed:
            out.append(
                Item(
                    "Collections",
                    f"A statement did not reach a former owner of {home}",
                    "This month's email failed and no letter could be made. Check their email "
                    "and mailing address; next month's statement uses them.",
                    url,
                    "warning",
                )
            )
        if s.statement_due:
            out.append(
                Item(
                    "Collections",
                    f"Send this month's statement to the former owners of {home}",
                    f"{format_cents(s.balance_cents)} still due on their old account",
                    url,
                    "warning",
                )
            )
        if s.due and s.posted:
            out.append(
                Item(
                    "Collections",
                    f"{s.next_label} to the former owners of {home}",
                    f"{format_cents(s.asked_cents)} past due {s.asked_days} days; due "
                    f"{short_date(s.due_on)} under the collection policy",
                    url,
                    "danger" if s.due_on < today else "warning",
                    s.due_on,
                )
            )
    return out
