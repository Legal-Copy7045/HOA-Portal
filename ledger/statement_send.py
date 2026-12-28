"""Send one home's statement now (owner 2026-12-02: "The board should be
able to send (mail / email) a statement to an individual house").

On the board's home account page, "Send statement" (``lot_statement_send``):

* **How**: *As each owner chose* (the default), *Email* or *Mail*.
* **Which statement**: today's (the current account's statement, the same
  PDF the monthly statement email attaches), or a past month (that month's
  statement of the current account: the balance on its first day, the
  month's entries and the balance at its end, as "Statement for...").
* **Who**: exactly the people the monthly runs reach, so the two never
  differ. Email goes to ``statement_email.recipients`` (owners on the deed
  and authorized or view-only contacts with an active login whose one
  delivery choice is not mail while statements are mailed, D183). Mail goes
  to the owners on the deed, one letter per postal address: everyone on the deed for *Mail*
  (``paper_mail_groups(everyone=True)``), and for *As each owner chose* only
  those the paper statement batch picks (``paper_statement_groups``: no
  statement email: no login, or mail chosen for notices, statements and
  letters, D183). Former owners, tenants and other homes'
  people never.
* **Mail**: the statement itself as a Paper mail letter, addressed (#538; made
  again from ids whenever it prints). Sent at once through the print-and-mail
  service when it is ready (``comms.services.send_if_service_ready``: test
  mode mails nothing, a live key is refused on the test system); otherwise
  it waits in Paper mail to print and mail by hand.
* A confirm page shows who gets it and how, the service and its estimated
  cost; nothing is sent by looking. A second send for the same home within
  ``RECENT_MINUTES`` asks "Send again?" first.

Who: ``statements.send`` (board and manager: a routine send, never a
decision), and ``mail.print`` for letters; never on one's own home (D65:
another board member sends it; the owner sees their own statement on My
account). Record: append-only ``StatementSend`` (counts and ids), shown on
the home's account page. Audit ``ledger.statement_sent``: ids and counts.
Emails go through the normal backend, so the test system's routing to the
Testers list (comms/testmail.py, D163) applies.

D202: the same send carries a home's yearly summary (``s2025``, from the
board's Yearly summary page): the current owners' part of that year only
(``yearly_summary.current_era``), never a former owner's, to the same people
by the same delivery rules.
"""

from __future__ import annotations

import calendar
import datetime
import logging
import re
from dataclasses import dataclass, field

from django.conf import settings
from django.core.mail import EmailMessage, get_connection
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from community.models import Account, AccountContact, ContactKind, Ownership, Person
from core.money import format_cents
from core.policy import SYSTEM, can, require
from core.scoping import system_access
from ledger.models import StatementSend

logger = logging.getLogger(__name__)

EMAIL, MAIL, CHOSEN = StatementSend.EMAIL, StatementSend.MAIL, StatementSend.CHOSEN
CURRENT = StatementSend.CURRENT
CHANNEL_LABELS = dict(StatementSend.CHANNELS)
RECENT_MINUTES = 10
MONTHS_BACK = 12
ENCLOSURE_KIND = "home_statement"


class StatementSendError(ValueError):
    """A refusal the page shows."""


class SentRecently(StatementSendError):
    """The home's statement was sent a few minutes ago: ask "Send again?"."""


def _long(day: datetime.date) -> str:
    return f"{day:%B} {day.day}, {day.year}"


def _month_end(year: int, month: int) -> datetime.date:
    return datetime.date(year, month, calendar.monthrange(year, month)[1])


# --- Which account and which statement ----------------------------------------------------


def current_account(lot) -> Account | None:
    """Today's owners' account of the home (never a former owner's, nor a
    buyer's before a sale recorded ahead takes effect: CodeRabbit sweep)."""
    from ledger.accounts import current_account_id

    with system_access("statement send: current account"):
        account_id = current_account_id(lot.pk)
        return Account.objects.filter(pk=account_id).first() if account_id else None


def periods(account: Account, today: datetime.date | None = None) -> list[tuple[str, str]]:
    """The statements offered: today's, then the past month-ends of this
    account (newest first, at most a year back)."""
    today = today or timezone.localdate()
    out = [(CURRENT, f"Current, as of today ({_long(today)})")]
    year, month = today.year, today.month
    for _ in range(MONTHS_BACK):
        month -= 1
        if month == 0:
            year, month = year - 1, 12
        end = _month_end(year, month)
        if end < account.opened_on:
            break
        out.append((f"{year:04d}-{month:02d}", f"{end:%B %Y} (to {_long(end)})"))
    return out


_SUMMARY_KEY = re.compile(r"s(\d{4})")


def summary_year(key: str) -> int | None:
    """The year of a yearly summary key (``s2025``, D202); None otherwise."""
    found = _SUMMARY_KEY.fullmatch(key or "")
    return int(found.group(1)) if found else None


def _summary_as_of(account: Account, year: int, today: datetime.date) -> datetime.date:
    """The last day a summary of ``year`` covers; StatementSendError when the
    current owners had no time in it."""
    if year > today.year or year < account.opened_on.year:
        raise StatementSendError(
            "The current owners had no time with the home in that year. Download the "
            "summary instead."
        )
    return min(datetime.date(year, 12, 31), today)


