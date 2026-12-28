"""Amendment ballots (owner 2026-12-18, "Build the amendment voting").

The board drafts a ballot of proposed amendments to the Declaration and the
Bylaws: one question per section, each showing its document, today's text,
the proposed text (as a redline that also prints in black and white), the
reason and the impact. Kinds of change (owner 2026-12-18, "rewrite a whole
section, or strike a section"): change the wording, rewrite in full, strike
(the number is kept and the text says what applies instead), add a new
section (the next free number; nothing is renumbered), or move the section
to the other document (one question that must reach both documents'
majorities).

Opening the ballot opens one formal vote per question (models_amendments.py)
with its document's G-02 threshold, at the owners' meeting the ballot
belongs to (owner's choices 2026-12-18: ballots before the meeting are
absentee ballots closing when the meeting starts; an independent teller per
ballot confirms and certifies the count; the board sees only turnout until
the teller certifies). Every owner with a login is emailed one personal
link for the whole ballot; homes no email reaches get one letter stating the
purpose of the amendments, through Paper mail (paper_voting.py).
"""

from __future__ import annotations

import datetime
import logging

from django.conf import settings
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from core.needs import Need
from core.policy import can, require
from core.scoping import system_access
from core.text import ended, single_line
from governance.models import (
    OWNER_MEETING_KINDS,
    Ballot,
    Meeting,
    MeetingStatus,
    Vote,
    VoteKind,
    VoteOption,
    VoteStatus,
)
from governance.models_amendments import (
    DOCUMENT_VOTE_TYPES,
    AmendDocument,
    AmendKind,
    Amendment,
    AmendmentBallot,
    AmendmentBallotStatus,
)

TEXT_LIMIT = 20000
FOR, AGAINST = "For", "Against"
DECLARANT_CITATION = "68 Pa.C.S. § 5219(d)"

KIND_NOTES = {
    AmendKind.CHANGE: "Changes some of the section's words. Removed words are struck "
    "through and in [brackets]; added words are bold and underlined.",
    AmendKind.REWRITE: "Replaces the whole section with new text, shown side by side.",
    AmendKind.STRIKE: "Deletes the section. Its number is kept and marked deleted, so no "
    "other section is renumbered.",
    AmendKind.ADD: "Adds a new section at the next free number. Nothing is renumbered.",
    AmendKind.MOVE: "Moves the section to the other document. It passes only if it reaches "
    "both documents' majorities.",
}


log = logging.getLogger(__name__)


class AmendmentError(ValueError):
    pass


class AmendmentNotYet(AmendmentError):
    """A step still to do before the ballot opens (the meeting's notice, with time left to
    send it): shown as information, not as an error."""


# --- Reading ------------------------------------------------------------------------------


def visible_ballots(user):
    """Ballots this person may see: open ones for everyone who may see
    votes; drafts only for the board."""
    rows = AmendmentBallot.objects.select_related("meeting")
    if not can(user, "vote.manage"):
        rows = rows.exclude(status=AmendmentBallotStatus.DRAFT)
    return rows


def amendments(ballot: AmendmentBallot) -> list[Amendment]:
    return list(ballot.amendments.select_related("vote").order_by("position", "id"))


def votes(ballot: AmendmentBallot) -> list[Vote]:
    return [a.vote for a in amendments(ballot) if a.vote_id]


def of_vote(vote: Vote) -> AmendmentBallot | None:
    """The ballot a vote is one question of, or None."""
    with system_access("amendment ballot of a vote"):
        row = Amendment.objects.filter(vote_id=vote.pk).select_related("ballot").first()
    return row.ballot if row else None


def closes_at(ballot: AmendmentBallot):
    return ballot.closes_at or (ballot.meeting.starts_at if ballot.meeting_id else None)


def certified(ballot: AmendmentBallot) -> bool:
    from governance.models import AmendmentReviewCertificate

    vote_ids = [v.pk for v in votes(ballot)]
    if not vote_ids:
        return False
    with system_access("amendment certificates"):
        done = AmendmentReviewCertificate.objects.filter(vote_id__in=vote_ids).count()
    return done == len(vote_ids)


def state(ballot: AmendmentBallot, now=None) -> str:
    """draft, open, counting (voting closed, the teller has not certified),
    certified."""
    if ballot.status == AmendmentBallotStatus.DRAFT:
        return "draft"
    now = now or timezone.now()
    deadline = closes_at(ballot)
    if deadline and deadline > now and any(v.status == VoteStatus.OPEN for v in votes(ballot)):
        return "open"
    return "certified" if certified(ballot) else "counting"


STATE_LABELS = {
    "draft": "Draft",
    "open": "Open",
    "counting": "Teller counting",
    "certified": "Certified",
}


def coming_meetings() -> list[Meeting]:
    """Scheduled owners' meetings still to come: a ballot belongs to one."""
    return list(
        Meeting.objects.filter(
            kind__in=OWNER_MEETING_KINDS,
            status=MeetingStatus.SCHEDULED,
            starts_at__gt=timezone.now(),
        ).order_by("starts_at")
    )


