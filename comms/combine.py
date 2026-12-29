"""Combined mailings: several prepared Paper mail mailings in one envelope per
home (owner 2026-12-12, D-COMBINE: "multiselect mailings, and send them
together in one mailing per house, rather than double up the postage").

A combined mailing is itself a ``Mailing`` (kind ``combined``), so printing,
envelopes, labels, the print-and-mail service, its invoice, tracking and the
mailed / not sent record all work on it unchanged. Each of its letters is one
envelope: ``groups[i]["parts"]`` lists the ``[mailing id, letter index]`` it
carries, in order (notices first, then letters, then statements). The parts'
own letters are made from their own mailings every time (never stored), so
what goes in the envelope is exactly what each mailing would have sent alone.

What goes together: letters of different mailings to the same home, the same
names and the same mailing address (each mailing already chose who gets paper
and where; nothing here widens that). An envelope holds at most
``MAX_SHEETS`` sheets with the service's address sheet; more pages start a
second envelope to the same address.

What never goes in: certified letters and collection notices (their own
envelope, receipt and cost), a mailing already marked, sent or being sent, a
mailing already in another combined mailing, and a combined mailing.

Closing: when the combined mailing is marked mailed (by hand or by the
service), every part is marked mailed the same day; a test-mode send closes
the parts as not sent, as it does a single mailing; marked not sent by hand,
the parts are let go and can be sent alone or combined again.
"""

from __future__ import annotations

import io
from dataclasses import dataclass, field

from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from comms.models import (
    CombinedPart,
    Mailing,
    MailingAudience,
    MailingEvent,
    MailingEventKind,
    MailingKind,
)
from core import locks
from core.policy import require
from core.scoping import system_access

# shared_values keys of a combined mailing.
PARTS = "combined_parts"  # [mailing ids] in envelope order
DOUBLE_SIDED = "combined_double_sided"  # how the envelopes were packed

# PostGrid: "A maximum of 5 sheets can be in an envelope"; more is charged as
# an overweight package (guides.postgrid.com/print-and-mail/faq, read
# 2026-12-12). Counted with the service's own address sheet.
MAX_SHEETS = 5

# Envelope order: what has a deadline first.
_ORDER = {
    MailingKind.MEETING: 0,
    MailingKind.VOTING: 0,
    MailingKind.BUDGET: 1,
    MailingKind.LETTER: 2,
    MailingKind.TEMPLATE: 2,
    MailingKind.STATEMENT: 3,
}


class CombineError(ValueError):
    """Mailings that cannot be combined as asked."""


def is_combined(mailing: Mailing) -> bool:
    return mailing.kind == MailingKind.COMBINED


def part_ids(mailing: Mailing) -> list[int]:
    return [int(x) for x in (mailing.shared_values or {}).get(PARTS) or []]


def parts(mailing: Mailing) -> list[Mailing]:
    """A combined mailing's mailings, in envelope order."""
    ids = part_ids(mailing)
    with system_access("combined mailing parts"):
        found = {m.pk: m for m in Mailing.objects.filter(pk__in=ids)}
    return [found[i] for i in ids if i in found]


def holder(mailing: Mailing) -> Mailing | None:
    """The combined mailing that carries ``mailing``: one that is open or
    was mailed, or one the part was closed with (a test-mode send). None when
    it is in none, or only in one marked not sent by hand (the part was let
    go)."""
    found = holders([mailing])
    return found.get(mailing.pk)


def holders(mailings) -> dict[int, Mailing]:
    """{part id: its combined mailing} for a list of mailings, as ``holder``
    decides it, in three queries (the Paper mail list)."""
    ids = [m.pk for m in mailings if not is_combined(m)]
    if not ids:
        return {}
    with system_access("combined mailing parts"):
        rows = list(
            CombinedPart.objects.filter(part_id__in=ids)
            .order_by("-created_at", "-id")
            .values_list("part_id", "combined_id")
        )
        if not rows:
            return {}
        combos = {m.pk: m for m in Mailing.objects.filter(pk__in={c for _p, c in rows})}
        events = {
            e.mailing_id: e
            for e in MailingEvent.objects.filter(
                mailing_id__in={c for _p, c in rows} | {p for p, _c in rows}
            )
        }
    out: dict[int, Mailing] = {}
    for part_id, cid in rows:
        if part_id in out:
            continue
        event = events.get(cid)
        own = events.get(part_id)
        if (
            event is None
            or event.kind == MailingEventKind.MAILED
            or (own is not None and own.combined_id == cid)
        ):
            out[part_id] = combos[cid]
    return out


def in_open_combined():
    """The ids of mailings carried by a combined mailing not yet marked, as a
    subquery (My items lists the combined mailing, not each part; no query
    of its own on every page's counts)."""
    closed = MailingEvent.objects.values("mailing_id")
    return CombinedPart.objects.exclude(combined_id__in=closed).values("part_id")


