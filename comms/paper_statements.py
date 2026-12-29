"""Paper statements (0.55, finance review M3): the periodic statement by post.

Owners on the deed who get no statement email get their statement on paper:
everyone without the email choice (mail, or never answered) and those with no
portal login (0.88.0, owner 2026-12-08: "If the HO hasn't opted into email,
then we should mail everything, including statements"); who exactly is
decided in ``community.services.statement_by_post``. Never both. Paper
statements are therefore always on.

How often is the rule ``statements.paper_frequency`` (monthly or quarterly;
"off" was removed in 0.88.0 and an "off" still stored reads as monthly); a
batch holds only homes with a balance owed unless
``statements.paper_every_home`` says every paper home (0.83.0). When a
period's batch is due, My items says so (once the period's first monthly
charge is posted, so the statement shows it); the board or manager prepares
it on Paper mail. It is an ordinary append-only ``Mailing`` (kind
"statement", one letter per home and postal address, so the paper mail log
records each home), printed on demand as one PDF: a cover list of every
letter, then each home's statement (the same statement as the email's PDF,
with the letterhead and the How to pay block with the mailing address and
the tear-off slip), never stored. Envelopes and labels come from the same
mailing; marking it mailed closes it. One batch per period, unless the
earlier one was marked not sent.

Board and manager only (``mail.print``). Audit events carry counts only.
"""

from __future__ import annotations

import datetime

from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from comms.models import Mailing, MailingAudience, MailingEvent, MailingEventKind, MailingKind
from comms.papermail import PaperMailError
from core import pdf
from core.locks import lock
from core.money import format_cents
from core.policy import SYSTEM, require
from core.scoping import system_access

OFF, MONTHLY, QUARTERLY = "off", "monthly", "quarterly"
BODY = (
    "Your account statement is enclosed. It shows the amount due, how to pay and your "
    "account's recent activity."
)


def body() -> str:
    """The covering letter (owner 2026-12-04): paying online first, then a
    check only while checks are accepted (the slip is on the statement)."""
    from ledger.letters import _online_from
    from payments.services import (
        autopay_on,
        check_lead,
        checks_accepted,
        online_payments_enabled,
    )

    words = [BODY]
    if online_payments_enabled():
        # Before the first portal charge, from which day (0.161 review SIR-3503).
        start = _online_from()
        lead = f"You can pay online{start}" if start else "The quickest way to pay is online"
        words.append(
            f"{lead}: sign in at {pdf.portal_address()} and open My "
            "account, or scan the code on the statement."
            + (" You can also set up autopay there." if autopay_on() else "")
        )
    if checks_accepted():
        words.append(check_lead() + "Send the slip at the foot of the statement with it.")
    return "\n\n".join(words)


def frequency() -> str:
    """Monthly or quarterly: never off since 0.88.0 (owners without the email
    choice get their statement only on paper)."""
    from community.rules import rule

    value = (rule("statements.paper_frequency") or MONTHLY).strip()
    return QUARTERLY if value == QUARTERLY else MONTHLY


def every_paper_home() -> bool:
    """Owner 2026-12-07: "Monthly statements only for people with a balance
    by default, all by option" (rule ``statements.paper_every_home``)."""
    from community.rules import rule

    return bool(rule("statements.paper_every_home"))


def _month_end(year: int, month: int) -> datetime.date:
    nxt = datetime.date(year + (month == 12), month % 12 + 1, 1)
    return nxt - datetime.timedelta(days=1)


def period_for(on: datetime.date, freq: str) -> dict | None:
    """The statement period containing ``on``: key ("2026-11" or "2026-Q4"),
    first and last day and a label. None for an unknown frequency."""
    if freq == MONTHLY:
        start = on.replace(day=1)
        return {
            "key": f"{on.year:04d}-{on.month:02d}",
            "start": start,
            "end": _month_end(on.year, on.month),
            "label": f"{start:%B %Y}",
        }
    if freq == QUARTERLY:
        q = (on.month - 1) // 3
        start = datetime.date(on.year, 3 * q + 1, 1)
        end = _month_end(on.year, 3 * q + 3)
        return {
            "key": f"{on.year:04d}-Q{q + 1}",
            "start": start,
            "end": end,
            "label": f"{start:%B} to {end:%B %Y}",
        }
    return None


OPENING = "opening"  # the go-live opening statements (D169)


def start_of(key: str) -> datetime.date | None:
    """The first day of a period from its key; None for the opening batch."""
    if key == OPENING:
        return None
    year, rest = key.split("-")
    month = 3 * (int(rest[1:]) - 1) + 1 if rest.startswith("Q") else int(rest)
    return datetime.date(int(year), month, 1)


