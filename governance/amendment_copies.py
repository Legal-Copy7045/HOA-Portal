"""Signed copies of online amendment ballots (owner 2026-12-19, "I'd like a
signed form sent to the owner and kept as a copy").

When a home casts its amendment ballot online, the portal fills in the
ballot form (the same questions and boxes as the paper ballot) with the
home's recorded answers, who voted and when, and:

* seals it with the association's digital seal (``documents.esign_seal``,
  D121) when a certificate is set up on Keys and connections, so a PDF
  reader shows that it has not changed since the portal made it. Without
  one the copy is still made and says plainly that it is not sealed;
* keeps it (``AmendmentBallotCopy``, append-only, the PDF an attachment
  checked and scanned like any upload), downloadable from the ballot page
  by the home's owners only;
* emails it to the owner who voted, at their sign-in address, after the
  ballot is committed (the pre-launch message hold applies as to all mail).

A home may answer some questions now and the rest later, so each online
submission has its own numbered copy showing every answer recorded so far.
Making the copy never stands in the way of the vote: if it fails, the vote
stands, the failure is logged and audited, and the ballot page offers the
owner a button to make it.

68 Pa.C.S. § 5310 asks that an electronic vote confirm the voter's identity
and leave a receipt available to the owner; the seal goes further.
"""

from __future__ import annotations

import hashlib
import logging

from django.conf import settings
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from core import pdf
from core.scoping import system_access
from governance.models import Ballot
from governance.models_amendment_copy import AmendmentBallotCopy
from governance.models_amendments import AmendmentBallot

logger = logging.getLogger(__name__)
COPY_LOCK = "amendment_copy_home"
LABEL = "Signed copy of the ballot"


class CopyError(ValueError):
    """The copy cannot be made; the message is safe to show."""


def _home_rows(ballot: AmendmentBallot, lot_id: int) -> dict[int, Ballot]:
    """The home's recorded ballot rows, by amendment id."""
    from governance import amendments

    rows = amendments.amendments(ballot)
    by_vote = {a.vote_id: a.pk for a in rows if a.vote_id}
    with system_access("amendment ballot copy: the home's answers"):
        found = list(
            Ballot.objects.filter(vote_id__in=list(by_vote), lot_id=lot_id).select_related(
                "option", "person"
            )
        )
    return {by_vote[b.vote_id]: b for b in found}


def _paper_ids(ballot: AmendmentBallot) -> set[int]:
    """Ballot rows the teller wrote from paper ballots (never on a copy's
    "voted online" lines)."""
    from governance.models_amendment_paper import AmendmentPaperCheck

    with system_access("amendment ballot copy: paper ballots"):
        lists = AmendmentPaperCheck.objects.filter(scan__ballot=ballot).values_list(
            "ballot_ids", flat=True
        )
        return {int(i) for ids in lists for i in (ids or [])}


def _rows_for(ballot: AmendmentBallot, lot_id: int, user) -> dict[int, Ballot]:
    """The home's answers this person may see on a copy: an owner, those cast
    in their own ownership (a buyer never sees how the seller voted, review
    R2-001); anyone else (a proxy holder), only their own."""
    from core.policy import roles_for
    from core.scoping import owned_at

    roles = roles_for(user)
    rows = _home_rows(ballot, lot_id)
    if int(lot_id) in roles.owned_lot_ids:
        return {k: b for k, b in rows.items() if owned_at(roles, int(lot_id), b.cast_at)}
    return {k: b for k, b in rows.items() if b.cast_by_id == user.pk}


def _online_ids(rows: dict[int, Ballot], paper: set[int]) -> set[int]:
    return {b.pk for b in rows.values()} - paper


def _covered_ids(ballot: AmendmentBallot, lot_id: int) -> set[int]:
    with system_access("amendment ballot copy: covered"):
        lists = AmendmentBallotCopy.objects.filter(ballot=ballot, lot_id=lot_id).values_list(
            "ballot_ids", flat=True
        )
        return {int(i) for ids in lists for i in (ids or [])}