def library_sections(document: str) -> list[dict]:
    """The sections as they read today: the adopted document with every
    amendment in effect applied (release 3, governance.amendment_record)."""
    from governance import amendment_record

    return [
        {"section": e["section"], "text": e["text"]}
        for e in amendment_record.as_amended(document, library_base(document))
    ]


def refresh_library() -> None:
    """Build the help assistant's library of the documents when it is out of date (it was
    built only when someone asked the assistant). Cheap when nothing changed."""
    from community import assistant

    try:
        assistant.ensure_library()
    except Exception:  # never let a broken file stop the ballot page
        log.warning("amendment page: library rebuild failed", exc_info=True)


def library_status(document: str) -> dict:
    """Why the portal has no sections of ``document`` to offer, in words the board can act on
    (owner 2026-12-20: he uploaded the PDF to Documents and still read "no readable text").
    Returns {"why": key, "text": words, "fix_url": link or ""}; why is "" when sections were
    found. Builds the help assistant's library first when it is out of date: it was built only
    when someone asked the assistant, so a document added since never reached this page."""
    from community import assistant, docread
    from community.models_assistant import AssistantPassage
    from documents.models import Visibility

    label = AmendDocument(document).label
    setup = reverse("setup_step", args=["documents"])
    refresh_library()
    if library_base(document):
        return {"why": "", "text": "", "fix_url": ""}
    source = docread.sources().single.get(document)

    def out(why, text, fix_url=setup):
        return {"why": why, "text": text, "fix_url": fix_url}

    if source is None:
        return out(
            "not_listed",
            Need(
                f"The portal doesn't know which document is the {label}. Uploading it to "
                f"Documents isn't enough: in Community setup, Governing documents, choose it "
                f"as the {label} (or upload it there).",
                "setup_documents",
                action="Choose it",
            ),
        )
    if source.visibility != Visibility.OWNERS:
        return out(
            "board_only",
            Need(
                f"The {label} listed in Governing documents is board-only. The portal reads "
                "the owners' copy: share it with all owners in Documents.",
                "document",
                args=[source.pk],
                action="Share it",
            ),
            reverse("document_detail", args=[source.pk]),
        )
    if assistant.DRAFT.search(source.title or ""):
        return out(
            "draft",
            f'The {label} listed is titled as a draft or proposal ("{source.title}"), so the '
            "portal doesn't treat it as the document in force. Rename it, or list the adopted "
            "copy.",
            reverse("document_detail", args=[source.pk]),
        )
    ok, why = docread.readable(source)
    if not ok:
        return out("unreadable", f"The {label}'s file can't be read yet: {why}")
    has_text = AssistantPassage.objects.filter(
        source=AssistantPassage.Source.DOCUMENT, document=source
    ).exists()
    if not has_text:
        from community import scantext

        scan = scantext.status(source)
        if scan is not None:
            # The portal reads the scan itself (D-SCAN-TEXT): say where that reading stands.
            return out(
                "no_text",
                Need(
                    f"The {label}'s file is a scan (pictures of pages). {scan['text']} Its "
                    "sections appear here once the reading is done; lines the two readings "
                    "disagree on are checked in Community setup, Governing documents.",
                    "setup_documents",
                    action="See the reading",
                ),
            )
        return out(
            "no_text",
            Need(
                f"The {label}'s file has no text the portal can read: it looks like a scan "
                "(pictures of pages). The portal reads scans by itself shortly after they are "
                "listed in Community setup, Governing documents, and asks the board to check "
                "the lines its two readings disagree on; or upload a copy with text (a PDF "
                "saved from Word).",
                "setup_documents",
                action="Open it",
            ),
        )
    return out(
        "no_sections",
        f"The portal read the {label} but found no numbered sections in it (Section 5.1, "
        "§ 5.1 or 5.1 at the start of a line).",
        "",
    )


def library_base(document: str) -> list[dict]:
    """The sections of the adopted document the portal can read (the help
    assistant's library, community.assistant): one entry per numbered
    section, its lettered items joined back together, in document order."""
    from community.assistant import _base
    from community.models_assistant import AssistantPassage

    if document not in AmendDocument.values:
        return []
    rows = AssistantPassage.objects.filter(
        source=AssistantPassage.Source.DOCUMENT, kind=document
    ).order_by("position", "id")
    out: dict[str, dict] = {}
    for p in rows:
        number = _base(p.section or "")
        # An Article, Part or Chapter's opening words are no section (stand-in SIR-501).
        if not number or number.startswith(("Article", "Part", "Chapter")):
            continue
        entry = out.setdefault(number, {"section": number, "parts": []})
        if p.text not in entry["parts"]:
            entry["parts"].append(p.text)
    return [
        {"section": e["section"], "text": "\n\n".join(e["parts"]).strip()} for e in out.values()
    ]


# --- Drafting -----------------------------------------------------------------------------


