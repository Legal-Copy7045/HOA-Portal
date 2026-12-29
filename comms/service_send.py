"""Send through the print-and-mail service on the background worker (owner
2026-12-04: "can't tell if it's doing something or not").

Pressing Send makes ``print_mail.check_send``'s refusals at once (permission,
own matter, the all-or-nothing rule for notices, ...), then records an
append-only ``ServiceSend`` and queues ``comms.tasks.send_print_mail``. The
page switches to a status panel that follows it ("Sending letter 12 of 44",
then the result or the reason it stopped).

Exactly once:
* one unfinished send per mailing: a second press or a reload follows the
  first (``queue`` under the mailing's lock);
* the worker holds a session lock on the send while it works (released if the
  worker dies), so two workers never send the same letters;
* each letter is recorded as it goes (``ServiceSendStep``: started, then
  accepted with its order id); a resumed send skips the accepted ones and asks
  PostGrid and DocuPost again with the same idempotency key, so a letter
  caught in between is answered with its first order, never a second letter.
  Click2Mail keeps no idempotency key: a letter caught in between stops the
  send, the others are canceled and the page says where to look;
* the service unreachable (PostGrid, DocuPost): the worker pauses and tries
  again later (``SEND_RETRY``); after ``RETRY_HOURS`` the letters already
  accepted are canceled and the send stops;
* a failed send that left an accepted letter with the service (it did not
  confirm the cancel), or may have left one at Click2Mail, is remembered on
  its last step: the mailing is not sent again, nor marked "not sent", until
  someone looked at the service's dashboard and says so (``unchecked``,
  ``mark_checked``). A PostGrid or DocuPost letter whose answer never came is
  asked for again with its own key instead (``Progress.unresolved``), unless
  someone had to look at the dashboard anyway: then it is canceled there too
  and the next send asks for new letters;
* a worker that stopped mid-batch: ``resume_stalled`` (every 5 minutes) queues
  the send again.

``print_mail.send`` makes every check again in the worker and records the
service mailing, the closing record, the invoice and the audit exactly as when
it ran in the web request (0.68.1 rules unchanged).
"""

from __future__ import annotations

import contextlib
import datetime
import hashlib
import logging
import secrets

from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, connection, transaction
from django.db.models import Exists, OuterRef, Subquery
from django.utils import timezone

from audit.services import record_event
from comms import papermail, print_mail
from comms.models import Mailing, ProviderPiece, ServiceSend
from comms.models import ServiceSendStep as Step
from core import locks
from core.policy import SYSTEM, require
from core.scoping import system_access

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 5  # comms.tasks.SEND_RETRY: about 25 s, 2 min, 10 min, 52 min apart
RETRY_HOURS = 3  # a send still not through after this long stops (accepted letters canceled)
STALLED_MINUTES = 10  # a send with nothing new for this long is queued again
AGAIN = "again"  # a step: a letter the service refused is handed to it once more
SHOWN_HOURS = 24  # how long the page shows a finished or failed send's panel


class SendInterrupted(Exception):
    """The service could not be reached: the worker tries again later."""


# --- Reading ------------------------------------------------------------------------------


def _steps(send: ServiceSend) -> list[Step]:
    with system_access("service send steps"):
        return list(Step.objects.filter(send=send))


def end_step(send: ServiceSend) -> Step | None:
    with system_access("service send end"):
        return Step.objects.filter(send=send, kind__in=Step.ENDS).first()


def latest(mailing: Mailing) -> ServiceSend | None:
    with system_access("service send"):
        return ServiceSend.objects.filter(mailing=mailing).first()


def pending(mailing: Mailing) -> ServiceSend | None:
    """The mailing's send that has not finished, if any."""
    with system_access("service send"):
        ended = Step.objects.filter(send=OuterRef("pk"), kind__in=Step.ENDS)
        return (
            ServiceSend.objects.filter(mailing=mailing)
            .exclude(Exists(ended))
            .order_by("id")
            .first()
        )


# --- Pressing Send ------------------------------------------------------------------------


