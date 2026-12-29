"""Paper mail through the print-and-mail service (D155, optional feature
``print_mail_service``).

A prepared Paper mail mailing (comms/papermail.py) can be sent through
PostGrid (comms/postgrid.py), DocuPost (comms/docupost.py) or Click2Mail
(comms/click2mail.py, which follows PostGrid's flow: costs estimated from the
price rules, staging mails nothing) instead of printed here:

* ``plan(mailing)``: each letter as the service would print it (the
  portal's own letter, without the barcode, plus the service's address page),
  its copies (a notice whose wording says "certified and regular mail" goes
  as two: certified, with an electronic return receipt unless switched off,
  and First-Class) and the estimated cost from the board's price rules
  (``print_mail.*``).
* ``send(mailing, ...)``: board or manager (``mail.print``), never on a
  collection letter about one's own home (D65). Every letter is sent first;
  if one fails, the ones already accepted are cancelled (PostGrid can cancel
  before printing) and nothing is recorded. Then, in one transaction: the
  append-only ``ProviderMailing`` and its ``ProviderPiece`` rows, the
  mailing's "mailed" record (so it cannot also be marked mailed by hand),
  and, with a live key, the service's invoice for the estimated cost on the
  expense line the person chose; it goes through the normal invoice approval
  (the manager never approves). Last, outside that transaction, a collection
  notice's cost is charged to the owner's account where the board's rule
  allows (ledger/collection_costs.py); a refusal there leaves the mailing
  sent and says why. A test key mails nothing: no invoice, no charge.
* ``poll()``: the worker reads the status of letters not yet final (pull
  only); each new status is stored once (``ProviderPieceEvent``). A letter
  USPS returns to the association is a My item until someone records that
  the address was checked.

Audit: counts, ids and amounts only. Nothing here logs a name or address.
"""

from __future__ import annotations

import contextlib
import datetime
import logging
import re
import uuid
from dataclasses import dataclass, field

from django.db import IntegrityError, transaction
from django.utils import timezone

from audit.services import record_event
from comms import click2mail, docupost, mail_prices, papermail, postgrid, recipient_check
from comms.models import (
    CaseLetterCopy,
    HeldStatement,
    HeldStatementMark,
    Mailing,
    MailingKind,
    PrintMailState,
    ProviderMailing,
    ProviderPiece,
    ProviderPieceEvent,
    ProviderSettlement,
)
from core import locks, policy
from core.policy import SYSTEM, require
from core.scoping import system_access

logger = logging.getLogger(__name__)

FEATURE = "print_mail_service"
POLL_DAYS = 60  # a letter not final after this long is no longer read


class PrintMailError(ValueError):
    """A refusal with a message safe to show."""


def feature_on(request=None) -> bool:
    from core import features

    return features.enabled(FEATURE, request)


SELF, POSTGRID, DOCUPOST, CLICK2MAIL = (
    "self",
    postgrid.PROVIDER,
    docupost.PROVIDER,
    click2mail.PROVIDER,
)
PROVIDER_NAMES = {
    SELF: "Print it yourself",
    POSTGRID: "PostGrid",
    DOCUPOST: "DocuPost",
    CLICK2MAIL: "Click2Mail",
}
# The services whose costs are estimated from the board's price rules, and
# the prefix of the invoice entered for each mailing they send.
INVOICE_PREFIX = {POSTGRID: "PG", CLICK2MAIL: "C2M"}


def provider() -> str:
    """The service the board chose (``print_mail.provider``, owner 2026-11-30)."""
    from community.rules import rule

    chosen = str(rule("print_mail.provider") or POSTGRID).strip().lower()
    return chosen if chosen in PROVIDER_NAMES else POSTGRID


def provider_name(which: str | None = None) -> str:
    return PROVIDER_NAMES[which or provider()]


def configured(which: str | None = None) -> tuple[bool, str]:
    """(the service can be used, why not in plain words)."""
    which = which or provider()
    if which == SELF:
        return False, "the board chose to print paper mail itself (Print and mail service)"
    module = {DOCUPOST: docupost, CLICK2MAIL: click2mail}.get(which, postgrid)
    cfg = module.config()
    return cfg.configured, cfg.problem


def test_mode(which: str | None = None) -> bool | None:
    """True when nothing is mailed. PostGrid: from its key. DocuPost: Sandbox
    Mode is set in DocuPost's own settings, so it is known only from the
    newest letter DocuPost accepted (None before the first)."""
    which = which or provider()
    if which == SELF:
        return None
    if which == DOCUPOST:
        return PrintMailState.get().docupost_sandbox
    if which == CLICK2MAIL:
        return click2mail.test_mode()
    return postgrid.test_mode()


# Services that print the letter from text only (no PDF), so cannot carry an
# enclosure such as a statement: every other service prints the mailing's own
# PDF (``papermail.one_letter_pdf``), enclosure included.
TEXT_ONLY = frozenset({DOCUPOST})
ENCLOSURE_REFUSED = (
    "{name} prints letters from their text only and cannot print what goes with each letter "
    "(a statement or an attachment): print this mailing instead"
)


def takes_enclosures(which: str | None = None) -> bool:
    return (which or provider()) not in TEXT_ONLY


def service_ready(*, enclosure: bool = False, request=None) -> tuple[bool, str]:
    """(a mailing can be sent through the chosen service now, why not in
    plain words): the checks the Paper mail page makes (the feature on, a
    service chosen, its key saved and allowed here: a live key is refused on
    the test system), plus, for a mailing with an enclosure, a service that
    prints PDFs."""
    if not feature_on(request):
        return False, "the print and mail service is switched off (Features)"
    which = provider()
    ok, problem = configured(which)
    if not ok:
        return False, problem or "the print and mail service is not set up"
    if enclosure and not takes_enclosures(which):
        return False, ENCLOSURE_REFUSED.format(name=provider_name(which))
    from comms import mailhold

    if mailhold.paper_refused(_live(which)):  # D173: the pre-launch message hold
        return False, mailhold.PAPER_REFUSED.rstrip(".")
    return True, ""


def _live(which: str) -> bool:
    """Whether the chosen service mails real letters (DocuPost: always taken
    as live, its Sandbox Mode cannot be read before a letter is sent)."""
    if which == DOCUPOST:
        return True
    return not test_mode(which)


def active() -> bool:
    """Read statuses while the feature is on and any service has its key:
    letters already sent keep being followed after the board switches."""
    return feature_on() and (
        postgrid.config().configured
        or docupost.config().configured
        or click2mail.config().configured
    )


# --- Layout of the letters a service prints (D180) ---------------------------------------
#
# PostGrid prints both addresses on the letter's own first page
# (``top_first_page``), so the letter is laid out for that (STAMPED,
# D-ONE-SHEET: no sheet for an address). A document that does not leave their
# place free (a form with its own layout) keeps PostGrid's address page
# (``insert_blank_page``): each finished PDF is looked at (``ServiceLetter``).
# Click2Mail puts its own address sheet in front ("Address on Separate
# Page"), so its copy is laid out plain: no window gap (owner 2026-12-08).
# DocuPost is sent the letter as HTML and lays out its own page.


@dataclass(frozen=True)
class ServiceLetter:
    """One letter as the service prints it. ``own_page``: the addresses go on
    its first page, so the service adds none of its own."""

    pdf: bytes
    pages: int
    own_page: bool


def adds_page() -> bool:
    """Whether the chosen service adds a page for the addresses to an ordinary
    letter (for prices and sheets before a letter is made)."""
    return provider() != POSTGRID


def letter_layout():
    """The layout a service's copy of a letter is made in."""
    from core import pdf

    return pdf.layout(pdf.PLAIN if adds_page() else pdf.STAMPED)


def double_sided_default() -> bool:
    """Print on both sides unless the board switched it off (Paper mail
    settings; on by default since D180: it saves paper)."""
    return bool(papermail.settings().duplex)


def service_letter(mailing: Mailing, letter: dict, *, final=False) -> ServiceLetter:
    """One letter as the service prints it."""
    from core import pdf_check

    with letter_layout():
        data, pages = papermail.one_letter_pdf(mailing, letter, final=final)
    own = not adds_page() and pdf_check.starts_on_own_page(data, _recipient_lines(letter))
    return ServiceLetter(data, pages, own)


def _recipient_lines(letter: dict) -> list[str]:
    return [letter["owner_names"], *letter["address"].splitlines()]


def sheets(pages: int, *, double_sided: bool, address_page: bool = True) -> int:
    """Sheets of paper in one piece: the letter's pages (two to a sheet on
    both sides) and the service's address sheet, a sheet of its own."""
    pages = max(pages, 1)
    letter = (pages + 1) // 2 if double_sided else pages
    return letter + (1 if address_page else 0)


# --- Prices -------------------------------------------------------------------------------


def price(pages: int, copy: str, *, receipt: bool, address_page: bool = True) -> int:
    """Cents for one piece of ``pages`` pages (plus the service's address
    page, unless the addresses go on the letter itself), from the board's price
    rules."""
    return mail_prices.to_cents(_tenths(pages, copy, receipt, address_page))


def _tenths(pages: int, copy: str, receipt: bool, address_page: bool, prices=None) -> int:
    """The same in tenths of a cent, as the services price (``comms.mail_prices``)."""
    counts = mail_prices.parts(pages, copy, receipt=receipt, address_page=address_page)
    return mail_prices.cost(counts, prices or mail_prices.current())


def price_of(letters: int, pages: int, copy: str, *, receipt: bool, address_page: bool = True):
    """Cents for ``letters`` alike: tenths of a cent add up."""
    return mail_prices.to_cents(letters * _tenths(pages, copy, receipt, address_page))


def total_cents(pieces) -> int:
    """What these planned pieces cost together."""
    return mail_prices.to_cents(sum(p.tenths or p.cost_cents * 10 for p in pieces))


# --- Plan ---------------------------------------------------------------------------------


@dataclass
class PlannedPiece:
    group: int
    lot: object
    copy: str
    mailing_class: str
    pages: int
    cost_cents: int
    address_page: bool = True  # the service adds a page for the addresses
    tenths: int = 0  # the cost in tenths of a cent, where the prices are known so exactly

    def set_price(self, receipt: bool, prices=None) -> None:
        self.tenths = _tenths(self.pages, self.copy, receipt, self.address_page, prices)
        self.cost_cents = mail_prices.to_cents(self.tenths)


@dataclass
class Plan:
    pieces: list[PlannedPiece] = field(default_factory=list)
    letters: int = 0
    # What stops the whole mailing (the return address: every letter needs it).
    problems: list[str] = field(default_factory=list)
    # Letters the service cannot take (an address it cannot read): the rest
    # still go (owner 2026-12-04: "if one is wrong, it shouldn't hold up the
    # rest of the batch"); these are printed from the mailing's page.
    skipped: list[dict] = field(default_factory=list)  # {"index", "lot", "reason"}
    certified: bool = False
    partial_ok: bool = False  # may the readable letters go without the others?

    @property
    def sendable(self) -> int:
        return self.letters - len(self.skipped)

    @property
    def total_cents(self) -> int:
        return total_cents(self.pieces)


def _copies(certified: bool, receipt: bool) -> list[tuple[str, str]]:
    if not certified:
        return [(ProviderPiece.REGULAR, postgrid.FIRST_CLASS)]
    return [
        (
            ProviderPiece.CERTIFIED,
            postgrid.CERTIFIED_RECEIPT if receipt else postgrid.CERTIFIED,
        ),
        (ProviderPiece.REGULAR, postgrid.FIRST_CLASS),
    ]


def sender_address() -> postgrid.Address | None:
    """The return address: the letterhead's lines, else the remit-to
    address (Letters and certificates), whichever reads as a US address."""
    name, lines = papermail.return_lines()
    candidates = [lines[1:] if len(lines) > 1 else lines]
    profile = papermail.profile()
    remit = [x.strip() for x in (profile.remit_to or "").splitlines() if x.strip()]
    if remit:
        candidates.append(remit)
    for body in candidates:
        for end in range(len(body), 0, -1):
            for start in range(max(0, end - 4), end):
                found = postgrid.parse_address(name, body[start:end], company=True)
                if found:
                    return found
    return None


