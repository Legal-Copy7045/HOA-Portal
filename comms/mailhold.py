"""The pre-launch message hold (D173, owner 2026-12-07: "yes, add the message hold").

The production instance is set up, and the real register loaded, before the
community is told about the portal. While the hold is on, nothing the portal
sends may reach anyone but the people setting it up:

* **Who still gets messages**: logins holding a current board seat and
  sysadmins (``allowed_user_ids``), at their login's address or their
  register entry's address, phone or devices. Testers play no part (owner
  2026-12-07: "Testers shouldn't exist in Prod"): ``comms.Tester`` is never
  read here, and the Testers page stays a test-system page (D163).
  Their own email, push and texts go out as usual: sign-in mail,
  invitations, recovery and board mail.
* **Before their login exists**, a current board member or sysadmin gets
  only sign-in mail (their invitation), at their register entry's address
  (``waiting_addresses``); everything else for them is held.
* **What is held**: email to anyone else, texts and push to anyone else,
  sign-in codes by phone to anyone else, and live paper mail of any kind
  (PostGrid live, Click2Mail production, DocuPost), as on a test system
  (``core.environment.mail_live_refused``). Test-mode paper mail still
  works: it mails nothing. Since D178 (owner 2026-12-08) a held message
  is kept, sealed, until a board member opens mail and chooses to send
  none, all or some of what waited (``comms/mailhold_release.py``);
  sign-in mail and phone sign-in codes are never kept (they expire).
* **By recipient**: an email to a board member and an owner goes to the
  board member only; the owner's copy is held.
* **One exception**: the association inbox's connection test, which goes to
  the association's own address (``mark_inbox_tests``, the same narrow
  check as on a test system), so the inbox can be connected during setup.
* **Counted**, by channel, kind and area (``HeldMessage``), never with an
  address, number, name or text; logged by count only. A held email also
  gets a delivery record reading "Held (pre-launch)" (``OutgoingEmail``
  with provider ``held``), so its record page never says it was sent.

Where it hooks (the lowest layer of each channel, so no new sender can go
around it; ``comms/tests/test_mailhold.py`` checks each one):

* email: ``core.email.RedirectingBackend._send_and_record`` (every backend
  of the portal, the test system's included, ends there);
* texts: ``comms.sms.provider()`` wraps the provider (``wrap_sms``);
* push: ``comms.push.queue_for_users`` and ``comms.push.deliver``;
* sign-in codes by phone: ``accounts.twilio_verify.TwilioVerify.start``;
* paper mail: each service's ``create_letter`` (``refuse_paper``), and
  ``comms.print_mail`` says so before a mailing is sent.

Sign-ups open (G1/G2, go-live plan, owner 2026-12-21: "open up the
production environment for people to be able to create their accounts and
setup their payments"): while the hold is on, a board member may open
sign-ups with a second board member's agreement (approval rule
``mail_hold.signups_open``, ``comms/signups.py``). Then account mail passes
the hold to anyone it is addressed to: the sign-in mail ``core.email``
marks (``signin_mail``: sign-in and email codes, invitations and co-owner
invites, "your account was activated", "this wasn't me", recovery links, the
reminder to finish the setup),
phone sign-in codes and number confirmations, and the home invitation letters
(the invitation letters of ``accounts.rollout.mail_letters``) through the
print-and-mail service. Statements, notices, announcements and everything
else stay held. One board member or a sysadmin closes sign-ups at once.

The hold applies only on the production stage of the live portal
(``DEPLOYMENT_STAGE=production``, ``ENVIRONMENT=production``, not a test
system). Elsewhere it is a no-op: the POC and local development follow D163
test mail, the test box D132.

It is a setting in the database (``comms.MailHold``), on for a fresh install
and on upgrade. A board member switches it off ("Open mail to the
community", ``mail_hold.open``: never the manager, never a sysadmin who is
not on the board) after reviewing what waits, with a fresh passkey or
authenticator check (D178); a board member or a sysadmin switches it back on
(``mail_hold.close``). Each change is audited by setting name and the board
is emailed.
"""

from __future__ import annotations

import contextlib
import copy
import logging
import secrets
from contextvars import ContextVar

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from core import policy, request_cache
from core.scoping import system_access

logger = logging.getLogger(__name__)

