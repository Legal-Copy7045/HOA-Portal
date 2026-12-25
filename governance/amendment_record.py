"""Recording passed amendments and the documents as amended (release 3 of
amendment voting, owner 2026-12-18; D-AMEND-RECORD).

After the teller certifies the count, the board downloads one instrument
holding every amendment that passed, the officer signs it before a notary,
and the board records it in the county. 68 Pa.C.S. § 5219: an amendment is
effective only once recorded (c); the officer the association names, or the
President, prepares, executes, records and certifies it (e); and an action
to challenge it must be brought within one year after it is recorded (b).

The Bylaws are not recorded against the homes: a Bylaws amendment is in
effect from the day the count was certified. A Declaration amendment (and a
section moved into or out of the Declaration) is in effect only from the
recorded date.

``as_amended`` reads a document's sections with every amendment in effect
applied (newest last), so the next ballot's "today's text" and the help
assistant both read the document as it stands now.
"""

from __future__ import annotations

import datetime

from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from core import pdf
from core.policy import require
from core.scoping import system_access
from core.text import single_line
from governance.amendments import AmendmentError
from governance.models_amendment_record import AmendmentRecord, RecordStep
from governance.models_amendments import (
    AmendDocument,
    AmendKind,
    Amendment,
    AmendmentBallot,
)

MAX_INSTRUMENT = 80
MAX_OFFICE = 60
MAX_NOTE = 300
FILE_TYPES = {"pdf", "png", "jpg", "jpeg"}


class RecordError(AmendmentError):
    """A refusal shown on the ballot page."""


# --- Reading ------------------------------------------------------------------------------


def _amendments():
    from governance import amendments

    return amendments


def certified_on(ballot: AmendmentBallot) -> datetime.date | None:
    """The day the teller certified the last question's count."""
    from governance.models import AmendmentReviewCertificate

    am = _amendments()
    if not am.certified(ballot):
        return None
    with system_access("amendment certificates"):
        last = (
            AmendmentReviewCertificate.objects.filter(vote_id__in=[v.pk for v in am.votes(ballot)])
            .order_by("-certified_at")
            .values_list("certified_at", flat=True)
            .first()
        )
    return timezone.localtime(last).date() if last else None


def passed(ballot: AmendmentBallot) -> list[Amendment]:
    """The amendments that passed, once the count is certified."""
    am = _amendments()
    if not am.certified(ballot):
        return []
    return [r["amendment"] for r in am.results(ballot) if r["passed"]]


def needs_recording(a: Amendment) -> bool:
    return AmendDocument.DECLARATION in (a.document, a.moves_to_document)


def latest(ballot: AmendmentBallot) -> dict[str, AmendmentRecord]:
    """The newest row of each step (a newer row corrects an older one)."""
    out: dict[str, AmendmentRecord] = {}
    with system_access("amendment records"):
        rows = AmendmentRecord.objects.filter(ballot=ballot).order_by("-at", "-id")
        for row in rows:
            out.setdefault(row.step, row)
    return out


def challenge_ends(recorded_on: datetime.date) -> datetime.date:
    """One year after recording (§ 5219(b)); 29 February gives 28 February."""
    try:
        return recorded_on.replace(year=recorded_on.year + 1)
    except ValueError:
        return recorded_on.replace(year=recorded_on.year + 1, day=28)


def effective_on(a: Amendment, steps: dict, certified: datetime.date | None):
    if needs_recording(a):
        rec = steps.get(RecordStep.RECORDED)
        return rec.on if rec else None
    return certified


def status(ballot: AmendmentBallot) -> dict:
    """What the ballot page shows after the count: each passed amendment
    with the day it took effect (or None), and the two steps."""
    certified = certified_on(ballot)
    rows = passed(ballot)
    steps = latest(ballot)
    signed, recorded = steps.get(RecordStep.SIGNED), steps.get(RecordStep.RECORDED)
    return {
        "certified_on": certified,
        "passed": [
            {
                "amendment": a,
                "needs_recording": needs_recording(a),
                "effective_on": effective_on(a, steps, certified),
            }
            for a in rows
        ],
        "to_record": any(needs_recording(a) for a in rows),
        "signed": signed,
        "recorded": recorded,
        "challenge_ends": challenge_ends(recorded.on) if recorded else None,
    }


# --- The instrument -----------------------------------------------------------------------


def _record_owners() -> list[tuple[str, str]]:
    """(street address, owners) of every home today, for the recorder's
    index (Declaration § 13.1: indexed against every record owner)."""
    from community.models import Lot, Ownership

    with system_access("amendment instrument owners"):
        names: dict[int, list[str]] = {}
        for o in Ownership.objects.active().select_related("person").order_by("lot_id", "pk"):
            names.setdefault(o.lot_id, []).append(o.person.display_name)
        return [
            (lot.street_address, "; ".join(names.get(lot.pk, [])) or "(no owner on record)")
            for lot in Lot.objects.order_by("number")
        ]