def queue(
    mailing: Mailing,
    *,
    actor,
    category=None,
    receipt: bool = True,
    double_sided: bool | None = None,
    quoted_cents: int | None = None,
    request=None,
    background: bool = True,
    standing=None,
) -> tuple[ServiceSend, bool]:
    """(the send, whether this press made it). Refuses at once what
    ``print_mail.send`` would refuse before contacting the service; a mailing
    already being sent returns that send (``False``): never a second one.
    ``double_sided``: default the Paper mail setting (D180).
    ``background=False``: the caller runs it itself (``send_now``).
    ``standing``: the board's standing approval that authorizes it when no
    person does (``actor`` SYSTEM, D-STATEMENT-AUTO)."""
    if (actor is SYSTEM) != (standing is not None):
        raise ValueError("A send is authorized by a person or by a standing approval.")
    if double_sided is None:
        double_sided = print_mail.double_sided_default()
    the_plan = print_mail.check_send(
        mailing,
        actor=actor,
        category=category,
        receipt=receipt,
        quoted_cents=quoted_cents,
        request=request,
    )
    with transaction.atomic():
        locks.lock(Mailing, mailing.pk)
        already = pending(mailing)
        if already is not None:
            return already, False
        if print_mail.provider_mailing(mailing) is not None:
            raise print_mail.PrintMailError("This mailing was already sent through the service.")
        _refuse_stale_keys(mailing)
        found = unchecked(mailing)
        if found is not None:  # a second Send could mail a letter twice
            raise print_mail.PrintMailError(f"Not sent. {unchecked_words(found)}")
        send = ServiceSend.objects.create(
            mailing=mailing,
            provider=print_mail.provider(),
            token=secrets.token_hex(16),
            category=category,
            receipt=receipt,
            double_sided=double_sided,
            quoted_cents=quoted_cents,
            shown_cents=the_plan.total_cents,
            letters_total=len({p.group for p in the_plan.pieces}),
            pieces_total=len(the_plan.pieces),
            requested_by=None if standing else actor,
            standing=standing,
        )
        record_event(
            "mailing.service_queued",
            actor=None if standing else actor,
            request=request,
            target=mailing,
            metadata={
                "provider": send.provider,
                "letters": send.letters_total,
                "pieces": send.pieces_total,
                "send_id": send.pk,
            },
        )
        if background:
            transaction.on_commit(lambda: defer(send.pk))
    return send, True


def send_through(mailing: Mailing, **kwargs) -> dict:
    """Send in this request and return the finished send's result, with the
    same records as a send from the worker: a failure that may have left a
    letter with the service stops the next Send too. Raises PrintMailError."""
    send, created = queue(mailing, background=False, **kwargs)
    if not created:
        raise print_mail.PrintMailError("This mailing is being sent already.")
    out = run(send.pk, attempt=MAX_ATTEMPTS - 1)
    if out.get("state") != Step.FINISHED:
        end = end_step(send)
        raise print_mail.PrintMailError(end.message if end and end.message else "Not sent.")
    return out


def defer(send_id: int) -> None:
    """Queue the worker's job for a send (one waiting job per send)."""
    from procrastinate.exceptions import AlreadyEnqueued

    from comms.tasks import send_print_mail

    with contextlib.suppress(AlreadyEnqueued):  # one is already waiting
        send_print_mail.configure(queueing_lock=f"print-mail-send-{send_id}").defer(send_id=send_id)


# --- The worker ---------------------------------------------------------------------------


def _key(token: str, group: int, copy: str) -> str:
    return hashlib.sha256(f"{token}:{group}:{copy}".encode()).hexdigest()[:40]


# Services that answer a letter's own key with the letter they already have
# (Click2Mail keeps none: ``Progress.prior`` stops there instead), and for how long.
KEEPS_KEYS = (print_mail.POSTGRID, print_mail.DOCUPOST)
KEY_HOURS = 24


def _last_failure(mailing: Mailing, provider: str) -> Step | None:
    """How the mailing's newest ended send through ``provider`` failed (None:
    it did not)."""
    with system_access("service send: earlier"):
        ended = (
            Step.objects.filter(send__mailing=mailing, send__provider=provider, kind__in=Step.ENDS)
            .order_by("-send_id")
            .first()
        )
    return ended if ended is not None and ended.kind == Step.FAILED else None


def _left_open(mailing: Mailing, provider: str) -> list[dict]:
    """The letters ``provider`` was handed and never answered for (a test
    letter is never printed)."""
    ended = _last_failure(mailing, provider)
    if ended is None or _checked(ended.send_id):  # looked up, and canceled there
        return []
    return [r for r in (ended.result or {}).get("unresolved", []) if r.get("live", True)]


def _checked(send_id: int) -> bool:
    with system_access("service send: earlier"):
        return Step.objects.filter(send_id=send_id, kind=Step.CHECKED).exists()


def unanswered(mailing: Mailing) -> bool:
    """A service may still print a letter it never answered for."""
    return any(_left_open(mailing, provider) for provider in KEEPS_KEYS)


def _key_cutoff() -> str:
    """A key first used before this is no longer known to its service."""
    return (timezone.now() - datetime.timedelta(hours=KEY_HOURS)).isoformat()


def _asks_again(provider: str, letters: list[dict]) -> bool:
    """Send now would ask ``provider`` for these same letters: it still knows
    their keys, is the board's service and is not in test mode, which has
    letters of its own (no usable key is not test mode)."""
    test = (
        provider != print_mail.DOCUPOST
        and print_mail.configured(provider)[0]
        and print_mail.test_mode(provider)
    )
    return (
        provider == print_mail.provider()
        and all(r["since"] > _key_cutoff() for r in letters)
        and not test
    )