VIEW = "mail_hold.view"
OPEN = "mail_hold.open"
CLOSE = "mail_hold.close"
SETTING = "mail_hold"

EMAIL, TEXT, PUSH, PAPER, CODE = "email", "text", "push", "paper", "code"
CHANNELS = (EMAIL, TEXT, PUSH, PAPER, CODE)
HELD_PROVIDER = "held"  # OutgoingEmail.provider of a held email

BANNER = (
    "Pre-launch message hold is on: only the board and sysadmins receive messages. {count} held."
)
PAPER_REFUSED = (
    "The pre-launch message hold is on: live paper mail is not sent until a board member "
    "opens mail to the community (Settings, Pre-launch message hold). Test mode still works."
)
CODE_HELD = "held"


class MailHoldError(Exception):
    """Shown to the person as is."""


# --- Where it applies ----------------------------------------------------------------------


def applies() -> bool:
    """The production stage of the live portal: the only place the hold
    does anything (D163 test mail and the test box govern the others)."""
    from core import environment

    if getattr(settings, "DEPLOYMENT_STAGE", "local") != "production":
        return False
    if not environment.is_production():
        return False
    from comms import testmail

    return not testmail.active()


def state():
    """The one MailHold row (read once per page)."""
    from comms.models import MailHold

    return request_cache.remember("mailhold.state", MailHold.get)


def setting_on() -> bool:
    """The setting itself, wherever the portal runs."""
    try:
        return bool(state().on)
    except Exception as exc:  # no table yet (a migration pending): hold
        logger.warning("mailhold.state_unreadable", extra={"exc_type": type(exc).__name__})
        return True


def active() -> bool:
    """The hold is on here: messages to anyone but the board and the
    sysadmins are held."""
    return applies() and setting_on()


def signups_open() -> bool:
    """Sign-ups are open (G1): account mail and home letters pass the hold."""
    try:
        return bool(state().signups_open)
    except Exception as exc:  # unreadable: closed (hold everything)
        logger.warning("mailhold.signups_unreadable", extra={"exc_type": type(exc).__name__})
        return False


@contextlib.contextmanager
def security_notice():
    """Wrap a security notice ("if this wasn't you") about a login: it goes out
    while owner sign-ups are open under the hold (D-GOLIVE-SIGNUP), like the
    sign-in mail it warns about. Otherwise it is held and kept as before.
    Always private to the person: the board's list of sent email never keeps
    its subject (D-SENT-LIST)."""
    from core.email import is_signin_mail, private_mail, signin_mail

    with signin_mail(is_signin_mail() or (active() and signups_open())), private_mail():
        yield


def _account_mail() -> bool:
    """The message being sent is account mail while sign-ups are open."""
    from core.email import is_signin_mail

    return is_signin_mail() and signups_open()


# --- Who still gets messages ---------------------------------------------------------------


def _allowed_people() -> set[int]:
    from community.models import BoardSeat, RoleAssignment

    with system_access("mail hold: who may still receive"):
        people = set(BoardSeat.objects.active().values_list("person_id", flat=True))
        people |= set(
            RoleAssignment.objects.active()
            .filter(role=policy.SYSADMIN)
            .values_list("person_id", flat=True)
        )
    return people


def _read_allowed() -> dict:
    from community.models import ContactProfile, Person

    people = _allowed_people()
    users: set[int] = set()
    addresses: set[str] = set()
    numbers: set[str] = set()
    with system_access("mail hold: who may still receive"):
        for user_id, person_email, user_email, active in Person.objects.filter(
            pk__in=people, user__isnull=False
        ).values_list("user_id", "email", "user__email", "user__is_active"):
            if not active:
                continue
            users.add(user_id)
            for address in (person_email, user_email):
                if address:
                    addresses.add(address.strip().lower())
        for number in ContactProfile.objects.filter(
            person_id__in=people, person__user__in=users
        ).values_list("sms_number", flat=True):
            if number:
                numbers.add(_number(number))
        from accounts.models import PhoneSignIn

        for number in (
            PhoneSignIn.objects.unscoped("mail hold: board numbers")
            .filter(user_id__in=users)
            .values_list("number", flat=True)
        ):
            if number:
                numbers.add(_number(number))
    return {"users": users, "addresses": addresses, "numbers": numbers - {""}}


