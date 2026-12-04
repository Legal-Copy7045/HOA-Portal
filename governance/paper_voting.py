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


def unreached_lot_ids() -> list[int]:
    """Homes where no current owner has an active login with an email
    address: exactly the homes ``ballot_links.issue`` sends nothing to."""
    reached, homes = set(), set()
    with system_access("homes without a ballot email"):
        for lot_id, user_id, active, email in Ownership.objects.active().values_list(
            "lot_id", "person__user_id", "person__user__is_active", "person__user__email"
        ):
            homes.add(lot_id)
            if user_id and active and (email or "").strip():
                reached.add(lot_id)
    return sorted(homes - reached)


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


def letter_text(target) -> tuple[str, str]:
    """Subject and body (Paper mail fills {association} and {contact})."""
    from governance import vote_documents, window

    is_election = isinstance(target, Election)
    opens_at, closes_at = window.window(target)
    what = "board election" if is_election else "vote of the owners"
    lines = [
        f"Voting is open in a {what} of the {{association}}: {target.title}.",
        f"Voting opens {window.when(opens_at)} and closes {window.when(closes_at)}."
        if opens_at and closes_at
        else "",
        "Each home has one ballot, cast on the owners' portal. Your home has no portal "
        "login with an email address yet, so this letter comes by mail.",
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