def _refuse_stale_keys(mailing: Mailing) -> None:
    """A letter the service never answered for, first handed over too long
    ago for it to know its key, or to a service the board no longer uses:
    sending again could print it twice, so a person looks first."""
    for provider in KEEPS_KEYS:
        left = _left_open(mailing, provider)
        if not left or _asks_again(provider, left):
            continue
        name = print_mail.provider_name(provider)
        raise print_mail.PrintMailError(
            f"{name} never answered for {len(left)} letter(s) of an earlier send"
            + (", more than a day ago" if any(r["since"] <= _key_cutoff() for r in left) else "")
            + f", so sending again could print them twice. {to_check_words(mailing)}"
        )


def _unresolved_keys(send: ServiceSend) -> dict[tuple[int, str], dict]:
    """(letter, copy) -> what an earlier send of the mailing kept for it (its
    key and when it was first used) without learning whether the service took
    it (``Progress.unresolved``)."""
    return {(int(r["group"]), str(r["copy"])): r for r in _left_open(send.mailing, send.provider)}


def _add(**fields) -> Step | None:
    try:
        with transaction.atomic():
            return Step.objects.create(**fields)
    except IntegrityError:  # already recorded (a resumed send)
        return None


class Progress:
    """What ``print_mail``'s send loops call for each letter in the worker."""

    def __init__(self, send: ServiceSend, *, final: bool):
        self.send = send
        self.final = final
        # How many accepted letters the send loop canceled itself (None: it did not).
        self.cancelled: int | None = None
        self.left: list[str] = []  # the ones not canceled, which may be mailed
        steps = _steps(send)
        self._accepted = {(s.group, s.copy): s for s in steps if s.kind == Step.ACCEPTED}
        self._started = {(s.group, s.copy) for s in steps if s.kind == Step.STARTED}
        self._test = {
            (s.group, s.copy) for s in steps if s.kind == Step.STARTED and not _is_live(s)
        }
        self._earlier = _unresolved_keys(send)
        # Handed over by an earlier try of this send that never got an answer.
        self._unknown = self._started - set(self._accepted)
        self._sending: tuple[int, str] | None = None
        # Letters the service answered with a refusal: never taken.
        self._refused: set[tuple[int, str]] = set()
        # ... by an earlier try, and not handed over since: checked again first.
        self._again: set[tuple[int, str]] = set()
        for s in steps:
            if s.kind == Step.PAUSED and (s.result or {}).get("refused"):
                self._again.add((s.group, s.copy))
            elif s.kind == AGAIN:
                self._again.discard((s.group, s.copy))
        self._unknown -= self._again

    @property
    def standing(self):
        """The board's standing approval this send runs under, or None."""
        return self.send.standing

    def key(self, piece) -> str:
        """This send's own key for the letter, or, when an earlier send never
        learned whether the service took it, that send's key: the service then
        answers with the first letter, never prints a second one."""
        kept = self._earlier.get((piece.group, piece.copy))
        return kept["key"] if kept else _key(self.send.token, piece.group, piece.copy)

    def asked_for(self, group: int, copy: str | None = None) -> bool:
        """Whether the service may have this letter (``copy``: that copy of it),
        handed over by this send or an earlier one that never got its answer.
        One it plainly refused it does not have."""
        handed = (*(self._started - self._again), *self._earlier)
        return any(g == group and copy in (None, c) for g, c in handed)

    def unresolved(self) -> list[dict]:
        """The letters handed to the service with no answer kept, by this
        send or an earlier one it did not get to: each with its key and when
        that key was first used."""
        if self.send.provider not in KEEPS_KEYS:
            return []
        own = {
            (g, c): {
                "group": g,
                "copy": c,
                "key": _key(self.send.token, g, c),
                "since": self.send.requested_at.isoformat(),
                "live": (g, c) not in self._test,
            }
            for g, c in self._started - self._refused - self._again
        }
        left = {**own, **self._earlier}
        return [left[k] for k in sorted(left) if k not in self._accepted]

    def other_mode(self) -> bool:
        """The board changed between a test key and a live one since the
        first letters were handed over."""
        provider = self.send.provider
        if provider == print_mail.DOCUPOST or not print_mail.configured(provider)[0]:
            return False  # Sandbox Mode is DocuPost's own setting; no key: the send says so
        if print_mail.test_mode(provider):
            return bool(self._started - self._test or self._earlier)
        return bool(self._test)

    def forgotten(self) -> bool:
        """A letter without an answer was asked for so long ago that the
        service would take the same key as a new letter."""
        cutoff = _key_cutoff()
        return any(r["live"] and r["since"] <= cutoff for r in self.unresolved())

    def keep_accepted(self, the_plan, *, receipt: bool) -> None:
        """Put back in a resumed send's plan the letters the service already
        took whose address can no longer be read: they are being printed, so
        they are recorded, counted and paid for."""
        classes = dict(print_mail._copies(the_plan.certified, receipt))
        still = []
        for entry in the_plan.skipped:
            rows = [r for (g, _c), r in self._accepted.items() if g == entry["index"]]
            if {r.copy for r in rows} != set(classes):
                still.append(entry)
                continue
            the_plan.pieces.extend(
                print_mail.PlannedPiece(
                    group=r.group,
                    lot=entry["lot"],
                    copy=r.copy,
                    mailing_class=classes[r.copy],
                    pages=r.pages or 1,
                    cost_cents=r.cost_cents,
                    tenths=r.result.get("tenths", 0),
                )
                for r in rows
            )
        the_plan.skipped[:] = still

    def prior(self, piece):
        """(piece, key, order id) when the service already accepted this piece
        in an earlier attempt; None to send it now."""
        row = self._accepted.get((piece.group, piece.copy))
        if row is not None:
            if row.pages:
                piece.pages = row.pages
            piece.cost_cents, piece.tenths = row.cost_cents, row.result.get("tenths", 0)
            return piece, row.idempotency_key, row.order_id
        caught = (piece.group, piece.copy) in self._started
        if caught and self.send.provider == print_mail.CLICK2MAIL:
            raise print_mail.PrintMailError(
                f"The send stopped while letter {piece.group + 1} was being handed to Click2Mail, "
                "which keeps no record that would stop a second copy. Look for reference "
                f"portal-{self.key(piece)[:20]} in Click2Mail's job list and cancel it there if "
                "it is listed."
            )
        return None

    def starting(self, piece, *, live: bool = True) -> None:
        """About to ask for this piece. ``live``: it would really be mailed."""
        self._sending = (piece.group, piece.copy)
        if (piece.group, piece.copy) in self._started:
            if (piece.group, piece.copy) in self._again:  # now it may be taken
                _add(send=self.send, kind=AGAIN, group=piece.group, copy=piece.copy)
                self._again.discard((piece.group, piece.copy))
            return
        _add(
            send=self.send,
            kind=Step.STARTED,
            group=piece.group,
            copy=piece.copy,
            result={"live": live},
        )
        self._started.add((piece.group, piece.copy))
        if not live:
            self._test.add((piece.group, piece.copy))

    def never_taken(self) -> None:
        """The letter just asked for is not with the service without its
        number here: nothing to look for, no key to use again."""
        self._refused.add(self._sending)
        self._earlier.pop(self._sending, None)

    def lost(self) -> list[int]:
        """The letters (numbered from 1) Click2Mail, which keeps no keys, was
        handed without an answer kept here. A test letter is never mailed."""
        if self.send.provider in KEEPS_KEYS:
            return []
        never = self._refused | self._again | self._test
        open_ = self._started - never - set(self._accepted)
        return sorted({g + 1 for g, _c in open_})

    def accepted(self, piece, key: str, order_id: str) -> None:
        row = _add(
            send=self.send,
            kind=Step.ACCEPTED,
            group=piece.group,
            copy=piece.copy,
            idempotency_key=key,
            order_id=order_id,
            pages=piece.pages or 0,
            cost_cents=piece.cost_cents or 0,
            result={"tenths": piece.tenths} if piece.tenths else {},
        )
        if row is not None:
            self._accepted[(piece.group, piece.copy)] = row

    def interrupted(self, exc, *, retry_ok: bool) -> None:
        """A network or server error after the one quick retry: pause and try
        again later (raises), unless this is the last try."""
        transient = getattr(exc, "transient", False)
        if getattr(exc, "number_known", False):
            self.never_taken()  # taken, but canceled by its number (or left: ``left``)
        elif (
            not getattr(exc, "maybe_taken", True)  # any try of it, not only the last
            and self._sending not in self._unknown
        ):
            # A plain refusal of a letter only ever handed over this once. (An
            # answer that could not be read may stand for a letter taken.)
            self._refused.add(self._sending)
        if not retry_ok or self.final or not transient:
            return
        name = print_mail.provider_name(self.send.provider)
        refused = self._sending in self._refused
        _add(
            send=self.send,
            kind=Step.PAUSED,
            **(
                {
                    "group": self._sending[0],
                    "copy": self._sending[1],
                    "result": {"refused": True},
                }
                if refused
                else {}
            ),
            message=(
                f"{name} could not be reached ({exc.words}). The letters already accepted stay "
                "with it; the portal tries again in a few minutes."
            ),
        )
        raise SendInterrupted(exc.words)