def allowed() -> dict:
    return request_cache.remember("mailhold.allowed", _read_allowed)


def _read_waiting() -> set[str]:
    from community.models import Person

    with system_access("mail hold: board members and sysadmins not invited yet"):
        return {
            email.strip().lower()
            for email in Person.objects.filter(
                pk__in=_allowed_people(), user__isnull=True
            ).values_list("email", flat=True)
            if email
        }


def waiting_addresses() -> set[str]:
    """Register addresses of current board members and sysadmins with no login
    yet: sign-in mail alone (their invitation) reaches them."""
    return request_cache.remember("mailhold.waiting", _read_waiting)


def allowed_user_ids() -> set[int]:
    return set(allowed()["users"])


def user_allowed(user) -> bool:
    user_id = getattr(user, "pk", user)
    return bool(user_id) and int(user_id) in allowed()["users"]


def address_allowed(address: str) -> bool:
    return (address or "").strip().lower() in allowed()["addresses"]


def invitation_held(address: str) -> bool:
    """Would an invitation emailed to ``address`` be stopped here: the hold is on, sign-ups
    are closed, and it is no board member's or sysadmin's (D-GOLIVE-FIXES)? A held
    invitation is never kept, so it must not be recorded as sent."""
    if not active() or signups_open():
        return False
    return not address_allowed(address) and (address or "").strip().lower() not in (
        waiting_addresses()
    )


def _number(raw: str) -> str:
    from comms.sms import normalize_number

    try:
        return normalize_number(raw)
    except Exception:
        return (raw or "").strip()


_for_login: ContextVar[int | None] = ContextVar("mailhold_for_login", default=None)


@contextlib.contextmanager
def for_login(user):
    """A text or code sent inside the block is for this login (its own
    number may not be on file yet, e.g. while it is being confirmed)."""
    value = getattr(user, "pk", user)
    token = _for_login.set(int(value) if value else None)
    try:
        yield
    finally:
        _for_login.reset(token)


def number_allowed(number: str) -> bool:
    login = _for_login.get()
    if login is not None:
        return user_allowed(login)
    return _number(number) in allowed()["numbers"]


# --- Counting ------------------------------------------------------------------------------


def _area(about: str) -> str:
    return (about or "").split(":", 1)[0][:40] or "general"


def note_held(channel: str, *, kind: str = "", area: str = "", count: int = 1) -> list:
    """Count what was held: channel, kind and area only. Never fails a send.
    Returns the rows made (their content is kept by ``mailhold_release``)."""
    if count <= 0:
        return []
    rows: list = []
    try:
        from comms.models import HeldMessage

        now = timezone.now()
        rows = HeldMessage.objects.bulk_create(
            [
                HeldMessage(
                    channel=channel, kind=(kind or "")[:20], area=(area or "")[:40], held_at=now
                )
                for _ in range(count)
            ]
        )
    except Exception as exc:
        logger.warning("mailhold.not_counted", extra={"exc_type": type(exc).__name__})
    logger.info(
        "mailhold.held",
        extra={"channel": channel, "kind": kind[:20], "area": area[:40], "count": count},
    )
    request_cache.forget("mailhold.count")
    return list(rows)


def _keep(what: str, *args, **kwargs) -> None:
    """Keep a held message's content for the board's review (D178). Never
    fails a send, and never stores anything in the clear."""
    try:
        from comms import mailhold_release

        getattr(mailhold_release, what)(*args, **kwargs)
    except Exception as exc:
        logger.warning("mailhold.not_kept", extra={"exc_type": type(exc).__name__})


def held_count() -> int:
    """Messages held since the hold was last switched on."""
    from comms.models import HeldMessage

    def read():
        return HeldMessage.objects.filter(held_at__gte=state().since).count()

    return request_cache.remember("mailhold.count", read)


def held_by_channel() -> dict[str, int]:
    from django.db.models import Count

    from comms.models import HeldMessage

    rows = (
        HeldMessage.objects.filter(held_at__gte=state().since)
        .values("channel")
        .annotate(n=Count("id"))
    )
    out = dict.fromkeys(CHANNELS, 0)
    for row in rows:
        out[row["channel"]] = row["n"]
    return out


