"""Voting windows, automatic closing, reminders and live turnout (D61).

Every formal vote and every election has an opening and a closing time when
it opens (``check_window``); the closing time is at least the rule
``vote.min_open_days`` after the opening. A periodic task
(``governance.tasks.close_due_votes``) closes whatever has passed its
deadline through the normal close services as SYSTEM, which writes any
pooled secret choices first (D56) and so makes the results final. The board
may close early only when the rule ``vote.allow_early_close`` is on, with a
reason; it may extend a deadline once, before it passes, with a reason, and
never shorten it (a database trigger backs this up).

Turnout while voting is open: counts only. "N of M homes have voted" for
formal votes and elections, per eligible person for old informal polls and
surveys; the quorum needed and whether it is reached so far; for formal votes
and elections the list of homes that have voted (addresses, never choices:
participation is not secret, choices may be). Nobody sees running per-option
tallies while voting is open, for any kind; results appear once it closes.
The board and the manager see turnout (``vote.turnout``); owners see it only
when ``vote.show_turnout_to_owners`` is on.
"""

from __future__ import annotations

import csv
import datetime
import logging

from django.conf import settings
from django.db import transaction
from django.http import HttpResponse
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from community.rules import rule
from core import pdf, policy
from core.lists import safe_cell
from core.policy import SYSTEM, can, require
from core.scoping import system_access
from core.site_name import short_name
from core.text import single_line
from governance.models import (
    Ballot,
    Election,
    ElectionParticipation,
    ElectionState,
    Survey,
    SurveyParticipation,
    SurveyStatus,
    Vote,
    VoteKind,
    VoteStatus,
)

logger = logging.getLogger(__name__)

REMINDER_HOURS = 48
DEFAULT_MIN_DAYS = 7
REASON_MAX = 300


class WindowError(ValueError):
    pass


def min_open_days() -> int:
    value = rule("vote.min_open_days")
    return DEFAULT_MIN_DAYS if value is None else max(0, int(value))


def early_close_allowed() -> bool:
    return bool(rule("vote.allow_early_close"))


def owners_see_turnout() -> bool:
    return bool(rule("vote.show_turnout_to_owners"))


def when(value) -> str:
    """A deadline as people read it: "Dec 3, 2026 5:00 PM" (site time)."""
    if value is None:
        return ""
    local = timezone.localtime(value)
    return f"{local:%b} {local.day}, {local.year} {local:%-I:%M %p}"


# --- The window -----------------------------------------------------------------------


def check_window(opens_at, closes_at, *, now=None):
    """The effective opening time for a window that is about to open, or a
    WindowError saying what is wrong. Opening "now" is fine: an opening time
    already past becomes the moment voting opens, and the minimum period is
    counted from then."""
    now = now or timezone.now()
    if opens_at is None or closes_at is None:
        raise WindowError("Set when voting opens and when it closes.")
    if closes_at <= opens_at:
        raise WindowError("Voting must close after it opens.")
    start = max(opens_at, now)
    days = min_open_days()
    # Whole days by the clock: a week later at the same time is seven days,
    # also across a clock change.
    opened, closing = (timezone.localtime(t).replace(tzinfo=None) for t in (start, closes_at))
    if closing - datetime.timedelta(days=days) < opened:
        raise WindowError(
            f"Voting must stay open at least {days} day{'s' if days != 1 else ''} "
            f"(rule: shortest voting period). Choose a later closing time."
        )
    return start


def window(target) -> tuple:
    """(opens_at, closes_at) of a vote, an election or a survey (a survey's
    dates run from the start of its first day to the end of its last)."""
    if isinstance(target, Vote):
        return target.opens_at, target.closes_at
    if isinstance(target, Election):
        return target.voting_opens_at, target.voting_closes_at
    if isinstance(target, Survey):
        tz = timezone.get_current_timezone()
        start = datetime.datetime.combine(target.opens_on, datetime.time.min, tzinfo=tz)
        end = datetime.datetime.combine(
            target.closes_on + datetime.timedelta(days=1), datetime.time.min, tzinfo=tz
        )
        return start, end
    raise TypeError(type(target))