def label_of(key: str) -> str:
    """ "2026-11" -> "November 2026"; "2026-Q4" -> "October to December 2026"."""
    if key == OPENING:
        return "Opening statements"
    try:
        year, rest = key.split("-")
        if rest.startswith("Q"):
            month = 3 * (int(rest[1:]) - 1) + 1
            return period_for(datetime.date(int(year), month, 1), QUARTERLY)["label"]
        return period_for(datetime.date(int(year), int(rest), 1), MONTHLY)["label"]
    except (ValueError, TypeError, KeyError):
        return key


def current(on: datetime.date | None = None) -> dict | None:
    return period_for(on or timezone.localdate(), frequency())


def batch_for(key: str) -> Mailing | None:
    """This period's batch, unless it was marked not sent."""
    with system_access("paper statement batches"):
        discarded = MailingEvent.objects.filter(kind=MailingEventKind.DISCARDED).values(
            "mailing_id"
        )
        return (
            Mailing.objects.filter(kind=MailingKind.STATEMENT, statement_period=key)
            .exclude(pk__in=discarded)
            .order_by("-created_at")
            .first()
        )


def recipients(period: dict) -> list[dict]:
    """The letters this period's batch would hold now: one per home and
    postal address (``community.services.paper_statement_groups``), only
    homes with a balance owed unless the board chose every paper home
    (owner 2026-12-07). Internal: the caller checks ``mail.print``."""
    from community.services import paper_statement_groups

    return _one_owner(_owing_or_asked(paper_statement_groups()))[0]


def covered(period: dict) -> list[tuple[int, list[int]]]:
    """(lot id, person ids) left out of this period's paper statements
    because another owner of the home gets the statement email and the rule
    "one owner by email is enough" is on (owner 2026-12-07)."""
    from community.services import paper_statement_groups

    return _one_owner(_owing_or_asked(paper_statement_groups()))[1]


def _owing_or_asked(groups: list[dict]) -> list[dict]:
    """Unless the board mails every paper home: the homes with a balance owed,
    plus letters where an owner asked for a statement every period even with
    nothing owed (D-PAPERFEE, owner 2026-12-17; each carries the paper fee)."""
    from community.models import ContactProfile
    from ledger.services import homes_owing

    if not groups or every_paper_home():
        return groups
    keep = homes_owing({g["lot"].pk for g in groups})
    rest = [g for g in groups if g["lot"].pk not in keep]
    if not rest:
        return groups
    with system_access("paper statement recipients"):
        asked = set(
            ContactProfile.objects.filter(
                person_id__in={p for g in rest for p in g["people"]},
                statement_every_month=True,
            ).values_list("person_id", flat=True)
        )
    return [g for g in groups if g["lot"].pk in keep or asked & set(g["people"])]


def _one_owner(groups: list[dict]) -> tuple[list[dict], list[tuple[int, list[int]]]]:
    """With the rule on, a home where an owner gets the statement email gets
    no paper statement for its other owners, wherever they live (one
    delivery choice per person since 0.86.0: nobody gets both)."""
    from comms.owner_comms import one_owner_rule
    from community.services import statement_emailed_lots

    on, _citation = one_owner_rule()
    if not on or not groups:
        return groups, []
    emailed = statement_emailed_lots({g["lot"].pk for g in groups})
    if not emailed:
        return groups, []
    kept, left_out = [], []
    for g in groups:
        if g["lot"].pk in emailed:
            left_out.append((g["lot"].pk, list(g["people"])))
        else:
            kept.append(g)
    return kept, left_out


def ready(period: dict) -> bool:
    """The period's first monthly charge is posted (or there is none)."""
    from ledger.services import month_charge_posted

    return month_charge_posted(period["start"].year, period["start"].month)


def status(on: datetime.date | None = None) -> dict | None:
    """For the Paper mail page: this period, its batch if prepared, whether
    the month's charge is posted, and how many letters a batch would hold."""
    period = current(on)
    if period is None:
        return None
    batch = batch_for(period["key"])
    letters = None if batch else len(recipients(period))
    return {**period, "batch": batch, "ready": ready(period), "letters": letters}