def _recipient(letter: dict) -> postgrid.Address | None:
    return postgrid.parse_address(letter["owner_names"], letter["address"].splitlines())


def _address_problem(letter: dict) -> str:
    """Why a letter's address cannot be mailed, the address it read (one
    line), and where to fix it: a copy kept with the letter when it was made
    (owner 2026-12-04: a forwarding or changed address stays as it was); the
    homes' town line in Community settings when it is the home's own street
    (a home's address is one street line, 0.64.1); else the owner's address."""
    from community.services import home_mailing_address

    lot = letter["lot"]
    if letter.get("left_home"):
        return (
            f"The letter about {lot.label} is addressed to {letter['left_home']}, a home "
            f"{letter['owner_names']} sold or left, so it is not mailed there: record where they "
            "get mail now on their page and make a new mailing"
            + ("." if letter.get("kept") else ", or send this one again.")
        )
    address = " ".join(letter["address"].split())
    shown = ", ".join(x.strip() for x in letter["address"].splitlines() if x.strip())
    head = (
        f"The mailing address for {lot.label} (\u201c{shown or 'none'}\u201d) does not read as "
        'a US address (street, then "City, ST 12345")'
    )
    if letter.get("kept"):
        return (
            f"{head}. This letter keeps the address it was made with, so changing the "
            "owner's page does not change it: print this mailing instead, or make a new one."
        )
    if address in (
        " ".join(lot.street_address.split()),
        " ".join(home_mailing_address(lot).split()),
    ):
        return (
            f"{head}: add the town, state and ZIP for the homes in Community settings, or "
            "print this mailing instead."
        )
    return (
        f"{head}: change the owner's mailing address on their page, or print this mailing instead."
    )


def return_problem():
    """What is wrong with the return address, as a ``Need``, or None."""
    from core.needs import Need

    sender = sender_address()
    if sender is None:
        return Need(
            "The association's return address could not be read: on Letters and "
            'certificates, put the street and the "City, ST 12345" line in the letterhead '
            "or the remit-to address.",
            "letters",
            anchor="field-letterhead",
        )
    if postgrid.bare_care_of(sender):
        return Need(
            'The association\'s return address starts with "C/O" and no name, which a '
            'print-and-mail service refuses: on Letters and certificates, write "C/O" and the '
            'person\'s name on a line of its own above the street, or take "C/O" out.',
            "letters",
            anchor="field-letterhead",
        )
    return None


def plan(mailing: Mailing, *, receipt: bool = True, render: bool = False) -> Plan:
    """What sending ``mailing`` through the service would mail and cost.
    ``render`` makes each letter's PDF to count its pages (otherwise one page
    is assumed per letter for the estimate)."""
    certified = papermail.certified(mailing)
    out = Plan(certified=certified, partial_ok=partial_ok(mailing))
    letters = papermail.letters(mailing)
    prices = mail_prices.current()
    out.letters = len(letters)
    attachment = papermail.attachment_of(mailing)
    estimated = 1 + (attachment.pages if attachment is not None else 0)
    if problem := return_problem():
        out.problems.append(problem)
    for letter in letters:
        if _recipient(letter) is None:
            out.skipped.append(
                {"index": letter["index"], "lot": letter["lot"], "reason": _address_problem(letter)}
            )
            continue
        address_page = adds_page()
        if render:
            made = service_letter(mailing, letter)
            pages, address_page = made.pages, not made.own_page
        else:
            # A combined mailing knows each envelope's pages from when it was
            # prepared (D-COMBINE); anything else is estimated at one page,
            # plus what goes behind it (D-MAIL-ATTACH).
            pages = int(((mailing.groups or [])[letter["index"]] or {}).get("pages") or estimated)
        for copy, mailing_class in _copies(certified, receipt):
            piece = PlannedPiece(
                group=letter["index"],
                lot=letter["lot"],
                copy=copy,
                mailing_class=mailing_class,
                pages=pages,
                cost_cents=0,
                address_page=address_page,
            )
            piece.set_price(receipt, prices)
            out.pieces.append(piece)
    return out


def shown_cents(row: ProviderMailing, send) -> int:
    """The estimate when Send was pressed, for a mailing already recorded."""
    if row.provider == DOCUPOST:
        return row.estimated_cents  # its quote
    if send.shown_cents is not None:
        return send.shown_cents
    return plan(row.mailing, receipt=send.receipt).total_cents


def _estimate_shown(the_plan: Plan, job) -> int:
    """The estimate when Send was pressed: prices may have changed since."""
    kept = job.send.shown_cents if job is not None else None
    return the_plan.total_cents if kept is None else kept


# --- The check of a finished statement (D-ONE-SHEET) --------------------------------------
#
# Nobody looks at a statement before it is mailed (owner 2026-12-23), so the
# portal reads each finished PDF first. One that is not right is held back, the
# others go, and it waits on My items until someone printed and mailed it.

HELD_BACK = (
    "{home}: this statement was held back because {why}. "
    "Look at it, then print and mail it, or mark it not needed."
)
# ... in a mailing that goes to everyone or not at all.
OVER_LIMIT = (
    "Nothing was sent: the letters cost more than the limit the board approved for one mailing."
)
HELD_ALL = (
    "Nothing was sent: the statement for {home} is not right for the service, because {why}. "
    "Print this mailing, look at it and mail it by hand, or mark it not sent and send its "
    "letters another way."
)


class _StatementNotRight(postgrid.PostGridError):
    """The finished copy of a statement failed its check in the middle of a
    send that goes to everyone or not at all: never handed over."""

    def __init__(self, sentence: str):
        super().__init__("statement_check")
        self.sentence = sentence


def carries_statement(mailing: Mailing) -> bool:
    """A statement by itself, behind a letter or in a combined envelope."""
    if mailing.kind == MailingKind.COMBINED:
        from comms import combine

        return any(carries_statement(m) for m in combine.parts(mailing))
    if mailing.kind == MailingKind.STATEMENT or papermail.encloses_statement(mailing):
        return True
    if _collection_document(mailing):
        return True  # a statement of account, or a notice with its statement
    spec = (mailing.shared_values or {}).get(papermail.ENCLOSURE) or {}
    return str(spec.get("kind") or "").endswith("_statement")


def _collection_document(mailing: Mailing) -> str:
    """The key of the collection notice this mailing prints, or ""."""
    spec = papermail.document_spec(mailing) or {}
    return str(spec.get("key") or "") if spec.get("kind") == "collection_notice" else ""


def _statement_alone(mailing: Mailing, letter: dict) -> bool:
    """Whether the envelope holds a statement and nothing else."""
    if mailing.kind == MailingKind.COMBINED:
        from comms import combine

        group = (mailing.groups or [])[letter["index"]]
        inside = [int(mid) for mid, _index in group.get("parts", [])]
        kinds = {m.pk: m.kind for m in combine.parts(mailing)}
        return len(inside) == 1 and kinds.get(inside[0]) == MailingKind.STATEMENT
    if papermail.statement_alone(mailing):
        # A yearly summary has no amount due.
        from ledger.services import is_yearly_summary

        return not is_yearly_summary(str(mailing.shared_values[papermail.ENCLOSURE].get("period")))
    return mailing.kind == MailingKind.STATEMENT or _collection_document(mailing).endswith(
        "-statement"
    )


def statement_problem(mailing: Mailing, letter: dict, made: ServiceLetter | None = None) -> str:
    """Why this home's finished statement must not go unseen, or "". ``made``:
    the very copy about to be mailed."""
    from core import pdf_check

    if made is None:
        made = service_letter(mailing, letter)
    alone = _statement_alone(mailing, letter)
    try:
        return pdf_check.statement_problem(
            made.pdf,
            _recipient_lines(letter),
            # Behind another document PostGrid's own address page will do.
            own_page=(alone or papermail.statement_alone(mailing)) and not adds_page(),
            alone=alone,
        )
    except Exception as exc:  # one that can't be read back is never sent
        logger.warning("comms.statement_check_failed", extra={"exc_type": type(exc).__name__})
        return "it could not be checked"


def _held_entry(mailing: Mailing, letter: dict, why: str) -> dict:
    lot = letter["lot"]
    words = HELD_BACK if partial_ok(mailing) else HELD_ALL
    return {
        "index": letter["index"],
        "lot": lot,
        "reason": words.format(home=lot.label, why=why),
        "why": why,
    }


def _hold_back(mailing: Mailing, the_plan: Plan, job=None) -> list[dict]:
    """Take the statements that are not right out of ``the_plan`` before
    anything is sent; returns them. The copy that is mailed is read again when
    it is made. Never one the service was already asked for: its answer
    decides."""
    if not carries_statement(mailing):
        return []
    held = []
    letters = {letter["index"]: letter for letter in papermail.letters(mailing)}
    unusual = {}
    # Nobody looked at an automatic batch of statements (D-STATEMENT-AUTO): what is out
    # of the ordinary waits.
    unseen = mailing.kind == MailingKind.STATEMENT and job is not None and job.standing is not None
    if unseen:
        from comms import statement_autosend
        from operations import standing

        approval = standing.state(job.standing)
        unusual = statement_autosend.unusual(mailing, approval.limits["rise_cents"])
    for index in dict.fromkeys(piece.group for piece in the_plan.pieces):
        if job is not None and job.asked_for(index):
            continue
        why = unusual.get(index) or statement_problem(mailing, letters[index])
        if why:
            held.append(_held_entry(mailing, letters[index], why))
    if unseen:
        # ... and an address that can't be read is somebody's to fix, not only the page's.
        for x in the_plan.skipped:
            if not x.get("why") and not job.asked_for(x["index"]):
                held.append({**x, "why": "its mailing address can't be used"})
        already = {x["index"] for x in held}
        the_plan.skipped[:] = [x for x in the_plan.skipped if x["index"] not in already]

        # Checking a batch takes a while: a stop or a new limit meanwhile still counts.
        if not standing.same(approval):
            raise PrintMailError(
                "The board turned off or changed the automatic mailing of statements before the "
                "letters went."
            )
    out = {x["index"] for x in held}
    the_plan.pieces[:] = [p for p in the_plan.pieces if p.group not in out]
    the_plan.skipped += held
    return held


def held_statements() -> list[HeldStatement]:
    """Statements held back from a live send, not yet marked as mailed by hand."""
    with system_access("statements held back"):
        done = HeldStatementMark.objects.values("held_id")
        return list(
            HeldStatement.objects.filter(provider_mailing__live=True)
            .exclude(pk__in=done)
            .select_related("provider_mailing", "lot")
        )


def held_to_print(mailing: Mailing, only) -> bool:
    """Whether one of these letters is a held statement still to be mailed by
    hand: its printed copy is then the one that goes in the mail."""
    return any(
        h.provider_mailing.mailing_id == mailing.pk and h.group in only for h in held_statements()
    )


def mark_held_mailed(held: HeldStatement, *, actor, request=None, not_needed: bool = False) -> int:
    """The held statement was printed, looked at and mailed by hand, or
    (``not_needed``) looked at and none goes. Returns how many paper fees it
    names could not be charged."""
    from comms import paper_fee

    require(actor, "mail.print")
    if not held.provider_mailing.live:
        # A test send mails nothing: no mark, and no paper fee on the account.
        raise PrintMailError("This was a test send: nothing of it is mailed.")
    if not_needed:
        from core import conflicts

        # Whether a home gets its statement: never decided for one's own.
        conflicts.refuse(
            actor,
            held.lot,
            area="Paper mail",
            action="held_not_needed",
            request=request,
            error=PrintMailError,
        )
    with system_access("statements held back"), transaction.atomic():
        locks.lock(Mailing, held.provider_mailing.mailing_id)
        if HeldStatementMark.objects.filter(held=held).exists():
            raise PrintMailError("Already marked.")
        HeldStatementMark.objects.create(held=held, recorded_by=actor, not_needed=not_needed)
        refused: list[int] = []
        if not not_needed:
            # Its printed copy says what the paper fee added: charge it now.
            paper_fee.on_held_mailed(
                held.provider_mailing.mailing, held.group, request=request, refused=refused
            )
        record_event(
            "mailing.held_statement_closed" if not_needed else "mailing.held_statement_mailed",
            actor=actor,
            request=request,
            target=held.provider_mailing.mailing,
            metadata={"held_id": held.pk, "fees_not_charged": len(refused)},
        )
    return len(refused)


