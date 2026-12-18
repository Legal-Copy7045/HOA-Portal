"""Paper voting notices (0.60.0, owner's request).

When a formal vote or an election opens, every owner with an active portal
login and an email address is emailed a personal ballot link
(``governance.ballot_links.issue``). A home where no current owner has one
hears nothing that way, so a Paper mail batch (``comms.papermail``, kind
"voting") is prepared at the same moment: one letter per home, to its owners
at the home's mailing address, in the house style Paper mail prints (the
letterhead, the address in the envelope window). The board prints it or
sends it through the chosen print-and-mail service from Paper mail, and My
items asks for it until it is marked mailed or not sent.

The portal has no paper ballots: the letter says how to vote online (the
invitation code from their welcome letter, or a new invitation) and whom to
contact for help voting, and lists the documents' titles. One batch per
opening (the vote or election id is kept with the batch). Audit counts only;
nothing here is logged, and no address leaves the batch.
"""

from __future__ import annotations

import logging

from django.conf import settings
from django.urls import reverse

from audit.services import record_event
from community.models import Ownership
from core.scoping import system_access
from governance.models import Election, Vote
from governance.models_amendments import AmendmentBallot

logger = logging.getLogger(__name__)


def _key(target) -> str:
    if isinstance(target, AmendmentBallot):
        return "amendment_ballot_id"
    return "election_id" if isinstance(target, Election) else "vote_id"


def _kind(target) -> str:
    if isinstance(target, AmendmentBallot):
        return "amendment_ballot"
    return "election" if isinstance(target, Election) else "vote"


def _homes() -> tuple[set[int], set[int], dict[int, list[str]]]:
    """(every home with a current owner, homes a ballot email reaches,
    home -> notice addresses of its owners without a login who chose email).
    The addresses are ``arc.approval_notice.email_targets``: the email on
    file of an owner who agreed to notices by email, plus their notice
    copies, never an address with a hard bounce or complaint since it was
    last cleared (Aikido PR 217: a bounced home must get the letter)."""
    from arc.approval_notice import email_targets

    reached, homes, candidates = set(), set(), {}
    with system_access("homes without a ballot email"):
        owns = list(Ownership.objects.active().select_related("person__user"))
    for o in owns:
        homes.add(o.lot_id)
        user = o.person.user if o.person.user_id else None
        if user is not None and user.is_active and (user.email or "").strip():
            reached.add(o.lot_id)
        elif user is None:
            # Aikido PR 224: an owner without a login who chose email gets the
            # notice even when a co-owner's login gets the ballot link.
            candidates.setdefault(o.lot_id, set()).add(o.person_id)
    targets = email_targets([pid for pids in candidates.values() for pid in pids])
    by_email: dict[int, list[str]] = {}
    for lot_id, pids in candidates.items():
        found = sorted({a.strip().lower() for pid in pids for a in targets.get(pid, [])})
        if found:
            by_email[lot_id] = found
    return homes, reached, by_email


def unreached_lot_ids() -> list[int]:
    """Homes neither a ballot email nor a voting notice email reaches: no
    current owner has an active login with an email address, and none who
    chose email has a deliverable email on file (owner 2026-12-17, "Email
    only, no paper": an owner without a login who chose email gets the
    notice by email, ``notice_email_targets``, and no letter)."""
    homes, reached, by_email = _homes()
    return sorted(homes - reached - set(by_email))


def notice_email_targets() -> dict[int, list[str]]:
    """Home -> addresses for the voting notice email (D-NOLOGIN, owner
    2026-12-17): homes no ballot email reaches, where an owner without a
    login chose email and has a deliverable email on file."""
    return _homes()[2]