def due_item(on: datetime.date | None = None) -> dict | None:
    """For My items (board and manager): this period's batch is not
    prepared yet, the charge is posted and the batch would hold a letter
    (0.88.0 review: some owner gets paper, and, unless the board chose every
    paper home, that home owes; never a home the "one owner by email is
    enough" rule leaves out), so the item never asks for a batch that
    ``prepare`` would refuse. A few queries, whatever the community's size."""
    from comms.owner_comms import one_owner_rule
    from community.services import paper_statement_lots
    from ledger.services import homes_owing

    period = current(on)
    if period is None or batch_for(period["key"]) is not None or not ready(period):
        return None
    paper, emailed, asked = paper_statement_lots()
    if paper and one_owner_rule()[0]:
        paper -= emailed
    if paper and not every_paper_home():
        paper = homes_owing(paper) | (asked & paper)
    return period if paper else None


def asked_lots(lot_ids) -> set[int]:
    """Of ``lot_ids``, homes where an owner on paper asked for a statement
    every period even with nothing owed (D-PAPERFEE)."""
    from community.services import paper_statement_lots

    return paper_statement_lots()[2] & set(lot_ids)


def _fee_snapshot() -> dict:
    """The paper statement fee as it stands, kept on the batch (Aikido PR
    208): its letters print it and recording it mailed charges it."""
    from comms import paper_fee

    return paper_fee.snapshot()


def _saved_groups(groups: list[dict]) -> list[dict]:
    """The batch's letters as saved: the home, its people, and the account
    open when it was prepared (Aikido #53). A batch printed after a sale
    closes still shows that account, so the seller is never mailed the
    buyer's account number, charges or balance."""
    from ledger.accounts import current_account_id

    return [
        {
            "lot": g["lot"].pk,
            "people": list(g["people"]),
            "account": current_account_id(g["lot"].pk),
        }
        for g in groups
    ]


def letter_account(mailing: Mailing, letter: dict) -> int | None:
    """The account one statement letter shows: the one saved when the batch
    was prepared, or (a batch saved before 0.118) the one open on the
    letter's date, never simply today's."""
    from ledger.accounts import account_on

    if letter.get("account"):
        return int(letter["account"])
    return account_on(letter["lot"].pk, mailing.letter_date)


def prepare(*, actor, request=None, on: datetime.date | None = None) -> Mailing:
    """Record this period's batch (append-only) with who it goes to now."""
    require(actor, "mail.print")
    from community.notices import CONSENT_VERSION

    period = current(on)
    if period is None:
        raise PaperMailError("Paper statements are off (Community settings, Notices).")
    with transaction.atomic():
        # One batch per period: serialise on the period without a row lock.
        lock("comms_mailing_statement", period["key"])
        if batch_for(period["key"]) is not None:
            raise PaperMailError(f"The statements for {period['label']} are already prepared.")
        groups = recipients(period)
        if not groups:
            raise PaperMailError(
                f"No home gets a paper statement for {period['label']}: no home whose owners "
                "get paper owes a balance."
                if not every_paper_home()
                else f"No home gets a paper statement for {period['label']}."
            )
        mailing = Mailing.objects.create(
            kind=MailingKind.STATEMENT,
            subject=f"Statements for {period['label']}",
            body=body(),
            audience=MailingAudience.PAPER,
            statement_period=period["key"],
            shared_values=_fee_snapshot(),
            groups=_saved_groups(groups),
            homes_count=len({g["lot"].pk for g in groups}),
            letters_count=len(groups),
            consent_version=CONSENT_VERSION,
            letter_date=timezone.localdate(),
            created_by=None if actor is SYSTEM else actor,
        )
        record_event(
            "mailing.created",
            actor=None if actor is SYSTEM else actor,
            request=request,
            target=mailing,
            metadata={
                "kind": mailing.kind,
                "audience": mailing.audience,
                "letters": mailing.letters_count,
                "homes": mailing.homes_count,
                "consent_version": mailing.consent_version,
            },
        )
    return mailing


def prepare_opening(groups: list[dict], *, opening_on, actor, request=None) -> Mailing:
    """The go-live opening statements on paper (D169): an ordinary
    append-only statement batch (``statement_period`` "opening", the day the
    statements open from in ``shared_values``), printed from Paper mail like
    any other. ``groups`` are ``community.services.paper_mail_groups`` rows
    (the owners who get paper, D44). The board's opening statement run (or a
    re-send for one home) calls it inside its own transaction."""
    require(actor, "mail.print")
    from community.notices import CONSENT_VERSION

    if not groups:
        raise PaperMailError("No owner gets the opening statement on paper.")
    mailing = Mailing.objects.create(
        kind=MailingKind.STATEMENT,
        subject="Opening statements",
        body=body(),
        audience=MailingAudience.PAPER,
        statement_period=OPENING,
        shared_values={"opening_on": opening_on.isoformat(), **_fee_snapshot()},
        groups=_saved_groups(groups),
        homes_count=len({g["lot"].pk for g in groups}),
        letters_count=len(groups),
        consent_version=CONSENT_VERSION,
        letter_date=timezone.localdate(),
        created_by=actor,
    )
    record_event(
        "mailing.created",
        actor=actor,
        request=request,
        target=mailing,
        metadata={
            "kind": mailing.kind,
            "audience": mailing.audience,
            "letters": mailing.letters_count,
            "homes": mailing.homes_count,
            "consent_version": mailing.consent_version,
        },
    )
    return mailing