def _try_lock(send_id: int) -> bool:
    with connection.cursor() as cur:
        cur.execute(
            "SELECT pg_try_advisory_lock(%s, %s)",
            [locks.table_key(ServiceSend), locks.row_key(send_id)],
        )
        return bool(cur.fetchone()[0])


def _unlock(send_id: int) -> None:
    with connection.cursor() as cur:
        cur.execute(
            "SELECT pg_advisory_unlock(%s, %s)",
            [locks.table_key(ServiceSend), locks.row_key(send_id)],
        )


def _recorded(send: ServiceSend):
    """The service mailing this send recorded (a worker that stopped after
    recording but before its finishing step), or None."""
    row = print_mail.provider_mailing(send.mailing)
    if row is None:
        return None
    keys = [s.idempotency_key for s in _steps(send) if s.kind == Step.ACCEPTED]
    with system_access("service pieces"):
        mine = ProviderPiece.objects.filter(provider_mailing=row, idempotency_key__in=keys)
        return row if mine.exists() else None


def _uncanceled(send: ServiceSend) -> tuple[list[str], int]:
    """Cancel every letter the service accepted for this send: (the ones it
    did not confirm, how many it had accepted)."""
    ids = [s.order_id for s in _steps(send) if s.kind == Step.ACCEPTED and s.order_id]
    if not ids:
        return [], 0
    cancel = {
        print_mail.DOCUPOST: print_mail._docupost_uncanceled,
        print_mail.CLICK2MAIL: print_mail._click2mail_uncanceled,
    }.get(send.provider, print_mail._uncanceled)
    return cancel(ids), len(ids)