def offered(account: Account, key: str = "") -> list[tuple[str, str]]:
    """The send page's choices: ``periods``, with a "Statement for..."
    period or a yearly summary first when one was asked for."""
    out = periods(account)
    if summary_year(key or "") is not None:
        out.insert(0, (key, f"Yearly summary for {summary_year(key)}"))
    elif _custom_period(key or "") is not None:
        out.insert(0, (key, "Statement" + period_label(key)))
    return out


def custom_key(data) -> str:
    """The key of a "Statement for..." period (owner 2026-12-04: send it as
    well as download it): ``y2025`` a calendar year, ``f2025`` a fiscal
    year, ``r20250101-20250630`` a date range. StatementSendError when the
    form cannot be read."""
    from ledger import period_statements

    try:
        asked = period_statements.parse(data)
    except period_statements.PeriodError as exc:
        raise StatementSendError(str(exc)) from None
    kind = (data.get("period") or "").strip()
    if kind == "year":
        return f"y{asked.start.year:04d}"
    if kind == "fiscal":
        return f"f{asked.start.year:04d}"
    return f"r{asked.start:%Y%m%d}-{asked.end:%Y%m%d}"


_CUSTOM_KEY = re.compile(r"[yf]\d{4}|r\d{8}-\d{8}")


def _custom_period(key: str):
    """The asked-for Period of a custom key; None when it is not one."""
    from ledger import period_statements

    if not _CUSTOM_KEY.fullmatch(key or ""):
        return None
    try:
        if key[:1] == "y" and len(key) == 5:
            return period_statements.parse({"period": "year", "year": key[1:]})
        if key[:1] == "f" and len(key) == 5:
            return period_statements.parse({"period": "fiscal", "year": key[1:]})
        if key[:1] == "r" and len(key) == 18 and key[9] == "-":
            start = datetime.datetime.strptime(key[1:9], "%Y%m%d").date()
            end = datetime.datetime.strptime(key[10:], "%Y%m%d").date()
            return period_statements.parse(
                {"period": "range", "from": start.isoformat(), "to": end.isoformat()}
            )
    except (ValueError, period_statements.PeriodError):
        return None
    return None


def _period_words(period) -> str:
    """'for 2025', 'for fiscal year 2025 (Jul 2025 to Jun 2026)', 'for Jan 1, 2025 to ...'."""
    label = period.label
    if label.startswith("Year "):
        return f"for {label[5:]}"
    if label.startswith("Fiscal year"):
        return f"for f{label[1:]}"
    return f"from {label}"


def _key_period(account: Account, key: str, today: datetime.date | None = None):
    """The Period a non-current key covers, only the part within this
    account (from its opening) and never after today; StatementSendError
    otherwise."""
    from ledger import period_statements

    custom = _custom_period(key)
    if custom is not None:
        try:
            period = period_statements.clamp(custom, account.opened_on, account.closed_on)
        except period_statements.PeriodError as exc:
            raise StatementSendError(str(exc)) from None
        if today is not None and period.end > today:
            period = period_statements.Period(period.start, today, period.label)
        return period
    return _month_period(account, key)


def read_period(
    account: Account, key: str, today: datetime.date | None = None, *, any_month: bool = False
):
    """(key, as_of, label) of an offered period or a "Statement for..."
    period; StatementSendError otherwise. ``any_month``: also any past month
    of the account beyond the offered year (the system's mailed fallback,
    ``fallback_period``)."""
    today = today or timezone.localdate()
    key = (key or CURRENT).strip()
    year = summary_year(key)
    if year is not None:
        return key, _summary_as_of(account, year, today), f"yearly summary for {year}"
    custom = _custom_period(key)
    if custom is not None:
        period = _key_period(account, key, today)
        if (period.start, period.end) != (custom.start, custom.end):
            # Only part of it is this account's (bought since) or past.
            return key, period.end, f"from {period.start:%b %-d, %Y} to {period.end:%b %-d, %Y}"
        return key, period.end, _period_words(custom)
    offered = dict(periods(account, today))
    if any_month and key not in offered and key == fallback_period(account, key, today):
        offered[key] = key
    if key not in offered:
        raise StatementSendError("Choose today's statement or one of the past months listed.")
    if key == CURRENT:
        return key, today, f"as of {_long(today)}"
    year, month = (int(x) for x in key.split("-"))
    end = _month_end(year, month)
    return key, end, f"for {end:%B %Y}"


def period_label(key: str) -> str:
    """' for March 2026', ' for 2025' and so on; '' for today's."""
    if not key or key == CURRENT:
        return ""
    if summary_year(key) is not None:
        return f" (yearly summary for {summary_year(key)})"
    custom = _custom_period(key)
    if custom is not None:
        return " " + _period_words(custom)
    try:
        return f" for {_month_end(*map(int, key.split('-'))):%B %Y}"
    except ValueError:
        return ""


_MONTH_KEY = re.compile(r"(\d{4})-(\d{2})")