def refuse_if_carried(mailing: Mailing, error=CombineError) -> None:
    """A part is sent, marked and combined only through its combined mailing."""
    found = holder(mailing)
    if found is not None:
        raise error(
            f"This mailing goes in the combined mailing “{found.subject}”: send, print "
            "or mark that one (mark it not sent to send this mailing alone)."
        )


def why_not(mailing: Mailing) -> str:
    """Why ``mailing`` cannot go in a combined mailing, or ""."""
    from comms import papermail, print_mail, service_send

    if is_combined(mailing):
        return "It is a combined mailing already."
    if papermail.closing_event(mailing) is not None:
        return "It is already marked as mailed or not sent."
    if print_mail.provider_mailing(mailing) is not None or service_send.pending(mailing):
        return "It was sent, or is being sent, through the print-and-mail service."
    if service_send.unchecked(mailing):
        return "A failed send may have left a letter with the service: check its dashboard first."
    if service_send.unanswered(mailing):  # a new mailing would ask for it with a new key
        return (
            "The print-and-mail service never answered for one of its letters, which it may "
            "still print: send that mailing again, or print it, on its own."
        )
    if papermail.certified(mailing):
        return "It goes by certified mail, so it travels in its own envelope."
    if print_mail.case_letter(mailing) is not None:
        return (
            "It is a collection notice: it goes in its own envelope so its mailing cost can be "
            "charged to the home."
        )
    if papermail.encloses_statement(mailing):
        return "It is a delinquency notice with the home's statement: it goes in its own envelope."
    if papermail.attachment_of(mailing) is not None:
        return "It has an attachment: it goes in its own envelope."
    found = holder(mailing)
    if found is not None:
        return f"It is already in the combined mailing “{found.subject}”."
    if not mailing.letters_count:
        return "It has no letters."
    return ""


# --- Planning ---------------------------------------------------------------------------


@dataclass
class Item:
    mailing: Mailing
    index: int  # the letter's index in its mailing
    pages: int


@dataclass
class Envelope:
    lot: object
    owner_names: str
    address: str
    people: list
    kept_address: str  # a forwarding address kept with the first letter
    items: list[Item] = field(default_factory=list)
    pages: int = 0  # with the blank backs between documents
    address_page: bool = False  # the service adds a page for the addresses

    @property
    def count(self) -> int:
        return len(self.items)


@dataclass
class Combination:
    mailings: list[Mailing]
    refused: list[tuple[Mailing, str]]
    envelopes: list[Envelope]
    double_sided: bool
    letters_alone: int = 0  # envelopes if each mailing went alone
    cents_alone: int = 0
    cents_combined: int = 0
    priced: bool = False

    @property
    def saved_envelopes(self) -> int:
        return self.letters_alone - len(self.envelopes)

    @property
    def saved_cents(self) -> int:
        return self.cents_alone - self.cents_combined

    @property
    def shared(self) -> list[Envelope]:
        """Envelopes carrying more than one document."""
        return [e for e in self.envelopes if e.count > 1]


def _ordered(mailings) -> list[Mailing]:
    return sorted(mailings, key=lambda m: (_ORDER.get(m.kind, 2), m.created_at, m.pk))


def _key(letter: dict) -> tuple:
    return (
        letter["lot"].pk,
        " ".join(letter["owner_names"].split()).lower(),
        " ".join(letter["address"].split()).lower(),
    )


def _padded(pages: int, double_sided: bool) -> int:
    return pages + (pages % 2 if double_sided else 0)


def _pages_for(mailing: Mailing, letters: list[dict]) -> dict[int, tuple[int, bool]]:
    """{letter index: (pages, whether the service adds an address page when
    this comes first)} as the service prints it. Letter by letter: a long name or
    address can need the added page where the others do not."""
    from comms import print_mail

    return {x["index"]: _size(print_mail.service_letter(mailing, x)) for x in letters}


def _size(made) -> tuple[int, bool]:
    return made.pages, not made.own_page