# Why a notice cannot go to some owners only (review F1, 0.68.1).
ALL_OR_NOTHING = (
    "This is a notice every owner must get (a meeting, vote or budget notice, a collection "
    "letter or certified mail), so it goes to all of them together or not at all: fix the "
    "address, or print this mailing."
)


def partial_ok(mailing: Mailing) -> bool:
    """May the service send the letters it can read and leave the others
    (owner 2026-12-04)? Only paper statements: a statement batch, or one
    home's statement with its enclosure. Never a notice whose delivery is a
    legal record (meeting, vote, budget, a collection-case letter or
    certified mail): those still go to everyone or not at all, so the
    mailing's "mailed" record stays true for every home."""
    if papermail.certified(mailing) or case_letter(mailing) is not None:
        return False
    if mailing.kind == MailingKind.COMBINED:
        # D-COMBINE: only when every mailing in its envelopes may.
        from comms import combine

        return combine.partial_ok(mailing)
    if mailing.kind == MailingKind.STATEMENT:
        return True
    spec = (mailing.shared_values or {}).get(papermail.ENCLOSURE) or {}
    return mailing.kind == MailingKind.LETTER and spec.get("kind") == "home_statement"


def _refuse_plan(the_plan: Plan) -> None:
    """Refuse when nothing can go: the return address cannot be read, no
    letter's address can, or some cannot and the mailing is a notice every
    owner must get."""
    if the_plan.problems:
        raise PrintMailError(" ".join(the_plan.problems))
    held = [s for s in the_plan.skipped if s.get("why")]
    if held and not the_plan.partial_ok:
        raise PrintMailError(" ".join(s["reason"] for s in held))
    if the_plan.skipped and not the_plan.partial_ok:
        raise PrintMailError(" ".join(s["reason"] for s in the_plan.skipped) + " " + ALL_OR_NOTHING)
    if not the_plan.pieces:
        if the_plan.skipped:
            raise PrintMailError(" ".join(s["reason"] for s in the_plan.skipped))
        raise PrintMailError("This mailing has no letters to send.")


def skipped_letters(mailing: Mailing) -> list[dict]:
    """After a send: the mailing's letters the service did not take (no
    piece for them), each with why it cannot take it now, for printing by
    hand. [] before a send, or for DocuPost before it accepts."""
    row = provider_mailing(mailing)
    if row is None:
        return []
    with system_access("service pieces"):
        sent = set(
            ProviderPiece.objects.filter(provider_mailing=row).values_list("group", flat=True)
        )
        held = {h.group: h for h in HeldStatement.objects.filter(provider_mailing=row)}
        marks = dict(
            HeldStatementMark.objects.filter(held__provider_mailing=row).values_list(
                "held_id", "not_needed"
            )
        )
    out = []
    for letter in papermail.letters(mailing):
        if letter["index"] in sent:
            continue
        kept = held.get(letter["index"])
        if kept is not None:
            reason = HELD_BACK.format(home=letter["lot"].label, why=kept.reason)
        else:
            reason = "" if _recipient(letter) is not None else _address_problem(letter)
        out.append(
            {
                "index": letter["index"],
                "lot": letter["lot"],
                "reason": reason,
                "held": kept,
                "done": kept is not None and kept.pk in marks,
                "mailed": kept is not None and marks.get(kept.pk) is False,
                "not_needed": kept is not None and marks.get(kept.pk) is True,
            }
        )
    return out


def provider_mailing(mailing: Mailing) -> ProviderMailing | None:
    with system_access("service mailing"):
        return ProviderMailing.objects.filter(mailing=mailing).first()


def case_letter(mailing: Mailing):
    """The collection-case letter this mailing carries, if any."""
    with system_access("case letter copy"):
        row = CaseLetterCopy.objects.filter(mailing=mailing).select_related("letter").first()
    return row.letter if row else None


MAIL_TYPES = {
    "statements": "Paper statements",
    "collections": "Collection notices",
    "notices": "Meeting, voting and budget notices",
    "letters": "Letters and announcements",
    "board_letters": "Board letters",
}


def mail_type(mailing: Mailing) -> str:
    """Which of ``MAIL_TYPES`` a mailing is, for its usual expense line."""
    if case_letter(mailing) is not None:  # these carry a statement too
        return "collections"
    if carries_statement(mailing):
        return "statements"
    if mailing.kind in (MailingKind.MEETING, MailingKind.VOTING, MailingKind.BUDGET):
        return "notices"
    return "letters"


def default_category(kind: str = ""):
    """The usual expense line of a type of mailing (Paper mail settings); else an active
    one named for postage, printing or mail, if any."""
    from operations.models import ExpenseCategory

    chosen = papermail.settings().expense_lines.get(kind)
    if chosen:
        found = ExpenseCategory.objects.filter(pk=chosen, active=True).first()
        if found is not None:
            return found
    for c in ExpenseCategory.objects.filter(active=True).order_by("code"):
        if re.search(r"postage|printing|mail", c.name, re.I):
            return c
    return None


def _vendor(*, actor, request, which: str = POSTGRID):
    from operations import services as ops
    from operations.models import Vendor

    name = PROVIDER_NAMES[which]
    found = Vendor.objects.filter(name__iexact=name).order_by("id").first()
    if found:
        return found
    return ops.save_vendor(
        actor=actor,
        request=request,
        name=name,
        services="Print and mail service",
        notes=f"Added by the portal when paper mail was first sent through {name}.",
    )


# --- Send ---------------------------------------------------------------------------------


@dataclass
class Result:
    provider_mailing: ProviderMailing
    live: bool | None  # None: DocuPost, known when it accepts the letters
    pieces: int
    estimated_cents: int
    invoice: object = None
    charged_cents: int = 0
    charge_problem: str = ""
    provider: str = POSTGRID
    estimated_delivery: str = ""
    skipped: list = field(default_factory=list)  # skipped_letters(): print these by hand


def refuse_own(
    mailing: Mailing, *, actor, request=None, action: str = "service_send", error=PrintMailError
) -> None:
    """Refuse a step on a mailing about the actor's own matter (also marking
    one mailed by hand, ``papermail.record_mailed``)."""
    from comms import combine

    # D-COMBINE: a part goes only with its combined mailing; a combined
    # mailing is refused whatever one of its parts would refuse.
    combine.refuse_if_carried(mailing, error=error)
    if combine.is_combined(mailing):
        for part in combine.parts(mailing):
            _refuse_own_one(part, actor, request, action, error)
        return
    _refuse_own_one(mailing, actor, request, action, error)


def is_own(mailing: Mailing, user) -> bool:
    """Whether a mailing of one home is ``user``'s own matter, asked without a refusal."""
    from comms import document_send
    from core import conflicts

    spec = papermail.document_spec(mailing)
    if spec is not None and conflicts.is_own(user, document_send.record_of(spec)):
        return True
    letter = case_letter(mailing)
    if letter is None:
        return False
    with system_access("own matter: case of the letter"):
        return conflicts.is_own(user, letter.case)


def _refuse_own_one(mailing: Mailing, actor, request, action: str, error) -> None:
    from core import conflicts

    spec = papermail.document_spec(mailing)
    if spec is not None:
        # A document sent by mail (0.71.0): never one's own matter, also once
        # the home was sold and nothing more of it is sent (#523).
        from comms import document_send

        matter = document_send.record_of(spec)
        if matter is not None:
            conflicts.refuse(
                actor,
                matter,
                area="paper_mail",
                action=action,
                request=request,
                error=error,
            )
    letter = case_letter(mailing)
    if letter is None:
        return

    with system_access("own matter: case of the letter"):
        case = letter.case
    conflicts.refuse(actor, case, area="collection", action=action, request=request, error=error)


def send(
    mailing: Mailing,
    *,
    actor,
    category=None,
    receipt: bool = True,
    double_sided: bool | None = None,
    quoted_cents: int | None = None,
    request=None,
    job=None,
) -> Result:
    """Send ``mailing`` through the service the board chose (``double_sided``:
    default the Paper mail setting, on unless switched off, D180). For DocuPost,
    ``quoted_cents`` is the total the person saw on the confirmation; the
    letters are sent only if DocuPost still quotes exactly that. ``job``: the
    background worker's ``comms.service_send.Progress`` (owner 2026-12-04):
    each letter recorded as it goes, a resumed send skipping the letters the
    service already accepted and asking again with the same idempotency key."""
    if double_sided is None:
        double_sided = double_sided_default()
    if provider() == SELF:
        raise PrintMailError(
            "The board chose to print paper mail itself (Print and mail service): print this "
            "mailing."
        )
    from comms import mailhold

    # D178: a letter the pre-launch message hold refuses is kept by its mailing
    # and options, so the board can send it once mail opens.
    with mailhold.paper_context(
        mailing.pk,
        category_id=getattr(category, "pk", None),
        receipt=receipt,
        double_sided=double_sided,
    ):
        result = _send_by_provider(
            mailing,
            actor=actor,
            category=category,
            receipt=receipt,
            double_sided=double_sided,
            quoted_cents=quoted_cents,
            request=request,
            job=job,
        )
    try:
        result.skipped = skipped_letters(mailing)
    except Exception:  # the letters went and are recorded; the list is a convenience (F6)
        logger.warning("comms.skipped_letters_failed")
    return result


def _send_by_provider(
    mailing: Mailing,
    *,
    actor,
    category=None,
    receipt: bool = True,
    double_sided: bool = False,
    quoted_cents: int | None = None,
    request=None,
    job=None,
) -> Result:
    if provider() == DOCUPOST:
        result = _send_docupost(
            mailing,
            actor=actor,
            category=category,
            receipt=receipt,
            double_sided=double_sided,
            quoted_cents=quoted_cents,
            request=request,
            job=job,
        )
    elif provider() == CLICK2MAIL:
        result = _send_click2mail(
            mailing,
            actor=actor,
            category=category,
            receipt=receipt,
            double_sided=double_sided,
            request=request,
            job=job,
        )
    else:
        result = _send_postgrid(
            mailing,
            actor=actor,
            category=category,
            receipt=receipt,
            double_sided=double_sided,
            request=request,
            job=job,
        )
    return result


def on_hold(mailing: Mailing) -> str:
    """Why a collection notice prepared before its home was put on hold doesn't go
    (D-COLLECT-AUTO), or "". Asked when Send is pressed and again by the worker."""
    from comms.models import CaseLetterCopy
    from ledger import collection_holds
    from ledger.accounts import case_account_id
    from ledger.models import CollectionCase

    doc = (mailing.shared_values or {}).get("document") or {}
    with system_access("collection notice: hold"):
        copy = CaseLetterCopy.objects.filter(mailing=mailing).select_related("letter__case").first()
        case = copy.letter.case if copy is not None else None
        if doc.get("kind") == "collection_notice":  # Send on the case page
            case_id, _, which = str(doc.get("key", "")).partition("-")
            if case_id.isdigit() and which != "statement":
                case = CollectionCase.objects.filter(pk=case_id).first()
        account = case_account_id(case) if case is not None else None
    if case is None:
        return ""
    if account is not None and collection_holds.bankrupt(account):  # also after a sale
        return collection_holds.HELD_WORDS  # one wording for every hold: never which kind
    return collection_holds.refusal(case.lot_id)


def _refuse_held(mailing: Mailing, sent: list) -> None:
    """A hold placed while the letter was being made still stops it: asked again just
    before the service gets the first one."""
    if not sent and (held := on_hold(mailing)):
        raise PrintMailError(held)


