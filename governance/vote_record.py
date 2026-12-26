"""The PDF record of a board decision (D-VOTE-RECORD, owner 2026-12-22: "an
actual artefact that shows what the resolution was and who signed it and
when, that can be verified against the portal").

What it is: one or two letter pages on the house letterhead with the motion
as it was sent, how the board decided it (written consent without a meeting,
or a vote at a meeting), the outcome and count, and one line per board
member: their name, the office they held on the day they voted, their vote,
how it was cast and when. A written consent's approvals are listed as
electronic signatures ("/s/ name", the typed form: a member's saved signature
picture is never put on a vote they did not agree to show it on). Members'
objection notes stay out (board only, never published). The code
``R-XXXXXXXXXX`` and the Verify address print in every page's footer.

When it is made (owner, 2026-12-22: "I don't want to fill up the server
with PDFs that might not be read"): the first time a board member or the
manager downloads it, for a new or an older decision alike, never when the
vote closes. It is then kept (``BoardDecisionRecord``, append-only, its
SHA-256 and code) and every later download is that same file, so Verify can
match it. Because it may be made long after the vote, each office is the one
held on the day of that member's vote (``core.capacity.board_offices``),
never today's, and each name is the one they had then.

Who: whoever opens the agenda item (``agenda.view``: the board and the
manager). Filed in the board-only "Board vote records" folder; an executive
session decision's record is an executive-session document (the auditor
never reads it, ``documents.models.executive_session_document_ids``), and the
public Verify page never confirms one (no match), so a private decision is
named nowhere outside the board.

Only adopted decisions have a record (the resolution, an executive-session
decision or approved minutes); a motion that failed or lapsed has none.
"""

from __future__ import annotations

import datetime
import hashlib
import re
import secrets
from dataclasses import dataclass, field

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from community.pa_law import CONSENT_NOTE, plain_citation
from core import capacity, pdf, policy
from core.locks import lock
from core.policy import SYSTEM
from core.scoping import system_access
from governance.models_agenda import (
    BoardDecisionRecord,
    BoardDecisionResult,
    BoardVote,
    DecisionOutcome,
    DecisionPath,
    VoteChoice,
)

FOLDER = "Board vote records"
REF_ALPHABET = "23456789ABCDEFGHJKMNPQRSTVWXYZ"  # as signing IDs (documents.esign)
REF_RE = re.compile(r"^R-[0-9A-Z]{10}$")


class RecordError(ValueError):
    pass


@dataclass
class VoteLine:
    name: str
    office: str  # held on the day of the vote ("President", "Director")
    vote: str  # "Approved", "Objected", ...
    how: str  # how it was cast
    at: datetime.datetime | None = None
    signed: bool = False  # a written-consent approval: an electronic signature


@dataclass
class Facts:
    """Everything the PDF (and the Verify answer) states, from the records."""

    title: str
    number: str  # "Resolution 2026-07", "Executive-session decision EX-2026-01", ""
    private: bool
    path: str
    how_words: str
    outcome: str
    decided_on: datetime.date
    motion: str
    rule_words: str
    citation: str
    count: str
    votes: list[VoteLine] = field(default_factory=list)
    documents: list[tuple[str, str]] = field(default_factory=list)  # (title, sha256)
    superseded_by: str = ""
    disputes: str = ""  # phone votes the member says were recorded wrongly
    questioned: bool = False  # one was disputed after the record was made (facts(made_at=))


def _new_ref() -> str:
    return "R-" + "".join(secrets.choice(REF_ALPHABET) for _ in range(10))


def normalize(code: str) -> str:
    return "".join((code or "").split()).upper()


def _local(at) -> datetime.datetime | None:
    return timezone.localtime(at) if at is not None else None


def when_words(at) -> str:
    """ "Dec 21, 2026 at 7:42 PM EST": the association's time zone, named."""
    at = _local(at)
    if at is None:
        return ""
    hour = at.strftime("%I").lstrip("0") or "12"
    return f"{at.strftime('%b')} {at.day}, {at.year} at {hour}:{at.strftime('%M %p %Z')}"


def _day_words(d: datetime.date) -> str:
    return f"{d.strftime('%B')} {d.day}, {d.year}"


def _name_at(person, at) -> str:
    """The person's name when they voted: a later change of name
    (``PersonNameChange``) never rewrites it."""
    if person is None:
        return ""
    later = (
        person.name_changes.unscoped("vote record: name when voting")
        .filter(changed_at__gt=at)
        .order_by("changed_at", "pk")
        .first()
    )
    return later.old_display_name if later is not None else person.display_name