# --- Email ---------------------------------------------------------------------------------


INBOX_TEST_MARK = "portal_inbox_test"


def mark_inbox_tests(messages) -> None:
    """Mark the association inbox's connection test (the association's own
    address, never a person; D171 needs it to pass during setup), as
    recognised by ``testmail.inbox_test_target``: only a send marked
    in-process by ``inbox_reader.send_connection_test`` with the current
    token, one To at the reply address's domain, the fixed text. Read
    before tagging; the tagged copy carries the mark."""
    if not active():
        return
    from comms import testmail

    for message in messages:
        # Set on every message, so a mark from anywhere else never counts.
        target = testmail.inbox_test_target(message)
        setattr(message, INBOX_TEST_MARK, target.lower() if target else "")


def _inbox_test(message) -> bool:
    target = getattr(message, INBOX_TEST_MARK, "")
    return bool(target) and [a.lower() for a in message.recipients()] == [target]


def hold_emails(messages) -> list:
    """The messages to hand to the relay: each with only its allowed
    recipients; what is left out is counted and gets a "Held (pre-launch)"
    delivery record. Messages are already tagged (``core.email.tag``)."""
    if not active():
        return list(messages)
    if _account_mail():
        # G1: sign-ups are open and this is account mail (codes, invitations,
        # account notices): it reaches whoever it is addressed to.
        return list(messages)
    from core.email import is_signin_mail

    signin = is_signin_mail()
    waiting = waiting_addresses() if signin else set()
    out, held = [], []
    for message in messages:
        if _inbox_test(message):  # the association's own inbox, one address
            out.append(message)
            continue
        passes = _prelaunch_passes(message) | waiting

        def ok(address, passes=passes):
            return address_allowed(address) or (address or "").strip().lower() in passes

        to = [a for a in message.to if ok(a)]
        cc = [a for a in message.cc if ok(a)]
        bcc = [a for a in message.bcc if ok(a)]
        kept = len(to) + len(cc) + len(bcc)
        everyone = message.recipients()
        removed = [a for a in everyone if not ok(a)]
        if removed:
            held.append((message, removed))
        if not kept:
            continue
        if removed:
            message = copy.copy(message)
            message.to, message.cc, message.bcc = to, cc, bcc
            intended = getattr(message, "portal_intended", None) or everyone
            message.portal_intended = [a for a in intended if ok(a)] or (to + cc + bcc)
        out.append(message)
    for message, removed in held:
        kind = getattr(message, "portal_kind", "") or "other"
        area = _area(getattr(message, "portal_about", ""))
        rows = note_held(EMAIL, kind=kind, area=area, count=len(removed))
        _keep("keep_email", message, removed, rows, signin=signin)
        _record_held(message, removed)
    return out


def _prelaunch_passes(message) -> set[str]:
    """A released pre-launch send's email (D-PRELAUNCH):
    the addresses it may reach past the hold, read from the communication's
    own delivery rows, never from the message. Empty for anything else."""
    about = getattr(message, "portal_about", "") or ""
    if not about:
        return set()
    from comms import owner_comms

    try:
        return owner_comms.prelaunch_addresses(about)
    except Exception as exc:  # unreadable: hold it
        logger.warning("mailhold.prelaunch_unreadable", extra={"exc_type": type(exc).__name__})
        return set()


def _prelaunch_paper(mailing_id=None) -> bool:
    """A released pre-launch send's paper mailing (D-PRELAUNCH)."""
    if mailing_id is None:
        found = _paper.get()
        mailing_id = found["mailing_id"] if found else None
    if not mailing_id:
        return False
    from comms import owner_comms

    try:
        return owner_comms.prelaunch_mailing(mailing_id)
    except Exception as exc:  # unreadable: refuse
        logger.warning("mailhold.prelaunch_unreadable", extra={"exc_type": type(exc).__name__})
        return False