def check_send(
    mailing: Mailing,
    *,
    actor,
    category=None,
    receipt: bool = True,
    quoted_cents: int | None = None,
    request=None,
) -> Plan:
    """The refusals ``send`` makes before it contacts the service, made when
    Send is pressed so the person hears them at once (owner 2026-12-04: the
    letters themselves go from the background worker, which makes every check
    again). Contacts nobody; returns the plan (letters and pieces to send)."""
    which = provider()
    if which == SELF:
        raise PrintMailError(
            "The board chose to print paper mail itself (Print and mail service): print this "
            "mailing."
        )
    require(actor, "mail.print")
    if not feature_on(request):
        raise PrintMailError("The print and mail service is switched off (Features).")
    module = {DOCUPOST: docupost, CLICK2MAIL: click2mail}.get(which, postgrid)
    cfg = module.config()
    if not cfg.configured:
        raise PrintMailError(f"{provider_name(which)} cannot be used: {cfg.problem}.")
    from comms import mailhold

    # D173, checked again at send; a released pre-launch send passes (D-PRELAUNCH).
    if mailhold.paper_refused(which == DOCUPOST or cfg.live, mailing_id=mailing.pk):
        raise PrintMailError(mailhold.PAPER_REFUSED)
    if which == DOCUPOST:
        from core import environment

        if environment.mail_live_refused():
            raise PrintMailError(environment.DOCUPOST_REFUSED)
        if papermail.has_enclosure(mailing):
            raise PrintMailError(ENCLOSURE_REFUSED.format(name=provider_name(DOCUPOST)) + ".")
    refuse_own(mailing, actor=actor, request=request)
    if held := on_hold(mailing):
        raise PrintMailError(held)
    if papermail.closing_event(mailing) is not None:
        raise PrintMailError("This mailing is already marked as mailed or not sent.")
    if provider_mailing(mailing) is not None:
        raise PrintMailError("This mailing was already sent through the service.")
    if which == DOCUPOST:
        if category is None:
            raise PrintMailError("Choose the expense line for DocuPost's invoice.")
        if quoted_cents is None:
            raise PrintMailError("Get DocuPost's price first, then send.")
    elif cfg.live and category is None:
        raise PrintMailError("Choose the expense line for the service's invoice.")
    the_plan = plan(mailing, receipt=receipt, render=False)
    _refuse_plan(the_plan)  # all or nothing for notices (0.68.1), before queuing
    return the_plan


def _send_postgrid(
    mailing: Mailing,
    *,
    actor,
    category=None,
    receipt: bool = True,
    double_sided: bool = False,
    request=None,
    job=None,
) -> Result:
    require(actor, "mail.print")
    if not feature_on(request):
        raise PrintMailError("The print and mail service is switched off (Features).")
    cfg = postgrid.config()
    if not cfg.configured:
        raise PrintMailError(f"PostGrid cannot be used: {cfg.problem}.")
    from comms import mailhold

    mailhold.refuse_paper(  # D173: the pre-launch message hold
        live=cfg.live, service="postgrid", error=lambda: PrintMailError(mailhold.PAPER_REFUSED)
    )
    refuse_own(mailing, actor=actor, request=request)
    if papermail.closing_event(mailing) is not None:
        raise PrintMailError("This mailing is already marked as mailed or not sent.")
    if provider_mailing(mailing) is not None:
        raise PrintMailError("This mailing was already sent through the service.")
    live = cfg.live
    if live and category is None:
        raise PrintMailError("Choose the expense line for the service's invoice.")
    from accounts import rollout

    sender = sender_address()
    the_plan = plan(mailing, receipt=receipt, render=False)
    shown_cents = _estimate_shown(the_plan, job)
    held = _hold_back(mailing, the_plan, job)
    if job is not None:
        job.keep_accepted(the_plan, receipt=receipt)
    _refuse_plan(the_plan)
    letters = {letter["index"]: letter for letter in papermail.letters(mailing)}
    check = carries_statement(mailing)

    # 1. Every letter to the service; on a failure, cancel what was accepted.
    sent: list[tuple[PlannedPiece, str, str]] = []
    wrong_mode: postgrid.Order | None = None
    try:
        for piece in the_plan.pieces:
            letter = letters[piece.group]
            if job is not None:
                prior = job.prior(piece)
                if prior is not None:
                    sent.append(prior)
                    continue
            key = job.key(piece) if job is not None else uuid.uuid4().hex
            try:
                with rollout.code_for(key):  # the same code when this letter is asked for again
                    made = service_letter(mailing, letter, final=True)
            except papermail.PaperMailError as exc:  # the accepted ones are canceled below
                raise _StatementNotRight(str(exc)) from exc
            if check and not (job is not None and job.asked_for(piece.group, piece.copy)):
                # Each copy (certified, regular) is made for itself: the very copy that
                # would be mailed (its pay code, its balance).
                why = statement_problem(mailing, letter, made)
                if why:
                    entry = _held_entry(mailing, letter, why)
                    if not the_plan.partial_ok:
                        raise _StatementNotRight(entry["reason"])
                    held.append(entry)
                    the_plan.skipped.append(entry)
                    continue
            pdf_bytes, piece.pages, piece.address_page = made.pdf, made.pages, not made.own_page
            piece.set_price(receipt)
            if job is not None and job.standing is not None:
                spent = total_cents([*(p for p, _k, _o in sent), piece])
                if spent > job.standing.limits["batch_cents"]:
                    raise _StatementNotRight(OVER_LIMIT)
            _refuse_held(mailing, sent)
            if job is not None:
                job.starting(piece, live=live)
            order = _create_with_retry(
                to=_recipient(letter),
                sender=sender,
                pdf_bytes=pdf_bytes,
                mailing_class=piece.mailing_class,
                double_sided=double_sided,
                address_page=piece.address_page,
                idempotency_key=key,
                description=f"Paper mail {mailing.pk}, letter {piece.group + 1} ({piece.copy})",
                metadata={"mailing": str(mailing.pk), "letter": str(piece.group)},
            )
            sent.append((piece, key, order.id))  # before the check: it is canceled too
            if order.live != live:
                wrong_mode = order
                error = postgrid.PostGridError("mode")
                error.number_known = True
                raise error
            if order.wrong_to or order.unread_to:  # D-RIGHT-HOME: PostGrid's record
                if order.wrong_to:
                    _audit_wrong_recipient(mailing, order, actor, request)
                error = postgrid.PostGridError(
                    "wrong_recipient" if order.wrong_to else "unread_recipient"
                )
                error.number_known = True
                error.maybe_taken = False
                raise error
            if order.status == "cancelled":  # asked for with its earlier key: never printed
                error = postgrid.PostGridError("canceled")
                error.number_known = True
                raise error
            if job is not None:
                job.accepted(piece, key, order.id)
    except postgrid.PostGridError as exc:
        not_right = isinstance(exc, _StatementNotRight)  # PostGrid was not asked
        if job is not None and not not_right:
            job.interrupted(exc, retry_ok=True)  # raises to try again later
        left = _uncanceled([order_id for _p, _k, order_id in sent])
        cancelled = len(sent) - len(left)
        if job is not None:
            job.cancelled = cancelled
            # A test piece is never mailed, so nobody has to look for it.
            job.left = [
                x
                for x in left
                if live or (wrong_mode is not None and wrong_mode.live and x == wrong_mode.id)
            ]
        note = ""
        if sent:
            note = (
                f" {cancelled} of {len(sent)} letter(s) already accepted were canceled"
                + ("" if cancelled == len(sent) else "; cancel the rest on PostGrid's dashboard")
                + "."
            )
        if exc.maybe_taken:  # that letter's number was not kept
            note += (
                " It may still have taken one more letter: look at PostGrid's dashboard "
                "before sending again."
            )
        if not_right:
            raise PrintMailError(f"{exc.sentence}{note}") from exc
        raise PrintMailError(f"PostGrid: {exc.words}.{note} Nothing was recorded.") from exc
    if not sent:  # every finished copy was held back
        raise PrintMailError(" ".join(x["reason"] for x in held))

    return _record_estimated(
        mailing,
        which=POSTGRID,
        held=held,
        sent=sent,
        live=live,
        letters=the_plan.letters,
        skipped=[x["index"] for x in the_plan.skipped],
        receipt=receipt,
        double_sided=double_sided,
        category=category,
        actor=actor,
        request=request,
        sender=_set_up_by(job),
        standing=job.standing if job is not None else None,
        shown_cents=shown_cents,
    )


def _audit_wrong_recipient(about, order, actor, request) -> None:
    """The order's number and what it was about: never who it was to."""
    record_event(
        "mailing.wrong_recipient",
        actor=None if actor is SYSTEM else actor,
        request=request,
        target=about,
        metadata={"provider": POSTGRID, "order_id": order.id},
    )


def _set_up_by(job):
    """Who set up the standing approval a send goes under: the invoice names them, so
    they never approve it themselves. Not whoever only lowered its limits since."""
    if job is None or job.standing is None:
        return None
    from operations import standing

    return standing.state(job.standing).proposed_by


def enters_invoice(which: str) -> bool:
    """Whether a mailing enters the service's invoice. Not PostGrid's while it
    is topped up in advance (the top-up is the expense) or not on the
    association's account yet, today being before its first month included
    (D-SERVICE-TOPUPS)."""
    from operations import service_topups

    return which != POSTGRID or service_topups.owed_on(which, timezone.localdate())


def _record_estimated(
    mailing: Mailing,
    *,
    which: str,
    sent: list,
    live: bool,
    letters: int,
    receipt: bool,
    double_sided: bool,
    category,
    actor,
    request,
    skipped: list[int] | None = None,
    held: list[dict] | None = None,
    sender=None,
    standing=None,
    shown_cents: int = 0,
) -> Result:
    """PostGrid and Click2Mail, once every letter is accepted: record it all
    in one transaction (the mailing, its pieces, the mailing's closing record
    and, when live, the service's invoice for the estimate), then charge a
    collection notice's cost where the board's rule allows. ``sender``: whose
    name it carries when the portal sends (``actor`` SYSTEM), under ``standing``.
    ``shown_cents``: the estimate the page showed, which the send authorizes
    (D-SEND-AUTHORIZES)."""
    name = PROVIDER_NAMES[which]
    estimated = total_cents(p for p, _k, _o in sent)
    first_status = "ready" if which == POSTGRID else click2mail.SUBMITTED
    # 2. Record it all at once.
    with transaction.atomic():
        locks.lock(Mailing, mailing.pk)
        if papermail.closing_event(mailing) is not None or provider_mailing(mailing):
            raise PrintMailError(f"This mailing was marked meanwhile; cancel on {name}.")
        invoice = None
        if live and estimated > 0 and enters_invoice(which):
            from operations import services as ops

            bill = (
                "check against PostGrid's monthly bill"
                if which == POSTGRID
                else "check against Click2Mail's statement"
            )
            invoice = ops.create_invoice(
                vendor=_vendor(actor=actor, request=request, which=which),
                number=f"{INVOICE_PREFIX[which]}-{mailing.pk}",
                invoice_date=timezone.localdate(),
                amount_cents=estimated,
                category=category,
                description=(
                    f"Print and mail: {len(sent)} piece(s) of paper mail {mailing.pk}, "
                    f"estimated from the price rules; {bill}."
                ),
                actor=actor,
                request=request,
                sender=sender,
            )
        row = ProviderMailing.objects.create(
            mailing=mailing,
            provider=which,
            live=live,
            certified_receipt=receipt,
            double_sided=double_sided,
            pieces_count=len(sent),
            estimated_cents=estimated,
            category=category,
            invoice=invoice,
            priced=mail_prices.add(
                mail_prices.parts(p.pages, p.copy, receipt=receipt, address_page=p.address_page)
                for p, _k, _o in sent
            ),
            sent_by=None if actor is SYSTEM else actor,
        )
        for x in held or []:
            HeldStatement.objects.create(
                provider_mailing=row, group=x["index"], lot=x["lot"], reason=x["why"]
            )
        for piece, key, order_id in sent:
            created = ProviderPiece.objects.create(
                provider_mailing=row,
                group=piece.group,
                lot_id=piece.lot.pk,
                copy=piece.copy,
                mailing_class=piece.mailing_class,
                idempotency_key=key,
                order_id=order_id,
                pages=piece.pages,
                cost_cents=piece.cost_cents,
            )
            ProviderPieceEvent.objects.create(
                piece=created, field=ProviderPieceEvent.STATUS, value=first_status
            )
        if live:
            papermail.record_mailed(
                mailing,
                actor=actor,
                mailed_on=timezone.localdate(),
                request=request,
                by_service=True,
            )
        else:
            # Test mode: nothing was mailed, so the mailing is closed as not sent.
            papermail.record_mailed(
                mailing, actor=actor, discard=True, request=request, by_service=True
            )
        record_event(
            "mailing.service_sent",
            actor=None if actor is SYSTEM else actor,
            request=request,
            target=mailing,
            metadata={
                "provider": which,
                "letters": letters,
                "pieces": len(sent),
                # Letter indexes not sent, as "3,7" (audit values are scalars).
                "skipped": ",".join(str(i) for i in (skipped or [])),
                "live": live,
                "estimated_cents": estimated,
                "invoice_id": invoice.pk if invoice else None,
            },
        )
    result = Result(row, live, len(sent), estimated, invoice, provider=which)

    # 3. A collection notice's cost on the owner's account, where allowed.
    result.charged_cents, result.charge_problem = charge_notice(
        row, actor=actor, request=request, sender=sender
    )
    if invoice is not None:
        _authorize(invoice, row, standing=standing, shown_cents=shown_cents, request=request)
        invoice.refresh_from_db()
    return result