def verify_on() -> bool:
    """The public Verify page is open (Electronic signatures switched on)."""
    from core import features

    return features.enabled("esign")


def _office_on(person, on: datetime.date, *, acted: bool = False) -> str:
    """The office held on ``on``, without the association's name ("President",
    "Treasurer and Secretary", "Director"); "Board member" when the portal
    holds no seat or office for that day. ``acted``: they voted on it."""
    if person is None:
        return "Board member"
    return capacity.board_offices([person.pk], on, acted=acted)[person.pk]


VOTE_WORDS = {
    VoteChoice.APPROVE: "Approved",
    VoteChoice.OBJECT: "Objected",
    VoteChoice.ABSTAIN: "Abstained",
    VoteChoice.ABSENT: "Absent",
    VoteChoice.NOT_VOTING: "Present, did not vote",
}


def _how(vote: BoardVote, ballot, names: dict) -> str:
    if vote.choice in (VoteChoice.ABSENT, VoteChoice.NOT_VOTING):
        return ""  # no vote was cast
    if vote.how == "signed":
        words = (
            "Signed in the portal (written consent)"
            if vote.choice == VoteChoice.APPROVE
            else "Answered in the portal (written consent)"
        )
        if vote.fresh_check:
            words += " after a fresh passkey or authenticator check"
        return words
    if vote.how == "own":
        return "Voted on their own device at the meeting"
    if ballot is not None and ballot.how == "recorded":
        return "By phone, recorded by the chair"
    recorder = _name_at(names.get(vote.recorded_by_id), vote.recorded_at)
    by = f" by {recorder}" if recorder else ""
    # Typed in from the meeting, maybe days later: the time is the entry's.
    return f"Voted at the meeting; entered in the portal{by}"


def _settled(answer) -> str:
    from django.core.exceptions import ObjectDoesNotExist

    try:
        settled = answer.resolution
    except ObjectDoesNotExist:
        return "not settled yet"
    words = settled.get_outcome_display()
    return (
        f"settled {_day_words(_local(settled.resolved_at).date())}, {words[0].lower()}{words[1:]}"
    )


def _open_dispute(decision) -> bool:
    from governance import live_meeting

    return live_meeting.open_disputes().filter(vote__decision=decision).exists()


def record_document_ids():
    """The records' library documents (a subquery): never offered as a
    meeting's minutes."""
    return BoardDecisionRecord.objects.values("document_id")


def eligible(result: BoardDecisionResult) -> bool:
    return result.outcome == DecisionOutcome.ADOPTED


def _meeting_at(result: BoardDecisionResult) -> datetime.datetime | None:
    """When the decision's meeting was held, as its record states it. A record keeps the
    moment it was made with, so Verify never shows another day than the file prints; one
    made before that was kept used the planned start (SIR-508)."""
    from governance import live_meeting

    meeting = result.decision.meeting
    if meeting is None:
        return None
    record = record_for(result)
    if record is not None:
        return record.meeting_at or meeting.starts_at
    return live_meeting.held_at(meeting)