def fallback_period(account: Account, key: str, today: datetime.date | None = None) -> str:
    """The statement mailed when a month's statement email failed (D-NOLOGIN,
    Aikido PR 224): that month when it is a past month of ``account``
    (from its opening, before its closing), else today's statement of the
    account."""
    today = today or timezone.localdate()
    found = _MONTH_KEY.fullmatch(key or "")
    if not found or not 1 <= int(found.group(2)) <= 12:
        return CURRENT
    year, month = int(found.group(1)), int(found.group(2))
    end = _month_end(year, month)
    if end >= today or end < account.opened_on:
        return CURRENT
    if account.closed_on is not None and datetime.date(year, month, 1) >= account.closed_on:
        return CURRENT
    return f"{year:04d}-{month:02d}"


def _owner_names(lot_id: int) -> str:
    from community.services import _names

    with system_access("statement send: owner names"):
        names = list(
            Person.objects.filter(
                pk__in=Ownership.objects.active().filter(lot_id=lot_id).values("person_id")
            )
            .order_by("display_name")
            .values_list("display_name", flat=True)
        )
    return _names(names)


def _account_owner_ids(account: Account, on: datetime.date) -> list[int]:
    """The owners on ``account``'s deed on ``on`` (all who were ever on it
    when nobody was that day), by name: the people a statement is for."""
    with system_access("statement send: the account's owners"):
        rows = Ownership.objects.filter(account_id=account.pk)
        ids = list(rows.active(on).values_list("person_id", flat=True)) or list(
            rows.values_list("person_id", flat=True)
        )
        return list(
            Person.objects.filter(pk__in=ids)
            .order_by("display_name", "pk")
            .values_list("pk", flat=True)
        )


def _names_of(ids) -> str:
    from community.services import _names

    with system_access("statement send: owner names"):
        found = dict(Person.objects.filter(pk__in=ids).values_list("pk", "display_name"))
    return _names([found[i] for i in ids if i in found])


def _month_period(account: Account, key: str):
    from ledger import period_statements

    year, month = (int(x) for x in key.split("-"))
    start = max(datetime.date(year, month, 1), account.opened_on)
    end = _month_end(year, month)
    return period_statements.Period(start, end, f"{end:%B %Y}")


def statement_pdf(account: Account, key: str) -> bytes:
    """The emailed PDF: today's is exactly the monthly statement email's
    attachment (``services.statement_pdf``); a past month is that month's
    statement of the account."""
    from ledger import period_statements, services

    if key == CURRENT:
        return services.statement_pdf(account.lot)
    if summary_year(key) is not None:
        from ledger import letters

        return letters.yearly_summary_pdf(_summary(account, key), name=_owner_names(account.lot_id))
    return period_statements.pdf(
        lot=account.lot,
        account=account,
        name=_owner_names(account.lot_id),
        period=_key_period(account, key),
        clipped_from=_custom_period(key),  # "covers only..." when cut to the account or today
    )


def _summary(account: Account, key: str, today: datetime.date | None = None):
    """The current owners' part of the key's year (D202)."""
    from ledger import yearly_summary

    return yearly_summary.current_era(account.lot, account, summary_year(key), today=today)


def enclosure_spec(account: Account, key: str, as_of: datetime.date) -> dict:
    """Ids only. ``people``: the account's owners as at the send (review
    BUG-004), so a letter printed after a sale still names them."""
    return {
        "kind": ENCLOSURE_KIND,
        "account": int(account.pk),
        "period": key,
        "as_of": as_of.isoformat(),
        "people": _account_owner_ids(account, as_of),
        "alone": True,  # no letter before it (#538)
        # What is due is that of the day it goes, also on a past period's statement.
        "due_on": timezone.localdate().isoformat(),
    }