def _authorize(invoice, row: ProviderMailing, *, standing=None, shown_cents: int, request=None):
    """The send authorizes the mailing's cost, or the board is asked (D-SEND-AUTHORIZES)."""
    from operations import authorize

    authorize.after_send(
        invoice,
        actor=row.sent_by,
        standing=standing,
        shown_cents=shown_cents,
        what=f"Paper mail {row.mailing_id}, {row.pieces_count} piece(s)",
        request=request,
    )


def charge_notice(row: ProviderMailing, *, actor, request=None, sender=None) -> tuple[int, str]:
    """Charge what a live service mailing of a collection notice cost to the
    owner's account, where the board's rule allows, once: (cents, or why
    not). DocuPost's is charged when it accepts the letters (``settle``)."""
    letter = case_letter(row.mailing)
    if letter is None or not row.live or row.provider == DOCUPOST:
        return 0, ""
    from ledger import collection_costs

    found = collection_costs.existing(letter)
    if found is not None and found.mailing_id == row.mailing_id:
        return found.amount_cents, ""
    if not collection_costs.allowed()[0]:
        return 0, collection_costs.explanation()
    try:
        collection_costs.charge(
            letter,
            row.estimated_cents,
            how="service",
            mailing_id=row.mailing_id,
            actor=actor,
            request=request,
            sender=sender,
        )
    except collection_costs.MailingCostError as exc:
        return 0, str(exc)
    return row.estimated_cents, ""


def _create_with_retry(**kwargs) -> postgrid.Order:
    """One retry with the same idempotency key after a network or server
    error: PostGrid answers it with the first order, never a second one."""
    try:
        return postgrid.create_letter(**kwargs)
    except postgrid.PostGridError as exc:
        if not exc.transient:
            raise
        try:
            return postgrid.create_letter(**kwargs)
        except postgrid.PostGridError as again:
            # Whatever the second answer says, the first may have been lost.
            again.maybe_taken = again.maybe_taken or exc.maybe_taken
            raise


def _uncanceled(order_ids: list[str]) -> list[str]:
    """Cancel these letters at PostGrid; the ones it did not confirm."""
    return [order_id for order_id in order_ids if not postgrid.cancel_confirmed(order_id)]


# --- Click2Mail (0.60.0): PostGrid's flow, Click2Mail's API ------------------------------


class _LetterNotMade(click2mail.Click2MailError):
    """The portal itself stopped at a letter: Click2Mail was not asked for it."""

    def __init__(self, sentence: str):
        super().__init__("rejected")
        self.sentence = sentence

    @property
    def words(self) -> str:
        return self.sentence.rstrip(".")


def _send_click2mail(
    mailing: Mailing,
    *,
    actor,
    category=None,
    receipt: bool = True,
    double_sided: bool = False,
    request=None,
    job=None,
) -> Result:
    require(actor, "mail.print")
    if not feature_on(request):
        raise PrintMailError("The print and mail service is switched off (Features).")
    cfg = click2mail.config()
    if not cfg.configured:
        raise PrintMailError(f"Click2Mail cannot be used: {cfg.problem}.")
    from comms import mailhold

    mailhold.refuse_paper(  # D173: the pre-launch message hold
        live=cfg.live, service="click2mail", error=lambda: PrintMailError(mailhold.PAPER_REFUSED)
    )
    refuse_own(mailing, actor=actor, request=request)
    if papermail.closing_event(mailing) is not None:
        raise PrintMailError("This mailing is already marked as mailed or not sent.")
    if provider_mailing(mailing) is not None:
        raise PrintMailError("This mailing was already sent through the service.")
    live = cfg.live
    if live and category is None:
        raise PrintMailError("Choose the expense line for the service's invoice.")
    sender = sender_address()
    the_plan = plan(mailing, receipt=receipt, render=False)
    shown_cents = _estimate_shown(the_plan, job)
    if job is not None:
        job.keep_accepted(the_plan, receipt=receipt)
    _refuse_plan(the_plan)
    letters = {letter["index"]: letter for letter in papermail.letters(mailing)}

    # 1. Every letter to Click2Mail; on a failure, cancel what was submitted
    # (and a job whose submit may have gone through).
    sent: list[tuple[PlannedPiece, str, str]] = []
    try:
        for piece in the_plan.pieces:
            letter = letters[piece.group]
            if job is not None:
                prior = job.prior(piece)
                if prior is not None:
                    sent.append(prior)
                    continue
            try:
                made = service_letter(mailing, letter, final=True)
            except papermail.PaperMailError as exc:  # the submitted ones are canceled below
                raise _LetterNotMade(str(exc)) from exc
            if not recipient_check.printed_for(made.pdf, _recipient(letter)):  # D-RIGHT-HOME
                raise _LetterNotMade(f"{postgrid.FAILURE_WORDS['wrong_page']}.")
            pdf_bytes, piece.pages = made.pdf, made.pages
            piece.set_price(receipt)
            key = job.key(piece) if job is not None else uuid.uuid4().hex
            _refuse_held(mailing, sent)
            if job is not None:
                job.starting(piece, live=live)
            order = click2mail.create_letter(
                to=_recipient(letter),
                sender=sender,
                pdf_bytes=pdf_bytes,
                mailing_class=piece.mailing_class,
                double_sided=double_sided,
                reference=f"portal-{key[:20]}",
            )
            sent.append((piece, key, order.id))
            if job is not None:
                job.accepted(piece, key, order.id)
    except click2mail.Click2MailError as exc:
        job_ids = [job_id for _p, _k, job_id in sent]
        if exc.job_id:
            job_ids.append(exc.job_id)
        left = _click2mail_uncanceled(job_ids)
        cancelled = len(job_ids) - len(left)
        if job is not None:
            # No idempotency key at Click2Mail: never sent again, canceled now.
            # A job without a number here was never submitted, so never mailed.
            job.never_taken()
            job.cancelled = cancelled
            job.left = left if live else []
        note = ""
        if job_ids:
            rest = "" if cancelled == len(job_ids) else "; cancel the rest in Click2Mail's job list"
            note = (
                f" {cancelled} of {len(job_ids)} letter(s) already with Click2Mail were "
                f"canceled{rest}."
            )
        raise PrintMailError(f"Click2Mail: {exc.words}.{note} Nothing was recorded.") from exc

    return _record_estimated(
        mailing,
        which=CLICK2MAIL,
        sent=sent,
        live=live,
        letters=the_plan.letters,
        skipped=[x["index"] for x in the_plan.skipped],
        receipt=receipt,
        double_sided=double_sided,
        category=category,
        actor=actor,
        request=request,
        shown_cents=shown_cents,
    )


def _click2mail_uncanceled(job_ids: list[str]) -> list[str]:
    left = []
    for job_id in job_ids:
        try:
            click2mail.cancel_job(job_id)
        except click2mail.Click2MailError:
            left.append(job_id)
    return left


CANCELED = "canceled"  # an ERROR event: the service took the letter, then canceled it


def _canceled_later(piece: ProviderPiece, status: str) -> bool:
    """PostGrid or Click2Mail canceled a letter it had accepted: nobody gets
    it, so it is a letter that was not sent, on My items until someone deals
    with it (#689). The portal's own cancellations keep no piece."""
    if status != click2mail.CANCELLED:
        return False
    return _record(piece, ProviderPieceEvent.ERROR, CANCELED)


def _canceled_before() -> int:
    """Letters whose cancellation was read before the portal pointed it out (0.197.0):
    they are final, so no later read would."""
    since = timezone.now() - datetime.timedelta(days=POLL_DAYS)
    status = ProviderPieceEvent.objects.filter(
        field=ProviderPieceEvent.STATUS, value=click2mail.CANCELLED
    )
    pointed_out = ProviderPieceEvent.objects.filter(field=ProviderPieceEvent.ERROR)
    pieces = (
        ProviderPiece.objects.filter(created_at__gte=since, pk__in=status.values("piece_id"))
        .exclude(pk__in=pointed_out.values("piece_id"))
        .exclude(provider_mailing__provider=DOCUPOST)
    )
    return sum(_canceled_later(piece, click2mail.CANCELLED) for piece in pieces)


def _read_click2mail(piece: ProviderPiece) -> int:
    """A Click2Mail job's status, then its newest USPS scan (a certified
    piece: its certified tracking, with the USPS tracking number)."""
    order = click2mail.get_job(piece.order_id)
    with transaction.atomic():
        new = _record(piece, ProviderPieceEvent.STATUS, order.status)
        new += _canceled_later(piece, order.status)
    if order.status not in (click2mail.CREATED, click2mail.SUBMITTED, click2mail.CANCELLED):
        certified = piece.copy == ProviderPiece.CERTIFIED
        scan, number = click2mail.tracking(piece.order_id, certified=certified)
        field_ = ProviderPieceEvent.CARRIER if certified else ProviderPieceEvent.IMB
        new += _record(piece, field_, scan, number)
        if scan == click2mail.RETURNED and certified:
            new += _record(piece, ProviderPieceEvent.IMB, scan)
        if scan == click2mail.DELIVERED:
            new += _record(piece, ProviderPieceEvent.STATUS, click2mail.DELIVERED)
    return new


# --- DocuPost (owner 2026-11-30) ---------------------------------------------------------


def _paragraphs(text: str) -> str:
    from django.utils.html import escape

    blocks = [b.strip() for b in (text or "").replace("\r", "").split("\n\n") if b.strip()]
    return "".join(
        "<p>" + "<br>".join(escape(line) for line in block.split("\n")) + "</p>" for block in blocks
    )


LOGO_HEIGHT_PX = 44