def facts(result: BoardDecisionResult, *, made_at=None) -> Facts:
    """The decision as its append-only records state it. With ``made_at`` (the
    public page), a phone vote disputed after the record was made is only
    ``questioned``: the page never names what the file does not say."""
    from community.models import Person
    from documents.models import Document
    from governance import agenda, live_chair, live_meeting
    from governance.models import LiveBallot, PhoneVoteAnswer

    decision = result.decision
    item = decision.item
    with system_access("board vote record: names, offices and votes"):
        votes = list(
            BoardVote.objects.unscoped("vote record: board votes")
            .filter(decision=decision)
            .order_by("recorded_at", "pk")
        )
        counted = result.approvals + result.objections
        if decision.path == DecisionPath.CONSENT and counted < len(votes):
            # Two records of one director, merged before it was decided, counted once.
            votes = agenda._one_each([(v.person_id, v.choice, v) for v in votes])
        people = {
            p.pk: p
            for p in Person.objects.filter(
                pk__in={v.person_id for v in votes}
                | set(decision.eligible)
                | set(decision.excluded)
            )
        }
        recorders = {
            p.user_id: p
            for p in Person.objects.filter(user_id__in={v.recorded_by_id for v in votes})
        }
        # A guided meeting (D-LIVE): each member's last ballot counted, and its
        # time is when they voted (the BoardVote is written when the chair
        # closes the vote).
        ballots = {
            b.person_id: b
            for b in LiveBallot.objects.unscoped("vote record: live ballots")
            .filter(decision=decision)
            .order_by("cast_at", "pk")
        }
        disputed = {
            a.vote_id: a
            for a in PhoneVoteAnswer.objects.unscoped("vote record: disputed phone votes")
            .filter(vote__decision=decision, confirmed=False)
            .select_related("resolution")
        }
        # Votes typed in from a meeting may be entered days after it: the
        # decision was made at the meeting.
        moment = result.decided_at
        meeting_at = _meeting_at(result)
        if decision.path == DecisionPath.MEETING and meeting_at and not ballots:
            moment = min(moment, meeting_at)
        decided_on = _local(moment).date()
        lines, disputes, questioned = [], [], False
        for v in votes:
            person = people.get(v.person_id)
            ballot = ballots.get(v.person_id)
            at = ballot.cast_at if ballot is not None else v.recorded_at
            how = _how(v, ballot, recorders)
            # A vote typed in later was cast on the day of the meeting.
            day = moment if v.how == "recorded" and ballot is None else at
            if v.pk in disputed and made_at and disputed[v.pk].answered_at > made_at:
                questioned = True
            elif v.pk in disputed:
                vote_word = VOTE_WORDS.get(v.choice, v.get_choice_display())
                disputes.append(
                    f"{_name_at(person, day)} disputed the vote recorded for them by phone "
                    f"({vote_word}): {_settled(disputed[v.pk])}."
                )
            lines.append(
                VoteLine(
                    name=_name_at(person, day),
                    office=_office_on(person, _local(day).date(), acted=True),
                    vote=VOTE_WORDS.get(v.choice, v.get_choice_display()),
                    how=how,
                    at=at if how else None,
                    signed=v.how == "signed" and v.choice == VoteChoice.APPROVE,
                )
            )
        voted = {v.person_id for v in votes}
        # A merged record's vote is the kept one's; someone who left before a unanimous
        # consent was adopted without them says so (#680).
        answered = set(agenda._kept(voted).values())
        for pk in decision.eligible:
            if pk not in voted and agenda._kept([pk])[pk] not in answered:
                person = people.get(pk)
                lines.append(
                    VoteLine(
                        name=_name_at(person, moment),
                        office=_office_on(person, decided_on),
                        vote="No vote" if decision.path == DecisionPath.MEETING else "Did not sign",
                        how="",
                    )
                )
        for pk in decision.excluded:
            person = people.get(pk)
            lines.append(
                VoteLine(
                    name=_name_at(person, moment),
                    office=_office_on(person, decided_on),
                    vote="Did not vote",
                    how="Their own matter: not counted",
                )
            )
        titles = dict(
            Document.objects.filter(
                pk__in=[d.get("document_id") for d in decision.documents or []]
            ).values_list("pk", "title")
        )
    docs = [
        (titles.get(d.get("document_id"), "A document"), str(d.get("sha256", "")))
        for d in decision.documents or []
    ]
    resolution = result.resolution
    if resolution is not None:
        number = f"Resolution {resolution.number}"
        title = resolution.title
    elif result.executive_number:
        number = f"Executive-session decision {result.executive_number}"
        title = item.title
    else:
        number = ""
        title = item.title
    if decision.path == DecisionPath.CONSENT:
        how_words = "Decided without a meeting, by written consent signed in the portal"
    else:
        meeting = decision.meeting
        when = _local(meeting_at).date() if meeting_at else None
        how_words = "Decided at the board meeting" + (f" of {_day_words(when)}" if when else "")
        if meeting is not None and meeting.kind == "executive":
            how_words += " (executive session)"
    note = agenda.setup_note(decision)
    if note:
        how_words += f", {note}"
    # Votes typed in later: the Resolutions page gives the day they were entered.
    entered_on = _local(result.decided_at).date()
    if entered_on != decided_on:
        how_words += f"; entered in the portal on {_day_words(entered_on)}"
    # Owner 2026-12-17: a vote to ask the owners is never shown as the
    # matter "Adopted".
    outcome = (
        "Sent to an owner vote (the board did not decide the matter itself)"
        if live_chair.is_owner_vote_question(decision)
        else result.get_outcome_display()
    )
    count = (
        f"{result.approvals} approved, {result.objections} objected, {result.abstentions} abstained"
    )
    if result.absent:
        count += f", {result.absent} absent"
    if result.not_voting:
        count += f", {result.not_voting} present without voting"
    if result.excluded:
        count += f"; {result.excluded} not counted (their own matter)"
    rule = {
        "unanimous": "Every board member who may vote must approve",
        "majority": "A majority of the board members who may vote",
        "meeting": "",  # the citation says it in full
    }.get(decision.rule, decision.rule)
    superseded = ""
    if resolution is not None:
        later = resolution.superseded_by.first()
        if later is not None:
            superseded = f"Resolution {later.number} ({_day_words(later.adopted_on)})"
    return Facts(
        title=title,
        number=number,
        private=bool(item.private),
        path=decision.path,
        how_words=how_words,
        outcome=outcome,
        decided_on=decided_on,
        motion=decision.text,
        rule_words=rule,
        # The section alone: the rule's own words are printed before it.
        citation=plain_citation(decision.rule_citation).replace(f", {CONSENT_NOTE}", "").strip(),
        count=count,
        votes=lines,
        documents=docs,
        superseded_by=superseded,
        disputes=" ".join(disputes),
        questioned=questioned,
    )


