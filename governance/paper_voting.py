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

from django.conf import settings
from django.urls import reverse

from audit.services import record_event
from community.models import Ownership
from core.scoping import system_access
from governance.models import Election, Vote


def _key(target) -> str:
    return "election_id" if isinstance(target, Election) else "vote_id"


def _homes() -> tuple[set[int], set[int], dict[int, set[str]]]:
    """(every home with a current owner, homes a ballot email reaches,
    home -> notice addresses of its owners without a login who chose email)."""
    from community.models import ContactProfile
    from community.services import email_on_file

    reached, homes, by_email = set(), set(), {}
    with system_access("homes without a ballot email"):
        owns = list(Ownership.objects.active().select_related("person__user"))
        consent = set(
            ContactProfile.objects.filter(
                person_id__in={o.person_id for o in owns}, electronic_notice_consent=True
            ).values_list("person_id", flat=True)
        )
    for o in owns:
        homes.add(o.lot_id)
        user = o.person.user if o.person.user_id else None
        if user is not None and user.is_active and (user.email or "").strip():
            reached.add(o.lot_id)
        elif o.person_id in consent and (address := email_on_file(o.person)):
            by_email.setdefault(o.lot_id, set()).add(address)
    return homes, reached, by_email


def unreached_lot_ids() -> list[int]:
    """Homes neither a ballot email nor a voting notice email reaches: no
    current owner has an active login with an email address, and none who
    chose email has an email on file (owner 2026-12-17, "Email only, no
    paper": an owner without a login who chose email gets the notice by
    email, ``notice_email_targets``, and no letter)."""
    homes, reached, by_email = _homes()
    return sorted(homes - reached - set(by_email))


def notice_email_targets() -> dict[int, list[str]]:
    """Home -> addresses for the voting notice email (D-NOLOGIN, owner
    2026-12-17): homes no ballot email reaches, where an owner without a
    login chose email and has an email on file."""
    _homes_all, reached, by_email = _homes()
    return {lot: sorted(a) for lot, a in by_email.items() if lot not in reached}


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
            "You chose email for notices, so this notice comes by email; your home has no "
            "portal login yet."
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


def prepare(target: Vote | Election, *, actor) -> int:
    """At opening: one Paper mail batch for the homes no ballot email
    reaches. Returns the number of homes (0: nothing prepared)."""
    from comms import papermail
    from comms.models import MailingKind

    if existing(target) is not None:
        return 0
    email_notices(target)
    lot_ids = unreached_lot_ids()
    if not lot_ids:
        return 0
    groups = _groups(lot_ids)
    if not groups:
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
            "kind": "election" if isinstance(target, Election) else "vote",
            "homes": mailing.homes_count,
        },
    )
    return mailing.homes_count


def email_notices(target: Vote | Election) -> int:
    """At opening (owner 2026-12-17, "Email only, no paper"): the voting
    notice by email to owners without a login who chose email, at their
    email on file; their home gets no letter. Sent after the transaction
    commits; audit counts only. Returns the number of addresses."""
    from django.core.mail import EmailMessage, get_connection
    from django.db import transaction

    from comms.papermail import fill
    from community.models import CommunityProfile
    from core.email import KIND_HEADER, NOTICE
    from core.site_name import short_name

    targets = notice_email_targets()
    addresses = sorted({a for found in targets.values() for a in found})
    if not addresses:
        return 0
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

    def send():
        connection = get_connection(fail_silently=True)
        for address in addresses:
            EmailMessage(
                subject,
                body,
                None,
                [address],
                connection=connection,
                headers={KIND_HEADER: NOTICE},
            ).send()

    transaction.on_commit(send)
    record_event(
        "vote.notice_emailed_without_login",
        actor=None,
        target=target,
        metadata={
            "kind": "election" if isinstance(target, Election) else "vote",
            "homes": len(targets),
            "recipients": len(addresses),
        },
    )
    return len(addresses)