def _record_held(message, removed: list[str]) -> None:
    """The delivery record of a held email: "Held (pre-launch)", the
    recipients by keyed hash only (as every OutgoingEmail)."""
    try:
        from comms import bounces
        from comms.models import OutgoingEmail

        hashes = [bounces.address_hash(a) for a in removed[:50] if a]
        address_hash = hashes[0] if len(removed) == 1 and hashes else ""
        person_id = None
        if address_hash:
            found = bounces._known_addresses().get(address_hash)
            person_id = found[0] if found else None
        OutgoingEmail.objects.create(
            ref=f"held.{secrets.token_hex(20)}",
            provider=HELD_PROVIDER,
            mail_kind=getattr(message, "portal_kind", "") or "other",
            about=getattr(message, "portal_about", "") or "",
            person_id=person_id,
            address_hash=address_hash,
            address_hashes=" ".join(hashes),
            recipients=min(len(removed), 32767),
            sent_at=timezone.now(),
        )
    except Exception as exc:  # the hold stands; only its record is missing
        logger.warning("mailhold.not_recorded", extra={"exc_type": type(exc).__name__})


# --- Texts, push, sign-in codes, paper -----------------------------------------------------


def wrap_sms(inner):
    """``comms.sms.provider()`` while the hold is on: texts to the board's
    and sysadmins' numbers only."""
    from comms.sms import SendResult, SmsProvider

    class HeldSmsProvider(SmsProvider):
        def __init__(self):
            self.inner = inner
            self.name = inner.name
            self.available = inner.available

        def send(self, to: str, body: str) -> SendResult:
            # G1: with sign-ups open, a code to confirm a login's number and
            # sign-in texts pass the hold.
            from core.email import is_signin_mail

            account = signups_open() and (_for_login.get() is not None or is_signin_mail())
            if active() and not account and not number_allowed(to):
                from core.email import _about

                about = _about.get()
                rows = note_held(TEXT, kind="text", area=_area(about) if about else "text")
                # A code to confirm a number (for_login) is sign-in: never kept.
                signin = _for_login.get() is not None or is_signin_mail()
                _keep("keep_text", to, body, rows, signin=signin, about=about or "")
                return SendResult(ok=False, reason="held")
            return self.inner.send(to, body)

        def refusal(self, ref: str) -> str | None:
            return self.inner.refusal(ref)

    return HeldSmsProvider()


def _push_area(path: str) -> str:
    parts = [p for p in (path or "").split("/") if p]
    return (parts[0] if parts else "general")[:40]


def hold_push(user_ids, *, path: str = "", title: str = "", reminder: str = "") -> list[int]:
    """The logins a push may reach: the board's and sysadmins' only. What
    is held is kept per login for the board's review (D178), with its ``reminder``
    (``core.reminders``), so a release skips one nobody needs any more."""
    wanted = sorted({int(u) for u in user_ids})
    if not active():
        return wanted
    ok = allowed_user_ids()
    kept = [u for u in wanted if u in ok]
    if len(kept) < len(wanted):
        held = [u for u in wanted if u not in ok]
        rows = note_held(PUSH, kind="push", area=_push_area(path), count=len(held))
        _keep("keep_push", held, rows, title=title, path=path, reminder=reminder)
    return kept


def number_code_held(user) -> bool:
    """Would a text with the code that confirms this login's cell number be held now (the
    hold is on, sign-ups are closed, and it is no board member or sysadmin)? Counts nothing."""
    return active() and not signups_open() and not user_allowed(user)


def holds_code(user) -> bool:
    """A sign-in code by phone for this login is held (counted)."""
    if not active() or user_allowed(user) or signups_open():
        return False  # G1: sign-ups open, phone sign-in codes pass
    rows = note_held(CODE, kind="signin_code", area="phone_signin")
    _keep("keep_none", rows, reason="signin")  # a code expires: never kept
    return True


def refuse_paper(*, live: bool, service: str, error=None) -> None:
    """Live paper mail is refused while the hold is on (test mode mails
    nothing and still works). Counted. ``error()`` makes the exception
    raised (default MailHoldError with the plain words)."""
    if live and active() and not _prelaunch_paper() and not _home_letter_paper():
        rows = note_held(PAPER, kind="paper", area=service)
        # The mailing being sent (print_mail.send's paper_context), to send it
        # again through the service if the board chooses to (D178).
        _keep("keep_paper", rows, _paper.get())
        raise error() if error is not None else MailHoldError(PAPER_REFUSED)


_paper: ContextVar[dict | None] = ContextVar("mailhold_paper", default=None)