def _section_paragraphs(a: Amendment) -> list:
    doc = AmendDocument(a.document).label
    head = f"{a.position}. {doc} § {pdf.plain(a.section)}" + (
        f", {pdf.plain(a.heading)}" if a.heading else ""
    )
    paras: list = [("gap", ""), ("subheading", head)]
    if a.kind == AmendKind.STRIKE:
        text = f"{doc} § {a.section} is deleted. Its number is kept and not reused."
        paras.append(("para", pdf.plain(text)))
        if a.applies_instead:
            paras.append(("para", "In its place: " + pdf.plain(a.applies_instead)))
    elif a.kind == AmendKind.MOVE:
        to = AmendDocument(a.moves_to_document).label
        paras.append(
            (
                "para",
                pdf.plain(
                    f"{doc} § {a.section} is deleted from the {doc} and added to the {to} as "
                    f"§ {a.moves_to_section}, to read in full:"
                ),
            )
        )
        paras += [
            ("para", pdf.plain(x))
            for x in (a.proposed_text or a.current_text).split("\n")
            if x.strip()
        ]
    else:
        verb = "is added" if a.kind == AmendKind.ADD else "is amended"
        paras.append(("para", pdf.plain(f"{doc} § {a.section} {verb} to read in full:")))
        paras += [("para", pdf.plain(x)) for x in a.proposed_text.split("\n") if x.strip()]
    return paras


def instrument_paragraphs(ballot: AmendmentBallot) -> list:
    am = _amendments()
    rows = passed(ballot)
    if not rows:
        raise RecordError("No amendment on this ballot passed.")
    name, _lines = pdf.house_lines()
    by_id = {r["amendment"].pk: r for r in am.results(ballot)}
    docs = sorted(
        {AmendDocument(a.document).label for a in rows}
        | {AmendDocument(a.moves_to_document).label for a in rows if a.moves_to_document}
    )
    title = "Amendment to the " + " and the ".join(docs)
    certified = certified_on(ballot)
    meeting = timezone.localtime(ballot.meeting.starts_at).date() if ballot.meeting_id else None
    paras: list = [
        ("title", pdf.plain(title)),
        ("subject", pdf.plain(name)),
        (
            "para",
            pdf.plain(
                f"The owners of {name} approved the amendments below by the vote that each "
                f"document requires, at the owners' meeting of {meeting:%B %-d, %Y} and by "
                f"absentee ballots received before it, after written notice to every owner. "
                f"The independent teller certified the count on {certified:%B %-d, %Y}."
                if meeting and certified
                else f"The owners of {name} approved the amendments below by the vote that "
                "each document requires."
            ),
        ),
        ("subheading", "The amendments"),
    ]
    for a in rows:
        paras += _section_paragraphs(a)
        r = by_id.get(a.pk)
        if r:
            paras.append(
                (
                    "note",
                    f"Vote: {r['for']} For, {r['against']} Against, of {r['eligible']} homes; "
                    f"{r['needed']} For needed ({r['pass_percent']}% of {r['basis']})"
                    # A moved section needs the receiving document's majority too.
                    + (
                        f" and {r['also_needed']} For needed ({r['also_percent']}% of "
                        f"{r['also_basis']}) for the "
                        f"{AmendDocument(a.moves_to_document).label}"
                        if r["also_needed"] is not None
                        else ""
                    )
                    + ".",
                )
            )
    paras += [
        ("gap", ""),
        ("subheading", "Certificate of the officer"),
        (
            "para",
            pdf.plain(
                f"I certify that I am the officer of {name} named to sign this amendment (or "
                "its President), that the amendments above were approved by the vote stated, "
                "and that this amendment is executed on behalf of the association "
                "(68 Pa.C.S. § 5219(e))."
            ),
        ),
        ("form", "Signature: ________________________________   Date: ______________"),
        ("form", "Name: _____________________________________   Office: ____________"),
        ("gap", ""),
        ("subheading", "Acknowledgment"),
        ("para", "Commonwealth of Pennsylvania"),
        ("para", "County of ______________________"),
        (
            "para",
            pdf.plain(
                "On this ____ day of ______________, 20___, before me, the undersigned officer, "
                "personally appeared ______________________________, who acknowledged themselves "
                f"to be the ______________ of {name}, and that they, as such officer, being "
                "authorized to do so, executed the foregoing instrument for the purposes therein "
                "contained by signing the name of the association by themselves as such officer."
            ),
        ),
        ("form", "Notary Public: ____________________________   My commission expires: ________"),
        ("pagebreak", ""),
        ("subheading", "Exhibit: homes and record owners (for indexing)"),
    ]
    paras += [("para", pdf.plain(f"{addr}: {owners}")) for addr, owners in _record_owners()]
    return paras