def render(f: Facts, ref: str, *, made_at=None) -> bytes:
    """The record as PDF bytes (house letterhead; code on every page)."""
    from community.models import CommunityProfile

    made_at = made_at or timezone.now()
    verify = f"{pdf.portal_address()}/verify/"
    # The public page never confirms an executive-session record, and is
    # closed while Electronic signatures is off: no address is printed then.
    public = not f.private and verify_on()
    footer = (f"Board vote record {ref}", *((f"Check it at {verify}",) if public else ()))
    if public:
        check = (
            f" To check that this copy is genuine and unchanged, upload it at {verify}. "
            f"Entering the code {ref} there shows what the portal recorded."
        )
    elif f.private and verify_on():
        check = " Board members check a copy signed in, on Verify a signed document."
    else:
        check = ""
    heading = f"{f.number}: {f.title}" if f.number else f.title
    p = [
        *pdf.letterhead(CommunityProfile.get().legal_name or None, footer=footer),
        ("title", "Record of board action"),
        ("heading", pdf.plain(heading)),
    ]
    if f.private:
        p.append(("normal", "**CONFIDENTIAL - BOARD ONLY** (executive session)"))
    p += [
        (
            "normal",
            f"**{pdf.plain(f.outcome)}** on {_day_words(f.decided_on)}. {pdf.plain(f.how_words)}.",
        ),
        ("normal", f"Votes: {pdf.plain(f.count)}."),
        (
            "small",
            pdf.plain("Rule: " + ". ".join(x for x in (f.rule_words, f.citation) if x) + "."),
        ),
    ]
    if f.disputes:
        p.append(("normal", pdf.plain(f.disputes)))
    if f.superseded_by:
        p.append(("small", pdf.plain(f"Replaced since by {f.superseded_by}.")))
    p += [("gap", ""), ("subheading", "The motion")]
    p += pdf.paragraphs(pdf.plain(f.motion))
    if f.documents:
        p += [("gap", ""), ("subheading", "Documents attached to the motion")]
        for title, digest in f.documents:
            p.append(("small", pdf.plain(f"{title} (SHA-256 {digest})")))
    signed = [v for v in f.votes if v.signed]
    others = [v for v in f.votes if not v.signed]
    if signed:
        p += [
            ("gap", ""),
            ("subheading", "Electronic signatures"),
            (
                "small",
                "Each board member below approved the written consent by signing it in the "
                "portal, signed in to their own account.",
            ),
        ]
        for v in signed:
            p.append(("normal", f"**/s/ {pdf.plain(v.name)}**, {pdf.plain(v.office)}"))
            p.append(("small", pdf.plain(f"{v.how}, {when_words(v.at)}")))
    if others:
        title = "Other board members" if signed else "How each board member voted"
        p += [("gap", ""), ("subheading", title)]
        for v in others:
            p.append(
                ("normal", f"**{pdf.plain(v.name)}**, {pdf.plain(v.office)}: {pdf.plain(v.vote)}")
            )
            detail = ", ".join(x for x in (v.how, when_words(v.at)) if x)
            if detail:
                p.append(("small", pdf.plain(detail)))
    p += [
        ("gap", ""),
        (
            "small",
            pdf.plain(
                f"This record was made by the association's portal on "
                f"{when_words(made_at)} from its permanent vote records, which cannot be "
                f"changed. Names and offices are those of the day of each vote.{check}"
            ),
        ),
    ]
    return pdf.render(p, title=pdf.plain(f"Record of board action: {heading}")[:200])