@contextlib.contextmanager
def paper_context(mailing_id: int, *, category_id=None, receipt=True, double_sided=False):
    """The mailing a paper send inside the block is for (``print_mail.send``):
    ids and options only, enough to queue the same send again (D178)."""
    token = _paper.set(
        {
            "mailing_id": int(mailing_id),
            "category_id": int(category_id) if category_id else None,
            "receipt": bool(receipt),
            "double_sided": bool(double_sided),
        }
    )
    try:
        yield
    finally:
        _paper.reset(token)


def paper_refused(live: bool = True, mailing_id=None) -> bool:
    """``mailing_id``: the mailing about to be sent (a released pre-launch
    send's mailing passes, D-PRELAUNCH)."""
    if not (bool(live) and active()):
        return False
    if mailing_id and _prelaunch_paper(mailing_id):
        return False
    return not _home_letter_paper(mailing_id)


# G2: the home invitation letters while sign-ups are open.
_home_letters: ContextVar[bool] = ContextVar("mailhold_home_letters", default=False)


@contextlib.contextmanager
def home_letters():
    """Home invitation letters are being sent inside the block
    (``accounts.rollout.mail_letters``): the service may be used for them
    while sign-ups are open. The send itself is checked again by its
    mailing (``_home_letter_paper``)."""
    token = _home_letters.set(True)
    try:
        yield
    finally:
        _home_letters.reset(token)


HOME_LETTER_KIND = "invitation"  # comms.document_send's kind for a home letter


def _home_letter_paper(mailing_id=None) -> bool:
    """A home invitation letter while sign-ups are open (G2): read from the
    mailing being sent (its document is an invitation letter), or, before
    any mailing exists, from ``home_letters``."""
    if not signups_open():
        return False
    if mailing_id is None:
        found = _paper.get()
        mailing_id = found["mailing_id"] if found else None
    if not mailing_id:
        return _home_letters.get()
    try:
        from comms.models import Mailing

        with system_access("mail hold: home letter"):
            values = (
                Mailing.objects.filter(pk=mailing_id)
                .values_list("shared_values", flat=True)
                .first()
            )
    except Exception as exc:  # unreadable: refuse
        logger.warning("mailhold.home_letter_unreadable", extra={"exc_type": type(exc).__name__})
        return False
    spec = (values or {}).get("document") or {}
    return isinstance(spec, dict) and spec.get("kind") == HOME_LETTER_KIND


# --- The banner, System status, the Setup guide --------------------------------------------


