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

Amendment ballots (2026-12-18) are the exception: their letter carries a
booklet and the home's coded paper ballot (``governance.amendment_paper``).
For every other vote the portal has no paper ballots: the letter says how to vote online (the
activation code from their welcome letter, or a new invitation) and whom to
contact for help voting, and lists the documents' titles. One batch per
opening (the vote or election id is kept with the batch). Audit counts only;
nothing here is logged, and no address leaves the batch.
"""

from __future__ import annotations

import logging

from django.conf import settings
from django.db import transaction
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


def _enclosure(target) -> dict | None:
    """An amendment ballot's letters carry the booklet and each home's coded
    paper ballot (``governance.amendment_paper``); other votes' letters
    carry nothing."""
    if isinstance(target, AmendmentBallot):
        from governance import amendment_paper

        return amendment_paper.enclosure_spec(target)
    return None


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


def titles(mailings) -> dict[int, str]:
    """Mailing id -> the name of the vote its letters are about, so several
    voting mailings waiting at once can be told apart (issue 695)."""
    found: dict[tuple, str] = {}
    models = {"election_id": Election, "vote_id": Vote, "amendment_ballot_id": AmendmentBallot}
    wanted = {
        m.pk: (key, m.shared_values[key])
        for m in mailings
        for key in models
        if m.kind == "voting" and (m.shared_values or {}).get(key)
    }
    for key, model in models.items():
        ids = {pk for k, pk in wanted.values() if k == key}
        if ids:
            with system_access("voting mailing titles"):
                rows = model.objects.filter(pk__in=ids).values_list("pk", "title")
            found.update({(key, pk): title for pk, title in rows})
    return {m: found[target] for m, target in wanted.items() if target in found}


EMAIL_FAILED = (
    "We could not deliver the email with your voting link, so this letter comes by mail. Please "
    "check the email address on your profile."
)


def letter_text(target, *, by_email: bool = False, has_login: bool = False) -> tuple[str, str]:
    """Subject and body (Paper mail fills {association} and {contact};
    ``email_notices`` fills them for the email)."""
    from governance import vote_documents, window

    if isinstance(target, AmendmentBallot):
        return amendment_letter_text(target, by_email=by_email, has_login=has_login)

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
            else EMAIL_FAILED
            if has_login
            else "Your home has no portal login with an email address yet, so this letter "
            "comes by mail."
        ),
        f"To vote, sign in at {settings.PORTAL_BASE_URL}/ and open Votes and surveys. If you "
        "can't sign in, or you need help to vote, please contact {contact} before voting closes."
        if has_login
        else "To vote, activate your portal account with the activation code in "
        f"your invitation letter at {settings.PORTAL_BASE_URL}/ and open Votes and surveys. If you "
        "have no code or it no longer works, or you need help to vote, please contact {contact} "
        "before voting closes.",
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
            "Documents for this "
            + ("election" if is_election else "vote")
            + (
                " (on the portal):\n"
                if has_login
                else " (on the portal once your account is active):\n"
            )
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
        enclosure=_enclosure(target),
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
    from comms.models import AfterCommitSend

    if AfterCommitSend.objects.filter(
        kind=AfterCommitSend.VOTE_NOTICE,
        target_type=target._meta.label_lower,
        target_id=target.pk,
    ).exists():
        return True
    # Openings before D-SENDREC kept only the audit event.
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
    email on file; their home gets no letter. Kept as a send record in the
    caller's transaction and sent once it commits (D-SENDREC: tried again
    until done, ``comms.after_commit``), never silently: a home none of whose
    addresses took the email goes into a Paper mail batch of its own
    (BUG-002), so no home is left without the notice. Audit counts only.
    Returns the number of addresses."""
    from comms import after_commit
    from comms.models import AfterCommitSend

    if targets is None or reached is None:
        _all, reached, found = _homes()
        targets = found if targets is None else targets
    targets = {lot: list(found) for lot, found in targets.items() if found}
    if not targets:
        return 0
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
    after_commit.record(AfterCommitSend.VOTE_NOTICE, target=target, lot_ids=list(targets))
    return recipients