def _earlier(ballot: AmendmentBallot, lot_id: int, rows, user) -> frozenset:
    """Amendments the home answered that this person's copy doesn't show:
    for an owner, answers from before their ownership; for anyone else (a
    proxy holder), the owners' answers (catch-up #295 BUG-002, review SIR-006)."""
    return frozenset(_home_rows(ballot, lot_id)) - frozenset(rows)


def _name_of(user) -> str:
    from community.models import Person

    with system_access("amendment ballot copy: who voted"):
        person = Person.objects.filter(user=user).first()
    return person.display_name if person else "An owner"


def paragraphs(
    ballot: AmendmentBallot,
    lot,
    *,
    number: int,
    voter: str,
    made_at,
    rows,
    paper,
    sealed: bool,
    earlier=frozenset(),
    owner: bool = True,
) -> list:
    """The ballot form filled in for one home. ``earlier``: amendments the
    home answered that this person may not see (a seller's answer on a
    buyer's copy): counted as answered, the choice never shown (catch-up
    #295 BUG-002)."""
    from governance import amendments, window

    answered = sum(1 for a in amendments.amendments(ballot) if a.pk in rows or a.pk in earlier)
    total = len(amendments.amendments(ballot))
    paras: list = [
        *pdf.letterhead(),
        ("title", "Ballot as recorded"),
        ("subject", pdf.plain(ballot.title)),
        ("big", f"{pdf.plain(lot.label)}, copy {number}"),
        (
            "para",
            f"Cast online by **{pdf.plain(voter)}**, signed in to the portal, on "
            f"**{window.when(made_at)}**. Absentee ballot for the "
            f"{pdf.plain(ballot.meeting.title)} ({window.when(ballot.meeting.starts_at)}); "
            f"voting closes {window.when(amendments.closes_at(ballot))}.",
        ),
        ("para", f"Answered so far: {answered} of {total} amendments."),
    ]
    for a in amendments.amendments(ballot):
        line = f"{a.position}. {pdf.plain(a.label)}" + (
            f", {pdf.plain(a.heading)}" if a.heading else ""
        )
        row = rows.get(a.pk)
        label = row.option.label if row is not None and row.option is not None else ""
        boxes = "      [ {} ] FOR            [ {} ] AGAINST".format(
            "X" if label == amendments.FOR else " ",
            "X" if label == amendments.AGAINST else " ",
        )
        if row is None and a.pk in earlier:
            how = (
                "Already answered for this home before your ownership. The choice isn't shown."
                if owner
                else "Already answered for this home by someone else. The choice isn't shown."
            )
        elif row is None:
            how = "Not answered yet. You can vote on it until voting closes."
        elif row.pk in paper:
            how = f"On a paper ballot checked by the teller, received {window.when(row.cast_at)}."
        else:
            who = row.person.display_name if row.person_id else voter
            how = f"Online by {pdf.plain(who)}, {window.when(row.cast_at)}."
        paras += [
            ("form", f"**{line}** ({a.get_kind_display()})"),
            ("mono", boxes),
            ("note", how),
            ("itemgap", ""),
        ]
    paras += [
        ("gap", ""),
        (
            "note",
            "Sealed with the association's digital seal. A PDF reader shows the seal and that "
            "this file has not changed since the portal made it."
            if sealed
            else "**Not sealed.** The association has not set up its digital seal, so this "
            "copy carries no digital signature. The portal keeps the record of your ballot "
            "either way, and you can download this copy again from the ballot page.",
        ),
        (
            "note",
            "Ballots can't be changed once cast. If this copy does not show what you chose, "
            "tell the association right away. Only the independent teller sees how homes "
            "voted until the count is certified; the board sees turnout only.",
        ),
    ]
    return paras


def _render(ballot, lot, **kwargs) -> bytes:
    return pdf.render(paragraphs(ballot, lot, **kwargs), title="Ballot as recorded")