def _groups(lot_ids: list[int]) -> list[dict]:
    """One letter per home, to all its owners on the deed (at the first
    owner's mailing address, as Paper mail addresses a letter)."""
    from community.services import paper_mail_groups

    by_lot: dict[int, dict] = {}
    for lot_id in lot_ids:
        for g in paper_mail_groups(everyone=True, lot_id=lot_id):
            entry = by_lot.setdefault(lot_id, {**g, "people": [], "names": []})
            entry["people"] += [p for p in g["people"] if p not in entry["people"]]
            entry["names"] += [n for n in g["names"] if n not in entry["names"]]
    return list(by_lot.values())


def existing(target):
    """The batch already prepared for this opening, if any."""
    from comms.models import Mailing, MailingKind

    with system_access("voting notice batch"):
        return (
            Mailing.objects.filter(kind=MailingKind.VOTING)
            .filter(**{f"shared_values__{_key(target)}": target.pk})
            .first()
        )


def letter_text(target, *, by_email: bool = False) -> tuple[str, str]:
    """Subject and body (Paper mail fills {association} and {contact};
    ``email_notices`` fills them for the email)."""
    from governance import vote_documents, window

    if isinstance(target, AmendmentBallot):
        return amendment_letter_text(target, by_email=by_email)

    is_election = isinstance(target, Election)
    opens_at, closes_at = window.window(target)
    what = "board election" if is_election else "vote of the owners"
    lines = [
        f"Voting is open in a {what} of the {{association}}: {target.title}.",
        f"Voting opens {window.when(opens_at)} and closes {window.when(closes_at)}."
        if opens_at and closes_at
        else "",
        "Each home has one ballot, cast on the owners' portal. "
        + (
            "You chose email for notices, so this notice comes by email; you have no portal "
            "login yet."
            if by_email
            else "Your home has no portal login with an email address yet, so this letter "
            "comes by mail."
        ),
        "To vote, sign up for the portal with the invitation code mailed with your "
        f"welcome letter at {settings.PORTAL_BASE_URL}/ and open Votes and surveys. If you have no "
        "code or it no longer works, or you need help to vote, please contact {contact} before "
        "voting closes.",
    ]
    if is_election and target.meeting_id and target.meeting:
        lines.append(
            "You may also give a proxy for the meeting the election is held at, "
            f"{target.meeting.title}: contact {{contact}} for help."
        )
    record = vote_documents.frozen(target)
    titles = [item.title for item in record.items.all()] if record else []
    if titles:
        page = "election_detail" if is_election else "vote_detail"
        lines.append(
            "Documents for this " + ("election" if is_election else "vote") + " (on the "
            "portal once you have signed up):\n"
            + "\n".join(f"- {t}" for t in titles)
            + f"\n{settings.PORTAL_BASE_URL}{reverse(page, args=[target.pk])}"
        )
    subject = f"Voting is open: {target.title}"
    return subject[:200], "\n\n".join(line for line in lines if line)


def prepare(target: Vote | Election | AmendmentBallot, *, actor) -> int:
    """At opening: the voting notice by email to owners without a login who
    chose email (``email_notices``), and one Paper mail batch for the homes
    neither a ballot email nor that notice reaches. Once per opening: a
    second call sends and prepares nothing. A home whose notice email fails
    gets its letter after all (``_paper_after_failed_email``). Returns the
    number of homes in the batch (0: nothing prepared)."""
    from django.db import transaction

    from core.locks import lock

    with transaction.atomic():
        # Aikido PR 224: one preparation per opening, even when two workers
        # open it at once (the second waits, then finds the first's records).
        lock(type(target), target.pk)
        return _prepare(target, actor=actor)