def _model_of(send):
    """The kind of opening a send record names: a vote, an election or an
    amendment ballot."""
    for model in (Election, AmendmentBallot):
        if send.target_type == model._meta.label_lower:
            return model
    return Vote


def deliver_notice(send) -> None:
    """Send one opening's voting notice (``comms.after_commit``, D-SENDREC):
    to the homes the record names, at their owners' addresses as they are
    now (``_homes``: owners without a login who chose email, no bounced
    address); a home none of whose addresses took it, or every home when
    the mail service itself fails, gets a letter: a send of its own
    (``deliver_letters``), so a failure there never repeats the emails. A
    home a ballot email reaches by now needs neither."""
    model = _model_of(send)
    with system_access("voting notice: send"):
        target = model.objects.get(pk=send.target_id)
    _all, reached, found = _homes()
    targets = {lot: found[lot] for lot in send.lot_ids if found.get(lot)}
    # A home whose owners no longer have an address the notice may use (a
    # bounce, a new choice) and no ballot email gets the letter instead.
    failed = [lot for lot in send.lot_ids if lot not in targets and lot not in reached]
    if targets:
        subject, body = _email_text(target)
        try:
            failed += _send_each(targets, subject, body, _attachment_for((model, send.target_id)))
        except Exception:  # the mail backend itself failed: every home gets a letter
            logger.warning("voting notice emails could not be sent")
            failed += list(targets)
    # A home a co-owner's ballot email reaches never needs a letter.
    failed = sorted({lot for lot in failed if lot not in reached})
    if not failed:
        return
    # The letters are a send of their own (Aikido PR 233): when making them
    # fails, only they are tried again, never the emails already sent.
    _hand_on(send, target, failed)


def _hand_on(send, target, lot_ids, *, sent_too: bool = False) -> None:
    """Record a letters send for the homes no other one has. The check and the record
    take turns per opening, so two workers never both post a home's letter
    (catch-up #524). ``sent_too``: homes with a letter already are left out as well."""
    from comms import after_commit
    from comms.models import AfterCommitSend
    from core.locks import lock

    with transaction.atomic():
        lock("governance.vote_letters", f"{send.target_type}:{send.target_id}")
        left = set(lot_ids) - (lots_sent_letters(target) if sent_too else set())
        left = _not_handed_on(send, left)
        if left:
            after_commit.record(AfterCommitSend.VOTE_LETTERS, target=target, lot_ids=left)


def _not_handed_on(send, lot_ids) -> list[int]:
    """The homes no letters send has yet. A retried notice (its done attempt
    never saved: this runs outside a transaction, catch-up #296) never posts a
    second letter to a home an earlier try already handed to a letters send
    (release 0.145 review SIR-504)."""
    from comms.models import AfterCommitSend

    handed = {
        int(x)
        for ids in AfterCommitSend.objects.filter(
            kind=AfterCommitSend.VOTE_LETTERS,
            target_type=send.target_type,
            target_id=send.target_id,
            created_at__gte=send.created_at,
        ).values_list("lot_ids", flat=True)
        for x in (ids or [])
    }
    return sorted(set(lot_ids) - handed)


def letters_for_unsent_links(target, send, lot_ids) -> None:
    """Homes whose owners' voting-link emails could not be sent
    (``ballot_links.deliver``) get the letter, unless the opening's paper batch
    has them. Also a home where an owner without a login was sent the notice by
    email: that email may have failed too, and left the home to this one."""
    _hand_on(send, target, lot_ids, sent_too=True)


def deliver_letters(send) -> None:
    """The voting notice letters for the homes its email did not reach
    (``comms.after_commit``): a Paper mail batch of their own. Raises when
    they cannot be made, so they are tried again; the last failure is
    audited (``comms.after_commit_send_failed``)."""
    model = _model_of(send)
    reached = _homes()[1]
    # A home with a login is told its link's email failed, not to activate.
    for has_login in (False, True):
        lots = [lot for lot in send.lot_ids if (lot in reached) is has_login]
        if lots:
            _paper_after_failed_email((model, send.target_id), lots, has_login=has_login)