def make(
    ballot: AmendmentBallot, *, lot_id: int, actor, request=None, send: bool = True
) -> AmendmentBallotCopy:
    """Make, seal, keep and (``send``) email the home's copy of its ballot as
    recorded now. ``actor`` voted online for the home just now, or owns it
    and asks for a copy that is missing."""
    from django.core.files.uploadedfile import SimpleUploadedFile

    from community.models import Lot
    from core.locks import lock
    from core.policy import roles_for
    from documents import esign_seal
    from documents.attachments import attach
    from documents.services import DocumentError

    with transaction.atomic():
        lock(COPY_LOCK, int(lot_id))
        paper = _paper_ids(ballot)
        rows = _rows_for(ballot, lot_id, actor)
        online = _online_ids(rows, paper)
        new = online - _covered_ids(ballot, lot_id)
        if not new:
            raise CopyError("There is no new online ballot for this home to copy.")
        mine = {b.cast_by_id for b in rows.values() if b.pk in new}
        if actor.pk not in mine and int(lot_id) not in roles_for(actor).owned_lot_ids:
            raise CopyError("Only the home's owners get a copy of its ballot.")
        with system_access("amendment ballot copy: the home"):
            lot = Lot.objects.get(pk=lot_id)
            number = (
                max(
                    AmendmentBallotCopy.objects.filter(ballot=ballot, lot_id=lot_id).values_list(
                        "number", flat=True
                    ),
                    default=0,
                )
                + 1
            )
        made_at = timezone.now()
        latest = max((b for b in rows.values() if b.pk in new), key=lambda b: b.cast_at)
        voter = _name_of(latest.cast_by)
        fill = {
            "number": number,
            "voter": voter,
            "made_at": latest.cast_at,
            "rows": rows,
            "paper": paper,
            "earlier": _earlier(ballot, lot_id, rows, actor),
            "owner": int(lot_id) in roles_for(actor).owned_lot_ids,
        }
        cert = esign_seal.configured()
        data, cert_sha = b"", ""
        if cert is not None:
            try:
                data, cert_sha = esign_seal.seal(
                    _render(ballot, lot, sealed=True, **fill),
                    reason=f"Amendment ballot copy {ballot.pk}-{lot.pk}-{number}",
                )
            except esign_seal.SealError:
                logger.warning("amendment ballot copy: the seal could not be applied")
                data, cert_sha = b"", ""
        if not data:
            data = _render(ballot, lot, sealed=False, **fill)
        copy = AmendmentBallotCopy.objects.create(
            ballot=ballot,
            lot=lot,
            number=number,
            # The copy belongs to whoever's view of the home made it (CodeRabbit
            # sweep): a recovery by an earlier owner never hands a later
            # co-owner the earlier answers. Normally that is the latest voter.
            cast_by=actor,
            made_at=made_at,
            ballot_ids=sorted(b.pk for b in rows.values() if b.pk in online),
            sealed=bool(cert_sha),
            seal_certificate_sha256=cert_sha,
            sha256=hashlib.sha256(data).hexdigest(),
        )
        try:
            attach(
                copy,
                SimpleUploadedFile(filename(copy), data, "application/pdf"),
                actor=actor,
                label=LABEL,
                allowed={"pdf"},
                request=request,
            )
        except DocumentError as exc:
            raise CopyError("The copy could not be stored.") from exc
    record_event(
        "amendment.copy_made",
        actor=actor,
        request=request,
        target=ballot,
        metadata={"lot_id": lot.pk, "number": number, "sealed": copy.sealed},
    )
    if send:
        _email(copy, data, to=actor)
    return copy


def filename(copy: AmendmentBallotCopy) -> str:
    return f"ballot-{copy.ballot_id}-copy-{copy.number}.pdf"