def instrument_pdf(ballot: AmendmentBallot, *, actor) -> bytes:
    require(actor, "vote.manage")
    return pdf.render(instrument_paragraphs(ballot), title="Amendment")


# --- Recording ----------------------------------------------------------------------------


def _day(value) -> datetime.date:
    if isinstance(value, datetime.datetime):
        value = value.date()
    if not isinstance(value, datetime.date):
        raise RecordError("Give the date.")
    if value > timezone.localdate():
        raise RecordError("The date can't be in the future.")
    return value


def _ready(ballot: AmendmentBallot) -> datetime.date:
    certified = certified_on(ballot)
    if certified is None:
        raise RecordError("The teller has not certified the count yet.")
    if not any(needs_recording(a) for a in passed(ballot)):
        raise RecordError(
            "No Declaration amendment passed: a Bylaws amendment is in effect from the day the "
            "count was certified and is not recorded."
        )
    return certified


def _correction(note: str, earlier) -> str:
    note = single_line(note or "")[:MAX_NOTE]
    if earlier is not None and not note:
        raise RecordError("This replaces the date already recorded: say why in the note.")
    return note


def record_signed(
    ballot: AmendmentBallot, *, on, office: str, note: str = "", actor, request=None
) -> AmendmentRecord:
    """The officer signed the instrument before a notary."""
    from governance.amendment_paper import _hold_ballot

    require(actor, "vote.manage")
    on = _day(on)
    office = single_line(office or "")[:MAX_OFFICE]
    if not office:
        raise RecordError("Say which office signed (for example, President).")
    with transaction.atomic():
        _hold_ballot(ballot.pk)
        certified = _ready(ballot)
        if on < certified:
            raise RecordError("The officer signs after the count is certified.")
        steps = latest(ballot)
        rec = steps.get(RecordStep.RECORDED)
        if rec is not None and on > rec.on:
            raise RecordError("It was signed before it was recorded.")
        note = _correction(note, steps.get(RecordStep.SIGNED))
        with system_access("amendment record"):
            row = AmendmentRecord.objects.create(
                ballot=ballot, step=RecordStep.SIGNED, on=on, office=office, note=note, by=actor
            )
    record_event(
        "amendment.signed",
        actor=actor,
        request=request,
        target=ballot,
        metadata={"record_id": row.pk, "correction": bool(note)},
    )
    return row


def _file_copy(ballot: AmendmentBallot, uploaded, on: datetime.date, *, actor, request=None):
    """File the recorded copy in Governing documents for the board, manager
    and auditor, and list it as an amendment of the governing documents. Its
    exhibit names every home's record owners, including owners who hid their
    details from the directory, so owners read the amendment on the
    as-amended pages instead (0.141 release review EXP-002)."""
    from community import docread
    from documents import heic
    from documents import services as documents
    from documents.models import Category, Visibility

    ext = (uploaded.name or "").rsplit(".", 1)[-1].lower() if "." in (uploaded.name or "") else ""
    if ext not in FILE_TYPES | heic.EXTENSIONS:
        raise RecordError("The recorded copy must be a PDF or a photo (JPG, PNG, HEIC or WebP).")
    try:
        document = documents.create_document(
            title=f"Amendment recorded {on:%B %-d, %Y}: {single_line(ballot.title)}"[:200],
            category=Category.GOVERNING,
            visibility=Visibility.BOARD,
            # Not the governing folder: a filed document takes its folder's
            # visibility (all owners there).
            folder=None,
            file=uploaded,
            dated_on=on,
            actor=actor,
            request=request,
        )
        docread.add_source(docread.AMENDMENT, document, actor=actor, request=request)
    except (documents.DocumentError, docread.DocReadError) as exc:
        raise RecordError(str(exc)) from exc
    return document