def enclosure_paragraphs(
    spec: dict,
    *,
    to: tuple[str, str] | None = None,
    side=(),
    paper_fee=(),
    pay_code: bool = False,
    certified: bool = False,
):
    """(paragraphs, margin) of the statement a mailed letter carries, made
    again from its ids. No envelope address: only the letter's first page
    sits in the window. Today's statement is the account statement as of the
    day it was sent; a past month, or an account closed since (the home was
    sold), is the period statement of that account only. ``to`` (names, address):
    the statement goes by itself, addressed, with ``side`` lines beside the
    address and the ``paper_fee`` lines in its box. ``pay_code``: the copy that is
    mailed, the only one that gets a new pay code (D-PAY-CODE); a yearly summary
    asks for no payment and never has one."""
    from ledger import letters, period_statements

    try:
        account_id = int(spec["account"])
        key = str(spec.get("period") or CURRENT)
        as_of = datetime.date.fromisoformat(spec["as_of"])
        people = [int(x) for x in spec.get("people") or []]
        due_on = max(as_of, datetime.date.fromisoformat(spec.get("due_on") or spec["as_of"]))
    except (KeyError, TypeError, ValueError):
        return None
    with system_access("paper mail: one home's statement"):
        account = Account.objects.filter(pk=account_id).select_related("lot").first()
    if account is None:
        return None
    # The owners as at the send (review BUG-004); a letter prepared before
    # 0.64.0 has none stored: the account's own owners then, never the
    # home's owners at print time.
    names = _names_of(people or _account_owner_ids(account, as_of))
    # The account open today, also while a sale recorded ahead already gives it
    # an end date (release 0.158 review BUG-004).
    current = current_account(account.lot)
    ours = current is not None and current.pk == account.pk
    if summary_year(key) is not None:
        # The summary as of the day it was sent (later entries never change it).
        mailed = to and letters.Mailed(
            *to,
            side=tuple(side),
            paper_fee=tuple(paper_fee),
            current=ours,
            account=account.number,
            certified=certified,
        )
        return letters.yearly_summary_paragraphs(
            _summary(account, key, today=as_of), name=names, mailed=mailed or None
        ), letters.STATEMENT_MARGIN
    if key == CURRENT and ours and to:
        paras, _amount = letters.statement_paragraphs(
            account.lot,
            as_of=as_of,
            recipient=to,
            mailed=True,
            account=account.pk,
            paper_fee=tuple(paper_fee),
            pay_code=pay_code,
            side=tuple(side),
            certified=certified,
        )
        return paras, letters.STATEMENT_MARGIN
    if key == CURRENT and ours:
        paras, _amount = letters.statement_paragraphs(
            account.lot, as_of=as_of, recipient=(names, ""), pay_code=pay_code
        )
        paras = [p for p in paras if p[0] != "address"]
        return paras, letters.STATEMENT_MARGIN
    if key == CURRENT:
        period = period_statements.Period(account.opened_on, as_of, f"as of {_long(as_of)}")
    else:
        try:
            period = _key_period(account, key, as_of)
        except StatementSendError:
            return None
    with system_access("paper mail: one home's statement"):
        statement = period_statements.statement(account.lot_id, account.pk, period)
        whole = period_statements.Period(account.opened_on, max(due_on, account.opened_on), "")
        due = period_statements.statement(account.lot_id, account.pk, whole).balance if to else 0
    qr = letters.statement_qr(account.lot, account.pk, pay_code=pay_code) if ours else None
    mailed = to and letters.Mailed(
        *to,
        due=due,
        due_on=due_on,
        qr=qr,
        pay=letters.pay_lines(account.number, qr=qr is not None) if ours else former_pay_lines(),
        side=tuple(side),
        paper_fee=tuple(paper_fee),
        current=ours,
        account=account.number,
        certified=certified,
    )
    paras = letters.period_statement_paragraphs(
        name=names,
        lot=account.lot,
        account_number=account.number,
        start=period.start,
        end=period.end,
        statement=statement,
        totals=True,
        mailed=mailed or None,
    )
    if qr is not None and not to:  # behind a covering letter
        paras += [("subheading", "How to pay"), ("qr", qr)]
    return paras, letters.STATEMENT_MARGIN


def former_pay_lines() -> tuple:
    from ledger import former_owners

    return former_owners.pay_lines()


# --- Who gets it --------------------------------------------------------------------------


@dataclass
class Plan:
    lot: object
    account: Account
    channel: str
    period: str
    as_of: datetime.date
    period_label: str
    emails: list = field(default_factory=list)  # [{"email", "name"}]
    letters: list = field(default_factory=list)  # paper_mail_groups rows
    left_out: list = field(default_factory=list)  # names reached neither way
    service: dict = field(default_factory=dict)
    recent: StatementSend | None = None

    @property
    def channel_label(self) -> str:
        return CHANNEL_LABELS[self.channel]

    @property
    def nobody(self) -> bool:
        return not self.emails and not self.letters

    @property
    def emailed_names(self) -> str:
        from community.services import _names

        return _names(sorted({r["name"] for r in self.emails}))


def _people(account: Account) -> dict[int, str]:
    """Everyone who may see the account today: owners on the deed and
    authorized or view-only contacts (id -> name)."""
    with system_access("statement send: account people"):
        ids = set(
            Ownership.objects.active()
            .filter(lot_id=account.lot_id)
            .values_list("person_id", flat=True)
        )
        ids |= set(
            AccountContact.objects.active()
            .filter(account=account, kind__in=[ContactKind.AUTHORIZED, ContactKind.VIEW_ONLY])
            .values_list("person_id", flat=True)
        )
        return dict(Person.objects.filter(pk__in=ids).values_list("pk", "display_name"))


def email_recipients(account: Account) -> list[dict]:
    """The monthly statement email's recipients (``statement_email.recipients``),
    each with the name of the person it belongs to and whether they have a
    login."""
    from ledger import statement_email

    found = statement_email.recipients(account)
    people = _people(account)
    from community.services import email_on_file

    with system_access("statement send: email names"):
        # D-NOLOGIN: the email on file, login or not.
        names = {
            email_on_file(person): person.display_name
            for person in Person.objects.filter(pk__in=list(people)).select_related("user")
        }
    # D-NOLOGIN: someone emailed without a login gets no signed-in links.
    return [
        {
            "email": r.email,
            "name": names.get(r.email.lower(), ""),
            "has_login": r.has_login,
            "may_pay": r.may_pay,
        }
        for r in found
    ]