def _is_live(started: Step) -> bool:
    """Whether the piece asked for would really be mailed (not a test key)."""
    return bool(started.result.get("live", True))


def _found(send: ServiceSend, left: list, lost: list) -> dict:
    name = print_mail.provider_name(send.provider)
    return {"send": send, "name": name, "left": left, "lost": lost}


def unchecked(mailing: Mailing) -> dict | None:
    """What a failed send of this mailing may have left with the service to be
    mailed, until someone looked at the service's dashboard: ``send``,
    ``left`` (order ids not confirmed canceled) and ``lost`` (letter numbers
    without an answer); None when there is nothing to look for."""
    with system_access("service send left behind"):
        ends = Step.objects.filter(send__mailing=mailing, kind=Step.FAILED).select_related("send")
        for end in ends:
            left, lost = end.result.get("left") or [], end.result.get("lost") or []
            if (left or lost) and not (
                Step.objects.filter(send=end.send, kind=Step.CHECKED).exists()
            ):
                return _found(end.send, left, lost)
    return None


def to_check(mailing: Mailing) -> dict | None:
    """``unchecked``, or the letters a service that keeps keys never answered
    for (``send``, ``left``, ``lost``): Send may ask for those again, but
    the mailing is closed as not sent only once someone looked."""
    with system_access("service send left behind"):
        failed = Step.objects.filter(send__mailing=mailing, kind=Step.FAILED).exists()
    if not failed:
        return None
    found = unchecked(mailing)
    if found is not None:
        return found
    for provider in KEEPS_KEYS:
        letters = _left_open(mailing, provider)
        if letters:
            lost = sorted({int(r["group"]) + 1 for r in letters})
            return _found(_last_failure(mailing, provider).send, [], lost)
    return None


def to_check_words(mailing: Mailing) -> str:
    found = to_check(mailing)
    return unchecked_words(found) if found else ""


# Marking the mailing as mailed says every home got its letter.
PRINTED = (
    "print and mail every other letter of this mailing yourself first (the failed send canceled "
    "them or never sent them), then mark the mailing as mailed."
)


def unchecked_words(found: dict) -> str:
    """What to look for, and what to do then."""
    send = found["send"]
    name = print_mail.provider_name(send.provider)
    parts = []
    if found["left"]:
        numbers = {s.order_id: s.group + 1 for s in _steps(send) if s.kind == Step.ACCEPTED}
        listed = [f"letter {numbers[x]} ({x})" if x in numbers else x for x in found["left"]]
        parts.append(f"{name} has not confirmed canceling {', '.join(listed)}")
    if found["lost"]:
        numbers = ", ".join(str(n) for n in found["lost"])
        parts.append(
            f"{name}'s answer about letter {numbers} was lost, so it may have taken it"
            if len(found["lost"]) == 1
            else f"{name}'s answers about letters {numbers} were lost, so it may have taken them"
        )
    return (
        f"{' and '.join(parts)}. It may still be mailed: look for Paper mail {send.mailing_id} on "
        f"{name}'s dashboard and cancel what is there, then press \"I checked {name}'s dashboard\" "
        f"on the mailing's page. If it was already printed, {PRINTED}"
    )