def record_recorded(
    ballot: AmendmentBallot,
    *,
    on,
    instrument: str,
    uploaded=None,
    note: str = "",
    actor,
    request=None,
) -> AmendmentRecord:
    """The county recorded the signed instrument: the date, the instrument
    number and the recorded copy. The Declaration amendments take effect
    on that date."""
    from documents import services as documents
    from documents.validation import convert_ahead
    from governance.amendment_paper import _hold_ballot

    require(actor, "vote.manage")
    on = _day(on)
    instrument = single_line(instrument or "")[:MAX_INSTRUMENT]
    if not instrument:
        raise RecordError("Give the recorder's instrument number (and book and page, if any).")
    convert_ahead(uploaded)  # before the ballot is locked
    with documents.keeps_infected(actor, request), transaction.atomic():
        _hold_ballot(ballot.pk)
        _ready(ballot)
        steps = latest(ballot)
        signed = steps.get(RecordStep.SIGNED)
        if signed is None:
            raise RecordError("Record the date the officer signed it first.")
        if on < signed.on:
            raise RecordError("It is recorded on or after the day it was signed.")
        earlier = steps.get(RecordStep.RECORDED)
        note = _correction(note, earlier)
        if uploaded is None and earlier is None:
            raise RecordError("Attach the recorded copy (the county's stamped pages).")
        document = (
            _file_copy(ballot, uploaded, on, actor=actor, request=request)
            if uploaded is not None
            else earlier.document
        )
        with system_access("amendment record"):
            row = AmendmentRecord.objects.create(
                ballot=ballot,
                step=RecordStep.RECORDED,
                on=on,
                instrument=instrument,
                document=document,
                note=note,
                by=actor,
            )
    record_event(
        "amendment.recorded",
        actor=actor,
        request=request,
        target=ballot,
        metadata={"record_id": row.pk, "correction": bool(note)},
    )
    return row


# --- The documents as amended ---------------------------------------------------------------


def in_effect(on: datetime.date | None = None) -> list[tuple[Amendment, datetime.date]]:
    """Every passed amendment in effect on the day, oldest first (a later
    amendment of the same section wins)."""
    from governance.models_amendments import AmendmentBallotStatus

    on = on or timezone.localdate()
    out = []
    with system_access("amendments in effect"):
        ballots = list(
            AmendmentBallot.objects.filter(status=AmendmentBallotStatus.OPEN)
            .select_related("meeting")
            .order_by("pk")
        )
    for ballot in ballots:
        rows = passed(ballot)
        if not rows:
            continue
        steps, certified = latest(ballot), certified_on(ballot)
        for a in rows:
            day = effective_on(a, steps, certified)
            if day is not None and day <= on:
                out.append((a, day))
    out.sort(key=lambda x: (x[1], x[0].ballot_id, x[0].position))
    return out


def _key(section: str) -> tuple:
    parts = []
    for p in (section or "").split("."):
        parts.append((0, int(p), "") if p.isdigit() else (1, 0, p))
    return tuple(parts)


def effects(a: Amendment) -> list[tuple[str, str, str, bool]]:
    """What a passed amendment does: (document, section, text now, deleted)."""
    if a.kind == AmendKind.MOVE:
        to = AmendDocument(a.moves_to_document).label
        return [
            (a.document, a.section, f"Moved to the {to} § {a.moves_to_section}.", True),
            (a.moves_to_document, a.moves_to_section, a.proposed_text or a.current_text, False),
        ]
    if a.kind == AmendKind.STRIKE:
        instead = f" In its place: {a.applies_instead}" if a.applies_instead else ""
        return [(a.document, a.section, "Deleted by amendment." + instead, True)]
    return [(a.document, a.section, a.proposed_text, False)]


def as_amended(document: str, base: list[dict] | None = None, *, effective=None) -> list[dict]:
    """The document's sections with every amendment in effect applied:
    [{"section", "text", "amended_on", "deleted", "ballot"}], in document
    order, added sections in number order."""
    from governance.amendments import library_base

    rows = {
        e["section"]: {**e, "amended_on": None, "deleted": False, "ballot": None}
        for e in (base if base is not None else library_base(document))
    }
    order = list(rows)
    for a, day in effective if effective is not None else in_effect():
        for doc, section, text, deleted in effects(a):
            if doc == document:
                rows[section] = {
                    "section": section,
                    "text": text,
                    "amended_on": day,
                    "deleted": deleted,
                    "ballot": a.ballot_id,
                }
    added = sorted((s for s in rows if s not in order), key=_key)
    return [rows[s] for s in order + added]


def page_url(document: str) -> str:
    return reverse("amendment_as_amended", args=[document])


def library_passages() -> list[dict]:
    """The help assistant's passages for the amendments in effect: each
    amended section as it reads now, marked with the day it took effect
    (the assistant's newest-amendment-wins rule)."""
    out = []
    for a, day in in_effect():
        for doc, section, text, _deleted in effects(a):
            label = AmendDocument(doc).label
            out.append(
                {
                    "source": "document",
                    "kind": "amendment",
                    "document": None,
                    "title": f"{label} as amended",
                    "label": f"{label} § {section} (amended {day.isoformat()})",
                    "url": page_url(doc) + f"#s-{section}",
                    "text": f"(Amends § {section}, dated {day.isoformat()}.) {text}",
                    "section": "",
                    "amends": section,
                    "dated": day,
                }
            )
    return out


def recorded_copy_ids() -> set[int]:
    """Recorded copies the library reads from the amendment itself, never
    from the scan of the stamped pages."""
    with system_access("amendment records"):
        return set(
            AmendmentRecord.objects.exclude(document=None).values_list("document_id", flat=True)
        )