def _prepare(target: Vote | Election | AmendmentBallot, *, actor) -> int:
    from comms import papermail
    from comms.models import MailingKind

    if existing(target) is not None or _emailed_already(target):
        return 0
    homes, reached, by_email = _homes()
    lot_ids = sorted(homes - reached - set(by_email))
    groups = _groups(lot_ids) if lot_ids else []
    # The letters' batch first, then the emails (release review BUG-002: a
    # failure in the emails never costs the other homes their letters).
    if not groups:
        email_notices(target, targets=by_email, reached=reached)
        return 0
    subject, body = letter_text(target)
    mailing = papermail.create_mailing(
        actor=actor,
        defaults={"kind": MailingKind.VOTING, "values": {_key(target): target.pk}},
        subject=subject,
        body=body,
        everyone=True,
        groups=groups,
    )
    record_event(
        "vote.paper_notices_prepared",
        actor=actor,
        target=target,
        metadata={
            "kind": _kind(target),
            "homes": mailing.homes_count,
        },
    )
    email_notices(target, targets=by_email, reached=reached)
    return mailing.homes_count


EMAILED = "vote.notice_emailed_without_login"


def _emailed_already(target) -> bool:
    """Whether this opening's voting notice email was already sent (its
    audit event is the record), so it is never sent twice."""
    from audit.models import AuditEvent

    return AuditEvent.objects.filter(
        action=EMAILED, target_type=target._meta.label_lower, target_id=str(target.pk)
    ).exists()


def email_notices(
    target: Vote | Election | AmendmentBallot,
    *,
    targets: dict[int, list[str]] | None = None,
    reached: set[int] | None = None,
) -> int:
    """At opening (owner 2026-12-17, "Email only, no paper"): the voting
    notice by email to owners without a login who chose email, at their
    email on file; their home gets no letter. Sent after the transaction
    commits, never silently: a home none of whose addresses took the email
    goes into a Paper mail batch of its own (BUG-002), so no home is left
    without the notice. Audit counts only. Returns the number of
    addresses."""
    from django.db import transaction

    if targets is None or reached is None:
        _all, reached, found = _homes()
        targets = found if targets is None else targets
    targets = {lot: list(found) for lot, found in targets.items() if found}
    if not targets:
        return 0
    subject, body = _email_text(target)
    recipients = len({a for found in targets.values() for a in found})
    record_event(
        EMAILED,
        actor=None,
        target=target,
        metadata={
            "kind": _kind(target),
            "homes": len(targets),
            "recipients": recipients,
        },
    )
    target_ref = (type(target), target.pk)

    def send():
        try:
            failed = _send_each(targets, subject, body)
        except Exception:  # the mail backend itself failed: every home gets a letter
            logger.warning("voting notice emails could not be sent")
            failed = list(targets)
        # A home a co-owner's ballot email reaches never needs a letter.
        failed = [lot for lot in failed if lot not in reached]
        if not failed:
            return
        try:
            _paper_after_failed_email(target_ref, failed)
        except Exception:  # never a 500 after the vote opened; recorded as a failure
            logger.exception("voting notice letters after a failed email could not be prepared")
            record_event(
                "vote.notice_email_failed",
                actor=None,
                target=target_ref[0](pk=target_ref[1]),
                outcome="failure",
                metadata={"kind": _kind(target_ref[0]()), "homes": len(failed)},
            )

    transaction.on_commit(send)
    return recipients


def _email_text(target) -> tuple[str, str]:
    from comms.papermail import fill
    from community.models import CommunityProfile
    from core.site_name import short_name

    profile = CommunityProfile.get()
    values = {
        "association": profile.legal_name,
        "contact": profile.letter_contact or "the association's management office",
    }
    subject, body = letter_text(target, by_email=True)
    subject = f"[{short_name()}] {fill(subject, values)}"
    body = (
        fill(body, values)
        + "\n\nYou are getting this email because you chose email for notices, statements "
        "and letters. To get them by mail again, contact the association."
        + f"\n\n-- \n{settings.SITE_NAME}"
    )
    return subject, body