def letter_groups(lot, channel: str) -> list[dict]:
    """The letters: every owner on the deed for Mail; for As each owner
    chose, the owners the paper statement batch picks."""
    from community import services as community

    if channel == MAIL:
        return community.paper_mail_groups(everyone=True, lot_id=lot.pk)
    if channel == CHOSEN:
        return community.paper_statement_groups(lot_ids=[lot.pk])
    return []


def _recent(account: Account) -> StatementSend | None:
    since = timezone.now() - datetime.timedelta(minutes=RECENT_MINUTES)
    with system_access("statement send: recent"):
        return (
            StatementSend.objects.filter(account=account, sent_at__gte=since)
            .select_related("sent_by")
            .order_by("-sent_at", "-id")
            .first()
        )


def _pages(account: Account, key: str, as_of: datetime.date) -> int:
    """The mailed statement's pages (it goes by itself, #538)."""
    from comms.print_mail import letter_layout
    from core import pdf

    to = (_owner_names(account.lot_id), account.lot.street_address)
    with letter_layout():
        found = enclosure_paragraphs(enclosure_spec(account, key, as_of), to=to)
        return 1 if found is None else pdf.part_pages(("flow", *found))


def _given_account(lot, account: Account, actor) -> Account:
    """An account named by the system's mailed fallback (Aikido PR 224 round
    3): never from a page, and only an account of this home."""
    if actor is not SYSTEM:
        raise StatementSendError("Choose the home's statement from its account page.")
    if account.lot_id != lot.pk:
        raise StatementSendError("That account is not this home's.")
    return account


def former_letters(account: Account, as_of: datetime.date) -> list[dict]:
    """Letters for an account that is no longer the home's current one: its
    own owners as at ``as_of`` (never the new owners), each at their own
    mailing address (``former_owner_address``: never the home they sold),
    one letter per address; nobody without one."""
    from community.services import _address_key, _names, former_owner_address

    groups: dict[str, dict] = {}
    with system_access("statement send: a former account's owners"):
        people = {p.pk: p for p in Person.objects.filter(pk__in=_account_owner_ids(account, as_of))}
        for pid in _account_owner_ids(account, as_of):
            person = people.get(pid)
            address = former_owner_address(person, account.lot) if person else ""
            if not address:
                continue
            g = groups.setdefault(
                _address_key(address),
                {"lot": account.lot, "people": [], "names": [], "address": address, "fixed": True},
            )
            g["people"].append(person.pk)
            g["names"].append(person.display_name)
    for g in groups.values():
        g["owner_names"] = _names(g["names"])
    return list(groups.values())


def _letters_for(groups: list[dict], only) -> list[dict]:
    """The letters with only these people on them (None: everyone)."""
    from community.services import _names

    if only is None:
        return groups
    out = []
    for g in groups:
        keep = [
            (pid, name) for pid, name in zip(g["people"], g["names"], strict=True) if pid in only
        ]
        if keep:
            names = [name for _pid, name in keep]
            out.append(
                {**g, "people": [p for p, _n in keep], "names": names, "owner_names": _names(names)}
            )
    return out


def plan(
    lot, *, channel: str, period: str, actor, account: Account | None = None, only=None
) -> Plan:
    """Who would get the home's statement and how (read-only). ``account``:
    only the system's mailed fallback names one (``_given_account``); a page
    always sends the home's current account. ``only``: letters to these
    people alone (the same fallback)."""
    from comms import services as comms

    require(actor, "statements.send")
    if channel not in CHANNEL_LABELS:
        raise StatementSendError("Choose how to send it: as each owner chose, email or mail.")
    given = account is not None
    current = current_account(lot)
    account = _given_account(lot, account, actor) if given else current
    if account is None:
        raise StatementSendError("This home has no current owners' account.")
    key, as_of, label = read_period(account, period, any_month=given)
    out = Plan(lot, account, channel, key, as_of, label)
    if current is None or account.pk != current.pk:
        # Sold since: that account's own owners by mail, never the new owners.
        if channel != MAIL:
            raise StatementSendError("A former owners' statement goes by mail.")
        out.letters = _letters_for(former_letters(account, as_of), only)
        if out.letters:
            out.service = comms.print_mail_outlook(len(out.letters), _pages(account, key, as_of))
        out.recent = _recent(account)
        return out
    if channel in (EMAIL, CHOSEN):
        out.emails = email_recipients(account)
    out.letters = _letters_for(letter_groups(lot, channel), only)
    reached = {r["name"] for r in out.emails} | {n for g in out.letters for n in g["names"]}
    out.left_out = sorted(n for n in _people(account).values() if n not in reached)
    if out.letters:
        out.service = comms.print_mail_outlook(len(out.letters), _pages(account, key, as_of))
    out.recent = _recent(account)
    return out


# --- What it says -------------------------------------------------------------------------


