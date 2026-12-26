"""Personal, single-use, signed-in ballot links (decision D24).

When a formal vote or an election opens, each current owner with a portal
login is emailed a link of their own. The link:

* needs sign-in (a session already open is fine);
* opens only for the person it was issued to: forwarded to anyone else it
  shows nothing, even to another signed-in owner;
* works once, and not after voting closes.

Casting needs the signed-in session and nothing more (D168). Owners can
always vote from the portal menu too: the link is a convenience bound to one
person, never a credential on its own.
"""

from __future__ import annotations

import hashlib
import logging
import secrets

from django.conf import settings
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from community.models import Ownership
from core.scoping import system_access
from core.site_name import short_name
from core.text import ended
from governance.models import BallotLink, Election, ElectionState, Vote, VoteStatus

logger = logging.getLogger(__name__)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _link(token: str) -> str:
    return settings.PORTAL_BASE_URL + reverse("ballot_link", args=[token])


def _keep(target: Vote | Election, person_id: int, token: str, *, send=None) -> None:
    is_vote = isinstance(target, Vote)
    with transaction.atomic(), system_access("ballot link"):
        BallotLink.objects.create(
            person_id=person_id,
            vote=target if is_vote else None,
            election=None if is_vote else target,
            token_hash=_hash(token),
            send_id=send.pk if send is not None else None,
        )


def new_link(target: Vote | Election, person_id: int) -> str:
    """A fresh personal link for one person (only its hash is stored)."""
    token = secrets.token_urlsafe(32)
    _keep(target, person_id, token)
    return _link(token)


def _window_text(target) -> str:
    from governance import window

    opens_at, closes_at = window.window(target)
    if not closes_at:
        return ""
    if opens_at and opens_at > timezone.now():
        return f"Voting opens {window.when(opens_at)} and closes {window.when(closes_at)}.\n\n"
    return f"Vote by {window.when(closes_at)}: voting closes then by itself.\n\n"


def _voters() -> dict[int, tuple]:
    """person id -> (person, their homes): current owners with an active login
    and an email address."""
    found: dict[int, tuple] = {}
    with system_access("ballot links"):
        rows = Ownership.objects.active().select_related("person__user").order_by("person_id")
        for o in rows:
            user = o.person.user
            if user is None or not user.is_active or not (user.email or "").strip():
                continue
            found.setdefault(o.person_id, (o.person, set()))[1].add(o.lot_id)
    return found


def issue(target) -> int:
    """At opening: every current owner with an active login gets one email with
    a personal link to a vote, an election or an amendment ballot. Kept as a
    send record (D-SENDREC; in the caller's transaction when there is one)
    and tried until it is sent (``deliver``). Returns the number of owners."""
    from comms import after_commit
    from comms.models import AfterCommitSend
    from governance.paper_voting import _kind

    voters = _voters()
    if voters:
        lots = {lot for _person, homes in voters.values() for lot in homes}
        after_commit.record(AfterCommitSend.VOTE_LINKS, target=target, lot_ids=lots)
    record_event(
        "vote.links_queued",
        actor=None,
        target=target,
        metadata={"count": len(voters), "kind": _kind(target)},
    )
    return len(voters)


def _email(target, link: str) -> tuple[str, str]:
    from governance import amendments, vote_documents
    from governance.models_amendments import AmendmentBallot

    if isinstance(target, AmendmentBallot):
        return amendments.link_email(target, link)
    return (
        f"[{short_name()}] Voting is open: {target.title}"[:200],
        f"Voting is open: {ended(target.title)}\n\n"
        f"{_window_text(target)}"
        f"{vote_documents.email_lines(target)}"  # D120: titles and the page link
        "To vote, use this link, which is for you alone. You will sign in before "
        "you vote. "
        "The link works once and cannot be used by anyone else, so please do "
        f"not forward it.\n\n{link}\n\n"
        "You can also vote from the menu on our website at any time while voting "
        f"is open.\n\n-- \n{settings.SITE_NAME}",
    )


def _open(target) -> bool:
    from governance import window

    return window.is_open(target)