def mark_checked(mailing: Mailing, *, actor, request=None, send_id: int | None = None) -> None:
    """Someone looked at the service's dashboard: what a failed send may have
    left there is canceled or was never taken, so Send works again. Refused
    while PostGrid itself answers that it still has one of the letters, and
    on one's own matter, as sending it is. ``send_id``: the failed send the
    person's page told them about."""
    require(actor, "mail.print")
    print_mail.refuse_own(mailing, actor=actor, request=request, action="service_checked")
    with transaction.atomic():
        locks.lock(Mailing, mailing.pk)
        if pending(mailing) is not None:
            raise print_mail.PrintMailError("This mailing is being sent now: wait for the result.")
        found = to_check(mailing)
        if found is None:
            raise print_mail.PrintMailError("There is nothing to check for this mailing.")
        send = found["send"]
        if send_id is not None and send_id != send.pk:
            raise print_mail.PrintMailError(
                "This mailing was sent again since you opened the page: look at what it says now, "
                "then check the dashboard again."
            )
        if send.provider == print_mail.POSTGRID:
            from comms import postgrid

            try:
                there = [x for x in found["left"] if postgrid.still_there(x)]
            except postgrid.PostGridError as exc:
                raise print_mail.PrintMailError(
                    f"PostGrid could not be asked about the letter ({exc.words}). Try again later."
                ) from exc
            if there:
                raise print_mail.PrintMailError(
                    f"PostGrid says it still has {', '.join(there)}: cancel it on its dashboard "
                    f"first. If it was already printed, {PRINTED}"
                )
        _add(send=send, kind=Step.CHECKED)
        record_event(
            "mailing.service_send_checked",
            actor=actor,
            request=request,
            target=mailing,
            metadata={
                "provider": send.provider,
                "send_id": send.pk,
                "left": len(found["left"]),
                "lost": len(found["lost"]),
            },
        )


def _fail(send: ServiceSend, message: str, job: Progress | None) -> dict:
    job = job or Progress(send, final=True)
    steps = _steps(send)
    accepted = sum(1 for s in steps if s.kind == Step.ACCEPTED)
    left: list[str] = []
    if job.cancelled is not None:
        cancelled, left = job.cancelled, job.left  # the send loop canceled them and said so
    elif _recorded(send) is None:
        kept, accepted = _uncanceled(send)
        cancelled = accepted - len(kept)
        live = {(s.group, s.copy) for s in steps if s.kind == Step.STARTED and _is_live(s)}
        orders = {s.order_id: (s.group, s.copy) for s in steps if s.kind == Step.ACCEPTED}
        left = [x for x in kept if orders.get(x) in live]
        if accepted:
            name = print_mail.provider_name(send.provider)
            message += (
                f" {cancelled} of {accepted} letter(s) {name} had accepted were canceled"
                + (f"; cancel the rest on {name}'s dashboard" if left else "")
                + ". Nothing was recorded."
            )
    else:
        cancelled = 0
    # A letter the service was handed with no answer may still print. The next
    # send asks for it with the same key; carried on until it is answered.
    open_letters = job.unresolved()
    lost = job.lost()
    live_open = [r for r in open_letters if r.get("live", True)]  # a test letter never prints
    result = {"unresolved": open_letters} if open_letters else {}
    if left or lost:  # someone looks at the dashboard: at the unanswered letters too
        lost = sorted({*lost, *(r["group"] + 1 for r in live_open)})
        result.update(left=left, lost=lost)
        message += " " + unchecked_words(_found(send, left, lost))
    elif live_open and not _asks_again(
        send.provider, live_open
    ):  # sending again would ask for new letters
        lost = sorted({r["group"] + 1 for r in live_open})
        message += " " + unchecked_words(_found(send, [], lost))
    elif live_open:
        name = print_mail.provider_name(send.provider)
        message += (
            f" {name} did not answer for {len(live_open)} letter(s), which it may still print: "
            "sending again asks for the same letters, not new ones. To print them yourself "
            f"instead, look on {name}'s dashboard first, cancel what is there and press "
            f'"I checked {name}\'s dashboard".'
        )
    if _add(send=send, kind=Step.FAILED, message=message[:2000], result=result) is not None:
        record_event(
            "mailing.service_send_failed",
            actor=send.requested_by,
            target=send.mailing,
            metadata={
                "provider": send.provider,
                "send_id": send.pk,
                "accepted": accepted,
                "cancelled": cancelled,
            },
        )
        if send.standing_id:
            from comms import auto_mail

            auto_mail.failed(send)
    return {"state": Step.FAILED}


def _finish(send: ServiceSend, result: dict) -> dict:
    _add(send=send, kind=Step.FINISHED, result=result)
    return {"state": Step.FINISHED, **result}


def _result_from(row, send: ServiceSend) -> dict:
    """The result of a send that stopped after it was recorded; the cost of a
    collection notice is charged, and that of the mailing authorized, now if it was
    not yet."""
    from operations import standing

    if row.invoice_id and row.invoice.state == "draft":
        print_mail._authorize(
            row.invoice,
            row,
            standing=send.standing,
            shown_cents=print_mail.shown_cents(row, send),
        )
        row.invoice.refresh_from_db()
    try:
        charged, problem = print_mail.charge_notice(
            row,
            actor=row.sent_by or SYSTEM,
            sender=standing.state(send.standing).proposed_by if send.standing else None,
        )
    except Exception as exc:  # the letters went: the send is finished either way
        logger.warning("comms.service_send_charge", extra={"exc_type": type(exc).__name__})
        charged, problem = 0, "The mailing cost could not be charged to the owner's account."
    return {
        "provider": row.provider,
        "live": None if row.provider == print_mail.DOCUPOST else row.live,
        "pieces": row.pieces_count,
        "estimated_cents": row.estimated_cents,
        "invoice": bool(row.invoice_id),
        "authorized": bool(row.invoice_id) and _approved(row.invoice),
        "charged_cents": charged,
        "charge_problem": problem,
        "charge_on_accept": row.charge_on_accept,
        "estimated_delivery": "",
        "skipped": len(print_mail.skipped_letters(row.mailing)),
    }