def banner(request) -> dict | None:
    """The banner on every board, staff and sysadmin page while the hold is
    on here; owners never see it."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return None
    cached = getattr(request, "_mail_hold_banner", False)
    if cached is not False:
        return cached
    data = None
    if applies() and policy.roles_for(user).groups & policy.PRIVILEGED_GROUPS and setting_on():
        count = held_count()
        data = {
            "text": BANNER.format(count=f"{count} message{'' if count == 1 else 's'}"),
            "count": count,
        }
    request._mail_hold_banner = data
    return data


def status() -> dict:
    """For System status, the settings page and the Setup guide. Counts only."""
    on = setting_on()
    row = state()
    return {
        "applies": applies(),
        "on": on,
        "active": on and applies(),
        "since": row.since,
        "changed_at": row.changed_at,
        "count": held_count() if on else 0,
        "by_channel": held_by_channel() if on else {},
        "allowed": len(allowed_user_ids()),
        "signups_open": signups_open(),
        "signups_changed_at": row.signups_changed_at,
    }


# --- Switching ----------------------------------------------------------------------------


def _audit(actor, request, *, on: bool, held: int, alone: bool) -> None:
    from audit.services import record_event

    record_event(
        "comms.mail_hold_changed",
        actor=actor,
        request=request,
        target=state(),
        metadata={"setting": SETTING, "on": on, "held": held, "setup_mode": alone},
    )


def _tell_board(kind: str) -> None:
    from community.tasks import notify_board

    transaction.on_commit(lambda: notify_board.defer(kind=kind))


def fresh_needed(actor, request) -> bool:
    """Opening mail asks for a fresh passkey or authenticator check (D178:
    it may send what waited to the whole community)."""
    from core import fresh_mfa

    return request is None or not fresh_mfa.is_fresh(request)


def switch_off(*, actor, request=None, choice: str = "none", selected=(), shown=None) -> int:
    """Open mail to the community: a board member only, after the review of
    what waits (D178): ``choice`` none, all or selected (``selected``: held
    message ids). The rest is discarded. Returns how many were held. See
    ``mailhold_release.decide``."""
    from comms import mailhold_release

    release = mailhold_release.decide(
        actor=actor, request=request, choice=choice, selected=selected, shown=shown
    )
    return release.chosen + release.discarded


def ensure_on(*, actor, request=None) -> bool:
    """Switch the hold on if it is off (Make this the production site,
    D178). Returns whether it changed. Audited and the board told, as
    ``switch_on``."""
    from comms.models import MailHold

    # Read without a lock: ``switch_on`` locks a waiting sign-ups proposal
    # before this row, and here the caller's transaction is open (SIR-1003).
    if MailHold.get().on:
        return False
    try:
        switch_on(actor=actor, request=request)
    except MailHoldError:
        if MailHold.objects.filter(on=True).exists():
            return False  # someone switched it on a moment earlier (SIR-1607)
        raise
    return True


def switch_on(*, actor, request=None) -> None:
    """Hold mail again: a board member or a sysadmin."""
    from comms import signups
    from comms.models import MailHold
    from core import demo_mode

    demo_mode.refuse_switched(request, error=MailHoldError)
    policy.require(actor, CLOSE)
    with transaction.atomic():
        # Before the row's lock, the order an agreement takes them in.
        signups.cancel_waiting(actor=actor, request=request)
        row = MailHold.objects.select_for_update().get(pk=MailHold.get().pk)
        if row.on:
            raise MailHoldError("The message hold is already on.")
        now = timezone.now()
        row.on = True
        row.since = now
        row.changed_at = now
        row.changed_by = actor
        row.save(update_fields=["on", "since", "changed_at", "changed_by"])
        request_cache.forget("mailhold.")
        _audit(actor, request, on=True, held=0, alone=False)
        # G1: holding mail again closes sign-ups too (the board is told once).
        signups.close(actor=actor, request=request, quiet=True)
        _tell_board("mail_hold_on")


def last_held() -> int:
    """The newest held message's id, to tell with ``held_since`` whether a send was held."""
    from comms.models import HeldMessage

    return HeldMessage.objects.order_by("-pk").values_list("pk", flat=True).first() or 0


def held_since(last: int) -> bool:
    """Whether the hold kept an email after ``last`` (``last_held``)."""
    from comms.models import HeldMessage

    return HeldMessage.objects.filter(pk__gt=last, channel=EMAIL).exists()


def held_about(source: str, last: int):
    """(the held email about ``source`` ("area:pk") kept after ``last``, whether its
    content is kept to go out later); (None, False) when there is none."""
    from comms.models import HeldPayload

    found = HeldPayload.objects.unscoped("a held email's fate, by its record")
    row = found.filter(held_id__gt=last, source=source).order_by("-held_id").first()
    return (row.held_id, row.kept) if row is not None else (None, False)


def held_fate(ids) -> dict[int, str]:
    """What became of these held messages: "waiting", "sent", or "lost" (never kept,
    or not sent when the board decided)."""
    from comms.models import HeldMessage, HeldOutcome

    out = {}
    rows = HeldMessage.objects.filter(pk__in=list(ids)).select_related("outcome", "payload")
    with system_access("a held email's fate, by its record"):
        for row in rows:
            outcome, payload = getattr(row, "outcome", None), getattr(row, "payload", None)
            if outcome is not None:
                went = outcome.outcome == HeldOutcome.Outcome.RELEASED
                out[row.pk] = "sent" if went else "lost"
            else:
                out[row.pk] = "waiting" if payload is not None and payload.kept else "lost"
    return out


def held_on_purpose(address: str) -> bool:
    """A send accepted for no one, without an error, kept this address's copy back on
    purpose: the pre-launch hold, or the elevation guard's role-mail hold (catch-up #325).
    Otherwise (an error finding out included) the copy did not go and is still to do."""
    from core import elevation

    key = (address or "").strip().lower()
    try:
        if active() and not address_allowed(key):
            return True
        return key in elevation.held_mail_addresses()
    except Exception:
        return False