def _send_each(targets: dict[int, list[str]], subject: str, body: str) -> list[int]:
    """Send to every address; the homes none of whose addresses took it."""
    from django.core.mail import EmailMessage, get_connection

    from core.email import KIND_HEADER, NOTICE

    connection = get_connection(fail_silently=False)  # a failure here: the caller sends letters
    failed = []
    for lot_id, addresses in targets.items():
        delivered = False
        for address in addresses:
            try:
                sent = EmailMessage(
                    subject,
                    body,
                    None,
                    [address],
                    connection=connection,
                    headers={KIND_HEADER: NOTICE},
                ).send()
            except Exception:  # any send failure means paper for that home
                logger.warning("voting notice email failed for one home")
                sent = 0
            delivered = delivered or bool(sent)
        if not delivered:
            failed.append(lot_id)
    return failed


def _paper_after_failed_email(target_ref, lot_ids: list[int]) -> int:
    """The homes whose voting notice email failed get the letter after all:
    a Paper mail batch of their own for this opening, which My items asks
    the board to send like any voting batch. Audit counts only."""
    from django.db import transaction

    from comms import papermail
    from comms.models import MailingKind
    from core.policy import SYSTEM

    model, pk = target_ref
    with system_access("voting notice: letters after a failed email"):
        target = model.objects.get(pk=pk)
    groups = _groups(sorted(lot_ids))
    if not groups:
        return 0
    subject, body = letter_text(target)
    with transaction.atomic():
        mailing = papermail.create_mailing(
            actor=SYSTEM,
            defaults={"kind": MailingKind.VOTING, "values": {_key(target): target.pk}},
            subject=subject,
            body=body,
            everyone=True,
            groups=groups,
        )
        record_event(
            "vote.notice_email_failed",
            actor=None,
            target=target,
            metadata={
                "kind": _kind(target),
                "homes": mailing.homes_count,
            },
        )
    return mailing.homes_count


def amendment_letter_text(ballot, *, by_email: bool = False) -> tuple[str, str]:
    """The cover letter of an amendment ballot (owner 2026-12-18: "a letter
    that accompanies the ballot which states the purpose of the
    amendments"): the purpose in the board's words, each amendment with its
    document, section and kind, the meeting, the deadline, and how to vote."""
    from governance import amendments, window

    rows = amendments.amendments(ballot)
    meeting = ballot.meeting
    listing = "\n".join(
        f"{a.position}. {a.label}"
        + (f" ({a.heading})" if a.heading else "")
        + f": {a.get_kind_display()}"
        for a in rows
    )
    lines = [
        f"The board of the {{association}} proposes amendments to our governing documents: "
        f"{ballot.title}.",
        "What the amendments are for:\n" + ballot.purpose,
        f"There {'are' if len(rows) != 1 else 'is'} {len(rows)} proposed "
        f"amendment{'s' if len(rows) != 1 else ''}. Each is its own question, and each home "
        f"votes For or Against each one separately:\n{listing}",
        f"The amendments are voted at {meeting.title} on {window.when(meeting.starts_at)}"
        + (f", {meeting.location}" if meeting.location else "")
        + f". Ballots before the meeting are absentee ballots and must be in by "
        f"{window.when(ballot.closes_at)}. An independent teller, an owner who is not on the "
        "board, receives and counts them.",
        "Each home has one ballot. "
        + (
            "You chose email for notices, so this notice comes by email; you have no portal "
            "login yet."
            if by_email
            else "Your home has no portal login with an email address yet, so this letter "
            "comes by mail."
        ),
        "To vote online, sign up for the portal with the invitation code mailed with your "
        f"welcome letter at {settings.PORTAL_BASE_URL}/ and open Votes and surveys, where each "
        "amendment shows today's text, the proposed text, the reason and the impact. If you "
        "have no code or it no longer works, or you need help to vote, please contact "
        "{contact} before voting closes.",
        f"{settings.PORTAL_BASE_URL}{reverse('amendment_ballot', args=[ballot.pk])}",
    ]
    subject = f"Proposed amendments: {ballot.title}"
    return subject[:200], "\n\n".join(line for line in lines if line)