def _logo_html(budget: int) -> str:
    """The association's logo for an HTML letter (owner 2026-11-30): the
    sanitised SVG inline (community.branding keeps only safe elements), else
    the PNG as a data URI, sized to the letterhead; "" when there is none or
    it would not fit in ``budget`` characters (the letter then has the name
    only, never refused for its logo)."""
    import base64
    import re

    from community import branding

    info = branding.logo("lockup")
    try:
        data = branding.logo_bytes()
    except OSError:  # a missing logo file means no logo, not no letter
        return ""
    if info.content_type == "image/svg+xml":
        svg = data.decode("utf-8", "replace")
        svg = re.sub(r"<\?xml[^>]*\?>", "", svg).strip()
        svg = re.sub(r"\s(width|height)=\"[^\"]*\"", "", svg, count=2)
        svg = svg.replace("<svg", f'<svg height="{LOGO_HEIGHT_PX}"', 1)
        html = svg
    else:
        png = branding.logo_png()
        if not png:
            return ""
        uri = "data:image/png;base64," + base64.b64encode(png).decode()
        html = f'<img src="{uri}" height="{LOGO_HEIGHT_PX}" alt="">'
    return html if len(html) <= budget else ""


def letter_html(mailing: Mailing, letter: dict) -> str:
    """One letter as DocuPost prints it: the portal's own words, escaped, as
    HTML (DocuPost's upload links are for a person in a browser and a PDF link
    would have to be public, D79), under an HTML letterhead like the PDFs'
    (Helvetica, black, 11 pt; owner 2026-11-30): the logo at the left, the
    association's name and return address beside it, a rule beneath. DocuPost
    addresses the envelope itself."""
    from django.utils.html import escape

    from community import branding

    name, lines = papermail.return_lines()
    text = papermail.rendered_text(mailing, letter)
    address = "<br>".join(escape(line) for line in lines[1:] if line)
    signature = "<br>".join(escape(line) for line in text["signature"])
    show_name = branding.logo("lockup").show_name
    name_html = f'<div style="font-size:14pt;font-weight:bold">{escape(name)}</div>'
    body = (
        f"<p>{escape(text['date'])}</p>"
        f"<p><strong>RE: {escape(text['subject'])}</strong></p>"
        f"<p>Dear {escape(text['salutation'])}:</p>"
        f"{_paragraphs(text['body'])}"
        f"<p>{signature}</p></div>"
    )

    def page(logo: str) -> str:
        # The name is printed unless the logo shown already contains it.
        title = name_html if (show_name or not logo) else ""
        logo_cell = (
            f'<td style="vertical-align:middle;padding:0 12px 0 0;width:1%">{logo}</td>'
            if logo
            else ""
        )
        return (
            '<div style="font-family:Helvetica,Arial,sans-serif;font-size:11pt;'
            'line-height:1.36;color:#000;margin:0 0.25in">'
            '<table style="border-collapse:collapse;width:100%;margin:0 0 6px"><tr>'
            f"{logo_cell}"
            f'<td style="vertical-align:middle">{title}'
            f'<div style="font-size:9pt">{address}</div></td>'
            "</tr></table>"
            '<hr style="border:0;border-top:1px solid #000;margin:0 0 14px">'
            f"{body}"
        )

    plain = page("")
    budget = docupost.MAX_HTML - len(plain) - 200  # the logo cell's own markup
    return page(_logo_html(budget)) if budget > 0 else plain


def _extra_service(copy: str, mailing_class: str) -> str:
    if copy != ProviderPiece.CERTIFIED:
        return ""
    return (
        docupost.CERTIFIED_RECEIPT
        if mailing_class == postgrid.CERTIFIED_RECEIPT
        else docupost.CERTIFIED
    )


@dataclass
class Quote:
    """DocuPost's exact prices for a mailing, per kind of piece."""

    pieces: list[PlannedPiece]
    unit_cents: dict[tuple[int, str], int]
    total_cents: int
    estimated_delivery: str
    balance_cents: int | None
    skipped: list = field(default_factory=list)


def quote(mailing: Mailing, *, receipt: bool = True, double_sided: bool | None = None) -> Quote:
    """Ask DocuPost what sending ``mailing`` costs (sends nothing). Raises
    PrintMailError in plain words when it cannot be quoted."""
    if double_sided is None:
        double_sided = double_sided_default()
    the_plan = plan(mailing, receipt=receipt, render=True)
    _refuse_plan(the_plan)
    counts: dict[tuple[int, str], int] = {}
    for piece in the_plan.pieces:
        key = (piece.pages, _extra_service(piece.copy, piece.mailing_class))
        counts[key] = counts.get(key, 0) + 1
    units: dict[tuple[int, str], int] = {}
    total = 0
    delivery = ""
    try:
        for (pages, extra), quantity in sorted(counts.items()):
            q = docupost.quote_letter(
                pages=pages, extra_service=extra, double_sided=double_sided, quantity=quantity
            )
            units[(pages, extra)] = q.unit_cents
            total += q.total_cents
            delivery = delivery or q.estimated_delivery
        balance = refresh_balance()
    except docupost.DocuPostError as exc:
        raise PrintMailError(f"DocuPost could not price this mailing: {exc.words}.") from exc
    for piece in the_plan.pieces:
        piece.tenths = 0  # DocuPost quotes in cents
        piece.cost_cents = units[(piece.pages, _extra_service(piece.copy, piece.mailing_class))]
    return Quote(the_plan.pieces, units, total, delivery, balance, the_plan.skipped)


def refresh_balance() -> int | None:
    """Read DocuPost's prepaid balance now and keep it for the pages."""
    balance = docupost.balance_cents()
    state = PrintMailState.get()
    state.docupost_balance_cents = balance
    state.docupost_balance_at = timezone.now()
    state.save(update_fields=["docupost_balance_cents", "docupost_balance_at"])
    return balance


def low_balance_cents() -> int:
    from community.rules import rule

    return int(rule("print_mail.docupost_low_balance_cents") or 0)


def _send_docupost(
    mailing: Mailing,
    *,
    actor,
    category=None,
    receipt: bool = True,
    double_sided: bool = False,
    quoted_cents: int | None = None,
    request=None,
    job=None,
) -> Result:
    require(actor, "mail.print")
    if not feature_on(request):
        raise PrintMailError("The print and mail service is switched off (Features).")
    cfg = docupost.config()
    if not cfg.configured:
        raise PrintMailError(f"DocuPost cannot be used: {cfg.problem}.")
    from comms import mailhold

    mailhold.refuse_paper(  # D173: the pre-launch message hold
        live=True, service="docupost", error=lambda: PrintMailError(mailhold.PAPER_REFUSED)
    )
    from core import environment

    if environment.mail_live_refused():
        raise PrintMailError(environment.DOCUPOST_REFUSED)
    if papermail.carries_enclosure(mailing):
        raise PrintMailError(ENCLOSURE_REFUSED.format(name=provider_name(DOCUPOST)) + ".")
    refuse_own(mailing, actor=actor, request=request)
    if papermail.closing_event(mailing) is not None:
        raise PrintMailError("This mailing is already marked as mailed or not sent.")
    if provider_mailing(mailing) is not None:
        raise PrintMailError("This mailing was already sent through the service.")
    if category is None:
        raise PrintMailError("Choose the expense line for DocuPost's invoice.")
    sender = sender_address()
    letters = {letter["index"]: letter for letter in papermail.letters(mailing)}
    the_quote = quote(mailing, receipt=receipt, double_sided=double_sided)
    if quoted_cents is None or quoted_cents != the_quote.total_cents:
        raise PrintMailError(
            "DocuPost's price for this mailing is now "
            f"{_dollars(the_quote.total_cents)}: look at it again and send."
        )
    if the_quote.balance_cents is not None and the_quote.total_cents > the_quote.balance_cents:
        raise PrintMailError(
            f"The DocuPost balance ({_dollars(the_quote.balance_cents)}) is less than this "
            f"mailing's price ({_dollars(the_quote.total_cents)}): add funds in DocuPost, then "
            "send again."
        )
    htmls = {}
    for index, letter in letters.items():
        htmls[index] = letter_html(mailing, letter)
        if len(htmls[index]) > docupost.MAX_HTML:
            raise PrintMailError(
                f"The letter to {letter['lot'].label} is too long for DocuPost (it takes letters "
                "up to about two pages of text): print this mailing instead."
            )
    collection_letter = case_letter(mailing)
    charge_on_accept = False
    if collection_letter is not None:
        from ledger import collection_costs

        charge_on_accept = collection_costs.allowed()[0]

    # 1. Every letter queued at DocuPost; on a failure, cancel what was queued
    # (a queued letter can always be cancelled, and is never charged).
    sent: list[tuple[PlannedPiece, str, str]] = []
    uncertain: list[str] = []  # failed there, but perhaps mailed: a person looks
    try:
        for piece in the_quote.pieces:
            if job is not None:
                prior = job.prior(piece)
                if prior is not None:
                    sent.append(prior)
                    continue
            _refuse_held(mailing, sent)
            if job is not None:
                job.starting(piece, live=True)  # Sandbox Mode shows only later
            key = job.key(piece) if job is not None else uuid.uuid4().hex
            queued = _docupost_create_with_retry(
                to=_recipient(letters[piece.group]),
                sender=sender,
                html=htmls[piece.group],
                extra_service=_extra_service(piece.copy, piece.mailing_class),
                double_sided=double_sided,
                idempotency_key=key,
                description=f"Paper mail {mailing.pk}, letter {piece.group + 1} ({piece.copy})",
            )
            if queued.status in ("failed", "canceled"):  # asked for with its earlier key
                error = docupost.DocuPostError(
                    "canceled" if queued.status == "canceled" else queued.error_code or "rejected"
                )
                if queued.error_code == docupost.UNCERTAIN:
                    uncertain.append(queued.id)
                error.number_known = True
                raise error
            sent.append((piece, key, queued.id))
            if job is not None:
                job.accepted(piece, key, queued.id)
    except docupost.DocuPostError as exc:
        if job is not None:
            job.interrupted(exc, retry_ok=True)  # raises to try again later
        left = _docupost_uncanceled([letter_id for _p, _k, letter_id in sent])
        cancelled = len(sent) - len(left)
        if job is not None:
            job.cancelled = cancelled
            job.left = [*left, *uncertain]
        note = ""
        if sent:
            note = (
                f" {cancelled} of {len(sent)} letter(s) already queued were canceled"
                + ("" if cancelled == len(sent) else "; cancel the rest on DocuPost's dashboard")
                + "."
            )
        raise PrintMailError(f"DocuPost: {exc.words}.{note} Nothing was recorded.") from exc

    # 2. Record it; the mailing is marked, the invoice entered and a notice's
    # cost charged once DocuPost has accepted every letter (``settle``).
    with transaction.atomic():
        locks.lock(Mailing, mailing.pk)
        if papermail.closing_event(mailing) is not None or provider_mailing(mailing):
            raise PrintMailError("This mailing was marked meanwhile; cancel on DocuPost.")
        row = ProviderMailing.objects.create(
            mailing=mailing,
            provider=DOCUPOST,
            live=False,
            certified_receipt=receipt,
            double_sided=double_sided,
            pieces_count=len(sent),
            estimated_cents=the_quote.total_cents,
            category=category,
            sent_by=actor,
            charge_on_accept=charge_on_accept,
        )
        for piece, key, letter_id in sent:
            created = ProviderPiece.objects.create(
                provider_mailing=row,
                group=piece.group,
                lot_id=piece.lot.pk,
                copy=piece.copy,
                mailing_class=_extra_service(piece.copy, piece.mailing_class)
                or docupost.FIRST_CLASS,
                idempotency_key=key,
                order_id=letter_id,
                pages=piece.pages,
                cost_cents=piece.cost_cents,
            )
            ProviderPieceEvent.objects.create(
                piece=created, field=ProviderPieceEvent.STATUS, value="queued"
            )
        record_event(
            "mailing.service_sent",
            actor=actor,
            request=request,
            target=mailing,
            metadata={
                "provider": DOCUPOST,
                "letters": len(letters),
                "pieces": len(sent),
                "skipped": ",".join(str(x["index"]) for x in the_quote.skipped),
                "quoted_cents": the_quote.total_cents,
                "charge_on_accept": charge_on_accept,
            },
        )
    return Result(
        row,
        None,
        len(sent),
        the_quote.total_cents,
        provider=DOCUPOST,
        estimated_delivery=the_quote.estimated_delivery,
    )