def _email(copy: AmendmentBallotCopy, data: bytes, *, to) -> None:
    """The copy to the owner who voted, at their sign-in address, once the
    transaction commits."""
    from django.core.mail import EmailMessage

    from core.email import KIND_HEADER, NOTICE
    from core.site_name import short_name

    address = (getattr(to, "email", "") or "").strip()
    if not address or not getattr(to, "is_active", False):
        return
    ballot = copy.ballot
    link = settings.PORTAL_BASE_URL + reverse("amendment_ballot", args=[ballot.pk])
    subject = f"[{short_name()}] Your ballot as recorded: {ballot.title}"[:200]
    body = (
        f"Attached is a copy of your home's ballot on {ballot.title}, as the portal recorded "
        "it. "
        + (
            "It carries the association's digital seal, so your PDF reader can show that it "
            "has not changed."
            if copy.sealed
            else "The association has not set up its digital seal yet, so this copy is not sealed."
        )
        + "\n\nKeep it for your records. You can download it again from the ballot page:\n"
        f"{link}\n\n"
        "Ballots can't be changed once cast. If the copy does not show what you chose, tell "
        f"the association right away.\n\n-- \n{settings.SITE_NAME}"
    )
    name = filename(copy)

    def go():
        try:
            message = EmailMessage(subject, body, None, [address], headers={KIND_HEADER: NOTICE})
            message.attach(name, data, "application/pdf")
            message.send(fail_silently=False)
        except Exception:  # the copy stays downloadable; the send is logged by the backend
            logger.warning("amendment ballot copy email failed")

    transaction.on_commit(go)


def after_cast(ballot: AmendmentBallot, *, lot_id: int, actor, request=None) -> None:
    """Called once an online ballot is recorded: the copy, never an error."""
    try:
        make(ballot, lot_id=lot_id, actor=actor, request=request)
    except Exception:  # the vote stands; the page offers the owner a button
        logger.warning("amendment ballot copy could not be made", exc_info=True)
        record_event(
            "amendment.copy_failed",
            actor=actor,
            request=request,
            target=ballot,
            metadata={"lot_id": int(lot_id)},
        )


# --- The ballot page ----------------------------------------------------------------------


def may_open(copy: AmendmentBallotCopy, user) -> bool:
    """On top of scoping (release 0.142 review BUG-001, EXP-003): a copy prints
    the home's answers from its maker's ownership, so another person opens it
    only as an owner on the deed (never a contact) who owned the home when
    every answer of the home made by then was cast: a co-owner who joined later
    never sees how a departed co-owner voted. The owner who voted keeps theirs."""
    from core.policy import roles_for
    from core.scoping import owned_at

    if copy.cast_by_id == user.pk:
        return True
    roles = roles_for(user)
    lot_id = int(copy.lot_id)
    if lot_id not in roles.owned_lot_ids or not owned_at(roles, lot_id, copy.made_at):
        return False
    rows = _home_rows(copy.ballot, lot_id).values()
    return all(owned_at(roles, lot_id, b.cast_at) for b in rows if b.cast_at <= copy.made_at)


def visible(ballot: AmendmentBallot, user):
    """Copies of this ballot the person may open (their homes, their own time)."""
    found = (
        AmendmentBallotCopy.objects.for_user(user)
        .filter(ballot=ballot)
        .select_related("lot", "ballot")
        .order_by("lot__number", "number")
    )
    return [c for c in found if may_open(c, user)]


def missing_lots(ballot: AmendmentBallot, user) -> list:
    """Homes this person owns whose online answers have no copy yet."""
    from community.models import Lot
    from core.policy import roles_for

    owned = roles_for(user).owned_lot_ids
    if not owned:
        return []
    out = []
    paper = _paper_ids(ballot)
    for lot_id in sorted(owned):
        if _online_ids(_rows_for(ballot, lot_id, user), paper) - _covered_ids(ballot, lot_id):
            out.append(lot_id)
    if not out:
        return []
    with system_access("amendment ballot copy: homes"):
        return list(Lot.objects.filter(pk__in=out).order_by("number"))


def file_of(copy: AmendmentBallotCopy):
    from documents.attachments import attachments_for

    return attachments_for(copy).filter(label=LABEL).order_by("pk").first()