def _opening_on(mailing: Mailing) -> datetime.date | None:
    if mailing.statement_period != OPENING:
        return None
    try:
        return datetime.date.fromisoformat((mailing.shared_values or {}).get("opening_on", ""))
    except (TypeError, ValueError):
        return timezone.localdate(mailing.created_at)


# --- The printable batch --------------------------------------------------------------

# The cover list on the shared table grid (D180).
_COVER = [(3, ">"), (26, "<"), (pdf.FLEX, "<"), (pdf.MONEY_W, ">")]
_COVER_LINE = [(3, ">"), (pdf.FLEX, "<")]
BLANK = "This page is left blank so the next statement starts on a front side."


def _one_line(text: str) -> str:
    return ", ".join(" ".join(line.split()) for line in (text or "").splitlines() if line.strip())


def batch_pdf(
    mailing: Mailing, *, duplex: bool, first_only: bool = False, only=None
) -> tuple[bytes, int]:
    """(PDF, pages): a cover list, then one statement per letter, each on a
    new sheet (with ``duplex``, a blank back after an odd page count).
    ``only``: the letter indexes to print."""
    from comms import paper_fee
    from comms.papermail import _letters
    from ledger.services import paper_statement_paragraphs

    letters = _letters(mailing)
    if only is not None:
        letters = [x for x in letters if x["index"] in only]
    if first_only:
        letters = letters[:1]
    from comms.papermail import _printing_for_mail

    final = not first_only and _printing_for_mail(mailing, only)
    opening_on = _opening_on(mailing)
    statements = []
    from payments.pay_codes import issuing_for

    for letter in letters:
        with issuing_for(mailing):
            paras, amount = paper_statement_paragraphs(
                letter["lot"],
                names=letter["owner_names"],
                address=letter["address"],
                account=letter_account(mailing, letter),
                paper_fee=paper_fee.letter_words(mailing, letter),
                # Only the copy mailed by hand carries a live pay code (SIR-505):
                # never the preview, a download after the mailing is closed or
                # handed to the print-and-mail service.
                pay_code=final,
                **({"opening_on": opening_on} if opening_on else {}),
            )
        statements.append((letter, paras, amount))
    cover: list = [
        ("title", mailing.subject),
        (
            "normal",
            f"Prepared {mailing.letter_date:%B} {mailing.letter_date.day}, "
            f"{mailing.letter_date.year}: {len(statements)} statement"
            f"{'s' if len(statements) != 1 else ''} to {len({s[0]['lot'].pk for s in statements})}"
            " home(s).",
        ),
        (
            "note",
            "Fold each statement in thirds into a #10 window envelope (the address sits where "
            "Paper mail's window settings put it), or use its envelope or label from Paper mail; "
            "mail them, then mark this batch as mailed on Paper mail. This cover list stays "
            "with the association; do not mail it.",
        ),
        ("gap", ""),
        ("rowhead", pdf.grid(["#", "Home", "Owners", "Amount due"], _COVER)),
    ]
    for n, (letter, _paras, amount) in enumerate(statements, start=1):
        cover.append(
            (
                "row",
                pdf.grid(
                    [
                        n,
                        _one_line(letter["lot"].street_address),
                        letter["owner_names"],
                        format_cents(max(amount, 0)),
                    ],
                    _COVER,
                ),
            )
        )
        cover += [
            ("row", line)
            for line in pdf.grid_rows(["", f"Mail to: {_one_line(letter['address'])}"], _COVER_LINE)
        ]
    if not statements:
        cover.append(("row", pdf.grid(["", "No statements in this batch."], _COVER_LINE)))
    out = list(cover)

    def pad(part: list) -> None:
        if duplex and pdf.page_count(part, margin=_margin()) % 2:
            out.extend([("pagebreak", ""), ("note", BLANK)])

    pad(cover)
    for _letter, paras, _amount in statements:
        out.append(("pagebreak", ""))
        out.extend(paras)
        pad(paras)
    data = pdf.render(out, title=f"Paper mail {mailing.pk}", margin=_margin())
    return data, pdf.page_count(out, margin=_margin())