def is_open(target) -> bool:
    if isinstance(target, Vote):
        return target.status == VoteStatus.OPEN
    if isinstance(target, Election):
        return target.state == ElectionState.VOTING
    return target.status == SurveyStatus.OPEN


def casting_open(target, now=None) -> bool:
    """Open, and inside its window (an old vote with no window: open)."""
    if not is_open(target):
        return False
    now = now or timezone.now()
    opens_at, closes_at = window(target)
    if opens_at and now < opens_at:
        return False
    return not (closes_at and now >= closes_at)


def past_deadline(target, now=None) -> bool:
    closes_at = window(target)[1]
    return bool(closes_at and (now or timezone.now()) >= closes_at)


def clean_reason(reason) -> str:
    return single_line(reason or "")[:REASON_MAX]


def require_early_close(target, reason, *, now=None) -> str:
    """Before the deadline, a formal vote or an election closes only if the
    rule allows it, and with a reason. Returns how it is closing: "board"
    (after the deadline, or a vote without one) or "early"."""
    if isinstance(target, Vote) and target.kind != VoteKind.FORMAL:
        return "board"  # old informal polls: not binding
    if window(target)[1] is None or past_deadline(target, now):
        return "board"
    if not early_close_allowed():
        raise WindowError(
            "Voting stays open until its closing time "
            f"({when(window(target)[1])}). The board can extend the deadline once, "
            "but not close early, unless Community settings allow it."
        )
    if not clean_reason(reason):
        raise WindowError("Say why voting is closing before its deadline.")
    return "early"


# --- Extending ------------------------------------------------------------------------