def _done_before_the_id(linked, send) -> set[int]:
    """Who a send begun before links kept their send (#597) had reached, so the update emails
    nobody twice: links made since it began, up to the vote's reminder."""
    column = "election" if isinstance(linked, Election) else "vote"
    ours = BallotLink.objects.filter(**{column: linked})
    since = ours.filter(send_id__isnull=True, created_at__gte=send.created_at)
    if linked.reminder_sent_at:
        since = since.filter(created_at__lt=linked.reminder_sent_at)
    return set(since.values_list("person_id", flat=True))


def deliver(send) -> None:
    """Send one opening's personal links (``comms.after_commit``). A person
    whose email the mail service took keeps their link, so another try writes
    only to the others. On the last try a home none of whose owners' emails
    went gets the voting letter instead (CodeRabbit sweep: an address on file
    is not a ballot delivered)."""
    from django.core.mail import send_mail

    from comms import after_commit
    from governance import amendments, paper_voting
    from governance.models_amendments import AmendmentBallot

    model = paper_voting._model_of(send)
    with system_access("ballot links: send"):
        target = model.objects.get(pk=send.target_id)
    linked = amendments.amendments(target)[0].vote if model is AmendmentBallot else target
    if not _open(target) or not _open(linked):
        return  # closed or canceled since: a link would open nothing
    with system_access("ballot links: already sent"):
        # Only this send's own: a reminder's link is no proof that an email went (#516).
        links = BallotLink.objects.filter(send_id=send.pk)
        done = set(links.values_list("person_id", flat=True)) | _done_before_the_id(linked, send)
    wanted = set(send.lot_ids or [])
    reached: set[int] = set()
    sent = held = missed = 0
    for person_id, (person, homes) in _voters().items():
        if not homes & wanted:
            continue
        if person_id not in done:
            how = _send_one(send_mail, target, linked, person, send)
            if not how:
                missed += 1
                continue
            sent, held = sent + (how == "sent"), held + (how == "held")
        reached |= homes
    if sent or held or missed:
        record_event(
            "vote.links_sent",
            actor=None,
            target=target,
            metadata={
                "count": sent,
                "held": held,
                "not_sent": missed,
                "kind": paper_voting._kind(target),
            },
        )
    left = wanted - reached
    if not missed and not left:
        return
    if missed and send.attempts.count() + 1 < after_commit.MAX_TRIES:
        raise RuntimeError("some voting links could not be sent")  # tried again
    paper_voting.letters_for_unsent_links(target, send, left)


def _send_one(send_mail, target, linked, person, send) -> str:
    """One person's link: "sent", "held" by the message hold, or "" when it did not go.
    It is kept only once the mail service took the email, so a kept link means a sent one:
    a worker that dies in between sends the person another email, never none."""
    from comms import mailhold

    token = secrets.token_urlsafe(32)
    email = person.user.email
    try:
        # Never into the weekly digest: the link is personal and single-use.
        subject, body = _email(target, _link(token))
        taken = bool(send_mail(subject, body, None, [email]))
        if not taken and not mailhold.held_on_purpose(email):
            return ""  # held on purpose: released later, with a link that works
        _keep(linked, person.pk, token, send=send)
    except Exception as exc:
        logger.warning("ballot_links.email_failed", extra={"exc_type": type(exc).__name__})
        return ""
    return "sent" if taken else "held"


def resolve(token: str, user):
    """The target page for a link this user may open, marking it used; None
    if the link is unknown, used, closed, or someone else's."""
    from core import policy

    if not token or len(token) > 100:
        return None
    person_id = policy.roles_for(user).person_id
    with transaction.atomic(), system_access("ballot link"):
        link = (
            BallotLink.objects.select_for_update(of=("self",))
            .select_related("vote", "election")
            .filter(token_hash=_hash(token))
            .first()
        )
        if link is None or link.used_at is not None or link.person_id != person_id:
            if link is not None and link.person_id != person_id:
                record_event(
                    "vote.link_refused",
                    actor=user,
                    metadata={"reason": "other_person"},
                )
            return None
        if link.vote_id and link.vote.status != VoteStatus.OPEN:
            return None
        if link.election_id and link.election.state != ElectionState.VOTING:
            return None
        BallotLink.objects.filter(pk=link.pk).update(used_at=timezone.now())
    if link.vote_id:
        from governance import amendments

        ballot = amendments.of_vote(link.vote)
        if ballot is not None:  # one link for the whole amendment ballot
            return amendments.page_url(ballot)
        return reverse("vote_detail", args=[link.vote_id])
    return reverse("election_detail", args=[link.election_id])