def record_for(result: BoardDecisionResult) -> BoardDecisionRecord | None:
    return BoardDecisionRecord.objects.filter(result=result).first()


def get_or_make(result: BoardDecisionResult, *, actor, request=None) -> BoardDecisionRecord:
    """The kept record, made on this first download (owner 2026-12-22)."""
    from documents import services as documents
    from documents.models import Category, Visibility
    from governance import agenda, minutes_withheld

    policy.require(actor, "agenda.view")
    if agenda.withheld_from(actor, result.decision.item):
        raise RecordError("You're recused: this is your own matter.")
    if not eligible(result):
        raise RecordError("Only an adopted decision has a vote record.")
    existing = record_for(result)
    if existing is not None:
        return existing
    with transaction.atomic():
        lock(BoardDecisionResult, result.pk)
        existing = record_for(result)
        if existing is not None:
            return existing
        # Before the disputes are read: one that lands meanwhile counts as later.
        now = timezone.now()
        if _open_dispute(result.decision):
            # As the minutes wait for it (live_meeting.refuse_minutes_with_disputes).
            raise RecordError(
                "A vote recorded by phone on this decision is disputed: settle it (My items) "
                "before the vote record is made."
            )
        f = facts(result)
        meeting_at = _meeting_at(result)  # kept: a later look states the same day
        ref = _new_ref()
        while BoardDecisionRecord.objects.filter(ref=ref).exists():  # pragma: no cover
            ref = _new_ref()
        data = render(f, ref, made_at=now)
        upload = SimpleUploadedFile(f"{ref}.pdf", data, content_type="application/pdf")
        try:
            document = documents.create_document(
                title=(f"Vote record {ref}: " + (f"{f.number}, " if f.number else "") + f.title)[
                    :200
                ],
                category=Category.MINUTES,
                visibility=Visibility.BOARD,
                folder=agenda._folder(FOLDER, Visibility.BOARD),
                file=upload,
                dated_on=f.decided_on,
                description="Record of board action made by the portal from its vote records.",
                actor=SYSTEM,
                request=request,
            )
        except (documents.DocumentError, agenda.AgendaError) as exc:
            raise RecordError(str(exc)) from exc
        version = document.versions.order_by("-number").first()
        record = BoardDecisionRecord.objects.create(
            result=result,
            ref=ref,
            document=document,
            version=version,
            sha256=hashlib.sha256(data).hexdigest(),
            made_by=actor,
            made_at=now,
            meeting_at=meeting_at,
        )
        minutes_withheld.withhold_vote_record(record)
        record_event(
            "agenda.vote_record_made",
            actor=actor,
            request=request,
            target=result.decision.item,
            metadata={"decision_id": result.decision_id, "record_id": record.pk},
        )
    return record


def withhold_private() -> None:
    """Daily: the private decisions' records, also from a member whose own matter it became
    since, and those made before they were withheld (#576)."""
    from governance import minutes_withheld

    rows = BoardDecisionRecord.objects.filter(result__decision__item__private=True)
    for record in rows.select_related("result__decision__item"):
        minutes_withheld.withhold_vote_record(record)


def disputed_since(record: BoardDecisionRecord) -> bool:
    """A phone vote was disputed after the kept record was made: the file
    does not say so (it is never changed), so the item page does."""
    from governance.models import PhoneVoteAnswer

    with system_access("board vote record: disputed since"):
        return (
            PhoneVoteAnswer.objects.unscoped("vote record: disputed since")
            .filter(
                vote__decision=record.result.decision_id,
                confirmed=False,
                answered_at__gt=record.made_at,
            )
            .exists()
        )


def by_hash(digest: str) -> BoardDecisionRecord | None:
    return (
        BoardDecisionRecord.objects.filter(sha256=digest)
        .select_related("result", "result__decision", "result__decision__item")
        .first()
    )


def by_code(code: str) -> BoardDecisionRecord | None:
    code = normalize(code)
    if not REF_RE.match(code):
        return None
    return (
        BoardDecisionRecord.objects.filter(ref=code)
        .select_related("result", "result__decision", "result__decision__item")
        .first()
    )


def is_private(record: BoardDecisionRecord) -> bool:
    return bool(record.result.decision.item.private)