def _dollars(value: int | None) -> str:
    from core.money import format_cents

    return format_cents(value or 0)


def _docupost_create_with_retry(**kwargs) -> docupost.Piece:
    """One retry with the same idempotency key after a network or server
    error: DocuPost answers it with the first letter, never a second one."""
    try:
        return docupost.create_letter(**kwargs)
    except docupost.DocuPostError as exc:
        if not exc.transient:
            raise
        try:
            return docupost.create_letter(**kwargs)
        except docupost.DocuPostError as again:
            again.maybe_taken = again.maybe_taken or exc.maybe_taken  # the first try
            raise


def _docupost_uncanceled(letter_ids: list[str]) -> list[str]:
    left = []
    for letter_id in letter_ids:
        try:
            docupost.cancel_letter(letter_id)
        except docupost.DocuPostError:
            left.append(letter_id)
    return left


# --- Status -------------------------------------------------------------------------------


def _record(
    piece: ProviderPiece, field_: str, value: str, tracking: str = "", recorded_by=None
) -> bool:
    if not value:
        return False
    if ProviderPieceEvent.objects.filter(piece=piece, field=field_, value=value).exists():
        return False
    try:
        with transaction.atomic():
            ProviderPieceEvent.objects.create(
                piece=piece,
                field=field_,
                value=value[:40],
                tracking_number=tracking[:40],
                recorded_by=recorded_by,
            )
    except IntegrityError:
        return False
    return True


def open_pieces() -> list[ProviderPiece]:
    since = timezone.now() - datetime.timedelta(days=POLL_DAYS)
    with system_access("service pieces"):
        final = ProviderPieceEvent.objects.filter(
            field=ProviderPieceEvent.STATUS,
            value__in=(
                *postgrid.FINAL_STATUSES,
                *docupost.FINAL_STATUSES,
                *click2mail.FINAL_STATUSES,
            ),
        ).values("piece_id")
        return list(
            ProviderPiece.objects.filter(created_at__gte=since)
            .exclude(pk__in=final)
            .select_related("provider_mailing")
        )


def poll() -> dict:
    """Read every letter not yet final once; store each new status once. A
    DocuPost mailing whose letters are all accepted, failed or cancelled is
    then settled (``settle``)."""
    state = PrintMailState.get()
    state.last_poll_at = timezone.now()
    new = checked = 0
    failure = ""
    stopped: set[str] = set()
    with system_access("service status"):
        new += _canceled_before()
        for piece in open_pieces():
            which = piece.provider_mailing.provider
            if which in stopped:
                continue
            try:
                if which == DOCUPOST:
                    new += _read_docupost(piece, state)
                elif which == CLICK2MAIL:
                    new += _read_click2mail(piece)
                else:
                    order = postgrid.get_letter(piece.order_id)
                    with transaction.atomic():
                        new += _record(piece, ProviderPieceEvent.STATUS, order.status)
                        new += _canceled_later(piece, order.status)
                    new += _record(piece, ProviderPieceEvent.IMB, order.imb_status)
                    new += _record(
                        piece,
                        ProviderPieceEvent.CARRIER,
                        order.carrier_status,
                        order.tracking_number,
                    )
            except (
                postgrid.PostGridError,
                docupost.DocuPostError,
                click2mail.Click2MailError,
            ) as exc:
                failure = exc.code
                if exc.code in ("auth", "bad_key", "not_configured"):
                    stopped.add(which)
                continue
            checked += 1
        if POSTGRID not in stopped:  # board letters keep their own records (D-LETTER-TRACK)
            from documents import letter_tracking

            read = letter_tracking.read_all()
            checked, new = checked + read.checked, new + read.new
            failure = read.failure or failure
    state.last_checked = checked
    if failure:
        state.last_failure_at, state.last_failure = timezone.now(), failure
    else:
        state.last_success_at = timezone.now()
    state.save()
    settled = 0
    if docupost.config().configured:
        with system_access("service settlement"):
            for row in unsettled():
                try:
                    settled += settle(row) is not None
                except Exception as exc:  # one mailing never stops the others
                    logger.warning(
                        "print_mail.settle_failed", extra={"exc_type": type(exc).__name__}
                    )
        with contextlib.suppress(docupost.DocuPostError):
            refresh_balance()
    return {"checked": checked, "new": new, "failure": failure, "settled": settled}


def _read_docupost(piece: ProviderPiece, state: PrintMailState) -> int:
    letter = docupost.get_letter(piece.order_id)
    # All of one answer or none of it: a failure kept without its reason could never be
    # marked by hand (catch-up #499).
    with transaction.atomic():
        return _keep_docupost(piece, state, letter)


def _keep_docupost(piece: ProviderPiece, state: PrintMailState, letter) -> int:
    new = _record(piece, ProviderPieceEvent.STATUS, letter.status)
    if letter.status == "accepted" or letter.delivery_status:
        if letter.cost_cents is not None:
            new += _record(piece, ProviderPieceEvent.COST, str(letter.cost_cents))
        if letter.sandbox is not None:
            new += _record(piece, ProviderPieceEvent.SANDBOX, "true" if letter.sandbox else "false")
            state.docupost_sandbox = letter.sandbox
    if letter.delivery_status:
        new += _record(
            piece, ProviderPieceEvent.CARRIER, letter.delivery_status, letter.tracking_number
        )
        if letter.delivery_status == docupost.DELIVERED:
            new += _record(piece, ProviderPieceEvent.STATUS, docupost.DELIVERED)
    if letter.status in ("failed", "canceled"):
        new += _record(piece, ProviderPieceEvent.ERROR, letter.error_code or letter.status)
    return new


def _events(pieces: list[ProviderPiece]) -> dict[int, dict[str, list[str]]]:
    out: dict[int, dict[str, list[str]]] = {p.pk: {} for p in pieces}
    for e in ProviderPieceEvent.objects.filter(piece__in=[p.pk for p in pieces]).order_by(
        "recorded_at", "id"
    ):
        out[e.piece_id].setdefault(e.field, []).append(e.value)
    return out


def unsettled() -> list[ProviderMailing]:
    with system_access("service settlement"):
        done = ProviderSettlement.objects.values("provider_mailing_id")
        return list(ProviderMailing.objects.filter(provider=DOCUPOST).exclude(pk__in=done))


def _settles_as(sender):
    """Who records a settlement: the person who clicked Send, or the portal
    once they may no longer send mail (the letters are with the service either
    way). The records name the sender in both cases, so they still can't
    approve the invoice they caused."""
    may = ("mail.print", "invoice.enter")
    if sender is not None and all(policy.can(sender, action) for action in may):
        return sender
    return SYSTEM


def settle(row: ProviderMailing) -> ProviderSettlement | None:
    """Once every letter of a DocuPost mailing is accepted, failed or
    cancelled: mark the mailing (mailed, or not sent when DocuPost mailed
    nothing for real), enter DocuPost's invoice for the actual cost of the
    letters mailed outside Sandbox Mode, and charge a collection notice's
    actual cost to the owner's account when the person who clicked Send did
    so with the board's rule set. All in the name of that person."""
    with system_access("service settlement"):
        pieces = list(ProviderPiece.objects.filter(provider_mailing=row))
        events = _events(pieces)
    live = sandbox = failed = 0
    actual = 0
    for p in pieces:
        own = events.get(p.pk, {})
        statuses = set(own.get(ProviderPieceEvent.STATUS, []))
        if statuses & {"failed", "canceled"}:
            failed += 1
            continue
        if not statuses & {"accepted", docupost.DELIVERED}:
            return None  # still on its way
        if "true" in own.get(ProviderPieceEvent.SANDBOX, []):
            sandbox += 1
            continue
        cost = own.get(ProviderPieceEvent.COST, [])
        if not cost:
            return None  # accepted, its cost not read yet
        live += 1
        actual += int(cost[-1])
    mailing = row.mailing
    actor = _settles_as(row.sent_by)
    invoice = None
    charged = 0
    problem = ""
    with transaction.atomic():
        locks.lock(Mailing, mailing.pk)
        if ProviderSettlement.objects.filter(provider_mailing=row).exists():
            return None
        if papermail.closing_event(mailing) is None and (live or sandbox):
            if not live:
                papermail.record_mailed(
                    mailing, actor=actor, discard=True, by_service=True, sender=row.sent_by
                )
            elif not failed or (partial_ok(mailing) and not uncertain_letters(mailing)):
                papermail.record_mailed(
                    mailing,
                    actor=actor,
                    mailed_on=timezone.localdate(),
                    by_service=True,
                    sender=row.sent_by,
                )
            # Else a notice every owner must get, not sent to some: it is
            # marked mailed once a person has dealt with each letter that
            # failed (``mark_checked``). Statements wait only for a letter that
            # DocuPost could not confirm (#574).
        if live and actual > 0 and row.category_id:
            from operations import services as ops

            invoice = ops.create_invoice(
                vendor=_vendor(actor=actor, request=None, which=DOCUPOST),
                number=f"DP-{mailing.pk}",
                invoice_date=timezone.localdate(),
                amount_cents=actual,
                category=row.category,
                description=(
                    f"Print and mail: {live} piece(s) of paper mail {mailing.pk}, the cost "
                    "DocuPost charged to the prepaid balance."
                ),
                actor=actor,
                request=None,
                sender=row.sent_by,
            )
        letter = case_letter(mailing)
        if letter is not None and live and row.charge_on_accept and actual > 0:
            from ledger import collection_costs

            # Its own savepoint: a refusal (rule since withdrawn, case
            # closed) leaves the mailing settled and says why.
            try:
                collection_costs.charge(
                    letter,
                    actual,
                    how="service",
                    mailing_id=mailing.pk,
                    actor=actor,
                    sender=row.sent_by,
                )
                charged = actual
            except collection_costs.MailingCostError as exc:
                problem = str(exc)[:300]
        settlement = ProviderSettlement.objects.create(
            provider_mailing=row,
            charged_cents=charged,
            charge_problem=problem,
            live_pieces=live,
            sandbox_pieces=sandbox,
            failed_pieces=failed,
            actual_cents=actual,
            invoice=invoice,
        )
        # The letters that failed may all have been dealt with already.
        _complete_notice(row, actor=actor, request=None, sender=row.sent_by)
        if invoice is not None:
            _authorize(invoice, row, shown_cents=row.estimated_cents)
    record_event(
        "mailing.service_settled",
        actor=None if actor is SYSTEM else actor,
        target=mailing,
        metadata={
            "provider": DOCUPOST,
            "live": live,
            "sandbox": sandbox,
            "failed": failed,
            "actual_cents": actual,
            "invoice_id": invoice.pk if invoice else None,
            "charged_cents": charged,
        },
    )
    return settlement