def plan(mailings, *, double_sided: bool | None = None) -> Combination:
    """Which letters share an envelope, and the envelopes and postage before
    and after. Mailings that cannot be combined are listed with the reason."""
    from comms import papermail, print_mail

    if double_sided is None:
        double_sided = print_mail.double_sided_default()
    ok, refused = [], []
    for m in mailings:
        reason = why_not(m)
        (refused.append((m, reason)) if reason else ok.append(m))
    ok = _ordered(ok)
    by_key: dict[tuple, list[tuple[Mailing, dict, int, bool]]] = {}
    order: list[tuple] = []
    letters_alone = 0
    cents_alone = 0
    priced = bool(print_mail.price(1, "regular", receipt=False))
    for m in ok:
        letters = papermail.letters(m)
        pages = _pages_for(m, letters)
        for letter in letters:
            key = _key(letter)
            if key not in by_key:
                by_key[key] = []
                order.append(key)
            n, extra = pages[letter["index"]]
            by_key[key].append((m, letter, n, extra))
            letters_alone += 1
            cents_alone += print_mail.price(n, "regular", receipt=False, address_page=extra)
    envelopes: list[Envelope] = []
    for key in order:
        current = None
        for m, letter, n, extra in by_key[key]:
            group = (m.groups or [])[letter["index"]]
            if current is not None:
                total = _padded(current.pages, double_sided) + n
                paper = print_mail.sheets(
                    total, double_sided=double_sided, address_page=current.address_page
                )
                if paper > MAX_SHEETS:
                    current = None  # a second envelope to the same address
            if current is None:
                current = Envelope(
                    lot=letter["lot"],
                    owner_names=letter["owner_names"],
                    address=letter["address"],
                    people=list(group.get("people") or []),
                    kept_address=str(group.get("address") or ""),
                    address_page=extra,
                )
                envelopes.append(current)
            else:
                current.pages = _padded(current.pages, double_sided)
            current.items.append(Item(m, letter["index"], n))
            current.pages += n
    cents_combined = sum(
        print_mail.price(e.pages, "regular", receipt=False, address_page=e.address_page)
        for e in envelopes
    )
    return Combination(
        mailings=ok,
        refused=refused,
        envelopes=envelopes,
        double_sided=double_sided,
        letters_alone=letters_alone,
        cents_alone=cents_alone,
        cents_combined=cents_combined,
        priced=priced,
    )


def create(mailings, *, actor, request=None, double_sided: bool | None = None) -> Mailing:
    """Prepare the combined mailing (append-only): refused unless at least
    two of the chosen mailings can go and some home gets two of them."""
    from community.notices import CONSENT_VERSION

    require(actor, "mail.print")
    mailings = list({m.pk: m for m in mailings}.values())
    if len(mailings) < 2:
        raise CombineError("Choose at least two mailings to combine.")
    combo = plan(mailings, double_sided=double_sided)
    if combo.refused:
        raise CombineError(" ".join(f"“{m.subject}”: {why}" for m, why in combo.refused))
    if not combo.shared:
        raise CombineError(
            "No home gets more than one of these mailings, so combining them saves nothing."
        )
    with transaction.atomic():
        for m in sorted(combo.mailings, key=lambda x: x.pk):
            locks.lock(Mailing, m.pk)
        for m in combo.mailings:  # again under the locks: nobody sent or marked one meanwhile
            reason = why_not(m)
            if reason:
                raise CombineError(f"“{m.subject}”: {reason}")
        everyone = any(m.audience == MailingAudience.ALL for m in combo.mailings)
        n = len(combo.mailings)
        combined = Mailing(
            kind=MailingKind.COMBINED,
            subject=f"Combined mailing: {n} mailings, one envelope per home"[:200],
            body="",
            audience=MailingAudience.ALL if everyone else MailingAudience.PAPER,
            shared_values={
                PARTS: [m.pk for m in combo.mailings],
                DOUBLE_SIDED: bool(combo.double_sided),
            },
            groups=[
                {
                    "lot": e.lot.pk,
                    "people": e.people,
                    **({"address": e.kept_address} if e.kept_address else {}),
                    "parts": [[i.mailing.pk, i.index] for i in e.items],
                    "pages": e.pages,
                }
                for e in combo.envelopes
            ],
            homes_count=len({e.lot.pk for e in combo.envelopes}),
            letters_count=len(combo.envelopes),
            consent_version=CONSENT_VERSION,
            letter_date=timezone.localdate(),
            created_by=actor,
        )
        combined.save()
        CombinedPart.objects.bulk_create(
            [
                CombinedPart(combined=combined, part=m, position=pos)
                for pos, m in enumerate(combo.mailings)
            ]
        )
        record_event(
            "mailing.combined",
            actor=actor,
            request=request,
            target=combined,
            metadata={
                "mailings": ",".join(str(m.pk) for m in combo.mailings),
                "letters_alone": combo.letters_alone,
                "envelopes": len(combo.envelopes),
                "estimated_saved_cents": combo.saved_cents,
            },
        )
    return combined


# --- Printing ---------------------------------------------------------------------------


def _part_letter(part: Mailing, index: int) -> dict | None:
    from comms import papermail
    from community.services import paper_mail_letters

    groups = part.groups or []
    if index >= len(groups):
        return None
    found = paper_mail_letters([groups[index]], at=papermail._mailed_at(part))
    if not found:
        return None
    letter = found[0]
    letter["index"] = index
    return letter