def _letter_words(p: Plan) -> tuple[str, str]:
    street = " ".join(p.lot.street_address.split())
    year = summary_year(p.period)
    if year is not None:
        return (
            f"Your yearly summary for {year}",
            f"Your home's yearly summary for {street} for {year} is enclosed. It shows what "
            "was billed, paid and credited in your time as owner that year, with the balance "
            "at its start and end, and the year's requests, violations and documents for the "
            "home.\n\nYou can also see it at any time on our website, on My account.",
        )
    subject = f"Your account statement {p.period_label}"
    from core import pdf
    from ledger.letters import _online_from
    from payments.services import online_payments_enabled

    body = (
        f"Your account statement for {street} {p.period_label} is enclosed. It shows the "
        "amount due, how to pay and the account's activity.\n\n"
    )
    if online_payments_enabled():
        # Online first (owner 2026-12-04).
        start = _online_from()
        lead = f"You can pay online{start}" if start else "The quickest way to pay is online"
        body += (
            f"{lead}: sign in at {pdf.portal_address()} and open My "
            "account, or scan the code on the statement.\n\n"
        )
    body += (
        "If you have already paid, thank you. You can also see your account at any time on "
        "our website."
    )
    return subject, body


def base_url(path: str) -> str:
    return settings.PORTAL_BASE_URL + path


def _email_body(p: Plan, *, has_login: bool = True, code_lines=()) -> str:
    """The email's words. ``has_login`` False (D-NOLOGIN, owner 2026-12-17:
    a login is the owner's choice): no signed-in links (My account, My
    profile, paying online); how to ask for an invitation instead, as the
    monthly statement email says."""
    from community.terms import charge_term
    from ledger import go_live, services
    from ledger.statement_email import (
        WHY_LINES_NO_LOGIN,
        no_login_lines,
    )

    online = (
        ["See your account online:", base_url(reverse("my_account"))]
        if has_login
        else no_login_lines(with_code=bool(code_lines))
    )
    why = (
        [
            "The association sent you this statement. To change how you get statements and "
            "notices, see My profile:",
            base_url(reverse("my_profile")),
        ]
        if has_login
        else WHY_LINES_NO_LOGIN
    )

    base = settings.PORTAL_BASE_URL
    owed = services.balance(p.lot.pk, account=p.account.pk)
    v = charge_term().variants()
    year = summary_year(p.period)
    if year is not None:
        return "\n".join(
            [
                f"Your yearly summary for {p.lot.street_address} for {year} is attached (PDF).",
                "",
                "It shows what was billed, paid and credited in your time as owner that year, "
                "with the balance at its start and end, and the year's requests, violations "
                "and documents for the home.",
                "",
                *(
                    ["See it online at any time on My account:", base + reverse("my_account")]
                    if has_login
                    else no_login_lines()
                ),
                "",
                *(
                    [
                        "The association sent you this summary. To change how you get "
                        "statements and notices, see My profile:",
                        base + reverse("my_profile"),
                    ]
                    if has_login
                    else WHY_LINES_NO_LOGIN
                ),
                "",
                f"-- \n{settings.SITE_NAME}",
            ]
        )
    if p.period == CURRENT:
        lines = [f"Your statement for {p.lot.street_address}.", ""]
    elif _custom_period(p.period) is not None:
        lines = [f"Your statement for {p.lot.street_address} {p.period_label}.", ""]
    else:
        what = f"{p.as_of:%B %Y} {v['term']} statement"
        lines = [f"Your {what} for {p.lot.street_address}.", ""]
    # On its way, paid automatically or not due yet: never asked for again (#653).
    ahead = _month_line(p, owed)
    lines.append(f"Amount due now: {format_cents(ahead.due_cents if ahead else max(owed, 0))}")
    if ahead is not None:
        lines[-1] += " (payment on its way)" if ahead.on_the_way else ""
        lines.append(ahead.text)
    from payments import opening_hold

    if opening_hold.balance_unknown(p.lot.pk):
        lines.append(opening_hold.STATEMENT_NOTE)
    grace = go_live.owner_line(p.lot.pk)
    if grace:
        lines.append(grace)
    if owed > 0 and (ahead is None or ahead.to_pay_cents):
        # Online first (owner 2026-12-04).
        from ledger.statement_email import autopay_line
        from payments.services import email_pay_lines

        pay = email_pay_lines(
            pay_link=base + reverse("my_account"),
            online=None if has_login else False,
            has_autopay=autopay_line(p.account) is not None,
        )
        if pay:
            lines += ["", *pay]
        if code_lines and not has_login:
            lines += ["", *code_lines]  # #419 BUG-003: a home with no sign-in
    lines += [
        "",
        *online,
        "",
        "Your statement is attached (PDF).",
        "",
        *why,
        "",
        f"-- \n{settings.SITE_NAME}",
    ]
    return "\n".join(lines)


def _month_line(p: Plan, owed: int):
    """What to do about today's statement (``statement_email.month_line``), or None for a
    past period, a former owner's account or nothing owed."""
    closed = p.account.closed_on
    if owed <= 0 or p.period != CURRENT or (closed and closed <= timezone.localdate()):
        return None
    from ledger.statement_email import month_line

    return month_line(p.account, year=p.as_of.year, month=p.as_of.month)


def _gets_code(recipient: dict) -> bool:
    return not recipient.get("has_login", True) and bool(recipient.get("may_pay"))