def statement_part(mailing: Mailing, letter: dict, *, final: bool = False):
    """("flow", paragraphs, margin): one home's statement, printed after its
    covering letter when a print-and-mail service sends the batch. A pay code
    only on the ``final`` copy the service prints, never an estimate or a
    preview (catch-up #329, SIR-512)."""
    from comms import paper_fee
    from ledger.services import paper_statement_paragraphs
    from payments.pay_codes import issuing_for

    opening_on = _opening_on(mailing)
    with issuing_for(mailing):
        paras, _amount = paper_statement_paragraphs(
            letter["lot"],
            names=letter["owner_names"],
            address=letter["address"],
            account=letter_account(mailing, letter),
            paper_fee=paper_fee.letter_words(mailing, letter),
            pay_code=final,
            **({"opening_on": opening_on} if opening_on else {}),
        )
    return ("flow", paras, _margin())


def _margin() -> float:
    from ledger.letters import STATEMENT_MARGIN

    return STATEMENT_MARGIN


# --- The paper mail log per home ------------------------------------------------------


def for_lot(lot_id: int, limit: int = 12) -> list[dict]:
    """The paper statement batches that included this home, newest first,
    with when each was mailed (or not sent). For the board's home account
    page; the caller checks the reader may see that home's account."""
    with system_access("paper statements for a home"):
        mailings = list(
            Mailing.objects.filter(
                kind=MailingKind.STATEMENT, groups__contains=[{"lot": int(lot_id)}]
            ).order_by("-created_at")[:limit]
        )
        events = {
            e.mailing_id: e
            for e in MailingEvent.objects.filter(mailing__in=[m.pk for m in mailings])
        }
        sent = _through_service(mailings)
    out = []
    for m in mailings:
        skipped, by_hand, all_by_hand = _left_behind(m, int(lot_id), sent.get(m.pk))
        out.append(
            {
                "mailing": m,
                "label": label_of(m.statement_period),
                "prepared_on": timezone.localdate(m.created_at),
                "event": events.get(m.pk),
                # The service sent the batch but not every letter of this home
                # (owner 2026-12-04), and nobody mailed what it left.
                "skipped": skipped,
                "by_hand": by_hand,
                "all_by_hand": all_by_hand,
            }
        )
    return out


def _through_service(mailings: list[Mailing]) -> dict[int, tuple]:
    """{mailing id: (the service's record, the combined mailing or None)} of the
    batches a print-and-mail service took, alone or in a combined mailing."""
    from comms.models import CombinedPart, ProviderMailing

    ids = [m.pk for m in mailings]
    inside = {
        p.part_id: p.combined
        for p in CombinedPart.objects.filter(part__in=ids).select_related("combined").order_by("pk")
    }
    rows = {
        r.mailing_id: r
        for r in ProviderMailing.objects.filter(
            mailing__in=[*ids, *{c.pk for c in inside.values()}]
        )
    }
    out = {}
    for pk in ids:
        combined = inside.get(pk) if pk not in rows else None
        row = rows.get(combined.pk if combined is not None else pk)
        if row is not None:
            out[pk] = (row, combined)
    return out


def _left_behind(mailing: Mailing, lot_id: int, sent: tuple | None) -> tuple[bool, object, bool]:
    """(whether a letter of this home was left behind and nobody mailed it, the day the
    last of them was mailed by hand, whether all of them were: else the service sent some)."""
    from comms.models import HeldStatementMark, ProviderPiece

    if sent is None:
        return False, None, False
    row, combined = sent
    mine = {i for i, g in enumerate(mailing.groups or []) if int(g.get("lot") or 0) == lot_id}
    if combined is not None:  # the envelopes its letters are in
        mine = {
            i
            for i, envelope in enumerate(combined.groups or [])
            if any(int(m) == mailing.pk and int(x) in mine for m, x in envelope.get("parts", []))
        }
    with system_access("paper statements for a home"):
        taken = set(
            ProviderPiece.objects.filter(provider_mailing=row).values_list("group", flat=True)
        )
        found = list(
            HeldStatementMark.objects.filter(
                held__provider_mailing=row, held__group__in=mine
            ).select_related("held")
        )
    # Looked at and not needed: nothing of it was mailed, by the service or by hand.
    marks = {m.held.group: timezone.localdate(m.recorded_at) for m in found if not m.not_needed}
    left = mine - taken - set(marks)
    by_hand = max(marks.values()) if marks and not left else None
    return bool(left), by_hand, set(marks) == mine