def envelope_pdf(mailing: Mailing, letter: dict, *, final: bool = False) -> tuple[bytes, int]:
    """(PDF, pages) of one envelope: each document as its own mailing makes
    it, in the current layout (plain for the service), each starting on a
    new sheet when the envelopes were packed double-sided."""
    from pypdf import PdfReader, PdfWriter

    from comms import papermail
    from core import pdf

    double_sided = bool((mailing.shared_values or {}).get(DOUBLE_SIDED))
    group = (mailing.groups or [])[letter["index"]]
    with system_access("combined mailing parts"):
        found = {
            m.pk: m
            for m in Mailing.objects.filter(pk__in=[int(p[0]) for p in group.get("parts", [])])
        }
    writer = PdfWriter()
    entries = list(group.get("parts", []))
    for n, (mid, index) in enumerate(entries):
        part = found.get(int(mid))
        if part is None:
            raise papermail.PaperMailError("A mailing in this envelope can no longer be found.")
        own = _part_letter(part, int(index))
        if own is None:
            raise papermail.PaperMailError(f"A letter of “{part.subject}” can no longer be made.")
        if _key(own) != _key(letter):  # D-RIGHT-HOME: never another home's page in this envelope
            raise papermail.PaperMailError(
                f"The letter of “{part.subject}” in the envelope for {letter['lot'].label} is no "
                "longer for the same people and address: mark this combined mailing as not sent "
                "and combine the mailings again."
            )
        data, _pages = papermail.one_letter_pdf(part, own, final=final)
        reader = PdfReader(io.BytesIO(data))
        for page in reader.pages:
            writer.add_page(page)
        if double_sided and len(reader.pages) % 2 and n < len(entries) - 1:
            writer.add_blank_page(width=pdf.PAGE_W, height=pdf.PAGE_H)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue(), max(len(writer.pages), 1)


def letters_pdf(
    mailing: Mailing, *, duplex: bool, first_only: bool = False, only=None
) -> tuple[bytes, int]:
    """Every envelope's pages for printing here (each envelope starting on a
    front side with ``duplex``); the first envelope alone for a look."""
    from pypdf import PdfReader, PdfWriter

    from comms import papermail
    from core import pdf

    letters = papermail.letters(mailing)
    if first_only:
        letters = letters[:1]
    if only is not None:
        letters = [x for x in letters if x["index"] in only]
    # The copy mailed by hand (an invitation's one-time code is made now)
    # only while the envelopes are still to be mailed by hand.
    final = not first_only and papermail._printing_for_mail(mailing, only)
    writer = PdfWriter()
    for letter in letters:
        data, pages = envelope_pdf(mailing, letter, final=final)
        for page in PdfReader(io.BytesIO(data)).pages:
            writer.add_page(page)
        if duplex and pages % 2:
            writer.add_blank_page(width=pdf.PAGE_W, height=pdf.PAGE_H)
    if not writer.pages:
        return pdf.render_placed([[]], title=f"Paper mail {mailing.pk}"), 1
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue(), len(writer.pages)


def envelope_rows(mailing: Mailing) -> list[dict]:
    """For the combined mailing's page: each envelope's home, names and the
    titles of what it carries (no address: the page lists homes)."""
    from comms import papermail

    titles = {m.pk: m.subject for m in parts(mailing)}
    by_index = {x["index"]: x for x in papermail.letters(mailing)}
    rows = []
    for index, group in enumerate(mailing.groups or []):
        letter = by_index.get(index)
        if letter is None:
            continue
        rows.append(
            {
                "lot": letter["lot"],
                "names": letter["owner_names"],
                "documents": [titles.get(int(mid), "") for mid, _i in group.get("parts", [])],
            }
        )
    return rows


def partial_ok(mailing: Mailing) -> bool:
    """May the service send the envelopes it can read and leave the others?
    Only when every mailing in it may (paper statements)."""
    from comms import print_mail

    found = parts(mailing)
    return bool(found) and all(print_mail.partial_ok(m) for m in found)


def close_parts(
    mailing: Mailing, event: MailingEvent, *, actor, request, by_service: bool, sender=None
):
    """After the combined mailing is marked: its parts mailed the same day,
    or (a test-mode send) not sent; marked not sent by hand, they are let go."""
    from comms import papermail

    if event.kind == MailingEventKind.DISCARDED and not by_service:
        record_event(
            "mailing.combined_released",
            actor=actor,
            request=request,
            target=mailing,
            metadata={"mailings": ",".join(str(i) for i in part_ids(mailing))},
        )
        return
    for part in parts(mailing):
        if papermail.closing_event(part) is not None:
            continue
        papermail.record_mailed(
            part,
            actor=actor,
            mailed_on=event.mailed_on,
            discard=event.kind == MailingEventKind.DISCARDED,
            request=request,
            by_service=True,
            by_combined=mailing,
            sender=sender,
        )