def _code_lines(p: Plan) -> list[str]:
    """Today's statement of a home with no sign-in carries one new pay code
    for the send (#419 BUG-003); a past period or a yearly summary never
    does (it is not the amount due now)."""
    from ledger import services
    from payments import pay_codes

    owed = services.balance(p.lot.pk, account=p.account.pk)
    if p.period != CURRENT or owed <= 0:
        return []
    ahead = _month_line(p, owed)
    if ahead is not None and not ahead.to_pay_cents:
        return []  # nothing left to pay
    return pay_codes.email_lines(p.lot, p.account.pk)


def _send_emails(p: Plan) -> tuple[int, int]:
    """(sent, failed). Fail-soft per recipient; logs counts only."""
    from core.email import KIND_HEADER, STATEMENT
    from core.site_name import short_name
    from payments import pay_codes

    if not p.emails:
        return 0, 0
    data = statement_pdf(p.account, p.period)
    when = "" if p.period == CURRENT else f" {p.period_label}"
    subject = f"[{short_name()}] Your account statement{when}"
    # #419 BUG-003: the pay code goes only to people with no login who may pay.
    coded = [r for r in p.emails if _gets_code(r)]
    code_lines = _code_lines(p) if coded else []
    with_code = _email_body(p, has_login=False, code_lines=code_lines) if coded else ""
    bodies = {True: _email_body(p), False: _email_body(p, has_login=False)}
    name = "statement.pdf" if p.period == CURRENT else f"statement-{p.period}.pdf"
    year = summary_year(p.period)
    if year is not None:
        subject = f"[{short_name()}] Your yearly summary for {year}"
        name = f"yearly-summary-{year}.pdf"  # no names or numbers in the name
    sent = failed = 0
    try:
        connection = get_connection(fail_silently=False)
    except Exception:
        return 0, len(p.emails)
    for r in p.emails:
        message = EmailMessage(
            subject,
            with_code if _gets_code(r) else bodies[bool(r.get("has_login", True))],
            None,
            [r["email"]],
            connection=connection,
            headers={KIND_HEADER: STATEMENT},  # what a bounce was (D74)
        )
        if code_lines and _gets_code(r):
            message.portal_buttons = pay_codes.email_buttons(code_lines)
        message.attach(name, data, "application/pdf")  # no names or numbers in the name
        try:
            message.send()
            sent += 1
        except Exception:
            failed += 1
    if failed:
        logger.warning("ledger.statement_send_email_failed", extra={"failed": failed})
    return sent, failed


# --- Sending ------------------------------------------------------------------------------


def send(
    lot,
    *,
    channel: str,
    period: str,
    again: bool = False,
    mail_class: str = "first_class",
    actor,
    request=None,
    account: Account | None = None,
    only=None,
) -> dict:
    """Send the home's statement now. ``again`` confirms a second send
    within ``RECENT_MINUTES``; ``mail_class`` how letters go (0.71.0:
    First-Class, Certified + First-Class, or Certified with return receipt
    + First-Class, ``comms.document_send.CLASSES``). Returns what happened
    (counts, the record, the mailing and what the print-and-mail service
    did)."""
    from comms import document_send
    from comms import services as comms
    from comms.papermail import PaperMailError
    from core import conflicts
    from core.locks import lock

    require(actor, "statements.send")
    given = account
    account = _given_account(lot, account, actor) if account is not None else current_account(lot)
    for matter in (lot, account):
        if matter is not None:
            conflicts.refuse(
                actor,
                matter,
                area="statement",
                action="send",
                request=request,
                error=StatementSendError,
                message="This is your own home: another board member sends its statement. "
                "Your own statement is on My account.",
            )
    if mail_class not in document_send.CLASS_LABELS:
        raise StatementSendError("Choose how to mail it.")
    certified = mail_class != document_send.FIRST_CLASS
    receipt = mail_class == document_send.CERTIFIED_RECEIPT
    p = plan(lot, channel=channel, period=period, actor=actor, account=given, only=only)
    if p.nobody:
        raise StatementSendError(
            "Nobody on this account can be sent the statement this way: "
            + (
                "nobody has a portal login with statement emails on."
                if channel == EMAIL
                else "check the owners' contact details."
            )
        )
    if p.letters and not can(actor, "mail.print"):
        raise StatementSendError("Mailing the statement needs Paper mail access.")
    subject, body = _letter_words(p)
    from ledger.accounts import no_sale_meanwhile

    # No sale is recorded from here to the end of the send: the people chosen
    # above and the statement drawn below are of one account (CodeRabbit sweep).
    with no_sale_meanwhile(lot.pk):
        if given is None and current_account(lot) != p.account:
            raise StatementSendError(
                "This home was sold a moment ago. Open the page again to see its owners now."
            )
        lock("ledger_statement_send", p.account.pk)
        recent = _recent(p.account)
        if recent is not None and not again:
            raise SentRecently(
                f"This home's statement was sent {timezone.localtime(recent.sent_at):%-I:%M %p} "
                "today. Send it again?"
            )
        mailing = None
        if p.letters:
            try:
                mailing = comms.prepare_home_statement(
                    p.letters,
                    subject=subject,
                    body=body,
                    lot_id=lot.pk,
                    enclosure=enclosure_spec(p.account, p.period, p.as_of),
                    actor=actor,
                    request=request,
                    certified=certified,
                    receipt=receipt,
                )
            except PaperMailError as exc:
                raise StatementSendError(str(exc)) from exc
        sent, failed = _send_emails(p)
        with system_access("statement send record"):
            record = StatementSend.objects.create(
                account=p.account,
                channel=channel,
                period=p.period,
                as_of=p.as_of,
                emailed=sent,
                email_failed=failed,
                letters=len(p.letters),
                mailing=mailing,
                sent_by=None if actor is SYSTEM else actor,
            )
    outcome, service = ("", {})
    # The system's own send (the statement mailed after a failed email) leaves
    # its letter in Paper mail for the board to send (My items asks), as the
    # former owners' statements do: the print-and-mail service's records name
    # a person (Aikido PR 233).
    if mailing is not None and actor is not SYSTEM:
        outcome, service = comms.send_if_service_ready(
            mailing.pk, actor=actor, request=request, receipt=receipt
        )
    record_event(
        "ledger.statement_sent",
        actor=None if actor is SYSTEM else actor,
        request=request,
        target=p.account,
        metadata={
            "account_id": p.account.pk,
            "send_id": record.pk,
            "channel": channel,
            "period": p.period,
            "emailed": sent,
            "email_failed": failed,
            "letters": len(p.letters),
            "mailing_id": mailing.pk if mailing else None,
            "post": outcome,
            "mail_class": mail_class if mailing else "",
            "again": bool(recent is not None),
        },
    )
    return {
        "record": record,
        "emailed": sent,
        "email_failed": failed,
        "letters": len(p.letters),
        "mailing_id": mailing.pk if mailing else None,
        "post": outcome,
        "service": service,
    }