def piece_rows(row: ProviderMailing) -> list[dict]:
    """For the mailing page: each piece with its latest words and tracking."""
    from community.models import Lot

    with system_access("service pieces"):
        pieces = list(ProviderPiece.objects.filter(provider_mailing=row))
        events = list(
            ProviderPieceEvent.objects.filter(piece__in=[p.pk for p in pieces]).order_by(
                "recorded_at", "id"
            )
        )
        lots = {lot.pk: lot for lot in Lot.objects.filter(pk__in={p.lot_id for p in pieces})}
    notice = not partial_ok(row.mailing)
    waits = notice and papermail.closing_event(row.mailing) is None
    by_piece: dict[int, list] = {}
    for e in events:
        by_piece.setdefault(e.piece_id, []).append(e)
    out = []
    for p in pieces:
        own = by_piece.get(p.pk, [])
        status = [e for e in own if e.field == ProviderPieceEvent.STATUS]
        imb = [e for e in own if e.field == ProviderPieceEvent.IMB]
        tracking = next((e.tracking_number for e in reversed(own) if e.tracking_number), "")
        checked = any(e.field == ProviderPieceEvent.CHECKED for e in own)
        if row.provider == DOCUPOST:
            carrier = [e for e in own if e.field == ProviderPieceEvent.CARRIER]
            latest = (carrier or status)[-1].value if (carrier or status) else ""
            errors = [e.value for e in own if e.field == ProviderPieceEvent.ERROR]
            costs = [e.value for e in own if e.field == ProviderPieceEvent.COST]
            words = docupost.STATUS_WORDS.get(latest, latest or "Sent")
            if errors:
                words = f"Not sent: {docupost.PIECE_ERROR_WORDS.get(errors[-1], errors[-1])}"
            out.append(
                {
                    "piece": p,
                    "lot": lots.get(p.lot_id),
                    "words": words,
                    "returned": False,
                    "failed": bool(errors),
                    # Marking it is part of marking the notice mailed.
                    "completes": bool(errors) and waits,
                    "by_hand": bool(errors) and notice and checked,
                    # It may have been mailed all the same (#574).
                    "uncertain": bool(errors) and errors[-1] == docupost.UNCERTAIN,
                    "checked": checked,
                    "tracking": tracking,
                    "cost_cents": int(costs[-1]) if costs else None,
                }
            )
            continue
        if row.provider == CLICK2MAIL:
            imb = imb or [e for e in own if e.field == ProviderPieceEvent.CARRIER]
        latest = (imb or status)[-1].value if (imb or status) else ""
        words = (click2mail if row.provider == CLICK2MAIL else postgrid).STATUS_WORDS
        canceled = any(e.field == ProviderPieceEvent.ERROR for e in own)
        if canceled:
            words = {**words, latest: f"Not sent: {provider_name(row.provider)} canceled it"}
        out.append(
            {
                "piece": p,
                "lot": lots.get(p.lot_id),
                "words": words.get(latest, latest or "Sent"),
                "returned": any(e.value == postgrid.RETURNED for e in imb),
                "failed": canceled,
                "checked": checked,
                "tracking": tracking,
                "cost_cents": None,
            }
        )
    return out


def failed_pieces() -> list[dict]:
    """Letters the service did not send (DocuPost failed; PostGrid or
    Click2Mail canceled), not yet marked checked. ``charged_cents``: a mailing
    cost still on the owner's account for that mailing."""
    with system_access("service pieces"):
        failed = set(
            ProviderPieceEvent.objects.filter(field=ProviderPieceEvent.ERROR).values_list(
                "piece_id", flat=True
            )
        )
        checked = set(
            ProviderPieceEvent.objects.filter(
                field=ProviderPieceEvent.CHECKED, piece_id__in=failed
            ).values_list("piece_id", flat=True)
        )
        pieces = list(
            ProviderPiece.objects.filter(pk__in=failed - checked).select_related("provider_mailing")
        )
        uncertain = set(
            ProviderPieceEvent.objects.filter(
                piece__in=pieces, field=ProviderPieceEvent.ERROR, value=docupost.UNCERTAIN
            ).values_list("piece_id", flat=True)
        )
    from community.models import Lot

    with system_access("homes of letters not sent"):
        lots = {lot.pk: lot for lot in Lot.objects.filter(pk__in={p.lot_id for p in pieces})}
    from ledger import collection_costs

    charged = collection_costs.charged_for({p.provider_mailing.mailing_id for p in pieces})
    return [
        {
            "piece": p,
            "lot": lots.get(p.lot_id),
            "uncertain": p.pk in uncertain,
            "charged_cents": charged.get(p.provider_mailing.mailing_id, 0),
        }
        for p in pieces
    ]


def balance_summary() -> dict | None:
    """DocuPost's balance as last read, for the pages (None unless DocuPost
    is the board's choice and has its token)."""
    if provider() != DOCUPOST or not docupost.config().configured:
        return None
    state = PrintMailState.get()
    balance = state.docupost_balance_cents
    return {
        "cents": balance,
        "at": state.docupost_balance_at,
        "low": balance is not None and balance < low_balance_cents(),
        "threshold_cents": low_balance_cents(),
    }


def returned_pieces() -> list[dict]:
    """Letters USPS returned to the association, not yet marked checked."""
    with system_access("service pieces"):
        returned = set(
            ProviderPieceEvent.objects.filter(
                field=ProviderPieceEvent.IMB, value=postgrid.RETURNED
            ).values_list("piece_id", flat=True)
        )
        checked = set(
            ProviderPieceEvent.objects.filter(
                field=ProviderPieceEvent.CHECKED, piece_id__in=returned
            ).values_list("piece_id", flat=True)
        )
        pieces = list(
            ProviderPiece.objects.filter(pk__in=returned - checked).select_related(
                "provider_mailing"
            )
        )
    from community.models import Lot

    with system_access("homes of returned letters"):
        lots = {lot.pk: lot for lot in Lot.objects.filter(pk__in={p.lot_id for p in pieces})}
    return [{"piece": p, "lot": lots.get(p.lot_id)} for p in pieces]


def uncertain_letters(mailing: Mailing) -> bool:
    """DocuPost says a letter failed but not whether it was mailed all the
    same: nobody has looked at its dashboard and marked the letter yet."""
    with system_access("service pieces"):
        looked = ProviderPieceEvent.objects.filter(field=ProviderPieceEvent.CHECKED)
        return (
            ProviderPieceEvent.objects.filter(
                piece__provider_mailing__mailing=mailing,
                field=ProviderPieceEvent.ERROR,
                value=docupost.UNCERTAIN,
            )
            .exclude(piece_id__in=looked.values("piece_id"))
            .exists()
        )


def all_canceled(mailing: Mailing, part: Mailing | None = None) -> bool:
    """The service took this mailing's letters and then canceled every one (#689). ``part``:
    only the letters to that mailing's homes, when ``mailing`` carried it with others."""
    with system_access("service settlement"):
        rows = ProviderPiece.objects.filter(provider_mailing__mailing=mailing)
        if part is not None and part.pk != mailing.pk:
            rows = rows.filter(lot_id__in=[int(g["lot"]) for g in part.groups or []])
        pieces = set(rows.values_list("pk", flat=True))
        canceled = ProviderPieceEvent.objects.filter(
            piece__in=pieces, field=ProviderPieceEvent.ERROR, value=CANCELED
        ).values_list("piece_id", flat=True)
        return bool(pieces) and pieces == set(canceled)


def none_sent(mailing: Mailing) -> bool:
    """The service has finished with this mailing and mailed no letter of it:
    a person marks it, as one never sent through the service. Not while a
    letter may have been mailed all the same (catch-up #499)."""
    if uncertain_letters(mailing):
        return False
    with system_access("service settlement"):
        return ProviderSettlement.objects.filter(
            provider_mailing__mailing=mailing,
            live_pieces=0,
            sandbox_pieces=0,
            failed_pieces__gt=0,
        ).exists()


def completes_notice(piece: ProviderPiece) -> bool:
    """Whether marking this letter as dealt with is part of marking a notice
    every owner must get as mailed: a letter the service did not send. What
    the button and its question say. Of statements, only a letter that DocuPost
    could not confirm, once DocuPost finished with the others (#574)."""
    row = piece.provider_mailing
    if row.provider != DOCUPOST:
        return False
    with system_access("service pieces"):
        errors = ProviderPieceEvent.objects.filter(piece=piece, field=ProviderPieceEvent.ERROR)
        if partial_ok(row.mailing):
            failed = (
                ProviderSettlement.objects.filter(provider_mailing=row).exists()
                and errors.filter(value=docupost.UNCERTAIN).exists()
                and not none_went(row)
            )
        else:
            failed = errors.exists()
    return failed and papermail.closing_event(row.mailing) is None


def none_went(row: ProviderMailing) -> bool:
    """DocuPost mailed none of these letters and refused at least one for certain: a person
    prints and marks the mailing (``none_sent``), also once the unconfirmed ones are looked up."""
    with system_access("service pieces"):
        if ProviderSettlement.objects.filter(provider_mailing=row, live_pieces__gt=0).exists():
            return False
        events = ProviderPieceEvent.objects.filter(piece__provider_mailing=row)
        unsure = events.filter(field=ProviderPieceEvent.ERROR, value=docupost.UNCERTAIN)
        return (
            events.filter(field=ProviderPieceEvent.STATUS, value__in=["failed", "canceled"])
            .exclude(piece_id__in=unsure.values("piece_id"))
            .exists()
        )


def unconfirmed(piece: ProviderPiece) -> bool:
    """Whether DocuPost could not say if this letter was mailed."""
    with system_access("service pieces"):
        return ProviderPieceEvent.objects.filter(
            piece=piece, field=ProviderPieceEvent.ERROR, value=docupost.UNCERTAIN
        ).exists()


def mark_checked(piece: ProviderPiece, *, actor, request=None) -> None:
    require(actor, "mail.print")
    row = piece.provider_mailing
    if completes_notice(piece):
        # As marking the mailing mailed by hand: it starts what follows it.
        refuse_own(row.mailing, actor=actor, request=request, action="mark_mailed")
    with system_access("service pieces"):
        returned = ProviderPieceEvent.objects.filter(
            piece=piece, field=ProviderPieceEvent.IMB, value=postgrid.RETURNED
        ).exists()
        failed = ProviderPieceEvent.objects.filter(
            piece=piece, field=ProviderPieceEvent.ERROR
        ).exists()
        if not (returned or failed):
            raise PrintMailError("This letter was not returned.")
        with transaction.atomic():
            locks.lock(Mailing, row.mailing_id)  # takes turns with ``settle``
            if not _record(piece, ProviderPieceEvent.CHECKED, "address_checked", recorded_by=actor):
                raise PrintMailError("Already marked.")
            _complete_notice(row, actor=actor, request=request)
    record_event(
        "mailing.service_checked",
        actor=actor,
        request=request,
        target=row.mailing,
        metadata={"piece_id": piece.pk},
    )


def _complete_notice(row: ProviderMailing, *, actor, request, sender=None) -> None:
    """Every letter of a settled notice that failed is now dealt with: mark
    the mailing mailed (``settle`` left it open), also when the service sent
    none of them. Inside the caller's transaction, which holds the mailing's lock."""
    settlement = ProviderSettlement.objects.filter(provider_mailing=row).first()
    if settlement is None or not settlement.failed_pieces:
        return
    if papermail.closing_event(row.mailing) is not None:
        return
    events = ProviderPieceEvent.objects.filter(piece__provider_mailing=row)
    if partial_ok(row.mailing):  # they wait only for a letter that may have been mailed
        if none_went(row):
            return  # statements, which no owner waits for: none were sent
        waits = events.filter(field=ProviderPieceEvent.ERROR, value=docupost.UNCERTAIN)
    else:
        waits = events.filter(field=ProviderPieceEvent.STATUS, value__in=["failed", "canceled"])
    failed = set(waits.values_list("piece_id", flat=True))
    checked = set(
        events.filter(field=ProviderPieceEvent.CHECKED).values_list("piece_id", flat=True)
    )
    if failed <= checked:
        papermail.record_mailed(
            row.mailing,
            actor=actor,
            mailed_on=timezone.localdate(),
            request=request,
            by_service=True,
            sender=sender,
        )


def status_summary() -> dict:
    """Counts only, for System status."""
    state = PrintMailState.get()
    with system_access("service status"):
        sent = ProviderMailing.objects.count()
    ok, _problem = configured()
    return {
        "provider": provider_name(),
        "configured": ok,
        "test_mode": test_mode(),
        "balance": balance_summary(),
        "mailings": sent,
        "open": len(open_pieces()),
        "returned": len(returned_pieces()),
        "last_success_at": state.last_success_at,
        "last_failure_at": state.last_failure_at,
        "last_failure": _failure_words(state.last_failure),
    }


def _failure_words(code: str) -> str:
    """The words for a failure code, the chosen service's first (the codes
    are shared: "auth" means a different key for each service)."""
    modules = {POSTGRID: postgrid, DOCUPOST: docupost, CLICK2MAIL: click2mail}
    first = modules.get(provider())
    for module in (first, postgrid, docupost, click2mail):
        if module is not None and code in module.FAILURE_WORDS:
            return module.FAILURE_WORDS[code]
    return code