def lots_letters_trying(target) -> set[int]:
    """Homes whose opening-notice letters (``AfterCommitSend.VOTE_LETTERS``) are still
    being tried: no Paper mail batch yet, and the letters may still be given up."""
    from comms import after_commit
    from comms.models import AfterCommitSend

    lots: set[int] = set()
    for lot_ids in (
        after_commit.still_trying()
        .filter(
            kind=AfterCommitSend.VOTE_LETTERS,
            target_type=target._meta.label_lower,
            target_id=target.pk,
        )
        .values_list("lot_ids", flat=True)
    ):
        lots |= {int(x) for x in lot_ids}
    return lots


def lots_sent_letters(target, *, trying: bool = True) -> set[int]:
    """Homes this opening's notice went to (or is still going to) on paper:
    the opening's Paper mail batches not discarded, and letters still being
    tried. Letters given up on (every try failed) and discarded batches don't
    count, so those homes still get a later extension email (Aikido PR 233).
    Letters made are counted by their batch. ``trying=False``: the batches only."""
    from comms.models import Mailing, MailingEvent, MailingEventKind, MailingKind

    with system_access("voting notice: homes sent letters"):
        mailings = Mailing.objects.filter(kind=MailingKind.VOTING).filter(
            **{f"shared_values__{_key(target)}": target.pk}
        )
        discarded = set(
            MailingEvent.objects.filter(
                mailing__in=mailings, kind=MailingEventKind.DISCARDED
            ).values_list("mailing_id", flat=True)
        )
        lots = {
            int(g["lot"])
            for mailing in mailings
            if mailing.pk not in discarded
            for g in (mailing.groups or [])
            if str(g.get("lot", "")).isdigit()
        }
    return lots | lots_letters_trying(target) if trying else lots


def lots_notice_pending(target) -> set[int]:
    """Homes whose opening notice email (``AfterCommitSend.VOTE_NOTICE``) is still being
    tried: an extension before it is delivered must not email them first (release 0.140.0
    review BUG-005, catch-up #283); the notice, sent later, carries the new deadline."""
    from comms import after_commit
    from comms.models import AfterCommitSend

    lots: set[int] = set()
    for lot_ids in (
        after_commit.still_trying()
        .filter(
            kind=AfterCommitSend.VOTE_NOTICE,
            target_type=target._meta.label_lower,
            target_id=target.pk,
        )
        .values_list("lot_ids", flat=True)
    ):
        lots |= {int(x) for x in lot_ids}
    return lots


def _attachment_for(target_ref):
    """For an amendment ballot: each home's booklet and coded paper ballot as
    a PDF (the owner chose email, so it is not mailed)."""
    model, pk = target_ref
    if model is not AmendmentBallot:
        return None
    from community.models import Lot
    from governance import amendment_paper

    def attachment(lot_id: int):
        with system_access("voting notice: the paper ballot attached"):
            ballot = AmendmentBallot.objects.get(pk=pk)
            lot = Lot.objects.get(pk=lot_id)
        return ("amendment-ballot.pdf", amendment_paper.home_pdf(ballot, lot))

    return attachment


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


def _send_each(
    targets: dict[int, list[str]], subject: str, body: str, attachment_for=None
) -> list[int]:
    """Send to every address; the homes none of whose addresses took it.
    ``attachment_for(lot_id)``: (filename, PDF bytes) to attach for that
    home, or None (an amendment ballot's booklet and coded paper ballot)."""
    from django.core.mail import EmailMessage, get_connection

    from core.email import KIND_HEADER, NOTICE

    connection = get_connection(fail_silently=False)  # a failure here: the caller sends letters
    failed = []
    for lot_id, addresses in targets.items():
        delivered = False
        try:
            attached = attachment_for(lot_id) if attachment_for else None
        except Exception:  # no ballot to attach: that home gets the letter instead
            logger.warning("voting notice attachment failed for one home")
            failed.append(lot_id)
            continue
        for address in addresses:
            try:
                message = EmailMessage(
                    subject,
                    body,
                    None,
                    [address],
                    connection=connection,
                    headers={KIND_HEADER: NOTICE},
                )
                if attached:
                    message.attach(attached[0], attached[1], "application/pdf")
                sent = message.send()
            except Exception:  # any send failure means paper for that home
                logger.warning("voting notice email failed for one home")
                sent = 0
            delivered = delivered or bool(sent)
        if not delivered:
            failed.append(lot_id)
    return failed