def result_message(result: dict) -> str:
    """What the page says after a send."""
    parts = []
    if result["emailed"] or result["email_failed"]:
        parts.append(f"emailed to {result['emailed']} {_people_word(result['emailed'])}")
    if result["email_failed"]:
        parts.append(f"{result['email_failed']} email(s) could not be sent")
    letters = result["letters"]
    if letters:
        what = f"{letters} letter{'s' if letters != 1 else ''}"
        post, name = result["post"], result["service"].get("name", "")
        skipped = int(result["service"].get("skipped") or 0)
        went_through = post in ("service", "service_test", "service_queued")
        if skipped and went_through:
            what = f"{letters - skipped} of {letters} letters"
        if post == "service":
            parts.append(f"{what} sent through {name}")
        elif post == "service_test":
            parts.append(f"{what} sent to {name} in test mode: nothing is mailed")
        elif post == "service_queued":
            parts.append(f"{what} handed to {name}")
        elif post == "service_failed":
            parts.append(
                f"{what} could not go through {name} ({result['service'].get('problem', '')}): "
                "print it from Paper mail"
            )
        else:
            parts.append(f"{what} ready to print and mail by hand in Paper mail")
        if skipped and went_through:
            parts.append(
                f"{skipped} could not go (an address {name} cannot read): print "
                f"{'it' if skipped == 1 else 'them'} from Paper mail"
            )
    return "Statement sent: " + "; ".join(parts) + "."


def _people_word(n: int) -> str:
    return "person" if n == 1 else "people"


# --- The home's log -----------------------------------------------------------------------


def history(lot_id: int, limit: int = 10) -> list[dict]:
    """The home's statement sends, newest first, each with one line ("Sent
    by email on Dec 2 to 2 people"). The caller checked the reader may see
    the home's account."""
    from comms import services as comms

    with system_access("statement sends of a home"):
        rows = list(
            StatementSend.objects.filter(account__lot_id=lot_id)
            .select_related("sent_by", "account")
            .order_by("-sent_at", "-id")[:limit]
        )
        senders = dict(
            Person.objects.filter(user_id__in={r.sent_by_id for r in rows}).values_list(
                "user_id", "display_name"
            )
        )
    out = []
    for r in rows:
        on = timezone.localdate(r.sent_at)
        how = []
        if r.emailed or r.email_failed:
            how.append(f"by email to {r.emailed} {_people_word(r.emailed)}")
            if r.email_failed:
                how[-1] += f" ({r.email_failed} failed)"
        post = ""
        if r.letters:
            how.append(f"by mail, {r.letters} letter{'s' if r.letters != 1 else ''}")
            state = comms.mailing_outcome(r.mailing_id) if r.mailing_id else {"state": "waiting"}
            post = {
                "service": f"sent through {state.get('name')}",
                "service_test": f"{state.get('name')} test mode: nothing mailed",
                "mailed": "marked mailed",
                "not_sent": "marked not sent",
                "waiting": "waiting in Paper mail to print and mail by hand",
            }[state["state"]]
        year = summary_year(r.period)
        what = (
            f"Yearly summary for {year}"
            if year is not None
            else "Statement" + period_label(r.period)
        )
        out.append(
            {
                "record": r,
                "text": f"{what} sent " + " and ".join(how) + f" on {on:%b} {on.day}",
                "post": post,
                # Empty sender: the portal mailed it after the email failed.
                "by": senders.get(r.sent_by_id, "") if r.sent_by_id else "The portal",
                "channel": CHANNEL_LABELS.get(r.channel, r.channel),
                "mailing_id": r.mailing_id,
            }
        )
    return out