def _approved(invoice) -> bool:
    return invoice.state in ("approved", "paid")


def _still_approved(send: ServiceSend) -> bool:
    from comms import auto_mail
    from operations import standing

    if not standing.still(send.standing_id):
        return False
    return not auto_mail.interested(standing.state(send.standing))


def run(send_id: int, *, attempt: int = 0) -> dict:
    """Send the letters of one pressed Send (the worker's job). Safe to run
    again at any point: it carries on from the letters already accepted."""
    from comms import auto_mail

    with system_access("service send"):
        send = ServiceSend.objects.select_related(
            "mailing", "requested_by", "category", "standing"
        ).get(pk=send_id)
    if not _try_lock(send.pk):
        return {"state": "busy"}  # another worker has it
    try:
        if end_step(send) is not None:
            return {"state": "done"}
        row = _recorded(send)
        if row is not None:
            return _finish(send, _result_from(row, send))
        if print_mail.provider() != send.provider:
            return _fail(
                send,
                "The board chose another print-and-mail service after Send was pressed: look "
                "at the mailing again and send.",
                None,
            )
        age = timezone.now() - send.requested_at
        final = attempt >= MAX_ATTEMPTS - 1 or age > datetime.timedelta(hours=RETRY_HOURS)
        job = Progress(send, final=final)
        if job.other_mode():
            return _fail(
                send,
                "The service's key was changed between test and live while this mailing was being "
                "sent.",
                job,
            )
        if send.standing_id and not _still_approved(send):
            return _fail(
                send,
                f"The board turned off or changed the automatic {auto_mail.words(send)}, or "
                "somebody who approved it has a conflict of interest with PostGrid now.",
                job,
            )
        if send.standing_id and auto_mail.test_key():
            return _fail(
                send,
                "PostGrid was given a test key, which mails nothing, before these letters went.",
                job,
            )
        if held := print_mail.on_hold(send.mailing):
            return _fail(send, held, job)
        if job.forgotten():
            name = print_mail.provider_name(send.provider)
            return _fail(send, f"The send stood still too long to go on through {name}.", job)
        try:
            result = print_mail.send(
                send.mailing,
                actor=SYSTEM if send.standing_id else send.requested_by,
                category=send.category,
                receipt=send.receipt,
                double_sided=send.double_sided,
                quoted_cents=send.quoted_cents,
                job=job,
            )
        except SendInterrupted:
            raise
        except print_mail.PrintMailError as exc:
            return _fail(send, str(exc), job)
        except PermissionDenied:
            return _fail(
                send,
                "The person who pressed Send can no longer send paper mail.",
                job,
            )
        except Exception as exc:
            logger.warning("comms.service_send_error", extra={"exc_type": type(exc).__name__})
            row = _recorded(send)
            if row is not None:  # the letters are recorded; a later step failed
                return _finish(send, _result_from(row, send))
            return _fail(send, "The send stopped on an unexpected error.", job)
        return _finish(
            send,
            {
                "provider": result.provider,
                "live": result.live,
                "pieces": result.pieces,
                "estimated_cents": result.estimated_cents,
                "invoice": result.invoice is not None,
                "authorized": result.invoice is not None and _approved(result.invoice),
                "charged_cents": result.charged_cents,
                "charge_problem": result.charge_problem,
                "charge_on_accept": bool(result.provider_mailing.charge_on_accept),
                "estimated_delivery": result.estimated_delivery,
                "skipped": len(result.skipped),
            },
        )
    finally:
        _unlock(send.pk)


def resume_stalled() -> int:
    """Queue again the sends a stopped worker left unfinished (nothing new for
    ``STALLED_MINUTES``). The send's lock keeps a live worker's send to itself."""
    cutoff = timezone.now() - datetime.timedelta(minutes=STALLED_MINUTES)
    with system_access("stalled service sends"):
        ended = Step.objects.filter(send=OuterRef("pk"), kind__in=Step.ENDS)
        rows = list(
            ServiceSend.objects.exclude(Exists(ended))
            .annotate(
                last=Subquery(
                    Step.objects.filter(send=OuterRef("pk"))
                    .order_by("-recorded_at")
                    .values("recorded_at")[:1]
                )
            )
            .values_list("pk", "requested_at", "last")
        )
    queued = 0
    for pk, requested_at, last in rows:
        if max(requested_at, last or requested_at) < cutoff:
            defer(pk)
            queued += 1
    return queued