def _clean(text) -> str:
    return (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()


def _draft(ballot: AmendmentBallot) -> None:
    if ballot.status != AmendmentBallotStatus.DRAFT:
        raise AmendmentError("The ballot is open: what owners vote on can't change.")


def _check_meeting(meeting) -> None:
    if meeting is None or meeting.kind not in OWNER_MEETING_KINDS:
        raise AmendmentError("Choose the owners' meeting this ballot is voted at.")
    if meeting.status != MeetingStatus.SCHEDULED or meeting.starts_at <= timezone.now():
        raise AmendmentError("Choose an owners' meeting that is still to come.")


def create_ballot(*, title, purpose, meeting, actor, request=None) -> AmendmentBallot:
    require(actor, "vote.manage")
    title = single_line(title or "")[:200]
    purpose = _clean(purpose)
    if not title:
        raise AmendmentError("Give the ballot a title.")
    if not purpose:
        raise AmendmentError("Say what the amendments are for: the cover letter opens with it.")
    if len(purpose) > TEXT_LIMIT:
        raise AmendmentError("The purpose is too long.")
    _check_meeting(meeting)
    ballot = AmendmentBallot.objects.create(
        title=title, purpose=purpose, meeting=meeting, created_by=actor
    )
    record_event("amendment.ballot_created", actor=actor, request=request, target=ballot)
    return ballot


def update_ballot(
    ballot: AmendmentBallot, *, title, purpose, meeting, actor, request=None
) -> AmendmentBallot:
    require(actor, "vote.manage")
    _draft(ballot)
    title = single_line(title or "")[:200]
    purpose = _clean(purpose)
    if not title or not purpose:
        raise AmendmentError("Give the ballot a title and say what the amendments are for.")
    if len(purpose) > TEXT_LIMIT:
        raise AmendmentError("The purpose is too long.")
    _check_meeting(meeting)
    AmendmentBallot.objects.filter(pk=ballot.pk).update(
        title=title, purpose=purpose, meeting=meeting
    )
    record_event("amendment.ballot_changed", actor=actor, request=request, target=ballot)
    ballot.refresh_from_db()
    return ballot


def _next_position(ballot) -> int:
    last = ballot.amendments.order_by("-position").values_list("position", flat=True).first()
    return (last or 0) + 1


def add_sections(
    ballot: AmendmentBallot, *, document: str, sections: list[str], actor, request=None
) -> list[Amendment]:
    """One draft question per chosen section, today's text filled in from
    the library; the board then writes the change, the reason and the
    impact."""
    require(actor, "vote.manage")
    _draft(ballot)
    if document not in AmendDocument.values:
        raise AmendmentError("Choose the Declaration or the Bylaws.")
    known = {s["section"]: s["text"] for s in library_sections(document)}
    chosen = [s for s in dict.fromkeys(sections) if s in known]
    if not chosen:
        raise AmendmentError("Choose at least one section.")
    made = []
    with transaction.atomic():
        AmendmentBallot.objects.select_for_update().get(pk=ballot.pk)
        for number in chosen:
            made.append(
                Amendment.objects.create(
                    ballot=ballot,
                    position=_next_position(ballot),
                    document=document,
                    kind=AmendKind.CHANGE,
                    section=number,
                    current_text=known[number][:TEXT_LIMIT],
                    proposed_text=known[number][:TEXT_LIMIT],
                    reason="",
                    impact="",
                )
            )
    record_event(
        "amendment.sections_added",
        actor=actor,
        request=request,
        target=ballot,
        metadata={"count": len(made)},
    )
    return made


FIELDS = (
    "document",
    "kind",
    "section",
    "heading",
    "summary",
    "current_text",
    "proposed_text",
    "applies_instead",
    "moves_to_document",
    "moves_to_section",
    "reason",
    "impact",
    "special_matter",
)


def _validated(data: dict) -> dict:
    d = {k: data.get(k) for k in FIELDS}
    for key in (
        "current_text",
        "proposed_text",
        "applies_instead",
        "reason",
        "impact",
    ):
        d[key] = _clean(d[key])
        if len(d[key]) > TEXT_LIMIT:
            raise AmendmentError("A text is too long.")
    for key in ("section", "moves_to_section"):
        d[key] = single_line(d[key] or "").removeprefix("§").strip()[:20]
    d["heading"] = single_line(d["heading"] or "")[:200]
    d["summary"] = single_line(d["summary"] or "")[:160]
    d["special_matter"] = d["special_matter"] if d["special_matter"] in ("no", "yes") else ""
    if not d["special_matter"]:
        raise AmendmentError(
            "Answer whether the change touches a use of a home, an allocated interest, a "
            f"boundary or a Declarant right ({DECLARANT_CITATION})."
        )
    if d["document"] not in AmendDocument.values:
        raise AmendmentError("Choose the Declaration or the Bylaws.")
    if d["kind"] not in AmendKind.values:
        raise AmendmentError("Choose the type of change.")
    if not d["section"]:
        raise AmendmentError("Give the section number.")
    if not d["reason"]:
        raise AmendmentError("Give the reason for the change.")
    if not d["impact"]:
        raise AmendmentError("Say what the change means for owners (its impact).")
    kind = d["kind"]
    if kind != AmendKind.MOVE:
        d["moves_to_document"], d["moves_to_section"] = "", ""
    if kind != AmendKind.STRIKE:
        d["applies_instead"] = ""
    if kind == AmendKind.ADD:
        d["current_text"] = ""
        if not d["proposed_text"]:
            raise AmendmentError("Write the new section's text.")
    elif not d["current_text"]:
        raise AmendmentError("Give the section's text as it reads today.")
    if kind in (AmendKind.CHANGE, AmendKind.REWRITE):
        if not d["proposed_text"]:
            raise AmendmentError("Write the proposed text (or choose Strike the section).")
        if d["proposed_text"] == d["current_text"]:
            raise AmendmentError("The proposed text is the same as today's.")
    if kind == AmendKind.STRIKE:
        d["proposed_text"] = ""
        if not d["applies_instead"]:
            raise AmendmentError(
                "Say what applies once the section is struck (the Act, another section, "
                "or nothing)."
            )
    if kind == AmendKind.MOVE:
        # Two documents only: a move goes to the other one (owner 2026-12-20: the guided
        # form doesn't ask).
        if not d["moves_to_document"] and d["document"] in AmendDocument.values:
            d["moves_to_document"] = next(v for v in AmendDocument.values if v != d["document"])
        if d["moves_to_document"] not in AmendDocument.values:
            raise AmendmentError("Choose the document the section moves to.")
        if d["moves_to_document"] == d["document"]:
            raise AmendmentError("A move goes to the other document.")
        if not d["moves_to_section"]:
            raise AmendmentError("Give the section number it takes there.")
        d["proposed_text"] = d["proposed_text"] or d["current_text"]
    return d


def _numbers_checked(ballot, d: dict, *, skip_id=None) -> None:
    """A new section takes a number the document does not use yet (Aikido
    PR 232): never one of its sections in the library, never one another
    amendment on this ballot names. The same for the number a moved section
    takes in the other document. And one amendment per section: no two
    amendments name the same section in any way."""
    others = list(ballot.amendments.exclude(pk=skip_id))

    def gives(a) -> set:
        out = set()
        if a.kind == AmendKind.ADD:
            out.add((a.document, a.section))
        if a.kind == AmendKind.MOVE:
            out.add((a.moves_to_document, a.moves_to_section))
        return out

    def names(a) -> set:
        return {(a.document, a.section)} | gives(a)

    mine = Amendment(**{k: d[k] for k in FIELDS})
    for document, number in gives(mine):
        label = AmendDocument(document).label
        if number in {s["section"] for s in library_sections(document)}:
            raise AmendmentError(
                f"{label} § {number} already exists: a new section takes the next free number."
            )
    # One amendment per section: no two questions ever name the same section
    # (as the one changed, struck or moved, or the one added or moved into),
    # so owners never approve two treatments of one section.
    for other in others:
        clash = sorted(names(mine) & names(other))
        if clash:
            document, number = clash[0]
            raise AmendmentError(
                f"Amendment {other.position} already names "
                f"{AmendDocument(document).label} § {number}: one amendment per section."
            )


def save_amendment(
    ballot: AmendmentBallot,
    data: dict,
    *,
    amendment: Amendment | None = None,
    actor,
    request=None,
) -> Amendment:
    require(actor, "vote.manage")
    _draft(ballot)
    d = _validated(data)
    with transaction.atomic():
        AmendmentBallot.objects.select_for_update().get(pk=ballot.pk)
        _numbers_checked(ballot, d, skip_id=amendment.pk if amendment is not None else None)
        if amendment is None:
            amendment = Amendment.objects.create(
                ballot=ballot, position=_next_position(ballot), **d
            )
            action = "amendment.added"
        else:
            if amendment.ballot_id != ballot.pk:
                raise AmendmentError("That amendment is on another ballot.")
            Amendment.objects.filter(pk=amendment.pk).update(**d)
            amendment.refresh_from_db()
            action = "amendment.changed"
    record_event(
        action,
        actor=actor,
        request=request,
        target=ballot,
        metadata={
            "amendment_id": amendment.pk,
            "kind": d["kind"],
            "document": d["document"],
            "special_matter": d["special_matter"],
        },
    )
    return amendment


def remove_amendment(amendment: Amendment, *, actor, request=None) -> None:
    require(actor, "vote.manage")
    ballot = amendment.ballot
    _draft(ballot)
    with transaction.atomic():
        AmendmentBallot.objects.select_for_update().get(pk=ballot.pk)
        Amendment.objects.filter(pk=amendment.pk).delete()
        # Keep the numbering 1, 2, 3 for the questions that remain.
        for i, row in enumerate(ballot.amendments.order_by("position", "id"), start=1):
            if row.position != i:
                Amendment.objects.filter(pk=row.pk).update(position=1000 + i)
        for row in ballot.amendments.filter(position__gte=1000):
            Amendment.objects.filter(pk=row.pk).update(position=row.position - 1000)
    record_event(
        "amendment.removed",
        actor=actor,
        request=request,
        target=ballot,
        metadata={"amendment_id": amendment.pk},
    )


def teller_choices() -> list[dict]:
    from governance import statute_rules

    return statute_rules.reviewer_choices()


def name_teller(ballot: AmendmentBallot, *, person, actor, request=None) -> AmendmentBallot:
    """The independent teller for the whole ballot (owner's choice
    2026-12-18): a current owner, never a board member or the manager. Once
    the ballot is open another is named only when the present one can't finish
    the count (``teller_problem``, D-AMEND-TELLER)."""
    require(actor, "vote.manage")
    if ballot.status != AmendmentBallotStatus.DRAFT:
        return _replace_teller(ballot, person=person, actor=actor, request=request)
    if why := _teller_refused(person):
        raise AmendmentError(why)
    drafts = AmendmentBallot.objects.filter(pk=ballot.pk, status=AmendmentBallotStatus.DRAFT)
    if not drafts.update(teller=person):  # opened a moment ago
        return _replace_teller(ballot, person=person, actor=actor, request=request)
    record_event("amendment.teller_named", actor=actor, request=request, target=ballot)
    ballot.refresh_from_db()
    return ballot


def _teller_refused(person) -> str:
    """Why this person can't be a ballot's teller, or ""."""
    from governance import statute_rules

    if why := statute_rules._not_independent(person):
        return why.replace("reviewer", "teller")
    if person.pk not in {r["pk"] for r in teller_choices()}:
        return "Choose a current owner who is neither on the board nor the manager."
    return ""


def teller_problem(ballot: AmendmentBallot) -> str:
    """Why the teller of an open ballot can't finish its count, or "". Then, and only
    then, the board may name another: never because it would like a different count."""
    from community.models import Person
    from governance import amendment_paper

    if ballot.status != AmendmentBallotStatus.OPEN or certified(ballot):
        return ""
    with system_access("amendment teller"):
        teller = Person.objects.filter(pk=ballot.teller_id).first()
    if teller is None:
        return "The ballot has no teller."
    if _teller_refused(teller):
        return (
            f"{teller.display_name} can no longer be the teller: a teller is a current owner "
            "who is neither on the board nor the manager."
        )
    if amendment_paper.waits_for_another(ballot, teller):
        return (
            f"A paper ballot waits that {teller.display_name} can't check: it is from their own "
            "home, they sent it in, or they have no portal login."
        )
    return ""


def _replace_teller(ballot: AmendmentBallot, *, person, actor, request=None) -> AmendmentBallot:
    from governance import amendment_paper

    with transaction.atomic():
        # Nothing is checked or certified while the teller changes.
        ballot = amendment_paper._hold_ballot(ballot.pk)
        if ballot.status != AmendmentBallotStatus.OPEN or certified(ballot):
            raise AmendmentError("The count is already certified: the teller stays.")
        if not teller_problem(ballot):
            raise AmendmentError(
                "The ballot is open and its teller can finish the count, so the teller stays."
            )
        if why := _teller_refused(person):
            raise AmendmentError(why)
        if person.pk == ballot.teller_id or amendment_paper.waits_for_another(ballot, person):
            raise AmendmentError(
                "A paper ballot waits that this person can't check: it is from their own home, "
                "they sent it in, or they have no portal login. Choose another owner."
            )
        was = ballot.teller_id
        AmendmentBallot.objects.filter(pk=ballot.pk).update(teller=person)
        record_event(
            "amendment.teller_replaced",
            actor=actor,
            request=request,
            target=ballot,
            metadata={"old_person_id": was, "person_id": person.pk},
        )
    ballot.refresh_from_db()
    return ballot


# --- Opening ------------------------------------------------------------------------------


def _vote_text(a: Amendment) -> str:
    from governance import redline

    parts = [f"{a.kind_title}: {a.label}" + (f" ({a.heading})" if a.heading else "")]
    if a.kind == AmendKind.CHANGE or a.reworded:
        parts.append("Redline: " + redline.plain(a.current_text, a.proposed_text))
    if a.current_text:
        parts.append("Today it reads:\n" + a.current_text)
    if a.kind == AmendKind.STRIKE:
        parts.append("Once struck, what applies instead:\n" + a.applies_instead)
    elif a.kind == AmendKind.MOVE:
        to = AmendDocument(a.moves_to_document).label
        parts.append(f"It would read, as {to} § {a.moves_to_section}:\n" + a.proposed_text)
    else:
        parts.append("It would read:\n" + a.proposed_text)
    parts.append("Reason:\n" + a.reason)
    parts.append("Impact:\n" + a.impact)
    return "\n\n".join(parts)


def open_ballot(ballot: AmendmentBallot, *, closes_at=None, actor, request=None):
    """Open every question at once: one formal vote each, fixed from now on;
    then one email per owner and one letter per home no email reaches."""
    from governance import services as gov
    from governance import statute_rules, vote_types
    from governance.models import AmendmentReviewer

    require(actor, "vote.manage")
    with transaction.atomic():
        ballot = AmendmentBallot.objects.select_for_update().get(pk=ballot.pk)
        _draft(ballot)
        rows = amendments(ballot)
        if not rows:
            raise AmendmentError("Add at least one amendment before opening the ballot.")
        for a in rows:
            try:
                _numbers_checked(
                    ballot, _validated({k: getattr(a, k) for k in FIELDS}), skip_id=a.pk
                )
            except AmendmentError as exc:
                raise AmendmentError(f"Amendment {a.position} ({a.label}): {exc}") from exc
            if a.special_matter == "yes":
                raise AmendmentError(
                    f"Amendment {a.position} ({a.label}) changes a use of a home, an "
                    "allocated interest, a boundary or a Declarant right: that needs the "
                    "consent of every owner it affects and of the Declarant "
                    f"({DECLARANT_CITATION}), not a ballot. Take it off the ballot and ask "
                    "the association's attorney."
                )
        meeting = Meeting.objects.get(pk=ballot.meeting_id)
        deadline = closes_at or ballot.closes_at or meeting.starts_at
        try:
            statute_rules.check_amendment_meeting(
                meeting,
                deadline,
                noun="amendment ballot",
                short="amendment ballot",
                matters=[f"amendment:{a.pk}" for a in rows],
            )
        except statute_rules.NoticeNotSentYet as exc:
            raise AmendmentNotYet(str(exc)) from exc
        except statute_rules.StatuteError as exc:
            raise AmendmentError(str(exc)) from exc
        if ballot.teller_id is None:
            raise AmendmentError(
                "Name the independent teller who receives and counts the ballots before "
                f"opening ({statute_rules.AMENDMENT_CITATION})."
            )
        teller = ballot.teller
        why = statute_rules._not_independent(teller)
        if why or teller.pk not in {r["pk"] for r in teller_choices()}:
            raise AmendmentError(
                "The teller is no longer independent (an owner, not on the board, not the "
                "manager): name another."
            )
        for a in rows:
            vote_type = DOCUMENT_VOTE_TYPES[a.document]
            vote = Vote.objects.create(
                title=f"Amendment {a.position}: {a.label}"[:200],
                kind=VoteKind.FORMAL,
                description=_vote_text(a),
                secret=False,
                closes_at=deadline,
                meeting=meeting,
                amends_bylaws=vote_type == vote_types.BYLAWS,
                vote_type=vote_type,
                created_by=actor,
            )
            for i, label in enumerate((FOR, AGAINST)):
                VoteOption.objects.create(vote=vote, label=label, position=i)
            record_event(
                "vote.created",
                actor=actor,
                request=request,
                target=vote,
                metadata={"kind": VoteKind.FORMAL, "options": 2, "vote_type": vote_type},
            )
            AmendmentReviewer.objects.create(vote=vote, person=teller, named_by=actor)
            also = {}
            if a.kind == AmendKind.MOVE:
                other = DOCUMENT_VOTE_TYPES[a.moves_to_document]
                percent, basis, cite = vote_types.threshold(other)
                if percent is None:
                    raise AmendmentError(
                        "Set the pass rule for amending the "
                        f"{AmendDocument(a.moves_to_document).label} in Community settings."
                    )
                also = {
                    "also_vote_type": other,
                    "also_pass_percent": percent,
                    "also_basis": basis,
                    "also_citation": (cite or "")[:300],
                }
            Amendment.objects.filter(pk=a.pk).update(vote=vote, **also)
        AmendmentBallot.objects.filter(pk=ballot.pk).update(
            status=AmendmentBallotStatus.OPEN,
            opened_at=timezone.now(),
            opened_by=actor,
            closes_at=deadline,
        )
        for a in amendments(ballot):
            try:
                gov.open_vote(
                    a.vote,
                    opens_at=timezone.now(),
                    closes_at=deadline,
                    actor=actor,
                    request=request,
                )
            except gov.GovernanceError as exc:
                raise AmendmentError(str(exc)) from exc
        ballot.refresh_from_db()
        record_event(
            "amendment.ballot_opened",
            actor=actor,
            request=request,
            target=ballot,
            metadata={"amendments": len(rows)},
        )
    # After the commit: a failure here never undoes the opening; a home no
    # email reaches still gets its letter (paper_voting.prepare).
    from governance import ballot_links, paper_voting

    sent = ballot_links.issue(ballot)
    paper_voting.prepare(ballot, actor=actor)
    return ballot, sent


def link_email(ballot: AmendmentBallot, link: str) -> tuple[str, str]:
    """Subject and words of the email with an owner's personal, single-use,
    signed-in link (D24) to the whole ballot (``ballot_links.deliver``)."""
    from core.site_name import short_name
    from governance import window

    rows = amendments(ballot)
    listing = "\n".join(f"{a.position}. {a.label}: {a.kind_title}" for a in rows)
    return (
        f"[{short_name()}] Vote on proposed amendments: {ballot.title}"[:200],
        f"The board proposes amendments to our governing documents: {ended(ballot.title)}\n\n"
        f"{ballot.purpose}\n\n"
        f"There {'are' if len(rows) != 1 else 'is'} {len(rows)} "
        f"amendment{'s' if len(rows) != 1 else ''}, each voted on "
        f"separately:\n{listing}\n\n"
        f"Vote by {window.when(ballot.closes_at)}. Ballots before the meeting "
        f"({ballot.meeting.title}, {window.when(ballot.meeting.starts_at)}) count as "
        "absentee ballots.\n\n"
        "To vote, use this link, which is for you alone. You will sign in before your "
        "ballot is recorded. The link works once and cannot be used by anyone else, so "
        f"please do not forward it.\n\n{link}\n\n"
        "You can also vote from Votes and surveys on our website while voting is open."
        f"\n\n-- \n{settings.SITE_NAME}",
    )


# --- Voting -------------------------------------------------------------------------------


def ballot_page(ballot: AmendmentBallot, user) -> dict:
    """What this person sees of each question: their homes' ballots so far
    and the homes still to vote."""
    from governance import services as gov

    rows = []
    lots: dict[int, object] = {}
    for a in amendments(ballot):
        entry = {"amendment": a, "mine": [], "can_vote": False}
        if a.vote_id:
            entry["mine"] = gov.my_ballots(a.vote, user)
            choices = gov.ballot_choices_for(a.vote, user)
            entry["can_vote"] = choices["can_vote"]
            entry["lot_ids"] = {lot.pk for lot in choices["lots"]}
            for lot in choices["lots"]:
                lots.setdefault(lot.pk, lot)
        rows.append(entry)
    # First received counts (owner 2026-12-18): a home whose paper ballot
    # waits for the teller cannot also vote online.
    from governance import amendment_paper

    on_paper = amendment_paper.waiting_lot_ids(ballot) & set(lots)
    paper_lots = sorted((lots.pop(i) for i in on_paper), key=lambda lot: lot.label)
    if amendment_paper.is_teller(user, ballot):  # never for another home (``cast``)
        lots = {pk: lot for pk, lot in lots.items() if not lot.by_proxy}
    for entry in rows:
        entry["lot_ids"] = entry.get("lot_ids", set()) & set(lots)
        entry["can_vote"] = bool(entry["can_vote"] and entry["lot_ids"])
    lot_list = sorted(lots.values(), key=lambda lot: lot.label)
    gov.mark_shared_homes(lot_list)
    return {
        "rows": rows,
        "lots": lot_list,
        "can_vote": bool(lot_list),
        "paper_waiting": paper_lots,
    }


def cast(ballot: AmendmentBallot, *, lot_id: int, choices: dict, actor, request=None) -> int:
    """Cast one home's ballot on the questions answered (``choices``:
    amendment id -> "for" or "against"). All are recorded or none. A
    question left blank stays open for that home until voting closes."""
    from governance import services as gov

    if ballot.status != AmendmentBallotStatus.OPEN:
        require(actor, "vote.cast")
        raise AmendmentError("This ballot is not open.")
    if not any(gov.ballot_choices_for(vote, actor)["lots"] for vote in votes(ballot)):
        require(actor, "vote.cast")  # a proxy holder without a home may, for any question left
    picked = {}
    for a in amendments(ballot):
        answer = (choices.get(a.pk) or "").strip().lower()
        if answer in ("for", "against"):
            picked[a] = FOR if answer == "for" else AGAINST
    if not picked:
        raise AmendmentError("Choose For or Against on at least one amendment.")
    # Only the actor's own homes that may still vote, before anything about
    # the home is said (review SEC-002: no hint whether another home's paper
    # ballot waits).
    own = {
        lot.pk: lot.by_proxy
        for a in picked
        if a.vote_id
        for lot in gov.ballot_choices_for(a.vote, actor)["lots"]
    }
    if int(lot_id or 0) not in own:
        raise AmendmentError("Choose which of your homes this ballot is for.")
    from governance import amendment_paper

    if own[int(lot_id)] and amendment_paper.is_teller(actor, ballot):
        # They read and may refuse the home's paper ballot (0.191.0 review).
        raise AmendmentError(
            "You count this ballot's paper votes, so you can't vote by proxy for another home. "
            "Its owner can vote, or give the proxy to someone else."
        )

    try:
        with transaction.atomic():
            # First received counts: checked again under the home's lock, so a
            # paper ballot arriving now is never counted twice.
            from core.locks import lock

            lock(amendment_paper.HOME_LOCK, int(lot_id or 0))
            if int(lot_id or 0) in amendment_paper.waiting_lot_ids(ballot):
                raise AmendmentError(
                    "A paper ballot for this home has been received and waits for the teller: "
                    "the first ballot received counts, so this home can't vote online now."
                )
            for a, label in picked.items():
                option = a.vote.options.get(label=label)
                gov.cast_ballot(
                    a.vote,
                    option_id=option.pk,
                    lot_id=lot_id,
                    actor=actor,
                    request=request,
                    tell=False,
                )
    except gov.GovernanceError as exc:
        raise AmendmentError(str(exc)) from exc
    record_event(
        "amendment.ballot_cast",
        actor=actor,
        request=request,
        target=ballot,
        metadata={"lot_id": lot_id, "questions": len(picked)},
    )
    gov.tell_co_owners(ballot, lot_id=lot_id, actor=actor, by_proxy=own[int(lot_id)])
    # The signed copy of the ballot as recorded, emailed and kept (owner
    # 2026-12-19); never stands in the way of the vote.
    from governance import amendment_copies

    amendment_copies.after_cast(ballot, lot_id=lot_id, actor=actor, request=request)
    return len(picked)


# --- Turnout, certification and results -------------------------------------------------------


def turnout(ballot: AmendmentBallot) -> dict:
    """Homes that have voted on at least one question, of the homes that
    can vote (counts only, never choices)."""
    vote_ids = [v.pk for v in votes(ballot)]
    first = next(iter(votes(ballot)), None)
    with system_access("amendment turnout"):
        voted = (
            Ballot.objects.unscoped("amendment turnout: homes")
            .filter(vote_id__in=vote_ids)
            .values("lot_id")
            .distinct()
            .count()
            if vote_ids
            else 0
        )
    from governance.services import homes_counted

    return {"voted": voted, "eligible": homes_counted(first) or None if first else None}


def certify(ballot: AmendmentBallot, *, actor, on_paper: bool = False, request=None) -> int:
    """The teller certifies every question's count once voting has closed
    (signed in as themselves; a board member records the signed
    certificate only for a teller with no login)."""
    from governance import statute_rules

    if ballot.status != AmendmentBallotStatus.OPEN:
        raise AmendmentError("This ballot has not opened.")
    deadline = closes_at(ballot)
    if deadline is None or deadline > timezone.now():
        raise AmendmentError("The teller certifies the count after voting closes.")
    from governance import amendment_paper

    done = 0
    try:
        with transaction.atomic():
            # The ballot's paper lock: no paper ballot is added or checked
            # while the count is certified (amendment_paper.BALLOT_LOCK).
            ballot = amendment_paper._hold_ballot(ballot.pk)
            waiting = amendment_paper.counts(ballot)["waiting"]
            if waiting:
                raise AmendmentError(
                    f"{waiting} paper ballot{'s' if waiting != 1 else ''} still wait"
                    f"{'' if waiting != 1 else 's'} for the teller's check: check every paper "
                    "ballot received before certifying."
                )
            for v in votes(ballot):
                if statute_rules.certificate(v) is not None:
                    continue
                with system_access("amendment count"):
                    count = (
                        Ballot.objects.unscoped("amendment count: ballots").filter(vote=v).count()
                    )
                statute_rules.certify_absentee(
                    v, absentee_ballots=count, actor=actor, on_paper=on_paper, request=request
                )
                done += 1
    except statute_rules.StatuteError as exc:
        raise AmendmentError(str(exc).replace("reviewer", "teller")) from exc
    if done:
        record_event(
            "amendment.ballot_certified",
            actor=actor,
            request=request,
            target=ballot,
            metadata={"questions": done, "on_paper": bool(on_paper)},
        )
    return done


def results(ballot: AmendmentBallot) -> list[dict]:
    """Per question: For and Against, the majority its document needs (and
    the receiving document's, for a move), and whether it passed. Exact
    integer comparisons, never rounded percentages."""
    from governance import services as gov
    from governance import vote_types

    out = []
    for a in amendments(ballot):
        v = a.vote
        if v is None:
            continue
        counted = gov.results(v)
        by_label = {r["option"].label: r["count"] for r in counted["rows"]}
        yes, no = by_label.get(FOR, 0), by_label.get(AGAINST, 0)
        total = counted["total"]
        eligible = gov.homes_counted(v)
        quorum_met = total * 100 >= (v.quorum_percent or 0) * eligible if eligible else False

        def need(percent, basis, eligible=eligible, total=total):
            if percent is None:
                return None
            base = eligible if basis == vote_types.ALL else total
            return vote_types.needed(int(percent), base)

        needed = None
        if v.pass_percent is not None:
            needed = v.votes_needed(eligible if v.threshold_basis == vote_types.ALL else total)
        also_needed = (
            need(a.also_pass_percent, a.also_basis) if a.also_pass_percent is not None else None
        )
        passed = bool(
            quorum_met
            and needed is not None
            and yes >= needed
            and yes > 0
            and (also_needed is None or yes >= also_needed)
        )
        out.append(
            {
                "amendment": a,
                "for": yes,
                "against": no,
                "total": total,
                "eligible": eligible,
                "not_voted": max(eligible - total, 0),
                "pass_percent": v.pass_percent,
                "basis": vote_types.BASES.get(v.threshold_basis, ""),
                "needed": needed,
                "also_needed": also_needed,
                "also_percent": a.also_pass_percent,
                "also_basis": vote_types.BASES.get(a.also_basis, ""),
                "quorum_met": quorum_met,
                "passed": passed,
            }
        )
    return out


def page_url(ballot: AmendmentBallot) -> str:
    return reverse("amendment_ballot", args=[ballot.pk])


def default_closes_at(ballot: AmendmentBallot) -> datetime.datetime | None:
    return ballot.closes_at or (ballot.meeting.starts_at if ballot.meeting_id else None)