def _paper_after_failed_email(target_ref, lot_ids: list[int], *, has_login: bool = False) -> int:
    """The homes whose voting notice email failed get the letter after all:
    a Paper mail batch of their own for this opening, which My items asks
    the board to send like any voting batch. Audit counts only."""

    from comms import papermail
    from comms.models import MailingKind
    from core.policy import SYSTEM

    model, pk = target_ref
    with system_access("voting notice: letters after a failed email"):
        target = model.objects.get(pk=pk)
    groups = _groups(sorted(lot_ids))
    if not groups:
        return 0
    subject, body = letter_text(target, has_login=has_login)
    with transaction.atomic():
        mailing = papermail.create_mailing(
            actor=SYSTEM,
            defaults={"kind": MailingKind.VOTING, "values": {_key(target): target.pk}},
            subject=subject,
            body=body,
            everyone=True,
            groups=groups,
            enclosure=_enclosure(target),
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


def amendment_letter_text(
    ballot, *, by_email: bool = False, has_login: bool = False
) -> tuple[str, str]:
    """The cover letter of an amendment ballot (owner 2026-12-18: "a letter
    that accompanies the ballot which states the purpose of the
    amendments"): the purpose in the board's words, each amendment with its
    document, section and kind, the meeting, the deadline, and how to vote."""
    from governance import amendments, window

    rows = amendments.amendments(ballot)
    meeting = ballot.meeting
    listing = "\n".join(
        f"{a.position}. {a.label}" + (f" ({a.heading})" if a.heading else "") + f": {a.kind_title}"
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
            "login yet. Your home's booklet and paper ballot are attached as a PDF."
            if by_email
            else EMAIL_FAILED
            + " A booklet of the amendments and your home's paper ballot are enclosed."
            if has_login
            else "Your home has no portal login with an email address yet, so this letter "
            "comes by mail, with a booklet of the amendments and your home's paper ballot."
        ),
        "The booklet starts with the amendments at a glance, then gives each one a page: its "
        "document and section, the change marked, why the board proposes it, what it means "
        "for you, and today's text beside the text as it would read. "
        + (
            "Red, crossed-out words are taken out and green, underlined words are added."
            if by_email
            else "Words in [square brackets] are taken out and bold, underlined words are added."
        ),
        "To vote on paper, mark For or Against each amendment, sign the ballot, and send it "
        "back: scan the QR code on the ballot and send a photo of it, or email a scan of it, or "
        "mail it, as the ballot says. The first ballot received for your home counts; a later "
        "one is kept but not counted. Only the independent teller checks and counts paper "
        "ballots; for the most privacy, send the photo through the QR code.",
        f"To vote online instead, sign in at {settings.PORTAL_BASE_URL}/ and open Votes and "
        "surveys. If you can't sign in, or you need help to vote, please contact {contact} "
        "before voting closes."
        if has_login
        else "To vote online instead, activate your portal account with the activation code "
        f"in your invitation letter at {settings.PORTAL_BASE_URL}/ and open Votes and surveys. If "
        "you have no code or it no longer works, or you need help to vote, please contact "
        "{contact} before voting closes.",
        f"{settings.PORTAL_BASE_URL}{reverse('amendment_ballot', args=[ballot.pk])}",
    ]
    subject = f"Proposed amendments: {ballot.title}"
    return subject[:200], "\n\n".join(line for line in lines if line)