# --- The page -----------------------------------------------------------------------------


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def result_words(result: dict) -> list[tuple[str, str]]:
    """What the page says about a finished send: (tone, text) lines, the
    words the page used when sending ran in the request."""
    from core.money import format_cents

    which = result.get("provider", print_mail.POSTGRID)
    name = print_mail.provider_name(which)
    out: list[tuple[str, str]] = []
    pieces, cents = result.get("pieces", 0), result.get("estimated_cents", 0)
    if which == print_mail.DOCUPOST:
        text = (
            f"Queued {pieces} piece(s) at DocuPost for {format_cents(cents)}"
            + (
                f", expected {result['estimated_delivery']}"
                if result.get("estimated_delivery")
                else ""
            )
            + ". When DocuPost accepts them, the mailing is marked, the cost DocuPost charged is "
            "entered as its invoice"
            + (
                " and the notice's cost goes on the owner's account"
                if result.get("charge_on_accept")
                else ""
            )
            + "."
        )
        out.append(("success", text))
    elif result.get("live"):
        out.append(
            (
                "success",
                f"Sent {pieces} piece(s) to {name} for printing and mailing; estimated cost "
                f"{format_cents(cents)}"
                + (
                    (
                        f", entered as {name}'s invoice. This send authorized it."
                        if result.get("authorized")
                        else f", entered as {name}'s invoice for the board's approval."
                    )
                    if result.get("invoice", True)
                    else f". No invoice is entered: {name} is not billed to the association "
                    "afterward (Outside service costs)."
                ),
            )
        )
    elif which == print_mail.CLICK2MAIL:
        out.append(
            (
                "success",
                f"Test mode: Click2Mail's staging site accepted {pieces} piece(s) and will not "
                "mail them. The mailing is closed as not sent.",
            )
        )
    else:
        out.append(
            (
                "success",
                f"Test mode: {name} accepted {pieces} piece(s) and will not mail them. The "
                "mailing is closed as not sent.",
            )
        )
    if result.get("charged_cents"):
        out.append(
            (
                "success",
                f"{format_cents(result['charged_cents'])} mailing cost charged to the owner's "
                "account.",
            )
        )
    if result.get("charge_problem") and result.get("live"):
        out.append(("warning", result["charge_problem"]))
    skipped = result.get("skipped") or 0
    if skipped:
        out.append(
            (
                "warning",
                f"{_plural(skipped, 'letter')} could not go through the service and "
                f"{'were' if skipped != 1 else 'was'} not sent: print "
                f"{'them' if skipped != 1 else 'it'} from this page (Letters not sent through "
                "the service, with the reason for each) and mail by hand; where the address was "
                "the reason, you can fix it and send that home's letter on its own instead (not "
                "the whole mailing again).",
            )
        )
    return out


def status(send: ServiceSend) -> dict:
    """Where a send is, for the status panel."""
    steps = _steps(send)
    end = next((s for s in steps if s.kind in Step.ENDS), None)
    started = {s.group for s in steps if s.kind == Step.STARTED}
    accepted = [s for s in steps if s.kind == Step.ACCEPTED]
    last = steps[-1] if steps else None
    name = print_mail.provider_name(send.provider)
    total = send.letters_total
    current = min(len(started), total) if total else len(started)
    out = {
        "send": send,
        "name": name,
        "letters_total": total,
        "pieces_total": send.pieces_total,
        "pieces_done": len(accepted),
        "letters_done": len({s.group for s in accepted}),
        "current": current,
        "pending": end is None,
        "state": "",
        "words": "",
        "lines": [],
        "check": None,  # what a failed send may have left with the service
    }
    if end is not None and end.kind == Step.FINISHED:
        out.update(state="finished", lines=result_words(end.result))
        out["words"] = "Sent." if end.result.get("live") is not False else "Done (test mode)."
    elif end is not None:
        out.update(state="failed", words=end.message or "The send stopped.")
        if papermail.closing_event(send.mailing) is None:
            out["check"] = to_check(send.mailing)
    elif last is not None and last.kind == Step.PAUSED:
        out.update(state="waiting", words=last.message)
    elif not started:
        out.update(
            state="queued",
            words=f"Waiting for the background worker to start sending to {name}…",
        )
    else:
        out.update(state="sending", words=f"Sending letter {current} of {total} to {name}…")
    return out


def panel(mailing: Mailing) -> dict | None:
    """The status panel for the mailing's newest send: while it runs, and for
    ``SHOWN_HOURS`` after it finished or failed."""
    send = latest(mailing)
    if send is None:
        return None
    out = status(send)
    if not out["pending"]:
        end = end_step(send)
        old = end and timezone.now() - end.recorded_at > datetime.timedelta(hours=SHOWN_HOURS)
        if old and not out["check"]:
            return None
    return out