def extend(target, *, closes_at, reason: str, actor, request=None):
    """Move the deadline later, once, before it passes, with a reason; the
    people who can vote are emailed at once (never held for a digest). Never
    shorter."""
    require(actor, "vote.manage")
    basis = {}
    if isinstance(target, Election):
        from governance import elections

        basis = elections.refuse_candidate(
            actor, target, action="extend", request=request, error=WindowError
        )
    reason = clean_reason(reason)
    if not reason:
        raise WindowError("Say why the deadline is being extended.")
    model = type(target)
    with transaction.atomic():
        locked = model.objects.select_for_update().get(pk=target.pk)
        if not is_open(locked):
            raise WindowError("Only open voting can be extended.")
        old = window(locked)[1]
        if old is None:
            raise WindowError("This vote has no closing time to extend.")
        if locked.extended_at is not None:
            raise WindowError("The deadline has already been extended once.")
        now = timezone.now()
        if now >= old:
            raise WindowError("The deadline has passed: voting is closing.")
        if closes_at is None or closes_at <= old:
            raise WindowError(
                f"Choose a time after the current deadline ({when(old)}). "
                "A deadline is never shortened."
            )
        if model is Vote:
            from governance import statute_rules

            try:  # § 5306(a)(6)(ii): absentee ballots are in by the meeting's start
                if statute_rules.held_at_meeting(locked):
                    statute_rules.check_amendment_vote(locked, closes_at, opening=False)
                statute_rules.check_rejection_window(locked, closes_at)
            except statute_rules.StatuteError as exc:
                raise WindowError(str(exc)) from exc
        field = "closes_at" if model is Vote else "voting_closes_at"
        model.objects.filter(pk=locked.pk).update(
            **{field: closes_at, "extended_at": now, "extension_reason": reason}
        )
        if model in (Vote, Election):
            # The email to owners without a login is kept with the extension and tried until
            # it goes (D-SENDREC, catch-up #283: it was a send at commit that a dead worker or
            # a failing mail service lost).
            from comms import after_commit
            from comms.models import AfterCommitSend

            after_commit.record(AfterCommitSend.VOTE_EXTENSION, target=locked, earlier_at=old)
    hours = int((closes_at - old).total_seconds() // 3600)
    record_event(
        "vote.deadline_extended",
        actor=actor,
        request=request,
        target=target,
        metadata={"kind": _kind(target), "hours_added": hours, **basis},
    )
    target.refresh_from_db()
    _notify_extension(target, old=old, reason=reason)
    return target


def _kind(target) -> str:
    if isinstance(target, Vote):
        return "vote"
    if isinstance(target, Election):
        return "election"
    return "survey"


def _detail_url(target) -> str:
    name = {"vote": "vote_detail", "election": "election_detail", "survey": "survey_detail"}
    return settings.PORTAL_BASE_URL + reverse(name[_kind(target)], args=[target.pk])


def _voter_emails() -> dict[int, str]:
    """Person id -> email of current owners with an active login."""
    from community.models import Ownership

    with system_access("voters to notify"):
        rows = Ownership.objects.active().select_related("person__user")
        out = {}
        for o in rows:
            user = o.person.user
            if user is not None and user.is_active and user.email:
                out[o.person_id] = user.email
    return out


def _notify_extension(target, *, old, reason) -> None:
    """Deadline-bound: sent at once to everyone, never held for a weekly
    digest. The email carries only the signed-in page's link."""
    from comms.notify import send_now

    link = _detail_url(target)
    new = window(target)[1]
    send_now(
        set(_voter_emails().values()),
        subject=f"[{short_name()}] Voting extended: {target.title}"[:200],
        body=(
            f"Voting on {target.title} now closes {when(new)} (it was {when(old)}).\n\n"
            f"Why: {reason}\n\n"
            "Ballots already cast stay as they are. If your home has not voted yet, you can "
            f"vote until the new deadline. Sign in to vote:\n{link}\n\n-- \n{settings.SITE_NAME}"
        ),
    )


def deliver_extension(send) -> None:
    """D-NOLOGIN (owner 2026-12-17, "Email only, no paper"): the owners
    without a login who chose email got the voting notice by email
    (``paper_voting.notice_email_targets``), so they hear of the extension
    the same way, with how to activate an account instead of a sign-in link. Homes that
    got the notice on paper are not written to again; homes whose opening
    notice is still being sent hear once it is done or given up (#311). Audit
    counts only. Sent by ``comms.after_commit`` (catch-up #283): an exception
    means "try again later"."""
    from django.core.mail import send_mail

    from core.email import NOTICE, mail_kind
    from governance import paper_voting

    model = paper_voting._model_of(send)
    with system_access("voting extension: send"):
        target = model.objects.get(pk=send.target_id)
    new = window(target)[1]
    if not is_open(target) or new is None:
        return  # voting has closed since: the extension is history
    old = send.earlier_at
    reason = target.extension_reason
    login_emails = {e.strip().lower() for e in _voter_emails().values()}
    # Aikido PR 233: a home whose opening notice went on paper (its email
    # failed) is not emailed now either; release 0.140.0 BUG-005: nor a home
    # whose opening notice email is still being tried.
    # Homes whose letters are still being tried wait like an unsent notice (catch-up #325):
    # skipped for good only once their Paper mail batch is made; if the letters are given
    # up, the home gets this email after all.
    # Read before the batches: letters finished between the two reads are then in both,
    # never in neither (stand-in SIR-506).
    trying = paper_voting.lots_notice_pending(target) | paper_voting.lots_letters_trying(target)
    skip = paper_voting.lots_sent_letters(target, trying=False)
    only = set(send.lot_ids or [])  # a later send for the homes an earlier one missed
    homes = {
        lot_id: sorted({a for a in found if a not in login_emails})
        for lot_id, found in paper_voting.notice_email_targets().items()
        if lot_id not in skip and (not only or lot_id in only)
    }
    homes = {lot_id: found for lot_id, found in homes.items() if found}
    # A home whose opening notice is still being tried waits for it, never skipped
    # (catch-up #311): that notice may already be on its way with the old deadline, or
    # be given up. The main send holds those homes back in a send of their own; that
    # send is tried again later while any of its homes' notice is still being tried.
    pending = trying & set(homes)
    if pending and only:
        from comms.after_commit import NotYet

        # A wait, not a failed try (catch-up #325): the send has only MAX_TRIES tries.
        raise NotYet("the voting extension waits for the opening notice")
    if not only:
        # A retried main send never emails, nor holds again, a home it already
        # handed to a send of its own (stand-in review SIR-007).
        handed = _handed_on(send, target)
        homes = {lot_id: found for lot_id, found in homes.items() if lot_id not in handed}
        pending -= handed
    if pending:
        from comms import after_commit
        from comms.models import AfterCommitSend

        after_commit.record(
            AfterCommitSend.VOTE_EXTENSION,
            target=target,
            lot_ids=sorted(pending),
            earlier_at=old,
            try_now=False,  # it waits for the notice: the sweep tries it (review SIR-502)
        )
        homes = {lot_id: found for lot_id, found in homes.items() if lot_id not in pending}
    if not homes:
        return
    contact = pdf.letter_contact()
    subject, body = _extension_text(target, old=old, new=new, reason=reason, contact=contact)
    # Each address on its own (review SIR-002): one the mail service refuses never stops the
    # others. A home none of whose addresses took it is tried again in a send of its own, so
    # the homes reached are never emailed twice; when no home was reached, this send is tried
    # again (the mail service itself is failing).
    # One email per address, even for an owner of two homes; its result counts for every
    # home it serves (catch-up #325). A send accepted for no one is not delivered, unless
    # the pre-launch hold kept it on purpose (then the home counts as told, not as sent).
    from comms import mailhold

    sent, missed, results = 0, [], {}
    with mail_kind(NOTICE):
        for lot_id, addresses in sorted(homes.items()):
            for address in addresses:
                if address in results:
                    continue
                # Asked before the send: a hold switched on after it says nothing
                # about why this copy did not go (#482). Nor does one
                # lifted meanwhile: that home is still to be told. One switched on
                # between the two is known by the copy it kept (#583).
                held = mailhold.held_on_purpose(address)
                before = mailhold.last_held()
                try:
                    accepted = send_mail(subject, body, None, [address], fail_silently=False)
                except Exception as exc:
                    logger.warning(
                        "vote.extension_email_failed", extra={"exc_type": type(exc).__name__}
                    )
                    results[address] = False
                    continue
                if accepted:
                    sent += 1
                    results[address] = True
                else:
                    results[address] = (
                        held or mailhold.held_since(before)
                    ) and mailhold.held_on_purpose(address)
            if not any(results.get(a) for a in addresses):
                missed.append(lot_id)
    if len(missed) == len(homes):
        raise RuntimeError("the voting extension email reached no home")
    if missed:
        from comms import after_commit
        from comms.models import AfterCommitSend

        after_commit.record(
            AfterCommitSend.VOTE_EXTENSION,
            target=target,
            lot_ids=missed,
            earlier_at=old,
            try_now=False,  # the sweep tries again later, never the same second (SIR-502)
        )
    record_event(
        "vote.extension_emailed_without_login",
        actor=None,
        target=target,
        metadata={"kind": _kind(target), "recipients": sent},
    )


def _handed_on(send, target) -> set[int]:
    """Homes an extension send already gave to sends of their own (held for
    their notice, or missed): those made for the same target since it was."""
    from comms.models import AfterCommitSend

    rows = AfterCommitSend.objects.filter(
        kind=AfterCommitSend.VOTE_EXTENSION,
        target_type=target._meta.label_lower,
        target_id=target.pk,
        earlier_at=send.earlier_at,
        created_at__gte=send.created_at,
    ).exclude(pk=send.pk)
    return {int(x) for ids in rows.values_list("lot_ids", flat=True) for x in (ids or [])}


def _extension_text(target, *, old, new, reason, contact) -> tuple[str, str]:
    was = f" (it was {when(old)})" if old else ""
    subject = f"[{short_name()}] Voting extended: {target.title}"[:200]
    body = (
        f"Voting on {target.title} now closes {when(new)}{was}.\n\n"
        f"Why: {reason}\n\n"
        "Ballots already cast stay as they are. If your home has not voted yet, you can "
        "vote until the new deadline on the owners' portal. To vote, activate your account with "
        f"the activation code in your invitation letter at {settings.PORTAL_BASE_URL}/. "
        + "If you have no code or it no longer works, or you need help to vote, please "
        f"contact {contact} before voting closes."
        "\n\nYou are getting this email because you chose email for notices, "
        "statements and letters. To get them by mail again, contact the association."
        f"\n\n-- \n{settings.SITE_NAME}"
    )
    return subject, body


# --- Automatic closing and reminders (periodic task) ----------------------------------


def close_due(now=None) -> int:
    """Close every vote, election and survey whose deadline has passed,
    through the normal close services as SYSTEM."""
    from governance import elections, services, surveys

    now = now or timezone.now()
    closed = 0
    for vote in Vote.objects.filter(status=VoteStatus.OPEN, closes_at__lte=now):
        try:
            services.close_vote(vote, actor=SYSTEM, at_deadline=True)
            closed += 1
        except services.GovernanceError:
            continue  # closed meanwhile
    for election in Election.objects.filter(state=ElectionState.VOTING, voting_closes_at__lte=now):
        try:
            elections.close_voting(election, actor=SYSTEM, at_deadline=True)
            closed += 1
        except elections.ElectionError:
            continue
    today = timezone.localdate(now)
    for survey in Survey.objects.filter(status=SurveyStatus.OPEN, closes_on__lt=today):
        try:
            surveys.close_survey(survey, actor=SYSTEM, at_deadline=True)
            closed += 1
        except surveys.SurveyError:
            continue
    return closed


def _amendment_done_lots(vote) -> set[int] | None:
    """For an amendment ballot's question: the homes with nothing left to do,
    those that answered every question and those whose paper ballot waits for
    the teller (they can't vote online; 0.141 release review BUG-003). None
    for any other vote."""
    from django.db.models import Count

    from governance import amendment_paper, amendments

    ballot = amendments.of_vote(vote)
    if ballot is None:
        return None
    vote_ids = [v.pk for v in amendments.votes(ballot)]
    done = set(
        Ballot.objects.unscoped("amendment reminder: homes that answered every question")
        .filter(vote_id__in=vote_ids)
        .values("lot_id")
        .annotate(n=Count("vote_id", distinct=True))
        .filter(n=len(vote_ids))
        .values_list("lot_id", flat=True)
    )
    return done | set(amendment_paper.waiting_lot_ids(ballot))


def _voted_lots(target) -> set[int]:
    """The homes that have voted (on every question of an amendment ballot)."""
    if isinstance(target, Vote) and (amended := _amendment_done_lots(target)) is not None:
        return amended
    if isinstance(target, Vote):
        return set(
            Ballot.objects.unscoped("not voted people: ballots")
            .filter(vote=target)
            .values_list("lot_id", flat=True)
        )
    with system_access("voted homes"):
        return set(
            ElectionParticipation.objects.unscoped("not voted people: election turnout")
            .filter(election=target)
            .values_list("lot_id", flat=True)
        )


def reminder_needed(args, user=None) -> bool:
    """Whether this person's home can still vote and has not (``core.reminders``):
    ("vote" or "election", id, person id)."""
    from community.models import Ownership

    kind, pk, person_id = args
    target = (Election if kind == "election" else Vote).objects.filter(pk=pk).first()
    if target is None or not casting_open(target):
        return False
    voted = _voted_lots(target)
    with system_access("vote reminder still needed"):
        return (
            Ownership.objects.active().filter(person_id=person_id).exclude(lot_id__in=voted)
        ).exists()


def _not_voted_people(target) -> dict[int, str]:
    """Person id -> email of current owners (with a login) of homes that
    have not voted yet."""
    from community.models import Ownership

    voted = _voted_lots(target)
    emails = _voter_emails()
    with system_access("homes not voted"):
        people = set(
            Ownership.objects.active().exclude(lot_id__in=voted).values_list("person_id", flat=True)
        )
    return {pid: emails[pid] for pid in sorted(people) if pid in emails}


def send_reminders(now=None) -> int:
    """Once per vote or election, about 48 hours before it closes: remind
    the owners of homes that have not voted, each with a personal link
    (D24), sent at once whatever their digest choice."""
    now = now or timezone.now()
    soon = now + datetime.timedelta(hours=REMINDER_HOURS)
    sent = 0
    targets = list(
        Vote.objects.filter(
            status=VoteStatus.OPEN,
            kind=VoteKind.FORMAL,
            reminder_sent_at__isnull=True,
            closes_at__gt=now,
            closes_at__lte=soon,
        )
        # An amendment ballot is reminded once, through its first question
        # (its link opens the whole ballot).
        .exclude(amendment__position__gt=1)
    ) + list(
        Election.objects.filter(
            state=ElectionState.VOTING,
            reminder_sent_at__isnull=True,
            voting_closes_at__gt=now,
            voting_closes_at__lte=soon,
        )
    )
    for target in targets:
        if not casting_open(target, now):
            continue
        model = type(target)
        with transaction.atomic():
            claimed = model.objects.filter(pk=target.pk, reminder_sent_at__isnull=True).update(
                # Its own moment: ``ballot_links`` tells a reminder's older links by it.
                reminder_sent_at=max(now, timezone.now())
            )
            if not claimed:
                continue  # another worker took it
            count = _remind(target)
        record_event(
            "vote.reminders_sent",
            actor=None,
            target=target,
            metadata={"kind": _kind(target), "count": count},
        )
        sent += count
    return sent


def _remind(target) -> int:
    """Deadline-bound: sent at once whatever the person's digest choice, so
    the personal single-use link (D24) only ever travels in this email and
    is created only for an email that is sent; nothing goes to a digest."""
    from comms.notify import send_now
    from core import reminders
    from governance import ballot_links

    people = _not_voted_people(target)
    if not people:
        return 0
    deadline = when(window(target)[1])
    title = target.title
    not_yet = "your home has not voted yet"
    if isinstance(target, Vote):
        from governance import amendments

        ballot = amendments.of_vote(target)
        if ballot is not None:
            title = ballot.title
            not_yet = "your home has not voted on every amendment yet"
    sent = 0
    for person_id, email in people.items():
        # Voted, or the vote closed, while the others' emails went.
        needed = reminders.ref("vote", _kind(target), target.pk, person_id)
        if not reminders.still(needed):
            continue
        link = ballot_links.new_link(target, person_id)
        send_now(
            {email},
            subject=f"[{short_name()}] Vote by {deadline}: {title}"[:200],
            body=(
                f"Voting on {title} closes {deadline}, and {not_yet}."
                "\n\nTo vote, use this link, which is for you alone. You will sign in "
                "before you vote. The link works once, so "
                f"please do not forward it.\n\n{link}\n\n"
                f"You can also vote from the menu on our website until the deadline.\n\n-- \n"
                f"{settings.SITE_NAME}"
            ),
            about=("vote_reminder", target.pk),
            reminder=needed,
        )
        sent += 1
    return sent


# --- Turnout --------------------------------------------------------------------------


def can_view_turnout(user) -> bool:
    return can(user, "vote.turnout")


def _quorum(eligible: int, voted: int, percent) -> dict:
    if percent is None or not eligible:
        return {"quorum_percent": percent, "quorum_needed": None, "quorum_met": None}
    needed = -(-eligible * int(percent) // 100)  # ceiling
    return {
        "quorum_percent": int(percent),
        "quorum_needed": needed,
        # Exact integer comparison, as in the results (review D4).
        "quorum_met": voted * 100 >= int(percent) * eligible,
    }


def turnout(target) -> dict:
    """Counts only, never choices: who may vote, how many have, and the
    quorum so far. ``unit`` is "homes" or "people"."""
    from governance import mixing

    pending = 0
    not_counted = None
    if isinstance(target, Vote):
        voted = Ballot.objects.unscoped("turnout: ballots").filter(vote=target).count()
        if target.kind == VoteKind.FORMAL:
            unit = "homes"
            from governance.services import homes_counted

            eligible = homes_counted(target) or _lot_count()
            not_counted = target.homes_not_counted
            if not_counted and target.eligible_lots:
                not_counted -= eligible - target.eligible_lots
            quorum = target.quorum_percent
        else:
            unit = "people"
            eligible = _owner_people_count()
            quorum = None
        if target.secret:
            pending = mixing.pending_count(mixing.VOTE, target.pk)
    elif isinstance(target, Election):
        with system_access("election turnout"):
            voted = (
                ElectionParticipation.objects.unscoped("turnout: election turnout")
                .filter(election=target)
                .count()
            )
        unit = "homes"
        from governance.elections import homes_counted as homes_in_election

        eligible = homes_in_election(target) or _lot_count()
        not_counted = target.homes_not_counted
        if not_counted and target.eligible_lots:
            not_counted -= eligible - target.eligible_lots
        # Fixed when voting opened; an election opened before that was kept reads the rule.
        quorum = target.quorum_percent or rule("vote.quorum_percent")
        pending = mixing.pending_count(mixing.ELECTION, target.pk)
    else:
        from governance import surveys

        with system_access("survey turnout"):
            voted = SurveyParticipation.objects.filter(survey=target).count()
        unit = "people"
        eligible = len(surveys.audience_people(target))
        quorum = None
        if target.anonymous:
            pending = mixing.pending_count(mixing.SURVEY, target.pk)
    percent = round(100 * voted / eligible) if eligible else 0
    out = {
        "voted": voted,
        "eligible": eligible,
        "percent": min(percent, 100),
        "unit": unit,
        "pending": pending,
        "open": is_open(target),
        # D175: homes with no owner when it opened (a count; None before).
        "not_counted": not_counted,
    }
    out.update(_quorum(eligible, voted, quorum))
    return out


def turnout_line(t: dict) -> str:
    noun = "homes have" if t["unit"] == "homes" else "people have"
    if t["unit"] == "people" and t["eligible"] == 1:
        noun = "person has"
    elif t["unit"] == "homes" and t["eligible"] == 1:
        noun = "home has"
    verb = "voted" if t["unit"] == "homes" else "responded"
    return f"{t['voted']} of {t['eligible']} {noun} {verb} ({t['percent']}%)"


def _lot_count() -> int:
    """The homes counted when no snapshot was fixed (D175: with an owner)."""
    from community import owned_homes

    return owned_homes.counted_homes()


def _owner_people_count() -> int:
    from community.models import Ownership

    with system_access("eligible owners"):
        return Ownership.objects.active().values("person_id").distinct().count()


def who_has_voted(target) -> list[dict]:
    """Homes that have voted, in address order: the address (and "by proxy"),
    never a choice. Formal votes and elections only."""
    from community.models import Lot

    if isinstance(target, Vote):
        if target.kind != VoteKind.FORMAL:
            return []
        cast = dict(
            Ballot.objects.unscoped("who has voted: ballots")
            .filter(vote=target, lot__isnull=False)
            .values_list("lot_id", "by_proxy")
        )
        lot_ids = set(cast)
        proxy = {lot_id for lot_id, by_proxy in cast.items() if by_proxy}
    elif isinstance(target, Election):
        with system_access("election participation"):
            rows = list(
                ElectionParticipation.objects.unscoped("who has voted: election turnout")
                .filter(election=target)
                .values_list("lot_id", "by_proxy")
            )
        lot_ids = {lot_id for lot_id, _ in rows}
        proxy = {lot_id for lot_id, by_proxy in rows if by_proxy}
    else:
        return []
    with system_access("homes that voted"):
        lots = sorted(Lot.objects.filter(pk__in=lot_ids), key=lambda lot: lot.sort_key)
    return [{"lot": lot, "by_proxy": lot.pk in proxy} for lot in lots]


def export_who_has_voted(target, *, actor, request=None) -> HttpResponse:
    """The homes that have voted as CSV (address first, D40), audited."""
    require(actor, "vote.turnout")
    rows = who_has_voted(target)
    record_event(
        "vote.turnout_exported",
        actor=actor,
        request=request,
        target=target,
        metadata={"kind": _kind(target), "rows": len(rows)},
    )
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    stamp = timezone.localdate().isoformat()
    response["Content-Disposition"] = (
        f'attachment; filename="who-has-voted-{_kind(target)}-{target.pk}-{stamp}.csv"'
    )
    writer = csv.writer(response)
    header = ["Address", "Voted"]
    if isinstance(target, Election):
        header.append("By proxy")
    writer.writerow(header)
    for row in rows:
        line = [safe_cell(row["lot"].label), "Yes"]
        if isinstance(target, Election):
            line.append("Yes" if row["by_proxy"] else "No")
        writer.writerow(line)
    return response


def page_context(target, user) -> dict:
    """What a vote, election or survey page shows about the window and the
    turnout to this person."""
    staff = can_view_turnout(user)
    opens_at, closes_at = window(target)
    open_now = is_open(target)
    show_turnout = open_now and (staff or (owners_see_turnout() and _is_voter(user)))
    t = turnout(target) if (show_turnout or (staff and not open_now)) else None
    from governance import vote_documents

    return {
        **vote_documents.for_page(target, user),
        "window_opens": opens_at,
        "window_closes": closes_at,
        "window_not_started": bool(open_now and opens_at and timezone.now() < opens_at),
        "turnout": t,
        "turnout_line": turnout_line(t) if t else "",
        "turnout_staff": staff,
        "who_voted": who_has_voted(target) if staff and t else [],
        "can_extend": bool(
            open_now
            and can(user, "vote.manage")
            and closes_at
            and getattr(target, "extended_at", None) is None
            and not past_deadline(target)
            and not isinstance(target, Survey)
        ),
        "early_close_allowed": early_close_allowed(),
        "past_deadline": past_deadline(target),
        "reads_only": reads_only(target, user),
    }


def reads_only(target, user) -> bool:
    """A vote or election still to be decided that this person may read but
    not vote on (an account contact, a view-only contact, a tenant): the page
    says so, as the survey page does (b067, WD-HOME-009/WP-HOME-019). Who may
    vote is unchanged: this only decides a sentence."""
    if isinstance(target, Survey) or user is None:
        return False
    if isinstance(target, Vote):
        if target.status == VoteStatus.CLOSED:
            return False
    elif target.state not in (ElectionState.NOMINATIONS, ElectionState.VOTING):
        return False
    from governance.stages import voter_or_staff

    return not voter_or_staff(target, user)


def _is_voter(user) -> bool:
    return can(user, "vote.cast") or can(user, "survey.respond")


# --- My items for the board -----------------------------------------------------------


def closing_soon_items(user, now=None) -> list[dict]:
    """Votes and elections closing within 48 hours, with their turnout, for
    people who see turnout (My items: "Vote closes in 48 hours: 61% turnout,
    quorum met")."""
    if not can_view_turnout(user) or user is policy.SYSTEM:
        return []
    now = now or timezone.now()
    soon = now + datetime.timedelta(hours=REMINDER_HOURS)
    targets = list(
        Vote.objects.filter(
            status=VoteStatus.OPEN, kind=VoteKind.FORMAL, closes_at__gt=now, closes_at__lte=soon
        )
    ) + list(
        Election.objects.filter(
            state=ElectionState.VOTING, voting_closes_at__gt=now, voting_closes_at__lte=soon
        )
    )
    out = []
    for target in targets:
        t = turnout(target)
        hours = max(1, int((window(target)[1] - now).total_seconds() // 3600))
        label = "Election" if isinstance(target, Election) else "Vote"
        quorum = ""
        if t["quorum_met"] is not None:
            quorum = ", quorum met" if t["quorum_met"] else ", quorum not met yet"
        span = f"{hours} hour{'s' if hours != 1 else ''}"
        out.append(
            {
                "title": f"{label} closes in {span}: {t['percent']}% turnout{quorum}",
                "detail": f"{target.title} · closes {when(window(target)[1])}",
                "url": reverse(f"{_kind(target)}_detail", args=[target.pk]),
                "due": timezone.localdate(window(target)[1]),
                "quorum_met": t["quorum_met"],
            }
        )
    return out
